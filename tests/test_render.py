import copy
import json
import re
from dataclasses import replace
from datetime import date

import pytest

from cloud_factory.apps import Use
from cloud_factory.boundaries import expand_request, state_bucket_name
from cloud_factory.catalog import CatalogItem
from cloud_factory.errors import SpecError
from cloud_factory.render import (DEPLOY_CLAIMS, render_account, render_app, render_boundary,
                                  render_foundation, to_tf_json)

TODAY = date(2026, 12, 22)
ACCOUNT = {"boundary_id": "acme-orders-dev", "cloud_id": "111122223333",
           "admin_role": "arn:aws:iam::111122223333:role/FactoryAdmin"}
# Text that Terraform would run if it were written as it is.
CODE = '${file("/etc/passwd")}'
WRITTEN = '$${file("/etc/passwd")}'


def strings(node):
    """Every string of a document, map keys included."""
    if isinstance(node, dict):
        return [text for key, value in node.items() for text in [key, *strings(value)]]
    if isinstance(node, list):
        return [text for value in node for text in strings(value)]
    return [node] if isinstance(node, str) else []


def expressions(doc):
    """The strings Terraform would evaluate rather than take as text."""
    return [text for text in strings(doc)
            if re.search(r"[$%]\{", text.replace("$${", "").replace("%%{", ""))]


def problems_of(render, *args):
    with pytest.raises(SpecError) as error:
        render(*args)
    return error.value.problems


def test_only_allowed_blocks(all_rendered):
    for doc in all_rendered:
        assert set(doc) <= {"terraform", "provider", "module", "output"}
        assert doc["terraform"]["required_version"] == ">= 1.11.0"
        assert set(doc["terraform"]) == {"required_version", "backend"}


def test_source_is_pinned(app_tf):
    assert app_tf["module"]["api_postgres"]["source"] == (
        "git::https://example.com/catalog.git//aws/solutions/api-postgres?ref=aws/api-postgres/v1.2.0")


def test_git_address_is_pinned_too(handoff, approved):
    item = replace(approved["aws/api-postgres"], source_url="git@example.com:acme/catalog.git")
    source = render_app(handoff, [Use("api", item, {})])["module"]["api"]["source"]
    assert source == ("git::git@example.com:acme/catalog.git//aws/solutions/api-postgres"
                      "?ref=aws/api-postgres/v1.2.0")


@pytest.mark.parametrize("given,written", [(CODE, WRITTEN),
                                           ("%{ if true }", "%%{ if true }"), ("$5", "$5"),
                                           ("$${a}", "$$${a}")])
def test_text_is_never_an_expression(given, written, render_with):
    assert render_with(note=given)["module"]["api_postgres"]["note"] == written


def test_text_inside_lists_and_keys_is_escaped(render_with):
    note = {"list": [["a", CODE]], "map": {"key": CODE}, CODE: {CODE: 1}}
    assert render_with(note=note)["module"]["api_postgres"]["note"] == {
        "list": [["a", WRITTEN]], "map": {"key": WRITTEN}, WRITTEN: {WRITTEN: 1}}


def test_only_wired_settings_are_references(render_with):
    written = render_with(note={"from": "api.database_host"})["module"]["api_postgres"]["note"]
    assert written == {"from": "api.database_host"}


def test_wiring_becomes_a_reference(trusted_tf):
    assert trusted_tf["module"]["worker"]["database_host"] == "${module.api.database_host}"
    assert expressions(trusted_tf) == ["${module.api.database_host}"]


def test_app_modules_take_their_context_from_the_handoff(handoff, approved):
    doc = render_app(handoff, [Use("api_postgres", approved["aws/api-postgres"],
                                   {"backup_days": 30, "size": None})])
    module = doc["module"]["api_postgres"]
    assert set(module) == {"source", "context", "backup_days", "size"}
    assert module["backup_days"] == 30 and module["size"] is None
    assert module["context"] == {key: handoff[key] for key in
                                 ("boundary", "naming", "tags", "network", "guardrails")}
    assert "output" not in doc


