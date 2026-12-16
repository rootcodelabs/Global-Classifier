"""GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN: the secret the guard of the internal/dmr Ruuter DSLs requires.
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
from dmr_incoming_service.settings import (
    SERVICE_TOKEN_KEY,
    SERVICE_TOKEN_MIN_LENGTH,
    parse_service_token,
)

SRC_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = SRC_DIR.parent
REPO_CONSTANTS = REPO_DIR / "constants.ini"
DMR_DSL_DIR = REPO_DIR / "DSL/Ruuter.private/global-classifier/POST/internal/dmr"
GUARD = DMR_DSL_DIR / ".guard"
TOKEN_KEY = SERVICE_TOKEN_KEY
# What `openssl rand -hex 32` gives: 64 hex characters
HEX_TOKEN = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


# ---- parse_service_token


@pytest.mark.parametrize("value", ["", "   ", None])
def test_empty_token_is_refused(value):
    with pytest.raises(RuntimeError, match=f"{TOKEN_KEY} in constants.ini is empty"):
        parse_service_token(value)


def test_token_is_kept_without_surrounding_spaces():
    assert parse_service_token(f"  {HEX_TOKEN}  ") == HEX_TOKEN


@pytest.mark.parametrize(
    "value",
    [
        HEX_TOKEN,
        "a" * SERVICE_TOKEN_MIN_LENGTH,
        "Base64url_token-with-UPPER-and_lower-0123",
    ],
)
def test_long_tokens_of_allowed_characters_are_accepted(value):
    assert parse_service_token(value) == value


@pytest.mark.parametrize(
    "value", ["test", "s3cret", "a" * (SERVICE_TOKEN_MIN_LENGTH - 1)]
)
def test_short_token_is_refused(value):
    with pytest.raises(
        RuntimeError, match=f"shorter than {SERVICE_TOKEN_MIN_LENGTH} characters"
    ):
        parse_service_token(value)


@pytest.mark.parametrize(
    "bad",
    [
        "'",  # would end the guard's '...' string
        "\\",  # escapes the closing quote
        "${",  # starts an expression inside the guard
        "}",
        "[#",  # Ruuter's constants placeholder
        " ",  # a space inside the token
        "+",  # base64 (not base64url) characters
        "/",
        "=",
        "ä",
    ],
)
def test_token_with_other_characters_is_refused(bad):
    value = HEX_TOKEN[:20] + bad + HEX_TOKEN[20:]

    with pytest.raises(
        RuntimeError, match="characters other than letters, digits"
    ) as error:
        parse_service_token(value)
    # The error ends up in the container log, so it never includes the token itself
    assert HEX_TOKEN[:20] not in str(error.value)


def test_short_token_error_does_not_include_the_token():
    with pytest.raises(RuntimeError) as error:
        parse_service_token("hunter2hunter2")

    assert "hunter2" not in str(error.value)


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
    result = import_settings_with(f"{TOKEN_KEY}={HEX_TOKEN}\n", tmp_path)

    assert result.returncode == 0, result.stderr


def test_service_does_not_start_with_a_weak_token(tmp_path):
    result = import_settings_with(f"{TOKEN_KEY}=a-real-secret\n", tmp_path)

    assert result.returncode != 0
    assert f"{TOKEN_KEY} in constants.ini is shorter than" in result.stderr


# ---- the guard, the client and constants.ini agree


def test_guard_checks_the_header_and_key_the_service_uses():
    guard = GUARD.read_text(encoding="utf-8")

    assert f"incoming.headers['{SERVICE_TOKEN_HEADER}']" in guard
    # Compared with the same constants.ini key the service reads, and refused when it is empty or
    # missing from constants.ini (Ruuter then leaves the placeholder as literal text)
    assert guard.count(f"[#{TOKEN_KEY}]") == 3
    assert f"'[#{TOKEN_KEY}]' !== ''" in guard
    assert f"!'[#{TOKEN_KEY}]'.startsWith('[' + '#')" in guard
    assert "status: 401" in guard


def test_every_guard_branch_ends_with_an_explicit_status():
    # A guard step that ends without a status counts as 200, so each returning step needs one
    guard = GUARD.read_text(encoding="utf-8")
    steps = re.split(r"(?m)^(?=\S)", guard)
    returning = [step for step in steps if re.search(r"(?m)^  return:", step)]

    assert len(returning) == 2
    for step in returning:
        assert re.search(r"(?m)^  status: \d{3}$", step), step


def test_every_dmr_dsl_allowlists_the_service_token_header():
    # Ruuter drops headers missing from a DSL's allowlist before the guard runs, so without this
    # entry the guard never sees the token and answers 401 to every call
    dsls = sorted(DMR_DSL_DIR.rglob("*.yml"))
    header_entry = re.compile(
        rf"(?m)^    headers:\n      - field: {re.escape(SERVICE_TOKEN_HEADER)}$"
    )

    assert len(dsls) == 7
    for dsl in dsls:
        assert header_entry.search(dsl.read_text(encoding="utf-8")), dsl.name


def test_no_dmr_dsl_is_left_in_ruuter_public():
    assert not (REPO_DIR / "DSL/Ruuter.public/global-classifier/POST/dmr").exists()


def test_service_calls_the_dsls_on_ruuter_private_internal():
    assert settings.DB_URL.endswith("/internal/dmr")
    assert settings.DB_URL.startswith(
        settings._dsl["GLOBAL_CLASSIFIER_RUUTER_PRIVATE"].rstrip("/")
    )


def test_repo_constants_leaves_the_token_empty():
    # The secret lives only in each environment's constants.ini, never in the repo
    constants = REPO_CONSTANTS.read_text(encoding="utf-8")

    assert f"{TOKEN_KEY}=" in constants.splitlines()


def test_real_client_sends_the_configured_token():
    client = app_module.processor.db

    assert client.headers[SERVICE_TOKEN_HEADER] == settings.SERVICE_TOKEN
