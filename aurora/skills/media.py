"""Play, open, search — resolved to something the page can show itself.

Nothing here touches the operating system: a request becomes a payload the
browser renders (a player, a site, an .ics file, a mailto: link), which is
why it behaves the same on every platform and needs no permission."""

from __future__ import annotations

import datetime as dt
import html as html_mod
import json
import re
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from aurora.llm import generate_json
from aurora.skills.references import last_topic, reference_subject, references_for


# --------------------------------------------------------------------------- #
# In-app viewer
#
# Nothing here touches the operating system: videos, songs and websites are
# URLs the page shows in its own panel, so no permission prompts, ever.
# --------------------------------------------------------------------------- #

YT_UA = {"User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"),
         "Accept-Language": "en-US,en;q=0.9"}
_YT_ID = re.compile(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"')


def _yt_simple(blob: str, key: str) -> str:
    """The "simpleText" of a renderer field. The field nests an accessibility
    label two braces deep, so a flat regex over it never matched."""
    i = blob.find(f'"{key}":')
    if i < 0:
        return ""
    m = re.search(r'"simpleText":"((?:[^"\\]|\\.)*)"', blob[i:i + 500])
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"')
    except Exception:
        return m.group(1)
_YT_CACHE: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}


def _is_live_renderer(tail: str, length: str) -> bool:
    """Detect active live streams or upcoming premieres from YouTube result JSON."""
    if not length:
        return True
    if '"style":"LIVE"' in tail or "BADGE_STYLE_TYPE_LIVE_NOW" in tail or '"isLive":true' in tail:
        return True
    if '"upcomingEventData"' in tail:
        return True
    if re.search(r'"text":\s*"\s*watching\s*"', tail, re.I):
        return True
    return False


