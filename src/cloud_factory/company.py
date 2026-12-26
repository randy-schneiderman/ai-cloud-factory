"""A company's effective settings: the defaults plus its differences, and its exceptions."""
import copy
import json
import re
from datetime import date
from importlib import resources

from jsonschema import Draft202012Validator

from . import __version__
from .documents import parse_yaml
from .errors import SpecError
from .schemas import CLOUDS, load_schema, validate, value_problems

# What a naming.resource pattern may be filled with. {resource} must be one of them.
_RESOURCE_PLACEHOLDERS = ("org", "app", "env", "resource")
# Items the factory itself runs, so a company cannot un-approve them.
FACTORY_ITEMS = ("foundation", "account", "boundary")
_EXAMPLE_ITEMS = ("api-postgres", "vm-backup", "kubernetes-service", "data-landing-zone",
                  "private-ai-docs")
# Tags are written as labels on gcp, which allows less than the other clouds.
_LABEL_NAME = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_LABEL_VALUE = re.compile(r"[a-z0-9_-]{0,63}")
# Optional in the state schema, but the backend cannot do without them.
_STATE_NEEDS = {"aws": "region", "azure": "storage_account"}
# The addresses of a catalog that Terraform and git both read as one plain repository, also once
# `git::` is put in front and `//<folder>?ref=<tag>` behind. An https address has no user name,
# because that is where a token would go. Terraform reads the short form only for the user git and
# with a folder in the path.
_HOST = r"[A-Za-z0-9][A-Za-z0-9.-]*"
_USER = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_FOLDER = r"(?:[A-Za-z0-9._~+@-]|%[0-9A-Fa-f]{2})+"
_SOURCE_URL = re.compile(
    rf"(https://|ssh://({_USER}@)?){_HOST}(:[0-9]+)?(/{_FOLDER})+"
    rf"|git@{_HOST}:{_FOLDER}(/{_FOLDER})+")
# AWS nests at most five OU levels. Every cloud gets the same limit, so a tree can be reused.
_MAX_DEPTH = 5
# Items are released apart from the factory, so each has a version of its own. It must be a tag of
# the public catalog.
_ITEM_VERSION = "0.1.0"
_NEWER_ITEMS = {"azure/boundary": "0.1.1", "gcp/boundary": "0.1.1"}
_LABEL_ADVICE = "use only lower-case letters, digits, hyphens and underscores, at most 63"


def item_version(cloud: str, name: str) -> str:
    """The version the defaults approve of the public catalog's item `<cloud>/<name>`."""
    return _NEWER_ITEMS.get(f"{cloud}/{name}", _ITEM_VERSION)


def load_defaults(cloud: str) -> dict:
    """The settings a company on `cloud` gets unless its own file says otherwise."""
    if cloud not in CLOUDS:
        raise ValueError(f"unknown cloud: {cloud}")
    file = resources.files(__package__).joinpath("data", "defaults.yaml")
    defaults = parse_yaml(file.read_text(encoding="utf-8"))
    defaults["catalog"] = {"approved": {
        f"{cloud}/{name}": {"source": "public", "version": item_version(cloud, name)}
        for name in FACTORY_ITEMS + _EXAMPLE_ITEMS}}
    return defaults


def combine(base, changes):
    """Maps combine key by key; anything else, lists included, is replaced."""
    if isinstance(base, dict) and isinstance(changes, dict):
        combined = dict(base)
        for key, value in changes.items():
            combined[key] = combine(base[key], value) if key in base else value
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
    factory_items = {f"{overrides['cloud']}/{name}" for name in FACTORY_ITEMS}
    problems = []
    for item, value in _map(_map(overrides.get("catalog")).get("approved")).items():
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


# What is wrong with a list, by the schema rule it breaks.
_LIST_FAULTS = {
    "type": "must be a list",
    "minItems": "must list at least one entry",
    "minLength": "must not contain an empty entry",
    "uniqueItems": "lists the same entry twice",
}


# The reference checks also run on settings the schema rejected, so each one looks only at
# parts that have the expected shape and leaves the rest to the schema's own message.

def _map(value):
    return value if isinstance(value, dict) else {}


def _entries(value):
    """The maps in a list, each with its position."""
    if not isinstance(value, list):
        return []
    return [(index, entry) for index, entry in enumerate(value) if isinstance(entry, dict)]


def _is_value(value):
    """Whether an exception's value is text or a list of text."""
    if isinstance(value, list):
        return all(isinstance(entry, str) for entry in value)
    return isinstance(value, str)


def _exception_problems(exceptions):
    """Each exception's value must be one its guardrail could be set to."""
    guardrails = load_schema("company")["properties"]["guardrails"]["properties"]
    problems = []
    for index, exception in _entries(exceptions):
        name, value = exception.get("guardrail"), exception.get("value")
        if not (isinstance(name, str) and name in guardrails and _is_value(value)):
            continue
        allowed = guardrails[name]
        faults = [error.validator for error in Draft202012Validator(allowed).iter_errors(value)]
        if not faults:
            continue
        if "enum" in allowed:
            message = "must be one of: " + ", ".join(allowed["enum"])
        else:
            message = "; ".join(dict.fromkeys(_LIST_FAULTS[fault] for fault in faults))
        problems.append(f"exceptions[{index}].value: {message}")
    return problems


