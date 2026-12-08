"""All of Aurora's storage, and the only place that knows SQL.

One file per table (or pair of tables that belong together):

    db.sessions    conversations and their turns
    db.memories    facts about the person
    db.rules       learned rules, and the signals they come from
    db.documents   the document library, split into passages
    db.reminders   reminders
    db.goals       what Aurora follows up on by herself
    db.connectors  which connectors are switched on
    db.standing    standing advice
    db.quota       requests per model per day

Everything else calls these by name — db.reminders.add(...),
db.memories.live(expert) — and never writes SQL itself.
"""

from aurora.db import (connectors, documents, goals, memories, quota, reminders, rules, sessions,
                       standing, users)
from aurora.db.core import close
from aurora.db.schema import init_db

__all__ = ["connectors", "documents", "goals", "memories", "quota", "reminders", "rules", "sessions", "standing",
           "users", "init_db", "close"]
