"""The agent's skills — the things it can do besides talk.

Each module here is one capability behind a plain function. The registry
below is what makes them *legible*: the agent, the /api/skills/catalog
endpoint and the README all read the same list, so the answer to "what can
this agent actually do?" has exactly one source.

A skill is described by:

  name     what to call it in a trace
  kind     deterministic | retrieval | generative
  when     the guard that decides whether this turn needs it
  run      the function that does the work
  why      one line, for the catalogue and for a person reading the code

`kind` is the honest part. Deterministic skills never call a model — a
reminder is parsed with a regex because "in two hours" has one right answer
and a model that mis-hears it is worse than no reminder at all. Retrieval
skills fetch context for the model to ground on. Generative skills call a
model themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional


@dataclass(frozen=True)
class Skill:
    name: str
    kind: str
    why: str
    when: Optional[Callable[..., Any]] = None
    run: Optional[Callable[..., Any]] = None

    def as_dict(self) -> Dict[str, str]:
        return {"name": self.name, "kind": self.kind, "why": self.why}


def catalog() -> List[Dict[str, str]]:
    """Every skill, for /api/skills/catalog and for the docs."""
    from aurora import critic
    from aurora.skills import (documents, goals, handover, library, media, references,
                               reminders, standing, vision, web)

    return [s.as_dict() for s in (
        Skill("reminders", "deterministic",
              "Parses 'remind me to X tonight at 9' locally and stores it.",
              reminders.parse_reminder, reminders.reminder_add),
        Skill("viewer", "deterministic",
              "Turns 'play X' / 'open Y' into something the page shows itself — "
              "a player, a site, an .ics file — with no OS access.",
              media.resolve_view, media.view_payload),
        Skill("library", "retrieval",
              "Searches the person's own uploaded documents before the web.",
              None, library.library_search),
        Skill("web", "retrieval",
              "Live search and page fetch, only when the question needs today.",
              web.wants_web, web.gather_sources),
        Skill("references", "retrieval",
              "Pictures and links beside an answer, from open sources.",
              references.wants_references, references.references_for),
        Skill("memory", "retrieval",
              "Recalls what is relevant about this person from earlier sessions.",
              None, None),
        Skill("vision", "generative",
              "Describe, read, detect and locate — the last with a grid, refine "
              "and verify pass, because one prompt answers confidently and wrongly.",
              None, vision.locate_in_image),
        Skill("documents", "generative",
              "Reads an uploaded PDF, Word file, text file or image.",
              None, documents.process_document),
        Skill("standing advice", "generative",
              "Keeps a ledger of what the agent has committed this person to, and "
              "withdraws advice when new evidence makes it unsafe.",
              standing.wants_reexamine, standing.reexamine_standing),
        Skill("handover", "generative",
              "Writes a summary of the consultation for a real professional.",
              None, handover.handover_note),
        Skill("goals", "generative",
              "Follows up by itself: 'every Sunday evening' is parsed locally, and "
              "when the time comes the scheduler writes a check-in through the agent loop.",
              goals.wants_goal, goals.goal_add),
        Skill("self-check", "generative",
              "Checks a grounded reply against its sources and tool results, and "
              "corrects a claim they do not back up, out loud.",
              critic.needs_check, critic.check_reply),
    )]
