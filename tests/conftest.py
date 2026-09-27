"""Test fixtures.

The database path is set before `aurora` is imported anywhere, so a test run
can never touch the real agent_memory.db — AURORA_TEST_DB is the one variable
that outranks .env, which exists precisely for this.
"""

from __future__ import annotations

import os
import tempfile

os.environ["AURORA_TEST_DB"] = os.path.join(tempfile.mkdtemp(prefix="aurora-test-"), "test.db")
# The planner talks to a provider. Tests that exercise it script the model
# instead (tests/test_planner.py), so it is off by default and the suite
# stays offline and fast.
os.environ["AURORA_PLANNER"] = "0"

import pytest                                    # noqa: E402
from fastapi.testclient import TestClient        # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    """The tables, once, for tests that call the agent directly."""
    from aurora.db import init_db
    init_db()


@pytest.fixture(scope="session")
def client():
    """A client with the lifespan run, so the schema exists."""
    from aurora.app import app
    with TestClient(app) as c:
        yield c
