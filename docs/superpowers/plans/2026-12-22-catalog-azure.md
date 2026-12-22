# Azure Catalog Implementation Plan (plan 2a)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything the factory needs on Azure: the management group tree, subscriptions with guardrails, deploy identities and state, five examples, and detection of an existing tenant.

**Architecture:** Small modules for names, identities, storage, containers and Postgres are combined into solutions and blueprints. Guardrails are Azure's own built-in policies, assigned to each subscription. Everything is tested in Terraform against a simulated provider.

**Tech Stack:** Terraform, hashicorp/azurerm 5.16, Python and Azure CLI for detection.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`. **Contract:** `docs/contracts.md`.

## Global Constraints

Read `2026-12-22-catalog-base.md` first. Its Global Constraints, shared settings and harness bind this plan. For Azure also:

- **Item cycle.** Each item task runs: write `tests/*.tftest.hcl` and `item.yaml`; run `python3 -m pytest -q -k "<item>"` and see it fail; implement; see it pass, with `test_shared.py`; commit `feat(azure): add <item>`.
- Every resource that takes them gets `tags = context.tags` and `location = context.boundary.region`.
- Every solution makes its own resource group. The factory's group is `factory-<boundary.id>`.
- Sign-in is Entra ID everywhere. Shared keys, local accounts and database passwords are off.
- Built-in policies are looked up by display name (`azurerm_policy_definition_built_in`), never by an ID typed from memory.

## Review Focus

1. **A supplied subscription destroyed by mistake:** never managed with `azurerm_subscription` (Task 3).
2. **A policy that blocks Azure's own helper resources,** such as a cluster's public address or untagged managed resources (Tasks 3, 8).
3. **The deploy identity granting itself more:** the condition bars its own principal and any role not listed (Task 4).
4. **Two private endpoints fighting over one DNS zone:** items never create a `privatelink` zone (Tasks 1, 6).
5. **Storage account names:** 3 to 24 characters, no hyphens, unique worldwide (Task 1).

## Choices

| Example | Services |
|---|---|
| `api-postgres` | Container Apps in an internal environment; PostgreSQL Flexible Server |
| `vm-backup` | Linux VM, Recovery Services vault with instant-restore snapshots |
| `kubernetes-service` | AKS private cluster with node auto-provisioning; workload identity; a storage container as the backend |
| `data-landing-zone` | Data Lake Storage Gen2, Synapse serverless SQL |
| `private-ai-docs` | Azure OpenAI, AI Search, documents in storage, the app on Container Apps |

- Synapse serverless, not Fabric: it costs nothing when idle and needs no capacity bought up front.
- Extra settings on Azure items that use the network, each described as "azure only:":

| Setting | Items | Meaning |
|---|---|---|
| `subnet` | all with a network | subnet name for VMs, clusters and private endpoints; default is the first in `context.network.subnets` |
| `app_subnet` | `api-postgres`, `private-ai-docs` | required: name of the subnet delegated to `Microsoft.App/environments` |
| `private_dns_zones` | all with private endpoints | map of zone name to resource ID; default `{}`, for companies whose own automation registers endpoints |
| `ssh_public_key` | `vm-backup` | required by Azure for a Linux VM without a password. A public key is not a secret |

| `size` | Container | Postgres | VM |
|---|---|---|---|
| small | 0.5 vCPU, 1 GiB | `B_Standard_B2s` | `Standard_B2s` |
| medium | 1 vCPU, 2 GiB | `GP_Standard_D2ds_v5` | `Standard_D2s_v5` |
| large | 2 vCPU, 4 GiB | `GP_Standard_D4ds_v5` | `Standard_D4s_v5` |

---

### Task 1: Building blocks: `names`, `workload-identity`, `private-endpoint`, `object-store`

**Files:** Create `azure/modules/{names,workload-identity,private-endpoint,object-store}/`, `azure/mocks/azurerm.tfmock.hcl`.

**Interfaces (each module also takes `context`, except `names`; and `resource_group`, except `names`):**
- `names`: in `pattern: string, name: string, max_length: number, compact: bool = false`; out `value`. Replaces `{resource}`. Too long: cut to `max_length - 7`, drop trailing hyphens, add `-` and 6 hex characters of the full name's SHA-256. `compact` drops everything but letters and digits, and joins the hash without a hyphen
- `workload-identity`: in `name, grants: map(object({scope = string, role = string}))`; out `id, client_id, principal_id`
- `private-endpoint`: in `name, target_id, subresource, zone, subnet_id, private_dns_zones`; out `private_ip`
- `object-store`: in `name, containers: list(string), data_lake: bool = false, archive_after_days: number = null`; out `id, name, blob_endpoint`. Shared keys off, no anonymous access, TLS 1.2, versioning unless `data_lake`, soft delete 30 days
- `azurerm.tfmock.hcl`: valid resource IDs and UUIDs, with a different one for each kind

- [ ] **Tests**

```
names "compact":   pattern "acme-orders-dev-{resource}", name "docs", max 24 -> "acmeordersdevdocs"
names "long":      64-character boundary ID, compact, max 24 -> matches ^[a-z0-9]{24}$
object-store:      shared_access_key_enabled == false; allow_nested_items_to_be_public == false; both soft deletes are 30 days
private-endpoint:  zone in private_dns_zones -> zone group present; absent -> none, and no DNS zone resource either way
workload-identity: one role assignment per grant, at the given scope
```

- [ ] **Item cycle** for the four modules.

### Task 2: `foundation`

**Files:** Create `azure/solutions/foundation/`.

**Interfaces:** as in the contract. Management group name: `<company>-<path with / as ->`. `place_ids` values are full resource IDs.

- [ ] **Tests**

```
run "new":      hierarchy [platform, workloads/prod] -> three groups; prod's parent is workloads; top ones sit under org.root_id
run "existing": top ones sit under org.parent_id; nothing refers to org.root_id
run "policies": one definition and one assignment per policy at its place; rule, mode and parameters from the document
run "missing":  a policy whose place is not in hierarchy fails with the place's name
run "bad":      a document that is not JSON fails, naming the policy
```

- [ ] **Implement.** One resource per level, `level1` to `level5`. **Item cycle.**

### Task 3: `account`

**Files:** Create `azure/solutions/account/` with `guardrails.tf`, `access.tf`, `audit.tf`.

**Interfaces:** as in the contract. `admin_role = null`. `enforced_by`: `cloud` for all but `required_tags`; `encryption_at_rest` is always `cloud`; `pipeline` for any other value that restricts nothing.

| Guardrail | Built-in policy, by display name |
|---|---|
| `allowed_regions` | `Allowed locations`, `Allowed locations for resource groups` |
| `public_ip` denied | `Not allowed resource types`, for public IP addresses and prefixes |
| `public_storage` denied | `Storage account public access should be disallowed`, effect `Deny` |
| `identity_keys` denied | `Storage accounts should prevent shared key access`, effect `Deny` |
| `required_tags` | `Require a tag on resource groups`, once per tag. Reported as `pipeline`, since resources are not covered |

- [ ] **Tests**

```
run "created":     existing_id null -> one azurerm_subscription with billing_scope_id; placed under place_id
run "supplied":    existing_id set -> no azurerm_subscription; association only; cloud_id == existing_id
run "no_scope":    existing_id null and a billing_id without /enrollmentAccounts/ or /invoiceSections/ fails: "supply a subscription with existing_id"
run "guardrails":  each assignment is at the subscription's scope with the parameters above
run "exception":   public_ip allowed -> no such assignment; enforced_by.public_ip == "pipeline"
run "access":      Reader, Security Reader and Cost Management Reader, each for its group
run "audit":       diagnostic setting `factory-audit` on the subscription to log_destination; none when null
```

A Python test checks `prevent_destroy` on the created subscription.

- [ ] **Implement.** Wait 60 seconds (`time_sleep`) after creating a subscription before assigning anything to it. Confirm every policy name and effect parameter against Microsoft's list, and note what isn't proven live. **Item cycle.**

### Task 4: `boundary`

**Files:** Create `azure/solutions/boundary/` with `state.tf`, `identity.tf`, `roles.tf`.

**Interfaces:** as in the contract. `state = {storage_account, bucket = "tfstate", prefix = "apps/", resource_group}`; `deploy_identity = {deploy_as = <client ID>, auth = "oidc", tenant_id}`.

- Resource group `factory-<boundary.id>` holds the state account and the identity, under a read-only lock.
- Custom role `factory-deploy-<boundary.id>`: `*`, minus the contract's exclusions and `Microsoft.Subscription/*`, so it cannot cancel its own subscription.
- Custom role `factory-subnet-join-<boundary.id>`: subnet join, network and route table read.
- `Role Based Access Control Administrator` with this condition. `{ROLES}` is the list below; `{SELF}` is the identity's principal ID. The second half repeats the first for `roleAssignments/delete`, with `@Resource` for `@Request`:

```
((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'}))
 OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {ROLES}
     AND NOT @Request[Microsoft.Authorization/roleAssignments:PrincipalId] ForAnyOfAnyValues:GuidEquals {SELF}))
```

- Roles it may grant: those in the contract, plus `AcrPull`, `Cognitive Services OpenAI User`, `Search Index Data Contributor` and `Search Index Data Reader`.

- [ ] **Tests**

```
run "trust":   subject == deploy_subject; issuer and audience exact; one credential
run "state":   account name == state_bucket; shared keys off; versioning; both soft deletes 30 days; container tfstate
run "role":    not_actions holds every exclusion; the condition names no role outside the list and holds the principal ID twice
run "lock":    ReadOnly on the factory group, created after everything in it
run "join":    the join role exists when network is null too; it holds no write action
run "data":    both data contributor roles at subscription scope for the deploy identity only
```

- [ ] **Implement.** The lock must be lifted before the factory changes anything in that group: write the CLI command in `azure/README.md`, marked untested. **Item cycle.** Then `python3 -m pytest -q tests/test_chain.py -k azure`: `test_chain` passes for `new` and `existing`, and for a supplied subscription.

### Task 5: Detection (factory repo)

**Files:** Create `src/cloud_factory/detect/azure.py`, `tests/samples/detect/azure/*.json`. Test `tests/test_detect_azure.py`.

**Interfaces:** `facts(run: Run) -> Detection`. Commands: `az account show | list`; `az account management-group list`; `az billing account list`; `az policy assignment list`.

- [ ] **Tests**

```python
def test_empty_tenant_is_new(): ...                       # only the root group and at most one subscription
def test_any_other_group_or_subscription_means_existing(): ...
def test_billing_agreements(): ...                        # EA and MCA: scope suggested; others: finding says subscriptions must be supplied
def test_no_access_to_root_group_is_a_step_by_hand(): ... # needs elevated access, console or CLI
def test_conflicting_root_policy_is_a_finding(): ...      # allowed locations at the root narrower than the answer
def test_several_billing_accounts(): ...                  # all listed, none chosen
```

- [ ] **Implement, run the factory suite, commit** `feat(azure): detect an existing tenant`

### Task 6: `container-service`, `postgres`, `api-postgres`

**Files:** Create `azure/modules/{container-service,postgres}/`, `azure/solutions/api-postgres/`.

**Interfaces:**
- `container-service`: in `name, image, port, health_path, size, variables: map(string), identity_id, app_subnet_id, network_id`; out `url`. Internal environment, HTTPS only. A private DNS zone for the environment's own domain, linked to the network: that name is unique, so it cannot clash
- `postgres`: in `name, size, backup_days, high_availability, admin: object({name, principal_id}), subnet_id, private_dns_zones`; out `host, database`. Password sign-in off; the app's identity is the Entra administrator; private endpoint; public access off
- `api-postgres`: `needs_network: true`

- [ ] **Tests**

```
run "private":  internal_load_balancer_enabled; database public_network_access_enabled == false
run "sign_in":  password_auth_enabled == false; DATABASE_AUTH == "entra"; DATABASE_USER == the identity's name
run "ha":       high_availability with size small fails: "needs size medium or large"
run "subnet":   an app_subnet that is not in context.network.subnets fails, listing the ones that are
run "same":     subnet equal to app_subnet fails: a delegated subnet takes nothing else
run "reserved": variables = {DATABASE_HOST = "x"} fails validation
run "wired":    size = "huge" fails the variable validation
```

- [ ] **Item cycle** for the three.

### Task 7: `vm-backup`

**Files:** Create `azure/solutions/vm-backup/`.

**Interfaces:** `needs_network: true`. Settings `subnet`, `ssh_public_key` beside the shared ones.

- [ ] **Tests:** no public address; password sign-in off; encryption at host; backup keeps `backup_days`; `instant_restore_retention_days == snapshot_days`; the VM is protected by that policy; vault soft delete on; the security group allows nothing in from the internet.
- [ ] **Item cycle.** Current Ubuntu LTS; `ignore_changes` on the image version.

### Task 8: `kubernetes-service`

**Files:** Create `azure/solutions/kubernetes-service/`.

**Interfaces:** `needs_network: true`. Extra settings: `subnet`; `kubernetes_version`, string `^1\.[0-9]{2}$`, optional.

- [ ] **Tests:** private cluster; local accounts off; Entra role-based access; OIDC issuer and workload identity on; `outbound_type == "userDefinedRouting"`; the cluster's identity has only `factory-subnet-join-<id>` on the subnet; the federated credential's subject is `system:serviceaccount:<namespace>:<service_account>`; the workload identity reaches only its own storage.
- [ ] **Item cycle.** The default outbound type creates a public address, which the guardrail blocks. So the company's route table must lead out: say so in `fits` and the README. Not proven live.

### Task 9: `data-landing-zone`

**Files:** Create `azure/blueprints/data-landing-zone/`.

**Interfaces:** `needs_network: true`. Storage from `object-store` with `data_lake = true` and containers `landing`, `curated`. `warehouse` is the serverless SQL endpoint.

- [ ] **Tests:** `azuread_authentication_only`; managed virtual network and exfiltration protection on; public access off; a private endpoint for `SqlOnDemand`; the workspace identity has data access on this storage only; landing is archived after `archive_after_days`.
- [ ] **Item cycle.** No dedicated SQL pool. Build the workspace's filesystem ID from the storage name, so nothing calls the storage data endpoint while planning.

### Task 10: `private-ai-docs`

**Files:** Create `azure/blueprints/private-ai-docs/`.

**Interfaces:** `needs_network: true`. Extra settings: `subnet`, `app_subnet`, `private_dns_zones`; `model` and `model_version`, strings, required; `embedding_model`, default `text-embedding-3-large`. All "azure only:".

- [ ] **Tests:** OpenAI and Search have local sign-in and public access off, each with a private endpoint; deployments are `Standard`, which keeps processing in the region, never `GlobalStandard`; the app's identity has only `Cognitive Services OpenAI User`, `Search Index Data Contributor` and `Storage Blob Data Reader`, each on this item's resources; `DOCUMENTS_STORAGE`, `MODEL` and `SEARCH_ENDPOINT` are set.
- [ ] **Item cycle.**

### Task 11: Whole-cloud check

- [ ] Run both repos' full suites. All Azure chain, example and "same item twice" tests pass.
- [ ] Record anything the contract got wrong in `docs/contracts.md`, and everything still "not proven live" in the catalog's `azure/README.md`, as a checklist for plan 4: subnet joins under the network team's lock; the state container restored after deletion; whether the lock stops the deploy identity being attached to a VM; Container Apps and AKS under the public address policy; each built-in policy's effect.
- [ ] **Commit** `docs(azure): list what a live test must prove`
