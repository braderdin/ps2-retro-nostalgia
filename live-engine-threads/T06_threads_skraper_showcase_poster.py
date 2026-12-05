#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN KATALOG VISUAL & VIDEO THREADS (T06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T06_threads_skraper_showcase_poster.py
#
# SENI BINA BEBENANG 3 PERINGKAT (THREADS GRAPH API v1.0):
# 1. POS UTAMA (Root - Carousel 2 Gambar: Box 2D + Screenshot):
#    - Memanfaatkan metadata penuh katalog (`title`, `alt_titles`, `region`,
#      `release_date`, `developer`, `publisher`, `genre`, `players`, `rating`,
#      `synopsis_en`) dalam 450–490 aksara Bahasa Melayu Malaysia tanpa pautan.
# 2. BALASAN #1 (Pos Kedua - Video Gameplay .mp4):
#    - Ulasan aksi & mod pemain (`players`) + 1 pautan produk Shopee ringkas
#      bergilir (jumlah kekal 450–490 aksara).
# 3. BALASAN #2 (Pos Ketiga - Interaksi Pembaca):
#    - Soalan komuniti khusus berpandukan maklumat & sinopsis game tanpa pautan
#      (jumlah kekal 450–490 aksara, sifar ulangan ayat penutup).
#
# KAWALAN PANGKALAN DATA:
# - Baca & Tulis : `data/ps2_threads_skraper_history.db` sahaja.
# - Baca Sahaja  : `data/ps2_skraper_catalog.db` (?mode=ro) &
#                  `data/ps2_shopee_products.db` (?mode=ro).
# ==============================================================================

import argparse
import importlib.util
import json
import random
import re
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

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, ENGINE_F_DIR):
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


fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
f04: Any = _load_module("F04_scraper_vector_sharded", ENGINE_F_DIR / "F04_scraper_vector_sharded.py")
x06: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")

ps2art_redis = f03.ps2art_redis
ps2art_vector = f04.ps2art_vector

MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# Pangkalan Data Eksklusif T06 (Baca & Tulis)
THREADS_SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_threads_skraper_history.db"

# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

# Rujukan Sementara JSON
LAST_OUTPUT_JSON: Path = TEMP_DIR / "t06_last_threads_showcase.json"

# Had Aksara Threads (Hard limit = 500 | Sasaran Ketat = 450 - 490 aksara)
THREADS_MIN_CHARS: int = 450
THREADS_MAX_CHARS: int = 490
THREADS_HARD_LIMIT: int = 500
THREADS_MAX_TOKENS: int = 2500

# ==============================================================================
# 1. EMPAT MOOD PENALAAN STABIL UNTUK MODEL 4B (temp=0.30 hingga 0.52)
# ==============================================================================
STABILIZED_4_MOODS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "name": "Mod 1 :: Fakta Sinopsis Ketat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style": (
            "Gaya penceritaan berfakta, kemas, dan terus terang berpandukan sinopsis rasmi, "
            "pembangun, penerbit, serta tahun terbitan tanpa menambah rekaan luar."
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
            "Gaya renungan matang pengumpul konsol PS2 di Malaysia yang menghargai sejarah terbitan, "
            "studio pembangun, mod pemain, dan keunikan permainan ini."
        ),
    },
    {
        "code": "M3_SEMBANG_KOMUNITI",
        "name": "Mod 3 :: Hook Plot & Sembang Santai",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya borak kedai kopi yang menyerlahkan misi utama serta cabaran gameplay dalam Bahasa "
            "Melayu Malaysia semula jadi."
        ),
    },
    {
        "code": "M4_NOSTALGIA_2000AN",
        "name": "Mod 4 :: Nostalgia Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style": (
            "Gaya mesra yang mengimbau suasana ruang tamu dan kedai sewa PS2 era 2000-an berpandukan "
            "fakta sinopsis asal."
        ),
    },
]

POST1_EMOJI_BANNERS: List[Tuple[str, str]] = [
    ("🎮", "📀"),
    ("🕹️", "📺"),
    ("💾", "🔥"),
    ("🏆", "🎮"),
    ("👾", "⚡"),
    ("✨", "🕹️"),
]

POST2_VIDEO_EMOJI_BANNERS: List[Tuple[str, str]] = [
    ("🎬", "🕹️"),
    ("🔥", "🎮"),
    ("📺", "⚡"),
    ("🎯", "👾"),
    ("🎮", "💥"),
]

TOPIC_TAGS_POOL: Tuple[str, ...] = (
    "PS2Malaysia",
    "RetroGaming",
    "PlayStation2",
    "PS2RetroNostalgia",
)

SHOPEE_VIDEO_POST_CTA_TEMPLATES: List[str] = [
    "🛒 Nak layan {title} kat PS2? Semak {short_product}:\n👉 {shopee_url}",
    "💾 Hidupkan balik PS2 lama dengan {short_product}:\n👉 {shopee_url}",
    "⚡ Main {title} terus dari USB ({short_product}):\n👉 {shopee_url}",
    "🕹️ Set PS2 Plug & Play ({short_product}):\n👉 {shopee_url}",
    "🔥 Koleksi klasik PS2 ({short_product}) di Shopee:\n👉 {shopee_url}",
    "🎮 Dapatkan {short_product} siap game PS2:\n👉 {shopee_url}",
]

