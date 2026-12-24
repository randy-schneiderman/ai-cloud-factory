import json
from importlib import resources

import pytest

from cloud_factory.documents import load_yaml, parse_yaml
from cloud_factory.errors import SpecError
from cloud_factory.schemas import validate, value_problems

from conftest import SAMPLES, sample


def problems(doc, kind):
    with pytest.raises(SpecError) as error:
        validate(doc, kind)
    return error.value.problems


@pytest.mark.parametrize("kind", ["company", "request", "handoff", "app", "catalog-item"])
def test_valid_sample_passes(kind):
    validate(load_yaml(SAMPLES / "valid" / f"{kind}.yaml"), kind)


def test_valid_effective_sample_passes(effective_doc):
    validate(effective_doc, "effective")


def test_number_where_text_needed_says_to_quote(request_doc):
    request_doc["cost_center"] = 83
    with pytest.raises(SpecError, match='cost_center: .*put it in quotes'):
        validate(request_doc, "request")


def test_unquoted_leading_zero_is_rejected(request_doc):
    request_doc["cost_center"] = parse_yaml("c: 0123")["c"]
    assert problems(request_doc, "request") == [
        "cost_center: was read as a number (83), not as text; put it in quotes"]


def test_unquoted_date_works(effective_doc):
    effective_doc["exceptions"][0]["expires"] = parse_yaml("d: 2027-01-31")["d"]
    validate(effective_doc, "effective")


@pytest.mark.parametrize("kind", ["company", "effective"])
def test_impossible_date_rejected(effective_doc, kind):
    effective_doc["exceptions"][0]["expires"] = "2027-13-45"
    assert problems(effective_doc, kind) == [
        "exceptions[0].expires: must be a real date written as YYYY-MM-DD"]


def test_every_problem_is_reported(request_doc):
    del request_doc["app"]; request_doc["colour"] = "red"
    with pytest.raises(SpecError) as e:
        validate(request_doc, "request")
    assert sorted(e.value.problems) == [
        "app: is required but missing",
        "colour: is not a known setting; check the spelling or remove it"]


def test_trailing_newline_does_not_match_a_pattern(request_doc):
    request_doc["app"] = "orders\n"
    assert problems(request_doc, "request")[0].startswith("app: must start with")


@pytest.mark.parametrize("app", ["a", "a-b", "a1"])
def test_short_app_names_allowed(request_doc, app):
    request_doc["app"] = app
    validate(request_doc, "request")


def test_bad_environment_name_is_located(request_doc):
    request_doc["environments"]["Dev"] = {"place": "workloads/nonprod"}
    assert problems(request_doc, "request")[0].startswith("environments.Dev: ")


def test_app_cannot_state_a_version(app_doc):
    app_doc["use"][0]["version"] = "1.0.0"
    with pytest.raises(SpecError, match=r"use\[0\]"):
        validate(app_doc, "app")


def test_solution_needs_a_reason(app_doc):
    app_doc["use"] = [{"solution": "aws/api-postgres"}]
    with pytest.raises(SpecError, match="no_blueprint_fits"):
        validate(app_doc, "app")


@pytest.mark.parametrize("entry,expected", [
    ({}, "use[0]: needs either `blueprint` or `solution`"),
    ({"blueprint": "aws/a", "solution": "aws/b", "no_blueprint_fits": "x"},
     "use[0].solution: cannot be combined with `blueprint`; use one entry for each"),
    ({"blueprint": "aws/a", "no_blueprint_fits": "x"},
     "use[0].no_blueprint_fits: only belongs with `solution`"),
    ({"solution": "aws/b", "no_blueprint_fits": "  "},
     "use[0].no_blueprint_fits: must say why no blueprint fits"),
])
def test_each_entry_is_one_blueprint_or_solution(app_doc, entry, expected):
    app_doc["use"] = [entry]
    assert expected in problems(app_doc, "app")


def test_use_cannot_be_empty(app_doc):
    app_doc["use"] = []
    assert problems(app_doc, "app") == ["use: must list at least one entry"]


def test_existing_org_needs_parent(effective_doc):
    effective_doc["starting_point"] = "existing"; effective_doc["org"].pop("parent_id", None)
    with pytest.raises(SpecError, match="parent_id"):
        validate(effective_doc, "effective")


def test_partial_maps_allowed_only_in_the_companys_file():
    doc = {"schema": "company/v1", "factory_version": "0.1.0", "company": "acme", "cloud": "gcp",
           "guardrails": {"public_ip": "allowed"},
           "catalog": {"approved": {"gcp/vm-backup": False, "gcp/api-postgres": {"version": "1.0.0"}}}}
    validate(doc, "company")
    found = problems(doc, "effective")
    assert "guardrails.allowed_regions: is required but missing" in found
    assert "org: is required but missing" in found


def test_only_false_unapproves_an_item(company_doc):
    company_doc["catalog"]["approved"] = {"aws/vm-backup": True}
    assert problems(company_doc, "company")[0].startswith("catalog.approved.aws/vm-backup: ")


def test_false_is_not_an_item_in_effective_settings(effective_doc):
    effective_doc["catalog"]["approved"]["aws/vm-backup"] = False
    assert problems(effective_doc, "effective")[0].startswith("catalog.approved.aws/vm-backup: ")


def test_entries_inside_lists_stay_complete(company_doc):
    company_doc["networks"] = [{"name": "n"}]
    assert "networks[0].id: is required but missing" in problems(company_doc, "company")


@pytest.mark.parametrize("field", ["schema", "factory_version", "company", "cloud"])
def test_companys_file_needs_the_basics(company_doc, field):
    del company_doc[field]
    assert problems(company_doc, "company") == [f"{field}: is required but missing"]


