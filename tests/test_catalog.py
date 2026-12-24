import pytest

from cloud_factory.catalog import CatalogItem, approved_items, check_catalog, load_item
from cloud_factory.errors import SpecError

URL = "https://example.com/catalog.git"
API = "aws/solutions/api-postgres"
FOLDERS = {"module": "modules", "solution": "solutions", "blueprint": "blueprints"}


def problems(call, *args):
    with pytest.raises(SpecError) as error:
        call(*args)
    return error.value.problems


def settings(**extra):
    return {"type": "object", "additionalProperties": False, **extra}


def approve(company, **approval):
    company["catalog"]["approved"] = {
        "aws/api-postgres": {"source": "public", "version": "1.0.0", **approval}}


def test_reads_the_tagged_version_not_the_working_copy(catalog_repo):
    catalog_repo.release(API, "1.0.0", fits="old")
    catalog_repo.release(API, "1.1.0", fits="new")
    assert load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0").fits == "old"


def test_item_carries_everything_it_declares(catalog_repo):
    catalog_repo.release(API, "1.0.0", needs_network=True, uses=["aws/postgres@2.0.0"],
                         outputs=["url"], settings=settings(), notes=["Read the secret."])
    assert load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0") == CatalogItem(
        item="aws/api-postgres", tier="solution", version="1.0.0", path=API, fits="a thing",
        source_url=URL, needs_network=True, outputs=("url",),
        settings=settings(), locked={}, notes=("Read the secret.",))


@pytest.mark.parametrize("tier", ["module", "solution", "blueprint"])
def test_notes_are_optional_on_any_tier(tier, catalog_repo):
    path = f"aws/{FOLDERS[tier]}/thing"
    catalog_repo.release(path, "1.0.0")
    assert load_item(catalog_repo.path, URL, "aws/thing", "1.0.0").notes == ()
    catalog_repo.release(path, "1.1.0", notes=["b", "a"])
    check_catalog(catalog_repo.path)
    assert load_item(catalog_repo.path, URL, "aws/thing", "1.1.0").notes == ("b", "a")
    assert load_item(catalog_repo.path, URL, "aws/thing", "1.0.0").notes == ()


def test_notes_at_their_limits_are_accepted(catalog_repo):
    catalog_repo.write(API, notes=[f"{n:02}" + "x" * 298 for n in range(12)])
    check_catalog(catalog_repo.path)


ONE_LINE = "must be a single line without spaces at either end"


@pytest.mark.parametrize("notes,expected", [
    (None, "notes: is empty; give it a value or remove the line"),
    ("a note", "notes: must be a list"),
    ([], "notes: must list at least one entry"),
    ([f"note {n}" for n in range(13)], "notes: must list at most 12 entries"),
    (["a", "a"], "notes: lists the same entry twice"),
    ([""], "notes[0]: must not be empty"),
    (["x" * 301], "notes[0]: must be at most 300 characters"),
    ([{"Secrets": "read them"}], "notes[0]: must be text"),
    ([" a"], f'notes[0]: {ONE_LINE} (got " a")'),
    (["a "], f'notes[0]: {ONE_LINE} (got "a ")'),
    (["a\nb"], f'notes[0]: {ONE_LINE} (got "a\\nb")'),
    (["a\n"], f'notes[0]: {ONE_LINE} (got "a\\n")'),
    (["a\rb"], f'notes[0]: {ONE_LINE} (got "a\\rb")'),
    (["a\u2028b"], f'notes[0]: {ONE_LINE} (got "a\\u2028b")'),
    (["   "], f"notes[0]: {ONE_LINE}")])
def test_unusable_notes_are_rejected(notes, expected, catalog_repo):
    catalog_repo.release(API, "1.0.0", notes=notes)
    assert problems(check_catalog, catalog_repo.path) == [f"{API}/item.yaml: {expected}"]
    assert problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0") == [
        f"aws/api-postgres@1.0.0: {expected}"]


