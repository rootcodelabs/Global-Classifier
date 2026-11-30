"""Make dmr_incoming_service importable as a package, and provide the processor with fake clients."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

# src/ makes `dmr_incoming_service` importable, and this test dir makes `dmr_test_helpers`
# importable as a top-level module
TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parents[1]
REPO_DIR = SRC_DIR.parent
for path in (SRC_DIR, TESTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from dmr_test_helpers import constants_with  # noqa: E402

# settings.py reads constants.ini, which lives at /app in the container. The repo's copy leaves the
# service token empty, so the tests use a copy with a test token.
if "CONSTANTS_FILE" not in os.environ:
    _path = Path(tempfile.mkdtemp(prefix="dmr-tests-")) / "constants.ini"
    _path.write_text(constants_with(), encoding="utf-8")
    os.environ["CONSTANTS_FILE"] = str(_path)

from dmr_incoming_service.processor import Processor  # noqa: E402
from dmr_test_helpers import GC_ID, FakeAgent, FakeClassifier, FakeDb  # noqa: E402


@pytest.fixture
def db():
    return FakeDb()


@pytest.fixture
def classifier():
    return FakeClassifier()


@pytest.fixture
def agent():
    return FakeAgent()


@pytest.fixture
def sleeps():
    """The backoff delays the processor waited, instead of really sleeping."""
    return []


@pytest.fixture
def processor(db, classifier, agent, sleeps):
    return Processor(
        db,
        classifier,
        agent,
        gc_agent_id=GC_ID,
        stale_after_seconds=300,
        send_attempts=3,
        retry_delay_seconds=1.0,
        resend_after_seconds=120,
        max_response_attempts=5,
        sleep=sleeps.append,
    )
