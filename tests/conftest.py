import copy
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from cloud_factory.apps import Use, check_app
from cloud_factory.boundaries import expand_request, state_bucket_name
from cloud_factory.catalog import CatalogItem
from cloud_factory.company import effective_company
from cloud_factory.documents import dump_yaml, load_yaml
from cloud_factory.handoff import build_handoff
from cloud_factory.render import render_account, render_app, render_boundary, render_foundation

SAMPLES = Path(__file__).parent / "samples"
# The day the handoff fixtures are built on.
TODAY = date(2026, 12, 22)


def sample(name: str) -> dict:
    """A fresh copy of a valid sample document."""
    return load_yaml(SAMPLES / "valid" / f"{name}.yaml")


@pytest.fixture
def company_doc():
    """The company's own partial file."""
    return sample("company")


@pytest.fixture
def company(company_doc):
    """The effective settings of the sample company (acme, aws)."""
    return effective_company(company_doc)


# What a company's own file says differently on each cloud.
_PER_CLOUD = {
    "azure": {
        "org": {"root_id": "00000000-0000-0000-0000-000000000000", "billing_id": "1234567",
                "audit_log_destination": "/subscriptions/s/storageAccounts/acmeaudit"},
        "groups": {"platform-team": "11111111-1111-1111-1111-111111111111",
                   "team-orders": "22222222-2222-2222-2222-222222222222"},
        "factory_state": {"bucket": "tfstate", "prefix": "factory/",
                          "storage_account": "acmefactorytfstate", "resource_group": "acme-factory"},
        "region": "eastus",
    },
    "aws": {
        "org": {"root_id": "r-ab12", "billing_id": "111122223333",
                "audit_log_destination": "arn:aws:s3:::acme-audit-logs",
                "account_email": "aws+{boundary}@acme.com"},
        "groups": {"platform-team": "906790d2-0001", "team-orders": "906790d2-0002"},
        "factory_state": {"bucket": "acme-factory-tfstate", "prefix": "factory/",
                          "region": "us-east-1"},
        "region": "us-east-1",
    },
    "gcp": {
        "org": {"root_id": "123456789012", "billing_id": "000000-000000-000000",
                "audit_log_destination": "storage.googleapis.com/acme-audit-logs"},
        "groups": {"platform-team": "platform@acme.example", "team-orders": "orders@acme.example"},
        "factory_state": {"bucket": "acme-factory-tfstate", "prefix": "factory/"},
        "region": "us-east1",
    },
}


@pytest.fixture
def make_company():
    """A valid effective company on the given cloud: azure, aws or gcp."""
    def make(cloud: str) -> dict:
        doc = sample("company")
        settings = _PER_CLOUD[cloud]
        doc["cloud"] = cloud
        doc["org"] = dict(settings["org"])
        doc["iam"]["groups"] = dict(settings["groups"])
        doc["factory_state"] = dict(settings["factory_state"])
        doc["guardrails"]["allowed_regions"] = [settings["region"]]
        return effective_company(doc)
    return make


@pytest.fixture
def effective_doc():
    return sample("effective")


@pytest.fixture
def request_doc():
    return sample("request")


@pytest.fixture
def handoff_doc():
    return sample("handoff")


@pytest.fixture
def app_doc():
    return sample("app")


@pytest.fixture
def catalog_item_doc():
    return sample("catalog-item")


@pytest.fixture
def make_request():
    """A valid request. `region`, `place` and `network` apply to every environment."""
    def make(app: str = "orders", envs=("dev", "prod"), region: str = "us-east-1",
             place: str = "workloads/nonprod", network: str | None = None) -> dict:
        doc = sample("request")
        doc["app"] = app
        doc["region"] = region
        environment = {"place": place}
        if network is not None:
            environment["network"] = network
        doc["environments"] = {env: dict(environment) for env in envs}
        return doc
    return make


