# Setting up the pipelines

For the platform team. It takes you from nothing to a first merge: the company's repo, two
GitHub apps, two cloud identities per cloud, and one workflow file. After that a merged pull
request builds the organization and the boundaries, sends each handoff to its team, and deploys
the team's app.

**Nothing here has run at GitHub or against a real cloud.** The commands in this guide are
untested. Read [What is not proven live](#what-is-not-proven-live) before you start, and use a
test organization.

## What you need

- **GitHub.com.** GitHub Enterprise Server does not work: it lacks the sign-in subject the clouds
  trust.
- **GitHub Team or Enterprise.** The company's repo is private and needs environments and
  rulesets.
- **One GitHub organization** for the mirrors, the company's repo and every team repo.
- Organization owner rights, `gh` signed in, `git`, Python 3.11 or later.
- The command line of your cloud, signed in with rights to create identities.

The commands are written for bash. In zsh, the default shell on macOS, start `bash` first. The
examples use an organization `acme` and aws. Set these once in your shell:

```sh
ORG=acme
CLOUD=aws
FACTORY=cloud-factory
CATALOG=cloud-factory-catalog
COMPANY="$FACTORY-company"
TAG=v0.2.0
```

`CLOUD` is `aws`, `azure` or `gcp`. `FACTORY` and `CATALOG` are the names of your mirrors, and
`TAG` is the factory release you use. The pipelines look for exactly the name in `COMPANY`.

## The order

1. [Make the mirrors and the company's repo](#1-mirrors-and-the-companys-repo).
2. [Make the two GitHub apps](#2-the-two-github-apps).
3. [Protect the branches and tags](#3-protect-the-branches-and-tags).
4. [Make the environments](#4-environments-variables-and-secrets).
5. [Make the two cloud identities](#5-the-two-cloud-identities).
6. [Add the workflow file](#6-the-companys-workflow-file).
7. [Do the first run](#7-the-first-run).

## 1. Mirrors and the company's repo

1. Make your mirrors. Copy the branches and the tags of the public factory and catalog:

   ```sh
   for name in "$FACTORY" "$CATALOG"; do
     gh repo create "$ORG/$name" --private
   done
   git clone --bare <address of the public factory> factory.git
   git -C factory.git push "https://github.com/$ORG/$FACTORY.git" --all
   git -C factory.git push "https://github.com/$ORG/$FACTORY.git" --tags
   ```

   Do the same for the catalog. **Check:** both of these list tags. The factory needs
   `refs/tags/v0.2.0`. The catalog needs `<cloud>/<name>/v<version>` for every approved item
   ([`item.yaml`](contracts.md#itemyaml)).

   ```sh
   git ls-remote --tags "https://github.com/$ORG/$FACTORY.git"
   git ls-remote --tags "https://github.com/$ORG/$CATALOG.git"
   ```

2. Let your repos call the factory's workflows:

   ```sh
   gh api --method PUT "repos/$ORG/$FACTORY/actions/permissions/access" -f access_level=organization
   ```

   **Check:** `gh api "repos/$ORG/$FACTORY/actions/permissions/access"` says `organization`.

3. Make the company's repo, private, with `main` as its default branch and Issues on:

   ```sh
   gh repo create "$ORG/$COMPANY" --private --add-readme
   gh repo clone "$ORG/$COMPANY" company
   ```

   **Check:** `gh repo view "$ORG/$COMPANY" --json defaultBranchRef,hasIssuesEnabled`.

4. Make the branch `factory-published`, where the factory puts handoffs and records. It must exist
   before the first run:

   ```sh
   cd company
   git switch --orphan factory-published
   git commit --allow-empty -m "Start the published records"
   git push origin factory-published
   git switch main
   cd ..
   ```

   **Check:** `gh api "repos/$ORG/$COMPANY/branches/factory-published" --jq .name`.

5. Do the cloud's own [first-time setup](contracts.md#first-time-setup): the factory's state
   bucket, the audit log storage, the groups, and on aws and gcp the policy types and APIs. Each
   cloud's catalog README says what a live test must prove:
   [aws](https://github.com/randy-schneiderman/cloud-factory-catalog/blob/main/aws/README.md),
   [azure](https://github.com/randy-schneiderman/cloud-factory-catalog/blob/main/azure/README.md),
   [gcp](https://github.com/randy-schneiderman/cloud-factory-catalog/blob/main/gcp/README.md).

6. Write the company spec. A coding agent can follow [the interview](../interview/README.md). It
   lives in a folder named for the cloud:

   ```text
   company repo, branch main           company repo, branch factory-published
     .github/workflows/factory.yml       aws/handoffs/<boundary id>.yaml
     aws/company.yaml                    aws/applied/<boundary id>.json
     aws/requests/*.yaml                 aws/attempts/<boundary id>.tf.json
     aws/approvals.yaml
   ```

   In the spec, `factory_version` must be the release in `TAG` without the `v`,
   `mirror.factory_repo` must be `<org>/<factory mirror>` with the same upper and lower case as at
   GitHub, and every `catalog.sources[].url` must be an `https://github.com/...` address. Keep it on
   a branch until [the first run](#7-the-first-run).

## 2. The two GitHub apps

This step is **console only**: GitHub creates apps, installs them and hands out their keys in the
web interface. Go to the organization's settings, then **Developer settings**, then **GitHub
Apps**, then **New GitHub App**. Turn the webhook off.

| App | Installed on | Repository permissions |
|---|---|---|
| reader | factory and catalog mirrors, company repo | Contents: read |
| writer | company repo, team repos | Contents: write, Pull requests: write, Issues: write, Workflows: write, Actions: write |

GitHub adds Metadata: read by itself. If the writer app lacks one of its permissions, GitHub
refuses the whole token and the job fails.

1. Create each app. Install it on **Only select repositories**, as the table says. Add each team
   repo to the writer app when a team gets its first boundary.
2. On each app's page, note the client ID and click **Generate a private key**. Save them as
   `reader.pem` and `writer.pem`. GitHub never gives a secret back, so delete `reader.pem` once
   its secrets are set, and `writer.pem` once it is stored for your last cloud.
3. Give the reader's ID and key to the company repo and every team repo, for example as
   organization secrets. Name them exactly like this:

   ```sh
   gh secret set CLOUD_FACTORY_READER_APP_ID --org "$ORG" --visibility selected \
     --repos "$COMPANY" --body "<reader client ID>"
   gh secret set CLOUD_FACTORY_READER_KEY --org "$ORG" --visibility selected \
     --repos "$COMPANY" < reader.pem
   ```

   **Check:** `gh secret list --org "$ORG"` shows both. Then delete the key: `rm reader.pem`.

   To give one more repo the two secrets later, add it to them. That needs no value, and keeps the
   repos they have. Put the repo's name in place of `orders`:

   ```sh
   REPO_ID=$(gh api "repos/$ORG/orders" --jq .id)
   for name in CLOUD_FACTORY_READER_APP_ID CLOUD_FACTORY_READER_KEY; do
     gh api --method PUT "orgs/$ORG/actions/secrets/$name/repositories/$REPO_ID"
   done
   ```

The writer's key goes in one place only, in [step 4](#4-environments-variables-and-secrets).

**Every team can read the company repo.** Teams' workflows use the reader app, so they can read the
company spec, the requests and the catalog. Keep no secret in any of them.

## 3. Protect the branches and tags

**Give write access to the company repo to the platform team only.** Whoever may write there may
approve a pull request, so with others two of them could change what the whole organization may
do. Check that the organization's base permission does not hand it out:
`gh api "orgs/$ORG" --jq .default_repository_permission` must say `read` or `none`. You need two
people in the platform team, since nobody approves their own change. A team does not open a pull
request from a fork: a fork's run gets no secrets and no sign-in, so its check cannot pass. It
asks the platform team for its request.

1. `main` of the company repo. It needs a pull request with one review, a new push dismisses the
   approval, whoever pushed last may not be the one who approves, and nobody pushes directly. **A
   merge is the approval**, so nobody may skip this:

   ```sh
   gh api --method POST "repos/$ORG/$COMPANY/rulesets" --input - <<'EOF'
   {"name": "main", "target": "branch", "enforcement": "active", "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
    "rules": [
      {"type": "deletion"},
      {"type": "non_fast_forward"},
      {"type": "pull_request", "parameters": {
        "required_approving_review_count": 1, "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": false, "require_last_push_approval": true,
        "required_review_thread_resolution": false}}]}
   EOF
   ```

2. `factory-published`. Only the writer app may push to it. Put the app's ID (a number, on its
   page under **App ID**) in place of `0`:

   ```sh
   gh api --method POST "repos/$ORG/$COMPANY/rulesets" --input - <<'EOF'
   {"name": "factory-published", "target": "branch", "enforcement": "active",
    "bypass_actors": [{"actor_id": 0, "actor_type": "Integration", "bypass_mode": "always"}],
    "conditions": {"ref_name": {"include": ["refs/heads/factory-published"], "exclude": []}},
    "rules": [{"type": "update"}, {"type": "deletion"}, {"type": "non_fast_forward"}]}
   EOF
   ```

3. The release tags of both mirrors. Nobody may move or delete one, since identities trust the
   factory by its tag and Terraform loads the catalog by its tags. Only the organization's owners
   may make one, so that no tag points at code that nobody reviewed. These are two rulesets,
   since a bypass counts for every rule of its ruleset:

   ```sh
   for name in "$FACTORY" "$CATALOG"; do
     gh api --method POST "repos/$ORG/$name/rulesets" --input - <<'EOF'
   {"name": "release tags", "target": "tag", "enforcement": "active", "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
    "rules": [{"type": "update"}, {"type": "deletion"}]}
   EOF
     gh api --method POST "repos/$ORG/$name/rulesets" --input - <<'EOF'
   {"name": "new tags", "target": "tag", "enforcement": "active",
    "bypass_actors": [{"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}],
    "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
    "rules": [{"type": "creation"}]}
   EOF
   done
   ```

**Check:** `gh api "repos/$ORG/$COMPANY/rulesets" --jq '.[].name'` shows both, and the same
for each mirror. Then try
`git push origin main` with a test commit. It must be refused.

## 4. Environments, variables and secrets

The company repo has two environments for each cloud.

| | `factory-plan-<cloud>` | `factory-apply-<cloud>` |
|---|---|---|
| Used by | the check of a pull request | the jobs that apply |
| Cloud identity | planning, which only reads | applying |
| Secrets | none | `WRITER_APP_ID`, `WRITER_KEY` |
| Branches that may use it | all, pull requests included | `main` only |
| Reviewers | none | none: every job names it, so each would wait |

**`factory-apply-<cloud>` must allow the branch `main` only.** Without that, a workflow in a pull
request could name the environment and read the writer's key.

The variables, the same names in both environments, with each identity's own values:

| Variable | aws | azure | gcp |
|---|---|---|---|
| `FACTORY_DEPLOY_AS` | the role's ARN | the identity's client ID | the service account's email |
| `FACTORY_TENANT_ID` | leave out | the Entra tenant ID | leave out |
| `FACTORY_SUBSCRIPTION_ID` | leave out | the subscription of the factory's identity and state | leave out |
| `FACTORY_PROVIDER` | leave out | leave out | `projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<name>` |
| `FACTORY_PROJECT` | leave out | leave out | the project of the factory's identity |

1. Make both environments and limit the apply one to `main`:

   ```sh
   gh api --method PUT "repos/$ORG/$COMPANY/environments/factory-plan-$CLOUD"
   gh api --method PUT "repos/$ORG/$COMPANY/environments/factory-apply-$CLOUD" --input - <<'EOF'
   {"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
   EOF
   gh api --method POST "repos/$ORG/$COMPANY/environments/factory-apply-$CLOUD/deployment-branch-policies" \
     -f name=main -f type=branch
   ```

2. Store the writer's ID and key in the apply environment, and nowhere else:

   ```sh
   gh secret set WRITER_APP_ID --repo "$ORG/$COMPANY" --env "factory-apply-$CLOUD" --body "<writer client ID>"
   gh secret set WRITER_KEY --repo "$ORG/$COMPANY" --env "factory-apply-$CLOUD" < writer.pem
   ```

   For another cloud, do the same with its environment. After the last one, `rm writer.pem`.

3. Set the variables after [step 5](#5-the-two-cloud-identities), once for each environment:

   ```sh
   gh variable set FACTORY_DEPLOY_AS --repo "$ORG/$COMPANY" --env "factory-plan-$CLOUD" --body "<planning identity>"
   gh variable set FACTORY_DEPLOY_AS --repo "$ORG/$COMPANY" --env "factory-apply-$CLOUD" --body "<applying identity>"
   ```

   On azure and gcp, set the other variables of the table the same way.

**Check:** `gh secret list --env "factory-apply-$CLOUD" --repo "$ORG/$COMPANY"` shows the two
writer secrets, and `gh api "repos/$ORG/$COMPANY/environments/factory-apply-$CLOUD/deployment-branch-policies" --jq '.branch_policies[].name'`
shows `main` only.

## 5. The two cloud identities

No cloud key is stored. Each job asks GitHub for a short token, and the cloud trusts one exact
subject (`sub`) in it. You make two identities per cloud:

- **planning**, which only reads. It is used by the check of a pull request.
- **applying**, which changes things. It is used on `main` only.

Agents never hold either. What each may do is in
[What the identity needs](contracts.md#what-the-identity-needs), and in the README of each item in
the catalog.

### The subjects

GitHub must send the company repo's subject in the factory's form. Switch that on:

```sh
gh api --method PUT "repos/$ORG/$COMPANY/actions/oidc/customization/sub" --input - <<'EOF'
{"use_default": false, "include_claim_keys": ["repo", "context", "job_workflow_ref", "runner_environment"], "use_immutable_subject": true}
EOF
```

**Check:** `gh api "repos/$ORG/$COMPANY/actions/oidc/customization/sub"` shows those four keys.

Build your two subjects. The IDs are GitHub's numbers for the organization and the company repo:

```sh
ORG_ID=$(gh api "repos/$ORG/$COMPANY" --jq .owner.id)
COMPANY_ID=$(gh api "repos/$ORG/$COMPANY" --jq .id)
PLAN_SUB="repo:$ORG@$ORG_ID/$COMPANY@${COMPANY_ID}:environment:factory-plan-${CLOUD}:job_workflow_ref:$ORG/$FACTORY/.github/workflows/factory-check.yml@refs/tags/${TAG}:runner_environment:github-hosted"
APPLY_SUB="repo:$ORG@$ORG_ID/$COMPANY@${COMPANY_ID}:environment:factory-apply-${CLOUD}:job_workflow_ref:$ORG/$FACTORY/.github/workflows/factory-apply.yml@refs/tags/${TAG}:runner_environment:github-hosted"
printf '%s\n' "$PLAN_SUB" "$APPLY_SUB"
```

**Check:** compare the two lines that this prints with the table, character by character.

For `acme` with organization ID 1234567 and company repo ID 2345678, on aws, they are:

| Identity | Subject it trusts, exactly |
|---|---|
| planning | `repo:acme@1234567/cloud-factory-company@2345678:environment:factory-plan-aws:job_workflow_ref:acme/cloud-factory/.github/workflows/factory-check.yml@refs/tags/v0.2.0:runner_environment:github-hosted` |
| applying | `repo:acme@1234567/cloud-factory-company@2345678:environment:factory-apply-aws:job_workflow_ref:acme/cloud-factory/.github/workflows/factory-apply.yml@refs/tags/v0.2.0:runner_environment:github-hosted` |

`repo` carries the numeric IDs, `context` is the job's environment, `job_workflow_ref` is the
factory's workflow at its release, and `runner_environment` keeps out runners of your own.

For comparison, the factory gives a team's deploy identity this form itself. You do not make it:

```text
repo:acme@1234567/orders@7654321:environment:dev:job_workflow_ref:acme/cloud-factory/.github/workflows/app-deploy.yml@refs/tags/v0.2.0:runner_environment:github-hosted
```

Use no wildcards. Each trust is for one exact subject.

### aws

Run these in the organization's management account.

1. Make the GitHub sign-in provider, if the account has none:

   ```sh
   aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
     --client-id-list sts.amazonaws.com
   ```

2. Make both roles, each trusting its own subject:

   ```sh
   ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
   trust() {
     cat <<EOF
   {"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
     "Principal": {"Federated": "arn:aws:iam::${ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"},
     "Action": "sts:AssumeRoleWithWebIdentity",
     "Condition": {"StringEquals": {
       "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
       "token.actions.githubusercontent.com:sub": "$1"}}}]}
   EOF
   }
   aws iam create-role --role-name factory-plan --assume-role-policy-document "$(trust "$PLAN_SUB")"
   aws iam create-role --role-name factory-apply --assume-role-policy-document "$(trust "$APPLY_SUB")"
   ```

3. Give the rights. Both need the factory's state bucket. Set `BUCKET` to
   `factory_state.bucket`:

   ```sh
   BUCKET=acme-factory-tfstate
   state() {
     cat <<EOF
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::$BUCKET"},
     {"Effect": "Allow", "Action": [$1], "Resource": "arn:aws:s3:::$BUCKET/*"}]}
   EOF
   }
   aws iam put-role-policy --role-name factory-plan --policy-name state \
     --policy-document "$(state '"s3:GetObject"')"
   aws iam put-role-policy --role-name factory-apply --policy-name state \
     --policy-document "$(state '"s3:GetObject", "s3:PutObject", "s3:DeleteObject"')"
   ```

   Then write one policy for each role from the
   [list of rights](contracts.md#what-the-identity-needs) and attach it with
   `aws iam put-role-policy`. The planning role reads the same things and writes nothing. **The
   factory ships no policy file for this, so expect to add what a run reports as refused.**

**Check:** `aws iam get-role --role-name factory-apply --query Role.AssumeRolePolicyDocument`
shows the apply subject. The variables: `FACTORY_DEPLOY_AS` is each role's ARN.

The factory signs in to a new account through `FactoryAdmin`. A company SCP that limits regions
must exempt that role.

### azure

Make the identities as user-assigned managed identities in the factory's subscription. Set
`GROUP` to a resource group there.

1. Make both and add each one's trust:

   ```sh
   GROUP=acme-factory
   for kind in plan apply; do
     [ "$kind" = plan ] && sub="$PLAN_SUB" || sub="$APPLY_SUB"
     az identity create --resource-group "$GROUP" --name "factory-$kind"
     az identity federated-credential create --resource-group "$GROUP" \
       --identity-name "factory-$kind" --name github \
       --issuer https://token.actions.githubusercontent.com \
       --audiences api://AzureADTokenExchange --subject "$sub"
   done
   ```

2. Give the rights. Set `SCOPE` to the management group the factory builds under
   (`org.parent_id`, or `org.root_id` for a new tenant; the root needs elevated access once), and
   `CONTAINER` to the resource ID of the state container:

   ```sh
   SCOPE=/providers/Microsoft.Management/managementGroups/acme
   CONTAINER=<resource ID of the storage account>/blobServices/default/containers/tfstate
   for kind in plan apply; do
     [ "$kind" = plan ] && { role=Reader; data="Storage Blob Data Reader"; } \
       || { role=Owner; data="Storage Blob Data Contributor"; }
     id=$(az identity show --resource-group "$GROUP" --name "factory-$kind" --query principalId -o tsv)
     az role assignment create --assignee-object-id "$id" --assignee-principal-type ServicePrincipal \
       --role "$role" --scope "$SCOPE"
     az role assignment create --assignee-object-id "$id" --assignee-principal-type ServicePrincipal \
       --role "$data" --scope "$CONTAINER"
   done
   ```

   `Owner` on the management group is the simple choice and covers the applying identity's list
   above. It is broad. Narrow it if your rules ask for that.

3. **Console or billing API:** let the applying identity create subscriptions in the billing scope
   (`org.billing_id`). How depends on your agreement. With subscriptions supplied by a person,
   give it `Owner` on each one instead.
4. If audit logs are central, the applying identity also writes diagnostic settings to the storage
   account behind `org.audit_log_destination`. Which rights that takes is not proven.

**Check:** `az identity federated-credential list --resource-group "$GROUP" --identity-name factory-apply --query "[].subject"`
shows the apply subject. `FACTORY_DEPLOY_AS` is each identity's `clientId`,
`FACTORY_TENANT_ID` is `az account show --query tenantId`, and `FACTORY_SUBSCRIPTION_ID` the
factory's subscription.

### gcp

Run these for the project of the factory's identity. Set `PROJECT` and `POOL`.

1. Make the pool and the provider. A subject is longer than gcp's 127 bytes, so it is checked in
   the condition and a short form names the account:

   ```sh
   PROJECT=acme-factory
   POOL=factory
   NUMBER=$(gcloud projects describe "$PROJECT" --format="value(projectNumber)")
   gcloud iam workload-identity-pools create "$POOL" --project "$PROJECT" --location global
   gcloud iam workload-identity-pools providers create-oidc github --project "$PROJECT" \
     --location global --workload-identity-pool "$POOL" \
     --issuer-uri https://token.actions.githubusercontent.com \
     --attribute-mapping "google.subject=assertion.repository_id+':'+assertion.environment" \
     --attribute-condition "assertion.sub == '$PLAN_SUB' || assertion.sub == '$APPLY_SUB'"
   ```

2. Make both service accounts and let their own environment act as each:

   ```sh
   for kind in plan apply; do
     gcloud iam service-accounts create "factory-$kind" --project "$PROJECT"
     gcloud iam service-accounts add-iam-policy-binding \
       "factory-$kind@$PROJECT.iam.gserviceaccount.com" --project "$PROJECT" \
       --role roles/iam.workloadIdentityUser \
       --member "principal://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/subject/${COMPANY_ID}:factory-$kind-$CLOUD"
   done
   ```

3. Give the rights. Both need the state bucket:

   ```sh
   BUCKET=acme-factory-tfstate
   gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --role roles/storage.objectViewer \
     --member "serviceAccount:factory-plan@$PROJECT.iam.gserviceaccount.com"
   gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --role roles/storage.objectAdmin \
     --member "serviceAccount:factory-apply@$PROJECT.iam.gserviceaccount.com"
   ```

   Then give the applying account the roles in the
   [list of rights](contracts.md#what-the-identity-needs), with
   `gcloud resource-manager folders add-iam-policy-binding` (the factory's top folder),
   `gcloud organizations add-iam-policy-binding` (`roles/iam.denyAdmin`) and
   `gcloud billing accounts add-iam-policy-binding` (`roles/billing.user`). Put
   `workloadidentity.serviceAgents.create` in a custom role. No role is named for the rights on the
   Shared VPC host or the audit log bucket, so you choose them. The planning account reads the same
   things: give it viewer roles only, and add what a check reports as refused.

**Check:** `gcloud iam workload-identity-pools providers describe github --project "$PROJECT" --location global --workload-identity-pool "$POOL" --format="value(attributeCondition)"`
shows both subjects. `FACTORY_PROVIDER` is
`projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/providers/github`,
`FACTORY_PROJECT` is `$PROJECT`, `FACTORY_DEPLOY_AS` each account's email.

## 6. The company's workflow file

Put this in the company repo as `.github/workflows/factory.yml`. Replace `acme/cloud-factory`
and `v0.2.0` with your mirror and release, and list in `matrix.cloud` each cloud that has a
folder.

```yaml
name: factory

on:
  pull_request:
  push:
    branches: [main]
  schedule:
    - cron: "23 3 * * *"
  workflow_dispatch:

permissions:
  contents: read
  id-token: write

jobs:
  check:
    if: github.event_name == 'pull_request'
    strategy:
      fail-fast: false
      matrix:
        cloud: [aws]  # each cloud that has a folder in this repository
    uses: acme/cloud-factory/.github/workflows/factory-check.yml@v0.2.0
    with:
      cloud: ${{ matrix.cloud }}
    secrets:
      CLOUD_FACTORY_READER_APP_ID: ${{ secrets.CLOUD_FACTORY_READER_APP_ID }}
      CLOUD_FACTORY_READER_KEY: ${{ secrets.CLOUD_FACTORY_READER_KEY }}

  apply:
    if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'
    strategy:
      fail-fast: false
      matrix:
        cloud: [aws]  # the same list
    uses: acme/cloud-factory/.github/workflows/factory-apply.yml@v0.2.0
    with:
      cloud: ${{ matrix.cloud }}
    secrets:
      CLOUD_FACTORY_READER_APP_ID: ${{ secrets.CLOUD_FACTORY_READER_APP_ID }}
      CLOUD_FACTORY_READER_KEY: ${{ secrets.CLOUD_FACTORY_READER_KEY }}
```

The apply jobs also need the writer's ID and key. A job of a called workflow takes them from its
environment, so this file does not pass them.

## 7. The first run

The first pull request shows **no plan**. `factory-check` plans only when `main` already has every
catalog source (name and address) that the pull request names, so that no unapproved code runs with
a sign-in. Otherwise it checks the specs and says that the plan comes after the merge. The same holds for a
later pull request that adds or changes a catalog source.

1. On a branch of the company repo, commit `.github/workflows/factory.yml` and
   `aws/company.yaml`. No request yet. Open a pull request.

   ```sh
   cd company
   git switch -c first
   git add .github aws/company.yaml
   git commit -m "Set up the cloud factory"
   git push -u origin first
   gh pr create --fill
   gh pr checks --watch
   ```

   **Check:** the check passes. Its summary says the plan comes after the merge.

2. Have someone else review and merge it. The merge starts `factory-apply`.

   ```sh
   gh run watch --repo "$ORG/$COMPANY"
   ```

   **Check:** the run's summary shows `foundation: applied`. In the cloud, the places of
   `hierarchy` exist.

   **Now let `main` require the check**, so that nobody merges a pull request whose check failed,
   or one that was not checked together with what `main` got meanwhile. Not earlier: before the
   first apply that succeeds, the check may fail on azure and gcp. GitHub names the check after
   the jobs that ran. Copy the name exactly as the pull request shows it, one for each cloud:

   ```sh
   gh api --method POST "repos/$ORG/$COMPANY/rulesets" --input - <<'EOF'
   {"name": "main check", "target": "branch", "enforcement": "active", "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
    "rules": [{"type": "required_status_checks", "parameters": {
      "strict_required_status_checks_policy": true,
      "required_status_checks": [{"context": "<name of the check>"}]}}]}
   EOF
   ```

   Add the check of a further cloud only after that cloud's first `foundation: applied`.

   If `list` or `foundation` stops and says the writer app's key does not reach this workflow,
   although you set both secrets, GitHub did not give the called job the environment's secrets. See
   [When a run fails](#when-a-run-fails).

3. Ask the first team for its repo's numeric IDs, and warn them before you approve the request
   (see [What a team sees](#what-a-team-sees)):

   ```sh
   gh api "repos/$ORG/orders" --jq '.owner.id, .id'
   ```

   Add the team repo to the writer app, and to the two reader secrets
   ([the commands](#2-the-two-github-apps)). Do not use `gh secret set --repos` for that: it
   replaces the list of repos and needs the key again.

4. In a pull request, add the request as `aws/requests/orders.yaml`
   ([format](../README.md#2-check-the-requests)). Read the plan in the check's summary, then merge.
   The new account says **Planned as new**: the factory has no record of the boundary yet, so the
   check plans it without its state.

   **Check:** the run's summary shows `acme-orders-dev/boundary: applied`.
   `gh api "repos/$ORG/$COMPANY/contents/aws/handoffs?ref=factory-published" --jq '.[].name'`
   lists the handoff, and the team repo has a pull request from `cloud-factory/aws-dev`.

## Approving a removal

A plan that deletes, replaces or forgets something is not applied. The run stops for that root,
goes on with the others, and opens one pull request from the branch `cloud-factory/approve-<cloud>`.
It adds `<cloud>/approvals.yaml`, which names each removal and the state it was planned from, so an
entry works once.

1. Read each removal. What is deleted may take data with it.
2. To approve, merge. To approve only some, take the others out of `approvals.yaml` first. To
   refuse, close it and change the spec that asks for the removal.
3. A root whose settings changed runs again after the merge. One found by the nightly run has no
   changed settings, so the merge alone does nothing: **the next nightly run applies it, or you
   start the workflow by hand** (`gh workflow run factory.yml --repo "$ORG/$COMPANY"`).
4. **Check:** the next run's summary shows the root as `applied`. If the state changed meanwhile,
   it stops again with a new pull request.

Also:

- The next run that stops something overwrites an open approval pull request. An entry for a root
  that did not run then comes back at its next run.
- A root that fails after an approval needs it again.
- A plan from an empty state cannot be approved.
- **After you restore a state from a backup, delete `<cloud>/approvals.yaml`.** An old entry would
  count again.
- Data is protected, so a removal may also need the platform team to lift that protection. A bucket
  on aws or gcp is only kept while it holds something. See [Rules](contracts.md#rules).

## When an exception ends

Exceptions are in `<cloud>/company.yaml`. Each has a last day.

1. From 14 days before, the run opens an issue: **Exception for `<boundary>` ends on `<date>`**.
   Either make sure nothing relies on it, or move `expires` in a pull request merged by that day.
2. The first run after that day, at the latest the nightly one, puts the guardrail back, although
   nobody merged anything. Until that run is done, the cloud may still allow what the exception
   allowed. If the boundary's job fails, stops or does not run, the `report` job of that run opens
   an issue **Guardrail still off**. See [which issues come](#when-the-factory-cannot-run).
3. If putting it back removes something, the run stops for [approval](#approving-a-removal). Two
   cases do:
   - **aws, an opt-in region.** When an exception that allowed a region outside the always-on ones
     ends, up to four regional settings of that region are deleted.
   - **A stricter exception.** When an exception that was stricter than the company's value ends,
     what it added is deleted: a policy, trail, sink or diagnostic setting.
4. **A request that still needs an ended region or tag exception stops every run of that cloud.**
   All boundaries, not only its own. The warning issue says so. Change the request or the spec.

Teams feel it too: until the factory has published a new handoff, `app-deploy` refuses every app of
that boundary.

## Moving to a new release

A release changes the subject, since it names the factory's tag. Do the steps in this order.

1. Copy the new tags to both mirrors ([step 1](#1-mirrors-and-the-companys-repo)), as an
   organization owner, and read the
   release notes of the factory and the catalog.
2. **Add the new subject to both cloud identities** next to the old one, before anything else:
   on aws a second value in the `StringEquals` of `sub`, on azure a second federated credential,
   on gcp another `|| assertion.sub == '...'` in the condition. The pull request of the next step
   already runs the new `factory-check`.
3. In one pull request, change the tag in `factory.yml` (both `uses` lines) and `factory_version`
   in every `<cloud>/company.yaml`, and any item versions the spec pins. Its check plans as usual,
   unless it also adds or changes a catalog source. Merge it.
4. Remove the old subject.

What it does to boundaries: every boundary is due again, at most 250 in one run.

- **azure:** a release replaces the role and the lock of every boundary. Those removals go into one
  approval pull request. After you merge it, each team's deploys stop until its boundary is applied
  and the team has merged the new workflow. Pause the teams' pipelines first, and read
  [the catalog's steps](https://github.com/randy-schneiderman/cloud-factory-catalog/blob/main/azure/README.md#change-what-is-under-the-lock).
- **gcp:** the provider's condition changes in place. No approval. Deploys fail until the team
  merges the new workflow.
- **aws:** the trust of the deploy role changes in place. No approval. Deploys fail until the team
  merges the new workflow.

A team has one workflow file for all its environments. When the factory delivers the new one for one
environment, the others cannot sign in until their boundaries are applied too. A release may also
change a catalog item: see the catalog's READMEs, also for gcp's **When you upgrade**.

## Do not delete or rename a request yet

Retiring a boundary is not built. Do not delete or rename a request, an app or an environment, and
do not change `naming`: each makes the factory forget the boundaries it built under the old names.
Nothing is removed in the cloud. The factory no longer runs them: drift is not put back, and an
exception that ends stays in force there.

If it happens, the check of the pull request names them under **Boundaries with no request**, and
the run opens an issue for each: **No request for boundary `<id>` any more**. Put the request
back as it was. The issue comes only while all requests can be read and are valid.

## When a run fails

Read the run's summary first. The `report` job lists each root as `applied`, `stopped`, `failed` or
`no result`, with its problems. Logs name addresses, actions and output names, never values.

A boundary that failed stays due: the next merge or nightly run takes it again. To run now,
`gh workflow run factory.yml --repo "$ORG/$COMPANY"`, which takes every boundary.

| You see | Do |
|---|---|
| the writer app's key does not reach this workflow | Check the two secrets in `factory-apply-<cloud>`. If they are there, the called job did not get them. Replace the `secrets:` block of the `apply` job by `secrets: inherit`. It hands your factory mirror all secrets the company repo can see. That is acceptable because you control the mirror and its tags, and the writer's key stays in the environment |
| sign-in fails | Compare the subject with the identity's trust: letter case, IDs, tag, environment. See [the subjects](#the-subjects) |
| `applied, but not handed over` or `applied, but its handoff is not delivered` | Usually the writer app is not installed on the team repo, or lacks a permission. The run fails for that boundary only, and the next one tries again |
| a boundary `stopped` | [Approve or refuse](#approving-a-removal) |
| the state is locked | A run that was killed leaves a lock. Remove it with `terraform force-unlock` after you are sure no run works on it |
| an azure `boundary` says a lock or role "already exists" | [A run that stopped half way](https://github.com/randy-schneiderman/cloud-factory-catalog/blob/main/azure/solutions/boundary/README.md#a-run-that-stopped-half-way) |
| an aws apply fails after about an hour | The factory asks for the default session of one hour, so a longer maximum on the role does not help by itself, and the `boundary` root signs in through a second role, which AWS limits to one hour. Run again: it goes on where it stopped |
| `requests` problems and nothing runs | Fix the request or the spec. One bad file stops the whole cloud |

### When the factory cannot run

The `report` job needs neither the catalogs nor Terraform. So it still opens its issues when a
catalog cannot be cloned or a job failed. When `<cloud>/company.yaml` cannot be used, because it
cannot be read, is not valid or is for another release, it opens one issue, **The factory cannot
run for `<cloud>`**, and no other: nothing then says which exception has ended.

Some failures leave only a red run, which GitHub reports by its own notifications and nothing
else:

- the `report` job cannot start, or stops before its last step: GitHub or its runners are down, the
  reader app cannot reach the factory mirror or the company repo, the Python packages cannot be
  installed
- the writer's key is missing or no longer valid, or the writer app lacks a permission
- GitHub refuses the issue
- the workflow does not run at all, or the run is cancelled

So watch for red runs of the workflow.

A run waits for the one before it. A push that arrives while a run works takes the place of a
waiting nightly run, so a full run can be missed for a day.

## What a team sees

**Tell the team this before you approve its request:**

- The factory changes what GitHub puts in the subject of **every** sign-in token of the repo, not
  only for the factory. Other cloud sign-ins of that repo that check `sub` stop working at once,
  before anyone merges anything.
- Pull requests from forks cannot run: they get no secrets and no token.
- The factory's apps deploy only on GitHub's own runners. An app whose Terraform must reach a
  private address cannot be deployed yet.

The team gets one pull request per environment, from `cloud-factory/<cloud>-<env>`, with:

- `deploy/<cloud>/<env>/handoff.yaml`: where and how it may build, with no secret
- `.github/workflows/cloud-deploy.yml`: the same for all its environments, overwritten by the
  factory

The team merges it, writes `deploy/<cloud>/<env>/app.yaml` next to the handoff, and opens a pull
request. The workflow checks it and shows the plan. **A merge to the default branch deploys.** There
is no second approval for a team's deploy. GitHub creates the environment named `<env>` when it is
first used; if the team protects it, it must still allow pull requests.

- To go back to an older version, **revert and merge**. Running an old run again does not deploy it.
- Only the newest commit of the default branch is deployed. A newest commit that starts no run
  (`[skip ci]`, or one pushed with a workflow's own token) deploys nothing until the next push or a
  run started by hand.
- After a release, the team must merge the factory's new pull request before it can deploy.

## What the pipeline does not check

In a team's plan the pipeline checks only the guardrails marked `pipeline`: `required_tags`, and on
azure `public_storage`. Any other such guardrail with a restricting value refuses the app. It does
**not** check:

- resources that keep tags in another attribute, such as `google_sql_database_instance`, some
  `google_monitoring_*`, `google_cloud_identity_group` and `aws_autoscaling_group`
- on azure, anonymous pull of a container registry, community galleries and ARM templates

## Limits

- One run takes at most 250 boundaries. The rest wait, the longest unapplied first. 250 that always
  fail would keep the others waiting.
- `factory-check` plans at most 40 accounts and says how many it left out.
- GitHub.com only.
- No runners of your own: apps that must reach a private address cannot be deployed yet.
- An aws apply longer than about an hour may fail.
- Every team can read the company repo.
- Renaming or removing a place, and retiring a boundary, are not built yet.

## What is not proven live

Nothing below has run at GitHub or a real cloud. **Test the first two first.**

1. **The sign-in subject with `runner_environment`.** That GitHub sends it, with
   `use_immutable_subject`, and that each cloud accepts it. GitHub's documentation lists the claim
   but does not say a subject may hold it. If it is refused, sign-in fails and nothing opens.
2. **Environment secrets in a called workflow** without `secrets: inherit`. If the job does not get
   them, `list` or `foundation` stops; see [When a run fails](#when-a-run-fails).

Then:

- the form of `job_workflow_ref` and `job_workflow_sha` in a called workflow, and the letter case
  of the repo in it
- that the runner image has Python 3.12 with venv, `jq`, `unzip`, `az` and `gh`
- the workflows themselves, which no linter or GitHub run has checked
- the permissions of the two apps, and that the app ID or client ID is taken for `WRITER_APP_ID`
- every command in this guide, the rulesets and environment settings included
- the rights of the two cloud identities, above all of the planning one
- **On azure and gcp, a check before the first `foundation` apply that succeeds may fail.**
  Terraform writes an empty state when it first reads a state that does not exist, and the planning
  identity may not write. This comes from reading Terraform, not from a run. The merge solves it.
  Do not give the planning identity write access.
- that the token of an app lasts long enough for an azure boundary, and the one-hour limit on aws
- all of the catalog's own checks, listed in its READMEs
