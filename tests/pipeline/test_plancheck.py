import copy
import json

import pytest

from cloud_factory.errors import SpecError
from cloud_factory.pipeline.plancheck import guardrail_problems, removals
from conftest import SAMPLES

REQUIRED = ["app", "owner"]
TAGS = {"app": "orders", "owner": "team-orders"}
TAG_ATTRIBUTE = {"aws": "tags_all", "azure": "tags", "gcp": "effective_labels"}
BUCKET = {"aws": "aws_s3_bucket", "azure": "azurerm_storage_account",
          "gcp": "google_storage_bucket"}
SITE = "azurerm_storage_account_static_website"
ACCOUNT = "azurerm_storage_account"
CONTAINER = "azurerm_storage_container"


def plan(name: str) -> dict:
    """A plan that Terraform made. See the README beside it."""
    return json.loads((SAMPLES / "plans" / f"{name}.json").read_text(encoding="utf-8"))


def change(type_, actions, after=None, *, unknown=None, before=None, module="", **more):
    """One entry of `resource_changes`, written by hand in Terraform's form."""
    extra = {"importing": more.pop("importing")} if "importing" in more else {}
    return {"address": f"{module}{type_}.x", "mode": "managed", "type": type_, "name": "x",
            "change": {"actions": actions, "before": before, "after": after,
                       "after_unknown": unknown or {}, "before_sensitive": {},
                       "after_sensitive": {}, **extra}, **more}


def plan_of(*changes) -> dict:
    return {"format_version": "1.2", "terraform_version": "1.17.3",
            "resource_changes": list(changes), "applyable": True, "complete": True,
            "errored": False}


def by_pipeline(**values) -> dict:
    return {name: {"value": value, "enforced_by": "pipeline"} for name, value in values.items()}


def tag_problems(cloud, plan_doc, required=REQUIRED):
    return guardrail_problems(cloud, by_pipeline(required_tags=list(required)), plan_doc)


def storage_problems(plan_doc):
    return guardrail_problems("azure", by_pipeline(public_storage="denied"), plan_doc)


def addresses(problems):
    return [problem.split(": ")[0] for problem in problems]


# --- removals ---

def test_a_real_plan_with_every_kind_of_change():
    assert removals(plan("changes")) == [
        {"address": "random_id.deleted", "actions": ["delete"]},
        {"address": "random_id.forgotten", "actions": ["forget"]},
        {"address": "random_id.new_first", "actions": ["create", "delete"]},
        {"address": "random_id.replaced", "actions": ["delete", "create"]},
    ]  # not the import, the move, the update, or what replaces terraform_data and time_sleep


@pytest.mark.parametrize("actions", [["delete"], ["delete", "create"], ["create", "delete"]])
def test_a_replacement_is_a_removal(actions):
    doc = plan_of(change("aws_db_instance", actions, module="module.data.module.db."))
    assert removals(doc) == [{"address": "module.data.module.db.aws_db_instance.x",
                              "actions": actions}]


@pytest.mark.parametrize("type_", ["terraform_data", "time_sleep"])
@pytest.mark.parametrize("actions", [["delete"], ["delete", "create"], ["forget"]])
def test_terraform_data_and_waits_are_not(type_, actions):
    assert removals(plan_of(change(type_, actions))) == []


@pytest.mark.parametrize("actions", [["forget"], ["create", "forget"]])
def test_forgetting_a_resource_is_a_removal(actions):
    doc = plan_of(change("aws_db_instance", actions))
    assert removals(doc) == [{"address": "aws_db_instance.x", "actions": actions}]


def test_an_old_copy_left_by_a_failed_apply_is_a_removal():
    assert removals(plan("deposed")) == [{"address": "random_id.deposed", "actions": ["delete"]}]


@pytest.mark.parametrize("actions", [["no-op"], ["create"], ["update"], ["read"]])
def test_other_changes_are_not_removals(actions):
    assert removals(plan_of(change("aws_db_instance", actions))) == []


@pytest.mark.parametrize("actions", [["vanish"], ["update", "vanish"]])
def test_an_unknown_action_is_a_removal(actions):
    doc = plan_of(change("aws_db_instance", actions))
    assert removals(doc) == [{"address": "aws_db_instance.x", "actions": actions}]


def test_what_was_deleted_outside_terraform_is_not_a_removal():
    doc = plan_of(change("aws_db_instance", ["create"]))
    doc["resource_drift"] = [change("aws_db_instance", ["delete"])]
    assert removals(doc) == []


