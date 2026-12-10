#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN CERITA MULTI-SUMBER MASTODON (M13)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M13_mastodon_multi_source_story_poster.py
#
# FUNGSI UTAMA:
# 1. Penarik Idea & Komuniti 3 Sumber Utama + Pautan Asal Wajib:
#    - Reddit (56 subreddit pelbagai: Teknologi/IT, AI/LLM, Retro/PS2, PC/Indie,
#      Sains/Angkasa, Gaya Hidup Ceria) melalui 4 lapisan API + 3-5 komen teratas.
#    - PSX-Place (`psx-place.com` RSS & halaman perbincangan) + 3-5 balasan forum.
#    - Wikipedia / MediaWiki API (`On This Day` positif & artikel teknologi/sains/retro).
# 2. Media & OCR Ketat (`M07_mastodon_vision_ocr.py`):
#    - Mengusahakan pos bergambar (1-4 gambar untuk galeri Mastodon), snapshot
#      video (`ffmpeg`), atau kad/gambar pautan luaran (`OpenGraph`).
#    - Resolusi OCR: `384px`, had `2500` token, mod `no_thinking`, `1` gambar per
#      proses (`llm.reset()`), maksimum `2` gambar sahaja per pos, diikuti `unload()`.
# 3. Inferens Model 4B Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`):
#    - 1 tugasan = 1 panggilan terasing menggunakan 4 mood penalaan (`temp=0.30-0.52`).
#    - Menyertakan pautan sumber asal dalam setiap hantaran Mastodon + balasan pertama.
# 4. Pengasingan Pangkalan Data & Redis:
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_mastodon_m13_posts_history.db` (< 30MB).
#    - Semua `.db` lain dibuka secara READ-ONLY (`?mode=ro`).
#    - Redis 10-Akaun (`F03_scraper_redis_sharded.py`) tanpa Vector DB.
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
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import quote, urljoin, urlparse

import httpx
import requests
from PIL import Image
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
# KONFIGURASI PENALAAN M13
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_MEDIA_DIR: Path = TEMP_DIR / "m13_mastodon_media"

# Pangkalan Data Eksklusif M13 (Baca & Tulis)
M13_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_mastodon_m13_posts_history.db"
# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SHOPEE_DB_RO_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
SKRAPER_DB_RO_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
GAMES_DB_RO_PATH: Path = DATA_DIR / "ps2_games_catalog.db"

LAST_OUTPUT_JSON: Path = TEMP_DIR / "m13_last_mastodon_post.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M13_SOURCES_TXT: Path = PROMPTS_DIR / "m13_sources_50subs.txt"
M13_PROMPTS_TXT: Path = PROMPTS_DIR / "m13_prompts_bm.txt"
M13_FILTERS_TXT: Path = PROMPTS_DIR / "m13_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

MASTODON_SAFE_TOTAL_CHARS: int = 490
MASTODON_MAX_MEDIA_COUNT: int = 4
OCR_MAX_DIM: int = 384
OCR_MAX_TOKENS: int = 2500
OCR_MAX_IMAGES_PER_POST: int = 2

M13_N_CTX: int = 8192
M13_THINKING_MAX_TOKENS: int = 5000

COOLDOWN_60_DAYS: int = 60
SIMILAR_5_DAYS: int = 5
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6
PROMO_REPLY_RATIO: float = 0.70

REDDIT_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-m13-curator:v1.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

WEB_FETCH_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

WIKI_API_HEADERS: Dict[str, str] = {
    "User-Agent": "PS2RetroNostalgiaM13/1.0 (https://mastodon.social/@ps2retro; contact@ps2retro.local)",
    "Accept": "application/json",
}

# 4 Mood Penalaan Stabil untuk Text-Only (temp=0.30 hingga 0.52)
M13_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Perkakasan Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Fokus pada fakta sebenar daripada tajuk/ringkasan sumber, reaksi komen komuniti, dan bacaan OCR visual "
            "tanpa menambah cerita rekaan."
        ),
    },
    {
        "mood_id": "M2_ULASAN_KURATOR",
        "label": "Mood 2 :: Ulasan Kurator Seimbang",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Ulas butiran menarik yang dikongsikan dalam sumber dan komen komuniti dengan nada pembaca/kolektor di Malaysia "
            "yang menghargai teknologi, sains, atau khazanah klasik."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang & Soalan Komuniti",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Angkat topik perbincangan komuniti tersebut dengan gaya sembang santai Malaysia dan akhiri dengan satu soalan "
            "ringan yang menyeronokkan kepada pengikut."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Nostalgia & Inspirasi Ceria",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Kaitkan diskusi komuniti tersebut dengan pengalaman harian atau memori era 2000-an di Malaysia secara ceria, "
            "matang, dan berpandukan fakta sumber."
        ),
    },
]

_RE_SOURCE_IS_GAMING = re.compile(
    r"\b(?:ps1|ps2|ps3|ps4|ps5|playstation|xbox|nintendo|switch|steam|game|games|gaming|gamer|konsol|console|retro|dualshock|handheld|anbernic|miyoo|retroid|opl|fmcb|opentuna|psx-place)\b",
    re.IGNORECASE,
)


# ==============================================================================
# 1. PEMUAT 3 FAIL `.TXT` (`m13_sources_50subs.txt`, `m13_prompts_bm.txt`, `m13_filters_guard.txt`)
# ==============================================================================
def load_m13_sources_txt() -> Dict[str, List[str]]:
    subs: List[str] = []
    psx_feeds: List[str] = []
    wiki_topics: List[str] = []
    sec = ""

    if M13_SOURCES_TXT.exists():
        for raw in M13_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[SUBREDDITS_50_PLUS]" in up:
                    sec = "SUBS"
                elif "[PSX_PLACE_FEEDS]" in up:
                    sec = "PSX"
                elif "[WIKIPEDIA_TOPICS]" in up:
                    sec = "WIKI"
                continue
            if sec == "SUBS":
                for tok in s.split(","):
                    clean_sub = tok.strip()
                    if clean_sub and clean_sub not in subs:
                        subs.append(clean_sub)
            elif sec == "PSX":
                if s.startswith("http") and s not in psx_feeds:
                    psx_feeds.append(s)
            elif sec == "WIKI":
                if s not in wiki_topics:
                    wiki_topics.append(s)

    if len(subs) < 10:
        subs = ["ps2", "ps2homebrew", "PlayStation2", "retrogaming", "SBCGaming", "LocalLLaMA", "linux", "technology", "space", "Cats"]
    if not psx_feeds:
        psx_feeds = [
            "https://www.psx-place.com/articles/index.rss",
            "https://www.psx-place.com/forums/-/index.rss",
        ]
    if not wiki_topics:
        wiki_topics = ["PlayStation_2", "Artificial_intelligence", "Linux", "Voyager_1"]

    return {"subreddits": subs, "psx_feeds": psx_feeds, "wiki_topics": wiki_topics}


def load_m13_prompts_txt() -> Dict[str, Any]:
    sys_lines: List[str] = []
    promo_list: List[str] = []
    inter_list: List[str] = []
    sec = ""

    if M13_PROMPTS_TXT.exists():
        for raw in M13_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[STORY_SYSTEM_PROMPT]" in up:
                    sec = "SYS"
                elif "[PROMO_REPLIES_BM]" in up:
                    sec = "PROMO"
                elif "[INTERACTION_REPLIES_BM]" in up:
                    sec = "INTER"
                continue
            if sec == "SYS":
                sys_lines.append(raw)
            elif sec == "PROMO" and s:
                promo_list.append(s.replace("\\n", "\n"))
            elif sec == "INTER" and s:
                inter_list.append(s.replace("\\n", "\n"))

    return {
        "story_system": "\n".join(sys_lines).strip(),
        "promo_replies": promo_list or ["🎮 Semak pakej lengkap PS2 Plug & Play di Shopee kami:\n👉 {url}"],
        "interaction_replies": inter_list or ["💬 Apa pandangan korang tentang topik menarik kali ni? Kongsi kat bawah!"],
    }


def load_m13_filters_txt() -> Dict[str, Any]:
    sens_tokens: List[str] = []
    low_pats: List[str] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    sec = ""

    if M13_FILTERS_TXT.exists():
        for raw in M13_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[SENSITIVE_AND_TOXIC_TOKENS]" in up:
                    sec = "SENS"
                elif "[LOW_VALUE_PATTERNS]" in up:
                    sec = "LOW"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                continue
            if sec == "SENS":
                sens_tokens.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "LOW":
                low_pats.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))

    sens_src = list(dict.fromkeys(sens_tokens or ["kemalangan", "meninggal", "politik", "nsfw", "slot", "gacor"]))
    low_src = list(dict.fromkeys(low_pats or ["price check", "how much is this worth", "for sale"]))
    return {
        "re_sensitive": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sens_src) + r")\b", re.IGNORECASE),
        "re_low_value": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in low_src) + r")\b", re.IGNORECASE),
        "phrases": phrases,
        "words": words,
    }


FILTERS_BUNDLE: Dict[str, Any] = load_m13_filters_txt()


# ==============================================================================
# 2. PANGKALAN DATA EKSKLUSIF M13 (< 30MB) & AKSES READ-ONLY (?mode=ro)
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


class MastodonM13Coordinator:
    def __init__(self, db_path: Path = M13_HISTORY_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_m13_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_channel TEXT NOT NULL,
                    source_title TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    title_sha256 TEXT DEFAULT '',
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    image_count INTEGER NOT NULL DEFAULT 0,
                    image_sha256_list TEXT DEFAULT '[]',
                    ocr_summary TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT DEFAULT 'INTERACTION_NO_LINK',
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    reply_text TEXT DEFAULT '',
                    mastodon_status_id TEXT DEFAULT '',
                    mastodon_status_url TEXT DEFAULT '',
                    mastodon_reply_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m13_epoch ON mastodon_m13_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m13_src_id ON mastodon_m13_history(source_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m13_hash ON mastodon_m13_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def _list_all_m13_dbs(self) -> List[Path]:
        dbs: List[Path] = []
        if self.db_path.exists():
            dbs.append(self.db_path)
        shards = sorted(DATA_DIR.glob("ps2_mastodon_m13_posts_history_part*.db"), reverse=True)
        dbs.extend(shards)
        return dbs

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists():
            return
        if self.db_path.stat().st_size < SQLITE_MAX_SAFE_BYTES:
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

        existing_shards = sorted(DATA_DIR.glob("ps2_mastodon_m13_posts_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_m13_posts_history_part{len(existing_shards) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM mastodon_m13_history").fetchone()[0])
            move_cnt = max(1, total // 2)
            rows = src.execute("SELECT * FROM mastodon_m13_history ORDER BY posted_epoch ASC LIMIT ?", (move_cnt,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(mastodon_m13_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO mastodon_m13_history ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM mastodon_m13_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_m13_posts_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 15) -> List[Dict[str, Any]]:
        if not self.db_path.exists():
            return []
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM mastodon_m13_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def is_source_used_within_60_days(self, source_id: str, source_title: str, now_epoch: int) -> bool:
        cutoff_ep = now_epoch - (COOLDOWN_60_DAYS * 86400)
        norm_t = re.sub(r"\s+", " ", (source_title or "").strip().lower())
        t_sha = hashlib.sha256(norm_t.encode("utf-8")).hexdigest() if norm_t else ""

        try:
            if source_id:
                d1, _ = ps2art_redis.is_duplicate_fingerprint(f"m13_src:{source_id}")
                if d1:
                    return True
            if t_sha:
                d2, _ = ps2art_redis.is_duplicate_fingerprint(f"m13_title:{t_sha}")
                if d2:
                    return True
        except Exception:
            pass

        for db_p in self._list_all_m13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                row = conn.execute(
                    """
                    SELECT 1 FROM mastodon_m13_history
                    WHERE (source_id = ? OR (title_sha256 != '' AND title_sha256 = ?))
                      AND posted_epoch > ?
                    LIMIT 1
                    """,
                    (source_id, t_sha, cutoff_ep),
                ).fetchone()
                if row:
                    return True
            finally:
                conn.close()
        return False

    def are_images_used_within_60_days(self, image_paths: List[Path], now_epoch: int) -> Tuple[bool, List[str]]:
        cutoff_ep = now_epoch - (COOLDOWN_60_DAYS * 86400)
        hashes: List[str] = []
        for p in image_paths:
            if not p.exists():
                continue
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            hashes.append(sha)
            try:
                dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m13_img:{sha}")
                if dup_r:
                    return True, hashes
            except Exception:
                pass

        if not hashes:
            return False, []

        for db_p in self._list_all_m13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                rows = conn.execute(
                    "SELECT image_sha256_list FROM mastodon_m13_history WHERE posted_epoch > ? AND image_sha256_list != '[]'",
                    (cutoff_ep,),
                ).fetchall()
                for (raw_j,) in rows:
                    try:
                        past_set = set(json.loads(raw_j or "[]"))
                        if past_set.intersection(hashes):
                            return True, hashes
                    except Exception:
                        continue
            finally:
                conn.close()
        return False, hashes

    def fetch_readonly_game_fact(self, topic_text: str) -> str:
        low = topic_text.lower()
        for db_p, tbl in ((SKRAPER_DB_RO_PATH, "skraper_catalog"), (GAMES_DB_RO_PATH, "ps2_games")):
            ro_conn = _open_readonly_sqlite(db_p)
            if ro_conn is None:
                continue
            ro_conn.row_factory = sqlite3.Row
            try:
                for row in ro_conn.execute(f"SELECT * FROM {tbl} LIMIT 1600").fetchall():
                    g = dict(row)
                    g_title = str(g.get("game_title") or g.get("title") or "").strip()
                    if g_title and len(g_title) >= 4 and g_title.lower() in low:
                        yr = g.get("release_year") or g.get("year") or ""
                        genre = g.get("genre") or ""
                        desc = g.get("synopsis") or g.get("trivia") or g.get("description") or ""
                        return f"{g_title} ({yr}, {genre}): {str(desc)[:140]}"
            except Exception:
                pass
            finally:
                ro_conn.close()
        return ""

    def pick_rotating_shopee_product_readonly(
        self,
        topic_text: str,
        recent_posts: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        ro_conn = _open_readonly_sqlite(SHOPEE_DB_RO_PATH)
        if ro_conn is None:
            return None
        ro_conn.row_factory = sqlite3.Row
        try:
            all_rows = [
                dict(r)
                for r in ro_conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
            ]
        finally:
            ro_conn.close()

        if not all_rows:
            return None

        low = topic_text.lower()
        if "matrix" in low or "modchip" in low:
            target_compat = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "fortuna", "code breaker", "memory card")):
            target_compat = "MOD_CARD_ONLY"
        elif any(k in low for k in ("opl", "laser", "lens", "fat", "slim", "hdd", "usb", "pendrive")):
            target_compat = "NON_MATRIX_OPL_SET"
        else:
            target_compat = "UNIVERSAL_STORAGE"

        recent_codes = [str(p.get("shopee_product_code") or "") for p in recent_posts[:6] if p.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""
        non_repeat = [r for r in all_rows if r["product_code"] != last_code] or all_rows
        fresh_pool = [r for r in non_repeat if r["product_code"] not in recent_codes] or non_repeat
        compat_pool = [r for r in fresh_pool if r["compatibility"] == target_compat] or fresh_pool
        return random.choice(compat_pool)

    def build_first_reply_pkg(
        self,
        topic_text: str,
        recent_posts: List[Dict[str, Any]],
        prompts_bundle: Dict[str, Any],
    ) -> Dict[str, Any]:
        is_gaming = bool(_RE_SOURCE_IS_GAMING.search(topic_text))
        use_promo = is_gaming and (random.random() < PROMO_REPLY_RATIO)
        product: Optional[Dict[str, Any]] = None
        if use_promo:
            product = self.pick_rotating_shopee_product_readonly(topic_text, recent_posts)
            if product is None:
                use_promo = False

        if use_promo and product is not None:
            tpl = random.choice(cast(List[str], prompts_bundle["promo_replies"]))
            url = str(product["shopee_url"]).strip()
            return {
                "reply_mode": "PROMO_PRODUCT_LINK",
                "reply_text": tpl.format(url=url),
                "shopee_product_code": str(product["product_code"]),
                "shopee_url": url,
            }

        inter_tpl = random.choice(cast(List[str], prompts_bundle["interaction_replies"]))
        return {
            "reply_mode": "INTERACTION_NO_LINK",
            "reply_text": inter_tpl,
            "shopee_product_code": "",
            "shopee_url": "",
        }

    def save_published_record(self, record: Dict[str, Any]) -> None:
        norm_t = re.sub(r"\s+", " ", record["source_title"].strip().lower())
        t_sha = hashlib.sha256(norm_t.encode("utf-8")).hexdigest()
        img_hashes: List[str] = cast(List[str], record.get("image_sha256_list") or [])

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO mastodon_m13_history (
                    post_uid, source_type, source_id, source_channel, source_title,
                    source_url, title_sha256, posted_at_iso, posted_epoch, run_env,
                    persona_ref, mood_id, image_count, image_sha256_list, ocr_summary,
                    story_bm, post_caption, story_hash, reply_mode, shopee_product_code,
                    shopee_url, reply_text, mastodon_status_id, mastodon_status_url, mastodon_reply_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["post_uid"],
                    record["source_type"],
                    record["source_id"],
                    record["source_channel"],
                    record["source_title"],
                    record["source_url"],
                    t_sha,
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["persona_ref"],
                    record["mood_id"],
                    record["image_count"],
                    json.dumps(img_hashes),
                    record["ocr_summary"],
                    record["story_bm"],
                    record["post_caption"],
                    record["story_hash"],
                    record["reply_mode"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    record["reply_text"],
                    record["mastodon_status_id"],
                    record["mastodon_status_url"],
                    record["mastodon_reply_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        ttl_60d = COOLDOWN_60_DAYS * 86400
        try:
            ps2art_redis.mark_dedup_fingerprint(f"m13_src:{record['source_id']}", post_uid=record["post_uid"], ttl_seconds=ttl_60d)
            ps2art_redis.mark_dedup_fingerprint(f"m13_title:{t_sha}", post_uid=record["post_uid"], ttl_seconds=ttl_60d)
            ps2art_redis.mark_dedup_fingerprint(f"m13_story:{record['story_hash']}", post_uid=record["post_uid"], ttl_seconds=ttl_60d)
            for sha in img_hashes:
                ps2art_redis.mark_dedup_fingerprint(f"m13_img:{sha}", post_uid=record["post_uid"], ttl_seconds=ttl_60d)
        except Exception:
            pass


# ==============================================================================
# 3. PENARIK 3 SUMBER UTAMA + TOP 3-5 KOMEN + PAUTAN ASAL WAJIB
# ==============================================================================
def _clean_html_or_md(raw_text: Any, max_chars: int = 1400) -> str:
    if not raw_text:
        return ""
    txt = html.unescape(str(raw_text))
    txt = re.sub(r"<br\s*/?>", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    if txt.strip() in ("[removed]", "[deleted]"):
        return ""
    txt = re.sub(r">!([\s\S]*?)!<", r"\1", txt)
    txt = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"[*_~`#]", "", txt)
    return re.sub(r"\s+", " ", txt).strip()[:max_chars]


