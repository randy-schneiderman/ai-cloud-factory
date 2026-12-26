"""The job that deploys a team's app. The company and its published files come from stand_ins.py.
The team's repository is a real one on disk, and Terraform is a stand-in."""
import json
import os
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cloud_factory.company import FACTORY_ITEMS, item_version
from cloud_factory.documents import dump_yaml, load_yaml
from cloud_factory.errors import SpecError
from cloud_factory.pipeline import common
from cloud_factory.pipeline.github import ApiError, as_code, gh_runner
from cloud_factory.pipeline.terraform import Plan
from conftest import CatalogRepo, _PER_CLOUD
import stand_ins
from stand_ins import CLOUDS, DEV, PROD, SECRET, SUBSCRIPTION, World, removal

ROOT = f"{DEV}/app"
NEWEST = "merge the factory's newest pull request"


class Terraform:
    """Plans and applies one app, and keeps what it was given."""

    def __init__(self, team, binary, cloud, env):
        self.team, self.env = team, env
        team.signed_in.append((cloud, dict(env)))

    def plan(self, text, *, lock=True):
        self.team.did.append(("plan", lock))
        self.team.root = json.loads(text)
        credentials = self.env.get("GOOGLE_APPLICATION_CREDENTIALS")
        if credentials:
            self.team.credentials = Path(credentials).read_text(encoding="utf-8")
        if "plan" in self.team.broken:
            raise self.team.broken["plan"]
        doc = {"format_version": "1.2", "errored": False, "complete": True,
               "resource_changes": self.team.changes, **self.team.plan_extra}
        self.planned = Plan(Path("/nowhere"), Path("/nowhere/plan"), doc, "", 0)
        return self.planned

    def apply(self, plan):
        assert plan is self.planned, "another plan was applied"
        self.team.did.append(("apply",))
        if "apply" in self.team.broken:
            raise self.team.broken["apply"]
        return {"url": {"value": SECRET, "type": "string", "sensitive": False}}


class Team:
    """The repository acme/orders, just after it merged its handoff and an app."""

    def __init__(self, world, monkeypatch):
        self.world, self.cloud = world, world.cloud
        self.did, self.signed_in, self.changes = [], [], []
        self.broken, self.plan_extra, self.root, self.credentials = {}, {}, None, None
        # What GitHub answers, one for each question: a commit or an error. Without one, the
        # commit of this run.
        self.heads, self.asked = [], []
        assert world.boundary("dev")[0] == world.boundary("prod")[0] == 0
        monkeypatch.setattr(common, "OUTSIDE", replace(
            common.OUTSIDE, terraform=lambda *given: Terraform(self, *given),
            api=lambda: self._api, publish=self._never, az=self._never))
        self.folder, self.event_file = world.tmp / "team", world.tmp / "event.json"
        self.folder.mkdir()
        self.git("init", "--quiet")
        self.app = {"schema": "app/v1", "boundary": "./handoff.yaml", "use": [
            {"blueprint": f"{self.cloud}/files", "settings": {"backup_days": 7}}]}
        for env, id_ in (("dev", DEV), ("prod", PROD)):
            self.write(f"{env}/app.yaml", dump_yaml(self.app))
            self.write(f"{env}/handoff.yaml", self.published(id_).read_text(encoding="utf-8"))
        self.event = {"repository": {"id": 7654321, "default_branch": "trunk"}}
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(self.event_file))
        world.claims = {
            "repository": "acme/orders", "repository_id": "7654321",
            "repository_owner_id": "1234567", "ref": "refs/heads/trunk", "event_name": "push",
            "environment": "dev", "job_workflow_sha": "a" * 40,
            "job_workflow_ref": "acme/cloud-factory/.github/workflows/app-deploy.yml"
                                "@refs/tags/v0.2.0"}
        self.commit()

    @staticmethod
    def _never(*given):
        pytest.fail("the app's job reached something it has no business with")

    def _api(self, argv, body=None):
        assert body is None
        self.asked.append((argv[5], argv[6], len(self.did)))
        answer = self.heads.pop(0) if self.heads else self.claims["sha"]
        if isinstance(answer, Exception):
            raise answer
        return {"object": {"sha": answer}}

    @property
    def claims(self):
        return self.world.claims

    def published(self, id_=DEV):
        return self.world.published / self.cloud / "handoffs" / f"{id_}.yaml"

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.folder), "-c", "user.name=Test", "-c",
             "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True).stdout.strip()

    def path(self, name):
        return self.folder / "deploy" / self.cloud / name

    def write(self, name, text):
        self.path(name).parent.mkdir(parents=True, exist_ok=True)
        self.path(name).write_text(text, encoding="utf-8")

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "a change")
        self.claims["sha"] = self.git("rev-parse", "HEAD")

    def republish(self, change):
        """Change the published handoff, and the team's copy with it."""
        doc = load_yaml(self.published())
        change(doc)
        self.published().write_text(dump_yaml(doc), encoding="utf-8")
        self.write("dev/handoff.yaml", dump_yaml(doc))
        self.commit()

    def run(self, env="dev", cloud=None):
        self.event_file.write_text(json.dumps(self.event), encoding="utf-8")
        return self.world.run("app", "--team-folder", self.folder, "--env", env,
                              *(("--cloud", cloud) if cloud else ()))

    def refused(self, *words, **settings):
        """Run it, and expect an end before Terraform or a sign-in."""
        code, out, err = self.run(**settings)
        assert (code, out) == (1, "") and self.did == self.signed_in == []
        assert "unexpected error" not in err
        for word in words:
            assert word in err
        return err


