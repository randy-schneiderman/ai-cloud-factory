"""The second approval. The tests with a state need the real Terraform, named by TERRAFORM."""
import copy
import json
import os
from pathlib import Path

import pytest

from cloud_factory.documents import load_yaml, parse_yaml
from cloud_factory.errors import SpecError
from cloud_factory.pipeline.approvals import approval_file, needs_approval
from cloud_factory.pipeline.terraform import Plan, Terraform
from cloud_factory.schemas import validate

ROOT = "acme-orders-dev/boundary"
LINEAGE = "bd262005-1105-612b-b787-eaa925ba9c16"
LOCK = "module.boundary.azurerm_management_lock.factory"
ROLE = "module.boundary.azurerm_role_definition.deployer"
SAMPLE = f"""\
schema: approvals/v1
approve:
  - root: {ROOT}
    lineage: {LINEAGE}
    serial: 14
    removals:
      - {{ address: {LOCK}, actions: [delete, create] }}
"""


def plan_of(*removed, lineage=LINEAGE, serial=14, **more):
    """A plan with these changes, each an address and its actions."""
    changes = [{"address": address, "type": "made_up", "change": {"actions": actions}}
               for address, actions in removed]
    doc = {"format_version": "1.2", "resource_changes": changes, "complete": True,
           "errored": False, **more}
    return Plan(Path("unused"), Path("unused"), doc, lineage, serial)


REPLACED = (LOCK, ["delete", "create"])
DELETED = (ROLE, ["delete"])


def read(text):
    """The file as a job reads it."""
    doc = parse_yaml(text)
    validate(doc, "approvals")
    return doc


def approved(plan, root=ROOT):
    """The file that approves this plan, after a trip through its text."""
    return read(approval_file([needs_approval(root, plan, None)]))


# --- what counts ---

def test_a_plan_without_removals_needs_none():
    assert needs_approval(ROOT, plan_of(), None) is None
    assert needs_approval(ROOT, plan_of((LOCK, ["create"]), (ROLE, ["update"])), None) is None


def test_a_plan_with_removals_gives_the_entry_to_approve():
    assert needs_approval(ROOT, plan_of(REPLACED, (ROLE, ["update"])), None) == {
        "root": ROOT, "lineage": LINEAGE, "serial": 14,
        "removals": [{"address": LOCK, "actions": ["delete", "create"]}]}


def test_an_equal_entry_approves():
    assert needs_approval(ROOT, plan_of(REPLACED), read(SAMPLE)) is None


def test_an_entry_among_others_approves():
    others = [needs_approval(root, plan_of(DELETED), None)
              for root in ("foundation", ROOT, "acme-orders-dev/account")]
    doc = read(approval_file([*others, needs_approval(ROOT, plan_of(REPLACED), None)]))
    assert needs_approval(ROOT, plan_of(REPLACED), doc) is None


def test_the_order_of_the_list_does_not_matter():
    doc = approved(plan_of(REPLACED, DELETED))
    doc["approve"][0]["removals"].reverse()
    assert needs_approval(ROOT, plan_of(REPLACED, DELETED), doc) is None


def test_one_more_removal_is_not_approved():
    plan = plan_of(REPLACED, DELETED)
    entry = needs_approval(ROOT, plan, approved(plan_of(REPLACED)))
    assert [removal["address"] for removal in entry["removals"]] == [LOCK, ROLE]


def test_one_removal_less_is_not_approved():
    assert needs_approval(ROOT, plan_of(REPLACED), approved(plan_of(REPLACED, DELETED)))


def test_two_entries_do_not_add_up():
    doc = read(approval_file([needs_approval(ROOT, plan_of(removed), None)
                              for removed in (REPLACED, DELETED)]))
    assert needs_approval(ROOT, plan_of(REPLACED, DELETED), doc)


def test_the_same_address_twice_is_not_the_same_as_once():
    once, twice = plan_of(DELETED), plan_of(DELETED, DELETED)
    assert needs_approval(ROOT, twice, approved(once))
    assert needs_approval(ROOT, once, approved(twice))
    assert needs_approval(ROOT, twice, approved(twice)) is None
    # As long and with the same addresses, but another one is repeated.
    assert needs_approval(ROOT, plan_of(REPLACED, DELETED, DELETED),
                          approved(plan_of(REPLACED, REPLACED, DELETED)))


@pytest.mark.parametrize("actions", [["delete"], ["create", "delete"], ["forget"]])
def test_other_actions_on_the_same_address_are_not_approved(actions):
    assert needs_approval(ROOT, plan_of((LOCK, actions)), read(SAMPLE))


@pytest.mark.parametrize("root", ["foundation", "acme-orders-dev/account",
                                  "acme-orders-prod/boundary"])
def test_another_roots_entry_does_not_count(root):
    assert needs_approval(root, plan_of(REPLACED), read(SAMPLE))["root"] == root


def test_an_entry_from_another_state_does_not_count():
    other = "00000000-1105-612b-b787-eaa925ba9c16"
    assert needs_approval(ROOT, plan_of(REPLACED, lineage=other), read(SAMPLE))


