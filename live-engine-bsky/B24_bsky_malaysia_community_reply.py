#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN SEMBANG BALAS KOMUNITI BLUESKY (B24)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B24_bsky_malaysia_community_reply.py
#
# FUNGSI UTAMA:
# 1. Mencari pos asal segar individu Malaysia (<= 7 hari terkini, tanpa mencelah
#    balasan orang lain & menapis keluar bot/portal berita/akaun luar MY)
#    merentasi 16 kategori komuniti Malaysia seperti B22.
# 2. Persona AI Lelaki Malaysia 35 Tahun (Pengendali @ps2retro.bsky.social):
#    - Bahasakan diri sebagai "saya" atau "min" sahaja apabila membalas di
#      komen orang lain (elak ayat mengampu/skema terjemahan).
#    - 4 Mood Penalaan Stabil (temp=0.30 hingga 0.52) dengan mod THINKING aktif
#      (max_tokens=2500, llm.reset() setiap panggilan stateless) + T03.
# 3. Meninggalkan maksimum 20 komen pada 20 pos berbeza daripada penulis
#    berbeza (tiada balasan berulang kepada orang sama dalam 5 hari).
# 4. Menyimpan rekod eksklusif ke `data/ps2_bsky_community_replies.db` sahaja.
# ==============================================================================

import argparse
import importlib.util
import json
import os
import random
import re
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

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"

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
try:
    t03: Any = _load_module("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
except Exception:
    t03 = None

# Pastikan modul lain tidak menulis ke ps2_sqlite_ledger.db
for _mod_name in ("X04_redis_sharded", "X05_vector_sharded"):
    try:
        _m = _load_module(_mod_name, LIVE_ENGINE_01_DIR / f"{_mod_name}.py")
        _ldb = getattr(_m, "ledger_db", None)
        if _ldb is not None and hasattr(_ldb, "record_account_activity"):
            _ldb.record_account_activity = lambda *a, **kw: None
    except Exception:
        pass

REPLIES_DB_PATH = DATA_DIR / "ps2_bsky_community_replies.db"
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
MAX_POST_AGE_DAYS = 7.0
AUTHOR_COOLDOWN_DAYS = 5
REPLY_MIN_CHARS = 95
REPLY_MAX_CHARS = 215
BSKY_SAFE_MAX_GRAPHEMES = 285
BSKY_HARD_PROTOCOL_LIMIT = 300
REPLY_MAX_TOKENS = 2500

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (THINKING AKTIF, 2500 TOKEN)
# ==============================================================================
B24_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_SANTAI_BERFAKTA",
        "label": "Mood 1 :: Abang Santai & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Balas terus pada isi cerita mereka dengan nada abang-abang Malaysia yang tenang, "
            "matang, dan bersahaja. Kongsi pandangan ringkas yang relevan tanpa ayat mengampu."
        ),
    },
    {
        "mood_id": "M2_TEGUR_SAPA_MESRA",
        "label": "Mood 2 :: Tegur Sapa Rakan Sebaya",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Tegur sapa secara mesra macam kawan lama di Malaysia bersembang. "
            "Selitkan reaksi spontan yang ikhlas dan tutup dengan satu soalan ringan yang senang dijawab."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KEDAI_KOPI",
        "label": "Mood 3 :: Borak Santai Kedai Kopi",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Gaya sembang santai petang di kedai kopi Malaysia—ringkas, ramah, ada unsur humor "
            "halus orang dewasa 30-an, dan tidak bunyi macam robot atau khidmat pelanggan."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_OTAI",
        "label": "Mood 4 :: Renungan Otai Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Gaya abang otai 35 tahun yang menghargai suasana harian dan kenangan lama. "
            "Balas dengan ayat yang hidup, mesra, dan membuatkan pemilik pos rasa seronok membalas."
        ),
    },
]