def test_app_root_takes_nothing_from_the_handoff_as_an_expression(handoff, approved):
    handoff["boundary"].update(cloud_id=CODE, region=CODE, app=CODE)
    handoff["naming"]["pattern"] = CODE
    handoff["tags"] = {CODE: CODE}
    handoff["network"] = {"id": CODE, "subnets": [CODE]}
    item = replace(approved["aws/api-postgres"], source_url=CODE)
    doc = render_app(handoff, [Use("api_postgres", item, {})])
    assert expressions(doc) == []
    assert doc["provider"]["aws"]["default_tags"]["tags"] == {WRITTEN: WRITTEN}
    assert doc["module"]["api_postgres"]["source"].startswith(f"git::{WRITTEN}//")


def test_backend_values_are_written_as_they_are(handoff, company, approved):
    # Terraform reads backend settings literally, so an escape would become part of the name.
    # The state schema keeps such text out; this shows the renderer does not rewrite it.
    handoff["state"].update(bucket="a${b}", prefix="c%{d}/", region="e${f}")
    app = render_app(handoff, [])["terraform"]["backend"]["s3"]
    assert (app["bucket"], app["key"], app["region"]) == (
        "a${b}", "c%{d}/terraform.tfstate", "e${f}")
    company["factory_state"].update(bucket="a${b}")
    factory = render_foundation(company, approved, {})["terraform"]["backend"]["s3"]
    assert factory["bucket"] == "a${b}"


def test_factory_roots_escape_every_block(company, boundaries, approved):
    company["tags"] = {CODE: CODE}
    company["org"]["root_id"] = CODE
    company["mirror"]["factory_repo"] = CODE
    company["iam"]["groups"] = {"platform-team": CODE, CODE: CODE}
    approved = {name: replace(item, source_url=CODE) for name, item in approved.items()}
    boundary = replace(boundaries[0], app=CODE, region=CODE, team_repo=CODE,
                       owner_group=CODE, network={"id": CODE, "subnets": [CODE]})
    docs = [render_foundation(company, approved, {}),
            render_account(company, boundary, {boundary.place: CODE}, approved, TODAY),
            render_boundary(company, boundary, {"boundary_id": boundary.id, "cloud_id": CODE,
                                                "admin_role": CODE},
                            approved, TODAY)]
    for doc, name in zip(docs, ("foundation", "account", "boundary")):
        assert expressions(doc) == [output["value"] for key, output in doc["output"].items()
                                    if key != "boundary_id"]
        assert all(re.fullmatch(rf"\$\{{module\.{name}\.\w+\}}", text)
                   for text in expressions(doc))


def test_boundary_id_output_is_plain_text(company, boundaries, approved):
    boundary = replace(boundaries[0], id=CODE)
    docs = [render_account(company, boundary, {boundary.place: "p"}, approved, TODAY),
            render_boundary(company, boundary, {**ACCOUNT, "boundary_id": CODE}, approved,
                            TODAY)]
    assert [doc["output"]["boundary_id"] for doc in docs] == [{"value": WRITTEN}] * 2


@pytest.mark.parametrize("cloud,backend,must_have", [
    ("aws", "s3", {"use_lockfile": True, "encrypt": True}),
    ("azure", "azurerm", {"use_oidc": True, "use_azuread_auth": True}),
    ("gcp", "gcs", {})])
def test_backend_per_cloud(cloud, backend, must_have, render_cloud):
    assert must_have.items() <= render_cloud(cloud)["terraform"]["backend"][backend].items()


def test_app_state_location(render_cloud):
    assert render_cloud("aws")["terraform"]["backend"]["s3"] == {
        "bucket": "acme-orders-dev-tfstate", "key": "apps/terraform.tfstate",
        "region": "us-east-1",
        "encrypt": True, "use_lockfile": True}
    assert render_cloud("azure")["terraform"]["backend"]["azurerm"] == {
        "storage_account_name": state_bucket_name("azure", "acme-orders-dev"),
        "container_name": "tfstate",
        "resource_group_name": "acme-state", "key": "apps/terraform.tfstate",
        "subscription_id": "sub-1", "use_oidc": True, "use_azuread_auth": True}
    assert render_cloud("gcp")["terraform"]["backend"]["gcs"] == {
        "bucket": "acme-orders-dev-tfstate", "prefix": "apps"}