def youtube_search(query: str, limit: int = 6) -> List[Dict[str, str]]:
    """Top results for a query, read from YouTube's own results page.

    No API key: the page carries its results as JSON and the ids are right
    there. Only the query goes to YouTube, which is the same as typing it into
    the site. Live streams are filtered out unless the query asks for live,
    and results are cached briefly so "next video" is free."""
    q = (query or "").strip()
    if not q:
        return []
    wants_live = bool(re.search(r"\b(live|livestream|live stream|24/7)\b", q, re.I))
    wants_shorts = bool(re.search(r"\bshorts?\b", q, re.I))
    cache_key = f"{q.lower()}|{int(wants_live)}|{int(wants_shorts)}"
    hit = _YT_CACHE.get(cache_key)
    if hit and time.time() - hit[0] < 600:
        return hit[1][:limit]
    import httpx

    try:
        with httpx.Client(headers=YT_UA, timeout=12, follow_redirects=True) as http:
            page = http.get("https://www.youtube.com/results",
                            params={"search_query": q}).text
    except Exception:
        return []
    regular: List[Dict[str, str]] = []
    shorts: List[Dict[str, str]] = []
    live_items: List[Dict[str, str]] = []
    seen = set()
    hits = list(_YT_ID.finditer(page))
    for n, m in enumerate(hits):
        vid = m.group(1)
        if vid in seen:
            continue
        seen.add(vid)
        # Everything about this video sits between its renderer and the next
        # one; reading past that boundary used to pick up the neighbour's
        # view count and description.
        stop = hits[n + 1].start() if n + 1 < len(hits) else m.end() + 12000
        tail = page[m.end():min(stop, m.end() + 12000)]
        title = re.search(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', tail)
        chan = re.search(r'"ownerText":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', tail)
        length = _yt_simple(tail, "lengthText")
        views = _yt_simple(tail, "shortViewCountText")
        when = _yt_simple(tail, "publishedTimeText")
        desc = ""
        snip = re.search(r'"detailedMetadataSnippets":\[\{"snippetText":\{"runs":(\[.*?\])\}', tail)
        if snip:
            try:
                desc = "".join(r.get("text", "") for r in json.loads(snip.group(1)))
            except Exception:
                desc = ""
        title_str = json.loads('"' + title.group(1) + '"') if title else "Video"
        is_live = _is_live_renderer(tail, length)
        is_short = ("/shorts/" in tail or '"overlayStyle":"SHORTS"' in tail
                    or "#shorts" in title_str.lower())
        item = {
            "id": vid,
            "title": title_str,
            "channel": json.loads('"' + chan.group(1) + '"') if chan else "",
            "length": length,
            "views": views,
            "published": when,
            "desc": desc[:280],
            "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
            "poster": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            # nocookie: no tracking until played. enablejsapi: the page hears
            # "embedding disabled" errors and skips on. controls=0: own controls.
            "embed": (f"https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&rel=0&enablejsapi=1"
                      f"&playsinline=1&controls=0&modestbranding=1&iv_load_policy=3&fs=1"),
            "watch": f"https://www.youtube.com/watch?v={vid}",
        }
        if is_live:
            live_items.append(item)
        elif is_short:
            shorts.append(item)
        else:
            regular.append(item)

    if wants_live:
        combined = live_items + regular + shorts
    elif wants_shorts:
        combined = shorts + regular + live_items
    else:
        combined = regular + shorts
        if not combined:
            combined = live_items

    out = combined[:max(limit, 12)]
    _YT_CACHE[cache_key] = (time.time(), out)
    return out[:limit]


_FRAME_BLOCK = re.compile(r"frame-ancestors\s+([^;]+)", re.I)


def embed_check(url: str) -> Dict[str, Any]:
    """Will this page allow itself to be shown inside another page?

    Sites declare it in their headers. Reading them here means the panel can
    say "this site will not open inside Aurora" instantly, instead of showing a
    blank frame and leaving the person to wonder."""
    target = _clean_url_for_view(url)
    if not target:
        return {"ok": False, "embeddable": False, "url": url,
                "why": "That is not a web address I can show."}
    import httpx

    try:
        with httpx.Client(headers=YT_UA, timeout=8, follow_redirects=True) as http:
            resp = http.head(target)
            if resp.status_code >= 400 or resp.status_code == 405:
                resp = http.get(target)
    except Exception as exc:
        return {"ok": False, "embeddable": False, "url": target,
                "why": f"Could not reach it: {str(exc)[:80]}"}

    final = str(resp.url)
    xfo = (resp.headers.get("x-frame-options") or "").strip().lower()
    csp = resp.headers.get("content-security-policy") or ""
    blocked = xfo in ("deny", "sameorigin")
    m = _FRAME_BLOCK.search(csp)
    if m:
        allowed = m.group(1).strip().lower()
        if allowed in ("'none'", "'self'") or ("localhost" not in allowed
                                               and "*" not in allowed):
            blocked = True
    title = ""
    if "html" in (resp.headers.get("content-type") or "") and resp.request.method == "GET":
        tm = re.search(r"(?is)<title[^>]*>(.*?)</title>", resp.text[:20000])
        if tm:
            title = html_mod.unescape(re.sub(r"\s+", " ", tm.group(1))).strip()[:120]
    host = final.split("//", 1)[-1].split("/")[0]
    return {"ok": True, "embeddable": not blocked, "url": final, "host": host,
            "title": title or host,
            "why": ("" if not blocked else
                    f"{host} does not allow itself to be shown inside another page.")}


_VIEW_URL = re.compile(r"^https?://[A-Za-z0-9\-._~%]+(?::\d+)?(?:/[^\s]*)?$", re.I)


def _clean_url_for_view(raw: str) -> Optional[str]:
    url = (raw or "").strip().strip("<>\"'")
    if not url:
        return None
    if not re.match(r"^[a-z]+://", url, re.I):
        url = "https://" + url
    return url if _VIEW_URL.match(url) else None


# --------------------------------------------------------------------------- #
# What the person asked for — patterns only, instant and free
# --------------------------------------------------------------------------- #

VIEW_HINT = re.compile(
    r"\b(play|put on|watch|open|go to|visit|show me|search|google|look up|"
    r"youtube|video|song|music|track|website|site|"
    r"pause|resume|skip|next|previous|stop|volume|mute|quieter|louder|"
    r"turn (?:it|the volume) (?:up|down)|sound (?:up|down)|"
    r"calendar|event|meeting|appointment|schedule|email|e-mail|mail|text|"
    r"message|directions|map|navigate|reference|references|picture|pictures|"
    r"image|images|photo|photos|pics|links|wikipedia|wiki)\b", re.I)
VIEW_NOT = re.compile(
    r"\b(how (?:do|can|would) (?:i|you)|what (?:is|are|does)|why|explain|"
    r"should i|tell me about|do you (?:know|think)|is it (?:safe|ok)|"
    r"what happens if|the difference between|"
    # "play" that is not about playing anything: idioms, sport, children,
    # games, roles — and any question about playing.
    r"play(?:ing|ed|s)? (?:it )?safe|play(?:ing|ed|s)? (?:with|against|for) |"
    r"play(?:ing|ed|s)? (?:a |the )?(?:role|part|game|games|sport|sports|match|"
    r"football|cricket|tennis|chess|cards|outside)\b|"
    r"(?:learn|learning|want|wants|wanted|love|loves|like|likes|used) to play\b|"
    r"(?:can|could|may|shall|will|would|do|did|does) (?:i|we|you|he|she|they|my|kids?|children) play|"
    r"what (?:should|can|could|do) (?:i|we|you|they|kids?) play)\b", re.I)

_V_YT_ON_OF = re.compile(
    r"\b(?:play|put on|watch|find|show(?:\s+me)?|search(?:\s+for)?|open)\s+"
    r"(?:the\s+|a\s+|some\s+|any\s+)?(?:(?:youtube|yt)\s+)?(?:video|videos|clip|clips)\s+"
    r"(?:on|from|in)\s+(?:youtube|yt)\s+(?:of|about|for|on)\s+(.+?)\s*$", re.I)
_V_YT_WHAT = re.compile(
    r"\b(?:play|put on|watch|find|show(?:\s+me)?|search(?:\s+for)?)\s+"
    r"(?:the\s+|a\s+|some\s+|any\s+)?(?:(?:youtube|yt)\s+)?(?:(?:video|videos|clip|clips)\s+(?:of|about|for)\s+)?"
    r"(.+?)\s+(?:on|from|in)\s+(?:youtube|yt)\s*$", re.I)
_V_YT_LEAD = re.compile(
    r"\b(?:play|put on|show(?:\s+me)?|watch|find|open|search(?:\s+for)?)\s+"
    r"(?:a\s+|the\s+|some\s+|any\s+)?"
    r"(?:(?:youtube|yt)\s+(?:video|videos|clip|clips)(?:\s+(?:of|about|for|on))?(?:\s+(.+))?|"
    r"(?:video|videos|clip|clips)\s+(?:of|about|for|on)\s+(.+?))\s*$", re.I)
_V_YT_TAIL = re.compile(
    r"\b(?:play|put on|show(?:\s+me)?|watch|find|open)\s+"
    r"(?:a\s+|the\s+|some\s+|any\s+)?(.+?)\s+"
    r"(?:(?:youtube|yt)\s+)?(?:video|videos|clip|clips)\s*$", re.I)
_V_YT_OPEN = re.compile(r"\b(?:open|go to|show)\s+(?:youtube|yt)\s*$", re.I)
_V_REFS = re.compile(
    r"\b(?:show(?:\s+me)?|give(?:\s+me)?|find(?:\s+me)?|get(?:\s+me)?|any)\s+"
    r"(?:some\s+|a\s+few\s+|the\s+|more\s+)?"
    r"(?:reference|references|reference\s+images?|pictures?|pics?|images?|photos?|"
    r"photographs?|visuals?|illustrations?|links?)\b"
    r"(?:\s+(?:of|for|about|on)\s+(.+?))?\s*$|"
    r"^\s*(?:references?|pictures?|images?|photos?)\s*(?:please)?\s*$", re.I)
_V_SITE_SEARCH = re.compile(
    r"\b(?:search|look\s+up|find|look\s+for)\s+(?:for\s+)?(.+?)\s+(?:in|on|at)\s+"
    r"(wikipedia|wiki|youtube|google|amazon|reddit|twitter|x|github|imdb|spotify|"
    r"maps|google\s+maps|ebay|netflix|stack\s*overflow|pinterest|instagram)\b", re.I)
SITE_SEARCH = {
    "wikipedia": "https://en.wikipedia.org/w/index.php?search=", "wiki": "https://en.wikipedia.org/w/index.php?search=",
    "youtube": "https://www.youtube.com/results?search_query=", "google": "https://www.google.com/search?q=",
    "amazon": "https://www.amazon.com/s?k=", "reddit": "https://www.reddit.com/search/?q=",
    "twitter": "https://x.com/search?q=", "x": "https://x.com/search?q=",
    "github": "https://github.com/search?q=", "imdb": "https://www.imdb.com/find/?q=",
    "spotify": "https://open.spotify.com/search/", "maps": "https://www.google.com/maps/search/",
    "googlemaps": "https://www.google.com/maps/search/", "ebay": "https://www.ebay.com/sch/i.html?_nkw=",
    "netflix": "https://www.netflix.com/search?q=", "stackoverflow": "https://stackoverflow.com/search?q=",
    "pinterest": "https://www.pinterest.com/search/pins/?q=", "instagram": "https://www.instagram.com/explore/search/keyword/?q=",
}
_V_PLAYER = re.compile(
    r"^\s*(?:please\s+)?(play|pause|resume|stop|next|skip|previous|go back|"
    r"close the player|close it|close)"
    r"(?:\s+(?:the\s+)?(?:music|song|track|video|it|player))?\s*$", re.I)
_V_MUTE = re.compile(r"^\s*(?:mute|silence)(?:\s+(?:it|the\s+(?:sound|audio|volume)))?\s*$", re.I)
_V_VOL = re.compile(
    r"\b(?:set\s+)?(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*(?:percent|%)?\b|"
    r"\b(?:turn\s+(?:it|the\s+volume)\s+(up|down)|(?:volume|sound)\s+(up|down)|(louder|quieter))\b", re.I)
_V_MAPS = re.compile(
    r"\b(?:directions?\s+to|map\s+of|navigate\s+to|where\s+is|show\s+me\s+.*?\bon\s+(?:a|the)\s+map)\s+(.+?)\s*$", re.I)
_V_CAL = re.compile(
    r"\b(?:add|put|create|schedule|book|set up)\b[^.]*?\b(?:calendar|event|meeting|appointment)\b|"
    r"\b(?:calendar|meeting|appointment)\b[^.]*?\b(?:at|on|tomorrow|next|tonight)\b", re.I)
_V_MAIL = re.compile(r"\b(?:send|write|draft|compose)\b[^.]*?\b(?:an?\s+)?(?:email|e-mail|mail)\b", re.I)
_V_SMS = re.compile(
    r"\b(?:send|write|draft)\b[^.]*?\b(?:a\s+)?(?:text|message|sms)\b|"
    r"^\s*(?:please\s+)?text\s+\w+", re.I)
_V_MUSIC = re.compile(
    r"\b(?:play|put on)\s+(?:the\s+)?(?:song|track|music|album)\s+(.+?)\s*$|"
    r"\b(?:play|put on)\s+(?:some\s+)?(.+?)\s+(?:song|music|songs)\s*$|"
    r"\b(?:play|put on)\s+(?:me\s+)?(?:some\s+)?(.+?)\s*$", re.I)
_V_URL = re.compile(
    r"\b(?:open|go to|visit|show me|launch|bring up|pull up)\s+"
    r"(?:the\s+)?(?:website\s+|site\s+|page\s+)?"
    r"((?:https?://)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)+(?:/[^\s]*)?)", re.I)
_V_SITE_WORD = re.compile(
    r"\b(?:open|go to|visit|show me)\s+(?:the\s+)?(wikipedia|reddit|twitter|x|"
    r"github|gmail|google|amazon|netflix|spotify|bbc|cnn|nytimes|stack ?overflow|"
    r"hacker ?news|linkedin|instagram|facebook|maps|google maps)\b", re.I)
_V_SEARCH = re.compile(
    r"\b(?:google|search(?:\s+the\s+web)?(?:\s+for)?|look up)\s+(.+?)\s*$", re.I)

KNOWN_SITES = {
    "wikipedia": "https://en.wikipedia.org", "reddit": "https://www.reddit.com",
    "twitter": "https://x.com", "x": "https://x.com", "github": "https://github.com",
    "gmail": "https://mail.google.com", "google": "https://www.google.com",
    "amazon": "https://www.amazon.com", "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com", "bbc": "https://www.bbc.com",
    "cnn": "https://www.cnn.com", "nytimes": "https://www.nytimes.com",
    "stackoverflow": "https://stackoverflow.com", "stack overflow": "https://stackoverflow.com",
    "hackernews": "https://news.ycombinator.com", "hacker news": "https://news.ycombinator.com",
    "linkedin": "https://www.linkedin.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "maps": "https://www.google.com/maps",
    "google maps": "https://www.google.com/maps",
}


def resolve_view(text: str) -> Optional[Dict[str, Any]]:
    """Map a request onto something the page can show. None if it is
    conversation. Patterns only — nothing here calls a model."""
    raw = (text or "").strip().rstrip(".!?")
    if not raw or not VIEW_HINT.search(raw) or VIEW_NOT.search(raw):
        return None

    # One-word commands ("pause", "next") first, before the music matcher.
    # "search X in wikipedia" opens that site's own search.
    m = _V_SITE_SEARCH.search(raw)
    if m:
        what, site = m.group(1).strip(), m.group(2).lower().replace(" ", "")
        target = SITE_SEARCH.get(site)
        if target:
            if site.startswith("wiki"):
                return {"kind": "references", "query": what, "open_article": True}
            return {"kind": "site", "url": target + urllib.parse.quote_plus(what)}

    m = _V_REFS.search(raw)
    if m:
        what = (m.group(1) or "").strip(" ,.?!")
        return {"kind": "references", "query": what or "__last__"}

    m = _V_PLAYER.match(raw)
    if m:
        word = m.group(1).lower()
        cmd = {"resume": "play", "stop": "pause", "skip": "next", "go back": "previous",
               "close the player": "close", "close it": "close", "close": "close"}.get(word, word)
        return {"kind": "player", "command": cmd}
    if _V_MUTE.search(raw):
        return {"kind": "volume", "level": 0}
    m = _V_VOL.search(raw)
    if m:
        if m.group(1):
            return {"kind": "volume", "level": int(m.group(1))}
        word = next(g for g in m.groups()[1:] if g)
        return {"kind": "volume", "delta": 20 if word.lower() in ("up", "louder") else -20}
    m = _V_MAPS.search(raw)
    if m:
        return {"kind": "maps", "query": m.group(1).strip()}
    if _V_CAL.search(raw):
        return {"kind": "calendar", "text": raw}
    m = _V_MAIL.search(raw)
    if m:
        return {"kind": "mail", "text": raw}
    m = _V_SMS.search(raw)
    if m:
        return {"kind": "sms", "text": raw}

    m = _V_YT_ON_OF.search(raw) or _V_YT_WHAT.search(raw) or _V_YT_LEAD.search(raw) or _V_YT_TAIL.search(raw)
    if m:
        q = next((g for g in m.groups() if g and g.strip()), "")
        q = re.sub(r"^(?:a|the|some|any|youtube|yt|video|videos|clip|clips)\s+", "", q.strip(), flags=re.I).strip()
        if not q or q.lower() in {"youtube", "yt", "video", "videos", "clip", "clips", "anything", "something", "random"}:
            q = "amazing science and nature documentary"
        return {"kind": "youtube", "query": q}
    if _V_YT_OPEN.search(raw):
        return {"kind": "site", "url": "https://www.youtube.com"}

    m = _V_URL.search(raw)
    if m:
        return {"kind": "site", "url": m.group(1)}
    m = _V_SITE_WORD.search(raw)
    if m:
        key = m.group(1).lower().replace("  ", " ")
        return {"kind": "site", "url": KNOWN_SITES.get(key) or KNOWN_SITES.get(key.replace(" ", ""))}

    m = _V_SEARCH.search(raw)
    if m and not re.search(r"\b(?:video|song|music)\b", raw, re.I):
        return {"kind": "search", "query": m.group(1).strip()}

    # "play X" with no site named is music: YouTube is the keyless player.
    m = _V_MUSIC.search(raw)
    if m:
        want = next((g for g in m.groups() if g), "").strip()
        vague = {"it", "that", "this", "something", "anything", "some", "music",
                 "some music", "a song", "songs", "a track", "any song", "whatever"}
        if want and want.lower() not in vague:
            # A trailer or a lecture is something to watch, not a song.
            if _V_WATCHABLE.search(want):
                return {"kind": "youtube", "query": want}
            return {"kind": "music", "query": want}
        if want:
            return {"kind": "music", "query": "top hits playlist"}
    return None


_V_WATCHABLE = re.compile(
    r"\b(trailer|teaser|documentary|episode|tutorial|lecture|interview|highlights|"
    r"vlog|ted talk|news|movie|film|match|gameplay|walkthrough|review|unboxing|"
    r"live stream|livestream|recap|explainer|how to)\b", re.I)


_itunes_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_media_lock = threading.Lock()
_MEDIA_HTTP: Any = None
_MEDIA_CACHE_MAX = 256


def _media_http() -> Any:
    global _MEDIA_HTTP
    if _MEDIA_HTTP is not None:
        return _MEDIA_HTTP
    import httpx
    with _media_lock:
        if _MEDIA_HTTP is None:
            _MEDIA_HTTP = httpx.Client(timeout=8, follow_redirects=True)
    return _MEDIA_HTTP


def _cache_put(cache: Dict[str, Tuple[float, Any]], key: str, value: Any) -> None:
    with _media_lock:
        if len(cache) >= _MEDIA_CACHE_MAX:
            oldest = min(cache, key=lambda k: cache[k][0])
            cache.pop(oldest, None)
        cache[key] = (time.time(), value)


def itunes_lookup(query: str) -> Optional[Dict[str, Any]]:
    """Track metadata and a 30-second preview from Apple's open search
    endpoint. No key, no account, and the preview is a plain audio URL that
    plays on every platform with no embed policy in the way — which makes it
    the one music source that can never be blocked."""
    q = (query or "").strip()
    if not q:
        return None
    with _media_lock:
        hit = _itunes_cache.get(q.lower())
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        resp = _media_http().get("https://itunes.apple.com/search",
                                 params={"term": q, "media": "music", "entity": "song", "limit": 6})
        rows = resp.json().get("results") or [] if resp.status_code == 200 else []
    except Exception:
        rows = []
    if not rows:
        return None
    # Prefer a studio recording over live/remix/karaoke when the person did not
    # ask for one, because "play X" means the song they know.
    def rank(r: Dict[str, Any]) -> int:
        name = (r.get("trackName") or "").lower()
        bad = any(w in name for w in ("live", "remix", "karaoke", "instrumental", "remaster"))
        asked = any(w in q.lower() for w in ("live", "remix", "karaoke", "instrumental"))
        return 0 if (asked or not bad) else 1
    rows.sort(key=rank)
    r = rows[0]
    art = (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")

    def brief(x: Dict[str, Any]) -> Dict[str, Any]:
        return {"title": x.get("trackName") or "", "artist": x.get("artistName") or "",
                "album": x.get("collectionName") or "",
                "art": (x.get("artworkUrl100") or "").replace("100x100bb", "300x300bb"),
                "preview": x.get("previewUrl") or "",
                "seconds": int((x.get("trackTimeMillis") or 0) // 1000),
                "year": (x.get("releaseDate") or "")[:4]}

    track = {
        "title": r.get("trackName") or q, "artist": r.get("artistName") or "",
        "album": r.get("collectionName") or "", "art": art,
        "year": (r.get("releaseDate") or "")[:4],
        "genre": r.get("primaryGenreName") or "",
        "seconds": int((r.get("trackTimeMillis") or 0) // 1000),
        "preview": r.get("previewUrl") or "",
        "apple": r.get("trackViewUrl") or "",
        "artist_id": r.get("artistId"),
        # Filled by enrich_track — the two extra lookups run alongside the
        # YouTube search instead of one after another.
        "top": [], "similar": [],
        "fallback_similar": [brief(x) for x in rows[1:6] if x.get("previewUrl")],
    }
    # The older name, kept for anything still reading it.
    track["queue"] = [brief(x) for x in rows[:6] if x.get("previewUrl")]
    _cache_put(_itunes_cache, q.lower(), track)
    return track


_artist_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}


def enrich_track(track: Dict[str, Any], top_f=None, similar_f=None) -> Dict[str, Any]:
    """Attach the Top Songs and Similar Songs lists. Pass futures when the
    lookups were started in parallel; otherwise they run here."""
    if not track:
        return track
    try:
        track["top"] = top_f.result() if top_f else artist_top(track.get("artist_id"), track.get("title") or "")
    except Exception:
        track["top"] = []
    try:
        track["similar"] = similar_f.result() if similar_f else genre_top(track.get("genre") or "", track.get("artist") or "")
    except Exception:
        track["similar"] = []
    if not track["similar"]:
        track["similar"] = track.get("fallback_similar") or []
    return track
_genre_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}

# Apple's genre ids, for the "what else is popular in this genre" list.
GENRE_IDS = {
    "alternative": 20, "blues": 2, "children's music": 4, "classical": 5, "country": 6,
    "dance": 17, "electronic": 7, "hip-hop/rap": 18, "hip hop": 18, "rap": 18,
    "holiday": 8, "jazz": 11, "latin": 12, "latino": 12, "new age": 13, "pop": 14,
    "r&b/soul": 15, "r&b": 15, "soul": 15, "soundtrack": 16, "world": 19,
    "rock": 21, "metal": 1153, "reggae": 24, "singer/songwriter": 10,
    "k-pop": 51, "j-pop": 27, "bollywood": 1263, "indian": 1262, "indian pop": 1263,
    "hindi": 1263, "punjabi": 1266, "tamil": 1264, "telugu": 1265, "regional indian": 1266,
    "devotional & spiritual": 1267, "sufi": 1268,
    "christian & gospel": 22, "gospel": 22, "anime": 29, "folk": 1289, "hard rock": 21,
    "punk": 21, "house": 17, "techno": 7, "trance": 7, "dubstep": 7, "indie pop": 20,
    "indie rock": 20, "afro-pop": 19, "afrobeats": 19, "arabic": 19, "french pop": 14,
}


def genre_top(genre: str, skip_artist: str = "") -> List[Dict[str, Any]]:
    """What is popular right now in the same genre, from Apple's public
    chart feed — the "Similar Songs" under the player. Songs by the artist
    already playing are left out; the Top Songs list has those."""
    gid = GENRE_IDS.get((genre or "").strip().lower())
    if not gid:
        return []
    key = str(gid)
    with _media_lock:
        hit = _genre_cache.get(key)
    if hit and time.time() - hit[0] < 6 * 3600:
        rows = hit[1]
    else:
        rows = []
        try:
            resp = _media_http().get(f"https://itunes.apple.com/us/rss/topsongs/genre={gid}/limit=25/json")
            for e in (resp.json().get("feed") or {}).get("entry") or [] if resp.status_code == 200 else []:
                preview = next((l.get("attributes", {}).get("href") for l in e.get("link") or []
                                if isinstance(l, dict) and l.get("attributes", {}).get("rel") == "enclosure"), "")
                imgs = e.get("im:image") or []
                art = (imgs[-1].get("label") if imgs else "") or ""
                rows.append({
                    "title": (e.get("im:name") or {}).get("label") or "",
                    "artist": (e.get("im:artist") or {}).get("label") or "",
                    "album": (e.get("im:collection") or {}).get("im:name", {}).get("label") or "",
                    "art": art.replace("170x170bb", "300x300bb"),
                    "preview": preview, "seconds": 0,
                    "year": ((e.get("im:releaseDate") or {}).get("label") or "")[:4],
                })
        except Exception:
            rows = []
        _cache_put(_genre_cache, key, rows)
    seen, out = set(), []
    for r in rows:
        head = (r["artist"] or "").split("&")[0].split(",")[0].strip().lower()
        if skip_artist and head and head in skip_artist.lower():
            continue
        base = re.sub(r"\s*[\(\[].*?[\)\]]", "", r["title"]).strip().lower()
        if not base or base in seen:
            continue
        seen.add(base)
        out.append(r)
        if len(out) >= 8:
            break
    return out


def artist_top(artist_id: Any, skip_title: str = "") -> List[Dict[str, Any]]:
    """An artist's best-known songs, from the same open endpoint. This is
    the "Top Songs" list under the player: what people reach for next."""
    if not artist_id:
        return []
    key = str(artist_id)
    with _media_lock:
        hit = _artist_cache.get(key)
    if hit and time.time() - hit[0] < 6 * 3600:
        rows = hit[1]
    else:
        try:
            resp = _media_http().get("https://itunes.apple.com/lookup",
                                     params={"id": key, "entity": "song", "limit": 12})
            rows = [x for x in (resp.json().get("results") or [])
                    if x.get("wrapperType") == "track" and x.get("previewUrl")] \
                if resp.status_code == 200 else []
        except Exception:
            rows = []
        _cache_put(_artist_cache, key, rows)
    out = []
    for x in rows:
        if skip_title and (x.get("trackName") or "").lower() == skip_title.lower():
            continue
        out.append({"title": x.get("trackName") or "", "artist": x.get("artistName") or "",
                    "album": x.get("collectionName") or "",
                    "art": (x.get("artworkUrl100") or "").replace("100x100bb", "300x300bb"),
                    "preview": x.get("previewUrl") or "",
                    "seconds": int((x.get("trackTimeMillis") or 0) // 1000),
                    "year": (x.get("releaseDate") or "")[:4]})
        if len(out) >= 8:
            break
    return out


DETAILS_PROMPT = """Extract the details from this request. Today is {today}.

"{text}"

Answer with JSON only. For a calendar event:
{{"title": "short event name", "start": "ISO datetime like 2026-09-14T15:00",
  "minutes": duration as a number, "notes": ""}}
For an email: {{"to": "address or empty", "subject": "...", "body": "..."}}
For a text message: {{"to": "number or name or empty", "body": "..."}}
Only include what the request actually says. If no duration is given use 60.
If no time of day is given for an event use 09:00."""


def _details(text: str, kind: str) -> Dict[str, Any]:
    """A calendar event needs a date understood, not matched. One model call,
    restricted to filling a fixed shape."""
    raw = generate_json(
        DETAILS_PROMPT.format(text=text[:400],
                              today=dt.datetime.now().strftime("%A %d %B %Y, %H:%M")),
        f"You extract the fields of a {kind} request. JSON only.", temperature=0.0)
    if not raw:
        return {}
    try:
        got = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    except Exception:
        return {}
    return got if isinstance(got, dict) else {}


def _ics(title: str, begin: dt.datetime, end: dt.datetime, notes: str) -> str:
    def stamp(d: dt.datetime) -> str:
        return d.strftime("%Y%m%dT%H%M%S")
    def esc(t: str) -> str:
        return ((t or "").replace("\\", "\\\\").replace(";", "\\;")
                .replace(",", "\\,").replace("\n", "\\n"))
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Aurora//EN", "BEGIN:VEVENT",
        f"UID:aurora-{uuid.uuid4().hex}", f"DTSTAMP:{stamp(dt.datetime.now())}",
        f"DTSTART:{stamp(begin)}", f"DTEND:{stamp(end)}",
        f"SUMMARY:{esc(title)}", f"DESCRIPTION:{esc(notes or 'Added by Aurora')}",
        "END:VEVENT", "END:VCALENDAR", ""])


def _spoken_when(d: dt.datetime) -> str:
    clock = d.strftime("%I:%M %p").lstrip("0").lower()
    return f"{d.strftime('%A')} {d.day} {d.strftime('%B')} at {clock}"


# ── what each kind of viewer request shows ────────────────────────────────
# view_payload looks the request's kind up in VIEWERS below. Each function
# returns what the panel needs plus "say", the sentence Aurora speaks.

def references_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """Pictures and the article about a thing."""
    q = req.get("query") or ""
    if q == "__last__":
        # "show references" on its own means the thing we were just discussing.
        q = last_topic.get(session_id, "")
        if not q:
            return {"kind": "references", "ok": False,
                    "say": "References for what? Name the thing and I will show you."}
    refs = references_for(reference_subject(q) or q)
    if not refs:
        return {"kind": "references", "ok": False, "say": f"I could not find references for {q}."}
    last_topic[session_id] = refs["subject"]

    n = len(refs["images"])
    say = f"Here is {refs['subject']}"
    say += f" — {refs['description']}." if refs.get("description") else "."
    say += f" {n} picture{'s' if n != 1 else ''} and the article." if n else " The article is in the panel."
    out = {"kind": "references", "ok": True, "say": say, **refs}
    if req.get("open_article"):
        out["open_url"] = refs["links"][0]["url"]
    return out


PLAYER_SAYS = {"play": "Playing.", "pause": "Paused.", "next": "Next one.",
               "previous": "Going back.", "close": "Closing the player."}


def player_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """Play, pause, next, previous, close."""
    cmd = req.get("command") or "play"
    return {"kind": "player", "ok": True, "command": cmd, "say": PLAYER_SAYS.get(cmd, "Done.")}


def volume_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """"Louder" moves the volume; "volume 30" sets it."""
    if "delta" in req:
        return {"kind": "volume", "ok": True, "delta": int(req["delta"]),
                "say": "Louder." if req["delta"] > 0 else "Quieter."}
    level = max(0, min(100, int(req.get("level") or 0)))
    return {"kind": "volume", "ok": True, "level": level,
            "say": "Muted." if level == 0 else f"Volume {level} percent."}


def maps_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    q = req.get("query") or ""
    url = "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote_plus(q)
    return {"kind": "open", "ok": True, "url": url, "say": f"Showing {q} on the map."}


def calendar_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """An event to add, as an .ics file or a Google Calendar link. Nothing is
    added until the person confirms on the page."""
    d = _details(req.get("text") or "", "calendar event")
    name = str(d.get("title") or "").strip()
    try:
        begin = dt.datetime.fromisoformat(str(d.get("start") or ""))
    except ValueError:
        begin = None
    if not name or not begin:
        return {"kind": "calendar", "ok": False,
                "say": "I could not work out the event and time — say something "
                       "like 'add dentist to my calendar tomorrow at 3pm'."}
    try:
        minutes = max(5, min(1440, int(float(d.get("minutes") or 60))))
    except (TypeError, ValueError, OverflowError):
        minutes = 60
    end = begin + dt.timedelta(minutes=minutes)
    notes = str(d.get("notes") or "")

    fmt = "%Y%m%dT%H%M%S"
    gcal = "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode({
        "action": "TEMPLATE", "text": name,
        "dates": f"{begin.strftime(fmt)}/{end.strftime(fmt)}",
        "details": notes or "Added by Aurora"})
    when = _spoken_when(begin)
    return {"kind": "calendar", "ok": True, "confirm": True,
            "title": name, "when": when, "minutes": minutes,
            "gcal": gcal, "ics": _ics(name, begin, end, notes),
            "filename": re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() + ".ics",
            "say": f"“{name}”, {when}, {minutes} minutes. Add it to "
                   "your calendar, or to Google Calendar — your choice."}


