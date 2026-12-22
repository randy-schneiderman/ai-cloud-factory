# AWS Catalog Implementation Plan (plan 2b)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything the factory needs on AWS: the hierarchy, accounts with guardrails, deploy identities and state, five examples, and detection of an existing organization.

**Architecture:** Small modules for names, roles, buckets, containers and Postgres are combined into solutions and blueprints. One service control policy per account carries all guardrails. Everything is tested in Terraform against a simulated provider.

**Tech Stack:** Terraform, hashicorp/aws 6.75, Python and AWS CLI v2 for detection.

**Spec:** `docs/superpowers/specs/2026-12-22-cloud-factory-design.md`. **Contract:** `docs/contracts.md`.

## Global Constraints

Read `2026-12-22-catalog-base.md` first. Its Global Constraints, shared settings and harness bind this plan. For AWS also:

- **Item cycle.** Each item task runs: write `tests/*.tftest.hcl` and `item.yaml`; run `python3 -m pytest -q -k "<item>"` and see it fail; implement; see it pass, with `test_shared.py`; commit `feat(aws): add <item>`.
- Every role carries `arn:aws:iam::<cloud_id>:policy/factory-permissions-boundary`.
- `FactoryAdmin` is the role the factory assumes. `factory-deploy` is the deploy role. Items never name their own roles with a `factory` prefix.
- The deploy role trusts `deploy_subject` by `StringEquals`, never by a wildcard.

## Review Focus

1. **A guardrail that locks out the factory:** every deny statement exempts `FactoryAdmin` by ARN (Task 3).
2. **Escaping the guardrails:** leaving the organization, editing the boundary policy, or passing the deploy role to a service (Tasks 3, 4).
3. **Policy size:** the combined SCP stays under 5,120 characters, the older limit, with 20 allowed regions (Task 3).
4. **One subnet, or two in one zone:** Postgres and Kubernetes need two; say so before anything is created (Tasks 6, 8).
5. **An organization with Control Tower:** detection must not suggest a branch it governs (Task 5).

## Choices

| Example | Services |
|---|---|
| `api-postgres` | ECS Express Mode on Fargate behind an internal load balancer; RDS for PostgreSQL |
| `vm-backup` | EC2, AWS Backup for daily backups, Data Lifecycle Manager for snapshots |
| `kubernetes-service` | EKS Auto Mode with a private endpoint; Pod Identity; an S3 bucket as the backend |
| `data-landing-zone` | S3 landing and curated buckets, Glue Data Catalog, Athena workgroup |
| `private-ai-docs` | Bedrock knowledge base on S3 Vectors, documents in S3, the app on ECS Express Mode |

- App Runner is out: it closed to new customers on 30 April 2026. AWS names ECS Express Mode as the replacement.
- Express Mode makes its load balancer internal when its subnets have no internet gateway, and brings its own HTTPS certificate. From AWS documentation, not proven live.
- Athena, not Redshift: no cluster and no network needed. A Redshift blueprint can follow if asked for.

| `size` | Container | Postgres | VM |
|---|---|---|---|
| small | 0.5 vCPU, 1 GB | `db.t4g.small` | `t3.small` |
| medium | 1 vCPU, 2 GB | `db.m7g.large` | `m7i.large` |
| large | 2 vCPU, 4 GB | `db.m7g.xlarge` | `m7i.xlarge` |

---

### Task 1: Building blocks: `names`, `workload-role`, `object-store`

**Files:** Create `aws/modules/{names,workload-role,object-store}/`, `aws/mocks/aws.tfmock.hcl`.

