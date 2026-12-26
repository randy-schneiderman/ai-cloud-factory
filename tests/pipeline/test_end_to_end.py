"""The whole pipeline, from a merge to a deployed app, once on each cloud.

The command line is run as the workflows run it: a fresh checkout for every job, in the order of
the jobs. git, publishing, Terraform, the plan checks and the approvals are real. Stand-ins are
only for what is outside:

- GitHub's token and its API. The API keeps bare repositories on disk, so that a pull request is a
  branch and merging it is a git merge.
- The catalog: the factory's items and one blueprint, with the contract's inputs and outputs, and
  `terraform_data`, `random` and `time` resources inside. A git server on 127.0.0.1 serves it.
- Each root's backend becomes local state and its provider block is dropped, since both need a
  cloud. All else stays as rendered.
- az, the clock, the ten-minute waits, and installing another release of the factory.

Needs the real Terraform, named by TERRAFORM. Run one cloud with `-k`, such as `-k azure`.
"""
import base64
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from cloud_factory import company as company_module
from cloud_factory.cli import main
from cloud_factory.company import FACTORY_ITEMS, item_version, load_defaults
from cloud_factory.documents import dump_yaml
from cloud_factory.pipeline import common, github, work
from cloud_factory.pipeline.github import ApiError
from cloud_factory.pipeline.terraform import Terraform
from conftest import CatalogRepo, _PER_CLOUD, sample
from git_server import git_server  # noqa: F401 (a fixture)
from stand_ins import CLOUDS, DEV, IDENTITY, PROD

COMPANY, TEAM, FACTORY = "acme/cloud-factory-company", "acme/orders", "acme/cloud-factory"
OWNER_ID = 1234567
PUBLISHED = "factory-published"
GUARD = 'module.account.random_id.guard["public_ip"]'
ALLOWANCE = "module.account.time_static.allowance[0]"


# ---- git ----

def git(folder, *args, text=None, env=None):
    return subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args], input=text, check=True, capture_output=True,
        text=True, env={**os.environ, **(env or {})}).stdout.strip()


