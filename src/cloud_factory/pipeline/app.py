"""The job in a team's repository: check its app, plan it, and deploy it from the default branch.

The team may try to get past this. So who called, the event, the branch and the commit come from
GitHub's signed token, the identity and the guardrails from the handoff that the factory published,
and of the team's own files only two are read. The team decides what its app spec says, and which
environment runs. Only the newest commit of the default branch is deployed, as GitHub's API names
it, so that running an old run again cannot take the app back.
"""
import json
import os
import posixpath
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from ..apps import check_app
from ..boundaries import Boundary, check_requests
from ..documents import load_yaml
from ..errors import SpecError
from ..inputs import about, company_at, gather, read_catalog
from ..render import render_app, to_tf_json
from ..schemas import validate
from . import common
from .common import Job, Unfinished, guarded, request_docs, unforeseen
from .github import Caller, as_code, caller, checkout_problems, head_of
from .plancheck import guardrail_problems
from .records import Records, is_plain
from .signin import signed_in
from .summary import plan_lines
from .terraform import Terraform

_DEPLOYS = ("push", "workflow_dispatch")
_MOST = 200  # problems in the summary
_NEWEST = "merge the factory's newest pull request, and ask the platform team if there is none"
_NEWER = ("a newer commit is on the default branch, and its own run deploys it. To go back, "
          "revert and merge.")
_RELEASE = re.compile(r"@refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)(?::|\Z)")


# ---- who called ----

