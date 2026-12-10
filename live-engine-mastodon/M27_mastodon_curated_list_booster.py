#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGURUS MASTODON LISTS & AUTO-BOOST KOMUNITI (M27)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M27_mastodon_curated_list_booster.py
#
# FUNGSI UTAMA:
# 1. Penyelarasan Automatik Mastodon Lists (`GET/POST /api/v1/lists`):
#    - Membaca rekod akaun komuniti daripada `data/ps2_mastodon_community_discovery.db`
#      secara BACA-SAHAJA (`?mode=ro`) hasil enjin M22.
#    - Menyusun pengikut mengikut kategori ke dalam senarai rasmi Mastodon
#      (`Rakan Komuniti Malaysia` & `Komuniti Retro & PS2`) secara berperingkat.
# 2. Penapisan Visual M07 OCR (`384px`) & Penilaian Kualiti 4B Stateless:
#    - Mengimbas suapan garis masa senarai (`GET /api/v1/timelines/list/:id`),
#      menapis hantaran asli segar (<= 36 jam), menyemak lampiran gambar melalui
#      M07 OCR (`384px`, `2500` tok, `no_thinking`, `1` gambar/sesi) lalu menyahmuat
#      VLM sebelum memuatkan model teks 4B (`n_ctx=8192`, `5000` tok thinking,
#      `llm.reset()`, Mood 1 `temp=0.30`).
# 3. Auto-Boost Organik (1-2 Boost Sahaja Sehari) & Pengasingan DB (< 26 MB):
#    - Melaksanakan `reblog` & `favourite` pada 1-2 hantaran paling berkualiti.
#    - Baca & Tulis eksklusif ke `data/ps2_mastodon_list_boosts.db` (< 26 MB)
#      serta kunci dedup 60 hari pada 10-akaun Upstash Redis (`F03`).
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
# 1. KONFIGURASI LALUAN, HAD & PENALAAN MODEL 4B STATELESS (M27)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
OCR_WORK_DIR: Path = TEMP_DIR / "m27_m07_ocr_work"

# Pangkalan Data Eksklusif M27 (Baca & Tulis Sahaja, Auto-Split < 26 MB)
LIST_BOOSTS_DB_PATH: Path = DATA_DIR / "ps2_mastodon_list_boosts.db"

# Pangkalan Data M22 (Baca Sahaja ?mode=ro)
DISCOVERY_DB_RO_PATH: Path = DATA_DIR / "ps2_mastodon_community_discovery.db"
LAST_REPORT_JSON: Path = TEMP_DIR / "m27_last_list_booster_report.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M27_PROMPTS_TXT: Path = PROMPTS_DIR / "m27_list_booster_prompts_bm.txt"
M27_LISTS_TXT: Path = PROMPTS_DIR / "m27_list_definitions.txt"
M27_FILTERS_TXT: Path = PROMPTS_DIR / "m27_booster_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

DEFAULT_SYNC_LIMIT: int = 10
DEFAULT_BOOST_LIMIT: int = 2
MAX_POST_AGE_HOURS: float = 36.0
AUTHOR_BOOST_COOLDOWN_DAYS: int = 7
EXACT_COOLDOWN_DAYS: int = 60
DB_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

M27_N_CTX: int = 8192
M27_THINKING_MAX_TOKENS: int = 5000
OCR_MAX_DIM: int = 384

# Mood 1 (Fakta / Penilaian Ketat) untuk penilaian kurator
M27_EVAL_MOOD: Dict[str, Any] = {
    "code": "M1_KURATOR_KETAT",
    "temperature": 0.30,
    "top_p": 0.80,
    "top_k": 25,
    "repeat_penalty": 1.12,
}

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`m27_list_booster_prompts_bm.txt`, `m27_list_definitions.txt`, `m27_booster_filters_guard.txt`)
# ==============================================================================
def load_m27_prompts_txt() -> str:
    lines: List[str] = []
    sec = ""
    if M27_PROMPTS_TXT.exists():
        for raw in M27_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                if "[EVAL_SYSTEM_PROMPT]" in s.upper():
                    sec = "EVAL"
                continue
            if sec == "EVAL":
                lines.append(raw)
    joined = "\n".join(lines).strip()
    return joined or (
        "Anda ialah kurator halaman Mastodon 'PS2 Retro Nostalgia'. Nilai sama ada hantaran ini positif, "
        "selamat, dan sesuai di-Boost untuk komuniti retro PS2 atau komuniti Malaysia. Balas JSON sahaja."
    )