def test_missing_version_names_item_and_version(catalog_repo):
    catalog_repo.release(API, "1.0.0")
    with pytest.raises(SpecError, match=r"aws/api-postgres.*9\.9\.9"):
        load_item(catalog_repo.path, URL, "aws/api-postgres", "9.9.9")


def test_clone_that_is_not_a_repository_says_so(tmp_path):
    with pytest.raises(SpecError, match="not a git repository"):
        load_item(tmp_path, URL, "aws/api-postgres", "1.0.0")


@pytest.mark.parametrize("item,version", [
    ("--output=x", "1.0.0"), ("aws/--help", "1.0.0"), ("aws/api-postgres", "--all"),
    ("aws/../api", "1.0.0"), ("aws/api-postgres", "1.0.0\n")])
def test_text_that_is_not_an_item_or_version_never_reaches_git(item, version, tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: pytest.fail("git was run"))
    assert problems(load_item, tmp_path, URL, item, version)


@pytest.mark.parametrize("field,value", [
    ("item", "aws/other"), ("tier", "module"), ("item", "gcp/api-postgres"),
    ("version", "1.0.1")])
def test_file_must_agree_with_its_folder_and_tag(field, value, catalog_repo):
    catalog_repo.release(API, "1.0.0", **{field: value})
    found = problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0")
    assert any(f": {field}: " in problem for problem in found)


def test_item_in_two_tier_folders_is_rejected(catalog_repo):
    catalog_repo.write("aws/modules/api-postgres", "1.0.0")
    catalog_repo.release(API, "1.0.0")
    with pytest.raises(SpecError, match="more than one"):
        load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0")


def test_git_variables_from_the_caller_are_ignored(catalog_repo, monkeypatch, tmp_path):
    catalog_repo.release(API, "1.0.0")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0").version == "1.0.0"


@pytest.mark.parametrize("bad", [
    {"additionalProperties": False}, {"type": "object"},
    {"type": "object", "additionalProperties": True},
    settings(patternProperties={"^x": {}})])
def test_settings_schema_rules_apply_everywhere(bad, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=bad)
    for found in (problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0"),
                  problems(check_catalog, catalog_repo.path)):
        assert any("settings" in problem for problem in found)


def test_company_locks_are_attached(company, catalog_repo):
    catalog_repo.release(API, "1.0.0")
    approve(company, locked={"backup_days": 30})
    items = approved_items(company, {"public": catalog_repo.path})
    assert items["aws/api-postgres"].locked == {"backup_days": 30}
    assert items["aws/api-postgres"].source_url == company["catalog"]["sources"][0]["url"]


def test_lock_must_be_a_real_setting(company, catalog_repo):
    catalog_repo.release(API, "1.0.0")
    approve(company, locked={"nope": 1})
    with pytest.raises(SpecError, match="nope"):
        approved_items(company, {"public": catalog_repo.path})


def test_locked_value_must_fit_the_setting(company, catalog_repo):
    sized = settings(properties={"size": {"enum": ["small", "large"]}})
    catalog_repo.release(API, "1.0.0", settings=sized)
    approve(company, locked={"size": "enormous"})
    [problem] = problems(approved_items, company, {"public": catalog_repo.path})
    assert problem.startswith("catalog.approved.aws/api-postgres.locked.size: ")


def test_all_approval_problems_are_reported_together(company, catalog_repo):
    catalog_repo.release(API, "1.0.0")
    approve(company, locked={"nope": 1, "backup_days": 0})
    company["catalog"]["sources"].append({"name": "private", "url": URL})
    company["catalog"]["approved"]["aws/other"] = {"source": "public", "version": "2.0.0"}
    company["catalog"]["approved"]["aws/mine"] = {"source": "private", "version": "1.0.0"}
    found = "\n".join(problems(approved_items, company, {"public": catalog_repo.path}))
    for expected in ("locked.nope", "locked.backup_days", r"aws/other@2.0.0",
                     "no local clone given for source private"):
        assert expected in found


