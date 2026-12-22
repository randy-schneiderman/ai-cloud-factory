# Catalog Base Implementation Plan (plan 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the three cloud plans one catalog repo, one test method and one set of names, so they can be built in parallel without drifting apart.

**Architecture:** A new catalog repo holds all Terraform. Its tests run every item, and every root the factory writes, in real Terraform against simulated providers, with no cloud account. A `detect` command in the factory repo gets one small, read-only detector per cloud.

**Tech Stack:** Terraform 1.17.3 (`>= 1.11.0` required), Python 3.11+, pytest, PyYAML 6, git, the factory package.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`. **Contract:** `docs/contracts.md`. Both bind every task here and in plans 2a, 2b and 2c.

## Order

| Plan | File | Starts |
|---|---|---|
| 2. Base (this plan) | `2026-12-22-catalog-base.md` | first |
| 2a. Azure | `2026-12-22-catalog-azure.md` | after 2, in parallel |
| 2b. AWS | `2026-12-22-catalog-aws.md` | after 2, in parallel |
| 2c. GCP | `2026-12-22-catalog-gcp.md` | after 2, in parallel |

## Global Constraints

These bind plans 2, 2a, 2b and 2c.

- Terraform or native CLI only. No Bicep, ARM templates or CloudFormation.
- No module creates a network, subnet, route, peering or NAT gateway.
- No secret in a setting, an output, a test or a file.
- Modules have no `provider` or `backend` block. Only the cloud's own provider, `random` and `time`.
- `required_version = ">= 1.11.0"`. Provider limits: aws `>= 6.75, < 7`; azurerm `>= 5.16, < 6`; google `>= 8.12, < 9`; random `>= 3.9, < 4`; time `>= 0.14, < 1`.
- Every item is version `0.1.0`. Its folder is `<cloud>/<tier>s/<name>/` with `item.yaml`, `versions.tf`, `variables.tf`, `main.tf`, `outputs.tf`, `README.md`, `tests/*.tftest.hcl`. The five examples also have `tests/example.yaml`: a value for each required setting, used by the chain tests.
- Every rule in an `item.yaml` setting is also a variable `validation`, because a wired value is unknown when the spec is checked.
- A policy document is written with `jsonencode`. Simulated providers return random text for `aws_iam_policy_document`, which fails the provider's own check (tried on 2026-12-22).
- Obey `context.guardrails.*.value`, whoever enforces it.
- Apps, databases, search indexes, models with their own endpoint, clusters and VMs are reachable only on the company network, whatever the `public_ip` guardrail says.
- Storage always needs sign-in and is never public, but is not limited to the company network in version 0.1.0. Teams and pipelines load data from outside it. Each README says so.
- Anything known only from documentation is marked "not proven live" where a reader will see it.
- License Apache 2.0. Clouds are spelled `azure`, `aws`, `gcp`.

## Review Focus

1. **Two uses of one item in one boundary** must not clash on names: every item takes `name` (Task 2; each cloud's chain test uses one item twice).
2. **A long boundary ID** (64, 50 or 30 characters) must still give valid, unique resource names (`names` module in each cloud plan).
3. **A root that works alone but not after the previous step:** outputs of one step feed the next in the chain test (Task 1).
4. **The same setting meaning something else on another cloud:** checked by Task 2.
5. **A detector that changes something:** only allowlisted read-only commands can run (Task 3).

## File Structure

```
<catalog repo>/
  LICENSE  README.md  pyproject.toml
  shared_settings.yaml          settings and outputs that are the same on every cloud
  tests/
    harness.py                  runs a root or an item in Terraform with simulated providers
    conftest.py                 fixtures `chain` and `company_for`
    test_items.py  test_shared.py  test_chain.py
  <cloud>/
    mocks/<cloud>.tfmock.hcl    realistic computed values for the simulated provider
    modules/<name>/  solutions/<name>/  blueprints/<name>/
<factory repo>/
  src/cloud_factory/detect/{__init__,azure,aws,gcp}.py
```

The catalog is its own repo, as the design says. Working folder name: `cloud-factory-catalog`. The owner creates the GitHub repo; until then the work stays local.

## Shared settings and outputs

Same name, same schema on every cloud. Cloud-only settings are listed in that cloud's plan.

| Item | Setting | Schema | Required or default |
|---|---|---|---|
| all five | `name` | string `^[a-z][a-z0-9-]{0,18}[a-z0-9]$` | `api`, `vm`, `cluster`, `data`, `docs` in table order below |
| `api-postgres`, `private-ai-docs` | `image` | string, 1 to 512 | required |
| `api-postgres`, `private-ai-docs` | `port` | integer 1 to 65535 | 8080 |
| `api-postgres`, `private-ai-docs` | `health_path` | string `^/[A-Za-z0-9/_.-]*$` | `/health` |
| `api-postgres`, `private-ai-docs` | `variables` | object of strings, names `^[A-Z][A-Z0-9_]*$`; "never put a secret here" | `{}` |
| `api-postgres`, `vm-backup`, `private-ai-docs` | `size` | enum `small, medium, large` | `small` |
| `api-postgres` | `backup_days` | integer 7 to 35 | 7 |
| `api-postgres` | `high_availability` | boolean | false |
| `vm-backup` | `disk_gb` | integer 20 to 1024 | 50 |
| `vm-backup` | `backup_days` | integer 7 to 365 | 30 |
| `vm-backup` | `snapshot_days` | integer 1 to 5 | 2 |
| `kubernetes-service` | `namespace`, `service_account` | string `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$` | `default`, `app` |
| `data-landing-zone` | `archive_after_days` | integer 30 to 3650 | 90 |

| Item | Tier | Outputs |
|---|---|---|
| `api-postgres` | solution | `url, database_host, database_name, service_identity` |
| `vm-backup` | solution | `instance_id, private_ip, instance_identity` |
| `kubernetes-service` | solution | `cluster_name, cluster_endpoint, workload_identity, backend_storage` |
| `data-landing-zone` | blueprint | `landing_storage, curated_storage, warehouse` |
| `private-ai-docs` | blueprint | `url, documents_storage, service_identity` |

Environment variables a container receives. `variables` may not use these names:

| Variable | From | Meaning |
|---|---|---|
| `DATABASE_HOST`, `DATABASE_NAME`, `DATABASE_USER` | postgres | how to connect |
| `DATABASE_AUTH` | postgres | `secret` (aws), `entra` (azure) or `iam` (gcp) |
| `DATABASE_SECRET` | postgres, aws only | ARN of the secret the service may read. Never its value |
| `DOCUMENTS_STORAGE`, `MODEL`, `SEARCH_ENDPOINT` | `private-ai-docs` | where documents, model and index are |

`private-ai-docs` provides everything around the app. The team supplies the app itself as `image`.

---

### Task 1: Catalog repo and test harness

**Files:** Create in the catalog repo: `LICENSE`, `README.md`, `pyproject.toml`, `tests/harness.py`, `tests/conftest.py`, `tests/test_harness.py`, `tests/test_items.py`, `tests/test_chain.py`, `tests/sample_item/`.

**Interfaces:**
- Consumes from the factory package (path in `CLOUD_FACTORY_SRC`, default `../cloud-factory/src`): `check_catalog(root)`, `approved_items(company, clones)`, `render_foundation(company, approved, policy_documents)`, `render_account(...)`, `render_boundary(...)`, `build_handoff(...)`, `check_app(...)`, `render_app(handoff, uses)`, `company_from_answers`, `effective_company`, `expand_request`
- Produces:
  - `run_root(root: dict, cloud: str, workdir: Path) -> dict[str, object]`: applies a rendered root against the simulated provider and returns its output values. Raises `TerraformError(problems: list[str])`
  - `run_item(folder: Path) -> None`: `terraform fmt -check`, `init -backend=false`, `validate`, `test`
  - `tagged_copy(catalog: Path, dest: Path) -> Path`: a git repo holding the catalog, with a tag `<cloud>/<name>/v<version>` for each item
  - fixture `chain(cloud: str, starting_point: str) -> Chain` with fields `company, foundation, account, boundary, handoff` (each step's outputs; `handoff` is the document) and method `app(uses: list[dict]) -> dict` returning the app root's outputs

The company in `chain` has one network with two subnets, and its request names it. On azure the subnets are called `apps` and `containers`.

`run_root` works like this. The simulated provider, the shared mock folder and reading the outputs were tried on 2026-12-22 with Terraform 1.17.3: drop `terraform.backend`, replace each module `source` with the local folder, write the root and a test file with `mock_provider "<name>" { source = "<cloud>/mocks" }` and one empty `run` block, then read `test_state.outputs` from `terraform test -json -verbose`.

- [ ] **Step 1: Write the failing tests**

```python
def test_run_root_returns_outputs(tmp_path): ...          # sample item: outputs equal the mock's fixed values
def test_run_root_reports_terraform_errors(tmp_path): ... # broken module -> TerraformError holding Terraform's message
def test_run_root_never_contacts_a_cloud(tmp_path, monkeypatch): ...  # every AWS_*, ARM_*, GOOGLE_* variable removed; passes

@pytest.mark.parametrize("folder", item_folders(), ids=str)
def test_item(folder): run_item(folder)

def test_catalog_check(): check_catalog(CATALOG)          # skipped while the catalog has no items

@pytest.mark.parametrize("cloud,start", available_chains())   # a cloud joins once its boundary item exists
def test_chain(cloud, start, chain):
    c = chain(cloud, start)
    assert set(c.foundation["place_ids"]) == set(c.company["hierarchy"])
    assert set(c.account["enforced_by"]) == set(c.company["guardrails"])
    assert c.handoff["schema"] == "handoff/v1"

@pytest.mark.parametrize("cloud,item", available_examples())
def test_example_runs_from_the_handoff(cloud, item, chain): ...  # required settings only; every listed output is present
def test_same_item_twice(cloud, chain): ...                      # api-postgres as `one` and `two`: applies, and no two names are equal
def test_roots_are_deterministic(cloud, chain): ...              # rendering twice gives equal text
```

- [ ] **Step 2: Run** `python3 -m pytest -q`. Expected: FAIL, `harness` not found.
- [ ] **Step 3: Implement.** Use one provider cache through `TF_PLUGIN_CACHE_DIR`, and run `terraform init` one at a time, since the cache is not safe for parallel writes. `chain` is session-scoped per cloud and starting point.
- [ ] **Step 4: Write `README.md`:** what the catalog is, the three tiers, how to run the tests, how to add an item, how to tag a release, and "not proven in a live org".
- [ ] **Step 5: Run** `python3 -m pytest -q`. Expected: PASS. **Commit** `feat: add the catalog test harness`

### Task 2: Shared settings stay the same

**Files:** Create `shared_settings.yaml`, `tests/test_shared.py`.

**Interfaces:** Produces `shared_settings.yaml`: item name to `{tier, settings: {<name>: <JSON Schema>}, required: [...], outputs: [...]}`, holding exactly the two tables above.

- [ ] **Step 1: Write the failing tests**

```python
def test_file_matches_the_factory_rules(): ...   # each settings map passes the factory's own item check
def test_items_carry_the_shared_settings(cloud, item): ...  # existing item.yaml: same schema for every shared setting
def test_only_listed_extra_settings(cloud, item): ...       # any other setting's description starts with "<cloud> only:"
def test_outputs_equal(cloud, item): ...
def test_defaults_equal_the_table(cloud, item): ...         # variables.tf default == schema default
```

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_shared.py`. Expected: FAIL, file missing.
- [ ] **Step 3: Write the file.** Items that don't exist yet are skipped, by name, in the test output.
- [ ] **Step 4: Run.** Expected: PASS. **Commit** `feat: fix the settings every cloud shares`

### Task 3: `detect` command (factory repo)

**Files:** Create `src/cloud_factory/detect/__init__.py`; modify `src/cloud_factory/cli.py`, `interview/README.md`, `README.md`. Test `tests/test_detect.py`.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Detection: starting_point: str; answers: dict; findings: list[str]; by_hand: list[str]`
  - `Run = Callable[[list[str]], object]`: runs one CLI command and returns its parsed JSON; raises `SpecError` naming the command
  - `detect(cloud: str, run: Run) -> Detection`, which calls `detect/<cloud>.py: facts(run) -> Detection`
  - CLI: `cloud-factory detect <cloud>` prints a YAML answers file. Findings and steps to do by hand are comments above it. Exit 1 if the cloud's CLI is missing or not signed in
- `answers` keys are question IDs from `questions.yaml`.

- [ ] **Step 1: Write the failing tests**

```python
def test_only_read_only_commands_run():
    # argv must start with an entry of READ_ONLY; anything else raises before a process starts
def test_missing_cli_says_which_to_install(): ...
def test_output_is_a_valid_answers_file(fake_facts): ...   # every key is a question ID
def test_findings_cannot_break_out_of_comments(): ...      # newline in a cloud-supplied name stays inside the comment
def test_cloud_without_a_detector_yet(): ...               # exit 1: "detect does not support azure yet"
```

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_detect.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Commands run without a shell, with a 60-second limit.
- [ ] **Step 4: Update `interview/README.md`:** run `detect` first, show the person its findings, and confirm each suggested answer.
- [ ] **Step 5: Run** the full suite. Expected: PASS. **Commit** `feat: add the detect command`

### Task 4: Contract corrections found while planning (factory repo)

**Files:** Modify `docs/contracts.md`, `src/cloud_factory/data/schemas/company.v1.json`, `src/cloud_factory/company.py`. Test `tests/test_company.py`, `tests/test_contracts.py`.

- [ ] **Step 1: Write the failing test**

```python
def test_hierarchy_is_at_most_five_deep(): ...  # "a/b/c/d/e" passes; "a/b/c/d/e/f" -> SpecError; aws existing: at most four
```

- [ ] **Step 2: Implement.** AWS nests at most five OU levels, and `parent_id` uses at least one. The limit is the same on every cloud so a tree can be reused.
- [ ] **Step 3: Correct `docs/contracts.md`:**
  - aws first-time setup names the policy types: `SERVICE_CONTROL_POLICY` and `S3_POLICY`.
  - gcp first-time setup: enable `orgpolicy`, `cloudbilling`, `cloudresourcemanager`, `serviceusage`, `iam`, `logging`, `sts`, `iamcredentials` and `compute` APIs in the project the factory's identity runs from.
  - azure roles the deploy identity may grant: add the four that plan 2a lists.
  - azure `required_tags` is `pipeline`: Azure Policy can require tags on every resource, but would also block resources that Azure services create for themselves. `account` requires the tags on resource groups only.
  - azure networks: the network team also provides a subnet delegated to `Microsoft.App/environments` for container items, and private DNS zones for private endpoints.
  - gcp networks: a GKE subnet has two secondary ranges, for pods and services.
  - aws: the guardrail SCP also denies `organizations:LeaveOrganization`, since leaving would drop every guardrail.
- [ ] **Step 4: Run** the full suite. Expected: PASS. **Commit** `docs: correct the contracts for the cloud modules`

---

## After 2a, 2b and 2c

1. Merge the three branches. `python3 -m pytest -q` passes in both repos, with nothing skipped in `test_shared.py`.
2. Tag every item `<cloud>/<name>/v0.1.0`. This needs the owner's go-ahead, because the defaults then point at it.
3. Plan 3 (pipelines and agent acceptance) can be written.