def _is_safe_happy_candidate(title: str, body: str = "") -> bool:
    blob = f"{title} {body}".strip()
    if len(title.strip()) < 10:
        return False
    if FILTERS_BUNDLE["re_sensitive"].search(blob):
        return False
    if FILTERS_BUNDLE["re_low_value"].search(title):
        return False
    return True


def _fetch_url_text(url: str, headers: Dict[str, str], timeout: float = 15.0) -> Tuple[int, str]:
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 200 and r.text:
                return 200, r.text
            code1 = r.status_code
    except Exception:
        code1 = 0
    try:
        r2 = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        return r2.status_code, r2.text
    except Exception as exc:
        return code1, str(exc)


# --- SUMBER A: REDDIT (56 SUBREDDIT PELBAGAI + TOP 3-5 KOMEN + GAMBAR/VIDEO/LINK) ---
def _extract_reddit_media_and_link(post_data: Dict[str, Any]) -> Tuple[List[List[str]], List[str], str]:
    image_slots: List[List[str]] = []
    seen_u: Set[str] = set()
    video_urls: List[str] = []

    def _add_slot(u1: Any, u2: Any = "") -> None:
        p1 = html.unescape(str(u1 or "")).strip().replace("&amp;", "&")
        p2 = html.unescape(str(u2 or "")).strip().replace("&amp;", "&")
        if not p1.startswith(("http://", "https://")) or p1 in seen_u:
            return
        if any(ext in p1.lower() for ext in (".mp4", ".gifv", "v.redd.it")):
            return
        seen_u.add(p1)
        arr = [p1]
        if p2.startswith(("http://", "https://")) and p2 != p1:
            arr.append(p2)
        image_slots.append(arr)

    # Semak video Reddit
    sec_media = post_data.get("secure_media") or post_data.get("media") or {}
    if isinstance(sec_media, dict):
        rv = sec_media.get("reddit_video") or {}
        if isinstance(rv, dict) and rv.get("fallback_url"):
            video_urls.append(html.unescape(str(rv["fallback_url"])).replace("&amp;", "&"))

    # Semak galeri 1-4 gambar
    media_meta = post_data.get("media_metadata")
    if post_data.get("is_gallery") and isinstance(media_meta, dict):
        g_items = (post_data.get("gallery_data") or {}).get("items") or []
        ordered_ids = [it.get("media_id") for it in g_items if isinstance(it, dict) and it.get("media_id")] or list(media_meta.keys())
        for mid in ordered_ids:
            if len(image_slots) >= MASTODON_MAX_MEDIA_COUNT:
                break
            m_info = media_meta.get(mid) or {}
            if m_info.get("status") != "valid":
                continue
            previews = m_info.get("p") or []
            prev_u = str(previews[-1].get("u") or "") if isinstance(previews, list) and previews and isinstance(previews[-1], dict) else ""
            src_u = str((m_info.get("s") or {}).get("u") or "")
            _add_slot(prev_u or src_u, src_u if prev_u else "")

    direct_url = str(post_data.get("url") or "").strip()
    preview_u = ""
    prev_obj = post_data.get("preview")
    if isinstance(prev_obj, dict):
        imgs = prev_obj.get("images") or []
        if imgs and isinstance(imgs[0], dict):
            res_list = imgs[0].get("resolutions") or []
            if isinstance(res_list, list) and res_list and isinstance(res_list[-1], dict):
                preview_u = str(res_list[-1].get("url") or "")
            if not preview_u:
                preview_u = str((imgs[0].get("source") or {}).get("url") or "")

    external_link = ""
    if any(direct_url.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")) or ("i.redd.it" in direct_url or "i.imgur.com" in direct_url):
        _add_slot(direct_url, preview_u)
    else:
        if preview_u and not image_slots:
            _add_slot(preview_u)
        if direct_url.startswith("http") and "reddit.com" not in direct_url and "v.redd.it" not in direct_url:
            external_link = direct_url

    return image_slots[:MASTODON_MAX_MEDIA_COUNT], video_urls[:1], external_link


def harvest_reddit_candidates(subreddits_pool: List[str], max_subs_per_run: int = 16) -> List[Dict[str, Any]]:
    chosen_subs = random.sample(subreddits_pool, min(max_subs_per_run, len(subreddits_pool)))
    merged: Dict[str, Dict[str, Any]] = {}

    def _ingest_sub_item(p: Dict[str, Any]) -> None:
        if not isinstance(p, dict):
            return
        title = str(p.get("title") or "").strip()
        author = str(p.get("author") or "").strip()
        if not title or p.get("over_18") or p.get("stickied") or author in ("[deleted]", "AutoModerator"):
            return
        body = _clean_html_or_md(p.get("selftext") or "", max_chars=1200)
        if not _is_safe_happy_candidate(title, body):
            return

        pid = str(p.get("id") or "").strip()
        sub = str(p.get("subreddit") or "ps2").strip()
        permalink = str(p.get("permalink") or "").strip()
        if permalink and not permalink.startswith("http"):
            permalink = f"https://www.reddit.com{permalink}"
        if not pid or not permalink:
            return

        score = int(p.get("score") or 0)
        num_comments = int(p.get("num_comments") or 0)
        if score < 12 and num_comments < 3:
            return

        img_slots, vid_urls, ext_link = _extract_reddit_media_and_link(p)
        rank_score = min(score, 2500) * 0.5 + (num_comments * 4.0) + (len(img_slots) * 140.0) + (90.0 if vid_urls else 0.0)

        merged[pid] = {
            "source_type": "REDDIT",
            "source_id": f"reddit_{pid}",
            "raw_post_id": pid,
            "source_channel": f"r/{sub}",
            "subreddit": sub,
            "source_title": title,
            "source_body": body,
            "source_url": permalink,
            "external_link": ext_link,
            "image_slots": img_slots,
            "video_urls": vid_urls,
            "image_count": len(img_slots),
            "top_comments": [],
            "rank_score": round(rank_score, 1),
        }

    # Lapisan 1: Arctic Shift
    for sub in chosen_subs[:10]:
        url = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={quote(sub)}&limit=12&sort=desc"
        code, raw = _fetch_url_text(url, REDDIT_HEADERS, timeout=14.0)
        if code == 200 and raw:
            try:
                for it in json.loads(raw).get("data", []):
                    _ingest_sub_item(it)
            except Exception:
                pass
        time.sleep(0.22)

    # Lapisan 2: PullPush
    for sub in chosen_subs[10:14]:
        url = f"https://api.pullpush.io/reddit/search/submission/?subreddit={quote(sub)}&size=12&sort=desc&sort_type=created_utc"
        code, raw = _fetch_url_text(url, REDDIT_HEADERS, timeout=14.0)
        if code == 200 and raw:
            try:
                for it in json.loads(raw).get("data", []):
                    _ingest_sub_item(it)
            except Exception:
                pass
        time.sleep(0.22)

    # Lapisan 3: Multireddit JSON
    if len(merged) < 12:
        multi = "+".join(chosen_subs[:12])
        for host in ("www.reddit.com", "old.reddit.com"):
            code, raw = _fetch_url_text(f"https://{host}/r/{multi}/hot.json?limit=25&raw_json=1", REDDIT_HEADERS, timeout=12.0)
            if code == 200 and raw:
                try:
                    for ch in json.loads(raw).get("data", {}).get("children", []):
                        _ingest_sub_item(ch.get("data", {}))
                    if merged:
                        break
                except Exception:
                    pass

    return list(merged.values())


def enrich_reddit_top_comments(cand: Dict[str, Any], max_comments: int = 5) -> List[str]:
    pid = str(cand.get("raw_post_id") or "")
    sub = str(cand.get("subreddit") or "ps2")
    if not pid:
        return []

    as_url = f"https://arctic-shift.photon-reddit.com/api/comments/search?link_id=t3_{pid}&limit=12"
    code, raw = _fetch_url_text(as_url, REDDIT_HEADERS, timeout=13.0)
    if code == 200 and raw:
        try:
            out: List[str] = []
            for cd in json.loads(raw).get("data", []):
                if str(cd.get("author") or "") in ("[deleted]", "AutoModerator"):
                    continue
                txt = _clean_html_or_md(cd.get("body") or "", max_chars=240)
                if len(txt) >= 16 and _is_safe_happy_candidate(txt):
                    out.append(f"[{int(cd.get('score') or 0)} upvotes] {txt}")
                if len(out) >= max_comments:
                    break
            if out:
                return out
        except Exception:
            pass

    for host in ("www.reddit.com", "old.reddit.com"):
        url = f"https://{host}/r/{sub}/comments/{pid}.json?sort=top&limit=10&raw_json=1"
        code2, raw2 = _fetch_url_text(url, REDDIT_HEADERS, timeout=12.0)
        if code2 == 200 and raw2:
            try:
                parsed = json.loads(raw2)
                if isinstance(parsed, list) and len(parsed) >= 2:
                    out2: List[str] = []
                    for ch in parsed[1].get("data", {}).get("children", []):
                        if ch.get("kind") != "t1":
                            continue
                        cd = ch.get("data") or {}
                        if str(cd.get("author") or "") in ("[deleted]", "AutoModerator"):
                            continue
                        txt = _clean_html_or_md(cd.get("body") or "", max_chars=240)
                        if len(txt) >= 16 and _is_safe_happy_candidate(txt):
                            out2.append(f"[{int(cd.get('score') or 0)} upvotes] {txt}")
                        if len(out2) >= max_comments:
                            break
                    if out2:
                        return out2
            except Exception:
                pass
    return []


# --- SUMBER B: PSX-PLACE (`psx-place.com` + TOP 3-5 BALASAN FORUM + PAUTAN ASAL) ---
def harvest_psx_place_candidates(feed_urls: List[str]) -> List[Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for f_url in feed_urls:
        code, xml_txt = _fetch_url_text(f_url, WEB_FETCH_HEADERS, timeout=15.0)
        if code != 200 or not xml_txt:
            continue
        try:
            root = ET.fromstring(xml_txt.encode("utf-8", errors="ignore"))
            for item in root.findall(".//item")[:14]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc_raw = item.findtext("description") or item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
                if not title or not link or not link.startswith("http"):
                    continue
                body = _clean_html_or_md(desc_raw, max_chars=900)
                if not _is_safe_happy_candidate(title, body):
                    continue
                imgs = re.findall(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', desc_raw, re.IGNORECASE)
                slots = [[html.unescape(u)] for u in dict.fromkeys(imgs) if not any(x in u.lower() for x in ("avatar", "smilie", "emoji"))][:4]
                sid = f"psx_{hashlib.sha256(link.encode('utf-8')).hexdigest()[:14]}"
                out[sid] = {
                    "source_type": "PSX_PLACE",
                    "source_id": sid,
                    "raw_post_id": sid,
                    "source_channel": "PSX-Place.com",
                    "subreddit": "PSXPlace",
                    "source_title": title,
                    "source_body": body,
                    "source_url": link,
                    "external_link": link,
                    "image_slots": slots,
                    "video_urls": [],
                    "image_count": len(slots),
                    "top_comments": [],
                    "rank_score": 480.0 + (len(slots) * 120.0),
                }
        except Exception:
            continue
    return list(out.values())


def enrich_psx_place_details_and_replies(cand: Dict[str, Any], max_replies: int = 5) -> None:
    url = str(cand.get("source_url") or "")
    if not url.startswith("http"):
        return
    code, page_html = _fetch_url_text(url, WEB_FETCH_HEADERS, timeout=16.0)
    if code != 200 or not page_html:
        return

    # Ekstrak og:image & imej dalam kandungan thread
    slots: List[List[str]] = list(cast(List[List[str]], cand.get("image_slots") or []))
    seen_u = {s[0] for s in slots if s}
    og_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.IGNORECASE)
    if og_m:
        u_og = urljoin(url, html.unescape(og_m.group(1)).strip())
        if u_og.startswith("http") and u_og not in seen_u:
            slots.insert(0, [u_og])
            seen_u.add(u_og)

    blocks = re.findall(r'<div class="bbWrapper"[^>]*>([\s\S]*?)</div>', page_html, re.IGNORECASE)
    if blocks:
        first_txt = _clean_html_or_md(blocks[0], max_chars=1200)
        if len(first_txt) > len(str(cand.get("source_body") or "")):
            cand["source_body"] = first_txt
        for blk in blocks[:3]:
            for raw_im in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', blk, re.IGNORECASE):
                full_im = urljoin(url, html.unescape(raw_im).strip())
                if full_im.startswith("http") and full_im not in seen_u and not any(x in full_im.lower() for x in ("avatar", "smilie", "emoji", "data:image")):
                    slots.append([full_im])
                    seen_u.add(full_im)
                    if len(slots) >= MASTODON_MAX_MEDIA_COUNT:
                        break

        replies: List[str] = []
        for rep_blk in blocks[1 : max_replies + 3]:
            rep_txt = _clean_html_or_md(rep_blk, max_chars=240)
            if len(rep_txt) >= 20 and _is_safe_happy_candidate(rep_txt):
                replies.append(f"[Ahli Forum PSX-Place] {rep_txt}")
            if len(replies) >= max_replies:
                break
        cand["top_comments"] = replies

    cand["image_slots"] = slots[:MASTODON_MAX_MEDIA_COUNT]
    cand["image_count"] = len(cand["image_slots"])


# --- SUMBER C: WIKIPEDIA / MEDIAWIKI API (FAKTA POSITIF + GAMBAR + PAUTAN ASAL) ---
def harvest_wikipedia_candidates(wiki_topics: List[str], now_myt: datetime) -> List[Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}

    # 1. Peristiwa bersejarah positif hari ini (On This Day)
    otd_url = f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{now_myt.month:02d}/{now_myt.day:02d}"
    code_o, raw_o = _fetch_url_text(otd_url, WIKI_API_HEADERS, timeout=14.0)
    positive_hooks = ("computer", "space", "moon", "nasa", "satellite", "game", "playstation", "sony", "science", "robot", "internet", "software", "telescope", "music", "film")
    if code_o == 200 and raw_o:
        try:
            events = json.loads(raw_o).get("events") or []
            for ev in events:
                yr = ev.get("year")
                ev_txt = str(ev.get("text") or "").strip()
                if not ev_txt or not any(h in ev_txt.lower() for h in positive_hooks):
                    continue
                if not _is_safe_happy_candidate(ev_txt):
                    continue
                pages = ev.get("pages") or []
                if not pages or not isinstance(pages[0], dict):
                    continue
                p0 = pages[0]
                page_url = str(((p0.get("content_urls") or {}).get("desktop") or {}).get("page") or "")
                if not page_url:
                    continue
                p_title = str(p0.get("normalizedtitle") or p0.get("title") or ev_txt[:60])
                extract = str(p0.get("extract") or ev_txt)
                slots: List[List[str]] = []
                orig_img = str((p0.get("originalimage") or {}).get("source") or "")
                thumb_img = str((p0.get("thumbnail") or {}).get("source") or "")
                if orig_img or thumb_img:
                    slots.append([u for u in (thumb_img, orig_img) if u][:2])
                sid = f"wiki_otd_{yr}_{hashlib.sha256(page_url.encode('utf-8')).hexdigest()[:10]}"
                out[sid] = {
                    "source_type": "WIKIPEDIA",
                    "source_id": sid,
                    "raw_post_id": sid,
                    "source_channel": "Wikipedia On-This-Day",
                    "subreddit": "Wikipedia",
                    "source_title": f"Sejarah Hari Ini ({yr}): {p_title}",
                    "source_body": f"Pada tahun {yr}, {ev_txt}. {extract}"[:1200],
                    "source_url": page_url,
                    "external_link": page_url,
                    "image_slots": slots,
                    "video_urls": [],
                    "image_count": len(slots),
                    "top_comments": [f"[Fakta Ensiklopedia {yr}] {ev_txt}"],
                    "rank_score": 520.0 + (120.0 if slots else 0.0),
                }
        except Exception:
            pass

    # 2. Artikel ensiklopedia terpilih (teknologi, retro gaming, AI, angkasa)
    sampled_topics = random.sample(wiki_topics, min(6, len(wiki_topics)))
    for topic_slug in sampled_topics:
        sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(topic_slug)}"
        code_s, raw_s = _fetch_url_text(sum_url, WIKI_API_HEADERS, timeout=12.0)
        if code_s != 200 or not raw_s:
            continue
        try:
            obj = json.loads(raw_s)
            title = str(obj.get("title") or topic_slug.replace("_", " "))
            extract = str(obj.get("extract") or "").strip()
            page_url = str(((obj.get("content_urls") or {}).get("desktop") or {}).get("page") or f"https://en.wikipedia.org/wiki/{topic_slug}")
            if not extract or not _is_safe_happy_candidate(title, extract):
                continue
            slots_t: List[List[str]] = []
            orig_u = str((obj.get("originalimage") or {}).get("source") or "")
            thumb_u = str((obj.get("thumbnail") or {}).get("source") or "")
            if orig_u or thumb_u:
                slots_t.append([u for u in (thumb_u, orig_u) if u][:2])
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", extract) if len(s.strip()) > 25]
            notes = [f"[Fakta Wikipedia] {s}" for s in sentences[:4]]
            sid = f"wiki_art_{hashlib.sha256(page_url.encode('utf-8')).hexdigest()[:12]}"
            out[sid] = {
                "source_type": "WIKIPEDIA",
                "source_id": sid,
                "raw_post_id": sid,
                "source_channel": "Wikipedia Encyclopedia",
                "subreddit": "Wikipedia",
                "source_title": title,
                "source_body": extract[:1200],
                "source_url": page_url,
                "external_link": page_url,
                "image_slots": slots_t,
                "video_urls": [],
                "image_count": len(slots_t),
                "top_comments": notes,
                "rank_score": 460.0 + (140.0 if slots_t else 0.0),
            }
        except Exception:
            continue
        time.sleep(0.15)

    return list(out.values())


# ==============================================================================
# 4. MEDIA SNAPSHOT (GAMBAR, VIDEO FFMPEG, PAUTAN OG) & OCR M07 (384PX, 2500 TOK)
# ==============================================================================
def _download_image_bytes(url_candidates: List[str]) -> Optional[bytes]:
    for raw_u in url_candidates:
        u = html.unescape(raw_u).strip().replace("&amp;", "&")
        if not u.startswith(("http://", "https://")):
            continue
        for hdrs in (WEB_FETCH_HEADERS, WIKI_API_HEADERS):
            try:
                r = requests.get(u, headers=hdrs, timeout=18, allow_redirects=True)
                if r.status_code == 200 and len(r.content) > 2048:
                    return r.content
            except Exception:
                continue
        try:
            proxy_u = f"https://wsrv.nl/?url={quote(u, safe='')}&w=1280&output=jpg"
            r3 = requests.get(proxy_u, headers=WEB_FETCH_HEADERS, timeout=20)
            if r3.status_code == 200 and len(r3.content) > 2048:
                return r3.content
        except Exception:
            pass
    return None


def _resolve_ffmpeg() -> Optional[str]:
    try:
        iio = importlib.import_module("imageio_ffmpeg")
        exe = str(iio.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _extract_video_snapshots_ffmpeg(video_url: str, prefix: str, max_frames: int = 2) -> List[Path]:
    ffmpeg_exe = _resolve_ffmpeg()
    if not ffmpeg_exe or not video_url:
        return []
    out_files: List[Path] = []
    for idx, ts in enumerate(("00:00:01", "00:00:04"), 1):
        if len(out_files) >= max_frames:
            break
        dst = WORK_MEDIA_DIR / f"{prefix}_vid_{idx:02d}.jpg"
        cmd = [ffmpeg_exe, "-y", "-ss", ts, "-i", video_url, "-frames:v", "1", "-q:v", "4", str(dst)]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18)
            if res.returncode == 0 and dst.exists() and dst.stat().st_size > 1500:
                out_files.append(dst)
        except Exception:
            continue
    return out_files


def _extract_external_link_og(link_url: str) -> Tuple[str, str, str]:
    if not link_url or not link_url.startswith("http"):
        return "", "", ""
    code, body = _fetch_url_text(link_url, WEB_FETCH_HEADERS, timeout=12.0)
    if code != 200 or not body:
        return "", "", ""
    snippet = body[:50000]
    t_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', snippet, re.IGNORECASE)
    if not t_m:
        t_m = re.search(r"<title[^>]*>([^<]+)</title>", snippet, re.IGNORECASE)
    d_m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:description|description)["\'][^>]+content=["\']([^"\']+)["\']', snippet, re.IGNORECASE)
    i_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', snippet, re.IGNORECASE)
    og_t = html.unescape(t_m.group(1)).strip()[:180] if t_m else ""
    og_d = html.unescape(d_m.group(1)).strip()[:300] if d_m else ""
    og_i = urljoin(link_url, html.unescape(i_m.group(1)).strip()) if i_m else ""
    return og_t, og_d, og_i


