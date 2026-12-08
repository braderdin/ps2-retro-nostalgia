#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN BALASAN PINTAR DI POS SENDIRI BLUESKY (B25)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B25_bsky_own_post_smart_reply.py
#
# FUNGSI UTAMA:
# 1. Mengimbas Komen Pelawat & Pengikut pada Pos Sendiri (`@ps2retro.bsky.social`):
#    - Membaca hantaran induk terkini (`getAuthorFeed`) dan pokok perbualan
#      (`getPostThread` depth=6) serta notifikasi balasan (`listNotifications`).
#    - Melangkau komen diri sendiri serta komen yang sudah dibalas (sama ada oleh
#      B25 sebelum ini atau dibalas secara manual oleh pemilik akaun).
# 2. Prompt & Templat Luaran `.txt` Sahaja (`live-engine-bsky/prompts/`):
#    - Memuatkan `b25_smart_reply_system_bm.txt`, `b25_smart_reply_system_en.txt`,
#      dan `b25_welcome_and_angles.txt`.
# 3. Penyesuaian Bahasa Rumpun Melayu Asia Tenggara vs Antarabangsa:
#    - Bahasa Melayu Malaysia, Indonesia, Brunei, Sabah & Sarawak -> Balas dalam
#      Bahasa Melayu Malaysia (`BM`).
#    - Bahasa Inggeris atau bahasa asing/unik lain -> Balas dalam Bahasa English (`EN`).
#    - Menggunakan `B07_bsky_community_vision_ocr` (384px, 1 gambar = 1 panggilan
#      stateless `llm.reset()`) jika pelawat melampirkan gambar/video/pautan.
#    - Membaca katalog `data/ps2_skraper_catalog.db` secara BACA-SAHAJA (`?mode=ro`)
#      untuk fakta permainan apabila pelawat bertanya tentang tajuk game tertentu.
# 4. Anti-Pengulangan Merentasi 5-7 Pos Terakhir + `THINKING` 2500 Token (`llm.reset()`):
#    - Mengelakkan frasa pembuka atau struktur ayat yang sama berulang pada 5-7
#      pos terakhir dengan semakan pertindihan kata & `Retry 5x`.
# 5. Rekod Eksklusif: Baca & tulis HANYA pada `data/ps2_bsky_own_post_replies.db`
#    (maksimum 8 balasan per larian, 1x sehari jam 2:45 pagi MYT).
# ==============================================================================

import argparse
import importlib.util
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ==============================================================================
# KONFIGURASI LALUAN, PERSEKITARAN & PEMUATAN MODUL B25
# ==============================================================================
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
PROMPTS_DIR = CURRENT_DIR / "prompts"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"
OCR_WORK_DIR = TEMP_DIR / "b25_b07_ocr_run"

PROMPT_BM_PATH = PROMPTS_DIR / "b25_smart_reply_system_bm.txt"
PROMPT_EN_PATH = PROMPTS_DIR / "b25_smart_reply_system_en.txt"
WELCOME_ANGLES_PATH = PROMPTS_DIR / "b25_welcome_and_angles.txt"

for _sys_p in (CURRENT_DIR, PROJECT_ROOT, LIVE_ENGINE_01_DIR, THREADS_DIR):
    if _sys_p.exists() and str(_sys_p) not in sys.path:
        sys.path.insert(0, str(_sys_p))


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
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_env_fallback()


def _load_module(mod_name: str, file_path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Tidak dapat memuatkan modul: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


os.environ.setdefault("PS2N_LLM_N_CTX", "4096")

cfg: Any = _load_module("X01_config", LIVE_ENGINE_01_DIR / "X01_config.py")
_b07: Any = _load_module("B07_bsky_community_vision_ocr", CURRENT_DIR / "B07_bsky_community_vision_ocr.py")
bsky_community_ocr: Any = getattr(_b07, "bsky_community_ocr")

try:
    t03: Any = _load_module("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
except Exception:
    t03 = None

for _mod_name in ("X04_redis_sharded", "X05_vector_sharded"):
    try:
        _m = _load_module(_mod_name, LIVE_ENGINE_01_DIR / f"{_mod_name}.py")
        _ldb = getattr(_m, "ledger_db", None)
        if _ldb is not None and hasattr(_ldb, "record_account_activity"):
            _ldb.record_account_activity = lambda *a, **kw: None
    except Exception:
        pass

# Pangkalan data eksklusif B25 (hanya .db ini ditulis; .db lain dibaca secara ?mode=ro sahaja)
OWN_POST_REPLIES_DB_PATH = DATA_DIR / "ps2_bsky_own_post_replies.db"
CATALOG_DB_READONLY_PATH = DATA_DIR / "ps2_skraper_catalog.db"
LAST_REPORT_JSON = TEMP_DIR / "b25_last_own_post_reply_report.json"

MYT = timezone(timedelta(hours=8))

BSKY_PDS_DEFAULT = (
    getattr(cfg, "PS2N_BLUESKY_PDS_URL", "")
    or os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social")
).rstrip("/")
BSKY_HANDLE = (
    getattr(cfg, "PS2N_BLUESKY_HANDLE", "")
    or os.getenv("PS2N_BLUESKY_HANDLE", "")
).strip()
BSKY_APP_PASSWORD = (
    getattr(cfg, "PS2N_BLUESKY_APP_PASSWORD", "")
    or os.getenv("PS2N_BLUESKY_APP_PASSWORD", "")
).strip()

DEFAULT_REPLY_LIMIT = 8
MAX_CLI_REPLY_LIMIT = 20
MAX_COMMENT_AGE_DAYS = 14.0
MAX_REPLIES_PER_VISITOR_24H = 2
RECENT_POSTS_UNIQUENESS_WINDOW = 7
FULL_POST_READ_CHARS = 320
REPLY_MIN_CHARS = 95
REPLY_MAX_CHARS = 230
BSKY_SAFE_MAX_GRAPHEMES = 285
BSKY_HARD_PROTOCOL_LIMIT = 300
REPLY_MAX_TOKENS = 2500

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
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TUAN RUMAH (THINKING AKTIF, 2500 TOKEN)
# ==============================================================================
B25_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_TUAN_RUMAH_BERFAKTA",
        "label": "Mood 1 :: Tuan Rumah Ramah & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Sambut sapaan pelawat dengan penuh hormat, ucap terima kasih kerana sudi singgah, "
            "dan berikan jawapan atau fakta yang tepat dan jelas."
        ),
    },
    {
        "mood_id": "M2_ALU_ALUAN_MESRA",
        "label": "Mood 2 :: Alu-aluan Mesra & Mesra Komuniti",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.17,
        "enable_thinking": True,
        "instruction": (
            "Gaya tuan rumah yang ceria dan rendah diri menyambut tetamu di ruang komen, "
            "menghargai pandangan mereka, dan menyokong perbualan secara semula jadi."
        ),
    },
    {
        "mood_id": "M3_SANTUN_MENGHARGAI",
        "label": "Mood 3 :: Santun, Lembut & Menghargai",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Nada yang sangat sopan, lembut, dan menghargai kesudian pelawat berkongsi cerita atau bertanya—"
            "sentiasa menyokong dan membantu tanpa menghakimi."
        ),
    },
    {
        "mood_id": "M4_WAWASAN_BERNAS",
        "label": "Mood 4 :: Wawasan Matang & Perkongsian Ilmu",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.17,
        "enable_thinking": True,
        "instruction": (
            "Gaya lelaki Malaysia 35 tahun yang berpengetahuan luas, menghargai kehadiran rakan komuniti, "
            "dan berkongsi pendapat bernas atau tip berguna berdasarkan topik yang dibualkan."
        ),
    },
]

