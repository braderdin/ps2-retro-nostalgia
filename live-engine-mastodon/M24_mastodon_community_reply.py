#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN SEMBANG BALAS KOMUNITI MASTODON (M24)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M24_mastodon_community_reply.py
#
# FUNGSI UTAMA:
# 1. Semakan Balasan Pemilik Pos Terdahulu (Auto-Like Sahaja):
#    - Jika pemilik pos asal membalas komen kita pada sesi seterusnya, sistem
#      hanya menekan Like (`favourite`) pada balasan mereka tanpa membalas
#      berkali-kali.
# 2. Penjanaan Kata Kunci Dinamik LLM (`n_ctx=8192`, `5000` Token Thinking,
#    `llm.reset()`) + Sandaran Baca-Sahaja (`?mode=ro`) ke DB M22 (`liked_posts`):
#    - Mengutamakan 4 peringkat sasaran:
#      1) Melayu  2) Malaysia (BM/EN)  3) Sedikit Indonesia  4) Antarabangsa (EN).
# 3. Pengendalian Visual Gambar, Video & Pautan via M07 (`384px`, `2500` Token,
#    `1` Gambar Per Proses `llm.reset()`, Maksimum `2` Gambar/Snapshot Per Pos):
#    - Mengekstrak imej, sehingga 2 snapshot video (`ffmpeg`), dan kad/ringkasan
#      pautan luaran sebelum menyahmuat model VLM (`unload()`).
# 4. Penghalaan Bahasa Automatik & 4 Mood Penalaan Stabil (`temp=0.30` - `0.52`):
#    - Pos Melayu / Indonesia / serantau Asia Tenggara (Brunei, Sabah, Sarawak)
#      dibalas dalam Bahasa Melayu Malaysia; pos Inggeris / asing dibalas dalam
#      Bahasa Inggeris (`English`).
# 5. Pangkalan Data Eksklusif: Baca & tulis hanya pada `data/ps2_mastodon_community_replies.db`.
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
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import quote, urlparse

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS F01, F03 (10-AKAUN REDIS) & M07 (OCR MASTODON 384PX)
# ------------------------------------------------------------------------------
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


fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
m07_mod: Any = _load_module("M07_mastodon_vision_ocr", CURRENT_DIR / "M07_mastodon_vision_ocr.py")

ps2art_redis: Any = getattr(f03, "ps2art_redis")
mastodon_vision_ocr: Any = getattr(m07_mod, "mastodon_vision_ocr")

# ==============================================================================
# KONFIGURASI SEMBANG BALAS KOMUNITI MASTODON (M24)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
OCR_WORK_DIR: Path = TEMP_DIR / "m24_m07_ocr_run"

# Pangkalan Data Eksklusif M24 (Baca & Tulis)
REPLIES_DB_PATH: Path = DATA_DIR / "ps2_mastodon_community_replies.db"
# Pangkalan Data M22 (Baca Sahaja ?mode=ro untuk fallback pos yang sudah di-like)
M22_DISCOVERY_DB_RO_PATH: Path = DATA_DIR / "ps2_mastodon_community_discovery.db"
LAST_REPORT_JSON: Path = TEMP_DIR / "m24_last_community_reply_report.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M24_TOPICS_TXT: Path = PROMPTS_DIR / "m24_micro_topics.txt"
M24_PROMPTS_TXT: Path = PROMPTS_DIR / "m24_prompts_bm.txt"
M24_FILTERS_TXT: Path = PROMPTS_DIR / "m24_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

DEFAULT_REPLY_LIMIT: int = 20
MAX_CLI_REPLY_LIMIT: int = 50
MAX_POST_AGE_DAYS: float = 7.0
AUTHOR_COOLDOWN_DAYS: int = 5
REPLY_MIN_CHARS: int = 85
REPLY_MAX_CHARS: int = 260
MASTODON_SAFE_MAX_CHARS: int = 485

M24_N_CTX: int = 8192
M24_THINKING_MAX_TOKENS: int = 5000
KW_ACTIVE_FILTER_WINDOW: int = 100
KW_ARCHIVE_MAX_ROWS: int = 10000
KW_DEDUP_DAYS: int = 3
DB_MAX_SPLIT_BYTES: int = 30 * 1024 * 1024

TIER_ORDER: List[str] = [
    "TIER_1_MELAYU",
    "TIER_2_MALAYSIA",
    "TIER_3_INDONESIA",
    "TIER_4_INTERNATIONAL",
]

TIER_LABELS: Dict[str, str] = {
    "TIER_1_MELAYU": "1. Melayu",
    "TIER_2_MALAYSIA": "2. Malaysia (MY/EN)",
    "TIER_3_INDONESIA": "3. Indonesia",
    "TIER_4_INTERNATIONAL": "4. Antarabangsa (EN)",
}

TIER_QUOTA_SHARES: Dict[str, float] = {
    "TIER_1_MELAYU": 0.45,
    "TIER_2_MALAYSIA": 0.30,
    "TIER_3_INDONESIA": 0.12,
    "TIER_4_INTERNATIONAL": 0.13,
}

MALAY_MONTHS_MAP: Dict[int, str] = {
    1: "Januari", 2: "Februari", 3: "Mac", 4: "April",
    5: "Mei", 6: "Jun", 7: "Julai", 8: "Ogos",
    9: "September", 10: "Oktober", 11: "November", 12: "Disember",
}

MALAY_DAYS_MAP: Dict[int, str] = {
    0: "Isnin", 1: "Selasa", 2: "Rabu", 3: "Khamis",
    4: "Jumaat", 5: "Sabtu", 6: "Ahad",
}

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 HINGGA 0.52)
# ==============================================================================
M24_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_SANTAI_BERFAKTA",
        "label": "Mood 1 :: Santai, Neutral & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Balas terus dan neutral berdasarkan fakta atau isu dalam cerita penulis. "
            "Kongsikan satu sudut pandang atau pengetahuan am yang berkaitan tanpa menyelitkan topik lain."
        ),
    },
    {
        "mood_id": "M2_TEGUR_SAPA_MESRA",
        "label": "Mood 2 :: Sembang Rakan Komuniti",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Berbual secara ramah, matang, dan bersahaja seperti rakan sebaya. "
            "Ulas isi cerita mereka secara positif dan tutup dengan satu soalan ringan yang berkaitan dengan topik pos itu."
        ),
    },
    {
        "mood_id": "M3_LEMBUT_BEREMPATI",
        "label": "Mood 3 :: Lembut, Sopan & Menghargai",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya rakan sekopi yang lembut, beradab, dan menyokong. Sentiasa menghargai perkongsian "
            "penulis dengan sopan—DILARANG sama sekali membangkang, membantah, mengkritik, atau mengeji."
        ),
    },
    {
        "mood_id": "M4_WAWASAN_ISU_DUNIA",
        "label": "Mood 4 :: Wawasan Matang & Pengetahuan Dunia",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya lelaki dewasa 35 tahun yang berpengetahuan luas tentang perkembangan teknologi, sains, "
            "sukan, budaya, dan kehidupan harian. Berikan ulasan bernas yang selari dengan konteks pos penulis."
        ),
    },
]

MALE_INDICATORS: Tuple[str, ...] = (
    "muhammad", "mohd", "muhd", "ahmad", "amir", "amirul", "hafiz", "hafizul",
    "syafiq", "azlan", "faiz", "faizal", "haziq", "irfan", "rizal", "zulkifli",
    "hakim", "danial", "aiman", "farhan", "iqbal", "khairul", "nizam", "azhar",
    "firdaus", "izzat", "luqman", "naim", "syahir", "haris", "harith", "shahrul",
    "abang", "abg", "bro", "brader", "ayah", "papa", "suami", "encik", "he/him", "lelaki",
)

FEMALE_INDICATORS: Tuple[str, ...] = (
    "nur", "nurul", "siti", "aisyah", "farah", "nabilah", "aina", "syahirah",
    "intan", "puteri", "putri", "alia", "alya", "amira", "amirah", "atirah",
    "balqis", "dayana", "fatimah", "hanis", "hidayah", "izzati", "khadijah",
    "maisara", "nadia", "najwa", "natasha", "nora", "qistina", "sarah", "sofia",
    "suraya", "syafiqah", "umairah", "yasmin", "zulaikha", "zahra", "anis", "husna",
    "akak", "kak", "sis", "ummi", "umi", "mama", "ibu", "mak", "puan", "isteri", "she/her", "wanita",
)

_RE_MALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALE_INDICATORS) + r")\b", re.IGNORECASE)
_RE_FEMALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in FEMALE_INDICATORS) + r")\b", re.IGNORECASE)

_RE_FOREIGN_NON_LATIN = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)

_RE_SOURCE_IS_GAMING = re.compile(
    r"\b(?:ps1|ps2|ps3|ps4|ps5|playstation|xbox|nintendo|switch|steam|game|games|gaming|gamer|konsol|console|retro|dualshock|handheld|anbernic|miyoo|rpg|indie\s+game)\b",
    re.IGNORECASE,
)

