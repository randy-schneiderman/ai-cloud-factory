"""Plans as Markdown, for the people who read a run or a pull request. Addresses and actions only,
never a value."""
from .github import as_code
from .plancheck import removals

_MOST = 200  # lines of one root


def removal_lines(removed: list[dict], most: int = _MOST) -> list[str]:
    lines = [f"- {as_code(entry['address'])}: {as_code(', '.join(entry['actions']))}"
             for entry in removed[:most]]
    if len(removed) > most:
        lines.append(f"- and {len(removed) - most} more")
    return lines


def plan_lines(root: str, plan_doc: dict) -> list[str]:
    """How much the plan makes, changes and removes, and each removal. Raises SpecError if the plan
    is not whole."""
    removed = removals(plan_doc)
    actions = [entry["change"]["actions"] for entry in plan_doc.get("resource_changes", [])]
    lines = [f"### {as_code(root)}", "",
             f"{actions.count(['create'])} to make, {actions.count(['update'])} to change, "
             f"{len(removed)} to delete, replace or forget"]
    return lines + (["", *removal_lines(removed)] if removed else [])
