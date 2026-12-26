"""Terraform root files, in Terraform's JSON form.

A root holds only `terraform`, `provider`, `module` and `output` blocks. Terraform can read any
string in it as a template, so everything that comes from a spec, handoff or result is escaped,
map keys included. The only expressions are the references to modules written here. Backend
settings are the exception to the escaping: see _root.

Each cloud and account boundary has two factory roots, because Terraform cannot sign in to an
account in the run that creates it: `account` makes it empty, `boundary` then fills it.
"""
import json
from datetime import date

from .apps import Use
from .boundaries import (Boundary, account_id_problems, boundary_id_problems, boundary_tags,
                         network_of, state_bucket_name)
from .catalog import CatalogItem
from .company import account_email, guardrails_for, state_problems
from .errors import SpecError

_REQUIRED_VERSION = ">= 1.11.0"  # S3 native state locking
_STATE_FILE = "terraform.tfstate"
# The one workflow a team's deploy identity trusts, in the company's copy of the factory.
_DEPLOY_WORKFLOW = ".github/workflows/app-deploy.yml"
# What the subject of a team's token is made of, in this order. The setup of a team's repository
# asks GitHub for exactly these.
DEPLOY_CLAIMS = ("repo", "context", "job_workflow_ref", "runner_environment")
# What modules are told about the organization. The rest of `org` is for the factory.
_ORG = ("root_id", "billing_id", "parent_id")
_BACKENDS = {"aws": "s3", "azure": "azurerm", "gcp": "gcs"}
_PROVIDERS = {"aws": "aws", "azure": "azurerm", "gcp": "google"}
# The Azure services that the boundary module and the approved items use. Most are off in a new
# subscription, and azurerm switches none on by itself. Doing so harms nothing and costs nothing.
_AZURE_SERVICES = tuple(f"Microsoft.{name}" for name in (
    "App", "CognitiveServices", "Compute", "ContainerRegistry", "ContainerService",
    "DBforPostgreSQL", "Insights", "ManagedIdentity", "Network", "OperationalInsights",
    "RecoveryServices", "Search", "Sql", "Storage", "Synapse"))
# What every catalog item is told about the boundary it is used in.
_CONTEXT = ("boundary", "naming", "tags", "network", "guardrails")


