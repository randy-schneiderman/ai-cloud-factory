# Cloud factory: design

Status: draft for approval, 2026-12-22

Items marked **[call]** were settled by the author of this document, not by the owner. Everything else was stated or agreed by the owner.

## 1. Intent

An open-source, opinionated cloud factory for Azure, AWS and GCP. A company describes its organization in reviewed specs. The factory sets up the hierarchy and hands each team a ready-to-use subscription, account or project, plus the information the team's own agent needs to build in it.

**Why:** each provider's landing zone carries the provider's opinions, and every company ends up changing it to make it their own. This one carries an experienced practitioner's opinion, applied consistently across all three clouds, and is built to be adapted without a fork.

"Software factory" here means people write and review specs, and automation does the building.

**Users**
- *Platform team:* runs the interview, owns the company spec, guardrails and catalog, approves requests.
- *Developers and product owners:* request a boundary, then build in it.
- *Their agents:* read the handoff file to get correct parameters.

## 2. Goals, non-goals, anti-goals

**Goals for the first version**
- A company can go from interview to a working hierarchy on any one of the three clouds.
- A team can go from a short request to a boundary with a state bucket, a deploy identity and a handoff file.
- An agent given only the handoff file and the catalog can deploy an example without asking for parameters.
- A company can take a new factory release without merging a fork.

**Non-goals for the first version**
- Designing or creating networks. The company owns the network (section 6.3).
- Importing or changing a company's existing accounts.
- A cloud-neutral Kubernetes spec (see section 11).
- A web portal.

**Anti-goals: these would make it a failure even if it works**
- Companies have to fork it to use it.
- An agent holds org-wide rights, or writes the Terraform that uses them.
- A mistake or compromise in one boundary reaches another.
- The handoff file is incomplete, so the next agent guesses.

## 3. Constraints

- **No ClickOps. This is a foundational principle.** People have read-only console access in every boundary, and every change goes through a spec and the pipeline. There is no emergency write access; urgent fixes use the same pipeline. The only planned exception is time-limited sandboxes, a later feature (section 11).
- A few first-time setup steps may exist only in a provider's console. The interview uses the CLI wherever it can and lists any such steps explicitly. **[call]**
- Terraform or the provider's native CLI only. No Bicep, ARM templates or CloudFormation.
- CLI is used only for what must exist before Terraform can run: the first state bucket, the factory's own identity, the central log storage, on AWS the policy types enabled on the organization root and, on GCP, a few APIs enabled in the project the factory's identity runs from. Everything else is Terraform. **[call]**
- No stored cloud keys. Pipelines use short-lived federated credentials. **[call]**
- The company spec never contains secrets.

## 4. Approaches considered

| Approach | Trade-off |
|---|---|
| **1. Specs drive fixed Terraform modules (picked)** | Predictable and reviewable. Going beyond the available settings needs a new module. |
| 2. A command-line tool generates Terraform | Most flexible, but a full software product to maintain, and companies debug generated code. |
| 3. An agent writes Terraform from each spec | Handles anything, but the same spec can give different code in the place that holds org-wide rights. |

The owner chose 1 and defined the shared catalog in section 7.

One detail: Terraform needs module sources and versions written out in its files. A small script therefore turns a spec into a root file containing *only* provider, backend, module and output blocks. The same spec, date and earlier outputs always give the same file. It never writes resources.

## 5. Structure

### Four levels

| Level | Azure | AWS | GCP |
|---|---|---|---|
| 1. Identity: how teams authenticate | Entra ID | IAM Identity Center | Cloud Identity |
| 2. Company-wide policy, consolidated billing | Root management group, billing account | Organization root, management account | Organization, billing account |
| 3. Policy inheritance, by environment or business unit | Management groups | OUs | Folders |
| 4. Handoff boundary | Subscription | Account | Project |

- IAM and policy drive the shape of level 3. The interview asks where rules, access or billing differ and proposes a tree from the answers.
- If nothing differs, the default tree is `platform`, `workloads/prod`, `workloads/nonprod`. **[call]**
- AWS OUs pass down policies but not access grants. The factory assigns access account by account so the result matches the other two clouds.
- Guardrails apply to each account, subscription or project, so that an exception can cover just one. Only the company's own policies apply to a place in the hierarchy.
- Level 4 is always one whole subscription, account or project per app and environment. Azure teams create their own resource groups inside it.

### Starting points

- **New org:** the identity service and its groups must already exist here too. The factory sets up the rest.
- **Existing org:** the factory builds its tree under a new branch. It reads identity, root policy and billing settings but does not change them, never touches existing accounts, and applies its guardrails only to the accounts it makes or is given. The interview reports existing settings that conflict with the defaults.

