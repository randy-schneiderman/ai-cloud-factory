"""docs/contracts.md is what the cloud modules are written from, so it must match the code."""
import json
import re
from dataclasses import replace
from importlib import resources
from pathlib import Path

import pytest
import yaml

from cloud_factory import __version__, catalog, render
from cloud_factory.boundaries import expand_request, state_bucket_name
from cloud_factory.company import load_defaults
from cloud_factory.documents import parse_yaml
from cloud_factory.errors import SpecError
from cloud_factory.handoff import build_handoff
from cloud_factory.pipeline import github
from cloud_factory.render import DEPLOY_CLAIMS
from cloud_factory.schemas import validate

from conftest import _PER_CLOUD, TODAY

ROOT = Path(__file__).parents[1]
CONTRACTS = ROOT / "docs" / "contracts.md"
GUIDE = ROOT / "docs" / "pipelines.md"
WORKFLOWS = ROOT / ".github" / "workflows"
READ_BY_PEOPLE = ("README.md", "interview/README.md", "docs/contracts.md", "docs/pipelines.md")
CLOUDS = ["azure", "aws", "gcp"]
FACTORY_ITEMS = ["foundation", "account", "boundary"]


def section(heading):
    """The text under a heading, up to the next heading."""
    found = re.search(rf"^#+ {re.escape(heading)}\n(.*?)(?=^#|\Z)",
                      CONTRACTS.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    assert found, f"no section headed {heading}"
    return found[1]


def rows(heading):
    """The rows of the table under a heading, without its header."""
    lines = [line for line in section(heading).splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def names(text):
    """The names written in backticks, several to a pair where commas separate them."""
    return {name.strip() for quoted in re.findall(r"`([^`]+)`", text)
            for name in quoted.split(",")}


def cell(item, column):
    """A cell of the items table, from the row of the factory item or of `context`."""
    wanted = "Any solution or blueprint" if item == "context" else f"`<cloud>/{item}`"
    found = [row for row in rows("Items") if row[0] == wanted]
    assert len(found) == 1, f"no single row for {item}"
    return found[0][column]


def outside_brackets(text):
    return re.sub(r"\([^)]*\)", "", text)


def inside_brackets(text):
    return names(" ".join(re.findall(r"\(([^)]*)\)", text)))


@pytest.fixture
def documented_inputs():
    return lambda item: names(outside_brackets(cell(item, 1)))


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("name", FACTORY_ITEMS)
def test_rendered_inputs_match_the_document(cloud, name, render_kind, documented_inputs):
    rendered = set(render_kind(cloud, name)["module"][name]) - {"source"}
    assert rendered == documented_inputs(name)


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("name", ["account", "boundary"])
def test_boundary_fields_match_the_document(cloud, name, render_kind):
    rendered = set(render_kind(cloud, name)["module"][name]["boundary"])
    assert rendered == inside_brackets(cell(name, 1))


@pytest.mark.parametrize("cloud", CLOUDS)
def test_app_modules_take_the_documented_context(cloud, render_cloud, documented_inputs):
    module = render_cloud(cloud)["module"]["api_postgres"]
    assert set(module) - {"source"} == documented_inputs("context") == {"context"}
    assert set(module["context"]) == inside_brackets(cell("context", 1))


def schema(name):
    text = resources.files("cloud_factory").joinpath(f"data/schemas/{name}.v1.json").read_text()
    return json.loads(text)


def first_column(heading):
    """The names of a table's rows, in order. Each row has exactly one."""
    found = []
    for row in rows(heading):
        quoted = re.findall(r"`([^`]+)`", row[0])
        assert len(quoted) == 1, f"{heading}: a row is not named: {row[0]}"
        found.append(quoted[0])
    assert len(found) == len(set(found)), f"{heading}: a row is repeated"
    return found


def braces(heading, field):
    """The names a field's row lists between braces, in its type column."""
    [row] = [row for row in rows(heading) if row[0] == f"`{field}`"]
    return {name.strip() for name in re.search(r"\{([^}]*)\}", row[1])[1].split(",")}


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("name", FACTORY_ITEMS)
def test_input_table_rows_are_the_rendered_inputs(cloud, name, render_kind):
    rendered = set(render_kind(cloud, name)["module"][name]) - {"source"}
    assert set(first_column(f"`{name}`")) == rendered


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("name", FACTORY_ITEMS)
def test_both_output_tables_are_the_rendered_outputs(cloud, name, render_kind):
    # The factory writes `boundary_id` itself, so it is not one the module must have.
    rendered = set(render_kind(cloud, name)["output"]) - {"boundary_id"}
    assert names(cell(name, 2)) == set(first_column(f"`{name}` outputs")) == rendered


@pytest.mark.parametrize("cloud", CLOUDS)
def test_roots_with_a_boundary_id_match_the_document(cloud, render_kind):
    listed = [name for name in FACTORY_ITEMS
              if "boundary_id" in render_kind(cloud, name)["output"]]
    assert first_column("The output `boundary_id`") == listed == ["account", "boundary"]


@pytest.mark.parametrize("cloud", CLOUDS)
def test_nested_inputs_match_the_document(cloud, render_kind):
    account = render_kind(cloud, "account")["module"]["account"]
    [row] = [row for row in rows("`account`") if row[0] == "`access`"]
    listed = {name.strip() for name in re.search(r"\{([^}]*)\}", row[1])[1].split(",")}
    assert listed and all(set(grant) == listed for grant in account["access"])
    # The other two settings of `org` are for the factory, which hands on what each item needs.
    org = set(schema("company")["properties"]["org"]["properties"]) - {"audit_log_destination",
                                                                       "account_email"}
    assert braces("`foundation`", "org") == braces("`account`", "org") == org
    assert set(account["org"]) <= org


def test_role_table_has_every_role():
    extra = schema("company")["properties"]["iam"]["properties"]["extra_access"]
    assert set(first_column("Access")) == set(extra["items"]["properties"]["role"]["enum"])


@pytest.mark.parametrize("cloud", CLOUDS)
def test_context_table_is_the_rendered_context(cloud, render_cloud):
    context = render_cloud(cloud)["module"]["api_postgres"]["context"]
    assert set(first_column("`context`")) == set(context)
    for field in ("boundary", "naming", "network"):
        expected = schema("handoff")["properties"][field]["properties"]
        assert braces("`context`", field) == set(expected)
    assert set(context["boundary"]) == braces("`context`", "boundary")


def test_item_field_table_is_the_item_schema():
    item = schema("catalog-item")
    assert set(first_column("Fields")) == set(item["properties"])
    assert set(item["properties"]) - set(item["required"]) == {"notes"}


@pytest.mark.parametrize("heading,shape", [
    ("`state`", lambda doc: doc["$defs"]["state"]),
    ("`deploy_identity`", lambda doc: doc["properties"]["identity"])])
def test_returned_shapes_match_the_handoff_schema(heading, shape):
    assert set(first_column(heading)) == set(shape(schema("handoff"))["properties"])


def test_state_format_table_has_every_field():
    assert set(first_column("Formats of `state`")) == set(
        schema("handoff")["$defs"]["state"]["properties"])


def cells(heading, cloud):
    """What the table says about each field on `cloud`: required, optional or leave out."""
    column = {"aws": 1, "azure": 2, "gcp": 3}[cloud]
    found = {}
    for row in rows(heading):
        word = re.match(r"required|optional|leave out", row[column])
        assert word, f"{heading}: {row[0]} on {cloud} says neither"
        found[row[0].strip("`")] = word[0]
    return found


@pytest.fixture
def returned(make_company, make_request):
    """Build a handoff from exactly the given fields of `state` and `deploy_identity`."""
    def build(cloud, state_fields, identity_fields):
        company = make_company(cloud)
        boundary = expand_request(
            company, make_request(envs=("dev",), region=_PER_CLOUD[cloud]["region"]),
            today=TODAY)[0]
        storage = state_bucket_name(cloud, boundary.id)
        state = {"bucket": "tfstate" if cloud == "azure" else storage, "prefix": "apps/",
                 "region": "us-east-1", "storage_account": storage, "resource_group": "rg"}
        identity = {"deploy_as": "deployer", "auth": "oidc", "tenant_id": "tenant",
                    "provider": "projects/1/locations/global/workloadIdentityPools/p/providers/p"}
        outputs = {"boundary_id": boundary.id,
                   "state": {name: state[name] for name in state_fields},
                   "deploy_identity": {name: identity[name] for name in identity_fields}}
        account = {"boundary_id": boundary.id, "cloud_id": "1",
                   "enforced_by": dict.fromkeys(company["guardrails"], "pipeline")}
        return build_handoff(company, boundary, account, outputs, {}, TODAY)
    return build


@pytest.mark.parametrize("cloud", CLOUDS)
def test_required_cells_are_what_the_handoff_requires(cloud, returned):
    state, identity = cells("`state`", cloud), cells("`deploy_identity`", cloud)
    needed = [[name for name, word in table.items() if word == "required"]
              for table in (state, identity)]
    assert returned(cloud, *needed)
    everything = [[name for name, word in table.items() if word != "leave out"]
                  for table in (state, identity)]
    assert returned(cloud, *everything)
    for index, fields in enumerate(needed):
        for name in fields:
            without = list(needed)
            without[index] = [other for other in fields if other != name]
            with pytest.raises(SpecError):
                returned(cloud, *without)
    # A field not marked required can be left out: the first build above shows it.


def test_documented_subject_is_the_rendered_one(boundary_root):
    [row] = [row for row in rows("`boundary`") if row[0] == "`deploy_subject`"]
    example = json.loads(row[-1].strip("`"))
    assert example == boundary_root("aws")["module"]["boundary"]["deploy_subject"]


def test_documented_claims_are_the_ones_in_the_subject():
    [claims] = re.findall(r"`include_claim_keys` of\s+(`[^.]*`)", section("Trust"))
    assert re.findall(r"`([^`]+)`", claims) == list(DEPLOY_CLAIMS)


def test_documented_item_versions_are_the_defaults():
    text = section("Folders and tags")
    [usual] = re.findall(r"at version `([^`]+)`", text)
    newer = dict(re.findall(r"`([a-z]+/[a-z-]+)` at `([^`]+)`", text))
    for cloud in CLOUDS:
        for item, entry in load_defaults(cloud)["catalog"]["approved"].items():
            assert entry["version"] == newer.pop(item, usual), item
    assert not newer


def guardrail_schemas():
    return schema("company")["properties"]["guardrails"]["properties"]


def test_the_sample_handoff_in_the_design_is_valid():
    design = CONTRACTS.parent / "superpowers/specs/2026-12-22-cloud-factory-design.md"
    blocks = re.findall(r"```yaml\n(.*?)```", design.read_text(encoding="utf-8"), re.DOTALL)
    [sample] = [block for block in blocks if block.startswith("schema: handoff/v1")]
    validate(parse_yaml(sample), "handoff")


def test_guardrail_table_has_every_guardrail():
    for heading in ("Guardrails", "What each means and how it is usually applied"):
        assert set(first_column(heading)) == set(guardrail_schemas())


def test_guardrail_values_and_defaults_match():
    defaults = load_defaults("aws")["guardrails"]
    for row in rows("Guardrails"):
        name, value, default = row[0].strip("`"), row[1], row[2]
        shape = guardrail_schemas()[name]
        if "enum" in shape:
            assert names(value) == set(shape["enum"]), name
            assert default == f"`{defaults[name]}`", name
        else:
            assert value.startswith("list(string)"), name
            assert ("at least one" in value) == ("minItems" in shape), name
            if name in defaults:
                assert json.loads(default.strip("`")) == defaults[name], name
            else:
                assert default.startswith("none"), name


def test_setting_keywords_match_the_allowlist():
    documented = {}
    for kind, keywords in rows("Keywords allowed in a setting"):
        documented[frozenset(names(kind))] = names(keywords)
    of_a_kind = {frozenset(types): set(keywords)
                 for types, keywords in catalog._KEYWORDS_OF_A_KIND}
    any_kind = set(catalog._SETTING_KEYWORDS).difference(*of_a_kind.values())
    assert documented == {**of_a_kind, frozenset(): any_kind}


def test_top_level_keywords_match_the_allowlist():
    assert names(section("Keywords allowed at the top of `settings`")) == set(
        catalog._TOP_KEYWORDS)


def test_reserved_setting_names_match():
    assert names(section("Reserved setting names")) == set(catalog._RESERVED_SETTINGS)


# ---- the setup guide ----

def guide():
    return GUIDE.read_text(encoding="utf-8")


def workflow(name):
    doc = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))
    doc["on"] = doc.pop(True)  # YAML 1.1 reads the key `on` as true
    return doc


