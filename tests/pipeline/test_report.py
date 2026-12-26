"""The report: approvals, issues and the summary. Nothing outside is called: see stand_ins.py."""
import json
from datetime import timedelta

import pytest

from cloud_factory.schemas import validate
from stand_ins import (DEV, PROD, SECRET, approvals, aws, catalogs, issues, removal, world)

ACCOUNT, BOUNDARY = f"{DEV}/account", f"{DEV}/boundary"
WARNING = "Exception for {} ends on {}: public_ip"
STILL_OFF = "Guardrail still off for {}: public_ip, exception ended on {}"


def entry(root, address="module.x.y", lineage="old", serial=1):
    return {"root": root, "lineage": lineage, "serial": serial,
            "removals": [{"address": address, "actions": ["delete"]}]}


def run_all(world):
    world.foundation()
    world.boundary()
    world.boundary("prod")


def put_result(world, name, text):
    folder = world.tmp / "results" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json").write_text(
        text if isinstance(text, str) else json.dumps(text), encoding="utf-8")


def test_a_run_without_trouble_opens_nothing(aws):
    run_all(aws)
    code, out, err = aws.report()
    assert (code, err) == (0, "")
    assert out.splitlines()[2:] == [f"- `{BOUNDARY}`: applied", f"- `{PROD}/boundary`: applied",
                                    "- `foundation`: applied"]
    assert aws.home.calls == []


# ---- approvals ----

def test_one_approval_pull_request_for_all_that_stopped(aws):
    aws.changes["foundation"] = [removal("module.foundation.a")]
    aws.changes[ACCOUNT] = [removal("module.account.`@b`")]
    aws.changes[f"{PROD}/boundary"] = [removal("module.boundary.c", "create", "delete")]
    run_all(aws)
    code, out, err = aws.report()
    assert (code, err) == (0, "")
    pull, = aws.home.pulls
    assert (pull["head"]["ref"], pull["base"]["ref"]) == ("cloud-factory/approve-aws", "main")
    proposed = approvals(aws)
    validate(proposed, "approvals")
    assert [(e["root"], e["lineage"], e["serial"]) for e in proposed["approve"]] == [
        (root, f"lineage of {root}", 7) for root in (ACCOUNT, f"{PROD}/boundary", "foundation")]
    assert "- `` module.account.`@b` ``: `delete`" in pull["body"]
    assert "`module.boundary.c`: `create, delete`" in pull["body"]
    assert SECRET not in pull["body"] and pull["html_url"] in out
    # What it proposes is what lets the next run go on.
    aws.approve(*proposed["approve"])
    aws.new_run()
    run_all(aws)
    assert len(aws.did("apply")) == 5


def test_entries_of_roots_that_did_not_run_stay(aws):
    aws.approve(entry("foundation"), entry(ACCOUNT), entry(BOUNDARY), entry(f"{PROD}/boundary"))
    aws.changes[BOUNDARY] = [removal("module.boundary.new")]
    aws.foundation()
    aws.boundary()
    aws.report([DEV])
    assert [(e["root"], e["removals"][0]["address"]) for e in approvals(aws)["approve"]] == [
        (BOUNDARY, "module.boundary.new"), (f"{PROD}/boundary", "module.x.y")]


def test_a_stopped_account_leaves_the_entry_of_its_boundary(aws):
    aws.approve(entry(BOUNDARY))
    aws.changes[ACCOUNT] = [removal("module.account.a")]
    aws.foundation()
    aws.boundary()
    aws.report([DEV])
    assert [e["root"] for e in approvals(aws)["approve"]] == [ACCOUNT, BOUNDARY]


def test_a_plan_from_an_empty_state_cannot_be_approved(aws):
    aws.states[ACCOUNT] = ("", 0)
    aws.changes[ACCOUNT] = [removal("module.account.a")]
    aws.foundation()
    aws.boundary()
    code, _, err = aws.report([DEV])
    assert code == 1 and f"{ACCOUNT}: its plan deletes something although its state is empty" in err
    assert aws.home.pulls == []


def test_nothing_new_to_approve_opens_no_pull_request(aws):
    aws.approve(entry(f"{PROD}/boundary"))
    aws.foundation()
    aws.boundary()
    assert aws.report([DEV])[0] == 0
    assert aws.home.pulls == []


