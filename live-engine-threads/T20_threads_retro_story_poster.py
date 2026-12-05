#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - THREADS STORY 24-JAM BERMUZIK & AUTO-PADAM (T20)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T20_threads_retro_story_poster.py
#
# FUNGSI UTAMA:
# 1. Pengasingan Pangkalan Data 100%:
#    - Baca & tulis eksklusif pada `data/ps2_threads_stories_history.db`.
#    - `data/ps2_shopee_products.db` dibuka secara Read-Only (`?mode=ro`) sahaja.
#    - Semua fail `.db` lain (`ps2n_ledger_001.db`, dll.) kekal Read-Only.
# 2. Storan Sementara B2 + Redis Orphan Sweeper:
#    - Muat naik sementara ke `threads_stories_temp/{post_uid}.mp4` via X03 B2 Proxy,
#      terus padam selepas terbit, dan sapu bersih fail yatim B2 melalui Redis.
# 3. Piawaian AI 4B Stateless & OCR/Visual 384px:
#    - 4 Mood Penalaan Stabil (temp=0.30, 0.38, 0.45, 0.52) dengan llm.reset().
#    - Pemprosesan visual/OCR tepat 1 gambar pada satu masa pada saiz 384px.
#    - Penapis Redis 10 hari (100% tepat) & Vector 3 hari (90% semantik).
# 4. Komen Pertama Gaya Bebenang (60% Interaksi Biasa / 40% Link Shopee Bergilir):
#    - Menggilirkan 10 produk (`SHP_001` - `SHP_010`) secara adil & auto-padam >24j.
# ==============================================================================

import argparse
import base64
import hashlib
import importlib
import inspect
import io
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS (KUNCI PENULISAN .DB LAIN SUPAYA 100% READ-ONLY)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

_x18_mod: Any = importlib.import_module("X18_unsplash_curated_fetcher")
getattr(_x18_mod, "_load_env_local_if_present")()

cfg: Any = importlib.import_module("X01_config")
_ledger_mod: Any = importlib.import_module("X02_sqlite_ledger")
_b2_mod: Any = importlib.import_module("X03_b2_proxy_client")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
_t02_mod: Any = importlib.import_module("T02_threads_config_loader")

# Nyahaktifkan penulisan ke ps2n_ledger_001.db supaya kekal 100% Read-Only
_ledger_obj: Any = getattr(_ledger_mod, "ledger_db", None)
if _ledger_obj is not None:
    for _fn in ("record_account_activity", "record_unsplash_usage", "register_media_asset"):
        if hasattr(_ledger_obj, _fn):
            setattr(_ledger_obj, _fn, lambda *a, **kw: None)

b2_proxy: Any = getattr(_b2_mod, "b2_proxy")
PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
load_threads_credentials: Any = getattr(_t02_mod, "load_threads_credentials")

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")

threads_stories_redis = PS2RedisShardedManager(namespace="ps2n_threads_stories")
threads_stories_vector = PS2VectorShardedManager(namespace="ps2n_threads_stories")

# ==============================================================================
# KONFIGURASI THREADS STORY 24-JAM, OCR 384PX & HAD PENAPISAN
# ==============================================================================
MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "t20_threads_story_run"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Satu-satunya pangkalan data Baca & Tulis untuk T20
THREADS_STORIES_DB_PATH: Path = DATA_DIR / "ps2_threads_stories_history.db"
# Pangkalan data produk Shopee (HANYA DIBUKA SECARA READ-ONLY ?mode=ro)
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "t20_last_threads_story.json"

STORY_DURATION_SEC: float = 15.0
STORY_WIDTH: int = 1080
STORY_HEIGHT: int = 1920
STORY_EXPIRY_SECONDS: int = 24 * 3600  # 24 jam tepat
OCR_IMAGE_MAX_SIZE: int = 384         # Piawaian VLM/OCR: 384px (1 gambar per panggilan)

# Tetapan Penapisan
REDIS_EXACT_COOLDOWN_DAYS: int = 10     # 10 hari 100% padanan tepat
VECTOR_SIMILAR_COOLDOWN_DAYS: int = 3   # 3 hari 90% persamaan semantik
VECTOR_SIMILARITY_THRESHOLD: float = 0.90
VECTOR_EXACT_THRESHOLD: float = 0.98

# Nisbah Komen Pertama Bebenang: 60% Interaksi Biasa / 40% Link Produk Shopee
SHOPEE_PROMO_RATIO: float = 0.40
B2_TEMP_REGISTRY_KEY: str = "b2_temp_orphan_registry"
B2_ORPHAN_MAX_AGE_SEC: int = 900        # 15 minit

# Had Teks Kad & Kapsyen Threads (Had mutlak API Threads = 500 aksara)
CARD_TEXT_MIN_CHARS: int = 65
CARD_TEXT_MAX_CHARS: int = 165
THREADS_NARRATIVE_MIN_CHARS: int = 175
THREADS_NARRATIVE_MAX_CHARS: int = 290
THREADS_SAFE_MAX_CHARS: int = 480
THREADS_HARD_API_LIMIT: int = 500

MINIMALIST_STORY_STYLES: List[str] = [
    "STYLE_MOOD_ATMOSPHERE",
    "STYLE_NOW_PLAYING_VIBE",
    "STYLE_COMMUNITY_VERSUS",
    "STYLE_Y2K_CRT_CAPSULE",
]
PHOTO_OVERLAY_STYLE: str = "STYLE_PHOTO_OVERLAY_STORY"

DANGLING_END_WORDS: Set[str] = {
    "dan", "atau", "yang", "untuk", "dengan", "di", "ke", "pada", "dari",
    "daripada", "kepada", "sebab", "kerana", "bila", "masa", "dalam",
    "tentang", "macam", "seperti", "serta", "mahupun", "tetapi", "tapi",
}

WEIRD_PHRASE_PATTERNS: List[str] = [
    r"pelukan udara",
    r"masuk ke perut",
    r"bawa .{1,25} ke kedai kopi",
    r"menari-nari",
    r"menyapa jiwa",
    r"membelai jiwa",
    r"hati yang meronta",
    r"sang mentari",
    r"sang rembulan",
    r"menatap langit biru",
]

# ==============================================================================
# TEMPLAT EMOJI & KOMEN INTERAKSI PEMBACA GAYA BEBENANG (100% KOD PYTHON)
# ==============================================================================
CATEGORY_EMOJI_TEMPLATES: Dict[str, List[Tuple[str, str, str]]] = {
    "GAYA_HIDUP_SANTAI": [("☕", "🫖", "✨"), ("🥐", "☕", "🌿")],
    "SUASANA_CUACA": [("🌧️", "🎧", "🌙"), ("🌦️", "🍃", "✨")],
    "TERAPI_MINDA": [("🛋️", "😮‍💨", "✨"), ("🌿", "🧘‍♂️", "💫")],
    "BUDAYA_LEPAK": [("🫓", "🗣️", "🔥"), ("🍛", "☕", "😄")],
    "PERJALANAN_TENANG": [("🚗", "🛣️", "🌅"), ("🌾", "🎶", "✨")],
    "SELERA_MALAYSIA": [("🍛", "😋", "🔥"), ("🥘", "☕", "✨")],
    "KENANGAN_ZAMAN_DULU": [("📼", "🕹️", "💫"), ("🏫", "🎒", "✨")],
    "BUDAYA_ERA_2000": [("💿", "🎧", "🎶"), ("📻", "🎼", "✨")],
    "PERSAHABATAN": [("🤝", "☕", "💫"), ("💬", "🕰️", "✨")],
    "MOTIVASI_HARIAN": [("🌤️", "💪", "✨"), ("🌿", "🧭", "💫")],
    "SUASANA_MALAM": [("🌃", "🌙", "✨"), ("🌌", "🎧", "💫")],
    "HUJUNG_MINGGU": [("🌴", "☕", "✨"), ("🛋️", "🎶", "💫")],
    "TERAPI_HOBI": [("🎮", "🖥️", "⚡"), ("🛠️", "💡", "✨")],
    "ALUNAN_MUZIK": [("🎶", "🎧", "🌙"), ("🎹", "🎼", "✨")],
    "NOSTALGIA_MUZIK": [("💿", "📻", "🎶"), ("🎧", "📼", "✨")],
    "PERJALANAN_SANTAI": [("🛣️", "☕", "🚗"), ("🌅", "🎶", "✨")],
    "PAGI_MALAYSIA": [("🌅", "☕", "🌿"), ("🌤️", "🍃", "✨")],
    "REHAT_MALAM": [("🌙", "🛌", "✨"), ("🌌", "💤", "💫")],
    "MEMORI_KAMPUNG": [("🚲", "🍧", "🌿"), ("🏡", "🌾", "✨")],
    "NOSTALGIA_2000AN": [("🖥️", "⌨️", "🕹️"), ("💾", "📼", "✨")],
    "NOSTALGIA_RUMAH": [("📺", "🛋️", "✨"), ("🕹️", "📺", "💫")],
    "SANTAI_PETANG": [("🍌", "🫖", "✨"), ("🌤️", "☕", "😋")],
    "RENUNGAN_SANTAI": [("🤲", "🌿", "✨"), ("🌤️", "💫", "🍃")],
    "ALAM_SEMULAJADI": [("🌿", "🍃", "☀️"), ("🌳", "🌤️", "✨")],
    "SUASANA_KOTA": [("🌆", "🚗", "✨"), ("🌃", "💡", "🌙")],
    "KOLEKSI_BERHARGA": [("📦", "🕹️", "✨"), ("🏆", "💿", "💫")],
    "NOSTALGIA_RETRO": [("🎮", "🕹️", "🔥"), ("💿", "📺", "✨")],
    "LEPAK_RETRO": [("🕹️", "🎮", "🔥"), ("👾", "🏆", "💫")],
    "SEMBANG_KOMUNITI": [("💬", "☕", "✨"), ("🗣️", "🤝", "🔥")],
    "GAYA_SANTAI": [("🎧", "🛋️", "✨"), ("🎬", "🎶", "💫")],
    "UNDIAN_THREADS": [("⚖️", "🤔", "🔥"), ("🎯", "💬", "✨")],
}

DEFAULT_EMOJI_TEMPLATES: List[Tuple[str, str, str]] = [
    ("✨", "🎧", "💫"),
    ("☕", "🎶", "🌿"),
    ("🕹️", "💬", "🔥"),
]

CATEGORY_THREAD_REPLIES: Dict[str, List[str]] = {
    "GAYA_HIDUP_SANTAI": [
        "🧵 Admin mula dulu — kalau nak segarkan kepala yang penat, kopi o panas kurang manis memang penyelamat. Korang pula wajib order air apa?",
        "🧵 Kadang duduk lepak 15 minit tanpa tengok jam pun dah cukup legakan badan. Korang jenis suka lepak kedai kopi luar atau bancuh sendiri kat rumah?",
    ],
    "SUASANA_CUACA": [
        "🧵 Cuaca sejuk macam ni memang menguji ketahanan mata. Korang jenis terus tarik selimut atau lagi syok layan movie dengan air panas?",
        "🧵 Bunyi hujan kat luar rumah memang terapi percuma paling mujarab. Apa aktiviti wajib korang kalau cuaca mendung macam ni?",
    ],
    "TERAPI_MINDA": [
        "🧵 Lepas habis kerja, masing-masing ada cara sendiri nak 'switch off' otak. Korang biasanya buat apa dulu sebaik sahaja sampai rumah?",
        "🧵 Kadang tak perlu keluar jauh pun untuk rehatkan fikiran. Apa satu benda kecil kat rumah yang selalu buat korang rasa tenang?",
    ],
    "BUDAYA_LEPAK": [
        "🧵 Port mamak ni memang ajaib—niat asal nak minum segelas je, sekali bersembang tahu-tahu dah dua jam. Apa menu wajib korang bila lepak mamak?",
        "🧵 Sembang santai dengan kawan lama memang tak pernah habis modal cerita. Korang masih ada geng lepak zaman sekolah yang rajin jumpa lagi ke?",
    ],
    "PERJALANAN_TENANG": [
        "🧵 Memandu jauh sambil layan lagu-lagu lama memang rasa lain macam tenangnya. Apa lagu wajib dalam playlist kereta korang bila jalan jauh?",
        "🧵 Kalau balik kampung atau jalan santai hujung minggu, korang jenis suka bertolak awal pagi atau gerak waktu malam yang lengang?",
    ],
    "SELERA_MALAYSIA": [
        "🧵 Nasi lemak bungkus daun pisang atau roti canai garing banjir—dua menu ni memang tak pernah gagal buat perut gembira. Korang team mana?",
        "🧵 Makanan tempatan yang ringkas macam ni selalu buat kita teringat zaman membesar dulu. Apa menu kegemaran korang sejak kecil?",
    ],
    "KENANGAN_ZAMAN_DULU": [
        "🧵 Zaman sekolah tahun 2000-an dulu semua benda rasa ringkas, duit belanja beberapa ringgit pun dah rasa kaya. Apa memori zaman sekolah paling korang rindu?",
        "🧵 Kalau boleh putar masa balik ke zaman remaja dulu sehari dua, aktiviti apa yang korang paling teringin nak buat semula bersama kawan-kawan?",
    ],
    "BUDAYA_ERA_2000": [
        "🧵 Dulu sanggup tunggu lagu keluar kat radio semata-mata nak rakam atau catat lirik dalam buku. Siapa kat sini pernah kumpul CD-R atau kaset lagu sendiri?",
        "🧵 Lagu era 2000-an ni sekali dengar intro terus terbayang suasana lama. Band atau penyanyi zaman tu mana yang masih ada dalam playlist korang sampai hari ni?",
    ],
    "PERSAHABATAN": [
        "🧵 Makin meningkat umur ni, kawan tak ramai pun tak apa asalkan yang ada tu sentiasa sekepala. Korang jenis suka berhubung kat WhatsApp atau terus ajak jumpa depan-depan?",
        "🧵 Kawan lama ni walaupun jarang berjumpa, sekali duduk semeja terus sambung borak macam baru semalam jumpa. Siapa kawan lama yang korang teringat hari ni?",
    ],
    "SUASANA_MALAM": [
        "🧵 Waktu malam bila jalan dah lengang memang masa paling sesuai untuk tenangkan fikiran. Korang jenis tidur awal atau suka berjaga layan hobi waktu sunyi?",
        "🧵 Suasana malam yang tenang ni kadang buat kita teringat macam-macam kenangan lama. Korang tengah buat apa santai-santai tu?",
    ],
    "TERAPI_HOBI": [
        "🧵 Setiap orang wajib ada sekurang-kurangnya satu hobi untuk lepaskan stres kerja. Apa hobi yang paling banyak makan masa lapang korang sekarang?",
        "🧵 Kadang kemas atau belek barang hobi kat meja sendiri pun dah cukup buat hati puas. Korang tengah layan hobi apa minggu ni?",
    ],
    "ALUNAN_MUZIK": [
        "🧵 Muzik latar yang kena dengan mood memang boleh ubah suasana satu bilik. Korang lagi suka layan lagu bervokal atau muzik instrumental santai?",
        "🧵 Bila kepala tengah serabut dengan kerja, pasang lagu kegemaran terus rasa ringan sikit. Genre muzik apa yang paling cepat tenangkan korang?",
    ],
    "NOSTALGIA_2000AN": [
        "🧵 Bunyi kipas PC dan suasana riuh cyber cafe zaman 2000-an memang tak boleh lupa. Korang dulu selalu lepak cyber cafe lepas sekolah ke hujung minggu?",
        "🧵 Zaman tu belum ada internet laju kat rumah, sanggup kumpul duit syiling nak sambung masa sejam lagi. Apa kenangan paling kelakar korang kat cyber cafe dulu?",
    ],
    "NOSTALGIA_RUMAH": [
        "🧵 TV kotak ruang tamu dulu memang jadi rebutan satu keluarga bila waktu petang dan malam. Korang masih ingat lagi TV jenama apa yang ada kat rumah masa kecil?",
        "🧵 Duduk bersila depan TV kotak sambil pegang controller atau alat kawalan jauh memang memori klasik. Apa rancangan atau game wajib korang kat TV dulu?",
    ],
    "NOSTALGIA_RETRO": [
        "🧵 Bunyi skrin permulaan PlayStation 2 tu sampai sekarang masih terngiang kat telinga. Game PS2 pertama apa yang korang main dulu?",
        "🧵 Konsol klasik era 2000-an ni memang banyak berjasa meriahkan ruang tamu. Korang masih simpan lagi konsol lama kat rumah sampai sekarang?",
    ],
    "LEPAK_RETRO": [
        "🧵 Main game berdua sebelah-sebelah kat satu skrin TV memang jauh lebih kecoh daripada main online. Siapa kawan atau adik-beradik yang selalu jadi lawan tetap korang dulu?",
        "🧵 Dulu kalau kalah main berdua mesti bagi alasan controller rosak atau butang ketat. Korang pernah guna alasan tu tak?",
    ],
    "ALAM_SEMULAJADI": [
        "🧵 Sekali-sekala dapat tengok pemandangan hijau dan hirup udara luar memang segar mata lepas lama hadap skrin. Korang lagi suka suasana pantai atau bukit yang sejuk?",
        "🧵 Pemandangan alam yang tenang ni memang cara paling mudah nak 'reset' mood. Kat mana port santai alam semula jadi kegemaran korang di Malaysia?",
    ],
}

