#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN BALASAN PINTAR POS SENDIRI MASTODON (M25)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M25_mastodon_own_post_smart_reply.py
#
# FUNGSI UTAMA:
# 1. Imbasan Komen Pelawat pada Pos Sendiri Sahaja (`@ps2retro@mastodon.social`):
#    - Menyemak hantaran induk terkini akaun sendiri + notifikasi balasan, dan
#      mengesahkan akar perbualan (`ancestors[0]`) adalah milik akaun sendiri.
#    - Maksimum 8 balasan teks per larian (`--limit 8`).
# 2. Komen Berulang -> Favourite Sahaja (`POST /api/v1/statuses/:id/favourite`):
#    - Jika pelawat menghantar balasan berulang atau ucapan penutup ringkas pada
#      thread yang sudah dibalas sebelum ini, M25 hanya menekan Like/Favourite
#      tanpa membalas berkali-kali.
# 3. Suapan Penuh Tanpa Pemotongan + OCR M07 (`384px`):
#    - Membaca keseluruhan teks komen pelawat dan pos asal tanpa potongan.
#    - Jika pelawat melampirkan gambar atau pautan, menganalisis melalui OCR
#      `M07` (`384px`, `no_thinking`, `1` gambar per `llm.reset()`).
# 4. Penyesuaian Bahasa & Pengetahuan PS2 + Pautan Shopee Bersyarat:
#    - Bahasa Melayu / slanga Melayu / Indonesia / Brunei / Sabah / Sarawak -> BM.
#    - Bahasa Inggeris dan bahasa asing lain -> English (`EN`).
#    - Membaca `data/ps2_skraper_catalog.db?mode=ro` untuk fakta tajuk game.
#    - Jika pelawat bertanya spesifik tentang CARA BERMAIN game PS2 lama
#      (laser rosak, USB/HDD, Matrix vs FMCB/OpenTuna), menjawab berpandukan
#      `m25_ps2_knowledge_faq.txt` + menyertakan 1 pautan produk Shopee daripada
#      `data/ps2_shopee_products.db?mode=ro`. Jika hanya bercerita tentang game,
#      TIADA pautan produk disertakan.
# 5. Inferens Model 4B Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`):
#    - 4 Mood Penalaan Stabil (`temp=0.30-0.52`), anti-ulangan merentasi 5-7 pos
#      terakhir, dan penyimpanan eksklusif ke `data/ps2_mastodon_own_post_replies.db`.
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
import html
import importlib.util
import json
import random
import re
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import urlparse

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
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
PROMPTS_DIR = CURRENT_DIR / "prompts"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"
OCR_WORK_DIR = TEMP_DIR / "m25_m07_ocr_run"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR, THREADS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_env_fallback() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw_line.strip()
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

try:
    t03: Any = _load_module("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
except Exception:
    t03 = None

ps2art_redis: Any = getattr(f03, "ps2art_redis")
mastodon_vision_ocr: Any = getattr(m07_mod, "mastodon_vision_ocr")

# ==============================================================================
# KONFIGURASI LALUAN & PENALAAN M25
# ==============================================================================
MYT = timezone(timedelta(hours=8))

PROMPT_BM_PATH = PROMPTS_DIR / "m25_smart_reply_system_bm.txt"
PROMPT_EN_PATH = PROMPTS_DIR / "m25_smart_reply_system_en.txt"
WELCOME_ANGLES_PATH = PROMPTS_DIR / "m25_welcome_and_angles.txt"
PS2_KNOWLEDGE_FAQ_PATH = PROMPTS_DIR / "m25_ps2_knowledge_faq.txt"

# Pangkalan Data Eksklusif M25 (Baca & Tulis)
OWN_POST_REPLIES_DB_PATH = DATA_DIR / "ps2_mastodon_own_post_replies.db"
# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
CATALOG_DB_RO_PATH = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_DB_RO_PATH = DATA_DIR / "ps2_shopee_products.db"

LAST_REPORT_JSON = TEMP_DIR / "m25_last_own_post_reply_report.json"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

DEFAULT_REPLY_LIMIT: int = 8
MAX_CLI_REPLY_LIMIT: int = 20
MAX_COMMENT_AGE_DAYS: float = 21.0
MAX_REPLIES_PER_VISITOR_24H: int = 2
RECENT_POSTS_UNIQUENESS_WINDOW: int = 7

M25_N_CTX: int = 8192
M25_THINKING_MAX_TOKENS: int = 5000
OCR_MAX_DIM: int = 384
OCR_MAX_IMAGES_PER_COMMENT: int = 2

REPLY_MIN_CHARS: int = 100
REPLY_MAX_CHARS: int = 360
MASTODON_HARD_CHAR_LIMIT: int = 500
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

MALAY_MONTHS_MAP: Dict[int, str] = {
    1: "Januari", 2: "Februari", 3: "Mac", 4: "April",
    5: "Mei", 6: "Jun", 7: "Julai", 8: "Ogos",
    9: "September", 10: "Oktober", 11: "November", 12: "Disember",
}

MALAY_DAYS_MAP: Dict[int, str] = {
    0: "Isnin", 1: "Selasa", 2: "Rabu", 3: "Khamis",
    4: "Jumaat", 5: "Sabtu", 6: "Ahad",
}

# 4 Mood Penalaan Stabil untuk Text-Only (temp=0.30 hingga 0.52)
M25_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_TUAN_RUMAH_BERFAKTA",
        "label": "Mood 1 :: Tuan Rumah Ramah & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Sambut pelawat dengan penuh hormat, ucap terima kasih kerana sudi singgah di page Mastodon "
            "PS2 Retro Nostalgia, dan berikan jawapan atau fakta PS2 yang tepat dan jelas."
        ),
    },
    {
        "mood_id": "M2_ALU_ALUAN_MESRA",
        "label": "Mood 2 :: Alu-aluan Mesra & Komuniti",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya tuan rumah 35 tahun yang ceria dan rendah diri menyambut rakan komuniti di ruang komen, "
            "menghargai pandangan mereka, dan menyokong perbualan secara semula jadi."
        ),
    },
    {
        "mood_id": "M3_SANTUN_MENGHARGAI",
        "label": "Mood 3 :: Santun, Lembut & Menghargai",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Nada yang sopan, lembut, dan menghargai kesudian pelawat berkongsi cerita atau bertanya—"
            "sentiasa membantu tanpa menghakimi."
        ),
    },
    {
        "mood_id": "M4_WAWASAN_RETRO_BERNAS",
        "label": "Mood 4 :: Wawasan Matang & Pakar PS2",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya lelaki Malaysia 35 tahun yang berpengetahuan luas dalam dunia permainan retro khususnya PS2, "
            "menghargai kehadiran pelawat, dan berkongsi tip atau wawasan bernas."
        ),
    },
]

