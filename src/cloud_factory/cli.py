"""The command line. It reads files, calls the other modules and prints.

The result goes to stdout, and only when the command succeeds. `pipeline check`, `pipeline report`
and `pipeline app` also give theirs when only a part of the work failed. Problems go to stderr, one
per line. So do notes, which start with `note:` and reject nothing.
Exit status: 0 success, 1 rejected, 2 wrong usage.
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from importlib import resources
from pathlib import Path

from .apps import check_app
from .boundaries import check_requests
from .catalog import check_catalog
from .detect import detect, runner
from .documents import dump_yaml, load_yaml
from .errors import SpecError
from .handoff import build_handoff
from .inputs import (about, company_at, file_beside, foundation_parts, gather, place_ids_at,
                     read_catalog, terraform_outputs)
from .interview import company_from_answers, summary
from .pipeline import jobs
from .pipeline.app import app as deploy_app
from .pipeline.catalogs import catalogs
from .pipeline.common import Unfinished
from .pipeline.report import report
from .render import render_account, render_app, render_boundary, render_foundation, to_tf_json
from .schemas import CLOUDS, validate

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _visible(text):
    """`text` as one line, with control characters shown rather than sent to the terminal."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in str(text))


# ---- reading files ----

def _boundary(company, path, request, env, today):
    """The boundary of one environment of the request read from `path`."""
    boundaries = check_requests(company, {str(path): request}, today=today)
    for boundary in boundaries:
        if boundary.env == env:
            return boundary
    names = ", ".join(boundary.env for boundary in boundaries)
    raise SpecError([f"--env: {path} has no environment {env}; it has {names}"])


def _questions(path):
    """The interview's questions, from `path` or else from the factory itself."""
    if path is None:
        packaged = resources.files(__package__).joinpath("data", "questions.yaml")
        with resources.as_file(packaged) as file:
            return load_yaml(file)["questions"]
    questions = load_yaml(path).get("questions")
    if not (isinstance(questions, list) and all(
            isinstance(question, dict) and isinstance(question.get("id"), str)
            and isinstance(question.get("writes"), str)
            and isinstance(question.get("only_if", {}), dict) for question in questions)):
        raise SpecError([f"{path}: questions: must be a list of questions, each with an `id` "
                         "and `writes`"])
    return questions


# ---- the commands: each returns what goes to stdout ----

def _run_company(args):
    return dump_yaml(company_at(args.spec))


def _run_interview(args):
    questions, answers, existing = gather(
        lambda: _questions(args.questions),
        lambda: load_yaml(args.answers),
        lambda: None if args.existing is None else load_yaml(args.existing))
    spec = company_from_answers(questions, answers, existing)
    return summary(spec) if args.summary else dump_yaml(spec)


def _run_detect(args):
    notes = []

    def note(line):
        # Shown at once, so that it is seen also when a later command fails.
        _report([line])
        notes.append(line.removeprefix("note: "))

    found = detect(args.cloud, runner(args.cloud, note))
    known = {question["id"] for question in _questions(None)}
    unknown = [f"detect {args.cloud}: {name}: is not a question"
               for name in found.answers if name not in known]
    if unknown:
        raise SpecError(unknown)
    comments = [f"Suggested by `detect {args.cloud}`. Confirm each answer before using it."]
    for title, lines in (("Warnings: what was read may be incomplete", notes),
                         ("Findings", found.findings), ("To do by hand", found.by_hand)):
        if lines:
            # What a cloud calls something must not end its comment line.
            comments += [f"{title}:", *(f"- {_visible(line)}" for line in lines)]
    own = {"cloud": args.cloud, "starting_point": found.starting_point}
    answers = {**own, **found.answers, **own}  # these two come first and are not overridden
    return "".join(f"# {line}\n" for line in comments) + dump_yaml(answers)


def _each_file_once(paths):
    """`paths` without those that lead to a file already listed, and a problem for each."""
    seen, kept, problems = set(), [], []
    for path in paths:
        try:
            file = Path(path).resolve()
        except (OSError, RuntimeError, ValueError):
            file = path  # reading it reports what is wrong
        if file in seen:
            problems.append(f"{path}: is given twice")
        else:
            seen.add(file)
            kept.append(path)
    return kept, problems