def _literal(value):
    """A copy of `value` that Terraform takes as it is, never as a template."""
    if isinstance(value, str):
        return value.replace("${", "$${").replace("%{", "%%{")
    if isinstance(value, dict):
        return {_literal(key): _literal(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_literal(child) for child in value]
    return value


def _reference(module, output):
    return f"${{module.{module}.{output}}}"


def _missing(path):
    return f"{path}: is required but missing"


def _backend(cloud, state, folder, subscription_id=None):
    """The state of one root. `folder` is empty for an app, whose prefix is its own."""
    key = state["prefix"] + (f"{folder}/" if folder else "") + _STATE_FILE
    if cloud == "aws":
        return {"bucket": state["bucket"], "key": key, "region": state["region"],
                "encrypt": True, "use_lockfile": True}
    if cloud == "gcp":
        return {"bucket": state["bucket"],
                "prefix": key.removesuffix(_STATE_FILE).rstrip("/")}
    backend = {"storage_account_name": state["storage_account"],
               "container_name": state["bucket"], "key": key,
               "use_oidc": True, "use_azuread_auth": True}
    if "resource_group" in state:
        backend["resource_group_name"] = state["resource_group"]
    if subscription_id is not None:
        backend["subscription_id"] = subscription_id
    return backend


def _provider(cloud, region, tags, cloud_id=None, admin_role=None):
    """`cloud_id` ties the provider to one boundary; `admin_role` signs in to it, on aws."""
    if cloud == "azure":
        # storage_use_azuread: shared keys may be denied, so storage is reached with Entra ID.
        provider = {"features": {}, "use_oidc": True, "storage_use_azuread": True}
        if cloud_id is not None:
            provider["subscription_id"] = cloud_id
        return provider
    if cloud == "gcp":
        provider = {"default_labels": tags}
        if region:
            provider["region"] = region
        if cloud_id is not None:
            provider["project"] = cloud_id
        return provider
    provider = {"region": region, "default_tags": {"tags": tags}}
    if cloud_id is not None:
        provider["allowed_account_ids"] = [cloud_id]
    if admin_role is not None:
        provider["assume_role"] = {"role_arn": admin_role}
    return provider


def _module(item, inputs):
    """A call of `item` at its approved version. `inputs` are all taken as they are."""
    source = f"git::{item.source_url}//{item.path}?ref={item.item}/v{item.version}"
    return _literal({**inputs, "source": source})


def _root(cloud, backend, provider, modules):
    # The backend is not escaped: Terraform reads its settings literally, so an escape would
    # become part of the name. The state schema also keeps `${` and `%{` out of them.
    return {"terraform": {"required_version": _REQUIRED_VERSION,
                          "backend": {_BACKENDS[cloud]: backend}},
            "provider": {_PROVIDERS[cloud]: _literal(provider)},
            "module": modules}


def _factory_problems(company, name, approved):
    """What stops any factory root, `name` being the item it runs."""
    cloud = company["cloud"]
    item = f"{cloud}/{name}"
    return (([] if item in approved else [_missing(f"catalog.approved.{item}")])
            + state_problems(cloud, company["factory_state"], "factory_state"))


def _factory_root(company, name, inputs, approved, folder, provider, outputs,
                  boundary_id=None):
    """`boundary_id` becomes an output of its own, which says whose outputs these are."""
    cloud = company["cloud"]
    doc = _root(cloud, _backend(cloud, company["factory_state"], folder), provider,
                {name: _module(approved[f"{cloud}/{name}"], inputs)})
    doc["output"] = {output: {"value": _reference(name, output)} for output in outputs}
    if boundary_id is not None:
        doc["output"]["boundary_id"] = {"value": _literal(boundary_id)}
    return doc


def _boundary_inputs(boundary):
    return {"id": boundary.id, "app": boundary.app, "env": boundary.env,
            "region": boundary.region, "place": boundary.place}


def _document_problems(policies, documents):
    """Each policy needs the text of its file, and every text must belong to a policy."""
    names = [policy["name"] for policy in policies]
    return ([_missing(f"policy_documents.{name}") for name in names if name not in documents]
            + [f"policy_documents.{name}: there is no policy of this name"
               for name in documents if name not in names])


def _org(company):
    return {key: company["org"][key] for key in _ORG if key in company["org"]}


def _access(company, boundary):
    """Who may read the boundary: its team, the platform team and the grants at or above its
    place. Every role is read-only."""
    iam = company["iam"]
    grants = [(boundary.owner_group, "reader"), (iam["platform_group"], "reader")]
    grants += [(extra["group"], extra["role"]) for extra in iam["extra_access"]
               if f"{boundary.place}/".startswith(f"{extra['place']}/")]
    # Two names may stand for one group, so grants are compared by ID.
    unique = sorted({(iam["groups"][group], role) for group, role in grants})
    return [{"group_id": group_id, "role": role} for group_id, role in unique]


def _log_destination(company, guardrails):
    """Where the boundary's audit logs go, or None if they stay in the boundary."""
    central = guardrails["audit_logs"] == "central"
    return company["org"]["audit_log_destination"] if central else None


def _deploy_subject(company, boundary):
    """The `sub` of the GitHub token that may deploy to the boundary, in GitHub's immutable
    format and made of DEPLOY_CLAIMS.

    `runner_environment` keeps out a machine of the team's own, which could skip every check of
    the workflow."""
    owner, _, name = boundary.team_repo.partition("/")
    ids = boundary.team_repo_ids
    workflow = (f"{company['mirror']['factory_repo']}/{_DEPLOY_WORKFLOW}"
                f"@refs/tags/v{company['factory_version']}")
    return (f"repo:{owner}@{ids['owner']}/{name}@{ids['repository']}"
            f":environment:{boundary.env}:job_workflow_ref:{workflow}"
            ":runner_environment:github-hosted")


def render_foundation(company: dict, approved: dict[str, CatalogItem],
                      policy_documents: dict[str, str]) -> dict:
    """The organization-wide root: the hierarchy and the company's own policies. Guardrails are
    applied to each boundary by `account`. `company` is the effective settings.

    `policy_documents` maps each policy's name to the text of its file.
    """
    problems = (_factory_problems(company, "foundation", approved)
                + _document_problems(company["policies"], policy_documents))
    if problems:
        raise SpecError(problems)
    inputs = {key: company[key] for key in
              ("company", "starting_point", "hierarchy", "tags")}
    inputs["org"] = _org(company)
    inputs["policies"] = [{"name": policy["name"], "place": policy["place"],
                           "document": policy_documents[policy["name"]]}
                          for policy in company["policies"]]
    provider = _provider(company["cloud"], company["factory_state"].get("region"),
                         company["tags"])
    return _factory_root(company, "foundation", inputs, approved, "foundation", provider,
                         ("place_ids",))


def render_account(company: dict, boundary: Boundary, place_ids: dict[str, str],
                   approved: dict[str, CatalogItem], today: date) -> dict:
    """The root that creates the boundary's empty account, subscription or project.

    `place_ids` is the foundation's output.
    """
    problems = _factory_problems(company, "account", approved)
    if not place_ids.get(boundary.place):
        problems.append(_missing(f"place_ids.{boundary.place}"))
    if problems:
        raise SpecError(problems)
    tags = boundary_tags(company, boundary, today=today)
    guardrails = guardrails_for(company, boundary.id, today)
    inputs = {
        "boundary": {**_boundary_inputs(boundary), "place_id": place_ids[boundary.place],
                     "existing_id": boundary.existing_id,
                     "email": account_email(company, boundary.id)},
        "access": _access(company, boundary),
        "org": _org(company),
        "guardrails": guardrails,
        "log_destination": _log_destination(company, guardrails),
        "tags": tags,
        "network": network_of(boundary),
    }
    provider = _provider(company["cloud"], company["factory_state"].get("region"), tags)
    if company["cloud"] == "azure":
        # Without this, destroying a subscription in Terraform cancels it.
        provider["features"] = {"subscription": {"prevent_cancellation_on_destroy": True}}
    return _factory_root(company, "account", inputs, approved,
                         f"boundaries/{boundary.id}/account", provider,
                         ("cloud_id", "admin_role", "enforced_by"), boundary.id)


def _account_problems(account):
    """The account's ID and admin role end up in the provider, so both must be plain text."""
    problems = []
    cloud_id, admin_role = account.get("cloud_id"), account.get("admin_role")
    if cloud_id is None:
        problems.append(_missing("account.cloud_id"))
    elif not (isinstance(cloud_id, str) and cloud_id):
        problems.append("account.cloud_id: must be text and not empty")
    if admin_role is not None and not (isinstance(admin_role, str) and admin_role):
        problems.append("account.admin_role: must be text and not empty, or left out")
    return problems


def render_boundary(company: dict, boundary: Boundary, account: dict,
                    approved: dict[str, CatalogItem], today: date) -> dict:
    """The root that fills the boundary's account. `account` is the account root's output.

    Its state is in the factory's bucket, where the team cannot change it.
    """
    problems = (_factory_problems(company, "boundary", approved)
                + boundary_id_problems(boundary, "account", account)
                + _account_problems(account))
    if not problems:
        problems = account_id_problems(boundary, account["cloud_id"])
    if problems:
        raise SpecError(problems)
    tags = boundary_tags(company, boundary, today=today)
    guardrails = guardrails_for(company, boundary.id, today)
    inputs = {
        "boundary": {**_boundary_inputs(boundary), "cloud_id": account["cloud_id"]},
        "deploy_subject": _deploy_subject(company, boundary),
        "guardrails": guardrails,
        "log_destination": _log_destination(company, guardrails),
        "tags": tags,
        "network": network_of(boundary),
        "state_bucket": state_bucket_name(boundary.cloud, boundary.id),
    }
    provider = _provider(company["cloud"], boundary.region, tags, account["cloud_id"],
                         account.get("admin_role"))
    if company["cloud"] == "azure":
        provider["resource_providers_to_register"] = list(_AZURE_SERVICES)
    return _factory_root(company, "boundary", inputs, approved,
                         f"boundaries/{boundary.id}/contents", provider,
                         ("state", "deploy_identity"), boundary.id)


def render_app(handoff: dict, uses: list[Use]) -> dict:
    """A team's root. `handoff` is the factory's published copy and `uses` what check_app
    returned for it."""
    boundary = handoff["boundary"]
    cloud, cloud_id = boundary["cloud"], boundary["cloud_id"]
    problems = state_problems(cloud, handoff["state"], "state")
    if problems:
        raise SpecError(problems)
    context = {key: handoff[key] for key in _CONTEXT}
    modules = {}
    for use in uses:
        module = _module(use.item, {**use.settings, "context": context})
        for name in use.wired:
            other, output = use.settings[name]["from"].split(".")
            module[name] = _reference(other, output)
        modules[use.name] = module
    return _root(cloud, _backend(cloud, handoff["state"], "", cloud_id),
                 _provider(cloud, boundary["region"], handoff["tags"], cloud_id), modules)


def to_tf_json(doc: dict) -> str:
    """The text of a `main.tf.json`. The same document always gives the same bytes."""
    return json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n"