# ==============================================================================
# 1. PENGESAN BAHASA RUMPUN MELAYU ASIA TENGGARA, JANTINA & NIAT SOALAN PS2
# ==============================================================================
SEA_MALAY_DIALECT_WORDS: Tuple[str, ...] = (
    # Bahasa Melayu Malaysia (Standard & Slanga)
    "aku", "kau", "saya", "awak", "korang", "kita", "kami", "geng", "abang",
    "akak", "kak", "adik", "ini", "itu", "sini", "situ", "sana", "yang", "yg",
    "dan", "atau", "tapi", "tp", "sebab", "sbb", "kerana", "kalau", "klu",
    "bila", "masa", "waktu", "untuk", "utk", "dengan", "dgn", "pada", "kepada",
    "dari", "dalam", "dlm", "atas", "bawah", "dekat", "kat", "macam", "mcm",
    "seperti", "tentang", "pasal", "tak", "tidak", "takde", "tiada", "jangan",
    "belum", "sudah", "dah", "tengah", "akan", "nak", "mahu", "boleh", "blh",
    "dapat", "kena", "mesti", "perlu", "pernah", "selalu", "ada", "jadi",
    "buat", "bagi", "ambik", "pergi", "balik", "sampai", "main", "layan",
    "sembang", "lepak", "makan", "minum", "kerja", "keje", "cuti", "rehat",
    "pagi", "petang", "malam", "hari", "rumah", "kedai", "kereta", "motor",
    "duit", "harga", "murah", "mahal", "bagus", "baik", "cantik", "sedap",
    "syok", "padu", "penat", "lapar", "ngantuk", "hujan", "panas", "senang",
    "susah", "memang", "mmg", "sangat", "sgt", "paling", "jugak", "juga",
    "pun", "pulak", "weh", "wei", "alhamdulillah", "terima", "kasih", "min",
    "mantap", "paduu", "teringat", "zaman", "dulu", "tajuk", "apa",
    "mana", "kenapa", "macammana", "camne", "berbaloi", "rekomen", "cadang",
    "otai", "idola", "terbaik", "setuju", "betul", "cun", "assalamualaikum", "salam",
    "pendrive", "rosak", "cucuk", "kanta", "calar", "rekomen", "beli",
    # Bahasa Indonesia
    "banget", "nggak", "gak", "udah", "keren", "seru", "gue", "gw", "lo", "lu",
    "nih", "sih", "deh", "dong", "bikin", "cobain", "jaman", "mainin", "kangen",
    "inget", "ingat", "kayak", "gimana", "kok", "lagi", "aja", "doang", "beneran",
    "asik", "asyik", "mantul", "gokil", "cakep", "suka", "makasih", "halo",
    "bang", "mas", "mbak", "gan", "temen", "teman", "bareng", "pake", "pakai",
    "bgt", "bisa", "sama", "sore", "siang",
    # Bahasa Brunei, Sabah & Sarawak
    "awu", "inda", "nda", "bisai", "banar", "bana", "karang", "bah", "tah",
    "kan", "nyaman", "siuk", "biskita", "gia", "ngam", "sia", "dorang",
    "durang", "bha", "bulih", "indak", "ndak", "sik", "kamek", "kitak",
    "polah", "kelakar", "kacak", "lawa", "mok", "maok", "tok", "kmk", "ktk",
)

_RE_SEA_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in SEA_MALAY_DIALECT_WORDS) + r")\b", re.IGNORECASE)
_RE_ENGLISH_FUNCTION_WORDS = re.compile(
    r"\b(?:the|and|with|for|from|this|that|these|those|have|has|had|was|were|are|you|your|their|our|just|like|what|when|where|how|why|into|about|which|love|great|awesome|cool|nice|thanks|thank|hello|hey|played|playing|game|games|favorite|favourite|best)\b",
    re.IGNORECASE,
)
_RE_NON_LATIN_SCRIPTS = re.compile(
    r"[\u0400-\u04FF\u0600-\u06FF\u0900-\u097F\u0E00-\u0E7F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]"
)

# Pengesan soalan spesifik tentang CARA BERMAIN game PS2 lama / setup USB / Matrix / FMCB / OpenTuna
_RE_PS2_HOWTO_PLAY_QUESTION = re.compile(
    r"(?:"
    r"(?:macam\s*mana|camne|bagaimana|how\s+to|can\s+i|boleh\s+ke|cara).{0,35}(?:main|play|guna|use|install|pasang|run|boot).{0,35}(?:ps2|playstation\s*2|usb|pendrive|hdd|hardisk|opl|fmcb|opentuna|fortuna|matrix|disc|cd|laser|lens)|"
    r"(?:laser|lens|kanta|disc|cd).{0,30}(?:rosak|broken|tak\s+baca|cannot\s+read|tak\s+jalan|sangkut).{0,35}(?:ps2|main|play|usb|pendrive|hdd)?|"
    r"(?:ps2|playstation\s*2).{0,35}(?:usb|pendrive|hdd|hardisk|opl|fmcb|opentuna|fortuna|matrix|mod\s*card|memory\s*card|plug\s*(?:and|&)\s*play)|"
    r"(?:kat\s*mana|mana\s+nak|where\s+to|link).{0,30}(?:beli|buy|order|dapatkan|cari).{0,30}(?:ps2|pendrive|hdd|game|fmcb|opentuna|matrix)"
    r")",
    re.IGNORECASE,
)

# Pengesan ucapan penutup ringkas (hanya tekan Like/Favourite, tak perlu balas teks lagi)
_RE_SHORT_CLOSING_ACK = re.compile(
    r"^(?:tq|thanks|thank\s+you|terima\s+kasih|makasih|noted|ok|okay|baik|mantap|padu|steady|sip|terbaik|nice|awesome|cool|got\s+it|understood)[!.,\s]*$",
    re.IGNORECASE,
)

_RE_SYCOPHANTIC_OPENERS = re.compile(
    r"^(?:"
    r"salam\s+sejahtera(?:[,!.\s]+(?:semua|kepada\s+semua(?:\s+ahli\s+komuniti)?|rakan[\-\s]*rakan)?)?[,!.\s]*|"
    r"(?:min|saya|admin|cikgu|teh|tuh|nah)\s*,\s*|"
    r"sungguh\s+menarik\s+melihat\s+"
    r")",
    re.IGNORECASE,
)

_RE_JUDGMENT_OR_COMMAND_OUTPUT = re.compile(
    r"\b(?:"
    r"senget|bodoh|gila\s+betul|sila\s+baca|jangan\s+(?:lupa\s+)?(?:letak|guna|buat)|"
    r"terlalu\s+provokatif|tidak\s+sesuai\s+untuk\s+dibincang"
    r")\b",
    re.IGNORECASE,
)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)

MALE_INDICATORS: Tuple[str, ...] = (
    "muhammad", "mohd", "muhd", "ahmad", "amir", "amirul", "hafiz", "hafizul",
    "syafiq", "azlan", "faiz", "faizal", "haziq", "irfan", "rizal", "zulkifli",
    "hakim", "danial", "aiman", "farhan", "iqbal", "khairul", "nizam", "azhar",
    "firdaus", "izzat", "luqman", "naim", "syahir", "taufiq", "haris", "harith",
    "abang", "abg", "bro", "brader", "brother", "ayah", "papa", "suami", "encik", "he/him",
)

FEMALE_INDICATORS: Tuple[str, ...] = (
    "nur", "nurul", "siti", "aisyah", "farah", "nabilah", "aina", "syahirah",
    "intan", "puteri", "putri", "alia", "alya", "amira", "amirah", "balqis",
    "dayana", "fatimah", "hanis", "hidayah", "izzati", "nadia", "najwa", "natasha",
    "sarah", "sofia", "suraya", "syafiqah", "yasmin", "zulaikha", "zahra",
    "akak", "kak", "sis", "sister", "ummi", "umi", "mama", "ibu", "puan", "isteri", "she/her",
)

_RE_MALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALE_INDICATORS) + r")\b", re.IGNORECASE)
_RE_FEMALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in FEMALE_INDICATORS) + r")\b", re.IGNORECASE)


# ==============================================================================
# 2. PEMUAT FAIL `.TXT` (`m25_smart_reply_system_*.txt`, `m25_welcome_and_angles.txt`, `m25_ps2_knowledge_faq.txt`)
# ==============================================================================
def _read_clean_prompt_txt(file_path: Path, fallback_text: str) -> str:
    if not file_path.exists():
        return fallback_text
    lines: List[str] = []
    try:
        for raw in file_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if raw.strip().startswith("#"):
                continue
            lines.append(raw)
        joined = "\n".join(lines).strip()
        return joined if joined else fallback_text
    except Exception:
        return fallback_text