DEFAULT_THREAD_REPLIES: List[str] = [
    "🧵 Admin dah kongsi cerita kat atas—sekarang giliran korang pula! Apa satu benda ringkas hari ni yang buat korang rasa lega atau tersenyum?",
    "🧵 Sembang santai kat Threads ni paling seronok bila baca pengalaman masing-masing. Korang tengah santai buat apa tu?",
]

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 HINGGA 0.52)
# ==============================================================================
STORY_PERSONA_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_SANTAI",
        "label": "Mood 1 :: Nota Santai & Terus Terang",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": "Tulis dua ayat cerita harian yang logik, bersahaja, jelas, dan terus kepada suasana tanpa ayat berbunga atau kiasan pelik.",
    },
    {
        "mood_id": "M2_REFLEKSI_HARIAN",
        "label": "Mood 2 :: Refleksi Hidup & Terapi Minda",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": "Gaya renungan matang lelaki Malaysia berusia 35 tahun tentang nikmat berehat, ketenangan fikiran, dan menghargai masa santai harian.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Threads & Borak Santai",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": "Gaya borak mesra macam kawan lama di kedai kopi yang berkongsi pengalaman harian dengan ayat mudah difahami.",
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP",
        "label": "Mood 4 :: Nostalgia Era 2000-an & Memori Lama",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": "Gaya penceritaan ringkas yang menggamit kenangan zaman sekolah, remaja, dan suasana santai era 2000-an di Malaysia.",
    },
]

