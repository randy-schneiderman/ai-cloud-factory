"""The GCP detector, against sample output of gcloud. No test calls a cloud."""
import json
import subprocess
from pathlib import Path

import pytest

from cloud_factory.cli import main
from cloud_factory.detect import detect, gcp, runner
from cloud_factory.documents import parse_yaml
from cloud_factory.errors import SpecError

SAMPLES = Path(__file__).parent / "samples" / "detect" / "gcp"

ORGANIZATIONS = ("gcloud", "organizations", "list")
FOLDERS = ("gcloud", "resource-manager", "folders", "list")
PROJECTS = ("gcloud", "projects", "list")
BILLING = ("gcloud", "billing", "accounts", "list")
POLICIES = ("gcloud", "org-policies", "list")
SERVICES = ("gcloud", "services", "list")

APIS = [f"{name}.googleapis.com" for name in (
    "orgpolicy", "cloudbilling", "cloudresourcemanager", "serviceusage", "iam", "logging", "sts",
    "iamcredentials", "compute", "workloadidentity")]


def sample(name):
    return json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


class Fake:
    """A `run` that serves the sample files. A keyword replaces what one command returns."""

    def __init__(self, **replaced):
        self.calls = []
        self.returns = {
            ORGANIZATIONS: sample("organizations"), FOLDERS: sample("folders-none"),
            PROJECTS: sample("projects-factory"), BILLING: sample("billing-accounts"),
            POLICIES: [], SERVICES: sample("services"),
        }
        names = {"organizations": ORGANIZATIONS, "folders": FOLDERS, "projects": PROJECTS,
                 "billing": BILLING, "policies": POLICIES, "services": SERVICES}
        self.returns.update({names[key]: value for key, value in replaced.items()})

    def __call__(self, argv):
        self.calls.append(argv)
        (value,) = [value for prefix, value in self.returns.items()
                    if tuple(argv[:len(prefix)]) == prefix]
        if isinstance(value, Exception):
            raise value
        return value


def facts(**replaced):
    return gcp.facts(Fake(**replaced))


def text(found):
    return "\n".join(found.findings)


def test_only_listing_commands_are_allowed():
    assert set(gcp.READ_ONLY) == {ORGANIZATIONS, FOLDERS, PROJECTS, BILLING, POLICIES, SERVICES}
    assert all(prefix[-1] == "list" for prefix in gcp.READ_ONLY)


def test_every_command_passes_the_runner_and_asks_for_json(monkeypatch):
    fake, started = Fake(), []

    def process(argv, **kwargs):
        started.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(fake(argv)).encode(), b"")
    monkeypatch.setattr(subprocess, "run", process)
    detect("gcp", runner("gcp", pytest.fail))
    assert len(started) == 6
    assert all("--format=json" in argv for argv in started)
    organization = "--organization=123456789012"
    assert [argv for argv in started if organization in argv] == [
        argv for argv in started if tuple(argv[:-2]) in (FOLDERS, POLICIES)]


def test_empty_organization_is_new():
    found = facts()
    assert found.starting_point == "new"
    assert found.answers == {"root_id": "organizations/123456789012",
                             "billing_id": "000000-000000-000000"}
    assert "may not see" in text(found)
    assert "acme-factory" in text(found) and "confirm" in text(found)
    assert "1 project outside the organization" in text(found)
    assert "1 Apps Script project" in text(found)


@pytest.mark.parametrize("replaced", [
    {"folders": "folders-system", "projects": []},
    {"projects": []},
])
def test_no_project_or_only_the_system_folder_is_new(replaced):
    replaced = {key: sample(value) if isinstance(value, str) else value
                for key, value in replaced.items()}
    assert facts(**replaced).starting_point == "new"


def test_any_folder_or_second_project_means_existing():
    one_folder = facts(folders=sample("folders")[:1])
    assert one_folder.starting_point == "existing"
    two_projects = facts(projects=sample("projects"))
    assert two_projects.starting_point == "existing"
    everything = facts(folders=sample("folders"))
    assert "legacy (folders/345678901234), shared (folders/456789012345)" in text(everything)
    assert "system-gsuite" not in text(everything)
    # Which branch to build under is the person's choice.
    assert "parent_id" not in everything.answers and "parent_id" in text(everything)


