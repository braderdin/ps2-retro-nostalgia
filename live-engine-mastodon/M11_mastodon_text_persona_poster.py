#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI TEXT-ONLY MASTODON POSTER (M11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M11_mastodon_text_persona_poster.py
#
# SUMBER DINAMIK KOMUNITI & FAKTA SEBENAR (TANPA SUDUT STATIK LAMA):
# 1. Reddit Multi-Subreddit (Teknologi, IT, AI, LLM, Retro & Games) + 3-5 Top Comments
# 2. PSX-Place (psx-place.com RSS Forum PS2 Homebrew / OPL / Berita)
# 3. Wikipedia / MediaWiki API (Fakta & Carian Dinamik Teknologi / AI / Konsol)
# 4. `ps2_skraper_catalog.db` (?mode=ro — Ulang Tahun Pelancaran & Sinopsis Rasmi)
#
# KAWALAN MEDIA & OCR:
# - Hantaran ke Mastodon: 100% TEKS SAHAJA (Tiada gambar dimuat naik).
# - Jika sumber mempunyai gambar, M07 (`M07_mastodon_vision_ocr.py`) dipanggil pada
#   384px, 2500 token, 1 gambar per sesi (`llm.reset()`), maksimum 2 gambar sahaja
#   untuk membaca konteks teks/visual sebelum model VLM dinyahmuat sepenuhnya.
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
from urllib.parse import quote, urlparse

import httpx
import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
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


# Import konfigurasi, 10-akaun Redis (F03), dan enjin OCR khusus Mastodon (M07) — SIFAR Vector DB
fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
m07_mod = _load_module("M07_mastodon_vision_ocr", CURRENT_DIR / "M07_mastodon_vision_ocr.py")

ps2art_redis = f03.ps2art_redis
mastodon_vision_ocr = m07_mod.mastodon_vision_ocr

MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
OCR_WORK_DIR: Path = TEMP_DIR / "m11_m07_ocr_work"

# Pangkalan Data Eksklusif M11 (Baca & Tulis)
MASTODON_PERSONA_DB_PATH: Path = DATA_DIR / "ps2_mastodon_posts_history.db"

# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m11_last_mastodon_persona.json"

# Tepat 3 Fail .txt untuk M11 dalam live-engine-mastodon/prompts/
M11_PROMPTS_TXT: Path = PROMPTS_DIR / "m11_prompts_bm.txt"
M11_SOURCES_TXT: Path = PROMPTS_DIR / "m11_sources_pool.txt"
M11_GUARD_TXT: Path = PROMPTS_DIR / "m11_replies_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

MASTODON_MAX_TOKENS: int = 5000
MASTODON_URL_CHAR_COST: int = 23
DB_MAX_SPLIT_BYTES: int = 30 * 1024 * 1024  # Auto-split 30MB
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_COOLDOWN_DAYS: int = 7
SIMILAR_JACCARD_THRESHOLD: float = 0.85

