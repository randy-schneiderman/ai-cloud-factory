"""Signing in with GitHub's token. No test calls a cloud or GitHub."""
import http.client
import http.server
import io
import json
import os
import stat
import threading
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from cloud_factory.errors import SpecError
from cloud_factory.pipeline import signin
from cloud_factory.pipeline.signin import github_token, signed_in

CLOUDS = ("aws", "azure", "gcp")
PROVIDER = "projects/123456/locations/global/workloadIdentityPools/factory/providers/github"
ID = "00000000-0000-0000-0000-00000000000{}"
IDENTITIES = {
    "aws": {"cloud": "aws", "auth": "oidc", "deploy_as": "arn:aws:iam::111122223333:role/deploy"},
    "azure": {"cloud": "azure", "auth": "oidc", "deploy_as": ID.format(1),
              "tenant_id": ID.format(2), "subscription_id": ID.format(3)},
    "gcp": {"cloud": "gcp", "auth": "oidc", "provider": PROVIDER,
            "deploy_as": "deploy@acme-orders-dev.iam.gserviceaccount.com"},
}
# What each cloud's part of the environment may hold, whatever is set outside.
OWN = {
    "aws": {"AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_SESSION_NAME",
            "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"},
    "azure": {"ARM_USE_OIDC", "ARM_USE_CLI", "ARM_CLIENT_ID", "ARM_TENANT_ID",
              "ARM_SUBSCRIPTION_ID", "AZURE_CONFIG_DIR", "ACTIONS_ID_TOKEN_REQUEST_URL",
              "ACTIONS_ID_TOKEN_REQUEST_TOKEN"},
    "gcp": {"GOOGLE_APPLICATION_CREDENTIALS"},
}
REQUEST_URL = "https://token.example/request?api-version=2.0"
REQUEST_TOKEN = "s3cret-request-token"
OUTSIDE = {
    "AWS_ACCESS_KEY_ID": "outside", "AWS_SECRET_ACCESS_KEY": "outside",
    "AWS_SESSION_TOKEN": "outside", "AWS_PROFILE": "outside", "AWS_ENDPOINT_URL": "outside",
    "ARM_CLIENT_SECRET": "outside", "ARM_ACCESS_KEY": "outside", "AZURE_CONFIG_DIR": "outside",
    "GOOGLE_CREDENTIALS": "outside", "GOOGLE_OAUTH_ACCESS_TOKEN": "outside",
    "GOOGLE_APPLICATION_CREDENTIALS": "outside", "CLOUDSDK_AUTH_ACCESS_TOKEN": "outside",
}


@pytest.fixture(autouse=True)
def job(monkeypatch):
    """The environment of a GitHub job that may ask for tokens."""
    for name in list(os.environ):
        monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", REQUEST_URL)
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", REQUEST_TOKEN)


class Tokens:
    """Stands for asking GitHub: a new token each time, and the audiences asked for."""

    def __init__(self):
        self.audiences = []

    def __call__(self, audience):
        self.audiences.append(audience)
        return f"s3cret-token-{len(self.audiences)}"


def files_in(folder):
    return [path for path in Path(folder).rglob("*") if path.is_file()]


@pytest.mark.parametrize("cloud", CLOUDS)
def test_each_cloud_gets_only_its_own_variables(cloud, tmp_path, monkeypatch):
    for name, value in OUTSIDE.items():
        monkeypatch.setenv(name, value)
    with signed_in(IDENTITIES[cloud], tmp_path, Tokens()) as env:
        assert set(env) == {"PATH"} | OWN[cloud]
        assert "outside" not in env.values()


def test_the_variables_of_aws(tmp_path):
    with signed_in(IDENTITIES["aws"], tmp_path, Tokens()) as env:
        assert env["AWS_ROLE_ARN"] == "arn:aws:iam::111122223333:role/deploy"
        assert env["AWS_ROLE_SESSION_NAME"] == "cloud-factory"
        assert Path(env["AWS_WEB_IDENTITY_TOKEN_FILE"]).read_text() == "s3cret-token-1"


