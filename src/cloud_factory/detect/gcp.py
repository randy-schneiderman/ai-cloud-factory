"""What a Google Cloud organization already has. Not proven against a live organization."""
import re

from ..errors import SpecError
from . import Detection

ORGANIZATIONS = ("gcloud", "organizations", "list")
FOLDERS = ("gcloud", "resource-manager", "folders", "list")
PROJECTS = ("gcloud", "projects", "list")
BILLING = ("gcloud", "billing", "accounts", "list")
POLICIES = ("gcloud", "org-policies", "list")
SERVICES = ("gcloud", "services", "list")

READ_ONLY = (ORGANIZATIONS, FOLDERS, PROJECTS, BILLING, POLICIES, SERVICES)

# The APIs of first-time setup, in docs/contracts.md.
_APIS = tuple(f"{name}.googleapis.com" for name in (
    "orgpolicy", "cloudbilling", "cloudresourcemanager", "serviceusage", "iam", "logging", "sts",
    "iamcredentials", "compute", "workloadidentity"))

# Google makes this folder itself, for the projects behind Apps Script.
_SYSTEM_FOLDER = "system-gsuite"
_SCRIPT_ID = re.compile(r"sys-[0-9]{26}")

_SHOWN = 5  # names given of a long list


def _list(run, command, *options):
    return run([*command, *options, "--format=json"])


def _number(name):
    """The last part of a resource name, such as the number in `folders/123`."""
    return name.rsplit("/", 1)[-1]


def _named(resources):
    return ", ".join(f"{one.get('displayName', '?')} ({one['name']})" for one in resources)


def _first(names):
    more = len(names) - _SHOWN
    return ", ".join(names[:_SHOWN]) + (f" and {more} more" if more > 0 else "")


def _projects(projects, organization):
    """The projects of the organization, those of Apps Script, and those outside it."""
    inside, scripts, outside = [], [], []
    for project in projects:
        if project.get("lifecycleState", "ACTIVE") != "ACTIVE":
            continue
        parent = project.get("parent") or {}
        if parent.get("type") == "folder":
            # The list does not say which organization a folder is in, so it counts.
            (scripts if _SCRIPT_ID.fullmatch(project["projectId"]) else inside).append(project)
        elif parent.get("type") == "organization" and str(parent.get("id")) == organization:
            inside.append(project)
        else:
            outside.append(project)
    return inside, scripts, outside


def _count(projects, kind="project"):
    return f"{len(projects)} {kind}{'' if len(projects) == 1 else 's'}"


def _tree(run, organization, projects, findings, by_hand):
    """The starting point of the one organization."""
    number = _number(organization["name"])
    listed = _list(run, FOLDERS, f"--organization={number}")
    folders = [folder for folder in listed if folder.get("displayName") != _SYSTEM_FOLDER]
    inside, scripts, outside = _projects(projects, number)
    if scripts:
        findings.append(f"Not counted: {_count(scripts, 'Apps Script project')}, which Google "
                        "keeps in a system folder.")
    if outside:
        findings.append(f"Not counted: {_count(outside)} outside the organization.")
    if folders:
        # All of them: parent_id is chosen from these.
        findings.append(f"{_count(folders, 'folder')} directly under the organization: "
                        f"{_named(folders)}. Folders inside them were not read.")
    if inside:
        ids = [project["projectId"] for project in inside]
        findings.append(f"{_count(inside)} seen in the organization: {_first(ids)}.")
    else:
        findings.append("No project was visible, which does not show there is none.")
    in_folders = [project for project in inside if project["parent"]["type"] == "folder"]
    seen = {_number(folder["name"]) for folder in listed}
    unlisted = [project["projectId"] for project in in_folders
                if str(project["parent"].get("id")) not in seen]
    if unlisted:
        findings.append(f"{_count(unlisted)} in a folder that was not listed: {_first(unlisted)}. "
                        "Such a folder may be inside another one, or belong to another "
                        "organization.")
    if folders or in_folders or len(inside) > 1:
        findings.append("This looks like an organization in use. Choose the folder the factory "
                        "builds under and give it as parent_id, such as folders/123456789012.")
        if not folders:
            by_hand.append("Create a folder for the factory to build under, and give it as "
                           "org.parent_id.")
        return "existing"
    if inside:
        findings.append("The one project is taken to be the factory's own; confirm that it is. "
                        "If it is not, the starting point is existing.")
    findings.append("Suggested as new: no folder and no second project were seen. Folders and "
                    "projects you may not see are not listed, so confirm that there are none.")
    return "new"


