"""What an AWS organization already has. See the package's docstring for the two names."""
from ..errors import SpecError
from . import Detection, Run

READ_ONLY = (
    ("aws", "sts", "get-caller-identity"),
    ("aws", "organizations", "describe-organization"),
    ("aws", "organizations", "list-roots"),
    ("aws", "organizations", "list-organizational-units-for-parent"),
    ("aws", "organizations", "list-accounts"),
    ("aws", "organizations", "list-policies"),
    ("aws", "controltower", "list-landing-zones"),
    ("aws", "sso-admin", "list-instances"),
)

# Control Tower and IAM Identity Center answer only for the region asked, so each of these is
# asked: the regions every account has on. Regions that must be opted in to are not.
REGIONS = (
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "ca-central-1", "sa-east-1",
    "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1", "eu-north-1", "ap-south-1",
    "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-southeast-1", "ap-southeast-2")

POLICY_TYPES = ("SERVICE_CONTROL_POLICY", "S3_POLICY")  # what the factory attaches

_IDENTITY_CENTER = ("Turn on IAM Identity Center (an organization instance) in the region of the "
                    "factory's state bucket")


def _read(run, *command):
    return run(["aws", *command, "--output", "json"])


def _by_region(run, *command, key, first_only=False):
    """The regions where `command` lists something, and the error of each that was not read."""
    seen, unread = [], {}
    for region in REGIONS:
        try:
            listed = _read(run, *command, "--region", region)[key]
        except SpecError as error:
            unread[region] = error.problems[0]
            continue
        if listed:
            seen.append(region)
            if first_only:
                break
    return seen, unread


def _unread(what, unread):
    return (f"{what} could not be read in {', '.join(unread)}. "
            f"The first error: {next(iter(unread.values()))}")


def _no_organization(account):
    return Detection(
        "new", {},
        [f"Account {account} is not in an organization. An organization created from it makes it "
         "the management account, which is then org.billing_id."],
        ["Create an organization with all features in the account that will manage it",
         *(f"Enable the {kind} policy type on the organization root" for kind in POLICY_TYPES),
         _IDENTITY_CENTER,
         "Run detect again"])


def facts(run: Run) -> Detection:
    account = _read(run, "sts", "get-caller-identity")["Account"]
    try:
        organization = _read(run, "organizations", "describe-organization")["Organization"]
    except SpecError as error:
        if "AWSOrganizationsNotInUseException" not in str(error):
            raise
        return _no_organization(account)
    management = organization["MasterAccountId"]
    if account != management:
        raise SpecError([f"detect aws: you are signed in to account {account}, but the "
                         f"organization's management account is {management}; sign in to "
                         f"{management}"])

    findings, by_hand = [], []
    answers = {"billing_id": management}
    all_features = organization.get("FeatureSet") == "ALL"
    if not all_features:
        by_hand.append("Enable all features in the organization; with consolidated billing only, "
                       "it takes no policies")

    roots = _read(run, "organizations", "list-roots")["Roots"]
    root = roots[0]["Id"]
    answers["root_id"] = root
    enabled = {policy["Type"] for policy in roots[0].get("PolicyTypes", [])
               if policy["Status"] == "ENABLED"}
    by_hand += [f"Enable the {kind} policy type on the organization root {root}"
                for kind in POLICY_TYPES if kind not in enabled]

    units = _read(run, "organizations", "list-organizational-units-for-parent",
                  "--parent-id", root)["OrganizationalUnits"]
    accounts = _read(run, "organizations", "list-accounts")["Accounts"]
    starting_point = "existing" if units or len(accounts) > 1 else "new"

    policies = []
    if all_features and "SERVICE_CONTROL_POLICY" in enabled:
        listed = _read(run, "organizations", "list-policies",
                       "--filter", "SERVICE_CONTROL_POLICY")["Policies"]
        policies = [policy["Name"] for policy in listed if not policy["AwsManaged"]]
    if policies:
        findings.append(f"The organization has its own service control policies: "
                        f"{', '.join(policies)}. Check that they do not block the factory.")

    zones, zones_unread = _by_region(run, "controltower", "list-landing-zones",
                                     key="landingZones", first_only=True)
    # Control Tower names its own policies so, which shows it also where no region did.
    governed = bool(zones) or any(name.startswith("aws-guardrails-") for name in policies)
    if governed:
        where = f"its landing zone is in {zones[0]}" if zones else "seen from its policies"
        findings.append(
            f"AWS Control Tower is set up ({where}). The factory builds only in a branch that "
            "Control Tower does not govern. Detect cannot tell which OUs it governs, so it "
            "suggests no org.parent_id. If there is no ungoverned branch and you cannot make "
            "one, stop: the factory cannot build in this organization.")
        by_hand.append("Choose or create an OU that is not registered with Control Tower, and "
                       "give it as org.parent_id")
    else:
        read = [region for region in REGIONS if region not in zones_unread]
        seen = (f"No Control Tower landing zone was seen in {', '.join(read)}. It may be set up "
                "in other regions" if read else "Whether Control Tower is set up was not seen")
        findings.append(f"{seen}; if it is, org.parent_id must be a branch it does not govern.")
    if zones_unread and not zones:
        findings.append(_unread("Control Tower", zones_unread))

    if units:
        findings.append("Top-level OUs: "
                        + ", ".join(f"{unit['Name']} ({unit['Id']})" for unit in units) + ".")
    if starting_point == "existing" and not governed:
        findings.append("Detect suggests no org.parent_id: choose the OU the factory builds under.")
        if not units:
            by_hand.append("Create an OU for the factory to build under, and give it as "
                           "org.parent_id")

    homes, unread = _by_region(run, "sso-admin", "list-instances", key="Instances")
    if len(homes) == 1 and not unread:
        answers["state_region"] = homes[0]
        findings.append(f"IAM Identity Center is on in {homes[0]}, so the factory's state bucket "
                        "must be there too.")
    elif homes:
        findings.append(f"IAM Identity Center was seen in {', '.join(homes)}. Give its home "
                        "region as factory_state.region.")
    elif len(unread) < len(REGIONS):
        findings.append("No IAM Identity Center instance was seen in the regions read. Regions "
                        "that must be opted in to were not checked.")
        by_hand.append(f"{_IDENTITY_CENTER}, unless it is on in a region not checked")
    else:
        by_hand.append("Check that IAM Identity Center is on, and in which region")
    if unread:
        findings.append(_unread("IAM Identity Center", unread))

    return Detection(starting_point, answers, findings, by_hand)
