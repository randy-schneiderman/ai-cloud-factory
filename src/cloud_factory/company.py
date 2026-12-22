"""A company's effective settings: the defaults plus its differences, and its exceptions."""
import copy
import json
from datetime import date
from importlib import resources

from jsonschema import Draft202012Validator

from . import __version__
from .documents import parse_yaml
from .errors import SpecError
from .schemas import validate

_CLOUDS = ("azure", "aws", "gcp")
# Items the factory itself runs, so a company cannot un-approve them.
_FACTORY_ITEMS = ("foundation", "account", "boundary")
_EXAMPLE_ITEMS = ("api-postgres", "vm-backup", "kubernetes-service", "data-landing-zone",
                  "private-ai-docs")


def _data_text(name):
    return resources.files(__package__).joinpath("data", name).read_text(encoding="utf-8")


def load_defaults(cloud: str) -> dict:
    """The settings a company on `cloud` gets unless its own file says otherwise."""
    if cloud not in _CLOUDS:
        raise ValueError(f"unknown cloud: {cloud}")
    defaults = parse_yaml(_data_text("defaults.yaml"))
    defaults["catalog"] = {"approved": {
        f"{cloud}/{name}": {"source": "public", "version": __version__}
        for name in _FACTORY_ITEMS + _EXAMPLE_ITEMS}}
    return defaults


def _combine(base, changes):
    """Maps combine key by key; anything else, lists included, is replaced."""
    if isinstance(base, dict) and isinstance(changes, dict):
        combined = dict(base)
        for key, value in changes.items():
            combined[key] = _combine(base[key], value) if key in base else value
        return combined
    return changes


def _null_problems(node, path=""):
    if node is None:
        return [f"{path}: is empty; give it a value or remove the line"]
    if isinstance(node, dict):
        children = [(f"{path}.{key}" if path else key, value) for key, value in node.items()]
    elif isinstance(node, list):
        children = [(f"{path}[{index}]", value) for index, value in enumerate(node)]
    else:
        return []
    return [problem for where, value in children for problem in _null_problems(value, where)]


def _remove_unapproved(approved, overrides, default_items):
    """Drop items the company set to `false`; report the ones that cannot be dropped."""
    factory_items = {f"{overrides['cloud']}/{name}" for name in _FACTORY_ITEMS}
    problems = []
    for item, value in overrides.get("catalog", {}).get("approved", {}).items():
        if value is not False:
            continue
        if item in factory_items:
            problems.append(f"catalog.approved.{item}: the factory needs this item; "
                            "it cannot be set to false")
            approved[item] = default_items[item]
            continue
        if item not in default_items:
            problems.append(f"catalog.approved.{item}: is not a default item, so there is "
                            "nothing to remove; check the spelling")
        del approved[item]
    return problems


def _exception_problems(exceptions):
    """Each exception's value must be one its guardrail could be set to."""
    schema = json.loads(_data_text("schemas/company.v1.json"))
    guardrails = schema["properties"]["guardrails"]["properties"]
    problems = []
    for index, exception in enumerate(exceptions):
        allowed = guardrails[exception["guardrail"]]
        if Draft202012Validator(allowed).is_valid(exception["value"]):
            continue
        if "enum" in allowed:
            wanted = "one of: " + ", ".join(allowed["enum"])
        elif "minItems" in allowed:
            wanted = "a list of at least one entry, without repeats"
        else:
            wanted = "a list without repeats"
        problems.append(f"exceptions[{index}].value: must be {wanted}")
    return problems


def _repeated_name_problems(path, entries):
    """Names are how other settings point at an entry, so each may be used once."""
    seen, problems = set(), []
    for index, entry in enumerate(entries):
        if entry["name"] in seen:
            problems.append(f"{path}[{index}].name: {entry['name']} appears twice")
        seen.add(entry["name"])
    return problems


def _reference_problems(company):
    """Problems with names that point at something else in the settings."""
    problems = []
    for path, entries in (("iam.extra_access", company["iam"].get("extra_access", [])),
                          ("policies", company.get("policies", []))):
        for index, entry in enumerate(entries):
            if entry["place"] not in company["hierarchy"]:
                problems.append(f"{path}[{index}].place: {entry['place']} is not in hierarchy")
    for path, entries in (("catalog.sources", company["catalog"]["sources"]),
                          ("networks", company.get("networks", [])),
                          ("policies", company.get("policies", []))):
        problems += _repeated_name_problems(path, entries)
    sources = {source["name"] for source in company["catalog"]["sources"]}
    for item, approval in company["catalog"]["approved"].items():
        cloud = item.split("/")[0]
        if cloud != company["cloud"]:
            problems.append(f"catalog.approved.{item}: is a {cloud} item, "
                            f"but the company's cloud is {company['cloud']}")
        if approval["source"] not in sources:
            problems.append(f"catalog.approved.{item}.source: {approval['source']} "
                            "is not in catalog.sources")
    return problems + _exception_problems(company.get("exceptions", []))


def effective_company(overrides: dict) -> dict:
    """Combine a company's own file with the defaults and check the result.

    Raises SpecError with every problem found. `overrides` is not changed.
    """
    validate(overrides, "company")
    problems = _null_problems(overrides)
    if overrides["factory_version"] != __version__:
        problems.append(f"factory_version: is {overrides['factory_version']} "
                        f"but the factory running is {__version__}")
    defaults = load_defaults(overrides["cloud"])
    company = _combine(defaults, copy.deepcopy(overrides))
    problems += _remove_unapproved(company["catalog"]["approved"], overrides,
                                   defaults["catalog"]["approved"])
    try:
        validate(company, "effective")
    except SpecError as error:
        raise SpecError(problems + error.problems) from error
    problems += _reference_problems(company)
    if problems:
        raise SpecError(problems)
    return company


def guardrails_for(company: dict, boundary_id: str, today: date) -> dict:
    """The guardrails of one boundary, with its unexpired exceptions applied.

    An exception still counts on the day it expires. If two cover the same
    guardrail, the one listed later wins.
    """
    guardrails = copy.deepcopy(company["guardrails"])
    for exception in company.get("exceptions", []):
        if (boundary_id in exception["boundaries"]
                and today <= date.fromisoformat(exception["expires"])):
            guardrails[exception["guardrail"]] = copy.deepcopy(exception["value"])
    return guardrails