def test_a_very_long_list_still_fits_a_pull_request(aws):
    aws.foundation()
    for number in range(60):
        root = f"acme-app{number}-dev/account"
        put_result(aws, f"r{number}", {"root": root, "status": "stopped", "problems": [],
                                       "approve": [{**entry(root), "removals": [
                                           {"address": f"module.{n}.{'x' * 90}",
                                            "actions": ["delete"]} for n in range(60)]}]})
    assert aws.report([])[0] == 0
    body = aws.home.pulls[0]["body"]
    assert len(body) < 65_536 and "more. `aws/approvals.yaml` in this pull request" in body
    assert len(approvals(aws)["approve"]) == 60


# ---- what failed or died ----

def test_one_failure_does_not_stop_the_report(aws):
    aws.exception("2026-12-30")
    aws.broken["apply", "foundation"] = "it broke"
    aws.changes[ACCOUNT] = [removal("module.account.a")]
    run_all(aws)
    aws.home.refused["POST", "git/trees"] = 500  # the pull request cannot be made
    code, out, err = aws.report()
    assert code == 1
    assert "foundation: it broke" in err and "To approve: GitHub: POST" in err
    assert list(issues(aws)) == [WARNING.format(DEV, "2026-12-30")]
    assert "- `foundation`: failed" in out and f"- `{PROD}/boundary`: applied" in out
    assert "### Problems" in out


def test_a_job_that_died_counts_as_failed(aws):
    aws.boundary()
    code, out, err = aws.report()
    assert code == 1
    assert f"{PROD}: its job ended without a result" in err
    assert "foundation: its job ended without a result" in err
    assert f"- `{PROD}`: no result" in out and f"{DEV}: its job" not in err


def test_a_job_that_died_between_its_two_steps_counts_as_failed(aws):
    aws.foundation()
    aws.apply_boundary()
    code, out, err = aws.report([DEV])
    assert code == 1 and f"{BOUNDARY}: applied, but not handed over yet" in err
    assert f"- `{BOUNDARY}`: failed" in out


@pytest.mark.parametrize("listed", ["", "{}", '[{"id": "../x"}]', "[1]"])
def test_without_a_list_nothing_is_taken_for_done(aws, listed):
    aws.foundation()
    code, _, err = aws.report(listed)
    assert code == 1 and "list: gave no list of boundaries" in err


@pytest.mark.parametrize("text", [
    "", "[]", '{"root": "foundation"}',
    {"root": "../x", "status": "applied", "approve": [], "problems": []},
    {"root": "foundation", "status": "fine", "approve": [], "problems": []},
    {"root": "foundation", "status": "stopped", "approve": [], "problems": []},
    {"root": "foundation", "status": "applied", "approve": [entry("foundation")], "problems": []}])
def test_a_result_that_cannot_be_read_counts_as_failed(aws, text):
    aws.boundary()
    put_result(aws, "bad", text)
    code, out, err = aws.report([DEV])
    assert code == 1 and "bad/result.json: " in err
    assert f"- `{BOUNDARY}`: applied" in out and aws.home.pulls == []


def test_two_results_for_one_boundary_count_as_failed(aws):
    aws.foundation()
    aws.boundary()
    put_result(aws, "second", {"root": ACCOUNT, "status": "applied", "approve": [],
                               "problems": []})
    code, _, err = aws.report([DEV])
    assert code == 1 and f"{DEV}: has two results" in err


@pytest.mark.parametrize("bad", [entry("foundation"), {**entry(ACCOUNT), "serial": "1"}, "x", {}])
def test_a_result_approves_only_its_own_root(aws, bad):
    aws.foundation()
    put_result(aws, "bad", {"root": ACCOUNT, "status": "stopped", "approve": [bad],
                            "problems": []})
    assert aws.report([DEV])[0] == 1
    assert aws.home.pulls == []


def test_an_unusable_approval_does_not_hold_up_the_others(aws):
    aws.changes["foundation"] = [removal("module.foundation.a")]
    aws.foundation()
    put_result(aws, "bad", {"root": ACCOUNT, "status": "stopped", "problems": [],
                            "approve": [{**entry(ACCOUNT), "serial": "1"}]})
    assert aws.report([DEV])[0] == 1
    assert [e["root"] for e in approvals(aws)["approve"]] == ["foundation"]


