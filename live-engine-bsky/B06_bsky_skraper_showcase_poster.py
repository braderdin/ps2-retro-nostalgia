#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN KATALOG VISUAL & VIDEO BLUESKY (B06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B06_bsky_skraper_showcase_poster.py
#
# SENI BINA CONNECTED THREAD 3 PERINGKAT (BLUESKY AT PROTOCOL):
# 1. POST #1 (Root): Album 2 Gambar (Box 2D + Screenshot) + Kapsyen AI #1
#    (Stateless 1-Call, <= 285 grapheme, sinopsis rasmi + emoji templat).
# 2. REPLY #1 (Child of Root): Video Gameplay .mp4 (dimuat naik ke
#    video.bsky.app sehingga JOB_STATE_COMPLETED) + Kapsyen Sambungan AI #2
#    (Stateless 1-Call berasingan, <= 285 grapheme).
# 3. REPLY #2 (Child of Reply #1):
#    - 80% Larian: Promosi Produk Shopee + Kad Pautan Luar (embed.external).
#    - 20% Larian: Soalan Interaksi Komuniti PS2 (tanpa pautan).
#
# KAWALAN PANGKALAN DATA:
# - Baca & Tulis : `data/ps2_bsky_skraper_history.db` sahaja.
# - Baca Sahaja  : `data/ps2_skraper_catalog.db` (?mode=ro).
# ==============================================================================

import argparse
import hashlib
import importlib.util
import io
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
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from llama_cpp import Llama
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"

for p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _load_env_fallback() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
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
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
f04 = _load_module("F04_scraper_vector_sharded", ENGINE_F_DIR / "F04_scraper_vector_sharded.py")

ps2art_redis = f03.ps2art_redis
ps2art_vector = f04.ps2art_vector

MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# 1 Fail Baca & Tulis Sahaja
BSKY_SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_bsky_skraper_history.db"
# 1 Fail Baca Sahaja (?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "b06_last_bsky_showcase.json"

BSKY_PDS_DEFAULT: str = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_VIDEO_SERVICE: str = "https://video.bsky.app"
BSKY_HANDLE: str = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
BSKY_APP_PASSWORD: str = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()

BSKY_SAFE_MAX_GRAPHEMES: int = 285
BSKY_HARD_PROTOCOL_LIMIT: int = 300
BSKY_MAX_IMAGE_BYTES: int = 930_000  # Had Bluesky 1,000,000 bytes
BSKY_MAX_TOKENS: int = 2500

# ==============================================================================
# 1. EMPAT MOOD PENALAAN STABIL UNTUK MODEL 4B (STATELESS)
# ==============================================================================
AI_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "name": "Mod 1 :: Fakta Sinopsis Ketat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style": (
            "Gaya ringkas, padat, dan berfakta tepat berdasarkan sinopsis rasmi tanpa menambah cerita rekaan."
        ),
    },
    {
        "code": "M2_ULASAN_KOLEKTOR",
        "name": "Mod 2 :: Ulasan Kolektor Retro",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya santai seorang pengumpul khazanah PS2 berusia 35 tahun di Malaysia yang mengulas keunikan "
            "tajuk dan tahun keluaran permainan ini."
        ),
    },
    {
        "code": "M3_PLOT_SINEMATIK",
        "name": "Mod 3 :: Hook Plot & Misi Utama",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya penceritaan menarik yang menonjolkan misi atau konflik utama permainan ini dalam Bahasa "
            "Melayu Malaysia semula jadi."
        ),
    },
    {
        "code": "M4_NOSTALGIA_EKSPRESIF",
        "name": "Mod 4 :: Nostalgia Ruang Tamu 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style": (
            "Gaya mesra yang menggamit kenangan lepak main PS2 di ruang tamu era 2000-an berpandukan fakta game."
        ),
    },
]

TEMPLATE_EMOJI_PAIRS: List[Tuple[str, str]] = [
    ("🎮", "✨"),
    ("🕹️", "🔥"),
    ("📀", "📺"),
    ("💾", "⚡"),
    ("🏆", "🎮"),
    ("👾", "🕹️"),
]

# 15 Templat Balasan Promosi Shopee (80% Larian)
SHOPEE_REPLY_TEMPLATES_15: List[str] = [
    "🎮 Rindu nak layan {title} atau game klasik PS2 kat rumah tanpa pening CD calar? Tengok {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🕹️ Konsol PS2 kat rumah lens dah lemah? Terus main {title} guna {product_name} ({game_hint}) kat Shopee:\n👉 {shopee_url}",
    "💾 Nak simpan koleksi klasik macam {title} dalam satu storan kemas? Semak {product_name} ({game_hint}) kat sini:\n👉 {shopee_url}",
    "🔥 Hujung minggu ni jom hidupkan balik PS2 lama untuk layan {title}! Usha {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}",
    "⚡ Cucuk je terus keluar menu OPL & boleh pilih sendiri game macam {title}! Tengok {product_name} kat sini:\n👉 {shopee_url}",
    "🛒 Khas untuk geng PS2 Fat & Slim di Malaysia! Semak kesesuaian {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}",
    "📀 Dah penat tiup disk calar tapi masih sangkut kat skrin merah? Beralih ke {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🏆 Ramai geng 30-an dah hidupkan balik PS2 masing-masing untuk layan {title}! Tengok {product_name} kat sini:\n👉 {shopee_url}",
    "✨ Tak perlu buka skru atau ubah suai dalaman konsol—terus main {title} guna {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🚀 Nak marathon game {genre} klasik era PS2 hujung minggu ni? Pilih kapasiti {product_name} di Shopee:\n👉 {shopee_url}",
    "🛡️ Setiap unit {product_name} diuji satu per satu sebelum pos supaya {title} jalan lancar! Semak di sini:\n👉 {shopee_url}",
    "🎯 Boleh pilih sendiri senarai tajuk PS2 kegemaran termasuk {title}! Klik pautan {product_name} kat bawah:\n👉 {shopee_url}",
    "📺 Hidupkan suasana kedai game zaman sekolah terus di TV ruang tamu! Usha {product_name} ({game_hint}) kat sini:\n👉 {shopee_url}",
    "📦 Penghantaran pantas dari Malaysia & dibungkus kemas! Tempah {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}",
    "🌟 Plug, Play & terus mengimbau kenangan {title}! Klik pautan rasmi {product_name} di Shopee kami:\n👉 {shopee_url}",
]

