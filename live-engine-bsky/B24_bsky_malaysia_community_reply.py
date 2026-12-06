#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN SEMBANG BALAS KOMUNITI BLUESKY (B24)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B24_bsky_malaysia_community_reply.py
#
# FUNGSI UTAMA:
# 1. Mencari pos asal segar (<= 7 hari terkini, tanpa mencelah balasan orang lain)
#    berkaitan konsol retro (PS2, PS1, PSP, Anbernic, Miyoo, RG35XX) dan
#    komuniti/nostalgia Malaysia.
# 2. Menjana 1 balasan sopan & santai dalam Bahasa Melayu Malaysia (110-200
#    aksara, <= 285 grapheme) menggunakan Qwen3.5-4B mod THINKING
#    (max_tokens=2500, llm.reset() setiap panggilan) + pembersih T03,
#    tanpa link Shopee dan tanpa hashtag.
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
REPLY_MIN_CHARS = 110
REPLY_MAX_CHARS = 200
BSKY_SAFE_MAX_GRAPHEMES = 285
BSKY_HARD_PROTOCOL_LIMIT = 300
REPLY_MAX_TOKENS = 2500

# ==============================================================================
# 1. TIGA (3) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (THINKING AKTIF, 2500 TOKEN)
# ==============================================================================
B24_3_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_SOPAN_BERFAKTA",
        "label": "Mood 1 :: Sopan, Tenang & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Balas dengan bahasa yang sopan, hormat, dan tenang seperti bersembang dengan kenalan "
            "komuniti Malaysia. Rujuk isi pos tersebut secara tepat dan tutup dengan satu soalan sopan."
        ),
    },
    {
        "mood_id": "M2_MESRA_SEIMBANG",
        "label": "Mood 2 :: Mesra & Santai Seimbang",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
        "instruction": (
            "Balas dengan nada mesra dan bersahaja macam rakan komuniti retro di Malaysia. "
            "Hargai perkongsian mereka dengan bahasa yang elok dan ajak berkongsi pengalaman secara sopan."
        ),
    },
    {
        "mood_id": "M3_NOSTALGIA_SANTAI",
        "label": "Mood 3 :: Hangat & Penuh Kenangan Retro",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
        "instruction": (
            "Balas dengan nada yang hangat dan sopan sambil mengaitkan kenangan permainan atau "
            "suasana santai zaman dahulu dalam bahasa Melayu Malaysia yang mudah difahami."
        ),
    },
]

RETRO_AND_COMMUNITY_QUERIES: List[Tuple[str, str]] = [
    ("ps2", "RETRO_PS2_CONSOLE"),
    ("playstation 2", "RETRO_PS2_CONSOLE"),
    ("zaman ps2", "RETRO_PS2_CONSOLE"),
    ("game ps2", "RETRO_PS2_CONSOLE"),
    ("ps1", "RETRO_HANDHELD"),
    ("psp", "RETRO_HANDHELD"),
    ("anbernic", "RETRO_HANDHELD"),
    ("miyoo", "RETRO_HANDHELD"),
    ("rg35xx", "RETRO_HANDHELD"),
    ("konsol retro", "RETRO_HANDHELD"),
    ("game retro", "RETRO_HANDHELD"),
    ("kedai game", "RETRO_NOSTALGIA"),
    ("zaman sekolah", "RETRO_NOSTALGIA"),
    ("kenangan lama", "RETRO_NOSTALGIA"),
    ("main game", "RETRO_NOSTALGIA"),
    ("lepak", "KOMUNITI_MY"),
    ("sembang", "KOMUNITI_MY"),
    ("hujung minggu", "KOMUNITI_MY"),
    ("kopi", "KOMUNITI_MY"),
    ("nostalgia", "KOMUNITI_MY"),
]

