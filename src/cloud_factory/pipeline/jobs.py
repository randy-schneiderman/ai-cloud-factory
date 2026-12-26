"""The factory's jobs but the last, which is in report.py: check, list, foundation and boundary.

Only a saved plan is applied, the one that was checked. One that deletes something waits for a
second approval. A boundary's handoff goes out only after both of its applies in the same run
succeeded, since Terraform keeps the last good outputs after a failed one.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from ..boundaries import Boundary
from ..documents import dump_yaml
from ..errors import SpecError
from ..handoff import build_handoff
from ..inputs import foundation_parts, gather, output_values, place_ids, read_catalog
from ..render import render_account, render_boundary, render_foundation, to_tf_json
from . import common
from .approvals import needs_approval
from .azure_role import WAIT, clear_leftover_role
from .common import (Job, SignedIn, Unfinished, as_factory, begin, guarded, read_approvals,
                     read_requests, unforeseen)
from .github import as_code, deliver
from .summary import plan_lines
from .terraform import Plan, Terraform
from .work import due, fingerprint


# ---- check ----

def _source_problems(company):
    """Terraform fetches the catalog with a token that goes into https requests only."""
    return [f"catalog.sources[{index}].url: must start with https://; the pipelines have no ssh key"
            for index, source in enumerate(company["catalog"]["sources"])
            if not source["url"].startswith("https://")]


@guarded
def check(args) -> str:
    """Check the specs and show what a merge would do to the foundation and the accounts. This
    only reads, without a lock: the identity of a pull request may not write."""
    job = begin(args)
    problems = _source_problems(job.company)
    try:
        (approved, documents), (boundaries, _), _ = gather(
            lambda: foundation_parts(job.spec, job.company, job.clones),
            lambda: read_requests(job), lambda: read_approvals(job))
    except SpecError as error:
        raise SpecError(problems + error.problems) from error
    if problems:
        raise SpecError(problems)
    foundation = to_tf_json(render_foundation(job.company, approved, documents))
    wanted = due(job.company, boundaries, approved, job.records, job.today, everything=False)
    parts = [["## Cloud factory: what merging this would do", "",
              "What a plan would delete, replace or forget needs a second approval after the "
              "merge."]]

    def show(root, text, terraform):
        try:
            parts.append(plan_lines(root, terraform.plan(text(), lock=False).doc))
        except SpecError as error:
            problems.extend(f"{root}: {problem}" for problem in error.problems)
            parts.append([f"### {as_code(root)}", "", "This could not be planned:", "",
                          *(f"- {as_code(problem)}" for problem in error.problems)])

    with as_factory(job) as factory:
        show("foundation", lambda: foundation, factory.terraform)
        places = {}
        if wanted:
            outputs = output_values(factory.terraform.outputs(foundation), "foundation")
            # Before the very first apply there are none.
            places = place_ids(outputs, "foundation") if outputs else {}
        for boundary in wanted:
            root = f"{boundary.id}/account"
            if boundary.place in places:
                show(root, lambda b=boundary: to_tf_json(
                    render_account(job.company, b, places, approved, job.today)),
                    factory.terraform)
            else:
                parts.append([f"### {as_code(root)}", "", "Planned after the merge: its place "
                              f"{as_code(boundary.place)} does not exist yet."])
    parts.append(["What is inside the boundaries is planned after the merge, too."] if wanted
                 else ["No boundary needs a run."])
    text = "\n\n".join("\n".join(part) for part in parts) + "\n"
    if problems:
        raise Unfinished(problems, text)
    return text


# ---- list ----

@guarded
def list_due(args) -> str:
    """The boundaries to run, as JSON for the workflow's matrix."""
    job = begin(args)
    approved, (boundaries, files) = gather(
        lambda: read_catalog(job.company, job.clones), lambda: read_requests(job))
    found = due(job.company, boundaries, approved, job.records, job.today,
                everything=args.everything)
    return json.dumps([{"id": boundary.id, "request": files[boundary.id], "env": boundary.env}
                       for boundary in found]) + "\n"


