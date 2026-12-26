import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from cloud_factory import cli, inputs
from cloud_factory.boundaries import check_requests
from cloud_factory.cli import main
from cloud_factory.company import effective_company, item_version
from cloud_factory.documents import dump_yaml, load_yaml, parse_yaml
from cloud_factory.interview import company_from_answers, summary
from cloud_factory.schemas import validate

REPO = Path(__file__).parent.parent
SAMPLES = Path(__file__).parent / "samples"
TODAY = "2026-12-22"
ITEMS = {"solutions": ("foundation", "account", "boundary", "api-postgres", "vm-backup",
                       "kubernetes-service"),
         "blueprints": ("data-landing-zone", "private-ai-docs")}
REGIONS = {"azure": "eastus", "aws": "us-east-1", "gcp": "us-east1"}
GUARDRAILS = ("allowed_regions", "public_ip", "public_storage", "identity_keys",
              "encryption_at_rest", "audit_logs", "required_tags")


@pytest.fixture
def run(capsys):
    """Run the command line. Returns (exit code, stdout, stderr)."""
    def run(*argv):
        code = main([str(word) for word in argv])
        out, err = capsys.readouterr()
        assert "Traceback" not in err
        if code:
            assert out == "", "nothing may be written to stdout on failure"
        return code, out, err
    return run


@pytest.fixture
def ok(run):
    def ok(*argv):
        code, out, err = run(*argv)
        assert (code, err) == (0, "")
        return out
    return ok


@pytest.fixture
def fail(run):
    """The lines on stderr of a command that must exit with `status`."""
    def fail(*argv, status=1):
        code, _, err = run(*argv)
        assert code == status, err
        return err.splitlines()
    return fail


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = doc if isinstance(doc, str) else dump_yaml(doc)
    path.write_text(text, encoding="utf-8")
    return path


def tf_output(path, sensitive=(), **values):
    """A file in the shape `terraform output -json` prints."""
    return write(path, json.dumps({name: {"value": value, "type": "dynamic",
                                          "sensitive": name in sensitive}
                                   for name, value in values.items()}))


def release_catalog(repo, cloud):
    settings = {"type": "object", "additionalProperties": False,
                "properties": {"name": {"type": "string"}}}
    for folder, names in ITEMS.items():
        for name in names:
            own = name not in ("foundation", "account", "boundary")
            repo.release(f"{cloud}/{folder}/{name}", item_version(cloud, name),
                         **({"settings": settings} if own else {}))