# ==============================================================================
# 2. PENAPIS KESELAMATAN, PENGESAN BAHASA RUMPUN MELAYU ASIA TENGGARA & JANTINA
# ==============================================================================
SEA_MALAY_DIALECT_WORDS: Tuple[str, ...] = (
    # Bahasa Melayu Malaysia (Standard & Harian)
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
    # Bahasa Indonesia
    "banget", "nggak", "gak", "udah", "keren", "seru", "gue", "gw", "lo", "lu",
    "nih", "sih", "deh", "dong", "bikin", "cobain", "jaman", "mainin", "kangen",
    "inget", "ingat", "kayak", "gimana", "kok", "lagi", "aja", "doang", "beneran",
    "asik", "asyik", "mantul", "gokil", "cakep", "suka", "makasih", "halo",
    "bang", "mas", "mbak", "gan", "temen", "teman", "bareng", "banget", "pake",
    "pakai", "banget", "bgt", "bisa", "sama", "banget", "sore", "siang",
    # Bahasa Brunei
    "awu", "inda", "nda", "bisai", "banar", "bana", "karang", "palui", "bah",
    "tah", "kan", "belurih", "nyaman", "siuk", "biskita", "kaola", "peramba",
    "abiskita", "lakat", "pacah", "hantap", "cali", "luan", "ani", "atu", "ia",
    "inda", "banarnya", "manis", "siuknya",
    # Bahasa Sabah & Sarawak
    "gia", "bahgia", "ngam", "sia", "dorang", "durang", "bha", "bulih", "indak",
    "ndak", "sik", "sikda", "siktau", "kamek", "kitak", "nya", "sidak", "polah",
    "kelakar", "rami", "nyamai", "kacak", "lawa", "palak", "nang", "bena",
    "juak", "mok", "maok", "iboh", "sitok", "sinun", "siney", "nok", "jak",
    "tok", "ya", "kmk", "ktk", "kamek", "kitak",
)

_RE_ENGLISH_FUNCTION_WORDS = re.compile(
    r"\b(?:the|and|with|for|from|this|that|these|those|have|has|had|was|were|are|you|your|their|our|just|like|what|when|where|how|why|into|about|which|love|great|awesome|cool|nice|thanks|thank|hello|hey|played|playing|game|games|favorite|favourite|best)\b",
    re.IGNORECASE,
)

_RE_NON_LATIN_SCRIPTS = re.compile(
    r"[\u0400-\u04FF\u0600-\u06FF\u0900-\u097F\u0E00-\u0E7F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]"
)

_RE_SENSITIVE_TOPICS = re.compile(
    r"\b(?:"
    r"kemalangan|nahas|langgar|terbabas|rempuh|cedera|kecederaan|ambulans|kecemasan|"
    r"banjir\s+besar|tanah\s+runtuh|kebakaran|terbakar|gempa|tsunami|lemas|hanyut|"
    r"meninggal|maut|mati|kematian|bunuh|dibunuh|membunuh|jenazah|kubur|takziah|alfatihah|al-fatihah|"
    r"murder|suicide|funeral|passed\s+away|rest\s+in\s+peace|"
    r"kanser|cancer|icu|kritikal|tenat|hospital|wad|strok|kemurungan|murung|depressed|depression|"
    r"politik|politics|politician|pmx|anwar|rafizi|zahid|muhyiddin|hadi|sanusi|najib|mahathir|trump|biden|"
    r"parlimen|parliament|pilihan\s*raya|election|prk|pru|undi|kerajaan|pembangkang|parti|umno|pas|dap|pkr|pn|ph|bn|"
    r"jenayah|crime|polis|police|pdrm|mahkamah|rasuah|corruption|sprm|dadah|drugs|scam|scammer|tipu|"
    r"gaza|palestin|palestine|israel|hamas|idf|ukraine|rusia|russia|perang|war\b|bom|bomb|keganasan|perkauman|rasis|racist|murtad|sesat|kafir|"
    r"nsfw|18\+|porn|porno|lucah|bogel|nude|nudity|colmek|tetek|puki|pantat|kongkek|seks|sex\b|pelacur|escort|onlyfans|"
    r"slot|gacor|rtp|toto|parlay|judi|perjudian|gambling|kasino|casino|along|pinjaman\s+wang"
    r")\b",
    re.IGNORECASE,
)

_RE_NEGATIVE_TOXIC_VIBE = re.compile(
    r"\b(?:"
    r"babi|bodoh|bangang|sial|celaka|bangsat|anjing|pukimak|lancau|kimak|sundal|"
    r"fuck\w*|shit\w*|bitch\w*|asshole|bastard|stfu|gtfo|kill\s+yourself|kys\b"
    r")\b",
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

_RE_SEA_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in SEA_MALAY_DIALECT_WORDS) + r")\b", re.IGNORECASE)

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
# PEMUAT FAIL PROMPT LUARAN `.TXT` (`live-engine-bsky/prompts/`)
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


