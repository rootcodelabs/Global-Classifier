"""HTTP clients: failures come back with readable reasons, never with request bodies."""

from unittest.mock import MagicMock

import pytest
import requests

from dmr_incoming_service.clients import (
    ClassifyClient,
    DbClient,
    DbError,
    DmrAgentClient,
)


def response(status, body=None, text=""):
    mock = MagicMock(
        status_code=status, text=text, content=b"x" if body is not None else b""
    )
    mock.json.return_value = body
    return mock


def session(answer):
    mock = MagicMock()
    if isinstance(answer, Exception):
        mock.post.side_effect = answer
    else:
        mock.post.return_value = answer
    return mock


RUUTER_DMR = "http://ruuter-private:8088/global-classifier/internal/dmr"
TOKEN = "test-service-token"


def db(answer):
    return DbClient(RUUTER_DMR, 5, TOKEN, session(answer))


def test_db_returns_the_rows_ruuter_wraps_and_posts_to_the_dsl_url():
    s = session(response(200, {"response": [{"id": 1}]}))
    client = DbClient(RUUTER_DMR + "/", 5, TOKEN, s)

    assert client.call("agencies/get", {"agencyId": "a"}) == [{"id": 1}]
    assert s.post.call_args.args[0] == RUUTER_DMR + "/agencies/get"
    assert s.post.call_args.kwargs["json"] == {"agencyId": "a"}
    assert s.post.call_args.kwargs["timeout"] == 5


def test_db_sends_the_service_token_the_guard_checks():
    s = session(response(200, {"response": []}))
    DbClient(RUUTER_DMR, 5, TOKEN, s).call("messages/get", {"messageId": "x"})

    headers = s.post.call_args.kwargs["headers"]
    assert headers["x-dmr-service-token"] == TOKEN
    assert headers["Content-Type"] == "application/json"


def test_db_accepts_a_bare_list():
    assert db(response(200, [{"id": 1}])).call("q", {}) == [{"id": 1}]


def test_db_no_rows():
    assert db(response(200, {"response": []})).call("q", {}) == []


def test_db_errors_raise_db_error():
    # The DSLs answer 500 when Resql fails, and an allowlist failure is a 500 with an empty body.
    # The guard answers 401 when the token is missing or wrong.
    for answer in (
        requests.Timeout(),
        requests.ConnectionError(),
        response(500, {"response": "Could not record the DMR message"}),
        response(500),
        response(401, {"response": "unauthorized"}),
        response(404, {"response": "not found"}),
    ):
        with pytest.raises(DbError):
            db(answer).call("q", {})


def test_db_unexpected_200_body_is_an_error_not_no_rows():
    # No rows means "duplicate" to accept() and "the sweeper closed it" to _record(), so a body
    # that isn't a list of rows must fail loudly instead of silently dropping a message
    for body in (
        None,  # empty body
        {"response": None},
        {"response": "unauthorized"},
        {"response": {"messageId": "x"}},
        {"other": []},
        "rows",
    ):
        with pytest.raises(DbError, match="unexpected body"):
            db(response(200, body)).call("messages/update", {})


def test_db_body_that_is_not_json_is_an_error():
    answer = response(200, {})
    answer.json.side_effect = ValueError("no JSON")
    with pytest.raises(DbError, match="not JSON"):
        db(answer).call("q", {})


def test_classify_success_and_failures():
    rows = [[{"agency_id": "p", "agency_name": "Police", "confidence": 0.9}]]
    ok = ClassifyClient(
        "http://c", 30, session(response(200, {"response": rows}))
    ).classify("chat", "q", "")
    assert ok.ok and ok.top["agency_id"] == "p"

    cases = [
        (response(503, "No production model"), "classify returned HTTP 503"),
        (requests.Timeout(), "classify timed out"),
        (requests.ConnectionError(), "classify unreachable: ConnectionError"),
        (response(200, {"response": []}), "classify returned an unexpected body"),
    ]
    for answer, reason in cases:
        result = ClassifyClient("http://c", 30, session(answer)).classify(
            "chat", "q", ""
        )
        assert not result.ok
        assert result.reason == reason


def test_agent_send_reasons():
    def send(answer):
        return DmrAgentClient("http://a", 10, session(answer)).send({})

    assert send(response(200)) == (True, "", False)
    assert send(response(400, {}, "x" * 500)) == (
        False,
        "HTTP 400: " + "x" * 200,
        False,
    )
    assert send(requests.ConnectionError()) == (
        False,
        "GC DMR agent unreachable: ConnectionError",
        True,
    )
    assert send(requests.Timeout()) == (False, "GC DMR agent timed out", True)


def test_agent_send_only_transient_failures_are_retryable():
    for status, retryable in (
        (500, True),
        (502, True),
        (503, True),
        (408, True),
        (429, True),
        (400, False),
        (401, False),
        (404, False),
    ):
        _, _, got = DmrAgentClient("http://a", 10, session(response(status))).send({})
        assert got is retryable, status