def test_a_boundary_with_a_failed_delivery_fails_the_run(aws):
    aws.foundation()
    aws.team.answer = lambda *_: {**aws.team.about(), "id": 1}
    aws.boundary()
    code, out, _ = aws.report([DEV])
    assert code == 1 and f"- `{BOUNDARY}`: applied" in out


# ---- exceptions ----

@pytest.mark.parametrize("day, opened", [
    ("2027-01-06", False), ("2027-01-05", True), ("2026-12-22", True), ("2026-12-21", False)])
def test_the_warning_comes_14_days_ahead(aws, day, opened):
    # Today is 2026-12-22. 15 days: none; 14: one.
    aws.exception(day, reason="ask `@mallory`")
    run_all(aws)
    assert aws.report()[0] == 0
    assert list(issues(aws)) == ([WARNING.format(DEV, day)] if opened else [])
    if opened:
        body, = issues(aws).values()
        for text in ("`public_ip`", f"`{DEV}`", "`` ask `@mallory` ``", day, "`allowed`",
                     "`denied`", "### What happens", "### What to do"):
            assert text in body
        assert "requests are refused" not in body
        aws.report()
        assert len(aws.home.issues) == 1


def test_an_exception_that_another_one_goes_on_after_gives_no_warning(aws):
    aws.exception("2026-12-24")
    aws.exception("2027-06-30")
    run_all(aws)
    assert aws.report()[0] == 0
    assert issues(aws) == {}


def test_an_exception_for_a_boundary_nobody_asked_for_gives_no_issue(aws):
    aws.exception("2026-12-24", boundaries=("acme-other-dev",))
    run_all(aws)
    assert aws.report()[0] == 0 and issues(aws) == {}


def test_the_warning_says_when_the_requests_will_be_refused(aws):
    aws.exception("2026-12-24", "allowed_regions", ["us-east-1", "eu-west-1"])
    aws.request["environments"]["dev"]["region"] = "eu-west-1"
    aws.save()
    run_all(aws)
    aws.report()
    body, = issues(aws).values()
    assert "The requests are refused after that day" in body


def test_an_expiry_that_deletes_stops_and_says_the_guardrail_is_off(aws):
    aws.exception("2026-12-22")
    run_all(aws)
    aws.new_run()
    aws.now += timedelta(1)
    aws.changes[ACCOUNT] = [removal("module.account.a")]
    run_all(aws)
    assert aws.result(DEV)["status"] == "stopped"
    assert aws.report()[0] == 0
    body = issues(aws)[STILL_OFF.format(DEV, "2026-12-22")]
    assert "The guardrail is still off" in body and "stopped before changes" in body
    assert "cloud-factory/approve-aws" in body and "`a demo for a customer`" in body
    assert [e["root"] for e in approvals(aws)["approve"]] == [ACCOUNT]


@pytest.mark.parametrize("how, text", [
    ("fail", "the last run of the boundary failed"), ("die", "ended without a result"),
    ("no list", "could not start for any boundary")])
def test_a_failure_after_the_end_says_so_too(aws, how, text):
    aws.exception("2026-12-22")
    run_all(aws)
    aws.new_run()
    aws.now += timedelta(1)
    aws.foundation()
    if how == "fail":
        aws.broken["plan", BOUNDARY] = "it broke"
        aws.boundary()
    assert aws.report("" if how == "no list" else [DEV])[0] == 1
    (title, body), = issues(aws).items()
    assert title == STILL_OFF.format(DEV, "2026-12-22") and text in body


def test_a_boundary_that_was_applied_is_not_called_off(aws):
    aws.exception("2026-12-22")
    run_all(aws)
    record = aws.published / "aws" / "applied" / f"{DEV}.json"
    before = record.read_text(encoding="utf-8")
    aws.now += timedelta(1)
    run_all(aws)
    record.write_text(before, encoding="utf-8")  # a checkout from before the boundary's job
    assert aws.report()[0] == 0 and issues(aws) == {}


def test_a_failure_long_after_the_guardrail_came_back_opens_nothing(aws):
    aws.exception("2026-12-22")
    run_all(aws)
    aws.now += timedelta(1)
    run_all(aws)
    aws.new_run()
    aws.now += timedelta(9)
    aws.broken["apply", ACCOUNT] = "it broke"
    run_all(aws)
    aws.report()
    assert issues(aws) == {}


