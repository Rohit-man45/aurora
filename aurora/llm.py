"""The model layer: providers, the catalogue, and failover.

One call site (`generate` / `stream_model`) hides three providers behind an
OpenAI-shaped interface plus Gemini's own SDK. `candidate_models` builds the
chain to try — the expert's preferred model first, then by measured latency,
skipping anything rate-limited — so a 429 is invisible to the person."""

from __future__ import annotations

import base64
import datetime as dt
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException

from aurora.config import DAILY_QUOTA, DEFAULT_MODEL, PROVIDER_QUOTA
from aurora.db import _conn, _db_lock


def bump_quota(model: str, tokens: int) -> Dict[str, int]:
    day = dt.date.today().isoformat()
    with _db_lock:
        _conn.execute(
            "INSERT INTO quota_usage (model, day, requests, tokens) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(model, day) DO UPDATE SET "
            "requests = requests + 1, tokens = tokens + excluded.tokens",
            (model, day, tokens),
        )
        _conn.commit()
        row = _conn.execute(
            "SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
            (model, day),
        ).fetchone()
    used = int(row["requests"]) if row else 0
    # The live payload must use the same per-provider ceiling the snapshot does,
    # or the HUD ring reads a Groq model against Gemini's 20-a-day limit.
    limit = PROVIDER_QUOTA.get(split_ref(model)[0], DAILY_QUOTA)
    return {
        "model": model,
        "requests_used": used,
        "requests_limit": limit,
        "requests_remaining": max(0, limit - used),
        "tokens_today": int(row["tokens"]) if row else 0,
    }


def quota_snapshot(model: str) -> Dict[str, Any]:
    day = dt.date.today().isoformat()
    with _db_lock:
        row = _conn.execute(
            "SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
            (model, day),
        ).fetchone()
    used = int(row["requests"]) if row else 0
    dead = is_exhausted(model)
    limit = PROVIDER_QUOTA.get(split_ref(model)[0], DAILY_QUOTA)
    return {
        "model": model,
        "requests_limit": limit,
        "requests_used": used,
        # Once the provider refuses, remaining is zero regardless of the local count.
        "requests_remaining": 0 if dead else max(0, limit - used),
        "exhausted": dead,
        "tokens_today": int(row["tokens"]) if row else 0,
    }


# --------------------------------------------------------------------------- #
# Gemini client
# --------------------------------------------------------------------------- #

_client: Any = None
_model_cache: Tuple[float, List[Dict[str, str]]] = (0.0, [])

# models.list() happily advertises models that 404 on generateContent (every ID
# this project originally shipped with is in that state). Rather than burn daily
# quota pre-probing all of them, the selector learns which are dead from real
# failures and prunes them.
_dead_models: set = set()

# Models Google has refused today, keyed by ISO date. This is the real quota
# signal — the local request counter only knows about calls this app made,
# so it drifts from Google's view the moment anything else uses the key.
_exhausted: Dict[str, set] = {}


def mark_exhausted(model: str) -> None:
    _exhausted.setdefault(dt.date.today().isoformat(), set()).add(model)


def is_exhausted(model: str) -> bool:
    return model in _exhausted.get(dt.date.today().isoformat(), set())


def next_available_model(exclude: Optional[str] = None) -> Optional[str]:
    """The next model that is neither retired nor known-exhausted today."""
    try:
        for entry in list_models():
            mid = entry["id"]
            if mid == exclude or is_exhausted(mid) or mid in _dead_models:
                continue
            return mid
    except Exception:
        pass
    return None


def get_client() -> Any:
    global _client
    if _client is not None:
        return _client
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail=(
                "GEMINI_API_KEY is not set. Copy .env.example to .env and add your "
                "key, or run: export GEMINI_API_KEY=..."
            ),
        )
    try:
        from google import genai

        _client = genai.Client(api_key=api_key)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - depends on local install
        raise HTTPException(
            status_code=503, detail=f"Could not initialise the Gemini client: {exc}"
        ) from exc
    return _client


