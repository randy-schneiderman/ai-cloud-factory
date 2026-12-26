"""The jobs check, list, foundation and boundary. Nothing outside is called: see stand_ins.py."""
import json
import os
import shutil
from datetime import timedelta

import pytest

from cloud_factory import company
from cloud_factory.cli import main
from cloud_factory.company import load_defaults
from cloud_factory.documents import dump_yaml, load_yaml
from cloud_factory.pipeline import common, jobs
from stand_ins import (CLOUDS, DEV, IDENTITY, PROD, SECRET, SUBSCRIPTION, aws, azure, catalogs,
                       removal, role_assignment, world)

ACCOUNT, BOUNDARY = f"{DEV}/account", f"{DEV}/boundary"
EVERY = ("check", "list", "foundation", "boundary", "handover", "report")
WAITING = "applied, but not handed over yet"


def run(world, command):
    """Any of the commands, with what it needs."""
    one = ("--request", f"{world.cloud}/requests/orders.yaml", "--env", "dev")
    more = {"boundary": one, "handover": one,
            "report": ("--results", world.tmp / "none", "--listed", world.tmp / "none.json"),
            }.get(command, ())
    if command in ("foundation", "boundary", "handover"):
        more = (*more, "--result", world.tmp / "result.json")
    return world.run(command, *more)


# ---- one boundary ----

@pytest.mark.parametrize("cloud", CLOUDS)
def test_a_boundary_runs_account_then_boundary_then_publishes(world, cloud):
    world = world(cloud)
    code, result, err = world.boundary()
    assert (code, err) == (0, "")
    assert result == {"root": BOUNDARY, "status": "applied", "approve": [], "problems": []}
    assert world.did("outputs", "plan", "apply", "publish") == [
        ("outputs", "foundation"), ("plan", ACCOUNT, True), ("apply", ACCOUNT),
        ("plan", BOUNDARY, True), ("publish", f"{DEV}: attempt"), ("apply", BOUNDARY),
        ("publish", f"{DEV}: applied"), ("publish", f"{DEV}: delivered")]
    # The handoff is published before the team gets it.
    assert world.events.index(("publish", f"{DEV}: applied")) < min(
        index for index, event in enumerate(world.events) if event[0] == "github")
    record = world.records.applied(DEV)
    assert (record["at"], record["delivered"]) == ("2026-12-22T09:00:00Z", True)
    assert not world.records.unfinished(DEV)
    handoff = world.files()[f"{cloud}/handoffs/{DEV}.yaml"]
    pull, = world.team.pulls
    assert world.team.files(pull["head"]["ref"])[f"deploy/{cloud}/dev/handoff.yaml"] == handoff
    workflow = world.team.files(pull["head"]["ref"])[".github/workflows/cloud-deploy.yml"]
    assert "acme/cloud-factory/.github/workflows/app-deploy.yml@v0.2.0" in workflow
    # With everything the same, nothing is due any more but the other environment.
    code, out, _ = world.run("list")
    assert json.loads(out) == [{"id": PROD, "request": f"{cloud}/requests/orders.yaml",
                                "env": "prod"}]


def test_the_place_id_comes_from_the_foundation(aws):
    aws.boundary()
    inputs = aws.applied[0][1]["module"]["account"]
    assert inputs["boundary"]["place_id"] == "id-of-workloads/nonprod"


def test_nothing_is_published_after_a_failed_account(aws):
    aws.broken["apply", ACCOUNT] = "terraform apply: it broke"
    code, result, err = aws.boundary()
    assert (code, err) == (1, f"{ACCOUNT}: terraform apply: it broke\n")
    assert result == {"root": ACCOUNT, "status": "failed", "approve": [],
                      "problems": ["terraform apply: it broke"]}
    assert aws.did("publish", "github") == [] and aws.files() == {}
    assert ("plan", BOUNDARY, True) not in aws.events


@pytest.mark.parametrize("cloud", CLOUDS)
def test_nothing_is_published_after_a_failed_boundary(world, cloud):
    world = world(cloud)
    world.broken["apply", BOUNDARY] = "terraform apply: it broke"
    code, result, _ = world.boundary()
    assert (code, result["root"], result["status"]) == (1, BOUNDARY, "failed")
    assert world.did("publish", "github") == [("publish", f"{DEV}: attempt")]
    assert list(world.files()) == [f"{cloud}/attempts/{DEV}.tf.json"]
    assert world.records.unfinished(DEV)


def test_a_later_failure_leaves_the_last_handoff(aws):
    aws.boundary()
    before = aws.files()
    aws.new_run()
    aws.doc["tags"] = {"team": "new"}
    aws.save()
    aws.broken["apply", BOUNDARY] = "it broke"
    aws.boundary()
    handoff = f"aws/handoffs/{DEV}.yaml"
    assert aws.files()[handoff] == before[handoff]
    assert aws.records.unfinished(DEV)


def test_a_stopped_account_never_reaches_the_boundary(aws):
    aws.changes[ACCOUNT] = [removal("module.account.aws_x.b")]
    code, result, err = aws.boundary()
    assert (code, err) == (0, "")
    assert result == {"root": ACCOUNT, "status": "stopped", "problems": [], "approve": [
        {"root": ACCOUNT, "lineage": f"lineage of {ACCOUNT}", "serial": 7,
         "removals": [{"address": "module.account.aws_x.b", "actions": ["delete"]}]}]}
    assert aws.did("plan", "apply", "publish") == [("plan", ACCOUNT, True)]


def test_a_stopped_boundary_is_not_applied_and_records_nothing(azure):
    azure.changes[BOUNDARY] = [removal("module.boundary.x", "delete", "create")]
    code, result, _ = azure.boundary()
    assert (code, result["root"], result["status"]) == (0, BOUNDARY, "stopped")
    assert azure.did("apply") == [("apply", ACCOUNT)]
    assert azure.did("publish", "az", "wait", "github") == [] and azure.files() == {}


