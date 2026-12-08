"""Score the agent's decisions.

    .venv/bin/python -m evals.run          # offline: routing, dispatch, grounding, time
    .venv/bin/python -m evals.run --live   # also tool choice (calls a provider)
    .venv/bin/python -m evals.run --show   # print passing cases too

(`python` on its own is not the project's interpreter — the dependencies
live in .venv. `source .venv/bin/activate` first if you prefer the short
form.)

Offline cases are deterministic: same input, same verdict, no network, about
a second for all of them. The live set is not — a model picking tools is a
sample, not a function — so it is run separately and reported separately.
Mixing the two gives you a number you cannot trust.
"""

from __future__ import annotations

import argparse
import atexit
import datetime as dt
import os
import shutil
import sys
import tempfile

# Never touch the real database, whatever the shell says.
_EVAL_TMP_DIR = tempfile.mkdtemp(prefix="aurora-eval-")
os.environ.setdefault("AURORA_TEST_DB", os.path.join(_EVAL_TMP_DIR, "eval.db"))


def _cleanup_eval_tmp() -> None:
    try:
        from aurora.db import core
        core._conn.close()
    except Exception:
        pass
    shutil.rmtree(_EVAL_TMP_DIR, ignore_errors=True)


atexit.register(_cleanup_eval_tmp)

from evals.scenarios import ALL                                     # noqa: E402

NOW = dt.datetime(2026, 9, 16, 14, 0)
GREEN, RED, DIM, BOLD, OFF = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"


class Scorecard:
    def __init__(self) -> None:
        self.rows: dict[str, list[tuple[bool, str, str]]] = {}

    def add(self, section: str, ok: bool, label: str, detail: str = "") -> None:
        self.rows.setdefault(section, []).append((ok, label, detail))

    def report(self, show_all: bool) -> int:
        total = passed = 0
        print()
        for section, rows in self.rows.items():
            good = sum(1 for ok, _, _ in rows if ok)
            total += len(rows)
            passed += good
            pct = 100 * good / max(1, len(rows))
            colour = GREEN if good == len(rows) else RED
            print(f"{BOLD}{section.upper():<12}{OFF} {colour}{good:>3}/{len(rows):<3} "
                  f"{pct:5.0f}%{OFF}")
            for ok, label, detail in rows:
                if ok and not show_all:
                    continue
                mark = f"{GREEN}ok {OFF}" if ok else f"{RED}FAIL{OFF}"
                print(f"   {mark} {label}")
                if detail:
                    print(f"        {DIM}{detail}{OFF}")
        pct = 100 * passed / max(1, total)
        print(f"\n{BOLD}{'TOTAL':<12}{OFF} {passed:>3}/{total:<3} {pct:5.0f}%\n")
        return 0 if passed == total else 1


def offline(card: Scorecard) -> None:
    from aurora.agent import PLANNER, Trace, Turn, shortcut
    from aurora import agent as agent_mod
    from aurora.router import route_expert
    from aurora.skills.references import wants_references
    from aurora.skills.reminders import parse_reminder
    from aurora.skills.web import wants_web

    from aurora.db import init_db
    init_db()                         # the dispatch cases write a reminder
    agent_mod.PLANNER = True          # the dispatch decision assumes it is on

    for c in ALL["routing"]:
        got = route_expert(c.text, c.current, depth=c.depth)[0]
        card.add("routing", got == c.expert,
                 f"{c.text!r} → {got}" + (f"  (from {c.current}, depth {c.depth})"
                                          if c.depth else ""),
                 "" if got == c.expert else f"expected {c.expert}" +
                 (f" — {c.why}" if c.why else ""))

    for c in ALL["dispatch"]:
        took = shortcut(Turn(text=c.text, session_id="eval"), Trace()) is not None
        card.add("dispatch", took == c.shortcut,
                 f"{c.text!r} → {'shortcut' if took else 'plan'}",
                 "" if took == c.shortcut else
                 f"expected {'shortcut' if c.shortcut else 'plan'}" +
                 (f" — {c.why}" if c.why else ""))

    for c in ALL["grounding"]:
        if c.web is not None:
            got = wants_web(c.text)
            card.add("grounding", got is c.web, f"web({c.text!r}) = {got}",
                     "" if got is c.web else f"expected {c.web}" +
                     (f" — {c.why}" if c.why else ""))
        if c.references is not None:
            got = wants_references(c.text)
            card.add("grounding", got is c.references, f"refs({c.text!r}) = {got}",
                     "" if got is c.references else f"expected {c.references}" +
                     (f" — {c.why}" if c.why else ""))

    for c in ALL["times"]:
        parsed = parse_reminder(c.text, NOW)
        got = parsed["due_at"] if parsed else None
        card.add("times", got == c.due_at, f"{c.text!r} → {got}",
                 "" if got == c.due_at else f"expected {c.due_at}" +
                 (f" — {c.why}" if c.why else ""))

    from aurora.skills.goals import parse_schedule
    for c in ALL["schedules"]:
        got = parse_schedule(c.text, NOW)
        shown = got and (got["every_minutes"], got["first_run"].strftime("%Y-%m-%d %H:%M"))
        ok = shown == (c.every, c.due_at)
        card.add("schedules", ok, f"{c.text!r} → {shown}",
                 "" if ok else f"expected {(c.every, c.due_at)}" + (f" — {c.why}" if c.why else ""))

    agent_mod.PLANNER = PLANNER


def live(card: Scorecard) -> None:
    """The planner's tool choices. One provider call per case."""
    from aurora.planner import plan, planner_models

    if not planner_models():
        print(f"{RED}no tool-capable provider configured — skipping live set{OFF}")
        return

    from aurora.skills.imaging import remember_image
    import io
    from PIL import Image

    def picture() -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (640, 480), (40, 120, 200)).save(buf, "JPEG")
        return buf.getvalue()

    for n, c in enumerate(ALL["tools"]):
        session = f"eval-live-{n}"
        if c.image:
            remember_image(session, picture())      # "this" has to mean something
        try:
            got = plan(c.text, expert=c.agent, session_id=session)
        except Exception as exc:                       # provider trouble
            card.add("tools", False, f"{c.text!r}", f"{type(exc).__name__}: {exc}")
            continue
        called = [x["tool"] for x in got.calls]
        if c.tools:
            # Any one of the listed tools is a reasonable choice; several ways
            # to be right is the honest way to score a model's judgement.
            ok = any(t in called for t in c.tools)
            want = " or ".join(c.tools)
        else:
            ok = not called
            want = "no tools"
        if ok and c.forbid_tools:
            ok = not any(t in called for t in c.forbid_tools)
        card.add("tools", ok,
                 f"[{c.agent}] {c.text!r} → {called or 'none'}  ({got.steps} steps)",
                 "" if ok else f"expected {want}" +
                 (f", not {c.forbid_tools}" if c.forbid_tools else "") +
                 (f" — {c.why}" if c.why else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="also score tool choice")
    ap.add_argument("--show", action="store_true", help="print passing cases too")
    args = ap.parse_args()

    card = Scorecard()
    offline(card)
    if args.live:
        live(card)
    return card.report(args.show)


if __name__ == "__main__":
    sys.exit(main())
