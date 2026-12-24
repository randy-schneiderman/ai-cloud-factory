import copy
from dataclasses import replace
from datetime import date

import pytest

from cloud_factory.boundaries import expand_request, state_bucket_name
from cloud_factory.documents import dump_yaml
from cloud_factory.errors import SpecError
from cloud_factory.handoff import build_handoff
from cloud_factory.schemas import validate

from conftest import _PER_CLOUD, TODAY

ENFORCED = ("allowed_regions", "public_ip", "public_storage", "identity_keys",
            "encryption_at_rest", "audit_logs", "required_tags")


@pytest.fixture
def parts(company, make_request, approved):
    """The arguments of build_handoff, for tests that change one of them."""
    boundary = expand_request(company, make_request(envs=("dev",)), today=TODAY)[0]
    return {
        "company": company,
        "boundary": boundary,
        "account": {"boundary_id": boundary.id, "cloud_id": "111122223333",
                    "admin_role": None,
                    "enforced_by": {name: "cloud" for name in ENFORCED}},
        "outputs": {
            "boundary_id": boundary.id,
            "state": {"bucket": "acme-orders-dev-tfstate", "prefix": "apps/",
                      "region": "us-east-1"},
            "deploy_identity": {"deploy_as": "deployer", "auth": "oidc"},
        },
        "approved": approved,
        "today": TODAY,
    }


def problems_of(parts):
    with pytest.raises(SpecError) as caught:
        build_handoff(**parts)
    return caught.value.problems


def test_handoff_is_valid_and_complete(handoff):
    validate(handoff, "handoff")
    assert handoff["boundary"] == {
        "cloud": "aws", "id": "acme-orders-dev", "cloud_id": "111122223333",
        "app": "orders", "env": "dev", "region": "us-east-1"}
    assert handoff["guardrails"]["public_ip"] == {"value": "denied", "enforced_by": "cloud"}
    assert handoff["guardrails"]["required_tags"]["enforced_by"] == "pipeline"
    assert handoff["state"]["bucket"] == "acme-orders-dev-tfstate"
    assert handoff["identity"]["deploy_as"] == "arn:aws:iam::111122223333:role/deploy"
    assert handoff["naming"] == {"pattern": "acme-orders-dev-{resource}"}
    assert handoff["tags"]["environment"] == "dev"
    assert handoff["platform_team"]["discuss"] == "#platform-help"


def test_admin_role_never_appears(handoff):
    assert "factory-admin" not in dump_yaml(handoff)


def test_catalog_entry_carries_the_item(handoff):
    entry = next(i for i in handoff["catalog"] if i["item"] == "aws/api-postgres")
    assert entry["version"] == "1.2.0"
    assert entry["needs_network"] is True
    assert entry["locked"] == {"backup_days": 30}
    assert entry["settings_schema"]["additionalProperties"] is False
    assert entry["notes"] == ["Read the database password from its secret."]
    assert entry["outputs"] == ["database_host"]


def test_every_offered_item_says_its_notes_and_outputs(handoff):
    entry = next(i for i in handoff["catalog"] if i["item"] == "aws/private-ai-docs")
    assert (entry["notes"], entry["outputs"]) == ([], [])
    assert all({"notes", "outputs"} <= set(i) for i in handoff["catalog"])


def test_blueprints_listed_before_solutions(handoff):
    tiers = [i["tier"] for i in handoff["catalog"]]
    assert tiers == sorted(tiers)            # "blueprint" sorts before "solution"
    assert [i["item"] for i in handoff["catalog"]] == [
        "aws/data-landing-zone", "aws/private-ai-docs", "aws/api-postgres", "aws/vm-backup"]


def test_factory_internals_not_offered(handoff):
    names = {i["item"] for i in handoff["catalog"]}
    assert not names & {"aws/foundation", "aws/account", "aws/boundary"}
    assert all(i["tier"] != "module" for i in handoff["catalog"])


def test_network_is_only_id_and_subnets(handoff):
    assert handoff["network"] == {"id": "vpc-0abc", "subnets": ["subnet-0abc"]}