def test_an_approved_plan_goes_on_and_only_for_that_state(aws):
    aws.changes[BOUNDARY] = [removal("module.boundary.x")]
    _, result, _ = aws.boundary()
    aws.approve(*result["approve"])
    aws.new_run()
    assert aws.boundary()[1]["status"] == "applied"
    aws.new_run()
    aws.states[BOUNDARY] = (f"lineage of {BOUNDARY}", 8)
    assert aws.boundary()[1]["status"] == "stopped"


def test_the_applied_plan_is_the_checked_plan(aws):
    aws.boundary()
    # The stand-in fails on any plan but the very object that it made, and each root has one.
    assert aws.did("plan", "apply") == [("plan", ACCOUNT, True), ("apply", ACCOUNT),
                                        ("plan", BOUNDARY, True), ("apply", BOUNDARY)]


def test_the_attempt_is_published_before_the_apply(aws):
    aws.boundary()
    path = f"aws/attempts/{DEV}.tf.json"
    assert list(aws.snapshots[0]) == [path]
    assert json.loads(aws.snapshots[0][path]) == aws.applied[1][1]


def test_without_the_published_attempt_nothing_is_applied(aws):
    aws.broken["publish", f"{DEV}: attempt"] = "git push: failed"
    code, result, _ = aws.boundary()
    assert (code, result["problems"]) == (1, ["git push: failed"])
    assert aws.did("apply") == [("apply", ACCOUNT)]


def test_a_handoff_without_the_writer_app_is_a_problem_and_stays_due(aws):
    aws.team.refused["PUT", "customization/sub"] = 403
    code, result, err = aws.boundary()
    assert (code, result["status"]) == (1, "applied")
    assert result["problems"] == [
        "applied, but its handoff is not delivered: the factory's writer app is not installed on "
        "acme/orders or may not change it; the next run tries again"]
    assert result["problems"][0] in err
    assert aws.records.applied(DEV)["delivered"] is False and not aws.records.unfinished(DEV)
    assert DEV in aws.run("list")[1]
    code, out, _ = aws.report([DEV])
    assert "applied, but its handoff is not delivered: " in out
    # The other boundary is not held up.
    assert aws.boundary("prod")[1]["status"] == "applied"


# ---- a change that is taken back half way ----

CHANGING = "0" * 64


def listed(world):
    return [entry["id"] for entry in json.loads(world.run("list")[1])]


def half_applied(world, how):
    """A boundary that was applied, and then a change of which only the account got through."""
    assert world.boundary()[0] == world.boundary("prod")[0] == 0
    before = world.records.applied(DEV)
    assert listed(world) == []
    world.new_run()
    world.now += timedelta(1)
    world.exception("2027-06-30")
    if how == "fails":
        world.broken["plan", BOUNDARY] = "it broke"
    else:
        world.changes[BOUNDARY] = [removal("module.boundary.x")]
    world.boundary()
    assert world.did("apply") == [("apply", ACCOUNT)]
    world.doc["exceptions"] = []
    world.save()
    return before


@pytest.mark.parametrize("how", ["fails", "stops"])
def test_a_change_taken_back_after_the_account_is_still_due(aws, how):
    before = half_applied(aws, how)
    # Its time too, which the report reads. Only the fingerprint fits nothing any more.
    assert aws.records.applied(DEV) == {**before, "fingerprint": CHANGING}
    assert listed(aws) == [DEV]
    # The account's mark is out before it changes anything.
    assert aws.did("publish")[0] == ("publish", f"{DEV}: changing")
    assert aws.events.index(("publish", f"{DEV}: changing")) < aws.events.index(
        ("apply", ACCOUNT))
    aws.broken.clear()
    aws.changes.clear()
    aws.new_run()
    assert aws.boundary()[1]["status"] == "applied"
    assert aws.records.applied(DEV)["fingerprint"] == before["fingerprint"]
    assert listed(aws) == []


def test_the_mark_is_published_once(aws):
    half_applied(aws, "fails")
    aws.exception("2027-06-30")
    aws.new_run()
    aws.boundary()
    assert aws.did("publish") == []


def test_without_the_published_mark_the_account_is_not_applied(aws):
    aws.boundary()
    aws.new_run()
    aws.exception("2027-06-30")
    aws.broken["publish", f"{DEV}: changing"] = "git push: failed"
    code, result, _ = aws.boundary()
    assert (code, result["root"], result["problems"]) == (1, ACCOUNT, ["git push: failed"])
    assert aws.did("apply") == []


def test_an_account_that_stops_marks_nothing(aws):
    aws.boundary()
    before = aws.files()
    aws.new_run()
    aws.exception("2027-06-30")
    aws.changes[ACCOUNT] = [removal("module.account.a")]
    assert aws.boundary()[1]["status"] == "stopped"
    assert aws.files() == before and aws.did("publish") == []


def test_the_mark_starts_no_wait_on_azure(azure):
    azure.boundary()
    azure.new_run()
    azure.exception("2027-06-30")
    azure.broken["plan", BOUNDARY] = "it broke"
    azure.boundary()
    assert azure.records.applied(DEV)["fingerprint"] == CHANGING
    assert not azure.records.unfinished(DEV)
    azure.broken.clear()
    azure.new_run()
    assert azure.boundary()[0] == 0
    assert azure.did("wait") == []


# ---- boundaries whose request is gone ----

def test_check_names_the_boundaries_that_no_request_asks_for(aws):
    aws.boundary()
    aws.broken["apply", f"{PROD}/boundary"] = "it broke"  # prod was only tried
    aws.boundary("prod")
    aws.broken.clear()
    code, out, _ = aws.run("check")
    assert code == 0 and "no request" not in out
    aws.request["app"] = "shop"
    aws.save()
    code, out, err = aws.run("check")
    assert (code, err) == (0, "")
    section = out.split("### Boundaries with no request")[1].split("###")[0]
    assert f"`{DEV}`" in section and f"`{PROD}`" in section and "acme-shop" not in section