@pytest.mark.parametrize("tier,uses_tier,ok", [
    ("blueprint", "solution", True), ("blueprint", "module", True), ("solution", "module", True),
    ("solution", "solution", False), ("module", "module", False), ("solution", "blueprint", False)])
def test_each_tier_uses_only_lower_tiers(tier, uses_tier, ok, catalog_repo):
    catalog_repo.write(f"aws/{FOLDERS[uses_tier]}/lower", "2.0.0")
    catalog_repo.write(f"aws/{FOLDERS[tier]}/upper", uses=["aws/lower@2.0.0"])
    if ok:
        check_catalog(catalog_repo.path)
    else:
        [problem] = problems(check_catalog, catalog_repo.path)
        assert "upper" in problem and "aws/lower" in problem


def test_used_item_must_be_in_the_catalog(catalog_repo):
    catalog_repo.write(API, uses=["aws/absent@1.0.0"])
    [problem] = problems(check_catalog, catalog_repo.path)
    assert "aws/absent" in problem


@pytest.mark.parametrize("name", ["source", "version", "providers", "count", "for_each",
                                  "depends_on", "context", "lifecycle", "locals",
                                  "provider", "ignore_nested_deprecations"])
def test_reserved_setting_names_rejected(name, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=settings(properties={name: {"type": "string"}}))
    with pytest.raises(SpecError, match=name):
        check_catalog(catalog_repo.path)
    with pytest.raises(SpecError, match=name):
        load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0")


@pytest.mark.parametrize("folder,fields", [
    (API, {"item": "aws/other"}), (API, {"item": "gcp/api-postgres"}), (API, {"tier": "module"})])
def test_folder_must_match_the_item(folder, fields, catalog_repo):
    catalog_repo.write(folder, **fields)
    [problem] = problems(check_catalog, catalog_repo.path)
    assert problem.startswith(f"{folder}/item.yaml: ")


def test_misplaced_item_file_is_rejected(catalog_repo):
    catalog_repo.write(API)
    stray = catalog_repo.path / "aws" / "solution" / "typo"
    stray.mkdir(parents=True)
    (stray / "item.yaml").write_text("schema: catalog-item/v1\n", encoding="utf-8")
    [problem] = problems(check_catalog, catalog_repo.path)
    assert problem.startswith("aws/solution/typo/item.yaml: ")


def test_same_name_in_two_tiers_is_rejected(catalog_repo):
    catalog_repo.write("aws/modules/api-postgres")
    catalog_repo.write(API)
    with pytest.raises(SpecError, match="more than one"):
        check_catalog(catalog_repo.path)


def test_check_reports_every_problem_at_once(catalog_repo):
    catalog_repo.write(API, fits="", settings={"type": "object"})
    catalog_repo.write("aws/modules/postgres", uses=["aws/api-postgres@1.0.0"])
    found = "\n".join(problems(check_catalog, catalog_repo.path))
    assert "fits" in found and "settings" in found and "modules/postgres" in found


def test_folder_without_any_item_is_not_a_catalog(tmp_path):
    with pytest.raises(SpecError, match="no catalog items"):
        check_catalog(tmp_path / "missing")


@pytest.mark.parametrize("broken", [
    {"$id": 5}, {"properties": [1], "$defs": {"a": {"$ref": "#nope"}}}])
def test_invalid_settings_schema_is_reported_not_crashed_on(broken, catalog_repo):
    catalog_repo.write(API, settings=settings(**broken))
    assert any("is not valid JSON Schema" in found
               for found in problems(check_catalog, catalog_repo.path))


def test_tier_rule_is_checked_even_when_the_item_has_other_faults(catalog_repo):
    catalog_repo.write(API, fits="", uses=["aws/absent@1.0.0"])
    found = "\n".join(problems(check_catalog, catalog_repo.path))
    assert "fits" in found and "aws/absent" in found