def test_removals_are_sorted():
    first, second = change("aws_a", ["forget"]), change("aws_b", ["delete"])
    old = change("aws_a", ["delete"], deposed="299ac3c6")
    expected = [("aws_a.x", ["delete"]), ("aws_a.x", ["forget"]), ("aws_b.x", ["delete"])]
    for doc in (plan_of(first, second, old), plan_of(second, old, first)):
        assert [(entry["address"], entry["actions"]) for entry in removals(doc)] == expected


def test_a_plan_without_changes():
    doc = plan_of()
    assert removals(doc) == [] and tag_problems("aws", doc) == []
    del doc["resource_changes"]
    assert removals(doc) == [] and tag_problems("aws", doc) == []


# --- plans that cannot be trusted ---

def without(key):
    doc = plan_of()
    del doc[key]
    return doc


BAD_PLANS = {
    "errored": plan("errored"),
    "targeted": plan("targeted"),
    "errored only": {**plan_of(), "errored": True},
    "does not say whether it errored": without("errored"),
    "does not say whether it is complete": without("complete"),
    "deferred": {**plan_of(), "deferred_changes": [{"reason": "provider_config_unknown"}]},
    "runs an action": plan("action"),
    "puts an action off": {**plan_of(), "deferred_action_invocations": [{"reason": "unknown"}]},
    "another format": {**plan_of(), "format_version": "2.0"},
    "a state": {"format_version": "1.0", "terraform_version": "1.17.3", "values": {}},
    "not an object": [],
    "changes are not a list": {**plan_of(), "resource_changes": {}},
    "a change is not an object": plan_of("aws_db_instance.x"),
    "a change without actions": plan_of(change("aws_db_instance", [])),
    "actions are not a list": plan_of(change("aws_db_instance", "delete")),
    "a change without an address": plan_of({**change("aws_db_instance", ["create"]),
                                            "address": None}),
}


@pytest.mark.parametrize("doc", BAD_PLANS.values(), ids=BAD_PLANS)
def test_a_plan_marked_errored_or_incomplete_is_refused(doc):
    # Even when no guardrail is left to the pipeline.
    problems = guardrail_problems("aws", by_pipeline(public_ip="allowed"), doc)
    assert problems and all(problem.startswith("plan: ") for problem in problems)
    with pytest.raises(SpecError) as error:
        removals(doc)
    assert error.value.problems == problems
    assert guardrail_problems("azure", by_pipeline(public_storage="denied", public_ip="denied",
                                                   required_tags=REQUIRED), doc) == problems


# --- required_tags ---

def test_every_cloud_reads_its_own_tag_attribute_in_a_real_plan():
    # Each has a resource with all its tags, or without tag support, that passes.
    assert tag_problems("aws", plan("aws"), ["app"]) == [
        "module.data.aws_sqs_queue.late: the required tag app is known only after the apply, so "
        "nothing can check it; give it a value that the plan knows"]
    assert tag_problems("azure", plan("azure"), ["app"]) == [
        "module.data.azurerm_resource_group.late: the required tag app is known only after the "
        "apply, so nothing can check it; give it a value that the plan knows",
        "module.data.azurerm_resource_group.untagged: the required tag app is missing or empty"]
    assert tag_problems("gcp", plan("gcp"), ["app"]) == [
        "google_storage_bucket.late: the required tag app is known only after the apply, so "
        "nothing can check it; give it a value that the plan knows"]


@pytest.mark.parametrize("cloud", TAG_ATTRIBUTE)
def test_every_cloud_reads_its_own_tag_attribute(cloud):
    attribute, type_ = TAG_ATTRIBUTE[cloud], BUCKET[cloud]
    assert tag_problems(cloud, plan_of(change(type_, ["create"], {attribute: TAGS}))) == []
    # What the resource's own block says is not what it gets.
    others = {name: TAGS for name in ("tags", "labels", "terraform_labels") if name != attribute}
    doc = plan_of(change(type_, ["create"], {**others, attribute: {"app": "orders"}}))
    assert tag_problems(cloud, doc) == [f"{type_}.x: the required tag owner is missing or empty"]


@pytest.mark.parametrize("cloud", TAG_ATTRIBUTE)
@pytest.mark.parametrize("tags", [None, {}, {"app": "orders"}, {**TAGS, "owner": ""},
                                  {**TAGS, "owner": " "}, {**TAGS, "owner": None},
                                  {"app": "orders", "Owner": "team-orders"}])
def test_a_missing_or_empty_tag_is_refused(cloud, tags):
    doc = plan_of(change(BUCKET[cloud], ["create"], {TAG_ATTRIBUTE[cloud]: tags}))
    problem, = tag_problems(cloud, doc)
    assert "owner" in problem and problem.endswith("missing or empty")


