"""What a Terraform plan deletes, and the check of guardrails that only the pipeline enforces.

`plan_doc` is what `terraform show -json` prints for a saved plan. For a guardrail marked
`pipeline` nothing else stands in the way, so whatever this module cannot read or does not know
is refused. No message holds a value from the plan: one may be a secret.
"""
from ..errors import SpecError

_SAFE_ACTIONS = {"no-op", "create", "read", "update"}
# These stand for nothing in a cloud.
_NOTHING_IN_A_CLOUD = ("terraform_data", "time_sleep")
# Parts of a plan that hold work outside `resource_changes`, which nothing here checks.
_UNCHECKED_PARTS = ("deferred_changes", "action_invocations", "deferred_action_invocations")

# Where the plan says which tags a resource ends up with, the provider's default ones included.
# azurerm has no default tags.
_TAG_ATTRIBUTE = {"aws": "tags_all", "azure": "tags", "gcp": "effective_labels"}
# The value of each guardrail that restricts nothing. `allowed_regions` has none.
_RESTRICTS_NOTHING = {"public_ip": "allowed", "public_storage": "allowed",
                      "identity_keys": "allowed", "encryption_at_rest": "optional",
                      "audit_logs": "local", "required_tags": []}


def _is_readable(entry):
    """Whether this entry of `resource_changes` says what it changes and how."""
    if not (isinstance(entry, dict) and isinstance(entry.get("change"), dict)):
        return False
    actions = entry["change"].get("actions")
    return (all(isinstance(entry.get(key), str) and entry[key] for key in ("address", "type"))
            and isinstance(actions, list) and bool(actions)
            and all(isinstance(action, str) for action in actions))


def _plan_problems(plan_doc):
    """Why this is not a whole plan that can be checked."""
    if (not isinstance(plan_doc, dict)
            or str(plan_doc.get("format_version")).partition(".")[0] != "1"):
        return ["plan: is not a plan in a format this factory reads"]
    problems = []
    if plan_doc.get("errored") is not False:
        problems.append("plan: Terraform stopped with an error, so the plan is not whole")
    if plan_doc.get("complete") is not True:
        problems.append("plan: is not complete, so it does not show every change")
    problems += [f"plan: has {part}, which nothing checks" for part in _UNCHECKED_PARTS
                 if plan_doc.get(part)]
    # Terraform leaves the list out when it is empty.
    changes = plan_doc.get("resource_changes", [])
    if not (isinstance(changes, list) and all(map(_is_readable, changes))):
        problems.append("plan: has a change that cannot be read")
    return problems


def removals(plan_doc: dict) -> list[dict]:
    """What the plan deletes, replaces or forgets: `address` and `actions`, sorted.

    An action this module does not know counts as a removal. One address can be listed twice:
    Terraform also deletes old copies that a failed apply left behind. Raises SpecError if the
    plan is not whole, since its list could be too short.
    """
    problems = _plan_problems(plan_doc)
    if problems:
        raise SpecError(problems)
    found = [{"address": entry["address"], "actions": list(entry["change"]["actions"])}
             for entry in plan_doc.get("resource_changes", [])
             if entry["type"] not in _NOTHING_IN_A_CLOUD
             and not _SAFE_ACTIONS.issuperset(entry["change"]["actions"])]
    return sorted(found, key=lambda entry: (entry["address"], entry["actions"]))


def _only_looks(entry):
    """A data source is read, never made."""
    return (entry.get("mode") == "data"
            and entry["change"]["actions"] in (["read"], ["no-op"]))


def _tag_problem(entry, attribute, required):
    """What is wrong with the tags of a resource that is made or changed, or None."""
    change = entry["change"]
    if change["actions"] in (["delete"], ["forget"]):
        return None
    # An import that changes nothing else still brings the resource in.
    if change["actions"] == ["no-op"] and not change.get("importing"):
        return None
    after, unknown = change["after"], change["after_unknown"]
    # A resource without tag support has the attribute in neither. One without tags has null.
    if attribute not in after and attribute not in unknown:
        return None
    tags, late = after.get(attribute), unknown.get(attribute)
    tags = tags if isinstance(tags, dict) else {}
    unknown_names = [name for name in required
                     if late is True or isinstance(late, dict) and late.get(name)]
    if unknown_names:
        verb = "tag {} is" if len(unknown_names) == 1 else "tags {} are"
        return (f"the required {verb.format(', '.join(unknown_names))} known only after the "
                "apply, so nothing can check it; give it a value that the plan knows")
    missing = [name for name in required
               if not (isinstance(tags.get(name), str) and tags[name].strip())]
    if missing:
        verb = "tag {} is" if len(missing) == 1 else "tags {} are"
        return f"the required {verb.format(', '.join(missing))} missing or empty"
    return None


def _public_storage_problem(type_, values, unknown):
    """What lets anyone read this azure storage without signing in, or None."""
    if type_ == "azurerm_storage_account_static_website":
        return "makes a static website, which anyone can read"
    if type_ == "azurerm_storage_account":
        if values.get("static_website") or unknown.get("static_website"):
            return "has a static website, which anyone can read"
        # Unknown and null fail too: only a plain no is one.
        if values.get("allow_nested_items_to_be_public") is not False:
            return "allow_nested_items_to_be_public is not false in the plan"
    if (type_ == "azurerm_storage_container"
            and values.get("container_access_type") != "private"):
        return "container_access_type is not private in the plan"
    return None


def _storage_problem(entry):
    """What is public in the resource after the apply, or None. One that stays as it is counts
    too: the exception that once allowed it may have ended."""
    change = entry["change"]
    actions, problem = change["actions"], None
    if actions not in (["delete"], ["forget"]):
        problem = _public_storage_problem(entry["type"], change["after"], change["after_unknown"])
    if problem is None and "forget" in actions:
        # What Terraform forgets stays in the cloud as it was.
        before = change.get("before")
        problem = _public_storage_problem(entry["type"],
                                          before if isinstance(before, dict) else {}, {})
    return problem


def _says_what_it_becomes(change):
    return (change["actions"] in (["delete"], ["forget"])
            or isinstance(change.get("after"), dict)
            and isinstance(change.get("after_unknown"), dict))


def guardrail_problems(cloud: str, guardrails: dict, plan_doc: dict) -> list[str]:
    """Every way the plan breaks a guardrail that only the pipeline enforces.

    `guardrails` is the published handoff's: `{name: {value, enforced_by}}`. A plan that is not
    whole is always refused.
    """
    problems = _plan_problems(plan_doc)
    if problems:
        return problems
    checks = []
    for name, guardrail in guardrails.items():
        value = guardrail["value"]
        if guardrail["enforced_by"] == "cloud" or (
                name in _RESTRICTS_NOTHING and value == _RESTRICTS_NOTHING[name]):
            continue
        if name == "required_tags" and cloud in _TAG_ATTRIBUTE:
            checks.append(lambda entry, required=value:
                          _tag_problem(entry, _TAG_ATTRIBUTE[cloud], required))
        elif name == "public_storage" and cloud == "azure":
            checks.append(_storage_problem)
        else:
            problems.append(f"guardrails.{name}: the cloud does not enforce its value here, and "
                            "nothing checks this guardrail; ask the platform team")
    if not checks:
        return problems
    for entry in plan_doc.get("resource_changes", []):
        if _only_looks(entry):
            continue
        if not _says_what_it_becomes(entry["change"]):
            problems.append(f"{entry['address']}: the plan does not say what it becomes")
            continue
        found = [check(entry) for check in checks]
        problems += [f"{entry['address']}: {problem}" for problem in found if problem]
    return problems