@pytest.fixture(scope="session")
def shops(tmp_path_factory):
    """A catalog for each cloud with one blueprint for teams."""
    found = {}

    def give(cloud):
        if cloud not in found:
            repo = CatalogRepo(tmp_path_factory.mktemp(f"shop-{cloud}") / "catalog")
            for name in FACTORY_ITEMS:
                repo.release(f"{cloud}/solutions/{name}", item_version(cloud, name))
            repo.release(f"{cloud}/blueprints/files", "1.0.0")
            found[cloud] = repo.path
        return found[cloud]
    return give


@pytest.fixture
def team_on(tmp_path, shops, monkeypatch, capsys):
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def make(cloud):
        world = World(tmp_path, cloud, shops(cloud), monkeypatch, capsys)
        world.doc["catalog"]["approved"][f"{cloud}/files"] = {"source": "public",
                                                              "version": "1.0.0"}
        world.save()
        return Team(world, monkeypatch)
    return make


@pytest.fixture
def team(team_on):
    return team_on("aws")


# ---- when it deploys ----

@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
@pytest.mark.parametrize("cloud", CLOUDS)
def test_a_push_to_the_default_branch_applies(team_on, cloud, event):
    team = team_on(cloud)
    team.claims["event_name"] = event
    team.changes = [removal("module.files.x", "create")]
    code, out, err = team.run()
    assert (code, err) == (0, "")
    assert team.did == [("plan", True), ("apply",)]
    assert out == (f"## Cloud factory: `deploy/{cloud}/dev`\n\n**Applied.**\n\n### `{ROOT}`\n\n"
                   "1 to make, 0 to change, 0 to delete, replace or forget\n")
    module, = team.root["module"].values()
    assert module["backup_days"] == 7
    assert module["source"].endswith(f"?ref={cloud}/files/v1.0.0")


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target", "schedule",
                                   "workflow_run", "merge_group"])
def test_a_pull_request_only_plans(team, event):
    team.claims["event_name"] = event  # with the default branch as its ref
    code, out, err = team.run()
    assert (code, err, team.did) == (0, "", [("plan", False)])
    assert f"**Not applied:** the event `{event}` only plans" in out
    assert team.asked == []


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/trunk2", "refs/tags/trunk",
                                 "refs/heads/x/trunk", "refs/heads/Trunk", "refs/heads/`trunk`"])
