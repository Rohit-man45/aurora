# Aurora

A multimodal voice agent you talk to. It plans each turn — choosing and
calling its own tools — hands work to six specialist agents behind a single
visible one, remembers what
matters about you across sessions, grounds answers in your own documents or
the live web, and answers a good number of turns without calling a language
model at all.

FastAPI + SQLite on the server; a plain HTML, CSS and JavaScript page in the
browser, with no framework and no build step to run it.
No accounts, no cloud database, no OS permissions.

```bash
cp .env.example .env          # add one free API key
./run.sh                      # http://localhost:8000
```

---

## What it does

| | |
|---|---|
| **One agent, six behind her** | You talk to Aurora. Health, fitness, mindfulness and teaching specialists lead consultations when needed — each with a persona *and* a protocol (gather, assess, act, escalate), so "I have a fever" is met with a question, not a lecture — and two makers write documents and edit pictures. |
| **Memory that reconciles** | Durable facts are extracted from conversations, embedded, and recalled only when relevant. A new fact supersedes the old one instead of piling up beside it. |
| **Learns from correction** | A complaint becomes a reflection, a reflection becomes a rule, and rules that keep proving useful are reinforced while the rest decay. |
| **Grounded answers** | Your uploaded documents are searched before the web, and the web only when the question actually needs today. Sources are numbered off one list and cited. |
| **Standing advice** | A ledger of what the agent has committed you to, re-examined when new evidence arrives — and a withdrawal has to quote the evidence that invalidated it. |
| **Vision** | Describe, read, detect, and locate — the last with a grid → refine → verify pass, because a single "where is it?" prompt answers confidently and wrongly. |
| **Browser-native actions** | "Play X", "open Y", "add this to my calendar" become things the page shows itself. Nothing touches the operating system, so it behaves identically on macOS, Windows, Android and iOS. |
| **Voice both ways** | Web Speech in, neural TTS out, streamed so the first sentence is spoken while the rest is still being written. |
| **Follows up by itself** | "Check in with me every Sunday about my sleep" becomes a goal. A scheduler inside the server runs it when the time comes — through the same agent loop, with tools and memory — and the check-in is waiting in the page, picking up what you said last time. |
| **Checks its own answers** | A reply built on sources or tool results is checked against them before it counts as done. A number that is not in your report, or "here is your meme" when none was made, is corrected out loud. |
| **Connectors** | Switch on **Web search** (the + menu or Settings) and every question is searched and cited, with no account needed: DuckDuckGo and Wikipedia, or Brave/Tavily when a key is set. Built so more connectors are one entry each. |
| **Tool use, decided by the model** | Fifteen tools as JSON schemas; the model picks them, reads the results and decides again, up to four steps. "Play X and remind me to stretch" is two tools in an order nobody hard-coded. |
| **Makes things, not just answers** | Ask for a PDF, a Word file, a meme, a square crop for a profile picture — Quill and Iris make it, and the reply carries a download card. Nothing leaves the machine. |
| **Agents that consult each other** | Each specialist carries its own tools and its own model chain, and can put a question to another mid-turn: ask Vita about a fever *and* protein, and Forge answers the protein half. |
| **Scored, not asserted** | `evals/` prints an accuracy per decision — routing, dispatch, grounding, time, schedules, tool choice. 83 cases. |

---

## The agent loop

Every turn runs the same phases ([`aurora/agent.py`](aurora/agent.py)):

```
        ┌───────────┐
input → │ perceive  │  text, a camera frame, a document → Turn
        ├───────────┤
        │ shortcut  │  one plain request? answered with no model call at all
        ├───────────┤
        │  route    │  which specialist, which model  (hysteresis + emergency override)
        ├───────────┤
        │ retrieve  │  ┌─ plan ─────────────────────────────────┐
        │           │  │ the model picks tools, calls them,     │
        │           │  │ reads the results, decides again  ×4   │
        │           │  └────────────────────────────────────────┘
        ├───────────┤
        │  compose  │  persona + protocol + context → one system instruction
        ├───────────┤
        │   act     │  stream tokens, falling through a model chain on failure
        ├───────────┤
        │  check    │  a grounded reply is checked against its evidence
        ├───────────┤
        │  learn    │  log the turn, mine memories, record what was committed to
        └───────────┘
```

The same loop also runs with nobody talking: `check_in()` is started by
[`aurora/scheduler.py`](aurora/scheduler.py) when a goal's time comes.

### The planner ([`aurora/planner.py`](aurora/planner.py))

Fifteen tools are described to the model as JSON schemas
([`aurora/tools.py`](aurora/tools.py)); it chooses which to call, sees the
results, and decides again — up to four steps or twelve seconds.