def load_b25_welcome_angles(file_path: Path = WELCOME_ANGLES_PATH) -> Tuple[List[str], List[str]]:
    bm_angles: List[str] = []
    en_angles: List[str] = []
    section = ""
    if file_path.exists():
        try:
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
                    continue
                if section == "BM":
                    bm_angles.append(s)
                elif section == "EN":
                    en_angles.append(s)
        except Exception:
            pass

    if not bm_angles:
        bm_angles = [
            "Alu-alukan kehadiran pelawat dengan mesra, ucap terima kasih kerana sudi singgah menyapa, dan terus jawab persoalan atau ulas poin utama mereka."
        ]
    if not en_angles:
        en_angles = [
            "Warmly welcome the visitor to the thread, thank them sincerely for stopping by to say hello, and directly answer their question or comment."
        ]
    return bm_angles, en_angles


def build_malaysia_date_context(now_myt: datetime) -> str:
    day_name = MALAY_DAYS_MAP.get(now_myt.weekday(), "")
    month_name = MALAY_MONTHS_MAP.get(now_myt.month, "")
    return f"{day_name}, {now_myt.day} {month_name} {now_myt.year}"


# ==============================================================================
# PENGIRA GRAPHEME, FACETS UTF-8, PENGESAN JANTINA & RUJUKAN KATALOG READ-ONLY
# ==============================================================================
def split_graphemes(text: str) -> List[str]:
    clusters: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        start = i
        ch = text[i]
        cp = ord(ch)
        i += 1
        if ch == "\r" and i < n and text[i] == "\n":
            i += 1
            clusters.append(text[start:i])
            continue
        if 0x1F1E6 <= cp <= 0x1F1FF and i < n and 0x1F1E6 <= ord(text[i]) <= 0x1F1FF:
            i += 1
        while i < n:
            nxt = text[i]
            nxt_cp = ord(nxt)
            nxt_cat = unicodedata.category(nxt)
            if nxt_cp == 0x200D:
                i += 1
                if i < n:
                    i += 1
                continue
            if nxt_cat in ("Mn", "Mc", "Me") or 0xFE00 <= nxt_cp <= 0xFE0F or 0xE0100 <= nxt_cp <= 0xE01EF or 0x1F3FB <= nxt_cp <= 0x1F3FF:
                i += 1
                continue
            break
        clusters.append(text[start:i])
    return clusters


def count_graphemes(text: str) -> int:
    return len(split_graphemes(text))


def build_bluesky_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    for m in re.finditer(r"https?://[^\s<>()\"']+", text):
        url_val = m.group(0).rstrip(".,;:!?")
        end_char = m.start() + len(url_val)
        facets.append(
            {
                "index": {
                    "byteStart": len(text[: m.start()].encode("utf-8")),
                    "byteEnd": len(text[:end_char].encode("utf-8")),
                },
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url_val}],
            }
        )
    facets.sort(key=lambda f: f["index"]["byteStart"])
    return facets


def detect_visitor_gender(handle: str, display_name: str, comment_text: str) -> str:
    name_blob = f"{display_name} {handle.split('.')[0]}".lower()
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


def detect_visitor_reply_language(comment_text: str, root_post_text: str) -> str:
    """
    Peraturan Bahasa Balasan B25:
    1. Bahasa Melayu Malaysia, Bahasa Indonesia, Bahasa Brunei, Bahasa Sabah & Sarawak
       -> Balas dalam Bahasa Melayu ('BM').
    2. Bahasa Inggeris atau bahasa asing / bahasa pelik & unik lainnya
       -> Balas dalam Bahasa English ('EN').
    3. Komen emoji / simbol tanpa perkataan -> Ikut bahasa pos induk.
    """
    clean_c = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+|#\w+", " ", comment_text or "").strip()
    if _RE_NON_LATIN_SCRIPTS.search(clean_c):
        return "EN"

    alpha_words = re.findall(r"[a-zA-Z\u00C0-\u024F]{2,}", clean_c)
    sea_malay_c = len({m.group(0).lower() for m in _RE_SEA_MALAY_CORE.finditer(clean_c)})
    en_c = len(_RE_ENGLISH_FUNCTION_WORDS.findall(clean_c))

    if sea_malay_c >= 1 and sea_malay_c >= en_c:
        return "BM"

    # Jika ada perkataan ditulis tetapi tiada langsung kosa kata rumpun Melayu Asia Tenggara
    # (contoh: Inggeris, Sepanyol, Perancis, Jerman, atau bahasa unik lain) -> balas English
    if len(alpha_words) >= 1:
        return "EN"

    # Jika komen hanya emoji/nombor tanpa perkataan, ikut bahasa pos induk
    clean_r = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+|#\w+", " ", root_post_text or "").strip()
    sea_malay_r = len({m.group(0).lower() for m in _RE_SEA_MALAY_CORE.finditer(clean_r)})
    return "BM" if sea_malay_r >= 1 else "EN"


def lookup_catalog_fact_readonly(root_post_text: str, comment_text: str) -> str:
    """
    Membaca fakta permainan secara BACA-SAHAJA (`?mode=ro`) daripada `ps2_skraper_catalog.db`
    sekiranya pelawat bertanya tentang tajuk permainan yang dipaparkan pada pos asal.
    Tidak sesekali mengubah atau menulis ke pangkalan data lain.
    """
    if not CATALOG_DB_READONLY_PATH.exists():
        return ""
    tokens = [
        w for w in re.findall(r"[A-Za-z0-9]{4,}", f"{root_post_text} {comment_text}")
        if w.lower() not in {"yang", "untuk", "dengan", "dalam", "dari", "this", "that", "with", "have", "game", "games", "ps2retro", "bsky", "social"}
    ]
    if not tokens:
        return ""
    uri = f"file:{CATALOG_DB_READONLY_PATH.resolve()}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(uri, uri=True)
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
            for tok in tokens[:5]:
                row = conn.execute(
                    f"SELECT {', '.join(sel_cols)} FROM {tbl_name} WHERE {title_col} LIKE ? LIMIT 1",
                    (f"%{tok}%",),
                ).fetchone()
                if row and row[0]:
                    parts = [f"Tajuk Katalog: {row[0]}"]
                    for c_name, val in zip(sel_cols[1:], row[1:]):
                        if val:
                            parts.append(f"{c_name}: {val}")
                    return " | ".join(parts)
    except Exception:
        return ""
    finally:
        if conn is not None:
            conn.close()
    return ""


