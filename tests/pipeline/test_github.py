"""What the pipelines do at GitHub. No test calls GitHub: a stand-in answers, and git talks to
bare repositories on disk."""
import base64
import hashlib
import json
import os
import re
import subprocess
from importlib.resources import files
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import yaml

from cloud_factory.boundaries import expand_request
from cloud_factory.errors import SpecError
from cloud_factory.pipeline import github
from cloud_factory.pipeline.github import (ApiError, Caller, as_code, caller, checkout_problems,
                                           company_repo, deliver, gh_runner, open_issue,
                                           open_pull_request, publish)
from cloud_factory.pipeline.records import Records
from cloud_factory.render import DEPLOY_CLAIMS

SHA = "0123456789abcdef0123456789abcdef01234567"
FACTORY, TAG = "acme/cloud-factory", "v0.2.0"
WORKFLOW = ".github/workflows/cloud-deploy.yml"
HANDOFF = "deploy/aws/dev/handoff.yaml"
SECRET = "s3cret-value"


# ---- the caller ----

CLAIMS = {
    "repository": "acme/orders", "repository_id": "7654321", "repository_owner_id": "1234567",
    "ref": "refs/heads/main", "event_name": "push", "environment": "dev",
    "job_workflow_ref": f"{FACTORY}/.github/workflows/app-deploy.yml@refs/tags/{TAG}",
    "job_workflow_sha": SHA}


def encoded(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def token(claims):
    return lambda audience: f"{encoded({'alg': 'RS256'})}.{encoded(claims)}.c2lnbmF0dXJl"


def test_the_caller_comes_from_the_token():
    asked = []

    def give(audience):
        asked.append(audience)
        return token(CLAIMS)(audience)

    assert caller(give) == Caller(
        repository="acme/orders", repository_id="7654321", owner_id="1234567",
        ref="refs/heads/main", event="push", environment="dev", factory_repo=FACTORY,
        factory_tag=TAG, factory_commit=SHA)
    assert asked == ["cloud-factory"]


def test_a_job_without_an_environment_has_none():
    claims = {name: value for name, value in CLAIMS.items() if name != "environment"}
    assert caller(token(claims)).environment is None


def test_the_commit_is_none_when_the_token_does_not_name_it():
    assert caller(token(CLAIMS)).commit is None
    assert caller(token({**CLAIMS, "sha": "b" * 40})).commit == "b" * 40


@pytest.mark.parametrize("ref", [
    "refs/heads/main", "refs/heads/v0.2.0", SHA, "refs/tags/latest", "refs/tags/v0.2",
    "refs/tags/v0.2.0-rc1", "refs/tags/v0.2.0\n", "refs/tags/v٠.2.0"])
def test_a_factory_ref_that_is_no_release_tag_is_refused(ref):
    workflow = f"{FACTORY}/.github/workflows/app-deploy.yml@{ref}"
    with pytest.raises(SpecError, match="job_workflow_ref"):
        caller(token({**CLAIMS, "job_workflow_ref": workflow}))


@pytest.mark.parametrize("name, bad", [
    *((name, None) for name in CLAIMS if name != "environment"),
    ("repository", "orders"), ("repository", "acme/orders/x"), ("repository", "acme/.."),
    ("repository_id", 7654321), ("repository_id", "12a"), ("repository_owner_id", ""),
    ("ref", "main"), ("ref", "refs/heads/a\nb"), ("event_name", "push\n"),
    ("environment", ""), ("environment", 1), ("environment", "a\nb"),
    ("job_workflow_ref", f"acme/x/app-deploy.yml@refs/tags/{TAG}"),
    ("job_workflow_sha", SHA[:12]), ("job_workflow_sha", "main"),
    ("sha", SHA[:12]), ("sha", "main"), ("sha", 1)])
def test_a_missing_or_badly_formed_claim_is_refused(name, bad):
    claims = {**CLAIMS, name: bad}
    if bad is None:
        del claims[name]
    with pytest.raises(SpecError, match=name) as error:
        caller(token(claims))
    assert len(error.value.problems) == 1


@pytest.mark.parametrize("text", ["", None, SECRET, f"a.{SECRET}", f"a.{SECRET}.c", "a.é.c",
                                  f"a.{encoded([1])}.c", f"a.{encoded('x')}.c"])
def test_a_text_that_is_no_token_is_refused_and_not_shown(text):
    with pytest.raises(SpecError) as error:
        caller(lambda audience: text)
    assert SECRET not in str(error.value)


def test_the_company_repo_is_beside_the_factory():
    assert company_repo(caller(token(CLAIMS))) == "acme/cloud-factory-company"


# ---- publishing records ----

BRANCH = "factory-published"
AT = "2026-12-26T09:00:00Z"


@pytest.fixture
def git(monkeypatch):
    """git without the machine's own settings, for the tests and for what they test."""
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(github, "_pause", lambda seconds: None)

    def run(folder, *args):
        return subprocess.run(
            ["git", "-C", str(folder), "-c", "user.name=Test", "-c",
             "user.email=test@example.com", *args],
            check=True, capture_output=True, text=True).stdout.strip()
    return run


def test_only_the_top_of_a_checkout_counts_as_one(git, tmp_path):
    git(tmp_path, "init", "--quiet")
    (tmp_path / "inside").mkdir()
    git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "one")
    head = git(tmp_path, "rev-parse", "HEAD")
    assert checkout_problems(tmp_path, head, ["a"]) == []
    assert "not a checkout" in checkout_problems(tmp_path / "inside", head, ["a"])[0]


