"""The leftover role check, with a made-up az. No test calls Azure."""
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from cloud_factory.errors import SpecError
from cloud_factory.pipeline.azure_role import az_runner, clear_leftover_role, signed_in_az

ID = "00000000-0000-0000-0000-00000000000{}"
CLIENT, TENANT, SUBSCRIPTION, OTHER = (ID.format(n) for n in (1, 2, 3, 4))
SCOPE = f"/subscriptions/{SUBSCRIPTION}"
ROLE = "factory-deploy-orders-dev"
IDENTITY = {"cloud": "azure", "auth": "oidc", "deploy_as": CLIENT, "tenant_id": TENANT,
            "subscription_id": SUBSCRIPTION}
LIST = ["az", "role", "assignment", "list", "--subscription", SUBSCRIPTION, "--scope", SCOPE,
        "--output", "json", "--only-show-errors"]


def assignment_id(number, scope=SCOPE):
    return f"{scope}/providers/Microsoft.Authorization/roleAssignments/{ID.format(number)}"


def assignment(number, role=ROLE, scope=SCOPE):
    return {"id": assignment_id(number, scope), "roleDefinitionName": role, "scope": scope}


def delete(number):
    return ["az", "role", "assignment", "delete", "--subscription", SUBSCRIPTION, "--ids",
            assignment_id(number), "--output", "json", "--only-show-errors"]


class Azure:
    """Lists `found` and records, in order, what was run and how long was waited."""

    def __init__(self, found, fails_on=None):
        self.found, self.fails_on, self.did = found, fails_on, []

    def az(self, argv):
        self.did.append(argv)
        if self.fails_on in argv:
            raise SpecError([f"az role assignment {self.fails_on}: failed"])
        return self.found if "list" in argv else None

    def wait(self, seconds):
        self.did.append(seconds)

    def clear(self, in_state=()):
        return clear_leftover_role("orders-dev", SUBSCRIPTION, set(in_state), self.az, self.wait)


def test_a_leftover_role_is_deleted_and_waited_for():
    azure = Azure([assignment(5)])
    assert azure.clear() is True
    assert azure.did == [LIST, delete(5), 600]


def test_every_leftover_is_deleted_before_one_wait():
    azure = Azure([assignment(5), assignment(6)])
    assert azure.clear(in_state={assignment_id(7)}) is True
    assert azure.did == [LIST, delete(5), delete(6), 600]


def test_a_role_in_the_state_stays():
    azure = Azure([assignment(5)])
    assert azure.clear(in_state={assignment_id(5)}) is False
    assert azure.did == [LIST]


def test_ids_compare_without_regard_to_case():
    listed = {**assignment(5), "id": assignment_id(5).replace("roleAssignments", "RoleAssignments")}
    azure = Azure([listed])
    assert azure.clear(in_state={assignment_id(5).upper()}) is False
    assert azure.did == [LIST]


def test_a_scope_in_other_letters_is_still_the_subscription():
    azure = Azure([{**assignment(5), "scope": SCOPE.replace("subscriptions", "Subscriptions")}])
    assert azure.clear() is True


def test_other_roles_stay():
    azure = Azure([assignment(5, "Owner"), assignment(6, "factory-deploy-orders-dev2"),
                   assignment(7, "factory-deploy-orders"), assignment(8, "Reader")])
    assert azure.clear() is False
    assert azure.did == [LIST]


def test_the_role_at_another_scope_stays():
    # az leaves these out; a version that shows them must not make the job delete them.
    azure = Azure([assignment(5, scope=f"{SCOPE}/resourceGroups/app"),
                   assignment(6, scope=f"/subscriptions/{OTHER}")])
    assert azure.clear() is False
    assert azure.did == [LIST]


def test_an_empty_subscription_needs_nothing():
    azure = Azure([])
    assert azure.clear() is False
    assert azure.did == [LIST]


def test_nothing_is_deleted_when_az_fails():
    azure = Azure([assignment(5)], fails_on="list")
    with pytest.raises(SpecError):
        azure.clear()
    assert azure.did == [LIST]


