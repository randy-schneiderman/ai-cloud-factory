# Factory Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the cloud-independent half of the factory: spec formats, defaults, checks, handoff file, Terraform root rendering and interview, all testable offline.

**Architecture:** A small Python package reads YAML specs, validates them against published JSON Schemas, combines defaults with a company's differences, and writes either a handoff file or a Terraform root file (`main.tf.json`) made only of `terraform`, `provider`, `module`, `output` blocks. All cloud resources live in catalog modules, which later plans build against the contracts fixed here.

**Tech Stack:** Python 3.11+, PyYAML 6, jsonschema 4 (Draft 2020-12), pytest, git. No Terraform binary is needed for this plan.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`

## Where this plan sits

| Plan | Delivers | Can start |
|---|---|---|
| **1. Factory core (this plan)** | Schemas, checks, handoff, rendering, interview | now |
| 2a / 2b / 2c. Azure, AWS, GCP | Per cloud: `foundation`, `account` and `boundary`, five examples, org detection, simulated-provider tests | after plan 1, **in parallel** |
| 3. Pipelines and agent acceptance | GitHub Actions workflows, agent guide, milestone 1 acceptance run | after 2a–2c |
| 4. Live proof | Milestone 2, per cloud | when test orgs exist |

Plans 2a–2c are written once Task 8 of this plan is merged, so they are written against real interfaces.

## Global Constraints

- Terraform or native CLI only. No Bicep, ARM templates or CloudFormation.
- The renderer never writes `resource` or `data` blocks.
- The same spec always produces byte-identical output.
- Specs and handoff files never contain secrets.
- Unknown settings are an error in every spec.
- Developers cannot set a version, a locked setting, a raw module or custom Terraform.
- Networks are company owned. Nothing here creates one.
- Rendered roots require Terraform `>= 1.11.0` (needed for S3 native state locking). Provider versions are constrained by the modules, not the root.
- Clouds are spelled `azure`, `aws`, `gcp`. Tiers are `module`, `solution`, `blueprint`.
- Every rejected spec reports all its problems at once, as `path: message`.
- License: Apache 2.0.

## Review Focus

1. **A setting containing `${...}` or `%{...}`:** must reach the cloud as literal text, never run as a Terraform expression (Task 7).
2. **A team edits its own handoff file** to approve an item or allow combining: the check uses the factory's published copy and rejects the edit (Task 6).
3. **Unquoted YAML values:** `cost_center: 0123` is silently read as the number 83, so it must be rejected with advice to quote it; an unquoted date must work (Task 1).
4. **Two apps whose names join to the same boundary ID** (`a-b` + `c`, `a` + `b-c`): rejected, naming both requests (Task 3).
5. **An exception on its expiry day:** still valid that day, gone the next (Task 2).

## File Structure

```
cloud-factory/
  LICENSE  README.md  pyproject.toml
  docs/contracts.md                    what foundation, account, boundary and catalog items must accept and return
  src/cloud_factory/
    errors.py       SpecError
    documents.py    safe YAML in and out
    schemas.py      schema validation
    company.py      defaults + differences, exceptions
    boundaries.py   requests to boundaries, names
    catalog.py      reading and checking catalog items
    handoff.py      building the handoff file
    apps.py         checking an app spec
    render.py       Terraform root files
    interview.py    answers to company spec
    cli.py          command line
    data/defaults.yaml
    data/schemas/{company,request,handoff,app,catalog-item}.v1.json
  interview/{README.md,questions.yaml}
  tests/            one test file per module, plus conftest.py and samples/