@pytest.fixture
def bare(git, tmp_path):
    first, bare = tmp_path / "first", tmp_path / "published.git"
    first.mkdir()
    git(first, "init", "--quiet", "-b", BRANCH)
    (first / "README.md").write_text("Records\n")
    git(first, "add", ".")
    git(first, "commit", "--quiet", "-m", "first")
    git(tmp_path, "clone", "--quiet", "--bare", str(first), str(bare))
    return bare


@pytest.fixture
def clone(git, bare, tmp_path):
    def make(name, cloud="aws"):
        # As the workflow does it: the branch alone, and its last commit alone.
        git(tmp_path, "clone", "--quiet", "--depth", "1", "--branch", BRANCH, f"file://{bare}",
            name)
        return Records(tmp_path / name, cloud)
    return make


def succeed(records, boundary_id, root="{}\n"):
    records.write_attempt(boundary_id, root)
    records.write_applied(boundary_id, "a" * 64, f"handoff: {boundary_id}\n", AT)


def published(git, bare):
    return set(git(bare, "ls-tree", "-r", "--name-only", BRANCH).split("\n")) - {"README.md"}


def three(boundary_id, cloud="aws"):
    return {f"{cloud}/attempts/{boundary_id}.tf.json", f"{cloud}/applied/{boundary_id}.json",
            f"{cloud}/handoffs/{boundary_id}.yaml"}


def test_the_records_are_published_with_the_message(git, bare, clone):
    records = clone("one")
    succeed(records, "orders-dev")
    publish(records, "# Apply orders-dev")
    assert published(git, bare) == three("orders-dev")
    assert git(bare, "log", "-1", "--format=%B", BRANCH) == "# Apply orders-dev"


def test_an_attempt_goes_out_with_the_record_it_changes(git, bare, clone):
    records = clone("one")
    succeed(records, "orders-dev")
    publish(records, "applied")
    records.write_attempt("orders-dev", '{"new": 1}\n')
    publish(records, "attempt")
    assert clone("two").applied("orders-dev")["attempt"] is None
    assert clone("three").attempt("orders-dev") == '{"new": 1}\n'


def test_only_this_clouds_records_are_committed(git, bare, clone):
    records = clone("one")
    succeed(records, "orders-dev")
    succeed(Records(records.folder, "gcp"), "orders-dev")
    for name in ("aws/applied/.abc.new", "aws/applied/notes.txt", "aws/other/orders-dev.json",
                 "aws/handoffs/orders-dev.json", "aws/handoffs/deep/orders-dev.yaml", "x.yaml"):
        (records.folder / name).parent.mkdir(parents=True, exist_ok=True)
        (records.folder / name).write_text("x")
    # Not even what something else had put in the index.
    git(records.folder, "add", "x.yaml")
    publish(records, "applied")
    assert published(git, bare) == three("orders-dev")


def test_nothing_changed_makes_no_commit(git, bare, clone):
    records = clone("one")
    before = git(bare, "rev-parse", BRANCH)
    publish(records, "nothing")
    succeed(records, "orders-dev")
    publish(records, "applied")
    after = git(bare, "rev-parse", BRANCH)
    publish(records, "nothing")
    assert git(bare, "rev-parse", BRANCH) == after != before


def test_two_publishers_lose_nothing(git, bare, clone):
    one, two = clone("one"), clone("two")
    succeed(one, "orders-dev")
    succeed(two, "orders-prod")
    publish(one, "one")
    (two.folder / "aws/applied/.abc.new").write_text("half")
    publish(two, "two")
    assert published(git, bare) == three("orders-dev") | three("orders-prod")
    # And again the other way round, from checkouts that both know a part.
    one.mark_delivered("orders-dev")
    publish(one, "one")
    last = clone("last")
    assert last.applied("orders-dev")["delivered"] and not last.applied("orders-prod")["delivered"]
    assert git(bare, "log", "--merges", "--format=%H", BRANCH) == ""


def racing(monkeypatch, races):
    """Let another publisher get in just before each of the first `races` pushes."""
    real, pushes = github._git, []

    def run(folder, *args, **kwargs):
        if args[0] == "push":
            pushes.append(args)
            if len(pushes) <= len(races):
                races[len(pushes) - 1]()
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(github, "_git", run)
    return pushes


