# cloud-factory

An open-source, opinionated cloud factory for Azure, AWS and GCP. A company describes its
organization in reviewed specs. The factory checks them and writes the Terraform root files and
handoff files that build the organization and tell each team where and how it may build.

**Status: early work, not proven in a live org.** It holds the cloud-independent core (spec
formats, defaults, checks, the handoff file, Terraform root files and the interview) and the
pipelines that run it. It is tested offline only. The [catalog](https://github.com/randy-schneiderman/cloud-factory-catalog) holds the
Terraform it runs. Its tests run the files written here through Terraform, with simulated clouds. Nothing
has run against a real cloud.

Licensed under [Apache 2.0](LICENSE).

## The pipelines

A merged pull request builds or changes the organization and its boundaries, sends each handoff to
its team, and deploys the team's app. [The setup guide](docs/pipelines.md) takes a platform team
from nothing to a first merge. Nothing in it has run at GitHub or against a cloud.

The pipelines work on GitHub.com only, take at most 250 boundaries a run, and let every team read
the company's repository.

## Not built yet

These come in later plans:

- renaming or removing a place, and retiring a boundary
- deploying an app that must reach a private address
- a proof in real test organizations. Each cloud's folder in the catalog lists what it must show
- example app specs and the guide for app agents

## The four levels

| Level | Azure | AWS | GCP |
|---|---|---|---|
| 1. Identity: how people sign in | Entra ID | IAM Identity Center | Cloud Identity |
| 2. Company-wide policy and billing | Root management group, billing account | Organization root, management account | Organization, billing account |
| 3. Inherited rules, by environment or business unit | Management groups | OUs | Folders |
| 4. The boundary a team gets, one per app and environment | Subscription | Account | Project |

## The repos

| Repo | Holds | Owner |
|---|---|---|
| Factory (this one) | spec formats, interview, defaults, checks | open-source project |
| Catalog | modules, solutions, blueprints | open-source project |
| Company | company spec and boundary requests in a folder for each cloud, published handoffs on the branch `factory-published`, optional private catalog | the company's platform team |
| Team | app spec and a copy of its handoff file | the app team |

A company runs its own mirror of the factory and the catalog, at a release it chose.

More in [the design](docs/superpowers/specs/2026-12-22-cloud-factory-design.md).

## First-time setup

A person does this once, before the first run:

- the factory's own two identities, one that only reads and one that applies
- the storage for the factory's own state, and for central audit logs
- the groups, the identity service and, where needed, the shared networks
- your mirrors of the factory and the catalog

- the GitHub apps, environments and rulesets of [the setup guide](docs/pipelines.md)

The full lists are in [the contracts](docs/contracts.md#first-time-setup) and
[the interview guide](interview/README.md#first-time-setup).

## The commands

The pipelines run these for you. This is how to do it by hand, for a try or to look at a result.

The factory needs Python 3.11 or later with PyYAML and jsonschema, and git. This installs the
two packages (installation has not been tested here):

```sh
python3 -m pip install "PyYAML>=6,<7" "jsonschema>=4.20,<5"
```

Installing the factory itself as a package, also not tested here, would give these commands the
short name `cloud-factory`. The form below runs them from a copy of this repository without that.

Every command prints its result on stdout. Problems go to stderr, one per line, and then nothing
is printed on stdout. Lines that start with `note:` reject nothing. The exit status is 0 on
success, 1 when something is rejected and 2 on wrong usage.

A command that fails leaves the file you redirected to empty. So a file that is read again is
written under a new name first, and `&&` moves it into place only after success. The roots are
written directly, because Terraform refuses an empty `main.tf.json`.

The walk below is for a company on aws. It was run against a stand-in catalog made for the
purpose. The pipelines read the company's files in a folder for each cloud, such as `company/aws/`.
Put three checkouts side by side:

```text
cloud-factory/   your mirror of this repository
catalog/         your mirror of the catalog
company/         the company's repository
  aws/           company.yaml and requests/
```

Run everything in the cloud's folder, `company/aws/`:

```sh
export PYTHONPATH=../../cloud-factory/src
```

### 1. Describe the company

Run `detect` first, for every organization, new or not. It reads the organization and prints
suggested answers, with its warnings, findings and the steps to do by hand as comments above them:

```sh
python3 -m cloud_factory.cli detect aws > detected.new.yaml && mv detected.new.yaml detected.yaml   # or azure, gcp
```

It uses that cloud's command line (`aws`, `az` or `gcloud`), which must be installed and signed
in, and runs only the reading commands listed for the cloud. It changes no setting; on aws,
listing landing zones may give an existing one an identifier; on azure, it refreshes the CLI's
own stored subscription list. The detectors are written from the CLIs' documentation, not proven
live.

Confirm every suggestion. Then copy `detected.yaml` to `answers.yaml`, keep only the answers you
agree with and add the rest. Do not commit `detected.yaml`: it holds account IDs and names. When
`company.yaml` already exists, leave `starting_point`, `root_id` and `parent_id` as they are,
whatever `detect` suggests: after the factory has built, it sees what the factory made.

A coding agent asks the questions in [the interview guide](interview/README.md) and writes the
answers to `answers.yaml`. A short one, with made-up values:

```yaml
cloud: aws
company: acme
root_id: r-ab12
billing_id: "111122223333"
account_email: aws+{boundary}@acme.com
factory_repo: acme/cloud-factory
state_bucket: acme-factory-tfstate
state_prefix: factory/            # "" for the top of the bucket
state_region: us-east-1
groups:
  platform-team: 906790d2-0000-0000-0000-000000000001
  team-orders: 906790d2-0000-0000-0000-000000000002
platform_group: platform-team
audit_log_destination: arn:aws:s3:::acme-audit-logs
allowed_regions: [us-east-1]
catalog_sources:
  - { name: public, url: "https://github.com/acme/cloud-factory-catalog.git" }
discuss: "#platform-help"
work_items_system: jira
work_items_project: PLAT
work_items_template: https://example.com/work-item.md
```

```sh
python3 -m cloud_factory.cli interview answers.yaml > company.new.yaml && mv company.new.yaml company.yaml
python3 -m cloud_factory.cli company company.yaml
```

`company` shows the effective settings: the defaults with your differences. To change a spec,
answer only what changes, here in `changes.yaml` (such as `discuss: "#cloud-help"`):

```sh
python3 -m cloud_factory.cli interview changes.yaml --existing company.yaml > company.new.yaml && mv company.new.yaml company.yaml
```

`--summary` prints what the spec changes, for the people who approve it, instead of the spec.
`--questions PATH` asks other questions than the factory's own.

### 2. Check the requests

A team asks for boundaries in a request file, one per app, kept in one folder:

```sh
mkdir -p requests
```

Such as `requests/orders.yaml` ([schema](src/cloud_factory/data/schemas/request.v1.json)):

```yaml
schema: request/v1
app: orders
owner_group: team-orders          # a name from iam.groups in the company spec
team_repo: acme/orders
team_repo_ids: { owner: "1234567", repository: "7654321" }   # GitHub's numeric IDs
cost_center: "1234"
region: us-east-1
environments:                     # one boundary each
  dev: { place: workloads/nonprod }
  prod: { place: workloads/prod }
```

```sh
python3 -m cloud_factory.cli requests company.yaml requests/orders.yaml
```

Give **every** request of the company at once. `requests` is the command that checks them
together, for example that no two make the same boundary ID. `account`, `boundary` and `handoff`
look only at the one request they are given. An exception for a boundary that none of the given
requests makes gets a `note:`.

It prints each boundary's ID, such as `acme-orders-dev`. From here on, the files and folders of
one boundary carry its ID, so that no two boundaries share one.

### 3. Build the organization and a boundary

Every command from here on reads approved items from a catalog. The
[public one](https://github.com/randy-schneiderman/cloud-factory-catalog) has them all. **None of it is
proven in a real cloud yet**, so use a test organization. You need:

- a git repository listed in `catalog.sources`, and a checkout of it
- in it, every item of `catalog.approved` in the effective settings: its
  `<cloud>/<tier folder>/<name>/item.yaml`, committed and tagged `<cloud>/<name>/v<version>`
  (see [`item.yaml`](docs/contracts.md#itemyaml)). The factory needs `foundation`, `account` and
  `boundary`; you can set an example item you do not have to `false`
- the Terraform of each item beside its `item.yaml`, to apply the roots

Each step writes a Terraform root. A pipeline applies it, then saves what
`terraform output -json` prints in that root: the next step reads that file. Terraform loads every
configuration file in the folder it runs in, so each root gets a folder of its own that holds
nothing else.

```sh
mkdir -p roots/foundation roots/account/acme-orders-dev roots/boundary/acme-orders-dev handoffs
python3 -m cloud_factory.cli foundation company.yaml --catalog public=../../catalog > roots/foundation/main.tf.json
```

After applying it, with its outputs in `places.json`:

```sh
python3 -m cloud_factory.cli account company.yaml requests/orders.yaml --env dev --places places.json --catalog public=../../catalog > roots/account/acme-orders-dev/main.tf.json
```

After applying that, with its outputs in `acme-orders-dev.account.json`:

```sh
python3 -m cloud_factory.cli boundary company.yaml requests/orders.yaml --env dev --account acme-orders-dev.account.json --catalog public=../../catalog > roots/boundary/acme-orders-dev/main.tf.json
```

After applying that, with its outputs in `acme-orders-dev.boundary.json`:

```sh
python3 -m cloud_factory.cli handoff company.yaml requests/orders.yaml --env dev --account acme-orders-dev.account.json --outputs acme-orders-dev.boundary.json --catalog public=../../catalog > handoffs/acme-orders-dev.new.yaml && mv handoffs/acme-orders-dev.new.yaml handoffs/acme-orders-dev.yaml
```

The handoff is published to the team's repository. It holds no secrets, and an output marked
sensitive is refused. So are the outputs of another boundary.

- `--catalog NAME=PATH` gives a git checkout of the source `NAME` in `catalog.sources`. Repeat it
  for each source that has approved items.
- Exceptions to guardrails are judged by today's date in UTC. `requests`, `account`, `boundary`,
  `handoff` and `app` take `--today YYYY-MM-DD` to set another.
- A policy's `file` is read relative to the folder of the company spec and must stay inside it.

### When an exception ends or trust changes

Run `account`, `boundary` and `handoff` again for the boundary, apply the two roots and publish
the handoff, whenever an exception for it is added, changed or removed or expires, or
`iam.trusted` changes for its team. The pipelines do this, the nightly run included. By hand, an
expired exception stays in force in the cloud until you do. Meanwhile `app` refuses every
app of that boundary, because the published handoff no longer matches the company spec.

### 4. Check an app and write its root

The team keeps its copy of the handoff beside its app spec, which names it. Here both are in
`app/acme-orders-dev/`:

```sh
mkdir -p app/acme-orders-dev roots/app
cp handoffs/acme-orders-dev.yaml app/acme-orders-dev/acme-orders-dev.yaml
```

The app spec, `app/acme-orders-dev/app.yaml` ([schema](src/cloud_factory/data/schemas/app.v1.json)):

```yaml
schema: app/v1
boundary: ./acme-orders-dev.yaml
use:
  - blueprint: aws/data-landing-zone    # an item the handoff offers
    settings: { name: orders-data }     # the handoff lists the settings an item takes
```

```sh
mkdir roots/app/acme-orders-dev && python3 -m cloud_factory.cli app app/acme-orders-dev/app.yaml --published handoffs/acme-orders-dev.yaml --company company.yaml --catalog public=../../catalog > roots/app/acme-orders-dev/main.tf.json
```

**The root goes into a new, empty folder, never into the team's.** Terraform also loads every other
`.tf`, `.tf.json` and override file in the folder, so in the team's folder a team could add
Terraform of its own. `mkdir` fails if the folder is already there: remove it before the next run.

**`--published` and `--company` must come from the company's repository, from its protected main
branch, never the team's.** Every decision is taken from them. The team's copy of the handoff is
only compared with the published one.

### Check a catalog

```sh
python3 -m cloud_factory.cli catalog ../../catalog
```

## Working on the factory

Run the tests from this folder:

```sh
python3 -m pytest
```
