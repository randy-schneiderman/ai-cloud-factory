import copy
import json
from importlib import resources
from pathlib import Path

import pytest

from cloud_factory.company import effective_company, load_defaults
from cloud_factory.documents import load_yaml
from cloud_factory.errors import SpecError
from cloud_factory.interview import company_from_answers, summary

REPO = Path(__file__).parent.parent
ANSWERS = Path(__file__).parent / "samples" / "answers"
SAMPLES = ["azure-new", "azure-existing", "aws-new", "aws-existing", "gcp-new", "gcp-existing"]
QUESTIONS = load_yaml(REPO / "src" / "cloud_factory" / "data" / "questions.yaml")["questions"]
SCHEMA = json.loads(resources.files("cloud_factory").joinpath(
    "data", "schemas", "company.v1.json").read_text(encoding="utf-8"))
# Set by the factory itself, never asked.
NOT_ASKED = {"schema", "factory_version"}


@pytest.fixture
def questions():
    return copy.deepcopy(QUESTIONS)


@pytest.fixture
def answers():
    def read(name):
        return load_yaml(ANSWERS / f"{name}.yaml")
    return read


@pytest.fixture
def existing_spec(company_doc):
    return company_doc


def problems(questions, given, existing=None):
    with pytest.raises(SpecError) as error:
        company_from_answers(questions, given, existing)
    return error.value.problems


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_answers_give_a_valid_company(name, questions, answers):
    spec = company_from_answers(questions, answers(name))
    effective_company(spec)
    assert (spec["schema"], spec["factory_version"]) == ("company/v1", "0.1.0")


@pytest.mark.parametrize("name", SAMPLES)
def test_every_answer_reaches_the_company(name, questions, answers):
    given = answers(name)
    effective = effective_company(company_from_answers(questions, given))
    for question in questions:
        if question["id"] not in given or question["id"] == "approved":
            continue
        node = effective
        for key in question["writes"].split("."):
            node = node[key]
        assert node == given[question["id"]], question["id"]


def test_answers_equal_to_the_default_are_not_written(questions, answers):
    given = answers("aws-new")
    defaults = load_defaults("aws")
    given.update(public_ip="denied", starting_point="new", hierarchy=defaults["hierarchy"],
                 trusted=[], approved=defaults["catalog"]["approved"], tags={},
                 required_tags=defaults["guardrails"]["required_tags"])
    spec = company_from_answers(questions, given)
    assert "public_ip" not in json.dumps(spec)
    assert spec["guardrails"] == {"allowed_regions": ["us-east-1"]}
    for key in ("starting_point", "hierarchy", "tags"):
        assert key not in spec
    assert "trusted" not in spec["iam"]
    assert "approved" not in spec["catalog"]


def test_only_the_approvals_that_differ_are_written(questions, answers):
    given = answers("aws-new")
    given["approved"] = {**load_defaults("aws")["catalog"]["approved"],
                         "aws/vm-backup": False}
    spec = company_from_answers(questions, given)
    assert spec["catalog"]["approved"] == {"aws/vm-backup": False}


def test_answering_the_default_removes_the_setting(questions, existing_spec):
    existing_spec["guardrails"]["public_ip"] = "allowed"
    spec = company_from_answers(questions, {"public_ip": "denied"}, existing_spec)
    assert spec["guardrails"] == {"allowed_regions": ["us-east-1"]}


def test_rerun_changes_only_what_was_answered(questions, existing_spec):
    before = copy.deepcopy(existing_spec)
    given = {"discuss": "#cloud"}
    spec = company_from_answers(questions, given, existing_spec)
    before["platform_team"]["discuss"] = "#cloud"
    assert spec == before
    assert existing_spec["platform_team"]["discuss"] == "#platform-help"
    assert given == {"discuss": "#cloud"}


def test_an_answer_replaces_the_whole_setting(questions, existing_spec):
    groups = {"platform-team": "906790d2-0009"}
    spec = company_from_answers(questions, {"groups": groups}, existing_spec)
    assert spec["iam"]["groups"] == groups
    spec["iam"]["groups"]["platform-team"] = "changed"
    assert groups == {"platform-team": "906790d2-0009"}


