"""HTTP clients for the database (Ruuter private's internal/dmr DSLs), /chats/classify and the GC's own DMR agent.
Classify and agent failures come back as values with a readable reason, so the processor can
record why something failed. Database failures raise DbError. No client logs request bodies.
"""

from dataclasses import dataclass
from typing import Any

import requests
from requests.adapters import HTTPAdapter

JSON_HEADERS = {"Content-Type": "application/json"}
# Connections kept per host when a client makes its own session. requests keeps 10 by default;
# a full pool means a new connection per call plus a "Connection pool is full" warning. app.py
# passes sessions sized from the thread counts (settings.HTTP_POOL_MAXSIZE).
DEFAULT_POOL_MAXSIZE = 64


def new_session(pool_maxsize: int = DEFAULT_POOL_MAXSIZE) -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_maxsize=pool_maxsize)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class DbError(Exception):
    """A database call failed: Ruuter unreachable, timed out, an error status (the DSL answers
    500 when Resql fails, the guard 401 on a wrong token), or a body that is not a list of rows."""


# Header the guard of the internal/dmr DSLs checks
# (DSL/Ruuter.private/global-classifier/POST/internal/dmr/.guard). Each DSL allowlists it, or Ruuter
# would drop it before the guard runs.
SERVICE_TOKEN_HEADER = "x-dmr-service-token"


class DbClient:
    """Database access through Ruuter: each path is a DSL under {RUUTER_PRIVATE}/internal/dmr that runs one
    Resql query and returns its rows. Every call carries the service token, which the DSLs' guard
    requires. The DSLs pass every field to Resql and list them all in the allowlist, which Ruuter
    treats as required, so no field may be None: send "" for "no value"."""

    def __init__(
        self,
        base_url: str,
        timeout: float,
        service_token: str,
        session: requests.Session | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.headers = {**JSON_HEADERS, SERVICE_TOKEN_HEADER: service_token}
        self.session = session or new_session()

    def call(self, path: str, params: dict) -> list[dict]:
        """POSTs to {base_url}/{path} and returns the rows (camelCase keys).
        Anything but a list of rows raises DbError, never "no rows": callers read no rows as
        "duplicate" or "already closed", so a wrong body taken as empty would silently drop a
        message or its result.
        """
        try:
            response = self.session.post(
                f"{self.base_url}/{path}",
                json=params,
                headers=self.headers,
                timeout=self.timeout,
            )
        except requests.Timeout as error:
            raise DbError(f"database call {path} timed out") from error
        except requests.RequestException as error:
            raise DbError(
                f"database call {path} unreachable: {type(error).__name__}"
            ) from error
        if response.status_code not in (200, 201):
            raise DbError(f"database call {path} returned HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError as error:
            raise DbError(
                f"database call {path} returned a body that is not JSON"
            ) from error
        # Ruuter wraps a DSL's return value as {"response": ...}; no rows is {"response": []}
        rows = body.get("response") if isinstance(body, dict) else body
        if not isinstance(rows, list):
            raise DbError(
                f"database call {path} returned an unexpected body: "
                f"{type(rows).__name__} instead of a list of rows"
            )
        return rows


@dataclass
class ClassifyResult:
    ok: bool
    top: dict | None = None
    full: Any = None
    reason: str = ""


def top_from_classify(body: Any) -> tuple[dict | None, Any]:
    """Returns (top result, full result) from a /chats/classify body.
    Ruuter wraps a DSL's return value as {"response": ...}; a bare list is accepted too.
    The result is a list per input text, each a list of {agency_id, agency_name, confidence}.
    """
    if isinstance(body, dict) and "response" in body:
        body = body["response"]
    if (
        isinstance(body, list)
        and body
        and isinstance(body[0], list)
        and body[0]
        and isinstance(body[0][0], dict)
    ):
        return body[0][0], body
    return None, body


class ClassifyClient:
    def __init__(
        self, url: str, timeout: float, session: requests.Session | None = None
    ):
        self.url = url
        self.timeout = timeout
        self.session = session or new_session()

    def classify(self, chat_id: str, message: str, url: str) -> ClassifyResult:
        try:
            response = self.session.post(
                self.url,
                json={"chatId": chat_id, "message": message, "url": url},
                headers=JSON_HEADERS,
                timeout=self.timeout,
            )
        except requests.Timeout:
            return ClassifyResult(ok=False, reason="classify timed out")
        except requests.RequestException as error:
            return ClassifyResult(
                ok=False, reason=f"classify unreachable: {type(error).__name__}"
            )
        if response.status_code != 200:
            return ClassifyResult(
                ok=False, reason=f"classify returned HTTP {response.status_code}"
            )
        try:
            body = response.json()
        except ValueError:
            return ClassifyResult(
                ok=False, reason="classify returned a body that is not JSON"
            )
        top, full = top_from_classify(body)
        if top is None:
            return ClassifyResult(
                ok=False, reason="classify returned an unexpected body"
            )
        return ClassifyResult(ok=True, top=top, full=full)


class DmrAgentClient:
    def __init__(
        self, send_url: str, timeout: float, session: requests.Session | None = None
    ):
        self.send_url = send_url
        self.timeout = timeout
        self.session = session or new_session()

    def send(self, envelope: dict) -> tuple[bool, str, bool]:
        """POSTs to the agent's /v1/messages. Returns (ok, reason, retryable).
        2xx means the DMR server has queued the message. Timeouts, connection errors, 408, 429
        and 5xx are retryable (the agent or the DMR server may be down for a while). Other 4xx
        are validation failures: sending the same body again can't succeed.
        """
        try:
            response = self.session.post(
                self.send_url, json=envelope, headers=JSON_HEADERS, timeout=self.timeout
            )
        except requests.Timeout:
            return False, "GC DMR agent timed out", True
        except requests.RequestException as error:
            return False, f"GC DMR agent unreachable: {type(error).__name__}", True
        status = response.status_code
        if 200 <= status < 300:
            return True, "", False
        retryable = status >= 500 or status in (408, 429)
        # The agent's error body is a validation or delivery message, never the payload
        return False, f"HTTP {status}: {response.text[:200]}", retryable
