# The company interview

Instructions for a coding agent, of any make, helping a company's platform team write its
**company spec**. The company cannot use the factory until that file exists.

The questions are in [questions.yaml](../src/cloud_factory/data/questions.yaml). `company_from_answers` turns the answers
into a spec that holds only what differs from the factory's defaults.

## Rules

- **Change nothing in the cloud.** Only read. What has to be created, a person creates.
- **Ask one question at a time, and show its default.** When a question has none, say so.
- **Propose the hierarchy.** Work it out from where rules, access and billing differ, explain why,
  and let the person change it.
- **Prefer the command line for first-time setup, and list every step that only the console can
  do.**
- **Never accept a secret**: no password, key, token or connection string, in any answer. If one
  is offered, do not write it down anywhere, tell the person, and ask them to revoke it if it
  reached this conversation.
- **Finish by showing the summary and opening a pull request.**

## Before the questions

The company's repository has a folder for each cloud, such as `aws/`, which holds that cloud's
`company.yaml`, requests and policy files. Run every command in this guide there.

Run `detect` first, for every organization, new or not, with the cloud's command line signed in,
with the real path of the factory's folder:

```sh
export PYTHONPATH=../../cloud-factory/src
python3 -m cloud_factory.cli detect aws > detected.new.yaml && mv detected.new.yaml detected.yaml   # or azure, gcp
```

It changes no setting; on aws, listing landing zones may give an existing one an identifier; on
azure, it refreshes the CLI's own stored subscription list. The detectors are written from the
CLIs' documentation, not proven live.

`detected.yaml` is an answers file, with comments above the answers. Show the person the findings,
the steps to do by hand and any warnings (also printed as `note:` lines): a command said something
besides its answer, so what was read may be incomplete. The answers are suggestions: confirm each
one with the person. Then copy `detected.yaml` to `answers.yaml`, keep only the answers they agree
with, and add the others as you ask. `detect` may not suggest every answer, so still go through all
the questions. Do not commit `detected.yaml`: it holds account IDs and names.

**When `company.yaml` already exists, `starting_point`, `root_id` and `parent_id` stay as they
are, whatever `detect` suggests**: leave them out of `answers.yaml`. After the factory has built,
`detect` sees the factory's own OUs, folders or management groups and says `existing`, and
changing these settings would move where the factory builds, away from what it already made.

Then check with read-only access, and tell the person what is missing:

- The tenant or organization exists.
- They have rights over billing.
- The cloud's identity service is on (Entra ID, IAM Identity Center or Cloud Identity). Another
  sign-in provider such as Okta must already be connected to it; the factory does not do that.
- Whether this is a new organization or an existing one (`starting_point`).

In an existing organization, also tell them which existing settings conflict with the defaults.
The factory reads identity, root policy and billing settings and does not change them.

- **AWS Control Tower:** the factory builds only in a branch Control Tower does not govern. If
  there is none, stop and explain.
- **Azure billing:** subscriptions are created automatically only under an Enterprise Agreement or
  a Microsoft Customer Agreement. Otherwise a person supplies an empty subscription with each
  request (`existing_id`).

## Asking

Go through `questions` in `questions.yaml` in order.

| Field | Use |
|---|---|
| `id` | the name to file the answer under |
| `ask` | the question |
| `why` | what to say when asked why it matters |
| `writes` | the setting of the company spec it becomes |
| `only_if` | ask only when each of these settings has this value, after your earlier answers, the existing spec and the defaults. An answer to a question that does not apply is rejected |