def test_a_failed_delivery_is_told_and_leaves_the_boundary_applied(aws):
    aws.team.id = 1  # the request names another repository
    aws.team.answer = lambda *_: aws.team.about()
    code, result, _ = aws.boundary()
    assert (code, result["status"]) == (1, "applied")
    assert result["problems"][0].startswith("applied, but its handoff is not delivered: ")
    assert aws.records.applied(DEV)["delivered"] is False and not aws.records.unfinished(DEV)


def test_a_handoff_the_team_already_has_counts_as_delivered(aws):
    aws.boundary()
    aws.team.merge(aws.team.pulls[0])
    aws.new_run()
    assert aws.boundary()[0] == 0
    assert len(aws.team.pulls) == 1 and aws.records.applied(DEV)["delivered"] is True


def test_outputs_that_are_missing_after_the_apply_publish_no_handoff(aws):
    whole = aws.outputs_of
    aws.outputs_of = lambda root: {name: output for name, output in whole(root).items()
                                   if name != "deploy_identity"}
    code, result, _ = aws.boundary()
    assert (code, result["root"], result["status"]) == (1, BOUNDARY, "failed")
    assert "outputs.deploy_identity: is required but missing" in result["problems"]
    assert list(aws.files()) == [f"aws/attempts/{DEV}.tf.json"]


def test_an_unforeseen_error_leaves_a_result_without_its_text(aws):
    aws.broken["apply", ACCOUNT] = KeyError(SECRET)
    code, result, err = aws.boundary()
    assert (code, result["status"]) == (1, "failed")
    assert "KeyError" in result["problems"][0] and SECRET not in json.dumps(result) + err


def test_a_result_of_another_run_does_not_stay(aws):
    aws.foundation()
    aws.boundary()
    aws.claims["ref"] = "refs/heads/other"
    assert aws.foundation()[1]["status"] == "failed"
    assert aws.boundary()[:2] == (1, None)


@pytest.mark.parametrize("request_, env, about", [
    ("aws/requests/other.yaml", "dev", "--request"), ("../orders.yaml", "dev", "--request"),
    ("aws/requests/orders.yaml", "test", "--env")])
def test_only_what_the_company_asked_for_is_built(aws, request_, env, about):
    code, _, err = aws.run("boundary", "--request", request_, "--env", env,
                           "--result", aws.tmp / "result.json")
    assert code == 1 and err.startswith(about) and aws.events == []


# ---- azure ----

def leftover(number="a", name=f"factory-deploy-{DEV}"):
    return {"id": role_assignment(number), "scope": f"/subscriptions/{SUBSCRIPTION}",
            "roleDefinitionName": name}


def die_in_the_boundary(world):
    world.broken["apply", BOUNDARY] = "it broke"
    world.boundary()
    world.broken.clear()
    world.new_run()


def subjects(world):
    return [root["module"]["boundary"]["deploy_subject"] for name, root in world.applied
            if name == BOUNDARY]


def move_the_team(world):
    """The boundary's subject changes, as with a new release or a moved repository."""
    world.request["team_repo_ids"]["repository"] = "555"
    world.team.id = 555
    world.save()


def test_azure_clears_a_leftover_role_first(azure):
    azure.roles = [leftover("a"), leftover("b"), leftover("c", "Reader")]
    # One is in the state, in a module inside the module.
    azure.prior[BOUNDARY] = {"prior_state": {"values": {"root_module": {"child_modules": [
        {"resources": [], "child_modules": [{"resources": [
            {"address": "x", "type": "azurerm_role_assignment", "mode": "managed",
             "values": {"id": role_assignment("b")}}]}]}]}}}}
    azure.boundary()
    assert [role["id"] for role in azure.roles] == [role_assignment("b"), role_assignment("c")]
    after = azure.events[azure.events.index(("plan", BOUNDARY, True)):]
    assert after[:7] == [
        ("plan", BOUNDARY, True), ("publish", f"{DEV}: attempt"), ("az", "login"), ("az", "list"),
        ("az", "delete"), ("wait", 600), ("apply", BOUNDARY)]


def test_a_role_in_the_state_without_an_id_is_never_taken_for_a_leftover(azure):
    azure.roles = [leftover("a")]
    azure.prior[BOUNDARY] = {"prior_state": {"values": {"root_module": {"resources": [
        {"address": "x.y", "type": "azurerm_role_assignment", "mode": "managed",
         "values": {}}]}}}}
    code, result, _ = azure.boundary()
    assert (code, result["problems"]) == (1, ["x.y: has no ID in the state"])
    assert len(azure.roles) == 1


def test_azure_without_a_leftover_does_not_wait(azure):
    azure.boundary()
    assert azure.did("az", "wait") == [("az", "login"), ("az", "list")]


def test_azure_waits_again_after_a_run_that_died(azure):
    die_in_the_boundary(azure)
    azure.boundary()
    assert azure.did("az", "wait", "apply") == [
        ("apply", ACCOUNT), ("az", "login"), ("az", "list"), ("wait", 600), ("apply", BOUNDARY)]


def test_azure_waits_once_when_it_found_the_role(azure):
    die_in_the_boundary(azure)
    azure.roles = [leftover()]
    azure.boundary()
    assert azure.did("wait") == [("wait", 600)]


