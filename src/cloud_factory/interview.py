"""Turn interview answers into a company's own spec, and describe a spec for its reviewers."""
import copy
import re

from . import __version__
from .company import combine, effective_company, load_defaults
from .errors import SpecError
from .render import state_problems
from .schemas import CLOUDS

_ABSENT = object()


def _get(node, path):
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return _ABSENT
        node = node[key]
    return node


def _put(node, keys, value):
    for key in keys[:-1]:
        if not isinstance(node.get(key), dict):
            node[key] = {}
        node = node[key]
    node[keys[-1]] = value


def _remove(node, keys):
    """Remove one setting, and every map that this leaves empty."""
    key, rest = keys[0], keys[1:]
    if not isinstance(node, dict) or key not in node:
        return
    if rest:
        _remove(node[key], rest)
        if node[key] != {}:
            return
    del node[key]


def _difference(answer, default):
    """What a company has to write down for `answer`, or _ABSENT if that is nothing."""
    if isinstance(answer, dict) and isinstance(default, dict):
        # Entries of a map are combined with the default ones, so those need no repeating.
        changed = {key: value for key, value in answer.items()
                   if default.get(key, _ABSENT) != value}
        return changed or _ABSENT
    return _ABSENT if answer == default else answer


def _apply(existing, given, defaults):
    """The existing spec with the `given` (question, answer) pairs applied to it.

    A null answer removes the setting.
    """
    spec = copy.deepcopy(existing)
    for question, answer in given:
        keys = question["writes"].split(".")
        value = (_ABSENT if answer is None
                 else _difference(answer, _get(defaults, question["writes"])))
        if value is _ABSENT:
            _remove(spec, keys)
        else:
            _put(spec, keys, copy.deepcopy(value))
    return spec


def _cloud_of(spec):
    cloud = spec.get("cloud")
    return cloud if cloud in CLOUDS else None


def _defaults_for(spec):
    cloud = _cloud_of(spec)
    return load_defaults(cloud) if cloud else {}


def _spec_problems(spec):
    """Everything wrong with a company spec."""
    try:
        effective_company(spec)
        problems = []
    except SpecError as error:
        problems = error.problems
    # Not required by the schema, but no root can be rendered without it. A state that is
    # missing or badly written has already been reported.
    state = spec.get("factory_state")
    if _cloud_of(spec) and isinstance(state, dict):
        reported = {problem.split(": ", 1)[0] for problem in problems}
        problems += [problem
                     for problem in state_problems(spec["cloud"], state, "factory_state")
                     if problem.split(": ", 1)[0] not in reported]
    return problems


def _unmet(question, spec):
    """The `only_if` of a question that does not hold for `spec`, or None.

    With no valid cloud there are no defaults and nothing to say about the cloud, so a
    condition on it is left alone.
    """
    condition = question.get("only_if", {})
    if "cloud" in condition and _cloud_of(spec) is None:
        return None
    effective = combine(_defaults_for(spec), spec)
    if all(_get(effective, path) == value for path, value in condition.items()):
        return None
    return condition


def _drop_inapplicable(questions, spec):
    """Remove settings whose question no longer applies. One removal can stop another
    setting from applying, so go on until nothing changes."""
    changed = True
    while changed:
        changed = False
        for question in questions:
            if _get(spec, question["writes"]) is not _ABSENT and _unmet(question, spec):
                _remove(spec, question["writes"].split("."))
                changed = True


def company_from_answers(questions: list[dict], answers: dict,
                         existing: dict | None = None) -> dict:
    """The company spec that `answers` give, holding only what differs from the defaults.

    `answers` maps question IDs to values; null removes the setting. With `existing`, answered
    settings replace what is there and the rest stays, apart from settings that no longer apply.
    The cloud of an existing spec cannot change. Neither argument is changed. Raises SpecError
    with every problem.
    """
    existing = existing or {}
    ids = {question["id"] for question in questions}
    problems = [f"{name}: is not a question; check the spelling"
                for name in answers if name not in ids]
    given = [(question, answers[question["id"]])
             for question in questions if question["id"] in answers]

    cloud = _cloud_of(existing)
    if cloud and any(question["writes"] == "cloud" and answer != cloud
                     for question, answer in given):
        # Everything else would be judged against the wrong cloud, so stop here.
        raise SpecError(problems + [
            f"cloud: this spec is for {cloud} and its cloud cannot change, because existing "
            "boundaries depend on it; start a new company spec for the other cloud"])

    start = {"schema": "company/v1", "factory_version": __version__, **existing}
    # `only_if` looks at the spec being built, so build it once with every answer.
    draft = _apply(start, given, {})
    applicable = []
    for question, answer in given:
        # A null answer writes nothing, so it is welcome where the question does not apply.
        condition = None if answer is None else _unmet(question, draft)
        if condition:
            needs = " and ".join(f"{path} is {value}" for path, value in condition.items())
            problems.append(f"{question['id']}: does not apply here, only when {needs}; "
                            "remove the answer")
        else:
            applicable.append((question, answer))

    spec = _apply(start, applicable, _defaults_for(draft))
    _drop_inapplicable(questions, spec)
    problems += _spec_problems(spec)
    if problems:
        raise SpecError(problems)
    return spec


