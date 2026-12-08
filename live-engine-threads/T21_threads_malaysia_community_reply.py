#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN AUTO-BALAS KOMEN & SEBUTAN THREADS (T21)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T21_threads_malaysia_community_reply.py
#
# FUNGSI UTAMA:
# 1. Pengurusan Token Hibrid Redis melalui `T02_threads_config_loader`:
#    - Memuatkan token aktif terkini Threads (`@ps2retro.my`) terus daripada
#      Upstash Redis (`ps2n_threads_auth:active_token_permanent`) atau `.env.local`.
# 2. Pengumpulan Komen Pengikut & Sebutan Sebenar pada `@ps2retro.my`:
#    - Mengimbas hantaran terkini `@ps2retro.my` (`GET /v1.0/{user_id}/threads`)
#      dan mengekstrak komen pengikut (`/{media_id}/conversation` & `/{media_id}/replies`)
#      beserta medan `replied_to` bagi melangkau komen yang sudah dibalas sendiri
#      secara manual.
#    - Mengimbas sebutan masuk (`GET /v1.0/{user_id}/mentions`) daripada komuniti.
#    - Berfungsi 100% dalam mod Development/Live Meta menggunakan skop sedia ada
#      (`threads_basic`, `threads_read_replies`, `threads_manage_replies`,
#      `threads_manage_mentions`).
# 3. Integrasi OCR `384px` (`B07_bsky_community_vision_ocr`) & Pembersih BM (`T03`):
#    - Membaca imej/thumbnail video pada komen pengikut secara stateless
#      (1 gambar = 1 panggilan `llm.reset()`), kemudian menyahmuat VLM sebelum LLM teks.
# 4. Persona Lelaki Malaysia 35 Tahun & 4 Mood Penalaan Stabil (`0.30` - `0.52`):
#    - Membalas dalam Bahasa Melayu Malaysia (`"saya"` / `"min"`) atau Bahasa Inggeris
#      santai mengikut bahasa komen pengikut, dengan `THINKING` 2500 Token (`llm.reset()`).
# 5. Rekod Eksklusif: Menyimpan sejarah balasan ke `data/ps2_threads_community_replies.db`
#    (maksimum 8 balasan per sesi, elak balas komen sama berulang kali).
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
# KONFIGURASI LALUAN, PERSEKITARAN & PEMUATAN MODUL T21
# ==============================================================================
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
BLUESKY_DIR = PROJECT_ROOT / "live-engine-bsky"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"
OCR_WORK_DIR = TEMP_DIR / "t21_b07_ocr_run"

for _sys_p in (CURRENT_DIR, PROJECT_ROOT, LIVE_ENGINE_01_DIR, BLUESKY_DIR):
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
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
_b07: Any = _load_module("B07_bsky_community_vision_ocr", BLUESKY_DIR / "B07_bsky_community_vision_ocr.py")
bsky_community_ocr: Any = getattr(_b07, "bsky_community_ocr")

try:
    t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")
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

THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
THREADS_REPLIES_DB_PATH = DATA_DIR / "ps2_threads_community_replies.db"
LAST_REPORT_JSON = TEMP_DIR / "t21_last_community_reply_report.json"

MYT = timezone(timedelta(hours=8))

DEFAULT_REPLY_LIMIT = 8
MAX_CLI_REPLY_LIMIT = 20
MAX_COMMENT_AGE_DAYS = 14.0
MAX_REPLIES_PER_USER_24H = 2
FULL_POST_READ_CHARS = 300
REPLY_MIN_CHARS = 85
REPLY_MAX_CHARS = 220
THREADS_SAFE_MAX_CHARS = 450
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
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (THINKING AKTIF, 2500 TOKEN)
# ==============================================================================
T21_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_SANTAI_BERFAKTA",
        "label": "Mood 1 :: Abang Santai & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Balas terus pada komen atau soalan pengikut dengan nada lelaki Malaysia 35 tahun "
            "yang tenang, neutral, dan bersahaja. Kongsi maklum balas ringkas tanpa ayat mengampu."
        ),
    },
    {
        "mood_id": "M2_TEGUR_SAPA_MESRA",
        "label": "Mood 2 :: Tegur Sapa Rakan Komuniti",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Layan komen pengikut macam rakan sekopi di Malaysia bersembang. "
            "Selitkan reaksi spontan yang ikhlas dan tutup dengan satu soalan ringan yang senang dijawab."
        ),
    },
    {
        "mood_id": "M3_LEMBUT_BEREMPATI",
        "label": "Mood 3 :: Lembut, Ramah & Berempati",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Gaya rakan sekopi yang lembut, ramah, dan penuh empati ringan. Sentiasa menghargai "
            "komen pengikut dengan sopan—DILARANG sama sekali mengkritik, menyalahkan, atau menegur orang."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_OTAI",
        "label": "Mood 4 :: Renungan Matang Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Gaya abang otai 35 tahun yang menghargai kenangan gaming retro, teknologi, dan sokongan komuniti. "
            "Balas dengan ayat yang hidup, berjiwa, dan membuatkan pengikut selesa terus berbual."
        ),
    },
]