class Repo:
    """A bare repository, as GitHub keeps one."""

    def __init__(self, tmp, name, repo_id, files):
        self.tmp, self.name, self.id = tmp, name, repo_id
        self.bare = tmp / "github" / f"{name}.git"
        self.bare.mkdir(parents=True)
        git(self.bare, "init", "--quiet", "--bare", "-b", "main")
        self.pulls, self.issues = [], []
        self.push("main", files, start=True)

    def clone(self, folder, branch="main", *options):
        git(self.tmp, "clone", "--quiet", *options, "--branch", branch, f"file://{self.bare}",
            str(folder))
        return folder

    def push(self, branch, files, *, start=False):
        """Commit these files, path to text or None to delete, on top of `branch`."""
        with tempfile.TemporaryDirectory() as folder:
            clone = Path(folder) / "clone"
            if start:
                git(folder, "init", "--quiet", "-b", branch, "clone")
                git(clone, "remote", "add", "origin", f"file://{self.bare}")
            else:
                self.clone(clone, branch)
            for name, text in files.items():
                path = clone / name
                if text is None:
                    path.unlink()
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            git(clone, "add", "--all")
            git(clone, "commit", "--quiet", "--allow-empty", "-m", "a change")
            git(clone, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        return self.head(branch)

    def head(self, branch="main"):
        return git(self.bare, "rev-parse", f"refs/heads/{branch}")

    def files(self, branch="main"):
        names = git(self.bare, "ls-tree", "-r", "--name-only", branch).splitlines()
        return {name: git(self.bare, "show", f"{branch}:{name}") for name in names}

    def open_pulls(self):
        return {pull["head"]["ref"]: pull for pull in self.pulls if pull["state"] == "open"}

    def merge(self, branch):
        pull = self.open_pulls()[branch]
        with tempfile.TemporaryDirectory() as folder:
            clone = self.clone(Path(folder) / "clone")
            git(clone, "merge", "--quiet", "--no-ff", "-m", "merge", f"origin/{branch}")
            git(clone, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        pull["state"] = "closed"


class GitHubApi:
    """What the pipelines ask GitHub, answered from the repositories."""

    def __init__(self, *repos):
        self.repos = {repo.name: repo for repo in repos}

    def __call__(self, argv, body=None):
        method, address = argv[5], argv[6]
        assert any(method == allowed and re.fullmatch(form, address)
                   for allowed, form in github._ALLOWED), f"{method} {address}"
        path, _, query = address.partition("?")
        answer = self.answer(method, path, dict(part.split("=") for part in query.split("&")
                                                if part), body)
        if answer is None:
            raise ApiError(404, method, path)
        return answer

    def answer(self, method, path, query, body):
        if path.startswith("repositories/"):
            found, = (repo for repo in self.repos.values() if path.endswith(f"/{repo.id}"))
            return self.about(found)
        owner, name, *rest = path.removeprefix("repos/").split("/")
        repo, what = self.repos[f"{owner}/{name}"], "/".join(rest)
        if not what:
            return self.about(repo)
        if what == "actions/oidc/customization/sub":
            return {}
        try:
            if what.startswith("git/ref/heads/"):
                return {"object": {"sha": repo.head(what.removeprefix("git/ref/heads/"))}}
            if what.startswith("contents/"):
                blob = git(repo.bare, "rev-parse",
                           f"{query['ref']}:{what.removeprefix('contents/')}")
                return {"type": "file", "sha": blob}
        except subprocess.CalledProcessError:
            return None
        if what.startswith("git/commits/"):
            sha = what.removeprefix("git/commits/")
            return {"tree": {"sha": git(repo.bare, "rev-parse", f"{sha}^{{tree}}")}}
        if what == "git/trees":
            return {"sha": self.tree(repo, body)}
        if what == "git/commits":
            parents = [word for parent in body["parents"] for word in ("-p", parent)]
            return {"sha": git(repo.bare, "commit-tree", body["tree"], *parents,
                               "-m", body["message"])}
        if what == "git/refs":
            git(repo.bare, "update-ref", body["ref"], body["sha"], "0" * 40)
            return {}
        if what.startswith("git/refs/heads/"):
            branch = what.removeprefix("git/refs/heads/")
            if not body["force"]:
                git(repo.bare, "merge-base", "--is-ancestor", repo.head(branch), body["sha"])
            git(repo.bare, "update-ref", f"refs/heads/{branch}", body["sha"])
            return {}
        if what == "pulls" and method == "GET":
            branch = query["head"].partition(":")[2]
            return [{**pull, "head": {**pull["head"], "sha": repo.head(branch)}}
                    for pull in repo.pulls
                    if pull["state"] == "open" and pull["head"]["ref"] == branch]
        if what == "pulls":
            number = len(repo.pulls) + 1
            repo.pulls.append({
                "number": number, "state": "open", "title": body["title"], "body": body["body"],
                "head": {"ref": body["head"], "repo": {"id": repo.id}},
                "base": {"ref": body["base"]},
                "html_url": f"https://github.com/{repo.name}/pull/{number}"})
            return repo.pulls[-1]
        if what.startswith("pulls/"):
            pull = repo.pulls[int(what.removeprefix("pulls/")) - 1]
            pull.update(title=body["title"], body=body["body"])
            return pull
        if what == "issues" and method == "GET":
            return repo.issues if query["page"] == "1" else []
        if what == "issues":
            repo.issues.append({**body, "html_url": f"https://github.com/{repo.name}/issues/"
                                                    f"{len(repo.issues) + 1}"})
            return repo.issues[-1]
        raise AssertionError(f"{method} {path}")

    @staticmethod
    def about(repo):
        return {"id": repo.id, "full_name": repo.name, "default_branch": "main",
                "owner": {"id": OWNER_ID}}

    @staticmethod
    def tree(repo, body):
        with tempfile.TemporaryDirectory() as folder:
            index = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
            git(repo.bare, "read-tree", body["base_tree"], env=index)
            for entry in body["tree"]:
                blob = git(repo.bare, "hash-object", "-w", "--stdin", text=entry["content"])
                git(repo.bare, "update-index", "--add", "--cacheinfo",
                    f"{entry['mode']},{blob},{entry['path']}", env=index)
            return git(repo.bare, "write-tree", env=index)


# ---- the catalog ----

_PROVIDERS = """\
terraform {
  required_providers {
    random = { source = "hashicorp/random", version = ">= 3.0.0, < 4.0.0" }
    time   = { source = "hashicorp/time", version = ">= 0.14.0, < 1.0.0" }
  }
}
"""


def _variables(*names):
    return "".join(f'variable "{name}" {{ type = any }}\n' for name in names)


def _module_text(cloud, name):
    """What is inside an item. The names of the inputs and outputs are the contract's."""
    if name == "foundation":
        return _variables("company", "starting_point", "org", "hierarchy", "policies", "tags") + """
resource "terraform_data" "place" {
  for_each = toset(var.hierarchy)
}
output "place_ids" {
  value = tomap({ for path in var.hierarchy : path => "id-of-${replace(path, "/", "-")}" })
}
"""
    if name == "account":
        admin = ('"arn:aws:iam::111122223333:role/FactoryAdmin"' if cloud == "aws" else "null")
        # A guardrail that an exception lifts takes a resource away, and its end another.
        return _PROVIDERS + _variables("boundary", "access", "org", "guardrails",
                                       "log_destination", "tags", "network") + f"""
resource "random_uuid" "account" {{}}
resource "random_id" "guard" {{
  for_each    = toset(var.guardrails.public_ip == "denied" ? ["public_ip"] : [])
  byte_length = 4
}}
resource "time_static" "allowance" {{
  count = var.guardrails.public_ip == "allowed" ? 1 : 0
}}
output "cloud_id" {{ value = random_uuid.account.result }}
output "admin_role" {{ value = {admin} }}
output "enforced_by" {{
  value = merge({{ for name in keys(var.guardrails) : name => "cloud" }},
  {{ required_tags = "pipeline" }})
}}
"""
    if name == "boundary":
        state = {"aws": 'bucket = var.state_bucket, region = var.boundary.region',
                 "azure": 'bucket = "tfstate", storage_account = var.state_bucket, '
                          'resource_group = "factory"',
                 "gcp": 'bucket = var.state_bucket'}[cloud]
        identity = {"aws": "", "azure": ', tenant_id = "tenant-1"',
                    "gcp": f', provider = "{IDENTITY["FACTORY_PROVIDER"]}"'}[cloud]
        # On azure a release replaces the deploy role, as the real module does.
        role = """
resource "random_id" "role" {
  keepers     = { subject = var.deploy_subject }
  byte_length = 4
}
""" if cloud == "azure" else ""
        return _PROVIDERS + _variables("boundary", "deploy_subject", "guardrails",
                                       "log_destination", "tags", "network",
                                       "state_bucket") + f"""
resource "terraform_data" "trust" {{
  input = var.deploy_subject
}}
{role}
output "state" {{ value = {{ prefix = "apps/", {state} }} }}
output "deploy_identity" {{ value = {{ deploy_as = "deployer", auth = "oidc"{identity} }} }}
"""
    return _variables("context", "backup_days") + """
resource "terraform_data" "files" {
  input = { backup_days = var.backup_days, boundary = var.context.boundary.id }
}
output "url" { value = "https://example.com" }
"""


def make_catalog(folder, cloud):
    repo = CatalogRepo(folder)
    items = [(f"{cloud}/solutions/{name}", item_version(cloud, name)) for name in FACTORY_ITEMS]
    for path, version in [*items, (f"{cloud}/blueprints/files", "1.0.0")]:
        (repo.path / path).mkdir(parents=True)
        (repo.path / path / "main.tf").write_text(
            _module_text(cloud, path.rpartition("/")[2]), encoding="utf-8")
        repo.release(path, version)
    return repo.path


# ---- Terraform ----

class Died(BaseException):
    """The runner is gone. Nothing of the job runs after this, and no result is left."""


class LocalTerraform(Terraform):
    """The real one, with the state on disk and no provider settings."""

    def __init__(self, world, binary, cloud, env):
        super().__init__(binary, cloud, env)
        self.world, self.labels = world, {}

    def plan(self, root_text, *, lock=True):
        label, local = self.world.localise(root_text)
        plan = super().plan(local, lock=lock)
        self.labels[plan.file] = label, json.loads(root_text)
        return plan

    def apply(self, plan):
        label, root = self.labels[plan.file]
        if label == self.world.die_at:
            self.world.die_at = None
            raise Died
        outputs = super().apply(plan)
        self.world.events.append(("apply", label))
        self.world.applied.append((label, root))
        return outputs

    def outputs(self, root_text):
        return super().outputs(self.world.localise(root_text)[1])


# ---- the world ----

class Job:
    """One job's runner: a fresh folder with its checkouts and the catalogs."""

    def __init__(self, world, ref="main"):
        world.jobs += 1
        self.folder = world.tmp / "jobs" / str(world.jobs)
        self.folder.mkdir(parents=True)
        self.company = world.company.clone(self.folder / "company", ref)
        self.published = world.company.clone(self.folder / "published", PUBLISHED, "--depth", "1")
        self.options = ["--company-folder", self.company, "--published", self.published,
                        "--cloud", world.cloud, "--catalogs", self.folder / "catalogs"]
        # The first command of every job.
        self.code, _, self.err = world.cli("catalogs", "--company-folder", self.company,
                                           "--cloud", world.cloud, "--into",
                                           self.folder / "catalogs")


class World:
    def __init__(self, tmp_path, cloud, catalog_url, capsys, monkeypatch):
        self.tmp, self.cloud, self.capsys, self.monkeypatch = tmp_path, cloud, capsys, monkeypatch
        self.now = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
        self.events, self.applied, self.roles = [], [], []
        self.jobs, self.die_at, self.claims = 0, None, {}
        self.request_file = f"{cloud}/requests/orders.yaml"
        settings = _PER_CLOUD[cloud]
        self.spec = sample("company")
        self.spec.update(cloud=cloud, org=dict(settings["org"]), exceptions=[],
                         factory_state=dict(settings["factory_state"]),
                         mirror={"factory_repo": FACTORY})
        self.spec["iam"]["groups"] = dict(settings["groups"])
        self.spec["guardrails"]["allowed_regions"] = [settings["region"]]
        approved = {item: False for item in load_defaults(cloud)["catalog"]["approved"]
                    if item.split("/")[1] not in FACTORY_ITEMS}
        approved[f"{cloud}/files"] = {"source": "public", "version": "1.0.0"}
        self.spec["catalog"] = {"sources": [{"name": "public", "url": catalog_url}],
                                "approved": approved}
        request = {**sample("request"), "region": settings["region"],
                   "environments": {"dev": {"place": "workloads/nonprod"},
                                    "prod": {"place": "workloads/prod"}}}
        self.company = Repo(tmp_path, COMPANY, 99, {
            f"{cloud}/company.yaml": dump_yaml(self.spec), self.request_file: dump_yaml(request)})
        self.company.push(PUBLISHED, {"README.md": "Records\n"}, start=True)
        self.team = Repo(tmp_path, TEAM, 7654321, {"README.md": "Orders\n"})
        self.api = GitHubApi(self.company, self.team)

    # ---- the stand-ins ----

    def token(self, audience):
        body = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).rstrip(b"=").decode()
        return f"e30.{body}.c2ln"

    def localise(self, root_text):
        """A name for the root, and its text with local state and no provider."""
        root = json.loads(root_text)
        (name, module), = list(root["module"].items())[:1]
        label = (name if name == "foundation" else f"{module['boundary']['id']}/{name}"
                 if name in ("account", "boundary") else
                 f"{module['context']['boundary']['id']}/app")
        (kind, backend), = root["terraform"]["backend"].items()
        parts = {"s3": ("bucket", "key"), "gcs": ("bucket", "prefix"),
                 "azurerm": ("storage_account_name", "container_name", "key")}[kind]
        path = self.tmp.joinpath("state", *(backend[part] for part in parts))
        if kind == "gcs":
            path /= "terraform.tfstate"
        root["terraform"]["backend"] = {"local": {"path": str(path)}}
        del root["provider"]
        return label, json.dumps(root)

    def az(self, identity, env, token):
        assert identity["subscription_id"] == IDENTITY["FACTORY_SUBSCRIPTION_ID"]

        def run(argv):
            if argv[3] == "delete":
                id_ = argv[argv.index("--ids") + 1]
                self.events.append(("delete role", id_))
                self.roles = [role for role in self.roles if role["id"] != id_]
                return None
            return self.roles
        return run

    # ---- running ----

    def job(self, ref="main"):
        job = Job(self, ref)
        assert (job.code, job.err) == (0, "")
        return job

    def cli(self, command, *more):
        code = main(["pipeline", command, *map(str, more)])
        out, err = self.capsys.readouterr()
        assert "Traceback" not in err and "unexpected error" not in err, err
        return code, out, err

    def release(self, tag):
        """The factory's code is the release that the workflow is called at."""
        for module in (company_module, work):
            self.monkeypatch.setattr(module, "__version__", tag.removeprefix("v"))

    def called(self, workflow, event, ref="refs/heads/main", tag=None, **more):
        tag = tag or f"v{self.spec['factory_version']}"
        self.release(tag)
        repository = {"repository": COMPANY, "repository_id": "99"}
        self.claims = {
            **repository, "repository_owner_id": str(OWNER_ID), "ref": ref, "event_name": event,
            "job_workflow_ref": f"{FACTORY}/.github/workflows/{workflow}.yml@refs/tags/{tag}",
            "job_workflow_sha": "a" * 40, **more}

    def check_arguments(self, job, base):
        """The command line of `pipeline check`. `base` is a checkout of main."""
        return ["check", *job.options, "--base", str(base)]

    def check(self, changes):
        """factory-check on a pull request with these files, which is then merged."""
        branch = f"change-{self.jobs}"
        git(self.company.bare, "branch", branch, "main")
        self.company.push(branch, changes)
        self.called("factory-check", "pull_request", ref="refs/pull/1/merge")
        job = self.job(branch)
        base = self.company.clone(job.folder / "base")
        code, out, err = self.cli(*self.check_arguments(job, base))
        assert (code, err) == (0, ""), out + err
        self.merge(branch)
        return out

    def merge(self, branch):
        self.company.pulls.append({"state": "open", "head": {"ref": branch}})
        self.company.merge(branch)

    def apply(self, event):
        """factory-apply: list, foundation, the boundaries at once, and report."""
        self.events.clear()
        self.applied.clear()
        self.called("factory-apply", event,
                    **({"sha": self.company.head()} if event == "push" else {}))
        code, listed, err = self.cli("list", *self.job().options,
                                     *([] if event == "push" else ["--everything"]))
        assert code == 0, err
        boundaries = json.loads(listed)
        results = self.tmp / "results" / str(self.jobs)

        def result(name):
            (results / f"result-{name}").mkdir(parents=True)
            return ["--result", results / f"result-{name}" / "result.json"]

        code, _, err = self.cli("foundation", *self.job().options, *result("foundation"))
        assert code == 0, err
        # The jobs of the matrix start together, so each has its checkout before any publishes.
        started = [(entry["id"], self.job(), [
            "--request", entry["request"], "--env", entry["env"], *result(entry["id"])])
            for entry in boundaries]
        codes = {}
        for id_, job, options in started:
            try:
                codes[id_], _, err = self.cli("boundary", *job.options, *options)
                assert codes[id_] == 0, err
            except Died:
                self.capsys.readouterr()
                codes[id_] = None
        for id_, job, options in started:
            if codes[id_] == 0:
                codes[id_], _, err = self.cli("handover", *job.options, *options)
                assert codes[id_] == 0, err
        file = self.tmp / "listed.json"
        file.write_text(listed, encoding="utf-8")
        # Without the catalogs, which this job does not clone.
        options = self.job().options[:-2]
        code, summary, err = self.cli("report", *options, "--results", results,
                                      "--listed", file)
        assert code == (1 if None in codes.values() else 0), err
        statuses = {path.parent.name.removeprefix("result-"):
                    json.loads(path.read_text(encoding="utf-8"))["status"]
                    for path in sorted(results.rglob("result.json"))}
        return [entry["id"] for entry in boundaries], statuses, summary

    # ---- what there is ----

    def published(self):
        files = self.company.files(PUBLISHED)
        del files["README.md"]
        return files

    def records(self, *ids):
        """The files that these boundaries have on factory-published once applied."""
        return {f"{self.cloud}/{kind}/{id_}{suffix}" for id_ in ids for kind, suffix in (
            ("applied", ".json"), ("attempts", ".tf.json"), ("handoffs", ".yaml"))}

    def record(self, id_):
        return json.loads(self.published()[f"{self.cloud}/applied/{id_}.json"])

    def handoff(self, id_):
        return yaml.safe_load(self.published()[f"{self.cloud}/handoffs/{id_}.yaml"])

    def subject_applied(self):
        """The sign-in subjects of the boundary roots that the last run applied, for dev."""
        return [re.search(r"@refs/tags/(v[0-9.]+):",
                          root["module"]["boundary"]["deploy_subject"])[1]
                for label, root in self.applied if label == f"{DEV}/boundary"]

    def app_state(self, id_):
        """The settings in the app's state, where the boundary's handoff says it is."""
        state = self.handoff(id_)["state"]
        storage = [state["storage_account"]] if self.cloud == "azure" else []
        file = self.tmp.joinpath("state", *storage, state["bucket"], "apps",
                                 "terraform.tfstate")
        if not file.exists():
            return None
        resources = json.loads(file.read_text(encoding="utf-8"))["resources"]
        return resources[0]["instances"][0]["attributes"]["input"]["value"]

    # ---- the team ----

    def team_files(self, env, backup_days):
        app = {"schema": "app/v1", "boundary": "./handoff.yaml", "use": [
            {"blueprint": f"{self.cloud}/files", "settings": {"backup_days": backup_days}}]}
        return {f"deploy/{self.cloud}/{env}/app.yaml": dump_yaml(app)}

    def team_release(self):
        """The release that the team's workflow calls, as the factory delivered it."""
        text = self.team.files()[".github/workflows/cloud-deploy.yml"]
        return re.search(r"app-deploy\.yml@(v[0-9.]+)", text)[1]

    def places(self, commit):
        """What the team's workflow lists: its `list` step, run in a checkout."""
        folder = self.team.clone(self.tmp / "jobs" / f"places-{self.jobs}")
        git(folder, "checkout", "--quiet", "--detach", commit)
        doc = yaml.safe_load((folder / ".github/workflows/cloud-deploy.yml").read_text())
        step, = (step for step in doc["jobs"]["list"]["steps"] if "run" in step)
        output = folder.with_suffix(".output")
        subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=folder, check=True,
                       env={**os.environ, "GITHUB_OUTPUT": str(output)})
        return json.loads(output.read_text().removeprefix("places="))

    def app(self, event="push", env="dev", commit=None, tag=None):
        """app-deploy for one environment: (exit code, summary, problems)."""
        commit = commit or self.team.head()
        ref = "refs/pull/2/merge" if event == "pull_request" else "refs/heads/main"
        self.called("app-deploy", event, ref=ref, tag=tag or self.team_release(),
                    environment=env, sha=commit)
        self.claims.update(repository=TEAM, repository_id=str(self.team.id))
        job = Job(self)
        if job.code:
            return job.code, "", job.err
        team = self.team.clone(job.folder / "team")
        git(team, "checkout", "--quiet", "--detach", commit)
        return self.cli("app", *job.options, "--team-folder", team, "--env", env)

    def deploy(self):
        """A push to the team's default branch, and what its workflow then does."""
        commit = self.team.head()
        places = self.places(commit)
        assert places == [{"cloud": self.cloud, "env": "dev"}]  # prod has no app yet
        code, out, err = self.app(commit=commit)
        assert (code, err) == (0, ""), out + err
        assert "**Applied.**" in out
        return commit