def factory_subject(company, boundary, name):
    """The subject of a job of the company repo in the factory's workflow `name`, in the form
    that render.py writes for a team's deploy identity."""
    [environment] = {job["environment"] for job in workflow(name)["jobs"].values()}
    job = replace(boundary, team_repo="acme/cloud-factory-company",
                  team_repo_ids={"owner": "1234567", "repository": "2345678"},
                  env=environment.replace("${{ inputs.cloud }}", "aws"))
    subject = render._deploy_subject(company, job)
    assert f"/{render._DEPLOY_WORKFLOW}@" in subject
    return subject.replace(render._DEPLOY_WORKFLOW, f".github/workflows/{name}.yml")


@pytest.fixture
def factory_subjects(make_company, make_request):
    company = make_company("aws")
    boundary = expand_request(company, make_request(envs=("dev",)), today=TODAY)[0]
    return {kind: factory_subject(company, boundary, name)
            for kind, name in (("PLAN", "factory-check"), ("APPLY", "factory-apply"))}


def test_guides_subjects_are_those_render_writes(factory_subjects, boundary_root):
    team = boundary_root("aws")["module"]["boundary"]["deploy_subject"]
    written = re.findall(r"repo:[^`'\"\s$]+:runner_environment:github-hosted", guide())
    assert set(written) == {*factory_subjects.values(), team}


