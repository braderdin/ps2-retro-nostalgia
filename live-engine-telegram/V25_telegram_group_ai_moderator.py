#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENJAGA & PEMBALAS PINTAR GROUP TELEGRAM (V25)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V25_telegram_group_ai_moderator.py
#
# FUNGSI UTAMA:
# 1. Penjaga Anti-Spam & Moderasi Group (`PS2XX_TG_GROUP_ID`):
#    - Menyemak mesej baharu melalui Telegram `getUpdates` sejak `last_update_id`.
#    - Memadam serta-merta (`deleteMessage`) mesej spam judi/slot, pautan jemputan
#      Telegram luar (`t.me/`), pautan luar mencurigakan, atau kata kesat.
# 2. Penyambut Ahli Baharu (`new_chat_members`):
#    - Menghantar 1 ucapan alu-aluan mesra bersama pautan Senarai Game PS2,
#      Kedai Shopee (`my.shp.ee/ChYR95yu`), dan video panduan setup OPL.
# 3. Pembalas Pintar Komen & Soalan Ahli (BM & English):
#    - Mengesan bahasa komen pelawat (Bahasa Melayu vs English) dan membalas
#      dalam bahasa yang sama secara stateless (`V02_telegram_llm_engine.py`,
#      `n_ctx=8192`, `5000` token thinking, `llm.reset()`, 4 mood `0.30-0.52`).
#    - Memadankan kata kunci produk (`ps2_shopee_products.db?mode=ro`) jika ahli
#      bertanya tentang pendrive/HDD/FMCB/OpenTuna/Matrix/lens rosak, atau
#      merujuk `ps2_skraper_catalog.db?mode=ro` jika ahli menyebut tajuk game PS2.
# 4. Pengasingan Pangkalan Data:
#    - Baca & Tulis: `data/ps2_telegram_group_moderator.db` (Auto-Split < 26 MB).
#    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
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
import html
import importlib.util
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS V01 (CONFIG), V02 (LLM STATELESS), F01 & F03 (REDIS)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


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


v01_mod: Any = _load_module("V01_telegram_config", CURRENT_DIR / "V01_telegram_config.py")
v02_mod: Any = _load_module("V02_telegram_llm_engine", CURRENT_DIR / "V02_telegram_llm_engine.py")
fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

tg_cfg: Any = getattr(v01_mod, "tg_pub_config")
tg_llm: Any = getattr(v02_mod, "tg_llm_engine")
ps2art_redis: Any = getattr(f03, "ps2art_redis")

# ==============================================================================
# 1. KONFIGURASI LALUAN, HAD KESELAMATAN & PANGKALAN DATA V25
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# Pangkalan Data Eksklusif V25 (Baca & Tulis Sahaja, Auto-Split < 26 MB)
TG_GROUP_MOD_DB_PATH: Path = DATA_DIR / "ps2_telegram_group_moderator.db"

# Pangkalan Data Induk (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_REPORT_JSON: Path = TEMP_DIR / "v25_last_telegram_group_mod_report.json"

# 3 Fail .txt dalam live-engine-telegram/prompts/
V25_PROMPTS_TXT: Path = PROMPTS_DIR / "v25_group_prompts_bilingual.txt"
V25_TEMPLATES_TXT: Path = PROMPTS_DIR / "v25_group_templates.txt"
V25_GUARD_TXT: Path = PROMPTS_DIR / "v25_group_guard.txt"

SHOPEE_STORE_SHORT_URL: str = "https://my.shp.ee/ChYR95yu"
DEFAULT_GAME_LIST_URL: str = "https://bit.ly/3fgGyQa"

DB_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

ALLOWED_DOMAINS: Tuple[str, ...] = (
    "shopee.com.my",
    "shp.ee",
    "bit.ly",
    "youtu.be",
    "youtube.com",
    "wikipedia.org",
    "psx-place.com",
)

