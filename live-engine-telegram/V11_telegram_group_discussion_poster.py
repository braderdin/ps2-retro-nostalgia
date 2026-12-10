#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PERBINCANGAN KOMUNITI GROUP TELEGRAM (V11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V11_telegram_group_discussion_poster.py
#
# FUNGSI UTAMA:
# 1. Sasaran Eksklusif Telegram Group (`PS2XX_TG_GROUP_ID`):
#    - Menghantar topik perbincangan terus ke Group sahaja (tidak menyemakkan
#      Channel utama yang dikhaskan untuk katalog `V06`).
# 2. Tiga (3) Sumber Dinamik Sebenar (Had Teks Sumber 1,200 - 1,600 Aksara):
#    - Reddit Multi-Subreddit + 3-5 Top Comments.
#    - Forum PSX-Place (`psx-place.com` RSS).
#    - Wikipedia / MediaWiki API (artikel panjang ditapis ketat kepada
#      1,200 - 1,600 aksara supaya model 4B fokus pada inti pati utama).
# 3. Gaya Penulisan & Sasaran Panjang (400 - 850 Aksara):
#    - Ulasan santai + cadangan/idea praktikal daripada pos asal + soalan
#      interaksi pembaca Group.
#    - Putaran dwibahasa terasing: 70% Bahasa Melayu & 30% English.
#    - Prompt berbeza mengikut hari (`DAY_0`..`DAY_6`) dan 4 mood stabil
#      (`temp=0.30` hingga `0.52`, `V02` stateless `llm.reset()`, `5000` tok).
# 4. Imbangan Kandungan Supaya Group Tidak Semak:
#    - 50% dengan gambar asal sumber (`sendPhoto`) vs 50% teks sahaja (`sendMessage`).
#    - 60% sertakan pautan rujukan sumber asal vs 40% tanpa pautan sumber.
#    - 35% sertakan pautan produk Shopee (`ps2_shopee_products.db?mode=ro`)
#      vs 65% perbincangan komuniti tulen tanpa pautan jualan.
# 5. Penapis Bahasa Tepat:
#    - Hanya menapis slang/loghat pasar Indonesia (`v11_indo_slang_guard.txt`).
#    - Bahasa Indonesia standard serta Bahasa Melayu standard & pasar dibenarkan.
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
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import quote

import httpx
import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS V01 (CONFIG), V02 (LLM STATELESS), F01 & F03 (REDIS)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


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


v01_mod: Any = _load_module("V01_telegram_config", CURRENT_DIR / "V01_telegram_config.py")
v02_mod: Any = _load_module("V02_telegram_llm_engine", CURRENT_DIR / "V02_telegram_llm_engine.py")
v07_mod: Any = _load_module("V07_telegram_vision_ocr", CURRENT_DIR / "V07_telegram_vision_ocr.py")
fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

tg_cfg: Any = getattr(v01_mod, "tg_pub_config")
tg_llm: Any = getattr(v02_mod, "tg_llm_engine")
tg_vision_ocr: Any = getattr(v07_mod, "tg_vision_ocr")
ps2art_redis: Any = getattr(f03, "ps2art_redis")

# ==============================================================================
# 1. KONFIGURASI HAD SUMBER (1200-1600 AKSARA) & HASIL JANAAN (400-850 AKSARA)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
OCR_WORK_DIR: Path = TEMP_DIR / "v11_v07_ocr_work"

# Pangkalan Data Eksklusif V11 (Baca & Tulis Sahaja, Auto-Split < 26 MB)
TG_GROUP_DISC_DB_PATH: Path = DATA_DIR / "ps2_telegram_group_discussions.db"

# Pangkalan Data Produk Shopee (Baca Sahaja ?mode=ro)
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "v11_last_telegram_group_discussion.json"

# Maksimum 3 Fail .txt dalam live-engine-telegram/prompts/
V11_PROMPTS_TXT: Path = PROMPTS_DIR / "v11_discussion_prompts_bilingual.txt"
V11_SOURCES_TXT: Path = PROMPTS_DIR / "v11_sources_and_templates.txt"
V11_GUARD_TXT: Path = PROMPTS_DIR / "v11_indo_slang_guard.txt"

SHOPEE_STORE_SHORT_URL: str = "https://my.shp.ee/ChYR95yu"
DEFAULT_GAME_LIST_URL: str = "https://bit.ly/3fgGyQa"

# Had Teks Sumber (1,200 - 1,600 aksara sahaja supaya artikel panjang tidak membebankan LLM)
SOURCE_TEXT_MIN_CHARS: int = 1200
SOURCE_TEXT_MAX_CHARS: int = 1600

# Had Teks Janaan AI (400 - 850 aksara sahaja)
POST_AI_MIN_CHARS: int = 400
POST_AI_MAX_CHARS: int = 850
TG_PHOTO_CAPTION_LIMIT: int = 1015
TG_MAX_PHOTO_BYTES: int = 9_500_000

DB_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_COOLDOWN_DAYS: int = 10
SIMILAR_JACCARD_THRESHOLD: float = 0.85

HTTP_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-tg-group-curator:v1.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)

_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b|"
    r"\bperaturan\s+wajib\b|\bmandatory\s+group\b)",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`v11_discussion_prompts_bilingual.txt`, `v11_sources_and_templates.txt`, `v11_indo_slang_guard.txt`)
# ==============================================================================
def load_v11_prompts_txt() -> Dict[str, Any]:
    buckets: Dict[str, List[str]] = {
        "V11_BM_SYSTEM": [],
        "V11_EN_SYSTEM": [],
    }
    daily_bm: Dict[str, str] = {}
    daily_en: Dict[str, str] = {}
    openers: List[Dict[str, str]] = []
    sec = ""

    if V11_PROMPTS_TXT.exists():
        for raw in V11_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[V11_BM_SYSTEM]" in up:
                    sec = "BM_SYS"
                elif "[V11_EN_SYSTEM]" in up:
                    sec = "EN_SYS"
                elif "[DAILY_ANGLES_BM]" in up:
                    sec = "DAY_BM"
                elif "[DAILY_ANGLES_EN]" in up:
                    sec = "DAY_EN"
                elif "[OPENER_STYLES]" in up:
                    sec = "OP"
                continue
            if sec == "BM_SYS":
                buckets["V11_BM_SYSTEM"].append(raw)
            elif sec == "EN_SYS":
                buckets["V11_EN_SYSTEM"].append(raw)
            elif sec == "DAY_BM" and "=>" in s:
                dk, dv = [x.strip() for x in s.split("=>", 1)]
                if dk and dv:
                    daily_bm[dk.upper()] = dv
            elif sec == "DAY_EN" and "=>" in s:
                dk, dv = [x.strip() for x in s.split("=>", 1)]
                if dk and dv:
                    daily_en[dk.upper()] = dv
            elif sec == "OP" and "=>" in s:
                oid, guide = [x.strip() for x in s.split("=>", 1)]
                if oid and guide:
                    openers.append({"opener_id": oid, "guide": guide})

    if not openers:
        openers = [
            {
                "opener_id": "OP01_TERUS_ISU",
                "guide": "Terus mulakan dengan isu utama atau fakta paling menarik daripada sumber tanpa mukadimah.",
            }
        ]

    return {
        "bm_system": "\n".join(buckets["V11_BM_SYSTEM"]).strip(),
        "en_system": "\n".join(buckets["V11_EN_SYSTEM"]).strip(),
        "daily_bm": daily_bm,
        "daily_en": daily_en,
        "openers": openers,
    }


