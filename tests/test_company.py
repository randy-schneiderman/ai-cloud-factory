import copy
from datetime import date

import pytest

from cloud_factory.company import (_reference_problems, effective_company, guardrails_for,
                                   load_defaults)
from cloud_factory.errors import SpecError
from cloud_factory.schemas import validate

FACTORY_ITEMS = ["foundation", "account", "boundary"]
EXAMPLES = ["api-postgres", "vm-backup", "kubernetes-service", "data-landing-zone",
            "private-ai-docs"]


def public_ip_exception():
    return {"guardrail": "public_ip", "value": "allowed", "boundaries": ["acme-orders-dev"],
            "reason": "partner test", "expires": "2027-01-31"}


def problems(doc):
    with pytest.raises(SpecError) as error:
        effective_company(doc)
    return error.value.problems


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_defaults_for_each_cloud(cloud):
    defaults = load_defaults(cloud)
    approved = defaults.pop("catalog")["approved"]
    newer = {"azure/boundary": "0.1.1", "gcp/boundary": "0.1.1"}
    assert approved == {item: {"source": "public", "version": newer.get(item, "0.1.0")}
                        for item in (f"{cloud}/{name}" for name in FACTORY_ITEMS + EXAMPLES)}
    assert defaults == {
        "starting_point": "new",
        "hierarchy": ["platform", "workloads/prod", "workloads/nonprod"],
        "guardrails": {
            "public_ip": "denied", "public_storage": "denied",
            "encryption_at_rest": "required", "identity_keys": "denied", "audit_logs": "central",
            "required_tags": ["app", "owner", "environment", "cost_center"]},
        "naming": {"boundary": "{org}-{app}-{env}", "resource": "{org}-{app}-{env}-{resource}"},
        "iam": {"trusted": [], "extra_access": []},
        "policies": [], "exceptions": [], "tags": {}, "networks": [],
    }


def test_items_have_versions_of_their_own():
    approved = load_defaults("azure")["catalog"]["approved"]
    assert approved["azure/boundary"]["version"] == "0.1.1"
    assert approved["azure/account"]["version"] == "0.1.0"


def test_defaults_of_an_unknown_cloud_is_a_programming_error():
    with pytest.raises(ValueError):
        load_defaults("oracle")


@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_every_cloud_gives_a_valid_company(make_company, cloud):
    result = make_company(cloud)
    validate(result, "effective")
    assert result["cloud"] == cloud
    assert f"{cloud}/foundation" in result["catalog"]["approved"]


def test_maps_combine_and_lists_replace(company_doc):
    company_doc["guardrails"] = {"allowed_regions": ["us-east-1"], "required_tags": ["app"]}
    result = effective_company(company_doc)["guardrails"]
    assert result["required_tags"] == ["app"]
    assert result["public_ip"] == "denied"


def test_part_of_a_default_item_can_be_changed(company_doc):
    company_doc["catalog"]["approved"] = {"aws/vm-backup": {"locked": {"backup_days": 30}}}
    assert effective_company(company_doc)["catalog"]["approved"]["aws/vm-backup"] == {
        "source": "public", "version": "0.1.0", "locked": {"backup_days": 30}}


def test_inputs_are_not_changed(company_doc):
    company_doc["catalog"]["approved"] = {"aws/vm-backup": False}
    before = copy.deepcopy(company_doc)
    result = effective_company(company_doc)
    result["guardrails"]["allowed_regions"].append("eu-west-1")
    result["catalog"]["sources"][0]["name"] = "changed"
    result["hierarchy"].append("changed")
    assert company_doc == before
    assert load_defaults("aws")["hierarchy"] == ["platform", "workloads/prod", "workloads/nonprod"]


def test_missing_regions_reported(company_doc):
    del company_doc["guardrails"]
    with pytest.raises(SpecError, match="allowed_regions"):
        effective_company(company_doc)


def test_company_name_must_not_start_with_factory(company_doc):
    # `factory-` begins the names of what the factory itself makes.
    company_doc["company"] = "factoryco"
    assert [problem for problem in problems(company_doc) if "not with factory" in problem]


