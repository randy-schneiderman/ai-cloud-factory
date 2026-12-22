"""Check an app spec: the gate that keeps a team within what the platform team approved.

The app spec and the team's handoff file are the team's own input. The published handoff, the
company spec and the approved items come from the company, and every decision is taken from those.
"""
import copy
import re
from dataclasses import dataclass
from datetime import date

from .catalog import CatalogItem
from .company import guardrails_for
from .errors import SpecError
from .handoff import is_offered, permissions_for
from .schemas import ITEM_NAME, validate, value_problems

# The word in an app spec that names an item, which is also that item's tier.
_TIER_WORDS = ("blueprint", "solution")
_NAME = re.compile(r"[a-z][a-z0-9_]*")
# `<use name>.<output>`. Looser than _NAME, so that a misspelled name is reported as one.
_REFERENCE = re.compile(r"[^.\s]+\.[^.\s]+")


@dataclass(frozen=True)
class Use:
    """One checked entry of an app spec, ready to render.

    `settings` has the item's locked values applied. `wired` names the settings that take
    another use's output; each keeps its `{"from": "<use name>.<output>"}` value. Any setting
    not in `wired` is an ordinary value, even if it looks the same.

    A wired value is only known once the app is deployed, so nothing here checks it against the
    setting's schema. The item's module must enforce the rules about that value itself.
    """
    name: str
    item: CatalogItem
    settings: dict
    wired: frozenset[str] = frozenset()


@dataclass
class _Entry:
    """One entry of the app spec while it is being checked."""
    path: str
    name: str | None = None
    word: str | None = None  # "blueprint" or "solution"
    item: CatalogItem | None = None  # None unless the item may be used
    settings: dict | None = None
    wires: dict | None = None  # setting name -> (use name, output)


def _schema_problems(doc, kind):
    try:
        validate(doc, kind)
    except SpecError as error:
        return error.problems
    return []


def _handoff_problems(team, published):
    """The team's copy must say what the factory published."""
    problems = [f"handoff: {problem}" for problem in _schema_problems(team, "handoff")]
    if not isinstance(team, dict):
        return problems
    changed = [key for key in dict.fromkeys([*published, *team])
               if key not in team or key not in published or team[key] != published[key]]
    if changed:
        problems.append(f"handoff: differs from the published copy in {', '.join(changed)}; "
                        "use the file the factory published, without changes")
    return problems


def _outdated_problems(published, company, today):
    """The published handoff must say what the company spec gives the boundary on `today`."""
    boundary_id = published["boundary"]["id"]
    guardrails = guardrails_for(company, boundary_id, today)
    # The handoff names the boundary's owner in its tags.
    permissions = permissions_for(company, boundary_id, published["tags"].get("owner"))
    changed = [f"guardrails.{name}" for name, value in guardrails.items()
               if published["guardrails"][name]["value"] != value]
    changed += [f"permissions.{name}" for name, value in permissions.items()
                if published["permissions"][name] != value]
    if not changed:
        return []
    return [f"handoff: the published handoff is out of date for {', '.join(changed)}, which the "
            "company spec now sets otherwise; the platform team must publish it again; "
            f"{_ask(published['platform_team'])}"]


def _name_of(given, item):
    """The given name, or the item's name with hyphens as underscores."""
    if given is not None:
        return given if isinstance(given, str) and given else None
    if isinstance(item, str) and ITEM_NAME.fullmatch(item):
        return item.partition("/")[2].replace("-", "_")
    return None


def _ask(platform_team):
    work = platform_team["work_items"]
    return (f"ask the platform team at {platform_team['discuss']}, or raise a work item "
            f"({work['system']} project {work['project']}, template {work['template']})")


def _approved_item(where, name, published, approved):
    """The item if both the published handoff and the company approve it, and why not if not."""
    offered = {entry["item"]: entry for entry in published["catalog"]}
    ask = _ask(published["platform_team"])
    entry, item = offered.get(name), approved.get(name)
    if entry is None and not (item and is_offered(item, published["boundary"]["cloud"])):
        return None, [f"{where}: {name} is not an approved item for this boundary; {ask}"]
    if not (entry and item) or (item.version, item.locked) != (entry["version"], entry["locked"]):
        return None, [f"{where}: the published handoff is out of date for {name}; "
                      f"the factory has to publish it again; {ask}"]
    problems = []
    if entry["needs_network"] and published["network"] is None:
        problems.append(f"{where}: {name} needs a network and this boundary has none; {ask}")
    return item, problems


def _read_entry(index, raw, published, approved):
    """One entry's name and item. Its settings are checked once every name is known."""
    entry = _Entry(path=f"use[{index}]")
    if not isinstance(raw, dict):
        return entry, []
    words = [word for word in _TIER_WORDS if word in raw]
    name = raw[words[0]] if len(words) == 1 else None
    entry.name = _name_of(raw.get("name"), name)
    problems = []
    if "name" in raw and entry.name and not _NAME.fullmatch(entry.name):
        problems.append(f"{entry.path}.name: must start with a lower-case letter and use only "
                        "lower-case letters, digits and underscores")
    settings = raw.get("settings")
    entry.settings = settings if isinstance(settings, dict) else {}
    if not (isinstance(name, str) and ITEM_NAME.fullmatch(name)):
        return entry, problems  # the schema has already said what is wrong
    entry.word = words[0]
    where = f"{entry.path}.{entry.word}"
    entry.item, found = _approved_item(where, name, published, approved)
    if entry.item and entry.item.tier != entry.word:
        found.append(f"{where}: {name} is a {entry.item.tier}, not a {entry.word}; "
                     f"write `{entry.item.tier}: {name}`")
    return entry, problems + found


