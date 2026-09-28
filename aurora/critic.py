"""A second look at a reply before the turn is finished.

A reply built on sources or tool results has something to be checked
against, so it is: one fast model call reads the evidence and the reply and
looks for a claim the evidence contradicts or does not back up — a number
"from your report" that is not in it, a date, "I have made the file" when no
file was made. If it finds one, Aurora corrects herself out loud.

Replies with nothing to check against are not checked, and the check has a
time limit (the agent enforces CHECK_SECONDS), so it can never hold a reply
up for long.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from aurora.llm import generate_json
from aurora.tools import for_model

ENABLED = os.getenv("AURORA_CHECK", "1").strip().lower() not in ("0", "false", "no")
CHECK_SECONDS = 6.0
EVIDENCE_CHARS = 6000

SYSTEM = "You check an assistant's reply against its evidence. JSON only, no prose."

PROMPT = """EVIDENCE the assistant was given:
{evidence}

REPLY the assistant gave:
"{reply}"

Flag a statement in the reply only if
  (1) the evidence contradicts it, or
  (2) it presents something as coming from the evidence or a tool — a number
      from a document, a search result, "I have made the file", "I have set
      that" — and the evidence does not show it.
General knowledge the evidence simply does not mention, advice, opinions and
questions are fine and are NOT problems.

Answer with JSON only:
{{"ok": true}}
or
{{"ok": false, "problems": ["one short line per problem"],
  "correction": "one or two spoken sentences the assistant says next to put it right, starting 'One correction:'"}}"""


def needs_check(sources: List[Dict[str, Any]], observations: List[Dict[str, Any]]) -> bool:
    return ENABLED and bool(sources or observations)


def evidence_text(sources: List[Dict[str, Any]], observations: List[Dict[str, Any]]) -> str:
    lines = [f"[{i}] {s.get('title') or 'source'}: {s.get('snippet') or s.get('text') or ''}"
             for i, s in enumerate(sources, 1)]
    lines += [f"TOOL {o['tool']}: {for_model(o['result'])}" for o in observations]
    return "\n".join(lines)[:EVIDENCE_CHARS]


def check_reply(reply: str, sources: List[Dict[str, Any]],
                observations: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """{"ok": True}, or {"ok": False, "problems": [...], "correction": "..."}.
    None if no model gave a usable verdict."""
    raw = generate_json(PROMPT.format(evidence=evidence_text(sources, observations),
                                      reply=reply[:3000]), SYSTEM, temperature=0.0)
    if not raw:
        return None
    try:
        verdict = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(verdict, dict) or not isinstance(verdict.get("ok"), bool):
        return None
    if verdict["ok"]:
        return {"ok": True, "problems": []}
    problems = [str(p)[:200] for p in (verdict.get("problems") or [])][:3]
    correction = str(verdict.get("correction") or "").strip()
    if not correction:
        return None                   # a complaint with no fix is not actionable
    return {"ok": False, "problems": problems, "correction": correction[:400]}
