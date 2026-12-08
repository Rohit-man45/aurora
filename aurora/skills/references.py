"""Pictures and links beside an answer, from open sources (Wikipedia,
Commons, Openverse) with credit and licence carried through."""

from __future__ import annotations

from collections import OrderedDict
import concurrent.futures as cf
from contextlib import contextmanager
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from aurora.skills.web import WEB_UA, http_client


# --------------------------------------------------------------------------- #
# References — pictures and links beside an answer
#
# Pictures and a link beside an answer about a thing, from keyless open
# sources: Wikipedia, Wikimedia Commons and Openverse.
# --------------------------------------------------------------------------- #

REF_IMAGES = 6
REF_TIMEOUT = 4.0           # per source; a slow image host must not hold the strip
_REF_CACHE_MAX = 128
_ref_lock = threading.Lock()
_ref_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_REF_HTTP: Any = None


@contextmanager
def _ref_http() -> Any:
    global _REF_HTTP
    if _REF_HTTP is None:
        import httpx
        with _ref_lock:
            if _REF_HTTP is None:
                _REF_HTTP = httpx.Client(headers={"User-Agent": WEB_UA}, timeout=REF_TIMEOUT,
                                         follow_redirects=True)
    yield _REF_HTTP


class _BoundedTopics(OrderedDict):
    def __setitem__(self, key: str, value: str) -> None:
        with _ref_lock:
            super().__setitem__(key, value)
            self.move_to_end(key)
            while len(self) > 256:
                self.popitem(last=False)


last_topic: Dict[str, str] = _BoundedTopics()      # session -> subject of the last references


def _wiki_summary(title: str) -> Dict[str, Any]:
    try:
        with _ref_http() as http:
            r = http.get("https://en.wikipedia.org/api/rest_v1/page/summary/"
                         + urllib.parse.quote(title.replace(" ", "_")))
        return r.json() if r.status_code == 200 else {}
    except Exception:
        return {}


def _commons_images(subject: str, limit: int) -> List[Dict[str, Any]]:
    try:
        with _ref_http() as http:
            r = http.get("https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "generator": "search", "gsrsearch": subject,
                "gsrnamespace": 6, "gsrlimit": limit * 2,
                "prop": "imageinfo", "iiprop": "url|extmetadata|mime",
                "iiurlwidth": 520, "format": "json"})
        pages = list((r.json().get("query", {}).get("pages") or {}).values())
    except Exception:
        return []
    out = []
    for p in sorted(pages, key=lambda x: x.get("index", 0)):
        ii = (p.get("imageinfo") or [{}])[0]
        if not (ii.get("mime") or "").startswith("image/") or "svg" in (ii.get("mime") or ""):
            continue
        md = ii.get("extmetadata") or {}
        title = re.sub(r"^File:|\.[a-z]{3,4}$", "", p.get("title") or "", flags=re.I)
        out.append({
            "thumb": ii.get("thumburl") or ii.get("url"), "url": ii.get("url"),
            "title": title[:90], "source": "Wikimedia Commons",
            "page": ii.get("descriptionurl") or "",
            "credit": re.sub(r"<[^>]+>", "", (md.get("Artist", {}) or {}).get("value", ""))[:60],
            "license": (md.get("LicenseShortName", {}) or {}).get("value", ""),
        })
        if len(out) >= limit:
            break
    return out


def _openverse_images(subject: str, limit: int) -> List[Dict[str, Any]]:
    try:
        with _ref_http() as http:
            r = http.get("https://api.openverse.org/v1/images/",
                         params={"q": subject, "page_size": limit})
        rows = r.json().get("results") or [] if r.status_code == 200 else []
    except Exception:
        return []
    return [{"thumb": x.get("thumbnail") or x.get("url"), "url": x.get("url"),
             "title": (x.get("title") or subject)[:90], "source": x.get("source") or "Openverse",
             "page": x.get("foreign_landing_url") or "", "credit": (x.get("creator") or "")[:60],
             "license": (x.get("license") or "").upper()} for x in rows if x.get("url")]


