"""The planning loop.

A real provider is never called here: `fake_model` stands in for one and
scripts the tool calls, which is the only way to test a loop whose behaviour
is otherwise a sample from a distribution. What is being asserted is the
loop's own contract — it runs what it is asked for, feeds results back,
stops when told, and cannot run away.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from aurora import planner, tools


# ── a provider that says exactly what the test wants it to say ──────────────

class FakeCompletions:
    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    def create(self, **kwargs):
        self.seen.append(kwargs)
        turn = self.script.pop(0) if self.script else []
        calls = [SimpleNamespace(
            id=f"call_{i}", type="function",
            function=SimpleNamespace(name=name, arguments=json.dumps(args)))
            for i, (name, args) in enumerate(turn)]
        message = SimpleNamespace(content="", tool_calls=calls or None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


@pytest.fixture
def fake_model(monkeypatch):
    """Script the model's turns: a list per round, of (tool, args) pairs."""
    def install(script):
        fake = FakeCompletions(script)
        monkeypatch.setattr(planner, "planner_models", lambda: ["groq:fake"])
        monkeypatch.setattr(planner, "llm_client",
                            lambda provider: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
        return fake
    return install


def run(**kw):
    return planner.plan(kw.pop("text", "do the thing"), expert="allrounder",
                        session_id="planner-test", **kw)


# ── the contract ────────────────────────────────────────────────────────────

def test_no_tools_is_a_valid_plan(fake_model):
    fake = fake_model([[]])
    out = run()
    assert out.calls == [] and out.steps == 0 and out.stopped == "done"
    assert len(fake.seen) == 1                   # asked once, answered, stopped


def test_a_tool_runs_and_its_result_goes_back_to_the_model(fake_model):
    fake = fake_model([[("current_time", {})], []])
    out = run()
    assert [c["tool"] for c in out.calls] == ["current_time"]
    # second request carries the assistant's call and the tool's answer
    messages = fake.seen[1]["messages"]
    assert messages[-2]["role"] == "assistant" and messages[-2]["tool_calls"]
    assert messages[-1]["role"] == "tool" and "iso" in messages[-1]["content"]


def test_two_tools_in_one_turn(fake_model):
    """'Play something and remind me' — one sentence, two tools."""
    fake_model([[("current_time", {}), ("list_reminders", {})], []])
    out = run()
    assert [c["tool"] for c in out.calls] == ["current_time", "list_reminders"]
    assert out.steps == 1


def test_multi_step_chaining(fake_model):
    """The second call is only possible after seeing the first result."""
    fake_model([[("list_reminders", {})], [("current_time", {})], []])
    out = run()
    assert [c["tool"] for c in out.calls] == ["list_reminders", "current_time"]
    assert out.steps == 2 and out.stopped == "done"


def test_the_loop_cannot_run_away(fake_model):
    """A model that keeps asking is stopped by the budget, not by luck."""
    fake_model([[("current_time", {})]] * 50)
    out = run()
    assert len(out.calls) == planner.MAX_STEPS
    assert out.stopped == "budget"


def test_an_unknown_tool_is_an_observation_not_a_crash(fake_model):
    fake = fake_model([[("teleport", {"to": "mars"})], []])
    out = run()
    assert out.calls[0]["ok"] is False
    assert "No tool called" in fake.seen[1]["messages"][-1]["content"]


def test_bad_arguments_come_back_as_a_readable_error(fake_model):
    fake = fake_model([[("set_reminder", {"subject": "stretch"})], []])   # no `when`
    out = run()
    assert out.calls[0]["ok"] is False
    assert "Missing required argument" in fake.seen[1]["messages"][-1]["content"]


def test_a_provider_that_fails_does_not_fail_the_turn(monkeypatch):
    monkeypatch.setattr(planner, "planner_models", lambda: ["groq:fake"])

    def explode(provider):
        raise RuntimeError("provider down")

    monkeypatch.setattr(planner, "llm_client", explode)
    out = run()
    assert out.calls == [] and out.stopped.startswith("error")


def test_no_tool_capable_model_degrades_quietly(monkeypatch):
    monkeypatch.setattr(planner, "planner_models", lambda: [])
    assert run().stopped == "unavailable"


# ── results land where the rest of the turn looks for them ──────────────────

def test_retrieved_passages_become_citable_sources(fake_model, monkeypatch):
    monkeypatch.setattr(tools, "library_search",
                        lambda q: [{"title": "labs.pdf", "text": "Vitamin D 18", "via": "library"}])
    fake_model([[("search_documents", {"query": "vitamin d"})], []])
    out = run()
    assert out.sources and out.sources[0]["via"] == "library"


def test_a_play_request_becomes_something_the_page_can_render(fake_model, monkeypatch):
    monkeypatch.setattr(tools, "resolve_view", lambda t: {"kind": "music", "query": "x"})
    monkeypatch.setattr(tools, "view_payload",
                        lambda req, sid: {"kind": "music", "ok": True, "say": "Playing x."})
    fake_model([[("show_in_page", {"request": "play x"})], []])
    out = run()
    assert out.view and out.view["kind"] == "music"


def test_page_payloads_are_not_shown_to_the_model(fake_model, monkeypatch):
    """`_view` is for the browser; the model gets the summary, not the blob."""
    monkeypatch.setattr(tools, "resolve_view", lambda t: {"kind": "music", "query": "x"})
    monkeypatch.setattr(tools, "view_payload",
                        lambda req, sid: {"kind": "music", "ok": True, "say": "Playing x.",
                                          "results": ["a"] * 50})
    fake = fake_model([[("show_in_page", {"request": "play x"})], []])
    run()
    sent = fake.seen[1]["messages"][-1]["content"]
    assert "_view" not in sent and "Playing x." in sent


def test_the_model_never_gets_to_choose_whose_data(fake_model, monkeypatch):
    """session_id and expert are bound by the dispatcher, not by the model."""
    seen = {}
    monkeypatch.setattr(tools, "library_search",
                        lambda q: seen.setdefault("q", q) and [])
    result = tools.dispatch("search_documents",
                            json.dumps({"query": "x", "session_id": "someone-else",
                                        "expert": "health"}),
                            expert="allrounder", session_id="mine")
    assert "error" not in result            # the extra keys are dropped, not passed


# ── when the agent decides to plan at all ───────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("what does my report say", True),
    ("play some music", True),
    ("hello", False),
    ("thanks", False),
    ("ok", False),
])
def test_should_plan(text, expected, monkeypatch):
    from aurora import agent
    monkeypatch.setattr(agent, "PLANNER", True)      # off by default in tests
    assert agent.should_plan(agent.Turn(text=text, session_id="s")) is expected