def test_version_must_match_running_factory(company_doc):
    company_doc["factory_version"] = "9.9.9"
    with pytest.raises(SpecError, match="factory_version"):
        effective_company(company_doc)


def test_null_override_rejected(company_doc):
    company_doc["tags"] = None
    assert problems(company_doc)[0].startswith("tags: is empty")


def test_null_inside_locked_settings_rejected(company_doc):
    company_doc["catalog"]["approved"] = {"aws/vm-backup": {"locked": {"days": [None]}}}
    assert problems(company_doc) == [
        "catalog.approved.aws/vm-backup.locked.days[0]: is empty; give it a value or remove the line"]


@pytest.mark.parametrize("today,expected", [("2027-01-31", "allowed"), ("2027-02-01", "denied")])
def test_exception_lasts_through_its_expiry_day(company, today, expected):
    company["exceptions"] = [public_ip_exception()]
    assert guardrails_for(company, "acme-orders-dev", date.fromisoformat(today))["public_ip"] == expected


def test_exception_only_affects_named_boundary(company):
    company["exceptions"] = [public_ip_exception()]
    today = date(2027, 1, 1)
    assert guardrails_for(company, "acme-orders-prod", today)["public_ip"] == "denied"


def test_guardrails_for_does_not_change_the_company(company):
    company["exceptions"] = [{**public_ip_exception(), "guardrail": "allowed_regions",
                              "value": ["eu-west-1"]}]
    before = copy.deepcopy(company)
    result = guardrails_for(company, "acme-orders-dev", date(2027, 1, 1))
    assert result["allowed_regions"] == ["eu-west-1"]
    result["allowed_regions"].append("x")
    result["required_tags"].append("x")
    assert company == before


def test_item_can_be_unapproved(company_doc):
    company_doc.setdefault("catalog", {}).setdefault("approved", {})["aws/vm-backup"] = False
    assert "aws/vm-backup" not in effective_company(company_doc)["catalog"]["approved"]


@pytest.mark.parametrize("name", FACTORY_ITEMS)
def test_factory_items_cannot_be_unapproved(company_doc, name):
    company_doc["catalog"]["approved"] = {f"aws/{name}": False}
    assert problems(company_doc) == [
        f"catalog.approved.aws/{name}: the factory needs this item; it cannot be set to false"]


def test_unapproving_a_misspelled_item_is_reported(company_doc):
    company_doc["catalog"]["approved"] = {"aws/vm-bakup": False}
    assert problems(company_doc) == [
        "catalog.approved.aws/vm-bakup: is not a default item, so there is nothing to remove; "
        "check the spelling"]


def test_impossible_expiry_date_rejected(company_doc):
    company_doc["exceptions"] = [{**public_ip_exception(), "expires": "2027-13-45"}]
    with pytest.raises(SpecError, match="expires"):
        effective_company(company_doc)


def test_unknown_places_and_sources_reported(company_doc):
    company_doc["policies"] = [{"name": "p", "place": "nowhere", "file": "p.json"}]
    with pytest.raises(SpecError, match=r"policies\[0\].place: nowhere"):
        effective_company(company_doc)


def test_every_reference_problem_is_reported(company_doc):
    company_doc["factory_version"] = "9.9.9"
    company_doc["policies"] = [{"name": "p", "place": "nowhere", "file": "p.json"}]
    company_doc["iam"]["extra_access"] = [{"group": "team-orders", "role": "reader", "place": "elsewhere"}]
    company_doc["catalog"]["approved"] = {"aws/mine": {"source": "private", "version": "1.0.0"},
                                          "aws/account": False}
    company_doc["exceptions"] = [{**public_ip_exception(), "value": "maybe"}]
    assert sorted(problems(company_doc)) == [
        "catalog.approved.aws/account: the factory needs this item; it cannot be set to false",
        "catalog.approved.aws/mine.source: private is not in catalog.sources",
        "exceptions[0].value: must be one of: denied, allowed",
        "factory_version: is 9.9.9 but the factory running is 0.2.0",
        "iam.extra_access[0].place: elsewhere is not in hierarchy",
        "policies[0].place: nowhere is not in hierarchy",
    ]


