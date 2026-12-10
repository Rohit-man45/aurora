"""Quill's work: writing PDFs, Word files and Markdown, and editing PDFs.

The model writes plain markdown and this module renders it, so the same
content becomes a PDF, a .docx or a .md. Files go to a local store that
clears itself, and are downloaded through /api/files. Nothing is uploaded.
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from aurora.security import session_scope_key

# Where generated files live until they are downloaded. A temp directory, not
# the project: these are artefacts of a conversation, not source.
STORE = os.path.join(tempfile.gettempdir(), "aurora-made")
KEEP_SECONDS = 6 * 3600
MAX_FILES = 200

_index: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()

FORMATS = ("pdf", "docx", "md", "txt")


def new_file_path(title: str, ext: str) -> str:
    """A fresh path in the file store: a random prefix, then a readable name."""
    os.makedirs(STORE, exist_ok=True)
    return os.path.join(STORE, f"{uuid.uuid4().hex[:8]}-{safe_filename(title, ext)}")


def _sweep() -> None:
    """Old artefacts go. A conversation's PDF is not a filing cabinet."""
    now = time.time()
    with _lock:
        stale = [fid for fid, meta in _index.items() if now - meta["made_at"] > KEEP_SECONDS]
        while len(_index) - len(stale) > MAX_FILES:
            oldest = min((m["made_at"], f) for f, m in _index.items() if f not in stale)
            stale.append(oldest[1])
        for fid in stale:
            meta = _index.pop(fid, None)
            if meta:
                try:
                    os.remove(meta["path"])
                except OSError:
                    pass


