"""Requests to boundaries, and the names a boundary's ID gives."""
import copy
import hashlib
import re
from dataclasses import dataclass
from datetime import date

from .company import account_email, guardrails_for, label_problems, placeholder_problems
from .errors import SpecError
from .schemas import validate

_ID_LIMITS = {"azure": 64, "aws": 50, "gcp": 30}
_GCP_ID_MINIMUM = 6
_PLACEHOLDERS = ("org", "app", "env")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_EMAIL_LIMIT = 64  # the longest address aws takes for an account


@dataclass(frozen=True)
class Boundary:
    """One environment of one app: an account, subscription or project."""

    id: str
    cloud: str
    app: str
    env: str
    region: str
    place: str
    cost_center: str
    owner_group: str
    team_repo: str
    team_repo_ids: dict  # the numeric IDs of the repository and its owner
    network: dict | None
    existing_id: str | None = None  # azure: a subscription someone made, used instead of a new one


def network_of(boundary: Boundary) -> dict | None:
    """What modules and teams are told about the boundary's network."""
    if boundary.network is None:
        return None
    return {"id": boundary.network["id"], "subnets": boundary.network["subnets"]}


def _pattern_problems(pattern):
    """Problems that would spoil every ID the naming pattern makes."""
    problems = placeholder_problems("naming.boundary", pattern, _PLACEHOLDERS)
    literal = re.sub(r"\{[^{}]*\}", "", pattern)
    if not re.fullmatch(r"[a-z0-9-]*", literal):
        problems.append(f"naming.boundary: {pattern} makes boundary IDs with characters other "
                        "than lower-case letters, digits and hyphens")
    return problems


def _boundary_id(company, app, env):
    values = {"org": company["company"], "app": app, "env": env}
    return re.sub(r"\{(org|app|env)\}", lambda match: values[match[1]],
                  company["naming"]["boundary"])


def _id_problems(cloud, boundary_id):
    problems = []
    limit = _ID_LIMITS[cloud]
    if len(boundary_id) > limit:
        problems.append(f"boundary ID {boundary_id} is {len(boundary_id)} characters; "
                        f"{cloud} allows at most {limit}")
    if cloud == "gcp" and len(boundary_id) < _GCP_ID_MINIMUM:
        problems.append(f"boundary ID {boundary_id} is too short; "
                        f"gcp needs at least {_GCP_ID_MINIMUM} characters")
    if not re.match(r"[a-z]", boundary_id):
        problems.append(f"boundary ID {boundary_id} must start with a letter")
    if boundary_id.endswith("-"):
        problems.append(f"boundary ID {boundary_id} cannot end in a hyphen")
    return problems


def _email_problems(company, boundary_id):
    """The account's address is only whole once the boundary's ID is in it."""
    email = account_email(company, boundary_id)
    if email is None:
        return []
    problems = []
    if not _EMAIL.fullmatch(email):
        problems.append("is not an email address")
    if len(email) > _EMAIL_LIMIT:
        problems.append(f"is {len(email)} characters; at most {_EMAIL_LIMIT} are allowed")
    return [f"account email {email} {problem}; change org.account_email in the company spec"
            for problem in problems]


def _tags(company, app, owner_group, env, cost_center):
    """The company's tags, overlaid with what the request says."""
    return {**company["tags"], "app": app, "owner": owner_group, "environment": env,
            "cost_center": cost_center}


def _expired_note(company, boundary_id, guardrail, today, allowed):
    """What to add to a problem that an exception kept away until it expired, if one did.

    `allowed` says whether an exception's value did so. The one that expired last is named.
    """
    expired = [(exception["expires"], index)
               for index, exception in enumerate(company["exceptions"])
               if exception["guardrail"] == guardrail and boundary_id in exception["boundaries"]
               and date.fromisoformat(exception["expires"]) < today
               and allowed(exception["value"])]
    if not expired:
        return ""
    expires, index = max(expired)
    return (f"; exceptions[{index}] of the company spec, which allowed this for {boundary_id}, "
            f"expired after {expires}")


def _tag_problems(company, boundary_id, tags, today):
    required = guardrails_for(company, boundary_id, today)["required_tags"]
    return [f"tags.{name}: is required but has no value for {boundary_id}; "
            "add it to tags in the company spec"
            + _expired_note(company, boundary_id, "required_tags", today,
                            lambda value: name not in value)
            for name in required if not tags.get(name, "").strip()]


def _network_problems(path, name, network, env, region):
    if network is None:
        return [f"{path}: {name} is not one of the company's networks"]
    problems = []
    if network["env"] != env:
        problems.append(f"{path}: network {name} is for {network['env']}, not {env}")
    if network["region"] != region:
        problems.append(f"{path}: network {name} is in {network['region']}, not {region}")
    return problems