def load_m25_welcome_and_filters(file_path: Path = WELCOME_ANGLES_PATH) -> Tuple[List[str], List[str], re.Pattern[str]]:
    bm_angles: List[str] = []
    en_angles: List[str] = []
    sens_tokens: List[str] = []
    section = ""

    if file_path.exists():
        for raw in file_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[BM_WELCOME_ANGLES]" in up:
                    section = "BM"
                elif "[EN_WELCOME_ANGLES]" in up:
                    section = "EN"
                elif "[SENSITIVE_AND_TOXIC_TOKENS]" in up:
                    section = "SENS"
                continue
            if section == "BM":
                bm_angles.append(s)
            elif section == "EN":
                en_angles.append(s)
            elif section == "SENS":
                sens_tokens.extend([x.strip().lower() for x in s.split(",") if x.strip()])

    if not bm_angles:
        bm_angles = [
            "Alu-alukan kehadiran pelawat ke page Mastodon PS2 Retro Nostalgia dengan mesra, ucap terima kasih kerana sudi singgah, dan jawab persoalan mereka."
        ]
    if not en_angles:
        en_angles = [
            "Warmly welcome the visitor to the PS2 Retro Nostalgia Mastodon page, thank them sincerely for stopping by, and answer their comment thoughtfully."
        ]
    sens_src = list(dict.fromkeys(sens_tokens or ["kemalangan", "meninggal", "politik", "nsfw", "slot", "gacor", "fuck", "shit"]))
    re_sens = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sens_src) + r")\b", re.IGNORECASE)
    return bm_angles, en_angles, re_sens


def load_m25_ps2_knowledge_faq(file_path: Path = PS2_KNOWLEDGE_FAQ_PATH) -> str:
    return _read_clean_prompt_txt(
        file_path,
        "PS2 Matrix guna logo Matrix + setting MASS untuk USB Pendrive/HDD. PS2 Standard guna Mod Card FMCB (Fat SCPH 15xxx-70xxx) atau OpenTuna/Fortuna (Slim SCPH 70xxx-90xxx).",
    )


def build_malaysia_date_context(now_myt: datetime) -> str:
    day_name = MALAY_DAYS_MAP.get(now_myt.weekday(), "")
    month_name = MALAY_MONTHS_MAP.get(now_myt.month, "")
    return f"{day_name}, {now_myt.day} {month_name} {now_myt.year}"