INTERACTION_HOOK_TEMPLATES: List[str] = [
    "💬 Siapa kat sini pernah layan {title} ({release_year}) terbitan {publisher} masa zaman PS2 dulu? Sempat habiskan jalan cerita dia sampai tamat ke atau sangkut kat misi tengah jalan?",
    "🕹️ Tengok balik kulit kotak dengan sedutan gameplay {title} ni memang menggamit memori! Dulu korang jenis main solo sampai lewat malam atau bergilir-gilir dengan member kat ruang tamu?",
    "📺 Kalau korang pasang semula PlayStation 2 hujung minggu ni, tajuk {genre} keluaran {release_year} macam {title} ni masuk dalam senarai wajib main semula tak?",
    "💾 Masa layan game {developer} era {release_year} macam {title} dulu, berapa banyak ruang Memory Card 8MB korang sanggup kosongkan semata-mata nak simpan save data game ni?",
    "🔥 Dulu masa korang main {title} kat PS2, korang jenis redah semua cabaran sendiri atau jenis salin kod cheat atas kertas buku latihan sekolah?",
    "🎯 Antara banyak-banyak koleksi permainan {genre} di PlayStation 2 keluaran {release_year}, apa momen paling epik yang korang masih ingat pasal {title}?",
]

# Ayat pelengkap deterministik berpandukan metadata sebenar (tiada ulangan)
METADATA_PADDING_POOL: List[str] = [
    "Judul {genre} terbitan {publisher} pada {release_date_label} ini membuktikan sentuhan kreatif {developer} di konsol PS2.",
    "Dengan sokongan {players_label}, pengalaman bermain {title} versi {region} ini terasa cukup padat dan memuaskan.",
    "Bagi peminat genre {genre} era 2000-an, khazanah keluaran {release_year} ini kekal sebagai koleksi retro yang wajib dikenang.",
    "Kawalan DualShock 2 dan rekaan dunia permainan sebegini sememangnya memberikan identiti tersendiri pada zaman PlayStation 2.",
    "Setiap kali meneliti semula arkib klasik seperti {title}, pasti teringat suasana lepak bersama kawan-kawan selepas waktu sekolah.",
    "Kualiti persembahan visual serta bunyi latar dalam edisi {region} ini masih menyeronokkan walaupun sudah berbelas tahun berlalu.",
]

UNIQUE_MICRO_CLOSERS: List[str] = [
    "Memang layan habis bila main {title} kat PS2.",
    "Judul {genre} keluaran {release_year} ini memang klasik.",
    "Sentuhan {developer} di PlayStation 2 tetap tiada tandingan.",
    "Nostalgia era 2000-an terus terasa sampai sekarang.",
    "Khazanah terbitan {publisher} ini memang rugi kalau dilupakan.",
]

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)


# ==============================================================================
# 2. PENGURUS PANGKALAN DATA TUNGGAL (`data/ps2_threads_skraper_history.db`)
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


def _extract_rich_game_metadata(game: Dict[str, Any]) -> Dict[str, str]:
    """Menyusun kesemua 45 lajur penting daripada `skraper_games` menjadi medan bersih."""
    title = str(game.get("clean_title") or _clean_skraper_title(str(game.get("title") or ""))).strip()
    region = str(game.get("region") or "USA").strip()
    year = str(game.get("release_year") or "Era PS2").strip()
    rel_date = str(game.get("release_date") or "").strip()
    rel_date_label = rel_date if len(rel_date) >= 7 else f"tahun {year}"

    developer = str(game.get("developer") or "").strip() or "pembangun klasik"
    publisher = str(game.get("publisher") or "").strip() or developer

    raw_genre = str(game.get("genre") or "Retro PS2").strip()
    genre_parts = list(dict.fromkeys(g.strip() for g in raw_genre.split(",") if g.strip()))
    genre_full = ", ".join(genre_parts) if genre_parts else "Retro PS2"
    genre_primary = genre_parts[0] if genre_parts else "Retro PS2"

    raw_alt = str(game.get("alt_titles") or "").strip()
    alt_first = ""
    if raw_alt:
        alt_candidates = [a.strip() for a in raw_alt.split("|") if a.strip() and a.strip().lower() != title.lower()]
        if alt_candidates:
            alt_first = alt_candidates[0]

    raw_players = str(game.get("players") or "").strip()
    if not raw_players or raw_players == "1":
        players_label = "mod solo 1 pemain"
    else:
        players_label = f"mod {raw_players} pemain"

    try:
        rating_val = float(game.get("rating") or 0.0)
    except Exception:
        rating_val = 0.0
    rating_label = f"{rating_val * 10:.1f}/10" if rating_val > 0.0 else "Tiada rekod"

    raw_syn = t03.normalize_mojibake_text(str(game.get("synopsis_en") or ""))

    return {
        "title": title,
        "alt_title": alt_first,
        "region": region,
        "year": year,
        "release_date_label": rel_date_label,
        "developer": developer,
        "publisher": publisher,
        "genre_full": genre_full,
        "genre_primary": genre_primary,
        "players_raw": raw_players or "1",
        "players_label": players_label,
        "rating_label": rating_label,
        "synopsis_clean": raw_syn[:850],
    }


