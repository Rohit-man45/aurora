"""Talking to language models.

Aurora uses three free providers: Gemini, Groq and OpenRouter. All three
speak the OpenAI chat format, so there is one client, one message shape and
one failover loop:

    messages = [llm.system("You are…"), llm.user("hello", image=jpeg_bytes)]
    reply    = llm.generate(messages, model)        # buffered, with failover
    for text, usage in llm.stream_model(ref, messages): ...
    vectors  = llm.embed(["some text"])

When a model fails with something temporary (a rate limit, an outage), the
next model in the chain answers instead and the person never sees an error.
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import re
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
from fastapi import HTTPException
from openai import OpenAI

from aurora.config import DAILY_QUOTA, DEFAULT_MODEL, PROVIDER_QUOTA
from aurora.db import _conn, _db_lock


# --------------------------------------------------------------------------- #
# Providers and models
# --------------------------------------------------------------------------- #

PROVIDERS: Dict[str, Dict[str, str]] = {
    "gemini": {
        "env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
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

# The non-Gemini models we use, and what each can do. `rank` is measured
# first-token latency order (lower is faster). Gemini models are discovered
# live from the API instead of being listed here.
CATALOG: Dict[str, Dict[str, Any]] = {
    "groq:qwen/qwen3.8-27b":                           {"vision": False, "json": True, "tools": False, "rank": 0},
    "groq:openai/gpt-oss-20b":                         {"vision": False, "json": True, "tools": True,  "rank": 1},
    "groq:openai/gpt-oss-120b":                        {"vision": False, "json": True, "tools": True,  "rank": 3},
    "openrouter:dots-studio/dots-3-note-preview:free": {"vision": True,  "json": True, "tools": True,  "rank": 20},
}

# Catalogue models ranked below this are tried before Gemini, the rest after.
GEMINI_RANK = 10

# Each specialist leads with the model that suits it best.
EXPERT_MODELS: Dict[str, List[str]] = {
    "allrounder": ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "health":     ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b"],
    "fitness":    ["groq:openai/gpt-oss-20b", "groq:qwen/qwen3.8-27b"],
    "mindful":    ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "teacher":    ["groq:openai/gpt-oss-120b", "openrouter:dots-studio/dots-3-note-preview:free"],
}

EMBED_MODEL = "gemini-embedding-001"
EMBED_DIMS = 768


def split_ref(ref: str) -> Tuple[str, str]:
    """'groq:openai/gpt-oss-120b' -> ('groq', 'openai/gpt-oss-120b').

    A bare id such as 'gemini-flash-latest' is a Gemini model."""
    provider, sep, model = ref.partition(":")
    if sep and provider in PROVIDERS:
        return provider, model
    return "gemini", ref


def provider_ready(provider: str) -> bool:
    """True when this provider's API key is set."""
    spec = PROVIDERS.get(provider)
    return bool(spec and os.getenv(spec["env"], "").strip())


def ready_providers() -> List[str]:
    return [p for p in PROVIDERS if provider_ready(p)]


def pretty_model(ref: str) -> str:
    """'groq:openai/gpt-oss-20b' -> 'Groq · gpt-oss-20b'."""
    provider, model = split_ref(ref)
    if provider == "gemini":
        return " ".join(word.capitalize() for word in model.split("-"))
    name = model.split("/")[-1].removesuffix(":free")
    return f"{PROVIDERS[provider]['label']} · {name}"


# --------------------------------------------------------------------------- #
# The client
# --------------------------------------------------------------------------- #

_clients: Dict[str, OpenAI] = {}