class Company:
    """A company's repository with everything the commands read."""

    def __init__(self, root: Path, cloud: str, catalog: Path, ok):
        self.root, self.cloud, self.ok = root, cloud, ok
        self.catalog = ("--catalog", f"public={catalog}")
        answers = SAMPLES / "answers" / f"{cloud}-new.yaml"
        self.spec = write(root / "company.yaml", ok("interview", answers))
        self.effective = parse_yaml(ok("company", self.spec))
        self.request = write(root / "orders.yaml", {
            "schema": "request/v1", "app": "orders", "owner_group": "platform-team",
            "team_repo": "acme/orders",
            "team_repo_ids": {"owner": "1234567", "repository": "7654321"},
            "cost_center": "1234", "region": REGIONS[cloud],
            "environments": {"dev": {"place": "workloads/nonprod"},
                             "prod": {"place": "workloads/prod"}}})
        self.places = tf_output(root / "places.json", place_ids={
            place: f"id-of-{place}" for place in self.effective["hierarchy"]})

    def account_output(self):
        values = {"boundary_id": "acme-orders-dev",
                  "cloud_id": {"azure": "sub-1", "aws": "111122223333",
                               "gcp": "acme-orders-dev"}[self.cloud],
                  "enforced_by": dict.fromkeys(GUARDRAILS, "cloud")}
        # Terraform leaves an output that is null out altogether.
        if self.cloud == "aws":
            values["admin_role"] = "arn:aws:iam::111122223333:role/FactoryAdmin"
        return tf_output(self.root / "account.json", **values)

    def boundary_outputs(self, state_bucket):
        state = {"bucket": state_bucket, "prefix": "apps/"}
        identity = {"deploy_as": "deployer", "auth": "oidc"}
        if self.cloud == "aws":
            state["region"] = "us-east-1"
        elif self.cloud == "azure":
            state = {"bucket": "tfstate", "prefix": "apps/", "storage_account": state_bucket}
            identity["tenant_id"] = "tenant-1"
        else:
            identity["provider"] = ("projects/123/locations/global/workloadIdentityPools/"
                                    "github/providers/github")
        return tf_output(self.root / "outputs.json", boundary_id="acme-orders-dev",
                         state=state, deploy_identity=identity)

    def command(self, name, **replaced):
        """The arguments of the factory command `name`."""
        files = {"spec": self.spec, "request": self.request, "places": self.places,
                 **replaced}
        if name == "foundation":
            return ("foundation", files["spec"], *self.catalog)
        start = (name, files["spec"], files["request"], "--env", "dev", "--today", TODAY)
        if name == "account":
            return (*start, "--places", files["places"], *self.catalog)
        account = files.get("account") or self.account_output()
        if name == "boundary":
            return (*start, "--account", account, *self.catalog)
        outputs = files.get("outputs") or self.boundary_outputs("acme-orders-dev-tfstate")
        return (*start, "--account", account, "--outputs", outputs, *self.catalog)

    def team(self, handoff_text, **app_changes):
        """The team's repository and the published copy. Returns the `app` arguments."""
        published = write(self.root / "published" / "handoff.dev.yaml", handoff_text)
        write(self.root / "team" / "handoff.dev.yaml", handoff_text)
        app = write(self.root / "team" / "app.yaml", {
            "schema": "app/v1", "boundary": "./handoff.dev.yaml",
            "use": [{"blueprint": f"{self.cloud}/data-landing-zone",
                     "settings": {"name": "orders-data"}}], **app_changes})
        return ("app", app, "--today", TODAY, "--published", published, "--company", self.spec, *self.catalog)


@pytest.fixture
def make(tmp_path, catalog_repo, ok):
    def make(cloud="aws"):
        release_catalog(catalog_repo, cloud)
        return Company(tmp_path / "company", cloud, catalog_repo.path, ok)
    return make


@pytest.fixture
def aws(make):
    return make("aws")


# ---- from the interview to an app root ----

@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_answers_to_app_root(cloud, make, ok):
    company = make(cloud)
    listed = ok("requests", company.spec, company.request).splitlines()
    assert [line.split()[0] for line in listed] == ["acme-orders-dev", "acme-orders-prod"]
    foundation = json.loads(ok(*company.command("foundation")))
    assert list(foundation["module"]) == ["foundation"]
    account = json.loads(ok(*company.command("account")))
    assert account["module"]["account"]["boundary"]["place_id"] == "id-of-workloads/nonprod"
    boundary = json.loads(ok(*company.command("boundary")))
    bucket = boundary["module"]["boundary"]["state_bucket"]
    outputs = company.boundary_outputs(bucket)
    handoff = ok(*company.command("handoff", outputs=outputs))
    assert parse_yaml(handoff)["boundary"]["id"] == "acme-orders-dev"
    app = json.loads(ok(*company.team(handoff)))
    assert list(app["module"]) == ["data_landing_zone"]


def test_the_same_command_gives_the_same_bytes(aws):
    def installed(argv, seed):
        env = {**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-m", "cloud_factory.cli", *map(str, argv)],
                              capture_output=True, env=env, cwd=aws.root)
        assert (done.returncode, done.stderr) == (0, b"")
        return done.stdout

    for name in ("foundation", "account", "boundary", "handoff"):
        argv = aws.command(name)
        assert installed(argv, "1") == installed(argv, "2")
    app = aws.team(installed(aws.command("handoff"), "1").decode("utf-8"))
    assert installed(app, "1") == installed(app, "2")


