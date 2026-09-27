# Aurora

A multimodal voice agent you talk to. It routes each turn to one of five
specialists, remembers what matters about you across sessions, grounds
answers in your own documents or the live web, and answers a good number of
turns without calling a language model at all.

FastAPI + SQLite on the server, one self-contained page in the browser.
No accounts, no cloud database, no OS permissions.

```bash
cp .env.example .env          # add one free API key
./run.sh                      # http://localhost:8000
```

---

## What it does

| | |
|---|---|
| **Five specialists** | An all-rounder, plus health, fitness, mindfulness and teaching. Each has a persona *and* a consultation protocol — gather, assess, act, escalate — so "I have a fever" is met with a question, not a lecture. |
| **Memory that reconciles** | Durable facts are extracted from conversations, embedded, and recalled only when relevant. A new fact supersedes the old one instead of piling up beside it. |
| **Learns from correction** | A complaint becomes a reflection, a reflection becomes a rule, and rules that keep proving useful are reinforced while the rest decay. |
| **Grounded answers** | Your uploaded documents are searched before the web, and the web only when the question actually needs today. Sources are numbered off one list and cited. |
| **Standing advice** | A ledger of what the agent has committed you to, re-examined when new evidence arrives — and a withdrawal has to quote the evidence that invalidated it. |
| **Vision** | Describe, read, detect, and locate — the last with a grid → refine → verify pass, because a single "where is it?" prompt answers confidently and wrongly. |
| **Browser-native actions** | "Play X", "open Y", "add this to my calendar" become things the page shows itself. Nothing touches the operating system, so it behaves identically on macOS, Windows, Android and iOS. |
| **Voice both ways** | Web Speech in, neural TTS out, streamed so the first sentence is spoken while the rest is still being written. |

---

## The agent loop

Every turn runs the same five phases ([`aurora/agent.py`](aurora/agent.py)):

```
        ┌───────────┐
input → │ perceive  │  text, a camera frame, a document → Turn
        ├───────────┤
        │ shortcut  │  ── reminder? viewer? ──→ answered with no model call
        ├───────────┤
        │  route    │  which specialist, which model  (hysteresis + emergency override)
        ├───────────┤
        │ retrieve  │  memory · your documents · the web · reference images
        ├───────────┤
        │  compose  │  persona + protocol + context → one system instruction
        ├───────────┤
        │   act     │  stream tokens, falling through a model chain on failure
        ├───────────┤
        │  learn    │  log the turn, mine memories, record what was committed to
        └───────────┘
```

Two design decisions worth defending:

**Not every turn needs a model.** `shortcut()` runs before anything else. A
reminder is parsed with a regex and a viewer action is a lookup — both are
instant, free, and impossible to hallucinate. "Remind me tonight at 9"
resolves in about a millisecond; the same turn through an LLM costs a
second, some tokens, and a chance of the wrong date.

**Every turn explains itself.** Each phase writes to a `Trace` — the route
scores, what was retrieved, which models were attempted, where the time
went. It rides along in the response and is kept in a small ring buffer:

```bash
curl localhost:8000/api/trace | jq '.traces[0].steps'
```

```json
[{"phase": "perceive", "at_ms": 0,    "chars": 34},
 {"phase": "route",    "at_ms": 3,    "expert": "health", "why": "scored (depth 0, margin 3.00)",
                                      "scores": {"health": 3.0, "fitness": 0.0}},
 {"phase": "retrieve", "at_ms": 61,   "memories": 2, "searched": null, "sources": 0},
 {"phase": "compose",  "at_ms": 64,   "history_turns": 4, "system_chars": 8654},
 {"phase": "act",      "at_ms": 1998, "model": "groq:qwen/qwen3.8-27b", "fell_back": false},
 {"phase": "learn",    "at_ms": 2011, "signal": null}]
```

That trace is not decoration. The first time it ran it showed a fever
complaint being routed to the all-rounder and triggering a *web search* —
two real bugs (a routing floor tuned too high, and a recency word inside a
symptom) that six months of reading the code had not surfaced.

---

## Layout

```
aurora/
  config.py       settings, quotas
  db.py           one SQLite file, one guarded connection
  llm.py          three providers behind one call site, with failover
  experts.py      the five specialists and their consultation protocol
  router.py       who answers this turn
  memory.py       semantic memory: embed, recall, reconcile, decay
  learning.py     corrections → rules
  prompt.py       how the system instruction is assembled
  agent.py        the loop
  skills/         reminders · viewer · library · web · references
                  vision · documents · standing advice · handover
  api/            system · chat · skills · mind
  app.py          create_app()
tests/            73 tests, no network, ~2s
```

Layers point one way only: `config → db → llm → experts/router →
memory/learning → skills → prompt → agent → api → app`. There are no import
cycles, which is what makes it possible to read any one file on its own.

---

## Running it

```bash
./run.sh                       # macOS / Linux
run.bat                        # Windows
.venv/bin/python -m pytest -q  # the tests
```

One free key in `.env` is enough — Gemini, Groq or OpenRouter. Add more than
one and the model chain simply gets deeper: when a provider rate-limits, the
next one takes the turn and the person never sees it.

| Endpoint | |
|---|---|
| `POST /api/chat` | one turn, answered in full (used for uploads) |
| `POST /api/chat/stream` | one turn, streamed as server-sent events |
| `GET /api/trace` | what the agent decided, last 10 turns |
| `GET /api/skills` | the capability registry |
| `GET /api/health` | readiness, active engine, provider status |
| `GET /docs` | the generated OpenAPI browser |

---

## Things worth knowing before you read the code

- **SQLite, deliberately.** Everything the agent remembers is in one file you
  can open with any SQLite browser. For a single-user agent this is the right
  amount of database, and it makes "show me what it learned" a `SELECT`.
- **The router has hysteresis.** A challenger has to beat the expert already
  consulting by a margin that grows with the depth of the consultation. Without
  it, "and work is stressful too" abandons a medical history mid-way. Emergencies
  (self-harm, chest pain, breathing) skip the scoring entirely.
- **The voice never reads markup.** Replies are sanitised server-side rather
  than asking the model to comply — including tables, which now read as their
  cells instead of a stream of pipes.
- **Prompts live next to the thing they steer**, not in one big prompts file:
  the consultation protocol sits in `experts.py`, the vision prompts in
  `skills/vision.py`. You read a capability and its instructions together.

## What I would do next

- Move embeddings off the request path entirely (a queue, not a thread).
- Replace the keyword router with a small classifier trained on the traces —
  the data collection is already there.
- Per-skill budgets in the trace, so a slow turn points at the phase that
  cost the time rather than at the total.