def _types() -> Any:
    from google.genai import types

    return types


def _model_cache_invalidate() -> None:
    global _model_cache
    _model_cache = (0.0, [])


def pretty_model(name: str) -> str:
    """Human label for a model reference from any provider."""
    head, sep, rest = name.partition(":")
    if sep and head in PROVIDERS:
        tail = rest.split("/")[-1].removesuffix(":free")
        return f"{PROVIDERS[head]['label']} · {tail}"
    return " ".join(w.capitalize() for w in name.replace("models/", "").split("-"))


def list_models(force: bool = False) -> List[Dict[str, str]]:
    """Live model list for the selector. Hardcoding IDs here ages badly — every
    model this project originally targeted has since been retired."""
    global _model_cache
    ts, cached = _model_cache
    if cached and not force and (time.time() - ts) < 600:
        return cached

    client = get_client()
    out: List[Dict[str, str]] = []
    try:
        for m in client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            # Chat-capable text/multimodal families only.
            if not name.startswith("gemini"):
                continue
            if any(k in name for k in ("embedding", "tts", "image", "transcribe",
                                       "computer-use", "robotics")):
                continue
            if name in _dead_models:
                continue
            out.append({"id": name, "label": pretty_model(name)})
    except Exception as exc:  # pragma: no cover - network dependent
        raise HTTPException(
            status_code=502, detail=f"Could not list models: {str(exc)[:200]}"
        ) from exc

    def rank(entry: Dict[str, str]) -> Tuple[int, str]:
        n = entry["id"]
        if n.endswith("-latest"):
            return (0, n)
        if "preview" in n:
            return (2, n)
        return (1, n)

    out.sort(key=rank)
    _model_cache = (time.time(), out)
    return out

# --------------------------------------------------------------------------- #
# Multi-provider model layer
#
# Aurora runs on free tiers only. No single free tier is both fast enough for
# voice and generous enough for daily use, so the app pools three of them and
# fails over between them silently. Keys are optional: a provider whose key is
# absent is simply skipped, so the app still runs on Gemini alone.
# --------------------------------------------------------------------------- #

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "env": "GEMINI_API_KEY",
        "base_url": None,
        "label": "Google AI Studio",
        "keys_url": "https://aistudio.google.com/apikey",
    },
    "groq": {
        "env": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
        "label": "Groq",
        "keys_url": "https://console.groq.com/keys",
    },
    "openrouter": {
        "env": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
        "label": "OpenRouter",
        "keys_url": "https://openrouter.ai/keys",
    },
}

# Free models, verified against each provider's live catalogue.
# rank: lower is faster. Groq's free tier is the fastest inference available
# anywhere at $0 (1,000 requests/day per model) but every free chat model there
# is text-only, so vision always lands on OpenRouter or Gemini.
CATALOG: Dict[str, Dict[str, Any]] = {
    # Ranks are measured first-token latency on this project's own key, not
    # guesses from parameter counts. Groq is where the speed is; every free
    # chat model there is text-only, so camera turns route to Gemini.
    "groq:qwen/qwen3.8-27b":                            {"vision": False, "json": True, "tools": False, "rank": 0},   # 434ms
    "groq:openai/gpt-oss-20b":                          {"vision": False, "json": True, "tools": True,  "rank": 1},   # 598ms
    "groq:openai/gpt-oss-120b":                         {"vision": False, "json": True, "tools": True,  "rank": 3},   # 1443ms, strongest
    # Ranked past GEMINI_RANK: reliable but slow (1.7-2.2s text, 4.1s vision),
    # so it sits behind Gemini and serves as the deep-context tier.
    "openrouter:dots-studio/dots-3-note-preview:free":  {"vision": True,  "json": True, "tools": True,  "rank": 20},
}

# "tools": the model accepts a tools=[...] request. Not a given on free tiers —
# the fastest model in this table answers one with a 400, which is why the
# planner has its own chain (planner.planner_models).