def a_setting(**keywords):
    return settings(properties={"a": keywords})


@pytest.mark.parametrize("bad,keyword", [
    (a_setting(**{"$ref": "#/type"}), "$ref"),
    (a_setting(**{"$ref": "#/properties/a"}), "$ref"),
    (a_setting(**{"$ref": "https://example.com/s.json"}), "$ref"),
    (a_setting(**{"$dynamicRef": "#a"}), "$dynamicRef"),
    (a_setting(**{"$recursiveRef": "#"}), "$recursiveRef"),
    (a_setting(**{"$anchor": "x"}), "$anchor"),
    (a_setting(**{"$dynamicAnchor": "x"}), "$dynamicAnchor"),
    (a_setting(**{"$recursiveAnchor": True}), "$recursiveAnchor"),
    (a_setting(**{"$id": "urn:a"}), "$id"),
    (settings(**{"$defs": {"size": {"type": "string"}}}), "$defs"),
    (settings(allOf=[{"$ref": "#"}]), "$ref"),
    (a_setting(type="array", items={"$ref": "#"}), "$ref"),
    (a_setting(type="object", properties={"b": {"not": {"$ref": "#"}}}), "$ref"),
    (settings(**{"if": {"$ref": "#"}}), "$ref"),
    (settings(dependentSchemas={"a": {"$ref": "#"}}), "$ref")])
def test_settings_must_be_written_out_in_full(bad, keyword, company, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=bad)
    approve(company, locked={"a": "x"})
    for found in (problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0"),
                  problems(check_catalog, catalog_repo.path),
                  problems(approved_items, company, {"public": catalog_repo.path})):
        assert any(f".{keyword}: " in line and "write the setting out in full" in line
                   for line in found)


def test_values_and_setting_names_are_not_mistaken_for_keywords(catalog_repo):
    data = {"$ref": "x", "$id": "y"}
    catalog_repo.release(API, "1.0.0", settings=settings(properties={
        "a": {"type": "object", "default": data, "const": data, "examples": [data],
              "enum": [data]},
        "not": {"type": "string"}, "pattern": {"type": "string"}}))
    check_catalog(catalog_repo.path)


def test_uses_must_name_an_item_of_the_same_cloud(catalog_repo):
    catalog_repo.write("azure/modules/postgres")
    catalog_repo.write(API, uses=["azure/postgres@1.0.0"])
    [problem] = problems(check_catalog, catalog_repo.path)
    assert problem.startswith(f"{API}/item.yaml: uses: azure/postgres ")
    assert "cloud" in problem


@pytest.mark.parametrize("folder", [
    "asw/solutions/api", "item-at-root", "docs/example", "aws/solutions/api/nested"])
def test_item_file_anywhere_else_is_rejected(folder, catalog_repo):
    catalog_repo.write(API)
    stray = catalog_repo.path / folder
    stray.mkdir(parents=True)
    (stray / "item.yaml").write_text("schema: catalog-item/v1\n", encoding="utf-8")
    [problem] = problems(check_catalog, catalog_repo.path)
    assert problem.startswith(f"{folder}/item.yaml: ")


@pytest.mark.parametrize("content", [b"a: [", b"\xff\xfe", None])
def test_unreadable_item_file_is_named_like_other_problems(content, catalog_repo):
    catalog_repo.write(API)
    file = catalog_repo.path / API / "item.yaml"
    file.unlink()
    if content is None:
        file.mkdir()
    else:
        file.write_bytes(content)
    [problem] = problems(check_catalog, catalog_repo.path)
    assert problem.startswith(f"{API}/item.yaml: ")
    assert str(catalog_repo.path) not in problem


def test_branch_named_like_the_tag_is_not_read(catalog_repo):
    catalog_repo.release(API, "1.0.0", fits="tagged")
    catalog_repo.write(API, fits="branch")
    catalog_repo.git("commit", "--quiet", "--all", "-m", "later")
    catalog_repo.git("branch", "aws/api-postgres/v1.0.0")
    catalog_repo.git("branch", "aws/api-postgres/v2.0.0")
    assert load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0").fits == "tagged"
    with pytest.raises(SpecError, match="no usable tag"):
        load_item(catalog_repo.path, URL, "aws/api-postgres", "2.0.0")