def test_an_image_turn_is_never_planned(monkeypatch):
    from aurora import agent
    monkeypatch.setattr(agent, "PLANNER", True)
    assert agent.should_plan(
        agent.Turn(text="what is this", image_b64="xx", session_id="s")) is False


@pytest.mark.parametrize("text,shortcut", [
    # one request: the fast path, no model
    ("play beautiful now by zedd", True),
    ("remind me to call mum at six", True),
    # two requests in one breath: the planner, which can do both
    ("play beautiful now and remind me to stretch in 20 minutes", False),
    ("open wikipedia and then search hanuman", False),
])
def test_compound_requests_go_to_the_planner(text, shortcut, monkeypatch):
    from aurora import agent
    monkeypatch.setattr(agent, "PLANNER", True)
    turn = agent.Turn(text=text, session_id="compound")
    assert (agent.shortcut(turn, agent.Trace()) is not None) is shortcut


@pytest.mark.parametrize("text,image,expected", [
    # An image that arrives WITH a making request is Iris's job…
    ("make a meme of this", True, True),
    ("crop this to a square", True, True),
    # …but a question about a picture is the vision model's.
    ("what is in this picture", True, False),
])
def test_image_turns_plan_only_when_something_is_to_be_made(text, image, expected, monkeypatch):
    from aurora import agent
    monkeypatch.setattr(agent, "PLANNER", True)
    turn = agent.Turn(text=text, image_b64="x" if image else None, session_id="s")
    assert agent.should_plan(turn) is expected


def test_start_is_announced_before_the_tool_runs(fake_model):
    """'Calling Quill…' is only useful while Quill is still writing."""
    fake_model([[("current_time", {})], []])
    records = list(planner.plan_iter("what time is it", expert="allrounder",
                                     session_id="stages"))
    assert [r["stage"] for r in records] == ["start", "done"]
    assert records[0]["doing"] == "Checking the time"
