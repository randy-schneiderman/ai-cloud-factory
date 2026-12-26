"""Clones the catalogs that a company names, for the jobs that read them.

In a pull request nobody has approved the addresses yet, so what one leads to may be hostile. Only
https is spoken, no redirect is followed and no file of a clone is written out: the items are read
from git itself, by their tags.
"""
import os
import re
import subprocess
from pathlib import Path

from ..errors import SpecError
from ..inputs import company_at
from .common import guarded
from .records import is_plain

_TIMEOUT = 300  # seconds for one source
# It becomes the name of a folder.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_SETTINGS = {
    # GitHub sends on from the old name of a repository, which someone else may take later.
    "http.followRedirects": "false",
    "core.hooksPath": os.devnull, "credential.helper": ""}


def _environment():
    """The job's, with git's settings, which hold its credentials."""
    kept = {name: value for name, value in os.environ.items()
            if name not in ("GH_TOKEN", "GITHUB_TOKEN")
            and (not name.startswith("GIT_")
                 or name.startswith("GIT_CONFIG_") or name == "GIT_SSL_CAINFO")}
    return {**kept, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}


def _clone(url, folder):
    """Why `url` cannot be cloned to `folder`, or None. Git's own words may quote the address or a
    header, so they are not shown."""
    settings = [word for name, value in _SETTINGS.items() for word in ("-c", f"{name}={value}")]
    try:
        done = subprocess.run(
            ["git", *settings, "clone", "--quiet", "--no-checkout", "--no-recurse-submodules",
             "--template=", "--", url, str(folder)],
            env=_environment(), stdin=subprocess.DEVNULL, capture_output=True, timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"cannot be cloned in {_TIMEOUT} seconds"
    except OSError as error:
        return f"cannot be cloned (git cannot be run: {error.strerror})"
    return f"cannot be cloned (git's exit status {done.returncode})" if done.returncode else None


@guarded
def catalogs(args) -> str:
    """Clone each source of the company spec to a folder of its name in the new folder `--into`."""
    name = f"{args.cloud}/company.yaml"
    if not is_plain(args.company_folder, name):
        raise SpecError([f"{name}: is not in the company repo"])
    sources = company_at(args.company_folder / name)["catalog"]["sources"]
    problems = []
    for index, source in enumerate(sources):
        if not _NAME.fullmatch(source["name"]):
            problems.append(f"catalog.sources[{index}].name: must start with a letter or digit and "
                            "use only letters, digits, dots, hyphens and underscores")
        if not source["url"].startswith("https://"):
            problems.append(f"catalog.sources[{index}].url: must start with https://; the "
                            "pipelines have no ssh key")
    if problems:
        raise SpecError(problems)
    try:
        # It must be new, so nothing that is there already, such as a link, is used.
        Path(args.into).mkdir()
    except OSError as error:
        raise SpecError([f"--into: {args.into} cannot be made ({error.strerror})"]) from error
    for index, source in enumerate(sources):
        problem = _clone(source["url"], Path(args.into, source["name"]))
        if problem:
            problems.append(f"catalog.sources[{index}].url: {problem}")
    if problems:
        raise SpecError(problems)
    return "".join(f"{source['name']}: cloned\n" for source in sources)
