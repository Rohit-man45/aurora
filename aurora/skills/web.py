"""Live grounding: when to search, where to search, and what to quote.

`wants_web` keeps the search off the path of ordinary conversation; the
back ends are tried best-first and degrade to a keyless one."""

from __future__ import annotations

import concurrent.futures as cf
from contextlib import contextmanager
import datetime as dt
import html as html_mod
import os
import re
import threading
from typing import Any, Dict, List


# --------------------------------------------------------------------------- #
# Live grounding
#
# Live sources for questions about today, cited in the answer. Works with no
# key (Wikipedia, DuckDuckGo); a Brave or Tavily key is used when present.
# --------------------------------------------------------------------------- #

# Wikipedia's API returns 403 to a User-Agent with no way to contact the
# operator — their bot policy requires it, and the REST endpoints are more
# forgiving than the action API, which is what made this fail silently.
WEB_UA = ("Aurora/3.0 (personal multimodal companion, single local user; "
          "+http://localhost:8000) httpx")
WEB_TIMEOUT = 9.0
WEB_MAX_SOURCES = 4
WEB_SNIPPET = 1100          # chars kept per source
WEB_TOTAL = 6500            # chars of grounding injected at most

# A question the model cannot answer from memory, because the answer moves.
RECENCY = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|this (?:week|month|year|morning)|"
    r"right now|currently|current|latest|newest|recent|recently|just (?:now|released)|"
    r"news|headline|breaking|update[ds]?|"
    r"price|cost|stock|share price|exchange rate|rate today|"
    # "results" alone is not a web trigger: "based on my results" is a
    # question about the user's own lab report, and searching the web for it
    # returned Namibia and a sleep-deprivation article.
    r"final score|standings|fixture|who won|winner|league table|"
    r"weather|forecast|temperature outside|"
    r"release date|when is|when does|when did|"
    r"20(?:2[5-9]|3\d))\b", re.I)

ASK_SEARCH = re.compile(
    r"\b(search(?: for| the web| online)?|look (?:it )?up|google|"
    r"find out|check online|on the web|what does the internet say|"
    r"any news (?:on|about))\b", re.I)

URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')]+", re.I)


# A recency word inside a first-person symptom is not a request for the news.
# "my knee has hurt since yesterday" used to fetch three web pages and put
# them in front of a consultation, costing a second of silence to do it.
PERSONAL_SYMPTOM = re.compile(
    r"\b(i|i'?m|i'?ve|my|me)\b[^.?!]{0,60}?\b(feel|felt|feeling|hurt|hurts|hurting|"
    r"ache|aches|aching|pain|painful|sick|unwell|ill|fever|temperature|cough|cold|"
    r"flu|nausea|nauseous|vomit\w*|dizzy|faint|tired|exhausted|sore|swollen|rash|"
    r"bleed\w*|injur\w*|sprain\w*|anxious|anxiety|depressed|stressed|insomnia)\b",
    re.I)


WORLD_QUESTION = re.compile(
    r"\?|\b(what(?:'s| is| are| was| were| happened)|when (?:is|was|does|did)|"
    r"who (?:is|was|won)|where (?:is|was)|which\b|how (?:much|many)|"
    r"any news|tell me the)\b", re.I)


_PURE_CALENDAR = re.compile(
    r"^\s*(?:what\s+(?:day|date|time)\s+(?:is|was|will\s+be)\s+(?:today|tomorrow|yesterday|it|now)|"
    r"what\s+is\s+(?:today|tomorrow|yesterday)(?:'s)?(?:\s+(?:day|date))?|"
    r"which\s+day\s+(?:is|was)\s+(?:today|tomorrow|yesterday))\s*[?.!]*\s*$",
    re.I,
)

