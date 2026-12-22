from pathlib import Path

import pytest

from cloud_factory.company import effective_company
from cloud_factory.documents import load_yaml

SAMPLES = Path(__file__).parent / "samples"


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
        "org": {"root_id": "00000000-0000-0000-0000-000000000000", "billing_id": "1234567"},
        "factory_state": {"bucket": "tfstate", "prefix": "factory/",
                          "storage_account": "acmefactorytfstate", "resource_group": "acme-factory"},
        "region": "eastus",
    },
    "aws": {
        "org": {"root_id": "r-ab12", "billing_id": "111122223333"},
        "factory_state": {"bucket": "acme-factory-tfstate", "prefix": "factory/",
                          "region": "us-east-1"},
        "region": "us-east-1",
    },
    "gcp": {
        "org": {"root_id": "123456789012", "billing_id": "000000-000000-000000"},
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
