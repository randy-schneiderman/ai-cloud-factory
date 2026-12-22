import copy
from dataclasses import replace
from datetime import date

import pytest

from cloud_factory.apps import Use, check_app
from cloud_factory.catalog import load_item
from cloud_factory.documents import parse_yaml
from cloud_factory.errors import SpecError

from conftest import TODAY

TRUSTED = [{"group": "team-orders", "boundaries": ["*"]}]


def blueprint(item="aws/data-landing-zone", **entry):
    return {"blueprint": item, **entry}


def solution(item="aws/api-postgres", **entry):
    return {"solution": item, "no_blueprint_fits": "no blueprint has a database", **entry}


def api(**settings):
    return solution(name="api", settings=settings)


def vm(**settings):
    return solution("aws/vm-backup", name="worker", settings=settings)


def wire(reference):
    return {"from": reference}


def app_of(*uses):
    return {"schema": "app/v1", "boundary": "./handoff.dev.yaml", "use": list(uses)}


@pytest.fixture
def check(build):
    """Check an app using `uses` against the handoff the factory would publish now."""
    def run(*uses, trusted=False, published=None):
        published = published or build(trusted=TRUSTED if trusted else [])
        company = copy.deepcopy(build.company)
        company["iam"]["trusted"] = TRUSTED if trusted else []
        return check_app(app_of(*uses), copy.deepcopy(published), published, build.approved,
                         company, TODAY)
    return run


@pytest.fixture(autouse=True)
def _remember_approved(build, approved, company):
    build.approved, build.company = approved, company


def problems_of(run, *uses, **options):
    with pytest.raises(SpecError) as caught:
        run(*uses, **options)
    return caught.value.problems


def change(approved, name, properties=None, required=None, **fields):
    """Alter an approved item before the handoff is built."""
    item = approved[name]
    settings = copy.deepcopy(item.settings)
    settings["properties"].update(properties or {})
    if required:
        settings["required"] = required
    approved[name] = replace(item, settings=settings, **fields)


# ---- the handoff ----

def test_edited_handoff_rejected(app_doc, handoff, approved, company):
    edited = copy.deepcopy(handoff)
    edited["permissions"]["may_combine_solutions"] = True
    with pytest.raises(SpecError, match="handoff.*differs from the published copy"):
        check_app(app_doc, edited, handoff, approved, company, TODAY)


def test_differing_sections_are_named_and_nothing_else_checked(handoff, approved, company):
    edited = copy.deepcopy(handoff)
    edited["network"] = None
    edited["catalog"] = []
    with pytest.raises(SpecError) as caught:
        check_app(app_of(blueprint("aws/nope")), edited, handoff, approved, company, TODAY)
    [problem] = caught.value.problems
    assert "in network, catalog;" in problem


def test_team_input_is_validated(handoff, approved, company):
    edited = copy.deepcopy(handoff)
    del edited["permissions"]
    with pytest.raises(SpecError) as caught:
        check_app({"schema": "app/v1", "use": [blueprint()]}, edited, handoff, approved,
                  company, TODAY)
    assert "boundary: is required but missing" in caught.value.problems
    assert "handoff: permissions: is required but missing" in caught.value.problems


@pytest.mark.parametrize("app", [None, [], {"schema": "app/v1", "boundary": "x", "use": 5}])
def test_unreadable_app_rejected(app, handoff, approved, company):
    with pytest.raises(SpecError):
        check_app(app, handoff, handoff, approved, company, TODAY)


def test_schema_problems_do_not_hide_other_problems(check):
    found = problems_of(check, {"solution": "aws/api-postgres",
                                "settings": {"size": "enormous"}}, "nonsense")
    assert "use[0].no_blueprint_fits: is required but missing" in found
    assert any(line.startswith("use[0].settings.size:") for line in found)


@pytest.mark.parametrize("field, value", [("version", "1.3.0"), ("locked", {"backup_days": 7}),
                                          (None, None)])
def test_handoff_behind_the_approved_list_rejected(build, check, approved, field, value):
    published = build(trusted=[])
    if field:
        approved["aws/api-postgres"] = replace(approved["aws/api-postgres"], **{field: value})
    else:
        del approved["aws/api-postgres"]
    [problem] = problems_of(check, api(), published=published)
    assert "published handoff is out of date" in problem


