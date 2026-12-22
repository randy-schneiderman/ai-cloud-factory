"""`detect`, with a made-up detector and made-up CLIs. No test calls a cloud."""
import subprocess
import sys
from importlib import resources
from types import ModuleType

import pytest

from cloud_factory import detect as detection
from cloud_factory.cli import main
from cloud_factory.detect import Detection, detect, runner
from cloud_factory.documents import load_yaml, parse_yaml
from cloud_factory.errors import SpecError
from cloud_factory.interview import company_from_answers

LIST_ROOTS = ["aws", "organizations", "list-roots"]


def install(monkeypatch, facts, cloud="aws", read_only=(tuple(LIST_ROOTS),)):
    """Stand a made-up detector in for detect/<cloud>.py, also once the real one exists."""
    module = ModuleType(f"cloud_factory.detect.{cloud}")
    module.READ_ONLY, module.facts = read_only, facts
    monkeypatch.setitem(sys.modules, module.__name__, module)


def found(answers=None, findings=(), by_hand=(), starting_point="existing"):
    return lambda run: Detection(starting_point, dict(answers or {}), list(findings),
                                 list(by_hand))


@pytest.fixture
def fake_facts(monkeypatch):
    install(monkeypatch, found({"root_id": "r-ab12", "billing_id": "111122223333",
                                "allowed_regions": ["us-east-1"]},
                               ["AWS Control Tower is on"], ["Turn on IAM Identity Center"]))


@pytest.fixture
def cli_on_path(tmp_path, monkeypatch):
    """Make `name` a script that runs `body`; nothing else can be found on PATH."""
    monkeypatch.setenv("PATH", str(tmp_path))

    def make(name, body):
        script = tmp_path / name
        script.write_text(f"#!{sys.executable}\nimport sys, time\n{body}\n", encoding="utf-8")
        script.chmod(0o755)
    return make


@pytest.fixture
def no_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a process was started")
    monkeypatch.setattr(subprocess, "run", refuse)


def no_notes(line):
    raise AssertionError(f"unexpected note: {line}")


def problem(run, argv):
    with pytest.raises(SpecError) as raised:
        run(argv)
    (line,) = raised.value.problems
    return line


# ---- only read-only commands run ----

@pytest.mark.parametrize("argv", [
    [],
    ["aws"],
    ["aws", "organizations"],
    ["aws", "organizations", "delete-organization"],
    ["aws", "organizations", "list-roots-and-delete"],
    ["aws", "--debug", "organizations", "list-roots"],
    ["/tmp/aws", "organizations", "list-roots"],
    ["az", "organizations", "list-roots"],
])
def test_only_read_only_commands_run(monkeypatch, no_process, argv):
    install(monkeypatch, found())
    assert "is not a read-only command" in problem(runner("aws", no_notes), argv)


@pytest.mark.parametrize("extra", [
    ["--endpoint-url", "x.example"],
    ["--endpoint-url=x.example"],
    ["--endpoint", "x.example"],
    ["--no-verify-ssl"],
    ["--ca-bundle", "x.pem"],
    ["--cli-input-json", "{}"],
    ["--cli-input-yaml", "{}"],
    ["--flags-file", "flags.yaml"],
    ["--impersonate-service-account", "a@b.example"],
    ["--access-token-file", "token"],
    ["--debug"],
    ["--log-http"],
    ["--parent-id", "file://id"],
    ["--parent-id=fileb://id"],
    ["--parent-id", "https://x.example"],
    ["--name", "@name.txt"],
    ["--name=@name.txt"],
])
def test_arguments_that_change_a_command_are_refused(monkeypatch, no_process, extra):
    install(monkeypatch, found())
    line = problem(runner("aws", no_notes), LIST_ROOTS + extra)
    refused = next(word for word in extra if word.startswith(("--endpoint", "--no-", "--ca-",
                   "--cli-", "--flags", "--impersonate", "--access", "--debug", "--log", "@"))
                   or "://" in word or "=@" in word)
    assert line.endswith(f": detect may not pass the argument {refused}")
    assert "read-only" not in line


