"""What an Azure tenant already has. Written from the CLI's documented output, not proven live."""
from ..errors import SpecError
from . import Detection

_SHOW = ("az", "account", "show")
_SUBSCRIPTIONS = ("az", "account", "list")
# Without --no-register, this command registers a resource provider in the subscription.
_GROUPS = ("az", "account", "management-group", "list", "--no-register")
_BILLING = ("az", "billing", "account", "list")
_POLICIES = ("az", "policy", "assignment", "list")

READ_ONLY = (_SHOW, _SUBSCRIPTIONS, _GROUPS, _BILLING, _POLICIES)

_GROUP_ID = "/providers/Microsoft.Management/managementGroups/"
# The agreements under which subscriptions can be created, and where each one creates them.
_SCOPES = {"EnterpriseAgreement": "/enrollmentAccounts/<id>",
           "MicrosoftCustomerAgreement": "/billingProfiles/<id>/invoiceSections/<id>"}


def _read(run, command, *arguments):
    return run([*command, *arguments, "--output", "json"])


def _tenant_shape(run, tenant, root, findings, by_hand):
    """"new" or "existing". Without proof that the tenant is empty, "existing"."""
    # `az account list` prints [] also when nobody is signed in: `account show` ran first.
    # An account without a subscription is listed under the tenant's own ID.
    subscriptions = [s for s in _read(run, _SUBSCRIPTIONS, "--all")
                     if s.get("tenantId") == tenant and s["id"] != tenant]
    try:
        groups = _read(run, _GROUPS)
    except SpecError as error:
        groups = []
        findings.append(f"The management groups could not be read ({error.problems[0]}).")
    sees_root = any(group["name"] == tenant for group in groups)
    others = [group for group in groups if group["name"] != tenant]
    if not sees_root:
        by_hand.append(
            f"Get read access to the root management group {root}. A Global Administrator can "
            "elevate access: in the console, Entra ID > Properties > Access management for Azure "
            "resources, or `az rest --method post --url "
            "\"/providers/Microsoft.Authorization/elevateAccess?api-version=2016-07-01\"`. Then "
            "give yourself Reader on that group, turn elevated access off, sign in again and run "
            "detect again. A tenant that never used management groups has no root group until "
            "Management groups is opened in the console.")
    if others:
        names = ", ".join(f"{g['name']} ({g.get('displayName')})" for g in others)
        findings.append(f"Management groups below the root: {names}.")
    if others or len(subscriptions) > 1:
        findings.append(f"Read {len(subscriptions)} subscriptions. The factory builds only under "
                        "parent_id, the management group you choose for it.")
        return "existing"
    if not sees_root:
        findings.append("detect cannot tell whether this tenant is new, because it cannot see the "
                        "root management group. It suggests existing, the careful choice.")
        return "existing"
    return "new"


def _field(item, name):
    return item.get(name) or (item.get("properties") or {}).get(name)


def _items(value):
    """A list the CLI may give as it is, or under `value`."""
    return (value.get("value") if isinstance(value, dict) else value) or []


def _scopes(account):
    """The places under a billing account where subscriptions can be created."""
    agreement = _field(account, "agreementType")
    if agreement == "EnterpriseAgreement":
        return [scope["id"] for scope in _items(_field(account, "enrollmentAccounts"))]
    if agreement == "MicrosoftCustomerAgreement":
        return [section["id"]
                for profile in _items(_field(account, "billingProfiles"))
                for section in _items(_field(profile, "invoiceSections"))]
    return []


def _billing(run, answers, findings, by_hand):
    try:
        try:
            accounts = _read(run, _BILLING, "--expand",
                             "billingProfiles,billingProfiles/invoiceSections")
        except SpecError:
            accounts = _read(run, _BILLING)
    except SpecError as error:
        accounts = []
        findings.append(f"The billing accounts could not be read ({error.problems[0]}).")
    if not accounts:
        findings.append("No billing account is visible, so billing_id is not suggested.")
        by_hand.append("Find the billing account in the console under Cost Management + Billing, "
                       "or ask someone with a billing role, and answer billing_id.")
        return
    for account in accounts:
        agreement = _field(account, "agreementType")
        line = f"Billing account {account['id']} ({agreement or 'agreement unknown'})"
        scopes = _scopes(account)
        if scopes:
            line += f": subscriptions can be created under {', '.join(scopes)}."
        elif agreement in _SCOPES:
            line += (": no place to create subscriptions is visible. billing_id is "
                     f"{account['id']}{_SCOPES[agreement]}, or the account alone if a person "
                     "supplies each subscription.")
        elif agreement:
            line += (": the factory cannot create subscriptions under it, so each request must "
                     "supply an empty one as existing_id.")
        else:
            line += "."
        findings.append(line)
    if len(accounts) > 1:
        findings.append("There are several billing accounts. Choose one for billing_id.")
        return
    agreement = _field(accounts[0], "agreementType")
    scopes = _scopes(accounts[0])
    if len(scopes) == 1:
        answers["billing_id"] = scopes[0]
    elif agreement and agreement not in _SCOPES:
        answers["billing_id"] = accounts[0]["id"]


def _root_policies(run, root, findings):
    try:
        assignments = _read(run, _POLICIES, "--scope", root)
    except SpecError as error:
        findings.append(f"The root group's policies could not be read ({error.problems[0]}).")
        return
    others = []
    for assignment in assignments:
        name = assignment.get("displayName") or assignment["name"]
        # The parameter of the built-in "Allowed locations" policies.
        allowed = (assignment.get("parameters") or {}).get("listOfAllowedLocations")
        if not allowed:
            others.append(name)
            continue
        line = (f"The root group's policy \"{name}\" allows only these locations: "
                f"{', '.join(allowed.get('value') or [])}. allowed_regions must be among them.")
        if assignment.get("enforcementMode") == "DoNotEnforce":
            line += " It is not enforced now."
        findings.append(line)
    if others:
        findings.append(f"Other policies on the root group, which may conflict with the "
                        f"guardrails: {', '.join(others)}.")


def facts(run) -> Detection:
    tenant = _read(run, _SHOW)["tenantId"]
    root = _GROUP_ID + tenant
    findings = [f"Read tenant {tenant}, the one az is signed in to."]
    by_hand = []
    answers = {"root_id": root}
    starting_point = _tenant_shape(run, tenant, root, findings, by_hand)
    _billing(run, answers, findings, by_hand)
    _root_policies(run, root, findings)
    return Detection(starting_point, answers, findings, by_hand)
