#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN SEMBANG BALAS KOMUNITI BLUESKY (B24)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B24_bsky_malaysia_community_reply.py
#
# FUNGSI UTAMA:
# 1. Penjanaan Kata Kunci Dinamik LLM (`THINKING` 5000 Token + Retry 5x `llm.reset()`):
#    - Mengimport benih sub-topik rawak dari `prompts/b24_micro_topics.txt`
#      (Micro-Topic Roulette), menggabungkan Angle Shifting (objek, aktiviti,
#      momen positif) + 25%-30% frasa Manglish/slanga santai Malaysia menggunakan
#      konteks Hari & Bulan sahaja (tanpa jam cron 1:30/3:30 pagi).
#    - Tapisan pertindihan 3 hari pada Upstash Redis & Vector + tetingkap 100 kata
#      kunci terkini daripada `search_keyword_history` (arkib sehingga 10,000 rekod).
# 2. Carian Kolam Luas (>= 100 Pos Layak, Nisbah 60% Bahasa Melayu : 40% English):
#    - Menyusun giliran 3 BM : 2 EN supaya balasan BM kekal antara 50% hingga 70%.
#    - Menggugurkan pos/gambar sensitif, bahasa Eropah bukan sasaran, serta bot iklan.
# 3. Modul OCR Khusus B07 (`B07_bsky_community_vision_ocr.py`):
#    - Maksimum 2 gambar / snapshot @ 384px (1 gambar per panggilan VLM stateless `llm.reset()`,
#      `max_tokens=1000`, tanpa thinking `/no_think`), menyokong snapshot video (max 1 video ->
#      2 snapshot @ 384px) serta bacaan cerita dan snapshot kad pautan luaran.
# 4. Persona Lelaki Malaysia 35 Tahun yang Neutral, Berpengetahuan & Beradab:
#    - Mengulas secara neutral tentang isu yang diceritakan atau pengetahuan am berkaitan
#      tanpa membangkang/membantah/mengeji penulis dan tanpa mempromosikan PS2 pada pos
#      bukan gaming (`"saya"` / `"min"` untuk BM; santai untuk EN).
# 5. 4 Mood Penalaan Stabil (`temp=0.30` - `0.52`) + `THINKING` 2500 Token (`llm.reset()`).
# 6. Rekod Eksklusif: Baca & tulis hanya pada `data/ps2_bsky_community_replies.db`.
# ==============================================================================

import argparse
import gc
import hashlib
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
from urllib.parse import urlparse

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ==============================================================================
# KONFIGURASI LALUAN, PERSEKITARAN & PEMUATAN MODUL B24
# ==============================================================================
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
PROMPTS_DIR = CURRENT_DIR / "prompts"
MICRO_TOPICS_TXT_PATH = PROMPTS_DIR / "b24_micro_topics.txt"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"
OCR_WORK_DIR = TEMP_DIR / "b24_b07_ocr_run"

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

_x04: Any = None
_x05: Any = None
for _mod_name in ("X04_redis_sharded", "X05_vector_sharded"):
    try:
        _m = _load_module(_mod_name, LIVE_ENGINE_01_DIR / f"{_mod_name}.py")
        _ldb = getattr(_m, "ledger_db", None)
        if _ldb is not None and hasattr(_ldb, "record_account_activity"):
            _ldb.record_account_activity = lambda *a, **kw: None
        if _mod_name == "X04_redis_sharded":
            _x04 = _m
        elif _mod_name == "X05_vector_sharded":
            _x05 = _m
    except Exception:
        pass

REPLIES_DB_PATH = DATA_DIR / "ps2_bsky_community_replies.db"
DISCOVERY_DB_READONLY_PATH = DATA_DIR / "ps2_bsky_malaysia_discovery.db"
LAST_REPORT_JSON = TEMP_DIR / "b24_last_community_reply_report.json"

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

DEFAULT_REPLY_LIMIT = 20
MAX_CLI_REPLY_LIMIT = 60
MAX_POST_AGE_DAYS = 7.0
AUTHOR_COOLDOWN_DAYS = 5
FULL_POST_READ_CHARS = 300
REPLY_MIN_CHARS = 95
REPLY_MAX_CHARS = 210
BSKY_SAFE_MAX_GRAPHEMES = 285
BSKY_HARD_PROTOCOL_LIMIT = 300
REPLY_MAX_TOKENS = 2500

# Konfigurasi Penjanaan Kata Kunci Fasa 0 (THINKING 5000 Token + Retry 5x)
KW_GEN_MAX_TOKENS = 5000
KW_GEN_MAX_RETRIES = 5
KW_GEN_TEMPS: Tuple[float, ...] = (0.38, 0.42, 0.45, 0.40, 0.44)
KW_TARGET_BM_DYNAMIC = 14
KW_TARGET_EN_DYNAMIC = 8
KW_ACTIVE_FILTER_WINDOW = 100
KW_ARCHIVE_MAX_ROWS = 10000
KW_DEDUP_DAYS = 3
KW_REDIS_TTL_SECONDS = KW_DEDUP_DAYS * 86400
KW_VECTOR_NAMESPACE = "b24_kw_3d"
KW_VECTOR_SIMILARITY_THRESHOLD = 0.86

TARGET_POOL_MINIMUM = 120
BM_SHARE_RATIO = 0.60
EN_SHARE_RATIO = 0.40

PUBLIC_DISCOVER_FEEDS: Tuple[str, ...] = (
    "at://did:plc:z72i7hdynmk6r22z27h6tvur/app.bsky.feed.generator/whats-hot",
)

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
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (THINKING AKTIF, 2500 TOKEN)
# ==============================================================================
B24_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_SANTAI_BERFAKTA",
        "label": "Mood 1 :: Santai, Neutral & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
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
        "enable_thinking": True,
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
        "enable_thinking": True,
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
        "enable_thinking": True,
        "instruction": (
            "Gaya lelaki dewasa 35 tahun yang berpengetahuan luas tentang perkembangan teknologi, sains, "
            "sukan, budaya, dan kehidupan harian. Berikan ulasan bernas yang selari dengan konteks pos penulis."
        ),
    },
]

# ==============================================================================
# 2. BANK CARIAN KOMUNITI BAHASA MELAYU (60%) & BAHASA INGGERIS CERIA (40%)
# ==============================================================================
MALAY_COMMUNITY_SEARCH_QUERIES: List[Tuple[str, str]] = [
    ("rakit pc", "TECH_KOMPUTER_BM"),
    ("pc gaming", "TECH_KOMPUTER_BM"),
    ("laptop", "TECH_KOMPUTER_BM"),
    ("teknologi", "TECH_KOMPUTER_BM"),
    ("gajet", "TECH_KOMPUTER_BM"),
    ("ai", "TECH_KOMPUTER_BM"),
    ("linux", "TECH_KOMPUTER_BM"),
    ("telefon", "TECH_KOMPUTER_BM"),
    ("main game", "GAMING_HOBI_BM"),
    ("layan game", "GAMING_HOBI_BM"),
    ("konsol", "GAMING_HOBI_BM"),
    ("ps5", "GAMING_HOBI_BM"),
    ("ps4", "GAMING_HOBI_BM"),
    ("game retro", "GAMING_HOBI_BM"),
    ("steam", "GAMING_HOBI_BM"),
    ("shopee", "PENIAGA_PARCEL_BM"),
    ("lazada", "PENIAGA_PARCEL_BM"),
    ("parcel", "PENIAGA_PARCEL_BM"),
    ("peniaga kecil", "PENIAGA_PARCEL_BM"),
    ("ready stock", "PENIAGA_PARCEL_BM"),
    ("preloved", "PENIAGA_PARCEL_BM"),
    ("bundle", "PENIAGA_PARCEL_BM"),
    ("badminton", "SUKAN_DUNIA_BM"),
    ("bola sepak", "SUKAN_DUNIA_BM"),
    ("harimau malaya", "SUKAN_DUNIA_BM"),
    ("jdt", "SUKAN_DUNIA_BM"),
    ("liga super", "SUKAN_DUNIA_BM"),
    ("formula 1", "SUKAN_DUNIA_BM"),
    ("sepang", "SUKAN_DUNIA_BM"),
    ("sains", "ISU_DUNIA_BM"),
    ("angkasa", "ISU_DUNIA_BM"),
    ("sejarah", "ISU_DUNIA_BM"),
    ("filem", "HIBURAN_BM"),
    ("anime", "HIBURAN_BM"),
    ("buku", "HIBURAN_BM"),
    ("nasi lemak", "MAKANAN_HARIAN_BM"),
    ("roti canai", "MAKANAN_HARIAN_BM"),
    ("mamak", "MAKANAN_HARIAN_BM"),
    ("nasi kandar", "MAKANAN_HARIAN_BM"),
    ("teh tarik", "MAKANAN_HARIAN_BM"),
    ("kopi", "MAKANAN_HARIAN_BM"),
    ("sarapan", "MAKANAN_HARIAN_BM"),
    ("makan malam", "MAKANAN_HARIAN_BM"),
    ("kucing", "HAIWAN_HARIAN_BM"),
    ("oyen", "HAIWAN_HARIAN_BM"),
    ("kereta", "AUTOMOTIF_HARIAN_BM"),
    ("myvi", "AUTOMOTIF_HARIAN_BM"),
    ("korang", "SEMBANG_HARIAN_BM"),
    ("lepak", "SEMBANG_HARIAN_BM"),
    ("balik kerja", "SEMBANG_HARIAN_BM"),
    ("hujung minggu", "SEMBANG_HARIAN_BM"),
    ("cuti", "SEMBANG_HARIAN_BM"),
    ("ngopi", "SEMBANG_HARIAN_BM"),
]

CHEERFUL_ENGLISH_SEARCH_QUERIES: List[Tuple[str, str]] = [
    ("space exploration", "WORLD_SCIENCE_EN"),
    ("astronomy", "WORLD_SCIENCE_EN"),
    ("artificial intelligence", "WORLD_TECH_EN"),
    ("open source", "WORLD_TECH_EN"),
    ("desk setup", "WORLD_TECH_EN"),
    ("mechanical keyboard", "WORLD_TECH_EN"),
    ("indie game", "GAMING_EN"),
    ("retro handheld", "GAMING_EN"),
    ("morning coffee", "HAPPY_DAILY_EN"),
    ("weekend vibes", "HAPPY_DAILY_EN"),
    ("cute cat", "HAPPY_DAILY_EN"),
    ("book recommendation", "CULTURE_EN"),
    ("photography", "CULTURE_EN"),
    ("cooking", "HAPPY_DAILY_EN"),
]

BIGTECH_OFFICIAL_HANDLES: Tuple[str, ...] = (
    "google.com", "google.bsky.social", "nvidia.com", "nvidia.bsky.social",
    "amd.com", "microsoft.com", "openai.com", "anthropic.com", "huggingface.co",
    "linux.org", "steampowered.com", "playstation.com", "nasa.gov",
)