**Interfaces (each module also takes `context`, except `names`):**
- `names`: in `pattern: string, name: string, max_length: number, compact: bool = false`; out `value`. Replaces `{resource}`. Too long: cut to `max_length - 7`, drop trailing hyphens, add `-` and 6 hex characters of the full name's SHA-256. `compact` drops everything but letters and digits, and joins the hash without a hyphen
- `workload-role`: in `name, services: list(string), statements: list(any) = [], managed_policy_arns: list(string) = []`; out `role_arn, role_name`
- `object-store`: in `name, archive_after_days: number = null`; out `bucket, arn`. Versioned, SSE-S3, all public access blocked, plain HTTP denied by policy
- `aws.tfmock.hcl`: valid ARNs, a 12-digit account ID, OU and bucket IDs, two subnets in different zones

- [ ] **Tests**

```hcl
run "short"   { variables { pattern = "acme-orders-dev-{resource}", name = "api", max_length = 32 }
  assert { condition = output.value == "acme-orders-dev-api"  error_message = "short names stay as they are" } }
run "long"    { /* 50-character boundary ID, max 32 */
  assert { condition = length(output.value) <= 32 && can(regex("-[0-9a-f]{6}$", output.value)) error_message = "cut and hashed" } }
run "boundary" { assert { condition = aws_iam_role.this.permissions_boundary == "arn:aws:iam::111122223333:policy/factory-permissions-boundary" error_message = "boundary missing" } }
run "private"  { assert { condition = aws_s3_bucket_public_access_block.this.block_public_policy && aws_s3_bucket_public_access_block.this.restrict_public_buckets error_message = "public" } }
```

(HCL needs one argument per line; the lines are joined here to save space.)

- [ ] **Item cycle** for the three modules.

### Task 2: `foundation`

**Files:** Create `aws/solutions/foundation/`.

**Interfaces:** in and out as in `docs/contracts.md`. `place_ids` maps each path in `hierarchy` to its OU ID.

- [ ] **Tests**

```
run "new":       hierarchy [platform, workloads/prod] -> OUs platform, workloads, prod; prod's parent is workloads; place_ids has exactly the two paths
run "existing":  the first level's parent is org.parent_id; no resource refers to org.root_id
run "policies":  one SCP per policy, content equal to document, attached to that place's OU
run "missing":   a policy whose place is not in hierarchy fails with the place's name
```

- [ ] **Implement.** One `aws_organizations_organizational_unit` per level, `level1` to `level5`, each `for_each` over the distinct path prefixes of that depth, because a resource cannot be its own parent. **Item cycle.**

### Task 3: `account`

**Files:** Create `aws/solutions/account/` with `guardrails.tf` and `access.tf` beside `main.tf`.

**Interfaces:** as in the contract. `admin_role = "arn:aws:iam::<cloud_id>:role/FactoryAdmin"`. `enforced_by`: `cloud` for all but `required_tags`; `pipeline` for any value that restricts nothing.

One SCP, `factory-<boundary.id>`, built from these statements. Each exempts `FactoryAdmin` with `ArnNotLike` on `aws:PrincipalArn`:

| Statement | When | Denies |
|---|---|---|
| `Regions` | always | all actions except global services, where `aws:RequestedRegion` is not in the list |
| `PublicIp` | `denied` | `ec2:AllocateAddress`; `ec2:RunInstances` with a public address; internet-facing load balancers |
| `Keys` | `denied` | `iam:CreateUser`, `iam:CreateAccessKey` |
| `Encryption` | `required` | creating unencrypted EBS volumes, RDS instances and file systems |
| `Trail` | `central` | stopping, changing or deleting the trail `factory-audit` |
| `Factory` | always | `organizations:LeaveOrganization`; changing or assuming `FactoryAdmin`; changing or passing `factory-deploy`; changing the GitHub OIDC provider or `factory-permissions-boundary` |

`public_storage = denied` attaches one `S3_POLICY` that blocks public access.

- [ ] **Tests**

