import hashlib
from dataclasses import FrozenInstanceError
from datetime import date

import pytest

from cloud_factory.boundaries import (Boundary, boundary_tags, check_requests, expand_request,
                                      state_bucket_name)
from cloud_factory.company import effective_company
from cloud_factory.errors import SpecError

from conftest import sample

NETWORK = {"name": "shared-prod", "env": "prod", "region": "us-east-1", "id": "vpc-0abc",
           "subnets": ["subnet-0abc"]}


def problems(call, *args):
    with pytest.raises(SpecError) as error:
        call(*args)
    return error.value.problems


def test_one_boundary_per_environment(company, request_doc):
    assert [b.id for b in expand_request(company, request_doc)] == ["acme-orders-dev",
                                                                   "acme-orders-prod"]


def test_boundary_carries_the_request(company, make_request):
    company["networks"] = [dict(NETWORK)]
    request = make_request(envs=["prod"], place="workloads/prod", network="shared-prod")
    [b] = expand_request(company, request)
    assert b == Boundary(
        id="acme-orders-prod", cloud="aws", app="orders", env="prod", region="us-east-1",
        place="workloads/prod", cost_center="1234", owner_group="team-orders",
        team_repo="acme/orders", team_repo_ids={"owner": "1234567", "repository": "7654321"},
        network=NETWORK)
    with pytest.raises(FrozenInstanceError):
        b.id = "other"


def test_no_network_named_means_none(company, request_doc):
    assert [b.network for b in expand_request(company, request_doc)] == [None, None]


def test_environment_region_wins(company, make_request):
    company["guardrails"]["allowed_regions"] = ["us-east-1", "us-west-2"]
    request = make_request()
    request["environments"]["prod"]["region"] = "us-west-2"
    assert [b.region for b in expand_request(company, request)] == ["us-east-1", "us-west-2"]


def test_invalid_request_reports_schema_problems(company, make_request):
    request = make_request()
    del request["cost_center"]
    request["version"] = "1.0.0"
    found = problems(expand_request, company, request)
    assert any(line.startswith("cost_center:") for line in found)
    assert any(line.startswith("version:") for line in found)


def test_same_id_from_two_requests_rejected(company, make_request):
    with pytest.raises(SpecError, match="acme-a-b-c.*one.yaml.*two.yaml"):
        check_requests(company, {"one.yaml": make_request(app="a-b", envs=["c"]),
                                 "two.yaml": make_request(app="a", envs=["b-c"])})


def test_same_id_within_one_request_rejected(company, request_doc):
    company["naming"]["boundary"] = "{org}-{app}"
    [line] = problems(expand_request, company, request_doc)
    assert "acme-orders" in line and "dev" in line and "prod" in line


def test_all_requests_checked_together(company, make_request):
    found = problems(check_requests, company, {
        "one.yaml": make_request(app="a-b", envs=["c"], place="nowhere"),
        "two.yaml": make_request(app="a", envs=["b-c"]),
        "three.yaml": {**make_request(), "app": "Orders"},
    })
    assert any(line.startswith("one.yaml: environments.c.place:") for line in found)
    assert any(line.startswith("three.yaml: app:") for line in found)
    assert any("acme-a-b-c" in line for line in found)
    assert len(found) == 3


@pytest.mark.parametrize("name", ["acme/orders", "acme/renamed"])
def test_one_repository_cannot_have_an_environment_twice(name, company, make_request):
    """Both would be deployed from deploy/aws/dev. The IDs say which repository it is."""
    requests = {"one.yaml": make_request(app="one", envs=["dev", "prod"]),
                "two.yaml": {**make_request(app="two", envs=["dev"]), "team_repo": name}}
    assert problems(check_requests, company, requests) == [
        "deploy/aws/dev of repository 7654321, owner 1234567: is the folder of one.yaml: "
        "environments.dev and two.yaml: environments.dev; each boundary needs a folder of "
        "its own"]


@pytest.mark.parametrize("ids, envs", [
    ({}, ["test"]), ({"repository": "5"}, ["dev"]), ({"owner": "5"}, ["dev"])])
def test_one_repository_may_have_several_apps(ids, envs, company, make_request):
    two = make_request(app="two", envs=envs)
    two["team_repo_ids"].update(ids)
    requests = {"one.yaml": make_request(app="one", envs=["dev"]), "two.yaml": two}
    assert len(check_requests(company, requests)) == 2