# Catalog entries ranked above this come before Gemini in a chain; entries
# ranked below it come after.
GEMINI_RANK = 10

# Measured and rejected — kept here so they are not re-added by mistake:
#   thinkingmachines/inkling(-small):free  403, "only available on agentic harnesses"
#   google/gemma-4-26b-a4b-it:free         429 on every attempt (shared Google pool);
#   google/gemma-4-31b-it:free             a direct Gemini key is strictly better
#   nvidia/nemotron-3-super-120b-a12b:free 9.1s then upstream errors
#   qwen/qwen3.6-27b (Groq)                fastest raw (244ms) but streams its
#     scratchpad as ordinary content and emits the opening <think> only some of
#     the time, so no filter can reliably catch it before Aurora speaks it
#     aloud. qwen3.8-27b is clean at 434ms.

# Each expert leads with the model that suits its personality; the rest of the
# chain is filled in by capability and speed.
EXPERT_MODELS: Dict[str, List[str]] = {
    "allrounder": ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "health":     ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b"],
    "fitness":    ["groq:openai/gpt-oss-20b", "groq:qwen/qwen3.8-27b"],
    "mindful":    ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "teacher":    ["groq:openai/gpt-oss-120b",
                   "openrouter:dots-studio/dots-3-note-preview:free"],
}


def split_ref(ref: str) -> Tuple[str, str]:
    """'groq:openai/gpt-oss-120b' -> ('groq', 'openai/gpt-oss-120b').
    OpenRouter ids contain their own colon ( ':free' ), so only the first
    segment is treated as a provider, and only when it names a known one.
    A bare id is a Gemini id, which keeps every stored model name working."""
    head, sep, rest = ref.partition(":")
    if sep and head in PROVIDERS:
        return head, rest
    return "gemini", ref


def provider_ready(provider: str) -> bool:
    spec = PROVIDERS.get(provider)
    return bool(spec and os.getenv(spec["env"], "").strip())


def ready_providers() -> List[str]:
    return [p for p in PROVIDERS if provider_ready(p)]


_oa_clients: Dict[str, Any] = {}


def oa_client(provider: str) -> Any:
    """OpenAI-compatible client for Groq / OpenRouter. Retries are disabled
    because the model chain is the retry strategy — waiting inside the SDK
    would add latency to a turn another provider could already be answering."""
    cached = _oa_clients.get(provider)
    if cached is not None:
        return cached
    from openai import OpenAI

    spec = PROVIDERS[provider]
    key = os.getenv(spec["env"], "").strip()
    if not key:
        raise RuntimeError(f"{spec['env']} is not set")
    import httpx

    # A stalled provider must not hold a spoken turn hostage. The SDK default
    # (10 minutes) and even a flat 60s are both far past the point where failing
    # over to the next model would already have answered — one request was
    # observed hanging ~60s before returning. Connect and first-read are the
    # two that matter for time-to-first-token.
    kwargs: Dict[str, Any] = {
        "api_key": key,
        "timeout": httpx.Timeout(connect=3.0, read=12.0, write=10.0, pool=3.0),
        "max_retries": 0,
    }
    if spec["base_url"]:
        kwargs["base_url"] = spec["base_url"]
    if provider == "openrouter":
        kwargs["default_headers"] = {
            "HTTP-Referer": "http://127.0.0.1:8000", "X-Title": "Aurora"}
    client = OpenAI(**kwargs)
    _oa_clients[provider] = client
    return client


