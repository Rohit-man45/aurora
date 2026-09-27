"""The two agents that make things: Quill (documents, PDFs) and Iris
(memes, crops, GIFs).

Everything here is local — fpdf, pypdf and Pillow — so these run offline.
The assertions are about what a person would notice: that the file exists,
opens, has the pages and pixels it should, and that no character turns into
a literal "?" on a page someone was about to print.
"""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image
from pypdf import PdfReader

from aurora import tools
from aurora.skills import authoring, imaging


def _image(w=800, h=600, colour=(40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, "JPEG")
    return buf.getvalue()


def _read(made) -> bytes:
    with open(authoring.fetch(made["id"])["path"], "rb") as fh:
        return fh.read()


MARKDOWN = """## Summary
Vitamin D is **low** at 18 ng/mL — treatment is warranted.

| Marker | Result |
|---|---|
| Vitamin D | 18 ng/mL |

- Start 2,000 IU daily
- Retest in 12 weeks

1. Book the retest
"""


# ── Quill: documents ────────────────────────────────────────────────────────

def test_markdown_becomes_structure():
    kinds = [k for k, _ in authoring.parse_blocks(MARKDOWN)]
    assert kinds == ["h2", "p", "table", "li", "li", "oli"]


@pytest.mark.parametrize("fmt", ["pdf", "docx", "md", "txt"])
def test_every_format_is_written(fmt):
    made = authoring.make_document("Blood panel — September", MARKDOWN, fmt)
    assert made["kind"] == fmt and made["bytes"] > 100
    assert made["url"].startswith("/api/files/")


def test_the_pdf_opens_and_says_what_it_should():
    text = PdfReader(io.BytesIO(_read(authoring.make_document("Report", MARKDOWN)))
                     ).pages[0].extract_text()
    assert "Vitamin D" in text and "Retest in 12 weeks" in text


@pytest.mark.parametrize("raw,expected", [
    # A non-breaking hyphen became "10?Year?Olds" on a page meant for printing.
    ("Water Cycle for 10‑Year‑Olds", "Water Cycle for 10-Year-Olds"),
    ("½ cup ± 2 g", "1/2 cup +/- 2 g"),
    ("done ✓", "done [x]"),
    ("café", "café"),                      # Latin-1 survives as itself
])
def test_no_character_becomes_a_question_mark(raw, expected):
    assert authoring._plain(raw) == expected


def test_emoji_and_unsupported_scripts_are_dropped_not_mangled():
    assert "?" not in authoring._plain("hello \U0001F600 你好")


def _three_page_pdf() -> bytes:
    body = "\n\n".join(f"## Page {i}\n" + "Line of text. " * 400 for i in range(1, 4))
    raw = _read(authoring.make_document("Long", body))
    assert len(PdfReader(io.BytesIO(raw)).pages) >= 3
    return raw


@pytest.mark.parametrize("operation,pages,expect", [
    ("keep", "1", 1),
    ("drop", "1", None),          # one fewer than the source
    ("rotate", "", None),         # same count
])
def test_editing_pages(operation, pages, expect):
    raw = _three_page_pdf()
    total = len(PdfReader(io.BytesIO(raw)).pages)
    made = authoring.edit_pdf(raw, operation=operation, pages=pages)
    want = expect if expect is not None else (total - 1 if operation == "drop" else total)
    assert made["pages"] == want and made["from_pages"] == total


def test_an_edit_that_would_empty_the_document_is_refused():
    raw = _read(authoring.make_document("One", "## Only\nOne page."))
    assert "error" in authoring.edit_pdf(raw, operation="drop", pages="1")


def test_page_ranges_are_one_based_and_bounded():
    assert authoring._page_list("1-3, 7, 99", total=8) == [0, 1, 2, 6]


# ── Iris: pictures ──────────────────────────────────────────────────────────

def test_meme_is_a_readable_jpeg():
    made = imaging.make_meme(_image(), top="when the tests pass", bottom="first run")
    img = Image.open(io.BytesIO(_read(made)))
    assert img.format == "JPEG" and img.width >= 600


def test_small_images_are_scaled_up_so_captions_stay_readable():
    made = imaging.make_meme(_image(300, 200), top="tiny")
    assert Image.open(io.BytesIO(_read(made))).width == 600


@pytest.mark.parametrize("preset,ratio", [("square", 1.0), ("story", 9 / 16),
                                          ("wallpaper", 16 / 9)])
def test_reshape_to_a_named_shape(preset, ratio):
    made = imaging.reshape(_image(1200, 800), preset=preset)
    w, h = made["size"]
    assert abs(w / h - ratio) < 0.02


def test_unknown_shape_is_explained():
    assert "Unknown shape" in imaging.reshape(_image(), preset="hexagon")["error"]


def test_gif_from_frames():
    frames = [_image(colour=(i * 40, 60, 120)) for i in range(4)]
    made = imaging.make_gif(frames, ms_per_frame=120)
    gif = Image.open(io.BytesIO(_read(made)))
    assert gif.format == "GIF" and made["frames"] == 4 and getattr(gif, "n_frames", 1) >= 2


def test_a_gif_needs_two_frames():
    assert "error" in imaging.make_gif([_image()])


def test_the_image_store_is_per_session_and_bounded():
    imaging.remember_image("iris-a", b"a")
    imaging.remember_image("iris-b", b"b")
    assert imaging.last_image("iris-a") == b"a" and imaging.last_image("nobody") is None
    for i in range(imaging.MAX_SESSIONS + 5):
        imaging.remember_image(f"flood-{i}", b"x")
    assert imaging.last_image("iris-a") is None          # evicted, not kept for ever


# ── as tools the model calls ────────────────────────────────────────────────

def test_a_stub_document_is_sent_back_with_instructions():
    got = tools.dispatch("make_document", json.dumps({"title": "x", "markdown": "hi"}),
                         expert="allrounder", session_id="t")
    assert got["ok"] is False and got["retry"] and "FULL document" in got["note"]


def test_a_made_document_reports_what_it_really_contains():
    got = tools.dispatch("make_document",
                         json.dumps({"title": "Panel", "markdown": MARKDOWN}),
                         expert="allrounder", session_id="t")
    assert got["ok"] and got["contains"]["tables"] == 1 and got["contains"]["images"] == 0
    assert "_file" in got and "_file" not in tools.for_model(got)


def test_a_meme_with_no_picture_asks_for_one():
    got = tools.dispatch("make_meme", json.dumps({"top": "hi"}),
                         expert="allrounder", session_id="no-picture-here")
    assert got["ok"] is False and "no picture" in got["note"].lower()


def test_a_meme_uses_the_picture_this_session_remembered():
    imaging.remember_image("has-picture", _image())
    got = tools.dispatch("make_meme", json.dumps({"top": "hello"}),
                         expert="allrounder", session_id="has-picture")
    assert got["ok"] and got["_file"]["kind"] == "jpg"


def test_editing_needs_an_uploaded_pdf():
    got = tools.dispatch("edit_document", json.dumps({"operation": "keep"}),
                         expert="allrounder", session_id="no-pdf")
    assert got["ok"] is False and "No PDF" in got["note"]


@pytest.mark.parametrize("expert", ["allrounder", "health", "fitness", "mindful", "teacher"])
def test_every_agent_can_ask_for_something_to_be_made(expert):
    """A teacher asked for a worksheet PDF must be able to call Quill —
    without this, Kepler guessed the schema and the PDF was never written."""
    have = tools.tools_for(expert)
    assert {"make_document", "make_meme", "reshape_image", "edit_document"} <= set(have)


def test_the_page_is_told_who_is_working():
    assert tools.presentation("make_document")["agent_name"] == "Quill"
    assert tools.presentation("make_meme")["agent_name"] == "Iris"
    asked = tools.presentation("ask_specialist", json.dumps({"specialist": "fitness"}))
    assert asked["agent_name"] == "Forge"
    assert tools.presentation("search_web")["agent"] is None     # Aurora's own


def test_makers_are_not_consultants():
    """ask_specialist is for a second opinion; Quill and Iris are reached
    through their own tools."""
    enum = tools.TOOLS["ask_specialist"].parameters["properties"]["specialist"]["enum"]
    assert "scribe" not in enum and "studio" not in enum


# ── HTTP ────────────────────────────────────────────────────────────────────

def test_a_made_file_downloads(client):
    made = authoring.make_document("Download me", MARKDOWN)
    r = client.get(made["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "attachment" in r.headers.get("content-disposition", "")


def test_an_unknown_file_is_a_404(client):
    assert client.get("/api/files/does-not-exist").status_code == 404


def test_gif_endpoint(client):
    import base64
    frames = ["data:image/jpeg;base64," + base64.b64encode(_image(colour=(i * 60, 0, 0))).decode()
              for i in range(3)]
    r = client.post("/api/media/gif", json={"frames": frames, "ms": 150})
    assert r.status_code == 200 and r.json()["frames"] == 3
