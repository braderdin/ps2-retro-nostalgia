#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENEMUAN ORGANIK KOMUNITI MASTODON (M22)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M22_mastodon_community_discovery.py
#
# KEUTAMAAN SASARAN (4 PERINGKAT):
# 1. TIER_1_MELAYU        (~45%): Akaun & pos Bahasa Melayu harian Malaysia.
# 2. TIER_2_MALAYSIA      (~30%): Komuniti Malaysia (Bahasa Melayu atau Inggeris).
# 3. TIER_3_INDONESIA     (~12%): Sedikit komuniti santai/retro/teknologi Indonesia.
# 4. TIER_4_INTERNATIONAL (~13%): Komuniti antarabangsa (English) PS2/Retro/AI/Linux.
#
# PENALAAN AI & KATA KUNCI:
# - 70% Kata Kunci daripada LLM (`Qwen3.5-4B-Q4_K_M.gguf`, `n_ctx=8192`, `5000`
#   token thinking, `llm.reset()` setiap panggilan, 4 mood stabil `temp=0.30-0.52`)
#   + 30% Kata Kunci daripada templat kurasi (36 kata kunci per larian).
# - Had Pangkalan Data Kata Kunci: Maksimum 100 kata kunci dalam `.db`; apabila
#   mencapai/melepasi 100, kata kunci sedia ada dibenarkan untuk digunakan semula.
#
# SASARAN PER RUN (LALAI: 25 FOLLOW + 25 LIKE):
# - Fasa 1: 25 Like pos segar (<= 45 hari) + 15 Follow terus daripada pemilik pos
#           yang terbukti aktif (<= 60 hari) & terbuka (locked=False).
# - Fasa 2: 10 Follow daripada Kolam Calon Layak (termasuk senarai follower yang
#           dituai daripada calon aktif).
# - Fasa 3: Pusingan ulangan (Repeat Fallback) menyemak akaun aktif lain &
#           follower mereka sehingga kuota 25 Follow penuh.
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
import importlib.util
import json
import random
import re
import sqlite3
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
# IMPORT MODUL TERAS F01 & F03 (10-AKAUN REDIS — SIFAR VECTOR & SIFAR X04)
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

ps2art_redis: Any = getattr(f03, "ps2art_redis")

# ==============================================================================
# KONFIGURASI PENEMUAN KOMUNITI MASTODON (M22)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

DISCOVERY_DB_PATH: Path = DATA_DIR / "ps2_mastodon_community_discovery.db"
LAST_REPORT_JSON: Path = TEMP_DIR / "m22_last_discovery_report.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M22_PROMPTS_TXT: Path = PROMPTS_DIR / "m22_prompts_bm.txt"
M22_SOURCES_TXT: Path = PROMPTS_DIR / "m22_sources_keywords.txt"
M22_FILTERS_TXT: Path = PROMPTS_DIR / "m22_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

MAX_INACTIVE_DAYS: int = 60
MAX_LIKE_POST_AGE_DAYS: int = 45
MIN_STATUSES_REQUIRED: int = 1
KEYWORD_REUSE_HOURS: int = 48
DB_MAX_KEYWORDS: int = 100  # Had maksimum 100 kata kunci dalam .db; melepasi 100 boleh diguna semula
LIKED_POSTS_RETENTION_DAYS: int = 90
DB_MAX_SPLIT_BYTES: int = 30 * 1024 * 1024

AI_KEYWORD_RATIO: float = 0.70        # 70% kata kunci dari LLM + 30% dari templat sedia ada
ROUND1_KEYWORD_BUDGET: int = 36         # 36 kata kunci per run (25 AI + 11 Templat)
ROUND2_KEYWORD_BUDGET: int = 20         # 20 kata kunci tambahan jika kolam belum mencukupi
MAX_QUALIFIED_CANDIDATES: int = 400
MIN_QUALIFIED_POOL_TARGET: int = 120
LIKE_TO_FOLLOW_SHARE: float = 0.60      # 15 Follow via Like + 10 Follow via Kolam/Follower = 25 Follow
MAX_TOPUP_ROUNDS: int = 3

M22_N_CTX: int = 8192
M22_THINKING_MAX_TOKENS: int = 5000

# 4 Mood Penalaan Stabil untuk Text-Only (temp=0.30 hingga 0.52)
M22_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_TEPAT_FOKUS",
        "name": "Mood 1 :: Tepat & Berfakta",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
    },
    {
        "code": "M2_SEIMBANG_KURATOR",
        "name": "Mood 2 :: Seimbang & Natural",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
    },
    {
        "code": "M3_SEMBANG_HARIAN",
        "name": "Mood 3 :: Sembang Harian Komuniti",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
    },
    {
        "code": "M4_KREATIF_NOSTALGIA",
        "name": "Mood 4 :: Kreatif & Nostalgia",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
    },
]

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


# ==============================================================================
# 1. PEMUAT 3 FAIL `.TXT` (`m22_prompts_bm.txt`, `m22_sources_keywords.txt`, `m22_filters_guard.txt`)
# ==============================================================================
def load_m22_prompts_txt() -> Dict[str, Any]:
    sys_lines: List[str] = []
    angles: List[Dict[str, str]] = []
    sec = ""

    if M22_PROMPTS_TXT.exists():
        for raw in M22_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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
                "angle": "Perbualan santai Bahasa Melayu harian rakyat Malaysia",
            }
        ]

    return {
        "keyword_system": "\n".join(sys_lines).strip(),
        "angles": angles,
    }


def load_m22_sources_txt() -> Dict[str, List[str]]:
    pools: Dict[str, List[str]] = {t: [] for t in TIER_ORDER}
    sec = ""

    if M22_SOURCES_TXT.exists():
        for raw in M22_SOURCES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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
        pools["TIER_1_MELAYU"] = ["korang", "geng", "lepak", "mamak", "teh tarik", "nasi lemak", "melayu"]
    if not pools["TIER_2_MALAYSIA"]:
        pools["TIER_2_MALAYSIA"] = ["malaysia", "kuala lumpur", "selangor", "penang", "sarawak", "sabah"]
    if not pools["TIER_3_INDONESIA"]:
        pools["TIER_3_INDONESIA"] = ["indonesia", "ps2 indonesia", "retro gaming indonesia"]
    if not pools["TIER_4_INTERNATIONAL"]:
        pools["TIER_4_INTERNATIONAL"] = ["ps2", "playstation 2", "retrogaming", "crt gaming", "localllama"]

    return pools


def load_m22_filters_txt() -> Dict[str, re.Pattern[str]]:
    spam_tokens: List[str] = []
    malay_words: List[str] = []
    my_markers: List[str] = []
    id_markers: List[str] = []
    intl_markers: List[str] = []
    sec = ""

    if M22_FILTERS_TXT.exists():
        for raw in M22_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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


FILTERS_BUNDLE: Dict[str, re.Pattern[str]] = load_m22_filters_txt()