_CASUAL_GREETING = re.compile(
    r"^\s*(?:hi|hey|hello|yo|hiya|good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+(?:are|r|have|was)\s+(?:you|u|things|everything|your\s+day)|"
    r"what(?:'s| is)\s+up|how(?:'s| is)\s+it\s+going)\b",
    re.I,
)
_LIVE_TOPIC = re.compile(
    r"\b(news|weather|forecast|temperature|price|cost|stock|rate|score|"
    r"standings|match|won|winner|latest|newest|release|song|movie|headline|search|look up)\b",
    re.I,
)


_TITLE_BY_CREATOR = re.compile(
    r"^\s*(?:[a-z0-9'\"-]+\s+){1,5}by\s+[a-z0-9'\"-]+(?:\s+[a-z0-9'\"-]+){0,3}\s*\??\s*$",
    re.I,
)
_BY_STOP = re.compile(
    r"\b(?:remind|timer|schedule|stand\s+by|pass\s+by|drop\s+by|come\s+by|go\s+by|"
    r"step\s+by\s+step|day\s+by\s+day|side\s+by\s+side|one\s+by\s+one|"
    r"tonight|tomorrow|today|morning|evening|night|myself|now|then|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"am|pm|\d{1,2}:\d{2}|email|mail|phone|car|bus|train|hand)\b",
    re.I,
)
_ENTITY_MEDIA = re.compile(
    r"\b(?:who\s+(?:sang|wrote|composed|directed|produced|released|created)|"
    r"(?:song|track|single|album|mixtape|ep|movie|film|web\s+series|tv\s+show)\s+"
    r"(?:by|called|named|from)|when\s+(?:did|was)\s+.{2,40}\s+released)\b",
    re.I,
)


def _wants_entity_web(raw: str) -> bool:
    if not raw:
        return False
    if _ENTITY_MEDIA.search(raw):
        return True
    if _TITLE_BY_CREATOR.match(raw) and not _BY_STOP.search(raw):
        return True
    return False


def wants_web(text: str) -> bool:
    """Whether this turn should be grounded. Deliberately conservative: a
    needless search costs a second of silence in a spoken conversation, and
    most questions genuinely do not need one."""
    raw = text or ""
    if URL_IN_TEXT.search(raw) or ASK_SEARCH.search(raw):
        return True            # asked for outright, or a link to read
    if _PURE_CALENDAR.match(raw):
        return False           # answered deterministically from CURRENT CLOCK
    if _CASUAL_GREETING.match(raw) and not _LIVE_TOPIC.search(raw):
        return False
    if _wants_entity_web(raw):
        return True
    if not RECENCY.search(raw):
        return False
    # "since yesterday", "this morning" — describing when a symptom started,
    # not asking what happened in the world. A question in the same breath
    # ("I'm tired today, what's the latest news?") is still a question.
    return not PERSONAL_SYMPTOM.search(raw) or bool(WORLD_QUESTION.search(raw))


_HTTP_POOL: Any = None
_HTTP_LOCK = threading.Lock()


