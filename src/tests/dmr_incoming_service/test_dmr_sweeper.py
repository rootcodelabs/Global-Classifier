"""Processor.sweep_stale: messages acked but never processed get a 'failed' result and an alert log."""

import json
import logging

from dmr_incoming_service.clients import DbError
from dmr_test_helpers import (
    AGENCY_A,
    CHAT_CREATED,
    CHAT_ID,
    POLICE,
    RESPONSE_ID,
    new_id,
)


def stale_row(**overrides):
    row = {
        "messageId": new_id(),
        "responseMessageId": RESPONSE_ID,
        "senderId": AGENCY_A,
        "chatId": CHAT_ID,
        "chatCreatedAt": CHAT_CREATED,
        "messageType": "CHAT_MESSAGE",  # rows hold the dmr_message_type enum value
    }
    row.update(overrides)
    return row


def test_stale_rows_get_a_failed_result_and_an_error_log(processor, db, agent, caplog):
    row = stale_row()
    db.answers["messages/stale"] = [row]

    with caplog.at_level(logging.ERROR, logger="dmr_incoming_service"):
        assert processor.sweep_stale() == 1

    assert db.last("messages/stale") == {"olderThanSeconds": 300}
    assert len(agent.sent) == 1
    sent = agent.sent[0]
    assert sent["recipientId"] == AGENCY_A
    content = json.loads(sent["payload"]["messages"][0]["content"])
    assert content["status"] == "failed"
    assert content["requestMessageId"] == row["messageId"]
    assert db.last("messages/response-status")["responseStatus"] == "SENT"
    assert f"stale DMR message {row['messageId']}" in caplog.text


def test_stale_row_without_a_usable_chat_is_skipped(processor, db, agent):
    db.answers["messages/stale"] = [stale_row(chatId=None)]

    processor.sweep_stale()

    assert agent.sent == []
    assert db.last("messages/response-status")["responseStatus"] == "SKIPPED"


def test_no_stale_rows_does_nothing(processor, db, agent):
    assert processor.sweep_stale() == 0
    assert agent.sent == []


def test_sweeper_survives_resql_errors(processor, db, agent):
    db.answers["messages/stale"] = DbError("down")

    assert processor.sweep_stale() == 0


def test_stale_row_send_failure_is_tried_once_and_left_pending(
    processor, db, agent, sleeps
):
    db.answers["messages/stale"] = [stale_row()]
    agent.answer = (False, "GC DMR agent timed out", True)

    processor.sweep_stale()

    assert len(agent.sent) == 1 and sleeps == []  # the sweeper itself is the retry loop
    assert db.last("messages/response-status")["responseStatus"] == "PENDING"


# ---- results never delivered


def unanswered_row(**overrides):
    row = stale_row(
        resultStatus="CLASSIFIED",
        topAgencyId=POLICE,
        topAgencyName="Police",
        topConfidence=0.93,
        responseAttempts=1,
    )
    row.update(overrides)
    return row


def test_unanswered_classified_result_is_sent_again_unchanged(processor, db, agent):
    row = unanswered_row()
    db.answers["messages/unanswered"] = [row]

    assert processor.sweep_unanswered() == 1

    assert db.last("messages/unanswered") == {"olderThanSeconds": 120}
    sent = agent.sent[0]
    assert sent["id"] == RESPONSE_ID  # same envelope id as the first try
    assert sent["recipientId"] == AGENCY_A
    assert json.loads(sent["payload"]["messages"][0]["content"]) == {
        "requestMessageId": row["messageId"],
        "status": "classified",
        "agencyId": POLICE,
        "agencyName": "Police",
        "confidence": 0.93,
    }
    assert db.last("messages/response-status")["responseStatus"] == "SENT"


def test_unanswered_failed_result_is_sent_as_failed(processor, db, agent):
    db.answers["messages/unanswered"] = [
        unanswered_row(resultStatus="FAILED", topAgencyId=None, topAgencyName=None)
    ]

    processor.sweep_unanswered()

    content = json.loads(agent.sent[0]["payload"]["messages"][0]["content"])
    assert content["status"] == "failed" and content["agencyId"] == ""


def test_resent_result_carries_the_envelope_type_not_the_stored_value(
    processor, db, agent
):
    db.answers["messages/unanswered"] = [unanswered_row()]

    processor.sweep_unanswered()

    assert agent.sent[0]["type"] == "ChatMessage"


def test_row_with_an_unknown_message_type_is_not_answered(processor, db, agent):
    # Only stored enum values map back; the envelope spelling is not a stored value
    db.answers["messages/stale"] = [stale_row(messageType="ChatMessage")]

    processor.sweep_stale()

    assert agent.sent == []
    assert db.last("messages/response-status")["responseStatus"] == "SKIPPED"


def test_unanswered_resend_failure_stays_pending_until_the_last_round(
    processor, db, agent, sleeps
):
    agent.answer = (False, "HTTP 503: down", True)
    db.answers["messages/unanswered"] = [unanswered_row(responseAttempts=2)]
    processor.sweep_unanswered()
    assert len(agent.sent) == 1 and sleeps == []
    assert db.last("messages/response-status")["responseStatus"] == "PENDING"

    db.answers["messages/unanswered"] = [unanswered_row(responseAttempts=4)]
    processor.sweep_unanswered()
    assert db.last("messages/response-status")["responseStatus"] == "FAILED"


def test_unanswered_row_still_being_processed_is_left_alone(processor, db, agent):
    row = unanswered_row()
    processor._claim(row["messageId"])
    db.answers["messages/unanswered"] = [row]

    assert processor.sweep_unanswered() == 0
    assert agent.sent == []
    assert db.params("messages/response-status") == []


def test_unanswered_row_without_a_usable_chat_is_skipped(processor, db, agent):
    db.answers["messages/unanswered"] = [unanswered_row(chatId=None)]

    processor.sweep_unanswered()

    assert agent.sent == []
    assert db.last("messages/response-status")["responseStatus"] == "SKIPPED"


def test_unanswered_sweep_survives_resql_errors(processor, db):
    db.answers["messages/unanswered"] = DbError("down")

    assert processor.sweep_unanswered() == 0


def test_sweep_runs_both_passes(processor, db):
    processor.sweep()

    queries = [query for query, _ in db.calls]
    assert queries == [
        "messages/stale",
        "messages/unanswered",
    ]


def test_one_failing_row_does_not_stop_the_others(processor, db, agent):
    rows = [stale_row(), stale_row()]
    db.answers["messages/stale"] = rows
    calls = {"n": 0}

    def flaky(params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise DbError("db timed out")
        return [{"messageId": params["messageId"]}]

    db.answers["messages/response-status"] = flaky

    assert processor.sweep_stale() == 2
    assert len(agent.sent) == 2
