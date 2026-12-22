"""The AWS detector, fed made-up output in the AWS CLI's shape. No test calls a cloud."""
import json
import subprocess
from importlib import resources
from types import SimpleNamespace

import pytest

from cloud_factory.cli import main
from cloud_factory.detect import aws, detect, runner
from cloud_factory.documents import load_yaml, parse_yaml
from cloud_factory.errors import SpecError

from conftest import SAMPLES

DEFAULTS = {
    "sts get-caller-identity": "caller-identity",
    "organizations describe-organization": "organization",
    "organizations list-roots": "roots",
    "organizations list-organizational-units-for-parent": "units-none",
    "organizations list-accounts": "accounts-one",
    "organizations list-policies": "policies",
    "controltower list-landing-zones": "landing-zones-none",
    "sso-admin list-instances": "instances-none",
}
IDENTITY_CENTER = "sso-admin list-instances"
CONTROL_TOWER = "controltower list-landing-zones"
NOT_IN_USE = SpecError(
    ["aws organizations describe-organization: failed (An error occurred "
     "(AWSOrganizationsNotInUseException) when calling the DescribeOrganization operation: "
     "Your account is not a member of an organization.)"])
DENIED = SpecError(["aws: failed (AccessDeniedException)"])


def fake(*, at=None, **changes):
    """A `run` that serves samples. `changes` replace one by the operation's name, with `_`
    for `-`; `at` maps (command, region) to another, the region None meaning every region."""
    served = dict(DEFAULTS)
    for name, value in changes.items():
        (key,) = [key for key in served if key.split()[1] == name.replace("_", "-")]
        served[key] = value
    calls = []

    def run(argv):
        calls.append(argv)
        command = " ".join(argv[1:3])
        region = argv[argv.index("--region") + 1] if "--region" in argv else None
        answer = served[command]
        for where in ((command, None), (command, region)):
            answer = (at or {}).get(where, answer)
        if isinstance(answer, SpecError):
            raise answer
        if isinstance(answer, str):
            path = SAMPLES / "detect" / "aws" / f"{answer}.json"
            return json.loads(path.read_text(encoding="utf-8"))
        return answer

    run.calls = calls
    return run


def text(lines):
    return "\n".join(lines)


def home(region="eu-west-1"):
    return {(IDENTITY_CENTER, region): "instances"}


def test_empty_organization_is_new():
    found = aws.facts(fake(at=home()))
    assert found.starting_point == "new"
    assert found.answers == {"root_id": "r-ab12", "billing_id": "111122223333",
                             "state_region": "eu-west-1"}
    assert found.by_hand == []


@pytest.mark.parametrize("changes", [{"list_organizational_units_for_parent": "units"},
                                     {"list_accounts": "accounts-two"}])
def test_any_ou_or_second_account_means_existing(changes):
    found = aws.facts(fake(**changes))
    assert found.starting_point == "existing"
    assert "parent_id" not in found.answers
    assert "org.parent_id" in text(found.findings + found.by_hand)


def test_the_top_level_ous_are_listed_to_choose_from():
    found = aws.facts(fake(list_organizational_units_for_parent="units"))
    assert "Security (ou-ab12-11111111), Sandbox (ou-ab12-22222222)" in text(found.findings)


def test_existing_without_an_ou_needs_one_made():
    found = aws.facts(fake(list_accounts="accounts-two"))
    assert "Create an OU" in text(found.by_hand)


@pytest.mark.parametrize("run", [
    fake(at={(CONTROL_TOWER, "eu-west-1"): "landing-zones"},
         list_organizational_units_for_parent="units"),
    # Its home region was not asked, but its policies show.
    fake(list_policies="policies-control-tower", list_organizational_units_for_parent="units"),
])
def test_control_tower_is_reported(run):
    found = aws.facts(run)
    said = text(found.findings)
    assert "Control Tower" in said
    assert "does not govern" in said and "stop" in said
    assert "parent_id" not in found.answers
    assert "not registered with Control Tower" in text(found.by_hand)


def test_control_tower_that_was_not_seen_is_not_ruled_out():
    found = aws.facts(fake())
    said = text(found.findings)
    assert "No Control Tower landing zone was seen" in said
    assert "us-east-1" in said and "other regions" in said


def test_a_region_that_cannot_be_read_is_named():
    found = aws.facts(fake(at={(CONTROL_TOWER, "eu-west-3"): DENIED}))
    assert "Control Tower could not be read in eu-west-3" in text(found.findings)


def test_missing_policy_types_are_steps_by_hand():
    found = aws.facts(fake(list_roots="roots-no-policy-types"))
    steps = text(found.by_hand)
    assert "SERVICE_CONTROL_POLICY" in steps and "S3_POLICY" in steps and "r-ab12" in steps


def test_a_policy_type_still_being_enabled_is_a_step():
    roots = {"Roots": [{"Id": "r-ab12", "PolicyTypes": [
        {"Type": "SERVICE_CONTROL_POLICY", "Status": "ENABLED"},
        {"Type": "S3_POLICY", "Status": "PENDING_ENABLE"}]}]}
    steps = text(aws.facts(fake(list_roots=roots)).by_hand)
    assert "S3_POLICY" in steps and "SERVICE_CONTROL_POLICY" not in steps


