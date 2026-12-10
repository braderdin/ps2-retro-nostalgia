#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN UNDIAN KOMUNITI RETRO MASTODON (M26)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M26_mastodon_retro_poll_poster.py
#
# FUNGSI UTAMA:
# 1. Undian Komuniti Natif Mastodon (`POST /api/v1/statuses` dengan `poll[options][]`):
#    - Menyokong 5 kategori undian bergilir (`HEAD_TO_HEAD_DUEL`, `CATALOG_TRIVIA_QUIZ`,
#      `MULTI_CHOICE_CHECKLIST`, `HARDWARE_SETUP_POLL`, `COMMUNITY_PULSE_POLL`).
#    - Penapis ketat pilihan undian (2-4 pilihan unik, wajib <= 48 aksara setiap pilihan,
#      tempoh 24 jam / 48 jam mengikut jenis undian).
# 2. Visual-Anchored Poll Thread (Balasan Pertama + Media Asal B2):
#    - Oleh sebab Mastodon melarang gambar + undian dalam pos yang sama, Reply #1
#      terus memuat naik gambar asal Box2D / Screenshot dari B2 (`F02`) berserta
#      pendedahan fakta trivia atau padanan produk Shopee (`ps2_shopee_products.db?mode=ro`).
# 3. Pengasingan Pangkalan Data (< 26 MB) & Baca-Sahaja (`?mode=ro`):
#    - Baca & Tulis: `data/ps2_mastodon_polls_history.db` (auto-split < 26 MB).
#    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
#    - Kunci & Giliran: 10-Akaun Upstash Redis (`F03_scraper_redis_sharded.py`).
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
import importlib.util
import json
import random
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple, cast
from urllib.parse import urlparse

import httpx
import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS F01, F02, F03 (10-AKAUN REDIS), M07 (OCR) & T03 (GUARD BM)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR, THREADS_DIR):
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


fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f02: Any = _load_module("F02_scraper_b2_proxy_client", ENGINE_F_DIR / "F02_scraper_b2_proxy_client.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
m07_mod: Any = _load_module("M07_mastodon_vision_ocr", CURRENT_DIR / "M07_mastodon_vision_ocr.py")

try:
    t03: Any = _load_module("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
except Exception:
    t03 = None

ps2art_redis: Any = getattr(f03, "ps2art_redis")
b2_proxy_client: Any = getattr(f02, "b2_proxy_client", None) or getattr(f02, "scraper_b2_client", None)
mastodon_vision_ocr: Any = getattr(m07_mod, "mastodon_vision_ocr")

# ==============================================================================
# 1. KONFIGURASI LALUAN, HAD API MASTODON & 4 MOOD STABIL (TEMP 0.30 - 0.52)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
OCR_WORK_DIR: Path = TEMP_DIR / "m26_m07_ocr_work"

# Pangkalan Data Eksklusif M26 (Baca & Tulis Sahaja, Auto-Split < 26 MB)
MASTODON_POLLS_DB_PATH: Path = DATA_DIR / "ps2_mastodon_polls_history.db"

# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m26_last_mastodon_poll.json"

# Maksimum 3 Fail .txt dalam live-engine-mastodon/prompts/
M26_PROMPTS_TXT: Path = PROMPTS_DIR / "m26_poll_prompts_bm.txt"
M26_POOLS_TXT: Path = PROMPTS_DIR / "m26_poll_pools_angles.txt"
M26_GUARD_TXT: Path = PROMPTS_DIR / "m26_poll_guard_templates.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

M26_N_CTX: int = 8192
M26_MAX_TOKENS: int = 5000
MASTODON_URL_CHAR_COST: int = 23
MASTODON_POLL_OPTION_MAX_CHARS: int = 48  # Had keras Mastodon ialah 50 aksara
DB_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6
EXACT_COOLDOWN_DAYS: int = 60

HTTP_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-mastodon-poll:v1.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

M26_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KUIS",
        "name": "Mood 1 :: Fakta & Kuiz Trivia Tepat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.12,
        "enable_thinking": True,
        "style": (
            "Gaya hos kuiz retro yang padat, berfakta tepat berpandukan katalog rasmi, "
            "dan mudah difahami pemain PS2 di Malaysia."
        ),
    },
    {
        "code": "M2_KOLEKTOR_MATANG",
        "name": "Mood 2 :: Ulasan Kolektor Retro 35 Tahun",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.13,
        "enable_thinking": True,
        "style": (
            "Gaya perkongsian matang seorang pengumpul konsol PS2 di Malaysia berusia 35 tahun "
            "yang menghargai sejarah permainan klasik dan perkakasan."
        ),
    },
    {
        "code": "M3_SEMBANG_SANTAI",
        "name": "Mood 3 :: Sembang Santai Kedai Sewa PS2",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.14,
        "enable_thinking": True,
        "style": (
            "Gaya borak mesra macam kawan lama yang mengimbau memori bermain PS2 beramai-ramai "
            "dan mengajak komuniti mengundi pilihan mereka."
        ),
    },
    {
        "code": "M4_NOSTALGIA_CERIA",
        "name": "Mood 4 :: Nostalgia Era 2000-an Ceria",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "style": (
            "Gaya bertenaga dan penuh nostalgia era kegemilangan PlayStation 2 yang mencuit "
            "kenangan manis pemain lama."
        ),
    },
]

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)

DANGLING_START_WORDS: Tuple[str, ...] = (
    "kerana", "sebab", "dan", "tetapi", "tapi", "namun", "walaupun", "atau", "jadi", "maka", "malah",
)

_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b)",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`m26_poll_prompts_bm.txt`, `m26_poll_pools_angles.txt`, `m26_poll_guard_templates.txt`)
# ==============================================================================
def load_m26_prompts_txt() -> Dict[str, Any]:
    poll_lines: List[str] = []
    reply1_lines: List[str] = []
    openers: List[Dict[str, str]] = []
    sec = ""

    if M26_PROMPTS_TXT.exists():
        for raw in M26_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[POLL_SYSTEM_PROMPT]" in up:
                    sec = "POLL"
                elif "[REPLY1_SYSTEM_PROMPT]" in up:
                    sec = "R1"
                elif "[OPENER_STYLES]" in up:
                    sec = "OP"
                continue
            if sec == "POLL":
                poll_lines.append(raw)
            elif sec == "R1":
                reply1_lines.append(raw)
            elif sec == "OP" and "=>" in s:
                oid, guide = [x.strip() for x in s.split("=>", 1)]
                if oid and guide:
                    openers.append({"opener_id": oid, "guide": guide})

    if not openers:
        openers = [
            {
                "opener_id": "OP01_TERUS_NOSTALGIA",
                "guide": "Buka terus dengan mengimbau suasana zaman PS2 sebelum melontar soalan undian.",
            }
        ]

    return {
        "poll_system": "\n".join(poll_lines).strip(),
        "reply1_system": "\n".join(reply1_lines).strip(),
        "openers": openers,
    }


