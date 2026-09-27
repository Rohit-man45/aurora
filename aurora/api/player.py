"""The music and YouTube player's own requests. No API keys needed."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter

from aurora.skills.media import embed_check, view_payload, youtube_search

router = APIRouter(tags=["player"])


@router.get("/api/view/youtube")
def more_videos(q: str = "") -> Dict[str, Any]:
    """The 'more videos' list under the player."""
    return {"query": q, "results": youtube_search(q, limit=8)}


@router.get("/api/view/check")
def can_embed(url: str = "") -> Dict[str, Any]:
    """Whether a video is allowed to play inside the page."""
    return embed_check(url)


@router.get("/api/view/music")
def play_song(q: str = "") -> Dict[str, Any]:
    """A song picked from the player's list. Returns the same card that
    saying "play X" does, so the page just redraws it."""
    q = q.strip()
    if not q:
        return {"kind": "music", "ok": False, "say": "Which song?"}
    return view_payload({"kind": "music", "query": q})