MALAY_CORE_WORDS: Tuple[str, ...] = (
    "aku", "kau", "saya", "awak", "korang", "kita", "kami", "geng", "abang",
    "akak", "kak", "adik", "ini", "itu", "sini", "situ", "sana", "yang", "dan",
    "atau", "tapi", "sebab", "kerana", "kalau", "bila", "masa", "waktu", "untuk",
    "dengan", "pada", "kepada", "dari", "dalam", "atas", "bawah", "macam",
    "seperti", "tentang", "pasal", "tak", "tidak", "tiada", "jangan", "belum",
    "sudah", "dah", "tengah", "akan", "nak", "mahu", "boleh", "dapat", "kena",
    "mesti", "perlu", "pernah", "selalu", "ada", "jadi", "buat", "bagi", "pergi",
    "balik", "sampai", "main", "layan", "sembang", "lepak", "makan", "minum",
    "kerja", "cuti", "rehat", "pagi", "petang", "malam", "hari", "rumah", "kedai",
    "kereta", "motor", "bagus", "baik", "cantik", "sedap", "syok", "padu",
    "senang", "susah", "memang", "sangat", "paling", "juga", "pun", "pulak",
    "terima", "kasih", "alhamdulillah",
)

MY_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "penang", "pulau pinang",
    "sabah", "sarawak", "perak", "kedah", "kelantan", "terengganu", "pahang",
    "melaka", "putrajaya", "ringgit", "mamak", "korang", "geng", "ps2",
    "playstation", "psp", "anbernic", "miyoo", "rg35xx",
)

RETRO_SIGNALS: Tuple[str, ...] = (
    "ps2", "playstation 2", "ps1", "psp", "anbernic", "miyoo", "rg35xx",
    "retroid", "konsol", "retro", "emulator", "handheld", "dualshock", "memory card",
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

_RE_ID_BLOCK = re.compile(
    r"(?:\.id\b|\b(?:"
    r"indonesia|jakarta|bandung|surabaya|yogyakarta|jogja|medan|makassar|semarang|bali|"
    r"kalimantan|sulawesi|papua|sumatera|rupiah|wib|wita|wit|gue|gw|banget|nggak|bgt|"
    r"rp\s?\d|yuk|kalo|gak|bisa|sih|nih|deh|dong|gimana|kayak|doang|aja|udah|beneran|"
    r"keren|seru|bikin|cobain|cocok|kalian|slot|gacor|rtp|toto|parlay|shopee\.com\.br"
    r")\b)",
    re.IGNORECASE,
)

_RE_MALAY_CORE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b", re.IGNORECASE)
_RE_MY_SIG = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in MY_SIGNALS) + r")\b", re.IGNORECASE)
_RE_RETRO_SIG = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in RETRO_SIGNALS) + r")\b", re.IGNORECASE)

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
)


# ==============================================================================
# 2. PENGIRA GRAPHEME & PEMBINA FACETS UTF-8 BLUESKY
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


def truncate_by_graphemes(text: str, max_g: int) -> str:
    clusters = split_graphemes(text)
    if len(clusters) <= max_g:
        return text
    return "".join(clusters[:max_g])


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
# 3. PANGKALAN DATA EKSKLUSIF B24 (`data/ps2_bsky_community_replies.db`)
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
        """Menyekat balasan kepada penulis yang sama dalam tempoh beberapa hari (lalai: 5 hari)."""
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
# 4. PENAPIS POS SEGAR (<= 7 HARI) & PENJANA BALASAN SOPAN (THINKING 2500 TOKEN)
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


def is_eligible_malaysia_community_post(text: str, topic_group: str) -> bool:
    if not text or len(text.strip()) < 14:
        return False
    if _RE_FOREIGN_SCRIPTS.search(text) or _RE_ID_BLOCK.search(text):
        return False

    cleaned = re.sub(r"https?://\S+", " ", text)
    cleaned = re.sub(r"@[A-Za-z0-9._-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < 12:
        return False

    malay_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(cleaned)})
    has_my = bool(_RE_MY_SIG.search(cleaned)) or (".my" in text.lower())
    has_retro = bool(_RE_RETRO_SIG.search(cleaned))

    if topic_group in ("RETRO_PS2_CONSOLE", "RETRO_HANDHELD"):
        return has_retro and (malay_hits >= 1 or has_my)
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