_RE_UNSOLICITED_GAMING = re.compile(
    r"\b(?:ps2|ps1|ps3|ps4|ps5|playstation|dualshock|retro\s+gaming|game\s+retro)\b",
    re.IGNORECASE,
)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`m24_micro_topics.txt`, `m24_prompts_bm.txt`, `m24_filters_guard.txt`)
# ==============================================================================
def load_m24_topics_txt() -> Dict[str, List[str]]:
    pools: Dict[str, List[str]] = {t: [] for t in TIER_ORDER}
    sec = ""
    if M24_TOPICS_TXT.exists():
        for raw in M24_TOPICS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                for t_key in TIER_ORDER:
                    if f"[{t_key}]" in up:
                        sec = t_key
                        break
                continue
            if sec in pools:
                pools[sec].append(s)

    if not pools["TIER_1_MELAYU"]:
        pools["TIER_1_MELAYU"] = ["kopi ais kaw dan kafe tempatan", "rakit pc bajet dan teknologi harian"]
    if not pools["TIER_2_MALAYSIA"]:
        pools["TIER_2_MALAYSIA"] = ["malaysian cafe hopping and weekend food"]
    if not pools["TIER_3_INDONESIA"]:
        pools["TIER_3_INDONESIA"] = ["koleksi konsol retro ps2 dan musik santai"]
    if not pools["TIER_4_INTERNATIONAL"]:
        pools["TIER_4_INTERNATIONAL"] = ["space exploration astronomy and open source ai"]
    return pools


def load_m24_prompts_txt() -> Dict[str, str]:
    kw_lines: List[str] = []
    bm_lines: List[str] = []
    en_lines: List[str] = []
    sec = ""

    if M24_PROMPTS_TXT.exists():
        for raw in M24_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[KEYWORD_SYSTEM_PROMPT]" in up:
                    sec = "KW"
                elif "[REPLY_BM_SYSTEM_PROMPT]" in up:
                    sec = "BM"
                elif "[REPLY_EN_SYSTEM_PROMPT]" in up:
                    sec = "EN"
                continue
            if sec == "KW":
                kw_lines.append(raw)
            elif sec == "BM":
                bm_lines.append(raw)
            elif sec == "EN":
                en_lines.append(raw)

    return {
        "keyword_system": "\n".join(kw_lines).strip(),
        "reply_bm_system": "\n".join(bm_lines).strip(),
        "reply_en_system": "\n".join(en_lines).strip(),
    }


def load_m24_filters_txt() -> Dict[str, Any]:
    sensitive_tokens: List[str] = []
    malay_words: List[str] = []
    my_markers: List[str] = []
    id_markers: List[str] = []
    sea_markers: List[str] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    sec = ""

    if M24_FILTERS_TXT.exists():
        for raw in M24_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[SENSITIVE_AND_TOXIC_TOKENS]" in up:
                    sec = "SENS"
                elif "[MALAY_CORE_SIGNALS]" in up:
                    sec = "MY_CORE"
                elif "[MALAYSIA_MARKERS]" in up:
                    sec = "MY_LOC"
                elif "[INDONESIA_MARKERS]" in up:
                    sec = "ID_LOC"
                elif "[SEA_REGIONAL_MARKERS]" in up:
                    sec = "SEA"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                continue

            if sec in ("SENS", "MY_CORE", "MY_LOC", "ID_LOC", "SEA"):
                items = [x.strip().lower() for x in s.split(",") if x.strip()]
                if sec == "SENS":
                    sensitive_tokens.extend(items)
                elif sec == "MY_CORE":
                    malay_words.extend(items)
                elif sec == "MY_LOC":
                    my_markers.extend(items)
                elif sec == "ID_LOC":
                    id_markers.extend(items)
                elif sec == "SEA":
                    sea_markers.extend(items)
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))

    def _compile_re(lst: List[str], fb: List[str]) -> re.Pattern[str]:
        src = list(dict.fromkeys(lst or fb))
        return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in src) + r")\b", re.IGNORECASE)

    return {
        "re_sensitive": _compile_re(sensitive_tokens, ["kemalangan", "meninggal", "politik", "nsfw", "slot", "gacor"]),
        "re_malay": _compile_re(malay_words, ["aku", "saya", "korang", "dan", "yang", "tak", "dah"]),
        "re_my_loc": _compile_re(my_markers, ["malaysia", "kuala lumpur", "selangor", "penang", "mamak"]),
        "re_id_loc": _compile_re(id_markers, ["indonesia", "jakarta", "bandung", "gue", "nggak"]),
        "re_sea": _compile_re(sea_markers, ["brunei", "sabah", "sarawak", "singapura"]),
        "phrases": phrases,
        "words": words,
    }


FILTERS_BUNDLE: Dict[str, Any] = load_m24_filters_txt()


def strip_html_tags(raw_html: str) -> str:
    if not raw_html:
        return ""
    txt = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


_RE_EN_STOPWORDS = re.compile(
    r"\b(?:the|and|with|for|from|this|that|these|those|have|has|had|was|were|are|you|your|their|our|just|what|when|where|how|why|into|about|which|would|could|should|been|being|also|more|than|very|some|into|over|after|before)\b",
    re.IGNORECASE,
)
_RE_EURO_NON_EN = re.compile(
    r"\b(?:les|des|une|dans|pour|avec|sur|mais|vous|nous|est|sont|noticias|para|con|por|los|las|una|del|como|pero|und|der|die|das|mit|für|ist|sind|che|non|per|con|sono|della|degli|alla)\b",
    re.IGNORECASE,
)


def classify_post_tier_and_reply_lang(
    text_blob: str,
    acct: str = "",
    lang_hint: str = "",
    default_tier: str = "TIER_2_MALAYSIA",
) -> Optional[Tuple[str, str]]:
    """
    Mengelaskan pos kepada (tier, reply_lang) dengan perbandingan tepat kata tugas BM vs EN:
    - Jika pos dominan Bahasa Melayu / Indonesia / serantau -> reply_lang = 'BM'.
    - Jika pos dominan Bahasa Inggeris -> reply_lang = 'EN' (walaupun akaun dari Malaysia).
    - Menolak berita bahasa Eropah bukan Inggeris serta isu sensitif.
    """
    combined = f"{acct} {text_blob}".strip()
    if not combined or len(text_blob.strip()) < 6:
        return None
    if FILTERS_BUNDLE["re_sensitive"].search(combined):
        return None

    clean_text_only = re.sub(r"https?://\S+|#\w+|@[A-Za-z0-9._-]+", " ", text_blob).lower()
    low = combined.lower()
    acct_low = acct.lower()
    l_code = lang_hint.lower().strip()

    if l_code in ("fr", "es", "de", "it", "pt", "nl", "ru", "ja", "ko", "zh", "ar"):
        return None

    malay_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_malay"].finditer(clean_text_only)})
    en_hits = len({m.group(0).lower() for m in _RE_EN_STOPWORDS.finditer(clean_text_only)})
    euro_hits = len({m.group(0).lower() for m in _RE_EURO_NON_EN.finditer(clean_text_only)})
    my_loc_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_my_loc"].finditer(low)})
    id_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_id_loc"].finditer(low)})
    sea_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_sea"].finditer(low)})

    if euro_hits >= 2 and malay_hits == 0 and en_hits <= 1:
        return None

    is_id_domain = (".my.id" in acct_low) or bool(re.search(r"\.id(?:\b|$)", acct_low))
    has_dot_my = (not is_id_domain) and bool(re.search(r"\.my(?:\b|$)", acct_low))

    # Tentukan sama ada teks sebenar adalah BM atau EN
    is_bm_dominant = (
        l_code in ("ms", "id")
        or (malay_hits >= 3 and malay_hits >= en_hits)
        or (malay_hits >= 2 and en_hits <= 1)
        or (sea_hits >= 1 and en_hits <= 1)
    )

    # 1. Melayu & Serantau (BM dominan, bukan Indonesia) -> Balas BM
    if is_bm_dominant and id_hits == 0 and not is_id_domain:
        return "TIER_1_MELAYU", "BM"

    # 2. Malaysia (Melayu atau Inggeris) -> Bahasa balasan ikut bahasa pos (BM atau EN)
    if has_dot_my or (my_loc_hits >= 1 and not is_id_domain):
        r_lang = "BM" if is_bm_dominant else "EN"
        return "TIER_2_MALAYSIA", r_lang

    # 3. Sedikit Indonesia -> Balas BM (Bahasa Melayu Malaysia)
    if is_id_domain or id_hits >= 1 or l_code == "id":
        return "TIER_3_INDONESIA", "BM"

    # 4. Antarabangsa (English) -> Balas EN
    if default_tier in ("TIER_1_MELAYU", "TIER_2_MALAYSIA") and is_bm_dominant:
        return "TIER_2_MALAYSIA", "BM"

    return "TIER_4_INTERNATIONAL", "EN"


def detect_author_gender(acct: str, display_name: str, bio: str, post_text: str) -> str:
    name_blob = f"{display_name} {acct.split('@')[0]}".lower()
    full_blob = f"{display_name} {bio} {post_text}".lower()
    m_name = len(_RE_MALE.findall(name_blob))
    f_name = len(_RE_FEMALE.findall(name_blob))
    if f_name > m_name:
        return "WANITA"
    if m_name > f_name:
        return "LELAKI"
    m_full = len(_RE_MALE.findall(full_blob))
    f_full = len(_RE_FEMALE.findall(full_blob))
    if f_full > m_full:
        return "WANITA"
    if m_full > f_full:
        return "LELAKI"
    return "NEUTRAL"