def test_a_failed_delete_stops_without_the_wait():
    azure = Azure([assignment(5), assignment(6)], fails_on="delete")
    with pytest.raises(SpecError):
        azure.clear()
    assert azure.did == [LIST, delete(5)]


@pytest.mark.parametrize("found", [
    None, {}, "text", ["text"], [{"id": assignment_id(5)}],
    [{**assignment(5), "id": None}], [{**assignment(5), "scope": None}],
    # A role whose name az could not look up may be the one this is about.
    [assignment(6), {**assignment(5), "roleDefinitionName": None}],
    [assignment(6), {**assignment(5), "roleDefinitionName": ""}],
    # An ID that is not one of this subscription.
    [assignment(6), {**assignment(5), "id": assignment_id(5, f"/subscriptions/{OTHER}")}],
    [assignment(6), {**assignment(5), "id": assignment_id(5) + "/x"}],
])
def test_a_list_that_cannot_be_trusted_deletes_nothing(found):
    azure = Azure(found)
    with pytest.raises(SpecError):
        azure.clear()
    assert azure.did == [LIST]


def test_a_role_in_the_state_needs_no_name():
    azure = Azure([{**assignment(5), "roleDefinitionName": None}])
    assert azure.clear(in_state={assignment_id(5)}) is False


# The runner

@pytest.fixture
def env(tmp_path):
    """What signed_in yields on azure, with a folder for a made-up az on PATH."""
    config, programs = tmp_path / "config", tmp_path / "bin"
    config.mkdir()
    programs.mkdir()
    return {"PATH": str(programs), "AZURE_CONFIG_DIR": str(config), "ARM_CLIENT_ID": CLIENT,
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "s3cret-request-token"}


def fake_az(env, body):
    script = Path(env["PATH"]) / "az"
    script.write_text(f"#!{sys.executable}\nimport json, os, sys\n{body}\n", encoding="utf-8")
    script.chmod(0o755)


# Writes down what it was given, and the token file as it was at that moment.
RECORD = """
given = sys.argv[sys.argv.index("--federated-token") + 1]
seen = {"argv": sys.argv[1:], "env": dict(os.environ), "token": open(given[1:]).read(),
        "mode": os.stat(given[1:]).st_mode}
json.dump(seen, open(os.path.join(os.path.dirname(__file__), "seen"), "w"))
print("[]")
"""


def test_az_signs_in_with_a_token_that_only_a_private_file_holds(env):
    fake_az(env, RECORD)
    audiences = []

    def token(audience):
        audiences.append(audience)
        return "s3cret-token"
    signed_in_az(IDENTITY, env, token)
    seen = json.loads((Path(env["PATH"]) / "seen").read_text())
    file = Path(env["AZURE_CONFIG_DIR"]) / "github-token"
    assert audiences == ["api://AzureADTokenExchange"]
    assert seen["argv"] == ["login", "--service-principal", "--username", CLIENT, "--tenant",
                            TENANT, "--federated-token", f"@{file}", "--output", "json",
                            "--only-show-errors"]
    assert seen["token"] == "s3cret-token"
    assert stat.S_IMODE(seen["mode"]) == 0o600
    assert not file.exists()
    assert seen["env"]["AZURE_CONFIG_DIR"] == env["AZURE_CONFIG_DIR"]
    # A process that az leaves behind would write to the folder while it is removed.
    assert seen["env"]["AZURE_CORE_COLLECT_TELEMETRY"] == "false"
    assert not any(name.startswith(("ARM_", "ACTIONS_")) for name in seen["env"])


def test_the_runner_that_signed_in_lists_and_deletes(env):
    fake_az(env, f"""
if sys.argv[1] == "login": print("[]")
elif sys.argv[3] == "list": print({json.dumps([assignment(5)])!r})
""")
    az, waited = signed_in_az(IDENTITY, env, lambda audience: "token"), []
    assert clear_leftover_role("orders-dev", SUBSCRIPTION, set(), az, waited.append) is True
    assert waited == [600]


