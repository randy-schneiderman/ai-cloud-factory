"""Everything the pipelines do at GitHub: who called, the branch factory-published, a team's pull
request, and issues.

The API is reached through a small runner, `gh_runner` or a test's stand-in, and git through its
own settings in the environment, which hold its credentials. Neither's output is ever printed.

Not proven live. No test has called GitHub, and its documentation could only be searched, not
read in full. From memory or from others' reports are: `use_immutable_subject` and that GitHub
takes `runner_environment` in a subject, the address `repositories/<id>`, the filter `head` of
pull requests, that a tree may be made from text, and the permissions the writer app needs:
Actions, Contents, Pull requests and Workflows, each to write, and Issues in the company repo.
"""
import base64
import hashlib
import json
import os
import random
import re
import stat
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files as package_files
from typing import Protocol
from urllib.parse import quote

from ..boundaries import Boundary
from ..errors import SpecError
from ..render import DEPLOY_CLAIMS
from .records import Records

AUDIENCE = "cloud-factory"  # no cloud accepts it
BRANCH = "factory-published"
TIMEOUT = 120  # seconds for one command

# A name of "." or ".." would lead to another address.
_NAME = r"(?!\.{1,2}(?:[/?]|\Z))[A-Za-z0-9_.-]+"
_REPO = rf"{_NAME}/{_NAME}"
_TAG = r"v[0-9]+\.[0-9]+\.[0-9]+"
_SHA = r"[0-9a-f]{40}"
_PATH = rf"{_NAME}(?:/{_NAME})*"


# ---- who called ----

@dataclass(frozen=True)
class Caller:
    """Who runs this, from GitHub's signed token and never from an input."""
    repository: str
    repository_id: str
    owner_id: str
    ref: str
    event: str
    environment: str | None  # None in a job without one
    factory_repo: str
    factory_tag: str
    factory_commit: str
    commit: str | None = None  # the calling repository's; None if the token does not name it


_CLAIMS = {
    "repository": _REPO,
    "repository_id": r"[0-9]+",
    "repository_owner_id": r"[0-9]+",
    "ref": r"refs/[^\s\x00-\x1f\x7f]+",
    "event_name": r"[a-z_]+",
    "environment": r"[^\x00-\x1f\x7f]+",
    "job_workflow_ref": rf"({_REPO})/\.github/workflows/{_NAME}@refs/tags/({_TAG})",
    "job_workflow_sha": _SHA,
    "sha": _SHA,
}
_OPTIONAL = ("environment", "sha")  # who needs one checks that it is there


def _claims(text):
    """The claims of a token. An error never quotes the token."""
    try:
        _, payload, _ = text.split(".")
        claims = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4), b"-_",
                                             validate=True))
    except (AttributeError, ValueError, RecursionError):
        claims = None
    if not isinstance(claims, dict):
        raise SpecError(["GitHub's token cannot be read"])
    return claims


def caller(token: Callable[[str], str]) -> Caller:
    """Who called, read from a token that GitHub makes for this job.

    The signature is not checked: the token comes straight from GitHub to this job, over TLS, and
    nobody else handles it. Never use this for a token that came any other way.
    """
    claims = _claims(token(AUDIENCE))
    found, problems = {}, []
    for name, form in _CLAIMS.items():
        value = claims.get(name)
        if name in _OPTIONAL and name not in claims:
            continue
        found[name] = re.fullmatch(form, value) if isinstance(value, str) else None
        if found[name] is None:
            hint = ("; call the workflow by a release tag such as v1.2.0"
                    if name == "job_workflow_ref" else "")
            problems.append(f"GitHub's token: the claim {name} is missing or badly formed{hint}")
    if problems:
        raise SpecError(problems)
    workflow = found["job_workflow_ref"]
    return Caller(
        repository=claims["repository"], repository_id=claims["repository_id"],
        owner_id=claims["repository_owner_id"], ref=claims["ref"], event=claims["event_name"],
        environment=claims.get("environment"), factory_repo=workflow[1],
        factory_tag=workflow[2], factory_commit=claims["job_workflow_sha"],
        commit=claims.get("sha"))