def strip_html_tags(raw_html: str) -> str:
    if not raw_html:
        return ""
    txt = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def classify_account_or_post_tier(
    text_blob: str,
    acct: str = "",
    lang_hint: str = "",
    default_tier: str = "TIER_2_MALAYSIA",
) -> Optional[str]:
    """
    Mengelaskan teks/akaun ke dalam 4 peringkat keutamaan:
    1. TIER_1_MELAYU
    2. TIER_2_MALAYSIA
    3. TIER_3_INDONESIA
    4. TIER_4_INTERNATIONAL
    Memulangkan None jika spam/NSFW/Tagalog atau aksara asing tidak berkaitan.
    """
    combined = f"{acct} {text_blob}".strip()
    if not combined:
        return None
    if _RE_FOREIGN_SCRIPTS.search(combined):
        return None
    if FILTERS_BUNDLE["re_spam"].search(combined):
        return None
    if len(re.findall(r"\b(?:ang|mga|nang|yung|dito|siya|niya|namin|natin|kayo)\b", combined, re.IGNORECASE)) >= 2:
        return None

    low = combined.lower()
    acct_low = acct.lower()
    malay_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_malay"].finditer(low)})
    my_loc_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_my_loc"].finditer(low)})
    id_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_id_loc"].finditer(low)})
    intl_hits = len({m.group(0).lower() for m in FILTERS_BUNDLE["re_intl"].finditer(low)})

    is_id_domain = (".my.id" in acct_low) or bool(re.search(r"\.id(?:\b|$)", acct_low))
    has_dot_my = (not is_id_domain) and bool(re.search(r"\.my(?:\b|$)", acct_low))

    if (lang_hint.lower() == "ms" or malay_hits >= 2) and id_hits == 0 and not is_id_domain:
        return "TIER_1_MELAYU"

    if has_dot_my or (my_loc_hits >= 1 and not is_id_domain) or (malay_hits >= 1 and id_hits == 0 and not is_id_domain):
        return "TIER_2_MALAYSIA"

    if is_id_domain or id_hits >= 1 or lang_hint.lower() == "id":
        if intl_hits >= 1 or any(w in low for w in ("retro", "ps2", "game", "musik", "kopi", "teknologi", "linux")):
            return "TIER_3_INDONESIA"
        return None

    if intl_hits >= 1 or default_tier == "TIER_4_INTERNATIONAL":
        if len(re.findall(r"[A-Za-z]{3,}", combined)) >= 3:
            return "TIER_4_INTERNATIONAL"

    return None