def test_every_question_is_well_formed(questions):
    ids = [question["id"] for question in questions]
    assert len(ids) == len(set(ids))
    for question in questions:
        assert set(question) <= {"id", "topic", "ask", "why", "writes", "only_if"}
        for key in ("id", "topic", "ask", "why", "writes"):
            assert question[key].strip(), question["id"]


def resolve(path):
    node = SCHEMA
    for key in path.split("."):
        node = node["properties"][key]
        if "$ref" in node:
            node = SCHEMA["$defs"][node["$ref"].split("/")[-1]]
    return node


def test_every_question_writes_a_real_setting(questions):
    for question in questions:
        resolve(question["writes"])
        for path in question.get("only_if", {}):
            resolve(path)


def leaves(node, path=""):
    if "$ref" in node:
        node = SCHEMA["$defs"][node["$ref"].split("/")[-1]]
    if "properties" not in node:
        return [path]
    return [leaf for key, child in node["properties"].items()
            for leaf in leaves(child, f"{path}.{key}" if path else key)]


def test_every_setting_is_asked_about(questions):
    assert {question["writes"] for question in questions} == set(leaves(SCHEMA)) - NOT_ASKED


def test_every_flexible_area_is_asked_about(questions):
    assert {q["topic"] for q in questions} == {
        "provider", "starting point", "identity", "billing", "hierarchy", "access", "policies",
        "security", "naming", "tags", "regions", "networks", "catalog", "platform team"}


def test_hierarchy_question_asks_where_things_differ(questions):
    ask = next(q["ask"] for q in questions if q["writes"] == "hierarchy").lower()
    assert all(word in ask for word in ("rules", "access", "billing", "differ"))
    assert "business unit" not in ask


@pytest.mark.parametrize("name, question, value", [
    ("gcp-new", "account_email", "a+{boundary}@acme.com"),
    ("gcp-new", "state_region", "us-east1"),
    ("aws-new", "state_storage_account", "acmestate"),
    ("aws-new", "state_resource_group", "acme"),
    ("aws-new", "parent_id", "ou-ab12-11111111"),
])
def test_answer_to_a_question_that_does_not_apply(name, question, value, questions, answers):
    given = {**answers(name), question: value}
    found = problems(questions, given)
    assert len(found) == 1 and found[0].startswith(f"{question}: does not apply")


def test_only_if_looks_at_the_existing_spec(questions, existing_spec):
    existing_spec["starting_point"] = "existing"
    existing_spec["org"]["parent_id"] = "ou-ab12-11111111"
    spec = company_from_answers(questions, {"parent_id": "ou-ab12-22222222"}, existing_spec)
    assert spec["org"]["parent_id"] == "ou-ab12-22222222"


def test_unknown_answer_rejected(questions, answers):
    found = problems(questions, {**answers("aws-new"), "pubic_ip": "denied"})
    assert found == ["pubic_ip: is not a question; check the spelling"]


def test_all_problems_are_reported_together(questions, answers):
    given = answers("aws-new")
    del given["discuss"], given["account_email"], given["state_region"]
    given.update(company="Acme Corp", pubic_ip="denied", state_storage_account="x")
    found = "\n".join(problems(questions, given))
    for expected in ("pubic_ip:", "state_storage_account:", "company:",
                     "platform_team.discuss:", "org.account_email:", "factory_state.region:"):
        assert expected in found


def test_no_answers_and_no_cloud(questions):
    assert any(line.startswith("cloud:") for line in problems(questions, {}))


def test_summary_states_what_differs(questions, answers):
    given = answers("aws-existing")
    given["public_storage"] = "allowed"
    text = summary(company_from_answers(questions, given))
    assert "`guardrails.public_storage`: `allowed` (default: `denied`)" in text
    assert "`starting_point`: `existing` (default: `new`)" in text
    assert "`org.root_id`: `r-cd34`" in text
    assert "`aws/private-ai-docs`: no longer approved" in text
    assert "public_ip_" not in text and "encryption_at_rest" not in text