def company_repo(caller: Caller) -> str:
    """The company's repo. It is never asked for, since a team could name one of its own."""
    return f"{caller.factory_repo}-company"


# ---- publishing records ----

_RETRIES = 5
_REMOTE = f"refs/remotes/origin/{BRANCH}"
# What Records writes, and nothing else: a killed run can leave half a file under another name.
_ID = r"[a-z][a-z0-9-]*"
_RECORDS = rf"(?:handoffs/{_ID}\.yaml|applied/{_ID}\.json|attempts/{_ID}\.tf\.json)"
_GIT_SETTINGS = {
    "user.name": "cloud-factory", "user.email": "cloud-factory@noreply.invalid",
    "commit.gpgsign": "false", "core.autocrlf": "false", "core.hooksPath": os.devnull,
    "core.excludesFile": os.devnull}
_pause = time.sleep


def _git_environment():
    """The job's, with git's settings, which hold its credentials. Its other variables could move
    the checkout or write what is sent to a file."""
    kept = {name: value for name, value in os.environ.items()
            if name not in ("GH_TOKEN", "GITHUB_TOKEN")
            and (not name.startswith("GIT_")
                 or name.startswith("GIT_CONFIG_") or name == "GIT_SSL_CAINFO")}
    # Where the job's other settings would reach Terraform too, the header that may publish is
    # given apart and added here, for this git only.
    key, header = (os.environ.get(name) for name in ("PUBLISH_GIT_KEY", "PUBLISH_GIT_HEADER"))
    if key and header:
        count = int(kept.get("GIT_CONFIG_COUNT", "0"))
        # git adds up the headers of all addresses that match, so an empty one takes away what
        # the job has for all of GitHub.
        for index, value in enumerate(("", header), count):
            kept[f"GIT_CONFIG_KEY_{index}"], kept[f"GIT_CONFIG_VALUE_{index}"] = key, value
        kept["GIT_CONFIG_COUNT"] = str(count + 2)
    return {**kept, "GIT_TERMINAL_PROMPT": "0", "GIT_LITERAL_PATHSPECS": "1"}


def _git(folder, *args, text=None):
    """What git prints. An error says only which command failed: git's own words may quote an
    address or a header."""
    settings = [word for name, value in _GIT_SETTINGS.items() for word in ("-c", f"{name}={value}")]
    try:
        done = subprocess.run(["git", "-C", str(folder), *settings, *args],
                              input=(text or "").encode("utf-8"), capture_output=True,
                              timeout=TIMEOUT, env=_git_environment())
    except subprocess.TimeoutExpired:
        raise SpecError([f"git {args[0]}: took more than {TIMEOUT} seconds"]) from None
    except OSError as error:
        raise SpecError([f"git: cannot be run ({error.strerror})"]) from None
    if done.returncode:
        raise SpecError([f"git {args[0]}: failed (exit status {done.returncode})"])
    return done.stdout.decode("utf-8", "surrogateescape")


def checkout_problems(folder, commit: str, names: list[str]) -> list[str]:
    """Why the files `names` in `folder` may not be those of `commit`."""
    try:
        top = _git(folder, "rev-parse", "--show-toplevel").removesuffix("\n")
        head = _git(folder, "rev-parse", "HEAD").strip()
    except SpecError:
        top = head = None
    if top is None or os.path.realpath(top) != os.path.realpath(folder):
        return ["the folder of this repository is not a checkout of it"]
    if head != commit:
        return ["the checkout of this repository is not at the commit of this run"]
    if _git(folder, "status", "--porcelain", "--untracked-files=all", "--ignored", "--", *names):
        return [f"{' or '.join(names)}: the files differ from the commit of this run"]
    return []