def test_check_requests_returns_boundaries_in_file_order(company, make_request):
    bee = make_request(app="bee", envs=["dev"])
    bee["team_repo_ids"]["repository"] = "5"
    result = check_requests(company, {"b.yaml": bee,
                                      "a.yaml": make_request(app="ant", envs=["dev"])})
    assert [b.id for b in result] == ["acme-ant-dev", "acme-bee-dev"]


@pytest.mark.parametrize("cloud,limit", [("gcp", 30), ("aws", 50), ("azure", 64)])
def test_id_too_long_rejected_with_limit(cloud, limit, make_company, make_request):
    with pytest.raises(SpecError, match=str(limit)):
        expand_request(make_company(cloud), make_request(app="a" * 60))


@pytest.mark.parametrize("cloud,limit", [("gcp", 30), ("aws", 50), ("azure", 64)])
def test_id_at_the_limit_accepted(cloud, limit, make_company, make_request):
    company = make_company(cloud)
    region = company["guardrails"]["allowed_regions"][0]
    app = "a" * (limit - len("acme--dev"))
    [b] = expand_request(company, make_request(app=app, envs=["dev"], region=region))
    assert len(b.id) == limit


@pytest.mark.parametrize("pattern,app,fault", [
    ("{app}", "abc", "at least 6"),
    ("1-{app}", "abcdef", "start with a letter"),
    ("{app}-{env}-", "abcdef", "end in a hyphen")])
def test_gcp_project_id_rules(pattern, app, fault, make_company, make_request):
    company = make_company("gcp")
    company["naming"]["boundary"] = pattern
    request = make_request(app=app, envs=["d"], region="us-east1")
    [line] = problems(expand_request, company, request)
    assert line.startswith("environments.d:") and fault in line


@pytest.mark.parametrize("pattern", ["{org}-{team}", "{org}_{app}_{env}", "{Org}-{app}",
                                     "{org}-{app-{env}", "{org}-{}"])
def test_bad_naming_pattern_reported_once(company, make_request, pattern):
    company["naming"]["boundary"] = pattern
    two = make_request(app="billing")
    two["team_repo_ids"]["repository"] = "5"
    found = problems(check_requests, company, {"one.yaml": make_request(), "two.yaml": two})
    assert len(found) == 1
    assert found[0].startswith("naming.boundary:")


def test_bad_pattern_does_not_hide_other_problems(company, make_request):
    company["naming"]["boundary"] = "{org}_{app}_{env}"
    found = problems(check_requests, company,
                     {"one.yaml": make_request(envs=["dev"], place="nowhere")})
    assert [line.split(":")[0] for line in found] == ["naming.boundary", "one.yaml"]


def test_region_place_and_network_must_exist(company, make_request):
    request = make_request(envs=["dev"], region="mars-1", place="nowhere", network="ghost")
    found = problems(expand_request, company, request)
    assert len(found) == 3
    assert any(line.startswith("region: mars-1") for line in found)
    assert any(line.startswith("environments.dev.place: nowhere") for line in found)
    assert any(line.startswith("environments.dev.network: ghost") for line in found)


@pytest.mark.parametrize("env,region", [("dev", "us-east-1"), ("prod", "us-west-2")])
def test_network_must_match_environment_and_region(company, make_request, env, region):
    company["guardrails"]["allowed_regions"] = ["us-east-1", "us-west-2"]
    company["networks"] = [dict(NETWORK)]
    request = make_request(envs=[env], region=region, network="shared-prod")
    with pytest.raises(SpecError, match="network"):
        expand_request(company, request)


LAST_DAY, DAY_AFTER = date(2027, 1, 31), date(2027, 2, 1)


def exception(guardrail, value):
    return {"guardrail": guardrail, "value": value, "boundaries": ["acme-orders-dev"],
            "reason": "trial", "expires": LAST_DAY.isoformat()}