def references_for(query: str, want_images: int = REF_IMAGES) -> Optional[Dict[str, Any]]:
    """Pictures and links for a subject. None when Wikipedia has nothing close,
    which is the signal that this is not a thing with references."""
    subject = (query or "").strip()
    if len(subject) < 2:
        return None
    key = subject.lower()
    with _ref_lock:
        hit = _ref_cache.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]

    try:
        with http_client() as http:
            r = http.get("https://en.wikipedia.org/w/rest.php/v1/search/page",
                         params={"q": subject, "limit": 4})
        pages = r.json().get("pages") or [] if r.status_code == 200 else []
    except Exception:
        pages = []
    if not pages:
        return None
    top = pages[0]

    # The three slow calls run together; the whole strip costs one round trip.
    pool = cf.ThreadPoolExecutor(max_workers=3)
    f_sum = pool.submit(_wiki_summary, top["title"])
    f_com = pool.submit(_commons_images, top["title"], want_images)
    f_ov = pool.submit(_openverse_images, top["title"], 4)
    # The article is the one thing worth waiting for; images are welcome if
    # they arrive in time and skipped if not.
    try:
        summary = f_sum.result(timeout=REF_TIMEOUT + 0.5)
    except Exception:
        summary = {}
    commons, openverse = [], []
    try:
        commons = f_com.result(timeout=REF_TIMEOUT + 0.5)
    except Exception:
        pass
    try:
        openverse = f_ov.result(timeout=1.0)
    except Exception:
        pass
    pool.shutdown(wait=False)

    images: List[Dict[str, Any]] = []
    hero = summary.get("originalimage") or summary.get("thumbnail")
    if hero and hero.get("source"):
        images.append({"thumb": (summary.get("thumbnail") or hero).get("source"),
                       "url": hero.get("source"), "title": summary.get("title") or top["title"],
                       "source": "Wikipedia", "page": (summary.get("content_urls", {})
                                                        .get("desktop", {}).get("page") or ""),
                       "credit": "", "license": ""})
    seen = {img["url"] for img in images}
    for img in commons + openverse:
        if img["url"] in seen:
            continue
        seen.add(img["url"])
        images.append(img)
        if len(images) >= want_images:
            break

    links = [{"title": summary.get("title") or top["title"],
              "url": (summary.get("content_urls", {}).get("desktop", {}).get("page")
                      or f"https://en.wikipedia.org/wiki/{urllib.parse.quote(top['title'].replace(' ', '_'))}"),
              "kind": "article"}]
    for p in pages[1:4]:
        links.append({"title": p["title"],
                      "url": f"https://en.wikipedia.org/wiki/{urllib.parse.quote(p['title'].replace(' ', '_'))}",
                      "kind": "related"})

    out = {"subject": summary.get("title") or top["title"],
           "description": (summary.get("description") or "")[:120],
           "extract": (summary.get("extract") or "")[:420],
           "images": images, "links": links}
    with _ref_lock:
        if len(_ref_cache) >= _REF_CACHE_MAX:
            oldest = min(_ref_cache, key=lambda k: _ref_cache[k][0])
            _ref_cache.pop(oldest, None)
        _ref_cache[key] = (time.time(), out)
    return out


# Is this question ABOUT a thing, as opposed to about the person asking?
# "who is Hanuman" wants pictures; "I have a fever" does not want a stock
# photo of a thermometer beside a consultation.
ABOUT_A_THING = re.compile(
    r"\b(who (?:is|was|are|were)|what (?:is|was|are|were)|tell me about|"
    r"explain|history of|facts about|describe|define|meaning of|"
    r"how (?:does|do|did) .{2,40} work|where is|what does .{2,40} look like|"
    r"show me|about the)\b", re.I)
# "tell me about X" is about X, so a bare "me" is not the signal — the
# first-person verbs and possessives are.
ABOUT_ME = re.compile(
    r"\b(i have|i am|i'm|i've|my |mine|should i|can i|do i|am i|i feel|i need|"
    r"i want|help me with my|remind me|i took|i'm taking|i keep|i get|"
    r"for me\b|hurts?\b|ache)\b", re.I)


def wants_references(text: str) -> bool:
    raw = text or ""
    return bool(ABOUT_A_THING.search(raw)) and not ABOUT_ME.search(raw)


def reference_subject(text: str) -> str:
    """The thing being asked about, with the question scaffolding removed."""
    raw = (text or "").strip().rstrip("?.! ")
    raw = re.sub(r"^\s*(?:hey|hi|hello|ok|okay|please|so|aurora)[,\s]+", "", raw, flags=re.I)
    raw = re.sub(r"^(?:who|what|where|when|why|how)\s+(?:is|was|are|were|does|do|did)\s+(?:the\s+|a\s+|an\s+)?",
                 "", raw, flags=re.I)
    raw = re.sub(r"^(?:tell me about|explain|describe|define|show me|can you (?:show|tell) me)\s+"
                 r"(?:some\s+|the\s+|a\s+|an\s+)?(?:pictures?|images?|photos?|references?)?\s*(?:of|about|for)?\s*",
                 "", raw, flags=re.I)
    raw = re.sub(r"\s+(?:look like|works?|mean|means)\s*$", "", raw, flags=re.I)
    raw = re.sub(r"\b(?:please|for me|to me)\b", "", raw, flags=re.I)
    return raw.strip(" ,.;:-")[:120]