def test_a_project_in_a_folder_is_a_second_project():
    # Its folder was not listed, which does not make it go away.
    assert facts(projects=sample("projects")).starting_point == "existing"
    lone = sample("projects")[1:]
    lone_and_factory = facts(projects=sample("projects-factory")[:1] + lone)
    assert lone_and_factory.starting_point == "existing"


def test_a_lone_project_in_a_folder_means_existing():
    found = facts(projects=sample("projects")[1:])
    assert found.starting_point == "existing"
    assert "example-web" in text(found) and "not listed" in text(found)
    assert "another organization" in text(found)
    assert "no folder" not in text(found) and "factory's own" not in text(found)


def test_a_project_in_a_listed_folder_is_not_called_unlisted():
    found = facts(folders=sample("folders"), projects=sample("projects"))
    assert "not listed" not in text(found)


@pytest.mark.parametrize("name", ["sys-prod", "sys-1234", "sys-0000000000000000000000000a"])
def test_a_project_named_like_apps_script_is_counted(name):
    projects = sample("projects")[1:]
    projects[0]["projectId"] = name
    found = facts(projects=projects)
    assert found.starting_point == "existing"
    assert name in text(found) and "Apps Script" not in text(found)


def test_long_lists_give_the_count_and_the_first_few():
    folders = [{"displayName": f"team{n:02}", "name": f"folders/{1000 + n}"} for n in range(40)]
    projects = [{"projectId": f"example-{n:02}", "projectNumber": str(n),
                 "parent": {"type": "folder", "id": "7"}} for n in range(300)]
    found = facts(folders=folders, projects=projects)
    assert "40 folders" in text(found) and "300 projects" in text(found)
    assert "team00 (folders/1000)" in text(found) and "example-00" in text(found)
    # Every folder is named, because parent_id is chosen from them. Projects are shortened.
    assert all(f"team{n:02} (folders/{1000 + n})" in text(found) for n in range(40))
    assert "example-299" not in text(found) and "and 295 more" in text(found)


NO_PROJECT = "No project was visible, which does not show there is none."


def test_no_visible_project_proves_nothing():
    assert NO_PROJECT in facts(projects=[]).findings
    assert NO_PROJECT not in facts().findings


def creating_a_folder(found):
    return [step for step in found.by_hand if "Create a folder" in step and "org.parent_id" in step]


@pytest.mark.parametrize("projects", ["projects", "lone"])
def test_existing_without_a_folder_to_choose_says_to_create_one(projects):
    seen = sample("projects")
    found = facts(projects=seen[1:] if projects == "lone" else seen)
    assert found.starting_point == "existing"
    assert creating_a_folder(found)


def test_no_folder_is_created_when_there_is_one_to_choose_or_none_is_needed():
    assert not creating_a_folder(facts(folders=sample("folders")))
    assert not creating_a_folder(facts())


def test_a_project_of_another_organization_is_not_counted():
    projects = sample("projects")
    projects[1]["parent"] = {"type": "organization", "id": "999999999999"}
    assert facts(projects=projects).starting_point == "new"


def test_a_deleted_project_is_not_counted():
    projects = sample("projects")
    projects[1]["lifecycleState"] = "DELETE_REQUESTED"
    assert facts(projects=projects).starting_point == "new"


def test_no_organization():
    fake = Fake(organizations=[])
    with pytest.raises(SpecError) as raised:
        gcp.facts(fake)
    (line,) = raised.value.problems
    assert "Cloud Identity" in line and "first" in line and "may not see" in line
    assert len(fake.calls) == 1


def test_several_organizations():
    fake = Fake(organizations=sample("organizations-several"))
    found = gcp.facts(fake)
    assert "example.com (organizations/123456789012)" in text(found)
    assert "example.org (organizations/210987654321)" in text(found)
    assert "root_id" not in found.answers and "parent_id" not in found.answers
    assert found.starting_point == "existing" and "until" in text(found)
    assert not any(tuple(call[:len(prefix)]) == prefix
                   for call in fake.calls for prefix in (FOLDERS, POLICIES))


