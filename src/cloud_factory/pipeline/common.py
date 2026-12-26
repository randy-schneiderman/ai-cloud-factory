"""What every job of the factory starts with: who called, the company's files, and Terraform signed
in as the factory.

The company's files come from two checkouts of its repo: main, and the branch factory-published.
Neither is read through a link.
"""
import os
import stat
import tempfile
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import wraps
from pathlib import Path

from ..boundaries import Boundary, check_requests
from ..documents import load_yaml
from ..errors import SpecError
from ..inputs import about, company_at, gather
from ..schemas import validate
from .azure_role import signed_in_az
from .github import Caller, Run, caller, company_repo, gh_runner, publish
from .records import Records, is_plain
from .signin import Environment, Token, github_token, signed_in
from .terraform import Terraform

MAIN = "refs/heads/main"  # the company repo's default branch, by contract
MAY_APPLY = ("push", "schedule", "workflow_dispatch")
NEWEST = "merge the factory's newest pull request, and ask the platform team if there is none"
# The variables that name the factory's own identity, and the field each one fills.
_IDENTITY = {
    "aws": {"FACTORY_DEPLOY_AS": "deploy_as"},
    "azure": {"FACTORY_DEPLOY_AS": "deploy_as", "FACTORY_TENANT_ID": "tenant_id",
              "FACTORY_SUBSCRIPTION_ID": "subscription_id"},
    "gcp": {"FACTORY_DEPLOY_AS": "deploy_as", "FACTORY_PROVIDER": "provider",
            "FACTORY_PROJECT": "project"},
}