def test_an_empty_allowlist_entry_allows_nothing(monkeypatch, no_process):
    install(monkeypatch, found(), read_only=((),))
    assert "is not a read-only command" in problem(runner("aws", no_notes), LIST_ROOTS)


# ---- running a command ----

def test_an_allowed_command_returns_its_json(monkeypatch, cli_on_path):
    install(monkeypatch, found())
    # Whatever it asks, it gets no answer: nothing is on stdin.
    cli_on_path("aws", "import json; print(json.dumps([sys.argv[1:], sys.stdin.read()]))")
    extra = ["--output", "json", "--parent-id=r-ab12", "a;b $(c)"]
    assert runner("aws", no_notes)(LIST_ROOTS + extra) == [LIST_ROOTS[1:] + extra, ""]


def test_missing_cli_says_which_to_install(monkeypatch, cli_on_path):
    for cloud, program, product in (("aws", "aws", "AWS CLI"), ("azure", "az", "Azure CLI"),
                                    ("gcp", "gcloud", "Google Cloud CLI")):
        install(monkeypatch, found(), cloud, ((program, "list"),))
        line = problem(runner(cloud, no_notes), [program, "list"])
        assert line.startswith(f"{program} list: ") and f"install the {product}" in line


def test_a_failing_command_is_named_and_says_to_sign_in(monkeypatch, cli_on_path):
    install(monkeypatch, found())
    cli_on_path("aws", "print('Unable to locate\\n\\ncredentials', file=sys.stderr); sys.exit(255)")
    line = problem(runner("aws", no_notes), LIST_ROOTS)
    assert line.startswith("aws organizations list-roots: ")
    assert "Unable to locate credentials" in line and "signed in" in line


def test_the_quote_keeps_the_end_of_what_was_said(monkeypatch, cli_on_path):
    install(monkeypatch, found())
    cli_on_path("aws", "print('WARNING: old\\n' * 100 + 'ERROR: the real one', file=sys.stderr);"
                       " sys.exit(1)")
    line = problem(runner("aws", no_notes), LIST_ROOTS)
    assert "ERROR: the real one" in line and len(line) < 700


def test_warnings_of_a_command_that_succeeds_are_shown(monkeypatch, cli_on_path, capsys):
    install(monkeypatch, lambda run: found(findings=[str(run(LIST_ROOTS))])(run))
    cli_on_path("aws", "print('WARNING: Please run az login\\n\\x1b[2Jmore', file=sys.stderr);"
                       " print('[]')")
    assert main(["detect", "aws"]) == 0
    out, err = capsys.readouterr()
    said = "aws organizations list-roots: said: WARNING: Please run az login \\x1b[2Jmore"
    assert err == f"note: {said}\n"
    assert parse_yaml(out)["cloud"] == "aws" and "# - []" in out
    # The file says so too, so that it does not look complete when it is read later.
    lines = out.splitlines()
    assert lines[lines.index("# Warnings: what was read may be incomplete:") + 1] == f"# - {said}"


def test_no_warnings_heading_without_a_warning(fake_facts, capsys):
    assert main(["detect", "aws"]) == 0
    assert "Warnings" not in capsys.readouterr().out


def test_a_command_that_says_nothing_but_blank_lines_gives_no_note(monkeypatch, cli_on_path):
    install(monkeypatch, found())
    cli_on_path("aws", "print(' \\n', file=sys.stderr); print('[]')")
    assert runner("aws", no_notes)(LIST_ROOTS) == []


@pytest.mark.parametrize("body", ["print('not json')", "pass", "print('[' * 100000)"])
def test_output_that_is_not_json(monkeypatch, cli_on_path, body):
    install(monkeypatch, found())
    cli_on_path("aws", body)
    assert "did not print JSON" in problem(runner("aws", no_notes), LIST_ROOTS)