```
"play beautiful now by zedd and remind me to stretch in 20 minutes"

  tool  show_in_page  {"request": "play beautiful now by zedd"}   1200ms ✓
  tool  set_reminder  {"subject": "stretch", "when": "in 20 minutes"}  2ms ✓
  →  the song plays, the reminder is set, the reply mentions both
                                                        2.8s end to end
```

One sentence, two tools, in an order nobody hard-coded. That compound case
was silently *wrong* before the planner existed — the pattern matcher took
the whole string and searched YouTube for "beautiful now by zedd and remind
me to stretch in 20 minutes".

Three decisions in it worth defending:

- **The planner gathers; the expert speaks.** The loop stops as soon as the
  model wants no more tools — it never writes the reply. The answer is still
  streamed by the specialist with the observations in context, so persona,
  protocol and voice latency are unchanged.
- **It runs on a fast model, not the best one.** Picking `search_documents`
  over `search_web` is an easy call; a 600ms model makes it as well as a 2s one.
- **It is bounded.** `MAX_STEPS = 4`, a wall clock, and every call in the
  trace. "What stops it looping?" should have a number as its answer.

The cost is honest: **~600ms on turns that need no tools.** `AURORA_PLANNER=0`
turns it off if you want to hear the difference.

### One agent you talk to, six that work for her

Only **Aurora** is visible. The other six carry their own tools and their
own model chains, and appear only while they are working — a line above the
reply that says who is doing what, the way Gemini shows its tools:

```
  ⟳  Calling Quill · Documents & PDFs…        ← while it runs
  ✓  Called Quill · Documents & PDFs  0.2s    ← kept in the transcript
     I've made your beach-trip packing checklist.
     ┌──────────────────────────────────────────────┐
     │ ▣ beach-trip-packing-checklist.pdf  [Download]│
     └──────────────────────────────────────────────┘
```

| agent | what it does | how it is reached |
|---|---|---|
| **Aurora** · all-rounder | talks to you; plans every turn | always |
| Vita · health | consultations: gather, assess, act, escalate | leads when the conversation is medical |
| Forge · fitness | training, nutrition | leads, or is consulted |
| Sol · mindfulness | stress, sleep, anxiety | leads, or is consulted |
| Kepler · teacher | explanations, worksheets | leads, or is consulted |
| **Quill** · documents | writes PDFs, Word files, Markdown; edits uploaded PDFs | tool only — never takes the conversation |
| **Iris** · images | memes, crops to a named shape, GIFs | tool only — never takes the conversation |

The split matters. The four conversational specialists may *lead* a
consultation — a medical history should not be abandoned because work came
up — and Aurora shows "with Vita" under her name when one is. The two
**makers** never lead: asking for a PDF is still talking to Aurora, who asks
Quill to write it. (That was a real bug: "pdf" scored 5 in the router and
handed the whole session to the document writer.)

Each agent carries its own toolbox — a mindfulness coach has no business
reading somebody's medical documents — but **making things is everyone's**:
a teacher asked for a worksheet must be able to call Quill. Without that,
Kepler guessed at `make_document`'s schema, sent `content` instead of
`markdown`, and the PDF was never written.

`ask_specialist` is how one agent consults another inside one turn:

```
[Vita] "i have a fever — and how much protein should i be eating while i recover"

  tool  ask_specialist {"specialist": "fitness", "question": "How much protein …"}
  ←     Forge: "about 1.5 g per kg per day — roughly 105 g for a 70 kg adult"
  →     Vita writes the reply in its own voice, using Forge's number
```

A delegated consult is a **leaf**: persona and model, but no tools and no
further delegation. One agent calling another that calls another is where
loops and latency live.

**Not every turn needs a model at all.** `shortcut()` runs before the planner.
A single plain "remind me tonight at 9" is a regex and a `datetime` — about a
millisecond, no tokens, no chance of a wrong date. Two requests in one
sentence go to the planner instead; one request takes the fast path.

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
  access.py       the optional access key for a public deployment
  connectors.py   outside services you switch on (web search, for now)
  scheduler.py    Aurora's own clock: runs due goals once a minute, inside the server
  critic.py       the self-check on grounded replies
  db/             all the SQL: one small file per table (sessions, rules,
                  memories, documents, reminders, standing, quota)
  llm.py          one OpenAI client for Gemini, Groq and OpenRouter, with failover
  experts.py      the seven agents and their protocols
  router.py       who answers this turn
  memory.py       semantic memory: embed, recall, reconcile, decay
  learning.py     corrections → rules
  prompt.py       how the system instruction is assembled
  agent.py        the loop
  tools.py        the 15 tools the model can call, and which agent carries which
  planner.py      the tool-calling loop: decide → call → observe → decide
  skills/         authoring (PDF/Word) · imaging (memes, crops, GIFs)
                  reminders · goals · viewer · library · web · references
                  vision · documents · standing advice · handover
  schemas.py      a Pydantic model for every request body
  api/            one small router per feature: chat · speech · vision · player ·
                  files · library · reminders · goals · connectors · standing ·
                  sessions · memory · learning · system
  app.py          create_app()
