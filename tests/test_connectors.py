"""The web search connector: while it is on, every question is searched."""

from __future__ import annotations

import pytest

from aurora import agent, connectors
from aurora.db.core import run

HIT = [{"title": "Budget 2026", "url": "https://example.org/budget", "snippet": "The budget was passed.",
        "via": "duckduckgo"}]


@pytest.fixture(autouse=True)
def connectors_off():
    run("DELETE FROM connectors")
    yield
    run("DELETE FROM connectors")


@pytest.fixture
def answering(monkeypatch):
    """A model that answers, and a web search that records what it was asked."""
    asked = []
    monkeypatch.setattr(agent, "gather_sources", lambda text: asked.append(text) or list(HIT))
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "It was passed.", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["test:model"])
    monkeypatch.setattr(agent, "stream_model", lambda *a, **k: iter([("It was passed.", None)]))
    return asked


def test_connectors_over_http(client):
    listed = client.get("/api/connectors").json()
    assert [c["id"] for c in listed] == ["web"] and listed[0]["enabled"] is False
    assert listed[0]["engine"]                              # which search engine is behind it
    on = client.put("/api/connectors/web", json={"enabled": True}).json()
    assert on["enabled"] is True and connectors.is_on("web")
    assert client.put("/api/connectors/nope", json={"enabled": True}).status_code == 404


def test_off_means_no_search_for_an_ordinary_question(answering):
    out = agent.respond(agent.perceive({"text": "what is the capital of france", "session_id": "t-c1"}))
    assert answering == [] and out["sources"] == []


def test_on_means_every_question_is_searched_and_cited(answering):
    connectors.set_on("web", True)
    out = agent.respond(agent.perceive({"text": "what is the capital of france", "session_id": "t-c2"}))
    assert answering == ["what is the capital of france"]
    assert out["sources"][0]["url"] == "https://example.org/budget"
    step = [s for s in out["trace"]["steps"] if s["phase"] == "connector"][0]
    assert step["connector"] == "web" and step["sources"] == 1


def test_the_page_is_told_while_it_searches(answering):
    connectors.set_on("web", True)
    events = list(agent.stream(agent.perceive({"text": "how tall is everest", "session_id": "t-c3"})))
    tools = [(p["stage"], p["tool"], p["doing"]) for e, p in events if e == "tool"]
    assert tools == [("start", "web_search", "Searching the web"), ("done", "web_search", "Searching the web")]


def test_no_second_search_when_the_planner_already_searched(answering, monkeypatch):
    from aurora.planner import PlanResult
    connectors.set_on("web", True)

    def planned(turn, plan_, trace):
        return PlanResult(calls=[{"tool": "search_web", "ok": True, "ms": 5, "arguments": "{}"}],
                          sources=list(HIT), steps=1, model="test:planner")
        yield
    monkeypatch.setattr(agent, "should_plan", lambda turn: True)
    monkeypatch.setattr(agent, "plan_steps", planned)
    agent.respond(agent.perceive({"text": "latest budget news", "session_id": "t-c4"}))
    assert answering == []


def test_scheduled_check_ins_are_left_alone(answering):
    connectors.set_on("web", True)
    agent.check_in({"id": 1, "task": "check in about my sleep", "session_id": "t-c5", "expert": "mindful"})
    assert answering == []