def test_a_command_has_60_seconds(monkeypatch, cli_on_path):
    assert detection.TIMEOUT == 60
    monkeypatch.setattr(detection, "TIMEOUT", 0.2)
    install(monkeypatch, found())
    cli_on_path("aws", "time.sleep(30)")
    assert "took more than 0.2 seconds" in problem(runner("aws", no_notes), LIST_ROOTS)


# ---- the command line ----

def test_detect_gives_the_detector_the_runner(monkeypatch):
    seen = []
    install(monkeypatch, lambda run: seen.append(run) or found()(run))
    detect("aws", print)
    assert seen == [print]


def test_output_is_a_valid_answers_file(fake_facts, capsys):
    assert main(["detect", "aws"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    answers = parse_yaml(out)
    with resources.as_file(resources.files("cloud_factory") / "data" / "questions.yaml") as path:
        questions = load_yaml(path)["questions"]
    assert set(answers) <= {question["id"] for question in questions}
    assert answers == {"cloud": "aws", "starting_point": "existing", "root_id": "r-ab12",
                       "billing_id": "111122223333", "allowed_regions": ["us-east-1"]}
    comments = [line for line in out.splitlines() if line.startswith("#")]
    assert "# - AWS Control Tower is on" in comments
    assert "# - Turn on IAM Identity Center" in comments
    assert out.splitlines()[:len(comments)] == comments  # all above the answers
    # The interview takes it: what it still misses is for the person to answer.
    with pytest.raises(SpecError) as raised:
        company_from_answers(questions, answers)
    assert not any("is not a question" in line or "does not apply" in line
                   for line in raised.value.problems)


@pytest.mark.parametrize("break_", ["\n", "\r", "\r\n", "\x85", "\u2028", "\u2029", "\x1b", "\x00"])
def test_findings_cannot_break_out_of_comments(monkeypatch, capsys, break_):
    hostile = f"OU named a{break_}company: evil"
    install(monkeypatch, found({"company": hostile}, [hostile], [hostile]))
    assert main(["detect", "aws"]) == 0
    out = capsys.readouterr().out
    assert all(line.startswith("#") or not line.startswith("company: evil")
               for line in out.splitlines())
    answers = parse_yaml(out)
    assert set(answers) == {"cloud", "starting_point", "company"}  # no line of its own
    assert answers["company"].startswith("OU named a")


def test_an_answer_that_is_no_question_is_refused(monkeypatch, capsys):
    install(monkeypatch, found({"root_id": "r-ab12", "biling_id": "1"}))
    assert main(["detect", "aws"]) == 1
    assert capsys.readouterr() == ("", "detect aws: biling_id: is not a question\n")


def test_answers_do_not_override_the_cloud_or_the_starting_point(monkeypatch, capsys):
    install(monkeypatch, found({"cloud": "gcp", "starting_point": "new", "company": "acme"}))
    assert main(["detect", "aws"]) == 0
    assert parse_yaml(capsys.readouterr().out) == {
        "cloud": "aws", "starting_point": "existing", "company": "acme"}


def test_cloud_without_a_detector_yet(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "cloud_factory.detect.azure", None)  # as if not there
    assert main(["detect", "azure"]) == 1
    assert capsys.readouterr() == ("", "detect does not support azure yet\n")


def test_a_detector_that_cannot_import_something_is_not_called_unsupported(
        tmp_path, monkeypatch, capsys):
    (tmp_path / "gcp.py").write_text("import no_such_library\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "cloud_factory.detect.gcp", raising=False)
    monkeypatch.setattr(detection, "__path__", [str(tmp_path)])
    assert main(["detect", "gcp"]) == 1
    assert "no_such_library" in capsys.readouterr().err


def test_a_cli_that_is_not_signed_in_exits_1(monkeypatch, cli_on_path, capsys):
    install(monkeypatch, lambda run: run(LIST_ROOTS))
    cli_on_path("aws", "sys.exit(253)")
    assert main(["detect", "aws"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "signed in" in err


def test_an_unknown_cloud_is_wrong_usage(capsys):
    assert main(["detect", "oracle"]) == 2
