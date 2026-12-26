import base64
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from cloud_factory.cli import main
from cloud_factory.documents import dump_yaml
from cloud_factory.pipeline import common
from conftest import CatalogRepo, sample
from git_server import git_server  # noqa: F401 (a fixture)

TOKEN = "t0ken-of-the-reader"


@pytest.fixture
def place(tmp_path, git_server, capsys):  # noqa: F811
    return Place(tmp_path, git_server, capsys)


class Place:
    """A company whose catalog is on the server."""

    def __init__(self, tmp_path, server, capsys):
        self.server, self.capsys = server, capsys
        self.company, self.into = tmp_path / "company", tmp_path / "catalogs"
        self.repo = CatalogRepo(tmp_path / "catalog")
        self.repo.release("aws/modules/bucket", "1.0.0")
        self.repo.release("aws/modules/bucket", "1.1.0")
        self.server.serve("acme/catalog.git", self.repo.path)
        self.doc = sample("company")
        self.sources(public=f"{server.url}acme/catalog.git")

    def sources(self, **urls):
        self.doc["catalog"] = {"sources": [{"name": name, "url": url}
                                           for name, url in urls.items()],
                               "approved": {item: False for item in (
                                   "aws/api-postgres", "aws/vm-backup", "aws/kubernetes-service",
                                   "aws/data-landing-zone", "aws/private-ai-docs")}}
        (self.company / "aws").mkdir(parents=True, exist_ok=True)
        (self.company / "aws" / "company.yaml").write_text(dump_yaml(self.doc), encoding="utf-8")

    def run(self, *more):
        code = main(["pipeline", "catalogs", "--company-folder", str(self.company), "--cloud",
                     "aws", "--into", str(self.into), *more])
        out, err = self.capsys.readouterr()
        assert "Traceback" not in err and TOKEN not in out + err
        return code, out, err


def test_every_source_is_cloned_with_its_tags(place):
    place.server.serve("acme/own.git", place.repo.path)
    place.sources(public=f"{place.server.url}acme/catalog.git",
                  own=f"{place.server.url}acme/own.git")
    assert place.run() == (0, "public: cloned\nown: cloned\n", "")
    for name in ("public", "own"):
        tags = place.into / name / ".git" / "packed-refs"
        assert "refs/tags/aws/bucket/v1.0.0" in tags.read_text(encoding="utf-8")


def test_no_file_of_a_catalog_is_written_out(place):
    os.symlink("/etc", place.repo.path / "outside")
    place.repo.write("aws/modules/bucket", "1.2.0")
    place.repo.release("aws/modules/bucket", "1.2.0")
    place.server.serve("acme/linked.git", place.repo.path)
    place.sources(public=f"{place.server.url}acme/linked.git")
    assert place.run()[0] == 0
    assert os.listdir(place.into / "public") == [".git"]


def test_no_hook_runs(place, tmp_path, monkeypatch):
    ran = tmp_path / "ran"
    template = tmp_path / "template" / "hooks"
    template.mkdir(parents=True)
    for name in ("post-checkout", "reference-transaction"):
        (template / name).write_text(f"#!/bin/sh\ntouch {ran}\n", encoding="utf-8")
        (template / name).chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f"[init]\n\ttemplateDir = {template.parent}\n"
                      f"[core]\n\thooksPath = {template}\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    config.rename(home / ".gitconfig")
    monkeypatch.setenv("HOME", str(home))
    assert place.run()[0] == 0
    assert not ran.exists()
    assert not (place.into / "public" / ".git" / "hooks").exists()


def test_the_jobs_credentials_reach_git(place, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"http.{place.server.url}.extraheader")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"AUTHORIZATION: basic {TOKEN}")
    assert place.run()[0] == 0
    assert set(map(tuple, place.server.credentials("acme/catalog.git"))) == {(f"basic {TOKEN}",)}


@pytest.mark.parametrize("url", ["ssh://git@example.com/acme/catalog.git",
                                 "git@example.com:acme/catalog.git"])
def test_only_https_is_cloned(place, url):
    place.sources(public=url)
    code, out, err = place.run()
    assert (code, out) == (1, "")
    assert err == ("catalog.sources[0].url: must start with https://; the pipelines have no ssh "
                   "key\n")
    assert not place.into.exists()


