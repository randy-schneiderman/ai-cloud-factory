"""A company with its repo, and stand-ins for all that a job reaches outside: Terraform, GitHub, az
and the clock. Everything that happens is in one list, in order."""
import base64
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cloud_factory.boundaries import state_bucket_name
from cloud_factory.cli import main
from cloud_factory.company import FACTORY_ITEMS, item_version, load_defaults
from cloud_factory.documents import dump_yaml, load_yaml
from cloud_factory.errors import SpecError
from cloud_factory.pipeline import common
from cloud_factory.pipeline.common import Outside
from cloud_factory.pipeline.records import Records
from cloud_factory.pipeline.terraform import Plan
from conftest import CatalogRepo, _PER_CLOUD, sample
from test_github import GitHub

CLOUDS = ("aws", "azure", "gcp")
SUBSCRIPTION = "33333333-3333-3333-3333-333333333333"
IDENTITY = {"FACTORY_DEPLOY_AS": "11111111-1111-1111-1111-111111111111",
            "FACTORY_TENANT_ID": "22222222-2222-2222-2222-222222222222",
            "FACTORY_SUBSCRIPTION_ID": "44444444-4444-4444-4444-444444444444",
            "FACTORY_PROVIDER": "projects/1/locations/global/workloadIdentityPools/f/providers/g",
            "FACTORY_PROJECT": "acme-factory"}
SECRET = "s3cret-value"
DEV, PROD = "acme-orders-dev", "acme-orders-prod"


def removal(address, *actions, type_="aws_thing"):
    return {"address": address, "type": type_, "mode": "managed",
            "change": {"actions": list(actions or ("delete",)), "before": {"x": SECRET},
                       "after": None}}


def role_assignment(guid):
    return (f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Authorization/roleAssignments/"
            f"{guid * 8}-{guid * 4}-{guid * 4}-{guid * 4}-{guid * 12}")


class Terraform:
    def __init__(self, world, binary, cloud, env):
        self.world, self.env = world, env
        world.terraforms.append((binary, cloud, env))
        self.made = []

    def _happens(self, what, root, *more):
        self.world.events.append((what, root, *more))
        if (what, root) in self.world.broken:
            error = self.world.broken[what, root]
            raise error if isinstance(error, Exception) else SpecError([error])

    def plan(self, text, *, lock=True):
        root = root_of(text)
        self.world.plans.append((root, json.loads(text)))
        self._happens("plan", root, lock)
        world = self.world
        changes = world.changes.get(root, [])
        doc = {"format_version": "1.2", "errored": False, "complete": True,
               "resource_changes": changes, **world.prior.get(root, {})}
        plan = Plan(Path("/nowhere"), Path("/nowhere/plan"), doc,
                    *world.states.get(root, (f"lineage of {root}", 7)))
        self.made.append((plan, root, text))
        return plan

    def apply(self, plan):
        for made, root, text in self.made:
            if made is plan:
                self._happens("apply", root)
                self.world.applied.append((root, json.loads(text)))
                return self.world.outputs_of(root)
        pytest.fail("a plan was applied that was not made here")

    def outputs(self, text):
        root = root_of(text)
        self._happens("outputs", root)
        return self.world.outputs_of(root)


def root_of(text):
    doc = json.loads(text)
    (name, module), = doc["module"].items()
    return name if name == "foundation" else f"{module['boundary']['id']}/{name}"