def test_azure_applies_the_last_attempt_before_a_new_subject(azure):
    die_in_the_boundary(azure)
    move_the_team(azure)
    assert azure.boundary()[0] == 0
    old, new = subjects(azure)
    assert "/orders@7654321:" in old and "/orders@555:" in new
    # Each through its own plan, attempt and role check. One wait covers the run that died.
    assert azure.did("plan", "publish", "az", "wait", "apply")[2:] == [
        ("plan", BOUNDARY, True), ("publish", f"{DEV}: attempt"), ("az", "login"), ("az", "list"),
        ("wait", 600), ("apply", BOUNDARY),
        ("plan", BOUNDARY, True), ("publish", f"{DEV}: attempt"), ("az", "login"), ("az", "list"),
        ("apply", BOUNDARY), ("publish", f"{DEV}: applied"), ("publish", f"{DEV}: delivered")]


def test_the_last_attempt_needs_approval_like_any_plan(azure):
    die_in_the_boundary(azure)
    before = azure.files()
    move_the_team(azure)
    azure.changes[BOUNDARY] = [removal("module.boundary.x")]
    _, result, _ = azure.boundary()
    assert result["status"] == "stopped"
    assert subjects(azure) == [] and azure.files() == before


def test_a_failed_last_attempt_keeps_the_new_subject_back(azure):
    die_in_the_boundary(azure)
    before = azure.files()
    move_the_team(azure)
    azure.broken["apply", BOUNDARY] = "it broke"
    assert azure.boundary()[0] == 1
    assert azure.did("apply") == [("apply", ACCOUNT), ("apply", BOUNDARY)]
    assert azure.files() == before


@pytest.mark.parametrize("cloud", CLOUDS)
def test_a_finished_or_same_subject_is_applied_once(world, cloud):
    world = world(cloud)
    world.boundary()
    world.new_run()
    move_the_team(world)
    world.boundary()
    assert len(subjects(world)) == 1
    world.new_run()
    die_in_the_boundary(world)
    world.boundary()
    assert len(subjects(world)) == 1


def test_only_azure_applies_the_last_attempt_again(aws):
    die_in_the_boundary(aws)
    move_the_team(aws)
    aws.boundary()
    assert len(subjects(aws)) == 1 and aws.did("az", "wait") == []


# ---- the foundation ----

def test_the_foundation_is_planned_and_applied(aws):
    assert aws.foundation() == (0, {"root": "foundation", "status": "applied", "approve": [],
                                    "problems": []}, "")
    assert aws.events == [("plan", "foundation", True), ("apply", "foundation")]


def test_the_foundation_stops_before_a_removal(aws):
    aws.changes["foundation"] = [removal("module.foundation.x", "forget")]
    code, result, _ = aws.foundation()
    assert (code, result["status"], len(result["approve"])) == (0, "stopped", 1)
    assert aws.did("apply") == []


# ---- check ----

@pytest.mark.parametrize("cloud", CLOUDS)
def test_check_never_plans_a_boundary_root(world, cloud):
    world = world(cloud)
    world.claims.update(event_name="pull_request", ref="refs/pull/1/merge")
    world.changes["foundation"] = [
        {**removal("a.new"), "change": {"actions": ["create"]}},
        {**removal("a.changed"), "change": {"actions": ["update"]}}, removal('a.gone["`@x`"]')]
    code, out, err = world.run("check")
    assert (code, err) == (0, "")
    assert world.events == [
        ("plan", "foundation", False), ("outputs", "foundation"), ("plan", ACCOUNT, False),
        ("plan", f"{PROD}/account", False)]
    assert "### `foundation`\n\n1 to make, 1 to change, 1 to delete" in out
    assert '- ``a.gone["`@x`"]``: `delete`' in out
    assert world.files() == {}


def test_check_marks_accounts_whose_place_is_new(aws):
    aws.places = {"workloads/nonprod": "id"}
    code, out, _ = aws.run("check")
    assert code == 0 and ("plan", f"{PROD}/account", False) not in aws.events
    assert (f"### `{PROD}/account`\n\nPlanned after the merge: its place `workloads/prod` does not "
            "exist yet.") in out


def test_check_works_before_anything_was_applied(aws):
    aws.places = {}
    code, out, _ = aws.run("check")
    assert code == 0 and out.count("Planned after the merge") == 2


def test_check_leaves_out_what_is_not_due(aws):
    aws.boundary()
    aws.new_run()
    aws.run("check")
    assert ("plan", f"{PROD}/account", False) in aws.events
    assert ("plan", ACCOUNT, False) not in aws.events


def test_check_shows_the_rest_when_one_plan_fails(aws):
    aws.broken["plan", ACCOUNT] = "terraform plan: it broke"
    code, out, err = aws.run("check")
    assert (code, err) == (1, f"{ACCOUNT}: terraform plan: it broke\n")
    assert "`terraform plan: it broke`" in out and f"### `{PROD}/account`\n\n0 to make" in out


def test_check_tells_every_problem_of_the_files(aws):
    aws.doc["catalog"]["sources"][0]["url"] = "git@github.com:acme/catalog.git"
    aws.request["region"] = "eu-west-9"
    aws.save()
    (aws.company / "aws" / "approvals.yaml").write_text("schema: other\n", encoding="utf-8")
    code, out, err = aws.run("check")
    assert (code, out, aws.events) == (1, "", [])
    assert "catalog.sources[0].url: must start with https://" in err
    assert "aws/requests/orders.yaml: region: eu-west-9" in err
    assert "aws/approvals.yaml: approve: is required" in err


# ---- check: only the catalogs that main names are planned ----

def source(name, repo):
    return {"name": name, "url": f"https://github.com/acme/{repo}.git"}


PUBLIC, TEAMS = source("public", "catalog"), source("teams", "teams-catalog")


def sources(world, *found, main=None):
    """The pull request names `found`, and main names `main`, or the public catalog alone."""
    world.doc["catalog"]["sources"] = list(main or [PUBLIC])
    world.save()
    world.merge()
    world.doc["catalog"]["sources"] = list(found)
    world.save()