# ==============================================================================
# 2. PENAPIS ISU SENSITIF, NADA NEGATIF & PENGESAN BAHASA / JANTINA
# ==============================================================================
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
    "pun", "pulak", "weh", "wei", "alhamdulillah", "terima", "kasih", "min",
)

MY_LOCATION_CULTURE_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "johor bahru", "penang",
    "pulau pinang", "sabah", "sarawak", "perak", "kedah", "kelantan",
    "terengganu", "pahang", "melaka", "negeri sembilan", "putrajaya",
    "cyberjaya", "shah alam", "petaling jaya", "subang", "cheras", "kajang",
    "bangi", "puchong", "ipoh", "kuantan", "kuching", "kota kinabalu",
    "ringgit", "myr", "nasi lemak", "teh tarik", "roti canai", "mamak",
    "nasi kandar", "harimau malaya", "jdt", "myvi", "perodua", "korang",
    "geng", "balik kerja", "shopee", "lazada",
)

_RE_ENGLISH_FUNCTION_WORDS = re.compile(
    r"\b(?:the|and|with|for|from|this|that|these|those|have|has|had|was|were|are|you|your|their|our|just|like|what|when|where|how|why|into|about|which|love|great|awesome|cool|nice)\b",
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

_RE_SYCOPHANTIC_OPENERS = re.compile(
    r"^(?:"
    r"salam\s+sejahtera(?:[,!.\s]+(?:semua|kepada\s+semua(?:\s+ahli\s+komuniti)?|rakan[\-\s]*rakan)?)?[,!.\s]*|"
    r"salam\s+(?:semua|pagi|petang|malam|min)(?:\s+rakan[\-\s]*rakan)?[,!.\s]*|"
    r"(?:min|saya|admin|cikgu)\s*,\s*|"
    r"sungguh\s+menarik\s+melihat\s+|"
    r"terima\s+kasih\s+(?:telah|kerana|atas|banyak\s+atas)\s+(?:berkongsi|hantaran)[^.!?]*[.!]\s*|"
    r"selamat\s+(?:datang\s+(?:di|ke)|kembali\s+ke)[^.!?]*[.!]\s*"
    r")",
    re.IGNORECASE,
)

_RE_JUDGMENT_OR_COMMAND_OUTPUT = re.compile(
    r"\b(?:"
    r"senget|bodoh|gila\s+betul|lebih\s+baik\s+(?:kita\s+)?elakkan|sila\s+baca|jangan\s+(?:lupa\s+)?(?:letak|guna|buat)|"
    r"terlalu\s+provokatif|tidak\s+sesuai\s+untuk\s+dibincang"
    r")\b",
    re.IGNORECASE,
)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)

_RE_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b", re.IGNORECASE)
_RE_MY_SIG = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MY_LOCATION_CULTURE_SIGNALS) + r")\b", re.IGNORECASE)

MALE_INDICATORS: Tuple[str, ...] = (
    "muhammad", "mohd", "muhd", "ahmad", "amir", "amirul", "hafiz", "syafiq",
    "azlan", "faiz", "faizal", "haziq", "irfan", "rizal", "hakim", "danial",
    "aiman", "farhan", "iqbal", "khairul", "nizam", "firdaus", "luqman",
    "abang", "abg", "bro", "brader", "ayah", "papa", "suami", "encik",
)

FEMALE_INDICATORS: Tuple[str, ...] = (
    "nur", "nurul", "siti", "aisyah", "farah", "nabilah", "aina", "syahirah",
    "intan", "puteri", "putri", "alia", "alya", "amira", "amirah", "balqis",
    "fatimah", "hanis", "hidayah", "izzati", "nadia", "najwa", "natasha",
    "sarah", "sofia", "suraya", "syafiqah", "yasmin", "zulaikha", "zahra",
    "akak", "kak", "sis", "ummi", "umi", "mama", "ibu", "puan", "isteri",
)

_RE_MALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALE_INDICATORS) + r")\b", re.IGNORECASE)
_RE_FEMALE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in FEMALE_INDICATORS) + r")\b", re.IGNORECASE)