def exception(guardrail, value, expires="2026-12-22", boundary="acme-orders-dev"):
    return {"guardrail": guardrail, "value": value, "boundaries": [boundary],
            "reason": "test", "expires": expires}


@pytest.fixture
def outdated(handoff, approved, company):
    """The problems of an ordinary app when the company spec is the changed `company`."""
    def run(published=handoff, today=TODAY):
        try:
            check_app(app_of(blueprint()), copy.deepcopy(published), published, approved,
                      company, today)
        except SpecError as error:
            return error.problems
        return []
    return run


def out_of_date(names):
    return [f"handoff: the published handoff is out of date for {names}, which the company spec "
            "now sets otherwise; the platform team must publish it again; ask the platform team "
            "at #platform-help, or raise a work item (jira project PLAT, template "
            "https://example.com/work-item.md)"]


def test_expired_exception_makes_the_handoff_out_of_date(outdated, handoff, company):
    company["exceptions"] = [exception("public_ip", "allowed")]
    published = copy.deepcopy(handoff)
    published["guardrails"]["public_ip"]["value"] = "allowed"
    assert outdated(published) == []  # the expiry day still counts
    assert outdated(published, date(2026, 12, 23)) == out_of_date("guardrails.public_ip")


def test_new_exception_makes_the_handoff_out_of_date(outdated, company):
    company["exceptions"] = [exception("public_ip", "allowed", boundary="acme-orders-prod")]
    assert outdated() == []  # it is for another boundary
    company["exceptions"] = [exception("public_ip", "allowed")]
    assert outdated() == out_of_date("guardrails.public_ip")


def test_trust_given_or_revoked_makes_the_handoff_out_of_date(outdated, build, company):
    trusted = build(trusted=TRUSTED)
    assert outdated(trusted) == out_of_date("permissions.may_combine_solutions")
    company["iam"]["trusted"] = TRUSTED
    assert outdated(trusted) == []
    assert outdated() == out_of_date("permissions.may_combine_solutions")


def test_trust_is_the_owner_groups_at_this_boundary(outdated, company):
    company["iam"]["trusted"] = [{"group": "platform-team", "boundaries": ["*"]},
                                 {"group": "team-orders", "boundaries": ["acme-orders-prod"]}]
    assert outdated() == []


def test_everything_out_of_date_is_named_at_once(outdated, company):
    company["guardrails"].update(allowed_regions=["us-east-1", "us-west-2"], audit_logs="local")
    company["iam"]["trusted"] = TRUSTED
    assert outdated() == out_of_date(
        "guardrails.audit_logs, guardrails.allowed_regions, permissions.may_combine_solutions")


# ---- which items may be used ----

def test_app_sample_shape(check):
    [use] = check(blueprint(settings={"name": "orders-data"}))
    assert use == Use("data_landing_zone", use.item, {"name": "orders-data"}, frozenset())
    assert use.item.item == "aws/data-landing-zone"


def test_several_blueprints_allowed(check):
    uses = check(blueprint(), blueprint("aws/private-ai-docs"))
    assert [use.name for use in uses] == ["data_landing_zone", "private_ai_docs"]


def test_one_solution_allowed_with_reason(check):
    [use] = check(solution())
    assert use.item.item == "aws/api-postgres"
    assert use.name == "api_postgres"


def test_blueprints_with_one_solution_allowed(check):
    assert len(check(blueprint(), solution(), blueprint("aws/private-ai-docs"))) == 3


def test_two_solutions_need_trust(check):
    with pytest.raises(SpecError, match=r"use\[1\]\.solution: .*combine"):
        check(api(), vm())
    assert len(check(api(), vm(), trusted=True)) == 2
    assert len(check(api(), vm(), blueprint(), trusted=True)) == 3


@pytest.mark.parametrize("item", ["aws/nope", "aws/postgres", "aws/boundary", "gcp/api-postgres"])
def test_unapproved_item_rejected(check, item):
    [problem] = problems_of(check, solution(item, settings={"anything": 1}))
    assert problem.startswith(f"use[0].solution: {item} is not an approved item")
    assert "#platform-help" in problem


def test_wrong_tier_word_rejected(check):
    found = problems_of(check, blueprint("aws/api-postgres", settings={"size": "enormous"}))
    assert any("aws/api-postgres is a solution" in line for line in found)
    assert any(line.startswith("use[0].settings.size:") for line in found)