def other_publisher(git, clone, number):
    def go():
        records = clone(f"other-{number}")
        succeed(records, f"other-{number}")
        git(records.folder, "add", "aws")
        git(records.folder, "commit", "--quiet", "-m", "other")
        git(records.folder, "push", "--quiet", "origin", BRANCH)
    return go


def test_a_race_is_retried_five_times(git, bare, clone, monkeypatch):
    records = clone("one")
    succeed(records, "orders-dev")
    pushes = racing(monkeypatch, [other_publisher(git, clone, n) for n in range(5)])
    publish(records, "applied")
    assert len(pushes) == 6
    assert three("orders-dev") | three("other-0") | three("other-4") <= published(git, bare)


def test_it_gives_up_after_that_and_the_next_publish_sends_it(git, bare, clone, monkeypatch):
    records = clone("one")
    succeed(records, "orders-dev")
    pushes = racing(monkeypatch, [other_publisher(git, clone, n) for n in range(6)])
    with pytest.raises(SpecError, match="push"):
        publish(records, "applied")
    assert len(pushes) == 6
    assert not three("orders-dev") & published(git, bare)
    publish(records, "nothing new")
    assert three("orders-dev") <= published(git, bare)


def test_a_conflict_stops_and_leaves_no_half_done_rebase(git, bare, clone):
    one, two = clone("one"), clone("two")
    succeed(one, "orders-dev", "one")
    succeed(two, "orders-dev", "two")
    publish(one, "one")
    before = git(bare, "rev-parse", BRANCH)
    with pytest.raises(SpecError, match="same record"):
        publish(two, "two")
    assert git(bare, "rev-parse", BRANCH) == before
    assert not list((two.folder / ".git").glob("rebase-*"))
    assert git(two.folder, "symbolic-ref", "--short", "HEAD") == BRANCH
    assert two.attempt("orders-dev") == "two"


def test_another_branch_or_folder_is_not_published(git, bare, clone):
    records = clone("one")
    succeed(records, "orders-dev")
    git(records.folder, "checkout", "--quiet", "-b", "main")
    with pytest.raises(SpecError, match=BRANCH):
        publish(records, "applied")
    git(records.folder, "checkout", "--quiet", BRANCH)
    inside = Records(records.folder / "aws", "aws")
    with pytest.raises(SpecError, match=BRANCH):
        publish(inside, "applied")
    assert published(git, bare) == set()


def test_a_record_that_is_a_link_or_gone_is_refused(git, bare, clone, tmp_path):
    records = clone("one")
    succeed(records, "orders-dev")
    path = records.folder / "aws/handoffs/orders-dev.yaml"
    path.unlink()
    path.symlink_to(tmp_path / "secret")
    with pytest.raises(SpecError, match="aws/handoffs/orders-dev.yaml"):
        publish(records, "applied")
    path.unlink()
    path.write_text("x")
    publish(records, "applied")
    path.unlink()
    with pytest.raises(SpecError, match="aws/handoffs/orders-dev.yaml"):
        publish(records, "applied")
    assert published(git, bare) == three("orders-dev")