@pytest.mark.parametrize("serial", [0, 13, 15, 16, 140])
def test_an_entry_for_another_serial_does_not_count(serial):
    assert needs_approval(ROOT, plan_of(REPLACED, serial=serial), read(SAMPLE))


@pytest.mark.parametrize("written,serial", [(True, 1), (False, 0), (14.0, 14), ("14", 14)])
def test_a_serial_that_is_not_a_whole_number_never_counts(written, serial):
    doc = parse_yaml(SAMPLE)
    doc["approve"][0]["serial"] = written
    # Not even in a file that nobody checked.
    assert needs_approval(ROOT, plan_of(REPLACED, serial=serial), doc)
    with pytest.raises(SpecError, match=r"approve\[0\]\.serial: "):
        validate(doc, "approvals")


def test_a_plan_from_an_empty_state_is_never_approved():
    plan = plan_of(REPLACED, lineage="", serial=0)
    entry = needs_approval(ROOT, plan, None)
    assert needs_approval(ROOT, plan, {"schema": "approvals/v1", "approve": [entry]}) == entry
    with pytest.raises(SpecError, match=r"approve\[0\]\.lineage: .*empty state"):
        approval_file([entry])


@pytest.mark.parametrize("flaw", [{"errored": True}, {"complete": False}])
def test_a_plan_that_is_not_whole_is_refused(flaw):
    with pytest.raises(SpecError, match="plan: "):
        needs_approval(ROOT, plan_of(**flaw), read(SAMPLE))


# --- the file ---

def test_the_file_is_written_as_in_the_contract():
    assert approval_file([needs_approval(ROOT, plan_of(REPLACED), None)]) == SAMPLE


HARD = ['m.x["a"]', "m.x[\"it's\"]", 'm.x["a: b"]', 'm.x["{a, b}"]', 'm.x["[c]"]', 'm.x["# d"]',
        'm.x["\\"q\\""]', 'm.x["a\\nb"]', 'm.x["$${e}"]', "m.x[0]", 'm.x["é"]', 'm.x["\u202e"]',
        'm.x["\U0001f512"]', 'm.x["&id *id"]', 'm.x["%"]', f'm.x["{"long " * 60}"]']


def test_the_file_reads_back_as_it_was_written():
    actions = ["delete", "create"]  # one list for all, which YAML could write as an alias
    plan = plan_of(*[(address, actions) for address in HARD], (HARD[0], ["delete"]))
    entry = needs_approval(ROOT, plan, None)
    text = approval_file([entry])
    assert read(text) == {"schema": "approvals/v1", "approve": [entry]}
    assert needs_approval(ROOT, plan, read(text)) is None
    lines = text.splitlines()
    assert len(lines) == 6 + len(HARD) + 1
    assert all(line.startswith("      - { address: ") and line.endswith("] }")
               for line in lines[6:])


def test_the_file_hides_no_character_from_its_reader():
    text = approval_file([needs_approval(ROOT, plan_of(*[(a, ["delete"]) for a in HARD]), None)])
    assert text.isascii()


def test_text_that_yaml_would_read_as_something_else_is_quoted():
    entry = needs_approval(ROOT, plan_of(("null", ["no"]), lineage="1234"), None)
    assert read(approval_file([entry]))["approve"] == [entry]


def test_the_order_of_the_file_is_stable():
    entries = [needs_approval(root, plan_of(REPLACED, DELETED, (LOCK, ["delete"])), None)
               for root in ("foundation", "b/account", "a/boundary", "a/account")]
    shuffled = copy.deepcopy(entries[::-1])
    for entry in shuffled:
        entry["removals"].reverse()
    before = copy.deepcopy(shuffled)
    text = approval_file(entries)
    assert approval_file(shuffled) == text
    assert shuffled == before
    assert [entry["root"] for entry in read(text)["approve"]] == [
        "a/account", "a/boundary", "b/account", "foundation"]


# --- the schema ---

def _set(name, value):
    def edit(doc):
        doc["approve"][0][name] = value
    return edit


def _drop(name):
    return lambda doc: doc["approve"][0].pop(name)


