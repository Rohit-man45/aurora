"""Test fixtures.

The database path is set before `aurora` is imported anywhere, so a test run
can never touch the real agent_memory.db — AURORA_TEST_DB is the one variable
that outranks .env, which exists precisely for this.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="aurora-test-")
os.environ["AURORA_TEST_DB"] = os.path.join(_TEST_TMP_DIR, "test.db")


def _cleanup_test_tmp() -> None:
    try:
        from aurora.db import core
        core._conn.close()
    except Exception:
        pass
    shutil.rmtree(_TEST_TMP_DIR, ignore_errors=True)


atexit.register(_cleanup_test_tmp)
# The planner talks to a provider. Tests that exercise it script the model
# instead (tests/test_planner.py), so it is off by default and the suite
# stays offline and fast.
os.environ["AURORA_PLANNER"] = "0"
# The self-check asks a model, and the scheduler would run goals on its own
# clock; tests that are about them switch them on and script the model.
os.environ["AURORA_CHECK"] = "0"
os.environ["AURORA_SCHEDULER"] = "0"

import pytest                                    # noqa: E402
from fastapi.testclient import TestClient        # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    """The tables, once, for tests that call the agent directly."""
    from aurora.db import init_db
    init_db()


@pytest.fixture(autouse=True)
def no_background_mining(monkeypatch):
    """After a reply, the agent mines the conversation for memories and
    standing advice in background threads, and both ask a model. No test
    here is about mining, so it is switched off to keep the suite offline."""
    from aurora import agent
    monkeypatch.setattr(agent, "mine_memories_async", lambda *a, **k: None)
    monkeypatch.setattr(agent, "mine_standing_async", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def no_model_listing(monkeypatch):
    """/api/health and /api/models ask Gemini which models the key has; with a
    real key in .env that is a network call. Tests use the built-in catalogue."""
    from aurora import llm
    from aurora.api import system
    from aurora.skills import vision
    for module in (llm, system, vision):
        monkeypatch.setattr(module, "list_models", lambda force=False: [])


@pytest.fixture(autouse=True)
def clean_model_health():
    """Never let a cooldown/exhausted mark from one test poison another."""
    from aurora import llm
    llm.reset_model_health()
    yield
    llm.reset_model_health()


@pytest.fixture(scope="session")
def client():
    """A client with the lifespan run, so the schema exists."""
    from aurora.app import app
    with TestClient(app) as c:
        yield c
