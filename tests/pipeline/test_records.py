import hashlib
import json
import os

import pytest

from cloud_factory.errors import SpecError
from cloud_factory.pipeline.records import Records

ID = "acme-orders-dev"
AT = "2026-12-26T09:00:00Z"
PRINT = "a" * 64
ROOT = '{"root": 1}\n'


@pytest.fixture
def records(tmp_path):
    (tmp_path / "published").mkdir()
    return Records(tmp_path / "published", "aws")


def apply(records, boundary_id=ID):
    records.write_attempt(boundary_id, ROOT)
    records.write_applied(boundary_id, PRINT, "handoff: 1\n", AT)


def test_nothing_is_there_at_first(records):
    assert records.applied(ID) is None
    assert records.attempt(ID) is None
    assert not records.handoff_path(ID).exists()


def test_what_is_written_is_read_back(records):
    apply(records)
    assert records.attempt(ID) == ROOT
    assert records.applied(ID) == {
        "fingerprint": PRINT, "at": AT, "delivered": False,
        "attempt": hashlib.sha256(ROOT.encode()).hexdigest()}
    assert records.handoff_path(ID) == records.folder / "aws" / "handoffs" / f"{ID}.yaml"
    assert records.handoff_path(ID).read_text() == "handoff: 1\n"
    records.mark_delivered(ID)
    assert records.applied(ID)["delivered"] is True
    assert records.applied(ID)["at"] == AT


def test_an_attempt_is_unfinished_until_a_success(records):
    assert not records.unfinished(ID)
    records.write_attempt(ID, ROOT)
    assert records.unfinished(ID)
    records.write_applied(ID, PRINT, "h\n", AT)
    assert not records.unfinished(ID)


def test_a_new_attempt_leaves_the_rest_of_the_record(records):
    apply(records)
    records.mark_delivered(ID)
    before = records.applied(ID)
    records.write_attempt(ID, ROOT)
    assert records.applied(ID) == {**before, "attempt": None}
    assert records.unfinished(ID)


def test_delivering_does_not_finish_an_attempt(records):
    apply(records)
    records.write_attempt(ID, ROOT)
    records.mark_delivered(ID)
    assert records.applied(ID)["attempt"] is None
    assert records.unfinished(ID)


def test_a_crash_between_the_two_writes_leaves_it_unfinished(records, monkeypatch):
    apply(records)
    replace = os.replace
    done = []

    def die(old, new):
        # The first write gets through and the next one does not.
        if done:
            raise OSError(28, "No space left on device")
        done.append(new)
        replace(old, new)

    monkeypatch.setattr(os, "replace", die)
    with pytest.raises(SpecError):
        records.write_attempt(ID, "another root")
    monkeypatch.setattr(os, "replace", replace)
    assert records.attempt(ID) == ROOT
    assert records.unfinished(ID)


def test_an_attempt_file_that_is_not_the_one_finished_is_unfinished(records):
    apply(records)
    (records.folder / "aws" / "attempts" / f"{ID}.tf.json").write_text("{}")
    assert records.unfinished(ID)


def test_the_attempt_hash_is_that_of_the_file(records):
    records.write_attempt(ID, ROOT)
    (records.folder / "aws" / "attempts" / f"{ID}.tf.json").write_bytes(b"{}\r\n")
    records.write_applied(ID, PRINT, "h\n", AT)
    assert records.applied(ID)["attempt"] == hashlib.sha256(b"{}\r\n").hexdigest()


def test_an_applied_record_needs_its_attempt(records):
    with pytest.raises(SpecError):
        records.write_applied(ID, PRINT, "h\n", AT)
    assert not records.handoff_path(ID).exists()


def test_only_what_was_applied_can_be_delivered(records):
    with pytest.raises(SpecError):
        records.mark_delivered(ID)


@pytest.mark.parametrize("fingerprint, at", [
    ("abc", AT), (PRINT, "2026-12-26 09:00:00"), (PRINT, "2026-13-26T09:00:00Z")])
def test_what_would_not_be_read_back_is_not_written(records, fingerprint, at):
    records.write_attempt(ID, ROOT)
    with pytest.raises(SpecError):
        records.write_applied(ID, fingerprint, "h\n", at)
    assert records.applied(ID) is None
    assert not records.handoff_path(ID).exists()


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "", "A", "/etc", "a\n", "-a", "a" * 65])
def test_an_id_that_could_leave_the_folder_is_refused(records, bad):
    for use in (records.applied, records.attempt, records.handoff_path, records.mark_delivered,
                lambda name: records.write_attempt(name, ROOT),
                lambda name: records.write_applied(name, PRINT, "h\n", AT)):
        with pytest.raises(SpecError):
            use(bad)
    assert list(records.folder.iterdir()) == []