def load_m27_lists_txt() -> Dict[str, Any]:
    lists_cfg: List[Dict[str, Any]] = []
    my_hints: List[str] = []
    retro_hints: List[str] = []
    sec = ""

    if M27_LISTS_TXT.exists():
        for raw in M27_LISTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[MASTODON_LISTS]" in up:
                    sec = "LISTS"
                elif "[SYNCED_LIVE_MY_HINTS]" in up:
                    sec = "MY_H"
                elif "[SYNCED_LIVE_RETRO_HINTS]" in up:
                    sec = "RETRO_H"
                continue

            if sec == "LISTS" and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 4:
                    tiers = [t.strip() for t in parts[2].split(",") if t.strip()]
                    lists_cfg.append(
                        {
                            "list_key": parts[0],
                            "title": parts[1],
                            "tiers": tiers,
                            "replies_policy": parts[3] or "home",
                        }
                    )
            elif sec == "MY_H":
                my_hints.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "RETRO_H":
                retro_hints.extend([x.strip().lower() for x in s.split(",") if x.strip()])

    if not lists_cfg:
        lists_cfg = [
            {
                "list_key": "LIST_MY_COMMUNITY",
                "title": "Rakan Komuniti Malaysia",
                "tiers": ["TIER_1_MELAYU", "TIER_2_MALAYSIA"],
                "replies_policy": "home",
            },
            {
                "list_key": "LIST_RETRO_GAMING",
                "title": "Komuniti Retro & PS2",
                "tiers": ["TIER_3_INDONESIA", "TIER_4_INTERNATIONAL"],
                "replies_policy": "home",
            },
        ]

    return {
        "lists": lists_cfg,
        "my_hints": my_hints or ["malaysia", "korang", "geng", ".my"],
        "retro_hints": retro_hints or ["ps2", "playstation", "retro", "crt", "opl"],
    }


def load_m27_filters_txt() -> Dict[str, Any]:
    reject_tokens: List[str] = []
    priority_tokens: List[str] = []
    sec = ""

    if M27_FILTERS_TXT.exists():
        for raw in M27_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[REJECT_SENSITIVE_AND_SPAM]" in up:
                    sec = "REJECT"
                elif "[BOOST_PRIORITY_KEYWORDS]" in up:
                    sec = "PRIO"
                continue
            items = [x.strip().lower() for x in s.split(",") if x.strip()]
            if sec == "REJECT":
                reject_tokens.extend(items)
            elif sec == "PRIO":
                priority_tokens.extend(items)

    rej_src = list(dict.fromkeys(reject_tokens or ["politik", "meninggal", "kemalangan", "slot", "gacor", "nsfw", "porn"]))
    prio_src = list(dict.fromkeys(priority_tokens or ["ps2", "playstation 2", "retrogaming", "opl", "malaysia"]))

    return {
        "re_reject": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in rej_src) + r")\b", re.IGNORECASE),
        "re_priority": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in prio_src) + r")\b", re.IGNORECASE),
    }


FILTERS_GUARD = load_m27_filters_txt()


# ==============================================================================
# 3. PANGKALAN DATA EKSKLUSIF M27 (`< 26 MB`) & BACA-SAHAJA M22 (`?mode=ro`)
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