def test_git_gets_its_credentials_and_never_shows_them(git, clone, monkeypatch, tmp_path, capfd):
    records = clone("one")
    succeed(records, "orders-dev")
    # Stands for git: keeps what it was given, and says something secret when it fails.
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    fake.write_text(f"""#!/bin/sh
echo "$@" >> "{tmp_path}/arguments"
env >> "{tmp_path}/environment"
case " $* " in *" push "*|*" fetch "*) echo "{SECRET}"; echo "{SECRET}" >&2; exit 128;; esac
exec {real} "$@"
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.https://github.com/.extraheader")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", SECRET)
    monkeypatch.setenv("GIT_TRACE_CURL", str(tmp_path / "trace"))
    monkeypatch.setenv("GH_TOKEN", "writer-token")
    with pytest.raises(SpecError) as error:
        publish(records, "applied")
    out, err = capfd.readouterr()
    assert SECRET not in f"{error.value}{error.value.__cause__}{out}{err}"
    assert SECRET not in (tmp_path / "arguments").read_text()
    environment = (tmp_path / "environment").read_text()
    assert f"GIT_CONFIG_VALUE_0={SECRET}" in environment
    assert "GIT_TERMINAL_PROMPT=0" in environment
    assert "GIT_TRACE" not in environment and "writer-token" not in environment


# ---- a stand-in for GitHub's API ----

def blob(text):
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class GitHub:
    """One repository: commits, branches, pull requests and issues."""

    def __init__(self, repo="acme/orders", repo_id=7654321, owner_id=1234567):
        self.repo, self.id, self.owner_id = repo, repo_id, owner_id
        self.default = "main"
        self.commits, self.trees = {}, {}
        self.branches = {"main": self.commit({"README.md": "Orders\n"}, [])}
        self.pulls, self.issues, self.calls = [], [], []
        self.refused = {}  # (method, the end of a path): an HTTP status
        self.subject = None

    def commit(self, tree, parents):
        sha = hashlib.sha1(json.dumps([len(self.commits), tree, parents]).encode()).hexdigest()
        self.commits[sha] = {"tree": tree, "parents": parents}
        return sha

    def files(self, branch):
        return self.commits[self.branches[branch]]["tree"]

    def merge(self, pull):
        self.branches["main"] = self.commit(
            {**self.files("main"), **self.files(pull["head"]["ref"])},
            [self.branches["main"], self.branches[pull["head"]["ref"]]])
        pull["state"] = "closed"

    @property
    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]

    def __call__(self, argv, body=None):
        json.dumps(argv)
        assert argv[:5] == ["gh", "api", "--hostname", "github.com", "--method"]
        method, address, rest = argv[5], argv[6], argv[7:]
        assert rest == ([] if body is None else ["--input", "-"])
        assert any(allowed == method and re.fullmatch(path, address)
                   for allowed, path in github._ALLOWED), f"{method} {address}"
        parts = urlsplit(address)
        path, query = unquote(parts.path), {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((method, path, body))
        for (refused, end), status in self.refused.items():
            if method == refused and path.endswith(end):
                raise ApiError(status, method, path)
        answer = self.answer(method, path, query, body)
        if answer is None:
            raise ApiError(404, method, path)
        return json.loads(json.dumps(answer))

    def about(self):
        return {"id": self.id, "full_name": self.repo, "default_branch": self.default,
                "owner": {"id": self.owner_id}}

    def answer(self, method, path, query, body):
        if path == f"repositories/{self.id}":
            return self.about()
        if path == f"repos/{self.repo}":
            return self.about()
        what = path.removeprefix(f"repos/{self.repo}/")
        if what == path:
            return None
        if what == "actions/oidc/customization/sub":
            self.subject = body
            return {}
        if what.startswith("git/ref/heads/"):
            sha = self.branches.get(what.removeprefix("git/ref/heads/"))
            return sha and {"object": {"sha": sha}}
        if what.startswith("contents/"):
            text = self.commits[query["ref"]]["tree"].get(what.removeprefix("contents/"))
            return None if text is None else {"type": "file", "sha": blob(text)}
        if what.startswith("git/commits/"):
            return {"tree": {"sha": f"tree-{what.removeprefix('git/commits/')}"}}
        if what == "git/trees":
            assert all((entry["mode"], entry["type"]) == ("100644", "blob")
                       for entry in body["tree"])
            tree = dict(self.commits[body["base_tree"].removeprefix("tree-")]["tree"])
            tree.update({entry["path"]: entry["content"] for entry in body["tree"]})
            self.trees[f"new-{len(self.trees)}"] = tree
            return {"sha": f"new-{len(self.trees) - 1}"}
        if what == "git/commits":
            return {"sha": self.commit(self.trees[body["tree"]], body["parents"])}
        if what == "git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            assert name not in self.branches
            self.branches[name] = body["sha"]
            return {}
        if what.startswith("git/refs/heads/"):
            name = what.removeprefix("git/refs/heads/")
            if not body["force"]:
                assert self.branches[name] in self.commits[body["sha"]]["parents"]
            self.branches[name] = body["sha"]
            return {}
        if what == "pulls" and method == "GET":
            owner, _, ref = query["head"].partition(":")
            assert owner == self.repo.split("/")[0]
            return [{**pull, "head": {**pull["head"], "sha": self.branches.get(ref)}}
                    for pull in self.pulls
                    if pull["state"] == query["state"] and pull["head"]["ref"] == ref]
        if what == "pulls":
            number = len(self.pulls) + 1
            self.pulls.append({
                "number": number, "state": "open", "title": body["title"], "body": body["body"],
                "head": {"ref": body["head"], "repo": {"id": self.id}},
                "base": {"ref": body["base"]},
                "html_url": f"https://github.com/{self.repo}/pull/{number}"})
            return self.pulls[-1]
        if what.startswith("pulls/"):
            pull = self.pulls[int(what.removeprefix("pulls/")) - 1]
            pull.update(title=body["title"], body=body["body"], base={"ref": body["base"]})
            return pull
        if what == "issues" and method == "GET":
            assert query["state"] == "open"
            size, page = int(query["per_page"]), int(query["page"])
            return self.issues[size * (page - 1):size * page]
        if what == "issues":
            self.issues.append({**body, "html_url": f"https://github.com/{self.repo}/issues/"
                                                    f"{len(self.issues) + 1}"})
            return self.issues[-1]
        raise AssertionError(f"{method} {path}")


@pytest.fixture
def hub():
    return GitHub()


@pytest.fixture
def boundary(company, request_doc):
    return {b.env: b for b in expand_request(company, request_doc)}


def give(hub, boundary, text="handoff: 1\n", tag=TAG):
    return deliver(boundary, text, FACTORY, tag, hub)


# ---- delivering ----

def test_a_delivery_is_one_pull_request_with_our_two_files(hub, boundary):
    address = give(hub, boundary["dev"])
    [pull] = hub.pulls
    assert address == pull["html_url"]
    assert (pull["head"]["ref"], pull["base"]["ref"]) == ("cloud-factory/aws-dev", "main")
    tree = hub.files("cloud-factory/aws-dev")
    assert sorted(tree) == sorted(["README.md", HANDOFF, WORKFLOW])
    assert tree[HANDOFF] == "handoff: 1\n"
    assert f"uses: {FACTORY}/.github/workflows/app-deploy.yml@{TAG}\n" in tree[WORKFLOW]
    assert hub.files("main") == {"README.md": "Orders\n"}
    for said in ("acme-orders-dev", HANDOFF, "deploy/aws/dev/app.yaml", "Merging"):
        assert said in pull["body"]


def test_the_subject_is_set_before_the_pull_request(hub, boundary):
    give(hub, boundary["dev"])
    assert hub.subject == {"use_default": False, "include_claim_keys": list(DEPLOY_CLAIMS),
                           "use_immutable_subject": True}
    assert hub.writes[0][:2] == ("PUT", "repos/acme/orders/actions/oidc/customization/sub")


@pytest.mark.parametrize("change", [
    {"id": 1}, {"owner": {"id": 1}}, {"full_name": "acme/other"}, {"full_name": "acme/Orders"},
    {"id": None}, {"owner": None}])
def test_a_recreated_repository_gets_nothing(hub, boundary, monkeypatch, change):
    about = {**hub.about(), **change}
    monkeypatch.setattr(hub, "about", lambda: about)
    with pytest.raises(SpecError):
        give(hub, boundary["dev"])
    assert hub.writes == []


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("method, end", [
    ("GET", "repositories/7654321"), ("PUT", "/customization/sub")])
def test_without_the_writer_app_it_stays_undelivered(hub, boundary, capsys, status, method, end):
    hub.refused[method, end] = status
    assert give(hub, boundary["dev"]) is None
    said = capsys.readouterr().err
    assert said.startswith("note: ") and "acme/orders" in said and "writer app" in said
    assert hub.pulls == [] and len(hub.branches) == 1


@pytest.mark.parametrize("method, end, status", [
    ("GET", "repositories/7654321", 500), ("PUT", "/customization/sub", 422),
    ("POST", "/git/trees", 403), ("POST", "/pulls", 403)])
def test_any_other_failure_is_an_error(hub, boundary, method, end, status):
    hub.refused[method, end] = status
    with pytest.raises(ApiError, match=str(status)):
        give(hub, boundary["dev"])


def test_a_second_delivery_updates_the_open_pull_request(hub, boundary):
    first = give(hub, boundary["dev"])
    # What the team added to the branch stays.
    branch = "cloud-factory/aws-dev"
    hub.branches[branch] = hub.commit({**hub.files(branch), "deploy/aws/dev/app.yaml": "x"},
                                      [hub.branches[branch]])
    assert give(hub, boundary["dev"], "handoff: 2\n", "v0.3.0") == first
    assert len(hub.pulls) == 1
    tree = hub.files(branch)
    assert tree[HANDOFF] == "handoff: 2\n" and "@v0.3.0" in tree[WORKFLOW]
    assert tree["deploy/aws/dev/app.yaml"] == "x"
    assert "v0.3.0" in hub.pulls[0]["body"]


def test_the_same_delivery_again_changes_nothing(hub, boundary):
    first = give(hub, boundary["dev"])
    before = dict(hub.branches), len(hub.writes)
    assert give(hub, boundary["dev"]) == first
    assert dict(hub.branches) == before[0]
    assert [call[0] for call in hub.writes[before[1]:]] == ["PUT"]


def test_an_unchanged_handoff_opens_nothing(hub, boundary):
    give(hub, boundary["dev"])
    hub.merge(hub.pulls[0])
    del hub.branches["cloud-factory/aws-dev"]
    assert give(hub, boundary["dev"]) == ""
    assert len(hub.pulls) == 1 and list(hub.branches) == ["main"]


def test_one_file_that_differs_is_enough(hub, boundary):
    give(hub, boundary["dev"])
    hub.merge(hub.pulls[0])
    assert give(hub, boundary["dev"], tag="v0.3.0") == "https://github.com/acme/orders/pull/2"


def test_an_open_one_that_would_undo_what_is_there_is_updated(hub, boundary):
    give(hub, boundary["dev"], "handoff: 1\n")
    hub.merge(hub.pulls[0])
    second = give(hub, boundary["dev"], "handoff: 2\n")
    assert give(hub, boundary["dev"], "handoff: 1\n") == second
    assert hub.files("cloud-factory/aws-dev")[HANDOFF] == "handoff: 1\n"
    assert len(hub.pulls) == 2


@pytest.mark.parametrize("merged", [True, False])
def test_a_branch_left_behind_starts_again(hub, boundary, merged):
    give(hub, boundary["dev"])
    branch = "cloud-factory/aws-dev"
    hub.branches[branch] = hub.commit({**hub.files(branch), "old.txt": "x"},
                                      [hub.branches[branch]])
    if merged:
        hub.merge(hub.pulls[0])
        del hub.files("main")["old.txt"]
    hub.pulls[0]["state"] = "closed"
    assert give(hub, boundary["dev"], "handoff: 2\n") == "https://github.com/acme/orders/pull/2"
    assert "old.txt" not in hub.files(branch)
    assert hub.commits[hub.branches[branch]]["parents"] == [hub.branches["main"]]


def test_a_pull_request_from_a_fork_is_not_ours(hub, boundary):
    hub.pulls.append({"number": 1, "state": "open", "title": "x", "body": "x",
                      "head": {"ref": "cloud-factory/aws-dev", "repo": {"id": 5}},
                      "base": {"ref": "main"}, "html_url": "https://github.com/x/y/pull/1"})
    hub.pulls.append({**hub.pulls[0], "number": 2, "head": {**hub.pulls[0]["head"], "repo": None}})
    assert give(hub, boundary["dev"]) == "https://github.com/acme/orders/pull/3"


def test_the_pull_request_goes_to_the_default_branch(hub, boundary):
    give(hub, boundary["dev"])
    hub.default = "trunk/a#b"
    hub.branches[hub.default] = hub.branches["main"]
    give(hub, boundary["dev"], "handoff: 2\n")
    assert [pull["base"]["ref"] for pull in hub.pulls] == ["trunk/a#b"]


def test_a_team_that_changed_its_workflow_keeps_its_other_jobs(hub, boundary):
    own = {"README.md": "Orders\n", ".github/workflows/test.yml": "their own",
           WORKFLOW: "changed by the team", "deploy/aws/prod/handoff.yaml": "prod"}
    hub.branches["main"] = hub.commit(own, [])
    give(hub, boundary["dev"])
    tree = hub.files("cloud-factory/aws-dev")
    assert {name for name in tree if tree[name] != own.get(name)} == {WORKFLOW, HANDOFF}


def test_two_environments_get_the_same_workflow(hub, boundary):
    give(hub, boundary["dev"])
    give(hub, boundary["prod"])
    assert [pull["head"]["ref"] for pull in hub.pulls] == [
        "cloud-factory/aws-dev", "cloud-factory/aws-prod"]
    assert (hub.files("cloud-factory/aws-dev")[WORKFLOW]
            == hub.files("cloud-factory/aws-prod")[WORKFLOW])


def test_an_empty_repository_is_named(hub, boundary):
    hub.refused["GET", "git/ref/heads/main"] = 409
    with pytest.raises(SpecError, match="acme/orders.*no commit"):
        give(hub, boundary["dev"])


@pytest.mark.parametrize("repo, tag", [
    (FACTORY, "main"), (FACTORY, "v1.0.0\nx: y"), ("acme/x y", TAG), ("acme", TAG)])
def test_only_a_release_goes_into_the_workflow(hub, boundary, repo, tag):
    with pytest.raises(SpecError):
        deliver(boundary["dev"], "h\n", repo, tag, hub)
    assert hub.calls == []


@pytest.mark.parametrize("branch, files, title", [
    ("main", {"a": "x"}, "t"), ("cloud-factory/../main", {"a": "x"}, "t"),
    ("cloud-factory/x", {"../a": "x"}, "t"), ("cloud-factory/x", {"/a": "x"}, "t"),
    ("cloud-factory/x", {"a//b": "x"}, "t"), ("cloud-factory/x", {".git/config": "x"}, "t"),
    ("cloud-factory/x", {}, "t"), ("cloud-factory/x", {"a": "x"}, "t\nu")])
def test_a_pull_request_only_touches_our_branches(hub, branch, files, title):
    with pytest.raises(SpecError):
        open_pull_request("acme/orders", branch, files, title, "body", hub)
    assert hub.calls == []


# ---- issues ----

def test_an_existing_issue_is_not_opened_twice(hub):
    first = open_issue("acme/orders", "An exception expires", "one", hub)
    assert open_issue("acme/orders", "An exception expires", "two", hub) == first
    assert [issue["body"] for issue in hub.issues] == ["one"]
    for other in ("An exception expires soon", "An exception"):
        assert open_issue("acme/orders", other, "x", hub) != first


def test_an_issue_is_found_on_a_later_page(hub):
    hub.issues = [{"title": f"n{n}", "html_url": f"u{n}"} for n in range(250)]
    assert open_issue("acme/orders", "n249", "x", hub) == "u249"
    assert hub.writes == []


def test_a_pull_request_with_that_title_is_no_issue(hub):
    hub.issues = [{"title": "Expires", "html_url": "u", "pull_request": {}}]
    assert open_issue("acme/orders", "Expires", "x", hub) != "u"


@pytest.mark.parametrize("title", ["", " x", "a\nb", "a\u2028b", "x" * 257])
def test_a_title_that_would_not_be_found_again_is_refused(hub, title):
    with pytest.raises(SpecError):
        open_issue("acme/orders", title, "x", hub)
    assert hub.calls == []


@pytest.mark.parametrize("repo", ["orders", "acme/..", "acme/orders/x", "acme/a?b", "../x"])
def test_a_repository_that_is_not_one_is_refused(hub, repo):
    with pytest.raises(SpecError):
        open_issue(repo, "t", "x", hub)
    assert hub.calls == []


# ---- text from a spec ----

def inside(code):
    """What CommonMark shows as code, when all of `code` is one code span."""
    fence = re.match(r"`+", code)[0]
    runs = [run[0] for run in re.finditer(r"`+", code)]
    assert runs[0] == runs[-1] == fence and runs.count(fence) == 2 and len(runs) >= 2
    assert len(fence) <= 80  # a longer one is no code to some readers of Markdown
    text = code[len(fence):-len(fence)]
    return text[1:-1] if text[0] == text[-1] == " " and text.strip() else text


@pytest.mark.parametrize("text", [
    "@acme/platform", "see #1 <img src=x> [a](http://b)", "a `@name` b", "`", "``", "`@name",
    "@name`", "` @name `", "``` @name", "a\\`@name", "|a|", "*x*",
    "`".join(["`" * n for n in range(0, 9)]) + " @x"])
def test_text_from_a_spec_cannot_mention_people(text):
    assert inside(as_code(text)) == text


def test_every_length_of_backticks_does_not_get_out():
    text = " ".join("`" * length for length in range(1, 100)) + " @name"
    assert "@name" not in as_code(text) and inside(as_code(text))
    assert inside(as_code("`" * 990 + " @name")) == "`" * 990 + " @name"


@pytest.mark.parametrize("text", ["a\n\n@name", "a\r\n@name", "a\u2028b", "a\x85b", "a\tb",
                                  "\n```\n@name\n```\n"])
def test_line_breaks_do_not_end_the_code(text):
    code = as_code(text)
    assert code.splitlines() == [code]
    assert inside(code) == " ".join(text.split())


def test_what_cannot_be_seen_is_spelled_out():
    assert as_code("a\u202eb\x00c\u200bd") == r"`a\u202eb\u0000c\u200bd`"


@pytest.mark.parametrize("text", ["", " \n "])
def test_an_empty_text_is_still_code(text):
    assert as_code(text) == "`(empty)`"


# ---- the runner ----

@pytest.fixture
def gh(tmp_path, monkeypatch):
    """Puts a program in place of gh, which keeps what it was given and answers as told."""
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "gh"
    program.write_text(f"""#!/bin/sh
printf '%s\\n' "$@" > "{tmp_path}/arguments"
env > "{tmp_path}/environment"
cat > "{tmp_path}/stdin"
cat "{tmp_path}/answer"
echo "{SECRET}" >&2
exit $(cat "{tmp_path}/exit")
""")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_TOKEN", "writer-token")

    def answer(status="200 OK", body="{}", code=0):
        (tmp_path / "answer").write_bytes(
            f"HTTP/2.0 {status}\nContent-Type: x\r\n\r\n{body}".encode())
        (tmp_path / "exit").write_text(str(code))
        return lambda name: (tmp_path / name).read_text()
    return answer


def call(method, path, body=None):
    return ["gh", "api", "--hostname", "github.com", "--method", method, path,
            *([] if body is None else ["--input", "-"])], body


def test_the_runner_sends_the_body_on_standard_input(gh, monkeypatch):
    monkeypatch.setenv("GH_HOST", "evil.example")
    monkeypatch.setenv("GH_DEBUG", "api")
    seen = gh("201 Created", '{"html_url": "é"}')
    body = {"title": "t", "body": SECRET}
    assert gh_runner()(*call("POST", "repos/acme/orders/issues", body)) == {"html_url": "é"}
    assert json.loads(seen("stdin")) == body
    assert SECRET not in seen("arguments") and "writer-token" not in seen("arguments")
    environment = seen("environment")
    assert "GH_TOKEN=writer-token" in environment
    assert "GH_HOST" not in environment and "GH_DEBUG" not in environment


def test_an_answer_without_text_is_none(gh):
    gh("201 Created", "")
    path = "repos/acme/orders/actions/oidc/customization/sub"
    assert gh_runner()(*call("PUT", path, {})) is None


def test_an_error_gives_the_status_and_path_only(gh, capfd):
    gh("404 Not Found", f'{{"message": "{SECRET}"}}', code=1)
    with pytest.raises(ApiError) as error:
        gh_runner()(*call("GET", "repos/acme/orders/contents/a?ref=" + SHA))
    assert error.value.status == 404
    assert error.value.problems == ["GitHub: GET repos/acme/orders/contents/a: failed (HTTP 404)"]
    assert SECRET not in "".join(capfd.readouterr())


@pytest.mark.parametrize("answer, code", [("", 1), ("HTTP/2.0 200 OK\n\nnot json " + SECRET, 0)])
def test_no_answer_or_no_json_is_an_error(gh, tmp_path, answer, code):
    gh(code=code)
    (tmp_path / "answer").write_text(answer)
    with pytest.raises(SpecError) as error:
        gh_runner()(*call("GET", "repos/acme/orders"))
    assert SECRET not in f"{error.value}{error.value.__cause__}"


@pytest.mark.parametrize("argv", [
    call("DELETE", "repos/acme/orders")[0], call("GET", "user")[0],
    call("PUT", "repos/acme/orders/contents/a", {})[0], call("GET", "repos/acme/..")[0],
    call("GET", "https://evil.example/repos/acme/orders")[0], call("GET", "repos/{owner}/x")[0],
    call("PATCH", "repos/acme/orders/git/refs/heads/main", {})[0],
    call("GET", "repos/acme/orders\n")[0], call("GET", "repos/acme/orders/contents/../x")[0],
    [*call("GET", "repos/acme/orders")[0], "--verbose"], ["gh", "auth", "token"],
    ["gh", "api", "--hostname", "evil.example", "--method", "GET", "repos/acme/orders"],
    ["gh", "api", "repos/acme/orders"], []])
def test_the_runner_starts_nothing_else(gh, tmp_path, argv):
    gh()
    with pytest.raises(SpecError, match="refused"):
        gh_runner()(argv, {} if "--input" in argv else None)
    assert not (tmp_path / "arguments").exists()


def test_the_runner_needs_the_jobs_token(gh, monkeypatch):
    gh()
    monkeypatch.delenv("GH_TOKEN")
    with pytest.raises(SpecError, match="GH_TOKEN"):
        gh_runner()


# ---- the team's workflow ----

@pytest.fixture
def workflow():
    text = files("cloud_factory").joinpath("data", "team", "cloud-deploy.yml").read_text()
    return yaml.load(text, yaml.BaseLoader)


def listed(workflow, folder):
    [checkout, step] = workflow["jobs"]["list"]["steps"]
    output = folder / "output"
    done = subprocess.run(["bash", "-c", step["run"]], cwd=folder, capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output)})
    assert done.returncode == 0, done.stderr
    [line] = output.read_text().splitlines()
    return json.loads(line.removeprefix("places=")), done.stdout


def test_the_workflow_lists_the_environments_with_an_app(workflow, tmp_path):
    for name in ("aws/dev/app.yaml", "aws/dev/handoff.yaml", "aws/prod/handoff.yaml",
                 "gcp/a-1/app.yaml", "azure/empty/x", "other/dev/app.yaml",
                 'aws/a"b/app.yaml', "aws/a\n::error::x/app.yaml", "aws/Dev/app.yaml"):
        path = tmp_path / "deploy" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    places, said = listed(workflow, tmp_path)
    assert places == [{"cloud": "aws", "env": "dev"}, {"cloud": "gcp", "env": "a-1"}]
    assert "aws/prod has no app.yaml yet" in said
    assert "\n::error::" not in said


def test_a_repository_without_apps_starts_no_deploy(workflow, tmp_path):
    assert listed(workflow, tmp_path)[0] == []
    assert workflow["jobs"]["deploy"]["if"] == "needs.list.outputs.places != '[]'"


def test_the_workflow_asks_for_no_more_than_it_needs(workflow):
    assert set(workflow["on"]) == {"pull_request", "push", "workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read", "id-token": "write"}
    jobs = workflow["jobs"]
    assert "default_branch" in jobs["list"]["if"]
    assert not any("permissions" in job for job in jobs.values())
    [checkout, step] = jobs["list"]["steps"]
    assert checkout == {"uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                        "with": {"persist-credentials": "false"}}
    assert "${{" not in step["run"]
    deploy = jobs["deploy"]
    assert deploy["needs"] == "list" and deploy["strategy"]["fail-fast"] == "false"
    assert set(deploy["with"]) == {"cloud", "env"}
    assert deploy["secrets"] == {
        "CLOUD_FACTORY_READER_APP_ID": "${{ secrets.CLOUD_FACTORY_READER_APP_ID }}",
        "CLOUD_FACTORY_READER_KEY": "${{ secrets.CLOUD_FACTORY_READER_KEY }}"}
