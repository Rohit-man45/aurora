"""The self-check: a grounded reply is checked against its evidence, and a
claim the evidence does not back up is corrected out loud."""

from __future__ import annotations

import time

import pytest

from aurora import agent, critic

SOURCES = [{"title": "labs.pdf", "snippet": "Vitamin D 18 ng/mL", "via": "library"}]
REPLY = "Your vitamin D is 42, which is healthy."
WRONG = {"ok": False, "problems": ["42 is not in the report; it says 18"],
         "correction": "One correction: your report says 18, which is low."}


@pytest.fixture
def grounded_turn(monkeypatch):
    """A turn whose library search finds SOURCES and whose model says REPLY."""
    monkeypatch.setattr(critic, "ENABLED", True)
    monkeypatch.setattr(agent, "library_search", lambda text: list(SOURCES))
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": REPLY, "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["test:model"])
    monkeypatch.setattr(agent, "stream_model", lambda *a, **k: iter([(REPLY, None)]))
    return agent.perceive({"text": "what does my blood report say about vitamin d",
                           "session_id": "t-critic"})


# ── the verdict ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ('{"ok": true}', {"ok": True, "problems": []}),
    ('{"ok": false, "problems": ["x"], "correction": "One correction: y."}',
     {"ok": False, "problems": ["x"], "correction": "One correction: y."}),
    ('{"ok": false, "problems": ["x"]}', None),           # a complaint with no fix
    ("not json at all", None),
    (None, None),                                         # no model answered
])
def test_the_verdict_is_parsed_strictly(monkeypatch, raw, expected):
    monkeypatch.setattr(critic, "generate_json", lambda *a, **k: raw)
    assert critic.check_reply(REPLY, SOURCES, []) == expected


def test_the_evidence_includes_sources_and_tool_results():
    text = critic.evidence_text(SOURCES, [{"tool": "make_meme", "result": {"ok": False}}])
    assert "Vitamin D 18" in text and 'TOOL make_meme: {"ok": false}' in text


# ── in the loop ───────────────────────────────────────────────────────────

def test_a_wrong_claim_is_corrected(grounded_turn, monkeypatch):
    monkeypatch.setattr(critic, "check_reply", lambda *a: WRONG)
    out = agent.respond(grounded_turn)
    assert out["reply"] == REPLY + "\n\n" + WRONG["correction"]
    assert out["checked"]["ok"] is False
    check = [s for s in out["trace"]["steps"] if s["phase"] == "check"][0]
    assert check["problems"] == WRONG["problems"]


def test_a_streamed_correction_is_said_after_the_reply(grounded_turn, monkeypatch):
    monkeypatch.setattr(critic, "check_reply", lambda *a: WRONG)
    events = list(agent.stream(grounded_turn))
    deltas = [p["t"] for e, p in events if e == "delta"]
    assert deltas == [REPLY, "\n\n" + WRONG["correction"]]
    assert dict(events)["done"]["reply"].endswith(WRONG["correction"])


def test_a_supported_reply_is_left_alone(grounded_turn, monkeypatch):
    monkeypatch.setattr(critic, "check_reply", lambda *a: {"ok": True, "problems": []})
    out = agent.respond(grounded_turn)
    assert out["reply"] == REPLY and out["checked"]["ok"] is True


def test_nothing_to_check_against_means_no_check(monkeypatch):
    monkeypatch.setattr(critic, "ENABLED", True)
    monkeypatch.setattr(critic, "check_reply", lambda *a: pytest.fail("should not run"))
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Paris.", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    out = agent.respond(agent.perceive({"text": "what is the capital of france",
                                        "session_id": "t-critic-none"}))
    assert out["reply"] == "Paris." and out["checked"] is None


def test_a_slow_check_never_holds_the_reply(grounded_turn, monkeypatch):
    monkeypatch.setattr(critic, "CHECK_SECONDS", 0.2)
    monkeypatch.setattr(critic, "check_reply", lambda *a: time.sleep(2) or WRONG)
    started = time.perf_counter()
    out = agent.respond(grounded_turn)
    assert time.perf_counter() - started < 1.5
    assert out["reply"] == REPLY and out["checked"] is None