def test_a_cloud_that_is_not_one_is_refused(tmp_path):
    with pytest.raises(SpecError):
        Records(tmp_path, "..")


@pytest.mark.parametrize("linked", [
    "", "aws", "aws/applied", "aws/attempts", "aws/handoffs",
    f"aws/applied/{ID}.json", f"aws/attempts/{ID}.tf.json", f"aws/handoffs/{ID}.yaml"])
def test_a_link_anywhere_on_the_way_is_refused(records, tmp_path, linked):
    apply(records)
    # Marked unfinished already, so that trying again changes nothing.
    records.write_attempt(ID, ROOT)
    target = records.folder / linked
    elsewhere = tmp_path / "elsewhere"
    target.rename(elsewhere)
    target.symlink_to(elsewhere)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    def use():
        records.applied(ID)
        records.attempt(ID)
        records.handoff_path(ID)

    with pytest.raises(SpecError, match="link"):
        use()
    with pytest.raises(SpecError, match="link"):
        apply(records)
    with pytest.raises(SpecError, match="link"):
        records.write_applied(ID, "b" * 64, "another: 2\n", AT)
    assert {path: path.read_bytes() for path in before} == before


def test_a_link_that_leads_nowhere_is_refused(records, tmp_path):
    (records.folder / "aws").symlink_to(tmp_path / "gone")
    with pytest.raises(SpecError, match="link"):
        records.applied(ID)
    with pytest.raises(SpecError, match="link"):
        records.write_attempt(ID, ROOT)
    assert not (tmp_path / "gone").exists()


def test_a_folder_or_pipe_in_place_of_a_file_is_refused(records):
    apply(records)
    path = records.folder / "aws" / "applied" / f"{ID}.json"
    path.unlink()
    path.mkdir()
    with pytest.raises(SpecError):
        records.applied(ID)
    path.rmdir()
    os.mkfifo(path)
    with pytest.raises(SpecError):
        records.applied(ID)


def test_a_file_in_place_of_a_folder_is_refused(records):
    (records.folder / "aws").write_text("x")
    with pytest.raises(SpecError):
        records.applied(ID)
    with pytest.raises(SpecError):
        records.write_attempt(ID, ROOT)


GOOD = {"fingerprint": PRINT, "at": AT, "delivered": False, "attempt": PRINT}


@pytest.mark.parametrize("content", [
    b"{", b"[]", b"\xff", b"null",
    json.dumps({**GOOD, "more": 1}).encode(),
    json.dumps({key: GOOD[key] for key in ("fingerprint", "at", "delivered")}).encode(),
    json.dumps({**GOOD, "delivered": "false"}).encode(),
    json.dumps({**GOOD, "delivered": 0}).encode(),
    json.dumps({**GOOD, "fingerprint": None}).encode(),
    json.dumps({**GOOD, "attempt": "x"}).encode(),
    json.dumps({**GOOD, "at": None}).encode(),
    json.dumps({**GOOD, "at": "yesterday"}).encode(),
    b"[" * 100000,
])
def test_an_applied_file_that_does_not_fit_is_refused(records, content):
    apply(records)
    (records.folder / "aws" / "applied" / f"{ID}.json").write_bytes(content)
    with pytest.raises(SpecError, match=f"aws/applied/{ID}.json"):
        records.applied(ID)


def test_an_attempt_that_is_not_text_is_refused(records):
    apply(records)
    (records.folder / "aws" / "attempts" / f"{ID}.tf.json").write_bytes(b"\xff")
    with pytest.raises(SpecError):
        records.attempt(ID)


def test_a_write_that_fails_leaves_the_old_file(records, monkeypatch):
    records.write_attempt(ID, ROOT)

    def fail(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(SpecError):
        records.write_attempt(ID, "new")
    assert records.attempt(ID) == ROOT
    assert [path.name for path in (records.folder / "aws" / "attempts").iterdir()] == [
        f"{ID}.tf.json"]


def test_without_its_handoff_nothing_counts_as_applied(records, monkeypatch):
    records.write_attempt(ID, ROOT)
    replace = os.replace

    def fail_the_handoff(old, new):
        if str(new).endswith(".yaml"):
            raise OSError(28, "No space left on device")
        replace(old, new)

    monkeypatch.setattr(os, "replace", fail_the_handoff)
    with pytest.raises(SpecError):
        records.write_applied(ID, PRINT, "h\n", AT)
    assert records.applied(ID) is None


def test_an_attempt_that_cannot_be_written_leaves_the_record(records, tmp_path):
    apply(records)
    path = records.folder / "aws" / "attempts" / f"{ID}.tf.json"
    path.unlink()
    path.symlink_to(tmp_path / "gone")
    before = records.applied(ID)
    with pytest.raises(SpecError, match="link"):
        records.write_attempt(ID, ROOT)
    assert records.applied(ID) == before