def test_the_entry_point_runs_in_its_own_process(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}

    def run(*argv):
        return subprocess.run([sys.executable, "-m", "cloud_factory.cli", *argv],
                              capture_output=True, env=env, cwd=tmp_path, text=True)

    done = run("interview", str(SAMPLES / "answers" / "aws-new.yaml"))
    assert (done.returncode, done.stderr) == (0, "")
    assert parse_yaml(done.stdout)["cloud"] == "aws"
    done = run("company", "nothing.yaml")
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr.startswith("nothing.yaml: cannot be read")
    assert run("nonsense").returncode == 2


def test_the_questions_have_one_copy_inside_the_package():
    found = [path.relative_to(REPO) for path in REPO.rglob("questions.yaml")]
    assert found == [Path("src/cloud_factory/data/questions.yaml")]


# ---- rejected specs ----

def test_bad_spec_prints_every_problem_and_exits_1(fail, tmp_path, company_doc):
    company_doc["colour"] = "blue"
    company_doc["company"] = "Acme Corp"
    spec = write(tmp_path / "bad.yaml", company_doc)
    lines = fail("company", spec)
    assert len(lines) == 2
    assert all(line.startswith(f"{spec}: ") for line in lines)
    assert any("colour" in line for line in lines)


def test_missing_file_exits_1_with_its_name(fail, tmp_path):
    assert str(tmp_path / "gone.yaml") in fail("company", tmp_path / "gone.yaml")[0]


@pytest.mark.parametrize("content", [b"\xff\xfe\x00", None, b"[1, 2]", b"a: [", b""])
def test_unreadable_specs(content, fail, tmp_path):
    spec = tmp_path / "spec.yaml"
    if content is None:
        spec.mkdir()
    else:
        spec.write_bytes(content)
    lines = fail("company", spec)
    assert len(lines) == 1 and lines[0].startswith(f"{spec}: ")


def test_control_characters_are_made_visible(fail, tmp_path, company_doc):
    company_doc["\x1b[31m\r\nred"] = 1
    lines = fail("company", write(tmp_path / "company.yaml", company_doc))
    assert len(lines) == 1
    assert "\x1b" not in lines[0] and "\\x1b[31m\\r\\nred" in lines[0]


def test_an_unexpected_error_is_one_line(fail, tmp_path, monkeypatch):
    def broken(overrides):
        raise KeyError("x\ny")
    monkeypatch.setattr(inputs, "effective_company", broken)
    lines = fail("company", write(tmp_path / "company.yaml", "a: 1\n"))
    assert len(lines) == 1 and "KeyError" in lines[0]


# ---- wrong usage ----

@pytest.mark.parametrize("argv", [
    (), ("nonsense",), ("company",),
    ("foundation", "s.yaml"),
    ("foundation", "s.yaml", "--catalog", "public"),
    ("foundation", "s.yaml", "--catalog", "=path"),
    ("foundation", "s.yaml", "--catalog", "public="),
    ("foundation", "s.yaml", "--catalog", "public=a", "--catalog", "public=b"),
    ("foundation", "s.yaml", "--catalog", "public=a", "--today", TODAY),
    ("account", "s.yaml", "r.yaml", "--env", "dev", "--places", "p", "--catalog", "a=b",
     "--today", "yesterday"),
    ("account", "s.yaml", "r.yaml", "--env", "dev", "--places", "p", "--catalog", "a=b",
     "--today", "20261222"),
    ("account", "s.yaml", "r.yaml", "--env", "dev", "--places", "p", "--catalog", "a=b",
     "--today", "2026-02-30"),
])
def test_wrong_usage_exits_2(argv, fail):
    assert fail(*argv, status=2)


def test_unknown_catalog_source(aws, fail):
    lines = fail(*aws.command("foundation"), "--catalog", "private=somewhere")
    assert lines == ["--catalog private: is not one of catalog.sources in the company spec"]