@pytest.mark.parametrize("expand", [
    lambda company, request, today: expand_request(company, request, today=today),
    lambda company, request, today: check_requests(company, {"one.yaml": request}, today=today),
], ids=["expand_request", "check_requests"])
def test_region_exception_ends_after_its_last_day(company, make_request, expand):
    company["exceptions"] = [exception("allowed_regions", ["eu-west-1"])]
    request = make_request(envs=["dev"], region="eu-west-1")
    assert [b.region for b in expand(company, request, LAST_DAY)] == ["eu-west-1"]
    with pytest.raises(SpecError, match="eu-west-1"):
        expand(company, request, DAY_AFTER)


def test_tag_exception_ends_after_its_last_day(company, make_request):
    company["guardrails"]["required_tags"] = ["team"]
    company["exceptions"] = [exception("required_tags", ["app"])]
    [b] = expand_request(company, make_request(envs=["dev"]), today=LAST_DAY)
    assert boundary_tags(company, b, today=LAST_DAY)["app"] == "orders"
    with pytest.raises(SpecError, match="team"):
        boundary_tags(company, b, today=DAY_AFTER)


EXPIRED = ("; exceptions[1] of the company spec, which allowed this for acme-orders-dev, "
           "expired after 2027-01-31")


def with_other_exceptions(wanted):
    """`wanted` second, among exceptions that never allowed the same."""
    return [{**wanted, "boundaries": ["acme-orders-prod"], "expires": "2020-01-01"}, wanted,
            exception("public_ip", "allowed")]


def test_expired_region_exception_is_named(company, make_request):
    company["exceptions"] = with_other_exceptions(exception("allowed_regions", ["eu-west-1"]))
    dev = make_request(envs=["dev"], region="eu-west-1")
    found = problems(lambda: expand_request(company, dev, today=DAY_AFTER))
    assert found == ["region: eu-west-1 is not an allowed region" + EXPIRED]
    dev["region"] = "eu-west-2"  # the exception never allowed this one
    found = problems(lambda: expand_request(company, dev, today=DAY_AFTER))
    assert found == ["region: eu-west-2 is not an allowed region"]


def test_expired_tag_exception_is_named(company, make_request):
    company["guardrails"]["required_tags"] = ["app", "team", "tier"]
    company["exceptions"] = with_other_exceptions(exception("required_tags", ["app", "tier"]))
    request = make_request(envs=["dev"])
    missing = "is required but has no value for acme-orders-dev; add it to tags in the company spec"
    assert problems(lambda: expand_request(company, request, today=DAY_AFTER)) == [
        f"tags.team: {missing}{EXPIRED}", f"tags.tier: {missing}"]


def test_the_exception_that_expired_last_is_named(company, make_request):
    company["exceptions"] = [
        {**exception("allowed_regions", ["eu-west-1"]), "expires": expires}
        for expires in ("2026-01-01", "2027-01-31", "2025-01-01")]
    request = make_request(envs=["dev"], region="eu-west-1")
    assert problems(lambda: expand_request(company, request, today=DAY_AFTER)) == [
        "region: eu-west-1 is not an allowed region" + EXPIRED]


@pytest.mark.parametrize("cloud", ["aws", "azure"])
@pytest.mark.parametrize("pattern,fault", [("1-{app}", "start with a letter"),
                                           ("-{app}", "start with a letter"),
                                           ("{app}-{env}-", "end in a hyphen")])
def test_id_start_and_end_on_every_cloud(cloud, pattern, fault, make_company, make_request):
    company = make_company(cloud)
    company["naming"]["boundary"] = pattern
    region = company["guardrails"]["allowed_regions"][0]
    request = make_request(app="abcdef", envs=["d"], region=region)
    [line] = problems(expand_request, company, request)
    assert line.startswith("environments.d:") and fault in line


def test_state_bucket_names():
    assert state_bucket_name("gcp", "acme-orders-dev") == "acme-orders-dev-tfstate"
    assert state_bucket_name("aws", "acme-orders-dev") == "acme-orders-dev-tfstate"
    azure = state_bucket_name("azure", "acme-a-very-long-application-dev")
    assert len(azure) <= 24 and azure.isalnum() and azure.islower()
    assert azure != state_bucket_name("azure", "acme-a-very-long-application-prod")


def test_azure_name_is_prefix_and_hash():
    digest = hashlib.sha256(b"acme-orders-dev").hexdigest()[:6]
    assert state_bucket_name("azure", "acme-orders-dev") == "acmeordersdev" + digest


