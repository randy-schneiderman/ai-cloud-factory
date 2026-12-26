"""The three workflows that companies and teams call. They are read as YAML, and each shell step is
run with bash, with stand-ins for what it starts."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from cloud_factory.cli import _parser
from cloud_factory.pipeline import github
from cloud_factory.pipeline.github import caller
from conftest import CatalogRepo
from git_server import git_server  # noqa: F401 (a fixture)

ROOT = Path(__file__).parents[2]
FOLDER = ROOT / ".github" / "workflows"
NAMES = ("factory-check", "factory-apply", "app-deploy")  # those that others call
# With the one that the factory's own owner starts. test_tag_release.py has the rest of its rules.
ALL = (*NAMES, "tag-release")
ACTIONS = {
    "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
    "actions/create-github-app-token": ("acaece7d8da19e4b5d04e168913c70a76932682e", "v3.5.0"),
    "actions/upload-artifact": ("cf430e030ddbb5b0abf93d22962f4752f3646cd9", "v7.0.2"),
    "actions/download-artifact": ("9000827ccba6bdab643e8b6fd33ac0654aef8333", "v8.0.2")}
READER, WRITER = "ghs_reader0token", "ghs_writer0token"
GITHUB = "https://github.com/"
# The names of the organization's secrets, so that `secrets: inherit` passes them too.
READER_SECRETS = ("CLOUD_FACTORY_READER_APP_ID", "CLOUD_FACTORY_READER_KEY")
# The first step of the jobs that come before `boundary`, and all that it is told of the writer key.
GUARD = "Check that the writer key reaches this workflow"
GUARDED = (("factory-apply", "list"), ("factory-apply", "foundation"))
HAS = {"HAS_WRITER_APP_ID": "${{ secrets.WRITER_APP_ID != '' }}",
       "HAS_WRITER_KEY": "${{ secrets.WRITER_KEY != '' }}"}


def text_of(name):
    return (FOLDER / f"{name}.yml").read_text(encoding="utf-8")


def load(name):
    doc = yaml.safe_load(text_of(name))
    doc["on"] = doc.pop(True)  # YAML 1.1 reads the key `on` as true
    return doc


def jobs(names=NAMES):
    return [(name, job_name, job) for name in names for job_name, job in load(name)["jobs"].items()]


JOBS = [pytest.param(name, job_name, id=f"{name}-{job_name}") for name, job_name in (
    ("factory-check", "check"), ("factory-apply", "list"), ("factory-apply", "foundation"),
    ("factory-apply", "boundary"), ("factory-apply", "report"), ("app-deploy", "app"))]


def steps(name, job, action=None):
    found = load(name)["jobs"][job]["steps"]
    return [step for step in found if action is None
            or step.get("uses", "").startswith(f"actions/{action}@")]


def step(name, job, title):
    found, = (step for step in steps(name, job) if step["name"] == title)
    return found


def unguarded(name, job_name):
    """The steps of a job but the guard, which has tests of its own."""
    return [one for one in steps(name, job_name)
            if (name, job_name) not in GUARDED or one["name"] != GUARD]


def strings(node):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from strings(key)
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)
    elif isinstance(node, str):
        yield node


@pytest.fixture(params=NAMES)
def workflow(request):
    return request.param


@pytest.fixture(params=ALL)
def any_workflow(request):
    return request.param


# ---- what the files say ----

def test_no_workflow_is_left_unchecked():
    assert sorted(path.name for path in FOLDER.iterdir()) == sorted(f"{name}.yml" for name in ALL)

def test_the_jobs_are_these():
    assert [(name, job_name) for name, job_name, _ in jobs()] == [
        tuple(param.values) for param in JOBS]


def test_every_action_is_pinned_to_an_allowed_commit(any_workflow):
    lines = re.findall(r"^ *(?:- )?uses: *(.*)$", text_of(any_workflow), re.MULTILINE)
    used = [step for name, _, job in jobs(ALL) if name == any_workflow for step in job["steps"]
            if "uses" in step]
    assert lines and len(lines) == len(used)
    for line in lines:
        name = line.partition("@")[0]
        assert name in ACTIONS and line == "{}@{} # {}".format(name, *ACTIONS[name])


def test_no_expression_inside_a_run_text(any_workflow):
    for name, _, job in jobs(ALL):
        if name == any_workflow:
            assert "uses" not in job
            for one in job["steps"]:
                assert ("run" in one) != ("uses" in one)
                assert "${{" not in one.get("run", "") + one.get("uses", "") + one.get("shell", "")


def test_inputs_and_events_reach_a_shell_only_through_env(any_workflow):
    for name, _, job in jobs(ALL):
        if name == any_workflow:
            assert "env" not in job
            for one in job["steps"]:
                for place, value in one.items():
                    if place not in ("env", "with", "if"):
                        assert not any("${{" in text for text in strings(value)), one["name"]


def test_it_can_only_be_called(workflow):
    assert list(load(workflow)["on"]) == ["workflow_call"]
    assert "pull_request_target" not in text_of(workflow)
    assert not re.search(r"secrets: *inherit", text_of(workflow))


def test_permissions_are_exactly_these(workflow):
    doc = load(workflow)
    assert doc["permissions"] == {"contents": "read", "id-token": "write"}
    assert not any("permissions" in job for job in doc["jobs"].values())


def test_every_job_runs_on_a_named_github_runner_with_a_time_limit():
    assert {(name, job_name): (job["runs-on"], job["timeout-minutes"])
            for name, job_name, job in jobs()} == {
        ("factory-check", "check"): ("ubuntu-24.04", 60),
        ("factory-apply", "list"): ("ubuntu-24.04", 30),
        ("factory-apply", "foundation"): ("ubuntu-24.04", 30),
        ("factory-apply", "boundary"): ("ubuntu-24.04", 120),
        ("factory-apply", "report"): ("ubuntu-24.04", 30),
        ("app-deploy", "app"): ("ubuntu-24.04", 90)}


def test_every_job_names_its_environment():
    wanted = {"factory-check": "factory-plan-${{ inputs.cloud }}",
              "factory-apply": "factory-apply-${{ inputs.cloud }}",
              "app-deploy": "${{ inputs.env }}"}
    for name, _, job in jobs():
        assert job["environment"] == wanted[name]


def test_the_writer_key_is_only_in_the_jobs_that_need_it():
    for name in ("factory-check", "app-deploy"):
        assert "writer" not in text_of(name).lower()
    having = {job_name for name, job_name, job in jobs()
              if any("secrets.WRITER" in text for text in strings(
                  {**job, "steps": unguarded(name, job_name)}))}
    assert having == {"boundary", "report"}


def test_a_secret_goes_to_the_action_that_makes_a_token_and_nowhere_else():
    for name, job_name, job in jobs():
        for one in unguarded(name, job_name):
            rest = {key: value for key, value in one.items() if key != "with"}
            if "create-github-app-token@" not in one.get("uses", ""):
                rest = one
            assert not any("secrets" in text for text in strings(rest)), one["name"]
        assert not any("secrets" in text for text in strings(
            {key: value for key, value in job.items() if key != "steps"}))


TOKENS = {  # step id: who, repositories, permissions
    "reader": ("reader", None, {"contents": "read"}),
    "attempt": ("WRITER", "company", {"contents": "write"}),
    "delivery": ("WRITER", None, {"actions": "write", "contents": "write",
                                  "pull-requests": "write", "workflows": "write"}),
    "report": ("WRITER", "company", {"contents": "write", "issues": "write",
                                     "pull-requests": "write"})}


def test_every_token_is_as_narrow_as_it_can_be():
    found = {}
    for name, job_name, _ in jobs():
        for one in steps(name, job_name, "create-github-app-token"):
            found.setdefault((name, job_name), []).append(one["id"])
            who, repositories, permissions = TOKENS[one["id"]]
            keys = READER_SECRETS if who == "reader" else ("WRITER_APP_ID", "WRITER_KEY")
            wanted = {"client-id": f"${{{{ secrets.{keys[0]} }}}}",
                      "private-key": f"${{{{ secrets.{keys[1]} }}}}",
                      "owner": "${{ steps.claims.outputs.owner }}",
                      **{f"permission-{key}": value for key, value in permissions.items()}}
            if repositories:
                wanted["repositories"] = "${{ steps.claims.outputs.company_name }}"
            assert one["with"] == wanted
    assert found == {
        ("factory-check", "check"): ["reader"], ("factory-apply", "list"): ["reader"],
        ("factory-apply", "foundation"): ["reader"],
        ("factory-apply", "boundary"): ["reader", "attempt", "delivery"],
        ("factory-apply", "report"): ["reader", "report"], ("app-deploy", "app"): ["reader"]}


def test_a_token_reaches_only_the_steps_that_use_it():
    used = {}
    for name, job_name, job in jobs():
        for one in job["steps"]:
            for text in strings(one):
                for token in re.findall(r"steps\.(\w+)\.outputs\.token", text):
                    used.setdefault((job_name, token), set()).add(one["name"])
    tools = {"Check out the factory", "Clone the catalogs"}
    assert used == {
        ("check", "reader"): tools | {"Check and plan"}, ("list", "reader"): tools,
        ("foundation", "reader"): tools | {"Apply the foundation"},
        ("boundary", "reader"): tools | {"Apply the boundary"},
        ("boundary", "attempt"): {"Apply the boundary"},
        ("boundary", "delivery"): {"Publish and deliver the handoff"},
        ("report", "reader"): {"Check out the factory"}, ("report", "report"): {"Report"},
        ("app", "reader"): tools | {"Check, plan and deploy the app", "Check out the company repo",
                                    "Check out what the factory published"}}
    assert [one["name"] for name, job, _ in jobs() for one in steps(name, job)
            if any("github.token" in text for text in strings(one))] == [
        "Check, plan and deploy the app"]


def test_concurrency():
    assert {name: load(name)["concurrency"] for name in NAMES} == {
        "factory-check": {"group": "factory-check-${{ inputs.cloud }}-${{ github.ref }}",
                          "cancel-in-progress": True},
        "factory-apply": {"group": "factory-${{ inputs.cloud }}", "cancel-in-progress": False},
        # By ref, or a pull request that only plans would push a waiting deploy out of the queue.
        "app-deploy": {"group": "app-${{ inputs.cloud }}-${{ inputs.env }}-${{ github.ref }}",
                       "cancel-in-progress": False}}


def test_an_apply_is_never_cancelled():
    for name in ("factory-apply", "app-deploy"):
        assert text_of(name).count("cancel-in-progress") == 1
        assert load(name)["concurrency"]["cancel-in-progress"] is False
    assert load("factory-apply")["jobs"]["boundary"]["strategy"] == {
        "fail-fast": False, "max-parallel": 5,
        "matrix": {"include": "${{ fromJSON(needs.list.outputs.boundaries) }}"}}


def test_the_caller_can_set_only_these():
    inputs = {name: {key: value["type"] for key, value in
                     load(name)["on"]["workflow_call"]["inputs"].items()} for name in NAMES}
    assert inputs == {"factory-check": {"cloud": "string"}, "factory-apply": {"cloud": "string"},
                      "app-deploy": {"cloud": "string", "env": "string"}}
    for name in NAMES:
        secrets = load(name)["on"]["workflow_call"]["secrets"]
        own = {"WRITER_APP_ID", "WRITER_KEY"} if name == "factory-apply" else set()
        assert {key for key, value in secrets.items() if value["required"]} == set(
            READER_SECRETS)
        assert {key for key, value in secrets.items() if not value["required"]} == own


def test_the_team_file_calls_this_workflow_as_it_is():
    text = (ROOT / "src/cloud_factory/data/team/cloud-deploy.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["deploy"]
    assert job["uses"] == "FACTORY_REPO/.github/workflows/app-deploy.yml@FACTORY_TAG"
    called = load("app-deploy")["on"]["workflow_call"]
    assert set(job["with"]) == set(called["inputs"]) == {"cloud", "env"}
    assert set(job["secrets"]) == set(called["secrets"])


@pytest.mark.parametrize("path", [
    *[f".github/workflows/{name}.yml" for name in NAMES],
    "src/cloud_factory/data/team/cloud-deploy.yml", "docs/pipelines.md"])
def test_the_readers_secrets_have_one_name_everywhere(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "reader_app_id" not in text and "reader_key" not in text
    for name in READER_SECRETS:
        assert name in text
    # What a caller passes, and what a called workflow reads, go by the same name.
    for given, read in re.findall(r"^ *(\w+): \$\{\{ secrets\.(CLOUD\w+) \}\}", text, re.MULTILINE):
        assert given == read


def test_every_checkout(workflow):
    """No credentials are kept, and nothing but a commit of the factory's own is run."""
    claims = "${{ steps.claims.outputs.%s }}"
    reader = "${{ steps.reader.outputs.token }}"
    published = {"path": "published", "ref": "refs/heads/factory-published"}
    factory = {"path": "factory", "repository": claims % "factory_repo",
               "ref": claims % "factory_commit", "token": reader}
    theirs = {"repository": claims % "company_repo", "token": reader}
    wanted = {
        "factory-check": [factory, {"path": "company"},
                          {"path": "base", "ref": "refs/heads/main"}, published],
        "factory-apply": [factory, {"path": "company", "ref": "refs/heads/main"}, published],
        "app-deploy": [factory, {**theirs, "path": "company", "ref": "refs/heads/main"},
                       {**theirs, **published}, {"path": "team"}]}[workflow]
    for name, job_name, _ in jobs():
        if name == workflow:
            assert [one["with"] for one in steps(name, job_name, "checkout")] == [
                {**one, "persist-credentials": False} for one in wanted]