# ---- settings are held to what the checker fully enforces ----

def of_setting(**schema):
    return settings(properties={"a": schema})


@pytest.mark.parametrize("bad, where", [
    (of_setting(type="string", pattern="^a$|^b$"), "properties.a.pattern"),
    (of_setting(type="string", pattern="^(a$)"), "properties.a.pattern"),
    (of_setting(type="string", pattern="a$\\b"), "properties.a.pattern"),
    (of_setting(type="string", pattern="(?#[)^a$|b"), "properties.a.pattern"),
    (of_setting(type="array", items={"pattern": "^a$|b"}), "properties.a.items.pattern"),
    (of_setting(type="object", propertyNames={"pattern": "a$|b"}), "propertyNames.pattern"),
    (of_setting(type="object", patternProperties={"^x$": {}}), "properties.a.patternProperties"),
    (of_setting(anyOf=[{"patternProperties": {}}]), "anyOf[0].patternProperties"),
    (of_setting(type="string", format="email"), "properties.a.format"),
    (of_setting(type="array", items={"format": "ipv4"}), "properties.a.items.format"),
    (of_setting(**{"$schema": "https://json-schema.org/draft/2020-12/schema"}),
     "properties.a.$schema"),
])
def test_rules_that_would_not_be_enforced_are_refused(bad, where, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=bad)
    for found in (problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0"),
                  problems(check_catalog, catalog_repo.path)):
        assert any(f"{where}: " in line for line in found)


@pytest.mark.parametrize("pattern", ["^a$", "^(a|b)$", r"^a\$b$", "^[$a]+$", "^[]$]+$",
                                     "^[^]$]+$", r"^[\]$]+$", r"a\$"])
def test_patterns_that_are_enforced_are_accepted(pattern, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=of_setting(type="string", pattern=pattern))
    check_catalog(catalog_repo.path)


def test_date_format_and_rules_inside_a_setting_are_accepted(catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=settings(
        title="t", description="d", required=["a"], properties={
            "a": {"type": "string", "format": "date"},
            "b": {"type": "object", "minProperties": 1,
                  "anyOf": [{"type": "object", "required": ["c"]}]}}))
    check_catalog(catalog_repo.path)


@pytest.mark.parametrize("keyword, value", [
    ("if", {}), ("then", {}), ("anyOf", [{}]), ("allOf", [{}]), ("oneOf", [{}]), ("not", {}),
    ("dependentRequired", {}), ("dependentSchemas", {}), ("minProperties", 1),
    ("propertyNames", {}), ("default", {})])
def test_no_conditions_between_settings(keyword, value, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=settings(**{keyword: value}))
    for found in (problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0"),
                  problems(check_catalog, catalog_repo.path)):
        assert any(f"settings.{keyword}: " in line for line in found)


@pytest.mark.parametrize("keyword, schema", [
    ("maximun", {"maximun": 5}), ("dependencies", {"dependencies": {"a": ["b"]}}),
    ("additionalItems", {"additionalItems": False}), ("contentEncoding", {"contentEncoding": "x"}),
    ("contentMediaType", {"contentMediaType": "x"}), ("contentSchema", {"contentSchema": {}}),
    ("contains", {"contains": {}}), ("maxContains", {"maxContains": 1}),
    ("multipleOf", {"multipleOf": 2}), ("dependentRequired", {"dependentRequired": {}}),
    ("unevaluatedProperties", {"unevaluatedProperties": False}), ("x-message", {"x-message": "m"}),
    ("then", {"then": {}}), ("else", {"else": {}})])