static/
  index.html      the page: sidebar, top bar, conversation, composer
  app.css         the design: themes, the frame, the viewer, the studio
  tailwind.css    utility classes, compiled once (nothing is fetched from a CDN)
  js/             one plain script per feature, loaded in order:
                  core · visualizer · audio · telemetry · chat · settings ·
                  sidebar · connectors · speech · viewer · space · studio ·
                  voice · camera · controls · main
tests/            205 tests, no network, ~2s
evals/            83 scored decisions: routing, dispatch, grounding, time, schedules, tools
```

Layers point one way only: `config → db → llm → experts/router →
memory/learning → skills → tools → planner → prompt → agent → api → app`. There are no import
cycles, which is what makes it possible to read any one file on its own.

---

## Running it

```bash
./run.sh                             # macOS / Linux
run.bat                              # Windows
.venv/bin/python -m pytest -q        # 205 tests, offline, ~2s
.venv/bin/python -m evals.run        # the scorecard, offline
.venv/bin/python -m evals.run --live # …including the planner's tool choices
```

```
ROUTING       26/26   100%          DISPATCH    13/13   100%
GROUNDING     13/13   100%          TIMES         7/7   100%
SCHEDULES      6/6    100%          TOOLS (live) 17/18    94%
                                    TOTAL        82/83    99%
```

Tests prove the machinery works; evals ask whether the agent makes the right
*call* — a thing that moves when a prompt changes and no code did. Every
case in `evals/scenarios.py` that carries a `why` is one that was wrong at
some point; a suite made of things that never broke measures nothing.

One free key in `.env` is enough — Gemini, Groq or OpenRouter. Add more than
one and the model chain simply gets deeper: when a provider rate-limits, the
next one takes the turn and the person never sees it.

| Endpoint | |
|---|---|
| `POST /api/chat` | one turn, answered in full |
| `POST /api/chat/stream` | one turn, streamed as server-sent events |
| `POST /api/chat/upload` | one turn with a file attached (form data) |
| `GET /api/trace` | what the agent decided, last 10 turns |
| `GET /api/skills` | the capability registry, and the tools the model is offered |
| `GET /api/health` | readiness, active engine, provider status |
| `GET /docs` | the generated OpenAPI browser, grouped by feature |

---

## How a request moves through the backend

Plain FastAPI, in four layers, each calling only the one below it:

```
api/reminders.py     @router.post("/api/reminders")  def add_reminder(req: ReminderRequest)
      │              FastAPI has already validated the body against the Pydantic model
      ▼
skills/reminders.py  reminder_add(subject, due_at, expert, session_id)     the logic
      │
      ▼
db/reminders.py      db.reminders.add(...)   →   INSERT INTO reminders ...  the SQL
      │
      ▼
agent_memory.db      one SQLite file
```

A conversation turn is the same shape with the agent in the middle:
`api/chat.py` builds a `Turn` from the `ChatRequest` and calls
`agent.respond(turn)` or `agent.stream(turn)`.

## Running it somewhere else

```bash
docker build -t aurora .
docker run -p 8000:8000 --env-file .env -v aurora-data:/data aurora
```

The database lives on the `aurora-data` volume, so it survives a new image.
Before putting Aurora on a public address, set `AURORA_ACCESS_KEY` in `.env`:
the page then asks for the key once, and every `/api/` route is closed
without it (`aurora/access.py`), so nobody else can spend your API quota
or read your conversations. Every response also carries `nosniff`,
`SAMEORIGIN` framing and a strict referrer policy.

## Using it

The page works like other chat apps. Type in the box, or tap the microphone
and talk; Aurora answers out loud (the status above the box, or Esc, stops
her). The **+** button uploads a file, takes a photo, opens the image studio,
saves a document to your library, or switches **Web search** on, so that
every question is searched on the web and the answer cites what it found. Your chats are in the sidebar, grouped
by day; **Reminders & memory** holds reminders, follow-ups, your library,
standing advice, and what Aurora remembers and has learned. Settings has a
**Show technical details** switch that puts tokens, latency and requests
left on screen, which is handy for a demo.

Shortcuts: ⌘/Ctrl + Shift + O for a new chat, / to jump to the message box,
Enter to send, Shift + Enter for a new line.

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
  the data collection is already there, and the eval suite is the scoreboard
  to prove it is better before it ships.
- Response models for the endpoints whose shape is fixed, so `/docs` shows
  what comes back as well as what goes in.
- Goals that change course: a follow-up that notices "still five hours a
  night, three weeks running" and suggests something different, rather than
  asking the same question each time.

---

## Contributors

- **[Rohit-man45](https://github.com/Rohit-man45)**
- **[Cerigx5](https://github.com/Cerigx5)**