@dataclass(frozen=True)
class Outside:
    """All that a job reaches outside its folders. Tests put stand-ins here."""
    token: Token = github_token
    terraform: Callable = Terraform
    api: Callable[[], Run] = gh_runner
    publish: Callable[[Records, str], None] = publish
    az: Callable = signed_in_az
    wait: Callable[[int], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


OUTSIDE = Outside()


class Unfinished(SpecError):
    """Something failed, and there is still a result to show."""

    def __init__(self, problems: list[str], output: str):
        super().__init__(problems)
        self.output = output


def unforeseen(error: Exception) -> SpecError:
    """An error that no check foresaw. It names the place and not the error's own text, which may
    hold a value."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return SpecError([f"cloud-factory: unexpected error ({type(error).__name__} at "
                      f"{Path(last.filename).name}:{last.lineno})"])


def guarded(function):
    """Make every error of `function` a SpecError."""
    @wraps(function)
    def run(*args, **settings):
        try:
            return function(*args, **settings)
        except SpecError:
            raise
        except Exception as error:
            raise unforeseen(error) from None
    return run


@dataclass(frozen=True)
class Job:
    caller: Caller
    cloud: str
    folder: Path  # the checkout of the company repo's main branch
    company: dict  # the effective settings
    clones: dict  # the catalog's checkouts, by the name of their source
    records: Records
    today: date
    at: str  # when it began. Later than `today` would claim more than what was applied

    @property
    def spec(self) -> Path:
        return self.folder / self.cloud / "company.yaml"


def _caller_problems(who, company, cloud, applies):
    """Why this run may not work for this company. Everything here is from GitHub's signed token,
    so a changed workflow file does not get past it."""
    problems = []
    if company["cloud"] != cloud:
        problems.append(f"cloud: is {company['cloud']}, but the spec is in the folder of {cloud}")
    if who.factory_tag != f"v{company['factory_version']}":
        problems.append(f"factory_version: is {company['factory_version']}, but the workflow "
                        f"calls the factory's release {who.factory_tag}")
    if who.factory_repo != company["mirror"]["factory_repo"]:
        problems.append(f"mirror.factory_repo: is {company['mirror']['factory_repo']}, but the "
                        f"workflow calls {who.factory_repo}")
    if who.repository != company_repo(who):
        problems.append(f"this repository is {who.repository}; the factory runs only for "
                        f"{company_repo(who)}")
    if applies and who.event not in MAY_APPLY:
        problems.append(f"the event {who.event} may not apply anything; only "
                        f"{', '.join(MAY_APPLY)} may")
    if applies and who.ref != MAIN:
        problems.append(f"the ref {who.ref} may not apply anything; only {MAIN} may")
    return problems


def other_release(called: str, but: str) -> str:
    """What a team reads when its workflow is of another release than it has to be."""
    return f"this workflow calls the factory's release {called}, but {but}; {NEWEST}"


def company_for_run(path: Path) -> dict:
    """`company_at`, but a team whose workflow is of another release than the company is told what
    to do about it. The platform team is told the releases, as ever."""
    try:
        return company_at(path)
    except SpecError:
        doc = load_yaml(path)
        version = doc.get("factory_version") if isinstance(doc, dict) else None
        try:
            who = caller(OUTSIDE.token)
        except SpecError:  # not in a job
            who = None
        if (who is None or who.repository == company_repo(who) or not isinstance(version, str)
                or who.factory_tag == f"v{version}"):
            raise
        raise SpecError([other_release(who.factory_tag, "the company uses another")]) from None


def begin(args, *, applies: bool = False) -> Job:
    """The job that the arguments describe, once its caller may run it.

    `applies` is for a job that changes something: it runs from main only.
    """
    who = caller(OUTSIDE.token)
    folder = Path(args.company_folder)
    name = f"{args.cloud}/company.yaml"
    if not is_plain(folder, name):
        raise SpecError([f"{name}: is not in the company repo"])
    company = company_at(folder / name)
    problems = _caller_problems(who, company, args.cloud, applies)
    if problems:
        raise SpecError(problems)
    now = OUTSIDE.now()
    return Job(caller=who, cloud=args.cloud, folder=folder, company=company, clones=args.catalog,
               records=Records(args.published, args.cloud), today=now.date(),
               at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))


def request_docs(job: Job) -> dict[str, dict]:
    """Every request by its name in the company repo, such as aws/requests/orders.yaml."""
    folder = f"{job.cloud}/requests"
    if not is_plain(job.folder, folder, stat.S_ISDIR):
        return {}
    names = sorted(f"{folder}/{entry.name}" for entry in (job.folder / folder).iterdir()
                   if entry.name.endswith(".yaml"))

    def read(name):
        is_plain(job.folder, name)  # refuses a link
        return load_yaml(job.folder / name)

    return dict(zip(names, gather(*[lambda name=name: read(name) for name in names])))


def read_requests(job: Job) -> tuple[list[Boundary], dict[str, str]]:
    """Every boundary asked for, and the request file of each by its ID. All requests are checked
    together."""
    docs = request_docs(job)
    boundaries = check_requests(job.company, docs, today=job.today)
    files = {(doc["app"], env): name for name, doc in docs.items() for env in doc["environments"]}
    return boundaries, {b.id: files[b.app, b.env] for b in boundaries}


def read_approvals(job: Job) -> dict | None:
    """The content of approvals.yaml, or None without one."""
    name = f"{job.cloud}/approvals.yaml"
    if not is_plain(job.folder, name):
        return None
    doc = load_yaml(job.folder / name)
    with about(name):
        validate(doc, "approvals")
    return doc


def _identity(cloud):
    """The factory's own identity, from the variables of the job's environment."""
    fields = _IDENTITY[cloud]
    # GitHub gives a variable that nobody set as an empty text.
    problems = [f"{name}: is not set; add it to the variables of the job's GitHub environment"
                for name in fields if not os.environ.get(name)]
    if problems:
        raise SpecError(problems)
    return {"cloud": cloud, "auth": "oidc",
            **{field: os.environ[name] for name, field in fields.items()}}


@dataclass(frozen=True)
class SignedIn:
    """Terraform as the factory, and what az needs to sign in as well."""
    terraform: Terraform
    identity: dict
    env: Environment


@contextmanager
def as_factory(job: Job) -> Iterator[SignedIn]:
    identity = _identity(job.cloud)
    # Never a root's folder: Terraform makes one of its own for each.
    with (tempfile.TemporaryDirectory(prefix="cloud-factory-signin-") as folder,
          signed_in(identity, Path(folder), OUTSIDE.token) as env):
        binary = os.environ.get("TERRAFORM") or "terraform"
        yield SignedIn(OUTSIDE.terraform(binary, job.cloud, env), identity, env)
