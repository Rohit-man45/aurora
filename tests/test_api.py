"""The HTTP surface: every router mounted, every read-only endpoint healthy.

No model calls and no network — these are the checks that catch a broken
import or a route that quietly stopped being registered.
"""

from __future__ import annotations

import pytest

READ_ONLY = [
    "/api/health", "/api/models", "/api/experts", "/api/skills", "/api/trace",
    "/api/standing", "/api/reminders", "/api/library", "/api/memory",
    "/api/learning", "/api/rules", "/api/sessions", "/api/history",
]


@pytest.mark.parametrize("path", READ_ONLY)
def test_read_only_endpoints(client, path):
    assert client.get(path).status_code == 200


def test_health_reports_the_engine(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["model"] and body["tts_engine"]


def test_every_router_is_mounted(client):
    """One assertion that fails loudly if a router stops being included."""
    paths = {r["path"] for r in client.get("/openapi.json").json()["paths"].items()
             for r in [{"path": r[0]}]}
    for expected in ("/api/chat", "/api/chat/stream", "/api/vision",
                     "/api/view/music", "/api/memory", "/api/health"):
        assert expected in paths


def test_the_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>Aurora" in r.text


def test_chat_rejects_an_empty_turn(client):
    assert client.post("/api/chat", json={"text": ""}).status_code == 400


def test_a_skill_turn_needs_no_model(client):
    """End to end through HTTP, still without spending a token."""
    r = client.post("/api/chat/stream",
                    json={"text": "remind me to call mum tomorrow at 10",
                          "session_id": "api-rem"})
    assert r.status_code == 200
    events = [l for l in r.text.splitlines() if l.startswith("event:")]
    assert events == ["event: start", "event: delta", "event: done"]
    assert "I will remind you" in r.text