def test_guides_commands_build_the_same_subjects(factory_subjects):
    values = {"ORG": "acme", "ORG_ID": "1234567", "COMPANY": "cloud-factory-company",
              "COMPANY_ID": "2345678", "CLOUD": "aws", "FACTORY": "cloud-factory",
              "TAG": f"v{__version__}"}
    for kind, subject in factory_subjects.items():
        [template] = re.findall(rf'^{kind}_SUB="([^"]+)"$', guide(), re.MULTILINE)
        assert re.sub(r"\$\{?(\w+)\}?", lambda name: values[name[1]], template) == subject


def test_guide_asks_github_for_the_claims_that_deliver_asks_for(make_company, make_request):
    company = make_company("aws")
    boundary = expand_request(company, make_request(envs=("dev",)), today=TODAY)[0]
    sent = []

    def api(argv, body=None):
        if body is None:
            return {"id": int(boundary.team_repo_ids["repository"]),
                    "owner": {"id": int(boundary.team_repo_ids["owner"])},
                    "full_name": boundary.team_repo}
        sent.append(body)
        raise github.ApiError(403, "PUT", "sub")  # nothing after this call matters here

    github.deliver(boundary, "handoff", "acme/cloud-factory", f"v{__version__}", api)
    [body] = re.findall(r"customization/sub\" --input - <<'EOF'\n(.*?)\nEOF", guide(), re.DOTALL)
    assert json.loads(body) == sent[0]