def to_openai_messages(contents: Any,
                       system_instruction: Optional[str] = None) -> List[Dict[str, Any]]:
    """Translate google-genai Content objects into OpenAI chat messages so the
    same conversation can be replayed against any provider."""
    msgs: List[Dict[str, Any]] = []
    if system_instruction:
        msgs.append({"role": "system", "content": system_instruction})
    if isinstance(contents, str):
        msgs.append({"role": "user", "content": contents})
        return msgs
    items = contents if isinstance(contents, (list, tuple)) else [contents]
    for item in items:
        if isinstance(item, str):
            msgs.append({"role": "user", "content": item})
            continue
        role = "assistant" if getattr(item, "role", "user") == "model" else "user"
        blocks: List[Dict[str, Any]] = []
        for part in (getattr(item, "parts", None) or []):
            txt = getattr(part, "text", None)
            if txt:
                blocks.append({"type": "text", "text": txt})
                continue
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None) if inline is not None else None
            if not data:
                continue
            mime = getattr(inline, "mime_type", "") or "image/jpeg"
            if not mime.startswith("image/"):
                # PDFs and .docx are handed to these providers as extracted
                # text; only Gemini reads the raw bytes, and native_doc keeps
                # those turns on Gemini.
                continue
            b64 = base64.b64encode(data).decode("ascii")
            blocks.append({"type": "image_url",
                           "image_url": {"url": f"data:{mime};base64,{b64}"}})
        if not blocks:
            continue
        if len(blocks) == 1 and blocks[0]["type"] == "text":
            msgs.append({"role": role, "content": blocks[0]["text"]})
        else:
            msgs.append({"role": role, "content": blocks})
    return msgs