def test_item_needing_network_rejected_without_one(build, check):
    published = build(trusted=[])
    published["network"] = None
    with pytest.raises(SpecError, match=r"use\[0\]\.solution: .*network"):
        check(api(), published=published)
    assert check(blueprint(), published=published)


# ---- names ----

def test_item_used_twice_needs_names(check):
    with pytest.raises(SpecError, match=r"use\[1\]\.name: .*name"):
        check(blueprint(), blueprint())
    uses = check(blueprint(), blueprint(name="second"))
    assert [use.name for use in uses] == ["data_landing_zone", "second"]


def test_given_name_may_not_repeat_a_default_name(check):
    with pytest.raises(SpecError, match=r"use\[1\]\.name: .*already used by use\[0\]"):
        check(blueprint(), blueprint("aws/private-ai-docs", name="data_landing_zone"))


@pytest.mark.parametrize("name", ["My-api", "1api", "_api", "api\n"])
def test_bad_name_rejected(check, name):
    with pytest.raises(SpecError, match=r"use\[0\]\.name: "):
        check(blueprint(name=name))


def test_boundary_is_an_ordinary_name(check):
    assert check(blueprint(name="boundary"))[0].name == "boundary"


# ---- settings ----

def test_locked_value_applied(check, approved):
    [use] = check(api(size="small"))
    assert use.settings == {"size": "small", "backup_days": 30}
    assert approved["aws/api-postgres"].locked == {"backup_days": 30}


@pytest.mark.parametrize("value", [30, 7, wire("api.database_host")])
def test_locked_setting_rejected_even_if_same_value(check, value):
    with pytest.raises(SpecError, match=r"use\[0\]\.settings\.backup_days: .*locked") as caught:
        check(api(backup_days=value), trusted=True)
    assert len(caught.value.problems) == 1


def test_lock_satisfies_a_required_setting(check, approved):
    change(approved, "aws/api-postgres", required=["backup_days"])
    assert check(api())[0].settings == {"backup_days": 30}


def test_setting_checked_against_item_schema(check):
    with pytest.raises(SpecError, match=r"use\[0\]\.settings\.size: must be one of: small, large"):
        check(api(size="enormous"))


def test_missing_and_unknown_settings_reported(check, approved):
    change(approved, "aws/api-postgres", required=["size"])
    found = problems_of(check, api(colour="red"))
    assert "use[0].settings.size: is required but missing" in found
    assert any(line.startswith("use[0].settings.colour: is not a known setting") for line in found)


def test_pattern_does_not_accept_a_trailing_newline(check, approved):
    change(approved, "aws/api-postgres",
           {"allowed_client": {"type": "string", "pattern": "^[a-z]+$"}})
    assert check(api(allowed_client="web"))
    with pytest.raises(SpecError, match=r"use\[0\]\.settings\.allowed_client: "):
        check(api(allowed_client="web\n"))


def test_all_problems_reported_together(check):
    found = problems_of(check, api(size="enormous"), vm(colour="red"), blueprint("aws/nope"))
    assert sorted(line.split(":")[0] for line in found) == [
        "use[0].settings.size", "use[1].settings.colour", "use[1].solution", "use[2].blueprint"]


def test_result_shares_nothing_with_the_app(check, approved):
    change(approved, "aws/api-postgres", {"tags": {"type": "array"}})
    tags = ["a"]
    [use] = check(api(tags=tags))
    use.settings["tags"].append("b")
    assert tags == ["a"]


# ---- wiring ----

def test_wiring_outputs_needs_trust(check):
    uses = (api(), blueprint(name="data", settings={"name": wire("api.database_host")}))
    with pytest.raises(SpecError, match=r"use\[1\]\.settings\.name: .*combine"):
        check(*uses)
    first, second = check(*uses, trusted=True)
    assert second.settings == {"name": wire("api.database_host")}
    assert second.wired == frozenset({"name"})
    assert first.wired == frozenset()


def test_wired_required_setting_is_satisfied(check, approved):
    change(approved, "aws/vm-backup", required=["database_host"])
    uses = check(api(), vm(database_host=wire("api.database_host")), trusted=True)
    assert uses[1].wired == frozenset({"database_host"})