```
run "default":   the SCP holds all six statements; length(content) < 5120 with 20 regions
run "exempt":    every statement has aws:PrincipalArn == admin_role in its condition
run "exception": public_ip allowed -> no PublicIp statement; enforced_by.public_ip == "pipeline"
run "account":   close_on_deletion == false; email and parent_id as given; role_name == "FactoryAdmin"
run "access":    two groups -> two permission sets, names at most 32 characters and different; ReadOnlyAccess for reader
run "tags":      enforced_by.required_tags == "pipeline"
```

A Python test checks that `prevent_destroy` is set on the account, since a Terraform test cannot see it.

- [ ] **Implement.** Permission set name: `<role>-<6 hex of the boundary ID's SHA-256>`. Confirm each condition key against AWS's service authorization reference and note the ones not proven live. **Item cycle.**

### Task 4: `boundary`

**Files:** Create `aws/solutions/boundary/` with `state.tf`, `identity.tf`, `audit.tf`.

**Interfaces:** as in the contract. `state = {bucket, prefix = "apps/", region}`; `deploy_identity = {deploy_as, auth = "oidc"}`.

- State bucket: versioned, encrypted, private, TLS only; old versions kept 90 days.
- `factory-permissions-boundary`: allows everything, then denies the list below. The deploy role has `AdministratorAccess` and the same denies:
  - creating a role or user without this permissions boundary, or removing it
  - any change to `factory-deploy`, `FactoryAdmin`, the OIDC provider or this policy; assuming `FactoryAdmin`
  - on the state bucket, everything except reading, listing, `s3:PutObject` and `s3:DeleteObject`
  - creating or changing VPCs, subnets, routes, gateways, peerings and network ACLs
  - changing `factory-audit`
- `aws_cloudtrail` `factory-audit` when `log_destination` is set: all regions, global events, log file validation.
- `encryption_at_rest = required` turns on default EBS encryption.

- [ ] **Tests**

```
run "trust":   the condition is StringEquals, sub == deploy_subject exactly, aud == sts.amazonaws.com; no StringLike anywhere
run "state":   bucket name == state_bucket; versioning Enabled; noncurrent days >= 30
run "limits":  both policies hold every deny above; each is under 6144 characters
run "central": the trail exists and its bucket is the one in the ARN
run "local":   log_destination null -> no trail
```

- [ ] **Item cycle.** Then run `python3 -m pytest -q tests/test_chain.py -k aws`: `test_chain` now passes for `aws` with `new` and `existing`.

### Task 5: Detection (factory repo)

**Files:** Create `src/cloud_factory/detect/aws.py`, `tests/samples/detect/aws/*.json`. Test `tests/test_detect_aws.py`.

**Interfaces:** `facts(run: Run) -> Detection`. Commands: `aws sts get-caller-identity`; `aws organizations describe-organization | list-roots | list-organizational-units-for-parent | list-accounts | list-policies`; `aws controltower list-landing-zones`; `aws sso-admin list-instances`.

- [ ] **Tests**

```python
def test_empty_organization_is_new(): ...            # answers: starting_point new, root_id, billing_id
def test_any_ou_or_second_account_means_existing(): ...
def test_control_tower_is_reported(): ...            # finding names it; no parent_id is suggested; explains the ungoverned branch
def test_missing_policy_types_are_steps_by_hand(): ...  # SERVICE_CONTROL_POLICY, S3_POLICY
def test_no_identity_center_is_a_step_by_hand(): ...
def test_identity_center_region_becomes_state_region(): ...
def test_not_the_management_account(): ...           # SpecError naming both account IDs
```

- [ ] **Implement, run the factory suite, commit** `feat(aws): detect an existing organization`

### Task 6: `container-service`, `postgres`, `api-postgres`

**Files:** Create `aws/modules/{container-service,postgres}/`, `aws/solutions/api-postgres/`.

**Interfaces:**
- `container-service`: in `name, image, port, health_path, size, variables: map(string), statements: list(any), security_group_ids: list(string) = []`; out `url, role_arn, security_group_id`. Makes the execution, infrastructure and task roles through `workload-role`
- `postgres`: in `name, size, backup_days, high_availability, client_security_group_id`; out `host, database, user, secret_arn`. `manage_master_user_password = true`, encrypted, not public, deletion protection, final snapshot
- `api-postgres`: `needs_network: true`. Shared settings only