def test_the_variables_of_azure(tmp_path):
    with signed_in(IDENTITIES["azure"], tmp_path, Tokens()) as env:
        assert env["ARM_USE_OIDC"] == "true"
        assert env["ARM_USE_CLI"] == "false"
        assert (env["ARM_CLIENT_ID"], env["ARM_TENANT_ID"], env["ARM_SUBSCRIPTION_ID"]) == (
            ID.format(1), ID.format(2), ID.format(3))
        assert env["ACTIONS_ID_TOKEN_REQUEST_URL"] == REQUEST_URL
        assert env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"] == REQUEST_TOKEN
        config = Path(env["AZURE_CONFIG_DIR"])
        assert config.is_dir() and tmp_path in config.parents


def test_the_credentials_file_of_gcp(tmp_path):
    with signed_in(IDENTITIES["gcp"], tmp_path, Tokens()) as env:
        doc = json.loads(Path(env["GOOGLE_APPLICATION_CREDENTIALS"]).read_text())
    source = doc.pop("credential_source")
    assert doc == {
        "type": "external_account",
        "audience": f"//iam.googleapis.com/{PROVIDER}",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url":
            "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
            "deploy@acme-orders-dev.iam.gserviceaccount.com:generateAccessToken",
    }
    assert source["url"].startswith(f"{REQUEST_URL}&audience=")
    assert source["headers"] == {"Authorization": f"Bearer {REQUEST_TOKEN}"}
    assert source["format"] == {"type": "json", "subject_token_field_name": "value"}


@pytest.mark.parametrize("cloud, audience", [
    ("aws", "sts.amazonaws.com"),
    # azurerm asks for its own token, and names this audience by itself.
    ("azure", None),
    ("gcp", f"https://iam.googleapis.com/{PROVIDER}"),
])
def test_the_audience_is_the_contracts(cloud, audience, tmp_path):
    token = Tokens()
    with signed_in(IDENTITIES[cloud], tmp_path, token) as env:
        asked = list(token.audiences)
        if cloud == "gcp":
            doc = json.loads(Path(env["GOOGLE_APPLICATION_CREDENTIALS"]).read_text())
            query = parse_qs(urlsplit(doc["credential_source"]["url"]).query)
            asked += query["audience"]
            assert query["api-version"] == ["2.0"]
    assert asked == ([audience] if audience else [])


@pytest.mark.parametrize("cloud", CLOUDS)
@pytest.mark.parametrize("error", [None, RuntimeError("stopped"), KeyboardInterrupt()])
def test_token_files_are_private_and_gone_afterwards(cloud, error, tmp_path):
    # A wide umask must not matter.
    before = os.umask(0)
    try:
        with signed_in(IDENTITIES[cloud], tmp_path, Tokens()) as env:
            env.refresh()
            files = files_in(tmp_path)
            assert len(files) == (0 if cloud == "azure" else 1)
            assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in files)
            folders = [path for path in tmp_path.rglob("*") if path.is_dir()]
            assert folders
            assert all(stat.S_IMODE(path.stat().st_mode) == 0o700 for path in folders)
            if error:
                raise error
    except (RuntimeError, KeyboardInterrupt) as raised:
        assert raised is error
    finally:
        os.umask(before)
    assert list(tmp_path.iterdir()) == []


def test_what_else_is_in_the_folder_stays(tmp_path):
    (tmp_path / "other").write_text("kept")
    with signed_in(IDENTITIES["aws"], tmp_path, Tokens()):
        pass
    assert [path.name for path in tmp_path.iterdir()] == ["other"]


def test_nothing_is_left_when_github_gives_no_token(tmp_path):
    def refuse(audience):
        raise SpecError(["no token"])
    with pytest.raises(SpecError, match="no token"):
        with signed_in(IDENTITIES["aws"], tmp_path, refuse):
            raise AssertionError("signed in without a token")
    assert list(tmp_path.iterdir()) == []


def test_an_empty_token_is_refused(tmp_path):
    with pytest.raises(SpecError, match="gave no token"):
        with signed_in(IDENTITIES["aws"], tmp_path, lambda audience: ""):
            raise AssertionError("signed in without a token")


