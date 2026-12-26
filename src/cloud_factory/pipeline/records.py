"""The files of the branch factory-published: handoffs, and what was tried and applied.

Only files of a checkout are read and written here. Committing them is not.
"""
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..errors import SpecError
from ..schemas import CLOUDS

# An ID becomes a file name, so nothing that could lead out of the folder.
_ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_FIELDS = ("fingerprint", "at", "delivered", "attempt")
# The fingerprint of nothing, so that the boundary is due whatever the specs say.
NO_FINGERPRINT = "0" * 64


def _is_at(text):
    if not (isinstance(text, str) and _AT.fullmatch(text)):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def _is_hash(text):
    return isinstance(text, str) and bool(_SHA256.fullmatch(text))


def _fits(record):
    return (isinstance(record, dict) and sorted(record) == sorted(_FIELDS)
            and _is_hash(record["fingerprint"])
            and (record["attempt"] is None or _is_hash(record["attempt"]))
            and _is_at(record["at"]) and isinstance(record["delivered"], bool))


def is_plain(folder: Path, name: str, kind: Callable[[int], bool] = stat.S_ISREG) -> bool:
    """Whether the checkout `folder` holds the file `name`, or with S_ISDIR the folder.

    Refuses a link, or anything else of the wrong kind, from the checkout down to it. A link could
    make a run read or overwrite any file.
    """
    parts = PurePosixPath(name).parts
    steps = [Path(folder, *parts[:count]) for count in range(len(parts) + 1)]
    for step in steps:
        try:
            mode = os.lstat(step).st_mode
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SpecError([f"{name}: cannot be read ({error.strerror})"]) from error
        wanted = kind if step is steps[-1] else stat.S_ISDIR
        if not wanted(mode):
            found = ("a link" if stat.S_ISLNK(mode)
                     else "not a file" if wanted is stat.S_ISREG else "not a folder")
            where = ("the checkout" if step is steps[0]
                     else step.relative_to(folder).as_posix())
            raise SpecError([f"{name}: {where} is {found}"])
    return True