def draft_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """An email or text message, drafted in the person's own app. Never sent."""
    is_mail = req.get("kind") == "mail"
    d = _details(req.get("text") or "", "email" if is_mail else "text message")
    to = str(d.get("to") or "").strip()
    body = str(d.get("body") or "").strip()
    if is_mail:
        query = urllib.parse.urlencode({"subject": str(d.get("subject") or ""), "body": body})
        url = f"mailto:{urllib.parse.quote(to)}?{query}"
    else:
        url = f"sms:{urllib.parse.quote(to)}?&body={urllib.parse.quote(body)}"
    what = "Email" if is_mail else "Message"
    return {"kind": "open", "ok": True, "confirm": True, "url": url,
            "draft": {"to": to, "subject": d.get("subject"), "body": body},
            "say": f"{what} draft{(' to ' + to) if to else ''} ready — I have not sent it."}


def _fix_media_query(q: str) -> str:
    """Repair obvious speech-to-text typos (e.g. 'gat 6' -> 'GTA 6') when a raw
    YouTube search returns zero hits."""
    try:
        from aurora.llm import fastest_model, run_model

        fixed, _ = run_model(
            fastest_model(),
            f"Fix any typos or speech-to-text mistakes in this YouTube search query and return ONLY the corrected search query (no quotes, no explanation): {q}",
            temperature=0.0,
        )
        cleaned = (fixed or "").strip().strip("\"'")
        return cleaned if cleaned and cleaned.lower() != q.lower() and len(cleaned) < 120 else ""
    except Exception:
        return ""