def test_default_items_need_the_public_source(company_doc):
    company_doc["catalog"]["sources"] = [{"name": "private", "url": "https://example.com/c.git"}]
    assert "catalog.approved.aws/foundation.source: public is not in catalog.sources" in problems(
        company_doc)


@pytest.mark.parametrize("guardrail,value", [
    ("public_ip", "allowed"), ("public_storage", "denied"), ("identity_keys", "allowed"),
    ("encryption_at_rest", "optional"), ("audit_logs", "local"),
    ("allowed_regions", ["eu-west-1"]), ("required_tags", [])])
def test_legal_exception_values(company_doc, guardrail, value):
    company_doc["exceptions"] = [{**public_ip_exception(), "guardrail": guardrail, "value": value}]
    effective_company(company_doc)


@pytest.mark.parametrize("guardrail,value", [
    ("public_ip", ["allowed"]), ("encryption_at_rest", "denied"), ("audit_logs", "allowed"),
    ("allowed_regions", "eu-west-1"), ("allowed_regions", []), ("required_tags", "app")])
def test_illegal_exception_values(company_doc, guardrail, value):
    company_doc["exceptions"] = [{**public_ip_exception(), "guardrail": guardrail, "value": value}]
    found = problems(company_doc)
    assert len(found) == 1 and found[0].startswith("exceptions[0].value: ")


def test_repeated_source_names_rejected(company_doc):
    company_doc["catalog"]["sources"].append({"name": "public", "url": "https://example.com/c.git"})
    assert problems(company_doc) == ["catalog.sources[1].name: public appears twice"]


def test_repeated_network_names_rejected(company_doc):
    network = {"name": "shared", "env": "dev", "region": "us-east-1", "id": "vpc-1",
               "subnets": ["subnet-1"]}
    company_doc["networks"] = [network, {**network, "env": "prod", "id": "vpc-2"}]
    assert problems(company_doc) == ["networks[1].name: shared appears twice"]


def test_repeated_policy_names_rejected(company_doc):
    company_doc["policies"] = [{"name": "p", "place": "workloads/prod", "file": "a.json"},
                               {"name": "p", "place": "workloads/nonprod", "file": "b.json"}]
    assert problems(company_doc) == ["policies[1].name: p appears twice"]


def test_item_of_another_cloud_cannot_be_approved(company_doc):
    company_doc["catalog"]["approved"] = {"gcp/x": {"source": "public", "version": "1.0.0"}}
    assert problems(company_doc) == [
        "catalog.approved.gcp/x: is a gcp item, but the company's cloud is aws"]


def test_schema_and_reference_problems_are_reported_together(company_doc):
    del company_doc["guardrails"]
    del company_doc["iam"]["platform_group"]
    company_doc["policies"] = [{"name": "p", "place": "nowhere", "file": "a.json"},
                               {"name": "p", "place": "workloads/prod", "file": "b.json"}]
    company_doc["exceptions"] = [{**public_ip_exception(), "value": "maybe"}]
    company_doc["catalog"]["approved"] = {"gcp/x": {"source": "private", "version": "1.0.0"}}
    assert sorted(problems(company_doc)) == [
        "catalog.approved.gcp/x.source: private is not in catalog.sources",
        "catalog.approved.gcp/x: is a gcp item, but the company's cloud is aws",
        "exceptions[0].value: must be one of: denied, allowed",
        "guardrails.allowed_regions: is required but missing",
        "iam.platform_group: is required but missing",
        "policies[0].place: nowhere is not in hierarchy",
        "policies[1].name: p appears twice",
    ]


def test_missing_sources_are_reported_once(company_doc):
    del company_doc["catalog"]
    assert problems(company_doc) == ["catalog.sources: is required but missing"]