COMMON = ("Read who called from GitHub's token", "Make the reader's token",
          "Check out the factory", "Install Python packages and Terraform", "Clone the catalogs")


def test_every_job_starts_the_same_way():
    """But `report`, which reads no catalog and runs no Terraform."""
    starts = [[step(name, job, title) for title in COMMON] for name, job, _ in jobs()
              if job != "report"]
    assert all(start == starts[0] for start in starts)
    assert [step("factory-apply", "report", title) for title in COMMON[:3]] == starts[0][:3]
    apply = [unguarded("factory-apply", job)[:7] for job in load("factory-apply")["jobs"]
             if job != "report"]
    assert all(start == apply[0] for start in apply)
    assert unguarded("factory-apply", "report")[:5] == apply[0][:5]


def test_the_report_needs_nothing_but_the_python_packages():
    """It must say what went wrong, so nothing that could go wrong before it is fetched."""
    found = steps("factory-apply", "report")
    assert [one["name"] for one in found] == [
        *COMMON[:2], "Check out the factory", "Check out the company repo",
        "Check out what the factory published", "Install Python packages", "Fetch the results",
        "Make the writer's token for the report", "Report"]
    install = step("factory-apply", "report", "Install Python packages")["run"]
    assert "terraform" not in install.lower() and "curl" not in install
    assert step("factory-apply", "list", COMMON[3])["run"].startswith(install)
    assert "catalogs" not in str(found[-1])


