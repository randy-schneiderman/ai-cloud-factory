# Contracts for cloud modules

What the `foundation`, `account` and `boundary` items and every catalog item receive, and what
they must return. It applies to `azure`, `aws` and `gcp` alike.

## Items

| Item | Inputs | Outputs |
|---|---|---|
| `<cloud>/foundation` | `company, starting_point, org, hierarchy, iam, guardrails, exceptions, policies, networks, mirror, tags` | `place_ids` |
| `<cloud>/account` | `boundary` (`id, app, env, region, place, place_id, existing_id`), `owner_group, org, guardrails, tags, network` | `cloud_id, admin_role` |
| `<cloud>/boundary` | `boundary` (`id, app, env, region, place, cloud_id`), `team_repo, deploy_workflow, guardrails, tags, network, state_bucket` | `state, deploy_identity, enforced_by` |
| Any solution or blueprint | `context` (`boundary, naming, tags, network, guardrails`), plus its own settings | what its `item.yaml` lists in `outputs` |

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

- One provider is configured: `azurerm`, `aws` or `google`.
- A module declares `required_providers` with its version limits. The root sets none.
- A module has no `provider` or `backend` block.
- aws and gcp apply the tags through `default_tags` and `default_labels`. azurerm has no such
  setting, so azure modules set `tags` on each resource.
- gcp labels allow fewer characters than tags do (no capitals, `.` or `@`). The root passes tags
  unchanged.
- The azure and gcp foundation and account roots name no subscription or project. The pipeline's
  environment does.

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
- grants the read access
- protects it
- returns the same ID as `cloud_id`

## Rules

- **People get read-only access.** `account` grants it to `owner_group`. No person gets write
  access.
- **An account is protected from being destroyed.** `account` sets this on the subscription,
  account or project.
- **With `starting_point: existing`, `foundation` creates only below `org.parent_id`.** It reads
  the rest of the organization and changes nothing there.
- **Nothing creates a network.** The company owns it. Modules only use it.
- **Never return a secret**, and nothing beyond the outputs and fields listed here.

## Inputs