def test_only_consolidated_billing_is_a_step_by_hand():
    organization = {"Organization": {"MasterAccountId": "111122223333",
                                     "FeatureSet": "CONSOLIDATED_BILLING"}}
    run = fake(describe_organization=organization, list_roots="roots-no-policy-types")
    assert "all features" in text(aws.facts(run).by_hand)
    assert not any("list-policies" in argv for argv in run.calls)


def test_own_service_control_policies_are_reported():
    said = text(aws.facts(fake(list_policies="policies-own")).findings)
    assert "deny-other-regions" in said and "FullAWSAccess" not in said


def test_no_identity_center_is_a_step_by_hand():
    found = aws.facts(fake())
    assert "IAM Identity Center" in text(found.by_hand)
    assert "No IAM Identity Center instance was seen" in text(found.findings)
    assert "state_region" not in found.answers


def test_identity_center_that_cannot_be_read_is_not_called_missing():
    found = aws.facts(fake(at={(IDENTITY_CENTER, None): DENIED}))
    said = text(found.findings)
    assert "could not be read" in said and "AccessDeniedException" in said
    assert "No IAM Identity Center instance was seen" not in said
    assert "Check that IAM Identity Center is on" in text(found.by_hand)
    assert "state_region" not in found.answers


@pytest.mark.parametrize("region", ["eu-west-1", "ap-southeast-2"])
def test_identity_center_region_becomes_state_region(region):
    found = aws.facts(fake(at=home(region)))
    assert found.answers["state_region"] == region
    assert "Identity Center" not in text(found.by_hand)


def test_identity_center_in_two_regions_is_not_guessed():
    found = aws.facts(fake(at={**home("eu-west-1"), **home("us-west-2")}))
    assert "state_region" not in found.answers
    assert "us-west-2" in text(found.findings) and "eu-west-1" in text(found.findings)


def test_identity_center_region_is_not_guessed_when_a_region_is_unread():
    found = aws.facts(fake(at={**home(), (IDENTITY_CENTER, "us-east-1"): DENIED}))
    assert "state_region" not in found.answers
    assert "eu-west-1" in text(found.findings) and "us-east-1" in text(found.findings)


def test_not_the_management_account():
    run = fake(get_caller_identity="caller-identity-member")
    with pytest.raises(SpecError) as raised:
        aws.facts(run)
    (problem,) = raised.value.problems
    assert "444455556666" in problem and "111122223333" in problem
    assert len(run.calls) == 2  # nothing else is read


def test_an_account_in_no_organization():
    found = aws.facts(fake(describe_organization=NOT_IN_USE))
    assert found.starting_point == "new"
    assert found.answers == {}
    assert "not in an organization" in text(found.findings)
    steps = text(found.by_hand)
    for needed in ("Create an organization", "SERVICE_CONTROL_POLICY", "S3_POLICY",
                   "IAM Identity Center"):
        assert needed in steps


def test_another_failure_to_read_the_organization_is_not_no_organization():
    with pytest.raises(SpecError, match="AccessDenied"):
        aws.facts(fake(describe_organization=DENIED))


def test_only_allowed_commands_run_and_print_json(monkeypatch):
    serve = fake(at=home(), list_organizational_units_for_parent="units")

    def process(argv, **kwargs):
        assert argv[-2:] == ["--output", "json"]
        return SimpleNamespace(returncode=0, stderr=b"", stdout=json.dumps(serve(argv)).encode())

    monkeypatch.setattr(subprocess, "run", process)
    assert detect("aws", runner("aws", pytest.fail)).answers["state_region"] == "eu-west-1"
    ran = {tuple(argv[:3]) for argv in serve.calls}
    assert ran == set(aws.READ_ONLY)
    assert all(argv[2].startswith(("get-", "describe-", "list-")) for argv in serve.calls)


def test_the_command_prints_answers_to_real_questions(monkeypatch, capsys):
    serve = fake(at=home())
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: SimpleNamespace(
        returncode=0, stderr=b"", stdout=json.dumps(serve(argv)).encode()))
    assert main(["detect", "aws"]) == 0
    answers = parse_yaml(capsys.readouterr().out)
    with resources.as_file(resources.files("cloud_factory") / "data" / "questions.yaml") as path:
        assert set(answers) <= {q["id"] for q in load_yaml(path)["questions"]}
    assert answers == {"cloud": "aws", "starting_point": "new", "root_id": "r-ab12",
                       "billing_id": "111122223333", "state_region": "eu-west-1"}


def test_control_tower_that_cannot_be_read_at_all():
    said = text(aws.facts(fake(at={(CONTROL_TOWER, None): DENIED})).findings)
    assert "Whether Control Tower is set up was not seen" in said
    assert "No Control Tower landing zone was seen" not in said
    assert "does not govern" in said