# ==============================================================================
# 2. TIGA PULUH (30) TEMA BEBAS & HIDUP (DARIPADA B20 + TOPIC TAG THREADS)
# ==============================================================================
FREE_STORY_TOPICS_30: List[Dict[str, Any]] = [
    {
        "topic_id": "LIFE_KOPI_REHAT",
        "category": "GAYA_HIDUP_SANTAI",
        "topic_tag": "#KopiMalaysia",
        "prompt_angle": "Nikmat secawan kopi panas atau teh tarik kaw waktu rehat untuk segarkan semula kepala yang penat.",
        "facts": "Secawan kopi panas atau teh tarik di kedai kopi tempatan sering menjadi terapi ringkas di tengah kesibukan kerja.",
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_HUJAN_TENANG",
        "category": "SUASANA_CUACA",
        "topic_tag": "#HujanMalaysia",
        "prompt_angle": "Suasana hujan renyai di luar rumah yang menyejukkan udara dan buat fikiran rasa damai.",
        "facts": "Bunyi hujan turun memberikan ketenangan semula jadi dan membuatkan suasana rehat terasa lebih nyaman.",
        "unsplash_categories": ["UNSPLASH_RAINY_NIGHT_MOOD", "UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_LEPAS_KERJA",
        "category": "TERAPI_MINDA",
        "topic_tag": "#LepasKerja",
        "prompt_angle": "Perasaan lega bila tamat waktu kerja, sampai rumah dan dapat duduk rehat tanpa fikir tugasan.",
        "facts": "Selepas seharian bekerja keras, ruang rehat yang tenang di rumah sangat penting untuk memulihkan tenaga.",
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "LIFE_PORT_MAMAK",
        "category": "BUDAYA_LEPAK",
        "topic_tag": "#LepakMamak",
        "prompt_angle": "Budaya lepak kedai mamak di Malaysia—order air segelas tapi bersembang macam-macam cerita sampai tak sedar masa.",
        "facts": "Kedai mamak menjadi tempat pertemuan paling santai untuk bertanya khabar kawan lama dan berkongsi cerita.",
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_BALIK_KAMPUNG",
        "category": "PERJALANAN_TENANG",
        "topic_tag": "#BalikKampung",
        "prompt_angle": "Suasana memandu santai pulang ke kampung halaman sambil ditemani lagu-lagu lama di radio kereta.",
        "facts": "Perjalanan pulang ke kampung sentiasa membawa rasa teruja dan mengubat rindu kepada suasana tenang desa.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_JUADAH_RINGKAS",
        "category": "SELERA_MALAYSIA",
        "topic_tag": "#MakanMalaysia",
        "prompt_angle": "Juadah ringkas macam nasi lemak bungkus atau roti canai garing tetap juara bila perut berbunyi.",
        "facts": "Makanan tempatan yang ringkas sering membangkitkan selera dan kenangan zaman membesar di Malaysia.",
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_MEMORI_SEKOLAH",
        "category": "KENANGAN_ZAMAN_DULU",
        "topic_tag": "#ZamanSekolah",
        "prompt_angle": "Mengimbau zaman balik sekolah tahun 2000-an—singgah kedai runcit beli jajan dan lepak tanpa stres dewasa.",
        "facts": "Zaman persekolahan tahun 2000-an penuh dengan kenangan ringkas bersama rakan sebaya sebelum komitmen kerja bermula.",
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_KASET_WINAMP_2000",
        "category": "BUDAYA_ERA_2000",
        "topic_tag": "#Era2000an",
        "prompt_angle": "Zaman bakar lagu masuk CD-R, susun playlist Winamp, dan tulis lirik lagu kegemaran dalam buku nota.",
        "facts": "Sebelum zaman penstriman moden, mengumpul lagu dalam kaset dan CD-R adalah kepuasan tersendiri bagi anak muda era 2000-an.",
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "LIFE_KAWAN_LAMA",
        "category": "PERSAHABATAN",
        "topic_tag": "#KawanLama",
        "prompt_angle": "Bila umur makin meningkat, makin jarang berjumpa kawan lama tapi sekali bersembang tetap mesra macam dulu.",
        "facts": "Persahabatan sejati tidak luntur walaupun masing-masing sibuk dengan kerjaya dan keluarga sendiri.",
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_SEMANGAT_HARIAN",
        "category": "MOTIVASI_HARIAN",
        "topic_tag": "#SemangatBaru",
        "prompt_angle": "Pesan ringkas supaya melangkah tenang hari ini, selesaikan satu urusan pada satu masa tanpa terburu-buru.",
        "facts": "Ketenangan dalam merancang tugasan harian membantu kita kekal fokus dan tidak mudah tertekan.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_KETENANGAN_MALAM",
        "category": "SUASANA_MALAM",
        "topic_tag": "#MalamTenang",
        "prompt_angle": "Suasana malam yang sunyi bila jalan raya mulai lengang dan fikiran boleh berehat seketika.",
        "facts": "Waktu malam yang sunyi memberi ruang terbaik untuk berehat dan menenangkan fikiran sebelum hari esok.",
        "unsplash_categories": ["UNSPLASH_CYBER_NEON_CITY", "UNSPLASH_RAINY_NIGHT_MOOD"],
    },
    {
        "topic_id": "LIFE_HUJUNG_MINGGU",
        "category": "HUJUNG_MINGGU",
        "topic_tag": "#HujungMinggu",
        "prompt_angle": "Suasana hujung minggu di Malaysia—sama ada keluar cari makan bersama keluarga atau rehat penuh di rumah.",
        "facts": "Hujung minggu menjadi masa berkualiti untuk berehat daripada jadual kerja harian.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_RUANG_HOBI",
        "category": "TERAPI_HOBI",
        "topic_tag": "#SudutHobi",
        "prompt_angle": "Pentingnya ada satu sudut hobi kecil di rumah sebagai tempat melepaskan penat selepas seharian bekerja.",
        "facts": "Meluangkan masa sekejap untuk hobi kegemaran membantu menyegarkan semula emosi dan kreativiti diri.",
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "MUSIC_THERAPY_CHILL",
        "category": "ALUNAN_MUZIK",
        "topic_tag": "#MuzikSantai",
        "prompt_angle": "Kuasa muzik latar yang mampu menukar mood serabut menjadi tenang dalam masa beberapa minit sahaja.",
        "facts": "Alunan muzik instrumental membantu meredakan tekanan dan mencipta suasana santai di ruang rehat.",
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "MUSIC_LAGU_ERA_2000",
        "category": "NOSTALGIA_MUZIK",
        "topic_tag": "#Lagu2000an",
        "prompt_angle": "Lagu-lagu era 2000-an punya aura tersendiri—sekali dengar terus terbayang zaman remaja dulu.",
        "facts": "Muzik era 2000-an kekal malar segar dan sering menggamit memori indah zaman sekolah dan kolej.",
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "LIFE_SINGGAH_RNR",
        "category": "PERJALANAN_SANTAI",
        "topic_tag": "#SinggahRnR",
        "prompt_angle": "Nikmat berhenti sekejap di R&R waktu perjalanan jauh—regangkan badan, hirup udara segar dan pekena kopi.",
        "facts": "Berhenti rehat sebentar ketika memandu jauh membantu menyegarkan mata dan menjadikan perjalanan lebih selamat.",
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_BANGUN_AWAL",
        "category": "PAGI_MALAYSIA",
        "topic_tag": "#TenangPagi",
        "prompt_angle": "Suasana tenang sebelum jalan raya mula sibuk—udara masih nyaman dan fikiran lebih lapang.",
        "facts": "Suasana awal hari yang tenang memberi ruang untuk menyusun langkah dengan lebih teratur.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_TIDUR_TENANG",
        "category": "REHAT_MALAM",
        "topic_tag": "#MalamMalaysia",
        "prompt_angle": "Bila mata dah mula berat, letak telefon tepi dan bagi badan rehat secukupnya untuk tenaga esok.",
        "facts": "Tidur dan rehat yang berkualiti ialah pelaburan paling mudah untuk kesihatan fizikal dan mental.",
        "unsplash_categories": ["UNSPLASH_RAINY_NIGHT_MOOD"],
    },
    {
        "topic_id": "LIFE_KEDAI_RUNCIT_LAMA",
        "category": "MEMORI_KAMPUNG",
        "topic_tag": "#KedaiRuncit",
        "prompt_angle": "Kenangan kayuh basikal petang-petang pergi kedai runcit kampung semata-mata nak beli ais krim Malaysia.",
        "facts": "Kegembiraan zaman kanak-kanak era 90-an dan 2000-an sering datang daripada perkara paling ringkas di kejiranan.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_CYBER_CAFE_2000",
        "category": "NOSTALGIA_2000AN",
        "topic_tag": "#CyberCafe2000an",
        "prompt_angle": "Suasana riuh cyber cafe zaman dulu—bunyi papan kekunci diketuk laju dan kawan sebelah menjerit minta tolong.",
        "facts": "Kafe siber era 2000-an menjadi pusat komuniti anak muda sebelum internet jalur lebar masuk ke setiap rumah.",
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "LIFE_TV_KOTAK_RUANG_TAMU",
        "category": "NOSTALGIA_RUMAH",
        "topic_tag": "#TVKotak",
        "prompt_angle": "Duduk bersila depan TV kotak ruang tamu dengan bunyi statik skrin kaca yang sentiasa menggamit memori.",
        "facts": "TV CRT ruang tamu menjadi titik tumpuan seisi keluarga berkumpul menonton rancangan atau bermain bersama.",
        "unsplash_categories": ["UNSPLASH_ARCADE_CRT", "UNSPLASH_RETRO_GAMING"],
    },
    {
        "topic_id": "LIFE_MINUM_PETANG",
        "category": "SANTAI_PETANG",
        "topic_tag": "#MinumPetang",
        "prompt_angle": "Waktu petang paling ngam bila dapat pekena pisang goreng panas dengan secawan teh o kosong.",
        "facts": "Budaya minum petang dengan kuih tempatan ialah cara santai melepaskan lelah selepas waktu kerja.",
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_SYUKUR_HARI_INI",
        "category": "RENUNGAN_SANTAI",
        "topic_tag": "#SyukurSelalu",
        "prompt_angle": "Walaupun jadual harian padat, sempat tarik nafas dan bersyukur dengan rezeki hari ni sudah cukup bermakna.",
        "facts": "Menghargai detik tenang di tengah kesibukan menjadikan hidup terasa lebih seimbang.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_PEMANDANGAN_HIJAU",
        "category": "ALAM_SEMULAJADI",
        "topic_tag": "#TenangMata",
        "prompt_angle": "Sekali-sekala tengok pemandangan pokok hijau dan langit luas memang mujarab sejukkan mata yang penat menghadap skrin.",
        "facts": "Melihat kehijauan alam semula jadi membantu mengurangkan keletihan mata dan menyegarkan minda.",
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_LAMPU_BANDAR_MALAM",
        "category": "SUASANA_KOTA",
        "topic_tag": "#MalamKota",
        "prompt_angle": "Lampu jalan dan bangunan bandar waktu malam nampak tenang bila dilihat sambil memandu perlahan pulang ke rumah.",
        "facts": "Pemandangan cahaya lampu kota pada waktu malam sering mencetuskan rasa tenang selepas hari yang panjang.",
        "unsplash_categories": ["UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "TECH_KHAZANAH_LAMA",
        "category": "KOLEKSI_BERHARGA",
        "topic_tag": "#KhazanahLama",
        "prompt_angle": "Barang lama yang dijaga elok bukan sekadar objek, tapi menyimpan cerita zaman kita membesar.",
        "facts": "Barangan klasik era 2000-an mempunyai nilai sentimental yang tinggi bagi generasi berusia 30-an.",
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO", "UNSPLASH_RETRO_GAMING"],
    },
    {
        "topic_id": "RETRO_NOSTALGIA_TOUCH",
        "category": "NOSTALGIA_RETRO",
        "topic_tag": "#PS2Malaysia",
        "prompt_angle": "Bunyi kipas konsol klasik dan skrin TV lama sentiasa ada tempat istimewa dalam memori geng era 2000-an.",
        "facts": "Konsol klasik PlayStation 2 menjadi simbol hiburan ruang tamu paling ikonik bagi generasi 2000-an.",
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_ARCADE_CRT"],
    },
    {
        "topic_id": "RETRO_MAIN_BERDUA",
        "category": "LEPAK_RETRO",
        "topic_tag": "#RetroGamingMY",
        "prompt_angle": "Seronoknya zaman lepak main berdua depan satu skrin TV tanpa perlu sambungan internet laju.",
        "facts": "Hiburan luar talian bersama adik-beradik dan kawan di ruang tamu mencipta kemeriahan sebenar.",
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_DESK_SETUP_RGB"],
    },
    {
        "topic_id": "LIFE_TANYA_KHABAR_KOMUNITI",
        "category": "SEMBANG_KOMUNITI",
        "topic_tag": "#SembangSantai",
        "prompt_angle": "Apa satu perkara kecil hari ni yang buat korang tersenyum atau rasa lega?",
        "facts": "Berkongsi cerita ringkas harian mengeratkan hubungan santai sesama pengikut komuniti.",
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_PILIHAN_HIBURAN",
        "category": "GAYA_SANTAI",
        "topic_tag": "#MasaLapang",
        "prompt_angle": "Bila ada masa terluang sejam dua kat rumah, korang lagi suka layan muzik, tonton filem, atau sambung hobi?",
        "facts": "Setiap orang ada cara tersendiri untuk mengisi masa rehat ringkas di rumah.",
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_VINYL_RETRO_AUDIO"],
    },
]

# ==============================================================================
# 3. DUA PULUH EMPAT (24) TOPIK UNDIAN "PILIH MANA SATU? (A VS B)" (DARIPADA B20)
# ==============================================================================
VERSUS_POLL_TOPICS_24: List[Dict[str, str]] = [
    {"vs_id": "VS_KOPI_TEH", "question": "Waktu santai macam ni, korang team mana satu?", "option_a": "KOPI PANAS KAW", "option_b": "TEH TARIK AIS", "hook": "Admin memang susah nak tolak kopi panas kaw kalau kepala tengah penat, tapi teh tarik ais waktu cuaca hangat pun padu."},
    {"vs_id": "VS_HUJAN_MODE", "question": "Bila luar hujan lebat, mana lagi syok buat?", "option_a": "TARIK SELIMUT TIDUR", "option_b": "LAYAN MOVIE / MUZIK", "hook": "Bunyi hujan lebat kat luar memang godaan paling kuat untuk baring, tapi layan muzik santai pun nikmat juga."},
    {"vs_id": "VS_LEPAK_PORT", "question": "Malam minggu korang lagi suka port mana?", "option_a": "LEPAK KEDAI MAMAK", "option_b": "SANTAI KAT RUMAH", "hook": "Kadang seronok bersembang panjang kat mamak dengan kawan lama, kadang lagi tenang duduk rumah layan hobi sendiri."},
    {"vs_id": "VS_CUTI_ESCAPE", "question": "Kalau dapat cuti 3 hari, mana pilihan hati?", "option_a": "PANTAI & ANGIN LAUT", "option_b": "BUKIT & HUTAN SEJUK", "hook": "Angin pantai memang segarkan mata, tapi udara sejuk tanah tinggi pun best untuk rehatkan kepala."},
    {"vs_id": "VS_JADUAL_HIDUP", "question": "Korang sebenarnya spesis yang mana satu?", "option_a": "BANGUN AWAL PAGI", "option_b": "BURUNG HANTU MALAM", "hook": "Ada orang paling produktif waktu subuh tenang, ada pula yang idea mencurah-curah bila malam makin sunyi."},
    {"vs_id": "VS_MAKAN_MALAM", "question": "Menu wajib bila perut lapar lewat malam?", "option_a": "NASI GORENG KAMPUNG", "option_b": "MAGGI KARI TELUR", "hook": "Dua menu lewat malam ni memang legenda kat kedai makan Malaysia—aroma dia saja dah buat lapar."},
    {"vs_id": "VS_SARAPAN_PAGI", "question": "Sarapan pagi paling padu kat Malaysia?", "option_a": "NASI LEMAK BUNGKUS", "option_b": "ROTI CANAI BANJIR", "hook": "Dua hidangan sarapan ni memang tak pernah mengecewakan rakyat Malaysia dari dulu sampai sekarang."},
    {"vs_id": "VS_LAGU_MOOD", "question": "Tengah memandu jauh, lagu mana lagi layan?", "option_a": "LAGU ERA 2000-AN", "option_b": "MUZIK CHILL SANTAI", "hook": "Bila masuk lebuhraya panjang, pilihan lagu memang tentukan mood sepanjang perjalanan sampai ke destinasi."},
    {"vs_id": "VS_BALIK_KAMPUNG", "question": "Kalau balik kampung, korang lagi suka laluan mana?", "option_a": "LEBUHRAYA TERUS", "option_b": "JALAN LAMA SANTAI", "hook": "Lebuhraya cepat sampai, tapi jalan lama kampung pula penuh pemandangan hijau dan kedai singgah."},
    {"vs_id": "VS_CUACA_MALAYSIA", "question": "Suasana mana paling kena dengan mood korang?", "option_a": "PETANG REDUP BERANGIN", "option_b": "MALAM SUNYI TENANG", "hook": "Dua-dua waktu ni memang paling sesuai untuk tarik nafas dan lepaskan penat kerja seharian."},
    {"vs_id": "VS_HIBURAN_MALAM", "question": "Lepas penat kerja seharian, mana pilihan korang?", "option_a": "TENGOK BOLA LIVE", "option_b": "REHAT AWAL KAT BILIK", "hook": "Kadang bersemangat nak sokong pasukan kegemaran, kadang bantal dan tilam lagi memanggil-manggil."},
    {"vs_id": "VS_ERA_HIBURAN", "question": "Hiburan mana yang paling melekat kat jiwa?", "option_a": "KLASIK ERA 2000-AN", "option_b": "MODEN SERBA PANTAS", "hook": "Walaupun teknologi sekarang serba canggih, kenangan hiburan klasik era 2000-an tetap ada aura tersendiri."},
    {"vs_id": "VS_GAYA_MAIN", "question": "Bila layan game klasik, mana lagi best?", "option_a": "MAIN SORANG FOKUS", "option_b": "BERDUA KECOH SEKALI", "hook": "Main sorang best sebab boleh hayati jalan cerita, tapi main berdua sebelah-sebelah memang riuh satu rumah."},
    {"vs_id": "VS_KONSOL_LEGEND", "question": "Geng retro Malaysia, mana pilihan hati korang?", "option_a": "PS2 FAT (LEGEND)", "option_b": "PS2 SLIM (RINGKAS)", "hook": "Dua-dua model ni punya jasa besar kat ruang tamu zaman 2000-an dulu, masing-masing ada peminat setia."},
    {"vs_id": "VS_MINUMAN_PETANG", "question": "Minum petang paling ngam pekena apa?", "option_a": "PISANG GORENG PANAS", "option_b": "KARIPAP & TEH O", "hook": "Waktu petang redup macam ni, kuih panas dengan teh o memang gandingan paling tepat."},
    {"vs_id": "VS_GAYA_CUTI", "question": "Hujung minggu ideal bagi korang macam mana?", "option_a": "JALAN CARI MAKAN", "option_b": "REHAT PENUH KAT RUMAH", "hook": "Ada minggu seronok keluar meronda cari kedai makan sedap, ada minggu rasa nak berkurung rehat kat rumah."},
    {"vs_id": "VS_AIS_PANAS", "question": "Order air kat kedai makan, korang jenis mana?", "option_a": "MINUMAN PANAS", "option_b": "MINUMAN AIS SEJUK", "hook": "Walaupun cuaca Malaysia panas, ramai tetap setia order teh tarik atau kopi panas waktu makan."},
    {"vs_id": "VS_PEDAS_MANIS", "question": "Selera makan korang lebih condong ke mana?", "option_a": "PEDAS BERAPI", "option_b": "MANIS BERLEMAK", "hook": "Sambal pedas berapi memang buat bertambah nasi, tapi pencuci mulut manis berlemak pun susah nak tolak."},
    {"vs_id": "VS_WAYANG_RUMAH", "question": "Tonton filem hujung minggu, mana lagi syok?", "option_a": "PAWAGAM SKRIN BESAR", "option_b": "SOFA RUMAH SENDIRI", "hook": "Sistem bunyi pawagam memang padu, tapi baring kat sofa rumah sendiri sambil makan snek lagi santai."},
    {"vs_id": "VS_KERETA_MOTOR", "question": "Kalau jalan santai ambil angin petang?", "option_a": "RONDA NAIK MOTOR", "option_b": "MEMANDU KERETA SANTAI", "hook": "Naik motor terus rasa angin petang kat muka, naik kereta pula boleh layan lagu kegemaran dalam aircond."},
    {"vs_id": "VS_BUBUR_ROTI", "question": "Waktu hujan sejuk, mana lagi menyelerakan?", "option_a": "BUBUR AYAM PANAS", "option_b": "ROTI BAKAR & KAYA", "hook": "Dua-dua hidangan panas ni memang paling ngam dimakan waktu cuaca sejuk lepas hujan."},
    {"vs_id": "VS_LAGU_TEMPATAN", "question": "Playlist karaoke atau memandu malam?", "option_a": "ROCK KAPAK 90-AN", "option_b": "POP BALADA 2000-AN", "hook": "Lagu-lagu tempatan lama ni sekali masuk korus memang automatik nyanyi sekali dalam kereta."},
    {"vs_id": "VS_TELEFON_PC", "question": "Lepas waktu kerja, korang lagi banyak hadap apa?", "option_a": "SKRIN TELEFON", "option_b": "KOMPUTER / TV", "hook": "Bila dah seharian hadap skrin kerja, masing-masing ada cara santai sendiri pada waktu malam."},
    {"vs_id": "VS_PERCUTIAN", "question": "Kalau bercuti dalam Malaysia, mana pilihan utama?", "option_a": "PULAU & PANTAI", "option_b": "TANAH TINGGI SEJUK", "hook": "Malaysia bertuah sebab ada pulau air jernih dan tanah tinggi berkabus dalam jarak pemanduan beberapa jam."},
]

INDONESIAN_REPLACEMENTS: List[Tuple[str, str]] = [
    (r"\bsore\b", "petang"),
    (r"\bribet\b", "rumit"),
    (r"\benggak\b", "tak"),
    (r"\bnggak\b", "tak"),
    (r"\bngak\b", "tak"),
    (r"\bgak\b", "tak"),
    (r"\budah\b", "dah"),
    (r"\bcapek\b", "penat"),
    (r"\bcape\b", "penat"),
    (r"\bkangen\b", "rindu"),
    (r"\bnongkrong\b", "lepak"),
    (r"\bngopi\b", "minum kopi"),
    (r"\bgimana\b", "macam mana"),
    (r"\bbentar\b", "sekejap"),
    (r"\bdoang\b", "sahaja"),
    (r"\bmending\b", "lebih baik"),
    (r"\bsembari\b", "sambil"),
    (r"\bayo\b", "jom"),
    (r"\byuk\b", "jom"),
    (r"\bbisa\b", "boleh"),
    (r"\bbanget\b", "sangat"),
    (r"\bbikin\b", "buat"),
    (r"\bgampang\b", "senang"),
    (r"\bcobain\b", "cuba"),
    (r"\bcoba\b", "cuba"),
    (r"\bcocok\b", "sesuai"),
    (r"\bkalian\b", "korang"),
    (r"\bteman-teman\b", "kawan-kawan"),
    (r"\bkeren\b", "hebat"),
    (r"\bseru\b", "menarik"),
    (r"\bkeseruan\b", "keseronokan"),
    (r"\bgame ini\b", "game ni"),
    (r"\brusak\b", "rosak"),
    (r"\bmaupun\b", "mahupun"),
]


# ==============================================================================
# 3. PENGURUS PANGKALAN DATA TERASING & SHOPEE READ-ONLY (`?mode=ro`)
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


def _resolve_ffmpeg() -> str:
    try:
        iio = importlib.import_module("imageio_ffmpeg")
        exe = str(iio.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    sys_exe = shutil.which("ffmpeg")
    if sys_exe:
        return sys_exe
    raise FileNotFoundError("Binari FFmpeg tidak ditemui.")


def _get_audio_duration_sec(audio_path: Path, ffmpeg_exe: str) -> float:
    """Menyemak durasi sebenar fail muzik (.mp4/.mp3) menggunakan ffprobe atau ffmpeg."""
    try:
        ffprobe_exe = shutil.which("ffprobe")
        if not ffprobe_exe:
            cand = Path(ffmpeg_exe).with_name("ffprobe")
            if cand.exists():
                ffprobe_exe = str(cand)
        if ffprobe_exe:
            res = subprocess.run(
                [
                    ffprobe_exe, "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = float(res.stdout.strip())
                if val > 0:
                    return round(val, 2)
    except Exception:
        pass

    try:
        res_ff = subprocess.run(
            [ffmpeg_exe, "-i", str(audio_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res_ff.stderr or "")
        if m:
            hrs = float(m.group(1))
            mins = float(m.group(2))
            secs = float(m.group(3))
            total = hrs * 3600.0 + mins * 60.0 + secs
            if total > 0:
                return round(total, 2)
    except Exception:
        pass

    return 30.0


def _classify_music_vibe(
    bpm: float,
    centroid_hz: float = 1800.0,
    rms_energy: float = 0.08,
    track_title: str = "",
) -> Tuple[str, str]:
    bpm_int = int(round(bpm))
    is_bright = centroid_hz >= 1950.0
    is_punchy = rms_energy >= 0.085

    if bpm < 80.0:
        mood_cat = "TENANG & DAMAI"
        pool = (
            ["Melodi Akustik Perlahan & Angin Petang", "Alunan Klasik Nostalgia & Memori Silam"]
            if is_bright
            else ["Alunan Hening Malam & Terapi Minda Tenang", "Suasana Sunyi Hujan Renyai & Damai Jiwa"]
        )
    elif bpm < 95.0:
        mood_cat = "LO-FI & SANTAI"
        pool = (
            ["Petikan Gitar Santai & Udara Nyaman", "Alunan Santai Lepas Kerja & Lega Fikiran"]
            if is_bright
            else ["Rentak Lo-Fi Hangat & Kopi Panas Santai", "Alunan Vinyl Klasik & Suasana Ruang Tamu"]
        )
    elif bpm < 110.0:
        mood_cat = "HARMONI & NOSTALGIA"
        if is_bright and is_punchy:
            pool = ["Harmoni Akustik Segar & Mood Positif", "Alunan Pemanduan Santai Balik Kampung"]
        else:
            pool = ["Rentak Santai Lepak Mamak & Borak Lama", "Groove Retro 2000-an & Kenangan Sekolah"]
    elif bpm < 128.0:
        mood_cat = "SEGAR & POSITIF"
        pool = (
            ["Rentak Segar Positif & Mood Santai", "Irama Ceria Hujung Minggu & Senyuman"]
            if is_bright
            else ["Rentak Funky Retro & Aura Nostalgia Hidup", "Groove Bandar Malam & Semangat Baharu"]
        )
    else:
        mood_cat = "RANCAK & BERTENAGA"
        pool = ["Rentak Arked Klasik & Adrenalin Era 2000-an", "Beat Sintetik Bertenaga & Nostalgia Hidup"]

    seed_key = f"{track_title.lower()}_{bpm_int}_{int(centroid_hz)}"
    idx = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return mood_cat, f"{pool[idx]} ({bpm_int} BPM)"


def analyze_audio_with_librosa(
    audio_path: Path,
    work_dir: Path,
    track_title: str = "",
) -> Tuple[float, int, str, str, float]:
    ffmpeg_exe = _resolve_ffmpeg()
    duration_sec = _get_audio_duration_sec(audio_path, ffmpeg_exe)
    try:
        librosa: Any = importlib.import_module("librosa")
        np: Any = importlib.import_module("numpy")
        work_dir.mkdir(parents=True, exist_ok=True)
        probe_wav = work_dir / "t20_probe_22k.wav"
        cmd = [
            ffmpeg_exe, "-y", "-i", str(audio_path),
            "-t", "28", "-vn", "-ac", "1", "-ar", "22050",
            str(probe_wav),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and probe_wav.exists() and probe_wav.stat().st_size > 2000:
            y, sr = librosa.load(str(probe_wav), sr=22050)
            tempo_raw, beats = librosa.beat.beat_track(y=y, sr=sr)
            bpm_val = float(np.asarray(tempo_raw).reshape(-1)[0]) if np.size(tempo_raw) > 0 else 96.0
            if bpm_val <= 10.0:
                bpm_val = 96.0
            bpm_rounded = round(bpm_val, 1)
            beat_count = int(len(beats))

            cent_arr = librosa.feature.spectral_centroid(y=y, sr=sr)
            rms_arr = librosa.feature.rms(y=y)
            centroid_hz = float(np.mean(cent_arr)) if np.size(cent_arr) > 0 else 1800.0
            rms_energy = float(np.mean(rms_arr)) if np.size(rms_arr) > 0 else 0.08
            probe_wav.unlink(missing_ok=True)

            mood_cat, vibe_label = _classify_music_vibe(
                bpm=bpm_rounded,
                centroid_hz=centroid_hz,
                rms_energy=rms_energy,
                track_title=track_title or audio_path.stem,
            )
            return bpm_rounded, beat_count, mood_cat, vibe_label, duration_sec
    except Exception:
        pass
    mood_cat, vibe_label = _classify_music_vibe(96.0, track_title=track_title or audio_path.stem)
    return 96.0, 48, mood_cat, vibe_label, duration_sec


def load_active_shopee_products_readonly(db_path: Path = SHOPEE_PRODUCTS_DB_PATH) -> List[Dict[str, Any]]:
    """Membaca 10 produk Shopee secara Read-Only (?mode=ro) tanpa mengubah fail asal."""
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT product_code, product_name, shopee_url, compatibility,
                   storage_tier, game_count_hint, cta_comment_template
            FROM shopee_products
            WHERE is_active = 1
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


class ThreadsStoriesBrain:
    def __init__(self, db_path: Path = THREADS_STORIES_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_stories_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    visual_style TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    topic_category TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    card_text TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    music_filename TEXT NOT NULL,
                    music_title TEXT NOT NULL,
                    music_bpm REAL DEFAULT 0.0,
                    music_vibe TEXT DEFAULT '',
                    music_start_sec REAL DEFAULT 0.0,
                    unsplash_photo_id TEXT DEFAULT '',
                    unsplash_photographer TEXT DEFAULT '',
                    reply_mode TEXT DEFAULT 'ORGANIC_60',
                    shopee_product_code TEXT DEFAULT '',
                    threads_media_id TEXT DEFAULT '',
                    threads_reply_id TEXT DEFAULT '',
                    threads_permalink TEXT DEFAULT '',
                    lifecycle_status TEXT NOT NULL DEFAULT 'ACTIVE_24H',
                    checked_at_iso TEXT DEFAULT '',
                    engagement_summary TEXT DEFAULT ''
                )
                """
            )
            existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(threads_stories_history)").fetchall()}
            for col_name, col_def in (
                ("music_start_sec", "REAL DEFAULT 0.0"),
                ("reply_mode", "TEXT DEFAULT 'ORGANIC_60'"),
                ("shopee_product_code", "TEXT DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE threads_stories_history ADD COLUMN {col_name} {col_def}")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_epoch ON threads_stories_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_status ON threads_stories_history(lifecycle_status)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_library_catalog (
                    filename TEXT PRIMARY KEY,
                    clean_title TEXT NOT NULL,
                    file_size_bytes INTEGER DEFAULT 0,
                    duration_sec REAL DEFAULT 0.0,
                    times_used INTEGER NOT NULL DEFAULT 0,
                    last_used_epoch INTEGER NOT NULL DEFAULT 0,
                    last_used_iso TEXT DEFAULT '',
                    bpm REAL DEFAULT 0.0,
                    music_mood TEXT DEFAULT '',
                    vibe_label TEXT DEFAULT ''
                )
                """
            )
            m_cols = {r[1] for r in conn.execute("PRAGMA table_info(music_library_catalog)").fetchall()}
            if "duration_sec" not in m_cols:
                conn.execute("ALTER TABLE music_library_catalog ADD COLUMN duration_sec REAL DEFAULT 0.0")

            # Jadual penggiliran produk Shopee khusus T20 (menggantikan penulisan ke ps2_shopee_products.db)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_shopee_rotation (
                    product_code TEXT PRIMARY KEY,
                    product_name TEXT NOT NULL,
                    shopee_url TEXT NOT NULL,
                    times_promoted INTEGER NOT NULL DEFAULT 0,
                    last_promoted_epoch INTEGER NOT NULL DEFAULT 0,
                    last_promoted_iso TEXT DEFAULT ''
                )
                """
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_stories(self, limit: int = 15) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM threads_stories_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_expired_active_stories(self, now_epoch: int) -> List[Dict[str, Any]]:
        cutoff = now_epoch - STORY_EXPIRY_SECONDS
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM threads_stories_history
                WHERE lifecycle_status = 'ACTIVE_24H'
                  AND threads_media_id != ''
                  AND posted_epoch <= ?
                ORDER BY posted_epoch ASC
                """,
                (cutoff,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_lifecycle_status(
        self,
        row_id: int,
        new_status: str,
        checked_at_iso: str,
        engagement_summary: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                UPDATE threads_stories_history
                SET lifecycle_status = ?,
                    checked_at_iso = ?,
                    engagement_summary = ?
                WHERE id = ?
                """,
                (new_status, checked_at_iso, engagement_summary, row_id),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def select_fair_shopee_product(self, exclude_codes: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
        """Memilih 1 daripada 10 produk Shopee secara adil (baca RO dari ps2_shopee_products.db)."""
        products = load_active_shopee_products_readonly(SHOPEE_PRODUCTS_DB_PATH)
        if not products:
            return None

        prod_map: Dict[str, Dict[str, Any]] = {str(p["product_code"]): p for p in products}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            for p in products:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO threads_shopee_rotation (
                        product_code, product_name, shopee_url, times_promoted, last_promoted_epoch, last_promoted_iso
                    ) VALUES (?, ?, ?, 0, 0, '')
                    """,
                    (p["product_code"], p["product_name"], p["shopee_url"]),
                )
            conn.commit()
            local_rows = conn.execute(
                "SELECT product_code, times_promoted FROM threads_shopee_rotation"
            ).fetchall()
        finally:
            conn.close()
        _clean_wal(self.db_path)

        local_counts = {str(r["product_code"]): int(r["times_promoted"]) for r in local_rows}
        candidate_codes = list(prod_map.keys())
        picked_code = threads_stories_redis.pick_least_used_item(
            "shopee_products_t20",
            candidate_ids=candidate_codes,
            exclude_ids=exclude_codes or [],
        )
        if not picked_code or picked_code not in prod_map:
            excluded_set = set(exclude_codes or [])
            pool = [c for c in candidate_codes if c not in excluded_set] or candidate_codes
            min_c = min(local_counts.get(c, 0) for c in pool)
            lowest = [c for c in pool if local_counts.get(c, 0) <= min_c]
            picked_code = random.choice(lowest)

        return prod_map[picked_code]

    def pick_fair_music_track(self) -> Dict[str, Any]:
        """
        Memilih 1 trek daripada 200+ koleksi `assets/music/*.mp4` secara adil,
        menyemak durasi sebenar, dan menetapkan 50% mula dari awal vs 50% mula dari tengah.
        """
        supported_exts = {".mp4", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"}
        all_files: List[Path] = []
        if MUSIC_DIR.exists():
            all_files = sorted(
                [f for f in MUSIC_DIR.rglob("*") if f.is_file() and f.suffix.lower() in supported_exts]
            )

        if not all_files:
            return {
                "filename": "silent_fallback.mp4",
                "file_path": "",
                "title": "Chill Instrumental",
                "bpm": 96.0,
                "duration_sec": 30.0,
                "music_mood": "LO-FI & SANTAI",
                "vibe": "Rentak Lo-Fi Hangat & Kopi Panas Santai (96 BPM)",
                "clip_start_sec": 0.0,
                "clip_start_mode": "MULA AWAL (0.0s)",
                "total_library_tracks": 0,
            }

        file_map: Dict[str, Path] = {f.name: f for f in all_files}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            for f in all_files:
                c_title = re.sub(r"[_-]+", " ", f.stem).strip()
                c_title = re.sub(r"\s+", " ", c_title)[:42] or "Retro Chill"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO music_library_catalog (
                        filename, clean_title, file_size_bytes, times_used, last_used_epoch, last_used_iso
                    ) VALUES (?, ?, ?, 0, 0, '')
                    """,
                    (f.name, c_title, f.stat().st_size),
                )
            conn.commit()

            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM music_library_catalog ORDER BY times_used ASC, last_used_epoch ASC"
                ).fetchall()
                if str(r["filename"]) in file_map
            ]
        finally:
            conn.close()
        _clean_wal(self.db_path)

        min_used = min(int(r["times_used"]) for r in rows)
        lowest_pool = [r for r in rows if int(r["times_used"]) <= min_used]
        picked_row = random.choice(lowest_pool)
        chosen_file = file_map[str(picked_row["filename"])]
        clean_title = str(picked_row["clean_title"])

        bpm_val, beat_count, mood_cat, vibe_str, duration_sec = analyze_audio_with_librosa(
            chosen_file, WORK_DIR, track_title=clean_title
        )

        # 50% mula dari awal (0.0s), 50% mula dari bahagian tengah/korus (jika durasi mencukupi)
        use_mid_start = (random.random() < 0.50) and (duration_sec >= (STORY_DURATION_SEC + 8.0))
        if use_mid_start:
            max_safe_start = max(6.0, duration_sec - STORY_DURATION_SEC - 1.5)
            low_bound = min(max_safe_start, max(6.0, duration_sec * 0.28))
            high_bound = min(max_safe_start, max(low_bound, duration_sec * 0.58))
            clip_start_sec = round(random.uniform(low_bound, high_bound), 1)
            clip_start_mode = f"TENGAH / KORUS ({clip_start_sec:.1f}s / {duration_sec:.1f}s)"
        else:
            clip_start_sec = 0.0
            clip_start_mode = f"MULA AWAL (0.0s / {duration_sec:.1f}s)"

        conn_u = sqlite3.connect(str(self.db_path))
        try:
            conn_u.execute(
                """
                UPDATE music_library_catalog
                SET bpm = ?, duration_sec = ?, music_mood = ?, vibe_label = ?
                WHERE filename = ?
                """,
                (bpm_val, duration_sec, mood_cat, vibe_str, chosen_file.name),
            )
            conn_u.commit()
        finally:
            conn_u.close()
        _clean_wal(self.db_path)

        console.print(
            f"[cyan]🎵 [MUZIK & VIBE]:[/cyan] '[bold white]{clean_title}[/bold white]' | "
            f"Durasi: [white]{duration_sec:.1f}s[/white] | Mod: [green]{clip_start_mode}[/green] | "
            f"Vibe: '[yellow]{vibe_str}[/yellow]'"
        )

        return {
            "filename": chosen_file.name,
            "file_path": str(chosen_file.resolve()),
            "title": clean_title,
            "bpm": bpm_val,
            "duration_sec": duration_sec,
            "beat_count": beat_count,
            "music_mood": mood_cat,
            "vibe": vibe_str,
            "clip_start_sec": clip_start_sec,
            "clip_start_mode": clip_start_mode,
            "total_library_tracks": len(rows),
        }

    def save_new_story(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO threads_stories_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, visual_style,
                    mood_id, topic_category, topic_id, card_text, post_caption,
                    story_hash, music_filename, music_title, music_bpm, music_vibe,
                    music_start_sec, unsplash_photo_id, unsplash_photographer,
                    reply_mode, shopee_product_code,
                    threads_media_id, threads_reply_id, threads_permalink,
                    lifecycle_status, checked_at_iso, engagement_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '')
                """,
                (
                    rec["post_uid"],
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["visual_style"],
                    rec["mood_id"],
                    rec["topic_category"],
                    rec["topic_id"],
                    rec["card_text"],
                    rec["post_caption"],
                    rec["story_hash"],
                    rec["music_filename"],
                    rec["music_title"],
                    float(rec["music_bpm"]),
                    rec["music_vibe"],
                    float(rec.get("music_start_sec", 0.0)),
                    rec["unsplash_photo_id"],
                    rec["unsplash_photographer"],
                    rec.get("reply_mode", "ORGANIC_60"),
                    rec.get("shopee_product_code", ""),
                    rec["threads_media_id"],
                    rec["threads_reply_id"],
                    rec["threads_permalink"],
                    rec["lifecycle_status"],
                ),
            )
            conn.execute(
                """
                UPDATE music_library_catalog
                SET times_used = times_used + 1,
                    last_used_epoch = ?,
                    last_used_iso = ?
                WHERE filename = ?
                """,
                (rec["posted_epoch"], rec["posted_at_iso"], rec["music_filename"]),
            )
            promo_code = str(rec.get("shopee_product_code") or "").strip()
            if promo_code:
                conn.execute(
                    """
                    UPDATE threads_shopee_rotation
                    SET times_promoted = times_promoted + 1,
                        last_promoted_epoch = ?,
                        last_promoted_iso = ?
                    WHERE product_code = ?
                    """,
                    (rec["posted_epoch"], rec["posted_at_iso"], promo_code),
                )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 4. PEMBERSIH SANDARAN FAIL B2 DI REDIS (ORPHAN SWEEPER)
# ==============================================================================
def register_temp_b2_file_in_redis(up_info: Dict[str, Any]) -> str:
    """Mendaftarkan fail sementara B2 ke Redis supaya dapat dibersihkan jika proses terputus."""
    reg_id = f"b2tmp_{int(time.time())}_{random.randint(1000, 9999)}"
    current_map = threads_stories_redis.get_json(B2_TEMP_REGISTRY_KEY)
    if not isinstance(current_map, dict):
        current_map = {}
    current_map[reg_id] = {
        "bucket_name": up_info.get("bucket_name", ""),
        "file_path": up_info.get("file_path", ""),
        "bucket_index": up_info.get("bucket_index", 1),
        "uploaded_epoch": int(time.time()),
    }
    threads_stories_redis.set_json(B2_TEMP_REGISTRY_KEY, current_map, ttl_seconds=7 * 86400)
    return reg_id


def unregister_temp_b2_file_in_redis(reg_id: str) -> None:
    if not reg_id:
        return
    current_map = threads_stories_redis.get_json(B2_TEMP_REGISTRY_KEY)
    if isinstance(current_map, dict) and reg_id in current_map:
        del current_map[reg_id]
        threads_stories_redis.set_json(B2_TEMP_REGISTRY_KEY, current_map, ttl_seconds=7 * 86400)


def sweep_orphan_b2_temp_files() -> int:
    """Menyapu bersih sebarang fail sementara B2 terdahulu yang gagal dipadam."""
    current_map = threads_stories_redis.get_json(B2_TEMP_REGISTRY_KEY)
    if not isinstance(current_map, dict) or not current_map:
        return 0

    now_ts = int(time.time())
    cleaned = 0
    remaining: Dict[str, Any] = {}

    for reg_id, entry in current_map.items():
        if not isinstance(entry, dict):
            continue
        age = now_ts - int(entry.get("uploaded_epoch", 0))
        if age < B2_ORPHAN_MAX_AGE_SEC:
            remaining[reg_id] = entry
            continue
        b_name = str(entry.get("bucket_name") or "").strip()
        f_path = str(entry.get("file_path") or "").strip()
        b_idx = int(entry.get("bucket_index") or 1)
        if b_name and f_path:
            ok_del, _ = b2_proxy.delete_file(bucket_name=b_name, remote_path=f_path, acc_index=b_idx)
            if ok_del:
                cleaned += 1
            else:
                remaining[reg_id] = entry

    threads_stories_redis.set_json(B2_TEMP_REGISTRY_KEY, remaining, ttl_seconds=7 * 86400)
    if cleaned > 0:
        console.print(f"[cyan]🧹 [B2 ORPHAN SWEEPER]:[/cyan] {cleaned} fail sementara B2 terdahulu dibersihkan.")
    return cleaned


# ==============================================================================
# 5. KONTEKS MASA MALAYSIA (MYT) & PALET VISUAL
# ==============================================================================
def get_dynamic_myt_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    wd = now.weekday()
    hour = now.hour

    if 5 <= hour < 12:
        period = "Pagi"
        badge = "SALAM PAGI MALAYSIA"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
        palette = {"bg_top": (26, 44, 72), "bg_bottom": (148, 86, 54), "accent": (255, 202, 112), "card_bg": (18, 28, 46)}
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        badge = "REHAT TENGAH HARI"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
        palette = {"bg_top": (16, 68, 84), "bg_bottom": (36, 120, 124), "accent": (124, 242, 216), "card_bg": (14, 38, 48)}
    elif 15 <= hour < 19:
        period = "Petang"
        badge = "SANTAI PETANG"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
        palette = {"bg_top": (52, 32, 76), "bg_bottom": (168, 74, 88), "accent": (255, 178, 140), "card_bg": (28, 20, 44)}
    elif 19 <= hour < 23:
        period = "Malam"
        badge = "MOOD MALAM"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
        palette = {"bg_top": (16, 22, 56), "bg_bottom": (66, 30, 106), "accent": (122, 208, 255), "card_bg": (14, 18, 38)}
    else:
        period = "Lewat Malam"
        badge = "LEWAT MALAM"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"
        palette = {"bg_top": (10, 14, 34), "bg_bottom": (28, 38, 72), "accent": (148, 188, 255), "card_bg": (10, 14, 26)}

    ts_display = f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | {now.strftime('%I:%M %p')} MYT"
    short_header = f"{days_bm[wd].upper()} • {now.day:02d} {months_bm[now.month - 1][:3].upper()} • {now.strftime('%I:%M %p')}"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "period": period,
        "badge": badge,
        "forbidden_regex": forbidden_re,
        "timestamp_display": ts_display,
        "short_header": short_header,
        "palette": palette,
    }


# ==============================================================================
# 6. PENARIK GAMBAR UNSPLASH + PENAPIS WAJAH OPENCV + VLM OCR 384PX (1-GAMBAR)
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


def analyze_single_image_384px(image_path: Path) -> str:
    """Piawaian VLM/OCR: 1 gambar pada satu masa pada saiz 384px dengan reset()."""
    if not image_path.exists():
        return ""
    try:
        with Image.open(image_path) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((OCR_IMAGE_MAX_SIZE, OCR_IMAGE_MAX_SIZE), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=80)
            b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

        raw_vlm = getattr(llm_engine, "vlm", None) or getattr(llm_engine, "llm", None)
        if raw_vlm is None or not hasattr(raw_vlm, "create_chat_completion"):
            return ""
        if hasattr(raw_vlm, "reset"):
            raw_vlm.reset()

        resp: Any = raw_vlm.create_chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": "Periksa 1 gambar (384px) ini dan nyatakan objek utama serta sebarang teks OCR jika ada dalam 1 ayat ringkas.",
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                        {"type": "text", "text": "Nyatakan objek utama dalam gambar ini dalam 1 ayat pendek."},
                    ],
                },
            ],
            temperature=0.30,
            top_p=0.80,
            top_k=25,
            repeat_penalty=1.15,
            max_tokens=60,
        )
        obs = str(resp["choices"][0]["message"]["content"] or "")
        obs = re.sub(r"<think>.*?</think>", "", obs, flags=re.DOTALL | re.IGNORECASE).strip()
        return obs[:120]
    except Exception:
        return ""


def fetch_clean_unsplash_photo(
    topic_obj: Dict[str, Any],
    work_dir: Path,
    used_photo_ids: Set[str],
) -> Tuple[Optional[Dict[str, Any]], str]:
    cat_choices: List[str] = list(topic_obj.get("unsplash_categories") or ["UNSPLASH_NATURE_SERENITY"])
    chosen_cat = random.choice(cat_choices)
    cat_info = UNSPLASH_CURATED_CATEGORIES.get(chosen_cat) or UNSPLASH_CURATED_CATEGORIES["UNSPLASH_NATURE_SERENITY"]
    chosen_q = random.choice(cat_info["queries"])

    try:
        pkg = fetch_and_prepare_unsplash_photos(
            work_dir=work_dir / "unsplash_bg",
            desired_count=2,
            custom_query=chosen_q,
            force_gaming_promo=False,
            use_ai_keywords=False,
        )
    except Exception as exc:
        console.print(f"[yellow]⚠️ Gagal tarik foto Unsplash ({exc}). Beralih ke kad grafik...[/yellow]")
        return None, chosen_q

    candidates: List[Dict[str, Any]] = list(pkg.get("photos") or [])
    reserve_pool: List[Dict[str, Any]] = list(pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pkg.get("seen_ids") or []) if i)

    for _ in range(3):
        for ph in candidates:
            pid = str(ph.get("id", ""))
            local_p = Path(ph["local_path"])
            if not local_p.exists() or (pid and pid in used_photo_ids):
                continue
            if _detect_front_face_opencv(local_p):
                continue
            vlm_obs = analyze_single_image_384px(local_p)
            if vlm_obs:
                ph["vlm_384px_note"] = vlm_obs
            return ph, chosen_q

        if not reserve_pool:
            break
        candidates, reserve_pool = download_and_prepare_reserve_photos(
            reserve_candidates=reserve_pool,
            work_dir=work_dir / "unsplash_bg",
            needed_count=2,
            seen_batch_sha256=seen_shas,
            existing_ids=seen_ids,
        )

    return None, chosen_q


# ==============================================================================
# 7. PENJANA NARATIF STATELESS MODEL 4B + KOMEN BEBENANG (60% INTERAKSI / 40% SHOPEE)
# ==============================================================================
def _invoke_stateless_llm(system_prompt: str, user_prompt: str, mood: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    temp = float(mood["temperature"])
    top_p = float(mood["top_p"])
    top_k = int(mood["top_k"])
    rep_pen = float(mood["repeat_penalty"])

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    raw_llm = getattr(llm_engine, "llm", None) or getattr(llm_engine, "model", None)
    if raw_llm is None and hasattr(llm_engine, "_ensure_loaded"):
        try:
            llm_engine._ensure_loaded()
            raw_llm = getattr(llm_engine, "llm", None) or getattr(llm_engine, "model", None)
        except Exception:
            raw_llm = None

    if raw_llm is not None and hasattr(raw_llm, "create_chat_completion"):
        if hasattr(raw_llm, "reset"):
            raw_llm.reset()
        resp: Any = raw_llm.create_chat_completion(
            messages=messages,
            temperature=temp,
            top_p=top_p,
            top_k=top_k,
            repeat_penalty=rep_pen,
            max_tokens=200,
        )
        raw_text = str(resp["choices"][0]["message"]["content"] or "")
        usage = resp.get("usage") or {}
        comp_tokens = int(usage.get("completion_tokens") or max(1, len(raw_text) // 4))
        elapsed = round(time.perf_counter() - t0, 2)
        return {
            "raw_text": raw_text,
            "elapsed_sec": elapsed,
            "tok_per_sec": round(comp_tokens / max(0.01, elapsed), 1),
        }

    sig = inspect.signature(llm_engine.generate_chat)
    kwargs: Dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "temperature": temp,
        "max_tokens": 200,
    }
    if "top_p" in sig.parameters:
        kwargs["top_p"] = top_p
    if "top_k" in sig.parameters:
        kwargs["top_k"] = top_k
    if "repeat_penalty" in sig.parameters:
        kwargs["repeat_penalty"] = rep_pen
    return llm_engine.generate_chat(**kwargs)


def _clean_bm_narrative(raw_text: str, self_ref: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    text = clean_and_scrub_bm_story(text, max_chars=360)
    text = re.sub(r"^(?:story|nota|kapsyen|status|hasil|output|admin|min)[,\s:!]+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^(?:halo\s+|hai\s+)?geng[,!.\s]+", "", text, flags=re.IGNORECASE).strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]

    for pattern, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    # Hanya tukar kata ganti diri berdiri sendiri 'aku' / 'saya' kepada 'admin' atau 'min'
    text = re.sub(r"\b(aku|saya)\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)
    text = re.sub(r"#\w+", "", text)
    # Buang emoji dari output LLM (templat emoji dimasukkan 100% oleh kod Python)
    text = re.sub(r"[^\x20-\x7E]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _has_weird_or_illogical_phrasing(text: str) -> bool:
    low = text.lower()
    for pat in WEIRD_PHRASE_PATTERNS:
        if re.search(pat, low):
            return True
    return False


def _is_grammatically_complete_sentence(sentence: str) -> bool:
    s = sentence.strip()
    if len(s) < CARD_TEXT_MIN_CHARS or len(s) > CARD_TEXT_MAX_CHARS:
        return False
    if s[-1] not in ".!?":
        return False
    words = re.findall(r"[A-Za-z0-9'-]+", s[:-1].lower())
    if len(words) < 6:
        return False
    if words[-1] in DANGLING_END_WORDS:
        return False
    return True


def _extract_complete_card_quote(narrative: str) -> Optional[str]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", narrative.strip()) if s.strip()]
    if not sentences:
        return None

    first = sentences[0]
    if _is_grammatically_complete_sentence(first):
        if len(first) < 90 and len(sentences) > 1:
            combined = f"{first} {sentences[1]}"
            if _is_grammatically_complete_sentence(combined):
                return combined
        return first

    if len(sentences) > 1 and _is_grammatically_complete_sentence(sentences[1]):
        return sentences[1]

    return None


def _build_thread_first_reply(
    category: str,
    brain: ThreadsStoriesBrain,
    recent_promo_codes: List[str],
) -> Tuple[str, str, str]:
    """
    Membina komen pertama gaya bebenang mengikut nisbah:
    - 40% dengan link produk Shopee (bergilir 10 produk dari ps2_shopee_products.db RO)
    - 60% interaksi biasa tanpa link produk
    Memulangkan: (reply_text, reply_mode, shopee_product_code)
    """
    use_shopee_promo = random.random() < SHOPEE_PROMO_RATIO
    if use_shopee_promo:
        prod = brain.select_fair_shopee_product(exclude_codes=recent_promo_codes[:4])
        if prod is not None:
            p_code = str(prod["product_code"])
            cta_raw = str(prod.get("cta_comment_template") or "").strip()
            s_url = str(prod.get("shopee_url") or "").strip()
            cta_clean = re.sub(r"\bgeng\b", "korang", cta_raw, flags=re.IGNORECASE)
            if s_url and s_url not in cta_clean:
                cta_clean = f"{cta_clean}\n👉 {s_url}"
            reply_text = f"🕹️ Sambil layan nostalgia era 2000-an, {cta_clean}"
            if len(reply_text) > THREADS_SAFE_MAX_CHARS:
                reply_text = f"🕹️ {cta_clean}"[:THREADS_HARD_API_LIMIT]
            return reply_text, "SHOPEE_PROMO_40", p_code

    pool = CATEGORY_THREAD_REPLIES.get(category) or DEFAULT_THREAD_REPLIES
    return random.choice(pool), "ORGANIC_INTERACTION_60", ""


def _format_caption_with_code_emoji_template(
    narrative_text: str,
    category: str,
    music_info: Dict[str, Any],
    photog_name: str,
    topic_tag: str,
) -> str:
    pool = CATEGORY_EMOJI_TEMPLATES.get(category) or DEFAULT_EMOJI_TEMPLATES
    em_open, em_mid, em_end = random.choice(pool)

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", narrative_text.strip()) if s.strip()]
    if len(sentences) >= 2:
        first_part = sentences[0]
        rest_part = " ".join(sentences[1:])
        styled_story = f"{em_open} {first_part}\n\n{em_mid} {rest_part} {em_end}"
    else:
        styled_story = f"{em_open} {narrative_text} {em_end}"

    music_line = f"🎵 {music_info['title']} • {music_info['music_mood']}"
    credit_line = f"📸 Foto: {photog_name} / Unsplash" if photog_name else ""

    footer_lines = [music_line]
    if credit_line:
        footer_lines.append(credit_line)
    footer_lines.append(topic_tag)
    footer_block = "\n".join(footer_lines)

    full_caption = f"{styled_story}\n\n{footer_block}"
    if len(full_caption) <= THREADS_SAFE_MAX_CHARS:
        return full_caption

    compact_caption = f"{em_open} {narrative_text} {em_end}\n\n{footer_block}"
    if len(compact_caption) <= THREADS_HARD_API_LIMIT:
        return compact_caption

    return f"{em_open} {narrative_text} {em_end}\n\n{music_line}\n{topic_tag}"[:THREADS_HARD_API_LIMIT]


def generate_threads_story_content(
    visual_style: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    chosen_mood: Dict[str, Any],
    brain: ThreadsStoriesBrain,
    recent_promo_codes: List[str],
) -> Tuple[str, str, str, str, str, str, Dict[str, Any]]:
    photog_name = str(bg_photo.get("photographer_name") or "").strip() if bg_photo is not None else ""
    topic_tag = topic_obj.get("topic_tag", "#PS2Malaysia")

    reply_prompt, reply_mode, promo_code = _build_thread_first_reply(
        category=topic_obj["category"],
        brain=brain,
        recent_promo_codes=recent_promo_codes,
    )

    if visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        em_open, em_mid, em_end = random.choice(CATEGORY_EMOJI_TEMPLATES["UNDIAN_THREADS"])
        q_text = versus_obj["question"]
        q_hash = hashlib.sha256(q_text.lower().encode("utf-8")).hexdigest()
        post_caption = (
            f"{em_open} {q_text}\n"
            f"🅰️ {versus_obj['option_a']}  |  🅱️ {versus_obj['option_b']}\n\n"
            f"{em_mid} {versus_obj['hook']} Korang team A atau B? Tinggalkan pilihan kat ruangan balas bawah! {em_end}\n\n"
            f"🎵 {music_info['title']} • {music_info['music_mood']}\n"
            f"{topic_tag}"
        )[:THREADS_SAFE_MAX_CHARS]
        return q_text, post_caption, reply_prompt, reply_mode, promo_code, q_hash, {
            "source": "VERSUS_POLL",
            "mood_id": chosen_mood["mood_id"],
            "caption_chars": len(post_caption),
            "reply_mode": reply_mode,
            "shopee_product_code": promo_code,
        }

    self_ref = random.choice(["admin", "min"])

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berumur 35 tahun yang santai, matang, dan bercakap secara semula jadi.\n"
        f"MOOD ({chosen_mood['label']}): {chosen_mood['instruction']}\n\n"
        "CONTOH AYAT BAHASA MELAYU MALAYSIA YANG LOGIK & BERSAHAJA:\n"
        "Contoh 1: \"Lepas seharian menghadap kerja, dapat duduk rehat sambil pekena kopi panas kat kedai memang terus rasa lega kepala. Kadang-kadang benda ringkas macam ni pun sudah cukup untuk pulihkan semula tenaga.\"\n"
        "Contoh 2: \"Zaman balik sekolah tahun 2000-an dulu, singgah kedai runcit beli jajan dengan kawan-kawan sudah cukup buat petang rasa meriah. Waktu tu fikiran langsung tak serabut macam sekarang.\"\n\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis TEPAT 2 ayat Bahasa Melayu Malaysia yang masuk akal dan mudah difahami (jumlah 180 hingga 280 aksara).\n"
        "2. Ayat PERTAMA mesti 75 hingga 135 aksara dan tamat dengan noktah (.).\n"
        "3. DILARANG bahasa puitis pelik, metafora melalut, atau perkara tidak logik.\n"
        "4. DILARANG perkataan 'aku', 'saya', atau perkataan Indonesia ('ayo', 'bisa', 'banget', 'nggak', 'yuk', 'kalian', 'seru', 'keren').\n"
        f"5. Sekarang waktu {cal_ctx['period']}; elakkan sapaan waktu yang bercanggah.\n"
        "6. SIFAR emoji, tanpa hashtag, dan tanpa URL."
    )
    user_prompt = (
        f"Topik Cerita: {topic_obj['prompt_angle']}\n"
        f"Fakta Latar: {topic_obj['facts']}\n\n"
        "Tulis 2 ayat cerita harian Bahasa Melayu Malaysia yang logik & santai (180 - 280 aksara, tanpa emoji):"
    )

    narrative_text = ""
    card_text = ""
    meta: Dict[str, Any] = {"source": "FALLBACK", "mood_id": chosen_mood["mood_id"]}

    for attempt in range(1, 6):
        inf = _invoke_stateless_llm(system_prompt=system_prompt, user_prompt=user_prompt, mood=chosen_mood)
        cleaned = _clean_bm_narrative(inf["raw_text"], self_ref=self_ref)

        if len(cleaned) > THREADS_NARRATIVE_MAX_CHARS:
            cut_zone = cleaned[:THREADS_NARRATIVE_MAX_CHARS]
            last_end = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
            if last_end >= THREADS_NARRATIVE_MIN_CHARS - 1:
                cleaned = cut_zone[: last_end + 1].strip()

        if THREADS_NARRATIVE_MIN_CHARS <= len(cleaned) <= THREADS_NARRATIVE_MAX_CHARS and cleaned[-1] in ".!?":
            low = cleaned.lower()
            if re.search(cal_ctx["forbidden_regex"], low):
                continue
            if _has_weird_or_illogical_phrasing(cleaned):
                continue

            candidate_card = _extract_complete_card_quote(cleaned)
            if not candidate_card:
                continue

            s_hash = hashlib.sha256(low.encode("utf-8")).hexdigest()
            is_redis_dup, _ = threads_stories_redis.is_duplicate_fingerprint(s_hash)
            if is_redis_dup:
                continue

            is_vec_dup, _, vec_shard = threads_stories_vector.check_semantic_duplicate(
                game_title=f"threads_story:{topic_obj['category']}",
                candidate_story=cleaned,
                similarity_threshold=VECTOR_SIMILARITY_THRESHOLD,
                exact_threshold=VECTOR_EXACT_THRESHOLD,
                exact_cooldown_days=REDIS_EXACT_COOLDOWN_DAYS,
                similar_cooldown_days=VECTOR_SIMILAR_COOLDOWN_DAYS,
                now_epoch=cal_ctx["now_epoch"],
            )
            if not is_vec_dup:
                narrative_text = cleaned
                card_text = candidate_card
                meta = {
                    "source": "LLM_STATELESS_5X",
                    "mood_id": chosen_mood["mood_id"],
                    "attempt": attempt,
                    "elapsed_sec": inf["elapsed_sec"],
                    "tok_per_sec": inf["tok_per_sec"],
                    "vector_shard": vec_shard,
                }
                break

    if not narrative_text or not card_text:
        card_text = (
            "Lepas seharian sibuk dengan urusan kerja, dapat duduk rehat sekejap memang terus rasa lega kepala."
        )
        narrative_text = (
            f"{card_text} Kadang-kadang kita cuma perlukan masa santai yang tenang sebelum sambung semula tugasan esok."
        )

    s_hash = hashlib.sha256(narrative_text.lower().encode("utf-8")).hexdigest()
    post_caption = _format_caption_with_code_emoji_template(
        narrative_text=narrative_text,
        category=topic_obj["category"],
        music_info=music_info,
        photog_name=photog_name,
        topic_tag=topic_tag,
    )

    meta["narrative_chars"] = len(narrative_text)
    meta["card_chars"] = len(card_text)
    meta["caption_chars"] = len(post_caption)
    meta["reply_mode"] = reply_mode
    meta["shopee_product_code"] = promo_code
    return card_text, post_caption, reply_prompt, reply_mode, promo_code, s_hash, meta


# ==============================================================================
# 8. PENJANA KAD VISUAL 1080x1920 & VIDEO MUZIK 15 SAAT (.MP4)
# ==============================================================================
def _load_font(size: int, bold: bool = False) -> Any:
    paths = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
        if bold
        else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
    )
    for fp in paths:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _create_gradient(width: int, height: int, top_rgb: Tuple[int, int, int], bot_rgb: Tuple[int, int, int]) -> Image.Image:
    base = Image.new("RGB", (width, height), top_rgb)
    draw = ImageDraw.Draw(base)
    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return base


def _prepare_photo_bg(photo_path: Path, palette: Dict[str, Tuple[int, int, int]]) -> Image.Image:
    with Image.open(photo_path) as raw_im:
        fitted = ImageOps.fit(raw_im.convert("RGB"), (STORY_WIDTH, STORY_HEIGHT), method=Image.Resampling.LANCZOS)

    base_rgba = fitted.convert("RGBA")
    tint = palette["card_bg"]
    grad = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(grad)
    for y in range(STORY_HEIGHT):
        norm = abs((y / max(1, STORY_HEIGHT - 1)) - 0.48) * 2.0
        alpha = min(215, int(110 + norm * 80))
        g_draw.line([(0, y), (STORY_WIDTH, y)], fill=(tint[0], tint[1], tint[2], alpha))

    comp = Image.alpha_composite(base_rgba, grad)
    glass = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glass)
    acc = palette["accent"]
    gl_draw.rounded_rectangle([(84, 345), (996, 1465)], radius=44, fill=(10, 14, 24, 184), outline=(acc[0], acc[1], acc[2], 235), width=4)
    return Image.alpha_composite(comp, glass).convert("RGB")


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    cx: int,
    start_y: int,
    wrap_chars: int,
    fill: Tuple[int, int, int],
    spacing: int = 18,
) -> int:
    curr_y = start_y
    for line in textwrap.wrap(text, width=wrap_chars):
        bbox = draw.textbbox((0, 0), line, font=font)
        w = int(bbox[2] - bbox[0])
        h = int(bbox[3] - bbox[1])
        draw.text((cx - (w // 2), curr_y), line, font=font, fill=fill)
        curr_y += h + spacing
    return curr_y


def render_story_card_png(
    out_png: Path,
    visual_style: str,
    card_text: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
) -> Path:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    pal = cal_ctx["palette"]
    accent: Tuple[int, int, int] = pal["accent"]
    card_bg: Tuple[int, int, int] = pal["card_bg"]

    is_photo = bool(visual_style == PHOTO_OVERLAY_STYLE and bg_photo is not None and Path(bg_photo["local_path"]).exists())
    if is_photo and bg_photo is not None:
        img = _prepare_photo_bg(Path(bg_photo["local_path"]), pal)
    elif visual_style == "STYLE_Y2K_CRT_CAPSULE":
        img = _create_gradient(STORY_WIDTH, STORY_HEIGHT, (10, 18, 48), (22, 46, 112))
    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        img = _create_gradient(STORY_WIDTH, STORY_HEIGHT, (18, 20, 36), (48, 34, 76))
    else:
        img = _create_gradient(STORY_WIDTH, STORY_HEIGHT, pal["bg_top"], pal["bg_bottom"])

    draw = ImageDraw.Draw(img)
    if not is_photo:
        for y in range(0, STORY_HEIGHT, 8):
            draw.line([(0, y), (STORY_WIDTH, y)], fill=(12, 16, 28))

    font_pill = _load_font(26, bold=True)
    font_tag = _load_font(29, bold=True)
    font_header = _load_font(27, bold=False)
    font_credit = _load_font(25, bold=True)
    font_main = _load_font(46, bold=True)
    font_sub = _load_font(32, bold=False)
    font_vs = _load_font(42, bold=True)

    # Bar Masa & Salam MYT
    draw.rounded_rectangle([(84, 130), (996, 222)], radius=28, fill=card_bg, outline=accent, width=3)
    _draw_wrapped(draw, f"{cal_ctx['badge']}  •  {cal_ctx['short_header']}", font_pill, STORY_WIDTH // 2, 162, 54, accent)

    if is_photo and bg_photo is not None:
        cat_lbl = topic_obj["category"].replace("_", " ")
        _draw_wrapped(draw, f"LENSA SANTAI  •  {cat_lbl}", font_tag, STORY_WIDTH // 2, 400, 38, accent)
        _draw_wrapped(draw, f"MOOD LAGU: {music_info['music_mood']}", font_header, STORY_WIDTH // 2, 446, 44, (205, 225, 250))
        draw.line([(230, 496), (850, 496)], fill=accent, width=3)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 565, 26, (255, 255, 255), spacing=20)
        _draw_wrapped(draw, f"Lagu: {music_info['title']}", font_sub, STORY_WIDTH // 2, 1265, 38, accent)
        _draw_wrapped(draw, music_info["vibe"], font_header, STORY_WIDTH // 2, 1315, 46, (220, 232, 248))

        photog = str(bg_photo.get("photographer_name") or "Unsplash Creator").strip()
        draw.rounded_rectangle([(190, 1495), (890, 1558)], radius=22, fill=(10, 14, 24), outline=accent, width=2)
        _draw_wrapped(draw, f"Foto Latar: {photog} / Unsplash", font_credit, STORY_WIDTH // 2, 1512, 46, (255, 255, 255))

    elif visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        draw.rounded_rectangle([(84, 320), (996, 1480)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_wrapped(draw, "PILIH MANA SATU?  •  THREADS POLL", font_tag, STORY_WIDTH // 2, 380, 38, accent)
        _draw_wrapped(draw, versus_obj["question"], font_main, STORY_WIDTH // 2, 465, 26, (255, 255, 255), spacing=18)

        draw.rounded_rectangle([(144, 735), (936, 915)], radius=32, fill=(36, 52, 92), outline=accent, width=3)
        _draw_wrapped(draw, f"A :  {versus_obj['option_a']}", font_vs, STORY_WIDTH // 2, 798, 26, (255, 255, 255))

        _draw_wrapped(draw, "ATAU", font_tag, STORY_WIDTH // 2, 958, 12, accent)

        draw.rounded_rectangle([(144, 1025), (936, 1205)], radius=32, fill=(58, 36, 86), outline=accent, width=3)
        _draw_wrapped(draw, f"B :  {versus_obj['option_b']}", font_vs, STORY_WIDTH // 2, 1088, 26, (255, 255, 255))

        _draw_wrapped(draw, f"Vibe: {music_info['vibe']}", font_header, STORY_WIDTH // 2, 1295, 46, (215, 228, 245))
        _draw_wrapped(draw, "Balas post ni & komen A atau B!", font_sub, STORY_WIDTH // 2, 1365, 38, accent)

    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        draw.rounded_rectangle([(84, 320), (996, 1480)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_wrapped(draw, f"NOW PLAYING  •  {music_info['music_mood']}", font_tag, STORY_WIDTH // 2, 385, 38, accent)

        bpm_val = float(music_info.get("bpm") or 96.0)
        bar_count, bar_w, gap = 22, 18, 14
        start_bx = (STORY_WIDTH - (bar_count * (bar_w + gap) - gap)) // 2
        for i in range(bar_count):
            bar_h = 36 + int(abs(((i * 37 + int(bpm_val)) % 130) - 65) * 2.1)
            bx1 = start_bx + i * (bar_w + gap)
            draw.rounded_rectangle([(bx1, 635 - bar_h), (bx1 + bar_w, 635)], radius=8, fill=accent if i % 2 == 0 else (225, 235, 255))

        _draw_wrapped(draw, f"Lagu: {music_info['title'].upper()[:30]}", font_sub, STORY_WIDTH // 2, 675, 38, accent)
        _draw_wrapped(draw, music_info["vibe"], font_header, STORY_WIDTH // 2, 725, 46, (205, 225, 250))
        _draw_wrapped(draw, f"\"{card_text}\"", font_main, STORY_WIDTH // 2, 825, 26, (255, 255, 255), spacing=20)

    else:
        draw.rounded_rectangle([(84, 330), (996, 1470)], radius=44, fill=card_bg, outline=accent, width=4)
        cat_lbl = topic_obj["category"].replace("_", " ")
        _draw_wrapped(draw, f"NOTA SANTAI  •  {cat_lbl}", font_tag, STORY_WIDTH // 2, 395, 38, accent)
        _draw_wrapped(draw, f"MOOD LAGU: {music_info['music_mood']}", font_header, STORY_WIDTH // 2, 442, 44, (205, 225, 250))
        draw.line([(230, 492), (850, 492)], fill=accent, width=3)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 570, 26, (255, 255, 255), spacing=20)
        _draw_wrapped(draw, f"Lagu: {music_info['title']}", font_sub, STORY_WIDTH // 2, 1295, 38, accent)
        _draw_wrapped(draw, music_info["vibe"], font_header, STORY_WIDTH // 2, 1345, 46, (215, 228, 245))

    # Penunjuk Visual Komen Bebenang (1/2) & Footer Rasmi
    draw.rounded_rectangle([(150, 1592), (930, 1654)], radius=24, fill=card_bg, outline=accent, width=2)
    _draw_wrapped(
        draw,
        ">> SAMBUNG SEMBANG KAT KOMEN BAWAH (1/2) <<",
        font_pill,
        STORY_WIDTH // 2,
        1609,
        52,
        accent,
    )
    _draw_wrapped(draw, "THREADS STORY 24-JAM  •  @PS2RETRO.MY", font_header, STORY_WIDTH // 2, 1682, 46, (210, 220, 240))
    img.save(out_png, format="PNG")
    return out_png


def render_15s_story_mp4(card_png: Path, out_mp4: Path, music_info: Dict[str, Any]) -> Path:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = _resolve_ffmpeg()
    audio_path = Path(str(music_info.get("file_path") or ""))
    start_sec = max(0.0, float(music_info.get("clip_start_sec") or 0.0))

    if audio_path.exists() and audio_path.is_file():
        for offset in ([start_sec, 0.0] if start_sec > 0 else [0.0]):
            cmd = [
                ffmpeg_exe, "-y",
                "-loop", "1", "-framerate", "24", "-i", str(card_png),
                "-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", str(audio_path),
                "-t", f"{STORY_DURATION_SEC:.2f}",
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "24",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-shortest",
                "-movflags", "+faststart",
                str(out_mp4),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 10_000:
                return out_mp4

    silent_cmd = [
        ffmpeg_exe, "-y",
        "-loop", "1", "-framerate", "24", "-i", str(card_png),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", f"{STORY_DURATION_SEC:.2f}",
        "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "24",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
        str(out_mp4),
    ]
    res_s = subprocess.run(silent_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res_s.returncode != 0 or not out_mp4.exists():
        raise RuntimeError(f"FFmpeg gagal menjana video Story Threads: {res_s.stderr[-250:]}")
    return out_mp4


# ==============================================================================
# 9. KLIEN THREADS GRAPH API (TERBIT VIDEO + KOMEN BEBENANG + AUTO-PADAM 24 JAM)
# ==============================================================================
class ThreadsStoryPublisher:
    def __init__(self, creds: Any) -> None:
        self.user_id: str = str(creds.user_id).strip()
        self.access_token: str = str(creds.access_token).strip()
        self.username: str = str(creds.username).strip()

    def _delete_single_media(self, media_id: str) -> bool:
        if not media_id:
            return True
        try:
            resp = requests.delete(
                f"{THREADS_GRAPH_BASE}/{media_id}",
                params={"access_token": self.access_token},
                timeout=25,
            )
            return resp.status_code in (200, 404)
        except Exception:
            return False

    def _check_media_engagement(self, media_id: str) -> Tuple[bool, int, str]:
        likes = replies = reposts = quotes = 0
        try:
            ins_resp = requests.get(
                f"{THREADS_GRAPH_BASE}/{media_id}/threads_insights",
                params={
                    "metric": "likes,replies,reposts,quotes",
                    "access_token": self.access_token,
                },
                timeout=20,
            )
            if ins_resp.status_code == 200:
                for item in ins_resp.json().get("data") or []:
                    name = str(item.get("name", ""))
                    vals = item.get("values") or []
                    val = int(vals[0].get("value", 0)) if vals else 0
                    if name == "likes":
                        likes = val
                    elif name == "replies":
                        replies = val
                    elif name == "reposts":
                        reposts = val
                    elif name == "quotes":
                        quotes = val
            elif ins_resp.status_code in (400, 404):
                err_msg = ins_resp.text.lower()
                if "does not exist" in err_msg or "unsupported get request" in err_msg:
                    return False, 0, "already_removed"
        except Exception:
            pass

        total = likes + replies + reposts + quotes
        summary = f"likes={likes},replies={replies},reposts={reposts},quotes={quotes}"
        return True, total, summary

    def cleanup_expired_24h_stories(
        self,
        brain: ThreadsStoriesBrain,
        now_epoch: int,
        now_iso: str,
        strict_delete_all_24h: bool = False,
    ) -> Tuple[int, int]:
        expired_rows = brain.get_expired_active_stories(now_epoch=now_epoch)
        if not expired_rows:
            return 0, 0

        deleted_count = 0
        preserved_count = 0

        for row in expired_rows:
            row_id = int(row["id"])
            media_id = str(row.get("threads_media_id") or "").strip()
            reply_id = str(row.get("threads_reply_id") or "").strip()

            exists, total_eng, summary = self._check_media_engagement(media_id)
            if exists and total_eng > 0 and not strict_delete_all_24h:
                brain.update_lifecycle_status(
                    row_id=row_id,
                    new_status="PRESERVED_ENGAGED",
                    checked_at_iso=now_iso,
                    engagement_summary=summary,
                )
                preserved_count += 1
                console.print(f"[green]🌟 Kekal di profil Threads (>24j ada interaksi: {summary}):[/green] {media_id}")
                continue

            if reply_id:
                self._delete_single_media(reply_id)
            del_ok = self._delete_single_media(media_id) if exists else True
            if del_ok:
                brain.update_lifecycle_status(
                    row_id=row_id,
                    new_status="DELETED_24H",
                    checked_at_iso=now_iso,
                    engagement_summary=summary if exists else "already_removed",
                )
                deleted_count += 1
                console.print(f"[cyan]🧹 Story Threads >24j dipadam automatik:[/cyan] {media_id}")

        return deleted_count, preserved_count

    def publish_video_story(
        self,
        video_url: str,
        caption: str,
        reply_text: str,
    ) -> Dict[str, str]:
        if len(caption) > THREADS_HARD_API_LIMIT:
            raise ValueError(f"Kapsyen Threads melebihi 500 aksara ({len(caption)}).")

        c_resp = requests.post(
            f"{THREADS_GRAPH_BASE}/{self.user_id}/threads",
            data={
                "media_type": "VIDEO",
                "video_url": video_url,
                "text": caption,
                "access_token": self.access_token,
            },
            timeout=30,
        )
        c_data = c_resp.json()
        if c_resp.status_code != 200 or "id" not in c_data:
            raise RuntimeError(f"Gagal cipta container video Threads ({c_resp.status_code}): {json.dumps(c_data)}")
        creation_id = str(c_data["id"])

        for _ in range(1, 24):
            time.sleep(4.0)
            st_resp = requests.get(
                f"{THREADS_GRAPH_BASE}/{creation_id}",
                params={"fields": "id,status,error_message", "access_token": self.access_token},
                timeout=20,
            )
            st_data = st_resp.json()
            status = str(st_data.get("status", "")).upper()
            if status == "FINISHED":
                break
            if status in {"ERROR", "EXPIRED"}:
                raise RuntimeError(f"Container video Threads gagal ({status}): {json.dumps(st_data)}")
        else:
            raise TimeoutError("Tamat masa menunggu pemprosesan video Threads.")

        p_resp = requests.post(
            f"{THREADS_GRAPH_BASE}/{self.user_id}/threads_publish",
            data={"creation_id": creation_id, "access_token": self.access_token},
            timeout=30,
        )
        p_data = p_resp.json()
        if p_resp.status_code != 200 or "id" not in p_data:
            raise RuntimeError(f"Gagal terbit Story Threads ({p_resp.status_code}): {json.dumps(p_data)}")
        media_id = str(p_data["id"])

        permalink = "-"
        lk_resp = requests.get(
            f"{THREADS_GRAPH_BASE}/{media_id}",
            params={"fields": "id,permalink", "access_token": self.access_token},
            timeout=20,
        )
        if lk_resp.status_code == 200:
            permalink = str(lk_resp.json().get("permalink") or "-")

        reply_media_id = ""
        if reply_text.strip():
            for _rep_try in range(1, 3):
                try:
                    time.sleep(2.5)
                    rc_resp = requests.post(
                        f"{THREADS_GRAPH_BASE}/{self.user_id}/threads",
                        data={
                            "media_type": "TEXT",
                            "text": reply_text.strip()[:THREADS_HARD_API_LIMIT],
                            "reply_to_id": media_id,
                            "access_token": self.access_token,
                        },
                        timeout=25,
                    )
                    rc_data = rc_resp.json()
                    if rc_resp.status_code == 200 and "id" in rc_data:
                        time.sleep(2.0)
                        rp_resp = requests.post(
                            f"{THREADS_GRAPH_BASE}/{self.user_id}/threads_publish",
                            data={"creation_id": str(rc_data["id"]), "access_token": self.access_token},
                            timeout=25,
                        )
                        if rp_resp.status_code == 200:
                            reply_media_id = str(rp_resp.json().get("id") or "")
                            break
                except Exception:
                    continue

        return {
            "media_id": media_id,
            "reply_id": reply_media_id,
            "permalink": permalink,
        }


# ==============================================================================
# 10. ORKESTRATOR UTAMA CLI (`T20`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="T20: Threads Story 24-Jam Bermuzik & Auto-Padam")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan kad & kapsyen tanpa pos ke Threads.")
    parser.add_argument("--cleanup-only", action="store_true", help="Jalankan pembersihan Story >24 jam sahaja.")
    parser.add_argument(
        "--style",
        type=str,
        default="auto",
        choices=["auto", "photo", "mood", "music", "versus", "retro"],
        help="Gaya kad visual Story.",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = threads_stories_redis.acquire_lock("t20_threads_story_post", ttl_seconds=480)
        if not lock_token:
            console.print("[yellow]⚠️ Proses T20 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return

    b2_temp_info: Optional[Dict[str, Any]] = None
    b2_reg_id: str = ""
    try:
        cal_ctx = get_dynamic_myt_context()
        brain = ThreadsStoriesBrain(THREADS_STORIES_DB_PATH)
        creds = load_threads_credentials(sync_gh_secret=False)
        pub = ThreadsStoryPublisher(creds=creds)

        console.print(
            Panel.fit(
                f"[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS STORY 24-JAM BERMUZIK (T20)[/bold cyan]\n"
                f"[dim]Akaun: @{creds.username} ({creds.source}) | {cal_ctx['timestamp_display']}[/dim]",
                border_style="cyan",
            )
        )

        # Langkah 0A: Sapu bersih fail sementara B2 terdahulu (Orphan Sweeper)
        if not args.dry_run:
            sweep_orphan_b2_temp_files()

        # Langkah 0B: Auto-Padam Story lama > 24 jam dari masa di-post
        deleted_24h = 0
        preserved_24h = 0
        if not args.dry_run:
            deleted_24h, preserved_24h = pub.cleanup_expired_24h_stories(
                brain=brain,
                now_epoch=cal_ctx["now_epoch"],
                now_iso=cal_ctx["now_iso"],
            )
            if deleted_24h or preserved_24h:
                console.print(
                    f"[bold cyan]🧹 Semakan 24-Jam Threads:[/bold cyan] {deleted_24h} dipadam | {preserved_24h} dikekalkan (ada interaksi)."
                )

        if args.cleanup_only:
            return

        recent = brain.get_recent_stories(limit=15)
        used_photo_ids = {str(r.get("unsplash_photo_id") or "") for r in recent if r.get("unsplash_photo_id")}
        recent_promo_codes = [str(r.get("shopee_product_code") or "") for r in recent if r.get("shopee_product_code")]

        # 1. Pilih Mood 4B secara bergilir
        last_mood = str(recent[0].get("mood_id") or "") if recent else ""
        avail_moods = [m for m in STORY_PERSONA_MOODS if m["mood_id"] != last_mood] or STORY_PERSONA_MOODS
        chosen_mood = random.choice(avail_moods)

        # 2. Pilih Gaya Visual (55% Foto Unsplash + Kredit / 45% Grafik Minimalis & Undian)
        style_map = {
            "photo": PHOTO_OVERLAY_STYLE,
            "mood": "STYLE_MOOD_ATMOSPHERE",
            "music": "STYLE_NOW_PLAYING_VIBE",
            "versus": "STYLE_COMMUNITY_VERSUS",
            "retro": "STYLE_Y2K_CRT_CAPSULE",
        }
        if args.style in style_map:
            chosen_style = style_map[args.style]
        else:
            if random.random() < 0.55:
                chosen_style = PHOTO_OVERLAY_STYLE
            else:
                last_style = str(recent[0].get("visual_style") or "") if recent else ""
                s_pool = [s for s in MINIMALIST_STORY_STYLES if s != last_style] or MINIMALIST_STORY_STYLES
                chosen_style = random.choice(s_pool)

        # 3. Pilih Topik Bebas (30 Tema) atau Undian Komuniti (24 Undian)
        recent_topics = {str(r.get("topic_id") or "") for r in recent[:10]}
        versus_obj: Optional[Dict[str, str]] = None

        if chosen_style == "STYLE_COMMUNITY_VERSUS":
            avail_vs = [v for v in VERSUS_POLL_TOPICS_24 if v["vs_id"] not in recent_topics] or VERSUS_POLL_TOPICS_24
            versus_obj = random.choice(avail_vs)
            topic_obj = {
                "topic_id": versus_obj["vs_id"],
                "category": "UNDIAN_THREADS",
                "topic_tag": "#PilihManaSatu",
                "prompt_angle": versus_obj["question"],
                "facts": versus_obj["hook"],
                "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
            }
        else:
            avail_t = [t for t in FREE_STORY_TOPICS_30 if t["topic_id"] not in recent_topics] or FREE_STORY_TOPICS_30
            topic_obj = random.choice(avail_t)

        # 4. Tarik Gambar Latar Unsplash + Kredit & Pilih Trek Muzik Adil (50% Awal / 50% Tengah)
        bg_photo: Optional[Dict[str, Any]] = None
        if chosen_style == PHOTO_OVERLAY_STYLE:
            bg_photo, _ = fetch_clean_unsplash_photo(topic_obj=topic_obj, work_dir=WORK_DIR, used_photo_ids=used_photo_ids)
            if bg_photo is None:
                chosen_style = "STYLE_MOOD_ATMOSPHERE"

        music_info = brain.pick_fair_music_track()

        # 5. Jana Naratif Logik + Templat Emoji + Komen Pertama (60% Interaksi / 40% Shopee)
        card_text, post_caption, reply_prompt, reply_mode, promo_code, story_hash, gen_meta = generate_threads_story_content(
            visual_style=chosen_style,
            topic_obj=topic_obj,
            versus_obj=versus_obj,
            bg_photo=bg_photo,
            music_info=music_info,
            cal_ctx=cal_ctx,
            chosen_mood=chosen_mood,
            brain=brain,
            recent_promo_codes=recent_promo_codes,
        )
        llm_engine.unload()

        # 6. Lukis Kad 1080x1920 & Cantum Video Muzik 15 Saat
        card_png = WORK_DIR / f"t20_card_{cal_ctx['now_epoch']}.png"
        out_mp4 = WORK_DIR / f"t20_story_{cal_ctx['now_epoch']}.mp4"
        render_story_card_png(
            out_png=card_png,
            visual_style=chosen_style,
            card_text=card_text,
            topic_obj=topic_obj,
            versus_obj=versus_obj,
            bg_photo=bg_photo,
            music_info=music_info,
            cal_ctx=cal_ctx,
        )
        render_15s_story_mp4(card_png=card_png, out_mp4=out_mp4, music_info=music_info)

        photog_name = str(bg_photo.get("photographer_name") or "").strip() if bg_photo is not None else ""
        mood_params = (
            f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']:.2f}, "
            f"top_p={chosen_mood['top_p']:.2f}, top_k={chosen_mood['top_k']}, "
            f"repeat_penalty={chosen_mood['repeat_penalty']:.2f})"
        )
        tbl = Table(title="Pratonton Threads Story 24-Jam Bermuzik (T20)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Mood Penalaan 4B", mood_params)
        tbl.add_row("Gaya Visual & Topik", f"{chosen_style} | {topic_obj['category']} ({topic_obj['topic_id']})")
        tbl.add_row(
            f"Muzik ({music_info.get('total_library_tracks', 0)} Koleksi)",
            f"{music_info['title']} ({music_info['music_mood']}) • {music_info.get('clip_start_mode', '0.0s')}\n"
            f"[dim]{music_info['vibe']}[/dim]",
        )
        if bg_photo is not None and photog_name:
            tbl.add_row("Kredit Unsplash", f"{photog_name} (ID: {bg_photo.get('id', '-')})")
        tbl.add_row("Teks Kad (1080x1920)", f"{card_text} ({len(card_text)} aksara — ayat lengkap)")
        tbl.add_row("Kapsyen Threads (1/2)", f"{post_caption}\n[dim]({len(post_caption)}/500 aksara)[/dim]")
        tbl.add_row(
            f"Komen Pertama (2/2) [{reply_mode}]",
            f"{reply_prompt}\n[dim]({len(reply_prompt)}/500 aksara | Produk: {promo_code or 'Tiada Link (Organik)'})[/dim]",
        )
        console.print(tbl)

        # 7. Muat Naik Sementara ke B2 Proxy -> Terbit ke Threads -> Padam Fail B2
        post_uid = f"t20_{cal_ctx['now_epoch']}_{story_hash[:10]}"
        pub_res = {"media_id": "DRY_RUN", "reply_id": "DRY_RUN_REPLY", "permalink": "DRY_RUN"}

        if not args.dry_run:
            with console.status("[bold cyan]Memuat naik video sementara ke B2 & menerbitkan bebenang ke Threads...[/bold cyan]"):
                up_ok, up_info, up_msg = b2_proxy.upload_file(
                    local_file=str(out_mp4),
                    remote_path=f"threads_stories_temp/{post_uid}.mp4",
                    register_in_ledger=False,
                )
                if not up_ok:
                    raise RuntimeError(f"Gagal muat naik video sementara ke B2 Proxy: {up_msg}")
                b2_temp_info = up_info
                b2_reg_id = register_temp_b2_file_in_redis(up_info)
                pub_res = pub.publish_video_story(
                    video_url=up_info["proxy_url"],
                    caption=post_caption,
                    reply_text=reply_prompt,
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT STORY + KOMEN BEBENANG KE THREADS![/bold green] "
                f"Permalink: [underline]{pub_res['permalink']}[/underline] | Reply ID: {pub_res['reply_id'] or '-'}"
            )

        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "visual_style": chosen_style,
            "mood_id": chosen_mood["mood_id"],
            "topic_category": topic_obj["category"],
            "topic_id": topic_obj["topic_id"],
            "card_text": card_text,
            "post_caption": post_caption,
            "reply_caption": reply_prompt,
            "reply_mode": reply_mode,
            "shopee_product_code": promo_code,
            "caption_chars": len(post_caption),
            "story_hash": story_hash,
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "music_duration_sec": music_info.get("duration_sec", 0.0),
            "music_start_sec": music_info.get("clip_start_sec", 0.0),
            "music_vibe": music_info["vibe"],
            "unsplash_photo_id": str(bg_photo["id"]) if bg_photo is not None else "",
            "unsplash_photographer": photog_name,
            "threads_media_id": pub_res["media_id"],
            "threads_reply_id": pub_res["reply_id"],
            "threads_permalink": pub_res["permalink"],
            "lifecycle_status": "ACTIVE_24H" if not args.dry_run else "DRY_RUN",
            "cleanup_stats": {"deleted_24h": deleted_24h, "preserved_engaged": preserved_24h},
            "gen_meta": gen_meta,
        }

        if not args.dry_run:
            brain.save_new_story(final_record)
            if promo_code:
                threads_stories_redis.increment_rotation_score("shopee_products_t20", promo_code)
            threads_stories_redis.mark_dedup_fingerprint(
                story_hash,
                post_uid=post_uid,
                ttl_seconds=REDIS_EXACT_COOLDOWN_DAYS * 86400,
            )
            try:
                threads_stories_vector.upsert_story_vector(
                    post_uid=post_uid,
                    game_title=f"threads_story:{topic_obj['category']}",
                    story_text=card_text,
                    extra_meta={"platform": "threads_story", "posted_epoch": cal_ctx["now_epoch"]},
                )
            except Exception:
                pass
            console.print("[bold green]✅ Rekod disimpan ke data/ps2_threads_stories_history.db (Auto-padam 24j aktif).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        if b2_temp_info is not None:
            try:
                del_ok, _ = b2_proxy.delete_file(
                    bucket_name=b2_temp_info["bucket_name"],
                    remote_path=b2_temp_info["file_path"],
                    acc_index=b2_temp_info.get("bucket_index"),
                )
                if del_ok and b2_reg_id:
                    unregister_temp_b2_file_in_redis(b2_reg_id)
            except Exception:
                pass
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        if lock_token:
            threads_stories_redis.release_lock("t20_threads_story_post", lock_token)


if __name__ == "__main__":
    main()