def test_a_failed_sign_in_prints_no_token_and_leaves_none(env, capfd):
    fake_az(env, RECORD + 'sys.exit("ERROR: AADSTS700213: no match for " + seen["token"])')
    with pytest.raises(SpecError) as raised:
        signed_in_az(IDENTITY, env, lambda audience: "s3cret-token")
    assert raised.value.problems == ["az login: failed (AADSTS700213)"]
    assert "s3cret" not in "".join(capfd.readouterr())
    assert not (Path(env["AZURE_CONFIG_DIR"]) / "github-token").exists()


@pytest.mark.parametrize("stderr, reason", [
    ("ERROR: (AuthorizationFailed) The client 's3cret' may not", "AuthorizationFailed"),
    ("ERROR: something with s3cret in it", "exit status 1")])
def test_a_failure_gives_the_code_and_not_the_text(env, stderr, reason):
    fake_az(env, f"sys.exit({stderr!r})")
    with pytest.raises(SpecError) as raised:
        az_runner(env)(LIST)
    assert raised.value.problems == [f"az role assignment list: failed ({reason})"]


@pytest.mark.parametrize("body, problem", [
    ("print('s3cret')", "az role assignment list: did not print JSON"),
    ("", "az role assignment list: did not print JSON"),
    (None, "az: is not installed or cannot be run")])
def test_an_az_that_does_not_answer_is_a_problem(env, body, problem):
    if body is not None:
        fake_az(env, body)
    with pytest.raises(SpecError) as raised:
        az_runner(env)(LIST)
    assert raised.value.problems == [problem]
    # A JSON error keeps the whole text it could not read.
    assert not isinstance(raised.value.__cause__, ValueError)
    assert raised.value.__suppress_context__


def test_an_az_that_hangs_is_a_problem(env, monkeypatch):
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(SpecError, match="az role assignment list: took more than"):
        az_runner(env)(LIST)


def login(username=CLIENT, token=None):
    return ["az", "login", "--service-principal", "--username", username, "--tenant", TENANT,
            "--federated-token", token, "--output", "json", "--only-show-errors"]


@pytest.mark.parametrize("argv", [
    [], ["az"], ["az", "account", "show"], ["az", "group", "delete", "--name", "x"],
    ["other", *LIST[1:]], ["/tmp/az", *LIST[1:]],
    [*LIST, "--all"], LIST[:-1], [*LIST, "--debug"],
    ["az", "role", "assignment", "create", *LIST[4:]],
    ["az", "role", "definition", "list", *LIST[4:]],
    # Not by its ID, or more than one.
    ["az", "role", "assignment", "delete", "--subscription", SUBSCRIPTION, "--scope", SCOPE,
     "--output", "json", "--only-show-errors"],
    [*delete(5)[:7], SCOPE, *delete(5)[8:]],
    [*delete(5)[:8], assignment_id(6), *delete(5)[8:]],
    [*delete(5)[:7], assignment_id(5) + "\n", *delete(5)[8:]],
    [*delete(5)[:7], "@/etc/passwd", *delete(5)[8:]],
    # A token on the command line, or another file.
    login(token="s3cret-token"), login(token="@/etc/passwd"),
    login(username="@/etc/passwd", token="@{file}"),
])
def test_the_runner_refuses_every_other_command(env, argv, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a process was started")
    monkeypatch.setattr(subprocess, "run", refuse)
    file = Path(env["AZURE_CONFIG_DIR"]) / "github-token"
    with pytest.raises(SpecError) as raised:
        az_runner(env)([word.replace("{file}", str(file)) for word in argv])
    assert raised.value.problems == ["az: refused a command that the pipeline does not use"]


@pytest.mark.parametrize("field", ("deploy_as", "tenant_id"))
def test_an_identity_that_is_no_id_never_reaches_az(env, field):
    fake_az(env, RECORD)
    with pytest.raises(SpecError):
        signed_in_az({**IDENTITY, field: "--debug"}, env, lambda audience: "s3cret-token")
    assert not (Path(env["PATH"]) / "seen").exists()
    assert not (Path(env["AZURE_CONFIG_DIR"]) / "github-token").exists()