def test_the_writer_key_is_looked_for_before_anything_else():
    found = {(name, job_name): [one["name"] for one in job["steps"]].count(GUARD)
             for name, job_name, job in jobs()}
    assert found == {key: int(key in GUARDED) for key in found}
    first = [steps(*key)[0] for key in GUARDED]
    assert first[0] == first[1]
    # Whether each secret is there, and nothing of what it holds.
    assert set(first[0]) == {"name", "env", "run"} and first[0]["name"] == GUARD
    assert first[0]["env"] == HAS
    assert "${{" not in first[0]["run"]


@pytest.mark.parametrize("job", ["list", "foundation"])
@pytest.mark.parametrize("app_id, key", [("true", "false"), ("false", "true"),
                                         ("false", "false"), ("", ""), ("true", "true")])
def test_a_writer_key_that_does_not_arrive_stops_the_job(shell, job, app_id, key):
    done = shell.run(step("factory-apply", job, GUARD), HAS_WRITER_APP_ID=app_id,
                     HAS_WRITER_KEY=key)
    if (app_id, key) == ("true", "true"):
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
        return
    assert done.returncode == 1
    said, = done.stdout.splitlines()
    assert said.startswith("::error::")
    for word in ("factory-apply-<cloud>", "WRITER_APP_ID", "WRITER_KEY"):
        assert word in said


