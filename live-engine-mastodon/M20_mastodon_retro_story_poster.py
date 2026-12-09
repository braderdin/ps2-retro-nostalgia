#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MASTODON STORY 24-JAM BERMUZIK & AUTO-CLEANUP (M20)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M20_mastodon_retro_story_poster.py
#
# FUNGSI UTAMA:
# 1. Story Visual 1080x1920 + Muzik 15 Saat (.mp4) ke Mastodon:
#    - Menggilirkan kesemua 200+ trek lagu dalam `assets/music/` secara adil
#      (50% permulaan lagu / 50% pertengahan lagu dengan semakan durasi ffprobe)
#      serta analisis Librosa (BPM, ketukan, spektrum frekuensi & 32 label Vibe).
#    - Mod Hibrid 50% Kad Foto Unsplash Bertindih (`X18` + penapis wajah OpenCV)
#      dan 50% Kad Grafik Minimalis / Undian "Pilih Mana Satu? (A vs B)".
# 2. Sumber Idea Hibrid 50/50 + OCR M07:
#    - 50% Tema Santai & Nostalgia Malaysia sedia ada (`m20_sources_pool.txt`) +
#      50% Inspirasi Dinamik daripada 55 Subreddit santai/nostalgia/cuaca/makanan.
#    - Jika pos Reddit mempunyai gambar, M07 (`M07_mastodon_vision_ocr.py`) membaca
#      pada 384px, 2500 token, 1 gambar per proses (`llm.reset()`), maksimum 2 gambar,
#      dan menyahmuat model VLM sepenuhnya sebelum model teks dimuatkan.
# 3. Inferens Model 4B Stateless & Auto-Padam Selepas 24 Jam:
#    - 1 tugasan = 1 panggilan terasing (`llm.reset()`), mod thinking 3500 token
#      (2500-5000 token), `n_ctx=8192`, dan 4 mood stabil (`temp=0.30` - `0.52`).
#    - Pangkalan data eksklusif `data/ps2_mastodon_stories_history.db` (auto-split 30MB),
#      Redis 10-akaun (`F03`), sifar Vector DB, dan auto-padam status >24 jam
#      (`DELETE /api/v1/statuses/{id}`) kecuali jika ada interaksi pengikut.
# ==============================================================================

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import gc
import hashlib
import html
import importlib
import importlib.util
import json
import random
import re
import shutil
import sqlite3
import subprocess
import textwrap
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import urlparse

import httpx
import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS (100% TERASING DARI .DB LAIN & SIFAR VECTOR DB)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_env_fallback() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and not os.getenv(k):
                os.environ[k] = v
    except Exception:
        pass


_load_env_fallback()


def _load_module(mod_name: str, file_path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
m07_mod = _load_module("M07_mastodon_vision_ocr", CURRENT_DIR / "M07_mastodon_vision_ocr.py")
_x18_mod = _load_module("X18_unsplash_curated_fetcher", ENGINE_01_DIR / "X18_unsplash_curated_fetcher.py")

ps2art_redis = f03.ps2art_redis
mastodon_vision_ocr = m07_mod.mastodon_vision_ocr

# Halakan Redis dalaman X18 (Unsplash) ke F03 (PS2ART_REDIS_MULTI_ACCOUNTS 10-akaun)
# serta nyahaktifkan penulisan ke ps2n_ledger_001.db supaya 100% terasing
setattr(_x18_mod, "redis_sharded", ps2art_redis)
if "X04_redis_sharded" in sys.modules:
    setattr(sys.modules["X04_redis_sharded"], "redis_sharded", ps2art_redis)
_x02_mod = sys.modules.get("X02_sqlite_ledger")
_x18_ledger = getattr(_x18_mod, "ledger_db", None) or getattr(_x02_mod, "ledger_db", None)
if _x18_ledger is not None:
    if hasattr(_x18_ledger, "select_balanced_redis_shard"):
        _x18_ledger.select_balanced_redis_shard = ps2art_redis.select_shard_for_key
    if hasattr(_x18_ledger, "record_account_activity"):
        _x18_ledger.record_account_activity = lambda *a, **kw: None
    if hasattr(_x18_ledger, "record_unsplash_usage"):
        _x18_ledger.record_unsplash_usage = lambda *a, **kw: None

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")

# ==============================================================================
# KONFIGURASI MASTODON STORY 24-JAM & LALUAN FAIL
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "m20_mastodon_story_run"
OCR_WORK_DIR: Path = TEMP_DIR / "m20_m07_ocr_work"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Satu-satunya pangkalan data Baca & Tulis untuk M20 (Auto-Split 30MB)
MASTODON_STORIES_DB_PATH: Path = DATA_DIR / "ps2_mastodon_stories_history.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m20_last_mastodon_story.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M20_PROMPTS_TXT: Path = PROMPTS_DIR / "m20_prompts_bm.txt"
M20_SOURCES_TXT: Path = PROMPTS_DIR / "m20_sources_pool.txt"
M20_GUARD_TXT: Path = PROMPTS_DIR / "m20_templates_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

STORY_DURATION_SEC: float = 15.0
STORY_WIDTH: int = 1080
STORY_HEIGHT: int = 1920
STORY_EXPIRY_SECONDS: int = 24 * 3600  # 24 jam

CARD_TEXT_MIN_WORDS: int = 28
CARD_TEXT_MAX_WORDS: int = 46
MASTODON_SAFE_MAX_CHARS: int = 485
MASTODON_URL_CHAR_COST: int = 23

# Thinking mode dalam julat 2500-5000 token + tetingkap konteks 8192
M20_THINKING_MAX_TOKENS: int = 5000
DB_MAX_SPLIT_BYTES: int = 30 * 1024 * 1024

MINIMALIST_STORY_STYLES: List[str] = [
    "STYLE_MOOD_ATMOSPHERE",
    "STYLE_NOW_PLAYING_VIBE",
    "STYLE_COMMUNITY_VERSUS",
    "STYLE_Y2K_CRT_CAPSULE",
]
PHOTO_OVERLAY_STYLE: str = "STYLE_PHOTO_OVERLAY_STORY"

HTTP_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-mastodon-story:v1.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK MODEL 4B (PENALTI LEMBUT ANTI-SESAK)
# ==============================================================================
STORY_PERSONA_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_SANTAI",
        "label": "Mood 1 :: Nota Ringkas & Bersahaja",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.07,
        "instruction": "Tulis satu nota harian yang ringkas, bersahaja, dan terus ke maksud tanpa bunga bahasa panjang.",
    },
    {
        "mood_id": "M2_REFLEKSI_HARIAN",
        "label": "Mood 2 :: Refleksi Hidup & Ketenangan",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.08,
        "instruction": "Gaya renungan matang lelaki Malaysia berusia 35 tahun tentang nikmat rehat, ketenangan minda, dan syukur dengan detik kecil hari ini.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Mesra & Pancing Komen",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "instruction": "Gaya borak santai macam kawan lama di kedai kopi yang suka tanya khabar atau tabiat harian pembaca.",
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP",
        "label": "Mood 4 :: Nostalgia Zaman Sekolah & 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.08,
        "instruction": "Gaya penceritaan hidup yang menggamit kenangan zaman remaja, sekolah, lepak bersama kawan, dan suasana era 2000-an di Malaysia.",
    },
]


NEON_CARD_PALETTES: List[Dict[str, Any]] = [
    {
        "neon_id": "NEON_CRIMSON_RED",
        "neon_name": "Merah Neon (Crimson)",
        "accent": (255, 62, 108),
        "glow": (165, 24, 62),
        "bg_top": (38, 12, 26),
        "bg_bottom": (96, 20, 48),
        "card_bg": (22, 10, 18),
    },
    {
        "neon_id": "NEON_ELECTRIC_PURPLE",
        "neon_name": "Ungu Elektrik (Purple)",
        "accent": (204, 102, 255),
        "glow": (118, 42, 178),
        "bg_top": (26, 14, 52),
        "bg_bottom": (78, 28, 124),
        "card_bg": (18, 12, 34),
    },
    {
        "neon_id": "NEON_MAGENTA_PINK",
        "neon_name": "Magenta Neon (Hot Pink)",
        "accent": (255, 88, 214),
        "glow": (168, 34, 136),
        "bg_top": (40, 12, 44),
        "bg_bottom": (108, 24, 96),
        "card_bg": (24, 10, 28),
    },
    {
        "neon_id": "NEON_CYBER_CYAN",
        "neon_name": "Sian Siber (Cyber Cyan)",
        "accent": (46, 242, 224),
        "glow": (18, 138, 132),
        "bg_top": (10, 32, 46),
        "bg_bottom": (20, 84, 96),
        "card_bg": (10, 22, 32),
    },
    {
        "neon_id": "NEON_LASER_LIME",
        "neon_name": "Hijau Laser (Neon Lime)",
        "accent": (148, 255, 72),
        "glow": (74, 156, 28),
        "bg_top": (16, 36, 20),
        "bg_bottom": (38, 86, 36),
        "card_bg": (12, 24, 16),
    },
    {
        "neon_id": "NEON_SUNSET_ORANGE",
        "neon_name": "Jingga Sunset (Neon Orange)",
        "accent": (255, 142, 56),
        "glow": (176, 78, 22),
        "bg_top": (44, 20, 14),
        "bg_bottom": (118, 48, 24),
        "card_bg": (26, 14, 12),
    },
    {
        "neon_id": "NEON_ELECTRIC_BLUE",
        "neon_name": "Biru Elektrik (Neon Blue)",
        "accent": (72, 168, 255),
        "glow": (28, 88, 178),
        "bg_top": (12, 24, 56),
        "bg_bottom": (24, 62, 136),
        "card_bg": (10, 18, 38),
    },
    {
        "neon_id": "NEON_GOLD_AMBER",
        "neon_name": "Emas Neon (Cyber Gold)",
        "accent": (255, 208, 64),
        "glow": (168, 124, 20),
        "bg_top": (38, 28, 12),
        "bg_bottom": (98, 72, 22),
        "card_bg": (24, 18, 10),
    },
    {
        "neon_id": "NEON_SYNTH_VIOLET",
        "neon_name": "Violet Synthwave",
        "accent": (156, 122, 255),
        "glow": (82, 56, 176),
        "bg_top": (20, 16, 54),
        "bg_bottom": (58, 38, 132),
        "card_bg": (14, 12, 36),
    },
    {
        "neon_id": "NEON_ACID_MINT",
        "neon_name": "Pudina Asid (Neon Mint)",
        "accent": (64, 255, 168),
        "glow": (24, 152, 92),
        "bg_top": (10, 36, 28),
        "bg_bottom": (22, 92, 68),
        "card_bg": (10, 24, 20),
    },
    {
        "neon_id": "NEON_PLASMA_CORAL",
        "neon_name": "Koral Plasma (Neon Coral)",
        "accent": (255, 104, 118),
        "glow": (172, 46, 62),
        "bg_top": (42, 16, 24),
        "bg_bottom": (108, 34, 52),
        "card_bg": (26, 12, 18),
    },
    {
        "neon_id": "NEON_HYPER_TURQUOISE",
        "neon_name": "Turquoise Hiper",
        "accent": (56, 214, 255),
        "glow": (22, 118, 168),
        "bg_top": (10, 28, 48),
        "bg_bottom": (22, 74, 118),
        "card_bg": (10, 20, 34),
    },
]

_RE_SENSITIVE_TOPIC = re.compile(
    r"\b(?:accident|kemalangan|maut|meninggal|death|died|dead|suicide|bunuh|murder|jenazah|kubur|"
    r"hospital|cancer|kanser|injury|cedera|war|perang|ukraine|gaza|israel|palestine|politic|politik|"
    r"election|pru|parliament|parlimen|rasuah|corruption|crime|jenayah|rape|rogol|nsfw|porn|nude|"
    r"gambling|judi|casino|kasino|scam|dadah|drug|overdose|"
    r"sad|depress|depression|depressed|cry|crying|sob|sobbed|grief|heartbreak|lonely|tears|"
    r"sedih|menangis|murung|kecewa|duka|pilu|derita|merana)\b",
    re.IGNORECASE,
)

_RE_SAD_BM_STORY = re.compile(
    r"\b(?:sedih|menangis|murung|kecewa|duka|pilu|derita|merana|putus\s+asa|patah\s+hati|air\s+mata)\b",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`m20_prompts_bm.txt`, `m20_sources_pool.txt`, `m20_templates_guard.txt`)