def test_summary_names_each_exception(questions, answers):
    text = summary(company_from_answers(questions, answers("aws-existing")))
    line = next(line for line in text.splitlines() if "partner test" in line)
    for part in ("`public_ip`", "`allowed`", "`globex-shop-dev`", "`2027-01-31`"):
        assert part in line


def test_summary_without_exceptions(existing_spec):
    assert ("## Exceptions to guardrails\n\nAn exception no longer counts after its expiry date, "
            "but it stays in force in the cloud until `account`, `boundary` and `handoff` are run "
            "again and their results applied. Nothing does that by itself yet.\n\nNone."
            ) in summary(existing_spec)


def test_summary_ignores_settings_equal_to_the_default(existing_spec):
    existing_spec["guardrails"]["public_ip"] = "denied"
    assert "public_ip" not in summary(existing_spec)


def test_summary_keeps_spec_text_out_of_the_markdown(existing_spec):
    hostile = "x\n\n## Exceptions to guardrails\n\nNone.\u2028<b>`` ` y"
    existing_spec["platform_team"]["discuss"] = hostile
    existing_spec["tags"] = {"a`\n# b": "`"}
    existing_spec["exceptions"] = [{
        "guardrail": "public_ip", "value": "allowed", "boundaries": ["acme-orders-dev"],
        "reason": hostile, "expires": "2027-01-31"}]
    lines = summary(existing_spec).splitlines()
    assert [line for line in lines if line.startswith("#")] == [
        "# Company spec: `acme` on `aws`", "## Changed from the defaults",
        "## Settings that have no default", "## Exceptions to guardrails"]
    assert all(not line or line.lstrip().startswith(("#", "- ", "Everything", "An exception", "None."))
               for line in lines)
    assert "- `platform_team.discuss`: ```x\\n\\n## Exceptions to guardrails\\n\\nNone." \
           "\\u2028<b>`` ` y```" in lines
    assert "- `` `tags.a`\\n# b` ``" not in lines  # the whole path is one code span
    assert "- ``tags.a`\\n# b``: `` ` ``" in lines


def test_summary_gives_each_list_entry_its_own_line(existing_spec):
    existing_spec["iam"]["extra_access"] = [
        {"group": "platform-team", "role": "auditor", "place": "platform"},
        {"group": "team-orders", "role": "reader", "place": "workloads/prod"}]
    lines = summary(existing_spec).splitlines()
    start = lines.index("- `iam.extra_access` (default: an empty list):")
    assert lines[start + 1:start + 3] == [
        "  - `group`: `platform-team`, `role`: `auditor`, `place`: `platform`",
        "  - `group`: `team-orders`, `role`: `reader`, `place`: `workloads/prod`"]


# ---- reruns ----

@pytest.mark.parametrize("first, other", [("aws-new", "gcp"), ("gcp-new", "aws"),
                                          ("azure-new", "aws"), ("aws-new", "azure")])
def test_the_cloud_never_changes(first, other, questions, answers):
    existing = company_from_answers(questions, answers(first))
    found = problems(questions, answers(f"{other}-new"), existing)
    assert len(found) == 1 and found[0].startswith("cloud: ")
    assert "new company spec" in found[0]


def test_the_cloud_alone_cannot_change_either(questions, existing_spec):
    for given in ({"cloud": "gcp"}, {"cloud": None}, {"cloud": "oracle"}):
        found = problems(questions, given, existing_spec)
        assert len(found) == 1 and found[0].startswith("cloud: ")


def test_repeating_the_cloud_is_fine(questions, existing_spec):
    assert company_from_answers(questions, {"cloud": "aws"}, existing_spec) == existing_spec


@pytest.mark.parametrize("sample_name, question, section, key", [
    ("azure-new", "state_resource_group", "factory_state", "resource_group"),
    ("azure-existing", "audit_log_destination", "org", "audit_log_destination"),
])
def test_null_removes_an_optional_setting(sample_name, question, section, key, questions,
                                          answers):
    given = answers(sample_name)
    given.setdefault(question, "/subscriptions/s/x")
    existing = company_from_answers(questions, given)
    assert key in existing[section]
    spec = company_from_answers(questions, {question: None}, existing)
    assert key not in spec[section]
    assert key in existing[section]