@pytest.mark.parametrize("place, wrap", [
    ("properties.a", lambda schema: schema),
    ("properties.a.items", lambda schema: {"items": schema}),
    ("properties.a.properties.b", lambda schema: {"properties": {"b": schema}}),
    ("properties.a.additionalProperties", lambda schema: {"additionalProperties": schema}),
    ("properties.a.prefixItems[0]", lambda schema: {"prefixItems": [schema]}),
    ("properties.a.anyOf[0].not", lambda schema: {"anyOf": [{"not": schema}]}),
    ("properties.a.if", lambda schema: {"if": schema, "then": {}})])
def test_unlisted_keywords_are_refused_wherever_they_are(keyword, schema, place, wrap,
                                                         catalog_repo):
    catalog_repo.write(API, settings=of_setting(**wrap(schema)))
    found = problems(check_catalog, catalog_repo.path)
    assert any(f"settings.{place}.{keyword}: " in line and keyword in line.split(": ", 1)[1]
               for line in found)


def test_every_listed_keyword_is_accepted(catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=of_setting(
        type="object", title="t", description="d", default={}, examples=[{}], minProperties=0,
        maxProperties=9, required=[],
        propertyNames={"type": "string", "minLength": 1, "maxLength": 9},
        additionalProperties={"enum": [1], "const": 1}, properties={
            "n": {"type": "integer", "minimum": 1, "maximum": 9, "exclusiveMinimum": 0,
                  "exclusiveMaximum": 10},
            "l": {"type": "array", "items": {}, "prefixItems": [{}], "minItems": 1, "maxItems": 2,
                  "uniqueItems": True},
            "c": {"anyOf": [{}], "allOf": [{}], "oneOf": [{}], "not": {"type": "null"},
                  "if": {}, "then": {}, "else": {}},
            "s": {"type": "string", "pattern": "^(?:a)(?=b)(?!c)b(?<=b)(?<!c)(?P<n>d)(?#e)$",
                  "format": "date"}}))
    load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0")


@pytest.mark.parametrize("pattern", [
    "(?x) #[\n^a$|^b$", "(?i)^a$", "^(?i:a)$", "^(?-i:a)$", "(?s)^.$", "(?m)^a$", "(?a)^a$",
    r"^\d+$", r"^\D$", r"^\w$", r"^\W$", r"^\s$", r"^\S$", r"^[\d]+$", r"^[^\s]+$"])
def test_patterns_that_match_more_than_they_say_are_refused(pattern, catalog_repo):
    catalog_repo.write(API, settings=of_setting(type="string", pattern=pattern))
    found = problems(check_catalog, catalog_repo.path)
    assert any("properties.a.pattern: " in line for line in found)


@pytest.mark.parametrize("pattern", [r"^\\d$", "^[(?x]$", r"^\(?i$"])
def test_text_that_only_looks_like_a_flag_or_class_is_accepted(pattern, catalog_repo):
    catalog_repo.write(API, settings=of_setting(type="string", pattern=pattern))
    check_catalog(catalog_repo.path)


def test_locked_value_is_held_to_the_same_rules_as_a_given_one(company, catalog_repo):
    catalog_repo.release(API, "1.0.0",
                         settings=of_setting(type="string", pattern="^x$"))
    approve(company, locked={"a": "x\n"})
    [problem] = problems(approved_items, company, {"public": catalog_repo.path})
    assert problem.startswith("catalog.approved.aws/api-postgres.locked.a: ")


TYPED_KEYWORDS = [
    ("string", "string", {"minLength": 1, "maxLength": 2, "pattern": "^a$", "format": "date"}),
    ("number", "number or integer", {"minimum": 1, "maximum": 5, "exclusiveMinimum": 0,
                                     "exclusiveMaximum": 6}),
    ("array", "array", {"items": {}, "prefixItems": [{}], "minItems": 1, "maxItems": 2,
                        "uniqueItems": True}),
    ("object", "object", {"properties": {}, "required": [], "additionalProperties": False,
                          "propertyNames": {}, "minProperties": 1, "maxProperties": 2}),
]
KEYWORD_CASES = [(keyword, value, kind, named)
                 for kind, named, keywords in TYPED_KEYWORDS
                 for keyword, value in keywords.items()]