def client(provider: str) -> OpenAI:
    """One OpenAI-compatible client per provider, created on first use.

    Retries are off because the model chain is the retry strategy, and the
    timeouts are short so a stalled provider fails over quickly."""
    if provider in _clients:
        return _clients[provider]
    spec = PROVIDERS[provider]
    key = os.getenv(spec["env"], "").strip()
    if not key:
        raise RuntimeError(f"{spec['env']} is not set")
    headers = {"HTTP-Referer": "http://127.0.0.1:8000", "X-Title": "Aurora"} if provider == "openrouter" else None
    _clients[provider] = OpenAI(
        api_key=key,
        base_url=spec["base_url"],
        timeout=httpx.Timeout(connect=3.0, read=20.0, write=10.0, pool=3.0),
        max_retries=0,
        default_headers=headers,
    )
    return _clients[provider]


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #

def system(text: str) -> Dict[str, Any]:
    return {"role": "system", "content": text}


def assistant(text: str) -> Dict[str, Any]:
    return {"role": "assistant", "content": text}


def user(text: str, image: Optional[bytes] = None,
         attachment: Optional[Tuple[bytes, str]] = None) -> Dict[str, Any]:
    """A user message, optionally with a JPEG image or another attachment
    (raw bytes and a mime type, e.g. a PDF — only Gemini reads those)."""
    if image is None and attachment is None:
        return {"role": "user", "content": text}
    parts: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    if image is not None:
        parts.append(_data_part(image, "image/jpeg"))
    if attachment is not None:
        parts.append(_data_part(*attachment))
    return {"role": "user", "content": parts}


def _data_part(data: bytes, mime: str) -> Dict[str, Any]:
    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    return {"type": "image_url", "image_url": {"url": url}}


def _as_messages(messages: Any, system_text: Optional[str]) -> List[Dict[str, Any]]:
    """Accept a plain string or a message list, and put the system text first."""
    if isinstance(messages, str):
        messages = [user(messages)]
    if system_text:
        return [system(system_text)] + list(messages)
    return list(messages)


def _usage(raw: Any) -> Dict[str, int]:
    prompt = int(getattr(raw, "prompt_tokens", 0) or 0)
    output = int(getattr(raw, "completion_tokens", 0) or 0)
    total = int(getattr(raw, "total_tokens", 0) or (prompt + output))
    return {"prompt_tokens": prompt, "output_tokens": output, "total_tokens": total}


# --------------------------------------------------------------------------- #
# Calling a model
# --------------------------------------------------------------------------- #

THINK = re.compile(r"<think>.*?</think>\s*", re.S)


def run_model(ref: str, messages: Any, system: Optional[str] = None,
              temperature: float = 0.8, json_mode: bool = False) -> Tuple[str, Dict[str, int]]:
    """One call to one model. Returns (text, usage). Raises on failure."""
    provider, model = split_ref(ref)
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": _as_messages(messages, system),
        "temperature": temperature,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = client(provider).chat.completions.create(**kwargs)
    text = resp.choices[0].message.content if resp.choices else ""
    return THINK.sub("", text or "").strip(), _usage(resp.usage)


def stream_model(ref: str, messages: Any, system: Optional[str] = None,
                 temperature: float = 0.8) -> Iterator[Tuple[Optional[str], Optional[Dict[str, int]]]]:
    """Stream one model's reply as (text_piece, usage) pairs.

    usage is None on every piece except the last one that carries it."""
    provider, model = split_ref(ref)
    stream = client(provider).chat.completions.create(
        model=model,
        messages=_as_messages(messages, system),
        temperature=temperature,
        stream=True,
        stream_options={"include_usage": True},
    )

    def pieces() -> Iterator[Tuple[Optional[str], Optional[Dict[str, int]]]]:
        for chunk in stream:
            # OpenRouter reports a rate limit that arrives mid-stream as an
            # error chunk rather than an HTTP status.
            if getattr(chunk, "error", None):
                raise RuntimeError(f"429 mid-stream: {chunk.error}")
            if chunk.choices:
                choice = chunk.choices[0]
                if choice.finish_reason == "error":
                    raise RuntimeError("429 mid-stream: upstream provider error")
                if choice.delta and choice.delta.content:
                    yield choice.delta.content, None
            if chunk.usage is not None:
                yield None, _usage(chunk.usage)

    yield from strip_reasoning(pieces())