The interview detects which applies. Everything below the starting point is identical.

### Supported setups in the first version **[call]**

- **Identity:** people may sign in through another provider, such as Okta, as long as it is already connected to the cloud's own identity service. The factory works with the groups it finds there and does not set up that connection.
- **Azure billing:** subscriptions are created automatically where the billing agreement allows it (Enterprise Agreement or Microsoft Customer Agreement). Otherwise a person supplies an empty subscription and the factory does the rest.
- **AWS Control Tower:** the interview detects it. The factory builds only in a branch Control Tower does not govern, and stops with an explanation if there isn't one.

### Repos

| Repo | Holds | Owner |
|---|---|---|
| Factory | Spec schemas, interview, defaults, scripts, pipeline | Open-source project |
| Catalog | Modules, solutions, blueprints | Open-source project |
| Company | Company spec, boundary requests, optional private catalog | The company's platform team |
| Team | App spec, handoff file | The app team |

**Which copy runs [call]:** a company runs its own exact mirror of the factory and catalog, at a release it has chosen. Deploy identities trust the pipeline in that mirror, not the public repos, so a compromise upstream cannot reach adopters directly. A mirror is updated by moving to a newer release and is never edited, so it is not a fork.

## 6. The flow

### 6.1 Interview

Plain instruction files that any coding agent can follow. **[call]** It:
1. Lists what a person must do by hand first (tenant or org exists, billing rights, identity service enabled) and checks each with read-only access.
2. Detects a new or existing org.
3. Asks about identity, billing, where rules differ, IAM, policies, security, naming, tags and regions. Every question shows the default.
4. Writes the company spec and a plain summary for review.

It changes nothing in the cloud. Running it again edits the existing spec.

### 6.2 Company spec

There is one company spec per cloud, and a spec never changes cloud. A company on two clouds keeps two. A spec records only differences from the versioned defaults, and pins the factory version. A script combines defaults and differences, validates the result against the schema and shows the effective settings. Unknown settings are an error.

Flexible areas: IAM roles and group mapping, policies, security, naming, tags, regions, hierarchy, approved catalog items, private catalog.

**Default guardrails [call]:** allowed regions only; no public IPs; no public storage; encryption at rest; no long-lived identity keys; audit logs sent to central storage that the company creates and names; required tags (app, owner, environment, cost center). A company can change any of these in its spec.

**How guardrails are enforced [call]:** by the cloud itself wherever it can. Where a cloud has no native control (required tags are uneven across the three), the pipeline check enforces the rule instead. The handoff says which applies to each guardrail.

Exceptions to a guardrail are granted only by the platform team, in the company spec, for named boundaries, with a reason and an expiry date.

### 6.3 Boundary request

A pull request to the company repo: app name, owner, team repo and its numeric IDs (`team_repo_ids`), environments, cost center, region, place in the tree and, on Azure, the ID of a subscription a person supplies (`existing_id`). Checks validate it and show the Terraform plan. The platform team approves. Each boundary has two roots, `account` to create it and `boundary` to fill it, each applied separately with its own state.

Each boundary gets:
- a storage bucket for the team's Terraform state (versioned, encrypted, private)
- a deploy identity that works only in that boundary
- read-only access for the team's group
- a connection to the company's network, where the request names one
- guardrails and tags

An app with dev and prod gets two boundaries, and dev's identity cannot touch prod.

**Network:** the company owns it. The interview records which networks exist for each environment and region, a request names one, and the factory grants the boundary use of it. Neither the factory nor the catalog creates networks. Catalog items declare whether they need one, and the check rejects an app spec that uses such an item in a boundary without a network. **[call]** Services are reachable only on the company network unless the platform team grants an exception.

On Azure a network lives in the boundary's own subscription, so it takes two steps: request the boundary without a network, then let the network team add one, record it and name it in the request.

The factory's own state is kept in storage made during first-time setup, never in the team's bucket. Removing a request never destroys a boundary; retiring one is a separate, explicitly approved action. **[call]**

### 6.4 Handoff

The factory opens a pull request in the team's repo with one handoff file per environment. The format has a published, versioned schema. It contains no secrets.

