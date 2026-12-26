"""The workflow that tags a release. It is read as YAML, and its shell step is run against a bare
repository on disk. test_workflows.py holds the rules that all workflows share."""
import os
import subprocess
import tomllib

import pytest

from test_workflows import ROOT, load, steps, text_of

GIVEN = {"COMMIT": "${{ inputs.commit }}", "GH_TOKEN": "${{ github.token }}"}


def git(folder, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        check=True, capture_output=True, text=True, env=env).stdout.strip()


class Factory:
    """The factory's repository, bare, and a place to make commits and checkouts of it."""

    def __init__(self, tmp):
        self.tmp, self.work, self.bare = tmp, tmp / "work", tmp / "factory.git"
        self.work.mkdir()
        git(self.work, "init", "--quiet", "-b", "main")
        git(tmp, "init", "--quiet", "--bare", "-b", "main", str(self.bare))
        git(self.work, "remote", "add", "origin", f"file://{self.bare}")
        self.runs = 0

    def commit(self, version, code=None, branch="main"):
        files = {"pyproject.toml": f'[project]\nname = "x"\nversion = "{version}"\n',
                 "src/cloud_factory/__init__.py": f'__version__ = "{code or version}"\n'}
        for name, text in files.items():
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text, encoding="utf-8")
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "--allow-empty", "-m", "a change")
        git(self.work, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        return git(self.work, "rev-parse", "HEAD")

    def tags(self):
        listed = git(self.bare, "for-each-ref", "--format=%(refname:short) %(objectname)",
                     "refs/tags")
        return dict(line.split() for line in listed.splitlines())

    def run(self, commit):
        """The job: the checkout as the action makes it, and then the shell step."""
        self.runs += 1
        checkout = self.tmp / f"run-{self.runs}"
        git(self.tmp, "clone", "--quiet", "--branch", "main", f"file://{self.bare}",
            str(checkout))
        _, one = steps("tag-release", "tag")
        assert one["env"] == GIVEN
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", one["run"]],
            cwd=checkout, capture_output=True, text=True, env={
                "PATH": os.environ["PATH"], "HOME": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1",
                "COMMIT": commit, "GH_TOKEN": "ghs_token"})


@pytest.fixture
def factory(tmp_path):
    return Factory(tmp_path)


def test_only_its_one_job_may_write():
    doc = load("tag-release")
    assert doc["permissions"] == {}
    assert list(doc["jobs"]) == ["tag"]
    job = doc["jobs"]["tag"]
    assert job["permissions"] == {"contents": "write"}
    assert (job["runs-on"], job["timeout-minutes"]) == ("ubuntu-24.04", 10)
    assert doc["concurrency"] == {"group": "tag-release", "cancel-in-progress": False}


def test_it_is_started_by_hand_with_one_input():
    on = load("tag-release")["on"]
    assert list(on) == ["workflow_dispatch"]
    assert list(on["workflow_dispatch"]["inputs"]) == ["commit"]
    assert on["workflow_dispatch"]["inputs"]["commit"]["required"] is True
    assert "secrets." not in text_of("tag-release")


def test_the_checkout_is_of_main_and_keeps_no_credentials():
    checkout, one = steps("tag-release", "tag")
    assert checkout["with"] == {"ref": "refs/heads/main", "fetch-depth": 0,
                                "persist-credentials": False}
    assert one["run"].startswith("set -euo pipefail\n") and "shell" not in one
    assert load("tag-release")["defaults"] == {"run": {"shell": "bash"}}


def test_it_tags_the_chosen_commit_with_its_own_version(factory):
    first = factory.commit("0.2.0")
    factory.commit("0.3.0")
    done = factory.run(first)  # not the head of main
    assert done.returncode == 0, done.stdout + done.stderr
    assert factory.tags() == {"v0.2.0": first}


def test_a_tag_is_never_moved(factory):
    first = factory.commit("0.2.0")
    assert factory.run(first).returncode == 0
    again = factory.run(first)
    assert again.returncode == 0 and "already" in again.stdout
    second = factory.commit("0.2.0")
    done = factory.run(second)
    assert done.returncode == 1 and "another commit" in done.stdout
    assert factory.tags() == {"v0.2.0": first}


def test_a_tag_with_a_message_on_the_same_commit_is_left(factory):
    first = factory.commit("0.2.0")
    git(factory.work, "tag", "-a", "-m", "by hand", "v0.2.0", first)
    git(factory.work, "push", "--quiet", "origin", "v0.2.0")
    before = factory.tags()
    assert factory.run(first).returncode == 0
    assert factory.tags() == before


@pytest.mark.parametrize("make, why", [
    (lambda f: f.commit("0.2.0", code="0.1.0"), "does not have the version"),
    (lambda f: f.commit("0.2.0rc1"), "must be written as 1.2.3"),
    (lambda f: f.commit("0.2.0", branch="other"), "not on main"),
    (lambda f: "0" * 40, "not on main"),
    (lambda f: "main", "full ID"),
    (lambda f: f.commit("0.2.0")[:12], "full ID"),
    (lambda f: f.commit("0.2.0") + "\n", "full ID")])
def test_what_is_refused_makes_no_tag(factory, make, why):
    factory.commit("0.1.0")
    git(factory.work, "checkout", "--quiet", "-B", "side")
    done = factory.run(make(factory))
    assert done.returncode != 0 and why in done.stdout, done.stdout + done.stderr
    assert factory.tags() == {}


def test_this_repository_can_be_tagged():
    """The step reads these two files with exactly these forms."""
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    code = (ROOT / "src/cloud_factory/__init__.py").read_text(encoding="utf-8")
    assert f'__version__ = "{version}"\n' in code