def _shared_http() -> Any:
    """Thread-safe persistent keep-alive pool across web grounding backends."""
    global _HTTP_POOL
    if _HTTP_POOL is not None:
        return _HTTP_POOL
    import httpx
    with _HTTP_LOCK:
        if _HTTP_POOL is None:
            _HTTP_POOL = httpx.Client(
                headers={"User-Agent": WEB_UA},
                timeout=WEB_TIMEOUT,
                follow_redirects=True,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
    return _HTTP_POOL


@contextmanager
def http_client() -> Any:
    yield _shared_http()


_TAG_DROP = re.compile(
    r"(?is)<(script|style|noscript|svg|nav|footer|header|form|aside|template)[^>]*>.*?</\1>")
_TAGS = re.compile(r"(?s)<[^>]+>")


def readable(raw_html: str, limit: int = WEB_SNIPPET) -> str:
    """Strip a page to the prose a model can use."""
    body = raw_html
    m = re.search(r"(?is)<(article|main)[^>]*>(.*?)</\1>", body)
    if m:
        body = m.group(2)
    body = _TAG_DROP.sub(" ", body)
    body = _TAGS.sub(" ", body)
    body = html_mod.unescape(body)
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    body = re.sub(r"(?:\s*\n\s*){2,}", "\n", body)
    return body.strip()[:limit]


def fetch_page(url: str, limit: int = WEB_SNIPPET) -> Dict[str, Any]:
    """Read one page. Used both to deepen a search hit and to answer 'what does
    this link say'."""
    try:
        with http_client() as http:
            resp = http.get(url)
        if resp.status_code >= 400:
            return {"url": url, "ok": False, "error": f"HTTP {resp.status_code}"}
        ctype = (resp.headers.get("content-type") or "").lower()
        if "html" not in ctype and "text" not in ctype and "json" not in ctype:
            return {"url": url, "ok": False, "error": f"not readable ({ctype[:30]})"}
        title = ""
        tm = re.search(r"(?is)<title[^>]*>(.*?)</title>", resp.text)
        if tm:
            title = html_mod.unescape(_TAGS.sub("", tm.group(1))).strip()[:160]
        return {"url": url, "ok": True, "title": title or url,
                "text": readable(resp.text, limit)}
    except Exception as exc:
        return {"url": url, "ok": False, "error": str(exc)[:90]}


# --------------------------------------------------------------------------- #
# Search back ends, best first
# --------------------------------------------------------------------------- #

def _search_brave(query: str, limit: int) -> List[Dict[str, str]]:
    key = os.getenv("BRAVE_API_KEY", "").strip()
    if not key:
        return []
    resp = _shared_http().get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": limit},
        headers={"X-Subscription-Token": key, "Accept": "application/json", "User-Agent": WEB_UA},
    )
    resp.raise_for_status()
    out = []
    for hit in (resp.json().get("web", {}).get("results") or [])[:limit]:
        out.append({"title": hit.get("title") or "", "url": hit.get("url") or "",
                    "snippet": readable(hit.get("description") or "", 320),
                    "via": "brave"})
    return out


def _search_tavily(query: str, limit: int) -> List[Dict[str, str]]:
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key:
        return []
    resp = _shared_http().post(
        "https://api.tavily.com/search",
        json={"api_key": key, "query": query, "max_results": limit, "search_depth": "basic"},
    )
    resp.raise_for_status()
    out = []
    for hit in (resp.json().get("results") or [])[:limit]:
        out.append({"title": hit.get("title") or "", "url": hit.get("url") or "",
                    "snippet": readable(hit.get("content") or "", 420),
                    "via": "tavily"})
    return out


_MUSIC_CHART_QUERY = re.compile(
    r"\b(songs?|music|tracks?|singles?|albums?|billboard|chart|hits?|spotify|apple music)\b",
    re.I,
)
_MOVIE_CHART_QUERY = re.compile(
    r"\b(movies?|films?|cinema|theaters?|theatres?|box office|blockbusters?|streaming releases?)\b",
    re.I,
)