# ---- applying ----

class _Stopped(Exception):
    """The plan deletes something that nobody approved yet."""

    def __init__(self, entry):
        super().__init__()
        self.entry = entry


@dataclass
class _At:
    """The root that a job is at, for its result."""
    root: str


def _applied(terraform: Terraform, root: str, text: str, approvals: dict | None,
             before: Callable[[Plan], None] = lambda plan: None) -> dict:
    """Plan the root, and apply that same plan if it may be. The outputs' values. `before` runs
    once it is sure that the plan will be applied."""
    plan = terraform.plan(text)
    entry = needs_approval(root, plan, approvals)
    if entry is not None:
        raise _Stopped(entry)
    before(plan)
    return output_values(terraform.apply(plan), root)


def _with_result(path, root, work) -> str:
    """Run `work`, write how it ended to the file `path` and say it.

    `work` gets an `_At`, and returns the problems of what comes after its last apply.
    """
    file, at = Path(path), _At(root)
    status, approve = "applied", []
    try:
        problems = work(at)
    except _Stopped as stop:
        status, approve, problems = "stopped", [stop.entry], []
    except Exception as error:
        known = error if isinstance(error, SpecError) else unforeseen(error)
        status, problems = "failed", known.problems
    file.write_text(json.dumps({"root": at.root, "status": status, "approve": approve,
                                "problems": problems}, indent=2) + "\n", encoding="utf-8")
    if problems:
        raise SpecError([f"{at.root}: {problem}" for problem in problems])
    return f"{at.root}: {status}\n"


@guarded
def foundation(args) -> str:
    """Apply the organization's root."""
    def work(at):
        job = begin(args, applies=True)
        (approved, documents), approvals = gather(
            lambda: foundation_parts(job.spec, job.company, job.clones),
            lambda: read_approvals(job))
        text = to_tf_json(render_foundation(job.company, approved, documents))
        with as_factory(job) as factory:
            _applied(factory.terraform, at.root, text, approvals)
        return []

    return _with_result(args.result, "foundation", work)


# ---- one boundary ----

def _asked_for(job, args):
    """The boundary of `--request` and `--env`. The request is one of the company's own files, and
    all of them are checked, since no two may share an ID."""
    boundaries, files = read_requests(job)
    if args.request not in files.values():
        raise SpecError([f"--request: {args.request} is not one of {job.cloud}/requests/*.yaml"])
    for boundary in boundaries:
        if files[boundary.id] == args.request and boundary.env == args.env:
            return boundary
    raise SpecError([f"--env: {args.request} has no environment {args.env}"])


def _subject(root_text, where):
    """The token subject that a boundary root trusts."""
    try:
        subject = json.loads(root_text)["module"]["boundary"]["deploy_subject"]
    except (ValueError, KeyError, TypeError, RecursionError):
        subject = None
    if not isinstance(subject, str):
        raise SpecError([f"{where}: is not a boundary root with a deploy_subject"])
    return subject


def _role_assignments(plan_doc):
    """The IDs of the azure role assignments in the state, as the plan has just read it."""
    found = set()

    def walk(module):
        for resource in module.get("resources", []):
            if resource["type"] == "azurerm_role_assignment" and resource["mode"] == "managed":
                id_ = resource["values"].get("id")
                if not (isinstance(id_, str) and id_):
                    # Left out, it would count as not in the state and be deleted.
                    raise SpecError([f"{resource['address']}: has no ID in the state"])
                found.add(id_)
        for child in module.get("child_modules", []):
            walk(child)

    # Neither part is there while the state is empty.
    walk(plan_doc.get("prior_state", {}).get("values", {}).get("root_module", {}))
    return found