# ==============================================================================
# PANGKALAN DATA EKSKLUSIF B25 (`data/ps2_bsky_own_post_replies.db`)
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


class BskyOwnPostReplyStore:
    def __init__(self, db_path: Path = OWN_POST_REPLIES_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS own_post_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    comment_uri TEXT NOT NULL UNIQUE,
                    root_post_uri TEXT NOT NULL,
                    visitor_did TEXT NOT NULL,
                    visitor_handle TEXT NOT NULL,
                    reply_lang TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    opener_prefix TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    reply_uri TEXT NOT NULL,
                    replied_epoch INTEGER NOT NULL,
                    replied_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opr_visitor_ep ON own_post_replies(visitor_did, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opr_epoch ON own_post_replies(replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opr_root ON own_post_replies(root_post_uri)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_replied_comment_uris(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT comment_uri FROM own_post_replies").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_visitor_reply_counts_24h(self) -> Dict[str, int]:
        cutoff_ep = int(time.time()) - 86400
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT visitor_did, COUNT(*)
                FROM own_post_replies
                WHERE replied_epoch >= ?
                GROUP BY visitor_did
                """,
                (cutoff_ep,),
            ).fetchall()
            return {str(r[0]): int(r[1]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_last_mood_id(self) -> str:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT mood_id FROM own_post_replies ORDER BY replied_epoch DESC LIMIT 1").fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            conn.close()

    def get_recent_replies_across_last_posts(
        self,
        max_posts: int = RECENT_POSTS_UNIQUENESS_WINDOW,
        max_rows: int = 35,
    ) -> List[Dict[str, str]]:
        """
        Mengambil rekod balasan terdahulu merentasi 5-7 pos induk terakhir
        supaya setiap balasan baharu mempunyai kata aluan & struktur yang unik.
        """
        conn = sqlite3.connect(str(self.db_path))
        try:
            post_rows = conn.execute(
                """
                SELECT root_post_uri, MAX(replied_epoch) AS latest_ep
                FROM own_post_replies
                GROUP BY root_post_uri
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
                    FROM own_post_replies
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
                    FROM own_post_replies
                    WHERE root_post_uri IN ({placeholders})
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

    def save_reply(
        self,
        *,
        comment_uri: str,
        root_post_uri: str,
        visitor_did: str,
        visitor_handle: str,
        reply_lang: str,
        mood_id: str,
        opener_prefix: str,
        reply_text: str,
        reply_uri: str,
        replied_epoch: int,
        replied_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO own_post_replies (
                    comment_uri, root_post_uri, visitor_did, visitor_handle,
                    reply_lang, mood_id, opener_prefix, reply_text,
                    reply_uri, replied_epoch, replied_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    comment_uri,
                    root_post_uri,
                    visitor_did,
                    visitor_handle,
                    reply_lang,
                    mood_id,
                    opener_prefix,
                    reply_text,
                    reply_uri,
                    replied_epoch,
                    replied_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# PENGEKSTRAK VISUAL KOMEN PELAWAT & IMBASAN OCR B07 (384PX)
# ==============================================================================
def _extract_media_bundle(post_view: Dict[str, Any], rec: Dict[str, Any]) -> Dict[str, Any]:
    embed = post_view.get("embed") or {}
    etype = str(embed.get("$type") or "")
    imgs: List[Dict[str, Any]] = []
    if etype == "app.bsky.embed.images#view":
        imgs = list(embed.get("images") or [])
    elif etype == "app.bsky.embed.recordWithMedia#view":
        media = embed.get("media") or {}
        if str(media.get("$type") or "") == "app.bsky.embed.images#view":
            imgs = list(media.get("images") or [])

    image_urls: List[str] = []
    for im in imgs[:2]:
        u = str(im.get("thumb") or im.get("fullsize") or "").strip()
        if u.startswith("http"):
            image_urls.append(u)

    target_media: Dict[str, Any] = embed.get("media") if etype == "app.bsky.embed.recordWithMedia#view" else embed
    target_media = target_media or {}
    mtype = str(target_media.get("$type") or "")

    video_playlist = ""
    video_thumbnail = ""
    external_uri = ""
    external_title = ""
    external_description = ""
    external_thumb = ""

    if mtype == "app.bsky.embed.video#view":
        video_playlist = str(target_media.get("playlist") or "").strip()
        video_thumbnail = str(target_media.get("thumbnail") or "").strip()
    elif mtype == "app.bsky.embed.external#view":
        ext = target_media.get("external") or {}
        external_uri = str(ext.get("uri") or "").strip()
        external_title = re.sub(r"\s+", " ", str(ext.get("title") or "")).strip()
        external_description = re.sub(r"\s+", " ", str(ext.get("description") or "")).strip()
        external_thumb = str(ext.get("thumb") or "").strip()

    if not external_uri:
        m_url = re.search(r"https?://[^\s<>()\"']+", str(rec.get("text") or ""))
        if m_url:
            external_uri = m_url.group(0).rstrip(".,;:!?")

    return {
        "image_urls": image_urls,
        "video_playlist": video_playlist,
        "video_thumbnail": video_thumbnail,
        "external_uri": external_uri,
        "external_title": external_title[:180],
        "external_description": external_description[:280],
        "external_thumb": external_thumb,
    }


def run_b07_ocr_for_visitor_comments(
    candidates: List[Dict[str, Any]],
    max_to_scan: int,
) -> Tuple[List[Dict[str, Any]], int, int]:
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    safe_list: List[Dict[str, Any]] = []
    vlm_calls = 0
    dropped_unsafe = 0

    try:
        for idx, item in enumerate(candidates, 1):
            img_urls = list(item.get("image_urls") or [])[:2]
            vid_pl = str(item.get("video_playlist") or "").strip()
            vid_th = str(item.get("video_thumbnail") or "").strip()
            ext_uri = str(item.get("external_uri") or "").strip()
            ext_th = str(item.get("external_thumb") or "").strip()

            if not (img_urls or vid_pl or vid_th or ext_th or ext_uri) or len(safe_list) >= max_to_scan:
                safe_list.append(item)
                continue

            post_dir = OCR_WORK_DIR / f"b25_{idx:03d}"
            sources: List[Any] = []
            labels: List[str] = []

            for i_u, u in enumerate(img_urls[:2], 1):
                sources.append(u)
                labels.append(f"Gambar Pelawat {i_u}")

            if len(sources) < 2 and (vid_pl or vid_th):
                snaps = _b07.extract_video_snapshots_384px(
                    playlist_url=vid_pl,
                    thumbnail_url=vid_th,
                    temp_work_dir=post_dir,
                    max_snapshots=2 - len(sources),
                )
                for vs in snaps:
                    sources.append(vs["source"])
                    labels.append(str(vs.get("label") or "Video Pelawat"))

            if len(sources) < 2 and (ext_th or ext_uri):
                ext_v = _b07.extract_external_link_visual_384px(
                    external_uri=ext_uri,
                    external_thumb=ext_th,
                    temp_work_dir=post_dir,
                )
                if ext_v is not None:
                    sources.append(ext_v["source"])
                    labels.append(str(ext_v.get("label") or "Pautan Pelawat"))

            if not sources:
                shutil.rmtree(post_dir, ignore_errors=True)
                safe_list.append(item)
                continue

            ocr_out = bsky_community_ocr.analyze_post_images_up_to_2(
                image_sources=sources[:2],
                post_caption_hint=str(item.get("comment_text") or "")[:FULL_POST_READ_CHARS],
                temp_work_dir=post_dir,
                auto_unload=False,
                source_labels=labels[:2],
            )
            shutil.rmtree(post_dir, ignore_errors=True)
            vlm_calls += int(ocr_out.get("vlm_calls") or 0)

            if not bool(ocr_out.get("is_safe_to_reply", True)):
                dropped_unsafe += 1
                console.print(f"  [yellow]🚫 Gugur komen @{item['visitor_handle']} (Visual sensitif B07)[/yellow]")
                continue

            ocr_sum = str(ocr_out.get("ocr_summary") or "").strip()
            if ocr_sum:
                item["ocr_summary"] = ocr_sum
                console.print(
                    f"  [cyan]🖼️ Ulasan B07 OCR komen @{item['visitor_handle']} (384px):[/cyan] [white]{ocr_sum}[/white]"
                )
            safe_list.append(item)
    finally:
        try:
            bsky_community_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe_list, vlm_calls, dropped_unsafe


# ==============================================================================
# PENJANA BALASAN PINTAR & UNIK MERENTASI 5-7 POS TERAKHIR (`LLM.RESET()`)
# ==============================================================================
def _load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = cfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(
            model_path=str(model_path),
            n_ctx=4096,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    console.print(f"[yellow]⏳ Memuat turun model dari Hugging Face ({gguf_info['hf_repo_id']})...[/yellow]")
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=4096,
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
        txt = re.sub(r"\b(?:plan|kata|pendapat|pada|untuk|dengan|buat)\s+Min\b", self_ref, txt)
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


def _fit_smart_reply_length(text: str) -> Optional[str]:
    if (
        not text
        or _RE_SENSITIVE_TOPICS.search(text)
        or _RE_NEGATIVE_TOXIC_VIBE.search(text)
        or _RE_JUDGMENT_OR_COMMAND_OUTPUT.search(text)
    ):
        return None
    sliced = text[:REPLY_MAX_CHARS]
    stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if REPLY_MIN_CHARS <= len(cand) <= REPLY_MAX_CHARS and count_graphemes(cand) <= BSKY_SAFE_MAX_GRAPHEMES:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cand
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if len(cand) >= REPLY_MIN_CHARS and count_graphemes(cand) <= BSKY_SAFE_MAX_GRAPHEMES:
            return cand
    if REPLY_MIN_CHARS <= len(text) <= REPLY_MAX_CHARS and text[-1] in ".!?" and count_graphemes(text) <= BSKY_SAFE_MAX_GRAPHEMES:
        return text
    return None


def _build_unique_polite_fallback(
    item: Dict[str, Any],
    self_ref: str,
    gender: str,
    reply_lang: str,
    recent_history: List[Dict[str, str]],
) -> str:
    if reply_lang == "EN":
        options = [
            "Welcome to the thread and thank you so much for stopping by to share your thoughts! Always great hearing perspectives from fellow enthusiasts here—what stands out most to you?",
            "Appreciate you dropping by and saying hello on this post! It is always a pleasure chatting with visitors here, what part of this topic do you enjoy most?",
            "Thank you for taking a moment to chime in and visit the page! Glad this caught your eye—have you had a chance to try something similar lately?",
        ]
    else:
        sapa = "sis" if gender == "WANITA" else ("bro" if gender == "LELAKI" else "rakan")
        options = [
            f"Terima kasih banyak {sapa} kerana sudi singgah menyapa di ruangan komen ni! {self_ref.capitalize()} sangat hargai pandangan yang dikongsikan—bahagian mana yang paling menarik perhatian?",
            f"Selamat datang dan terima kasih sudi berkongsi cerita di pos ni! Seronok bila ada rakan komuniti singgah berbual, ada pengalaman menarik tentang topik ni ke?",
            f"Sangat hargai kesudian {sapa} meluangkan masa singgah dan bertanya di sini! Terima kasih atas sokongan, {self_ref} sentiasa suka bertukar pandangan dengan geng komuniti.",
        ]
    for opt in options:
        if not _is_too_similar_to_recent_posts(opt, recent_history):
            return opt
    return options[0]


def generate_smart_own_post_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    item: Dict[str, Any],
    recent_history: List[Dict[str, str]],
    date_context: str,
    bm_angles: List[str],
    en_angles: List[str],
) -> Tuple[str, str]:
    reply_lang = str(item.get("reply_lang") or "BM")
    self_ref = "I" if reply_lang == "EN" else random.choice(["saya", "min"])
    gender = str(item.get("gender") or "NEUTRAL")
    comment_text = str(item.get("comment_text") or "")[:FULL_POST_READ_CHARS]
    root_post_text = str(item.get("root_post_text") or "")[:FULL_POST_READ_CHARS]
    ocr_summary = str(item.get("ocr_summary") or "").strip()
    catalog_fact = str(item.get("catalog_fact") or "").strip()

    if reply_lang == "EN":
        base_sys = _read_clean_prompt_txt(
            PROMPT_EN_PATH,
            "You are the warm, knowledgeable 35-year-old Malaysian host of '@ps2retro.my'. Welcome the visitor and thank them for commenting.",
        )
        base_sys = base_sys.format(min_chars=REPLY_MIN_CHARS, max_chars=REPLY_MAX_CHARS)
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
            "Anda ialah tuan rumah lelaki Malaysia 35 tahun di '@ps2retro.my'. Alu-alukan pelawat dengan sopan dan ucap terima kasih kerana sudi menyapa.",
        )
        base_sys = base_sys.format(self_ref=self_ref, min_chars=REPLY_MIN_CHARS, max_chars=REPLY_MAX_CHARS)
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

    cat_line = f"\nFakta Katalog Rujukan: {catalog_fact}" if catalog_fact else ""
    ocr_line = f"\nButiran Visual Komen Pelawat (OCR B07): {ocr_summary}" if ocr_summary else ""
    user_prompt = (
        f"Tarikh Semasa: {date_context} | Bahasa Wajib: {reply_lang} | Jantina Pelawat: {gender}\n"
        f"Hantaran Asal Anda (@{BSKY_HANDLE}): \"{root_post_text}\"{cat_line}\n"
        f"Komen / Soalan Pelawat (@{item['visitor_handle']}): \"{comment_text}\"{ocr_line}"
        f"{avoid_block}\n\n"
        f"Dalam <think>...</think>, rancang kata aluan & ucapan terima kasih yang berbeza daripada 5-7 pos terakhir, "
        f"fahami persoalan atau pandangan pelawat berdasarkan konteks pos asal, dan susun jawapan yang sopan, bijak, "
        f"serta semula jadi dalam bahasa {reply_lang}. Kemudian tulis 1-2 ayat balasan ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara):"
    )

    for attempt in range(1, 6):
        if hasattr(llm, "reset"):
            llm.reset()

        temp_adj = min(0.58, float(mood["temperature"]) + (0.03 * (attempt - 1)))
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": round(temp_adj, 2),
            "top_p": float(mood["top_p"]),
            "top_k": int(mood["top_k"]),
            "repeat_penalty": float(mood["repeat_penalty"]),
            "max_tokens": REPLY_MAX_TOKENS,
        }
        try:
            resp: Any = llm.create_chat_completion(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            resp = llm.create_chat_completion(**call_kwargs)

        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = _clean_smart_host_reply(raw_out, self_ref=self_ref, gender=gender, reply_lang=reply_lang)
        fitted = _fit_smart_reply_length(cleaned)
        if fitted and not _is_too_similar_to_recent_posts(fitted, recent_history):
            return fitted, self_ref

    return _build_unique_polite_fallback(item, self_ref=self_ref, gender=gender, reply_lang=reply_lang, recent_history=recent_history), self_ref


# ==============================================================================
# KLIEN BLUESKY AT PROTOCOL (IMBAS KOMEN PELAWAT PADA POS SENDIRI SAHAJA)
# ==============================================================================
def _parse_iso_age_days(iso_str: str, now_utc: datetime) -> Optional[float]:
    if not iso_str:
        return None
    try:
        cleaned = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 86400.0
    except Exception:
        return None


class BlueskyOwnPostSmartClient:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.did: str = ""
        self.access_jwt: str = ""
        self.user_pds: str = BSKY_PDS_DEFAULT
        self.scanned_own_posts = 0
        self.raw_visitor_comments_seen = 0
        self.skipped_already_replied_in_thread = 0

    def login(self) -> None:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({resp.status_code}): {json.dumps(data)}")

        self.did = str(data["did"])
        self.access_jwt = str(data["accessJwt"])
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.user_pds = str(svc["serviceEndpoint"]).rstrip("/")
                break

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.access_jwt}"}

    def collect_unreplied_visitor_comments(
        self,
        *,
        replied_comment_uris: Set[str],
        visitor_counts_24h: Dict[str, int],
        max_candidates: int = 24,
    ) -> List[Dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        candidates: List[Dict[str, Any]] = []
        seen_comment_uris: Set[str] = set()
        session_visitor_counts: Dict[str, int] = dict(visitor_counts_24h)
        root_uris_to_inspect: List[str] = []

        try:
            resp = requests.get(
                f"{self.user_pds}/xrpc/app.bsky.feed.getAuthorFeed",
                headers=self._headers(),
                params={"actor": self.did, "limit": 30, "filter": "posts_no_replies"},
                timeout=20,
            )
            if resp.status_code == 200:
                for f_item in resp.json().get("feed") or []:
                    if f_item.get("reason"):
                        continue
                    p_obj = f_item.get("post") or {}
                    p_uri = str(p_obj.get("uri") or "")
                    if p_uri and p_uri not in root_uris_to_inspect:
                        root_uris_to_inspect.append(p_uri)
        except Exception:
            pass

        try:
            n_resp = requests.get(
                f"{self.user_pds}/xrpc/app.bsky.notification.listNotifications",
                headers=self._headers(),
                params={"limit": 40},
                timeout=20,
            )
            if n_resp.status_code == 200:
                for notif in n_resp.json().get("notifications") or []:
                    if str(notif.get("reason") or "") != "reply":
                        continue
                    rec = notif.get("record") or {}
                    rep_ref = rec.get("reply") or {}
                    root_u = str((rep_ref.get("root") or {}).get("uri") or "")
                    if root_u.startswith(f"at://{self.did}/") and root_u not in root_uris_to_inspect:
                        root_uris_to_inspect.append(root_u)
        except Exception:
            pass

        for root_uri in root_uris_to_inspect[:30]:
            if len(candidates) >= max_candidates:
                break
            try:
                t_resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.getPostThread",
                    headers=self._headers(),
                    params={"uri": root_uri, "depth": 6, "parentHeight": 0},
                    timeout=20,
                )
                if t_resp.status_code != 200:
                    continue
                thread_root = t_resp.json().get("thread") or {}
                if str(thread_root.get("$type") or "") != "app.bsky.feed.defs#threadViewPost":
                    continue

                root_post = thread_root.get("post") or {}
                r_uri = str(root_post.get("uri") or "")
                r_cid = str(root_post.get("cid") or "")
                r_author_did = str((root_post.get("author") or {}).get("did") or "")
                if not r_uri or not r_cid or r_author_did != self.did:
                    continue

                self.scanned_own_posts += 1
                root_rec = root_post.get("record") or {}
                root_text = re.sub(r"\s+", " ", str(root_rec.get("text") or "")).strip()
                root_ref = {"uri": r_uri, "cid": r_cid}

                def _walk_replies(nodes: List[Dict[str, Any]], parent_context_text: str) -> None:
                    for node in nodes:
                        if len(candidates) >= max_candidates:
                            return
                        if str(node.get("$type") or "") != "app.bsky.feed.defs#threadViewPost":
                            continue
                        c_post = node.get("post") or {}
                        c_uri = str(c_post.get("uri") or "")
                        c_cid = str(c_post.get("cid") or "")
                        c_author = c_post.get("author") or {}
                        c_did = str(c_author.get("did") or "")
                        c_handle = str(c_author.get("handle") or "")
                        c_disp = str(c_author.get("displayName") or "")
                        c_rec = c_post.get("record") or {}
                        c_text = re.sub(r"\s+", " ", str(c_rec.get("text") or "")).strip()
                        child_nodes = list(node.get("replies") or [])

                        if c_did == self.did:
                            _walk_replies(child_nodes, c_text or parent_context_text)
                            continue

                        self.raw_visitor_comments_seen += 1

                        already_answered_by_us = any(
                            str(((ch.get("post") or {}).get("author") or {}).get("did") or "") == self.did
                            for ch in child_nodes
                            if str(ch.get("$type") or "") == "app.bsky.feed.defs#threadViewPost"
                        )
                        if already_answered_by_us:
                            self.skipped_already_replied_in_thread += 1
                            _walk_replies(child_nodes, c_text or parent_context_text)
                            continue

                        if (
                            c_uri
                            and c_cid
                            and c_uri not in replied_comment_uris
                            and c_uri not in seen_comment_uris
                            and session_visitor_counts.get(c_did, 0) < MAX_REPLIES_PER_VISITOR_24H
                        ):
                            created_at = str(c_rec.get("createdAt") or c_post.get("indexedAt") or "")
                            age_days = _parse_iso_age_days(created_at, now_utc)
                            if age_days is not None and 0 <= age_days <= MAX_COMMENT_AGE_DAYS:
                                blob_check = f"{c_handle} {c_disp} {c_text}"
                                if not _RE_SENSITIVE_TOPICS.search(blob_check) and not _RE_NEGATIVE_TOXIC_VIBE.search(blob_check):
                                    media_b = _extract_media_bundle(c_post, c_rec)
                                    has_any_media = bool(
                                        media_b["image_urls"]
                                        or media_b["video_playlist"]
                                        or media_b["video_thumbnail"]
                                        or media_b["external_thumb"]
                                        or media_b["external_uri"]
                                    )
                                    clean_no_mentions = re.sub(r"@[A-Za-z0-9._-]+", " ", c_text).strip()
                                    if len(clean_no_mentions) >= 2 or has_any_media:
                                        seen_comment_uris.add(c_uri)
                                        session_visitor_counts[c_did] = session_visitor_counts.get(c_did, 0) + 1
                                        reply_lang = detect_visitor_reply_language(c_text, root_text)
                                        gender = detect_visitor_gender(c_handle, c_disp, c_text)
                                        cat_fact = lookup_catalog_fact_readonly(root_text, c_text)
                                        candidates.append(
                                            {
                                                "comment_uri": c_uri,
                                                "comment_cid": c_cid,
                                                "root_post_uri": r_uri,
                                                "root_ref": root_ref,
                                                "parent_ref": {"uri": c_uri, "cid": c_cid},
                                                "visitor_did": c_did,
                                                "visitor_handle": c_handle,
                                                "visitor_display_name": c_disp,
                                                "gender": gender,
                                                "reply_lang": reply_lang,
                                                "age_days": round(age_days, 2),
                                                "root_post_text": root_text[:FULL_POST_READ_CHARS],
                                                "comment_text": c_text[:FULL_POST_READ_CHARS],
                                                "catalog_fact": cat_fact,
                                                "image_urls": media_b["image_urls"],
                                                "video_playlist": media_b["video_playlist"],
                                                "video_thumbnail": media_b["video_thumbnail"],
                                                "external_uri": media_b["external_uri"],
                                                "external_thumb": media_b["external_thumb"],
                                                "ocr_summary": "",
                                            }
                                        )

                        _walk_replies(child_nodes, c_text or parent_context_text)

                _walk_replies(list(thread_root.get("replies") or []), root_text)
            except Exception:
                continue
            time.sleep(0.10)

        candidates.sort(key=lambda x: x["age_days"])
        return candidates[:max_candidates]

    def post_reply(
        self,
        *,
        reply_text: str,
        root_ref: Dict[str, str],
        parent_ref: Dict[str, str],
        reply_lang: str = "BM",
    ) -> str:
        if count_graphemes(reply_text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Balasan melebihi 300 grapheme ({count_graphemes(reply_text)}).")

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": reply_text,
            "langs": ["en"] if reply_lang == "EN" else ["ms"],
            "createdAt": now_z,
            "reply": {
                "root": root_ref,
                "parent": parent_ref,
            },
        }
        facets = build_bluesky_facets(reply_text)
        if facets:
            record_obj["facets"] = facets

        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers=self._headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": record_obj,
            },
            timeout=30,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal hantar balasan Bluesky ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])


# ==============================================================================
# ORKESTRATOR UTAMA CLI (`B25`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="B25: Enjin Balasan Pintar Komen Pelawat di Pos Sendiri Bluesky (Prompts .txt + B07 OCR)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Bluesky.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per run (lalai: 8).")
    parser.add_argument("--delay", type=float, default=14.0, help="Jeda purata (saat) antara setiap balasan (lalai: 14.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(MAX_CLI_REPLY_LIMIT, int(args.limit)))
    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    date_ctx = build_malaysia_date_context(now_myt)
    run_env = "GITHUB_ACTIONS" if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else "LOCAL_WSL"

    store = BskyOwnPostReplyStore(OWN_POST_REPLIES_DB_PATH)
    replied_comment_uris = store.get_replied_comment_uris()
    visitor_counts_24h = store.get_visitor_reply_counts_24h()
    last_mood_id = store.get_last_mood_id()
    recent_history = store.get_recent_replies_across_last_posts(max_posts=RECENT_POSTS_UNIQUENESS_WINDOW, max_rows=35)
    bm_angles, en_angles = load_b25_welcome_angles(WELCOME_ANGLES_PATH)

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: BALASAN PINTAR DI POS SENDIRI BLUESKY (B25)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Prompts: live-engine-bsky/prompts/*.txt\n"
            f"Sasaran: Max {target_replies} Balasan Pelawat (Rumpun Melayu->BM / Lain->EN | Unik 5-7 Pos | DB: {OWN_POST_REPLIES_DB_PATH.name})[/dim]",
            border_style="cyan",
        )
    )

    client = BlueskyOwnPostSmartClient(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    client.login()

    with console.status("[bold cyan]Mengimbas komen pelawat & pengikut pada pos @ps2retro.bsky.social...[/bold cyan]"):
        raw_candidates = client.collect_unreplied_visitor_comments(
            replied_comment_uris=replied_comment_uris,
            visitor_counts_24h=visitor_counts_24h,
            max_candidates=max(24, target_replies * 3),
        )

    console.print(
        f"[cyan]🔎 Imbasan Pos Sendiri Selesai: {client.scanned_own_posts} pos induk disemak | "
        f"Komen pelawat ditemui: {client.raw_visitor_comments_seen} | "
        f"Sudah dibalas dalam thread: {client.skipped_already_replied_in_thread} | "
        f"Layak belum dibalas: [bold]{len(raw_candidates)}[/bold][/cyan]"
    )

    candidates, ocr_calls, dropped_visual = run_b07_ocr_for_visitor_comments(
        candidates=raw_candidates,
        max_to_scan=target_replies + 4,
    )

    sent_rows: List[Dict[str, str]] = []
    if candidates:
        llm = _load_qwen_llm()
        mood_cursor = 0
        if last_mood_id:
            for i, m in enumerate(B25_4_MOOD_PRESETS):
                if m["mood_id"] == last_mood_id:
                    mood_cursor = (i + 1) % len(B25_4_MOOD_PRESETS)
                    break

        try:
            for item in candidates:
                if len(sent_rows) >= target_replies:
                    break
                c_uri = item["comment_uri"]
                if c_uri in replied_comment_uris:
                    continue

                chosen_mood = B25_4_MOOD_PRESETS[mood_cursor % len(B25_4_MOOD_PRESETS)]
                mood_cursor += 1

                reply_txt, used_pronoun = generate_smart_own_post_reply_stateless(
                    llm=llm,
                    mood=chosen_mood,
                    item=item,
                    recent_history=recent_history,
                    date_context=date_ctx,
                    bm_angles=bm_angles,
                    en_angles=en_angles,
                )
                if not reply_txt:
                    continue

                reply_uri = "DRY_RUN"
                if not args.dry_run:
                    try:
                        reply_uri = client.post_reply(
                            reply_text=reply_txt,
                            root_ref=item["root_ref"],
                            parent_ref=item["parent_ref"],
                            reply_lang=item["reply_lang"],
                        )
                    except Exception as p_exc:
                        console.print(f"  [yellow]⚠️ Gagal hantar balasan ke @{item['visitor_handle']}: {p_exc}[/yellow]")
                        if "429" in str(p_exc) or "RateLimit" in str(p_exc):
                            break
                        continue

                    store.save_reply(
                        comment_uri=c_uri,
                        root_post_uri=item["root_post_uri"],
                        visitor_did=item["visitor_did"],
                        visitor_handle=item["visitor_handle"],
                        reply_lang=item["reply_lang"],
                        mood_id=chosen_mood["mood_id"],
                        opener_prefix=_extract_opener_prefix(reply_txt, words_count=4),
                        reply_text=reply_txt,
                        reply_uri=reply_uri,
                        replied_epoch=now_epoch,
                        replied_at_iso=now_myt.isoformat(),
                    )

                replied_comment_uris.add(c_uri)
                recent_history.insert(
                    0,
                    {
                        "opener_prefix": _extract_opener_prefix(reply_txt, words_count=4),
                        "reply_text": reply_txt,
                        "reply_lang": item["reply_lang"],
                    },
                )

                sent_rows.append(
                    {
                        "no": str(len(sent_rows) + 1),
                        "visitor": f"@{item['visitor_handle']}",
                        "lang": item["reply_lang"],
                        "gender": item["gender"],
                        "mood": chosen_mood["mood_id"],
                        "chars": str(len(reply_txt)),
                        "comment_preview": item["comment_text"][:55],
                        "reply_text": reply_txt,
                        "reply_uri": reply_uri,
                    }
                )
                console.print(
                    f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{item['visitor_handle']} "
                    f"[{item['reply_lang']} | {item['gender']}] ({chosen_mood['mood_id']} | '{used_pronoun}' | {len(reply_txt)} aks):[/green] {reply_txt}"
                )

                if not args.dry_run and len(sent_rows) < target_replies:
                    time.sleep(max(6.0, args.delay + random.uniform(-2.0, 4.0)))
        finally:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
    else:
        console.print("[dim]ℹ️ Tiada komen pelawat baharu yang belum dibalas pada pos sendiri setakat ini (LLM tidak perlu dimuatkan).[/dim]")

    tbl = Table(
        title=f"Ringkasan Balasan Pintar Pos Sendiri B25 ({len(sent_rows)}/{target_replies})",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Pelawat", style="cyan")
    tbl.add_column("Bahasa", style="blue")
    tbl.add_column("Jantina", style="green")
    tbl.add_column("Mood", style="magenta")
    tbl.add_column("Aks", justify="right")
    tbl.add_column("Teks Balasan Tuan Rumah", style="white")
    for r in sent_rows:
        tbl.add_row(r["no"], r["visitor"], r["lang"], r["gender"], r["mood"], r["chars"], r["reply_text"])
    console.print(tbl)

    report = {
        "status": "DRY_RUN" if args.dry_run else "COMPLETED",
        "run_at_iso": now_myt.isoformat(),
        "date_context": date_ctx,
        "run_env": run_env,
        "scanned_own_posts": client.scanned_own_posts,
        "raw_visitor_comments_seen": client.raw_visitor_comments_seen,
        "skipped_already_replied_in_thread": client.skipped_already_replied_in_thread,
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


if __name__ == "__main__":
    sys.exit(main())