def build_malaysia_temporal_context(now_myt: datetime) -> str:
    day_name = MALAY_DAYS_MAP.get(now_myt.weekday(), "")
    month_name = MALAY_MONTHS_MAP.get(now_myt.month, "")
    dom = now_myt.day
    period_label = "awal bulan" if dom <= 10 else ("pertengahan bulan" if dom <= 20 else "akhir bulan")
    season_label = (
        "musim monsun timur laut / hujan petang & akhir tahun"
        if now_myt.month in (11, 12, 1)
        else ("musim panas & cuaca kering" if now_myt.month in (2, 3, 4) else "suasana cuaca tropika biasa")
    )
    return (
        f"{day_name}, {dom} {month_name} {now_myt.year} ({now_myt.strftime('%H:%M')} waktu Malaysia) | "
        f"Fasa: {period_label} | Musim: {season_label}"
    )


def detect_author_gender(username: str, text: str) -> str:
    blob = f"{username} {text}".lower()
    m_hits = len(_RE_MALE.findall(blob))
    f_hits = len(_RE_FEMALE.findall(blob))
    if f_hits > m_hits:
        return "WANITA"
    if m_hits > f_hits:
        return "LELAKI"
    return "NEUTRAL"


# ==============================================================================
# PANGKALAN DATA EKSKLUSIF T21 (`data/ps2_threads_community_replies.db`)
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