def _unmatched_exceptions(path, company, boundaries):
    """A note for each boundary that an exception names and that `boundaries` does not have.

    Not a problem, because the requests may be given in part.
    """
    known = {boundary.id for boundary in boundaries}
    return [f"note: {path}: exceptions[{index}].boundaries[{position}]: {name} is not a boundary "
            "of the requests given; give the request that makes it, or check the spelling"
            for index, exception in enumerate(company["exceptions"])
            for position, name in enumerate(exception["boundaries"]) if name not in known]


def _run_requests(args):
    paths, problems = _each_file_once(args.requests)
    company, requests = None, {}
    try:
        company = company_at(args.spec)
    except SpecError as error:
        problems += error.problems
    for path in paths:
        try:
            requests[path] = load_yaml(path)
        except SpecError as error:
            problems += error.problems
    if company is not None:
        try:
            boundaries = check_requests(company, requests, today=args.today)
        except SpecError as error:
            problems += error.problems
    if problems:
        raise SpecError(problems)
    _report(_unmatched_exceptions(args.spec, company, boundaries))
    return "".join(_visible(f"{b.id} app={b.app} env={b.env} region={b.region} "
                            f"place={b.place}") + "\n" for b in boundaries)


def _run_foundation(args):
    company = company_at(args.spec)
    approved, documents = foundation_parts(args.spec, company, args.catalog)
    return to_tf_json(render_foundation(company, approved, documents))


def _inputs(args, *readers):
    """The company, the boundary asked for, the approved items and whatever `readers` read."""
    company, request, *read = gather(
        lambda: company_at(args.spec), lambda: load_yaml(args.request), *readers)
    boundary, approved = gather(
        lambda: _boundary(company, args.request, request, args.env, args.today),
        lambda: read_catalog(company, args.catalog))
    return company, boundary, approved, *read


def _run_account(args):
    company, boundary, approved, places = _inputs(args, lambda: place_ids_at(args.places))
    return to_tf_json(render_account(company, boundary, places, approved, args.today))


def _run_boundary(args):
    company, boundary, approved, account = _inputs(
        args, lambda: terraform_outputs(args.account))
    return to_tf_json(render_boundary(company, boundary, account, approved, args.today))


def _run_handoff(args):
    company, boundary, approved, account, outputs = _inputs(
        args, lambda: terraform_outputs(args.account),
        lambda: terraform_outputs(args.outputs))
    return dump_yaml(build_handoff(company, boundary, account, outputs, approved, args.today))


def _published_handoff(path):
    """The factory's copy. Everything decided about an app rests on it, so it is checked."""
    doc = load_yaml(path)
    with about(path):
        validate(doc, "handoff")
    return doc


def _team_files(path):
    """The app spec at `path` and the team's copy of the handoff, which it names."""
    app = load_yaml(path)
    name = app.get("boundary")
    if not (isinstance(name, str) and name):
        with about(path):
            validate(app, "app")  # says what is wrong with `boundary`, and with the rest
    return app, load_yaml(file_beside(path, name, f"{path}: boundary"))


def _run_app(args):
    (app, team), published, company = gather(
        lambda: _team_files(args.app),
        lambda: _published_handoff(args.published),
        lambda: company_at(args.company))
    approved = read_catalog(company, args.catalog)
    uses = check_app(app, team, published, approved, company, args.today)
    return to_tf_json(render_app(published, uses))


def _run_catalog(args):
    check_catalog(args.path)
    return "ok\n"


# ---- the arguments ----

class _Parser(argparse.ArgumentParser):
    def __init__(self, **settings):
        super().__init__(allow_abbrev=False, **settings)

    def print_help(self, file=None):
        # argparse itself says nothing when the help cannot be written.
        if not _write(self.format_help().encode("utf-8")):
            self.exit(1)

    def error(self, message):
        super().error(_visible(message))


class _Clone(argparse.Action):
    """Collect `--catalog NAME=PATH` into a map."""

    def __call__(self, parser, namespace, value, option_string=None):
        name, _, path = value.partition("=")
        clones = dict(getattr(namespace, self.dest) or {})
        if not (name and path):
            parser.error(f"{option_string}: {value} must be written as NAME=PATH")
        if name in clones:
            parser.error(f"{option_string}: {name} is given twice")
        clones[name] = Path(path)
        setattr(namespace, self.dest, clones)