@pytest.mark.parametrize("edit,where", [
    (lambda doc: doc.update(schema="approvals/v2"), "schema"),
    (lambda doc: doc.pop("schema"), "schema"),
    (lambda doc: doc.update(approve=None), "approve"),
    (lambda doc: doc.update(approve=[]), "approve"),
    (lambda doc: doc.update(all=True), "all"),
    *[(_drop(name), f"approve[0].{name}") for name in ("root", "lineage", "serial", "removals")],
    (_set("until", "2027-01-01"), "approve[0].until"),
    *[(_set("root", root), "approve[0].root") for root in (
        "", "*", "boundary", "acme/app", "acme/x/boundary", "../boundary", "foundation\n",
        "acme/foundation")],
    *[(_set("lineage", lineage), "approve[0].lineage") for lineage in ("", " ", None, 14)],
    *[(_set("serial", serial), "approve[0].serial") for serial in (-1, None, "14", True, 14.0)],
    (_set("removals", []), "approve[0].removals"),
    (_set("removals", [LOCK]), "approve[0].removals[0]"),
    (_set("removals", [{"address": LOCK}]), "approve[0].removals[0].actions"),
    (_set("removals", [{"actions": ["delete"]}]), "approve[0].removals[0].address"),
    (_set("removals", [{"address": "", "actions": ["delete"]}]), "approve[0].removals[0].address"),
    (_set("removals", [{"address": LOCK, "actions": []}]), "approve[0].removals[0].actions"),
    (_set("removals", [{"address": LOCK, "actions": ["delete"], "why": "old"}]),
     "approve[0].removals[0].why"),
])
def test_a_file_that_does_not_fit_the_schema_is_refused(edit, where):
    doc = parse_yaml(SAMPLE)
    edit(doc)
    with pytest.raises(SpecError) as error:
        validate(doc, "approvals")
    assert [problem.split(": ")[0] for problem in error.value.problems] == [where]


def test_a_file_that_states_something_twice_is_refused(tmp_path):
    path = tmp_path / "approvals.yaml"
    path.write_text(SAMPLE.replace("    serial: 14\n", "    serial: 13\n    serial: 14\n"))
    with pytest.raises(SpecError, match="serial: appears twice"):
        load_yaml(path)


# --- with real Terraform ---

@pytest.fixture
def terraform():
    path = os.environ.get("TERRAFORM")
    if not path:
        pytest.skip("TERRAFORM is not set")
    return Terraform(path, "aws", {})


def root(folder, resource, **more):
    """A root whose state is in `folder`, so that it lasts from one run to the next."""
    return json.dumps({"terraform": {"backend": {"local": {
        "path": str(folder / "terraform.tfstate")}}}, "resource": resource, **more})


def pet(version, **more):
    """A name that is replaced when `version` changes."""
    return {"keepers": {"version": version}, **more}


def test_after_the_apply_the_entry_no_longer_counts(terraform, tmp_path):
    def plan(version):
        return terraform.plan(root(tmp_path, {"random_pet": {"p": pet(version)}}))

    terraform.apply(plan("1"))
    second = plan("2")
    doc = approved(second)
    assert needs_approval(ROOT, second, doc) is None
    assert needs_approval(ROOT, plan("2"), doc) is None  # planned again, still not applied
    terraform.apply(second)
    third = plan("1")
    entry = needs_approval(ROOT, third, doc)
    # Only the serial tells the two apart.
    assert entry == {**doc["approve"][0], "serial": third.serial}
    assert third.serial > second.serial


def test_what_a_failed_apply_left_needs_a_new_approval(terraform, tmp_path):
    late = {"create_before_destroy": True}
    terraform.apply(terraform.plan(root(tmp_path, {"random_pet": {"p": pet("1", lifecycle=late)}})))
    # `first` is made, then `stop` fails, so `p` is never reached.
    text = root(tmp_path, {
        "random_pet": {"first": {}, "p": pet("2", lifecycle=late,
                                               depends_on=["terraform_data.stop"])},
        "terraform_data": {"stop": {"depends_on": ["random_pet.first"], "provisioner": [
            {"local-exec": {"command": "exit 1"}}]}}})
    plan = terraform.plan(text)
    doc = approved(plan)
    assert needs_approval(ROOT, plan, doc) is None
    with pytest.raises(SpecError, match="terraform apply"):
        terraform.apply(plan)
    left = terraform.plan(text)
    entry = needs_approval(ROOT, left, doc)
    assert entry == {**doc["approve"][0], "serial": left.serial}
    assert left.serial > plan.serial


def test_a_replacement_on_an_empty_state_cannot_be_approved(terraform, tmp_path):
    # An import can replace what it brings in: here 4 bytes with 8, before there is any state.
    plan = terraform.plan(root(tmp_path, {"random_id": {"i": {"byte_length": 8}}},
                               **{"import": [{"to": "random_id.i", "id": "p-9hUg"}]}))
    entry = needs_approval(ROOT, plan, None)
    assert (entry["lineage"], entry["serial"]) == ("", 0)
    assert needs_approval(ROOT, plan, {"schema": "approvals/v1", "approve": [entry]}) == entry


def test_real_addresses_with_hard_keys_are_approved_through_the_file(terraform, tmp_path):
    keys = ["it's", 'a "b"', "c: {d}", "[e], f", "# g", "h\ni", "é", "\u202e", "%", "\\"]

    def plan(version):
        return terraform.plan(root(tmp_path, {"random_pet": {"p": {
            "for_each": {key: version for key in keys}, "keepers": {"v": "${each.value}"}}}}))

    terraform.apply(plan("1"))
    second = plan("2")
    text = approval_file([needs_approval(ROOT, second, None)])
    assert len(text.splitlines()) == 6 + len(keys)
    assert needs_approval(ROOT, second, read(text)) is None