def load_v11_sources_and_templates_txt() -> Dict[str, Any]:
    subreddits: List[str] = []
    psx_feeds: List[str] = []
    wiki_topics: List[str] = []
    wiki_seeds: List[str] = []
    tpl_buckets: Dict[str, List[str]] = {
        "TEMPLATE_BM_FULL": [],
        "TEMPLATE_EN_FULL": [],
        "SOURCE_BLOCK_BM": [],
        "SOURCE_BLOCK_EN": [],
        "SHOPEE_BLOCK_BM": [],
        "SHOPEE_BLOCK_EN": [],
    }
    sec = ""

    if V11_SOURCES_TXT.exists():
        for raw in V11_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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
                else:
                    matched_tpl = next((k for k in tpl_buckets if f"[{k}]" in up), "")
                    if matched_tpl:
                        sec = matched_tpl
                continue

            if sec == "SUBS":
                for tok in s.split(","):
                    t_c = tok.strip()
                    if t_c and t_c not in subreddits:
                        subreddits.append(t_c)
            elif sec == "PSX":
                psx_feeds.append(s)
            elif sec == "WIKI_T":
                wiki_topics.append(s)
            elif sec == "WIKI_S":
                wiki_seeds.append(s)
            elif sec in tpl_buckets:
                tpl_buckets[sec].append(s.replace("\\n", "\n"))

    defaults = {
        "TEMPLATE_BM_FULL": "🗣️ Sembang Komuniti :: {topic_title}\n\n{ai_body}{source_block}{shopee_block}",
        "TEMPLATE_EN_FULL": "🗣️ Community Discussion :: {topic_title}\n\n{ai_body}{source_block}{shopee_block}",
        "SOURCE_BLOCK_BM": "\n\n🔗 Baca perbincangan asal ({source_label}):\n{source_url}",
        "SOURCE_BLOCK_EN": "\n\n🔗 Read the original thread ({source_label}):\n{source_url}",
        "SHOPEE_BLOCK_BM": "\n\n🛒 Cadangan Setup PS2 Berkaitan:\n{cta_comment_template}\n📋 Senarai Game PS2: {game_list_url}",
        "SHOPEE_BLOCK_EN": "\n\n🛒 Related PS2 Plug & Play Setup:\n📦 {product_name} ({game_count_hint})\n👉 {shopee_url}\n📋 Full PS2 Game List: {game_list_url}",
    }

    return {
        "subreddits": subreddits or ["ps2", "retrogaming", "PlayStation2", "crtgaming", "SBCGaming"],
        "psx_feeds": psx_feeds or ["https://www.psx-place.com/forums/ps2-homebrew.127/index.rss"],
        "wiki_topics": wiki_topics or ["PlayStation 2", "Emotion Engine", "DualShock"],
        "wiki_seeds": wiki_seeds or ["PlayStation 2 hardware homebrew"],
        "templates": {
            k: ("\n".join(v).strip() if v else defaults[k])
            for k, v in tpl_buckets.items()
        },
    }


def load_v11_indo_slang_guard_txt() -> Dict[str, Any]:
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: Set[str] = set()
    sec = ""

    if V11_GUARD_TXT.exists():
        for raw in V11_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[INDO_SLANG_PHRASES]" in up:
                    sec = "PHRASE"
                elif "[INDO_SLANG_WORDS]" in up:
                    sec = "WORD"
                elif "[FORBIDDEN_SLANG_AND_NSFW]" in up:
                    sec = "FORBID"
                continue
            if sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "FORBID":
                for tok in s.split(","):
                    t_c = tok.strip().lower()
                    if t_c:
                        forbidden.add(t_c)

    return {"phrases": phrases, "words": words, "forbidden": forbidden}


SLANG_GUARD = load_v11_indo_slang_guard_txt()


# ==============================================================================
# 3. PEMBERSIH TEKS & PENAPIS SLANG INDONESIA SAHAJA (BM & INDO STANDARD DIBENARKAN)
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