def build_malaysia_date_only_context(now_myt: datetime) -> str:
    day_name = MALAY_DAYS_MAP.get(now_myt.weekday(), "")
    month_name = MALAY_MONTHS_MAP.get(now_myt.month, "")
    day_type = "Hujung Minggu" if now_myt.weekday() in (5, 6) else "Hari Bekerja"
    return f"{day_name} ({day_type}), Bulan {month_name} {now_myt.year}"


# ==============================================================================
# 3. PANGKALAN DATA EKSKLUSIF M24 (`data/ps2_mastodon_community_replies.db`)
#    + BACA SAHAJA (`?mode=ro`) KE DB M22 (`liked_posts`)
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


class MastodonCommunityReplyStore:
    def __init__(self, db_path: Path = REPLIES_DB_PATH, split_limit_bytes: int = DB_MAX_SPLIT_BYTES) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.split_limit_bytes = split_limit_bytes
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS community_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status_id TEXT NOT NULL UNIQUE,
                    author_id TEXT NOT NULL,
                    author_acct TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    reply_lang TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    reply_status_id TEXT NOT NULL,
                    owner_replied_liked INTEGER NOT NULL DEFAULT 0,
                    replied_epoch INTEGER NOT NULL,
                    replied_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_keyword_history (
                    kw_norm TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    used_epoch INTEGER NOT NULL,
                    used_count INTEGER DEFAULT 1,
                    last_used_iso TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m24_author_ep ON community_replies(author_id, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m24_reply_sid ON community_replies(reply_status_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m24_kw_ep ON search_keyword_history(used_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_replied_status_ids(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT status_id FROM community_replies").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recently_replied_author_ids(self, cooldown_days: int = AUTHOR_COOLDOWN_DAYS) -> Set[str]:
        cutoff_ep = int(time.time()) - (cooldown_days * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT author_id FROM community_replies WHERE replied_epoch >= ?",
                (cutoff_ep,),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_last_mood_id(self) -> str:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT mood_id FROM community_replies ORDER BY replied_epoch DESC LIMIT 1").fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            conn.close()

    def get_pending_owner_reply_watch(self, lookback_days: int = 7) -> Dict[str, Dict[str, Any]]:
        cutoff_ep = int(time.time()) - (lookback_days * 86400)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM community_replies
                WHERE owner_replied_liked = 0
                  AND reply_status_id != ''
                  AND reply_status_id != 'DRY_RUN'
                  AND replied_epoch >= ?
                """,
                (cutoff_ep,),
            ).fetchall()
            return {str(r["reply_status_id"]): dict(r) for r in rows}
        finally:
            conn.close()

    def mark_owner_reply_liked(self, reply_status_id: str) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "UPDATE community_replies SET owner_replied_liked = 1 WHERE reply_status_id = ?",
                (reply_status_id,),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_active_filter_keywords_100(self) -> Set[str]:
        cutoff_ep = int(time.time()) - (KW_DEDUP_DAYS * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT kw_norm FROM search_keyword_history
                WHERE used_epoch >= ?
                ORDER BY used_epoch DESC
                LIMIT ?
                """,
                (cutoff_ep, KW_ACTIVE_FILTER_WINDOW),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def record_local_keywords(self, items: List[Tuple[str, str]], now_iso: str) -> None:
        if not items:
            return
        now_ep = int(time.time())
        conn = sqlite3.connect(str(self.db_path))
        try:
            for kw_norm, tier in items:
                conn.execute(
                    """
                    INSERT INTO search_keyword_history (kw_norm, tier, used_epoch, used_count, last_used_iso)
                    VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(kw_norm) DO UPDATE SET
                        tier = excluded.tier,
                        used_epoch = excluded.used_epoch,
                        used_count = COALESCE(search_keyword_history.used_count, 0) + 1,
                        last_used_iso = excluded.last_used_iso
                    """,
                    (kw_norm, tier, now_ep, now_iso),
                )
            conn.execute(
                """
                DELETE FROM search_keyword_history
                WHERE kw_norm NOT IN (
                    SELECT kw_norm FROM search_keyword_history
                    ORDER BY used_epoch DESC
                    LIMIT ?
                )
                """,
                (KW_ARCHIVE_MAX_ROWS,),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def fetch_m22_liked_posts_fallback_readonly(
        self,
        replied_status_ids: Set[str],
        recent_author_ids: Set[str],
        limit: int = 35,
    ) -> List[Dict[str, Any]]:
        """
        Baca sahaja (?mode=ro) ke `data/ps2_mastodon_community_discovery.db` (jadual `liked_posts`)
        apabila carian kata kunci baharu belum mencukupi untuk memenuhi sasaran 20 pos.
        """
        if not M22_DISCOVERY_DB_RO_PATH.exists():
            return []
        ro_uri = f"file:{M22_DISCOVERY_DB_RO_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        out: List[Dict[str, Any]] = []
        try:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='liked_posts'"
            ).fetchone()
            if not cur:
                return []
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(liked_posts)").fetchall()}
            rows = conn.execute(
                "SELECT * FROM liked_posts ORDER BY liked_at_iso DESC LIMIT 180"
            ).fetchall()
            for r in rows:
                d = dict(r)
                sid = str(d.get("status_id") or "")
                aid = str(d.get("author_id") or "")
                if not sid or sid in replied_status_ids or aid in recent_author_ids:
                    continue
                p_txt = str(d.get("post_text") or "") if "post_text" in cols else ""
                acct = str(d.get("author_acct") or "") if "author_acct" in cols else ""
                disp = str(d.get("author_display_name") or acct) if "author_display_name" in cols else acct
                p_url = str(d.get("post_url") or "") if "post_url" in cols else ""
                raw_m = str(d.get("media_urls_json") or "[]") if "media_urls_json" in cols else "[]"
                try:
                    m_urls = [str(u) for u in json.loads(raw_m) if str(u).startswith("http")][:2]
                except Exception:
                    m_urls = []

                tier_raw = str(d.get("tier") or "TIER_2_MALAYSIA")
                cls = classify_post_tier_and_reply_lang(
                    text_blob=f"{disp} {p_txt}",
                    acct=acct,
                    default_tier=tier_raw if tier_raw in TIER_ORDER else "TIER_2_MALAYSIA",
                )
                if cls is None and p_txt:
                    continue
                tier_final, r_lang = cls if cls is not None else (
                    tier_raw if tier_raw in TIER_ORDER else "TIER_2_MALAYSIA",
                    "EN" if tier_raw == "TIER_4_INTERNATIONAL" else "BM",
                )
                out.append(
                    {
                        "status_id": sid,
                        "author_id": aid,
                        "author_acct": acct,
                        "display_name": disp[:48],
                        "bio": "",
                        "gender": detect_author_gender(acct, disp, "", p_txt),
                        "tier": tier_final,
                        "reply_lang": r_lang,
                        "source_origin": "M22_LIKED_DB_RO",
                        "age_days": 1.0,
                        "text": p_txt[:500],
                        "post_url": p_url,
                        "image_urls": m_urls,
                        "video_urls": [],
                        "video_thumbs": [],
                        "card_title": "",
                        "card_description": "",
                        "card_image": "",
                        "card_url": "",
                        "ocr_summary": "",
                    }
                )
                if len(out) >= limit:
                    break
        except Exception:
            return []
        finally:
            conn.close()
        return out

    def save_reply(
        self,
        *,
        status_id: str,
        author_id: str,
        author_acct: str,
        tier: str,
        reply_lang: str,
        mood_id: str,
        reply_text: str,
        reply_status_id: str,
        replied_epoch: int,
        replied_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO community_replies (
                    status_id, author_id, author_acct, tier, reply_lang,
                    mood_id, reply_text, reply_status_id, owner_replied_liked,
                    replied_epoch, replied_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    status_id,
                    author_id,
                    author_acct,
                    tier,
                    reply_lang,
                    mood_id,
                    reply_text,
                    reply_status_id,
                    replied_epoch,
                    replied_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 4. EKSTRAKTOR SNAPSHOT VIDEO (FFMPEG) & PAUTAN LUARAN -> OCR M07 (384PX)
# ==============================================================================
def _resolve_ffmpeg() -> Optional[str]:
    try:
        iio = importlib.import_module("imageio_ffmpeg")
        exe = str(iio.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _extract_video_snapshots_for_m07(
    video_urls: List[str],
    video_thumbs: List[str],
    work_dir: Path,
    max_snapshots: int = 2,
) -> List[Any]:
    """Mengekstrak sehingga 2 bingkai snapshot daripada video Mastodon untuk dibaca oleh M07 (384px)."""
    snapshots: List[Any] = []
    ffmpeg_exe = _resolve_ffmpeg()

    if ffmpeg_exe and video_urls:
        v_url = video_urls[0]
        work_dir.mkdir(parents=True, exist_ok=True)
        for idx, seek_sec in enumerate(("00:00:01", "00:00:04"), 1):
            if len(snapshots) >= max_snapshots:
                break
            out_jpg = work_dir / f"vid_snap_{idx:02d}.jpg"
            cmd = [
                ffmpeg_exe, "-y",
                "-ss", seek_sec,
                "-i", v_url,
                "-frames:v", "1",
                "-q:v", "4",
                str(out_jpg),
            ]
            try:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18)
                if res.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 1500:
                    snapshots.append(out_jpg)
            except Exception:
                continue

    if not snapshots and video_thumbs:
        for t_url in video_thumbs[:max_snapshots]:
            if t_url.startswith("http"):
                snapshots.append(t_url)

    return snapshots[:max_snapshots]


def _extract_link_preview_if_needed(
    text: str,
    card_title: str,
    card_desc: str,
    card_image: str,
    card_url: str,
) -> Tuple[str, str, str, str]:
    """Jika status ada URL tetapi objek `card` kosong, tarik ringkasan ringkas OpenGraph."""
    if card_title or card_desc or card_image:
        return card_title, card_desc, card_image, card_url

    m_url = re.search(r"https?://[^\s<>()\"']+", text or "")
    if not m_url:
        return "", "", "", ""
    target_u = m_url.group(0).rstrip(".,;:!?")
    try:
        r = requests.get(
            target_u,
            headers={"User-Agent": "Mozilla/5.0 (compatible; PS2RetroCurator/1.0)"},
            timeout=10,
            allow_redirects=True,
        )
        if r.status_code != 200 or "text/html" not in (r.headers.get("Content-Type") or "").lower():
            return "", "", "", target_u
        body = r.text[:45000]
        t_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', body, re.IGNORECASE)
        if not t_m:
            t_m = re.search(r"<title[^>]*>([^<]+)</title>", body, re.IGNORECASE)
        d_m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:description|description)["\'][^>]+content=["\']([^"\']+)["\']', body, re.IGNORECASE)
        i_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', body, re.IGNORECASE)
        og_title = html.unescape(t_m.group(1)).strip()[:160] if t_m else ""
        og_desc = html.unescape(d_m.group(1)).strip()[:260] if d_m else ""
        og_img = html.unescape(i_m.group(1)).strip() if i_m else ""
        return og_title, og_desc, og_img, target_u
    except Exception:
        return "", "", "", target_u


def run_m07_ocr_for_candidates(
    candidates: List[Dict[str, Any]],
    max_scan: int,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """
    Menjalankan OCR M07 (`384px`, `2500` token, `1` gambar per proses `llm.reset()`,
    maksimum `2` gambar/snapshot per pos) dan menyahmuat model VLM (`unload()`).
    """
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    safe_list: List[Dict[str, Any]] = []
    total_vlm_calls = 0
    dropped_sensitive = 0

    try:
        for idx, item in enumerate(candidates, 1):
            if len(safe_list) >= max_scan:
                break

            c_title, c_desc, c_img, c_url = _extract_link_preview_if_needed(
                text=str(item.get("text") or ""),
                card_title=str(item.get("card_title") or ""),
                card_desc=str(item.get("card_description") or ""),
                card_image=str(item.get("card_image") or ""),
                card_url=str(item.get("card_url") or ""),
            )
            item["card_title"] = c_title
            item["card_description"] = c_desc
            item["card_image"] = c_img
            item["card_url"] = c_url

            if FILTERS_BUNDLE["re_sensitive"].search(f"{c_title} {c_desc}"):
                dropped_sensitive += 1
                continue

            visual_sources: List[Any] = []
            for img_u in list(item.get("image_urls") or [])[:2]:
                if str(img_u).startswith("http"):
                    visual_sources.append(str(img_u))

            post_dir = OCR_WORK_DIR / f"m24_post_{idx:03d}"
            if len(visual_sources) < 2 and (item.get("video_urls") or item.get("video_thumbs")):
                snaps = _extract_video_snapshots_for_m07(
                    video_urls=list(item.get("video_urls") or []),
                    video_thumbs=list(item.get("video_thumbs") or []),
                    work_dir=post_dir,
                    max_snapshots=2 - len(visual_sources),
                )
                visual_sources.extend(snaps)

            if len(visual_sources) < 2 and c_img.startswith("http"):
                visual_sources.append(c_img)

            if not visual_sources:
                shutil.rmtree(post_dir, ignore_errors=True)
                safe_list.append(item)
                continue

            hint = f"{item.get('text', '')[:500]} | {c_title}".strip()
            ocr_res = mastodon_vision_ocr.analyze_images_up_to_2(
                image_sources=visual_sources[:2],
                topic_hint=hint,
                temp_work_dir=post_dir,
                auto_unload=False,
            )
            shutil.rmtree(post_dir, ignore_errors=True)
            total_vlm_calls += int(ocr_res.get("vlm_calls") or 0)
            ocr_summary = str(ocr_res.get("ocr_summary") or "").strip()

            if ocr_summary and FILTERS_BUNDLE["re_sensitive"].search(ocr_summary):
                dropped_sensitive += 1
                console.print(f"  [yellow]🚫 Gugur @{item['author_acct']} (Visual sensitif dikesan M07 OCR)[/yellow]")
                continue

            item["ocr_summary"] = ocr_summary
            if ocr_summary:
                console.print(
                    f"  [cyan]🖼️ M07 OCR @{item['author_acct']} ({ocr_res.get('vlm_calls')} imej @ 384px):[/cyan] "
                    f"[dim]{ocr_summary[:140]}...[/dim]"
                )
            safe_list.append(item)
    finally:
        try:
            mastodon_vision_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe_list, total_vlm_calls, dropped_sensitive


# ==============================================================================
# 5. INFERENS MODEL 4B STATELESS (`n_ctx=8192`, `5000` TOKEN THINKING, `llm.reset()`)
# ==============================================================================
def load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(
            f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M24_N_CTX} | thinking={M24_THINKING_MAX_TOKENS} tok)...[/cyan]"
        )
        return Llama(
            model_path=str(model_path),
            n_ctx=M24_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M24_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _call_llm_stateless_single_task(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
) -> str:
    """1 tugasan = 1 panggilan terasing secara stateless dengan llm.reset() & 5000 token thinking."""
    llm.reset()
    call_kwargs: Dict[str, Any] = {
        "messages": [
            {"role": "system", "content": system_prompt.strip()},
            {"role": "user", "content": user_prompt.strip()},
        ],
        "temperature": float(mood["temperature"]),
        "top_p": float(mood["top_p"]),
        "top_k": int(mood["top_k"]),
        "repeat_penalty": float(mood["repeat_penalty"]),
        "max_tokens": M24_THINKING_MAX_TOKENS,
    }
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    try:
        raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
    except TypeError:
        raw_resp = _chat_fn(**call_kwargs)
    resp = cast(Dict[str, Any], raw_resp)
    choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
    msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
    return str(msg.get("content") or "")


def generate_dynamic_keywords_stateless(
    llm: Any,
    store: MastodonCommunityReplyStore,
    topics_pool: Dict[str, List[str]],
    prompts_bundle: Dict[str, str],
    date_only_ctx: str,
    now_iso: str,
) -> List[Tuple[str, str]]:
    active_100 = store.get_active_filter_keywords_100()
    sys_kw = prompts_bundle["keyword_system"]
    accepted: List[Tuple[str, str]] = []
    seen_norms: Set[str] = set()
    to_record: List[Tuple[str, str]] = []

    for attempt_idx in range(1, 5):
        mood = M24_4_MOOD_PRESETS[(attempt_idx - 1) % len(M24_4_MOOD_PRESETS)]
        seeds_summary: List[str] = []
        for t_key in TIER_ORDER:
            pool_t = topics_pool.get(t_key) or []
            if pool_t:
                seeds_summary.append(f"{t_key}: {random.choice(pool_t)}")

        avoid_str = ", ".join(list(active_100)[-12:]) or "tiada"
        usr_kw = (
            f"Konteks Hari & Bulan Malaysia: {date_only_ctx}\n"
            f"Benih Sub-Topik Mikro:\n" + "\n".join(f"- {s}" for s in seeds_summary) + "\n"
            f"Elakkan ulang: {avoid_str}\n"
            "Jana 8 kata kunci carian baharu (1-3 patah perkataan berjarak) dalam JSON selepas </think>:"
        )
        raw_out = _call_llm_stateless_single_task(llm, sys_kw, usr_kw, mood)
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.IGNORECASE).strip()
        items: List[Any] = []
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            try:
                obj = json.loads(m.group(0))
                items = obj.get("keywords") or []
            except Exception:
                items = []
        if not items:
            for pair_m in re.finditer(r'\{\s*"t"\s*:\s*"([^"]+)"\s*,\s*"k"\s*:\s*"([^"]+)"\s*\}', cleaned):
                items.append({"t": pair_m.group(1), "k": pair_m.group(2)})
        if not items:
            arr_m = re.search(r"\[[\s\S]*\]", cleaned)
            if arr_m:
                try:
                    arr_obj = json.loads(arr_m.group(0))
                    if isinstance(arr_obj, list):
                        for elem in arr_obj:
                            if isinstance(elem, str):
                                items.append({"t": "TIER_1_MELAYU", "k": elem})
                            elif isinstance(elem, dict):
                                items.append(elem)
                except Exception:
                    pass
        if not items:
            continue

        for it in items:
            if not isinstance(it, dict):
                continue
            t_val = str(it.get("t") or "TIER_1_MELAYU").strip().upper()
            if t_val not in TIER_ORDER:
                t_val = "TIER_1_MELAYU"
            kw = re.sub(r"[^A-Za-z0-9\s]", " ", str(it.get("k") or "")).strip().lower()
            kw = re.sub(r"\s+", " ", kw)
            _ambiguous_my_map = {
                "proton": ["proton wira", "proton saga", "proton perdana", "proton emas"],
                "sabah": ["kota kinabalu sabah", "gunung kinabalu sabah", "sabah sarawak"],
                "perak": ["ipoh perak", "negeri perak"],
                "laptop": ["komputer riba", "laptop malaysia"],
                "parcel": ["parcel shopee", "tunggu parcel"],
                "bundle": ["kedai bundle", "bundle malaysia"],
                "linux": ["komuniti linux", "linux malaysia"],
                "kucing": ["kucing oyen", "anak bulus"],
            }
            if kw in _ambiguous_my_map:
                kw = random.choice(_ambiguous_my_map[kw])
            if len(kw) < 3 or len(kw) > 34 or len(kw.split()) > 4:
                continue
            if kw in seen_norms or kw in active_100:
                continue
            if FILTERS_BUNDLE["re_sensitive"].search(kw):
                continue
            try:
                dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m24_kw:{kw}")
                if dup_r:
                    continue
            except Exception:
                pass
            seen_norms.add(kw)
            accepted.append((kw, t_val))
            to_record.append((kw, t_val))
            try:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m24_kw:{kw}",
                    post_uid="m24_kw",
                    ttl_seconds=KW_DEDUP_DAYS * 86400,
                )
            except Exception:
                pass

        if len(accepted) >= 14:
            break

    store.record_local_keywords(to_record, now_iso=now_iso)
    accepted.sort(key=lambda x: TIER_ORDER.index(x[1]))
    return accepted


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


_RE_TITLE_ABBR_END = re.compile(r"\b(?:dr|en|pn|cik|ir|prof|tn|hj|hjh|st|mt)\.$", re.IGNORECASE)
_RE_CLICHE_OPENERS = re.compile(
    r"^(?:"
    r"that['’]?s\s+(?:a|an|such|really|quite|so|truly|hilarious)|"
    r"that\s+sounds\s+(?:like|really|so|truly)|"
    r"it['’]?s\s+(?:fascinating|truly|really|amazing|great|wonderful)|"
    r"it\s+is\s+(?:truly|absolutely|really|fascinating|wonderful|great|amazing)|"
    r"it['’]?s\s+(?:wonderful|great)|"
    r"what\s+a\s+(?:fascinating|great|wonderful|cool|fun|lovely|nice)|"
    r"menarik\s+perkongsian|wah,\s*memang|kongsi\s+tips|salam\s+sejahtera"
    r")\b",
    re.IGNORECASE,
)


def _extract_opening_prefix(text: str, num_words: int = 2) -> str:
    words = re.findall(r"[a-zA-Z0-9'’]+", (text or "").lower())
    return " ".join(words[:num_words])


def _clean_and_validate_reply(
    raw_text: str,
    reply_lang: str,
    self_ref: str,
    gender: str,
    allow_gaming_terms: bool,
    allow_malaysia_mention: bool = False,
    recent_openers: Optional[List[str]] = None,
) -> Optional[str]:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = re.sub(r"^(?:balasan|komen|jawapan|hasil|output|reply|comment|min|saya|admin)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"@[A-Za-z0-9._-]+", "", txt)

    if reply_lang == "BM":
        for pat, rep in FILTERS_BUNDLE["phrases"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        for pat, rep in FILTERS_BUNDLE["words"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
        if gender == "WANITA":
            txt = re.sub(r"\bbro\b", "sis", txt, flags=re.IGNORECASE)

    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]

    if not txt or len(txt) < REPLY_MIN_CHARS:
        return None
    if _RE_CLICHE_OPENERS.search(txt):
        return None
    if recent_openers:
        op_prefix = _extract_opening_prefix(txt, 2)
        if op_prefix and op_prefix in recent_openers:
            return None
    if not allow_malaysia_mention:
        txt = re.sub(r"\s+(?:in|for|across|around|di|ke|dari)\s+Malaysia\b", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\bMalaysia['’]?s\s+", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\bMalaysian\s+", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s+,", ",", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
    if FILTERS_BUNDLE["re_sensitive"].search(txt):
        return None
    if not allow_gaming_terms and _RE_UNSOLICITED_GAMING.search(txt):
        return None

    sliced = txt[:REPLY_MAX_CHARS]
    stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if cand.endswith(".") and _RE_TITLE_ABBR_END.search(cand):
            continue
        if REPLY_MIN_CHARS <= len(cand) <= REPLY_MAX_CHARS:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cand
    return None


def _build_safe_fallback_reply(post_text: str, reply_lang: str, self_ref: str, gender: str) -> str:
    low = post_text.lower()
    if reply_lang == "EN":
        en_pool = [
            "Reading details like this always adds good context to how things are progressing. Which part stood out most to you?",
            "Seeing practical updates shared straight from hands-on experience makes a big difference. How long have you been following this?",
            "Good points raised here, especially looking at how everyday habits and tools fit together. What are you planning to try next?",
            "Nice snapshot of the moment, definitely brings a calm break to the feed. How has your day been shaping up so far?",
        ]
        if any(k in low for k in ("space", "nasa", "astronomy", "science")):
            return "Space and astronomy updates always put daily routines into a wider perspective. Which mission or discovery are you watching closest?"
        if any(k in low for k in ("ai", "llm", "linux", "code", "open source", "tech", "retro", "crt", "ps2")):
            return "Hands-on hardware and software tinkering like this keeps classic and modern setups fun to explore. How is it running for you so far?"
        return random.choice(en_pool)

    bm_pool = [
        f"Baca catatan santai macam ni buat hari rasa lebih ringan, {self_ref} pun suka tengok perkongsian harian yang bersahaja. Macam mana suasana hari ni?",
        f"Seronok tengok perkembangan dan pengalaman yang dikongsikan ni, banyak benda kecil yang boleh dijadikan panduan. Apa rancangan seterusnya?",
        f"Santai betul suasana yang diceritakan tu, sesuai sangat untuk ambil masa bertenang sekejap. Selalu luangkan masa macam ni ke?",
    ]
    if any(k in low for k in ("pc", "gpu", "laptop", "ai", "llm", "linux", "teknologi", "gajet", "ps2", "retro")):
        sapa = " bro" if gender == "LELAKI" else ""
        return f"Perkembangan teknologi dan setup macam ni memang seronok diikuti{sapa}, {self_ref} pun suka tengok hasil kerja kemas begini. Guna untuk projek apa sekarang?"
    if any(k in low for k in ("makan", "nasi", "roti", "mamak", "kopi", "teh", "sarapan", "sedap")):
        sapa_w = " sis" if gender == "WANITA" else ""
        return f"Hidangan dan minuman santai macam ni memang kena dengan selera{sapa_w}, {self_ref} pun rasa berselera bila tengok. Port biasa singgah ke tu?"
    return random.choice(bm_pool)


def generate_community_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    post_item: Dict[str, Any],
    prompts_bundle: Dict[str, str],
    date_only_ctx: str,
    recent_openers: Optional[List[str]] = None,
) -> Tuple[str, str]:
    reply_lang = str(post_item.get("reply_lang") or "BM")
    self_ref = "I" if reply_lang == "EN" else random.choice(["saya", "min"])
    gender = str(post_item.get("gender") or "NEUTRAL")
    acct = str(post_item.get("author_acct") or "")
    post_text = str(post_item.get("text") or "").strip()
    ocr_summary = str(post_item.get("ocr_summary") or "").strip()
    c_title = str(post_item.get("card_title") or "").strip()
    c_desc = str(post_item.get("card_description") or "").strip()

    full_blob = f"{post_text} {ocr_summary} {c_title} {c_desc}"
    is_gaming = bool(_RE_SOURCE_IS_GAMING.search(full_blob))
    allow_malaysia = bool(FILTERS_BUNDLE["re_my_loc"].search(f"{acct} {full_blob}")) or bool(re.search(r"\.my(?:\b|$)", acct.lower()))

    if reply_lang == "EN":
        sys_prompt = prompts_bundle["reply_en_system"].format(
            mood_label=mood["label"],
            mood_instruction=mood["instruction"],
        )
    else:
        if gender == "LELAKI":
            g_guide = "Penulis ialah LELAKI: guna gaya sembang santai dan beradab lelaki Malaysia 35 tahun (boleh selit 'bro' jika sesuai)."
        elif gender == "WANITA":
            g_guide = "Penulis ialah WANITA: guna bahasa lembut dan sopan (DILARANG guna 'bro' atau 'weh'; boleh guna 'sis' atau neutral)."
        else:
            g_guide = "Jantina penulis NEUTRAL: guna gaya sembang santai Malaysia yang ramah dan sopan."
        sys_prompt = prompts_bundle["reply_bm_system"].format(
            mood_label=mood["label"],
            mood_instruction=mood["instruction"],
            gender_guide=g_guide,
            self_ref=self_ref,
        )

    link_part = f"\nRingkasan Pautan: {c_title} - {c_desc}" if (c_title or c_desc) else ""
    ocr_part = f"\nBacaan Visual / Video OCR M07: {ocr_summary}" if ocr_summary else ""
    avoid_open_txt = ", ".join(f"'{o}'" for o in (recent_openers or [])[-8:])
    avoid_open_line = f"Elakkan mulakan ayat dengan frasa ini: {avoid_open_txt}\n" if avoid_open_txt else ""
    usr_prompt = (
        f"Rujukan Hari & Bulan: {date_only_ctx}\n"
        f"Bahasa Balasan Wajib: {reply_lang}\n"
        f"{avoid_open_line}"
        f"Hantaran Penulis: \"{post_text}\"{link_part}{ocr_part}\n\n"
        f"Fikirkan dalam <think>...</think> supaya balasan neutral, terus merujuk isi sumber tanpa meniru mana-mana templat pembuka, "
        f"dan jangan sebut Malaysia kecuali disebut dalam hantaran penulis. Kemudian tulis 1 hingga 2 ayat balasan dalam bahasa {reply_lang} ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara):"
    )

    for _ in range(1, 5):
        raw_out = _call_llm_stateless_single_task(llm, sys_prompt, usr_prompt, mood)
        fitted = _clean_and_validate_reply(
            raw_text=raw_out,
            reply_lang=reply_lang,
            self_ref=self_ref,
            gender=gender,
            allow_gaming_terms=is_gaming,
            allow_malaysia_mention=allow_malaysia,
            recent_openers=recent_openers,
        )
        if fitted:
            return fitted, self_ref

    return _build_safe_fallback_reply(post_text, reply_lang, self_ref, gender), self_ref


# ==============================================================================
# 6. KLIEN REST API MASTODON (AUTO-LIKE OWNER REPLY, CARIAN & BALAS KOMEN)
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


def _parse_iso_age_days(iso_str: str, now_utc: datetime) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 86400.0
    except Exception:
        return None


class MastodonCommunityReplyClient:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.my_id: str = ""
        self.my_acct: str = ""

    def verify_account(self) -> Dict[str, Any]:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = cast(Dict[str, Any], resp.json())
        self.my_id = str(acc.get("id") or "")
        host = urlparse(self.base_url).netloc
        self.my_acct = f"@{acc.get('username', '')}@{host}"
        return acc

    def _get_json(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 20) -> Tuple[int, Any]:
        try:
            r = requests.get(f"{self.base_url}{path}", headers=self.headers, params=params, timeout=timeout)
            if r.status_code == 200:
                return 200, r.json()
            return r.status_code, None
        except Exception:
            return 0, None

    def favourite_status(self, status_id: str) -> bool:
        r = requests.post(
            f"{self.base_url}/api/v1/statuses/{status_id}/favourite",
            headers=self.headers,
            timeout=20,
        )
        return r.status_code == 200

    def like_owner_replies_only(self, store: MastodonCommunityReplyStore, dry_run: bool = False) -> int:
        """
        Fasa 0: Jika pemilik pos asal membalas komen kita dari run terdahulu,
        hanya tekan Like (`favourite`) pada komen balasan mereka tanpa membalas berkali-kali.
        """
        watch_map = store.get_pending_owner_reply_watch(lookback_days=7)
        if not watch_map:
            return 0

        code, notifs = self._get_json("/api/v1/notifications", params={"types[]": "mention", "limit": 50})
        if code != 200 or not isinstance(notifs, list):
            return 0

        liked_owner_replies = 0
        for n_raw in notifs:
            if not isinstance(n_raw, dict):
                continue
            st = cast(Dict[str, Any], n_raw.get("status") or {})
            in_reply_to = str(st.get("in_reply_to_id") or "")
            if not in_reply_to or in_reply_to not in watch_map:
                continue

            tracked = watch_map[in_reply_to]
            reply_author = cast(Dict[str, Any], st.get("account") or {})
            reply_author_id = str(reply_author.get("id") or "")
            if reply_author_id != str(tracked.get("author_id") or ""):
                continue

            owner_reply_sid = str(st.get("id") or "")
            if not owner_reply_sid:
                continue

            if not dry_run:
                if not bool(st.get("favourited")):
                    self.favourite_status(owner_reply_sid)
                store.mark_owner_reply_liked(in_reply_to)
            liked_owner_replies += 1
            console.print(
                f"  [magenta]❤️ Pemilik pos @{tracked['author_acct']} membalas komen kita → "
                f"Like sahaja diberi (tiada balasan berulang).[/magenta]"
            )

        return liked_owner_replies

    def search_cheerful_posts_pool(
        self,
        *,
        keyword_plan: List[Tuple[str, str]],
        replied_status_ids: Set[str],
        recent_author_ids: Set[str],
        target_pool_size: int = 60,
    ) -> List[Dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        by_tier: Dict[str, List[Dict[str, Any]]] = {t: [] for t in TIER_ORDER}
        seen_sids: Set[str] = set()
        seen_authors: Set[str] = set()

        def _ingest_status(st: Dict[str, Any], default_tier: str) -> None:
            if not isinstance(st, dict) or st.get("reblog") is not None:
                return
            if st.get("in_reply_to_id") is not None:
                return
            sid = str(st.get("id") or "")
            acc = cast(Dict[str, Any], st.get("account") or {})
            aid = str(acc.get("id") or "")
            acct = str(acc.get("acct") or "")
            if not sid or not aid or aid == self.my_id:
                return
            if sid in replied_status_ids or sid in seen_sids:
                return
            if aid in recent_author_ids or aid in seen_authors:
                return
            if bool(st.get("sensitive")) or bool(acc.get("locked")) or bool(acc.get("bot")):
                return

            created_at = str(st.get("created_at") or "")
            age_d = _parse_iso_age_days(created_at, now_utc)
            if age_d is None or age_d < 0 or age_d > MAX_POST_AGE_DAYS:
                return

            txt = strip_html_tags(str(st.get("content") or ""))
            disp_name = strip_html_tags(str(acc.get("display_name") or acct))
            bio = strip_html_tags(str(acc.get("note") or ""))
            card = cast(Dict[str, Any], st.get("card") or {})
            c_title = strip_html_tags(str(card.get("title") or ""))
            c_desc = strip_html_tags(str(card.get("description") or ""))
            c_img = str(card.get("image") or "").strip()
            c_url = str(card.get("url") or "").strip()

            cls = classify_post_tier_and_reply_lang(
                text_blob=f"{disp_name} {bio} {txt} {c_title} {c_desc}",
                acct=acct,
                lang_hint=str(st.get("language") or ""),
                default_tier=default_tier,
            )
            if cls is None:
                return

            tier_val, r_lang = cls
            img_urls: List[str] = []
            vid_urls: List[str] = []
            vid_thumbs: List[str] = []
            for att in cast(List[Any], st.get("media_attachments") or []):
                if not isinstance(att, dict):
                    continue
                m_type = str(att.get("type") or "")
                u_main = str(att.get("url") or "").strip()
                u_prev = str(att.get("preview_url") or "").strip()
                if m_type == "image" and (u_prev or u_main):
                    img_urls.append(u_prev or u_main)
                elif m_type in ("video", "gifv"):
                    if u_main:
                        vid_urls.append(u_main)
                    if u_prev:
                        vid_thumbs.append(u_prev)

            seen_sids.add(sid)
            seen_authors.add(aid)
            by_tier[tier_val].append(
                {
                    "status_id": sid,
                    "author_id": aid,
                    "author_acct": acct,
                    "display_name": disp_name[:48],
                    "bio": bio[:180],
                    "gender": detect_author_gender(acct, disp_name, bio, txt),
                    "tier": tier_val,
                    "reply_lang": r_lang,
                    "source_origin": "LIVE_SEARCH",
                    "age_days": round(age_d, 2),
                    "text": txt[:500],
                    "post_url": str(st.get("url") or st.get("uri") or ""),
                    "image_urls": img_urls[:2],
                    "video_urls": vid_urls[:1],
                    "video_thumbs": vid_thumbs[:2],
                    "card_title": c_title[:160],
                    "card_description": c_desc[:260],
                    "card_image": c_img,
                    "card_url": c_url,
                    "ocr_summary": "",
                }
            )

        for kw, tier_hint in keyword_plan:
            if sum(len(v) for v in by_tier.values()) >= target_pool_size:
                break
            code_s, data_s = self._get_json("/api/v2/search", params={"q": kw, "type": "statuses", "limit": 25})
            if code_s == 200 and isinstance(data_s, dict):
                for st in cast(List[Dict[str, Any]], data_s.get("statuses") or []):
                    _ingest_status(st, tier_hint)

            tag_slug = re.sub(r"[^A-Za-z0-9]", "", kw)
            if len(tag_slug) >= 2:
                code_t, data_t = self._get_json(f"/api/v1/timelines/tag/{quote(tag_slug)}", params={"limit": 25})
                if code_t == 200 and isinstance(data_t, list):
                    for st in cast(List[Dict[str, Any]], data_t):
                        _ingest_status(st, tier_hint)
            time.sleep(0.12)

        # Sapuan khusus garis masa hashtag spesifik Malaysia & Melayu sahaja
        my_hashtags_sweep = [
            "Malaysia", "KualaLumpur", "Selangor", "PulauPinang", "Penang", "JohorBahru",
            "Sarawak", "Kuching", "KotaKinabalu", "GunungKinabalu", "SabahSarawak",
            "Kelantan", "Terengganu", "Melaka", "IpohPerak", "NegeriPerak",
            "Putrajaya", "Cyberjaya", "Melayu", "BahasaMelayu",
            "NasiLemak", "TehTarik", "RotiCanai", "Mamak", "KopiLokal", "Kopitiam",
            "LepakSantai", "MakanSedap", "JalanJalanCariMakan",
            "PS2Malaysia", "RetroMalaysia", "PeroduaMyvi", "Myvi",
            "ProtonSaga", "ProtonWira", "ProtonX50", "ProtonEmas",
            "KucingOyen", "AnakBulus", "RakitPC", "GajetMY", "KomunitiMY",
        ]
        random.shuffle(my_hashtags_sweep)
        for h_tag in my_hashtags_sweep[:24]:
            if len(by_tier["TIER_1_MELAYU"]) + len(by_tier["TIER_2_MALAYSIA"]) >= target_pool_size:
                break
            t_default = "TIER_1_MELAYU" if h_tag.lower() in {
                "melayu", "bahasamelayu", "nasilemak", "tehtarik", "roticanai", "mamak",
                "kopilokal", "kopitiam", "lepaksantai", "makansedap", "kucingoyen", "anakbulus", "rakitpc"
            } else "TIER_2_MALAYSIA"
            code_ht, data_ht = self._get_json(f"/api/v1/timelines/tag/{quote(h_tag)}", params={"limit": 30})
            if code_ht == 200 and isinstance(data_ht, list):
                for st in cast(List[Dict[str, Any]], data_ht):
                    _ingest_status(st, t_default)
            time.sleep(0.09)

        # Tambah dari Home Timeline (komuniti yang telah di-follow oleh M22)
        code_h, data_h = self._get_json("/api/v1/timelines/home", params={"limit": 40})
        if code_h == 200 and isinstance(data_h, list):
            for st in cast(List[Dict[str, Any]], data_h):
                _ingest_status(st, "TIER_4_INTERNATIONAL")

        # Susun mengikut keutamaan BM dahulu pada setiap tier, kemudian 1 -> 2 -> 3 -> 4
        ordered: List[Dict[str, Any]] = []
        for t_key in TIER_ORDER:
            items_t = by_tier[t_key]
            items_t.sort(
                key=lambda x: (
                    0 if str(x.get("reply_lang") or "") == "BM" else 1,
                    float(x.get("age_days") or 7.0),
                )
            )
            ordered.extend(items_t)
        return ordered

    def post_reply_status(self, *, status_id: str, reply_text: str, reply_lang: str) -> Dict[str, str]:
        payload = {
            "status": reply_text[:MASTODON_SAFE_MAX_CHARS],
            "in_reply_to_id": str(status_id),
            "language": "en" if reply_lang == "EN" else "ms",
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
        data = cast(Dict[str, Any], resp.json())
        return {
            "id": str(data.get("id") or ""),
            "url": str(data.get("url") or ""),
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`M24`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="M24: Enjin Sembang Balas Komuniti Mastodon (20 Balas/Run + Auto-Like Owner Reply + M07 OCR + Fallback DB M22)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Mastodon.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per run (lalai: 20).")
    parser.add_argument("--delay", type=float, default=8.0, help="Jeda purata (saat) antara setiap balasan (lalai: 8.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(MAX_CLI_REPLY_LIMIT, int(args.limit)))
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m24_mastodon_reply_lock", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M24 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return 0

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        date_only_ctx = build_malaysia_date_only_context(now_myt)

        topics_pool = load_m24_topics_txt()
        prompts_bundle = load_m24_prompts_txt()
        store = MastodonCommunityReplyStore(REPLIES_DB_PATH)

        replied_status_ids = store.get_replied_status_ids()
        recent_author_ids = store.get_recently_replied_author_ids(AUTHOR_COOLDOWN_DAYS)
        last_mood_id = store.get_last_mood_id()

        client = MastodonCommunityReplyClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        client.verify_account()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: SEMBANG BALAS KOMUNITI MASTODON (M24 + M07 OCR)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {client.my_acct} | Sasaran: {target_replies} Balasan Ceria\n"
                f"Keutamaan: 1. Melayu -> 2. Malaysia -> 3. Indonesia -> 4. Antarabangsa | Fallback DB M22 (?mode=ro)[/dim]",
                border_style="cyan",
            )
        )

        # FASA 0: Semak balasan pemilik pos terdahulu -> Like sahaja (tiada balasan berulang)
        owner_replies_liked = client.like_owner_replies_only(store=store, dry_run=args.dry_run)

        # FASA 1: Penjanaan Kata Kunci Dinamik Stateless (`n_ctx=8192`, `5000` token thinking, `llm.reset()`)
        llm_kw = load_qwen_llm()
        try:
            keyword_plan = generate_dynamic_keywords_stateless(
                llm=llm_kw,
                store=store,
                topics_pool=topics_pool,
                prompts_bundle=prompts_bundle,
                date_only_ctx=date_only_ctx,
                now_iso=now_myt.isoformat(),
            )
        finally:
            try:
                if hasattr(llm_kw, "close"):
                    llm_kw.close()
            except Exception:
                pass
            del llm_kw
            gc.collect()

        # Pelbagaikan kata kunci carian spesifik Malaysia merentasi 12+ kategori (tiada kata tunggal kabur)
        broad_category_pool: List[Tuple[str, str]] = [
            # 1. Makanan & Kopi Malaysia (BM)
            ("nasi lemak", "TIER_1_MELAYU"), ("roti canai", "TIER_1_MELAYU"), ("teh tarik", "TIER_1_MELAYU"),
            ("kopi ais", "TIER_1_MELAYU"), ("kedai mamak", "TIER_1_MELAYU"), ("nasi kandar", "TIER_1_MELAYU"),
            ("kopitiam", "TIER_1_MELAYU"), ("sarapan pagi", "TIER_1_MELAYU"), ("makan malam", "TIER_1_MELAYU"),
            ("pisang goreng", "TIER_1_MELAYU"), ("keropok lekor", "TIER_1_MELAYU"), ("air batu campur", "TIER_1_MELAYU"),
            ("nasi kerabu", "TIER_1_MELAYU"), ("mee goreng mamak", "TIER_1_MELAYU"),
            # 2. Automotif Spesifik Malaysia (Proton & Perodua)
            ("proton wira", "TIER_2_MALAYSIA"), ("proton saga", "TIER_2_MALAYSIA"),
            ("proton perdana", "TIER_2_MALAYSIA"), ("proton emas", "TIER_2_MALAYSIA"),
            ("proton x50", "TIER_2_MALAYSIA"), ("proton persona", "TIER_2_MALAYSIA"),
            ("perodua myvi", "TIER_2_MALAYSIA"), ("perodua bezza", "TIER_2_MALAYSIA"), ("perodua axia", "TIER_2_MALAYSIA"),
            # 3. Negeri & Lokasi Spesifik Malaysia (termasuk Sabah & Sarawak)
            ("kota kinabalu sabah", "TIER_2_MALAYSIA"), ("gunung kinabalu sabah", "TIER_2_MALAYSIA"),
            ("sabah sarawak", "TIER_2_MALAYSIA"), ("kundasang sabah", "TIER_2_MALAYSIA"),
            ("kuching sarawak", "TIER_2_MALAYSIA"), ("kuala lumpur", "TIER_2_MALAYSIA"),
            ("lembah klang", "TIER_2_MALAYSIA"), ("shah alam selangor", "TIER_2_MALAYSIA"),
            ("pulau pinang", "TIER_2_MALAYSIA"), ("georgetown penang", "TIER_2_MALAYSIA"),
            ("johor bahru", "TIER_2_MALAYSIA"), ("ipoh perak", "TIER_2_MALAYSIA"),
            ("negeri perak", "TIER_2_MALAYSIA"), ("kota bharu kelantan", "TIER_2_MALAYSIA"),
            ("kuala terengganu", "TIER_2_MALAYSIA"), ("bandar melaka", "TIER_2_MALAYSIA"),
            ("kuantan pahang", "TIER_2_MALAYSIA"), ("alor setar kedah", "TIER_2_MALAYSIA"),
            ("putrajaya", "TIER_2_MALAYSIA"), ("cyberjaya", "TIER_2_MALAYSIA"),
            # 4. Teknologi, PC, AI & Gajet Malaysia (BM)
            ("rakit pc", "TIER_1_MELAYU"), ("komputer riba", "TIER_1_MELAYU"), ("gajet malaysia", "TIER_1_MELAYU"),
            ("telefon pintar", "TIER_1_MELAYU"), ("meja kerja", "TIER_1_MELAYU"),
            ("komuniti linux", "TIER_1_MELAYU"), ("perisian terbuka", "TIER_1_MELAYU"),
            # 5. Gaming & Retro Malaysia (BM/MY)
            ("main game", "TIER_1_MELAYU"), ("layan game", "TIER_1_MELAYU"), ("konsol retro", "TIER_1_MELAYU"),
            ("ps2 malaysia", "TIER_2_MALAYSIA"), ("retro malaysia", "TIER_2_MALAYSIA"), ("handheld gaming", "TIER_2_MALAYSIA"),
            # 6. Sembang Harian, Peniaga Kecil & Gaya Hidup Malaysia (BM)
            ("korang", "TIER_1_MELAYU"), ("lepak santai", "TIER_1_MELAYU"), ("balik kerja", "TIER_1_MELAYU"),
            ("hujung minggu", "TIER_1_MELAYU"), ("hujan lebat", "TIER_1_MELAYU"), ("zaman sekolah", "TIER_1_MELAYU"),
            ("shopee malaysia", "TIER_1_MELAYU"), ("lazada malaysia", "TIER_1_MELAYU"), ("parcel shopee", "TIER_1_MELAYU"),
            ("kedai bundle", "TIER_1_MELAYU"), ("preloved malaysia", "TIER_1_MELAYU"), ("peniaga kecil", "TIER_1_MELAYU"),
            # 7. Sukan, Kucing, Hiburan & Ilmu (BM)
            ("badminton malaysia", "TIER_1_MELAYU"), ("harimau malaya", "TIER_2_MALAYSIA"), ("liga super malaysia", "TIER_2_MALAYSIA"),
            ("kucing oyen", "TIER_1_MELAYU"), ("anak bulus", "TIER_1_MELAYU"), ("berkebun rumah", "TIER_1_MELAYU"),
            ("filem melayu", "TIER_1_MELAYU"), ("lagu melayu", "TIER_1_MELAYU"), ("cadangan buku", "TIER_1_MELAYU"),
            ("fakta sains", "TIER_1_MELAYU"), ("sejarah malaysia", "TIER_1_MELAYU"), ("penerokaan angkasa", "TIER_1_MELAYU"),
            # 8. Nusantara & Antarabangsa (ID / EN)
            ("retro gaming indonesia", "TIER_3_INDONESIA"), ("ps2 indonesia", "TIER_3_INDONESIA"),
            ("playstation 2", "TIER_4_INTERNATIONAL"), ("retrogaming", "TIER_4_INTERNATIONAL"),
            ("crt gaming", "TIER_4_INTERNATIONAL"), ("localllama", "TIER_4_INTERNATIONAL"),
            ("space exploration", "TIER_4_INTERNATIONAL"), ("desk setup", "TIER_4_INTERNATIONAL"),
        ]
        random.shuffle(broad_category_pool)
        anchor_seeds = broad_category_pool[:32]
        seen_kw_set = {k for k, _ in keyword_plan}
        for ak, at in anchor_seeds:
            if ak not in seen_kw_set:
                keyword_plan.append((ak, at))
                seen_kw_set.add(ak)

        console.print(
            Panel(
                f"[bold yellow]Kata Kunci Carian M24 ({len(keyword_plan)}):[/bold yellow]\n"
                f"[white]{', '.join(f'{k} [{TIER_LABELS[t]}]' for k, t in keyword_plan)}[/white]",
                border_style="yellow",
            )
        )

        # FASA 2: Carian Kolam Pos Ceria + Feedback Fallback ke DB M22 (`?mode=ro`)
        with console.status("[bold cyan]Fasa 2: Mengimbas pos ceria Mastodon mengikut 4 peringkat keutamaan...[/bold cyan]"):
            pool_candidates = client.search_cheerful_posts_pool(
                keyword_plan=keyword_plan,
                replied_status_ids=replied_status_ids,
                recent_author_ids=recent_author_ids,
                target_pool_size=max(50, target_replies * 3),
            )

        m22_fallback_added = 0
        if len(pool_candidates) < target_replies + 6:
            console.print(
                f"[cyan]🔄 Kolam carian ({len(pool_candidates)}) belum mencukupi — membaca rekod pos di-like daripada DB M22 (?mode=ro)...[/cyan]"
            )
            m22_rows = store.fetch_m22_liked_posts_fallback_readonly(
                replied_status_ids=replied_status_ids,
                recent_author_ids=recent_author_ids,
                limit=(target_replies + 10) - len(pool_candidates),
            )
            seen_pool_sids = {str(c["status_id"]) for c in pool_candidates}
            seen_pool_aids = {str(c["author_id"]) for c in pool_candidates}
            for item_fb in m22_rows:
                if str(item_fb["status_id"]) not in seen_pool_sids and str(item_fb["author_id"]) not in seen_pool_aids:
                    pool_candidates.append(item_fb)
                    seen_pool_sids.add(str(item_fb["status_id"]))
                    seen_pool_aids.add(str(item_fb["author_id"]))
                    m22_fallback_added += 1

        pool_candidates.sort(
            key=lambda x: (
                0 if str(x.get("reply_lang") or "") == "BM" else 1,
                TIER_ORDER.index(str(x.get("tier") or "TIER_4_INTERNATIONAL")),
                float(x.get("age_days") or 7.0),
            )
        )

        # FASA 3: OCR M07 (`384px`, `2500` token, `1` gambar/proses, max `2` per pos) + Unload VLM
        safe_candidates, ocr_calls, dropped_visual = run_m07_ocr_for_candidates(
            candidates=pool_candidates,
            max_scan=target_replies + 6,
        )

        # FASA 4: Penjanaan Balasan Neutral 4 Mood (`n_ctx=8192`, `5000` token thinking, `llm.reset()`)
        llm_rep = load_qwen_llm()
        sent_rows: List[Dict[str, str]] = []
        session_authors: Set[str] = set()
        recent_openers: List[str] = []
        mood_cursor = 0
        if last_mood_id:
            for i, m in enumerate(M24_4_MOOD_PRESETS):
                if m["mood_id"] == last_mood_id:
                    mood_cursor = (i + 1) % len(M24_4_MOOD_PRESETS)
                    break

        try:
            for item in safe_candidates:
                if len(sent_rows) >= target_replies:
                    break
                sid = str(item["status_id"])
                aid = str(item["author_id"])
                acct = str(item["author_acct"])
                if sid in replied_status_ids or aid in recent_author_ids or aid in session_authors:
                    continue

                chosen_mood = M24_4_MOOD_PRESETS[mood_cursor % len(M24_4_MOOD_PRESETS)]
                mood_cursor += 1

                reply_txt, used_pronoun = generate_community_reply_stateless(
                    llm=llm_rep,
                    mood=chosen_mood,
                    post_item=item,
                    prompts_bundle=prompts_bundle,
                    date_only_ctx=date_only_ctx,
                    recent_openers=recent_openers,
                )
                if not reply_txt:
                    continue
                op_key = _extract_opening_prefix(reply_txt, 2)
                if op_key:
                    recent_openers.append(op_key)

                pub_res = {"id": "DRY_RUN", "url": "DRY_RUN"}
                if not args.dry_run:
                    try:
                        pub_res = client.post_reply_status(
                            status_id=sid,
                            reply_text=reply_txt,
                            reply_lang=str(item.get("reply_lang") or "BM"),
                        )
                    except Exception as exc:
                        console.print(f"  [yellow]⚠️ Gagal balas @{acct}: {exc}[/yellow]")
                        if "429" in str(exc):
                            break
                        continue

                    store.save_reply(
                        status_id=sid,
                        author_id=aid,
                        author_acct=acct,
                        tier=str(item["tier"]),
                        reply_lang=str(item["reply_lang"]),
                        mood_id=str(chosen_mood["mood_id"]),
                        reply_text=reply_txt,
                        reply_status_id=pub_res["id"],
                        replied_epoch=now_epoch,
                        replied_at_iso=now_myt.isoformat(),
                    )

                replied_status_ids.add(sid)
                recent_author_ids.add(aid)
                session_authors.add(aid)

                sent_rows.append(
                    {
                        "no": str(len(sent_rows) + 1),
                        "acct": f"@{acct}",
                        "tier": TIER_LABELS.get(str(item["tier"]), str(item["tier"])),
                        "lang": str(item["reply_lang"]),
                        "origin": str(item.get("source_origin") or "LIVE_SEARCH"),
                        "mood": str(chosen_mood["mood_id"]),
                        "reply_text": reply_txt,
                        "reply_url": pub_res["url"],
                    }
                )
                console.print(
                    f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{acct} "
                    f"[{TIER_LABELS.get(str(item['tier']), '')} | {item['reply_lang']} | {chosen_mood['mood_id']}]:[/green] {reply_txt}"
                )

                if not args.dry_run and len(sent_rows) < target_replies:
                    time.sleep(max(3.0, args.delay + random.uniform(-1.5, 2.5)))
        finally:
            try:
                if hasattr(llm_rep, "close"):
                    llm_rep.close()
            except Exception:
                pass
            del llm_rep
            gc.collect()

        tbl = Table(
            title=f"Ringkasan Balasan Komuniti Mastodon M24 ({len(sent_rows)}/{target_replies})",
            box=box.ROUNDED,
            header_style="bold yellow",
        )
        tbl.add_column("#", style="dim", width=3)
        tbl.add_column("Akaun", style="cyan")
        tbl.add_column("Keutamaan", style="yellow")
        tbl.add_column("Bahasa", style="blue")
        tbl.add_column("Sumber", style="magenta")
        tbl.add_column("Teks Balasan", style="white")
        for r in sent_rows:
            tbl.add_row(r["no"], r["acct"], r["tier"], r["lang"], r["origin"], r["reply_text"])
        console.print(tbl)

        report = {
            "status": "DRY_RUN" if args.dry_run else "COMPLETED",
            "run_at_iso": now_myt.isoformat(),
            "run_env": run_env,
            "owner_replies_liked": owner_replies_liked,
            "m22_fallback_used": m22_fallback_added,
            "ocr_vlm_calls": ocr_calls,
            "dropped_sensitive_visual": dropped_visual,
            "target_replies": target_replies,
            "sent_count": len(sent_rows),
            "db_path": str(REPLIES_DB_PATH),
            "items": sent_rows,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON M24 disimpan di: {LAST_REPORT_JSON}[/dim]")
        return 0
    finally:
        if lock_token:
            ps2art_redis.release_lock("m24_mastodon_reply_lock", lock_token)


if __name__ == "__main__":
    sys.exit(main())