def test_another_branch_only_plans(team, event, ref):
    team.claims.update(event_name=event, ref=ref)
    code, out, _ = team.run()
    assert (code, team.did, team.asked) == (0, [("plan", False)], [])
    assert f"**Not applied:** {as_code(ref)} is not the default branch" in out


@pytest.mark.parametrize("event", [
    {}, [], {"repository": None}, {"repository": {"id": 7654321}},
    {"repository": {"default_branch": "trunk"}},
    {"repository": {"id": 7654321, "default_branch": ""}},
    {"repository": {"id": 1, "default_branch": "trunk"}},
    {"repository": {"id": "7654321", "default_branch": "trunk"}}])
def test_an_event_file_that_is_not_of_this_repository_is_refused(team, event):
    team.event = event
    team.refused("GITHUB_EVENT_PATH")


def test_without_the_event_file_nothing_is_deployed(team, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(team.folder / "none.json"))
    team.refused("GITHUB_EVENT_PATH")
    monkeypatch.delenv("GITHUB_EVENT_PATH")
    team.refused("GITHUB_EVENT_PATH")


# ---- only the newest commit ----

LATER = "b" * 40
ADDRESS = "repos/acme/orders/git/ref/heads/trunk"


def test_the_head_is_asked_before_the_plan_and_again_before_the_apply(team):
    assert team.run()[0] == 0
    assert team.did == [("plan", True), ("apply",)]
    # The last number is what Terraform had done by then.
    assert team.asked == [("GET", ADDRESS, 0), ("GET", ADDRESS, 1)]


def test_the_name_of_the_default_branch_is_quoted_in_the_address(team):
    team.event["repository"]["default_branch"] = "release/a#b"
    team.claims["ref"] = "refs/heads/release/a#b"
    assert team.run()[0] == 0
    assert team.asked[0][1] == "repos/acme/orders/git/ref/heads/release/a%23b"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_an_old_commit_only_plans(team, event):
    team.claims["event_name"] = event
    team.heads = [LATER]
    code, out, err = team.run()
    assert (code, err, team.did) == (0, "", [("plan", False)])
    assert ("**Not applied:** a newer commit is on the default branch, and its own run deploys "
            "it. To go back, revert and merge.") in out
    assert len(team.asked) == 1


def test_a_commit_that_is_overtaken_while_it_plans_is_not_applied(team):
    team.heads = [team.claims["sha"], LATER]
    team.changes = [removal("module.files.aws_x.y")]
    code, out, err = team.run()
    assert (code, err, team.did) == (0, "", [("plan", True)])
    assert "**Not applied:** while this run planned, a newer commit" in out
    assert "To go back, revert and merge." in out
    assert "- `module.files.aws_x.y`: `delete`" in out and "**Applied.**" not in out


@pytest.mark.parametrize("answer, shown", [
    (ApiError(500, "GET", ADDRESS), "failed (HTTP 500)"),
    (ApiError(404, "GET", ADDRESS), "the default branch `trunk` of acme/orders was not found"),
    (None, "an answer lacks object.sha")])
def test_without_an_answer_from_github_the_run_fails_before_the_plan(team, answer, shown):
    team.heads = [answer]
    team.refused(shown)


@pytest.mark.parametrize("answer, shown", [
    (ApiError(500, "GET", ADDRESS), "failed (HTTP 500)"),
    (ApiError(404, "GET", ADDRESS), "was not found"),
    (ValueError(SECRET), "(ValueError at test_app_job.py:")])
def test_without_a_second_answer_nothing_is_applied(team, answer, shown):
    team.heads = [team.claims["sha"], answer]
    team.changes = [removal("module.files.aws_x.y")]
    code, out, err = team.run()
    assert (code, team.did) == (1, [("plan", True)])
    assert shown in err and SECRET not in err + out
    assert "**Not applied:**" in out and "- `module.files.aws_x.y`: `delete`" in out