Keep the answers in a YAML file, one `id: value` line each. Leave a question out to keep the
default. Value formats for each cloud are in [the contracts](../docs/contracts.md#formats-per-cloud).

The defaults for a cloud (`aws` here) are printed by this, run from the factory's folder:

```sh
PYTHONPATH=src python3 -c 'from cloud_factory.company import load_defaults
from cloud_factory.documents import dump_yaml
print(dump_yaml(load_defaults("aws")))'
```

The factory needs Python 3.11 or later with PyYAML and jsonschema.

## Writing the spec

Run these in the cloud's folder of the company's repository, where `answers.yaml` holds the answers and `company.yaml`
is the company spec; use the real paths of both, and of the factory's folder.

```sh
export PYTHONPATH=../../cloud-factory/src
python3 -m cloud_factory.cli interview answers.yaml --summary
python3 -m cloud_factory.cli interview answers.yaml > company.new.yaml && mv company.new.yaml company.yaml
```

**If `company.yaml` already exists, add `--existing company.yaml` to both**, or the new file holds
only what these answers say:

```sh
python3 -m cloud_factory.cli interview answers.yaml --existing company.yaml --summary
python3 -m cloud_factory.cli interview answers.yaml --existing company.yaml > company.new.yaml && mv company.new.yaml company.yaml
```

The first command shows the summary for the person and writes nothing. The second writes the spec.
Keep the new file and the `mv`: redirecting onto `company.yaml` itself would empty it before it is
read. If a command fails, it lists every problem it found. Ask the person about them, correct the
answers and run it again.

**Running the interview again** keeps `starting_point`, `root_id` and `parent_id`, whatever
`detect` now suggests (see [Before the questions](#before-the-questions)). It edits the existing
spec: an answered question replaces that setting as a whole, so give the complete list or map. An
unanswered one stays as it is. An answer equal to the default removes the setting from the file.
Comments in the old file are not kept.

- **To remove a setting**, answer `null`, such as `state_resource_group: null`. The default then
  applies again, if there is one; if the setting is required, it is reported as missing. An answer
  with nothing after the colon is `null` too, so leave the line out to keep a setting.
- A setting that no longer applies is removed by itself, such as `org.parent_id` when
  `starting_point` changes to `new`.
- **A spec's cloud never changes**, because existing boundaries depend on it. A company with two
  clouds keeps one spec per cloud, each in its own folder, with its own interview.
- `factory_version` is kept as it is; upgrading to a newer factory is a separate step.

## Finishing

1. Show the person the summary and ask whether it is right. If not, correct the answers and run
   the commands again.
2. Commit `<cloud>/company.yaml`, and any policy files it names, on a new branch of the company's
   repository. Do not commit the answers file or `detected.yaml`.
3. Open a pull request with the summary as its description.
4. Give the person the first-time setup list below and
   [the pipelines' setup guide](../docs/pipelines.md).

## First-time setup

A person does this once, before the first run, for both starting points. Check what already exists
with read-only access and list the rest. Details are in
[the contracts](../docs/contracts.md#first-time-setup). Give commands only if you have checked
them against the cloud's current documentation, and mark any you could not try as **untested**.

| What must exist | Cloud | Details |
|---|---|---|
| The factory's own identities, one that only reads and one that applies, created with the command line | all | [The factory's identity](../docs/contracts.md#the-factorys-identity) |
| The storage for the factory's own state, as named in `factory_state`, with old and deleted state recoverable | all | [State recovery](../docs/contracts.md#state-recovery) |
| The storage behind `org.audit_log_destination`, when audit logs are central (for the company or for any exception) | all | [Audit logs](../docs/contracts.md#audit-logs) |
| A bucket policy on it that lets CloudTrail write from the organization's accounts | aws | [Audit logs](../docs/contracts.md#audit-logs) |
| The `SERVICE_CONTROL_POLICY` and `S3_POLICY` policy types, which the factory attaches, enabled on the organization root | aws | [First-time setup](../docs/contracts.md#first-time-setup) |
| The `orgpolicy`, `cloudbilling`, `cloudresourcemanager`, `serviceusage`, `iam`, `logging`, `sts`, `iamcredentials`, `storage`, `compute` and `workloadidentity` APIs, enabled in the project the factory's identity runs from | gcp | [First-time setup](../docs/contracts.md#first-time-setup) |
| IAM Identity Center, with its home region equal to `factory_state.region` | aws | [Access](../docs/contracts.md#access) |
| The subnets of each network shared with the organization or OU | aws | [Network](../docs/contracts.md#network) |
| A Shared VPC host project for each network | gcp | [Network](../docs/contracts.md#network) |
| The groups listed in `iam.groups` | all | [Access](../docs/contracts.md#access) |
| Your mirrors of the factory and the catalog | all | [Setup guide](../docs/pipelines.md#1-mirrors-and-the-companys-repo) |
| The GitHub apps, the branch `factory-published`, the environments and the rulesets | all | [Setup guide](../docs/pipelines.md) |

Turning on the identity service is likely to need the console. Say so for each step where you find
no command.

### A network on azure takes two steps

An azure network must be inside the boundary's own subscription. So, for a boundary that needs
one:

1. Request the boundary without a network.
2. Let the network team add a network to the new subscription, run the interview again to record
   it under `networks`, then name it in the request.

For container items the network team also provides a subnet delegated to
`Microsoft.App/environments`. For every item with a private endpoint it provides private DNS
zones.

See [Network](../docs/contracts.md#network).