class ThreadsCommunityReplyStore:
    def __init__(self, db_path: Path = THREADS_REPLIES_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_community_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL UNIQUE,
                    author_username TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    published_reply_id TEXT NOT NULL,
                    replied_epoch INTEGER NOT NULL,
                    replied_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tcr_author ON threads_community_replies(author_username, replied_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tcr_epoch ON threads_community_replies(replied_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_replied_thread_ids(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT thread_id FROM threads_community_replies").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_user_reply_counts_24h(self) -> Dict[str, int]:
        cutoff_ep = int(time.time()) - 86400
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT LOWER(author_username), COUNT(*)
                FROM threads_community_replies
                WHERE replied_epoch >= ?
                GROUP BY LOWER(author_username)
                """,
                (cutoff_ep,),
            ).fetchall()
            return {str(r[0]): int(r[1]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_last_mood_id(self) -> str:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT mood_id FROM threads_community_replies ORDER BY replied_epoch DESC LIMIT 1").fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            conn.close()

    def save_reply(
        self,
        *,
        thread_id: str,
        author_username: str,
        source_mode: str,
        mood_id: str,
        reply_text: str,
        published_reply_id: str,
        replied_epoch: int,
        replied_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO threads_community_replies (
                    thread_id, author_username, source_mode, mood_id,
                    reply_text, published_reply_id, replied_epoch, replied_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    author_username,
                    source_mode,
                    mood_id,
                    reply_text,
                    published_reply_id,
                    replied_epoch,
                    replied_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# KLIEN GRAPH API THREADS (KOMEN PENGIKUT PADA POS @ps2retro.my & SEBUTAN)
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


def _extract_replied_to_id(item: Dict[str, Any]) -> str:
    rt = item.get("replied_to")
    if isinstance(rt, dict):
        return str(rt.get("id") or "").strip()
    if isinstance(rt, str):
        return rt.strip()
    return ""


def classify_eligible_follower_interaction(
    text: str,
    username: str,
    has_media: bool = False,
) -> Optional[Dict[str, str]]:
    clean_txt = re.sub(r"https?://\S+", " ", text or "").strip()
    clean_no_mentions = re.sub(r"@[A-Za-z0-9._-]+", " ", clean_txt).strip()
    if len(clean_no_mentions) < 2 and not has_media:
        return None

    blob = f"{username} {clean_txt}"
    if _RE_SENSITIVE_TOPICS.search(blob) or _RE_NEGATIVE_TOXIC_VIBE.search(blob):
        return None

    malay_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(clean_no_mentions)})
    en_hits = len(_RE_ENGLISH_FUNCTION_WORDS.findall(clean_no_mentions))
    has_my = bool(_RE_MY_SIG.search(blob)) or (".my" in (username or "").lower())

    if has_my or malay_hits >= 1:
        region_bucket = "MY"
        post_lang = "BM"
    elif en_hits >= 1:
        region_bucket = "INTL"
        post_lang = "EN"
    else:
        region_bucket = "MY"
        post_lang = "BM"

    return {"region_bucket": region_bucket, "post_lang": post_lang}


class ThreadsFollowerEngagementClient:
    def __init__(self, access_token: str, user_id: str, username: str) -> None:
        self.access_token = access_token.strip()
        self.user_id = user_id.strip()
        self.username = username.strip().lstrip("@")
        self.scanned_own_posts = 0
        self.raw_replies_seen = 0
        self.raw_mentions_seen = 0
        self.skipped_manual_replied = 0

    def _get(self, path: str, params: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        full_params = dict(params)
        full_params["access_token"] = self.access_token
        try:
            resp = requests.get(f"{THREADS_GRAPH_BASE}/{path.lstrip('/')}", params=full_params, timeout=22)
            data = resp.json() if resp.text else {}
            return resp.status_code, data
        except Exception as exc:
            return 0, {"error": {"message": str(exc)}}

    def collect_follower_replies_and_mentions(
        self,
        *,
        replied_ids: Set[str],
        user_counts_24h: Dict[str, int],
        target_pool_size: int = 30,
    ) -> List[Dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        candidates: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        session_user_counts: Dict[str, int] = dict(user_counts_24h)
        manually_replied_target_ids: Set[str] = set()

        # 1. Baca hantaran & rekod balasan terkini @ps2retro.my (`/{user_id}/threads`)
        st_t, data_t = self._get(
            f"{self.user_id}/threads",
            {"fields": "id,text,timestamp,has_replies,is_reply,replied_to", "limit": 30},
        )
        own_items = data_t.get("data") if (st_t == 200 and isinstance(data_t.get("data"), list)) else []
        for own_item in own_items:
            if own_item.get("is_reply"):
                rt_id = _extract_replied_to_id(own_item)
                if rt_id:
                    manually_replied_target_ids.add(rt_id)

        reply_fields = "id,username,text,timestamp,media_type,media_url,thumbnail_url,permalink,hide_status,replied_to"

        def _try_ingest(
            item: Dict[str, Any],
            *,
            source_mode: str,
            parent_post_text: str = "",
            parent_post_id: str = "",
        ) -> bool:
            tid = str(item.get("id") or "").strip()
            uname = str(item.get("username") or "").strip().lstrip("@")
            if not tid or not uname or tid in replied_ids or tid in seen_ids:
                return False
            if uname.lower() == self.username.lower():
                return False
            if tid in manually_replied_target_ids:
                self.skipped_manual_replied += 1
                return False

            hide_status = str(item.get("hide_status") or "").upper()
            if hide_status == "HIDDEN":
                return False

            u_low = uname.lower()
            if session_user_counts.get(u_low, 0) >= MAX_REPLIES_PER_USER_24H:
                return False

            ts = str(item.get("timestamp") or "")
            age_days = _parse_iso_age_days(ts, now_utc)
            if age_days is not None and (age_days < 0 or age_days > MAX_COMMENT_AGE_DAYS):
                return False

            mtype = str(item.get("media_type") or "TEXT").upper()
            murl = str(item.get("media_url") or "").strip()
            turl = str(item.get("thumbnail_url") or "").strip()
            visual_url = turl if mtype == "VIDEO" else (murl or turl)
            txt = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()

            verdict = classify_eligible_follower_interaction(
                txt,
                uname,
                has_media=bool(visual_url),
            )
            if verdict is None:
                return False

            seen_ids.add(tid)
            session_user_counts[u_low] = session_user_counts.get(u_low, 0) + 1
            candidates.append(
                {
                    "thread_id": tid,
                    "author_username": uname,
                    "permalink": str(item.get("permalink") or ""),
                    "media_type": mtype,
                    "visual_url": visual_url,
                    "source_mode": source_mode,
                    "parent_post_id": parent_post_id,
                    "parent_post_text": parent_post_text[:FULL_POST_READ_CHARS],
                    "region_bucket": verdict["region_bucket"],
                    "post_lang": verdict["post_lang"],
                    "gender": detect_author_gender(uname, txt),
                    "age_days": round(age_days, 2) if age_days is not None else 0.1,
                    "text": txt[:FULL_POST_READ_CHARS],
                    "ocr_summary": "",
                }
            )
            return True

        # 2. Imbas `/{media_id}/conversation` & `/{media_id}/replies` pada pos induk @ps2retro.my
        for own_post in own_items:
            if len(candidates) >= target_pool_size:
                break
            if own_post.get("is_reply"):
                continue
            oid = str(own_post.get("id") or "").strip()
            if not oid:
                continue
            self.scanned_own_posts += 1
            parent_txt = re.sub(r"\s+", " ", str(own_post.get("text") or "")).strip()

            conv_items: List[Dict[str, Any]] = []
            st_c, data_c = self._get(f"{oid}/conversation", {"fields": reply_fields, "limit": 50})
            if st_c == 200 and isinstance(data_c.get("data"), list):
                conv_items = list(data_c["data"])
                # Kesan semua komen yang sudah mempunyai balasan daripada `@ps2retro.my` melalui `replied_to`
                for c_row in conv_items:
                    c_uname = str(c_row.get("username") or "").strip().lstrip("@").lower()
                    if c_uname == self.username.lower():
                        rt_id = _extract_replied_to_id(c_row)
                        if rt_id and rt_id != oid:
                            manually_replied_target_ids.add(rt_id)

            for c_row in conv_items:
                if len(candidates) >= target_pool_size:
                    break
                self.raw_replies_seen += 1
                _try_ingest(
                    c_row,
                    source_mode="perbualan_pos_sendiri",
                    parent_post_text=parent_txt,
                    parent_post_id=oid,
                )

            if len(candidates) < target_pool_size:
                st_r, data_r = self._get(f"{oid}/replies", {"fields": reply_fields, "limit": 25})
                if st_r == 200 and isinstance(data_r.get("data"), list):
                    for rep in data_r["data"]:
                        if len(candidates) >= target_pool_size:
                            break
                        self.raw_replies_seen += 1
                        _try_ingest(
                            rep,
                            source_mode="komen_pos_sendiri",
                            parent_post_text=parent_txt,
                            parent_post_id=oid,
                        )
            time.sleep(0.12)

        # 3. Imbas sebutan masuk kepada @ps2retro.my (`/{user_id}/mentions`)
        if len(candidates) < target_pool_size:
            st_m, data_m = self._get(
                f"{self.user_id}/mentions",
                {"fields": "id,username,text,timestamp,media_type,media_url,thumbnail_url,permalink,replied_to", "limit": 25},
            )
            if st_m == 200 and isinstance(data_m.get("data"), list):
                for m_item in data_m["data"]:
                    self.raw_mentions_seen += 1
                    _try_ingest(
                        m_item,
                        source_mode="sebutan_mention",
                        parent_post_text="",
                        parent_post_id="",
                    )

        candidates.sort(key=lambda x: x["age_days"])
        return candidates[:target_pool_size]

    def publish_reply(self, *, reply_to_id: str, reply_text: str) -> str:
        create_resp = requests.post(
            f"{THREADS_GRAPH_BASE}/{self.user_id}/threads",
            data={
                "media_type": "TEXT",
                "text": reply_text,
                "reply_to_id": reply_to_id,
                "access_token": self.access_token,
            },
            timeout=25,
        )
        c_data = create_resp.json() if create_resp.text else {}
        creation_id = str(c_data.get("id") or "").strip()
        if create_resp.status_code != 200 or not creation_id:
            raise RuntimeError(f"Gagal cipta container balasan Threads ({create_resp.status_code}): {json.dumps(c_data)}")

        time.sleep(2.0)
        pub_resp = requests.post(
            f"{THREADS_GRAPH_BASE}/{self.user_id}/threads_publish",
            data={
                "creation_id": creation_id,
                "access_token": self.access_token,
            },
            timeout=25,
        )
        p_data = pub_resp.json() if pub_resp.text else {}
        pub_id = str(p_data.get("id") or "").strip()
        if pub_resp.status_code != 200 or not pub_id:
            raise RuntimeError(f"Gagal terbit balasan Threads ({pub_resp.status_code}): {json.dumps(p_data)}")
        return pub_id


# ==============================================================================
# IMBASAN VISUAL B07 (384PX) & PENJANA BALASAN PERSONA 35 TAHUN (`T21`)
# ==============================================================================
def run_b07_ocr_for_threads_candidates(
    candidates: List[Dict[str, Any]],
    max_posts_to_scan: int,
) -> Tuple[List[Dict[str, Any]], int, int]:
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    safe_list: List[Dict[str, Any]] = []
    vlm_calls = 0
    dropped_unsafe = 0

    try:
        for idx, item in enumerate(candidates, 1):
            v_url = str(item.get("visual_url") or "").strip()
            if not v_url or len(safe_list) >= max_posts_to_scan:
                safe_list.append(item)
                continue

            post_dir = OCR_WORK_DIR / f"t21_{idx:03d}"
            ocr_out = bsky_community_ocr.analyze_post_images_up_to_2(
                image_sources=[v_url],
                post_caption_hint=str(item.get("text") or "")[:FULL_POST_READ_CHARS],
                temp_work_dir=post_dir,
                auto_unload=False,
                source_labels=["Media Komen Threads"],
            )
            shutil.rmtree(post_dir, ignore_errors=True)
            vlm_calls += int(ocr_out.get("vlm_calls") or 0)

            if not bool(ocr_out.get("is_safe_to_reply", True)):
                dropped_unsafe += 1
                console.print(f"  [yellow]🚫 Gugur komen Threads @{item['author_username']} (Visual sensitif B07)[/yellow]")
                continue

            ocr_sum = str(ocr_out.get("ocr_summary") or "").strip()
            if ocr_sum:
                item["ocr_summary"] = ocr_sum
                console.print(
                    f"  [cyan]🖼️ Ulasan B07 OCR @{item['author_username']} (384px):[/cyan] [white]{ocr_sum}[/white]"
                )
            safe_list.append(item)
    finally:
        try:
            bsky_community_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe_list, vlm_calls, dropped_unsafe


def _load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = cfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(model_path=str(model_path), n_ctx=4096, n_threads=4, n_gpu_layers=0, verbose=False)
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=4096,
        n_threads=4,
        verbose=False,
    )


def _clean_threads_reply(raw_text: str, self_ref: str, gender: str, post_lang: str) -> str:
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
    txt = re.sub(r"^(?:balasan|komen|jawapan|reply|min|saya|admin)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"@[A-Za-z0-9._-]+", "", txt)
    if post_lang == "BM":
        txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
        txt = re.sub(r",\s*Min(?=[?!.,\s]|$)", "", txt)
        if self_ref == "saya":
            txt = re.sub(r"\bMin\b", "saya", txt)
        else:
            txt = re.sub(r"\bMin\b", "min", txt)
        if gender == "WANITA":
            txt = re.sub(r"\bbro\b", "sis", txt, flags=re.IGNORECASE)
    txt = _RE_SYCOPHANTIC_OPENERS.sub("", txt).strip()
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def _fit_threads_length(text: str) -> Optional[str]:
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
        if REPLY_MIN_CHARS <= len(cand) <= REPLY_MAX_CHARS and len(cand) <= THREADS_SAFE_MAX_CHARS:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cand
    if REPLY_MIN_CHARS <= len(text) <= THREADS_SAFE_MAX_CHARS and text[-1] in ".!?":
        return text
    return None


def generate_threads_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    item: Dict[str, Any],
    temporal_context: str,
) -> Tuple[str, str]:
    post_lang = str(item.get("post_lang") or "BM")
    self_ref = "I" if post_lang == "EN" else random.choice(["saya", "min"])
    gender = str(item.get("gender") or "NEUTRAL")
    comment_text = str(item.get("text") or "")[:FULL_POST_READ_CHARS]
    parent_post_text = str(item.get("parent_post_text") or "")[:FULL_POST_READ_CHARS]
    ocr_summary = str(item.get("ocr_summary") or "").strip()
    source_mode = str(item.get("source_mode") or "komen_pos_sendiri")

    if post_lang == "EN":
        sys_prompt = (
            "You are a friendly 35-year-old Malaysian tech and retro gaming enthusiast running the Threads account '@ps2retro.my'.\n"
            f"STYLE ({mood['label']}): {mood['instruction']}\n"
            "You are replying directly to a follower who commented on your Threads post or mentioned @ps2retro.my.\n"
            "Write 1 to 2 warm, natural, appreciative English sentences (85 to 220 characters) ending with one light question. "
            "No hashtags, no URLs, no @mentions, no lecturing."
        )
    else:
        if gender == "LELAKI":
            gender_guide = "Pengkomen ialah LELAKI: gunakan gaya santai rakan sebaya Malaysia (boleh selit 'bro' atau 'geng' jika sesuai)."
        elif gender == "WANITA":
            gender_guide = "Pengkomen ialah WANITA: gunakan bahasa lembut, beradab, dan menghormati (dilarang 'bro' atau slanga kasar)."
        else:
            gender_guide = "Jantina pengkomen NEUTRAL: gunakan gaya sembang santai Malaysia yang ramah dan beradab."

        sys_prompt = (
            "Anda ialah lelaki Malaysia berumur 35 tahun yang mengendalikan akaun Threads '@ps2retro.my'.\n"
            f"GAYA ({mood['label']}): {mood['instruction']}\n"
            f"PENYESUAIAN SAPAAN: {gender_guide}\n"
            f"Bahasakan diri sendiri sebagai '{self_ref}' SAHAJA (dilarang 'admin', 'aku', 'gue'). "
            "Anda sedang membalas komen pengikut pada hantaran @ps2retro.my atau sebutan mereka. "
            "Tulis 1 hingga 2 ayat Bahasa Melayu Malaysia yang ceria, neutral, santai, dan menghargai komen mereka "
            f"({REPLY_MIN_CHARS} hingga {REPLY_MAX_CHARS} aksara) serta tutup dengan satu soalan ringan. "
            "Dilarang hashtag, URL, @mention, ayat mengampu ('Salam sejahtera', 'Terima kasih telah berkongsi'), atau menegur orang."
        )

    parent_line = f"\nKonteks Hantaran Asal @ps2retro.my: \"{parent_post_text}\"" if parent_post_text else ""
    ocr_line = f"\nButiran Visual Komen (OCR B07): {ocr_summary}" if ocr_summary else ""
    usr_prompt = (
        f"Konteks Masa Latar: {temporal_context}\n"
        f"Jenis Interaksi: {source_mode} | Bahasa: {post_lang} | Jantina: {gender}{parent_line}\n"
        f"Komen / Sebutan Pengikut (@{item['author_username']}): \"{comment_text}\"{ocr_line}\n\n"
        f"Susun fikiran dalam <think>...</think> supaya jawapan tepat dengan konteks pos asal dan komen pengikut, "
        f"kemudian tulis 1-2 ayat balasan mesra ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara):"
    )

    for _ in range(1, 5):
        if hasattr(llm, "reset"):
            llm.reset()
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": usr_prompt},
            ],
            "temperature": float(mood["temperature"]),
            "top_p": float(mood["top_p"]),
            "top_k": int(mood["top_k"]),
            "repeat_penalty": float(mood["repeat_penalty"]),
            "max_tokens": REPLY_MAX_TOKENS,
        }
        try:
            resp: Any = llm.create_chat_completion(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            resp = llm.create_chat_completion(**call_kwargs)

        raw = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = _clean_threads_reply(raw, self_ref=self_ref, gender=gender, post_lang=post_lang)
        fitted = _fit_threads_length(cleaned)
        if fitted:
            return fitted, self_ref

    if post_lang == "EN":
        return "Appreciate you dropping by and sharing your thoughts on this! What is your favorite classic title or setup memory?", self_ref
    return f"Seronok baca komen ni, {self_ref} memang hargai sokongan geng komuniti di Threads! Ada tajuk kegemaran yang masih teringat sampai sekarang ke?", self_ref


# ==============================================================================
# ORKESTRATOR UTAMA CLI (`T21`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="T21: Enjin Auto-Balas Komen Pengikut & Sebutan pada @ps2retro.my (Token Redis T02 + B07 OCR)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Jana pratonton balasan tanpa menghantar ke Threads.")
    parser.add_argument("--limit", type=int, default=DEFAULT_REPLY_LIMIT, help="Bilangan balasan maksimum per run (lalai: 8).")
    parser.add_argument("--delay", type=float, default=16.0, help="Jeda purata (saat) antara setiap balasan (lalai: 16.0s).")
    args = parser.parse_args()

    target_replies = max(1, min(MAX_CLI_REPLY_LIMIT, int(args.limit)))
    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    temporal_ctx = build_malaysia_temporal_context(now_myt)
    run_env = "GITHUB_ACTIONS" if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else "LOCAL_WSL"

    creds = t02.load_threads_credentials(sync_gh_secret=False)
    store = ThreadsCommunityReplyStore(THREADS_REPLIES_DB_PATH)
    replied_ids = store.get_replied_thread_ids()
    user_counts_24h = store.get_user_reply_counts_24h()
    last_mood_id = store.get_last_mood_id()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: AUTO-BALAS KOMEN PENGIKUT & SEBUTAN THREADS (T21)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{creds.username} (ID: {creds.user_id}) | Sumber Token: {creds.source}\n"
            f"Fokus: Komen pada Pos @ps2retro.my & Sebutan Masuk | Sasaran: {target_replies} Balasan | DB: {THREADS_REPLIES_DB_PATH.name}[/dim]",
            border_style="cyan",
        )
    )

    client = ThreadsFollowerEngagementClient(
        access_token=creds.access_token,
        user_id=creds.user_id,
        username=creds.username,
    )
    with console.status("[bold cyan]Mengimbas komen pengikut pada pos @ps2retro.my & sebutan masuk...[/bold cyan]"):
        raw_candidates = client.collect_follower_replies_and_mentions(
            replied_ids=replied_ids,
            user_counts_24h=user_counts_24h,
            target_pool_size=max(24, target_replies * 3),
        )

    console.print(
        f"[cyan]🔎 Imbasan Threads Selesai: {client.scanned_own_posts} pos @ps2retro.my disemak | "
        f"Komen ditemui: {client.raw_replies_seen} | Sebutan: {client.raw_mentions_seen} | "
        f"Dilangkau (sudah dibalas manual): {client.skipped_manual_replied} | "
        f"Layak belum dibalas: [bold]{len(raw_candidates)}[/bold][/cyan]"
    )

    candidates, ocr_calls, dropped_visual = run_b07_ocr_for_threads_candidates(
        candidates=raw_candidates,
        max_posts_to_scan=target_replies + 4,
    )

    sent_rows: List[Dict[str, str]] = []
    if candidates:
        llm = _load_qwen_llm()
        mood_cursor = 0
        if last_mood_id:
            for i, m in enumerate(T21_4_MOOD_PRESETS):
                if m["mood_id"] == last_mood_id:
                    mood_cursor = (i + 1) % len(T21_4_MOOD_PRESETS)
                    break

        try:
            for item in candidates:
                if len(sent_rows) >= target_replies:
                    break
                tid = item["thread_id"]
                uname = item["author_username"]
                if tid in replied_ids:
                    continue

                chosen_mood = T21_4_MOOD_PRESETS[mood_cursor % len(T21_4_MOOD_PRESETS)]
                mood_cursor += 1

                reply_txt, used_pronoun = generate_threads_reply_stateless(
                    llm=llm,
                    mood=chosen_mood,
                    item=item,
                    temporal_context=temporal_ctx,
                )
                if not reply_txt:
                    continue

                pub_id = "DRY_RUN"
                if not args.dry_run:
                    try:
                        pub_id = client.publish_reply(reply_to_id=tid, reply_text=reply_txt)
                    except Exception as exc:
                        console.print(f"  [yellow]⚠️ Gagal hantar balasan Threads ke @{uname}: {exc}[/yellow]")
                        if "429" in str(exc) or "limit" in str(exc).lower():
                            break
                        continue

                    store.save_reply(
                        thread_id=tid,
                        author_username=uname,
                        source_mode=item["source_mode"],
                        mood_id=chosen_mood["mood_id"],
                        reply_text=reply_txt,
                        published_reply_id=pub_id,
                        replied_epoch=now_epoch,
                        replied_at_iso=now_myt.isoformat(),
                    )

                replied_ids.add(tid)
                sent_rows.append(
                    {
                        "no": str(len(sent_rows) + 1),
                        "username": f"@{uname}",
                        "region": f"{item['region_bucket']}/{item['post_lang']}",
                        "source": item["source_mode"],
                        "mood": chosen_mood["mood_id"],
                        "chars": str(len(reply_txt)),
                        "comment_preview": item["text"][:60],
                        "reply_text": reply_txt,
                        "published_reply_id": pub_id,
                    }
                )
                console.print(
                    f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{uname} "
                    f"[{item['region_bucket']}/{item['post_lang']} | {item['source_mode']}] "
                    f"({chosen_mood['mood_id']} | '{used_pronoun}' | {len(reply_txt)} aks):[/green] {reply_txt}"
                )

                if not args.dry_run and len(sent_rows) < target_replies:
                    time.sleep(max(8.0, args.delay + random.uniform(-2.0, 5.0)))
        finally:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
    else:
        console.print("[dim]ℹ️ Tiada komen atau sebutan baharu yang belum dibalas pada sesi ini (model LLM tidak perlu dimuatkan).[/dim]")

    tbl = Table(
        title=f"Ringkasan Auto-Balas Komen & Sebutan Threads T21 ({len(sent_rows)}/{target_replies})",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Pengikut", style="cyan")
    tbl.add_column("Bahasa", style="blue")
    tbl.add_column("Sumber", style="green")
    tbl.add_column("Mood", style="magenta")
    tbl.add_column("Aks", justify="right")
    tbl.add_column("Teks Balasan Threads", style="white")
    for r in sent_rows:
        tbl.add_row(r["no"], r["username"], r["region"], r["source"], r["mood"], r["chars"], r["reply_text"])
    console.print(tbl)

    report = {
        "status": "DRY_RUN" if args.dry_run else "COMPLETED",
        "run_at_iso": now_myt.isoformat(),
        "temporal_context": temporal_ctx,
        "run_env": run_env,
        "token_source": creds.source,
        "scanned_own_posts": client.scanned_own_posts,
        "raw_replies_seen": client.raw_replies_seen,
        "raw_mentions_seen": client.raw_mentions_seen,
        "skipped_manual_replied": client.skipped_manual_replied,
        "target_replies": target_replies,
        "sent_count": len(sent_rows),
        "ocr_vlm_calls": ocr_calls,
        "dropped_unsafe_visual": dropped_visual,
        "db_path": str(THREADS_REPLIES_DB_PATH),
        "items": sent_rows,
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[dim]Laporan JSON disimpan di: {LAST_REPORT_JSON}[/dim]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