def test_when_each_job_of_an_apply_runs():
    found = {name: (job.get("needs"), job.get("if"))
             for name, job in load("factory-apply")["jobs"].items()}
    assert found == {
        "list": (None, None),
        "foundation": ("list", "${{ !cancelled() }}"),
        # Without a function such as always(), both of them must have succeeded.
        "boundary": (["list", "foundation"], "${{ needs.list.outputs.boundaries != '[]' }}"),
        "report": (["list", "foundation", "boundary"],
                   "${{ always() && (needs.list.result == 'success' || "
                   "needs.list.result == 'failure') }}")}


def test_every_result_is_kept_in_an_artifact_of_its_own():
    for job, name in (("foundation", "result-foundation"),
                      ("boundary", "result-${{ matrix.id }}")):
        last = steps("factory-apply", job)[-1]
        assert last["if"] == "${{ always() }}"
        assert last["with"] == {"name": name, "path": "result.json", "overwrite": True,
                                "if-no-files-found": "ignore", "retention-days": 7}
    download, = steps("factory-apply", "report", "download-artifact")
    assert download["with"] == {"pattern": "result-*", "path": "results"}


def test_the_factorys_identity_comes_from_the_environments_variables():
    names = ("DEPLOY_AS", "TENANT_ID", "PROVIDER", "SUBSCRIPTION_ID", "PROJECT")
    wanted = {f"FACTORY_{name}": f"${{{{ vars.FACTORY_{name} }}}}" for name in names}
    for name, job, title in (("factory-check", "check", "Check and plan"),
                             ("factory-apply", "foundation", "Apply the foundation"),
                             ("factory-apply", "boundary", "Apply the boundary")):
        env = step(name, job, title)["env"]
        assert {key: value for key, value in env.items() if key.startswith("FACTORY_")} == wanted
    assert "vars." not in text_of("app-deploy")


def test_python_packages_all_have_checksums():
    text = (ROOT / ".github/requirements.txt").read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    found = {}
    for line in lines:
        assert re.fullmatch(r"[A-Za-z-]+==[0-9.]+(\s+--hash=sha256:[0-9a-f]{64}){2,}\s*", line)
        name, _, version = line.split()[0].partition("==")
        found[name] = version
    assert found == {"attrs": "26.1.0", "jsonschema": "4.26.0",
                     "jsonschema-specifications": "2025.9.1", "PyYAML": "6.0.5",
                     "referencing": "0.37.0", "rpds-py": "2026.12.2",
                     "typing-extensions": "4.16.0"}


# ---- the shell steps ----

class Shell:
    """Runs a step as GitHub does. `python`, `pip`, `curl` and `terraform` are stand-ins."""

    def __init__(self, folder):
        self.work, self.temp = folder / "work", folder / "temp"
        self.bin, self.home = folder / "bin", folder / "home"
        for made in (self.work, self.temp, self.bin, self.home):
            made.mkdir()
        self.files = {name: folder / name.lower() for name in (
            "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ENV", "GITHUB_PATH")}
        for file in self.files.values():
            file.touch()
        self.seen = folder / "seen.json"
        self.claims = {
            "job_workflow_ref": "acme/cloud-factory/.github/workflows/factory-apply.yml"
                                "@refs/tags/v0.2.0", "job_workflow_sha": "a" * 40}
        self.answer = None

    def program(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!{sys.executable}\n{text}", encoding="utf-8")
        path.chmod(0o755)

    def python(self, out="", err="", code=0, more=""):
        """The venv's Python. It notes how it was called."""
        self.program(self.temp / "python/bin/python", f"""\
import json, os, subprocess, sys
json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open({str(self.seen)!r}, "w"))
{more}
sys.stdout.write({out!r}); sys.stderr.write({err!r}); sys.exit({code})
""")

    def token(self):
        body = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).rstrip(b"=").decode()
        return f"e30.{body}.c2ln"

    def curl(self, code=0):
        answer = json.dumps({"value": self.token()}) if self.answer is None else self.answer
        self.program(self.bin / "curl", f"""\
import json, sys
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}}, open({str(self.seen)!r}, "w"))
sys.stdout.write({answer!r}); sys.exit({code})
""")

    def run(self, one, text=None, **env):
        """Run a step with these values in the place of its expressions."""
        given = {}
        for name, value in one.get("env", {}).items():
            value = env.pop(name, value)
            given[name] = value.replace("${{ runner.temp }}", str(self.temp)).replace(
                "${{ github.workspace }}", str(self.work))
            assert "${{" not in given[name], f"{name} is not given"
        kept = {name: os.environ[name] for name in ("GIT_SSL_CAINFO", "no_proxy", "NO_PROXY")
                if name in os.environ}
        script = self.home / "step.sh"
        script.write_text(text or one["run"], encoding="utf-8")
        assert load("factory-check")["defaults"] == {"run": {"shell": "bash"}}
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", script], cwd=self.work,
            capture_output=True, text=True, env={
                "PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home),
                "RUNNER_TEMP": str(self.temp), "GITHUB_WORKSPACE": str(self.work),
                "GITHUB_EVENT_NAME": "push", **kept,
                **{name: str(path) for name, path in self.files.items()}, **given, **env})

    def noted(self):
        return json.loads(self.seen.read_text(encoding="utf-8"))

    def text(self, name):
        return self.files[name].read_text(encoding="utf-8")


