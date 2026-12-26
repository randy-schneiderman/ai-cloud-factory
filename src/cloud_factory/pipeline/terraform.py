"""Terraform as the pipelines run it: in an empty folder, with pinned providers.

A plan, a state and Terraform's own messages can all quote secrets, so none of them is printed:
the caller gets data, or an error that says which step failed and gives Terraform's summary of
why, with everything quoted masked.
"""
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from ..errors import SpecError

# All that Terraform takes from the caller's environment: anything else, such as a TF_VAR_ or a
# cloud key, could change what a run does without being in what was reviewed.
INHERITED = ("PATH", "HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
             "http_proxy", "https_proxy", "no_proxy", "all_proxy", "SSL_CERT_FILE",
             "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "AWS_CA_BUNDLE",
             "GIT_SSL_CAINFO", "TF_PLUGIN_CACHE_DIR")

_ROOT_FILE = "main.tf.json"
_LOCK_FILE = ".terraform.lock.hcl"
_PLAN_FILE = "plan.tfplan"
_ERROR_FILE = "errors.txt"
_LOCKED = re.compile(r'^provider "([^"]+)" \{\s*version\s*=\s*"([^"]+)"', re.MULTILINE)
_MOST_ERRORS = 10
_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_DIAGNOSTIC = re.compile(r"^╷$(.*?)^╵", re.MULTILINE | re.DOTALL)
_KEY = r'(?:\[(?:\d+|"(?:\\.|[^"\\])*")\])?'
_ADDRESS = re.compile(rf"  with ((?:[\w-]+{_KEY}\.)+[\w-]+{_KEY}),$", re.MULTILINE)
# A quote closes only where no word goes on, so that one inside a value does not end the mask.
# One that never closes is masked to the end.
_QUOTED = re.compile(r"""(["'`])(?:\\.|(?!\1(?!\w)).)*(\1|$)""")


@dataclass(frozen=True)
class Plan:
    folder: Path
    file: Path
    doc: dict       # terraform show -json
    lineage: str    # "" when there is no state yet
    serial: int     # 0 when there is no state yet


def lock_text(cloud: str) -> str:
    """The providers, versions and checksums the factory allows on `cloud`."""
    return files("cloud_factory").joinpath("data", "locks", f"{cloud}.lock.hcl").read_text(
        encoding="utf-8")


def _errors(text):
    """Terraform's errors, each as `address: summary`, with nothing that may be a value.

    Only the frame Terraform draws around a diagnostic tells its own words from a value that
    reads like them, so it must write in colour: -no-color leaves the frame out.
    """
    found = []
    for frame in _DIAGNOSTIC.findall(_COLOR.sub("", text)):
        lines = "\n".join(line.removeprefix("│").removeprefix(" ") for line in frame.split("\n"))
        summary, *rest = re.split(r"\n\s*\n", lines.strip("\n"))
        if not summary.startswith("Error: "):
            continue
        # The summary paragraph only: what follows it quotes configuration and values.
        summary = " ".join(line.strip() for line in summary.split("\n"))
        summary = _QUOTED.sub("\\1…\\2", summary.removeprefix("Error: "))
        address = _ADDRESS.match(rest[0]) if rest else None
        found.append(f"{address[1]}: {summary}" if address else summary)
    return found


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Terraform:
    def __init__(self, binary: str, cloud: str, env: dict[str, str]):
        self._binary = binary
        self._cloud = cloud
        # An `Environment` renews what it signs in with. Its own variables stay the same.
        self._refresh = getattr(env, "refresh", lambda: None)
        self._env = {**{name: os.environ[name] for name in INHERITED if name in os.environ},
                     **env}
        self._planned = {}  # plan file: its SHA-256 when it was made

    def plan(self, root_text: str, *, lock: bool = True) -> Plan:
        """Plan the root. `lock=False` leaves the state unlocked, for an identity that may only
        read."""
        folder = self._init(root_text)
        self._run(folder, "plan", "-input=false", *([] if lock else ["-lock=false"]),
                  f"-out={_PLAN_FILE}")
        file = folder / _PLAN_FILE
        digest = _digest(file)
        doc = json.loads(self._run(folder, "show", "-json", _PLAN_FILE))
        pulled = self._run(folder, "state", "pull")
        state = json.loads(pulled) if pulled.strip() else {}
        self._planned[file] = digest
        return Plan(folder, file, doc, state.get("lineage", ""), state.get("serial", 0))

    def apply(self, plan: Plan) -> dict:
        """Apply a plan this object made, and give the outputs."""
        # What was checked is what `plan` returned, so nothing else is applied.
        if plan.file not in self._planned or _digest(plan.file) != self._planned[plan.file]:
            raise SpecError(["terraform apply: the plan file changed since it was planned"])
        self._run(plan.folder, "apply", "-input=false", str(plan.file))
        return self._outputs(plan.folder)

    def outputs(self, root_text: str) -> dict:
        return self._outputs(self._init(root_text))

    def _outputs(self, folder):
        return json.loads(self._run(folder, "output", "-json"))

    def _init(self, root_text):
        """A new folder that holds the root and our lock, initialised."""
        folder = Path(tempfile.mkdtemp(prefix="cloud-factory-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        ours = lock_text(self._cloud)
        (folder / _ROOT_FILE).write_text(root_text, encoding="utf-8")
        (folder / _LOCK_FILE).write_text(ours, encoding="utf-8")
        # Not -lockfile=readonly: that fails when the lock lists a provider the root does not
        # use. So init may add to the lock, and what it added is refused before anything runs.
        self._run(folder, "init", "-input=false")
        allowed = set(_LOCKED.findall(ours))
        lock = folder / _LOCK_FILE
        used = _LOCKED.findall(lock.read_text(encoding="utf-8")) if lock.exists() else []
        problems = [f"terraform init: {provider} {version} is not in the factory's lock for "
                    f"{self._cloud}" for provider, version in used
                    if (provider, version) not in allowed]
        if problems:
            raise SpecError(problems)
        return folder

    def _run(self, folder, *command):
        """Run one Terraform command in `folder` and give what it printed."""
        step = f"terraform {' '.join(command[:2 if command[0] == 'state' else 1])}"
        errors = folder / _ERROR_FILE
        # Before each, since `init` alone can take longer than one of GitHub's tokens lives.
        self._refresh()
        try:
            with errors.open("wb") as stderr:
                done = subprocess.run([self._binary, *command], cwd=folder, env=self._env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=stderr)
        except OSError as error:
            raise SpecError([f"{step}: cannot run it: {error.strerror}"]) from None
        if done.returncode != 0:
            found = _errors(errors.read_text(encoding="utf-8", errors="replace"))
            shown = found[:_MOST_ERRORS] or ["failed, and said nothing that can be shown"]
            if len(found) > _MOST_ERRORS:
                shown.append(f"and {len(found) - _MOST_ERRORS} more errors")
            raise SpecError([f"{step}: {line}" for line in shown])
        return done.stdout.decode("utf-8")