# ==============================================================================
# 2. BANK CARIAN PELBAGAI KATEGORI KOMUNITI MALAYSIA (SELARAS DENGAN B22)
# ==============================================================================
MALAYSIA_DIVERSE_COMMUNITY_QUERIES: List[Tuple[str, str]] = [
    # Makanan, Warung & Budaya Lepak MY
    ("nasi lemak", "MAKANAN_LEPAK_MY"),
    ("roti canai", "MAKANAN_LEPAK_MY"),
    ("kedai mamak", "MAKANAN_LEPAK_MY"),
    ("nasi kandar", "MAKANAN_LEPAK_MY"),
    ("char kuey teow", "MAKANAN_LEPAK_MY"),
    ("nasi kerabu", "MAKANAN_LEPAK_MY"),
    ("pasar malam", "MAKANAN_LEPAK_MY"),
    ("lapar gila", "MAKANAN_LEPAK_MY"),
    ("port makan", "MAKANAN_LEPAK_MY"),
    # Kopi Lokal, Kafe & Pencuci Mulut MY
    ("teh tarik", "KOPI_KAFE_DESSERT_MY"),
    ("kopi ais", "KOPI_KAFE_DESSERT_MY"),
    ("kopitiam", "KOPI_KAFE_DESSERT_MY"),
    ("kafe malaysia", "KOPI_KAFE_DESSERT_MY"),
    ("cendol", "KOPI_KAFE_DESSERT_MY"),
    # Bahasa Pasar & Ekspresi Harian MY
    ("korang", "BAHASA_PASAR_HARIAN_MY"),
    ("kena sidai", "BAHASA_PASAR_HARIAN_MY"),
    ("balik kerja", "BAHASA_PASAR_HARIAN_MY"),
    ("lepas kerja", "BAHASA_PASAR_HARIAN_MY"),
    ("jalan jem", "BAHASA_PASAR_HARIAN_MY"),
    ("hujan lebat", "BAHASA_PASAR_HARIAN_MY"),
    ("panas terik", "BAHASA_PASAR_HARIAN_MY"),
    ("ngantuk gila", "BAHASA_PASAR_HARIAN_MY"),
    ("hujung minggu", "BAHASA_PASAR_HARIAN_MY"),
    # Affiliate Shopee, Parcel & Peniaga Kecil MY
    ("shopee malaysia", "AFFILIATE_SHOPEE_PARCEL_MY"),
    ("beli kat shopee", "AFFILIATE_SHOPEE_PARCEL_MY"),
    ("parcel sampai", "AFFILIATE_SHOPEE_PARCEL_MY"),
    ("abang j&t", "AFFILIATE_SHOPEE_PARCEL_MY"),
    ("preloved malaysia", "PENIAGA_KECIL_BISNES_MY"),
    ("bundle malaysia", "PENIAGA_KECIL_BISNES_MY"),
    ("rezeki berniaga", "PENIAGA_KECIL_BISNES_MY"),
    # Negeri, Bandar & Transit MY
    ("kuala lumpur", "NEGERI_BANDAR_TRANSIT_MY"),
    ("shah alam", "NEGERI_BANDAR_TRANSIT_MY"),
    ("johor bahru", "NEGERI_BANDAR_TRANSIT_MY"),
    ("pulau pinang", "NEGERI_BANDAR_TRANSIT_MY"),
    ("balik kampung", "NEGERI_BANDAR_TRANSIT_MY"),
    ("naik mrt", "NEGERI_BANDAR_TRANSIT_MY"),
    ("naik lrt", "NEGERI_BANDAR_TRANSIT_MY"),
    # Sukan, Kereta Nasional & Automotif MY
    ("harimau malaya", "SUKAN_MALAYSIA_MY"),
    ("badminton malaysia", "SUKAN_MALAYSIA_MY"),
    ("kereta myvi", "ISU_TEKNOLOGI_AUTOMOTIF_MY"),
    ("proton saga", "ISU_TEKNOLOGI_AUTOMOTIF_MY"),
    ("perodua bezza", "ISU_TEKNOLOGI_AUTOMOTIF_MY"),
    ("motor kapcai", "ISU_TEKNOLOGI_AUTOMOTIF_MY"),
    # Kewangan, Kerjaya, Kampus & Kucing MY
    ("gaji masuk", "KEWANGAN_HARTANAH_KERJAYA_MY"),
    ("tengah bulan", "KEWANGAN_HARTANAH_KERJAYA_MY"),
    ("hujung bulan", "KEWANGAN_HARTANAH_KERJAYA_MY"),
    ("rumah pertama", "KEWANGAN_HARTANAH_KERJAYA_MY"),
    ("kucing oyen", "KELUARGA_KAMPUS_KUCING_MY"),
    ("anak bulus", "KELUARGA_KAMPUS_KUCING_MY"),
    ("uitm", "KELUARGA_KAMPUS_KUCING_MY"),
    # Pelancongan, Hiburan & Retro Gaming MY
    ("cameron highlands", "PELANCONGAN_RIADAH_MY"),
    ("langkawi", "PELANCONGAN_RIADAH_MY"),
    ("zaman sekolah", "HIBURAN_NOSTALGIA_MY"),
    ("kenangan lama", "HIBURAN_NOSTALGIA_MY"),
    ("budak 90an", "HIBURAN_NOSTALGIA_MY"),
    ("ps2 malaysia", "GAMER_RETRO_HANDHELD_MY"),
    ("zaman ps2", "GAMER_RETRO_HANDHELD_MY"),
    ("konsol retro", "GAMER_RETRO_HANDHELD_MY"),
    ("game retro", "GAMER_RETRO_HANDHELD_MY"),
    ("anbernic", "GAMER_RETRO_HANDHELD_MY"),
    ("miyoo mini", "GAMER_RETRO_HANDHELD_MY"),
]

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
)