def _clean_polite_reply_text(raw_text: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    if t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        txt = str(
            t03.scrub_indonesian_to_bm(
                txt,
                replace_first_person=True,
                strip_emojis=False,
                strip_hashtags=True,
                self_ref="min",
            )
        )
    txt = re.sub(r"^(?:balasan|komen|jawapan|hasil|output|min)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def _fit_reply_110_to_200(text: str) -> Optional[str]:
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
    if len(text) <= REPLY_MAX_CHARS and text[-1] in ".!?" and count_graphemes(text) <= BSKY_SAFE_MAX_GRAPHEMES:
        return text
    return None


def generate_polite_community_reply_stateless(
    llm: Any,
    mood: Dict[str, Any],
    post_item: Dict[str, Any],
) -> str:
    """
    Menjana 1 balasan sopan & santai (110–200 aksara, <= 285 grapheme) melalui
    1 panggilan stateless (`llm.reset()`), mod THINKING aktif, max_tokens=2500.
    """
    author_handle = str(post_item.get("author_handle") or "rakan")
    post_text = str(post_item.get("text") or "")[:240]

    system_prompt = (
        "Anda ialah 'min', pengendali akaun komuniti 'PS2 Retro Nostalgia' di Malaysia.\n"
        f"GAYA ({mood['label']}): {mood['instruction']}\n\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis 1 hingga 2 ayat yang sopan, beradab, dan santai dalam Bahasa Melayu Malaysia "
        f"(panjang sasaran {REPLY_MIN_CHARS} hingga {REPLY_MAX_CHARS} aksara) membalas hantaran rakan komuniti.\n"
        "2. DILARANG bahasa kasar, sindiran, perkataan Indonesia ('bisa', 'banget', 'nggak', 'gue', 'lu'), "
        "hashtag (#), atau pautan URL/Shopee.\n"
        "3. Tutup dengan tanda noktah (.) atau tanda soal (?) yang sopan supaya tuan punya pos selesa membalas."
    )

    user_prompt = (
        f"Hantaran @{author_handle}: \"{post_text}\"\n\n"
        f"Tulis 1 balasan sopan Bahasa Melayu Malaysia ({REPLY_MIN_CHARS}-{REPLY_MAX_CHARS} aksara, tanpa hashtag & tanpa pautan):"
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
        cleaned = _clean_polite_reply_text(raw_out)
        fitted = _fit_reply_110_to_200(cleaned)
        if fitted:
            return fitted

    fallback = (
        f"Menarik perkongsian @{author_handle} tentang suasana ni. "
        "Kalau ada masa lapang, game klasik atau kenangan mana yang paling minati?"
    )
    return fallback[:REPLY_MAX_CHARS].rstrip()


# ==============================================================================
# 5. KLIEN BLUESKY AT PROTOCOL (CARI POS ASAL <= 7 HARI & HANTAR BALASAN)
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
    ) -> List[Dict[str, Any]]:
        """
        Mencari pos asal (bukan balasan kepada orang lain / bukan repost) dalam tempoh
        7 hari terkini, daripada penulis berbeza yang belum dibalas dalam 5 hari.
        """
        now_utc = datetime.now(timezone.utc)
        pool: List[Dict[str, Any]] = []
        seen_uris: Set[str] = set()
        seen_authors_in_pool: Set[str] = set()

        queries_shuffled = list(RETRO_AND_COMMUNITY_QUERIES)
        random.shuffle(queries_shuffled)

        for kw, topic_group in queries_shuffled:
            for lang_param in ("ms", None):
                params: Dict[str, Any] = {"q": kw, "limit": 35, "sort": "latest"}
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
                        # Elak mencelah dalam thread balasan orang lain (hanya pos asal)
                        if rec.get("reply") is not None:
                            continue

                        created_at = str(rec.get("createdAt") or post.get("indexedAt") or "")
                        age_days = _parse_iso_age_days(created_at, now_utc)
                        if age_days is None or age_days < 0 or age_days > MAX_POST_AGE_DAYS:
                            continue

                        txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                        if not is_eligible_malaysia_community_post(txt, topic_group):
                            continue

                        seen_uris.add(p_uri)
                        seen_authors_in_pool.add(adid)

                        # Root & Parent bagi pos asal ialah pos tersebut sendiri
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
                time.sleep(0.15)

        pool.sort(key=lambda x: (0 if "RETRO" in x["topic_group"] else 1, x["age_days"]))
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
# 6. ORKESTRATOR UTAMA CLI (`B24`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="B24: Enjin Sembang Balas Sopan Komuniti Malaysia di Bluesky (20 Pos / 7 Hari Terkini)"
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
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Sasaran: {target_replies} Pos Berbeza "
            f"(<= {int(MAX_POST_AGE_DAYS)} Hari | Cooldown Penulis: {AUTHOR_COOLDOWN_DAYS} Hari | THINKING 2500 Token)[/dim]",
            border_style="cyan",
        )
    )

    client = BlueskyCommunityReplyClient(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    client.login()

    with console.status("[bold cyan]Mencari pos asal segar (<= 7 hari) komuniti retro & Malaysia...[/bold cyan]"):
        candidates = client.search_recent_original_posts_7d(
            replied_uris=replied_uris,
            recent_author_dids=recent_author_dids,
        )

    console.print(
        f"[cyan]🔎 Ditemui [bold]{len(candidates)}[/bold] pos asal layak (<= 7 hari) daripada penulis berbeza.[/cyan]"
    )

    llm = _load_qwen_llm()
    sent_rows: List[Dict[str, str]] = []
    session_authors_seen: Set[str] = set()
    mood_cursor = 0
    if last_mood_id:
        for i, m in enumerate(B24_3_MOOD_PRESETS):
            if m["mood_id"] == last_mood_id:
                mood_cursor = (i + 1) % len(B24_3_MOOD_PRESETS)
                break

    try:
        for item in candidates:
            if len(sent_rows) >= target_replies:
                break

            adid = item["author_did"]
            p_uri = item["uri"]
            if adid in recent_author_dids or adid in session_authors_seen or p_uri in replied_uris:
                continue

            chosen_mood = B24_3_MOOD_PRESETS[mood_cursor % len(B24_3_MOOD_PRESETS)]
            mood_cursor += 1

            reply_txt = generate_polite_community_reply_stateless(
                llm=llm,
                mood=chosen_mood,
                post_item=item,
            )
            if not reply_txt:
                continue

            reply_uri = "DRY_RUN"
            if not args.dry_run:
                reply_uri = client.post_reply(
                    reply_text=reply_txt,
                    root_ref=item["root_ref"],
                    parent_ref=item["parent_ref"],
                )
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
                    "age_days": str(item["age_days"]),
                    "mood": chosen_mood["mood_id"],
                    "chars": str(len(reply_txt)),
                    "post_preview": item["text"][:60],
                    "reply_text": reply_txt,
                    "reply_uri": reply_uri,
                }
            )
            console.print(
                f"  [green]✅ [{len(sent_rows)}/{target_replies}] Balas @{item['author_handle']} "
                f"({item['age_days']}h | {chosen_mood['mood_id']} | {len(reply_txt)} aks):[/green] {reply_txt}"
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
        title=f"Ringkasan Balasan Komuniti Bluesky B24 ({len(sent_rows)}/{target_replies})",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Penulis", style="cyan")
    tbl.add_column("Umur Pos", justify="right")
    tbl.add_column("Mood", style="magenta")
    tbl.add_column("Aksara", justify="right")
    tbl.add_column("Teks Balasan Sopan", style="white")
    for r in sent_rows:
        tbl.add_row(r["no"], r["handle"], f"{r['age_days']}h", r["mood"], r["chars"], r["reply_text"])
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