class CatalogRepo:
    """A temporary catalog in its own git repository."""

    FOLDER_TIERS = {"modules": "module", "solutions": "solution", "blueprints": "blueprint"}

    def __init__(self, path: Path):
        self.path = path
        path.mkdir()
        self.git("init", "--quiet")

    def git(self, *args):
        # Nothing may come from the machine's own git settings.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                   GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com")
        subprocess.run(["git", "-C", str(self.path), "-c", "commit.gpgsign=false",
                        "-c", "tag.gpgsign=false",
                        "-c", f"core.excludesFile={os.devnull}", *args],
                       check=True, capture_output=True, env=env)

    def write(self, path: str, version: str = "1.0.0", /, **fields):
        """Write `<path>/item.yaml` without committing. `fields` replace the usual values."""
        cloud, folder, name = path.split("/")
        doc = {"schema": "catalog-item/v1", "item": f"{cloud}/{name}",
               "tier": self.FOLDER_TIERS[folder], "version": version, "fits": "a thing",
               "needs_network": False, "uses": [], "outputs": [],
               "settings": {"type": "object", "additionalProperties": False,
                            "properties": {"backup_days": {"type": "integer", "minimum": 1}}}}
        doc.update(fields)
        (self.path / path).mkdir(parents=True, exist_ok=True)
        (self.path / path / "item.yaml").write_text(dump_yaml(doc), encoding="utf-8")

    def release(self, path: str, version: str, /, **fields):
        """Write the item, commit and tag it `<cloud>/<name>/v<version>`."""
        self.write(path, version, **fields)
        cloud, _, name = path.split("/")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", f"{name} {version}")
        self.git("tag", f"{cloud}/{name}/v{version}")


@pytest.fixture
def catalog_repo(tmp_path):
    return CatalogRepo(tmp_path / "catalog")


def _catalog_item(name, tier, settings, cloud="aws", **fields):
    """An approved item. `settings` are the properties of its settings schema."""
    values = {"version": "1.0.0", "fits": f"A {name}", "needs_network": False, "outputs": (),
              "locked": {}}
    values.update(fields)
    return CatalogItem(
        item=f"{cloud}/{name}", tier=tier, path=f"{cloud}/{tier}s/{name}",
        source_url="https://example.com/catalog.git",
        settings={"type": "object", "additionalProperties": False, "properties": settings},
        **values)


@pytest.fixture
def approved():
    """Approved AWS items by name: every tier, and the items the factory runs itself."""
    text = {"type": "string"}
    items = [
        _catalog_item("api-postgres", "solution",
                      {"size": {"enum": ["small", "large"]}, "backup_days": {"type": "integer"},
                       "allowed_client": text},
                      version="1.2.0", fits="A container API with a managed Postgres database",
                      needs_network=True, outputs=("database_host",),
                      notes=("Read the database password from its secret.",),
                      locked={"backup_days": 30}),
        _catalog_item("vm-backup", "solution", {"database_host": text},
                      needs_network=True, outputs=("instance_id",)),
        _catalog_item("data-landing-zone", "blueprint", {"name": text},
                      outputs=("bucket_name",)),
        _catalog_item("private-ai-docs", "blueprint", {"name": text}),
        _catalog_item("postgres", "module", {}),
        _catalog_item("foundation", "solution", {}),
        _catalog_item("account", "solution", {}),
        _catalog_item("boundary", "solution", {}),
    ]
    return {item.item: item for item in items}


@pytest.fixture
def build(company, make_request, approved):
    """Build the handoff of acme-orders-dev on AWS.

    `trusted` replaces the company's trusted developers. `outputs_extra` is added to what the
    boundary solution returned.
    """
    def make(trusted=None, outputs_extra=None, today=TODAY) -> dict:
        settings = copy.deepcopy(company)
        if trusted is not None:
            settings["iam"]["trusted"] = trusted
        settings["networks"] = [{"name": "shared-dev", "env": "dev", "region": "us-east-1",
                                 "id": "vpc-0abc", "subnets": ["subnet-0abc"]}]
        boundary = expand_request(settings, make_request(envs=("dev",), network="shared-dev"),
                                  today=today)[0]
        account = {"boundary_id": boundary.id, "cloud_id": "111122223333",
                   "admin_role": "arn:aws:iam::111122223333:role/factory-admin",
                   "enforced_by": {name: "pipeline" if name == "required_tags" else "cloud"
                                   for name in settings["guardrails"]}}
        outputs = {
            "boundary_id": boundary.id,
            "state": {"bucket": "acme-orders-dev-tfstate", "prefix": "apps/",
                      "region": "us-east-1"},
            "deploy_identity": {"deploy_as": "arn:aws:iam::111122223333:role/deploy",
                                "auth": "oidc"},
        }
        outputs.update(outputs_extra or {})
        return build_handoff(settings, boundary, account, outputs, approved, today)
    return make


@pytest.fixture
def handoff(build):
    return build()


@pytest.fixture
def boundaries(company, make_request):
    """acme-orders-dev and acme-orders-prod on AWS."""
    return expand_request(company, make_request(), today=TODAY)