def test_an_end_that_makes_the_requests_unusable_is_still_told(aws):
    aws.exception("2026-12-22", "allowed_regions", ["us-east-1", "eu-west-1"])
    aws.request["environments"]["dev"]["region"] = "eu-west-1"
    aws.save()
    run_all(aws)
    aws.new_run()
    aws.now += timedelta(1)
    assert aws.run("list")[0] == 1
    assert aws.report("")[0] == 1
    assert list(issues(aws)) == [
        f"Guardrail still off for {DEV}: allowed_regions, exception ended on 2026-12-22"]


# ---- boundaries whose request is gone ----

LEFT = "No request for boundary {} any more"


def drop(world, env):
    del world.request["environments"][env]
    world.save()


def test_one_issue_for_each_boundary_that_no_request_asks_for(aws):
    aws.exception("2026-12-22")
    aws.boundary()
    aws.broken["apply", f"{PROD}/boundary"] = "it broke"  # prod has an attempt and no success
    aws.boundary("prod")
    aws.broken.clear()
    aws.new_run()
    aws.request["app"] = "shop"
    aws.save()
    aws.now += timedelta(10)
    aws.foundation()
    code, out, err = aws.report([])
    assert (code, err) == (0, "")  # alone it does not make the run fail
    assert list(issues(aws)) == [LEFT.format(DEV), LEFT.format(PROD)]
    body = issues(aws)[LEFT.format(DEV)]
    for text in ("Nothing was removed in the cloud", "no longer runs it",
                 "an exception that ends stays in force", "Put the request back",
                 "Retiring a boundary is not built yet"):
        assert text in body
    aws.report([])
    assert len(aws.home.issues) == 2


def test_an_environment_taken_out_of_a_request_is_left_behind(aws):
    run_all(aws)
    drop(aws, "prod")
    assert aws.report([])[0] == 0
    assert list(issues(aws)) == [LEFT.format(PROD)]


def test_requests_that_cannot_be_read_leave_no_boundary_behind(aws):
    run_all(aws)
    drop(aws, "prod")
    (aws.company / "aws" / "requests" / "bad.yaml").write_text("app: [", encoding="utf-8")
    assert aws.report("")[0] == 1
    assert issues(aws) == {}


# ---- the factory cannot run ----

CANNOT = "The factory cannot run for aws"


@pytest.mark.parametrize("break_", [
    lambda doc: doc.update(factory_version="0.1.0"),
    lambda doc: doc.update(secret_setting=SECRET),
    lambda doc: doc.update(mirror={"factory_repo": "acme/other"}),
    None], ids=["release", "invalid", "mirror", "unreadable"])
def test_a_spec_that_cannot_be_used_opens_one_issue(aws, break_):
    run_all(aws)
    if break_:
        break_(aws.doc)
        aws.save()
    else:
        (aws.company / "aws" / "company.yaml").write_text(f"a: [{SECRET}", encoding="utf-8")
    code, _, err = aws.report([DEV])
    assert code == 1 and err
    (title, body), = issues(aws).items()
    assert title == CANNOT
    for word in (SECRET, "0.1.0", "secret_setting", "acme/other"):
        assert word not in body
    assert "`aws/company.yaml`" in body
    assert aws.report([DEV])[0] == 1
    assert len(aws.home.issues) == 1


@pytest.mark.parametrize("claim, value", [
    ("ref", "refs/heads/other"), ("event_name", "pull_request"),
    ("repository", "acme/orders")])
def test_a_run_that_may_not_apply_opens_no_issue(aws, claim, value):
    aws.doc["factory_version"] = "0.1.0"
    aws.save()
    aws.claims[claim] = value
    assert aws.report([DEV])[0] == 1
    assert aws.home.calls == [] and aws.team.calls == []


def test_an_issue_that_cannot_be_opened_is_a_problem_too(aws):
    aws.doc["factory_version"] = "0.1.0"
    aws.save()
    aws.home.refused["POST", "issues"] = 500
    code, _, err = aws.report([DEV])
    assert code == 1 and "factory_version: " in err and "GitHub: POST" in err


def test_report_takes_no_catalog(aws):
    code, _, err = aws.run("report", "--results", aws.tmp / "results", "--listed", "x",
                           catalog=True)
    assert code == 2 and "--catalog" in err