@pytest.mark.parametrize("cloud", TAG_ATTRIBUTE)
def test_a_tag_only_known_after_apply_is_refused(cloud):
    attribute = TAG_ATTRIBUTE[cloud]
    # All tags: the attribute itself is then not in `after`.
    doc = plan_of(change(BUCKET[cloud], ["create"], {}, unknown={attribute: True}))
    problem, = tag_problems(cloud, doc)
    assert "app, owner are known only after the apply" in problem
    # One tag.
    doc = plan_of(change(BUCKET[cloud], ["create"], {attribute: {"app": "orders"}},
                         unknown={attribute: {"owner": True}}))
    problem, = tag_problems(cloud, doc)
    assert "the required tag owner is known only after the apply" in problem
    # Another tag than a required one.
    doc = plan_of(change(BUCKET[cloud], ["create"], {attribute: TAGS},
                         unknown={attribute: {"run": True}}))
    assert tag_problems(cloud, doc) == []


def test_a_tag_is_missing_in_a_nested_module():
    doc = plan_of(change("aws_s3_bucket", ["create"], {"tags_all": {}},
                         module='module.data["a"].module.store.'))
    assert addresses(tag_problems("aws", doc)) == [
        'module.data["a"].module.store.aws_s3_bucket.x']


@pytest.mark.parametrize("cloud", TAG_ATTRIBUTE)
def test_a_resource_without_tags_support_passes(cloud):
    assert tag_problems(cloud, plan_of(change("x_thing", ["create"], {"name": "x"},
                                              unknown={"id": True}))) == []


@pytest.mark.parametrize("actions", [["create"], ["update"], ["delete", "create"],
                                     ["create", "delete"], ["create", "forget"], ["read"],
                                     ["vanish"]])
def test_tags_are_checked_on_what_is_made_or_changed(actions):
    doc = plan_of(change("aws_s3_bucket", actions, {"tags_all": {}}))
    assert addresses(tag_problems("aws", doc)) == ["aws_s3_bucket.x"]


def test_tags_are_not_checked_on_what_is_left_alone_or_goes_away():
    assert tag_problems("aws", plan_of(
        change("aws_a", ["no-op"], {"tags_all": {}}),
        change("aws_b", ["no-op"], {"tags_all": {}}, previous_address="aws_b.old"),
        change("aws_c", ["delete"], before={"tags_all": {}}),
        change("aws_d", ["forget"], before={"tags_all": {}}))) == []


def test_tags_are_checked_on_an_import_that_changes_nothing():
    doc = plan_of(change("aws_s3_bucket", ["no-op"], {"tags_all": {}}, importing={"id": "b"}))
    assert addresses(tag_problems("aws", doc)) == ["aws_s3_bucket.x"]


def test_a_data_source_needs_no_tags():
    doc = plan_of(change("aws_vpc", ["read"], {}, unknown={"tags_all": True}, mode="data"))
    assert tag_problems("aws", doc) == []


@pytest.mark.parametrize("after, unknown", [(None, {}), ({}, True), ({}, None)])
def test_a_change_that_does_not_say_what_it_becomes_is_refused(after, unknown):
    entry = change("aws_s3_bucket", ["update"], after)
    entry["change"]["after_unknown"] = unknown
    assert addresses(tag_problems("aws", plan_of(entry))) == ["aws_s3_bucket.x"]
    entry["type"] = SITE
    assert addresses(storage_problems(plan_of(entry))) == ["aws_s3_bucket.x"]


def test_no_required_tags_needs_none():
    assert tag_problems("aws", plan_of(change("aws_a", ["create"], {"tags_all": {}})), []) == []


# --- public_storage on azure ---

def test_public_storage_in_a_real_azure_plan():
    assert addresses(storage_problems(plan("azure"))) == [
        "module.data.azurerm_storage_account_static_website.site",
        "module.data.azurerm_storage_container.late",
        "module.data.azurerm_storage_container.open"]


@pytest.mark.parametrize("module", ["", "module.data.module.store."])
@pytest.mark.parametrize("type_, after, unknown", [
    (SITE, {"index_document": "index.html"}, {}),
    (SITE, {}, {"index_document": True}),
    (ACCOUNT, {"allow_nested_items_to_be_public": False,
               "static_website": [{"index_document": "index.html"}]}, {}),
    (ACCOUNT, {"allow_nested_items_to_be_public": False}, {"static_website": True}),
    (ACCOUNT, {"allow_nested_items_to_be_public": False, "static_website": []},
     {"static_website": [{"index_document": True}]}),
    (ACCOUNT, {"allow_nested_items_to_be_public": True}, {}),
    (ACCOUNT, {}, {"allow_nested_items_to_be_public": True}),
    (ACCOUNT, {"allow_nested_items_to_be_public": None}, {}),
    (CONTAINER, {"container_access_type": "blob"}, {}),
    (CONTAINER, {"container_access_type": "container"}, {}),
    (CONTAINER, {}, {"container_access_type": True}),
    (CONTAINER, {"container_access_type": None}, {}),
])
def test_a_static_website_is_refused_on_azure(type_, after, unknown, module):
    # Also when it is there already: the exception that allowed it may have expired.
    for actions in (["create"], ["update"], ["no-op"], ["delete", "create"], ["vanish"]):
        doc = plan_of(change(type_, actions, after, unknown=unknown, module=module))
        assert addresses(storage_problems(doc)) == [f"{module}{type_}.x"]


