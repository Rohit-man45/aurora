"""The loop itself.

The valuable assertion here is the negative one: a reminder and a "play X"
must complete without a model call. That is the difference between an agent
that plans and one that just forwards everything to an LLM.
"""

from __future__ import annotations

import json

from aurora import agent


def phases(trace):
    return [s["phase"] for s in trace["steps"]]


def test_perceive_normalises_a_body():
    turn = agent.perceive({"text": "  hello  ", "expert": "health",
                           "auto_route": "false", "model": 5})
    assert turn.text == "hello"
    assert turn.expert_req == "health"
    assert turn.auto_route is False
    assert turn.model_req is None            # a non-string model is ignored
    assert turn.session_id                   # one is minted when absent


def test_a_reminder_never_reaches_a_model(monkeypatch):
    called = []
    monkeypatch.setattr(agent, "generate", lambda *a, **k: called.append(1))
    monkeypatch.setattr(agent, "stream_model", lambda *a, **k: called.append(1))

    out = agent.respond(agent.perceive(
        {"text": "remind me to take my medicine tonight at 9", "session_id": "t-rem"}))

    assert called == []
    assert out["model"] == "local"
    assert out["reminder"]["subject"] == "take your medicine"
    assert phases(out["trace"]) == ["perceive", "shortcut"]
    assert out["trace"]["steps"][-1]["model_calls"] == 0


def test_an_unknown_turn_falls_through_to_the_model(monkeypatch):
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Sure.", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})

    out = agent.respond(agent.perceive(
        {"text": "what is the capital of france", "session_id": "t-model"}))

    assert out["model"] == "test:model"
    assert phases(out["trace"]) == ["perceive", "route", "retrieve", "compose",
                                    "act", "learn"]


def test_the_stream_emits_start_delta_done(monkeypatch):
    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["test:model"])
    monkeypatch.setattr(agent, "stream_model",
                        lambda *a, **k: iter([("Hello ", None), ("there.", None)]))

    events = list(agent.stream(agent.perceive(
        {"text": "say hello", "session_id": "t-stream"})))

    assert [e for e, _ in events] == ["start", "delta", "delta", "done"]
    assert events[-1][1]["reply"] == "Hello there."
    assert events[-1][1]["trace"]["steps"][-2]["model"] == "test:model"


def test_a_failed_model_falls_back_to_the_next(monkeypatch):
    tried = []

    def flaky(model, *a, **k):
        tried.append(model)
        if len(tried) == 1:
            raise RuntimeError("429 rate limit exceeded")
        return iter([("Second model.", None)])

    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["one", "two"])
    monkeypatch.setattr(agent, "stream_model", flaky)

    events = list(agent.stream(agent.perceive(
        {"text": "say hello", "session_id": "t-fallback"})))

    assert tried == ["one", "two"]
    done = events[-1][1]
    assert done["model"] == "two"
    act = [s for s in done["trace"]["steps"] if s["phase"] == "act"][0]
    assert act["fell_back"] is True and act["attempts"] == ["one", "two"]


def test_the_trace_is_json_serialisable():
    out = agent.respond(agent.perceive(
        {"text": "play beautiful now by zedd", "session_id": "t-json"}))
    json.dumps(out["trace"])                 # must not raise
    assert agent.recent_traces(1)[0]["steps"]
