"""`detect` on Azure, from sample output of `az`. No test calls a cloud."""
import copy
import json
import sys
from pathlib import Path

import pytest

from cloud_factory.cli import main
from cloud_factory.detect.azure import READ_ONLY, facts
from cloud_factory.documents import parse_yaml
from cloud_factory.errors import SpecError

SAMPLES = Path(__file__).parent / "samples" / "detect" / "azure"
TENANT = "00000000-0000-0000-0000-000000000000"
ROOT = f"/providers/Microsoft.Management/managementGroups/{TENANT}"
BILLING = "/providers/Microsoft.Billing/billingAccounts/"

SHOW = ("az", "account", "show")
SUBSCRIPTIONS = ("az", "account", "list")
GROUPS = ("az", "account", "management-group", "list")
ACCOUNTS = ("az", "billing", "account", "list")
POLICIES = ("az", "policy", "assignment", "list")


def sample(name):
    return json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def fails(argv):
    return SpecError([f"{' '.join(argv)}: failed (AuthorizationFailed)"])


class Az:
    """A `run` that answers from sample files. A value that is None makes the command fail."""

    def __init__(self, subscriptions="subscriptions-one", groups="groups-root",
                 billing="billing-ea", policies=None):
        self.answers = {
            SHOW: sample("account-show"),
            SUBSCRIPTIONS: None if subscriptions is None else sample(subscriptions),
            GROUPS: None if groups is None else sample(groups),
            ACCOUNTS: None if billing is None else sample(billing),
            POLICIES: [] if policies is None else sample(policies),
        }
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        assert argv[-2:] == ["--output", "json"]
        (prefix,) = [p for p in READ_ONLY if tuple(argv[:len(p)]) == p]
        answer = self.answers[next(k for k in self.answers if prefix[:len(k)] == k)]
        if answer is None:
            raise fails(argv)
        if prefix == ACCOUNTS:
            expand = argv[argv.index("--expand") + 1].split(",") if "--expand" in argv else []
            answer = [only_expanded(account, expand) for account in answer]
        return answer


def only_expanded(account, expand):
    """The account as the CLI gives it: the expanded fields only when they were asked for."""
    account = copy.deepcopy(account)
    for holder in (account, account.get("properties", {})):
        if "enrollmentAccounts" not in expand:
            holder.pop("enrollmentAccounts", None)
        if "billingProfiles" not in expand:
            holder.pop("billingProfiles", None)
        elif "billingProfiles/invoiceSections" not in expand:
            for profile in holder.get("billingProfiles", {}).get("value", []):
                profile.pop("invoiceSections", None)
    return account


def said(lines, *words):
    return [line for line in lines if all(word in line for word in words)]


def test_read_only_commands():
    assert set(READ_ONLY) == {SHOW, SUBSCRIPTIONS, ACCOUNTS, POLICIES,
                              # Without the option, az registers a resource provider.
                              GROUPS + ("--no-register",)}


def test_signed_in_is_checked_first():
    az = Az()
    facts(az)
    assert tuple(az.calls[0][:3]) == SHOW

    def not_signed_in(argv):
        assert tuple(argv[:3]) == SHOW
        raise fails(argv)
    with pytest.raises(SpecError):
        facts(not_signed_in)


@pytest.mark.parametrize("subscriptions", ["subscriptions-one", "subscriptions-other-tenant"])
def test_empty_tenant_is_new(subscriptions):
    found = facts(Az(subscriptions))
    assert found.starting_point == "new"
    assert found.answers["root_id"] == ROOT
    assert "parent_id" not in found.answers
    assert found.by_hand == []
    (finding,) = said(found.findings, "Read 1 subscription")
    assert "only if" in finding and "Reader" in finding and "Management Group Reader" in finding
    assert "does not hold if a command reported a problem refreshing" in finding


@pytest.mark.parametrize("subscriptions", ["subscriptions-none", "empty"])
def test_no_visible_subscription_proves_nothing(subscriptions):
    az = Az()
    az.answers[SUBSCRIPTIONS] = [] if subscriptions == "empty" else sample(subscriptions)
    found = facts(az)
    assert found.starting_point == "existing"
    assert said(found.findings, "cannot tell", "no subscription")


def test_subscriptions_are_read_fresh():
    az = Az()
    facts(az)
    (call,) = [argv for argv in az.calls if tuple(argv[:3]) == SUBSCRIPTIONS]
    assert "--all" in call and "--refresh" in call


