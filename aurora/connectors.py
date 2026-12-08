"""Connectors: outside services Aurora can use, switched on and off by the person.

There is one so far. With "web" on, every question is searched on the web
and the results are cited in the answer, instead of searching only when a
question sounds like it needs today's news. It needs no account or key:
DuckDuckGo and Wikipedia are open, and a Brave or Tavily key in .env is
used instead when one is set.

A new connector is one more entry in CONNECTORS and one more place in the
agent loop that checks is_on() for it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora import db
from aurora.skills.web import search_engine

CONNECTORS = {
    "web": {
        "name": "Web search",
        "description": "Searches the web for every question and cites what it finds.",
    },
}


def is_on(connector_id: str, user_id: Optional[int] = None) -> bool:
    return connector_id in CONNECTORS and db.connectors.enabled(connector_id, user_id=user_id)


def set_on(connector_id: str, on: bool, user_id: Optional[int] = None) -> None:
    db.connectors.set_enabled(connector_id, on, user_id=user_id)


def listing(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every connector, whether it is on for `user_id`, and what is behind it."""
    states = db.connectors.all_states(user_id=user_id)
    return [{"id": cid, "name": c["name"], "description": c["description"],
             "enabled": states.get(cid, False),
             "engine": search_engine() if cid == "web" else None}
            for cid, c in CONNECTORS.items()]
