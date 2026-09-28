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
        {"text": "remind me to stretch in 20 minutes", "session_id": "t-json"}))
    json.dumps(out["trace"])                 # must not raise
    assert agent.recent_traces(1)[0]["steps"]


def test_a_planned_turn_carries_its_tool_results_into_the_answer(monkeypatch):
    """The loop's output has to reach the prompt, the citations and the page."""
    from aurora.planner import PlanResult

    plan_result = PlanResult(
        observations=[{"tool": "set_reminder",
                       "result": {"ok": True, "subject": "stretch", "spoken": "in 20 minutes"}}],
        sources=[{"title": "labs.pdf", "text": "Vitamin D 18", "via": "library"}],
        view={"kind": "music", "ok": True, "say": "Playing x."},
        calls=[{"tool": "show_in_page", "ms": 3, "ok": True, "arguments": "{}"}],
        steps=1, model="groq:fake")

    seen = {}
    monkeypatch.setattr(agent, "should_plan", lambda turn: True)
    def fake_steps(turn, plan_, trace):
        return plan_result
        yield                                   # a generator that returns at once
    monkeypatch.setattr(agent, "plan_steps", fake_steps)

    def capture(rules, **kw):
        seen.update(kw)
        return "system"

    monkeypatch.setattr(agent, "build_system_instruction", capture)
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Done.", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})

    out = agent.respond(agent.perceive({"text": "play x and remind me to stretch",
                                        "session_id": "t-planned"}))

    assert seen["observations"][0]["tool"] == "set_reminder"   # reached the prompt
    assert out["sources"][0]["title"] == "labs.pdf"            # citable
    assert out["view"]["kind"] == "music"                      # the page can play it
    assert out["reminder"]["subject"] == "stretch"             # the list refreshes
    assert out["planned"]["steps"] == 1
    retrieve = [s for s in out["trace"]["steps"] if s["phase"] == "retrieve"][0]
    assert retrieve["searched"] == "planner" and retrieve["tools"] == ["show_in_page"]


def test_a_planned_turn_still_gets_reference_pictures(monkeypatch):
    """Pictures beside 'who is hanuman' must not depend on the planner
    deciding to fetch them — when planning took over retrieval, they
    silently stopped appearing."""
    from aurora.planner import PlanResult

    monkeypatch.setattr(agent, "should_plan", lambda turn: True)

    def fake_steps(turn, plan_, trace):
        return PlanResult()
        yield                                   # a generator that returns at once
    monkeypatch.setattr(agent, "plan_steps", fake_steps)
    monkeypatch.setattr(agent, "references_for",
                        lambda q: {"subject": "Hanuman", "images": [{"thumb": "x"}], "links": []})
    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["test:model"])
    monkeypatch.setattr(agent, "stream_model", lambda *a, **k: iter([("Answer.", None)]))

    events = dict(agent.stream(agent.perceive({"text": "who is hanuman",
                                               "session_id": "t-refs"})))
    assert events["done"]["references"]["subject"] == "Hanuman"


def test_when_the_planner_is_down_the_turn_still_searches(monkeypatch):
    """A rate-limited planner must not cost the answer its sources: the turn
    falls back to searching the library, as it did before planning existed."""
    from aurora.planner import PlanResult

    def failed_plan(turn, plan_, trace):
        return PlanResult(stopped="error: RateLimitError")
        yield
    monkeypatch.setattr(agent, "should_plan", lambda turn: True)
    monkeypatch.setattr(agent, "plan_steps", failed_plan)
    monkeypatch.setattr(agent, "library_search", lambda text: [
        {"title": "labs.pdf", "snippet": "Vitamin D 18 ng/mL", "via": "library"}])
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Your vitamin D is 18.", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})

    seen = {}

    def capture(rules, **kw):
        seen.update(kw)
        return "system"
    monkeypatch.setattr(agent, "build_system_instruction", capture)

    out = agent.respond(agent.perceive({"text": "what does my blood report say about vitamin d",
                                        "session_id": "t-planner-down"}))
    assert out["sources"][0]["title"] == "labs.pdf"
    retrieve = [s for s in out["trace"]["steps"] if s["phase"] == "retrieve"][0]
    assert retrieve["searched"] == "library"
    # ...and the answering model is told no tool ran, so it cannot claim one did.
    assert seen["observations"][0]["result"]["ok"] is False