# 15 Templat Balasan Interaksi Komuniti (20% Larian - Tanpa Link)
INTERACTION_REPLY_TEMPLATES_15: List[str] = [
    "🎮 Siapa kat sini pernah layan {title} ({release_year}) masa zaman PS2 dulu? Sempat habiskan sampai tamat ke?",
    "🕹️ Tengok kotak dengan klip gameplay {title} ni memang menggamit memori! Bahagian mana paling best bagi korang?",
    "📺 Kalau korang hidupkan semula PS2 hari ni, tajuk {genre} macam {title} ni masuk dalam senarai wajib main tak?",
    "💾 Masa layan game era {release_year} macam {title} dulu, berapa banyak ruang Memory Card 8MB korang habis untuk save data?",
    "🔥 Dulu korang main {title} jenis redah misi sendiri atau jenis catat kod cheat atas kertas buku latihan? 😆",
    "👾 Antara banyak-banyak koleksi PS2 keluaran {release_year}, korang bagi berapa bintang untuk {title} ni?",
    "🏆 Siapa masih simpan lagi salinan atau save data lama {title} kat rumah sampai sekarang? Memang otai sejati!",
    "⚡ Tengok aksi gameplay {title} ni terus teringat zaman lepak depan TV kotak lepas balik sekolah kan? 🌟",
    "🎯 Pernah terlepas pandang tajuk {title} ni dulu, atau memang salah satu game kegemaran korang zaman PS2?",
    "🕹️ Kalau ada member lama yang pernah layan game {genre} sama-sama dulu, mesti terus teringat kenangan lama bila nampak {title}!",
    "💬 Satu perkataan untuk menggambarkan suasana permainan {title} ({release_year}) di PlayStation 2—apa pilihan korang?",
    "🎮 Dulu korang jenis main solo habiskan cerita {title}, atau bergilir-gilir alat kawalan dengan adik-beradik kat ruang tamu?",
    "📀 Nasib baik zaman sekarang boleh simpan ribuan khazanah PS2 macam {title} dalam storan USB tanpa risau cakera calar lagi!",
    "🌟 Antara kulit kotak depan dengan paparan gameplay {title} tadi, mana satu yang paling buat korang rasa nostalgia?",
    "🔥 Kalau diberi peluang main semula {title} hujung minggu ni, agak-agak masih ingat lagi tak kawalan butang dia? 😄",
]

INDONESIAN_REPLACEMENTS: List[Tuple[str, str]] = [
    (r"\bayo\b", "jom"),
    (r"\byuk\b", "jom"),
    (r"\bbisa\b", "boleh"),
    (r"\bbanget\b", "sangat"),
    (r"\bnggak\b", "tak"),
    (r"\bngak\b", "tak"),
    (r"\bgak\b", "tak"),
    (r"\bbikin\b", "buat"),
    (r"\bgampang\b", "senang"),
    (r"\bcobain\b", "cuba"),
    (r"\bcoba\b", "cuba"),
    (r"\bcocok\b", "sesuai"),
    (r"\bkalian\b", "korang"),
    (r"\bteman-teman\b", "kawan-kawan"),
    (r"\bkeren\b", "hebat"),
    (r"\bseru\b", "menarik"),
    (r"\bgame ini\b", "game ni"),
    (r"\bkerusakan\b", "kerosakan"),
    (r"\brusak\b", "rosak"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\banda\b", "korang"),
    (r"\blegendaris\b", "legenda"),
    (r"\bbawaan\b", "terbina"),
    (r"\bberesonans\b", "bergema"),
    (r"\baku\b", "min"),
    (r"\bsaya\b", "min"),
]

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)


# ==============================================================================
# 2. PENGIRA GRAPHEME UNICODE & PEMBINA FACETS UTF-8 BLUESKY
# ==============================================================================
def _is_regional_indicator(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_extending_codepoint(cp: int, cat: str) -> bool:
    if cat in ("Mn", "Mc", "Me"):
        return True
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:
        return True
    if 0x1F3FB <= cp <= 0x1F3FF:
        return True
    return False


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
        if _is_regional_indicator(cp) and i < n and _is_regional_indicator(ord(text[i])):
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
            if _is_extending_codepoint(nxt_cp, nxt_cat):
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
        byte_start = len(text[: m.start()].encode("utf-8"))
        byte_end = len(text[:end_char].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url_val}],
            }
        )
    for m in re.finditer(r"(?:^|(?<=\s))#([A-Za-z0-9_]{2,40})", text):
        byte_start = len(text[: m.start()].encode("utf-8"))
        byte_end = len(text[: m.end()].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}],
            }
        )
    facets.sort(key=lambda f: f["index"]["byteStart"])
    return facets


# ==============================================================================
# 3. PENGURUS PANGKALAN DATA TUNGGAL (`ps2_bsky_skraper_history.db`)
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


def _clean_skraper_title(raw_title: str) -> str:
    t = re.sub(r"\s+", " ", raw_title).strip()
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


