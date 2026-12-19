#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENEMUAN ORGANIK KOMUNITI THREADS (T22)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T22_threads_community_discovery.py
#
# CIRI UTAMA:
# 1. Sesi Kekal Camoufox/Camoucat + Redis (`F03`):
#    - Mod `--capture-session`: Log masuk manual kali pertama ke Threads,
#      kemudian simpan kuki + localStorage + userAgent secara kekal ke Redis.
#    - Perlindungan Kuki Bersih: Berhenti awal (early abort) selepas 3 kata kunci
#      berturut-turut pulang 0 calon + simpan snapshot PNG & HTML diagnostik.
# 2. Kecerdasan Berganda `core_mini_engine` (`braderdin007/mini-engine`):
#    - `F01`: Semakan kesihatan & Cloudflare keepalive Space.
#    - `F02` (LLM): Penjanaan 70% kata kunci carian + penapisan konteks profil/pos.
#    - `F03` (VLM): Audit visual imej (384px) sebelum tindakan Like.
# 3. Pangkalan Data Eksklusif (`data/threads/ps2_threads_community_discovery.db`):
#    - Had 100 kata kunci sebelum membuka mod guna semula, auto-clean `-wal/-shm`.
# 4. Sasaran Boleh Laras (Lalai: `--follow-limit 20` & `--like-limit 20`).
# ==============================================================================

from __future__ import annotations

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
import base64
import hashlib
import html
import importlib
import importlib.util
import json
import random
import re
import sqlite3
import time
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import quote

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()
_MYT_LOG_TZ = timezone(timedelta(hours=8))


def _ts_myt() -> str:
    return datetime.now(tz=_MYT_LOG_TZ).strftime("%Y-%m-%d %H:%M:%S MYT")


def _fmt_elapsed(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.2f}s"
    mins = int(sec // 60)
    rem = sec - (mins * 60)
    return f"{mins}m {rem:.1f}s"


def log_t22(msg: str, elapsed_sec: Optional[float] = None) -> None:
    dur_tag = f" [bold green](siap dalam {_fmt_elapsed(elapsed_sec)})[/bold green]" if elapsed_sec is not None else ""
    console.print(f"[dim][{_ts_myt()}][/dim] {msg}{dur_tag}")


# [PENANDA FUNGSI: T22_01_KONFIGURASI_DAN_IMPORT_MODUL]
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
CORE_MINI_DIR = PROJECT_ROOT / "core_mini_engine"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR, CORE_MINI_DIR):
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


f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
ps2art_redis: Any = getattr(f03, "ps2art_redis")

from core_mini_engine.F01_hf_mini_space_guard import get_mini_space_guard
from core_mini_engine.F02_hf_qwen35_llm_engine import get_mini_llm_engine
from core_mini_engine.F03_hf_qwen35_vlm_auditor import get_mini_vlm_auditor

MYT = timezone(timedelta(hours=8))

DATA_THREADS_DIR: Path = PROJECT_ROOT / "data" / "threads"
TEMP_T22_DIR: Path = PROJECT_ROOT / "temp" / "t22_threads"

DISCOVERY_DB_PATH: Path = DATA_THREADS_DIR / "ps2_threads_community_discovery.db"
LOCAL_STATE_PATH: Path = TEMP_T22_DIR / "t22_threads_session_state.json"
BROWSER_PROFILE_DIR: Path = TEMP_T22_DIR / "browser_profile"
LAST_REPORT_JSON: Path = TEMP_T22_DIR / "t22_last_discovery_report.json"
FORCED_BROWSER_LOCALE: str = "en-US"

T22_PROMPTS_TXT: Path = PROMPTS_DIR / "t22_prompts_bm.txt"
T22_SOURCES_TXT: Path = PROMPTS_DIR / "t22_sources_keywords.txt"
T22_FILTERS_TXT: Path = PROMPTS_DIR / "t22_filters_guard.txt"

REDIS_SESSION_KV_KEY: str = "t22:threads:session_state"
THREADS_BASE_URL: str = os.getenv("PS2N_THREADS_BASE_URL", "https://www.threads.com").rstrip("/")

DEFAULT_FOLLOW_LIMIT: int = 20
DEFAULT_LIKE_LIMIT: int = 20
DEFAULT_ACTION_DELAY: float = 4.5

KEYWORD_REUSE_HOURS: int = 48
DB_MAX_KEYWORDS: int = 100
LIKED_POSTS_RETENTION_DAYS: int = 90
DB_MAX_SPLIT_BYTES: int = 26 * 1024 * 1024

AI_KEYWORD_RATIO: float = 0.70
ROUND1_KEYWORD_BUDGET: int = 24
ROUND2_KEYWORD_BUDGET: int = 14
MAX_QUALIFIED_CANDIDATES: int = 250
LIKE_TO_FOLLOW_SHARE: float = 0.60
MAX_TOPUP_ROUNDS: int = 2

TIER_ORDER: List[str] = [
    "TIER_1_MELAYU",
    "TIER_2_MALAYSIA",
    "TIER_3_INDONESIA",
    "TIER_4_INTERNATIONAL",
]

TIER_LABELS: Dict[str, str] = {
    "TIER_1_MELAYU": "1. Melayu (Utama)",
    "TIER_2_MALAYSIA": "2. Malaysia (MY/EN)",
    "TIER_3_INDONESIA": "3. Indonesia (Santai)",
    "TIER_4_INTERNATIONAL": "4. Antarabangsa (EN)",
}

TIER_QUOTA_SHARES: Dict[str, float] = {
    "TIER_1_MELAYU": 0.45,
    "TIER_2_MALAYSIA": 0.30,
    "TIER_3_INDONESIA": 0.12,
    "TIER_4_INTERNATIONAL": 0.13,
}

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# [PENANDA FUNGSI: T22_02_PEMUAT_3_FAIL_TXT_DAN_PENAPIS_TIER]
def load_t22_prompts_txt() -> Dict[str, Any]:
    sys_lines: List[str] = []
    angles: List[Dict[str, str]] = []
    sec = ""

    if T22_PROMPTS_TXT.exists():
        for raw in T22_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[KEYWORD_SYSTEM_PROMPT]" in up:
                    sec = "SYS"
                elif "[DISCOVERY_ANGLES]" in up:
                    sec = "ANG"
                continue
            if sec == "SYS":
                sys_lines.append(raw)
            elif sec == "ANG" and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 3 and parts[1] in TIER_ORDER:
                    angles.append({"id": parts[0], "tier": parts[1], "angle": parts[2]})

    if not angles:
        angles = [
            {
                "id": "ANG01",
                "tier": "TIER_1_MELAYU",
                "angle": "Sembang santai harian rakyat Malaysia tentang makanan, kopi dan kerja",
            }
        ]

    return {
        "keyword_system": "\n".join(sys_lines).strip(),
        "angles": angles,
    }


def load_t22_sources_txt() -> Dict[str, List[str]]:
    pools: Dict[str, List[str]] = {t: [] for t in TIER_ORDER}
    sec = ""

    if T22_SOURCES_TXT.exists():
        for raw in T22_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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
                for tok in s.split(","):
                    clean_k = re.sub(r"\s+", " ", tok).strip().lower()
                    if clean_k and clean_k not in pools[sec]:
                        pools[sec].append(clean_k)

    if not pools["TIER_1_MELAYU"]:
        pools["TIER_1_MELAYU"] = ["korang makan apa", "kedai mamak kl", "teh tarik kaw", "zaman ps2 dulu"]
    if not pools["TIER_2_MALAYSIA"]:
        pools["TIER_2_MALAYSIA"] = ["ps2 malaysia", "retro gaming malaysia", "kuala lumpur food", "kopi selangor"]
    if not pools["TIER_3_INDONESIA"]:
        pools["TIER_3_INDONESIA"] = ["ps2 indonesia", "rental ps2", "game klasik ps2"]
    if not pools["TIER_4_INTERNATIONAL"]:
        pools["TIER_4_INTERNATIONAL"] = ["playstation 2", "ps2 nostalgia", "retro gaming", "crt gaming"]

    return pools


def load_t22_filters_txt() -> Dict[str, re.Pattern[str]]:
    spam_tokens: List[str] = []
    malay_words: List[str] = []
    my_markers: List[str] = []
    id_markers: List[str] = []
    intl_markers: List[str] = []
    sec = ""

    if T22_FILTERS_TXT.exists():
        for raw in T22_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[REJECT_SPAM_AND_TOXIC]" in up:
                    sec = "SPAM"
                elif "[MALAY_CORE_SIGNALS]" in up:
                    sec = "MY_CORE"
                elif "[MALAYSIA_MARKERS]" in up:
                    sec = "MY_LOC"
                elif "[INDONESIA_MARKERS]" in up:
                    sec = "ID_LOC"
                elif "[INTERNATIONAL_RETRO_TECH_MARKERS]" in up:
                    sec = "INTL"
                continue
            items = [x.strip().lower() for x in s.split(",") if x.strip()]
            if sec == "SPAM":
                spam_tokens.extend(items)
            elif sec == "MY_CORE":
                malay_words.extend(items)
            elif sec == "MY_LOC":
                my_markers.extend(items)
            elif sec == "ID_LOC":
                id_markers.extend(items)
            elif sec == "INTL":
                intl_markers.extend(items)

    def _compile_word_re(words_list: List[str], fallback: List[str]) -> re.Pattern[str]:
        src = list(dict.fromkeys(words_list or fallback))
        return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in src) + r")\b", re.IGNORECASE)

    return {
        "re_spam": _compile_word_re(spam_tokens, ["slot", "gacor", "judi", "nsfw", "porn"]),
        "re_malay": _compile_word_re(malay_words, ["korang", "geng", "saya", "aku", "dan", "yang", "tak", "dah"]),
        "re_my_loc": _compile_word_re(my_markers, ["malaysia", "kuala lumpur", "selangor", "penang", "mamak"]),
        "re_id_loc": _compile_word_re(id_markers, ["indonesia", "jakarta", "bandung", "surabaya", "gue", "nggak"]),
        "re_intl": _compile_word_re(intl_markers, ["ps2", "playstation 2", "retrogaming", "crt", "linux"]),
    }


