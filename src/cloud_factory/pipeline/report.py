"""The last job of a run: one pull request to approve what stopped, issues about exceptions, and a
summary.

It runs whatever became of the others. A job that was killed leaves no result, so the list of what
was to run says who is missing. One thing that goes wrong here does not stop the rest.
"""
import json
import re
from datetime import date, timedelta
from pathlib import Path

from ..boundaries import check_requests
from ..company import guardrails_for
from ..errors import SpecError
from . import common
from .approvals import approval_file
from .common import (MAIN, MAY_APPLY, Job, Unfinished, begin, guarded, read_approvals,
                     request_docs)
from .github import as_code, caller, company_repo, open_issue, open_pull_request
from .records import is_plain
from .summary import removal_lines

WARNING = 14  # days before the last day of an exception
_MOST_BODY = 60_000  # characters; GitHub takes 65,536
_ID = r"[a-z][a-z0-9-]*"
_FIELDS = {"root", "status", "approve", "problems"}


# ---- what ran ----

def _json(folder, name):
    is_plain(folder, name)  # refuses a link
    try:
        return json.loads((folder / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise SpecError([f"{name}: cannot be read as JSON"]) from error


def _listed(path) -> list[str]:
    """The IDs in the file that holds what `pipeline list` printed."""
    path = Path(path)
    try:
        entries = _json(path.parent, path.name)
        ids = [entry["id"] for entry in entries]
        fits = isinstance(entries, list) and all(re.fullmatch(_ID, id_) for id_ in ids)
    except (SpecError, KeyError, TypeError):
        fits = False
    if not fits:
        raise SpecError(["list: gave no list of boundaries, so none of them ran"])
    return ids


def read_result(folder, name) -> dict:
    """The result.json that a job left, checked."""
    result = _json(folder, name)
    fits = (isinstance(result, dict) and result.keys() == _FIELDS
            and isinstance(result["root"], str)
            and re.fullmatch(rf"foundation|{_ID}/(?:account|boundary)", result["root"])
            and result["status"] in ("applied", "stopped", "failed")
            and isinstance(result["problems"], list)
            and all(isinstance(problem, str) for problem in result["problems"])
            and isinstance(result["approve"], list)
            and bool(result["approve"]) == (result["status"] == "stopped"))
    if not fits:
        raise SpecError([f"{name}: is not the result of a job"])
    return result


def _results(folder) -> tuple[dict[str, dict], list[str]]:
    """Each job's result by `foundation` or the boundary's ID, and the problems of those that
    cannot be read. They are named result.json, each in a folder of its own."""
    folder, found, problems = Path(folder), {}, []
    if not folder.is_dir():
        return found, problems  # no job left one
    for file in sorted(folder.rglob("result.json")):
        try:
            result = read_result(folder, file.relative_to(folder).as_posix())
            name = result["root"].partition("/")[0]
            if name in found:
                raise SpecError([f"{name}: has two results"])
            found[name] = result
        except SpecError as error:
            problems += error.problems
    return found, problems


def _roots_run(results) -> set[str]:
    """The roots that ran. A boundary's second one runs only after its first was applied."""
    roots = {result["root"] for result in results.values()}
    return roots | {f"{root.partition('/')[0]}/account" for root in roots if "/" in root}


# ---- the second approval ----

def _to_approve(results) -> tuple[list[dict], list[str]]:
    """The entries of the plans that stopped, and a problem for each that no entry can approve."""
    entries, problems = [], []
    for result in results.values():
        for entry in result["approve"]:
            try:
                if entry["lineage"] == "":
                    raise SpecError([f"{result['root']}: its plan deletes something although its "
                                     "state is empty, and such a plan cannot be approved; look "
                                     "at the plan and at the state"])
                approval_file([entry])  # refuses one that does not fit
                if entry["root"] != result["root"]:
                    raise SpecError([f"{result['root']}: its result holds an approval for "
                                     "another root"])
                entries.append(entry)
            except (AttributeError, KeyError, TypeError):
                problems.append(f"{result['root']}: its result holds no usable approval")
            except SpecError as error:
                problems += error.problems
    return entries, problems


def _approval_text(cloud, entries):
    parts = [f"""\
The factory planned changes that delete, replace or forget something, and stopped before them. \
Merging this approves exactly the removals below, each from the state it was planned from.

### What to do

1. Read each removal. What is deleted may take data with it.
2. To approve, merge. To approve only some, take the others out of `{cloud}/approvals.yaml` first.
3. To refuse, close this and change the spec that asks for it. The factory stops again until then.

A root whose settings changed goes on in the run that the merge starts. Another waits for the \
nightly run, or start the workflow by hand. If its state has changed by then, it stops again."""]
    for entry in entries:
        parts.append("\n".join([f"### {as_code(entry['root'])}", "",
                                *removal_lines(entry["removals"], 50)]))
    text = parts[0]
    for count, part in enumerate(parts[1:]):
        if len(text) + len(part) > _MOST_BODY:
            return (f"{text}\n\nAnd {len(entries) - count} more. "
                    f"`{cloud}/approvals.yaml` in this pull request has them all.\n")
        text += f"\n\n{part}"
    return text + "\n"


def _propose(job, results, entries, api) -> str:
    """One pull request for all that stopped. Entries of roots that did not run this time stay."""
    ran = _roots_run(results)
    known = read_approvals(job)
    kept = [entry for entry in (known["approve"] if known else []) if entry["root"] not in ran]
    return open_pull_request(
        job.caller.repository, f"cloud-factory/approve-{job.cloud}",
        {f"{job.cloud}/approvals.yaml": approval_file(entries + kept)},
        f"Approve what the cloud factory would delete on {job.cloud}",
        _approval_text(job.cloud, entries), api)


# ---- exceptions ----

def _value(value):
    return as_code(value if isinstance(value, str) else ", ".join(value) or "(none)")


def _facts(exception, id_, after):
    return f"""\
- Guardrail: {as_code(exception['guardrail'])}
- Boundary: {as_code(id_)}
- Reason given for the exception: {as_code(exception['reason'])}
- Last day of the exception: {exception['expires']}
- Value under the exception: {_value(exception['value'])}
- Value without it: {_value(after)}"""


def _changes(company, exception, id_):
    """The guardrail's value once the exception ended, or None if its end changes nothing, as when
    another one goes on."""
    last = date.fromisoformat(exception["expires"])
    name = exception["guardrail"]
    after = guardrails_for(company, id_, last + timedelta(1))[name]
    return None if after == guardrails_for(company, id_, last)[name] else after


def _is_refused_after(job, docs, day):
    """Whether the end of `day` makes the requests unusable, as when only an exception allows a
    region that one of them names."""
    try:
        check_requests(job.company, docs, today=day)
    except SpecError:
        return False  # they were before
    try:
        check_requests(job.company, docs, today=day + timedelta(1))
    except SpecError:
        return True
    return False


def _warning(job, docs, exception, id_, after):
    day = exception["expires"]
    title = f"Exception for {id_} ends on {day}: {exception['guardrail']}"
    refused = f"""
**The requests are refused after that day**, because one of them needs what only an exception \
allows. Then nothing runs for any boundary on {job.cloud}, and the guardrail stays as it is, until \
the request or `{job.cloud}/company.yaml` is changed.
""" if _is_refused_after(job, docs, date.fromisoformat(day)) else ""
    return title, f"""\
An exception from a guardrail ends soon.

{_facts(exception, id_, after)}

### What happens

The first run after that day sets the guardrail to its value without the exception, although \
nobody merges anything. What relies on the exception may then be refused by the cloud or by the \
pipeline. If that run would delete something, it stops for approval first.
{refused}
### What to do

- **No longer needed:** make sure that nothing in the boundary relies on it. Nothing else is needed.
- **Still needed:** change `expires` of the exception in `{job.cloud}/company.yaml` in a pull \
request, and have it merged by that day.

Leave this issue open until one of the two is done. If it is closed before that day, the next run \
opens another.
"""


def _still_off(job, exception, id_, after, how):
    title = (f"Guardrail still off for {id_}: {exception['guardrail']}, exception ended on "
             f"{exception['expires']}")
    return title, f"""\
**The guardrail is still off, or only partly back on.** Its exception has ended, but {how}.

{_facts(exception, id_, after)}

### What happens

Until a run of this boundary succeeds, the cloud may still allow what the exception allowed. The \
factory tries again every night.

### What to do

- **If the run stopped:** it would delete something. Read and merge the pull request from the \
branch `cloud-factory/approve-{job.cloud}`, then start the workflow by hand or wait for the night.
- **If it failed or did not run:** the summary and the log of the last run say why. Correct that \
and start the workflow by hand.
- **If the exception is still needed:** give it a new `expires` in `{job.cloud}/company.yaml`.

Close this issue once a run of the boundary has succeeded.
"""


def _is_back_on(job, id_, last):
    """Whether a run after the last day succeeded. What failed since then lifted nothing."""
    try:
        applied = job.records.applied(id_)
    except SpecError:
        return False
    return applied is not None and applied["at"][:10] > last


def left_behind(job: Job, asked_for: set[str]) -> list[str]:
    """The boundaries that have a record and that no request asks for any more."""
    return [id_ for id_ in job.records.boundary_ids() if id_ not in asked_for]


def _no_request(cloud, id_):
    return f"No request for boundary {id_} any more", f"""\
The factory built the boundary {as_code(id_)} on {cloud}, or tried to, and no request in \
`{cloud}/requests/` asks for it now.

### What happens

Nothing was removed in the cloud. The factory no longer runs it: nothing there is changed or put \
back after drift, and an exception that ends stays in force there.

### What to do

Put the request back as it was. A renamed request, app or environment, or another \
`naming.boundary`, makes a new boundary and leaves this one. Retiring a boundary is not built \
yet. Close this issue once a run lists the boundary again.
"""


class _Ended:
    """How each boundary's part of this run ended."""

    def __init__(self, listed: list[str] | None, results: dict[str, dict]):
        self.listed, self.results = listed, results

    def missing(self) -> list[str]:
        """The jobs that left no result."""
        return [name for name in ("foundation", *(self.listed or [])) if name not in self.results]

    def why_not_applied(self, id_: str) -> str | None:
        """None if the boundary was applied, or was not to run."""
        if id_ in self.results:
            return {"applied": None, "failed": "the last run of the boundary failed",
                    "stopped": "the last run of the boundary stopped before changes that need a "
                               "second approval"}[self.results[id_]["status"]]
        if self.listed is None:
            return "the last run could not start for any boundary"
        return "the last run of the boundary ended without a result" if id_ in self.listed else None


def _issues(job: Job, ended: _Ended) -> tuple[dict[str, str], list[str]]:
    """The text of every issue that this run calls for, by its title, and problems."""
    found, problems = {}, []
    try:
        docs = request_docs(job)
        known = {b.id for b in check_requests(job.company, docs, today=job.today)}
    except SpecError as error:
        # The end of an exception may be the very reason, so go on without the requests.
        docs, known, problems = {}, None, list(error.problems)
    if known is not None:  # otherwise nobody can say what is asked for
        try:
            found.update(_no_request(job.cloud, id_) for id_ in left_behind(job, known))
        except SpecError as error:
            problems += error.problems
    for index, exception in enumerate(job.company["exceptions"]):
        last = date.fromisoformat(exception["expires"])
        for id_ in exception["boundaries"]:
            try:
                if not (id_ in known if known is not None else job.records.attempt(id_)):
                    continue
                after = _changes(job.company, exception, id_)
                how = ended.why_not_applied(id_)
                if after is None:
                    continue
                if 0 <= (last - job.today).days <= WARNING:
                    title, text = _warning(job, docs, exception, id_, after)
                elif (last < job.today and how
                      and not _is_back_on(job, id_, exception["expires"])):
                    title, text = _still_off(job, exception, id_, after, how)
                else:
                    continue
                found.setdefault(title, text)
            except SpecError as error:
                problems += [f"exceptions[{index}]: {problem}" for problem in error.problems]
    return found, problems


# ---- the job ----

def _say_it_cannot_run(args):
    """Open the issue for a spec that stops every job. Only for a run that may apply, as `begin`
    could not say so. The text quotes nothing of the spec."""
    who = caller(common.OUTSIDE.token)
    if who.repository != company_repo(who) or who.event not in MAY_APPLY or who.ref != MAIN:
        return
    open_issue(who.repository, f"The factory cannot run for {args.cloud}", f"""\
The factory cannot use `{args.cloud}/company.yaml`: it cannot be read, is not valid, or is for \
another release than the workflow calls.

### What happens

Nothing runs for any boundary on {args.cloud}. No change is applied, drift is not put back, and \
an exception that has ended stays in force.

### What to do

The log of the `report` job in the last run of the workflow says what is wrong. Correct it in a \
pull request. Close this issue once a run has succeeded.
""", common.OUTSIDE.api())



def _status_lines(ended):
    lines = [f"- {as_code(result['root'])}: {result['status']}"
             for _, result in sorted(ended.results.items())]
    return lines + [f"- {as_code(name)}: no result" for name in ended.missing()]


@guarded
def report(args) -> str:
    """Propose the approvals, open the issues and sum up the run. Fails if anything failed."""
    try:
        job = guarded(begin)(args, applies=True)
    except SpecError as error:
        problems = list(error.problems)
        try:
            guarded(_say_it_cannot_run)(args)
        except SpecError as also:
            problems += also.problems
        raise SpecError(problems) from error
    results, problems = _results(args.results)
    listed = None
    try:
        listed = _listed(args.listed)
    except SpecError as error:
        problems += error.problems
    ended = _Ended(listed, results)
    problems += [f"{name}: its job ended without a result; its log may say why"
                 for name in ended.missing()]
    for result in results.values():
        problems += [f"{result['root']}: {problem}"
                     for problem in result["problems"]
                     or (["failed"] if result["status"] == "failed" else [])]
    entries, unusable = _to_approve(results)
    issues, unread = _issues(job, ended)
    problems += unusable + unread
    lines = ["## Cloud factory: what this run did", "", *_status_lines(ended)]

    def at_github(what, do):
        try:
            address = guarded(do)()
            lines.extend(["", f"{what}: {address or 'nothing to change'}"])
        except SpecError as error:
            problems.extend(f"{what}: {problem}" for problem in error.problems)

    # Each asks for the API itself, so that a missing token is a problem like any other.
    if entries:
        at_github("To approve", lambda: _propose(job, results, entries, common.OUTSIDE.api()))
    for title, text in issues.items():
        at_github(title, lambda title=title, text=text: open_issue(
            job.caller.repository, title, text, common.OUTSIDE.api()))
    if problems:
        lines += ["", "### Problems", "", *(f"- {as_code(problem)}" for problem in problems)]
    text = "\n".join(lines) + "\n"
    if problems:
        raise Unfinished(problems, text)
    return text
