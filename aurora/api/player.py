"""The music and YouTube player's own requests. No API keys needed."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from aurora import accounts
from aurora.skills.media import embed_check, view_payload, youtube_search

router = APIRouter(tags=["player"])


@router.get("/api/view/youtube")
def more_videos(request: Request, q: str = "") -> Dict[str, Any]:
    """The 'more videos' list under the player."""
    ctx = accounts.current_auth(request)
    uid = int(ctx[0]["id"]) if ctx else None
    cmap = accounts.connector_map(uid) if uid else {}
    return {
        "query": q,
        "results": youtube_search(q, limit=8),
        "account": cmap.get("youtube") if cmap.get("youtube", {}).get("connected") else None,
    }


@router.get("/api/view/check")
def can_embed(url: str = "") -> Dict[str, Any]:
    """Whether a video is allowed to play inside the page."""
    return embed_check(url)


@router.get("/api/view/music")
def play_song(request: Request, q: str = "") -> Dict[str, Any]:
    """A song picked from the player's list. Returns the same card that
    saying "play X" does, so the page just redraws it."""
    q = q.strip()
    if not q:
        return {"kind": "music", "ok": False, "say": "Which song?"}
    ctx = accounts.current_auth(request)
    uid = int(ctx[0]["id"]) if ctx else None
    return view_payload({"kind": "music", "query": q}, user_id=uid)