def _search_apple_charts(query: str, limit: int) -> List[Dict[str, str]]:
    """Live most-played music & top movie charts from Apple public feeds."""
    out: List[Dict[str, str]] = []
    if _MUSIC_CHART_QUERY.search(query or ""):
        with http_client() as http:
            for region, label in (("in", "India"), ("us", "Global/US")):
                try:
                    resp = http.get(
                        f"https://rss.applemarketingtools.com/api/v2/{region}/music/most-played/8/songs.json",
                        timeout=5.0,
                    )
                    if resp.status_code != 200:
                        continue
                    results = (resp.json().get("feed") or {}).get("results") or []
                    if not results:
                        continue
                    lines = []
                    for idx, song in enumerate(results[:8], 1):
                        name = song.get("name") or ""
                        artist = song.get("artistName") or ""
                        rel = song.get("releaseDate") or ""
                        genres = ", ".join(g.get("name", "") for g in (song.get("genres") or []) if g.get("name") != "Music")
                        lines.append(f"{idx}. {name} by {artist} (released {rel}{', ' + genres if genres else ''})")
                    out.append({
                        "title": f"Apple Music Top & New Songs ({label}, updated today)",
                        "url": results[0].get("url") or f"https://music.apple.com/{region}/browse",
                        "snippet": "Top trending and latest chart songs right now: " + "; ".join(lines),
                        "via": "apple-charts",
                    })
                    if len(out) >= limit:
                        break
                except Exception:
                    continue
    if _MOVIE_CHART_QUERY.search(query or "") and len(out) < limit:
        with http_client() as http:
            for region, label in (("in", "India"), ("us", "Global/US")):
                try:
                    resp = http.get(
                        f"https://itunes.apple.com/{region}/rss/topmovies/limit=8/json",
                        timeout=5.0,
                    )
                    if resp.status_code != 200:
                        continue
                    entries = (resp.json().get("feed") or {}).get("entry") or []
                    if not entries:
                        continue
                    lines = []
                    for idx, mv in enumerate(entries[:8], 1):
                        title = (mv.get("im:name") or {}).get("label") or ""
                        artist = (mv.get("im:artist") or {}).get("label") or ""
                        rel = (mv.get("im:releaseDate") or {}).get("label", "")[:10]
                        genre = ((mv.get("category") or {}).get("attributes") or {}).get("label") or ""
                        lines.append(f"{idx}. {title} (dir. {artist}, {genre}, released {rel})")
                    out.append({
                        "title": f"Top & Latest Movies ({label}, live chart)",
                        "url": f"https://tv.apple.com/{region}",
                        "snippet": "Current top and recent movie releases: " + "; ".join(lines),
                        "via": "apple-charts",
                    })
                    if len(out) >= limit:
                        break
                except Exception:
                    continue
    return out


def _search_gnews_rss(query: str, limit: int) -> List[Dict[str, str]]:
    """Live headlines & snippets via Google News RSS (fast, reliable, keyless)."""
    import xml.etree.ElementTree as ET

    gnews_stop = {
        "the", "and", "for", "with", "that", "this", "from", "what", "when",
        "where", "how", "why", "news", "latest", "headline", "headlines", "about",
    }
    terms = [
        w for w in re.findall(r"[a-z0-9]+", (query or "").lower())
        if len(w) > 2 and w not in gnews_stop
    ]
    out: List[Dict[str, str]] = []
    seen_titles = set()
    with http_client() as http:
        for gl, ceid in (("IN", "IN:en"), ("US", "US:en")):
            if len(out) >= limit:
                break
            try:
                resp = http.get(
                    "https://news.google.com/rss/search",
                    params={"q": query, "hl": "en", "gl": gl, "ceid": ceid},
                    timeout=6.0,
                )
                if resp.status_code != 200:
                    continue
                root = ET.fromstring(resp.text)
                for item in root.findall(".//item"):
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    src_el = item.find("source")
                    src_name = (src_el.text or "").strip() if src_el is not None and src_el.text else ""
                    raw_desc = (item.findtext("description") or "").strip()
                    desc = readable(raw_desc, 360) if raw_desc else ""
                    if not title or not link or title.lower() in seen_titles:
                        continue
                    hay = f"{title} {desc}".lower()
                    if terms and not any(t in hay for t in terms):
                        continue
                    seen_titles.add(title.lower())
                    snippet_parts = [title]
                    if desc and desc.lower() not in title.lower():
                        snippet_parts.append(desc)
                    if pub:
                        snippet_parts.append(f"Published: {pub[:22]}")
                    if src_name:
                        snippet_parts.append(f"Source: {src_name}")
                    out.append({
                        "title": title[:160],
                        "url": link,
                        "snippet": " — ".join(snippet_parts)[:WEB_SNIPPET],
                        "via": "google-news",
                    })
                    if len(out) >= limit:
                        break
            except Exception:
                continue
    return out