@pytest.mark.parametrize("kind", ["company", "effective"])
@pytest.mark.parametrize("path", [
    (), ("org",), ("mirror",), ("factory_state",), ("iam",), ("iam", "trusted", 0),
    ("iam", "extra_access", 0), ("guardrails",), ("policies", 0), ("exceptions", 0), ("naming",),
    ("networks", 0), ("catalog",), ("catalog", "sources", 0),
    ("catalog", "approved", "aws/api-postgres"), ("platform_team",), ("platform_team", "work_items")])
def test_company_rejects_unknown_keys_everywhere(effective_doc, kind, path):
    target = effective_doc
    for step in path:
        target = target[step]
    target["surprise"] = "x"
    found = problems(effective_doc, kind)
    assert len(found) == 1 and "surprise: is not a known setting" in found[0]


@pytest.mark.parametrize("path", [
    (), ("boundary",), ("state",), ("identity",), ("guardrails",), ("guardrails", "public_ip"),
    ("naming",), ("network",), ("permissions",), ("catalog", 0), ("platform_team",)])
def test_handoff_rejects_unknown_keys_everywhere(handoff_doc, path):
    target = handoff_doc
    for step in path:
        target = target[step]
    target["surprise"] = "x"
    assert any("surprise: is not a known setting" in p for p in problems(handoff_doc, "handoff"))


@pytest.mark.parametrize("field", ["permissions", "platform_team", "network"])
def test_handoff_is_complete(handoff_doc, field):
    del handoff_doc[field]
    assert problems(handoff_doc, "handoff") == [f"{field}: is required but missing"]


@pytest.mark.parametrize("field", ["notes", "outputs"])
def test_handoff_catalog_entry_is_complete(handoff_doc, field):
    del handoff_doc["catalog"][0][field]
    assert problems(handoff_doc, "handoff") == [f"catalog[0].{field}: is required but missing"]


def test_handoff_network_may_be_null(handoff_doc):
    handoff_doc["network"] = None
    validate(handoff_doc, "handoff")


def test_word_read_as_true_or_false_lists_the_choices(effective_doc):
    effective_doc["guardrails"]["public_ip"] = parse_yaml("v: no")["v"]
    assert problems(effective_doc, "effective") == [
        "guardrails.public_ip: must be one of: denied, allowed"]


def test_empty_value_is_explained(request_doc):
    request_doc["owner_group"] = None
    assert problems(request_doc, "request") == ["owner_group: is empty; give it a value or remove the line"]


def test_item_settings_must_be_a_json_schema(catalog_item_doc):
    catalog_item_doc["settings"] = {"type": "wibble"}
    assert problems(catalog_item_doc, "catalog-item")[0].startswith("settings.type: ")


def test_not_a_map_is_a_spec_error():
    assert problems(["a"], "app") == ["spec: must be a set of named settings"]


def test_unknown_kind_is_a_programming_error():
    with pytest.raises(ValueError):
        validate(sample("app"), "nonsense")


@pytest.mark.parametrize("schema, value, message", [
    ({"minLength": 3}, "a", "'a' is too short"),
    ({"minItems": 2}, [1], "[1] is too short"),
    ({"pattern": r"^a\$"}, "a$", None),
    ({"pattern": r"^a\\$"}, "a\\\n", "does not match"),
])
def test_value_problems_for_a_schema_of_its_own(schema, value, message):
    found = value_problems(value, schema, ["use", 0])
    if message is None:
        assert found == []
    else:
        assert len(found) == 1 and found[0].startswith("use[0]: ") and message in found[0]


# Where each kind of document keeps the location of a Terraform state.
STATE_KEYS = {"company": "factory_state", "effective": "factory_state", "handoff": "state"}


def state_of(kind, **values):
    doc = sample(kind)
    doc[STATE_KEYS[kind]].update(values)
    return doc


@pytest.mark.parametrize("kind", STATE_KEYS)
@pytest.mark.parametrize("field,value", [
    ("bucket", "acme.tf_state-1"), ("prefix", ""), ("prefix", "apps/"),
    ("prefix", "Team.a/x_1-/"),
    ("storage_account", "abc"), ("storage_account", "a" * 24), ("region", "us-east-1"),
    ("resource_group", "Acme_(state).rg-1")])
def test_usable_state_location_is_accepted(kind, field, value):
    validate(state_of(kind, **{field: value}), kind)


@pytest.mark.parametrize("kind", STATE_KEYS)
@pytest.mark.parametrize("field,value", [
    ("bucket", "Acme"), ("bucket", "-acme"), ("bucket", "a${b}"), ("bucket", "a\n"),
    ("bucket", ""),
    ("prefix", "apps"), ("prefix", "/"), ("prefix", "/apps/"), ("prefix", "a//"),
    ("prefix", "../"), ("prefix", "a%{b}/"), ("prefix", "apps/\n"),
    ("storage_account", "ab"), ("storage_account", "a" * 25), ("storage_account", "Abc"),
    ("storage_account", "a-bc"), ("region", "US East"), ("region", "${x}"),
    ("resource_group", "a b"), ("resource_group", "${x}")])
def test_unusable_state_location_is_rejected(kind, field, value):
    found = problems(state_of(kind, **{field: value}), kind)
    assert [problem.split(":")[0] for problem in found] == [f"{STATE_KEYS[kind]}.{field}"]


def test_company_and_handoff_describe_state_the_same_way():
    schemas = resources.files("cloud_factory").joinpath("data", "schemas")
    company, handoff = [json.loads(schemas.joinpath(f"{name}.v1.json").read_text())
                        for name in ("company", "handoff")]
    assert company["$defs"]["state"] == handoff["$defs"]["state"]