class BskySkraperStore:
    def __init__(self, db_path: Path = BSKY_SKRAPER_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bsky_skraper_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    cycle_no INTEGER NOT NULL DEFAULT 1,
                    game_uid TEXT NOT NULL,
                    ss_game_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    region TEXT DEFAULT '',
                    mood_code TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    post1_caption TEXT NOT NULL,
                    post1_graphemes INTEGER NOT NULL,
                    post2_caption TEXT NOT NULL,
                    post2_graphemes INTEGER NOT NULL,
                    reply2_text TEXT NOT NULL,
                    reply2_graphemes INTEGER NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    post1_album_uri TEXT DEFAULT '',
                    post1_album_cid TEXT DEFAULT '',
                    reply1_video_uri TEXT DEFAULT '',
                    reply1_video_cid TEXT DEFAULT '',
                    reply2_uri TEXT DEFAULT '',
                    reply2_cid TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsh_cycle_uid ON bsky_skraper_history(cycle_no, game_uid)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsh_epoch ON bsky_skraper_history(posted_epoch DESC)")

            # Salin jadual shopee_products jika belum wujud supaya 100% kendiri dalam 1 .db
            has_shopee = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='shopee_products'"
            ).fetchone()[0]
            if not has_shopee:
                src_shopee = DATA_DIR / "ps2_shopee_products.db"
                if src_shopee.exists():
                    s_conn = sqlite3.connect(f"file:{src_shopee.resolve()}?mode=ro", uri=True)
                    try:
                        sch = s_conn.execute(
                            "SELECT sql FROM sqlite_master WHERE type='table' AND name='shopee_products'"
                        ).fetchone()
                        if sch and sch[0]:
                            conn.execute(sch[0])
                            rows = s_conn.execute("SELECT * FROM shopee_products").fetchall()
                            if rows:
                                ph = ",".join(["?"] * len(rows[0]))
                                conn.executemany(f"INSERT INTO shopee_products VALUES ({ph})", rows)
                    finally:
                        s_conn.close()
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_current_cycle(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT MAX(cycle_no) FROM bsky_skraper_history").fetchone()
            val = int(row[0]) if (row and row[0] is not None) else 1
            return max(1, val)
        finally:
            conn.close()

    def get_posted_uids_in_cycle(self, cycle_no: int) -> set:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT game_uid FROM bsky_skraper_history WHERE cycle_no = ?",
                (cycle_no,),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recent_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM bsky_skraper_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def select_next_game_readonly(self, forced_title: str = "") -> Tuple[Optional[Dict[str, Any]], int]:
        """Membaca `ps2_skraper_catalog.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        if not SKRAPER_CATALOG_DB_PATH.exists():
            raise FileNotFoundError(f"Katalog Skraper tidak ditemui: {SKRAPER_CATALOG_DB_PATH}")

        cycle_no = self.get_current_cycle()
        posted_uids = self.get_posted_uids_in_cycle(cycle_no)

        ro_uri = f"file:{SKRAPER_CATALOG_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            if forced_title.strip():
                row = conn.execute(
                    """
                    SELECT *
                    FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND box2d_uploaded = 1
                      AND screenshot_uploaded = 1
                      AND video_uploaded = 1
                      AND LOWER(title) LIKE ?
                    LIMIT 1
                    """,
                    (f"%{forced_title.strip().lower()}%",),
                ).fetchone()
                if row:
                    g = dict(row)
                    g["clean_title"] = _clean_skraper_title(str(g["title"]))
                    return g, cycle_no

            rows = conn.execute(
                """
                SELECT *
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND box2d_uploaded = 1
                  AND screenshot_uploaded = 1
                  AND video_uploaded = 1
                  AND LENGTH(TRIM(box2d_proxy_url)) > 10
                  AND LENGTH(TRIM(screenshot_proxy_url)) > 10
                  AND LENGTH(TRIM(video_proxy_url)) > 10
                  AND LENGTH(TRIM(synopsis_en)) >= 60
                ORDER BY RANDOM()
                LIMIT 80
                """
            ).fetchall()

            unposted = [dict(r) for r in rows if str(r["game_uid"]) not in posted_uids]
            if not unposted and rows:
                # Semak jika semua tajuk READY dalam katalog sudah disiarkan pada pusingan ini
                total_ready = conn.execute(
                    """
                    SELECT COUNT(*) FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND box2d_uploaded = 1
                      AND screenshot_uploaded = 1
                      AND video_uploaded = 1
                    """
                ).fetchone()[0]
                if len(posted_uids) >= int(total_ready):
                    cycle_no += 1
                unposted = [dict(r) for r in rows]

            if not unposted:
                return None, cycle_no

            chosen = random.choice(unposted)
            chosen["clean_title"] = _clean_skraper_title(str(chosen["title"]))
            return chosen, cycle_no
        finally:
            conn.close()

    def pick_rotating_shopee_product(self, recent: List[Dict[str, Any]]) -> Dict[str, Any]:
        last_code = str(recent[0].get("shopee_product_code", "")) if recent else ""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY times_promoted ASC, id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            raise RuntimeError("Tiada produk aktif dalam shopee_products (ps2_bsky_skraper_history.db).")

        pool = [r for r in rows if str(r["product_code"]) != last_code] or rows
        by_code = {str(r["product_code"]): r for r in pool}
        picked = ps2art_redis.pick_least_used_item(
            pool_name="b06_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=[last_code] if last_code else [],
        )
        return by_code.get(picked or "", pool[0])

    def save_record(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO bsky_skraper_history (
                    posted_at_iso, posted_epoch, cycle_no, game_uid, ss_game_id,
                    title, region, mood_code, reply_mode, post1_caption,
                    post1_graphemes, post2_caption, post2_graphemes, reply2_text,
                    reply2_graphemes, shopee_product_code, shopee_url,
                    post1_album_uri, post1_album_cid, reply1_video_uri,
                    reply1_video_cid, reply2_uri, reply2_cid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["cycle_no"],
                    rec["game_uid"],
                    rec["ss_game_id"],
                    rec["title"],
                    rec["region"],
                    rec["mood_code"],
                    rec["reply_mode"],
                    rec["post1_caption"],
                    rec["post1_graphemes"],
                    rec["post2_caption"],
                    rec["post2_graphemes"],
                    rec["reply2_text"],
                    rec["reply2_graphemes"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["post1_album_uri"],
                    rec["post1_album_cid"],
                    rec["reply1_video_uri"],
                    rec["reply1_video_cid"],
                    rec["reply2_uri"],
                    rec["reply2_cid"],
                ),
            )
            if rec["shopee_product_code"]:
                conn.execute(
                    """
                    UPDATE shopee_products
                    SET times_promoted = times_promoted + 1,
                        last_promoted_at = ?
                    WHERE product_code = ?
                    """,
                    (rec["posted_at_iso"], rec["shopee_product_code"]),
                )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 4. ENJIN PENJANA KAPSYEN STATELESS (QWEN 3.5 4B — <= 285 GRAPHEME)
# ==============================================================================
def load_qwen_llm() -> Llama:
    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]⏳ Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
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


def _scrub_bm_malaysia(raw_text: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:kapsyen|cerita|hasil|output|post|ayat|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]

    for pat, repl in INDONESIAN_REPLACEMENTS:
        txt = re.sub(pat, repl, txt, flags=re.IGNORECASE)

    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", txt)
    txt = re.sub(r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)[,!.]?\s*", "", txt, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", txt).strip()


def _fit_complete_sentence_under_budget(text: str, max_g: int) -> Optional[str]:
    if count_graphemes(text) <= max_g:
        no_em = re.sub(r"[\s\U0001F300-\U0001FAFF\u2600-\u27BF]+$", "", text).strip()
        if no_em and no_em[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", no_em[:-1].lower())
            if words and words[-1] not in DANGLING_END_WORDS:
                return text

    sliced = truncate_by_graphemes(text, max_g)
    ends = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(ends):
        cand = sliced[:pos].strip()
        if count_graphemes(cand) >= 85:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if words and words[-1] not in DANGLING_END_WORDS:
                return cand
    return None


def _call_llm_stateless_thinking(
    llm: Llama,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = BSKY_MAX_TOKENS,
) -> str:
    """Menjalankan 1 panggilan inferens teks secara terasing (stateless) dalam mod THINKING dengan llm.reset()."""
    llm.reset()
    use_thinking = bool(mood.get("enable_thinking", True))
    if use_thinking:
        sys_msg = system_prompt.strip()
        usr_msg = (
            f"{user_prompt.strip()}\n\n"
            "(Fikirkan susunan idea dan pemilihan perkataan Bahasa Melayu Malaysia yang paling "
            "semula jadi secara ringkas dalam <think>...</think> dahulu, kemudian terus tulis "
            "jawapan akhir sahaja selepas </think>.)"
        )
    else:
        sys_msg = f"/no_think\n{system_prompt.strip()}"
        usr_msg = f"{user_prompt.strip()}\n/no_think"

    call_kwargs: Dict[str, Any] = {
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": usr_msg},
        ],
        "temperature": float(mood["temperature"]),
        "top_p": float(mood["top_p"]),
        "top_k": int(mood["top_k"]),
        "repeat_penalty": float(mood["repeat_penalty"]),
        "presence_penalty": 0.02,
        "frequency_penalty": 0.02,
        "max_tokens": max_tokens,
    }
    try:
        resp: Any = llm.create_chat_completion(
            **call_kwargs,
            chat_template_kwargs={"enable_thinking": use_thinking},
        )
    except TypeError:
        resp = llm.create_chat_completion(**call_kwargs)
    return str(resp["choices"][0]["message"].get("content") or "")


def generate_bluesky_showcase_captions(
    llm: Llama,
    mood: Dict[str, Any],
    game: Dict[str, Any],
) -> Tuple[str, str]:
    title = game["clean_title"]
    year = str(game.get("release_year") or "Era PS2").strip()
    genre = str(game.get("genre") or "Retro PS2").split(",")[0].strip()
    dev = str(game.get("developer") or "-").strip()
    synopsis = str(game.get("synopsis_en") or "")[:450]

    # --- PANGGILAN STATELESS #1: Kapsyen Post #1 (Album Box 2D + Screenshot) ---
    tags_p1 = "#PS2Malaysia #RetroGaming #PS2"
    suffix_p1 = f"\n\n{tags_p1}"
    max_body_p1 = BSKY_SAFE_MAX_GRAPHEMES - count_graphemes(suffix_p1) - 6  # ruang 2 emoji templat

    sys_p1 = (
        "Anda ialah 'min', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Bluesky "
        "'PS2 Retro Nostalgia'. Tulis dalam Bahasa Melayu Malaysia santai dan natural.\n"
        f"GAYA ({mood['name']}): {mood['style']}\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis 2 ayat pendek sahaja (165 hingga 215 aksara) memperkenalkan permainan PS2 ini berdasarkan sinopsis rasmi.\n"
        "2. DILARANG memulakan ayat dengan perkataan 'Geng,' atau 'Halo'. Terus masuk cerita.\n"
        "3. DILARANG guna perkataan Indonesia (bisa, banget, nggak, yuk, ayo, kalian, seru, keren, rusak, legendaris).\n"
        "4. JANGAN letak emoji, hashtag, harga RM, URL, atau sapaan waktu (pagi/petang/malam).\n"
        "5. Akhiri dengan ayat penuh bertanda noktah (.) atau tanda soal (?)."
    )
    usr_p1 = (
        f"Tajuk: {title} ({year}) | Genre: {genre} | Pembangun: {dev}\n"
        f"Sinopsis Rasmi: {synopsis}\n\n"
        "Tulis kapsyen ringkas Bluesky (165-215 aksara) untuk album gambar kulit kotak & screenshot game ini:"
    )

    post1_body = ""
    for _ in range(1, 6):
        raw1 = _call_llm_stateless_thinking(
            llm=llm,
            system_prompt=sys_p1,
            user_prompt=usr_p1,
            mood=mood,
            max_tokens=BSKY_MAX_TOKENS,
        )
        cleaned1 = _scrub_bm_malaysia(raw1)
        fitted1 = _fit_complete_sentence_under_budget(cleaned1, max_g=max_body_p1)
        if fitted1:
            post1_body = fitted1
            break

    if not post1_body:
        post1_body = (
            f"Antara khazanah {genre} menarik di PlayStation 2 keluaran {year}, {title} membawakan "
            f"pengalaman permainan klasik yang cukup mengasyikkan untuk dilayan semula hari ini."
        )

    em1_a, em1_b = random.choice(TEMPLATE_EMOJI_PAIRS)
    post1_final = f"{em1_a} {post1_body} {em1_b}{suffix_p1}"
    if count_graphemes(post1_final) > BSKY_SAFE_MAX_GRAPHEMES:
        post1_final = f"{post1_body}{suffix_p1}"

    # --- PANGGILAN STATELESS #2: Kapsyen Reply #1 (Video Gameplay .mp4) ---
    tags_p2 = "#PS2Gameplay #PS2"
    suffix_p2 = f"\n\n{tags_p2}"
    max_body_p2 = BSKY_SAFE_MAX_GRAPHEMES - count_graphemes(suffix_p2) - 6

    sys_p2 = (
        "Anda ialah 'min', pengendali akaun Bluesky 'PS2 Retro Nostalgia' di Malaysia.\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis 1 hingga 2 ayat sambungan pendek (165 hingga 220 aksara) untuk mengiringi klip video gameplay "
        "permainan PS2 ini selepas gambar kulit kotak di atas.\n"
        "2. Gambarkan suasana aksi atau cara main berdasarkan sinopsis rasmi dalam Bahasa Melayu Malaysia santai.\n"
        "3. DILARANG perkataan Indonesia, DILARANG emoji, DILARANG hashtag, DILARANG URL, dan wajib tamat dengan noktah (.) atau tanda soal (?)."
    )
    usr_p2 = (
        f"Tajuk: {title} ({year}) | Genre: {genre}\n"
        f"Sinopsis Rasmi: {synopsis}\n\n"
        "Tulis ayat sambungan pendek (165-220 aksara) untuk klip video gameplay PS2 ini:"
    )

    post2_body = ""
    for _ in range(1, 6):
        raw2 = _call_llm_stateless_thinking(
            llm=llm,
            system_prompt=sys_p2,
            user_prompt=usr_p2,
            mood=mood,
            max_tokens=BSKY_MAX_TOKENS,
        )
        cleaned2 = _scrub_bm_malaysia(raw2)
        fitted2 = _fit_complete_sentence_under_budget(cleaned2, max_g=max_body_p2)
        if fitted2:
            post2_body = fitted2
            break

    if not post2_body:
        post2_body = (
            f"Ini pula sedutan gameplay sebenar {title} di PS2—tengok sendiri rentak aksi dan paparan klasik "
            f"zaman era 2000-an ni."
        )

    em2_a, em2_b = random.choice(TEMPLATE_EMOJI_PAIRS)
    post2_final = f"{em2_a} {post2_body} {em2_b}{suffix_p2}"
    if count_graphemes(post2_final) > BSKY_SAFE_MAX_GRAPHEMES:
        post2_final = f"{post2_body}{suffix_p2}"

    return post1_final, post2_final


def format_shopee_tier_label(product: Dict[str, Any]) -> str:
    tier_clean = str(product.get("storage_tier") or "Pendrive PS2").replace("_", " ").title()
    compat = str(product.get("compatibility") or "")
    if compat == "MATRIX_ONLY":
        return f"{tier_clean} Khas PS2 Matrix"
    if compat == "NON_MATRIX_OPL_SET":
        return f"Set {tier_clean} + Mod Card FMCB/OpenTuna"
    if compat == "MOD_CARD_ONLY":
        return "Mod Card OPL + Code Breaker (PS2 Fat & Slim)"
    return f"{tier_clean} PS2 Plug & Play"


def build_reply2_content(
    game: Dict[str, Any],
    reply_mode: str,
    product: Optional[Dict[str, Any]],
) -> str:
    title = game["clean_title"]
    genre = str(game.get("genre") or "klasik").split(",")[0].strip()
    year = str(game.get("release_year") or "era PS2").strip()

    if reply_mode == "PROMO_SHOP_REPLY" and product:
        p_name = format_shopee_tier_label(product)
        hint = str(product.get("game_count_hint") or "koleksi game PS2").strip()
        url = str(product["shopee_url"]).strip()
        tpl = random.choice(SHOPEE_REPLY_TEMPLATES_15)
        rendered = tpl.format(
            title=title,
            genre=genre,
            product_name=p_name,
            game_hint=hint,
            shopee_url=url,
        )
        if count_graphemes(rendered) <= BSKY_SAFE_MAX_GRAPHEMES:
            return rendered
        return f"🎮 Nak layan {title} & koleksi klasik PS2 kat rumah? Semak {p_name}:\n👉 {url}"

    tpl_int = random.choice(INTERACTION_REPLY_TEMPLATES_15)
    rendered_int = tpl_int.format(title=title, genre=genre, release_year=year)
    if count_graphemes(rendered_int) <= BSKY_SAFE_MAX_GRAPHEMES:
        return rendered_int
    return f"🎮 Pernah layan {title} ({year}) masa zaman PS2 dulu? Komen sikit kenangan korang!"


# ==============================================================================
# 5. PEMUAT TURUN ASET PROKSI B2 & PENERBIT CONNECTED THREAD BLUESKY
# ==============================================================================
def download_and_prepare_image(url: str, tag: str) -> Tuple[bytes, int, int]:
    """Memuat turun gambar dari proksi B2 dan memampatkannya di bawah 930 KB untuk Bluesky."""
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    raw_bytes = resp.content

    with Image.open(io.BytesIO(raw_bytes)) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        max_side = 1280
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            w = max(1, int(w * scale))
            h = max(1, int(h * scale))
            rgb = rgb.resize((w, h), Image.Resampling.LANCZOS)

        for q in (90, 82, 74, 65):
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=q, optimize=True)
            data = buf.getvalue()
            if len(data) <= BSKY_MAX_IMAGE_BYTES:
                console.print(f"[dim]  • Imej {tag}: {w}x{h}px ({len(data)/1024:.1f} KB, Q={q})[/dim]")
                return data, w, h

        # Fallback terakhir jika masih besar
        rgb = rgb.resize((max(1, w // 2), max(1, h // 2)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=65, optimize=True)
        data = buf.getvalue()
        return data, rgb.size[0], rgb.size[1]


def download_video_bytes(url: str) -> bytes:
    resp = requests.get(url, timeout=120)
    resp.raise_for_status()
    data = resp.content
    if len(data) < 4096:
        raise RuntimeError(f"Fail video terlalu kecil atau rosak ({len(data)} bytes).")
    console.print(f"[dim]  • Video Gameplay MP4: {len(data)/(1024*1024):.2f} MB dimuat turun dari B2[/dim]")
    return data


class BlueskyShowcaseThreadPublisher:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.session: Optional[Dict[str, Any]] = None
        self.user_pds: str = BSKY_PDS_DEFAULT

    def login(self) -> Dict[str, Any]:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({resp.status_code}): {json.dumps(data)}")
        self.session = data

        # Kesan titik hujung PDS sebenar daripada didDoc
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.user_pds = str(svc["serviceEndpoint"]).rstrip("/")
                break
        return data

    def upload_image_blob(self, img_bytes: bytes) -> Dict[str, Any]:
        if not self.session:
            self.login()
        assert self.session is not None
        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.uploadBlob",
            headers={
                "Authorization": f"Bearer {self.session['accessJwt']}",
                "Content-Type": "image/jpeg",
            },
            data=img_bytes,
            timeout=45,
        )
        data = resp.json()
        if resp.status_code != 200 or "blob" not in data:
            raise RuntimeError(f"Gagal muat naik imej ke Bluesky ({resp.status_code}): {json.dumps(data)}")
        return data["blob"]

    def upload_video_and_wait_completion(self, video_bytes: bytes, filename: str) -> Dict[str, Any]:
        """
        Memuat naik video MP4 ke pelayan video Bluesky (video.bsky.app) melalui
        getServiceAuth -> uploadVideo -> getJobStatus sehingga JOB_STATE_COMPLETED.
        """
        if not self.session:
            self.login()
        assert self.session is not None

        pds_host = urlparse(self.user_pds).netloc or "bsky.social"
        auth_resp = requests.get(
            f"{self.user_pds}/xrpc/com.atproto.server.getServiceAuth",
            headers={"Authorization": f"Bearer {self.session['accessJwt']}"},
            params={
                "aud": f"did:web:{pds_host}",
                "lxm": "com.atproto.repo.uploadBlob",
                "exp": int(time.time()) + 1800,
            },
            timeout=25,
        )
        auth_data = auth_resp.json()
        if auth_resp.status_code != 200 or "token" not in auth_data:
            raise RuntimeError(f"Gagal dapatkan ServiceAuth video Bluesky: {json.dumps(auth_data)}")
        service_jwt = str(auth_data["token"])

        up_resp = requests.post(
            f"{BSKY_VIDEO_SERVICE}/xrpc/app.bsky.video.uploadVideo",
            params={"did": self.session["did"], "name": filename},
            headers={
                "Authorization": f"Bearer {service_jwt}",
                "Content-Type": "video/mp4",
            },
            data=video_bytes,
            timeout=120,
        )
        up_data = up_resp.json()
        if up_resp.status_code not in (200, 409):
            raise RuntimeError(f"Gagal muat naik video ke video.bsky.app ({up_resp.status_code}): {json.dumps(up_data)}")

        job_status = up_data.get("jobStatus") if isinstance(up_data.get("jobStatus"), dict) else up_data
        job_id = str(job_status.get("jobId") or "")
        state = str(job_status.get("state") or "")
        blob = job_status.get("blob")

        if state == "JOB_STATE_COMPLETED" and blob:
            console.print("[green]  ✅ Video Bluesky siap diproses serta-merta (JOB_STATE_COMPLETED).[/green]")
            return blob

        if not job_id:
            raise RuntimeError(f"Tiada jobId dipulangkan oleh video.bsky.app: {json.dumps(up_data)}")

        console.print(f"[cyan]⏳ Menunggu pemprosesan video Bluesky (jobId={job_id})...[/cyan]")
        for attempt in range(1, 50):
            time.sleep(2.0)
            st_resp = requests.get(
                f"{BSKY_VIDEO_SERVICE}/xrpc/app.bsky.video.getJobStatus",
                headers={"Authorization": f"Bearer {service_jwt}"},
                params={"jobId": job_id},
                timeout=25,
            )
            st_data = st_resp.json()
            js = st_data.get("jobStatus") if isinstance(st_data.get("jobStatus"), dict) else st_data
            state = str(js.get("state") or "")
            blob = js.get("blob")

            if state == "JOB_STATE_COMPLETED" and blob:
                console.print(f"[green]  ✅ Pemprosesan video selesai selepas {attempt * 2}s (JOB_STATE_COMPLETED).[/green]")
                return blob
            if state == "JOB_STATE_FAILED":
                raise RuntimeError(f"Pemprosesan video Bluesky gagal: {json.dumps(js)}")

        raise TimeoutError(f"Tamat masa menunggu JOB_STATE_COMPLETED bagi video Bluesky (jobId={job_id}).")

    def create_post_record(
        self,
        text: str,
        embed: Optional[Dict[str, Any]] = None,
        reply_ref: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Dict[str, str]:
        if count_graphemes(text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Teks melebihi 300 grapheme ({count_graphemes(text)}).")
        if not self.session:
            self.login()
        assert self.session is not None

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "langs": ["ms"],
            "createdAt": now_z,
        }
        facets = build_bluesky_facets(text)
        if facets:
            record_obj["facets"] = facets
        if embed:
            record_obj["embed"] = embed
        if reply_ref:
            record_obj["reply"] = reply_ref

        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {self.session['accessJwt']}"},
            json={
                "repo": self.session["did"],
                "collection": "app.bsky.feed.post",
                "record": record_obj,
            },
            timeout=30,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal cipta rekod post Bluesky ({resp.status_code}): {json.dumps(data)}")
        return {"uri": str(data["uri"]), "cid": str(data["cid"])}


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`B06`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="B06: Penerbit Connected Thread 3-Peringkat Katalog PS2 ke Bluesky"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa terbit ke Bluesky.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk game tertentu.")
    parser.add_argument(
        "--reply-mode",
        type=str,
        default="",
        help="Paksa mod Reply #2 (PROMO_SHOP_REPLY atau INTERACTION_REPLY).",
    )
    args = parser.parse_args()

    t_start = time.time()
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("b06_bsky_showcase_run", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses B06 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = BskySkraperStore(BSKY_SKRAPER_DB_PATH)
        recent = store.get_recent_history(limit=15)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY CONNECTED SHOWCASE (B06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'PRODUKSI LIVE BLUESKY'} | "
                "Post #1: Album 2 Foto -> Reply #1: Video Gameplay -> Reply #2: Shopee/Interaksi[/dim]",
                border_style="cyan",
            )
        )

        game, cycle_no = store.select_next_game_readonly(forced_title=args.game)
        if not game:
            console.print("[bold red]❌ Tiada tajuk game lengkap (Box2D+Screenshot+Video) ditemui![/bold red]")
            sys.exit(1)

        # Pilih 80% PROMO_SHOP_REPLY / 20% INTERACTION_REPLY
        if args.reply_mode.upper() in ("PROMO_SHOP_REPLY", "INTERACTION_REPLY"):
            reply_mode = args.reply_mode.upper()
        else:
            last_5_modes = [str(r.get("reply_mode", "")) for r in recent[:5]]
            if len(last_5_modes) >= 4 and last_5_modes.count("INTERACTION_REPLY") == 0:
                reply_mode = "INTERACTION_REPLY"
            else:
                reply_mode = "PROMO_SHOP_REPLY" if random.random() < 0.80 else "INTERACTION_REPLY"

        product: Optional[Dict[str, Any]] = None
        if reply_mode == "PROMO_SHOP_REPLY":
            product = store.pick_rotating_shopee_product(recent=recent)

        last_mood = str(recent[0].get("mood_code", "")) if recent else ""
        avail_moods = [m for m in AI_MOOD_PRESETS if m["code"] != last_mood] or AI_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)

        llm = load_qwen_llm()
        post1_text, post2_text = generate_bluesky_showcase_captions(llm=llm, mood=chosen_mood, game=game)
        reply2_text = build_reply2_content(game=game, reply_mode=reply_mode, product=product)

        g1 = count_graphemes(post1_text)
        g2 = count_graphemes(post2_text)
        g3 = count_graphemes(reply2_text)

        console.print(
            Panel(
                f"[bold yellow]1/3 POST UTAMA (Album Box 2D + Screenshot | {g1}/300 grapheme):[/bold yellow]\n"
                f"[white]{post1_text}[/white]\n\n"
                f"[bold magenta]2/3 REPLY #1 (Video Gameplay .mp4 | {g2}/300 grapheme):[/bold magenta]\n"
                f"[white]{post2_text}[/white]\n\n"
                f"[bold green]3/3 REPLY #2 ({reply_mode} | {g3}/300 grapheme):[/bold green]\n"
                f"[cyan]{reply2_text}[/cyan]",
                title=f"Pratonton Connected Thread :: {game['clean_title']} ({game['region']}) [Cycle #{cycle_no}]",
                border_style="green",
            )
        )

        if args.dry_run:
            console.print("[bold green]✅ Simulasi --dry-run B06 selesai tanpa terbit ke Bluesky.[/bold green]")
            return

        # Muat turun 2 imej & 1 video dari proksi B2 ke memori
        console.print("[cyan]⏳ Memuat turun aset Box 2D, Screenshot & Video dari proksi B2...[/cyan]")
        box_bytes, box_w, box_h = download_and_prepare_image(str(game["box2d_proxy_url"]).strip(), "Box2D")
        scr_bytes, scr_w, scr_h = download_and_prepare_image(str(game["screenshot_proxy_url"]).strip(), "Screenshot")
        vid_bytes = download_video_bytes(str(game["video_proxy_url"]).strip())

        pub = BlueskyShowcaseThreadPublisher(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
        pub.login()

        # 1. Terbit Post #1 (Root): Album 2 Gambar
        blob_box = pub.upload_image_blob(box_bytes)
        blob_scr = pub.upload_image_blob(scr_bytes)
        album_embed = {
            "$type": "app.bsky.embed.images",
            "images": [
                {
                    "alt": f"Kulit kotak depan {game['clean_title']} ({game['region']}) PS2",
                    "image": blob_box,
                    "aspectRatio": {"width": box_w, "height": box_h},
                },
                {
                    "alt": f"Paparan permainan {game['clean_title']} di PlayStation 2",
                    "image": blob_scr,
                    "aspectRatio": {"width": scr_w, "height": scr_h},
                },
            ],
        }
        root_res = pub.create_post_record(text=post1_text, embed=album_embed, reply_ref=None)
        console.print(f"[green]🚀 1/3 Post Album diterbitkan:[/green] {root_res['uri']}")

        # 2. Muat naik video ke video.bsky.app -> tunggu JOB_STATE_COMPLETED -> Reply #1
        vid_filename = f"{game['game_uid']}.mp4"
        video_blob = pub.upload_video_and_wait_completion(vid_bytes, filename=vid_filename)
        video_embed = {
            "$type": "app.bsky.embed.video",
            "video": video_blob,
            "alt": f"Sedutan gameplay {game['clean_title']} ({game['region']}) PS2",
        }
        reply1_ref = {
            "root": {"uri": root_res["uri"], "cid": root_res["cid"]},
            "parent": {"uri": root_res["uri"], "cid": root_res["cid"]},
        }
        reply1_res = pub.create_post_record(text=post2_text, embed=video_embed, reply_ref=reply1_ref)
        console.print(f"[green]🚀 2/3 Reply Video Gameplay diterbitkan:[/green] {reply1_res['uri']}")

        # 3. Terbit Reply #2 (Promosi Shopee + Kad Pautan atau Soalan Interaksi)
        time.sleep(2.0)
        reply2_embed: Optional[Dict[str, Any]] = None
        if reply_mode == "PROMO_SHOP_REPLY" and product:
            reply2_embed = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": str(product["shopee_url"]).strip(),
                    "title": f"{format_shopee_tier_label(product)} ({product['game_count_hint']})",
                    "description": f"Set Plug & Play PS2 siap game pilihan termasuk {game['clean_title']} — sesuai untuk PS2 Fat & Slim.",
                },
            }

        reply2_ref = {
            "root": {"uri": root_res["uri"], "cid": root_res["cid"]},
            "parent": {"uri": reply1_res["uri"], "cid": reply1_res["cid"]},
        }
        reply2_res = pub.create_post_record(text=reply2_text, embed=reply2_embed, reply_ref=reply2_ref)
        console.print(f"[green]🚀 3/3 Reply Penutup ({reply_mode}) diterbitkan:[/green] {reply2_res['uri']}")

        # Simpan ke pangkalan data tunggal ps2_bsky_skraper_history.db & Vector
        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "cycle_no": cycle_no,
            "game_uid": str(game["game_uid"]),
            "ss_game_id": str(game.get("ss_game_id") or ""),
            "title": game["clean_title"],
            "region": str(game.get("region") or ""),
            "mood_code": chosen_mood["code"],
            "reply_mode": reply_mode,
            "post1_caption": post1_text,
            "post1_graphemes": g1,
            "post2_caption": post2_text,
            "post2_graphemes": g2,
            "reply2_text": reply2_text,
            "reply2_graphemes": g3,
            "shopee_product_code": str(product["product_code"]) if product else "",
            "shopee_url": str(product["shopee_url"]) if product else "",
            "post1_album_uri": root_res["uri"],
            "post1_album_cid": root_res["cid"],
            "reply1_video_uri": reply1_res["uri"],
            "reply1_video_cid": reply1_res["cid"],
            "reply2_uri": reply2_res["uri"],
            "reply2_cid": reply2_res["cid"],
        }
        store.save_record(final_rec)

        try:
            vec_uid = f"ps2art_bsky_{game['game_uid']}_c{cycle_no}_{now_epoch}"
            ps2art_vector.upsert_story_vector(
                post_uid=vec_uid,
                game_title=game["clean_title"],
                story_text=post1_text,
                extra_meta={
                    "platform": "bluesky",
                    "game_uid": str(game["game_uid"]),
                    "cycle_no": cycle_no,
                    "post1_album_uri": root_res["uri"],
                },
            )
        except Exception as v_exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector: {v_exc}[/yellow]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Connected Thread Bluesky Berjaya (B06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Peringkat Thread", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Tajuk Game PS2", f"{game['clean_title']} ({game['region']}) [Cycle #{cycle_no}]")
        tbl.add_row("1/3 Post Album (2 Gambar)", f"{root_res['uri']} ({g1}/300 grapheme)")
        tbl.add_row("2/3 Reply Video Gameplay", f"{reply1_res['uri']} ({g2}/300 grapheme)")
        tbl.add_row("3/3 Reply Penutup", f"{reply_mode} -> {reply2_res['uri']} ({g3}/300 grapheme)")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("b06_bsky_showcase_run", lock_token)


if __name__ == "__main__":
    main()