MY_LOCATION_CULTURE_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "johor bahru", "penang",
    "pulau pinang", "sabah", "sarawak", "perak", "kedah", "kelantan",
    "terengganu", "pahang", "melaka", "negeri sembilan", "putrajaya",
    "cyberjaya", "shah alam", "petaling jaya", "subang", "cheras", "kajang",
    "bangi", "puchong", "ipoh", "kuantan", "kuching", "kota kinabalu",
    "ringgit", "myr", "nasi lemak", "teh tarik", "roti canai", "mamak",
    "nasi kandar", "harimau malaya", "jdt", "myvi", "bezza", "axia",
    "proton", "perodua", "kwsp", "jpj", "korang", "geng", "kena sidai",
    "balik kerja", "duitnow", "touch n go",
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
    r"(?:\.id\b|\b(?:"
    r"indonesia|jakarta|bandung|surabaya|yogyakarta|jogja|medan|makassar|semarang|padang|"
    r"palembang|bali|kalimantan|sulawesi|papua|sumatera|rupiah|wib|wita|wit|"
    r"gue|gw|lo|lu|banget|nggak|bgt|rp\s?\d|yuk|kalo|gak|bisa|sih|nih|deh|dong|"
    r"gimana|kayak|doang|aja|udah|beneran|keren|seru|bikin|cobain|cocok|kalian|"
    r"wkwkwk|anjir|anjay|cuan|gabut|mager|baper|julid|ongkir|emak|sapi|sosis|kecap|"
    r"bekasi|depok|tangerang|bogor|malang|menfess|slot|gacor|rtp|toto|parlay|shopee\.com\.br"
    r")\b)",
    re.IGNORECASE,
)

_RE_BOT_OR_NEWS_HANDLE = re.compile(
    r"(?:brid\.gy|netasgard|bot\b|news\b|poster\b|rss\b|daily\b|media\b|gazette\b|times\b|post\b|deals\b|promo\b|ofertas\b)",
    re.IGNORECASE,
)

_RE_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b", re.IGNORECASE)
_RE_MY_SIG = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MY_LOCATION_CULTURE_SIGNALS) + r")\b", re.IGNORECASE)

_RE_SYCOPHANTIC_OPENERS = re.compile(
    r"^(?:"
    r"salam\s+sejahtera(?:[,!.\s]+(?:semua|kepada\s+semua(?:\s+ahli\s+komuniti)?|rakan[\-\s]*rakan)?)?[,!.\s]*|"
    r"salam\s+(?:semua|pagi|petang|malam)(?:\s+rakan[\-\s]*rakan)?[,!.\s]*|"
    r"terima\s+kasih\s+(?:telah|kerana|atas|banyak\s+atas)\s+(?:berkongsi|hantaran)[^.!?]*[.!]\s*|"
    r"selamat\s+(?:datang\s+(?:di|ke)|kembali\s+ke)[^.!?]*[.!]\s*"
    r")",
    re.IGNORECASE,
)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)


# ==============================================================================
# 3. PENGIRA GRAPHEME & PEMBINA FACETS UTF-8 BLUESKY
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


