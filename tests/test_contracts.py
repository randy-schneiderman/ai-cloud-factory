"""docs/contracts.md is what the cloud modules are written from, so it must match the code."""
import json
import re
from importlib import resources
from pathlib import Path

import pytest

from cloud_factory import catalog

CONTRACTS = Path(__file__).parents[1] / "docs" / "contracts.md"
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
@pytest.mark.parametrize("name", FACTORY_ITEMS)
def test_rendered_outputs_match_the_document(cloud, name, render_kind):
    assert set(render_kind(cloud, name)["output"]) == names(cell(name, 2))


@pytest.mark.parametrize("cloud", CLOUDS)
def test_app_modules_take_the_documented_context(cloud, render_cloud, documented_inputs):
    module = render_cloud(cloud)["module"]["api_postgres"]
    assert set(module) - {"source"} == documented_inputs("context") == {"context"}
    assert set(module["context"]) == inside_brackets(cell("context", 1))


def test_deploy_workflow_is_the_companys_mirror(render_kind):
    assert render_kind("aws", "boundary")["module"]["boundary"]["deploy_workflow"] == (
        "acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.1.0")


def handoff_schema():
    text = resources.files("cloud_factory").joinpath("data/schemas/handoff.v1.json").read_text()
    return json.loads(text)


@pytest.mark.parametrize("heading,schema", [
    ("`state`", lambda doc: doc["$defs"]["state"]),
    ("`deploy_identity`", lambda doc: doc["properties"]["identity"])])
def test_returned_shapes_match_the_handoff_schema(heading, schema):
    documented = {name for row in rows(heading) for name in names(row[0])}
    assert documented == set(schema(handoff_schema())["properties"])


def test_enforced_by_names_every_guardrail():
    documented = {name for row in rows("Guardrails") for name in names(row[0])}
    assert documented == set(handoff_schema()["properties"]["guardrails"]["required"])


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