```yaml
schema: handoff/v1
boundary:   { cloud: gcp, id: acme-orders-dev, cloud_id: acme-orders-dev, app: orders, env: dev, region: us-east1 }
state:      { bucket: acme-orders-dev-tfstate, prefix: apps/ }
identity:
  deploy_as: sa-deploy@acme-orders-dev.iam.gserviceaccount.com
  auth: oidc
  provider: projects/123456789012/locations/global/workloadIdentityPools/github/providers/github
guardrails:
  allowed_regions:    { value: [us-east1], enforced_by: cloud }
  public_ip:          { value: denied, enforced_by: cloud }
  public_storage:     { value: denied, enforced_by: cloud }
  identity_keys:      { value: denied, enforced_by: cloud }
  encryption_at_rest: { value: required, enforced_by: cloud }
  audit_logs:         { value: central, enforced_by: cloud }
  required_tags:      { value: [app, owner, environment, cost_center], enforced_by: pipeline }
naming:     { pattern: "acme-orders-dev-{resource}" }
tags:       { app: orders, owner: team-orders, environment: dev, cost_center: "1234" }
network:
  id: projects/acme-net-dev/global/networks/shared
  subnets: [projects/acme-net-dev/regions/us-east1/subnetworks/apps-us-east1]
permissions: { may_combine_solutions: false }
catalog:
  - item: gcp/data-landing-zone
    tier: blueprint
    version: 1.0.0
    fits: Storage and a warehouse for incoming data
    needs_network: true
    notes: []
    outputs: [bucket_name]
    locked: {}
    settings_schema:
      type: object
      additionalProperties: false
      properties: { name: { type: string }, size: { enum: [small, large] } }
  - item: gcp/api-postgres
    tier: solution
    version: 1.2.0
    fits: A container API with a managed Postgres database
    needs_network: true
    notes: ["Read the database password from its secret each time you connect; it changes every 7 days."]
    outputs: [url, database_host]
    locked: { backup_days: 30 }
    settings_schema:
      type: object
      additionalProperties: false
      properties: { size: { enum: [small, large] }, backup_days: { type: integer } }
platform_team:
  discuss: "#platform-help"
  work_items: { system: jira, project: PLAT, template: "https://example.com/work-item.md" }
```

**When the catalog doesn't fit,** the handoff tells the developer and their agent how to start a discussion with the platform team about a custom blueprint, and where to file the work item (Jira, Azure DevOps, GitHub Issues or another system). The agent drafts the item from the template: what is needed, which blueprints were considered, and why they don't fit. It files the item using the developer's own access, or gives them the text to file. The factory holds no tracker credentials. **[call]**

When something it describes changes, the factory opens a new pull request with the updated file. **[call]**

### 6.5 App spec

```yaml
boundary: ./handoff.dev.yaml
use:
  - blueprint: gcp/data-landing-zone
    settings: { name: orders-data, size: small }
```

The app spec does not state a version. The version comes from the approved list, so developers cannot pin a different one. New approved versions arrive as a pull request, so running systems never change by surprise.

## 7. Catalog

1. **Modules:** the smallest reusable parts.
2. **Solutions:** modules combined, such as a VM with backup and snapshots.
3. **Blueprints:** opinionated complete designs, such as an ingest gateway with Kubernetes, accounts, database and backups.

- Each tier builds only on the tiers below it.
- Every item is versioned separately and publishes a schema of its settings.
- Each cloud has its own modules. Setting names match across clouds where the meaning is the same.
- Companies extend it with a private catalog of the same three tiers.
- The factory uses it too: the boundary is itself a solution.

### Who can do what

**Blueprints first.** Developers can use one or more blueprints. They use a solution only when no blueprint fits.

| | Developer | Trusted developer | Platform team |
|---|---|---|---|
| Use one or more approved blueprints | yes | yes | yes |
| Use an approved solution when no blueprint fits | yes | yes | yes |
| Combine solutions into their own design | no | yes | yes |
| Change locked settings or versions | no | no | yes |
| Use raw modules or custom Terraform | no | no | yes |
| Change modules, solutions, blueprints | propose | propose | yes |
| Grant guardrail exceptions | no | no | yes |

- The company spec names trusted developers by group and boundary.
- An app spec that uses a solution must say why no blueprint fits. The reason is visible in review and shows the platform team which blueprints to build next. **[call]**
- If developers need something the catalog lacks, the platform team builds it (see the handoff, section 6.4).

**Making the rules real:** a team that controls its own pipeline could otherwise use its deploy identity to run any Terraform. The deploy identity therefore trusts only the factory's published deployment pipeline, running from that team's repo and environment. That pipeline accepts an app spec, checks it against the handoff and approved catalog, and runs the result. Guardrails enforced by the cloud provider are the backstop.

## 8. First version

**Order:** settle the spec and handoff schemas against all three clouds, then build the three clouds in parallel.

**Examples, on all three clouds (15 builds):**

| # | Example | Tier |
|---|---|---|
| 1 | Serverless container API with managed Postgres | Solution |
| 2 | VM with backups and snapshots | Solution |
| 3 | Kubernetes with a service account to a backend | Solution |
| 4 | Data landing zone: storage and warehouse | Blueprint |
| 5 | Private generative AI app over company documents | Blueprint |