MALAY_SWEEP_TERMS: Tuple[str, ...] = (
    "aku", "tak", "nak", "dah", "korang", "weh", "macam", "kena",
    "buat", "balik", "kerja", "makan", "hari", "orang", "memang",
    "rumah", "beli", "layan", "sembang", "pagi", "malam", "petang",
    "sedap", "penat", "syok", "padu", "geng", "lepak", "baru", "tahun",
)

MALAY_CORE_WORDS: Tuple[str, ...] = (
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
    "pun", "pulak", "weh", "wei", "alhamdulillah",
    "satu", "dua", "tiga", "kali", "lebih", "kurang", "bekerja", "desak",
    "keras", "menuju", "bulan", "tahun", "minggu", "dunia", "negara", "rakyat",
    "masyarakat", "hidup", "hati", "diri", "ilmu", "belajar", "faham", "tahu",
    "lihat", "tengok", "dengar", "baca", "tulis", "cerita", "kisah", "berita",
    "baru", "baharu", "lama", "besar", "kecil", "tinggi", "rendah", "cepat",
    "lambat", "ramai", "sedikit", "semua", "setiap", "antara", "tanpa", "supaya",
    "agar", "ketika", "semasa", "selepas", "sebelum", "bersama", "terhadap",
    "melalui", "mengenai", "secara", "amat", "terlalu", "cukup", "masih",
    "sedang", "telah", "bakal", "mungkin", "pasti", "tentu", "sahaja", "saja",
    "lagi", "pula", "serta", "namun", "tetapi", "merupakan", "adalah", "ialah",
)

MY_LOCATION_CULTURE_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "johor bahru", "penang",
    "pulau pinang", "sabah", "sarawak", "perak", "kedah", "kelantan",
    "terengganu", "pahang", "melaka", "negeri sembilan", "putrajaya",
    "cyberjaya", "shah alam", "petaling jaya", "subang", "cheras", "kajang",
    "bangi", "puchong", "ipoh", "kuantan", "kuching", "kota kinabalu",
    "ringgit", "myr", "nasi lemak", "teh tarik", "roti canai", "mamak",
    "nasi kandar", "harimau malaya", "jdt", "myvi", "bezza", "axia",
    "perodua", "korang", "geng", "kena sidai", "balik kerja",
    "duitnow", "touch n go", "shopee malaysia", "lazada malaysia",
)

# ==============================================================================
# PENAPIS BAHASA ASING, BOT IKLAN & ISU SENSITIF (GUGUR TERUS JIKA DIKESAN)
# ==============================================================================
_RE_ENGLISH_FUNCTION_WORDS = re.compile(
    r"\b(?:the|and|with|for|from|this|that|these|those|have|has|had|was|were|are|you|your|their|our|just|like|what|when|where|how|why|into|about|which)\b",
    re.IGNORECASE,
)

_RE_ROMANCE_EURO_WORDS = re.compile(
    r"\b(?:"
    r"correo|seguro|cifrado|para|empresas|guía|guia|leer|hola|gracias|buenos|noches|tardes|usted|quiero|tengo|cuando|donde|"
    r"letras|escolhidas|foram|você|não|muito|obrigado|entrega|frete|promoção|cupom|desconto|também|melhor|los|las|con|por|este|esta|"
    r"compre\s+aqui|vendido\s+por|mercado\s+livre|garanta\s+o\s+seu|"
    r"mentre|sòl|tracti|com|una|mercaderia|més|valor|tota|millora|espai|públic|pagada|amb|els|impostos|tothom|serà|pels|rendistes|recuperem|"
    r"bonjour|merci|avec|pour|dans|sur|les|des|une|est|sont|vous|nous|fait|bien|tout|plus|mais|ou|joueur|visite|neuve|bonplan|"
    r"das|die|der|und|für|fur|mit|uhr|bereit|wochenende|schaltet|ein|unter|nacht|schwärmer|schwarmer|"
    r"het|een|van|voor|naar|maar|niet|zijn|wordt|deelstaat|stemmen|geen|heeft|uit|bij|eerste|stemming"
    r")\b",
    re.IGNORECASE,
)

_RE_BOT_SPAM_OR_JOB_POSTS = re.compile(
    r"(?:r\$\s?\d|€\s?\d|botvaro\.com|lupagrupos\.com|educativ\.net/jobs|\b(?:"
    r"kickban|banned\s+by|live\s+stream\s+fire\s+today|we're\s+hiring|tnf\s+job|last\s+20\s+restocks|affiliate\s+links"
    r")\b)",
    re.IGNORECASE,
)

_RE_SENSITIVE_TOPICS = re.compile(
    r"\b(?:"
    r"kemalangan|nahas|langgar|terbabas|rempuh|cedera|kecederaan|ambulans|kecemasan|"
    r"banjir\s+besar|tanah\s+runtuh|kebakaran|terbakar|gempa|tsunami|lemas|hanyut|hilang\s+di\s+laut|"
    r"accident|fatal\s+crash|earthquake|wildfire|mass\s+shooting|disaster|"
    r"meninggal|maut|mati|kematian|bunuh|dibunuh|membunuh|jenazah|kubur|pengebumian|"
    r"takziah|alfatihah|al-fatihah|tragedi|terkorban|arwah|allahyarham|allahyarhamah|"
    r"murder|suicide|funeral|passed\s+away|rest\s+in\s+peace|rip\b|"
    r"kanser|cancer|icu|kritikal|tenat|bedah|pembedahan|hospital|wad|strok|jantung\s+terhenti|"
    r"menstruasi|haid|sakit\s+perut|sakit\s+dada|demam\s+panas|kemurungan|murung|tertekan|sendirian|kesunyian|menangis|nangis|depressed|depression|"
    r"politik|politics|politician|pmx|anwar|rafizi|zahid|muhyiddin|hadi|sanusi|syed\s+saddiq|anthony\s+loke|hannah\s+yeoh|fahmi\s+fadzil|"
    r"najib|mahathir|tun\s+m|khairy|kj|nurul\s+izzah|azmin|ismail\s+sabri|sabri\s+yaakob|trump|biden|epstein|"
    r"parlimen|parliament|dewan\s+rakyat|dewan\s+negara|pilihan\s*raya|election|prk|pru|undi|pengundi|kerajaan|pembangkang|"
    r"parti|umno|pas|dap|pkr|bersatu|amanah|pejuang|muda|pn|ph|bn|gps|grs|madani|menteri|kabinet|"
    r"demonstrasi|protes|protest|rusuhan|riot|mogok|boikot|boycott|subsidi|cukai|sst|gst|kwsp|lhdn|bank\s+negara|"
    r"jenayah|crime|polis|police|pdrm|mahkamah|court|hakim|peguam|pendakwa|rasuah|corruption|sprm|dadah|drugs|ganja|syabu|"
    r"rompak|samun|curi|pencuri|rogol|rape|cabul|liwat|penjara|prison|siasatan|ditahan|tangkapan|suspek|"
    r"kes\s+bunuh|kes\s+rogol|scam|scammer|tipu|penipuan|pukul|gaduh|pergaduhan|buli|"
    r"gaza|palestin|palestine|israel|hamas|idf|ukraine|rusia|russia|perang|peperangan|war\b|bom|bomb|letupan|"
    r"serangan|keganasan|pengganas|terrorist|bunuh\s+diri|perkauman|rasis|racist|fitnah|murtad|sesat|kafir|"
    r"kristian|christian|jesus|bible|gereja|church|yahudi|jewish|hindu|buddha|syiah|wahabi|debat\s+agama|"
    r"nsfw|18\+|porn|porno|lucah|bogel|nude|nudity|colmek|tetek|puki|pantat|kongkek|seks|sex\b|pelacur|prostitut\w*|"
    r"escort|escorts|adult\s+companionship|incall|outcall|call\s*girl|sugar\s*baby|sugar\s*daddy|onlyfans|"
    r"slot|gacor|rtp|toto|parlay|judi|perjudian|gambling|kasino|casino|along|pinjaman\s+wang"
    r")\b",
    re.IGNORECASE,
)

_RE_NEGATIVE_TOXIC_VIBE = re.compile(
    r"\b(?:"
    r"babi|bodoh|bangang|sial|celaka|bangsat|anjing|pukimak|lancau|kimak|sundal|"
    r"fuck\w*|shit\w*|bitch\w*|asshole|bastard|stfu|gtfo|kill\s+yourself|kys\b|hate\s+my\s+life"
    r")\b",
    re.IGNORECASE,
)

_RE_RELIGIOUS_SHARING = re.compile(
    r"\b(?:solat|doa|ibadah|zikir|mengaji|quran|al-quran|masjid|surau|tuhan|allah|nabi|rasul|syukur|berkat|amalan)\b",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"["
    r"\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0\u1EA0-\u1EF9"
    r"\u00C3\u00E3\u00D5\u00F5\u00C7\u00E7\u00D1\u00F1"
    r"\u011E\u011F\u015E\u015F\u0130\u0131"
    r"\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF"
    r"\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF"
    r"]"
)

_RE_ID_AND_FOREIGN_BLOCK = re.compile(
    r"(?:(?:sepdum|jodat|dutogo|shopee\.com\.br|johorescortsangels)\b|\b(?:"
    r"tarif\s+seksyen|lebihan\s+pengeluaran|wakil\s+perdagangan\s+as|menfess"
    r")\b)",
    re.IGNORECASE,
)

_RE_BOT_OR_NEWS_HANDLE = re.compile(
    r"(?:brid\.gy|netasgard|bot\b|rss\b|ofertas\b|escort|kicknews|news-flows)",
    re.IGNORECASE,
)

_RE_SOURCE_IS_GAMING = re.compile(
    r"\b(?:ps1|ps2|ps3|ps4|ps5|playstation|xbox|nintendo|switch|steam|game|games|gaming|gamer|konsol|console|retro|dualshock|dualsense|handheld|anbernic|miyoo|zelda|rpg|esports|indie\s+game)\b",
    re.IGNORECASE,
)

_RE_UNSOLICITED_GAMING_PROMO = re.compile(
    r"\b(?:ps2|ps1|ps3|ps4|ps5|playstation|dualshock|retro\s+gaming|game\s+retro)\b",
    re.IGNORECASE,
)

_RE_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b", re.IGNORECASE)
_RE_MY_SIG = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MY_LOCATION_CULTURE_SIGNALS) + r")\b", re.IGNORECASE)

# ==============================================================================
# PENGESANAN JANTINA PENULIS & PEMBERSIH AYAT BALASAN
# ==============================================================================
MALE_INDICATORS: Tuple[str, ...] = (
    "muhammad", "mohd", "muhd", "ahmad", "amir", "amirul", "hafiz", "hafizul",
    "syafiq", "azlan", "faiz", "faizal", "haziq", "irfan", "rizal", "zulkifli",
    "hakim", "danial", "aiman", "farhan", "iqbal", "khairul", "nizam", "azhar",
    "firdaus", "izzat", "luqman", "naim", "syahir", "taufiq", "haris", "harith",
    "shahrul", "ridzuan", "lokman", "azman", "rosli", "ismail", "ibrahim",
    "abang", "abg", "bro", "brader", "brother", "ayah", "papa", "abi", "bapa",
    "suami", "encik", "duda", "he/him", "lelaki",
)

