"""Settings, quotas and the handful of constants everything shares.

Loaded once, from .env (which deliberately outranks the ambient environment)."""

from __future__ import annotations

from dotenv import load_dotenv
import os


# override=True: the .env file is the source of truth. Without it a stale
# `export GEMINI_API_KEY=...` left in the shell silently shadows this file,
# which is confusing to diagnose from a 401 alone.
load_dotenv(override=True)

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
# .env overrides the shell environment; AURORA_TEST_DB overrides .env, so a
# test run can never touch the real database.
DB_PATH = (os.getenv("AURORA_TEST_DB", "").strip()
           or os.getenv("AGENT_DB_PATH", "agent_memory.db"))
# Optional. Set it when Aurora runs somewhere other people can reach, and
# every /api/ route needs the key (see aurora/access.py).
ACCESS_KEY = os.getenv("AURORA_ACCESS_KEY", "").strip()
# static/ sits beside the package, not inside it.
STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

# Ava Multilingual is tagged Expressive / Caring / Pleasant / Friendly by
# Microsoft — the warmest of the en-US neural set. A touch slower and slightly
# lifted in pitch reads as friendlier and less clipped than the flat default.
EDGE_VOICE = os.getenv("EDGE_TTS_VOICE", "en-US-AvaMultilingualNeural")
EDGE_RATE = os.getenv("EDGE_TTS_RATE", "+4%")
EDGE_PITCH = os.getenv("EDGE_TTS_PITCH", "+0Hz")
OPENAI_VOICE = os.getenv("OPENAI_TTS_VOICE", "nova")

# Offered to the client so the voice can be switched without a restart.
# One verified neural voice per supported locale, so speech actually works in
# every language the UI offers rather than only in English.
LANGUAGES = [
    {"id": "en-US", "label": "English (US)",    "voice": "en-US-AvaMultilingualNeural"},
    {"id": "en-GB", "label": "English (UK)",    "voice": "en-GB-LibbyNeural"},
    {"id": "en-AU", "label": "English (AU)",    "voice": "en-AU-NatashaNeural"},
    {"id": "en-IN", "label": "English (India)", "voice": "en-IN-NeerjaExpressiveNeural"},
    {"id": "hi-IN", "label": "हिन्दी",            "voice": "hi-IN-SwaraNeural"},
    {"id": "es-ES", "label": "Español",         "voice": "es-ES-ElviraNeural"},
    {"id": "fr-FR", "label": "Français",        "voice": "fr-FR-VivienneMultilingualNeural"},
    {"id": "de-DE", "label": "Deutsch",         "voice": "de-DE-SeraphinaMultilingualNeural"},
    {"id": "it-IT", "label": "Italiano",        "voice": "it-IT-ElsaNeural"},
    {"id": "pt-BR", "label": "Português (BR)",  "voice": "pt-BR-ThalitaMultilingualNeural"},
    {"id": "ja-JP", "label": "日本語",           "voice": "ja-JP-NanamiNeural"},
    {"id": "ko-KR", "label": "한국어",           "voice": "ko-KR-SunHiNeural"},
    {"id": "zh-CN", "label": "中文",             "voice": "zh-CN-XiaoxiaoNeural"},
    {"id": "ar-SA", "label": "العربية",          "voice": "ar-SA-ZariyahNeural"},
    {"id": "ru-RU", "label": "Русский",          "voice": "ru-RU-SvetlanaNeural"},
]

VOICE_CHOICES = [
    {"id": "en-US-AvaMultilingualNeural",    "label": "Ava",     "note": "warm · caring"},
    {"id": "en-US-EmmaMultilingualNeural",   "label": "Emma",    "note": "cheerful · clear"},
    {"id": "en-US-JennyNeural",              "label": "Jenny",   "note": "friendly · comforting"},
    {"id": "en-US-MichelleNeural",           "label": "Michelle","note": "pleasant"},
    {"id": "en-US-AriaNeural",               "label": "Aria",    "note": "positive · confident"},
    {"id": "en-US-AndrewMultilingualNeural", "label": "Andrew",  "note": "warm · honest"},
    {"id": "en-US-BrianMultilingualNeural",  "label": "Brian",   "note": "casual · sincere"},
    {"id": "en-GB-SoniaNeural",              "label": "Sonia",   "note": "British · friendly"},
    {"id": "en-AU-NatashaNeural",            "label": "Natasha", "note": "Australian · friendly"},
]
TTS_MAX_CHARS = 3800

# Google's free tier allows 20 generate_content calls per model per day.
# The HUD ring is drawn against this, so it reflects a real ceiling.
DAILY_QUOTA = int(os.getenv("DAILY_REQUEST_QUOTA", "20"))

# Published free-tier ceilings, per provider. Gemini's is per model per day;
# Groq's is per model per day; OpenRouter's is a single pool shared across all
# :free models (50/day, or 1000/day once $10 of credit has ever been bought).
PROVIDER_QUOTA = {"gemini": DAILY_QUOTA, "groq": 1000, "openrouter": 50}

HISTORY_WINDOW = 8   # fewer replayed turns => fewer prompt tokens => faster
MAX_DOC_CHARS = 60000
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