@pytest.fixture
def shell(tmp_path):
    folder = tmp_path / "runner"
    folder.mkdir()
    return Shell(folder)


def test_every_shell_step_can_be_parsed_and_is_strict():
    for name, job_name, job in jobs():
        assert load(name)["defaults"] == {"run": {"shell": "bash"}}
        for one in job["steps"]:
            if "run" in one:
                assert "shell" not in one
                assert one["run"].startswith("set -euo pipefail\n"), one["name"]
                done = subprocess.run(["bash", "-n"], input=one["run"], capture_output=True,
                                      text=True)
                assert (done.returncode, done.stderr) == (0, "")


REQUEST = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example/r?v=1",
           "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "ask-secret"}


def read_claims(shell, **env):
    shell.curl()
    return shell.run(step("factory-check", "check", COMMON[0]), **{**REQUEST, **env})


def test_the_claims_come_out(shell):
    done = read_claims(shell)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert shell.text("GITHUB_OUTPUT").splitlines() == [
        "owner=acme", "factory_repo=acme/cloud-factory", f"factory_commit={'a' * 40}",
        "company_name=cloud-factory-company", "company_repo=acme/cloud-factory-company"]
    asked = shell.noted()
    assert "ask-secret" not in " ".join(asked["argv"]) and "--location" not in asked["argv"]
    assert asked["argv"][asked["argv"].index("--proto") + 1] == "=https"
    assert asked["stdin"].splitlines() == [
        'url = "https://token.example/r?v=1&audience=cloud-factory"',
        'header = "Authorization: Bearer ask-secret"']


@pytest.mark.parametrize("name", ["job_workflow_ref", "job_workflow_sha"])
def test_a_token_without_a_claim_stops_the_job(shell, name):
    del shell.claims[name]
    done = read_claims(shell)
    assert done.returncode == 1 and name in done.stdout
    assert shell.text("GITHUB_OUTPUT") == ""


@pytest.mark.parametrize("name, value", [
    *[("job_workflow_ref", value) for value in (
        "acme/cloud-factory/.github/workflows/x.yml@refs/heads/main",
        "acme/cloud-factory/.github/workflows/x.yml@refs/heads/refs/tags/v0.2.0",
        "acme/cloud-factory/.github/workflows/x.yml@refs/tags/v0.2",
        "acme/cloud-factory/.github/workflows/x.yml@refs/tags/v0.2.0-evil",
        "acme/cloud-factory/.github/workflows/x.yml@" + "a" * 40,
        "acme/cloud-factory/evil/.github/workflows/x.yml@refs/tags/v0.2.0",
        "acme/../.github/workflows/x.yml@refs/tags/v0.2.0",
        "./x/.github/workflows/x.yml@refs/tags/v0.2.0",
        "acme/a b/.github/workflows/x.yml@refs/tags/v0.2.0",
        "acme/é/.github/workflows/x.yml@refs/tags/v0.2.0",
        "x\nowner=evil/f/.github/workflows/x.yml@refs/tags/v0.2.0",
        "acme/f/.github/workflows/x.yml@refs/tags/v0.2.0\nowner=evil", 7, None, ["a"])],
    *[("job_workflow_sha", value) for value in (
        "a" * 39, "a" * 41, "A" * 40, "main", "a" * 40 + "\nowner=evil", 1, None)]])
def test_a_badly_formed_claim_stops_the_job(shell, name, value):
    shell.claims[name] = value
    done = read_claims(shell)
    assert done.returncode == 1 and name in done.stdout
    assert shell.text("GITHUB_OUTPUT") == ""
    # `caller` refuses all of these too.
    claims = {"repository": "o/r", "repository_id": "1", "repository_owner_id": "1",
              "ref": "refs/heads/main", "event_name": "push", **shell.claims}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(Exception, match=name):
        caller(lambda audience: f"e30.{body}.c2ln")


@pytest.mark.parametrize("answer", ["", "{}", "no", '{"value": "secret-abc"}',
                                    '{"value": "a.!secret!.c"}', '{"value": 1}'])
def test_an_answer_that_is_no_token_stops_the_job_and_is_not_shown(shell, answer):
    shell.answer = answer
    done = read_claims(shell)
    assert done.returncode == 1 and "secret" not in done.stdout + done.stderr


def test_a_job_that_gets_no_token_stops(shell):
    shell.curl(code=22)
    one = step("factory-check", "check", COMMON[0])
    assert shell.run(one, **REQUEST).returncode != 0
    done = shell.run(one)
    assert done.returncode != 0 and "id-token: write" in done.stderr
    assert shell.text("GITHUB_OUTPUT") == ""


# ---- installing ----