@pytest.fixture
def may_not_sign_in(monkeypatch):
    def refuse(*_):
        raise AssertionError("signed in")
    monkeypatch.setattr(common, "signed_in", refuse)
    for name in IDENTITY:
        monkeypatch.delenv(name)


def planned_nothing(world, *new):
    code, out, err = world.run("check")
    assert (code, err) == (0, "")
    assert world.events == [] and world.terraforms == []
    assert "Nothing was planned" in out and "The plan comes after the merge" in out
    listed = [line for line in out.splitlines() if line.startswith("- ")]
    assert listed == [f"- `{one['name']}`: `{one['url']}`" for one in new]
    assert "to make" not in out


@pytest.mark.parametrize("found, main", [
    ([PUBLIC], [PUBLIC]),
    ([PUBLIC, TEAMS], [TEAMS, PUBLIC]),
    ([PUBLIC], [PUBLIC, TEAMS])])  # one taken away
def test_check_plans_when_main_names_every_catalog(aws, found, main):
    sources(aws, *found, main=main)
    code, out, err = aws.run("check")
    assert (code, err) == (0, "") and "Nothing was planned" not in out
    assert ("plan", "foundation", False) in aws.events
    assert ("plan", ACCOUNT, False) in aws.events


@pytest.mark.parametrize("found, main, new", [
    ([PUBLIC, TEAMS], [PUBLIC], [TEAMS]),
    ([PUBLIC, source("again", "catalog")], [PUBLIC], [source("again", "catalog")]),
    ([source("public", "evil")], [PUBLIC], [source("public", "evil")]),
    ([source("public", "Catalog")], [PUBLIC], [source("public", "Catalog")]),
    ([{"name": "public", "url": PUBLIC["url"].removesuffix(".git")}], [PUBLIC],
     [{"name": "public", "url": PUBLIC["url"].removesuffix(".git")}]),
    ([source("public", "teams-catalog"), source("teams", "catalog")], [PUBLIC, TEAMS],
     [source("public", "teams-catalog"), source("teams", "catalog")])],
    ids=["new", "new-name", "changed-address", "case", "no-suffix", "swapped-names"])
def test_check_plans_nothing_with_a_catalog_main_does_not_name(aws, may_not_sign_in, found, main,
                                                               new):
    sources(aws, *found, main=main)
    planned_nothing(aws, *new)


@pytest.mark.parametrize("how", ["no-folder", "no-cloud", "no-file", "another-cloud",
                                 "not-yaml", "link", "folder-link", "not-text"])
def test_check_plans_nothing_without_settings_on_main(aws, may_not_sign_in, how):
    spec = aws.base / "aws" / "company.yaml"
    if how == "no-folder":
        shutil.rmtree(aws.base)
    elif how == "no-cloud":
        shutil.rmtree(aws.base / "aws")
    elif how == "no-file":
        spec.unlink()
    elif how == "another-cloud":
        (aws.base / "aws").rename(aws.base / "gcp")
    elif how == "not-yaml":
        spec.write_text("a: [", encoding="utf-8")
    elif how == "link":
        spec.unlink()
        spec.symlink_to(aws.company / "aws" / "company.yaml")
    elif how == "folder-link":
        shutil.rmtree(aws.base / "aws")
        (aws.base / "aws").symlink_to(aws.company / "aws")
    else:
        spec.write_bytes(b"\xff")
    assert aws.doc["catalog"]["sources"] == [PUBLIC]
    planned_nothing(aws, PUBLIC)


GOOD = "{name: public, url: 'https://github.com/acme/catalog.git'}"


@pytest.mark.parametrize("text", [
    "a: 1", "catalog: 1", "catalog: []", "catalog: {}", "catalog: {sources: public}",
    f"catalog: {{sources: {GOOD}}}", f"sources: [{GOOD}]", "catalog: {sources: [public]}",
    f"catalog: {{sources: [{GOOD}, public]}}", f"catalog: {{sources: [{GOOD}, {{name: a}}]}}",
    f"catalog: {{sources: [{GOOD}, {{url: a}}]}}",
    f"catalog: {{sources: [{GOOD}, {{name: 1, url: a}}]}}",
    f"catalog: {{sources: [{GOOD}, {{name: a, url: [a]}}]}}",
    f"catalog: {{sources: [{GOOD}]}}\ncatalog: {{sources: [{GOOD}]}}",
    f"- catalog: {{sources: [{GOOD}]}}"])
def test_sources_of_another_shape_on_main_approve_nothing(aws, may_not_sign_in, text):
    (aws.base / "aws" / "company.yaml").write_text(text + "\n", encoding="utf-8")
    planned_nothing(aws, PUBLIC)


@pytest.mark.parametrize("main", [
    {"factory_version": "0.1.0"}, {"factory_version": "0.1.0", "no_such_setting": True},
    {"cloud": "gcp"}])
def test_a_pull_request_that_upgrades_the_factory_is_planned(aws, main):
    """Main is written for the release before, so only its catalogs are read."""
    (aws.base / "aws" / "company.yaml").write_text(dump_yaml({**aws.doc, **main}),
                                                   encoding="utf-8")
    code, out, err = aws.run("check")
    assert (code, err) == (0, "") and "Nothing was planned" not in out
    assert ("plan", ACCOUNT, False) in aws.events


def test_the_sources_alone_are_enough_on_main(aws):
    (aws.base / "aws" / "company.yaml").write_text(f"catalog: {{sources: [{GOOD}]}}\n",
                                                   encoding="utf-8")
    code, out, _ = aws.run("check")
    assert code == 0 and "Nothing was planned" not in out


def test_a_source_of_the_releases_own_defaults_counts_as_approved(aws, monkeypatch):
    real = load_defaults

    def defaults(cloud):
        found = real(cloud)
        found["catalog"]["sources"] = [PUBLIC]
        return found
    monkeypatch.setattr(company, "load_defaults", defaults)
    monkeypatch.setattr(jobs, "load_defaults", defaults)
    del aws.doc["catalog"]["sources"]  # neither file names it
    aws.save()
    aws.merge()
    code, out, err = aws.run("check")
    assert (code, err) == (0, "") and "Nothing was planned" not in out
    assert ("plan", "foundation", False) in aws.events