class ThreadsSkraperStore:
    """
    Pengurus pangkalan data eksklusif untuk T06:
    - Baca & Tulis: `data/ps2_threads_skraper_history.db` sahaja.
    - Baca Sahaja (?mode=ro): `ps2_skraper_catalog.db` & `ps2_shopee_products.db`.
    """

    def __init__(self, db_path: Path = THREADS_SKRAPER_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_skraper_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    cycle_no INTEGER NOT NULL DEFAULT 1,
                    game_uid TEXT NOT NULL,
                    ss_game_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    region TEXT DEFAULT '',
                    mood_code TEXT NOT NULL,
                    link_placement TEXT NOT NULL,
                    topic_tag TEXT DEFAULT '',
                    post1_caption TEXT NOT NULL,
                    post1_chars INTEGER NOT NULL,
                    reply1_video_caption TEXT NOT NULL,
                    reply1_chars INTEGER NOT NULL,
                    reply2_interaction_text TEXT NOT NULL,
                    reply2_chars INTEGER NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    post1_media_id TEXT DEFAULT '',
                    reply1_video_id TEXT DEFAULT '',
                    reply2_reply_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_cycle_uid ON threads_skraper_history(cycle_no, game_uid)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_epoch ON threads_skraper_history(posted_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_current_cycle(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT MAX(cycle_no) FROM threads_skraper_history").fetchone()
            val = int(row[0]) if (row and row[0] is not None) else 1
            return max(1, val)
        finally:
            conn.close()

    def get_posted_uids_in_cycle(self, cycle_no: int) -> set:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT game_uid FROM threads_skraper_history WHERE cycle_no = ?",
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
                "SELECT * FROM threads_skraper_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def select_next_game_readonly(self, forced_title: str = "") -> Tuple[Optional[Dict[str, Any]], int]:
        """Membaca `data/ps2_skraper_catalog.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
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

    def pick_rotating_shopee_product_readonly(self, recent: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Membaca `data/ps2_shopee_products.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        if not SHOPEE_PRODUCTS_DB_PATH.exists():
            raise FileNotFoundError(f"Pangkalan data Shopee tidak ditemui: {SHOPEE_PRODUCTS_DB_PATH}")

        last_code = str(recent[0].get("shopee_product_code", "")) if recent else ""
        ro_uri = f"file:{SHOPEE_PRODUCTS_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            raise RuntimeError("Tiada produk aktif dalam data/ps2_shopee_products.db.")

        pool = [r for r in rows if str(r["product_code"]) != last_code] or rows
        by_code = {str(r["product_code"]): r for r in pool}
        picked = ps2art_redis.pick_least_used_item(
            pool_name="t06_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=[last_code] if last_code else [],
        )
        return by_code.get(picked or "", pool[0])

    def save_record(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO threads_skraper_history (
                    posted_at_iso, posted_epoch, cycle_no, game_uid, ss_game_id,
                    title, region, mood_code, link_placement, topic_tag,
                    post1_caption, post1_chars, reply1_video_caption, reply1_chars,
                    reply2_interaction_text, reply2_chars, shopee_product_code,
                    shopee_url, post1_media_id, reply1_video_id, reply2_reply_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    rec["link_placement"],
                    rec["topic_tag"],
                    rec["post1_caption"],
                    rec["post1_chars"],
                    rec["reply1_video_caption"],
                    rec["reply1_chars"],
                    rec["reply2_interaction_text"],
                    rec["reply2_chars"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["post1_media_id"],
                    rec["reply1_video_id"],
                    rec["reply2_reply_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 3. PEMBINA TEKS TEPAT 450–490 AKSARA (QWEN 3.5 4B STATELESS + PENAPIS T03)
# ==============================================================================
def format_shopee_short_label(product: Dict[str, Any]) -> str:
    """Label ringkas <= 34 aksara khas untuk pautan Shopee di Pos Kedua (Video)."""
    raw_tier = str(product.get("storage_tier") or "Pendrive PS2").replace("_", " ").strip()
    raw_tier = re.sub(r"\bOr\b", "/", raw_tier, flags=re.IGNORECASE)
    raw_tier = re.sub(r"\b(\d+)gb\b", lambda m: f"{m.group(1)}GB", raw_tier, flags=re.IGNORECASE)
    if "Multi" in raw_tier:
        raw_tier = "Pendrive / HDD PS2"
    compat = str(product.get("compatibility") or "")
    if compat == "MATRIX_ONLY":
        return f"{raw_tier} PS2 Matrix"
    if compat == "NON_MATRIX_OPL_SET":
        return f"Set {raw_tier} + Mod Card"
    if compat == "MOD_CARD_ONLY":
        return "Mod Card OPL + Code Breaker"
    return f"{raw_tier} Plug & Play"


def _clean_narrative_with_t03(raw_text: str) -> str:
    """Membersihkan output mentah LLM menggunakan modul T03 tanpa emoji atau hashtag."""
    txt = t03.scrub_indonesian_to_bm(
        raw_text,
        replace_first_person=True,
        strip_emojis=True,
        strip_hashtags=True,
    )
    txt = re.sub(
        r"^(?:kapsyen|cerita|hasil|output|post|ayat|balasan|komen|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)[,!.]?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def _trim_complete_sentences(text: str, max_len: int) -> str:
    """Memotong teks pada noktah lengkap (., !, ?) terakhir <= max_len tanpa ayat tergantung."""
    if len(text) <= max_len:
        stripped = text.strip()
        if stripped and stripped[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", stripped[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return stripped

    sliced = text[:max_len]
    stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(stops):
        cand = sliced[:pos].strip()
        if len(cand) >= 60:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cand
    return sliced.rstrip(" ,;:-") + "."


def _assemble_strict_450_to_490(
    header_line: str,
    narrative_body: str,
    footer_block: str,
    meta: Dict[str, str],
    used_closers: Set[str],
) -> str:
    """
    Menyusun komponen pos supaya jumlah aksara akhir WAJIB berada di antara
    450 hingga 490 aksara (di bawah had mutlak 500 aksara Threads) tanpa
    mengulang ayat penutup yang sama merentasi 1/3, 2/3, dan 3/3.
    """
    overhead = len(header_line) + len(footer_block)
    max_body = THREADS_MAX_CHARS - overhead
    min_body = max(80, THREADS_MIN_CHARS - overhead)

    body = _trim_complete_sentences(narrative_body, max_len=max_body)

    pads = list(METADATA_PADDING_POOL)
    random.shuffle(pads)
    for pad_tpl in pads:
        if len(body) >= min_body:
            break
        pad_sent = pad_tpl.format(
            title=meta["title"],
            genre=meta["genre_primary"],
            release_year=meta["year"],
            release_date_label=meta["release_date_label"],
            developer=meta["developer"],
            publisher=meta["publisher"],
            players_label=meta["players_label"],
            region=meta["region"],
        ).strip()
        if pad_sent in used_closers:
            continue
        candidate_body = f"{body} {pad_sent}".strip()
        if len(candidate_body) <= max_body:
            body = candidate_body
            used_closers.add(pad_sent)

    closers = list(UNIQUE_MICRO_CLOSERS)
    random.shuffle(closers)
    for mc_tpl in closers:
        if len(body) >= min_body:
            break
        mc_sent = mc_tpl.format(
            title=meta["title"],
            genre=meta["genre_primary"],
            release_year=meta["year"],
            developer=meta["developer"],
            publisher=meta["publisher"],
        ).strip()
        if mc_sent in used_closers:
            continue
        cand_b = f"{body} {mc_sent}".strip()
        if len(cand_b) <= max_body:
            body = cand_b
            used_closers.add(mc_sent)

    assembled = f"{header_line}{body}{footer_block}"
    if len(assembled) > THREADS_MAX_CHARS:
        allowed_b = THREADS_MAX_CHARS - overhead
        body = _trim_complete_sentences(body, max_len=allowed_b)
        assembled = f"{header_line}{body}{footer_block}"

    return assembled


def _invoke_stateless_thinking_call(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    top_p: float,
    top_k: int,
    repeat_penalty: float,
    max_tokens: int = THREADS_MAX_TOKENS,
    enable_thinking: bool = True,
) -> Dict[str, Any]:
    """Menjalankan 1 panggilan inferens teks secara terasing (stateless) dalam mod THINKING dengan llm.reset()."""
    if hasattr(llm, "reset"):
        llm.reset()

    if enable_thinking:
        sys_msg = system_prompt.strip()
        usr_msg = (
            f"{user_prompt.strip()}\n\n"
            "(Fikirkan susunan idea dan pemilihan perkataan Bahasa Melayu Malaysia yang paling "
            "semula jadi secara ringkas dalam <think>...</think> dahulu, kemudian terus tulis "
            "jawapan akhir sahaja selepas </think>.)"
        )
    else:
        sys_msg = f"{system_prompt.strip()}\n/no_think"
        usr_msg = f"{user_prompt.strip()}\n/no_think"

    if llm is not None and hasattr(llm, "create_chat_completion"):
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": usr_msg},
            ],
            "temperature": temperature,
            "top_p": top_p,
            "top_k": top_k,
            "repeat_penalty": repeat_penalty,
            "presence_penalty": 0.02,
            "frequency_penalty": 0.02,
            "max_tokens": max_tokens,
        }
        try:
            resp: Any = llm.create_chat_completion(
                **call_kwargs,
                chat_template_kwargs={"enable_thinking": enable_thinking},
            )
        except TypeError:
            resp = llm.create_chat_completion(**call_kwargs)

        raw_text = str(resp["choices"][0]["message"].get("content") or "")
        return {"raw_text": raw_text}

    return x06.llm_engine.generate_chat(
        system_prompt=sys_msg,
        user_prompt=usr_msg,
        temperature=temperature,
        max_tokens=max_tokens,
        top_p=top_p,
        top_k=top_k,
        repeat_penalty=repeat_penalty,
        presence_penalty=0.02,
        frequency_penalty=0.02,
        enforce_natural_bm=False,
    )


def generate_threads_showcase_bundle(
    mood: Dict[str, Any],
    game: Dict[str, Any],
    product: Dict[str, Any],
) -> Tuple[str, str, str]:
    """
    Menjana keseluruhan 3 bahagian bebenang Threads secara berasingan (stateless `llm.reset()`):
    - Post #1 (Root Carousel 2 Foto): 450–490 aksara sinopsis + metadata penuh TANPA pautan.
    - Balasan #1 (Pos Kedua - Video Gameplay MP4): 450–490 aksara ulasan gameplay + 1 pautan Shopee.
    - Balasan #2 (Pos Ketiga - Interaksi Pembaca): 450–490 aksara soalan komuniti khusus TANPA pautan.
    """
    meta = _extract_rich_game_metadata(game)
    title = meta["title"]
    year = meta["year"]
    genre = meta["genre_primary"]
    synopsis = meta["synopsis_clean"]

    alt_line = f"- Tajuk Alternatif: {meta['alt_title']}\n" if meta["alt_title"] else ""
    rating_line = f"- Penarafan Arkib: {meta['rating_label']}\n" if meta["rating_label"] != "Tiada rekod" else ""
    full_fact_sheet = (
        f"- Tajuk Rasmi: {title} ({meta['region']})\n"
        f"{alt_line}"
        f"- Tarikh / Tahun Terbitan: {meta['release_date_label']}\n"
        f"- Pembangun: {meta['developer']} | Penerbit: {meta['publisher']}\n"
        f"- Genre: {meta['genre_full']} | Bilangan Pemain: {meta['players_label']}\n"
        f"{rating_line}"
        f"- Sinopsis Rasmi: {synopsis}"
    )

    short_p_name = format_shopee_short_label(product)
    shopee_url = str(product["shopee_url"]).strip()
    cta_tpl = random.choice(SHOPEE_VIDEO_POST_CTA_TEMPLATES)
    shopee_video_footer = "\n\n" + cta_tpl.format(
        title=title,
        short_product=short_p_name,
        shopee_url=shopee_url,
    )

    used_closers: Set[str] = set()
    llm = x06.llm_engine.ensure_loaded()
    try:
        # ======================================================================
        # PANGGILAN STATELESS #1: POS UTAMA (CAROUSEL BOX 2D + SCREENSHOT)
        # Ruang penuh untuk sinopsis & metadata rasmi (TIADA pautan Shopee di Pos #1)
        # ======================================================================
        em1_a, em1_b = random.choice(POST1_EMOJI_BANNERS)
        header_p1 = f"{em1_a} {title} ({year}) — Arkib PS2 {em1_b}\n\n"
        footer_p1 = "\n\n🧵 Sedutan video gameplay sebenar di balasan bawah 👇"

        target_body_p1_min = max(260, THREADS_MIN_CHARS - len(header_p1) - len(footer_p1))
        target_body_p1_max = max(target_body_p1_min + 25, THREADS_MAX_CHARS - len(header_p1) - len(footer_p1))

        sys_p1 = (
            "Anda ialah 'min', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Threads "
            "'PS2 Retro Nostalgia' (@ps2retro.my).\n"
            f"GAYA ({mood['name']}): {mood['style']}\n"
            "PERATURAN WAJIB:\n"
            f"1. Tulis ulasan sinopsis permainan PS2 ini sepanjang {target_body_p1_min} hingga {target_body_p1_max} aksara "
            "dalam Bahasa Melayu harian Malaysia berpandukan fakta rasmi & sinopsis yang diberikan.\n"
            "2. Selitkan fakta menarik seperti pembangun/penerbit, tajuk alternatif (jika ada), atau mod pemain secara semula jadi.\n"
            "3. DILARANG memulakan ayat dengan 'Geng,' atau 'Halo', DILARANG perkataan Indonesia "
            "(bisa, banget, nggak, yuk, ayo, kalian, seru, keren, rusak, legendaris, bareng, ketahuan, kriminal, melaju, sering, tertawa, karakter), "
            "dan DILARANG mencipta perkataan pelik.\n"
            "4. JANGAN letak emoji, hashtag (#), URL, atau sapaan waktu (pagi/petang/malam).\n"
            "5. Pastikan setiap ayat tamat dengan tanda noktah (.) yang lengkap."
        )
        usr_p1 = (
            f"MAKLUMAT LENGKAP KATALOG PS2:\n{full_fact_sheet}\n\n"
            f"Tulis sinopsis & ulasan lengkap Bahasa Melayu Malaysia ({target_body_p1_min}-{target_body_p1_max} aksara) "
            "untuk hantaran pertama (Gambar Kotak & Screenshot):"
        )

        raw_body_p1 = ""
        for _ in range(1, 6):
            inf1 = _invoke_stateless_thinking_call(
                llm=llm,
                system_prompt=sys_p1,
                user_prompt=usr_p1,
                temperature=float(mood["temperature"]),
                top_p=float(mood["top_p"]),
                top_k=int(mood["top_k"]),
                repeat_penalty=float(mood["repeat_penalty"]),
                max_tokens=THREADS_MAX_TOKENS,
                enable_thinking=bool(mood.get("enable_thinking", True)),
            )
            cleaned1 = _clean_narrative_with_t03(inf1["raw_text"])
            ok_bm1, _ = t03.validate_clean_bm_text(cleaned1)
            if ok_bm1 and len(cleaned1) >= max(200, target_body_p1_min - 45):
                raw_body_p1 = cleaned1
                break
            if ok_bm1 and len(cleaned1) > len(raw_body_p1):
                raw_body_p1 = cleaned1

        if not raw_body_p1:
            raw_body_p1 = (
                f"Permainan {genre} terbitan {meta['publisher']} pada {meta['release_date_label']} ini membawakan "
                f"jalan cerita padat dengan sokongan {meta['players_label']} di konsol PlayStation 2."
            )

        post1_final = _assemble_strict_450_to_490(
            header_line=header_p1,
            narrative_body=raw_body_p1,
            footer_block=footer_p1,
            meta=meta,
            used_closers=used_closers,
        )

        # ======================================================================
        # PANGGILAN STATELESS #2: BALASAN #1 (POS KEDUA - VIDEO GAMEPLAY MP4 + LINK SHOPEE)
        # ======================================================================
        em2_a, em2_b = random.choice(POST2_VIDEO_EMOJI_BANNERS)
        header_p2 = f"{em2_a} Sedutan Gameplay Sebenar :: {title} {em2_b}\n\n"
        footer_p2 = shopee_video_footer

        target_body_p2_min = max(180, THREADS_MIN_CHARS - len(header_p2) - len(footer_p2))
        target_body_p2_max = max(target_body_p2_min + 25, THREADS_MAX_CHARS - len(header_p2) - len(footer_p2))

        sys_p2 = (
            "Anda ialah 'min', pengendali akaun Threads 'PS2 Retro Nostalgia' (@ps2retro.my) di Malaysia.\n"
            "PERATURAN WAJIB:\n"
            f"1. Tulis 2 ayat sambungan ({target_body_p2_min} hingga {target_body_p2_max} aksara) "
            "untuk mengiringi klip video gameplay PS2 ini selepas gambar kulit kotak di atas.\n"
            "2. Huraikan suasana aksi, kawalan, atau pengalaman bermain (termasuk sama ada mod solo atau berbilang pemain) "
            "berdasarkan fakta rasmi dalam Bahasa Melayu harian Malaysia tanpa menambah rekaan luar.\n"
            "3. DILARANG perkataan Indonesia, DILARANG perkataan pelik, DILARANG emoji, DILARANG hashtag, dan DILARANG URL."
        )
        usr_p2 = (
            f"MAKLUMAT GAMEPLAY:\n{full_fact_sheet}\n\n"
            f"Tulis ayat sambungan klip video gameplay ({target_body_p2_min}-{target_body_p2_max} aksara):"
        )

        raw_body_p2 = ""
        for _ in range(1, 6):
            inf2 = _invoke_stateless_thinking_call(
                llm=llm,
                system_prompt=sys_p2,
                user_prompt=usr_p2,
                temperature=float(mood["temperature"]),
                top_p=float(mood["top_p"]),
                top_k=int(mood["top_k"]),
                repeat_penalty=float(mood["repeat_penalty"]),
                max_tokens=THREADS_MAX_TOKENS,
                enable_thinking=bool(mood.get("enable_thinking", True)),
            )
            cleaned2 = _clean_narrative_with_t03(inf2["raw_text"])
            ok_bm2, _ = t03.validate_clean_bm_text(cleaned2)
            if ok_bm2 and len(cleaned2) >= max(140, target_body_p2_min - 40):
                raw_body_p2 = cleaned2
                break
            if ok_bm2 and len(cleaned2) > len(raw_body_p2):
                raw_body_p2 = cleaned2

        if not raw_body_p2:
            raw_body_p2 = (
                f"Sambungan daripada paparan gambar tadi, ini pula rakaman gameplay sebenar {title} di konsol "
                f"PlayStation 2 dengan {meta['players_label']} yang memperlihatkan rentak aksi era 2000-an."
            )

        reply1_final = _assemble_strict_450_to_490(
            header_line=header_p2,
            narrative_body=raw_body_p2,
            footer_block=footer_p2,
            meta=meta,
            used_closers=used_closers,
        )

        # ======================================================================
        # PANGGILAN STATELESS #3: BALASAN #2 (INTERAKSI PEMBACA BERPANDUKAN SINOPSIS)
        # ======================================================================
        hook_tpl = random.choice(INTERACTION_HOOK_TEMPLATES)
        header_r2 = hook_tpl.format(
            title=title,
            genre=genre,
            release_year=year,
            developer=meta["developer"],
            publisher=meta["publisher"],
        ) + "\n\n"
        footer_r2 = ""

        target_body_r2_min = max(180, THREADS_MIN_CHARS - len(header_r2) - len(footer_r2))
        target_body_r2_max = max(target_body_r2_min + 25, THREADS_MAX_CHARS - len(header_r2) - len(footer_r2))

        sys_r2 = (
            "Anda ialah 'min', pengendali komuniti 'PS2 Retro Nostalgia' (@ps2retro.my) di Malaysia.\n"
            "CONTOH GAYA BAHASA MALAYSIA YANG BETUL:\n"
            "\"Min sendiri masih ingat betapa seronoknya lepak depan TV kotak sambil bergilir-gilir memegang "
            "DualShock 2 dengan kawan-kawan lepas balik sekolah. Walaupun teknologi hari ni jauh lebih canggih, "
            "kenangan main game klasik terbitan tahun 2004 ni tetap segar dalam ingatan kita semua.\"\n\n"
            "PERATURAN WAJIB:\n"
            f"1. Tulis 2 ayat sambungan komen ({target_body_r2_min} hingga {target_body_r2_max} aksara) "
            "yang mengaitkan tema atau misi permainan ini dengan kenangan komuniti Malaysia bermain PS2.\n"
            "2. Guna Bahasa Melayu harian Malaysia yang kemas ('min', 'korang', 'geng'), DILARANG perkataan Indonesia, "
            "DILARANG perkataan pelik, DILARANG emoji, DILARANG hashtag, dan DILARANG URL."
        )
        usr_r2 = (
            f"MAKLUMAT GAME UNTUK SEMBANG KOMUNITI:\n{full_fact_sheet}\n\n"
            f"Tulis 2 ayat sambungan sembang komuniti ({target_body_r2_min}-{target_body_r2_max} aksara):"
        )

        raw_body_r2 = ""
        for _ in range(1, 6):
            inf3 = _invoke_stateless_thinking_call(
                llm=llm,
                system_prompt=sys_r2,
                user_prompt=usr_r2,
                temperature=0.38,
                top_p=0.85,
                top_k=35,
                repeat_penalty=1.07,
                max_tokens=THREADS_MAX_TOKENS,
                enable_thinking=True,
            )
            cleaned3 = _clean_narrative_with_t03(inf3["raw_text"])
            ok_bm3, _ = t03.validate_clean_bm_text(cleaned3)
            if ok_bm3 and len(cleaned3) >= max(140, target_body_r2_min - 40):
                raw_body_r2 = cleaned3
                break
            if ok_bm3 and len(cleaned3) > len(raw_body_r2):
                raw_body_r2 = cleaned3

        if not raw_body_r2:
            raw_body_r2 = (
                f"Min sendiri masih ingat betapa seronoknya lepak depan TV kotak sambil bergilir-gilir "
                f"memegang DualShock 2 untuk melepasi setiap cabaran dalam {title} ini."
            )

        reply2_final = _assemble_strict_450_to_490(
            header_line=header_r2,
            narrative_body=raw_body_r2,
            footer_block=footer_r2,
            meta=meta,
            used_closers=used_closers,
        )

        return post1_final, reply1_final, reply2_final
    finally:
        x06.llm_engine.unload()


# ==============================================================================
# 4. PENERBIT BEBENANG THREADS GRAPH API v1.0 (CAROUSEL + VIDEO + REPLY)
# ==============================================================================
class ThreadsShowcasePublisher:
    def __init__(self, user_id: str, access_token: str) -> None:
        self.user_id = user_id
        self.access_token = access_token

    def _post_form(self, endpoint: str, payload: Dict[str, Any], timeout: int = 45) -> Dict[str, Any]:
        body = dict(payload)
        body["access_token"] = self.access_token
        resp = requests.post(f"{THREADS_GRAPH_V1}/{endpoint}", data=body, timeout=timeout)
        data = resp.json() if resp.text else {}
        if resp.status_code != 200 or "id" not in data:
            raise RuntimeError(f"Threads API ralat pada {endpoint} (HTTP {resp.status_code}): {json.dumps(data)}")
        return data

    def wait_container_finished(self, container_id: str, max_wait_sec: int = 90) -> None:
        """Menunggu sehingga status kontena media Threads bertukar kepada FINISHED."""
        deadline = time.time() + max_wait_sec
        while time.time() < deadline:
            resp = requests.get(
                f"{THREADS_GRAPH_V1}/{container_id}",
                params={"fields": "status,error_message", "access_token": self.access_token},
                timeout=20,
            )
            data = resp.json() if resp.text else {}
            status = str(data.get("status") or "").upper()
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Kontena Threads gagal diproses ({container_id}): {json.dumps(data)}")
            time.sleep(3.0)
        raise TimeoutError(f"Tamat masa menunggu status FINISHED bagi kontena Threads: {container_id}")

    def publish_carousel_root_post(
        self,
        box2d_url: str,
        screenshot_url: str,
        caption_text: str,
        topic_tag: str,
        game_title: str,
    ) -> str:
        """Menerbitkan Pos #1 sebagai Carousel 2 Gambar (Box 2D + Screenshot) dengan sandaran 1 Gambar."""
        if len(caption_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Teks Post #1 melebihi 500 aksara ({len(caption_text)}).")

        try:
            c1 = self._post_form(
                f"{self.user_id}/threads",
                {
                    "media_type": "IMAGE",
                    "image_url": box2d_url,
                    "is_carousel_item": "true",
                    "alt_text": f"Kulit kotak depan {game_title} PlayStation 2",
                },
            )
            c2 = self._post_form(
                f"{self.user_id}/threads",
                {
                    "media_type": "IMAGE",
                    "image_url": screenshot_url,
                    "is_carousel_item": "true",
                    "alt_text": f"Tangkap layar gameplay {game_title} PS2",
                },
            )
            child1_id = str(c1["id"])
            child2_id = str(c2["id"])

            self.wait_container_finished(child1_id, max_wait_sec=45)
            self.wait_container_finished(child2_id, max_wait_sec=45)

            parent = self._post_form(
                f"{self.user_id}/threads",
                {
                    "media_type": "CAROUSEL",
                    "children": f"{child1_id},{child2_id}",
                    "text": caption_text,
                    "topic_tag": topic_tag,
                },
            )
            parent_id = str(parent["id"])
            self.wait_container_finished(parent_id, max_wait_sec=45)
            time.sleep(4.0)

            last_pub_err: Optional[Exception] = None
            for pub_try in range(1, 4):
                try:
                    pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": parent_id})
                    return str(pub["id"])
                except Exception as p_exc:
                    last_pub_err = p_exc
                    time.sleep(3.0 * pub_try)
            assert last_pub_err is not None
            raise last_pub_err
        except Exception as car_exc:
            console.print(f"[yellow]⚠️ Fallback Carousel ke 1 Gambar Box 2D ({car_exc})...[/yellow]")
            single = self._post_form(
                f"{self.user_id}/threads",
                {
                    "media_type": "IMAGE",
                    "image_url": box2d_url,
                    "text": caption_text,
                    "topic_tag": topic_tag,
                    "alt_text": f"Kulit kotak depan {game_title} PlayStation 2",
                },
            )
            single_id = str(single["id"])
            self.wait_container_finished(single_id, max_wait_sec=45)
            pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": single_id})
            return str(pub["id"])

    def publish_video_reply(
        self,
        video_url: str,
        caption_text: str,
        reply_to_id: str,
        game_title: str,
    ) -> str:
        """Menerbitkan Balasan #1 sebagai Video Gameplay MP4 + 1 pautan Shopee dalam bebenang."""
        if len(caption_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Teks Balasan #1 melebihi 500 aksara ({len(caption_text)}).")

        cont = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "VIDEO",
                "video_url": video_url,
                "text": caption_text,
                "reply_to_id": reply_to_id,
                "alt_text": f"Sedutan video gameplay {game_title} PlayStation 2",
            },
            timeout=60,
        )
        vid_container_id = str(cont["id"])
        console.print(f"[cyan]⏳ Menunggu pemprosesan video Threads (container={vid_container_id})...[/cyan]")
        self.wait_container_finished(vid_container_id, max_wait_sec=110)

        pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": vid_container_id})
        return str(pub["id"])

    def publish_text_reply(self, caption_text: str, reply_to_id: str) -> str:
        """Menerbitkan Balasan #2 (Interaksi Pembaca tanpa pautan) dalam bebenang."""
        if len(caption_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Teks Balasan #2 melebihi 500 aksara ({len(caption_text)}).")

        cont = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "TEXT",
                "text": caption_text,
                "reply_to_id": reply_to_id,
            },
        )
        txt_container_id = str(cont["id"])
        time.sleep(2.0)
        pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": txt_container_id})
        return str(pub["id"])


# ==============================================================================
# 5. ORKESTRATOR UTAMA CLI (`T06`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="T06: Penerbit Bebenang Katalog PS2 (Metadata Penuh + Video & Link Shopee) ke Threads"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa menerbitkan ke Threads.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk game tertentu.")
    args = parser.parse_args()

    t_start = time.time()
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("t06_threads_showcase_run", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses T06 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return 0

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = ThreadsSkraperStore(THREADS_SKRAPER_DB_PATH)
        recent = store.get_recent_history(limit=15)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS BEBENANG KATALOG SKRAPER (T06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'PRODUKSI LIVE THREADS (@ps2retro.my)'} | "
                "Pos #1: Sinopsis & Metadata Penuh | Pos #2 (Video): Ulasan + Link Shopee | Pos #3: Interaksi[/dim]",
                border_style="cyan",
            )
        )

        game, cycle_no = store.select_next_game_readonly(forced_title=args.game)
        if not game:
            console.print("[bold red]❌ Tiada tajuk game lengkap (Box2D+Screenshot+Video) ditemui![/bold red]")
            return 1

        meta = _extract_rich_game_metadata(game)
        link_placement = "LINK_IN_VIDEO_POST2"
        product = store.pick_rotating_shopee_product_readonly(recent=recent)

        last_mood = str(recent[0].get("mood_code", "")) if recent else ""
        avail_moods = [m for m in STABILIZED_4_MOODS if m["code"] != last_mood] or STABILIZED_4_MOODS
        chosen_mood = random.choice(avail_moods)
        chosen_topic_tag = random.choice(TOPIC_TAGS_POOL)

        post1_text, reply1_text, reply2_text = generate_threads_showcase_bundle(
            mood=chosen_mood,
            game=game,
            product=product,
        )

        c1, c2, c3 = len(post1_text), len(reply1_text), len(reply2_text)
        meta_banner = (
            f"Terbitan: {meta['release_date_label']} | Pembangun: {meta['developer']} | "
            f"Penerbit: {meta['publisher']} | Pemain: {meta['players_label']} | Rating: {meta['rating_label']}"
        )

        console.print(
            Panel(
                f"[dim]{meta_banner}[/dim]\n\n"
                f"[bold yellow]1/3 POS UTAMA :: Carousel Box 2D + Screenshot ({c1}/500 aksara | Topic: #{chosen_topic_tag}):[/bold yellow]\n"
                f"[white]{post1_text}[/white]\n\n"
                f"[bold magenta]2/3 BALASAN #1 (POS KEDUA) :: Video Gameplay MP4 + Link Shopee ({c2}/500 aksara | {product['product_code']}):[/bold magenta]\n"
                f"[white]{reply1_text}[/white]\n\n"
                f"[bold green]3/3 BALASAN #2 :: Interaksi Pembaca Tanpa Pautan ({c3}/500 aksara):[/bold green]\n"
                f"[cyan]{reply2_text}[/cyan]",
                title=f"Pratonton Bebenang Threads :: {meta['title']} ({meta['region']}) [Cycle #{cycle_no}]",
                border_style="green",
            )
        )

        if args.dry_run:
            preview_payload = {
                "mode": "DRY_RUN",
                "generated_at_myt": now_myt.isoformat(),
                "game_uid": str(game["game_uid"]),
                "title": meta["title"],
                "alt_title": meta["alt_title"],
                "region": meta["region"],
                "developer": meta["developer"],
                "publisher": meta["publisher"],
                "players": meta["players_raw"],
                "rating": meta["rating_label"],
                "cycle_no": cycle_no,
                "mood_code": chosen_mood["code"],
                "link_placement": link_placement,
                "shopee_product_code": str(product["product_code"]),
                "topic_tag": chosen_topic_tag,
                "post1_chars": c1,
                "post1_caption": post1_text,
                "reply1_chars": c2,
                "reply1_video_caption": reply1_text,
                "reply2_chars": c3,
                "reply2_interaction_text": reply2_text,
            }
            LAST_OUTPUT_JSON.write_text(json.dumps(preview_payload, indent=2, ensure_ascii=False), encoding="utf-8")
            console.print(f"[bold green]✅ Simulasi --dry-run T06 selesai (JSON: {LAST_OUTPUT_JSON}).[/bold green]")
            return 0

        creds = t02.load_threads_credentials(sync_gh_secret=False)
        pub = ThreadsShowcasePublisher(user_id=creds.user_id, access_token=creds.access_token)

        # 1. Terbit Pos #1 (Carousel Box 2D + Screenshot - Sinopsis & Metadata Penuh)
        post1_id = pub.publish_carousel_root_post(
            box2d_url=str(game["box2d_proxy_url"]).strip(),
            screenshot_url=str(game["screenshot_proxy_url"]).strip(),
            caption_text=post1_text,
            topic_tag=chosen_topic_tag,
            game_title=meta["title"],
        )
        console.print(f"[green]🚀 1/3 Pos Utama Carousel diterbitkan:[/green] {post1_id}")

        # 2. Terbit Balasan #1 (Pos Kedua: Video Gameplay MP4 + Link Shopee)
        time.sleep(3.0)
        reply1_id = pub.publish_video_reply(
            video_url=str(game["video_proxy_url"]).strip(),
            caption_text=reply1_text,
            reply_to_id=post1_id,
            game_title=meta["title"],
        )
        console.print(f"[green]🚀 2/3 Balasan Video Gameplay + Link Shopee diterbitkan:[/green] {reply1_id}")

        # 3. Terbit Balasan #2 (Interaksi Pembaca Tanpa Pautan)
        time.sleep(3.0)
        reply2_id = pub.publish_text_reply(
            caption_text=reply2_text,
            reply_to_id=reply1_id,
        )
        console.print(f"[green]🚀 3/3 Balasan Interaksi diterbitkan:[/green] {reply2_id}")

        ps2art_redis.increment_rotation_score("t06_shopee_products", str(product["product_code"]), delta=1.0)

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "cycle_no": cycle_no,
            "game_uid": str(game["game_uid"]),
            "ss_game_id": str(game.get("ss_game_id") or ""),
            "title": meta["title"],
            "region": meta["region"],
            "mood_code": chosen_mood["code"],
            "link_placement": link_placement,
            "topic_tag": chosen_topic_tag,
            "post1_caption": post1_text,
            "post1_chars": c1,
            "reply1_video_caption": reply1_text,
            "reply1_chars": c2,
            "reply2_interaction_text": reply2_text,
            "reply2_chars": c3,
            "shopee_product_code": str(product["product_code"]),
            "shopee_url": str(product["shopee_url"]),
            "post1_media_id": post1_id,
            "reply1_video_id": reply1_id,
            "reply2_reply_id": reply2_id,
        }
        store.save_record(final_rec)

        try:
            vec_uid = f"ps2art_threads_{game['game_uid']}_c{cycle_no}_{now_epoch}"
            ps2art_vector.upsert_story_vector(
                post_uid=vec_uid,
                game_title=meta["title"],
                story_text=post1_text,
                extra_meta={
                    "platform": "threads",
                    "game_uid": str(game["game_uid"]),
                    "cycle_no": cycle_no,
                    "post1_media_id": post1_id,
                },
            )
        except Exception as v_exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector: {v_exc}[/yellow]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Bebenang Threads Berjaya (T06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Peringkat Bebenang", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Tajuk Game PS2", f"{meta['title']} ({meta['region']}) [Cycle #{cycle_no}]")
        tbl.add_row("Kedudukan Link Shopee", f"{link_placement} ({product['product_code']})")
        tbl.add_row("1/3 Pos Carousel (Sinopsis)", f"{post1_id} ({c1}/500 aksara)")
        tbl.add_row("2/3 Balasan Video + Shopee", f"{reply1_id} ({c2}/500 aksara)")
        tbl.add_row("3/3 Balasan Interaksi", f"{reply2_id} ({c3}/500 aksara)")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)
        return 0

    finally:
        if lock_token:
            ps2art_redis.release_lock("t06_threads_showcase_run", lock_token)


if __name__ == "__main__":
    sys.exit(main())
