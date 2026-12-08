"""The tables, created on startup, plus the columns older databases lack."""

from __future__ import annotations

from aurora.db.core import transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id  TEXT PRIMARY KEY,
    title       TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS conversation_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT,
    role        TEXT,
    content     TEXT,
    has_image   BOOLEAN,
    file_name   TEXT,
    file_kind   TEXT,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS agent_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    category    TEXT,
    rule_text   TEXT,
    expert      TEXT DEFAULT 'allrounder',
    confidence  REAL DEFAULT 0.55,
    hits        INTEGER DEFAULT 0,
    misses      INTEGER DEFAULT 0,
    uses        INTEGER DEFAULT 0,
    source      TEXT DEFAULT 'correction',
    last_used   TIMESTAMP,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Every turn leaves evidence. Signals are cheap, local and
   unconsumed until a consolidation pass turns them into rules. */
CREATE TABLE IF NOT EXISTS learning_signals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT,
    expert      TEXT,
    kind        TEXT,       -- positive | negative | repeat | correction
    weight      REAL DEFAULT 1.0,
    user_text   TEXT,
    ai_text     TEXT,
    consumed    INTEGER DEFAULT 0,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* What is true about this person, as opposed to how to behave. */
CREATE TABLE IF NOT EXISTS standing_advice (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT,
    expert        TEXT,
    kind          TEXT,
    statement     TEXT NOT NULL,
    assumptions   TEXT,
    invalidators  TEXT,
    review_at     TEXT,
    status        TEXT DEFAULT 'open',
    because       TEXT,
    instead       TEXT,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    closed_at     TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_standing_open
    ON standing_advice(status, expert);

CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject     TEXT NOT NULL,
    due_at      TEXT NOT NULL,
    expert      TEXT,
    session_id  TEXT,
    done        INTEGER DEFAULT 0,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_rem_due ON reminders(done, due_at);

CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    kind        TEXT,
    pages       INTEGER DEFAULT 0,
    chars       INTEGER DEFAULT 0,
    chunks      INTEGER DEFAULT 0,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id      INTEGER NOT NULL,
    ord         INTEGER NOT NULL,
    text        TEXT NOT NULL,
    chars       INTEGER DEFAULT 0,
    embedding   BLOB
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc ON doc_chunks(doc_id);

CREATE TABLE IF NOT EXISTS memories (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    expert        TEXT,
    kind          TEXT,          -- fact | preference | context
    text          TEXT,
    embedding     BLOB,
    confidence    REAL DEFAULT 0.62,
    reinforced    INTEGER DEFAULT 0,
    uses          INTEGER DEFAULT 0,
    source        TEXT DEFAULT 'auto',
    superseded_by INTEGER,
    needs_review  INTEGER DEFAULT 0,
    last_used     TIMESTAMP,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_mem_live
    ON memories(expert, superseded_by, confidence);

CREATE INDEX IF NOT EXISTS idx_signals_open
    ON learning_signals(expert, consumed, id);

CREATE TABLE IF NOT EXISTS quota_usage (
    model       TEXT,
    day         TEXT,
    requests    INTEGER DEFAULT 0,
    tokens      INTEGER DEFAULT 0,
    PRIMARY KEY (model, day)
);

CREATE INDEX IF NOT EXISTS idx_history_session
    ON conversation_history(session_id, id);

/* Connectors the person has switched on or off, e.g. web search. */
CREATE TABLE IF NOT EXISTS connectors (
    id          TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 0,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Things Aurora follows up on by herself. `pending` is a check-in that has
   been written but not yet shown; every_minutes = 0 means run once. */
CREATE TABLE IF NOT EXISTS goals (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task           TEXT NOT NULL,
    schedule       TEXT NOT NULL,
    every_minutes  INTEGER DEFAULT 0,
    next_run_at    TEXT,
    expert         TEXT,
    session_id     TEXT,
    status         TEXT DEFAULT 'active',
    runs           INTEGER DEFAULT 0,
    failures       INTEGER DEFAULT 0,
    last_run_at    TEXT,
    last_error     TEXT,
    pending        TEXT,
    pending_at     TEXT,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Registered Aurora owner accounts and onboarding preferences. */
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL UNIQUE,
    phone       TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    pw_hash     TEXT NOT NULL,
    onboarded   INTEGER NOT NULL DEFAULT 0,
    focus       TEXT NOT NULL DEFAULT '',
    prefs_json  TEXT NOT NULL DEFAULT '{}',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Server-side login sessions; only the SHA-256 digest of the cookie token is stored. */
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    csrf_token  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

/* Account-linked media connectors (YouTube, Spotify) with encrypted credentials. */
CREATE TABLE IF NOT EXISTS media_connectors (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    provider       TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'connected',
    account_email  TEXT NOT NULL DEFAULT '',
    account_name   TEXT NOT NULL DEFAULT '',
    mode           TEXT NOT NULL DEFAULT 'linked',
    enc_token      TEXT NOT NULL DEFAULT '',
    enc_refresh    TEXT NOT NULL DEFAULT '',
    scopes         TEXT NOT NULL DEFAULT '',
    connected_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, provider)
);

/* Single-use short-lived OAuth PKCE state nonces. */
CREATE TABLE IF NOT EXISTS oauth_states (
    state       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    provider    TEXT NOT NULL,
    verifier    TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

/* Allowlisted emails permitted to verify and sign in to Aurora. */
CREATE TABLE IF NOT EXISTS authorized_emails (
    email       TEXT PRIMARY KEY,
    added_by    TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Allowlisted mobile numbers permitted to verify and sign in to Aurora. */
CREATE TABLE IF NOT EXISTS authorized_phones (
    phone       TEXT PRIMARY KEY,
    added_by    TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Short-lived hashed 6-digit email verification codes. */
CREATE TABLE IF NOT EXISTS email_verifications (
    email       TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    expires_at  TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

/* Per-user connector toggles (e.g. web search) isolated across accounts. */
CREATE TABLE IF NOT EXISTS user_connectors (
    user_id     INTEGER NOT NULL,
    id          TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 0,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, id)
);
"""

# Columns added after the first release. Each is added only if missing, so an
# old database upgrades itself on startup.
ADDED_COLUMNS = {
    "chat_sessions": [("user_id", "INTEGER")],
    "conversation_history": [("session_id", "TEXT"), ("file_name", "TEXT"),
                             ("file_kind", "TEXT"), ("expert", "TEXT"),
                             ("user_id", "INTEGER")],
    "agent_rules": [("expert", "TEXT DEFAULT 'allrounder'"), ("confidence", "REAL DEFAULT 0.55"),
                    ("hits", "INTEGER DEFAULT 0"), ("misses", "INTEGER DEFAULT 0"),
                    ("uses", "INTEGER DEFAULT 0"), ("source", "TEXT DEFAULT 'correction'"),
                    ("last_used", "TIMESTAMP"), ("user_id", "INTEGER")],
    "learning_signals": [("user_id", "INTEGER")],
    "standing_advice": [("user_id", "INTEGER")],
    "reminders": [("user_id", "INTEGER")],
    "documents": [("user_id", "INTEGER")],
    "memories": [("user_id", "INTEGER")],
    "goals": [("user_id", "INTEGER")],
    "users": [("phone", "TEXT NOT NULL DEFAULT ''")],
}


def init_db() -> None:
    with transaction() as conn:
        conn.executescript(SCHEMA)
        for table, columns in ADDED_COLUMNS.items():
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, declaration in columns:
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_users_phone ON users(phone);
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON chat_sessions(user_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_msgs_session_id ON conversation_history(session_id, id);
            CREATE INDEX IF NOT EXISTS idx_memories_expert_user ON memories(expert, user_id, superseded_by);
            CREATE INDEX IF NOT EXISTS idx_docs_user ON documents(user_id);
            CREATE INDEX IF NOT EXISTS idx_reminders_user ON reminders(user_id, done, due_at);
        """)
