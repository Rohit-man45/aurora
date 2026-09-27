"""Readiness, the model list, and the roster of experts."""

from __future__ import annotations

import os
from typing import Any, Dict, List

from aurora.config import (
    DEFAULT_MODEL,
    EDGE_PITCH,
    EDGE_RATE,
    EDGE_VOICE,
    LANGUAGES,
    OPENAI_VOICE,
    VOICE_CHOICES,
)
from aurora.db import _conn, _db_lock
from aurora.experts import DEFAULT_EXPERT, EXPERTS
from aurora.learning import fetch_rules
from aurora.llm import (
    CATALOG,
    PROVIDERS,
    _dead_models,
    fastest_model,
    list_models,
    pretty_model,
    provider_ready,
    quota_snapshot,
    resolve_model,
    split_ref,
)
from aurora.voice import tts_engine
from fastapi import APIRouter

router = APIRouter()


@router.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "model": DEFAULT_MODEL,
        "model_label": pretty_model(DEFAULT_MODEL),
        "fastest": (lambda: fastest_model())() if os.getenv("GEMINI_API_KEY", "").strip() else DEFAULT_MODEL,
        "api_key_present": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "tts_engine": tts_engine(),
        "tts_voice": OPENAI_VOICE if tts_engine() == "openai" else EDGE_VOICE,
        "tts_voices": VOICE_CHOICES,
        "languages": LANGUAGES,
        "tts_rate": EDGE_RATE,
        "tts_pitch": EDGE_PITCH,
        "rules": len(fetch_rules()),
        "experts": experts()["experts"],
        "default_expert": DEFAULT_EXPERT,
        "quota": quota_snapshot(resolve_model(None, expert=DEFAULT_EXPERT)),
        "providers": [
            {"id": pid, "label": spec["label"], "ready": provider_ready(pid),
             "keys_url": spec["keys_url"], "env": spec["env"]}
            for pid, spec in PROVIDERS.items()
        ],
    }


@router.get("/api/models")
def models(refresh: bool = False) -> Dict[str, Any]:
    # Free models from every configured provider come first (they are the fast
    # ones), then Gemini. The selector resets state.model to anything not in
    # this list, so everything the router can pick has to be listed here.
    available: List[Dict[str, str]] = [
        {"id": ref, "label": pretty_model(ref)}
        for ref in sorted(CATALOG, key=lambda r: (CATALOG[r]["rank"], r))
        if provider_ready(split_ref(ref)[0]) and ref not in _dead_models
    ]
    if provider_ready("gemini"):
        try:
            available.extend(list_models(force=refresh))
        except Exception:
            if not available:
                raise
    try:
        fastest = fastest_model()
    except Exception:
        fastest = DEFAULT_MODEL
    return {
        "default": fastest,
        "fastest": fastest,
        "models": available,
        "count": len(available),
        "retired": sorted(_dead_models),
    }


@router.get("/api/experts")
def experts() -> Dict[str, Any]:
    with _db_lock:
        counts = dict(_conn.execute(
            "SELECT COALESCE(expert,'allrounder'), COUNT(*) FROM agent_rules GROUP BY 1"
        ).fetchall())
    return {
        "default": DEFAULT_EXPERT,
        "experts": [
            {
                "id": eid, "name": ex["name"], "title": ex["title"],
                "blurb": ex["blurb"], "voice": ex["voice"],
                "palette": ex["palette"], "accent": ex["accent"],
                "rules": int(counts.get(eid, 0)),
            }
            for eid, ex in EXPERTS.items()
        ],
    }
