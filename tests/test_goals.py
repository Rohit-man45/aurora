"""Goals: what Aurora follows up on by herself.

Schedules are parsed locally, so they are tested like reminders: fixed
clock, exact answers. The scheduler is tested with the model scripted out.
"""

from __future__ import annotations

import datetime as dt

import pytest

from aurora import agent, db, scheduler
from aurora.db.core import run
from aurora.skills.goals import MAX_ACTIVE, goal_add, parse_schedule, wants_goal

NOW = dt.datetime(2026, 9, 16, 14, 0)          # a Wednesday afternoon


@pytest.fixture(autouse=True)
def no_goals():
    run("DELETE FROM goals")
    yield
    run("DELETE FROM goals")


@pytest.mark.parametrize("text, every, first, spoken", [
    ("check in with me every sunday about my sleep", 10080, "2026-09-20 09:00", "every Sunday at 9am"),
    ("check in on sundays at 8pm", 10080, "2026-09-20 20:00", "every Sunday at 8pm"),
    ("ask me every evening how my day went", 1440, "2026-09-16 19:00", "every day at 7pm"),
    ("every morning at 7 tell me the ai news", 1440, "2026-09-17 07:00", "every day at 7am"),
    ("quiz me on spanish nightly", 1440, "2026-09-16 21:00", "every day at 9pm"),
    ("check on me every other day", 2880, "2026-09-17 09:00", "every 2 days at 9am"),
    ("every 3 hours ask me to drink water", 180, "2026-09-16 17:00", "every 3 hours"),
    ("check in weekly about my training", 10080, "2026-09-23 09:00", "every Wednesday at 9am"),
    ("follow up with me in three days about my knee", 0, "2026-09-19 14:00", None),
    ("check in with me tomorrow evening", 0, "2026-09-17 19:00", None),
])
def test_schedules(text, every, first, spoken):
    got = parse_schedule(text, NOW)
    assert got["every_minutes"] == every
    assert got["first_run"].strftime("%Y-%m-%d %H:%M") == first
    if spoken:
        assert got["spoken"] == spoken


def test_no_time_is_no_schedule():
    assert parse_schedule("check in with me about my sleep", NOW) is None


@pytest.mark.parametrize("text, wanted", [
    ("check in with me every sunday about my sleep", True),
    ("remind me every morning to take my vitamins", True),
    ("follow up with me in three days about my knee", True),
    ("every morning tell me the news", True),
    ("remind me to call mum tomorrow at 10", False),      # a one-off stays a reminder
    ("every day i feel tired", False),                    # a schedule is not a request
    ("what did i ask you to check on every sunday", False),
])
def test_what_counts_as_a_goal(text, wanted):
    assert wants_goal(text) is wanted


def test_a_goal_is_kept_and_limited():
    made = goal_add("check in every sunday about my sleep", "", "health", "s1", NOW)
    assert made["ok"] and made["schedule"] == "every Sunday at 9am"
    assert db.goals.get(made["id"])["next_run_at"] == "2026-09-20 09:00:00"
    for i in range(MAX_ACTIVE - 1):
        assert goal_add(f"check in every day about thing {i}", "", "", "", NOW)["ok"]
    full = goal_add("check in every day about one more", "", "", "", NOW)
    assert not full["ok"] and "already" in full["note"]


def test_the_specialist_in_the_conversation_follows_up():
    for text in ("i keep waking at 3am", "and i feel anxious before work"):
        db.sessions.log_turn("t-owner", "user", text, expert="mindful")
    made = goal_add("check in every evening about my sleep", "", "allrounder", "t-owner", NOW)
    assert db.goals.get(made["id"])["expert"] == "mindful"


def test_the_shortcut_keeps_a_goal_without_a_model(monkeypatch):
    monkeypatch.setattr(agent, "generate", lambda *a, **k: pytest.fail("no model"))
    out = agent.respond(agent.perceive({"text": "check in with me every sunday about my sleep",
                                        "session_id": "t-goal"}))
    assert out["model_label"] == "Follow-up"
    assert "every Sunday at 9am" in out["reply"]
    assert db.goals.get(out["goal"]["id"])["task"].startswith("check in with me")


# ── the scheduler ─────────────────────────────────────────────────────────

def scripted_check_in(text="How did you sleep this week?"):
    return lambda goal: {"text": text, "expert": goal["expert"], "model": "test:model"}


