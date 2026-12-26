"""The factory's jobs but the last, which is in report.py: check, list, foundation, boundary and
handover.

Only a saved plan is applied, the one that was checked. One that deletes something waits for a
second approval. A boundary's handoff goes out only after both of its applies in the same run
succeeded, since Terraform keeps the last good outputs after a failed one.

A boundary's job has two steps, `boundary` and `handover`, because a GitHub app token lives one
hour and applying may take longer. The workflow makes a fresh one between them.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from ..boundaries import Boundary
from ..company import load_defaults
from ..documents import dump_yaml, load_yaml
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
from .records import NO_FINGERPRINT, is_plain
from .report import left_behind, read_result
from .summary import plan_lines
from .terraform import Plan, Terraform
from .work import due, fingerprint

MOST_PLANNED = 40  # accounts that one check plans. A new release of the factory makes all due
# How `boundary` leaves its result, and what `handover` looks for.
NOT_HANDED_OVER = "applied, but not handed over yet"


# ---- check ----

def _source_problems(company):
    """Terraform fetches the catalog with a token that goes into https requests only."""
    return [f"catalog.sources[{index}].url: must start with https://; the pipelines have no ssh key"
            for index, source in enumerate(company["catalog"]["sources"])
            if not source["url"].startswith("https://")]


@guarded
def _sources_on_main(base, name):
    """The name and address of each catalog that the file `name` of the checkout `base` lists.

    Nothing else is read or checked: main is written for the release that it names, and a pull
    request that upgrades the factory runs the checks of the next one.
    """
    if not is_plain(base, name):
        return []
    catalog = load_yaml(base / name).get("catalog")
    sources = catalog.get("sources") if isinstance(catalog, dict) else None
    if not (isinstance(sources, list) and all(
            isinstance(source, dict) and isinstance(source.get("name"), str)
            and isinstance(source.get("url"), str) for source in sources)):
        return []
    return [(source["name"], source["url"]) for source in sources]


def _new_sources(job, base):
    """The catalogs of `job` that are not approved: main does not name them with the same name and
    address, and the running release does not bring them itself."""
    try:
        known = _sources_on_main(base, f"{job.cloud}/company.yaml")
    except SpecError:
        known = []
    # As company_at combines them: what the file does not say comes from the defaults.
    known += [(source["name"], source["url"])
              for source in load_defaults(job.cloud)["catalog"].get("sources", [])]
    return [source for source in job.company["catalog"]["sources"]
            if (source["name"], source["url"]) not in known]


def _no_request(ids):
    """What `check` says of boundaries that were built and that nothing asks for any more."""
    if not ids:
        return []
    return ["### Boundaries with no request", "",
            "The factory built or tried these, and no request asks for them. Nothing is removed "
            "in the cloud, but the factory no longer runs them, so an exception that ends stays "
            "in force there. Put the request back: retiring a boundary is not built yet.", "",
            *(f"- {as_code(id_)}" for id_ in ids)]


def _not_planned(new):
    """What `check` shows in place of the plans."""
    return "\n".join([
        "## Cloud factory: what merging this would do", "",
        "Nothing was planned here. Planning runs the code of the catalogs, and main does not "
        "name these yet, or its list of catalogs cannot be read:", "",
        *(f"- {as_code(source['name'])}: {as_code(source['url'])}" for source in new), "",
        "The specs were checked. The plan comes after the merge."]) + "\n"


_AS_NEW = ("Planned as new: the factory has no record of this boundary yet. An account that an "
           "earlier run already made shows as new here too; the plan after the merge shows what "
           "really changes.")


def _planned_as_new(root_text):
    """The root with a local state in place of the cloud's, so that its plan reads and writes
    nothing remote. Where a root has no state yet, Terraform writes an empty one on azure and gcp,
    also with -lock=false, and the identity of a pull request may not write."""
    doc = json.loads(root_text)
    doc["terraform"]["backend"] = {"local": {}}
    return to_tf_json(doc)


@guarded
def check(args) -> str:
    """Check the specs and show what a merge would do to the foundation and the accounts. This
    only reads, without a lock: the identity of a pull request may not write.

    Terraform loads the catalogs' modules, which can run code. So nothing is planned unless main,
    which was approved, names every catalog.
    """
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
    gone = _no_request(left_behind(job, {boundary.id for boundary in boundaries}))
    new = _new_sources(job, args.base)
    if new:
        return _not_planned(new) + ("\n" + "\n".join(gone) + "\n" if gone else "")
    parts = [["## Cloud factory: what merging this would do", "",
              "What a plan would delete, replace or forget needs a second approval after the "
              "merge."]]
    if gone:
        parts.append(gone)

    def show(root, text, terraform, note=()):
        try:
            parts.append([*plan_lines(root, terraform.plan(text(), lock=False).doc), *note])
        except SpecError as error:
            problems.extend(f"{root}: {problem}" for problem in error.problems)
            parts.append([f"### {as_code(root)}", "", "This could not be planned:", "",
                          *(f"- {as_code(problem)}" for problem in error.problems)])

    with as_factory(job) as factory:
        show("foundation", lambda: foundation, factory.terraform)
        places, planned, left_out = {}, 0, 0
        if wanted:
            outputs = output_values(factory.terraform.outputs(foundation), "foundation")
            # Before the very first apply there are none.
            places = place_ids(outputs, "foundation") if outputs else {}
        for boundary in wanted:
            root = f"{boundary.id}/account"
            if boundary.place not in places:
                parts.append([f"### {as_code(root)}", "", "Planned after the merge: its place "
                              f"{as_code(boundary.place)} does not exist yet."])
            elif planned < MOST_PLANNED:
                planned += 1
                # The account goes first, so it may be there without either record.
                new = (job.records.applied(boundary.id) is None
                       and job.records.attempt(boundary.id) is None)

                def text(b=boundary, new=new):
                    root_text = to_tf_json(
                        render_account(job.company, b, places, approved, job.today))
                    return _planned_as_new(root_text) if new else root_text

                show(root, text, factory.terraform, ["", _AS_NEW] if new else [])
            else:
                left_out += 1
    if left_out:
        more = ("account is due and not planned here: it is" if left_out == 1
                else "accounts are due and not planned here: they are")
        parts.append([f"{left_out} more {more} planned after the merge."])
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
    waiting: bool = False  # applied, and left for `handover`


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


def _write_result(file, root, status, approve, problems):
    file.write_text(json.dumps({"root": root, "status": status, "approve": approve,
                                "problems": problems}, indent=2) + "\n", encoding="utf-8")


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
    if at.waiting:
        # Failed until `handover` is done, so that a job that dies here never looks good. It is no
        # error, so that the next step runs.
        _write_result(file, at.root, "failed", [], [NOT_HANDED_OVER])
        return f"{at.root}: {NOT_HANDED_OVER}\n"
    _write_result(file, at.root, status, approve, problems)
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
            _publish(self.job, self.boundary.id, "attempt")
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


@guarded
def boundary(args) -> str:
    """Apply one boundary's two roots, and leave its handoff for `handover` to publish."""
    # What fails before the boundary is known writes none, and an older one must not stand for it.
    args.result.unlink(missing_ok=True)
    job = begin(args, applies=True)
    target = _asked_for(job, args)
    return _with_result(args.result, f"{target.id}/account", partial(_build, job, target))