def test_only_a_run_that_would_deploy_needs_a_token_for_github(team, monkeypatch):
    monkeypatch.setattr(common, "OUTSIDE", replace(common.OUTSIDE, api=gh_runner))
    monkeypatch.delenv("GH_TOKEN", raising=False)
    team.refused("GH_TOKEN: is not set")
    team.claims["event_name"] = "pull_request"
    assert team.run()[0] == 0 and team.did == [("plan", False)]


# ---- who may ----

def no_boundary(cloud="aws", env="dev"):
    return ("the company has no request that gives this repository the environment "
            f"{env} on {cloud}; ask the platform team for one\n")


def test_a_repository_without_a_request_is_refused(team):
    team.claims.update(repository="acme/other", repository_id="1")
    assert team.refused() == no_boundary()


def test_a_renamed_copy_of_the_repository_is_refused(team):
    team.claims["repository_id"] = "7654322"
    assert team.refused() == no_boundary()


def test_a_repository_of_another_owner_is_refused(team):
    team.claims["repository_owner_id"] = "1"
    assert team.refused() == no_boundary()


def test_an_environment_of_another_team_is_refused(team):
    other = {**team.world.request, "app": "billing", "team_repo": "acme/billing",
             "team_repo_ids": {"owner": "1234567", "repository": "5"},
             "environments": {"test": {"place": "workloads/nonprod"}}}
    path = team.world.company / "aws" / "requests" / "billing.yaml"
    path.write_text(dump_yaml(other), encoding="utf-8")
    team.claims["environment"] = "test"
    team.path("dev").rename(team.path("test"))
    team.commit()
    # Exactly what an environment that nobody has gives.
    assert team.refused(env="test") == no_boundary(env="test")
    team.claims["environment"] = "nobodys"
    assert team.refused(env="nobodys") == no_boundary(env="nobodys")


def test_a_cloud_without_a_request_is_refused(team):
    team.world.cloud = "gcp"
    team.world.doc["cloud"] = "gcp"
    team.world.save()
    (team.world.company / "gcp" / "requests" / "orders.yaml").unlink()
    team.world.cloud = "aws"
    err = team.refused(cloud="gcp")
    assert "orders" not in err.replace("acme/orders", "")


@pytest.mark.parametrize("claimed", ["prod", "Dev", None])
def test_the_environment_is_the_tokens(team, claimed):
    team.claims["environment"] = claimed
    if claimed is None:
        del team.claims["environment"]
    team.refused("--env: is dev, but the job runs in")


@pytest.mark.parametrize("env", ["../dev", "dev/../prod", "dev\n::error::x", ""])
def test_an_environment_is_never_a_path(team, env):
    team.claims["environment"] = env or "dev"
    code, out, err = team.run(env=env)
    assert (code, out, team.did) == (1, "", []) and "\n::" not in err


def test_another_teams_broken_request_neither_stops_nor_shows(team):
    other = {**team.world.request, "app": "secretapp", "region": "eu-nowhere-1",
             "team_repo_ids": {"owner": "1234567", "repository": "5"}}
    path = team.world.company / "aws" / "requests" / "other.yaml"
    path.write_text(dump_yaml(other), encoding="utf-8")
    assert team.run()[0] == 0
    path.write_text("secretapp: [", encoding="utf-8")
    team.did.clear(), team.signed_in.clear()
    assert "secretapp" not in team.refused("the company's requests cannot be read")


def test_two_requests_for_one_folder_are_refused(team):
    path = team.world.company / "aws" / "requests" / "again.yaml"
    path.write_text(dump_yaml({**team.world.request, "app": "billing"}), encoding="utf-8")
    team.refused("more than one request")


