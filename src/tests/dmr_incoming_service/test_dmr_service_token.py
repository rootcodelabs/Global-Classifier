"""GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN: the secret the guard of the /dmr Ruuter DSLs requires.
The service sends it on every database call and refuses to start without it. The repo leaves it
empty: each environment sets it in its own constants.ini.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from dmr_incoming_service import app as app_module
from dmr_incoming_service import settings
from dmr_incoming_service.clients import SERVICE_TOKEN_HEADER
from dmr_incoming_service.settings import SERVICE_TOKEN_KEY, parse_service_token

SRC_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = SRC_DIR.parent
REPO_CONSTANTS = REPO_DIR / "constants.ini"
GUARD = REPO_DIR / "DSL/Ruuter.public/global-classifier/POST/dmr/.guard"
TOKEN_KEY = SERVICE_TOKEN_KEY


# ---- parse_service_token


@pytest.mark.parametrize("value", ["", "   ", None])
def test_empty_token_is_refused(value):
    with pytest.raises(RuntimeError, match="GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN"):
        parse_service_token(value)


def test_token_is_kept_without_surrounding_spaces():
    assert parse_service_token("  s3cret  ") == "s3cret"


def import_settings_with(token_line, tmp_path):
    """Imports settings in a fresh interpreter with the repo's constants.ini, but this token line."""
    constants = REPO_CONSTANTS.read_text(encoding="utf-8")
    constants = re.sub(rf"(?m)^{TOKEN_KEY}=.*\n?", "", constants) + token_line
    path = tmp_path / "constants.ini"
    path.write_text(constants, encoding="utf-8")
    env = {**os.environ, "CONSTANTS_FILE": str(path), "PYTHONPATH": str(SRC_DIR)}
    return subprocess.run(
        [sys.executable, "-c", "import dmr_incoming_service.settings"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("token_line", [f"{TOKEN_KEY}=\n", ""])
def test_service_does_not_start_without_a_token(token_line, tmp_path):
    # Every database call would get the guard's 401, every insert would fail and DMR would
    # redeliver forever, so the service stops at startup instead
    result = import_settings_with(token_line, tmp_path)

    assert result.returncode != 0
    assert f"{TOKEN_KEY} in constants.ini is empty" in result.stderr


def test_service_starts_with_a_token(tmp_path):
    result = import_settings_with(f"{TOKEN_KEY}=a-real-secret\n", tmp_path)

    assert result.returncode == 0, result.stderr


# ---- the guard, the client and constants.ini agree


def test_guard_checks_the_header_and_key_the_service_uses():
    guard = GUARD.read_text(encoding="utf-8")

    assert f"incoming.headers['{SERVICE_TOKEN_HEADER}']" in guard
    # Compared with the same constants.ini key the service reads, and refused when it is empty
    assert guard.count(f"[#{TOKEN_KEY}]") == 2
    assert f"'[#{TOKEN_KEY}]' !== ''" in guard
    assert "status: 401" in guard


def test_repo_constants_leaves_the_token_empty():
    # The secret lives only in each environment's constants.ini, never in the repo
    constants = REPO_CONSTANTS.read_text(encoding="utf-8")

    assert f"{TOKEN_KEY}=" in constants.splitlines()


def test_real_client_sends_the_configured_token():
    client = app_module.processor.db

    assert client.headers[SERVICE_TOKEN_HEADER] == settings.SERVICE_TOKEN