def test_catalog_source_not_given(aws, fail):
    lines = fail("foundation", aws.spec, "--catalog", "other=x")
    assert any("other: is not one of catalog.sources" in line for line in lines)
    assert any("no local clone given for source public" in line for line in lines)


@pytest.mark.parametrize("path", ["nowhere", "company.yaml", "."])
def test_catalog_that_is_no_checkout(path, aws, fail):
    lines = fail("foundation", aws.spec, "--catalog", f"public={aws.root / path}")
    assert all(line.startswith("catalog.approved.") for line in lines)


def test_unknown_environment(aws, fail):
    argv = [("staging" if word == "dev" else word) for word in aws.command("account")]
    assert fail(*argv) == [f"--env: {aws.request} has no environment staging; "
                           "it has dev, prod"]


def test_requests_are_checked_together(aws, fail):
    other = write(aws.root / "again.yaml", load_yaml(aws.request))
    lines = fail("requests", aws.spec, aws.request, other, aws.root / "gone.yaml")
    assert any("acme-orders-dev: is the boundary ID of" in line for line in lines)
    assert any("gone.yaml: cannot be read" in line for line in lines)
    assert any("is given twice" in line
               for line in fail("requests", aws.spec, aws.request, aws.request))


def test_unreadable_requests_are_reported_with_a_bad_company(fail, tmp_path):
    spec = write(tmp_path / "company.yaml", "cloud: aws\n")
    lines = fail("requests", spec, tmp_path / "gone.yaml")
    assert any(line.startswith(f"{spec}: ") for line in lines)
    assert any("gone.yaml: cannot be read" in line for line in lines)