def _expand(company, request, check_ids, today):
    """The boundaries of a schema-valid request, and everything wrong with them.

    `check_ids` is off when the naming pattern itself is wrong, which is reported once.
    """
    networks = {network["name"]: network for network in company["networks"]}
    boundaries, problems = [], []
    if request["owner_group"] not in company["iam"]["groups"]:
        problems.append(f"owner_group: {request['owner_group']} is not in iam.groups of the "
                        "company spec; add it there or name a listed group")
    for env, settings in request["environments"].items():
        path = f"environments.{env}"
        boundary_id = _boundary_id(company, request["app"], env)
        if check_ids:
            problems += [f"{path}: {line}"
                         for line in _id_problems(company["cloud"], boundary_id)
                         + _email_problems(company, boundary_id)]

        region = settings.get("region", request["region"])
        if region not in guardrails_for(company, boundary_id, today)["allowed_regions"]:
            where = f"{path}.region" if "region" in settings else "region"
            note = _expired_note(company, boundary_id, "allowed_regions", today,
                                 lambda value: region in value)
            problems.append(f"{where}: {region} is not an allowed region{note}")
        if settings["place"] not in company["hierarchy"]:
            problems.append(f"{path}.place: {settings['place']} is not in hierarchy")
        existing_id = settings.get("existing_id")
        if existing_id is not None and company["cloud"] != "azure":
            problems.append(f"{path}.existing_id: is only for azure; remove it")
        network = None
        if "network" in settings:
            network = networks.get(settings["network"])
            problems += _network_problems(f"{path}.network", settings["network"], network,
                                          env, region)

        tags = _tags(company, request["app"], request["owner_group"], env,
                     request["cost_center"])
        problems += _tag_problems(company, boundary_id, tags, today)
        problems += label_problems(company["cloud"], tags)
        boundaries.append(Boundary(
            id=boundary_id, cloud=company["cloud"], app=request["app"], env=env,
            region=region, place=settings["place"], cost_center=request["cost_center"],
            owner_group=request["owner_group"], team_repo=request["team_repo"],
            team_repo_ids=dict(request["team_repo_ids"]),
            network=copy.deepcopy(network), existing_id=existing_id))
    # A top-level region is shared, so say what is wrong with it only once.
    return boundaries, list(dict.fromkeys(problems))


def _repeat_problems(sources, what, need):
    """`sources` maps each ID to the (file, environment) pairs that give it as their `what`."""
    problems = []
    for shared_id, found in sources.items():
        if len(found) > 1:
            where = " and ".join(f"{file}environments.{env}" for file, env in found)
            problems.append(f"{shared_id}: is the {what} of {where}; each boundary needs {need}")
    return problems


def _check(company, requests, today):
    """`requests` pairs each request with the text that goes in front of its problems."""
    today = today or date.today()
    pattern_problems = _pattern_problems(company["naming"]["boundary"])
    boundaries, problems, sources = [], list(pattern_problems), {}
    subscriptions, folders = {}, {}
    for prefix, request in requests:
        try:
            validate(request, "request")
        except SpecError as error:
            problems += [prefix + line for line in error.problems]
            continue
        expanded, found = _expand(company, request, check_ids=not pattern_problems,
                                  today=today)
        problems += [prefix + line for line in found]
        boundaries += expanded
        if not pattern_problems:
            for b in expanded:
                sources.setdefault(b.id, []).append((prefix, b.env))
        for b in expanded:
            # The IDs, since a repository's name can be written in more than one way or change.
            folder = (f"deploy/{b.cloud}/{b.env} of repository {b.team_repo_ids['repository']}, "
                      f"owner {b.team_repo_ids['owner']}")
            folders.setdefault(folder, []).append((prefix, b.env))
            if b.existing_id is not None:
                # Subscription IDs are the same ID however their letters are written.
                subscriptions.setdefault(b.existing_id.lower(), []).append((prefix, b.env))
    problems += (_repeat_problems(sources, "boundary ID", "its own")
                 + _repeat_problems(subscriptions, "existing_id", "its own subscription")
                 + _repeat_problems(folders, "folder", "a folder of its own"))
    if problems:
        raise SpecError(problems)
    return boundaries


def expand_request(company: dict, request: dict, *,
                   today: date | None = None) -> list[Boundary]:
    """One boundary per environment of the request. `company` is the effective settings.

    Region and tag rules are those in force on `today` (default: the current date),
    exceptions included.
    """
    return _check(company, [("", request)], today)


def check_requests(company: dict, requests: dict[str, dict], *,
                   today: date | None = None) -> list[Boundary]:
    """Expand every request, keyed by file name, and check that no two share an ID or a team's
    folder."""
    return _check(company, [(f"{name}: ", requests[name]) for name in sorted(requests)], today)


def state_bucket_name(cloud: str, boundary_id: str) -> str:
    """The bucket, or on azure the storage account, holding the boundary's Terraform state."""
    if cloud != "azure":
        return f"{boundary_id}-tfstate"
    # Storage accounts allow 24 letters and digits; the hash keeps cut names apart.
    digest = hashlib.sha256(boundary_id.encode()).hexdigest()[:6]
    return boundary_id.replace("-", "")[:18] + digest


def boundary_id_problems(boundary: Boundary, path: str, result: dict) -> list[str]:
    """`result`, the outputs of one of the factory's roots, must be this boundary's own."""
    if "boundary_id" not in result:
        return [f"{path}.boundary_id: is required but missing"]
    if result["boundary_id"] != boundary.id:
        return [f"{path}.boundary_id: must be {boundary.id}; these are the outputs of another "
                "boundary's root"]
    return []


def account_id_problems(boundary: Boundary, cloud_id) -> list[str]:
    """A boundary with a supplied subscription must be filled there and nowhere else."""
    given = boundary.existing_id
    if given is None or (isinstance(cloud_id, str) and cloud_id.lower() == given.lower()):
        return []
    return [f"account.cloud_id: must be {given}, the subscription the request gave"]


def boundary_tags(company: dict, b: Boundary, *, today: date | None = None) -> dict[str, str]:
    """The tags every resource in the boundary carries. Raises SpecError if one is missing."""
    tags = _tags(company, b.app, b.owner_group, b.env, b.cost_center)
    problems = (_tag_problems(company, b.id, tags, today or date.today())
                + label_problems(company["cloud"], tags))
    if problems:
        raise SpecError(problems)
    return tags
