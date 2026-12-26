# Contracts for cloud modules

What the `foundation`, `account` and `boundary` items and every catalog item receive, and what
they must return. It applies to `azure`, `aws` and `gcp` alike.

## Items

| Item | Inputs | Outputs |
|---|---|---|
| `<cloud>/foundation` | `company, starting_point, org, hierarchy, policies, tags` | `place_ids` |
| `<cloud>/account` | `boundary` (`id, app, env, region, place, place_id, existing_id, email`), `access, org, guardrails, log_destination, tags, network` | `cloud_id, admin_role, enforced_by` |
| `<cloud>/boundary` | `boundary` (`id, app, env, region, place, cloud_id`), `deploy_subject, guardrails, log_destination, tags, network, state_bucket` | `state, deploy_identity` |
| Any solution or blueprint | `context` (`boundary, naming, tags, network, guardrails`), plus its own settings | what its `item.yaml` lists in `outputs` |

| Item | Its job |
|---|---|
| `foundation` | the hierarchy and the company's own `policies`. It applies no guardrails and grants no access |
| `account` | an empty subscription, account or project: placed, readable by `access`, with all seven guardrails |
| `boundary` | what goes inside: state storage, deploy identity |

- Declare a variable for every input listed. All of them are passed every time.
- Declare every output listed. The factory's root reads each one, even when its value is `null`.
- Text arrives exactly as written. The factory escapes `${` and `%{`.

## Roots and providers

The factory writes a root `main.tf.json` holding only `terraform`, `provider`, `module` and
`output` blocks. It needs Terraform `>= 1.11.0`.

| Root | Provider is set to | State is in |
|---|---|---|
| foundation | the company's tags. aws also: `factory_state.region` | the factory's bucket |
| account | the boundary's tags. aws also: `factory_state.region` | the factory's bucket |
| boundary | the boundary's region, ID and tags. aws: assumes `admin_role` | the factory's bucket |
| app | the boundary's region, ID and tags | the team's bucket |

- Every root runs in a new, empty folder that holds only the factory's file. Terraform loads every
  `.tf`, `.tf.json` and override file it finds in the folder, so any other file there could change
  what runs. An app root never runs in the team's own folder, where the team could add Terraform.
- One provider is configured: `azurerm`, `aws` or `google`.
- A module may use that provider, `random`, `time` and Terraform's built-in `terraform_data`. Nothing
  else.