def tools(shell, zip_data=b"a zip", kept=None, name="terraform_1.17.3_linux_amd64.zip"):
    github = shell.work / "factory" / ".github"
    github.mkdir(parents=True)
    kept = kept or hashlib.sha256(zip_data).hexdigest()
    (github / "terraform.sha256").write_text(f"{kept}  {name}\n", encoding="utf-8")
    shell.program(shell.bin / "curl", f"""\
import json, sys
json.dump(sys.argv[1:], open({str(shell.seen)!r}, "w"))
open(sys.argv[sys.argv.index("--output") + 1], "wb").write({zip_data!r})
""")
    shell.program(shell.bin / "unzip", "import sys; open('unzipped', 'w').write('x')")
    pips = shell.temp / "pip.json"
    pip = (f"#!{sys.executable}\nimport json, sys\n"
           f"json.dump(sys.argv[1:], open({str(pips)!r}, 'w'))\n")
    shell.program(shell.bin / "python3", f"""\
import os, sys
assert sys.argv[1:3] == ["-m", "venv"]
os.makedirs(sys.argv[3] + "/bin")
path = sys.argv[3] + "/bin/pip"
open(path, "w").write({pip!r})
os.chmod(path, 0o755)
""")
    one = step("factory-check", "check", COMMON[3])
    text = one["run"].replace("/usr/bin/python3", "python3")
    return shell.run(one, text=text), pips


def test_the_tools_are_installed_by_their_checksums(shell):
    done, pips = tools(shell)
    assert done.returncode == 0, done.stderr
    options = json.loads(pips.read_text())
    assert {"--require-hashes", "--no-deps"} <= set(options)
    assert options[options.index("--only-binary") + 1] == ":all:"
    assert options[options.index("-r") + 1] == "factory/.github/requirements.txt"
    assert shell.noted()[-1] == ("https://releases.hashicorp.com/terraform/1.17.3/"
                                 "terraform_1.17.3_linux_amd64.zip")
    assert (shell.temp / "plugins").is_dir()


@pytest.mark.parametrize("wrong", [{"kept": "0" * 64}, {"name": "another.zip"}])
def test_another_terraform_is_not_unpacked(shell, wrong):
    done, _ = tools(shell, **wrong)
    assert done.returncode != 0
    assert not list(shell.temp.rglob("unzipped"))


def test_the_kept_checksum_is_of_the_terraform_that_is_fetched():
    line = (ROOT / ".github/terraform.sha256").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}  terraform_1\.17\.3_linux_amd64\.zip\n", line)


# ---- the commands ----

RUNS = {  # job and step: the workflow, the values given, the command that must come out
    ("check", "Check and plan"): ("factory-check", "check", {}),
    ("list", "List the boundaries"): ("factory-apply", "list", {}),
    ("foundation", "Apply the foundation"): ("factory-apply", "foundation", {}),
    ("boundary", "Apply the boundary"): (
        "factory-apply", "boundary", {"request": "aws/requests/a b.yaml", "env": "-dev"}),
    ("boundary", "Publish and deliver the handoff"): (
        "factory-apply", "handover", {"request": "aws/requests/a b.yaml", "env": "-dev"}),
    ("report", "Report"): ("factory-apply", "report", {}),
    ("app", "Check, plan and deploy the app"): ("app-deploy", "app", {"env": "-dev"})}
GIVEN = {"CLOUD": "aws", "REQUEST": "aws/requests/a b.yaml", "TARGET_ENV": "-dev",
         "READER_TOKEN": READER, "WRITER_TOKEN": WRITER, "GH_TOKEN": WRITER,
         "COMPANY_REPO": "acme/cloud-factory-company", "LISTED": '[{"id": "a"}]',
         **{f"FACTORY_{name}": "x" for name in (
             "DEPLOY_AS", "TENANT_ID", "PROVIDER", "SUBSCRIPTION_ID", "PROJECT")}}
SUMMED = [run for run in RUNS if run[0] in ("check", "report", "app")]


def start(shell, run, text=None, **env):
    one = step(RUNS[run][0], *run)
    (shell.work / "catalogs" / "public").mkdir(parents=True, exist_ok=True)
    given = {name: value for name, value in GIVEN.items() if name in one["env"]}
    return shell.run(one, text=text, **{**given, **env})


def parsed(shell, monkeypatch):
    argv = shell.noted()["argv"]
    assert argv[:3] == ["-P", "-m", "cloud_factory.cli"]
    monkeypatch.chdir(shell.work)
    return _parser().parse_args(argv[3:])


@pytest.mark.parametrize("run", RUNS)
def test_each_step_starts_its_command(shell, monkeypatch, run):
    shell.python()
    done = start(shell, run)
    assert done.returncode == 0, done.stderr
    args = parsed(shell, monkeypatch)
    _, command, more = RUNS[run]
    assert shell.noted()["argv"][3:5] == ["pipeline", command]
    assert (args.cloud, str(args.company_folder), str(args.published)) == (
        "aws", "company", "published")
    assert args.catalog == ({} if command == "report" else {"public": Path("catalogs/public")})
    if command == "check":
        assert str(args.base) == "base"
    for name, value in more.items():
        assert getattr(args, name) == value
    env = shell.noted()["env"]
    assert env["PYTHONPATH"] == f"{shell.work}/factory/src"
    if command in ("check", "foundation", "boundary", "app"):
        assert env["TERRAFORM"] == f"{shell.temp}/terraform/terraform"
        assert env["TF_PLUGIN_CACHE_DIR"] == f"{shell.temp}/plugins"
    if command in ("foundation", "boundary", "handover"):
        assert str(args.result) == "result.json"
    if command == "app":
        assert str(args.team_folder) == "team"