def test_factory_state_location(render_kind):
    assert render_kind("aws", "foundation")["terraform"]["backend"]["s3"]["key"] == (
        "factory/foundation/terraform.tfstate")
    azure = render_kind("azure", "account")["terraform"]["backend"]["azurerm"]
    assert azure["key"] == "factory/boundaries/acme-orders-dev/account/terraform.tfstate"
    assert "subscription_id" not in azure
    assert render_kind("gcp", "boundary")["terraform"]["backend"]["gcs"] == {
        "bucket": "acme-factory-tfstate",
        "prefix": "factory/boundaries/acme-orders-dev/contents"}


def test_provider_is_fixed_to_the_boundary(render_cloud):
    assert render_cloud("aws")["provider"]["aws"]["allowed_account_ids"] == ["111122223333"]
    assert render_cloud("azure")["provider"]["azurerm"]["subscription_id"] == "sub-1"
    assert render_cloud("gcp")["provider"]["google"]["project"] == "acme-orders-dev"


def test_app_providers(render_cloud, handoff):
    assert render_cloud("aws")["provider"] == {"aws": {
        "region": "us-east-1", "allowed_account_ids": ["111122223333"],
        "default_tags": {"tags": render_cloud("aws")["module"]["api_postgres"]["context"]["tags"]}}}
    assert render_cloud("azure")["provider"] == {"azurerm": {
        "features": {}, "use_oidc": True, "storage_use_azuread": True,
        "subscription_id": "sub-1"}}
    google = render_cloud("gcp")["provider"]["google"]
    assert set(google) == {"region", "project", "default_labels"}


def test_boundary_root_signs_in_to_the_new_account(render_kind):
    aws = render_kind("aws", "boundary")["provider"]["aws"]
    assert aws["allowed_account_ids"] == ["111122223333"]
    assert aws["assume_role"]["role_arn"] == "arn:aws:iam::111122223333:role/FactoryAdmin"


@pytest.mark.parametrize("cloud,provider", [("aws", "aws"), ("azure", "azurerm"),
                                            ("gcp", "google")])
def test_roots_before_the_boundary_is_filled_are_not_tied_to_it(cloud, provider, render_kind):
    for name in ("foundation", "account"):
        written = render_kind(cloud, name)["provider"][provider]
        assert not {"allowed_account_ids", "assume_role", "subscription_id",
                    "project"} & set(written)


def test_boundary_without_admin_role_assumes_none(company, boundaries, approved):
    doc = render_boundary(company, boundaries[0], {**ACCOUNT, "admin_role": None}, approved,
                          TODAY)
    assert "assume_role" not in doc["provider"]["aws"]


def test_factory_roots_return_the_contract_outputs(render_kind):
    for name, outputs in (("foundation", ["place_ids"]),
                          ("account", ["cloud_id", "admin_role", "enforced_by"]),
                          ("boundary", ["state", "deploy_identity"])):
        own = {} if name == "foundation" else {"boundary_id": {"value": "acme-orders-dev"}}
        assert render_kind("aws", name)["output"] == {
            **own, **{output: {"value": f"${{module.{name}.{output}}}"} for output in outputs}}


def test_factory_module_inputs(company, boundaries, approved):
    company["networks"] = [{"name": "shared-dev", "env": "dev", "region": "us-east-1",
                            "id": "vpc-0abc", "subnets": ["subnet-0abc"]}]
    dev = replace(boundaries[0], network=company["networks"][0])
    account = render_account(company, dev, {"workloads/nonprod": "ou-1"}, approved,
                             TODAY)["module"]["account"]
    assert account["boundary"] == {
        "id": "acme-orders-dev", "app": "orders", "env": "dev", "region": "us-east-1",
        "place": "workloads/nonprod", "place_id": "ou-1", "existing_id": None,
        "email": "aws+acme-orders-dev@acme.com"}
    assert account["network"] == {"id": "vpc-0abc", "subnets": ["subnet-0abc"]}
    boundary = render_boundary(company, boundaries[1],
                               {**ACCOUNT, "boundary_id": "acme-orders-prod"}, approved,
                               TODAY)["module"]["boundary"]
    assert boundary["network"] is None
    assert boundary["state_bucket"] == "acme-orders-prod-tfstate"
    assert boundary["deploy_subject"] == (
        "repo:acme@1234567/orders@7654321:environment:prod:job_workflow_ref:"
        "acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.2.0"
        ":runner_environment:github-hosted")
    assert boundary["boundary"]["cloud_id"] == "111122223333"