# The ID the cloud gives the boundary, and what else its handoff's state holds.
_RENDER = {
    "aws": {"cloud_id": "111122223333",
            "admin_role": "arn:aws:iam::111122223333:role/FactoryAdmin",
            "state": {"region": "us-east-1"}, "identity": {}},
    "azure": {"cloud_id": "sub-1", "admin_role": None,
              "state": {"resource_group": "acme-state"},
              "identity": {"tenant_id": "tenant-1"}},
    "gcp": {"cloud_id": "acme-orders-dev", "admin_role": None, "state": {},
            "identity": {"provider": "projects/123/locations/global/workloadIdentityPools/"
                                     "github/providers/github"}},
}


@pytest.fixture
def render_kind(make_company, make_request):
    """The root `name` (foundation, account or boundary) for acme-orders-dev on `cloud`."""
    def render(cloud: str, name: str) -> dict:
        company = make_company(cloud)
        region = _PER_CLOUD[cloud]["region"]
        boundary = expand_request(company, make_request(envs=("dev",), region=region),
                                  today=TODAY)[0]
        approved = {item.item: item for item in (
            _catalog_item(kind, "solution", {}, cloud=cloud)
            for kind in ("foundation", "account", "boundary"))}
        if name == "foundation":
            return render_foundation(company, approved, {})
        if name == "account":
            return render_account(company, boundary, {boundary.place: "place-1"}, approved,
                                  TODAY)
        account = {"boundary_id": boundary.id,
                   **{key: _RENDER[cloud][key] for key in ("cloud_id", "admin_role")}}
        return render_boundary(company, boundary, account, approved, TODAY)
    return render


@pytest.fixture
def boundary_root(render_kind):
    """The `boundary` root for acme-orders-dev on `cloud`."""
    return lambda cloud: render_kind(cloud, "boundary")


@pytest.fixture
def render_cloud(make_company, make_request):
    """The app root of one API in acme-orders-dev on `cloud`."""
    def render(cloud: str) -> dict:
        company = make_company(cloud)
        region = _PER_CLOUD[cloud]["region"]
        boundary = expand_request(company, make_request(envs=("dev",), region=region),
                                  today=TODAY)[0]
        item = _catalog_item("api-postgres", "solution", {}, cloud=cloud)
        storage = state_bucket_name(cloud, boundary.id)
        # On azure the storage is an account and `bucket` a container inside it.
        where = ({"bucket": "tfstate", "storage_account": storage} if cloud == "azure"
                 else {"bucket": storage})
        outputs = {
            "boundary_id": boundary.id,
            "state": {**where, "prefix": "apps/", **_RENDER[cloud]["state"]},
            "deploy_identity": {"deploy_as": "deployer", "auth": "oidc",
                                **_RENDER[cloud]["identity"]},
        }
        account = {"boundary_id": boundary.id, "cloud_id": _RENDER[cloud]["cloud_id"],
                   "enforced_by": dict.fromkeys(company["guardrails"], "cloud")}
        handoff = build_handoff(company, boundary, account, outputs, {item.item: item}, TODAY)
        return render_app(handoff, [Use("api_postgres", item, {})])
    return render


@pytest.fixture
def all_rendered(render_kind, render_cloud):
    """Every kind of root on every cloud."""
    return ([render_kind(cloud, name) for cloud in _RENDER
             for name in ("foundation", "account", "boundary")]
            + [render_cloud(cloud) for cloud in _RENDER])


@pytest.fixture
def render_with(handoff, approved):
    """The app root of one `api_postgres` use with the given settings, taken as they are."""
    def render(**settings) -> dict:
        return render_app(handoff, [Use("api_postgres", approved["aws/api-postgres"], settings)])
    return render


@pytest.fixture
def app_tf(render_with):
    return render_with(size="small")


@pytest.fixture
def trusted_tf(build, approved, company):
    """A trusted team's app: a worker that takes the API's database host."""
    company["iam"]["trusted"] = [{"group": "team-orders", "boundaries": ["*"]}]
    handoff = build()
    app = {"schema": "app/v1", "boundary": "./handoff.dev.yaml", "use": [
        {"solution": "aws/vm-backup", "name": "worker", "no_blueprint_fits": "no worker",
         "settings": {"database_host": {"from": "api.database_host"}}},
        {"solution": "aws/api-postgres", "name": "api", "no_blueprint_fits": "no database"},
    ]}
    return render_app(handoff, check_app(app, copy.deepcopy(handoff), handoff, approved,
                                         company, TODAY))