def test_missing_source_of_an_item_is_reported_once(company_doc):
    company_doc["catalog"]["approved"] = {"aws/mine": {"version": "1.0.0"}}
    assert problems(company_doc) == ["catalog.approved.aws/mine.source: is required but missing"]


@pytest.mark.parametrize("path,junk", [
    (("cloud",), None), (("hierarchy",), None), (("hierarchy",), "platform"),
    (("iam",), None), (("iam",), []), (("iam", "extra_access"), "x"),
    (("iam", "extra_access"), ["x", {}, {"place": ["a"]}]),
    (("policies",), {}), (("policies",), [None, {}, {"name": ["a"], "place": 1}]),
    (("networks",), 1), (("networks",), [1, {}, {"name": {}}]),
    (("catalog",), None), (("catalog", "sources"), None), (("catalog", "sources"), "public"),
    (("catalog", "sources"), [{}]), (("catalog", "approved"), []),
    (("catalog", "approved"), {"aws/a": None, "bad name": {}, "aws/b": {"source": []}}),
    (("exceptions",), "x"),
    (("exceptions",), [1, {}, {"guardrail": "nope", "value": "x"}, {"guardrail": []},
                       {"guardrail": "public_ip"}, {"guardrail": "public_ip", "value": 5},
                       {"guardrail": "required_tags", "value": [1]}])])
def test_reference_checks_leave_malformed_parts_to_the_schema(company, path, junk):
    target = company
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = junk
    assert _reference_problems(company) == []


@pytest.mark.parametrize("guardrail,value,message", [
    ("required_tags", [""], "must not contain an empty entry"),
    ("required_tags", ["app", "app"], "lists the same entry twice"),
    ("allowed_regions", [], "must list at least one entry"),
    ("required_tags", "app", "must be a list")])
def test_exception_list_message_names_the_actual_fault(company_doc, guardrail, value, message):
    company_doc["exceptions"] = [{**public_ip_exception(), "guardrail": guardrail, "value": value}]
    assert problems(company_doc) == [f"exceptions[0].value: {message}"]


def test_every_group_named_must_be_listed(company_doc):
    company_doc["iam"].update(
        platform_group="ops", trusted=[{"group": "devs", "boundaries": ["*"]}],
        extra_access=[{"group": "money", "role": "billing_reader", "place": "platform"}])
    assert problems(company_doc) == [
        f"{path}: {group} is not in iam.groups; add it with its ID"
        for path, group in (("iam.platform_group", "ops"), ("iam.trusted[0].group", "devs"),
                            ("iam.extra_access[0].group", "money"))]


def test_groups_are_required(company_doc):
    del company_doc["iam"]["groups"]
    assert "iam.groups: is required but missing" in problems(company_doc)


@pytest.mark.parametrize("name", ["Ops", "1ops", "-ops", "o ps", "ops@acme.com"])
def test_group_names_are_friendly_names(name, company_doc):
    company_doc["iam"]["groups"][name] = "id"
    [problem] = problems(company_doc)
    assert problem.startswith(f"iam.groups.{name}: must be a group name")


@pytest.mark.parametrize("change", [
    {},
    {"guardrails": {"audit_logs": "local"},
     "exceptions": [{"guardrail": "audit_logs", "value": "central", "boundaries": ["a"],
                     "reason": "r", "expires": "2027-01-01"}]}])
def test_central_logs_need_somewhere_to_go(change, company_doc):
    del company_doc["org"]["audit_log_destination"]
    company_doc.setdefault("guardrails", {}).update(change.get("guardrails", {}))
    if "exceptions" in change:
        company_doc["exceptions"] = change["exceptions"]
    assert problems(company_doc) == [
        "org.audit_log_destination: is required when audit_logs is central"]


def test_local_logs_need_no_destination(company_doc):
    del company_doc["org"]["audit_log_destination"]
    company_doc["guardrails"]["audit_logs"] = "local"
    assert effective_company(company_doc)


@pytest.mark.parametrize("pattern", [
    "aws@acme.com", "{boundary}+{boundary}@acme.com", "{boundary}+{org}@acme.com",
    "{boundary}{@acme.com", "{Boundary}@acme.com"])