def test_a_setting_of_the_machine_cannot_change_the_protocol(place, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        f'[url "file://{place.repo.path}"]\n\tinsteadOf = {place.server.url}acme/catalog.git\n',
        encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    assert place.run()[0] == 1


def test_a_redirect_is_not_followed(place):
    place.server.redirects["acme/old.git"] = "acme/catalog.git"
    old = f"{place.server.url}acme/old.git"
    subprocess.run(["git", "ls-remote", old], check=True, capture_output=True)  # git would
    place.server.asked.clear()
    place.sources(public=old)
    code, _, err = place.run()
    assert not place.server.credentials("acme/catalog.git")
    assert (code, err) == (1, "catalog.sources[0].url: cannot be cloned (git's exit status "
                              "128)\n")


def test_every_source_that_fails_is_named_and_gits_words_are_not(place):
    place.sources(a=f"{place.server.url}acme/secret-name", public=f"{place.server.url}acme/"
                  "catalog.git", b=f"{place.server.url}acme/other")
    code, out, err = place.run()
    assert (code, out) == (1, "")
    assert err.splitlines() == [f"catalog.sources[{index}].url: cannot be cloned (git's exit "
                                "status 128)" for index in (0, 2)]


@pytest.mark.parametrize("name", ["../company", "/tmp/x", "a/b", ".", "..", ".git", "-x", "a\nb"])
def test_a_name_that_could_lead_elsewhere_is_refused(place, name):
    url = f"{place.server.url}acme/catalog.git"
    place.sources(**{name: url, "public": url})
    code, _, err = place.run()
    assert code == 1 and "catalog.sources[0].name: must" in err
    assert not place.into.exists() and not place.server.asked


@pytest.mark.parametrize("make", [
    lambda path: path.mkdir(), lambda path: path.write_text("x"),
    lambda path: path.symlink_to("/nowhere")])
def test_the_folder_must_be_new(place, make):
    make(place.into)
    code, _, err = place.run()
    assert code == 1 and "--into:" in err and not place.server.asked


def test_a_linked_company_spec_is_refused(place):
    spec = place.company / "aws" / "company.yaml"
    spec.rename(place.company / "elsewhere.yaml")
    spec.symlink_to(place.company / "elsewhere.yaml")
    code, _, err = place.run()
    assert code == 1 and "is a link" in err and not place.server.asked


def test_a_missing_company_spec_is_named(place):
    (place.company / "aws" / "company.yaml").unlink()
    assert place.run() == (1, "", "aws/company.yaml: is not in the company repo\n")


# ---- --catalogs ----

def _parsed(*options):
    from cloud_factory.cli import _parser
    return _parser().parse_args(["pipeline", "list", "--company-folder", "c", "--published", "p",
                                 "--cloud", "aws", *options])


def test_the_pipeline_commands_take_the_folder_of_clones(tmp_path):
    for name in ("own", "public"):
        (tmp_path / name).mkdir()
    assert _parsed("--catalogs", str(tmp_path)).catalog == {
        "own": tmp_path / "own", "public": tmp_path / "public"}
    assert _parsed("--catalog", "public=x").catalog == {"public": Path("x")}


def test_the_clones_are_given_in_one_way(tmp_path, capsys):
    for options, problem in (
            ([], "one of the arguments --catalog --catalogs is required"),
            (["--catalogs", str(tmp_path / "none")], "none cannot be read (No such file"),
            (["--catalogs", str(tmp_path), "--catalog", "public=x"], "not allowed with")):
        with pytest.raises(SystemExit) as stop:
            _parsed(*options)
        assert stop.value.code == 2 and problem in capsys.readouterr().err


def test_a_link_among_the_clones_is_refused(tmp_path, capsys):
    (tmp_path / "public").symlink_to("/")
    with pytest.raises(SystemExit):
        _parsed("--catalogs", str(tmp_path))
    assert "public" in capsys.readouterr().err


# ---- a workflow of another release ----

def release_of(place, monkeypatch, repository):
    """The company is on a release that this run is not, and GitHub says who called."""
    place.doc["factory_version"] = "0.3.0"
    place.sources(public=f"{place.server.url}acme/catalog.git")
    claims = {"repository": repository, "repository_id": "1", "repository_owner_id": "2",
              "ref": "refs/heads/main", "event_name": "push",
              "job_workflow_ref": "acme/cloud-factory/.github/workflows/app-deploy.yml"
                                  "@refs/tags/v0.2.0", "job_workflow_sha": "a" * 40}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    monkeypatch.setattr(common, "OUTSIDE",
                        replace(common.OUTSIDE, token=lambda audience: f"e30.{body}.c2ln"))


def test_a_team_is_told_to_merge_the_newest_pull_request(place, monkeypatch):
    release_of(place, monkeypatch, "acme/orders")
    assert place.run() == (1, "", (
        "this workflow calls the factory's release v0.2.0, but the company uses another; merge "
        "the factory's newest pull request, and ask the platform team if there is none\n"))
    assert not place.into.exists()


def test_the_platform_team_is_told_the_releases(place, monkeypatch):
    release_of(place, monkeypatch, "acme/cloud-factory-company")
    code, _, err = place.run()
    assert code == 1
    assert "factory_version: is 0.3.0 but the factory running is 0.2.0" in err
    assert "newest pull request" not in err


def test_without_a_token_the_releases_are_told(place):
    place.doc["factory_version"] = "0.3.0"
    place.sources(public=f"{place.server.url}acme/catalog.git")
    assert "factory_version: is 0.3.0 but the factory running is 0.2.0" in place.run()[2]
