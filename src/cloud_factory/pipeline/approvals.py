"""The second approval: without it, a plan that deletes or replaces something is not applied.

An entry of `<cloud>/approvals.yaml` names the state a plan was made from and everything the plan
removes. An apply raises the state's serial, even one that fails after its first change, so an
entry works once.
"""
from ..documents import flow_yaml, parse_yaml
from ..schemas import validate
from .plancheck import removals
from .terraform import Plan


def _sorted(removed):
    return sorted(removed, key=lambda removal: (removal["address"], removal["actions"]))


def _approves(approved, wanted):
    # Python takes True for 1 and 14.0 for 14.
    return (type(approved["serial"]) is int
            and {**approved, "removals": _sorted(approved["removals"])} == wanted)


def needs_approval(root: str, plan: Plan, approvals: dict | None) -> dict | None:
    """None when the plan may be applied, or else the entry that would approve it.

    `root` is `foundation`, `<boundary ID>/account` or `<boundary ID>/boundary`. `approvals` is
    the checked content of approvals.yaml, or None without one. Raises SpecError if the plan is
    not whole. A plan from an empty state (lineage "") cannot be approved: `approval_file`
    refuses its entry.
    """
    removed = removals(plan.doc)
    if not removed:
        return None
    wanted = {"root": root, "lineage": plan.lineage, "serial": plan.serial,
              "removals": _sorted(removed)}
    # Every empty state looks the same, so an entry for one would work again and again.
    if plan.lineage and approvals is not None and any(
            _approves(approved, wanted) for approved in approvals["approve"]):
        return None
    return wanted


def approval_file(entries: list[dict]) -> str:
    """The text of an approvals.yaml with these entries, one removal to a line.

    Raises SpecError for an entry that the file may not hold.
    """
    lines = ["schema: approvals/v1", "approve:"]
    for entry in sorted(entries, key=lambda entry: (entry["root"], entry["lineage"],
                                                    entry["serial"])):
        fields = [flow_yaml({name: entry[name]})[1:-1] for name in ("root", "lineage", "serial")]
        lines += [f"  - {fields[0]}", *(f"    {field}" for field in fields[1:]), "    removals:"]
        for removal in _sorted(entry["removals"]):
            text = flow_yaml({"address": removal["address"], "actions": removal["actions"]})
            lines.append(f"      - {{ {text[1:-1]} }}")
    text = "\n".join(lines) + "\n"
    # Once merged, a file that does not fit would stop every run that reads it.
    validate(parse_yaml(text), "approvals")
    return text
