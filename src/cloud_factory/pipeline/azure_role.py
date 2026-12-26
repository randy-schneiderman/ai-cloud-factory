"""The check before every apply of an azure boundary: no deploy role outside the state.

The boundary module takes the deploy identity's role away before it lifts the lock on what that
identity must not change. It cannot take away a role it does not know. A run that stopped half way
can leave one, and the next change would then lift the lock with that role on. Azure can take ten
minutes to act on a removed role.

Not proven live: that ten minutes are enough, and what az prints and accepts, which was read from
its source.
"""
import json
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from ..errors import SpecError
from .signin import AZURE_AUDIENCE, Token, write_token

Run = Callable[[list[str]], object]  # a command in, the JSON it prints out

WAIT = 600  # seconds, the boundary module's own wait after it removes the role
TIMEOUT = 300  # seconds for one command

_GUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_SCOPE = f"/subscriptions/{_GUID}"
_ASSIGNMENT = f"(?i:{_SCOPE}/providers/Microsoft\\.Authorization/roleAssignments/{_GUID})"
_JSON = ["--output", "json", "--only-show-errors"]
# The code az gives for a failure. The rest of its text may quote what it was given.
_CODE = re.compile(r"(AADSTS\d+)|\(([A-Za-z]{1,60})\)")


def _login(client, tenant, token_file):
    # az reads a value that starts with @ from that file, so that no process list shows the token.
    return ["az", "login", "--service-principal", "--username", client, "--tenant", tenant,
            "--federated-token", f"@{token_file}", *_JSON]


def _list(subscription, scope):
    return ["az", "role", "assignment", "list", "--subscription", subscription,
            "--scope", scope, *_JSON]


def _delete(subscription, assignment):
    return ["az", "role", "assignment", "delete", "--subscription", subscription,
            "--ids", assignment, *_JSON]


def _token_file(env):
    return Path(env["AZURE_CONFIG_DIR"]) / "github-token"


def _fits(argv, shape):
    return len(argv) == len(shape) and all(map(re.fullmatch, shape, argv))


def az_runner(env: Mapping[str, str]) -> Run:
    """Runs az as whoever is signed in in `env`, which `signed_in` gave. It starts three commands
    only: the sign-in, listing role assignments, and deleting one by its ID."""
    login = _login(_GUID, _GUID, re.escape(str(_token_file(env))))
    delete = _delete(_GUID, _ASSIGNMENT)
    allowed = (login, _list(_GUID, _SCOPE), delete)
    # az needs neither Terraform's variables nor the right to ask GitHub for more tokens. Its
    # usage report runs on after it ends, and would write to a folder that is being removed.
    variables = {name: value for name, value in env.items()
                 if not name.startswith(("ARM_", "ACTIONS_"))}
    variables["AZURE_CORE_COLLECT_TELEMETRY"] = "false"

    def run(argv):
        if not any(_fits(argv, shape) for shape in allowed):
            raise SpecError(["az: refused a command that the pipeline does not use"])
        command = " ".join(argv[:2] if argv[1] == "login" else argv[:4])
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=TIMEOUT, env=variables)
        except subprocess.TimeoutExpired as error:
            raise SpecError([f"{command}: took more than {TIMEOUT} seconds"]) from error
        except OSError as error:
            raise SpecError(["az: is not installed or cannot be run"]) from error
        if done.returncode:
            code = _CODE.search(done.stderr.decode("utf-8", "replace"))
            reason = (code[1] or code[2]) if code else f"exit status {done.returncode}"
            raise SpecError([f"{command}: failed ({reason})"])
        if _fits(argv, delete):
            return None  # it prints nothing
        try:
            return json.loads(done.stdout)
        except (ValueError, RecursionError):
            # Without the cause, which holds what az printed.
            raise SpecError([f"{command}: did not print JSON"]) from None

    return run


def signed_in_az(identity: dict, env: Mapping[str, str], token: Token) -> Run:
    """Sign az in as `identity`, in the folder that `signed_in` made for it, and return its runner.

    az sees only subscriptions that exist at the sign-in, so do this after `account` is applied.
    """
    az, file = az_runner(env), _token_file(env)
    write_token(file, token, AZURE_AUDIENCE)
    try:
        az(_login(identity["deploy_as"], identity["tenant_id"], file))
    finally:
        file.unlink()
    return az


def _leftover(assignment, scope, role, state):
    """Whether `assignment` is the role on the subscription and not in the state. What az did not
    tell clearly stops the run: it may be the role this is about."""
    texts = [assignment.get(name) if isinstance(assignment, dict) else None
             for name in ("id", "scope", "roleDefinitionName")]
    if isinstance(texts[0], str) and texts[0].casefold() in state:
        return False
    if not all(isinstance(text, str) and text for text in texts):
        raise SpecError(["az role assignment list: a role assignment that is not in the state "
                         "lacks its ID, its scope or the name of its role"])
    id_, at, name = texts
    if name != role or at.casefold() != scope.casefold():
        return False
    if not (re.fullmatch(_ASSIGNMENT, id_) and id_.casefold().startswith(f"{scope}/".casefold())):
        raise SpecError([f"az role assignment list: the ID of a {role} assignment is not one of "
                         "this subscription"])
    return True


def clear_leftover_role(boundary_id: str, cloud_id: str, in_state: set[str], az: Run,
                        wait: Callable[[int], None]) -> bool:
    """Delete the boundary's deploy role from its subscription where the state does not have it.

    `in_state` holds the IDs of the role assignments in the boundary root's state. If anything was
    deleted, this waits until Azure acts on it and returns True. It touches no other role.
    """
    scope, role = f"/subscriptions/{cloud_id}", f"factory-deploy-{boundary_id}"
    state = {assignment.casefold() for assignment in in_state}
    # Not `--role`: az fails when the role does not exist yet, as before the first apply.
    found = az(_list(cloud_id, scope))
    if not isinstance(found, list):
        raise SpecError(["az role assignment list: did not print a list"])
    leftover = [assignment["id"] for assignment in found
                if _leftover(assignment, scope, role, state)]
    for assignment in leftover:
        az(_delete(cloud_id, assignment))
    if leftover:
        wait(WAIT)
    return bool(leftover)
