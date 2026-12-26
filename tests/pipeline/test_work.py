import re
from dataclasses import replace
from datetime import timedelta

import pytest

from cloud_factory.pipeline import work
from cloud_factory.pipeline.records import Records
from cloud_factory.pipeline.work import due, fingerprint
from conftest import TODAY

AT = "2026-12-20T09:00:00Z"


@pytest.fixture
def records(tmp_path):
    return Records(tmp_path, "aws")


@pytest.fixture
def apply(company, approved, records):
    """Record a boundary as applied and, unless told otherwise, delivered."""
    def apply(boundary, today=TODAY, at=AT, delivered=True):
        records.write_attempt(boundary.id, "root")
        records.write_applied(boundary.id, fingerprint(company, boundary, approved, today),
                              "handoff\n", at)
        if delivered:
            records.mark_delivered(boundary.id)
    return apply


@pytest.fixture
def ids(company, boundaries, approved, records):
    """The IDs that are due."""
    def ids(today=TODAY, *, everything=False, found=None):
        return [b.id for b in due(company, boundaries if found is None else found, approved,
                                  records, today, everything=everything)]
    return ids


@pytest.fixture
def applied(boundaries, apply):
    """Both boundaries are applied and delivered."""
    for boundary in boundaries:
        apply(boundary)


def exception(boundary_id, expires):
    return {"guardrail": "public_ip", "value": "allow", "boundaries": [boundary_id],
            "expires": expires.isoformat(), "reason": "a test"}


def test_a_fingerprint_is_a_sha256_and_always_the_same(company, boundaries, approved):
    found = fingerprint(company, boundaries[0], approved, TODAY)
    assert re.fullmatch(r"[0-9a-f]{64}", found)
    assert found == fingerprint(dict(reversed(company.items())), boundaries[0],
                                dict(reversed(approved.items())), TODAY + timedelta(1))
    assert found != fingerprint(company, boundaries[1], approved, TODAY)


def test_new_boundaries_are_due(ids):
    assert ids() == ["acme-orders-dev", "acme-orders-prod"]


def test_nothing_changed_means_nothing_is_due(applied, ids):
    assert ids() == []
    assert ids(TODAY + timedelta(100)) == []


def test_everything_takes_all(applied, ids):
    assert ids(everything=True) == ["acme-orders-dev", "acme-orders-prod"]


def test_a_changed_setting_makes_every_boundary_due(applied, company, ids):
    company["tags"]["team"] = "new"
    assert len(ids()) == 2


def test_a_changed_boundary_is_due(applied, boundaries, ids):
    changed = [replace(boundaries[0], place="workloads/prod"), boundaries[1]]
    assert ids(found=changed) == ["acme-orders-dev"]


def test_an_exception_for_another_boundary_changes_nothing(applied, company, ids):
    company["exceptions"] = [exception("acme-orders-prod", TODAY)]
    assert ids() == ["acme-orders-prod"]


def test_the_day_after_an_exception_expires_the_boundary_is_due(company, boundaries, apply,
                                                               ids):
    company["exceptions"] = [exception("acme-orders-dev", TODAY + timedelta(3))]
    for boundary in boundaries:
        apply(boundary)
    assert ids(TODAY + timedelta(3)) == []
    assert ids(TODAY + timedelta(4)) == ["acme-orders-dev"]


def test_a_boundary_that_failed_is_due_again(applied, records, ids):
    records.write_attempt("acme-orders-prod", "another root")
    assert ids() == ["acme-orders-prod"]
    # Going back to the root that was applied does not say what the cloud holds now.
    records.write_attempt("acme-orders-prod", "root")
    assert ids() == ["acme-orders-prod"]


def test_the_same_root_tried_again_and_not_finished_is_due(company, boundaries, approved,
                                                          applied, records, ids):
    boundary = boundaries[1]
    # A nightly run writes the root it applied before, and its apply may die halfway.
    records.write_attempt(boundary.id, "root")
    assert records.unfinished(boundary.id)
    assert ids() == [boundary.id]
    records.write_applied(boundary.id, fingerprint(company, boundary, approved, TODAY),
                          "handoff\n", AT)
    records.mark_delivered(boundary.id)
    assert not records.unfinished(boundary.id)
    assert ids() == []


def test_a_first_try_that_failed_is_due(records, boundaries, apply, ids):
    apply(boundaries[0])
    records.write_attempt("acme-orders-prod", "root")
    assert records.unfinished("acme-orders-prod")
    assert ids() == ["acme-orders-prod"]


def test_an_undelivered_handoff_is_due(boundaries, apply, records, ids):
    apply(boundaries[0])
    apply(boundaries[1], delivered=False)
    assert ids() == ["acme-orders-prod"]
    records.mark_delivered("acme-orders-prod")
    assert ids() == []


def test_a_new_catalog_version_makes_every_boundary_due(applied, approved, ids):
    name = "aws/api-postgres"
    approved[name] = replace(approved[name], version="1.3.0")
    assert len(ids()) == 2


def test_a_new_factory_version_makes_every_boundary_due(applied, ids, monkeypatch):
    monkeypatch.setattr(work, "__version__", "9.0.0")
    assert len(ids()) == 2


def many(boundary, count):
    return [replace(boundary, id=f"acme-app{index:03}-dev") for index in range(count)]


def test_at_most_250_and_the_longest_waiting_first(boundaries, apply, ids, capsys):
    assert work.LIMIT == 250
    found = many(boundaries[0], 253)
    # Never applied, then by the date of the last success, then by ID.
    apply(found[1], at="2026-12-25T09:00:00Z", delivered=False)
    apply(found[2], at="2026-12-01T09:00:00Z", delivered=False)
    apply(found[3], at="2026-12-01T09:00:00Z", delivered=False)
    apply(found[252], at="2026-11-30T09:00:00Z", delivered=False)
    taken = ids(found=list(reversed(found)), everything=True)
    never = [b.id for b in found if b.id not in {found[i].id for i in (1, 2, 3, 252)}]
    assert taken == never[:249] + [found[252].id]
    assert capsys.readouterr().err == (
        "note: 3 more boundaries are due and wait; one run takes at most 250\n")


def test_no_note_when_all_fit(boundaries, ids, capsys):
    assert len(ids(found=many(boundaries[0], 250))) == 250
    assert capsys.readouterr().err == ""
    assert len(ids(found=many(boundaries[0], 251))) == 250
    assert capsys.readouterr().err == (
        "note: 1 more boundary is due and waits; one run takes at most 250\n")


def test_the_order_among_the_applied_is_oldest_first(boundaries, apply, ids):
    apply(boundaries[0], at="2026-12-25T09:00:00Z")
    apply(boundaries[1], at="2026-12-01T09:00:00Z")
    assert ids(everything=True) == ["acme-orders-prod", "acme-orders-dev"]