_RE_URL = re.compile(r"(?:https?://|t\.me/|www\.)[^\s<>()\"']+", re.IGNORECASE)
_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b)",
    re.IGNORECASE,
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`v25_group_prompts_bilingual.txt`, `v25_group_templates.txt`, `v25_group_guard.txt`)
# ==============================================================================
def load_v25_prompts_txt() -> Dict[str, str]:
    buckets: Dict[str, List[str]] = {
        "GROUP_REPLY_BM_SYSTEM": [],
        "GROUP_REPLY_EN_SYSTEM": [],
    }
    sec = ""
    if V25_PROMPTS_TXT.exists():
        for raw in V25_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                matched = next((k for k in buckets if f"[{k}]" in up), "")
                if matched:
                    sec = matched
                continue
            if sec in buckets:
                buckets[sec].append(raw)

    return {
        "bm_system": "\n".join(buckets["GROUP_REPLY_BM_SYSTEM"]).strip(),
        "en_system": "\n".join(buckets["GROUP_REPLY_EN_SYSTEM"]).strip(),
    }


def load_v25_templates_txt() -> Dict[str, str]:
    buckets: Dict[str, List[str]] = {
        "WELCOME_NEW_MEMBER_BM": [],
        "REPLY_WITH_SHOPEE_BM": [],
        "REPLY_WITH_SHOPEE_EN": [],
        "REPLY_ORGANIC_BM": [],
        "REPLY_ORGANIC_EN": [],
    }
    sec = ""
    if V25_TEMPLATES_TXT.exists():
        for raw in V25_TEMPLATES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                matched = next((k for k in buckets if f"[{k}]" in up), "")
                if matched:
                    sec = matched
                continue
            if sec in buckets:
                buckets[sec].append(s.replace("\\n", "\n"))

    defaults = {
        "WELCOME_NEW_MEMBER_BM": "👋 Selamat datang {member_name} ke Komuniti & Sembang PS2 Retro!",
        "REPLY_WITH_SHOPEE_BM": "🎮 {ai_reply}\n\n{cta_comment_template}",
        "REPLY_WITH_SHOPEE_EN": "🎮 {ai_reply}\n\n📦 {product_name} ({game_count_hint})\n👉 {shopee_url}",
        "REPLY_ORGANIC_BM": "🕹️ {ai_reply}",
        "REPLY_ORGANIC_EN": "🕹️ {ai_reply}",
    }
    return {k: ("\n".join(v).strip() if v else defaults[k]) for k, v in buckets.items()}


def load_v25_guard_txt() -> Dict[str, Any]:
    spam_kw: List[str] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: Set[str] = set()
    product_triggers: List[str] = []
    sec = ""

    if V25_GUARD_TXT.exists():
        for raw in V25_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[SPAM_DELETE_KEYWORDS]" in up:
                    sec = "SPAM"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                elif "[FORBIDDEN_TOKENS]" in up:
                    sec = "FORBID"
                elif "[INTENT_PRODUCT_TRIGGERS]" in up:
                    sec = "TRIG"
                continue
            if sec == "SPAM":
                spam_kw.extend(x.strip().lower() for x in s.split(",") if x.strip())
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "FORBID":
                forbidden.update(x.strip().lower() for x in s.split(",") if x.strip())
            elif sec == "TRIG":
                product_triggers.extend(x.strip().lower() for x in s.split(",") if x.strip())

    return {
        "spam_keywords": spam_kw,
        "phrases": phrases,
        "words": words,
        "forbidden": forbidden,
        "product_triggers": product_triggers,
    }


GUARD_V25 = load_v25_guard_txt()


# ==============================================================================
# 3. PENGESAN SPAM, PENGESAN BAHASA & PENJAGA TEKS BERSIH (TANPA TAG </>)
# ==============================================================================
def normalize_mojibake(text: str) -> str:
    if not text:
        return ""
    fixes = {
        "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"', "â€": '"',
        "â€“": "-", "â€”": "-", "â€¦": "...",
        "’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "...",
    }
    out = html.unescape(text).replace("\xa0", " ")
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def _sanitize_plain_text(text: str) -> str:
    clean = normalize_mojibake(text or "")
    clean = re.sub(r"<[^>]+>", "", clean)
    return clean.replace("<", "").replace(">", "").strip()


def detect_spam_violation(text: str) -> Tuple[bool, str]:
    """Mengesan pautan luar mencurigakan, jemputan t.me/, atau kata kunci spam judi/lucah."""
    low = (text or "").lower().strip()
    if not low:
        return False, "EMPTY"

    for kw in cast(List[str], GUARD_V25["spam_keywords"]):
        if kw and kw in low:
            return True, f"SPAM_KEYWORD:{kw}"

    for m in _RE_URL.finditer(low):
        url_found = m.group(0)
        if "t.me/" in url_found:
            return True, "EXTERNAL_TELEGRAM_LINK"
        if not any(dom in url_found for dom in ALLOWED_DOMAINS):
            return True, f"UNTRUSTED_URL:{url_found[:40]}"

    return False, "CLEAN"