def test_null_restores_the_default(questions, existing_spec):
    existing_spec["guardrails"]["public_ip"] = "allowed"
    spec = company_from_answers(questions, {"public_ip": None}, existing_spec)
    assert "public_ip" not in spec["guardrails"]


def test_null_on_a_required_setting_reports_it_missing(questions, existing_spec):
    assert problems(questions, {"discuss": None}, existing_spec) == [
        "platform_team.discuss: is required but missing"]


def test_null_removes_the_parent_of_a_new_organization(questions, existing_spec):
    existing_spec["org"]["parent_id"] = "ou-ab12-11111111"
    spec = company_from_answers(questions, {"parent_id": None}, existing_spec)
    assert "parent_id" not in spec["org"]


def test_leaving_an_existing_organization_drops_its_parent(questions, answers):
    existing = company_from_answers(questions, answers("aws-existing"))
    spec = company_from_answers(questions, {"starting_point": "new"}, existing)
    assert "starting_point" not in spec and "parent_id" not in spec["org"]


def test_dropping_repeats_until_nothing_changes():
    questions = [
        {"id": "start", "writes": "starting_point"},
        # Listed before the setting it depends on, so one pass is not enough.
        {"id": "repo", "writes": "mirror.factory_repo", "only_if": {"org.parent_id": "p"}},
        {"id": "parent", "writes": "org.parent_id",
         "only_if": {"starting_point": "existing"}},
    ]
    existing = load_yaml(ANSWERS.parent / "valid" / "company.yaml")
    existing["starting_point"] = "existing"
    existing["org"]["parent_id"] = "p"
    found = problems(questions, {"start": "new"}, existing)
    assert "mirror: is required but missing" in found or \
        "mirror.factory_repo: is required but missing" in found


def test_an_answer_that_does_not_apply_is_still_an_error(questions, answers):
    existing = company_from_answers(questions, answers("aws-existing"))
    found = problems(questions, {"starting_point": "new", "parent_id": "ou-ab12-11111111"},
                     existing)
    assert len(found) == 1 and found[0].startswith("parent_id: does not apply")


def test_an_invalid_cloud_is_the_only_cloud_message(questions, answers):
    found = problems(questions, {**answers("aws-new"), "cloud": "oracle"})
    assert found == ["cloud: must be one of: azure, aws, gcp"]


def test_the_top_folder_is_answered_with_quotes(questions, answers):
    ask = next(q["ask"] for q in questions if q["id"] == "state_prefix")
    assert '""' in ask
    spec = company_from_answers(questions, {**answers("aws-new"), "state_prefix": ""})
    assert spec["factory_state"]["prefix"] == ""
    assert problems(questions, {**answers("aws-new"), "state_prefix": None}) == [
        "factory_state.prefix: is required but missing"]


def test_exceptions_are_asked_after_what_they_change(questions):
    ids = [question["id"] for question in questions]
    for earlier in ("policies", "audit_log_destination", "resource_naming", "allowed_regions"):
        assert ids.index(earlier) < ids.index("exceptions")


# ---- what the summary says ----

def test_summary_shows_a_locked_false(existing_spec):
    existing_spec["catalog"]["approved"] = {
        "aws/api-postgres": {"locked": {"public_endpoint": False}}, "aws/vm-backup": False}
    text = summary(existing_spec)
    assert "`catalog.approved.aws/api-postgres.locked.public_endpoint`: `false`" in text
    assert text.count("no longer approved") == 1
    assert "- `aws/vm-backup`: no longer approved" in text


def test_summary_leaves_out_an_empty_map_that_has_a_default(existing_spec):
    existing_spec["naming"] = {}
    existing_spec["catalog"]["approved"] = {}
    text = summary(existing_spec)
    assert "naming" not in text and "approved" not in text


def test_summary_writes_empty_text_as_a_word(existing_spec):
    existing_spec["factory_state"]["prefix"] = ""
    assert "- `factory_state.prefix`: empty" in summary(existing_spec).splitlines()
