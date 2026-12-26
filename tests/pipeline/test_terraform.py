"""Terraform as the pipelines run it. Most tests need the real binary, named by TERRAFORM."""
import json
import os
import re
import shutil
import sys
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest

from cloud_factory.errors import SpecError
from cloud_factory.pipeline import terraform as tf
from cloud_factory.pipeline.signin import Environment
from cloud_factory.pipeline.terraform import Terraform


@pytest.fixture
def binary():
    path = os.environ.get("TERRAFORM")
    if not path:
        pytest.skip("TERRAFORM is not set")
    return path


@pytest.fixture
def terraform(binary):
    return Terraform(binary, "aws", {})


def script(tmp_path, body):
    """A stand-in for the terraform binary: a Python script with `args`, its arguments."""
    path = tmp_path / "terraform"
    path.write_text(f"#!{sys.executable}\nimport json, os, sys\nargs = sys.argv[1:]\n{body}",
                    encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def recording(tmp_path, binary):
    """The real binary, noting each call's arguments and the files it found."""
    log = tmp_path / "calls"
    wrapper = script(tmp_path, f"""
with open({str(log)!r}, "a") as log:
    log.write(json.dumps([args, sorted(os.listdir())]) + "\\n")
os.execv({shutil.which(binary) or binary!r}, ["terraform", *args])
""")
    return wrapper, lambda: [json.loads(line) for line in log.read_text().splitlines()]


def root(tmp_path, resource=None, output=None):
    """A root whose state is in `tmp_path`, so that it lasts from one run to the next."""
    doc = {"terraform": {"backend": {"local": {"path": str(tmp_path / "terraform.tfstate")}}},
           "resource": resource or {"terraform_data": {"x": {"input": "a"}}}}
    if output is not None:
        doc["output"] = output
    return json.dumps(doc)


_PET = {"random_pet": {"p": {}}}


def test_a_saved_plan_is_applied_and_gives_outputs(terraform, tmp_path):
    text = root(tmp_path, output={"x": {"value": "a"}})
    plan = terraform.plan(text)
    assert plan.doc["output_changes"]["x"]["after"] == "a"
    expected = {"x": {"value": "a", "type": "string", "sensitive": False}}
    assert terraform.apply(plan) == expected
    assert terraform.outputs(text) == expected


def test_a_second_plan_has_the_new_serial(terraform, tmp_path):
    first = terraform.plan(root(tmp_path))
    assert (first.lineage, first.serial) == ("", 0)
    terraform.apply(first)
    second = terraform.plan(root(tmp_path))
    state = json.loads((tmp_path / "terraform.tfstate").read_text())
    assert second.lineage == state["lineage"] != ""
    assert second.serial == 1


def test_a_provider_in_the_lock_is_used(terraform, tmp_path):
    plan = terraform.plan(root(tmp_path, _PET))
    assert [change["type"] for change in plan.doc["resource_changes"]] == ["random_pet"]


def test_a_provider_outside_the_lock_is_refused(binary, tmp_path):
    wrapper, calls = recording(tmp_path, binary)
    text = root(tmp_path, {"null_resource": {"n": {}}})
    for run in ("plan", "outputs"):
        with pytest.raises(SpecError, match="hashicorp/null"):
            getattr(Terraform(wrapper, "aws", {}), run)(text)
    assert {args[0] for args, _ in calls()} == {"init"}


def test_a_wrong_checksum_is_refused(terraform, tmp_path, monkeypatch):
    # A cache would be trusted to fill itself, so this goes to the registry.
    monkeypatch.delenv("TF_PLUGIN_CACHE_DIR", raising=False)
    wrong = re.sub(r'"(h1|zh):[^"]*"', lambda match: f'"{match[1]}:{"0" * 43}="',
                   tf.lock_text("aws"))
    monkeypatch.setattr(tf, "lock_text", lambda cloud: wrong)
    with pytest.raises(SpecError, match="terraform init"):
        terraform.plan(root(tmp_path, _PET))


def test_the_folder_holds_only_our_files_before_init(binary, tmp_path):
    wrapper, calls = recording(tmp_path, binary)
    Terraform(wrapper, "aws", {}).plan(root(tmp_path))
    args, found = calls()[0]
    assert args[0] == "init"
    # errors.txt takes this call's own error output.
    assert found == [".terraform.lock.hcl", "errors.txt", "main.tf.json"]


def test_only_a_plan_without_the_lock_leaves_the_state_unlocked(binary, tmp_path):
    wrapper, calls = recording(tmp_path, binary)
    runner = Terraform(wrapper, "aws", {})
    runner.plan(root(tmp_path), lock=False)
    runner.apply(runner.plan(root(tmp_path)))
    unlocked = ["-lock=false" in args for args, _ in calls() if args[0] == "plan"]
    assert unlocked == [True, False]
    assert not any("-lock=false" in args for args, _ in calls() if args[0] != "plan")


def test_a_changed_plan_file_is_not_applied(terraform, tmp_path):
    plan = terraform.plan(root(tmp_path))
    other = terraform.plan(root(tmp_path, {"terraform_data": {"y": {"input": "b"}}}))
    shutil.copyfile(other.file, plan.file)
    with pytest.raises(SpecError, match="changed"):
        terraform.apply(plan)
    assert not (tmp_path / "terraform.tfstate").exists()


def test_a_plan_from_elsewhere_is_not_applied(terraform, binary, tmp_path):
    plan = terraform.plan(root(tmp_path))
    with pytest.raises(SpecError, match="changed"):
        Terraform(binary, "aws", {}).apply(plan)
    with pytest.raises(SpecError, match="changed"):
        terraform.apply(replace(plan, file=plan.folder / "main.tf.json"))
    assert not (tmp_path / "terraform.tfstate").exists()


def test_a_failure_says_what_failed_and_shows_no_value(terraform, tmp_path, capfd):
    check = {"condition": "${terraform_data.x.input == \"b\"}",
             "error_message": "not s3cret-value"}
    text = root(tmp_path, {"terraform_data": {
        "x": {"input": "a"},
        "y": {"input": "s3cret-value", "lifecycle": {"precondition": [check]}}}})
    with pytest.raises(SpecError) as raised:
        terraform.plan(text)
    assert str(raised.value) == "terraform plan: Resource precondition failed"
    assert "s3cret-value" not in "".join(capfd.readouterr())


def failing(tmp_path, *errors, noise=""):
    """A stand-in that fails with `errors`, framed as Terraform frames what it reports."""
    stderr = noise + "".join(
        "\u2577\n" + "".join(f"\u2502 {line}\n" for line in error.split("\n")) + "\u2575\n"
        for error in errors)
    return script(tmp_path, f"""
print("s3cret-value")
sys.stderr.write({stderr!r})
sys.exit(1)
""")


def problems(binary, text="{}"):
    with pytest.raises(SpecError) as raised:
        Terraform(binary, "aws", {}).plan(text)
    return raised.value.problems


@pytest.mark.parametrize("summary, shown", [
    ('no thing called "s3cret-value" here', 'no thing called "\u2026" here'),
    ("no thing called 's3cret-value' here", "no thing called '\u2026' here"),
    ("no thing called `s3cret-value` here", "no thing called `\u2026` here"),
    ('not "a \\"s3cret-value\\"" here', 'not "\u2026" here'),
    ("not 'it's-s3cret-value' here", "not '\u2026' here"),
    ('no thing called "s3cret-value', 'no thing called "\u2026'),
    ("no thing called 's3cret-value", "no thing called '\u2026"),
    ("no thing called `s3cret-value", "no thing called `\u2026"),
    ('("one") and \'s3cret-value\': AccessDenied', '("\u2026") and \'\u2026\': AccessDenied'),
])
def test_what_is_quoted_is_masked(tmp_path, capfd, summary, shown):
    wrapper = failing(tmp_path, f"Error: {summary}")
    assert problems(wrapper) == [f"terraform init: {shown}"]
    assert "s3cret-value" not in "".join(capfd.readouterr())


def test_a_wrapped_summary_is_whole_and_no_later_paragraph_is_shown(tmp_path):
    wrapper = failing(tmp_path, "Error: problems, including\nproblems with the root.\n\n"
                                "  on main.tf.json line 1:\n\ns3cret-value")
    assert problems(wrapper) == ["terraform init: problems, including problems with the root."]


def test_a_quote_that_wraps_is_masked_whole(tmp_path):
    wrapper = failing(tmp_path, 'Error: no "s3cret\nvalue" here')
    assert problems(wrapper) == ['terraform init: no "\u2026" here']


def test_errors_past_the_tenth_are_counted(tmp_path):
    wrapper = failing(tmp_path, *[f"Error: number {n}" for n in range(1, 13)])
    assert problems(wrapper) == [f"terraform init: number {n}" for n in range(1, 11)] + [
        "terraform init: and 2 more errors"]


def test_only_what_terraform_frames_as_an_error_is_shown(tmp_path):
    wrapper = failing(tmp_path, "Warning: s3cret-value", noise="Error: s3cret-value\n")
    assert problems(wrapper) == ["terraform init: failed, and said nothing that can be shown"]


def test_each_error_is_shown_with_its_address_and_no_value(terraform, tmp_path, capfd):
    # The second line of what the command prints reads like an error of Terraform's own.
    command = "printf 'first\\n\\nError: s3cret-value\\n'; exit 1"
    text = root(tmp_path, {"terraform_data": {
        "x": {"for_each": {"a-b": "s3cret-value"}, "input": "${each.value}",
              "provisioner": {"local-exec": {"command": command}}},
        "y": {"provisioner": {"local-exec": {"command": command}}}}})
    plan = terraform.plan(text)
    with pytest.raises(SpecError) as raised:
        terraform.apply(plan)
    assert sorted(raised.value.problems) == [
        'terraform apply: terraform_data.x["a-b"]: local-exec provisioner error',
        "terraform apply: terraform_data.y: local-exec provisioner error"]
    assert "s3cret-value" not in "".join(capfd.readouterr())


def test_a_binary_that_is_not_there_is_a_failure_like_any_other(tmp_path):
    with pytest.raises(SpecError, match="terraform init"):
        Terraform(str(tmp_path / "none"), "aws", {}).plan("{}")


def test_terraform_gets_only_what_it_is_given(tmp_path, monkeypatch):
    seen = tmp_path / "env"
    wrapper = script(tmp_path, f"""
with open({str(seen)!r}, "w") as file:
    json.dump(dict(os.environ), file)
sys.exit(1)
""")
    kept = {"HOME": str(tmp_path), "HTTPS_PROXY": "http://127.0.0.1:1", "no_proxy": "localhost",
            "SSL_CERT_FILE": "/ca.pem", "GIT_SSL_CAINFO": "/ca.pem",
            "TF_PLUGIN_CACHE_DIR": str(tmp_path)}
    for name, value in kept.items():
        monkeypatch.setenv(name, value)
    for name in ("TF_VAR_x", "TF_CLI_ARGS", "TF_CLI_ARGS_plan", "TF_LOG", "TF_DATA_DIR",
                 "AWS_SECRET_ACCESS_KEY", "ARM_CLIENT_SECRET", "GOOGLE_CREDENTIALS",
                 "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "from-the-caller")
    given = {"AWS_ACCESS_KEY_ID": "given", "HOME": "/given"}
    with pytest.raises(SpecError):
        Terraform(wrapper, "aws", given).plan("{}")
    env = json.loads(seen.read_text())
    assert "from-the-caller" not in env.values()
    assert env.items() >= {**kept, **given, "PATH": os.environ["PATH"]}.items()
    # Python adds LC_CTYPE to the stand-in's own environment.
    allowed = {*kept, *given, "PATH", "LC_CTYPE", *tf.INHERITED}
    assert set(env) <= allowed


@pytest.mark.parametrize("cloud, provider", [("aws", "aws"), ("azure", "azurerm"),
                                             ("gcp", "google")])
def test_each_cloud_lock_covers_what_its_catalog_uses(cloud, provider):
    text = files("cloud_factory").joinpath("data", "locks", f"{cloud}.lock.hcl").read_text()
    blocks = dict(re.findall(r'^provider "registry\.terraform\.io/([^"]+)" \{(.*?)^\}', text,
                             re.MULTILINE | re.DOTALL))
    assert set(blocks) == {f"hashicorp/{name}" for name in (provider, "random", "time")}
    for block in blocks.values():
        # One h1 hash for each platform: linux_amd64, and darwin_arm64.
        assert len(re.findall(r'"h1:', block)) == 2


def test_every_command_gets_a_fresh_sign_in(tmp_path):
    """On aws GitHub's token is in a file, and lives for minutes only."""
    token, seen = tmp_path / "token", tmp_path / "seen"
    binary = script(tmp_path, f"""
with open({str(seen)!r}, "a") as log:
    log.write(args[0] + " " + open(os.environ["AWS_WEB_IDENTITY_TOKEN_FILE"]).read() + "\\n")
if args[0] == "plan":
    open("plan.tfplan", "w").close()
if args[0] in ("show", "output"):
    print("{{}}")
""")
    count = iter(range(1, 100))
    env = Environment({"AWS_WEB_IDENTITY_TOKEN_FILE": str(token)},
                      lambda: token.write_text(str(next(count))))
    terraform = Terraform(binary, "aws", env)
    terraform.apply(terraform.plan(root(tmp_path)))
    assert seen.read_text().split("\n")[:-1] == ["init 1", "plan 2", "show 3", "state 4", "apply 5",
                                                 "output 6"]