def test_foundation_is_told_no_guardrails_or_access(company, approved):
    company["exceptions"] = [{"guardrail": "public_ip", "value": "allowed", "reason": "test",
                              "boundaries": ["acme-orders-dev"], "expires": "2026-12-22"}]
    module = render_foundation(company, approved, {})["module"]["foundation"]
    assert set(module) == {"source", "company", "starting_point", "org", "hierarchy",
                           "policies", "tags"}
    assert set(module["org"]) == {"root_id", "billing_id"}


def test_expired_exceptions_not_applied_to_a_boundary(company, boundaries, approved):
    company["exceptions"] = [{"guardrail": "public_ip", "value": "allowed", "reason": "test",
                              "boundaries": ["acme-orders-dev"], "expires": "2026-12-22"}]
    for today, value in ((TODAY, "allowed"), (date(2026, 12, 23), "denied")):
        doc = render_boundary(company, boundaries[0], ACCOUNT, approved, today)
        assert doc["module"]["boundary"]["guardrails"]["public_ip"] == value


def test_boundary_state_is_separate_and_never_the_teams(company, boundaries, approved):
    dev, prod = [render_boundary(company, boundary, {**ACCOUNT, "boundary_id": boundary.id},
                                 approved, TODAY)
                 for boundary in boundaries]
    states = [doc["terraform"]["backend"]["s3"] for doc in (dev, prod)]
    assert states[0]["key"] != states[1]["key"]
    for doc, state in zip((dev, prod), states):
        assert state["bucket"] == company["factory_state"]["bucket"]
        assert state["bucket"] != doc["module"]["boundary"]["state_bucket"]


def test_output_is_stable(render_with):
    assert to_tf_json(render_with(note="a")) == to_tf_json(render_with(note="a"))


def test_json_is_sorted_and_indented():
    assert to_tf_json({"b": 1, "a": [2]}) == '{\n  "a": [\n    2\n  ],\n  "b": 1\n}\n'


def test_rendered_roots_share_nothing_with_the_arguments(company, approved):
    before = copy.deepcopy(company)
    doc = render_foundation(company, approved, {})
    doc["module"]["foundation"]["hierarchy"].append("x")
    doc["module"]["foundation"]["org"]["root_id"] = "x"
    assert company == before
    assert json.loads(to_tf_json(doc)) == doc


def test_boundary_place_must_have_an_id(company, boundaries, approved):
    assert problems_of(render_account, company, boundaries[0], {"platform": "ou-1"}, approved,
                       TODAY) == ["place_ids.workloads/nonprod: is required but missing"]


def test_every_missing_value_is_reported_at_once(company, boundaries, approved):
    del company["factory_state"]["region"]
    missing_region = "factory_state.region: is required but missing"
    assert problems_of(render_foundation, company, approved, {}) == [missing_region]
    assert problems_of(render_account, company, boundaries[0], {}, approved, TODAY) == [
        missing_region, "place_ids.workloads/nonprod: is required but missing"]
    assert problems_of(render_boundary, company, boundaries[0], {}, approved, TODAY) == [
        missing_region, "account.boundary_id: is required but missing",
        "account.cloud_id: is required but missing"]


@pytest.mark.parametrize("account,path", [
    ({"cloud_id": ""}, "account.cloud_id"), ({"cloud_id": 5}, "account.cloud_id"),
    ({"cloud_id": "1", "admin_role": ""}, "account.admin_role"),
    ({"cloud_id": "1", "admin_role": ["a"]}, "account.admin_role")])
def test_account_result_must_be_usable(account, path, company, boundaries, approved):
    account = {"boundary_id": boundaries[0].id, **account}
    found = problems_of(render_boundary, company, boundaries[0], account, approved, TODAY)
    assert [problem.split(":")[0] for problem in found] == [path]


def test_account_result_of_another_boundary_rejected(company, boundaries, approved):
    assert problems_of(render_boundary, company, boundaries[1], ACCOUNT, approved, TODAY) == [
        "account.boundary_id: must be acme-orders-prod; these are the outputs of another "
        "boundary's root"]


