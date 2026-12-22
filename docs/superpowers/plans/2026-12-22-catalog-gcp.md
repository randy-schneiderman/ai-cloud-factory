# GCP Catalog Implementation Plan (plan 2c)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything the factory needs on GCP: the folder tree, projects with guardrails, deploy identities and state, five examples, and detection of an existing organization.

**Architecture:** Small modules for names, service accounts, storage, containers and Postgres are combined into solutions and blueprints. Guardrails are organization policies set on each project. Everything is tested in Terraform against a simulated provider.

**Tech Stack:** Terraform, hashicorp/google 8.12 (not `google-beta`), Python and gcloud for detection.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`. **Contract:** `docs/contracts.md`.

## Global Constraints

Read `2026-12-22-catalog-base.md` first. Its Global Constraints, shared settings and harness bind this plan. For GCP also:

- **Item cycle.** Each item task runs: write `tests/*.tftest.hcl` and `item.yaml`; run `python3 -m pytest -q -k "<item>"` and see it fail; implement; see it pass, with `test_shared.py`; commit `feat(gcp): add <item>`.
- Access is granted with `*_iam_member` only. `*_iam_policy` and `*_iam_binding` would remove access the factory granted.
- Every item enables the APIs it uses, with `disable_on_destroy = false`.
- No service account keys. No item sets access on a service account: the deploy identity is denied that.
- Resources that support it have `deletion_protection` on.

## Review Focus

1. **The deploy identity reaching its own rights or the state bucket's settings** (Task 4).
2. **A project ID already taken worldwide,** or still held by a deleted project: a clear message, no random suffix (Task 3).
3. **A service agent used before it exists:** its API is enabled first, with a wait (Task 3).
4. **A resource outside the allowed regions,** such as a `US` dataset or bucket: every location is the boundary's region (Tasks 1, 9).
5. **A Shared VPC subnet without pod and service ranges:** named before anything is created (Task 8).

## Choices

| Example | Services |
|---|---|
| `api-postgres` | Cloud Run with internal ingress; Cloud SQL for PostgreSQL over Private Service Connect |
| `vm-backup` | Compute Engine, Backup and DR for daily backups, a snapshot schedule |
| `kubernetes-service` | GKE Autopilot with private nodes; workload identity; a bucket as the backend |
| `data-landing-zone` | Cloud Storage landing and curated buckets, BigQuery |
| `private-ai-docs` | Vertex AI models, Postgres with pgvector as the index, documents in Cloud Storage, the app on Cloud Run |

- Private Service Connect, not private services access: the second needs the network team to peer a range for each network.
- pgvector, not Vertex AI RAG Engine or Vertex AI Search: RAG Engine is open to everyone in few regions, and Search runs only in multi-regions, which would break `allowed_regions`.
- GKE workloads are granted access directly as principals, so no service account is needed.
- Extra settings, each described as "gcp only:":

| Setting | Items | Meaning |
|---|---|---|
| `subnet` | all with a network | subnet name; default is the first in `context.network.subnets` |
| `pods_range`, `services_range` | `kubernetes-service` | required: names of the subnet's two secondary ranges |

| `size` | Container | Postgres | VM |
|---|---|---|---|
| small | 1 vCPU, 1 GiB | `db-custom-1-3840` | `e2-small` |
| medium | 1 vCPU, 2 GiB | `db-custom-2-7680` | `e2-standard-2` |
| large | 2 vCPU, 4 GiB | `db-custom-4-15360` | `e2-standard-4` |

---

### Task 1: Building blocks: `names`, `workload-identity`, `object-store`

**Files:** Create `gcp/modules/{names,workload-identity,object-store}/`, `gcp/mocks/google.tfmock.hcl`.

**Interfaces (each module also takes `context`, except `names`):**
- `names`: in `pattern: string, name: string, max_length: number, compact: bool = false`; out `value`. Replaces `{resource}`. Too long: cut to `max_length - 7`, drop trailing hyphens, add `-` and 6 hex characters of the full name's SHA-256. `compact` drops everything but letters and digits, and joins the hash without a hyphen
- `workload-identity`: in `name, project_roles: list(string) = []`; out `email, member`
- `object-store`: in `name, archive_after_days: number = null`; out `bucket, url`. In the boundary's region, uniform access, public access prevention enforced, versioned, 30-day soft delete
- `google.tfmock.hcl`: a numeric project number, valid emails and resource names

- [ ] **Tests**

```
names "account":   30-character boundary ID, name "api", max 30 -> matches ^[a-z][a-z0-9-]{4,28}[a-z0-9]$
object-store:      location == region; public_access_prevention == "enforced"; uniform access on; soft delete 2592000 seconds
workload-identity: one google_project_iam_member per role; no key resource
```

- [ ] **Item cycle** for the three modules.

### Task 2: `foundation`

**Files:** Create `gcp/solutions/foundation/`.

**Interfaces:** as in the contract. `place_ids` values are `folders/<number>`.

- [ ] **Tests**

```
run "new":      hierarchy [platform, workloads/prod] -> three folders; prod's parent is workloads; top ones sit under org.root_id
run "existing": top ones sit under org.parent_id; nothing refers to org.root_id
run "policies": one google_org_policy_policy per policy; parent is the place's folder; name is <folder>/policies/<constraint>
run "missing":  a policy whose place is not in hierarchy fails with the place's name
run "bad":      a document that is not JSON, or has no policies/<constraint> name, fails naming the policy
```

- [ ] **Implement.** One resource per level, `level1` to `level5`; folders have `deletion_protection`. **Item cycle.**

### Task 3: `account`

**Files:** Create `gcp/solutions/account/` with `guardrails.tf`, `access.tf`, `audit.tf`, `network.tf`.

**Interfaces:** as in the contract. `cloud_id` is the project ID, equal to `boundary.id`. `admin_role = null`. `enforced_by`: `cloud` for all but `required_tags`; `encryption_at_rest` is always `cloud`; `pipeline` for any other value that restricts nothing.

| Guardrail | Organization policy on the project |
|---|---|
| `allowed_regions` | `gcp.resourceLocations`, values `in:<region>-locations` |
| `public_ip` denied | `compute.vmExternalIpAccess` deny all; `sql.restrictPublicIp` |
| `public_storage` denied | `storage.publicAccessPrevention` |
| `identity_keys` denied | `iam.disableServiceAccountKeyCreation`, `iam.disableServiceAccountKeyUpload` |

- [ ] **Tests**

```
run "project":   project_id == boundary.id; folder is place_id; auto_create_network == false; deletion_policy == "PREVENT"
run "apis":      exactly the five in the contract
run "policies":  each constraint above, with parent projects/<id>
run "exception": public_ip allowed -> neither constraint; enforced_by.public_ip == "pipeline"
run "access":    roles/viewer, roles/iam.securityReviewer and the custom billing role, each as group:<email>
run "audit":     sink `factory-audit` with its own writer; the writer may create objects in the destination bucket; none when null
run "network":   attached to the host; the three service agents may use each subnet; GKE's also has the host agent role
run "none":      network null -> no host resource, APIs still enabled
run "empty":     a network without subnets fails: "name at least one subnet"
```

- [ ] **Implement.** Service agents are named from the project number, after a 60-second wait on their APIs. The host project is read from `network.id`. **Item cycle.**

### Task 4: `boundary`

**Files:** Create `gcp/solutions/boundary/` with `state.tf`, `identity.tf`, `roles.tf`.

**Interfaces:** as in the contract. `state = {bucket, prefix = "apps/"}`; `deploy_identity = {deploy_as = <email>, auth = "oidc", provider = <full name>}`.

- Workload identity pool `github`, provider `github`. Mapping, condition and binding exactly as in the contract, "Trust". `<repository_id>` and `<env>` are read from `deploy_subject`.
- Service account `factory-deploy` with these project roles: `run.admin`, `cloudsql.admin`, `compute.instanceAdmin.v1`, `compute.loadBalancerAdmin`, `container.admin`, `bigquery.admin`, `aiplatform.user`, `backupdr.admin`, `artifactregistry.admin`, `iam.serviceAccountCreator`, `iam.serviceAccountDeleter`, `iam.serviceAccountUser`, `serviceusage.serviceUsageAdmin`.
- `storage.admin` with the condition `!resource.name.startsWith("projects/_/buckets/<state_bucket>")`. On the state bucket itself only `storage.objectUser`.
- `resourcemanager.projectIamAdmin` with a condition that it may only grant or remove `cloudsql.client`, `cloudsql.instanceUser`, `aiplatform.user`, `storage.objectViewer`, `storage.objectUser`, `bigquery.dataEditor`, `bigquery.jobUser`, `logging.logWriter`, `monitoring.metricWriter`: `api.getAttribute("iam.googleapis.com/modifiedGrantsByRole", []).hasOnly([...])`.
- An IAM deny policy for this service account: changing access on, updating or disabling any service account; creating keys; changing workload identity pools; changing log sinks; changing organization policies.
- `compute.networkUser` on each subnet of `network`.

- [ ] **Tests**

```
run "trust":    condition == assertion.sub == "<deploy_subject>"; mapping and binding as in the contract; no principalSet
run "ids":      a deploy_subject that is not in the contract's form fails
run "state":    name == state_bucket; versioned; soft delete 2592000 seconds; objectUser only
run "roles":    no owner, editor, logging.admin, logging.configWriter or iam.securityAdmin anywhere; storage.admin has the condition
run "grants":   the condition's list is exactly the nine roles
run "deny":     every permission above, for this service account only
run "log":      log_destination is accepted and nothing uses it
```

- [ ] **Implement.** The deploy identity can still attach itself to a VM, because `iam.serviceAccountUser` covers the whole project: record it as a known limit and a live check. **Item cycle.** Then `python3 -m pytest -q tests/test_chain.py -k gcp`: `test_chain` passes for `new` and `existing`.

### Task 5: Detection (factory repo)

**Files:** Create `src/cloud_factory/detect/gcp.py`, `tests/samples/detect/gcp/*.json`. Test `tests/test_detect_gcp.py`.

**Interfaces:** `facts(run: Run) -> Detection`. Commands: `gcloud organizations list`; `gcloud resource-manager folders list`; `gcloud projects list`; `gcloud billing accounts list`; `gcloud org-policies list`; `gcloud services list`; all with `--format=json`.

- [ ] **Tests**

```python
def test_empty_organization_is_new(): ...            # no folder, at most the factory's own project
def test_any_folder_or_second_project_means_existing(): ...
def test_no_organization(): ...                      # SpecError: Cloud Identity must be set up first
def test_several_organizations(): ...                # all listed, none chosen
def test_closed_billing_accounts_are_left_out(): ...
def test_missing_factory_apis_are_steps_by_hand(): ...
def test_existing_org_policies_are_findings(): ...
```

- [ ] **Implement, run the factory suite, commit** `feat(gcp): detect an existing organization`

### Task 6: `container-service`, `postgres`, `api-postgres`

**Files:** Create `gcp/modules/{container-service,postgres}/`, `gcp/solutions/api-postgres/`.

**Interfaces:**
- `container-service`: in `name, image, port, health_path, size, variables: map(string), service_account, subnet_id`; out `url`. Internal ingress, direct VPC egress for all traffic
- `postgres`: in `name, size, backup_days, high_availability, client: object({email}), subnet_id, extensions: list(string) = []`; out `host, database, user`. No public address, TLS required, IAM sign-in, point-in-time recovery, and an endpoint address in the company's subnet. `host` is that address
- `api-postgres`: `needs_network: true`

- [ ] **Tests**

```
run "private":  ipv4_enabled == false; ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY"; vpc_access egress == "ALL_TRAFFIC"
run "sign_in":  the database user is the service account, by IAM; no password anywhere; DATABASE_AUTH == "iam"
run "callers":  allUsers appears nowhere
run "subnet":   a subnet that is not in context.network.subnets fails, listing the ones that are
run "reserved": variables = {DATABASE_HOST = "x"} fails validation
run "wired":    size = "huge" fails the variable validation
```

- [ ] **Item cycle** for the three. State in `fits` that callers sign in with Google identities.

### Task 7: `vm-backup`

**Files:** Create `gcp/solutions/vm-backup/`.

**Interfaces:** `needs_network: true`. Setting `subnet` beside the shared ones.

- [ ] **Tests:** no external address; Shielded VM on; OS Login on and project-wide keys blocked; snapshots kept `snapshot_days`; the backup plan keeps `backup_days` and is linked to the VM; its own service account; the backup vault is in the boundary's region.
- [ ] **Item cycle.** Ubuntu LTS image family; `ignore_changes` on the boot image.

### Task 8: `kubernetes-service`

**Files:** Create `gcp/solutions/kubernetes-service/`.

**Interfaces:** `needs_network: true`. Settings `subnet`, `pods_range`, `services_range` beside the shared ones.

- [ ] **Tests:** Autopilot; private nodes and private endpoint; both ranges passed by name; `deletion_protection`; the grant on the backend bucket is for `principal://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/<project>.svc.id.goog/subject/ns/<namespace>/sa/<service_account>` and nothing wider; `workload_identity` outputs that principal.
- [ ] **Item cycle.** The project number is not in `context`: read it with `google_project`.

### Task 9: `data-landing-zone`

**Files:** Create `gcp/blueprints/data-landing-zone/`.

**Interfaces:** `needs_network: false`. `warehouse` is the curated dataset's full name.

- [ ] **Tests:** buckets and datasets are in the boundary's region; landing moves to `ARCHIVE` after `archive_after_days`; datasets grant nothing to `allUsers` or `allAuthenticatedUsers`; `delete_contents_on_destroy == false`.
- [ ] **Item cycle.** Dataset names allow no hyphens: use `_`.

### Task 10: `private-ai-docs`

**Files:** Create `gcp/blueprints/private-ai-docs/`.

**Interfaces:** `needs_network: true`. Extra settings: `subnet`; `model`, string `^[a-z0-9.@-]{1,128}$`, required; `embedding_model`, default `gemini-embedding-001`. All "gcp only:". `SEARCH_ENDPOINT` is the database address, and the `DATABASE_*` variables are set too.

- [ ] **Tests:** the app's service account has `aiplatform.user`, reads only the documents bucket and signs in only to this database; every location variable is the boundary's region, never `global`; `DOCUMENTS_STORAGE`, `MODEL` and `SEARCH_ENDPOINT` are set.
- [ ] **Item cycle.** The app creates the `vector` extension and its tables: say so in the README, with the SQL.

### Task 11: Whole-cloud check

- [ ] Run both repos' full suites. All GCP chain, example and "same item twice" tests pass, for `new` and `existing`.
- [ ] Record anything the contract got wrong in `docs/contracts.md`, and everything still "not proven live" in the catalog's `gcp/README.md`, as a checklist for plan 4: the API list and service agents, the storage condition, the grant condition, the deny policy, Private Service Connect from Cloud Run, attaching the deploy identity to a VM.
- [ ] **Commit** `docs(gcp): list what a live test must prove`