# ==============================================================================
# 4. PANGKALAN DATA EKSKLUSIF B24 (`data/ps2_bsky_community_replies.db`)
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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cr_author_epoch ON community_replies(author_did, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cr_epoch ON community_replies(replied_epoch DESC)")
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
# 5. PENAPIS POS INDIVIDU MALAYSIA & PENJANA BALASAN ABANG 35 TAHUN (THINKING)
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


def is_eligible_malaysia_human_post(text: str, author_handle: str) -> bool:
    """
    Memastikan hantaran ditulis dalam Bahasa Melayu / konteks Malaysia oleh individu
    sebenar (bukan bot berita, bukan bahasa asing, dan bukan slanga Indonesia).
    """
    if not text or len(text.strip()) < 16:
        return False
    if _RE_BOT_OR_NEWS_HANDLE.search(author_handle or ""):
        return False
    if _RE_FOREIGN_SCRIPTS.search(text) or _RE_ID_AND_FOREIGN_BLOCK.search(f"{author_handle} {text}"):
        return False

    cleaned = re.sub(r"https?://\S+", " ", text)
    cleaned = re.sub(r"@[A-Za-z0-9._-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < 14:
        return False

    no_hashtags = re.sub(r"#\w+", " ", cleaned)
    malay_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(no_hashtags)})
    has_my = bool(_RE_MY_SIG.search(cleaned)) or (".my" in (author_handle or "").lower())

    return (malay_hits >= 2) or (malay_hits >= 1 and has_my)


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