class _Boundary:
    """One boundary's own root, and the records of it."""

    def __init__(self, job: Job, boundary: Boundary, factory: SignedIn, approvals: dict | None):
        self.job, self.boundary, self.factory = job, boundary, factory
        self.approvals = approvals
        # Before this run writes anything.
        self.unfinished = job.records.unfinished(boundary.id)
        self.last = job.records.attempt(boundary.id)

    def publish(self, what):
        common.OUTSIDE.publish(self.job.records, f"{self.boundary.id}: {what}")

    def apply(self, root, text, cloud_id):
        """Apply the boundary root, and give its outputs. On azure, first what an unfinished run
        left."""
        if self.job.cloud == "azure" and self.unfinished:
            where = f"the last attempt of {self.boundary.id}"
            if _subject(self.last, where) != _subject(text, root):
                # That run may have died with the lock off and part of the old trust in place. Only
                # its own root is sure to take the deploy role away before anything else changes.
                self._apply_one(root, self.last, cloud_id)
        return self._apply_one(root, text, cloud_id)

    def _apply_one(self, root, text, cloud_id):
        def before(plan):
            # Published first: a run that dies from here on is then known to be unfinished.
            self.job.records.write_attempt(self.boundary.id, text)
            self.publish("attempt")
            if self.job.cloud == "azure":
                self._clear_role(plan, cloud_id)

        outputs = _applied(self.factory.terraform, root, text, self.approvals, before)
        self.unfinished = False
        return outputs

    def _clear_role(self, plan, cloud_id):
        in_state = _role_assignments(plan.doc)
        az = common.OUTSIDE.az(self.factory.identity, self.factory.env, common.OUTSIDE.token)
        cleared = clear_leftover_role(self.boundary.id, cloud_id, in_state, az,
                                      common.OUTSIDE.wait)
        if self.unfinished and not cleared:
            # The run that died may have deleted the role and not waited long enough.
            common.OUTSIDE.wait(WAIT)


def _hand_over(job, own, handoff_text, api):
    """Deliver the handoff. The boundary itself is applied and recorded whatever comes of it, so
    this gives problems and does not raise."""
    try:
        address = deliver(own.boundary, handoff_text, job.caller.factory_repo,
                          job.caller.factory_tag, api)
        if address is not None:  # "" when the team has it already
            job.records.mark_delivered(own.boundary.id)
            own.publish("delivered")
    except SpecError as error:
        return [f"applied, but its handoff is not delivered: {problem}"
                for problem in error.problems]
    return []


@guarded
def boundary(args) -> str:
    """Apply one boundary's two roots, then publish and deliver its handoff."""
    # What fails before the boundary is known writes none, and an older one must not stand for it.
    args.result.unlink(missing_ok=True)
    job = begin(args, applies=True)
    target = _asked_for(job, args)
    return _with_result(args.result, f"{target.id}/account", partial(_build, job, target))


def _build(job, target, at):
    (approved, documents), approvals = gather(
        lambda: foundation_parts(job.spec, job.company, job.clones),
        lambda: read_approvals(job))
    api = common.OUTSIDE.api()  # without a token for it, nothing begins
    company, today = job.company, job.today
    with as_factory(job) as factory:
        terraform = factory.terraform
        foundation_text = to_tf_json(render_foundation(company, approved, documents))
        places = place_ids(output_values(terraform.outputs(foundation_text), "foundation"),
                           "foundation")
        own = _Boundary(job, target, factory, approvals)
        account = _applied(terraform, at.root, to_tf_json(
            render_account(company, target, places, approved, today)), approvals)
        text = to_tf_json(render_boundary(company, target, account, approved, today))
        at.root = f"{target.id}/boundary"
        outputs = own.apply(at.root, text, account["cloud_id"])
    handoff = dump_yaml(build_handoff(company, target, account, outputs, approved, today))
    job.records.write_applied(target.id, fingerprint(company, target, approved, today), handoff,
                              job.at)
    own.publish("applied")
    return _hand_over(job, own, handoff, api)