class _Clones(argparse.Action):
    """Take every clone in the folder that `pipeline catalogs` made. Each has its source's name."""

    def __call__(self, parser, namespace, value, option_string=None):
        try:
            entries = sorted(os.scandir(value), key=lambda entry: entry.name)
        except OSError as error:
            parser.error(f"{option_string}: {value} cannot be read ({error.strerror})")
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                parser.error(f"{option_string}: {entry.path} is not a folder")
        setattr(namespace, self.dest, {entry.name: Path(entry.path) for entry in entries})


def _date(text):
    try:
        if _DATE.fullmatch(text):
            return date.fromisoformat(text)
    except ValueError:
        pass  # such as 2026-02-30
    raise argparse.ArgumentTypeError(f"{text} is not a date written as YYYY-MM-DD")


def _pipeline_commands(commands):
    """The commands that the workflows run. They read who called from GitHub's token."""
    summary = "the jobs of the company's pipeline; they run on GitHub only"
    group = commands.add_parser("pipeline", help=summary, description=summary)
    group = group.add_subparsers(required=True, metavar="command")

    def command(name, run, summary, catalogs=True):
        added = group.add_parser(name, help=summary, description=summary)
        added.set_defaults(run=run, today=None)
        added.add_argument("--company-folder", required=True, type=Path, metavar="PATH",
                           help="a checkout of the company repo")
        added.add_argument("--published", required=True, type=Path, metavar="PATH",
                           help="a checkout of its branch factory-published")
        added.add_argument("--cloud", required=True, choices=CLOUDS)
        if not catalogs:
            added.set_defaults(catalog={})
            return added
        clones = added.add_mutually_exclusive_group(required=True)
        _catalog_option(clones, required=False)
        clones.add_argument("--catalogs", action=_Clones, dest="catalog", metavar="FOLDER",
                            help="the folder that `pipeline catalogs` made")
        return added

    def result_option(added):
        added.add_argument("--result", type=Path, default=Path("result.json"), metavar="FILE",
                           help="where to write how it ended (default: result.json)")

    summary = "clone the catalogs that the company names"
    added = group.add_parser("catalogs", help=summary, description=summary)
    added.set_defaults(run=catalogs, today=None)
    added.add_argument("--company-folder", required=True, type=Path, metavar="PATH",
                       help="a checkout of the company repo")
    added.add_argument("--cloud", required=True, choices=CLOUDS)
    added.add_argument("--into", required=True, type=Path, metavar="FOLDER",
                       help="a new folder; each clone gets the name of its source")
    added = command("check", jobs.check, "check the specs and show what a merge would do")
    added.add_argument("--base", required=True, type=Path, metavar="PATH",
                       help="a checkout of the company repo's main, read only for its catalogs")
    added = command("list", jobs.list_due, "list the boundaries that need a run, as JSON")
    added.add_argument("--everything", action="store_true", help="all boundaries")
    result_option(command("foundation", jobs.foundation, "apply the organization's root"))
    for name, run, summary in (
            ("boundary", jobs.boundary, "apply one boundary"),
            ("handover", jobs.handover, "publish and deliver what `boundary` has applied")):
        added = command(name, run, summary)
        added.add_argument("--request", required=True, metavar="PATH",
                           help="as `pipeline list` gives it, such as aws/requests/orders.yaml")
        added.add_argument("--env", required=True, help="the request's environment")
        result_option(added)
    added = command("report", report, "propose approvals, open issues and sum up the run",
                    catalogs=False)
    added.add_argument("--results", required=True, type=Path, metavar="FOLDER",
                       help="the result.json of every job, each in a folder of its own")
    added.add_argument("--listed", required=True, type=Path, metavar="FILE",
                       help="what `pipeline list` printed")
    added = command("app", deploy_app, "check and plan a team's app, and deploy it from the "
                    "default branch")
    added.add_argument("--team-folder", required=True, type=Path, metavar="PATH",
                       help="a checkout of the team's repository at the commit of this run")
    added.add_argument("--env", required=True, help="the environment that the job runs in")


def _catalog_option(added, required=True):
    added.add_argument("--catalog", action=_Clone, required=required, metavar="NAME=PATH",
                       help="a git checkout of the catalog source NAME; may repeat")