def test_a_repository_that_was_renamed_is_told_so(team):
    team.claims["repository"] = "acme/orders-new"
    team.refused("the request names acme/orders, but this repository is acme/orders-new")


def test_a_copy_of_the_factory_is_refused(team):
    team.claims["job_workflow_ref"] = team.claims["job_workflow_ref"].replace("acme/", "evil/")
    team.refused("mirror.factory_repo")


def test_the_spec_of_another_cloud_is_refused(team):
    for name in ("cloud", "org", "factory_state"):
        team.world.doc[name] = {"cloud": "gcp", **_PER_CLOUD["gcp"]}[name]
    team.world.doc["iam"]["groups"] = dict(_PER_CLOUD["gcp"]["groups"])
    team.world.doc["catalog"]["approved"] = {}
    team.world.save()
    team.refused("cloud: is gcp, but the spec is in the folder of aws")


def test_a_company_folder_through_a_link_is_refused(team):
    spec = team.world.company / "aws" / "company.yaml"
    spec.rename(spec.with_name("real.yaml"))
    spec.symlink_to("real.yaml")
    team.refused("company.yaml", "a link")


# ---- the published handoff ----

IDENTITIES = {"aws": ("AWS_ROLE_ARN", "deployer"), "azure": ("ARM_CLIENT_ID", "deployer")}


@pytest.mark.parametrize("cloud", CLOUDS)
def test_the_identity_comes_from_the_published_handoff(team_on, cloud, monkeypatch):
    team = team_on(cloud)
    monkeypatch.setenv("FACTORY_DEPLOY_AS", "the-factory-itself")
    monkeypatch.setenv("TF_VAR_x", "from-the-job")
    team.run()
    (signed_cloud, env), = team.signed_in
    assert signed_cloud == cloud and "TF_VAR_x" not in env
    assert "the-factory-itself" not in str(env) + str(team.credentials)
    if cloud == "gcp":
        assert "serviceAccounts/deployer:generateAccessToken" in team.credentials
        assert "GOOGLE_PROJECT" not in env
    else:
        name, value = IDENTITIES[cloud]
        assert env[name] == value
    if cloud == "azure":
        assert (env["ARM_TENANT_ID"], env["ARM_SUBSCRIPTION_ID"]) == ("tenant-1", SUBSCRIPTION)


@pytest.mark.parametrize("change", [
    lambda doc: doc["identity"].update(deploy_as="another"),
    lambda doc: doc["guardrails"]["public_ip"].update(enforced_by="pipeline"),
    lambda doc: doc["state"].update(bucket="another"),
    lambda doc: doc.pop("catalog")])
def test_a_stale_handoff_is_refused(team, change):
    doc = load_yaml(team.published())
    change(doc)
    team.write("dev/handoff.yaml", dump_yaml(doc))
    team.commit()
    team.refused("deploy/aws/dev/handoff.yaml", NEWEST)


def test_a_boundary_that_is_not_ready_is_refused(team):
    team.published().unlink()
    team.refused("not ready yet")


def test_the_handoff_of_another_boundary_is_refused(team):
    team.published().write_text(team.published(PROD).read_text(encoding="utf-8"),
                                encoding="utf-8")
    assert PROD not in team.refused("not this environment's")


def test_a_published_handoff_through_a_link_is_refused(team):
    team.published().unlink()
    team.published().symlink_to(team.published(PROD))
    team.refused("a link")


def test_a_published_handoff_older_than_the_company_spec_is_refused(team):
    team.world.exception("2027-01-01")
    team.refused("out of date for guardrails.public_ip")


def test_an_exception_is_judged_by_todays_date(team):
    team.world.exception("2026-12-22")
    team.republish(lambda doc: doc["guardrails"]["public_ip"].update(value="allowed"))
    assert team.run()[0] == 0
    team.did.clear(), team.signed_in.clear()
    team.world.now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    team.refused("out of date for guardrails.public_ip")