def _item(name):
    return CatalogItem(
        item=f"azure/{name}", tier="solution", version="1.0.0", path=f"azure/solutions/{name}",
        fits=name, source_url="https://example.com/catalog.git", needs_network=False,
        outputs=(), settings={}, locked={})


def test_azure_state_needs_a_storage_account(make_company, approved):
    company = make_company("azure")
    del company["factory_state"]["storage_account"]
    assert "factory_state.storage_account: is required but missing" in problems_of(
        render_foundation, company, approved, {})


def test_aws_app_state_needs_a_region(handoff, approved):
    del handoff["state"]["region"]
    assert problems_of(render_app, handoff, []) == ["state.region: is required but missing"]


def test_factory_item_must_be_approved(company, approved):
    del approved["aws/foundation"]
    assert problems_of(render_foundation, company, approved, {}) == [
        "catalog.approved.aws/foundation: is required but missing"]


POLICY = {"name": "deny-root", "place": "workloads/prod", "file": "policies/deny-root.json"}


def test_foundation_gets_each_policy_with_its_text(company, approved):
    company["policies"] = [dict(POLICY)]
    doc = render_foundation(company, approved, {"deny-root": '{"a": "${aws:x} %{y}"}'})
    assert doc["module"]["foundation"]["policies"] == [
        {"name": "deny-root", "place": "workloads/prod",
         "document": '{"a": "$${aws:x} %%{y}"}'}]
    assert company["policies"] == [POLICY]


def test_every_policy_needs_its_document_and_no_other(company, approved):
    company["policies"] = [dict(POLICY)]
    del company["factory_state"]["region"]
    assert problems_of(render_foundation, company, approved, {"deny-rot": "{}"}) == [
        "factory_state.region: is required but missing",
        "policy_documents.deny-root: is required but missing",
        "policy_documents.deny-rot: there is no policy of this name"]


def test_account_is_told_the_subscription_to_use(make_company, make_request):
    company = make_company("azure")
    existing = "0f8fad5b-d9cb-469f-a165-70867728950e"
    request = make_request(envs=("dev",), region="eastus")
    request["environments"]["dev"]["existing_id"] = existing
    boundary = expand_request(company, request, today=TODAY)[0]
    approved = {f"azure/{name}": _item(name) for name in ("account", "boundary")}
    account = render_account(company, boundary, {boundary.place: "p"}, approved, TODAY)
    assert account["module"]["account"]["boundary"]["existing_id"] == existing
    contents = render_boundary(company, boundary,
                               {"boundary_id": boundary.id, "cloud_id": existing}, approved,
                               TODAY)
    assert "existing_id" not in contents["module"]["boundary"]["boundary"]


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_no_existing_subscription_is_null(cloud, render_kind):
    boundary = render_kind(cloud, "account")["module"]["account"]["boundary"]
    assert boundary["existing_id"] is None


SUBSCRIPTION = "0f8fad5b-d9cb-469f-a165-70867728950e"


def test_account_must_be_the_supplied_subscription(company, boundaries, approved):
    boundary = replace(boundaries[0], existing_id=SUBSCRIPTION)
    assert problems_of(render_boundary, company, boundary, ACCOUNT, approved, TODAY) == [
        f"account.cloud_id: must be {SUBSCRIPTION}, the subscription the request gave"]
    account = {"boundary_id": boundary.id, "cloud_id": SUBSCRIPTION.upper()}
    assert render_boundary(company, boundary, account, approved, TODAY)


def account_module(company, boundary, approved, today=TODAY):
    return render_account(company, boundary, {boundary.place: "p"}, approved,
                          today)["module"]["account"]


def test_account_access(company, boundaries, approved):
    company["iam"]["groups"] = {name: f"id-{name}" for name in
                                ("platform-team", "team-orders", "a", "b", "c", "d")}
    company["iam"]["trusted"] = [{"group": "d", "boundaries": ["*"]}]
    company["iam"]["extra_access"] = [
        {"group": "b", "role": "billing_reader", "place": "workloads/nonprod"},  # the place
        {"group": "a", "role": "auditor", "place": "workloads"},                 # above it
        {"group": "c", "role": "reader", "place": "workloads/prod"},             # beside it
        {"group": "c", "role": "reader", "place": "workloads/non"},              # not above
        {"group": "c", "role": "reader", "place": "workloads/nonprod/x"},        # below it
        {"group": "platform-team", "role": "reader", "place": "workloads"}]      # repeated
    assert account_module(company, boundaries[0], approved)["access"] == [
        {"group_id": "id-a", "role": "auditor"},
        {"group_id": "id-b", "role": "billing_reader"},
        {"group_id": "id-platform-team", "role": "reader"},
        {"group_id": "id-team-orders", "role": "reader"}]