def prepare_media_and_run_m07_ocr(cand: Dict[str, Any]) -> Tuple[List[Path], str, str]:
    """
    Menyediakan sehingga 4 gambar galeri Mastodon dan menjalankan OCR M07
    (`384px`, `2500` token, `no_thinking`, `1` gambar per proses `llm.reset()`,
    maksimum `2` gambar sahaja per pos), kemudian menyahmuat VLM (`unload()`).
    """
    uid_tag = re.sub(r"[^a-zA-Z0-9]", "_", str(cand["source_id"]))[:24]
    gallery_paths: List[Path] = []
    media_mode = "TEXT_AND_LINK"

    # 1. Muat turun 1-4 gambar sumber jika ada
    for idx, slot in enumerate(cast(List[List[str]], cand.get("image_slots") or [])[:MASTODON_MAX_MEDIA_COUNT], 1):
        b = _download_image_bytes(slot)
        if not b:
            continue
        try:
            with Image.open(BytesIO(b)) as im_raw:
                im = im_raw.convert("RGB")
                if max(im.size) > 1280:
                    im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                out_p = WORK_MEDIA_DIR / f"{uid_tag}_img_{idx:02d}.jpg"
                im.save(out_p, format="JPEG", quality=88, optimize=True)
                gallery_paths.append(out_p)
        except Exception:
            continue

    if gallery_paths:
        media_mode = f"GALLERY_{len(gallery_paths)}_IMAGES"

    # 2. Jika ada video, buat snapshot ffmpeg (max 2)
    vid_urls = cast(List[str], cand.get("video_urls") or [])
    if not gallery_paths and vid_urls:
        snaps = _extract_video_snapshots_ffmpeg(vid_urls[0], prefix=uid_tag, max_frames=2)
        if snaps:
            gallery_paths.extend(snaps)
            media_mode = f"VIDEO_SNAPSHOT_{len(snaps)}_FRAMES"

    # 3. Jika ada pautan luaran, tarik ringkasan bacaan & og:image snapshot jika belum ada gambar
    ext_link = str(cand.get("external_link") or cand.get("source_url") or "")
    og_title, og_desc, og_img = _extract_external_link_og(ext_link)
    link_reading = ""
    if og_title or og_desc:
        link_reading = f"Tajuk Pautan: {og_title} | Ringkasan Pautan: {og_desc}".strip()

    if not gallery_paths and og_img.startswith("http"):
        b_og = _download_image_bytes([og_img])
        if b_og:
            try:
                with Image.open(BytesIO(b_og)) as im_og_raw:
                    im_og = im_og_raw.convert("RGB")
                    if max(im_og.size) > 1280:
                        im_og.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                    out_og = WORK_MEDIA_DIR / f"{uid_tag}_link_snap.jpg"
                    im_og.save(out_og, format="JPEG", quality=88, optimize=True)
                    gallery_paths.append(out_og)
                    media_mode = "LINK_CARD_SNAPSHOT"
            except Exception:
                pass

    # 4. Jalankan OCR M07 (`384px`, `2500` token, `no_thinking`, `1` gambar per proses `llm.reset()`, max `2` gambar)
    ocr_summary = ""
    if gallery_paths:
        try:
            setattr(m07_mod, "M07_MAX_TOKENS", OCR_MAX_TOKENS)
            setattr(m07_mod, "M07_IMAGE_MAX_DIM", OCR_MAX_DIM)
            ocr_res = mastodon_vision_ocr.analyze_images_up_to_2(
                image_sources=gallery_paths[:OCR_MAX_IMAGES_PER_POST],
                topic_hint=f"{cand['source_title']} | {og_title}",
                temp_work_dir=WORK_MEDIA_DIR / f"ocr_{uid_tag}",
                auto_unload=False,
            )
            ocr_summary = str(ocr_res.get("ocr_summary") or "").strip()
        finally:
            try:
                mastodon_vision_ocr.unload()
            except Exception:
                pass
            shutil.rmtree(WORK_MEDIA_DIR / f"ocr_{uid_tag}", ignore_errors=True)

    full_visual_and_link_context = " ; ".join(x for x in (ocr_summary, link_reading) if x)
    return gallery_paths[:MASTODON_MAX_MEDIA_COUNT], media_mode, full_visual_and_link_context