HTTP_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-mastodon-curator:v2.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 HINGGA 0.52)
# ==============================================================================
M11_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_TEKNIKAL",
        "name": "Mood 1 :: Fakta & Perbincangan Teknikal",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style": (
            "Gaya penerangan yang jelas, padat dengan fakta teknikal, dan mudah difahami komuniti di Malaysia. "
            "Huraikan inti pati topik serta pandangan komuniti secara terus terang."
        ),
    },
    {
        "code": "M2_ULASAN_KOLEKTOR",
        "name": "Mood 2 :: Ulasan Pemerhati Teknologi & Retro",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya perkongsian matang seorang peminat teknologi dan pengumpul konsol berusia 35 tahun di Malaysia "
            "yang menghargai inovasi serta berkongsi pandangan jujur."
        ),
    },
    {
        "code": "M3_SEMBANG_KOMUNITI",
        "name": "Mood 3 :: Sembang Santai & Pancing Balasan",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya borak mesra macam kawan lama yang suka bertukar fikiran tentang perkembangan dunia IT, AI, "
            "dan gaming dalam Bahasa Melayu Malaysia semula jadi."
        ),
    },
    {
        "code": "M4_NOSTALGIA_EKSPRESIF",
        "name": "Mood 4 :: Penceritaan Hidup & Refleksi",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style": (
            "Gaya penceritaan hidup yang menghubungkan perkembangan teknologi dan permainan dahulu dengan "
            "suasana pengguna masa kini secara semula jadi."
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
# 2. PEMUAT 3 FAIL `.TXT` (`m11_prompts_bm.txt`, `m11_sources_pool.txt`, `m11_replies_guard.txt`)
# ==============================================================================
def load_m11_prompts_txt() -> Dict[str, Any]:
    post1_lines: List[str] = []
    reply1_lines: List[str] = []
    openers: List[Dict[str, str]] = []
    sec = ""

    if M11_PROMPTS_TXT.exists():
        for raw in M11_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[POST1_SYSTEM_PROMPT]" in up:
                    sec = "P1"
                elif "[REPLY1_SYSTEM_PROMPT]" in up:
                    sec = "R1"
                elif "[OPENER_STYLES]" in up:
                    sec = "OP"
                continue
            if sec == "P1":
                post1_lines.append(raw)
            elif sec == "R1":
                reply1_lines.append(raw)
            elif sec == "OP" and "=>" in s:
                oid, guide = [x.strip() for x in s.split("=>", 1)]
                if oid and guide:
                    openers.append({"opener_id": oid, "guide": guide})

    if not openers:
        openers = [
            {
                "opener_id": "OP01_SOALAN_TERUS",
                "guide": "Buka perbualan terus dengan satu persoalan spontan yang mencuit rasa ingin tahu pembaca.",
            }
        ]

    return {
        "post1_system": "\n".join(post1_lines).strip(),
        "reply1_system": "\n".join(reply1_lines).strip(),
        "openers": openers,
    }


def load_m11_sources_txt() -> Dict[str, List[str]]:
    subreddits: List[str] = []
    psxplace_feeds: List[str] = []
    wiki_topics: List[str] = []
    wiki_seeds: List[str] = []
    sec = ""

    if M11_SOURCES_TXT.exists():
        for raw in M11_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[REDDIT_SUBREDDITS]" in up:
                    sec = "SUBS"
                elif "[PSX_PLACE_FEEDS]" in up:
                    sec = "PSX"
                elif "[WIKIPEDIA_TOPICS]" in up:
                    sec = "WIKI_T"
                elif "[WIKIPEDIA_SEARCH_SEEDS]" in up:
                    sec = "WIKI_S"
                continue
            if sec == "SUBS":
                for tok in s.split(","):
                    t_clean = tok.strip()
                    if t_clean and t_clean not in subreddits:
                        subreddits.append(t_clean)
            elif sec == "PSX":
                psxplace_feeds.append(s)
            elif sec == "WIKI_T":
                wiki_topics.append(s)
            elif sec == "WIKI_S":
                wiki_seeds.append(s)

    if not subreddits:
        subreddits = ["ps2", "retrogaming", "LocalLLaMA", "technology", "gaming", "linux", "hardware"]
    if not psxplace_feeds:
        psxplace_feeds = ["https://www.psx-place.com/forums/ps2-homebrew.127/index.rss"]
    if not wiki_topics:
        wiki_topics = ["PlayStation 2", "Large language model", "Emotion Engine"]
    if not wiki_seeds:
        wiki_seeds = ["PlayStation 2 video game", "open source AI model"]

    return {
        "subreddits": subreddits,
        "psxplace_feeds": psxplace_feeds,
        "wiki_topics": wiki_topics,
        "wiki_seeds": wiki_seeds,
    }


def load_m11_guard_and_templates_txt() -> Dict[str, Any]:
    p1_tpls: List[str] = []
    shop_tpls: List[str] = []
    inter_tpls: List[str] = []
    emojis: Dict[str, List[str]] = {"RETRO": [], "SHOP": [], "CHAT": []}
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: set = set()
    sec = ""

    if M11_GUARD_TXT.exists():
        for raw in M11_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[POST1_TEMPLATES]" in up:
                    sec = "P1"
                elif "[REPLY1_SHOPEE_TEMPLATES]" in up:
                    sec = "SHOP"
                elif "[REPLY1_INTERACTION_TEMPLATES]" in up:
                    sec = "INTER"
                elif "[RETRO_EMOJIS]" in up:
                    sec = "E_RETRO"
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
        p1_tpls = ["{em_a} {story_text} {em_b}\n\n{hashtags}"]
    if not shop_tpls:
        shop_tpls = [
            "{em_a} {cont_text} Nak hidupkan semula PS2 lama kat rumah tanpa pening cakera calar? Semak {product_name} di Shopee:\n👉 {shopee_url} {em_b}\n\n{hashtags}"
        ]
    if not inter_tpls:
        inter_tpls = [
            "{em_a} {cont_text} Korang pula macam mana—apa pandangan atau pengalaman korang tentang topik ni? Jom kongsi kat bawah! {em_b}\n\n{hashtags}"
        ]
    if not emojis["RETRO"]:
        emojis["RETRO"] = ["🎮", "🕹️", "📀", "📺", "💾", "🧠", "💻", "🤖"]
    if not emojis["SHOP"]:
        emojis["SHOP"] = ["🛒", "📦", "✨", "🔥"]
    if not emojis["CHAT"]:
        emojis["CHAT"] = ["💬", "🤔", "😄", "🌟"]

    return {
        "post1_templates": p1_tpls,
        "shop_templates": shop_tpls,
        "interaction_templates": inter_tpls,
        "emojis": emojis,
        "phrases": phrases,
        "words": words,
        "forbidden": forbidden,
    }


GUARD_BUNDLE = load_m11_guard_and_templates_txt()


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


def clean_persona_bm_text(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = normalize_mojibake(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:kapsyen|cerita|ulasan|balasan|hasil|output|post|ayat|komen|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"^(?:maklum\s+tak|salam\s+sejahtera)[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)[,!.]?\s*", "", txt, flags=re.IGNORECASE)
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


def validate_persona_bm(text: str, disallow_dangling_start: bool = False) -> Tuple[bool, str]:
    if not text or len(text.strip()) < 55:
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
        if len(tok) >= 7 and tok.endswith(("eran", "nyeran", "nyalahin")):
            return False, f"IMBUHAN_PELIK:{tok}"
        if len(tok) > 4:
            freq[tok] = freq.get(tok, 0) + 1
            if freq[tok] > 5:
                return False, f"ULANGAN_BERLEBIHAN:{tok}"

    if disallow_dangling_start and tokens and tokens[0] in DANGLING_START_WORDS:
        return False, f"AYAT_PERMULAAN_TERGANTUNG:{tokens[0]}"

    return True, "OK"


# ==============================================================================
# 3. PENGURUS PANGKALAN DATA M11 (DB SENDIRI + READ-ONLY DB LUAR + 10-AKAUN REDIS)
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


class MastodonPersonaStore:
    """
    - Baca & Tulis: `data/ps2_mastodon_posts_history.db` sahaja (Auto-Split 30MB).
    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
    - Redis 10 Akaun: `ps2art_redis` (`F03_scraper_redis_sharded.py`).
    """

    def __init__(self, db_path: Path = MASTODON_PERSONA_DB_PATH, split_limit_bytes: int = DB_MAX_SPLIT_BYTES) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS mastodon_persona_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    post_type TEXT NOT NULL,
                    mood_code TEXT NOT NULL,
                    angle_id TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    game_title TEXT DEFAULT '',
                    source_type TEXT DEFAULT '',
                    source_id TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    ocr_used INTEGER DEFAULT 0,
                    story_bm TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    post1_text TEXT NOT NULL,
                    post1_chars INTEGER NOT NULL DEFAULT 0,
                    reply1_text TEXT NOT NULL,
                    reply1_chars INTEGER NOT NULL DEFAULT 0,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    post1_status_id TEXT DEFAULT '',
                    post1_status_url TEXT DEFAULT '',
                    reply1_status_id TEXT DEFAULT '',
                    reply1_status_url TEXT DEFAULT ''
                )
                """
            )
            existing_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(mastodon_persona_history)").fetchall()
            }
            for col_name, col_def in (
                ("source_type", "TEXT DEFAULT ''"),
                ("source_id", "TEXT DEFAULT ''"),
                ("source_url", "TEXT DEFAULT ''"),
                ("ocr_used", "INTEGER DEFAULT 0"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE mastodon_persona_history ADD COLUMN {col_name} {col_def}")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_mph_epoch ON mastodon_persona_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mph_hash ON mastodon_persona_history(story_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mph_src ON mastodon_persona_history(source_id)")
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
            total_rows = int(conn.execute("SELECT COUNT(*) FROM mastodon_persona_history").fetchone()[0])
            if total_rows <= 20:
                return
            cutoff_row = conn.execute(
                "SELECT id FROM mastodon_persona_history ORDER BY id DESC LIMIT 1 OFFSET 19"
            ).fetchone()
            if not cutoff_row:
                return
            cutoff_id = int(cutoff_row[0])

            arc_conn = sqlite3.connect(str(archive_path))
            try:
                schema_sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='mastodon_persona_history'"
                ).fetchone()[0]
                arc_conn.execute(schema_sql)
                cols = [
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(mastodon_persona_history)").fetchall()
                    if str(r[1]) != "id"
                ]
                cols_sql = ", ".join(cols)
                placeholders = ", ".join(["?"] * len(cols))
                old_rows = conn.execute(
                    f"SELECT {cols_sql} FROM mastodon_persona_history WHERE id < ? ORDER BY id ASC",
                    (cutoff_id,),
                ).fetchall()
                if old_rows:
                    arc_conn.executemany(
                        f"INSERT INTO mastodon_persona_history ({cols_sql}) VALUES ({placeholders})",
                        old_rows,
                    )
                    arc_conn.commit()
                    conn.execute("DELETE FROM mastodon_persona_history WHERE id < ?", (cutoff_id,))
                    conn.commit()
            finally:
                arc_conn.close()
            conn.execute("VACUUM;")
            conn.commit()
            console.print(
                f"[cyan]📦 DB M11 melebihi 30MB: rekod lama dipindahkan ke {archive_path.name} & DB aktif dikecilkan.[/cyan]"
            )
        finally:
            conn.close()
        _clean_wal(self.db_path)
        _clean_wal(archive_path)

    def get_recent_history(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM mastodon_persona_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def is_source_used(self, source_id: str, title: str, now_epoch: int) -> bool:
        cutoff = now_epoch - (EXACT_COOLDOWN_DAYS * 86400)
        norm_t = re.sub(r"\s+", " ", (title or "").strip().lower())
        t_hash = hashlib.sha256(norm_t.encode("utf-8")).hexdigest() if norm_t else ""

        try:
            if source_id:
                dup1, _ = ps2art_redis.is_duplicate_fingerprint(f"m11_src:{source_id}")
                if dup1:
                    return True
            if t_hash:
                dup2, _ = ps2art_redis.is_duplicate_fingerprint(f"m11_title:{t_hash}")
                if dup2:
                    return True
        except Exception:
            pass

        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                """
                SELECT id FROM mastodon_persona_history
                WHERE (source_id = ? OR LOWER(TRIM(game_title)) = ?)
                  AND posted_epoch > ?
                LIMIT 1
                """,
                (source_id, norm_t, cutoff),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def check_story_uniqueness(
        self,
        candidate_story: str,
        recent: List[Dict[str, Any]],
        now_epoch: int,
    ) -> Tuple[bool, str]:
        norm = re.sub(r"\s+", " ", candidate_story.strip().lower())
        cand_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        cand_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", norm))

        try:
            is_dup_redis, _ = ps2art_redis.is_duplicate_fingerprint(f"m11_hash:{cand_hash}")
            if is_dup_redis:
                return False, "Ditolak Redis (10-Akaun): Cerita 100% sama dalam 60 hari."
        except Exception:
            pass

        for prev in recent:
            prev_story = re.sub(r"\s+", " ", str(prev.get("story_bm", "")).strip().lower())
            prev_hash = str(prev.get("story_hash") or "")
            prev_epoch = int(prev.get("posted_epoch", 0))
            age_days = max(0.0, (now_epoch - prev_epoch) / 86400.0) if prev_epoch > 0 else 0.0

            if prev_hash and cand_hash == prev_hash and age_days < EXACT_COOLDOWN_DAYS:
                return False, f"Ditolak DB: Ayat 100% sama dipost {age_days:.1f} hari lalu."

            if prev_story:
                prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
                if cand_tokens and prev_tokens:
                    jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
                    if jaccard >= SIMILAR_JACCARD_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                        return False, f"Ditolak DB: Pertindihan kata {jaccard*100:.0f}% dalam {age_days:.1f} hari."

        return True, "Lulus Semakan Unik (Redis 10-Akaun + DB Tempatan)"

    def pick_rotating_shopee_product_readonly(
        self,
        topic_text: str,
        recent: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not SHOPEE_PRODUCTS_DB_PATH.exists():
            return None

        low = topic_text.lower()
        if "matrix" in low or "modchip" in low:
            preferred_compat = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "fortuna", "code breaker", "memory card")):
            preferred_compat = "MOD_CARD_ONLY"
        elif any(k in low for k in ("opl", "laser", "lens", "fat", "slim", "scph", "hdd", "usb")):
            preferred_compat = "NON_MATRIX_OPL_SET"
        else:
            preferred_compat = "UNIVERSAL_STORAGE"

        recent_codes = [str(r.get("shopee_product_code", "")) for r in recent[:5] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""

        ro_uri = f"file:{SHOPEE_PRODUCTS_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            return None

        non_repeat = [r for r in rows if str(r["product_code"]) != last_code] or rows
        compat_matched = [r for r in non_repeat if str(r.get("compatibility") or "") == preferred_compat]
        working_pool = compat_matched if compat_matched else non_repeat

        by_code = {str(r["product_code"]): r for r in working_pool}
        picked_code = ps2art_redis.pick_least_used_item(
            pool_name="m11_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:4],
        )
        return by_code.get(picked_code or "", working_pool[0])

    def save_record(self, rec: Dict[str, Any], dry_run: bool = False) -> None:
        if dry_run:
            return

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO mastodon_persona_history (
                    posted_at_iso, posted_epoch, run_env, persona_ref, post_type,
                    mood_code, angle_id, opener_id, game_title, source_type,
                    source_id, source_url, ocr_used, story_bm, story_hash,
                    post1_text, post1_chars, reply1_text, reply1_chars,
                    shopee_product_code, shopee_url, post1_status_id,
                    post1_status_url, reply1_status_id, reply1_status_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["persona_ref"],
                    rec["post_type"],
                    rec["mood_code"],
                    rec["angle_id"],
                    rec["opener_id"],
                    rec["game_title"],
                    rec["source_type"],
                    rec["source_id"],
                    rec["source_url"],
                    int(rec["ocr_used"]),
                    rec["story_bm"],
                    rec["story_hash"],
                    rec["post1_text"],
                    rec["post1_chars"],
                    rec["reply1_text"],
                    rec["reply1_chars"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["post1_status_id"],
                    rec["post1_status_url"],
                    rec["reply1_status_id"],
                    rec["reply1_status_url"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)
        self._split_if_exceeds_30mb()

        try:
            post_uid = f"m11_{rec['posted_epoch']}_{rec['story_hash'][:10]}"
            norm_t = re.sub(r"\s+", " ", (rec["game_title"] or "").strip().lower())
            t_hash = hashlib.sha256(norm_t.encode("utf-8")).hexdigest() if norm_t else ""
            ps2art_redis.save_published_post(
                post_uid=post_uid,
                post_meta={
                    "platform": "mastodon_persona",
                    "published_at": rec["posted_epoch"],
                    "source_type": rec["source_type"],
                    "source_id": rec["source_id"],
                    "opener_id": rec["opener_id"],
                    "title": rec["game_title"],
                    "shopee_product_code": rec["shopee_product_code"],
                    "post1_status_id": rec["post1_status_id"],
                },
                dedup_fingerprint=f"m11_hash:{rec['story_hash']}",
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            if rec["source_id"]:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m11_src:{rec['source_id']}",
                    post_uid=post_uid,
                    ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
                )
            if t_hash:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m11_title:{t_hash}",
                    post_uid=post_uid,
                    ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
                )
            ps2art_redis.increment_rotation_score("m11_source_types", rec["source_type"], delta=1.0)
            ps2art_redis.increment_rotation_score("m11_opener_styles", rec["opener_id"], delta=1.0)
            ps2art_redis.increment_rotation_score("m11_mood_presets", rec["mood_code"], delta=1.0)
            if rec["shopee_product_code"]:
                ps2art_redis.increment_rotation_score("m11_shopee_products", rec["shopee_product_code"], delta=1.0)
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan skor Redis (F03): {exc}[/yellow]")


# ==============================================================================
# 4. PENARIK 4 SUMBER DINAMIK KOMUNITI & FAKTA (REDDIT, PSX-PLACE, WIKI, KATALOG)
# ==============================================================================
def _http_get_text(url: str, timeout: float = 15.0) -> Tuple[int, str]:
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


def _clean_web_text(raw: Any, max_chars: int = 1200) -> str:
    if not raw:
        return ""
    txt = html.unescape(str(raw))
    txt = re.sub(r"<[^>]+>", " ", txt)
    if txt.strip() in ("[removed]", "[deleted]"):
        return ""
    txt = re.sub(r">!([\s\S]*?)!<", r"\1", txt)
    txt = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"[*_~`#]", "", txt)
    return re.sub(r"\s+", " ", txt).strip()[:max_chars]


def _extract_reddit_images_up_to_2(post_data: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    seen: set = set()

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


def _fetch_reddit_top_comments(subreddit: str, post_id: str, limit: int = 5) -> List[str]:
    if not post_id or post_id.startswith("rss_"):
        return []

    # 1. Arctic Shift API
    as_url = f"https://arctic-shift.photon-reddit.com/api/comments/search?link_id=t3_{post_id}&limit=14"
    code, body = _http_get_text(as_url, timeout=14.0)
    if code == 200 and body:
        try:
            items = json.loads(body).get("data", [])
            items.sort(key=lambda c: int(c.get("score") or 0), reverse=True)
            out: List[str] = []
            for cd in items:
                if str(cd.get("author") or "") in ("[deleted]", "AutoModerator"):
                    continue
                txt = _clean_web_text(cd.get("body") or "", max_chars=240)
                if len(txt) >= 20:
                    out.append(f"[{int(cd.get('score') or 0)} pts] {txt}")
                if len(out) >= limit:
                    break
            if out:
                return out
        except Exception:
            pass

    # 2. Fallback terus ke Reddit post JSON comments
    j_url = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}.json?limit=12&sort=top&raw_json=1"
    code2, body2 = _http_get_text(j_url, timeout=12.0)
    if code2 == 200 and body2:
        try:
            arr = json.loads(body2)
            if isinstance(arr, list) and len(arr) >= 2:
                children = arr[1].get("data", {}).get("children", [])
                out2: List[str] = []
                for ch in children:
                    cd = ch.get("data", {})
                    if str(cd.get("author") or "") in ("[deleted]", "AutoModerator"):
                        continue
                    txt = _clean_web_text(cd.get("body") or "", max_chars=240)
                    if len(txt) >= 20:
                        out2.append(f"[{int(cd.get('score') or 0)} pts] {txt}")
                    if len(out2) >= limit:
                        break
                if out2:
                    return out2
        except Exception:
            pass

    return []


def fetch_source_reddit(
    store: MastodonPersonaStore,
    sources_cfg: Dict[str, List[str]],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    subs_all = list(sources_cfg["subreddits"])
    random.shuffle(subs_all)
    sample_subs = subs_all[:10]
    candidates: List[Dict[str, Any]] = []
    seen_ids: set = set()

    def _ingest_raw(p: Dict[str, Any]) -> None:
        pid = str(p.get("id") or "").strip()
        title = str(p.get("title") or "").strip()
        author = str(p.get("author") or "").strip()
        if not pid or not title or pid in seen_ids:
            return
        if p.get("over_18") or p.get("stickied") or author in ("[deleted]", "AutoModerator"):
            return
        if int(p.get("num_comments") or 0) < 3 and int(p.get("score") or 0) < 15:
            return
        sub = str(p.get("subreddit") or "technology")
        src_id = f"reddit_{pid}"
        if store.is_source_used(src_id, title, now_epoch):
            return
        seen_ids.add(pid)
        permalink = str(p.get("permalink") or "")
        if permalink and not permalink.startswith("http"):
            permalink = f"https://www.reddit.com{permalink}"
        candidates.append(
            {
                "post_id": pid,
                "source_id": src_id,
                "subreddit": sub,
                "title": normalize_mojibake(title),
                "body": _clean_web_text(p.get("selftext") or "", max_chars=900),
                "score": int(p.get("score") or 0),
                "num_comments": int(p.get("num_comments") or 0),
                "permalink": permalink,
                "image_urls": _extract_reddit_images_up_to_2(p),
            }
        )

    for sub in sample_subs[:6]:
        u = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub}&limit=12&sort=desc"
        code, body = _http_get_text(u, timeout=14.0)
        if code == 200 and body:
            try:
                for it in json.loads(body).get("data", []):
                    if isinstance(it, dict):
                        _ingest_raw(it)
            except Exception:
                pass
        time.sleep(0.2)

    if len(candidates) < 6:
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
                            _ingest_raw(d)
                except Exception:
                    pass
            if candidates:
                break

    if not candidates:
        return None

    candidates.sort(key=lambda x: (x["num_comments"] * 3 + min(x["score"], 1500)), reverse=True)
    top_pool = candidates[: min(10, len(candidates))]
    chosen = random.choice(top_pool)

    top_comments = _fetch_reddit_top_comments(chosen["subreddit"], chosen["post_id"], limit=5)
    ocr_summary = ""
    ocr_used = 0
    if chosen["image_urls"]:
        console.print(
            f"[cyan]🔍 M07 OCR membaca {len(chosen['image_urls'])} gambar sumber r/{chosen['subreddit']} (384px, 2500 tok, 1/sesi)...[/cyan]"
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

    comments_block = (
        "\n".join(f"- {c}" for c in top_comments[:5])
        if top_comments
        else "- Tiada komen tambahan; fokus pada perbincangan topik asal."
    )
    ocr_block = f"\n- Bacaan Teks/Visual Gambar Sumber (M07 OCR): {ocr_summary}" if ocr_summary else ""
    body_block = f"\n- Kandungan Pos Asal: {chosen['body']}" if chosen["body"] else ""

    fact_sheet = (
        f"SUMBER KOMUNITI REDDIT (r/{chosen['subreddit']}):\n"
        f"- Tajuk Perbincangan: {chosen['title']}{body_block}{ocr_block}\n"
        f"- 3-5 Pandangan Teratas Komuniti:\n{comments_block}"
    )

    raw_sub = re.sub(r"[^A-Za-z0-9]", "", chosen["subreddit"])
    sub_tag = raw_sub.upper() if raw_sub.lower() in ("ps1", "ps2", "ps3", "psx", "psp", "crt", "llm", "ai", "it") else raw_sub[:1].upper() + raw_sub[1:]
    topic_tag = f"#{sub_tag}" if sub_tag and len(sub_tag) <= 16 else "#TechCommunity"
    full_blob = f"{chosen['subreddit']} {chosen['title']} {chosen['body']} {' '.join(top_comments)}"
    is_ps2_related = bool(
        re.search(
            r"\b(?:ps2|playstation\s*2|ps1|psx|opl|fmcb|opentuna|fortuna|dualshock|memory\s*card|retro|console|handheld|anbernic|miyoo|crt)\b",
            full_blob,
            re.IGNORECASE,
        )
    )

    return {
        "source_type": "REDDIT_COMMUNITY",
        "source_id": chosen["source_id"],
        "source_label": f"Reddit r/{chosen['subreddit']}",
        "title": chosen["title"],
        "source_url": chosen["permalink"],
        "fact_sheet": fact_sheet,
        "topic_tag": topic_tag,
        "ocr_used": ocr_used,
        "is_ps2_related": is_ps2_related,
    }


def fetch_source_psxplace(
    store: MastodonPersonaStore,
    sources_cfg: Dict[str, List[str]],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    feeds = list(sources_cfg["psxplace_feeds"])
    random.shuffle(feeds)
    items_pool: List[Dict[str, Any]] = []

    for feed_url in feeds:
        code, xml_txt = _http_get_text(feed_url, timeout=15.0)
        if code != 200 or not xml_txt:
            continue
        try:
            root = ET.fromstring(xml_txt.encode("utf-8", errors="ignore"))
            for item in root.findall(".//item")[:15]:
                t_el = item.find("title")
                l_el = item.find("link")
                d_el = item.find("description")
                g_el = item.find("guid")
                title = normalize_mojibake(t_el.text if t_el is not None and t_el.text else "")
                link = (l_el.text or "").strip() if l_el is not None else ""
                raw_desc = d_el.text if d_el is not None and d_el.text else ""
                guid = (g_el.text or link or title).strip() if g_el is not None else (link or title)
                if not title or len(title) < 10:
                    continue
                src_id = f"psxplace_{hashlib.sha1(guid.encode('utf-8')).hexdigest()[:12]}"
                if store.is_source_used(src_id, title, now_epoch):
                    continue
                img_urls = re.findall(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', raw_desc, re.IGNORECASE)
                clean_desc = _clean_web_text(raw_desc, max_chars=950)
                items_pool.append(
                    {
                        "source_id": src_id,
                        "title": title,
                        "link": link,
                        "desc": clean_desc,
                        "image_urls": list(dict.fromkeys(img_urls))[:2],
                    }
                )
        except Exception:
            continue
        if items_pool:
            break

    if not items_pool:
        return None

    chosen = random.choice(items_pool[: min(8, len(items_pool))])
    ocr_summary = ""
    ocr_used = 0
    if chosen["image_urls"]:
        console.print(
            f"[cyan]🔍 M07 OCR membaca {len(chosen['image_urls'])} gambar forum PSX-Place (384px, 2500 tok)...[/cyan]"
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

    ocr_line = f"\n- Bacaan Visual/Screenshot Forum (M07 OCR): {ocr_summary}" if ocr_summary else ""
    fact_sheet = (
        f"SUMBER KOMUNITI TEKNIKAL PSX-PLACE (psx-place.com):\n"
        f"- Tajuk Thread Forum: {chosen['title']}\n"
        f"- Perincian & Perbincangan Thread: {chosen['desc'] or 'Perbincangan pembangunan homebrew, OPL, dan perkakasan PlayStation.'}"
        f"{ocr_line}"
    )

    return {
        "source_type": "PSX_PLACE_FORUM",
        "source_id": chosen["source_id"],
        "source_label": "Forum PSX-Place (psx-place.com)",
        "title": chosen["title"],
        "source_url": chosen["link"],
        "fact_sheet": fact_sheet,
        "topic_tag": "#PS2Homebrew",
        "ocr_used": ocr_used,
        "is_ps2_related": True,
    }


def fetch_source_wikipedia(
    store: MastodonPersonaStore,
    sources_cfg: Dict[str, List[str]],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    candidate_titles = list(sources_cfg["wiki_topics"])
    random.shuffle(candidate_titles)

    # Tambah hasil carian dinamik MediaWiki API supaya topik sentiasa berkembang sepanjang tahun
    seed = random.choice(sources_cfg["wiki_seeds"])
    search_url = (
        "https://en.wikipedia.org/w/api.php?action=query&list=search"
        f"&srsearch={quote(seed)}&srlimit=12&format=json"
    )
    s_code, s_body = _http_get_text(search_url, timeout=14.0)
    if s_code == 200 and s_body:
        try:
            for item in json.loads(s_body).get("query", {}).get("search", []):
                st = str(item.get("title") or "").strip()
                if st and st not in candidate_titles:
                    candidate_titles.insert(0, st)
        except Exception:
            pass

    for title in candidate_titles[:15]:
        src_id = f"wiki_{hashlib.sha1(title.lower().encode('utf-8')).hexdigest()[:12]}"
        if store.is_source_used(src_id, title, now_epoch):
            continue

        api_url = (
            "https://en.wikipedia.org/w/api.php?action=query&prop=extracts|pageimages|info"
            "&exintro=1&explaintext=1&inprop=url&pithumbsize=384"
            f"&titles={quote(title)}&format=json"
        )
        code, body = _http_get_text(api_url, timeout=14.0)
        if code != 200 or not body:
            continue
        try:
            pages = json.loads(body).get("query", {}).get("pages", {})
            for pid_key, pdata in pages.items():
                if str(pid_key) == "-1":
                    continue
                extract = normalize_mojibake(str(pdata.get("extract") or ""))
                if len(extract) < 140:
                    continue
                fullurl = str(pdata.get("fullurl") or f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}")
                thumb_u = str((pdata.get("thumbnail") or {}).get("source") or "").strip()

                ocr_summary = ""
                ocr_used = 0
                if thumb_u and not thumb_u.lower().endswith(".svg"):
                    ocr_res = mastodon_vision_ocr.analyze_images_up_to_2(
                        image_sources=[thumb_u],
                        topic_hint=title,
                        temp_work_dir=OCR_WORK_DIR,
                        auto_unload=True,
                    )
                    ocr_summary = str(ocr_res.get("ocr_summary") or "").strip()
                    if ocr_summary:
                        ocr_used = 1
                    for tmp_f in OCR_WORK_DIR.glob("m07_ocr384_*.jpg"):
                        tmp_f.unlink(missing_ok=True)

                ocr_line = f"\n- Konteks Visual Infografik/Foto (M07 OCR): {ocr_summary}" if ocr_summary else ""
                fact_sheet = (
                    f"SUMBER ENSIKLOPEDIA & FAKTA WIKIPEDIA:\n"
                    f"- Tajuk Artikel: {title}\n"
                    f"- Ringkasan Fakta Rasmi: {extract[:1050]}{ocr_line}"
                )
                is_ps2_rel = bool(
                    re.search(
                        r"\b(?:playstation|ps2|ps1|dualshock|emotion\s*engine|pcsx2|retro|game|console|dvd)\b",
                        f"{title} {extract[:400]}",
                        re.IGNORECASE,
                    )
                )
                tag_clean = re.sub(r"[^A-Za-z0-9]", "", title.title())
                topic_tag = f"#{tag_clean}" if tag_clean and len(tag_clean) <= 16 else "#TechKnowledge"

                return {
                    "source_type": "WIKIPEDIA_API",
                    "source_id": src_id,
                    "source_label": f"Wikipedia ({title})",
                    "title": title,
                    "source_url": fullurl,
                    "fact_sheet": fact_sheet,
                    "topic_tag": topic_tag,
                    "ocr_used": ocr_used,
                    "is_ps2_related": is_ps2_rel,
                }
        except Exception:
            continue

    return None


def fetch_source_skraper_catalog(
    store: MastodonPersonaStore,
    now_myt: datetime,
    now_epoch: int,
    forced_game: str = "",
) -> Optional[Dict[str, Any]]:
    if not SKRAPER_CATALOG_DB_PATH.exists():
        return None

    ro_uri = f"file:{SKRAPER_CATALOG_DB_PATH.resolve()}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows: List[Dict[str, Any]] = []
        anniv_note = ""

        if forced_game.strip():
            r = conn.execute(
                """
                SELECT game_uid, title, region, genre, release_year, release_date, developer, publisher, players, synopsis_en
                FROM skraper_games
                WHERE LOWER(title) LIKE ? AND LENGTH(TRIM(synopsis_en)) >= 80
                LIMIT 1
                """,
                (f"%{forced_game.strip().lower()}%",),
            ).fetchone()
            if r:
                rows = [dict(r)]

        if not rows:
            mm_dd = now_myt.strftime("-%m-%d")
            anniv_rows = conn.execute(
                """
                SELECT game_uid, title, region, genre, release_year, release_date, developer, publisher, players, synopsis_en
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND release_date LIKE ?
                  AND LENGTH(TRIM(synopsis_en)) >= 120
                ORDER BY RANDOM()
                LIMIT 20
                """,
                (f"%{mm_dd}",),
            ).fetchall()
            rows = [dict(x) for x in anniv_rows]
            if rows:
                anniv_note = f" (Ulang Tahun Pelancaran Tarikh {now_myt.strftime('%d/%m')})"

        if not rows:
            rand_rows = conn.execute(
                """
                SELECT game_uid, title, region, genre, release_year, release_date, developer, publisher, players, synopsis_en
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND LENGTH(TRIM(synopsis_en)) >= 140
                ORDER BY RANDOM()
                LIMIT 35
                """
            ).fetchall()
            rows = [dict(x) for x in rand_rows]
            anniv_note = ""

        for g in rows:
            raw_t = normalize_mojibake(str(g.get("title") or ""))
            clean_t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", raw_t, flags=re.IGNORECASE).strip()
            src_id = f"skraper_{g['game_uid']}"
            if not forced_game.strip() and store.is_source_used(src_id, clean_t, now_epoch):
                continue

            year = str(g.get("release_year") or "Era PS2")
            dev = normalize_mojibake(str(g.get("developer") or "Studio Klasik"))
            pub = normalize_mojibake(str(g.get("publisher") or dev))
            genre = str(g.get("genre") or "Retro PS2").split(",")[0].strip()
            syn = normalize_mojibake(str(g.get("synopsis_en") or ""))[:950]

            fact_sheet = (
                f"SUMBER KATALOG RASMI PS2{anniv_note}:\n"
                f"- Tajuk Permainan: {clean_t} ({g.get('region') or 'USA'}, {year})\n"
                f"- Pembangun / Penerbit: {dev} / {pub}\n"
                f"- Genre: {genre} | Pemain: {g.get('players') or '1'}\n"
                f"- Sinopsis Rasmi: {syn}"
            )
            g_tag = re.sub(r"[^A-Za-z0-9]", "", genre.title())
            topic_tag = f"#PS2{g_tag}" if g_tag and len(g_tag) <= 14 and g_tag.lower() != "retro" else "#PlayStation2"

            return {
                "source_type": "SKRAPER_CATALOG",
                "source_id": src_id,
                "source_label": f"Katalog PS2 ({clean_t}){anniv_note}",
                "title": clean_t,
                "source_url": "",
                "fact_sheet": fact_sheet,
                "topic_tag": topic_tag,
                "ocr_used": 0,
                "is_ps2_related": True,
            }
    finally:
        conn.close()

    return None


def gather_dynamic_community_source(
    store: MastodonPersonaStore,
    sources_cfg: Dict[str, List[str]],
    recent: List[Dict[str, Any]],
    now_myt: datetime,
    now_epoch: int,
    forced_source: str = "",
    forced_game: str = "",
) -> Dict[str, Any]:
    all_types = ["REDDIT_COMMUNITY", "PSX_PLACE_FORUM", "WIKIPEDIA_API", "SKRAPER_CATALOG"]
    if forced_game.strip():
        order = ["SKRAPER_CATALOG"]
    elif forced_source.strip().upper() in all_types:
        primary = forced_source.strip().upper()
        order = [primary] + [s for s in all_types if s != primary]
    else:
        last_src = str(recent[0].get("source_type") or "") if recent else ""
        avail = [s for s in all_types if s != last_src] or all_types
        picked = ps2art_redis.pick_least_used_item(
            pool_name="m11_source_types",
            candidate_ids=avail,
            exclude_ids=[last_src] if last_src else [],
        )
        first = picked if (picked and picked in all_types) else random.choice(avail)
        order = [first] + [s for s in all_types if s != first]

    for src_kind in order:
        console.print(f"[cyan]🔎 Menarik sumber dinamik: {src_kind} ...[/cyan]")
        res: Optional[Dict[str, Any]] = None
        if src_kind == "REDDIT_COMMUNITY":
            res = fetch_source_reddit(store, sources_cfg, now_epoch)
        elif src_kind == "PSX_PLACE_FORUM":
            res = fetch_source_psxplace(store, sources_cfg, now_epoch)
        elif src_kind == "WIKIPEDIA_API":
            res = fetch_source_wikipedia(store, sources_cfg, now_epoch)
        elif src_kind == "SKRAPER_CATALOG":
            res = fetch_source_skraper_catalog(store, now_myt, now_epoch, forced_game=forced_game)

        if res is not None:
            return res

    raise RuntimeError("Semua 4 sumber dinamik gagal memulangkan bahan baharu pada sesi ini.")


# ==============================================================================
# 5. FUNGSI PEMBANTU MASTODON & ENJIN LLM STATELESS (5000 TOKEN + THINKING)
# ==============================================================================
def compact_fact_sheet_550(source_pkg: Dict[str, Any], max_chars: int = 550) -> str:
    """Memadatkan bahan sumber kepada 3-4 poin ringkas (<= 550 aksara) tanpa menghilangkan tujuan asal sumber."""
    title = str(source_pkg.get("title") or "").strip()
    label = str(source_pkg.get("source_label") or source_pkg.get("source_type") or "").strip()
    raw = str(source_pkg.get("fact_sheet") or "").strip()
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    points: List[str] = [f"Sumber ({label}): {title}"]
    for ln in lines:
        if ln.startswith("SUMBER "):
            continue
        clean_ln = re.sub(r"\s+", " ", ln).strip()
        if clean_ln.startswith("["):
            clean_ln = f"  - Komen komuniti: {clean_ln}"
        elif not clean_ln.startswith("-"):
            clean_ln = f"- {clean_ln}"
        if len(clean_ln) > 195:
            cut = clean_ln[:192]
            sp = cut.rfind(" ")
            clean_ln = (cut[:sp] if sp > 80 else cut).rstrip(",;:-") + "..."
        cand = "\n".join(points + [clean_ln])
        if len(cand) <= max_chars:
            points.append(clean_ln)
        elif len(points) < 3:
            rem = max_chars - len("\n".join(points)) - 4
            if rem > 45:
                points.append(clean_ln[:rem].rstrip() + "...")
            break
        else:
            break

    return "\n".join(points)[:max_chars].strip()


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


def compute_char_target_band(server_limit: int) -> Tuple[int, int]:
    if server_limit <= 500:
        return 430, min(480, server_limit - 10)
    if server_limit >= 1500:
        return 450, min(750, server_limit - 20)
    hi = max(430, min(server_limit - 15, int(server_limit * 0.65)))
    return 430, hi


def effective_mastodon_length(text: str) -> int:
    replaced = re.sub(r"https?://\S+", "X" * MASTODON_URL_CHAR_COST, text or "")
    return len(replaced)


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
        if len(cand) >= 60 and (not words or words[-1] not in DANGLING_END_WORDS):
            return cand
    sp = sliced.rfind(" ")
    if sp > 40:
        cand2 = sliced[:sp].strip().rstrip(",;:-")
        words2 = re.findall(r"[a-zA-Z0-9\-]+", cand2.lower())
        if words2 and words2[-1] in DANGLING_END_WORDS and len(words2) > 2:
            last_w_pos = cand2.lower().rfind(words2[-1])
            cand2 = cand2[:last_w_pos].strip().rstrip(",;:-")
        return f"{cand2}." if cand2 else sliced.strip()
    return sliced.strip()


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


def _call_llm_stateless_single_task(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = MASTODON_MAX_TOKENS,
) -> Dict[str, Any]:
    """1 tugasan = 1 panggilan terasing secara stateless dengan llm.reset() dan THINKING 5000 token."""
    t0 = time.perf_counter()
    llm.reset()
    use_thinking = bool(mood.get("enable_thinking", True))
    sys_msg = system_prompt.strip()
    usr_msg = (
        f"{user_prompt.strip()}\n\n"
        "(Fikirkan susunan idea dan pemilihan perkataan Bahasa Melayu Malaysia yang paling "
        "semula jadi secara ringkas dalam <think>...</think> dahulu, kemudian terus tulis "
        "jawapan akhir sahaja selepas </think>.)"
    )
    call_kwargs: Dict[str, Any] = {
        "messages": [
            {"role": "system", "content": sys_msg},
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
        resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": use_thinking})
    except TypeError:
        resp = _chat_fn(**call_kwargs)
    raw_text = str(resp["choices"][0]["message"].get("content") or "")
    elapsed = round(time.perf_counter() - t0, 2)
    return {"raw_text": raw_text, "elapsed_sec": elapsed}


def generate_m11_thread_content(
    llm: Any,
    store: MastodonPersonaStore,
    mood: Dict[str, Any],
    source_pkg: Dict[str, Any],
    opener: Dict[str, str],
    post_type: str,
    product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, Any],
    recent: List[Dict[str, Any]],
    now_epoch: int,
    server_char_limit: int,
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["admin", "min"])
    target_min, target_max = compute_char_target_band(server_char_limit)

    topic_tag = str(source_pkg.get("topic_tag") or "#RetroGaming")
    base_tag = "#PS2Malaysia" if source_pkg.get("is_ps2_related") else "#TechMalaysia"
    hashtags = f"{base_tag} #RetroGaming {topic_tag}" if source_pkg.get("is_ps2_related") else f"{base_tag} #Teknologi {topic_tag}"

    emojis = GUARD_BUNDLE["emojis"]
    em1_a = random.choice(emojis["RETRO"])
    em1_b_pool = [e for e in emojis["RETRO"] if e != em1_a] or emojis["RETRO"]
    em1_b = random.choice(em1_b_pool)

    em2_a_pool = [e for e in emojis["RETRO"] if e != em1_a] or emojis["RETRO"]
    em2_a = random.choice(em2_a_pool)
    em2_b = random.choice(emojis["SHOP"] if post_type == "PROMO_SHOP_REPLY" else emojis["CHAT"])

    frame1_cost = effective_mastodon_length(f"{em1_a}  {em1_b}\n\n{hashtags}")
    hard_cap = min(492, server_char_limit - 8)
    max_story_chars = max(250, hard_cap - frame1_cost)
    ideal_min_story = max(356, target_min - frame1_cost)

    compact_facts = compact_fact_sheet_550(source_pkg, max_chars=550)

    sys_p1_tpl = prompts_bundle["post1_system"] or (
        "Anda ialah '{self_ref}', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Mastodon 'PS2 Retro Nostalgia'."
    )
    sys_p1 = (
        sys_p1_tpl.format(self_ref=self_ref, self_ref_cap=self_ref.capitalize())
        + f"\n\nMOOD PENULISAN ({mood['name']}): {mood['style']}"
        + f"\nGAYA PEMBUKA WAJIB ({opener['opener_id']}): {opener['guide']}"
    )

    usr_p1 = (
        f"INTI PATI SUMBER SEBENAR (<= 550 AKSARA):\n{compact_facts}\n\n"
        f"Tulis TEPAT 3 hingga 4 ayat lengkap Bahasa Melayu Malaysia (anggaran 55 hingga 75 patah perkataan) "
        f"yang menghuraikan tujuan dan isi penting sumber di atas secara bebas dan semula jadi tanpa menyalin "
        f"bulat-bulat teks Inggeris:"
    )

    story_body = ""
    story_hash = ""
    unique_status = ""
    p1_elapsed = 0.0
    best_fallback: Optional[Tuple[int, str, str]] = None

    for attempt in range(1, 6):
        inf1 = _call_llm_stateless_single_task(
            llm=llm,
            system_prompt=sys_p1,
            user_prompt=usr_p1,
            mood=mood,
            max_tokens=MASTODON_MAX_TOKENS,
        )
        p1_elapsed = round(p1_elapsed + inf1["elapsed_sec"], 2)
        cleaned1 = clean_persona_bm_text(inf1["raw_text"], self_ref=self_ref)
        fitted1 = trim_to_complete_sentence(cleaned1, max_chars=max_story_chars)
        ok_bm, reason_bm = validate_persona_bm(fitted1, disallow_dangling_start=False)
        if not ok_bm:
            console.print(f"[yellow]⚠️ Cubaan Post #1 #{attempt} ditolak ({reason_bm}), menjana semula...[/yellow]")
            continue

        cur_len = effective_mastodon_length(fitted1)

        # Jika teks antara 220-355 aksara, tambah 1 ayat sambungan secara stateless (llm.reset())
        if 220 <= cur_len <= 355:
            rem_room = max_story_chars - cur_len - 2
            if rem_room >= 65:
                console.print(
                    f"[cyan]➕ Cubaan #{attempt} ({cur_len} aksara) dalam julat 220-355: menambah 1 ayat sambungan stateless...[/cyan]"
                )
                sys_ext = (
                    f"Anda ialah '{self_ref}', lelaki Malaysia berusia 35 tahun. Tugas anda hanya menulis "
                    "1 ayat penutup atau huraian tambahan dalam Bahasa Melayu Malaysia (12 hingga 18 patah perkataan) "
                    "yang melengkapkan perenggan sedia ada tanpa mengulang ayat sebelumnya, tanpa emoji, tanpa hashtag, "
                    "tanpa URL, dan tamat dengan noktah (.) atau tanda soal (?)."
                )
                usr_ext = (
                    f"INTI PATI SUMBER:\n{compact_facts}\n\n"
                    f"PERENGGAN SEDIA ADA:\n{fitted1}\n\n"
                    "Tulis 1 ayat sambungan lengkap untuk melengkapkan perenggan di atas:"
                )
                inf_ext = _call_llm_stateless_single_task(
                    llm=llm,
                    system_prompt=sys_ext,
                    user_prompt=usr_ext,
                    mood=mood,
                    max_tokens=MASTODON_MAX_TOKENS,
                )
                p1_elapsed = round(p1_elapsed + inf_ext["elapsed_sec"], 2)
                ext_clean = clean_persona_bm_text(inf_ext["raw_text"], self_ref=self_ref)
                ext_fit = trim_to_complete_sentence(ext_clean, max_chars=rem_room)
                ok_ext, _ = validate_persona_bm(ext_fit, disallow_dangling_start=True)
                if ok_ext and len(ext_fit) >= 35:
                    merged = f"{fitted1} {ext_fit}".strip()
                    if effective_mastodon_length(merged) <= max_story_chars:
                        fitted1 = merged
                        cur_len = effective_mastodon_length(fitted1)

        ok_uniq, uniq_msg = store.check_story_uniqueness(fitted1, recent=recent, now_epoch=now_epoch)
        if not ok_uniq:
            console.print(f"[yellow]⚠️ Cubaan Post #1 #{attempt} ditolak ({uniq_msg}), menjana semula...[/yellow]")
            continue

        # Simpan calon terbaik (Best Candidate Fallback) jika sah >= 290 aksara
        if cur_len >= 290:
            if best_fallback is None or cur_len > best_fallback[0]:
                best_fallback = (cur_len, fitted1, uniq_msg)

        if cur_len >= ideal_min_story:
            story_body = fitted1
            story_hash = hashlib.sha256(story_body.lower().encode("utf-8")).hexdigest()
            unique_status = uniq_msg
            break

        console.print(
            f"[yellow]⚠️ Cubaan Post #1 #{attempt} ({cur_len} aksara, calon terbaik disimpan), mencuba capai >= {ideal_min_story}...[/yellow]"
        )

    if not story_body and best_fallback is not None:
        _, story_body, unique_status = best_fallback
        story_hash = hashlib.sha256(story_body.lower().encode("utf-8")).hexdigest()
        console.print(
            f"[green]✅ Menggunakan calon terbaik sah ({effective_mastodon_length(story_body)} aksara) daripada janaan sesi ini.[/green]"
        )

    if not story_body:
        return False, {"error": "Gagal menjana Post #1 yang melepasi semakan bahasa & keunikan selepas 5 cubaan."}

    p1_tpl = random.choice(GUARD_BUNDLE["post1_templates"])
    post1_text = p1_tpl.format(
        em_a=em1_a,
        em_b=em1_b,
        story_text=story_body,
        hashtags=hashtags,
    ).strip()
    if effective_mastodon_length(post1_text) > min(495, server_char_limit - 5):
        post1_text = trim_to_complete_sentence(post1_text, max_chars=min(495, server_char_limit - 5))

    # --- Panggilan Stateless #2: Ayat Sambungan Bebas untuk Reply #1 ---
    sys_r1_tpl = prompts_bundle["reply1_system"] or (
        "Anda ialah '{self_ref}', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Mastodon 'PS2 Retro Nostalgia'."
    )
    sys_r1 = (
        sys_r1_tpl.format(self_ref=self_ref, self_ref_cap=self_ref.capitalize())
        + f"\n\nMOOD PENULISAN ({mood['name']}): {mood['style']}"
    )
    usr_r1 = (
        f"INTI PATI SUMBER:\n{compact_facts}\n"
        f"POS UTAMA (ELAK ULANG AYAT INI): {story_body}\n\n"
        "Tulis 1 hingga 2 ayat sambungan bebas (15 hingga 24 patah perkataan) yang membawa pandangan tambahan "
        "atau pengalaman praktikal berkaitan topik di atas tanpa mengulang ayat pos utama:"
    )

    cont_text = ""
    r1_elapsed = 0.0
    for attempt in range(1, 6):
        inf2 = _call_llm_stateless_single_task(
            llm=llm,
            system_prompt=sys_r1,
            user_prompt=usr_r1,
            mood=mood,
            max_tokens=MASTODON_MAX_TOKENS,
        )
        r1_elapsed = inf2["elapsed_sec"]
        cleaned2 = clean_persona_bm_text(inf2["raw_text"], self_ref=self_ref)
        fitted2 = trim_to_complete_sentence(cleaned2, max_chars=165)
        ok_r, reason_r = validate_persona_bm(fitted2, disallow_dangling_start=True)
        if not ok_r:
            console.print(f"[yellow]⚠️ Cubaan Reply #1 #{attempt} ditolak ({reason_r}), menjana semula...[/yellow]")
            continue
        if len(fitted2) >= 75:
            cont_text = fitted2
            break

    if not cont_text:
        cont_text = (
            "Perkembangan komuniti dan perkongsian pengalaman sebenar macam ni memang banyak membuka mata "
            "untuk peminat teknologi serta permainan klasik."
        )

    if post_type == "PROMO_SHOP_REPLY" and product:
        p_name = format_shopee_short_label(product)
        s_url = str(product.get("shopee_url") or "").strip()
        shop_tpl = random.choice(GUARD_BUNDLE["shop_templates"])
        reply1_text = shop_tpl.format(
            em_a=em2_a,
            em_b=em2_b,
            title=source_pkg["title"],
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
            title=source_pkg["title"],
            cont_text=cont_text,
            hashtags=hashtags,
        ).strip()

    if effective_mastodon_length(reply1_text) > min(495, server_char_limit - 5):
        reply1_text = trim_to_complete_sentence(reply1_text, max_chars=min(495, server_char_limit - 5))

    return True, {
        "persona_ref": self_ref,
        "story_bm": story_body,
        "story_hash": story_hash,
        "post1_text": post1_text,
        "post1_chars": effective_mastodon_length(post1_text),
        "reply1_text": reply1_text,
        "reply1_chars": effective_mastodon_length(reply1_text),
        "unique_status": unique_status,
        "p1_elapsed_sec": p1_elapsed,
        "r1_elapsed_sec": r1_elapsed,
    }


# ==============================================================================
# 6. KLIEN REST API MASTODON (100% TEXT-ONLY THREAD)
# ==============================================================================
class MastodonTextClient:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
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
                inst = inst_resp.json()
                mc = ((inst.get("configuration") or {}).get("statuses") or {}).get("max_characters")
                if mc and int(mc) > 0:
                    self.max_characters = int(mc)
        except Exception:
            pass
        return acc

    def publish_status(
        self,
        *,
        status_text: str,
        in_reply_to_id: Optional[str] = None,
    ) -> Dict[str, str]:
        payload: Dict[str, Any] = {
            "status": status_text,
            "language": "ms",
            "visibility": "public",
        }
        if in_reply_to_id:
            payload["in_reply_to_id"] = str(in_reply_to_id)

        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=self.headers,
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
# 7. ORKESTRATOR UTAMA CLI (`M11`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="M11: Persona AI Text-Only Mastodon Auto-Poster (4 Sumber Dinamik + M07 OCR + F03 Redis)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa terbit ke Mastodon.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk permainan tertentu dari katalog.")
    parser.add_argument(
        "--source",
        type=str,
        default="",
        help="Paksa sumber tertentu: REDDIT_COMMUNITY, PSX_PLACE_FORUM, WIKIPEDIA_API, atau SKRAPER_CATALOG.",
    )
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood (M1_FAKTA_TEKNIKAL, M2_ULASAN_KOLEKTOR, M3_SEMBANG_KOMUNITI, M4_NOSTALGIA_EKSPRESIF).",
    )
    parser.add_argument(
        "--post-type",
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
        lock_token = ps2art_redis.acquire_lock("m11_mstdn_persona_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses M11 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = MastodonPersonaStore(MASTODON_PERSONA_DB_PATH, split_limit_bytes=DB_MAX_SPLIT_BYTES)
        recent = store.get_recent_history(limit=30)
        prompts_bundle = load_m11_prompts_txt()
        sources_cfg = load_m11_sources_txt()

        client = MastodonTextClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        server_char_limit = 500
        acct_label = f"@ps2retro@{urlparse(client.base_url).netloc}"
        if not args.dry_run:
            client.verify_and_detect_limits()
            server_char_limit = client.max_characters
            acct_label = client.acct

        t_min, t_max = compute_char_target_band(server_char_limit)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MASTODON PERSONA TEXT-ONLY THREAD (M11)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE MASTODON'} | Akaun: {acct_label}\n"
                f"Had Pelayan: {server_char_limit} aksara (Sasaran: {t_min}-{t_max} aksara) | "
                f"OCR: M07 (384px/2500tok/Max2) | Redis: F03 (10-Akaun)[/dim]",
                border_style="cyan",
            )
        )

        # 1. Tarik Sumber Dinamik Sebenar (Reddit + 3-5 Komen, PSX-Place, Wikipedia, atau Katalog Skraper)
        source_pkg = gather_dynamic_community_source(
            store=store,
            sources_cfg=sources_cfg,
            recent=recent,
            now_myt=now_myt,
            now_epoch=now_epoch,
            forced_source=args.source,
            forced_game=args.game,
        )

        # 2. Pilih Mood & Gaya Pembuka Ayat melalui Redis 10-Akaun
        last_mood = str(recent[0].get("mood_code", "")) if recent else ""
        if args.mood.strip():
            chosen_mood = next(
                (m for m in M11_4_MOOD_PRESETS if m["code"].lower() == args.mood.strip().lower()),
                M11_4_MOOD_PRESETS[0],
            )
        else:
            avail_moods = [m for m in M11_4_MOOD_PRESETS if m["code"] != last_mood] or M11_4_MOOD_PRESETS
            mood_map = {m["code"]: m for m in avail_moods}
            picked_m = ps2art_redis.pick_least_used_item(
                pool_name="m11_mood_presets",
                candidate_ids=list(mood_map.keys()),
                exclude_ids=[last_mood] if last_mood else [],
            )
            chosen_mood = mood_map.get(picked_m or "", random.choice(avail_moods))

        recent_openers = [str(r.get("opener_id", "")) for r in recent[:8] if r.get("opener_id")]
        opener_pool: List[Dict[str, str]] = cast(List[Dict[str, str]], prompts_bundle["openers"])
        opener_map: Dict[str, Dict[str, str]] = {o["opener_id"]: o for o in opener_pool}
        picked_o = ps2art_redis.pick_least_used_item(
            pool_name="m11_opener_styles",
            candidate_ids=list(opener_map.keys()),
            exclude_ids=recent_openers[:6],
        )
        chosen_opener: Dict[str, str] = (
            opener_map[picked_o] if (picked_o and picked_o in opener_map) else random.choice(opener_pool)
        )

        # 3. Pilih Mod Reply #1 (70% Shopee jika berkaitan PS2/Konsol, 100% Interaksi jika topik AI/IT umum)
        if args.post_type.upper() in ("PROMO_SHOP_REPLY", "INTERACTION_REPLY"):
            post_type = args.post_type.upper()
        elif not source_pkg.get("is_ps2_related", False):
            post_type = "INTERACTION_REPLY"
        else:
            last_5 = [str(r.get("post_type", "")) for r in recent[:5]]
            if len(last_5) >= 4 and last_5.count("INTERACTION_REPLY") == 0:
                post_type = "INTERACTION_REPLY"
            else:
                post_type = "PROMO_SHOP_REPLY" if random.random() < 0.70 else "INTERACTION_REPLY"

        product: Optional[Dict[str, Any]] = None
        if post_type == "PROMO_SHOP_REPLY":
            product = store.pick_rotating_shopee_product_readonly(
                topic_text=f"{source_pkg['title']} {source_pkg['fact_sheet'][:300]}",
                recent=recent,
            )
            if not product:
                post_type = "INTERACTION_REPLY"

        plan_tbl = Table(title="1. Pelan Kandungan Dinamik Mastodon (M11)", box=box.ROUNDED, header_style="bold yellow")
        plan_tbl.add_column("Komponen", style="bold white")
        plan_tbl.add_column("Pilihan Sesi Ini", style="cyan")
        plan_tbl.add_row("Sumber Dinamik", f"{source_pkg['source_type']} :: {source_pkg['source_label']}")
        plan_tbl.add_row("Tajuk Topik", source_pkg["title"][:85])
        plan_tbl.add_row("Bacaan Visual M07", "YA (384px / 2500 tok)" if source_pkg["ocr_used"] else "TIADA GAMBAR (Teks Sahaja)")
        plan_tbl.add_row(
            "Mood & Pembuka",
            f"{chosen_mood['code']} (temp={chosen_mood['temperature']}) | {chosen_opener['opener_id']}",
        )
        plan_tbl.add_row(
            "Mod Reply #1",
            f"{post_type}" + (f" ({product['product_code']} -> {product['shopee_url']})" if product else " (Perbincangan Organik)"),
        )
        console.print(plan_tbl)

        # 4. Jana Post #1 & Reply #1 secara stateless (llm.reset() + 5000 token thinking)
        llm = load_qwen_llm()
        try:
            ok_gen, gen_pkg = generate_m11_thread_content(
                llm=llm,
                store=store,
                mood=chosen_mood,
                source_pkg=source_pkg,
                opener=chosen_opener,
                post_type=post_type,
                product=product,
                prompts_bundle=prompts_bundle,
                recent=recent,
                now_epoch=now_epoch,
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

        if not ok_gen:
            console.print(f"[bold red]❌ Gagal menjana hantaran M11: {gen_pkg}[/bold red]")
            sys.exit(1)

        console.print(
            Panel(
                f"[bold yellow]1/2 POST UTAMA ({gen_pkg['post1_chars']}/{server_char_limit} aksara | Persona: {gen_pkg['persona_ref']} | Teks Sahaja):[/bold yellow]\n"
                f"[white]{gen_pkg['post1_text']}[/white]\n\n"
                f"[bold green]2/2 REPLY #1 ({post_type} | {gen_pkg['reply1_chars']}/{server_char_limit} aksara):[/bold green]\n"
                f"[cyan]{gen_pkg['reply1_text']}[/cyan]\n\n"
                f"[dim]Penjanaan Stateless (5000 tok): Post #1 ({gen_pkg['p1_elapsed_sec']}s) + Reply #1 ({gen_pkg['r1_elapsed_sec']}s) | {gen_pkg['unique_status']}[/dim]",
                title="2. Pratonton Bebenang Mastodon (M11 - 100% Teks)",
                border_style="green",
            )
        )

        p1_res = {"id": "DRY_RUN", "url": "DRY_RUN"}
        r1_res = {"id": "DRY_RUN", "url": "DRY_RUN"}

        if not args.dry_run:
            p1_res = client.publish_status(status_text=gen_pkg["post1_text"], in_reply_to_id=None)
            console.print(f"[green]🚀 1/2 Post Utama diterbitkan:[/green] {p1_res.get('url') or p1_res.get('id')}")
            time.sleep(2.0)
            r1_res = client.publish_status(
                status_text=gen_pkg["reply1_text"],
                in_reply_to_id=p1_res.get("id"),
            )
            console.print(f"[green]🚀 2/2 Reply #1 ({post_type}) diterbitkan:[/green] {r1_res.get('url') or r1_res.get('id')}")
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Mastodon.[/yellow]")

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "post_type": post_type,
            "mood_code": chosen_mood["code"],
            "angle_id": source_pkg["source_type"],
            "opener_id": chosen_opener["opener_id"],
            "game_title": source_pkg["title"],
            "source_type": source_pkg["source_type"],
            "source_id": source_pkg["source_id"],
            "source_url": source_pkg["source_url"],
            "ocr_used": source_pkg["ocr_used"],
            "story_bm": gen_pkg["story_bm"],
            "story_hash": gen_pkg["story_hash"],
            "post1_text": gen_pkg["post1_text"],
            "post1_chars": gen_pkg["post1_chars"],
            "reply1_text": gen_pkg["reply1_text"],
            "reply1_chars": gen_pkg["reply1_chars"],
            "shopee_product_code": str(product["product_code"]) if product else "",
            "shopee_url": str(product["shopee_url"]) if product else "",
            "post1_status_id": p1_res.get("id", ""),
            "post1_status_url": p1_res.get("url", ""),
            "reply1_status_id": r1_res.get("id", ""),
            "reply1_status_url": r1_res.get("url", ""),
        }

        store.save_record(final_rec, dry_run=args.dry_run)
        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Bebenang Dinamik Mastodon (M11)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Sumber & Pembuka", f"{source_pkg['source_type']} | {chosen_opener['opener_id']}")
        tbl.add_row("1/2 Post Utama", f"{p1_res.get('url') or p1_res.get('id')} ({gen_pkg['post1_chars']}/{server_char_limit} aks)")
        tbl.add_row("2/2 Reply #1", f"{post_type} -> {r1_res.get('url') or r1_res.get('id')} ({gen_pkg['reply1_chars']}/{server_char_limit} aks)")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("m11_mstdn_persona_lock", lock_token)


if __name__ == "__main__":
    main()