def test_required_tags_are_filled(company, request_doc):
    b = expand_request(company, request_doc)[0]
    assert boundary_tags(company, b) == {"app": "orders", "owner": "team-orders",
                                         "environment": "dev", "cost_center": "1234"}


def test_company_tags_added_but_cannot_replace_request_values(company, request_doc):
    company["tags"] = {"managed_by": "cloud-factory", "owner": "someone-else"}
    b = expand_request(company, request_doc)[0]
    tags = boundary_tags(company, b)
    assert tags["managed_by"] == "cloud-factory"
    assert tags["owner"] == "team-orders"


def test_required_tag_without_value_rejected(company, request_doc):
    b = expand_request(company, request_doc)[0]
    company["guardrails"]["required_tags"] = ["app", "team", "tier"]
    company["tags"] = {"tier": " "}
    found = problems(boundary_tags, company, b)
    assert len(found) == 2
    assert "team" in found[0] and "tier" in found[1]


def test_missing_tag_reported_with_the_requests(company, make_request):
    company["guardrails"]["required_tags"] = ["team"]
    found = problems(check_requests, company, {"one.yaml": make_request(envs=["dev"])})
    assert len(found) == 1
    assert found[0].startswith("one.yaml: ") and "team" in found[0]


SUBSCRIPTION = "0f8fad5b-d9cb-469f-a165-70867728950e"


def with_existing(request, **ids):
    for env, existing_id in ids.items():
        request["environments"][env]["existing_id"] = existing_id
    return request


def test_existing_subscription_is_carried(make_company, make_request):
    request = with_existing(make_request(region="eastus"), dev=SUBSCRIPTION)
    found = expand_request(make_company("azure"), request)
    assert [b.existing_id for b in found] == [SUBSCRIPTION, None]


@pytest.mark.parametrize("cloud,region", [("aws", "us-east-1"), ("gcp", "us-east1")])
def test_existing_subscription_is_only_for_azure(cloud, region, make_company, make_request):
    request = with_existing(make_request(envs=["dev"], region=region), dev=SUBSCRIPTION)
    assert problems(expand_request, make_company(cloud), request) == [
        "environments.dev.existing_id: is only for azure; remove it"]


@pytest.mark.parametrize("given", ["abc", SUBSCRIPTION[:-1], SUBSCRIPTION + "0",
                                   SUBSCRIPTION + "\n", "g" * 36])
def test_existing_id_must_look_like_a_subscription_id(given, make_company, make_request):
    request = with_existing(make_request(envs=["dev"], region="eastus"), dev=given)
    [problem] = problems(expand_request, make_company("azure"), request)
    assert problem.startswith("environments.dev.existing_id: must be a subscription ID")


def test_one_subscription_cannot_be_two_boundaries(make_company, make_request):
    company = make_company("azure")
    requests = {
        "a.yaml": with_existing(make_request(app="a", envs=["dev"], region="eastus"),
                                dev=SUBSCRIPTION),
        "b.yaml": with_existing(make_request(app="b", envs=["prod"], region="eastus"),
                                prod=SUBSCRIPTION.upper())}
    assert problems(check_requests, company, requests) == [
        f"{SUBSCRIPTION}: is the existing_id of a.yaml: environments.dev and "
        "b.yaml: environments.prod; each boundary needs its own subscription"]


def test_one_subscription_twice_in_one_request(make_company, make_request):
    request = with_existing(make_request(region="eastus"), dev=SUBSCRIPTION, prod=SUBSCRIPTION)
    [problem] = problems(expand_request, make_company("azure"), request)
    assert problem.startswith(f"{SUBSCRIPTION}: is the existing_id of environments.dev and ")


@pytest.mark.parametrize("given", ["-" * 36, "a" * 36, SUBSCRIPTION.replace("-", "a"),
                                   "0f8fad5bd-9cb-469f-a165-70867728950e"])
def test_existing_id_has_the_shape_of_a_uuid(given, make_company, make_request):
    request = with_existing(make_request(envs=["dev"], region="eastus"), dev=given)
    [problem] = problems(expand_request, make_company("azure"), request)
    assert problem.startswith("environments.dev.existing_id: must be a subscription ID")


def test_gcp_tags_from_a_request_must_be_labels(make_company, make_request):
    request = make_request(region="us-east1")
    request["cost_center"] = "CC.1"
    assert problems(expand_request, make_company("gcp"), request) == [
        'tags.cost_center: "CC.1" cannot be a gcp label value; use only lower-case letters, '
        "digits, hyphens and underscores, at most 63"]