def test_no_network(parts):
    assert build_handoff(**parts)["network"] is None


@pytest.mark.parametrize("group,pattern,expected", [
    ("team-orders", "acme-orders-*", True), ("team-orders", "acme-billing-*", False),
    ("team-other", "*", False), ("team-orders", "ACME-ORDERS-*", False)])
def test_combining_needs_group_and_boundary_match(group, pattern, expected, build):
    handoff = build(trusted=[{"group": group, "boundaries": [pattern]}])
    assert handoff["permissions"]["may_combine_solutions"] is expected


def test_exceptions_and_tags_follow_the_given_day(parts):
    # Long expired by the real date, so only the given day can make this build.
    parts["company"]["guardrails"]["required_tags"].append("data_class")
    parts["company"]["exceptions"] = [{
        "guardrail": "required_tags", "value": ["app"], "boundaries": ["acme-orders-dev"],
        "reason": "test", "expires": "2000-01-01"}]
    parts["today"] = date(2000, 1, 1)
    assert build_handoff(**parts)["guardrails"]["required_tags"]["value"] == ["app"]


def test_unexpected_output_fields_rejected(build):
    with pytest.raises(SpecError):
        build(outputs_extra={"secret_key": "x"})


@pytest.mark.parametrize("path", [
    ("account",), ("outputs",), ("outputs", "state"), ("outputs", "deploy_identity")])
def test_unexpected_field_named_but_not_shown(parts, path):
    node = parts
    for key in path:
        node = node[key]
    node["secret_key"] = "hunter2"
    problems = problems_of(parts)
    assert any("secret_key" in problem for problem in problems)
    assert "hunter2" not in "\n".join(problems)


def test_guardrail_without_enforcer_rejected(parts):
    del parts["account"]["enforced_by"]["public_ip"]
    parts["account"]["enforced_by"]["public_ips"] = "cloud"
    assert [problem.split(":")[0] for problem in problems_of(parts)] == [
        "account.enforced_by.public_ip", "account.enforced_by.public_ips"]


@pytest.mark.parametrize("path", [
    ("account", "cloud_id"), ("outputs", "state"), ("outputs", "deploy_identity"),
    ("account", "enforced_by")])
def test_missing_result_rejected(parts, path):
    del parts[path[0]][path[1]]
    assert f"{'.'.join(path)}: is required but missing" in problems_of(parts)


@pytest.mark.parametrize("result", ["account", "outputs"])
def test_results_of_another_boundary_rejected(parts, result):
    parts[result]["boundary_id"] = "acme-orders-prod"
    assert problems_of(parts) == [
        f"{result}.boundary_id: must be acme-orders-dev; these are the outputs of another "
        "boundary's root"]
    del parts[result]["boundary_id"]
    assert problems_of(parts) == [f"{result}.boundary_id: is required but missing"]


def test_result_that_is_not_a_map_rejected(parts):
    parts["account"]["enforced_by"] = None
    assert problems_of(parts) == ["account.enforced_by: must be a set of named settings"]


def test_result_breaking_the_schema_rejected(parts):
    del parts["outputs"]["state"]["bucket"]
    assert "state.bucket: is required but missing" in problems_of(parts)


def own_state(cloud):
    """The state a boundary solution returns for acme-orders-dev."""
    name = state_bucket_name(cloud, "acme-orders-dev")
    if cloud == "azure":  # `bucket` is the container inside the storage account
        return {"bucket": "tfstate", "prefix": "apps/", "storage_account": name}
    if cloud == "aws":
        return {"bucket": name, "prefix": "apps/", "region": "us-east-1"}
    return {"bucket": name, "prefix": "apps/"}


PROVIDER = "projects/123/locations/global/workloadIdentityPools/github/providers/github"
# What each cloud's pipeline needs in order to sign in, beyond `deploy_as`.
IDENTITY = {"aws": {}, "azure": {"tenant_id": "tenant-1"}, "gcp": {"provider": PROVIDER}}


def own_identity(cloud):
    return {"deploy_as": "deployer", "auth": "oidc", **IDENTITY[cloud]}