def test_the_paths_work_from_another_folder(tmp_path, monkeypatch):
    # Terraform runs in the root's folder, not in the one this was called from.
    monkeypatch.chdir(tmp_path)
    for cloud, name in (("aws", "AWS_WEB_IDENTITY_TOKEN_FILE"), ("azure", "AZURE_CONFIG_DIR"),
                        ("gcp", "GOOGLE_APPLICATION_CREDENTIALS")):
        with signed_in(IDENTITIES[cloud], Path("."), Tokens()) as env:
            assert Path(env[name]).is_absolute()


def test_refresh_writes_a_new_token_to_the_same_file(tmp_path):
    token = Tokens()
    with signed_in(IDENTITIES["aws"], tmp_path, token) as env:
        before = dict(env)
        env.refresh()
        assert dict(env) == before
        assert Path(env["AWS_WEB_IDENTITY_TOKEN_FILE"]).read_text() == "s3cret-token-2"
    assert token.audiences == ["sts.amazonaws.com"] * 2


@pytest.mark.parametrize("cloud", ("azure", "gcp"))
def test_refresh_does_nothing_where_the_provider_asks_itself(cloud, tmp_path):
    token = Tokens()
    with signed_in(IDENTITIES[cloud], tmp_path, token) as env:
        env.refresh()
    assert token.audiences == []


def test_the_environment_keeps_no_other_cloud_key(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "outside")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "outside")
    with signed_in(IDENTITIES["aws"], tmp_path, Tokens()) as env:
        assert "AWS_ACCESS_KEY_ID" not in env and "AWS_SECRET_ACCESS_KEY" not in env
        # Nor may the SDK find keys in the home folder.
        assert env["AWS_CONFIG_FILE"] == env["AWS_SHARED_CREDENTIALS_FILE"] == os.devnull


def test_what_terraform_and_git_need_is_kept_and_nothing_else(tmp_path, monkeypatch):
    needed = {"HOME": "/home/runner", "HTTPS_PROXY": "http://127.0.0.1:1",
              "TF_PLUGIN_CACHE_DIR": "/cache", "GIT_CONFIG_COUNT": "1",
              "GIT_CONFIG_KEY_0": "http.extraheader", "GIT_CONFIG_VALUE_0": "header"}
    # TF_LOG would print what the provider sends; the others are keys or change what runs.
    others = {"TF_LOG": "TRACE", "TF_CLI_ARGS": "-lock=false", "TF_VAR_x": "1",
              "WRITER_KEY": "key", "GH_TOKEN": "key", "ACTIONS_RUNTIME_TOKEN": "key"}
    for name, value in (needed | others).items():
        monkeypatch.setenv(name, value)
    with signed_in(IDENTITIES["aws"], tmp_path, Tokens()) as env:
        assert {name: env.get(name) for name in needed} == needed
        assert not set(others) & set(env)


@pytest.mark.parametrize("cloud", CLOUDS)
def test_no_token_is_ever_printed(cloud, tmp_path, capfd):
    with signed_in(IDENTITIES[cloud], tmp_path, Tokens()) as env:
        env.refresh()
        print(env, repr(env), f"{env}")
    said = "".join(capfd.readouterr())
    assert "PATH" in said and "s3cret" not in said