def test_the_catalogs_are_cloned_beside_the_checkouts(shell, monkeypatch):
    shell.python()
    done = shell.run(step("app-deploy", "app", "Clone the catalogs"), CLOUD="aws",
                     READER_TOKEN=READER)
    assert done.returncode == 0, done.stderr
    args = parsed(shell, monkeypatch)
    assert (args.cloud, str(args.company_folder), str(args.into)) == ("aws", "company", "catalogs")


@pytest.mark.parametrize("event, everything", [
    ("push", False), ("schedule", True), ("workflow_dispatch", True), ("", True)])
def test_only_a_push_runs_no_more_than_what_is_due(shell, monkeypatch, event, everything):
    shell.python(out='[{"id": "a"}]\n')
    done = start(shell, ("list", "List the boundaries"), GITHUB_EVENT_NAME=event)
    assert done.returncode == 0, done.stderr
    assert parsed(shell, monkeypatch).everything is everything
    assert shell.text("GITHUB_OUTPUT") == 'boundaries=[{"id": "a"}]\n'


def test_a_list_that_failed_gives_no_output(shell):
    shell.python(out="", err="refused\n", code=1)
    done = start(shell, ("list", "List the boundaries"))
    assert done.returncode == 1 and "refused" in done.stdout
    assert shell.text("GITHUB_OUTPUT") == ""


@pytest.mark.parametrize("run", SUMMED)
@pytest.mark.parametrize("code", [0, 1, 2])
def test_the_summary_is_shown_also_when_the_command_failed(shell, run, code):
    shell.python(out="## Done\n", err="a reason\n", code=code)
    done = start(shell, run)
    assert done.returncode == code
    assert shell.text("GITHUB_STEP_SUMMARY") == "## Done\n"
    assert "a reason" in done.stdout and "## Done" not in done.stdout


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("code", [0, 1])
def test_nothing_that_a_command_says_is_taken_for_an_order_to_the_runner(shell, run, code):
    evil = "::set-env name=X::y\n##[add-path]z\n"
    shell.python(out=evil, err=evil, code=code)
    done = start(shell, run)
    assert done.returncode == code
    # On one stream: the runner reads two of them in no sure order.
    assert done.stderr == ""
    lines = done.stdout.splitlines()
    (begin, stop), = [(index, line.removeprefix("::stop-commands::"))
                      for index, line in enumerate(lines) if line.startswith("::stop-commands::")]
    assert len(stop) >= 32
    end = lines.index(f"::{stop}::")
    said = [index for index, line in enumerate(lines) if line in evil.splitlines()]
    assert said and all(begin < index < end for index in said)
    shell.python()
    assert stop not in start(shell, run).stdout


def test_the_runner_listens_again_also_after_half_a_line(shell):
    shell.python(err="half a line")
    lines = start(shell, ("foundation", "Apply the foundation")).stdout.splitlines()
    stop, = (line.removeprefix("::stop-commands::") for line in lines if "stop-commands" in line)
    assert f"::{stop}::" in lines


def test_a_very_long_summary_is_cut_to_what_github_takes(shell):
    shell.python(more="sys.stdout.write('x' * 2_000_000)")
    assert start(shell, ("check", "Check and plan")).returncode == 0
    assert 900_000 < len(shell.text("GITHUB_STEP_SUMMARY")) <= 1024 * 1024


def test_the_report_reads_what_was_listed(shell, monkeypatch):
    listed = '[{"id": "a", "request": "aws/requests/$(id)\'`.yaml", "env": "dev"}]'
    shell.python()
    assert start(shell, ("report", "Report"), LISTED=listed).returncode == 0
    args = parsed(shell, monkeypatch)
    assert args.listed.read_text(encoding="utf-8") == listed
    assert str(args.results) == "results"


# ---- git's credentials ----

GIT_RUNS = {("check", "Check and plan"): "reader", ("foundation", "Apply the foundation"): "reader",
            ("boundary", "Apply the boundary"): "both",
            ("boundary", "Publish and deliver the handoff"): "writer",
            ("app", "Check, plan and deploy the app"): "reader"}


def basic(token):
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


@pytest.mark.parametrize("run", [*GIT_RUNS, ("app", "Clone the catalogs")])
def test_a_token_for_git_is_in_the_environment_only_and_masked(shell, run):
    shell.python()
    one = step("app-deploy" if run[0] == "app" else RUNS[run][0], *run)
    done = shell.run(one, **{name: value for name, value in GIVEN.items() if name in one["env"]})
    assert done.returncode == 0, done.stderr
    env = shell.noted()["env"]
    sent = {value.removeprefix("AUTHORIZATION: basic ") for name, value in env.items()
            if name.startswith(("GIT_CONFIG_VALUE_", "PUBLISH_GIT_HEADER")) and value}
    assert sent and sent <= {basic(READER), basic(WRITER)}
    masked = [line for line in done.stdout.splitlines() if line.startswith("::add-mask::")]
    assert {line.removeprefix("::add-mask::") for line in masked} == sent
    rest = "\n".join(line for line in done.stdout.splitlines() if line not in masked)
    everywhere = rest + done.stderr + " ".join(shell.noted()["argv"]) + "".join(
        path.read_text(encoding="utf-8", errors="replace") for folder in (shell.work, shell.temp)
        for path in folder.rglob("*") if path.is_file()) + "".join(map(shell.text, shell.files))
    for secret in (*sent, READER, WRITER):
        assert secret not in everywhere


