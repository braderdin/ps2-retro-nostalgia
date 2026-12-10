#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN GALERI UNSPLASH PERSONA MASTODON (M19)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M19_mastodon_unsplash_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Penarikan 1-4 Gambar Unsplash Pelbagai Kategori (`M18` + `m19_unsplash_categories.txt`):
#    - 18 kategori kurasi & 150+ kata kunci carian, dengan penapis wajah 2-lapisan
#      (metadata + OpenCV + VLM OCR) serta penggantian pintar daripada `reserve_candidates`.
# 2. OCR Visual Stateless (`M07_mastodon_vision_ocr.py`):
#    - Resolusi `384px`, had `2500` token, mod `no_thinking`, `1` gambar per proses
#      (`llm.reset()`), diikuti `unload()` VLM sebelum memuatkan model teks.
#    - Keseluruhan catatan OCR mengikut urutan galeri (`Gambar 1` -> `Gambar N`)
#      disuap penuh kepada LLM teks tanpa pemotongan.
# 3. Penyelarasan Masa Malaysia (MYT) + 4 Mood Penalaan Stabil (`temp=0.30-0.52`):
#    - Inferens Model 4B Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`).
#    - Menyertakan kredit rasmi Unsplash berserta nama jurugambar dalam kapsyen
#      dan alt-text media Mastodon.
# 4. Pengasingan Pangkalan Data & Redis:
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_mastodon_unsplash_history.db` (< 26 MB).
#    - Semua `.db` lain (`ps2_shopee_products.db`, dll.) dibuka secara READ-ONLY (`?mode=ro`).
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
import importlib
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
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS F01, F03 (10-AKAUN REDIS), M07 (OCR) & M18 (UNSPLASH)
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
m18_mod: Any = _load_module("M18_mastodon_unsplash_fetcher", CURRENT_DIR / "M18_mastodon_unsplash_fetcher.py")

ps2art_redis: Any = getattr(f03, "ps2art_redis")
mastodon_vision_ocr: Any = getattr(m07_mod, "mastodon_vision_ocr")

# ==============================================================================
# KONFIGURASI PENALAAN M19
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "m19_unsplash_run"

# Pangkalan Data Eksklusif M19 (Baca & Tulis)
M19_UNSPLASH_DB_PATH: Path = DATA_DIR / "ps2_mastodon_unsplash_history.db"
# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SHOPEE_DB_RO_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

OCR_LEDGER_JSON: Path = TEMP_DIR / "m19_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m19_last_mastodon_unsplash.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M19_CATEGORIES_TXT: Path = PROMPTS_DIR / "m19_unsplash_categories.txt"
M19_PROMPTS_TXT: Path = PROMPTS_DIR / "m19_prompts_bm.txt"
M19_FILTERS_TXT: Path = PROMPTS_DIR / "m19_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

MAX_FACE_REPLACEMENT_ROUNDS: int = 2
OCR_MAX_DIM: int = 384
OCR_MAX_TOKENS: int = 2500

M19_N_CTX: int = 8192
M19_THINKING_MAX_TOKENS: int = 5000

STORY_EXACT_COOLDOWN_DAYS: int = 180
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

# 4 Mood Penalaan Stabil untuk Text-Only (temp=0.30 hingga 0.52)
M19_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATI_VISUAL",
        "label": "Mood 1 :: Pemerhatian Struktur & Cahaya",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": "Fokus pada komposisi objek, pencahayaan, dan suasana sebenar yang kelihatan dalam setiap gambar galeri.",
    },
    {
        "mood_id": "M2_KURATOR_ESTETIKA",
        "label": "Mood 2 :: Kurator Galeri & Ketenangan",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": "Gaya renungan matang seorang pengumpul retro yang menghubungkan susunan gambar sebagai ruang rehat minda.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai Kedai Kopi",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": "Gaya borak mesra macam kawan lama di Malaysia dan mengajak pembaca berkongsi pandangan mereka.",
    },
    {
        "mood_id": "M4_NOSTALGIA_2000AN",
        "label": "Mood 4 :: Nostalgia Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": "Kaitkan tona warna, objek, dan suasana gambar dengan kenangan zaman membesar era 2000-an.",
    },
]


# ==============================================================================
# 1. PEMUAT 3 FAIL `.TXT` & SUNTIKAN 18 KATEGORI KE `M18`
# ==============================================================================
def load_m19_categories_and_inject_m18() -> Dict[str, Dict[str, Any]]:
    gaming_keys: Set[str] = set()
    raw_cats: Dict[str, List[str]] = {}
    cur_sec = ""

    if M19_CATEGORIES_TXT.exists():
        for raw in M19_CATEGORIES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                m = re.search(r"\[([A-Z0-9_]+)\]", s.upper())
                if m:
                    cur_sec = m.group(1)
                    if cur_sec != "GAMING_CATEGORIES":
                        raw_cats.setdefault(cur_sec, [])
                continue
            if cur_sec == "GAMING_CATEGORIES":
                for tok in s.split(","):
                    if tok.strip():
                        gaming_keys.add(tok.strip().upper())
            elif cur_sec:
                for q in s.split(","):
                    clean_q = re.sub(r"\s+", " ", q).strip()
                    if clean_q and clean_q not in raw_cats[cur_sec]:
                        raw_cats[cur_sec].append(clean_q)

    if not gaming_keys:
        gaming_keys = {
            "UNSPLASH_RETRO_GAMING",
            "UNSPLASH_ARCADE_CRT",
            "UNSPLASH_DESK_SETUP_RGB",
            "UNSPLASH_TECH_HARDWARE",
            "UNSPLASH_VINYL_RETRO_AUDIO",
        }

    built: Dict[str, Dict[str, Any]] = {}
    for cat_k, q_list in raw_cats.items():
        if q_list:
            built[cat_k] = {
                "is_gaming_promo_eligible": cat_k in gaming_keys,
                "queries": q_list,
            }

    if built:
        setattr(m18_mod, "UNSPLASH_CURATED_CATEGORIES", built)
    return cast(Dict[str, Dict[str, Any]], getattr(m18_mod, "UNSPLASH_CURATED_CATEGORIES"))


def load_m19_prompts_txt() -> Dict[str, Any]:
    sys_lines: List[str] = []
    hooks: List[Dict[str, str]] = []
    chars: List[Dict[str, str]] = []
    org_replies: List[str] = []
    shp_replies: List[str] = []
    sec = ""

    if M19_PROMPTS_TXT.exists():
        for raw in M19_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[GALLERY_SYSTEM_PROMPT]" in up:
                    sec = "SYS"
                elif "[HOOK_ANGLES]" in up:
                    sec = "HOOK"
                elif "[WEEKLY_CHARACTERS]" in up:
                    sec = "CHAR"
                elif "[ORGANIC_REPLIES_BM]" in up:
                    sec = "ORG"
                elif "[SHOPEE_REPLIES_BM]" in up:
                    sec = "SHP"
                continue
            if sec == "SYS":
                sys_lines.append(raw)
            elif sec == "HOOK" and "|" in s:
                parts = [p.strip() for p in s.split("|", 1)]
                if len(parts) == 2:
                    hooks.append({"hook_id": parts[0], "directive": parts[1]})
            elif sec == "CHAR" and "|" in s:
                parts = [p.strip() for p in s.split("|", 2)]
                if len(parts) == 3:
                    chars.append({"day": parts[0], "label": parts[1], "guide": parts[2]})
            elif sec == "ORG" and s:
                org_replies.append(s.replace("\\n", "\n"))
            elif sec == "SHP" and s:
                shp_replies.append(s.replace("\\n", "\n"))

    if not hooks:
        hooks = [{"hook_id": "HOOK_VISUAL_SUSUNAN", "directive": "Mulakan ayat dengan memerhati suasana galeri."}]
    if not chars:
        chars = [{"day": "0", "label": "Kurator Galeri Retro", "guide": "Nada santai lelaki Malaysia 35 tahun."}]

    return {
        "gallery_system": "\n".join(sys_lines).strip(),
        "hooks": hooks,
        "chars": chars,
        "organic_replies": org_replies or ["💬 Antara gambar dalam galeri ni, mana satu paling kena dengan jiwa korang?"],
        "shopee_replies": shp_replies or ["🎮 Semak {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}"],
    }


def load_m19_filters_txt() -> Dict[str, Any]:
    face_hints: List[str] = []
    sens_tokens: List[str] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    sec = ""

    if M19_FILTERS_TXT.exists():
        for raw in M19_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[FACE_AND_CROWD_HINTS]" in up:
                    sec = "FACE"
                elif "[SENSITIVE_AND_TOXIC_TOKENS]" in up:
                    sec = "SENS"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                continue
            if sec == "FACE":
                face_hints.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "SENS":
                sens_tokens.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))

    sens_src = list(dict.fromkeys(sens_tokens or ["kemalangan", "meninggal", "politik", "nsfw", "slot", "gacor"]))
    return {
        "face_hints": set(face_hints or ["selfie", "portrait", "headshot", "crowd", "human face", "wajah", "muka"]),
        "re_sensitive": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sens_src) + r")\b", re.IGNORECASE),
        "phrases": phrases,
        "words": words,
    }


FILTERS_BUNDLE: Dict[str, Any] = load_m19_filters_txt()


# ==============================================================================
# 2. PANGKALAN DATA EKSKLUSIF M19 (< 26 MB) & AKSES READ-ONLY (?mode=ro)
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


class MastodonUnsplashStore:
    def __init__(self, db_path: Path = M19_UNSPLASH_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_unsplash_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    topic_category TEXT NOT NULL,
                    unsplash_query TEXT NOT NULL,
                    unsplash_ids_json TEXT NOT NULL,
                    photo_sha256_json TEXT NOT NULL,
                    photographers_json TEXT NOT NULL,
                    photo_count INTEGER DEFAULT 0,
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    reply_text TEXT NOT NULL,
                    mastodon_status_id TEXT DEFAULT '',
                    mastodon_status_url TEXT DEFAULT '',
                    mastodon_reply_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m19_epoch ON mastodon_unsplash_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m19_hash ON mastodon_unsplash_history(story_hash)")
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

        existing = sorted(DATA_DIR.glob("ps2_mastodon_unsplash_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_unsplash_history_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM mastodon_unsplash_history").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM mastodon_unsplash_history ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(mastodon_unsplash_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO mastodon_unsplash_history ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM mastodon_unsplash_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_unsplash_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM mastodon_unsplash_history ORDER BY posted_epoch DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def build_first_reply_pkg(
        self,
        *,
        is_gaming_eligible: bool,
        topic_hint: str,
        recent_posts: List[Dict[str, Any]],
        prompts_bundle: Dict[str, Any],
        force_promo_mode: str = "auto",
    ) -> Dict[str, Any]:
        recent_promo_cnt = sum(1 for p in recent_posts[:6] if str(p.get("reply_mode") or "") == "SHOPEE_PROMO_30")
        if force_promo_mode == "shopee":
            use_shopee = True
        elif force_promo_mode == "organic":
            use_shopee = False
        else:
            use_shopee = bool(is_gaming_eligible and recent_promo_cnt < 2 and SHOPEE_DB_RO_PATH.exists())

        if use_shopee and SHOPEE_DB_RO_PATH.exists():
            ro_conn = _open_readonly_sqlite(SHOPEE_DB_RO_PATH)
            if ro_conn is not None:
                ro_conn.row_factory = sqlite3.Row
                try:
                    all_prods = [
                        dict(r)
                        for r in ro_conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
                    ]
                finally:
                    ro_conn.close()

                if all_prods:
                    low = topic_hint.lower()
                    if "matrix" in low:
                        target_compat = "MATRIX_ONLY"
                    elif any(k in low for k in ("fmcb", "opentuna", "memory card", "fortuna")):
                        target_compat = "MOD_CARD_ONLY"
                    elif any(k in low for k in ("console", "ps2", "playstation", "crt", "controller", "opl")):
                        target_compat = "NON_MATRIX_OPL_SET"
                    else:
                        target_compat = "UNIVERSAL_STORAGE"

                    recent_codes = [
                        str(p.get("shopee_product_code") or "")
                        for p in recent_posts[:5]
                        if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
                    ]
                    fresh = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
                    compat_pool = [r for r in fresh if r["compatibility"] == target_compat] or fresh
                    prod = random.choice(compat_pool)

                    tier_clean = str(prod.get("storage_tier") or "Pendrive PS2").replace("_", " ").title()
                    compat = str(prod.get("compatibility") or "")
                    if compat == "MATRIX_ONLY":
                        p_name = f"{tier_clean} Khas PS2 Matrix"
                    elif compat == "NON_MATRIX_OPL_SET":
                        p_name = f"Set {tier_clean} + Mod Card FMCB/OpenTuna"
                    elif compat == "MOD_CARD_ONLY":
                        p_name = "Mod Card OPL + Code Breaker (PS2 Fat & Slim)"
                    else:
                        p_name = f"{tier_clean} PS2 Plug & Play"

                    g_hint = str(prod.get("game_count_hint") or "koleksi game PS2").strip()
                    url = str(prod["shopee_url"]).strip()
                    tpl = random.choice(cast(List[str], prompts_bundle["shopee_replies"]))
                    return {
                        "reply_mode": "SHOPEE_PROMO_30",
                        "shopee_product_code": str(prod["product_code"]),
                        "shopee_url": url,
                        "reply_text": tpl.format(product_name=p_name, game_hint=g_hint, shopee_url=url),
                    }

        org_tpl = random.choice(cast(List[str], prompts_bundle["organic_replies"]))
        return {
            "reply_mode": "ORGANIC_FOLLOWER_70",
            "shopee_product_code": "TRAFFIC_ONLY",
            "shopee_url": "-",
            "reply_text": org_tpl,
        }

    def save_record(self, rec: Dict[str, Any], clean_photos: List[Dict[str, Any]]) -> None:
        unsplash_ids = [str(p["id"]) for p in clean_photos]
        photo_shas = [str(p["sha256"]) for p in clean_photos if p.get("sha256")]
        photographers = [str(p["photographer_name"]) for p in clean_photos]

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO mastodon_unsplash_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, unsplash_query, unsplash_ids_json,
                    photo_sha256_json, photographers_json, photo_count, story_bm,
                    post_caption, story_hash, reply_mode, shopee_product_code,
                    shopee_url, reply_text, mastodon_status_id, mastodon_status_url,
                    mastodon_reply_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["post_uid"],
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["mood_id"],
                    rec["character_id"],
                    rec["topic_category"],
                    rec["unsplash_query"],
                    json.dumps(unsplash_ids),
                    json.dumps(photo_shas),
                    json.dumps(photographers, ensure_ascii=False),
                    len(clean_photos),
                    rec["story_bm"],
                    rec["post_caption"],
                    rec["story_hash"],
                    rec["reply_mode"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["reply_text"],
                    rec["mastodon_status_id"],
                    rec["mastodon_status_url"],
                    rec["mastodon_reply_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        m18_mod.mark_unsplash_photos_used_180d(
            photos=clean_photos,
            category=rec["topic_category"],
            query_str=rec["unsplash_query"],
            post_uid=rec["post_uid"],
        )
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            ps2art_redis.mark_dedup_fingerprint(
                f"m19_story:{rec['story_hash']}",
                post_uid=rec["post_uid"],
                ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
            )
        except Exception:
            pass


# ==============================================================================
# 3. PENAPIS WAJAH 2-LAPISAN & OCR STATELESS 1-GAMBAR/PROSES (`M07` @ 384PX)
# ==============================================================================
def _detect_front_face_opencv(image_path: Path) -> bool:
    try:
        cv2: Any = importlib.import_module("cv2")
        cascade_dir = getattr(getattr(cv2, "data", None), "haarcascades", "")
        if not cascade_dir:
            return False
        face_cascade = cv2.CascadeClassifier(f"{cascade_dir}haarcascade_frontalface_default.xml")
        img = cv2.imread(str(image_path))
        if img is None:
            return False
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(48, 48))
        return len(faces) > 0
    except Exception:
        return False


def _is_photo_face_or_crowd(v_res: Dict[str, Any]) -> bool:
    objs = " ".join(str(x) for x in (v_res.get("detected_objects") or [])).lower()
    desc = str(v_res.get("scene_summary_bm") or "").lower()
    blob = f"{objs} {desc}"
    if any(ok in blob for ok in ("from behind", "back view", "side view", "dari belakang", "hands only")):
        return False
    return any(bad in blob for bad in FILTERS_BUNDLE["face_hints"])


def analyze_photos_with_m07_and_face_replacement(
    *,
    pex_pkg: Dict[str, Any],
    work_dir: Path,
    dry_run: bool,
) -> Tuple[List[Dict[str, Any]], str, int, int]:
    """
    - Setiap gambar diproses satu per satu melalui M07 (`384px`, `2500` token,
      `no_thinking`, `llm.reset()`).
    - Gambar berwajah manusia / orang ramai ditolak, dikunci 180 hari di Redis,
      dan digantikan daripada `reserve_candidates`.
    - Memulangkan `(clean_photos, full_gallery_ocr_brief, vlm_calls, rejected_count)`.
    """
    desired_target = max(1, min(4, int(pex_pkg.get("target_photos_requested") or len(pex_pkg["photos"]))))
    queue_photos: List[Dict[str, Any]] = list(pex_pkg["photos"])
    reserve_pool: List[Dict[str, Any]] = list(pex_pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pex_pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pex_pkg.get("seen_ids") or []) if i)

    verified_photos: List[Dict[str, Any]] = []
    ocr_by_id: Dict[str, Dict[str, Any]] = {}
    rejected_face_ids: List[str] = []
    vlm_calls = 0

    setattr(m07_mod, "M07_MAX_TOKENS", OCR_MAX_TOKENS)
    setattr(m07_mod, "M07_IMAGE_MAX_DIM", OCR_MAX_DIM)

    try:
        for round_idx in range(0, MAX_FACE_REPLACEMENT_ROUNDS + 1):
            if not queue_photos:
                break

            round_rejected: List[str] = []
            for ph in queue_photos:
                if len(verified_photos) >= desired_target:
                    break
                pid = str(ph["id"])
                local_p = Path(ph["local_path"])

                if _detect_front_face_opencv(local_p):
                    round_rejected.append(pid)
                    local_p.unlink(missing_ok=True)
                    continue

                vlm_calls += 1
                alt_hint = str(ph.get("description") or "").strip()[:120]
                ok_v, v_res = mastodon_vision_ocr.analyze_single_image_stateless(
                    image_source=local_p,
                    image_index=vlm_calls,
                    topic_hint=(
                        f"{pex_pkg['category']} ({pex_pkg['query']}) | Alt: {alt_hint or 'None'} | "
                        "Extract visible objects, lighting, mood & text. "
                        "If any front human face or crowd is visible, include 'human_face' or 'crowd' in detected_objects."
                    ),
                    save_compressed_path=work_dir / f"ocr384_{pid}.jpg",
                )

                if not ok_v:
                    ocr_by_id[pid] = {
                        "objects": pex_pkg["query"],
                        "ocr_text": "None",
                        "summary": alt_hint or f"Visual {pex_pkg['query']} dengan pencahayaan kemas.",
                    }
                    verified_photos.append(ph)
                    continue

                if _is_photo_face_or_crowd(v_res):
                    round_rejected.append(pid)
                    local_p.unlink(missing_ok=True)
                    continue

                objs = ", ".join(str(x) for x in (v_res.get("detected_objects") or []))
                v_txt = str(v_res.get("visible_text") or "None").strip()
                s_bm = str(v_res.get("scene_summary_bm") or "").strip()
                console.print(
                    f"  [dim]• M07 OCR 1-Gambar #{vlm_calls} (ID {pid} @ {v_res.get('dimensions', '384px')}): {s_bm}[/dim]"
                )
                ocr_by_id[pid] = {
                    "objects": objs or pex_pkg["query"],
                    "ocr_text": v_txt,
                    "summary": s_bm or alt_hint,
                }
                verified_photos.append(ph)

            for r_id in round_rejected:
                if r_id not in rejected_face_ids:
                    rejected_face_ids.append(r_id)

            if round_rejected and not dry_run:
                m18_mod.mark_rejected_face_photos_180d(round_rejected, post_uid="m19_unsplash_face_reject")

            if len(verified_photos) >= desired_target or round_idx >= MAX_FACE_REPLACEMENT_ROUNDS:
                break

            needed = desired_target - len(verified_photos)
            replacements, reserve_pool = m18_mod.download_and_prepare_reserve_photos(
                reserve_candidates=reserve_pool,
                work_dir=work_dir,
                needed_count=needed,
                seen_batch_sha256=seen_shas,
                existing_ids=seen_ids,
            )
            queue_photos = replacements
    finally:
        try:
            mastodon_vision_ocr.unload()
        except Exception:
            pass

    # Susun ringkasan penuh galeri (Gambar 1 -> Gambar N) tanpa pemotongan
    total_n = len(verified_photos)
    brief_lines: List[str] = []
    ledger_items: List[Dict[str, Any]] = []
    for idx, ph in enumerate(verified_photos, 1):
        pid = str(ph["id"])
        info = ocr_by_id.get(pid, {})
        role = "Pembuka Galeri" if idx == 1 else ("Penutup Galeri" if idx == total_n else f"Babak #{idx}")
        brief_lines.append(
            f"- Gambar {idx}/{total_n} [{role} | Jurugambar: {ph.get('photographer_name', 'Unsplash')}]: "
            f"{info.get('summary', '')} (Objek: {info.get('objects', '')} | TeksOCR: {info.get('ocr_text', 'None')})"
        )
        ledger_items.append(
            {
                "order": idx,
                "photo_id": pid,
                "photographer": ph.get("photographer_name", "Unsplash"),
                "ocr": info,
            }
        )

    OCR_LEDGER_JSON.write_text(
        json.dumps(
            {
                "updated_at_myt": datetime.now(tz=MYT).isoformat(),
                "clean_photos_count": total_n,
                "vlm_single_calls": vlm_calls,
                "rejected_face_ids": rejected_face_ids,
                "photos": ledger_items,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return verified_photos, "\n".join(brief_lines), vlm_calls, len(rejected_face_ids)


# ==============================================================================
# 4. PENYELARASAN MASA MALAYSIA (MYT) & INFERENS MODEL 4B STATELESS
# ==============================================================================
def get_dynamic_myt_context(chars_list: List[Dict[str, str]]) -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    wd = now.weekday()
    hour = now.hour
    char_obj = chars_list[wd % len(chars_list)]

    if 5 <= hour < 12:
        period = "Pagi"
        allowed_cues = "pagi ni, awal pagi ni, hari ni"
        forbidden_cues = "tengah hari ni, petang ni, petang tadi, malam ni, malam tadi, tengah malam"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        allowed_cues = "tengah hari ni, waktu rehat ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, petang ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
    elif 15 <= hour < 19:
        period = "Petang"
        allowed_cues = "petang ni, lewat petang ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, tengah hari ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
    elif 19 <= hour < 23:
        period = "Malam"
        allowed_cues = "malam ni, malam-malam macam ni, waktu malam ni"
        forbidden_cues = "pagi ni, pagi ini, pagi tadi, selamat pagi, tengah hari ni, petang ni, tengah malam ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
    else:
        period = "Lewat Malam"
        allowed_cues = "lewat malam ni, tengah malam ni, malam ni"
        forbidden_cues = "pagi yang cerah, selamat pagi, tengah hari ni, petang ni, petang tadi"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"

    special_note = "Hujung minggu santai di Malaysia" if wd in (5, 6) else "Suasana santai komuniti Malaysia"
    ts_display = f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | {now.strftime('%I:%M %p')} MYT ({period})"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": days_bm[wd],
        "period": period,
        "allowed_cues": allowed_cues,
        "forbidden_cues": forbidden_cues,
        "forbidden_regex": forbidden_re,
        "special_note": special_note,
        "timestamp_display": ts_display,
        "character": char_obj,
    }


def load_qwen_text_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(
            f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M19_N_CTX} | thinking={M19_THINKING_MAX_TOKENS} tok)...[/cyan]"
        )
        return Llama(
            model_path=str(model_path),
            n_ctx=M19_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M19_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _clean_bm_gallery_story(raw_text: str, self_ref: str) -> str:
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


def _format_unsplash_credit_line(photos: List[Dict[str, Any]]) -> str:
    unique_names: List[str] = []
    for ph in photos:
        name = str(ph.get("photographer_name") or "").strip()
        if name and name not in unique_names:
            unique_names.append(name)
    if not unique_names:
        return "📸 Foto: Koleksi Kurasi Unsplash"
    return f"📸 Foto: {', '.join(unique_names)} / Unsplash"


def _build_dynamic_hashtags(topic_category: str, period: str, is_gaming: bool) -> str:
    base_tag = "#PS2RetroNostalgia"
    if is_gaming:
        pool = ["#PS2Malaysia", "#RetroGaming", "#KonsolKlasik", "#Nostalgia2000an", "#GengPS2"]
    else:
        cat_map: Dict[str, List[str]] = {
            "UNSPLASH_RAINY_NIGHT_MOOD": ["#SuasanaHujan", "#SantaiMalaysia", "#TenangFikiran", "#NostalgiaMalaysia"],
            "UNSPLASH_CYBER_NEON_CITY": ["#RetroVibes", "#NeonNights", "#EstetikaMalam", "#Santai"],
            "UNSPLASH_NATURE_SERENITY": ["#TenangMata", "#SantaiMalaysia", "#RehatMinda", "#SuasanaDamai"],
            "UNSPLASH_COZY_COFFEE_DESK": ["#SembangKopi", "#SudutSantai", "#MasaRehat", "#SantaiMalaysia"],
        }
        pool = list(cat_map.get(topic_category, ["#NostalgiaMalaysia", "#RetroVibes", "#SantaiMalaysia", "#Era2000an"]))

    random.shuffle(pool)
    picked = pool[:2]
    if period in ("Malam", "Lewat Malam") and "#SantaiMalam" not in picked:
        picked.append("#SantaiMalam")
    elif period == "Pagi" and "#SalamPagi" not in picked:
        picked.append("#SalamPagi")
    return " ".join([base_tag] + picked[:3])


def generate_m19_gallery_story_stateless(
    *,
    llm: Any,
    full_gallery_brief: str,
    topic_category: str,
    unsplash_query: str,
    is_gaming: bool,
    photos: List[Dict[str, Any]],
    cal_ctx: Dict[str, Any],
    prompts_bundle: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Dict[str, Any]:
    self_ref = random.choice(["saya", "min"])
    char_obj = cal_ctx["character"]
    photo_count = len(photos)
    credit_line = _format_unsplash_credit_line(photos)
    hashtags = _build_dynamic_hashtags(topic_category, cal_ctx["period"], is_gaming)

    footer_block = f"\n\n{credit_line}\n{hashtags}"
    max_story_chars = max(180, 490 - len(footer_block))
    min_story_chars = min(190, max_story_chars - 35)

    forbidden_openings: List[str] = []
    for p in recent_posts[:10]:
        w = re.findall(r"\b[a-zA-Z0-9]{2,}\b", str(p.get("story_bm") or "").strip())
        if len(w) >= 3:
            ph = " ".join(w[:3])
            if ph.lower() not in {x.lower() for x in forbidden_openings}:
                forbidden_openings.append(ph)
    forbid_open_str = ", ".join(f"'{x}'" for x in forbidden_openings) if forbidden_openings else "'Malam ni', 'Geng, malam'"

    last_mood = str(recent_posts[0].get("mood_id") or "") if recent_posts else ""
    avail_moods = [m for m in M19_4_MOOD_PRESETS if m["mood_id"] != last_mood] or M19_4_MOOD_PRESETS
    base_idx = M19_4_MOOD_PRESETS.index(random.choice(avail_moods))

    hooks_pool = list(cast(List[Dict[str, str]], prompts_bundle["hooks"]))
    random.shuffle(hooks_pool)
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    recent_hashes = {str(p.get("story_hash") or "") for p in recent_posts}

    for attempt in range(1, 5):
        mood = M19_4_MOOD_PRESETS[(base_idx + attempt - 1) % len(M19_4_MOOD_PRESETS)]
        hook = hooks_pool[(attempt - 1) % len(hooks_pool)]

        sys_prompt = str(prompts_bundle["gallery_system"]).format(
            self_ref=self_ref,
            mood_label=mood["label"],
            mood_instruction=mood["instruction"],
            day_name=cal_ctx["day_name"],
            char_label=char_obj["label"],
            char_guide=char_obj["guide"],
            hook_id=hook["hook_id"],
            hook_directive=hook["directive"],
            forbidden_openings=forbid_open_str,
            photo_count=photo_count,
            timestamp_display=cal_ctx["timestamp_display"],
            special_note=cal_ctx["special_note"],
            allowed_cues=cal_ctx["allowed_cues"],
            forbidden_cues=cal_ctx["forbidden_cues"],
            min_chars=min_story_chars,
            max_chars=max_story_chars,
        )

        usr_prompt = (
            f"TEMA GALERI UNSPLASH ({photo_count} keping gambar): {unsplash_query}\n"
            f"SUSUNAN & CATATAN OCR GAMBAR (PENUH):\n{full_gallery_brief}\n\n"
            f"Fikirkan secara teratur dalam <think>...</think> supaya jalan cerita natural, matang, selari dengan waktu {cal_ctx['period']} MYT "
            f"dan menghubungkan semua {photo_count} keping gambar, kemudian tulis 2 hingga 3 ayat lengkap Bahasa Melayu Malaysia "
            f"({min_story_chars} hingga {max_story_chars} aksara, 0 emoji, 0 URL):"
        )

        # 1 Tugasan = 1 Panggilan Stateless (llm.reset() setiap cubaan)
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
            "max_tokens": M19_THINKING_MAX_TOKENS,
        }
        try:
            raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            raw_resp = _chat_fn(**call_kwargs)

        resp = cast(Dict[str, Any], raw_resp)
        choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
        msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
        raw_out = str(msg.get("content") or "")

        cleaned = _clean_bm_gallery_story(raw_out, self_ref=self_ref)
        if not cleaned or FILTERS_BUNDLE["re_sensitive"].search(cleaned):
            continue
        if re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
            continue

        sliced = cleaned[:max_story_chars]
        stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
        fitted = ""
        for pos in reversed(stops):
            sub_s = sliced[:pos].strip()
            if len(sub_s) >= min_story_chars:
                fitted = sub_s
                break
        if not fitted and min_story_chars <= len(cleaned) <= max_story_chars and cleaned[-1] in ".!?":
            fitted = cleaned
        if not fitted:
            continue

        s_hash = hashlib.sha256(fitted.lower().encode("utf-8")).hexdigest()
        if s_hash in recent_hashes:
            continue
        try:
            dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m19_story:{s_hash}")
            if dup_r:
                continue
        except Exception:
            pass

        post_caption = f"{fitted}{footer_block}"
        if len(post_caption) > 500:
            continue

        return {
            "persona_ref": self_ref,
            "mood_id": mood["mood_id"],
            "mood_label": mood["label"],
            "temperature": mood["temperature"],
            "story_bm": fitted,
            "post_caption": post_caption,
            "story_hash": s_hash,
            "attempt": attempt,
        }

    fb_story = (
        f"Susunan {photo_count} gambar bertema {unsplash_query} kali ni memang tenang pandangan mata dan sesuai "
        f"menemani suasana santai {cal_ctx['period'].lower()} {self_ref} bersama korang semua. "
        "Sekali-sekala bagi ruang kat diri sendiri berehat sekejap memang buat fikiran kembali lapang."
    )[:max_story_chars].strip()
    s_hash = hashlib.sha256(fb_story.lower().encode("utf-8")).hexdigest()
    return {
        "persona_ref": self_ref,
        "mood_id": "M1_PEMERHATI_VISUAL",
        "mood_label": "Mood 1 :: Sandaran Pantas",
        "temperature": 0.30,
        "story_bm": fb_story,
        "post_caption": f"{fb_story}{footer_block}",
        "story_hash": s_hash,
        "attempt": 5,
    }


# ==============================================================================
# 5. PENERBIT GALERI UNSPLASH KE MASTODON API (`/api/v2/media` + `/api/v1/statuses`)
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


class MastodonUnsplashPublisher:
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

    def upload_single_photo(self, img_path: Path, alt_text: str) -> Optional[str]:
        upload_p = WORK_DIR / f"mstdn_{img_path.name}"
        with Image.open(img_path) as im_raw:
            im = im_raw.convert("RGB")
            if max(im.size) > 1600:
                im.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            im.save(upload_p, format="JPEG", quality=90, optimize=True)

        with open(upload_p, "rb") as vf:
            resp = requests.post(
                f"{self.base_url}/api/v2/media",
                headers=self.headers,
                files={"file": (upload_p.name, vf, "image/jpeg")},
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

    def publish_gallery_and_reply(
        self,
        *,
        clean_photos: List[Dict[str, Any]],
        post_caption: str,
        unsplash_query: str,
        reply_text: str,
    ) -> Dict[str, str]:
        media_ids: List[str] = []
        for idx, ph in enumerate(clean_photos[:4], 1):
            local_p = Path(ph["local_path"])
            if not local_p.exists():
                continue
            photographer = str(ph.get("photographer_name") or "Unsplash")
            alt_desc = f"Galeri {unsplash_query} — Foto {idx} oleh {photographer} (Unsplash)"
            mid = self.upload_single_photo(local_p, alt_desc)
            if mid:
                media_ids.append(mid)

        if not media_ids:
            raise RuntimeError("Gagal memuat naik gambar Unsplash ke Mastodon API.")

        json_headers = {**self.headers, "Content-Type": "application/json"}
        res_main = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=json_headers,
            json={
                "status": post_caption[:500],
                "media_ids": media_ids,
                "language": "ms",
                "visibility": "public",
            },
            timeout=30,
        )
        res_main.raise_for_status()
        main_data = cast(Dict[str, Any], res_main.json())
        status_id = str(main_data.get("id") or "")
        status_url = str(main_data.get("url") or "")

        reply_id = ""
        if status_id and reply_text.strip():
            time.sleep(2.0)
            res_rep = requests.post(
                f"{self.base_url}/api/v1/statuses",
                headers=json_headers,
                json={
                    "status": reply_text.strip()[:500],
                    "in_reply_to_id": status_id,
                    "language": "ms",
                    "visibility": "public",
                },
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
# 6. ORKESTRATOR UTAMA CLI (`M19`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="M19: Enjin Galeri Unsplash Persona Mastodon (1-4 Gambar + Kredit + M07 OCR)")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan cerita & pemilihan gambar tanpa post ke Mastodon.")
    parser.add_argument("--force", action="store_true", help="Keserasian bendera workflow harian.")
    parser.add_argument("--query", type=str, default="", help="Kata kunci Unsplash khusus (pilihan).")
    parser.add_argument("--photos", type=int, default=0, choices=[0, 1, 2, 3, 4], help="Bilangan gambar (0=dinamik 1-4).")
    parser.add_argument("--promo-mode", type=str, default="auto", choices=["auto", "organic", "shopee"], help="Mod balasan pertama.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m19_mastodon_unsplash_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M19 lain sedang aktif. Larian dihentikan.[/yellow]")
            return 0

    try:
        load_m19_categories_and_inject_m18()
        prompts_bundle = load_m19_prompts_txt()
        cal_ctx = get_dynamic_myt_context(cast(List[Dict[str, str]], prompts_bundle["chars"]))

        store = MastodonUnsplashStore(M19_UNSPLASH_DB_PATH)
        recent_posts = store.get_recent_posts(limit=12)

        publisher = MastodonUnsplashPublisher(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        publisher.verify_account()

        desired_photos = args.photos if args.photos in (1, 2, 3, 4) else random.randint(1, 4)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MASTODON UNSPLASH GALLERY PERSONA (M19)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {publisher.my_acct} | {cal_ctx['timestamp_display']}\n"
                f"Sasaran: {desired_photos} Gambar Unsplash | Watak: {cal_ctx['character']['label']}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Tarik 1-4 Gambar Unsplash Pelbagai Kategori (M18)
        with console.status(f"[bold cyan]Menarik {desired_photos} gambar kurasi dari Unsplash (18 Kategori)...[/bold cyan]"):
            pex_pkg = m18_mod.fetch_and_prepare_unsplash_photos(
                work_dir=WORK_DIR,
                desired_count=desired_photos,
                custom_query=args.query,
                use_ai_keywords=False,
            )
        if not pex_pkg.get("photos"):
            raise RuntimeError(f"Tiada gambar Unsplash sah berjaya ditarik: {pex_pkg.get('stats')}")

        # 2. Penapis Wajah + OCR M07 (`384px`, `2500` Token, `no_thinking`, `1` Gambar/Proses)
        console.print(
            f"[bold cyan]Menjalankan OCR M07 @ {OCR_MAX_DIM}px (1 Gambar = 1 Panggilan `llm.reset()`, {OCR_MAX_TOKENS} token, no_thinking)...[/bold cyan]"
        )
        clean_photos, full_gallery_brief, vlm_calls, rejected_cnt = analyze_photos_with_m07_and_face_replacement(
            pex_pkg=pex_pkg,
            work_dir=WORK_DIR,
            dry_run=bool(args.dry_run),
        )
        if not clean_photos:
            raise RuntimeError("Tiada gambar bersih bebas wajah manusia selepas penapisan.")

        # 3. Jana Cerita Galeri Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`) + Kredit Unsplash
        is_gaming = bool(pex_pkg.get("is_gaming_promo_eligible")) or bool(
            re.search(r"\b(?:ps2|playstation|console|controller|retro|arcade|crt|game)\b", full_gallery_brief, re.IGNORECASE)
        )
        llm_text = load_qwen_text_llm()
        try:
            gen_pkg = generate_m19_gallery_story_stateless(
                llm=llm_text,
                full_gallery_brief=full_gallery_brief,
                topic_category=str(pex_pkg["category"]),
                unsplash_query=str(pex_pkg["query"]),
                is_gaming=is_gaming,
                photos=clean_photos,
                cal_ctx=cal_ctx,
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

        # 4. Bina Balasan Pertama (`70%` Interaksi / `30%` Shopee Read-Only)
        reply_pkg = store.build_first_reply_pkg(
            is_gaming_eligible=is_gaming,
            topic_hint=f"{pex_pkg['category']} {pex_pkg['query']} {full_gallery_brief}",
            recent_posts=recent_posts,
            prompts_bundle=prompts_bundle,
            force_promo_mode=args.promo_mode,
        )

        photographers_str = ", ".join(dict.fromkeys(str(p.get("photographer_name") or "Unsplash") for p in clean_photos))
        tbl = Table(title="Ringkasan Produksi Galeri Unsplash Mastodon (M19)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Unsplash", f"{pex_pkg['category']} ('{pex_pkg['query']}') | {len(clean_photos)} gambar")
        tbl.add_row("Kredit Jurugambar", photographers_str)
        tbl.add_row("OCR M07 & Penapis", f"{vlm_calls} panggilan tunggal @ 384px | Ditolak wajah: {rejected_cnt}")
        tbl.add_row("Mood LLM (5000 Tok)", f"{gen_pkg['mood_label']} (temp={gen_pkg['temperature']})")
        tbl.add_row("Strategi Balasan #1", f"{reply_pkg['reply_mode']} ({reply_pkg['shopee_product_code']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]STATUS GALERI MASTODON ({len(gen_pkg['post_caption'])}/500 aksara):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]BALASAN PERTAMA ({reply_pkg['reply_mode']}):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Galeri Unsplash Mastodon M19",
                border_style="green",
            )
        )

        # 5. Terbit ke Mastodon & Simpan Rekod
        pub_res = {"status_id": "DRY_RUN", "status_url": "DRY_RUN", "reply_id": "DRY_RUN"}
        if not args.dry_run:
            pub_res = publisher.publish_gallery_and_reply(
                clean_photos=clean_photos,
                post_caption=gen_pkg["post_caption"],
                unsplash_query=str(pex_pkg["query"]),
                reply_text=reply_pkg["reply_text"],
            )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT GALERI UNSPLASH KE MASTODON![/bold green] "
                f"URL: [bold white]{pub_res['status_url']}[/bold white]"
            )

        post_uid = f"m19_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "mood_id": gen_pkg["mood_id"],
            "character_id": cal_ctx["character"]["label"],
            "topic_category": str(pex_pkg["category"]),
            "unsplash_query": str(pex_pkg["query"]),
            "photo_count": len(clean_photos),
            "photographers": photographers_str,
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
            store.save_record(rec=final_record, clean_photos=clean_photos)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif M19 (ps2_mastodon_unsplash_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        if lock_token:
            ps2art_redis.release_lock("m19_mastodon_unsplash_lock", lock_token)


if __name__ == "__main__":
    sys.exit(main())