def detect_visitor_language(text: str) -> str:
    """Mengesan sama ada mesej pelawat ditulis dalam Bahasa Melayu (BM) atau English (EN)."""
    low = f" {re.sub(r'[^a-zA-Z0-9\\s]', ' ', (text or '').lower())} "
    bm_markers = (
        " nak ", " boleh ", " tak ", " kat ", " macam ", " mana ", " game ni ",
        " ada ", " untuk ", " dengan ", " saya ", " min ", " admin ", " geng ",
        " korang ", " bila ", " kenapa ", " apa ", " siap ", " beli ", " harga ",
        " rosak ", " calar ", " best ", " padu ", " syok ", " mantap ", " terima kasih ",
    )
    en_markers = (
        " the ", " what ", " where ", " how ", " can ", " does ", " this ",
        " game ", " play ", " played ", " remember ", " favorite ", " best ",
        " looking ", " need ", " help ", " thanks ", " thank you ", " awesome ",
    )
    bm_score = sum(1 for w in bm_markers if w in low)
    en_score = sum(1 for w in en_markers if w in low)
    if en_score > bm_score and en_score >= 2:
        return "EN"
    return "BM"


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def clean_ai_group_reply(raw_text: str, lang: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = _sanitize_plain_text(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(r"^(?:balasan|reply|jawapan|admin|min)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()

    if lang == "BM":
        for pat, rep in GUARD_V25["phrases"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        for pat, rep in GUARD_V25["words"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        txt = re.sub(r"\b(?:aku|saya)\b", lambda m: _preserve_case(m.group(0), self_ref), txt, flags=re.IGNORECASE)

    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def trim_reply_sentence(text: str, max_chars: int = 360) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= max_chars and cleaned and cleaned[-1] in ".!?":
        return cleaned
    sliced = cleaned[:max_chars]
    ends = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    if ends and ends[-1] >= 70:
        return sliced[: ends[-1]].strip()
    sp = sliced.rfind(" ")
    base = sliced[:sp].strip().rstrip(",;:-") if sp > 50 else sliced.strip()
    return f"{base}." if base and base[-1] not in ".!?" else base


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA V25 (`< 26 MB` + `?mode=ro` KATALOG & SHOPEE)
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
    return sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)


class TelegramGroupModStore:
    def __init__(self, db_path: Path = TG_GROUP_MOD_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_group_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    processed_at_iso TEXT NOT NULL,
                    processed_epoch INTEGER NOT NULL,
                    update_id INTEGER NOT NULL UNIQUE,
                    chat_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    sender_id TEXT DEFAULT '',
                    sender_name TEXT DEFAULT '',
                    action_type TEXT NOT NULL,
                    lang_code TEXT DEFAULT 'BM',
                    mood_code TEXT DEFAULT '',
                    incoming_text TEXT DEFAULT '',
                    bot_reply_text TEXT DEFAULT '',
                    matched_game_title TEXT DEFAULT '',
                    shopee_product_code TEXT DEFAULT '',
                    bot_reply_msg_id INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_bot_state (
                    state_key TEXT PRIMARY KEY,
                    state_val TEXT NOT NULL,
                    updated_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tga_chat_msg ON telegram_group_actions(chat_id, message_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tga_epoch ON telegram_group_actions(processed_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_size_guard(self) -> None:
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

        existing = sorted(DATA_DIR.glob("ps2_telegram_group_moderator_part*.db"))
        shard_path = DATA_DIR / f"ps2_telegram_group_moderator_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM telegram_group_actions").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM telegram_group_actions ORDER BY processed_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(telegram_group_actions)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO telegram_group_actions ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM telegram_group_actions WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_telegram_group_moderator_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_last_update_id(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT state_val FROM telegram_bot_state WHERE state_key = 'last_update_id'").fetchone()
            return int(row[0]) if row and row[0] else 0
        finally:
            conn.close()

    def set_last_update_id(self, upd_id: int) -> None:
        now_iso = datetime.now(tz=MYT).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO telegram_bot_state (state_key, state_val, updated_at_iso)
                VALUES ('last_update_id', ?, ?)
                ON CONFLICT(state_key) DO UPDATE SET
                    state_val = excluded.state_val,
                    updated_at_iso = excluded.updated_at_iso
                """,
                (str(upd_id), now_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def is_message_processed(self, chat_id: str, message_id: int) -> bool:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT 1 FROM telegram_group_actions WHERE chat_id = ? AND message_id = ? LIMIT 1",
                (str(chat_id), int(message_id)),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def record_action(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO telegram_group_actions (
                    processed_at_iso, processed_epoch, update_id, chat_id, message_id,
                    sender_id, sender_name, action_type, lang_code, mood_code,
                    incoming_text, bot_reply_text, matched_game_title,
                    shopee_product_code, bot_reply_msg_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["processed_at_iso"],
                    int(rec["processed_epoch"]),
                    int(rec["update_id"]),
                    str(rec["chat_id"]),
                    int(rec["message_id"]),
                    str(rec.get("sender_id") or ""),
                    str(rec.get("sender_name") or ""),
                    str(rec["action_type"]),
                    str(rec.get("lang_code") or "BM"),
                    str(rec.get("mood_code") or ""),
                    str(rec.get("incoming_text") or ""),
                    str(rec.get("bot_reply_text") or ""),
                    str(rec.get("matched_game_title") or ""),
                    str(rec.get("shopee_product_code") or ""),
                    int(rec.get("bot_reply_msg_id") or 0),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_size_guard()
        _clean_wal(self.db_path)

    def match_shopee_product_readonly(self, message_text: str) -> Optional[Dict[str, Any]]:
        """Memadankan soalan ahli dengan produk sebenar dalam `ps2_shopee_products.db?mode=ro`."""
        low = (message_text or "").lower()
        triggers: List[str] = cast(List[str], GUARD_V25["product_triggers"])
        if not any(t in low for t in triggers):
            return None

        conn = _open_readonly_sqlite(SHOPEE_PRODUCTS_DB_PATH)
        if conn is None:
            return None
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            return None

        best_prod: Optional[Dict[str, Any]] = None
        best_score = 0
        for p in rows:
            kws = [k.strip().lower() for k in str(p.get("target_keywords") or "").split(",") if k.strip()]
            score = sum(2 for k in kws if k in low)
            if "matrix" in low and str(p.get("compatibility")) == "MATRIX_ONLY":
                score += 3
            if any(x in low for x in ("fmcb", "opentuna", "lens", "calar", "fat", "slim", "mod card")) and str(p.get("compatibility")) == "NON_MATRIX_OPL_SET":
                score += 3
            if score > best_score:
                best_score = score
                best_prod = p

        if best_prod is not None:
            return best_prod

        by_code = {str(r["product_code"]): r for r in rows}
        picked = ps2art_redis.pick_least_used_item("v25_tg_shopee_fallback", list(by_code.keys()))
        return by_code.get(picked or "", rows[0])

    def lookup_game_in_catalog_readonly(self, message_text: str) -> Optional[Dict[str, Any]]:
        """Mencari tajuk permainan PS2 yang disebut oleh ahli dalam `ps2_skraper_catalog.db?mode=ro`."""
        words = [w for w in re.findall(r"[a-zA-Z0-9]{4,}", (message_text or "").lower()) if w not in ("game", "ps2", "playstation", "boleh", "macam", "mana", "saya", "korang", "yang", "untuk", "dengan", "play", "this", "that", "have", "what")]
        if not words:
            return None

        conn = _open_readonly_sqlite(SKRAPER_CATALOG_DB_PATH)
        if conn is None:
            return None
        conn.row_factory = sqlite3.Row
        try:
            # Pilih kata kunci paling panjang/unik dahulu
            words.sort(key=len, reverse=True)
            for token in words[:3]:
                row = conn.execute(
                    """
                    SELECT title, region, release_year, developer, publisher, genre, players, synopsis_en
                    FROM skraper_games
                    WHERE catalog_status = 'READY' AND LOWER(title) LIKE ?
                    LIMIT 1
                    """,
                    (f"%{token}%",),
                ).fetchone()
                if row:
                    return dict(row)
            return None
        finally:
            conn.close()


# ==============================================================================
# 5. KLIEN TELEGRAM GROUP MODERATOR & PENJANA BALASAN STATELESS (`V02`)
# ==============================================================================
class TelegramGroupBotClient:
    def __init__(self, base_url: str, group_id: str) -> None:
        if not base_url or not group_id:
            raise RuntimeError("Kredensial Bot Token atau PS2XX_TG_GROUP_ID tiada dalam V01_telegram_config.")
        self.base_url = base_url.rstrip("/")
        self.group_id = str(group_id).strip()
        self.bot_user_id: int = 0

    def get_bot_id(self) -> int:
        if self.bot_user_id > 0:
            return self.bot_user_id
        try:
            r = requests.get(f"{self.base_url}/getMe", timeout=15)
            if r.status_code == 200 and r.json().get("ok"):
                self.bot_user_id = int((r.json().get("result") or {}).get("id") or 0)
        except Exception:
            pass
        return self.bot_user_id

    def fetch_updates(self, offset: int = 0, limit: int = 60) -> List[Dict[str, Any]]:
        payload: Dict[str, Any] = {
            "limit": limit,
            "timeout": 2,
            "allowed_updates": ["message"],
        }
        if offset > 0:
            payload["offset"] = offset
        resp = requests.post(f"{self.base_url}/getUpdates", json=payload, timeout=20)
        data = resp.json()
        if resp.status_code != 200 or not data.get("ok"):
            return []
        return cast(List[Dict[str, Any]], data.get("result") or [])

    def delete_spam_message(self, message_id: int) -> bool:
        try:
            r = requests.post(
                f"{self.base_url}/deleteMessage",
                json={"chat_id": self.group_id, "message_id": int(message_id)},
                timeout=15,
            )
            return r.status_code == 200 and bool(r.json().get("ok"))
        except Exception:
            return False

    def send_group_reply(self, text: str, reply_to_message_id: int) -> int:
        try:
            r = requests.post(
                f"{self.base_url}/sendMessage",
                json={
                    "chat_id": self.group_id,
                    "text": text,
                    "reply_to_message_id": int(reply_to_message_id),
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if r.status_code == 200 and r.json().get("ok"):
                return int((r.json().get("result") or {}).get("message_id") or 0)
        except Exception:
            pass
        return 0


def generate_group_ai_reply(
    *,
    incoming_text: str,
    sender_name: str,
    lang: str,
    matched_game: Optional[Dict[str, Any]],
    matched_product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, str],
    templates_bundle: Dict[str, str],
    mood: Dict[str, Any],
) -> str:
    self_ref = random.choice(["admin", "min"]) if lang == "BM" else "I"
    sys_prompt = (
        prompts_bundle["bm_system"].format(self_ref=self_ref)
        if lang == "BM"
        else prompts_bundle["en_system"]
    )

    context_lines: List[str] = []
    if matched_game:
        syn_short = normalize_mojibake(str(matched_game.get("synopsis_en") or ""))[:420]
        context_lines.append(
            f"FAKTA GAME PS2 DITEMUI: {matched_game['title']} ({matched_game.get('region')}, {matched_game.get('release_year')}) | "
            f"Pembangun: {matched_game.get('developer')} | Genre: {matched_game.get('genre')} | Ringkasan: {syn_short}"
        )
    if matched_product:
        context_lines.append(
            f"PRODUK SHOPEE BERKAITAN: {matched_product['product_name']} ({matched_product['game_count_hint']}) | "
            f"Kesesuaian: {matched_product['compatibility']}"
        )

    ctx_block = ("\n".join(context_lines) + "\n\n") if context_lines else ""
    if lang == "BM":
        user_prompt = (
            f"{ctx_block}"
            f"MESEJ PELAWAT ({sender_name}): \"{incoming_text}\"\n\n"
            f"Tulis balasan mesra dan padat dalam Bahasa Melayu Malaysia (120-360 aksara, tanpa pautan dan tanpa emoji):"
        )
    else:
        user_prompt = (
            f"{ctx_block}"
            f"VISITOR MESSAGE ({sender_name}): \"{incoming_text}\"\n\n"
            f"Write a friendly, concise reply in English (120-360 characters, no links and no emojis):"
        )

    ai_reply = ""
    for _ in range(1, 4):
        res = tg_llm.generate_stateless(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            mood=mood,
        )
        cleaned = clean_ai_group_reply(str(res.get("text") or ""), lang=lang, self_ref=self_ref)
        fitted = trim_reply_sentence(cleaned, max_chars=360)
        if len(fitted) >= 45 and not _RE_META_REFUSAL.search(fitted):
            ai_reply = fitted
            break

    if not ai_reply:
        if lang == "BM":
            ai_reply = (
                f"Terima kasih singgah sembang kat sini {sender_name}! Kalau nak tanya apa-apa pasal game PS2 "
                f"atau cara main guna pendrive dan kad OPL, boleh terus kongsi kat sini."
            )
        else:
            ai_reply = (
                f"Thanks for dropping by {sender_name}! Feel free to share your favorite PS2 classics "
                f"or ask anything about PlayStation 2 setups here."
            )

    if matched_product:
        if lang == "BM":
            cta_clean = _sanitize_plain_text(str(matched_product.get("cta_comment_template") or ""))
            g_list = str(matched_product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip()
            return templates_bundle["REPLY_WITH_SHOPEE_BM"].format(
                ai_reply=ai_reply,
                cta_comment_template=cta_clean,
                game_list_url=g_list,
            ).strip()
        p_name = _sanitize_plain_text(str(matched_product.get("product_name") or "PS2 Plug & Play USB Drive"))
        g_hint = re.sub(r"\bhingga\b", "to", str(matched_product.get("game_count_hint") or "PS2 Games"), flags=re.IGNORECASE)
        s_url = str(matched_product.get("shopee_url") or SHOPEE_STORE_SHORT_URL).strip()
        g_list = str(matched_product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip()
        return templates_bundle["REPLY_WITH_SHOPEE_EN"].format(
            ai_reply=ai_reply,
            product_name=p_name,
            game_count_hint=g_hint,
            shopee_url=s_url,
            game_list_url=g_list,
        ).strip()

    tpl_org = templates_bundle["REPLY_ORGANIC_BM" if lang == "BM" else "REPLY_ORGANIC_EN"]
    return tpl_org.format(ai_reply=ai_reply).strip()


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`V25`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="V25: Penjaga Anti-Spam & Pembalas Pintar Group Telegram (Komuniti & Sembang PS2 Retro)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa hantar atau padam mesej di Telegram.")
    parser.add_argument("--limit", type=int, default=8, help="Had maksimum balasan AI per larian (lalai: 8).")
    args = parser.parse_args()

    t_start = time.time()
    max_replies = max(1, min(15, int(args.limit)))

    cfg_ok, cfg_errs = tg_cfg.validate(require_mtproto=False)
    if not cfg_ok:
        raise RuntimeError(f"Konfigurasi V01_telegram_config tidak lengkap: {cfg_errs}")

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("v25_tg_group_mod_lock", ttl_seconds=480)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses V25 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = TelegramGroupModStore(TG_GROUP_MOD_DB_PATH)
        prompts_bundle = load_v25_prompts_txt()
        templates_bundle = load_v25_templates_txt()

        bot_client = TelegramGroupBotClient(
            base_url=tg_cfg.bot_api_base_url,
            group_id=tg_cfg.group_id,
        )
        bot_id = bot_client.get_bot_id()
        last_upd_id = store.get_last_update_id()

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PENJAGA & PEMBALAS PINTAR GROUP TELEGRAM (V25)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE GROUP MODERATOR'} | "
                f"Group ID: {tg_cfg.group_id} | Had Balasan AI: {max_replies} | Offset: {last_upd_id}[/dim]",
                border_style="cyan",
            )
        )

        updates = bot_client.fetch_updates(offset=(last_upd_id + 1 if last_upd_id > 0 else 0), limit=80)
        max_seen_upd = last_upd_id
        spam_deleted_cnt = 0
        welcomed_cnt = 0
        replied_cnt = 0
        skipped_cnt = 0
        action_logs: List[Dict[str, Any]] = []

        # Jika mod --dry-run dan tiada mesej tertunggak dalam getUpdates, jalankan 2 simulasi contoh (BM & EN)
        if args.dry_run and not updates:
            console.print("[yellow]ℹ️ Tiada mesej baharu dalam getUpdates Telegram; menjalankan 2 simulasi contoh (BM & EN)...[/yellow]")
            sample_cases = [
                ("AbangDin_Retro", "Min, PS2 Slim saya lens dah tak baca disk. Pendrive mana yang sesuai ye?"),
                ("RetroCollector_UK", "Anyone here still playing TimeSplitters 2 on PS2? That game was legendary!"),
            ]
            try:
                for idx_s, (s_name, s_text) in enumerate(sample_cases, 1):
                    lang = detect_visitor_language(s_text)
                    m_game = store.lookup_game_in_catalog_readonly(s_text)
                    m_prod = store.match_shopee_product_readonly(s_text)
                    mood = tg_llm.get_mood()
                    rep_txt = generate_group_ai_reply(
                        incoming_text=s_text,
                        sender_name=s_name,
                        lang=lang,
                        matched_game=m_game,
                        matched_product=m_prod,
                        prompts_bundle=prompts_bundle,
                        templates_bundle=templates_bundle,
                        mood=mood,
                    )
                    console.print(
                        Panel(
                            f"[bold yellow]Pelawat ({s_name} | {lang}):[/bold yellow] {s_text}\n\n"
                            f"[bold green]Balasan Bot V25 ({mood['code']}):[/bold green]\n{rep_txt}",
                            title=f"Simulasi Group V25 #{idx_s}",
                            border_style="green",
                        )
                    )
            finally:
                tg_llm.unload()
            return

        try:
            for upd in updates:
                upd_id = int(upd.get("update_id") or 0)
                if upd_id > max_seen_upd:
                    max_seen_upd = upd_id

                msg = cast(Dict[str, Any], upd.get("message") or {})
                if not msg:
                    continue

                chat_id_str = str((msg.get("chat") or {}).get("id") or "")
                if chat_id_str != str(tg_cfg.group_id):
                    continue

                msg_id = int(msg.get("message_id") or 0)
                if msg_id <= 0 or store.is_message_processed(chat_id_str, msg_id):
                    skipped_cnt += 1
                    continue

                from_user = cast(Dict[str, Any], msg.get("from") or {})
                sender_id = int(from_user.get("id") or 0)
                is_bot_sender = bool(from_user.get("is_bot")) or (bot_id > 0 and sender_id == bot_id)
                is_channel_fwd = msg.get("sender_chat") is not None or bool(msg.get("is_automatic_forward"))

                # Abaikan mesej daripada Bot sendiri atau pos automatik yang diteruskan dari Channel
                if is_bot_sender or is_channel_fwd:
                    skipped_cnt += 1
                    continue

                sender_name = _sanitize_plain_text(
                    str(from_user.get("first_name") or from_user.get("username") or "Geng PS2")
                )

                # 1. Semak Ahli Baharu (`new_chat_members`)
                new_members = cast(List[Dict[str, Any]], msg.get("new_chat_members") or [])
                if new_members:
                    human_names = [
                        _sanitize_plain_text(str(m.get("first_name") or m.get("username") or "Ahli Baharu"))
                        for m in new_members
                        if not m.get("is_bot")
                    ]
                    if human_names:
                        joined_names = ", ".join(human_names)
                        welcome_text = templates_bundle["WELCOME_NEW_MEMBER_BM"].format(member_name=joined_names)
                        sent_w_id = 0 if args.dry_run else bot_client.send_group_reply(welcome_text, reply_to_message_id=msg_id)
                        welcomed_cnt += 1
                        if not args.dry_run:
                            store.record_action(
                                {
                                    "processed_at_iso": now_myt.isoformat(),
                                    "processed_epoch": now_epoch,
                                    "update_id": upd_id,
                                    "chat_id": chat_id_str,
                                    "message_id": msg_id,
                                    "sender_id": str(sender_id),
                                    "sender_name": joined_names,
                                    "action_type": "WELCOME_NEW_MEMBER",
                                    "lang_code": "BM",
                                    "incoming_text": "NEW_MEMBER_JOIN",
                                    "bot_reply_text": welcome_text,
                                    "bot_reply_msg_id": sent_w_id,
                                }
                            )
                    continue

                raw_text = str(msg.get("text") or msg.get("caption") or "").strip()
                if not raw_text:
                    skipped_cnt += 1
                    continue

                # 2. Semak Spam & Pautan Luaran Berbahaya -> Padam Serta-Merta
                is_spam, spam_reason = detect_spam_violation(raw_text)
                if is_spam:
                    del_ok = False if args.dry_run else bot_client.delete_spam_message(msg_id)
                    spam_deleted_cnt += 1
                    console.print(f"[bold red]🗑️ Spam dipadam (msg_id={msg_id} | {spam_reason}):[/bold red] {raw_text[:80]}")
                    if not args.dry_run:
                        store.record_action(
                            {
                                "processed_at_iso": now_myt.isoformat(),
                                "processed_epoch": now_epoch,
                                "update_id": upd_id,
                                "chat_id": chat_id_str,
                                "message_id": msg_id,
                                "sender_id": str(sender_id),
                                "sender_name": sender_name,
                                "action_type": f"SPAM_DELETED:{spam_reason}",
                                "incoming_text": raw_text[:300],
                                "bot_reply_text": f"DELETED={del_ok}",
                            }
                        )
                    continue

                # 3. Balas Komen / Soalan Pelawat Secara Pintar (Sehingga `max_replies` per larian)
                if replied_cnt >= max_replies:
                    skipped_cnt += 1
                    continue

                lang = detect_visitor_language(raw_text)
                matched_game = store.lookup_game_in_catalog_readonly(raw_text)
                matched_product = store.match_shopee_product_readonly(raw_text)
                chosen_mood = tg_llm.get_mood()

                reply_text = generate_group_ai_reply(
                    incoming_text=raw_text,
                    sender_name=sender_name,
                    lang=lang,
                    matched_game=matched_game,
                    matched_product=matched_product,
                    prompts_bundle=prompts_bundle,
                    templates_bundle=templates_bundle,
                    mood=chosen_mood,
                )

                sent_rep_id = 0 if args.dry_run else bot_client.send_group_reply(reply_text, reply_to_message_id=msg_id)
                replied_cnt += 1

                g_title = str(matched_game["title"]) if matched_game else ""
                p_code = str(matched_product["product_code"]) if matched_product else ""

                console.print(
                    Panel(
                        f"[bold yellow]{sender_name} ({lang}):[/bold yellow] {raw_text}\n\n"
                        f"[bold green]Balasan V25 ({chosen_mood['code']} | Produk: {p_code or '-'}):[/bold green]\n{reply_text}",
                        title=f"Balasan Group #{replied_cnt} (msg_id={msg_id})",
                        border_style="green",
                    )
                )

                act_rec = {
                    "processed_at_iso": now_myt.isoformat(),
                    "processed_epoch": now_epoch,
                    "update_id": upd_id,
                    "chat_id": chat_id_str,
                    "message_id": msg_id,
                    "sender_id": str(sender_id),
                    "sender_name": sender_name,
                    "action_type": "AI_VISITOR_REPLY",
                    "lang_code": lang,
                    "mood_code": chosen_mood["code"],
                    "incoming_text": raw_text[:400],
                    "bot_reply_text": reply_text,
                    "matched_game_title": g_title,
                    "shopee_product_code": p_code,
                    "bot_reply_msg_id": sent_rep_id,
                }
                action_logs.append(act_rec)
                if not args.dry_run:
                    store.record_action(act_rec)
        finally:
            tg_llm.unload()

        if not args.dry_run and max_seen_upd > last_upd_id:
            store.set_last_update_id(max_seen_upd)

        elapsed = round(time.time() - t_start, 2)
        report_payload = {
            "run_at_iso": now_myt.isoformat(),
            "dry_run": args.dry_run,
            "group_id": tg_cfg.group_id,
            "updates_scanned": len(updates),
            "spam_deleted": spam_deleted_cnt,
            "new_members_welcomed": welcomed_cnt,
            "visitor_replies_sent": replied_cnt,
            "skipped": skipped_cnt,
            "elapsed_sec": elapsed,
            "actions": action_logs,
        }
        LAST_REPORT_JSON.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")

        tbl = Table(title="Laporan Penjaga & Pembalas Group Telegram (V25)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Metrik", style="bold white")
        tbl.add_column("Nilai", style="cyan")
        tbl.add_row("Kemas Kini Diimbas", str(len(updates)))
        tbl.add_row("Spam Dipadam", str(spam_deleted_cnt))
        tbl.add_row("Ahli Baharu Dialukan", str(welcomed_cnt))
        tbl.add_row("Balasan AI Dihantar", f"{replied_cnt} / {max_replies}")
        tbl.add_row("Masa Siap", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("v25_tg_group_mod_lock", lock_token)


if __name__ == "__main__":
    main()