FEMALE_INDICATORS: Tuple[str, ...] = (
    "nur", "nurul", "siti", "aisyah", "farah", "nabilah", "aina", "syahirah",
    "intan", "puteri", "putri", "alia", "alya", "amira", "amirah", "atirah",
    "athirah", "balqis", "dayana", "fatimah", "hanis", "hidayah", "izzati",
    "khadijah", "maisara", "nadia", "najwa", "natasha", "nora", "qistina",
    "rabiatul", "safiyyah", "sarah", "shahirah", "sofia", "suraya", "syafiqah",
    "umairah", "yasmin", "zulaikha", "zahra", "zafirah", "anis", "husna",
    "akak", "kak", "sis", "sister", "ummi", "umi", "mama", "ibu", "mak",
    "puan", "isteri", "she/her", "wanita", "perempuan", "gadis",
)

_RE_MALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALE_INDICATORS) + r")\b", re.IGNORECASE)
_RE_FEMALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in FEMALE_INDICATORS) + r")\b", re.IGNORECASE)

_RE_SYCOPHANTIC_OPENERS = re.compile(
    r"^(?:"
    r"salam\s+sejahtera(?:[,!.\s]+(?:semua|kepada\s+semua(?:\s+ahli\s+komuniti)?|rakan[\-\s]*rakan)?)?[,!.\s]*|"
    r"salam\s+(?:semua|pagi|petang|malam|min)(?:\s+rakan[\-\s]*rakan)?[,!.\s]*|"
    r"(?:min|saya|admin|cikgu|teh|tuh|nah)\s*,\s*|"
    r"sungguh\s+menarik\s+melihat\s+|"
    r"terima\s+kasih\s+(?:telah|kerana|atas|banyak\s+atas)\s+(?:berkongsi|hantaran)[^.!?]*[.!]\s*|"
    r"selamat\s+(?:datang\s+(?:di|ke)|kembali\s+ke)[^.!?]*[.!]\s*"
    r")",
    re.IGNORECASE,
)

_RE_JUDGMENT_OR_COMMAND_OUTPUT = re.compile(
    r"\b(?:"
    r"senget|bodoh|gila\s+betul|cari\s+rezeki\s+sebenar\s+gila|kuat-kuat\s+nak\s+keluar|"
    r"air\s+mata\s+keluar|kekeliruan|topik|kategori|sakit\s+hati|tak\s+payah\s+nak\s+nangis|"
    r"lebih\s+baik\s+(?:kita\s+)?elakkan|elakkan\s+link|link\s+shopee|sila\s+baca|jangan\s+(?:lupa\s+)?(?:letak|guna|buat)|"
    r"terlalu\s+provokatif|tidak\s+sesuai\s+untuk\s+dibincang|menyakitkan"
    r")\b",
    re.IGNORECASE,
)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)


# ==============================================================================
# KONTEKS HARI & BULAN MALAYSIA + PEMUAT BENIH SUB-TOPIK LUARAN
# ==============================================================================
def build_malaysia_date_only_context(now_myt: datetime) -> str:
    """
    Hanya menggunakan Hari (Hari Bekerja vs Hujung Minggu), Bulan, dan Tahun
    tanpa jam cron (1:30 pagi / 3:30 pagi) supaya penjanaan kata kunci tidak bias
    kepada waktu tengah malam.
    """
    day_name = MALAY_DAYS_MAP.get(now_myt.weekday(), "")
    month_name = MALAY_MONTHS_MAP.get(now_myt.month, "")
    day_type = "Hujung Minggu" if now_myt.weekday() in (5, 6) else "Hari Bekerja"
    return f"{day_name} ({day_type}), Bulan {month_name} {now_myt.year}"


def load_micro_topic_seeds(file_path: Path = MICRO_TOPICS_TXT_PATH) -> Tuple[List[str], List[str]]:
    bm_seeds: List[str] = []
    en_seeds: List[str] = []
    section = ""
    if file_path.exists():
        try:
            for raw_line in file_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("#"):
                    upper = line.upper()
                    if "[BM_MICRO_TOPICS]" in upper:
                        section = "BM"
                    elif "[EN_MICRO_TOPICS]" in upper:
                        section = "EN"
                    continue
                if section == "BM":
                    bm_seeds.append(line)
                elif section == "EN":
                    en_seeds.append(line)
        except Exception:
            pass

    if not bm_seeds:
        bm_seeds = [
            "rakit pc bajet dan komponen komputer",
            "kopi ais kaw dan kafe tempatan menarik",
            "unboxing parcel shopee dan lazada",
            "perlawanan badminton dan sukan raket",
            "fakta sains menarik dan penerokaan angkasa",
            "gelagat kucing oyen dan haiwan peliharaan comel",
        ]
    if not en_seeds:
        en_seeds = [
            "space exploration astronomy and telescope discoveries",
            "artificial intelligence tools and open source coding",
            "clean desk setup and mechanical keyboards",
            "morning specialty coffee and home brewing",
            "cute cats and wholesome pet moments",
        ]
    return bm_seeds, en_seeds


# ==============================================================================
# PENGIRA GRAPHEME, PEMBINA FACETS UTF-8 & PENGESAN JANTINA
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


def detect_author_gender(
    handle: str,
    display_name: str,
    bio: str,
    post_text: str,
) -> str:
    name_blob = f"{display_name} {handle.split('.')[0]}".lower()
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


def is_bigtech_official_account(handle: str, display_name: str = "") -> bool:
    blob = f"{handle or ''} {display_name or ''}".lower()
    return any(tok in blob for tok in BIGTECH_OFFICIAL_HANDLES)


# ==============================================================================
# PANGKALAN DATA EKSKLUSIF B24 (`data/ps2_bsky_community_replies.db`)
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


