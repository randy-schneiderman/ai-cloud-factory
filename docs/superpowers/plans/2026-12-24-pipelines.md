# Pipelines Implementation Plan (plan 3)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A merged pull request builds or changes the organization and its boundaries, delivers each handoff to its team, and deploys the team's app, with nobody running a command by hand.

**Architecture:** Three reusable GitHub workflows in the factory repo, called from the company's and the teams' repos. They hold no logic: each signs in, checks out the factory at its own commit and runs one `cloud-factory pipeline` command. The commands are Python, with Terraform, GitHub and the cloud CLIs behind small runners that tests replace.

**Tech Stack:** Python 3.11+, PyYAML, jsonschema, pytest, Terraform 1.17.3, GitHub Actions, `gh`, `az`.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`, above all sections 6, 7, 9 and 13. **Contract:** `docs/contracts.md`.

## Before the build

- **Python packages with checksums.** The pipelines install PyYAML and jsonschema from a list with checksums. Making that list needs `pypi.org` and `files.pythonhosted.org`, which the build environment blocks today. The owner allows them, or Task 10 stops there.
- **A private company repo.** It holds group and account IDs. GitHub's environments need GitHub Team or Enterprise for private repos.
- **Tags.** The build environment cannot push tags. The owner runs the catalog's `Tag release` workflow, and one like it in the factory repo (Task 12).

## How it works

### What runs when

| Workflow | Called from | Starts on | Does |
|---|---|---|---|
| `factory-check.yml` | company repo | pull request | checks the specs and requests; shows the plans of `foundation` and `account` |
| `factory-apply.yml` | company repo | push to main, every night, by hand | applies what changed, publishes handoffs, opens pull requests and issues |
| `app-deploy.yml` | team repo | pull request, push to main, by hand | checks the app spec and plans; applies only from the default branch |

### One boundary, in `factory-apply`

1. Write and plan `account`. Stop if the plan is risky and not approved. Apply that same saved plan.
2. Write `boundary` from the account's outputs. Plan, stop or apply in the same way.
3. Only when both applies succeeded: write the handoff, publish it, record the boundary as applied, and open the team's pull request.

`foundation` runs first, once. A boundary that fails or stops does not hold up the others.

### Decisions

Those with **owner** were made by the owner on 2026-12-24. The rest are this plan's.

| Decision | Why |
|---|---|
| **owner:** an approved merge is the approval. A run stops for a second approval when a plan deletes or replaces something | works without GitHub Enterprise |
| **owner:** an exception's issue opens 14 days before it expires; on the first run after it expires the guardrail goes back on | the platform team approved the date |
| **owner:** the team deploys to prod by merging | the factory has checked the app already |
| **owner:** renaming or removing a place, and retiring a boundary, come later | the riskiest part, better designed after a live test |
| The second approval is a pull request that adds `<cloud>/approvals.yaml`. It names each deletion and the state it was planned from, so it works once | reviewed like everything else, and cannot be reused |
| All roots that stop in one run share one approval pull request | on azure every factory release replaces the lock and role of every boundary |
| No plan of `boundary` in a pull request. It is planned after the merge | on aws that plan signs in as the account's administrator. Now the planning identity only reads, on every cloud |
| The company repo is `<factory mirror>-company`, in the same organization | the app workflow must find it without asking the team, who could name a repo of their own |
| Published handoffs and records are on the branch `factory-published` of the company repo, which only the factory's writer app may push to | no pipeline needs a way around the protection of main |
| Two GitHub apps, reader and writer. Teams' workflows get the reader's key | a team's own token cannot read the company repo. **So every team can read the company spec, the requests and the catalog.** None holds a secret |
| The sign-in subject also names `runner_environment:github-hosted` | otherwise a team could deploy from a machine of its own, past every check |
| Nightly runs take every boundary; a push takes those whose settings changed | puts back what drifted, without running everything on each merge |

### Folders

```
<company repo>, main                       <company repo>, factory-published
  .github/workflows/factory.yml              <cloud>/handoffs/<boundary id>.yaml
  <cloud>/company.yaml                       <cloud>/applied/<boundary id>.json
  <cloud>/requests/*.yaml                    <cloud>/attempts/<boundary id>.tf.json
  <cloud>/approvals.yaml

<team repo>
  .github/workflows/cloud-deploy.yml
  deploy/<cloud>/<env>/app.yaml
  deploy/<cloud>/<env>/handoff.yaml
```

## Global Constraints

- No stored cloud keys. The only stored secrets are the two GitHub apps' private keys. The writer's is in the environment `factory-apply-<cloud>` of the company repo and nowhere else.
- A workflow file holds no logic beyond signing in and starting one command. Values from an event, an input or a spec reach a shell only through `env`, never inside `run` text.
- Every action is pinned to a full commit: `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1), `actions/create-github-app-token@acaece7d8da19e4b5d04e168913c70a76932682e` (v3.5.0), `actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9` (v7.0.2), `actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333` (v8.0.2). No others.
- Terraform is exactly 1.17.3, from `releases.hashicorp.com`, checked against a SHA-256 kept in the repo. Providers come from a lock file kept in the repo.
- Every root runs in a new, empty folder. Only a saved plan is applied, and it is the plan that was checked.
- Never publish a handoff unless both applies of that run succeeded.
- Nothing prints a value from a plan or an output. Messages name addresses, actions and output names.
- A team decides two things only: its app spec, and which environment runs. The repository, commit, branch and event come from the signed token, not from an input.
- Error style, exit codes and `SpecError` as in the existing commands. New Python is in `src/cloud_factory/pipeline/`. No new Python dependency.
- GitHub.com only: the immutable subject does not exist on GitHub Enterprise Server.
- Anything known only from documentation is marked "not proven live" where a reader sees it.
- No model identifier in any pushed file.

## Review Focus

1. **A team that attacks its own pipeline:** a fake company repo, another branch, its own runner, a Terraform file beside the spec. Expected: refused, or sign-in fails (Tasks 1, 7, 9).
2. **A run that dies halfway:** no handoff goes out, and the next run finishes the work. On azure the last attempt is applied again before a new subject (Tasks 4, 6, 8).
3. **An approval used twice, or for a different plan:** refused (Task 5).
4. **An exception that expires:** the guardrail goes back on although nobody pushed anything. If that plan deletes something it stops, and the issue says the guardrail is still off (Task 8).
5. **Two runs at once, or two boundaries publishing at once:** neither loses the other's file (Tasks 7, 10).

## Files

```
src/cloud_factory/pipeline/
  __init__.py
  terraform.py    runs Terraform in an empty folder
  plancheck.py    what a plan deletes, and guardrails only the pipeline enforces
  work.py         which boundaries need a run
  records.py      the files of factory-published
  approvals.py    the second approval
  signin.py       GitHub token to cloud sign-in
  azure_role.py   the leftover role check before an azure boundary
  github.py       token claims, pull requests, issues, team setup
  jobs.py         the jobs, built from the above
src/cloud_factory/data/locks/<cloud>.lock.hcl
src/cloud_factory/data/team/cloud-deploy.yml
.github/workflows/{factory-check,factory-apply,app-deploy,tag-release}.yml
.github/requirements.txt   .github/terraform.sha256
docs/pipelines.md
tests/pipeline/test_<module>.py   tests/pipeline/test_workflows.py   tests/pipeline/test_end_to_end.py
```

## Order

Tasks 2 to 7 do not depend on each other. 8 needs 2 to 7, 9 needs 2, 3, 6 and 7, 10 needs 8 and 9.

| Security-sensitive: Opus builds | Sonnet builds |
|---|---|
| 1, 3, 5, 6, 7, 8, 9, 10 | 2, 4, 11, 12 |

Opus does every first review. Sonnet does all rework.

---

### Task 1: The sign-in subject also names GitHub's own runners

**Files:**
- Modify: `src/cloud_factory/render.py`, `src/cloud_factory/__init__.py`, `pyproject.toml`, `src/cloud_factory/company.py`, `docs/contracts.md`
- Test: `tests/test_render.py`, `tests/test_company.py`
- Catalog repo: `azure/solutions/boundary/{variables.tf,item.yaml}`, `gcp/solutions/boundary/{variables.tf,item.yaml}` and their tests

**Interfaces:**
- Produces: `item_version(cloud: str, name: str) -> str` in `company.py`. Today `load_defaults` approves every item at the factory's own version, so a factory 0.2.0 would ask for 40 tags that do not exist. From now on every item is at `0.1.0` but for those listed.
- `deploy_subject` ends in `:runner_environment:github-hosted`. `DEPLOY_CLAIMS = ("repo", "context", "job_workflow_ref", "runner_environment")` in `render.py`, used by Task 7. `azure/boundary` and `gcp/boundary` at 0.1.1, approved by the defaults. Factory version 0.2.0.

- [ ] **Step 1: Write the failing test** in `tests/test_render.py`

```python
@pytest.mark.parametrize("cloud", ["azure", "aws", "gcp"])
def test_only_githubs_own_runners_may_deploy(cloud, boundary_root):
    subject = boundary_root(cloud)["module"]["boundary"]["deploy_subject"]
    assert subject.endswith("@refs/tags/v0.2.0:runner_environment:github-hosted")


# in tests/test_company.py
def test_items_have_versions_of_their_own():
    approved = load_defaults("azure")["catalog"]["approved"]
    assert approved["azure/boundary"]["version"] == "0.1.1"
    assert approved["azure/account"]["version"] == "0.1.0"
```

- [ ] **Step 2: Run it.** `python3 -m pytest -q tests/test_render.py tests/test_company.py`. Expected: these two FAIL.
- [ ] **Step 3: Change `_deploy_subject`, `load_defaults`, the versions and the two modules.** In both modules the first validation requires the new ending. Each module's `refused.tftest.hcl` gets a run with `:runner_environment:self-hosted` and one without the claim, both expecting `var.deploy_subject` to fail. aws takes any subject and stays at 0.1.0.
- [ ] **Step 4: Run both suites.** Expected: PASS, with nothing skipped in the catalog's `test_shared.py`.
- [ ] **Step 5: Mark it in the contract.** GitHub's documentation lists the claim, but does not say that a subject may hold it. If GitHub refuses it, sign-in fails; nothing opens.
- [ ] **Step 6: Commit** in both repos.

### Task 2: Run Terraform safely

**Files:** Create `pipeline/terraform.py`, `data/locks/{aws,azure,gcp}.lock.hcl`, `.github/terraform.sha256`. Test: `tests/pipeline/test_terraform.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class Plan:
    folder: Path
    file: Path
    doc: dict       # terraform show -json
    lineage: str    # "" when there is no state yet
    serial: int     # 0 when there is no state yet

class Terraform:
    def __init__(self, binary: str, cloud: str, env: dict[str, str]): ...
    def plan(self, root_text: str, *, lock: bool = True) -> Plan
    def apply(self, plan: Plan) -> dict     # the outputs, as `terraform output -json` prints them
    def outputs(self, root_text: str) -> dict
```

`plan` makes a new temporary folder, writes `main.tf.json` and `.terraform.lock.hcl`, runs `init`, `plan -out`, `show -json` and `state pull`. All with `-input=false -no-color`. Known from a trial with 1.17.3: `init -lockfile=readonly` fails when the lock lists a provider the root does not use. So `init` runs without it, and then every provider and version in the folder's lock must be in ours.

- [ ] **Step 1: Write the failing tests.** They use the real binary (`TERRAFORM`, skipped without it), the local backend and `terraform_data` or `random`.

```python
def test_a_saved_plan_is_applied_and_gives_outputs(terraform): ...
    # outputs == {"x": {"value": "a", "type": "string", "sensitive": False}}
def test_a_second_plan_has_the_new_serial(terraform): ...
    # first plan: ("", 0); after the apply: lineage set, serial 1
def test_a_provider_outside_the_lock_is_refused(terraform): ...
    # SpecError names hashicorp/null
def test_a_wrong_checksum_is_refused(terraform): ...
def test_the_folder_holds_only_our_files_before_init(terraform): ...
def test_a_failure_says_what_failed_and_shows_no_value(terraform): ...
    # a root whose error text quotes "s3cret-value": it is not in the SpecError or the output
def test_each_cloud_lock_covers_what_its_catalog_uses(cloud): ...
    # the cloud's provider, random and time, each with a linux_amd64 h1 hash
```

- [ ] **Step 2: Run them.** Expected: FAIL, no module `cloud_factory.pipeline`.
- [ ] **Step 3: Implement.** Make the locks with `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64`, at the newest versions inside the catalog's limits. Terraform's own error output goes to a file in the folder, and the message gives its first `Error:` line only when that line quotes nothing.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 3: Check a plan

**Files:** Create `pipeline/plancheck.py`. Test: `tests/pipeline/test_plancheck.py`, plans in `tests/samples/plans/`

**Interfaces:**
- Produces: `removals(plan_doc: dict) -> list[dict]`, sorted `{"address", "actions"}`; `guardrail_problems(cloud: str, guardrails: dict, plan_doc: dict) -> list[str]`

A removal is any change whose actions contain `delete` or `forget`, but for the types `terraform_data` and `time_sleep`, which stand for nothing in a cloud.

`guardrail_problems` looks at each guardrail that says `enforced_by: pipeline` and has a value that restricts:

| Guardrail | What is refused |
|---|---|
| `required_tags` | a resource that is made or changed, has the cloud's tag attribute (`tags_all`, `tags`, `effective_labels`), and lacks a required tag or has it empty |
| `public_storage` on azure | `azurerm_storage_account_static_website`, a `static_website` block, `allow_nested_items_to_be_public = true`, a container whose access is not `private` |
| any other | the plan, with "nothing checks this guardrail" |

- [ ] **Step 1: Write the failing tests**

```python
def test_a_replacement_is_a_removal(): ...           # ["delete", "create"] and ["create", "delete"]
def test_terraform_data_and_waits_are_not(): ...
def test_forgetting_a_resource_is_a_removal(): ...
def test_every_cloud_reads_its_own_tag_attribute(cloud): ...
def test_a_tag_only_known_after_apply_is_refused(): ...  # after_unknown is true for all tags
def test_a_tag_is_missing_in_a_nested_module(): ...
def test_a_resource_without_tags_support_passes(): ...
def test_a_static_website_is_refused_on_azure(): ...
def test_a_restricting_guardrail_that_nothing_checks_is_refused(): ...
def test_an_allowed_guardrail_is_not_checked(): ...
def test_problems_name_the_address_and_never_a_value(): ...
def test_a_plan_marked_errored_or_incomplete_is_refused(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Attribute names are looked up in `terraform providers schema -json` for the locked versions, not from memory.
- [ ] **Step 4: Check the catalog against it.** For each azure item, list the resources that support tags and set none. Fix the item (with a new version) or explain it in the report. aws and gcp add tags in the provider block.
- [ ] **Step 5: Run the tests.** Expected: PASS. **Commit.**

### Task 4: What needs a run

**Files:** Create `pipeline/work.py`, `pipeline/records.py`. Test: `tests/pipeline/test_work.py`, `tests/pipeline/test_records.py`

**Interfaces:**
- Produces:

```python
LIMIT = 250   # GitHub starts at most 256 jobs from one matrix

def fingerprint(company, boundary, approved, today) -> str   # sha256 hex
def due(company, boundaries, approved, records, today, *, everything: bool) -> list[Boundary]

class Records:                       # a checkout of factory-published, for one cloud
    def __init__(self, folder: Path, cloud: str): ...
    def applied(self, boundary_id) -> dict | None   # {"fingerprint", "at", "delivered"}
    def attempt(self, boundary_id) -> str | None    # the boundary root last tried
    def write_attempt(self, boundary_id, root_text) -> None
    def write_applied(self, boundary_id, fingerprint, handoff_text, at) -> None
    def mark_delivered(self, boundary_id) -> None
    def handoff_path(self, boundary_id) -> Path
```

The fingerprint covers the effective company settings without `exceptions`, this boundary's guardrails today, the boundary, the approved items and the factory version. `due` gives what is new, changed, failed last time or not delivered; with `everything`, all. Longest unapplied first, cut at `LIMIT`, with a `note:` that says how many wait.

- [ ] **Step 1: Write the failing tests**

```python
def test_nothing_changed_means_nothing_is_due(): ...
def test_an_exception_for_another_boundary_changes_nothing(): ...
def test_the_day_after_an_exception_expires_the_boundary_is_due(): ...   # expires day D: not on D, yes on D+1
def test_a_boundary_that_failed_is_due_again(): ...                      # attempt newer than applied
def test_an_undelivered_handoff_is_due(): ...
def test_a_new_catalog_version_makes_every_boundary_due(): ...
def test_a_new_factory_version_makes_every_boundary_due(): ...
def test_at_most_250_and_the_longest_waiting_first(): ...
def test_a_record_that_is_not_ours_is_refused(): ...                     # a symlink, or broken JSON
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement.** **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 5: The second approval

**Files:** Create `pipeline/approvals.py`, `data/schemas/approvals.v1.json`. Test: `tests/pipeline/test_approvals.py`

**Interfaces:**
- Consumes: `Plan` (Task 2), `removals` (Task 3)
- Produces: `needs_approval(root: str, plan: Plan, approvals: dict | None) -> dict | None`, which returns `None` when the plan may be applied, or else the entry to approve. `approval_file(entries: list[dict]) -> str`. A root is named `foundation`, `<id>/account` or `<id>/boundary`.

```yaml
schema: approvals/v1
approve:
  - root: acme-orders-dev/boundary
    lineage: bd262005-1105-612b-b787-eaa925ba9c16
    serial: 14
    removals:
      - { address: module.boundary.azurerm_management_lock.factory, actions: [delete, create] }
```

An entry counts only when root, lineage, serial and the whole list of removals are equal. An apply raises the serial, so an entry works once.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_plan_without_removals_needs_none(): ...
def test_an_equal_entry_approves(): ...
def test_one_more_removal_is_not_approved(): ...
def test_one_removal_less_is_not_approved(): ...
def test_after_the_apply_the_entry_no_longer_counts(): ...      # with real Terraform
def test_another_roots_entry_does_not_count(): ...
def test_an_entry_from_another_state_does_not_count(): ...       # lineage
def test_the_file_reads_back_as_it_was_written(): ...
def test_a_file_that_does_not_fit_the_schema_is_refused(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement.** **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 6: Sign in to a cloud, and the azure leftover check

**Files:** Create `pipeline/signin.py`, `pipeline/azure_role.py`. Test: `tests/pipeline/test_signin.py`, `tests/pipeline/test_azure_role.py`

**Interfaces:**
- Produces:

```python
@contextmanager
def signed_in(identity: dict, folder: Path, token: Callable[[str], str]) -> Iterator[dict[str, str]]
    # identity has the shape of the handoff's `identity`, plus `cloud` and, on azure, `subscription_id`.
    # Yields the environment for Terraform. Removes its files at the end, also after an error.

def clear_leftover_role(boundary_id, cloud_id, in_state: set[str], az: Run, wait: Callable[[int], None]) -> bool
```

| Cloud | How |
|---|---|
| aws | `AWS_ROLE_ARN`, `AWS_WEB_IDENTITY_TOKEN_FILE`, `AWS_ROLE_SESSION_NAME`. A new token is written before each Terraform command, since one lives a few minutes |
| azure | `ARM_USE_OIDC=true`, `ARM_CLIENT_ID`, `ARM_TENANT_ID`, `ARM_SUBSCRIPTION_ID`. azurerm asks GitHub for tokens itself. `az` signs in with a token and an `AZURE_CONFIG_DIR` in the folder |
| gcp | a credentials file of type `external_account` that reads the token from GitHub's address, `GOOGLE_APPLICATION_CREDENTIALS` |

`clear_leftover_role` looks for assignments of the role `factory-deploy-<boundary id>` on the subscription that are not in the state. It deletes them, waits 600 seconds and returns `True`. It touches no other role.

- [ ] **Step 1: Write the failing tests**

```python
def test_each_cloud_gets_only_its_own_variables(cloud): ...
def test_the_audience_is_the_contracts(cloud): ...
def test_token_files_are_private_and_gone_afterwards(cloud): ...   # mode 0600, also after an error
def test_the_environment_keeps_no_other_cloud_key(): ...           # AWS_ACCESS_KEY_ID set outside is dropped
def test_no_token_is_ever_printed(cloud, capsys): ...
def test_a_leftover_role_is_deleted_and_waited_for(): ...
def test_a_role_in_the_state_stays(): ...
def test_other_roles_stay(): ...
def test_nothing_is_deleted_when_az_fails(): ...                   # SpecError, no wait, no delete
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement.** **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 7: GitHub

**Files:** Create `pipeline/github.py`, `data/team/cloud-deploy.yml`. Test: `tests/pipeline/test_github.py`

**Interfaces:**
- Consumes: `DEPLOY_CLAIMS` (Task 1), `Records` (Task 4)
- Produces:

```python
@dataclass(frozen=True)
class Caller:            # from GitHub's signed token, never from an input
    repository: str; repository_id: str; owner_id: str; ref: str; event: str
    environment: str | None
    factory_repo: str; factory_tag: str; factory_commit: str

def caller(token: Callable[[str], str]) -> Caller         # audience "cloud-factory", used at no cloud
def company_repo(caller: Caller) -> str                   # "<factory repo>-company"
def publish(records: Records, message: str) -> None       # commit and push; on a race, fetch, rebase, retry 5 times
def deliver(boundary, handoff_text, factory_tag, api: Run) -> str | None   # the pull request's address
def open_pull_request(repo, branch, files, title, body, api: Run) -> str   # updates the open one if there is one
def open_issue(repo, title, body, api: Run) -> str        # leaves an open one with that title as it is
```

`deliver`:
1. compares the numeric IDs of the team's repo and owner with the request, and refuses when they differ
2. sets the repo's OIDC subject: `PUT /repos/<repo>/actions/oidc/customization/sub` with `use_default: false`, `include_claim_keys` = `DEPLOY_CLAIMS` and `use_immutable_subject: true`
3. opens one pull request with the handoff and `cloud-deploy.yml`, which calls this release's `app-deploy.yml`

It returns `None`, with a `note:`, when the writer app is not installed on the team's repo. The boundary then stays undelivered and the next run tries again.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_caller_comes_from_the_token(): ...
def test_a_factory_ref_that_is_no_release_tag_is_refused(): ...     # a branch, a commit
def test_a_recreated_repository_gets_nothing(): ...                 # other ID: no call that writes
def test_the_subject_is_set_before_the_pull_request(): ...
def test_a_second_delivery_updates_the_open_pull_request(): ...
def test_an_unchanged_handoff_opens_nothing(): ...
def test_a_team_that_changed_its_workflow_keeps_its_other_jobs(): ...  # only our file is written
def test_two_publishers_lose_nothing(tmp_path): ...                 # two clones of one bare repo
def test_an_existing_issue_is_not_opened_twice(): ...
def test_text_from_a_spec_cannot_mention_people(): ...              # "@name" in a reason is shown as code
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement**, with `gh api` as the runner. **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 8: The factory's jobs

**Files:** Create `pipeline/jobs.py`. Modify `cli.py`. Test: `tests/pipeline/test_jobs.py`

**Interfaces:**
- Consumes: Tasks 2 to 7, and the existing `render_*`, `build_handoff`, `check_requests`
- Produces the commands, all with `--company-folder PATH --cloud CLOUD --catalog NAME=PATH`:

| Command | Does | Result |
|---|---|---|
| `pipeline check` | both specs' checks, then plans `foundation` and each due `account` with `lock=False` | a Markdown summary: per root the counts and the removals |
| `pipeline list [--everything]` | `due` | a JSON list of `{"id", "request", "env"}` for the matrix |
| `pipeline foundation` | plan, approval, apply | `result.json` |
| `pipeline boundary --request PATH --env ENV` | the three steps of "One boundary" above | `result.json` |
| `pipeline report --results FOLDER` | one approval pull request for all that stopped, the exception issues, a summary | exit 1 if anything failed |

`result.json` is `{"root", "status": "applied"|"stopped"|"failed", "approve": [entry], "problems": [text]}`.

On azure, `boundary` first runs `clear_leftover_role`. If the last attempt was never applied and its subject differs from the new one, it applies the attempt again first.

`check` refuses a company whose `factory_version` is not the workflow's tag, whose `mirror.factory_repo` is not the workflow's repo, or whose own repo is not `company_repo`.

- [ ] **Step 1: Write the failing tests.** They use a fake `Terraform` that records its calls.

```python
def test_a_boundary_runs_account_then_boundary_then_publishes(): ...
def test_nothing_is_published_after_a_failed_account(): ...
def test_nothing_is_published_after_a_failed_boundary(): ...
def test_a_stopped_account_never_reaches_the_boundary(): ...
def test_the_applied_plan_is_the_checked_plan(): ...
def test_the_attempt_is_published_before_the_apply(): ...
def test_azure_applies_the_last_attempt_before_a_new_subject(): ...
def test_azure_clears_a_leftover_role_first(): ...
def test_check_never_plans_a_boundary_root(cloud): ...
def test_check_marks_accounts_whose_place_is_new(): ...            # "planned after the merge"
def test_a_wrong_mirror_version_or_repo_is_refused(): ...
def test_an_expired_exception_is_enforced_without_a_push(): ...
def test_an_expiry_that_deletes_stops_and_says_the_guardrail_is_off(): ...
def test_the_warning_comes_14_days_ahead(): ...                    # 15 days: none; 14: one
def test_one_approval_pull_request_for_all_that_stopped(): ...
def test_one_failure_does_not_stop_the_report(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement.**
- [ ] **Step 4: Read the three catalogs** for what a guardrail that comes back on deletes or replaces, per cloud, and list it in the report. Expected from a first look: nothing, on all three. If something does, `docs/pipelines.md` names it.
- [ ] **Step 5: Run the tests.** Expected: PASS. **Commit.**

### Task 9: The app's job

**Files:** Modify `pipeline/jobs.py`, `cli.py`. Test: `tests/pipeline/test_app_job.py`

**Interfaces:**
- Consumes: `caller`, `company_repo`, `signed_in`, `Terraform`, `guardrail_problems`, `check_app`, `render_app`
- Produces: `cloud-factory pipeline app --team-folder PATH --company-folder PATH --published PATH --cloud CLOUD --env ENV --catalog NAME=PATH`

1. Find the boundary whose request has the token's `repository_id` and `owner_id`, and this environment and cloud. Refuse when there is none.
2. Read `deploy/<cloud>/<env>/app.yaml` and `handoff.yaml`, neither through a link.
3. Check and write the root, sign in with the **published** handoff's identity, plan, and run `guardrail_problems`.
4. Apply only when the token's event is `push` or `workflow_dispatch` and its ref is the default branch. Otherwise show the plan's counts and removals.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_push_to_the_default_branch_applies(): ...
def test_a_pull_request_only_plans(): ...
def test_another_branch_only_plans(): ...                    # also with workflow_dispatch
def test_a_repository_without_a_request_is_refused(): ...
def test_a_renamed_copy_of_the_repository_is_refused(): ...  # the name fits, the ID does not
def test_an_environment_of_another_team_is_refused(): ...
def test_the_identity_comes_from_the_published_handoff(): ...
def test_other_files_in_the_folder_are_not_used(): ...       # evil.tf and override.tf.json beside app.yaml
def test_a_linked_spec_is_refused(): ...
def test_a_guardrail_problem_stops_before_the_apply(): ...
def test_removals_are_shown_and_not_stopped(): ...           # the team approves by merging
def test_a_stale_handoff_is_refused(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Implement.** **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.**

### Task 10: The workflows

**Files:** Create `.github/workflows/{factory-check,factory-apply,app-deploy}.yml`, `.github/requirements.txt`. Test: `tests/pipeline/test_workflows.py`

**Interfaces:**
- Consumes: the commands of Tasks 8 and 9
- Produces: three workflows with `on: workflow_call`. Inputs: `cloud`, and for the app `env`. Secrets: `CLOUD_FACTORY_READER_APP_ID`, `CLOUD_FACTORY_READER_KEY`; `factory-apply` reads `WRITER_APP_ID` and `WRITER_KEY` from its environment.

Every job starts the same way: read the token's claims in a short shell step, make a reader token for the factory's owner, check out the factory at `factory_commit`, install the locked Python packages with `--require-hashes`, install Terraform and check its SHA-256. Git gets the reader token as an `http.extraheader` for `https://github.com/`, so that Terraform can fetch modules.

| | `factory-check` | `factory-apply` | `app-deploy` |
|---|---|---|---|
| Environment | `factory-plan-<cloud>` | `factory-apply-<cloud>` | the input `env` |
| Permissions | `contents: read`, `id-token: write` | the same, and `issues: write` in `report` | `contents: read`, `id-token: write` |
| Concurrency | one per pull request, newest wins | `factory-<cloud>`, never cancelled | one per repo, cloud and environment, never cancelled |
| Time limit | 30 minutes | 90 for a boundary, 30 for the rest | 90 minutes |
| Jobs | check | list, foundation, boundary (matrix, `max-parallel: 5`, `fail-fast: false`), report (`if: always()`) | app |

The identity's IDs come from the environment's variables `FACTORY_DEPLOY_AS`, `FACTORY_TENANT_ID`, `FACTORY_PROVIDER` and `FACTORY_SUBSCRIPTION_ID`.

- [ ] **Step 1: Write the failing tests**, which read the YAML

```python
def test_every_action_is_pinned_to_an_allowed_commit(workflow): ...
def test_no_expression_inside_a_run_text(workflow): ...
def test_permissions_are_exactly_these(workflow): ...
def test_every_job_runs_on_a_named_github_runner_with_a_time_limit(workflow): ...
def test_the_writer_key_is_only_in_factory_apply(): ...
def test_an_apply_is_never_cancelled(): ...
def test_the_team_can_set_only_cloud_and_env(): ...
def test_checkout_keeps_no_credentials(workflow): ...     # persist-credentials: false
def test_the_team_file_calls_this_release(): ...           # data/team/cloud-deploy.yml
def test_python_packages_all_have_checksums(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL. **Step 3: Write the workflows.** **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Run each workflow's shell steps** with `bash` against a made-up token and a local repo. Expected: the claims come out, and a token without `job_workflow_ref` stops the job.
- [ ] **Step 6: Commit.**

### Task 11: The setup guide and the contract

**Files:** Create `docs/pipelines.md`. Modify `docs/contracts.md`, `README.md`, `interview/README.md`

`docs/pipelines.md` takes a platform team from nothing to a first merge, in this order: mirrors and the company repo; the two GitHub apps with their exact permissions; the ruleset on main and on `factory-published`; the environments and their variables; the two cloud identities, with commands per cloud and the exact subject each trusts; the company's workflow file, in full; the first run. Then: approving a removal, what happens when an exception ends, moving to a new release, when a run fails, what a team sees, what is not proven live.

| App | Installed on | Permissions |
|---|---|---|
| reader | factory and catalog mirrors, company repo | contents: read |
| writer | company repo, team repos | contents, pull requests, workflows, actions: write |

- [ ] **Step 1: Write the guide.** Steps that exist only in a console are listed as such, with why.
- [ ] **Step 2: Correct the contract and READMEs.** Remove every "does not exist yet"; the planning identity is read-only on every cloud; published handoffs are on `factory-published`; the folder layout; limits: 250 boundaries a run, GitHub.com only, teams can read the company repo.
- [ ] **Step 3: Test it.** `tests/test_contracts.py` checks that the guide's subjects equal what `render.py` writes, that its workflow file parses and calls real workflows with their real inputs, and that no "does not exist yet" is left.
- [ ] **Step 4: Run the suite.** Expected: PASS. **Commit.**

### Task 12: End to end, and release 0.2.0

**Files:** Create `tests/pipeline/test_end_to_end.py`, `.github/workflows/tag-release.yml`. Modify the example items and docs that name a version

- [ ] **Step 1: Write the test.** Real git repos on disk for company, team and catalog, real Terraform with a stand-in catalog of `terraform_data` items and local state, a fake GitHub API. In one run, for each cloud: a merge builds two boundaries, the team gets its pull request, the team's push deploys, an exception is added, approved and expires, a run dies between the two applies and the next one finishes.
- [ ] **Step 2: Run it.** Expected: PASS. Each stage asserts the files on `factory-published`.
- [ ] **Step 3: Run both suites in full,** the catalog's with this factory. Expected: PASS.
- [ ] **Step 4: Add `tag-release.yml`,** which tags the chosen commit `v<version of pyproject.toml>` and never moves a tag.
- [ ] **Step 5: Commit.** Merge the catalog first, then the factory. The owner runs both tag workflows.

## After this plan

- **A live test** is the next step. It must first prove the sign-in subject, since everything else waits for it.
- **Later:** renaming or removing a place, retiring a boundary, deploying into private clusters from a runner on the company network, systems other than GitHub.