@pytest.mark.parametrize("value,destination", [
    ("central", "arn:aws:s3:::acme-audit-logs"), ("local", None)])
def test_account_log_destination(value, destination, company, boundaries, approved):
    company["exceptions"] = [{"guardrail": "audit_logs", "value": value, "reason": "test",
                              "boundaries": ["acme-orders-dev"], "expires": "2026-12-22"}]
    module = account_module(company, boundaries[0], approved)
    assert module["log_destination"] == destination
    assert module["guardrails"]["audit_logs"] == value
    assert set(module["org"]) == {"root_id", "billing_id"}


def test_deploy_subject_is_the_same_on_every_cloud(render_kind):
    subjects = {render_kind(cloud, "boundary")["module"]["boundary"]["deploy_subject"]
                for cloud in ("azure", "aws", "gcp")}
    assert subjects == {
        "repo:acme@1234567/orders@7654321:environment:dev:job_workflow_ref:"
        "acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.2.0"
        ":runner_environment:github-hosted"}


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_only_githubs_own_runners_may_deploy(cloud, boundary_root):
    subject = boundary_root(cloud)["module"]["boundary"]["deploy_subject"]
    assert subject.endswith("@refs/tags/v0.2.0:runner_environment:github-hosted")


def test_deploy_subject_holds_the_claims_in_their_order(boundary_root):
    # GitHub writes each claim as name:value, and `context` as the environment.
    parts = boundary_root("aws")["module"]["boundary"]["deploy_subject"].split(":")
    assert parts[::2] == ["environment" if claim == "context" else claim
                          for claim in DEPLOY_CLAIMS]


@pytest.mark.parametrize("cloud,email", [
    ("aws", "aws+acme-orders-dev@acme.com"), ("azure", None), ("gcp", None)])
def test_only_the_account_module_is_told_the_email(cloud, email, render_kind):
    account = render_kind(cloud, "account")["module"]["account"]
    assert account["boundary"]["email"] == email
    assert "account_email" not in account["org"]
    for name in ("foundation", "boundary"):
        assert "email" not in json.dumps(render_kind(cloud, name))


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_boundary_is_told_where_logs_go(cloud, render_kind, make_company):
    module = render_kind(cloud, "boundary")["module"]["boundary"]
    assert module["log_destination"] == make_company(cloud)["org"]["audit_log_destination"]


def test_boundary_with_local_logs_gets_no_destination(company, boundaries, approved):
    company["guardrails"]["audit_logs"] = "local"
    doc = render_boundary(company, boundaries[0], ACCOUNT, approved, TODAY)
    assert doc["module"]["boundary"]["log_destination"] is None


def test_azure_account_root_never_cancels_a_subscription(render_kind):
    provider = render_kind("azure", "account")["provider"]["azurerm"]
    assert provider["features"] == {"subscription": {"prevent_cancellation_on_destroy": True}}


def test_azure_services_are_switched_on_by_the_boundary_root_only(render_kind, render_cloud):
    boundary = render_kind("azure", "boundary")["provider"]["azurerm"]
    services = boundary["resource_providers_to_register"]
    assert {"Microsoft.Storage", "Microsoft.ManagedIdentity", "Microsoft.App",
            "Microsoft.Network"} <= set(services)
    assert services == sorted(set(services))
    for doc in (render_kind("azure", "foundation"), render_kind("azure", "account"),
                render_cloud("azure")):
        assert "resource_providers_to_register" not in doc["provider"]["azurerm"]


@pytest.mark.parametrize("kind", ["foundation", "account", "boundary", "app"])
def test_azure_never_signs_in_to_storage_with_shared_keys(kind, render_kind, render_cloud):
    doc = render_cloud("azure") if kind == "app" else render_kind("azure", kind)
    assert doc["provider"]["azurerm"]["storage_use_azuread"] is True