def _known_places(hierarchy):
    """The places of the hierarchy, or None if one is badly written: a setting that names a
    missing place may then mean that one."""
    if not (isinstance(hierarchy, list) and hierarchy):
        return None
    place = load_schema("company")["properties"]["hierarchy"]["items"]
    return None if any(value_problems(entry, place, []) for entry in hierarchy) else hierarchy


def _place_problems(path, entries, hierarchy):
    if hierarchy is None:
        return []
    return [f"{path}[{index}].place: {entry['place']} is not in hierarchy"
            for index, entry in _entries(entries)
            if isinstance(entry.get("place"), str) and entry["place"] not in hierarchy]


def _depth_problems(company, hierarchy):
    """Places nested deeper than the clouds allow."""
    limit, reason = _MAX_DEPTH, ""
    # On aws, the tree starts below org.parent_id, which is at least one level down already.
    if company.get("cloud") == "aws" and company.get("starting_point") == "existing":
        limit -= 1
        reason = ", because org.parent_id already uses at least one of the five on aws"
    return [f"hierarchy[{index}]: {place} is {place.count('/') + 1} levels deep; "
            f"at most {limit} are allowed{reason}"
            for index, place in enumerate(hierarchy or []) if place.count("/") >= limit]


def _repeated_name_problems(path, entries):
    """Names are how other settings point at an entry, so each may be used once."""
    seen, problems = set(), []
    for index, entry in _entries(entries):
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        if name in seen:
            problems.append(f"{path}[{index}].name: {name} appears twice")
        seen.add(name)
    return problems


def _source_url_problems(sources):
    """The address itself is never shown, because it may hold a password."""
    return [f"catalog.sources[{index}].url: must be https://host/path, ssh://git@host/path or "
            "git@host:org/repo.git, with nothing after the path and no password or token"
            for index, source in _entries(sources)
            if isinstance(source.get("url"), str) and not _SOURCE_URL.fullmatch(source["url"])]


def _approval_problems(catalog, company_cloud):
    """Each approved item must be for the company's cloud and come from a listed source."""
    sources = catalog.get("sources")
    names = None  # unknown: do not report every item because the list itself is broken
    if isinstance(sources, list):
        found = [source.get("name") for _, source in _entries(sources)]
        if len(found) == len(sources) and all(isinstance(name, str) for name in found):
            names = set(found)
    factory_items = {f"{company_cloud}/{name}" for name in FACTORY_ITEMS}
    problems = []
    for item, approval in _map(catalog.get("approved")).items():
        cloud = item.split("/")[0]
        if company_cloud in CLOUDS and cloud in CLOUDS and cloud != company_cloud:
            problems.append(f"catalog.approved.{item}: is a {cloud} item, "
                            f"but the company's cloud is {company_cloud}")
        if item in factory_items and "locked" in _map(approval):
            problems.append(f"catalog.approved.{item}.locked: the factory runs this item itself "
                            "and it takes no settings; remove locked")
        source = _map(approval).get("source")
        if names is not None and isinstance(source, str) and source not in names:
            problems.append(f"catalog.approved.{item}.source: {source} is not in catalog.sources")
    return problems


def state_problems(cloud: str, state: dict, path: str) -> list[str]:
    """What the backend of `cloud` cannot do without and `state` does not say."""
    needed = _STATE_NEEDS.get(cloud)
    if needed is None or state.get(needed):
        return []
    return [f"{path}.{needed}: is required but missing"]


def label_problems(cloud: str, tags: dict) -> list[str]:
    """Tags that cannot be written as they are on `cloud`. Nothing is ever converted."""
    if cloud != "gcp":
        return []
    problems = []
    for name, value in tags.items():
        if not _LABEL_NAME.fullmatch(name):
            problems.append(f"tags.{name}: {json.dumps(name)} cannot be a gcp label name; start "
                            f"with a lower-case letter and {_LABEL_ADVICE}")
        if isinstance(value, str) and not _LABEL_VALUE.fullmatch(value):
            problems.append(f"tags.{name}: {json.dumps(value)} cannot be a gcp label value; "
                            f"{_LABEL_ADVICE}")
    return problems


def _group_problems(iam):
    """Every group the company spec names needs an ID in `iam.groups`."""
    groups = iam.get("groups")
    if not isinstance(groups, dict):
        return []
    named = [("iam.platform_group", iam.get("platform_group"))]
    for key in ("trusted", "extra_access"):
        named += [(f"iam.{key}[{index}].group", entry.get("group"))
                  for index, entry in _entries(iam.get(key))]
    return [f"{path}: {group} is not in iam.groups; add it with its ID"
            for path, group in named if isinstance(group, str) and group not in groups]