FILTERS_BUNDLE: Dict[str, re.Pattern[str]] = load_t22_filters_txt()


def classify_threads_tier(
    text_blob: str,
    username: str = "",
    default_tier: str = "TIER_2_MALAYSIA",
) -> Optional[str]:
    """Mengelaskan profil/hantaran Threads ke dalam 4 peringkat keutamaan atau None jika ditolak."""
    combined = f"{username} {text_blob}".strip()
    if not combined:
        return None
    if _RE_FOREIGN_SCRIPTS.search(combined):
        return None
    if FILTERS_BUNDLE["re_spam"].search(combined):
        return None
    if len(re.findall(r"\b(?:ang|mga|nang|yung|dito|siya|niya|namin|natin|kayo)\b", combined, re.IGNORECASE)) >= 2:
        return None

    low = combined.lower()
    user_low = username.lower()
    malay_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_malay"].finditer(low)})
    my_loc_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_my_loc"].finditer(low)})
    id_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_id_loc"].finditer(low)})
    intl_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_intl"].finditer(low)})

    is_id_hint = (".id" in user_low) or bool(re.search(r"(?:_id|\.id)$", user_low))
    is_my_hint = (not is_id_hint) and bool(re.search(r"(?:_my|\.my)$", user_low))

    if malay_hits >= 2 and id_hits == 0 and not is_id_hint:
        return "TIER_1_MELAYU"

    if is_my_hint or (my_loc_hits >= 1 and not is_id_hint) or (malay_hits >= 1 and id_hits == 0 and not is_id_hint):
        return "TIER_2_MALAYSIA"

    if is_id_hint or id_hits >= 1:
        if intl_hits >= 1 or any(w in low for w in ("retro", "ps2", "game", "musik", "kopi", "teknologi", "linux")):
            return "TIER_3_INDONESIA"
        return None

    if intl_hits >= 1 or default_tier == "TIER_4_INTERNATIONAL":
        if len(re.findall(r"[A-Za-z]{3,}", combined)) >= 3:
            return "TIER_4_INTERNATIONAL"

    return None