# ---- the summary reviewers approve from ----

def _code(value):
    """Text from a spec as one inline code span, which Markdown does not read into."""
    if value == "":
        return "empty"
    text = "".join(char if char.isprintable() else repr(char)[1:-1] for char in str(value))
    fence = "`"
    while fence in re.findall("`+", text):
        fence += "`"
    # Renderers drop one space at each end, which keeps a backtick apart from the fence.
    pad = " " if text[0] in "` " or text[-1] in "` " else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _value(value):
    if isinstance(value, bool):
        return _code("true" if value else "false")
    if isinstance(value, list):
        return ", ".join(_value(entry) for entry in value) if value else "an empty list"
    if isinstance(value, dict):
        return ", ".join(f"{_code(key)}: {_value(child)}"
                         for key, child in value.items()) if value else "nothing"
    return _code(value)


def _setting_lines(path, value, default):
    suffix = "" if default is _ABSENT else f" (default: {_value(default)})"
    if isinstance(value, list) and any(isinstance(entry, dict) for entry in value):
        # One line each, so that no two entries can be read as one.
        return ([f"- {_code(path)}{suffix}:"]
                + [f"  - {_value(entry)}" for entry in value])
    return [f"- {_code(path)}: {_value(value)}{suffix}"]


def _walk(spec, defaults, path=""):
    """(path, value, default) of every setting that the spec gives its own value."""
    for key, value in spec.items():
        where = f"{path}.{key}" if path else key
        default = defaults.get(key, _ABSENT)
        if isinstance(value, dict) and (value or isinstance(default, dict)):
            # An empty map adds nothing to a default one.
            yield from _walk(value, default if isinstance(default, dict) else {}, where)
        elif value != default:
            yield where, value, default


def _exception_line(exception):
    return (f"- {_code(exception['guardrail'])} set to {_value(exception['value'])} for "
            f"{_value(exception['boundaries'])} until {_code(exception['expires'])} "
            f"(that day included). Reason: {_code(exception['reason'])}")


def summary(company_spec: dict) -> str:
    """What a company spec changes, in Markdown, for the people who approve it."""
    effective_company(company_spec)
    defaults = load_defaults(company_spec["cloud"])
    changed, own = [], []
    shown_above = ("schema", "factory_version", "company", "cloud", "exceptions")
    settings = {key: value for key, value in company_spec.items() if key not in shown_above}
    approvals = company_spec.get("catalog", {}).get("approved", {})
    for path, value, default in _walk(settings, defaults):
        item = path.removeprefix("catalog.approved.")
        if item != path and approvals.get(item) is False:
            changed.append(f"- {_code(item)}: no longer approved")
        else:
            (own if default is _ABSENT else changed).extend(
                _setting_lines(path, value, default))
    exceptions = [_exception_line(exception)
                  for exception in company_spec.get("exceptions", [])]
    lines = [f"# Company spec: {_code(company_spec['company'])} on "
             f"{_code(company_spec['cloud'])}", "",
             f"Everything not listed here keeps the default of factory version "
             f"{_code(company_spec['factory_version'])}.", ""]
    for title, note, body in (
            ("Changed from the defaults", [], changed),
            ("Settings that have no default", [], own),
            ("Exceptions to guardrails",
             ["An exception no longer counts after its expiry date, but it stays in force in the "
              "cloud until `account`, `boundary` and `handoff` are run again and their results "
              "applied. Nothing does that by itself yet.", ""], exceptions)):
        lines += [f"## {title}", "", *note, *(body or ["None."]), ""]
    return "\n".join(lines)