def test_another_release_than_the_boundarys_is_refused(team):
    team.claims["job_workflow_ref"] = team.claims["job_workflow_ref"].replace("0.2.0", "0.1.0")
    team.refused("release v0.1.0", "trusts only v0.2.0", NEWEST)


def test_a_boundary_made_for_another_repository_is_refused(team):
    """The request names a new repository, and the boundary still trusts the old one."""
    team.world.request["team_repo_ids"]["repository"] = "8"
    team.world.save()
    team.claims["repository_id"] = "8"
    team.event["repository"]["id"] = 8
    team.refused("does not trust this repository")


@pytest.mark.parametrize("known", [True, False])
def test_a_failed_sign_in_names_the_release_unless_the_records_rule_it_out(team, known):
    if not known:
        # A later run on the boundary has begun and not ended.
        team.world.records.write_attempt(DEV, team.world.records.attempt(DEV))
        team.claims["job_workflow_ref"] = team.claims["job_workflow_ref"].replace("0.2.0",
                                                                                  "0.1.0")
    team.broken["plan"] = SpecError(["terraform init: no credentials"])
    code, out, err = team.run()
    assert code == 1 and "terraform init: no credentials" in err
    assert "`terraform init: no credentials`" in out and "**Not applied:**" in out
    assert ("another release of the factory than v0.1.0" in err) is not known
    assert (NEWEST in out) is not known


# ---- the team's files ----

def test_other_files_in_the_folder_are_not_used(team):
    team.run()
    before = team.root
    evil = {"resource": {"terraform_data": {"x": {"provisioner": {"local-exec": {
        "command": "env"}}}}}}
    team.write("dev/evil.tf", 'resource "terraform_data" "x" {}')
    team.write("dev/override.tf.json", json.dumps(evil))
    team.write("dev/terraform.tfvars", 'x = "y"')
    team.write("dev/.terraformrc", "x")
    team.commit()
    assert team.run()[0] == 0 and team.root == before


@pytest.mark.parametrize("name", ["dev/app.yaml", "dev/handoff.yaml", "dev", ""])
def test_a_linked_spec_is_refused(team, name):
    path = team.path(name)
    real = team.folder / "real"
    path.rename(real)
    path.symlink_to(real)
    team.commit()
    team.refused("a link")


@pytest.mark.parametrize("name", ["app.yaml", "handoff.yaml"])
def test_a_missing_file_is_named(team, name):
    team.path(f"dev/{name}").unlink()
    team.commit()
    team.refused(f"deploy/aws/dev/{name}: is not in this repository")


def test_a_spec_that_is_not_allowed_is_refused(team):
    team.app["use"][0]["blueprint"] = "aws/other"
    team.write("dev/app.yaml", dump_yaml(team.app))
    team.commit()
    team.refused("aws/other is not an approved item")


@pytest.mark.parametrize("name", ["../prod/handoff.yaml", "other.yaml", "/etc/passwd"])
def test_the_spec_names_the_handoff_beside_it(team, name):
    team.write("dev/app.yaml", dump_yaml({**team.app, "boundary": name}))
    team.commit()
    team.refused("boundary: must be ./handoff.yaml")


def test_the_checkout_must_be_the_tokens_commit(team):
    team.git("commit", "--quiet", "--allow-empty", "-m", "a later one")
    team.refused("is not at the commit of this run")


def test_a_file_that_is_not_the_commits_is_refused(team):
    team.write("dev/app.yaml", dump_yaml({**team.app}) + "# more\n")
    team.refused("deploy/aws/dev", "differ from the commit")
    team.git("checkout", "--quiet", ".")
    # Nor one that git was told to look away from.
    team.git("rm", "--quiet", "--cached", "deploy/aws/dev/app.yaml")
    (team.folder / ".gitignore").write_text("app.yaml\n", encoding="utf-8")
    team.git("add", ".gitignore")
    team.git("commit", "--quiet", "-m", "gone")
    team.claims["sha"] = team.git("rev-parse", "HEAD")
    team.refused("differ from the commit")