def _clean_casual_malaysian_reply(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    if t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        txt = str(
            t03.scrub_indonesian_to_bm(
                txt,
                replace_first_person=True,
                strip_emojis=False,
                strip_hashtags=True,
                self_ref=self_ref,
            )
        )
    txt = re.sub(r"^(?:balasan|komen|jawapan|hasil|output|min|saya|admin)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"@[A-Za-z0-9._-]+", "", txt)
    # Gantikan sebarang 'admin' atau 'aku' dengan 'saya' atau 'min' sahaja untuk komen orang lain
    txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
    # Buang ayat pembuka yang terlalu skema/mengampu
    txt = _RE_SYCOPHANTIC_OPENERS.sub("", txt).strip()
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def _fit_reply_length(text: str) -> Optional[str]:
    if not text:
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
        if len(cand) >= 75 and count_graphemes(cand) <= BSKY_SAFE_MAX_GRAPHEMES:
            return cand
    if 75 <= len(text) <= REPLY_MAX_CHARS and text[-1] in ".!?" and count_graphemes(text) <= BSKY_SAFE_MAX_GRAPHEMES:
        return text
    return None


def _build_contextual_casual_fallback(post_text: str, self_ref: str) -> str:
    low = post_text.lower()
    if any(k in low for k in ("makan", "nasi", "roti", "mamak", "kopi", "teh", "lapar", "sedap")):
        return f"Fuh, baca pasal ni terus {self_ref} rasa terliur pulak! Port mana yang paling padu kat kawasan korang?"
    if any(k in low for k in ("kerja", "penat", "jem", "hujan", "gaji", "balik")):
        return f"Betul tu, {self_ref} pun kadang-kadang rasa macam tu bila hari sibuk. Harap urusan hari ni dipermudahkan ya!"
    if any(k in low for k in ("ps2", "ps1", "psp", "retro", "game", "konsol", "anbernic", "miyoo")):
        return f"Memang menggamit memori betul bila layan benda retro macam ni. Dulu {self_ref} pun habis masa kat kedai game!"
    return f"Setuju sangat dengan perkongsian ni, memang kena dengan suasana harian kita kat Malaysia. Macam mana hari ni, okay ke?"


def generate_casual_malaysian_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    post_item: Dict[str, Any],
) -> Tuple[str, str]:
    """
    Menjana 1 balasan bertegur sapa oleh persona lelaki Malaysia 35 tahun
    (bahasakan diri 'saya' atau 'min' sahaja) melalui 1 panggilan stateless
    (`llm.reset()`), mod THINKING aktif, max_tokens=2500.
    """
    self_ref = random.choice(["saya", "min"])
    post_text = str(post_item.get("text") or "")[:240]
    topic_cat = str(post_item.get("topic_group") or "KOMUNITI_MY")

    system_prompt = (
        f"Anda ialah lelaki Malaysia berumur 35 tahun yang mengendalikan akaun Bluesky 'PS2 Retro Nostalgia'.\n"
        f"GAYA ({mood['label']}): {mood['instruction']}\n\n"
        "PERATURAN WAJIB:\n"
        f"1. Apabila membalas di komen orang lain, bahasakan diri sendiri sebagai '{self_ref}' SAHAJA "
        "(DILARANG guna 'admin', 'aku', 'gue', 'gw').\n"
        "2. Gunakan gaya tegur sapa lelaki 35 tahun di Malaysia yang santai, mesra, ikhlas, dan matang "
        f"(panjang sasaran {REPLY_MIN_CHARS} hingga {REPLY_MAX_CHARS} aksara).\n"
        "3. DILARANG ayat mengampu atau skema seperti 'Salam sejahtera', 'Terima kasih telah berkongsi', "
        "'Terima kasih atas hantaran', 'kawan!', atau menyebut '@username'.\n"
        "4. Jangan paksa topik PS2/game jika pos mereka tentang makanan, kerja, cuaca, atau kehidupan harian—balas ikut topik mereka.\n"
        "5. DILARANG perkataan Indonesia ('bisa', 'banget', 'nggak', 'udah', 'gimana', 'kayak'), hashtag (#), atau pautan URL."
    )

    user_prompt = (
        f"Kategori Topik: {topic_cat}\n"
        f"Hantaran rakan komuniti Malaysia: \"{post_text}\"\n\n"
        f"Fikirkan dahulu dalam <think>...</think> tentang respon tegur sapa paling natural sebagai lelaki 35 tahun "
        f"yang bahasakan diri '{self_ref}', kemudian tulis 1-2 ayat balasan ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara):"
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
        cleaned = _clean_casual_malaysian_reply(raw_out, self_ref=self_ref)
        fitted = _fit_reply_length(cleaned)
        if fitted:
            return fitted, self_ref

    return _build_contextual_casual_fallback(post_text, self_ref=self_ref), self_ref


# ==============================================================================
# 6. KLIEN BLUESKY AT PROTOCOL (CARI POS ASAL PELBAGAI KATEGORI <= 7 HARI)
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

    def search_recent_original_posts_7d(
        self,
        replied_uris: Set[str],
        recent_author_dids: Set[str],
        sample_queries: int = 24,
    ) -> List[Dict[str, Any]]:
        """
        Mencari pos asal individu Malaysia (bukan balasan orang lain & bukan portal berita)
        dalam tempoh 7 hari terkini merentasi pelbagai kategori komuniti.
        """
        now_utc = datetime.now(timezone.utc)
        pool: List[Dict[str, Any]] = []
        seen_uris: Set[str] = set()
        seen_authors_in_pool: Set[str] = set()

        queries_shuffled = list(MALAYSIA_DIVERSE_COMMUNITY_QUERIES)
        random.shuffle(queries_shuffled)
        chosen_queries = queries_shuffled[:sample_queries]

        for kw, topic_group in chosen_queries:
            for lang_param in ("ms", None):
                params: Dict[str, Any] = {"q": kw, "limit": 30, "sort": "latest"}
                if lang_param:
                    params["lang"] = lang_param
                try:
                    resp = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        headers=self._headers(),
                        params=params,
                        timeout=20,
                    )
                    if resp.status_code != 200:
                        continue
                    for post in resp.json().get("posts") or []:
                        p_uri = str(post.get("uri") or "")
                        p_cid = str(post.get("cid") or "")
                        if not p_uri or not p_cid or p_uri in replied_uris or p_uri in seen_uris:
                            continue

                        author = post.get("author") or {}
                        adid = str(author.get("did") or "")
                        ahandle = str(author.get("handle") or "")
                        if not adid or adid == self.did or adid in recent_author_dids or adid in seen_authors_in_pool:
                            continue

                        rec = post.get("record") or {}
                        if rec.get("reply") is not None:
                            continue

                        created_at = str(rec.get("createdAt") or post.get("indexedAt") or "")
                        age_days = _parse_iso_age_days(created_at, now_utc)
                        if age_days is None or age_days < 0 or age_days > MAX_POST_AGE_DAYS:
                            continue

                        txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                        if not is_eligible_malaysia_human_post(txt, ahandle):
                            continue

                        seen_uris.add(p_uri)
                        seen_authors_in_pool.add(adid)

                        root_ref = {"uri": p_uri, "cid": p_cid}
                        pool.append(
                            {
                                "uri": p_uri,
                                "cid": p_cid,
                                "root_ref": root_ref,
                                "parent_ref": root_ref,
                                "author_did": adid,
                                "author_handle": ahandle,
                                "topic_group": topic_group,
                                "keyword": kw,
                                "age_days": round(age_days, 2),
                                "text": txt[:240],
                            }
                        )
                except Exception:
                    continue
                time.sleep(0.14)

        # Pelbagaikan susunan kategori supaya tidak tertumpu pada 1 kategori sahaja
        random.shuffle(pool)
        pool.sort(key=lambda x: (x["age_days"] > 2.0, x["age_days"]))
        return pool

    def post_reply(
        self,
        *,
        reply_text: str,
        root_ref: Dict[str, str],
        parent_ref: Dict[str, str],
    ) -> str:
        if count_graphemes(reply_text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Balasan melebihi 300 grapheme ({count_graphemes(reply_text)}).")

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": reply_text,
            "langs": ["ms"],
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
# 7. ORKESTRATOR UTAMA CLI (`B24`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="B24: Enjin Sembang Balas Santai Komuniti Malaysia di Bluesky (20 Pos Pelbagai Kategori)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Bluesky.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per run (lalai: 20).")
    parser.add_argument("--delay", type=float, default=12.0, help="Jeda purata (saat) antara setiap balasan (lalai: 12.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(20, int(args.limit)))
    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    run_env = "GITHUB_ACTIONS" if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else "LOCAL_WSL"

    store = BskyCommunityReplyStore(REPLIES_DB_PATH)
    replied_uris = store.get_replied_post_uris()
    recent_author_dids = store.get_recently_replied_author_dids(AUTHOR_COOLDOWN_DAYS)
    last_mood_id = store.get_last_mood_id()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: SEMBANG BALAS KOMUNITI BLUESKY (B24)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Persona: Lelaki MY 35 Tahun ('saya'/'min')\n"
            f"Sasaran: {target_replies} Pos Pelbagai Kategori (<= {int(MAX_POST_AGE_DAYS)} Hari | Cooldown Penulis: {AUTHOR_COOLDOWN_DAYS} Hari | THINKING 2500 Token)[/dim]",
            border_style="cyan",
        )
    )

    client = BlueskyCommunityReplyClient(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    client.login()

    with console.status("[bold cyan]Mencari pos asal segar individu Malaysia (<= 7 hari) merentasi pelbagai kategori...[/bold cyan]"):
        candidates = client.search_recent_original_posts_7d(
            replied_uris=replied_uris,
            recent_author_dids=recent_author_dids,
            sample_queries=26,
        )

    console.print(
        f"[cyan]🔎 Ditemui [bold]{len(candidates)}[/bold] pos asal individu Malaysia layak (<= 7 hari) daripada penulis berbeza.[/cyan]"
    )

    llm = _load_qwen_llm()
    sent_rows: List[Dict[str, str]] = []
    session_authors_seen: Set[str] = set()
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

            sent_rows.append(
                {
                    "no": str(len(sent_rows) + 1),
                    "handle": f"@{item['author_handle']}",
                    "category": item["topic_group"],
                    "age_days": str(item["age_days"]),
                    "mood": chosen_mood["mood_id"],
                    "pronoun": used_pronoun,
                    "chars": str(len(reply_txt)),
                    "post_preview": item["text"][:55],
                    "reply_text": reply_txt,
                    "reply_uri": reply_uri,
                }
            )
            console.print(
                f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{item['author_handle']} "
                f"[{item['topic_group']}] ({item['age_days']}h | {chosen_mood['mood_id']} | '{used_pronoun}' | {len(reply_txt)} aks):[/green] {reply_txt}"
            )

            if not args.dry_run and len(sent_rows) < target_replies:
                time.sleep(max(4.0, args.delay + random.uniform(-2.0, 4.0)))
    finally:
        try:
            if hasattr(llm, "close"):
                llm.close()
        except Exception:
            pass

    tbl = Table(
        title=f"Ringkasan Balasan Komuniti Malaysia B24 ({len(sent_rows)}/{target_replies})",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Penulis", style="cyan")
    tbl.add_column("Kategori", style="green")
    tbl.add_column("Mood", style="magenta")
    tbl.add_column("Aks", justify="right")
    tbl.add_column("Teks Balasan Tegur Sapa ('saya'/'min')", style="white")
    for r in sent_rows:
        tbl.add_row(r["no"], r["handle"], r["category"], r["mood"], r["chars"], r["reply_text"])
    console.print(tbl)

    report = {
        "status": "DRY_RUN" if args.dry_run else "COMPLETED",
        "run_at_iso": now_myt.isoformat(),
        "run_env": run_env,
        "target_replies": target_replies,
        "sent_count": len(sent_rows),
        "db_path": str(REPLIES_DB_PATH),
        "items": sent_rows,
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[dim]Laporan JSON disimpan di: {LAST_REPORT_JSON}[/dim]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