def git_config(env):
    return {**{name: value for name, value in env.items() if name.startswith("GIT_CONFIG_")},
            "PATH": env["PATH"], "HOME": env["HOME"]}


@pytest.mark.parametrize("run", GIT_RUNS)
def test_git_picks_the_token_by_the_address(shell, monkeypatch, run):
    shell.python()
    start(shell, run)
    noted = shell.noted()["env"]
    # What the pipeline's own git gets, which publishes.
    monkeypatch.setattr(os, "environ", noted)
    env = git_config(github._git_environment())
    monkeypatch.undo()

    def picked(url):
        return subprocess.run(["git", "config", "--get-urlmatch", "http.extraheader", url],
                              env=env, capture_output=True, text=True).stdout.strip()
    reader, writer = (f"AUTHORIZATION: basic {basic(token)}" for token in (READER, WRITER))
    others = reader if GIT_RUNS[run] != "writer" else ""
    company = reader if GIT_RUNS[run] == "reader" else writer
    home = f"{GITHUB}acme/cloud-factory-company"
    for url in (home, f"{home}/info/refs"):
        assert picked(url) == company
    for url in (f"{GITHUB}acme/catalog.git", f"{home}-x", f"{GITHUB}evil/cloud-factory-company"):
        assert picked(url) == others
    for url in ("https://github.com.evil.example/acme/cloud-factory-company",
                "https://evil.example/", "http://github.com/acme/catalog.git"):
        assert picked(url) == ""


def test_git_sends_one_token_and_the_right_one(shell, git_server, tmp_path):  # noqa: F811
    """`git config --get-urlmatch` shows one header, but git adds up all that match, so this looks
    at what is sent."""
    repo = CatalogRepo(tmp_path / "source")
    repo.release("aws/modules/bucket", "1.0.0")
    subprocess.run(["git", "-C", repo.path, "branch", "factory-published"], check=True)
    for name in ("catalog.git", "cloud-factory-company"):
        git_server.serve(f"acme/{name}", repo.path)
    company = f"{git_server.url}acme/cloud-factory-company"
    catalog = f"{git_server.url}acme/catalog.git"
    # The checkout that the job's checkout step made, with no credentials in it.
    published = shell.work / "published"
    subprocess.run(["git", "clone", "-q", "--branch", "factory-published",
                    str(git_server.root / "acme/cloud-factory-company"), published], check=True)
    subprocess.run(["git", "-C", published, "remote", "set-url", "origin", company], check=True)
    record = published / "aws" / "attempts" / "acme-orders-dev.tf.json"
    record.parent.mkdir(parents=True)
    record.write_text("{}", encoding="utf-8")
    # The catalog as Terraform fetches it, and the record as the job publishes it.
    shell.python(more=f"""
subprocess.run(["git", "clone", "-q", {catalog!r}, "module"], check=True)
sys.path.insert(0, {str(ROOT / "src")!r})
from cloud_factory.pipeline.github import publish
from cloud_factory.pipeline.records import Records
publish(Records("published", "aws"), "a record")
""")
    run = ("boundary", "Apply the boundary")
    text = step("factory-apply", *run)["run"]
    assert GITHUB in text
    done = start(shell, run, text=text.replace(GITHUB, git_server.url))
    assert done.returncode == 0, done.stdout + done.stderr
    assert set(map(tuple, git_server.credentials("acme/catalog.git"))) == {
        (f"basic {basic(READER)}",)}
    sent = git_server.credentials("acme/cloud-factory-company")
    assert len(sent) >= 2 and set(map(tuple, sent)) == {(f"basic {basic(WRITER)}",)}


def test_terraform_never_gets_the_writers_token(shell, tmp_path):
    """Terraform runs the catalog's code, during `boundary` too."""
    seen = tmp_path / "terraform-env.json"
    shell.program(shell.bin / "terraform", f"""\
import json, os, sys
json.dump(dict(os.environ), open({str(seen)!r}, "w"))
if sys.argv[1] == "output":
    print("{{}}")
""")
    # As the job does it: sign in, and start Terraform with that.
    shell.python(more=f"""
sys.path.insert(0, {str(ROOT / "src")!r})
from pathlib import Path
from cloud_factory.pipeline.signin import signed_in
from cloud_factory.pipeline.terraform import Terraform
identity = {{"cloud": "aws", "auth": "oidc", "deploy_as": "role"}}
with signed_in(identity, Path("."), lambda audience: "token") as env:
    Terraform({str(shell.bin / "terraform")!r}, "aws", env).outputs("{{}}")
""")
    done = start(shell, ("boundary", "Apply the boundary"))
    assert done.returncode == 0, done.stdout + done.stderr
    env = json.loads(seen.read_text(encoding="utf-8"))
    assert not [name for name, value in env.items() if WRITER in value or basic(WRITER) in value]
    assert [value for name, value in env.items() if name.startswith("GIT_CONFIG_VALUE_")] == [
        f"AUTHORIZATION: basic {basic(READER)}"]