def _oa_usage(raw: Any) -> Dict[str, int]:
    if raw is None:
        return {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    prompt = int(getattr(raw, "prompt_tokens", 0) or 0)
    output = int(getattr(raw, "completion_tokens", 0) or 0)
    return {"prompt_tokens": prompt, "output_tokens": output,
            "total_tokens": int(getattr(raw, "total_tokens", 0) or (prompt + output))}


THINK_OPEN, THINK_CLOSE = "<think>", "</think>"
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


def strip_reasoning(pieces):
    """Suppress <think>…</think> spans in a token stream.

    Some reasoning models (Groq's qwen3.6 among them) emit their scratchpad as
    ordinary content. Aurora speaks every token aloud, so leaking it would have
    the assistant read its own reasoning out loud. Tags can straddle chunk
    boundaries, so the tail of each chunk is held back until it cannot be the
    start of a tag."""
    hold = ""
    thinking = False
    keep = max(len(THINK_OPEN), len(THINK_CLOSE)) - 1
    for piece, usage in pieces:
        if piece is None:
            yield None, usage
            continue
        hold += piece
        out = []
        while hold:
            if thinking:
                end = hold.find(THINK_CLOSE)
                if end < 0:
                    # Keep only enough to recognise a split closing tag.
                    hold = hold[-keep:] if len(hold) > keep else hold
                    break
                hold = hold[end + len(THINK_CLOSE):].lstrip()
                thinking = False
                continue
            stray = hold.find(THINK_CLOSE)
            opened = hold.find(THINK_OPEN)
            if stray >= 0 and (opened < 0 or opened > stray):
                # A close with no open: the model began reasoning without the
                # opening tag, so everything up to here was scratchpad.
                hold = hold[stray + len(THINK_CLOSE):].lstrip()
                out.clear()
                continue
            start = opened
            if start < 0:
                if len(hold) > keep:
                    out.append(hold[:-keep])
                    hold = hold[-keep:]
                break
            out.append(hold[:start])
            hold = hold[start + len(THINK_OPEN):]
            thinking = True
        text = "".join(out)
        if text:
            yield text, usage
        elif usage:
            yield None, usage
    if hold and not thinking:
        yield hold, None


def run_model(ref: str, contents: Any, system_instruction: Optional[str] = None,
              temperature: float = 0.8,
              json_mode: bool = False) -> Tuple[str, Dict[str, int]]:
    """One buffered call against any provider."""
    provider, mid = split_ref(ref)
    if provider == "gemini":
        types = _types()
        client = get_client()
        cfg: Dict[str, Any] = {
            "temperature": temperature,
            "system_instruction": system_instruction,
            "automatic_function_calling":
                types.AutomaticFunctionCallingConfig(disable=True),
        }
        if json_mode:
            cfg["response_mime_type"] = "application/json"
        resp = client.models.generate_content(
            model=mid, contents=contents,
            config=types.GenerateContentConfig(**cfg))
        return response_text(resp), usage_of(resp)

    client = oa_client(provider)
    kwargs: Dict[str, Any] = {
        "model": mid,
        "messages": to_openai_messages(contents, system_instruction),
        "temperature": temperature,
    }
    if json_mode and CATALOG.get(ref, {}).get("json", True):
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    choices = getattr(resp, "choices", None) or []
    text = (getattr(choices[0].message, "content", "") or "") if choices else ""
    return _THINK_RE.sub("", text).strip(), _oa_usage(getattr(resp, "usage", None))


def stream_model(ref: str, contents: Any, system_instruction: Optional[str] = None,
                 temperature: float = 0.8):
    """Token stream from any provider, yielding (piece, usage_or_None)."""
    provider, mid = split_ref(ref)
    if provider == "gemini":
        types = _types()
        client = get_client()
        config = types.GenerateContentConfig(
            temperature=temperature,
            system_instruction=system_instruction,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        for chunk in client.models.generate_content_stream(
                model=mid, contents=contents, config=config):
            usage = usage_of(chunk)
            yield getattr(chunk, "text", None), (usage if usage["total_tokens"] else None)
        return

    client = oa_client(provider)
    messages = to_openai_messages(contents, system_instruction)

    def open_stream(with_usage: bool) -> Any:
        kwargs: Dict[str, Any] = {"model": mid, "messages": messages,
                                  "temperature": temperature, "stream": True}
        if with_usage:
            kwargs["stream_options"] = {"include_usage": True}
        return client.chat.completions.create(**kwargs)

    try:
        stream = open_stream(True)
    except Exception:
        # Not every OpenAI-compatible provider accepts stream_options.
        stream = open_stream(False)

    def raw():
      for chunk in stream:
        # OpenRouter reports a rate limit hit after the stream has opened as a
        # chunk rather than an HTTP status, since the status was already sent.
        err = getattr(chunk, "error", None)
        if err:
            raise RuntimeError(f"429 mid-stream: {err}")
        choices = getattr(chunk, "choices", None) or []
        if choices:
            if getattr(choices[0], "finish_reason", None) == "error":
                raise RuntimeError("429 mid-stream: upstream provider error")
            piece = getattr(getattr(choices[0], "delta", None), "content", None)
            if piece:
                yield piece, None
        used = getattr(chunk, "usage", None)
        if used is not None:
            usage = _oa_usage(used)
            if usage["total_tokens"]:
                yield None, usage

    yield from strip_reasoning(raw())


def speed_rank(mid: str) -> int:
    """Lower is faster. Model names are the only signal available without
    spending daily quota on benchmarks, and Google's naming is consistent
    enough to rank on reliably."""
    n = mid.lower()
    score = 0
    if "lite" in n:                    score -= 30
    if "flash" in n:                   score -= 20
    if "pro" in n:                     score += 25
    if n.endswith("-latest"):          score -= 6
    if "preview" in n:                 score += 10
    if "thinking" in n or "deep" in n: score += 60
    if "image" in n or "tts" in n:     score += 80
    return score


def candidate_models(preferred: Optional[str] = None,
                    expert: Optional[str] = None,
                    need_vision: bool = False,
                    need_json: bool = False,
                    native_doc: bool = False) -> List[str]:
    """Ordered failover chain across every provider whose key is present.

    The expert's own models lead, then the fastest free models that can do
    what this turn needs, then Gemini. Anything retired or known-exhausted
    today is dropped, so a chain never holds a model that just failed."""

    def usable(ref: str) -> bool:
        if ref in _dead_models or is_exhausted(ref):
            return False
        provider, _ = split_ref(ref)
        if not provider_ready(provider):
            return False
        if native_doc and provider != "gemini":
            # Only Gemini reads raw PDF/.docx bytes; the others would silently
            # lose the attachment.
            return False
        caps = CATALOG.get(ref)
        if caps is None:
            return True          # Gemini: vision and JSON on every chat model
        if need_vision and not caps["vision"]:
            return False
        if need_json and not caps["json"]:
            return False
        return True

    chain: List[str] = []

    def add(ref: Optional[str]) -> None:
        if ref and ref not in chain and usable(ref):
            chain.append(ref)

    add(preferred)
    # An expert's own models lead, but only the fast ones. A deep-tier model
    # listed for an expert still belongs behind Gemini — on a camera turn the
    # 4.4s model would otherwise beat the 2.1s one to the front of the chain.
    expert_refs = EXPERT_MODELS.get(expert or "", [])
    for ref in expert_refs:
        if CATALOG.get(ref, {}).get("rank", 0) < GEMINI_RANK:
            add(ref)
    ordered = sorted(CATALOG, key=lambda r: (CATALOG[r]["rank"], r))
    for ref in ordered:
        if CATALOG[ref]["rank"] < GEMINI_RANK:
            add(ref)
    try:
        gemini = [m["id"] for m in list_models()]
    except Exception:
        gemini = []
    for ref in sorted(gemini, key=lambda m: (speed_rank(m), m)):
        add(ref)
    for ref in expert_refs:
        add(ref)
    for ref in ordered:
        if CATALOG[ref]["rank"] >= GEMINI_RANK:
            add(ref)

    if not chain:
        chain = [preferred or DEFAULT_MODEL]
    return chain[:6]


def fastest_model() -> str:
    chain = candidate_models()
    return chain[0] if chain else DEFAULT_MODEL


# Anything transient or capacity-related. These should never surface to the
# user as an error when another model could answer instead.
RETRYABLE = ("429", "500", "502", "503", "504", "resource_exhausted",
             "unavailable", "internal", "deadline", "overloaded",
             "not_found", "404", "no longer available",
             # OpenAI-compatible providers phrase the same conditions in prose,
             # and the SDK raises on an error chunk before our own handler can
             # tag it — without these a 429 surfaces instead of failing over.
             "rate limit", "rate_limit", "quota", "capacity", "timed out",
             "timeout", "connection error", "temporarily", "try again",
             "overload", "too many requests", "service unavailable")


def is_retryable(exc: Exception) -> bool:
    raw = str(exc).lower()
    return any(tok in raw for tok in RETRYABLE)


def generate_json(prompt: str, system_instruction: str,
                  temperature: float = 0.15) -> Optional[str]:
    """Reflection and memory mining both need strict JSON, and both run off the
    critical path — so they get the JSON-capable chain rather than the fast one."""
    for candidate in candidate_models(need_json=True):
        try:
            text, _ = run_model(candidate, prompt,
                                system_instruction=system_instruction,
                                temperature=temperature, json_mode=True)
            if text:
                return text
        except Exception as exc:
            friendly_error(exc, candidate)
            if not is_retryable(exc):
                break
    return None


def resolve_model(requested: Optional[str], expert: Optional[str] = None) -> str:
    name = (requested or "").strip().replace("models/", "")
    if not name:
        # No explicit choice means "use whatever suits this expert best". A
        # global fastest-model default would silently override every expert's
        # own model, which is the whole point of having them.
        try:
            chain = candidate_models(expert=expert)
            return chain[0] if chain else DEFAULT_MODEL
        except Exception:
            return DEFAULT_MODEL
    # Provider refs carry a slash and a colon ('groq:openai/gpt-oss-120b',
    # 'openrouter:google/gemma-4-26b-a4b-it:free'); bare ids are Gemini.
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", name):
        raise HTTPException(status_code=400, detail="Invalid model identifier.")
    provider, _ = split_ref(name)
    if not provider_ready(provider):
        # The client asked for a provider whose key is absent: fall back to
        # whatever is actually configured rather than failing the turn.
        try:
            return fastest_model()
        except Exception:
            return DEFAULT_MODEL
    return name


def friendly_error(exc: Exception, model: str) -> str:
    raw = str(exc)
    if "ACCESS_TOKEN_TYPE_UNSUPPORTED" in raw:
        return (
            "Google rejected this credential's type. Check GEMINI_API_KEY in .env — "
            "and if an old key is exported in your shell it no longer wins, but "
            "clear it anyway with: unset GEMINI_API_KEY."
        )
    if "401" in raw or "UNAUTHENTICATED" in raw:
        return (
            "Google rejected the credential (401). Check GEMINI_API_KEY in .env, "
            "and run 'unset GEMINI_API_KEY' if an old key is exported in your shell."
        )
    if "403" in raw or "PERMISSION_DENIED" in raw:
        return (
            "The key is valid but not permitted to call this model (403). Enable "
            "the Generative Language API for its project, or pick another model."
        )
    if "PerDay" in raw or "GenerateRequestsPerDay" in raw:
        mark_exhausted(model)
        return (
            f"Daily free-tier quota for '{model}' is used up ({DAILY_QUOTA}/day). "
            "Pick a different model from the selector — the quota is per model."
        )
    if "RESOURCE_EXHAUSTED" in raw or "429" in raw:
        mark_exhausted(model)
        return "Rate limit reached (429). Wait a moment, or switch model."
    if "no longer available" in raw or "NOT_FOUND" in raw or "404" in raw:
        _dead_models.add(model)
        _model_cache_invalidate()
        detail = (
            raw.split("'message': '", 1)[-1].split("'", 1)[0]
            if "'message': '" in raw else raw[:180]
        )
        return f"Model '{model}' is unavailable: {detail} Pick another from the selector."
    if "UNAVAILABLE" in raw or "503" in raw:
        return "The model is temporarily overloaded (503). Try again in a moment."
    return f"Gemini call failed: {raw[:300]}"


def response_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if text:
        return text.strip()
    try:
        parts = response.candidates[0].content.parts
        joined = "".join(getattr(p, "text", "") or "" for p in parts).strip()
    except Exception:
        joined = ""
    return joined or "I could not generate a response for that."


def usage_of(response: Any) -> Dict[str, int]:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    prompt = getattr(meta, "prompt_token_count", 0) or 0
    output = getattr(meta, "candidates_token_count", 0) or 0
    total = getattr(meta, "total_token_count", 0) or (prompt + output)
    return {
        "prompt_tokens": int(prompt),
        "output_tokens": int(output),
        "total_tokens": int(total),
    }


def generate(
    contents: Any,
    model: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.8,
    expert: Optional[str] = None,
    need_vision: bool = False,
    native_doc: bool = False,
) -> Dict[str, Any]:
    started = time.perf_counter()
    chain = candidate_models(model, expert=expert, need_vision=need_vision,
                             native_doc=native_doc)
    text = None
    usage = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    used_model = chain[0]
    last_detail = None

    # Walk the chain on anything transient — quota, capacity, a retired id.
    # The user should never be shown an error we could have routed around.
    for candidate in chain:
        try:
            text, usage = run_model(candidate, contents,
                                    system_instruction=system_instruction,
                                    temperature=temperature)
            used_model = candidate
            break
        except Exception as exc:  # pragma: no cover - network / quota dependent
            last_detail = friendly_error(exc, candidate)   # also flags exhaustion
            if not is_retryable(exc):
                raise HTTPException(status_code=502, detail=last_detail) from exc

    if text is None:
        raise HTTPException(
            status_code=502,
            detail=last_detail or "Every model is busy right now — try again in a moment.",
        )

    out: Dict[str, Any] = {
        "text": text,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "model_used": used_model,
    }
    out.update(usage)
    return out