# The field of `state` that names the storage, on each cloud.
STORAGE = {"aws": "bucket", "azure": "storage_account", "gcp": "bucket"}


@pytest.fixture
def cloud_parts(parts, make_company, make_request):
    """`parts` for acme-orders-dev on the given cloud."""
    def make(cloud):
        region = _PER_CLOUD[cloud]["region"]
        company = make_company(cloud)
        parts["company"] = company
        parts["boundary"] = expand_request(
            company, make_request(envs=("dev",), region=region), today=TODAY)[0]
        parts["outputs"]["state"] = own_state(cloud)
        parts["outputs"]["deploy_identity"] = own_identity(cloud)
        return parts
    return make


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_state_in_the_boundarys_own_storage_accepted(cloud, cloud_parts):
    assert build_handoff(**cloud_parts(cloud))["state"] == own_state(cloud)


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_state_elsewhere_rejected(cloud, cloud_parts):
    parts = cloud_parts(cloud)
    field = STORAGE[cloud]
    parts["outputs"]["state"][field] = state_bucket_name(cloud, "acme-orders-prod")
    assert problems_of(parts) == [
        f"outputs.state.{field}: must be {state_bucket_name(cloud, 'acme-orders-dev')}, "
        "the boundary's own storage"]


def test_azure_state_needs_the_storage_account(cloud_parts):
    parts = cloud_parts("azure")
    del parts["outputs"]["state"]["storage_account"]
    assert problems_of(parts) == ["outputs.state.storage_account: is required but missing"]


def test_wrong_storage_reported_with_other_state_problems(parts):
    parts["outputs"]["state"].update(bucket="other", prefix="apps")
    assert [problem.split(":")[0] for problem in problems_of(parts)] == [
        "state.prefix", "outputs.state.bucket"]


@pytest.mark.parametrize("cloud,output,field", [
    ("aws", "state", "region"), ("azure", "deploy_identity", "tenant_id"),
    ("gcp", "deploy_identity", "provider")])
def test_what_the_pipeline_cannot_do_without_is_required(cloud, output, field, cloud_parts):
    parts = cloud_parts(cloud)
    del parts["outputs"][output][field]
    assert problems_of(parts) == [f"outputs.{output}.{field}: is required but missing"]


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_identity_reaches_the_handoff(cloud, cloud_parts):
    assert build_handoff(**cloud_parts(cloud))["identity"] == own_identity(cloud)


def test_empty_identity_provider_rejected(cloud_parts):
    parts = cloud_parts("gcp")
    parts["outputs"]["deploy_identity"]["provider"] = ""
    assert problems_of(parts) == ["identity.provider: must not be empty"]


def mutable_ids(node):
    if isinstance(node, dict):
        return {id(node)}.union(*map(mutable_ids, node.values()))
    if isinstance(node, list):
        return {id(node)}.union(*map(mutable_ids, node))
    return set()


def test_shares_nothing_with_its_inputs(parts):
    parts["company"]["networks"] = []
    before = copy.deepcopy(parts)
    handoff = build_handoff(**parts)
    inputs = [parts["company"], parts["account"], parts["outputs"],
              *(vars(item) for item in parts["approved"].values())]
    assert not mutable_ids(handoff) & set().union(*map(mutable_ids, inputs))
    assert parts == before


def test_same_inputs_same_bytes(build):
    assert dump_yaml(build()) == dump_yaml(build())


SUBSCRIPTION = "0f8fad5b-d9cb-469f-a165-70867728950e"


def test_account_must_be_the_supplied_subscription(parts):
    parts["boundary"] = replace(parts["boundary"], existing_id=SUBSCRIPTION)
    assert problems_of(parts) == [
        f"account.cloud_id: must be {SUBSCRIPTION}, the subscription the request gave"]
    parts["account"]["cloud_id"] = SUBSCRIPTION.upper()
    assert build_handoff(**parts)["boundary"]["cloud_id"] == SUBSCRIPTION.upper()


def test_account_email_is_not_in_the_handoff(handoff):
    assert "@acme.com" not in dump_yaml(handoff)