# ==============================================================================
def load_m20_prompts_txt() -> Dict[str, Any]:
    card_lines: List[str] = []
    versus_lines: List[str] = []
    openers: List[Dict[str, str]] = []
    sec = ""

    if M20_PROMPTS_TXT.exists():
        for raw in M20_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[CARD_SYSTEM_PROMPT]" in up:
                    sec = "CARD"
                elif "[VERSUS_SYSTEM_PROMPT]" in up:
                    sec = "VS"
                elif "[OPENER_STYLES]" in up:
                    sec = "OP"
                continue
            if sec == "CARD":
                card_lines.append(raw)
            elif sec == "VS":
                versus_lines.append(raw)
            elif sec == "OP" and "=>" in s:
                oid, guide = [x.strip() for x in s.split("=>", 1)]
                if oid and guide:
                    openers.append({"opener_id": oid, "guide": guide})

    if not openers:
        openers = [
            {
                "opener_id": "OP01_SUASANA_TERUS",
                "guide": "Terus gambarkan suasana atau detik kecil hari ini dengan bahasa yang hidup dan bersahaja.",
            }
        ]

    return {
        "card_system": "\n".join(card_lines).strip(),
        "versus_system": "\n".join(versus_lines).strip(),
        "openers": openers,
    }


def load_m20_sources_txt() -> Dict[str, Any]:
    chill_subs: List[str] = []
    versus_subs: List[str] = []
    malaysia_themes: List[Dict[str, Any]] = []
    versus_polls: List[Dict[str, str]] = []
    sec = ""

    if M20_SOURCES_TXT.exists():
        for raw in M20_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[REDDIT_CHILL_SUBREDDITS]" in up:
                    sec = "SUB_CHILL"
                elif "[REDDIT_VERSUS_SUBREDDITS]" in up:
                    sec = "SUB_VS"
                elif "[MALAYSIA_THEMES_30]" in up:
                    sec = "MY_30"
                elif "[VERSUS_POLLS_24]" in up:
                    sec = "VS_24"
                continue

            if sec == "SUB_CHILL":
                for tok in s.split(","):
                    t = tok.strip()
                    if t and t not in chill_subs:
                        chill_subs.append(t)
            elif sec == "SUB_VS":
                for tok in s.split(","):
                    t = tok.strip()
                    if t and t not in versus_subs:
                        versus_subs.append(t)
            elif sec == "MY_30" and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 6:
                    malaysia_themes.append(
                        {
                            "topic_id": parts[0],
                            "category": parts[1],
                            "hashtags": parts[2],
                            "prompt_angle": parts[3],
                            "facts": parts[4],
                            "unsplash_categories": [c.strip() for c in parts[5].split(",") if c.strip()],
                        }
                    )
            elif sec == "VS_24" and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 4:
                    versus_polls.append(
                        {
                            "vs_id": parts[0],
                            "question": parts[1],
                            "option_a": parts[2],
                            "option_b": parts[3],
                        }
                    )

    if not chill_subs:
        chill_subs = ["nostalgia", "2000sNostalgia", "CozyPlaces", "CasualConversation", "malaysia", "raining", "ps2"]
    if not versus_subs:
        versus_subs = ["WouldYouRather", "AskReddit", "CasualConversation", "malaysia"]
    if not malaysia_themes:
        malaysia_themes = [
            {
                "topic_id": "LIFE_KOPI_REHAT",
                "category": "GAYA_HIDUP_SANTAI",
                "hashtags": "#KopiMalaysia #SantaiSekejap #Story24Jam",
                "prompt_angle": "Nikmat secawan kopi panas atau teh tarik kaw waktu rehat untuk segarkan semula kepala.",
                "facts": "Secawan kopi panas di kedai kopi tempatan menjadi terapi ringkas waktu rehat.",
                "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
            }
        ]
    if not versus_polls:
        versus_polls = [
            {
                "vs_id": "VS_KOPI_TEH",
                "question": "Waktu santai macam ni, korang geng mana satu?",
                "option_a": "KOPI PANAS KAW",
                "option_b": "TEH TARIK AIS",
            }
        ]

    return {
        "chill_subreddits": chill_subs,
        "versus_subreddits": versus_subs,
        "malaysia_themes": malaysia_themes,
        "versus_polls": versus_polls,
    }


def load_m20_guard_txt() -> Dict[str, Any]:
    cap_tpls: List[str] = []
    vs_tpls: List[str] = []
    emoji_pairs: List[Tuple[str, str]] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: Set[str] = set()
    sec = ""

    if M20_GUARD_TXT.exists():
        for raw in M20_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[CAPTION_TEMPLATES]" in up:
                    sec = "CAP"
                elif "[VERSUS_CAPTION_TEMPLATES]" in up:
                    sec = "VS_CAP"
                elif "[EMOJI_PAIRS]" in up:
                    sec = "EMOJI"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                elif "[FORBIDDEN_TOKENS]" in up:
                    sec = "FORBID"
                continue

            unesc = s.replace("\\n", "\n")
            if sec == "CAP":
                cap_tpls.append(unesc)
            elif sec == "VS_CAP":
                vs_tpls.append(unesc)
            elif sec == "EMOJI" and "|" in s:
                ea, eb = [x.strip() for x in s.split("|", 1)]
                if ea and eb:
                    emoji_pairs.append((ea, eb))
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "FORBID":
                for tok in s.split(","):
                    t_clean = tok.strip().lower()
                    if t_clean:
                        forbidden.add(t_clean)

    m06_guard = PROMPTS_DIR / "m06_bm_guard.txt"
    if m06_guard.exists():
        g_sec = ""
        for raw in m06_guard.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[PHRASE_FIXES]" in up:
                    g_sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    g_sec = "WORD"
                elif "[FORBIDDEN_TOKENS]" in up:
                    g_sec = "FORBID"
                continue
            if g_sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\\b{re.escape(k)}\\b", re.IGNORECASE), v))
            elif g_sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\\b{re.escape(k)}\\b", re.IGNORECASE), v))
            elif g_sec == "FORBID":
                for tok in s.split(","):
                    t_clean = tok.strip().lower()
                    if t_clean:
                        forbidden.add(t_clean)

    if not cap_tpls:
        cap_tpls = ["{em_a} {card_text} {em_b}\n\n🎵 {music_title} ({music_vibe})\n{hashtags}"]
    if not vs_tpls:
        vs_tpls = ["{em_a} {question}\nA: {option_a} | B: {option_b} {em_b}\n\nBalas A atau B kat bawah! #PilihManaSatu #SantaiMalaysia #Story24Jam"]
    if not emoji_pairs:
        emoji_pairs = [("☕", "✨"), ("🌧️", "🎧"), ("🎶", "🌙"), ("🕹️", "💫")]

    return {
        "caption_templates": cap_tpls,
        "versus_templates": vs_tpls,
        "emoji_pairs": emoji_pairs,
        "phrases": phrases,
        "words": words,
        "forbidden": forbidden,
    }


GUARD_BUNDLE = load_m20_guard_txt()