# ---- check: an account without a record ----

LOCAL = {"local": {}}
AS_NEW = "Planned as new: "


def backends(world):
    return {root: doc["terraform"]["backend"] for root, doc in world.plans}


@pytest.mark.parametrize("cloud", CLOUDS)
def test_check_plans_a_new_boundarys_account_without_the_remote_state(world, cloud):
    world = world(cloud)
    code, out, err = world.run("check")
    assert (code, err) == (0, "")
    planned = dict(world.plans)
    assert backends(world)[ACCOUNT] == backends(world)[f"{PROD}/account"] == LOCAL
    assert backends(world)["foundation"] != LOCAL
    assert out.count(AS_NEW) == 2
    # What is applied later is the same root, but for where its state is.
    world.new_run()
    world.boundary()
    applied = dict(world.applied)[ACCOUNT]
    assert applied["terraform"]["backend"] != LOCAL
    planned[ACCOUNT]["terraform"]["backend"] = applied["terraform"]["backend"]
    assert planned[ACCOUNT] == applied


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("record", ["applied", "attempt-only", "applied-only"])
def test_check_reads_the_state_of_a_boundary_that_has_a_record(world, cloud, record):
    world = world(cloud)
    if record == "attempt-only":
        die_in_the_boundary(world)
    else:
        world.boundary()
        world.new_run()
    if record == "applied-only":
        (world.published / cloud / "attempts" / f"{DEV}.tf.json").unlink()
    world.doc["tags"] = {"team": "new"}  # so that it is due again
    world.save()
    code, out, err = world.run("check")
    assert (code, err) == (0, "")
    assert backends(world)[ACCOUNT] != LOCAL
    assert backends(world)[f"{PROD}/account"] == LOCAL
    assert out.count(AS_NEW) == 1
    assert AS_NEW not in out.partition(f"### `{ACCOUNT}`")[2].partition("###")[0]


def test_the_line_is_true_for_an_account_that_an_earlier_run_made(aws):
    aws.broken["apply", BOUNDARY] = "it broke"
    aws.broken["publish", f"{DEV}: attempt"] = "git push: failed"
    aws.boundary()  # the account is applied, and there is no record
    assert ("apply", ACCOUNT) in aws.events
    shutil.rmtree(aws.published)
    aws.published.mkdir()
    aws.broken.clear()
    aws.new_run()
    out = aws.run("check")[1]
    assert ("An account that an earlier run already made shows as new here too; the plan after "
            "the merge shows what really changes.") in out
    assert "nothing was applied" not in out


def test_check_still_checks_the_specs_when_it_plans_nothing(aws, may_not_sign_in):
    sources(aws, PUBLIC, TEAMS)
    aws.request["region"] = "eu-west-9"
    aws.save()
    (aws.company / "aws" / "approvals.yaml").write_text("schema: other\n", encoding="utf-8")
    code, out, err = aws.run("check")
    assert (code, out, aws.events) == (1, "", [])
    assert "aws/requests/orders.yaml: region: eu-west-9" in err
    assert "aws/approvals.yaml: approve: is required" in err


def test_check_needs_main(aws):
    code = main(["pipeline", "check", "--company-folder", str(aws.company), "--published",
                 str(aws.published), "--cloud", "aws", "--catalog", f"public={aws.catalog}"])
    assert code == 2 and "--base" in aws.capsys.readouterr().err


# ---- list ----

def test_list_gives_all_only_when_asked(aws):
    aws.boundary()
    assert [entry["id"] for entry in json.loads(aws.run("list")[1])] == [PROD]
    assert [entry["id"] for entry in json.loads(aws.run("list", "--everything")[1])] == [PROD, DEV]


def test_a_company_without_requests_has_nothing_to_run(aws):
    shutil.rmtree(aws.company / "aws" / "requests")
    assert aws.run("list") == (0, "[]\n", "")


def test_an_expired_exception_is_enforced_without_a_push(aws):
    aws.exception("2026-12-22")
    aws.boundary()
    aws.boundary("prod")

    def value():
        return [root["module"]["account"]["guardrails"]["public_ip"]
                for name, root in aws.applied if name == ACCOUNT]
    assert value() == ["allowed"]  # it still counts on its last day
    assert aws.run("list")[1] == "[]\n"
    aws.new_run()
    aws.now += timedelta(1)
    aws.claims["event_name"] = "schedule"
    assert [entry["id"] for entry in json.loads(aws.run("list")[1])] == [DEV]
    aws.boundary()
    assert value() == ["denied"]
    handoff = load_yaml(aws.published / "aws" / "handoffs" / f"{DEV}.yaml")
    assert handoff["guardrails"]["public_ip"]["value"] == "denied"


# ---- who may run what ----

def did_nothing(world, command):
    """But the report, which says at GitHub that the factory cannot run."""
    return all(command == "report" and event[0] == "github" and event[2].endswith("/issues")
               for event in world.events)


@pytest.mark.parametrize("command", EVERY)
def test_a_wrong_mirror_version_or_repo_is_refused(aws, command):
    aws.claims.update(repository="mallory/cloud-factory-company")
    code, out, err = run(aws, command)
    assert (code, out) == (1, "") and "the factory runs only for acme/cloud-factory-company" in err
    aws.claims.update(
        repository="acme/cloud-factory-company",
        job_workflow_ref="acme/cloud-factory/.github/workflows/f.yml@refs/tags/v0.1.0")
    assert "factory_version: is 0.2.0, but the workflow calls the factory's release v0.1.0" in run(
        aws, command)[2]
    aws.claims.update(
        repository="mallory/cloud-factory-company",
        job_workflow_ref="mallory/cloud-factory/.github/workflows/f.yml@refs/tags/v0.2.0")
    assert "mirror.factory_repo: is acme/cloud-factory" in run(aws, command)[2]
    assert did_nothing(aws, command)


