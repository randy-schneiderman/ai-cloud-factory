"""Signing in to a cloud with GitHub's token, so that no cloud key is stored anywhere.

Terraform gets an environment of its own: the few variables listed here, and this cloud's. All
others are left out, such as keys, `TF_VAR_*` and `TF_LOG`, which would print what is sent.

Not proven live: no cloud has accepted such a sign-in yet. The real providers and state backends
were run with these settings against a local stand-in for GitHub and for AWS's sign-in, and sent
what is expected. What the clouds make of it is known from their documentation only.
"""
import http.client
import json
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from ..errors import SpecError

Token = Callable[[str], str]  # an audience in, GitHub's token for it out

AZURE_AUDIENCE = "api://AzureADTokenExchange"
_AWS_AUDIENCE = "sts.amazonaws.com"
_REQUEST = ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")
# What Terraform, and git when it fetches the modules, need from the job.
_KEPT = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL",
         "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
         "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO",
         "TF_PLUGIN_CACHE_DIR", "TF_CLI_CONFIG_FILE", "TF_IN_AUTOMATION")
_KEPT_PREFIX = "GIT_CONFIG_"  # may hold the token that reads the catalog
_FIELDS = {"aws": ("deploy_as",), "azure": ("deploy_as", "tenant_id", "subscription_id"),
           "gcp": ("deploy_as", "provider")}
_TIMEOUT = 30  # seconds
_MOST_ANSWER = 100_000  # bytes; a token is a few thousand


class Environment(dict):
    """The variables for one cloud. Call `refresh()` before every Terraform command.

    On aws that writes a new token to the same file: one lives only a few minutes. Elsewhere it
    does nothing, since the providers ask GitHub themselves.
    """

    def __init__(self, variables: dict[str, str], renew: Callable[[], None] | None = None):
        super().__init__(variables)
        self._renew = renew

    def refresh(self) -> None:
        if self._renew:
            self._renew()

    def __repr__(self):
        # Some of the values are secrets, and this may end up in an error or a log.
        return f"Environment({', '.join(sorted(self))})"


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` so that nobody else can read it, not even for a moment. A reader
    sees the old text or the new, never half of it."""
    new = path.with_name(f"{path.name}.new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as file:
        file.write(text)
    os.replace(new, path)


def write_token(path: Path, token: Token, audience: str) -> None:
    text = token(audience)
    if not text:
        raise SpecError([f"GitHub gave no token for {audience}"])
    write_private(path, text)


def _identity_problems(identity):
    cloud = identity.get("cloud")
    if cloud not in _FIELDS:
        return [f"identity.cloud: must be one of {', '.join(_FIELDS)}"]
    problems = [] if identity.get("auth") == "oidc" else ["identity.auth: must be oidc"]
    return problems + [f"identity.{name}: must be text and not empty" for name in _FIELDS[cloud]
                       if not (isinstance(identity.get(name), str) and identity[name])]


def _token_request():
    """Where a provider asks GitHub for a token, and the secret it shows there."""
    problems = [f"{name}: is not set; the job needs the permission `id-token: write`"
                for name in _REQUEST if not os.environ.get(name)]
    if problems:
        raise SpecError(problems)
    return {name: os.environ[name] for name in _REQUEST}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Going on elsewhere would take the secret along."""

    def redirect_request(self, *_):
        return None


def github_token(audience: str) -> str:
    """GitHub's token for this job and `audience`. No error holds the token, the answer or the
    secret that was shown for it."""
    url, secret = _token_request().values()
    failed = f"GitHub's token for {audience}"
    if not url.startswith("https://"):
        raise SpecError([f"{failed}: {_REQUEST[0]} is not an https address"])
    request = urllib.request.Request(f"{url}&audience={quote(audience, safe='')}",
                                     headers={"Authorization": f"Bearer {secret}"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=_TIMEOUT) as answer:
            found = json.loads(answer.read(_MOST_ANSWER))["value"]
    except urllib.error.HTTPError as error:
        raise SpecError([f"{failed}: GitHub refused it (HTTP {error.code})"]) from None
    except (OSError, http.client.HTTPException):
        raise SpecError([f"{failed}: GitHub cannot be reached"]) from None
    except (ValueError, KeyError, TypeError, RecursionError):
        found = None
    if not (isinstance(found, str) and found):
        raise SpecError([f"{failed}: GitHub's answer holds none"])
    return found


def _aws(identity, folder, token):
    path = folder / "token"

    def renew():
        write_token(path, token, _AWS_AUDIENCE)
    renew()
    return {"AWS_ROLE_ARN": identity["deploy_as"],
            "AWS_WEB_IDENTITY_TOKEN_FILE": str(path),
            "AWS_ROLE_SESSION_NAME": "cloud-factory",
            # So that no profile or key from the home folder is used.
            "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}, renew


def _azure(identity, folder, token):
    """azurerm, the provider and the state, asks GitHub itself and names AZURE_AUDIENCE."""
    config = folder / "az"
    config.mkdir(mode=0o700)
    return {**_token_request(), "ARM_USE_OIDC": "true",
            # Otherwise it falls back to whoever az is signed in as.
            "ARM_USE_CLI": "false",
            "ARM_CLIENT_ID": identity["deploy_as"], "ARM_TENANT_ID": identity["tenant_id"],
            "ARM_SUBSCRIPTION_ID": identity["subscription_id"],
            "AZURE_CONFIG_DIR": str(config)}, None


def _gcp(identity, folder, token):
    """The file holds no token. It says where to get one, for which provider, and which service
    account to act as."""
    url, secret = _token_request().values()
    provider = f"//iam.googleapis.com/{identity['provider']}"
    account = quote(identity["deploy_as"], safe="@")
    path = folder / "credentials.json"
    write_private(path, json.dumps({
        "type": "external_account",
        "audience": provider,
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url":
            "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
            f"{account}:generateAccessToken",
        "credential_source": {
            # GitHub's address already has a query.
            "url": f"{url}&audience={quote(f'https:{provider}', safe='')}",
            "headers": {"Authorization": f"Bearer {secret}"},
            "format": {"type": "json", "subject_token_field_name": "value"}}}))
    variables = {"GOOGLE_APPLICATION_CREDENTIALS": str(path)}
    if "project" in identity:  # the factory's own, for roots that name none
        variables["GOOGLE_PROJECT"] = identity["project"]
    return variables, None


_CLOUDS = {"aws": _aws, "azure": _azure, "gcp": _gcp}


@contextmanager
def signed_in(identity: dict, folder: Path, token: Token) -> Iterator[Environment]:
    """The environment in which Terraform is signed in as `identity`.

    `identity` is the handoff's, plus `cloud` and, on azure, `subscription_id`. The factory's own
    has a `project` on gcp. Its files are in
    a new folder inside `folder`, which is removed at the end, also after an error.
    """
    problems = _identity_problems(identity)
    if problems:
        raise SpecError(problems)
    kept = {name: value for name, value in os.environ.items()
            if name in _KEPT or name.startswith(_KEPT_PREFIX)}
    # Only its owner can open a folder that mkdtemp makes. The path is absolute because
    # Terraform runs elsewhere.
    private = Path(tempfile.mkdtemp(prefix="signin-", dir=Path(folder).resolve()))
    try:
        variables, renew = _CLOUDS[identity["cloud"]](identity, private, token)
        yield Environment({**kept, **variables}, renew)
    finally:
        shutil.rmtree(private)