def test_unknown_output_rejected(check):
    with pytest.raises(SpecError, match=r"use\[1\]\.settings\.database_host: .*nope"):
        check(api(), vm(database_host=wire("api.nope")), trusted=True)


def test_unknown_use_rejected(check):
    with pytest.raises(SpecError, match="no use is named api-postgres"):
        check(solution(), vm(database_host=wire("api-postgres.database_host")), trusted=True)


def test_wired_setting_must_be_declared(check):
    with pytest.raises(SpecError, match=r"use\[1\]\.settings\.colour: is not a known setting"):
        check(api(), vm(colour=wire("api.database_host")), trusted=True)


def test_circular_wiring_rejected(check):
    with pytest.raises(SpecError, match="circle: api -> worker -> api") as caught:
        check(api(allowed_client=wire("worker.instance_id")),
              vm(database_host=wire("api.database_host")), trusted=True)
    assert len(caught.value.problems) == 1


def test_wiring_to_itself_is_a_circle(check):
    with pytest.raises(SpecError, match="circle: api -> api"):
        check(api(allowed_client=wire("api.database_host")), trusted=True)


@pytest.mark.parametrize("value", [
    {"from": "api.database_host", "extra": 1}, {"from": "api"}, {"from": 5},
    {"inner": {"from": "api.database_host"}}, [{"from": "api.database_host"}]])
def test_other_from_values_are_ordinary(check, approved, value):
    change(approved, "aws/vm-backup", {"database_host": {}})
    uses = check(api(), vm(database_host=value), trusted=True)
    assert uses[1].settings == {"database_host": value}
    assert uses[1].wired == frozenset()


def test_ordinary_from_value_checked_against_schema(check):
    with pytest.raises(SpecError, match=r"use\[0\]\.settings\.allowed_client: must be text"):
        check(api(allowed_client={"from": "x.y", "more": 1}))


# ---- the gate end to end ----

def test_item_whose_pattern_lets_a_newline_through_cannot_be_approved(catalog_repo):
    catalog_repo.release("aws/solutions/api-postgres", "1.2.0", settings={
        "type": "object", "additionalProperties": False,
        "properties": {"allowed_client": {"type": "string", "pattern": "^web$|^app$"}}})
    with pytest.raises(SpecError, match=r"allowed_client\.pattern"):
        load_item(catalog_repo.path, "https://example.com/c.git", "aws/api-postgres", "1.2.0")


@pytest.mark.parametrize("number", [".nan", ".inf", "-.inf"])
def test_number_without_a_value_never_reaches_the_limits(check, approved, number):
    change(approved, "aws/api-postgres",
           {"size": {"type": "number", "minimum": 1, "maximum": 10}})
    with pytest.raises(SpecError, match=r"use\[0\]\.settings\.size"):
        check(*parse_yaml(f"""
use:
  - solution: aws/api-postgres
    no_blueprint_fits: none has a database
    settings: {{ size: {number} }}
""")["use"])


def test_newly_approved_item_means_the_handoff_is_out_of_date(build, check, approved):
    newer = approved.pop("aws/private-ai-docs")
    published = build(trusted=[])
    approved[newer.item] = newer
    [problem] = problems_of(check, blueprint(newer.item), published=published)
    assert "published handoff is out of date" in problem


def chain(length, **first):
    """Uses that each take the database host of the one before."""
    uses = [solution(name="s0", settings=first)]
    uses += [solution(name=f"s{i}", settings={"allowed_client": wire(f"s{i - 1}.database_host")})
             for i in range(1, length)]
    return uses


def test_long_chain_of_wiring(check):
    assert len(check(*chain(1200), trusted=True)) == 1200


def test_long_circle_of_wiring(check):
    with pytest.raises(SpecError, match="circle: s0 -> s1199 -> ") as caught:
        check(*chain(1200, allowed_client=wire("s1199.database_host")), trusted=True)
    assert len(caught.value.problems) == 1


def test_two_separate_circles_are_both_reported(check):
    def looped(name, other):
        return solution(name=name, settings={"allowed_client": wire(f"{other}.database_host")})
    found = problems_of(check, looped("a", "b"), looped("b", "a"), looped("c", "c"), trusted=True)
    assert [line.rpartition("circle: ")[2] for line in found] == ["a -> b -> a", "c -> c"]