def test_account_email_takes_the_boundary_exactly_once(pattern, company_doc):
    company_doc["org"]["account_email"] = pattern
    assert problems(company_doc) == [
        "org.account_email: must contain {boundary} exactly once and no other placeholder, "
        "such as aws+{boundary}@acme.com"]


def test_account_email_is_required_on_aws(company_doc):
    del company_doc["org"]["account_email"]
    assert problems(company_doc) == ["org.account_email: is required on aws"]


@pytest.mark.parametrize("cloud", ["azure", "gcp"])
def test_account_email_is_only_for_aws(cloud, company_doc):
    company_doc["cloud"] = cloud
    company_doc["catalog"].pop("approved", None)
    assert "org.account_email: is only for aws; remove it" in problems(company_doc)


@pytest.mark.parametrize("pattern, fault", [
    ("{org}-{app}", "must contain {resource}"),
    ("{org}-{team}-{resource}", "{team} is not a placeholder"),
])
def test_resource_naming_placeholders(company_doc, pattern, fault):
    company_doc["naming"] = {"resource": pattern}
    assert problems(company_doc) == [
        f"naming.resource: {fault}; use only {{org}}, {{app}}, {{env}} and {{resource}}"]


def test_every_stage_reports_its_problems_at_once(company_doc):
    company_doc["company"] = "Acme Corp"
    del company_doc["platform_team"]["discuss"]
    del company_doc["org"]["account_email"]
    found = "\n".join(problems(company_doc))
    for expected in ("company:", "platform_team.discuss:", "org.account_email:"):
        assert expected in found


@pytest.mark.parametrize("key", ["org", "catalog", "iam", "guardrails", "naming", "tags"])
@pytest.mark.parametrize("value", ["x", None, [1]])
def test_a_broken_section_gives_no_follow_on_messages(company_doc, key, value):
    company_doc[key] = value
    found = problems(company_doc)
    assert len(found) == 1 and found[0].startswith(f"{key}: ")


@pytest.mark.parametrize("url", [
    "https://github.com/acme/catalog.git", "https://git.acme.example:8443/a/b",
    "https://dev.azure.com/acme/My%20Project/_git/catalog", "https://git.acme.example/~me/c.git",
    "ssh://git@github.com/acme/catalog.git", "ssh://me.x@github.com/acme/catalog.git",
    "ssh://git@git.acme.example:2222/acme/catalog.git",
    "git@github.com:acme/catalog.git"])
def test_catalog_addresses_that_can_be_pinned(url, company_doc):
    company_doc["catalog"]["sources"][0]["url"] = url
    assert effective_company(company_doc)["catalog"]["sources"][0]["url"] == url


@pytest.mark.parametrize("url", [
    "https://github.com/acme/c.git?ref=main", "https://github.com/acme/c.git#main",
    "https://github.com/acme//c.git", "https://github.com//acme/c.git",
    "https://github.com/acme/c.git/", "https://github.com", "https:///acme/c.git",
    "https://github.com/acme/c .git", " https://github.com/acme/c.git",
    "https://github.com/acme/c.git\n", "ext::sh -c true", "ext::true",
    "git::https://github.com/acme/c.git", "https://github.com/a::b",
    "https://s3cret@github.com/acme/c.git", "https://me:s3cret@github.com/acme/c.git",
    "ssh://git:s3cret@github.com/acme/c.git", "git:s3cret@github.com:acme/c.git",
    "https://github.com/acme/${s3cret}.git", "ssh://-oProxyCommand=x/acme/c.git",
    "-u@github.com:acme/c.git", "git@github.com:acme//c.git", "git@github.com:/acme/c.git",
    "git@github.com:acme/c.git?ref=x", "github.com/acme/c.git", "../catalog",
    "git@github.com:c.git", "me@github.com:acme/c.git",
    "https://github.com/acme/%zz.git", "file:///srv/catalog",
    "http://github.com/acme/c.git"])