def load_m26_pools_txt() -> Dict[str, Any]:
    archetypes: Dict[str, str] = {}
    hw_topics: List[Dict[str, Any]] = []
    subreddits: List[str] = []
    psx_feeds: List[str] = []
    sec = ""

    if M26_POOLS_TXT.exists():
        for raw in M26_POOLS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[POLL_ARCHETYPES]" in up:
                    sec = "ARCH"
                elif "[HARDWARE_TOPICS]" in up:
                    sec = "HW"
                elif "[REDDIT_SUBREDDITS]" in up:
                    sec = "SUBS"
                elif "[PSX_PLACE_FEEDS]" in up:
                    sec = "PSX"
                continue

            if sec == "ARCH" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    archetypes[k.upper()] = v
            elif sec == "HW" and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 6:
                    hw_id = parts[0]
                    compat = parts[1]
                    topic_q = parts[2]
                    guide_url = parts[-1] if parts[-1].startswith("http") else ""
                    opts = parts[3:-1] if guide_url else parts[3:]
                    if len(opts) >= 2:
                        hw_topics.append(
                            {
                                "hw_id": hw_id,
                                "compat": compat,
                                "question_seed": topic_q,
                                "options": opts[:4],
                                "guide_url": guide_url,
                            }
                        )
            elif sec == "SUBS":
                for tok in s.split(","):
                    t = tok.strip()
                    if t and t not in subreddits:
                        subreddits.append(t)
            elif sec == "PSX":
                psx_feeds.append(s)

    if not archetypes:
        archetypes = {
            "HEAD_TO_HEAD_DUEL": "Pertarungan 1v1 dua permainan PS2.",
            "CATALOG_TRIVIA_QUIZ": "Teka fakta permainan PS2.",
            "MULTI_CHOICE_CHECKLIST": "Senarai semak 4 game PS2 pilihan berganda.",
            "HARDWARE_SETUP_POLL": "Undian perkakasan dan cara main PS2.",
            "COMMUNITY_PULSE_POLL": "Undian topik komuniti PS2 semasa.",
        }
    if not subreddits:
        subreddits = ["ps2", "retrogaming"]
    if not psx_feeds:
        psx_feeds = ["https://www.psx-place.com/forums/ps2-homebrew.127/index.rss"]

    return {
        "archetypes": archetypes,
        "hw_topics": hw_topics,
        "subreddits": subreddits,
        "psx_feeds": psx_feeds,
    }


def load_m26_guard_txt() -> Dict[str, Any]:
    p1_tpls: List[str] = []
    shop_tpls: List[str] = []
    inter_tpls: List[str] = []
    emojis: Dict[str, List[str]] = {"RETRO": [], "POLL": [], "SHOP": [], "CHAT": []}
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: set = set()
    sec = ""

    if M26_GUARD_TXT.exists():
        for raw in M26_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[POST1_POLL_TEMPLATES]" in up:
                    sec = "P1"
                elif "[REPLY1_SHOPEE_TEMPLATES]" in up:
                    sec = "SHOP"
                elif "[REPLY1_INTERACTION_TEMPLATES]" in up:
                    sec = "INTER"
                elif "[RETRO_EMOJIS]" in up:
                    sec = "E_RETRO"
                elif "[POLL_EMOJIS]" in up:
                    sec = "E_POLL"
                elif "[SHOP_EMOJIS]" in up:
                    sec = "E_SHOP"
                elif "[CHAT_EMOJIS]" in up:
                    sec = "E_CHAT"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                elif "[FORBIDDEN_TOKENS]" in up:
                    sec = "FORBID"
                continue

            unesc = s.replace("\\n", "\n")
            if sec == "P1":
                p1_tpls.append(unesc)
            elif sec == "SHOP":
                shop_tpls.append(unesc)
            elif sec == "INTER":
                inter_tpls.append(unesc)
            elif sec == "E_RETRO":
                emojis["RETRO"].extend([t.strip() for t in s.split("|") if t.strip()])
            elif sec == "E_POLL":
                emojis["POLL"].extend([t.strip() for t in s.split("|") if t.strip()])
            elif sec == "E_SHOP":
                emojis["SHOP"].extend([t.strip() for t in s.split("|") if t.strip()])
            elif sec == "E_CHAT":
                emojis["CHAT"].extend([t.strip() for t in s.split("|") if t.strip()])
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

    if not p1_tpls:
        p1_tpls = ["{em_a} {poll_question} {em_b}\n\n{hashtags}"]
    if not shop_tpls:
        shop_tpls = [
            "{em_a} {cont_text} Nak hidupkan semula PS2 lama kat rumah tanpa pening lens rosak? Semak {product_name} di Shopee:\n👉 {shopee_url} {em_b}\n\n{hashtags}"
        ]
    if not inter_tpls:
        inter_tpls = [
            "{em_a} {cont_text} Korang undi yang mana satu tadi? Kongsikan cerita kat bawah! {em_b}\n\n{hashtags}"
        ]
    if not emojis["RETRO"]:
        emojis["RETRO"] = ["🎮", "🕹️", "📀", "📺", "💾"]
    if not emojis["POLL"]:
        emojis["POLL"] = ["📊", "🗳️", "🤔", "⚔️"]
    if not emojis["SHOP"]:
        emojis["SHOP"] = ["🛒", "📦", "✨", "🔥"]
    if not emojis["CHAT"]:
        emojis["CHAT"] = ["💬", "😄", "🌟"]

    return {
        "post1_templates": p1_tpls,
        "shop_templates": shop_tpls,
        "interaction_templates": inter_tpls,
        "emojis": emojis,
        "phrases": phrases,
        "words": words,
        "forbidden": forbidden,
    }


GUARD_BUNDLE = load_m26_guard_txt()


# ==============================================================================
# 3. PEMBERSIH BAHASA MELAYU MALAYSIA & PENAPIS PILIHAN UNDIAN MASTODON
# ==============================================================================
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


def _strip_reasoning_think_block(raw_text: str) -> str:
    txt = raw_text or ""
    if "</think>" in txt.lower():
        txt = re.split(r"</think>", txt, flags=re.IGNORECASE)[-1]
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", txt, flags=re.IGNORECASE)
    return txt.strip()


