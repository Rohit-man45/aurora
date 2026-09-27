"""Live grounding: when to search, where to search, and what to quote.

`wants_web` keeps the search off the path of ordinary conversation; the
back ends are tried best-first and degrade to a keyless one."""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import html as html_mod
import os
import re
from typing import Any, Dict, List


# --------------------------------------------------------------------------- #
# Live grounding
#
# Everything a model knows is frozen at its training cut-off, which is the one
# gap a companion cannot talk its way around: ask about today and it will
# either refuse or invent. This layer gives Aurora real sources and makes her
# cite them.
#
# It works with no API key at all — Wikipedia and DuckDuckGo's instant-answer
# endpoint are both open, and any URL can be read directly. A Brave or Tavily
# key (both have free tiers) is used in preference when present, because
# general web search beats an encyclopedia for anything recent.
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


def wants_web(text: str) -> bool:
    """Whether this turn should be grounded. Deliberately conservative: a
    needless search costs a second of silence in a spoken conversation, and
    most questions genuinely do not need one."""
    raw = text or ""
    if URL_IN_TEXT.search(raw) or ASK_SEARCH.search(raw):
        return True            # asked for outright, or a link to read
    if not RECENCY.search(raw):
        return False
    # "since yesterday", "this morning" — describing when a symptom started,
    # not asking what happened in the world. A question in the same breath
    # ("I'm tired today, what's the latest news?") is still a question.
    return not PERSONAL_SYMPTOM.search(raw) or bool(WORLD_QUESTION.search(raw))


def _http() -> Any:
    import httpx

    return httpx.Client(headers={"User-Agent": WEB_UA}, timeout=WEB_TIMEOUT,
                        follow_redirects=True)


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
        with _http() as http:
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
    import httpx

    with httpx.Client(timeout=WEB_TIMEOUT, headers={
            "X-Subscription-Token": key, "Accept": "application/json",
            "User-Agent": WEB_UA}) as http:
        resp = http.get("https://api.search.brave.com/res/v1/web/search",
                        params={"q": query, "count": limit})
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
    import httpx

    with httpx.Client(timeout=WEB_TIMEOUT, headers={"User-Agent": WEB_UA}) as http:
        resp = http.post("https://api.tavily.com/search",
                         json={"api_key": key, "query": query,
                               "max_results": limit, "search_depth": "basic"})
    resp.raise_for_status()
    out = []
    for hit in (resp.json().get("results") or [])[:limit]:
        out.append({"title": hit.get("title") or "", "url": hit.get("url") or "",
                    "snippet": readable(hit.get("content") or "", 420),
                    "via": "tavily"})
    return out


def _search_keyless(query: str, limit: int) -> List[Dict[str, str]]:
    """Wikipedia plus DuckDuckGo's instant-answer endpoint. Both are open and
    need no key; between them they cover factual and encyclopedic questions
    well, which is most of what gets asked."""
    out: List[Dict[str, str]] = []
    try:
        with _http() as http:
            wiki = http.get("https://en.wikipedia.org/w/rest.php/v1/search/page",
                            params={"q": query, "limit": min(3, limit)})
            titles = [p.get("title") for p in (wiki.json().get("pages") or [])
                      if p.get("title")]
            for title in titles[:limit]:
                slug = title.replace(" ", "_")
                page = http.get(
                    "https://en.wikipedia.org/api/rest_v1/page/summary/" + slug)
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
    except Exception:
        pass
    if len(out) < limit:
        try:
            with _http() as http:
                resp = http.get("https://api.duckduckgo.com/",
                                params={"q": query, "format": "json", "no_html": 1})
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
                # DuckDuckGo's related links point back into its own
                # disambiguation pages, which are not readable sources.
                if "duckduckgo.com" in url:
                    continue
                if text and url:
                    out.append({"title": text[:80], "url": url,
                                "snippet": text[:600], "via": "duckduckgo"})
        except Exception:
            pass
    return out[:limit]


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
    if not hits:
        return []

    thin = [h for h in hits if len(h.get("snippet") or "") < 400][:2]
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