def guides_workflow():
    [text] = [block for block in re.findall(r"```yaml\n(.*?)```", guide(), re.DOTALL)
              if block.startswith("name: factory\n")]
    doc = yaml.safe_load(text)
    doc["on"] = doc.pop(True)
    return doc


def test_guides_workflow_calls_the_real_workflows_as_they_ask():
    doc = guides_workflow()
    assert set(doc["on"]) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    assert doc["permissions"] == {"contents": "read", "id-token": "write"}
    called = {}
    for job in doc["jobs"].values():
        repo, name, tag = re.fullmatch(
            r"([^/]+/[^/]+)/\.github/workflows/([a-z-]+)\.yml@(.+)", job["uses"]).groups()
        assert (repo, tag) == ("acme/cloud-factory", f"v{__version__}")
        call = workflow(name)["on"]["workflow_call"]
        for given, declared in ((job["with"], call["inputs"]), (job["secrets"], call["secrets"])):
            assert set(given) <= set(declared)
            assert {key for key, value in declared.items() if value["required"]} <= set(given)
        called[name] = job
    assert set(called) == {"factory-check", "factory-apply"}


def test_guides_variables_are_those_the_workflows_read():
    used = {name for file in ("factory-check", "factory-apply")
            for name in re.findall(r"vars\.(\w+)",
                                   (WORKFLOWS / f"{file}.yml").read_text(encoding="utf-8"))}
    assert set(re.findall(r"^\| `(FACTORY_\w+)` \|", guide(), re.MULTILINE)) == used


def test_guides_app_permissions_cover_what_the_workflows_ask_for():
    asked = {"reader": {}, "writer": {}}
    for file in ("factory-check", "factory-apply", "app-deploy"):
        for job in workflow(file)["jobs"].values():
            for step in job["steps"]:
                if step.get("uses", "").startswith("actions/create-github-app-token@"):
                    app = "writer" if "WRITER" in step["with"]["client-id"] else "reader"
                    asked[app].update(
                        {key.removeprefix("permission-"): value
                         for key, value in step["with"].items() if key.startswith("permission-")})
    for app, wanted in asked.items():
        [row] = re.findall(rf"^\| {app} \|[^|]*\|([^|]*)\|$", guide(), re.MULTILINE)
        granted = {name.strip().lower().replace(" ", "-"): level.strip()
                   for name, level in (part.split(":") for part in row.split(","))}
        assert granted == wanted, app


@pytest.mark.parametrize("name", READ_BY_PEOPLE)
def test_nothing_is_said_to_be_missing_that_is_built(name):
    text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
    for phrase in ("does not exist yet", "later release", "next release"):
        assert phrase not in text


def anchors(path):
    """The names GitHub gives the headings of a file."""
    text = re.sub(r"^```.*?^```", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE | re.DOTALL)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
            for heading in re.findall(r"^#+ +(.+)$", text, re.MULTILINE)}


@pytest.mark.parametrize("name", READ_BY_PEOPLE)
def test_links_between_the_documents_lead_somewhere(name):
    source = ROOT / name
    for link in re.findall(r"\]\(([^)\s]+)\)", source.read_text(encoding="utf-8")):
        if "://" in link:
            continue
        file, _, anchor = link.partition("#")
        target = (source.parent / file) if file else source
        assert target.exists(), link
        if anchor:
            assert anchor in anchors(target), link
