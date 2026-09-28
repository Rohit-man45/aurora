"""The HTTP surface: every router mounted, every read-only endpoint healthy.

No model calls and no network — these are the checks that catch a broken
import or a route that quietly stopped being registered.
"""

from __future__ import annotations

import base64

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


# ── typed request bodies ──────────────────────────────────────────────────
# FastAPI checks each body against its Pydantic model before the endpoint
# runs; these pin down that the models are wired to the right routes.

def test_a_file_turn_goes_to_the_upload_endpoint(client, monkeypatch):
    from aurora import agent
    seen = {}

    def fake_generate(messages, model, **kw):
        seen["prompt"] = str(messages[-1]["content"])
        return {"text": "It says to buy milk.", "model_used": "test:model", "latency_ms": 1,
                "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2}

    monkeypatch.setattr(agent, "generate", fake_generate)
    r = client.post("/api/chat/upload", data={"text": "what does it say?", "session_id": "api-upload"},
                    files={"file": ("notes.txt", b"Buy milk. Call mum.", "text/plain")})
    assert r.status_code == 200
    assert r.json()["reply"] == "It says to buy milk."
    assert r.json()["document"]["name"] == "notes.txt"
    assert "Buy milk. Call mum." in seen["prompt"]          # the file reached the model


def test_the_upload_endpoint_needs_a_file(client):
    assert client.post("/api/chat/upload", data={"text": "hi"}).status_code == 422


def test_vision_rejects_an_unknown_mode(client):
    r = client.post("/api/vision", json={"image_base64": "aGk=", "mode": "dance"})
    assert r.status_code == 422


def test_locate_needs_a_target(client):
    image = base64.b64encode(b"\xff" * 600).decode()
    r = client.post("/api/vision", json={"image_base64": image, "mode": "locate"})
    assert r.status_code == 400 and "target" in r.json()["detail"]


def test_a_reminder_round_trip(client):
    made = client.post("/api/reminders", json={"subject": "stretch",
                                               "due_at": "2099-01-01 09:00:00"}).json()
    assert made["subject"] == "stretch" and made["when"]
    listed = client.get("/api/reminders").json()["reminders"]
    assert made["id"] in [r["id"] for r in listed]
    assert client.post(f"/api/reminders/{made['id']}/done").json()["status"] == "done"


def test_missing_fields_are_422_and_empty_ones_400(client):
    assert client.post("/api/reminders", json={"subject": "x"}).status_code == 422
    assert client.post("/api/memory", json={"text": "  "}).status_code == 400
    assert client.post("/api/summary", json={"session_id": " "}).status_code == 400
    assert client.post("/api/media/gif", json={"frames": ["a"]}).status_code == 400


def test_every_file_the_page_loads_is_served(client):
    """The page is plain HTML with its scripts and styles beside it; a
    renamed or deleted file would otherwise only show up in a browser."""
    import re
    page = client.get("/").text
    assets = re.findall(r'<script src="([^"]+)"', page) + re.findall(r'<link rel="stylesheet" href="([^"]+)"', page)
    assert "/js/main.js" in assets and "/tailwind.css" in assets
    for path in assets:
        assert client.get(path).status_code == 200, path
    assert "cdn.tailwindcss.com" not in page          # nothing is fetched from elsewhere at load