class World:
    def __init__(self, tmp_path, cloud, catalog, monkeypatch, capsys):
        self.cloud, self.catalog, self.capsys = cloud, catalog, capsys
        self.tmp, self.company, self.published = tmp_path, tmp_path / "company", tmp_path / "pub"
        self.base = tmp_path / "base"  # main, as `check` sees it beside a pull request
        self.published.mkdir()
        self.events, self.applied, self.terraforms, self.snapshots = [], [], [], []
        self.broken, self.changes, self.prior, self.states = {}, {}, {}, {}
        self.plans = []  # every root that was planned
        self.roles, self.places = [], None
        self.team = GitHub()
        self.home = GitHub("acme/cloud-factory-company", 99, 1234567)
        self.now = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
        self.claims = {
            "repository": "acme/cloud-factory-company", "repository_id": "99",
            "repository_owner_id": "1234567", "ref": "refs/heads/main", "event_name": "push",
            "job_workflow_ref": "acme/cloud-factory/.github/workflows/factory-apply.yml"
                                "@refs/tags/v0.2.0", "job_workflow_sha": "a" * 40}
        for name, value in {**IDENTITY, "ACTIONS_ID_TOKEN_REQUEST_URL": "https://t.example/r?a=1",
                            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "ask"}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("TERRAFORM", raising=False)
        monkeypatch.setattr(common, "OUTSIDE", Outside(
            token=self.token, terraform=lambda *given: Terraform(self, *given),
            api=lambda: self.api, publish=self.publish, az=self.az,
            wait=lambda seconds: self.events.append(("wait", seconds)), now=lambda: self.now))
        settings = _PER_CLOUD[cloud]
        self.doc = sample("company")
        self.doc.update(cloud=cloud, org=dict(settings["org"]), exceptions=[],
                        factory_state=dict(settings["factory_state"]),
                        mirror={"factory_repo": "acme/cloud-factory"})
        self.doc["iam"]["groups"] = dict(settings["groups"])
        self.doc["guardrails"]["allowed_regions"] = [settings["region"]]
        self.doc["catalog"] = {
            "sources": [{"name": "public", "url": "https://github.com/acme/catalog.git"}],
            "approved": {item: False for item in load_defaults(cloud)["catalog"]["approved"]
                         if item.split("/")[1] not in FACTORY_ITEMS}}
        self.request = {**sample("request"), "region": settings["region"],
                        "environments": {"dev": {"place": "workloads/nonprod"},
                                         "prod": {"place": "workloads/prod"}}}
        self.save()
        self.merge()

    def merge(self):
        """Make main hold what the company folder does."""
        shutil.rmtree(self.base, ignore_errors=True)
        shutil.copytree(self.company, self.base)

    def save(self):
        folder = self.company / self.cloud
        (folder / "requests").mkdir(parents=True, exist_ok=True)
        (folder / "company.yaml").write_text(dump_yaml(self.doc), encoding="utf-8")
        (folder / "requests" / "orders.yaml").write_text(dump_yaml(self.request),
                                                         encoding="utf-8")

    def exception(self, expires, guardrail="public_ip", value="allowed", boundaries=(DEV,),
                  reason="a demo for a customer"):
        self.doc["exceptions"].append({"guardrail": guardrail, "value": value, "reason": reason,
                                       "boundaries": list(boundaries), "expires": expires})
        self.save()

    def approve(self, *entries):
        path = self.company / self.cloud / "approvals.yaml"
        path.write_text(dump_yaml({"schema": "approvals/v1", "approve": list(entries)}),
                        encoding="utf-8")

    # ---- the stand-ins ----

    def token(self, audience):
        body = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).rstrip(b"=").decode()
        return f"e30.{body}.c2ln"

    def api(self, argv, body=None):
        self.events.append(("github", argv[5], argv[6].partition("?")[0]))
        hub = self.home if self.home.repo in argv[6] else self.team
        return hub(argv, body)

    def publish(self, records, message):
        assert records.folder == self.published
        self.events.append(("publish", message))
        self.snapshots.append(self.files())
        if ("publish", message) in self.broken:
            raise SpecError([self.broken["publish", message]])

    def files(self):
        return {path.relative_to(self.published).as_posix(): path.read_text(encoding="utf-8")
                for path in sorted(self.published.rglob("*")) if path.is_file()}

    def az(self, identity, env, token):
        assert identity["subscription_id"] == IDENTITY["FACTORY_SUBSCRIPTION_ID"]
        assert Path(env["AZURE_CONFIG_DIR"]).is_dir()
        self.events.append(("az", "login"))

        def run(argv):
            assert SUBSCRIPTION in argv
            self.events.append(("az", argv[3]))
            if argv[3] == "delete":
                self.roles = [r for r in self.roles if r["id"] != argv[argv.index("--ids") + 1]]
                return None
            return self.roles
        return run

    def outputs_of(self, root):
        id_, _, kind = root.partition("/")
        if root == "foundation":
            if self.places == {}:
                return {}
            values = {"place_ids": self.places or {
                place: f"id-of-{place}" for place in ("platform", "workloads/prod",
                                                      "workloads/nonprod")}}
        elif kind == "account":
            values = {"boundary_id": id_,
                      "cloud_id": {"aws": "111122223333", "azure": SUBSCRIPTION, "gcp": id_}[
                          self.cloud],
                      "enforced_by": dict.fromkeys(
                          ("allowed_regions", "public_ip", "public_storage", "identity_keys",
                           "encryption_at_rest", "audit_logs", "required_tags"), "cloud")}
            if self.cloud == "aws":
                values["admin_role"] = "arn:aws:iam::111122223333:role/FactoryAdmin"
        else:
            bucket = state_bucket_name(self.cloud, id_)
            state = {"bucket": bucket, "prefix": "apps/"}
            identity = {"deploy_as": "deployer", "auth": "oidc"}
            if self.cloud == "aws":
                state["region"] = "us-east-1"
            elif self.cloud == "azure":
                state = {"bucket": "tfstate", "prefix": "apps/", "storage_account": bucket}
                identity["tenant_id"] = "tenant-1"
            else:
                identity["provider"] = IDENTITY["FACTORY_PROVIDER"]
            values = {"boundary_id": id_, "state": state, "deploy_identity": identity}
        return {name: {"value": value, "type": "dynamic", "sensitive": False}
                for name, value in values.items()}

    # ---- running ----

    @property
    def records(self):
        return Records(self.published, self.cloud)

    def run(self, command, *more, catalog=None):
        """(exit code, stdout, stderr) of one pipeline command. `report` takes no catalog."""
        if command == "check":
            more = ("--base", self.base, *more)
        code = main(["pipeline", command, "--company-folder", str(self.company), "--published",
                     str(self.published), "--cloud", self.cloud,
                     *(["--catalog", f"public={self.catalog}"]
                       if (command != "report" if catalog is None else catalog) else []),
                     *map(str, more)])
        out, err = self.capsys.readouterr()
        assert "Traceback" not in err and SECRET not in out + err
        return code, out, err

    def result(self, id_="foundation"):
        path = self.tmp / "results" / f"result-{id_}" / "result.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def _result_option(self, id_):
        path = self.tmp / "results" / f"result-{id_}"
        path.mkdir(parents=True, exist_ok=True)
        return "--result", path / "result.json"

    def foundation(self):
        code, out, err = self.run("foundation", *self._result_option("foundation"))
        return code, self.result(), err

    def _one_boundary(self, command, env):
        id_ = f"acme-orders-{env}"
        code, _, err = self.run(command, "--request", f"{self.cloud}/requests/orders.yaml",
                                "--env", env, *self._result_option(id_))
        return code, self.result(id_), err

    def apply_boundary(self, env="dev"):
        return self._one_boundary("boundary", env)

    def handover(self, env="dev"):
        return self._one_boundary("handover", env)

    def boundary(self, env="dev"):
        """Both steps of a boundary's job, as the workflow runs them: the second only when the
        first succeeded."""
        code, result, err = self.apply_boundary(env)
        if code:
            return code, result, err
        code, result, more = self.handover(env)
        return code, result, err + more

    def report(self, listed=None):
        path = self.tmp / "listed.json"
        if listed is None:
            code, text, _ = self.run("list", "--everything")
        else:
            text = listed if isinstance(listed, str) else json.dumps(
                [{"id": id_, "request": "r", "env": "e"} for id_ in listed])
        path.write_text(text, encoding="utf-8")
        return self.run("report", "--results", self.tmp / "results", "--listed", path)

    def did(self, *what):
        """The events of these kinds."""
        return [event for event in self.events if event[0] in what]

    def new_run(self):
        """What a later run finds: the records, and nothing of the one before."""
        self.events.clear()
        self.applied.clear()
        self.plans.clear()
        self.snapshots.clear()
        shutil.rmtree(self.tmp / "results", ignore_errors=True)


@pytest.fixture(scope="session")
def catalogs(tmp_path_factory):
    found = {}

    def give(cloud):
        if cloud not in found:
            repo = CatalogRepo(tmp_path_factory.mktemp(f"catalog-{cloud}") / "catalog")
            for name in FACTORY_ITEMS:
                repo.release(f"{cloud}/solutions/{name}", item_version(cloud, name))
            found[cloud] = repo.path
        return found[cloud]
    return give


@pytest.fixture
def world(tmp_path, catalogs, monkeypatch, capsys):
    """Make the company on a cloud."""
    return lambda cloud="aws": World(tmp_path, cloud, catalogs(cloud), monkeypatch, capsys)


@pytest.fixture
def aws(world):
    return world("aws")


@pytest.fixture
def azure(world):
    return world("azure")


def issues(world):
    return {issue["title"]: issue["body"] for issue in world.home.issues}


def approvals(world, branch="cloud-factory/approve-{}"):
    """The approvals.yaml that the report proposes, or None."""
    if not world.home.pulls:
        return None
    path = world.tmp / "proposed.yaml"
    files = world.home.files(branch.format(world.cloud))
    path.write_text(files[f"{world.cloud}/approvals.yaml"], encoding="utf-8")
    return load_yaml(path)