def strip_reasoning(pieces: Iterator[Tuple[Optional[str], Any]]) -> Iterator[Tuple[Optional[str], Any]]:
    """Drop <think>…</think> blocks from a token stream.

    Some models write their private reasoning as ordinary text, and Aurora
    reads every word aloud. A tag can be split across two chunks, so the end
    of each chunk is held back until it can no longer be the start of one."""
    OPEN, CLOSE = "<think>", "</think>"
    keep = len(CLOSE) - 1
    buffer = ""
    thinking = False

    for piece, usage in pieces:
        if piece is None:
            yield None, usage
            continue
        buffer += piece
        out = ""
        while buffer:
            if thinking:
                end = buffer.find(CLOSE)
                if end < 0:
                    buffer = buffer[-keep:]          # wait for the rest of the tag
                    break
                buffer = buffer[end + len(CLOSE):].lstrip()
                thinking = False
                continue
            close_at, open_at = buffer.find(CLOSE), buffer.find(OPEN)
            if close_at >= 0 and (open_at < 0 or close_at < open_at):
                # A closing tag with no opening one: everything so far was reasoning.
                buffer = buffer[close_at + len(CLOSE):].lstrip()
                out = ""
                continue
            if open_at < 0:
                if len(buffer) > keep:
                    out += buffer[:-keep]
                    buffer = buffer[-keep:]
                break
            out += buffer[:open_at]
            buffer = buffer[open_at + len(OPEN):]
            thinking = True
        if out:
            yield out, usage
        elif usage:
            yield None, usage

    if buffer and not thinking:
        yield buffer, None


def embed(texts: List[str]) -> List[Optional[List[float]]]:
    """Embedding vectors for a batch of texts, or Nones if embeddings are
    unavailable (memory then falls back to word matching)."""
    if not texts:
        return []
    try:
        resp = client("gemini").embeddings.create(model=EMBED_MODEL, input=texts,
                                                  dimensions=EMBED_DIMS)
        return [item.embedding for item in resp.data]
    except Exception:
        return [None] * len(texts)


# --------------------------------------------------------------------------- #
# Model health: what is known to be broken or out of quota today
# --------------------------------------------------------------------------- #

_dead: set = set()                        # retired models (404s)
_exhausted: Dict[str, set] = {}           # day -> models out of quota


def mark_dead(ref: str) -> None:
    _dead.add(ref)


def is_dead(ref: str) -> bool:
    return ref in _dead


def dead_models() -> List[str]:
    return sorted(_dead)


def mark_exhausted(ref: str) -> None:
    _exhausted.setdefault(dt.date.today().isoformat(), set()).add(ref)


def is_exhausted(ref: str) -> bool:
    return ref in _exhausted.get(dt.date.today().isoformat(), set())


# --------------------------------------------------------------------------- #
# Choosing models
# --------------------------------------------------------------------------- #

_gemini_models: Tuple[float, List[Dict[str, str]]] = (0.0, [])


def list_models(force: bool = False) -> List[Dict[str, str]]:
    """Gemini chat models available on this key, cached for ten minutes."""
    global _gemini_models
    fetched_at, cached = _gemini_models
    if cached and not force and time.time() - fetched_at < 600:
        return cached
    skip = ("embedding", "tts", "image", "transcribe", "computer-use", "robotics", "aqa")
    models: List[Dict[str, str]] = []
    try:
        for m in client("gemini").models.list():
            name = m.id.replace("models/", "")
            if name.startswith("gemini") and not any(word in name for word in skip) and not is_dead(name):
                models.append({"id": name, "label": pretty_model(name)})
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not list models: {str(exc)[:200]}") from exc
    # '-latest' aliases first, previews last.
    models.sort(key=lambda m: (0 if m["id"].endswith("-latest") else 2 if "preview" in m["id"] else 1, m["id"]))
    _gemini_models = (time.time(), models)
    return models