def _log_destination_problems(company):
    """Central logs need somewhere to go, also when only an exception asks for them."""
    logs = [_map(company.get("guardrails")).get("audit_logs")]
    logs += [exception.get("value") for _, exception in _entries(company.get("exceptions"))
             if exception.get("guardrail") == "audit_logs"]
    if "central" in logs and "audit_log_destination" not in _map(company.get("org")):
        return ["org.audit_log_destination: is required when audit_logs is central"]
    return []


def _account_email_problems(company):
    """aws needs an address for each account, made from one pattern."""
    pattern = _map(company.get("org")).get("account_email")
    cloud = company.get("cloud")
    if pattern is None:
        return ["org.account_email: is required on aws"] if cloud == "aws" else []
    if cloud in CLOUDS and cloud != "aws":
        return ["org.account_email: is only for aws; remove it"]
    if not isinstance(pattern, str):
        return []
    rest = pattern.replace("{boundary}", "")
    if pattern.count("{boundary}") != 1 or "{" in rest or "}" in rest:
        return ["org.account_email: must contain {boundary} exactly once and no other "
                "placeholder, such as aws+{boundary}@acme.com"]
    return []


def account_email(company: dict, boundary_id: str) -> str | None:
    """The address of one boundary's account. None where the cloud needs none."""
    if company["cloud"] != "aws":
        return None
    return company["org"]["account_email"].replace("{boundary}", boundary_id)


def placeholder_problems(setting, pattern, placeholders):
    """A problem for each `{name}` in a naming pattern that cannot be filled in."""
    names = [f"{{{name}}}" for name in placeholders]
    allowed = f"{', '.join(names[:-1])} and {names[-1]}"
    return [f"{setting}: {{{name}}} is not a placeholder; use only {allowed}"
            for name in re.findall(r"\{([^{}]*)\}", pattern) if name not in placeholders]


def _resource_naming_problems(naming):
    pattern = naming.get("resource")
    if not isinstance(pattern, str) or not pattern:
        return []
    problems = placeholder_problems("naming.resource", pattern, _RESOURCE_PLACEHOLDERS)
    if "{resource}" not in pattern:
        problems.append("naming.resource: must contain {resource}; use only {org}, {app}, "
                        "{env} and {resource}")
    return problems


def _reference_problems(company):
    """Problems with names that point at something else in the settings."""
    hierarchy = _known_places(company.get("hierarchy"))
    catalog = _map(company.get("catalog"))
    iam = _map(company.get("iam"))
    extra_access = iam.get("extra_access")
    state = company.get("factory_state")
    return (_depth_problems(company, hierarchy)
            + _place_problems("iam.extra_access", extra_access, hierarchy)
            + _group_problems(iam)
            + _log_destination_problems(company)
            + _account_email_problems(company)
            + (state_problems(company.get("cloud"), state, "factory_state")
               if isinstance(state, dict) else [])
            + _resource_naming_problems(_map(company.get("naming")))
            + _place_problems("policies", company.get("policies"), hierarchy)
            + _repeated_name_problems("catalog.sources", catalog.get("sources"))
            + _source_url_problems(catalog.get("sources"))
            + _repeated_name_problems("networks", company.get("networks"))
            + _repeated_name_problems("policies", company.get("policies"))
            + _approval_problems(catalog, company.get("cloud"))
            + label_problems(company.get("cloud"), _map(company.get("tags")))
            + _exception_problems(company.get("exceptions")))


def _path_of(problem):
    return problem.split(": ", 1)[0]


def _without_follow_ons(problems, causes):
    """`problems` but those at or inside a setting that `causes` already faults."""
    faulted = [_path_of(cause) for cause in causes]
    return [problem for problem in problems
            if not any(_path_of(problem) == path
                       or _path_of(problem).startswith((f"{path}.", f"{path}["))
                       for path in faulted)]


def effective_company(overrides: dict) -> dict:
    """Combine a company's own file with the defaults and check the result.

    Raises SpecError with every problem found. `overrides` is not changed.
    """
    try:
        validate(overrides, "company")
        problems = []
    except SpecError as error:
        # Without a cloud there are no defaults to check the rest against.
        if not (isinstance(overrides, dict) and overrides.get("cloud") in CLOUDS):
            raise
        problems = error.problems
    later = _null_problems(overrides)
    version = overrides.get("factory_version")
    if version != __version__:
        later.append(f"factory_version: is {version} but the factory running is {__version__}")
    defaults = load_defaults(overrides["cloud"])
    company = combine(defaults, copy.deepcopy(overrides))
    later += _remove_unapproved(_map(_map(company["catalog"]).get("approved")), overrides,
                                defaults["catalog"]["approved"])
    try:
        validate(company, "effective")
    except SpecError as error:
        later += error.problems
    later += _reference_problems(company)
    problems += _without_follow_ons(later, problems)
    if problems:
        raise SpecError(list(dict.fromkeys(problems)))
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