def _sanitize_plain_text(text: str) -> str:
    clean = normalize_mojibake(text or "")
    clean = re.sub(r"<[^>]+>", "", clean)
    return clean.replace("<", "").replace(">", "").strip()


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def clean_discussion_narrative(raw_text: str, lang: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = _sanitize_plain_text(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:ulasan|sembang|hasil|output|post|ayat|admin|min|discussion|overview)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()

    if lang == "BM":
        txt = re.sub(
            r"^(?:tahukah\s+anda|salam\s+sejahtera|salam\s+semua|hai\s+semua)[,!.\s]+",
            "",
            txt,
            flags=re.IGNORECASE,
        ).strip()
        # Hanya bersihkan slang/loghat pasar Indonesia; biarkan BM standard/pasar & Indo standard semula jadi
        for pat, rep in SLANG_GUARD["phrases"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        for pat, rep in SLANG_GUARD["words"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        txt = re.sub(r"\baku\b", lambda m: _preserve_case(m.group(0), self_ref), txt, flags=re.IGNORECASE)
        txt = re.sub(r"\b(?:min|admin)\s+(?:min|admin)\b", self_ref, txt, flags=re.IGNORECASE)
    else:
        txt = re.sub(
            r"^(?:hello\s+everyone|hi\s+everyone|hey\s+guys|did\s+you\s+know)[,!.\s]+",
            "",
            txt,
            flags=re.IGNORECASE,
        ).strip()

    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def validate_discussion_narrative(text: str, lang: str) -> Tuple[bool, str]:
    if not text or len(text.strip()) < 220:
        return False, "TERLALU_PENDEK"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"
    if _RE_META_REFUSAL.search(text):
        return False, "META_REFUSAL_AI"

    if lang == "BM":
        tokens = re.findall(r"[A-Za-z]+", text.lower())
        for tok in tokens:
            if tok in SLANG_GUARD["forbidden"]:
                return False, f"SLANG_INDO_DITOLAK:{tok}"
    return True, "OK"


def trim_to_complete_sentence(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= max_chars:
        if cleaned and cleaned[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", cleaned[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cleaned

    sliced = cleaned[:max_chars]
    ends = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(ends):
        cand = sliced[:pos].strip()
        words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
        if len(cand) >= 120 and (not words or words[-1] not in DANGLING_END_WORDS):
            return cand
    sp = sliced.rfind(" ")
    if sp > 80:
        cand2 = sliced[:sp].strip().rstrip(",;:-")
        return f"{cand2}." if cand2 else sliced.strip()
    return sliced.strip()


def _format_english_product_labels(product: Dict[str, Any]) -> Tuple[str, str]:
    raw_tier = str(product.get("storage_tier") or "PS2 USB Storage").replace("_", " ").strip()
    raw_tier = re.sub(r"\bOr\b", "/", raw_tier, flags=re.IGNORECASE)
    raw_tier = re.sub(r"\b(\d+)gb\b", lambda m: f"{m.group(1)}GB", raw_tier, flags=re.IGNORECASE)
    if "multi" in raw_tier.lower():
        raw_tier = "PS2 Pendrive / HDD (32GB - 500GB)"
    compat = str(product.get("compatibility") or "")
    if compat == "MATRIX_ONLY":
        en_name = f"{raw_tier} for PS2 Matrix Chip"
    elif compat == "NON_MATRIX_OPL_SET":
        en_name = f"{raw_tier} + FMCB / OpenTuna Mod Card Set"
    elif compat == "MOD_CARD_ONLY":
        en_name = "PS2 OPL Mod Memory Card (FMCB / OpenTuna + Code Breaker)"
    else:
        en_name = f"{raw_tier} Plug & Play PS2 Game Drive"

    raw_hint = normalize_mojibake(str(product.get("game_count_hint") or "Custom PS2 Games"))
    en_hint = re.sub(r"\bhingga\b", "to", raw_hint, flags=re.IGNORECASE)
    en_hint = re.sub(r"\bgame\b", "games", en_hint, flags=re.IGNORECASE)
    return en_name, en_hint


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA V11 (`< 26 MB` AUTO-SPLIT + `?mode=ro` SHOPEE + REDIS)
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
    return sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)


class TelegramGroupDiscussionStore:
    def __init__(self, db_path: Path = TG_GROUP_DISC_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_group_discussions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    lang_code TEXT NOT NULL,
                    mood_code TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_title TEXT NOT NULL,
                    source_url TEXT DEFAULT '',
                    has_photo INTEGER NOT NULL DEFAULT 0,
                    has_source_link INTEGER NOT NULL DEFAULT 0,
                    has_shopee_link INTEGER NOT NULL DEFAULT 0,
                    shopee_product_code TEXT DEFAULT '',
                    ai_story_text TEXT NOT NULL,
                    ai_story_chars INTEGER NOT NULL DEFAULT 0,
                    story_hash TEXT NOT NULL,
                    final_message_text TEXT NOT NULL,
                    group_message_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tgd_epoch ON telegram_group_discussions(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tgd_src ON telegram_group_discussions(source_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tgd_hash ON telegram_group_discussions(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_size_guard(self) -> None:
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

        existing = sorted(DATA_DIR.glob("ps2_telegram_group_discussions_part*.db"))
        shard_path = DATA_DIR / f"ps2_telegram_group_discussions_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM telegram_group_discussions").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM telegram_group_discussions ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(telegram_group_discussions)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO telegram_group_discussions ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM telegram_group_discussions WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_telegram_group_discussions_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM telegram_group_discussions ORDER BY posted_epoch DESC LIMIT ?",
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
                d1, _ = ps2art_redis.is_duplicate_fingerprint(f"v11_tg_src:{source_id}")
                if d1:
                    return True
            if t_hash:
                d2, _ = ps2art_redis.is_duplicate_fingerprint(f"v11_tg_title:{t_hash}")
                if d2:
                    return True
        except Exception:
            pass

        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                """
                SELECT id FROM telegram_group_discussions
                WHERE (source_id = ? OR LOWER(TRIM(source_title)) = ?)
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
            is_dup, _ = ps2art_redis.is_duplicate_fingerprint(f"v11_tg_hash:{cand_hash}")
            if is_dup:
                return False, "Ditolak Redis: Cerita sama pernah disiarkan dalam 60 hari."
        except Exception:
            pass

        for prev in recent:
            prev_story = re.sub(r"\s+", " ", str(prev.get("ai_story_text") or "").strip().lower())
            prev_hash = str(prev.get("story_hash") or "")
            prev_epoch = int(prev.get("posted_epoch") or 0)
            age_days = max(0.0, (now_epoch - prev_epoch) / 86400.0) if prev_epoch > 0 else 0.0

            if prev_hash and cand_hash == prev_hash and age_days < EXACT_COOLDOWN_DAYS:
                return False, f"Ditolak DB: Teks 100% sama ({age_days:.1f} hari lalu)."
            if prev_story:
                prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
                if cand_tokens and prev_tokens:
                    jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
                    if jaccard >= SIMILAR_JACCARD_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                        return False, f"Ditolak DB: Pertindihan kata {jaccard*100:.0f}%."

        return True, "Lulus Semakan Unik"

    def pick_rotating_shopee_product_readonly(
        self,
        topic_text: str,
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

        low = topic_text.lower()
        if "matrix" in low or "modchip" in low:
            pref = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "fortuna", "code breaker", "memory card")):
            pref = "MOD_CARD_ONLY"
        elif any(k in low for k in ("opl", "laser", "lens", "fat", "slim", "scph", "hdd", "usb")):
            pref = "NON_MATRIX_OPL_SET"
        else:
            pref = "UNIVERSAL_STORAGE"

        recent_codes = [str(r.get("shopee_product_code") or "") for r in recent[:5] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""
        pool = [r for r in rows if str(r["product_code"]) != last_code] or rows
        matched = [r for r in pool if str(r.get("compatibility") or "") == pref] or pool

        by_code = {str(r["product_code"]): r for r in matched}
        picked = ps2art_redis.pick_least_used_item(
            pool_name="v11_tg_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:4],
        )
        return by_code.get(picked or "", matched[0])

    def save_record(self, rec: Dict[str, Any], dry_run: bool = False) -> None:
        if dry_run:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO telegram_group_discussions (
                    posted_at_iso, posted_epoch, run_env, lang_code, mood_code,
                    opener_id, source_type, source_id, source_title, source_url,
                    has_photo, has_source_link, has_shopee_link, shopee_product_code,
                    ai_story_text, ai_story_chars, story_hash, final_message_text,
                    group_message_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    int(rec["posted_epoch"]),
                    rec["run_env"],
                    rec["lang_code"],
                    rec["mood_code"],
                    rec["opener_id"],
                    rec["source_type"],
                    rec["source_id"],
                    rec["source_title"],
                    rec["source_url"],
                    int(rec["has_photo"]),
                    int(rec["has_source_link"]),
                    int(rec["has_shopee_link"]),
                    rec["shopee_product_code"],
                    rec["ai_story_text"],
                    int(rec["ai_story_chars"]),
                    rec["story_hash"],
                    rec["final_message_text"],
                    rec["group_message_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_size_guard()
        _clean_wal(self.db_path)

        try:
            post_uid = f"v11_tg_{rec['posted_epoch']}_{rec['story_hash'][:10]}"
            norm_t = re.sub(r"\s+", " ", (rec["source_title"] or "").strip().lower())
            t_hash = hashlib.sha256(norm_t.encode("utf-8")).hexdigest() if norm_t else ""
            ps2art_redis.save_published_post(
                post_uid=post_uid,
                post_meta={
                    "platform": "telegram_group_discussion",
                    "published_at": rec["posted_epoch"],
                    "lang_code": rec["lang_code"],
                    "source_type": rec["source_type"],
                    "source_id": rec["source_id"],
                    "has_photo": rec["has_photo"],
                    "has_shopee_link": rec["has_shopee_link"],
                },
                dedup_fingerprint=f"v11_tg_hash:{rec['story_hash']}",
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            if rec["source_id"]:
                ps2art_redis.mark_dedup_fingerprint(
                    f"v11_tg_src:{rec['source_id']}",
                    post_uid=post_uid,
                    ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
                )
            if t_hash:
                ps2art_redis.mark_dedup_fingerprint(
                    f"v11_tg_title:{t_hash}",
                    post_uid=post_uid,
                    ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
                )
            ps2art_redis.increment_rotation_score("v11_tg_sources", rec["source_type"], delta=1.0)
            ps2art_redis.increment_rotation_score("v11_tg_openers", rec["opener_id"], delta=1.0)
            if rec["shopee_product_code"]:
                ps2art_redis.increment_rotation_score("v11_tg_shopee_products", rec["shopee_product_code"], delta=1.0)
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan skor Redis (F03): {exc}[/yellow]")


# ==============================================================================
# 5. PENARIK 3 SUMBER DINAMIK (HAD TEKS SUMBER 1,200 - 1,600 AKSARA SAHAJA)
# ==============================================================================
def _http_get_text(url: str, timeout: float = 15.0) -> Tuple[int, str]:
    try:
        with httpx.Client(headers=HTTP_HEADERS, follow_redirects=True, timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 200 and r.text:
                return 200, r.text
            c1 = r.status_code
    except Exception:
        c1 = 0
    try:
        r2 = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True)
        return r2.status_code, r2.text
    except Exception as exc:
        return c1, str(exc)


def _clean_web_text(raw: Any, max_chars: int = 1600) -> str:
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


def _bound_source_fact_sheet(raw_sheet: str, min_c: int = SOURCE_TEXT_MIN_CHARS, max_c: int = SOURCE_TEXT_MAX_CHARS) -> str:
    """
    Menapis teks sumber supaya kekal dalam lingkungan 1,200 - 1,600 aksara
    (memotong artikel Wikipedia panjang pada noktah lengkap <= 1,600 aksara).
    """
    cleaned = re.sub(r"[ \t]+", " ", (raw_sheet or "").strip())
    if len(cleaned) <= max_c:
        return cleaned
    sliced = cleaned[:max_c]
    last_stop = max(sliced.rfind("."), sliced.rfind("!"), sliced.rfind("?"), sliced.rfind("\n"))
    if last_stop >= min_c:
        return sliced[: last_stop + 1].strip()
    sp = sliced.rfind(" ")
    return (sliced[:sp] if sp >= min_c else sliced).strip() + "..."


def _extract_reddit_images_up_to_4(post_data: Dict[str, Any]) -> List[str]:
    # perubahan fungsi: ekstrak sehingga 4 gambar sumber Reddit untuk diproses V07 OCR 1-demi-1
    urls: List[str] = []
    seen: Set[str] = set()

    def _add(u: Any) -> None:
        s = html.unescape(str(u or "")).replace("&amp;", "&").strip()
        if not s.startswith(("http://", "https://")):
            return
        if any(ext in s.lower() for ext in (".mp4", ".gifv", "v.redd.it", ".svg")):
            return
        if s not in seen and len(urls) < 4:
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
            src_u = (imgs[0].get("source") or {}).get("url")
            _add(src_u)

    return urls[:4]


def _fetch_reddit_top_comments(subreddit: str, post_id: str, limit: int = 5) -> List[str]:
    if not post_id:
        return []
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
                txt = _clean_web_text(cd.get("body") or "", max_chars=230)
                if len(txt) >= 20:
                    out.append(f"[{int(cd.get('score') or 0)} pts] {txt}")
                if len(out) >= limit:
                    break
            if out:
                return out
        except Exception:
            pass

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
                    txt = _clean_web_text(cd.get("body") or "", max_chars=230)
                    if len(txt) >= 20:
                        out2.append(f"[{int(cd.get('score') or 0)} pts] {txt}")
                    if len(out2) >= limit:
                        break
                if out2:
                    return out2
        except Exception:
            pass
    return []


def fetch_v11_source_reddit(
    store: TelegramGroupDiscussionStore,
    sources_cfg: Dict[str, Any],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    subs = list(sources_cfg["subreddits"])
    random.shuffle(subs)
    candidates: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    def _ingest(p: Dict[str, Any]) -> None:
        pid = str(p.get("id") or "").strip()
        title = str(p.get("title") or "").strip()
        author = str(p.get("author") or "").strip()
        if not pid or not title or pid in seen_ids:
            return
        if p.get("over_18") or p.get("stickied") or author in ("[deleted]", "AutoModerator"):
            return
        if int(p.get("num_comments") or 0) < 3 and int(p.get("score") or 0) < 12:
            return
        sub = str(p.get("subreddit") or "ps2")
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
                "body": _clean_web_text(p.get("selftext") or "", max_chars=700),
                "score": int(p.get("score") or 0),
                "num_comments": int(p.get("num_comments") or 0),
                "permalink": permalink,
                "image_urls": _extract_reddit_images_up_to_4(p),
            }
        )

    for sub in subs[:5]:
        u = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub}&limit=12&sort=desc"
        code, body = _http_get_text(u, timeout=14.0)
        if code == 200 and body:
            try:
                for it in json.loads(body).get("data", []):
                    if isinstance(it, dict):
                        _ingest(it)
            except Exception:
                pass
        time.sleep(0.2)

    if len(candidates) < 5:
        multi = "+".join(subs[:7])
        code, body = _http_get_text(f"https://www.reddit.com/r/{multi}/hot.json?limit=25&raw_json=1", timeout=12.0)
        if code == 200 and body:
            try:
                for ch in json.loads(body).get("data", {}).get("children", []):
                    d = ch.get("data")
                    if isinstance(d, dict):
                        _ingest(d)
            except Exception:
                pass

    if not candidates:
        return None

    candidates.sort(key=lambda x: (x["num_comments"] * 3 + min(x["score"], 1500)), reverse=True)
    chosen = random.choice(candidates[: min(10, len(candidates))])
    comments = _fetch_reddit_top_comments(chosen["subreddit"], chosen["post_id"], limit=5)

    comments_block = "\n".join(f"- {c}" for c in comments[:5]) if comments else "- Fokus pada perbincangan tajuk asal."
    body_block = f"\n- Kandungan Pos Asal: {chosen['body']}" if chosen["body"] else ""
    raw_sheet = (
        f"SUMBER KOMUNITI REDDIT (r/{chosen['subreddit']}):\n"
        f"- Tajuk Perbincangan: {chosen['title']}{body_block}\n"
        f"- Komen Teratas Komuniti:\n{comments_block}"
    )
    bounded_sheet = _bound_source_fact_sheet(raw_sheet, min_c=SOURCE_TEXT_MIN_CHARS, max_c=SOURCE_TEXT_MAX_CHARS)

    return {
        "source_type": "REDDIT_COMMUNITY",
        "source_id": chosen["source_id"],
        "source_label": f"Reddit r/{chosen['subreddit']}",
        "title": chosen["title"],
        "source_url": chosen["permalink"],
        "image_url": chosen["image_urls"][0] if chosen["image_urls"] else "",
        "image_urls": chosen["image_urls"],
        "fact_sheet": bounded_sheet,
        "is_ps2_related": True,
    }


def fetch_v11_source_psxplace(
    store: TelegramGroupDiscussionStore,
    sources_cfg: Dict[str, Any],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    feeds = list(sources_cfg["psx_feeds"])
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
                clean_desc = _clean_web_text(raw_desc, max_chars=1450)
                items_pool.append(
                    {
                        "source_id": src_id,
                        "title": title,
                        "link": link,
                        "desc": clean_desc,
                        "image_urls": list(dict.fromkeys(img_urls))[:4],
                    }
                )
        except Exception:
            continue
        if items_pool:
            break

    if not items_pool:
        return None

    chosen = random.choice(items_pool[: min(8, len(items_pool))])
    raw_sheet = (
        f"SUMBER FORUM TEKNIKAL PSX-PLACE (psx-place.com):\n"
        f"- Tajuk Thread Forum: {chosen['title']}\n"
        f"- Perincian Perbincangan: {chosen['desc'] or 'Perbincangan pembangunan homebrew, OPL, dan perkakasan PlayStation 2.'}"
    )
    bounded_sheet = _bound_source_fact_sheet(raw_sheet, min_c=SOURCE_TEXT_MIN_CHARS, max_c=SOURCE_TEXT_MAX_CHARS)

    return {
        "source_type": "PSX_PLACE_FORUM",
        "source_id": chosen["source_id"],
        "source_label": "Forum PSX-Place",
        "title": chosen["title"],
        "source_url": chosen["link"],
        "image_url": chosen["image_urls"][0] if chosen["image_urls"] else "",
        "image_urls": chosen["image_urls"],
        "fact_sheet": bounded_sheet,
        "is_ps2_related": True,
    }


def fetch_v11_source_wikipedia(
    store: TelegramGroupDiscussionStore,
    sources_cfg: Dict[str, Any],
    now_epoch: int,
) -> Optional[Dict[str, Any]]:
    candidate_titles = list(sources_cfg["wiki_topics"])
    random.shuffle(candidate_titles)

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
            "&exintro=1&explaintext=1&inprop=url&pithumbsize=800"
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
                if len(extract) < 200:
                    continue
                fullurl = str(pdata.get("fullurl") or f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}")
                thumb_u = str((pdata.get("thumbnail") or {}).get("source") or "").strip()
                if thumb_u.lower().endswith(".svg"):
                    thumb_u = ""

                # Hadkan teks Wikipedia panjang kepada 1,200 - 1,600 aksara sahaja
                raw_sheet = (
                    f"SUMBER ENSIKLOPEDIA WIKIPEDIA:\n"
                    f"- Tajuk Artikel: {title}\n"
                    f"- Ringkasan Fakta Teras: {extract[:1500]}"
                )
                bounded_sheet = _bound_source_fact_sheet(
                    raw_sheet,
                    min_c=SOURCE_TEXT_MIN_CHARS,
                    max_c=SOURCE_TEXT_MAX_CHARS,
                )

                return {
                    "source_type": "WIKIPEDIA_API",
                    "source_id": src_id,
                    "source_label": f"Wikipedia ({title})",
                    "title": title,
                    "source_url": fullurl,
                    "image_url": thumb_u,
                    "image_urls": [thumb_u] if thumb_u else [],
                    "fact_sheet": bounded_sheet,
                    "is_ps2_related": True,
                }
        except Exception:
            continue

    return None


def gather_v11_dynamic_source(
    store: TelegramGroupDiscussionStore,
    sources_cfg: Dict[str, Any],
    recent: List[Dict[str, Any]],
    now_epoch: int,
    forced_source: str = "",
) -> Dict[str, Any]:
    all_types = ["REDDIT_COMMUNITY", "PSX_PLACE_FORUM", "WIKIPEDIA_API"]
    if forced_source.strip().upper() in all_types:
        primary = forced_source.strip().upper()
        order = [primary] + [s for s in all_types if s != primary]
    else:
        last_src = str(recent[0].get("source_type") or "") if recent else ""
        avail = [s for s in all_types if s != last_src] or all_types
        picked = ps2art_redis.pick_least_used_item(
            pool_name="v11_tg_sources",
            candidate_ids=avail,
            exclude_ids=[last_src] if last_src else [],
        )
        first = picked if (picked and picked in all_types) else random.choice(avail)
        order = [first] + [s for s in all_types if s != first]

    for src_kind in order:
        console.print(f"[cyan]🔎 Menarik sumber dinamik V11: {src_kind} (had 1,200-1,600 aksara)...[/cyan]")
        res: Optional[Dict[str, Any]] = None
        if src_kind == "REDDIT_COMMUNITY":
            res = fetch_v11_source_reddit(store, sources_cfg, now_epoch)
        elif src_kind == "PSX_PLACE_FORUM":
            res = fetch_v11_source_psxplace(store, sources_cfg, now_epoch)
        elif src_kind == "WIKIPEDIA_API":
            res = fetch_v11_source_wikipedia(store, sources_cfg, now_epoch)
        if res is not None:
            return res

    raise RuntimeError("Semua 3 sumber dinamik (Reddit, PSX-Place, Wikipedia) gagal memulangkan bahan baharu.")




def enrich_source_with_v07_ocr(source_pkg: Dict[str, Any], lang: str) -> Dict[str, Any]:
    """
    Memproses sehingga 4 gambar sumber secara bersiri menggunakan V07_telegram_vision_ocr
    (1 gambar per llm.reset(), 384px, temp=0.20, 30-40 patah perkataan per gambar)
    dan menyuntik bacaan visual ke dalam fact_sheet (had 1,200-1,600 aksara).
    """
    img_urls = [u for u in cast(List[str], source_pkg.get("image_urls") or []) if u][:4]
    source_pkg["ocr_used"] = 0
    source_pkg["ocr_vlm_calls"] = 0
    if not img_urls:
        return source_pkg

    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    console.print(
        f"[cyan]🔍 V07 OCR membaca {len(img_urls)} gambar sumber (1-demi-1 llm.reset(), 384px, 30-40 perkataan/gambar)...[/cyan]"
    )
    ocr_res = tg_vision_ocr.analyze_images_up_to_4(
        image_sources=img_urls,
        lang=lang,
        topic_hint=str(source_pkg.get("title") or ""),
        temp_work_dir=OCR_WORK_DIR,
        auto_unload=True,
    )
    for tmp_f in OCR_WORK_DIR.glob("v07_ocr384_*.jpg"):
        tmp_f.unlink(missing_ok=True)

    vlm_calls = int(ocr_res.get("vlm_calls") or 0)
    ocr_summary = str(ocr_res.get("ocr_summary") or "").strip()
    if vlm_calls > 0 and ocr_summary:
        source_pkg["ocr_used"] = 1
        source_pkg["ocr_vlm_calls"] = vlm_calls
        header_lbl = (
            "- Pemerhatian Visual & OCR Gambar Sumber (V07):"
            if lang == "BM"
            else "- Source Image Visual & OCR Findings (V07):"
        )
        merged_sheet = f"{source_pkg['fact_sheet']}\n{header_lbl} {ocr_summary}"
        source_pkg["fact_sheet"] = _bound_source_fact_sheet(
            merged_sheet,
            min_c=SOURCE_TEXT_MIN_CHARS,
            max_c=SOURCE_TEXT_MAX_CHARS,
        )
        console.print(
            f"[green]✅ V07 OCR selesai ({vlm_calls} panggilan terasing) -> fact_sheet dikemaskini ({len(source_pkg['fact_sheet'])} aksara).[/green]"
        )
    return source_pkg


# ==============================================================================
# 6. PENJANA ULASAN + CADANGAN + SOALAN INTERAKSI (`V02` STATELESS | 400-850 AKSARA)
# ==============================================================================
def _fit_400_to_850(text: str, min_c: int = POST_AI_MIN_CHARS, max_c: int = POST_AI_MAX_CHARS) -> Optional[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if min_c <= len(cleaned) <= max_c and cleaned[-1] in ".!?":
        words = re.findall(r"[a-zA-Z0-9\-]+", cleaned[:-1].lower())
        if not words or words[-1] not in DANGLING_END_WORDS:
            return cleaned
    if len(cleaned) > max_c:
        trimmed = trim_to_complete_sentence(cleaned, max_chars=max_c)
        if min_c <= len(trimmed) <= max_c:
            return trimmed
    return None


def generate_v11_group_discussion(
    *,
    store: TelegramGroupDiscussionStore,
    source_pkg: Dict[str, Any],
    lang: str,
    mood: Dict[str, Any],
    opener: Dict[str, str],
    include_source_link: bool,
    product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, Any],
    templates_map: Dict[str, str],
    recent: List[Dict[str, Any]],
    now_epoch: int,
) -> Dict[str, Any]:
    self_ref = random.choice(["admin", "min"]) if lang == "BM" else "I"
    day_key = f"DAY_{datetime.now(tz=MYT).weekday()}"
    daily_directive = (
        prompts_bundle.get("daily_bm", {}).get(day_key, "")
        if lang == "BM"
        else prompts_bundle.get("daily_en", {}).get(day_key, "")
    )
    daily_line = f"\nARAHAN SUDUT HARI INI ({day_key}): {daily_directive}" if daily_directive else ""

    base_sys = (
        prompts_bundle["bm_system"].format(self_ref=self_ref)
        if lang == "BM"
        else prompts_bundle["en_system"]
    )
    sys_prompt = (
        f"{base_sys}{daily_line}\n\n"
        f"GAYA PEMBUKA AYAT ({opener['opener_id']}): {opener['guide']}"
    )

    if lang == "BM":
        usr_prompt = (
            f"BAHAN SUMBER KOMUNITI / FAKTA (1,200-1,600 AKSARA):\n{source_pkg['fact_sheet']}\n\n"
            f"Tulis ulasan santai dalam Bahasa Melayu Malaysia sepanjang {POST_AI_MIN_CHARS} hingga {POST_AI_MAX_CHARS} aksara "
            f"yang merumuskan topik ini, memberi 1 cadangan atau idea berguna daripada perbincangan asal, dan menutup "
            f"dengan 1 soalan interaksi kepada ahli Group Telegram:"
        )
    else:
        usr_prompt = (
            f"COMMUNITY / ENCYCLOPEDIA SOURCE MATERIAL (1,200-1,600 CHARS):\n{source_pkg['fact_sheet']}\n\n"
            f"Write an engaging discussion post in English strictly between {POST_AI_MIN_CHARS} and {POST_AI_MAX_CHARS} characters "
            f"that summarizes the core insight, offers 1 practical suggestion or idea inspired by the source, and ends with "
            f"1 inviting question for Telegram group members:"
        )

    ai_body = ""
    elapsed_total = 0.0
    best_cand = ""

    for attempt in range(1, 6):
        res = tg_llm.generate_stateless(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            mood=mood,
        )
        elapsed_total = round(elapsed_total + float(res.get("elapsed_sec") or 0.0), 2)
        cleaned = clean_discussion_narrative(str(res.get("text") or ""), lang=lang, self_ref=self_ref)
        ok_v, reason_v = validate_discussion_narrative(cleaned, lang=lang)
        if not ok_v:
            console.print(f"[yellow]⚠️ Cubaan V11 #{attempt} ditolak ({reason_v}), menjana semula...[/yellow]")
            continue

        fitted = _fit_400_to_850(cleaned, min_c=POST_AI_MIN_CHARS, max_c=POST_AI_MAX_CHARS)
        if fitted:
            ok_u, reason_u = store.check_story_uniqueness(fitted, recent=recent, now_epoch=now_epoch)
            if not ok_u:
                console.print(f"[yellow]⚠️ Cubaan V11 #{attempt} ditolak ({reason_u}), menjana semula...[/yellow]")
                continue
            ai_body = fitted
            break

        trimmed_under = trim_to_complete_sentence(cleaned, max_chars=POST_AI_MAX_CHARS)
        if 260 <= len(trimmed_under) < POST_AI_MIN_CHARS:
            rem_min = POST_AI_MIN_CHARS - len(trimmed_under) - 1
            rem_max = POST_AI_MAX_CHARS - len(trimmed_under) - 1
            if rem_max >= 55:
                sys_ext = (
                    f"Anda ialah '{self_ref}'. Tulis 1 ayat soalan interaksi tambahan dalam Bahasa Melayu Malaysia "
                    f"({rem_min}-{rem_max} aksara) yang melengkapkan perenggan sedia ada untuk mengajak ahli Group "
                    "berkongsi pengalaman mereka tanpa emoji, tanpa hashtag, dan tamat dengan tanda soal (?)."
                    if lang == "BM"
                    else f"Write 1 concluding community question in English ({rem_min}-{rem_max} characters) completing "
                    "the paragraph to invite group replies, with no emojis or hashtags."
                )
                usr_ext = f"PERENGGAN SEDIA ADA:\n{trimmed_under}\n\nTulis 1 ayat penutup lengkap:"
                res_ext = tg_llm.generate_stateless(system_prompt=sys_ext, user_prompt=usr_ext, mood=mood)
                elapsed_total = round(elapsed_total + float(res_ext.get("elapsed_sec") or 0.0), 2)
                ext_clean = clean_discussion_narrative(str(res_ext.get("text") or ""), lang=lang, self_ref=self_ref)
                ext_fit = trim_to_complete_sentence(ext_clean, max_chars=rem_max)
                merged = f"{trimmed_under} {ext_fit}".strip()
                fitted_m = _fit_400_to_850(merged)
                if fitted_m:
                    ok_u2, _ = store.check_story_uniqueness(fitted_m, recent=recent, now_epoch=now_epoch)
                    if ok_u2:
                        ai_body = fitted_m
                        break

        if len(trimmed_under) > len(best_cand) and len(trimmed_under) <= POST_AI_MAX_CHARS:
            best_cand = trimmed_under

    if not ai_body:
        if 340 <= len(best_cand) <= POST_AI_MAX_CHARS:
            ai_body = best_cand
        else:
            if lang == "BM":
                ai_body = (
                    f"Menarik bila meneliti perkongsian komuniti tentang {source_pkg['title']} daripada "
                    f"{source_pkg['source_label']}. Banyak perbincangan ini menyentuh bagaimana pendekatan setup "
                    f"yang kemas dan penjagaan perkakasan yang betul dapat memanjangkan jangka hayat konsol klasik "
                    f"PS2 tanpa perlu ubah suai berisiko. Cadangan min, pastikan setiap kabel, kad memori, dan storan "
                    f"permainan disusun mengikut keserasian model konsol masing-masing supaya sesi bermain sentiasa lancar. "
                    f"Korang sendiri pernah cuba atau alami situasi macam ni kat setup PS2 di rumah?"
                )
            else:
                ai_body = (
                    f"Looking closely at the recent discussion around {source_pkg['title']} from {source_pkg['source_label']}, "
                    f"it is clear how much thought retro enthusiasts still put into keeping classic PlayStation 2 hardware "
                    f"running smoothly. A practical takeaway here is to match your storage and boot setup properly to your "
                    f"specific console revision so optical drives experience less wear over time. Have you tried a similar "
                    f"approach on your own PS2 setup at home?"
                )

    source_block = ""
    if include_source_link and str(source_pkg.get("source_url") or "").startswith("http"):
        s_tpl = templates_map["SOURCE_BLOCK_BM" if lang == "BM" else "SOURCE_BLOCK_EN"]
        source_block = s_tpl.format(
            source_label=_sanitize_plain_text(str(source_pkg["source_label"])),
            source_url=str(source_pkg["source_url"]).strip(),
        )

    shopee_block = ""
    if product is not None:
        if lang == "BM":
            cta_clean = _sanitize_plain_text(str(product.get("cta_comment_template") or ""))
            g_list = str(product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip()
            shopee_block = templates_map["SHOPEE_BLOCK_BM"].format(
                cta_comment_template=cta_clean,
                game_list_url=g_list,
            )
        else:
            en_name, en_hint = _format_english_product_labels(product)
            s_url = str(product.get("shopee_url") or SHOPEE_STORE_SHORT_URL).strip()
            g_list = str(product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip()
            shopee_block = templates_map["SHOPEE_BLOCK_EN"].format(
                product_name=en_name,
                game_count_hint=en_hint,
                shopee_url=s_url,
                game_list_url=g_list,
            )

    s_blk = f"\n\n{source_block.strip()}" if source_block.strip() else ""
    p_blk = f"\n\n{shopee_block.strip()}" if shopee_block.strip() else ""
    main_tpl = templates_map["TEMPLATE_BM_FULL" if lang == "BM" else "TEMPLATE_EN_FULL"]
    final_msg = main_tpl.format(
        topic_title=_sanitize_plain_text(str(source_pkg["title"]))[:95],
        ai_body=ai_body,
        source_block=s_blk,
        shopee_block=p_blk,
    ).strip()

    return {
        "ai_body": ai_body,
        "ai_chars": len(ai_body),
        "story_hash": hashlib.sha256(ai_body.lower().encode("utf-8")).hexdigest(),
        "final_message": final_msg,
        "elapsed_sec": elapsed_total,
    }


# ==============================================================================
# 7. PENERBIT KE TELEGRAM GROUP SAHAJA (`sendPhoto` / `sendMessage`)
# ==============================================================================
class TelegramGroupDiscussionClient:
    def __init__(self, base_url: str, group_id: str) -> None:
        if not base_url or not group_id:
            raise RuntimeError("Kredensial Bot Token atau PS2XX_TG_GROUP_ID tiada dalam V01_telegram_config.")
        self.base_url = base_url.rstrip("/")
        self.group_id = str(group_id).strip()

    def try_download_source_image(self, image_url: str) -> Optional[Tuple[bytes, str]]:
        if not image_url or not image_url.startswith("http"):
            return None
        try:
            r = requests.get(image_url, headers=HTTP_HEADERS, timeout=25)
            if r.status_code != 200 or len(r.content) < 4096 or len(r.content) > TG_MAX_PHOTO_BYTES:
                return None
            ctype = str(r.headers.get("Content-Type") or "").lower()
            if not any(x in ctype for x in ("image/jpeg", "image/jpg", "image/png", "image/webp")):
                return None
            ext = "png" if "png" in ctype else ("webp" if "webp" in ctype else "jpg")
            return r.content, ext
        except Exception:
            return None

    def publish_to_group(
        self,
        *,
        text: str,
        photo_tuple: Optional[Tuple[bytes, str]] = None,
    ) -> Tuple[int, bool]:
        """Menghantar mesej ke Group sahaja (sendPhoto jika ada gambar sah & <= 1015 aksara, jika tidak sendMessage)."""
        if photo_tuple is not None and len(text) <= TG_PHOTO_CAPTION_LIMIT:
            img_bytes, ext = photo_tuple
            mime = f"image/{'png' if ext == 'png' else ('webp' if ext == 'webp' else 'jpeg')}"
            resp = requests.post(
                f"{self.base_url}/sendPhoto",
                data={
                    "chat_id": self.group_id,
                    "caption": text,
                },
                files={"photo": (f"v11_topic.{ext}", img_bytes, mime)},
                timeout=60,
            )
            data = resp.json()
            if resp.status_code == 200 and data.get("ok"):
                return int((data.get("result") or {}).get("message_id") or 0), True

        resp2 = requests.post(
            f"{self.base_url}/sendMessage",
            json={
                "chat_id": self.group_id,
                "text": text,
                "disable_web_page_preview": False,
            },
            timeout=30,
        )
        data2 = resp2.json()
        if resp2.status_code != 200 or not data2.get("ok"):
            raise RuntimeError(f"Gagal hantar perbincangan V11 ke Group Telegram: {data2}")
        return int((data2.get("result") or {}).get("message_id") or 0), False


# ==============================================================================
# 8. ORKESTRATOR UTAMA CLI (`V11`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="V11: Penerbit Perbincangan Komuniti Dinamik ke Telegram Group Sahaja (2 Hari Sekali)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa terbit ke Telegram Group.")
    parser.add_argument(
        "--lang",
        type=str,
        default="",
        choices=["", "BM", "EN"],
        help="Paksa bahasa siaran (BM atau EN; kosongkan untuk putaran 70%% BM / 30%% EN).",
    )
    parser.add_argument(
        "--source",
        type=str,
        default="",
        help="Paksa sumber tertentu: REDDIT_COMMUNITY, PSX_PLACE_FORUM, atau WIKIPEDIA_API.",
    )
    parser.add_argument(
        "--force-cadence",
        action="store_true",
        help="Abaikan semakan selang 2 hari sekali (berguna untuk ujian manual).",
    )
    args = parser.parse_args()

    t_start = time.time()
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    cfg_ok, cfg_errs = tg_cfg.validate(require_mtproto=False)
    if not cfg_ok:
        raise RuntimeError(f"Konfigurasi V01_telegram_config tidak lengkap: {cfg_errs}")

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("v11_tg_group_disc_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses V11 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = TelegramGroupDiscussionStore(TG_GROUP_DISC_DB_PATH)
        recent = store.get_recent_history(limit=20)

        # Kawalan Kekerapan 2 Hari Sekali (minimum ~40 jam antara hantaran V11 di Group)
        if not args.dry_run and not args.force_cadence and recent:
            last_epoch = int(recent[0].get("posted_epoch") or 0)
            hours_since = (now_epoch - last_epoch) / 3600.0
            if hours_since < 40.0:
                console.print(
                    f"[yellow]ℹ️ Hantaran V11 terakhir baru sahaja diterbitkan {hours_since:.1f} jam lalu "
                    f"(polisi 2 hari sekali / >= 40 jam). Melangkau sesi ini supaya Group tidak semak.[/yellow]"
                )
                return

        prompts_bundle = load_v11_prompts_txt()
        src_tpl_bundle = load_v11_sources_and_templates_txt()
        templates_map: Dict[str, str] = cast(Dict[str, str], src_tpl_bundle["templates"])

        # 1. Putaran Bahasa 70% BM / 30% EN
        if args.lang in ("BM", "EN"):
            lang = args.lang
        else:
            last_2_langs = [str(r.get("lang_code") or "") for r in recent[:2]]
            if len(last_2_langs) >= 2 and last_2_langs[0] == "EN" and last_2_langs[1] == "EN":
                lang = "BM"
            elif len(last_2_langs) >= 3 and all(x == "BM" for x in last_2_langs):
                lang = "EN"
            else:
                lang = "BM" if random.random() < 0.70 else "EN"

        # 2. Tarik 1 daripada 3 Sumber Dinamik (1,200 - 1,600 aksara) + V07 OCR (Max 4 Gambar 1-demi-1)
        source_pkg = gather_v11_dynamic_source(
            store=store,
            sources_cfg=src_tpl_bundle,
            recent=recent,
            now_epoch=now_epoch,
            forced_source=args.source,
        )
        source_pkg = enrich_source_with_v07_ocr(source_pkg, lang=lang)

        # 3. Imbangan Gambar (50%), Pautan Sumber (60%), dan Link Produk Shopee (35%)
        last_photo_flag = int(recent[0].get("has_photo") or 0) if recent else 0
        want_photo = bool(source_pkg.get("image_url")) and (
            (last_photo_flag == 0) if recent else (random.random() < 0.50)
        )

        last_src_link_flag = int(recent[0].get("has_source_link") or 0) if recent else 0
        include_source_link = bool(source_pkg.get("source_url")) and (
            True if last_src_link_flag == 0 else (random.random() < 0.45)
        )

        last_2_shop = [int(r.get("has_shopee_link") or 0) for r in recent[:2]]
        if sum(last_2_shop) >= 1:
            include_shopee = random.random() < 0.25
        else:
            include_shopee = random.random() < 0.40

        product: Optional[Dict[str, Any]] = None
        if include_shopee:
            product = store.pick_rotating_shopee_product_readonly(
                topic_text=f"{source_pkg['title']} {source_pkg['fact_sheet'][:350]}",
                recent=recent,
            )
            if not product:
                include_shopee = False

        # 4. Pilih Mood (0.30-0.52) & Gaya Pembuka Ayat
        last_mood = str(recent[0].get("mood_code") or "") if recent else ""
        chosen_mood = tg_llm.get_mood(exclude_code=last_mood)

        recent_openers = [str(r.get("opener_id") or "") for r in recent[:6] if r.get("opener_id")]
        opener_pool: List[Dict[str, str]] = cast(List[Dict[str, str]], prompts_bundle["openers"])
        opener_map = {o["opener_id"]: o for o in opener_pool}
        picked_o = ps2art_redis.pick_least_used_item(
            pool_name="v11_tg_openers",
            candidate_ids=list(opener_map.keys()),
            exclude_ids=recent_openers[:4],
        )
        chosen_opener = opener_map.get(picked_o or "", random.choice(opener_pool))

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PERBINCANGAN KOMUNITI GROUP TELEGRAM (V11)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE GROUP ONLY'} | Bahasa: {lang} | "
                f"Sumber: {source_pkg['source_type']} ({len(source_pkg['fact_sheet'])} aksara) | V07 OCR: {source_pkg.get('ocr_vlm_calls', 0)} gambar\n"
                f"Imbangan: Gambar={'YA' if want_photo else 'TIDAK'} | Link Sumber={'YA' if include_source_link else 'TIDAK'} | "
                f"Link Shopee={'YA (' + str(product['product_code']) + ')' if product else 'TIDAK'}[/dim]",
                border_style="cyan",
            )
        )

        # 5. Jana Ulasan + Cadangan + Soalan Interaksi (400 - 850 aksara) melalui V02 Stateless
        try:
            gen = generate_v11_group_discussion(
                store=store,
                source_pkg=source_pkg,
                lang=lang,
                mood=chosen_mood,
                opener=chosen_opener,
                include_source_link=include_source_link,
                product=product,
                prompts_bundle=prompts_bundle,
                templates_map=templates_map,
                recent=recent,
                now_epoch=now_epoch,
            )
        finally:
            tg_llm.unload()

        console.print(
            Panel(
                f"[bold yellow]ULASAN AI ({gen['ai_chars']} aksara [400-850] | {chosen_mood['code']} | {chosen_opener['opener_id']}):[/bold yellow]\n"
                f"[white]{gen['final_message']}[/white]",
                title=f"Pratonton Siaran Group Telegram (V11) :: {source_pkg['source_label']}",
                border_style="green",
            )
        )

        msg_id_str = "DRY_RUN"
        actual_has_photo = 0

        if not args.dry_run:
            tg_client = TelegramGroupDiscussionClient(
                base_url=tg_cfg.bot_api_base_url,
                group_id=tg_cfg.group_id,
            )
            photo_tuple: Optional[Tuple[bytes, str]] = None
            if want_photo and source_pkg.get("image_url"):
                photo_tuple = tg_client.try_download_source_image(str(source_pkg["image_url"]))

            sent_id, sent_with_photo = tg_client.publish_to_group(
                text=gen["final_message"],
                photo_tuple=photo_tuple,
            )
            msg_id_str = str(sent_id)
            actual_has_photo = 1 if sent_with_photo else 0
            console.print(
                f"[bold green]🚀 Perbincangan V11 diterbitkan ke Group Telegram ({tg_cfg.group_id}):[/bold green] "
                f"message_id={msg_id_str} (Bergambar={'YA' if sent_with_photo else 'TEKS SAHAJA'})"
            )
        else:
            actual_has_photo = 1 if want_photo else 0
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Group Telegram.[/yellow]")

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "lang_code": lang,
            "mood_code": chosen_mood["code"],
            "opener_id": chosen_opener["opener_id"],
            "source_type": source_pkg["source_type"],
            "source_id": source_pkg["source_id"],
            "source_title": source_pkg["title"],
            "source_url": str(source_pkg.get("source_url") or ""),
            "has_photo": actual_has_photo,
            "has_source_link": 1 if include_source_link else 0,
            "has_shopee_link": 1 if product else 0,
            "shopee_product_code": str(product["product_code"]) if product else "",
            "ai_story_text": gen["ai_body"],
            "ai_story_chars": gen["ai_chars"],
            "story_hash": gen["story_hash"],
            "final_message_text": gen["final_message"],
            "group_message_id": msg_id_str,
        }
        store.save_record(final_rec, dry_run=args.dry_run)
        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Perbincangan Group Telegram (V11)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Sasaran", f"Telegram Group Sahaja ({tg_cfg.group_id})")
        tbl.add_row("Sumber & V07 OCR", f"{source_pkg['source_type']} ({len(source_pkg['fact_sheet'])} aks) | OCR={source_pkg.get('ocr_vlm_calls', 0)} img")
        tbl.add_row("Bahasa & Panjang AI", f"{lang} | {gen['ai_chars']} aksara [400-850]")
        tbl.add_row("Imbangan Media & Pautan", f"Foto={actual_has_photo} | Sumber={int(include_source_link)} | Shopee={int(bool(product))}")
        tbl.add_row("Message ID Group", msg_id_str)
        tbl.add_row("Masa Siap", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("v11_tg_group_disc_lock", lock_token)


if __name__ == "__main__":
    main()