def _parser():
    parser = _Parser(prog="cloud-factory", description="Turn specs into Terraform roots and "
                     "handoff files.")
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name, run, summary):
        added = commands.add_parser(name, help=summary, description=summary)
        added.set_defaults(run=run, today=None)
        return added

    def today_option(added):
        added.add_argument("--today", type=_date, metavar="YYYY-MM-DD",
                           help="the date that exceptions are judged by (default: today in UTC)")

    added = command("company", _run_company, "show a company's effective settings")
    added.add_argument("spec")
    added = command("interview", _run_interview, "write a company spec from answers")
    added.add_argument("answers")
    added.add_argument("--existing", metavar="SPEC", help="the company spec to change")
    added.add_argument("--questions", metavar="PATH", help="other questions to ask")
    added.add_argument("--summary", action="store_true",
                       help="show what the spec changes, for its reviewers, instead of the spec")
    added = command("detect", _run_detect,
                    "read what a cloud already has and suggest answers; changes no setting")
    added.add_argument("cloud", choices=CLOUDS)
    added = command("requests", _run_requests, "check all requests together")
    added.add_argument("spec")
    added.add_argument("requests", nargs="+", metavar="request")
    today_option(added)
    added = command("foundation", _run_foundation, "write the organization's root")
    added.add_argument("spec")
    _catalog_option(added)
    for name, run, summary in (
            ("account", _run_account, "write the root that creates a boundary"),
            ("boundary", _run_boundary, "write the root that fills a boundary"),
            ("handoff", _run_handoff, "write a boundary's handoff file")):
        added = command(name, run, summary)
        added.add_argument("spec")
        added.add_argument("request")
        added.add_argument("--env", required=True, help="the request's environment")
        if name == "account":
            added.add_argument("--places", required=True, metavar="FILE",
                               help="`terraform output -json` of the foundation root")
        else:
            added.add_argument("--account", required=True, metavar="FILE",
                               help="`terraform output -json` of the account root")
        if name == "handoff":
            added.add_argument("--outputs", required=True, metavar="FILE",
                               help="`terraform output -json` of the boundary root")
        _catalog_option(added)
        today_option(added)
    added = command("app", _run_app, "check an app spec and write its root")
    added.add_argument("app", metavar="app-spec")
    trusted = "from the company's repository, from its protected main branch, never the team's"
    added.add_argument("--published", required=True, metavar="FILE",
                       help=f"the handoff {trusted}")
    added.add_argument("--company", required=True, metavar="FILE",
                       help=f"the company spec {trusted}")
    _catalog_option(added)
    today_option(added)
    _pipeline_commands(commands)
    added = command("catalog", _run_catalog, "check a catalog's items")
    added.add_argument("path")
    return parser


def _write(data):
    """Write all of `data` to stdout and flush it. False, with a line on stderr, if it cannot."""
    try:
        if sys.stdout is None:  # it was closed before Python started
            raise OSError("it is closed")
        sys.stdout.flush()
        rest = memoryview(data)
        while rest:  # an unbuffered stream may take only a part, as when a disk fills up
            rest = rest[sys.stdout.buffer.write(rest):]
        sys.stdout.buffer.flush()
        return True
    except (OSError, ValueError) as error:
        _report([f"stdout: cannot be written ({getattr(error, 'strerror', None) or error})"])
    # Python flushes stdout again when it exits, and what is still buffered would fail again.
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        pass  # there is no file behind stdout, so there is nothing to silence
    return False


def _report(problems):
    if sys.stderr is not None:  # print() would fall back to stdout
        for problem in problems:
            print(_visible(problem), file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:  # wrong usage, or --help
        return stop.code
    args.today = args.today or datetime.now(timezone.utc).date()
    try:
        result = args.run(args).encode("utf-8")
    except SpecError as error:
        _report(error.problems)
        if isinstance(error, Unfinished):
            _write(error.output.encode("utf-8"))
    except Exception as error:
        # Bad input must never end in a traceback, also where no check foresaw it.
        _report([f"cloud-factory: unexpected error ({type(error).__name__}: {error})"])
    else:
        # Bytes, so that the locale and the platform cannot change what is written.
        return 0 if _write(result) else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