@pytest.mark.parametrize("groups", ["groups-root", "groups-tree"])
def test_subscriptions_that_cannot_be_refreshed_are_never_new(groups):
    found = facts(Az(subscriptions=None, groups=groups))
    assert found.starting_point == "existing"
    assert said(found.findings, "subscriptions could not be read", "AuthorizationFailed")
    assert bool(said(found.findings, "cannot tell")) == (groups == "groups-root")
    assert not said(found.findings, "Read 0")


@pytest.mark.parametrize("subscriptions, groups", [("subscriptions-two", "groups-root"),
                                                   ("subscriptions-one", "groups-tree")])
def test_any_other_group_or_subscription_means_existing(subscriptions, groups):
    found = facts(Az(subscriptions, groups))
    assert found.starting_point == "existing"
    assert found.answers["root_id"] == ROOT
    assert "parent_id" not in found.answers
    assert said(found.findings, "parent_id")
    assert not said(found.findings, "cannot tell")


@pytest.mark.parametrize("subscriptions, groups", [
    ("subscriptions-two", "groups-root"), ("subscriptions-none", "groups-root"),
    ("subscriptions-one", None)])
def test_existing_without_a_group_to_choose_says_to_create_one(subscriptions, groups):
    found = facts(Az(subscriptions, groups))
    assert found.starting_point == "existing"
    assert said(found.by_hand, "create a management group", "org.parent_id")


def test_no_group_is_created_when_there_is_one_to_choose():
    assert not said(facts(Az(groups="groups-tree")).by_hand, "create a management group")


def test_existing_groups_are_named():
    assert said(facts(Az(groups="groups-tree")).findings, "acme-platform", "Platform")


@pytest.mark.parametrize("billing, scope", [
    ("billing-ea", BILLING + "1234567/enrollmentAccounts/7654321"),
    ("billing-mca", BILLING + "aaaaaaaa-0000-0000-0000-000000000000:"
     "bbbbbbbb-0000-0000-0000-000000000000_2019-05-31/billingProfiles/AAAA-BBBB-CCC-DDD/"
     "invoiceSections/EEEE-FFFF-GGG-HHH"),
])
def test_billing_agreements(billing, scope):
    assert facts(Az(billing=billing)).answers["billing_id"] == scope


def test_another_agreement_means_supplied_subscriptions():
    found = facts(Az(billing="billing-online"))
    assert found.answers["billing_id"] == BILLING + "cccccccc-0000"
    assert said(found.findings, "MicrosoftOnlineServicesProgram", "existing_id")


def test_several_scopes_are_all_listed_none_chosen():
    az = Az(billing="billing-ea")
    account = az.answers[ACCOUNTS][0]
    account["enrollmentAccounts"].append(
        {"id": BILLING + "1234567/enrollmentAccounts/8888888"})
    found = facts(az)
    assert "billing_id" not in found.answers
    assert said(found.findings, "enrollmentAccounts/7654321")
    assert said(found.findings, "enrollmentAccounts/8888888")


def test_an_agreement_without_a_visible_scope_suggests_nothing():
    az = Az()
    del az.answers[ACCOUNTS][0]["enrollmentAccounts"]
    found = facts(az)
    assert "billing_id" not in found.answers
    assert said(found.findings, BILLING + "1234567", "/enrollmentAccounts/<id>")


def test_billing_fields_under_properties_are_read():
    az = Az()
    account = az.answers[ACCOUNTS][0]
    account["properties"] = {key: account.pop(key)
                             for key in ("agreementType", "enrollmentAccounts")}
    assert facts(az).answers["billing_id"].endswith("/enrollmentAccounts/7654321")


@pytest.mark.parametrize("billing, expands", [
    ("billing-ea", ["enrollmentDetails,departments,enrollmentAccounts"]),
    ("billing-mca", ["billingProfiles,billingProfiles/invoiceSections"]),
    ("billing-several", ["enrollmentDetails,departments,enrollmentAccounts",
                         "billingProfiles,billingProfiles/invoiceSections"]),
    ("billing-online", []),
])
def test_accounts_are_read_plainly_then_expanded_per_agreement(billing, expands):
    az = Az(billing=billing)
    facts(az)
    calls = [argv[4:-2] for argv in az.calls if tuple(argv[:4]) == ACCOUNTS]
    assert calls == [[], *(["--expand", expand] for expand in expands)]


