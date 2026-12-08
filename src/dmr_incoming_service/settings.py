"""Service URLs from constants.ini (shared with Ruuter) and tuning from environment variables."""

import configparser
import os
import re

from dmr_incoming_service.processor import is_uuid


# The constants.ini keys this service reads. Their values live only in constants.ini; the repo
# leaves both empty, and each environment sets them.
GC_AGENT_ID_KEY = "GLOBAL_CLASSIFIER_DMR_AGENT_ID"
SERVICE_TOKEN_KEY = "GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN"

# The guard has no rate limit, so a short token could be guessed. 32 characters is the floor;
# `openssl rand -hex 32` gives 64.
SERVICE_TOKEN_MIN_LENGTH = 32
# Ruuter pastes the token into the guard's expression inside '...' quotes. A quote, backslash,
# $, { or } in it would break the expression or change what it checks, so only these are allowed.
_SERVICE_TOKEN_CHARS = re.compile(r"[A-Za-z0-9_-]+")


def parse_gc_agent_id(value: str) -> str:
    """GLOBAL_CLASSIFIER_DMR_AGENT_ID, checked. Empty is allowed (the repo default; app.py warns at
    startup). Anything else must be a UUID: a typo or a copied placeholder would switch the loop
    guard off just as quietly, while it looks set, so it stops the service.
    """
    value = (value or "").strip()
    if value and not is_uuid(value):
        raise RuntimeError(
            f"{GC_AGENT_ID_KEY} in constants.ini is not a UUID. Set it to the GC's CentOps "
            "clientId, or leave it empty."
        )
    return value


def parse_service_token(value: str) -> str:
    """GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN, checked. The guard of the internal/dmr DSLs rejects every call
    without it, so with an empty value every insert would fail and DMR would redeliver forever:
    stop the service instead. The repo leaves it empty, so every stack must set it.

    A token that is too short, or has characters that break the guard's expression, also stops
    the service. The errors never include the value: it would end up in the container log.
    """
    value = (value or "").strip()
    if not value:
        raise RuntimeError(
            f"{SERVICE_TOKEN_KEY} in constants.ini is empty. Set it to the same "
            "secret Ruuter private reads; the internal/dmr DSLs' guard rejects calls without it."
        )
    if not _SERVICE_TOKEN_CHARS.fullmatch(value):
        raise RuntimeError(
            f"{SERVICE_TOKEN_KEY} in constants.ini has characters other than letters, digits, "
            "'-' and '_'. Ruuter pastes it into the guard's expression, where others can break "
            "it. Generate one with: openssl rand -hex 32"
        )
    if len(value) < SERVICE_TOKEN_MIN_LENGTH:
        raise RuntimeError(
            f"{SERVICE_TOKEN_KEY} in constants.ini is shorter than {SERVICE_TOKEN_MIN_LENGTH} "
            "characters, short enough to guess. Generate one with: openssl rand -hex 32"
        )
    return value


def queue_wait_limit(stale_after_seconds: float, record_within_seconds: float):
    """The longest a message may wait in the queue and still be classified: the stale limit minus
    the time a job needs to record its result. None (no limit) when that isn't positive: every
    message would count as waited too long and none would be classified. app.py warns then.
    """
    limit = stale_after_seconds - record_within_seconds
    return limit if limit > 0 else None


_CONSTANTS_FILE = os.environ.get("CONSTANTS_FILE", "/app/constants.ini")
_config = configparser.ConfigParser(interpolation=None)
_config.optionxform = str  # keep key case
if not _config.read(_CONSTANTS_FILE):
    raise RuntimeError(f"Constants file not found: {_CONSTANTS_FILE}")
_dsl = _config["DSL"]