def compute_post_sha256(username: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{username.lower()}:{norm}".encode("utf-8", errors="ignore")).hexdigest()


# [PENANDA FUNGSI: T22_03_PANGKALAN_DATA_EKSKLUSIF_SQLITE]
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


class ThreadsDiscoveryStore:
    """Pengurus SQLite eksklusif di data/threads/ps2_threads_community_discovery.db."""

    def __init__(self, db_path: Path = DISCOVERY_DB_PATH) -> None:
        DATA_THREADS_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS followed_accounts (
                    username TEXT PRIMARY KEY,
                    profile_url TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    followed_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS liked_posts (
                    post_key TEXT PRIMARY KEY,
                    post_sha256 TEXT NOT NULL,
                    author_username TEXT NOT NULL,
                    post_url TEXT DEFAULT '',
                    post_text TEXT DEFAULT '',
                    has_media INTEGER DEFAULT 0,
                    vlm_note TEXT DEFAULT '',
                    tier TEXT NOT NULL,
                    liked_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS keyword_history (
                    keyword TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'CURATED',
                    times_used INTEGER NOT NULL DEFAULT 0,
                    last_used_epoch INTEGER NOT NULL DEFAULT 0,
                    hits_found INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_t22_liked_sha ON liked_posts(post_sha256)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_t22_kw_used ON keyword_history(times_used ASC, last_used_epoch ASC)")

            cutoff_like_iso = (datetime.now(tz=MYT) - timedelta(days=LIKED_POSTS_RETENTION_DAYS)).isoformat()
            conn.execute("DELETE FROM liked_posts WHERE liked_at_iso < ?", (cutoff_like_iso,))

            self._enforce_100_keyword_cap_conn(conn)
            conn.commit()
            conn.execute("PRAGMA incremental_vacuum;")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def _enforce_100_keyword_cap_conn(self, conn: sqlite3.Connection) -> None:
        total = int(conn.execute("SELECT COUNT(*) FROM keyword_history").fetchone()[0])
        if total > DB_MAX_KEYWORDS:
            excess = total - DB_MAX_KEYWORDS
            conn.execute(
                """
                DELETE FROM keyword_history
                WHERE keyword IN (
                    SELECT keyword FROM keyword_history
                    ORDER BY last_used_epoch ASC, times_used ASC
                    LIMIT ?
                )
                """,
                (excess,),
            )

    def get_total_keywords_count(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return int(conn.execute("SELECT COUNT(*) FROM keyword_history").fetchone()[0])
        finally:
            conn.close()

    def is_keyword_reuse_unlocked(self) -> bool:
        return self.get_total_keywords_count() >= DB_MAX_KEYWORDS

    def sync_curated_keywords(self, sources_cfg: Dict[str, List[str]]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            current_total = int(conn.execute("SELECT COUNT(*) FROM keyword_history").fetchone()[0])
            for tier_key, kw_list in sources_cfg.items():
                for kw in kw_list:
                    kw_norm = kw.strip().lower()
                    if not kw_norm:
                        continue
                    exists = conn.execute(
                        "SELECT 1 FROM keyword_history WHERE keyword = ? LIMIT 1",
                        (kw_norm,),
                    ).fetchone()
                    if exists:
                        conn.execute(
                            "UPDATE keyword_history SET tier = ? WHERE keyword = ? AND source = 'CURATED'",
                            (tier_key, kw_norm),
                        )
                    elif current_total < DB_MAX_KEYWORDS:
                        conn.execute(
                            """
                            INSERT INTO keyword_history (keyword, tier, source, times_used, last_used_epoch, hits_found)
                            VALUES (?, ?, 'CURATED', 0, 0, 0)
                            """,
                            (kw_norm, tier_key),
                        )
                        current_total += 1
            self._enforce_100_keyword_cap_conn(conn)
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_active_cooldown_keywords(self, cooldown_hours: int = KEYWORD_REUSE_HOURS) -> Set[str]:
        if self.is_keyword_reuse_unlocked():
            return set()
        cutoff = int(time.time()) - (cooldown_hours * 3600)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT keyword FROM keyword_history WHERE last_used_epoch >= ?",
                (cutoff,),
            ).fetchall()
            return {str(r[0]).strip().lower() for r in rows if r and r[0]}
        finally:
            conn.close()

    def pick_fresh_curated_keywords(
        self,
        tier_filter: str,
        count: int,
        exclude_keywords: Set[str],
        sources_cfg: Optional[Dict[str, List[str]]] = None,
    ) -> List[Tuple[str, str, str]]:
        cooldown_set = self.get_active_cooldown_keywords(KEYWORD_REUSE_HOURS)
        conn = sqlite3.connect(str(self.db_path))
        try:
            if tier_filter != "auto" and tier_filter in TIER_ORDER:
                rows = conn.execute(
                    """
                    SELECT keyword, tier, source FROM keyword_history
                    WHERE tier = ?
                    ORDER BY CASE WHEN source = 'CURATED' THEN 0 ELSE 1 END, times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (tier_filter, count * 6),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT keyword, tier, source FROM keyword_history
                    ORDER BY CASE WHEN source = 'CURATED' THEN 0 ELSE 1 END, times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (count * 10,),
                ).fetchall()
        finally:
            conn.close()

        by_tier: Dict[str, List[Tuple[str, str, str]]] = {t: [] for t in TIER_ORDER}
        for kw, t_name, src_name in rows:
            k_str = str(kw)
            t_str = str(t_name)
            s_str = str(src_name or "CURATED")
            if k_str in exclude_keywords or k_str in cooldown_set:
                continue
            if t_str in by_tier:
                by_tier[t_str].append((k_str, t_str, s_str))

        if sources_cfg:
            for t_key, kw_list in sources_cfg.items():
                if tier_filter != "auto" and t_key != tier_filter:
                    continue
                shuffled = list(kw_list)
                random.shuffle(shuffled)
                for k_raw in shuffled:
                    if k_raw not in exclude_keywords and not any(x[0] == k_raw for x in by_tier[t_key]):
                        by_tier[t_key].append((k_raw, t_key, "CURATED"))

        chosen: List[Tuple[str, str, str]] = []
        if tier_filter != "auto" and tier_filter in TIER_ORDER:
            return by_tier[tier_filter][:count]

        for t_key in TIER_ORDER:
            share_cnt = max(1, round(count * TIER_QUOTA_SHARES[t_key]))
            for item in by_tier[t_key][:share_cnt]:
                if len(chosen) < count and not any(x[0] == item[0] for x in chosen):
                    chosen.append(item)

        for t_key in TIER_ORDER:
            for item in by_tier[t_key]:
                if len(chosen) >= count:
                    break
                if not any(x[0] == item[0] for x in chosen):
                    chosen.append(item)

        return chosen[:count]

    def record_keyword_usage(self, keyword: str, tier: str, source: str, hits_found: int, now_epoch: int) -> None:
        kw_norm = keyword.strip().lower()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO keyword_history (keyword, tier, source, times_used, last_used_epoch, hits_found)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(keyword) DO UPDATE SET
                    times_used = times_used + 1,
                    last_used_epoch = excluded.last_used_epoch,
                    hits_found = hits_found + excluded.hits_found
                """,
                (kw_norm, tier, source, now_epoch, hits_found),
            )
            self._enforce_100_keyword_cap_conn(conn)
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_followed_usernames(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT username FROM followed_accounts").fetchall()
            return {str(r[0]).strip().lower() for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_liked_keys_and_hashes(self) -> Tuple[Set[str], Set[str]]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT post_key, post_sha256 FROM liked_posts").fetchall()
            keys = {str(r[0]) for r in rows if r and r[0]}
            shas = {str(r[1]) for r in rows if r and r[1]}
            return keys, shas
        finally:
            conn.close()

    def save_followed_account(self, username: str, profile_url: str, tier: str, followed_at_iso: str) -> None:
        uname = username.strip().lstrip("@").lower()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO followed_accounts (username, profile_url, tier, followed_at_iso)
                VALUES (?, ?, ?, ?)
                """,
                (uname, profile_url, tier, followed_at_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def save_liked_post(
        self,
        post_key: str,
        post_sha256: str,
        author_username: str,
        tier: str,
        liked_at_iso: str,
        post_url: str = "",
        post_text: str = "",
        has_media: int = 0,
        vlm_note: str = "",
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO liked_posts (
                    post_key, post_sha256, author_username, post_url, post_text,
                    has_media, vlm_note, tier, liked_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_key,
                    post_sha256,
                    author_username.strip().lstrip("@").lower(),
                    post_url,
                    post_text[:400],
                    int(has_media),
                    vlm_note[:240],
                    tier,
                    liked_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# [PENANDA FUNGSI: T22_04_PENJANA_KATA_KUNCI_DAN_PENAPIS_AI_MINI_ENGINE]
_TIER_AUDIENCE_HINTS: Dict[str, str] = {
    "TIER_1_MELAYU": "Pengguna Threads berbahasa Melayu harian di Malaysia (sembang santai, makanan, kerja, kenangan PS2)",
    "TIER_2_MALAYSIA": "Komuniti Malaysia di Threads dalam Bahasa Melayu atau Inggeris (bandar tempatan, kopi, retro, gajet MY)",
    "TIER_3_INDONESIA": "Komuniti santai Nusantara yang meminati game klasik PS2, muzik santai atau kopi",
    "TIER_4_INTERNATIONAL": "Global English-speaking Threads enthusiasts of classic PlayStation 2, retro handhelds, CRT or local AI",
}


def _is_valid_spaced_keyword(raw_kw: str, template_keywords: Set[str], angle_words: Set[str]) -> Optional[str]:
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", raw_kw or "").strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned or len(cleaned) < 5 or len(cleaned) > 34:
        return None
    words = cleaned.split(" ")
    if len(words) < 2 or len(words) > 3:
        return None
    for w in words:
        if len(w) < 2 or len(w) > 13:
            return None
        if w in {"tier", "melayu", "malaysia", "indonesia", "international", "frasa", "contoh"}:
            return None
    if cleaned in template_keywords:
        return None
    if FILTERS_BUNDLE["re_spam"].search(cleaned):
        return None
    if len(set(words) - angle_words) == 0:
        return None
    return cleaned


def generate_ai_discovery_keywords_via_hf(
    prompts_bundle: Dict[str, Any],
    store: ThreadsDiscoveryStore,
    tier_filter: str,
    target_count: int,
    exclude_keywords: Set[str],
    sources_cfg: Dict[str, List[str]],
) -> List[Tuple[str, str, str]]:
    """Menjana kata kunci carian 2-3 patah perkataan melalui F02_hf_qwen35_llm_engine."""
    llm_eng = get_mini_llm_engine()
    if not llm_eng.guard.hf_token:
        console.print("[yellow]⚠️ HF_TOKEN/SSE_HF_TOKEN tiada — guna bank kata kunci templat.[/yellow]")
        return []

    template_keywords: Set[str] = {
        k.strip().lower() for kws in sources_cfg.values() for k in kws
    }
    all_angles = list(cast(List[Dict[str, str]], prompts_bundle["angles"]))
    random.shuffle(all_angles)
    pool = [a for a in all_angles if tier_filter == "auto" or a["tier"] == tier_filter] or all_angles

    reuse_unlocked = store.is_keyword_reuse_unlocked()
    cooldown_kws = store.get_active_cooldown_keywords(KEYWORD_REUSE_HOURS)
    sys_prompt = str(prompts_bundle["keyword_system"])

    accepted: List[Tuple[str, str, str]] = []
    max_calls = max(5, (target_count // 3) + 2)
    t_kw_batch = time.perf_counter()
    log_t22(f"[cyan]🧠 Memulakan penjanaan kata kunci AI HF (sasaran={target_count}, maks_panggilan={max_calls})...[/cyan]")

    for idx in range(max_calls):
        if len(accepted) >= target_count:
            break
        t_call = time.perf_counter()
        ang = pool[idx % len(pool)]
        audience_desc = _TIER_AUDIENCE_HINTS.get(ang["tier"], _TIER_AUDIENCE_HINTS["TIER_1_MELAYU"])
        angle_words = set(re.findall(r"[a-z]{3,}", ang["angle"].lower()))
        avoid_sample = list(dict.fromkeys(list(exclude_keywords)[-8:] + random.sample(list(template_keywords), min(5, len(template_keywords)))))
        usr_prompt = (
            f"SASARAN AUDIENS: {audience_desc}\n"
            f"INSPIRASI SUASANA: {ang['angle']}\n"
            f"ELAKKAN: {', '.join(avoid_sample) if avoid_sample else 'tiada'}\n"
            'Jana 4 frasa carian Threads baharu (TEPAT 2-3 perkataan berjarak) dalam objek JSON {"keywords": [...]}:'
        )
        res = llm_eng.generate_json_strict(
            user_prompt=usr_prompt,
            system_prompt=sys_prompt,
            mood_code="M5_SEMBANG_KOMUNITI",
            n_ctx=8192,
            max_tokens=2002,
            enable_thinking=False,
            max_json_retries=2,
            task_tag=f"T22_KW_{idx + 1}",
        )
        call_sec = time.perf_counter() - t_call
        if not res.get("ok"):
            log_t22(f"  [yellow]⚠️ Panggilan AI #{idx + 1:02d} [{ang['id']}] gagal[/yellow]", elapsed_sec=call_sec)
            continue
        raw_data = res.get("data")
        kw_candidates: List[Any] = []
        if isinstance(raw_data, list):
            kw_candidates = raw_data
        elif isinstance(raw_data, dict):
            kw_candidates = list(raw_data.get("keywords") or raw_data.get("frasa") or raw_data.get("items") or [])
        if not kw_candidates:
            log_t22(f"  [dim]ℹ️ Panggilan AI #{idx + 1:02d} [{ang['id']}] kosong[/dim]", elapsed_sec=call_sec)
            continue

        added_now: List[str] = []
        for raw_item in kw_candidates:
            if len(accepted) >= target_count:
                break
            kw_str = raw_item if isinstance(raw_item, str) else str(raw_item.get("k") or raw_item.get("keyword") or "")
            valid_kw = _is_valid_spaced_keyword(kw_str, template_keywords, angle_words)
            if not valid_kw or valid_kw in exclude_keywords:
                continue
            if not reuse_unlocked and valid_kw in cooldown_kws:
                continue
            exclude_keywords.add(valid_kw)
            accepted.append((valid_kw, ang["tier"], "AI_HF_QWEN"))
            added_now.append(valid_kw)

        if added_now:
            log_t22(
                f"  [cyan]🔑 Kata Kunci AI HF #{idx + 1:02d} [{ang['id']}]:[/cyan] "
                f"[bold white]{', '.join(added_now)}[/bold white]",
                elapsed_sec=call_sec,
            )

    log_t22(
        f"[green]✅ Selesai penjanaan {len(accepted)}/{target_count} kata kunci AI HF[/green]",
        elapsed_sec=time.perf_counter() - t_kw_batch,
    )
    return accepted


def audit_candidate_context_with_hf_llm(
    username: str,
    text_snippet: str,
    tier_guess: str,
) -> Tuple[bool, str]:
    """Menggunakan F02 LLM untuk memastikan calon ialah manusia komuniti (bukan iklan/judi/bot)."""
    llm_eng = get_mini_llm_engine()
    if not llm_eng.guard.hf_token:
        return True, "LLM_SKIPPED_NO_TOKEN"

    sys_p = (
        "You are a strict social media community safety and relevance auditor for a Malaysian retro gaming & daily life account. "
        "Respond ONLY with valid JSON: {\"approve\": bool, \"reason\": \"short reason\"}."
    )
    usr_p = (
        f"Username: @{username}\n"
        f"Detected Tier: {tier_guess}\n"
        f"Post/Profile Text: {text_snippet[:420]}\n"
        "Reject if this is online gambling/slot spam, adult/NSFW bait, crypto/forex scam, pure bot/affiliate spam, "
        "or completely unrelated foreign spam. Approve if it looks like a genuine person or hobbyist."
    )
    res = llm_eng.generate_json_strict(
        user_prompt=usr_p,
        system_prompt=sys_p,
        mood_code="M2_ANALISIS_TEPAT",
        n_ctx=8192,
        max_tokens=2002,
        enable_thinking=False,
        max_json_retries=1,
        task_tag="T22_AUDIT_CAND",
    )
    if not res.get("ok") or not isinstance(res.get("data"), dict):
        return True, "LLM_FALLBACK_PASS"
    approved = bool(res["data"].get("approve", True))
    reason = str(res["data"].get("reason") or "OK")
    return approved, reason


def audit_post_image_with_hf_vlm(image_url: str, post_text: str) -> Tuple[bool, str]:
    """Memuat turun imej pos Threads dan mengaudit melalui F03 VLM (384px) sebelum Like."""
    vlm_aud = get_mini_vlm_auditor()
    if not vlm_aud.guard.hf_token or not image_url.startswith("http"):
        return True, "VLM_SKIPPED"

    try:
        req = urllib.request.Request(
            image_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=18) as resp:
            img_bytes = resp.read()
        if len(img_bytes) < 4096:
            return False, "IMAGE_TOO_SMALL"
    except Exception as exc:
        return True, f"IMG_FETCH_SKIP:{exc}"

    sys_p = (
        "You are a visual safety and community relevance inspector. "
        "Respond ONLY with valid JSON: {\"safe_to_like\": bool, \"summary\": \"short 15-word description\"}."
    )
    usr_p = (
        f"Caption context: {post_text[:200]}\n"
        "Inspect this image. Set safe_to_like=false if it contains gambling/slot banners, adult/NSFW content, "
        "gore/violence, or spam QR scams. Otherwise set safe_to_like=true."
    )
    res = vlm_aud.analyze_single_image(
        image_source=img_bytes,
        image_max_dim=384,
        custom_prompt=usr_p,
        custom_system_prompt=sys_p,
        temperature=0.15,
        max_tokens=2500,
    )
    if not res.get("ok"):
        return True, "VLM_FALLBACK_PASS"

    raw_txt = str(res.get("text") or "")
    m = re.search(r"\{[\s\S]*\}", raw_txt)
    if m:
        try:
            obj = json.loads(m.group(0))
            return bool(obj.get("safe_to_like", True)), str(obj.get("summary") or "VLM_OK")
        except Exception:
            pass
    return True, raw_txt[:120]


# [PENANDA FUNGSI: T22_05_PENGURUSAN_SESI_KEKAL_CAMOUFOX_REDIS]
def _get_camoufox_cls() -> Any:
    for mod_name, attr_name in (("camoucat.sync_api", "Camoucat"), ("camoufox.sync_api", "Camoufox")):
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, attr_name, None)
            if cls is not None:
                return cls
        except Exception:
            continue
    raise RuntimeError("Pakej camoufox / camoucat tidak ditemui dalam venv.")


def _launch_camoufox_stealth(*, headless: bool) -> Any:
    """Membuka Camoufox Stealth tulen (Windows fingerprint + en-US tetap + geoip + humanize)."""
    CamoufoxCls = _get_camoufox_cls()
    full_kw: Dict[str, Any] = {
        "headless": headless,
        "os": "windows",
        "geoip": True,
        "locale": FORCED_BROWSER_LOCALE,
        "humanize": True,
        "block_webrtc": True,
        "i_know_what_im_doing": True,
        "window": (1366, 768),
    }
    try:
        return CamoufoxCls(**full_kw)
    except TypeError:
        safe_kw = {
            k: v for k, v in full_kw.items()
            if k in ("headless", "os", "geoip", "locale", "humanize", "i_know_what_im_doing")
        }
        return CamoufoxCls(**safe_kw)


def _export_complete_browser_state(context: Any, active_page: Any) -> Dict[str, Any]:
    """Mengeksport cookies + localStorage + IndexedDB + sessionStorage + profil perkakasan pelayar."""
    try:
        state_dict: Dict[str, Any] = context.storage_state(indexed_db=True)
    except TypeError:
        state_dict = context.storage_state()

    session_storage_dump: Dict[str, Dict[str, str]] = {}
    for p in list(context.pages):
        try:
            origin_and_ss = p.evaluate(
                """() => {
                    const out = {};
                    for (let i = 0; i < window.sessionStorage.length; i++) {
                        const k = window.sessionStorage.key(i);
                        if (k) out[k] = window.sessionStorage.getItem(k) || '';
                    }
                    return { origin: window.location.origin || '', items: out };
                }"""
            )
            if isinstance(origin_and_ss, dict):
                orig = str(origin_and_ss.get("origin") or "")
                items = origin_and_ss.get("items")
                if orig.startswith("http") and isinstance(items, dict) and items:
                    session_storage_dump[orig] = {str(k): str(v) for k, v in items.items()}
        except Exception:
            continue

    browser_profile: Dict[str, Any] = {
        "user_agent": "",
        "platform": "Win32",
        "language": FORCED_BROWSER_LOCALE,
        "languages": ["en-US", "en"],
        "timezone": "",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "webgl_vendor": "",
        "webgl_renderer": "",
        "viewport": {"width": 1366, "height": 768},
        "screen": {"width": 1366, "height": 768},
        "device_pixel_ratio": 1,
    }
    try:
        meta = active_page.evaluate(
            """() => {
                let glVendor = '';
                let glRenderer = '';
                try {
                    const c = document.createElement('canvas');
                    const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
                    if (gl) {
                        const dbg = gl.getExtension('WEBGL_debug_renderer_info');
                        if (dbg) {
                            glVendor = gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) || '';
                            glRenderer = gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '';
                        }
                    }
                } catch (e) {}
                return {
                    user_agent: navigator.userAgent || '',
                    platform: navigator.platform || 'Win32',
                    language: navigator.language || 'en-US',
                    languages: Array.from(navigator.languages || ['en-US', 'en']),
                    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || '',
                    hardware_concurrency: navigator.hardwareConcurrency || 8,
                    device_memory: navigator.deviceMemory || 8,
                    webgl_vendor: glVendor,
                    webgl_renderer: glRenderer,
                    viewport: { width: window.innerWidth || 1366, height: window.innerHeight || 768 },
                    screen: { width: screen.width || 1366, height: screen.height || 768 },
                    device_pixel_ratio: window.devicePixelRatio || 1
                };
            }"""
        )
        if isinstance(meta, dict):
            browser_profile.update(meta)
    except Exception:
        pass

    state_dict["captured_at_utc"] = datetime.now(timezone.utc).isoformat()
    state_dict["site"] = THREADS_BASE_URL
    state_dict["forced_locale"] = FORCED_BROWSER_LOCALE
    state_dict["user_agent"] = browser_profile["user_agent"]
    state_dict["browser_profile"] = browser_profile
    state_dict["session_storage"] = session_storage_dump
    return state_dict


def _inject_saved_session_storage(context: Any, state_dict: Dict[str, Any]) -> None:
    """Memulihkan sessionStorage asal mengikut origin sebelum skrip laman Threads berjalan."""
    ss_map = state_dict.get("session_storage")
    if not isinstance(ss_map, dict) or not ss_map:
        return
    try:
        serialized = json.dumps(ss_map, ensure_ascii=False)
        context.add_init_script(
            f"""(() => {{
                try {{
                    const dump = {serialized};
                    const items = dump[window.location.origin];
                    if (items && typeof items === 'object') {{
                        for (const [k, v] of Object.entries(items)) {{
                            window.sessionStorage.setItem(k, String(v));
                        }}
                    }}
                }} catch (e) {{}}
            }})();"""
        )
    except Exception:
        pass


def _human_delay(min_s: float = 1.5, max_s: float = 3.5) -> None:
    time.sleep(random.uniform(min_s, max_s))


def resolve_cloudflare_turnstile(page: Any, max_retries: int = 8) -> None:
    """Pemeriksaan dan klik cabaran Cloudflare Turnstile jika muncul pada pelayar."""
    for _ in range(max_retries):
        try:
            for frame in page.frames:
                if "challenges.cloudflare.com" in frame.url or "turnstile" in frame.url:
                    chk = frame.query_selector("input[type=checkbox], .ctp-checkbox-label, #challenge-stage")
                    if chk:
                        console.print("  [yellow]🛡️ Mengklik cabaran Cloudflare Turnstile...[/yellow]")
                        chk.click()
                        page.wait_for_timeout(3000)
            content = page.content().lower()
            if (
                "just a moment" not in content
                and "attention required" not in content
                and "checking your browser" not in content
            ):
                break
        except Exception:
            pass
        page.wait_for_timeout(2000)


def _human_mouse_drift(page: Any, hops: int = 2) -> None:
    """Menggerakkan kursor secara melengkung berbilang titik seperti pengguna sebenar."""
    try:
        for _ in range(max(1, hops)):
            page.mouse.move(
                random.randint(210, 1080),
                random.randint(160, 620),
                steps=random.randint(8, 18),
            )
            _human_delay(0.25, 0.75)
    except Exception:
        pass


def _human_scroll_pattern(page: Any, down_steps: int = 3) -> None:
    """Menatal ke bawah secara berperingkat dengan selingan undur kecil ke atas."""
    try:
        for idx in range(max(1, down_steps)):
            page.mouse.wheel(0, random.randint(480, 920))
            _human_delay(0.9, 2.0)
            if idx > 0 and random.random() < 0.45:
                _human_mouse_drift(page, hops=1)
                page.mouse.wheel(0, -random.randint(140, 320))
                _human_delay(0.7, 1.5)
    except Exception:
        pass


def save_threads_session_to_redis(state_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Menyimpan kuki + localStorage + IndexedDB + sessionStorage + profil pelayar secara kekal ke Redis."""
    TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_STATE_PATH.write_text(json.dumps(state_dict, indent=2), encoding="utf-8")

    try:
        raw_bytes = json.dumps(state_dict, separators=(",", ":")).encode("utf-8")
        encoded = base64.b64encode(zlib.compress(raw_bytes, level=9)).decode("ascii")
        origins = state_dict.get("origins") or []
        idb_count = sum(len(o.get("indexedDB") or []) for o in origins if isinstance(o, dict))
        ss_origins = len(state_dict.get("session_storage") or {})
        payload = {
            "compressed_b64": encoded,
            "captured_at_utc": state_dict.get("captured_at_utc", ""),
            "cookies_count": len(state_dict.get("cookies") or []),
            "origins_count": len(origins),
            "indexed_db_count": idb_count,
            "session_storage_origins": ss_origins,
            "forced_locale": FORCED_BROWSER_LOCALE,
            "browser_profile": state_dict.get("browser_profile") or {},
            "site": THREADS_BASE_URL,
        }
        ok = ps2art_redis.set_json(REDIS_SESSION_KV_KEY, payload, ttl_seconds=None)
        return {
            "ok": bool(ok),
            "redis_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}",
            "indexed_db_count": idb_count,
            "session_storage_origins": ss_origins,
        }
    except Exception as exc:
        return {"ok": False, "redis_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}", "error": str(exc)}


def load_threads_session_from_redis() -> Optional[Dict[str, Any]]:
    """Memuat turun storage_state lengkap Threads daripada Redis (atau fallback fail lokal)."""
    try:
        data = ps2art_redis.get_json(REDIS_SESSION_KV_KEY)
        if isinstance(data, dict) and data.get("compressed_b64"):
            raw_json = zlib.decompress(base64.b64decode(str(data["compressed_b64"]))).decode("utf-8")
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and parsed.get("cookies"):
                TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
                LOCAL_STATE_PATH.write_text(json.dumps(parsed, indent=2), encoding="utf-8")
                return parsed
    except Exception as exc:
        console.print(f"[yellow]⚠️ Info baca sesi Redis Threads: {exc}[/yellow]")

    if LOCAL_STATE_PATH.exists():
        try:
            parsed_local = json.loads(LOCAL_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(parsed_local, dict) and parsed_local.get("cookies"):
                return parsed_local
        except Exception:
            pass
    return None


def _get_live_href(page: Any) -> str:
    try:
        href = page.evaluate("() => window.location.href")
        if href:
            return str(href)
    except Exception:
        pass
    return str(getattr(page, "url", "") or "")


def _is_threads_logged_in(page: Any, context: Any) -> bool:
    """Mengesan log masuk sah merentasi threads.com / threads.net (kuki sesi akaun sebenar + UI aktif)."""
    try:
        cur = _get_live_href(page).lower()
        if any(x in cur for x in ("/login", "/accounts/login", "/challenge", "/two_factor", "/oauth/")):
            return False
        if "threads.com" not in cur and "threads.net" not in cur:
            return False
        if page.locator('input[type="password"], input[name="username"]').count() > 0:
            return False

        cookies = context.cookies()
        meta_cookies = [
            c for c in cookies
            if any(dom in str(c.get("domain") or "").lower() for dom in ("threads.com", "threads.net", "instagram.com"))
        ]
        cookie_names = {str(c.get("name") or "").lower() for c in meta_cookies}
        # Wajib ada kuki sesi akaun sebenar (ds_user_id / sessionid), bukan kuki pelawat awam
        has_real_account_cookie = bool(cookie_names & {"sessionid", "ds_user_id"})

        ui_check = page.evaluate(
            """() => {
                const hasNavLinks = !!document.querySelector('a[href^="/@"], a[href*="/activity"], a[href*="/search"]');
                const hasCreateBtn = !!document.querySelector('svg[aria-label="Create"], [aria-label*="Create" i]');
                const txt = (document.body.innerText || '').toLowerCase();
                const isGuestWall = txt.includes('log in with instagram') || txt.includes('continue with instagram') || txt.includes('say more with threads');
                return { hasNavLinks, hasCreateBtn, isGuestWall };
            }"""
        )
        not_guest = not bool(ui_check.get("isGuestWall"))
        positive_ui = bool(ui_check.get("hasCreateBtn") or ui_check.get("hasNavLinks"))
        return bool(has_real_account_cookie and not_guest and positive_ui)
    except Exception:
        return False


def capture_threads_session_interactive(min_wait_sec: int = 16, max_wait_sec: int = 300) -> Dict[str, Any]:
    """
    Membuka Camoufox Stealth tulen (os='windows', geoip=True, locale='en-US', humanize=True)
    untuk log masuk manual Threads, melakukan warm-up sesi, dan mengeksport data pelayar lengkap
    (cookies + localStorage + IndexedDB + sessionStorage + profil perkakasan) ke Redis kekal.
    """
    t_cap_start = time.perf_counter()
    log_t22(
        "[cyan]🦊 Membuka Camoufox Stealth (Windows Fingerprint | locale=en-US | humanize=True | Full Browser State)...[/cyan]"
    )

    with _launch_camoufox_stealth(headless=False) as browser:
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale=FORCED_BROWSER_LOCALE,
        )
        page = context.new_page()
        try:
            page.goto(f"{THREADS_BASE_URL}/login", wait_until="domcontentloaded", timeout=45000)
            resolve_cloudflare_turnstile(page)
            _human_mouse_drift(page, hops=2)
            log_t22(
                "[yellow]🔐 Sila log masuk ke akaun Threads anda di tetingkap pelayar (bahasa en-US). "
                "Skrip akan mengesan kuki sesi akaun sebenar dan menyimpan secara automatik...[/yellow]"
            )

            ticks = max(1, max_wait_sec // 2)
            for tick in range(1, ticks + 1):
                time.sleep(2)
                elapsed_s = tick * 2
                if elapsed_s < min_wait_sec:
                    continue

                active_page = None
                for p in list(context.pages):
                    if _is_threads_logged_in(p, context):
                        active_page = p
                        break

                if active_page is not None:
                    log_t22("[bold green]✅ Log masuk Threads disahkan! Menjalankan warm-up sesi & mengumpulkan data pelayar...[/bold green]")
                    try:
                        active_page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=35000)
                        _human_delay(2.5, 4.0)
                        _human_scroll_pattern(active_page, down_steps=2)
                        prof_link = active_page.locator('a[href^="/@"]').first
                        if prof_link.count() > 0:
                            prof_link.click()
                            _human_delay(2.5, 4.0)
                    except Exception:
                        pass

                    state_dict = _export_complete_browser_state(context, active_page)
                    save_res = save_threads_session_to_redis(state_dict)
                    cookies_cnt = len(state_dict.get("cookies") or [])
                    origins_cnt = len(state_dict.get("origins") or [])
                    idb_cnt = int(save_res.get("indexed_db_count") or 0)
                    ss_cnt = int(save_res.get("session_storage_origins") or 0)
                    log_t22(
                        f"[bold green]💾 DATA PELAYAR LENGKAP DISIMPAN KEKAL:[/bold green] "
                        f"{cookies_cnt} kuki | {origins_cnt} origin | {idb_cnt} IndexedDB | "
                        f"{ss_cnt} sessionStorage | locale={FORCED_BROWSER_LOCALE}",
                        elapsed_sec=time.perf_counter() - t_cap_start,
                    )
                    time.sleep(2)
                    return {
                        "ok": save_res["ok"],
                        "cookies_count": cookies_cnt,
                        "origins_count": origins_cnt,
                        "indexed_db_count": idb_cnt,
                        "session_storage_origins": ss_cnt,
                        "forced_locale": FORCED_BROWSER_LOCALE,
                        "browser_profile": state_dict.get("browser_profile", {}),
                        "redis_key": save_res["redis_key"],
                        "local_state_path": str(LOCAL_STATE_PATH),
                        "error": save_res.get("error"),
                    }

                if tick % 4 == 0:
                    cur_now = _get_live_href(context.pages[-1]) if context.pages else _get_live_href(page)
                    log_t22(f"  [dim][Pantau {elapsed_s}s] Menunggu log masuk selesai... URL semasa: {cur_now[:75]}[/dim]")

            return {"ok": False, "error": f"Log masuk Threads tidak dikesan dalam {max_wait_sec}s."}
        finally:
            try:
                for p in list(context.pages):
                    p.close()
                context.close()
            except Exception:
                pass


# [PENANDA FUNGSI: T22_06_ENJIN_SCRAPE_DAN_INTERAKSI_THREADS_CAMOUFOX]
class ThreadsCamoufoxClient:
    """Klien automasi pelayar Stealth untuk carian, Like dan Follow di Threads."""

    def __init__(self, state_dict: Dict[str, Any], headless: bool = True, action_delay: float = DEFAULT_ACTION_DELAY) -> None:
        self.state_dict = state_dict
        self.headless = headless
        self.action_delay = max(2.0, float(action_delay))
        self.ua_saved = str(state_dict.get("user_agent") or "")
        self.empty_pages_total: int = 0
        self.empty_pages_streak: int = 0
        self.stopped_early_by_block: bool = False

    def _save_diagnostic_snapshot(self, page: Any, tag: str) -> None:
        try:
            TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(tz=MYT).strftime("%Y%m%d_%H%M%S")
            png_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.png"
            html_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.html"
            page.screenshot(path=str(png_p), full_page=False)
            html_p.write_text(page.content()[:250000], encoding="utf-8")
            console.print(f"  [yellow]📸 Snapshot diagnostik disimpan: {png_p.name} & {html_p.name}[/yellow]")
        except Exception as exc:
            console.print(f"  [dim]Gagal simpan snapshot diagnostik: {exc}[/dim]")

    def _extract_visible_posts_from_page(self, page: Any, keyword: str, default_tier: str) -> List[Dict[str, Any]]:
        """Mengekstrak senarai hantaran, penulis dan pautan gambar daripada halaman Threads."""
        raw_cards: List[Dict[str, Any]] = page.evaluate(
            """() => {
                const out = [];
                const seenKeys = new Set();
                const postLinks = Array.from(document.querySelectorAll('a[href*="/post/"]'));
                for (const pLink of postLinks) {
                    const href = pLink.getAttribute('href') || '';
                    const m = href.match(/^\\/@([^/]+)\\/post\\/([^/?#]+)/);
                    if (!m) continue;
                    const username = m[1].toLowerCase();
                    const postCode = m[2];
                    const postKey = `${username}:${postCode}`;
                    if (seenKeys.has(postKey)) continue;

                    let card = pLink.closest('article') || pLink.parentElement;
                    for (let i = 0; i < 6 && card; i++) {
                        if ((card.innerText || '').length > 40 && card.querySelector('a[href^="/@"]')) {
                            break;
                        }
                        card = card.parentElement;
                    }
                    if (!card) continue;

                    const rawText = (card.innerText || '').trim();
                    const imgs = Array.from(card.querySelectorAll('img'))
                        .map(im => im.currentSrc || im.getAttribute('src') || '')
                        .filter(src => src.startsWith('http') && !src.includes('s150x150') && !src.includes('profile'));

                    seenKeys.add(postKey);
                    out.push({
                        post_key: postKey,
                        username: username,
                        post_code: postCode,
                        post_url: href.startsWith('http') ? href : `https://www.threads.com${href}`,
                        raw_text: rawText.slice(0, 700),
                        image_url: imgs.length > 0 ? imgs[0] : ''
                    });
                }
                return out;
            }"""
        )

        parsed: List[Dict[str, Any]] = []
        for item in raw_cards:
            uname = str(item.get("username") or "").strip().lower()
            raw_txt = re.sub(r"\s+", " ", str(item.get("raw_text") or "")).strip()
            if not uname or len(raw_txt) < 12:
                continue
            tier = classify_threads_tier(text_blob=raw_txt, username=uname, default_tier=default_tier)
            if tier is None:
                continue
            parsed.append(
                {
                    "post_key": str(item.get("post_key") or f"{uname}:unknown"),
                    "username": uname,
                    "profile_url": f"{THREADS_BASE_URL}/@{uname}",
                    "post_url": str(item.get("post_url") or ""),
                    "text": raw_txt,
                    "image_url": str(item.get("image_url") or ""),
                    "tier": tier,
                    "matched_keyword": keyword,
                    "sha256": compute_post_sha256(uname, raw_txt),
                }
            )
        return parsed

    def _try_like_post_on_page(self, page: Any, post_url: str) -> bool:
        """Membuka pautan hantaran dan menekan butang Like secara semula jadi."""
        if not post_url:
            return False
        try:
            page.goto(post_url, wait_until="domcontentloaded", timeout=35000)
            resolve_cloudflare_turnstile(page, max_retries=4)
            _human_delay(1.8, 3.4)
            _human_mouse_drift(page, hops=2)
            page.mouse.wheel(0, random.randint(120, 280))
            _human_delay(0.6, 1.3)

            liked_clicked: bool = page.evaluate(
                """() => {
                    const unlikeBtn = document.querySelector('[aria-label="Unlike"], svg[aria-label="Unlike"]');
                    if (unlikeBtn) return false;
                    const likeSvg = document.querySelector('svg[aria-label="Like"], svg[aria-label="Suka"]');
                    if (likeSvg) {
                        const btn = likeSvg.closest('[role="button"], button') || likeSvg.parentElement;
                        if (btn) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            if liked_clicked:
                _human_delay(1.2, 2.4)
            return bool(liked_clicked)
        except Exception:
            return False

    def _try_follow_user_on_page(self, page: Any, username: str) -> str:
        """Membuka profil @username dan menekan butang Follow jika belum diikuti."""
        uname = username.strip().lstrip("@").lower()
        if not uname:
            return "INVALID"
        try:
            page.goto(f"{THREADS_BASE_URL}/@{uname}", wait_until="domcontentloaded", timeout=35000)
            resolve_cloudflare_turnstile(page, max_retries=4)
            _human_delay(2.0, 3.6)
            _human_mouse_drift(page, hops=2)
            page.mouse.wheel(0, random.randint(180, 380))
            _human_delay(0.8, 1.6)

            status: str = page.evaluate(
                """() => {
                    const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
                    for (const b of buttons) {
                        const txt = (b.innerText || '').trim().toLowerCase();
                        if (txt === 'following' || txt === 'requested' || txt === 'mengikuti' || txt === 'diminta') {
                            return 'ALREADY_FOLLOWING';
                        }
                    }
                    for (const b of buttons) {
                        const txt = (b.innerText || '').trim().toLowerCase();
                        if (txt === 'follow' || txt === 'follow back' || txt === 'ikuti') {
                            b.click();
                            return 'FOLLOWED';
                        }
                    }
                    return 'NOT_FOUND';
                }"""
            )
            if status == "FOLLOWED":
                _human_delay(1.5, 2.8)
            return status
        except Exception:
            return "ERROR"

    def run_discovery_and_engage(
        self,
        *,
        keyword_plan: List[Tuple[str, str, str]],
        store: ThreadsDiscoveryStore,
        now_epoch: int,
        do_engage: bool,
        target_follows: int,
        target_likes: int,
        use_llm_filter: bool,
        use_vlm_filter: bool,
    ) -> Dict[str, Any]:
        already_followed = store.get_followed_usernames()
        liked_keys, liked_hashes = store.get_liked_keys_and_hashes()

        candidate_map: Dict[str, Dict[str, Any]] = {}
        fresh_posts: List[Dict[str, Any]] = []
        seen_post_keys: Set[str] = set()

        liked_done = 0
        followed_done = 0
        followed_from_likes = 0
        followed_from_pool = 0
        vlm_audited_count = 0
        llm_rejected_count = 0
        keywords_checked = 0

        like_follow_quota = int(round(target_follows * LIKE_TO_FOLLOW_SHARE)) if do_engage else 0

        raw_prof = self.state_dict.get("browser_profile")
        saved_prof: Dict[str, Any] = cast(Dict[str, Any], raw_prof) if isinstance(raw_prof, dict) else {}
        raw_vp = saved_prof.get("viewport")
        vp: Any = cast(Dict[str, int], raw_vp) if isinstance(raw_vp, dict) else {"width": 1366, "height": 768}

        with _launch_camoufox_stealth(headless=self.headless) as browser:
            context = browser.new_context(
                viewport=vp,
                locale=FORCED_BROWSER_LOCALE,
                storage_state=self.state_dict,
            )
            _inject_saved_session_storage(context, self.state_dict)
            page = context.new_page()
            page.set_default_timeout(40000)

            try:
                # 1. Sahkan sesi aktif terlebih dahulu (beri masa React SPA Threads hydrate)
                t_step1 = time.perf_counter()
                log_t22("[cyan]🌐 Langkah 1: Membuka Threads & mengesahkan sesi aktif...[/cyan]")
                page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=45000)
                resolve_cloudflare_turnstile(page, max_retries=6)
                try:
                    page.wait_for_selector(
                        'a[href^="/@"], a[href*="/search"], a[href*="/post/"], input[type="password"]',
                        timeout=12000,
                    )
                except Exception:
                    pass
                _human_delay(2.5, 4.0)
                _human_mouse_drift(page, hops=2)
                if not _is_threads_logged_in(page, context):
                    self._save_diagnostic_snapshot(page, "session_expired")
                    return {
                        "ok": False,
                        "error": "Sesi Threads tamat tempoh atau memerlukan log masuk semula (--capture-session).",
                    }

                log_t22("[green]✅ Sesi Threads disahkan aktif & terhidrat[/green]", elapsed_sec=time.perf_counter() - t_step1)

                # 2. Imbas kata kunci carian Threads
                t_step2 = time.perf_counter()
                log_t22(f"[cyan]🔍 Langkah 2: Memulakan imbasan {len(keyword_plan)} kata kunci carian Threads...[/cyan]")
                for kw_idx, (kw, default_tier, src_tag) in enumerate(keyword_plan, start=1):
                    t_kw_step = time.perf_counter()
                    keywords_checked += 1
                    if kw_idx > 1:
                        _human_mouse_drift(page, hops=2)
                        _human_delay(3.0, 6.2)

                    search_url = f"{THREADS_BASE_URL}/search?q={quote(kw)}&serp_type=default"
                    log_t22(f"[cyan]🔎 [{kw_idx}/{len(keyword_plan)}] Carian Threads: '{kw}' ({TIER_LABELS.get(default_tier, default_tier)})[/cyan]")
                    page.goto(search_url, wait_until="domcontentloaded", timeout=40000)
                    resolve_cloudflare_turnstile(page, max_retries=4)
                    _human_delay(2.6, 4.4)
                    _human_scroll_pattern(page, down_steps=random.randint(2, 4))

                    posts_found = self._extract_visible_posts_from_page(page, keyword=kw, default_tier=default_tier)
                    store.record_keyword_usage(
                        keyword=kw,
                        tier=default_tier,
                        source=src_tag,
                        hits_found=len(posts_found),
                        now_epoch=now_epoch,
                    )

                    if len(posts_found) == 0:
                        self.empty_pages_total += 1
                        self.empty_pages_streak += 1
                        if self.empty_pages_total == 1:
                            self._save_diagnostic_snapshot(page, "empty_search")
                        log_t22(
                            f"  [yellow]⚠️ 0 calon untuk '{kw}' (berturut={self.empty_pages_streak}/3)[/yellow]",
                            elapsed_sec=time.perf_counter() - t_kw_step,
                        )
                        if self.empty_pages_streak >= 3:
                            self.stopped_early_by_block = True
                            log_t22(
                                "[bold red]🛑 BERHENTI AWAL: 3 kata kunci berturut-turut pulang 0 hasil — "
                                "mengekalkan kuki bersih Redis.[/bold red]"
                            )
                            break
                        continue
                    else:
                        self.empty_pages_streak = 0
                        log_t22(
                            f"  [green]📄 Ditemui {len(posts_found)} pos layak untuk '{kw}'[/green]",
                            elapsed_sec=time.perf_counter() - t_kw_step,
                        )

                    for p in posts_found:
                        uname = p["username"]
                        if uname not in already_followed:
                            cand = candidate_map.setdefault(
                                uname,
                                {
                                    "username": uname,
                                    "profile_url": p["profile_url"],
                                    "tier": p["tier"],
                                    "sample_post": p["text"][:220],
                                    "post_url": p["post_url"],
                                    "matched_keywords": [],
                                    "score": 50,
                                },
                            )
                            if TIER_ORDER.index(p["tier"]) < TIER_ORDER.index(cand["tier"]):
                                cand["tier"] = p["tier"]
                            if kw not in cand["matched_keywords"]:
                                cand["matched_keywords"].append(kw)
                                cand["score"] += 15

                        if p["post_key"] not in seen_post_keys and p["post_key"] not in liked_keys and p["sha256"] not in liked_hashes:
                            seen_post_keys.add(p["post_key"])
                            fresh_posts.append(p)

                    if len(fresh_posts) >= max(45, target_likes * 2) and len(candidate_map) >= max(45, target_follows * 2):
                        break

                # Susun calon & hantaran mengikut keutamaan Tier 1 -> 4
                ranked_candidates = sorted(
                    candidate_map.values(),
                    key=lambda x: (TIER_ORDER.index(str(x["tier"])), -int(x["score"])),
                )[:MAX_QUALIFIED_CANDIDATES]

                fresh_posts.sort(
                    key=lambda x: (
                        TIER_ORDER.index(str(x["tier"])),
                        0 if x["username"] not in already_followed else 1,
                    )
                )

                # Papar jadual pratonton calon
                tbl = Table(
                    title=f"Pratonton Kolam Calon Threads ({len(ranked_candidates)} Layak | Pos Segar: {len(fresh_posts)})",
                    box=box.ROUNDED,
                    header_style="bold green",
                )
                tbl.add_column("#", style="dim", width=3)
                tbl.add_column("Akaun Threads", style="bold cyan")
                tbl.add_column("Peringkat Keutamaan", style="yellow")
                tbl.add_column("Kata Kunci", style="white")
                tbl.add_column("Skor", justify="right", style="bold yellow")

                for idx, c in enumerate(ranked_candidates[:20], 1):
                    tbl.add_row(
                        str(idx),
                        f"@{c['username']}",
                        TIER_LABELS.get(c["tier"], c["tier"]),
                        ", ".join(c["matched_keywords"][:2]),
                        str(c["score"]),
                    )
                console.print(tbl)

                log_t22(
                    f"[green]✅ Selesai Langkah 2 Imbasan ({len(ranked_candidates)} calon | {len(fresh_posts)} pos segar)[/green]",
                    elapsed_sec=time.perf_counter() - t_step2,
                )

                # 3. Fasa Tindakan Organik (Jika --engage aktif)
                if do_engage and not self.stopped_early_by_block:
                    t_fasa1 = time.perf_counter()
                    checked_users: Set[str] = set()
                    liked_authors_session: Set[str] = set()

                    log_t22(
                        f"[bold cyan]❤️ FASA 1: Melaksanakan sehingga {target_likes} Like & "
                        f"{like_follow_quota} Follow via Like...[/bold cyan]"
                    )
                    for p in fresh_posts:
                        if liked_done >= target_likes and followed_from_likes >= like_follow_quota:
                            break
                        uname = p["username"]
                        if uname in liked_authors_session:
                            continue

                        # Penapis Konteks LLM (F02)
                        if use_llm_filter:
                            ok_llm, reason_llm = audit_candidate_context_with_hf_llm(uname, p["text"], p["tier"])
                            if not ok_llm:
                                llm_rejected_count += 1
                                console.print(f"  [dim]🛡️ LLM tolak @{uname}: {reason_llm}[/dim]")
                                continue

                        # Audit Visual VLM (F03) jika pos ada gambar
                        vlm_note = ""
                        if p.get("image_url") and use_vlm_filter:
                            vlm_audited_count += 1
                            ok_vlm, vlm_note = audit_post_image_with_hf_vlm(p["image_url"], p["text"])
                            if not ok_vlm:
                                console.print(f"  [yellow]🖼️ VLM tolak gambar @{uname}: {vlm_note}[/yellow]")
                                continue

                        if liked_done < target_likes and p["post_key"] not in liked_keys and p["sha256"] not in liked_hashes:
                            t_act_like = time.perf_counter()
                            if self._try_like_post_on_page(page, p["post_url"]):
                                liked_keys.add(p["post_key"])
                                liked_hashes.add(p["sha256"])
                                liked_authors_session.add(uname)
                                liked_done += 1
                                store.save_liked_post(
                                    post_key=p["post_key"],
                                    post_sha256=p["sha256"],
                                    author_username=uname,
                                    tier=p["tier"],
                                    liked_at_iso=datetime.now(tz=MYT).isoformat(),
                                    post_url=p["post_url"],
                                    post_text=p["text"],
                                    has_media=1 if p.get("image_url") else 0,
                                    vlm_note=vlm_note,
                                )
                                log_t22(
                                    f"  [magenta]❤️ [{liked_done}/{target_likes}] Like @{uname} "
                                    f"({TIER_LABELS[p['tier']]}):[/magenta] [dim]{p['text'][:60]}...[/dim]",
                                    elapsed_sec=time.perf_counter() - t_act_like,
                                )

                        if (
                            followed_from_likes < like_follow_quota
                            and followed_done < target_follows
                            and uname not in already_followed
                            and uname not in checked_users
                        ):
                            t_act_fol = time.perf_counter()
                            checked_users.add(uname)
                            f_res = self._try_follow_user_on_page(page, uname)
                            if f_res == "FOLLOWED":
                                already_followed.add(uname)
                                followed_from_likes += 1
                                followed_done += 1
                                store.save_followed_account(
                                    username=uname,
                                    profile_url=p["profile_url"],
                                    tier=p["tier"],
                                    followed_at_iso=datetime.now(tz=MYT).isoformat(),
                                )
                                log_t22(
                                    f"     [green]✅ [Follow via Like {followed_from_likes}/{like_follow_quota} | "
                                    f"Jumlah {followed_done}/{target_follows}] Follow @{uname}[/green]",
                                    elapsed_sec=time.perf_counter() - t_act_fol,
                                )
                            elif f_res == "ALREADY_FOLLOWING":
                                already_followed.add(uname)

                        actions_so_far = liked_done + followed_done
                        if actions_so_far > 0 and actions_so_far % 4 == 0:
                            rest_s = random.uniform(8.5, 15.0)
                            console.print(f"  [dim]☕ Rehat ritme manusia {rest_s:.1f}s selepas {actions_so_far} tindakan...[/dim]")
                            _human_mouse_drift(page, hops=1)
                            time.sleep(rest_s)
                        else:
                            time.sleep(max(2.5, self.action_delay + random.uniform(-0.8, 1.5)))

                    log_t22(
                        f"[green]✅ Selesai FASA 1 (Like={liked_done}/{target_likes} | Follow via Like={followed_from_likes})[/green]",
                        elapsed_sec=time.perf_counter() - t_fasa1,
                    )

                    # FASA 2: Lengkapkan baki Follow daripada Kolam Calon Layak
                    if followed_done < target_follows and ranked_candidates:
                        t_fasa2 = time.perf_counter()
                        log_t22(
                            f"[bold cyan]🤝 FASA 2: Melengkapkan baki {target_follows - followed_done} Follow "
                            f"daripada Kolam Calon Layak...[/bold cyan]"
                        )
                        for cand in ranked_candidates:
                            if followed_done >= target_follows:
                                break
                            uname = cand["username"]
                            if uname in already_followed or uname in checked_users:
                                continue
                            checked_users.add(uname)

                            if use_llm_filter:
                                ok_llm, reason_llm = audit_candidate_context_with_hf_llm(
                                    uname, cand["sample_post"], cand["tier"]
                                )
                                if not ok_llm:
                                    llm_rejected_count += 1
                                    continue

                            t_act_pool = time.perf_counter()
                            f_res = self._try_follow_user_on_page(page, uname)
                            if f_res == "FOLLOWED":
                                already_followed.add(uname)
                                followed_from_pool += 1
                                followed_done += 1
                                store.save_followed_account(
                                    username=uname,
                                    profile_url=cand["profile_url"],
                                    tier=cand["tier"],
                                    followed_at_iso=datetime.now(tz=MYT).isoformat(),
                                )
                                log_t22(
                                    f"  [green]✅ [Follow Kolam {followed_from_pool} | "
                                    f"Jumlah {followed_done}/{target_follows}] Follow @{uname} ({TIER_LABELS[cand['tier']]})[/green]",
                                    elapsed_sec=time.perf_counter() - t_act_pool,
                                )
                            elif f_res == "ALREADY_FOLLOWING":
                                already_followed.add(uname)

                            time.sleep(max(2.8, self.action_delay + random.uniform(-0.8, 1.8)))

                        log_t22(
                            f"[green]✅ Selesai FASA 2 (Follow Kolam={followed_from_pool} | Jumlah Follow={followed_done}/{target_follows})[/green]",
                            elapsed_sec=time.perf_counter() - t_fasa2,
                        )

                # 4. Kemas kini sesi & data pelayar lengkap ke Redis HANYA jika 0 halaman kosong/sekatan
                if self.empty_pages_total == 0 and not self.stopped_early_by_block and keywords_checked > 0:
                    refreshed = _export_complete_browser_state(context, page)
                    save_threads_session_to_redis(refreshed)
                    console.print("[dim]🔄 Kuki & data pelayar lengkap Threads Redis dikemas kini (sesi sihat, 0 sekatan).[/dim]")
                else:
                    console.print(
                        f"[yellow]🛡️ Langkau kemas kini kuki Redis (halaman kosong={self.empty_pages_total}) — "
                        f"kuki bersih lama dikekalkan.[/yellow]"
                    )

                return {
                    "ok": True,
                    "candidates_qualified": len(ranked_candidates),
                    "fresh_posts_found": len(fresh_posts),
                    "followed_new_count": followed_done,
                    "followed_from_likes_count": followed_from_likes,
                    "followed_from_pool_count": followed_from_pool,
                    "liked_new_count": liked_done,
                    "vlm_audited_count": vlm_audited_count,
                    "llm_rejected_count": llm_rejected_count,
                    "empty_pages_total": self.empty_pages_total,
                    "stopped_early_by_block": self.stopped_early_by_block,
                }
            finally:
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass


# [PENANDA FUNGSI: T22_07_ORKESTRATOR_CLI_DAN_DRY_RUN]
def _build_keyword_plan(
    store: ThreadsDiscoveryStore,
    prompts_bundle: Dict[str, Any],
    sources_cfg: Dict[str, List[str]],
    tier_filter: str,
    total_budget: int,
    use_ai: bool,
    exclude_keywords: Set[str],
) -> List[Tuple[str, str, str]]:
    plan: List[Tuple[str, str, str]] = []
    ai_target = round(total_budget * AI_KEYWORD_RATIO) if use_ai else 0
    curated_target = max(1, total_budget - ai_target)

    if ai_target > 0:
        ai_kws = generate_ai_discovery_keywords_via_hf(
            prompts_bundle=prompts_bundle,
            store=store,
            tier_filter=tier_filter,
            target_count=ai_target,
            exclude_keywords=exclude_keywords,
            sources_cfg=sources_cfg,
        )
        plan.extend(ai_kws)

    still_needed = max(curated_target, total_budget - len(plan))
    curated_kws = store.pick_fresh_curated_keywords(
        tier_filter=tier_filter,
        count=still_needed,
        exclude_keywords=exclude_keywords,
        sources_cfg=sources_cfg,
    )
    for kw, t_str, src in curated_kws:
        exclude_keywords.add(kw)
        plan.append((kw, t_str, src))

    return plan[:total_budget]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="T22: Penemuan Organik Komuniti Threads (Camoufox Stealth + Redis Kekal + HF Space LLM/VLM)"
    )
    parser.add_argument("--capture-session", action="store_true", help="Buka Camoufox untuk log masuk manual Threads & simpan ke Redis kekal.")
    parser.add_argument("--dry-run", action="store_true", help="Simulasi konfigurasi & imbasan tanpa Follow/Like.")
    parser.add_argument("--engage", action="store_true", help="Jalankan tindakan Follow dan Like secara organik.")
    parser.add_argument("--follow-limit", type=int, default=DEFAULT_FOLLOW_LIMIT, help=f"Jumlah akaun baharu di-follow per run (lalai: {DEFAULT_FOLLOW_LIMIT}).")
    parser.add_argument("--like-limit", type=int, default=DEFAULT_LIKE_LIMIT, help=f"Jumlah pos segar di-like per run (lalai: {DEFAULT_LIKE_LIMIT}).")
    parser.add_argument("--delay", type=float, default=DEFAULT_ACTION_DELAY, help=f"Jeda purata (saat) antara tindakan (lalai: {DEFAULT_ACTION_DELAY}).")
    parser.add_argument(
        "--tier",
        type=str,
        default="auto",
        choices=["auto"] + TIER_ORDER,
        help="Fokus peringkat tertentu atau 'auto' mengikut keutamaan 1->2->3->4.",
    )
    parser.add_argument("--no-ai", action="store_true", help="Guna bank kata kunci templat tanpa panggilan LLM.")
    parser.add_argument("--no-vlm", action="store_true", help="Langkau audit visual VLM pada gambar.")
    parser.add_argument("--headful", action="store_true", help="Papar tetingkap pelayar semasa berjalan.")
    args = parser.parse_args()

    if args.capture_session:
        res = capture_threads_session_interactive()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    t_main_start = time.perf_counter()
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    do_engage = bool(args.engage) and not args.dry_run
    target_follows = max(0, min(50, int(args.follow_limit))) if do_engage else 0
    target_likes = max(0, min(50, int(args.like_limit))) if do_engage else 0

    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    session_id = f"t22_{now_myt.strftime('%Y%m%d_%H%M%S')}"

    prompts_bundle = load_t22_prompts_txt()
    sources_cfg = load_t22_sources_txt()
    store = ThreadsDiscoveryStore(DISCOVERY_DB_PATH)
    store.sync_curated_keywords(sources_cfg)

    space_guard = get_mini_space_guard()
    state_dict = load_threads_session_from_redis()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENEMUAN ORGANIK KOMUNITI THREADS (T22)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Sesi Redis: {'TERSEDIA' if state_dict else 'BELUM WUJUD'} | "
            f"HF Space: {space_guard.space_id} (Token: {'YA' if space_guard.hf_token else 'TIADA'})\n"
            f"Sasaran Boleh Laras: {args.follow_limit} Follow & {args.like_limit} Like (Lalai: 20/20) | "
            f"Kata Kunci DB: {store.get_total_keywords_count()}/{DB_MAX_KEYWORDS}[/dim]",
            border_style="cyan",
        )
    )

    if args.dry_run and not state_dict:
        # Mod dry-run ringan tanpa perlu buka pelayar jika sesi belum ditangkap
        used_kw: Set[str] = set()
        preview_plan = _build_keyword_plan(
            store=store,
            prompts_bundle=prompts_bundle,
            sources_cfg=sources_cfg,
            tier_filter=args.tier,
            total_budget=12,
            use_ai=not args.no_ai,
            exclude_keywords=used_kw,
        )
        _clean_wal(DISCOVERY_DB_PATH)
        summary = {
            "ok": True,
            "module": "T22_threads_community_discovery",
            "mode": "DRY_RUN_NO_BROWSER_SESSION",
            "redis_session_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}",
            "session_ready": False,
            "db_path": str(DISCOVERY_DB_PATH),
            "db_keywords_count": store.get_total_keywords_count(),
            "default_follow_limit": DEFAULT_FOLLOW_LIMIT,
            "default_like_limit": DEFAULT_LIKE_LIMIT,
            "configured_follow_limit": args.follow_limit,
            "configured_like_limit": args.like_limit,
            "hf_space_id": space_guard.space_id,
            "hf_token_configured": bool(space_guard.hf_token),
            "sample_keyword_plan": [{"keyword": k, "tier": t, "source": s} for k, t, s in preview_plan],
            "next_step": "Jalankan `python3 live-engine-threads/T22_threads_community_discovery.py --capture-session` untuk log masuk kali pertama.",
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return

    if not state_dict:
        raise RuntimeError(
            "Sesi Threads belum disimpan di Redis. Sila jalankan "
            "`python3 live-engine-threads/T22_threads_community_discovery.py --capture-session` dahulu."
        )

    lock_token: Optional[str] = None
    if do_engage:
        lock_token = ps2art_redis.acquire_lock("t22_threads_discovery_lock", ttl_seconds=1200)
        if not lock_token:
            console.print("[yellow]⚠️ Proses T22 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return

    try:
        if not args.no_ai or not args.no_vlm:
            space_guard.trigger_cloudflare_keepalive(force_health=False)

        used_kw_set: Set[str] = set()
        keyword_plan = _build_keyword_plan(
            store=store,
            prompts_bundle=prompts_bundle,
            sources_cfg=sources_cfg,
            tier_filter=args.tier,
            total_budget=ROUND1_KEYWORD_BUDGET,
            use_ai=not args.no_ai,
            exclude_keywords=used_kw_set,
        )

        client = ThreadsCamoufoxClient(
            state_dict=state_dict,
            headless=not args.headful,
            action_delay=args.delay,
        )
        run_res = client.run_discovery_and_engage(
            keyword_plan=keyword_plan,
            store=store,
            now_epoch=now_epoch,
            do_engage=do_engage,
            target_follows=target_follows,
            target_likes=target_likes,
            use_llm_filter=not args.no_ai,
            use_vlm_filter=not args.no_vlm,
        )

        _clean_wal(DISCOVERY_DB_PATH)
        db_size_kb = round(DISCOVERY_DB_PATH.stat().st_size / 1024.0, 1) if DISCOVERY_DB_PATH.exists() else 0.0

        total_elapsed_sec = round(time.perf_counter() - t_main_start, 2)
        report = {
            "session_id": session_id,
            "run_at_iso": now_myt.isoformat(),
            "run_env": run_env,
            "tier_filter": args.tier,
            "follow_limit": args.follow_limit,
            "like_limit": args.like_limit,
            "db_path": str(DISCOVERY_DB_PATH),
            "db_size_kb": db_size_kb,
            "total_elapsed_sec": total_elapsed_sec,
            **run_res,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        if not run_res.get("ok"):
            raise RuntimeError(str(run_res.get("error") or "Ralat tidak diketahui semasa larian T22."))

        log_t22(
            f"[bold green]🎉 Selesai Sesi T22 ({run_env})![/bold green] "
            f"Follow Baharu: [bold]{run_res['followed_new_count']}/{args.follow_limit}[/bold] | "
            f"Like: [bold]{run_res['liked_new_count']}/{args.like_limit}[/bold] | "
            f"VLM Audit: [bold]{run_res['vlm_audited_count']}[/bold] | "
            f"Saiz DB: [bold]{db_size_kb} KB[/bold]",
            elapsed_sec=total_elapsed_sec,
        )
    finally:
        if lock_token:
            ps2art_redis.release_lock("t22_threads_discovery_lock", lock_token)


if __name__ == "__main__":
    main()