@pytest.mark.parametrize("cloud", ("azure", "gcp"))
@pytest.mark.parametrize("name", ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"))
def test_a_job_that_may_not_ask_for_tokens_is_refused(cloud, name, tmp_path, monkeypatch):
    monkeypatch.delenv(name)
    with pytest.raises(SpecError, match=f"{name}: .*id-token: write") as raised:
        with signed_in(IDENTITIES[cloud], tmp_path, Tokens()):
            raise AssertionError("signed in")
    assert "s3cret" not in str(raised.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("cloud, field", [
    ("aws", "deploy_as"), ("azure", "deploy_as"), ("azure", "tenant_id"),
    ("azure", "subscription_id"), ("gcp", "deploy_as"), ("gcp", "provider")])
@pytest.mark.parametrize("value", ["", None, 7])
def test_an_identity_that_lacks_a_field_is_refused(cloud, field, value, tmp_path):
    with pytest.raises(SpecError) as raised:
        with signed_in({**IDENTITIES[cloud], field: value}, tmp_path, Tokens()):
            raise AssertionError("signed in")
    assert raised.value.problems == [f"identity.{field}: must be text and not empty"]


@pytest.mark.parametrize("change, problem", [
    ({"cloud": "other"}, "identity.cloud: must be one of aws, azure, gcp"),
    ({"auth": "key"}, "identity.auth: must be oidc")])
def test_another_cloud_or_way_to_sign_in_is_refused(change, problem, tmp_path):
    with pytest.raises(SpecError) as raised:
        with signed_in({**IDENTITIES["aws"], **change}, tmp_path, Tokens()):
            raise AssertionError("signed in")
    assert raised.value.problems == [problem]


def test_an_identity_cannot_change_the_addresses_of_gcp(tmp_path):
    identity = {**IDENTITIES["gcp"], "deploy_as": "a/../b?c#d", "provider": "p&audience=x"}
    with signed_in(identity, tmp_path, Tokens()) as env:
        doc = json.loads(Path(env["GOOGLE_APPLICATION_CREDENTIALS"]).read_text())
    assert doc["service_account_impersonation_url"].endswith(
        "/serviceAccounts/a%2F..%2Fb%3Fc%23d:generateAccessToken")
    query = parse_qs(urlsplit(doc["credential_source"]["url"]).query)
    assert query["audience"] == ["https://iam.googleapis.com/p&audience=x"]


# ---- asking GitHub ----

class Answers:
    """Stands for the network: keeps the request and gives one answer."""

    def __init__(self, monkeypatch, answer):
        self.requests = []

        def send(opener, request, timeout):
            self.requests.append((request, timeout))
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)
        monkeypatch.setattr(urllib.request.OpenerDirector, "open", send)


def test_github_is_asked_for_a_token_for_the_audience(monkeypatch):
    answers = Answers(monkeypatch, b'{"count": 1, "value": "the.new.token"}')
    assert github_token("api://AzureADTokenExchange") == "the.new.token"
    (request, timeout), = answers.requests
    assert request.full_url == f"{REQUEST_URL}&audience=api%3A%2F%2FAzureADTokenExchange"
    assert request.get_header("Authorization") == f"Bearer {REQUEST_TOKEN}"
    assert timeout > 0


@pytest.mark.parametrize("answer", [
    urllib.error.HTTPError(REQUEST_URL, 403, "s3cret-answer", {}, None),
    urllib.error.URLError("s3cret-answer"), TimeoutError("s3cret-answer"),
    http.client.BadStatusLine("s3cret-answer"),
    b"s3cret-answer", b'{"other": "s3cret-answer"}', b'["s3cret-answer"]',
    b'{"value": ["s3cret-answer"]}', b'{"value": ""}', b"\xff"])
def test_a_failed_request_shows_neither_the_secret_nor_the_answer(monkeypatch, answer):
    Answers(monkeypatch, answer)
    with pytest.raises(SpecError) as error:
        github_token("cloud-factory")
    shown = "".join(traceback.format_exception(error.value))
    assert "GitHub's token for cloud-factory: " in str(error.value)
    assert "s3cret" not in str(error.value) and REQUEST_TOKEN not in shown
    assert "s3cret-answer" not in "".join(traceback.format_exception_only(error.value))


def test_the_secret_goes_only_to_an_https_address(monkeypatch):
    answers = Answers(monkeypatch, b'{"value": "x"}')
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "http://token.example/?a=1")
    with pytest.raises(SpecError, match="not an https address"):
        github_token("x")
    assert answers.requests == []


def test_a_job_that_may_not_ask_is_told(monkeypatch):
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    with pytest.raises(SpecError, match="id-token: write"):
        github_token("x")


def test_the_secret_does_not_follow_a_redirect():
    seen = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Server) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            opener = urllib.request.build_opener(signin._NoRedirect)
            with pytest.raises(urllib.error.HTTPError):
                opener.open(f"http://127.0.0.1:{server.server_port}/first", timeout=5)
        finally:
            server.shutdown()
    assert seen == ["/first"]


def test_the_factorys_own_project_is_given_to_terraform(tmp_path):
    identity = {**IDENTITIES["gcp"], "project": "acme-factory"}
    with signed_in(identity, tmp_path, Tokens()) as env:
        assert env["GOOGLE_PROJECT"] == "acme-factory"