def _name_problems(entries):
    """No two entries may have the same name. Returns the problems and the entry of each name."""
    named, problems = {}, []
    for entry in entries:
        if entry.name is None:
            continue
        if entry.name in named:
            problems.append(f"{entry.path}.name: the name {entry.name} is already used by "
                            f"{named[entry.name].path}; give each entry its own name")
        else:
            named[entry.name] = entry
    return problems, named


def _reference(value):
    """(use name, output) if the value is wiring, else None."""
    if (isinstance(value, dict) and list(value) == ["from"] and isinstance(value["from"], str)
            and _REFERENCE.fullmatch(value["from"])):
        return tuple(value["from"].split("."))
    return None


def _setting_problems(entry, named, may_combine, ask):
    """Check one entry's settings, and record which of them are wiring."""
    if entry.item is None:
        return []
    entry.wires, plain, problems = {}, {}, []
    declared = entry.item.settings.get("properties", {})
    for name, value in entry.settings.items():
        where = f"{entry.path}.settings.{name}"
        if name in entry.item.locked:
            problems.append(f"{where}: is locked by the platform team; remove it")
            continue
        reference = _reference(value)
        if reference is None:
            plain[name] = value
            continue
        entry.wires[name] = reference
        if not may_combine:
            problems.append(f"{where}: only trusted developers may combine items by wiring one "
                            f"item's output into another; {ask}")
        if name not in declared:
            problems.append(f"{where}: is not a known setting; check the spelling or remove it")
        other, output = reference
        if other not in named:
            problems.append(f"{where}: no use is named {other}")
        elif named[other].item and output not in named[other].item.outputs:
            outputs = ", ".join(named[other].item.outputs) or "none"
            problems.append(f"{where}: {other} has no output {output}; its outputs: {outputs}")
    plain.update(entry.item.locked)
    entry.settings = copy.deepcopy(plain)
    # A wired setting gets its value when the app is deployed, so it is not missing. The catalog
    # allows `required` only at the top level of settings, so this is the only place to look.
    required = [name for name in entry.item.settings.get("required", [])
                if name not in entry.wires]
    schema = {**entry.item.settings, "required": required}
    return problems + value_problems(plain, schema, [entry.path, "settings"])


def _combining_problems(entries, may_combine, ask):
    """Without trust, an app may hold any number of blueprints but only one solution."""
    if may_combine:
        return []
    solutions = [entry for entry in entries if entry.item and entry.item.tier == "solution"]
    return [f"{entry.path}.{entry.word}: only trusted developers may combine solutions, and "
            f"{solutions[0].path} is already one; use a blueprint or {ask}"
            for entry in solutions[1:]]


def _circle_problems(named):
    """No use may wait, directly or through others, for its own output."""
    waits_for = {name: dict.fromkeys(other for other, _ in (entry.wires or {}).values()
                                     if other in named)
                 for name, entry in named.items()}
    problems, done = [], set()
    # Followed with a list of its own, because a long chain would overflow Python's stack.
    for start in waits_for:
        if start in done:
            continue
        trail = {start: iter(waits_for[start])}  # the uses being followed, in order
        while trail:
            name = next(reversed(trail))
            other = next(trail[name], None)
            if other is None:
                del trail[name]
                done.add(name)
            elif other in trail:
                path = list(trail)
                circle = [*path[path.index(other):], other]
                problems.append(f"use: the wiring goes in a circle: {' -> '.join(circle)}")
            elif other not in done:
                trail[other] = iter(waits_for[other])
    return problems


def check_app(app: dict, team_handoff: dict, published_handoff: dict,
              approved: dict[str, CatalogItem], company: dict, today: date) -> list[Use]:
    """The uses of an app spec, in its order, or SpecError listing every problem.

    `app` and `team_handoff` come from the team. `published_handoff` is the factory's own copy
    of the handoff, `company` the effective settings and `approved` the company's approved items.
    A published handoff that no longer says what `company` gives on `today` is refused.
    """
    problems = _schema_problems(app, "app")
    handoff_problems = (_handoff_problems(team_handoff, published_handoff)
                        + _outdated_problems(published_handoff, company, today))
    if handoff_problems or not isinstance(app, dict):
        # Everything below depends on the handoff and on there being an app to read.
        raise SpecError(problems + handoff_problems)

    may_combine = published_handoff["permissions"]["may_combine_solutions"]
    ask = _ask(published_handoff["platform_team"])
    raw_entries = app["use"] if isinstance(app.get("use"), list) else []
    entries = []
    for index, raw in enumerate(raw_entries):
        entry, found = _read_entry(index, raw, published_handoff, approved)
        entries.append(entry)
        problems += found
    found, named = _name_problems(entries)
    problems += found
    for entry in entries:
        problems += _setting_problems(entry, named, may_combine, ask)
    problems += _combining_problems(entries, may_combine, ask)
    problems += _circle_problems(named)
    if problems:
        raise SpecError(problems)
    return [Use(entry.name, entry.item,
                {**entry.settings,
                 **{name: {"from": ".".join(ref)} for name, ref in entry.wires.items()}},
                frozenset(entry.wires))
            for entry in entries]