def test_catalog_addresses_that_cannot(url, company_doc):
    company_doc["catalog"]["sources"][0]["url"] = url
    assert problems(company_doc) == [
        "catalog.sources[0].url: must be https://host/path, ssh://git@host/path or "
        "git@host:org/repo.git, with nothing after the path and no password or token"]


@pytest.mark.parametrize("cloud,setting", [("aws", "region"), ("azure", "storage_account")])
def test_factory_state_needs_what_its_backend_needs(cloud, setting, company_doc):
    company_doc["cloud"] = cloud
    company_doc["factory_state"] = {"bucket": "tfstate", "prefix": ""}
    if cloud != "aws":
        del company_doc["org"]["account_email"]
    assert problems(company_doc) == [f"factory_state.{setting}: is required but missing"]


@pytest.mark.parametrize("state", ["x", None, {"bucket": "tfstate", "prefix": "", "region": ""}])
def test_a_badly_written_state_is_reported_once(state, company_doc):
    company_doc["factory_state"] = state
    assert len(problems(company_doc)) == 1


@pytest.mark.parametrize("name", FACTORY_ITEMS)
@pytest.mark.parametrize("locked", [{"size": "small"}, {}])
def test_factory_items_take_no_locked_settings(name, locked, company_doc):
    company_doc["catalog"]["approved"] = {f"aws/{name}": {"locked": locked}}
    assert problems(company_doc) == [
        f"catalog.approved.aws/{name}.locked: the factory runs this item itself and it takes no "
        "settings; remove locked"]


@pytest.mark.parametrize("entry", ["Workloads/Prod", "workloads/prod/", "", 5, None])
def test_a_bad_place_gives_no_follow_on_messages(entry, company_doc):
    company_doc["hierarchy"] = ["platform", entry]
    company_doc["policies"] = [{"name": "p", "place": "workloads/prod", "file": "p.json"}]
    company_doc["iam"]["extra_access"] = [
        {"group": "team-orders", "role": "reader", "place": "Workloads/Prod"}]
    [problem] = problems(company_doc)
    assert problem.startswith("hierarchy[1]: ")


def test_an_empty_hierarchy_gives_no_follow_on_messages(company_doc):
    company_doc["hierarchy"] = []
    company_doc["policies"] = [{"name": "p", "place": "workloads/prod", "file": "p.json"}]
    assert problems(company_doc) == ["hierarchy: must list at least one entry"]


def test_a_repeated_place_does_not_hide_an_unknown_one(company_doc):
    company_doc["hierarchy"] = ["platform", "platform"]
    company_doc["policies"] = [{"name": "p", "place": "nowhere", "file": "p.json"}]
    assert problems(company_doc) == ["hierarchy: lists the same entry twice",
                                     "policies[0].place: nowhere is not in hierarchy"]


@pytest.mark.parametrize("cloud,starting_point,limit", [
    ("azure", "new", 5), ("aws", "new", 5), ("gcp", "new", 5),
    ("azure", "existing", 5), ("aws", "existing", 4), ("gcp", "existing", 5)])
def test_hierarchy_is_at_most_five_deep(make_company, cloud, starting_point, limit):
    company = make_company(cloud)
    company["starting_point"] = starting_point
    deepest = "/".join("abcde"[:limit])
    company["hierarchy"] += [deepest]
    assert _reference_problems(company) == []
    company["hierarchy"] += [f"{deepest}/f"]
    reason = (", because org.parent_id already uses at least one of the five on aws"
              if limit == 4 else "")
    assert _reference_problems(company) == [
        f"hierarchy[{len(company['hierarchy']) - 1}]: {deepest}/f is {limit + 1} levels deep; "
        f"at most {limit} are allowed{reason}"]


def test_too_deep_a_hierarchy_is_rejected(company_doc):
    company_doc["hierarchy"] = ["platform", "workloads/prod", "workloads/nonprod", "a/b/c/d/e/f"]
    assert problems(company_doc) == [
        "hierarchy[3]: a/b/c/d/e/f is 6 levels deep; at most 5 are allowed"]
