# Architecture

This document is the long version of the README: what each part does, why it
is shaped that way, and what the trade-off was. If you are here to understand
one thing, start with [the loop](#the-loop).

---

## The shape of it

 ```
                  browser (plain HTML/CSS/JS, one script per feature)
                                     │  fetch + X-Aurora-CSRF / SSE / <audio>
 ┌───────────────────────────────────┼────────────────────────────────────┐
 │  FastAPI                          ▼                                     │
 │   app.py   HTTP guard (auth + CSRF + cache-control headers)             │
 │   api/*    thin routers per feature, Pydantic schemas                   │
 │     │                                                                   │
 │     ├──▶  accounts.py ◀── otp.py (allowlist + 6-digit email/SMS/console)│
 │     │                 ◀── oauth.py (Google/Apple login + media links)   │
 │     │                 ◀── security.py (scrypt, Fernet, PKCE, rate limit)│
 │     │                                                                   │
 │     └──▶  agent.py       ← perceive · shortcut · route · retrieve ·     │
 │             │              compose · act · self-check · learn           │
 │     ┌───────┼──────────────┬─────────────┬──────────┐                   │
 │     ▼       ▼              ▼             ▼          ▼                   │
 │  router  planner.py     prompt          llm       memory                │
 │  experts↕ tools.py (14) (context)   (failover)   learning               │
 │         ↕ skills/* ─── what the tools actually run                      │
 │     └───────┴──────────────┴──────────────┴──────────┘                  │
 │                            ▼                                            │
 │                  db/ (all SQL, WAL, per-user scoped) → agent_memory.db  │
 └─────────────────────────────────────────────────────────────────────────┘
```

Dependencies point downwards only:

```
config → db → security → otp/oauth → accounts
      ↘ llm → experts/router → memory/learning → skills → tools → planner → prompt → agent → api → app
```

No cycles. That is not tidiness for its own sake: it is what lets you open
`skills/library.py` and understand it without holding the rest in your head.

---

## The loop

`aurora/agent.py`. One turn, always the same phases, each one writing to a
`Trace`.

### 1. perceive

`perceive(body)` turns a request into a `Turn`: the text, an optional camera
frame, an optional document, which expert they were talking to, whether
auto-routing is on. FastAPI has already validated the body — `ChatRequest`
for JSON, `ChatUpload` (the same fields plus a file) for `/api/chat/upload` —
so the endpoints do nothing but build the turn and hand it over.

### 2. shortcut — the phase most agents skip

```python
done = shortcut(turn, trace)
if done is not None:
    return done                      # no model was called
```

Two skills answer deterministically — but only for a *single* request. Two
in one sentence ("play X **and** remind me to Y") skip the shortcut and go to
the planner, which can do both. Before the planner existed that sentence was
answered by searching YouTube for all nine words.

- **reminders** — `parse_reminder` handles "tonight at 9", "in two hours",
  "tomorrow morning" with a regex and `datetime`. A language model is worse
  at this in every way that matters: slower, costlier, and occasionally
  confident about the wrong date. Determinism is the feature.
- **viewer** — "play X", "open Y", "search Z in Wikipedia" resolve to a
  payload the page renders itself.

Roughly a third of real turns end here. That is the difference between an
agent that plans and a wrapper that forwards everything to an LLM.

### 3. route

`route_expert(text, current, depth)` scores the message against each
specialist's term table, then applies hysteresis:

| guard | why |
|---|---|
| emergency override first | "there's no reason to live" scores zero for every expert. Crisis phrasing carries no keywords, so it is matched explicitly and routed before scoring happens at all. |
| floor | a weak match should not pull someone out of a consultation… |
| …but a *lower* floor at the front door | nothing is being interrupted on turn one, so "I have a fever" (one strong term) is enough to reach the health expert. This was a real bug: it used to be answered by the all-rounder. |
| growing margin with depth | the deeper the consultation, the more decisively a challenger must win. |
| aside markers | "…too", "also…", "by the way" mark a remark appended to the current subject, not a new one. |
| explicit topic change | "forget that, let's talk about training" resets both the margin and the floor. |

### 4. retrieve — planned, or guarded

Two ways to get context, and the trace always says which ran.

**Planned (the default).** `plan_steps()` shows the model its own agent's
tools, out of fourteen, and runs its choices:

```
 model ──asks for──▶ show_in_page {"request": "play beautiful now by zedd"}
   ▲                       │
   │                       ▼  1200ms  ✓ {"kind": "music", "say": "Playing …"}
   └───── observation ─────┘
 model ──asks for──▶ set_reminder {"subject": "stretch", "when": "in 20 minutes"}
   ▲                       │
   │                       ▼     2ms  ✓ {"ok": true, "spoken": "in 19 minutes"}
   └───── observation ─────┘
 model ── asks for nothing ──▶ planning done  (2 steps, 2.0s)
```

Four properties make this safe to leave running in a voice product:

| | |
|---|---|
| **Bounded** | `MAX_STEPS = 4`, `MAX_SECONDS = 12`, and a `stopped` reason on every result (`done` / `budget` / `timeout` / `unavailable` / `error`). |
| **Never raises** | A tool failure is an *observation* the model can read and react to ("no documents matched"), not an exception that ends the turn. |
| **Cannot reach across sessions** | `session_id` and `expert` are bound by the dispatcher, never accepted from the model. The schema is the whole interface. |
| **Degrades to the old path** | No tool-capable provider, a planner that is rate-limited, or `AURORA_PLANNER=0`: the guards below run instead, and the answering model is told no tool ran so it cannot claim one did. |

The planner *gathers*; it never writes the reply. Results are filed into the
same fields the guards would have filled — passages become citable sources,
a view payload becomes something the page plays — and the specialist streams
the answer from them.

**Guarded (the fallback).** Four sources, in a deliberate order:

1. **memory** — embedded, cosine-gated, with a lexical fallback when the
   embedding service is unavailable.
2. **the person's own documents** — searched *before* the web, because "what
   do my results say" means the file they uploaded. Getting this order wrong
   once put a sleep-deprivation article in front of someone's blood test.
3. **the web** — only when the question needs today. The guard is
   conservative on purpose: a needless search is a second of silence in a
   spoken conversation.
4. **reference images** — fetched on a background thread so the first token
   is never delayed; if they are still loading when the reply ends, they
   arrive as a later event and the page attaches them under the answer.

### 5. compose

`prompt.build_system_instruction` is the whole context-engineering step in
one readable function: persona, protocol, relevant memories (with strict
framing so they are never recited back or mistaken for the present turn),
any advice withdrawn this turn, retrieved sources numbered off **one** list
(documents first — two blocks each numbering from `[1]` makes every citation
a coin toss), then the learned rules.

### 6. act

`candidate_models()` builds the chain: the expert's preferred model, then
the rest by measured latency, skipping anything currently rate-limited.
`stream_reply()` tries each in turn, and a failure *before any text has been
emitted* is invisible — it restarts on the next model. Once a token has been
sent the chain stops, because you cannot restart a reply without repeating
it.

`respond()` (the whole reply at once) and `stream()` (as it is written) share
every step but this one, and build their final payload with the same
`answer_payload()`.

### 7. learn

The turn is logged first, then mined — in that order, so the miner sees the
exchange it is mining. Memory extraction and standing-advice mining run on
background threads and at most every few turns; a reaction in this turn
("that worked", "no, I said…") adjusts the confidence of the rules that were
active on the *previous* one.

### Checked before it is finished

`critic.py`. A reply built on sources or tool results is compared with them
by one fast model call, which flags only two things: a statement the evidence
contradicts, and a claim to have found or done something the evidence does
not show ("your vitamin D is 42" when the report says 18; "here is your meme"
when `make_meme` failed). A flagged reply is not rewritten silently — Aurora
adds "One correction: …" and says it, and the trace records the problem.

Three limits keep it honest about its own cost: replies with nothing to check
against are not checked, the check runs in a background thread with a
six-second deadline so it can never hold a reply up, and a verdict without a
correction is thrown away.

### Connectors: web search on every question

`connectors.py` holds the connectors a person can switch on; their state is
one row each in the `connectors` table. There is one so far, **Web search**.
Normally the web is searched only when a question needs today (the guard
above, or the planner's `search_web`). With the connector on, every question
is searched: `retrieve_steps` calls `web_connector()`, which yields a "Searching
the web" event for the page, runs the same `gather_sources()` search, and
adds the results to the turn's sources, so they are cited and self-checked
like any other. It skips a turn that has already searched, and scheduled
check-ins. No account is needed: DuckDuckGo and Wikipedia by default, Brave or
Tavily when a key is set.

(Why not Google itself: Google's Custom Search API is closed to new customers
and ends on 1 January 2027, and Gemini's Grounding with Google Search is not
on the free tier, and its terms require its answer to be shown unmodified.)

### A turn with nobody talking: goals and the scheduler

"Check in with me every Sunday about my sleep" is a *goal*
(`skills/goals.py`). Its schedule is parsed locally, like a reminder's time,
and it belongs to whichever specialist has been handling the conversation.

`scheduler.py` is an asyncio task started in the app's lifespan. Once a
minute it runs any goal whose time has come through `agent.check_in()` — the
same route, retrieve, compose and check steps as a reply, so a check-in can
search the web or read memories — and stores the message in the goal. The
page asks every minute, shows a waiting check-in in the conversation, and
files it there, so the person's answer has the context.

| limit | why |
|---|---|
| at most 10 active goals, never more than hourly | an agent that acts on its own must stay cheap and quiet |
| one goal runs at a time | a check-in calls models; ten at once would hit a free tier's rate limit |
| a failed run retries in 30 minutes, and stops after 5 failures | a broken goal must not spend quota forever |
| a missed run (the app was closed) runs once, not once per missed day | a week away should not produce seven check-ins |
| a check-in may only look things up | it cannot create goals, reminders or files — or "every morning tell me the news" could schedule itself again |

---

## The parts

### `llm.py` — three providers, one client

Gemini, Groq and OpenRouter all speak the OpenAI chat format (Gemini through
its OpenAI-compatible endpoint), so one SDK talks to all three: `PROVIDERS`
holds each one's base URL and key name, and `client(provider)` returns a
cached `OpenAI` client. Messages are built with `llm.user(text, image=...)`
and `llm.assistant(text)`; a picture or a PDF travels as a base64 data URL.
Embeddings (`gemini-embedding-001`, 768 dimensions) use the same client.
`CATALOG` carries measured latency ranks. `strip_reasoning` exists because
some open models emit `<think>` blocks that must never reach a person's ears.

The interesting decision is where failover lives: **below** the agent. The
agent asks for a model and gets text back; retries, dead-model tracking and
quota accounting are the layer's business, not the loop's.

### `memory.py` — recall, not storage

Storage is easy; deciding what is *relevant to this message* is the job.
Memories are embedded and gated on cosine similarity, with the gate tuned
upwards after a lab result from one conversation leaked into a dinner
question in another. Reconciliation matters as much: without it, "I'm
vegetarian" and "I eat chicken now" both sit in the context and the model
picks one at random.

### `learning.py` — correction becomes rule

A complaint triggers a reflection pass that synthesises a candidate rule;
rules have confidence, get reinforced when they are active on a turn that
goes well, and decay out of the active set when they do not. The active set
is capped — an agent carrying forty rules into every prompt is not learning,
it is accumulating.

### `skills/authoring.py` and `skills/imaging.py` — the makers

Quill and Iris are the only agents that produce *files*. Both are local:
fpdf2 and python-docx for documents, pypdf for page edits, Pillow for memes,
crops and GIFs. A made file goes into a bounded temp store that sweeps
itself and is served at `/api/files/{id}` — an artefact of a conversation,
not a filing cabinet.

Markdown is the interchange format: the model writes headings, paragraphs,
bullets and tables, and one renderer turns the same content into PDF, Word
or Markdown. Two details worth knowing:

- **Nothing becomes a "?" on the page.** Core PDF fonts are Latin-1; a
  non-breaking hyphen used to print as "Water Cycle for 10?Year?Olds". Text
  is swapped, then decomposed, then dropped — in that order.
- **The reply describes the file that exists.** The tool result carries
  what the document actually contains (sections, tables, no images), after
  an early reply called a text-only PDF "illustrated".

Iris never invents an image from a description — there is no model here
that can, and promising it would be found out in one turn. She works from
the picture the conversation already has, which the server remembers when
it arrives (a camera frame, an upload, whatever is open in the Studio).

### `tools.py` — the contract with the model

Fourteen tools, each a JSON schema the model sees and a Python function it does
not. Three rules hold here and they are what make a tool loop safe to run:
the schema is the whole interface (no session ids, no handles — those are
bound by the dispatcher from trusted state); a tool never raises into the
loop (a failure comes back as something the model can read and react to);
and nothing outward-facing happens here (the tools read, search and prepare;
anything that leaves the machine is still confirmed in the page).

Two are worth singling out.

`set_reminder` takes the person's *words* for the time — "in twenty minutes"
— and hands them to the deterministic parser. The model extracts, the code
computes. That is the hybrid this whole project argues for, in six lines.

`ask_specialist` is what makes the five personas five *agents*. Each carries
its own tool allowlist (`AGENT_TOOLS`) and its own model chain
(`EXPERT_MODELS`), and can put one question to another:

```
  Vita (health)  ──ask_specialist(fitness, "protein while recovering?")──▶  Forge
                 ◀──────────  "1.5 g/kg, about 105 g, split 3–4 meals"  ──────
  Vita writes the reply in its own voice, using Forge's number
```

A delegated consult is a **leaf**: the specialist gets its persona and its
model but no tools, and cannot delegate again. It is also given a different
frame — persona *without* the consultation protocol, because `PROTOCOLS` is a
script for talking to a person ("gather first, one question at a time") and
it made peers answer a colleague with "what is your height and weight?",
which helps nobody.

### `skills/` — capability, registered

Each module is one capability behind a plain function, and
`skills/__init__.py` is the registry the agent, `/api/skills` and this
document all read. A skill declares its `kind`:

- **deterministic** — never calls a model (reminders, viewer)
- **retrieval** — fetches context for the model to ground on (library, web,
  references, memory)
- **generative** — calls a model itself (vision, documents, standing advice,
  handover)

The honest accounting matters. "Ten skills" sounds like ten model calls; the
registry shows that two cost nothing and four only ever add context.

### `skills/vision.py` — three passes, not one

Asking a vision model "where is the mouse?" gets a confident, wrong box.
What works: a **grid** pass over an overlaid coordinate grid, a **refine**
pass on the crop, and a **verify** pass that is allowed to say no. Slower,
and right — and when it is not sure it says so, which the single-pass
version never did.

### `voice.py` — sanitise, don't ask

Every reply is spoken, so markdown is stripped server-side. Asking the model
not to use markdown works most of the time, and "most of the time" means a
voice reading asterisks aloud to somebody.

---

### `static/` — the page

Plain HTML, CSS and JavaScript: no framework, and nothing to build to run it.
`index.html` is the markup; `app.css` the design (themes are CSS variables,
so light and dark are one set of rules); `tailwind.css` the utility classes,
compiled once so nothing is fetched from a CDN. `js/` has one script per
feature, loaded in order, each using what the ones before it define:
`chat.js` sends a turn and reads the streamed reply, `controls.js` wires the
composer and the "+" menu, `sidebar.js` the chat list, `space.js` the
Reminders & memory sheet, `speech.js` and `voice.js` listening and speaking,
and `main.js` starts it all.

### `api/` and `schemas.py` — plain FastAPI

One small router per feature (`chat`, `speech`, `vision`, `player`, `files`,
`library`, `reminders`, `standing`, `sessions`, `memory`, `learning`,
`system`), each tagged so `/docs` is grouped the same way. Every request body
is a Pydantic model in `schemas.py`, so a missing or mistyped field is a 422
before the endpoint runs. An endpoint validates, calls one function, and
returns what it got.

---

## Data

One SQLite file, `agent_memory.db`, and every SQL statement in the project
lives in the `aurora/db/` package, one file per table:

| file | table | holds |
|---|---|---|
| `db/sessions.py` | `chat_sessions`, `conversation_history` | transcripts |
| `db/memories.py` | `memories` | durable facts, with embeddings |
| `db/rules.py` | `agent_rules`, `learning_signals` | learned rules and the evidence for them |
| `db/reminders.py` | `reminders` | parsed reminders |
| `db/documents.py` | `documents`, `doc_chunks` | the library, chunked for retrieval |
| `db/standing.py` | `standing_advice` | the ledger, with what would invalidate each item |
| `db/goals.py` | `goals` | follow-ups: the schedule, the next run, a check-in waiting to be shown |
| `db/connectors.py` | `connectors` | which connectors are switched on |
| `db/quota.py` | `quota_usage` | requests and tokens per model per day |

`db/core.py` has four helpers — `rows`, `row`, `run` and `transaction` — over
one connection guarded by one lock, and every function returns plain dicts,
so callers read like ordinary Python: `db.sessions.history(session_id, 12)`.
`db/schema.py` creates the tables; the migration story is `init_db()` adding
columns it finds missing. For a single-user agent that is the right amount
of database.

---

## Privacy and platform

No OS automation anywhere — no shell, no AppleScript, no screen capture. An
action is a payload the page renders: a player, a site, an `.ics` file to
save, a `mailto:` link. That is why there is never a permission prompt and
why the same build behaves identically on macOS, Windows, Android and iOS.
Anything outward-facing (a calendar event, a draft message) is confirmed
before it happens, and only the person's own words can trigger an action —
never text the agent read on a page.

---

## Testing, and scoring

Two different questions, kept apart on purpose.

**Tests** ask *does the machinery work* — **226** tests across unit, API, auth, OTP/OAuth security, isolation, planner, critic, and agent loop, no network, ~6s:

```bash
.venv/bin/python -m pytest tests/ -q
```

### Authentication, Verification & Tenant Isolation Architecture

Aurora uses a **fail-closed, single-capsule 2-step authentication flow**:

1. **Step 1 (Identity Claim)**: User provides an email, mobile number, or authenticates with Google/Apple OAuth (`aurora/oauth.py`).
2. **Allowlist Gate (`aurora/otp.py`)**: Only emails matching `AURORA_AUTHORIZED_EMAILS` / `authorized_emails` or phones matching `AURORA_AUTHORIZED_PHONES` / `authorized_phones` pass (`403 Forbidden` otherwise). Even after Google or Apple verifies an identity, unauthorized accounts are stopped before any session is created.
3. **Step 2 (Mandatory 6-Digit Verification Code)**: Every entry requires a short-lived hashed 6-digit OTP (`SMTP_*`, Twilio SMS `TWILIO_*`, or local Aurora server console fallback), rate-limited to prevent brute-force guessing.
4. **HttpOnly Sessions + CSRF + Per-User Isolation**: Verified logins receive an HttpOnly session cookie (stored as a SHA-256 digest in SQLite) and an `X-Aurora-CSRF` token checked in middleware on all mutating `/api/*` calls. Every user table (`chat_sessions`, `conversation_history`, `memories`, `reminders`, `goals`, `documents`, `standing_advice`, `agent_rules`, `learning_signals`, `user_connectors`) filters cleanly by `user_id`.

They cover the decisions that fail *quietly*: routing (including every case
that was once wrong), the deterministic skills, the grounding guards, the
voice sanitiser, the loop's phase order, model failover, and that every
router is still mounted. The planner is tested against a scripted model
(`tests/test_planner.py`) — multi-step chaining, the step budget, unknown
tools, malformed arguments, a provider that dies mid-loop — because a loop
whose behaviour is otherwise a sample from a distribution is not testable
any other way. `conftest.py` points `AURORA_TEST_DB` at a temp file
before `aurora` is imported, so a test run cannot touch real data, and turns
off the background memory miners, so it cannot reach a model either — the
suite passes with the network blocked.

The most valuable assertion in the suite is a negative one:

```python
def test_a_reminder_never_reaches_a_model(monkeypatch):
    monkeypatch.setattr(agent, "generate", lambda *a, **k: called.append(1))
    ...
    assert called == []
```

**Evals** ask a different question — *does the agent make the right call?*
That is not a pass/fail on one input; it is an accuracy over many, and it
moves when a prompt changes and no code did.

```bash
.venv/bin/python -m evals.run --live
```

```
ROUTING       26/26   100%      which specialist takes this turn
DISPATCH      13/13   100%      one plain request, or does it need a plan
GROUNDING     13/13   100%      web, documents, reference images — or none
TIMES           7/7   100%      what "tonight at nine" resolves to
SCHEDULES       6/6   100%      what "every Sunday evening" resolves to
TOOLS (live)  17/18    94%      which tools the planning model reaches for
TOTAL         82/83    99%
```

The one live miss varies between runs: the health agent sometimes looks up
the protein question itself instead of asking the fitness specialist.

The offline sections are deterministic and run in about a second. The live
section is not — a model choosing tools is a sample, not a function — so it
is run and reported separately. Mixing the two produces a number you cannot
trust.

The suite paid for itself on the first run: it caught a margin rule that kept
"my back has been aching for a week" with the all-rounder, a mindfulness
expert with no vocabulary for sleep, and `in twenty minutes` parsing as no
time at all. Every case carrying a `why` in `evals/scenarios.py` is one that
was wrong at some point — a suite made of things that never broke measures
nothing.

---

## Trade-offs I would defend

| decision | cost | why anyway |
|---|---|---|
| Model-driven tool loop **and** deterministic shortcuts | two paths to reason about | a single plain request is a millisecond on the fast path; a compound one needs a planner. Doing only the first gets "play X and remind me" wrong; doing only the second pays 600ms to be told "hi" needs no tools. |
| Planner on a fast model, answer on the expert's | a second model in the turn | tool choice is an easy call and latency is a feature; persona and protocol stay with the specialist. |
| Agents delegate one level, never recursively | a specialist cannot chase a follow-up | a second opinion does not need to go shopping to be useful, and depth is where loops and latency live. |
| Per-agent tool allowlists | five lists to maintain | a mindfulness coach reading someone's medical documents is a bug, not a feature — and fourteen schemas in every prompt, most of them irrelevant, is slower for no gain. |
| Keyword router, not a classifier | needs hand-tuning | transparent, instant, free, and every decision is explainable in a trace. The traces are the training set for the classifier that replaces it. |
| SQLite, one file | no concurrent writers | it is a single-user agent; the whole memory is inspectable with one tool. |
| Deterministic skills first | more code than "let the model decide" | a third of turns get faster, free and unhallucinatable. |
| Prompts beside their capability | no single prompt registry | you read a capability and its instructions together, and they change together. |
| Server-side markdown stripping | duplicates a model instruction | the model complies most of the time; a voice agent needs always. |
| Streaming as the default path | two code paths (buffered and streamed) | it hides the neural-TTS round trip inside generation time instead of adding to it. |
| A scheduler inside the server, not a job queue | goals only run while Aurora is running | nothing to install or operate, and nothing acts on a person's behalf while they have Aurora closed. |
| Self-check only on grounded replies | ungrounded answers are not checked | a claim can only be checked against evidence; checking chit-chat would cost a model call to learn nothing. |