- A module declares `required_providers` with its version limits. The root sets none.
- A module has no `provider` or `backend` block.
- The azurerm block sets `storage_use_azuread = true`: with `identity_keys` denied, storage
  accounts refuse shared keys, so the provider reaches them with Entra ID. Whoever manages blobs
  or queues needs a data role: the deploy identity's two are granted by `boundary` (see
  [Azure data roles](#azure-data-roles)).
- azure: the account root sets `features.subscription.prevent_cancellation_on_destroy`, so that
  destroying a subscription in Terraform does not cancel it.
- azure: the boundary root switches on the services that `boundary` and the approved items use
  (`resource_providers_to_register`). The provider does it in a plan too, so whoever plans this
  root needs `*/register/action`. Nothing is registered in the account root, which has no
  subscription yet, nor in an app root. Not yet proven live.
- aws and gcp apply the tags through `default_tags` and `default_labels`. azurerm has no such
  setting: azure modules set `tags` on each resource explicitly, and `location` from the
  boundary's `region`.
- On gcp every tag is already a valid label: the factory rejects one that is not.
- The azure and gcp foundation and account roots name no subscription or project. The pipeline's
  environment does.

### The output `boundary_id`

These roots have one more output, `boundary_id`. The factory writes it into the root as plain
text. Modules do not return it.

| Root | Its `boundary_id` must be this boundary's ID when it is read by |
|---|---|
| `account` | the `boundary` and `handoff` commands |
| `boundary` | the `handoff` command |

So the outputs of one boundary cannot be used for another by mistake.

## The pipelines

Three workflows in the factory repo run the commands. [The setup guide](pipelines.md) says how to
turn them on. None of this has run at GitHub or against a cloud.

| Workflow | Called from | Does |
|---|---|---|
| `factory-check.yml` | company repo, on a pull request | checks the specs and requests, and shows the plans of `foundation` and `account` |
| `factory-apply.yml` | company repo, on a push to main, every night and by hand | applies what changed, publishes handoffs, opens pull requests and issues |
| `app-deploy.yml` | team repo | checks the app and plans it; applies only the newest commit of the default branch |

The company repo is `<factory mirror>-company`, in the same organization:

| Branch | Holds |
|---|---|
| `main` | `.github/workflows/factory.yml`, `<cloud>/company.yaml`, `<cloud>/requests/*.yaml`, `<cloud>/approvals.yaml` |
| `factory-published` | published handoffs, `<cloud>/handoffs/<boundary id>.yaml`, and the records `<cloud>/applied/` and `<cloud>/attempts/`. Only the factory's writer app may push to it |

What the jobs do when something goes wrong:

- Before a boundary's `account` root changes something that was built from other specs, the
  boundary's record is marked, so that it stays due until both roots were applied, also when the
  change is taken back.
- A handoff that cannot be delivered fails that boundary's job. The boundary stays applied and due.
- A boundary that no request asks for any more is named by the check and by an issue. Nothing is
  removed, and the factory no longer runs it.
- A company spec that cannot be used gives one issue, **The factory cannot run for `<cloud>`**.
  [When the factory cannot run](pipelines.md#when-the-factory-cannot-run) says when there is only a
  red run.
- Terraform, and so the catalog's code, gets the reader app's token for git and not the writer's.

Limits:

- One run takes at most 250 boundaries.
- GitHub.com only.
- Every team can read the company repo: the company spec, the requests and the catalog. None may
  hold a secret.
- Only GitHub's own runners may sign in, so an app that must reach a private address cannot be
  deployed.

## First-time setup

The company does this by hand, for both starting points, before the first run.

- The factory's own identity, created with the command line. See
  [The factory's identity](#the-factorys-identity).
- The factory's state bucket.
- The storage behind `audit_log_destination`, when audit logs are central. On aws its bucket
  policy lets CloudTrail write from the organization's accounts.
- The branch `factory-published`, the GitHub apps, the environments and the rulesets, as in
  [the setup guide](pipelines.md).
- aws: a company SCP that limits regions, above the factory's places, must exempt the role
  `FactoryAdmin`. `boundary` sets regional defaults in every region that is on by default.
- aws: enable, on the organization root, the policy types that `account` and `foundation` attach:
  `SERVICE_CONTROL_POLICY` and `S3_POLICY`. The organization needs all features for that.
- aws: enable IAM Identity Center. `factory_state.region` must be its home region.
- aws: give every role that the company itself puts into the accounts, for example by a StackSet, the
  path `/company/`. A team's deploy identity cannot change what is on that path, but can change other roles.
- gcp: in the project the factory's identity runs from, enable these APIs:
  `orgpolicy.googleapis.com`, `cloudbilling.googleapis.com`,
  `cloudresourcemanager.googleapis.com`, `serviceusage.googleapis.com`, `iam.googleapis.com`,
  `logging.googleapis.com`, `sts.googleapis.com`, `iamcredentials.googleapis.com`,
  `storage.googleapis.com`, `compute.googleapis.com` and `workloadidentity.googleapis.com`. Keyless sign-in needs `sts` and
  `iamcredentials`; attaching projects to a Shared VPC needs `compute`; `account` asks
  `workloadidentity` for the project's Cloud Run service agent.
- azure: decide who in the platform team may let something [protected](#rules) be deleted. They need
  `Microsoft.Authorization/policyExemptions/write` and `policyAssignments/exempt/action`, which nobody
  has by default. Give them for the time of one removal.
- azure: plan for the limits. Each boundary puts three policy definitions in its place's management group,
  which holds 500: about 166 boundaries for each place. Each makes three custom roles, and a tenant holds
  5,000: about 1,600 boundaries.

The aws policy types and the gcp APIs come from the providers' documentation and are not yet
proven live.

### The factory's identity

It has the largest blast radius in the design.

- Two separate identities, one for planning and one for applying. What each needs is
  [below](#what-the-identity-needs); [the setup guide](pipelines.md#5-the-two-cloud-identities) says
  how to make them and which token subject each trusts.
- The planning identity only reads, on every cloud. It plans no `boundary` root: that is planned
  after the merge, since on aws it signs in as `FactoryAdmin`, the administrator of the account.
- Applying works only from the protected main branch of the company repo, after platform
  approval.
- Rights are limited to the factory's branch where the cloud allows it. aws creates accounts at
  organization level, so that right cannot be limited to a branch.
- Agents never hold it.

#### What the identity needs

These lists come from what `foundation`, `account` and `boundary` manage. The gcp role names are from memory.
Nothing here is proven live. The planning identity needs to read the same things. Both read and write the
factory's own state.

| Cloud | The applying identity |
|---|---|
| aws | runs in the organization's management account, which alone can make accounts. In AWS Organizations: make OUs, accounts and policies, and attach policies. In IAM Identity Center: permission sets with their policies, and account assignments. `sts:AssumeRole` on `arn:aws:iam::*:role/FactoryAdmin`, which AWS makes in each new account and which trusts the management account. So whoever may assume that role from there administers every account |
| azure | makes subscriptions in the billing scope. On the factory's management groups: makes groups, moves subscriptions, writes and assigns policies, gives roles. On each subscription: `Owner`, or resource groups, storage, managed identities, role definitions, role assignments, locks and diagnostic settings. It may write diagnostic settings to the storage account in `audit_log_destination` |
| gcp | on the factory's top folder, or on the organization where Google allows the role only there: makes folders and projects (`roles/resourcemanager.folderAdmin`, `roles/resourcemanager.projectCreator`), sets organization policies (`roles/orgpolicy.policyAdmin`), deny policies (`roles/iam.denyAdmin`) and Shared VPC (`roles/compute.xpnAdmin`), and `workloadidentity.serviceAgents.create`. On the billing account: `roles/billing.user`. On the bucket in `audit_log_destination`: `storage.buckets.getIamPolicy` and `setIamPolicy`. On each Shared VPC host project: gives roles on the project and on its subnets. It owns the projects it makes |

## Why `account` and `boundary` are separate

- Terraform cannot sign in to an account in the run that creates it.
- `account` creates an empty subscription, account or project. `boundary` then fills it.
- Each has its own state.
- `account` always runs, for a subscription someone else made too.

### A supplied subscription

Where Azure subscriptions cannot be created automatically, a person supplies an empty one: the
request's environment gives its ID as `existing_id`. It is allowed on azure only, and each ID
may be used once. `account` gets it as `boundary.existing_id`. When it is not `null`, `account`:

- creates no subscription
- places that one under `place_id`
- grants the read access and applies the guardrails
- protects it: destroying the module's resources must not destroy or cancel the subscription
- returns the same ID as `cloud_id`. Any other is rejected

Do not manage a supplied subscription with `azurerm_subscription`: destroying that resource
cancels the subscription, and only the root's provider block could stop it. Place it with
`azurerm_management_group_subscription_association`, whose destruction only moves it. Put no
delete lock on the subscription.

## When an exception ends or trust changes

The three commands `account`, `boundary` and `handoff` must be run again for a boundary, and the
two roots applied, when:

- an exception for it is added, changed or removed, or passes its expiry date
- `iam.trusted` changes for its team

The pipelines do this. A merge runs the boundaries it changed, and the nightly run takes every
boundary, so an expired exception is put back by the first run after its last day. Until that run
succeeds, it stays in force in the cloud. See
[When an exception ends](pipelines.md#when-an-exception-ends).

`app` compares the published handoff with the current company spec, by today's date in UTC. If a
guardrail or permission differs, in either direction, it refuses every app of that boundary until
the platform team publishes the handoff again. That stops new changes by the team. It takes
nothing back in the cloud.

- **Publish a handoff only after both applies succeeded.** Terraform keeps the last good outputs after
  a failed apply, so they can claim what is not there. The pipelines publish only after both applies
  of the same run succeeded.
- On azure a change of `deploy_subject`, as each release of the deploy workflow brings, takes the
  deploy identity's role away while it runs. Deploys fail until the `boundary` apply has succeeded.
  The job that applies it needs 30 minutes or more. It applies a new `deploy_subject` only after the
  last boundary apply succeeded, and first looks for a role assignment `factory-deploy-<boundary.id>`
  that is not in the state, deletes it and waits ten minutes.

## Rules

- **People get read-only access.** `account` grants it, to the groups in `access`. No person gets
  write access.
- **An account is protected from being destroyed.** `account` sets `prevent_destroy` on the
  subscription, account or project it creates, and `foundation` on every place. So **a place
  cannot be renamed or removed yet**: Terraform refuses the run.
- **What holds data is protected.** An item sets `prevent_destroy` or the cloud's own deletion
  protection on databases, storage, machines and clusters. On azure, `account` also refuses their
  deletion by policy. A bucket on aws or gcp has neither: the cloud keeps it only while it holds
  something. A removal that is refused may already have removed other things. The platform team lifts it with an exemption that expires. Ending a boundary
  needs that too.
- **With `starting_point: existing`, `foundation` creates only below `org.parent_id`.** It reads
  the rest of the organization and changes nothing there.
- **Nothing creates a network.** The company owns it. Modules only use it.
- **Never return a secret**, and nothing beyond the outputs and fields listed here.

## Inputs and outputs

### `foundation`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `company` | string | short name, 2 to 12 letters or digits | no | `"acme"` |
| `starting_point` | string | `new` or `existing` | no | `"new"` |
| `org` | object `{root_id, billing_id, parent_id}` | where to build. `parent_id` is left out unless set, and is always set for `existing` | no | `{root_id = "r-ab12", billing_id = "111122223333"}` |
| `hierarchy` | list(string) | every place to create, as paths. `a/b` sits under `a`, listed or not. [At most five levels](#depth-of-the-hierarchy) | no | `["platform", "workloads/prod"]` |
| `policies` | list of `{name, place, document}` | the company's own policies. `document` is the text of the policy's file, not parsed | no, may be `[]` | `[{name = "deny-root", place = "workloads/prod", document = "{\"Version\": \"2012-10-17\"}"}]` |
| `tags` | map(string) | company tags | no, may be `{}` | `{managed_by = "cloud-factory"}` |

#### Depth of the hierarchy

A path is at most five levels deep, such as `a/b/c/d/e`, on every cloud, so that a tree can be
reused. azure allows six levels below the tenant's root group: with `existing`, `org.parent_id` must
be at the first level for a tree of five. Nothing checks that before the apply. aws nests at most
five levels of OUs. So on aws with `starting_point: existing` the limit
is four: `org.parent_id` already uses at least one. The company spec is rejected otherwise.

#### `foundation` outputs

| Output | Type | Meaning | Example |
|---|---|---|---|
| `place_ids` | map(string) | one entry for every path in `hierarchy`: path to the provider's ID, as `account` of the same cloud expects it | `{"workloads/prod" = "ou-ab12-11111111"}` |

#### `policies`

- aws: a place takes at most nine policies: AWS allows ten, and its own `FullAWSAccess` is one.
  `account` keeps its guardrail policy within 8,000 characters.
- azure: `document` may have no effect that needs an identity, such as `deployIfNotExists` or
  `modify`, and no parameter without a default. Assign those outside the factory.
- gcp: a policy that `account` sets on the project replaces one for the same constraint from
  above. The exceptions are the two lists that only deny, which are merged with it.

### `account`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `boundary` | object of strings | `id`, `app`, `env`, `region`, `place` (path in `hierarchy`), `place_id` (its ID from `place_ids`), `existing_id` ([supplied subscription](#a-supplied-subscription), else `null`), `email` (aws: the new account's unique address, from `org.account_email`, at most 64 characters; `null` on azure and gcp) | only `existing_id` and `email` | `{id = "acme-orders-dev", app = "orders", env = "dev", region = "us-east-1", place = "workloads/nonprod", place_id = "ou-ab12-22222222", existing_id = null, email = "aws+acme-orders-dev@acme.com"}` |
| `access` | list of `{group_id, role}` | who may read the boundary. See [Access](#access) | no | `[{group_id = "906790d2-0000-0000-0000-000000000002", role = "reader"}]` |
| `org` | object `{root_id, billing_id, parent_id}` | as in `foundation` | no | `{root_id = "r-ab12", billing_id = "111122223333"}` |
| `guardrails` | object | plain values, this boundary's exceptions already applied. See [Guardrails](#guardrails) | no | `{public_ip = "denied", ...}` |
| `log_destination` | string | where the boundary's audit logs go: `org.audit_log_destination`. Used on gcp. See [Audit logs](#audit-logs) | yes: when `audit_logs` is `local` | `"arn:aws:s3:::acme-audit-logs"` |
| `tags` | map(string) | company tags plus `app`, `owner`, `environment`, `cost_center` | no | `{app = "orders", owner = "team-orders", ...}` |
| `network` | object `{id, subnets}` | the network the request named. See [Network](#network) | yes | `{id = "vpc-0abc", subnets = ["subnet-0abc"]}` |

#### `account` outputs

| Output | Type | Meaning | Example |
|---|---|---|---|
| `cloud_id` | string, not empty | subscription ID, account ID or project ID | `"111122223333"` |
| `admin_role` | string or `null` | aws: full ARN of the role the factory assumes to fill the account. azure and gcp: `null` | `"arn:aws:iam::111122223333:role/FactoryAdmin"` |
| `enforced_by` | object | **every** guardrail, each `"cloud"` (the provider blocks a violation) or `"pipeline"` (only [the pipeline's check](#guardrails) does). Say `cloud` only where the provider really does; for a value that restricts nothing, say `pipeline`. After an exception ends, the old answer stays until the root is applied again | `{public_ip = "cloud", required_tags = "pipeline", ...}` |

### `boundary`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `boundary` | object of strings | `id`, `app`, `env`, `region`, `place`, `cloud_id` (from `account`) | no | `{id = "acme-orders-dev", ..., cloud_id = "111122223333"}` |
| `deploy_subject` | string | the one token subject the deploy identity trusts. See [Deploy identity](#deploy-identity) | no | `"repo:acme@1234567/orders@7654321:environment:dev:job_workflow_ref:acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.2.0:runner_environment:github-hosted"` |
| `guardrails` | object | as in `account` | no | `{public_ip = "denied", ...}` |
| `log_destination` | string | as in `account`. Used on aws and azure: gcp declares it and ignores it | yes: when `audit_logs` is `local` | `"arn:aws:s3:::acme-audit-logs"` |
| `tags` | map(string) | as in `account` | no | `{app = "orders", ...}` |
| `network` | object `{id, subnets}` | the boundary's network. `subnets` may be empty | yes | `{id = "vpc-0abc", subnets = ["subnet-0abc"]}` |
| `state_bucket` | string | name of the team's state bucket (aws, gcp) or storage account (azure) | no | `"acme-orders-dev-tfstate"` |

The boundary gets:

- a bucket or storage account named exactly `state_bucket`: encrypted, private and recoverable
  (see [State recovery](#state-recovery))
- a deploy identity that works only in this boundary and can read, write and lock that state
- use of `network`, when it is not `null`
- where useful, settings inside the account that match the guardrails. Never weaker ones

#### `boundary` outputs

| Output | Meaning |
|---|---|
| `state` | where the team's apps keep their state |
| `deploy_identity` | how the pipeline signs in. The handoff shows it as `identity` |

##### `state`

Each cell starts with `required`, `optional` or `leave out`.

| Field | aws | azure | gcp |
|---|---|---|---|
| `bucket` | required: `state_bucket` | required: name of the container | required: `state_bucket` |
| `prefix` | required | required | required |
| `region` | required: the bucket's region | leave out | leave out |
| `storage_account` | leave out | required: `state_bucket` | leave out |
| `resource_group` | leave out | optional: the storage account's group | leave out |

##### Formats of `state`

| Field | Format | Example |
|---|---|---|
| `bucket` | `^[a-z0-9][a-z0-9._-]*$` | `"acme-orders-dev-tfstate"` |
| `prefix` | empty, or folder names each ending in `/` | `"apps/"` |
| `region` | lower-case letters, digits, hyphens | `"us-east-1"` |
| `storage_account` | 3 to 24 lower-case letters or digits | `"acmeordersdev6c353f"` |
| `resource_group` | letters, digits, `.`, `_`, `-`, `(`, `)` | `"acme-state"` |

No field may be `null`. Leave it out instead. A `state` that points at any other storage is
refused.

##### `deploy_identity`

All values are non-empty strings, never `null`.

| Field | aws | azure | gcp |
|---|---|---|---|
| `deploy_as` | required: role ARN | required: client ID of the identity | required: service account email |
| `auth` | required: `oidc` | required: `oidc` | required: `oidc` |
| `tenant_id` | leave out | required: the Entra tenant ID | leave out |
| `provider` | leave out | leave out | required: full name of the workload identity provider, `projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<name>` |

##### Where apps keep their state

| Cloud | Object in the team's storage | Lock |
|---|---|---|
| aws | `<prefix>terraform.tfstate` | a `.tflock` object beside it, so the identity must be able to delete it |
| azure | blob `<prefix>terraform.tfstate` in container `bucket` of `storage_account` | blob lease. Signs in with Entra ID, not account keys |
| gcp | `<prefix without the last slash>/default.tfstate` (`default.tfstate` if `prefix` is empty) | a lock object beside it |

## Deploy identity

### Trust

No stored keys. The identity accepts a GitHub OIDC token only when all of these hold.

| | aws | azure | gcp |
|---|---|---|---|
| Issuer | `https://token.actions.githubusercontent.com` | the same | the same |
| Audience | `sts.amazonaws.com` | `api://AzureADTokenExchange` | the default: the provider's own full name |
| `sub` | **equals** `deploy_subject` | **equals** `deploy_subject` | **equals** `deploy_subject` |

- No wildcards and no patterns.
- One repository has each environment of a cloud once: no two requests may name the same
  `team_repo_ids` and environment. Both would be deployed from `deploy/<cloud>/<env>`, and on gcp
  both would get one subject. A repository may have several apps in different environments or
  clouds.
- aws: `StringEquals` on `sub` and `aud` in the role's trust policy.
- azure: a standard federated identity credential, not the flexible preview.
- gcp: `google.subject` holds at most 127 bytes and `deploy_subject` is longer. So:
  - `google.subject = assertion.repository_id + ":" + assertion.environment`, which is short and
    unique for each repository and environment
  - `attribute_condition`: `assertion.sub == "<deploy_subject>"`
  - the service account is bound to
    `principal://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/<pool>/subject/<repository_id>:<env>`
- The numeric IDs in the subject stop someone who re-creates a deleted repository's name from
  getting its access.
- GitHub sends this `sub` only if the team repository uses the immutable subject format and a
  customised subject with `include_claim_keys` of `repo`, `context`, `job_workflow_ref`,
  `runner_environment`. The pipeline setup does that. Without it sign-in fails.
- `runner_environment:github-hosted` at the end keeps out runners of the team's own. On its own
  machine a team could skip every check of the workflow and still sign in.
- On azure and gcp `boundary` checks the whole form. From `0.1.1` on it refuses a subject without
  this ending; `0.1.0` refuses one with it, so the factory and the item are upgraded together. On
  aws it takes any subject without wildcards.
- **This format comes from GitHub's documentation and is not yet proven live.** The documentation
  lists the claim `runner_environment`, but does not say that a subject may hold it. If GitHub
  refuses it, sign-in fails; nothing opens.

### What it may do

It can manage anything inside the boundary, including creating workload identities and granting
them roles. It can read and write state objects. It **cannot change**:

- its own trust or rights, or `admin_role`
- the guardrails, or where audit logs go
- the state storage's settings, including versioning, soft delete and how long old versions are
  kept
- the company's network: networks, subnets, peerings, routes and the network team's security
  groups. It may join resources to the subnets and manage security groups it created

Nor can it grant a workload identity a role that could change any of these.

On azure there is one gap. Blob soft delete and the public static website are also set through the storage
data API, which the lock on the state account does not cover. So the deploy identity, and an app it gives
`Storage Blob Data Contributor` on the whole subscription, can change these two until the next `boundary`
run. Versioning and container soft delete hold, and they keep the state recoverable.

| Cloud | Usual mechanism | Author's choice |
|---|---|---|
| aws | broad role; explicit denies on its own role, `admin_role`, the GitHub OIDC provider, the state bucket's configuration and the permissions boundary, and on deleting the state bucket or old object versions (`s3:DeleteBucket`, `s3:DeleteObjectVersion`), repeated in the permissions boundary. The guardrail SCPs, which also protect the audit trail, are outside its reach. Shared subnets belong to the company's account, so it cannot change them | the exact policies |
| azure | a custom role on the subscription (never plain `Contributor`), with the exclusions below; `Role Based Access Control Administrator` with a condition that allows only listed roles and bars its own principal; `Storage Blob Data Contributor` and `Storage Queue Data Contributor` on the subscription | how to stop it changing the identity, its federated credential and the storage account, versioning and soft delete included. A read-only lock on their resource group does it, but must be lifted to update them |
| gcp | leave to enable APIs (see [APIs on gcp](#apis-on-gcp)); named admin roles, none of which can change log sinks or grant one that can, never `roles/owner` or `roles/editor`; a condition limiting the roles it may grant; on the host project only use of the subnets, so firewall rules stay with the company | how to stop it changing its own service account, the workload identity pool and the state bucket, such as an IAM deny policy. It gets no permission to update or delete the state bucket |

- gcp: `boundary` makes two custom roles. `factoryEndpointUser`, for the deploy identity, holds the few
  Service Directory permissions that Private Service Connect needs. `factoryModelUser`, which items
  grant to apps, may only call models. Never grant `roles/aiplatform.user`: it starts jobs that run
  as Google's own service agent.
- aws: `boundary` creates the permissions boundary policy `factory-permissions-boundary`. The
  deploy identity may only create roles that carry it, and solutions and blueprints attach it, by
  that name, to every role they create.

#### APIs on gcp

A new project has most APIs switched off. Each API is enabled by whoever needs it:

- `account` always enables this list, and nothing else:

| API | Why `account` enables it |
|---|---|
| `serviceusage.googleapis.com` | the others are enabled through it |
| `cloudresourcemanager.googleapis.com` | reading the project and its access rules |
| `compute.googleapis.com` | attaching to a Shared VPC, and the Google APIs service agent, `<number>@cloudservices.gserviceaccount.com` |
| `container.googleapis.com` | the GKE service agent, `service-<number>@container-engine-robot.iam.gserviceaccount.com`. On the host project it also needs `roles/container.hostServiceAgentUser` |
| `run.googleapis.com` | the Cloud Run service agent, `service-<number>@serverless-robot-prod.iam.gserviceaccount.com` |

- Those service agents exist only once their API is enabled, and `account` grants them use of the
  subnets. So it enables the APIs first. It does so without a network too, so that adding one
  later needs no other change.
- `boundary` enables what it uses itself, such as `iam`, `iamcredentials`, `sts` and `storage`.
- An item enables the APIs it uses, also those on the lists above. It sets
  `disable_on_destroy = false`, because another item may use the same API.
- The deploy identity may enable APIs (`serviceusage.services.enable`).
- This list comes from Google's documentation and is not yet proven live.

#### Grantable roles on gcp

The deploy identity may grant these on the project, and no other: `roles/cloudsql.client`,
`roles/cloudsql.instanceUser`, `factoryModelUser`, `roles/bigquery.dataEditor`,
`roles/bigquery.jobUser`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`,
`roles/container.defaultNodeServiceAccount` and `roles/container.developer`. Never add one that
reads storage: on the project it would read the state too. An item grants such a role on its own
bucket.

#### Azure custom role exclusions

The role's `not_actions` hold at least:

- `Microsoft.Authorization/*/write`, `Microsoft.Authorization/*/delete` and
  `Microsoft.Authorization/elevateAccess/Action`
- `Microsoft.Insights/diagnosticSettings/write` and `.../delete`. Teams cannot set diagnostic
  settings on their own resources either
- `write` and `delete` of `Microsoft.Network/virtualNetworks`, `virtualNetworks/subnets`,
  `virtualNetworks/virtualNetworkPeerings`, `routeTables` and `routeTables/routes`

`virtualNetworks/subnets/join/action` stays.

Azure roles cannot tell who created a security group, so `networkSecurityGroups` stays allowed.
The network team protects theirs with a read-only lock on their resource group, which the
identity cannot remove. That joining still works under that lock is not yet proven live.

Without any lock on that group, the deploy identity could delete the group with the network in it.
So the network team puts at least a delete lock on it. The cost: under any lock, a role given on a subnet there
cannot be taken away, so removing an app that has the join role stops until the network team helps.

#### Azure subnet join role

A workload identity that must join a subnet, such as a cluster's, gets this role, never
`Network Contributor`.

- Name: `factory-subnet-join-<boundary.id>` (custom role names are unique in a tenant).
- Made by `boundary`, with the subscription as its assignable scope. It holds only the subnet join
  and network read actions.
- Made even when `network` is `null`, so adding a network later needs no other change.
- An item builds the name from `context.boundary.id` and looks it up with the scope
  `/subscriptions/<cloud_id>`, `<cloud_id>` being `context.boundary.cloud_id`.

#### Azure search index role

Also made by `boundary`, by the same rules: `factory-search-index-<boundary.id>`. It holds only reading,
making and deleting the indexes of a search service, for an app that makes its own index. An item grants
it on its own search service.

#### Azure data roles

- `boundary` grants the deploy identity `Storage Blob Data Contributor` and
  `Storage Queue Data Contributor` on the subscription, which is its own boundary. That covers its
  state. It cannot grant itself any other.
- An item that creates a workload identity grants it its data roles on the item's own storage,
  never on the subscription.
- These blob roles also let their holder delete a container, the state container included, through
  the storage data API. Container soft delete recovers it: restore it within 30 days, before
  anything creates a container of the same name.
- That a read-only lock does not stop such a deletion is not yet proven live.

The roles the deploy identity may grant, listed in its condition, include at least:

- `factory-subnet-join-<boundary.id>`, `factory-search-index-<boundary.id>`
- `Storage Blob Data Contributor`, `Storage Blob Data Reader`
- `Storage Queue Data Contributor`, `Storage Queue Data Reader`,
  `Storage Queue Data Message Processor`, `Storage Queue Data Message Sender`
- `AcrPull`, `Cognitive Services OpenAI User`, `Search Index Data Contributor`,
  `Search Index Data Reader`
- `Azure Kubernetes Service RBAC Writer`, `Azure Kubernetes Service Cluster User Role`

The condition also asks that the role goes to an app's identity (`principal_type` is
`ServicePrincipal`), never to a person or a group. The one exception is `Storage Blob Data Reader`.
So items set `principal_type`, but for readers who may be a group. Not yet proven live.

An item whose workload identity needs a role that is not on the list adds it to `boundary`'s list
in the same change. Never add a role that could change anything the deploy identity
[cannot change](#what-it-may-do).

## State recovery

An identity that writes state can also damage it. So, on every cloud: **deleted or overwritten
state stays recoverable for at least 30 days, and the deploy identity cannot shorten that.**
`boundary` sets this up. The table comes from the providers' documentation and is not yet proven
live.

| Cloud | Required on the state storage | Does the state access include deleting objects? |
|---|---|---|
| aws | versioning; old versions kept at least 30 days | yes, for the lock file: `s3:DeleteObject`, which only adds a delete marker. Never `s3:DeleteObjectVersion` or `s3:DeleteBucket` |
| azure | blob versioning, blob soft delete and container soft delete, 30 days; old versions kept at least 30 days | yes: blobs and containers, both recoverable. Never deleting blob versions for good. It can switch off blob soft delete, but not versioning |
| gcp | versioning and a soft delete policy of 30 days | yes: `storage.objects.delete`, needed to overwrite state and to remove the lock. It covers noncurrent versions too, which soft delete keeps recoverable. Never `storage.buckets.update` or `storage.buckets.delete` |

## Network

`network` is the company's own. No module creates one.

| Cloud | Before the request | `account` does | `boundary` does |
|---|---|---|---|
| aws | the company shares the subnets with the organization or OU | nothing to share | uses them |
| gcp | the company has a Shared VPC host project | enables [the APIs](#apis-on-gcp), attaches the project to the host and grants its service agents use of the subnets | grants the deploy identity use of the subnets |
| azure | the network must be inside the boundary's own subscription: a VM's network interface has to be in the same subscription as its network | nothing | uses it |

On azure, so: request the boundary without a network, let the network team add one to the new
subscription, record it in the company spec, then name it in the request.

The network team also provides:

- on aws, private subnets in two zones with a way out, by NAT or VPC endpoints, but no route to an internet
  gateway and no public addresses given out. For clusters, also DNS resolution and host names in the VPC
- on aws, a private DNS record for a service that has a `hostname`
- on azure, a subnet of `/27` or larger, delegated to `Microsoft.App/environments`, for each container item; for
  AKS a subnet whose route table sends `0.0.0.0/0` to a firewall or gateway; and private
  DNS zones for private endpoints
- on azure, the right to register a private endpoint in a DNS zone outside the boundary's
  subscription, granted to the deploy identity on that zone
- on gcp, for a GKE subnet, two secondary ranges, one for pods and one for services, and the GKE API
  on the host project
- on gcp, Private Google Access on the subnets, and private DNS for the Google APIs and the
  `run.app` names that apps use

An azure item with a private endpoint receives the zones' resource IDs through its setting
`private_dns_zones`, a map of zone name to ID, default `{}`. It is left empty when the company's
own automation registers endpoints.

These network needs come from the providers' documentation and are not yet proven live.

## Access

`access` is sorted and has no repeats. It holds `reader` for the request's `owner_group` and for
`iam.platform_group`, and each `iam.extra_access` grant whose place is the boundary's place or one
above it. `group_id` is the cloud's own ID, from `iam.groups`. `iam.trusted` grants no cloud
access.

Every role is read-only. **None reads stored data or Terraform state**: not files, rows, messages,
secrets or query results. `reader` sees resources, logs and metrics, so an app that logs data shows it to
its readers. On azure `Reader` may not open a container app's live log. `auditor` sees resources, on aws also environment variables and start-up scripts.
`billing_reader` sees costs only.

- aws: `ReadOnlyAccess` and `SecurityAudit` read more than that, so `account` adds a denial to both.
- gcp: Google gives project viewers access to each new bucket through two legacy roles. `boundary` and
  `object-store` empty them, with the one kind of `*_iam_binding` that is allowed.

| Role | aws | azure | gcp |
|---|---|---|---|
| `reader` | permission set with `ReadOnlyAccess` | `Reader` | `roles/viewer` |
| `auditor` | permission set with `SecurityAudit` | `Security Reader` | `roles/iam.securityReviewer` |
| `billing_reader` | permission set with `AWSBillingReadOnlyAccess` | `Cost Management Reader` | a custom role with `billing.resourceCosts.get` and `resourcemanager.projects.get` |

- aws: access is given through IAM Identity Center, which is regional, so `factory_state.region`
  must be its home region. Permission set names are shared by the whole instance and at most 32
  characters: derive one per account and role.

## Guardrails

`account` applies all seven, to its one subscription, account or project. `boundary` applies the
part that is set inside: on aws VPC Block Public Access, encryption of new volumes, no public
snapshots or images, and the trail; on azure the audit logs. `account` and
`boundary` get plain values. A solution or blueprint gets each as `{value, enforced_by}`.

A guardrail marked `pipeline` is checked by the app's job, on the plan of the team's app, before it
applies. It checks `required_tags` on every cloud and `public_storage` on azure. For any other with a
value that restricts something, it refuses the app. It does not check everything: see
[What the pipeline does not check](pipelines.md#what-the-pipeline-does-not-check).

| Guardrail | Value | Default |
|---|---|---|
| `allowed_regions` | list(string), at least one | none: the company chooses |
| `public_ip` | `denied` or `allowed` | `denied` |
| `public_storage` | `denied` or `allowed` | `denied` |
| `identity_keys` | `denied` or `allowed` | `denied` |
| `encryption_at_rest` | `required` or `optional` | `required` |
| `audit_logs` | `central` or `local` | `central` |
| `required_tags` | list(string), may be empty | `["app", "owner", "environment", "cost_center"]` |

### What each means and how it is usually applied

| Guardrail | Meaning | aws | azure | gcp |
|---|---|---|---|---|
| `allowed_regions` | resources only in these regions | SCP on `aws:RequestedRegion`, global services left out | Azure Policy on locations | org policy `gcp.resourceLocations` |
| `public_ip` | no public addresses | SCP denying public addresses, Elastic IPs, internet gateways and other public entry points; VPC Block Public Access by `boundary` | Azure Policy denying public IP addresses | org policies `compute.vmExternalIpAccess`, `sql.restrictPublicIp`, `compute.restrictLoadBalancerCreationForTypes`, `compute.restrictProtocolForwardingCreationForTypes`, `run.allowedIngress` |
| `public_storage` | no storage readable without sign-in | S3 Block Public Access organization policy; no public snapshots or images, by `boundary` | Azure Policy denying public blob access. Still `pipeline`: a static website can be switched on where Azure Policy does not see it | org policy `storage.publicAccessPrevention` |
| `identity_keys` | no long-lived identity keys | SCP denying users, access keys, console passwords, service-specific credentials and signing certificates | Azure Policy denying storage shared key access | org policies `iam.disableServiceAccountKeyCreation`, `iam.disableServiceAccountKeyUpload`, `storage.restrictAuthTypes` (HMAC keys) |
| `encryption_at_rest` | stored data is encrypted | SCP denying unencrypted volumes, file systems and databases | always on for what is stored. A VM host's cache of a disk is not yet | always on |
| `audit_logs` | `central`: audit logs go to `log_destination` | CloudTrail trail made by `boundary`, protected by an SCP from `account` | diagnostic setting on the subscription's activity log, by `boundary`, which the deploy identity cannot change | project log sink by `account`; grant its writer on the destination |
| `required_tags` | resources carry these tags | `pipeline` | `pipeline`. Azure Policy requires them on resource groups only | `pipeline` |

- `account` attaches each control to the one account, subscription or project.
- `public_ip = denied` also stops public load balancers and public endpoints of serverless services.
  So a public website needs an exception for its boundary.
- A value of `allowed`, `optional` or `local` applies nothing.
- aws: the guardrail SCP also denies `organizations:LeaveOrganization`, whatever the values are,
  since leaving would drop every guardrail.
- aws: no SCP may lock out `admin_role`. Exempt it by ARN.
- azure: Azure Policy can require tags on every resource, but that would also block resources that
  Azure services create for themselves. So `account` requires the tags on resource groups only, and
  `required_tags` is `pipeline`.

### Audit logs

With `central`, `log_destination` is set. The storage behind it is made by the company during
first-time setup, next to the factory's state bucket.

| Cloud | `account` | `boundary` |
|---|---|---|
| aws | attaches an SCP that lets no one but `admin_role` stop, change or delete the trail named `factory-audit` | creates that trail inside the account, delivering to `log_destination` |
| azure | ignores the input | sets up logging to `log_destination` |
| gcp | sets up logging to `log_destination` | ignores the input |

- aws: `account` cannot create the trail, because it runs outside the new account.
- azure: `account` cannot do it either: a new subscription has the service `Microsoft.Insights` switched off, and
  the `boundary` root switches it on.
- So on aws and azure nothing is sent until `boundary` has run, though `account` already reports `cloud`.
- aws: the bucket's policy must let CloudTrail write from the organization's accounts. That is
  part of first-time setup.
- With `local`, nothing is set up and `log_destination` is `null`.

## Formats per cloud

| Value | aws | azure | gcp |
|---|---|---|---|
| `org.root_id` | `r-ab12` | `/providers/Microsoft.Management/managementGroups/<tenant ID>` | `organizations/123456789012` |
| `org.parent_id` | `ou-ab12-11111111` | `/providers/Microsoft.Management/managementGroups/acme` | `folders/123456789012` |
| `org.billing_id` | management account ID, `111122223333` | billing scope, see below | billing account ID, `000000-000000-000000` |
| `org.audit_log_destination` | S3 bucket ARN, `arn:aws:s3:::acme-audit-logs` | storage account resource ID, `/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Storage/storageAccounts/<name>` | log sink destination, `storage.googleapis.com/acme-audit-logs` |
| `iam.groups` values | Identity Center group ID, `906790d2-0000-0000-0000-000000000001` | Entra group object ID, a UUID | group email, `orders@acme.example` |
| `network.id` | `vpc-0abc` | virtual network resource ID, `/subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Network/virtualNetworks/<name>` | `projects/<host>/global/networks/<name>` |
| `network.subnets` | `subnet-0abc` | `<network.id>/subnets/<name>` | `projects/<host>/regions/<region>/subnetworks/<name>` |
| `policies[].document` | service control policy JSON | the `properties` object of a policy definition, as JSON | Organization Policy v2 `Policy` JSON, `name` being `policies/<constraint>`; `foundation` adds the parent |

Azure billing scope (`/providers/Microsoft.Billing/billingAccounts/<id>` followed by):

| Agreement | `org.billing_id` ends in |
|---|---|
| Enterprise Agreement | `/enrollmentAccounts/<id>` |
| Microsoft Customer Agreement | `/billingProfiles/<id>/invoiceSections/<id>` |
| Subscriptions supplied by a person | nothing |

## Solutions and blueprints

Each gets `context` and its own settings, as variables of the same names. Declare the whole
`context` variable as `type = any`.

### `context`

| Field | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `boundary` | object `{cloud, id, cloud_id, app, env, region}` | where the item runs | no | `{cloud = "aws", id = "acme-orders-dev", cloud_id = "111122223333", app = "orders", env = "dev", region = "us-east-1"}` |
| `naming` | object `{pattern}` | resource names: replace `{resource}` | no | `{pattern = "acme-orders-dev-{resource}"}` |
| `tags` | map(string) | the boundary's tags | no | `{app = "orders", ...}` |
| `network` | object `{id, subnets}` | always set when `needs_network` is true | yes | `{id = "vpc-0abc", subnets = ["subnet-0abc"]}` |
| `guardrails` | object of `{value, enforced_by}` | exceptions already applied. Obey `value` whoever enforces it | no | `{public_ip = {value = "denied", enforced_by = "cloud"}, ...}` |

### Settings and outputs

- A setting the app spec leaves out is not passed. So every setting not in `required` needs a
  variable `default`. A `default` in the schema is documentation only.
- Locked values arrive like any other setting.
- **A wired setting** (`{from: "<use>.<output>"}`) takes another item's output. Its value is not
  known when the spec is checked, so any rule about it must also be a variable `validation` in the
  module. Any setting can be wired unless locked, so give every rule a `validation`. Only a whole setting
  can be wired, not one entry of a list.
- aws: a role that an app can name must not start with `factory`.
- Every name in `outputs` must be an output of the module. Never output a secret.
- aws: every IAM role an item creates carries the permissions boundary
  `factory-permissions-boundary`, or the creation is refused.
- `kubernetes-service` stops at the cloud side: the cluster, the workload identity and its binding
  to the namespace and service account named by the settings `namespace` and `service_account`.
  Objects inside the cluster are the app's job. The factory's pipeline has no way in: a runner of the
  team's own, on the company network, does that, with an identity named in `deployers`.

## `item.yaml`

### Folders and tags

- Folder: `<cloud>/<modules|solutions|blueprints>/<name>/`, holding `item.yaml` and the Terraform.
- Release: git tag `<cloud>/<name>/v<version>`, with the same version in `item.yaml`. The factory
  reads the item as tagged, never the working copy.
- `<name>`: lower-case letters, digits and hyphens, starting with a letter, not ending in a hyphen.
- A name is in one tier folder only.

The defaults approve these at version `0.1.0` from the source `public`, for each cloud, but
`azure/boundary` at `0.1.1` and `gcp/boundary` at `0.1.1`. An item's version is its own, not the
factory's:

| Folder | Items |
|---|---|
| `solutions` | `foundation`, `account`, `boundary` (run by the factory, never offered to teams; no settings) |
| `solutions` | `api-postgres`, `vm-backup`, `kubernetes-service` |
| `blueprints` | `data-landing-zone`, `private-ai-docs` |

### Fields

All are required except `notes`. No others are allowed.

| Field | Type | Example |
|---|---|---|
| `schema` | always `catalog-item/v1` | `catalog-item/v1` |
| `item` | `<cloud>/<name>`, matching the folder | `aws/api-postgres` |
| `tier` | `module`, `solution` or `blueprint`, matching the folder | `solution` |
| `version` | `x.y.z` | `1.2.0` |
| `fits` | one line: when to use it | `A container API with a managed Postgres database` |
| `needs_network` | boolean | `true` |
| `notes` | optional: 1 to 12 different lines of 1 to 300 characters, with no line break and no space at either end; see [Notes](#notes) | `[Read the database password from its secret; it changes every 7 days.]` |
| `uses` | list of `<cloud>/<name>@<version>` | `[aws/postgres@2.1.0]` |
| `outputs` | list of output names | `[url, database_host]` |
| `settings` | JSON Schema of the settings; see below | `{type: object, additionalProperties: false, properties: {}}` |

### Notes

The handoff gives teams each item's `notes`, `[]` when it has none, and the names in its
`outputs`. A team's agent plans from the handoff, which does not carry the item's README.

A good note is a fact a team needs to use the item that is not clear from the settings, such as
how to read a secret or how often it changes. Any tier may have notes, but the handoff carries
only those of the offered items: a blueprint or solution does not pass on the notes of what it
`uses`, so repeat there what a team needs.

Notes are copied into every handoff file, so never put a secret or a private detail in them.

### Tiers and `uses`

- `module` < `solution` < `blueprint`. Teams are offered solutions and blueprints only.
- `uses` names items of the same cloud and a lower tier.
- Call another item by relative path, such as `../../modules/postgres`, never by a URL. You get
  the copy at your own tag, from the company's mirror.
- The version in `uses` is that copy's version. The catalog check rejects any other, so change it
  when you change the version of an item you use.
- Changing `uses` changes the item: give it a new version and tag of its own.

### Setting and output names

`^[a-z][a-z0-9_]*$`. Use the same name on every cloud where the meaning is the same.

### Reserved setting names

`source`, `version`, `providers`, `count`, `for_each`, `depends_on`, `context`, `lifecycle`,
`locals`, `provider`, `ignore_nested_deprecations`

### Keywords allowed at the top of `settings`

`type`, `properties`, `required`, `additionalProperties`, `title`, `description`

The type must be object, with additionalProperties set to false. There are no rules across
settings.

### Keywords allowed in a setting

A keyword in the first four rows needs a matching `type` beside it, in the same schema.

| Needs `type` | Keywords |
|---|---|
| `string` | `minLength`, `maxLength`, `pattern`, `format` |
| `number` or `integer` | `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum` |
| `array` | `items`, `prefixItems`, `minItems`, `maxItems`, `uniqueItems` |
| `object` | `properties`, `required`, `additionalProperties`, `propertyNames`, `minProperties`, `maxProperties` |
| any | `type`, `enum`, `const`, `anyOf`, `allOf`, `oneOf`, `not`, `if`, `then`, `else`, `title`, `description`, `default`, `examples` |

- `format`: only `date`.
- `then` and `else` need an `if`.
- `pattern`: `$` only as the last character; no inline flags such as `(?i)`; no `\d`, `\w`, `\s`
  or `\b`.
- No `$ref`, `$defs`, `$id` or anchors. Write each setting out in full.
- Settings schemas are copied into every handoff file, so put nothing private in them.