@pytest.mark.parametrize("billing", ["billing-ea", "billing-mca"])
def test_a_refused_expand_is_reported(billing):
    az = Az(billing=billing)

    def run(argv):
        if "--expand" in argv:
            raise fails(argv)
        return az(argv)
    found = facts(run)
    assert "billing_id" not in found.answers
    assert said(found.findings, "--expand", "AuthorizationFailed")
    assert said(found.findings, "no place to create subscriptions is visible")


def profiles(az):
    return az.answers[ACCOUNTS][0]["billingProfiles"]


def more_profiles(az):
    profiles(az)["hasMoreResults"] = True


def more_sections(az):
    profiles(az)["value"][0]["invoiceSections"]["hasMoreResults"] = True


def a_profile_without_sections(az):
    profiles(az)["value"].append({"id": "x", "name": "x"})


@pytest.mark.parametrize("spoil", [more_profiles, more_sections, a_profile_without_sections])
def test_an_incomplete_expansion_is_no_single_choice(spoil):
    az = Az(billing="billing-mca")
    spoil(az)
    found = facts(az)
    assert "billing_id" not in found.answers
    assert said(found.findings, "may be incomplete")
    assert said(found.findings, "invoiceSections/EEEE-FFFF-GGG-HHH")


def test_several_billing_accounts():
    found = facts(Az(billing="billing-several"))
    assert "billing_id" not in found.answers
    assert said(found.findings, "1234567", "EnterpriseAgreement")
    assert said(found.findings, "aaaaaaaa-0000", "MicrosoftCustomerAgreement")


@pytest.mark.parametrize("billing", [None, "none"])
def test_billing_that_cannot_be_read(billing):
    az = Az(billing=None)
    if billing:
        az.answers[ACCOUNTS] = []
    found = facts(az)
    assert "billing_id" not in found.answers
    assert said(found.findings, "billing account")
    assert said(found.by_hand, "billing")


@pytest.mark.parametrize("groups", [None, "groups-child-only", "none"])
def test_no_access_to_root_group_is_a_step_by_hand(groups):
    az = Az(groups=None if groups == "none" else groups)
    if groups == "none":
        az.answers[GROUPS] = []
    found = facts(az)
    assert found.starting_point == "existing"  # never "new" on a guess
    (step,) = said(found.by_hand, "elevate")
    assert "Entra ID" in step and "az rest" in step and ROOT in step
    assert bool(said(found.findings, "cannot tell")) == (groups != "groups-child-only")


def test_conflicting_root_policy_is_a_finding():
    az = Az(policies="policies-root")
    found = facts(az)
    assert said(found.findings, "Allowed locations", "westeurope", "allowed_regions")
    assert "allowed_regions" not in found.answers
    (call,) = [argv for argv in az.calls if tuple(argv[:4]) == POLICIES]
    assert call[call.index("--scope") + 1] == ROOT


def test_a_root_policy_that_is_not_enforced_says_so():
    az = Az(policies="policies-root")
    az.answers[POLICIES][0]["enforcementMode"] = "DoNotEnforce"
    assert said(facts(az).findings, "westeurope", "not enforced")


def test_other_root_policies_are_named():
    az = Az(policies="policies-root")
    az.answers[POLICIES] = [{"name": "deny-public-ip", "displayName": None}]
    assert said(facts(az).findings, "deny-public-ip")


def test_root_policies_that_cannot_be_read():
    az = Az()
    az.answers[POLICIES] = None
    assert said(facts(az).findings, "polic", "AuthorizationFailed")


def test_the_command_line_accepts_every_command(tmp_path, monkeypatch, capsys):
    replies = {"show": "account-show", "list": "subscriptions-one",
               "management-group": "groups-root", "billing": "billing-ea",
               "policy": "policies-root"}
    script = tmp_path / "az"
    script.write_text(
        f"#!{sys.executable}\nimport sys\na = sys.argv[1:]\n"
        f"key = a[0] if a[0] != 'account' else a[1]\n"
        f"print(open({str(SAMPLES)!r} + '/' + {replies!r}[key] + '.json').read())\n",
        encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(["detect", "azure"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert parse_yaml(out) == {
        "cloud": "azure", "starting_point": "new", "root_id": ROOT,
        "billing_id": BILLING + "1234567/enrollmentAccounts/7654321"}