def test_a_due_goal_runs_and_moves_on(monkeypatch):
    monkeypatch.setattr(agent, "check_in", scripted_check_in())
    made = goal_add("check in every sunday about my sleep", "", "health", "s1", NOW)
    assert scheduler.run_due(NOW) == 0                              # not yet
    sunday = dt.datetime(2026, 9, 20, 9, 0)
    assert scheduler.run_due(sunday) == 1
    goal = db.goals.get(made["id"])
    assert goal["pending"] == "How did you sleep this week?"
    assert goal["next_run_at"] == "2026-09-27 09:00:00" and goal["runs"] == 1


def test_missed_runs_are_skipped_not_repeated(monkeypatch):
    calls = []
    monkeypatch.setattr(agent, "check_in", lambda g: calls.append(g) or {"text": "hi"})
    made = goal_add("ask me every evening how my day went", "", "", "", NOW)
    four_days_late = dt.datetime(2026, 9, 20, 10, 0)
    assert scheduler.run_due(four_days_late) == 1 and len(calls) == 1
    assert db.goals.get(made["id"])["next_run_at"] == "2026-09-20 19:00:00"   # same time of day


def test_a_one_off_goal_is_done_after_it_runs(monkeypatch):
    monkeypatch.setattr(agent, "check_in", scripted_check_in())
    made = goal_add("follow up in three days about my knee", "", "", "", NOW)
    scheduler.run_due(dt.datetime(2026, 9, 20, 9, 0))
    assert db.goals.get(made["id"])["status"] == "done"


def test_a_failing_goal_retries_then_stops(monkeypatch):
    def broken(goal):
        raise RuntimeError("every model is busy")
    monkeypatch.setattr(agent, "check_in", broken)
    made = goal_add("check in every day about my back", "", "", "", NOW)
    later = dt.datetime(2026, 9, 17, 9, 0)
    scheduler.run_due(later)
    goal = db.goals.get(made["id"])
    assert goal["failures"] == 1 and goal["status"] == "active"
    assert goal["next_run_at"] == "2026-09-17 09:30:00"            # retried in 30 minutes
    for _ in range(4):
        run("UPDATE goals SET next_run_at = '2026-09-17 09:00:00' WHERE id = ?", (made["id"],))
        scheduler.run_due(later)
    assert db.goals.get(made["id"])["status"] == "failed"


def test_a_check_in_cannot_schedule_more_work(monkeypatch):
    """The planner is offered only look-up tools during a check-in, or a goal
    like 'every morning tell me the news' could keep creating goals."""
    seen = {}

    def fake_plan_iter(text, **kw):
        seen["allowed"] = kw.get("allowed")
        from aurora.planner import PlanResult
        return PlanResult()
        yield
    monkeypatch.setattr(agent, "PLANNER", True)
    monkeypatch.setattr(agent, "plan_iter", fake_plan_iter)
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Morning! How did you sleep?", "model_used": "test:model", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    out = agent.check_in({"id": 1, "task": "every morning ask how I slept",
                          "session_id": "t-checkin", "expert": "mindful"})
    assert out["text"] == "Morning! How did you sleep?" and out["expert"] == "mindful"
    assert "set_goal" not in seen["allowed"] and "search_web" in seen["allowed"]
    assert db.sessions.history("t-checkin", 5) == []        # nobody said anything


# ── the API ───────────────────────────────────────────────────────────────

def test_goals_over_http(client, monkeypatch):
    monkeypatch.setattr(agent, "check_in", scripted_check_in("How is the knee today?"))
    made = client.post("/api/goals", json={"request": "check on my knee", "when": "every morning",
                                           "session_id": "t-http"}).json()
    assert made["schedule"] == "every day at 9am"
    assert client.post("/api/goals", json={"request": "check on my knee"}).status_code == 400

    assert client.post(f"/api/goals/{made['id']}/run").json()["text"] == "How is the knee today?"
    listed = client.get("/api/goals").json()
    assert listed["pending"][0]["text"] == "How is the knee today?"

    seen = client.post(f"/api/goals/{made['id']}/seen", json={"session_id": "t-http"}).json()
    assert seen["status"] == "seen"
    assert db.sessions.history("t-http", 5)[-1]["content"] == "How is the knee today?"
    assert client.get("/api/goals").json()["pending"] == []

    assert client.delete(f"/api/goals/{made['id']}").json()["status"] == "stopped"
    assert client.post(f"/api/goals/{made['id']}/run").status_code == 404