def _begin(args) -> Job:
    """The job, once the token fits the environment and the company."""
    who = caller(common.OUTSIDE.token)
    if who.environment != args.env:
        raise SpecError([f"--env: is {args.env}, but the job runs in "
                         f"{who.environment or 'no environment'}"])
    folder, name = Path(args.company_folder), f"{args.cloud}/company.yaml"
    if not is_plain(folder, name):
        raise SpecError([f"{name}: is not in the company repo"])
    company = company_at(folder / name)
    problems = []
    if company["cloud"] != args.cloud:
        problems.append(f"cloud: is {company['cloud']}, but the spec is in the folder of "
                        f"{args.cloud}")
    if company["mirror"]["factory_repo"] != who.factory_repo:
        problems.append(f"mirror.factory_repo: is {company['mirror']['factory_repo']}, but the "
                        f"workflow calls {who.factory_repo}")
    if problems:
        raise SpecError(problems)
    now = common.OUTSIDE.now()
    return Job(caller=who, cloud=args.cloud, folder=folder, company=company, clones=args.catalog,
               records=Records(args.published, args.cloud), today=now.date(),
               at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _is_for(doc, who):
    """Whether this request, not yet checked, is of the caller's repository and environment."""
    environments = doc.get("environments")
    return (doc.get("team_repo_ids") == {"owner": who.owner_id, "repository": who.repository_id}
            and isinstance(environments, dict) and who.environment in environments)


def _boundary(job: Job) -> Boundary:
    """The caller's boundary. No message says anything of another team's: only the caller's own
    request is checked, so that a problem in another one neither shows nor stops this team."""
    who = job.caller
    try:
        docs = request_docs(job)
    except SpecError:
        raise SpecError(["the company's requests cannot be read; ask the platform "
                         "team"]) from None
    own = {name: doc for name, doc in docs.items() if _is_for(doc, who)}
    if not own:
        raise SpecError(["the company has no request that gives this repository the environment "
                         f"{who.environment} on {job.cloud}; ask the platform team for one"])
    if len(own) > 1:
        raise SpecError([f"more than one request gives this repository the environment "
                         f"{who.environment} on {job.cloud}, and they would share one folder; "
                         "ask the platform team"])
    boundary, = (boundary for boundary in check_requests(job.company, own, today=job.today)
                 if boundary.env == who.environment)
    if boundary.team_repo != who.repository:
        # The IDs fit, so it was renamed. The clouds compare the name too.
        raise SpecError([f"the request names {boundary.team_repo}, but this repository is "
                         f"{who.repository}; ask the platform team to change the request"])
    return boundary


def _default_branch(who: Caller) -> str:
    """The token does not name it. The runner writes this file, and no step of a team's workflow
    runs in this job."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        repository = event["repository"]
        id_, branch = repository["id"], repository["default_branch"]
    except (KeyError, TypeError, OSError, ValueError, RecursionError):
        id_ = branch = None
    if type(id_) is not int or str(id_) != who.repository_id or not (
            isinstance(branch, str) and branch):
        raise SpecError(["GITHUB_EVENT_PATH: is not an event of this repository that names its "
                         "default branch"])
    return branch


def _why_not(who: Caller) -> str | None:
    """Why this run only plans, as Markdown, or None if it deploys."""
    if who.event not in _DEPLOYS:
        return (f"the event {as_code(who.event)} only plans. A push to the default branch "
                "deploys, or a run started there by hand.")
    deploys = f"refs/heads/{_default_branch(who)}"
    if who.ref != deploys:
        return (f"{as_code(who.ref)} is not the default branch. Only {as_code(deploys)} is "
                "deployed.")
    return None


def _overtaken(who: Caller) -> str | None:
    """Why a run that would deploy does not, if its commit is no longer the newest. An old run
    that is started again still has the token of a push to the default branch."""
    branch = who.ref.removeprefix("refs/heads/")  # the default one, or `_why_not` said no
    head = head_of(who.repository, branch, common.OUTSIDE.api())
    if head is None:
        raise SpecError([f"GitHub: the default branch {as_code(branch)} of {who.repository} was "
                         "not found"])
    return None if head == who.commit else _NEWER


# ---- what it works from ----

def _published(job: Job, boundary: Boundary) -> dict:
    """The factory's own copy of the handoff, which every decision rests on."""
    path = job.records.handoff_path(boundary.id)
    if not path.exists():
        raise SpecError([f"the environment {boundary.env} is not ready yet: the factory has not "
                         "published its handoff"])
    doc = load_yaml(path)
    with about(path):
        validate(doc, "handoff")
    if any(doc["boundary"][name] != getattr(boundary, name)
           for name in ("cloud", "id", "app", "env")):
        raise SpecError([f"{path}: is not this environment's; ask the platform team"])
    return doc


def _trusted(job: Job, boundary: Boundary) -> str | None:
    """The token subject that the boundary trusts, as far as the records tell. After a run that
    did not end they do not: it may have changed the boundary or not."""
    if job.records.unfinished(boundary.id):
        return None
    try:
        subject = json.loads(job.records.attempt(boundary.id) or "")[
            "module"]["boundary"]["deploy_subject"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return subject if isinstance(subject, str) and _RELEASE.search(subject) else None


def _check_trust(who: Caller, trusted: str) -> None:
    """The cloud refuses a wrong subject anyway, but cannot say why."""
    owner, _, name = who.repository.partition("/")
    if not trusted.startswith(f"repo:{owner}@{who.owner_id}/{name}@{who.repository_id}"
                              f":environment:{who.environment}:job_workflow_ref:"
                              f"{who.factory_repo}/"):
        raise SpecError(["the environment does not trust this repository yet; ask the platform "
                         "team to run the factory for it"])
    release = _RELEASE.search(trusted)[1]
    if release != who.factory_tag:
        raise SpecError([f"this workflow calls the factory's release {who.factory_tag}, but the "
                         f"environment trusts only {release}; {_NEWEST}"])


def _team_files(args, job: Job, boundary: Boundary) -> tuple[dict, dict]:
    """The team's app spec and its copy of the handoff, as they are in the commit of this run."""
    folder = f"deploy/{job.cloud}/{boundary.env}"
    names = [f"{folder}/app.yaml", f"{folder}/handoff.yaml"]

    def read(name):
        if not is_plain(args.team_folder, name):
            raise SpecError([f"{name}: is not in this repository"])
        return load_yaml(args.team_folder / name)

    def commit():
        if job.caller.commit is None:
            raise SpecError(["GitHub's token: the claim sha is missing"])
        problems = checkout_problems(args.team_folder, job.caller.commit, names)
        if problems:
            raise SpecError(problems)

    app, handoff, _ = gather(*[lambda name=name: read(name) for name in names], commit)
    beside = app.get("boundary")
    if isinstance(beside, str) and posixpath.normpath(beside) != "handoff.yaml":
        # `cloud-factory app` would check against that file, and this job never does.
        raise SpecError([f"{names[0]}: boundary: must be ./handoff.yaml"])
    return app, handoff


# ---- plan and apply ----

@contextmanager
def _as_team(job: Job, published: dict) -> Iterator[Terraform]:
    """Terraform as the boundary's deploy identity."""
    identity = {**published["identity"], "cloud": job.cloud}
    if job.cloud == "azure":
        identity["subscription_id"] = published["boundary"]["cloud_id"]
    with (tempfile.TemporaryDirectory(prefix="cloud-factory-signin-") as folder,
          signed_in(identity, Path(folder), common.OUTSIDE.token) as env):
        yield common.OUTSIDE.terraform(os.environ.get("TERRAFORM") or "terraform", job.cloud, env)


def _listed(problems):
    lines = [f"- {as_code(problem)}" for problem in problems[:_MOST]]
    if len(problems) > _MOST:
        lines.append(f"- and {len(problems) - _MOST} more")
    return "\n".join(lines)


def _known(error):
    return (error if isinstance(error, SpecError) else unforeseen(error)).problems


def _deploy(terraform: Terraform, title: str, root: str, text: str, published: dict,
            why_not: str | None, hint: str | None,
            overtaken: Callable[[], str | None]) -> str:
    """Plan the app, and apply that same plan if nothing speaks against it. Markdown."""
    def result(*parts):
        return "\n\n".join((title, *parts)) + "\n"

    try:
        # A plan that is not applied needs no lock, and must not hold up one that is.
        plan = terraform.plan(text, lock=why_not is None)
    except Exception as error:
        problems = _known(error)
        if hint and any(problem.startswith("terraform init:") for problem in problems):
            problems = [*problems, hint]
        raise Unfinished(problems, result("**Not applied:** it could not be planned.",
                                          _listed(problems))) from None
    problems = guardrail_problems(published["boundary"]["cloud"], published["guardrails"],
                                  plan.doc)
    try:
        shown = "\n".join(plan_lines(root, plan.doc))
    except SpecError as error:  # it is not whole, and its counts could be too low
        problems = problems or error.problems
        shown = f"### {as_code(root)}\n\nThe plan cannot be shown."
    if problems:
        raise Unfinished(problems, result("**Not applied:** the plan breaks a guardrail or cannot "
                                          "be checked.", _listed(problems), shown))
    if why_not is not None:
        return result(f"**Not applied:** {why_not}", shown)
    try:
        newer = overtaken()  # asked again: the plan took a while
    except Exception as error:
        problems = _known(error)
        raise Unfinished(problems, result(
            "**Not applied:** GitHub could not say whether this is still the newest commit.",
            _listed(problems), shown)) from None
    if newer is not None:
        return result(f"**Not applied:** while this run planned, {newer}", shown)
    try:
        terraform.apply(plan)
    except Exception as error:
        problems = _known(error)
        raise Unfinished(problems, result(
            "**The apply failed**, and may have made a part of the changes. The next run plans "
            "what is left.", _listed(problems), shown)) from None
    return result("**Applied.**", shown)


@guarded
def app(args) -> str:
    """Check and plan the caller's app, and deploy it from the default branch."""
    job = _begin(args)
    who = job.caller
    boundary = _boundary(job)
    why_not = _why_not(who)
    published = _published(job, boundary)
    trusted = _trusted(job, boundary)
    if trusted is not None:
        _check_trust(who, trusted)
    (spec, handoff), approved = gather(lambda: _team_files(args, job, boundary),
                                       lambda: read_catalog(job.company, job.clones))
    folder = f"deploy/{job.cloud}/{boundary.env}"
    if handoff != published:
        raise SpecError([f"{folder}/handoff.yaml: is not what the factory published last; "
                         f"{_NEWEST}"])
    uses = check_app(spec, handoff, published, approved, job.company, job.today)
    text = to_tf_json(render_app(published, uses))
    hint = None if trusted is not None else (
        "if the sign-in failed, the environment may trust another release of the factory than "
        f"{who.factory_tag}; {_NEWEST}")
    if why_not is None:  # only a run that would deploy asks GitHub
        why_not = _overtaken(who)
    with _as_team(job, published) as terraform:
        return _deploy(terraform, f"## Cloud factory: {as_code(folder)}", f"{boundary.id}/app",
                       text, published, why_not, hint, lambda: _overtaken(who))