def _clean_html_full(raw_html: str) -> str:
    if not raw_html:
        return ""
    txt = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.IGNORECASE)
    txt = re.sub(r"</p\s*>", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def detect_visitor_gender(acct: str, display_name: str, comment_text: str) -> str:
    name_blob = f"{display_name} {acct.split('@')[0]}".lower()
    full_blob = f"{display_name} {comment_text}".lower()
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


def detect_visitor_reply_language(comment_text: str, root_post_text: str, lang_hint: str = "") -> str:
    """
    - Bahasa Melayu, slanga Melayu, Bahasa Indonesia, Brunei, Sabah & Sarawak -> 'BM'
    - Bahasa Inggeris atau bahasa asing lain -> 'EN'
    """
    clean_c = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+|#\w+", " ", comment_text or "").strip()
    if _RE_NON_LATIN_SCRIPTS.search(clean_c):
        return "EN"

    l_code = (lang_hint or "").lower().strip()
    if l_code in ("ms", "id"):
        return "BM"

    alpha_words = re.findall(r"[a-zA-Z\u00C0-\u024F]{2,}", clean_c)
    sea_malay_c = len({m.group(0).lower() for m in _RE_SEA_MALAY_CORE.finditer(clean_c)})
    en_c = len(_RE_ENGLISH_FUNCTION_WORDS.findall(clean_c))

    if sea_malay_c >= 1 and sea_malay_c >= en_c:
        return "BM"
    if len(alpha_words) >= 1:
        return "EN"

    clean_r = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+|#\w+", " ", root_post_text or "").strip()
    sea_malay_r = len({m.group(0).lower() for m in _RE_SEA_MALAY_CORE.finditer(clean_r)})
    return "BM" if sea_malay_r >= 1 else "EN"


def detect_ps2_howto_question(comment_text: str, root_post_text: str) -> bool:
    """
    Mengesan sama ada pelawat bertanya soalan spesifik tentang CARA BERMAIN
    game PS2 lama / keperluan setup USB / Matrix / FMCB / OpenTuna / beli pakej.
    Jika pelawat hanya bercerita tentang game tanpa bertanya cara bermain/setup,
    memulangkan False supaya tiada pautan produk Shopee disertakan.
    """
    clean_c = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+", " ", comment_text or "").strip()
    if not clean_c:
        return False
    return bool(_RE_PS2_HOWTO_PLAY_QUESTION.search(clean_c))


# ==============================================================================
# 3. AKSES BACA-SAHAJA (`?mode=ro`) KE KATALOG SKRAPER & PRODUK SHOPEE
# ==============================================================================
def _open_readonly_sqlite(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def lookup_catalog_fact_readonly(root_post_text: str, comment_text: str) -> str:
    """Membaca fakta permainan secara READ-ONLY (?mode=ro) daripada data/ps2_skraper_catalog.db."""
    conn = _open_readonly_sqlite(CATALOG_DB_RO_PATH)
    if conn is None:
        return ""
    tokens = [
        w for w in re.findall(r"[A-Za-z0-9]{4,}", f"{root_post_text} {comment_text}")
        if w.lower() not in {"yang", "untuk", "dengan", "dalam", "dari", "this", "that", "with", "have", "game", "games", "ps2retro", "mastodon", "social", "pendrive", "matrix"}
    ]
    if not tokens:
        conn.close()
        return ""
    try:
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        table_names = [str(r[0]) for r in cur if r and r[0]]
        for tbl_name in table_names:
            cols = [str(c[1]) for c in conn.execute(f"PRAGMA table_info({tbl_name})").fetchall()]
            title_col = next((c for c in cols if "title" in c.lower() or "name" in c.lower()), "")
            if not title_col:
                continue
            genre_col = next((c for c in cols if "genre" in c.lower()), "")
            pub_col = next((c for c in cols if "publisher" in c.lower() or "developer" in c.lower()), "")
            year_col = next((c for c in cols if "year" in c.lower() or "date" in c.lower()), "")
            sel_cols = [c for c in (title_col, genre_col, pub_col, year_col) if c]
            for tok in tokens[:6]:
                row = conn.execute(
                    f"SELECT {', '.join(sel_cols)} FROM {tbl_name} WHERE {title_col} LIKE ? LIMIT 1",
                    (f"%{tok}%",),
                ).fetchone()
                if row and row[0]:
                    parts = [f"Tajuk Katalog PS2: {row[0]}"]
                    for c_name, val in zip(sel_cols[1:], row[1:]):
                        if val:
                            parts.append(f"{c_name}: {val}")
                    return " | ".join(parts)
    except Exception:
        return ""
    finally:
        conn.close()
    return ""


def pick_matching_shopee_product_readonly(comment_text: str) -> Optional[Dict[str, str]]:
    """
    Membaca data/ps2_shopee_products.db secara READ-ONLY (?mode=ro) dan memadankan
    produk yang paling tepat dengan pertanyaan teknikal PS2 pelawat.
    """
    conn = _open_readonly_sqlite(SHOPEE_DB_RO_PATH)
    if conn is None:
        return None
    conn.row_factory = sqlite3.Row
    try:
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
        ]
    except Exception:
        rows = []
    finally:
        conn.close()

    if not rows:
        return None

    low = comment_text.lower()
    if "matrix" in low or "modchip" in low:
        target_compat = "MATRIX_ONLY"
    elif any(k in low for k in ("mod card sahaja", "memory card sahaja", "ada pendrive sendiri", "card only")):
        target_compat = "MOD_CARD_ONLY"
    elif any(k in low for k in ("fmcb", "opentuna", "fortuna", "slim", "fat", "scph", "laser", "lens", "rosak", "non-matrix", "non matrix")):
        target_compat = "NON_MATRIX_OPL_SET"
    else:
        target_compat = "NON_MATRIX_OPL_SET"

    matched = [r for r in rows if str(r.get("compatibility") or "") == target_compat] or rows
    chosen = random.choice(matched)
    return {
        "product_code": str(chosen.get("product_code") or ""),
        "product_name": str(chosen.get("product_name") or "Set PS2 Plug & Play"),
        "shopee_url": str(chosen.get("shopee_url") or "").strip(),
    }


# ==============================================================================
# 4. PANGKALAN DATA EKSKLUSIF M25 (`data/ps2_mastodon_own_post_replies.db`)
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


class MastodonOwnPostReplyStore:
    def __init__(self, db_path: Path = OWN_POST_REPLIES_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_own_post_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    comment_id TEXT NOT NULL UNIQUE,
                    root_post_id TEXT NOT NULL,
                    visitor_id TEXT NOT NULL,
                    visitor_acct TEXT NOT NULL,
                    action_type TEXT NOT NULL DEFAULT 'REPLIED',
                    reply_lang TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    opener_prefix TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    reply_text TEXT NOT NULL,
                    reply_status_id TEXT NOT NULL,
                    replied_epoch INTEGER NOT NULL,
                    replied_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m25_visitor_ep ON mastodon_own_post_replies(visitor_id, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m25_root_vis ON mastodon_own_post_replies(root_post_id, visitor_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m25_epoch ON mastodon_own_post_replies(replied_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.commit()
        finally:
            conn.close()
        if self.db_path.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            _clean_wal(self.db_path)
            return

        existing = sorted(DATA_DIR.glob("ps2_mastodon_own_post_replies_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_own_post_replies_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM mastodon_own_post_replies").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM mastodon_own_post_replies ORDER BY replied_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(mastodon_own_post_replies)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO mastodon_own_post_replies ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM mastodon_own_post_replies WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_own_post_replies_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_processed_comment_ids(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT comment_id FROM mastodon_own_post_replies").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_replied_root_visitor_pairs(self) -> Set[Tuple[str, str]]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT root_post_id, visitor_id FROM mastodon_own_post_replies WHERE action_type = 'REPLIED'"
            ).fetchall()
            return {(str(r[0]), str(r[1])) for r in rows if r and r[0] and r[1]}
        finally:
            conn.close()

    def get_visitor_reply_counts_24h(self) -> Dict[str, int]:
        cutoff_ep = int(time.time()) - 86400
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT visitor_id, COUNT(*)
                FROM mastodon_own_post_replies
                WHERE action_type = 'REPLIED' AND replied_epoch >= ?
                GROUP BY visitor_id
                """,
                (cutoff_ep,),
            ).fetchall()
            return {str(r[0]): int(r[1]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_last_mood_id(self) -> str:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT mood_id FROM mastodon_own_post_replies WHERE action_type = 'REPLIED' ORDER BY replied_epoch DESC LIMIT 1"
            ).fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            conn.close()

    def get_recent_replies_across_last_posts(
        self,
        max_posts: int = RECENT_POSTS_UNIQUENESS_WINDOW,
        max_rows: int = 35,
    ) -> List[Dict[str, str]]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            post_rows = conn.execute(
                """
                SELECT root_post_id, MAX(replied_epoch) AS latest_ep
                FROM mastodon_own_post_replies
                WHERE action_type = 'REPLIED'
                GROUP BY root_post_id
                ORDER BY latest_ep DESC
                LIMIT ?
                """,
                (max_posts,),
            ).fetchall()
            recent_roots = [str(r[0]) for r in post_rows if r and r[0]]
            if not recent_roots:
                rows = conn.execute(
                    """
                    SELECT opener_prefix, reply_text, reply_lang
                    FROM mastodon_own_post_replies
                    WHERE action_type = 'REPLIED'
                    ORDER BY replied_epoch DESC
                    LIMIT ?
                    """,
                    (max_rows,),
                ).fetchall()
            else:
                placeholders = ",".join("?" for _ in recent_roots)
                rows = conn.execute(
                    f"""
                    SELECT opener_prefix, reply_text, reply_lang
                    FROM mastodon_own_post_replies
                    WHERE action_type = 'REPLIED' AND root_post_id IN ({placeholders})
                    ORDER BY replied_epoch DESC
                    LIMIT ?
                    """,
                    (*recent_roots, max_rows),
                ).fetchall()
            return [
                {
                    "opener_prefix": str(r[0] or ""),
                    "reply_text": str(r[1] or ""),
                    "reply_lang": str(r[2] or "BM"),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def save_action(
        self,
        *,
        comment_id: str,
        root_post_id: str,
        visitor_id: str,
        visitor_acct: str,
        action_type: str,
        reply_lang: str,
        mood_id: str,
        opener_prefix: str,
        shopee_product_code: str,
        reply_text: str,
        reply_status_id: str,
        replied_epoch: int,
        replied_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO mastodon_own_post_replies (
                    comment_id, root_post_id, visitor_id, visitor_acct,
                    action_type, reply_lang, mood_id, opener_prefix,
                    shopee_product_code, reply_text, reply_status_id,
                    replied_epoch, replied_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    comment_id,
                    root_post_id,
                    visitor_id,
                    visitor_acct,
                    action_type,
                    reply_lang,
                    mood_id,
                    opener_prefix,
                    shopee_product_code,
                    reply_text,
                    reply_status_id,
                    replied_epoch,
                    replied_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            ps2art_redis.mark_dedup_fingerprint(
                f"m25_comment:{comment_id}",
                post_uid=f"m25_{action_type.lower()}",
                ttl_seconds=60 * 86400,
            )
        except Exception:
            pass


# ==============================================================================
# 5. IMBASAN OCR M07 (384PX) UNTUK GAMBAR LAMPIRAN KOMEN PELAWAT
# ==============================================================================
def run_m07_ocr_for_visitor_comments(
    candidates: List[Dict[str, Any]],
    max_to_scan: int,
    re_sensitive: re.Pattern[str],
) -> Tuple[List[Dict[str, Any]], int, int]:
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    safe_list: List[Dict[str, Any]] = []
    vlm_calls = 0
    dropped_unsafe = 0

    setattr(m07_mod, "M07_IMAGE_MAX_DIM", OCR_MAX_DIM)

    try:
        for idx, item in enumerate(candidates, 1):
            img_urls = list(cast(List[str], item.get("image_urls") or []))[:OCR_MAX_IMAGES_PER_COMMENT]
            if not img_urls or len(safe_list) >= max_to_scan:
                safe_list.append(item)
                continue

            post_dir = OCR_WORK_DIR / f"m25_{idx:03d}"
            ocr_out = mastodon_vision_ocr.analyze_images_up_to_2(
                image_sources=img_urls,
                topic_hint=str(item.get("comment_text") or ""),
                temp_work_dir=post_dir,
                auto_unload=False,
            )
            shutil.rmtree(post_dir, ignore_errors=True)
            vlm_calls += int(ocr_out.get("vlm_calls") or 0)

            ocr_sum = str(ocr_out.get("ocr_summary") or "").strip()
            if ocr_sum and re_sensitive.search(ocr_sum):
                dropped_unsafe += 1
                console.print(f"  [yellow]🚫 Gugur komen @{item['visitor_acct']} (Visual sensitif M07 OCR)[/yellow]")
                continue

            if ocr_sum:
                item["ocr_summary"] = ocr_sum
                console.print(
                    f"  [cyan]🖼️ M07 OCR gambar komen @{item['visitor_acct']} (384px):[/cyan] [white]{ocr_sum}[/white]"
                )
            safe_list.append(item)
    finally:
        try:
            mastodon_vision_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe_list, vlm_calls, dropped_unsafe


# ==============================================================================
# 6. INFERENS MODEL 4B STATELESS (`n_ctx=8192`, `5000` TOKEN THINKING, `llm.reset()`)
# ==============================================================================
def load_qwen_text_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(
            f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M25_N_CTX} | thinking={M25_THINKING_MAX_TOKENS} tok)...[/cyan]"
        )
        return Llama(
            model_path=str(model_path),
            n_ctx=M25_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M25_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _extract_opener_prefix(text: str, words_count: int = 4) -> str:
    words = re.findall(r"[a-zA-Z0-9']+", (text or "").lower())
    return " ".join(words[:words_count])


def _token_jaccard_similarity(a: str, b: str) -> float:
    sa = {w for w in re.findall(r"[a-zA-Z0-9]{3,}", (a or "").lower())}
    sb = {w for w in re.findall(r"[a-zA-Z0-9]{3,}", (b or "").lower())}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def _is_too_similar_to_recent_posts(candidate_reply: str, recent_history: List[Dict[str, str]]) -> bool:
    cand_prefix = _extract_opener_prefix(candidate_reply, words_count=4)
    for rec in recent_history:
        old_txt = rec.get("reply_text") or ""
        old_pref = rec.get("opener_prefix") or _extract_opener_prefix(old_txt, words_count=4)
        if cand_prefix and old_pref and cand_prefix == old_pref:
            return True
        if _token_jaccard_similarity(candidate_reply, old_txt) >= 0.42:
            return True
    return False


def _clean_smart_host_reply(raw_text: str, self_ref: str, gender: str, reply_lang: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    if reply_lang == "BM" and t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        txt = str(
            t03.scrub_indonesian_to_bm(
                txt,
                replace_first_person=True,
                strip_emojis=False,
                strip_hashtags=True,
                self_ref=self_ref,
            )
        )
    txt = re.sub(r"^(?:balasan|komen|jawapan|hasil|output|reply|comment|min|saya|admin|cikgu|teh|tuh|nah)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"@[A-Za-z0-9._-]+", "", txt)

    if reply_lang == "BM":
        txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
        txt = re.sub(r",\s*Min(?=[?!.,\s]|$)", "", txt)
        if self_ref == "saya":
            txt = re.sub(r"\bMin\b", "saya", txt)
        else:
            txt = re.sub(r"\bMin\b", "min", txt)
        if gender == "WANITA":
            txt = re.sub(r"\bbro\b", "sis", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\b(?:weh|wei)\b[,!.\s]*", "", txt, flags=re.IGNORECASE)

    txt = _RE_SYCOPHANTIC_OPENERS.sub("", txt).strip()
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def _fit_smart_reply_length(text: str, max_chars_allowed: int, re_sensitive: re.Pattern[str]) -> Optional[str]:
    if not text or re_sensitive.search(text) or _RE_JUDGMENT_OR_COMMAND_OUTPUT.search(text):
        return None
    sliced = text[:max_chars_allowed]
    stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if REPLY_MIN_CHARS <= len(cand) <= max_chars_allowed:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cand
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if len(cand) >= REPLY_MIN_CHARS:
            return cand
    if REPLY_MIN_CHARS <= len(text) <= max_chars_allowed and text[-1] in ".!?":
        return text
    return None


def _build_unique_polite_fallback(
    self_ref: str,
    gender: str,
    reply_lang: str,
    recent_history: List[Dict[str, str]],
) -> str:
    if reply_lang == "EN":
        options = [
            "Welcome to the PS2 Retro Nostalgia Mastodon page and thank you so much for stopping by to share your thoughts! Always great chatting with fellow retro gaming fans—what stands out most to you?",
            "Appreciate you dropping by our Mastodon page and saying hello on this post! It is always a pleasure connecting with classic PlayStation enthusiasts here, what is your favorite memory from that era?",
            "Thank you for taking a moment to visit our PS2 Retro Nostalgia page and chime in! Glad this caught your eye—have you been revisiting any classic titles lately?",
        ]
    else:
        sapa = "sis" if gender == "WANITA" else ("bro" if gender == "LELAKI" else "rakan")
        options = [
            f"Selamat datang dan terima kasih banyak {sapa} kerana sudi singgah di page Mastodon PS2 Retro Nostalgia ni! {self_ref.capitalize()} sangat hargai perkongsian ni—game klasik apa yang paling melekat dalam ingatan?",
            f"Terima kasih kerana meluangkan masa singgah menyapa di ruangan komen page Mastodon {self_ref} ni! Seronok bila ada peminat game retro sama-sama berbual di sini.",
            f"Sangat hargai kesudian {sapa} singgah di page Mastodon PS2 Retro Nostalgia dan berkongsi pandangan! Terima kasih atas sokongan, {self_ref} sentiasa suka bertukar cerita dengan geng retro.",
        ]
    for opt in options:
        if not _is_too_similar_to_recent_posts(opt, recent_history):
            return opt
    return options[0]


def generate_smart_own_post_reply_stateless(
    *,
    llm: Any,
    mood: Dict[str, Any],
    item: Dict[str, Any],
    recent_history: List[Dict[str, str]],
    date_context: str,
    bm_angles: List[str],
    en_angles: List[str],
    ps2_faq_text: str,
    re_sensitive: re.Pattern[str],
) -> Tuple[str, str, str]:
    reply_lang = str(item.get("reply_lang") or "BM")
    self_ref = "I" if reply_lang == "EN" else random.choice(["saya", "min"])
    gender = str(item.get("gender") or "NEUTRAL")

    # Suapan penuh tanpa sebarang pemotongan aksara
    comment_text = str(item.get("comment_text") or "").strip()
    root_post_text = str(item.get("root_post_text") or "").strip()
    ocr_summary = str(item.get("ocr_summary") or "").strip()
    catalog_fact = str(item.get("catalog_fact") or "").strip()
    is_howto_ps2 = bool(item.get("is_ps2_howto_question", False))

    shopee_prod: Optional[Dict[str, str]] = None
    shopee_suffix = ""
    if is_howto_ps2:
        shopee_prod = pick_matching_shopee_product_readonly(comment_text)
        if shopee_prod and shopee_prod.get("shopee_url"):
            if reply_lang == "EN":
                shopee_suffix = f"\n\n👉 Plug & Play PS2 Set ({shopee_prod['product_name']}): {shopee_prod['shopee_url']}"
            else:
                shopee_suffix = f"\n\n👉 Pakej PS2 Plug & Play ({shopee_prod['product_name']}): {shopee_prod['shopee_url']}"

    max_body_chars = min(REPLY_MAX_CHARS, MASTODON_HARD_CHAR_LIMIT - len(shopee_suffix) - 4)

    if reply_lang == "EN":
        base_sys = _read_clean_prompt_txt(
            PROMPT_EN_PATH,
            "You are the warm, knowledgeable 35-year-old Malaysian host running the Mastodon page 'PS2 Retro Nostalgia'.",
        )
        base_sys = base_sys.format(min_chars=REPLY_MIN_CHARS, max_chars=max_body_chars)
        chosen_angle = random.choice(en_angles)
        same_lang_recent = [r["reply_text"] for r in recent_history if r.get("reply_lang") == "EN"][:8]
        system_prompt = (
            f"{base_sys}\n\n"
            f"MOOD ({mood['label']}): {mood['instruction']}\n"
            f"CHOSEN WELCOME & RESPONSE ANGLE: {chosen_angle}"
        )
    else:
        base_sys = _read_clean_prompt_txt(
            PROMPT_BM_PATH,
            "Anda ialah tuan rumah lelaki Malaysia 35 tahun yang mengendalikan halaman Mastodon 'PS2 Retro Nostalgia'.",
        )
        base_sys = base_sys.format(self_ref=self_ref, min_chars=REPLY_MIN_CHARS, max_chars=max_body_chars)
        chosen_angle = random.choice(bm_angles)
        if gender == "LELAKI":
            gender_guide = "Pelawat ialah LELAKI: gunakan gaya tuan rumah Malaysia yang santai & hormat (boleh selit 'bro' atau 'geng' jika sesuai)."
        elif gender == "WANITA":
            gender_guide = "Pelawat ialah WANITA: gunakan bahasa yang lembut, sopan, dan menghormati (dilarang 'bro' atau slanga kasar; boleh guna 'sis' atau neutral)."
        else:
            gender_guide = "Jantina pelawat NEUTRAL: gunakan gaya tuan rumah Malaysia yang ramah, sopan, dan beradab."
        same_lang_recent = [r["reply_text"] for r in recent_history if r.get("reply_lang") == "BM"][:8]
        system_prompt = (
            f"{base_sys}\n\n"
            f"GAYA MOOD ({mood['label']}): {mood['instruction']}\n"
            f"PENYESUAIAN SAPAAN: {gender_guide}\n"
            f"SUDUT KATA ALUAN & JAWAPAN PILIHAN: {chosen_angle}"
        )

    avoid_block = ""
    if same_lang_recent:
        avoid_lines = "\n".join(f"- {txt}" for txt in same_lang_recent)
        avoid_block = (
            "\n\nBALASAN TERDAHULU PADA 5-7 POS TERAKHIR (DILARANG TIRU PEMBUKA ATAU AYAT INI):\n"
            f"{avoid_lines}"
        )

    cat_line = f"\nFakta Katalog PS2 (.db): {catalog_fact}" if catalog_fact else ""
    ocr_line = f"\nButiran Visual Gambar Pelawat (OCR M07 — Penuh): {ocr_summary}" if ocr_summary else ""
    ps2_faq_block = (
        f"\n\nINFORMASI TAMBAHAN CARA BERMAIN GAME PS2 LAMA (GUNAKAN UNTUK JAWAB SOALAN PELAWAT):\n{ps2_faq_text}"
        if is_howto_ps2
        else ""
    )

    usr_prompt = (
        f"Tarikh Semasa: {date_context} | Bahasa Wajib: {reply_lang} | Jantina Pelawat: {gender}\n"
        f"Hantaran Asal Anda (Penuh): \"{root_post_text}\"{cat_line}\n"
        f"Komen / Soalan Penuh Pelawat (@{item['visitor_acct']}): \"{comment_text}\"{ocr_line}"
        f"{ps2_faq_block}{avoid_block}\n\n"
        f"Dalam <think>...</think>, rancang kata aluan & ucapan terima kasih sudi singgah di page Mastodon 'PS2 Retro Nostalgia' yang unik daripada 5-7 pos terakhir, "
        f"fahami keseluruhan komen/soalan pelawat, dan susun jawapan yang bijak serta natural dalam bahasa {reply_lang} "
        f"(JANGAN tulis URL dalam teks kerana pautan akan dilampirkan secara automatik jika perlu). "
        f"Kemudian tulis 1-2 ayat balasan ({REPLY_MIN_CHARS}-{max_body_chars} aksara):"
    )

    _chat_fn: Any = cast(Any, llm.create_chat_completion)

    for attempt in range(1, 6):
        # 1 Tugasan = 1 Panggilan Stateless (llm.reset() setiap cubaan)
        llm.reset()
        temp_adj = min(0.58, float(mood["temperature"]) + (0.03 * (attempt - 1)))
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": usr_prompt},
            ],
            "temperature": round(temp_adj, 2),
            "top_p": float(mood["top_p"]),
            "top_k": int(mood["top_k"]),
            "repeat_penalty": float(mood["repeat_penalty"]),
            "max_tokens": M25_THINKING_MAX_TOKENS,
        }
        try:
            raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            raw_resp = _chat_fn(**call_kwargs)

        resp = cast(Dict[str, Any], raw_resp)
        choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
        msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
        raw_out = str(msg.get("content") or "")

        cleaned = _clean_smart_host_reply(raw_out, self_ref=self_ref, gender=gender, reply_lang=reply_lang)
        fitted = _fit_smart_reply_length(cleaned, max_chars_allowed=max_body_chars, re_sensitive=re_sensitive)
        if fitted and not _is_too_similar_to_recent_posts(fitted, recent_history):
            final_reply = f"{fitted}{shopee_suffix}"[:MASTODON_HARD_CHAR_LIMIT]
            prod_code = shopee_prod["product_code"] if (shopee_prod and shopee_suffix) else ""
            return final_reply, self_ref, prod_code

    fb_body = _build_unique_polite_fallback(self_ref=self_ref, gender=gender, reply_lang=reply_lang, recent_history=recent_history)
    final_fb = f"{fb_body}{shopee_suffix}"[:MASTODON_HARD_CHAR_LIMIT]
    prod_code = shopee_prod["product_code"] if (shopee_prod and shopee_suffix) else ""
    return final_fb, self_ref, prod_code


# ==============================================================================
# 7. KLIEN REST API MASTODON (IMBAS POS SENDIRI, FAVOURITE & REPLY)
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


class MastodonOwnPostSmartClient:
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
        self.scanned_own_posts: int = 0
        self.raw_visitor_comments_seen: int = 0
        self.skipped_already_replied_in_thread: int = 0

    def verify_account(self) -> None:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = cast(Dict[str, Any], resp.json())
        self.my_id = str(acc.get("id") or "")
        host = urlparse(self.base_url).netloc
        self.my_acct = f"@{acc.get('username', '')}@{host}"
        if not self.my_id:
            raise RuntimeError("Gagal mendapatkan ID akaun Mastodon.")

    def favourite_status(self, status_id: str) -> bool:
        try:
            resp = requests.post(
                f"{self.base_url}/api/v1/statuses/{status_id}/favourite",
                headers=self.headers,
                timeout=20,
            )
            return resp.status_code == 200
        except Exception:
            return False

    def post_reply(self, *, reply_text: str, in_reply_to_id: str, reply_lang: str = "BM") -> str:
        json_headers = {**self.headers, "Content-Type": "application/json"}
        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=json_headers,
            json={
                "status": reply_text[:MASTODON_HARD_CHAR_LIMIT],
                "in_reply_to_id": in_reply_to_id,
                "language": "en" if reply_lang == "EN" else "ms",
                "visibility": "public",
            },
            timeout=30,
        )
        resp.raise_for_status()
        return str(cast(Dict[str, Any], resp.json()).get("id") or "")

    def collect_own_post_comments(
        self,
        *,
        processed_comment_ids: Set[str],
        replied_root_visitor_pairs: Set[Tuple[str, str]],
        visitor_counts_24h: Dict[str, int],
        re_sensitive: re.Pattern[str],
        max_reply_candidates: int = 24,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Memulangkan `(reply_candidates, like_only_repeat_candidates)`:
        - Hanya mengimbas balasan pada hantaran induk milik akaun kita sendiri (`self.my_id`).
        - Komen berulang daripada pelawat yang sudah dibalas pada thread yang sama
          atau ucapan penutup ringkas dimasukkan ke `like_only_repeat_candidates`.
        """
        now_utc = datetime.now(timezone.utc)
        root_posts_by_id: Dict[str, Dict[str, Any]] = {}

        # 1. Ambil 30 hantaran induk terkini milik akaun sendiri
        try:
            r_own = requests.get(
                f"{self.base_url}/api/v1/accounts/{self.my_id}/statuses",
                headers=self.headers,
                params={"limit": 30, "exclude_reblogs": "true", "exclude_replies": "true"},
                timeout=20,
            )
            if r_own.status_code == 200:
                for st in cast(List[Dict[str, Any]], r_own.json()):
                    sid = str(st.get("id") or "")
                    if sid and str((st.get("account") or {}).get("id") or "") == self.my_id:
                        root_posts_by_id[sid] = st
        except Exception:
            pass

        # 2. Semak notifikasi mention/balasan terkini & sahkan akar perbualannya milik kita sendiri
        try:
            r_not = requests.get(
                f"{self.base_url}/api/v1/notifications",
                headers=self.headers,
                params={"limit": 40, "types[]": "mention"},
                timeout=20,
            )
            if r_not.status_code == 200:
                for notif in cast(List[Dict[str, Any]], r_not.json()):
                    st = cast(Dict[str, Any], notif.get("status") or {})
                    if not st or not st.get("in_reply_to_id"):
                        continue
                    st_id = str(st.get("id") or "")
                    if not st_id:
                        continue
                    r_ctx = requests.get(f"{self.base_url}/api/v1/statuses/{st_id}/context", headers=self.headers, timeout=15)
                    if r_ctx.status_code != 200:
                        continue
                    ancestors = cast(List[Dict[str, Any]], r_ctx.json().get("ancestors") or [])
                    if not ancestors:
                        continue
                    root_anc = ancestors[0]
                    if str((root_anc.get("account") or {}).get("id") or "") == self.my_id:
                        r_id = str(root_anc.get("id") or "")
                        if r_id and r_id not in root_posts_by_id:
                            root_posts_by_id[r_id] = root_anc
        except Exception:
            pass

        reply_candidates: List[Dict[str, Any]] = []
        like_only_candidates: List[Dict[str, Any]] = []
        seen_c_ids: Set[str] = set()
        session_vis_counts: Dict[str, int] = dict(visitor_counts_24h)
        known_root_vis_pairs: Set[Tuple[str, str]] = set(replied_root_visitor_pairs)

        for root_id, root_st in list(root_posts_by_id.items())[:30]:
            if len(reply_candidates) >= max_reply_candidates:
                break
            try:
                r_c = requests.get(f"{self.base_url}/api/v1/statuses/{root_id}/context", headers=self.headers, timeout=20)
                if r_c.status_code != 200:
                    continue
                descendants = cast(List[Dict[str, Any]], r_c.json().get("descendants") or [])
                self.scanned_own_posts += 1
                root_text_full = _clean_html_full(str(root_st.get("content") or ""))

                # Petakan anak balasan setiap status & kesan sama ada kita sudah membalas dalam thread ini
                children_by_parent: Dict[str, List[Dict[str, Any]]] = {}
                for d_st in descendants:
                    p_id = str(d_st.get("in_reply_to_id") or "")
                    if p_id:
                        children_by_parent.setdefault(p_id, []).append(d_st)

                # Kesan juga balasan manual kita pada thread ini supaya pelawat yang sudah dijawab dikira berulang
                by_id_map: Dict[str, Dict[str, Any]] = {str(d.get("id") or ""): d for d in descendants if d.get("id")}
                for d_st in descendants:
                    d_acc_id = str((d_st.get("account") or {}).get("id") or "")
                    if d_acc_id == self.my_id:
                        parent_st = by_id_map.get(str(d_st.get("in_reply_to_id") or ""))
                        if parent_st:
                            v_id_prev = str((parent_st.get("account") or {}).get("id") or "")
                            if v_id_prev and v_id_prev != self.my_id:
                                known_root_vis_pairs.add((root_id, v_id_prev))

                for d_st in descendants:
                    if len(reply_candidates) >= max_reply_candidates:
                        break
                    c_id = str(d_st.get("id") or "")
                    c_acc = cast(Dict[str, Any], d_st.get("account") or {})
                    v_id = str(c_acc.get("id") or "")
                    v_acct = str(c_acc.get("acct") or "")
                    v_disp = str(c_acc.get("display_name") or "")

                    if not c_id or not v_id or v_id == self.my_id:
                        continue

                    self.raw_visitor_comments_seen += 1

                    # Semak jika komen ini sudah dibalas terus oleh kita dalam thread
                    already_replied_direct = any(
                        str((ch.get("account") or {}).get("id") or "") == self.my_id
                        for ch in children_by_parent.get(c_id, [])
                    )
                    if already_replied_direct or c_id in processed_comment_ids or c_id in seen_c_ids:
                        self.skipped_already_replied_in_thread += 1
                        continue

                    age_days = _parse_iso_age_days(str(d_st.get("created_at") or ""), now_utc)
                    if age_days is None or age_days < 0 or age_days > MAX_COMMENT_AGE_DAYS:
                        continue

                    c_text_full = _clean_html_full(str(d_st.get("content") or ""))
                    c_no_mentions = re.sub(r"@[A-Za-z0-9._-]+", " ", c_text_full).strip()
                    blob_check = f"{v_acct} {v_disp} {c_no_mentions}"
                    if re_sensitive.search(blob_check):
                        continue

                    # Ekstrak lampiran gambar / kad pautan pelawat
                    img_urls: List[str] = []
                    for att in cast(List[Dict[str, Any]], d_st.get("media_attachments") or []):
                        if not isinstance(att, dict):
                            continue
                        u_img = str(att.get("preview_url") or att.get("url") or "").strip()
                        if u_img.startswith("http"):
                            img_urls.append(u_img)
                    card_obj = d_st.get("card")
                    if isinstance(card_obj, dict) and not img_urls:
                        c_img = str(card_obj.get("image") or "").strip()
                        if c_img.startswith("http"):
                            img_urls.append(c_img)

                    if len(c_no_mentions) < 2 and not img_urls:
                        continue

                    seen_c_ids.add(c_id)
                    is_repeat_in_thread = ((root_id, v_id) in known_root_vis_pairs) or bool(_RE_SHORT_CLOSING_ACK.match(c_no_mentions))

                    if is_repeat_in_thread:
                        like_only_candidates.append(
                            {
                                "comment_id": c_id,
                                "root_post_id": root_id,
                                "visitor_id": v_id,
                                "visitor_acct": v_acct,
                                "comment_text": c_no_mentions,
                                "age_days": round(age_days, 2),
                            }
                        )
                        continue

                    if session_vis_counts.get(v_id, 0) >= MAX_REPLIES_PER_VISITOR_24H:
                        continue

                    session_vis_counts[v_id] = session_vis_counts.get(v_id, 0) + 1
                    known_root_vis_pairs.add((root_id, v_id))

                    reply_lang = detect_visitor_reply_language(
                        c_no_mentions,
                        root_text_full,
                        lang_hint=str(d_st.get("language") or ""),
                    )
                    gender = detect_visitor_gender(v_acct, v_disp, c_no_mentions)
                    is_howto = detect_ps2_howto_question(c_no_mentions, root_text_full)
                    cat_fact = lookup_catalog_fact_readonly(root_text_full, c_no_mentions)

                    reply_candidates.append(
                        {
                            "comment_id": c_id,
                            "root_post_id": root_id,
                            "visitor_id": v_id,
                            "visitor_acct": v_acct,
                            "visitor_display_name": v_disp,
                            "gender": gender,
                            "reply_lang": reply_lang,
                            "is_ps2_howto_question": is_howto,
                            "age_days": round(age_days, 2),
                            "root_post_text": root_text_full,
                            "comment_text": c_no_mentions,
                            "catalog_fact": cat_fact,
                            "image_urls": img_urls[:OCR_MAX_IMAGES_PER_COMMENT],
                            "ocr_summary": "",
                        }
                    )
            except Exception:
                continue
            time.sleep(0.10)

        reply_candidates.sort(key=lambda x: float(x["age_days"]))
        return reply_candidates[:max_reply_candidates], like_only_candidates[:20]


# ==============================================================================
# 8. ORKESTRATOR UTAMA CLI (`M25`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="M25: Enjin Balasan Pintar Pos Sendiri Mastodon (Pengetahuan PS2 + M07 OCR + Shopee Bersyarat)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Mastodon.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per larian (lalai: 8).")
    parser.add_argument("--delay", type=float, default=12.0, help="Jeda purata (saat) antara balasan (lalai: 12.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(MAX_CLI_REPLY_LIMIT, int(args.limit)))
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m25_mastodon_own_post_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M25 lain sedang aktif. Larian ini dihentikan.[/yellow]")
            return 0

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        date_ctx = build_malaysia_date_context(now_myt)

        store = MastodonOwnPostReplyStore(OWN_POST_REPLIES_DB_PATH)
        processed_ids = store.get_processed_comment_ids()
        replied_pairs = store.get_replied_root_visitor_pairs()
        visitor_counts_24h = store.get_visitor_reply_counts_24h()
        last_mood_id = store.get_last_mood_id()
        recent_history = store.get_recent_replies_across_last_posts(max_posts=RECENT_POSTS_UNIQUENESS_WINDOW, max_rows=35)
        bm_angles, en_angles, re_sensitive = load_m25_welcome_and_filters(WELCOME_ANGLES_PATH)
        ps2_faq_text = load_m25_ps2_knowledge_faq(PS2_KNOWLEDGE_FAQ_PATH)

        client = MastodonOwnPostSmartClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        client.verify_account()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BALASAN PINTAR POS SENDIRI MASTODON (M25)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {client.my_acct} | Sasaran: Max {target_replies} Balasan\n"
                f"Pengetahuan PS2: m25_ps2_knowledge_faq.txt + ps2_skraper_catalog.db (?mode=ro) + ps2_shopee_products.db (?mode=ro)[/dim]",
                border_style="cyan",
            )
        )

        with console.status(f"[bold cyan]Mengimbas komen pelawat pada hantaran milik {client.my_acct}...[/bold cyan]"):
            raw_candidates, like_only_list = client.collect_own_post_comments(
                processed_comment_ids=processed_ids,
                replied_root_visitor_pairs=replied_pairs,
                visitor_counts_24h=visitor_counts_24h,
                re_sensitive=re_sensitive,
                max_reply_candidates=max(24, target_replies * 3),
            )

        console.print(
            f"[cyan]🔎 Imbasan Pos Sendiri Selesai: {client.scanned_own_posts} pos induk disemak | "
            f"Komen pelawat ditemui: {client.raw_visitor_comments_seen} | "
            f"Sudah dibalas: {client.skipped_already_replied_in_thread} | "
            f"Layak balas: [bold]{len(raw_candidates)}[/bold] | "
            f"Komen berulang (Like sahaja): [bold]{len(like_only_list)}[/bold][/cyan]"
        )

        # 1. Komen berulang -> Hanya tekan Like/Favourite tanpa balas teks berkali-kali
        liked_only_count = 0
        for rep_item in like_only_list:
            c_id = str(rep_item["comment_id"])
            if c_id in processed_ids:
                continue
            if not args.dry_run:
                client.favourite_status(c_id)
                store.save_action(
                    comment_id=c_id,
                    root_post_id=str(rep_item["root_post_id"]),
                    visitor_id=str(rep_item["visitor_id"]),
                    visitor_acct=str(rep_item["visitor_acct"]),
                    action_type="LIKED_ONLY_REPEAT",
                    reply_lang="NONE",
                    mood_id="LIKE_ONLY",
                    opener_prefix="",
                    shopee_product_code="",
                    reply_text="[FAVOURITED_REPEAT_COMMENT]",
                    reply_status_id="",
                    replied_epoch=now_epoch,
                    replied_at_iso=now_myt.isoformat(),
                )
            processed_ids.add(c_id)
            liked_only_count += 1
            console.print(
                f"  [yellow]⭐ Like/Favourite sahaja komen berulang @{rep_item['visitor_acct']}:[/yellow] "
                f"[dim]\"{str(rep_item['comment_text'])[:70]}\"[/dim]"
            )

        # 2. Imbas OCR M07 (384px) jika pelawat melampirkan gambar pada komen layak balas
        candidates, ocr_calls, dropped_visual = run_m07_ocr_for_visitor_comments(
            candidates=raw_candidates,
            max_to_scan=target_replies + 4,
            re_sensitive=re_sensitive,
        )

        # 3. Jana & Hantar Maksimum 8 Balasan Pintar Tuan Rumah
        sent_rows: List[Dict[str, str]] = []
        if candidates:
            llm_text = load_qwen_text_llm()
            mood_cursor = 0
            if last_mood_id:
                for i, m in enumerate(M25_4_MOOD_PRESETS):
                    if m["mood_id"] == last_mood_id:
                        mood_cursor = (i + 1) % len(M25_4_MOOD_PRESETS)
                        break

            try:
                for item in candidates:
                    if len(sent_rows) >= target_replies:
                        break
                    c_id = str(item["comment_id"])
                    if c_id in processed_ids:
                        continue

                    chosen_mood = M25_4_MOOD_PRESETS[mood_cursor % len(M25_4_MOOD_PRESETS)]
                    mood_cursor += 1

                    reply_txt, used_pronoun, prod_code = generate_smart_own_post_reply_stateless(
                        llm=llm_text,
                        mood=chosen_mood,
                        item=item,
                        recent_history=recent_history,
                        date_context=date_ctx,
                        bm_angles=bm_angles,
                        en_angles=en_angles,
                        ps2_faq_text=ps2_faq_text,
                        re_sensitive=re_sensitive,
                    )
                    if not reply_txt:
                        continue

                    reply_status_id = "DRY_RUN"
                    if not args.dry_run:
                        client.favourite_status(c_id)
                        try:
                            reply_status_id = client.post_reply(
                                reply_text=reply_txt,
                                in_reply_to_id=c_id,
                                reply_lang=str(item["reply_lang"]),
                            )
                        except Exception as p_exc:
                            console.print(f"  [yellow]⚠️ Gagal hantar balasan ke @{item['visitor_acct']}: {p_exc}[/yellow]")
                            if "429" in str(p_exc):
                                break
                            continue

                        store.save_action(
                            comment_id=c_id,
                            root_post_id=str(item["root_post_id"]),
                            visitor_id=str(item["visitor_id"]),
                            visitor_acct=str(item["visitor_acct"]),
                            action_type="REPLIED",
                            reply_lang=str(item["reply_lang"]),
                            mood_id=str(chosen_mood["mood_id"]),
                            opener_prefix=_extract_opener_prefix(reply_txt, words_count=4),
                            shopee_product_code=prod_code,
                            reply_text=reply_txt,
                            reply_status_id=reply_status_id,
                            replied_epoch=now_epoch,
                            replied_at_iso=now_myt.isoformat(),
                        )

                    processed_ids.add(c_id)
                    recent_history.insert(
                        0,
                        {
                            "opener_prefix": _extract_opener_prefix(reply_txt, words_count=4),
                            "reply_text": reply_txt,
                            "reply_lang": str(item["reply_lang"]),
                        },
                    )

                    sent_rows.append(
                        {
                            "no": str(len(sent_rows) + 1),
                            "visitor": f"@{item['visitor_acct']}",
                            "lang": str(item["reply_lang"]),
                            "howto_ps2": "YA (+Shopee)" if prod_code else ("YA" if item.get("is_ps2_howto_question") else "TIDAK"),
                            "mood": str(chosen_mood["mood_id"]),
                            "chars": str(len(reply_txt)),
                            "reply_text": reply_txt,
                            "reply_status_id": reply_status_id,
                        }
                    )
                    console.print(
                        f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{item['visitor_acct']} "
                        f"[{item['reply_lang']} | {chosen_mood['mood_id']} | '{used_pronoun}' | {len(reply_txt)} aks]:[/green] {reply_txt}"
                    )

                    if not args.dry_run and len(sent_rows) < target_replies:
                        time.sleep(max(5.0, args.delay + random.uniform(-2.0, 3.5)))
            finally:
                try:
                    if hasattr(llm_text, "close"):
                        llm_text.close()
                except Exception:
                    pass
                del llm_text
                gc.collect()
        else:
            console.print("[dim]ℹ️ Tiada komen pelawat baharu pada pos sendiri setakat ini (LLM tidak perlu dimuatkan).[/dim]")

        tbl = Table(
            title=f"Ringkasan Balasan Pintar Pos Sendiri Mastodon M25 ({len(sent_rows)}/{target_replies})",
            box=box.ROUNDED,
            header_style="bold yellow",
        )
        tbl.add_column("#", style="dim", width=3)
        tbl.add_column("Pelawat", style="cyan")
        tbl.add_column("Bahasa", style="blue")
        tbl.add_column("Soalan PS2", style="green")
        tbl.add_column("Mood", style="magenta")
        tbl.add_column("Aks", justify="right")
        tbl.add_column("Teks Balasan Tuan Rumah", style="white")
        for r in sent_rows:
            tbl.add_row(r["no"], r["visitor"], r["lang"], r["howto_ps2"], r["mood"], r["chars"], r["reply_text"])
        console.print(tbl)

        report = {
            "status": "DRY_RUN" if args.dry_run else "COMPLETED",
            "run_at_iso": now_myt.isoformat(),
            "date_context": date_ctx,
            "run_env": run_env,
            "account": client.my_acct,
            "scanned_own_posts": client.scanned_own_posts,
            "raw_visitor_comments_seen": client.raw_visitor_comments_seen,
            "liked_only_repeat_comments": liked_only_count,
            "target_replies": target_replies,
            "sent_count": len(sent_rows),
            "ocr_vlm_calls": ocr_calls,
            "dropped_unsafe_visual": dropped_visual,
            "db_path": str(OWN_POST_REPLIES_DB_PATH),
            "items": sent_rows,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_REPORT_JSON}[/dim]")
        return 0
    finally:
        if lock_token:
            ps2art_redis.release_lock("m25_mastodon_own_post_lock", lock_token)


if __name__ == "__main__":
    sys.exit(main())