_RUUTER_PUBLIC = _dsl["GLOBAL_CLASSIFIER_RUUTER_PUBLIC"].rstrip("/")
_RUUTER_PRIVATE = _dsl["GLOBAL_CLASSIFIER_RUUTER_PRIVATE"].rstrip("/")
# Database access goes through Ruuter private's service-to-service folder:
# DSL/Ruuter.private/global-classifier/POST/internal/dmr/
DB_URL = f"{_RUUTER_PRIVATE}/internal/dmr"
# Sent on every database call; the DSLs' .guard compares it with the same constants.ini key
SERVICE_TOKEN = parse_service_token(_dsl.get(SERVICE_TOKEN_KEY, ""))
CLASSIFY_URL = f"{_RUUTER_PUBLIC}/chats/classify"
DMR_AGENT_SEND_URL = f"{_dsl['GLOBAL_CLASSIFIER_DMR_AGENT'].rstrip('/')}/v1/messages"
# The GC's own DMR agent ID (its CentOps clientId), used by the loop guard
GC_AGENT_ID = parse_gc_agent_id(_dsl[GC_AGENT_ID_KEY])


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value else default


# Per database call (Ruuter, then Resql). Longer than DMR's 2 s ack timeout on purpose: a slow
# insert that succeeds is still processed, and DMR's redelivery hits the dedupe. A shorter
# timeout could leave the row RECEIVED.
DB_TIMEOUT = _env_float("DMR_DB_TIMEOUT", 5.0)
CLASSIFY_TIMEOUT = _env_float("DMR_CLASSIFY_TIMEOUT", 30.0)
AGENT_TIMEOUT = _env_float("DMR_AGENT_TIMEOUT", 10.0)
STALE_AFTER_SECONDS = int(_env_float("DMR_STALE_AFTER_SECONDS", 300))
SWEEP_INTERVAL_SECONDS = _env_float("DMR_SWEEP_INTERVAL_SECONDS", 60.0)

# Sending the result: tries in a row on a transient failure, with backoff (delay, 2x delay, ...)
AGENT_SEND_ATTEMPTS = max(1, int(_env_float("DMR_AGENT_SEND_ATTEMPTS", 3)))
AGENT_RETRY_DELAY_SECONDS = _env_float("DMR_AGENT_RETRY_DELAY_SECONDS", 1.0)
# A result that is still unsent this long after the last try is sent again by the sweeper.
# Must be longer than one round of tries (AGENT_SEND_ATTEMPTS x DMR_AGENT_TIMEOUT plus backoff).
RESEND_AFTER_SECONDS = int(_env_float("DMR_RESEND_AFTER_SECONDS", 120))
# Rounds of tries (the first send plus the sweeper's resends) before the result is FAILED for good
RESPONSE_MAX_ATTEMPTS = max(1, int(_env_float("DMR_RESPONSE_MAX_ATTEMPTS", 5)))
# Threads that classify and answer accepted messages. A pool of their own, so slow classifications
# never take the threads the ack needs (DMR waits at most 2 s). Also the most classify calls in flight.
PROCESS_WORKERS = max(1, int(_env_float("DMR_PROCESS_WORKERS", 8)))
# Messages waiting or in progress in that pool at which a backlog WARNING is logged
QUEUE_WARN_AT = max(1, int(_env_float("DMR_QUEUE_WARN_AT", PROCESS_WORKERS * 10)))
# How long a job takes, at most by its timeouts, from start to recording its result
# (sender lookup, classify, record)
RECORD_WITHIN_SECONDS = 2 * DB_TIMEOUT + CLASSIFY_TIMEOUT
# A message that waited longer than this in the pool's queue is answered 'failed' without being
# classified: the sweeper would likely close its row before the result is recorded. None: no
# limit. Not an env variable: it follows from the values above.
MAX_QUEUE_WAIT_SECONDS = queue_wait_limit(STALE_AFTER_SECONDS, RECORD_WITHIN_SECONDS)

# Threads that may use an HTTP session at once: the ack's (Starlette's run_in_threadpool, which
# uses anyio's default limit of 40), the process workers, and the sweeper. Each session keeps up
# to this many connections per host, so none is opened and thrown away for lack of room.
ACK_THREADS = 40
HTTP_POOL_MAXSIZE = ACK_THREADS + PROCESS_WORKERS + 1