@pytest.mark.parametrize("cloud,region", [("aws", "us-east-1"), ("azure", "eastus")])
def test_other_clouds_take_any_tag_text(cloud, region, make_company, make_request):
    request = make_request(region=region)
    request["cost_center"] = "CC.1"
    assert expand_request(make_company(cloud), request)


def test_gcp_boundary_tags_are_checked_again(make_company, make_request):
    company = make_company("gcp")
    [b, _] = expand_request(company, make_request(region="us-east1"))
    company["tags"] = {"Team": "a"}
    [problem] = problems(boundary_tags, company, b)
    assert problem.startswith('tags.Team: "Team" cannot be a gcp label name')


@pytest.mark.parametrize("tags,path", [
    ({"Team": "a"}, "tags.Team"), ({"1a": "a"}, "tags.1a"), ({"a" * 64: "a"}, "tags." + "a" * 64),
    ({"team": "A"}, "tags.team"), ({"team": "a b"}, "tags.team"),
    ({"team": "a\n"}, "tags.team"), ({"team": "a" * 64}, "tags.team")])
def test_gcp_company_tags_must_be_labels(tags, path):
    doc = sample("company")
    del doc["org"]["account_email"]
    doc.update(cloud="gcp", tags=tags)
    found = problems(effective_company, doc)
    assert [p.split(":")[0] for p in found] == [path]


def test_labels_at_the_limit_accepted():
    doc = sample("company")
    del doc["org"]["account_email"]
    doc.update(cloud="gcp", tags={"a" * 63: "1" * 63, "empty_is_fine-1": ""})
    assert effective_company(doc)


def test_boundary_carries_the_repository_ids(company, request_doc):
    assert expand_request(company, request_doc)[0].team_repo_ids == {
        "owner": "1234567", "repository": "7654321"}


@pytest.mark.parametrize("ids,path", [
    (None, "team_repo_ids"), ({"owner": "1"}, "team_repo_ids.repository"),
    ({"owner": "1a", "repository": "2"}, "team_repo_ids.owner"),
    ({"owner": "1", "repository": 2}, "team_repo_ids.repository"),
    ({"owner": "1", "repository": "2\n"}, "team_repo_ids.repository"),
    ({"owner": "1", "repository": "2", "x": "3"}, "team_repo_ids.x")])
def test_repository_ids_are_required_digits(ids, path, company, request_doc):
    if ids is None:
        del request_doc["team_repo_ids"]
    else:
        request_doc["team_repo_ids"] = ids
    [problem] = problems(expand_request, company, request_doc)
    assert problem.startswith(f"{path}: ")


def test_owner_group_must_be_a_listed_group(company, request_doc):
    request_doc["owner_group"] = "team-unknown"
    assert problems(expand_request, company, request_doc) == [
        "owner_group: team-unknown is not in iam.groups of the company spec; "
        "add it there or name a listed group"]


def test_owner_group_is_a_friendly_name(company, request_doc):
    request_doc["owner_group"] = "Team Orders"
    [problem] = problems(expand_request, company, request_doc)
    assert problem.startswith("owner_group: must be a group name")


@pytest.mark.parametrize("pattern", ["aws+{boundary}@acme", "aws {boundary}@acme.com",
                                     "{boundary}", "a@b@{boundary}.com"])
def test_filled_account_email_must_be_an_address(pattern, company, make_request):
    company["org"]["account_email"] = pattern
    [problem] = problems(expand_request, company, make_request(envs=["dev"]))
    filled = pattern.replace("{boundary}", "acme-orders-dev")
    assert problem == (f"environments.dev: account email {filled} is not an email address; "
                       "change org.account_email in the company spec")


def test_account_email_at_most_64_characters(company, make_request):
    request = make_request(envs=["dev"])
    company["org"]["account_email"] = "a" * 40 + "{boundary}@acme.com"  # 64 once filled
    assert expand_request(company, request)
    company["org"]["account_email"] = "a" * 41 + "{boundary}@acme.com"
    [problem] = problems(expand_request, company, request)
    assert problem.startswith("environments.dev: account email ")
    assert "65 characters; at most 64" in problem