- [ ] **Tests**

```
run "private":   publicly_accessible == false; the only database ingress is port 5432 from the service's security group
run "secret":    the task role may read exactly the database's secret; no output or variable holds a password
run "env":       DATABASE_AUTH == "secret"; DATABASE_SECRET == secret_arn
run "reserved":  variables = {DATABASE_HOST = "x"} fails validation
run "subnets":   one subnet fails with "needs subnets in two zones"
run "wired":     size = "huge" fails the variable validation
```

- [ ] **Item cycle** for the three.

### Task 7: `vm-backup`

**Files:** Create `aws/solutions/vm-backup/`.

**Interfaces:** `needs_network: true`. Shared settings only. No SSH and no open port; the instance role allows Session Manager.

- [ ] **Tests:** no public address; IMDSv2 required; root volume encrypted and `disk_gb` large; backup plan keeps `backup_days`; snapshot policy keeps `snapshot_days`; no security group ingress; backup and lifecycle roles carry the permissions boundary.
- [ ] **Item cycle.** Ubuntu LTS image from Canonical's public SSM parameter; `ignore_changes` on the image, so a new image never replaces a running VM.

### Task 8: `kubernetes-service`

**Files:** Create `aws/solutions/kubernetes-service/`.

**Interfaces:** `needs_network: true`. Extra setting: `kubernetes_version`, string `^1\.[0-9]{2}$`, optional ("aws only:").

- [ ] **Tests:** private endpoint only; Auto Mode compute, storage and load balancing all on; `authentication_mode == "API"`; Pod Identity association uses `namespace` and `service_account`; its role reaches only the backend bucket; fewer than two subnets fails.
- [ ] **Item cycle.** No Kubernetes provider and no objects inside the cluster.

### Task 9: `data-landing-zone`

**Files:** Create `aws/blueprints/data-landing-zone/`.

**Interfaces:** `needs_network: false`. Buckets from `object-store`: `landing`, `curated`, `query-results`. `warehouse` is the Athena workgroup's name.

- [ ] **Tests:** landing moves to an archive class after `archive_after_days`; the workgroup enforces its settings, with encrypted results in the results bucket; two Glue databases; query results expire after 30 days.
- [ ] **Item cycle.**

### Task 10: `private-ai-docs`

**Files:** Create `aws/blueprints/private-ai-docs/`.

**Interfaces:** `needs_network: true`. Extra settings: `model`, string `^[a-z0-9.:-]{1,128}$`, required, the Bedrock model or inference profile ID; `embedding_model`, the same pattern, default `amazon.titan-embed-text-v2:0`. Both "aws only:". `SEARCH_ENDPOINT` is the knowledge base ID.

- [ ] **Tests:** the vector index has 1,024 dimensions, matching the default embedding model; the knowledge base role reads only the documents bucket and calls only `embedding_model`; the app's role may retrieve from this knowledge base and call only `model`; `DOCUMENTS_STORAGE`, `MODEL` and `SEARCH_ENDPOINT` are set.
- [ ] **Item cycle.** A cross-region inference profile is refused unless `allowed_regions` holds every region it uses, because the `Regions` statement covers Bedrock: say so in the setting's description.

### Task 11: Whole-cloud check

- [ ] Run both repos' full suites. All AWS chain, example and "same item twice" tests pass, for `new` and `existing`.
- [ ] Record anything the contract got wrong in `docs/contracts.md`, and everything still "not proven live" in the catalog's `aws/README.md`, as a checklist for plan 4: Express Mode's internal load balancer, each SCP condition key, the trail protection, EKS Auto Mode under the permissions boundary, S3 lock files.
- [ ] **Commit** `docs(aws): list what a live test must prove`