@pytest.mark.parametrize("keyword, value, kind, named", KEYWORD_CASES)
def test_keyword_needs_a_type_of_its_kind(keyword, value, kind, named, catalog_repo):
    other = "boolean"
    for wrong in ({}, {"type": other}, {"type": [other, "null"]}):
        catalog_repo.write(API, settings=of_setting(**wrong, **{keyword: value}))
        found = problems(check_catalog, catalog_repo.path)
        assert [line for line in found if f"properties.a.{keyword}: " in line
                and f"`type: {named}`" in line], found
    for right in (kind, [kind, "null"]):
        catalog_repo.write(API, settings=of_setting(type=right, **{keyword: value}))
        check_catalog(catalog_repo.path)


def test_integer_takes_number_limits(catalog_repo):
    catalog_repo.write(API, settings=of_setting(type="integer", maximum=5))
    check_catalog(catalog_repo.path)


@pytest.mark.parametrize("place, schema", [
    ("anyOf[0]", {"type": "integer", "anyOf": [{"maximum": 5}]}),
    ("if", {"type": "integer", "if": {"minimum": 1}, "then": {}}),
    ("not", {"type": "string", "not": {"pattern": "^a$"}}),
    ("items", {"type": "array", "items": {"maxLength": 1}}),
    ("propertyNames", {"type": "object", "propertyNames": {"maxLength": 1}})])
def test_type_must_sit_in_the_same_schema(place, schema, catalog_repo):
    catalog_repo.release(API, "1.0.0", settings=of_setting(**schema))
    found = problems(load_item, catalog_repo.path, URL, "aws/api-postgres", "1.0.0")
    assert any(f"properties.a.{place}." in line and "`type: " in line for line in found)


@pytest.mark.parametrize("pattern", [r"^a\b", r"\Ba$", r"^[\b]$"])
def test_word_boundaries_are_refused(pattern, catalog_repo):
    catalog_repo.write(API, settings=of_setting(type="string", pattern=pattern))
    found = problems(check_catalog, catalog_repo.path)
    assert any("properties.a.pattern: " in line for line in found)


@pytest.mark.parametrize("name", ["Url", "database-host", "_url", "1url", "a b", "a.b",
                                  "${url}", "url\n"])
@pytest.mark.parametrize("place", ["settings", "outputs"])
def test_names_terraform_cannot_take_are_refused(place, name, catalog_repo):
    fields = ({"outputs": [name]} if place == "outputs" else
              {"settings": {"type": "object", "additionalProperties": False,
                            "properties": {name: {"type": "string"}}}})
    catalog_repo.release("aws/solutions/api", "1.0.0", **fields)
    with pytest.raises(SpecError) as error:
        load_item(catalog_repo.path, URL, "aws/api", "1.0.0")
    assert "lower-case letters, digits and underscores" in str(error.value)


def test_names_terraform_can_take_are_accepted(catalog_repo):
    catalog_repo.release("aws/solutions/api", "1.0.0", outputs=["url_2"],
                         settings={"type": "object", "additionalProperties": False,
                                   "properties": {"a1_b": {"type": "string"}}})
    item = load_item(catalog_repo.path, URL, "aws/api", "1.0.0")
    assert item.outputs == ("url_2",)


def test_uses_must_name_the_version_on_disk(catalog_repo):
    catalog_repo.write("aws/modules/postgres", "2.1.0")
    catalog_repo.write(API, uses=["aws/postgres@2.0.0"])
    with pytest.raises(SpecError) as error:
        check_catalog(catalog_repo.path)
    assert error.value.problems == [
        f"{API}/item.yaml: uses: aws/postgres@2.0.0 does not match the copy in this catalog, "
        "which is 2.1.0"]
