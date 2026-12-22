from pathlib import Path

import pytest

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