# ==============================================================================
# 5. INFERENS MODEL 4B STATELESS (`n_ctx=8192`, `5000` TOKEN THINKING, `llm.reset()`)
# ==============================================================================
def load_qwen_text_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(
            f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M13_N_CTX} | thinking={M13_THINKING_MAX_TOKENS} tok)...[/cyan]"
        )
        return Llama(
            model_path=str(model_path),
            n_ctx=M13_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M13_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _clean_bm_story(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = re.sub(r"^(?:kapsyen|cerita|hasil|output|post|status|min|saya|admin)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")

    for pat, rep in FILTERS_BUNDLE["phrases"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
    for pat, rep in FILTERS_BUNDLE["words"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)

    txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"[^\x20-\x7E\n]", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def generate_m13_mastodon_post_stateless(
    llm: Any,
    cand: Dict[str, Any],
    visual_and_link_ctx: str,
    game_fact: str,
    chosen_mood: Dict[str, Any],
    prompts_bundle: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["saya", "min"])
    source_url = str(cand["source_url"]).strip()
    channel_tag = re.sub(r"[^A-Za-z0-9]", "", str(cand.get("subreddit") or cand.get("source_type") or "RetroTech"))

    if bool(_RE_SOURCE_IS_GAMING.search(f"{cand['source_title']} {cand.get('source_body', '')}")):
        hashtags = f"#PS2RetroNostalgia #RetroGaming #PlayStation2 #{channel_tag}"
    else:
        hashtags = f"#PS2RetroNostalgia #Teknologi #KomunitiMY #{channel_tag}"

    footer_block = f"\n\n🔗 Sumber asal: {source_url}\n{hashtags}"
    available_for_story = max(180, MASTODON_SAFE_TOTAL_CHARS - len(footer_block))
    target_max_story = min(360, available_for_story)
    target_min_story = min(210, target_max_story - 40)

    sys_prompt = str(prompts_bundle["story_system"]).format(
        self_ref=self_ref,
        mood_label=chosen_mood["label"],
        mood_instruction=chosen_mood["instruction"],
        min_chars=target_min_story,
        max_chars=target_max_story,
    )

    comments_list = cast(List[str], cand.get("top_comments") or [])
    comments_block = (
        "\n".join(f"- {c}" for c in comments_list[:5])
        if comments_list
        else "- Komuniti berkongsi minat dan pengalaman positif mengenai topik ini."
    )
    visual_block = visual_and_link_ctx if visual_and_link_ctx else "Tiada lampiran visual tambahan; fokus pada teks sumber dan komen komuniti."
    fact_line = f"\nFAKTA KATALOG GAME (.DB): {game_fact}" if game_fact else ""

    usr_prompt = (
        f"SUMBER ({cand['source_type']} | {cand['source_channel']}):\n"
        f"- Tajuk Asal: {cand['source_title']}\n"
        f"- Huraian / Ringkasan Sumber: {str(cand.get('source_body') or '')[:950]}\n"
        f"- 3-5 Komen / Perbincangan Teratas Komuniti:\n{comments_block}\n"
        f"- Bacaan Visual OCR & Pautan: {visual_block}{fact_line}\n\n"
        f"Fikirkan secara teratur dalam <think>...</think> supaya cerita tepat, ceria, neutral, dan dalam Bahasa Melayu Malaysia, "
        f"kemudian tulis 2 hingga 3 ayat lengkap ({target_min_story}-{target_max_story} aksara, 0 emoji, 0 URL):"
    )

    recent_hashes = {str(p.get("story_hash") or "") for p in recent_posts}
    _chat_fn: Any = cast(Any, llm.create_chat_completion)

    for attempt in range(1, 6):
        # 1 Tugasan = 1 Panggilan Stateless dengan llm.reset() setiap cubaan
        llm.reset()
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": usr_prompt},
            ],
            "temperature": float(chosen_mood["temperature"]),
            "top_p": float(chosen_mood["top_p"]),
            "top_k": int(chosen_mood["top_k"]),
            "repeat_penalty": float(chosen_mood["repeat_penalty"]),
            "max_tokens": M13_THINKING_MAX_TOKENS,
        }
        try:
            raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            raw_resp = _chat_fn(**call_kwargs)

        resp = cast(Dict[str, Any], raw_resp)
        choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
        msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
        raw_out = str(msg.get("content") or "")

        cleaned = _clean_bm_story(raw_out, self_ref=self_ref)
        if not cleaned or FILTERS_BUNDLE["re_sensitive"].search(cleaned):
            continue

        # Potong pada noktah/tanda soal terakhir supaya ayat lengkap & muat bersama pautan asal
        sliced = cleaned[:target_max_story]
        stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
        fitted_story = ""
        for pos in reversed(stops):
            sub_s = sliced[:pos].strip()
            if len(sub_s) >= target_min_story:
                fitted_story = sub_s
                break
        if not fitted_story and len(cleaned) <= target_max_story and cleaned[-1] in ".!?":
            fitted_story = cleaned
        if not fitted_story:
            continue

        s_hash = hashlib.sha256(fitted_story.lower().encode("utf-8")).hexdigest()
        if s_hash in recent_hashes:
            continue

        post_caption = f"{fitted_story}{footer_block}"
        if len(post_caption) > 500:
            continue

        return True, {
            "persona_ref": self_ref,
            "story_bm": fitted_story,
            "post_caption": post_caption,
            "story_hash": s_hash,
            "attempt": attempt,
        }

    return False, {"error": "Gagal menjana olahan cerita sah selepas 5 cubaan stateless."}


# ==============================================================================
# 6. KLIEN REST API MASTODON (GALERI 1-4 GAMBAR + POST + BALASAN PERTAMA)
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


class MastodonM13Publisher:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.my_acct: str = ""

    def verify_account(self) -> None:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = cast(Dict[str, Any], resp.json())
        host = urlparse(self.base_url).netloc
        self.my_acct = f"@{acc.get('username', '')}@{host}"

    def upload_media(self, img_path: Path, alt_text: str) -> Optional[str]:
        with open(img_path, "rb") as f:
            resp = requests.post(
                f"{self.base_url}/api/v2/media",
                headers=self.headers,
                files={"file": (img_path.name, f, "image/jpeg")},
                data={"description": alt_text[:400]},
                timeout=45,
            )
        if resp.status_code not in (200, 202):
            return None
        data = cast(Dict[str, Any], resp.json())
        media_id = str(data.get("id") or "")
        if not media_id:
            return None
        if resp.status_code == 202:
            for _ in range(10):
                time.sleep(1.5)
                chk = requests.get(f"{self.base_url}/api/v1/media/{media_id}", headers=self.headers, timeout=15)
                if chk.status_code == 200:
                    break
        return media_id

    def publish_post_and_first_reply(
        self,
        post_caption: str,
        image_paths: List[Path],
        alt_text_base: str,
        reply_text: str,
    ) -> Dict[str, str]:
        media_ids: List[str] = []
        for idx, p in enumerate(image_paths[:MASTODON_MAX_MEDIA_COUNT], 1):
            if p.exists():
                mid = self.upload_media(p, f"{alt_text_base[:220]} (Visual {idx})")
                if mid:
                    media_ids.append(mid)

        payload: Dict[str, Any] = {
            "status": post_caption[:500],
            "language": "ms",
            "visibility": "public",
        }
        if media_ids:
            payload["media_ids"] = media_ids

        json_headers = {**self.headers, "Content-Type": "application/json"}
        res_main = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=json_headers,
            json=payload,
            timeout=30,
        )
        res_main.raise_for_status()
        main_data = cast(Dict[str, Any], res_main.json())
        status_id = str(main_data.get("id") or "")
        status_url = str(main_data.get("url") or "")

        reply_id = ""
        if status_id and reply_text.strip():
            time.sleep(2.0)
            rep_payload = {
                "status": reply_text.strip()[:500],
                "in_reply_to_id": status_id,
                "language": "ms",
                "visibility": "public",
            }
            res_rep = requests.post(
                f"{self.base_url}/api/v1/statuses",
                headers=json_headers,
                json=rep_payload,
                timeout=30,
            )
            if res_rep.status_code == 200:
                reply_id = str(cast(Dict[str, Any], res_rep.json()).get("id") or "")

        return {
            "status_id": status_id,
            "status_url": status_url,
            "reply_id": reply_id,
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`M13`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="M13: Enjin Cerita Multi-Sumber Mastodon (56 Subreddit + PSX-Place + Wikipedia + M07 OCR + Pautan Asal)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji penjanaan tanpa post ke Mastodon.")
    parser.add_argument(
        "--source",
        type=str,
        default="auto",
        choices=("auto", "reddit", "psx", "wikipedia"),
        help="Pilih sumber tertentu atau 'auto' mengikut giliran seimbang.",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m13_mastodon_story_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M13 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return 0

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())

        sources_cfg = load_m13_sources_txt()
        prompts_bundle = load_m13_prompts_txt()
        coordinator = MastodonM13Coordinator(M13_HISTORY_DB_PATH)
        recent_posts = coordinator.get_recent_posts(limit=15)

        publisher = MastodonM13Publisher(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        publisher.verify_account()

        last_mood = str(recent_posts[0].get("mood_id") or "") if recent_posts else ""
        avail_moods = [m for m in M13_4_MOOD_PRESETS if m["mood_id"] != last_mood] or M13_4_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MULTI-SOURCE STORY PUBLISHER MASTODON (M13 + M07 OCR)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {publisher.my_acct} | Sumber: Reddit (56 Subs) + PSX-Place + Wikipedia\n"
                f"Mood: {chosen_mood['label']} | OCR: 384px, 2500 tok, no_thinking, max 2 gambar[/dim]",
                border_style="cyan",
            )
        )

        # 1. Tarik calon daripada Reddit (56 Subreddit), PSX-Place & Wikipedia
        with console.status("[bold cyan]Menarik calon idea & media daripada Reddit (56 Subreddit), PSX-Place & Wikipedia...[/bold cyan]"):
            all_cands: List[Dict[str, Any]] = []
            if args.source in ("auto", "reddit"):
                all_cands.extend(harvest_reddit_candidates(sources_cfg["subreddits"], max_subs_per_run=16))
            if args.source in ("auto", "psx"):
                all_cands.extend(harvest_psx_place_candidates(sources_cfg["psx_feeds"]))
            if args.source in ("auto", "wikipedia"):
                all_cands.extend(harvest_wikipedia_candidates(sources_cfg["wiki_topics"], now_myt))

        fresh_cands = [
            c for c in all_cands
            if not coordinator.is_source_used_within_60_days(c["source_id"], c["source_title"], now_epoch)
        ]
        if not fresh_cands:
            raise RuntimeError("Tiada calon baharu ditemui merentasi Reddit, PSX-Place, atau Wikipedia (semua dalam cooldown 60 hari).")

        # Seimbangkan giliran sumber supaya tidak tertumpu kepada 1 sumber sahaja
        last_src_type = str(recent_posts[0].get("source_type") or "") if recent_posts else ""
        fresh_cands.sort(
            key=lambda x: (
                1 if str(x["source_type"]) != last_src_type else 0,
                1 if int(x.get("image_count") or 0) > 0 else 0,
                float(x.get("rank_score") or 0.0),
            ),
            reverse=True,
        )

        # 2. Pilih calon terbaik, tarik 3-5 komen teratas, sediakan gambar/video/link & jalankan M07 OCR
        chosen_cand: Optional[Dict[str, Any]] = None
        gallery_images: List[Path] = []
        image_sha_list: List[str] = []
        media_mode = "TEXT_AND_LINK"
        visual_link_ctx = ""

        for cand in fresh_cands[:18]:
            if cand["source_type"] == "REDDIT":
                cand["top_comments"] = enrich_reddit_top_comments(cand, max_comments=5)
            elif cand["source_type"] == "PSX_PLACE":
                enrich_psx_place_details_and_replies(cand, max_replies=5)

            imgs, m_mode, v_ctx = prepare_media_and_run_m07_ocr(cand)
            if imgs:
                dup_img, hashes = coordinator.are_images_used_within_60_days(imgs, now_epoch)
                if dup_img:
                    for p_del in imgs:
                        p_del.unlink(missing_ok=True)
                    continue
                image_sha_list = hashes

            chosen_cand = cand
            gallery_images = imgs
            media_mode = m_mode
            visual_link_ctx = v_ctx
            break

        if chosen_cand is None:
            raise RuntimeError("Gagal menyediakan calon dengan media/sumber sah pada larian ini.")

        # 3. Jana cerita Bahasa Melayu Malaysia (Stateless n_ctx=8192, 5000 token thinking, llm.reset())
        topic_blob = f"{chosen_cand['source_title']} {chosen_cand.get('source_body', '')} {' '.join(chosen_cand.get('top_comments') or [])}"
        game_fact = coordinator.fetch_readonly_game_fact(topic_blob)
        reply_pkg = coordinator.build_first_reply_pkg(topic_blob, recent_posts, prompts_bundle)

        llm_text = load_qwen_text_llm()
        try:
            ok_gen, gen_pkg = generate_m13_mastodon_post_stateless(
                llm=llm_text,
                cand=chosen_cand,
                visual_and_link_ctx=visual_link_ctx,
                game_fact=game_fact,
                chosen_mood=chosen_mood,
                prompts_bundle=prompts_bundle,
                recent_posts=recent_posts,
            )
        finally:
            try:
                if hasattr(llm_text, "close"):
                    llm_text.close()
            except Exception:
                pass
            del llm_text
            gc.collect()

        if not ok_gen:
            raise RuntimeError(f"Gagal menjana cerita M13: {gen_pkg}")

        tbl = Table(title="1. Pelan Siaran Mastodon M13", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Sumber & Saluran", f"{chosen_cand['source_type']} | {chosen_cand['source_channel']}")
        tbl.add_row("Tajuk Sumber", chosen_cand["source_title"][:75])
        tbl.add_row("Pautan Asal Wajib", chosen_cand["source_url"])
        tbl.add_row("Komen Komuniti", f"{len(chosen_cand.get('top_comments') or [])} komen/fakta disuap ke LLM")
        tbl.add_row("Media & OCR", f"{media_mode} ({len(gallery_images)} gambar)")
        tbl.add_row("Mood LLM", f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]STATUS UTAMA MASTODON ({len(gen_pkg['post_caption'])}/500 aksara):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]BALASAN PERTAMA ({reply_pkg['reply_mode']}):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="2. Pratonton Hantaran Mastodon M13",
                border_style="green",
            )
        )

        # 4. Terbit ke Mastodon & Simpan Rekod
        pub_res = {"status_id": "DRY_RUN", "status_url": "DRY_RUN", "reply_id": "DRY_RUN"}
        if not args.dry_run:
            pub_res = publisher.publish_post_and_first_reply(
                post_caption=gen_pkg["post_caption"],
                image_paths=gallery_images,
                alt_text_base=chosen_cand["source_title"],
                reply_text=reply_pkg["reply_text"],
            )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE MASTODON![/bold green] "
                f"URL: [bold white]{pub_res['status_url']}[/bold white]"
            )

        post_uid = f"m13_{now_epoch}_{gen_pkg['story_hash'][:10]}"
        final_record = {
            "post_uid": post_uid,
            "source_type": chosen_cand["source_type"],
            "source_id": chosen_cand["source_id"],
            "source_channel": chosen_cand["source_channel"],
            "source_title": chosen_cand["source_title"],
            "source_url": chosen_cand["source_url"],
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "mood_id": chosen_mood["mood_id"],
            "image_count": len(gallery_images),
            "image_sha256_list": image_sha_list,
            "ocr_summary": visual_link_ctx,
            "story_bm": gen_pkg["story_bm"],
            "post_caption": gen_pkg["post_caption"],
            "story_hash": gen_pkg["story_hash"],
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_text": reply_pkg["reply_text"],
            "mastodon_status_id": pub_res["status_id"],
            "mastodon_status_url": pub_res["status_url"],
            "mastodon_reply_id": pub_res["reply_id"],
        }

        if not args.dry_run:
            coordinator.save_published_record(final_record)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif M13 (ps2_mastodon_m13_posts_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0
    finally:
        if lock_token:
            ps2art_redis.release_lock("m13_mastodon_story_lock", lock_token)


if __name__ == "__main__":
    sys.exit(main())