def _billing(run, answers, findings):
    try:
        accounts = _list(run, BILLING)
    except SpecError as error:
        findings.append(f"Billing accounts could not be read: {error}")
        return
    # gcloud leaves `open` out of a closed account.
    accounts = [account for account in accounts if account.get("open")]
    ids = [_number(account["name"]) for account in accounts]
    named = ", ".join(f"{account.get('displayName', '?')} ({_number(account['name'])})"
                      for account in accounts)
    if len(ids) == 1:
        answers["billing_id"] = ids[0]
        findings.append(f"Billing account suggested: {named}, the only open one you can see.")
    elif ids:
        findings.append(f"Several open billing accounts, so none was chosen: {named}.")
    else:
        findings.append("No open billing account was seen. You may not see all of them; ask who "
                        "manages billing.")


def _policies(run, organization, findings):
    try:
        policies = _list(run, POLICIES, f"--organization={_number(organization['name'])}")
    except SpecError as error:
        findings.append(f"Organization policies could not be read: {error}")
        return
    # Each row says SET, DRY_RUN_SET, LIVE_AND_DRY_RUN_SET or - for both kinds of rule.
    names, dry_run = [], []
    for row in policies:
        states = {row.get("listPolicy"), row.get("booleanPolicy")}
        only_dry_run = "DRY_RUN_SET" in states and not states & {"SET", "LIVE_AND_DRY_RUN_SET"}
        (dry_run if only_dry_run else names).append(row["constraint"])
    if dry_run:
        findings.append("Organization policies only in dry run on the organization, so not "
                        f"enforced: {', '.join(dry_run)}.")
    if names:
        findings.append(f"Organization policies already set on the organization: "
                        f"{', '.join(names)}. What is below it inherits them unless it sets "
                        "its own.")
    elif not dry_run:
        findings.append("No organization policy was seen on the organization itself.")
    findings.append("Policies set on folders and projects were not read.")


def _apis(run, projects, findings, by_hand):
    """Which APIs of first-time setup are off in the project gcloud is set to."""
    try:
        services = _list(run, SERVICES, "--enabled")
    except SpecError as error:
        findings.append(f"APIs could not be checked: {error}")
        by_hand.append("Check that these APIs are enabled in the project the factory's identity "
                       f"runs from: {', '.join(_APIS)}.")
        return
    enabled = {_number(service["name"]) for service in services}
    # The list names its project by number only.
    number = _number(services[0].get("parent", "")) if services else ""
    ids = {str(project.get("projectNumber")): project["projectId"] for project in projects}
    project = ids.get(number) or (f"project number {number}" if number else "an unnamed project")
    findings.append(f"APIs were checked in {project}, the project gcloud is set to. If the "
                    "factory's identity runs from another one, check that one instead.")
    missing = [api for api in _APIS if api not in enabled]
    if missing:
        by_hand.append("Enable these APIs in the project the factory's identity runs from: "
                       f"{', '.join(missing)}.")


def facts(run) -> Detection:
    organizations = _list(run, ORGANIZATIONS)
    if not organizations:
        raise SpecError(["gcloud shows no organization; set up Cloud Identity or Google "
                         "Workspace first. If the company has one, you may not see it: sign in "
                         "as someone who may"])
    projects = _list(run, PROJECTS)
    answers, findings, by_hand = {}, [], []
    if len(organizations) == 1:
        (organization,) = organizations
        answers["root_id"] = organization["name"]
        starting_point = _tree(run, organization, projects, findings, by_hand)
        _policies(run, organization, findings)
    else:
        starting_point = "existing"
        findings.append(f"Several organizations, so none was chosen: {_named(organizations)}. "
                        "Give the right one as root_id.")
        findings.append("The starting point is set to existing, the cautious choice, until you "
                        "say which organization. Folders and organization policies were not "
                        "read.")
    _billing(run, answers, findings)
    _apis(run, projects, findings, by_hand)
    return Detection(starting_point, answers, findings, by_hand)