### `foundation`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `company` | string | short name, 2 to 12 letters or digits | no | `"acme"` |
| `starting_point` | string | `new` or `existing` | no | `"new"` |
| `org` | object `{root_id, billing_id, parent_id}` | where to build. `parent_id` is left out unless set, and is always set for `existing` | no | `{root_id = "r-ab12", billing_id = "111122223333"}` |
| `hierarchy` | list(string) | every place to create, as paths. `a/b` sits under `a`, listed or not | no | `["platform", "workloads/prod"]` |
| `iam` | object `{platform_group, trusted, extra_access}` | the platform team's group; `trusted`: list of `{group, boundaries}` (name patterns); `extra_access`: list of `{group, role, place}`, `role` being `reader`, `auditor` or `billing_reader` | no | `{platform_group = "platform-team", trusted = [], extra_access = []}` |
| `guardrails` | object | company-wide values, without exceptions. See [Guardrails](#guardrails) | no | `{public_ip = "denied", ...}` |
| `exceptions` | list of `{guardrail, value, boundaries, reason, expires}` | the unexpired ones. `value` is a string or a list, so declare `type = any` | no, may be `[]` | `[{guardrail = "public_ip", value = "allowed", boundaries = ["acme-orders-dev"], reason = "test", expires = "2027-01-31"}]` |
| `policies` | list of `{name, place, document}` | the company's own policies. `document` is the text of the policy's file, not parsed | no, may be `[]` | `[{name = "deny-root", place = "workloads/prod", document = "{\"Version\": \"2012-10-17\"}"}]` |
| `networks` | list of `{name, env, region, id, subnets}` | the company's existing networks | no, may be `[]` | `[{name = "shared-dev", env = "dev", region = "us-east-1", id = "vpc-0abc", subnets = ["subnet-0abc"]}]` |
| `mirror` | object `{factory_repo}` | the company's copy of the factory | no | `{factory_repo = "acme/cloud-factory"}` |
| `tags` | map(string) | company tags | no, may be `{}` | `{managed_by = "cloud-factory"}` |

`foundation` gets the exceptions as a list because a rule it sets above a boundary could
otherwise block what an exception allows. Exempt the boundaries named, by ID. They may not exist
yet.

| Output | Type | Meaning | Example |
|---|---|---|---|
| `place_ids` | map(string) | one entry for every path in `hierarchy`: path to the provider's ID, as `account` of the same cloud expects it | `{"workloads/prod" = "ou-ab12-11111111"}` |

### `account`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `boundary` | object of strings | `id`, `app`, `env`, `region`, `place` (path in `hierarchy`), `place_id` (its ID from `place_ids`), `existing_id` ([supplied subscription](#a-supplied-subscription), else `null`) | only `existing_id` | `{id = "acme-orders-dev", app = "orders", env = "dev", region = "us-east-1", place = "workloads/nonprod", place_id = "ou-ab12-22222222", existing_id = null}` |
| `owner_group` | string | the team's group | no | `"team-orders"` |
| `org` | object | as in `foundation` | no | `{root_id = "r-ab12", billing_id = "111122223333"}` |
| `guardrails` | object | plain values, this boundary's exceptions already applied | no | `{public_ip = "denied", ...}` |
| `tags` | map(string) | company tags plus `app`, `owner`, `environment`, `cost_center` | no | `{app = "orders", owner = "team-orders", ...}` |
| `network` | object `{id, subnets}` | the network the request named. Do here what must be done from outside the boundary, such as sharing it | yes | `{id = "vpc-0abc", subnets = ["subnet-0abc"]}` |

| Output | Type | Meaning | Example |
|---|---|---|---|
| `cloud_id` | string, not empty | subscription ID, account ID or project ID | `"111122223333"` |
| `admin_role` | string or `null` | aws: full ARN of the role the factory assumes to fill the account. azure and gcp: `null` | `"arn:aws:iam::111122223333:role/FactoryAdmin"` |

### `boundary`

| Input | Type | Meaning | Null | Example |
|---|---|---|---|---|
| `boundary` | object of strings | `id`, `app`, `env`, `region`, `place`, `cloud_id` (from `account`) | no | `{id = "acme-orders-dev", ..., cloud_id = "111122223333"}` |
| `team_repo` | string | the team's repository | no | `"acme/orders"` |
| `deploy_workflow` | string | the only workflow the deploy identity trusts | no | `"acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.1.0"` |
| `guardrails` | object | as in `account` | no | `{public_ip = "denied", ...}` |
| `tags` | map(string) | as in `account` | no | `{app = "orders", ...}` |
| `network` | object `{id, subnets}` | the boundary's network. `subnets` may be empty | yes | `{id = "vpc-0abc", subnets = ["subnet-0abc"]}` |
| `state_bucket` | string | name of the team's state bucket (aws, gcp) or storage account (azure) | no | `"acme-orders-dev-tfstate"` |

The boundary gets:

- a bucket or storage account named exactly `state_bucket`: versioned, encrypted, private
- a deploy identity that works only in this boundary and can read, write and lock that state
- use of `network`, when it is not `null`
- the guardrails that apply inside it

#### Deploy identity

It trusts GitHub's OIDC tokens only when all three hold. No stored keys.

| Token claim | Must equal |
|---|---|
| `job_workflow_ref` | the input `deploy_workflow` |
| `repository` | the input `team_repo` |
| `environment` | the boundary's `env` |

#### Where apps keep their state

| Cloud | Object in the team's storage | Lock |
|---|---|---|
| aws | `<prefix>terraform.tfstate` | a `.tflock` object beside it, so the identity must be able to delete |
| azure | blob `<prefix>terraform.tfstate` in container `bucket` of `storage_account` | blob lease. Signs in with Entra ID, not account keys |
| gcp | `<prefix without the last slash>/default.tfstate` (`default.tfstate` if `prefix` is empty) | a lock object beside it |

#### `state`

| Field | aws | azure | gcp |
|---|---|---|---|
| `bucket` | `state_bucket` | name of the container | `state_bucket` |
| `prefix` | required | required | required |
| `region` | required: the bucket's region. The handoff is refused without it | leave out | leave out |
| `storage_account` | leave out | required: `state_bucket` | leave out |
| `resource_group` | leave out | optional: the storage account's group | leave out |

| Field | Format | Example |
|---|---|---|
| `bucket` | `^[a-z0-9][a-z0-9._-]*$` | `"acme-orders-dev-tfstate"` |
| `prefix` | empty, or folder names each ending in `/` | `"apps/"` |
| `region` | lower-case letters, digits, hyphens | `"us-east-1"` |
| `storage_account` | 3 to 24 lower-case letters or digits | `"acmeordersdev6c353f"` |
| `resource_group` | letters, digits, `.`, `_`, `-`, `(`, `)` | `"acme-state"` |

No field may be `null`. Leave it out instead. A `state` that points at any other storage is
rejected.

#### `deploy_identity`

| Field | aws | azure | gcp | Example |
|---|---|---|---|---|
| `deploy_as` | role ARN | client ID of the identity | service account email | `"arn:aws:iam::111122223333:role/deploy"` |
| `auth` | `oidc` | `oidc` | `oidc` | `"oidc"` |
| `tenant_id` | leave out | required: the Entra tenant ID | leave out | `"00000000-0000-0000-0000-000000000000"` |
| `provider` | leave out | leave out | required: full name of the workload identity provider | `"projects/123456789012/locations/global/workloadIdentityPools/github/providers/github"` |

`deploy_as` and `auth` are required everywhere. All values are non-empty strings, never `null`. The handoff
shows this output as `identity`.

#### `enforced_by`

An object naming **every** guardrail, each `"cloud"` (the provider blocks a violation) or
`"pipeline"` (only the pipeline's check does). Say `cloud` only where the provider really does.

Example: `{public_ip = "cloud", required_tags = "pipeline", ...}`

## Guardrails

`account` and `boundary` get plain values. A solution or blueprint gets each as
`{value, enforced_by}`.

| Guardrail | Value | Default |
|---|---|---|
| `allowed_regions` | list(string), at least one | none: the company chooses |
| `public_ip` | `denied` or `allowed` | `denied` |
| `public_storage` | `denied` or `allowed` | `denied` |
| `identity_keys` | `denied` or `allowed` | `denied` |
| `encryption_at_rest` | `required` or `optional` | `required` |
| `audit_logs` | `central` or `local` | `central` |
| `required_tags` | list(string), may be empty | `["app", "owner", "environment", "cost_center"]` |

## Solutions and blueprints

Each gets `context` and its own settings, as variables of the same names. Declare `context` as
`type = any`, or as an object with these fields.

| `context` field | Type | Meaning | Null | Example |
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
  module. Any setting can be wired unless locked, so give every rule a `validation`.
- Every name in `outputs` must be an output of the module. Never output a secret.

## `item.yaml`

### Folders and tags

- Folder: `<cloud>/<modules|solutions|blueprints>/<name>/`, holding `item.yaml` and the Terraform.
- Release: git tag `<cloud>/<name>/v<version>`, with the same version in `item.yaml`. The factory
  reads the item as tagged, never the working copy.
- `<name>`: lower-case letters, digits and hyphens, starting with a letter, not ending in a hyphen.
- A name is in one tier folder only.

The defaults approve these at version `0.1.0` from the source `public`, for each cloud:

| Folder | Items |
|---|---|
| `solutions` | `foundation`, `account`, `boundary` (run by the factory, never offered to teams; no settings) |
| `solutions` | `api-postgres`, `vm-backup`, `kubernetes-service` |
| `blueprints` | `data-landing-zone`, `private-ai-docs` |

### Fields

All are required. No others are allowed.

| Field | Type | Example |
|---|---|---|
| `schema` | always `catalog-item/v1` | `catalog-item/v1` |
| `item` | `<cloud>/<name>`, matching the folder | `aws/api-postgres` |
| `tier` | `module`, `solution` or `blueprint`, matching the folder | `solution` |
| `version` | `x.y.z` | `1.2.0` |
| `fits` | one line: when to use it | `A container API with a managed Postgres database` |
| `needs_network` | boolean | `true` |
| `uses` | list of `<cloud>/<name>@<version>` | `[aws/postgres@2.1.0]` |
| `outputs` | list of output names | `[url, database_host]` |
| `settings` | JSON Schema of the settings; see below | `{type: object, additionalProperties: false, properties: {}}` |

### Tiers and `uses`

- `module` < `solution` < `blueprint`. Teams are offered solutions and blueprints only.
- `uses` names items of the same cloud and a lower tier.
- Call another item by relative path, such as `../../modules/postgres`, never by a URL. You get
  the copy at your own tag, from the company's mirror.
- The version in `uses` is that copy's version. The catalog check rejects any other, so change it
  when you change the version of an item you use.

### Setting and output names

`^[a-z][a-z0-9_]*$`. Use the same name on every cloud where the meaning is the same.

### Reserved setting names

`source`, `version`, `providers`, `count`, `for_each`, `depends_on`, `context`

Terraform also refuses these as variable names, so do not use them either: lifecycle, locals,
provider, ignore_nested_deprecations.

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