def _changed(records):
    """The record files of this cloud that differ from the last commit."""
    status = _git(records.folder, "status", "--porcelain", "-z", "--no-renames",
                  "--untracked-files=all", "--", records.cloud)
    names = [entry[3:] for entry in status.split("\0") if entry]
    changed = [name for name in names if re.fullmatch(f"{records.cloud}/{_RECORDS}", name)]
    problems = []
    for name in changed:
        try:
            whole = stat.S_ISREG(os.lstat(records.folder / name).st_mode)
        except OSError:
            whole = False
        if not whole:
            problems.append(f"{name}: is gone or not a file, so it is not published")
    if problems:
        raise SpecError(problems)
    return changed


def _is_ahead(folder):
    """Whether there are commits that an earlier publish could not send."""
    try:
        return _git(folder, "rev-list", "--count", f"{_REMOTE}..HEAD").strip() != "0"
    except SpecError:
        return True  # the checkout does not know the remote branch; a push finds out


def publish(records: Records, message: str) -> None:
    """Commit this cloud's changed records and push them to factory-published.

    `records.folder` is a checkout of that branch. Others publish at the same time, each files of
    its own, so when one was faster this goes on top of it and tries again.
    """
    folder = records.folder
    if (os.path.realpath(_git(folder, "rev-parse", "--show-toplevel").removesuffix("\n"))
            != os.path.realpath(folder)
            or _git(folder, "rev-parse", "--abbrev-ref", "HEAD").strip() != BRANCH):
        raise SpecError([f"the folder of the records is not a checkout of {BRANCH}"])
    changed = _changed(records)
    if changed:
        _git(folder, "add", "--", *changed)
        # Only these, whatever else is in the index.
        _git(folder, "commit", "--quiet", "--only", "--file=-", "--", *changed, text=message)
    elif not _is_ahead(folder):
        return
    for attempt in range(_RETRIES + 1):
        try:
            _git(folder, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
            return
        except SpecError:
            if attempt == _RETRIES:
                raise
        _pause(random.uniform(0, 2 ** attempt))  # so that the same ones do not meet again
        _git(folder, "fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{BRANCH}:{_REMOTE}")
        try:
            _git(folder, "rebase", "--quiet", "--no-autostash", _REMOTE)
        except SpecError:
            _abort_rebase(folder)
            raise SpecError([f"{BRANCH}: another run changed the same record, or the checkout has "
                             "other changes; nothing was published"]) from None


def _abort_rebase(folder):
    try:
        _git(folder, "rebase", "--abort")
    except SpecError:
        pass  # it had not begun


# ---- GitHub's API ----

class Run(Protocol):
    """`gh api` as a list of words in, the JSON it answers out, None if it answers nothing.

    A body is given beside the words, so that no process list shows it. Raises ApiError.
    """
    def __call__(self, argv: list[str], body: dict | None = None) -> object: ...


class ApiError(SpecError):
    """GitHub refused a request. Its answer may quote what was sent, so it is not kept."""

    def __init__(self, status: int, method: str, path: str):
        self.status = status
        super().__init__([f"GitHub: {method} {path}: failed (HTTP {status})"])


_QUOTED = r"(?:[A-Za-z0-9_.~-]|%[0-9A-F]{2})+"
_REF = rf"(?!\.{{1,2}}(?:/|\Z)){_QUOTED}(?:/(?!\.{{1,2}}(?:/|\Z)){_QUOTED})*"
_OUR_BRANCH = rf"cloud-factory/{_PATH}"
# Every method and address this module uses. The runner starts nothing else.
_ALLOWED = (
    ("GET", r"repositories/[0-9]+"),
    ("GET", rf"repos/{_REPO}"),
    ("PUT", rf"repos/{_REPO}/actions/oidc/customization/sub"),
    ("GET", rf"repos/{_REPO}/git/ref/heads/{_REF}"),
    ("GET", rf"repos/{_REPO}/contents/{_PATH}\?ref={_SHA}"),
    ("GET", rf"repos/{_REPO}/git/commits/{_SHA}"),
    ("POST", rf"repos/{_REPO}/git/(?:trees|commits|refs)"),
    ("PATCH", rf"repos/{_REPO}/git/refs/heads/{_OUR_BRANCH}"),
    ("GET", rf"repos/{_REPO}/pulls\?state=open&head={_NAME}:{_OUR_BRANCH}&per_page=100"),
    ("POST", rf"repos/{_REPO}/pulls"),
    ("PATCH", rf"repos/{_REPO}/pulls/[0-9]+"),
    ("GET", rf"repos/{_REPO}/issues\?state=open&sort=created&direction=asc&per_page=100"
            r"&page=[0-9]+"),
    ("POST", rf"repos/{_REPO}/issues"),
)
_KEPT = ("PATH", "HOME", "LANG", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy",
         "http_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")
_STATUS = re.compile(rb"HTTP/[0-9.]+ ([0-9]{3})")


def _argv(method, path, body):
    # The host is named, or gh would take it from its settings.
    return ["gh", "api", "--hostname", "github.com", "--method", method, path,
            *([] if body is None else ["--input", "-"])]


def _ask(api, method, path, body=None):
    argv = _argv(method, path, body)
    return api(argv) if body is None else api(argv, body)


def gh_runner() -> Run:
    """Runs `gh api` with the job's GH_TOKEN, for the requests in `_ALLOWED` only."""
    if not os.environ.get("GH_TOKEN"):
        # Without it gh would use whoever is signed in.
        raise SpecError(["GH_TOKEN: is not set; the job needs the token of a GitHub app"])
    env = {name: os.environ[name] for name in (*_KEPT, "GH_TOKEN") if name in os.environ}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")

    def run(argv, body=None):
        method, path = argv[5:7] if len(argv) >= 7 else ("", "")
        if argv != _argv(method, path, body) or not any(
                method == allowed and re.fullmatch(form, path) for allowed, form in _ALLOWED):
            raise SpecError(["gh: refused a request that the pipeline does not use"])
        shown = path.partition("?")[0]
        try:
            # With --include the first line is GitHub's status, whatever the answer holds.
            done = subprocess.run(
                [*argv, "--include"], capture_output=True, timeout=TIMEOUT, env=env,
                input=b"" if body is None else json.dumps(body).encode("utf-8"))
        except subprocess.TimeoutExpired:
            raise SpecError([f"GitHub: {method} {shown}: took more than {TIMEOUT} "
                             "seconds"]) from None
        except OSError:
            raise SpecError(["gh: is not installed or cannot be run"]) from None
        status = _STATUS.match(done.stdout)
        if status is None:
            raise SpecError([f"GitHub: {method} {shown}: gave no answer"])
        if done.returncode or not status[1].startswith(b"2"):
            raise ApiError(int(status[1]), method, shown)
        text = re.split(rb"\r?\n\r?\n", done.stdout, maxsplit=1)[1:]
        if not text or not text[0].strip():
            return None
        try:
            return json.loads(text[0])
        except (ValueError, RecursionError):
            # Without the cause, which holds the answer.
            raise SpecError([f"GitHub: {method} {shown}: did not answer JSON"]) from None

    return run


def _get(answer, *names, kind=str):
    """One value of an answer, which must be there."""
    value = answer
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    if type(value) is not kind:
        raise SpecError([f"GitHub: an answer lacks {'.'.join(names)}"])
    return value


def _list(answer):
    if not (isinstance(answer, list) and all(isinstance(entry, dict) for entry in answer)):
        raise SpecError(["GitHub: an answer is not a list"])
    return answer


# ---- text ----

_MOST_TEXT = 1000


def as_code(text: str) -> str:
    """A reason, name or ID from a spec as Markdown code, on one line and at most 1000 characters.

    Nothing in it can end the code, so no `@name`, `#1`, link or HTML in it does anything. Not for
    a table, where a `|` would still end the cell.
    """
    text = " ".join(text.split())
    if len(text) > _MOST_TEXT:
        text = text[:_MOST_TEXT] + "…"
    # What cannot be seen may change how the rest looks.
    text = "".join(
        char if unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Co", "Cn")
        else f"\\u{ord(char):04x}" if ord(char) < 0x10000 else f"\\U{ord(char):08x}"
        for char in text)
    if not text:
        return "`(empty)`"
    # Code ends at the next run of as many backticks as began it. The shortest that does not
    # occur, since very long ones do not count as code. The cut above keeps it short.
    runs = {len(run) for run in re.findall("`+", text)}
    fence = "`" * next(length for length in range(1, _MOST_TEXT) if length not in runs)
    space = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{space}{text}{space}{fence}"


def _title_problems(title):
    # GitHub may change such a title, and then it would not be found again.
    fits = (0 < len(title) <= 256 and title == title.strip() and title.isprintable())
    return [] if fits else ["the title must be one line of 1 to 256 characters"]


def _repo_problems(repo):
    return [] if re.fullmatch(_REPO, repo) else ["the repository must be written as owner/name"]


# ---- pull requests ----

def _differing(repo, files, commit, api):
    """The files that are not at `commit` with this text."""
    differing = {}
    for path, text in files.items():
        data = text.encode("utf-8")
        try:
            found = _ask(api, "GET", f"repos/{repo}/contents/{path}?ref={commit}")
        except ApiError as error:
            if error.status != 404:
                raise
            found = None
        # git's own hash, since GitHub leaves out the text of a large file.
        wanted = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        if not (isinstance(found, dict) and found.get("type") == "file"
                and found.get("sha") == wanted):
            differing[path] = text
    return differing


def head_of(repo: str, branch: str, api: Run) -> str | None:
    """The last commit of a branch, or None if there is no such branch."""
    try:
        answer = _ask(api, "GET", f"repos/{repo}/git/ref/heads/{quote(branch, safe='/')}")
    except ApiError as error:
        if error.status != 404:
            raise
        return None
    return _get(answer, "object", "sha")


def _commit(repo, parent, files, message, api):
    """One commit on top of `parent` that writes these files and leaves all others."""
    tree = _get(_ask(api, "GET", f"repos/{repo}/git/commits/{parent}"), "tree", "sha")
    tree = _get(_ask(api, "POST", f"repos/{repo}/git/trees", {
        "base_tree": tree,
        "tree": [{"path": path, "mode": "100644", "type": "blob", "content": text}
                 for path, text in files.items()]}), "sha")
    return _get(_ask(api, "POST", f"repos/{repo}/git/commits",
                     {"message": message, "tree": tree, "parents": [parent]}), "sha")


def _open_one(repo, repo_id, branch, api):
    """The open pull request from this branch, or None. A fork may have a branch of the name."""
    owner = repo.partition("/")[0]
    for pull in _list(_ask(api, "GET", f"repos/{repo}/pulls?state=open&head={owner}:{branch}"
                                       "&per_page=100")):
        source = _get(pull, "head", kind=dict)
        if (source.get("ref") == branch and isinstance(source.get("repo"), dict)
                and source["repo"].get("id") == repo_id):
            return pull
    return None


def open_pull_request(repo: str, branch: str, files: dict[str, str], title: str, body: str,
                      api: Run) -> str:
    """Propose these files, path to text, to the default branch, and give the address.

    An open pull request from `branch` is updated, and what others added to it stays. Without one
    the branch starts again from the default branch, so it must be `cloud-factory/<name>`. When
    the default branch already has the files, nothing is opened, and without an open one the
    address is "". Text from a spec goes into `body` through `as_code`.
    """
    problems = _repo_problems(repo) + _title_problems(title)
    if not re.fullmatch(_OUR_BRANCH, branch):
        problems.append("the branch must be named cloud-factory/<name>")
    if not files or not all(re.fullmatch(_PATH, path) and path.split("/")[0] != ".git"
                            for path in files):
        problems.append("the files must have paths inside the repository")
    if problems:
        raise SpecError(problems)
    about = _ask(api, "GET", f"repos/{repo}")
    default, repo_id = _get(about, "default_branch"), _get(about, "id", kind=int)
    if default == branch:
        raise SpecError([f"{repo}: its default branch is the factory's own branch {branch}"])
    try:
        base = head_of(repo, default, api)
    except ApiError as error:
        if error.status != 409:
            raise
        base = None
    if base is None:
        raise SpecError([f"{repo}: has no commit yet; add one, such as a README"])
    missing = _differing(repo, files, base, api)
    pull = _open_one(repo, repo_id, branch, api)
    if pull is None:
        if not missing:
            return ""
        commit = _commit(repo, base, missing, title, api)
        if head_of(repo, branch, api) is None:
            _ask(api, "POST", f"repos/{repo}/git/refs",
                 {"ref": f"refs/heads/{branch}", "sha": commit})
        else:  # left from one that was merged or closed
            _ask(api, "PATCH", f"repos/{repo}/git/refs/heads/{branch}",
                 {"sha": commit, "force": True})
        return _get(_ask(api, "POST", f"repos/{repo}/pulls",
                         {"title": title, "body": body, "head": branch, "base": default}),
                    "html_url")
    head = _get(pull, "head", "sha")
    # Also when the default branch has the files: merging an older text would undo them.
    missing = _differing(repo, files, head, api)
    if missing:
        commit = _commit(repo, head, missing, title, api)
        _ask(api, "PATCH", f"repos/{repo}/git/refs/heads/{branch}",
             {"sha": commit, "force": False})
    if (pull.get("title"), pull.get("body"), _get(pull, "base", "ref")) != (title, body, default):
        _ask(api, "PATCH", f"repos/{repo}/pulls/{_get(pull, 'number', kind=int)}",
             {"title": title, "body": body, "base": default})
    return _get(pull, "html_url")


# ---- delivering a handoff ----

_WORKFLOW = ".github/workflows/cloud-deploy.yml"


def _workflow_text(factory_repo, factory_tag):
    """The team's workflow, the same for all of its environments."""
    text = package_files("cloud_factory").joinpath("data", "team", "cloud-deploy.yml").read_text(
        encoding="utf-8")
    return text.replace("FACTORY_REPO", factory_repo).replace("FACTORY_TAG", factory_tag)


def _delivery_text(boundary, folder, factory_tag):
    """What the pull request says. It names nothing that Terraform gave."""
    return f"""\
The cloud factory built or changed the boundary {as_code(boundary.id)}: the {as_code(boundary.env)} \
environment of {as_code(boundary.app)} on {boundary.cloud}. This pull request brings

- `{folder}/handoff.yaml`: where and how you may build there. It holds no secrets.
- `{_WORKFLOW}`: checks and deploys your apps with release `{factory_tag}` of the factory. It is \
the same for all your environments, and the factory overwrites it.

### Next, for the team's coding agent

1. Read `handoff.yaml`. `catalog` lists what you may use, with the settings and notes of each \
item, and `guardrails` what is not allowed.
2. Write `{folder}/app.yaml` (`schema: app/v1`, `boundary: ./handoff.yaml`) and open a pull \
request with it. The workflow then checks it and shows the plan.
3. If nothing in `catalog` fits, `platform_team` in the handoff says where to discuss it and where \
to file the request.

The workflow needs the secrets `CLOUD_FACTORY_READER_APP_ID` and `CLOUD_FACTORY_READER_KEY`, which \
the platform team provides.

### What merging does

Merging puts both files on the default branch and starts the workflow there. It deploys every \
environment that has an `app.yaml`, and leaves out those that have none.

The factory has also changed what GitHub puts in the subject (`sub`) of this repository's sign-in \
tokens. Any other cloud sign-in of this repository that checks the subject must expect the new form.
"""


def _not_installed(boundary):
    print(f"note: {boundary.id}: the handoff is not delivered, because the factory's writer app is "
          f"not installed on {boundary.team_repo} or may not change it; the next run tries again",
          file=sys.stderr)


def _identity_problems(boundary, about):
    """Whether the repository with the ID is the one the request names. Whoever creates a deleted
    repository's name again gets another ID."""
    problems = []
    owner = about.get("owner") if isinstance(about, dict) else None
    ids = {"repository": about.get("id") if isinstance(about, dict) else None,
           "owner": owner.get("id") if isinstance(owner, dict) else None}
    for name, found in ids.items():
        if type(found) is not int or str(found) != boundary.team_repo_ids[name]:
            problems.append(f"{boundary.id}: team_repo_ids.{name}: is not the ID of the "
                            f"{name} at GitHub")
    # Letter case counts: the clouds compare the name in the sign-in subject exactly.
    if not problems and about.get("full_name") != boundary.team_repo:
        problems.append(f"{boundary.id}: team_repo: the repository with this ID has another name "
                        "at GitHub, or other upper and lower case; correct the request")
    return problems


def deliver(boundary: Boundary, handoff_text: str, factory_repo: str, factory_tag: str,
            api: Run) -> str | None:
    """Set up the team's repository and propose the handoff there.

    Gives the pull request's address, "" when the default branch already has everything, and None,
    with a note, when the writer app is not installed there: the boundary is then undelivered.
    `factory_repo` and `factory_tag` come from `caller`, so the team calls the release that ran.
    """
    problems = [*_repo_problems(factory_repo), *_repo_problems(boundary.team_repo)]
    if not re.fullmatch(_TAG, factory_tag):
        problems.append("the factory's release must be a tag such as v1.2.0")
    if problems:
        raise SpecError(problems)
    folder = f"deploy/{boundary.cloud}/{boundary.env}"
    try:
        about = _ask(api, "GET", f"repositories/{boundary.team_repo_ids['repository']}")
        problems = _identity_problems(boundary, about)
        if problems:
            raise SpecError(problems)
        # Before the pull request: a merge starts a deploy, which cannot sign in without it.
        _ask(api, "PUT", f"repos/{boundary.team_repo}/actions/oidc/customization/sub", {
            "use_default": False, "include_claim_keys": list(DEPLOY_CLAIMS),
            "use_immutable_subject": True})
    except ApiError as error:
        if error.status not in (403, 404):
            raise
        _not_installed(boundary)
        return None
    return open_pull_request(
        boundary.team_repo, f"cloud-factory/{boundary.cloud}-{boundary.env}",
        {f"{folder}/handoff.yaml": handoff_text,
         _WORKFLOW: _workflow_text(factory_repo, factory_tag)},
        f"Cloud boundary {boundary.id}: handoff and deploy workflow",
        _delivery_text(boundary, folder, factory_tag), api)


# ---- issues ----

_MOST_PAGES = 100


def open_issue(repo: str, title: str, body: str, api: Run) -> str:
    """Open an issue unless one with exactly this title is open, and give its address.

    An open one is left as it is. The title is how it is found again, so it holds IDs and dates
    only; text from a spec goes into `body` through `as_code`.
    """
    problems = _repo_problems(repo) + _title_problems(title)
    if problems:
        raise SpecError(problems)
    for page in range(1, _MOST_PAGES + 1):
        # The oldest first, so that a new one does not move the pages.
        found = _list(_ask(api, "GET", f"repos/{repo}/issues?state=open&sort=created"
                                       f"&direction=asc&per_page=100&page={page}"))
        for issue in found:
            # The list holds pull requests too.
            if "pull_request" not in issue and issue.get("title") == title:
                return _get(issue, "html_url")
        # Not at the first short page: GitHub may leave out entries.
        if not found:
            return _get(_ask(api, "POST", f"repos/{repo}/issues",
                             {"title": title, "body": body}), "html_url")
    raise SpecError([f"{repo}: has too many open issues to look through"])