def _build(job, target, at):
    (approved, documents), approvals = gather(
        lambda: foundation_parts(job.spec, job.company, job.clones),
        lambda: read_approvals(job))
    company, today = job.company, job.today
    with as_factory(job) as factory:
        terraform = factory.terraform
        foundation_text = to_tf_json(render_foundation(company, approved, documents))
        places = place_ids(output_values(terraform.outputs(foundation_text), "foundation"),
                           "foundation")
        own = _Boundary(job, target, factory, approvals)
        built_from = fingerprint(company, target, approved, today)

        def changing(plan):
            # The account may take a change that the boundary then never gets. If the change is
            # taken back, the old record would fit again, and nothing would take it out of the
            # account. So first the record stops fitting.
            record = job.records.applied(target.id)
            if record and record["fingerprint"] not in (built_from, NO_FINGERPRINT):
                job.records.mark_changing(target.id)
                _publish(job, target.id, "changing")

        account = _applied(terraform, at.root, to_tf_json(
            render_account(company, target, places, approved, today)), approvals, changing)
        text = to_tf_json(render_boundary(company, target, account, approved, today))
        at.root = f"{target.id}/boundary"
        outputs = own.apply(at.root, text, account["cloud_id"])
    handoff = dump_yaml(build_handoff(company, target, account, outputs, approved, today))
    job.records.write_applied(target.id, built_from, handoff, job.at)
    at.waiting = True
    return []


# ---- the second step ----

def _publish(job, id_, what):
    common.OUTSIDE.publish(job.records, f"{id_}: {what}")


@guarded
def _deliver(job, target, handoff_text):
    address = deliver(target, handoff_text, job.caller.factory_repo, job.caller.factory_tag,
                      common.OUTSIDE.api())
    if address is None:  # "" when the team has it already
        raise SpecError(["the factory's writer app is not installed on "
                         f"{target.team_repo} or may not change it; the next run tries again"])
    job.records.mark_delivered(target.id)
    _publish(job, target.id, "delivered")


def _hand_over(job, target):
    """Publish what `boundary` recorded, then deliver the handoff. The boundary itself is applied
    and recorded whatever comes of the delivery, so that gives problems and does not raise."""
    if job.records.applied(target.id) is None or job.records.unfinished(target.id):
        raise SpecError(["applied, but the checkout of factory-published holds no record of this "
                         "apply; it must be the one that `boundary` wrote to"])
    handoff = job.records.handoff(target.id)
    try:
        guarded(_publish)(job, target.id, "applied")
    except SpecError as error:
        raise SpecError([f"applied, but not published: {problem}"
                         for problem in error.problems]) from error
    try:
        _deliver(job, target, handoff)
    except SpecError as error:
        return [f"applied, but its handoff is not delivered: {problem}"
                for problem in error.problems]
    return []


@guarded
def handover(args) -> str:
    """Publish and deliver the handoff of the boundary that `boundary` has just applied."""
    job = begin(args, applies=True)
    target = _asked_for(job, args)
    file, root = Path(args.result), f"{target.id}/boundary"
    if not is_plain(file.parent, file.name):
        return f"{target.id}: no result, so there is nothing to hand over\n"
    result = read_result(file.parent, file.name)
    if result["root"].partition("/")[0] != target.id:
        raise SpecError([f"--result: is the result of {result['root']}, not of {target.id}"])
    if (result["root"], result["status"], result["problems"]) != (root, "failed",
                                                                 [NOT_HANDED_OVER]):
        return f"{target.id}: nothing to hand over\n"
    return _with_result(file, root, lambda at: _hand_over(job, target))