def _search_wikipedia(query: str, limit: int) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    with http_client() as http:
        wiki = http.get("https://en.wikipedia.org/w/rest.php/v1/search/page",
                        params={"q": query, "limit": min(3, limit)}, timeout=3.5)
        titles = [p.get("title") for p in (wiki.json().get("pages") or []) if p.get("title")]
        for title in titles[:limit]:
            slug = title.replace(" ", "_")
            page = http.get("https://en.wikipedia.org/api/rest_v1/page/summary/" + slug, timeout=3.5)
            if page.status_code != 200:
                continue
            data = page.json()
            extract = (data.get("extract") or "").strip()
            if not extract:
                continue
            out.append({
                "title": data.get("title") or title,
                "url": (data.get("content_urls", {}).get("desktop", {}).get("page")
                        or f"https://en.wikipedia.org/wiki/{slug}"),
                "snippet": extract[:WEB_SNIPPET], "via": "wikipedia"})
    return out


def _search_duckduckgo(query: str, limit: int) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    with http_client() as http:
        resp = http.get("https://api.duckduckgo.com/",
                        params={"q": query, "format": "json", "no_html": 1}, timeout=3.5)
        data = resp.json()
        abstract = (data.get("AbstractText") or "").strip()
        if abstract:
            out.append({"title": data.get("Heading") or query,
                        "url": data.get("AbstractURL") or "",
                        "snippet": abstract[:WEB_SNIPPET], "via": "duckduckgo"})
        for topic in (data.get("RelatedTopics") or []):
            if len(out) >= limit:
                break
            text = (topic.get("Text") or "").strip()
            url = (topic.get("FirstURL") or "")
            if "duckduckgo.com" in url:
                continue
            if text and url:
                out.append({"title": text[:80], "url": url,
                            "snippet": text[:600], "via": "duckduckgo"})
    return out