def speed_rank(model: str) -> int:
    """Rough speed order for Gemini models, from their names. Lower is faster."""
    name = model.lower()
    score = 0
    if "lite" in name:
        score -= 30
    if "flash" in name:
        score -= 20
    if "pro" in name:
        score += 25
    if name.endswith("-latest"):
        score -= 6
    if "preview" in name:
        score += 10
    if "thinking" in name or "deep" in name:
        score += 60
    return score


def _can_serve(ref: str, need_vision: bool, need_json: bool, native_doc: bool) -> bool:
    if is_dead(ref) or is_exhausted(ref):
        return False
    provider, _ = split_ref(ref)
    if not provider_ready(provider):
        return False
    if native_doc and provider != "gemini":
        return False                       # only Gemini reads raw PDF bytes
    caps = CATALOG.get(ref)
    if caps is None:
        return True                        # Gemini models do vision and JSON
    if need_vision and not caps["vision"]:
        return False
    if need_json and not caps["json"]:
        return False
    return True


def candidate_models(preferred: Optional[str] = None, expert: Optional[str] = None,
                     need_vision: bool = False, need_json: bool = False,
                     native_doc: bool = False) -> List[str]:
    """The failover chain for a turn, best first, at most six models.

    Order: the requested model, the expert's own fast models, every fast
    catalogue model, then Gemini (fastest first), then the slow tier."""
    chain: List[str] = []

    def add(ref: Optional[str]) -> None:
        if ref and ref not in chain and _can_serve(ref, need_vision, need_json, native_doc):
            chain.append(ref)

    fast = [r for r in sorted(CATALOG, key=lambda r: CATALOG[r]["rank"]) if CATALOG[r]["rank"] < GEMINI_RANK]
    slow = [r for r in sorted(CATALOG, key=lambda r: CATALOG[r]["rank"]) if CATALOG[r]["rank"] >= GEMINI_RANK]
    expert_models = EXPERT_MODELS.get(expert or "", [])

    add(preferred)
    for ref in expert_models:
        if ref in fast:
            add(ref)
    for ref in fast:
        add(ref)
    try:
        gemini = sorted((m["id"] for m in list_models()), key=lambda m: (speed_rank(m), m))
    except Exception:
        gemini = []
    for ref in gemini:
        add(ref)
    for ref in expert_models + slow:
        add(ref)

    return chain[:6] or [preferred or DEFAULT_MODEL]


def fastest_model() -> str:
    return candidate_models()[0]


def resolve_model(requested: Optional[str], expert: Optional[str] = None) -> str:
    """The model to use this turn: what the client asked for if it is valid
    and its provider is configured, otherwise the expert's best model."""
    name = (requested or "").strip().replace("models/", "")
    if not name:
        try:
            return candidate_models(expert=expert)[0]
        except Exception:
            return DEFAULT_MODEL
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", name):
        raise HTTPException(status_code=400, detail="Invalid model identifier.")
    if not provider_ready(split_ref(name)[0]):
        return fastest_model()
    return name


# --------------------------------------------------------------------------- #
# Failover
# --------------------------------------------------------------------------- #

# Words in an error that mean "another model could answer this instead".
RETRYABLE = ("429", "500", "502", "503", "504", "404", "resource_exhausted", "unavailable",
             "internal", "deadline", "overloaded", "not_found", "no longer available",
             "rate limit", "rate_limit", "quota", "capacity", "timed out", "timeout",
             "connection error", "temporarily", "try again", "too many requests")


def is_retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(word in text for word in RETRYABLE)