@pytest.mark.parametrize("command", EVERY)
def test_a_spec_for_another_release_is_refused(aws, command):
    aws.doc["factory_version"] = "0.1.0"
    aws.save()
    aws.claims["job_workflow_ref"] = "acme/cloud-factory/.github/workflows/f.yml@refs/tags/v0.1.0"
    code, _, err = run(aws, command)
    assert code == 1 and "factory_version: is 0.1.0 but the factory running is 0.2.0" in err
    assert did_nothing(aws, command)


@pytest.mark.parametrize("command", ["foundation", "boundary", "handover", "report"])
@pytest.mark.parametrize("claim, value", [
    ("event_name", "pull_request"), ("event_name", "pull_request_target"),
    ("ref", "refs/heads/other"), ("ref", "refs/tags/main"), ("ref", "refs/pull/1/merge")])
def test_only_main_applies(aws, command, claim, value):
    aws.claims[claim] = value
    code, _, err = run(aws, command)
    assert code == 1 and f"{value} may not apply anything" in err and aws.events == []


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_these_events_apply(aws, event):
    aws.claims["event_name"] = event
    assert aws.foundation()[0] == 0


def test_the_spec_of_another_cloud_is_refused(aws):
    shutil.copytree(aws.company / "aws", aws.company / "gcp")
    aws.cloud = "gcp"
    assert "cloud: is aws, but the spec is in the folder of gcp" in aws.run("list")[2]


@pytest.mark.parametrize("name", ["aws", "aws/company.yaml", "aws/requests",
                                  "aws/requests/orders.yaml", "aws/approvals.yaml"])
def test_nothing_is_read_through_a_link(aws, name):
    aws.approve({"root": "foundation", "lineage": "x", "serial": 1,
                 "removals": [{"address": "a", "actions": ["delete"]}]})
    path = aws.company / name
    path.rename(aws.tmp / "real")
    path.symlink_to(aws.tmp / "real")
    code, _, err = aws.run("check")
    assert code == 1 and f"{name} is a link" in err and aws.events == []


# ---- signing in ----

@pytest.mark.parametrize("cloud, names", [
    ("aws", {"FACTORY_DEPLOY_AS"}),
    ("azure", {"FACTORY_DEPLOY_AS", "FACTORY_TENANT_ID", "FACTORY_SUBSCRIPTION_ID"}),
    ("gcp", {"FACTORY_DEPLOY_AS", "FACTORY_PROVIDER", "FACTORY_PROJECT"})])
def test_the_variables_that_are_missing_are_named(world, monkeypatch, cloud, names):
    world = world(cloud)
    for name in IDENTITY:
        monkeypatch.setenv(name, "")  # as GitHub gives a variable that nobody set
    code, result, _ = world.foundation()
    assert code == 1 and world.events == []
    assert {problem.split(":")[0] for problem in result["problems"]} == names


def test_terraform_is_signed_in_as_the_factory(world, monkeypatch):
    world = world("gcp")
    monkeypatch.setenv("TERRAFORM", "/opt/terraform")
    world.foundation()
    (binary, cloud, env), = world.terraforms
    assert (binary, cloud, env["GOOGLE_PROJECT"]) == ("/opt/terraform", "gcp", "acme-factory")
    assert callable(env.refresh)
    assert not os.path.exists(env["GOOGLE_APPLICATION_CREDENTIALS"])  # removed at the end