def _search_itunes_entity(query: str, limit: int) -> List[Dict[str, str]]:
    """Lookup song/artist release metadata via Apple iTunes Open Search."""
    if not (_MUSIC_CHART_QUERY.search(query or "") or _wants_entity_web(query)):
        return []
    cleaned = re.sub(r"\bby\b", " ", query or "", flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return []
    try:
        from aurora.skills.media import itunes_lookup
        track = itunes_lookup(cleaned)
    except Exception:
        return []
    if not track:
        return []
    parts = [f"{track.get('title')} by {track.get('artist')}"]
    if track.get("album"):
        parts.append(f"Album/EP: {track['album']}")
    if track.get("year"):
        parts.append(f"Released: {track['year']}")
    if track.get("genre"):
        parts.append(f"Genre: {track['genre']}")
    return [{
        "title": f"{track.get('title')} — {track.get('artist')} (Apple Music)",
        "url": track.get("apple") or "https://music.apple.com",
        "snippet": "; ".join(parts),
        "via": "itunes",
    }][:limit]


def _search_keyless(query: str, limit: int) -> List[Dict[str, str]]:
    """Keyless live search: music/entity metadata + Wikipedia + DDG + News RSS."""
    out: List[Dict[str, str]] = []
    seen_urls = set()

    def _extend(hits: List[Dict[str, str]]) -> None:
        for h in hits:
            u = (h.get("url") or "").strip()
            if u and u in seen_urls:
                continue
            if u:
                seen_urls.add(u)
            out.append(h)
            if len(out) >= limit:
                break

    wants_news = bool(re.search(r"\b(news|headlines?|breaking|today|yesterday|update[ds]?)\b", query or "", re.I))
    for fetcher, cap in (
        (_search_apple_charts, limit),
        (_search_itunes_entity, 1),
        (_search_gnews_rss, limit if wants_news else min(2, limit)),
    ):
        if len(out) >= limit:
            break
        try:
            _extend(fetcher(query, min(cap, limit - len(out))))
        except Exception:
            pass

    if len(out) < limit:
        rem = limit - len(out)
        wiki_q = re.sub(r"\bby\b", " ", query or "", flags=re.I)
        wiki_q = re.sub(r"\s+", " ", wiki_q).strip() or query
        with cf.ThreadPoolExecutor(max_workers=2) as pool:
            f_wiki = pool.submit(_search_wikipedia, wiki_q, rem)
            f_ddg = pool.submit(_search_duckduckgo, query, rem)
            for fut in (f_wiki, f_ddg):
                if len(out) >= limit:
                    break
                try:
                    _extend(fut.result(timeout=4.5))
                except Exception:
                    pass
    return out[:limit]


def search_engine() -> str:
    """The engine search_web will use, for showing to the person."""
    if os.getenv("BRAVE_API_KEY", "").strip():
        return "Brave Search"
    if os.getenv("TAVILY_API_KEY", "").strip():
        return "Tavily"
    return "Google News, Apple Charts & Web"


def search_web(query: str, limit: int = WEB_MAX_SOURCES) -> List[Dict[str, str]]:
    """Search results, from the best back end that is actually configured."""
    query = (query or "").strip()
    if not query:
        return []
    for backend in (_search_brave, _search_tavily, _search_keyless):
        try:
            hits = backend(query, limit)
        except Exception:
            hits = []
        if hits:
            return hits
    return []


def gather_sources(text: str, deepen: bool = True) -> List[Dict[str, Any]]:
    """Sources for this turn: any URL the user pasted is read directly, and
    otherwise the question is searched. Thin search snippets are deepened by
    fetching the page, in parallel so the extra pages cost one round trip."""
    urls = URL_IN_TEXT.findall(text or "")[:2]
    sources: List[Dict[str, Any]] = []

    if urls:
        with cf.ThreadPoolExecutor(max_workers=2) as pool:
            for got in pool.map(fetch_page, urls):
                if got.get("ok"):
                    sources.append({"title": got["title"], "url": got["url"],
                                    "snippet": got["text"], "via": "link"})
        if sources:
            return sources

    query = ASK_SEARCH.sub("", text or "").strip(" ?.!,") or (text or "")
    hits = search_web(query)
    if not hits and query:
        try:
            from aurora.llm import fastest_model, run_model

            fixed, _ = run_model(
                fastest_model(),
                f"Fix typos/misspellings in this web search query and return ONLY the clean search query: {query}",
                temperature=0.0,
            )
            cleaned = (fixed or "").strip().strip("\"'")
            if cleaned and cleaned.lower() != query.lower() and len(cleaned) < 120:
                hits = search_web(cleaned)
        except Exception:
            pass
    if not hits:
        return []

    thin = [h for h in hits if len(h.get("snippet") or "") < 400
            and h.get("via") not in ("google-news", "apple-charts")][:2]
    if deepen and thin:
        with cf.ThreadPoolExecutor(max_workers=len(thin)) as pool:
            pages = list(pool.map(lambda h: fetch_page(h["url"]), thin))
        for hit, page in zip(thin, pages):
            if page.get("ok") and len(page.get("text") or "") > len(hit["snippet"]):
                hit["snippet"] = page["text"]
    return hits


def sources_block(sources: List[Dict[str, Any]], start: int = 1) -> str:
    """The grounding text handed to the model, numbered so it can cite."""
    if not sources:
        return ""
    today = dt.date.today().strftime("%d %B %Y")
    parts = [
        f"LIVE SOURCES. Today is {today}. The following was just fetched from "
        "the web for this question. Your own training is older than this, so "
        "where they disagree the sources win.",
        "Answer from these. Attribute in WORDS, the way you would speaking "
        "aloud — 'according to the Wikipedia article on…', 'the page says…' — "
        "and never with bracket numbers like [1]. Every word here is read out "
        "by a voice: '[1]' is pronounced 'one' and makes the sentence "
        "nonsense. The reader can see the numbered links beside your answer, "
        "so naming the source in speech is enough. If the sources do not "
        "actually answer the question, say so plainly and say what they do "
        "cover rather than filling the gap from memory.",
    ]
    used = 0
    for i, src in enumerate(sources, start):
        chunk = (f"[{i}] {src.get('title') or src.get('url')} "
                 f"({src.get('url')})\n{(src.get('snippet') or '').strip()}")
        if used + len(chunk) > WEB_TOTAL:
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n\n".join(parts)