def test_private_storage_passes_on_azure():
    assert storage_problems(plan_of(
        change(ACCOUNT, ["create"], {"allow_nested_items_to_be_public": False}),
        change(ACCOUNT, ["create"], {"allow_nested_items_to_be_public": False,
                                     "static_website": []}, unknown={"static_website": []}),
        change(CONTAINER, ["update"], {"container_access_type": "private"}),
        change(ACCOUNT, ["read"], {}, unknown={"allow_nested_items_to_be_public": True},
               mode="data"))) == []


def test_taking_a_public_site_away_passes_and_forgetting_it_does_not():
    before = {"container_access_type": "blob", "allow_nested_items_to_be_public": True}
    for type_ in (SITE, ACCOUNT, CONTAINER):
        assert storage_problems(plan_of(change(type_, ["delete"], before=before))) == []
        for actions, after in ((["forget"], None),
                               (["create", "forget"], {"container_access_type": "private",
                                                       "allow_nested_items_to_be_public": False})):
            doc = plan_of(change(type_, actions, after, before=before))
            assert addresses(storage_problems(doc)) == [f"{type_}.x"]


# --- the other guardrails ---

RESTRICTING = {"allowed_regions": ["eastus"], "public_ip": "denied", "identity_keys": "denied",
               "encryption_at_rest": "required", "audit_logs": "central", "new_one": "allowed"}


@pytest.mark.parametrize("cloud", TAG_ATTRIBUTE)
@pytest.mark.parametrize("name", RESTRICTING)
def test_a_restricting_guardrail_that_nothing_checks_is_refused(cloud, name):
    problem, = guardrail_problems(cloud, by_pipeline(**{name: RESTRICTING[name]}), plan_of())
    assert problem.startswith(f"guardrails.{name}: ") and "nothing checks this guardrail" in problem


@pytest.mark.parametrize("cloud", ["aws", "gcp"])
def test_public_storage_is_checked_on_azure_only(cloud):
    problem, = guardrail_problems(cloud, by_pipeline(public_storage="denied"), plan_of())
    assert problem.startswith("guardrails.public_storage: ")


def test_required_tags_on_an_unknown_cloud_are_refused():
    problem, = tag_problems("oracle", plan_of())
    assert problem.startswith("guardrails.required_tags: ")


def test_an_allowed_guardrail_is_not_checked():
    allowed = by_pipeline(public_ip="allowed", public_storage="allowed", identity_keys="allowed",
                          encryption_at_rest="optional", audit_logs="local", required_tags=[])
    assert guardrail_problems("azure", allowed, plan("azure")) == []


def test_a_guardrail_the_cloud_enforces_is_not_checked():
    by_cloud = {name: {**entry, "enforced_by": "cloud"} for name, entry in
                by_pipeline(**RESTRICTING, public_storage="denied",
                            required_tags=REQUIRED).items()}
    assert guardrail_problems("azure", by_cloud, plan("azure")) == []


def test_every_guardrail_is_checked():
    problems = guardrail_problems("azure", by_pipeline(
        public_ip="denied", public_storage="denied", required_tags=REQUIRED), plan("azure"))
    assert len(problems) == 1 + 3 + 2


def test_problems_name_the_address_and_never_a_value():
    secret = "s3cret-value"
    doc = plan_of(change("azurerm_resource_group", ["update"],
                         {"tags": {"app": secret, "owner": ""}, "name": secret},
                         before={"tags": {"app": secret, "owner": secret}}),
                  change(CONTAINER, ["create"], {"container_access_type": secret}),
                  change(SITE, ["create"], {"index_document": secret}))
    for entry in doc["resource_changes"]:
        entry["change"]["after_sensitive"] = {"tags": True, "container_access_type": True}
    unchanged = copy.deepcopy(doc)
    problems = guardrail_problems("azure", by_pipeline(public_storage="denied",
                                                       required_tags=REQUIRED), doc)
    assert sorted(addresses(problems)) == [
        "azurerm_resource_group.x", f"{SITE}.x", f"{CONTAINER}.x"]
    assert secret not in "\n".join(problems)
    assert doc == unchanged
