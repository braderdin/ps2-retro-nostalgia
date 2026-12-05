#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - THREADS REDDIT RETRO + VISION OCR POSTER (T13)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T13_threads_reddit_story_poster.py
#
# FUNGSI UTAMA:
# 1. 100% Gambar Asli Reddit + Vision OCR (384px, 1 Gambar = 1 Panggilan VLM):
#    - Menggunakan sumber & gambar Reddit kongsi daripada X13 (`temp/x13_last_reddit_post.json`)
#      jika masih segar (<= 3 jam) dan belum disiarkan di Threads dalam 60 hari,
#      atau menarik pos bergambar asli daripada subreddit retro melalui 4 lapisan.
#    - Setiap gambar diproses secara berasingan (1 gambar = 1 panggilan VLM + reset()).
#    - Untuk siaran langsung Threads, gambar dimuat naik sementara ke Backblaze B2
#      melalui `X03_b2_proxy_client.py` dan dipadam semula selepas diterbitkan.
# 2. Kawalan Ketat 440–490 Aksara (Di Bawah Had Mutlak 500 Aksara Threads):
#    - Pos Utama (Root - Carousel / Single Image + 1 Topic Tag): 440–490 aksara
#      Bahasa Melayu Malaysia tanpa pautan luar & tamat pada noktah lengkap.
#    - Balasan #1 (Pos Kedua): 70% promosi produk Shopee berkaitan (pautan bergilir
#      daripada `ps2_shopee_products.db` mod ?mode=ro) / 30% soalan interaksi pembaca,
#      juga disusun lengkap pada julat 440–490 aksara.
# 3. Pengasingan Pangkalan Data SQLite3 (< 26 MB Auto-Split):
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_threads_reddit_posts_history.db`.
#    - Semua fail `.db` lain dibuka secara READ-ONLY (`?mode=ro`) sahaja.
# ==============================================================================

import argparse
import hashlib
import html
import importlib.util
import inspect
import json
import os
import random
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import httpx
import requests
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# LALUAN PROJEK & PEMUATAN MODUL TERAS (X01-X07, T02, T03)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, ENGINE_01_DIR, PROJECT_ROOT):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _bootstrap_local_env_if_needed() -> None:
    """Memuatkan .env.local apabila berjalan secara tempatan (bukan GitHub Actions)."""
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        return
    if not ENV_LOCAL_PATH.exists():
        return
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=False)
    except Exception:
        for raw_line in ENV_LOCAL_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_bootstrap_local_env_if_needed()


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


os.environ.setdefault("PS2N_VISION_MAX_DIM", "384")
os.environ.setdefault("PS2N_VISION_REPEAT_PENALTY", "1.16")
os.environ.setdefault("PS2N_VISION_MAX_TOKENS", "1000")

cfg: Any = _load_module("X01_config", ENGINE_01_DIR / "X01_config.py")
x03: Any = _load_module("X03_b2_proxy_client", ENGINE_01_DIR / "X03_b2_proxy_client.py")
x04: Any = _load_module("X04_redis_sharded", ENGINE_01_DIR / "X04_redis_sharded.py")
x05: Any = _load_module("X05_vector_sharded", ENGINE_01_DIR / "X05_vector_sharded.py")
x06: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
x07: Any = _load_module("X07_vision_ocr_analyzer", ENGINE_01_DIR / "X07_vision_ocr_analyzer.py")
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")

PS2RedisShardedManager: Any = getattr(x04, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(x05, "PS2VectorShardedManager")
llm_engine: Any = getattr(x06, "llm_engine")
vision_analyzer: Any = getattr(x07, "vision_analyzer")

# Ruang nama Redis & Vector terasing khusus untuk T13 (Threads Reddit)
threads_reddit_redis = PS2RedisShardedManager(namespace="ps2n_threads_reddit")
threads_reddit_vector = PS2VectorShardedManager(namespace="ps2n_threads_reddit")


# ==============================================================================
# [KONFIGURASI TUNING T13 - HAD 440–490 AKSARA, OCR 384PX & 4 MOOD STABIL]
# ==============================================================================
THREADS_MIN_CHARS: int = 440
THREADS_MAX_CHARS: int = 490
THREADS_HARD_LIMIT: int = 500

STORY_MAX_TOKENS: int = 2500
OCR_MAX_DIM: int = 384
OCR_MAX_IMAGES: int = 4
UPLOAD_MAX_IMAGE_BYTES: int = 950 * 1024

# Nisbah Balasan Pertama: 70% Link Produk Shopee (jika berkaitan) / 30% Interaksi
PROMO_REPLY_RATIO: float = 0.70

# Tempoh Sekatan Ulangan T13 Sendiri (60 Hari Tepat / 5 Hari Serupa)
EXACT_MATCH_THRESHOLD: float = 0.95
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_MATCH_THRESHOLD: float = 0.90
SIMILAR_COOLDOWN_DAYS: int = 5
IMAGE_SHA256_COOLDOWN_DAYS: int = 60
REDDIT_POST_COOLDOWN_DAYS: int = 60

# Had Saiz Fail SQLite3 untuk GitHub (< 30 MB per fail; auto-split pada 26 MB)
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_MEDIA_DIR: Path = TEMP_DIR / "t13_threads_reddit_media"

# Fail .db READ/WRITE EKSKLUSIF untuk T13 sahaja
THREADS_REDDIT_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_threads_reddit_posts_history.db"

# Fail .db READ-ONLY (?mode=ro) — DILARANG KERAS TULIS/UBAH
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
GAMES_DB_PATH: Path = DATA_DIR / "ps2_games_catalog.db"

X13_LAST_OUTPUT_JSON: Path = TEMP_DIR / "x13_last_reddit_post.json"
T13_LAST_OUTPUT_JSON: Path = TEMP_DIR / "t13_last_reddit_post.json"

MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"

CORE_RETRO_SUBS: List[str] = [
    "ps2",
    "ps2homebrew",
    "PlayStation2",
    "ps1",
    "psx",
    "anbernic",
    "RG35XX",
    "MiyooMini",
    "SBCGaming",
    "retroid",
    "Handhelds",
    "retrogaming",
    "RetroConsole",
    "crtgaming",
    "consolemodding",
]

LOW_STORY_TITLE_PATTERNS = (
    r"\bhow much is this worth\b",
    r"\bprice check\b",
    r"\bis this fake\b",
    r"\bauthenticity check\b",
    r"\bfor sale\b",
    r"\bthrift haul\b",
)

REDDIT_APP_HEADERS: Dict[str, str] = {
    "User-Agent": "linux:ps2-retro-nostalgia-threads-curator:v1.0.0 (by /u/ps2retronostalgia)",
    "Accept": "application/json, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

IMAGE_FETCH_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

TOPIC_TAGS_POOL: Tuple[str, ...] = (
    "PS2Malaysia",
    "RetroGaming",
    "PlayStation2",
    "PS2RetroNostalgia",
)

POST1_EMOJI_BANNERS: List[Tuple[str, str]] = [
    ("🎮", "🕹️"),
    ("🕹️", "✨"),
    ("💾", "🎮"),
    ("📺", "🔥"),
    ("👾", "🎮"),
    ("📀", "✨"),
    ("🔥", "🎯"),
    ("💎", "🕹️"),
]

# ==============================================================================
# 1. EMPAT MOOD PENALAAN STABIL UNTUK TEXT-ONLY (temp=0.30 hingga 0.52)
# ==============================================================================
STABILIZED_4_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Pemerhatian Ketat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "instruction": (
            "Fokus pada fakta sebenar yang kelihatan dalam gambar, teks OCR, dan tajuk "
            "sumber komuniti tanpa menambah rekaan luar."
        ),
    },
    {
        "mood_id": "M2_ULASAN_KOLEKTOR",
        "label": "Mood 2 :: Ulasan Kolektor Retro Seimbang",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "instruction": (
            "Ulas butiran menarik pada perkakasan konsol, kulit kotak game, atau setup retro "
            "dengan nada kolektor Malaysia yang matang."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai Komuniti Retro",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "instruction": (
            "Buka perbualan kedai kopi yang menyerlahkan pengalaman pemain konsol klasik dan "
            "ajak komuniti berkongsi pandangan."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Nostalgia Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "instruction": (
            "Kaitkan visual gambar tersebut dengan suasana ruang tamu dan memori zaman "
            "membesar bersama konsol klasik di Malaysia."
        ),
    },
]

POST1_HEADER_TEMPLATES: List[str] = [
    "{em1} Perkongsian Komuniti Retro :: r/{subreddit} {em2}",
    "{em1} Sorotan Visual Kolektor :: r/{subreddit} {em2}",
    "{em1} Catatan Dunia Konsol Klasik :: r/{subreddit} {em2}",
    "{em1} Lensa Komuniti Retro :: r/{subreddit} {em2}",
    "{em1} Arkib Perkakasan & Nostalgia :: r/{subreddit} {em2}",
    "{em1} Sembang Komuniti PS2 & Retro :: r/{subreddit} {em2}",
]

POST1_FOOTER_TEMPLATES: List[str] = [
    "\n\n🧵 Sembang lanjut & perkongsian komuniti ada di balasan bawah 👇",
    "\n\n💬 Apa pandangan korang tengok gambar ni? Sambung sembang kat bawah 👇",
    "\n\n🕹️ Tengok balasan pertama kat bawah untuk sembang lanjut dengan geng retro 👇",
    "\n\n✨ Korang pernah jumpa atau simpan set macam ni dulu? Kongsi kat bawah 👇",
]

RETRO_NARRATIVE_PADDING_POOL: List[str] = [
    "Perkongsian daripada komuniti r/{subreddit} ini membuktikan minat terhadap konsol klasik era 2000-an tetap hidup sampai sekarang.",
    "Bagi peminat permainan retro di Malaysia, setiap butiran fizikal dan susunan perkakasan sebegini sentiasa menggamit memori lama.",
    "Walaupun teknologi permainan moden semakin canggih, kepuasan menghidupkan semula sistem klasik tetap memberikan rasa yang sukar diganti.",
    "Ramai pemain generasi 90-an dan awal 2000-an pasti tersenyum bila melihat semula khazanah konsol serta koleksi permainan sebegini.",
    "Perbincangan santai dalam komuniti retro antarabangsa juga menunjukkan ramai masih menjaga rapi konsol lama mereka supaya terus berfungsi.",
    "Setiap gambar koleksi dan setup lama seperti ini menjadi bukti betapa kuatnya nilai sentimental zaman PlayStation dan konsol retro.",
]

RETRO_MICRO_CLOSERS: List[str] = [
    "Memang menggamit kenangan zaman sekolah dulu.",
    "Khazanah retro macam ni memang wajar terus dijaga.",
    "Nostalgia era 2000-an sentiasa segar dalam ingatan.",
    "Minat peminat konsol klasik memang tak pernah padam.",
]

SHOPEE_REPLY_HEADS: List[str] = [
    "🎮 Rindu nak hidupkan semula konsol PS2 lama kat rumah tanpa risau cakera calar? Korang boleh pilih sendiri senarai tajuk kegemaran masuk dalam {short_product} siap sistem OPL stabil.",
    "🕹️ Ramai geng 30-an di Malaysia dah keluarkan balik konsol PS2 dari stor dan layan terus guna {short_product}! Tak perlu pening kepala cari CD lama yang susah nak baca lagi.",
    "💾 Kalau lens optik PS2 kat rumah dah lemah atau lambat baca disk, cara paling kemas dan selamat ialah beralih kepada {short_product} supaya terus cucuk di port USB dan main.",
    "🔥 Nak layan semula game klasik zaman sekolah hujung minggu ni dengan member atau anak-anak? Semak pakej {short_product} yang sudah diuji satu per satu sebelum penghantaran.",
    "⚡ Senang kerja sekarang bila semua tajuk kegemaran tersusun kemas dalam {short_product}! Lepas buat pesanan di Shopee, korang boleh terus hantar senarai game pilihan di ruangan chat.",
    "🎯 Khas untuk peminat PlayStation 2 di seluruh Malaysia yang nak setup kemas di ruang tamu! Tengok pilihan {short_product} yang sesuai sama ada untuk model PS2 Fat atau PS2 Slim.",
]

SHOPEE_REPLY_PADDING_SENTENCES: List[str] = [
    "Setiap unit disediakan dengan susunan menu OPL yang kemas supaya masa loading lebih pantas dan lancar.",
    "Pastikan korang semak keserasian konsol PS2 Matrix atau Non-Matrix supaya terus berfungsi tanpa masalah.",
    "Penghantaran pantas dari Malaysia dengan bungkusan selamat terus ke pintu rumah korang.",
    "Pilihan tajuk merangkumi game aksi, lumba kereta, bola sepak klasik, RPG, serta permainan 2-player.",
]

INTERACTION_REPLY_BLOCKS: List[str] = [
    (
        "💬 Kalau korang diberi peluang pasang semula satu konsol atau handheld klasik malam ni, "
        "game era 2000-an mana yang paling cepat buat korang lupa masa? Min sendiri masih teringat "
        "suasana lepak depan TV kotak sambil bergilir-gilir memegang kontroler dengan kawan-kawan "
        "lepas habis waktu sekolah dulu. Cuba kongsi tajuk paling melekat dalam ingatan korang kat ruangan balas!"
    ),
    (
        "🕹️ Korang lagi selesa layan permainan klasik terus pada konsol asal dengan TV CRT, atau lebih "
        "gemar guna handheld retro moden macam Anbernic dan Miyoo Mini masa santai? Setiap cara ada "
        "kelebihan tersendiri, lebih-lebih lagi bila kita nak ulang semula jalan cerita game zaman membesar "
        "dulu tanpa gangguan. Jom kongsi setup retro kegemaran korang kat rumah sekarang!"
    ),
    (
        "💾 Siapa kat sini masih simpan Memory Card 8MB atau kad memori lama dengan save data zaman "
        "sekolah dulu? Kadang-kadang bila buka balik senarai fail lama tu, terus teringat betapa gigihnya "
        "kita berjaga malam semata-mata nak habiskan misi terakhir atau buka watak rahsia. Game apa "
        "yang paling lama korang simpan failnya sampai hari ni?"
    ),
    (
        "📺 Antara game aksi, RPG panjang, lumba kereta, dengan bola sepak klasik era PlayStation, "
        "genre mana yang paling banyak habiskan masa cuti sekolah korang dulu? Zaman sebelum internet "
        "laju dulu, segala rahsia dan kod cheat memang bergantung pada perkongsian kawan-kawan dan "
        "majalah permainan video. Cerita sikit pengalaman paling epik korang kat bawah!"
    ),
    (
        "🔥 Pernah tak korang alami detik cemas skrin merah masa tengah semangat nak pasang cakera "
        "game PS2 zaman dulu? Punyalah macam-macam petua kita cuba daripada lap cakera guna kain lembut "
        "sampai sengetkan kedudukan konsol semata-mata nak bagi skrin loading lepas! Korang pernah buat "
        "petua pelik apa lagi masa zaman PS1 dan PS2 dulu?"
    ),
    (
        "🎯 Kalau korang buka semula kedai game retro kecil-kecilan macam zaman awal 2000-an, tiga tajuk "
        "permainan klasik apa yang wajib dipasang pada setiap skrin TV? Dulu setiap kali lalu depan "
        "kedai game, bunyi kesan khas dan sorakan pemain multiplayer memang buat kaki automatik berhenti "
        "menjenguk. Kongsikan senarai wajib korang kat ruangan balas!"
    ),
]

INTERACTION_PADDING_SENTENCES: List[str] = [
    "Kenangan bermain bersama adik-beradik dan rakan sekampung memang sukar ditukar ganti.",
    "Setiap konsol klasik ada cerita dan bunyi skrin permulaan ikonik yang tersendiri.",
    "Komuniti retro di Malaysia sentiasa meriah bila berkongsi kisah koleksi lama masing-masing.",
]

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)

META_REFUSAL_MARKERS: Tuple[str, ...] = (
    "cikgu", "maaf,", "maaf min", "tak boleh buat", "tidak dapat memenuhi",
    "sebagai ai", "sebagai model", "saya tidak boleh", "arahan bercanggah",
    "peraturan tidak membenarkan", "cannot fulfill", "i cannot",
)


# ==============================================================================
# 2. PEMBANTU PANGKALAN DATA EKSKLUSIF T13 (< 26MB) & BACA-SAHAJA (?mode=ro)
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
    """Membuka fail .db luaran secara READ-ONLY (?mode=ro) supaya sifar pengubahsuaian & sifar konflik Git."""
    if not db_path.exists():
        return None
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def get_myt_calendar_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    day_name = days_bm[now.weekday()]
    month_name = months_bm[now.month - 1]
    full_ts = f"{day_name}, {now.day:02d} {month_name} {now.year} | {now.strftime('%I:%M %p')} MYT"
    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": day_name,
        "month_name": month_name,
        "year": now.year,
        "full_timestamp": full_ts,
    }


class ThreadsRedditCoordinator:
    """
    Koordinator pangkalan data eksklusif untuk T13:
    - Baca & Tulis EKSKLUSIF: `data/ps2_threads_reddit_posts_history.db`.
    - Baca Sahaja (?mode=ro): `ps2_shopee_products.db`, `ps2_skraper_catalog.db`, `ps2_games_catalog.db`.
    """

    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        self._init_db(THREADS_REDDIT_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_reddit_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    reddit_post_id TEXT NOT NULL,
                    title_sha256 TEXT DEFAULT '',
                    subreddit TEXT NOT NULL,
                    reddit_title TEXT NOT NULL,
                    reddit_permalink TEXT DEFAULT '',
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    topic_tag TEXT DEFAULT '',
                    image_source_type TEXT NOT NULL,
                    image_count INTEGER NOT NULL,
                    image_sha256_list TEXT DEFAULT '[]',
                    ocr_summary TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    post_chars INTEGER DEFAULT 0,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT DEFAULT 'INTERACTION_NO_LINK',
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    reply_text TEXT DEFAULT '',
                    reply_chars INTEGER DEFAULT 0,
                    threads_post_id TEXT DEFAULT '',
                    threads_reply_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trph_epoch ON threads_reddit_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trph_rid ON threads_reddit_post_history(reddit_post_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trph_hash ON threads_reddit_post_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def _list_all_t13_dbs(self) -> List[Path]:
        dbs: List[Path] = []
        if THREADS_REDDIT_HISTORY_DB_PATH.exists():
            dbs.append(THREADS_REDDIT_HISTORY_DB_PATH)
        shards = sorted(DATA_DIR.glob("ps2_threads_reddit_posts_history_part*.db"), reverse=True)
        dbs.extend(shards)
        return dbs

    def enforce_sqlite_size_guard(self) -> Dict[str, Any]:
        if not THREADS_REDDIT_HISTORY_DB_PATH.exists():
            return {"status": "NEW_DB", "size_mb": 0.0}

        cur_size = THREADS_REDDIT_HISTORY_DB_PATH.stat().st_size
        if cur_size < SQLITE_MAX_SAFE_BYTES:
            return {"status": "OK_UNDER_26MB", "size_mb": round(cur_size / (1024 * 1024), 2)}

        conn = sqlite3.connect(str(THREADS_REDDIT_HISTORY_DB_PATH))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()

        cur_size = THREADS_REDDIT_HISTORY_DB_PATH.stat().st_size
        if cur_size < SQLITE_MAX_SAFE_BYTES:
            return {"status": "VACUUMED_OK", "size_mb": round(cur_size / (1024 * 1024), 2)}

        existing_shards = sorted(DATA_DIR.glob("ps2_threads_reddit_posts_history_part*.db"))
        next_idx = len(existing_shards) + 1
        shard_path = DATA_DIR / f"ps2_threads_reddit_posts_history_part{next_idx:03d}.db"
        self._init_db(shard_path)

        src_conn = sqlite3.connect(str(THREADS_REDDIT_HISTORY_DB_PATH))
        dst_conn = sqlite3.connect(str(shard_path))
        try:
            total_rows = int(src_conn.execute("SELECT COUNT(*) FROM threads_reddit_post_history").fetchone()[0])
            move_count = max(1, total_rows // 2)
            old_rows = src_conn.execute(
                "SELECT * FROM threads_reddit_post_history ORDER BY posted_epoch ASC LIMIT ?",
                (move_count,),
            ).fetchall()

            if old_rows:
                cols = [d[1] for d in src_conn.execute("PRAGMA table_info(threads_reddit_post_history)").fetchall()]
                non_id_cols = [c for c in cols if c != "id"]
                id_idx = cols.index("id")
                col_indices = [cols.index(c) for c in non_id_cols]
                placeholders = ", ".join(["?"] * len(non_id_cols))
                col_names_sql = ", ".join(non_id_cols)

                ids_to_delete: List[int] = []
                for r in old_rows:
                    ids_to_delete.append(int(r[id_idx]))
                    vals = [r[i] for i in col_indices]
                    dst_conn.execute(
                        f"INSERT OR IGNORE INTO threads_reddit_post_history ({col_names_sql}) VALUES ({placeholders})",
                        vals,
                    )
                dst_conn.commit()
                src_conn.executemany("DELETE FROM threads_reddit_post_history WHERE id = ?", [(i,) for i in ids_to_delete])
                src_conn.commit()
                src_conn.execute("VACUUM")
                src_conn.commit()
        finally:
            src_conn.close()
            dst_conn.close()

        all_shards = sorted(DATA_DIR.glob("ps2_threads_reddit_posts_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)

        _clean_wal(THREADS_REDDIT_HISTORY_DB_PATH)
        return {"status": "SPLIT_COMPLETED", "created_shard": shard_path.name}

    def is_reddit_post_used_in_t13(
        self,
        reddit_post_id: str,
        reddit_title: str,
        now_epoch: int,
    ) -> Tuple[bool, str]:
        cutoff_epoch = now_epoch - (REDDIT_POST_COOLDOWN_DAYS * 86400)
        norm_title = re.sub(r"\s+", " ", (reddit_title or "").strip().lower())
        title_hash = hashlib.sha256(norm_title.encode("utf-8")).hexdigest() if norm_title else ""

        if reddit_post_id:
            dup_id, _ = threads_reddit_redis.is_duplicate_fingerprint(f"t13_reddit_id:{reddit_post_id}")
            if dup_id:
                return True, f"ID Reddit '{reddit_post_id}' sudah digunakan T13 (< 60 hari)."
        if title_hash:
            dup_t, _ = threads_reddit_redis.is_duplicate_fingerprint(f"t13_title_sha256:{title_hash}")
            if dup_t:
                return True, "Tajuk pos Reddit sama sudah digunakan T13 (< 60 hari)."

        for db_p in self._list_all_t13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                row = conn.execute(
                    """
                    SELECT posted_epoch FROM threads_reddit_post_history
                    WHERE (reddit_post_id = ? OR (title_sha256 != '' AND title_sha256 = ?))
                      AND posted_epoch > ?
                    LIMIT 1
                    """,
                    (str(reddit_post_id), title_hash, cutoff_epoch),
                ).fetchone()
                if row:
                    age_days = round((now_epoch - int(row[0])) / 86400.0, 1)
                    return True, f"Pos/Tajuk Reddit sama pernah disiarkan T13 {age_days} hari lalu."
            finally:
                conn.close()

        return False, "OK"

    def are_images_used_in_t13(
        self,
        image_paths: List[Path],
        now_epoch: int,
    ) -> Tuple[bool, List[str], str]:
        cutoff_epoch = now_epoch - (IMAGE_SHA256_COOLDOWN_DAYS * 86400)
        hashes: List[str] = []

        for p in image_paths:
            if not p.exists():
                continue
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            hashes.append(sha)

            is_dup_r, _ = threads_reddit_redis.is_duplicate_fingerprint(f"t13_img_sha256:{sha}")
            if is_dup_r:
                return True, hashes, f"Gambar {p.name} (SHA256:{sha[:12]}...) sudah dipost T13 dalam 60 hari."

        if not hashes:
            return False, [], "Tiada hash gambar"

        for db_p in self._list_all_t13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                rows = conn.execute(
                    """
                    SELECT posted_epoch, image_sha256_list
                    FROM threads_reddit_post_history
                    WHERE posted_epoch > ? AND image_sha256_list != '[]'
                    """,
                    (cutoff_epoch,),
                ).fetchall()
                for posted_ep, raw_json in rows:
                    try:
                        past_hashes = set(json.loads(raw_json or "[]"))
                        overlap = past_hashes.intersection(hashes)
                        if overlap:
                            age_days = round((now_epoch - int(posted_ep)) / 86400.0, 1)
                            sample_h = next(iter(overlap))
                            return True, hashes, f"Gambar sama (SHA256:{sample_h[:12]}...) pernah dipost T13 {age_days} hari lalu."
                    except Exception:
                        continue
            finally:
                conn.close()

        return False, hashes, "Lulus (Gambar unik dalam rekod 60-hari T13)"

    def fetch_readonly_game_fact(self, topic_text: str) -> str:
        """Membaca fakta katalog game secara READ-ONLY (?mode=ro) sahaja."""
        low_topic = topic_text.lower()
        for db_p, table_name in ((SKRAPER_DB_PATH, "skraper_games"), (GAMES_DB_PATH, "ps2_games")):
            ro_conn = _open_readonly_sqlite(db_p)
            if ro_conn is None:
                continue
            ro_conn.row_factory = sqlite3.Row
            try:
                for row in ro_conn.execute(f"SELECT * FROM {table_name} LIMIT 1600").fetchall():
                    g = dict(row)
                    g_title = str(g.get("game_title") or g.get("title") or "").strip()
                    if g_title and len(g_title) >= 4 and g_title.lower() in low_topic:
                        yr = g.get("release_year") or g.get("year") or ""
                        genre = g.get("genre") or ""
                        desc = g.get("synopsis_en") or g.get("synopsis") or g.get("trivia") or g.get("description") or ""
                        return f"{g_title} ({yr}, {genre}): {str(desc)[:140]}"
            except Exception:
                pass
            finally:
                ro_conn.close()
        return ""

    def get_recent_t13_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen_hashes: set[str] = set()

        try:
            r_items = threads_reddit_redis.get_rolling_history(stream="threads_reddit", limit=limit)
            for obj in r_items:
                if isinstance(obj, dict):
                    h = obj.get("story_hash", "")
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(obj)
        except Exception:
            pass

        if THREADS_REDDIT_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(THREADS_REDDIT_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT post_uid, reddit_post_id, subreddit, reddit_title,
                           posted_at_iso, posted_epoch, persona_ref, mood_id,
                           story_bm, story_hash, reply_mode,
                           shopee_product_code, shopee_url
                    FROM threads_reddit_post_history
                    ORDER BY posted_epoch DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    h = d.get("story_hash", "")
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(d)
            finally:
                conn.close()

        records.sort(key=lambda x: int(x.get("posted_epoch", 0)), reverse=True)
        return records[:limit]

    def is_topic_relevant_to_products(self, subreddit: str, topic_text: str) -> bool:
        low = f"{subreddit} {topic_text}".lower()
        relevant_keywords = (
            "ps2", "playstation", "ps1", "psx", "opl", "fmcb", "opentuna", "fortuna",
            "memory card", "dualshock", "matrix", "modchip", "hdd", "usb", "pendrive",
            "console", "retro", "crt", "handheld", "anbernic", "rg35xx", "miyoo",
            "retroid", "sbcgaming", "game", "gaming", "disc", "laser", "lens",
        )
        return any(kw in low for kw in relevant_keywords)

    def pick_rotating_shopee_product_readonly(
        self,
        topic_text: str,
        recent_posts: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Membaca `data/ps2_shopee_products.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        ro_conn = _open_readonly_sqlite(SHOPEE_DB_PATH)
        if ro_conn is None:
            return None

        ro_conn.row_factory = sqlite3.Row
        try:
            all_rows = [
                dict(r)
                for r in ro_conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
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
        elif any(k in low for k in ("opl", "laser", "disc read", "lens", "fat", "slim", "scph", "hdd", "usb")):
            target_compat = "NON_MATRIX_OPL_SET"
        else:
            target_compat = "UNIVERSAL_STORAGE"

        recent_codes = [str(p.get("shopee_product_code", "")) for p in recent_posts[:5] if p.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""

        non_repeat = [r for r in all_rows if r["product_code"] != last_code] or all_rows
        fresh_pool = [r for r in non_repeat if r["product_code"] not in recent_codes] or non_repeat
        compat_pool = [r for r in fresh_pool if r["compatibility"] == target_compat] or fresh_pool

        by_code = {r["product_code"]: r for r in compat_pool}
        picked_code = threads_reddit_redis.pick_least_used_item(
            pool_name="t13_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        if picked_code and picked_code in by_code:
            return by_code[picked_code]
        return random.choice(compat_pool)

    def record_published_threads_reddit_post(
        self,
        record: Dict[str, Any],
        post_uid: str,
    ) -> None:
        norm_title = re.sub(r"\s+", " ", record["reddit_title"].strip().lower())
        title_sha256 = hashlib.sha256(norm_title.encode("utf-8")).hexdigest()
        img_hashes: List[str] = record.get("image_sha256_list", [])

        conn = sqlite3.connect(str(THREADS_REDDIT_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO threads_reddit_post_history (
                    post_uid, reddit_post_id, title_sha256, subreddit, reddit_title,
                    reddit_permalink, posted_at_iso, posted_epoch, run_env,
                    persona_ref, mood_id, topic_tag, image_source_type,
                    image_count, image_sha256_list, ocr_summary, story_bm,
                    post_caption, post_chars, story_hash, reply_mode,
                    shopee_product_code, shopee_url, reply_text, reply_chars,
                    threads_post_id, threads_reply_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uid,
                    record["reddit_post_id"],
                    title_sha256,
                    record["subreddit"],
                    record["reddit_title"],
                    record["reddit_permalink"],
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["persona_ref"],
                    record["mood_id"],
                    record["topic_tag"],
                    record["image_source_type"],
                    record["image_count"],
                    json.dumps(img_hashes),
                    record["ocr_summary"],
                    record["story_bm"],
                    record["post_caption"],
                    record["post_chars"],
                    record["story_hash"],
                    record["reply_mode"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    record["reply_text"],
                    record["reply_chars"],
                    record["threads_post_id"],
                    record["threads_reply_id"],
                    record["vector_shard"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        _clean_wal(THREADS_REDDIT_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

        try:
            threads_reddit_vector.upsert_story_vector(
                post_uid=f"t13_{post_uid}",
                game_title=f"threads_reddit:{record['subreddit']}:{record['reddit_title'][:60]}",
                story_text=record["story_bm"],
                extra_meta={
                    "source": "threads_reddit",
                    "reddit_post_id": record["reddit_post_id"],
                    "subreddit": record["subreddit"],
                    "mood_id": record["mood_id"],
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                },
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector T13: {exc}[/yellow]")

        try:
            cooldown_60d_sec = EXACT_COOLDOWN_DAYS * 86400
            threads_reddit_redis.save_published_post(
                post_uid=f"t13_{post_uid}",
                post_meta={
                    "source": "threads_reddit",
                    "published_at": record["posted_epoch"],
                    "reddit_post_id": record["reddit_post_id"],
                    "subreddit": record["subreddit"],
                    "threads_post_id": record["threads_post_id"],
                    "threads_reply_id": record["threads_reply_id"],
                    "reply_mode": record["reply_mode"],
                    "shopee_product_code": record["shopee_product_code"],
                    "image_sha256_list": img_hashes,
                },
                dedup_fingerprint=f"t13_story:{record['story_hash']}",
                dedup_ttl_seconds=cooldown_60d_sec,
            )
            threads_reddit_redis.mark_dedup_fingerprint(
                f"t13_reddit_id:{record['reddit_post_id']}",
                post_uid=f"t13_{post_uid}",
                ttl_seconds=cooldown_60d_sec,
            )
            threads_reddit_redis.mark_dedup_fingerprint(
                f"t13_title_sha256:{title_sha256}",
                post_uid=f"t13_{post_uid}",
                ttl_seconds=cooldown_60d_sec,
            )
            for sha in img_hashes:
                threads_reddit_redis.mark_dedup_fingerprint(
                    f"t13_img_sha256:{sha}",
                    post_uid=f"t13_{post_uid}",
                    ttl_seconds=cooldown_60d_sec,
                )

            threads_reddit_redis.push_rolling_history(
                record={
                    "post_uid": post_uid,
                    "reddit_post_id": record["reddit_post_id"],
                    "subreddit": record["subreddit"],
                    "reddit_title": record["reddit_title"],
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "persona_ref": record["persona_ref"],
                    "mood_id": record["mood_id"],
                    "story_bm": record["story_bm"],
                    "story_hash": record["story_hash"],
                    "reply_mode": record["reply_mode"],
                    "shopee_product_code": record["shopee_product_code"],
                    "shopee_url": record["shopee_url"],
                },
                stream="threads_reddit",
                max_items=20,
                also_push_global=False,
            )

            if record["reply_mode"] == "PROMO_PRODUCT_LINK" and record["shopee_product_code"]:
                threads_reddit_redis.increment_rotation_score("t13_shopee_products", record["shopee_product_code"])
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Redis T13: {exc}[/yellow]")


# ==============================================================================
# 3. PENARIK REDDIT 4-LAPISAN, MUAT TURUN GAMBAR & VISION OCR 384PX (1-BY-1)
# ==============================================================================
def _fetch_url_text(url: str, headers: Dict[str, str], timeout: float = 15.0) -> Tuple[int, str]:
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 200 and r.text:
                return 200, r.text
            first_code = r.status_code
    except Exception:
        first_code = 0

    try:
        r2 = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        return r2.status_code, r2.text
    except Exception as exc:
        return first_code, str(exc)


def clean_reddit_body(raw_text: Any, max_chars: int = 1400) -> str:
    if not raw_text:
        return ""
    text = html.unescape(str(raw_text))
    text = re.sub(r"<[^>]+>", " ", text)
    if text.strip() in ("[removed]", "[deleted]"):
        return ""
    text = re.sub(r">!([\s\S]*?)!<", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_~`#]", "", text)
    return re.sub(r"\s+", " ", text).strip()[:max_chars]


def extract_reddit_image_candidates(post_data: Dict[str, Any], max_images: int = 4) -> List[Dict[str, Any]]:
    slots: List[Dict[str, Any]] = []
    seen_primary: set[str] = set()

    def _add_slot(primary_u: Any, backup_u: Any = "") -> None:
        p_clean = html.unescape(str(primary_u or "")).strip().replace("&amp;", "&")
        b_clean = html.unescape(str(backup_u or "")).strip().replace("&amp;", "&")
        if not p_clean.startswith(("http://", "https://")):
            return
        if any(ext in p_clean.lower() for ext in (".mp4", ".gifv", "v.redd.it")):
            return
        if p_clean in seen_primary:
            return
        seen_primary.add(p_clean)
        alt_list = [p_clean]
        if b_clean.startswith(("http://", "https://")) and b_clean != p_clean:
            alt_list.append(b_clean)
        slots.append({"urls": alt_list})

    media_meta = post_data.get("media_metadata")
    if post_data.get("is_gallery") and isinstance(media_meta, dict):
        gallery_data = post_data.get("gallery_data") or {}
        gallery_items = gallery_data.get("items") or []
        ordered_ids = [
            it.get("media_id")
            for it in gallery_items
            if isinstance(it, dict) and it.get("media_id")
        ] or list(media_meta.keys())

        for mid in ordered_ids:
            if len(slots) >= max_images:
                break
            m_info = media_meta.get(mid) or {}
            if m_info.get("status") != "valid":
                continue
            previews = m_info.get("p") or []
            prev_u = ""
            if isinstance(previews, list) and previews and isinstance(previews[-1], dict):
                prev_u = str(previews[-1].get("u") or "")
            src_u = str((m_info.get("s") or {}).get("u") or "")
            _add_slot(prev_u or src_u, src_u if prev_u else "")

    direct_url = str(post_data.get("url") or "").strip()
    preview_backup = ""
    preview_obj = post_data.get("preview")
    if isinstance(preview_obj, dict):
        imgs = preview_obj.get("images") or []
        if imgs and isinstance(imgs[0], dict):
            res_list = imgs[0].get("resolutions") or []
            if isinstance(res_list, list) and res_list and isinstance(res_list[-1], dict):
                preview_backup = str(res_list[-1].get("url") or "")
            if not preview_backup:
                preview_backup = str((imgs[0].get("source") or {}).get("url") or "")

    if any(direct_url.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")) or (
        "i.redd.it" in direct_url or "i.imgur.com" in direct_url
    ):
        _add_slot(direct_url, preview_backup)
    elif preview_backup and not slots:
        _add_slot(preview_backup)

    return slots[:max_images]


def score_retro_candidate(cand: Dict[str, Any]) -> float:
    score = float(cand.get("score") or 0)
    comments = float(cand.get("num_comments") or 0)
    title = str(cand.get("title") or "").lower()
    body = str(cand.get("cleaned_text") or "")
    img_cnt = int(cand.get("image_count") or 0)

    eng_pts = min(score, 2500) * 0.6 + (comments * 4.5)
    img_pts = (220.0 + (img_cnt * 45.0)) if img_cnt > 0 else 0.0
    hooks = (
        "ps2", "playstation 2", "ps1", "psx", "opl", "fmcb", "opentuna", "memory card",
        "dualshock", "crt", "matrix", "modchip", "hdd", "usb", "collection",
        "anbernic", "rg35xx", "miyoo", "handheld", "retro", "retroid", "sbcgaming",
        "garlic", "onionos", "portmaster", "childhood", "nostalgia", "restored", "setup",
    )
    hook_pts = sum(55.0 for kw in hooks if kw in title)
    body_pts = 90.0 if len(body) >= 120 else 0.0
    return round(eng_pts + img_pts + hook_pts + body_pts, 1)


def normalize_raw_submission(p: Dict[str, Any], engine_name: str) -> Optional[Dict[str, Any]]:
    if not isinstance(p, dict):
        return None
    title = str(p.get("title") or "").strip()
    author = str(p.get("author") or "").strip()
    if not title or p.get("over_18") or p.get("stickied") or author in ("[deleted]", "AutoModerator"):
        return None

    low_t = title.lower()
    if any(re.search(pat, low_t) for pat in LOW_STORY_TITLE_PATTERNS):
        return None

    num_comments = int(p.get("num_comments") or 0)
    score = int(p.get("score") or 0)
    if num_comments < 3 and score < 15:
        return None

    img_slots = extract_reddit_image_candidates(p, max_images=OCR_MAX_IMAGES)
    if not img_slots:
        return None

    cleaned_body = clean_reddit_body(p.get("selftext") or "")
    sub = str(p.get("subreddit") or "ps2")
    permalink = str(p.get("permalink") or "")
    if permalink and not permalink.startswith("http"):
        permalink = f"https://www.reddit.com{permalink}"

    cand = {
        "post_id": str(p.get("id") or ""),
        "subreddit": sub,
        "title": title,
        "cleaned_text": cleaned_body,
        "image_slots": img_slots,
        "image_count": len(img_slots),
        "score": score,
        "num_comments": num_comments,
        "author": author or "reddit_user",
        "permalink": permalink,
        "source_engine": engine_name,
    }
    cand["curation_score"] = score_retro_candidate(cand)
    return cand


def harvest_reddit_retro_image_candidates() -> List[Dict[str, Any]]:
    """Menarik calon pos Reddit yang mempunyai gambar asal melalui 4 lapisan."""
    merged_by_id: Dict[str, Dict[str, Any]] = {}

    for sub in CORE_RETRO_SUBS:
        url = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub}&limit=18&sort=desc"
        code, body = _fetch_url_text(url, REDDIT_APP_HEADERS, timeout=16.0)
        if code == 200 and body:
            try:
                for it in json.loads(body).get("data", []):
                    norm = normalize_raw_submission(it, "E1_ARCTIC_SHIFT")
                    if norm:
                        merged_by_id[norm["post_id"]] = norm
            except Exception:
                pass
        time.sleep(0.28)

    for sub in ("ps2", "psx", "SBCGaming", "MiyooMini", "anbernic", "retrogaming"):
        url = f"https://api.pullpush.io/reddit/search/submission/?subreddit={sub}&size=18&sort=desc&sort_type=created_utc"
        code, body = _fetch_url_text(url, REDDIT_APP_HEADERS, timeout=16.0)
        if code == 200 and body:
            try:
                for it in json.loads(body).get("data", []):
                    norm = normalize_raw_submission(it, "E2_PULLPUSH_API")
                    if norm and norm["post_id"] not in merged_by_id:
                        merged_by_id[norm["post_id"]] = norm
            except Exception:
                pass
        time.sleep(0.28)

    if len(merged_by_id) < 12:
        multi = "+".join(CORE_RETRO_SUBS[:10])
        for tag, url in (
            ("E3_WWW_JSON", f"https://www.reddit.com/r/{multi}/hot.json?limit=30&raw_json=1"),
            ("E3_OLD_JSON", f"https://old.reddit.com/r/{multi}/hot.json?limit=30&raw_json=1"),
        ):
            code, body = _fetch_url_text(url, REDDIT_APP_HEADERS, timeout=12.0)
            added = 0
            if code == 200 and body:
                try:
                    for ch in json.loads(body).get("data", {}).get("children", []):
                        norm = normalize_raw_submission(ch.get("data", {}), tag)
                        if norm and norm["post_id"] not in merged_by_id:
                            merged_by_id[norm["post_id"]] = norm
                            added += 1
                except Exception:
                    pass
            if added > 0:
                break

    if len(merged_by_id) < 6:
        multi = "+".join(CORE_RETRO_SUBS[:8])
        rss_url = f"https://www.reddit.com/r/{multi}/hot.rss?limit=30"
        code_r, xml_b = _fetch_url_text(rss_url, REDDIT_APP_HEADERS, timeout=12.0)
        if code_r == 200 and xml_b:
            try:
                root = ET.fromstring(xml_b.encode("utf-8", errors="ignore"))
                ns = {"atom": "http://www.w3.org/2005/Atom"}
                for idx, entry in enumerate(root.findall("atom:entry", ns)):
                    t_el = entry.find("atom:title", ns)
                    l_el = entry.find("atom:link", ns)
                    c_el = entry.find("atom:content", ns)
                    id_el = entry.find("atom:id", ns)
                    cat_el = entry.find("atom:category", ns)
                    title = t_el.text.strip() if t_el is not None and t_el.text else ""
                    if not title:
                        continue
                    raw_html = c_el.text if c_el is not None and c_el.text else ""
                    img_urls = re.findall(r'href="(https?://i\.redd\.it/[^"]+)"', raw_html, re.I)
                    slots = [{"urls": [html.unescape(u).replace("&amp;", "&")]} for u in dict.fromkeys(img_urls)][:4]
                    if not slots:
                        continue
                    pid = id_el.text.split("_")[-1] if id_el is not None and id_el.text else f"rss_{idx}"
                    if pid not in merged_by_id:
                        cand = {
                            "post_id": pid,
                            "subreddit": cat_el.attrib.get("term", "ps2") if cat_el is not None else "ps2",
                            "title": title,
                            "cleaned_text": clean_reddit_body(raw_html),
                            "image_slots": slots,
                            "image_count": len(slots),
                            "score": max(200 - idx * 8, 25),
                            "num_comments": 10,
                            "author": "reddit_user",
                            "permalink": l_el.attrib.get("href", "") if l_el is not None else "",
                            "source_engine": "E4_MULTI_RSS",
                        }
                        cand["curation_score"] = score_retro_candidate(cand)
                        merged_by_id[pid] = cand
            except Exception:
                pass

    return list(merged_by_id.values())


def fetch_top_reddit_comments(subreddit: str, post_id: str, max_comments: int = 4) -> List[str]:
    if not post_id or post_id.startswith("rss_"):
        return []
    as_url = f"https://arctic-shift.photon-reddit.com/api/comments/search?link_id=t3_{post_id}&limit=10"
    code_as, body_as = _fetch_url_text(as_url, REDDIT_APP_HEADERS, timeout=14.0)
    if code_as == 200 and body_as:
        try:
            items = json.loads(body_as).get("data", [])
            out_as: List[str] = []
            for cd in items:
                if str(cd.get("author") or "") in ("[deleted]", "AutoModerator"):
                    continue
                txt = clean_reddit_body(cd.get("body") or "", max_chars=220)
                if len(txt) >= 18:
                    out_as.append(f"[{int(cd.get('score') or 0)} upvotes] {txt}")
                if len(out_as) >= max_comments:
                    break
            if out_as:
                return out_as
        except Exception:
            pass
    return []


def _download_single_image_resilient(candidate_urls: List[str]) -> Optional[bytes]:
    for raw_u in candidate_urls:
        clean_u = html.unescape(raw_u).strip().replace("&amp;", "&")
        if not clean_u.startswith(("http://", "https://")):
            continue
        try:
            with httpx.Client(headers=IMAGE_FETCH_HEADERS, follow_redirects=True, timeout=18.0) as client:
                r = client.get(clean_u)
                if r.status_code == 200 and len(r.content) > 2048:
                    return r.content
        except Exception:
            pass
        try:
            h2 = dict(IMAGE_FETCH_HEADERS)
            h2["Referer"] = "https://www.reddit.com/"
            r2 = requests.get(clean_u, headers=h2, timeout=18.0, allow_redirects=True)
            if r2.status_code == 200 and len(r2.content) > 2048:
                return r2.content
        except Exception:
            pass
        try:
            proxy_u = f"https://wsrv.nl/?url={quote(clean_u, safe='')}&w=1280&output=jpg"
            with httpx.Client(headers=IMAGE_FETCH_HEADERS, follow_redirects=True, timeout=22.0) as client:
                r3 = client.get(proxy_u)
                if r3.status_code == 200 and len(r3.content) > 2048:
                    return r3.content
        except Exception:
            pass
    return None


def _prepare_clean_jpeg_item(im_raw: Image.Image, out_file: Path) -> Optional[Dict[str, Any]]:
    try:
        im = im_raw.convert("RGB")
        if max(im.size) > 1280:
            im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        for q in (88, 80, 72, 62):
            im.save(out_file, format="JPEG", quality=q, optimize=True)
            if out_file.stat().st_size <= UPLOAD_MAX_IMAGE_BYTES:
                break
        if out_file.exists() and out_file.stat().st_size <= UPLOAD_MAX_IMAGE_BYTES:
            return {
                "path": out_file,
                "width": int(im.size[0]),
                "height": int(im.size[1]),
            }
        out_file.unlink(missing_ok=True)
    except Exception:
        out_file.unlink(missing_ok=True)
    return None


def download_reddit_images_local(
    image_slots: List[Dict[str, Any]],
    post_id: str,
    max_images: int = 4,
) -> List[Dict[str, Any]]:
    saved_items: List[Dict[str, Any]] = []
    for idx, slot in enumerate(image_slots[:max_images], 1):
        img_bytes = _download_single_image_resilient(slot.get("urls") or [])
        if not img_bytes:
            continue
        try:
            with Image.open(BytesIO(img_bytes)) as im_raw:
                out_file = WORK_MEDIA_DIR / f"t13_reddit_{post_id}_{idx:02d}.jpg"
                item = _prepare_clean_jpeg_item(im_raw, out_file)
                if item:
                    saved_items.append(item)
        except Exception:
            continue
    return saved_items


def load_shared_x13_image_post(now_epoch: int) -> Optional[Dict[str, Any]]:
    """
    Membaca gambar & pos Reddit terkini daripada X13 (`temp/x13_last_reddit_post.json`)
    supaya T13 boleh menggunakan gambar yang sama dengan X13 dalam larian yang sama.
    """
    if not X13_LAST_OUTPUT_JSON.exists():
        return None
    try:
        x13_data = json.loads(X13_LAST_OUTPUT_JSON.read_text(encoding="utf-8"))
        x13_ep = int(x13_data.get("posted_epoch") or 0)
        if x13_ep > 0 and (now_epoch - x13_ep) > 3 * 3600:
            return None

        pid = str(x13_data.get("reddit_post_id") or "").strip()
        sub = str(x13_data.get("subreddit") or "ps2").strip()
        title = str(x13_data.get("reddit_title") or "").strip()
        if not pid or not title:
            return None

        local_items: List[Dict[str, Any]] = []
        raw_local_paths = [Path(str(p)) for p in (x13_data.get("local_image_paths") or [])]
        for idx, lp in enumerate(raw_local_paths[:OCR_MAX_IMAGES], 1):
            if lp.exists():
                with Image.open(lp) as im_raw:
                    out_file = WORK_MEDIA_DIR / f"t13_shared_x13_{pid}_{idx:02d}.jpg"
                    prep = _prepare_clean_jpeg_item(im_raw, out_file)
                    if prep:
                        local_items.append(prep)

        slots = x13_data.get("image_slots") or []
        if not local_items and slots:
            local_items = download_reddit_images_local(slots, post_id=pid, max_images=OCR_MAX_IMAGES)

        if not local_items:
            return None

        return {
            "candidate": {
                "post_id": pid,
                "subreddit": sub,
                "title": title,
                "cleaned_text": str(x13_data.get("cleaned_text") or ""),
                "image_slots": slots,
                "image_count": len(local_items),
                "permalink": str(x13_data.get("reddit_permalink") or ""),
                "source_engine": "SHARED_FROM_X13",
            },
            "image_items": local_items,
            "x13_ocr_summary": str(x13_data.get("ocr_summary") or ""),
        }
    except Exception:
        return None


def _reset_ai_contexts() -> None:
    """Menetapkan semula memori konteks LLM/VLM (reset) sebelum setiap panggilan stateless."""
    for holder in (vision_analyzer, llm_engine):
        for attr in ("llm", "model", "vlm"):
            inst = getattr(holder, attr, None)
            if inst is not None and hasattr(inst, "reset"):
                try:
                    inst.reset()
                except Exception:
                    pass


def _run_fast_vision_ocr_384(
    image_paths: List[Path],
    context_hint: str,
) -> Tuple[bool, List[Dict[str, Any]]]:
    """
    Pemprosesan Berasingan 1 Gambar = 1 Panggilan VLM (384px < 24KB):
    Jika ada 4 gambar, VLM dipanggil 4 kali secara berasingan dengan reset().
    """
    ocr_temp_paths: List[Path] = []
    for idx, src_p in enumerate(image_paths[:OCR_MAX_IMAGES], 1):
        if not src_p.exists():
            continue
        try:
            with Image.open(src_p) as im_raw:
                im = im_raw.convert("RGB")
                if max(im.size) > OCR_MAX_DIM:
                    im.thumbnail((OCR_MAX_DIM, OCR_MAX_DIM), Image.Resampling.LANCZOS)
                out_ocr = WORK_MEDIA_DIR / f"t13_ocr384_{idx:02d}_{src_p.name}"
                for q in (72, 62, 52):
                    im.save(out_ocr, format="JPEG", quality=q, optimize=True)
                    if out_ocr.stat().st_size <= 24 * 1024:
                        break
                ocr_temp_paths.append(out_ocr)
        except Exception:
            continue

    if not ocr_temp_paths:
        return False, []

    collected_items: List[Dict[str, Any]] = []
    try:
        sig = inspect.signature(vision_analyzer.analyze_images)
        base_kwargs: Dict[str, Any] = {
            "context_hint": context_hint,
            "auto_unload": False,
            "skip_failed": True,
        }
        for dim_param in ("max_dim", "image_max_dim", "max_size", "resize_max"):
            if dim_param in sig.parameters:
                base_kwargs[dim_param] = OCR_MAX_DIM
                break

        # 1 gambar per proses/panggilan VLM (4 gambar = 4 panggilan terasing + reset)
        for single_ocr_path in ocr_temp_paths:
            _reset_ai_contexts()
            ok_one, items_one, _ = vision_analyzer.analyze_images([single_ocr_path], **base_kwargs)
            if ok_one and items_one:
                collected_items.extend(items_one)

        return len(collected_items) > 0, collected_items
    finally:
        for tmp_p in ocr_temp_paths:
            tmp_p.unlink(missing_ok=True)


# ==============================================================================
# 4. PENJANAAN TEKS 440–490 AKSARA (QWEN 3.5 4B STATELESS + PENAPIS T03)
# ==============================================================================
def _is_meta_refusal_or_chatter(text: str) -> bool:
    low = text.strip().lower()
    return any(m in low for m in META_REFUSAL_MARKERS)


def _clean_narrative_with_t03(raw_text: str, self_ref: str = "min") -> str:
    """Membersihkan output mentah LLM menggunakan modul T03 tanpa emoji atau hashtag."""
    txt = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
    txt = t03.scrub_indonesian_to_bm(
        txt,
        replace_first_person=True,
        strip_emojis=True,
        strip_hashtags=True,
        self_ref=self_ref,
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


def _assemble_strict_440_to_490(
    header_line: str,
    narrative_body: str,
    footer_block: str,
    padding_pool: List[str],
    micro_closers: List[str],
    format_kwargs: Dict[str, str],
    used_sentences: Set[str],
) -> str:
    """
    Menyusun komponen pos/balasan supaya jumlah aksara akhir WAJIB berada di antara
    440 hingga 490 aksara (di bawah had mutlak 500 aksara Threads) pada noktah lengkap.
    """
    overhead = len(header_line) + len(footer_block)
    max_body = THREADS_MAX_CHARS - overhead
    min_body = max(80, THREADS_MIN_CHARS - overhead)

    body = _trim_complete_sentences(narrative_body, max_len=max_body)

    pads = list(padding_pool)
    random.shuffle(pads)
    for pad_tpl in pads:
        if len(body) >= min_body:
            break
        pad_sent = pad_tpl.format(**format_kwargs).strip()
        if pad_sent in used_sentences:
            continue
        candidate_body = f"{body} {pad_sent}".strip()
        if len(candidate_body) <= max_body:
            body = candidate_body
            used_sentences.add(pad_sent)

    closers = list(micro_closers)
    random.shuffle(closers)
    for mc_tpl in closers:
        if len(body) >= min_body:
            break
        mc_sent = mc_tpl.format(**format_kwargs).strip()
        if mc_sent in used_sentences:
            continue
        cand_b = f"{body} {mc_sent}".strip()
        if len(cand_b) <= max_body:
            body = cand_b
            used_sentences.add(mc_sent)

    assembled = f"{header_line}{body}{footer_block}"
    if len(assembled) > THREADS_MAX_CHARS:
        allowed_b = THREADS_MAX_CHARS - overhead
        body = _trim_complete_sentences(body, max_len=allowed_b)
        assembled = f"{header_line}{body}{footer_block}"

    return assembled


def check_t13_semantic_cooldown(
    candidate_story: str,
    routing_topic: str,
    recent_posts: List[Dict[str, Any]],
    now_epoch: int,
) -> Tuple[bool, str, int]:
    cand_norm = re.sub(r"\s+", " ", candidate_story.strip().lower())
    cand_hash = hashlib.sha256(cand_norm.encode("utf-8")).hexdigest()
    cand_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", cand_norm))

    for prev in recent_posts:
        prev_story = re.sub(r"\s+", " ", str(prev.get("story_bm", "")).strip().lower())
        if not prev_story:
            continue
        prev_hash = str(prev.get("story_hash") or hashlib.sha256(prev_story.encode("utf-8")).hexdigest())
        prev_epoch = int(prev.get("posted_epoch", 0))
        age_days = max(0.0, (now_epoch - prev_epoch) / 86400.0) if prev_epoch > 0 else 0.0

        if cand_hash == prev_hash and age_days < EXACT_COOLDOWN_DAYS:
            return False, f"Ditolak: Ayat 100% sama pernah dipost T13 {age_days:.1f} hari lalu.", 0

        prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
        if cand_tokens and prev_tokens:
            jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
            if jaccard >= SIMILAR_MATCH_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                return False, f"Ditolak: Pertindihan kata {jaccard*100:.0f}% dalam {age_days:.1f} hari.", 0

    try:
        is_dup, dup_match, vec_shard = threads_reddit_vector.check_semantic_duplicate(
            game_title=f"threads_reddit:{routing_topic[:60]}",
            candidate_story=candidate_story,
            similarity_threshold=SIMILAR_MATCH_THRESHOLD,
            exact_threshold=EXACT_MATCH_THRESHOLD,
            exact_cooldown_days=EXACT_COOLDOWN_DAYS,
            similar_cooldown_days=SIMILAR_COOLDOWN_DAYS,
            now_epoch=now_epoch,
        )
        if is_dup and isinstance(dup_match, dict):
            reason = dup_match.get("block_reason") or "Persamaan tinggi dalam tempoh sekatan."
            return False, f"Ditolak Vector T13 (#{vec_shard}): {reason}", vec_shard
        return True, f"Lulus Semantik Vector T13 (Shard #{vec_shard})", vec_shard
    except Exception as exc:
        return True, f"Lulus (Amaran Vector: {exc})", 0


def format_shopee_short_label(product: Dict[str, Any]) -> str:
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


def build_threads_reply_440_to_490(
    subreddit: str,
    topic_text: str,
    recent_posts: List[Dict[str, Any]],
    coordinator: ThreadsRedditCoordinator,
    used_sentences: Set[str],
    forced_mode: str = "auto",
) -> Dict[str, Any]:
    """Membina Balasan #1 Threads tepat pada julat 440–490 aksara (70% Shopee / 30% Interaksi)."""
    is_relevant = coordinator.is_topic_relevant_to_products(subreddit, topic_text)
    if forced_mode == "promo":
        use_promo = True
    elif forced_mode == "interaction":
        use_promo = False
    else:
        use_promo = is_relevant and (random.random() < PROMO_REPLY_RATIO)

    product: Optional[Dict[str, Any]] = None
    if use_promo:
        product = coordinator.pick_rotating_shopee_product_readonly(topic_text, recent_posts)
        if product is None:
            use_promo = False

    if use_promo and product is not None:
        short_prod = format_shopee_short_label(product)
        shopee_url = str(product["shopee_url"]).strip()
        head_tpl = random.choice(SHOPEE_REPLY_HEADS)
        head_text = head_tpl.format(short_product=short_prod)
        footer_link = f"\n\n👉 Semak butiran & stok di Shopee:\n{shopee_url}"

        reply_final = _assemble_strict_440_to_490(
            header_line="",
            narrative_body=head_text,
            footer_block=footer_link,
            padding_pool=SHOPEE_REPLY_PADDING_SENTENCES,
            micro_closers=RETRO_MICRO_CLOSERS,
            format_kwargs={"subreddit": subreddit},
            used_sentences=used_sentences,
        )
        return {
            "reply_mode": "PROMO_PRODUCT_LINK",
            "reply_text": reply_final,
            "product": product,
            "shopee_url": shopee_url,
        }

    base_inter = random.choice(INTERACTION_REPLY_BLOCKS)
    reply_inter_final = _assemble_strict_440_to_490(
        header_line="",
        narrative_body=base_inter,
        footer_block="",
        padding_pool=INTERACTION_PADDING_SENTENCES,
        micro_closers=RETRO_MICRO_CLOSERS,
        format_kwargs={"subreddit": subreddit},
        used_sentences=used_sentences,
    )
    return {
        "reply_mode": "INTERACTION_NO_LINK",
        "reply_text": reply_inter_final,
        "product": None,
        "shopee_url": "",
    }


def _invoke_stateless_single_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = STORY_MAX_TOKENS,
) -> Dict[str, Any]:
    """Menjalankan 1 panggilan inferens teks secara terasing (stateless) dalam mod THINKING dengan llm.reset()."""
    t0 = time.perf_counter()
    temp = float(mood["temperature"])
    top_p = float(mood["top_p"])
    top_k = int(mood["top_k"])
    rep_pen = float(mood["repeat_penalty"])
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
        sys_msg = f"{system_prompt.strip()}\n/no_think"
        usr_msg = f"{user_prompt.strip()}\n/no_think"

    raw_llm = llm_engine.ensure_loaded() if hasattr(llm_engine, "ensure_loaded") else (
        getattr(llm_engine, "llm", None) or getattr(llm_engine, "model", None)
    )

    if raw_llm is not None and hasattr(raw_llm, "create_chat_completion"):
        if hasattr(raw_llm, "reset"):
            raw_llm.reset()
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": usr_msg},
            ],
            "temperature": temp,
            "top_p": top_p,
            "top_k": top_k,
            "repeat_penalty": rep_pen,
            "presence_penalty": 0.02,
            "frequency_penalty": 0.02,
            "max_tokens": max_tokens,
        }
        try:
            resp: Any = raw_llm.create_chat_completion(
                **call_kwargs,
                chat_template_kwargs={"enable_thinking": use_thinking},
            )
        except TypeError:
            resp = raw_llm.create_chat_completion(**call_kwargs)

        raw_text = str(resp["choices"][0]["message"]["content"] or "")
        usage = resp.get("usage") or {}
        comp_tokens = int(usage.get("completion_tokens") or max(1, len(raw_text) // 4))
        elapsed = round(time.perf_counter() - t0, 2)
        return {
            "raw_text": raw_text,
            "elapsed_sec": elapsed,
            "tok_per_sec": round(comp_tokens / max(0.01, elapsed), 1),
        }

    return llm_engine.generate_chat(
        system_prompt=sys_msg,
        user_prompt=usr_msg,
        temperature=temp,
        max_tokens=max_tokens,
        top_p=top_p,
        top_k=top_k,
        repeat_penalty=rep_pen,
        presence_penalty=0.02,
        frequency_penalty=0.02,
        enforce_natural_bm=False,
    )


def generate_threads_reddit_post_440_to_490(
    reddit_post: Dict[str, Any],
    top_comments: List[str],
    vision_summary: str,
    chosen_mood: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
    game_fact: str,
    cal_ctx: Dict[str, Any],
    used_sentences: Set[str],
) -> Dict[str, Any]:
    """
    Menjana Pos Utama Threads (440–490 aksara) dalam Bahasa Melayu Malaysia
    menggunakan panggilan stateless 1-tugasan 1-panggilan (`llm.reset()`).
    """
    self_ref = random.choice(["admin", "min"])
    em1, em2 = random.choice(POST1_EMOJI_BANNERS)
    header_line = random.choice(POST1_HEADER_TEMPLATES).format(
        em1=em1,
        em2=em2,
        subreddit=reddit_post["subreddit"],
    ) + "\n\n"
    footer_block = random.choice(POST1_FOOTER_TEMPLATES)

    target_body_min = max(250, THREADS_MIN_CHARS - len(header_line) - len(footer_block))
    target_body_max = max(target_body_min + 25, THREADS_MAX_CHARS - len(header_line) - len(footer_block))

    comments_block = (
        "\n".join(f"- {c}" for c in top_comments[:3])
        if top_comments
        else "- Peminat konsol retro berkongsi kenangan era 2000-an."
    )
    fact_line = f"\n- Fakta Katalog: {game_fact}" if game_fact else ""

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai PlayStation 2 di Malaysia yang mengendalikan akaun Threads "
        "'PS2 Retro Nostalgia' (@ps2retro.my). Tulis dengan bahasa Melayu Malaysia yang santai, "
        "semula jadi, dan mudah difahami macam borak dengan kawan lama.\n\n"
        f"GAYA ({chosen_mood['label']}): {chosen_mood['instruction']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"1. Tulis 2 hingga 3 ayat lengkap sepanjang {target_body_min} hingga {target_body_max} aksara "
        "berpandukan butiran gambar OCR dan tajuk sumber.\n"
        f"2. Guna panggilan '{self_ref}' untuk diri sendiri dan 'korang' atau 'geng' untuk pembaca. "
        "Jangan mulakan ayat dengan 'Geng,' atau 'Halo'.\n"
        "3. Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa pautan URL, dan tanpa sapaan waktu.\n"
        "4. Pastikan setiap ayat ditutup kemas dengan tanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"SUMBER KOMUNITI (r/{reddit_post['subreddit']}):\n"
        f"- Tajuk Sumber: {reddit_post['title']}\n"
        f"- Dapatan Vision & OCR Gambar:\n{vision_summary}\n"
        f"- Komen Komuniti:\n{comments_block}{fact_line}\n\n"
        f"Tulis cerita & ulasan lengkap Bahasa Melayu Malaysia ({target_body_min}-{target_body_max} aksara):"
    )

    chosen_body = ""
    vec_shard = 0
    last_metrics: Dict[str, Any] = {}

    for attempt in range(1, 6):
        inf = _invoke_stateless_single_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=chosen_mood,
            max_tokens=STORY_MAX_TOKENS,
        )
        raw_out = str(inf.get("raw_text") or "")
        if _is_meta_refusal_or_chatter(raw_out):
            last_metrics = {"attempt": attempt, "status": "Ditolak anti-bantahan AI"}
            continue

        cleaned = _clean_narrative_with_t03(raw_out, self_ref=self_ref)
        ok_bm, bm_reason = t03.validate_clean_bm_text(cleaned)
        if not ok_bm or len(cleaned) < 160:
            last_metrics = {"attempt": attempt, "status": f"Tapisan BM: {bm_reason}"}
            continue

        ok_sem, sem_msg, v_shard = check_t13_semantic_cooldown(
            candidate_story=cleaned,
            routing_topic=reddit_post["title"],
            recent_posts=recent_posts,
            now_epoch=cal_ctx["now_epoch"],
        )
        last_metrics = {
            "attempt": attempt,
            "elapsed_sec": inf.get("elapsed_sec", 0.0),
            "tok_per_sec": inf.get("tok_per_sec", 0.0),
            "status": sem_msg,
        }
        if not ok_sem:
            continue

        chosen_body = cleaned
        vec_shard = v_shard
        if len(cleaned) >= max(210, target_body_min - 40):
            break

    if not chosen_body:
        chosen_body = (
            f"Perkongsian menarik daripada komuniti r/{reddit_post['subreddit']} ini memaparkan koleksi serta "
            f"perkakasan konsol retro yang masih dijaga rapi oleh peminat permainan klasik. Bagi {self_ref} "
            f"dan geng era 2000-an di Malaysia, melihat semula setup dan khazanah permainan sebegini "
            f"sentiasa mengembalikan kenangan manis zaman lepak bermain bersama rakan-rakan."
        )

    post_caption = _assemble_strict_440_to_490(
        header_line=header_line,
        narrative_body=chosen_body,
        footer_block=footer_block,
        padding_pool=RETRO_NARRATIVE_PADDING_POOL,
        micro_closers=RETRO_MICRO_CLOSERS,
        format_kwargs={"subreddit": reddit_post["subreddit"]},
        used_sentences=used_sentences,
    )
    story_hash = hashlib.sha256(post_caption.lower().encode("utf-8")).hexdigest()

    return {
        "persona_ref": self_ref,
        "story_bm": chosen_body,
        "post_caption": post_caption,
        "post_chars": len(post_caption),
        "story_hash": story_hash,
        "vector_shard": vec_shard,
        "metrics": last_metrics,
    }


# ==============================================================================
# 5. MUAT NAIK SEMENTARA & AUTO-PADAM BACKBLAZE B2 (X03) + PENERBIT THREADS v1.0
# ==============================================================================
def _get_b2_client() -> Any:
    for attr in ("b2_proxy", "b2_proxy_client", "b2_client", "client"):
        inst = getattr(x03, attr, None)
        if inst is not None:
            return inst
    cls = getattr(x03, "B2ProxyStorageClient", None) or getattr(x03, "B2ProxyClient", None)
    if cls is not None:
        return cls()
    raise RuntimeError("Klien Backblaze B2 (b2_proxy) tidak ditemui dalam X03_b2_proxy_client.py")


def upload_temp_images_to_b2(
    local_items: List[Dict[str, Any]],
    post_id: str,
    now_epoch: int,
) -> List[Dict[str, Any]]:
    """Memuat naik gambar sementara ke B2 melalui X03 (b2_proxy) untuk mendapatkan URL awam Threads."""
    client = _get_b2_client()
    uploaded: List[Dict[str, Any]] = []

    for idx, item in enumerate(local_items[:OCR_MAX_IMAGES], 1):
        lp: Path = item["path"]
        if not lp.exists():
            continue
        remote_key = f"temp/t13_threads_reddit/{now_epoch}_{post_id}_{idx:02d}.jpg"
        raw_bytes = lp.read_bytes()

        ok_up, info_up, msg_up = client.upload_bytes(
            data=raw_bytes,
            remote_path=remote_key,
            content_type="image/jpeg",
            register_in_ledger=False,
        )
        if not ok_up or not isinstance(info_up, dict):
            raise RuntimeError(f"Gagal muat naik gambar sementara {lp.name} ke B2: {msg_up}")

        pub_url = str(info_up.get("proxy_url") or "").strip()
        bucket_name = str(info_up.get("bucket_name") or "").strip()
        file_path = str(info_up.get("file_path") or remote_key).strip()
        b_idx = info_up.get("bucket_index")

        if not pub_url.startswith("http") or not bucket_name:
            raise RuntimeError(f"Respons proksi B2 tidak lengkap bagi {lp.name}: {info_up}")

        uploaded.append({
            "public_url": pub_url,
            "bucket_name": bucket_name,
            "file_path": file_path,
            "bucket_index": b_idx,
            "local_path": lp,
        })

    return uploaded


def cleanup_temp_b2_images(uploaded_records: List[Dict[str, Any]]) -> None:
    """Memadam semula fail gambar sementara dari Backblaze B2 selepas Threads selesai terbit."""
    if not uploaded_records:
        return
    try:
        client = _get_b2_client()
    except Exception:
        return

    for rec in uploaded_records:
        try:
            b_name = str(rec.get("bucket_name") or "").strip()
            f_path = str(rec.get("file_path") or "").strip()
            b_idx = rec.get("bucket_index")
            if b_name and f_path:
                ok_del, del_msg = client.delete_file(
                    bucket_name=b_name,
                    remote_path=f_path,
                    acc_index=int(b_idx) if b_idx is not None else None,
                )
                if not ok_del:
                    console.print(f"[yellow]⚠️ Amaran padam B2 ({f_path}): {del_msg}[/yellow]")
        except Exception as del_exc:
            console.print(f"[yellow]⚠️ Amaran padam fail sementara B2 ({rec.get('file_path')}): {del_exc}[/yellow]")


class ThreadsRedditPublisher:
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

    def wait_container_finished(self, container_id: str, max_wait_sec: int = 60) -> None:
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

    def publish_image_or_carousel_post(
        self,
        image_urls: List[str],
        caption_text: str,
        topic_tag: str,
        alt_base: str,
    ) -> str:
        if len(caption_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Teks Pos Utama melebihi 500 aksara ({len(caption_text)}).")
        if not image_urls:
            raise ValueError("Tiada URL gambar untuk diterbitkan ke Threads.")

        clean_alt = re.sub(r"\s+", " ", alt_base).strip()[:160] or "Perkongsian komuniti retro PlayStation 2"

        if len(image_urls) >= 2:
            try:
                child_ids: List[str] = []
                for idx, u in enumerate(image_urls[:4], 1):
                    c = self._post_form(
                        f"{self.user_id}/threads",
                        {
                            "media_type": "IMAGE",
                            "image_url": u,
                            "is_carousel_item": "true",
                            "alt_text": f"{clean_alt} (Gambar {idx})",
                        },
                    )
                    cid = str(c["id"])
                    self.wait_container_finished(cid, max_wait_sec=45)
                    child_ids.append(cid)

                parent = self._post_form(
                    f"{self.user_id}/threads",
                    {
                        "media_type": "CAROUSEL",
                        "children": ",".join(child_ids),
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
                console.print(f"[yellow]⚠️ Fallback Carousel ke 1 Gambar pertama ({car_exc})...[/yellow]")

        single = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "IMAGE",
                "image_url": image_urls[0],
                "text": caption_text,
                "topic_tag": topic_tag,
                "alt_text": clean_alt,
            },
        )
        single_id = str(single["id"])
        self.wait_container_finished(single_id, max_wait_sec=45)
        time.sleep(2.0)
        pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": single_id})
        return str(pub["id"])

    def publish_text_reply(self, reply_text: str, reply_to_id: str) -> str:
        if len(reply_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Teks Balasan #1 melebihi 500 aksara ({len(reply_text)}).")

        cont = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "TEXT",
                "text": reply_text,
                "reply_to_id": reply_to_id,
            },
        )
        txt_id = str(cont["id"])
        time.sleep(2.5)
        pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": txt_id})
        return str(pub["id"])


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`T13`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="T13: Threads Reddit Retro + Vision OCR 384px Poster (440-490 Aksara)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa menerbitkan ke Threads atau muat naik B2.")
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood (M1_FAKTA_TEKNIKAL, M2_ULASAN_KOLEKTOR, M3_SEMBANG_KOMUNITI, M4_NOSTALGIA_EKSPRESIF).",
    )
    parser.add_argument(
        "--reply-mode",
        type=str,
        default="auto",
        choices=("auto", "promo", "interaction"),
        help="Mod balasan pertama: auto (70%% promo / 30%% interaksi), promo, atau interaction.",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = threads_reddit_redis.acquire_lock("t13_threads_reddit_post", ttl_seconds=480)
        if not lock_token:
            console.print("[bold yellow]⚠️ Proses T13 lain sedang berjalan. Menghentikan larian ini.[/bold yellow]")
            return 0

    uploaded_b2_records: List[Dict[str, Any]] = []
    local_image_items: List[Dict[str, Any]] = []

    try:
        cal_ctx = get_myt_calendar_context()
        coordinator = ThreadsRedditCoordinator()
        recent_posts = coordinator.get_recent_t13_posts(limit=12)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS REDDIT RETRO + VISION OCR (T13)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: @ps2retro.my | "
                f"OCR: {OCR_MAX_DIM}px (1 Gambar = 1 Panggilan VLM) | Sasaran: {THREADS_MIN_CHARS}-{THREADS_MAX_CHARS} aksara[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih 1 daripada 4 Mood Penalaan Stabil (0.30 - 0.52)
        last_mood = recent_posts[0].get("mood_id", "") if recent_posts else ""
        if args.mood:
            chosen_mood = next(
                (m for m in STABILIZED_4_MOODS if m["mood_id"].lower() == args.mood.strip().lower()),
                random.choice(STABILIZED_4_MOODS),
            )
        else:
            avail_moods = [m for m in STABILIZED_4_MOODS if m["mood_id"] != last_mood] or STABILIZED_4_MOODS
            chosen_mood = random.choice(avail_moods)

        chosen_topic_tag = random.choice(TOPIC_TAGS_POOL)

        # 2. Cuba guna sumber & gambar Reddit kongsi daripada X13 dahulu (jika belum dipost T13 dalam 60 hari)
        chosen_post: Optional[Dict[str, Any]] = None
        image_sha256_list: List[str] = []
        image_source_type = "REDDIT_ORIGINAL"
        vision_summary = ""

        shared_x13 = load_shared_x13_image_post(cal_ctx["now_epoch"])
        if shared_x13 is not None:
            s_cand = shared_x13["candidate"]
            s_items = shared_x13["image_items"]
            s_paths = [it["path"] for it in s_items]
            is_used_t13, _ = coordinator.is_reddit_post_used_in_t13(
                reddit_post_id=s_cand["post_id"],
                reddit_title=s_cand["title"],
                now_epoch=cal_ctx["now_epoch"],
            )
            dup_img_t13, s_hashes, _ = coordinator.are_images_used_in_t13(
                s_paths,
                now_epoch=cal_ctx["now_epoch"],
            )
            if not is_used_t13 and not dup_img_t13:
                chosen_post = s_cand
                local_image_items = s_items
                image_sha256_list = s_hashes
                image_source_type = "REDDIT_SHARED_X13"
                vision_summary = shared_x13.get("x13_ocr_summary", "")

                if not vision_summary.strip():
                    try:
                        with console.status(
                            f"[bold cyan]Menganalisis {len(s_paths)} gambar kongsi X13 "
                            f"(1 Gambar = 1 Panggilan VLM {OCR_MAX_DIM}px + reset)...[/bold cyan]"
                        ):
                            ok_v, items_v = _run_fast_vision_ocr_384(s_paths, context_hint=s_cand["title"])
                        if ok_v and items_v:
                            ocr_notes = [
                                f"- Visual {i}: {str(v.get('retro_nostalgia_angle', '')).strip()} "
                                f"(Objek: {', '.join(v.get('detected_objects', [])) or 'konsol retro'} | "
                                f"OCR: {str(v.get('ocr_text', 'None')).strip()})"
                                for i, v in enumerate(items_v, 1)
                            ]
                            vision_summary = "\n".join(ocr_notes)
                        else:
                            chosen_post = None
                    finally:
                        vision_analyzer.unload()
            else:
                for p_del in s_paths:
                    p_del.unlink(missing_ok=True)

        # 3. Jika sumber kongsi X13 tiada atau sudah pernah dipost di T13, tarik pos bergambar asli Reddit
        if chosen_post is None:
            with console.status("[bold cyan]Menarik calon pos bergambar asli dari subreddit retro...[/bold cyan]"):
                all_img_cands = harvest_reddit_retro_image_candidates()

            if not all_img_cands:
                raise RuntimeError("Tiada pos bergambar asli berjaya ditarik daripada sumber Reddit retro.")

            fresh_img_cands: List[Dict[str, Any]] = []
            for c in all_img_cands:
                is_used, _ = coordinator.is_reddit_post_used_in_t13(
                    reddit_post_id=c["post_id"],
                    reddit_title=c["title"],
                    now_epoch=cal_ctx["now_epoch"],
                )
                if not is_used:
                    fresh_img_cands.append(c)

            if not fresh_img_cands:
                raise RuntimeError("Semua calon pos bergambar Reddit sudah digunakan T13 dalam tempoh 60 hari.")

            fresh_img_cands.sort(key=lambda x: (x["curation_score"], x["num_comments"]), reverse=True)
            sub_pool = fresh_img_cands[: min(25, len(fresh_img_cands))]
            if len(sub_pool) > 1:
                head = sub_pool[: min(5, len(sub_pool))]
                random.shuffle(head)
                sub_pool = head + sub_pool[min(5, len(sub_pool)) :]

            try:
                for cand in sub_pool:
                    cand_items = download_reddit_images_local(
                        cand["image_slots"],
                        post_id=cand["post_id"],
                        max_images=OCR_MAX_IMAGES,
                    )
                    if not cand_items:
                        continue

                    cand_paths = [it["path"] for it in cand_items]
                    dup_img, img_hashes, dup_reason = coordinator.are_images_used_in_t13(
                        cand_paths,
                        now_epoch=cal_ctx["now_epoch"],
                    )
                    if dup_img:
                        console.print(f"[yellow]⏭️ Langkau r/{cand['subreddit']} ({cand['post_id']}): {dup_reason}[/yellow]")
                        for p_del in cand_paths:
                            p_del.unlink(missing_ok=True)
                        continue

                    with console.status(
                        f"[bold cyan]Menganalisis {len(cand_paths)} gambar r/{cand['subreddit']} "
                        f"(1 Gambar = 1 Panggilan VLM {OCR_MAX_DIM}px + reset)...[/bold cyan]"
                    ):
                        ok_v, items_v = _run_fast_vision_ocr_384(cand_paths, context_hint=cand["title"])

                    if not ok_v or not items_v:
                        console.print(f"[yellow]⏭️ Langkau r/{cand['subreddit']} ({cand['post_id']}): Vision/OCR tidak sah.[/yellow]")
                        for p_del in cand_paths:
                            p_del.unlink(missing_ok=True)
                        continue

                    ocr_notes = [
                        f"- Visual {i}: {str(v.get('retro_nostalgia_angle', '')).strip()} "
                        f"(Objek: {', '.join(v.get('detected_objects', [])) or 'konsol retro'} | "
                        f"OCR: {str(v.get('ocr_text', 'None')).strip()})"
                        for i, v in enumerate(items_v, 1)
                    ]
                    chosen_post = cand
                    local_image_items = cand_items
                    image_sha256_list = img_hashes
                    image_source_type = "REDDIT_ORIGINAL"
                    vision_summary = "\n".join(ocr_notes)
                    break
            finally:
                vision_analyzer.unload()

        if chosen_post is None or not local_image_items or not vision_summary.strip():
            raise RuntimeError("Tiada calon pos bergambar asli dengan Vision/OCR sah ditemui untuk T13 pada sesi ini.")

        top_comments = fetch_top_reddit_comments(chosen_post["subreddit"], chosen_post["post_id"], max_comments=4)
        combined_topic = f"{chosen_post['title']} {chosen_post.get('cleaned_text', '')} {' '.join(top_comments)}"
        game_fact = coordinator.fetch_readonly_game_fact(combined_topic)

        used_sentences: Set[str] = set()

        # 4. Jana Pos Utama Threads (440–490 Aksara) Secara Stateless
        try:
            with console.status("[bold cyan]Menjana Pos Utama Threads (440–490 aksara, THINKING max_tokens=2500 + llm.reset())...[/bold cyan]"):
                gen_pkg = generate_threads_reddit_post_440_to_490(
                    reddit_post=chosen_post,
                    top_comments=top_comments,
                    vision_summary=vision_summary,
                    chosen_mood=chosen_mood,
                    recent_posts=recent_posts,
                    game_fact=game_fact,
                    cal_ctx=cal_ctx,
                    used_sentences=used_sentences,
                )
        finally:
            llm_engine.unload()

        # 5. Bina Balasan Pertama (440–490 Aksara: 70% Shopee / 30% Interaksi)
        reply_pkg = build_threads_reply_440_to_490(
            subreddit=chosen_post["subreddit"],
            topic_text=combined_topic,
            recent_posts=recent_posts,
            coordinator=coordinator,
            used_sentences=used_sentences,
            forced_mode=args.reply_mode,
        )

        prod_obj = reply_pkg.get("product")
        c_main = len(gen_pkg["post_caption"])
        c_rep = len(reply_pkg["reply_text"])

        console.print(
            Panel(
                f"[dim]Sumber: r/{chosen_post['subreddit']} ({chosen_post['post_id']}) | Media: {len(local_image_items)} gambar ({image_source_type}) | "
                f"Mood: {chosen_mood['mood_id']} (temp={chosen_mood['temperature']})[/dim]\n\n"
                f"[bold yellow]1/2 POS UTAMA THREADS ({c_main}/500 aksara | Topic: #{chosen_topic_tag}):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]2/2 BALASAN PERTAMA ({reply_pkg['reply_mode']} | {c_rep}/500 aksara"
                f"{' | ' + prod_obj['product_code'] if prod_obj else ''}):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title=f"Pratonton Siaran Threads T13 :: {chosen_post['title'][:58]}",
                border_style="green",
            )
        )

        threads_post_id = "DRY_RUN"
        threads_reply_id = "DRY_RUN"

        if not args.dry_run:
            creds = t02.load_threads_credentials(sync_gh_secret=False)
            pub = ThreadsRedditPublisher(user_id=creds.user_id, access_token=creds.access_token)

            with console.status("[bold cyan]Memuat naik gambar sementara ke Backblaze B2 (X03)...[/bold cyan]"):
                uploaded_b2_records = upload_temp_images_to_b2(
                    local_items=local_image_items,
                    post_id=chosen_post["post_id"],
                    now_epoch=cal_ctx["now_epoch"],
                )

            pub_urls = [r["public_url"] for r in uploaded_b2_records]
            with console.status("[bold cyan]Menerbitkan Pos Utama & Balasan ke Threads (@ps2retro.my)...[/bold cyan]"):
                threads_post_id = pub.publish_image_or_carousel_post(
                    image_urls=pub_urls,
                    caption_text=gen_pkg["post_caption"],
                    topic_tag=chosen_topic_tag,
                    alt_base=chosen_post["title"],
                )
                time.sleep(3.0)
                threads_reply_id = pub.publish_text_reply(
                    reply_text=reply_pkg["reply_text"],
                    reply_to_id=threads_post_id,
                )

            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE THREADS (@ps2retro.my)![/bold green] "
                f"Post ID: [bold white]{threads_post_id}[/bold white] | Reply ID: [bold white]{threads_reply_id}[/bold white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau muat naik B2 & penerbitan Threads.[/yellow]")

        post_uid = f"t13_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
        final_record = {
            "post_uid": post_uid,
            "reddit_post_id": chosen_post["post_id"],
            "subreddit": chosen_post["subreddit"],
            "reddit_title": chosen_post["title"],
            "reddit_permalink": chosen_post.get("permalink", ""),
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "mood_id": chosen_mood["mood_id"],
            "topic_tag": chosen_topic_tag,
            "image_source_type": image_source_type,
            "image_count": len(local_image_items),
            "image_sha256_list": image_sha256_list,
            "ocr_summary": vision_summary,
            "story_bm": gen_pkg["story_bm"],
            "post_caption": gen_pkg["post_caption"],
            "post_chars": c_main,
            "story_hash": gen_pkg["story_hash"],
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": prod_obj["product_code"] if prod_obj else "",
            "shopee_url": reply_pkg["shopee_url"],
            "reply_text": reply_pkg["reply_text"],
            "reply_chars": c_rep,
            "threads_post_id": threads_post_id,
            "threads_reply_id": threads_reply_id,
            "vector_shard": gen_pkg["vector_shard"],
        }

        if not args.dry_run:
            coordinator.record_published_threads_reddit_post(record=final_record, post_uid=post_uid)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif T13 (ps2_threads_reddit_posts_history.db).[/bold green]")

        T13_LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0

    finally:
        if uploaded_b2_records:
            time.sleep(2.0)
            cleanup_temp_b2_images(uploaded_b2_records)
        for it in local_image_items:
            p_clean = it.get("path")
            if isinstance(p_clean, Path):
                p_clean.unlink(missing_ok=True)
        _clean_wal(THREADS_REDDIT_HISTORY_DB_PATH)
        if lock_token:
            threads_reddit_redis.release_lock("t13_threads_reddit_post", lock_token)


if __name__ == "__main__":
    sys.exit(main())