def test_today_is_the_date_in_utc(aws, ok, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return datetime(2027, 1, 1, 0, 30, tzinfo=tz)

    spec = load_yaml(aws.spec)
    spec["exceptions"] = [{"guardrail": "public_ip", "value": "allowed", "reason": "test",
                           "boundaries": ["acme-orders-dev"], "expires": "2026-12-31"}]
    write(aws.spec, spec)
    monkeypatch.setattr(cli, "datetime", Clock)
    argv = list(aws.command("account"))
    del argv[argv.index("--today"):argv.index("--today") + 2]
    assert json.loads(ok(*argv))["module"]["account"]["guardrails"]["public_ip"] == "denied"
    argv += ["--today", "2026-12-31"]
    assert json.loads(ok(*argv))["module"]["account"]["guardrails"]["public_ip"] == "allowed"


# ---- policy files ----

def with_policy(company, file):
    spec = load_yaml(company.spec)
    spec["policies"] = [{"name": "deny-root", "place": "workloads/prod", "file": file}]
    write(company.spec, spec)
    return company.command("foundation")


def test_policy_files_are_read_beside_the_spec(aws, ok):
    write(aws.root / "policies" / "deny.json", '{"a": "${x}"}')
    argv = with_policy(aws, "policies/deny.json")
    module = json.loads(ok(*argv))["module"]["foundation"]
    assert module["policies"][0]["document"] == '{"a": "$${x}"}'


@pytest.mark.parametrize("file", ["/etc/hostname", "../secret", "link", "linked-dir/secret"])
def test_policy_file_outside_the_folder(file, aws, fail):
    write(aws.root.parent / "secret", "do not show this")
    (aws.root / "link").symlink_to(aws.root.parent / "secret")
    (aws.root / "linked-dir").symlink_to(aws.root.parent)
    lines = fail(*with_policy(aws, file))
    assert len(lines) == 1 and "policies[0].file" in lines[0]
    assert "do not show this" not in lines[0]


def test_absolute_policy_path_inside_the_folder_is_refused(aws, fail):
    path = write(aws.root / "deny.json", "{}")
    assert "policies[0].file" in fail(*with_policy(aws, str(path)))[0]


@pytest.mark.parametrize("content", [None, b"\xff\xfe", "directory", "loop"])
def test_policy_file_that_cannot_be_read(content, aws, fail):
    path = aws.root / "deny.json"
    if content == "directory":
        path.mkdir()
    elif content == "loop":
        path.symlink_to(path)
    elif content:
        path.write_bytes(content)
    lines = fail(*with_policy(aws, "deny.json"))
    assert len(lines) == 1 and "deny.json" in lines[0]


# ---- terraform outputs ----

@pytest.mark.parametrize("text", [
    "", "not json", "[]", '{"place_ids": {}}', '{"place_ids": "x"}',
    '{"place_ids": {"value": {}}}', '{"place_ids": {"value": NaN, "sensitive": false}}',
    '{"place_ids": {"value": "x", "sensitive": false}}',
    '{"place_ids": {"value": {"workloads/nonprod": 1}, "sensitive": false}}', "{}",
    "[" * 100000])
def test_malformed_terraform_output(text, aws, fail):
    places = write(aws.root / "bad.json", text)
    lines = fail(*aws.command("account", places=places))
    assert len(lines) == 1 and lines[0].startswith(f"{places}: ")


def test_missing_terraform_output_file(aws, fail):
    for places in (aws.root / "gone.json", aws.root):
        assert fail(*aws.command("account", places=places))[0].startswith(f"{places}: ")


@pytest.mark.parametrize("name", ["state", "deploy_identity", "extra"])
def test_sensitive_output_is_refused_by_name(name, aws, fail):
    outputs = tf_output(aws.root / "secret.json", sensitive=(name,),
                        **{name: {"password": "hunter2"}})
    lines = fail(*aws.command("handoff", outputs=outputs))
    assert len(lines) == 1 and f": {name}: is marked sensitive" in lines[0]
    assert "hunter2" not in lines[0]


# ---- the app gate ----

def test_app_takes_its_decisions_from_the_published_handoff(aws, ok, fail):
    handoff = ok(*aws.command("handoff"))
    argv = aws.team(handoff)
    edited = parse_yaml(handoff)
    edited["permissions"]["may_combine_solutions"] = True
    write(aws.root / "team" / "handoff.dev.yaml", edited)
    assert fail(*argv) == ["handoff: differs from the published copy in permissions; "
                           "use the file the factory published, without changes"]


def test_app_refuses_a_handoff_the_company_spec_has_left_behind(aws, ok, fail, monkeypatch):
    spec = load_yaml(aws.spec)
    spec["exceptions"] = [{"guardrail": "public_ip", "value": "allowed", "reason": "test",
                           "boundaries": ["acme-orders-dev"], "expires": TODAY}]
    write(aws.spec, spec)
    argv = list(aws.team(ok(*aws.command("handoff"))))
    ok(*argv)
    argv[argv.index("--today") + 1] = "2026-12-23"
    [line] = fail(*argv)
    assert "the published handoff is out of date for guardrails.public_ip" in line

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return datetime(2026, 12, 23, 0, 30, tzinfo=tz)

    monkeypatch.setattr(cli, "datetime", Clock)
    del argv[argv.index("--today"):argv.index("--today") + 2]
    assert fail(*argv) == [line]


@pytest.mark.parametrize("boundary", ["../published/handoff.dev.yaml", "/etc/hostname",
                                      "gone.yaml", ".", 5])
def test_app_spec_must_name_a_handoff_beside_it(boundary, aws, ok, fail):
    argv = aws.team(ok(*aws.command("handoff")), boundary=boundary)
    lines = fail(*argv)
    assert len(lines) == 1 and "boundary" in lines[0]


def test_app_problems_are_all_reported(aws, ok, fail):
    argv = aws.team(ok(*aws.command("handoff")), use=[{"blueprint": "aws/nothing"}],
                    extra=1)
    assert len(fail(*argv)) == 2


@pytest.mark.parametrize("text", ["schema: handoff/v1\n", "[]", "a: [", None])
def test_bad_published_handoff(text, aws, ok, fail):
    argv = aws.team(ok(*aws.command("handoff")))
    published = argv[argv.index("--published") + 1]
    published.unlink()
    if text is not None:
        published.write_text(text, encoding="utf-8")
    lines = fail(*argv)
    assert lines and all(line.startswith(f"{published}: ") for line in lines)


# ---- interview and catalog ----

def test_interview_reruns_on_an_existing_spec(aws, ok, tmp_path):
    answers = write(tmp_path / "answers.yaml", {"discuss": "#cloud"})
    spec = parse_yaml(ok("interview", answers, "--existing", aws.spec))
    assert spec["platform_team"]["discuss"] == "#cloud" and spec["company"] == "acme"


def test_interview_takes_other_questions(ok, fail, tmp_path):
    answers = write(tmp_path / "answers.yaml", {"discuss": "#cloud"})
    for text in ({"a": 1}, {"questions": [{"id": "x"}]}, {"questions": "x"}):
        questions = write(tmp_path / "questions.yaml", text)
        lines = fail("interview", answers, "--questions", questions)
        assert len(lines) == 1 and lines[0].startswith(f"{questions}: ")
    questions = write(tmp_path / "questions.yaml", {"questions": []})
    assert "discuss: is not a question; check the spelling" in fail(
        "interview", answers, "--questions", questions)


def test_catalog(aws, ok, fail, tmp_path):
    assert ok("catalog", aws.catalog[1].partition("=")[2]) == "ok\n"
    assert "no catalog items" in fail("catalog", tmp_path / "gone")[0]


# ---- the README ----

def test_the_readme_examples_are_valid_specs():
    text = (REPO / "README.md").read_text(encoding="utf-8")
    examples = [parse_yaml(block) for block in re.findall(r"```yaml\n(.*?)```", text, re.S)]
    answers, *specs = examples
    assert [doc["schema"] for doc in specs] == ["request/v1", "app/v1"]
    company = effective_company(company_from_answers(cli._questions(None), answers))
    [boundary] = [b.id for b in check_requests(company, {"orders.yaml": specs[0]})
                  if b.env == "dev"]
    assert boundary == "acme-orders-dev"
    for doc in specs:
        validate(doc, doc["schema"].partition("/")[0])
    for kind in ("request", "app"):
        assert f"](src/cloud_factory/data/schemas/{kind}.v1.json)" in text


def shell_lines(file):
    text = (REPO / file).read_text(encoding="utf-8")
    return [line for block in re.findall(r"```sh\n(.*?)```", text, re.S)
            for line in block.splitlines()]


@pytest.mark.parametrize("file", ["README.md", "interview/README.md"])
def test_no_documented_command_can_empty_a_file_when_it_fails(file):
    for line in shell_lines(file):
        assert not line.startswith("mv "), line
        target = re.search(r"> (\S+)", line)
        if target and not target[1].endswith("/main.tf.json"):  # Terraform refuses an empty one
            assert f"> {target[1]} && mv {target[1]} " in line, line


def test_the_readme_names_the_boundary_in_its_own_files():
    lines = [line for line in shell_lines("README.md") if "--env" in line or " app " in line]
    assert len(lines) == 4
    for line in lines:
        files = [word for word in line.split()
                 if re.search(r"account|boundary|handoff|app", word)
                 and re.search(r"[/.]", word) and not re.search(r"catalog|cloud_factory", word)]
        assert files and all("acme-orders-dev" in word for word in files), line


def test_the_published_files_are_the_companys(run, capsys):
    wanted = "the company's repository, from its protected main branch, never the team's"
    assert main(["app", "--help"]) == 0
    assert " ".join(capsys.readouterr().out.split()).count(wanted) == 2
    text = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    assert wanted in text and "factory's own repository" not in text


# ---- writing the result ----

def closed_pipe():
    read, write_end = os.pipe()
    os.close(read)
    return write_end


@pytest.mark.parametrize("unbuffered", ["", "1"])
@pytest.mark.parametrize("target", ["full", "pipe", "closed"])
@pytest.mark.parametrize("argv", [
    ("interview", str(SAMPLES / "answers" / "aws-new.yaml")), ("--help",)])
def test_stdout_that_cannot_be_written(argv, target, unbuffered, tmp_path):
    if target == "full" and not os.path.exists("/dev/full"):
        pytest.skip("needs /dev/full")
    env = {**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONUNBUFFERED": unbuffered}
    settings = {}
    if target == "closed":
        settings["preexec_fn"] = lambda: os.close(1)
    else:
        settings["stdout"] = (os.open("/dev/full", os.O_WRONLY) if target == "full"
                              else closed_pipe())
    try:
        done = subprocess.run([sys.executable, "-m", "cloud_factory.cli", *argv], env=env,
                              cwd=tmp_path, stderr=subprocess.PIPE, text=True, **settings)
    finally:
        if "stdout" in settings:
            os.close(settings["stdout"])
    lines = done.stderr.splitlines()
    assert done.returncode == 1, done.stderr
    assert len(lines) == 1 and lines[0].startswith("stdout: cannot be written"), done.stderr


# ---- repeated keys, repeated files, --today and the summary ----

@pytest.mark.parametrize("text, name", [
    ('{"place_ids": {"value": {}, "sensitive": true, "sensitive": false}}', "sensitive"),
    ('{"place_ids": {"value": {"platform": "a", "platform": "b"}, "sensitive": false}}',
     "platform"),
    ('{"place_ids": 1, "place_ids": 2}', "place_ids")])
def test_repeated_key_in_terraform_output(text, name, aws, fail):
    places = write(aws.root / "bad.json", text)
    assert fail(*aws.command("account", places=places)) == [f"{places}: {name}: appears twice"]


@pytest.mark.parametrize("again", ["./orders.yaml", "sub/../orders.yaml", "link.yaml"])
def test_one_request_file_under_two_names(again, aws, fail, monkeypatch):
    (aws.root / "sub").mkdir()
    (aws.root / "link.yaml").symlink_to(aws.request)
    monkeypatch.chdir(aws.root)
    assert fail("requests", "company.yaml", "orders.yaml", again) == [
        f"{again}: is given twice"]


def test_requests_takes_today(aws, ok, fail):
    spec = load_yaml(aws.spec)
    spec["exceptions"] = [{"guardrail": "allowed_regions", "value": ["eu-west-1"],
                           "reason": "test", "boundaries": ["acme-orders-dev"],
                           "expires": "2026-12-31"}]
    write(aws.spec, spec)
    argv = ("requests", aws.spec, aws.request, "--today")
    assert "not an allowed region" in fail(*argv, "2026-12-31")[0]
    assert "acme-orders-dev" in ok(*argv, "2027-01-01")


def test_requests_notes_exceptions_that_match_none_of_them(aws, run, fail):
    spec = load_yaml(aws.spec)
    spec["exceptions"] = [
        {"guardrail": "public_ip", "value": "allowed", "reason": "test",
         "boundaries": boundaries, "expires": "2027-01-31"}
        for boundaries in (["acme-orders-dev"], ["acme-orders-dve", "acme-orders-prod"],
                           ["acme-billing-dev"])]
    write(aws.spec, spec)
    argv = ("requests", aws.spec, aws.request, "--today", TODAY)
    code, out, err = run(*argv)
    assert code == 0 and len(out.splitlines()) == 2
    note = ("is not a boundary of the requests given; give the request that makes it, or check "
            "the spelling")
    assert err.splitlines() == [
        f"note: {aws.spec}: exceptions[1].boundaries[0]: acme-orders-dve {note}",
        f"note: {aws.spec}: exceptions[2].boundaries[0]: acme-billing-dev {note}"]
    assert not any(line.startswith("note:") for line in fail(*argv[:3], aws.root / "gone.yaml"))


def test_interview_summary(aws, ok, fail, tmp_path):
    answers = write(tmp_path / "answers.yaml", {"discuss": "#cloud"})
    spec = parse_yaml(ok("interview", answers, "--existing", aws.spec))
    assert ok("interview", answers, "--existing", aws.spec, "--summary") == summary(spec)
    assert fail("interview", answers, "--summary")