```

---

### Task 1: Reading and validating specs

**Files:**
- Create: `pyproject.toml`, `LICENSE`, `README.md`, `.gitignore`, `src/cloud_factory/{__init__,errors,documents,schemas}.py`, `src/cloud_factory/data/schemas/*.v1.json`
- Test: `tests/test_documents.py`, `tests/test_schemas.py`

**Interfaces:**
- Produces:
  - `SpecError(problems: list[str])`, with `.problems`; `str()` joins them with newlines
  - `load_yaml(path: Path) -> dict`, `parse_yaml(text: str) -> dict`, `dump_yaml(doc: dict) -> str` (keeps key order)
  - `validate(doc: dict, kind: str) -> None`, kind one of `company`, `request`, `handoff`, `app`, `catalog-item`

- [ ] **Step 1: Set up the package.** The repo and branch already exist. Package `cloud_factory`, src layout, version `0.1.0`, dependencies `PyYAML>=6,<7` and `jsonschema>=4.20,<5`, dev extra `pytest`, console script `cloud-factory = cloud_factory.cli:main`, `data/**` included as package data, and pytest `pythonpath = ["src"]` so tests run without installing the package.

- [ ] **Step 2: Write the failing document tests**

```python
def test_dates_stay_text():
    assert parse_yaml("expires: 2027-01-31") == {"expires": "2027-01-31"}

def test_duplicate_key_rejected():
    with pytest.raises(SpecError, match="app: appears twice"):
        parse_yaml("app: one\napp: two")

@pytest.mark.parametrize("text", ["", "- a list", "just text"])
def test_top_level_must_be_a_map(text):
    with pytest.raises(SpecError):
        parse_yaml(text)

def test_python_tags_rejected():
    with pytest.raises(SpecError):
        parse_yaml("a: !!python/object/apply:os.system ['true']")
```

- [ ] **Step 3: Run** `pytest tests/test_documents.py -v`. Expected: FAIL, import error.
- [ ] **Step 4: Implement `errors.py` and `documents.py`.** Subclass `yaml.SafeLoader`: drop the timestamp resolver, reject duplicate keys. Turn every YAML error into `SpecError`.
- [ ] **Step 5: Run again.** Expected: PASS.

- [ ] **Step 6: Write the five schemas.** Draft 2020-12, `additionalProperties: false` on every object with fixed keys. Each has a constant `schema` field: `company/v1`, `request/v1`, `handoff/v1`, `app/v1`, `catalog-item/v1`. `*` means required.

**company** (validated twice: first the company's file, kind `company`, where only `schema`, `factory_version`, `company`, `cloud` are required and maps may be partly filled, though entries inside lists keep their own `*` fields; then the combined result, kind `effective`, with all `*` fields required)

| Field | Shape |
|---|---|
| `factory_version`* `company`* | version; `^[a-z][a-z0-9]{1,11}$` |
| `cloud`* | one cloud. A multi-cloud company keeps one company spec per cloud |
| `starting_point`* | `new` or `existing` |
| `org`* | `root_id`*, `billing_id`*, `parent_id` (required when `existing`) |
| `mirror`* | `factory_repo`* as `owner/name` |
| `factory_state`* | same shape as handoff `state` |
| `hierarchy`* | list of paths such as `workloads/prod`, unique, lower case |
| `iam`* | `platform_group`*; `trusted`: list of `{group*, boundaries*: [glob]}`; `extra_access`: list of `{group*, role*, place*}`, role one of `reader`, `auditor`, `billing_reader` (read-only by design: No ClickOps) |
| `guardrails`* | `allowed_regions`* non-empty; `public_ip`*, `public_storage`*, `identity_keys`*: `denied` or `allowed`; `encryption_at_rest`*: `required` or `optional`; `audit_logs`*: `central` or `local`; `required_tags`* list |
| `policies` | list of `{name*, place*, file*}`, a native policy file applied at that place |
| `exceptions` | list of `{guardrail*, value*, boundaries*: [exact id], reason*, expires*}` |
| `naming`* | `boundary`*, `resource`* patterns |
| `tags` | map of text to text |
| `networks` | list of `{name*, env*, region*, id*, subnets*: [text]}` |
| `catalog`* | `sources`*: list of `{name*, url*}`; `approved`*: map of item to `{source*, version*, locked: map}`. In the company's file only, an item may be `false`, meaning not approved |
| `platform_team`* | `discuss`*, `work_items`*: `{system*, project*, template*}` |

**request:** `app`* `^[a-z]([a-z0-9-]*[a-z0-9])?$`, `owner_group`*, `team_repo`* `owner/name`, `cost_center`* text, `region`*, `environments`* map of env (same pattern as `app`) to `{place*, network, region}`.

**handoff:** as the spec's section 6.4 sample, with `boundary.cloud_id`* added; `state` = `{bucket*, prefix*}` plus optional `region`, `storage_account`, `resource_group`; `identity` = `{deploy_as*, auth*: oidc}` plus optional `tenant_id`; `network` an object or `null`; each guardrail as `{value, enforced_by: cloud | pipeline}`; catalog entries `{item*, tier*, version*, fits*, needs_network*, locked*, settings_schema*}` with `settings_schema` the schema itself, so an agent needs no second download.

**app:** `boundary`* path, `use`* non-empty list; each entry has exactly one of `blueprint` or `solution`, plus `name`, `settings`, and `no_blueprint_fits` (non-empty, required with `solution`, forbidden with `blueprint`).

**catalog-item:** `item`* `<cloud>/<name>`, `tier`*, `version`* `x.y.z`, `fits`* (one line: when to use it), `needs_network`*, `uses`* list of `<item>@<version>`, `outputs`* list, `settings`* a JSON Schema object.

- [ ] **Step 7: Write the failing schema tests.** Put one valid document of each kind in `tests/samples/valid/`.

```python
@pytest.mark.parametrize("kind", ["company", "request", "handoff", "app", "catalog-item"])
def test_valid_sample_passes(kind):
    validate(load_yaml(SAMPLES / "valid" / f"{kind}.yaml"), kind)

def test_number_where_text_needed_says_to_quote(request_doc):
    request_doc["cost_center"] = 83
    with pytest.raises(SpecError, match='cost_center: .*put it in quotes'):
        validate(request_doc, "request")

def test_every_problem_is_reported(request_doc):
    del request_doc["app"]; request_doc["colour"] = "red"
    with pytest.raises(SpecError) as e:
        validate(request_doc, "request")
    assert len(e.value.problems) == 2

def test_app_cannot_state_a_version(app_doc):
    app_doc["use"][0]["version"] = "1.0.0"
    with pytest.raises(SpecError, match=r"use\[0\]"):
        validate(app_doc, "app")

def test_solution_needs_a_reason(app_doc):
    app_doc["use"] = [{"solution": "aws/api-postgres"}]
    with pytest.raises(SpecError, match="no_blueprint_fits"):
        validate(app_doc, "app")

def test_existing_org_needs_parent(effective_doc):
    effective_doc["starting_point"] = "existing"; effective_doc["org"].pop("parent_id", None)
    with pytest.raises(SpecError, match="parent_id"):
        validate(effective_doc, "effective")
```

- [ ] **Step 8: Run** `pytest tests/test_schemas.py -v`. Expected: FAIL. Then implement `validate` (it also accepts kind `effective`) and run until PASS.
- [ ] **Step 9: Commit** `feat: read and validate specs`

---

### Task 2: Company defaults, differences and exceptions

**Files:** Create `src/cloud_factory/company.py`, `src/cloud_factory/data/defaults.yaml`. Test `tests/test_company.py`.

**Interfaces:**
- Consumes: `load_yaml`, `validate`, `SpecError`
- Produces:
  - `load_defaults(cloud: str) -> dict`
  - `effective_company(overrides: dict) -> dict`
  - `guardrails_for(company: dict, boundary_id: str, today: date) -> dict`

- [ ] **Step 1: Write `defaults.yaml`** with exactly:

```yaml
starting_point: new
hierarchy: [platform, workloads/prod, workloads/nonprod]
guardrails:
  public_ip: denied
  public_storage: denied
  encryption_at_rest: required
  identity_keys: denied
  audit_logs: central
  required_tags: [app, owner, environment, cost_center]
naming:
  boundary: "{org}-{app}-{env}"
  resource: "{org}-{app}-{env}-{resource}"
iam: { trusted: [], extra_access: [] }
policies: []
exceptions: []
tags: {}
networks: []
```

`allowed_regions` has no default on purpose: the company must choose. `load_defaults` adds `<cloud>/foundation`, `<cloud>/account`, `<cloud>/boundary` and the five example items to `catalog.approved`, all at `0.1.0` from source `public` (the company must define that source, with the URL of its own catalog mirror): `api-postgres`, `vm-backup`, `kubernetes-service`, `data-landing-zone`, `private-ai-docs`.

- [ ] **Step 2: Write the failing tests**

```python
def test_maps_combine_and_lists_replace(company_doc):
    company_doc["guardrails"] = {"allowed_regions": ["us-east-1"], "required_tags": ["app"]}
    result = effective_company(company_doc)["guardrails"]
    assert result["required_tags"] == ["app"]
    assert result["public_ip"] == "denied"

def test_missing_regions_reported(company_doc):
    del company_doc["guardrails"]
    with pytest.raises(SpecError, match="allowed_regions"):
        effective_company(company_doc)

def test_version_must_match_running_factory(company_doc):
    company_doc["factory_version"] = "9.9.9"
    with pytest.raises(SpecError, match="factory_version"):
        effective_company(company_doc)

@pytest.mark.parametrize("today,expected", [("2027-01-31", "allowed"), ("2027-02-01", "denied")])
def test_exception_lasts_through_its_expiry_day(company, today, expected):
    company["exceptions"] = [{"guardrail": "public_ip", "value": "allowed",
        "boundaries": ["acme-orders-dev"], "reason": "partner test", "expires": "2027-01-31"}]
    assert guardrails_for(company, "acme-orders-dev", date.fromisoformat(today))["public_ip"] == expected

def test_exception_only_affects_named_boundary(company): ...   # same exception; acme-orders-prod stays "denied"

def test_item_can_be_unapproved(company_doc):
    company_doc.setdefault("catalog", {}).setdefault("approved", {})["aws/vm-backup"] = False
    assert "aws/vm-backup" not in effective_company(company_doc)["catalog"]["approved"]

@pytest.mark.parametrize("name", ["foundation", "account", "boundary"])
def test_factory_items_cannot_be_unapproved(company_doc, name): ...   # False -> SpecError naming the item

def test_impossible_expiry_date_rejected(company_doc): ...            # expires "2027-13-45" -> SpecError "expires"

def test_unknown_places_and_sources_reported(company_doc):
    company_doc["policies"] = [{"name": "p", "place": "nowhere", "file": "p.json"}]
    with pytest.raises(SpecError, match=r"policies\[0\].place: nowhere"):
        effective_company(company_doc)
```

- [ ] **Step 3: Run** `pytest tests/test_company.py -v`. Expected: FAIL.
- [ ] **Step 4: Implement.** `effective_company` validates `company`, combines, validates `effective`, then checks references: every `place` is in `hierarchy`, every approved `source` exists, exception `value` is legal for its guardrail. A `null` override is an error. Neither input is changed.
- [ ] **Step 5: Run.** Expected: PASS. **Commit** `feat: combine company spec with defaults`

---

### Task 3: Requests to boundaries

**Files:** Create `src/cloud_factory/boundaries.py`. Test `tests/test_boundaries.py`.

**Interfaces:**
- Consumes: `effective_company` output
- Produces:
  - `Boundary` frozen dataclass: `id, cloud, app, env, region, place, cost_center, owner_group, team_repo: str`, `network: dict | None`
  - `expand_request(company: dict, request: dict) -> list[Boundary]`
  - `check_requests(company: dict, requests: dict[str, dict]) -> list[Boundary]` (key is the file name, used in messages)
  - `state_bucket_name(cloud: str, boundary_id: str) -> str`
  - `boundary_tags(company: dict, b: Boundary) -> dict[str, str]`

- [ ] **Step 1: Write the failing tests**

```python
def test_one_boundary_per_environment(company, request_doc):
    assert [b.id for b in expand_request(company, request_doc)] == ["acme-orders-dev", "acme-orders-prod"]

def test_same_id_from_two_requests_rejected(company, make_request):
    with pytest.raises(SpecError, match="acme-a-b-c.*one.yaml.*two.yaml"):
        check_requests(company, {"one.yaml": make_request(app="a-b", envs=["c"]),
                                 "two.yaml": make_request(app="a", envs=["b-c"])})

@pytest.mark.parametrize("cloud,limit", [("gcp", 30), ("aws", 50), ("azure", 64)])
def test_id_too_long_rejected_with_limit(cloud, limit, make_company, make_request):
    with pytest.raises(SpecError, match=str(limit)):
        expand_request(make_company(cloud), make_request(app="a" * 60))

def test_region_place_and_network_must_exist(company, make_request): ...
    # region "mars-1", place "nowhere", network "ghost" -> three problems in one SpecError

def test_network_must_match_environment_and_region(company, make_request): ...
    # network recorded for prod, requested for dev -> SpecError matching "network"

def test_state_bucket_names():
    assert state_bucket_name("gcp", "acme-orders-dev") == "acme-orders-dev-tfstate"
    azure = state_bucket_name("azure", "acme-a-very-long-application-dev")
    assert len(azure) <= 24 and azure.isalnum() and azure.islower()
    assert azure != state_bucket_name("azure", "acme-a-very-long-application-prod")

def test_required_tags_are_filled(company, request_doc):
    b = expand_request(company, request_doc)[0]
    assert boundary_tags(company, b) == {"app": "orders", "owner": "team-orders",
                                         "environment": "dev", "cost_center": "1234"}
```

- [ ] **Step 2: Run** `pytest tests/test_boundaries.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Boundary IDs are never shortened: too long is an error, because people type them. Only Azure storage account names are shortened: remove hyphens, keep the first 18 characters, add the first 6 hex characters of the boundary ID's SHA-256. `boundary_tags` adds the company's `tags`, and a required tag with no value is an error.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: turn requests into boundaries`

---

### Task 4: Catalog items

**Files:** Create `src/cloud_factory/catalog.py`. Test `tests/test_catalog.py`; add a `catalog_repo` fixture to `tests/conftest.py` that builds a temporary git repo.

**Interfaces:**
- Produces:
  - `CatalogItem` frozen dataclass: `item, tier, version, path, fits, source_url: str`, `needs_network: bool`, `uses, outputs: tuple[str, ...]`, `settings, locked: dict`
  - `load_item(clone: Path, source_url: str, item: str, version: str) -> CatalogItem`
  - `approved_items(company: dict, clones: dict[str, Path]) -> dict[str, CatalogItem]`
  - `check_catalog(root: Path) -> None`
- Fixed layout: `<cloud>/<modules|solutions|blueprints>/<name>/item.yaml`. Fixed tag: `<cloud>/<name>/v<version>`.

- [ ] **Step 1: Write the failing tests**

```python
def test_reads_the_tagged_version_not_the_working_copy(catalog_repo):
    catalog_repo.release("aws/solutions/api-postgres", "1.0.0", fits="old")
    catalog_repo.release("aws/solutions/api-postgres", "1.1.0", fits="new")
    assert load_item(catalog_repo.path, URL, "aws/api-postgres", "1.0.0").fits == "old"

def test_missing_version_names_item_and_version(catalog_repo): ...   # SpecError matching "aws/api-postgres.*9.9.9"

def test_company_locks_are_attached(company, catalog_repo): ...
    # locked {"backup_days": 30} in approved -> item.locked == {"backup_days": 30}

def test_lock_must_be_a_real_setting(company, catalog_repo): ...     # locked {"nope": 1} -> SpecError "nope"

@pytest.mark.parametrize("tier,uses_tier,ok", [
    ("blueprint", "solution", True), ("blueprint", "module", True), ("solution", "module", True),
    ("solution", "solution", False), ("module", "module", False), ("solution", "blueprint", False)])
def test_each_tier_uses_only_lower_tiers(tier, uses_tier, ok, catalog_repo): ...

@pytest.mark.parametrize("name", ["source", "version", "providers", "count", "for_each", "depends_on", "context"])
def test_reserved_setting_names_rejected(name, catalog_repo): ...    # SpecError matching name
```

- [ ] **Step 2: Run** `pytest tests/test_catalog.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Read files with `git show <tag>:<path>`, passed as an argument list, never through a shell. `check_catalog` works on the files as they stand and also checks that each folder matches its item name, tier and cloud.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: read and check catalog items`

---

### Task 5: The handoff file

**Files:** Create `src/cloud_factory/handoff.py`. Test `tests/test_handoff.py`.

**Interfaces:**
- Consumes: `Boundary`, `boundary_tags`, `guardrails_for`, `CatalogItem`
- Produces: `build_handoff(company: dict, boundary: Boundary, account: dict, outputs: dict, approved: dict[str, CatalogItem], today: date) -> dict`
- `account` is the `account` solution's result: `{"cloud_id": str, "admin_role": str | None}`
- `outputs` is the `boundary` solution's result: `{"state": {...}, "deploy_identity": {...}, "enforced_by": {guardrail: "cloud" | "pipeline"}}`

- [ ] **Step 1: Write the failing tests**

```python
def test_handoff_is_valid_and_complete(handoff):
    validate(handoff, "handoff")
    assert handoff["boundary"]["cloud_id"] == "111122223333"
    assert handoff["guardrails"]["public_ip"] == {"value": "denied", "enforced_by": "cloud"}

def test_blueprints_listed_before_solutions(handoff):
    tiers = [i["tier"] for i in handoff["catalog"]]
    assert tiers == sorted(tiers)            # "blueprint" sorts before "solution"

def test_factory_internals_not_offered(handoff):
    names = {i["item"] for i in handoff["catalog"]}
    assert not names & {"aws/foundation", "aws/account", "aws/boundary"}
    assert all(i["tier"] != "module" for i in handoff["catalog"])

@pytest.mark.parametrize("group,pattern,expected", [
    ("team-orders", "acme-orders-*", True), ("team-orders", "acme-billing-*", False), ("team-other", "*", False)])
def test_combining_needs_group_and_boundary_match(group, pattern, expected, build):
    assert build(trusted=[{"group": group, "boundaries": [pattern]}])["permissions"]["may_combine_solutions"] is expected

def test_unexpected_output_fields_rejected(build):
    with pytest.raises(SpecError):
        build(outputs_extra={"secret_key": "x"})

def test_same_inputs_same_bytes(build):
    assert dump_yaml(build()) == dump_yaml(build())
```

- [ ] **Step 2: Run** `pytest tests/test_handoff.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Within a tier, sort by item name. `naming.pattern` is the company's resource pattern with everything but `{resource}` filled in.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: build the handoff file`

---

### Task 6: Checking an app spec

**Files:** Create `src/cloud_factory/apps.py`. Test `tests/test_apps.py`.

**Interfaces:**
- Consumes: `CatalogItem`, handoff dict
- Produces:
  - `Use` frozen dataclass: `name: str, item: CatalogItem, settings: dict` (locked values already applied)
  - `check_app(app: dict, team_handoff: dict, published_handoff: dict, approved: dict[str, CatalogItem]) -> list[Use]`
- A setting may take another item's output: `{ from: api.database_host }`.

- [ ] **Step 1: Write the failing tests**

```python
def test_edited_handoff_rejected(app_doc, handoff, approved):
    edited = copy.deepcopy(handoff); edited["permissions"]["may_combine_solutions"] = True
    with pytest.raises(SpecError, match="handoff.*differs from the published copy"):
        check_app(app_doc, edited, handoff, approved)

def test_several_blueprints_allowed(check): ...            # two blueprints, ordinary developer -> two Uses
def test_one_solution_allowed_with_reason(check): ...      # ordinary developer -> one Use
def test_two_solutions_need_trust(check): ...              # ordinary -> SpecError "combine"; trusted -> two Uses
def test_wiring_outputs_needs_trust(check): ...            # {"from": "api.database_host"}: ordinary -> SpecError; trusted -> ok
def test_unknown_output_rejected(check): ...               # trusted, "api.nope" -> SpecError "nope"
def test_circular_wiring_rejected(check): ...              # trusted, a<->b -> SpecError "circle"
def test_unapproved_item_rejected(check): ...              # SpecError names the item and platform_team.discuss
def test_wrong_tier_word_rejected(check): ...              # {"blueprint": "aws/api-postgres"} -> SpecError "is a solution"
def test_locked_setting_rejected_even_if_same_value(check): ...   # SpecError "backup_days.*locked"
def test_setting_checked_against_item_schema(check): ...   # {"size": "enormous"} -> SpecError "use[0].settings.size"
def test_item_needing_network_rejected_without_one(check): ...    # handoff network None -> SpecError "network"
def test_item_used_twice_needs_names(check): ...           # same item twice, no name -> SpecError "name"
```

- [ ] **Step 2: Run** `pytest tests/test_apps.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Permissions, network and item versions come only from `published_handoff`. A default `name` is the item name with hyphens as underscores; names must match `^[a-z][a-z0-9_]*$`. Leave out `from` settings, and their `required` entries, when validating against the item's schema.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: check app specs`

---

### Task 7: Terraform root files

**Files:** Create `src/cloud_factory/render.py`. Test `tests/test_render.py`.

**Interfaces:**
- Consumes: `Boundary`, `Use`, `CatalogItem`, `guardrails_for`, `boundary_tags`, `state_bucket_name`
- Produces (each returns a dict in Terraform JSON form):
  - `render_foundation(company: dict, approved: dict[str, CatalogItem], today: date) -> dict`
  - `render_account(company: dict, boundary: Boundary, place_ids: dict[str, str], approved: dict[str, CatalogItem], today: date) -> dict`
  - `render_boundary(company: dict, boundary: Boundary, account: dict, approved: dict[str, CatalogItem], today: date) -> dict`
  - `render_app(handoff: dict, uses: list[Use]) -> dict`
  - `to_tf_json(doc: dict) -> str` (sorted keys, two-space indent, trailing newline)

- **Why two roots per boundary:** Terraform must sign in to an account before it can fill it, and cannot do that in the run that creates it. `account` creates an empty subscription, account or project. `boundary` then fills it. A company that can't create Azure subscriptions automatically skips `account` and supplies the ID.

- [ ] **Step 1: Write the failing tests**

```python
def test_only_allowed_blocks(all_rendered):
    for doc in all_rendered:                      # foundation, account, boundary and app, for each cloud
        assert set(doc) <= {"terraform", "provider", "module", "output"}

def test_source_is_pinned(app_tf):
    assert app_tf["module"]["api_postgres"]["source"] == (
        "git::https://example.com/catalog.git//aws/solutions/api-postgres?ref=aws/api-postgres/v1.2.0")

@pytest.mark.parametrize("given,written", [("${file(\"/etc/passwd\")}", "$${file(\"/etc/passwd\")}"),
                                           ("%{ if true }", "%%{ if true }"), ("$5", "$5")])
def test_text_is_never_an_expression(given, written, render_with):
    assert render_with(note=given)["module"]["api_postgres"]["note"] == written

def test_text_inside_lists_and_keys_is_escaped(render_with): ...    # nested list, map value and map key

def test_wiring_becomes_a_reference(trusted_tf):
    assert trusted_tf["module"]["worker"]["database_host"] == "${module.api.database_host}"

@pytest.mark.parametrize("cloud,backend,must_have", [
    ("aws", "s3", {"use_lockfile": True, "encrypt": True}),
    ("azure", "azurerm", {"use_oidc": True, "use_azuread_auth": True}),
    ("gcp", "gcs", {})])
def test_backend_per_cloud(cloud, backend, must_have, render_cloud):
    assert must_have.items() <= render_cloud(cloud)["terraform"]["backend"][backend].items()

def test_provider_is_fixed_to_the_boundary(render_cloud):
    assert render_cloud("aws")["provider"]["aws"]["allowed_account_ids"] == ["111122223333"]
    assert render_cloud("azure")["provider"]["azurerm"]["subscription_id"] == "sub-1"
    assert render_cloud("gcp")["provider"]["google"]["project"] == "acme-orders-dev"

def test_boundary_root_signs_in_to_the_new_account(render_kind):
    aws = render_kind("aws", "boundary")["provider"]["aws"]
    assert aws["allowed_account_ids"] == ["111122223333"]
    assert aws["assume_role"]["role_arn"] == "arn:aws:iam::111122223333:role/FactoryAdmin"

def test_expired_exceptions_not_sent_to_foundation(company, approved): ...
    # one expired, one current -> module.foundation.exceptions holds only the current one

def test_boundary_state_is_separate_and_never_the_teams(company, boundaries): ...
    # two boundaries -> different state paths, both in company["factory_state"]["bucket"]

def test_output_is_stable(render_with):
    assert to_tf_json(render_with(note="a")) == to_tf_json(render_with(note="a"))
```

- [ ] **Step 2: Run** `pytest tests/test_render.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Escape every text value and map key from a spec, at any depth; only references this code creates stay unescaped. State paths: `foundation`, `boundaries/<id>/account`, `boundaries/<id>/contents`, and the handoff's `state.prefix` for apps. Module inputs follow Task 8's contract. The three factory roots re-export every contract output. `admin_role` is a full role ARN on AWS and `None` elsewhere; with `None`, no `assume_role` is written.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: render Terraform root files`

---

### Task 8: Contracts the cloud plans build against

**Files:** Create `docs/contracts.md`. Test `tests/test_contracts.py`.

**Interfaces:**
- Produces, for plans 2a–2c:

| Item | Inputs | Outputs |
|---|---|---|
| `<cloud>/foundation` | `company, starting_point, org, hierarchy, iam, guardrails, exceptions, policies, networks, mirror, tags` | `place_ids` (map of path to provider ID) |
| `<cloud>/account` | `boundary` (`id, app, env, region, place, place_id`), `owner_group, org, guardrails, tags, network` | `cloud_id, admin_role` |
| `<cloud>/boundary` | `boundary` (`id, app, env, region, place, cloud_id`), `team_repo, deploy_workflow, guardrails, tags, network, state_bucket` | `state, deploy_identity, enforced_by` |
| Any solution or blueprint | `context` (`boundary, naming, tags, network, guardrails`) plus its own settings | whatever `item.yaml` lists |

`deploy_workflow` is `<mirror.factory_repo>/.github/workflows/app-deploy.yml@refs/tags/v<factory_version>`. The boundary's deploy identity must trust only that workflow, running from `team_repo` in environment `env`.

- [ ] **Step 1: Write the failing test.** Put the table in `docs/contracts.md` and read the names from it, so the document cannot drift from the code.

```python
@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
@pytest.mark.parametrize("name", ["foundation", "account", "boundary"])
def test_rendered_inputs_match_the_document(cloud, name, render_kind, documented_inputs):
    rendered = set(render_kind(cloud, name)["module"][name]) - {"source"}
    assert rendered == documented_inputs(name)

def test_deploy_workflow_is_the_companys_mirror(render_kind):
    assert render_kind("aws", "boundary")["module"]["boundary"]["deploy_workflow"] == (
        "acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.1.0")
```

- [ ] **Step 2: Run** `pytest tests/test_contracts.py -v`. Expected: FAIL.
- [ ] **Step 3: Write the document** with the table, the meaning of each field, and these rules: people get read-only access, granted by `account`; an account is protected from being destroyed; with `existing`, `foundation` creates only below `org.parent_id`. Fix any mismatch in `render.py`.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `docs: fix the contracts for cloud modules`

---

### Task 9: Interview

**Files:** Create `src/cloud_factory/interview.py`, `interview/README.md`, `interview/questions.yaml`, `tests/samples/answers/{azure,aws,gcp}-{new,existing}.yaml`. Test `tests/test_interview.py`.

**Interfaces:**
- Consumes: `load_defaults`, `effective_company`
- Produces:
  - `company_from_answers(questions: list[dict], answers: dict, existing: dict | None = None) -> dict`
  - `summary(company_spec: dict) -> str` (plain-language Markdown for reviewers)
- Question shape: `{id, topic, ask, why, writes: <dotted path>, only_if: {<path>: <value>}}`. `answers` maps question `id` to a value; an answer left out means "keep the default".

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("name", ["azure-new", "azure-existing", "aws-new", "aws-existing", "gcp-new", "gcp-existing"])
def test_sample_answers_give_a_valid_company(name, questions, answers):
    effective_company(company_from_answers(questions, answers(name)))

def test_answers_equal_to_the_default_are_not_written(questions, answers): ...
    # answering public_ip "denied" -> no "public_ip" anywhere in the spec

def test_rerun_changes_only_what_was_answered(questions, existing_spec): ...
    # answer only "discuss" -> result equals existing_spec except platform_team.discuss

def test_every_question_writes_a_real_setting(questions): ...   # each `writes` path resolves in the company schema
def test_every_flexible_area_is_asked_about(questions):
    assert {q["topic"] for q in questions} == {"provider", "starting point", "identity", "billing", "hierarchy",
        "access", "policies", "security", "naming", "tags", "regions", "networks", "catalog", "platform team"}
def test_unknown_answer_rejected(questions): ...                # SpecError names the id
```

- [ ] **Step 2: Run** `pytest tests/test_interview.py -v`. Expected: FAIL.
- [ ] **Step 3: Write `questions.yaml`.** The hierarchy question asks where rules, access or billing differ. It must not ask "environments or business units?".
- [ ] **Step 4: Write `interview/README.md`** for any coding agent, with these rules: change nothing in the cloud; ask one question at a time and show its default; propose a hierarchy from the answers and explain why; prefer CLI for first-time setup and list any console-only step; never accept a secret; finish by showing `summary` and opening a pull request.
- [ ] **Step 5: Implement and run.** Expected: PASS. **Commit** `feat: add the company interview`

---

### Task 10: Command line and end-to-end check

**Files:** Create `src/cloud_factory/cli.py`; modify `README.md`. Test `tests/test_cli.py`.

**Interfaces:**
- Produces: `main(argv: list[str] | None = None) -> int`. Exit 0 on success; 1 on a rejected spec, with problems on stderr; 2 on wrong usage. No tracebacks for bad input.

| Command | Result on stdout |
|---|---|
| `company <spec>` | effective settings as YAML |
| `interview <answers> [--existing <spec>]` | company spec |
| `requests <spec> <request>...` | one line per boundary |
| `foundation <spec> --catalog NAME=PATH [--today DATE]` | root file |
| `account <spec> <request> --env E --places FILE --catalog NAME=PATH [--today DATE]` | root file |
| `boundary <spec> <request> --env E --account FILE --catalog NAME=PATH [--today DATE]` | root file |
| `handoff <spec> <request> --env E --account FILE --outputs FILE --catalog NAME=PATH [--today DATE]` | handoff file |
| `app <app-spec> --published FILE --company FILE --catalog NAME=PATH` | root file |
| `catalog <path>` | `ok` |

`--outputs`, `--account` and `--places` read the format of `terraform output -json`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_answers_to_app_root(cloud, run, tmp_path): ...
    # interview -> company -> requests -> foundation -> account -> boundary -> handoff -> app; every exit code 0,
    # and the last output parses as JSON with exactly one module block

def test_bad_spec_prints_every_problem_and_exits_1(run): ...   # two problems on stderr, no "Traceback"
def test_missing_file_exits_1_with_its_name(run): ...
```

- [ ] **Step 2: Run** `pytest tests/test_cli.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with `argparse`.
- [ ] **Step 4: Write `README.md`:** what it is, the four levels, the repos, the commands above, and the label "not proven in a live org".
- [ ] **Step 5: Run** `pytest -q`. Expected: everything passes. **Commit** `feat: add the command line`

---

## Spec coverage

| Design section | Where |
|---|---|
| 3 Constraints | Global Constraints; No ClickOps in Tasks 1, 8, 9 |
| 5 Levels, starting points, mirror | Tasks 1, 2, 8; built per cloud in plans 2a–2c |
| 5 Control Tower, Azure billing types, org detection | Plans 2a, 2b |
| 6.1 Interview / 6.2 Company spec | Tasks 9 / 1, 2 |
| 6.3 Requests | Task 3; approval and plan display in plan 3 |
| 6.4 Handoff | Task 5; pull requests, work item template and agent guide in plan 3 |
| 6.5 App spec, 7 Catalog and permissions | Tasks 4, 6, 7; pipeline-only identity in plans 2 and 3 |
| 8 Milestone 1 | Items 1, 3, 4 here; item 2 in plans 2a–2c; item 5 in plan 3 |
| 8 Milestone 2, 9 Factory identity | Plan 4; plans 2a–2c and 3 |