def clean_bm_text(raw_text: str, self_ref: str) -> str:
    txt = _strip_reasoning_think_block(raw_text)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = normalize_mojibake(txt)
    if t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        txt = str(
            t03.scrub_indonesian_to_bm(
                txt,
                replace_first_person=True,
                strip_emojis=True,
                strip_hashtags=True,
                self_ref=self_ref,
            )
        )
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:soalan|undian|poll|kapsyen|cerita|ulasan|balasan|hasil|output|post|ayat|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"^(?:tahukah\s+anda|maklum\s+tak|salam\s+sejahtera|salam\s+semua|hai\s+semua)[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", txt).replace("*", "")

    for pat, rep in GUARD_BUNDLE["phrases"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
    for pat, rep in GUARD_BUNDLE["words"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)

    txt = re.sub(r"\b(?:aku|saya)\b", lambda m: _preserve_case(m.group(0), self_ref), txt, flags=re.IGNORECASE)
    txt = re.sub(r"\b(?:min|admin)\s+(?:min|admin)\b", self_ref, txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def validate_bm_sentence(text: str, min_len: int = 45, disallow_dangling_start: bool = False) -> Tuple[bool, str]:
    if not text or len(text.strip()) < min_len:
        return False, "TERLALU_PENDEK"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"
    if _RE_META_REFUSAL.search(text):
        return False, "META_REFUSAL_AI"

    tokens = re.findall(r"[A-Za-z]+", text.lower())
    freq: Dict[str, int] = {}
    for tok in tokens:
        if tok in GUARD_BUNDLE["forbidden"]:
            return False, f"PERKATAAN_DITOLAK:{tok}"
        if len(tok) > 4:
            freq[tok] = freq.get(tok, 0) + 1
            if freq[tok] > 5:
                return False, f"ULANGAN_BERLEBIHAN:{tok}"

    if disallow_dangling_start and tokens and tokens[0] in DANGLING_START_WORDS:
        return False, f"AYAT_PERMULAAN_TERGANTUNG:{tokens[0]}"

    return True, "OK"


def sanitize_poll_option_50chars(raw_opt: str, max_len: int = MASTODON_POLL_OPTION_MAX_CHARS) -> str:
    """Memastikan setiap pilihan undian Mastodon bersih, unik, dan wajib <= 48 aksara."""
    s = normalize_mojibake(raw_opt or "")
    s = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        s,
    )
    s = re.sub(r"^(?:[\-\*\•]+|\d+[.)\]:\-]|[A-Da-d][.)\]:\-]|pilihan\s*\d+\s*[:\-])\s*", "", s, flags=re.IGNORECASE).strip()
    s = s.strip('"').strip("'").rstrip(".,;")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    sp = cut.rfind(" ")
    if sp >= 18:
        return cut[:sp].rstrip(".,;:-").strip()
    return cut.strip()


def finalize_poll_options(raw_options: List[str], fallback_options: List[str]) -> List[str]:
    """Menyusun 2 hingga 4 pilihan unik yang mematuhi had keras Mastodon API."""
    cleaned: List[str] = []
    seen_lower: set = set()

    for item in raw_options + fallback_options:
        opt = sanitize_poll_option_50chars(item, max_len=MASTODON_POLL_OPTION_MAX_CHARS)
        if len(opt) < 2:
            continue
        low = opt.lower()
        if low in seen_lower:
            continue
        seen_lower.add(low)
        cleaned.append(opt)
        if len(cleaned) >= 4:
            break

    return cleaned[:4]


def effective_mastodon_length(text: str) -> int:
    replaced = re.sub(r"https?://\S+", "X" * MASTODON_URL_CHAR_COST, text or "")
    return len(replaced)


def trim_to_complete_sentence(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if effective_mastodon_length(cleaned) <= max_chars:
        stripped = cleaned.strip()
        if stripped and stripped[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", stripped[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return stripped

    limit_idx = min(len(cleaned), max_chars)
    while limit_idx > 40 and effective_mastodon_length(cleaned[:limit_idx]) > max_chars:
        limit_idx -= 1
    sliced = cleaned[:limit_idx]
    ends = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(ends):
        cand = sliced[:pos].strip()
        words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
        if len(cand) >= 45 and (not words or words[-1] not in DANGLING_END_WORDS):
            return cand
    sp = sliced.rfind(" ")
    if sp > 35:
        cand2 = sliced[:sp].strip().rstrip(",;:-")
        words2 = re.findall(r"[a-zA-Z0-9\-]+", cand2.lower())
        if words2 and words2[-1] in DANGLING_END_WORDS and len(words2) > 2:
            last_w_pos = cand2.lower().rfind(words2[-1])
            cand2 = cand2[:last_w_pos].strip().rstrip(",;:-")
        return f"{cand2}?" if cand2 else sliced.strip()
    return sliced.strip()


def format_shopee_short_label(product: Dict[str, Any]) -> str:
    raw_tier = str(product.get("storage_tier") or "Pendrive PS2").replace("_", " ").strip()
    raw_tier = re.sub(r"\bOr\b", "/", raw_tier, flags=re.IGNORECASE)
    raw_tier = re.sub(r"\b(\d+)gb\b", lambda m: f"{m.group(1)}GB", raw_tier, flags=re.IGNORECASE)
    if "multi" in raw_tier.lower():
        raw_tier = "Pendrive / HDD PS2"
    compat = str(product.get("compatibility") or "")
    if compat == "MATRIX_ONLY":
        return f"{raw_tier} PS2 Matrix"
    if compat == "NON_MATRIX_OPL_SET":
        return f"Set {raw_tier} + Mod Card"
    if compat == "MOD_CARD_ONLY":
        return "Mod Card OPL + Code Breaker"
    return f"{raw_tier} Plug & Play"


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA M26 (`< 26 MB` AUTO-SPLIT + `?mode=ro` + REDIS)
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


def _open_readonly_sqlite(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


class MastodonPollsStore:
    """
    - Baca & Tulis: `data/ps2_mastodon_polls_history.db` sahaja (Auto-Split < 26 MB).
    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
    - Redis 10 Akaun: `ps2art_redis` (`F03_scraper_redis_sharded.py`).
    """

    def __init__(self, db_path: Path = MASTODON_POLLS_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_polls_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    archetype TEXT NOT NULL,
                    mood_code TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    source_ref_id TEXT DEFAULT '',
                    game_titles TEXT DEFAULT '',
                    question_bm TEXT NOT NULL,
                    question_hash TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    multiple_choice INTEGER NOT NULL DEFAULT 0,
                    expires_in_sec INTEGER NOT NULL DEFAULT 86400,
                    post1_text TEXT NOT NULL,
                    reply1_type TEXT NOT NULL,
                    reply1_text TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    poll_status_id TEXT DEFAULT '',
                    poll_status_url TEXT DEFAULT '',
                    reply1_status_id TEXT DEFAULT '',
                    reply1_status_url TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m26_epoch ON mastodon_polls_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m26_qhash ON mastodon_polls_history(question_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m26_src ON mastodon_polls_history(source_ref_id)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.commit()
        finally:
            conn.close()
        if self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            _clean_wal(self.db_path)
            return

        existing = sorted(DATA_DIR.glob("ps2_mastodon_polls_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_polls_history_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM mastodon_polls_history").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM mastodon_polls_history ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(mastodon_polls_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO mastodon_polls_history ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM mastodon_polls_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_polls_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_recent_history(self, limit: int = 25) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM mastodon_polls_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def is_source_used(self, source_ref_id: str, now_epoch: int) -> bool:
        if not source_ref_id:
            return False
        cutoff = now_epoch - (EXACT_COOLDOWN_DAYS * 86400)
        try:
            dup, _ = ps2art_redis.is_duplicate_fingerprint(f"m26_src:{source_ref_id}")
            if dup:
                return True
        except Exception:
            pass
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT id FROM mastodon_polls_history WHERE source_ref_id = ? AND posted_epoch > ? LIMIT 1",
                (source_ref_id, cutoff),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def is_question_unique(self, question_bm: str, recent: List[Dict[str, Any]]) -> bool:
        norm = re.sub(r"\s+", " ", question_bm.strip().lower())
        q_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        try:
            dup, _ = ps2art_redis.is_duplicate_fingerprint(f"m26_qhash:{q_hash}")
            if dup:
                return False
        except Exception:
            pass
        cand_toks = set(re.findall(r"\b[a-z0-9]{3,}\b", norm))
        for prev in recent[:15]:
            if str(prev.get("question_hash") or "") == q_hash:
                return False
            prev_q = re.sub(r"\s+", " ", str(prev.get("question_bm") or "").strip().lower())
            prev_toks = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_q))
            if cand_toks and prev_toks:
                jacc = len(cand_toks & prev_toks) / max(1, len(cand_toks | prev_toks))
                if jacc >= 0.78:
                    return False
        return True

    def pick_shopee_product_readonly(
        self,
        preferred_compat: str,
        recent: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        conn = _open_readonly_sqlite(SHOPEE_PRODUCTS_DB_PATH)
        if conn is None:
            return None
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            return None

        recent_codes = [str(r.get("shopee_product_code") or "") for r in recent[:5] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""
        non_repeat = [r for r in rows if str(r["product_code"]) != last_code] or rows
        matched = [r for r in non_repeat if str(r.get("compatibility") or "") == preferred_compat]
        pool = matched if matched else non_repeat

        by_code = {str(r["product_code"]): r for r in pool}
        picked = ps2art_redis.pick_least_used_item(
            pool_name="m26_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:4],
        )
        return by_code.get(picked or "", pool[0])

    def save_record(self, rec: Dict[str, Any], dry_run: bool = False) -> None:
        if dry_run:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO mastodon_polls_history (
                    posted_at_iso, posted_epoch, run_env, archetype, mood_code,
                    opener_id, source_ref_id, game_titles, question_bm, question_hash,
                    options_json, multiple_choice, expires_in_sec, post1_text,
                    reply1_type, reply1_text, shopee_product_code, shopee_url,
                    poll_status_id, poll_status_url, reply1_status_id, reply1_status_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["archetype"],
                    rec["mood_code"],
                    rec["opener_id"],
                    rec["source_ref_id"],
                    rec["game_titles"],
                    rec["question_bm"],
                    rec["question_hash"],
                    json.dumps(rec["options"], ensure_ascii=False),
                    1 if rec["multiple_choice"] else 0,
                    int(rec["expires_in_sec"]),
                    rec["post1_text"],
                    rec["reply1_type"],
                    rec["reply1_text"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["poll_status_id"],
                    rec["poll_status_url"],
                    rec["reply1_status_id"],
                    rec["reply1_status_url"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            post_uid = f"m26_{rec['posted_epoch']}_{rec['question_hash'][:10]}"
            ps2art_redis.save_published_post(
                post_uid=post_uid,
                post_meta={
                    "platform": "mastodon_poll",
                    "published_at": rec["posted_epoch"],
                    "archetype": rec["archetype"],
                    "game_titles": rec["game_titles"],
                    "poll_status_id": rec["poll_status_id"],
                },
                dedup_fingerprint=f"m26_qhash:{rec['question_hash']}",
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            if rec["source_ref_id"]:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m26_src:{rec['source_ref_id']}",
                    post_uid=post_uid,
                    ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
                )
            ps2art_redis.increment_rotation_score("m26_archetypes", rec["archetype"], delta=1.0)
            ps2art_redis.increment_rotation_score("m26_opener_styles", rec["opener_id"], delta=1.0)
            ps2art_redis.increment_rotation_score("m26_mood_presets", rec["mood_code"], delta=1.0)
            if rec["shopee_product_code"]:
                ps2art_redis.increment_rotation_score("m26_shopee_products", rec["shopee_product_code"], delta=1.0)
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan skor Redis (F03): {exc}[/yellow]")


# ==============================================================================
# 5. PEMBINA BAHAN UNDIAN DINAMIK (5 KATEGORI + KATALOG RO + M07 OCR)
# ==============================================================================
def _clean_skraper_title(raw_title: str) -> str:
    t = normalize_mojibake(raw_title)
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


def _fetch_catalog_games_readonly(
    limit: int = 80,
    forced_game: str = "",
    require_year: bool = False,
) -> List[Dict[str, Any]]:
    conn = _open_readonly_sqlite(SKRAPER_CATALOG_DB_PATH)
    if conn is None:
        return []
    conn.row_factory = sqlite3.Row
    try:
        if forced_game.strip():
            rows = conn.execute(
                """
                SELECT * FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND LOWER(title) LIKE ?
                LIMIT 10
                """,
                (f"%{forced_game.strip().lower()}%",),
            ).fetchall()
            if rows:
                out = [dict(r) for r in rows]
                for g in out:
                    g["clean_title"] = _clean_skraper_title(str(g.get("title") or ""))
                return out

        yr_cond = "AND LENGTH(TRIM(release_year)) = 4" if require_year else ""
        rows = conn.execute(
            f"""
            SELECT * FROM skraper_games
            WHERE catalog_status = 'READY'
              AND box2d_uploaded = 1
              AND screenshot_uploaded = 1
              AND LENGTH(TRIM(synopsis_en)) >= 70
              {yr_cond}
            ORDER BY RANDOM()
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out = [dict(r) for r in rows]
        for g in out:
            g["clean_title"] = _clean_skraper_title(str(g.get("title") or ""))
        return out
    finally:
        conn.close()


def _http_get_text(url: str, timeout: float = 14.0) -> Tuple[int, str]:
    try:
        with httpx.Client(headers=HTTP_HEADERS, follow_redirects=True, timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 200 and r.text:
                return 200, r.text
    except Exception:
        pass
    try:
        r2 = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True)
        return r2.status_code, r2.text
    except Exception as exc:
        return 0, str(exc)


def build_poll_blueprint(
    store: MastodonPollsStore,
    pools_cfg: Dict[str, Any],
    archetype: str,
    now_epoch: int,
    forced_game: str = "",
) -> Dict[str, Any]:
    """Menyediakan fakta sumber, pilihan awal selamat, tempoh undian & URL media Reply #1."""
    arch = archetype.upper().strip()

    # 1. HEAD_TO_HEAD_DUEL (Pertarungan 1v1 dua permainan PS2)
    if arch == "HEAD_TO_HEAD_DUEL":
        games = _fetch_catalog_games_readonly(limit=100, forced_game=forced_game)
        if len(games) >= 2:
            g1 = games[0]
            g1_genre = str(g1.get("genre") or "").split(",")[0].strip().lower()
            same_genre = [
                g for g in games[1:]
                if g["clean_title"].lower() != g1["clean_title"].lower()
                and g1_genre
                and g1_genre in str(g.get("genre") or "").lower()
            ]
            g2 = same_genre[0] if same_genre else next(
                (g for g in games[1:] if g["clean_title"].lower() != g1["clean_title"].lower()),
                games[1],
            )
            src_id = f"duel_{g1['game_uid']}_{g2['game_uid']}"
            t1 = sanitize_poll_option_50chars(f"{g1['clean_title']} ({g1.get('release_year') or 'PS2'})")
            t2 = sanitize_poll_option_50chars(f"{g2['clean_title']} ({g2.get('release_year') or 'PS2'})")
            fallback_opts = [t1, t2, "Dua-dua legenda PS2!", "Tak pernah main lagi"]
            fact_sheet = (
                f"KATEGORI UNDIAN: Pertarungan Klasik 1v1 PS2\n"
                f"- Game A: {g1['clean_title']} ({g1.get('release_year') or 'PS2'}) | Genre: {g1.get('genre')} | Penerbit: {g1.get('publisher')}\n"
                f"  Sinopsis A: {normalize_mojibake(str(g1.get('synopsis_en') or ''))[:400]}\n"
                f"- Game B: {g2['clean_title']} ({g2.get('release_year') or 'PS2'}) | Genre: {g2.get('genre')} | Penerbit: {g2.get('publisher')}\n"
                f"  Sinopsis B: {normalize_mojibake(str(g2.get('synopsis_en') or ''))[:400]}"
            )
            media_urls = [
                u for u in (str(g1.get("box2d_proxy_url") or ""), str(g2.get("box2d_proxy_url") or ""))
                if u.startswith("http")
            ]
            return {
                "archetype": "HEAD_TO_HEAD_DUEL",
                "source_ref_id": src_id,
                "game_titles": f"{g1['clean_title']} vs {g2['clean_title']}",
                "fact_sheet": fact_sheet,
                "fallback_question": f"Antara {g1['clean_title']} dengan {g2['clean_title']}, game PS2 mana paling padu dan susah nak berhenti main?",
                "fallback_options": fallback_opts,
                "fixed_options": [t1, t2],
                "multiple_choice": False,
                "expires_in": 86400,
                "preferred_compat": "UNIVERSAL_STORAGE",
                "media_urls": media_urls[:2],
                "media_alt": f"Kulit kotak {g1['clean_title']} dan {g2['clean_title']} PlayStation 2",
                "topic_tag": "#PS2Duel",
            }

    # 2. CATALOG_TRIVIA_QUIZ (Teka Fakta Tahun Rilis / Pembangun / Genre)
    if arch == "CATALOG_TRIVIA_QUIZ":
        games = _fetch_catalog_games_readonly(limit=80, forced_game=forced_game, require_year=True)
        for g in games:
            src_id = f"trivia_{g['game_uid']}"
            if not forced_game and store.is_source_used(src_id, now_epoch):
                continue
            try:
                true_yr = int(str(g.get("release_year") or "2004")[:4])
            except Exception:
                true_yr = 2004
            decoy_pool = [y for y in range(2000, 2009) if y != true_yr]
            decoys = sorted(random.sample(decoy_pool, 3))
            yr_opts = sorted([str(true_yr)] + [str(y) for y in decoys])
            opts = [f"Tahun {y}" for y in yr_opts]
            fact_sheet = (
                f"KATEGORI UNDIAN: Kuiz Trivia Tarikh Pelancaran PS2\n"
                f"- Tajuk Permainan: {g['clean_title']} ({g.get('region') or 'USA'})\n"
                f"- JAWAPAN SEBENAR (RAHSIA UNTUK REPLY #1 SAHAJA): Tahun {true_yr} ({g.get('release_date') or true_yr})\n"
                f"- Pembangun / Penerbit: {g.get('developer')} / {g.get('publisher')}\n"
                f"- Genre: {g.get('genre')}\n"
                f"- Sinopsis: {normalize_mojibake(str(g.get('synopsis_en') or ''))[:450]}\n"
                f"PERINGATAN: Dalam soalan undian utama, JANGAN bocorkan jawapan Tahun {true_yr}! Jawapan sebenar hanya didedahkan dalam Reply #1."
            )
            media_urls = [
                u for u in (str(g.get("screenshot_proxy_url") or ""), str(g.get("box2d_proxy_url") or ""))
                if u.startswith("http")
            ]
            return {
                "archetype": "CATALOG_TRIVIA_QUIZ",
                "source_ref_id": src_id,
                "game_titles": g["clean_title"],
                "fact_sheet": fact_sheet,
                "fallback_question": f"Uji ingatan geng PS2! Tahun bilakah permainan klasik {g['clean_title']} mula dilancarkan di konsol PlayStation 2?",
                "fallback_options": opts,
                "fixed_options": opts,
                "multiple_choice": False,
                "expires_in": 86400,
                "preferred_compat": "UNIVERSAL_STORAGE",
                "media_urls": media_urls[:2],
                "media_alt": f"Paparan permainan {g['clean_title']} di PlayStation 2",
                "topic_tag": "#PS2Trivia",
            }

    # 3. MULTI_CHOICE_CHECKLIST (Senarai Semak 4 Game Berganda - poll[multiple]=true)
    if arch == "MULTI_CHOICE_CHECKLIST":
        games = _fetch_catalog_games_readonly(limit=100, forced_game=forced_game)
        unique_games: List[Dict[str, Any]] = []
        seen_t: set = set()
        for g in games:
            low = g["clean_title"].lower()
            if low not in seen_t:
                seen_t.add(low)
                unique_games.append(g)
            if len(unique_games) >= 4:
                break
        if len(unique_games) >= 4:
            opts = [sanitize_poll_option_50chars(g["clean_title"]) for g in unique_games]
            titles_joined = ", ".join(g["clean_title"] for g in unique_games)
            src_id = "multi_" + "_".join(str(g["game_uid"])[:6] for g in unique_games)
            fact_sheet = (
                f"KATEGORI UNDIAN: Senarai Semak Nostalgia Multi-Pilihan (Boleh tanda lebih dari satu)\n"
                f"- 4 Tajuk PS2: {titles_joined}\n"
                f"- Arahan: Ajak pengikut menanda SEMUA tajuk daripada senarai 4 game ini yang pernah mereka main atau tamatkan zaman PS2."
            )
            media_urls = [
                u for u in (
                    str(unique_games[0].get("box2d_proxy_url") or ""),
                    str(unique_games[1].get("box2d_proxy_url") or ""),
                )
                if u.startswith("http")
            ]
            return {
                "archetype": "MULTI_CHOICE_CHECKLIST",
                "source_ref_id": src_id,
                "game_titles": titles_joined,
                "fact_sheet": fact_sheet,
                "fallback_question": "Senarai semak nostalgia PS2! Boleh tanda lebih daripada satu—game mana antara 4 tajuk ni korang pernah tamatkan dulu?",
                "fallback_options": opts,
                "fixed_options": opts,
                "multiple_choice": True,
                "expires_in": 172800,
                "preferred_compat": "UNIVERSAL_STORAGE",
                "media_urls": media_urls[:2],
                "media_alt": f"Koleksi kulit kotak {titles_joined}",
                "topic_tag": "#PS2Collection",
            }

    # 4. COMMUNITY_PULSE_POLL (Sumber Komuniti PSX-Place / Reddit + M07 OCR)
    if arch == "COMMUNITY_PULSE_POLL":
        feeds = list(pools_cfg.get("psx_feeds") or [])
        random.shuffle(feeds)
        for feed_url in feeds:
            code, xml_txt = _http_get_text(feed_url, timeout=14.0)
            if code != 200 or not xml_txt:
                continue
            try:
                root = ET.fromstring(xml_txt.encode("utf-8", errors="ignore"))
                for item in root.findall(".//item")[:10]:
                    t_el = item.find("title")
                    d_el = item.find("description")
                    g_el = item.find("guid")
                    title = normalize_mojibake(t_el.text if t_el is not None and t_el.text else "")
                    raw_desc = d_el.text if d_el is not None and d_el.text else ""
                    guid = (g_el.text or title).strip() if g_el is not None else title
                    if not title or len(title) < 12:
                        continue
                    src_id = f"psxpoll_{hashlib.sha1(guid.encode('utf-8')).hexdigest()[:12]}"
                    if store.is_source_used(src_id, now_epoch):
                        continue
                    clean_desc = re.sub(r"<[^>]+>", " ", html.unescape(raw_desc))
                    clean_desc = re.sub(r"\s+", " ", clean_desc).strip()[:650]
                    img_urls = re.findall(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', raw_desc, re.IGNORECASE)
                    ocr_note = ""
                    if img_urls:
                        ocr_res = mastodon_vision_ocr.analyze_images_up_to_2(
                            image_sources=img_urls[:1],
                            topic_hint=title,
                            temp_work_dir=OCR_WORK_DIR,
                            auto_unload=True,
                        )
                        ocr_note = str(ocr_res.get("ocr_summary") or "").strip()
                        for f_tmp in OCR_WORK_DIR.glob("m07_ocr384_*.jpg"):
                            f_tmp.unlink(missing_ok=True)
                    ocr_line = f"\n- Bacaan Visual OCR (384px): {ocr_note}" if ocr_note else ""
                    fact_sheet = (
                        f"KATEGORI UNDIAN: Isu & Perbincangan Komuniti PS2 Homebrew / OPL (PSX-Place)\n"
                        f"- Tajuk Perbincangan: {title}\n"
                        f"- Ringkasan: {clean_desc}{ocr_line}\n"
                        f"- Arahan: Bina soalan undian pendapat komuniti PS2 berpandukan topik ini bersama 3-4 pilihan jawapan ringkas (<= 45 aksara setiap pilihan)."
                    )
                    return {
                        "archetype": "COMMUNITY_PULSE_POLL",
                        "source_ref_id": src_id,
                        "game_titles": title[:90],
                        "fact_sheet": fact_sheet,
                        "fallback_question": f"Komuniti PS2 tengah rancak bincang pasal '{title[:65]}'. Korang masih aktif kemas kini setup OPL & homebrew PS2 kat rumah?",
                        "fallback_options": [
                            "Ya, sentiasa kemas kini OPL!",
                            "Guna versi lama asal stabil",
                            "Baru nak belajar setup PS2",
                            "Main pakai disc asal sahaja",
                        ],
                        "fixed_options": [],
                        "multiple_choice": False,
                        "expires_in": 86400,
                        "preferred_compat": "NON_MATRIX_OPL_SET",
                        "media_urls": [],
                        "media_alt": "",
                        "topic_tag": "#PS2Homebrew",
                    }
            except Exception:
                continue

    # 5. HARDWARE_SETUP_POLL (Fallback utama & kategori perkakasan PS2)
    hw_list = list(pools_cfg.get("hw_topics") or [])
    random.shuffle(hw_list)
    chosen_hw = next(
        (h for h in hw_list if not store.is_source_used(f"hw_{h['hw_id']}", now_epoch)),
        hw_list[0] if hw_list else None,
    )
    if chosen_hw:
        fact_sheet = (
            f"KATEGORI UNDIAN: Perkakasan & Setup Konsol PS2\n"
            f"- Topik Utama: {chosen_hw['question_seed']}\n"
            f"- Pilihan Tetap: {', '.join(chosen_hw['options'])}\n"
            f"- Rujukan Panduan: {chosen_hw.get('guide_url') or 'Panduan PS2 Retro Nostalgia'}"
        )
        return {
            "archetype": "HARDWARE_SETUP_POLL",
            "source_ref_id": f"hw_{chosen_hw['hw_id']}",
            "game_titles": chosen_hw["hw_id"],
            "fact_sheet": fact_sheet,
            "fallback_question": chosen_hw["question_seed"],
            "fallback_options": chosen_hw["options"],
            "fixed_options": chosen_hw["options"],
            "multiple_choice": False,
            "expires_in": 172800,
            "preferred_compat": chosen_hw["compat"],
            "media_urls": [],
            "media_alt": "",
            "topic_tag": "#PS2Hardware",
        }

    return {
        "archetype": "HARDWARE_SETUP_POLL",
        "source_ref_id": f"hw_default_{now_epoch}",
        "game_titles": "PS2 Setup",
        "fact_sheet": "Undian santai komuniti PlayStation 2 Malaysia.",
        "fallback_question": "Kalau diberi peluang balik ke zaman sekolah hujung minggu ni, genre game PS2 mana korang nak layan dulu?",
        "fallback_options": ["Action / Adventure", "Racing / Kereta", "RPG / Cerita Panjang", "Bola / Sukan Berdua"],
        "fixed_options": [],
        "multiple_choice": False,
        "expires_in": 86400,
        "preferred_compat": "UNIVERSAL_STORAGE",
        "media_urls": [],
        "media_alt": "",
        "topic_tag": "#PlayStation2",
    }


# ==============================================================================
# 6. ENJIN LLM STATELESS (`llm.reset()` + `n_ctx=8192` + `5000` TOKEN THINKING)
# ==============================================================================
def load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M26_N_CTX})...[/cyan]")
        return Llama(
            model_path=str(model_path),
            n_ctx=M26_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M26_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _call_llm_stateless(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = M26_MAX_TOKENS,
) -> Tuple[str, float]:
    t0 = time.perf_counter()
    llm.reset()
    usr_msg = (
        f"{user_prompt.strip()}\n\n"
        "(Fikirkan susunan ayat Bahasa Melayu Malaysia yang paling tepat dan semula jadi "
        "dalam <think>...</think> dahulu, kemudian tulis jawapan akhir sahaja selepas </think>.)"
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
        "max_tokens": max_tokens,
    }
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    try:
        resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
    except TypeError:
        resp = _chat_fn(**call_kwargs)
    raw_text = str(resp["choices"][0]["message"].get("content") or "")
    return raw_text, round(time.perf_counter() - t0, 2)


def generate_m26_poll_and_reply(
    llm: Any,
    store: MastodonPollsStore,
    mood: Dict[str, Any],
    blueprint: Dict[str, Any],
    opener: Dict[str, str],
    reply1_type: str,
    product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, Any],
    recent: List[Dict[str, Any]],
    server_char_limit: int,
) -> Dict[str, Any]:
    self_ref = random.choice(["admin", "min"])
    emojis = GUARD_BUNDLE["emojis"]
    em1_a = random.choice(emojis["POLL"])
    em1_b = random.choice(emojis["RETRO"])
    em2_a = random.choice(emojis["RETRO"])
    em2_b = random.choice(emojis["SHOP"] if reply1_type == "PROMO_SHOP_REPLY" else emojis["CHAT"])

    topic_tag = str(blueprint.get("topic_tag") or "#PlayStation2")
    hashtags = f"#PS2Malaysia #RetroGaming {topic_tag}"

    # --- Panggilan Stateless #1: Soalan Undian (+ Pilihan jika tidak ditetapkan) ---
    sys_poll = (
        (prompts_bundle["poll_system"] or "Anda ialah '{self_ref}', pengelola akaun Mastodon 'PS2 Retro Nostalgia'.").format(self_ref=self_ref)
        + f"\n\nMOOD PENULISAN ({mood['name']}): {mood['style']}"
        + f"\nGAYA PEMBUKA WAJIB ({opener['opener_id']}): {opener['guide']}"
    )

    fixed_opts: List[str] = list(blueprint.get("fixed_options") or [])
    if fixed_opts:
        usr_poll = (
            f"{blueprint['fact_sheet']}\n\n"
            f"Pilihan undian sudah ditetapkan: {fixed_opts}\n"
            "Tulis 1 hingga 2 ayat soalan undian komuniti dalam Bahasa Melayu Malaysia (120 hingga 260 aksara) "
            "yang berakhir dengan tanda soal (?) tanpa menyenaraikan semula pilihan di dalam teks:"
        )
    else:
        usr_poll = (
            f"{blueprint['fact_sheet']}\n\n"
            "Tulis soalan undian komuniti dalam Bahasa Melayu Malaysia mengikut format tepat ini:\n"
            "SOALAN: <1 hingga 2 ayat soalan ringkas 120-250 aksara berakhir dengan tanda soal>\n"
            "PILIHAN 1: <maksimum 42 aksara>\n"
            "PILIHAN 2: <maksimum 42 aksara>\n"
            "PILIHAN 3: <maksimum 42 aksara>\n"
            "PILIHAN 4: <maksimum 42 aksara>"
        )

    poll_question = ""
    gen_options: List[str] = []
    q_elapsed = 0.0

    for attempt in range(1, 5):
        raw_q, el_q = _call_llm_stateless(llm, sys_poll, usr_poll, mood, max_tokens=M26_MAX_TOKENS)
        q_elapsed = round(q_elapsed + el_q, 2)
        stripped_think = _strip_reasoning_think_block(raw_q)

        if fixed_opts:
            cand_q = clean_bm_text(stripped_think, self_ref=self_ref)
        else:
            m_q = re.search(r"SOALAN\s*:\s*(.+)", stripped_think, re.IGNORECASE)
            raw_q_part = m_q.group(1) if m_q else stripped_think.splitlines()[0]
            cand_q = clean_bm_text(raw_q_part, self_ref=self_ref)
            parsed_opts = re.findall(r"PILIHAN\s*\d+\s*:\s*(.+)", stripped_think, re.IGNORECASE)
            if len(parsed_opts) >= 2:
                gen_options = parsed_opts

        cand_q = trim_to_complete_sentence(cand_q, max_chars=290)
        if cand_q and not cand_q.endswith("?"):
            cand_q = cand_q.rstrip(".!") + "?"

        ok_bm, reason_bm = validate_bm_sentence(cand_q, min_len=55, disallow_dangling_start=False)
        if not ok_bm:
            console.print(f"[yellow]⚠️ Cubaan Soalan Undian #{attempt} ditolak ({reason_bm})...[/yellow]")
            continue
        if not store.is_question_unique(cand_q, recent):
            console.print(f"[yellow]⚠️ Cubaan Soalan Undian #{attempt} terlalu mirip rekod lama...[/yellow]")
            continue

        poll_question = cand_q
        break

    if not poll_question:
        poll_question = str(blueprint["fallback_question"])

    final_options = finalize_poll_options(
        raw_options=fixed_opts if fixed_opts else gen_options,
        fallback_options=list(blueprint["fallback_options"]),
    )
    if len(final_options) < 2:
        final_options = ["Setuju sangat!", "Kurang pasti lagi"]

    p1_tpl = random.choice(GUARD_BUNDLE["post1_templates"])
    post1_text = p1_tpl.format(
        em_a=em1_a,
        em_b=em1_b,
        poll_question=poll_question,
        hashtags=hashtags,
    ).strip()
    if effective_mastodon_length(post1_text) > min(490, server_char_limit - 10):
        post1_text = trim_to_complete_sentence(post1_text, max_chars=min(490, server_char_limit - 10))

    # --- Panggilan Stateless #2: Ulasan Sambungan / Jawapan Trivia untuk Reply #1 ---
    sys_r1 = (
        (prompts_bundle["reply1_system"] or "Anda ialah '{self_ref}', pengelola akaun Mastodon 'PS2 Retro Nostalgia'.").format(self_ref=self_ref)
        + f"\n\nMOOD PENULISAN ({mood['name']}): {mood['style']}"
    )
    usr_r1 = (
        f"{blueprint['fact_sheet']}\n"
        f"SOALAN UNDIAN UTAMA: {poll_question}\n"
        f"PILIHAN UNDIAN: {', '.join(final_options)}\n\n"
        "Tulis 1 hingga 2 ayat ulasan sambungan dalam Bahasa Melayu Malaysia (100 hingga 175 aksara) untuk Balasan Pertama "
        "(jika kategori Kuiz Trivia, wajib nyatakan jawapan tahun sebenar dengan jelas):"
    )

    cont_text = ""
    r1_elapsed = 0.0
    for attempt in range(1, 5):
        raw_r, el_r = _call_llm_stateless(llm, sys_r1, usr_r1, mood, max_tokens=M26_MAX_TOKENS)
        r1_elapsed = round(r1_elapsed + el_r, 2)
        cleaned_r = clean_bm_text(raw_r, self_ref=self_ref)
        fitted_r = trim_to_complete_sentence(cleaned_r, max_chars=185)
        ok_r, reason_r = validate_bm_sentence(fitted_r, min_len=55, disallow_dangling_start=True)
        if ok_r:
            cont_text = fitted_r
            break
        console.print(f"[yellow]⚠️ Cubaan Reply #1 #{attempt} ditolak ({reason_r})...[/yellow]")

    if not cont_text:
        cont_text = (
            f"Setiap pilihan dalam undian {blueprint['game_titles']} ni memang ada peminat dan kenangan tersendiri "
            f"di konsol PlayStation 2."
        )

    if reply1_type == "PROMO_SHOP_REPLY" and product:
        p_name = format_shopee_short_label(product)
        s_url = str(product.get("shopee_url") or "").strip()
        shop_tpl = random.choice(GUARD_BUNDLE["shop_templates"])
        reply1_text = shop_tpl.format(
            em_a=em2_a,
            em_b=em2_b,
            cont_text=cont_text,
            product_name=p_name,
            shopee_url=s_url,
            hashtags=hashtags,
        ).strip()
    else:
        inter_tpl = random.choice(GUARD_BUNDLE["interaction_templates"])
        reply1_text = inter_tpl.format(
            em_a=em2_a,
            em_b=em2_b,
            cont_text=cont_text,
            hashtags=hashtags,
        ).strip()

    if effective_mastodon_length(reply1_text) > min(490, server_char_limit - 10):
        reply1_text = trim_to_complete_sentence(reply1_text, max_chars=min(490, server_char_limit - 10))

    q_hash = hashlib.sha256(poll_question.lower().encode("utf-8")).hexdigest()
    return {
        "persona_ref": self_ref,
        "question_bm": poll_question,
        "question_hash": q_hash,
        "options": final_options,
        "post1_text": post1_text,
        "post1_chars": effective_mastodon_length(post1_text),
        "reply1_text": reply1_text,
        "reply1_chars": effective_mastodon_length(reply1_text),
        "q_elapsed_sec": q_elapsed,
        "r1_elapsed_sec": r1_elapsed,
    }


# ==============================================================================
# 7. KLIEN REST API MASTODON (UNDIAN NATIF + VISUAL REPLY #1)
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


def _fetch_b2_media_bytes(url: str) -> Optional[bytes]:
    clean_url = (url or "").strip()
    if not clean_url:
        return None
    if b2_proxy_client is not None:
        for fn_name in ("download_bytes", "fetch_bytes", "get_bytes", "download_from_proxy"):
            fn = getattr(b2_proxy_client, fn_name, None)
            if callable(fn):
                try:
                    data = fn(clean_url)
                    if isinstance(data, (bytes, bytearray)) and len(data) > 0:
                        return bytes(data)
                except Exception:
                    pass
    try:
        r = requests.get(clean_url, timeout=60)
        if r.status_code == 200 and len(r.content) > 512:
            return r.content
    except Exception:
        pass
    return None


class MastodonPollClient:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.max_characters: int = 500
        self.acct: str = ""

    def verify_and_detect_limits(self) -> Dict[str, Any]:
        acc_resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        acc_resp.raise_for_status()
        acc = acc_resp.json()
        host = urlparse(self.base_url).netloc
        self.acct = f"@{acc.get('username', '')}@{host}"
        try:
            inst_resp = requests.get(f"{self.base_url}/api/v2/instance", headers=self.headers, timeout=15)
            if inst_resp.status_code == 200:
                mc = ((inst_resp.json().get("configuration") or {}).get("statuses") or {}).get("max_characters")
                if mc and int(mc) > 0:
                    self.max_characters = int(mc)
        except Exception:
            pass
        return acc

    def upload_media(self, file_bytes: bytes, *, filename: str, mime_type: str, description: str) -> str:
        resp = requests.post(
            f"{self.base_url}/api/v2/media",
            headers={"Authorization": f"Bearer {self.access_token}"},
            files={"file": (filename, file_bytes, mime_type)},
            data={"description": description[:1500]},
            timeout=90,
        )
        if resp.status_code == 404:
            resp = requests.post(
                f"{self.base_url}/api/v1/media",
                headers={"Authorization": f"Bearer {self.access_token}"},
                files={"file": (filename, file_bytes, mime_type)},
                data={"description": description[:1500]},
                timeout=90,
            )
        resp.raise_for_status()
        media_id = str(resp.json().get("id") or "").strip()
        if resp.status_code == 202 and media_id:
            for _ in range(20):
                time.sleep(1.5)
                chk = requests.get(f"{self.base_url}/api/v1/media/{media_id}", headers=self.headers, timeout=15)
                if chk.status_code == 200:
                    break
        return media_id

    def publish_poll_status(
        self,
        *,
        status_text: str,
        options: List[str],
        expires_in: int = 86400,
        multiple: bool = False,
    ) -> Dict[str, str]:
        payload: Dict[str, Any] = {
            "status": status_text,
            "language": "ms",
            "visibility": "public",
            "poll": {
                "options": [opt[:50] for opt in options[:4]],
                "expires_in": int(expires_in),
                "multiple": bool(multiple),
                "hide_totals": False,
            },
        }
        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers={**self.headers, "Content-Type": "application/json"},
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "id": str(data.get("id") or ""),
            "url": str(data.get("url") or ""),
        }

    def publish_reply_status(
        self,
        *,
        status_text: str,
        in_reply_to_id: str,
        media_ids: Optional[List[str]] = None,
    ) -> Dict[str, str]:
        payload: Dict[str, Any] = {
            "status": status_text,
            "in_reply_to_id": str(in_reply_to_id),
            "language": "ms",
            "visibility": "public",
        }
        if media_ids:
            payload["media_ids"] = media_ids[:4]
        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers={**self.headers, "Content-Type": "application/json"},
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
# 8. ORKESTRATOR UTAMA CLI (`M26`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="M26: Enjin Undian Komuniti Retro Natif Mastodon (5 Kategori + Visual Reply #1 + Shopee Bersasar)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa terbit ke Mastodon.")
    parser.add_argument(
        "--archetype",
        type=str,
        default="",
        help="Paksa kategori undian: HEAD_TO_HEAD_DUEL, CATALOG_TRIVIA_QUIZ, MULTI_CHOICE_CHECKLIST, HARDWARE_SETUP_POLL, COMMUNITY_PULSE_POLL.",
    )
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk permainan tertentu dari katalog.")
    parser.add_argument(
        "--reply-type",
        type=str,
        default="",
        help="Paksa mod Reply #1: PROMO_SHOP_REPLY atau INTERACTION_REPLY.",
    )
    args = parser.parse_args()

    t_start = time.time()
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m26_mastodon_poll_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses M26 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = MastodonPollsStore(MASTODON_POLLS_DB_PATH)
        recent = store.get_recent_history(limit=25)
        prompts_bundle = load_m26_prompts_txt()
        pools_cfg = load_m26_pools_txt()

        client = MastodonPollClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        server_char_limit = 500
        acct_label = f"@ps2retro@{urlparse(client.base_url).netloc}"
        if not args.dry_run:
            client.verify_and_detect_limits()
            server_char_limit = client.max_characters
            acct_label = client.acct

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: UNDIAN KOMUNITI RETRO MASTODON (M26)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE MASTODON'} | Akaun: {acct_label}\n"
                f"Had Pelayan: {server_char_limit} aksara | Had Pilihan Undian: <= {MASTODON_POLL_OPTION_MAX_CHARS} aksara | "
                f"DB: {MASTODON_POLLS_DB_PATH.name} (<26MB)[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih Kategori Undian melalui Redis 10-Akaun
        all_archs = list(pools_cfg["archetypes"].keys())
        if args.archetype.strip().upper() in all_archs:
            chosen_arch = args.archetype.strip().upper()
        else:
            last_arch = str(recent[0].get("archetype") or "") if recent else ""
            avail_archs = [a for a in all_archs if a != last_arch] or all_archs
            picked_a = ps2art_redis.pick_least_used_item(
                pool_name="m26_archetypes",
                candidate_ids=avail_archs,
                exclude_ids=[last_arch] if last_arch else [],
            )
            chosen_arch = picked_a if (picked_a and picked_a in all_archs) else random.choice(avail_archs)

        # 2. Bina Bahan Sumber & Pilihan Undian
        blueprint = build_poll_blueprint(
            store=store,
            pools_cfg=pools_cfg,
            archetype=chosen_arch,
            now_epoch=now_epoch,
            forced_game=args.game,
        )

        # 3. Pilih Mood & Pembuka Ayat melalui Redis
        last_mood = str(recent[0].get("mood_code") or "") if recent else ""
        avail_moods = [m for m in M26_4_MOOD_PRESETS if m["code"] != last_mood] or M26_4_MOOD_PRESETS
        mood_map = {m["code"]: m for m in avail_moods}
        picked_m = ps2art_redis.pick_least_used_item(
            pool_name="m26_mood_presets",
            candidate_ids=list(mood_map.keys()),
            exclude_ids=[last_mood] if last_mood else [],
        )
        chosen_mood = mood_map.get(picked_m or "", random.choice(avail_moods))

        recent_openers = [str(r.get("opener_id") or "") for r in recent[:6] if r.get("opener_id")]
        opener_pool: List[Dict[str, str]] = cast(List[Dict[str, str]], prompts_bundle["openers"])
        opener_map = {o["opener_id"]: o for o in opener_pool}
        picked_o = ps2art_redis.pick_least_used_item(
            pool_name="m26_opener_styles",
            candidate_ids=list(opener_map.keys()),
            exclude_ids=recent_openers[:5],
        )
        chosen_opener = opener_map.get(picked_o or "", random.choice(opener_pool))

        # 4. Tentukan Mod Reply #1 (Trivia wajib interaksi dedah jawapan; Perkakasan utamakan Shopee)
        if args.reply_type.strip().upper() in ("PROMO_SHOP_REPLY", "INTERACTION_REPLY"):
            reply1_type = args.reply_type.strip().upper()
        elif blueprint["archetype"] == "CATALOG_TRIVIA_QUIZ":
            reply1_type = "INTERACTION_REPLY"
        elif blueprint["archetype"] == "HARDWARE_SETUP_POLL":
            reply1_type = "PROMO_SHOP_REPLY"
        else:
            reply1_type = "PROMO_SHOP_REPLY" if random.random() < 0.40 else "INTERACTION_REPLY"

        product: Optional[Dict[str, Any]] = None
        if reply1_type == "PROMO_SHOP_REPLY":
            product = store.pick_shopee_product_readonly(
                preferred_compat=str(blueprint.get("preferred_compat") or "UNIVERSAL_STORAGE"),
                recent=recent,
            )
            if not product:
                reply1_type = "INTERACTION_REPLY"

        # 5. Jana Teks Undian & Reply #1 secara Stateless
        llm = load_qwen_llm()
        try:
            gen = generate_m26_poll_and_reply(
                llm=llm,
                store=store,
                mood=chosen_mood,
                blueprint=blueprint,
                opener=chosen_opener,
                reply1_type=reply1_type,
                product=product,
                prompts_bundle=prompts_bundle,
                recent=recent,
                server_char_limit=server_char_limit,
            )
        finally:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
            del llm
            gc.collect()

        opts_preview = "\n".join(
            f"  [{'☑' if blueprint['multiple_choice'] else '🔘'}] {opt} ({len(opt)}/50 aks)"
            for opt in gen["options"]
        )
        dur_hours = int(blueprint["expires_in"] // 3600)
        mode_lbl = "PILIHAN BERGANDA (Multiple)" if blueprint["multiple_choice"] else "PILIHAN TUNGGAL (Single)"

        console.print(
            Panel(
                f"[bold yellow]1/2 UNDIAN UTAMA ({blueprint['archetype']} | {mode_lbl} | Tempoh: {dur_hours} Jam | {gen['post1_chars']}/{server_char_limit} aks):[/bold yellow]\n"
                f"[white]{gen['post1_text']}[/white]\n\n"
                f"[bold cyan]PILIHAN UNDIAN NATIF MASTODON:[/bold cyan]\n[green]{opts_preview}[/green]\n\n"
                f"[bold green]2/2 REPLY #1 ({reply1_type} | Media Katalog: {len(blueprint['media_urls'])} | {gen['reply1_chars']}/{server_char_limit} aks):[/bold green]\n"
                f"[cyan]{gen['reply1_text']}[/cyan]",
                title=f"Pratonton Undian Mastodon (M26) :: {blueprint['game_titles']}",
                border_style="green",
            )
        )

        p1_res = {"id": "DRY_RUN", "url": "DRY_RUN"}
        r1_res = {"id": "DRY_RUN", "url": "DRY_RUN"}

        if not args.dry_run:
            p1_res = client.publish_poll_status(
                status_text=gen["post1_text"],
                options=gen["options"],
                expires_in=int(blueprint["expires_in"]),
                multiple=bool(blueprint["multiple_choice"]),
            )
            console.print(f"[green]🚀 1/2 Undian Utama diterbitkan:[/green] {p1_res.get('url') or p1_res.get('id')}")

            r1_media_ids: List[str] = []
            for idx_m, m_url in enumerate(blueprint["media_urls"][:2], 1):
                raw_bytes = _fetch_b2_media_bytes(m_url)
                if raw_bytes:
                    is_png = m_url.lower().endswith(".png") or raw_bytes.startswith(b"\x89PNG")
                    m_id = client.upload_media(
                        raw_bytes,
                        filename=f"m26_poll_{now_epoch}_{idx_m}.{'png' if is_png else 'jpg'}",
                        mime_type="image/png" if is_png else "image/jpeg",
                        description=str(blueprint.get("media_alt") or blueprint["game_titles"]),
                    )
                    if m_id:
                        r1_media_ids.append(m_id)

            time.sleep(2.0)
            r1_res = client.publish_reply_status(
                status_text=gen["reply1_text"],
                in_reply_to_id=p1_res["id"],
                media_ids=r1_media_ids or None,
            )
            console.print(f"[green]🚀 2/2 Reply #1 ({reply1_type}) diterbitkan:[/green] {r1_res.get('url') or r1_res.get('id')}")
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Mastodon.[/yellow]")

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "archetype": blueprint["archetype"],
            "mood_code": chosen_mood["code"],
            "opener_id": chosen_opener["opener_id"],
            "source_ref_id": blueprint["source_ref_id"],
            "game_titles": blueprint["game_titles"],
            "question_bm": gen["question_bm"],
            "question_hash": gen["question_hash"],
            "options": gen["options"],
            "multiple_choice": bool(blueprint["multiple_choice"]),
            "expires_in_sec": int(blueprint["expires_in"]),
            "post1_text": gen["post1_text"],
            "reply1_type": reply1_type,
            "reply1_text": gen["reply1_text"],
            "shopee_product_code": str(product["product_code"]) if product else "",
            "shopee_url": str(product["shopee_url"]) if product else "",
            "poll_status_id": p1_res.get("id", ""),
            "poll_status_url": p1_res.get("url", ""),
            "reply1_status_id": r1_res.get("id", ""),
            "reply1_status_url": r1_res.get("url", ""),
        }
        store.save_record(final_rec, dry_run=args.dry_run)
        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Undian Komuniti Mastodon (M26)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Mood", f"{blueprint['archetype']} | {chosen_mood['code']}")
        tbl.add_row("1/2 Undian Utama", f"{p1_res.get('url') or p1_res.get('id')} ({len(gen['options'])} pilihan, {dur_hours}j)")
        tbl.add_row("2/2 Reply #1", f"{reply1_type} -> {r1_res.get('url') or r1_res.get('id')}")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("m26_mastodon_poll_lock", lock_token)


if __name__ == "__main__":
    main()