def test_closed_billing_accounts_are_left_out():
    found = facts()
    assert found.answers["billing_id"] == "000000-000000-000000"
    assert "111111-111111-111111" not in text(found)


def test_several_open_billing_accounts_are_listed_and_none_chosen():
    accounts = sample("billing-accounts")
    accounts[1]["open"] = True
    found = facts(billing=accounts)
    assert "billing_id" not in found.answers
    assert "000000-000000-000000" in text(found) and "111111-111111-111111" in text(found)


@pytest.mark.parametrize("accounts", [[], sample("billing-accounts")[1:]])
def test_no_open_billing_account(accounts):
    found = facts(billing=accounts)
    assert "billing_id" not in found.answers
    assert "No open billing account" in text(found) and "may not see" in text(found)


def test_all_factory_apis_enabled():
    found = facts()
    assert found.by_hand == []
    assert "acme-factory" in [line for line in found.findings if "API" in line][0]


def test_missing_factory_apis_are_steps_by_hand():
    services = [service for service in sample("services")
                if service["config"]["name"] not in ("sts.googleapis.com",
                                                     "compute.googleapis.com")]
    (step,) = facts(services=services).by_hand
    assert "sts.googleapis.com, compute.googleapis.com" in step
    assert "iam.googleapis.com" not in step
    (step,) = facts(services=[]).by_hand
    assert all(api in step for api in APIS)


def test_apis_of_a_project_that_was_not_listed():
    found = facts(projects=[])
    assert "project number 111111111111" in text(found)


def test_existing_org_policies_are_findings():
    found = facts(policies=sample("org-policies"))
    line = next(line for line in found.findings if "iam.disableServiceAccountKeyCreation" in line)
    assert "gcp.resourceLocations" in line
    assert "folders" in text(found) and "not read" in text(found)
    assert "policies" not in found.answers and "allowed_regions" not in found.answers


def test_dry_run_policies_are_not_reported_as_set():
    rows = sample("org-policies")
    rows[0]["booleanPolicy"] = "DRY_RUN_SET"
    rows[1]["listPolicy"] = "LIVE_AND_DRY_RUN_SET"
    found = facts(policies=rows)
    (dry,) = [line for line in found.findings if "dry run" in line]
    assert "iam.disableServiceAccountKeyCreation" in dry and "not enforced" in dry
    assert "gcp.resourceLocations" not in dry
    (enforced,) = [line for line in found.findings if "already set" in line]
    assert "gcp.resourceLocations" in enforced
    assert "iam.disableServiceAccountKeyCreation" not in enforced


def test_only_dry_run_policies():
    rows = sample("org-policies")[:1]
    rows[0]["booleanPolicy"] = "DRY_RUN_SET"
    found = facts(policies=rows)
    assert "already set" not in text(found) and "dry run" in text(found)


def test_no_org_policy_on_the_organization():
    assert "No organization policy" in text(facts())


@pytest.mark.parametrize("command, says", [
    ("billing", "Billing accounts could not be read"),
    ("policies", "Organization policies could not be read"),
    ("services", "APIs could not be checked"),
])
def test_what_cannot_be_read_is_a_finding(command, says):
    # Each of these fails while an API or the gcloud project is not set up yet.
    found = facts(**{command: SpecError([f"gcloud {command}: failed"])})
    assert says in text(found) and f"gcloud {command}: failed" in text(found)
    assert found.answers["root_id"] == "organizations/123456789012"
    if command == "billing":
        assert "billing_id" not in found.answers
    if command == "services":
        (step,) = found.by_hand
        assert step.startswith("Check") and all(api in step for api in APIS)


@pytest.mark.parametrize("command", ["organizations", "folders", "projects"])
def test_without_the_tree_there_is_no_result(command):
    with pytest.raises(SpecError):
        facts(**{command: SpecError(["failed"])})


def test_the_command_line(monkeypatch, capsys):
    fake = Fake()
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: subprocess.CompletedProcess(
        argv, 0, json.dumps(fake(argv)).encode(), b""))
    assert main(["detect", "gcp"]) == 0
    assert parse_yaml(capsys.readouterr().out) == {
        "cloud": "gcp", "starting_point": "new", "root_id": "organizations/123456789012",
        "billing_id": "000000-000000-000000"}