The ingest gateway blueprint follows, reusing 1 and 3.

No test orgs are available today, so the first version has two milestones.

**Milestone 1: built and checked offline.** For each cloud:
1. The interview produces a valid company spec from sample new-org and existing-org answers.
2. All Terraform validates and passes automated tests against simulated providers.
3. The same spec always produces the same root file.
4. Checks reject a changed locked setting or version, an unapproved item, a missing network, and combined solutions from an ordinary developer.
5. An agent with only a sample handoff file and the catalog writes a valid app spec for all five examples, and drafts a good work item when nothing fits.

**Milestone 2: proven live,** when a test org with billing rights and a network exists. For each cloud:
1. Applying twice makes no changes the second time.
2. A request produces dev and prod boundaries, and dev's identity is refused in prod.
3. Each default guardrail blocks a deliberate violation.
4. People cannot make changes in the console.
5. All five examples deploy from the handoff file.

Until milestone 2 passes for a cloud, its release is labeled "not proven in a live org".

## 9. The factory's own identity

It has the largest blast radius in the design.
- Separate identities for planning (read-only) and applying.
- Applying works only from the protected main branch of the company repo, after platform approval.
- Rights are limited to the factory's branch where the cloud allows it. AWS creates accounts at organization level, so that right cannot be limited to a branch.
- Agents never hold it.

## 10. Left to the builder

- **[call]** GitHub and GitHub Actions first, with logic in scripts so other systems can be added.
- **[call]** Python for the scripts, JSON Schema for the schemas, Apache 2.0 license.
- Provider services inside each example, module boundaries, test tooling, directory layout, exact setting names.

## 11. Saved for later

- Sandboxes created and destroyed on demand, with a time limit. The only place console changes are allowed.
- One Kubernetes spec that deploys to AKS, EKS or GKE, for multi-cloud companies.
- Importing existing accounts into the factory.
- Azure resource groups as a smaller boundary.
- Ingest gateway blueprint (next after the first version).

## 12. Changed while building the core

The owner approved the earlier text. These statements changed since, each for the reason given.

- **Section 3:** the CLI also creates the central log storage and, on AWS, enables the policy types, because both must exist before the first run.
- **Section 3:** on GCP the CLI also enables a few APIs in the project the factory's identity runs from, because they must be on before the first run.
- **Section 4:** roots also hold `output` blocks, because the next step reads them.
- **Section 4:** the same file needs the same date and earlier outputs too, because exceptions expire and later roots use what earlier ones return.
- **Section 5:** the identity service and its groups must already exist, also in a new org, because the factory only refers to groups and does not create them.
- **Section 5:** guardrails apply to each account and only the company's own policies to a place, because an exception for one boundary cannot undo a rule inherited from above.
- **Section 6.2:** central audit logs go to storage the company creates and names, because it must exist before the first boundary logs to it.
- **Section 6.2:** there is one company spec per cloud, which never changes cloud, because defaults, IDs and catalog items differ per cloud and existing boundaries depend on them. This holds for the catalog list in section 7 too.
- **Section 6.3:** requests also hold a region, because every boundary has one.
- **Section 6.3:** requests also hold `team_repo_ids`, so that someone who re-creates a deleted repository's name does not get its access.
- **Section 6.3:** requests also hold `existing_id` on Azure, for a subscription that cannot be created automatically.
- **Section 6.3:** each boundary has two roots with a state each, because Terraform cannot sign in to an account in the run that creates it.
- **Section 6.3:** Azure networks take two steps and live in the subscription, because a VM's network interface must be in the same subscription as its network.
- **Section 6.3:** the factory's state is in storage made during first-time setup, because it must exist before there is any boundary.
- **Section 6.4:** the sample handoff now matches `handoff.v1.json`, because the format was settled after the sample was written.
- **Section 6.4:** each offered item also has `notes` and `outputs`, because a team's agent plans from the handoff and could not otherwise know how to use an item or what it gives back.

## 13. Pipelines

Decided by the owner on 2026-12-24, before planning the pipelines:

- **Approval:** an approved merge to the company repo's main branch is the approval. A run stops for a second approved pull request when a Terraform plan would delete or replace anything.
- **Expired exceptions:** the platform team is warned 14 days ahead. After the expiry date the nightly run puts the guardrail back.
- **Deploying to prod:** the team decides, by merging. The factory's checks come first. The platform team does not approve deploys.
- **Later release:** renaming or removing a place in the hierarchy, and retiring a boundary.

These replace what sections 6.3 and 9 say about the same: `boundary` is not planned in a pull request, because on AWS that plan signs in as the account's administrator. How it is built is in [the plan](../plans/2026-12-24-pipelines.md).