def normalize_mojibake(text: str) -> str:
    if not text:
        return ""
    fixes = {
        "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"', "â€": '"',
        "â€“": "-", "â€”": "-", "â€¦": "...",
        "’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "...",
    }
    out = html.unescape(text).replace("\xa0", " ")
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def clean_card_bm_text(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = normalize_mojibake(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:story|nota|kapsyen|status|hasil|output|ayat|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()

    for pat, rep in GUARD_BUNDLE["phrases"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
    for pat, rep in GUARD_BUNDLE["words"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)

    txt = re.sub(r"\b(?:aku|saya)\b", lambda m: _preserve_case(m.group(0), self_ref), txt, flags=re.IGNORECASE)
    txt = re.sub(r"\b([A-Za-z]{4,})ku\b", lambda m: f"{m.group(1)} {self_ref}", txt, flags=re.IGNORECASE)
    txt = re.sub(r"[^\x20-\x7E]", "", txt)
    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def count_bm_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9'-]+", text or ""))


def trim_to_word_budget(text: str, max_words: int = CARD_TEXT_MAX_WORDS, min_words: int = 26) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if count_bm_words(cleaned) <= max_words:
        return cleaned
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    acc: List[str] = []
    total_w = 0
    for sent in sentences:
        sw = count_bm_words(sent)
        if total_w + sw <= max_words:
            acc.append(sent)
            total_w += sw
        else:
            break
    if acc and total_w >= min_words:
        return " ".join(acc).strip()
    words = cleaned.split(" ")[:max_words]
    cut = " ".join(words).rstrip(",;:-")
    return cut if cut.endswith((".", "!", "?")) else f"{cut}."


def validate_card_bm_text(text: str, forbidden_time_re: str) -> Tuple[bool, str]:
    w_count = count_bm_words(text)
    if not text or w_count < CARD_TEXT_MIN_WORDS or w_count > CARD_TEXT_MAX_WORDS:
        return False, f"BILANGAN_PERKATAAN_LUAR_JULAT:{w_count}"
    if text[-1] not in ".!?":
        return False, "TIADA_TANDA_NOKTAH"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"
    if re.search(forbidden_time_re, text.lower()):
        return False, "WAKTU_BERCANGGAH"
    if _RE_SAD_BM_STORY.search(text):
        return False, "NADA_SEDIH_DITOLAK"
    tokens = re.findall(r"[A-Za-z]+", text.lower())
    freq: Dict[str, int] = {}
    for tok in tokens:
        if tok in GUARD_BUNDLE["forbidden"]:
            return False, f"PERKATAAN_DITOLAK:{tok}"
        if len(tok) >= 4:
            freq[tok] = freq.get(tok, 0) + 1
            if freq[tok] > 3:
                return False, f"ULANGAN_KATA:{tok}"
    return True, "OK"


# ==============================================================================
# 3. ANALISIS AUDIO LIBROSA & PEMILIHAN KLIP 50/50 (PERMULAAN VS PERTENGAHAN)
# ==============================================================================
def _resolve_ffmpeg() -> str:
    try:
        iio = importlib.import_module("imageio_ffmpeg")
        exe = str(iio.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    sys_exe = shutil.which("ffmpeg")
    if sys_exe:
        return sys_exe
    raise FileNotFoundError("Binari FFmpeg tidak ditemui.")


def _probe_audio_duration_sec(audio_path: Path) -> float:
    ffprobe_exe = shutil.which("ffprobe")
    if ffprobe_exe:
        try:
            cmd = [
                ffprobe_exe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                val = float(res.stdout.strip())
                if val > 1.0:
                    return val
        except Exception:
            pass
    try:
        ffmpeg_exe = _resolve_ffmpeg()
        res2 = subprocess.run([ffmpeg_exe, "-i", str(audio_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res2.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 60.0


def _classify_music_vibe_32(
    bpm: float,
    centroid_hz: float = 1800.0,
    rms_energy: float = 0.08,
    rolloff_hz: float = 3600.0,
    onset_mean: float = 1.1,
    track_title: str = "",
) -> str:
    """Mengelaskan 32 variasi Vibe muzik berdasarkan BPM, spektrum frekuensi, tenaga RMS & dinamik ketukan."""
    bpm_int = int(round(bpm))
    is_bright = centroid_hz >= 1950.0 or rolloff_hz >= 4100.0
    is_punchy = rms_energy >= 0.085 or onset_mean >= 1.25

    if bpm < 80.0:
        pool = (
            [
                "Melodi Akustik Perlahan & Angin Petang",
                "Alunan Klasik Nostalgia & Memori Silam",
                "Sentuhan Piano Lembut & Langit Senja",
                "Petikan Hening Pagi & Embun Desa",
            ]
            if is_bright
            else [
                "Alunan Hening Malam & Terapi Minda Tenang",
                "Suasana Sunyi Hujan Renyai & Damai Jiwa",
                "Gema Malam Lengang & Refleksi Diri",
                "Nafas Tenang Lewat Malam & Ruang Sunyi",
            ]
        )
    elif bpm < 95.0:
        pool = (
            [
                "Petikan Gitar Santai & Udara Pagi Nyaman",
                "Alunan Santai Lepas Kerja & Lega Fikiran",
                "Melodi Damai Desa & Suasana Kampung",
                "Irama Ringan Minum Petang & Angin Sepoi",
            ]
            if is_bright
            else [
                "Rentak Lo-Fi Hangat & Kopi Panas Santai",
                "Alunan Vinyl Klasik & Suasana Ruang Tamu",
                "Groove Malam Tenang & Lampu Kota",
                "Sentuhan Analog Hangat & Nostalgia 2000-an",
            ]
        )
    elif bpm < 110.0:
        if is_bright and is_punchy:
            pool = [
                "Harmoni Akustik Segar & Mood Positif",
                "Alunan Pemanduan Santai Balik Kampung",
                "Melodi Ceria Ringan & Langkah Tenang",
                "Rentak Pagi Cerah & Semangat Baharu",
            ]
        elif is_bright:
            pool = [
                "Alunan Sederhana Santai & Harmoni Ruang",
                "Irama Santai Petang & Secawan Teh Tarik",
                "Sentuhan Melodi Klasik & Fikiran Lapang",
                "Alunan Tenang Hujung Minggu & Rehat Minda",
            ]
        else:
            pool = [
                "Rentak Santai Lepak Mamak & Borak Lama",
                "Groove Retro 2000-an & Kenangan Sekolah",
                "Alunan Bass Hangat & Suasana Santai",
                "Irama Klasik Ruang Tamu & TV Kotak",
            ]
    elif bpm < 128.0:
        pool = (
            [
                "Rentak Segar Positif & Mood Santai",
                "Irama Ceria Hujung Minggu & Senyuman",
                "Melodi Rancak Ringan & Tenaga Pagi",
                "Harmoni Cerah & Langkah Penuh Yakin",
            ]
            if is_bright
            else [
                "Rentak Funky Retro & Aura Nostalgia Hidup",
                "Groove Bandar Malam & Semangat Baharu",
                "Irama Moden Santai & Rentak Konsisten",
                "Sentuhan Synth Klasik & Memori Arked",
            ]
        )
    else:
        pool = (
            [
                "Rentak Rancak Bertenaga & Semangat Membara",
                "Irama Laju Penuh Gaya & Mood Aktif",
            ]
            if is_bright
            else [
                "Rentak Arked Klasik & Adrenalin Era 2000-an",
                "Beat Sintetik Bertenaga & Nostalgia Hidup",
            ]
        )

    seed_key = f"{track_title.lower()}_{bpm_int}_{int(centroid_hz)}_{int(rolloff_hz)}"
    idx = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return f"{pool[idx]} ({bpm_int} BPM)"


def analyze_audio_with_librosa(
    audio_path: Path,
    work_dir: Path,
    clip_start_sec: float = 0.0,
    track_title: str = "",
) -> Tuple[float, int, str]:
    """Mengesan BPM sebenar, ketukan rentak, spektrum frekuensi, rolloff, onset & Vibe via FFmpeg + Librosa."""
    try:
        librosa: Any = importlib.import_module("librosa")
        np: Any = importlib.import_module("numpy")
        ffmpeg_exe = _resolve_ffmpeg()
        work_dir.mkdir(parents=True, exist_ok=True)
        probe_wav = work_dir / f"m20_probe_{int(time.time() * 1000)}.wav"
        cmd = [
            ffmpeg_exe, "-y",
            "-ss", f"{max(0.0, clip_start_sec):.2f}",
            "-i", str(audio_path),
            "-t", "25",
            "-vn", "-ac", "1", "-ar", "22050",
            str(probe_wav),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and probe_wav.exists() and probe_wav.stat().st_size > 2000:
            y, sr = librosa.load(str(probe_wav), sr=22050)
            tempo_raw, beats = librosa.beat.beat_track(y=y, sr=sr)
            bpm_val = float(np.asarray(tempo_raw).reshape(-1)[0]) if np.size(tempo_raw) > 0 else 96.0
            if bpm_val <= 10.0:
                bpm_val = 96.0
            bpm_rounded = round(bpm_val, 1)
            beat_count = int(len(beats))

            cent_arr = librosa.feature.spectral_centroid(y=y, sr=sr)
            rms_arr = librosa.feature.rms(y=y)
            roll_arr = librosa.feature.spectral_rolloff(y=y, sr=sr)
            onset_env = librosa.onset.onset_strength(y=y, sr=sr)

            centroid_hz = float(np.mean(cent_arr)) if np.size(cent_arr) > 0 else 1800.0
            rms_energy = float(np.mean(rms_arr)) if np.size(rms_arr) > 0 else 0.08
            rolloff_hz = float(np.mean(roll_arr)) if np.size(roll_arr) > 0 else 3600.0
            onset_mean = float(np.mean(onset_env)) if np.size(onset_env) > 0 else 1.1

            probe_wav.unlink(missing_ok=True)
            vibe_label = _classify_music_vibe_32(
                bpm=bpm_rounded,
                centroid_hz=centroid_hz,
                rms_energy=rms_energy,
                rolloff_hz=rolloff_hz,
                onset_mean=onset_mean,
                track_title=track_title or audio_path.stem,
            )
            return bpm_rounded, beat_count, vibe_label
    except Exception:
        pass
    return 96.0, 48, _classify_music_vibe_32(96.0, track_title=track_title or audio_path.stem)


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA EKSKLUSIF (`data/ps2_mastodon_stories_history.db`)
# ==============================================================================
def _clean_wal(db_path: Path) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


class MastodonStoriesBrain:
    def __init__(self, db_path: Path = MASTODON_STORIES_DB_PATH, split_limit_bytes: int = DB_MAX_SPLIT_BYTES) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.split_limit_bytes = split_limit_bytes
        self._init_db()
        self._split_if_exceeds_30mb()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_stories_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    visual_style TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    idea_origin TEXT NOT NULL,
                    source_id TEXT DEFAULT '',
                    topic_category TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    ocr_used INTEGER DEFAULT 0,
                    card_text TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    music_filename TEXT NOT NULL,
                    music_title TEXT NOT NULL,
                    music_bpm REAL DEFAULT 0.0,
                    music_vibe TEXT DEFAULT '',
                    clip_start_sec REAL DEFAULT 0.0,
                    unsplash_photo_id TEXT DEFAULT '',
                    mastodon_status_id TEXT DEFAULT '',
                    mastodon_status_url TEXT DEFAULT '',
                    lifecycle_status TEXT NOT NULL DEFAULT 'ACTIVE_24H',
                    checked_at_iso TEXT DEFAULT '',
                    engagement_summary TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msh_epoch ON mastodon_stories_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msh_status ON mastodon_stories_history(lifecycle_status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msh_src ON mastodon_stories_history(source_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_library_catalog (
                    filename TEXT PRIMARY KEY,
                    clean_title TEXT NOT NULL,
                    file_size_bytes INTEGER DEFAULT 0,
                    duration_sec REAL DEFAULT 0.0,
                    times_used INTEGER NOT NULL DEFAULT 0,
                    last_used_epoch INTEGER NOT NULL DEFAULT 0,
                    last_used_iso TEXT DEFAULT '',
                    bpm REAL DEFAULT 0.0,
                    vibe_label TEXT DEFAULT ''
                )
                """
            )
            m_cols = {r[1] for r in conn.execute("PRAGMA table_info(music_library_catalog)").fetchall()}
            for cname, cdef in (
                ("duration_sec", "REAL DEFAULT 0.0"),
                ("bpm", "REAL DEFAULT 0.0"),
                ("vibe_label", "TEXT DEFAULT ''"),
            ):
                if cname not in m_cols:
                    conn.execute(f"ALTER TABLE music_library_catalog ADD COLUMN {cname} {cdef}")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def _next_split_archive_path(self) -> Path:
        stem = self.db_path.stem
        parent = self.db_path.parent
        idx = 1
        while True:
            cand = parent / f"{stem}_part{idx:02d}.db"
            if not cand.exists():
                return cand
            idx += 1

    def _split_if_exceeds_30mb(self) -> None:
        _clean_wal(self.db_path)
        if not self.db_path.exists() or self.db_path.stat().st_size < self.split_limit_bytes:
            return
        archive_path = self._next_split_archive_path()
        conn = sqlite3.connect(str(self.db_path))
        try:
            total_rows = int(conn.execute("SELECT COUNT(*) FROM mastodon_stories_history").fetchone()[0])
            if total_rows <= 25:
                return
            cutoff_row = conn.execute(
                "SELECT id FROM mastodon_stories_history ORDER BY id DESC LIMIT 1 OFFSET 24"
            ).fetchone()
            if not cutoff_row:
                return
            cutoff_id = int(cutoff_row[0])

            arc_conn = sqlite3.connect(str(archive_path))
            try:
                schema_sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='mastodon_stories_history'"
                ).fetchone()[0]
                arc_conn.execute(schema_sql)
                cols = [
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(mastodon_stories_history)").fetchall()
                    if str(r[1]) != "id"
                ]
                cols_sql = ", ".join(cols)
                placeholders = ", ".join(["?"] * len(cols))
                old_rows = conn.execute(
                    f"SELECT {cols_sql} FROM mastodon_stories_history WHERE id < ? ORDER BY id ASC",
                    (cutoff_id,),
                ).fetchall()
                if old_rows:
                    arc_conn.executemany(
                        f"INSERT INTO mastodon_stories_history ({cols_sql}) VALUES ({placeholders})",
                        old_rows,
                    )
                    arc_conn.commit()
                    conn.execute("DELETE FROM mastodon_stories_history WHERE id < ?", (cutoff_id,))
                    conn.commit()
            finally:
                arc_conn.close()
            conn.execute("VACUUM;")
            conn.commit()
            console.print(f"[cyan]📦 DB M20 melebihi 30MB: rekod lama diarkibkan ke {archive_path.name}.[/cyan]")
        finally:
            conn.close()
        _clean_wal(self.db_path)
        _clean_wal(archive_path)

    def get_recent_stories(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM mastodon_stories_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def is_source_used(self, source_id: str, now_epoch: int) -> bool:
        if not source_id:
            return False
        try:
            dup, _ = ps2art_redis.is_duplicate_fingerprint(f"m20_src:{source_id}")
            if dup:
                return True
        except Exception:
            pass
        cutoff = now_epoch - (60 * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT id FROM mastodon_stories_history WHERE source_id = ? AND posted_epoch > ? LIMIT 1",
                (source_id, cutoff),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def is_story_duplicate(self, card_text: str, recent: List[Dict[str, Any]], now_epoch: int) -> bool:
        norm = re.sub(r"\s+", " ", card_text.strip().lower())
        s_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        try:
            dup, _ = ps2art_redis.is_duplicate_fingerprint(f"m20_hash:{s_hash}")
            if dup:
                return True
        except Exception:
            pass
        cand_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", norm))
        for r in recent:
            if str(r.get("story_hash") or "") == s_hash:
                return True
            prev = re.sub(r"\s+", " ", str(r.get("card_text") or "").strip().lower())
            prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev))
            if cand_tokens and prev_tokens:
                jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
                age_days = max(0.0, (now_epoch - int(r.get("posted_epoch") or 0)) / 86400.0)
                if jaccard >= 0.80 and age_days < 14.0:
                    return True
        return False

    def get_expired_active_stories(self, now_epoch: int) -> List[Dict[str, Any]]:
        cutoff = now_epoch - STORY_EXPIRY_SECONDS
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM mastodon_stories_history
                WHERE lifecycle_status = 'ACTIVE_24H'
                  AND mastodon_status_id != ''
                  AND mastodon_status_id != 'DRY_RUN'
                  AND posted_epoch <= ?
                ORDER BY posted_epoch ASC
                """,
                (cutoff,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_lifecycle_status(
        self,
        row_id: int,
        new_status: str,
        checked_at_iso: str,
        engagement_summary: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                UPDATE mastodon_stories_history
                SET lifecycle_status = ?,
                    checked_at_iso = ?,
                    engagement_summary = ?
                WHERE id = ?
                """,
                (new_status, checked_at_iso, engagement_summary, row_id),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def pick_fair_music_track(self) -> Dict[str, Any]:
        """
        Menggilirkan 200+ trek muzik secara adil (Redis 10-akaun + DB tempatan)
        dengan pilihan 50% permulaan lagu vs 50% pertengahan lagu (semakan durasi ffprobe).
        """
        supported_exts = {".mp4", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"}
        all_files: List[Path] = []
        if MUSIC_DIR.exists():
            all_files = sorted(
                [f for f in MUSIC_DIR.rglob("*") if f.is_file() and f.suffix.lower() in supported_exts]
            )

        if not all_files:
            return {
                "filename": "silent_fallback.mp3",
                "file_path": "",
                "title": "Chill Instrumental",
                "bpm": 96.0,
                "beat_count": 48,
                "vibe": _classify_music_vibe_32(96.0),
                "clip_start_sec": 0.0,
                "clip_mode": "START_0S",
                "total_library_tracks": 0,
            }

        file_map: Dict[str, Path] = {f.name: f for f in all_files}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            for f in all_files:
                c_title = re.sub(r"[_-]+", " ", f.stem).strip()
                c_title = re.sub(r"\s+", " ", c_title)[:42] or "Retro Chill"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO music_library_catalog (
                        filename, clean_title, file_size_bytes, times_used, last_used_epoch, last_used_iso
                    ) VALUES (?, ?, ?, 0, 0, '')
                    """,
                    (f.name, c_title, f.stat().st_size),
                )
            conn.commit()

            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM music_library_catalog ORDER BY times_used ASC, last_used_epoch ASC"
                ).fetchall()
                if str(r["filename"]) in file_map
            ]
        finally:
            conn.close()
        _clean_wal(self.db_path)

        min_used = min(int(r["times_used"]) for r in rows)
        lowest_pool = [r for r in rows if int(r["times_used"]) <= min_used]
        candidate_names = [str(r["filename"]) for r in lowest_pool]
        picked_name = ps2art_redis.pick_least_used_item(
            pool_name="m20_music_tracks",
            candidate_ids=candidate_names,
            exclude_ids=[],
        )
        picked_row = next(
            (r for r in lowest_pool if str(r["filename"]) == picked_name),
            random.choice(lowest_pool),
        )
        chosen_file = file_map[str(picked_row["filename"])]
        clean_title = str(picked_row["clean_title"])

        dur_sec = float(picked_row.get("duration_sec") or 0.0)
        if dur_sec <= 1.0:
            dur_sec = _probe_audio_duration_sec(chosen_file)

        # 50% permulaan lagu (0.0s) vs 50% pertengahan lagu yang selamat
        clip_start_sec = 0.0
        clip_mode = "START_0S"
        if dur_sec > (STORY_DURATION_SEC + 12.0) and random.random() < 0.50:
            max_offset = max(5.0, dur_sec - STORY_DURATION_SEC - 4.0)
            min_offset = min(10.0, max_offset * 0.35)
            clip_start_sec = round(random.uniform(min_offset, max_offset), 1)
            clip_mode = f"MID_SONG_{clip_start_sec:.1f}S"

        bpm_val, beat_count, vibe_str = analyze_audio_with_librosa(
            chosen_file,
            WORK_DIR,
            clip_start_sec=clip_start_sec,
            track_title=clean_title,
        )

        conn_u = sqlite3.connect(str(self.db_path))
        try:
            conn_u.execute(
                "UPDATE music_library_catalog SET duration_sec = ?, bpm = ?, vibe_label = ? WHERE filename = ?",
                (dur_sec, bpm_val, vibe_str, chosen_file.name),
            )
            conn_u.commit()
        finally:
            conn_u.close()
        _clean_wal(self.db_path)

        console.print(
            f"[cyan]🥁 [LIBROSA BEAT-SYNC] Tempo: {bpm_val:.1f} BPM | {beat_count} Ketukan | Klip: {clip_mode}[/cyan]"
        )
        console.print(
            f"[green]  🎵 [MUZIK TERPILIH]:[/green] '[bold white]{clean_title}[/bold white]' | "
            f"Vibe: '[yellow]{vibe_str}[/yellow]'"
        )

        return {
            "filename": chosen_file.name,
            "file_path": str(chosen_file.resolve()),
            "title": clean_title,
            "bpm": bpm_val,
            "beat_count": beat_count,
            "vibe": vibe_str,
            "clip_start_sec": clip_start_sec,
            "clip_mode": clip_mode,
            "total_library_tracks": len(rows),
        }

    def save_new_story(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO mastodon_stories_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, visual_style,
                    mood_id, idea_origin, source_id, topic_category, topic_id,
                    ocr_used, card_text, post_caption, story_hash,
                    music_filename, music_title, music_bpm, music_vibe, clip_start_sec,
                    unsplash_photo_id, mastodon_status_id, mastodon_status_url,
                    lifecycle_status, checked_at_iso, engagement_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '')
                """,
                (
                    rec["post_uid"],
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["visual_style"],
                    rec["mood_id"],
                    rec["idea_origin"],
                    rec["source_id"],
                    rec["topic_category"],
                    rec["topic_id"],
                    int(rec["ocr_used"]),
                    rec["card_text"],
                    rec["post_caption"],
                    rec["story_hash"],
                    rec["music_filename"],
                    rec["music_title"],
                    float(rec["music_bpm"]),
                    rec["music_vibe"],
                    float(rec["clip_start_sec"]),
                    rec["unsplash_photo_id"],
                    rec["mastodon_status_id"],
                    rec["mastodon_status_url"],
                    rec["lifecycle_status"],
                ),
            )
            conn.execute(
                """
                UPDATE music_library_catalog
                SET times_used = times_used + 1,
                    last_used_epoch = ?,
                    last_used_iso = ?
                WHERE filename = ?
                """,
                (rec["posted_epoch"], rec["posted_at_iso"], rec["music_filename"]),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)
        self._split_if_exceeds_30mb()

        try:
            ps2art_redis.save_published_post(
                post_uid=rec["post_uid"],
                post_meta={
                    "platform": "mastodon_story_24h",
                    "published_at": rec["posted_epoch"],
                    "idea_origin": rec["idea_origin"],
                    "source_id": rec["source_id"],
                    "topic_id": rec["topic_id"],
                    "music_filename": rec["music_filename"],
                    "mastodon_status_id": rec["mastodon_status_id"],
                },
                dedup_fingerprint=f"m20_hash:{rec['story_hash']}",
                dedup_ttl_seconds=60 * 86400,
            )
            if rec["source_id"]:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m20_src:{rec['source_id']}",
                    post_uid=rec["post_uid"],
                    ttl_seconds=60 * 86400,
                )
            ps2art_redis.increment_rotation_score("m20_music_tracks", rec["music_filename"], delta=1.0)
            ps2art_redis.increment_rotation_score("m20_mood_presets", rec["mood_id"], delta=1.0)
            if rec.get("neon_id"):
                ps2art_redis.increment_rotation_score("m20_neon_palettes", rec["neon_id"], delta=1.0)
        except Exception:
            pass


# ==============================================================================
# 5. PENARIK INSPIRASI SUBREDDIT SANTAI & NOSTALGIA (50+ SUBREDDIT + OCR M07)
# ==============================================================================
def _http_get_text(url: str, timeout: float = 14.0) -> Tuple[int, str]:
    try:
        with httpx.Client(headers=HTTP_HEADERS, follow_redirects=True, timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 200 and r.text:
                return 200, r.text
            code_1 = r.status_code
    except Exception:
        code_1 = 0
    try:
        r2 = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True)
        return r2.status_code, r2.text
    except Exception as exc:
        return code_1, str(exc)


def _extract_reddit_images_up_to_2(post_data: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    seen: Set[str] = set()

    def _add(u: Any) -> None:
        s = html.unescape(str(u or "")).strip().replace("&amp;", "&")
        if not s.startswith(("http://", "https://")):
            return
        if any(ext in s.lower() for ext in (".mp4", ".gifv", "v.redd.it")):
            return
        if s not in seen and len(urls) < 2:
            seen.add(s)
            urls.append(s)

    media_meta = post_data.get("media_metadata")
    if post_data.get("is_gallery") and isinstance(media_meta, dict):
        g_items = (post_data.get("gallery_data") or {}).get("items") or []
        ids = [it.get("media_id") for it in g_items if isinstance(it, dict) and it.get("media_id")] or list(media_meta.keys())
        for mid in ids:
            m_info = media_meta.get(mid) or {}
            if m_info.get("status") != "valid":
                continue
            previews = m_info.get("p") or []
            if isinstance(previews, list) and previews and isinstance(previews[-1], dict):
                _add(previews[-1].get("u"))
            else:
                _add((m_info.get("s") or {}).get("u"))

    direct_u = str(post_data.get("url") or "").strip()
    if any(direct_u.lower().endswith(e) for e in (".jpg", ".jpeg", ".png", ".webp")) or (
        "i.redd.it" in direct_u or "i.imgur.com" in direct_u
    ):
        _add(direct_u)

    if not urls and isinstance(post_data.get("preview"), dict):
        imgs = post_data["preview"].get("images") or []
        if imgs and isinstance(imgs[0], dict):
            res_list = imgs[0].get("resolutions") or []
            if isinstance(res_list, list) and res_list and isinstance(res_list[-1], dict):
                _add(res_list[-1].get("url"))
            else:
                _add((imgs[0].get("source") or {}).get("url"))

    return urls[:2]


def _map_subreddit_to_unsplash(sub_name: str, title: str) -> List[str]:
    blob = f"{sub_name} {title}".lower()
    if any(k in blob for k in ("rain", "raining", "storm", "night", "thenightfeeling", "nightowls")):
        return ["UNSPLASH_RAINY_NIGHT_MOOD", "UNSPLASH_NATURE_SERENITY"]
    if any(k in blob for k in ("coffee", "tea", "food", "malaysianfood", "cozy")):
        return ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NOSTALGIC_STREETS"]
    if any(k in blob for k in ("vinyl", "audiophile", "music", "chillhop", "lofi", "cassette")):
        return ["UNSPLASH_VINYL_RETRO_AUDIO"]
    if any(k in blob for k in ("ps2", "ps1", "crt", "retro", "arcade", "gameboy", "psp", "handheld", "snes")):
        return ["UNSPLASH_RETRO_GAMING", "UNSPLASH_ARCADE_CRT"]
    if any(k in blob for k in ("vaporwave", "outrun", "cyber", "liminal", "desk", "battlestation", "keyboard")):
        return ["UNSPLASH_CYBER_NEON_CITY", "UNSPLASH_DESK_SETUP_RGB"]
    return ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_NATURE_SERENITY"]


def fetch_chill_reddit_inspiration(
    brain: MastodonStoriesBrain,
    sources_cfg: Dict[str, Any],
    now_epoch: int,
    for_versus: bool = False,
) -> Optional[Dict[str, Any]]:
    sub_pool = list(sources_cfg["versus_subreddits"] if for_versus else sources_cfg["chill_subreddits"])
    random.shuffle(sub_pool)
    sample_subs = sub_pool[:10]
    candidates: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    def _ingest(p: Dict[str, Any]) -> None:
        pid = str(p.get("id") or "").strip()
        title = normalize_mojibake(str(p.get("title") or ""))
        author = str(p.get("author") or "").strip()
        if not pid or not title or len(title) < 12 or pid in seen_ids:
            return
        if p.get("over_18") or p.get("stickied") or author in ("[deleted]", "AutoModerator"):
            return
        if _RE_SENSITIVE_TOPIC.search(title):
            return
        src_id = f"m20_reddit_{pid}"
        if brain.is_source_used(src_id, now_epoch):
            return
        seen_ids.add(pid)
        sub = str(p.get("subreddit") or sample_subs[0])
        candidates.append(
            {
                "source_id": src_id,
                "subreddit": sub,
                "title": title[:220],
                "score": int(p.get("score") or 0),
                "image_urls": _extract_reddit_images_up_to_2(p),
            }
        )

    for sub in sample_subs[:5]:
        u = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub}&limit=10&sort=desc"
        code, body = _http_get_text(u, timeout=12.0)
        if code == 200 and body:
            try:
                for it in json.loads(body).get("data", []):
                    if isinstance(it, dict):
                        _ingest(it)
            except Exception:
                pass
        time.sleep(0.15)

    if len(candidates) < 4:
        multi = "+".join(sample_subs[:8])
        for u in (
            f"https://www.reddit.com/r/{multi}/hot.json?limit=25&raw_json=1",
            f"https://old.reddit.com/r/{multi}/hot.json?limit=25&raw_json=1",
        ):
            code, body = _http_get_text(u, timeout=12.0)
            if code == 200 and body:
                try:
                    for ch in json.loads(body).get("data", {}).get("children", []):
                        d = ch.get("data")
                        if isinstance(d, dict):
                            _ingest(d)
                except Exception:
                    pass
            if candidates:
                break

    if not candidates:
        return None

    chosen = random.choice(candidates[: min(12, len(candidates))])
    ocr_summary = ""
    ocr_used = 0

    if chosen["image_urls"]:
        console.print(
            f"[cyan]🔍 M07 OCR membaca {len(chosen['image_urls'])} gambar inspirasi r/{chosen['subreddit']} "
            "(384px, 2500 tok, 1 gambar/proses)...[/cyan]"
        )
        ocr_res = mastodon_vision_ocr.analyze_images_up_to_2(
            image_sources=chosen["image_urls"],
            topic_hint=chosen["title"],
            temp_work_dir=OCR_WORK_DIR,
            auto_unload=True,
        )
        ocr_summary = str(ocr_res.get("ocr_summary") or "").strip()
        if ocr_summary:
            ocr_used = 1
        for tmp_f in OCR_WORK_DIR.glob("m07_ocr384_*.jpg"):
            tmp_f.unlink(missing_ok=True)

    raw_sub = re.sub(r"[^A-Za-z0-9]", "", chosen["subreddit"])
    sub_tag = raw_sub.upper() if raw_sub.lower() in ("ps2", "ps1", "psp", "crt") else raw_sub[:1].upper() + raw_sub[1:]
    extra_tag = f"#{sub_tag}" if sub_tag and len(sub_tag) <= 16 else "#Nostalgia2000an"

    return {
        "idea_origin": "REDDIT_CHILL_SUBREDDIT",
        "source_id": chosen["source_id"],
        "topic_id": f"REDDIT_{chosen['subreddit'].upper()}",
        "category": "INSPIRASI_KOMUNITI",
        "hashtags": f"#SantaiMalaysia #Story24Jam {extra_tag}",
        "prompt_angle": f"Inspirasi daripada r/{chosen['subreddit']}: {chosen['title']}",
        "facts": ocr_summary if ocr_summary else f"Suasana santai & nostalgia daripada komuniti r/{chosen['subreddit']}.",
        "unsplash_categories": _map_subreddit_to_unsplash(chosen["subreddit"], chosen["title"]),
        "ocr_used": ocr_used,
        "subreddit": chosen["subreddit"],
    }


# ==============================================================================
# 6. KONTEKS MASA MALAYSIA (MYT) & PALET WARNA DINAMIK
# ==============================================================================
def get_malaysia_season_context(month_num: int) -> Tuple[str, str]:
    """Mengembalikan nama musim rasmi & ringkas di Malaysia berdasarkan bulan semasa."""
    if month_num in (11, 12, 1, 2, 3):
        return (
            "Musim Monsun Timur Laut (Musim Hujan, Mendung Nyaman & Angin Sejuk)",
            "Monsun Timur Laut (Musim Hujan)",
        )
    if month_num in (4, 10):
        return (
            "Musim Peralihan Monsun (Pagi Cerah & Hujan Renyai Pada Waktu Petang)",
            "Peralihan Monsun",
        )
    return (
        "Musim Monsun Barat Daya (Cuaca Cerah, Hangat & Berangin Sepoi)",
        "Monsun Barat Daya (Cuaca Cerah)",
    )


def get_dynamic_myt_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    wd = now.weekday()
    hour = now.hour
    day_type = "Hujung Minggu" if wd in (5, 6) else "Hari Bekerja"
    season_name, season_short = get_malaysia_season_context(now.month)

    if 5 <= hour < 12:
        period = "Pagi"
        badge = "SALAM PAGI MALAYSIA"
        forbidden_re = (
            r"\b(tengah hari ni|petang ni|petang tadi|selamat petang|malam ni|malam ini|malam tadi|"
            r"tengah malam|selamat malam|tidur nyenyak|mata mula berat|lewat malam)\b"
        )
        palette = {"bg_top": (28, 42, 68), "bg_bottom": (146, 86, 56), "accent": (255, 198, 108), "card_bg": (20, 28, 44)}
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        badge = "REHAT TENGAH HARI"
        forbidden_re = (
            r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|petang ini|selamat petang|"
            r"malam ni|malam ini|malam tadi|tengah malam|selamat malam|tidur nyenyak|mata mula berat|lewat malam)\b"
        )
        palette = {"bg_top": (18, 66, 82), "bg_bottom": (38, 118, 122), "accent": (124, 240, 214), "card_bg": (14, 38, 48)}
    elif 15 <= hour < 19:
        period = "Petang"
        badge = "SANTAI PETANG"
        forbidden_re = (
            r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|"
            r"malam ni|malam ini|tengah malam|selamat malam|tidur nyenyak|mata mula berat|lewat malam)\b"
        )
        palette = {"bg_top": (48, 32, 72), "bg_bottom": (166, 74, 88), "accent": (255, 174, 138), "card_bg": (28, 20, 44)}
    elif 19 <= hour < 23:
        period = "Malam"
        badge = "MOOD MALAM"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|selamat petang|tengah malam ni)\b"
        palette = {"bg_top": (16, 22, 54), "bg_bottom": (64, 30, 102), "accent": (118, 206, 255), "card_bg": (14, 18, 38)}
    else:
        period = "Lewat Malam"
        badge = "LEWAT MALAM"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi|selamat petang)\b"
        palette = {"bg_top": (10, 14, 32), "bg_bottom": (26, 36, 68), "accent": (144, 184, 255), "card_bg": (10, 14, 26)}

    ts_display = f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | {now.strftime('%I:%M %p')} MYT"
    short_header = f"{days_bm[wd].upper()} \u2022 {now.day:02d} {months_bm[now.month - 1][:3].upper()} \u2022 {now.strftime('%I:%M %p')}"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "hour": hour,
        "weekday": wd,
        "day_type": day_type,
        "period": period,
        "season_name": season_name,
        "season_short": season_short,
        "badge": badge,
        "forbidden_regex": forbidden_re,
        "timestamp_display": ts_display,
        "short_header": short_header,
        "palette": palette,
    }


def filter_malaysia_themes_by_time(
    themes: List[Dict[str, Any]],
    cal_ctx: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Menapis tema Malaysia yang terikat pada jam atau hari tertentu supaya sentiasa selaras dengan waktu semasa."""
    hour_now = int(cal_ctx.get("hour", 12))
    wd_now = int(cal_ctx.get("weekday", 0))
    time_windows: Dict[str, Tuple[int, ...]] = {
        "LIFE_BANGUN_AWAL": tuple(range(5, 11)),
        "LIFE_MINUM_PETANG": tuple(range(14, 19)),
        "LIFE_LEPAS_KERJA": tuple(range(17, 24)),
        "LIFE_KETENANGAN_MALAM": (19, 20, 21, 22, 23, 0, 1, 2, 3),
        "LIFE_LAMPU_BANDAR_MALAM": (19, 20, 21, 22, 23, 0, 1, 2, 3),
        "LIFE_TIDUR_TENANG": (21, 22, 23, 0, 1, 2, 3),
    }
    filtered: List[Dict[str, Any]] = []
    for item in themes:
        tid = str(item.get("topic_id") or "")
        if tid in time_windows and hour_now not in time_windows[tid]:
            continue
        if tid == "LIFE_HUJUNG_MINGGU" and wd_now not in (4, 5, 6):
            continue
        filtered.append(item)
    return filtered or themes


def apply_dynamic_neon_palette(cal_ctx: Dict[str, Any], recent: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Memilih warna garisan & tema neon berbeza bagi setiap hantaran Story."""
    recent_neons = [str(r.get("neon_id") or "") for r in recent[:4] if r.get("neon_id")]
    avail = [p for p in NEON_CARD_PALETTES if p["neon_id"] not in recent_neons] or NEON_CARD_PALETTES
    by_id = {str(p["neon_id"]): p for p in avail}
    picked_id = ps2art_redis.pick_least_used_item(
        pool_name="m20_neon_palettes",
        candidate_ids=list(by_id.keys()),
        exclude_ids=recent_neons,
    )
    chosen_neon = by_id.get(picked_id or "", random.choice(avail))
    cal_ctx["neon_id"] = chosen_neon["neon_id"]
    cal_ctx["neon_name"] = chosen_neon["neon_name"]
    cal_ctx["palette"] = {
        "bg_top": chosen_neon["bg_top"],
        "bg_bottom": chosen_neon["bg_bottom"],
        "accent": chosen_neon["accent"],
        "glow": chosen_neon["glow"],
        "card_bg": chosen_neon["card_bg"],
    }
    return chosen_neon


# ==============================================================================
# 7. PENARIK FOTO UNSPLASH PANTAS + PENAPIS WAJAH OPENCV
# ==============================================================================
def _detect_front_face_opencv(image_path: Path) -> bool:
    try:
        cv2: Any = importlib.import_module("cv2")
        cascade_dir = getattr(getattr(cv2, "data", None), "haarcascades", "")
        if not cascade_dir:
            return False
        face_cascade = cv2.CascadeClassifier(f"{cascade_dir}haarcascade_frontalface_default.xml")
        img = cv2.imread(str(image_path))
        if img is None:
            return False
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(48, 48))
        return len(faces) > 0
    except Exception:
        return False


def fetch_clean_unsplash_photo(
    topic_obj: Dict[str, Any],
    work_dir: Path,
    used_photo_ids: Set[str],
) -> Tuple[Optional[Dict[str, Any]], str]:
    cat_choices: List[str] = list(topic_obj.get("unsplash_categories") or ["UNSPLASH_NATURE_SERENITY"])
    chosen_cat = random.choice(cat_choices)
    cat_info = UNSPLASH_CURATED_CATEGORIES.get(chosen_cat) or UNSPLASH_CURATED_CATEGORIES["UNSPLASH_NATURE_SERENITY"]
    chosen_q = random.choice(cat_info["queries"])

    try:
        pkg = fetch_and_prepare_unsplash_photos(
            work_dir=work_dir / "unsplash_bg",
            desired_count=2,
            custom_query=chosen_q,
            force_gaming_promo=False,
            use_ai_keywords=False,
        )
    except Exception as exc:
        console.print(f"[yellow]⚠️ Gagal tarik foto Unsplash ({exc}). Beralih ke kad grafik...[/yellow]")
        return None, chosen_q

    candidates: List[Dict[str, Any]] = list(pkg.get("photos") or [])
    reserve_pool: List[Dict[str, Any]] = list(pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pkg.get("seen_ids") or []) if i)

    for _ in range(3):
        for ph in candidates:
            pid = str(ph.get("id", ""))
            local_p = Path(ph["local_path"])
            if not local_p.exists() or (pid and pid in used_photo_ids):
                continue
            if _detect_front_face_opencv(local_p):
                continue
            return ph, chosen_q

        if not reserve_pool:
            break
        candidates, reserve_pool = download_and_prepare_reserve_photos(
            reserve_candidates=reserve_pool,
            work_dir=work_dir / "unsplash_bg",
            needed_count=2,
            seen_batch_sha256=seen_shas,
            existing_ids=seen_ids,
        )

    return None, chosen_q


# ==============================================================================
# 8. ENJIN PENJANA STATELESS MODEL 4B (1 TUGASAN = 1 PANGGILAN + THINKING 3500)
# ==============================================================================
def load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(
            model_path=str(model_path),
            n_ctx=8192,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    console.print(f"[yellow]⏳ Memuat turun model dari Hugging Face ({gguf_info['hf_repo_id']})...[/yellow]")
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=8192,
        n_threads=4,
        verbose=False,
    )


def _invoke_stateless_llm_single_task(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = M20_THINKING_MAX_TOKENS,
) -> Dict[str, Any]:
    """1 tugasan = 1 panggilan terasing secara stateless dengan llm.reset() & mod thinking 2500-5000 token."""
    t0 = time.perf_counter()
    llm.reset()
    usr_msg = (
        f"{user_prompt.strip()}\n\n"
        "(Fikirkan susunan ayat Bahasa Melayu Malaysia yang paling semula jadi secara ringkas "
        "dalam <think>...</think> dahulu, kemudian terus tulis jawapan akhir sahaja selepas </think>.)"
    )
    call_kwargs: Dict[str, Any] = {
        "messages": [
            {"role": "system", "content": system_prompt.strip()},
            {"role": "user", "content": usr_msg},
        ],
        "temperature": float(mood["temperature"]),
        "top_p": float(mood["top_p"]),
        "top_k": int(mood["top_k"]),
        "repeat_penalty": float(mood["repeat_penalty"]),
        "presence_penalty": 0.02,
        "frequency_penalty": 0.02,
        "max_tokens": max_tokens,
    }
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    try:
        resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
    except TypeError:
        resp = _chat_fn(**call_kwargs)
    raw_text = str(resp["choices"][0]["message"].get("content") or "")
    elapsed = round(time.perf_counter() - t0, 2)
    return {"raw_text": raw_text, "elapsed_sec": elapsed}


def generate_story_card_and_caption(
    llm: Any,
    brain: MastodonStoriesBrain,
    visual_style: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    chosen_mood: Dict[str, Any],
    opener: Dict[str, str],
    prompts_bundle: Dict[str, Any],
    recent: List[Dict[str, Any]],
) -> Tuple[str, Optional[Dict[str, str]], str, str, Dict[str, Any]]:
    """
    Menghasilkan:
    - card_text (16-30 patah perkataan bersih untuk dilukis di atas kad 1080x1920)
    - final_versus (dict soalan + A/B jika mod undian)
    - post_caption (Kapsyen Mastodon <= 485 aksara)
    - story_hash (SHA-256)
    """
    em_a, em_b = random.choice(GUARD_BUNDLE["emoji_pairs"])
    self_ref = random.choice(["admin", "min"])

    if visual_style == "STYLE_COMMUNITY_VERSUS":
        final_vs = versus_obj
        if final_vs is None and topic_obj.get("idea_origin") == "REDDIT_CHILL_SUBREDDIT":
            sys_vs = (
                prompts_bundle["versus_system"].format(
                    self_ref=self_ref,
                    period=cal_ctx["period"],
                    season_short=cal_ctx["season_short"],
                )
                + f"\nMOOD ({chosen_mood['label']}): {chosen_mood['instruction']}"
            )
            usr_vs = (
                f"Inspirasi Topik Komuniti: {topic_obj['prompt_angle']}\n"
                f"Konteks: {topic_obj['facts']}\n\n"
                "Bina 1 undian ringan 'Pilih Mana Satu? (A vs B)' dalam Bahasa Melayu Malaysia (10 hingga 18 patah perkataan, tanpa markdown **):"
            )
            for _ in range(1, 4):
                inf_vs = _invoke_stateless_llm_single_task(
                    llm=llm,
                    system_prompt=sys_vs,
                    user_prompt=usr_vs,
                    mood=chosen_mood,
                )
                raw_clean = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", inf_vs["raw_text"], flags=re.IGNORECASE)
                raw_clean = raw_clean.replace("*", "").strip()
                q_m = re.search(r"SOALAN\s*:\s*(.+)", raw_clean, re.IGNORECASE)
                a_m = re.search(r"^A\s*:\s*(.+)", raw_clean, re.IGNORECASE | re.MULTILINE)
                b_m = re.search(r"^B\s*:\s*(.+)", raw_clean, re.IGNORECASE | re.MULTILINE)
                if q_m and a_m and b_m:
                    q_c = clean_card_bm_text(q_m.group(1), self_ref=self_ref)
                    a_c = " ".join(clean_card_bm_text(a_m.group(1), self_ref=self_ref).upper().rstrip(".?").split()[:3])
                    b_c = " ".join(clean_card_bm_text(b_m.group(1), self_ref=self_ref).upper().rstrip(".?").split()[:3])
                    if 6 <= count_bm_words(q_c) <= 20 and a_c and b_c:
                        final_vs = {
                            "vs_id": topic_obj["topic_id"],
                            "question": q_c if q_c.endswith("?") else f"{q_c}?",
                            "option_a": a_c,
                            "option_b": b_c,
                        }
                        break

        if final_vs is None:
            final_vs = {
                "vs_id": "VS_KOPI_TEH",
                "question": "Waktu santai macam ni, korang geng mana satu?",
                "option_a": "KOPI PANAS KAW",
                "option_b": "TEH TARIK AIS",
            }

        q_text = final_vs["question"]
        q_hash = hashlib.sha256(q_text.lower().encode("utf-8")).hexdigest()
        vs_tpl = random.choice(GUARD_BUNDLE["versus_templates"])
        post_caption = vs_tpl.format(
            em_a=em_a,
            em_b=em_b,
            question=q_text,
            option_a=final_vs["option_a"],
            option_b=final_vs["option_b"],
        )[:MASTODON_SAFE_MAX_CHARS]
        return q_text, final_vs, post_caption, q_hash, {
            "source": "VERSUS_POLL",
            "mood_id": chosen_mood["mood_id"],
            "neon_id": str(cal_ctx.get("neon_id") or ""),
            "words": count_bm_words(q_text),
        }

    photo_hint = (
        f"\nSuasana gambar latar: {str(bg_photo['description'])[:100]}"
        if (bg_photo and bg_photo.get("description"))
        else ""
    )
    sys_card = (
        prompts_bundle["card_system"].format(
            self_ref=self_ref,
            timestamp_display=cal_ctx["timestamp_display"],
            period=cal_ctx["period"],
            day_type=cal_ctx["day_type"],
            season_name=cal_ctx["season_name"],
        )
        + f"\n\nMOOD ({chosen_mood['label']}): {chosen_mood['instruction']}"
        + f"\nGAYA PEMBUKA ({opener['opener_id']}): {opener['guide']}"
    )
    usr_card = (
        f"WAKTU SEBENAR MALAYSIA: {cal_ctx['timestamp_display']} ({cal_ctx['period']} \u2022 {cal_ctx['day_type']})\n"
        f"MUSIM SEMASA DI MALAYSIA: {cal_ctx['season_name']}\n"
        f"Kategori: {topic_obj['category']}\n"
        f"Idea Utama: {topic_obj['prompt_angle']}\n"
        f"Konteks Suasana: {topic_obj['facts']}{photo_hint}\n"
        f"Suasana Muzik Latar: {music_info.get('vibe', 'Alunan Santai & Harmoni')}\n\n"
        "Tulis 3 hingga 4 ayat penceritaan santai & ceria dalam Bahasa Melayu Malaysia "
        "(TEPAT 30 hingga 44 patah perkataan sahaja, tanpa emoji, selaras sepenuhnya dengan waktu dan musim semasa di Malaysia):"
    )

    card_text = ""
    meta: Dict[str, Any] = {"source": "FALLBACK", "mood_id": chosen_mood["mood_id"]}
    best_candidate: Optional[Tuple[int, str, int, float]] = None

    for attempt in range(1, 6):
        inf = _invoke_stateless_llm_single_task(
            llm=llm,
            system_prompt=sys_card,
            user_prompt=usr_card,
            mood=chosen_mood,
        )
        cleaned = clean_card_bm_text(inf["raw_text"], self_ref=self_ref)
        cleaned = trim_to_word_budget(cleaned, max_words=CARD_TEXT_MAX_WORDS, min_words=26)

        if brain.is_story_duplicate(cleaned, recent=recent, now_epoch=cal_ctx["now_epoch"]):
            console.print(f"[yellow]⚠️ Cubaan teks kad #{attempt}/5 terlalu mirip rekod lama, menjana semula...[/yellow]")
            continue

        wc = count_bm_words(cleaned)
        if 24 <= wc <= 48 and cleaned[-1] in ".!?" and not _RE_SAD_BM_STORY.search(cleaned):
            if not re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
                tokens_chk = re.findall(r"[A-Za-z]+", cleaned.lower())
                if not any(t in GUARD_BUNDLE["forbidden"] for t in tokens_chk):
                    dist = abs(wc - 36)
                    if best_candidate is None or dist < best_candidate[0]:
                        best_candidate = (dist, cleaned, attempt, inf["elapsed_sec"])

        ok_bm, reason_bm = validate_card_bm_text(cleaned, cal_ctx["forbidden_regex"])
        if not ok_bm:
            console.print(f"[yellow]⚠️ Cubaan teks kad #{attempt}/5 ditolak ({reason_bm}), menjana semula...[/yellow]")
            continue

        card_text = cleaned
        meta = {
            "source": "LLM_STATELESS",
            "mood_id": chosen_mood["mood_id"],
            "opener_id": opener["opener_id"],
            "words": wc,
            "attempt": attempt,
            "elapsed_sec": inf["elapsed_sec"],
        }
        break

    if not card_text and best_candidate is not None:
        _, card_text, best_att, best_el = best_candidate
        meta = {
            "source": "LLM_BEST_CANDIDATE",
            "mood_id": chosen_mood["mood_id"],
            "opener_id": opener["opener_id"],
            "words": count_bm_words(card_text),
            "attempt": best_att,
            "elapsed_sec": best_el,
        }

    if not card_text:
        card_text = (
            f"Tarik nafas sekejap sambil layan alunan {music_info['title']}, bagi ruang kat minda untuk berehat "
            "dengan tenang selepas sibuk menguruskan kerja harian. Detik ringkas penuh ceria macam ni memang "
            "cukup menyenangkan hati dan menyegarkan semula semangat."
        )
        card_text = trim_to_word_budget(card_text, max_words=CARD_TEXT_MAX_WORDS, min_words=26)

    s_hash = hashlib.sha256(card_text.lower().encode("utf-8")).hexdigest()
    tags = topic_obj.get("hashtags", "#SantaiMalaysia #Story24Jam")
    cap_tpl = random.choice(GUARD_BUNDLE["caption_templates"])
    post_caption = cap_tpl.format(
        em_a=em_a,
        em_b=em_b,
        card_text=card_text,
        music_title=music_info["title"],
        music_vibe=music_info.get("vibe", "Alunan Santai"),
        hashtags=tags,
    ).strip()

    if len(post_caption) > MASTODON_SAFE_MAX_CHARS:
        post_caption = f"{em_a} {card_text} {em_b}\n\n🎵 {music_info['title']}\n{tags}"[:MASTODON_SAFE_MAX_CHARS]

    return card_text, None, post_caption, s_hash, meta


# ==============================================================================
# 9. PENJANA KAD VISUAL 1080x1920 & VIDEO MUZIK 15 SAAT (.MP4)
# ==============================================================================
def _load_font(size: int, bold: bool = False) -> Any:
    paths = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
        if bold
        else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
    )
    for fp in paths:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _create_gradient(width: int, height: int, top_rgb: Tuple[int, int, int], bot_rgb: Tuple[int, int, int]) -> Image.Image:
    base = Image.new("RGB", (width, height), top_rgb)
    draw = ImageDraw.Draw(base)
    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return base


def _draw_neon_box(
    draw: ImageDraw.ImageDraw,
    box_coords: List[Tuple[int, int]],
    radius: int,
    fill_col: Any,
    accent: Tuple[int, int, int],
    glow: Tuple[int, int, int],
    width: int = 3,
) -> None:
    x1, y1 = box_coords[0]
    x2, y2 = box_coords[1]
    draw.rounded_rectangle([(x1 - 3, y1 - 3), (x2 + 3, y2 + 3)], radius=radius + 3, fill=None, outline=glow, width=width + 3)
    draw.rounded_rectangle([(x1, y1), (x2, y2)], radius=radius, fill=fill_col, outline=accent, width=width)


def _prepare_photo_bg(photo_path: Path, palette: Dict[str, Tuple[int, int, int]]) -> Image.Image:
    with Image.open(photo_path) as raw_im:
        fitted = ImageOps.fit(raw_im.convert("RGB"), (STORY_WIDTH, STORY_HEIGHT), method=Image.Resampling.LANCZOS)

    base_rgba = fitted.convert("RGBA")
    tint = palette["card_bg"]
    grad = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(grad)
    for y in range(STORY_HEIGHT):
        norm = abs((y / max(1, STORY_HEIGHT - 1)) - 0.48) * 2.0
        alpha = min(210, int(115 + norm * 75))
        g_draw.line([(0, y), (STORY_WIDTH, y)], fill=(tint[0], tint[1], tint[2], alpha))

    comp = Image.alpha_composite(base_rgba, grad)
    glass = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glass)
    acc = palette["accent"]
    glow = palette.get("glow", acc)
    gl_draw.rounded_rectangle([(86, 406), (994, 1414)], radius=48, fill=None, outline=(glow[0], glow[1], glow[2], 175), width=8)
    gl_draw.rounded_rectangle([(90, 410), (990, 1410)], radius=44, fill=(10, 14, 24, 182), outline=(acc[0], acc[1], acc[2], 245), width=4)
    return Image.alpha_composite(comp, glass).convert("RGB")


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    cx: int,
    start_y: int,
    wrap_chars: int,
    fill: Tuple[int, int, int],
    spacing: int = 18,
) -> int:
    curr_y = start_y
    for line in textwrap.wrap(text, width=wrap_chars):
        bbox = draw.textbbox((0, 0), line, font=font)
        w = int(bbox[2] - bbox[0])
        h = int(bbox[3] - bbox[1])
        draw.text((cx - (w // 2), curr_y), line, font=font, fill=fill)
        curr_y += h + spacing
    return curr_y


def _draw_mini_equalizer(
    draw: ImageDraw.ImageDraw,
    cx: int,
    base_y: int,
    bpm_val: float,
    accent: Tuple[int, int, int],
    bar_count: int = 26,
    bar_w: int = 12,
    gap: int = 10,
    max_h: int = 58,
) -> None:
    total_w = bar_count * (bar_w + gap) - gap
    start_x = cx - (total_w // 2)
    for i in range(bar_count):
        ratio = abs(((i * 41 + int(bpm_val)) % 120) - 60) / 60.0
        bh = 16 + int(ratio * (max_h - 16))
        x1 = start_x + i * (bar_w + gap)
        col = accent if i % 2 == 0 else (215, 228, 250)
        draw.rounded_rectangle([(x1, base_y - bh), (x1 + bar_w, base_y)], radius=6, fill=col)


def render_story_card_png(
    out_png: Path,
    visual_style: str,
    card_text: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
) -> Path:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    pal = cal_ctx["palette"]
    accent: Tuple[int, int, int] = pal["accent"]
    glow: Tuple[int, int, int] = pal.get("glow", accent)
    card_bg: Tuple[int, int, int] = pal["card_bg"]
    bpm_val = float(music_info.get("bpm") or 96.0)

    is_photo = bool(visual_style == PHOTO_OVERLAY_STYLE and bg_photo and Path(bg_photo["local_path"]).exists())
    if is_photo and bg_photo is not None:
        img = _prepare_photo_bg(Path(bg_photo["local_path"]), pal)
    else:
        img = _create_gradient(STORY_WIDTH, STORY_HEIGHT, pal["bg_top"], pal["bg_bottom"])

    draw = ImageDraw.Draw(img)
    if not is_photo:
        for y in range(0, STORY_HEIGHT, 8):
            draw.line([(0, y), (STORY_WIDTH, y)], fill=(12, 16, 28))

    font_tag = _load_font(28, bold=True)
    font_time = _load_font(24, bold=False)
    font_header = _load_font(26, bold=True)
    font_credit = _load_font(23, bold=False)
    font_quote = _load_font(84, bold=True)
    font_main = _load_font(40, bold=True)
    font_sub = _load_font(31, bold=True)
    font_vs = _load_font(42, bold=True)

    # Kotak Header Masa 2 Baris dengan Garisan Neon Glow
    _draw_neon_box(draw, [(85, 110), (995, 245)], radius=32, fill_col=card_bg, accent=accent, glow=glow, width=3)
    _draw_wrapped(draw, str(cal_ctx["badge"]).upper(), font_tag, STORY_WIDTH // 2, 134, 46, accent, spacing=6)
    _draw_wrapped(draw, str(cal_ctx["timestamp_display"]).upper(), font_time, STORY_WIDTH // 2, 184, 54, (235, 242, 255), spacing=6)

    if is_photo and bg_photo is not None:
        cat_lbl = topic_obj["category"].replace("_", " ")[:24]
        _draw_neon_box(draw, [(210, 445), (870, 505)], radius=24, fill_col=(18, 26, 44), accent=accent, glow=glow, width=2)
        _draw_wrapped(draw, f"LENSA SANTAI  \u2022  {cat_lbl}", font_tag, STORY_WIDTH // 2, 460, 44, accent)
        _draw_wrapped(draw, "\u201c", font_quote, STORY_WIDTH // 2, 520, 10, accent)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 588, 31, (255, 255, 255), spacing=14)

        draw.line([(210, 1175), (870, 1175)], fill=accent, width=3)
        _draw_mini_equalizer(draw, STORY_WIDTH // 2, 1260, bpm_val, accent, bar_count=24, bar_w=12, gap=10, max_h=52)
        _draw_wrapped(draw, f"Muzik Latar: {music_info['title'][:32]}", font_sub, STORY_WIDTH // 2, 1285, 42, accent)
        _draw_wrapped(draw, f"Tempo: {int(round(bpm_val))} BPM  \u2022  Audio 15 Saat", font_credit, STORY_WIDTH // 2, 1335, 46, (215, 225, 245))

        photog = str(bg_photo.get("photographer_name") or "Unsplash Creator").strip()
        _draw_wrapped(draw, f"Foto: {photog} / Unsplash", font_credit, STORY_WIDTH // 2, 1465, 48, (220, 230, 245))

    elif visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        _draw_neon_box(draw, [(85, 325), (995, 1475)], radius=44, fill_col=card_bg, accent=accent, glow=glow, width=4)
        _draw_neon_box(draw, [(260, 368), (820, 428)], radius=24, fill_col=(24, 34, 58), accent=accent, glow=glow, width=2)
        _draw_wrapped(draw, "PILIH MANA SATU?", font_tag, STORY_WIDTH // 2, 383, 36, accent)
        _draw_wrapped(draw, versus_obj["question"], font_main, STORY_WIDTH // 2, 470, 26, (255, 255, 255), spacing=18)

        _draw_neon_box(draw, [(145, 745), (935, 920)], radius=32, fill_col=(36, 52, 92), accent=accent, glow=glow, width=3)
        _draw_wrapped(draw, f"A :  {versus_obj['option_a']}", font_vs, STORY_WIDTH // 2, 805, 28, (255, 255, 255))

        _draw_wrapped(draw, "\u2014 ATAU \u2014", font_tag, STORY_WIDTH // 2, 962, 18, accent)

        _draw_neon_box(draw, [(145, 1025), (935, 1200)], radius=32, fill_col=(58, 36, 86), accent=accent, glow=glow, width=3)
        _draw_wrapped(draw, f"B :  {versus_obj['option_b']}", font_vs, STORY_WIDTH // 2, 1085, 28, (255, 255, 255))

        _draw_mini_equalizer(draw, STORY_WIDTH // 2, 1320, bpm_val, accent, bar_count=22, bar_w=12, gap=10, max_h=48)
        _draw_wrapped(draw, f"Muzik: {music_info['title'][:30]} ({int(round(bpm_val))} BPM)", font_credit, STORY_WIDTH // 2, 1345, 44, (215, 225, 245))
        _draw_wrapped(draw, "Balas post ni & komen A atau B!", font_sub, STORY_WIDTH // 2, 1395, 38, accent)

    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        _draw_neon_box(draw, [(85, 325), (995, 1475)], radius=44, fill_col=card_bg, accent=accent, glow=glow, width=4)
        _draw_neon_box(draw, [(220, 370), (860, 430)], radius=24, fill_col=(26, 30, 54), accent=accent, glow=glow, width=2)
        _draw_wrapped(draw, "NOW PLAYING  \u2022  MOOD HARIAN", font_tag, STORY_WIDTH // 2, 385, 40, accent)

        _draw_mini_equalizer(draw, STORY_WIDTH // 2, 625, bpm_val, accent, bar_count=24, bar_w=16, gap=12, max_h=125)
        _draw_wrapped(draw, f"Lagu: {music_info['title'].upper()[:30]}", font_sub, STORY_WIDTH // 2, 665, 38, accent)
        _draw_wrapped(draw, f"Tempo: {int(round(bpm_val))} BPM", font_credit, STORY_WIDTH // 2, 715, 36, (210, 225, 245))
        draw.line([(210, 765), (870, 765)], fill=accent, width=3)
        _draw_wrapped(draw, f"\u201c{card_text}\u201d", font_main, STORY_WIDTH // 2, 795, 31, (255, 255, 255), spacing=14)

    else:
        _draw_neon_box(draw, [(85, 325), (995, 1475)], radius=44, fill_col=card_bg, accent=accent, glow=glow, width=4)
        cat_lbl = topic_obj["category"].replace("_", " ")[:24]
        _draw_neon_box(draw, [(210, 370), (870, 430)], radius=24, fill_col=(22, 32, 56), accent=accent, glow=glow, width=2)
        _draw_wrapped(draw, f"NOTA SANTAI  \u2022  {cat_lbl}", font_tag, STORY_WIDTH // 2, 385, 42, accent)
        _draw_wrapped(draw, "\u201c", font_quote, STORY_WIDTH // 2, 455, 10, accent)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 535, 31, (255, 255, 255), spacing=14)

        draw.line([(210, 1215), (870, 1215)], fill=accent, width=3)
        _draw_mini_equalizer(draw, STORY_WIDTH // 2, 1305, bpm_val, accent, bar_count=24, bar_w=12, gap=10, max_h=54)
        _draw_wrapped(draw, f"Muzik Latar: {music_info['title'][:32]}", font_sub, STORY_WIDTH // 2, 1330, 42, accent)
        _draw_wrapped(draw, f"Tempo: {int(round(bpm_val))} BPM  \u2022  Audio 15 Saat", font_credit, STORY_WIDTH // 2, 1380, 46, (215, 225, 245))

    _draw_neon_box(draw, [(175, 1545), (905, 1620)], radius=24, fill_col=card_bg, accent=accent, glow=glow, width=2)
    _draw_wrapped(draw, "STORY 24-JAM  \u2022  KOMUNITI MALAYSIA", font_header, STORY_WIDTH // 2, 1568, 46, (225, 235, 250))
    img.save(out_png, format="PNG")
    return out_png


def render_15s_story_mp4(card_png: Path, out_mp4: Path, music_info: Dict[str, Any]) -> Path:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = _resolve_ffmpeg()
    audio_path = Path(str(music_info.get("file_path") or ""))
    start_sec = max(0.0, float(music_info.get("clip_start_sec") or 0.0))

    if audio_path.exists() and audio_path.is_file():
        for offset in ([start_sec, 0.0] if start_sec > 0 else [0.0]):
            cmd = [
                ffmpeg_exe, "-y",
                "-loop", "1", "-framerate", "24", "-i", str(card_png),
                "-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", str(audio_path),
                "-t", f"{STORY_DURATION_SEC:.2f}",
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "24",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-shortest",
                "-movflags", "+faststart",
                str(out_mp4),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 10_000:
                return out_mp4

    silent_cmd = [
        ffmpeg_exe, "-y",
        "-loop", "1", "-framerate", "24", "-i", str(card_png),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", f"{STORY_DURATION_SEC:.2f}",
        "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "24",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
        str(out_mp4),
    ]
    res_s = subprocess.run(silent_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res_s.returncode != 0 or not out_mp4.exists():
        raise RuntimeError(f"FFmpeg gagal menjana video Story Mastodon: {res_s.stderr[-250:]}")
    return out_mp4


# ==============================================================================
# 10. KLIEN REST API MASTODON (MUAT NAIK VIDEO + AUTO-PADAM >24 JAM PINTAR)
# ==============================================================================
def normalize_mastodon_base_url(raw_url: str) -> str:
    s = (raw_url or "").strip()
    if not s:
        return "https://mastodon.social"
    if not s.startswith(("http://", "https://")):
        s = f"https://{s}"
    parsed = urlparse(s)
    scheme = parsed.scheme or "https"
    host = parsed.netloc or parsed.path.split("/")[0]
    return f"{scheme}://{host}".rstrip("/")


class MastodonStoryClient:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.acct: str = ""

    def verify_account(self) -> Dict[str, Any]:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = resp.json()
        host = urlparse(self.base_url).netloc
        self.acct = f"@{acc.get('username', '')}@{host}"
        return acc

    def cleanup_expired_24h_stories(
        self,
        brain: MastodonStoriesBrain,
        now_epoch: int,
        now_iso: str,
    ) -> Tuple[int, int]:
        """
        Menyemak semua Story Mastodon berusia >= 24 jam:
        - Jika ada interaksi (favourite, reply, atau boost > 0), kekalkan (`PRESERVED_ENGAGED`).
        - Jika sifar interaksi, padam status melalui `DELETE /api/v1/statuses/{id}` (`DELETED_24H`).
        """
        expired_rows = brain.get_expired_active_stories(now_epoch=now_epoch)
        if not expired_rows:
            return 0, 0

        deleted_count = 0
        preserved_count = 0

        for row in expired_rows:
            row_id = int(row["id"])
            status_id = str(row["mastodon_status_id"]).strip()
            favs = replies = boosts = 0
            exists = True

            try:
                s_resp = requests.get(
                    f"{self.base_url}/api/v1/statuses/{status_id}",
                    headers=self.headers,
                    timeout=20,
                )
                if s_resp.status_code == 404:
                    exists = False
                elif s_resp.status_code == 200:
                    st = s_resp.json()
                    favs = int(st.get("favourites_count") or 0)
                    replies = int(st.get("replies_count") or 0)
                    boosts = int(st.get("reblogs_count") or 0)
            except Exception:
                continue

            total_eng = favs + replies + boosts
            summary = f"favourites={favs},replies={replies},boosts={boosts}"

            if exists and total_eng > 0:
                brain.update_lifecycle_status(
                    row_id=row_id,
                    new_status="PRESERVED_ENGAGED",
                    checked_at_iso=now_iso,
                    engagement_summary=summary,
                )
                preserved_count += 1
                console.print(f"[green]🌟 Kekal di profil Mastodon (>24j ada interaksi: {summary}):[/green] {status_id}")
                continue

            if exists:
                try:
                    del_resp = requests.delete(
                        f"{self.base_url}/api/v1/statuses/{status_id}",
                        headers=self.headers,
                        timeout=25,
                    )
                    if del_resp.status_code not in (200, 404):
                        console.print(f"[yellow]⚠️ Amaran padam status {status_id} (HTTP {del_resp.status_code})[/yellow]")
                        continue
                except Exception as exc:
                    console.print(f"[yellow]⚠️ Gagal sambungan padam status {status_id}: {exc}[/yellow]")
                    continue

            brain.update_lifecycle_status(
                row_id=row_id,
                new_status="DELETED_24H",
                checked_at_iso=now_iso,
                engagement_summary=summary if exists else "already_removed",
            )
            deleted_count += 1
            console.print(f"[cyan]🧹 Story Mastodon >24j dipadam automatik (0 interaksi):[/cyan] {status_id}")

        return deleted_count, preserved_count

    def upload_video_and_wait(self, video_path: Path, alt_text: str) -> str:
        with video_path.open("rb") as fh:
            files = {"file": (video_path.name, fh, "video/mp4")}
            data = {"description": alt_text[:1400]}
            up_resp = requests.post(
                f"{self.base_url}/api/v2/media",
                headers=self.headers,
                files=files,
                data=data,
                timeout=120,
            )
        if up_resp.status_code not in (200, 202):
            raise RuntimeError(f"Gagal muat naik video Story Mastodon ({up_resp.status_code}): {up_resp.text[:300]}")

        media_obj = up_resp.json()
        media_id = str(media_obj.get("id") or "")
        if not media_id:
            raise RuntimeError("Tiada media_id dipulangkan oleh pelayan Mastodon.")

        if up_resp.status_code == 200 and media_obj.get("url"):
            return media_id

        for _ in range(1, 45):
            time.sleep(2.0)
            chk = requests.get(
                f"{self.base_url}/api/v1/media/{media_id}",
                headers=self.headers,
                timeout=25,
            )
            if chk.status_code == 200:
                return media_id
            if chk.status_code not in (202, 206):
                raise RuntimeError(f"Pemprosesan media video Mastodon gagal ({chk.status_code}): {chk.text[:250]}")

        raise TimeoutError("Tamat masa menunggu pemprosesan video Story Mastodon.")

    def publish_story_status(self, caption: str, media_id: str) -> Dict[str, str]:
        payload = {
            "status": caption,
            "media_ids": [media_id],
            "language": "ms",
            "visibility": "public",
        }
        headers = {**self.headers, "Content-Type": "application/json"}
        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=headers,
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "id": str(data.get("id") or ""),
            "url": str(data.get("url") or ""),
        }


# ==============================================================================
# 11. ORKESTRATOR UTAMA CLI (`M20`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="M20: Mastodon Story 24-Jam Bermuzik & Auto-Cleanup")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan kad & video tanpa pos ke Mastodon.")
    parser.add_argument("--cleanup-only", action="store_true", help="Jalankan pembersihan Story >24 jam sahaja.")
    parser.add_argument(
        "--style",
        type=str,
        default="auto",
        choices=["auto", "photo", "mood", "music", "versus", "retro"],
        help="Gaya kad visual Story.",
    )
    parser.add_argument(
        "--source",
        type=str,
        default="auto",
        choices=["auto", "malaysia", "reddit"],
        help="Sumber idea (auto = 50%% Malaysia + 50%% Subreddit).",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m20_mastodon_story_lock", ttl_seconds=480)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M20 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return

    try:
        cal_ctx = get_dynamic_myt_context()
        brain = MastodonStoriesBrain(MASTODON_STORIES_DB_PATH, split_limit_bytes=DB_MAX_SPLIT_BYTES)
        prompts_bundle = load_m20_prompts_txt()
        sources_cfg = load_m20_sources_txt()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MASTODON STORY 24-JAM BERMUZIK (M20)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['timestamp_display']} | "
                f"{cal_ctx['period']} ({cal_ctx['day_type']}) | {cal_ctx['season_short']} | Auto-Padam >24j[/dim]",
                border_style="cyan",
            )
        )

        # Langkah 0: Semak & padam Story Mastodon > 24 jam (kecuali jika ada interaksi pengikut)
        deleted_24h = 0
        preserved_24h = 0
        if not args.dry_run and MASTODON_ACCESS_TOKEN:
            cli_clean = MastodonStoryClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
            deleted_24h, preserved_24h = cli_clean.cleanup_expired_24h_stories(
                brain=brain,
                now_epoch=cal_ctx["now_epoch"],
                now_iso=cal_ctx["now_iso"],
            )
            if deleted_24h or preserved_24h:
                console.print(
                    f"[bold cyan]🧹 Semakan 24-Jam Mastodon:[/bold cyan] {deleted_24h} dipadam | {preserved_24h} dikekalkan."
                )

        if args.cleanup_only:
            return

        recent = brain.get_recent_stories(limit=20)
        chosen_neon = apply_dynamic_neon_palette(cal_ctx, recent)
        used_photo_ids = {str(r.get("unsplash_photo_id") or "") for r in recent if r.get("unsplash_photo_id")}

        # 1. Pilih Mood 4B & Gaya Pembuka
        last_mood = str(recent[0].get("mood_id") or "") if recent else ""
        avail_moods = [m for m in STORY_PERSONA_MOODS if m["mood_id"] != last_mood] or STORY_PERSONA_MOODS
        chosen_mood = random.choice(avail_moods)
        chosen_opener = random.choice(prompts_bundle["openers"])

        # 2. Pilih Gaya Visual (50% Foto Bertindih / 50% Grafik Minimalis & Undian A vs B)
        style_map = {
            "photo": PHOTO_OVERLAY_STYLE,
            "mood": "STYLE_MOOD_ATMOSPHERE",
            "music": "STYLE_NOW_PLAYING_VIBE",
            "versus": "STYLE_COMMUNITY_VERSUS",
            "retro": "STYLE_Y2K_CRT_CAPSULE",
        }
        if args.style in style_map:
            chosen_style = style_map[args.style]
        else:
            if random.random() < 0.50:
                chosen_style = PHOTO_OVERLAY_STYLE
            else:
                last_style = str(recent[0].get("visual_style") or "") if recent else ""
                s_pool = [s for s in MINIMALIST_STORY_STYLES if s != last_style] or MINIMALIST_STORY_STYLES
                chosen_style = random.choice(s_pool)

        # 3. Sumber Idea Hibrid 50/50 (50% Tema Malaysia Sedia Ada + 50% Subreddit Santai/Nostalgia)
        if args.source == "reddit":
            use_reddit = True
        elif args.source == "malaysia":
            use_reddit = False
        else:
            last_origin = str(recent[0].get("idea_origin") or "") if recent else ""
            if last_origin == "REDDIT_CHILL_SUBREDDIT":
                use_reddit = random.random() < 0.35
            elif last_origin == "MALAYSIA_THEME_POOL":
                use_reddit = random.random() < 0.65
            else:
                use_reddit = random.random() < 0.50

        recent_topics = {str(r.get("topic_id") or "") for r in recent[:12]}
        versus_obj: Optional[Dict[str, str]] = None
        topic_obj: Optional[Dict[str, Any]] = None

        if use_reddit:
            console.print("[cyan]🔎 Menarik inspirasi daripada 55 Subreddit santai & nostalgia...[/cyan]")
            topic_obj = fetch_chill_reddit_inspiration(
                brain=brain,
                sources_cfg=sources_cfg,
                now_epoch=cal_ctx["now_epoch"],
                for_versus=(chosen_style == "STYLE_COMMUNITY_VERSUS"),
            )

        if topic_obj is None:
            if chosen_style == "STYLE_COMMUNITY_VERSUS":
                vs_pool = cast(List[Dict[str, str]], sources_cfg["versus_polls"])
                avail_vs = [v for v in vs_pool if v["vs_id"] not in recent_topics] or vs_pool
                picked_vs: Dict[str, str] = random.choice(avail_vs)
                versus_obj = picked_vs
                topic_obj = {
                    "idea_origin": "MALAYSIA_THEME_POOL",
                    "source_id": "",
                    "topic_id": picked_vs["vs_id"],
                    "category": "UNDIAN_KOMUNITI",
                    "hashtags": "#PilihManaSatu #SantaiMalaysia #Story24Jam",
                    "prompt_angle": picked_vs["question"],
                    "facts": picked_vs["question"],
                    "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
                    "ocr_used": 0,
                }
            else:
                my_pool = filter_malaysia_themes_by_time(cast(List[Dict[str, Any]], sources_cfg["malaysia_themes"]), cal_ctx)
                avail_t = [t for t in my_pool if t["topic_id"] not in recent_topics] or my_pool
                picked_my = dict(random.choice(avail_t))
                picked_my["idea_origin"] = "MALAYSIA_THEME_POOL"
                picked_my["source_id"] = ""
                picked_my["ocr_used"] = 0
                topic_obj = picked_my

        assert topic_obj is not None

        # 4. Tarik Foto Latar Unsplash (jika mod foto) & Pilih Trek Muzik Adil + Librosa
        bg_photo: Optional[Dict[str, Any]] = None
        if chosen_style == PHOTO_OVERLAY_STYLE:
            bg_photo, _ = fetch_clean_unsplash_photo(topic_obj=topic_obj, work_dir=WORK_DIR, used_photo_ids=used_photo_ids)
            if bg_photo is None:
                chosen_style = "STYLE_MOOD_ATMOSPHERE"

        music_info = brain.pick_fair_music_track()

        # 5. Muat Model 4B (Selepas VLM M07 Nyahmuat) & Jana Teks Kad + Kapsyen (1 Tugasan = 1 Panggilan)
        llm = load_qwen_llm()
        try:
            card_text, final_versus, post_caption, story_hash, gen_meta = generate_story_card_and_caption(
                llm=llm,
                brain=brain,
                visual_style=chosen_style,
                topic_obj=topic_obj,
                versus_obj=versus_obj,
                bg_photo=bg_photo,
                music_info=music_info,
                cal_ctx=cal_ctx,
                chosen_mood=chosen_mood,
                opener=chosen_opener,
                prompts_bundle=prompts_bundle,
                recent=recent,
            )
        finally:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
            del llm
            gc.collect()

        # 6. Lukis Kad 1080x1920 & Cantum Video Muzik 15 Saat
        card_png = WORK_DIR / f"m20_card_{cal_ctx['now_epoch']}.png"
        out_mp4 = WORK_DIR / f"m20_story_{cal_ctx['now_epoch']}.mp4"
        render_story_card_png(
            out_png=card_png,
            visual_style=chosen_style,
            card_text=card_text,
            topic_obj=topic_obj,
            versus_obj=final_versus,
            bg_photo=bg_photo,
            music_info=music_info,
            cal_ctx=cal_ctx,
        )
        render_15s_story_mp4(card_png=card_png, out_mp4=out_mp4, music_info=music_info)

        tbl = Table(title="Pratonton Mastodon Story 24-Jam Bermuzik (M20)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Sumber Idea (50/50)", f"{topic_obj['idea_origin']} | {topic_obj['topic_id']} (OCR M07: {'YA' if topic_obj.get('ocr_used') else 'TIADA'})")
        tbl.add_row("Gaya, Neon & Mood", f"{chosen_style} | {chosen_neon['neon_name']} | {chosen_mood['mood_id']}")
        tbl.add_row(
            "Muzik & Librosa",
            f"{music_info['title']} ({music_info['filename']}) | Klip: {music_info.get('clip_mode', 'START_0S')}\n"
            f"[dim]Vibe: {music_info.get('vibe', '-')}[/dim]",
        )
        tbl.add_row("Teks Atas Kad (1080x1920)", f"{card_text} ({count_bm_words(card_text)} perkataan / {len(card_text)} aksara)")
        tbl.add_row("Kapsyen Mastodon", f"{post_caption}\n[dim]({len(post_caption)}/500 aksara)[/dim]")
        console.print(tbl)

        # 7. Terbitkan ke Mastodon
        mstdn_res = {"id": "DRY_RUN", "url": "DRY_RUN"}
        if not args.dry_run:
            with console.status("[bold cyan]Memuat naik video Story 15s bermuzik ke Mastodon...[/bold cyan]"):
                pub = MastodonStoryClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
                pub.verify_account()
                media_id = pub.upload_video_and_wait(
                    video_path=out_mp4,
                    alt_text=f"Story 24-Jam: {card_text} (Muzik: {music_info['title']})",
                )
                mstdn_res = pub.publish_story_status(caption=post_caption, media_id=media_id)
            console.print(f"[bold green]🚀 BERJAYA TERBIT STORY KE MASTODON![/bold green] URL: [white]{mstdn_res['url']}[/white]")

        post_uid = f"m20_{cal_ctx['now_epoch']}_{story_hash[:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "visual_style": chosen_style,
            "mood_id": chosen_mood["mood_id"],
            "neon_id": chosen_neon["neon_id"],
            "idea_origin": topic_obj["idea_origin"],
            "source_id": str(topic_obj.get("source_id") or ""),
            "topic_category": topic_obj["category"],
            "topic_id": topic_obj["topic_id"],
            "ocr_used": int(topic_obj.get("ocr_used") or 0),
            "card_text": card_text,
            "post_caption": post_caption,
            "post_chars": len(post_caption),
            "story_hash": story_hash,
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "music_vibe": music_info.get("vibe", ""),
            "clip_start_sec": music_info.get("clip_start_sec", 0.0),
            "unsplash_photo_id": str(bg_photo["id"]) if bg_photo else "",
            "mastodon_status_id": mstdn_res["id"],
            "mastodon_status_url": mstdn_res["url"],
            "lifecycle_status": "ACTIVE_24H" if not args.dry_run else "DRY_RUN",
            "cleanup_stats": {"deleted_24h": deleted_24h, "preserved_engaged": preserved_24h},
            "gen_meta": gen_meta,
        }

        if not args.dry_run:
            brain.save_new_story(final_record)
            console.print("[bold green]✅ Rekod disimpan ke data/ps2_mastodon_stories_history.db (Auto-padam 24j aktif).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
            shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)
        if lock_token:
            ps2art_redis.release_lock("m20_mastodon_story_lock", lock_token)


if __name__ == "__main__":
    main()
