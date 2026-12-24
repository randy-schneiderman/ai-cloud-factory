"""The handoff file: all a team's agent reads to know where and how it may build."""
import copy
import re
from datetime import date
from fnmatch import fnmatchcase

from .boundaries import (Boundary, account_id_problems, boundary_id_problems, boundary_tags,
                         network_of, state_bucket_name)
from .catalog import CatalogItem
from .company import FACTORY_ITEMS, guardrails_for
from .errors import SpecError
from .schemas import validate

_ACCOUNT_REQUIRED = ("cloud_id", "enforced_by")
# boundary_id has a check of its own, and admin_role is for the factory only.
_ACCOUNT_ALLOWED = (*_ACCOUNT_REQUIRED, "boundary_id", "admin_role")
_OUTPUTS = ("state", "deploy_identity")
# Optional in the handoff schema, but the cloud's pipeline cannot work without it.
_PIPELINE_NEEDS = {"aws": ("state", "region"), "azure": ("deploy_identity", "tenant_id"),
                   "gcp": ("deploy_identity", "provider")}


def _field_problems(path, node, required, allowed):
    """Fields missing from a module's result, and fields it should not have.

    Only names are reported: the value of an unexpected field could be a secret.
    """
    if not isinstance(node, dict):
        return [f"{path}: must be a set of named settings"]
    return ([f"{path}.{name}: is required but missing" for name in required if name not in node]
            + [f"{path}.{name}: is not a known field" for name in node if name not in allowed])


def _result_problems(company, boundary, account, outputs):
    """What is wrong with the outer shape of the two roots' results, and whose they are.

    The handoff schema checks what is inside `state` and `deploy_identity`.
    """
    problems = (_field_problems("account", account, _ACCOUNT_REQUIRED, _ACCOUNT_ALLOWED)
                + _field_problems("outputs", outputs, _OUTPUTS,
                                  (*_OUTPUTS, "boundary_id")))
    for path, result in (("account", account), ("outputs", outputs)):
        if isinstance(result, dict):
            problems += boundary_id_problems(boundary, path, result)
    if isinstance(account, dict) and "enforced_by" in account:
        guardrails = company["guardrails"]
        problems += _field_problems("account.enforced_by", account["enforced_by"],
                                    guardrails, guardrails)
    return problems


def _pipeline_problems(cloud, outputs):
    output, field = _PIPELINE_NEEDS[cloud]
    node = outputs[output]
    if isinstance(node, dict) and field not in node:
        return [f"outputs.{output}.{field}: is required but missing"]
    return []  # anything else wrong with it is the handoff schema's to report


def _storage_problems(boundary, state):
    """The state must be in the storage made for this boundary, never in any other.

    On azure that is the storage account, and `bucket` names a container inside it.
    """
    if not isinstance(state, dict):
        return []  # the handoff schema says so
    field = "storage_account" if boundary.cloud == "azure" else "bucket"
    expected = state_bucket_name(boundary.cloud, boundary.id)
    if field not in state:
        # A missing `bucket` is the handoff schema's to report; it lets the other be left out.
        return ([f"outputs.state.{field}: is required but missing"]
                if field == "storage_account" else [])
    if state[field] != expected:
        return [f"outputs.state.{field}: must be {expected}, the boundary's own storage"]
    return []


def permissions_for(company: dict, boundary_id: str, owner_group: str | None) -> dict:
    """What the company spec lets the owners of a boundary do there."""
    trusted = any(trust["group"] == owner_group
                  and any(fnmatchcase(boundary_id, pattern) for pattern in trust["boundaries"])
                  for trust in company["iam"]["trusted"])
    return {"may_combine_solutions": trusted}


def _naming_pattern(company, boundary):
    """The resource naming pattern with everything but `{resource}` filled in."""
    values = {"org": company["company"], "app": boundary.app, "env": boundary.env}
    return re.sub(r"\{(org|app|env)\}", lambda match: values[match[1]],
                  company["naming"]["resource"])


def is_offered(item: CatalogItem, cloud: str) -> bool:
    """Whether teams may use an approved item. Modules and the factory's own items are not."""
    return item.tier != "module" and item.item not in {f"{cloud}/{name}"
                                                       for name in FACTORY_ITEMS}


def _offered(boundary, approved):
    """The items a team may use, blueprints first, then by name."""
    items = [item for item in approved.values() if is_offered(item, boundary.cloud)]
    return [{"item": item.item, "tier": item.tier, "version": item.version, "fits": item.fits,
             "needs_network": item.needs_network, "notes": list(item.notes),
             "outputs": list(item.outputs), "locked": item.locked,
             "settings_schema": item.settings}
            for item in sorted(items, key=lambda item: (item.tier, item.item))]


def build_handoff(company: dict, boundary: Boundary, account: dict, outputs: dict,
                  approved: dict[str, CatalogItem], today: date) -> dict:
    """The handoff of one boundary, sharing nothing with the arguments.

    `company` is the effective settings, `account` the outputs of the account root and
    `outputs` those of the boundary root. Raises SpecError if a result is not what the handoff
    needs.
    """
    problems = _result_problems(company, boundary, account, outputs)
    if isinstance(account, dict) and "cloud_id" in account:
        problems += account_id_problems(boundary, account["cloud_id"])
    if problems:
        raise SpecError(problems)
    guardrails = guardrails_for(company, boundary.id, today)
    handoff = copy.deepcopy({
        "schema": "handoff/v1",
        "boundary": {"cloud": boundary.cloud, "id": boundary.id,
                     "cloud_id": account["cloud_id"], "app": boundary.app,
                     "env": boundary.env, "region": boundary.region},
        "state": outputs["state"],
        "identity": outputs["deploy_identity"],
        "guardrails": {name: {"value": value, "enforced_by": account["enforced_by"][name]}
                       for name, value in guardrails.items()},
        "naming": {"pattern": _naming_pattern(company, boundary)},
        "tags": boundary_tags(company, boundary, today=today),
        "network": network_of(boundary),
        "permissions": permissions_for(company, boundary.id, boundary.owner_group),
        "catalog": _offered(boundary, approved),
        "platform_team": company["platform_team"],
    })
    problems = (_storage_problems(boundary, handoff["state"])
                + _pipeline_problems(boundary.cloud, outputs))
    try:
        validate(handoff, "handoff")
    except SpecError as error:
        problems = error.problems + problems
    if problems:
        raise SpecError(problems)
    return handoff