class BskyCommunityReplyStore:
    def __init__(self, db_path: Path = REPLIES_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS community_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uri TEXT NOT NULL UNIQUE,
                    author_did TEXT NOT NULL,
                    author_handle TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    reply_uri TEXT NOT NULL,
                    replied_epoch INTEGER NOT NULL,
                    replied_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_keyword_history (
                    kw_norm TEXT PRIMARY KEY,
                    region_bucket TEXT NOT NULL,
                    used_epoch INTEGER NOT NULL
                )
                """
            )
            for col_sql in (
                "ALTER TABLE search_keyword_history ADD COLUMN used_count INTEGER DEFAULT 1",
                "ALTER TABLE search_keyword_history ADD COLUMN last_used_iso TEXT DEFAULT ''",
            ):
                try:
                    conn.execute(col_sql)
                except Exception:
                    pass
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cr_author_epoch ON community_replies(author_did, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cr_epoch ON community_replies(replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kw_epoch ON search_keyword_history(used_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_replied_post_uris(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT post_uri FROM community_replies").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recently_replied_author_dids(self, cooldown_days: int = AUTHOR_COOLDOWN_DAYS) -> Set[str]:
        cutoff_ep = int(time.time()) - (cooldown_days * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT author_did FROM community_replies WHERE replied_epoch >= ?",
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

    def get_active_filter_keywords_100(self, days: int = KW_DEDUP_DAYS, window_limit: int = KW_ACTIVE_FILTER_WINDOW) -> Set[str]:
        """
        Mengambil maksimum 100 kata kunci paling baharu (dalam tempoh 3 hari) untuk
        tapisan pertindihan. Selepas melepasi kedudukan ke-100, kata kunci lama
        keluar daripada senarai tapisan dan boleh diguna semula.
        """
        cutoff_ep = int(time.time()) - (days * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT kw_norm FROM search_keyword_history
                WHERE used_epoch >= ?
                ORDER BY used_epoch DESC
                LIMIT ?
                """,
                (cutoff_ep, window_limit),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_keyword_archive_count(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT COUNT(*) FROM search_keyword_history").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def record_local_keywords(self, items: List[Tuple[str, str]], now_iso: str = "") -> None:
        """
        Menyimpan rekod sejarah kata kunci sehingga 10,000 baris sebagai arkib rujukan.
        """
        if not items:
            return
        now_ep = int(time.time())
        conn = sqlite3.connect(str(self.db_path))
        try:
            for kw_norm, bucket in items:
                conn.execute(
                    """
                    INSERT INTO search_keyword_history (kw_norm, region_bucket, used_epoch, used_count, last_used_iso)
                    VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(kw_norm) DO UPDATE SET
                        region_bucket = excluded.region_bucket,
                        used_epoch = excluded.used_epoch,
                        used_count = COALESCE(search_keyword_history.used_count, 0) + 1,
                        last_used_iso = excluded.last_used_iso
                    """,
                    (kw_norm, bucket, now_ep, now_iso),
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

    def get_seed_malaysian_dids_readonly(self, limit: int = 80) -> List[str]:
        if not DISCOVERY_DB_READONLY_PATH.exists():
            return []
        uri = f"file:{DISCOVERY_DB_READONLY_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='followed_accounts'"
            ).fetchone()
            if not cur:
                return []
            rows = conn.execute(
                """
                SELECT did FROM followed_accounts
                WHERE handle NOT LIKE '%brid.gy%'
                  AND handle NOT LIKE '%netasgard%'
                  AND handle NOT LIKE '%bot%'
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        except Exception:
            return []
        finally:
            conn.close()

    def save_reply(
        self,
        *,
        post_uri: str,
        author_did: str,
        author_handle: str,
        mood_id: str,
        reply_text: str,
        reply_uri: str,
        replied_epoch: int,
        replied_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO community_replies (
                    post_uri, author_did, author_handle, mood_id,
                    reply_text, reply_uri, replied_epoch, replied_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uri,
                    author_did,
                    author_handle,
                    mood_id,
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
# PENAPIS KATA KUNCI DINAMIK LLM (2-3 HARI REDIS & VECTOR + TETINGKAP 100 SQLITE)
# ==============================================================================
def _normalize_kw_token(kw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9\s\-&]", " ", (kw or "").lower())
    return re.sub(r"\s+", " ", s).strip()


class B24KeywordMemoryGuard:
    def __init__(self, store: BskyCommunityReplyStore) -> None:
        self.store = store
        self.redis_endpoints: List[Tuple[str, str]] = self._discover_redis_endpoints()
        self.vector_endpoints: List[Tuple[str, str]] = self._discover_vector_endpoints()
        self.local_active_100: Set[str] = self.store.get_active_filter_keywords_100(
            days=KW_DEDUP_DAYS,
            window_limit=KW_ACTIVE_FILTER_WINDOW,
        )

    def _discover_redis_endpoints(self) -> List[Tuple[str, str]]:
        eps: List[Tuple[str, str]] = []
        if _x04 is not None:
            for attr in ("SHARDS", "REDIS_SHARDS", "UPSTASH_REDIS_SHARDS"):
                val = getattr(_x04, attr, None)
                if isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, dict) and item.get("url") and item.get("token"):
                            eps.append((str(item["url"]).rstrip("/"), str(item["token"]).strip()))
                        elif isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] and item[1]:
                            eps.append((str(item[0]).rstrip("/"), str(item[1]).strip()))
        for idx in ("", "_01", "_02", "_03", "_1", "_2", "_3"):
            u = os.getenv(f"UPSTASH_REDIS_REST_URL{idx}", "").strip().rstrip("/")
            t = os.getenv(f"UPSTASH_REDIS_REST_TOKEN{idx}", "").strip()
            if u and t and (u, t) not in eps:
                eps.append((u, t))
        return eps

    def _discover_vector_endpoints(self) -> List[Tuple[str, str]]:
        eps: List[Tuple[str, str]] = []
        if _x05 is not None:
            for attr in ("SHARDS", "VECTOR_SHARDS", "UPSTASH_VECTOR_SHARDS"):
                val = getattr(_x05, attr, None)
                if isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, dict) and item.get("url") and item.get("token"):
                            eps.append((str(item["url"]).rstrip("/"), str(item["token"]).strip()))
                        elif isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] and item[1]:
                            eps.append((str(item[0]).rstrip("/"), str(item[1]).strip()))
        for idx in ("", "_01", "_02", "_1", "_2"):
            u = os.getenv(f"UPSTASH_VECTOR_REST_URL{idx}", "").strip().rstrip("/")
            t = os.getenv(f"UPSTASH_VECTOR_REST_TOKEN{idx}", "").strip()
            if u and t and (u, t) not in eps:
                eps.append((u, t))
        return eps

    def _redis_is_seen_3d(self, kw_norm: str) -> bool:
        if not self.redis_endpoints:
            return False
        digest = hashlib.sha256(kw_norm.encode("utf-8")).hexdigest()[:24]
        r_key = f"b24:search_kw:{digest}"
        u, tok = self.redis_endpoints[int(digest[:4], 16) % len(self.redis_endpoints)]
        try:
            resp = requests.get(
                f"{u}/get/{r_key}",
                headers={"Authorization": f"Bearer {tok}"},
                timeout=6,
            )
            if resp.status_code == 200:
                return resp.json().get("result") is not None
        except Exception:
            pass
        return False

    def _redis_mark_used_3d(self, kw_norm: str, bucket: str) -> None:
        if not self.redis_endpoints:
            return
        digest = hashlib.sha256(kw_norm.encode("utf-8")).hexdigest()[:24]
        r_key = f"b24:search_kw:{digest}"
        u, tok = self.redis_endpoints[int(digest[:4], 16) % len(self.redis_endpoints)]
        try:
            requests.post(
                f"{u}/pipeline",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=[["SETEX", r_key, KW_REDIS_TTL_SECONDS, f"{bucket}|{kw_norm}"]],
                timeout=6,
            )
        except Exception:
            pass

    def _vector_is_similar_3d(self, kw_norm: str) -> bool:
        if not self.vector_endpoints:
            return False
        cutoff_ep = int(time.time()) - KW_REDIS_TTL_SECONDS
        u, tok = self.vector_endpoints[0]
        try:
            resp = requests.post(
                f"{u}/query/{KW_VECTOR_NAMESPACE}",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json={"data": kw_norm, "topK": 3, "includeMetadata": True},
                timeout=7,
            )
            if resp.status_code == 200:
                matches = resp.json().get("result") or []
                for m in matches:
                    score = float(m.get("score") or 0.0)
                    meta = m.get("metadata") or {}
                    used_ep = int(meta.get("used_epoch") or 0)
                    if score >= KW_VECTOR_SIMILARITY_THRESHOLD and used_ep >= cutoff_ep:
                        return True
        except Exception:
            pass
        return False

    def _vector_upsert_3d(self, kw_norm: str, bucket: str) -> None:
        if not self.vector_endpoints:
            return
        digest = hashlib.sha256(kw_norm.encode("utf-8")).hexdigest()[:24]
        now_ep = int(time.time())
        u, tok = self.vector_endpoints[0]
        try:
            requests.post(
                f"{u}/upsert-data/{KW_VECTOR_NAMESPACE}",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=[
                    {
                        "id": f"b24kw_{digest}",
                        "data": kw_norm,
                        "metadata": {"kw": kw_norm, "bucket": bucket, "used_epoch": now_ep},
                    }
                ],
                timeout=7,
            )
        except Exception:
            pass

    def filter_single_batch(
        self,
        candidates: List[Tuple[str, str, str]],
        session_norms: Set[str],
        now_iso: str = "",
    ) -> Tuple[List[Tuple[str, str, str]], int]:
        accepted: List[Tuple[str, str, str]] = []
        to_record_local: List[Tuple[str, str]] = []
        filtered_out = 0

        for raw_kw, topic_group, lang_bucket in candidates:
            norm = _normalize_kw_token(raw_kw)
            if len(norm) < 2 or norm in session_norms:
                continue
            session_norms.add(norm)

            if norm in self.local_active_100 or self._redis_is_seen_3d(norm) or self._vector_is_similar_3d(norm):
                filtered_out += 1
                continue

            accepted.append((raw_kw.strip(), topic_group, lang_bucket))
            to_record_local.append((norm, lang_bucket))
            self.local_active_100.add(norm)
            self._redis_mark_used_3d(norm, lang_bucket)
            self._vector_upsert_3d(norm, lang_bucket)

        self.store.record_local_keywords(to_record_local, now_iso=now_iso)
        return accepted, filtered_out


def _parse_keyword_json_output(raw: str) -> Tuple[List[str], List[str]]:
    cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"```json\s*|```\s*", "", cleaned).strip()
    bm_list: List[str] = []
    en_list: List[str] = []

    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            bm_list = [str(x).strip() for x in (obj.get("bm_keywords") or obj.get("my_keywords") or []) if str(x).strip()]
            en_list = [str(x).strip() for x in (obj.get("en_keywords") or obj.get("intl_keywords") or []) if str(x).strip()]
            return bm_list, en_list
        except Exception:
            pass

    bm_m = re.search(r'"(?:bm_keywords|my_keywords)"\s*:\s*\[([^\]]*)', cleaned)
    if bm_m:
        bm_list = [x.strip() for x in re.findall(r'"([^"]+)"', bm_m.group(1)) if x.strip()]
    en_m = re.search(r'"(?:en_keywords|intl_keywords)"\s*:\s*\[([^\]]*)', cleaned)
    if en_m:
        en_list = [x.strip() for x in re.findall(r'"([^"]+)"', en_m.group(1)) if x.strip()]
    return bm_list, en_list


def generate_dynamic_keywords_phase0_stateless(
    date_only_context: str,
    kw_guard: B24KeywordMemoryGuard,
    now_iso: str = "",
) -> Tuple[List[Tuple[str, str, str]], int, int]:
    """
    Fasa 0: Jana kata kunci carian komuniti ceria menggunakan Qwen3.5-4B dengan:
    - THINKING aktif (`enable_thinking=True`, `max_tokens=5000`) tanpa `/no_think`
    - Putaran benih sub-topik rawak dari `prompts/b24_micro_topics.txt`
    - Angle Shifting (objek, aktiviti, momen positif) + 25%-30% Manglish/slanga santai
    - Retry sehingga 5x (`llm.reset()` setiap percubaan) jika bilangan belum cukup
      selepas tapisan Redis, Vector, dan tetingkap 100 kata kunci SQLite.
    """
    try:
        from llama_cpp import Llama
    except Exception:
        return [], 0, 0

    bm_seeds_all, en_seeds_all = load_micro_topic_seeds(MICRO_TOPICS_TXT_PATH)
    gguf_info = cfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    llm: Any = None

    accepted_bm: List[Tuple[str, str, str]] = []
    accepted_en: List[Tuple[str, str, str]] = []
    session_norms: Set[str] = set()
    total_filtered_out = 0
    attempts_used = 0

    try:
        if model_path.exists():
            llm = Llama(
                model_path=str(model_path),
                n_ctx=4096,
                n_threads=4,
                n_gpu_layers=0,
                verbose=False,
            )
        else:
            llm = Llama.from_pretrained(
                repo_id=gguf_info["hf_repo_id"],
                filename=gguf_info["hf_model_filename"],
                n_ctx=4096,
                n_threads=4,
                verbose=False,
            )

        for attempt_idx in range(1, KW_GEN_MAX_RETRIES + 1):
            need_bm = max(0, KW_TARGET_BM_DYNAMIC - len(accepted_bm))
            need_en = max(0, KW_TARGET_EN_DYNAMIC - len(accepted_en))
            if need_bm == 0 and need_en == 0:
                break

            attempts_used = attempt_idx
            if hasattr(llm, "reset"):
                llm.reset()

            picked_bm_seeds = random.sample(bm_seeds_all, min(4, len(bm_seeds_all)))
            picked_en_seeds = random.sample(en_seeds_all, min(3, len(en_seeds_all)))
            avoid_list = list(kw_guard.local_active_100)[-15:]
            avoid_line = (
                f"Avoid repeating or paraphrasing these recently used terms: {', '.join(avoid_list)}\n"
                if avoid_list
                else ""
            )

            temp_val = KW_GEN_TEMPS[(attempt_idx - 1) % len(KW_GEN_TEMPS)]
            req_bm = max(need_bm + 3, 6)
            req_en = max(need_en + 2, 4)

            prompt = (
                "Generate fresh, natural social media search keywords for Bluesky to discover positive, informative, and cheerful posts.\n"
                f"Date Context (Day & Month only): {date_only_context}\n"
                f"Random BM Micro-Topic Seeds: {'; '.join(picked_bm_seeds)}\n"
                f"Random EN Micro-Topic Seeds: {'; '.join(picked_en_seeds)}\n"
                f"{avoid_line}\n"
                "Think carefully inside <think>...</think> using Angle Shifting across three angles:\n"
                "  (a) concrete objects/gear, (b) everyday activities/experiences, and (c) positive daily moments.\n"
                "For 'bm_keywords', include ~70% standard Bahasa Melayu topic phrases and ~30% authentic Malaysian Manglish / casual daily slang "
                "(1-3 words each that real Malaysians write in posts).\n"
                "For 'en_keywords', generate crisp 1-3 word English phrases around the EN seeds.\n"
                "Strictly NO politics, crime, sadness, war, accidents, or adult topics.\n\n"
                f"Return ONLY a strict JSON object with {req_bm} items in \"bm_keywords\" and {req_en} items in \"en_keywords\":"
            )

            call_kwargs: Dict[str, Any] = {
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a creative Malaysian social media researcher. Reason inside <think>...</think> first, "
                            "then output a strict valid JSON object with keys 'bm_keywords' and 'en_keywords'."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": temp_val,
                "top_p": 0.86,
                "top_k": 32,
                "repeat_penalty": 1.16,
                "max_tokens": KW_GEN_MAX_TOKENS,
            }
            try:
                resp: Any = llm.create_chat_completion(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
            except TypeError:
                resp = llm.create_chat_completion(**call_kwargs)

            raw = str(resp["choices"][0]["message"].get("content") or "")
            raw_bm, raw_en = _parse_keyword_json_output(raw)

            batch_candidates: List[Tuple[str, str, str]] = []
            for kw in raw_bm:
                if 2 <= len(kw) <= 32 and not _RE_SENSITIVE_TOPICS.search(kw) and not _RE_BOT_SPAM_OR_JOB_POSTS.search(kw):
                    batch_candidates.append((kw, "LLM_DYNAMIC_BM", "BM"))
            for kw in raw_en:
                if 2 <= len(kw) <= 32 and not _RE_SENSITIVE_TOPICS.search(kw) and not _RE_BOT_SPAM_OR_JOB_POSTS.search(kw):
                    batch_candidates.append((kw, "LLM_DYNAMIC_EN", "EN"))

            batch_ok, batch_dropped = kw_guard.filter_single_batch(
                batch_candidates,
                session_norms=session_norms,
                now_iso=now_iso,
            )
            total_filtered_out += batch_dropped
            for item in batch_ok:
                if item[2] == "BM" and len(accepted_bm) < KW_TARGET_BM_DYNAMIC:
                    accepted_bm.append(item)
                elif item[2] == "EN" and len(accepted_en) < KW_TARGET_EN_DYNAMIC:
                    accepted_en.append(item)

    except Exception as exc:
        console.print(f"[yellow]⚠️ Penjanaan kata kunci dinamik LLM dilangkau sementara: {exc}[/yellow]")
    finally:
        if llm is not None:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
            del llm
        gc.collect()

    return accepted_bm + accepted_en, total_filtered_out, attempts_used


# ==============================================================================
# PENGEKSTRAK IMEJ, VIDEO & PAUTAN BLUESKY + PEMANGGIL MODUL OCR KHUSUS B07
# ==============================================================================
def _extract_post_image_urls(post_view: Dict[str, Any], max_images: int = 2) -> List[str]:
    embed = post_view.get("embed") or {}
    etype = str(embed.get("$type") or "")
    imgs: List[Dict[str, Any]] = []
    if etype == "app.bsky.embed.images#view":
        imgs = list(embed.get("images") or [])
    elif etype == "app.bsky.embed.recordWithMedia#view":
        media = embed.get("media") or {}
        if str(media.get("$type") or "") == "app.bsky.embed.images#view":
            imgs = list(media.get("images") or [])

    urls: List[str] = []
    for im in imgs[:max_images]:
        u = str(im.get("thumb") or im.get("fullsize") or "").strip()
        if u.startswith("http"):
            urls.append(u)
    return urls


def _extract_post_media_and_link_bundle(
    post_view: Dict[str, Any],
    rec: Dict[str, Any],
    max_images: int = 2,
) -> Dict[str, Any]:
    image_urls = _extract_post_image_urls(post_view, max_images=max_images)
    embed = post_view.get("embed") or {}
    etype = str(embed.get("$type") or "")

    video_playlist = ""
    video_thumbnail = ""
    external_uri = ""
    external_title = ""
    external_description = ""
    external_thumb = ""

    target_media: Dict[str, Any] = embed
    if etype == "app.bsky.embed.recordWithMedia#view":
        target_media = embed.get("media") or {}

    mtype = str(target_media.get("$type") or "")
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
        for facet in rec.get("facets") or []:
            for feat in facet.get("features") or []:
                if str(feat.get("$type") or "") == "app.bsky.richtext.facet#link":
                    cand_u = str(feat.get("uri") or "").strip()
                    if cand_u.startswith(("http://", "https://")):
                        external_uri = cand_u
                        break
            if external_uri:
                break

    if not external_uri:
        raw_txt = str(rec.get("text") or "")
        m_url = re.search(r"https?://[^\s<>()\"']+", raw_txt)
        if m_url:
            external_uri = m_url.group(0).rstrip(".,;:!?")

    external_domain = ""
    if external_uri:
        try:
            external_domain = urlparse(external_uri).netloc.lower()
        except Exception:
            external_domain = ""

    return {
        "image_urls": image_urls,
        "video_playlist": video_playlist,
        "video_thumbnail": video_thumbnail,
        "external_uri": external_uri,
        "external_domain": external_domain,
        "external_title": external_title[:180],
        "external_description": external_description[:280],
        "external_thumb": external_thumb,
    }


def run_b07_ocr_and_filter_candidates(
    candidates: List[Dict[str, Any]],
    max_posts_to_scan: int,
) -> Tuple[List[Dict[str, Any]], int, int, int]:
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    safe_candidates: List[Dict[str, Any]] = []
    total_vlm_calls = 0
    dropped_unsafe_visual = 0
    total_video_snapshots = 0

    try:
        for idx, item in enumerate(candidates, 1):
            img_urls = list(item.get("image_urls") or [])[:2]
            vid_playlist = str(item.get("video_playlist") or "").strip()
            vid_thumb = str(item.get("video_thumbnail") or "").strip()
            ext_uri = str(item.get("external_uri") or "").strip()
            ext_thumb = str(item.get("external_thumb") or "").strip()

            has_any_visual_or_link = bool(img_urls or vid_playlist or vid_thumb or ext_thumb or ext_uri)
            if not has_any_visual_or_link or len(safe_candidates) >= max_posts_to_scan:
                safe_candidates.append(item)
                continue

            post_ocr_dir = OCR_WORK_DIR / f"post_{idx:03d}"
            visual_sources: List[Any] = []
            visual_labels: List[str] = []

            for i_u, u in enumerate(img_urls[:2], 1):
                visual_sources.append(u)
                visual_labels.append(f"Gambar {i_u}")

            if len(visual_sources) < 2 and (vid_playlist or vid_thumb):
                rem_slots = 2 - len(visual_sources)
                vid_snaps = _b07.extract_video_snapshots_384px(
                    playlist_url=vid_playlist,
                    thumbnail_url=vid_thumb,
                    temp_work_dir=post_ocr_dir,
                    max_snapshots=rem_slots,
                )
                for vs in vid_snaps:
                    visual_sources.append(vs["source"])
                    visual_labels.append(str(vs.get("label") or "Video Snapshot"))
                    total_video_snapshots += 1
                    item["has_video_ocr"] = True

            if len(visual_sources) < 2 and (ext_thumb or ext_uri):
                ext_vis = _b07.extract_external_link_visual_384px(
                    external_uri=ext_uri,
                    external_thumb=ext_thumb,
                    temp_work_dir=post_ocr_dir,
                )
                if ext_vis is not None:
                    visual_sources.append(ext_vis["source"])
                    visual_labels.append(str(ext_vis.get("label") or "Kad Pautan"))
                    item["has_link_ocr"] = True

            if not visual_sources:
                shutil.rmtree(post_ocr_dir, ignore_errors=True)
                safe_candidates.append(item)
                continue

            caption_hint_parts = [str(item.get("text") or "")[:FULL_POST_READ_CHARS]]
            if item.get("external_title"):
                caption_hint_parts.append(f"Tajuk Pautan: {item['external_title']}")
            if item.get("external_description"):
                caption_hint_parts.append(f"Ringkasan Pautan: {item['external_description']}")

            ocr_out = bsky_community_ocr.analyze_post_images_up_to_2(
                image_sources=visual_sources[:2],
                post_caption_hint=" | ".join(caption_hint_parts)[:300],
                temp_work_dir=post_ocr_dir,
                auto_unload=False,
                source_labels=visual_labels[:2],
            )
            shutil.rmtree(post_ocr_dir, ignore_errors=True)
            total_vlm_calls += int(ocr_out.get("vlm_calls") or 0)

            if not bool(ocr_out.get("is_safe_to_reply", True)):
                dropped_unsafe_visual += 1
                console.print(
                    f"  [yellow]🚫 Gugur pos @{item['author_handle']} (Visual sensitif B07: "
                    f"{ocr_out.get('safety_reason')})[/yellow]"
                )
                continue

            ocr_sum = str(ocr_out.get("ocr_summary") or "").strip()
            if ocr_sum:
                item["ocr_summary"] = ocr_sum
                src_badge = "🎬 Video" if item.get("has_video_ocr") else ("🔗 Pautan" if item.get("has_link_ocr") else "🖼️ Gambar")
                console.print(
                    f"  [cyan]{src_badge} Ulasan Penuh B07 OCR @{item['author_handle']} ({ocr_out.get('vlm_calls')} bingkai @ 384px):[/cyan]\n"
                    f"     [white]{ocr_sum}[/white]"
                )
            safe_candidates.append(item)
    finally:
        try:
            bsky_community_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe_candidates, total_vlm_calls, dropped_unsafe_visual, total_video_snapshots


# ==============================================================================
# PENAPIS POS CERIA (60% BM / 40% EN) & PENJANA BALASAN PERSONA NEUTRAL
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


def classify_eligible_cheerful_post(
    text: str,
    author_handle: str,
    display_name: str = "",
    has_images: bool = False,
    external_title: str = "",
    external_description: str = "",
    external_uri: str = "",
    has_video: bool = False,
    hint_lang: str = "",
) -> Optional[Dict[str, str]]:
    if not text:
        return None
    has_media = has_images or has_video or bool(external_title)
    min_len = 4 if has_media else 10
    if len(text.strip()) < min_len:
        return None
    if _RE_BOT_OR_NEWS_HANDLE.search(f"{author_handle or ''} {external_uri or ''}"):
        return None

    combined_meta = f"{author_handle} {display_name} {text} {external_title} {external_description} {external_uri}"
    if _RE_BOT_SPAM_OR_JOB_POSTS.search(combined_meta):
        return None
    if _RE_SENSITIVE_TOPICS.search(combined_meta):
        return None
    if _RE_NEGATIVE_TOXIC_VIBE.search(combined_meta):
        return None
    if _RE_FOREIGN_SCRIPTS.search(f"{text} {external_title} {external_description}"):
        return None
    if _RE_ID_AND_FOREIGN_BLOCK.search(combined_meta):
        return None

    cleaned = re.sub(r"https?://\S+", " ", text)
    cleaned = re.sub(r"@[A-Za-z0-9._-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < (3 if has_media else 8):
        return None

    no_hashtags = re.sub(r"#\w+", " ", f"{cleaned} {external_title} {external_description}")
    euro_hits = len(_RE_ROMANCE_EURO_WORDS.findall(no_hashtags))
    malay_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(no_hashtags)})
    en_hits = len(_RE_ENGLISH_FUNCTION_WORDS.findall(no_hashtags))
    identity_blob = f"{author_handle} {display_name} {cleaned} {external_title} {external_description}"
    has_my = bool(_RE_MY_SIG.search(identity_blob)) or (".my" in (author_handle or "").lower())
    is_bigtech = is_bigtech_official_account(author_handle, display_name)

    if euro_hits >= 1 and not has_my:
        return None

    if malay_hits >= 2 or (malay_hits >= 1 and malay_hits >= en_hits):
        post_lang = "BM"
    elif hint_lang == "BM" and malay_hits >= 1:
        post_lang = "BM"
    elif en_hits >= 2 and malay_hits == 0:
        post_lang = "EN"
    elif en_hits >= 1 or is_bigtech or has_media:
        post_lang = "EN"
    else:
        return None

    region_bucket = "MY" if (has_my or post_lang == "BM") else "INTL"
    return {
        "region_bucket": region_bucket,
        "post_lang": post_lang,
    }


def _load_qwen_llm() -> Any:
    try:
        from llama_cpp import Llama
    except Exception as exc:
        raise RuntimeError(f"Pustaka llama_cpp tidak ditemui: {exc}")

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


def _clean_casual_reply(raw_text: str, self_ref: str, gender: str, post_lang: str = "BM") -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    if post_lang == "BM" and t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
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

    if post_lang == "BM":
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


def _fit_reply_length(text: str, allow_gaming_terms: bool = False) -> Optional[str]:
    if not text or _RE_JUDGMENT_OR_COMMAND_OUTPUT.search(text) or _RE_SENSITIVE_TOPICS.search(text):
        return None
    if not allow_gaming_terms and _RE_UNSOLICITED_GAMING_PROMO.search(text):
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


def _build_contextual_casual_fallback(post_text: str, self_ref: str, gender: str, post_lang: str = "BM") -> str:
    low = post_text.lower()
    if post_lang == "EN":
        if any(k in low for k in ("space", "nasa", "astronomy", "planet", "star", "science")):
            return "Always fascinating seeing new updates from space and science research like this. What discovery are you following most closely right now?"
        if any(k in low for k in ("ai", "llm", "open source", "python", "linux", "code", "developer")):
            return "Really interesting breakdown on how these tools and workflows are evolving. Have you tested this setup on your own daily projects yet?"
        if any(k in low for k in ("cat", "kitten", "pet", "dog")):
            return "Such a calm and wholesome moment, honestly makes the whole timeline brighter. How old is this little buddy now?"
        if any(k in low for k in ("coffee", "food", "lunch", "dinner", "breakfast", "tea", "cooking")):
            return "That looks super comforting and well prepared, definitely the right vibe for a relaxing break. Is that a regular favorite of yours?"
        return "Interesting perspective to read today, always good seeing thoughtful shares like this on the feed. How is your week going so far?"

    if any(k in low for k in ("solat", "doa", "ibadah", "syukur", "berkat", "amalan", "rajab", "ramadhan")):
        return f"Tenang rasanya baca perkongsian ni, {self_ref} tumpang mendoakan yang baik-baik untuk hari ini. Semoga sentiasa dipermudahkan urusan ya."
    if any(k in low for k in ("pc", "gpu", "rtx", "ryzen", "laptop", "rakit", "llm", "ai", "linux", "teknologi", "gajet")):
        if gender == "LELAKI":
            return f"Menarik perkongsian tentang teknologi dan setup ni bro, {self_ref} pun suka ikuti perkembangan semasa macam ni. Guna untuk tugasan apa sekarang?"
        return f"Menarik perkongsian tentang teknologi dan setup ni, {self_ref} pun suka ikuti perkembangan semasa. Selalu guna untuk tugasan apa tu?"
    if any(k in low for k in ("makan", "nasi", "roti", "mamak", "kopi", "teh", "sarapan", "sedap")):
        if gender == "WANITA":
            return f"Nampak menyelerakan betul hidangan tu! Kat kawasan mana tu sis, {self_ref} pun suka tengok menu santai macam ni."
        return f"Menarik sungguh hidangan ni, {self_ref} pun rasa berselera bila tengok. Kat kawasan mana tu, sesuai sangat untuk santai?"
    if any(k in low for k in ("f1", "ferrari", "badminton", "bola", "harimau", "jdt", "liga", "sukan")):
        return f"Menarik perkembangan dunia sukan kali ni, memang sengit persaingan musim sekarang. Pasukan atau atlet mana yang menjadi pilihan utama?"
    if gender == "WANITA":
        return f"Setuju dengan perkongsian ni, memang bermanfaat untuk dijadikan renungan harian. {self_ref} tumpang seronok baca perkongsian santai macam ni!"
    return f"Menarik juga sudut pandang yang dikongsikan ni, {self_ref} pun suka baca perkongsian info harian macam ni. Macam mana perkembangan hari ni?"


def generate_casual_malaysian_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    post_item: Dict[str, Any],
    date_only_context: str = "",
) -> Tuple[str, str]:
    post_lang = str(post_item.get("post_lang") or "BM")
    self_ref = "I" if post_lang == "EN" else random.choice(["saya", "min"])
    gender = str(post_item.get("gender") or "NEUTRAL")
    post_text = str(post_item.get("text") or "")[:FULL_POST_READ_CHARS]
    ocr_summary = str(post_item.get("ocr_summary") or "").strip()
    ext_title = str(post_item.get("external_title") or "").strip()
    ext_desc = str(post_item.get("external_description") or "").strip()
    ext_domain = str(post_item.get("external_domain") or "").strip()
    topic_cat = str(post_item.get("topic_group") or "SEMBANG_HARIAN_BM")

    full_source_blob = f"{post_text} {ocr_summary} {ext_title} {ext_desc}"
    is_religious_gentle = bool(_RE_RELIGIOUS_SHARING.search(full_source_blob))
    is_gaming_topic = bool(_RE_SOURCE_IS_GAMING.search(full_source_blob))

    if post_lang == "EN":
        system_prompt = (
            "You are a thoughtful, polite, and well-read 35-year-old Malaysian adult replying to posts on Bluesky.\n"
            f"STYLE ({mood['label']}): {mood['instruction']}\n\n"
            "MANDATORY RULES:\n"
            "1. Reply in natural, warm, neutral English matching the topic of the author's post.\n"
            "2. Focus ONLY on the story, world event, science/tech insight, or everyday moment/time-of-day shown in the post, link summary, and visual OCR notes. "
            f"Write 1 to 2 genuine, respectful sentences ({REPLY_MIN_CHARS} to {REPLY_MAX_CHARS} characters) ending with one light question.\n"
            "3. NEVER mention or promote PlayStation, PS2, or video games unless the author's post is explicitly about video games. "
            "Infer time-of-day or atmosphere ONLY from what the author wrote or showed in their post.\n"
            "4. NEVER argue, contradict, criticize, lecture, insult, or sound sycophantic/robotic.\n"
            "5. Never include hashtags (#), URLs, @mentions, or sensitive topics (politics, tragedies, crime, NSFW)."
        )
    else:
        if gender == "LELAKI":
            gender_guide = (
                "Penulis ialah LELAKI: gunakan gaya sembang santai, matang, dan beradab lelaki Malaysia 35 tahun "
                "(boleh selit sapaan akrab seperti 'bro' atau 'geng' jika sesuai; JANGAN panggil 'cikgu')."
            )
        elif gender == "WANITA":
            gender_guide = (
                "Penulis ialah WANITA: gunakan bahasa yang lembut, sopan, dan menghormati "
                "(DILARANG guna 'bro', 'weh', 'cikgu', atau slanga kasar; boleh guna sapaan sopan 'sis' atau berbual neutral)."
            )
        else:
            gender_guide = (
                "Jantina penulis NEUTRAL: gunakan gaya sembang santai Malaysia yang ramah, sopan, dan beradab "
                "(tanpa panggilan 'bro', 'sis', atau 'cikgu')."
            )

        religion_guide = (
            "6. Hantaran ini menyentuh nilai ibadah/syukur/keagamaan: balas dengan bahasa yang SANGAT LEMBUT, sopan, "
            "tenang, dan menghormati (seperti mendoakan kebaikan atau menghargai perkongsian secara beradab) tanpa menghakimi.\n"
            if is_religious_gentle
            else ""
        )

        system_prompt = (
            "Anda ialah lelaki Malaysia berumur 35 tahun yang neutral, matang, beradab, dan berpengetahuan luas tentang isu dunia serta kehidupan harian.\n"
            f"GAYA ({mood['label']}): {mood['instruction']}\n"
            f"PENYESUAIAN SAPAAN: {gender_guide}\n\n"
            "PERATURAN WAJIB:\n"
            f"1. Bahasakan diri sendiri sebagai '{self_ref}' SAHAJA (DILARANG guna 'admin', 'aku', 'gue', 'gw').\n"
            "2. Balas secara NEUTRAL tentang isu yang diceritakan dalam pos penulis, cerita pautan luaran, atau gambar/video OCR, "
            "serta kongsikan pengetahuan am yang relevan jika sesuai. "
            f"Tulis 1 hingga 2 ayat Bahasa Melayu Malaysia yang matang dan bersahaja ({REPLY_MIN_CHARS} hingga {REPLY_MAX_CHARS} aksara) "
            "dan tutup dengan satu soalan ringan yang berkaitan dengan topik pos tersebut.\n"
            "3. DILARANG mempromosikan atau menyebut PS2, PlayStation, atau permainan video jika pos penulis BUKAN tentang permainan video. "
            "Ambil konteks waktu/suasana (pagi/petang/malam) HANYA daripada isi cerita atau gambar pos penulis.\n"
            "4. DILARANG sama sekali membangkang, membantah, mengkritik, mengeji, menghukum, atau memberi arahan kepada penulis "
            "('sila baca', 'lebih baik elakkan', 'jangan').\n"
            "5. DILARANG ayat mengampu atau skema ('Salam sejahtera', 'Terima kasih telah berkongsi', 'Sungguh menarik melihat', "
            "'kawan!', '@username'), dan JANGAN panggil penulis sebagai 'Min'.\n"
            f"{religion_guide}"
            "7. DILARANG menyentuh isu sensitif (politik, kemalangan, kematian, jenayah, penyakit/emosi berat), perkataan Indonesia, hashtag (#), atau URL."
        )

    date_line = f"Rujukan Hari & Bulan (guna hanya jika relevan): {date_only_context}\n" if date_only_context else ""
    link_parts: List[str] = []
    if ext_domain:
        link_parts.append(f"Domain: {ext_domain}")
    if ext_title:
        link_parts.append(f"Tajuk Pautan: {ext_title}")
    if ext_desc:
        link_parts.append(f"Cerita Pautan: {ext_desc}")
    link_block = f"\nButiran Pautan Luaran: {' | '.join(link_parts)}" if link_parts else ""
    ocr_block = f"\nButiran Visual / Snapshot OCR B07: {ocr_summary}" if ocr_summary else "\nButiran Visual: Tiada lampiran gambar/video."

    user_prompt = (
        f"{date_line}"
        f"Kategori: {topic_cat} | Bahasa Balasan Wajib: {post_lang} | Jantina: {gender}\n"
        f"Hantaran Penuh Penulis (300 aksara): \"{post_text}\"{link_block}{ocr_block}\n\n"
        f"Dalam <think>...</think>, fahami isi cerita, fakta isu dunia, atau visual pos penulis (termasuk suasana waktu dalam cerita mereka), "
        f"pastikan tiada promosi PS2/game (kecuali pos memang tentang game), tiada unsur membangkang/membantah/mengeji, "
        f"dan susun balasan neutral dalam bahasa {post_lang}. Kemudian tulis 1-2 ayat balasan ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara):"
    )

    for _ in range(1, 5):
        if hasattr(llm, "reset"):
            llm.reset()

        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": float(mood["temperature"]),
            "top_p": float(mood["top_p"]),
            "top_k": int(mood["top_k"]),
            "repeat_penalty": float(mood["repeat_penalty"]),
            "max_tokens": REPLY_MAX_TOKENS,
        }
        try:
            resp: Any = llm.create_chat_completion(
                **call_kwargs,
                chat_template_kwargs={"enable_thinking": True},
            )
        except TypeError:
            resp = llm.create_chat_completion(**call_kwargs)

        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = _clean_casual_reply(raw_out, self_ref=self_ref, gender=gender, post_lang=post_lang)
        fitted = _fit_reply_length(cleaned, allow_gaming_terms=is_gaming_topic)
        if fitted:
            return fitted, self_ref

    return _build_contextual_casual_fallback(post_text, self_ref=self_ref, gender=gender, post_lang=post_lang), self_ref


# ==============================================================================
# KLIEN BLUESKY AT PROTOCOL (KOLAM >= 100 POS :: 60% BAHASA MELAYU + 40% ENGLISH)
# ==============================================================================
class BlueskyCommunityReplyClient:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.did: str = ""
        self.access_jwt: str = ""
        self.user_pds: str = BSKY_PDS_DEFAULT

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

    def _get_profiles_map(self, dids: List[str]) -> Dict[str, Dict[str, Any]]:
        unique_dids = [d for d in dict.fromkeys(dids) if d]
        prof_map: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(unique_dids), 25):
            chunk = unique_dids[i : i + 25]
            params: List[Tuple[str, str]] = [("actors", d) for d in chunk]
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.actor.getProfiles",
                    headers=self._headers(),
                    params=params,
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                for prof in resp.json().get("profiles") or []:
                    pdid = str(prof.get("did") or "")
                    if pdid:
                        prof_map[pdid] = prof
            except Exception:
                continue
        return prof_map

    def search_cheerful_community_pool(
        self,
        replied_uris: Set[str],
        recent_author_dids: Set[str],
        filtered_keywords: List[Tuple[str, str, str]],
        seed_author_dids: Optional[List[str]] = None,
        target_pool_size: int = TARGET_POOL_MINIMUM,
    ) -> List[Dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        bm_pool: List[Dict[str, Any]] = []
        en_pool: List[Dict[str, Any]] = []
        seen_uris: Set[str] = set()
        seen_authors_in_pool: Set[str] = set()

        target_bm = max(72, int(round(target_pool_size * BM_SHARE_RATIO)))
        target_en = max(48, int(round(target_pool_size * EN_SHARE_RATIO)))

        def _try_ingest_post(
            post_view: Dict[str, Any],
            topic_group: str,
            kw_label: str,
            hint_lang: str = "",
        ) -> bool:
            p_uri = str(post_view.get("uri") or "")
            p_cid = str(post_view.get("cid") or "")
            if not p_uri or not p_cid or p_uri in replied_uris or p_uri in seen_uris:
                return False

            author = post_view.get("author") or {}
            adid = str(author.get("did") or "")
            ahandle = str(author.get("handle") or "")
            disp_name = str(author.get("displayName") or "")
            if not adid or adid == self.did or adid in recent_author_dids or adid in seen_authors_in_pool:
                return False

            rec = post_view.get("record") or {}
            if rec.get("reply") is not None:
                return False

            created_at = str(rec.get("createdAt") or post_view.get("indexedAt") or "")
            age_days = _parse_iso_age_days(created_at, now_utc)
            if age_days is None or age_days < 0 or age_days > MAX_POST_AGE_DAYS:
                return False

            media_bundle = _extract_post_media_and_link_bundle(post_view, rec, max_images=2)
            img_urls = media_bundle["image_urls"]
            has_video = bool(media_bundle["video_playlist"] or media_bundle["video_thumbnail"])
            txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()

            verdict = classify_eligible_cheerful_post(
                txt,
                ahandle,
                display_name=disp_name,
                has_images=bool(img_urls),
                external_title=media_bundle["external_title"],
                external_description=media_bundle["external_description"],
                external_uri=media_bundle["external_uri"],
                has_video=has_video,
                hint_lang=hint_lang,
            )
            if verdict is None:
                return False

            seen_uris.add(p_uri)
            seen_authors_in_pool.add(adid)
            root_ref = {"uri": p_uri, "cid": p_cid}
            item_obj = {
                "uri": p_uri,
                "cid": p_cid,
                "root_ref": root_ref,
                "parent_ref": root_ref,
                "author_did": adid,
                "author_handle": ahandle,
                "display_name": disp_name,
                "bio": "",
                "gender": "NEUTRAL",
                "region_bucket": verdict["region_bucket"],
                "post_lang": verdict["post_lang"],
                "topic_group": topic_group,
                "keyword": kw_label,
                "age_days": round(age_days, 2),
                "text": txt[:FULL_POST_READ_CHARS],
                "image_urls": img_urls,
                "video_playlist": media_bundle["video_playlist"],
                "video_thumbnail": media_bundle["video_thumbnail"],
                "external_uri": media_bundle["external_uri"],
                "external_domain": media_bundle["external_domain"],
                "external_title": media_bundle["external_title"],
                "external_description": media_bundle["external_description"],
                "external_thumb": media_bundle["external_thumb"],
                "has_video_ocr": False,
                "has_link_ocr": False,
                "ocr_summary": "",
            }
            if verdict["post_lang"] == "BM":
                bm_pool.append(item_obj)
            else:
                en_pool.append(item_obj)
            return True

        bm_keywords = [x for x in filtered_keywords if x[2] == "BM"]
        en_keywords = [x for x in filtered_keywords if x[2] == "EN"]

        for kw, topic_group, _ in bm_keywords:
            if len(bm_pool) >= target_bm + 15:
                break
            for lang_filter in ("ms", None):
                params: Dict[str, Any] = {"q": kw, "limit": 45, "sort": "latest"}
                if lang_filter:
                    params["lang"] = lang_filter
                try:
                    resp = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        headers=self._headers(),
                        params=params,
                        timeout=20,
                    )
                    if resp.status_code == 200:
                        for post in resp.json().get("posts") or []:
                            _try_ingest_post(post, topic_group, kw, hint_lang="BM")
                except Exception:
                    continue
                time.sleep(0.08)

        if len(bm_pool) < target_bm:
            sweep_sample = random.sample(list(MALAY_SWEEP_TERMS), min(24, len(MALAY_SWEEP_TERMS)))
            for term in sweep_sample:
                if len(bm_pool) >= target_bm + 10:
                    break
                try:
                    resp = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        headers=self._headers(),
                        params={"q": term, "lang": "ms", "limit": 50, "sort": "latest"},
                        timeout=20,
                    )
                    if resp.status_code == 200:
                        for post in resp.json().get("posts") or []:
                            _try_ingest_post(post, "SEMBANG_HARIAN_BM", f"ms:{term}", hint_lang="BM")
                except Exception:
                    continue
                time.sleep(0.08)

        if len(bm_pool) < target_bm and seed_author_dids:
            for sdid in seed_author_dids:
                if len(bm_pool) >= target_bm:
                    break
                if sdid in recent_author_dids or sdid in seen_authors_in_pool:
                    continue
                try:
                    resp = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.getAuthorFeed",
                        headers=self._headers(),
                        params={"actor": sdid, "limit": 5, "filter": "posts_no_replies"},
                        timeout=18,
                    )
                    if resp.status_code == 200:
                        for f_item in resp.json().get("feed") or []:
                            if f_item.get("reason"):
                                continue
                            _try_ingest_post(f_item.get("post") or {}, "KOMUNITI_AKTIF_BM", "seed_my", hint_lang="BM")
                except Exception:
                    continue
                time.sleep(0.07)

        for kw, topic_group, _ in en_keywords:
            if len(en_pool) >= target_en + 15:
                break
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                    headers=self._headers(),
                    params={"q": kw, "lang": "en", "limit": 45, "sort": "latest"},
                    timeout=20,
                )
                if resp.status_code == 200:
                    for post in resp.json().get("posts") or []:
                        _try_ingest_post(post, topic_group, kw, hint_lang="EN")
            except Exception:
                continue
            time.sleep(0.08)

        cursor: Optional[str] = None
        for _ in range(2):
            if len(bm_pool) >= target_bm and len(en_pool) >= target_en:
                break
            tl_params: Dict[str, Any] = {"limit": 50}
            if cursor:
                tl_params["cursor"] = cursor
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.getTimeline",
                    headers=self._headers(),
                    params=tl_params,
                    timeout=20,
                )
                if resp.status_code != 200:
                    break
                data = resp.json()
                for f_item in data.get("feed") or []:
                    if f_item.get("reason"):
                        continue
                    _try_ingest_post(f_item.get("post") or {}, "TIMELINE_KOMUNITI", "timeline", hint_lang="")
                cursor = data.get("cursor")
                if not cursor:
                    break
            except Exception:
                break
            time.sleep(0.08)

        if len(en_pool) < target_en:
            for feed_uri in PUBLIC_DISCOVER_FEEDS:
                try:
                    resp = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.getFeed",
                        headers=self._headers(),
                        params={"feed": feed_uri, "limit": 50},
                        timeout=20,
                    )
                    if resp.status_code == 200:
                        for f_item in resp.json().get("feed") or []:
                            if f_item.get("reason"):
                                continue
                            _try_ingest_post(f_item.get("post") or {}, "WORLD_DISCOVER_EN", "whats-hot", hint_lang="EN")
                except Exception:
                    continue

        random.shuffle(bm_pool)
        random.shuffle(en_pool)
        bm_pool.sort(key=lambda x: (x["age_days"] > 3.0, x["age_days"]))
        en_pool.sort(key=lambda x: (x["age_days"] > 3.0, x["age_days"]))

        selected_bm = bm_pool[:target_bm]
        selected_en = en_pool[:target_en]

        interleaved: List[Dict[str, Any]] = []
        i_bm = 0
        i_en = 0
        while i_bm < len(selected_bm) or i_en < len(selected_en):
            for _ in range(3):
                if i_bm < len(selected_bm):
                    interleaved.append(selected_bm[i_bm])
                    i_bm += 1
            for _ in range(2):
                if i_en < len(selected_en):
                    interleaved.append(selected_en[i_en])
                    i_en += 1

        prof_map = self._get_profiles_map([c["author_did"] for c in interleaved])
        filtered_slice: List[Dict[str, Any]] = []
        for c in interleaved:
            p_info = prof_map.get(c["author_did"]) or {}
            disp = str(p_info.get("displayName") or c.get("display_name") or "").strip()
            bio = re.sub(r"\s+", " ", str(p_info.get("description") or "")).strip()
            if _RE_SENSITIVE_TOPICS.search(f"{disp} {bio}") or _RE_NEGATIVE_TOXIC_VIBE.search(f"{disp} {bio}"):
                continue
            c["display_name"] = disp
            c["bio"] = bio
            c["gender"] = detect_author_gender(
                handle=c["author_handle"],
                display_name=disp,
                bio=bio,
                post_text=c["text"],
            )
            filtered_slice.append(c)

        return filtered_slice

    def post_reply(
        self,
        *,
        reply_text: str,
        root_ref: Dict[str, str],
        parent_ref: Dict[str, str],
        post_lang: str = "BM",
    ) -> str:
        if count_graphemes(reply_text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Balasan melebihi 300 grapheme ({count_graphemes(reply_text)}).")

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": reply_text,
            "langs": ["en"] if post_lang == "EN" else ["ms"],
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
# ORKESTRATOR UTAMA CLI (`B24`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="B24: Enjin Sembang Balas Komuniti Ceria Bluesky (60% BM / 40% EN + Micro-Topic Roulette + B07 OCR)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Bluesky.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per run (1-60, lalai: 20).")
    parser.add_argument("--delay", type=float, default=12.0, help="Jeda purata (saat) antara setiap balasan (lalai: 12.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(MAX_CLI_REPLY_LIMIT, int(args.limit)))
    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    date_only_ctx = build_malaysia_date_only_context(now_myt)
    run_env = "GITHUB_ACTIONS" if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else "LOCAL_WSL"

    store = BskyCommunityReplyStore(REPLIES_DB_PATH)
    replied_uris = store.get_replied_post_uris()
    recent_author_dids = store.get_recently_replied_author_dids(AUTHOR_COOLDOWN_DAYS)
    last_mood_id = store.get_last_mood_id()
    seed_my_dids = store.get_seed_malaysian_dids_readonly(limit=80)

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: SEMBANG BALAS KOMUNITI CERIA BLUESKY (B24 + B07 OCR)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Kuota Balasan: 60% Bahasa Melayu / 40% English (Neutral)\n"
            f"Sasaran: {target_replies} Pos Ceria (THINKING 5000 Token Keyword + Tetingkap 100/10,000 | B07 OCR 384px)[/dim]",
            border_style="cyan",
        )
    )

    # FASA 0: Penjanaan Kata Kunci Dinamik oleh LLM (THINKING 5000 Token + Retry 5x)
    kw_guard = B24KeywordMemoryGuard(store)
    with console.status("[bold cyan]Fasa 0: Menjana kata kunci dinamik LLM (THINKING 5000 Token, Retry 5x) & menapis Redis/Vector...[/bold cyan]"):
        dynamic_llm_kws, kw_dup_dropped, kw_attempts = generate_dynamic_keywords_phase0_stateless(
            date_only_context=date_only_ctx,
            kw_guard=kw_guard,
            now_iso=now_myt.isoformat(),
        )

    anchor_bm = [(k, g, "BM") for k, g in random.sample(list(MALAY_COMMUNITY_SEARCH_QUERIES), min(28, len(MALAY_COMMUNITY_SEARCH_QUERIES)))]
    anchor_en = [(k, g, "EN") for k, g in random.sample(list(CHEERFUL_ENGLISH_SEARCH_QUERIES), min(10, len(CHEERFUL_ENGLISH_SEARCH_QUERIES)))]
    combined_search_keywords = dynamic_llm_kws + anchor_bm + anchor_en
    archive_total = store.get_keyword_archive_count()

    console.print(
        f"[cyan]🔑 Fasa 0 Kata Kunci ({kw_attempts}x cubaan): {len(dynamic_llm_kws)} kata kunci dinamik LLM lulus "
        f"(ditapis 3H/100 aktif: {kw_dup_dropped} | Arkib SQLite: {archive_total}/10000) + {len(anchor_bm) + len(anchor_en)} sauh.[/cyan]"
    )

    # FASA 1: Carian & Pengumpulan Kolam >= 100 Pos (60% BM : 40% EN)
    client = BlueskyCommunityReplyClient(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    client.login()

    with console.status("[bold cyan]Fasa 1: Mengumpul kolam pos ceria >= 100 calon (60% Bahasa Melayu : 40% English)...[/bold cyan]"):
        raw_candidates = client.search_cheerful_community_pool(
            replied_uris=replied_uris,
            recent_author_dids=recent_author_dids,
            filtered_keywords=combined_search_keywords,
            seed_author_dids=seed_my_dids,
            target_pool_size=max(TARGET_POOL_MINIMUM, target_replies + 100),
        )

    bm_count = sum(1 for c in raw_candidates if c.get("post_lang") == "BM")
    en_count = sum(1 for c in raw_candidates if c.get("post_lang") == "EN")
    console.print(
        f"[cyan]🔎 Ditemui [bold]{len(raw_candidates)}[/bold] pos ceria layak (<= 7 hari) "
        f"[Bahasa Melayu: {bm_count} | English: {en_count}] sebelum semakan visual B07.[/cyan]"
    )

    # FASA 2: Imbasan Visual B07 (384px) hanya pada kelompok calon terpilih
    candidates, ocr_calls, dropped_visual, video_snapshots_count = run_b07_ocr_and_filter_candidates(
        candidates=raw_candidates,
        max_posts_to_scan=target_replies + 6,
    )
    if ocr_calls > 0 or dropped_visual > 0 or video_snapshots_count > 0:
        console.print(
            f"[cyan]🖼️ B07 OCR Selesai: {ocr_calls} panggilan VLM (384px) | "
            f"Snapshot video: {video_snapshots_count} | "
            f"Pos digugurkan kerana visual sensitif: {dropped_visual}[/cyan]"
        )

    # FASA 3: Penjanaan Balasan Neutral 4 Mood (THINKING 2500 Token + llm.reset())
    llm = _load_qwen_llm()
    sent_rows: List[Dict[str, str]] = []
    session_authors_seen: Set[str] = set()
    external_links_seen = 0
    mood_cursor = 0
    if last_mood_id:
        for i, m in enumerate(B24_4_MOOD_PRESETS):
            if m["mood_id"] == last_mood_id:
                mood_cursor = (i + 1) % len(B24_4_MOOD_PRESETS)
                break

    try:
        for item in candidates:
            if len(sent_rows) >= target_replies:
                break

            adid = item["author_did"]
            p_uri = item["uri"]
            if adid in recent_author_dids or adid in session_authors_seen or p_uri in replied_uris:
                continue

            chosen_mood = B24_4_MOOD_PRESETS[mood_cursor % len(B24_4_MOOD_PRESETS)]
            mood_cursor += 1

            reply_txt, used_pronoun = generate_casual_malaysian_reply_stateless(
                llm=llm,
                mood=chosen_mood,
                post_item=item,
                date_only_context=date_only_ctx,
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
                        post_lang=str(item.get("post_lang") or "BM"),
                    )
                except Exception as p_exc:
                    console.print(f"  [yellow]⚠️ Gagal hantar balasan ke @{item['author_handle']}: {p_exc}[/yellow]")
                    if "429" in str(p_exc) or "RateLimit" in str(p_exc):
                        console.print("[bold red]⚠️ Had kadar Bluesky dicapai. Menghentikan sesi dengan selamat.[/bold red]")
                        break
                    continue

                store.save_reply(
                    post_uri=p_uri,
                    author_did=adid,
                    author_handle=item["author_handle"],
                    mood_id=chosen_mood["mood_id"],
                    reply_text=reply_txt,
                    reply_uri=reply_uri,
                    replied_epoch=now_epoch,
                    replied_at_iso=now_myt.isoformat(),
                )

            replied_uris.add(p_uri)
            recent_author_dids.add(adid)
            session_authors_seen.add(adid)
            if item.get("external_uri"):
                external_links_seen += 1

            if item.get("has_video_ocr"):
                has_ocr_tag = "🎬"
            elif item.get("has_link_ocr") or item.get("external_title"):
                has_ocr_tag = "🔗"
            elif item.get("ocr_summary"):
                has_ocr_tag = "🖼️"
            else:
                has_ocr_tag = "📝"

            r_bucket = str(item.get("region_bucket") or "MY")
            p_lang = str(item.get("post_lang") or "BM")
            sent_rows.append(
                {
                    "no": str(len(sent_rows) + 1),
                    "handle": f"@{item['author_handle']}",
                    "region": f"{r_bucket}/{p_lang}",
                    "gender": str(item.get("gender") or "NEUTRAL"),
                    "category": item["topic_group"],
                    "age_days": str(item["age_days"]),
                    "mood": chosen_mood["mood_id"],
                    "pronoun": used_pronoun,
                    "chars": str(len(reply_txt)),
                    "post_preview": item["text"][:60],
                    "external_uri": str(item.get("external_uri") or ""),
                    "ocr_summary": str(item.get("ocr_summary") or ""),
                    "reply_text": reply_txt,
                    "reply_uri": reply_uri,
                }
            )
            console.print(
                f"  [green]✅ [{len(sent_rows)}/{target_replies}] {has_ocr_tag} Balas @{item['author_handle']} "
                f"[{r_bucket}/{p_lang} | {item['gender']} | {item['topic_group']}] "
                f"({chosen_mood['mood_id']} | '{used_pronoun}' | {len(reply_txt)} aks):[/green] {reply_txt}"
            )

            if not args.dry_run and len(sent_rows) < target_replies:
                time.sleep(max(4.0, args.delay + random.uniform(-2.0, 4.0)))
    finally:
        try:
            if hasattr(llm, "close"):
                llm.close()
        except Exception:
            pass

    bm_sent = sum(1 for r in sent_rows if r["region"].endswith("/BM"))
    en_sent = sum(1 for r in sent_rows if r["region"].endswith("/EN"))
    bm_pct = round((bm_sent / len(sent_rows)) * 100, 1) if sent_rows else 0.0

    tbl = Table(
        title=f"Ringkasan Balasan Neutral B24 ({len(sent_rows)}/{target_replies} | BM: {bm_sent} [{bm_pct}%] | EN: {en_sent})",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Penulis", style="cyan")
    tbl.add_column("Bahasa", style="blue")
    tbl.add_column("Kategori", style="green")
    tbl.add_column("Mood", style="magenta")
    tbl.add_column("Aks", justify="right")
    tbl.add_column("Teks Balasan Neutral", style="white")
    for r in sent_rows:
        tbl.add_row(r["no"], r["handle"], r["region"], r["category"], r["mood"], r["chars"], r["reply_text"])
    console.print(tbl)

    report = {
        "status": "DRY_RUN" if args.dry_run else "COMPLETED",
        "run_at_iso": now_myt.isoformat(),
        "date_only_context": date_only_ctx,
        "run_env": run_env,
        "pool_found_total": len(raw_candidates),
        "pool_found_bm": bm_count,
        "pool_found_en": en_count,
        "sent_bm_count": bm_sent,
        "sent_en_count": en_sent,
        "sent_bm_percent": bm_pct,
        "llm_dynamic_keywords_used": len(dynamic_llm_kws),
        "llm_dynamic_keywords_filtered": kw_dup_dropped,
        "llm_dynamic_keyword_attempts": kw_attempts,
        "keyword_archive_total": archive_total,
        "target_replies": target_replies,
        "sent_count": len(sent_rows),
        "ocr_vlm_calls": ocr_calls,
        "video_snapshots_count": video_snapshots_count,
        "external_links_seen": external_links_seen,
        "dropped_unsafe_visual": dropped_visual,
        "db_path": str(REPLIES_DB_PATH),
        "items": sent_rows,
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[dim]Laporan JSON disimpan di: {LAST_REPORT_JSON}[/dim]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