class MastodonListBoosterStore:
    """
    - Baca & Tulis: `data/ps2_mastodon_list_boosts.db` sahaja (Auto-Split < 26 MB).
    - Baca Sahaja (?mode=ro): `data/ps2_mastodon_community_discovery.db` (rekod M22).
    - Redis 10 Akaun: `ps2art_redis` (`F03_scraper_redis_sharded.py`).
    """

    def __init__(self, db_path: Path = LIST_BOOSTS_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS list_memberships (
                    account_id TEXT NOT NULL,
                    list_key TEXT NOT NULL,
                    list_id TEXT NOT NULL,
                    acct TEXT NOT NULL,
                    source_tier TEXT DEFAULT '',
                    synced_at_iso TEXT NOT NULL,
                    PRIMARY KEY (account_id, list_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS boosted_statuses (
                    status_id TEXT PRIMARY KEY,
                    status_sha256 TEXT NOT NULL,
                    list_key TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    author_acct TEXT NOT NULL,
                    post_url TEXT DEFAULT '',
                    post_text TEXT DEFAULT '',
                    ocr_summary TEXT DEFAULT '',
                    ai_score INTEGER DEFAULT 0,
                    ai_reason TEXT DEFAULT '',
                    boosted_epoch INTEGER NOT NULL,
                    boosted_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m27_boost_epoch ON boosted_statuses(boosted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m27_boost_author ON boosted_statuses(author_id, boosted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m27_boost_sha ON boosted_statuses(status_sha256)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.commit()
        finally:
            conn.close()
        if self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            _clean_wal(self.db_path)
            return

        existing = sorted(DATA_DIR.glob("ps2_mastodon_list_boosts_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_list_boosts_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM boosted_statuses").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM boosted_statuses ORDER BY boosted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(boosted_statuses)").fetchall()]
                sql_ins = f"INSERT OR IGNORE INTO boosted_statuses ({', '.join(cols)}) VALUES ({', '.join(['?']*len(cols))})"
                del_ids: List[Tuple[str]] = [(str(r[0]),) for r in rows]
                for r in rows:
                    dst.execute(sql_ins, list(r))
                dst.commit()
                src.executemany("DELETE FROM boosted_statuses WHERE status_id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_list_boosts_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_synced_account_ids(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT DISTINCT account_id FROM list_memberships").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def save_list_membership(
        self,
        *,
        account_id: str,
        list_key: str,
        list_id: str,
        acct: str,
        source_tier: str,
        synced_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO list_memberships (
                    account_id, list_key, list_id, acct, source_tier, synced_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (account_id, list_key, list_id, acct, source_tier, synced_at_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_boosted_guards(self, now_epoch: int) -> Tuple[Set[str], Set[str], Set[str]]:
        author_cutoff = now_epoch - (AUTHOR_BOOST_COOLDOWN_DAYS * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            s_rows = conn.execute("SELECT status_id, status_sha256 FROM boosted_statuses").fetchall()
            boosted_ids = {str(r[0]) for r in s_rows if r and r[0]}
            boosted_shas = {str(r[1]) for r in s_rows if r and r[1]}
            a_rows = conn.execute(
                "SELECT DISTINCT author_id FROM boosted_statuses WHERE boosted_epoch >= ?",
                (author_cutoff,),
            ).fetchall()
            recent_authors = {str(r[0]) for r in a_rows if r and r[0]}
            return boosted_ids, boosted_shas, recent_authors
        finally:
            conn.close()

    def save_boosted_status(self, rec: Dict[str, Any], dry_run: bool = False) -> None:
        if dry_run:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO boosted_statuses (
                    status_id, status_sha256, list_key, author_id, author_acct,
                    post_url, post_text, ocr_summary, ai_score, ai_reason,
                    boosted_epoch, boosted_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["status_id"],
                    rec["status_sha256"],
                    rec["list_key"],
                    rec["author_id"],
                    rec["author_acct"],
                    rec["post_url"],
                    rec["post_text"],
                    rec["ocr_summary"],
                    int(rec["ai_score"]),
                    rec["ai_reason"],
                    int(rec["boosted_epoch"]),
                    rec["boosted_at_iso"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            ps2art_redis.mark_dedup_fingerprint(
                f"m27_boost:{rec['status_id']}",
                post_uid=f"m27_{rec['boosted_epoch']}",
                ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            ps2art_redis.mark_dedup_fingerprint(
                f"m27_sha:{rec['status_sha256']}",
                post_uid=f"m27_{rec['boosted_epoch']}",
                ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
        except Exception:
            pass

    def load_unsynced_m22_accounts_readonly(
        self,
        already_synced_ids: Set[str],
        lists_bundle: Dict[str, Any],
        max_fetch: int = 40,
    ) -> List[Dict[str, str]]:
        """Membaca data/ps2_mastodon_community_discovery.db secara BACA-SAHAJA (?mode=ro)."""
        if not DISCOVERY_DB_RO_PATH.exists():
            return []

        ro_uri = f"file:{DISCOVERY_DB_RO_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT account_id, acct, tier, followed_at_iso
                FROM followed_accounts
                ORDER BY CASE WHEN tier != 'SYNCED_LIVE' THEN 0 ELSE 1 END, followed_at_iso DESC
                LIMIT 300
                """
            ).fetchall()

            liked_text_by_author: Dict[str, str] = {}
            try:
                l_rows = conn.execute(
                    "SELECT author_id, post_text FROM liked_posts LIMIT 300"
                ).fetchall()
                for lr in l_rows:
                    aid_l = str(lr["author_id"] or "")
                    if aid_l and aid_l not in liked_text_by_author:
                        liked_text_by_author[aid_l] = str(lr["post_text"] or "")
            except Exception:
                pass
        finally:
            conn.close()

        my_hints: List[str] = cast(List[str], lists_bundle["my_hints"])
        retro_hints: List[str] = cast(List[str], lists_bundle["retro_hints"])
        tier_to_list_key: Dict[str, str] = {}
        for lcfg in cast(List[Dict[str, Any]], lists_bundle["lists"]):
            for t in cast(List[str], lcfg["tiers"]):
                tier_to_list_key[t] = str(lcfg["list_key"])

        out: List[Dict[str, str]] = []
        for r in rows:
            aid = str(r["account_id"] or "").strip()
            acct = str(r["acct"] or "").strip()
            tier = str(r["tier"] or "").strip()
            if not aid or not acct or aid in already_synced_ids:
                continue

            target_list_key = tier_to_list_key.get(tier, "")
            if not target_list_key and tier == "SYNCED_LIVE":
                sample_blob = f"{acct} {liked_text_by_author.get(aid, '')}".lower()
                if any(h in sample_blob for h in my_hints):
                    target_list_key = "LIST_MY_COMMUNITY"
                elif any(h in sample_blob for h in retro_hints):
                    target_list_key = "LIST_RETRO_GAMING"
                else:
                    target_list_key = "LIST_RETRO_GAMING"

            if target_list_key:
                out.append(
                    {
                        "account_id": aid,
                        "acct": acct,
                        "tier": tier,
                        "list_key": target_list_key,
                    }
                )
            if len(out) >= max_fetch:
                break

        return out


# ==============================================================================
# 4. KLIEN REST API MASTODON (LISTS MANAGEMENT, TIMELINE & REBLOG/BOOST)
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


def strip_html_tags(raw_html: str) -> str:
    if not raw_html:
        return ""
    txt = re.sub(r"<br\s*/?>", " ", raw_html, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def _parse_iso_age_hours(iso_str: str, now_utc: datetime) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    except Exception:
        return None


class MastodonListBoosterClient:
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

    def verify_account(self) -> None:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = cast(Dict[str, Any], resp.json())
        self.my_id = str(acc.get("id") or "")
        host = urlparse(self.base_url).netloc
        self.my_acct = f"@{acc.get('username', '')}@{host}"

    def ensure_curated_lists(
        self,
        list_defs: List[Dict[str, Any]],
        dry_run: bool = False,
    ) -> Dict[str, Dict[str, str]]:
        """Menyemak atau mencipta Mastodon Lists dan memulangkan peta list_key -> {id, title}."""
        existing_by_title: Dict[str, str] = {}
        try:
            r = requests.get(f"{self.base_url}/api/v1/lists", headers=self.headers, timeout=20)
            if r.status_code == 200 and isinstance(r.json(), list):
                for item in cast(List[Dict[str, Any]], r.json()):
                    t = str(item.get("title") or "").strip()
                    lid = str(item.get("id") or "").strip()
                    if t and lid:
                        existing_by_title[t.lower()] = lid
        except Exception:
            pass

        resolved: Dict[str, Dict[str, str]] = {}
        for ldef in list_defs:
            l_key = str(ldef["list_key"])
            title = str(ldef["title"])
            replies_policy = str(ldef.get("replies_policy") or "home")
            found_id = existing_by_title.get(title.lower(), "")

            if not found_id and not dry_run:
                try:
                    cr = requests.post(
                        f"{self.base_url}/api/v1/lists",
                        headers={**self.headers, "Content-Type": "application/json"},
                        json={"title": title, "replies_policy": replies_policy},
                        timeout=20,
                    )
                    if cr.status_code == 200:
                        found_id = str(cast(Dict[str, Any], cr.json()).get("id") or "")
                except Exception:
                    pass

            resolved[l_key] = {
                "id": found_id or f"DRY_RUN_{l_key}",
                "title": title,
            }
        return resolved

    def fetch_live_following_and_followers(self) -> Tuple[List[Dict[str, str]], Set[str]]:
        """Menarik senarai sah following & followers terus dari Mastodon API."""
        if not self.my_id:
            return [], set()
        accounts_out: List[Dict[str, str]] = []
        follower_ids: Set[str] = set()
        seen_ids: Set[str] = set()

        for ep, is_fol in (
            (f"{self.base_url}/api/v1/accounts/{self.my_id}/followers?limit=80", True),
            (f"{self.base_url}/api/v1/accounts/{self.my_id}/following?limit=80", False),
        ):
            next_url: Optional[str] = ep
            for _ in range(5):
                if not next_url:
                    break
                try:
                    r = requests.get(next_url, headers=self.headers, timeout=20)
                    if r.status_code != 200 or not isinstance(r.json(), list):
                        break
                    for acc in cast(List[Dict[str, Any]], r.json()):
                        aid = str(acc.get("id") or "").strip()
                        acct = str(acc.get("acct") or "").strip()
                        if not aid or not acct or aid == self.my_id:
                            continue
                        if is_fol:
                            follower_ids.add(aid)
                        if aid not in seen_ids:
                            seen_ids.add(aid)
                            note = strip_html_tags(str(acc.get("note") or ""))
                            disp = strip_html_tags(str(acc.get("display_name") or ""))
                            accounts_out.append(
                                {
                                    "account_id": aid,
                                    "acct": acct,
                                    "bio_blob": f"{acct} {disp} {note}".lower(),
                                }
                            )
                    link_hdr = r.headers.get("Link") or ""
                    m_next = re.search(r'<([^>]+)>;\s*rel="next"', link_hdr)
                    next_url = m_next.group(1) if m_next else None
                except Exception:
                    break
        return accounts_out, follower_ids

    def filter_confirmed_following_ids(self, account_ids: List[str]) -> Set[str]:
        """Mengesahkan ID yang benar-benar berstatus following=True pada pelayan Mastodon."""
        confirmed: Set[str] = set()
        unique_ids = [aid for aid in dict.fromkeys(account_ids) if aid]
        for i in range(0, len(unique_ids), 40):
            chunk = unique_ids[i : i + 40]
            try:
                r = requests.get(
                    f"{self.base_url}/api/v1/accounts/relationships",
                    headers=self.headers,
                    params=[("id[]", aid) for aid in chunk],
                    timeout=20,
                )
                if r.status_code == 200 and isinstance(r.json(), list):
                    for rel in cast(List[Dict[str, Any]], r.json()):
                        if isinstance(rel, dict) and bool(rel.get("following")) and rel.get("id"):
                            confirmed.add(str(rel["id"]))
            except Exception:
                continue
        return confirmed

    def add_account_to_list(self, list_id: str, account_id: str) -> bool:
        if not list_id or list_id.startswith("DRY_RUN_") or not account_id:
            return False
        try:
            r = requests.post(
                f"{self.base_url}/api/v1/lists/{list_id}/accounts",
                headers={**self.headers, "Content-Type": "application/json"},
                json={"account_ids": [account_id]},
                timeout=20,
            )
            return r.status_code in (200, 201)
        except Exception:
            return False

    def fetch_list_timeline_candidates(
        self,
        *,
        list_key: str,
        list_id: str,
        boosted_ids: Set[str],
        boosted_shas: Set[str],
        recent_authors: Set[str],
    ) -> List[Dict[str, Any]]:
        if not list_id or list_id.startswith("DRY_RUN_"):
            return []
        try:
            r = requests.get(
                f"{self.base_url}/api/v1/timelines/list/{list_id}",
                headers=self.headers,
                params={"limit": 30},
                timeout=20,
            )
            if r.status_code != 200 or not isinstance(r.json(), list):
                return []
            statuses = cast(List[Dict[str, Any]], r.json())
        except Exception:
            return []

        now_utc = datetime.now(timezone.utc)
        out: List[Dict[str, Any]] = []

        for st in statuses:
            if not isinstance(st, dict):
                continue
            if st.get("reblog") is not None or st.get("in_reply_to_id") is not None:
                continue
            if bool(st.get("sensitive")) or bool(st.get("reblogged")):
                continue

            sid = str(st.get("id") or "")
            acc = cast(Dict[str, Any], st.get("account") or {})
            aid = str(acc.get("id") or "")
            acct = str(acc.get("acct") or "")
            if not sid or not aid or aid == self.my_id:
                continue
            if bool(acc.get("bot")) or bool(acc.get("locked")):
                continue
            if sid in boosted_ids or aid in recent_authors:
                continue

            age_h = _parse_iso_age_hours(str(st.get("created_at") or ""), now_utc)
            if age_h is None or age_h < 0 or age_h > MAX_POST_AGE_HOURS:
                continue

            txt = strip_html_tags(str(st.get("content") or ""))
            if len(txt) < 25 or _RE_FOREIGN_SCRIPTS.search(txt):
                continue
            if FILTERS_GUARD["re_reject"].search(f"{acct} {txt}"):
                continue

            sha = hashlib.sha256(f"{aid}:{txt.lower()}".encode("utf-8", errors="ignore")).hexdigest()
            if sha in boosted_shas:
                continue
            try:
                dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m27_boost:{sid}")
                if dup_r:
                    continue
            except Exception:
                pass

            img_urls: List[str] = []
            for att in cast(List[Any], st.get("media_attachments") or []):
                if isinstance(att, dict) and str(att.get("type") or "") == "image":
                    u_img = str(att.get("preview_url") or att.get("url") or "").strip()
                    if u_img.startswith("http") and len(img_urls) < 1:
                        img_urls.append(u_img)

            prio_hits = len(FILTERS_GUARD["re_priority"].findall(txt))
            eng = int(st.get("favourites_count") or 0) + (int(st.get("reblogs_count") or 0) * 2)
            pre_score = (prio_hits * 15) + min(20, eng * 2) + (10 if img_urls else 0)

            out.append(
                {
                    "status_id": sid,
                    "status_sha256": sha,
                    "list_key": list_key,
                    "author_id": aid,
                    "author_acct": acct,
                    "post_url": str(st.get("url") or st.get("uri") or ""),
                    "post_text": txt[:650],
                    "age_hours": round(age_h, 1),
                    "image_urls": img_urls,
                    "ocr_summary": "",
                    "pre_score": pre_score,
                }
            )

        out.sort(key=lambda x: (-int(x["pre_score"]), float(x["age_hours"])))
        return out

    def reblog_and_favourite(self, status_id: str) -> str:
        r_fav = requests.post(
            f"{self.base_url}/api/v1/statuses/{status_id}/favourite",
            headers=self.headers,
            timeout=20,
        )
        r_fav.raise_for_status()
        time.sleep(0.8)
        r_reb = requests.post(
            f"{self.base_url}/api/v1/statuses/{status_id}/reblog",
            headers=self.headers,
            json={"visibility": "public"},
            timeout=20,
        )
        r_reb.raise_for_status()
        return str(cast(Dict[str, Any], r_reb.json()).get("url") or "")


# ==============================================================================
# 5. SEMAKAN VISUAL M07 OCR (`384px`) & PENILAIAN MODEL 4B STATELESS
# ==============================================================================
def run_m07_ocr_screen(candidates: List[Dict[str, Any]], max_scan: int = 6) -> Tuple[List[Dict[str, Any]], int]:
    OCR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    setattr(m07_mod, "M07_IMAGE_MAX_DIM", OCR_MAX_DIM)
    safe: List[Dict[str, Any]] = []
    vlm_calls = 0

    try:
        for idx, item in enumerate(candidates, 1):
            imgs = list(cast(List[str], item.get("image_urls") or []))
            if not imgs or len(safe) >= max_scan:
                safe.append(item)
                continue

            sub_dir = OCR_WORK_DIR / f"m27_{idx:02d}"
            ocr_out = mastodon_vision_ocr.analyze_images_up_to_2(
                image_sources=imgs[:1],
                topic_hint=str(item.get("post_text") or "")[:220],
                temp_work_dir=sub_dir,
                auto_unload=False,
            )
            shutil.rmtree(sub_dir, ignore_errors=True)
            vlm_calls += int(ocr_out.get("vlm_calls") or 0)

            ocr_sum = str(ocr_out.get("ocr_summary") or "").strip()
            if ocr_sum and FILTERS_GUARD["re_reject"].search(ocr_sum):
                console.print(f"  [yellow]🚫 Gugur pos @{item['author_acct']} (Visual sensitif M07 OCR)[/yellow]")
                continue
            item["ocr_summary"] = ocr_sum
            safe.append(item)
    finally:
        try:
            mastodon_vision_ocr.unload()
        except Exception:
            pass
        shutil.rmtree(OCR_WORK_DIR, ignore_errors=True)

    return safe, vlm_calls


def load_qwen_text_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M27_N_CTX})...[/cyan]")
        return Llama(
            model_path=str(model_path),
            n_ctx=M27_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M27_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _strip_reasoning_think_block(raw_text: str) -> str:
    txt = raw_text or ""
    if "</think>" in txt.lower():
        txt = re.split(r"</think>", txt, flags=re.IGNORECASE)[-1]
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", txt, flags=re.IGNORECASE)
    return txt.strip()


def evaluate_post_for_boost_stateless(
    llm: Any,
    sys_prompt: str,
    item: Dict[str, Any],
) -> Tuple[bool, int, str]:
    llm.reset()
    ocr_line = f"\nBacaan Visual Gambar (M07 OCR 384px): {item['ocr_summary']}" if item.get("ocr_summary") else ""
    usr_prompt = (
        f"SENARAI MASTODON: {item['list_key']}\n"
        f"PENULIS: @{item['author_acct']}\n"
        f"TEKS HANTARAN PENUH:\n{item['post_text']}{ocr_line}\n\n"
        "(Fikirkan kesesuaian kandungan ini dalam <think>...</think>, kemudian tulis JSON penilaian sahaja selepas </think>.)"
    )
    call_kwargs: Dict[str, Any] = {
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": usr_prompt},
        ],
        "temperature": float(M27_EVAL_MOOD["temperature"]),
        "top_p": float(M27_EVAL_MOOD["top_p"]),
        "top_k": int(M27_EVAL_MOOD["top_k"]),
        "repeat_penalty": float(M27_EVAL_MOOD["repeat_penalty"]),
        "max_tokens": M27_THINKING_MAX_TOKENS,
    }
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    try:
        resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
    except TypeError:
        resp = _chat_fn(**call_kwargs)

    raw_out = str(resp["choices"][0]["message"].get("content") or "")
    cleaned = _strip_reasoning_think_block(raw_out)
    cleaned = re.sub(r"```(?:json)?|```", "", cleaned, flags=re.IGNORECASE).strip()

    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            approve = bool(obj.get("approve", False))
            score = int(obj.get("score") or 0)
            reason = str(obj.get("reason") or "Lulus semakan kurator.").strip()
            return (approve and score >= 7), score, reason
        except Exception:
            pass

    return False, 0, "Format JSON penilaian tidak sah."


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`M27`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="M27: Pengurus Mastodon Lists & Auto-Boost Komuniti (1-2 Boost/Hari + M22 RO + M07 OCR)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi penyelarasan Lists & Boost tanpa tindakan sebenar.")
    parser.add_argument("--sync-limit", type=int, default=DEFAULT_SYNC_LIMIT, help="Bilangan akaun baharu disegerak ke Lists (lalai: 10).")
    parser.add_argument("--boost-limit", type=int, default=DEFAULT_BOOST_LIMIT, help="Bilangan maksimum hantaran di-Boost (1-2, lalai: 2).")
    args = parser.parse_args()

    t_start = time.time()
    sync_quota = max(1, min(30, int(args.sync_limit)))
    boost_quota = max(1, min(3, int(args.boost_limit)))

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m27_mastodon_list_booster_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses M27 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = MastodonListBoosterStore(LIST_BOOSTS_DB_PATH)
        sys_eval_prompt = load_m27_prompts_txt()
        lists_bundle = load_m27_lists_txt()

        client = MastodonListBoosterClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        client.verify_account()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PENGURUS MASTODON LISTS & AUTO-BOOST (M27)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE MASTODON'} | Akaun: {client.my_acct}\n"
                f"Sasaran: Segerak <= {sync_quota} Akaun ke Lists & Boost 1-{boost_quota} Hantaran Berkualiti | "
                f"DB: {LIST_BOOSTS_DB_PATH.name} (<26MB)[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pastikan Mastodon Lists rasmi wujud & segerak akaun daripada rekod M22 (?mode=ro)
        resolved_lists = client.ensure_curated_lists(
            cast(List[Dict[str, Any]], lists_bundle["lists"]),
            dry_run=args.dry_run,
        )
        synced_ids = store.get_synced_account_ids()
        unsynced_accounts = store.load_unsynced_m22_accounts_readonly(
            already_synced_ids=synced_ids,
            lists_bundle=lists_bundle,
            max_fetch=120,
        )
        live_accs, follower_ids = client.fetch_live_following_and_followers()
        existing_cand_ids = {x["account_id"] for x in unsynced_accounts}
        my_hints_l = [str(x).lower() for x in cast(List[str], lists_bundle["my_hints"])]
        for l_acc in live_accs:
            aid_l = l_acc["account_id"]
            if aid_l in synced_ids or aid_l in existing_cand_ids:
                continue
            blob = l_acc.get("bio_blob", "")
            l_key = "LIST_MY_COMMUNITY" if any(h in blob for h in my_hints_l) else "LIST_RETRO_GAMING"
            unsynced_accounts.append(
                {
                    "account_id": aid_l,
                    "acct": l_acc["acct"],
                    "tier": "FOLLOWER_PRIORITY" if aid_l in follower_ids else "SYNCED_LIVE",
                    "list_key": l_key,
                }
            )

        confirmed_following = client.filter_confirmed_following_ids([x["account_id"] for x in unsynced_accounts])
        unsynced_accounts = [x for x in unsynced_accounts if x["account_id"] in confirmed_following]
        unsynced_accounts.sort(key=lambda x: 0 if x["account_id"] in follower_ids else 1)

        synced_now: List[Dict[str, str]] = []
        for acc_item in unsynced_accounts:
            if len(synced_now) >= sync_quota:
                break
            l_key = acc_item["list_key"]
            l_info = resolved_lists.get(l_key)
            if not l_info:
                continue

            ok_add = True
            if not args.dry_run:
                ok_add = client.add_account_to_list(l_info["id"], acc_item["account_id"])
                if ok_add:
                    store.save_list_membership(
                        account_id=acc_item["account_id"],
                        list_key=l_key,
                        list_id=l_info["id"],
                        acct=acc_item["acct"],
                        source_tier=acc_item["tier"],
                        synced_at_iso=now_myt.isoformat(),
                    )
                time.sleep(0.5)

            if ok_add:
                synced_now.append(
                    {
                        "acct": f"@{acc_item['acct']}",
                        "list_title": l_info["title"],
                        "tier": acc_item["tier"],
                    }
                )

        console.print(
            f"[cyan]📋 Penyelarasan Mastodon Lists: {len(synced_now)}/{sync_quota} akaun baharu disusun "
            f"({', '.join(v['title'] for v in resolved_lists.values())}).[/cyan]"
        )

        # 2. Tarik suapan daripada Mastodon Lists & imbas M07 OCR (384px)
        boosted_ids, boosted_shas, recent_authors = store.get_boosted_guards(now_epoch)
        raw_candidates: List[Dict[str, Any]] = []
        for l_key, l_info in resolved_lists.items():
            items = client.fetch_list_timeline_candidates(
                list_key=l_key,
                list_id=l_info["id"],
                boosted_ids=boosted_ids,
                boosted_shas=boosted_shas,
                recent_authors=recent_authors,
            )
            raw_candidates.extend(items)

        for rc in raw_candidates:
            if str(rc.get("author_id") or "") in follower_ids:
                rc["pre_score"] = int(rc["pre_score"]) + 40
        raw_candidates.sort(key=lambda x: (-int(x["pre_score"]), float(x["age_hours"])))
        screened_candidates, ocr_calls = run_m07_ocr_screen(raw_candidates[:10], max_scan=6)

        # 3. Nilai kualiti dengan Qwen3.5-4B Stateless & Boost 1-2 hantaran terbaik
        boosted_rows: List[Dict[str, Any]] = []
        if screened_candidates:
            llm = load_qwen_text_llm()
            try:
                for cand in screened_candidates[:6]:
                    if len(boosted_rows) >= boost_quota:
                        break
                    if str(cand["author_id"]) in recent_authors:
                        continue

                    ok_eval, ai_score, ai_reason = evaluate_post_for_boost_stateless(
                        llm=llm,
                        sys_prompt=sys_eval_prompt,
                        item=cand,
                    )
                    if not ok_eval:
                        console.print(
                            f"  [dim]⏭️ Langkau @{cand['author_acct']} (Skor {ai_score}/10: {ai_reason})[/dim]"
                        )
                        continue

                    reblog_url = "DRY_RUN"
                    if not args.dry_run:
                        try:
                            reblog_url = client.reblog_and_favourite(str(cand["status_id"]))
                        except Exception as b_err:
                            console.print(f"  [yellow]⚠️ Gagal boost @{cand['author_acct']}: {b_err}[/yellow]")
                            continue

                    rec = {
                        "status_id": str(cand["status_id"]),
                        "status_sha256": str(cand["status_sha256"]),
                        "list_key": str(cand["list_key"]),
                        "author_id": str(cand["author_id"]),
                        "author_acct": str(cand["author_acct"]),
                        "post_url": str(cand["post_url"]),
                        "post_text": str(cand["post_text"]),
                        "ocr_summary": str(cand.get("ocr_summary") or ""),
                        "ai_score": ai_score,
                        "ai_reason": ai_reason,
                        "boosted_epoch": now_epoch,
                        "boosted_at_iso": now_myt.isoformat(),
                    }
                    store.save_boosted_status(rec, dry_run=args.dry_run)
                    recent_authors.add(str(cand["author_id"]))
                    boosted_rows.append(
                        {
                            "acct": f"@{cand['author_acct']}",
                            "list_key": str(cand["list_key"]),
                            "score": f"{ai_score}/10",
                            "reason": ai_reason,
                            "post_url": str(cand["post_url"]) or reblog_url,
                            "snippet": str(cand["post_text"])[:110],
                        }
                    )
                    console.print(
                        f"  [green]🔁 [{len(boosted_rows)}/{boost_quota}] BOOST @{cand['author_acct']} "
                        f"({ai_score}/10):[/green] {str(cand['post_text'])[:95]}..."
                    )
                    if not args.dry_run and len(boosted_rows) < boost_quota:
                        time.sleep(3.0)
            finally:
                try:
                    if hasattr(llm, "close"):
                        llm.close()
                except Exception:
                    pass
                del llm
                gc.collect()
        else:
            console.print("[dim]ℹ️ Tiada hantaran baharu layak dalam garis masa Mastodon Lists pada sesi ini.[/dim]")

        tbl = Table(
            title=f"Laporan Mastodon Lists & Auto-Boost (M27) :: {len(boosted_rows)}/{boost_quota} Boost",
            box=box.ROUNDED,
            header_style="bold green",
        )
        tbl.add_column("Akaun", style="cyan")
        tbl.add_column("Senarai", style="yellow")
        tbl.add_column("Skor AI", style="magenta")
        tbl.add_column("Catatan Kurator & Petikan", style="white")
        for b in boosted_rows:
            tbl.add_row(b["acct"], b["list_key"], b["score"], f"{b['reason']} | {b['snippet']}")
        console.print(tbl)

        elapsed = round(time.time() - t_start, 2)
        report = {
            "status": "DRY_RUN" if args.dry_run else "COMPLETED",
            "run_at_iso": now_myt.isoformat(),
            "account": client.my_acct,
            "lists_synced_count": len(synced_now),
            "lists_synced_items": synced_now,
            "ocr_vlm_calls": ocr_calls,
            "boosted_count": len(boosted_rows),
            "boosted_items": boosted_rows,
            "elapsed_sec": elapsed,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Masa siap: {elapsed}s | Laporan JSON: {LAST_REPORT_JSON}[/dim]")

    finally:
        if lock_token:
            ps2art_redis.release_lock("m27_mastodon_list_booster_lock", lock_token)


if __name__ == "__main__":
    main()