def no_api_token(world, monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(common, "OUTSIDE",
                        common.Outside(**{**vars(common.OUTSIDE), "api": common.gh_runner}))


def test_only_the_delivery_needs_the_api(aws, monkeypatch):
    no_api_token(aws, monkeypatch)
    assert aws.apply_boundary()[0] == 0
    code, result, _ = aws.handover()
    assert (code, result["status"]) == (1, "applied")
    assert result["problems"][0].startswith(
        "applied, but its handoff is not delivered: GH_TOKEN: is not set")
    assert aws.did("publish")[-1] == ("publish", f"{DEV}: applied")


# ---- the two steps of a boundary's job ----

@pytest.mark.parametrize("cloud", CLOUDS)
def test_the_boundary_publishes_only_the_attempt(world, cloud):
    world = world(cloud)
    code, result, err = world.apply_boundary()
    assert (code, err) == (0, "")
    assert result == {"root": BOUNDARY, "status": "failed", "approve": [], "problems": [WAITING]}
    assert world.did("publish", "github") == [("publish", f"{DEV}: attempt")]
    # The record and the handoff wait in the checkout.
    assert world.records.applied(DEV)["delivered"] is False and not world.records.unfinished(DEV)
    assert f"{cloud}/handoffs/{DEV}.yaml" in world.files()


def test_the_handover_publishes_and_then_delivers(aws):
    aws.apply_boundary()
    handoff = aws.files()[f"aws/handoffs/{DEV}.yaml"]
    aws.events.clear()
    code, result, err = aws.handover()
    assert (code, err) == (0, "")
    assert result == {"root": BOUNDARY, "status": "applied", "approve": [], "problems": []}
    assert aws.events[0] == ("publish", f"{DEV}: applied")
    assert aws.events[-1] == ("publish", f"{DEV}: delivered")
    assert {event[0] for event in aws.events[1:-1]} == {"github"}
    pull, = aws.team.pulls
    assert aws.team.files(pull["head"]["ref"])["deploy/aws/dev/handoff.yaml"] == handoff
    assert aws.records.applied(DEV)["delivered"] is True
    # A second time there is nothing left to do.
    aws.events.clear()
    assert aws.handover()[:2] == (0, result) and aws.events == []


@pytest.mark.parametrize("how", ["stopped account", "stopped boundary", "failed account",
                                 "failed boundary", "no result"])
def test_without_a_waiting_apply_nothing_is_handed_over(aws, how):
    if how.startswith("stopped"):
        aws.changes[ACCOUNT if "account" in how else BOUNDARY] = [removal("module.x.y")]
    elif how.startswith("failed"):
        aws.broken["apply", ACCOUNT if "account" in how else BOUNDARY] = "it broke"
    result = None if how == "no result" else aws.apply_boundary()[1]
    before = aws.files()
    aws.events.clear()
    assert aws.handover() == (0, result, "")
    assert aws.events == [] and aws.files() == before


def test_the_result_of_another_boundary_is_refused(aws):
    aws.apply_boundary()
    other = aws.tmp / "results" / f"result-{PROD}"
    other.mkdir()
    shutil.copy(aws.tmp / "results" / f"result-{DEV}" / "result.json", other)
    before, result = aws.files(), aws.result(PROD)
    aws.events.clear()
    code, after, err = aws.handover("prod")
    assert code == 1 and f"is the result of {BOUNDARY}" in err
    assert (after, aws.events, aws.files()) == (result, [], before)


@pytest.mark.parametrize("text", ["", "[]", '{"root": "foundation"}'])
def test_a_result_that_cannot_be_read_hands_nothing_over(aws, text):
    aws.apply_boundary()
    (aws.tmp / "results" / f"result-{DEV}" / "result.json").write_text(text, encoding="utf-8")
    aws.events.clear()
    code, _, err = aws.run("handover", "--request", "aws/requests/orders.yaml", "--env", "dev",
                           *aws._result_option(DEV))
    assert code == 1 and "result.json: " in err and aws.events == []


@pytest.mark.parametrize("earlier", [False, True])
def test_a_checkout_without_the_record_of_this_apply_hands_nothing_over(aws, earlier):
    if earlier:
        aws.boundary()
    aws.apply_boundary()
    # As a new checkout would have it: only what was published.
    restore_published(aws)
    aws.events.clear()
    code, result, _ = aws.handover()
    assert (code, result["status"]) == (1, "failed")
    assert "holds no record of this apply" in result["problems"][0]
    assert aws.events == []


def test_a_handover_that_cannot_publish_stays_failed(aws):
    aws.apply_boundary()
    aws.broken["publish", f"{DEV}: applied"] = "git push: failed"
    code, result, err = aws.handover()
    assert (code, result["root"], result["status"]) == (1, BOUNDARY, "failed")
    assert result["problems"] == ["applied, but not published: git push: failed"]
    assert err == f"{BOUNDARY}: applied, but not published: git push: failed\n"
    assert aws.did("github") == []


def test_an_unforeseen_error_in_the_delivery_still_says_applied(aws):
    aws.apply_boundary()

    def broken(*_):
        raise KeyError(SECRET)
    aws.team.answer = broken
    code, result, err = aws.handover()
    assert (code, result["status"]) == (1, "applied")
    assert "is not delivered: cloud-factory: unexpected error (KeyError" in result["problems"][0]
    assert SECRET not in json.dumps(result) + err


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("earlier", [False, True])
def test_the_next_run_does_a_boundary_again_that_was_not_handed_over(world, cloud, earlier):
    world = world(cloud)
    if earlier:
        world.boundary()
        world.doc["tags"] = {"team": "new"}
        world.save()
    world.apply_boundary()
    restore_published(world)  # the job died, and its checkout with it
    world.new_run()
    assert world.records.unfinished(DEV)
    assert DEV in [entry["id"] for entry in json.loads(world.run("list")[1])]
    assert world.boundary()[1]["status"] == "applied"
    assert ("apply", BOUNDARY) in world.events


def restore_published(world):
    """Put back what the last publish had."""
    files = world.snapshots[-1]
    shutil.rmtree(world.published)
    for name, text in files.items():
        path = world.published / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# ---- many due accounts ----

def ask_for(world, accounts):
    """Requests for this many boundaries in all."""
    for number in range(1, (accounts + 1) // 2):
        envs = {"dev": {"place": "workloads/nonprod"}, "prod": {"place": "workloads/prod"}}
        if accounts % 2 and number == 1:
            del envs["prod"]
        request = {**world.request, "app": f"app{number:02}", "environments": envs,
                   # A repository of its own: one cannot have an environment twice.
                   "team_repo_ids": {"owner": "1234567", "repository": str(number)}}
        (world.company / "aws" / "requests" / f"app{number:02}.yaml").write_text(
            dump_yaml(request), encoding="utf-8")


def planned(world):
    return [event[1] for event in world.did("plan") if event[1] != "foundation"]


@pytest.mark.parametrize("accounts, line", [
    (40, None),
    (41, "1 more account is due and not planned here: it is planned after the merge."),
    (43, "3 more accounts are due and not planned here: they are planned after the merge.")])
def test_check_plans_at_most_40_accounts(aws, accounts, line):
    ask_for(aws, accounts)
    code, out, err = aws.run("check")
    assert (code, err) == (0, "")
    due_ids = [entry["id"] for entry in json.loads(aws.run("list")[1])]
    assert len(due_ids) == accounts
    assert planned(aws) == [f"{id_}/account" for id_ in due_ids[:40]]
    if line:
        assert line in out
    else:
        assert "not planned here" not in out


def test_an_account_whose_place_is_new_does_not_count(aws):
    ask_for(aws, 79)  # 40 in a place that there is, 39 in a new one
    aws.places = {"workloads/nonprod": "id"}
    code, out, _ = aws.run("check")
    assert code == 0 and "not planned here" not in out
    assert len(planned(aws)) == 40
    assert out.count("its place `workloads/prod` does not exist") == 39