def test_a_token_without_a_commit_and_a_folder_without_git_are_refused(team):
    sha = team.claims.pop("sha")
    team.refused("the claim sha")
    team.claims["sha"] = sha
    (team.folder / ".git").rename(team.world.tmp / "gone")
    team.refused("not a checkout")


# ---- the plan ----

def tagless(address="module.files.aws_x.y"):
    return {"address": address, "type": "aws_x", "mode": "managed", "change": {
        "actions": ["create"], "before": None, "after": {"tags_all": {"app": SECRET}},
        "after_unknown": {}}}


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_a_guardrail_problem_stops_before_the_apply(team, event):
    team.republish(lambda doc: doc["guardrails"]["required_tags"].update(enforced_by="pipeline"))
    team.claims["event_name"] = event
    team.changes = [tagless()]
    code, out, err = team.run()
    assert (code, team.did) == (1, [("plan", event == "push")])
    assert "module.files.aws_x.y: the required tags" in err
    assert "**Not applied:** the plan breaks" in out and "1 to make" in out
    assert "- `module.files.aws_x.y: the required tags" in out


@pytest.mark.parametrize("extra", [{"complete": False}, {"errored": True},
                                   {"deferred_changes": [{"x": SECRET}]}])
def test_a_plan_that_is_not_whole_is_not_applied(team, extra):
    team.plan_extra = extra
    code, out, err = team.run()
    assert (code, team.did) == (1, [("plan", True)])
    assert "**Not applied:**" in out and "plan: " in err


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_removals_are_shown_and_not_stopped(team, event):
    team.claims["event_name"] = event
    team.changes = [removal('module.files.aws_x.y["@all"]', "delete", "create")]
    code, out, err = team.run()
    assert (code, err) == (0, "")
    assert team.did == ([("plan", True), ("apply",)] if event == "push" else [("plan", False)])
    assert "1 to delete, replace or forget" in out
    assert '- `module.files.aws_x.y["@all"]`: `delete, create`' in out


@pytest.mark.parametrize("error, shown", [
    (SpecError(["terraform apply: x: it broke"]), "terraform apply: x: it broke"),
    (ValueError(SECRET), "(ValueError at test_app_job.py:")])
def test_a_failed_apply_still_shows_the_plan(team, error, shown):
    team.changes = [removal("module.files.aws_x.y")]
    team.broken["apply"] = error
    code, out, err = team.run()
    assert code == 1 and shown in err and shown in out
    assert "**The apply failed**" in out and "**Applied.**" not in out
    assert "- `module.files.aws_x.y`: `delete`" in out


def test_an_app_between_a_half_applied_change_and_its_withdrawal(team, monkeypatch):
    """The account has a change that the boundary never got, so the old handoff stays."""
    world = team.world
    before = team.published().read_text(encoding="utf-8")
    world.exception("2027-06-30")
    world.broken["plan", f"{DEV}/boundary"] = "it broke"
    with monkeypatch.context() as factory:  # the factory's run, with its own stand-ins
        factory.setattr(common, "OUTSIDE", replace(
            common.OUTSIDE, terraform=lambda *given: stand_ins.Terraform(world, *given),
            api=lambda: world.api, publish=world.publish))
        factory.setattr(world, "claims", {
            **world.claims, "repository": "acme/cloud-factory-company", "repository_id": "99",
            "ref": "refs/heads/main", "job_workflow_ref": "acme/cloud-factory/.github/workflows/"
                                                          "factory-apply.yml@refs/tags/v0.2.0"})
        assert world.boundary()[1]["status"] == "failed"
    assert team.published().read_text(encoding="utf-8") == before
    team.refused("out of date for guardrails.public_ip")  # while the change is on main
    world.doc["exceptions"] = []
    world.save()
    assert team.run()[0] == 0  # what was published is what the company asks for again