def compute_status_sha256(author_id: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{author_id}:{norm}".encode("utf-8", errors="ignore")).hexdigest()


# ==============================================================================
# 2. PANGKALAN DATA EKSKLUSIF (`data/ps2_mastodon_community_discovery.db`)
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


class MastodonDiscoveryStore:
    def __init__(self, db_path: Path = DISCOVERY_DB_PATH, split_limit_bytes: int = DB_MAX_SPLIT_BYTES) -> None:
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
                CREATE TABLE IF NOT EXISTS followed_accounts (
                    account_id TEXT PRIMARY KEY,
                    acct TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    followed_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS liked_posts (
                    status_id TEXT PRIMARY KEY,
                    status_sha256 TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    author_acct TEXT DEFAULT '',
                    author_display_name TEXT DEFAULT '',
                    post_text TEXT DEFAULT '',
                    post_url TEXT DEFAULT '',
                    post_created_at TEXT DEFAULT '',
                    has_media INTEGER DEFAULT 0,
                    media_urls_json TEXT DEFAULT '[]',
                    tier TEXT NOT NULL,
                    liked_at_iso TEXT NOT NULL
                )
                """
            )
            existing_liked_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(liked_posts)").fetchall()
            }
            for col_name, col_def in (
                ("author_acct", "TEXT DEFAULT ''"),
                ("author_display_name", "TEXT DEFAULT ''"),
                ("post_text", "TEXT DEFAULT ''"),
                ("post_url", "TEXT DEFAULT ''"),
                ("post_created_at", "TEXT DEFAULT ''"),
                ("has_media", "INTEGER DEFAULT 0"),
                ("media_urls_json", "TEXT DEFAULT '[]'"),
            ):
                if col_name not in existing_liked_cols:
                    conn.execute(f"ALTER TABLE liked_posts ADD COLUMN {col_name} {col_def}")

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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m22_liked_sha ON liked_posts(status_sha256)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m22_kw_used ON keyword_history(times_used ASC, last_used_epoch ASC)")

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
        """Memastikan jadual keyword_history hanya menyimpan maksimum 100 kata kunci sahaja."""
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
        """Jika rekod dalam .db sudah mencapai/melepasi 100 kata kunci, ia boleh digunakan semula."""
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
        """
        Jika bilangan kata kunci dalam .db sudah >= 100, pulangkan set kosong supaya
        semua 100 kata kunci dalam .db bebas digunakan semula mengikut giliran tertua.
        """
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
            for item in by_tier[tier_filter][:count]:
                chosen.append(item)
            return chosen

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

    def sync_live_follows_into_db(self, live_follows: List[Dict[str, str]], now_iso: str) -> int:
        if not live_follows:
            return 0
        added = 0
        conn = sqlite3.connect(str(self.db_path))
        try:
            for item in live_follows:
                aid = str(item.get("id") or "").strip()
                acct = str(item.get("acct") or "").strip()
                if not aid:
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO followed_accounts (account_id, acct, tier, followed_at_iso)
                    VALUES (?, ?, 'SYNCED_LIVE', ?)
                    """,
                    (aid, acct, now_iso),
                )
                if cur.rowcount > 0:
                    added += 1
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)
        return added

    def get_followed_ids(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT account_id FROM followed_accounts").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_liked_ids_and_hashes(self) -> Tuple[Set[str], Set[str]]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT status_id, status_sha256 FROM liked_posts").fetchall()
            sids = {str(r[0]) for r in rows if r and r[0]}
            shas = {str(r[1]) for r in rows if r and r[1]}
            return sids, shas
        finally:
            conn.close()

    def save_followed_account(self, account_id: str, acct: str, tier: str, followed_at_iso: str) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO followed_accounts (account_id, acct, tier, followed_at_iso)
                VALUES (?, ?, ?, ?)
                """,
                (account_id, acct, tier, followed_at_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def save_liked_post(
        self,
        status_id: str,
        status_sha256: str,
        author_id: str,
        tier: str,
        liked_at_iso: str,
        author_acct: str = "",
        author_display_name: str = "",
        post_text: str = "",
        post_url: str = "",
        post_created_at: str = "",
        media_urls: Optional[List[str]] = None,
    ) -> None:
        m_list = list(media_urls or [])[:2]
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO liked_posts (
                    status_id, status_sha256, author_id, author_acct, author_display_name,
                    post_text, post_url, post_created_at, has_media, media_urls_json,
                    tier, liked_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    status_id,
                    status_sha256,
                    author_id,
                    author_acct,
                    author_display_name,
                    post_text,
                    post_url,
                    post_created_at,
                    1 if m_list else 0,
                    json.dumps(m_list, ensure_ascii=False),
                    tier,
                    liked_at_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 3. PENJANA KATA KUNCI AI STATELESS (`/no_think` + `temp=0.65` + 2-3 PERKATAAN)
# ==============================================================================
_TIER_AUDIENCE_HINTS: Dict[str, str] = {
    "TIER_1_MELAYU": "Pengguna berbahasa Melayu harian di Malaysia (sembang santai, makanan, kerja, kenangan, gaya hidup)",
    "TIER_2_MALAYSIA": "Komuniti Malaysia dalam Bahasa Melayu atau Inggeris (bandar/negeri tempatan, budaya, kereta, kopi, retro MY)",
    "TIER_3_INDONESIA": "Komuniti santai Nusantara yang meminati game klasik era 2000-an, muzik santai, kopi atau teknologi ringan",
    "TIER_4_INTERNATIONAL": "Global English-speaking enthusiasts of classic PlayStation 2, retro handhelds, CRT displays, Linux or local AI",
}

_LEAKED_CODE_TOKENS: Set[str] = {
    "tier", "tier1", "tier2", "tier3", "tier4", "tier1melayu", "tier2malaysia",
    "tier3indonesia", "tier4international", "melayu", "malaysia", "indonesia",
    "international", "kod", "kategori", "frasa", "contoh", "sasaran", "tema",
}


def _is_valid_spaced_keyword(
    raw_kw: str,
    template_keywords: Set[str],
    angle_words: Set[str],
) -> Optional[str]:
    """Mengesahkan kata kunci mempunyai 2-3 patah perkataan berjarak, tiada cantuman & tidak meniru template."""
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
        if w in _LEAKED_CODE_TOKENS:
            return None
        if re.search(r"[a-z]+\d+|\d+[a-z]+", w):
            return None

    if cleaned in template_keywords:
        return None
    if FILTERS_BUNDLE["re_spam"].search(cleaned):
        return None

    # Elakkan salinan bulat-bulat frasa daripada penerangan sudut tema
    if len(set(words) - angle_words) == 0:
        return None

    return cleaned


def _parse_ai_keywords_json(
    raw: str,
    default_tier: str,
    template_keywords: Set[str],
    angle_words: Set[str],
) -> List[Tuple[str, str]]:
    cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw or "", flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()

    parsed_items: List[Any] = []
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if m:
        try:
            parsed_items = json.loads(m.group(0))
        except Exception:
            parsed_items = []

    if not parsed_items and "[" in cleaned:
        start = cleaned.find("[")
        last_quote = cleaned.rfind('"')
        if last_quote > start:
            try:
                parsed_items = json.loads(cleaned[start : last_quote + 1] + "]")
            except Exception:
                parsed_items = []

    out: List[Tuple[str, str]] = []
    for item in parsed_items:
        kw_raw = ""
        if isinstance(item, str):
            kw_raw = item
        elif isinstance(item, dict):
            kw_raw = str(item.get("k") or item.get("keyword") or item.get("frasa") or "")
        valid_kw = _is_valid_spaced_keyword(
            raw_kw=kw_raw,
            template_keywords=template_keywords,
            angle_words=angle_words,
        )
        if valid_kw and not any(x[0] == valid_kw for x in out):
            out.append((valid_kw, default_tier))
    return out


def generate_ai_discovery_keywords(
    prompts_bundle: Dict[str, Any],
    store: MastodonDiscoveryStore,
    tier_filter: str,
    target_count: int,
    exclude_keywords: Set[str],
    num_calls: int = 10,
    sources_cfg: Optional[Dict[str, List[str]]] = None,
) -> List[Tuple[str, str, str]]:
    try:
        from llama_cpp import Llama
    except Exception:
        return []

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    llm: Any = None
    try:
        if model_path.exists():
            console.print(
                f"[cyan]🧠 Memuatkan model GGUF tempatan untuk kata kunci M22 ({model_path.name} | /no_think | temp=0.65)...[/cyan]"
            )
            llm = Llama(
                model_path=str(model_path),
                n_ctx=2048,
                n_threads=4,
                n_batch=256,
                n_gpu_layers=0,
                verbose=False,
            )
        else:
            llm = Llama.from_pretrained(
                repo_id=gguf_info["hf_repo_id"],
                filename=gguf_info["hf_model_filename"],
                n_ctx=2048,
                n_threads=4,
                n_batch=256,
                verbose=False,
            )
    except Exception as exc:
        console.print(f"[yellow]⚠️ Gagal memuatkan model AI ({exc}), guna bank kata kunci kurasi.[/yellow]")
        return []

    template_keywords: Set[str] = set()
    if sources_cfg:
        for kw_list in sources_cfg.values():
            for k_tpl in kw_list:
                template_keywords.add(k_tpl.strip().lower())

    all_angles = list(cast(List[Dict[str, str]], prompts_bundle["angles"]))
    random.shuffle(all_angles)
    pool = [a for a in all_angles if tier_filter == "auto" or a["tier"] == tier_filter] or all_angles
    reuse_unlocked = store.is_keyword_reuse_unlocked()
    cooldown_kws = store.get_active_cooldown_keywords(KEYWORD_REUSE_HOURS)

    sys_prompt = str(prompts_bundle["keyword_system"])
    accepted: List[Tuple[str, str, str]] = []
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    max_attempts = max(num_calls, (target_count // 3) + 3)

    try:
        for idx in range(max_attempts):
            if len(accepted) >= target_count:
                break
            ang = pool[idx % len(pool)]
            audience_desc = _TIER_AUDIENCE_HINTS.get(ang["tier"], _TIER_AUDIENCE_HINTS["TIER_1_MELAYU"])
            angle_words = set(re.findall(r"[a-z]{3,}", ang["angle"].lower()))
            avoid_list = list(dict.fromkeys(list(exclude_keywords)[-10:] + random.sample(list(template_keywords), min(6, len(template_keywords)))))
            avoid_str = ", ".join(avoid_list) if avoid_list else "tiada"

            usr_prompt = (
                "/no_think\n"
                f"SASARAN AUDIENS: {audience_desc}\n"
                f"INSPIRASI SUASANA: {ang['angle']}\n"
                f"JANGAN GUNA / ELAKKAN: {avoid_str}\n"
                "Fikirkan sendiri 4 frasa carian baharu yang berbeza (TEPAT 2 hingga 3 patah perkataan berjarak) dalam tatasusunan JSON:"
            )
            try:
                llm.reset()
                call_kwargs: Dict[str, Any] = {
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": usr_prompt},
                    ],
                    "temperature": 0.65,
                    "top_p": 0.90,
                    "top_k": 40,
                    "repeat_penalty": 1.12,
                    "max_tokens": 320,
                }
                try:
                    raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": False})
                except TypeError:
                    raw_resp = _chat_fn(**call_kwargs)
                resp = cast(Dict[str, Any], raw_resp)
                choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
                msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
                raw_out = str(msg.get("content") or "")
                pairs = _parse_ai_keywords_json(
                    raw=raw_out,
                    default_tier=ang["tier"],
                    template_keywords=template_keywords,
                    angle_words=angle_words,
                )
                call_added: List[str] = []
                for kw, t_val in pairs:
                    if len(accepted) >= target_count:
                        break
                    if kw in exclude_keywords:
                        continue
                    if not reuse_unlocked:
                        if kw in cooldown_kws:
                            continue
                        try:
                            dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m22_kw:{kw}")
                            if dup_r:
                                continue
                        except Exception:
                            pass
                    exclude_keywords.add(kw)
                    accepted.append((kw, t_val, "AI_QWEN"))
                    call_added.append(f"{kw} ({TIER_LABELS.get(t_val, t_val)})")
                    try:
                        ps2art_redis.mark_dedup_fingerprint(
                            f"m22_kw:{kw}",
                            post_uid="m22_kw",
                            ttl_seconds=KEYWORD_REUSE_HOURS * 3600,
                        )
                    except Exception:
                        pass
                if call_added:
                    console.print(
                        f"  [cyan]🔑 Panggilan AI #{idx + 1:02d} [{ang['id']}]:[/cyan] "
                        f"[bold white]{', '.join(call_added)}[/bold white]"
                    )
            except Exception:
                continue
    finally:
        try:
            if hasattr(llm, "close"):
                llm.close()
        except Exception:
            pass
        del llm
        gc.collect()

    if accepted:
        ai_list_txt = ", ".join(f"{k} [{TIER_LABELS.get(t, t)}]" for k, t, _ in accepted)
        console.print(
            Panel(
                f"[bold green]Kata Kunci AI Dijana ({len(accepted)}):[/bold green]\n[white]{ai_list_txt}[/white]",
                border_style="green",
            )
        )
    else:
        console.print("[yellow]ℹ️ Tiada kata kunci AI baharu ditambah pada pusingan ini.[/yellow]")

    return accepted


# ==============================================================================
# 4. KLIEN REST API MASTODON (CARIAN, HASHTAG, FOLLOWER CALON AKTIF, LIKE & FOLLOW)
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


class MastodonDiscoveryClient:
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

    def _get_json(self, path_or_url: str, params: Optional[Dict[str, Any]] = None, timeout: int = 20) -> Tuple[int, Any]:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}{path_or_url}"
        try:
            r = requests.get(url, headers=self.headers, params=params, timeout=timeout)
            if r.status_code == 200:
                return 200, r.json()
            return r.status_code, None
        except Exception:
            return 0, None

    def fetch_current_following(self, max_pages: int = 25) -> List[Dict[str, str]]:
        if not self.my_id:
            return []
        follows: List[Dict[str, str]] = []
        next_url: Optional[str] = f"{self.base_url}/api/v1/accounts/{self.my_id}/following?limit=80"
        for _ in range(max_pages):
            if not next_url:
                break
            try:
                r = requests.get(next_url, headers=self.headers, timeout=20)
                if r.status_code != 200:
                    break
                payload = r.json()
                if isinstance(payload, list):
                    for acc in payload:
                        if isinstance(acc, dict):
                            follows.append({"id": str(acc.get("id") or ""), "acct": str(acc.get("acct") or "")})
                link_hdr = r.headers.get("Link") or ""
                m_next = re.search(r'<([^>]+)>;\s*rel="next"', link_hdr)
                next_url = m_next.group(1) if m_next else None
            except Exception:
                break
        return follows

    def get_relationships_map(self, account_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        unique_ids = [aid for aid in dict.fromkeys(account_ids) if aid]
        rel_map: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(unique_ids), 40):
            chunk = unique_ids[i : i + 40]
            try:
                r = requests.get(
                    f"{self.base_url}/api/v1/accounts/relationships",
                    headers=self.headers,
                    params=[("id[]", aid) for aid in chunk],
                    timeout=20,
                )
                if r.status_code == 200:
                    payload = r.json()
                    if isinstance(payload, list):
                        for rel in payload:
                            if isinstance(rel, dict) and rel.get("id"):
                                rel_map[str(rel["id"])] = rel
            except Exception:
                continue
        return rel_map

    def search_statuses_and_accounts(
        self,
        keyword_plan: List[Tuple[str, str, str]],
        store: MastodonDiscoveryStore,
        now_epoch: int,
        already_followed_set: Set[str],
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        candidate_map: Dict[str, Dict[str, Any]] = {}
        fresh_posts: List[Dict[str, Any]] = []
        seen_status_ids: Set[str] = set()
        now_utc = datetime.now(timezone.utc)

        for kw, default_tier, src in keyword_plan:
            hits_this_kw = 0
            tag_slug = re.sub(r"[^A-Za-z0-9]", "", kw)

            code_s, data_s = self._get_json(
                "/api/v2/search",
                params={"q": kw, "limit": 30, "resolve": "false"},
                timeout=22,
            )
            statuses_list: List[Dict[str, Any]] = []
            accounts_list: List[Dict[str, Any]] = []
            if code_s == 200 and isinstance(data_s, dict):
                statuses_list.extend(cast(List[Dict[str, Any]], data_s.get("statuses") or []))
                accounts_list.extend(cast(List[Dict[str, Any]], data_s.get("accounts") or []))

            if len(tag_slug) >= 2:
                code_t, data_t = self._get_json(
                    f"/api/v1/timelines/tag/{quote(tag_slug)}",
                    params={"limit": 30},
                    timeout=20,
                )
                if code_t == 200 and isinstance(data_t, list):
                    statuses_list.extend(cast(List[Dict[str, Any]], data_t))

            for st in statuses_list:
                if not isinstance(st, dict) or st.get("reblog") is not None:
                    continue
                sid = str(st.get("id") or "")
                acc = cast(Dict[str, Any], st.get("account") or {})
                aid = str(acc.get("id") or "")
                acct = str(acc.get("acct") or "")
                if not sid or not aid or aid == self.my_id:
                    continue
                if bool(st.get("sensitive")) or bool(acc.get("locked")) or bool(acc.get("bot")):
                    continue

                txt = strip_html_tags(str(st.get("content") or ""))
                if len(txt) < 8:
                    continue

                created_at = str(st.get("created_at") or "")
                age_days = _parse_iso_age_days(created_at, now_utc)
                if age_days is None or age_days > MAX_LIKE_POST_AGE_DAYS:
                    continue

                lang_hint = str(st.get("language") or "")
                disp_name = strip_html_tags(str(acc.get("display_name") or acct))
                bio = strip_html_tags(str(acc.get("note") or ""))
                tier = classify_account_or_post_tier(
                    text_blob=f"{disp_name} {bio} {txt}",
                    acct=acct,
                    lang_hint=lang_hint,
                    default_tier=default_tier,
                )
                if tier is None:
                    continue

                hits_this_kw += 1
                if aid not in already_followed_set:
                    entry = candidate_map.setdefault(
                        aid,
                        {
                            "id": aid,
                            "acct": acct,
                            "display_name": disp_name[:28],
                            "bio": bio[:180],
                            "tier": tier,
                            "followers_count": int(acc.get("followers_count") or 0),
                            "following_count": int(acc.get("following_count") or 0),
                            "statuses_count": int(acc.get("statuses_count") or 0),
                            "last_status_at": str(acc.get("last_status_at") or created_at[:10]),
                            "matched_keywords": [],
                            "sample_post": txt[:180],
                            "from_followers_pool": False,
                        },
                    )
                    if TIER_ORDER.index(tier) < TIER_ORDER.index(str(entry["tier"])):
                        entry["tier"] = tier
                    matched_kws = cast(List[str], entry["matched_keywords"])
                    if kw not in matched_kws:
                        matched_kws.append(kw)

                if sid not in seen_status_ids and not bool(st.get("favourited")):
                    seen_status_ids.add(sid)
                    fav_cnt = int(st.get("favourites_count") or 0)
                    reb_cnt = int(st.get("reblogs_count") or 0)
                    rep_cnt = int(st.get("replies_count") or 0)
                    img_urls: List[str] = []
                    for att in cast(List[Any], st.get("media_attachments") or []):
                        if isinstance(att, dict) and str(att.get("type") or "") == "image":
                            u_img = str(att.get("preview_url") or att.get("url") or "").strip()
                            if u_img and len(img_urls) < 2:
                                img_urls.append(u_img)
                    fresh_posts.append(
                        {
                            "status_id": sid,
                            "sha256": compute_status_sha256(aid, txt),
                            "author_id": aid,
                            "author_acct": acct,
                            "author_display_name": disp_name[:48],
                            "post_url": str(st.get("url") or st.get("uri") or ""),
                            "post_created_at": created_at,
                            "media_urls": img_urls,
                            "tier": tier,
                            "text": txt[:500],
                            "age_days": round(age_days, 2),
                            "engagement": fav_cnt + (reb_cnt * 2) + (rep_cnt * 2),
                        }
                    )

            for acc in accounts_list:
                if not isinstance(acc, dict):
                    continue
                aid = str(acc.get("id") or "")
                acct = str(acc.get("acct") or "")
                if not aid or aid == self.my_id or aid in already_followed_set:
                    continue
                if bool(acc.get("locked")) or bool(acc.get("bot")):
                    continue
                if int(acc.get("statuses_count") or 0) < MIN_STATUSES_REQUIRED:
                    continue

                disp_name = strip_html_tags(str(acc.get("display_name") or acct))
                bio = strip_html_tags(str(acc.get("note") or ""))
                tier = classify_account_or_post_tier(
                    text_blob=f"{disp_name} {bio}",
                    acct=acct,
                    default_tier=default_tier,
                )
                if tier is None:
                    continue

                hits_this_kw += 1
                entry = candidate_map.setdefault(
                    aid,
                    {
                        "id": aid,
                        "acct": acct,
                        "display_name": disp_name[:28],
                        "bio": bio[:180],
                        "tier": tier,
                        "followers_count": int(acc.get("followers_count") or 0),
                        "following_count": int(acc.get("following_count") or 0),
                        "statuses_count": int(acc.get("statuses_count") or 0),
                        "last_status_at": str(acc.get("last_status_at") or ""),
                        "matched_keywords": [],
                        "sample_post": bio[:180],
                        "from_followers_pool": False,
                    },
                )
                matched_kws = cast(List[str], entry["matched_keywords"])
                if kw not in matched_kws:
                    matched_kws.append(kw)

            store.record_keyword_usage(
                keyword=kw,
                tier=default_tier,
                source=src,
                hits_found=hits_this_kw,
                now_epoch=now_epoch,
            )
            time.sleep(0.15)

        return candidate_map, fresh_posts

    def verify_account_recent_activity(self, account_id: str, default_tier: str) -> Tuple[bool, str, Optional[str]]:
        code, statuses = self._get_json(
            f"/api/v1/accounts/{account_id}/statuses",
            params={"limit": 6, "exclude_reblogs": "true"},
            timeout=18,
        )
        if code != 200 or not isinstance(statuses, list) or not statuses:
            return False, "EMPTY_OR_REMOTE_HIDDEN", None

        now_utc = datetime.now(timezone.utc)
        top_st = cast(Dict[str, Any], statuses[0])
        created_at = str(top_st.get("created_at") or "")
        age_d = _parse_iso_age_days(created_at, now_utc)
        if age_d is None or age_d > MAX_INACTIVE_DAYS:
            return False, "INACTIVE_OVER_60D", None

        best_tier: Optional[str] = None
        for st_raw in statuses[:5]:
            if not isinstance(st_raw, dict):
                continue
            txt = strip_html_tags(str(st_raw.get("content") or ""))
            lang_h = str(st_raw.get("language") or "")
            t_cls = classify_account_or_post_tier(txt, lang_hint=lang_h, default_tier=default_tier)
            if t_cls is not None:
                if best_tier is None or TIER_ORDER.index(t_cls) < TIER_ORDER.index(best_tier):
                    best_tier = t_cls

        if best_tier is None:
            return False, "FILTERED_OUT", None
        return True, "OK", best_tier

    def harvest_followers_from_active_candidates(
        self,
        seed_accounts: List[Dict[str, Any]],
        candidate_map: Dict[str, Dict[str, Any]],
        blocked_ids: Set[str],
        used_seed_ids: Set[str],
        max_seeds: int = 12,
    ) -> Tuple[int, int]:
        added = 0
        checked_seeds = 0

        for sc in seed_accounts:
            if checked_seeds >= max_seeds:
                break
            sid = str(sc.get("id") or "")
            if not sid or sid == self.my_id or sid in used_seed_ids:
                continue
            used_seed_ids.add(sid)
            checked_seeds += 1

            code, followers = self._get_json(
                f"/api/v1/accounts/{sid}/followers",
                params={"limit": 60},
                timeout=18,
            )
            if code != 200 or not isinstance(followers, list):
                continue

            for fol in followers:
                if not isinstance(fol, dict):
                    continue
                fid = str(fol.get("id") or "")
                facct = str(fol.get("acct") or "")
                if not fid or fid == self.my_id or fid in blocked_ids or fid in candidate_map:
                    continue
                if bool(fol.get("locked")) or bool(fol.get("bot")):
                    continue
                if int(fol.get("statuses_count") or 0) < MIN_STATUSES_REQUIRED:
                    continue

                disp = strip_html_tags(str(fol.get("display_name") or facct))
                bio = strip_html_tags(str(fol.get("note") or ""))
                tier = classify_account_or_post_tier(
                    text_blob=f"{disp} {bio}",
                    acct=facct,
                    default_tier=str(sc.get("tier") or "TIER_2_MALAYSIA"),
                )
                if tier is None:
                    continue

                candidate_map[fid] = {
                    "id": fid,
                    "acct": facct,
                    "display_name": disp[:28],
                    "bio": bio[:180],
                    "tier": tier,
                    "followers_count": int(fol.get("followers_count") or 0),
                    "following_count": int(fol.get("following_count") or 0),
                    "statuses_count": int(fol.get("statuses_count") or 0),
                    "last_status_at": str(fol.get("last_status_at") or ""),
                    "matched_keywords": ["follower_calon_aktif"],
                    "sample_post": bio[:180],
                    "from_followers_pool": True,
                }
                added += 1
            time.sleep(0.15)

        return added, checked_seeds

    def rank_qualified_candidates(
        self,
        candidate_map: Dict[str, Dict[str, Any]],
        blocked_ids: Set[str],
    ) -> List[Dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        ranked: List[Dict[str, Any]] = []

        for aid, info in candidate_map.items():
            if aid in blocked_ids or aid == self.my_id:
                continue
            tier = str(info.get("tier") or "TIER_4_INTERNATIONAL")
            tier_bonus = {
                "TIER_1_MELAYU": 120,
                "TIER_2_MALAYSIA": 85,
                "TIER_3_INDONESIA": 45,
                "TIER_4_INTERNATIONAL": 30,
            }.get(tier, 20)

            posts_cnt = int(info.get("statuses_count") or 0)
            foll_cnt = int(info.get("followers_count") or 0)
            score = tier_bonus + min(30, posts_cnt // 5) + (12 if 1 <= foll_cnt <= 25000 else 0)
            if info.get("from_followers_pool"):
                score += 15

            last_st = str(info.get("last_status_at") or "")
            if last_st:
                age_d = _parse_iso_age_days(last_st, now_utc)
                if age_d is not None:
                    if age_d > MAX_INACTIVE_DAYS:
                        continue
                    if age_d <= 14:
                        score += 25
                    elif age_d <= 35:
                        score += 15

            item = dict(info)
            item["score"] = score
            ranked.append(item)

        ranked.sort(key=lambda x: (TIER_ORDER.index(str(x["tier"])), -int(x["score"]), -int(x["statuses_count"])))
        return ranked[:MAX_QUALIFIED_CANDIDATES]

    def favourite_status(self, status_id: str) -> bool:
        resp = requests.post(
            f"{self.base_url}/api/v1/statuses/{status_id}/favourite",
            headers=self.headers,
            timeout=20,
        )
        resp.raise_for_status()
        return True

    def follow_account(self, account_id: str) -> str:
        if not account_id or account_id == self.my_id:
            return "SKIP_SELF"
        resp = requests.post(
            f"{self.base_url}/api/v1/accounts/{account_id}/follow",
            headers=self.headers,
            timeout=20,
        )
        resp.raise_for_status()
        rel = cast(Dict[str, Any], resp.json())
        if bool(rel.get("following")):
            return "FOLLOWING"
        if bool(rel.get("requested")):
            return "REQUESTED"
        return "OK"


# ==============================================================================
# 5. ORKESTRATOR UTAMA CLI (`M22`)
# ==============================================================================
def _build_keyword_plan(
    store: MastodonDiscoveryStore,
    prompts_bundle: Dict[str, Any],
    sources_cfg: Dict[str, List[str]],
    tier_filter: str,
    total_budget: int,
    use_ai: bool,
    exclude_keywords: Set[str],
    num_ai_calls: int = 8,
) -> List[Tuple[str, str, str]]:
    plan: List[Tuple[str, str, str]] = []
    ai_target = round(total_budget * AI_KEYWORD_RATIO) if use_ai else 0
    curated_target = max(1, total_budget - ai_target)

    if ai_target > 0:
        ai_kws = generate_ai_discovery_keywords(
            prompts_bundle=prompts_bundle,
            store=store,
            tier_filter=tier_filter,
            target_count=ai_target,
            exclude_keywords=exclude_keywords,
            num_calls=num_ai_calls,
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
        description="M22: Penemuan Organik Komuniti Mastodon (Keutamaan: Melayu -> Malaysia -> Indonesia -> Antarabangsa)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Imbas & tapis calon sahaja tanpa Follow/Like.")
    parser.add_argument("--engage", action="store_true", help="Jalankan Follow (25) dan Like (25) secara organik.")
    parser.add_argument("--follow-limit", type=int, default=25, help="Jumlah akaun baharu di-follow per run (lalai: 25).")
    parser.add_argument("--like-limit", type=int, default=25, help="Jumlah pos segar di-like per run (lalai: 25).")
    parser.add_argument("--delay", type=float, default=1.8, help="Jeda purata (saat) antara tindakan organik.")
    parser.add_argument(
        "--tier",
        type=str,
        default="auto",
        choices=["auto"] + TIER_ORDER,
        help="Fokus peringkat tertentu atau 'auto' mengikut keutamaan 1->2->3->4.",
    )
    parser.add_argument("--no-ai", action="store_true", help="Guna bank kata kunci kurasi tanpa model AI.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    do_engage = bool(args.engage) and not args.dry_run
    target_follows = max(1, min(50, args.follow_limit)) if do_engage else 0
    target_likes = max(1, min(50, args.like_limit)) if do_engage else 0
    like_follow_quota = int(round(target_follows * LIKE_TO_FOLLOW_SHARE)) if do_engage else 0
    pool_follow_quota = max(0, target_follows - like_follow_quota)

    lock_token: Optional[str] = None
    if do_engage:
        lock_token = ps2art_redis.acquire_lock("m22_mastodon_discovery_lock", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M22 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        session_id = f"m22_{now_myt.strftime('%Y%m%d_%H%M%S')}"

        prompts_bundle = load_m22_prompts_txt()
        sources_cfg = load_m22_sources_txt()

        store = MastodonDiscoveryStore(DISCOVERY_DB_PATH)
        store.sync_curated_keywords(sources_cfg)
        db_kw_count = store.get_total_keywords_count()
        reuse_unlocked = store.is_keyword_reuse_unlocked()
        liked_ids, liked_hashes = store.get_liked_ids_and_hashes()

        client = MastodonDiscoveryClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        client.verify_account()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PENEMUAN ORGANIK KOMUNITI MASTODON (M22)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {client.my_acct} | Nisbah Kata Kunci: 70% AI : 30% Templat ({ROUND1_KEYWORD_BUDGET} kata kunci)\n"
                f"Rekod Kata Kunci DB: {db_kw_count}/{DB_MAX_KEYWORDS} ({'MOD GUNA SEMULA AKTIF' if reuse_unlocked else 'MOD KUMPUL BAHARU'}) | "
                f"Sasaran: {target_follows} Follow & {target_likes} Like[/dim]",
                border_style="cyan",
            )
        )

        with console.status("[cyan]Menyegerakkan senarai following semasa untuk mengelakkan ulangan...[/cyan]"):
            live_follows = client.fetch_current_following(max_pages=25)
            store.sync_live_follows_into_db(live_follows, now_myt.isoformat())

        already_followed_set = store.get_followed_ids()
        rejected_ids: Set[str] = set()

        def _blocked_ids() -> Set[str]:
            return already_followed_set | rejected_ids

        used_kw_set: Set[str] = set()
        keyword_plan = _build_keyword_plan(
            store=store,
            prompts_bundle=prompts_bundle,
            sources_cfg=sources_cfg,
            tier_filter=args.tier,
            total_budget=ROUND1_KEYWORD_BUDGET,
            use_ai=not args.no_ai,
            exclude_keywords=used_kw_set,
            num_ai_calls=8,
        )

        ai_cnt = sum(1 for _, _, s in keyword_plan if s == "AI_QWEN")
        tpl_cnt = len(keyword_plan) - ai_cnt
        kw_plan_preview = ", ".join(f"{k} [{src}]" for k, _, src in keyword_plan)
        console.print(
            Panel(
                f"[bold yellow]Senarai Penuh Kata Kunci Imbasan ({len(keyword_plan)} | AI: {ai_cnt} [70%] : Templat: {tpl_cnt} [30%]):[/bold yellow]\n"
                f"[white]{kw_plan_preview}[/white]",
                border_style="yellow",
            )
        )

        with console.status("[bold cyan]Mengimbas hantaran & akaun merentasi 4 peringkat keutamaan...[/bold cyan]"):
            cand_map, fresh_posts = client.search_statuses_and_accounts(
                keyword_plan=keyword_plan,
                store=store,
                now_epoch=now_epoch,
                already_followed_set=already_followed_set,
            )
            candidates = client.rank_qualified_candidates(candidate_map=cand_map, blocked_ids=_blocked_ids())

        used_seed_ids: Set[str] = set()
        if candidates:
            added_f, checked_s = client.harvest_followers_from_active_candidates(
                seed_accounts=candidates[:15],
                candidate_map=cand_map,
                blocked_ids=_blocked_ids(),
                used_seed_ids=used_seed_ids,
                max_seeds=10,
            )
            if added_f > 0:
                candidates = client.rank_qualified_candidates(candidate_map=cand_map, blocked_ids=_blocked_ids())
                console.print(
                    f"[cyan]🕸️ Penuaian Follower Calon Aktif ({checked_s} akaun): +{added_f} calon baharu → "
                    f"Kolam Layak kini [bold]{len(candidates)}/{MAX_QUALIFIED_CANDIDATES}[/bold][/cyan]"
                )

        if len(candidates) < MIN_QUALIFIED_POOL_TARGET or len(fresh_posts) < 40:
            extra_plan = _build_keyword_plan(
                store=store,
                prompts_bundle=prompts_bundle,
                sources_cfg=sources_cfg,
                tier_filter=args.tier,
                total_budget=ROUND2_KEYWORD_BUDGET,
                use_ai=not args.no_ai,
                exclude_keywords=used_kw_set,
                num_ai_calls=5,
            )
            if extra_plan:
                c2, p2 = client.search_statuses_and_accounts(
                    keyword_plan=extra_plan,
                    store=store,
                    now_epoch=now_epoch,
                    already_followed_set=already_followed_set,
                )
                for k_id, v_obj in c2.items():
                    if k_id not in cand_map:
                        cand_map[k_id] = v_obj
                seen_s = {str(p["status_id"]) for p in fresh_posts}
                for item_p in p2:
                    if str(item_p["status_id"]) not in seen_s:
                        fresh_posts.append(item_p)
                        seen_s.add(str(item_p["status_id"]))
                candidates = client.rank_qualified_candidates(candidate_map=cand_map, blocked_ids=_blocked_ids())

        fresh_posts.sort(
            key=lambda x: (
                TIER_ORDER.index(str(x.get("tier") or "TIER_4_INTERNATIONAL")),
                1 if str(x.get("author_id") or "") not in already_followed_set else 2,
                float(x.get("age_days") or 30.0),
            )
        )

        tier_counts: Dict[str, int] = {t: 0 for t in TIER_ORDER}
        for c in candidates:
            t_k = str(c.get("tier") or "")
            if t_k in tier_counts:
                tier_counts[t_k] += 1

        tbl = Table(
            title=f"Pratonton Kolam Calon Mastodon ({len(candidates)} Layak | Pos Segar <=45h: {len(fresh_posts)})",
            box=box.ROUNDED,
            header_style="bold green",
        )
        tbl.add_column("#", style="dim", width=3)
        tbl.add_column("Akaun Mastodon", style="bold cyan")
        tbl.add_column("Peringkat Keutamaan", style="yellow")
        tbl.add_column("Sumber", style="white")
        tbl.add_column("Pos", justify="right", style="magenta")
        tbl.add_column("Skor", justify="right", style="bold yellow")

        for idx, c in enumerate(candidates[:25], 1):
            src_lbl = "Follower Aktif" if c.get("from_followers_pool") else "Carian/Hashtag"
            t_key = str(c.get("tier") or "")
            tbl.add_row(
                str(idx),
                f"@{c['acct']}",
                TIER_LABELS.get(t_key, t_key),
                src_lbl,
                str(c["statuses_count"]),
                str(c["score"]),
            )
        console.print(tbl)
        console.print(
            "[dim]Pecahan Kolam: "
            + " | ".join(f"{TIER_LABELS[t]}: {tier_counts[t]}" for t in TIER_ORDER)
            + f" | Kata Kunci DB: {store.get_total_keywords_count()}/{DB_MAX_KEYWORDS}[/dim]"
        )

        if not do_engage:
            _clean_wal(DISCOVERY_DB_PATH)
            console.print(
                Panel(
                    "[bold green]Simulasi M22 Selesai! Untuk jalankan mod organik penuh (25 Follow + 25 Like):[/bold green]\n"
                    "[cyan]python3 live-engine-mastodon/M22_mastodon_community_discovery.py --engage --follow-limit 25 --like-limit 25[/cyan]",
                    border_style="green",
                )
            )
            return

        # ======================================================================
        # FASA 1: 25 LIKE POS SEGAR + 15 FOLLOW DARIPADA PEMILIK POS YANG DI-LIKE
        # ======================================================================
        liked_done = 0
        followed_done = 0
        followed_from_likes = 0
        followed_from_pool = 0
        checked_authors: Set[str] = set()
        liked_authors_session: Set[str] = set()

        eligible_posts = [
            p for p in fresh_posts
            if str(p["status_id"]) not in liked_ids and str(p["sha256"]) not in liked_hashes
        ]
        rel_map_posts = client.get_relationships_map([str(p["author_id"]) for p in eligible_posts[:60]])

        console.print(
            f"\n[bold cyan]❤️ FASA 1: Melaksanakan {target_likes} Like & sehingga {like_follow_quota} Follow via Like...[/bold cyan]"
        )

        for p in eligible_posts:
            if liked_done >= target_likes and followed_from_likes >= like_follow_quota:
                break

            sid = str(p["status_id"])
            sha = str(p["sha256"])
            aid = str(p["author_id"])
            acct = str(p["author_acct"])
            tier = str(p["tier"])

            if liked_done < target_likes and aid not in liked_authors_session and sid not in liked_ids and sha not in liked_hashes:
                try:
                    client.favourite_status(sid)
                    liked_ids.add(sid)
                    liked_hashes.add(sha)
                    liked_authors_session.add(aid)
                    liked_done += 1
                    store.save_liked_post(
                        status_id=sid,
                        status_sha256=sha,
                        author_id=aid,
                        tier=tier,
                        liked_at_iso=datetime.now(tz=MYT).isoformat(),
                        author_acct=acct,
                        author_display_name=str(p.get("author_display_name") or ""),
                        post_text=str(p.get("text") or ""),
                        post_url=str(p.get("post_url") or ""),
                        post_created_at=str(p.get("post_created_at") or ""),
                        media_urls=cast(List[str], p.get("media_urls") or []),
                    )
                    console.print(
                        f"  [magenta]❤️ [{liked_done}/{target_likes}] Like @{acct} ({TIER_LABELS[tier]}):[/magenta] "
                        f"[dim]{str(p['text'])[:65]}...[/dim]"
                    )
                except Exception as exc:
                    console.print(f"  [yellow]⚠️ Langkau like @{acct}: {exc}[/yellow]")
                    if "429" in str(exc):
                        break

            rel = rel_map_posts.get(aid) or {}
            if (
                followed_from_likes < like_follow_quota
                and followed_done < target_follows
                and aid not in _blocked_ids()
                and aid not in checked_authors
                and not bool(rel.get("following"))
                and not bool(rel.get("requested"))
                and not bool(rel.get("blocking"))
            ):
                checked_authors.add(aid)
                is_alive, _, verified_tier = client.verify_account_recent_activity(aid, default_tier=tier)
                if not is_alive:
                    rejected_ids.add(aid)
                else:
                    try:
                        time.sleep(0.6)
                        f_res = client.follow_account(aid)
                        if f_res == "FOLLOWING":
                            final_t = verified_tier or tier
                            already_followed_set.add(aid)
                            followed_from_likes += 1
                            followed_done += 1
                            store.save_followed_account(
                                account_id=aid,
                                acct=acct,
                                tier=final_t,
                                followed_at_iso=datetime.now(tz=MYT).isoformat(),
                            )
                            console.print(
                                f"     [green]✅ [Follow via Like {followed_from_likes}/{like_follow_quota} | "
                                f"Jumlah {followed_done}/{target_follows}] Follow @{acct} ({TIER_LABELS[final_t]})[/green]"
                            )
                    except Exception as exc:
                        if "429" in str(exc):
                            break

            time.sleep(max(1.1, args.delay + random.uniform(-0.3, 0.5)))

        # ======================================================================
        # FASA 2: 10 FOLLOW DARIPADA KOLAM CALON LAYAK & FOLLOWER CALON AKTIF
        # ======================================================================
        if followed_done < target_follows and candidates:
            console.print(
                f"\n[bold cyan]🤝 FASA 2: Melengkapkan baki {target_follows - followed_done} Follow "
                f"daripada Kolam Calon Layak & Follower Calon Aktif...[/bold cyan]"
            )
            rel_map_pool = client.get_relationships_map([str(c["id"]) for c in candidates[:120]])

            for cand in candidates:
                if followed_done >= target_follows:
                    break
                aid = str(cand["id"])
                acct = str(cand["acct"])
                tier = str(cand["tier"])
                rel = rel_map_pool.get(aid) or {}

                if (
                    aid in _blocked_ids()
                    or aid in checked_authors
                    or bool(rel.get("following"))
                    or bool(rel.get("requested"))
                    or bool(rel.get("blocking"))
                ):
                    continue

                checked_authors.add(aid)
                is_alive, _, verified_tier = client.verify_account_recent_activity(aid, default_tier=tier)
                if not is_alive:
                    rejected_ids.add(aid)
                    continue

                try:
                    f_res = client.follow_account(aid)
                    if f_res == "FOLLOWING":
                        final_t = verified_tier or tier
                        already_followed_set.add(aid)
                        followed_from_pool += 1
                        followed_done += 1
                        store.save_followed_account(
                            account_id=aid,
                            acct=acct,
                            tier=final_t,
                            followed_at_iso=datetime.now(tz=MYT).isoformat(),
                        )
                        src_note = "Follower Aktif" if cand.get("from_followers_pool") else "Kolam Layak"
                        console.print(
                            f"  [green]✅ [Follow {src_note} {followed_from_pool}/{pool_follow_quota} | "
                            f"Jumlah {followed_done}/{target_follows}] Follow @{acct} ({TIER_LABELS[final_t]})[/green]"
                        )
                except Exception as exc:
                    if "429" in str(exc):
                        break

                time.sleep(max(1.2, args.delay + random.uniform(-0.3, 0.5)))

        # ======================================================================
        # FASA 3: REPEAT FALLBACK (TUAI FOLLOWER CALON AKTIF LAIN SEHINGGA 25 FOLLOW)
        # ======================================================================
        for rep_idx in range(1, MAX_TOPUP_ROUNDS + 1):
            if followed_done >= target_follows:
                break
            console.print(
                f"\n[bold yellow]🔁 FASA 3 (Repeat #{rep_idx}/{MAX_TOPUP_ROUNDS}): Menuai follower daripada calon aktif lain "
                f"untuk baki {target_follows - followed_done} Follow...[/bold yellow]"
            )
            more_f, _ = client.harvest_followers_from_active_candidates(
                seed_accounts=candidates,
                candidate_map=cand_map,
                blocked_ids=_blocked_ids(),
                used_seed_ids=used_seed_ids,
                max_seeds=15,
            )
            if more_f == 0:
                extra_kw = _build_keyword_plan(
                    store=store,
                    prompts_bundle=prompts_bundle,
                    sources_cfg=sources_cfg,
                    tier_filter=args.tier,
                    total_budget=16,
                    use_ai=False,
                    exclude_keywords=used_kw_set,
                )
                if extra_kw:
                    c_extra, _ = client.search_statuses_and_accounts(
                        keyword_plan=extra_kw,
                        store=store,
                        now_epoch=now_epoch,
                        already_followed_set=already_followed_set,
                    )
                    for k_id, v_obj in c_extra.items():
                        if k_id not in cand_map:
                            cand_map[k_id] = v_obj

            candidates = client.rank_qualified_candidates(candidate_map=cand_map, blocked_ids=_blocked_ids())
            rel_map_rep = client.get_relationships_map([str(c["id"]) for c in candidates[:100]])

            for cand in candidates:
                if followed_done >= target_follows:
                    break
                aid = str(cand["id"])
                acct = str(cand["acct"])
                tier = str(cand["tier"])
                rel = rel_map_rep.get(aid) or {}
                if (
                    aid in _blocked_ids()
                    or aid in checked_authors
                    or bool(rel.get("following"))
                    or bool(rel.get("requested"))
                ):
                    continue
                checked_authors.add(aid)
                is_alive, _, verified_tier = client.verify_account_recent_activity(aid, default_tier=tier)
                if not is_alive:
                    rejected_ids.add(aid)
                    continue
                try:
                    f_res = client.follow_account(aid)
                    if f_res == "FOLLOWING":
                        final_t = verified_tier or tier
                        already_followed_set.add(aid)
                        followed_from_pool += 1
                        followed_done += 1
                        store.save_followed_account(
                            account_id=aid,
                            acct=acct,
                            tier=final_t,
                            followed_at_iso=datetime.now(tz=MYT).isoformat(),
                        )
                        console.print(
                            f"  [green]✅ [Repeat #{rep_idx} | Jumlah {followed_done}/{target_follows}] "
                            f"Follow @{acct} ({TIER_LABELS[final_t]})[/green]"
                        )
                except Exception as exc:
                    if "429" in str(exc):
                        break
                time.sleep(max(1.2, args.delay + random.uniform(-0.3, 0.5)))

        _clean_wal(DISCOVERY_DB_PATH)
        db_size_kb = round(DISCOVERY_DB_PATH.stat().st_size / 1024.0, 1) if DISCOVERY_DB_PATH.exists() else 0.0

        report = {
            "session_id": session_id,
            "run_at_iso": now_myt.isoformat(),
            "run_env": run_env,
            "tier_filter": args.tier,
            "keywords_used": [k for k, _, _ in keyword_plan],
            "db_keywords_count": store.get_total_keywords_count(),
            "candidates_qualified": len(candidates),
            "followed_new_count": followed_done,
            "followed_from_likes_count": followed_from_likes,
            "followed_from_pool_count": followed_from_pool,
            "liked_new_count": liked_done,
            "db_path": str(DISCOVERY_DB_PATH),
            "db_size_kb": db_size_kb,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        console.print(
            f"\n[bold green]🎉 Selesai Sesi M22 ({run_env})![/bold green] "
            f"Follow Baharu: [bold]{followed_done}/{target_follows}[/bold] "
            f"(Dari Like: [bold]{followed_from_likes}[/bold] + Kolam/Follower: [bold]{followed_from_pool}[/bold]) | "
            f"Like: [bold]{liked_done}/{target_likes}[/bold] | "
            f"Kata Kunci DB: [bold]{store.get_total_keywords_count()}/{DB_MAX_KEYWORDS}[/bold] | "
            f"Saiz DB Ringan: [bold]{db_size_kb} KB[/bold]"
        )
    finally:
        if lock_token:
            ps2art_redis.release_lock("m22_mastodon_discovery_lock", lock_token)


if __name__ == "__main__":
    main()