def _linked_account(user_id: Optional[int], provider: str) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    try:
        from aurora import accounts
        info = accounts.connector_map(user_id).get(provider)
        if info and info.get("connected"):
            return {
                "provider": provider,
                "name": info["name"],
                "email": info["account_email"],
                "account_name": info["account_name"],
                "mode": info["mode"],
            }
    except Exception:
        pass
    return None


def youtube_view(req: Dict[str, Any], session_id: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    q = req.get("query") or ""
    results = youtube_search(q, limit=10)
    if not results and q:
        fixed = _fix_media_query(q)
        if fixed:
            results = youtube_search(fixed, limit=10)
            if results:
                q = fixed
    if not results:
        return {"kind": "youtube", "ok": False, "say": f"I could not find {q} on YouTube just now."}
    first = results[0]
    acct = _linked_account(user_id, "youtube")
    say = f"Here is {first['title']}" + (f" by {first['channel']}." if first["channel"] else ".")
    return {"kind": "youtube", "ok": True, "query": q, "results": results,
            "current": first, "account": acct, "say": say}


# Label uploads (VEVO, "Official", "Records") nearly always refuse to play
# inside another page, so for music they go to the back of the list.
LABEL_CHANNEL = re.compile(r"vevo|official|records|entertainment|\bmusic\b|t-series|"
                           r"sony|universal|warner|emi\b", re.I)


def _song_videos(track: Dict[str, Any], query: str) -> List[Dict[str, Any]]:
    """YouTube uploads of the song, found by its real title and artist, while
    the artist's top tracks and similar songs load for the player's lists:
    three lookups, one wait."""
    song = f"{track['title']} {track['artist']}" if track.get("artist") else query
    with ThreadPoolExecutor(max_workers=3) as pool:
        videos = pool.submit(youtube_search, song, 10)
        top = pool.submit(artist_top, track.get("artist_id"), track.get("title") or "")
        similar = pool.submit(genre_top, track.get("genre") or "", track.get("artist") or "")
        enrich_track(track, top, similar)
        try:
            return videos.result()
        except Exception:
            return []


def music_view(req: Dict[str, Any], session_id: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """A song. The player card is built from the real track on iTunes (title,
    artist, artwork, a preview that always plays), with YouTube uploads to
    play it in full."""
    q = req.get("query") or ""
    track = itunes_lookup(q)
    results = _song_videos(track, q) if track else youtube_search(q, limit=10)
    results = ([r for r in results if not LABEL_CHANNEL.search(r.get("channel") or "")]
               + [r for r in results if LABEL_CHANNEL.search(r.get("channel") or "")])
    if not results and not (track and track.get("preview")):
        return {"kind": "music", "ok": False, "say": f"I could not find {q} on YouTube just now."}

    if track and track.get("artist"):
        name = f"{track['title']} by {track['artist']}"
    else:
        name = track["title"] if track else q
    quoted = urllib.parse.quote(q)
    links = {"spotify": "https://open.spotify.com/search/" + quoted,
             "apple": (track or {}).get("apple") or "https://music.apple.com/search?term=" + quoted,
             "ytmusic": "https://music.youtube.com/search?q=" + quoted}
    acct = _linked_account(user_id, "spotify")
    return {"kind": "music", "ok": True, "query": q, "results": results,
            "current": results[0] if results else None, "track": track,
            "links": links, "account": acct, "say": f"Playing {name}."}


def search_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    q = req.get("query") or ""
    url = "https://duckduckgo.com/?q=" + urllib.parse.quote_plus(q) + "&kae=d"
    return {"kind": "site", "ok": True, "url": url, "embeddable": True,
            "title": f"Search: {q}", "host": "duckduckgo.com", "say": f"Searching for {q}."}


def site_view(req: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """A website: shown in the panel if it allows that, otherwise opened in a
    new tab (most sites refuse to be framed)."""
    check = embed_check(req.get("url") or "")
    if not check.get("ok"):
        return {"kind": "site", "ok": False, "say": check.get("why")}
    say = (f"Opening {check['host']}." if check["embeddable"]
           else f"Opening {check['host']} in a new tab.")
    return {"kind": "site", "ok": True, "url": check["url"], "embeddable": check["embeddable"],
            "title": check["title"], "host": check["host"], "say": say}


VIEWERS = {
    "references": references_view,
    "player": player_view,
    "volume": volume_view,
    "maps": maps_view,
    "calendar": calendar_view,
    "mail": draft_view,
    "sms": draft_view,
    "youtube": youtube_view,
    "music": music_view,
    "search": search_view,
    "site": site_view,
}


def view_payload(req: Dict[str, Any], session_id: str = "", *, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Turn a viewer request ("play X", "open Y", "add Z to my calendar")
    into what the panel shows and what Aurora says."""
    kind = req.get("kind")
    viewer = VIEWERS.get(kind)
    if viewer is None:
        return {"kind": kind, "ok": False, "say": "I cannot show that."}
    if kind in ("youtube", "music"):
        return viewer(req, session_id, user_id=user_id)
    return viewer(req, session_id)