def keep(path: str, name: str, kind: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Register a made file and return what the page needs to fetch it."""
    _sweep()
    fid = uuid.uuid4().hex[:16]
    meta = {"id": fid, "path": path, "name": name, "kind": kind,
            "bytes": os.path.getsize(path), "made_at": time.time(),
            "user_id": int(user_id) if user_id is not None else None}
    with _lock:
        _index[fid] = meta
    return {"id": fid, "name": name, "kind": kind, "bytes": meta["bytes"],
            "url": f"/api/files/{fid}"}


def fetch(file_id: str, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    with _lock:
        meta = _index.get(file_id)
    if not meta or not os.path.exists(meta["path"]):
        return None
    owner = meta.get("user_id")
    wanted = int(user_id) if user_id is not None else None
    if owner != wanted:
        return None
    return meta


def made_files(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    _sweep()
    wanted = int(user_id) if user_id is not None else None
    with _lock:
        return [{"id": m["id"], "name": m["name"], "kind": m["kind"],
                 "bytes": m["bytes"], "url": f"/api/files/{m['id']}"}
                for m in sorted(_index.values(), key=lambda x: -x["made_at"])
                if m.get("user_id") == wanted]


# --------------------------------------------------------------------------- #
# Markdown → blocks
# --------------------------------------------------------------------------- #

def parse_blocks(markdown: str) -> List[Tuple[str, Any]]:
    """The smallest markdown reader that covers what a document needs.

    A full parser would be a dependency and a liability; what a written
    report actually contains is headings, paragraphs, bullets, numbered
    items, tables and rules."""
    blocks: List[Tuple[str, Any]] = []
    rows: List[List[str]] = []
    para: List[str] = []

    def flush_para() -> None:
        if para:
            blocks.append(("p", " ".join(para).strip()))
            para.clear()

    def flush_table() -> None:
        if rows:
            blocks.append(("table", list(rows)))
            rows.clear()

    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_para(); flush_table()
            continue
        if re.fullmatch(r"[-*_]{3,}", stripped):
            flush_para(); flush_table()
            blocks.append(("rule", None))
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            flush_para(); flush_table()
            blocks.append((f"h{len(heading.group(1))}", heading.group(2).strip()))
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue                      # the separator row carries nothing
            flush_para()
            rows.append(cells)
            continue
        flush_table()
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        if bullet:
            flush_para()
            blocks.append(("li", bullet.group(1).strip()))
            continue
        number = re.match(r"^(\d{1,2})[.)]\s+(.*)$", stripped)
        if number:
            flush_para()
            blocks.append(("oli", (number.group(1), number.group(2).strip())))
            continue
        para.append(stripped)

    flush_para(); flush_table()
    return blocks


# Characters the built-in PDF fonts cannot draw, swapped for plain ones
# (otherwise "10‑Year‑Olds" prints as "10?Year?Olds").
_SWAPS = {
    "\u2014": " - ", "\u2013": "-", "\u2011": "-", "\u2010": "-", "\u2012": "-",
    "\u2018": "'", "\u2019": "'", "\u201a": ",", "\u201c": '"', "\u201d": '"',
    "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200b": "",
    "\u2022": "-", "\u25cf": "-", "\u25aa": "-", "\u2192": "->", "\u2190": "<-",
    "\u00d7": "x", "\u2265": ">=", "\u2264": "<=", "\u2248": "~", "\u00b1": "+/-",
    "\u00bd": "1/2", "\u00bc": "1/4", "\u00be": "3/4", "\u2122": "(TM)",
    "\u2713": "[x]", "\u2714": "[x]", "\u2717": "[ ]", "\u2611": "[x]",
    "\u2610": "[ ]", "\u00ae": "(R)", "\u2032": "'", "\u2033": '"',
}


def _plain(text: str) -> str:
    """Strip inline markup, and make the rest drawable by a core PDF font.

    fpdf's built-in fonts are Latin-1 only. Anything outside it is first
    swapped for the way a person would type it, then decomposed so an
    accented letter keeps its letter, and only then dropped."""
    import unicodedata

    out = re.sub(r"\*\*(.+?)\*\*|\*(.+?)\*|`(.+?)`",
                 lambda m: m.group(1) or m.group(2) or m.group(3), text or "")
    out = re.sub(r"\[(.+?)\]\((.+?)\)", r"\1 (\2)", out)
    for bad, good in _SWAPS.items():
        out = out.replace(bad, good)
    try:
        out.encode("latin-1")
        return out
    except UnicodeEncodeError:
        pass
    fixed = []
    for ch in out:
        try:
            ch.encode("latin-1")
            fixed.append(ch)
            continue
        except UnicodeEncodeError:
            pass
        folded = "".join(c for c in unicodedata.normalize("NFKD", ch)
                         if not unicodedata.combining(c))
        fixed.append(folded.encode("latin-1", "ignore").decode("latin-1"))
    return "".join(fixed)


# --------------------------------------------------------------------------- #
# Renderers
# --------------------------------------------------------------------------- #

def to_pdf(title: str, markdown: str, *, subtitle: str = "") -> str:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(20, 18, 20)
    pdf.add_page()
    width = pdf.w - 40

    pdf.set_font("Helvetica", "B", 20)
    pdf.multi_cell(width, 9, _plain(title))
    pdf.ln(1)
    stamp = subtitle or dt.datetime.now().strftime("%d %B %Y")
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(120, 120, 130)
    pdf.multi_cell(width, 5, _plain(stamp))
    pdf.set_text_color(20, 20, 25)
    pdf.ln(3)
    pdf.set_draw_color(220, 220, 228)
    pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
    pdf.ln(5)

    sizes = {"h1": 15, "h2": 13, "h3": 11.5, "h4": 11}
    for kind, value in parse_blocks(markdown):
        if kind.startswith("h"):
            pdf.ln(2)
            pdf.set_font("Helvetica", "B", sizes.get(kind, 12))
            pdf.multi_cell(width, 6.5, _plain(value))
            pdf.ln(1)
        elif kind == "p":
            pdf.set_font("Helvetica", "", 10.5)
            pdf.multi_cell(width, 5.6, _plain(value))
            pdf.ln(2)
        elif kind == "li":
            pdf.set_font("Helvetica", "", 10.5)
            pdf.cell(6, 5.6, "-")
            pdf.multi_cell(width - 6, 5.6, _plain(value))
        elif kind == "oli":
            number, text = value
            pdf.set_font("Helvetica", "", 10.5)
            pdf.cell(7, 5.6, f"{number}.")
            pdf.multi_cell(width - 7, 5.6, _plain(text))
        elif kind == "rule":
            pdf.ln(2)
            pdf.set_draw_color(225, 225, 232)
            pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
            pdf.ln(3)
        elif kind == "table":
            rows = value
            if not rows:
                continue
            columns = max(len(r) for r in rows)
            cell_w = width / max(1, columns)
            for n, row in enumerate(rows):
                pdf.set_font("Helvetica", "B" if n == 0 else "", 9.5)
                if n == 0:
                    pdf.set_fill_color(242, 243, 247)
                height = 6.4
                for c in range(columns):
                    text = _plain(row[c] if c < len(row) else "")
                    pdf.cell(cell_w, height, text[:60], border=1, fill=(n == 0))
                pdf.ln(height)
            pdf.ln(3)

    path = new_file_path(title, "pdf")
    pdf.output(path)
    return path


def to_docx(title: str, markdown: str) -> str:
    from docx import Document                       # python-docx, already a dependency

    doc = Document()
    doc.add_heading(title, level=0)
    for kind, value in parse_blocks(markdown):
        if kind.startswith("h"):
            doc.add_heading(value, level=min(4, int(kind[1])))
        elif kind == "p":
            doc.add_paragraph(value)
        elif kind == "li":
            doc.add_paragraph(value, style="List Bullet")
        elif kind == "oli":
            doc.add_paragraph(value[1], style="List Number")
        elif kind == "table" and value:
            columns = max(len(r) for r in value)
            table = doc.add_table(rows=0, cols=columns)
            table.style = "Light Grid Accent 1"
            for row in value:
                cells = table.add_row().cells
                for c in range(columns):
                    cells[c].text = row[c] if c < len(row) else ""
    path = new_file_path(title, "docx")
    doc.save(path)
    return path


def to_text(title: str, markdown: str, kind: str = "md") -> str:
    body = f"# {title}\n\n{markdown}" if kind == "md" else f"{title}\n{'=' * len(title)}\n\n{markdown}"
    path = new_file_path(title, kind)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    return path


def safe_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "document").lower()).strip("-")[:48]
    return f"{slug or 'document'}.{ext}"


def make_document(title: str, markdown: str, fmt: str = "pdf",
                  user_id: Optional[int] = None) -> Dict[str, Any]:
    """Write `markdown` out as a file and register it for download."""
    fmt = (fmt or "pdf").lower().lstrip(".")
    if fmt not in FORMATS:
        fmt = "pdf"
    if fmt == "pdf":
        path = to_pdf(title, markdown)
    elif fmt == "docx":
        path = to_docx(title, markdown)
    else:
        path = to_text(title, markdown, fmt)
    return keep(path, os.path.basename(path).split("-", 1)[-1], fmt, user_id=user_id)


# --------------------------------------------------------------------------- #
# Editing PDFs that already exist
# --------------------------------------------------------------------------- #

# The PDF each session last uploaded, so "drop the first page" has something
# to act on. Bounded and in memory, like the image store: context for the
# next turn, not a filing cabinet.
_pdfs: Dict[str, bytes] = {}
_pdf_order: List[str] = []
MAX_PDF_SESSIONS = 12


def remember_pdf(session_id: str, raw: bytes, user_id: Optional[int] = None) -> None:
    key = session_scope_key(session_id, user_id)
    if not key or not raw:
        return
    with _lock:
        if key in _pdfs:
            _pdf_order.remove(key)
        _pdfs[key] = raw
        _pdf_order.append(key)
        while len(_pdf_order) > MAX_PDF_SESSIONS:
            _pdfs.pop(_pdf_order.pop(0), None)


def last_pdf(session_id: str, user_id: Optional[int] = None) -> Optional[bytes]:
    key = session_scope_key(session_id, user_id)
    if not key:
        return None
    with _lock:
        return _pdfs.get(key)


def edit_pdf(source: bytes, *, operation: str, pages: str = "",
             name: str = "document.pdf", user_id: Optional[int] = None) -> Dict[str, Any]:
    """Page-level operations on an uploaded PDF: keep, drop, rotate, split."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(source))
    total = len(reader.pages)
    wanted = _page_list(pages, total)
    writer = PdfWriter()
    op = (operation or "keep").lower()

    if op in ("keep", "extract", "split"):
        for i in wanted or range(total):
            writer.add_page(reader.pages[i])
    elif op in ("drop", "remove", "delete"):
        for i in range(total):
            if i not in wanted:
                writer.add_page(reader.pages[i])
    elif op == "rotate":
        for i in range(total):
            page = reader.pages[i]
            if not wanted or i in wanted:
                page.rotate(90)
            writer.add_page(page)
    else:
        return {"error": f"Unknown operation {operation!r}. "
                         "Use keep, drop, rotate or split."}

    if not writer.pages:
        return {"error": "That would leave no pages."}
    out = new_file_path(name, "pdf")
    with open(out, "wb") as fh:
        writer.write(fh)
    made = keep(out, os.path.basename(out).split("-", 1)[-1], "pdf", user_id=user_id)
    made["pages"] = len(writer.pages)
    made["from_pages"] = total
    return made


def _page_list(spec: str, total: int) -> List[int]:
    """'1-3, 7' over a 1-based document → zero-based indices that exist."""
    out: List[int] = []
    for chunk in re.split(r"[,\s]+", (spec or "").strip()):
        if not chunk:
            continue
        span = re.fullmatch(r"(\d+)\s*-\s*(\d+)", chunk)
        if span:
            lo, hi = int(span.group(1)), int(span.group(2))
            out.extend(range(lo - 1, hi))
        elif chunk.isdigit():
            out.append(int(chunk) - 1)
    return sorted({i for i in out if 0 <= i < total})
