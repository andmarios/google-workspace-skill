"""`auth import-credentials --account` stores an OAuth client for one account.

That account's login uses it; every other account keeps the shared client.
Needed when accounts cannot share a client, e.g. a Workspace account on an
Internal client next to a Gmail account on a Personal one.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from gws.auth.oauth import LocalAuthProvider
from gws.cli import app
from gws.config import Config
from gws.crypto import load_encrypted
from gws.exceptions import AuthError, ExitCode

runner = CliRunner()


def _client(name: str) -> dict:
    return {
        "installed": {
            "client_id": f"{name}.apps.googleusercontent.com",
            "client_secret": "test-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }


SHARED, OWN = _client("shared"), _client("own")


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Keep tests away from the real ~/.config/gws-cli; register two accounts."""
    monkeypatch.setattr(Config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_PATH", tmp_path / "gws_config.json")
    monkeypatch.setattr(Config, "_LEGACY_BASE_DIR", tmp_path / "legacy")
    monkeypatch.setattr(LocalAuthProvider, "_LEGACY_TOKEN_PATH", tmp_path / "token.json")
    monkeypatch.setattr(LocalAuthProvider, "CREDENTIALS_PATH", tmp_path / "client_secret.json")
    for var in ("GWS_ACCOUNT", "GWS_ENCRYPTION", "GWS_HEADLESS"):
        monkeypatch.delenv(var, raising=False)
    config = Config.load()
    config.add_account("work")
    config.add_account("personal")
    for name, client in (("shared", SHARED), ("own", OWN)):
        (tmp_path / f"{name}.json").write_text(json.dumps(client))
    return tmp_path


def _import(tmp_path, name: str, *account_args: str):
    return runner.invoke(
        app, ["auth", "import-credentials", str(tmp_path / f"{name}.json"), *account_args]
    )


def _client_id_used_by(account: str) -> str:
    """Run the browser login for *account* and return the client id it used."""
    provider = LocalAuthProvider(account=account)
    flow = MagicMock()
    flow.run_local_server.return_value = MagicMock(valid=True)
    with (
        patch("gws.auth.oauth.InstalledAppFlow.from_client_config", return_value=flow) as build,
        patch.object(provider, "_find_available_port", return_value=8080),
        patch.object(provider, "_save_credentials"),
    ):
        provider._run_auth_flow(scopes=["openid"])
    return build.call_args.args[0]["installed"]["client_id"]


def test_account_client_is_used_only_by_that_account(isolated_config) -> None:
    assert _import(isolated_config, "shared").exit_code == 0
    result = _import(isolated_config, "own", "--account", "personal")
    assert result.exit_code == 0, result.output

    key = Config.load().get_encryption_key()
    assert load_encrypted(LocalAuthProvider.CREDENTIALS_PATH, key) == SHARED
    assert _client_id_used_by("personal") == "own.apps.googleusercontent.com"
    assert _client_id_used_by("work") == "shared.apps.googleusercontent.com"


def test_unknown_account_is_rejected_and_shared_client_kept(isolated_config) -> None:
    assert _import(isolated_config, "shared").exit_code == 0
    result = _import(isolated_config, "own", "--account", "nobody")

    assert result.exit_code == ExitCode.NOT_FOUND
    key = Config.load().get_encryption_key()
    assert load_encrypted(LocalAuthProvider.CREDENTIALS_PATH, key) == SHARED


def test_unreadable_account_client_fails_instead_of_using_shared(isolated_config) -> None:
    """Falling back to the shared client would fail later with a vague Google error."""
    assert _import(isolated_config, "shared").exit_code == 0
    assert _import(isolated_config, "own", "--account", "personal").exit_code == 0
    own = isolated_config / "accounts" / "personal" / "client_secret.json.enc"
    own.write_bytes(b"not fernet")

    with pytest.raises(AuthError, match="personal"):
        _client_id_used_by("personal")
