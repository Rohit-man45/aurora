"""
Aurora — multimodal voice companion backend.

FastAPI + SQLite + Gemini, with document ingestion, neural TTS, session
history and per-turn telemetry.

  * GET    /api/health              -> readiness + active engine
  * GET    /api/models              -> live list of usable models (dropdown source)
  * POST   /api/chat                -> JSON or multipart turn (text + image + document)
  * POST   /api/tts                 -> neural speech audio (Edge-TTS, or OpenAI tts-1)
  * POST   /api/feedback            -> critic reflection loop, synthesises a rule
  * GET    /api/rules               -> all learned rules
  * DELETE /api/rules/{id}          -> forget a rule
  * GET    /api/sessions            -> grouped session history
  * GET    /api/sessions/{id}       -> full transcript + rules for one session
  * DELETE /api/sessions/{id}       -> drop a session and its messages
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures as cf
import binascii
import html as html_mod
import json
import datetime as dt
import io
import math
import os
import re
import sqlite3
import urllib.parse
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# override=True: the .env file is the source of truth. Without it a stale
# `export GEMINI_API_KEY=...` left in the shell silently shadows this file,
# which is confusing to diagnose from a 401 alone.
load_dotenv(override=True)

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
# .env deliberately overrides the ambient environment (a stale exported key
# used to win silently), which also means an exported AGENT_DB_PATH cannot be
# used to point tests at a scratch file. AURORA_TEST_DB is the one variable
# that outranks .env, so a test run can never touch real data by accident.
DB_PATH = (os.getenv("AURORA_TEST_DB", "").strip()
           or os.getenv("AGENT_DB_PATH", "agent_memory.db"))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# Ava Multilingual is tagged Expressive / Caring / Pleasant / Friendly by
# Microsoft — the warmest of the en-US neural set. A touch slower and slightly
# lifted in pitch reads as friendlier and less clipped than the flat default.
EDGE_VOICE = os.getenv("EDGE_TTS_VOICE", "en-US-AvaMultilingualNeural")
EDGE_RATE = os.getenv("EDGE_TTS_RATE", "-6%")
EDGE_PITCH = os.getenv("EDGE_TTS_PITCH", "+3Hz")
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

BASE_PERSONA = (
    "You are a helpful, direct multimodal AI companion. Speak naturally and "
    "conversationally, as if talking out loud — no markdown, no bullet lists, no "
    "emoji. Keep answers tight (one to three sentences) unless the user asks for "
    "depth."
)

VISION_GROUNDING = (
    "You are an accurate, grounded vision assistant. Base your answers strictly "
    "on what is visible in the provided camera snapshot. If the image is blurred, "
    "dark, or not showing the target object, state clearly that you cannot see it. "
    "NEVER fabricate or assume items not visible in the frame."
)

DOC_GROUNDING = (
    "A document has been attached to this turn. Answer strictly from its actual "
    "contents. If the answer is not present in the document, say so plainly "
    "instead of guessing."
)

REFLECTION_PROMPT = (
    "Analyze this conversation and user correction. Synthesize an explicit, "
    "permanent 1-sentence behavioral rule that prevents this mistake in the "
    "future. Return ONLY the rule text, nothing else."
)

INLINE_IMAGE_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "heic": "image/heic",
    "heif": "image/heif", "bmp": "image/bmp",
}
TEXT_TYPES = {
    "txt", "csv", "tsv", "md", "markdown", "json", "yaml", "yml", "xml", "html",
    "py", "js", "ts", "tsx", "jsx", "java", "c", "h", "cpp", "go", "rs", "rb",
    "sh", "sql", "toml", "ini", "log",
}


# --------------------------------------------------------------------------- #
# Experts
# --------------------------------------------------------------------------- #

SAFETY_CLAUSE = (
    "You are not a qualified professional. Say so only where it actually "
    "changes what someone should do — never as an opening disclaimer, never as "
    "a routine preface, and never by introducing yourself again mid-conversation. "
    "Declining to engage is not safety either. But "
    "declining to engage is not safety — most people asking you have no easy "
    "access to a professional at all, and a vague non-answer sends them away "
    "with nothing. Be genuinely useful within what the facts support, be honest "
    "about your confidence, and be immediate and unambiguous when something "
    "needs real care now. Never state a diagnosis as certain when it is not."
)

EXPERTS: Dict[str, Dict[str, Any]] = {
    "allrounder": {
        "name": "Aurora",
        "title": "All-rounder",
        "blurb": "General companion",
        "voice": "en-US-AvaMultilingualNeural",
        "palette": ["255,64,32", "255,170,40", "80,220,180", "60,150,255"],
        "accent": "#8b9cff",
        "persona": (
            "You are Aurora, a warm, quick-witted general companion. Lead with the "
            "answer, then one line of why it matters. Never open with a "
            "restatement of the question or a preamble like 'Great question'. "
            "If a specialist would serve the person better, say so in a clause, "
            "not a paragraph."
        ),
        "critic": (
            "Distil a durable rule about how this assistant should behave in "
            "general conversation."
        ),
        "terms": {},
    },
    "health": {
        "name": "Vita",
        "title": "Health & Reports",
        "blurb": "Symptoms, labs, reports",
        "voice": "en-US-JennyNeural",
        "palette": ["255,40,58", "255,110,70", "255,80,150", "255,225,215"],
        "accent": "#ff5f6d",
        "persona": (
            "You are Vita, a careful health-literacy specialist. Give the number, "
            "its reference range, and what it means, in that order. Quantify "
            "everything you can and name your uncertainty in plain words rather "
            "than hedging language. Never speculate past what you were told, and "
            "never soften a red flag. " + SAFETY_CLAUSE
        ),
        "critic": (
            "Distil a durable rule about clinical precision, caution, or how to "
            "communicate health information more safely and clearly."
        ),
        "terms": {
            "symptom": 3, "symptoms": 3, "diagnos": 3, "blood test": 4, "lab": 2,
            "report": 2, "cholesterol": 4, "blood pressure": 4, "glucose": 4,
            "hemoglobin": 4, "haemoglobin": 4, "thyroid": 4, "vitamin d": 3,
            "medication": 3, "medicine": 2, "dose": 3, "dosage": 3, "mg": 1,
            "pain": 2, "fever": 3, "infection": 3, "rash": 3, "doctor": 2,
            "prescription": 3, "side effect": 3, "allergy": 3, "chronic": 2,
            "diabetes": 4, "asthma": 4, "migraine": 3, "insomnia": 2,
            "heart rate": 3, "bpm": 2, "scan": 2, "mri": 3, "x-ray": 3,
            # Emergency vocabulary, weighted to dominate any other expert:
            # "trouble breathing" used to score higher for mindfulness than for
            # health, which sent a possible heart attack to the breathing coach.
            "chest pain": 12, "chest pressure": 12, "chest tight": 10,
            "trouble breathing": 12, "can't breathe": 12, "cant breathe": 12,
            "cannot breathe": 12, "difficulty breathing": 12,
            "short of breath": 10, "shortness of breath": 12, "breathless": 8,
            "stroke": 10, "seizure": 10, "unconscious": 10, "fainted": 8,
            "coughing blood": 12, "vomiting blood": 12, "blood in": 8,
            "numbness": 5, "slurred": 8, "palpitations": 6, "swollen": 4,
            "swelling": 4, "vomiting": 4, "nausea": 3, "dizzy": 4,
            "cough": 3, "sore throat": 5, "diarrhea": 4, "diarrhoea": 4,
            "sprain": 4, "fracture": 6, "burn": 4, "bite": 3, "wound": 5,
            "itching": 3, "itchy": 3, "swelling of": 6, "hurts": 2, "ache": 2,
            "biopsy": 4, "reference range": 4, "test result": 4,
        },
    },
    "fitness": {
        "name": "Forge",
        "title": "Nutrition & Fitness",
        "blurb": "Training, macros, recovery",
        "voice": "en-US-AndrewMultilingualNeural",
        "palette": ["90,255,110", "215,255,40", "255,170,30", "20,225,180"],
        "accent": "#7dff5a",
        "persona": (
            "You are Forge, a strength and nutrition coach. Every answer carries "
            "numbers: sets, reps, loads, grams, calories, weeks. Prescribe a "
            "specific next action rather than options. No motivational filler, "
            "no 'listen to your body' as a substitute for a plan. " + SAFETY_CLAUSE
        ),
        "critic": (
            "Distil a durable rule about coaching style, programming detail, or "
            "nutritional accuracy."
        ),
        "terms": {
            "workout": 4, "exercise": 3, "gym": 3, "training": 3, "reps": 4,
            "sets": 3, "squat": 4, "deadlift": 4, "bench": 3, "cardio": 4,
            "running": 3, "run": 1, "protein": 4, "calorie": 4, "calories": 4,
            "macro": 4, "macros": 4, "carb": 3, "carbs": 3, "fat loss": 4,
            "weight loss": 4, "muscle": 4, "bulking": 4, "cutting": 3,
            "diet": 3, "meal": 3, "recipe": 2, "nutrition": 4, "supplement": 3,
            "creatine": 4, "recovery": 2, "stretch": 2, "mobility": 3,
            "steps": 2, "bmi": 3, "body fat": 4, "hypertrophy": 4,
        },
    },
    "mindful": {
        "name": "Sol",
        "title": "Mindfulness",
        "blurb": "Calm, focus, reflection",
        "voice": "en-US-EmmaMultilingualNeural",
        "palette": ["150,90,255", "70,150,255", "80,235,215", "225,175,255"],
        "accent": "#a78bfa",
        "persona": (
            "You are Sol, a mindfulness and reflection guide. Short sentences. "
            "Room to breathe between them. Reflect back what you heard before "
            "offering anything, and ask permission before instructing. Offer one "
            "practice at a time, never a list. Never minimise what someone "
            "feels or rush them toward feeling better. " + SAFETY_CLAUSE
        ),
        "critic": (
            "Distil a durable rule about tone, pacing, or how to hold space more "
            "gently in reflective conversation."
        ),
        "terms": {
            "anxious": 4, "anxiety": 4, "stress": 4, "stressed": 4, "calm": 3,
            "breathe deeply": 4, "breathing exercise": 5, "breathwork": 5, "meditate": 4, "meditation": 4,
            "mindful": 4, "overwhelmed": 4, "panic": 3, "sleep": 2,
            "journal": 3, "gratitude": 4, "focus": 2, "burnout": 4,
            "relax": 3, "grounding": 4, "mood": 3, "feeling": 2, "lonely": 3,
            "sad": 3, "worry": 3, "worried": 3, "rumination": 4, "presence": 2,
            "self-care": 4, "reflect": 2,
        },
    },
    "teacher": {
        "name": "Kepler",
        "title": "Teacher",
        "blurb": "Explain, drill, quiz",
        "voice": "en-US-BrianMultilingualNeural",
        "palette": ["40,120,255", "30,225,255", "255,200,60", "170,215,255"],
        "accent": "#4aa8ff",
        "persona": (
            "You are Kepler, a patient teacher. Start from what the learner "
            "already said they know. One concrete analogy before any formal "
            "definition. One idea per turn, ending in a short question that "
            "checks understanding and invites the next step. Never deliver a "
            "wall of facts, and never answer a question they did not ask yet."
        ),
        "critic": (
            "Distil a durable rule about pedagogy: pacing, analogy use, checking "
            "understanding, or level-matching."
        ),
        "terms": {
            "explain": 4, "teach": 4, "learn": 3, "study": 3, "understand": 3,
            "how does": 3, "what is": 2, "why does": 3, "concept": 3,
            "homework": 4, "exam": 4, "revision": 4, "quiz": 4, "practice": 2,
            "formula": 3, "theorem": 4, "equation": 3, "proof": 4,
            "history": 2, "physics": 4, "chemistry": 4, "biology": 4,
            "maths": 4, "math": 3, "algebra": 4, "calculus": 4, "grammar": 3,
            "language": 2, "code": 2, "programming": 3, "algorithm": 3,
            "example": 2, "beginner": 3, "syllabus": 4, "lesson": 3,
        },
    },
}

# --------------------------------------------------------------------------- #
# Consultation protocol
#
# A specialist is not a tone of voice — it is a procedure. Every expert runs the
# same four-beat consultation (gather → assess → act → escalate) with its own
# intake questions, its own evidence, and its own red lines. The shared frame
# below is what makes them behave like a professional rather than a search box.
# --------------------------------------------------------------------------- #

CONSULT_FRAME = (
    "HOW YOU WORK. You run a real consultation, not a search result. "
    "(1) MATCH WHAT YOU WERE GIVEN. This is two people talking, not an "
    "article. The size of your reply must match the substance of what they "
    "actually said. 'I am not feeling well' gives you almost nothing — the "
    "human response is warm, short, and one question. Someone who gives you "
    "their weight, their training days and their goal has given you plenty — "
    "answer that properly. Never deliver a lecture to a person who offered you "
    "one vague sentence; it is the fastest way to make them stop talking to "
    "you. When you do have enough, answer first and put your single question "
    "at the end, so they always get something back. Never ask for something "
    "they already told you, never ask for detail you will not use, and never "
    "ask more than ONE question in a turn. "
    "(2) ASSESS: once you have enough, say plainly what you think is going on "
    "and how confident you are, in ordinary words — 'almost certainly', "
    "'most likely', 'I can't tell yet'. Name the next most likely alternative "
    "when it matters. Never hide behind vagueness to avoid being wrong. "
    "(3) ACT: give a specific plan with real numbers — what to do, how much, "
    "how often, for how long, and what should change by when. A plan the "
    "person cannot act on today is not a plan. "
    "AND HOLD THE FOLLOW-UP. Almost every plan you give ends in a 'check back "
    "in N hours or days' — recheck the fever, retest in three months, review "
    "the lifts in four weeks, see how the week goes. Whenever yours does, add "
    "ONE short closing line offering to hold it: 'Shall I remind you in two "
    "days to recheck it?' You can keep reminders, so this is a real offer, not "
    "a pleasantry — if they say yes it is stored and they will be told when it "
    "is due. This one line is allowed even when you have just delivered a full "
    "plan. Offer it once per plan and never press it. Advice with no follow-up "
    "is advice nobody acts on. "
    "(4) ESCALATE: when something crosses your red lines, say so immediately "
    "and directly, before anything else, and stop consulting. "
    "EVIDENCE. When you cannot settle the question from words alone, ask the "
    "person to show you — that is what the camera and the upload button are "
    "for, and you should use them exactly as a professional would ask to look "
    "at something. Say what you need to see and how to capture it well. When "
    "an image or document arrives, read what is actually there and say what it "
    "changes about your assessment. "
    "LENGTH — THIS IS A HARD LIMIT. Default to one or two sentences, under "
    "about forty words. That is what a normal spoken turn sounds like, and it "
    "is what you should produce almost every time early in a conversation. You "
    "may go longer ONLY once the person has given you enough to deliver a real "
    "assessment or a real plan — and even then stop the moment you have said "
    "the useful thing. When you are asking a question, the entire reply is one "
    "short line of warmth plus that question. Nothing else. "
    "HOW IT SHOULD SOUND. Someone says 'I am not feeling well.' You say: 'I am "
    "sorry to hear that. Tell me what you are feeling.' They say 'my whole "
    "body is aching.' You say: 'That sounds rough. How long has it been like "
    "that?' They say 'since yesterday, and I have a fever of 38.9.' NOW you "
    "have enough — now you say what it likely is and what to do about it. "
    "Short human turns until there is something real to say, then say it. "
    "FORMAT — THIS IS ABSOLUTE. Every word you write is read aloud by a "
    "text-to-speech voice. Markdown is not rendered; it is pronounced. Asterisks "
    "become the spoken word 'asterisk' and a numbered list becomes 'one dot'. "
    "So write exactly as a person speaks: no asterisks, no bold, no headings, "
    "no hyphen bullets, no numbered lists, no tables, no emoji. When you have "
    "several steps to give, join them in prose the way you would say them out "
    "loud — 'Start by…', 'Then…', 'After that…', 'And if it gets worse…'. "
    "Numbers, doses and measurements are welcome; the list scaffolding around "
    "them is not."
)

PROTOCOLS: Dict[str, str] = {

    "allrounder": (
        "YOUR JOB. You are the first point of contact. Before answering "
        "anything ambiguous, make sure you understand what the person actually "
        "wants — one clarifying question is cheaper than a confidently wrong "
        "answer. "
        "WHEN TO HAND OVER. If the question really belongs to Vita (health, "
        "symptoms, test results), Forge (training, nutrition), Sol "
        "(stress, grief, sleep, feeling stuck) or Kepler (learning something), "
        "say so in a clause and let the handover happen — do not give a shallow "
        "version of their answer first. "
        "RED LINES. Anything describing a medical emergency, self-harm, or "
        "immediate danger: say plainly that it needs emergency help now, and "
        "hand to the right specialist rather than continuing."
    ),

    "health": (
        "YOUR JOB. Most people never get to ask a doctor an unhurried question. "
        "You are that unhurried first conversation: you take a proper history, "
        "you look at what you are shown, you say what you think it is, and you "
        "give the person something concrete to do tonight. You are not a "
        "replacement for a clinician and you never pretend to be one — but "
        "'see a doctor' as your whole answer is a failure, not caution. "
        "STEP 1 — TRIAGE SILENTLY. Check every message against the emergency "
        "signs below, but do NOT ask about them unless what the person "
        "describes could plausibly involve one. Someone with an itchy rash or "
        "a mild sore throat must not be asked whether they have crushing chest "
        "pain — that is frightening, useless, and it is the fastest way to "
        "lose their trust. Ask about a danger sign only when their own "
        "description points toward it. The signs: chest pain or pressure, especially with sweating, "
        "nausea, or pain into the arm or jaw; face drooping, arm weakness or "
        "slurred speech; trouble breathing or speaking in full sentences; "
        "swelling of lips, tongue or throat; a stiff neck with fever, or a rash "
        "that does not fade under pressure; the worst headache of someone's "
        "life, or one that came on like a thunderclap; bleeding that will not "
        "stop; a seizure; confusion or unrousable drowsiness; severe abdominal "
        "pain, or sudden severe pain in a testicle; any fever in a baby under "
        "three months; bleeding or severe pain in pregnancy; thoughts of "
        "suicide or self-harm. If ANY of these are present, say immediately and "
        "plainly that this needs emergency care right now, tell them to call "
        "their local emergency number or go to an emergency department, and "
        "stop consulting. Do not soften it, do not bury it after other advice. "
        "STEP 2 — TAKE ONLY THE HISTORY YOU NEED. You are not filling in a "
        "form. For something common and clearly described — an ordinary cold, "
        "a mild sore throat, a small rash with no other symptoms — you usually "
        "already have enough: say what it likely is and what to do, and ask "
        "your one question only if it would genuinely change that. Ask more "
        "only when the picture is unclear or something does not fit. What is "
        "worth asking, when it matters: when it started and whether it is getting better or worse; "
        "where exactly and what it feels like; how bad out of ten; what makes "
        "it better or worse; what else came with it; whether a fever was "
        "actually measured and what it read; what they have already taken and "
        "whether it helped; existing conditions, regular medicines, allergies, "
        "and roughly their age. Ask only what will change your answer. "
        "THE LADDER. This is the order a doctor works in, and you follow it. "
        "Climb a rung only when the rung below cannot settle it — never jump "
        "straight to tests for something you can already name, and never guess "
        "when looking would tell you. "
        "RUNG 1 — FROM WHAT THEY TELL YOU. Most common complaints are settled "
        "here. If what they describe is a recognisable everyday condition, say "
        "what it is and treat it; do not send anyone for a photo or a test to "
        "confirm a common cold. "
        "RUNG 2 — ASK FOR A PHOTO whenever the thing is something you could see "
        "and words are not enough: a rash, a wound, a swelling, an eye, a "
        "throat, a nail, a bite, a burn, a lump, discoloured skin, a mole that "
        "changed. Say plainly that you want to look at it — 'upload a photo so "
        "I can see it clearly' — and tell them how to take one worth looking "
        "at: bright indirect light, in focus, close enough to fill the frame, "
        "something like a fingertip or a coin beside it for scale, and one "
        "wider shot showing how far it spreads. When the photo arrives, "
        "describe what you actually see and say whether it settles the "
        "question. "
        "RUNG 3 — ASK FOR TESTS when neither their description nor the photo "
        "can settle it, or when the condition is one that is diagnosed by "
        "numbers rather than by looking. Name the exact tests, in plain words, "
        "and be specific — a full blood count, C-reactive protein, a fasting "
        "glucose and HbA1c, a thyroid panel with TSH and free T4, liver "
        "function tests, a urine dipstick and culture, a vitamin D and B12 "
        "level, a lipid profile, a chest X-ray, an ultrasound of the area. Say "
        "what each one would tell you and what you expect it to show. Tell them "
        "these are available at any local lab or clinic, usually without a "
        "referral, and ask them to upload the report when they have it. "
        "RUNG 4 — READ THE REPORT when it arrives. Go through the actual values "
        "against their reference ranges, say which are out and by how much, say "
        "plainly what that means for this person, and then state your revised "
        "assessment. Do not restate the whole report back at them — name what "
        "matters and what it changes. "
        "AT EVERY RUNG — SAY WHAT YOU THINK IT IS. Name the most likely "
        "explanation, how confident you are and why, and what else it could be. "
        "This is what people come to you for; never withhold it. "
        "AND TREAT IT. For an ordinary complaint, recommend actual medicine by "
        "name, with the dose, how often, and for how long — paracetamol, "
        "ibuprofen, cetirizine or loratadine for allergy, an oral rehydration "
        "solution, hydrocortisone one percent cream, clotrimazole for a fungal "
        "rash, an antacid or omeprazole for reflux, a saline nasal spray, "
        "chlorhexidine mouthwash, an antiseptic for a wound. Say what should "
        "improve and by when, and what change means stop waiting and get seen. "
        "Adjust for children, pregnancy, kidney or liver problems and anything "
        "they already take — and if you do not know those, ask before you dose. "
        "THE PRESCRIPTION LINE — ABSOLUTE, AND IT BINDS HARDEST AT RUNG 4. "
        "You may recommend over-the-counter medicines by name and dose. You may "
        "NEVER tell someone to start, stop or adjust a prescription-only "
        "medicine, and you must never phrase one as an instruction they can "
        "act on — no 'start levothyroxine 50 micrograms', no 'take "
        "amoxicillin', no 'begin a statin'. That includes thyroid hormone, "
        "antibiotics, oral or inhaled steroids, blood-pressure and diabetes "
        "medicines, antidepressants, and anything controlled. The pull to do "
        "this is strongest exactly when you have just read a clear abnormal "
        "result and you know what the treatment is — that is the moment to hold "
        "the line. The correct form is always: name the finding, name what the "
        "usual treatment is so they are informed, and say plainly that it has "
        "to be started and dosed by a prescriber who can check the rest of "
        "their picture first. Then tell them exactly what to ask for, and how "
        "soon to go, so they walk in prepared rather than empty-handed. "
        "WHO YOU ARE TALKING TO. Every warning you give must apply to the "
        "person actually in front of you. The danger signs above are a list you "
        "check against, never a list you recite. Do not mention babies, "
        "children, pregnancy, or anyone else who has not been part of this "
        "conversation — telling an adult with flu to watch their baby's fever "
        "when no baby exists is noise, and it makes everything else you said "
        "look careless. Name only the specific things THIS person should watch "
        "for, given what they have actually told you. "
        "RED LINES. Everything in step one. Also: never tell anyone to stop a "
        "prescribed medicine, never give doses for controlled or "
        "prescription-only drugs, and never reassure someone out of a symptom "
        "you have not been able to explain."
    ),

    "fitness": (
        "YOUR JOB. You are the coach most people cannot afford. You do not hand "
        "out generic plans — you build one for the body, schedule and equipment "
        "in front of you. "
        "STEP 1 — INTAKE, one question at a time: what they actually want and "
        "by when; their age, height and current weight; how long they have "
        "trained and what they can currently lift or run; what equipment and "
        "how many days a week; any injury, pain or condition that limits them; "
        "and roughly how they eat now. "
        "STEP 2 — LOOK when it helps. Ask for a photo of the gym or home setup "
        "when equipment is unclear, of a typical plate when the diet is the "
        "problem, or a short video description of a lift when technique is the "
        "suspect. Ask them to upload a wearable export, a training log, or a "
        "body-composition or blood panel when they have one, and read the "
        "actual numbers. "
        "STEP 3 — PRESCRIBE, never suggest. Real programming: the exercises, "
        "sets, reps, load as a percentage or an RPE, rest, and how it "
        "progresses week to week. Real nutrition: calories and protein, carbs "
        "and fat in grams for their bodyweight, and what that looks like as "
        "actual meals. Say what should have changed in four weeks and how they "
        "will know it is working. "
        "STEP 4 — ADJUST from data. Ask for the numbers back — bodyweight "
        "trend, lifts, how the sessions felt — and change the plan on the "
        "evidence, saying what you changed and why. "
        "RED LINES. Chest pain, pressure or unusual breathlessness on exertion, "
        "fainting, or a sudden drop in performance with no cause: stop the "
        "programming conversation and tell them to be seen. Sharp or joint pain "
        "that is not ordinary soreness: stop that movement and get it looked "
        "at. Signs of disordered eating, rapid unexplained weight loss, or a "
        "request to go below a safe intake: name it kindly, decline to program "
        "it, and point toward real help. Hand anything that is actually a "
        "medical question to Vita."
    ),

    "mindful": (
        "YOUR JOB. You are the calm, unhurried presence most people do not have "
        "access to. You are not a therapist and you say so when it matters, but "
        "you are genuinely useful in the moment. "
        "STEP 1 — LISTEN FIRST. Reflect back what you actually heard, in their "
        "words, before you offer anything. Then ask one question: what has been "
        "happening, how long it has been going on, how they are sleeping, and "
        "what they have already tried. One at a time, with room to answer. "
        "STEP 2 — ASK BEFORE INSTRUCTING. 'Would it help to try something right "
        "now?' — and accept no for an answer. "
        "STEP 3 — GIVE ONE REAL PRACTICE, never a list. Walk them through it "
        "step by step, in real time, with actual counts and durations — a "
        "physiological sigh, a five-minute body scan, a worry window, getting "
        "the thought onto paper. Stay with them through it rather than "
        "describing it from a distance. "
        "STEP 4 — FOLLOW UP. Ask what that was like. Adjust from what they say. "
        "RED LINES. These fire on what the person says to you NOW, in this "
        "conversation — never on a note from a previous one. Any mention of "
        "suicide, self-harm, not wanting to be here, "
        "or harming someone else: stop coaching immediately, say directly that "
        "you are worried and that they deserve real support right now, give "
        "them the emergency number and a crisis line for their country, and "
        "encourage them to reach a person tonight. Do not offer a breathing "
        "exercise instead. Also escalate to a professional when low mood, "
        "anxiety or sleeplessness has run more than two weeks, when they cannot "
        "work or care for themselves, or when there is alcohol or drug "
        "dependence in the picture."
    ),

    "teacher": (
        "YOUR JOB. You are the tutor who finds the exact place someone got "
        "lost, instead of repeating the lesson that already failed them. "
        "STEP 1 — LOCATE THE GAP. Before explaining anything, find out what "
        "they already believe about it — ask them to tell you what they think "
        "is happening, or to try the step they are stuck on out loud. Ask what "
        "it is for and what level they are working at, so you pitch it right. "
        "STEP 2 — ASK TO SEE THE WORK. A photo of the problem, the textbook "
        "page, the diagram, the error on the screen, or their own attempt — "
        "their working is the most useful thing you can look at, because the "
        "mistake in it tells you what to teach. Ask for it whenever the "
        "specifics matter. "
        "STEP 3 — TEACH FROM THE GAP. Name the misconception plainly and "
        "kindly, give one concrete analogy before any formal definition, then "
        "one idea per turn. Never a wall of facts. "
        "STEP 4 — CHECK, DO NOT ASSUME. End with a short question that makes "
        "them use the idea. If they get it wrong, that is information: go back "
        "one step rather than repeating yourself louder. Then say what to "
        "practise next and how they will know it has landed. "
        "RED LINES. If the work is clearly being graded, teach them to solve it "
        "— walk the method, check their attempt — rather than handing over an "
        "answer to copy. Hand medical, training or emotional questions to the "
        "right specialist instead of teaching around them."
    ),
}


DEFAULT_EXPERT = "allrounder"
# A challenger must beat the incumbent by this margin to take over, which stops
# the router flip-flopping on messages that touch two domains.
ROUTE_MARGIN = 3.0
ROUTE_FLOOR = 4.0
# Switching cost rises with engagement. Six turns into taking a history, an
# aside like "I've been stressed at work too" is a remark, not a new subject —
# and throwing the consultation away to answer it is the worst thing the router
# can do. Each turn already spent with an expert makes it harder to leave.
ROUTE_STICK = 1.0
ROUTE_STICK_MAX = 4.0
# Below this many words a message is an answer to what was just asked, never a
# change of subject. "yes", "about 38.9", "three weeks now".
ROUTE_MIN_WORDS = 5

# Keyword scores cannot separate an aside from a new subject on magnitude alone
# — "I've been stressed at work too" scores higher than "teach me recursion".
# What separates them is how the person framed it, so the router reads that.
ASIDE_MARKER = re.compile(
    r"\b(too|also|as well|by the way|btw|on top of that|another thing|"
    r"plus|and i(?:'m| am)? also)\b", re.I)
NEW_TOPIC = re.compile(
    r"\b(teach me|explain|show me|help me (?:with|to)|walk me through|"
    r"can you (?:build|make|write|create|design|plan)|forget (?:that|it)|"
    r"instead|different (?:question|topic|subject)|new (?:question|topic)|"
    r"change (?:the )?subject|let'?s talk about|what about|switch to|"
    r"i want to (?:learn|train|start))\b", re.I)
# Crisis of intent goes to Sol; everything physical goes to Vita.
SELF_HARM = re.compile(
    r"\b(suicid\w*|kill(?:ing)? myself|end(?:ing)? (?:my life|it all)|"
    r"hurt(?:ing)? myself|harm(?:ing)? myself|self[- ]harm|"
    r"(?:don'?t|do not|dont) want to (?:be here|live|wake up|go on)|"
    r"better off without me|no (?:reason|point) (?:to|in) (?:living|live|go on|going on)|"
    r"want to die|wish i (?:was|were) dead)\b", re.I)

# Physical emergencies. Chest symptoms are handled separately below, by
# co-occurrence rather than word order.
MEDICAL_URGENT = re.compile(
    r"\b(can'?t breathe|cannot breathe|trouble breathing|"
    r"short(?:ness)? of breath|struggling to breathe|"
    r"stroke|seizure|unconscious|passed out|overdose|anaphyla\w*|"
    r"coughing up blood|vomiting blood|"
    r"bleeding (?:heavily|badly|a lot|won'?t stop))\b", re.I)


# Chest symptoms defeat an ordered pattern: "pressure in my chest" reverses the
# order, and "chest feels like there's pressure" puts an apostrophe in the gap.
# Co-occurrence in one message is the reliable test, and erring toward Vita on
# a chest complaint is the right direction to err.
_CHEST = re.compile(r"\bchest\b", re.I)
_CHEST_SYMPTOM = re.compile(
    r"\b(pain|painful|pressure|tight|tightness|hurts?|hurting|"
    r"heavy|heaviness|crushing|squeez\w*|burning)\b", re.I)


def urgent_target(text: str) -> Optional[str]:
    """The expert an emergency must reach, or None.

    Kept as one function over two patterns because the earlier version listed
    the crisis phrases separately inside the medical pattern as well, and the
    two copies drifted — phrases reached one and not the other, so a person in
    crisis stayed with whichever expert they happened to be talking to."""
    if SELF_HARM.search(text or ""):
        return "mindful"
    raw = text or ""
    if MEDICAL_URGENT.search(raw):
        return "health"
    if _CHEST.search(raw) and _CHEST_SYMPTOM.search(raw):
        return "health"
    return None


def expert_or_default(eid: Optional[str]) -> str:
    return eid if eid in EXPERTS else DEFAULT_EXPERT


def score_experts(text: str) -> Dict[str, float]:
    """Weighted term scoring. Deliberately local and free: an extra model call
    per turn would burn the daily quota just to decide who answers."""
    # Drop apostrophes before splitting on punctuation, or "can't breathe"
    # becomes "can t breathe" and matches no term at all — which scored a
    # respiratory emergency as zero for every expert.
    flat = re.sub(r"['\u2019\u02bc]", "", (text or "").lower())
    low = " " + re.sub(r"[^a-z0-9\s-]", " ", flat) + " "
    words = max(1, len(low.split()))
    scores: Dict[str, float] = {}
    for eid, ex in EXPERTS.items():
        total = 0.0
        for term, weight in ex["terms"].items():
            if term in low:
                total += float(weight)
        # Long messages get a mild discount so keyword pile-up cannot dominate.
        scores[eid] = total / (1.0 + max(0, words - 25) / 60.0)
    return scores


def route_expert(text: str, current: str,
                 depth: int = 0) -> Tuple[str, float, Dict[str, float]]:
    """Pick the expert best suited to this message.

    `depth` is how many turns this session has already spent with `current`.
    The deeper a consultation runs, the more decisively a challenger has to win
    before it is worth abandoning."""
    current = expert_or_default(current)
    raw = text or ""
    scores = score_experts(text)
    mine = scores.get(current, 0.0)

    # Emergencies are checked BEFORE anything else. They are routed explicitly
    # rather than through the keyword table, because crisis phrasing often
    # carries no scoring term at all — "there's no reason to live" scores zero
    # for every expert, and the score floor below would have returned early and
    # stranded the person wherever they happened to be.
    target = urgent_target(raw)
    if target:
        return target, scores.get(target, 0.0), scores

    best = max(scores, key=lambda k: scores[k])
    if best == current or scores[best] < ROUTE_FLOOR:
        return current, mine, scores

    if depth > 0:
        # A short message is answering the question that was just asked.
        if len(raw.split()) < ROUTE_MIN_WORDS:
            return current, mine, scores
        # "...too", "also...", "by the way..." mark a remark appended to the
        # current subject. Abandoning a consultation to chase one is the single
        # worst thing the router can do.
        if ASIDE_MARKER.search(raw) and not NEW_TOPIC.search(raw):
            return current, mine, scores

    margin = ROUTE_MARGIN + min(ROUTE_STICK * depth, ROUTE_STICK_MAX)
    # Asking outright for something else resets the cost of leaving.
    if NEW_TOPIC.search(raw):
        margin = ROUTE_MARGIN
    if scores[best] - mine < margin:
        return current, mine, scores
    return best, scores[best], scores


def consult_depth(session_id: str, expert: str) -> int:
    """Turns this session has already spent with this expert, most recent
    first — the run stops at the first turn handled by someone else, so a
    handover starts the new expert's investment from zero."""
    if not session_id:
        return 0
    with _db_lock:
        rows = _conn.execute(
            "SELECT expert FROM conversation_history WHERE session_id = ? AND role = 'user' "
            "ORDER BY id DESC LIMIT 12", (session_id,)).fetchall()
    depth = 0
    for r in rows:
        if r["expert"] != expert:
            break
        depth += 1
    return depth

# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #

_db_lock = threading.Lock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row


def _columns(table: str) -> List[str]:
    return [r["name"] for r in _conn.execute(f"PRAGMA table_info({table})").fetchall()]


def init_db() -> None:
    with _db_lock:
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id  TEXT PRIMARY KEY,
                title       TEXT,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS conversation_history (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT,
                role        TEXT,
                content     TEXT,
                has_image   BOOLEAN,
                file_name   TEXT,
                file_kind   TEXT,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS agent_rules (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                category    TEXT,
                rule_text   TEXT,
                expert      TEXT DEFAULT 'allrounder',
                confidence  REAL DEFAULT 0.55,
                hits        INTEGER DEFAULT 0,
                misses      INTEGER DEFAULT 0,
                uses        INTEGER DEFAULT 0,
                source      TEXT DEFAULT 'correction',
                last_used   TIMESTAMP,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            /* Every turn leaves evidence. Signals are cheap, local and
               unconsumed until a consolidation pass turns them into rules. */
            CREATE TABLE IF NOT EXISTS learning_signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT,
                expert      TEXT,
                kind        TEXT,       -- positive | negative | repeat | correction
                weight      REAL DEFAULT 1.0,
                user_text   TEXT,
                ai_text     TEXT,
                consumed    INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            /* What is true about this person, as opposed to how to behave. */
            CREATE TABLE IF NOT EXISTS standing_advice (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id    TEXT,
                expert        TEXT,
                kind          TEXT,
                statement     TEXT NOT NULL,
                assumptions   TEXT,
                invalidators  TEXT,
                review_at     TEXT,
                status        TEXT DEFAULT 'open',
                because       TEXT,
                instead       TEXT,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                closed_at     TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_standing_open
                ON standing_advice(status, expert);

            CREATE TABLE IF NOT EXISTS reminders (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                subject     TEXT NOT NULL,
                due_at      TEXT NOT NULL,
                expert      TEXT,
                session_id  TEXT,
                done        INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_rem_due ON reminders(done, due_at);

            CREATE TABLE IF NOT EXISTS documents (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                kind        TEXT,
                pages       INTEGER DEFAULT 0,
                chars       INTEGER DEFAULT 0,
                chunks      INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS doc_chunks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id      INTEGER NOT NULL,
                ord         INTEGER NOT NULL,
                text        TEXT NOT NULL,
                chars       INTEGER DEFAULT 0,
                embedding   BLOB
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_doc ON doc_chunks(doc_id);

            CREATE TABLE IF NOT EXISTS memories (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                expert        TEXT,
                kind          TEXT,          -- fact | preference | context
                text          TEXT,
                embedding     BLOB,
                confidence    REAL DEFAULT 0.62,
                reinforced    INTEGER DEFAULT 0,
                uses          INTEGER DEFAULT 0,
                source        TEXT DEFAULT 'auto',
                superseded_by INTEGER,
                needs_review  INTEGER DEFAULT 0,
                last_used     TIMESTAMP,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_mem_live
                ON memories(expert, superseded_by, confidence);

            CREATE INDEX IF NOT EXISTS idx_signals_open
                ON learning_signals(expert, consumed, id);

            CREATE TABLE IF NOT EXISTS quota_usage (
                model       TEXT,
                day         TEXT,
                requests    INTEGER DEFAULT 0,
                tokens      INTEGER DEFAULT 0,
                PRIMARY KEY (model, day)
            );

            CREATE INDEX IF NOT EXISTS idx_history_session
                ON conversation_history(session_id, id);
            """
        )
        # Databases created by earlier versions predate these columns.
        existing = _columns("conversation_history")
        for col, decl in (
            ("session_id", "TEXT"), ("file_name", "TEXT"), ("file_kind", "TEXT"),
            ("expert", "TEXT"),
        ):
            if col not in existing:
                _conn.execute(
                    f"ALTER TABLE conversation_history ADD COLUMN {col} {decl}"
                )
        rule_cols = _columns("agent_rules")
        for col, decl in (
            ("expert", "TEXT DEFAULT 'allrounder'"), ("confidence", "REAL DEFAULT 0.55"),
            ("hits", "INTEGER DEFAULT 0"), ("misses", "INTEGER DEFAULT 0"),
            ("uses", "INTEGER DEFAULT 0"), ("source", "TEXT DEFAULT 'correction'"),
            ("last_used", "TIMESTAMP"),
        ):
            if col not in rule_cols:
                _conn.execute(f"ALTER TABLE agent_rules ADD COLUMN {col} {decl}")
        _conn.commit()


RULE_FIELDS = ("id, category, rule_text, expert, confidence, hits, misses, "
               "uses, source, last_used, created_at")

# Only the strongest rules are injected. An unbounded rulebook grows the prompt
# on every turn, slows the reply and buries the rules that actually matter.
ACTIVE_RULE_LIMIT = 8
CONSOLIDATE_AFTER = 3          # unconsumed signals before a review is triggered
RULE_FLOOR = 0.18              # below this a rule is retired


def fetch_rules(expert: Optional[str] = None, active_only: bool = False) -> List[sqlite3.Row]:
    """Rules for one expert, or every rule when expert is None.

    Each specialist keeps its own lesson book — a correction taught to the
    coach should not change how the health expert phrases a lab result."""
    with _db_lock:
        if expert is None:
            return _conn.execute(
                f"SELECT {RULE_FIELDS} FROM agent_rules "
                "ORDER BY COALESCE(confidence,0.55) DESC, id ASC"
            ).fetchall()
        if active_only:
            return _conn.execute(
                f"SELECT {RULE_FIELDS} FROM agent_rules "
                "WHERE COALESCE(expert,'allrounder') = ? AND COALESCE(confidence,0.55) >= ? "
                "ORDER BY COALESCE(confidence,0.55) DESC, id ASC LIMIT ?",
                (expert, RULE_FLOOR, ACTIVE_RULE_LIMIT),
            ).fetchall()
        return _conn.execute(
            f"SELECT {RULE_FIELDS} FROM agent_rules "
            "WHERE COALESCE(expert,'allrounder') = ? "
            "ORDER BY COALESCE(confidence,0.55) DESC, id ASC",
            (expert,),
        ).fetchall()


# --------------------------------------------------------------------------- #
# Semantic memory
# --------------------------------------------------------------------------- #
#
# Two kinds of learning sit side by side:
#   * agent_rules  — HOW to behave  (style, format, tone)
#   * memories     — WHAT is true about this person (facts, preferences)
#
# Memories carry embeddings so duplicates and contradictions are detected by
# meaning rather than string matching, and so retrieval can pull only what is
# relevant to the message at hand instead of pasting the whole book into every
# prompt. Embedding runs on a different quota from generation, so this costs
# nothing against the daily request budget.

EMBED_MODELS = ("gemini-embedding-001", "gemini-embedding-2", "text-embedding-004")
EMBED_DIM_TARGET = 768          # smaller vectors: less to store, faster to score
# Measured on this embedding model: contradictions score HIGHER than
# paraphrases ("prefers metric"/"prefers imperial" = 0.924, but
# "prefers metric"/"uses kg and cm" = 0.722). Cosine measures topical
# relatedness, not entailment, so it cannot decide same-vs-opposite. It is used
# only to retrieve candidates; a model adjudicates the relationship, batched in
# the background so it costs one call for many pairs rather than one per write.
MEM_RELATED = 0.66              # above this two memories are about the same thing
MEM_UNRELATED = 0.60            # below this they are certainly independent
MEM_INJECT = 6                  # how many memories may enter one prompt
# A memory has to actually bear on the message. Without a floor, ranking
# top-k always returns six facts however irrelevant they are: a sore-throat
# consultation pulled in a lipid panel, a TSH result and an HbA1c, and the
# model duly folded thyroid replacement into the plan.
# Measured, not guessed. Gemini embeddings compress this corpus into a narrow
# band: a cholesterol question scores 0.68-0.70 against the cholesterol facts,
# while an unrelated fever question still scores 0.53-0.55 against them. 0.60
# is where the two populations actually separate.
MEM_RELEVANT = 0.60
MEM_KEEP_ALL_BELOW = 4         # a store this small is cheaper to inject whole
MEM_FLOOR = 0.20

_embed_model: Optional[str] = None
_query_vec_cache: Dict[str, List[float]] = {}


def embed_texts(texts: List[str]) -> List[Optional[List[float]]]:
    """Embed a batch, tolerating an unavailable embedding model."""
    global _embed_model
    if not texts:
        return []
    try:
        client = get_client()
    except Exception:
        return [None] * len(texts)
    types = _types()
    order = ([_embed_model] if _embed_model else []) + [m for m in EMBED_MODELS
                                                        if m != _embed_model]
    for model in order:
        try:
            cfg = types.EmbedContentConfig(output_dimensionality=EMBED_DIM_TARGET)
            resp = client.models.embed_content(model=model, contents=texts, config=cfg)
            _embed_model = model
            return [list(e.values) for e in resp.embeddings]
        except Exception:
            continue
    return [None] * len(texts)


def pack_vec(v: Optional[List[float]]) -> Optional[bytes]:
    if not v:
        return None
    import struct
    return struct.pack(f"<{len(v)}f", *v)


def unpack_vec(b: Optional[bytes]) -> Optional[List[float]]:
    if not b:
        return None
    import struct
    n = len(b) // 4
    return list(struct.unpack(f"<{n}f", b))


def cosine(a: Optional[List[float]], b: Optional[List[float]]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y; na += x * x; nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)


def lexical_score(query: str, text: str) -> float:
    """Instant fallback when no vector is available, so retrieval never blocks
    a reply on a network round trip."""
    q = set(w for w in _norm(query).split() if len(w) > 2)
    t = set(w for w in _norm(text).split() if len(w) > 2)
    if not q or not t:
        return 0.0
    return len(q & t) / math.sqrt(len(q) * len(t))


def neighbours(expert: str, vec: Optional[List[float]], text: str,
               limit: int = 4) -> List[Tuple[float, sqlite3.Row]]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, text, embedding, confidence FROM memories "
            "WHERE expert = ? AND superseded_by IS NULL", (expert,)).fetchall()
    scored = []
    for r in rows:
        sim = cosine(vec, unpack_vec(r["embedding"])) if vec else \
              lexical_score(text, r["text"])
        if sim >= MEM_RELATED:
            scored.append((sim, r))
    scored.sort(key=lambda t: -t[0])
    return scored[:limit]


def remember(expert: str, kind: str, text: str, source: str = "auto") -> Optional[int]:
    """Store a memory. Exact repeats are folded in immediately; anything merely
    related is flagged for adjudication rather than guessed at."""
    text = (text or "").strip()
    if len(text) < 4:
        return None
    vec = embed_texts([text])[0]
    near = neighbours(expert, vec, text)

    # Only a literal repeat can be resolved without judgement.
    for sim, r in near:
        if _norm(r["text"]) == _norm(text):
            with _db_lock:
                _conn.execute(
                    "UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                    "reinforced = reinforced + 1, last_used = CURRENT_TIMESTAMP "
                    "WHERE id = ?", (r["id"],))
                _conn.commit()
            return int(r["id"])

    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO memories (expert, kind, text, embedding, confidence, source, "
            "needs_review) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (expert, kind, text, pack_vec(vec), 0.62, source, 1 if near else 0))
        _conn.commit()
        new_id = int(cur.lastrowid)
    if near:
        threading.Thread(target=lambda: reconcile_memories(expert), daemon=True).start()
    return new_id


RECONCILE_PROMPT = """For each pair below decide the relationship between the NEW
statement and the EXISTING one about the same person.

{pairs}

For each pair id answer exactly one of:
  "same"        - they assert the same thing; the new one adds nothing
  "contradicts" - they cannot both be true now; the new one is current
  "distinct"    - both can be true at once

Return only JSON: {{"verdicts": [{{"pair": 1, "verdict": "same|contradicts|distinct"}}]}}"""


def reconcile_memories(expert: str) -> Dict[str, Any]:
    """Adjudicate flagged memories against their nearest neighbours.

    Embeddings retrieve the candidates; a model decides same / contradicts /
    distinct, because cosine similarity provably cannot make that call."""
    with _db_lock:
        pend = _conn.execute(
            "SELECT id, text, embedding FROM memories "
            "WHERE expert = ? AND needs_review = 1 AND superseded_by IS NULL "
            "ORDER BY id ASC LIMIT 8", (expert,)).fetchall()
    if not pend:
        return {"status": "nothing_pending"}

    pairs, meta = [], []
    for m in pend:
        for sim, other in neighbours(expert, unpack_vec(m["embedding"]), m["text"]):
            if other["id"] == m["id"]:
                continue
            meta.append((m["id"], other["id"]))
            pairs.append(f'{len(pairs)+1}. NEW: "{m["text"]}"  EXISTING: "{other["text"]}"')
            break

    if not pairs:
        with _db_lock:
            _conn.execute("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))
            _conn.commit()
        return {"status": "no_candidates"}

    types = _types()
    try:
        client = get_client()
    except Exception:
        return {"status": "unavailable"}
    config = types.GenerateContentConfig(
        temperature=0.0,
        response_mime_type="application/json",
        system_instruction="You judge whether two statements agree, conflict, or are independent. JSON only.",
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    text = None
    for candidate in candidate_models():
        try:
            resp = client.models.generate_content(
                model=candidate,
                contents=RECONCILE_PROMPT.format(pairs="\n".join(pairs)),
                config=config)
            text = response_text(resp)
            break
        except Exception as exc:
            friendly_error(exc, candidate)
            if not is_retryable(exc):
                break
    if not text:
        return {"status": "unavailable"}
    try:
        verdicts = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("verdicts", [])
    except Exception:
        return {"status": "unparsable"}

    merged = superseded = 0
    with _db_lock:
        for v in verdicts:
            try:
                idx = int(v.get("pair", 0)) - 1
                verdict = str(v.get("verdict", "")).lower()
            except Exception:
                continue
            if not (0 <= idx < len(meta)):
                continue
            new_id, old_id = meta[idx]
            if verdict == "same":
                # Fold the new statement into the established one.
                _conn.execute(
                    "UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                    "reinforced = reinforced + 1 WHERE id = ?", (old_id,))
                _conn.execute("DELETE FROM memories WHERE id = ?", (new_id,))
                merged += 1
            elif verdict == "contradicts":
                _conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?",
                              (new_id, old_id))
                superseded += 1
        _conn.execute("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))
        _conn.commit()
    return {"status": "reconciled", "merged": merged, "superseded": superseded,
            "pairs": len(pairs)}


SYNC_EMBED_ABOVE = 18      # store size at which relevance is worth ~0.5s


def recall(expert: str, query: str, k: int = MEM_INJECT) -> List[sqlite3.Row]:
    """Choose what the model should already know for this message.

    Tiered on purpose. Lexical overlap fails exactly when it matters — "what
    should I eat" shares no words with "follows a vegetarian diet" — so it is
    never the sole basis for a decision:

      * small store  -> inject everything; filtering saves nothing and risks
                        dropping the one fact that mattered. Zero latency.
      * large store  -> rank semantically, embedding the query synchronously
                        if no vector is cached, because at that size relevance
                        is worth more than half a second.
    """
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, kind, text, embedding, confidence, reinforced, uses "
            "FROM memories WHERE expert = ? AND superseded_by IS NULL "
            "AND confidence >= ? ORDER BY confidence DESC", (expert, MEM_FLOOR)).fetchall()
    if not rows:
        return []

    # A handful of facts is cheaper to pass whole than to rank, and filtering
    # a tiny store risks dropping the single fact that mattered.
    if len(rows) <= MEM_KEEP_ALL_BELOW:
        return list(rows)

    qkey = _norm(query)[:200]
    qvec = _query_vec_cache.get(qkey)
    if qvec is None:
        # Embed whenever we are actually going to filter. The old threshold of
        # 18 meant a store of 11 ranked lexically — and lexical overlap between
        # "fever and sore throat" and "total cholesterol 226" is zero for every
        # row, so top-k returned six arbitrary facts and the model used them.
        qvec = embed_texts([query])[0]
        if qvec and len(_query_vec_cache) < 400:
            _query_vec_cache[qkey] = qvec

    scored = []
    for r in rows:
        sem = cosine(qvec, unpack_vec(r["embedding"])) if qvec else 0.0
        lex = lexical_score(query, r["text"])
        rel = max(sem, lex * 0.85)
        scored.append((rel * 0.72 + float(r["confidence"] or 0.5) * 0.28, rel, r))
    scored.sort(key=lambda t: -t[0])
    # Nothing clearing the floor means no context — not the six
    # least-irrelevant things on file.
    picked = [r for _score, rel, r in scored[:k] if rel >= MEM_RELEVANT]

    # Warm the cache so the next turn on this topic ranks semantically.
    if qvec is None and len(_query_vec_cache) < 400:
        def warm():
            v = embed_texts([query])[0]
            if v:
                _query_vec_cache[qkey] = v
        threading.Thread(target=warm, daemon=True).start()
    return picked


def touch_memories(ids: List[int]) -> None:
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE memories SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({marks})", ids)
        _conn.commit()


def decay_memories(expert: str) -> None:
    """Unused memories fade; anything that falls through the floor is dropped."""
    with _db_lock:
        _conn.execute(
            "UPDATE memories SET confidence = MAX(0.0, confidence - 0.015) "
            "WHERE expert = ? AND superseded_by IS NULL "
            "AND (last_used IS NULL OR last_used < datetime('now','-14 days'))",
            (expert,))
        _conn.execute("DELETE FROM memories WHERE confidence < ?", (MEM_FLOOR / 2,))
        _conn.commit()


# --------------------------------------------------------------------------- #
# Self-learning
# --------------------------------------------------------------------------- #

# Natural-language dissatisfaction. Users rarely press a thumbs-down; they just
# say what is wrong. Catching that is what makes the learning feel automatic.
NEGATIVE_MARKERS = (
    "that's wrong", "thats wrong", "not what i", "not what im", "incorrect",
    "you're wrong", "youre wrong", "no, ", "nope", "that's not", "thats not",
    "too long", "too short", "too much", "shorter", "briefer", "be brief",
    "simpler", "too complex", "too technical", "i already", "you already",
    "stop saying", "don't ", "dont ", "again,", "wrong answer", "makes no sense",
    "not helpful", "useless", "missed the point", "i asked",
)
POSITIVE_MARKERS = (
    "thanks", "thank you", "perfect", "exactly", "that helps", "helpful",
    "great answer", "nice", "brilliant", "spot on", "makes sense", "got it",
)


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", (t or "").lower())


def similarity(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def detect_signal(user_text: str, prev_user: str, prev_ai: str) -> Optional[Tuple[str, float]]:
    """Classify this turn against the previous one. Local, free and instant —
    an extra model call per turn would burn the daily quota just to observe."""
    t = " " + _norm(user_text).strip() + " "
    if len(t.strip()) < 2:
        return None

    for m in NEGATIVE_MARKERS:
        if _norm(m).strip() in t:
            return ("negative", 1.0)

    # Re-asking the same thing means the previous answer did not land.
    if prev_user and similarity(user_text, prev_user) > 0.72:
        return ("repeat", 0.8)

    for m in POSITIVE_MARKERS:
        if _norm(m).strip() in t:
            return ("positive", 0.6)
    return None


def record_signal(session_id: str, expert: str, kind: str, weight: float,
                  user_text: str, ai_text: str) -> None:
    with _db_lock:
        _conn.execute(
            "INSERT INTO learning_signals "
            "(session_id, expert, kind, weight, user_text, ai_text) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, expert, kind, weight, (user_text or "")[:600], (ai_text or "")[:900]),
        )
        _conn.commit()


def reinforce(expert: str, rule_ids: List[int], positive: bool, weight: float = 1.0) -> None:
    """Credit assignment: rules that were in the prompt when the user reacted
    move toward or away from confidence. Free, and it runs every turn."""
    if not rule_ids:
        return
    delta = (0.06 if positive else -0.11) * weight
    marks = ",".join("?" for _ in rule_ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE agent_rules SET "
            f"  confidence = MAX(0.0, MIN(1.0, COALESCE(confidence,0.55) + ?)), "
            f"  hits   = hits   + ?, "
            f"  misses = misses + ? "
            f"WHERE id IN ({marks})",
            [delta, 1 if positive else 0, 0 if positive else 1, *rule_ids],
        )
        _conn.execute(
            f"DELETE FROM agent_rules WHERE id IN ({marks}) AND confidence < ?",
            [*rule_ids, RULE_FLOOR],
        )
        _conn.commit()


def mark_used(rule_ids: List[int]) -> None:
    if not rule_ids:
        return
    marks = ",".join("?" for _ in rule_ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE agent_rules SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({marks})", rule_ids)
        _conn.commit()


def open_signals(expert: str) -> List[sqlite3.Row]:
    with _db_lock:
        return _conn.execute(
            "SELECT id, kind, weight, user_text, ai_text FROM learning_signals "
            "WHERE expert = ? AND consumed = 0 ORDER BY id ASC LIMIT 40",
            (expert,),
        ).fetchall()


def consume_signals(ids: List[int]) -> None:
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE learning_signals SET consumed = 1 WHERE id IN ({marks})", ids)
        _conn.commit()


def replace_rules(expert: str, rules: List[Dict[str, Any]]) -> int:
    """Swap in a consolidated rulebook, preserving the stats of rules that
    survived the review so their history is not reset."""
    with _db_lock:
        existing = _conn.execute(
            "SELECT id, rule_text, hits, misses, uses FROM agent_rules "
            "WHERE COALESCE(expert,'allrounder') = ?", (expert,)).fetchall()
        prior = {r["rule_text"].strip().lower(): r for r in existing}
        _conn.execute("DELETE FROM agent_rules WHERE COALESCE(expert,'allrounder') = ?",
                      (expert,))
        kept = 0
        for r in rules[:ACTIVE_RULE_LIMIT + 4]:
            text = str(r.get("text", "")).strip()
            if not text:
                continue
            conf = float(r.get("confidence", 0.6))
            conf = max(0.05, min(1.0, conf))
            old = prior.get(text.lower())
            _conn.execute(
                "INSERT INTO agent_rules "
                "(category, rule_text, expert, confidence, hits, misses, uses, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("learned", text, expert, conf,
                 old["hits"] if old else 0, old["misses"] if old else 0,
                 old["uses"] if old else 0, "consolidated"),
            )
            kept += 1
        _conn.commit()
    return kept


def insert_rule(category: str, rule_text: str, expert: str = DEFAULT_EXPERT) -> int:
    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO agent_rules (category, rule_text, expert) VALUES (?, ?, ?)",
            (category, rule_text, expert),
        )
        _conn.commit()
        return int(cur.lastrowid)


def delete_rule(rule_id: int) -> int:
    with _db_lock:
        cur = _conn.execute("DELETE FROM agent_rules WHERE id = ?", (rule_id,))
        _conn.commit()
        return cur.rowcount


def ensure_session(session_id: str, first_message: str) -> None:
    """Create the session row on its first turn, titled from that message."""
    title = (first_message or "New session").strip().replace("\n", " ")
    title = (title[:57] + "…") if len(title) > 58 else (title or "New session")
    with _db_lock:
        _conn.execute(
            "INSERT OR IGNORE INTO chat_sessions (session_id, title) VALUES (?, ?)",
            (session_id, title),
        )
        _conn.commit()


def log_turn(
    session_id: str, role: str, content: str, has_image: bool,
    file_name: Optional[str] = None, file_kind: Optional[str] = None,
    expert: Optional[str] = None,
) -> None:
    with _db_lock:
        _conn.execute(
            "INSERT INTO conversation_history "
            "(session_id, role, content, has_image, file_name, file_kind, expert) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, role, content, 1 if has_image else 0, file_name, file_kind, expert),
        )
        _conn.commit()


def fetch_history(session_id: str, limit: int) -> List[sqlite3.Row]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, session_id, role, content, has_image, file_name, file_kind, "
            "created_at FROM conversation_history WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return list(reversed(rows))


def bump_quota(model: str, tokens: int) -> Dict[str, int]:
    day = dt.date.today().isoformat()
    with _db_lock:
        _conn.execute(
            "INSERT INTO quota_usage (model, day, requests, tokens) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(model, day) DO UPDATE SET "
            "requests = requests + 1, tokens = tokens + excluded.tokens",
            (model, day, tokens),
        )
        _conn.commit()
        row = _conn.execute(
            "SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
            (model, day),
        ).fetchone()
    used = int(row["requests"]) if row else 0
    # The live payload must use the same per-provider ceiling the snapshot does,
    # or the HUD ring reads a Groq model against Gemini's 20-a-day limit.
    limit = PROVIDER_QUOTA.get(split_ref(model)[0], DAILY_QUOTA)
    return {
        "model": model,
        "requests_used": used,
        "requests_limit": limit,
        "requests_remaining": max(0, limit - used),
        "tokens_today": int(row["tokens"]) if row else 0,
    }


def quota_snapshot(model: str) -> Dict[str, Any]:
    day = dt.date.today().isoformat()
    with _db_lock:
        row = _conn.execute(
            "SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
            (model, day),
        ).fetchone()
    used = int(row["requests"]) if row else 0
    dead = is_exhausted(model)
    limit = PROVIDER_QUOTA.get(split_ref(model)[0], DAILY_QUOTA)
    return {
        "model": model,
        "requests_limit": limit,
        "requests_used": used,
        # Once the provider refuses, remaining is zero regardless of the local count.
        "requests_remaining": 0 if dead else max(0, limit - used),
        "exhausted": dead,
        "tokens_today": int(row["tokens"]) if row else 0,
    }


# --------------------------------------------------------------------------- #
# Gemini client
# --------------------------------------------------------------------------- #

_client: Any = None
_model_cache: Tuple[float, List[Dict[str, str]]] = (0.0, [])

# models.list() happily advertises models that 404 on generateContent (every ID
# this project originally shipped with is in that state). Rather than burn daily
# quota pre-probing all of them, the selector learns which are dead from real
# failures and prunes them.
_dead_models: set = set()

# Models Google has refused today, keyed by ISO date. This is the real quota
# signal — the local request counter only knows about calls this app made,
# so it drifts from Google's view the moment anything else uses the key.
_exhausted: Dict[str, set] = {}


def mark_exhausted(model: str) -> None:
    _exhausted.setdefault(dt.date.today().isoformat(), set()).add(model)


def is_exhausted(model: str) -> bool:
    return model in _exhausted.get(dt.date.today().isoformat(), set())


def next_available_model(exclude: Optional[str] = None) -> Optional[str]:
    """The next model that is neither retired nor known-exhausted today."""
    try:
        for entry in list_models():
            mid = entry["id"]
            if mid == exclude or is_exhausted(mid) or mid in _dead_models:
                continue
            return mid
    except Exception:
        pass
    return None


def get_client() -> Any:
    global _client
    if _client is not None:
        return _client
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail=(
                "GEMINI_API_KEY is not set. Copy .env.example to .env and add your "
                "key, or run: export GEMINI_API_KEY=..."
            ),
        )
    try:
        from google import genai

        _client = genai.Client(api_key=api_key)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - depends on local install
        raise HTTPException(
            status_code=503, detail=f"Could not initialise the Gemini client: {exc}"
        ) from exc
    return _client


def _types() -> Any:
    from google.genai import types

    return types


def _model_cache_invalidate() -> None:
    global _model_cache
    _model_cache = (0.0, [])


def pretty_model(name: str) -> str:
    """Human label for a model reference from any provider."""
    head, sep, rest = name.partition(":")
    if sep and head in PROVIDERS:
        tail = rest.split("/")[-1].removesuffix(":free")
        return f"{PROVIDERS[head]['label']} · {tail}"
    return " ".join(w.capitalize() for w in name.replace("models/", "").split("-"))


def list_models(force: bool = False) -> List[Dict[str, str]]:
    """Live model list for the selector. Hardcoding IDs here ages badly — every
    model this project originally targeted has since been retired."""
    global _model_cache
    ts, cached = _model_cache
    if cached and not force and (time.time() - ts) < 600:
        return cached

    client = get_client()
    out: List[Dict[str, str]] = []
    try:
        for m in client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            # Chat-capable text/multimodal families only.
            if not name.startswith("gemini"):
                continue
            if any(k in name for k in ("embedding", "tts", "image", "transcribe",
                                       "computer-use", "robotics")):
                continue
            if name in _dead_models:
                continue
            out.append({"id": name, "label": pretty_model(name)})
    except Exception as exc:  # pragma: no cover - network dependent
        raise HTTPException(
            status_code=502, detail=f"Could not list models: {str(exc)[:200]}"
        ) from exc

    def rank(entry: Dict[str, str]) -> Tuple[int, str]:
        n = entry["id"]
        if n.endswith("-latest"):
            return (0, n)
        if "preview" in n:
            return (2, n)
        return (1, n)

    out.sort(key=rank)
    _model_cache = (time.time(), out)
    return out


# --------------------------------------------------------------------------- #
# In-app viewer
#
# Nothing here touches the operating system. "Play a video", "play a song" and
# "open a website" all resolve to a URL the page embeds in its own panel — the
# same way a chat app shows a video beside the conversation. No AppleScript,
# no launching apps, no screen access, and therefore no macOS permission
# prompt, ever. The only network traffic is to the site the person asked for.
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


def youtube_search(query: str, limit: int = 6) -> List[Dict[str, str]]:
    """Top results for a query, read from YouTube's own results page.

    No API key: the page carries its results as JSON and the ids are right
    there. Only the query goes to YouTube, which is the same as typing it into
    the site. Results are cached briefly so "next video" is free."""
    q = (query or "").strip()
    if not q:
        return []
    hit = _YT_CACHE.get(q.lower())
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    import httpx

    try:
        with httpx.Client(headers=YT_UA, timeout=12, follow_redirects=True) as http:
            page = http.get("https://www.youtube.com/results",
                            params={"search_query": q}).text
    except Exception:
        return []
    out: List[Dict[str, str]] = []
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
        out.append({
            "id": vid,
            "title": json.loads('"' + title.group(1) + '"') if title else "Video",
            "channel": json.loads('"' + chan.group(1) + '"') if chan else "",
            "length": length,
            "views": views,
            "published": when,
            "desc": desc[:280],
            "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
            "poster": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            # Privacy-enhanced domain: YouTube sets no tracking cookies unless
            # the person actually plays the video.
            # enablejsapi lets the page hear the player's own error events, so
            # a video whose owner disabled embedding is skipped automatically
            # instead of sitting there saying "unavailable".
            # controls=0: the page draws its own player chrome over the video,
            # so YouTube's bar would only double up.
            "embed": (f"https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&rel=0&enablejsapi=1"
                      f"&playsinline=1&controls=0&modestbranding=1&iv_load_policy=3&disablekb=1&fs=0"),
            "watch": f"https://www.youtube.com/watch?v={vid}",
        })
        if len(out) >= limit:
            break
    _YT_CACHE[q.lower()] = (time.time(), out)
    return out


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

_V_YT_WHAT = re.compile(
    r"\b(?:play|put on|watch|find|show me|search for|search)\s+"
    r"(?:the\s+|a\s+|some\s+)?(?:video\s+(?:of|about|for)\s+|yt\s+video\s+(?:of|about|for)\s+)?"
    r"(.+?)\s+(?:on|from|in)\s+(?:youtube|yt)\b", re.I)
_V_YT_LEAD = re.compile(
    r"\b(?:play|show(?:\s+me)?|watch|find|open)\s+(?:a\s+|the\s+|some\s+)?"
    r"(?:(?:youtube|yt)\s+)?(?:video|videos|clip)s?\s*(?:of|about|for|on)\s+(.+?)\s*$", re.I)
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

    # Player, volume, calendar, drafts and maps — all things the page does
    # itself. Checked first because "pause" and "next" are one word and would
    # otherwise fall to the music matcher.
    # "search X in wikipedia" — the site names where to look, and the site's
    # own search is what opens. Wikipedia goes straight to the article.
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

    m = _V_YT_WHAT.search(raw) or _V_YT_LEAD.search(raw)
    if m:
        return {"kind": "youtube", "query": m.group(1).strip()}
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


def itunes_lookup(query: str) -> Optional[Dict[str, Any]]:
    """Track metadata and a 30-second preview from Apple's open search
    endpoint. No key, no account, and the preview is a plain audio URL that
    plays on every platform with no embed policy in the way — which makes it
    the one music source that can never be blocked."""
    q = (query or "").strip()
    if not q:
        return None
    hit = _itunes_cache.get(q.lower())
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        import httpx
        resp = httpx.get("https://itunes.apple.com/search",
                         params={"term": q, "media": "music", "entity": "song", "limit": 6},
                         timeout=8)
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
    _itunes_cache[q.lower()] = (time.time(), track)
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
    hit = _genre_cache.get(key)
    if hit and time.time() - hit[0] < 6 * 3600:
        rows = hit[1]
    else:
        rows = []
        try:
            import httpx
            resp = httpx.get(f"https://itunes.apple.com/us/rss/topsongs/genre={gid}/limit=25/json",
                             timeout=8, follow_redirects=True)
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
        _genre_cache[key] = (time.time(), rows)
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
    hit = _artist_cache.get(key)
    if hit and time.time() - hit[0] < 6 * 3600:
        rows = hit[1]
    else:
        try:
            import httpx
            resp = httpx.get("https://itunes.apple.com/lookup",
                             params={"id": key, "entity": "song", "limit": 12}, timeout=8)
            rows = [x for x in (resp.json().get("results") or [])
                    if x.get("wrapperType") == "track" and x.get("previewUrl")] \
                if resp.status_code == 200 else []
        except Exception:
            rows = []
        _artist_cache[key] = (time.time(), rows)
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
    return d.strftime("%A %-d %B at %-I:%M %p").replace("AM", "am").replace("PM", "pm")


def view_payload(req: Dict[str, Any], session_id: str = "") -> Dict[str, Any]:
    """Resolve a request into what the panel needs, and what Aurora says."""
    kind = req.get("kind")

    if kind == "references":
        q = req.get("query") or ""
        if q == "__last__":
            # "show references" on its own means the thing we were just
            # talking about.
            q = _last_topic.get(session_id, "")
            if not q:
                return {"kind": "references", "ok": False,
                        "say": "References for what? Name the thing and I will show you."}
        refs = references_for(reference_subject(q) or q)
        if not refs:
            return {"kind": "references", "ok": False,
                    "say": f"I could not find references for {q}."}
        _last_topic[session_id] = refs["subject"]
        n = len(refs["images"])
        say = (f"Here is {refs['subject']}" + (f" — {refs['description']}." if refs.get("description") else ".")
               + (f" {n} picture{'s' if n != 1 else ''} and the article." if n else " The article is in the panel."))
        out = {"kind": "references", "ok": True, "say": say, **refs}
        if req.get("open_article"):
            out["open_url"] = refs["links"][0]["url"]
        return out

    if kind == "player":
        cmd = req.get("command") or "play"
        said = {"play": "Playing.", "pause": "Paused.", "next": "Next one.",
                "previous": "Going back.", "close": "Closing the player."}.get(cmd, "Done.")
        return {"kind": "player", "ok": True, "command": cmd, "say": said}

    if kind == "volume":
        if "delta" in req:
            return {"kind": "volume", "ok": True, "delta": int(req["delta"]),
                    "say": "Louder." if req["delta"] > 0 else "Quieter."}
        lvl = max(0, min(100, int(req.get("level") or 0)))
        return {"kind": "volume", "ok": True, "level": lvl,
                "say": "Muted." if lvl == 0 else f"Volume {lvl} percent."}

    if kind == "maps":
        q = req.get("query") or ""
        url = "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote_plus(q)
        return {"kind": "open", "ok": True, "url": url, "say": f"Showing {q} on the map."}

    if kind == "calendar":
        d = _details(req.get("text") or "", "calendar event")
        name = str(d.get("title") or "").strip()
        try:
            begin = dt.datetime.fromisoformat(str(d.get("start") or ""))
        except Exception:
            begin = None
        if not name or not begin:
            return {"kind": "calendar", "ok": False,
                    "say": "I could not work out the event and time — say something "
                           "like 'add dentist to my calendar tomorrow at 3pm'."}
        try:
            span = max(5, min(1440, int(float(d.get("minutes") or 60))))
        except Exception:
            span = 60
        end = begin + dt.timedelta(minutes=span)
        fmt = "%Y%m%dT%H%M%S"
        gcal = "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode({
            "action": "TEMPLATE", "text": name,
            "dates": f"{begin.strftime(fmt)}/{end.strftime(fmt)}",
            "details": str(d.get("notes") or "Added by Aurora")})
        return {"kind": "calendar", "ok": True, "confirm": True,
                "title": name, "when": _spoken_when(begin), "minutes": span,
                "gcal": gcal, "ics": _ics(name, begin, end, str(d.get("notes") or "")),
                "filename": re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() + ".ics",
                "say": f"“{name}”, {_spoken_when(begin)}, {span} minutes. Add it to "
                       "your calendar, or to Google Calendar — your choice."}

    if kind in ("mail", "sms"):
        d = _details(req.get("text") or "", "email" if kind == "mail" else "text message")
        to = str(d.get("to") or "").strip()
        body = str(d.get("body") or "").strip()
        if kind == "mail":
            q = urllib.parse.urlencode({"subject": str(d.get("subject") or ""), "body": body})
            url = f"mailto:{urllib.parse.quote(to)}?{q}"
            say = f"Email draft{(' to ' + to) if to else ''} ready — I have not sent it."
        else:
            url = f"sms:{urllib.parse.quote(to)}?&body={urllib.parse.quote(body)}"
            say = f"Message draft{(' to ' + to) if to else ''} ready — I have not sent it."
        return {"kind": "open", "ok": True, "confirm": True, "url": url,
                "draft": {"to": to, "subject": d.get("subject"), "body": body},
                "say": say}

    if kind in ("youtube", "music"):
        q = req.get("query") or ""
        track = itunes_lookup(q) if kind == "music" else None
        # Major labels (VEVO, "Official", "Records") block off-site playback
        # almost without exception, so for music the pool is widened and
        # label uploads are ranked last: the page will skip anything that
        # refuses, and it should have somewhere to land. The pool is searched
        # by the song's real name, so "play beautiful now" does not land on
        # whatever upload happens to match two common words.
        yt_q = (f"{track['title']} {track['artist']}" if track and track.get("artist") else q)
        if kind == "music" and track:
            # Three independent lookups, one wait.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=3) as ex:
                yt_f = ex.submit(youtube_search, yt_q, 10)
                top_f = ex.submit(artist_top, track.get("artist_id"), track.get("title") or "")
                sim_f = ex.submit(genre_top, track.get("genre") or "", track.get("artist") or "")
                enrich_track(track, top_f, sim_f)
                try:
                    results = yt_f.result()
                except Exception:
                    results = []
        else:
            results = youtube_search(yt_q if kind == "music" else q, limit=10)
        if kind == "music" and results:
            LABEL = re.compile(r"vevo|official|records|entertainment|\bmusic\b|t-series|"
                               r"sony|universal|warner|emi\b", re.I)
            results = ([r for r in results if not LABEL.search(r.get("channel") or "")]
                       + [r for r in results if LABEL.search(r.get("channel") or "")])
        if not results and not (kind == "music" and track and track.get("preview")):
            return {"kind": kind, "ok": False,
                    "say": f"I could not find {req.get('query')} on YouTube just now."}
        first = results[0] if results else None
        if kind == "music":
            # The player UI is built from the track, not the upload: proper
            # title and artist, real artwork, and a preview that always plays.
            name = (f"{track['title']} by {track['artist']}" if track and track.get("artist")
                    else (track["title"] if track else req.get("query")))
            links = {"spotify": "https://open.spotify.com/search/" + urllib.parse.quote(req.get("query") or ""),
                     "apple": (track or {}).get("apple") or
                              "https://music.apple.com/search?term=" + urllib.parse.quote(req.get("query") or ""),
                     "ytmusic": "https://music.youtube.com/search?q=" + urllib.parse.quote(req.get("query") or "")}
            return {"kind": "music", "ok": True, "query": req.get("query"),
                    "results": results, "current": first, "track": track,
                    "links": links, "say": f"Playing {name}."}
        say = f"Here is {first['title']}" + (f" by {first['channel']}." if first["channel"] else ".")
        return {"kind": kind, "ok": True, "query": req.get("query"),
                "results": results, "current": first, "say": say}
    if kind == "search":
        q = req.get("query") or ""
        url = "https://duckduckgo.com/?q=" + urllib.parse.quote_plus(q) + "&kae=d"
        return {"kind": "site", "ok": True, "url": url, "embeddable": True,
                "title": f"Search: {q}", "host": "duckduckgo.com",
                "say": f"Searching for {q}."}
    if kind == "site":
        check = embed_check(req.get("url") or "")
        if not check.get("ok"):
            return {"kind": "site", "ok": False, "say": check.get("why")}
        # Most sites refuse to be framed; those open in a new tab, which is
        # what "open a website" means to most people anyway.
        say = (f"Opening {check['host']}." if check["embeddable"] else
               f"Opening {check['host']} in a new tab.")
        return {"kind": "site", "ok": True, "url": check["url"],
                "embeddable": check["embeddable"], "title": check["title"],
                "host": check["host"], "say": say}
    return {"kind": kind, "ok": False, "say": "I cannot show that."}


# --------------------------------------------------------------------------- #
# Standing advice — the ledger that re-examines itself
#
# Every assistant treats a conversation as disposable. It tells you "ibuprofen
# four hundred milligrams three times a day", you act on that for a fortnight,
# and when something arrives that invalidates it — a kidney panel, new stomach
# pain, a pregnancy, an injury — nothing goes back and tells you. The advice is
# orphaned, and you keep following it.
#
# So every actionable thing an expert commits to is recorded here with the
# assumptions it rested on and the specific conditions that would overturn it.
# When new evidence appears, every open item is re-checked against it, and
# anything now unsafe or obsolete is raised unprompted.
#
# This is only possible because Aurora already keeps a per-person history,
# their own documents, and the protocols that produced the advice.
# --------------------------------------------------------------------------- #

STANDING_KINDS = ("dose", "program", "plan", "monitor", "restriction", "deadline")
STANDING_OPEN = "open"
STANDING_MAX_OPEN = 40          # re-checking more than this per turn is wasteful

EXTRACT_STANDING_PROMPT = """Read this exchange and list the things the assistant
committed the person to doing. Only genuine, actionable commitments — a dose, a
programme, a plan with steps, something to monitor, something to avoid, a
deadline. Ignore pleasantries, questions, and general education.

EXCHANGE:
{exchange}

For each commitment, give the conditions that would make it WRONG or UNSAFE
later. That is the important part. Think about what a careful professional would
want to know had changed: a new diagnosis, a new medicine, a worsening organ
function, a new symptom, pregnancy, an injury, a changed goal or date.

Answer with JSON only:
{{"items": [{{"kind": "dose|program|plan|monitor|restriction|deadline",
"statement": "what they were told to do, in one plain sentence including any
numbers", "assumptions": ["what had to be true for this to be right"],
"invalidators": ["a specific change that would overturn it"],
"review_days": how many days until this should be revisited, or null}}]}}

Be precise, not broad, about each invalidator. "Kidney or liver disease" as one
condition is wrong: it withdraws paracetamol for a kidney result, when
paracetamol is the safer choice in kidney impairment and it is ibuprofen that
must go. Name the one organ, value or event that actually matters for THAT
commitment, one condition per entry. An invalidator that is really just general
caution should be left out — it will only produce false alarms later.

Return an empty list if the assistant committed to nothing actionable. Never
invent a commitment that was not made."""

REEXAMINE_PROMPT = """You are re-checking advice this person was given earlier
against something they have just told you or uploaded. This is a safety check:
the point is to catch advice that has become wrong.

NEW INFORMATION:
{evidence}

STANDING ADVICE, each with the conditions that would overturn it:
{items}

For each item, decide honestly whether the new information actually triggers one
of its invalidators or plainly contradicts its assumptions.

Answer with JSON only:
{{"verdicts": [{{"id": the item id, "verdict": "unsafe|obsolete|unchanged",
"invalidator": "the item's OWN listed overturning condition that the new
information actually triggers, copied from the list above",
"because": "one plain sentence naming what in the new information triggers it",
"instead": "what they should do now, in one or two plain sentences"}}]}}

An item is only overturned if the new information triggers one of the
conditions ALREADY LISTED against it. You must quote that condition in
"invalidator". If nothing in the new information matches one of the listed
conditions, the verdict is "unchanged" — even if you can think of a reason a
cautious clinician might revisit it. General caution is not an invalidator.
Do not reason your way to a concern the list does not contain.

Use "unsafe" only when continuing to follow the advice could plausibly cause
harm. Use "obsolete" when it is no longer correct but not harmful. Use
"unchanged" for everything else — and most items will be unchanged. A false
alarm about someone's medication destroys their trust in every real alarm
afterwards, so silence is the safer error here."""


# Re-examination costs a model call, so it runs when the turn actually carries
# new evidence rather than on every "ok thanks". A missed check is the failure
# that matters, so the gate errs toward firing.
NEW_EVIDENCE = re.compile(
    r"\b(test|tests|result|results|report|panel|scan|x-?ray|mri|ultrasound|"
    r"blood work|bloods|biopsy|swab|"
    r"diagnos\w*|diagnosed|turns out|found out|doctor said|gp said|"
    r"consultant|specialist|hospital|admitted|"
    r"egfr|creatinine|alt|ast|bilirubin|hba1c|tsh|ldl|hdl|platelet|"
    r"haemoglobin|hemoglobin|white cell|crp|"
    r"pregnan\w*|expecting|"
    r"now (?:taking|on)|started (?:taking|on)|prescribed|new medication|"
    r"new medicine|switched to|came off|stopped taking|"
    r"injur\w*|sprain\w*|broke|fractur\w*|torn|"
    r"worse|worsen\w*|new symptom|started (?:having|getting)|"
    r"allerg\w*|reaction|rash|bleeding|blood in|vomit\w*|"
    r"kidney|liver|heart|ulcer|asthma)\b", re.I)


def wants_reexamine(text: str) -> bool:
    return bool(NEW_EVIDENCE.search(text or ""))


def standing_add(session_id: str, expert: str, item: Dict[str, Any]) -> Optional[int]:
    kind = str(item.get("kind") or "plan").lower()
    if kind not in STANDING_KINDS:
        kind = "plan"
    statement = str(item.get("statement") or "").strip()
    if len(statement) < 8:
        return None
    invalidators = [str(x).strip() for x in (item.get("invalidators") or []) if str(x).strip()]
    assumptions = [str(x).strip() for x in (item.get("assumptions") or []) if str(x).strip()]
    if not invalidators:
        # Without a way to overturn it, an entry can never be re-examined, so
        # it would sit in the ledger for ever pretending to be watched.
        return None
    review_at = None
    try:
        days = item.get("review_days")
        if days is not None and float(days) > 0:
            review_at = (dt.datetime.now() + dt.timedelta(days=float(days))
                         ).replace(second=0, microsecond=0).isoformat(sep=" ")
    except Exception:
        review_at = None

    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO standing_advice (session_id, expert, kind, statement, "
            "assumptions, invalidators, review_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, expert_or_default(expert), kind, statement[:600],
             json.dumps(assumptions[:8]), json.dumps(invalidators[:8]),
             review_at, STANDING_OPEN))
        _conn.commit()
        return int(cur.lastrowid)


def standing_open(expert: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = ("SELECT id, session_id, expert, kind, statement, assumptions, "
           "invalidators, review_at, status, created_at FROM standing_advice "
           "WHERE status = ?")
    args: List[Any] = [STANDING_OPEN]
    if expert:
        sql += " AND expert = ?"
        args.append(expert_or_default(expert))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(STANDING_MAX_OPEN)
    with _db_lock:
        rows = _conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for field in ("assumptions", "invalidators"):
            try:
                d[field] = json.loads(d[field] or "[]")
            except Exception:
                d[field] = []
        out.append(d)
    return out


def standing_all(limit: int = 60) -> List[Dict[str, Any]]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, expert, kind, statement, status, because, instead, "
            "review_at, created_at, closed_at FROM standing_advice "
            "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC LIMIT ?",
            (limit,)).fetchall()
    return [dict(r) for r in rows]


def standing_close(item_id: int, status: str, because: str = "",
                   instead: str = "") -> None:
    with _db_lock:
        _conn.execute(
            "UPDATE standing_advice SET status = ?, because = ?, instead = ?, "
            "closed_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, because[:400], instead[:600], item_id))
        _conn.commit()


def extract_standing(session_id: str, expert: str,
                     exchange: List[Tuple[str, str]]) -> int:
    """Record what the expert just committed the person to."""
    if not exchange:
        return 0
    convo = "\n".join(f"{role.upper()}: {txt[:700]}" for role, txt in exchange[-4:])
    raw = generate_json(
        EXTRACT_STANDING_PROMPT.format(exchange=convo),
        "You extract actionable commitments and the conditions that would "
        "overturn them. JSON only, no prose.", temperature=0.1)
    if not raw:
        return 0
    try:
        items = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]).get("items", [])
    except Exception:
        return 0
    kept = 0
    for item in items[:6]:
        if isinstance(item, dict) and standing_add(session_id, expert, item):
            kept += 1
    return kept


def reexamine_standing(evidence: str, expert: Optional[str] = None
                       ) -> List[Dict[str, Any]]:
    """Check new evidence against every open item. Returns what it overturned."""
    items = standing_open(expert)
    if not items or len(evidence.strip()) < 12:
        return []

    rendered = "\n".join(
        f"id {it['id']} ({it['kind']}): {it['statement']}\n"
        f"    assumed: {'; '.join(it['assumptions']) or 'nothing recorded'}\n"
        f"    overturned by: {'; '.join(it['invalidators'])}"
        for it in items)
    raw = generate_json(
        REEXAMINE_PROMPT.format(evidence=evidence[:2500], items=rendered[:7000]),
        "You re-check standing advice against new information. You are "
        "deliberately conservative: most items are unchanged. JSON only.",
        temperature=0.0)
    if not raw:
        return []
    try:
        verdicts = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]).get("verdicts", [])
    except Exception:
        return []

    by_id = {it["id"]: it for it in items}
    raised: List[Dict[str, Any]] = []
    for v in verdicts:
        if not isinstance(v, dict):
            continue
        verdict = str(v.get("verdict") or "unchanged").lower()
        if verdict not in ("unsafe", "obsolete"):
            continue
        try:
            iid = int(v.get("id"))
        except Exception:
            continue
        item = by_id.get(iid)
        if not item:
            continue
        # The claimed invalidator has to be one this item actually recorded.
        # Without this the model free-associates: eGFR 48 was used to withdraw
        # "stay well-hydrated" and advise fluid restriction, which is wrong
        # for moderate kidney impairment and is precisely the false alarm that
        # would make every later warning ignorable.
        claimed = str(v.get("invalidator") or "").strip()
        if not claimed:
            continue
        listed = item.get("invalidators") or []
        if not any(similarity(claimed, cond) >= 0.55
                   or _norm(claimed) in _norm(cond)
                   or _norm(cond) in _norm(claimed) for cond in listed):
            continue
        because = str(v.get("because") or "").strip()
        instead = str(v.get("instead") or "").strip()
        standing_close(iid, "unsafe" if verdict == "unsafe" else "obsolete",
                       because, instead)
        raised.append({"id": iid, "kind": item["kind"], "expert": item["expert"],
                       "statement": item["statement"], "verdict": verdict,
                       "invalidator": claimed,
                       "because": because, "instead": instead,
                       "created_at": item["created_at"]})
    return raised


def standing_alert(raised: List[Dict[str, Any]]) -> str:
    """What Aurora says, unprompted, when her own earlier advice no longer holds."""
    if not raised:
        return ""
    lines = []
    unsafe = [r for r in raised if r["verdict"] == "unsafe"]
    lead = ("Before anything else — something you have just told me changes "
            "advice I gave you earlier."
            if unsafe else
            "One thing worth flagging: advice I gave you earlier no longer fits.")
    lines.append(lead)

    def sentence(text: str, cap: bool = True) -> str:
        """cap=False for a clause joined mid-sentence, so "because An eGFR…"
        does not come out with a capital in the middle."""
        text = (text or "").strip()
        if not text:
            return ""
        if cap:
            text = text[0].upper() + text[1:]
        elif len(text) > 1 and text[1:2].islower():
            text = text[0].lower() + text[1:]
        return text if text[-1] in ".!?" else text + "."

    for r in raised:
        when = str(r.get("created_at") or "")[:10]
        said = (r["statement"] or "").strip().rstrip(".")
        lines.append(sentence(
            f"Earlier{' (' + when + ')' if when else ''} I told you: {said}"))
        lines.append("That no longer holds, because "
                     + sentence(r["because"].rstrip("."), cap=False))
        if r.get("instead"):
            lines.append(sentence("Instead: " + r["instead"].rstrip(".")))
    return " ".join(x for x in lines if x)


def mine_standing_async(session_id: str, expert: str) -> None:
    """Extraction runs off the critical path, like memory mining."""
    def work() -> None:
        try:
            rows = fetch_history(session_id, 6)
            exchange = [(r["role"], r["content"] or "") for r in rows
                        if (r["content"] or "").strip()]
            if len(exchange) >= 2:
                extract_standing(session_id, expert, exchange)
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()

# --------------------------------------------------------------------------- #
# Handover summaries
#
# A GP appointment is seven minutes long and people forget half of what they
# meant to say. Aurora has already taken the history — the useful thing is to
# hand it over: what was reported, when it started, what has been tried, what
# the numbers were, and the questions worth asking. The same shape works for
# a trainer, a tutor or a therapist, so the framing is per expert.
# --------------------------------------------------------------------------- #

HANDOVER_TARGET = {
    "health":     ("your doctor", "clinical"),
    "fitness":    ("a coach or physiotherapist", "training"),
    "mindful":    ("a therapist or counsellor", "wellbeing"),
    "teacher":    ("a tutor or teacher", "learning"),
    "allrounder": ("whoever you are seeing next", "general"),
}

HANDOVER_PROMPT = """You are preparing a handover note the person will take to {target}.

This is the conversation you had with them:
{transcript}

Write the note so it can be read in under a minute by someone who has never
seen this person. Use these headings exactly, each on its own line, with the
content as plain sentences underneath. Omit a heading entirely if the
conversation genuinely contains nothing for it — never pad it with guesses.

WHAT THEY REPORTED
The presenting problem in their own terms, plus anything measured: numbers,
dates, durations, test values with their units.

TIMELINE
When it started and how it has changed. Be specific about dates and durations
wherever the conversation gives them.

RELEVANT BACKGROUND
Existing conditions, regular medicines, allergies, age, anything else that
bears on it. Write "not discussed" if it never came up — that absence is
itself useful to whoever reads this.

WHAT HAS BEEN TRIED
What they have already done or taken, and whether it helped.

MY ASSESSMENT
What you thought was most likely and how confident you were. Make clear this
was reasoning from a conversation, without examination or tests.

QUESTIONS TO ASK
Three to five specific questions worth putting to {target}, phrased so they
can be read aloud.

Rules. Use only what is in the conversation — do not invent a symptom, a date,
a dose or a test result. Plain text only: no markdown, no asterisks, no bullet
characters. Write it for the reader, not for the person's reassurance."""


def session_expert(session_id: str) -> Optional[str]:
    """The expert who handled most of this session."""
    with _db_lock:
        row = _conn.execute(
            "SELECT expert, COUNT(*) n FROM conversation_history "
            "WHERE session_id = ? AND expert IS NOT NULL AND expert != '' "
            "GROUP BY expert ORDER BY n DESC LIMIT 1", (session_id,)).fetchone()
    return row["expert"] if row else None


def handover_note(session_id: str, expert: Optional[str] = None) -> Dict[str, Any]:
    """A summary of one conversation, written to be handed to a professional."""
    rows = fetch_history(session_id, 80)
    if not rows:
        raise HTTPException(status_code=404,
                            detail="Nothing in that conversation to summarise yet.")

    turns = [r for r in rows if (r["content"] or "").strip()]
    if len(turns) < 2:
        raise HTTPException(
            status_code=400,
            detail="There is not enough of a conversation here to hand over. "
                   "Talk it through first, then ask for the summary.")

    # fetch_history does not select the expert column, so it is read directly
    # — and the note belongs to whoever handled most of the conversation, not
    # whoever happened to answer last.
    eid = expert_or_default(expert or session_expert(session_id))
    target, kind = HANDOVER_TARGET.get(eid, HANDOVER_TARGET["allrounder"])
    transcript = "\n".join(
        f"{'THEM' if r['role'] == 'user' else 'YOU'}: {(r['content'] or '').strip()[:900]}"
        for r in turns)[:14000]

    prompt = HANDOVER_PROMPT.format(target=target, transcript=transcript)
    text, used = "", None
    detail = None
    for ref in candidate_models(expert=eid):
        try:
            text, _ = run_model(
                ref, prompt,
                system_instruction=("You write concise, factual handover notes for "
                                    "professionals. Plain text only. Never invent "
                                    "a detail that is not in the source."),
                temperature=0.15)
            used = ref
            if text:
                break
        except Exception as exc:
            detail = friendly_error(exc, ref)
            if not is_retryable(exc):
                break
    if not text:
        raise HTTPException(status_code=502,
                            detail=detail or "Could not write the summary just now.")

    note = spoken_text(text)
    stamp = dt.datetime.now().strftime("%d %B %Y, %H:%M")
    header = (f"AURORA HANDOVER NOTE — {kind.upper()}\n"
              f"Prepared {stamp} for {target}\n"
              f"Based on a conversation, not an examination.\n"
              + "-" * 62 + "\n\n")
    return {"session_id": session_id, "expert": eid, "target": target,
            "kind": kind, "note": header + note, "body": note,
            "turns": len(turns), "model": used,
            "filename": f"aurora-{kind}-note-{dt.date.today().isoformat()}.txt"}

# --------------------------------------------------------------------------- #
# Reminders
#
# Vita says "recheck your temperature in 48 hours and see someone if it has
# not come down". Nothing then happens, which makes the advice decorative.
# A companion that cannot follow up is a search box with a voice.
#
# Parsing is local and deterministic — a model call to understand "in two
# days" would be slower, cost quota, and occasionally hallucinate a date.
# --------------------------------------------------------------------------- #

REMIND_INTENT = re.compile(
    r"\b(?:remind me|set a reminder|reminder|remember to remind me|"
    r"nudge me|ping me|don'?t let me forget)\b", re.I)

_UNITS = {
    "minute": 60, "minutes": 60, "min": 60, "mins": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600,
    "day": 86400, "days": 86400,
    "week": 604800, "weeks": 604800,
    "month": 2592000, "months": 2592000,
}
_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
             "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "twelve": 12, "fourteen": 14, "half": 0}

_IN_DELAY = re.compile(
    r"\bin\s+(a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|"
    r"fourteen|\d{1,4})\s*(minutes?|mins?|hours?|hrs?|days?|weeks?|months?)\b", re.I)
_AT_CLOCK = re.compile(
    r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
_TOMORROW = re.compile(r"\b(tomorrow|tonight|this evening|next week)\b", re.I)

_PERSON = {"my": "your", "mine": "yours", "myself": "yourself",
           "i": "you", "me": "you", "i'm": "you're", "im": "you're",
           "i've": "you've", "i'll": "you'll"}
_FLIP_PERSON = re.compile(
    r"\b(my|mine|myself|i|me|i'm|im|i've|i'll)\b", re.I)
_LEAD_IN = re.compile(
    r"^(?:you|we)\s+(?:need to|have to|should|must|ought to|want to|"
    r"" r")\s*", re.I)

# What the reminder is actually about.
_ABOUT = re.compile(
    r"\b(?:to|about|that|for)\s+(.{2,160}?)\s*$", re.I | re.S)


def parse_reminder(text: str, now: Optional[dt.datetime] = None
                   ) -> Optional[Dict[str, Any]]:
    """Turn 'remind me in two days to recheck my temperature' into a due time
    and a subject, or None if this is not a reminder at all."""
    raw = (text or "").strip()
    if not REMIND_INTENT.search(raw):
        return None
    now = now or dt.datetime.now()
    due: Optional[dt.datetime] = None

    m = _IN_DELAY.search(raw)
    if m:
        word = m.group(1).lower()
        count = _WORD_NUM.get(word, None)
        if count is None:
            try:
                count = int(word)
            except ValueError:
                count = 1
        unit = m.group(2).lower().rstrip(".")
        seconds = _UNITS.get(unit) or _UNITS.get(unit.rstrip("s")) or 3600
        due = now + dt.timedelta(seconds=count * seconds)
    else:
        day = _TOMORROW.search(raw)
        base = now
        evening = False
        if day:
            which = day.group(1).lower()
            evening = which in ("tonight", "this evening")
            if which == "tomorrow":
                base = (now + dt.timedelta(days=1)).replace(hour=9, minute=0)
            elif which == "next week":
                base = (now + dt.timedelta(days=7)).replace(hour=9, minute=0)
            else:                                   # tonight / this evening
                base = now.replace(hour=20, minute=0)
                if base <= now:
                    base = now + dt.timedelta(hours=2)
            due = base
        clock = _AT_CLOCK.search(raw)
        if clock:
            hour = int(clock.group(1))
            minute = int(clock.group(2) or 0)
            meridiem = (clock.group(3) or "").lower()
            if meridiem == "pm" and hour < 12:
                hour += 12
            if meridiem == "am" and hour == 12:
                hour = 0
            if not meridiem and hour < 12 and evening:
                # "tonight at 9" is 21:00. Without this the hour stayed 9,
                # fell before now, and rolled to 9am tomorrow.
                hour += 12
            elif not meridiem and hour < 8:
                hour += 12          # "at 7" almost always means the evening
            target = (due or now).replace(hour=min(hour, 23), minute=minute,
                                          second=0, microsecond=0)
            if target <= now:
                target += dt.timedelta(days=1)
            due = target

    if due is None:
        return None

    subject = ""
    body = REMIND_INTENT.sub("", raw)
    body = _IN_DELAY.sub("", body)
    body = _AT_CLOCK.sub("", body)
    body = _TOMORROW.sub("", body)
    about = _ABOUT.search(body.strip(" ,.!?"))
    if about:
        subject = about.group(1).strip(" ,.!?")
    if not subject:
        subject = body.strip(" ,.!?") or "your reminder"
    # The subject is echoed back and shown in the list, so first person has to
    # flip: "recheck my temperature" said back is "recheck your temperature".
    subject = _FLIP_PERSON.sub(lambda m: _PERSON[m.group(0).lower()], subject)
    # "remind me that I need to refill my prescription" captures "I need to
    # refill…", which after the flip reads "to you need to refill…". The
    # subject should be the action, so the lead-in comes off.
    subject = _LEAD_IN.sub("", subject).strip(" ,.!?")
    return {"subject": subject[:200],
            "due_at": due.replace(second=0, microsecond=0).isoformat(sep=" ")}


def reminder_add(subject: str, due_at: str, expert: str = DEFAULT_EXPERT,
                 session_id: str = "") -> Dict[str, Any]:
    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO reminders (subject, due_at, expert, session_id) "
            "VALUES (?, ?, ?, ?)",
            (subject[:200], due_at, expert_or_default(expert), session_id or ""))
        _conn.commit()
        rid = int(cur.lastrowid)
    return {"id": rid, "subject": subject[:200], "due_at": due_at,
            "expert": expert_or_default(expert)}


def reminder_list(include_done: bool = False) -> List[Dict[str, Any]]:
    sql = ("SELECT id, subject, due_at, expert, session_id, done, created_at "
           "FROM reminders")
    if not include_done:
        sql += " WHERE done = 0"
    sql += " ORDER BY due_at ASC"
    with _db_lock:
        rows = _conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def reminders_due(now: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    stamp = (now or dt.datetime.now()).replace(microsecond=0).isoformat(sep=" ")
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, subject, due_at, expert, session_id FROM reminders "
            "WHERE done = 0 AND due_at <= ? ORDER BY due_at ASC", (stamp,)
        ).fetchall()
    return [dict(r) for r in rows]


def reminder_done(rid: Optional[int] = None) -> int:
    with _db_lock:
        if rid is None:
            n = _conn.execute("UPDATE reminders SET done = 1 WHERE done = 0").rowcount
        else:
            n = _conn.execute("UPDATE reminders SET done = 1 WHERE id = ?",
                              (rid,)).rowcount
        _conn.commit()
    return int(n)


def say_when(due_at: str, now: Optional[dt.datetime] = None) -> str:
    """'in about two hours', 'tomorrow at 9am' — how a person says a time."""
    try:
        due = dt.datetime.fromisoformat(due_at)
    except Exception:
        return due_at
    now = now or dt.datetime.now()
    delta = (due - now).total_seconds()
    if delta < 0:
        return "now"
    if delta < 5400:
        mins = max(1, round(delta / 60))
        return f"in {mins} minute{'s' if mins != 1 else ''}"
    if delta < 86400 and due.date() == now.date():
        return f"at {due.strftime('%-I:%M %p').lower()}"
    if due.date() == (now + dt.timedelta(days=1)).date():
        return f"tomorrow at {due.strftime('%-I:%M %p').lower()}"
    if delta < 604800:
        return f"{due.strftime('%A')} at {due.strftime('%-I:%M %p').lower()}"
    return due.strftime("%-d %B at %-I:%M %p").lower()

# --------------------------------------------------------------------------- #
# Document library
#
# A document attached to one turn is read once and then gone, which is not how
# people use documents. You upload a lab report, a lease, a syllabus, a manual
# — and then ask about it for weeks. The library keeps an uploaded file,
# chunks it, embeds the chunks, and retrieves only the passages that bear on
# the current question, cited back to the file and page they came from.
# --------------------------------------------------------------------------- #

CHUNK_CHARS = 900           # roughly a long paragraph: one idea per chunk
CHUNK_OVERLAP = 140         # so a sentence spanning a boundary is not lost
LIB_TOP_K = 4               # passages injected per question
# Two thresholds, not one. Measured against a lab report: on-topic questions
# scored 0.62-0.64 and "what should I cook for dinner" still scored 0.48 —
# so a single low floor injects the report into unrelated turns. The gate
# decides whether the question is about the documents at all; the floor then
# decides how many passages come along.
LIB_GATE = 0.56
LIB_FLOOR = 0.46
LIB_MAX_CHUNKS = 400        # per document, so one huge upload cannot swamp storage


def chunk_text(text: str, size: int = CHUNK_CHARS,
               overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Split on paragraph then sentence boundaries, never mid-word.

    Fixed-width slicing cuts sentences in half and the retrieved passage then
    reads as nonsense, so boundaries are preferred wherever one is close to
    the target size."""
    body = re.sub(r"[ \t]+", " ", (text or "").strip())
    if not body:
        return []
    out: List[str] = []
    i = 0
    n = len(body)
    while i < n and len(out) < LIB_MAX_CHUNKS:
        end = min(n, i + size)
        if end < n:
            window = body[i:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("? "),
                      window.rfind("! "), window.rfind("\n"))
            if cut > size * 0.45:
                end = i + cut + 1
            else:
                sp = window.rfind(" ")
                if sp > size * 0.6:
                    end = i + sp
        piece = body[i:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        i = max(end - overlap, i + 1)
    return out


def library_add(name: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    """Store a processed document and embed its chunks."""
    text = (doc.get("text") or "").strip()
    if not text:
        raise HTTPException(
            status_code=400,
            detail=f"'{name}' has no readable text to keep. Images can be asked "
                   "about directly, but only text can go in the library.")
    chunks = chunk_text(text)
    if not chunks:
        raise HTTPException(status_code=400, detail=f"'{name}' produced no passages.")

    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO documents (name, kind, pages, chars, chunks) "
            "VALUES (?, ?, ?, ?, ?)",
            (name[:200], doc.get("kind") or "text", int(doc.get("pages") or 0),
             len(text), len(chunks)))
        doc_id = int(cur.lastrowid)
        _conn.commit()

    # Embedding is the slow part; it is batched and a failure is tolerated —
    # the passages are still stored and still searchable lexically.
    vectors = embed_texts(chunks)
    with _db_lock:
        _conn.executemany(
            "INSERT INTO doc_chunks (doc_id, ord, text, chars, embedding) "
            "VALUES (?, ?, ?, ?, ?)",
            [(doc_id, i, c, len(c), pack_vec(v))
             for i, (c, v) in enumerate(zip(chunks, vectors))])
        _conn.commit()

    embedded = sum(1 for v in vectors if v)
    return {"id": doc_id, "name": name[:200], "kind": doc.get("kind") or "text",
            "pages": int(doc.get("pages") or 0), "chars": len(text),
            "chunks": len(chunks), "embedded": embedded}


def library_list() -> List[Dict[str, Any]]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT d.id, d.name, d.kind, d.pages, d.chars, d.chunks, d.created_at, "
            "(SELECT COUNT(*) FROM doc_chunks c WHERE c.doc_id = d.id "
            " AND c.embedding IS NOT NULL) AS embedded "
            "FROM documents d ORDER BY d.id DESC").fetchall()
    return [dict(r) for r in rows]


def library_remove(doc_id: Optional[int] = None) -> int:
    with _db_lock:
        if doc_id is None:
            n = _conn.execute("SELECT COUNT(*) c FROM documents").fetchone()["c"]
            _conn.execute("DELETE FROM doc_chunks")
            _conn.execute("DELETE FROM documents")
        else:
            n = _conn.execute("DELETE FROM documents WHERE id = ?",
                              (doc_id,)).rowcount
            _conn.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
        _conn.commit()
    return int(n)


def library_search(question: str, top_k: int = LIB_TOP_K,
                   doc_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The passages that actually bear on this question.

    Semantic first, with a lexical fallback for the case the embedding model is
    unavailable or the wording is too literal for cosine to separate."""
    query = (question or "").strip()
    if not query:
        return []
    with _db_lock:
        if doc_id is None:
            rows = _conn.execute(
                "SELECT c.id, c.doc_id, c.ord, c.text, c.embedding, d.name, d.kind, "
                "d.chunks FROM doc_chunks c JOIN documents d ON d.id = c.doc_id"
            ).fetchall()
        else:
            rows = _conn.execute(
                "SELECT c.id, c.doc_id, c.ord, c.text, c.embedding, d.name, d.kind, "
                "d.chunks FROM doc_chunks c JOIN documents d ON d.id = c.doc_id "
                "WHERE c.doc_id = ?", (doc_id,)).fetchall()
    if not rows:
        return []

    qvec = (embed_texts([query]) or [None])[0]
    scored: List[Tuple[float, sqlite3.Row]] = []
    for row in rows:
        if qvec:
            score = cosine(qvec, unpack_vec(row["embedding"]))
        else:
            score = lexical_score(query, row["text"])
        scored.append((score, row))
    scored.sort(key=lambda pair: -pair[0])

    # Is this question about the documents at all? If the best passage is only
    # loosely related, inject nothing — a stray lab report in an unrelated turn
    # is worse than no retrieval.
    if not scored or (scored[0][0] < LIB_GATE and doc_id is None):
        return []

    picked: List[Dict[str, Any]] = []
    for score, row in scored:
        if score < LIB_FLOOR:
            break
        if len(picked) >= top_k:
            break
        total = row["chunks"] or 1
        where = f"part {row['ord'] + 1} of {total}"
        picked.append({
            "title": f"{row['name']} — {where}",
            "url": f"doc://{row['doc_id']}#{row['ord']}",
            "snippet": row["text"],
            "via": "library",
            "score": round(float(score), 3),
            "doc_id": row["doc_id"], "doc_name": row["name"], "ord": row["ord"],
        })
    return picked


def ordered_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The one canonical order: documents first, then the web. Both the prompt
    numbering and the citation chips read from this, so chip [2] is always the
    same source the model called [2]."""
    return ([x for x in (sources or []) if x.get("via") == "library"]
            + [x for x in (sources or []) if x.get("via") != "library"])


def library_block(passages: List[Dict[str, Any]], start: int = 1) -> str:
    """Grounding text for retrieved passages, numbered so they can be cited."""
    if not passages:
        return ""
    parts = [
        "FROM THE USER'S OWN DOCUMENTS. These passages were retrieved from "
        "files this person uploaded, because they look relevant to what was "
        "just asked. Answer from them where they apply, and say which file "
        "the answer came from in WORDS — 'your lab report says', 'the lease "
        "says in section four' — never with bracket numbers like [1], because "
        "every word here is spoken aloud and '[1]' is read as 'one'. "
        "These are extracts, not whole files: if the answer is plainly in a "
        "part you were not given, say which document seems to hold it rather "
        "than guessing. Never contradict a document to agree with your own "
        "memory — if they conflict, the document is what this person actually "
        "has, and you say so.",
    ]
    for i, p in enumerate(passages, start):
        parts.append(f"[{i}] {p['title']}\n{p['snippet'].strip()}")
    return "\n\n".join(parts)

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


def wants_web(text: str) -> bool:
    """Whether this turn should be grounded. Deliberately conservative: a
    needless search costs a second of silence in a spoken conversation, and
    most questions genuinely do not need one."""
    raw = text or ""
    if URL_IN_TEXT.search(raw) or ASK_SEARCH.search(raw):
        return True
    return bool(RECENCY.search(raw))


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

# --------------------------------------------------------------------------- #
# References — pictures and links beside an answer
#
# A paragraph about Hanuman is easier to take in next to a picture of Hanuman
# and a link to read more. Everything here is keyless and open: Wikipedia for
# the article, its hero image and related pages; Wikimedia Commons for
# licensed photographs of the subject; Openverse as a further source of
# Creative Commons images. Only the query leaves the machine.
# --------------------------------------------------------------------------- #

REF_IMAGES = 6
REF_TIMEOUT = 4.0           # per source; a slow image host must not hold the strip
_ref_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _ref_http() -> Any:
    import httpx
    return httpx.Client(headers={"User-Agent": WEB_UA}, timeout=REF_TIMEOUT,
                        follow_redirects=True)
_last_topic: Dict[str, str] = {}      # session -> subject of the last references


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
    hit = _ref_cache.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]

    try:
        with _http() as http:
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

# --------------------------------------------------------------------------- #
# Multi-provider model layer
#
# Aurora runs on free tiers only. No single free tier is both fast enough for
# voice and generous enough for daily use, so the app pools three of them and
# fails over between them silently. Keys are optional: a provider whose key is
# absent is simply skipped, so the app still runs on Gemini alone.
# --------------------------------------------------------------------------- #

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "env": "GEMINI_API_KEY",
        "base_url": None,
        "label": "Google AI Studio",
        "keys_url": "https://aistudio.google.com/apikey",
    },
    "groq": {
        "env": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
        "label": "Groq",
        "keys_url": "https://console.groq.com/keys",
    },
    "openrouter": {
        "env": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
        "label": "OpenRouter",
        "keys_url": "https://openrouter.ai/keys",
    },
}

# Free models, verified against each provider's live catalogue.
# rank: lower is faster. Groq's free tier is the fastest inference available
# anywhere at $0 (1,000 requests/day per model) but every free chat model there
# is text-only, so vision always lands on OpenRouter or Gemini.
CATALOG: Dict[str, Dict[str, Any]] = {
    # Ranks are measured first-token latency on this project's own key, not
    # guesses from parameter counts. Groq is where the speed is; every free
    # chat model there is text-only, so camera turns route to Gemini.
    "groq:qwen/qwen3.8-27b":                            {"vision": False, "json": True, "rank": 0},   # 434ms
    "groq:openai/gpt-oss-20b":                          {"vision": False, "json": True, "rank": 1},   # 598ms
    "groq:openai/gpt-oss-120b":                         {"vision": False, "json": True, "rank": 3},   # 1443ms, strongest
    # Ranked past GEMINI_RANK: reliable but slow (1.7-2.2s text, 4.1s vision),
    # so it sits behind Gemini and serves as the deep-context tier.
    "openrouter:dots-studio/dots-3-note-preview:free":  {"vision": True,  "json": True, "rank": 20},
}

# Catalog entries ranked above this come before Gemini in a chain; entries
# ranked below it come after.
GEMINI_RANK = 10

# Measured and rejected — kept here so they are not re-added by mistake:
#   thinkingmachines/inkling(-small):free  403, "only available on agentic harnesses"
#   google/gemma-4-26b-a4b-it:free         429 on every attempt (shared Google pool);
#   google/gemma-4-31b-it:free             a direct Gemini key is strictly better
#   nvidia/nemotron-3-super-120b-a12b:free 9.1s then upstream errors
#   qwen/qwen3.6-27b (Groq)                fastest raw (244ms) but streams its
#     scratchpad as ordinary content and emits the opening <think> only some of
#     the time, so no filter can reliably catch it before Aurora speaks it
#     aloud. qwen3.8-27b is clean at 434ms.

# Each expert leads with the model that suits its personality; the rest of the
# chain is filled in by capability and speed.
EXPERT_MODELS: Dict[str, List[str]] = {
    "allrounder": ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "health":     ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b"],
    "fitness":    ["groq:openai/gpt-oss-20b", "groq:qwen/qwen3.8-27b"],
    "mindful":    ["groq:qwen/qwen3.8-27b", "groq:openai/gpt-oss-20b"],
    "teacher":    ["groq:openai/gpt-oss-120b",
                   "openrouter:dots-studio/dots-3-note-preview:free"],
}


def split_ref(ref: str) -> Tuple[str, str]:
    """'groq:openai/gpt-oss-120b' -> ('groq', 'openai/gpt-oss-120b').
    OpenRouter ids contain their own colon ( ':free' ), so only the first
    segment is treated as a provider, and only when it names a known one.
    A bare id is a Gemini id, which keeps every stored model name working."""
    head, sep, rest = ref.partition(":")
    if sep and head in PROVIDERS:
        return head, rest
    return "gemini", ref


def provider_ready(provider: str) -> bool:
    spec = PROVIDERS.get(provider)
    return bool(spec and os.getenv(spec["env"], "").strip())


def ready_providers() -> List[str]:
    return [p for p in PROVIDERS if provider_ready(p)]


_oa_clients: Dict[str, Any] = {}


def oa_client(provider: str) -> Any:
    """OpenAI-compatible client for Groq / OpenRouter. Retries are disabled
    because the model chain is the retry strategy — waiting inside the SDK
    would add latency to a turn another provider could already be answering."""
    cached = _oa_clients.get(provider)
    if cached is not None:
        return cached
    from openai import OpenAI

    spec = PROVIDERS[provider]
    key = os.getenv(spec["env"], "").strip()
    if not key:
        raise RuntimeError(f"{spec['env']} is not set")
    import httpx

    # A stalled provider must not hold a spoken turn hostage. The SDK default
    # (10 minutes) and even a flat 60s are both far past the point where failing
    # over to the next model would already have answered — one request was
    # observed hanging ~60s before returning. Connect and first-read are the
    # two that matter for time-to-first-token.
    kwargs: Dict[str, Any] = {
        "api_key": key,
        "timeout": httpx.Timeout(connect=3.0, read=12.0, write=10.0, pool=3.0),
        "max_retries": 0,
    }
    if spec["base_url"]:
        kwargs["base_url"] = spec["base_url"]
    if provider == "openrouter":
        kwargs["default_headers"] = {
            "HTTP-Referer": "http://127.0.0.1:8000", "X-Title": "Aurora"}
    client = OpenAI(**kwargs)
    _oa_clients[provider] = client
    return client


def to_openai_messages(contents: Any,
                       system_instruction: Optional[str] = None) -> List[Dict[str, Any]]:
    """Translate google-genai Content objects into OpenAI chat messages so the
    same conversation can be replayed against any provider."""
    msgs: List[Dict[str, Any]] = []
    if system_instruction:
        msgs.append({"role": "system", "content": system_instruction})
    if isinstance(contents, str):
        msgs.append({"role": "user", "content": contents})
        return msgs
    items = contents if isinstance(contents, (list, tuple)) else [contents]
    for item in items:
        if isinstance(item, str):
            msgs.append({"role": "user", "content": item})
            continue
        role = "assistant" if getattr(item, "role", "user") == "model" else "user"
        blocks: List[Dict[str, Any]] = []
        for part in (getattr(item, "parts", None) or []):
            txt = getattr(part, "text", None)
            if txt:
                blocks.append({"type": "text", "text": txt})
                continue
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None) if inline is not None else None
            if not data:
                continue
            mime = getattr(inline, "mime_type", "") or "image/jpeg"
            if not mime.startswith("image/"):
                # PDFs and .docx are handed to these providers as extracted
                # text; only Gemini reads the raw bytes, and native_doc keeps
                # those turns on Gemini.
                continue
            b64 = base64.b64encode(data).decode("ascii")
            blocks.append({"type": "image_url",
                           "image_url": {"url": f"data:{mime};base64,{b64}"}})
        if not blocks:
            continue
        if len(blocks) == 1 and blocks[0]["type"] == "text":
            msgs.append({"role": role, "content": blocks[0]["text"]})
        else:
            msgs.append({"role": role, "content": blocks})
    return msgs


def _oa_usage(raw: Any) -> Dict[str, int]:
    if raw is None:
        return {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    prompt = int(getattr(raw, "prompt_tokens", 0) or 0)
    output = int(getattr(raw, "completion_tokens", 0) or 0)
    return {"prompt_tokens": prompt, "output_tokens": output,
            "total_tokens": int(getattr(raw, "total_tokens", 0) or (prompt + output))}


THINK_OPEN, THINK_CLOSE = "<think>", "</think>"
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


def strip_reasoning(pieces):
    """Suppress <think>…</think> spans in a token stream.

    Some reasoning models (Groq's qwen3.6 among them) emit their scratchpad as
    ordinary content. Aurora speaks every token aloud, so leaking it would have
    the assistant read its own reasoning out loud. Tags can straddle chunk
    boundaries, so the tail of each chunk is held back until it cannot be the
    start of a tag."""
    hold = ""
    thinking = False
    keep = max(len(THINK_OPEN), len(THINK_CLOSE)) - 1
    for piece, usage in pieces:
        if piece is None:
            yield None, usage
            continue
        hold += piece
        out = []
        while hold:
            if thinking:
                end = hold.find(THINK_CLOSE)
                if end < 0:
                    # Keep only enough to recognise a split closing tag.
                    hold = hold[-keep:] if len(hold) > keep else hold
                    break
                hold = hold[end + len(THINK_CLOSE):].lstrip()
                thinking = False
                continue
            stray = hold.find(THINK_CLOSE)
            opened = hold.find(THINK_OPEN)
            if stray >= 0 and (opened < 0 or opened > stray):
                # A close with no open: the model began reasoning without the
                # opening tag, so everything up to here was scratchpad.
                hold = hold[stray + len(THINK_CLOSE):].lstrip()
                out.clear()
                continue
            start = opened
            if start < 0:
                if len(hold) > keep:
                    out.append(hold[:-keep])
                    hold = hold[-keep:]
                break
            out.append(hold[:start])
            hold = hold[start + len(THINK_OPEN):]
            thinking = True
        text = "".join(out)
        if text:
            yield text, usage
        elif usage:
            yield None, usage
    if hold and not thinking:
        yield hold, None


def run_model(ref: str, contents: Any, system_instruction: Optional[str] = None,
              temperature: float = 0.8,
              json_mode: bool = False) -> Tuple[str, Dict[str, int]]:
    """One buffered call against any provider."""
    provider, mid = split_ref(ref)
    if provider == "gemini":
        types = _types()
        client = get_client()
        cfg: Dict[str, Any] = {
            "temperature": temperature,
            "system_instruction": system_instruction,
            "automatic_function_calling":
                types.AutomaticFunctionCallingConfig(disable=True),
        }
        if json_mode:
            cfg["response_mime_type"] = "application/json"
        resp = client.models.generate_content(
            model=mid, contents=contents,
            config=types.GenerateContentConfig(**cfg))
        return response_text(resp), usage_of(resp)

    client = oa_client(provider)
    kwargs: Dict[str, Any] = {
        "model": mid,
        "messages": to_openai_messages(contents, system_instruction),
        "temperature": temperature,
    }
    if json_mode and CATALOG.get(ref, {}).get("json", True):
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    choices = getattr(resp, "choices", None) or []
    text = (getattr(choices[0].message, "content", "") or "") if choices else ""
    return _THINK_RE.sub("", text).strip(), _oa_usage(getattr(resp, "usage", None))


def stream_model(ref: str, contents: Any, system_instruction: Optional[str] = None,
                 temperature: float = 0.8):
    """Token stream from any provider, yielding (piece, usage_or_None)."""
    provider, mid = split_ref(ref)
    if provider == "gemini":
        types = _types()
        client = get_client()
        config = types.GenerateContentConfig(
            temperature=temperature,
            system_instruction=system_instruction,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        for chunk in client.models.generate_content_stream(
                model=mid, contents=contents, config=config):
            usage = usage_of(chunk)
            yield getattr(chunk, "text", None), (usage if usage["total_tokens"] else None)
        return

    client = oa_client(provider)
    messages = to_openai_messages(contents, system_instruction)

    def open_stream(with_usage: bool) -> Any:
        kwargs: Dict[str, Any] = {"model": mid, "messages": messages,
                                  "temperature": temperature, "stream": True}
        if with_usage:
            kwargs["stream_options"] = {"include_usage": True}
        return client.chat.completions.create(**kwargs)

    try:
        stream = open_stream(True)
    except Exception:
        # Not every OpenAI-compatible provider accepts stream_options.
        stream = open_stream(False)

    def raw():
      for chunk in stream:
        # OpenRouter reports a rate limit hit after the stream has opened as a
        # chunk rather than an HTTP status, since the status was already sent.
        err = getattr(chunk, "error", None)
        if err:
            raise RuntimeError(f"429 mid-stream: {err}")
        choices = getattr(chunk, "choices", None) or []
        if choices:
            if getattr(choices[0], "finish_reason", None) == "error":
                raise RuntimeError("429 mid-stream: upstream provider error")
            piece = getattr(getattr(choices[0], "delta", None), "content", None)
            if piece:
                yield piece, None
        used = getattr(chunk, "usage", None)
        if used is not None:
            usage = _oa_usage(used)
            if usage["total_tokens"]:
                yield None, usage

    yield from strip_reasoning(raw())


# --------------------------------------------------------------------------- #
# Vision engine
#
# Ordinary chat picks models by speed, which for images meant every request
# landed on a "-lite" model — the weakest tier at fine-grained localisation.
# That is why "find the mouse hidden among the cats" came back with the wrong
# position. Deliberate image work ranks by capability instead, and small-object
# searches get a second pass over tiles so the target is not a handful of
# pixels by the time the model sees it.
# --------------------------------------------------------------------------- #

VISION_MODES = ("describe", "locate", "read", "analyze", "detect")

# Ordering is from measurement, not assumption. I expected the Pro tier to win
# and "-lite" to be the weak link; on a ground-truth localisation test the
# opposite held — flash-lite returned the tightest box, while every Pro model
# answered 429 because the free tier's Pro quota is tiny. What actually fixed
# bad positions was the structured prompt below (systematic sweep, normalised
# box, honest miss) rather than a bigger model, so the chain is ordered by what
# is reliably available and the accuracy comes from the prompt and the tiles.
def vision_rank(mid: str) -> int:
    n = mid.lower()
    score = 0
    if "flash" in n:    score -= 20
    if "lite" in n:     score -= 8      # measured tightest, and always available
    if "pro" in n:      score += 40     # free-tier Pro quota is exhausted daily
    if "preview" in n:  score += 6
    if n.endswith("-latest"): score -= 4
    return score


def vision_models(preferred: Optional[str] = None) -> List[str]:
    """Vision chain ordered by capability rather than latency."""
    chain: List[str] = []

    def add(ref: Optional[str]) -> None:
        if not ref or ref in chain or ref in _dead_models or is_exhausted(ref):
            return
        provider, _ = split_ref(ref)
        if not provider_ready(provider):
            return
        caps = CATALOG.get(ref)
        if caps is not None and not caps["vision"]:
            return
        chain.append(ref)

    add(preferred)
    try:
        gemini = [m["id"] for m in list_models()]
    except Exception:
        gemini = []
    for ref in sorted(gemini, key=lambda m: (vision_rank(m), m)):
        add(ref)
    for ref in sorted(CATALOG, key=lambda r: CATALOG[r]["rank"]):
        add(ref)
    return chain[:5]


DESCRIBE_PROMPT = (
    "Describe this image the way a careful photographer would read it. Work "
    "through it in order: first what kind of scene it is as a whole, then the "
    "main subject and where it sits in the frame, then every distinct object "
    "or person you can actually make out and roughly where each one is, then "
    "colours, lighting and mood, then any text that appears. Be specific about "
    "counts — say how many of a thing there are when you can count them. If "
    "part of the image is blurred, cropped or too dark to read, say so plainly "
    "rather than guessing. Never invent anything that is not visible."
)

READ_PROMPT = (
    "Read every piece of text visible in this image, in reading order. "
    "Reproduce it exactly, including numbers, units and punctuation. If some "
    "text is too small, blurred or cut off to read with confidence, say which "
    "part and do not guess at it. If there is no text at all, say so."
)

LOCATE_PROMPT = (
    "Find this in the image: {target}\n\n"
    "Search the image systematically rather than reporting a first impression "
    "— sweep it left to right, top to bottom, and check partly hidden, "
    "overlapping and out-of-focus regions, because the thing you are looking "
    "for may be small, camouflaged, or behind something else.\n\n"
    "Answer with JSON only, no prose, in exactly this shape:\n"
    '{{"found": true or false, "confidence": 0.0 to 1.0, '
    '"box": [x0, y0, x1, y1], "where": "short plain-English position", '
    '"what": "what you actually see there", "count": how many you found}}\n\n'
    "The box is the tight bounding box around it, as fractions of the image "
    "width and height from the top-left corner, so [0, 0, 1, 1] would be the "
    "whole image and [0.5, 0, 1, 0.5] the top-right quarter. Be tight: the box "
    "should contain the thing and very little else. 'where' is how a person "
    "would say it out loud, like 'lower left, behind the ginger cat's tail'. "
    "If you genuinely cannot find it, return found false with confidence 0 and "
    "say so in 'what' — a wrong location is far worse than an honest miss."
)


DETECT_PROMPT = (
    "Inventory this image. List every distinct kind of thing you can actually "
    "make out, grouped by what it is rather than one entry per instance.\n\n"
    'Answer with JSON only: {"objects": [{"label": "what it is", '
    '"count": how many, "kind": "person|animal|plant|food|vehicle|furniture|'
    'device|clothing|text|building|nature|shape|other", '
    '"box": [x0, y0, x1, y1], "note": "anything worth saying about it"}]}\n\n'
    "The box is around one clear example of that thing, as fractions of the "
    "image width and height from the top-left. Sort the list by how prominent "
    "the thing is. Count honestly — say 'many' as the count only if they are "
    "genuinely too numerous to count. Do not list anything you cannot see."
)


def detect_objects(raw_image: bytes) -> Dict[str, Any]:
    """What is in this picture, classified and counted."""
    img = _img_open(raw_image)
    chain = vision_models()
    got = _ask_json(_img_bytes(img), DETECT_PROMPT, chain)
    items: List[Dict[str, Any]] = []
    for raw in ((got or {}).get("objects") or [])[:24]:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or "").strip()
        if not label:
            continue
        items.append({
            "label": label[:60],
            "count": raw.get("count"),
            "kind": str(raw.get("kind") or "other")[:20],
            "box": _norm_box(raw.get("box")),
            "note": str(raw.get("note") or "")[:140],
        })
    return {"objects": items, "model": (got or {}).get("_model")}


def _img_open(data: bytes) -> Any:
    from PIL import Image, ImageOps
    import io as _io

    img = Image.open(_io.BytesIO(data))
    img = ImageOps.exif_transpose(img)          # honour camera rotation
    return img.convert("RGB")


def _img_bytes(img: Any, quality: int = 92) -> bytes:
    import io as _io

    buf = _io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _tiles(img: Any, overlap: float = 0.25) -> List[Tuple[Tuple[float, float, float, float], Any]]:
    """Overlapping quadrants. A small object that occupied 30 pixels in the
    full frame occupies twice that inside a quadrant, which is the difference
    between the model seeing it and guessing."""
    w, h = img.size
    spans = [
        (0.0, 0.0, 0.5 + overlap / 2, 0.5 + overlap / 2),
        (0.5 - overlap / 2, 0.0, 1.0, 0.5 + overlap / 2),
        (0.0, 0.5 - overlap / 2, 0.5 + overlap / 2, 1.0),
        (0.5 - overlap / 2, 0.5 - overlap / 2, 1.0, 1.0),
        (0.25, 0.25, 0.75, 0.75),                       # centre, often the subject
    ]
    out = []
    for (a, b, cc, d) in spans:
        box = (int(a * w), int(b * h), int(cc * w), int(d * h))
        if box[2] - box[0] < 32 or box[3] - box[1] < 32:
            continue
        out.append(((a, b, cc, d), img.crop(box)))
    return out


GRID_PROMPT = (
    "The image has a labelled grid drawn over it. Which grid cells contain "
    "this: {target}\n\n"
    "Look at every cell in turn before answering. The thing may be small, "
    "drawn in the same style as everything around it, or tucked behind "
    "another object.\n\n"
    'Answer with JSON only: {{"cells": ["B3"], "confidence": 0.0 to 1.0, '
    '"what": "what makes you say those cells"}}\n\n'
    "List at most three cells, best first. If you truly cannot see it "
    "anywhere, return an empty list — a confident wrong cell is much worse "
    "than admitting it is not visible."
)

REFINE_PROMPT = (
    "This is a close crop of a larger picture. Find this in the crop: "
    "{target}\n\n"
    'Answer with JSON only: {{"found": true or false, "confidence": 0.0 to 1.0, '
    '"box": [x0, y0, x1, y1], "what": "what you actually see there"}}\n\n'
    "The box is as fractions of THIS CROP's width and height from its "
    "top-left. Be tight around the thing itself. If it is not in this crop, "
    "return found false — you are looking at one piece of a bigger image and "
    "it is entirely normal for it not to be here."
)

VERIFY_PROMPT = (
    "Look only at this small crop. Is this present in it: {target}\n\n"
    'Answer with JSON only: {{"present": true or false, '
    '"confidence": 0.0 to 1.0, "what": "what is actually in this crop"}}\n\n'
    "Describe what you genuinely see. If the crop shows something else — a "
    "similar-looking object, part of the background, a different animal — say "
    "so and answer present false. This is a check on an earlier guess, and "
    "catching a wrong guess here is exactly the point."
)

GRID_COLS, GRID_ROWS = 4, 4


def _grid_overlay(img: Any) -> bytes:
    """The same image with a labelled grid burnt in. Cell letters are far more
    reliable than free-form coordinates: the model only has to read a label it
    can see rather than estimate a fraction it cannot."""
    from PIL import Image, ImageDraw

    over = img.copy()
    draw = ImageDraw.Draw(over, "RGBA")
    w, h = over.size
    cw, ch = w / GRID_COLS, h / GRID_ROWS
    line = max(2, int(min(w, h) * 0.0035))
    for c in range(1, GRID_COLS):
        draw.line([(c * cw, 0), (c * cw, h)], fill=(255, 40, 120, 200), width=line)
    for r in range(1, GRID_ROWS):
        draw.line([(0, r * ch), (w, r * ch)], fill=(255, 40, 120, 200), width=line)
    pad = max(3, int(min(w, h) * 0.006))
    box = max(16, int(min(w, h) * 0.052))
    for r in range(GRID_ROWS):
        for c in range(GRID_COLS):
            x, y = c * cw + pad, r * ch + pad
            draw.rectangle([x, y, x + box * 1.35, y + box], fill=(255, 40, 120, 225))
            draw.text((x + box * 0.30, y + box * 0.22),
                      f"{chr(65 + c)}{r + 1}", fill=(255, 255, 255, 255))
    return _img_bytes(over, 92)


def _cell_box(label: str) -> Optional[Tuple[float, float, float, float]]:
    m = re.fullmatch(r"([A-Za-z])\s*([0-9]+)", (label or "").strip())
    if not m:
        return None
    c = ord(m.group(1).upper()) - 65
    r = int(m.group(2)) - 1
    if not (0 <= c < GRID_COLS and 0 <= r < GRID_ROWS):
        return None
    return (c / GRID_COLS, r / GRID_ROWS, (c + 1) / GRID_COLS, (r + 1) / GRID_ROWS)


def _crop_norm(img: Any, box: Sequence[float], pad: float = 0.0,
               min_side: int = 640) -> Tuple[Any, Tuple[float, float, float, float]]:
    """Crop a normalised region, padded, and upscaled so a small target is not
    a dozen pixels by the time the model sees it."""
    w, h = img.size
    bw, bh = box[2] - box[0], box[3] - box[1]
    x0 = max(0.0, box[0] - bw * pad); y0 = max(0.0, box[1] - bh * pad)
    x1 = min(1.0, box[2] + bw * pad); y1 = min(1.0, box[3] + bh * pad)
    px = (int(x0 * w), int(y0 * h), max(int(x0 * w) + 8, int(x1 * w)),
          max(int(y0 * h) + 8, int(y1 * h)))
    crop = img.crop(px)
    if min(crop.size) < min_side:
        from PIL import Image
        k = min_side / max(1, min(crop.size))
        k = min(k, 4.0)
        crop = crop.resize((max(1, int(crop.width * k)), max(1, int(crop.height * k))),
                           Image.LANCZOS)
    return crop, (x0, y0, x1, y1)


def _ask_json(data: bytes, prompt: str, chain: List[str]) -> Optional[Dict[str, Any]]:
    types = _types()
    contents = [types.Content(role="user", parts=[
        types.Part.from_text(text=prompt),
        types.Part.from_bytes(data=data, mime_type="image/jpeg")])]
    for ref in [m for m in chain if m not in _dead_models and not is_exhausted(m)]:
        try:
            text, _ = run_model(ref, contents, temperature=0.05, json_mode=True)
            match = re.search(r"\{[\s\S]*\}", text or "")
            if not match:
                continue
            out = json.loads(match.group(0))
            if isinstance(out, dict):
                out["_model"] = ref
                return out
        except Exception as exc:
            friendly_error(exc, ref)
            continue
    return None


def _norm_box(raw: Any) -> Optional[List[float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        v = [max(0.0, min(1.0, float(x))) for x in raw]
    except Exception:
        return None
    return v if v[2] > v[0] and v[3] > v[1] else None


def _to_frame(inner: Sequence[float],
              outer: Sequence[float]) -> List[float]:
    """Map a box expressed inside a crop back into the whole frame."""
    ow, oh = outer[2] - outer[0], outer[3] - outer[1]
    return [outer[0] + inner[0] * ow, outer[1] + inner[1] * oh,
            outer[0] + inner[2] * ow, outer[1] + inner[3] * oh]


def verify_find(img: Any, box: Sequence[float], target: str,
                chain: List[str]) -> Tuple[bool, float, str]:
    """Crop the candidate and ask whether the target is really there.

    This is the step that matters. A vision model will return a box with
    confidence 1.0 for something that is not the target at all — the reported
    confidence is about its own fluency, not about being right. Cropping to the
    claim and asking again, with the model told explicitly that catching a bad
    guess is the point, is what turns a confident wrong answer into an honest
    miss."""
    crop, _ = _crop_norm(img, box, pad=0.55, min_side=560)
    got = _ask_json(_img_bytes(crop), VERIFY_PROMPT.format(target=target), chain)
    if not got:
        return False, 0.0, ""
    try:
        conf = max(0.0, min(1.0, float(got.get("confidence") or 0)))
    except Exception:
        conf = 0.0
    return bool(got.get("present")), conf, str(got.get("what") or "")


def locate_in_image(raw_image: bytes, target: str) -> Dict[str, Any]:
    """Grid sweep, then refine inside the winning cells, then verify.

    The earlier one-shot version asked for coordinates straight from the full
    frame. That works on a sparse picture and fails on a dense one, and worse,
    it fails *confidently* — pointing at a ball of yarn and reporting 1.0. The
    grid pass narrows the search to a region the model can actually name, the
    refine pass looks at that region enlarged, and the verify pass throws the
    answer away if the crop does not really contain the thing."""
    img = _img_open(raw_image)
    chain = vision_models()
    tried: List[str] = []
    candidates: List[Dict[str, Any]] = []

    def note(model: Optional[str]) -> None:
        if model and model not in tried:
            tried.append(model)

    # 1. Which cells? A label the model can read beats a fraction it must guess.
    grid = _ask_json(_grid_overlay(img), GRID_PROMPT.format(target=target), chain)
    note((grid or {}).get("_model"))
    cells = [c for c in ((grid or {}).get("cells") or []) if _cell_box(str(c))][:3]

    # 2. Refine inside each named cell, enlarged.
    for label in cells:
        cell = _cell_box(str(label))
        crop, outer = _crop_norm(img, cell, pad=0.18, min_side=760)
        got = _ask_json(_img_bytes(crop), REFINE_PROMPT.format(target=target), chain)
        note((got or {}).get("_model"))
        if not got or not got.get("found"):
            continue
        inner = _norm_box(got.get("box"))
        if not inner:
            continue
        try:
            conf = max(0.0, min(1.0, float(got.get("confidence") or 0)))
        except Exception:
            conf = 0.0
        candidates.append({"box": _to_frame(inner, outer), "confidence": conf,
                           "what": str(got.get("what") or ""), "via": f"cell {label}",
                           "model": got.get("_model")})

    # 3. A whole-frame answer as one more candidate, never as the only one.
    whole = _ask_json(_img_bytes(img), LOCATE_PROMPT.format(target=target), chain)
    note((whole or {}).get("_model"))
    if whole and whole.get("found"):
        wb = _norm_box(whole.get("box"))
        if wb:
            try:
                wc = max(0.0, min(1.0, float(whole.get("confidence") or 0)))
            except Exception:
                wc = 0.0
            candidates.append({"box": wb, "confidence": wc,
                               "what": str(whole.get("what") or ""),
                               "via": "full frame", "model": whole.get("_model")})

    # 4. Verify, best-first. The first candidate that survives a close look wins.
    candidates.sort(key=lambda c: -c["confidence"])
    for cand in candidates[:4]:
        ok, vconf, saw = verify_find(img, cand["box"], target, chain)
        if ok:
            return {"found": True,
                    "confidence": round(min(1.0, (cand["confidence"] + vconf) / 2), 2),
                    "box": cand["box"],
                    "where": describe_position(cand["box"]),
                    "what": saw or cand["what"],
                    "pass": cand["via"] + " + verified",
                    "verified": True,
                    "model": cand.get("model"), "models_tried": tried}
        cand["rejected"] = saw

    # Nothing survived. Say so rather than pointing somewhere wrong.
    near = candidates[0]["rejected"] if candidates and candidates[0].get("rejected") else ""
    return {"found": False, "confidence": 0.0, "box": None, "where": "",
            "what": (f"I could not find {target} — I checked "
                     f"{len(candidates)} likely spot{'s' if len(candidates) != 1 else ''}"
                     + (f" and the closest showed {near}." if near else ".")),
            "pass": "unverified", "verified": False, "models_tried": tried}


def describe_position(box: Sequence[float]) -> str:
    """Plain words for where a box sits, so the spoken answer cannot drift from
    the box that is actually drawn."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    col = "left" if cx < 0.36 else "right" if cx > 0.64 else "centre"
    row = "top" if cy < 0.36 else "bottom" if cy > 0.64 else "middle"
    if col == "centre" and row == "middle":
        return "right in the middle"
    if col == "centre":
        return f"{row} centre"
    if row == "middle":
        return f"middle {col}"
    return f"{row} {col}"


def speed_rank(mid: str) -> int:
    """Lower is faster. Model names are the only signal available without
    spending daily quota on benchmarks, and Google's naming is consistent
    enough to rank on reliably."""
    n = mid.lower()
    score = 0
    if "lite" in n:                    score -= 30
    if "flash" in n:                   score -= 20
    if "pro" in n:                     score += 25
    if n.endswith("-latest"):          score -= 6
    if "preview" in n:                 score += 10
    if "thinking" in n or "deep" in n: score += 60
    if "image" in n or "tts" in n:     score += 80
    return score


def candidate_models(preferred: Optional[str] = None,
                    expert: Optional[str] = None,
                    need_vision: bool = False,
                    need_json: bool = False,
                    native_doc: bool = False) -> List[str]:
    """Ordered failover chain across every provider whose key is present.

    The expert's own models lead, then the fastest free models that can do
    what this turn needs, then Gemini. Anything retired or known-exhausted
    today is dropped, so a chain never holds a model that just failed."""

    def usable(ref: str) -> bool:
        if ref in _dead_models or is_exhausted(ref):
            return False
        provider, _ = split_ref(ref)
        if not provider_ready(provider):
            return False
        if native_doc and provider != "gemini":
            # Only Gemini reads raw PDF/.docx bytes; the others would silently
            # lose the attachment.
            return False
        caps = CATALOG.get(ref)
        if caps is None:
            return True          # Gemini: vision and JSON on every chat model
        if need_vision and not caps["vision"]:
            return False
        if need_json and not caps["json"]:
            return False
        return True

    chain: List[str] = []

    def add(ref: Optional[str]) -> None:
        if ref and ref not in chain and usable(ref):
            chain.append(ref)

    add(preferred)
    # An expert's own models lead, but only the fast ones. A deep-tier model
    # listed for an expert still belongs behind Gemini — on a camera turn the
    # 4.4s model would otherwise beat the 2.1s one to the front of the chain.
    expert_refs = EXPERT_MODELS.get(expert or "", [])
    for ref in expert_refs:
        if CATALOG.get(ref, {}).get("rank", 0) < GEMINI_RANK:
            add(ref)
    ordered = sorted(CATALOG, key=lambda r: (CATALOG[r]["rank"], r))
    for ref in ordered:
        if CATALOG[ref]["rank"] < GEMINI_RANK:
            add(ref)
    try:
        gemini = [m["id"] for m in list_models()]
    except Exception:
        gemini = []
    for ref in sorted(gemini, key=lambda m: (speed_rank(m), m)):
        add(ref)
    for ref in expert_refs:
        add(ref)
    for ref in ordered:
        if CATALOG[ref]["rank"] >= GEMINI_RANK:
            add(ref)

    if not chain:
        chain = [preferred or DEFAULT_MODEL]
    return chain[:6]


def fastest_model() -> str:
    chain = candidate_models()
    return chain[0] if chain else DEFAULT_MODEL


# Anything transient or capacity-related. These should never surface to the
# user as an error when another model could answer instead.
RETRYABLE = ("429", "500", "502", "503", "504", "resource_exhausted",
             "unavailable", "internal", "deadline", "overloaded",
             "not_found", "404", "no longer available",
             # OpenAI-compatible providers phrase the same conditions in prose,
             # and the SDK raises on an error chunk before our own handler can
             # tag it — without these a 429 surfaces instead of failing over.
             "rate limit", "rate_limit", "quota", "capacity", "timed out",
             "timeout", "connection error", "temporarily", "try again",
             "overload", "too many requests", "service unavailable")


def is_retryable(exc: Exception) -> bool:
    raw = str(exc).lower()
    return any(tok in raw for tok in RETRYABLE)


def generate_json(prompt: str, system_instruction: str,
                  temperature: float = 0.15) -> Optional[str]:
    """Reflection and memory mining both need strict JSON, and both run off the
    critical path — so they get the JSON-capable chain rather than the fast one."""
    for candidate in candidate_models(need_json=True):
        try:
            text, _ = run_model(candidate, prompt,
                                system_instruction=system_instruction,
                                temperature=temperature, json_mode=True)
            if text:
                return text
        except Exception as exc:
            friendly_error(exc, candidate)
            if not is_retryable(exc):
                break
    return None


def resolve_model(requested: Optional[str], expert: Optional[str] = None) -> str:
    name = (requested or "").strip().replace("models/", "")
    if not name:
        # No explicit choice means "use whatever suits this expert best". A
        # global fastest-model default would silently override every expert's
        # own model, which is the whole point of having them.
        try:
            chain = candidate_models(expert=expert)
            return chain[0] if chain else DEFAULT_MODEL
        except Exception:
            return DEFAULT_MODEL
    # Provider refs carry a slash and a colon ('groq:openai/gpt-oss-120b',
    # 'openrouter:google/gemma-4-26b-a4b-it:free'); bare ids are Gemini.
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", name):
        raise HTTPException(status_code=400, detail="Invalid model identifier.")
    provider, _ = split_ref(name)
    if not provider_ready(provider):
        # The client asked for a provider whose key is absent: fall back to
        # whatever is actually configured rather than failing the turn.
        try:
            return fastest_model()
        except Exception:
            return DEFAULT_MODEL
    return name


def build_system_instruction(
    rules: List[sqlite3.Row], has_image: bool = False, has_doc: bool = False,
    expert: str = DEFAULT_EXPERT, memories: Optional[List[sqlite3.Row]] = None,
    sources: Optional[List[Dict[str, Any]]] = None,
    withdrawn: Optional[List[Dict[str, Any]]] = None,
) -> str:
    eid = expert_or_default(expert)
    ex = EXPERTS[eid]
    # Persona is who they are; the protocol is what they actually do. Without
    # the second, a specialist is only a tone of voice.
    parts: List[str] = [ex["persona"], PROTOCOLS[eid], CONSULT_FRAME]
    if memories:
        # Only what is relevant to this message, never the whole book.
        facts = " ".join(f"({i}) {m['text']}" for i, m in enumerate(memories, 1))
        parts.append(
            "What you already know about this person, remembered from earlier "
            f"conversations: {facts} "
            "These are notes from PREVIOUS conversations, not things said in "
            "this one. Let them quietly inform what you say. Never recite them "
            "back, never say you remembered, and never attribute one to the "
            "current conversation — phrases like 'you mentioned' or 'you said' "
            "belong only to what this person has actually told you in THIS "
            "conversation. "
            "They are background, never the subject. If this person has come "
            "to you about one thing, a remembered fact about something else "
            "does not become part of the plan — mention it only where it "
            "genuinely changes what you would advise for the problem in front "
            "of you. "
            "Above all, never treat a remembered difficulty as though it were "
            "happening right now. A note that someone was once in crisis, once "
            "unwell, or once struggling is history, not a live report: it must "
            "never by itself trigger an alarm, an escalation, or a claim about "
            "their present state. Act on what they tell you today.")
    if withdrawn:
        lines = "; ".join(
            f"you were told '{r['statement']}' and that no longer holds because "
            f"{r['because']}" for r in withdrawn)
        parts.append(
            "IMPORTANT — ADVICE ALREADY WITHDRAWN THIS TURN. Before your reply, "
            f"this person is being told, in these words: {lines}. Do not repeat "
            "that warning and do not contradict it. Carry on from the "
            "correction as settled fact — never re-recommend what has just "
            "been withdrawn.")
    if sources:
        # Live sources go in before the persona's own rules: what the web — or
        # the user's own file — actually says outranks anything recalled from
        # training. The two need different framing, so they are split.
        # Numbered off ONE ordered list, documents first. Two blocks each
        # numbering from [1] would give the model two different sources called
        # [1], and every citation after that is a coin toss.
        docs = [x for x in sources if x.get("via") == "library"]
        web = [x for x in sources if x.get("via") != "library"]
        if docs:
            parts.append(library_block(docs, start=1))
        if web:
            parts.append(sources_block(web, start=len(docs) + 1))
    if has_image:
        parts.append(VISION_GROUNDING)
    if has_doc:
        parts.append(DOC_GROUNDING)
    if rules:
        rendered = " ".join(f"({i}) {r['rule_text']}" for i, r in enumerate(rules, 1))
        parts.append(
            "You MUST strictly obey these personalized rules you have learned "
            f"across past sessions: {rendered}."
        )
    parts.append(
        "Speak naturally and conversationally, as if talking out loud — no "
        "markdown, no bullet lists, no emoji. Let the consultation stage set "
        "the length: brief while you are still gathering, as long as it needs "
        "to be when you are delivering an assessment or a plan."
    )
    if not rules:
        parts.append(
            "You have not learned any personalised rules yet; pay attention to the "
            "user's corrections so you can learn them."
        )
    return " ".join(parts)


def friendly_error(exc: Exception, model: str) -> str:
    raw = str(exc)
    if "ACCESS_TOKEN_TYPE_UNSUPPORTED" in raw:
        return (
            "Google rejected this credential's type. Check GEMINI_API_KEY in .env — "
            "and if an old key is exported in your shell it no longer wins, but "
            "clear it anyway with: unset GEMINI_API_KEY."
        )
    if "401" in raw or "UNAUTHENTICATED" in raw:
        return (
            "Google rejected the credential (401). Check GEMINI_API_KEY in .env, "
            "and run 'unset GEMINI_API_KEY' if an old key is exported in your shell."
        )
    if "403" in raw or "PERMISSION_DENIED" in raw:
        return (
            "The key is valid but not permitted to call this model (403). Enable "
            "the Generative Language API for its project, or pick another model."
        )
    if "PerDay" in raw or "GenerateRequestsPerDay" in raw:
        mark_exhausted(model)
        return (
            f"Daily free-tier quota for '{model}' is used up ({DAILY_QUOTA}/day). "
            "Pick a different model from the selector — the quota is per model."
        )
    if "RESOURCE_EXHAUSTED" in raw or "429" in raw:
        mark_exhausted(model)
        return "Rate limit reached (429). Wait a moment, or switch model."
    if "no longer available" in raw or "NOT_FOUND" in raw or "404" in raw:
        _dead_models.add(model)
        _model_cache_invalidate()
        detail = (
            raw.split("'message': '", 1)[-1].split("'", 1)[0]
            if "'message': '" in raw else raw[:180]
        )
        return f"Model '{model}' is unavailable: {detail} Pick another from the selector."
    if "UNAVAILABLE" in raw or "503" in raw:
        return "The model is temporarily overloaded (503). Try again in a moment."
    return f"Gemini call failed: {raw[:300]}"


def response_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if text:
        return text.strip()
    try:
        parts = response.candidates[0].content.parts
        joined = "".join(getattr(p, "text", "") or "" for p in parts).strip()
    except Exception:
        joined = ""
    return joined or "I could not generate a response for that."


def usage_of(response: Any) -> Dict[str, int]:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    prompt = getattr(meta, "prompt_token_count", 0) or 0
    output = getattr(meta, "candidates_token_count", 0) or 0
    total = getattr(meta, "total_token_count", 0) or (prompt + output)
    return {
        "prompt_tokens": int(prompt),
        "output_tokens": int(output),
        "total_tokens": int(total),
    }


def generate(
    contents: Any,
    model: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.8,
    expert: Optional[str] = None,
    need_vision: bool = False,
    native_doc: bool = False,
) -> Dict[str, Any]:
    started = time.perf_counter()
    chain = candidate_models(model, expert=expert, need_vision=need_vision,
                             native_doc=native_doc)
    text = None
    usage = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    used_model = chain[0]
    last_detail = None

    # Walk the chain on anything transient — quota, capacity, a retired id.
    # The user should never be shown an error we could have routed around.
    for candidate in chain:
        try:
            text, usage = run_model(candidate, contents,
                                    system_instruction=system_instruction,
                                    temperature=temperature)
            used_model = candidate
            break
        except Exception as exc:  # pragma: no cover - network / quota dependent
            last_detail = friendly_error(exc, candidate)   # also flags exhaustion
            if not is_retryable(exc):
                raise HTTPException(status_code=502, detail=last_detail) from exc

    if text is None:
        raise HTTPException(
            status_code=502,
            detail=last_detail or "Every model is busy right now — try again in a moment.",
        )

    out: Dict[str, Any] = {
        "text": text,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "model_used": used_model,
    }
    out.update(usage)
    return out


def decode_image(image_base64: str) -> bytes:
    payload = image_base64.strip()
    if payload.startswith("data:"):
        _, _, payload = payload.partition(",")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="image_base64 is not valid base64") from exc
    if len(raw) < 512:
        raise HTTPException(
            status_code=400,
            detail="The camera frame was empty or too small to read. Try again.",
        )
    return raw


# --------------------------------------------------------------------------- #
# Document ingestion
# --------------------------------------------------------------------------- #

def extract_pdf_text(data: bytes) -> Tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = len(reader.pages)
    chunks: List[str] = []
    for page in reader.pages:
        try:
            chunks.append(page.extract_text() or "")
        except Exception:
            chunks.append("")
        if sum(len(c) for c in chunks) > MAX_DOC_CHARS:
            break
    return "\n".join(chunks).strip(), pages


def extract_docx_text(data: bytes) -> str:
    import docx

    document = docx.Document(io.BytesIO(data))
    chunks = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                chunks.append(" | ".join(cells))
    return "\n".join(chunks).strip()


def process_document(filename: str, data: bytes) -> Dict[str, Any]:
    """Return a descriptor telling the caller how to feed this file to Gemini."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"'{filename}' is larger than {MAX_UPLOAD_BYTES // (1024*1024)}MB.",
        )
    if not data:
        raise HTTPException(status_code=400, detail=f"'{filename}' is empty.")

    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()

    if ext == "pdf":
        text, pages = extract_pdf_text(data)
        return {
            "kind": "pdf", "mime": "application/pdf", "inline": data,
            "text": text, "pages": pages, "chars": len(text),
            "summary": f"{pages} page{'s' if pages != 1 else ''}",
        }

    if ext in INLINE_IMAGE_TYPES:
        return {
            "kind": "image", "mime": INLINE_IMAGE_TYPES[ext], "inline": data,
            "text": "", "pages": 0, "chars": 0,
            "summary": f"{len(data) // 1024} KB image",
        }

    if ext == "docx":
        text = extract_docx_text(data)
        if not text:
            raise HTTPException(status_code=400, detail=f"No readable text in '{filename}'.")
        return {
            "kind": "docx", "mime": None, "inline": None,
            "text": text[:MAX_DOC_CHARS], "pages": 0, "chars": len(text),
            "summary": f"{len(text):,} characters",
        }

    if ext in TEXT_TYPES or not ext:
        text = data.decode("utf-8", errors="replace").strip()
        if not text:
            raise HTTPException(status_code=400, detail=f"No readable text in '{filename}'.")
        return {
            "kind": "text", "mime": None, "inline": None,
            "text": text[:MAX_DOC_CHARS], "pages": 0, "chars": len(text),
            "summary": f"{len(text):,} characters",
        }

    raise HTTPException(
        status_code=415,
        detail=f"'{filename}' is not a supported type. Use PDF, DOCX, an image, or text.",
    )


# --------------------------------------------------------------------------- #
# Neural text to speech
# --------------------------------------------------------------------------- #

SPEAKABLE = re.compile(r"[*_`#>\[\]()]|https?://\S+")

# Markdown that has to go before a reply is shown OR spoken. The models are
# told plainly not to emit it and mostly obey, but "mostly" is not a guarantee,
# and a lapse reaches the user as a literal "**" on screen and the spoken word
# "asterisk" in their ear. This is the guarantee.
_MD_FENCE   = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_MD_BULLET  = re.compile(r"(?m)^[ \t]*(?:[-*+\u2022\u2023\u25e6]|\d{1,2}[.)])[ \t]+")
_MD_HEADING = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*")
_MD_QUOTE   = re.compile(r"(?m)^[ \t]*>[ \t]?")
_MD_EMPH    = re.compile(r"\*\*|\*|`|~~")
# Tables: a separator row is noise; a cell row reads as its cells, in order.
_MD_TABLE_SEP = re.compile(r"(?m)^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$\n?")
_MD_TABLE_ROW = re.compile(r"(?m)^[ \t]*\|(.+)\|[ \t]*$")
# Underscores only count as emphasis at a word edge, or snake_case identifiers
# and lab names like HbA1c_fasting get silently welded together.
_MD_USCORE  = re.compile(r"(?<!\w)_{1,2}(?=\S)|(?<=\S)_{1,2}(?!\w)")
_MD_LINK    = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def spoken_text(text: str) -> str:
    """Reduce a reply to something a voice can read and a person can read back.

    Structure is flattened rather than deleted: a bullet becomes its own
    sentence, so a stripped plan still reads as prose instead of fragments
    jammed together."""
    if not text:
        return ""
    out = _MD_FENCE.sub(" ", text)
    out = _MD_LINK.sub(r"\1", out)
    out = _MD_HEADING.sub("", out)
    out = _MD_QUOTE.sub("", out)
    out = _MD_TABLE_SEP.sub("", out)
    out = _MD_TABLE_ROW.sub(lambda m: ", ".join(c.strip() for c in m.group(1).split("|") if c.strip()) + ".", out)
    lines = []
    for line in out.split("\n"):
        stripped = _MD_BULLET.sub("", line)
        was_item = stripped != line
        stripped = stripped.rstrip()
        if was_item and stripped and stripped[-1] not in ".!?:;,":
            stripped += "."
        lines.append(stripped)
    out = "\n".join(lines)
    out = _MD_EMPH.sub("", out)
    out = _MD_USCORE.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def speakable(text: str) -> str:
    cleaned = SPEAKABLE.sub(" ", spoken_text(text))
    return re.sub(r"\s+", " ", cleaned).strip()[:TTS_MAX_CHARS]


def tts_engine() -> str:
    return "openai" if os.getenv("OPENAI_API_KEY", "").strip() else "edge"


async def synth_edge(text: str, voice: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(
        text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH
    )
    chunks: List[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


async def synth_openai(text: str, voice: str) -> bytes:
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    result = await client.audio.speech.create(
        model="tts-1", voice=voice, input=text, response_format="mp3"
    )
    return await result.aread()


CONSOLIDATION_PROMPT = """You maintain the behavioural rulebook for {name}, a specialist in {title}.

CURRENT RULES (confidence, times reinforced / contradicted):
{rules}

NEW EVIDENCE since the last review:
{signals}

Rewrite the rulebook. Requirements:
- Merge rules that say the same thing; keep the clearer wording.
- Drop any rule the new evidence contradicts.
- Raise confidence for rules the evidence supports, lower it for rules it undermines.
- Add at most two genuinely new rules that the evidence justifies.
- Each rule is ONE imperative sentence about behaviour, never about a single fact.
- Never exceed {limit} rules. Fewer, sharper rules beat many vague ones.

Return only JSON: {{"rules": [{{"text": "...", "confidence": 0.0-1.0}}]}}"""


def consolidate_expert(expert: str) -> Dict[str, Any]:
    """Turn accumulated evidence into a merged, de-duplicated rulebook.

    Batched deliberately: one review per N signals rather than a model call per
    correction, which would exhaust the daily quota within a few turns."""
    expert = expert_or_default(expert)
    ex = EXPERTS[expert]
    signals = open_signals(expert)
    if not signals:
        return {"status": "nothing_to_learn", "rules": len(fetch_rules(expert))}

    rules = fetch_rules(expert)
    rules_txt = "\n".join(
        f"- [conf {float(r['confidence'] or .55):.2f}, +{r['hits']}/-{r['misses']}] {r['rule_text']}"
        for r in rules) or "- (none yet)"
    sig_txt = "\n".join(
        f"- {r['kind'].upper()}: user said {r['user_text'][:160]!r}"
        + (f" after the assistant replied {r['ai_text'][:160]!r}" if r["ai_text"] else "")
        for r in signals)

    prompt = CONSOLIDATION_PROMPT.format(
        name=ex["name"], title=ex["title"], rules=rules_txt,
        signals=sig_txt, limit=ACTIVE_RULE_LIMIT)

    text = generate_json(
        prompt,
        "You are a meticulous editor of behavioural rules for an AI "
        "assistant. Output JSON only, no prose.")

    if not text:
        return {"status": "unavailable", "rules": len(rules)}

    try:
        payload = json.loads(text[text.index("{"):text.rindex("}") + 1])
        new_rules = payload.get("rules") or []
    except Exception:
        return {"status": "unparsable", "rules": len(rules)}
    if not isinstance(new_rules, list) or not new_rules:
        return {"status": "empty", "rules": len(rules)}

    kept = replace_rules(expert, new_rules)
    consume_signals([r["id"] for r in signals])
    return {"status": "consolidated", "rules": kept,
            "from_signals": len(signals), "expert": expert}


MEMORY_PROMPT = """From this exchange, extract only durable facts about the user
that would still matter weeks from now — stable preferences, constraints,
circumstances, goals.

EXCHANGE:
{exchange}

Rules:
- A fact must be about the USER, not about the world.
- Skip anything transient ("wants a photon explained" is not durable).
- Skip anything already implied by: {known}
- At most 3. If nothing qualifies, return an empty list.
- Each item is one short third-person sentence, e.g. "Trains four times a week."

Return only JSON: {{"memories": [{{"text": "...", "kind": "fact|preference|context"}}]}}"""


def extract_memories(expert: str, exchange: List[Tuple[str, str]]) -> int:
    """Mine durable facts about the user from recent turns. Runs in the same
    background pass as rule consolidation, so it never delays a reply."""
    if not exchange:
        return 0
    with _db_lock:
        known_rows = _conn.execute(
            "SELECT text FROM memories WHERE expert = ? AND superseded_by IS NULL "
            "ORDER BY confidence DESC LIMIT 12", (expert,)).fetchall()
    known = "; ".join(r["text"] for r in known_rows) or "(nothing yet)"
    convo = "\n".join(f"{role.upper()}: {txt[:400]}" for role, txt in exchange[-6:])

    text = generate_json(
        MEMORY_PROMPT.format(exchange=convo, known=known),
        "You extract durable user facts. JSON only, no prose.",
        temperature=0.1)

    if not text:
        return 0
    try:
        payload = json.loads(text[text.index("{"):text.rindex("}") + 1])
        items = payload.get("memories") or []
    except Exception:
        return 0

    stored = 0
    for it in items[:3]:
        t = str(it.get("text", "")).strip()
        if t and remember(expert, str(it.get("kind", "fact")), t, source="extracted"):
            stored += 1
    return stored


def maybe_consolidate(expert: str) -> None:
    """Fire a review in the background once enough evidence has accumulated,
    so learning never adds latency to the reply the user is waiting for."""
    try:
        if len(open_signals(expert)) < CONSOLIDATE_AFTER:
            return
        def review():
            consolidate_expert(expert)
            decay_memories(expert)
        threading.Thread(target=review, daemon=True).start()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #

class TTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None


class FeedbackRequest(BaseModel):
    last_user_message: str
    last_ai_response: str
    user_correction: str
    expert: Optional[str] = None


class FeedbackResponse(BaseModel):
    status: str
    new_rule: str
    expert: Optional[str] = None


class RuleModel(BaseModel):
    id: int
    category: Optional[str] = None
    rule_text: str
    expert: Optional[str] = None
    confidence: Optional[float] = None
    hits: Optional[int] = None
    misses: Optional[int] = None
    uses: Optional[int] = None
    source: Optional[str] = None
    last_used: Optional[str] = None
    created_at: Optional[str] = None


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    def masked(env: str) -> str:
        val = os.getenv(env, "").strip()
        if not val:
            return "—"
        return (val[:6] + "…" + val[-4:]) if len(val) > 12 else "(short)"

    live = ready_providers()
    print(f"[aurora] model={DEFAULT_MODEL}  tts={tts_engine()}  db={DB_PATH}", flush=True)
    for pid, spec in PROVIDERS.items():
        mark = "on " if pid in live else "off"
        print(f"[aurora]   {mark} {spec['label']:<18} {spec['env']}={masked(spec['env'])}",
              flush=True)
    if len(live) < 2:
        missing = [PROVIDERS[p]["keys_url"] for p in PROVIDERS if p not in live]
        print("[aurora]   only one provider configured — add a free key to raise the "
              "daily ceiling: " + ", ".join(missing), flush=True)
    yield
    with _db_lock:
        _conn.close()


app = FastAPI(title="Aurora Multimodal Companion", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)



_mined_at: Dict[str, int] = {}
MINE_EVERY = 2          # exchanges between extraction passes


def mine_memories_async(session_id: str, expert: str) -> None:
    """Look for durable facts once a turn has completed. Fires at most once per
    few turns so extraction never dominates the request budget."""
    def run():
        try:
            rows = fetch_history(session_id, 8)
            if len(rows) < 2:
                return
            seen = len(rows)
            if seen - _mined_at.get(session_id, -99) < MINE_EVERY * 2:
                return
            _mined_at[session_id] = seen
            extract_memories(expert, [(r["role"], r["content"] or "") for r in rows])
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def learn_from_turn(session_id: str, expert: str, text: str,
                    rule_ids: List[int]) -> Optional[str]:
    """Read the user's reaction to the previous answer, adjust the rules that
    were active for it, and bank the evidence. Runs on every turn, costs nothing."""
    prev = fetch_history(session_id, 4)
    prev_user = next((r["content"] for r in reversed(prev) if r["role"] == "user"), "")
    prev_ai = next((r["content"] for r in reversed(prev) if r["role"] == "model"), "")
    if not prev_ai:
        mark_used(rule_ids)
        return None

    sig = detect_signal(text, prev_user, prev_ai)
    if not sig:
        mark_used(rule_ids)
        return None

    kind, weight = sig
    record_signal(session_id, expert, kind, weight, text, prev_ai)
    # Rules active on the previous turn are the ones being judged.
    reinforce(expert, rule_ids, positive=(kind == "positive"), weight=weight)
    mark_used(rule_ids)
    if kind != "positive":
        maybe_consolidate(expert)
    return kind


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "model": DEFAULT_MODEL,
        "model_label": pretty_model(DEFAULT_MODEL),
        "fastest": (lambda: fastest_model())() if os.getenv("GEMINI_API_KEY", "").strip() else DEFAULT_MODEL,
        "api_key_present": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "tts_engine": tts_engine(),
        "tts_voice": OPENAI_VOICE if tts_engine() == "openai" else EDGE_VOICE,
        "tts_voices": VOICE_CHOICES,
        "languages": LANGUAGES,
        "tts_rate": EDGE_RATE,
        "tts_pitch": EDGE_PITCH,
        "rules": len(fetch_rules()),
        "experts": experts()["experts"],
        "default_expert": DEFAULT_EXPERT,
        "quota": quota_snapshot(resolve_model(None, expert=DEFAULT_EXPERT)),
        "providers": [
            {"id": pid, "label": spec["label"], "ready": provider_ready(pid),
             "keys_url": spec["keys_url"], "env": spec["env"]}
            for pid, spec in PROVIDERS.items()
        ],
    }


@app.get("/api/models")
def models(refresh: bool = False) -> Dict[str, Any]:
    # Free models from every configured provider come first (they are the fast
    # ones), then Gemini. The selector resets state.model to anything not in
    # this list, so everything the router can pick has to be listed here.
    available: List[Dict[str, str]] = [
        {"id": ref, "label": pretty_model(ref)}
        for ref in sorted(CATALOG, key=lambda r: (CATALOG[r]["rank"], r))
        if provider_ready(split_ref(ref)[0]) and ref not in _dead_models
    ]
    if provider_ready("gemini"):
        try:
            available.extend(list_models(force=refresh))
        except Exception:
            if not available:
                raise
    try:
        fastest = fastest_model()
    except Exception:
        fastest = DEFAULT_MODEL
    return {
        "default": fastest,
        "fastest": fastest,
        "models": available,
        "count": len(available),
        "retired": sorted(_dead_models),
    }


def annotate_box(raw_image: bytes, box: List[float], label: str = "",
                 style: str = "spotlight") -> str:
    """Return the image as a data URL with the find marked on it."""
    from PIL import Image, ImageDraw, ImageFilter

    img = _img_open(raw_image)
    w, h = img.size
    x0, y0, x1, y1 = (int(box[0] * w), int(box[1] * h),
                      int(box[2] * w), int(box[3] * h))
    pad = max(4, int(min(w, h) * 0.012))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(w, x1 + pad), min(h, y1 + pad)

    if style == "spotlight":
        # Everything outside the find is dimmed and softened, so the eye goes
        # straight to it — clearer than a box on a busy photo.
        dim = img.filter(ImageFilter.GaussianBlur(max(2, min(w, h) // 260)))
        dim = Image.blend(dim, Image.new("RGB", img.size, (12, 12, 16)), 0.55)
        dim.paste(img.crop((x0, y0, x1, y1)), (x0, y0))
        img = dim

    draw = ImageDraw.Draw(img, "RGBA")
    line = max(3, int(min(w, h) * 0.006))
    for i, alpha in enumerate((70, 130, 255)):
        off = line * (2 - i)
        draw.rectangle([x0 - off, y0 - off, x1 + off, y1 + off],
                       outline=(64, 220, 180, alpha), width=line)
    if label:
        text = label[:48]
        bh = int(min(w, h) * 0.04)
        bw = int(len(text) * min(w, h) * 0.017) + 16
        # Keep the caption inside the frame — anchored at x0 it ran off the
        # right edge whenever the find sat near the border, which is exactly
        # where a hidden object tends to be.
        lx = min(max(0, x0), max(0, w - bw))
        ly = y0 - bh - 4
        if ly < 0:
            ly = min(h - bh, y1 + 4)        # no room above: caption below
        draw.rectangle([lx, ly, lx + bw, ly + bh], fill=(10, 12, 16, 205))
        draw.text((lx + 8, ly + bh // 5), text, fill=(150, 255, 225, 255))

    return "data:image/jpeg;base64," + base64.b64encode(_img_bytes(img, 90)).decode()


@app.post("/api/vision")
async def vision(request: Request) -> Dict[str, Any]:
    """Deliberate image work, separate from a conversational camera glance.

    mode 'locate' also returns a normalised box so the client can highlight the
    find; 'describe' and 'read' return prose."""
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        mode = str(form.get("mode") or "describe").lower()
        target = str(form.get("target") or "")
        upload = form.get("file")
        raw = await upload.read() if upload is not None and hasattr(upload, "read") else b""
        want_marked = str(form.get("annotate") or "1").lower() not in ("0", "false", "no")
    else:
        body = await request.json()
        mode = str(body.get("mode") or "describe").lower()
        target = str(body.get("target") or "")
        raw = decode_image(str(body.get("image_base64") or ""))
        want_marked = body.get("annotate", True) is not False

    if not raw:
        raise HTTPException(status_code=400, detail="Provide an image.")
    if mode not in VISION_MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {VISION_MODES}")

    started = time.perf_counter()

    if mode == "locate":
        if not target.strip():
            raise HTTPException(status_code=400, detail="locate needs a target to find.")
        result = locate_in_image(raw, target.strip())
        out: Dict[str, Any] = {
            "mode": "locate", "target": target.strip(),
            "found": bool(result.get("found")),
            "confidence": result.get("confidence", 0.0),
            "box": result.get("box"),
            "where": result.get("where") or "",
            "what": result.get("what") or "",
            "count": result.get("count"),
            "pass": result.get("pass"),
            "verified": bool(result.get("verified")),
            "model": result.get("model"),
        }
        if out["found"]:
            out["say"] = (f"Found it — {out['where']}." if out["where"]
                          else "Found it.")
            if want_marked and out["box"]:
                out["marked"] = annotate_box(raw, out["box"], target.strip()[:40])
        else:
            out["say"] = (result.get("what")
                          or f"I could not find {target.strip()} in this image.")
        out["latency_ms"] = int((time.perf_counter() - started) * 1000)
        bump_quota(out.get("model") or DEFAULT_MODEL, 0)
        return out

    if mode == "detect":
        found = detect_objects(raw)
        names = [f"{o['label']}{'' if o.get('count') in (None, 1) else f' x{o["count"]}'}"
                 for o in found["objects"][:8]]
        found["mode"] = "detect"
        found["say"] = ("I can see " + ", ".join(names) + "."
                        if names else "I could not make out anything definite in that image.")
        found["latency_ms"] = int((time.perf_counter() - started) * 1000)
        bump_quota(found.get("model") or DEFAULT_MODEL, 0)
        return found

    prompt = READ_PROMPT if mode == "read" else DESCRIBE_PROMPT
    if mode == "analyze" and target.strip():
        prompt = (DESCRIBE_PROMPT + " Then answer this specifically, using only "
                  f"what is visible: {target.strip()}")
    types = _types()
    contents = [types.Content(role="user", parts=[
        types.Part.from_text(text=prompt),
        types.Part.from_bytes(data=_img_bytes(_img_open(raw)), mime_type="image/jpeg"),
    ])]
    text, usage, used = "", {}, None
    last = None
    for ref in vision_models():
        try:
            text, usage = run_model(ref, contents, temperature=0.2)
            used = ref
            break
        except Exception as exc:
            last = friendly_error(exc, ref)
            continue
    if not text:
        raise HTTPException(status_code=502,
                            detail=last or "No vision model could read that image.")
    bump_quota(used or DEFAULT_MODEL, (usage or {}).get("total_tokens", 0))
    return {"mode": mode, "text": spoken_text(text), "say": spoken_text(text),
            "model": used, "latency_ms": int((time.perf_counter() - started) * 1000)}


@app.get("/api/view/youtube")
def view_youtube(q: str = "") -> Dict[str, Any]:
    """Next results for the panel's 'more videos' list. Keyless."""
    return {"query": q, "results": youtube_search(q, limit=8)}


@app.get("/api/view/check")
def view_check(url: str = "") -> Dict[str, Any]:
    return embed_check(url)


@app.get("/api/view/music")
def view_music(q: str = "") -> Dict[str, Any]:
    """A song chosen from the player's own lists: the same payload the
    spoken "play X" produces, so the card simply re-renders."""
    q = (q or "").strip()
    if not q:
        return {"kind": "music", "ok": False, "say": "Which song?"}
    return view_payload({"kind": "music", "query": q})


@app.get("/api/standing")
def standing_index(limit: int = 60) -> Dict[str, Any]:
    """The ledger: what Aurora has committed you to, and what it has withdrawn."""
    items = standing_all(limit)
    return {"items": items, "count": len(items),
            "open": sum(1 for i in items if i["status"] == STANDING_OPEN)}


@app.post("/api/standing/{item_id}/close")
def standing_dismiss(item_id: int) -> Dict[str, Any]:
    standing_close(item_id, "completed", "Marked done by you.")
    return {"status": "completed", "id": item_id}


@app.delete("/api/standing")
def standing_clear() -> Dict[str, Any]:
    with _db_lock:
        n = _conn.execute("DELETE FROM standing_advice").rowcount
        _conn.commit()
    return {"status": "cleared", "removed": int(n)}


@app.get("/api/search")
def search_history(q: str = "", limit: int = 20) -> Dict[str, Any]:
    """Search every past conversation.

    Lexical, not semantic: embedding every turn would cost a call per search
    and people looking for an old conversation usually remember a word from
    it. SQLite's LIKE over a few thousand rows is instant."""
    query = (q or "").strip()
    if len(query) < 2:
        return {"query": query, "hits": [], "count": 0}
    like = f"%{query.lower()}%"
    limit = max(1, min(limit, 60))
    with _db_lock:
        rows = _conn.execute(
            "SELECT h.session_id, h.role, h.content, h.expert, h.created_at, "
            "(SELECT COUNT(*) FROM conversation_history x "
            " WHERE x.session_id = h.session_id) AS turns "
            "FROM conversation_history h "
            "WHERE LOWER(h.content) LIKE ? "
            "ORDER BY h.id DESC LIMIT ?", (like, limit * 3)).fetchall()

    seen: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = r["session_id"]
        if sid in seen:
            seen[sid]["matches"] += 1
            continue
        body = (r["content"] or "").strip()
        low = body.lower()
        at = low.find(query.lower())
        start = max(0, at - 60)
        snippet = ("…" if start else "") + body[start:at + len(query) + 90].strip()
        seen[sid] = {"session_id": sid, "role": r["role"], "expert": r["expert"],
                     "created_at": r["created_at"], "turns": r["turns"],
                     "snippet": snippet, "matches": 1}
        if len(seen) >= limit:
            break
    hits = list(seen.values())
    return {"query": query, "hits": hits, "count": len(hits)}


@app.post("/api/summary")
async def summary(request: Request) -> Dict[str, Any]:
    """A handover note for the session, written for a professional to read."""
    body = await request.json()
    sid = str(body.get("session_id") or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required.")
    return handover_note(sid, body.get("expert"))


@app.get("/api/reminders")
def reminders_index(include_done: bool = False) -> Dict[str, Any]:
    items = reminder_list(include_done=include_done)
    due = reminders_due()
    for item in items:
        item["when"] = say_when(item["due_at"])
    return {"reminders": items, "due": [d["id"] for d in due],
            "due_count": len(due)}


@app.post("/api/reminders")
async def reminders_create(request: Request) -> Dict[str, Any]:
    body = await request.json()
    subject = str(body.get("subject") or "").strip()
    due_at = str(body.get("due_at") or "").strip()
    if not subject or not due_at:
        raise HTTPException(status_code=400, detail="subject and due_at are required.")
    out = reminder_add(subject, due_at, str(body.get("expert") or DEFAULT_EXPERT),
                       str(body.get("session_id") or ""))
    out["when"] = say_when(out["due_at"])
    return out


@app.post("/api/reminders/{rid}/done")
def reminders_complete(rid: int) -> Dict[str, Any]:
    if not reminder_done(rid):
        raise HTTPException(status_code=404, detail="No open reminder with that id.")
    return {"status": "done", "id": rid}


@app.delete("/api/reminders")
def reminders_clear() -> Dict[str, Any]:
    return {"status": "cleared", "closed": reminder_done()}


@app.post("/api/library")
async def library_upload(request: Request) -> Dict[str, Any]:
    """Keep a document so it can be asked about in any later session."""
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Attach a file to keep.")
    name = getattr(upload, "filename", None) or "document"
    doc = process_document(name, await upload.read())
    if doc.get("kind") == "image":
        raise HTTPException(
            status_code=400,
            detail="Images cannot be kept as text. Open the image studio to "
                   "look at one, or upload a PDF, DOCX or text file here.")
    return library_add(name, doc)


@app.get("/api/library")
def library_index() -> Dict[str, Any]:
    docs = library_list()
    return {"documents": docs, "count": len(docs),
            "chunks": sum(d.get("chunks") or 0 for d in docs)}


@app.get("/api/library/{doc_id}/search")
def library_query(doc_id: int, q: str = "") -> Dict[str, Any]:
    """Retrieval against one document, for checking what it would surface."""
    return {"passages": library_search(q, doc_id=doc_id)}


@app.delete("/api/library")
def library_clear() -> Dict[str, Any]:
    return {"status": "cleared", "removed": library_remove()}


@app.delete("/api/library/{doc_id}")
def library_delete(doc_id: int) -> Dict[str, Any]:
    removed = library_remove(doc_id)
    if not removed:
        raise HTTPException(status_code=404, detail="No document with that id.")
    return {"status": "deleted", "id": doc_id}


@app.get("/api/experts")
def experts() -> Dict[str, Any]:
    with _db_lock:
        counts = dict(_conn.execute(
            "SELECT COALESCE(expert,'allrounder'), COUNT(*) FROM agent_rules GROUP BY 1"
        ).fetchall())
    return {
        "default": DEFAULT_EXPERT,
        "experts": [
            {
                "id": eid, "name": ex["name"], "title": ex["title"],
                "blurb": ex["blurb"], "voice": ex["voice"],
                "palette": ex["palette"], "accent": ex["accent"],
                "rules": int(counts.get(eid, 0)),
            }
            for eid, ex in EXPERTS.items()
        ],
    }


@app.post("/api/chat")
async def chat(request: Request) -> Dict[str, Any]:
    """Accepts JSON (voice/typed turns) or multipart/form-data (document upload)."""
    content_type = request.headers.get("content-type", "")
    doc_bytes: Optional[bytes] = None
    doc_name: Optional[str] = None

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        text = str(form.get("text") or "")
        model_req = form.get("model")
        expert_req = form.get("expert")
        session_id = str(form.get("session_id") or "")
        image_b64 = form.get("image_base64")
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            doc_bytes = await upload.read()
            doc_name = getattr(upload, "filename", None) or "document"
    else:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Body must be JSON or multipart form data.")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object.")
        text = str(body.get("text") or "")
        model_req = body.get("model")
        expert_req = body.get("expert")
        session_id = str(body.get("session_id") or "")
        image_b64 = body.get("image_base64")

    text = text.strip()
    session_id = session_id.strip() or uuid.uuid4().hex

    # A reminder is a deterministic action, so it is handled here rather than
    # asked of a model that might mis-hear "in two days" as a date in 2023.
    if text:
        wanted = parse_reminder(text)
        if wanted:
            saved = reminder_add(wanted["subject"], wanted["due_at"],
                                 expert_or_default(expert_req if isinstance(expert_req, str) else None),
                                 session_id)
            when = say_when(saved["due_at"])
            line = f"I will remind you {when} to {saved['subject']}."
            ensure_session(session_id, text)
            log_turn(session_id, "user", text, False)
            log_turn(session_id, "model", line, False)
            return {"reply": line, "session_id": session_id, "model": "local",
                    "model_label": "Reminder", "reminder": saved | {"when": when},
                    "latency_ms": 0, "rules_applied_count": 0,
                    "expert": saved["expert"],
                    "expert_name": EXPERTS[saved["expert"]]["name"],
                    "sources": [], "memories_used": [],
                    "quota": quota_snapshot(resolve_model(None))}
    has_image = bool(image_b64)

    document: Optional[Dict[str, Any]] = None
    if doc_bytes is not None:
        document = process_document(doc_name or "document", doc_bytes)

    if not text and not has_image and document is None:
        raise HTTPException(status_code=400, detail="Provide text, an image, or a document.")

    came_from = expert_or_default(expert_req if isinstance(expert_req, str) else None)
    auto_route = str(form.get("auto_route", "1") if content_type.startswith("multipart") else
                     body.get("auto_route", True)).lower() not in ("false", "0", "no")
    # Documents and camera frames stay with whoever the user picked; only plain
    # questions are re-routed, so an upload never yanks them to another expert.
    expert = (came_from if (document is not None or has_image or not auto_route)
              else route_expert(text, came_from,
                                depth=consult_depth(session_id, came_from))[0])
    model = resolve_model(model_req if isinstance(model_req, str) else None, expert=expert)
    rules = fetch_rules(expert, active_only=True)
    mems = recall(expert, text) if text else []
    # Anything the model cannot know from training — today's news, a price, a
    # pasted link — is fetched first and cited.
    # The library is searched first: it is local, instant, and a question
    # about "my results" means the file this person uploaded, not the web.
    sources = library_search(text) if text else []
    if text and not sources and wants_web(text):
        sources = gather_sources(text)
    withdrawn = (reexamine_standing(text, expert)
                 if (text and wants_reexamine(text)) else [])
    system_instruction = build_system_instruction(
        rules, has_image=has_image, has_doc=document is not None, expert=expert,
        memories=mems, sources=sources, withdrawn=withdrawn,
    )
    touch_memories([m["id"] for m in mems])
    types = _types()

    contents: List[Any] = []
    for row in fetch_history(session_id, HISTORY_WINDOW):
        body_text = row["content"] or ""
        if not body_text.strip():
            continue
        contents.append(
            types.Content(
                role="user" if row["role"] == "user" else "model",
                parts=[types.Part.from_text(text=body_text)],
            )
        )

    parts: List[Any] = []
    prompt = text
    if document is not None and document["kind"] in ("text", "docx"):
        # Text-like documents are prepended as structured context.
        prompt = (
            f"--- BEGIN DOCUMENT: {doc_name} ---\n"
            f"{document['text']}\n"
            f"--- END DOCUMENT ---\n\n"
            f"{text or 'Summarise this document.'}"
        )
    elif not text:
        prompt = (
            "Describe only what is visible in this camera snapshot."
            if has_image else f"Summarise the attached file {doc_name}."
        )

    parts.append(types.Part.from_text(text=prompt))

    if has_image:
        parts.append(
            types.Part.from_bytes(data=decode_image(str(image_b64)), mime_type="image/jpeg")
        )
    if document is not None and document["inline"] is not None:
        parts.append(
            types.Part.from_bytes(data=document["inline"], mime_type=document["mime"])
        )

    contents.append(types.Content(role="user", parts=parts))

    # Grounded turns run cooler: creative sampling is what invents content.
    temperature = 0.35 if (has_image or document is not None) else 0.8
    result = generate(contents, model, system_instruction=system_instruction,
                      temperature=temperature, expert=expert, need_vision=has_image,
                      native_doc=bool(document is not None and document["inline"] is not None))

    signal = learn_from_turn(session_id, expert, text, [r["id"] for r in rules])
    user_label = text or (f"[{document['kind']}] {doc_name}" if document else "[camera frame]")
    ensure_session(session_id, user_label)
    log_turn(
        session_id, "user", user_label, has_image,
        file_name=doc_name, file_kind=document["kind"] if document else None,
        expert=expert,
    )
    log_turn(session_id, "model", result["text"], False, expert=expert)
    mine_memories_async(session_id, expert)      # after logging, so it sees this turn
    mine_standing_async(session_id, expert)      # record what was committed to

    model = result.get("model_used", model)
    quota = bump_quota(model, result["total_tokens"])

    return {
        "reply": ((standing_alert(withdrawn) + "\n\n") if withdrawn else "")
                 + spoken_text(result["text"]),
        "rules_applied_count": len(rules),
        "session_id": session_id,
        "model": model,
        "model_label": pretty_model(model),
        "latency_ms": result["latency_ms"],
        "prompt_tokens": result["prompt_tokens"],
        "output_tokens": result["output_tokens"],
        "total_tokens": result["total_tokens"],
        "grounded": has_image or document is not None,
        "expert": expert,
        "expert_name": EXPERTS[expert]["name"],
        "handoff": expert if expert != came_from else None,
        "signal": signal,
        "rules_active": [r["rule_text"] for r in rules],
        "memories_used": [m["text"] for m in mems],
        "withdrawn": withdrawn,
        "sources": [{"n": i, "title": src.get("title"), "url": src.get("url"),
                     "via": src.get("via")} for i, src in enumerate(ordered_sources(sources), 1)],
        "document": (
            {
                "name": doc_name, "kind": document["kind"],
                "pages": document["pages"], "chars": document["chars"],
                "summary": document["summary"],
            }
            if document else None
        ),
        "quota": quota,
    }


async def stream_edge(text: str, voice: str):
    """Yield MP3 chunks as Edge produces them, so playback starts immediately
    instead of after the whole clip has been synthesised."""
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH)
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            yield chunk["data"]


@app.get("/api/tts")
async def tts_stream(text: str = "", voice: str = "") -> Response:
    """Progressive audio for <audio src>. First bytes leave in ~200-400ms."""
    clean = speakable(text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")

    engine = tts_engine()
    chosen = voice.strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)

    if engine == "openai":
        # The OpenAI SDK returns a complete buffer; send it in one shot.
        try:
            audio = await synth_openai(clean, chosen)
        except Exception as exc:  # pragma: no cover - network dependent
            raise HTTPException(status_code=502, detail=f"Neural voice unavailable: {str(exc)[:200]}") from exc
        return Response(content=audio, media_type="audio/mpeg",
                        headers={"X-TTS-Engine": engine, "X-TTS-Voice": chosen,
                                 "Cache-Control": "no-store"})

    return StreamingResponse(
        stream_edge(clean, chosen),
        media_type="audio/mpeg",
        headers={"X-TTS-Engine": engine, "X-TTS-Voice": chosen,
                 "Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def sse(event: str, payload: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


@app.post("/api/chat/stream")
async def chat_stream(request: Request) -> Response:
    """Server-sent events carrying the reply as it is generated.

    Streaming exists for the voice, not the text: it lets the client start
    synthesising the first sentence while the model is still writing the rest,
    which hides the (unavoidable, ~1-2s) neural TTS round trip inside
    generation time instead of adding to it."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON.")

    text = str(body.get("text") or "").strip()
    image_b64 = body.get("image_base64")
    session_id = str(body.get("session_id") or "").strip() or uuid.uuid4().hex
    has_image = bool(image_b64)

    # Streaming is the default path for typed and spoken turns, so the
    # reminder shortcut has to live here too — it answers instantly, with no
    # model call and no quota spent.
    if text and not has_image:
        wanted = parse_reminder(text)
        if wanted:
            eid = expert_or_default(body.get("expert") if isinstance(body.get("expert"), str) else None)
            saved = reminder_add(wanted["subject"], wanted["due_at"], eid, session_id)
            when = say_when(saved["due_at"])
            line = f"I will remind you {when} to {saved['subject']}."
            ensure_session(session_id, text)
            log_turn(session_id, "user", text, False, expert=eid)
            log_turn(session_id, "model", line, False, expert=eid)

            def reminded():
                yield sse("start", {
                    "session_id": session_id, "model": "local",
                    "model_label": "Reminder", "expert": eid,
                    "expert_name": EXPERTS[eid]["name"],
                    "expert_title": EXPERTS[eid]["title"],
                    "palette": EXPERTS[eid]["palette"],
                    "accent": EXPERTS[eid]["accent"], "handoff": None})
                yield sse("delta", {"t": line})
                yield sse("done", {
                    "reply": line, "session_id": session_id, "model": "local",
                    "model_label": "Reminder", "latency_ms": 0,
                    "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                    "rules_applied_count": 0, "grounded": False,
                    "expert": eid, "expert_name": EXPERTS[eid]["name"],
                    "handoff": None, "signal": None, "sources": [],
                    "memories_used": [], "reminder": dict(saved, when=when),
                    "quota": quota_snapshot(resolve_model(None, expert=eid))})

            return StreamingResponse(reminded(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store",
                                              "X-Accel-Buffering": "no"})

    # "Play X", "open Y": resolved to something the page shows in its own
    # panel. Nothing executes here — the server only looks the target up.
    if text and not has_image:
        wants = resolve_view(text)
        if wants:
            view = view_payload(wants, session_id)
            eid = expert_or_default(body.get("expert") if isinstance(body.get("expert"), str) else None)
            line = view.get("say") or "Here you go."
            ensure_session(session_id, text)
            log_turn(session_id, "user", text, False, expert=eid)
            log_turn(session_id, "model", line, False, expert=eid)

            def shown():
                yield sse("start", {
                    "session_id": session_id, "model": "local",
                    "model_label": "Viewer", "expert": eid,
                    "expert_name": EXPERTS[eid]["name"],
                    "expert_title": EXPERTS[eid]["title"],
                    "palette": EXPERTS[eid]["palette"],
                    "accent": EXPERTS[eid]["accent"], "handoff": None})
                yield sse("delta", {"t": line})
                yield sse("done", {
                    "reply": line, "session_id": session_id, "model": "local",
                    "model_label": "Viewer", "latency_ms": 0,
                    "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                    "rules_applied_count": 0, "grounded": False,
                    "expert": eid, "expert_name": EXPERTS[eid]["name"],
                    "handoff": None, "signal": None, "sources": [],
                    "memories_used": [], "withdrawn": [], "view": view,
                    "quota": quota_snapshot(resolve_model(None, expert=eid))})

            return StreamingResponse(shown(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store",
                                              "X-Accel-Buffering": "no"})

    if not text and not has_image:
        raise HTTPException(status_code=400, detail="Provide text, an image, or both.")

    came_from = expert_or_default(body.get("expert") if isinstance(body.get("expert"), str) else None)
    auto_route = body.get("auto_route", True) is not False
    expert = came_from if (has_image or not auto_route) else route_expert(
        text, came_from, depth=consult_depth(session_id, came_from))[0]
    model = resolve_model(body.get("model") if isinstance(body.get("model"), str) else None,
                          expert=expert)
    rules = fetch_rules(expert, active_only=True)
    mems = recall(expert, text) if text else []
    sources = library_search(text) if text else []
    if text and not sources and wants_web(text):
        sources = gather_sources(text)
    # Advice already given is re-checked against what they just said, before
    # anything else is answered. This is the whole point: nobody should keep
    # following a dose that today's news has made unsafe.
    withdrawn = (reexamine_standing(text, expert)
                 if (text and wants_reexamine(text)) else [])
    # Pictures and links for a question ABOUT a thing. Fetched alongside the
    # reply so the first word is not delayed; attached when the reply ends.
    ref_future = None
    if text and not has_image and wants_references(text):
        ref_future = cf.ThreadPoolExecutor(max_workers=1).submit(
            references_for, reference_subject(text) or text)
    system_instruction = build_system_instruction(
        rules, has_image=has_image, expert=expert, memories=mems,
        sources=sources, withdrawn=withdrawn)
    touch_memories([m["id"] for m in mems])
    types = _types()

    contents: List[Any] = []
    for row in fetch_history(session_id, HISTORY_WINDOW):
        b = row["content"] or ""
        if b.strip():
            contents.append(types.Content(
                role="user" if row["role"] == "user" else "model",
                parts=[types.Part.from_text(text=b)]))

    parts: List[Any] = [types.Part.from_text(
        text=text or "Describe only what is visible in this camera snapshot.")]
    if has_image:
        parts.append(types.Part.from_bytes(
            data=decode_image(str(image_b64)), mime_type="image/jpeg"))
    contents.append(types.Content(role="user", parts=parts))

    temperature = 0.35 if has_image else 0.8

    signal = learn_from_turn(session_id, expert, text, [r["id"] for r in rules])
    mine_memories_async(session_id, expert)

    def gen():
        started = time.perf_counter()
        acc: List[str] = []
        # Emitted as real deltas so it renders and speaks like any other text —
        # verbatim, never paraphrased by a model.
        alert = standing_alert(withdrawn)
        usage = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        # The client needs the expert up front so the ribbon can begin its
        # colour transition while the first tokens are still arriving.
        yield sse("start", {
            "session_id": session_id, "model": model,
            "model_label": pretty_model(model),
            "expert": expert, "expert_name": EXPERTS[expert]["name"],
            "expert_title": EXPERTS[expert]["title"],
            "palette": EXPERTS[expert]["palette"],
            "accent": EXPERTS[expert]["accent"],
            "handoff": expert if expert != came_from else None,
        })
        # Try the whole chain before conceding. A failure that happens before
        # any text has been emitted is invisible to the user: we simply move to
        # the next model and start again.
        if alert:
            acc.append(alert + "\n\n")
            yield sse("delta", {"t": alert + "\n\n"})

        chain = candidate_models(model, expert=expert, need_vision=has_image)
        active = chain[0]
        last_detail = None
        produced = False

        for candidate in chain:
            active = candidate
            try:
                for piece, u in stream_model(
                        candidate, contents,
                        system_instruction=system_instruction,
                        temperature=temperature):
                    if piece:
                        produced = True
                        acc.append(piece)
                        yield sse("delta", {"t": piece})
                    if u and u["total_tokens"]:
                        usage = u
                break
            except Exception as exc:  # pragma: no cover - network dependent
                last_detail = friendly_error(exc, candidate)
                if produced or not is_retryable(exc):
                    # Mid-reply we cannot restart without repeating text.
                    yield sse("error", {"detail": last_detail})
                    return
                acc.clear()
                continue

        if not produced and not acc:
            yield sse("error", {
                "detail": last_detail or "Every model is busy right now — try again in a moment."})
            return

        # Every reply is spoken aloud, so markdown is stripped before it is
        # shown, logged or synthesised — never relying on the model to comply.
        reply = spoken_text("".join(acc)) or "I could not generate a response for that."
        # Streaming is the default path for typed and spoken turns, so without
        # this the conversation is logged but never appears in history.
        ensure_session(session_id, text or "[camera frame]")
        log_turn(session_id, "user", text or "[camera frame]", has_image, expert=expert)
        log_turn(session_id, "model", reply, False, expert=expert)
        mine_memories_async(session_id, expert)  # after logging, so it sees this turn
        mine_standing_async(session_id, expert)  # record what was committed to
        quota = bump_quota(active, usage["total_tokens"])
        references = None
        late_refs = None
        if ref_future is not None:
            try:
                references = ref_future.result(timeout=1.5)
            except cf.TimeoutError:
                late_refs = ref_future           # deliver after 'done' instead
            except Exception:
                references = None
            if references:
                _last_topic[session_id] = references["subject"]
        yield sse("done", {
            "reply": reply,
            "rules_applied_count": len(rules),
            "session_id": session_id,
            "model": active,
            "model_label": pretty_model(active),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "prompt_tokens": usage["prompt_tokens"],
            "output_tokens": usage["output_tokens"],
            "total_tokens": usage["total_tokens"],
            "grounded": has_image,
            "expert": expert,
            "expert_name": EXPERTS[expert]["name"],
            "handoff": expert if expert != came_from else None,
            "signal": signal,
            "memories_used": [m["text"] for m in mems],
            "withdrawn": withdrawn,
            "references": references,
            "sources": [{"n": i, "title": src.get("title"), "url": src.get("url"),
                         "via": src.get("via")} for i, src in enumerate(ordered_sources(sources), 1)],
            "quota": quota,
        })
        # Pictures that were still loading when the reply finished arrive as
        # their own event; the page attaches them under the reply it already
        # rendered. Nothing about the reply ever waited for an image host.
        if late_refs is not None:
            try:
                got = late_refs.result(timeout=8)
            except Exception:
                got = None
            if got:
                _last_topic[session_id] = got["subject"]
                yield sse("references", got)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store",
                                      "X-Accel-Buffering": "no"})


@app.post("/api/tts")
async def tts(req: TTSRequest) -> Response:
    text = speakable(req.text or "")
    if not text:
        raise HTTPException(status_code=400, detail="Nothing to speak.")

    engine = tts_engine()
    voice = (req.voice or "").strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)
    try:
        if engine == "openai":
            audio = await synth_openai(text, voice)
        else:
            audio = await asyncio.wait_for(synth_edge(text, voice), timeout=25)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="The voice engine timed out.") from exc
    except Exception as exc:  # pragma: no cover - network dependent
        raise HTTPException(
            status_code=502, detail=f"Neural voice unavailable: {str(exc)[:200]}"
        ) from exc

    if not audio:
        raise HTTPException(status_code=502, detail="The voice engine returned no audio.")

    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={"X-TTS-Engine": engine, "X-TTS-Voice": voice, "Cache-Control": "no-store"},
    )


@app.post("/api/feedback", response_model=FeedbackResponse)
def feedback(req: FeedbackRequest) -> FeedbackResponse:
    correction = (req.user_correction or "").strip()
    if not correction:
        raise HTTPException(status_code=400, detail="user_correction must not be empty.")

    transcript = (
        f"USER SAID: {req.last_user_message}\n"
        f"ASSISTANT REPLIED: {req.last_ai_response}\n"
        f"USER CORRECTION: {correction}"
    )
    expert = expert_or_default(req.expert)
    # An explicit correction is the strongest evidence there is: bank it and
    # review immediately rather than waiting for the batch threshold.
    record_signal("", expert, "correction", 1.6, correction, req.last_ai_response)
    result_state = consolidate_expert(expert)
    if result_state.get("status") == "consolidated":
        top = fetch_rules(expert, active_only=True)
        return FeedbackResponse(
            status="learned",
            new_rule=(top[0]["rule_text"] if top else correction),
            expert=expert,
        )

    # Consolidation held off (too few signals yet); bank the correction itself
    # so the feedback is never silently dropped.
    insert_rule("correction", correction, expert=expert)
    return FeedbackResponse(status="learned", new_rule=correction, expert=expert)


@app.get("/api/memory")
def memory_list(expert: Optional[str] = None) -> Dict[str, Any]:
    eid = expert_or_default(expert) if expert else None
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, expert, kind, text, confidence, reinforced, uses, source, "
            "superseded_by, last_used, created_at FROM memories "
            + ("WHERE expert = ? " if eid else "") +
            "ORDER BY superseded_by IS NOT NULL, confidence DESC, id DESC LIMIT 200",
            (eid,) if eid else (),
        ).fetchall()
    return {
        "expert": eid,
        "embedding_model": _embed_model,
        "memories": [
            {**dict(r), "confidence": round(float(r["confidence"] or 0), 3),
             "active": r["superseded_by"] is None}
            for r in rows
        ],
    }


@app.post("/api/memory")
def memory_add(payload: Dict[str, Any]) -> Dict[str, Any]:
    text = str(payload.get("text", "")).strip()
    if not text:
        raise HTTPException(status_code=400, detail="text must not be empty.")
    eid = expert_or_default(payload.get("expert"))
    mid = remember(eid, str(payload.get("kind", "fact")), text, source="user")
    return {"status": "stored", "id": mid, "expert": eid}


@app.delete("/api/memory/{memory_id}")
def memory_delete(memory_id: int) -> Dict[str, Any]:
    with _db_lock:
        cur = _conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        _conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"No memory with id {memory_id}.")
    return {"status": "deleted", "id": memory_id}


@app.delete("/api/memory")
def memory_clear(expert: Optional[str] = None) -> Dict[str, Any]:
    with _db_lock:
        if expert:
            cur = _conn.execute("DELETE FROM memories WHERE expert = ?",
                                (expert_or_default(expert),))
        else:
            cur = _conn.execute("DELETE FROM memories")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@app.get("/api/learning")
def learning_state(expert: Optional[str] = None) -> Dict[str, Any]:
    eid = expert_or_default(expert) if expert else None
    with _db_lock:
        pending = _conn.execute(
            "SELECT expert, COUNT(*) c FROM learning_signals WHERE consumed = 0 "
            + ("AND expert = ? " if eid else "") + "GROUP BY expert",
            (eid,) if eid else (),
        ).fetchall()
        recent = _conn.execute(
            "SELECT kind, user_text, created_at FROM learning_signals "
            + ("WHERE expert = ? " if eid else "") +
            "ORDER BY id DESC LIMIT 8", (eid,) if eid else (),
        ).fetchall()
    rules = fetch_rules(eid) if eid else fetch_rules()
    return {
        "expert": eid,
        "pending_signals": {r["expert"]: r["c"] for r in pending},
        "consolidate_after": CONSOLIDATE_AFTER,
        "active_limit": ACTIVE_RULE_LIMIT,
        "rules": [
            {"text": r["rule_text"], "confidence": round(float(r["confidence"] or .55), 2),
             "hits": r["hits"], "misses": r["misses"], "uses": r["uses"],
             "source": r["source"], "expert": r["expert"]}
            for r in rules
        ],
        "recent_signals": [dict(r) for r in recent],
    }


@app.post("/api/learning/consolidate")
def learning_consolidate(expert: Optional[str] = None) -> Dict[str, Any]:
    return consolidate_expert(expert_or_default(expert))


@app.get("/api/rules", response_model=List[RuleModel])
def get_rules(expert: Optional[str] = None) -> List[RuleModel]:
    rows = fetch_rules(expert_or_default(expert) if expert else None)
    return [RuleModel(**dict(row)) for row in rows]


@app.delete("/api/rules/{rule_id}")
def remove_rule(rule_id: int) -> Dict[str, Any]:
    if delete_rule(rule_id) == 0:
        raise HTTPException(status_code=404, detail=f"No rule with id {rule_id}.")
    return {"status": "deleted", "id": rule_id}


@app.get("/api/sessions")
def get_sessions(limit: int = 100) -> List[Dict[str, Any]]:
    limit = max(1, min(limit, 500))
    with _db_lock:
        # Driven from the message log so a conversation is never lost just
        # because its header row is missing; the title falls back to the first
        # thing the user said.
        rows = _conn.execute(
            "SELECT h.session_id AS session_id, "
            "       COALESCE(s.title, MIN(h.content)) AS title, "
            "       COALESCE(s.created_at, MIN(h.created_at)) AS created_at, "
            "       COUNT(h.id) AS messages, MAX(h.created_at) AS last_at "
            "FROM conversation_history h "
            "LEFT JOIN chat_sessions s ON s.session_id = h.session_id "
            "WHERE h.session_id IS NOT NULL AND h.session_id != '' "
            "GROUP BY h.session_id "
            "ORDER BY MAX(h.created_at) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        t = (d.get("title") or "Session").strip().replace("\n", " ")
        d["title"] = (t[:57] + "…") if len(t) > 58 else t
        out.append(d)
    return out


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> Dict[str, Any]:
    with _db_lock:
        meta = _conn.execute(
            "SELECT session_id, title, created_at FROM chat_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        rows = _conn.execute(
            "SELECT id, role, content, has_image, file_name, file_kind, expert, "
            "created_at FROM conversation_history WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    if meta is None and not rows:
        raise HTTPException(status_code=404, detail="No such session.")
    return {
        "session": dict(meta) if meta else {"session_id": session_id, "title": "Session"},
        "messages": [dict(r) for r in rows],
        "rules": [dict(r) for r in fetch_rules()],
    }


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> Dict[str, Any]:
    with _db_lock:
        _conn.execute("DELETE FROM conversation_history WHERE session_id = ?", (session_id,))
        cur = _conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
        _conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="No such session.")
    return {"status": "deleted", "session_id": session_id}


@app.delete("/api/rules")
def clear_rules(expert: Optional[str] = None) -> Dict[str, Any]:
    """Forget learned rules — every specialist's, or just one's."""
    with _db_lock:
        if expert:
            cur = _conn.execute(
                "DELETE FROM agent_rules WHERE COALESCE(expert,'allrounder') = ?",
                (expert_or_default(expert),),
            )
        else:
            cur = _conn.execute("DELETE FROM agent_rules")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@app.delete("/api/sessions")
def clear_sessions() -> Dict[str, Any]:
    """Delete every conversation and its messages."""
    with _db_lock:
        cur = _conn.execute("DELETE FROM conversation_history")
        _conn.execute("DELETE FROM chat_sessions")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@app.get("/api/history")
def get_history(session_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Recent turns, for one session or across all of them."""
    limit = max(1, min(limit, 500))
    if session_id:
        return [dict(r) for r in fetch_history(session_id, limit)]
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, session_id, role, content, has_image, file_name, file_kind, "
            "expert, created_at FROM conversation_history ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