def friendly_error(exc: Exception, ref: str) -> str:
    """A short explanation for the person, and a note-to-self about the model
    (so a 404 or a quota error is not tried again today)."""
    raw = str(exc)
    if "401" in raw or "UNAUTHENTICATED" in raw or "ACCESS_TOKEN_TYPE_UNSUPPORTED" in raw:
        return "The API key was rejected (401). Check the keys in .env."
    if "403" in raw or "PERMISSION_DENIED" in raw:
        return "The key is not allowed to use this model (403). Pick another model."
    if "429" in raw or "RESOURCE_EXHAUSTED" in raw or "PerDay" in raw:
        mark_exhausted(ref)
        return "This model has hit its free-tier limit. Another one will answer."
    if "404" in raw or "NOT_FOUND" in raw or "no longer available" in raw:
        mark_dead(ref)
        return f"Model '{ref}' is no longer available. Pick another."
    if "503" in raw or "UNAVAILABLE" in raw:
        return "The model is overloaded right now (503). Try again in a moment."
    return f"The model call failed: {raw[:300]}"


def generate(messages: Any, model: str, system: Optional[str] = None,
             temperature: float = 0.8, expert: Optional[str] = None,
             need_vision: bool = False, native_doc: bool = False) -> Dict[str, Any]:
    """Ask the chain, starting with `model`, until one answers.

    Returns {"text", "model_used", "latency_ms", "prompt_tokens",
    "output_tokens", "total_tokens"}. Raises HTTP 502 if nobody can."""
    started = time.perf_counter()
    last_error = None
    for ref in candidate_models(model, expert=expert, need_vision=need_vision, native_doc=native_doc):
        try:
            text, usage = run_model(ref, messages, system=system, temperature=temperature)
        except Exception as exc:
            last_error = friendly_error(exc, ref)
            if not is_retryable(exc):
                raise HTTPException(status_code=502, detail=last_error) from exc
            continue
        return {"text": text or "I could not generate a response for that.",
                "model_used": ref,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                **usage}
    raise HTTPException(status_code=502,
                        detail=last_error or "Every model is busy right now — try again in a moment.")


def generate_json(prompt: str, system: str, temperature: float = 0.15) -> Optional[str]:
    """A JSON answer for background work (memory mining, reflection).
    Returns None rather than raising, because nothing is waiting on it."""
    for ref in candidate_models(need_json=True):
        try:
            text, _ = run_model(ref, prompt, system=system, temperature=temperature, json_mode=True)
            if text:
                return text
        except Exception as exc:
            friendly_error(exc, ref)
            if not is_retryable(exc):
                return None
    return None


# --------------------------------------------------------------------------- #
# Daily quota (requests per model per day, counted locally)
# --------------------------------------------------------------------------- #

def _quota_row(ref: str, day: str) -> Any:
    return _conn.execute("SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
                         (ref, day)).fetchone()


def _quota_payload(ref: str, row: Any) -> Dict[str, Any]:
    used = int(row["requests"]) if row else 0
    limit = PROVIDER_QUOTA.get(split_ref(ref)[0], DAILY_QUOTA)
    return {"model": ref, "requests_used": used, "requests_limit": limit,
            "requests_remaining": 0 if is_exhausted(ref) else max(0, limit - used),
            "exhausted": is_exhausted(ref),
            "tokens_today": int(row["tokens"]) if row else 0}


def bump_quota(ref: str, tokens: int) -> Dict[str, Any]:
    """Count one request against today's quota and return the new totals."""
    day = dt.date.today().isoformat()
    with _db_lock:
        _conn.execute(
            "INSERT INTO quota_usage (model, day, requests, tokens) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(model, day) DO UPDATE SET requests = requests + 1, "
            "tokens = tokens + excluded.tokens", (ref, day, tokens))
        _conn.commit()
        row = _quota_row(ref, day)
    return _quota_payload(ref, row)


def quota_snapshot(ref: str) -> Dict[str, Any]:
    with _db_lock:
        row = _quota_row(ref, dt.date.today().isoformat())
    return _quota_payload(ref, row)