@pytest.fixture
def make_world(tmp_path, git_server, monkeypatch, capsys):  # noqa: F811
    if not os.environ.get("TERRAFORM"):
        pytest.skip("TERRAFORM is not set")
    for name, value in {
            **IDENTITY, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.invalid/r?a=1",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "ask"}.items():
        monkeypatch.setenv(name, value)
    # Every root's folder, so that all is inside the test's own.
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(github, "_pause", lambda seconds: None)

    def make(cloud):
        git_server.serve("acme/catalog.git", make_catalog(tmp_path / "catalog", cloud))
        world = World(tmp_path, cloud, f"{git_server.url}acme/catalog.git", capsys, monkeypatch)
        event = tmp_path / "event.json"
        event.write_text(json.dumps(
            {"repository": {"id": world.team.id, "default_branch": "main"}}), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        monkeypatch.setattr(common, "OUTSIDE", common.Outside(
            token=world.token, terraform=lambda *given: LocalTerraform(world, *given),
            api=lambda: world.api, az=world.az, now=lambda: world.now,
            wait=lambda seconds: world.events.append(("wait", seconds))))
        return world
    return make


# ---- the stages ----

def first_merge(world):
    """The first run dies between prod's two applies, and the nightly one finishes it."""
    cloud = world.cloud
    out = world.check({f"{cloud}/company.yaml": dump_yaml(world.spec)})
    assert "### `foundation`" in out and "its place `workloads/nonprod` does not exist yet" in out

    world.die_at = f"{PROD}/boundary"
    listed, statuses, summary = world.apply("push")
    assert listed == [DEV, PROD]
    assert statuses == {"foundation": "applied", DEV: "applied"}
    assert f"`{PROD}`: no result" in summary
    assert ("apply", f"{PROD}/account") in world.events
    assert ("apply", f"{PROD}/boundary") not in world.events
    # Its attempt is out, so the next run knows. Its handoff is not, and its team heard nothing.
    assert set(world.published()) == world.records(DEV) | {f"{cloud}/attempts/{PROD}.tf.json"}
    assert world.record(DEV)["delivered"] is True
    assert list(world.team.open_pulls()) == [f"cloud-factory/{cloud}-dev"]

    listed, statuses, _ = world.apply("schedule")
    assert sorted(listed) == [DEV, PROD]
    assert statuses == {"foundation": "applied", DEV: "applied", PROD: "applied"}
    # Both published over each other's commits, and neither lost a file.
    assert set(world.published()) == world.records(DEV, PROD)
    assert all(world.record(id_)["delivered"] for id_ in (DEV, PROD))
    assert sorted(world.team.open_pulls()) == [f"cloud-factory/{cloud}-{env}"
                                               for env in ("dev", "prod")]
    assert not world.company.open_pulls() and not world.company.issues


def team_deploys(world):
    """The team takes its handoffs, plans in a pull request and deploys by pushing."""
    cloud, before = world.cloud, world.published()
    for env, id_ in (("dev", DEV), ("prod", PROD)):
        world.team.merge(f"cloud-factory/{cloud}-{env}")
        assert (yaml.safe_load(world.team.files()[f"deploy/{cloud}/{env}/handoff.yaml"])
                == world.handoff(id_))
    world.team.push("main", world.team_files("dev", 7))

    code, out, err = world.app("pull_request")
    assert (code, err) == (0, "") and "only plans" in out
    assert world.app_state(DEV) is None
    first = world.deploy()
    assert world.app_state(DEV) == {"backup_days": 7, "boundary": DEV}

    world.team.push("main", world.team_files("dev", 8))
    world.deploy()
    code, out, err = world.app(commit=first)  # the old run, started again
    assert (code, err) == (0, "") and "**Not applied:** a newer commit" in out
    assert world.app_state(DEV)["backup_days"] == 8
    assert world.published() == before


def exception(world, expires):
    return {"guardrail": "public_ip", "value": "allowed", "reason": "a demo for a customer",
            "boundaries": [DEV], "expires": expires}


def stopped(world, statuses, root, removal):
    """The boundary stopped, and one pull request names what it would remove."""
    assert statuses[DEV] == "stopped"
    proposed = yaml.safe_load(world.company.files(
        f"cloud-factory/approve-{world.cloud}")[f"{world.cloud}/approvals.yaml"])
    entry, = (entry for entry in proposed["approve"] if entry["root"] == root)
    assert removal in [r["address"] for r in entry["removals"]]
    return entry


def exception_is_approved_and_expires(world):
    cloud, spec = world.cloud, f"{world.cloud}/company.yaml"
    before = world.published()
    expires = (world.now + timedelta(20)).date().isoformat()
    world.spec["exceptions"] = [exception(world, expires)]
    out = world.check({spec: dump_yaml(world.spec)})
    assert f"`{GUARD}`: `delete`" in out

    listed, statuses, _ = world.apply("push")
    assert listed == [DEV]  # only the boundary that the exception names
    first = stopped(world, statuses, f"{DEV}/account", GUARD)
    assert world.published() == before

    world.company.merge(f"cloud-factory/approve-{cloud}")
    used = world.company.files()[f"{cloud}/approvals.yaml"]
    listed, statuses, _ = world.apply("push")
    assert statuses == {"foundation": "applied", DEV: "applied"}
    assert world.handoff(DEV)["guardrails"]["public_ip"]["value"] == "allowed"
    assert world.handoff(PROD)["guardrails"]["public_ip"]["value"] == "denied"
    assert set(world.published()) == world.records(DEV, PROD)

    # The team's copy is out of date until it merges the new one.
    code, _, err = world.app()
    assert code == 1 and "is not what the factory published last" in err
    world.team.merge(f"cloud-factory/{cloud}-dev")
    world.deploy()

    # Within 14 days of its end, one issue says so.
    assert not world.company.issues
    world.now += timedelta(9)
    for _ in range(2):
        world.apply("schedule")
    warning, = world.company.issues
    assert warning["title"] == f"Exception for {DEV} ends on {expires}: public_ip"

    # After it, the guardrail should go back on, but that removes something, so it waits.
    world.now += timedelta(12)
    listed, statuses, _ = world.apply("schedule")
    assert statuses == {"foundation": "applied", DEV: "stopped", PROD: "applied"}
    stopped(world, statuses, f"{DEV}/account", ALLOWANCE)
    _, still = world.company.issues
    assert still["title"] == (f"Guardrail still off for {DEV}: public_ip, exception ended on "
                              f"{expires}")
    assert world.handoff(DEV)["guardrails"]["public_ip"]["value"] == "allowed"

    world.company.merge(f"cloud-factory/approve-{cloud}")
    listed, statuses, _ = world.apply("push")
    assert statuses[DEV] == "applied" and DEV in listed
    assert world.handoff(DEV)["guardrails"]["public_ip"]["value"] == "denied"
    assert set(world.published()) == world.records(DEV, PROD)
    world.team.merge(f"cloud-factory/{cloud}-dev")
    world.deploy()

    # The first approval, put back, does not work again: the state has moved on.
    world.spec["exceptions"] = [exception(world, (world.now + timedelta(30)).date().isoformat())]
    before = world.published()
    world.company.push("main", {spec: dump_yaml(world.spec), f"{cloud}/approvals.yaml": used})
    listed, statuses, _ = world.apply("push")
    again = stopped(world, statuses, f"{DEV}/account", GUARD)
    assert again["removals"] == first["removals"] and again["serial"] > first["serial"]
    assert world.published() == before
    world.spec["exceptions"] = []
    world.company.push("main", {spec: dump_yaml(world.spec)})


def new_releases_after_a_run_that_died(world):
    """Azure only: a release replaces the deploy role, and a run that dies may leave one."""
    cloud, spec = world.cloud, f"{world.cloud}/company.yaml"
    approve = f"cloud-factory/approve-{cloud}"

    def upgrade(version):
        world.spec["factory_version"] = version
        world.company.push("main", {spec: dump_yaml(world.spec)})

    upgrade("0.3.0")
    _, statuses, _ = world.apply("push")
    assert statuses == {"foundation": "applied", DEV: "stopped", PROD: "stopped"}

    world.company.merge(approve)
    old, team_pulls = world.record(DEV), len(world.team.pulls)
    world.die_at = f"{DEV}/boundary"
    _, statuses, _ = world.apply("push")
    assert statuses == {"foundation": "applied", PROD: "applied"}
    # The account got the new release, so the record fits nothing until the boundary has too.
    assert world.record(DEV) == {**old, "fingerprint": "0" * 64, "attempt": None}
    assert "@refs/tags/v0.3.0:" in world.published()[f"{cloud}/attempts/{DEV}.tf.json"]
    assert len(world.team.pulls) == team_pulls + 1  # prod's new workflow only

    subscription = f"/subscriptions/{world.handoff(DEV)['boundary']['cloud_id']}"
    role = {"id": f"{subscription}/providers/Microsoft.Authorization/roleAssignments/"
                  "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "scope": subscription, "roleDefinitionName": f"factory-deploy-{DEV}"}
    reader = {**role, "id": role["id"].replace("a", "b"), "roleDefinitionName": "Reader"}
    world.roles = [role, reader]

    upgrade("0.4.0")
    _, statuses, _ = world.apply("push")
    assert statuses[DEV] == "stopped"
    # What the dead run left is taken away and waited for, then its own root is applied again,
    # and only then comes the new subject, which needs an approval of its own.
    assert world.roles == [reader]
    dev = [event for event in world.events
           if event[0] in ("delete role", "wait") or event == ("apply", f"{DEV}/boundary")]
    assert dev[:3] == [("delete role", role["id"]), ("wait", 600), ("apply", f"{DEV}/boundary")]
    assert world.subject_applied() == ["v0.3.0"]
    assert world.record(DEV)["attempt"] is None

    world.company.merge(approve)
    _, statuses, _ = world.apply("push")
    assert statuses[DEV] == "applied"
    assert world.subject_applied() == ["v0.3.0", "v0.4.0"]
    assert world.record(DEV)["attempt"] is not None
    assert set(world.published()) == world.records(DEV, PROD)

    # The team's workflow still calls the first release, whose first command refuses the company.
    assert world.team_release() == "v0.2.0"
    code, _, err = world.app()
    assert code == 1 and ("this workflow calls the factory's release v0.2.0, but the company uses "
                          "another; merge the factory's newest pull request") in err
    world.team.merge(f"cloud-factory/{cloud}-dev")
    assert world.team_release() == "v0.4.0"
    world.deploy()


@pytest.mark.parametrize("cloud", CLOUDS)
def test_from_a_merge_to_a_deployed_app(make_world, cloud):
    world = make_world(cloud)
    first_merge(world)
    team_deploys(world)
    exception_is_approved_and_expires(world)
    if cloud == "azure":
        new_releases_after_a_run_that_died(world)
