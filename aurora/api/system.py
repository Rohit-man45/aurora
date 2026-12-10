"""What the page asks for when it loads: health, models, experts, skills."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request, Response

from aurora import access, accounts, db, security
from aurora.config import (
    DEFAULT_MODEL,
    EDGE_PITCH,
    EDGE_RATE,
    EDGE_VOICE,
    LANGUAGES,
    OPENAI_VOICE,
    VOICE_CHOICES,
)
from aurora.experts import DEFAULT_EXPERT, EXPERTS
from aurora.learning import fetch_rules
from aurora.llm import (
    CATALOG,
    PROVIDERS,
    dead_models,
    fastest_model,
    is_dead,
    list_models,
    pretty_model,
    provider_ready,
    quota_snapshot,
    resolve_model,
    split_ref,
)
from aurora.planner import MAX_STEPS, planner_models
from aurora.schemas import LoginRequest, OkResponse
from aurora.skills import catalog
from aurora.tools import TOOLS
from aurora.voice import tts_engine

router = APIRouter(tags=["system"])


def safe_fastest() -> str:
    """The quickest live model, or the default if the model list can't be read."""
    try:
        return fastest_model()
    except Exception:
        return DEFAULT_MODEL


@router.post("/api/login", response_model=OkResponse)
def login(req: LoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    """Swap the access key for a cookie. Only needed when AURORA_ACCESS_KEY is set."""
    if not access.required():
        return {"ok": True}
    rate_key = f"access:{accounts.client_ip(request)}"
    if not security.check_rate_limit(rate_key):
        raise HTTPException(
            status_code=429,
            detail="Too many failed access-key attempts. Wait a few minutes and try again.",
        )
    if not access.key_matches(req.key):
        security.record_auth_failure(rate_key)
        time.sleep(0.3)                  # makes guessing slow without blocking long
        raise HTTPException(status_code=401, detail="That key is not right.")
    security.clear_auth_failures(rate_key)
    response.set_cookie(access.COOKIE, access.token(), max_age=access.COOKIE_DAYS * 86400,
                        httponly=True, samesite="lax", secure=accounts.request_is_https(request))
    return {"ok": True}


@router.get("/api/health")
def health(request: Request) -> Dict[str, Any]:
    """Public, so the page can tell whether it needs the access key first."""
    if not access.signed_in(request):
        return {"status": "ok", "locked": True}
    engine = tts_engine()
    return {
        "status": "ok",
        "locked": False,
        "model": DEFAULT_MODEL,
        "model_label": pretty_model(DEFAULT_MODEL),
        "fastest": safe_fastest() if provider_ready("gemini") else DEFAULT_MODEL,
        "api_key_present": provider_ready("gemini"),
        "tts_engine": engine,
        "tts_voice": OPENAI_VOICE if engine == "openai" else EDGE_VOICE,
        "tts_voices": VOICE_CHOICES,
        "languages": LANGUAGES,
        "tts_rate": EDGE_RATE,
        "tts_pitch": EDGE_PITCH,
        "rules": len(fetch_rules(user_id=accounts.current_user_id(request))),
        "experts": experts(request)["experts"],
        "default_expert": DEFAULT_EXPERT,
        "quota": quota_snapshot(resolve_model(None, expert=DEFAULT_EXPERT)),
        "providers": [{"id": pid, "label": spec["label"], "ready": provider_ready(pid),
                       "keys_url": spec["keys_url"], "env": spec["env"]}
                      for pid, spec in PROVIDERS.items()],
    }


@router.get("/api/models")
def models(refresh: bool = False) -> Dict[str, Any]:
    """Every model that can answer right now: the fast free ones first, then
    Gemini's. The model picker only offers what is in this list."""
    available: List[Dict[str, str]] = [
        {"id": ref, "label": pretty_model(ref)}
        for ref in sorted(CATALOG, key=lambda r: (CATALOG[r]["rank"], r))
        if provider_ready(split_ref(ref)[0]) and not is_dead(ref)
    ]
    if provider_ready("gemini"):
        try:
            available.extend(list_models(force=refresh))
        except Exception:
            if not available:
                raise
    fastest = safe_fastest()
    return {"default": fastest, "fastest": fastest, "models": available,
            "count": len(available), "retired": dead_models()}


@router.get("/api/experts")
def experts(request: Request = None) -> Dict[str, Any]:  # type: ignore[assignment]
    uid = accounts.current_user_id(request) if request else None
    rule_counts = db.rules.count_by_expert(user_id=uid)
    return {
        "default": DEFAULT_EXPERT,
        "experts": [{"id": eid, "name": ex["name"], "title": ex["title"],
                     "blurb": ex["blurb"], "voice": ex["voice"],
                     "palette": ex["palette"], "accent": ex["accent"],
                     "rules": rule_counts.get(eid, 0)}
                    for eid, ex in EXPERTS.items()],
    }


@router.get("/api/skills")
def skills() -> Dict[str, Any]:
    """What the agent can do, read from the same registry the agent uses."""
    items = catalog()
    return {
        "skills": items,
        "counts": {kind: sum(1 for i in items if i["kind"] == kind)
                   for kind in ("deterministic", "retrieval", "generative")},
        "tools": [{"name": t.name, "description": t.description,
                   "parameters": sorted(t.parameters.get("properties", {})),
                   "produces": t.produces}
                  for t in TOOLS.values()],
        "planner": {"models": planner_models(), "max_steps": MAX_STEPS},
    }