class Records:
    """A checkout of factory-published, for one cloud."""

    def __init__(self, folder: Path, cloud: str):
        if cloud not in CLOUDS:
            raise SpecError([f"cloud: {cloud!r} is not one of {', '.join(CLOUDS)}"])
        self.folder = Path(folder)
        self.cloud = cloud

    def applied(self, boundary_id: str) -> dict | None:
        """The last success: fingerprint, at, delivered and the hash of its attempt.

        The hash is None once a later attempt has started.
        """
        path = self._path("applied", boundary_id, ".json")
        data = self._read(path)
        if data is None:
            return None
        try:
            record = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            record = None
        if not _fits(record):
            raise SpecError([f"{self._name(path)}: is not a record of an applied boundary"])
        return record

    def boundary_ids(self) -> list[str]:
        """Every boundary that has a record: applied, or at least tried."""
        found = set()
        for kind, suffix in (("applied", ".json"), ("attempts", ".tf.json")):
            name = f"{self.cloud}/{kind}"
            if is_plain(self.folder, name, stat.S_ISDIR):
                found |= {entry.name.removesuffix(suffix)
                          for entry in (self.folder / name).iterdir()
                          if entry.name.endswith(suffix)}
        return sorted(id_ for id_ in found if _ID.fullmatch(id_))

    def attempt(self, boundary_id: str) -> str | None:
        """The boundary root last tried."""
        path = self._path("attempts", boundary_id, ".tf.json")
        data = self._read(path)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise SpecError([f"{self._name(path)}: is not a UTF-8 text file"]) from error

    def write_attempt(self, boundary_id: str, root_text: str) -> None:
        """Keep the root about to be applied, and mark the boundary unfinished."""
        path = self._path("attempts", boundary_id, ".tf.json")
        self._check(path)  # before the record is touched
        record = self.applied(boundary_id)
        # The same root may be tried again and die halfway, so its hash alone would not tell.
        # The mark comes first: a crash in between leaves the boundary unfinished.
        if record is not None:
            self._write_record(self._path("applied", boundary_id, ".json"),
                               {**record, "attempt": None})
        self._write(path, root_text)

    def unfinished(self, boundary_id: str) -> bool:
        """Whether there is an attempt that no success finished."""
        root = self.attempt(boundary_id)
        if root is None:
            return False
        record = self.applied(boundary_id)
        return (record is None
                or record["attempt"] != hashlib.sha256(root.encode("utf-8")).hexdigest())

    def write_applied(self, boundary_id: str, fingerprint: str, handoff_text: str,
                      at: str) -> None:
        """Record a success, with its handoff not yet delivered."""
        path = self._path("applied", boundary_id, ".json")
        self._check(path)  # before the handoff is touched
        handoff = self.handoff_path(boundary_id)
        root = self.attempt(boundary_id)
        if root is None:
            raise SpecError([f"{self._name(path)}: there is no attempt that this finished"])
        record = {"fingerprint": fingerprint, "at": at, "delivered": False,
                  "attempt": hashlib.sha256(root.encode("utf-8")).hexdigest()}
        if not _fits(record):
            raise SpecError([f"{self._name(path)}: the fingerprint or the time is badly written"])
        # The record comes last, so that no new record stands without its handoff.
        self._write(handoff, handoff_text)
        self._write_record(path, record)

    def mark_delivered(self, boundary_id: str) -> None:
        path = self._path("applied", boundary_id, ".json")
        record = self.applied(boundary_id)
        if record is None:
            raise SpecError([f"{self._name(path)}: there is nothing applied to deliver"])
        self._write_record(path, {**record, "delivered": True})

    def mark_changing(self, boundary_id: str) -> None:
        """Forget what the applied record was built from, and keep the rest of it."""
        path = self._path("applied", boundary_id, ".json")
        record = self.applied(boundary_id)
        if record is None:
            raise SpecError([f"{self._name(path)}: there is nothing applied to change"])
        self._write_record(path, {**record, "fingerprint": NO_FINGERPRINT})

    def handoff(self, boundary_id: str) -> str:
        """The handoff's text."""
        path = self.handoff_path(boundary_id)
        data = self._read(path)
        if data is None:
            raise SpecError([f"{self._name(path)}: is not there"])
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise SpecError([f"{self._name(path)}: is not a UTF-8 text file"]) from error

    def handoff_path(self, boundary_id: str) -> Path:
        path = self._path("handoffs", boundary_id, ".yaml")
        self._check(path)
        return path

    # ---- files ----

    def _path(self, kind, boundary_id, suffix):
        if not (isinstance(boundary_id, str) and _ID.fullmatch(boundary_id)):
            raise SpecError([f"boundary ID {boundary_id!r}: cannot be used as a file name"])
        return self.folder / self.cloud / kind / f"{boundary_id}{suffix}"

    def _name(self, path):
        """The path as the branch has it, for messages."""
        return path.relative_to(self.folder).as_posix()

    def _check(self, path):
        """Whether `path` is there. A link in it is refused."""
        return is_plain(self.folder, self._name(path))

    def _read(self, path):
        if not self._check(path):
            return None
        try:
            return path.read_bytes()
        except OSError as error:
            raise SpecError([f"{self._name(path)}: cannot be read ({error.strerror})"]) from error

    def _write_record(self, path, record):
        self._write(path, json.dumps(record, indent=2) + "\n")

    def _write(self, path, text):
        """Write under another name first, so that no run ever finds half a file."""
        self._check(path)
        new = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, new = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".new")
            with open(handle, "wb") as file:
                file.write(text.encode("utf-8"))
            os.replace(new, path)
        except OSError as error:
            if new is not None:
                Path(new).unlink(missing_ok=True)
            raise SpecError([f"{self._name(path)}: cannot be written "
                             f"({error.strerror})"]) from error
