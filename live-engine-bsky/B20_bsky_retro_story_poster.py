#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - BLUESKY STORY 24-JAM BERMUZIK & AUTO-CLEANUP (B20)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B20_bsky_retro_story_poster.py
#
# FUNGSI UTAMA:
# 1. Story Visual 1080x1920 + Muzik 15 Saat (.mp4):
#    - Menggilirkan kesemua 200+ trek lagu dalam `assets/music/` secara adil
#      tanpa ulangan (>3 bulan) melalui rekod `data/ps2_bsky_stories_history.db`.
#    - Mod Hibrid 50% Kad Foto Unsplash Bertindih (`X18` + penapis wajah OpenCV)
#      dan 50% Kad Grafik Minimalis / Undian "Pilih Mana Satu? (A vs B)".
# 2. Topik Bebas, Hidup & Pelbagai (30 Tema + 24 Undian Interaktif):
#    - Merangkumi kopi/teh tarik, hujan & cuaca Malaysia, lepas kerja, lepak
#      mamak, balik kampung, zaman sekolah era 2000-an, muzik terapi jiwa,
#      refleksi dewasa, jenaka harian, dan sedikit sentuhan nostalgia retro.
# 3. Auto-Padam Selepas 24 Jam (Dengan Pengecualian Interaksi Pengikut):
#    - Menyemak semua Story `ACTIVE_24H` yang melebihi 24 jam.
#    - Jika ada balasan, suka, atau repost (`engagement > 0`), status ditukar
#      kepada `PRESERVED_ENGAGED` dan dikekalkan di profil.
#    - Jika sifar interaksi selepas 24 jam, rekod dipadam automatik melalui
#      `com.atproto.repo.deleteRecord` (`DELETED_24H`) supaya profil sentiasa kemas.
# ==============================================================================

import argparse
import hashlib
import importlib
import inspect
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
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS DARI live-engine-01 (TANPA MENULIS KE .DB LAIN)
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
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")

# Nyahaktifkan sebarang penulisan log ke ps2n_ledger_001.db supaya 100% terasing
_ledger_obj: Any = getattr(_ledger_mod, "ledger_db", None)
if _ledger_obj is not None:
    if hasattr(_ledger_obj, "record_account_activity"):
        _ledger_obj.record_account_activity = lambda *a, **kw: None
    if hasattr(_ledger_obj, "record_unsplash_usage"):
        _ledger_obj.record_unsplash_usage = lambda *a, **kw: None

PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")

bsky_stories_redis = PS2RedisShardedManager(namespace="ps2n_bsky_stories")
bsky_stories_vector = PS2VectorShardedManager(namespace="ps2n_bsky_stories")

# ==============================================================================
# KONFIGURASI BLUESKY STORY 24-JAM & LALUAN FAIL
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "b20_bsky_story_run"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Satu-satunya fail pangkalan data Baca & Tulis untuk B20
BSKY_STORIES_DB_PATH: Path = DATA_DIR / "ps2_bsky_stories_history.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "b20_last_bsky_story.json"

BSKY_PDS_DEFAULT: str = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_VIDEO_SERVICE: str = "https://video.bsky.app"
BSKY_HANDLE: str = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
BSKY_APP_PASSWORD: str = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()

STORY_DURATION_SEC: float = 15.0
STORY_WIDTH: int = 1080
STORY_HEIGHT: int = 1920
STORY_EXPIRY_SECONDS: int = 24 * 3600  # 24 jam

CARD_TEXT_MIN_CHARS: int = 75
CARD_TEXT_MAX_CHARS: int = 130
BSKY_SAFE_MAX_GRAPHEMES: int = 285
BSKY_HARD_PROTOCOL_LIMIT: int = 300

MINIMALIST_STORY_STYLES: List[str] = [
    "STYLE_MOOD_ATMOSPHERE",
    "STYLE_NOW_PLAYING_VIBE",
    "STYLE_COMMUNITY_VERSUS",
    "STYLE_Y2K_CRT_CAPSULE",
]
PHOTO_OVERLAY_STYLE: str = "STYLE_PHOTO_OVERLAY_STORY"

TEMPLATE_EMOJI_PAIRS: List[Tuple[str, str]] = [
    ("☕", "✨"),
    ("🌧️", "🎧"),
    ("🎶", "🌙"),
    ("🚗", "🌅"),
    ("🍜", "😋"),
    ("🕹️", "💫"),
    ("🌿", "🍃"),
    ("💬", "🔥"),
]

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK MODEL 4B (STATELESS)
# ==============================================================================
STORY_PERSONA_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_SANTAI",
        "label": "Mood 1 :: Nota Ringkas & Bersahaja",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": "Tulis satu nota harian yang ringkas, bersahaja, dan terus ke maksud tanpa bunga bahasa panjang.",
    },
    {
        "mood_id": "M2_REFLEKSI_HARIAN",
        "label": "Mood 2 :: Refleksi Hidup & Ketenangan",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": "Gaya renungan matang lelaki Malaysia berusia 35 tahun tentang nikmat rehat, ketenangan minda, dan syukur dengan detik kecil hari ini.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Mesra & Pancing Komen",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": "Gaya borak santai macam kawan lama di kedai kopi yang suka tanya khabar atau tabiat harian pembaca.",
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP",
        "label": "Mood 4 :: Nostalgia Zaman Sekolah & 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": "Gaya penceritaan hidup yang menggamit kenangan zaman remaja, sekolah, lepak bersama kawan, dan suasana era 2000-an di Malaysia.",
    },
]

# ==============================================================================
# 2. TIGA PULUH (30) TEMA BEBAS & HIDUP (GAYA HIDUP, MUZIK, MAKANAN & RETRO)
# ==============================================================================
FREE_STORY_TOPICS_30: List[Dict[str, Any]] = [
    {
        "topic_id": "LIFE_KOPI_REHAT",
        "category": "GAYA_HIDUP_SANTAI",
        "hashtags": "#KopiMalaysia #SantaiSekejap #Story24Jam",
        "prompt_angle": "Nikmat secawan kopi panas atau teh tarik kaw waktu rehat untuk segarkan semula kepala yang penat.",
        "facts": "Secawan kopi panas atau teh tarik di kedai kopi tempatan sering menjadi terapi ringkas di tengah kesibukan kerja.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_HUJAN_TENANG",
        "category": "SUASANA_CUACA",
        "hashtags": "#HujanMalaysia #MoodTenang #Story24Jam",
        "prompt_angle": "Suasana hujan renyai di luar rumah yang menyejukkan udara dan buat fikiran rasa damai.",
        "facts": "Bunyi hujan turun memberikan ketenangan semula jadi dan membuatkan suasana rehat terasa lebih nyaman.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_RAINY_NIGHT_MOOD", "UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_LEPAS_KERJA",
        "category": "TERAPI_MINDA",
        "hashtags": "#LepasKerja #RehatMinda #SantaiMalaysia",
        "prompt_angle": "Perasaan lega bila tamat waktu kerja, sampai rumah dan dapat duduk rehat tanpa fikir tugasan.",
        "facts": "Selepas seharian bekerja keras, ruang rehat yang tenang di rumah sangat penting untuk memulihkan tenaga.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "LIFE_PORT_MAMAK",
        "category": "BUDAYA_LEPAK",
        "hashtags": "#LepakMamak #GengMalaysia #CeritaKita",
        "prompt_angle": "Budaya lepak kedai mamak di Malaysia—order air segelas tapi bersembang macam-macam cerita sampai tak sedar masa.",
        "facts": "Kedai mamak menjadi tempat pertemuan paling santai untuk bertanya khabar kawan lama dan berkongsi cerita.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_BALIK_KAMPUNG",
        "category": "PERJALANAN_TENANG",
        "hashtags": "#BalikKampung #SuasanaDesa #Malaysia",
        "prompt_angle": "Suasana memandu santai pulang ke kampung halaman sambil ditemani lagu-lagu lama di radio kereta.",
        "facts": "Perjalanan pulang ke kampung sentiasa membawa rasa teruja dan mengubat rindu kepada suasana tenang desa.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_JUADAH_RINGKAS",
        "category": "SELERA_MALAYSIA",
        "hashtags": "#MakanMalaysia #SeleraKita #Santai",
        "prompt_angle": "Juadah ringkas macam nasi lemak bungkus atau roti canai garing tetap juara bila perut berbunyi.",
        "facts": "Makanan tempatan yang ringkas sering membangkitkan selera dan kenangan zaman membesar di Malaysia.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_MEMORI_SEKOLAH",
        "category": "KENANGAN_ZAMAN_DULU",
        "hashtags": "#ZamanSekolah #Nostalgia2000an #Kenangan",
        "prompt_angle": "Mengimbau zaman balik sekolah tahun 2000-an—singgah kedai runcit beli jajan dan lepak tanpa stres dewasa.",
        "facts": "Zaman persekolahan tahun 2000-an penuh dengan kenangan ringkas bersama rakan sebaya sebelum komitmen kerja bermula.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_KASET_WINAMP_2000",
        "category": "BUDAYA_ERA_2000",
        "hashtags": "#Era2000an #Nostalgia #MuzikLama",
        "prompt_angle": "Zaman bakar lagu masuk CD-R, susun playlist Winamp, dan tulis lirik lagu kegemaran dalam buku nota.",
        "facts": "Sebelum zaman penstriman moden, mengumpul lagu dalam kaset dan CD-R adalah kepuasan tersendiri bagi anak muda era 2000-an.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "LIFE_KAWAN_LAMA",
        "category": "PERSAHABATAN",
        "hashtags": "#KawanLama #Sahabat #CeritaHidup",
        "prompt_angle": "Bila umur makin meningkat, makin jarang berjumpa kawan lama tapi sekali bersembang tetap mesra macam dulu.",
        "facts": "Persahabatan sejati tidak luntur walaupun masing-masing sibuk dengan kerjaya dan keluarga sendiri.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_SEMANGAT_HARIAN",
        "category": "MOTIVASI_HARIAN",
        "hashtags": "#SemangatBaru #TenangSaja #Malaysia",
        "prompt_angle": "Pesan ringkas supaya melangkah tenang hari ini, selesaikan satu urusan pada satu masa tanpa terburu-buru.",
        "facts": "Ketenangan dalam merancang tugasan harian membantu kita kekal fokus dan tidak mudah tertekan.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_KETENANGAN_MALAM",
        "category": "SUASANA_MALAM",
        "hashtags": "#MalamTenang #SantaiMalam #ChillVibes",
        "prompt_angle": "Suasana malam yang sunyi bila jalan raya mulai lengang dan fikiran boleh berehat seketika.",
        "facts": "Waktu malam yang sunyi memberi ruang terbaik untuk berehat dan menenangkan fikiran sebelum hari esok.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_CYBER_NEON_CITY", "UNSPLASH_RAINY_NIGHT_MOOD"],
    },
    {
        "topic_id": "LIFE_HUJUNG_MINGGU",
        "category": "HUJUNG_MINGGU",
        "hashtags": "#HujungMinggu #SantaiRumah #Malaysia",
        "prompt_angle": "Suasana hujung minggu di Malaysia—sama ada keluar cari makan bersama keluarga atau rehat penuh di rumah.",
        "facts": "Hujung minggu menjadi masa berkualiti untuk berehat daripada jadual kerja harian.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_RUANG_HOBI",
        "category": "TERAPI_HOBI",
        "hashtags": "#SudutHobi #TerapiMinda #Santai",
        "prompt_angle": "Pentingnya ada satu sudut hobi kecil di rumah sebagai tempat melepaskan penat selepas seharian bekerja.",
        "facts": "Meluangkan masa sekejap untuk hobi kegemaran membantu menyegarkan semula emosi dan kreativiti diri.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "MUSIC_THERAPY_CHILL",
        "category": "ALUNAN_MUZIK",
        "hashtags": "#MuzikSantai #ChillBeats #Story24Jam",
        "prompt_angle": "Kuasa muzik latar yang mampu menukar mood serabut menjadi tenang dalam masa beberapa minit sahaja.",
        "facts": "Alunan muzik instrumental membantu meredakan tekanan dan mencipta suasana santai di ruang rehat.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "MUSIC_LAGU_ERA_2000",
        "category": "NOSTALGIA_MUZIK",
        "hashtags": "#Lagu2000an #NostalgiaMuzik #Malaysia",
        "prompt_angle": "Lagu-lagu era 2000-an punya aura tersendiri—sekali dengar terus terbayang zaman remaja dulu.",
        "facts": "Muzik era 2000-an kekal malar segar dan sering menggamit memori indah zaman sekolah dan kolej.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "LIFE_SINGGAH_RNR",
        "category": "PERJALANAN_SANTAI",
        "hashtags": "#JalanJauh #SinggahRnR #Malaysia",
        "prompt_angle": "Nikmat berhenti sekejap di R&R waktu perjalanan jauh—regangkan badan, hirup udara segar dan pekena kopi.",
        "facts": "Berhenti rehat sebentar ketika memandu jauh membantu menyegarkan mata dan menjadikan perjalanan lebih selamat.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_BANGUN_AWAL",
        "category": "PAGI_MALAYSIA",
        "hashtags": "#UdaraSegar #TenangPagi #Malaysia",
        "prompt_angle": "Suasana tenang sebelum jalan raya mula sibuk—udara masih nyaman dan fikiran lebih lapang.",
        "facts": "Suasana awal hari yang tenang memberi ruang untuk menyusun langkah dengan lebih teratur.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_TIDUR_TENANG",
        "category": "REHAT_MALAM",
        "hashtags": "#RehatSecukupnya #MalamMalaysia #Story24Jam",
        "prompt_angle": "Bila mata dah mula berat, letak telefon tepi dan bagi badan rehat secukupnya untuk tenaga esok.",
        "facts": "Tidur dan rehat yang berkualiti ialah pelaburan paling mudah untuk kesihatan fizikal dan mental.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_RAINY_NIGHT_MOOD"],
    },
    {
        "topic_id": "LIFE_KEDAI_RUNCIT_LAMA",
        "category": "MEMORI_KAMPUNG",
        "hashtags": "#KedaiRuncit #ZamanKanakKanak #Nostalgia",
        "prompt_angle": "Kenangan kayuh basikal petang-petang pergi kedai runcit kampung semata-mata nak beli ais krim Malaysia.",
        "facts": "Kegembiraan zaman kanak-kanak era 90-an dan 2000-an sering datang daripada perkara paling ringkas di kejiranan.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_CYBER_CAFE_2000",
        "category": "NOSTALGIA_2000AN",
        "hashtags": "#CyberCafe #Zaman2000an #KenanganLama",
        "prompt_angle": "Suasana riuh cyber cafe zaman dulu—bunyi papan kekunci diketuk laju dan kawan sebelah menjerit minta tolong.",
        "facts": "Kafe siber era 2000-an menjadi pusat komuniti anak muda sebelum internet jalur lebar masuk ke setiap rumah.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "LIFE_TV_KOTAK_RUANG_TAMU",
        "category": "NOSTALGIA_RUMAH",
        "hashtags": "#TVKotak #RuangTamu #Nostalgia2000an",
        "prompt_angle": "Duduk bersila depan TV kotak ruang tamu dengan bunyi statik skrin kaca yang sentiasa menggamit memori.",
        "facts": "TV CRT ruang tamu menjadi titik tumpuan seisi keluarga berkumpul menonton rancangan atau bermain bersama.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_ARCADE_CRT", "UNSPLASH_RETRO_GAMING"],
    },
    {
        "topic_id": "LIFE_MINUM_PETANG",
        "category": "SANTAI_PETANG",
        "hashtags": "#MinumPetang #GorengPisang #Malaysia",
        "prompt_angle": "Waktu petang paling ngam bila dapat pekena pisang goreng panas dengan secawan teh o kosong.",
        "facts": "Budaya minum petang dengan kuih tempatan ialah cara santai melepaskan lelah selepas waktu kerja.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_SYUKUR_HARI_INI",
        "category": "RENUNGAN_SANTAI",
        "hashtags": "#SyukurSelalu #TenangHati #Malaysia",
        "prompt_angle": "Walaupun jadual harian padat, sempat tarik nafas dan bersyukur dengan rezeki hari ni sudah cukup bermakna.",
        "facts": "Menghargai detik tenang di tengah kesibukan menjadikan hidup terasa lebih seimbang.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_PEMANDANGAN_HIJAU",
        "category": "ALAM_SEMULAJADI",
        "hashtags": "#HijauAlam #TenangMata #Malaysia",
        "prompt_angle": "Sekali-sekala tengok pemandangan pokok hijau dan langit luas memang mujarab sejukkan mata yang penat menghadap skrin.",
        "facts": "Melihat kehijauan alam semula jadi membantu mengurangkan keletihan mata dan menyegarkan minda.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_LAMPU_BANDAR_MALAM",
        "category": "SUASANA_KOTA",
        "hashtags": "#MalamKota #NeonVibes #Santai",
        "prompt_angle": "Lampu jalan dan bangunan bandar waktu malam nampak tenang bila dilihat sambil memandu perlahan pulang ke rumah.",
        "facts": "Pemandangan cahaya lampu kota pada waktu malam sering mencetuskan rasa tenang selepas hari yang panjang.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "TECH_KHAZANAH_LAMA",
        "category": "KOLEKSI_BERHARGA",
        "hashtags": "#KhazanahLama #KoleksiRetro #Nostalgia",
        "prompt_angle": "Barang lama yang dijaga elok bukan sekadar objek, tapi menyimpan cerita zaman kita membesar.",
        "facts": "Barangan klasik era 2000-an mempunyai nilai sentimental yang tinggi bagi generasi berusia 30-an.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO", "UNSPLASH_RETRO_GAMING"],
    },
    {
        "topic_id": "RETRO_NOSTALGIA_TOUCH",
        "category": "NOSTALGIA_RETRO",
        "hashtags": "#PS2Malaysia #RetroGaming #Story24Jam",
        "prompt_angle": "Bunyi kipas konsol klasik dan skrin TV lama sentiasa ada tempat istimewa dalam memori geng era 2000-an.",
        "facts": "Konsol klasik PlayStation 2 menjadi simbol hiburan ruang tamu paling ikonik bagi generasi 2000-an.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_ARCADE_CRT"],
    },
    {
        "topic_id": "RETRO_MAIN_BERDUA",
        "category": "LEPAK_RETRO",
        "hashtags": "#PS2RetroNostalgia #LepakRumah #Malaysia",
        "prompt_angle": "Seronoknya zaman lepak main berdua depan satu skrin TV tanpa perlu sambungan internet laju.",
        "facts": "Hiburan luar talian bersama adik-beradik dan kawan di ruang tamu mencipta kemeriahan sebenar.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_DESK_SETUP_RGB"],
    },
    {
        "topic_id": "LIFE_TANYA_KHABAR_KOMUNITI",
        "category": "SEMBANG_KOMUNITI",
        "hashtags": "#SembangSantai #KomunitiMY #BlueskyMY",
        "prompt_angle": "Apa satu perkara kecil hari ni yang buat korang tersenyum atau rasa lega?",
        "facts": "Berkongsi cerita ringkas harian mengeratkan hubungan santai sesama pengikut komuniti.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_PILIHAN_HIBURAN",
        "category": "GAYA_SANTAI",
        "hashtags": "#MasaLapang #SantaiRumah #Malaysia",
        "prompt_angle": "Bila ada masa terluang sejam dua kat rumah, korang lagi suka layan muzik, tonton filem, atau sambung hobi?",
        "facts": "Setiap orang ada cara tersendiri untuk mengisi masa rehat ringkas di rumah.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_VINYL_RETRO_AUDIO"],
    },
]

# ==============================================================================
# 3. DUA PULUH EMPAT (24) TOPIK UNDIAN "PILIH MANA SATU? (A VS B)"
# ==============================================================================
VERSUS_POLL_TOPICS_24: List[Dict[str, str]] = [
    {"vs_id": "VS_KOPI_TEH", "question": "Waktu santai macam ni, korang team mana satu?", "option_a": "KOPI PANAS KAW", "option_b": "TEH TARIK AIS"},
    {"vs_id": "VS_HUJAN_MODE", "question": "Bila luar hujan lebat, mana lagi syok buat?", "option_a": "TARIK SELIMUT TIDUR", "option_b": "LAYAN MOVIE / MUZIK"},
    {"vs_id": "VS_LEPAK_PORT", "question": "Malam minggu korang lagi suka port mana?", "option_a": "LEPAK KEDAI MAMAK", "option_b": "SANTAI KAT RUMAH"},
    {"vs_id": "VS_CUTI_ESCAPE", "question": "Kalau dapat cuti 3 hari, mana pilihan hati?", "option_a": "PANTAI & ANGIN LAUT", "option_b": "BUKIT & HUTAN SEJUK"},
    {"vs_id": "VS_JADUAL_HIDUP", "question": "Korang sebenarnya spesis yang mana satu?", "option_a": "BANGUN AWAL PAGI", "option_b": "BURUNG HANTU MALAM"},
    {"vs_id": "VS_MAKAN_MALAM", "question": "Menu wajib bila perut lapar lewat malam?", "option_a": "NASI GORENG KAMPUNG", "option_b": "MAGGI KARI TELUR"},
    {"vs_id": "VS_SARAPAN_PAGI", "question": "Sarapan pagi paling padu kat Malaysia?", "option_a": "NASI LEMAK BUNGKUS", "option_b": "ROTI CANAI BANJIR"},
    {"vs_id": "VS_LAGU_MOOD", "question": "Tengah memandu jauh, lagu mana lagi layan?", "option_a": "LAGU ERA 2000-AN", "option_b": "MUZIK CHILL SANTAI"},
    {"vs_id": "VS_BALIK_KAMPUNG", "question": "Kalau balik kampung, korang lagi suka laluan mana?", "option_a": "LEBUHRAYA TERUS", "option_b": "JALAN LAMA SANTAI"},
    {"vs_id": "VS_CUACA_MALAYSIA", "question": "Suasana mana paling kena dengan mood korang?", "option_a": "PETANG REDUP BERANGIN", "option_b": "MALAM SUNYI TENANG"},
    {"vs_id": "VS_HIBURAN_MALAM", "question": "Lepas penat kerja seharian, mana pilihan korang?", "option_a": "TENGOK BOLA LIVE", "option_b": "REHAT AWAL KAT BILIK"},
    {"vs_id": "VS_ERA_HIBURAN", "question": "Hiburan mana yang paling melekat kat jiwa?", "option_a": "KLASIK ERA 2000-AN", "option_b": "MODEN SERBA PANTAS"},
    {"vs_id": "VS_GAYA_MAIN", "question": "Bila layan game klasik, mana lagi best?", "option_a": "MAIN SORANG FOKUS", "option_b": "BERDUA KECOH SEKALI"},
    {"vs_id": "VS_KONSOL_LEGEND", "question": "Geng retro Malaysia, mana pilihan korang?", "option_a": "PS2 FAT (LEGEND)", "option_b": "PS2 SLIM (RINGKAS)"},
    {"vs_id": "VS_MINUMAN_PETANG", "question": "Minum petang paling ngam pekena apa?", "option_a": "PISANG GORENG PANAS", "option_b": "KARIPAP & TEH O"},
    {"vs_id": "VS_GAYA_CUTI", "question": "Hujung minggu ideal bagi korang macam mana?", "option_a": "JALAN CARI MAKAN", "option_b": "REHAT PENUH KAT RUMAH"},
    {"vs_id": "VS_AIS_PANAS", "question": "Order air kat kedai makan, korang jenis mana?", "option_a": "MINUMAN PANAS", "option_b": "MINUMAN AIS SEJUK"},
    {"vs_id": "VS_PEDAS_MANIS", "question": "Selera makan korang lebih condong ke mana?", "option_a": "PEDAS BERAPI", "option_b": "MANIS BERLEMAK"},
    {"vs_id": "VS_WAYANG_RUMAH", "question": "Tonton filem hujung minggu, mana lagi syok?", "option_a": "PAWAGAM SKRIN BESAR", "option_b": "SOFA RUMAH SENDIRI"},
    {"vs_id": "VS_KERETA_MOTOR", "question": "Kalau jalan santai ambil angin petang?", "option_a": "RONDA NAIK MOTOR", "option_b": "MEMANDU KERETA SANTAI"},
    {"vs_id": "VS_BUBUR_ROTI", "question": "Waktu hujan sejuk, mana lagi menyelerakan?", "option_a": "BUBUR AYAM PANAS", "option_b": "ROTI BAKAR & KAYA"},
    {"vs_id": "VS_LAGU_TEMPATAN", "question": "Playlist karaoke atau memandu malam?", "option_a": "ROCK KAPAK 90-AN", "option_b": "POP BALADA 2000-AN"},
    {"vs_id": "VS_TELEFON_PC", "question": "Lepas waktu kerja, korang lagi banyak hadap apa?", "option_a": "SKRIN TELEFON", "option_b": "KOMPUTER / TV"},
    {"vs_id": "VS_PERCUTIAN", "question": "Kalau bercuti dalam Malaysia, mana pilihan utama?", "option_a": "PULAU & PANTAI", "option_b": "TANAH TINGGI SEJUK"},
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
    (r"\brusak\b", "rosak"),
    (r"\bkendor\b", "perlahan"),
    (r"\bmaupun\b", "mahupun"),
]


# ==============================================================================
# 4. PENGIRA GRAPHEME UNICODE & PEMBINA FACETS BLUESKY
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


def build_bluesky_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    for m in re.finditer(r"(?:^|(?<=\s))#([A-Za-z0-9_]{2,40})", text):
        byte_start = len(text[: m.start()].encode("utf-8"))
        byte_end = len(text[: m.end()].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}],
            }
        )
    return facets


# ==============================================================================
# 5. OTAK PANGKALAN DATA TUNGGAL (`data/ps2_bsky_stories_history.db`)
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


def _classify_music_vibe(
    bpm: float,
    centroid_hz: float = 1800.0,
    rms_energy: float = 0.08,
    track_title: str = "",
) -> str:
    """Mengelaskan 26 variasi Vibe muzik berdasarkan BPM, kecerahan frekuensi (Hz) & tenaga audio."""
    bpm_int = int(round(bpm))
    is_bright = centroid_hz >= 1950.0
    is_punchy = rms_energy >= 0.085

    if bpm < 80.0:
        pool = (
            [
                "Melodi Akustik Perlahan & Angin Petang",
                "Alunan Klasik Nostalgia & Memori Silam",
                "Sentuhan Piano Lembut & Langit Senja",
            ]
            if is_bright
            else [
                "Alunan Hening Malam & Terapi Minda Tenang",
                "Suasana Sunyi Hujan Renyai & Damai Jiwa",
                "Gema Malam Lengang & Refleksi Diri",
            ]
        )
    elif bpm < 95.0:
        pool = (
            [
                "Petikan Gitar Santai & Udara Pagi Nyaman",
                "Alunan Santai Lepas Kerja & Lega Fikiran",
                "Melodi Damai Desa & Suasana Kampung",
            ]
            if is_bright
            else [
                "Rentak Lo-Fi Hangat & Kopi Panas Santai",
                "Alunan Vinyl Klasik & Suasana Ruang Tamu",
                "Groove Malam Tenang & Lampu Kota",
            ]
        )
    elif bpm < 110.0:
        if is_bright and is_punchy:
            pool = [
                "Harmoni Akustik Segar & Mood Positif",
                "Alunan Pemanduan Santai Balik Kampung",
                "Melodi Ceria Ringan & Langkah Tenang",
            ]
        elif is_bright:
            pool = [
                "Alunan Sederhana Santai & Harmoni Ruang",
                "Irama Santai Petang & Secawan Teh Tarik",
                "Sentuhan Melodi Klasik & Fikiran Lapang",
            ]
        else:
            pool = [
                "Rentak Santai Lepak Mamak & Borak Lama",
                "Groove Retro 2000-an & Kenangan Sekolah",
                "Alunan Bass Hangat & Suasana Santai",
            ]
    elif bpm < 128.0:
        pool = (
            [
                "Rentak Segar Positif & Mood Santai",
                "Irama Ceria Hujung Minggu & Senyuman",
                "Melodi Rancak Ringan & Tenaga Pagi",
            ]
            if is_bright
            else [
                "Rentak Funky Retro & Aura Nostalgia Hidup",
                "Groove Bandar Malam & Semangat Baharu",
                "Irama Moden Santai & Rentak Konsisten",
            ]
        )
    else:
        pool = (
            [
                "Rentak Rancak Bertenaga & Semangat Membara",
                "Irama Laju Penuh Gaya & Mood Aktif",
            ]
            if is_bright
            else [
                "Rentak Arked Klasik & Adrenalin Era 2000-an",
                "Beat Sintetik Bertenaga & Nostalgia Hidup",
            ]
        )

    seed_key = f"{track_title.lower()}_{bpm_int}_{int(centroid_hz)}"
    idx = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return f"{pool[idx]} ({bpm_int} BPM)"


def analyze_mp4_audio_with_librosa(
    mp4_path: Path,
    work_dir: Path,
    track_title: str = "",
) -> Tuple[float, int, str]:
    """Mengesan BPM sebenar, ketukan rentak, spektrum frekuensi & Vibe menggunakan FFmpeg + Librosa."""
    try:
        librosa: Any = importlib.import_module("librosa")
        np: Any = importlib.import_module("numpy")
        ffmpeg_exe = _resolve_ffmpeg()
        work_dir.mkdir(parents=True, exist_ok=True)
        probe_wav = work_dir / "probe_beat_22k.wav"
        cmd = [
            ffmpeg_exe, "-y",
            "-i", str(mp4_path),
            "-t", "28",
            "-vn", "-ac", "1", "-ar", "22050",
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
            vibe_label = _classify_music_vibe(
                bpm=bpm_rounded,
                centroid_hz=centroid_hz,
                rms_energy=rms_energy,
                track_title=track_title or mp4_path.stem,
            )
            return bpm_rounded, beat_count, vibe_label
    except Exception:
        pass
    return 96.0, 48, _classify_music_vibe(96.0, track_title=track_title or mp4_path.stem)


class BskyStoriesBrain:
    def __init__(self, db_path: Path = BSKY_STORIES_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS bsky_stories_history (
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
                    unsplash_photo_id TEXT DEFAULT '',
                    bsky_post_uri TEXT DEFAULT '',
                    bsky_post_cid TEXT DEFAULT '',
                    lifecycle_status TEXT NOT NULL DEFAULT 'ACTIVE_24H',
                    checked_at_iso TEXT DEFAULT '',
                    engagement_summary TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsh2_epoch ON bsky_stories_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsh2_status ON bsky_stories_history(lifecycle_status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsh2_music ON bsky_stories_history(music_filename)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_library_catalog (
                    filename TEXT PRIMARY KEY,
                    clean_title TEXT NOT NULL,
                    file_size_bytes INTEGER DEFAULT 0,
                    times_used INTEGER NOT NULL DEFAULT 0,
                    last_used_epoch INTEGER NOT NULL DEFAULT 0,
                    last_used_iso TEXT DEFAULT '',
                    bpm REAL DEFAULT 0.0,
                    vibe_label TEXT DEFAULT ''
                )
                """
            )
            m_cols = {r[1] for r in conn.execute("PRAGMA table_info(music_library_catalog)").fetchall()}
            if "bpm" not in m_cols:
                conn.execute("ALTER TABLE music_library_catalog ADD COLUMN bpm REAL DEFAULT 0.0")
            if "vibe_label" not in m_cols:
                conn.execute("ALTER TABLE music_library_catalog ADD COLUMN vibe_label TEXT DEFAULT ''")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_stories(self, limit: int = 15) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM bsky_stories_history ORDER BY posted_epoch DESC LIMIT ?",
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
                SELECT * FROM bsky_stories_history
                WHERE lifecycle_status = 'ACTIVE_24H'
                  AND bsky_post_uri LIKE 'at://%'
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
                UPDATE bsky_stories_history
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

    def pick_fair_music_track(self) -> Dict[str, Any]:
        """
        Menyegerakkan kesemua fail muzik (.mp4/.mp3/.m4a/.wav/.ogg/.flac) daripada
        `assets/music/` ke dalam jadual `music_library_catalog` (`ps2_bsky_stories_history.db`)
        dan memilih 1 trek paling jarang dimainkan secara adil.
        """
        supported_exts = {".mp4", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"}
        all_files: List[Path] = []
        if MUSIC_DIR.exists():
            all_files = sorted(
                [f for f in MUSIC_DIR.rglob("*") if f.is_file() and f.suffix.lower() in supported_exts]
            )

        if not all_files:
            return {
                "filename": "silent_fallback.mp3",
                "file_path": "",
                "title": "Chill Instrumental",
                "bpm": 96.0,
                "clip_start_sec": 0.0,
                "total_library_tracks": 0,
                "unused_remaining": 0,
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
        unused_total = sum(1 for r in rows if int(r["times_used"]) == 0)
        picked_row = random.choice(lowest_pool)
        chosen_file = file_map[str(picked_row["filename"])]
        clean_title = str(picked_row["clean_title"])
        artist_name = "Retro Nostalgia Composer"

        bpm_val, beat_count, vibe_str = analyze_mp4_audio_with_librosa(chosen_file, WORK_DIR, track_title=clean_title)
        conn_u = sqlite3.connect(str(self.db_path))
        try:
            conn_u.execute(
                "UPDATE music_library_catalog SET bpm = ?, vibe_label = ? WHERE filename = ?",
                (bpm_val, vibe_str, chosen_file.name),
            )
            conn_u.commit()
        finally:
            conn_u.close()
        _clean_wal(self.db_path)

        console.print(f"[cyan]🥁 [LIBROSA BEAT-SYNC] Tempo Dikesan: {bpm_val:.1f} BPM | {beat_count} Ketukan Rentak.[/cyan]")
        console.print(
            f"[green]  🎵 [MUZIK TERPILIH]:[/green] '[bold white]{clean_title}[/bold white]' | "
            f"Artis: '[cyan]{artist_name}[/cyan]' | Vibe: '[yellow]{vibe_str}[/yellow]'"
        )

        return {
            "filename": chosen_file.name,
            "file_path": str(chosen_file.resolve()),
            "title": clean_title,
            "artist": artist_name,
            "bpm": bpm_val,
            "beat_count": beat_count,
            "vibe": vibe_str,
            "clip_start_sec": 0.0,
            "total_library_tracks": len(rows),
            "unused_remaining": unused_total,
        }

    def save_new_story(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO bsky_stories_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, visual_style,
                    mood_id, topic_category, topic_id, card_text, post_caption,
                    story_hash, music_filename, music_title, music_bpm,
                    unsplash_photo_id, bsky_post_uri, bsky_post_cid,
                    lifecycle_status, checked_at_iso, engagement_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '')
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
                    rec["unsplash_photo_id"],
                    rec["bsky_post_uri"],
                    rec["bsky_post_cid"],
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
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 6. KONTEKS MASA MALAYSIA (MYT) & PALET WARNA DINAMIK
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
        palette = {"bg_top": (28, 42, 68), "bg_bottom": (146, 86, 56), "accent": (255, 198, 108), "card_bg": (20, 28, 44)}
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        badge = "REHAT TENGAH HARI"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
        palette = {"bg_top": (18, 66, 82), "bg_bottom": (38, 118, 122), "accent": (124, 240, 214), "card_bg": (14, 38, 48)}
    elif 15 <= hour < 19:
        period = "Petang"
        badge = "SANTAI PETANG"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
        palette = {"bg_top": (48, 32, 72), "bg_bottom": (166, 74, 88), "accent": (255, 174, 138), "card_bg": (28, 20, 44)}
    elif 19 <= hour < 23:
        period = "Malam"
        badge = "MOOD MALAM"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
        palette = {"bg_top": (16, 22, 54), "bg_bottom": (64, 30, 102), "accent": (118, 206, 255), "card_bg": (14, 18, 38)}
    else:
        period = "Lewat Malam"
        badge = "LEWAT MALAM"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"
        palette = {"bg_top": (10, 14, 32), "bg_bottom": (26, 36, 68), "accent": (144, 184, 255), "card_bg": (10, 14, 26)}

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
# 7. PENARIK FOTO UNSPLASH PANTAS + PENAPIS WAJAH OPENCV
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
# 8. ENJIN PENJANA STATELESS MODEL 4B (1 TUGASAN = 1 PANGGILAN)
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
            max_tokens=145,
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
        "max_tokens": 145,
    }
    if "top_p" in sig.parameters:
        kwargs["top_p"] = top_p
    if "top_k" in sig.parameters:
        kwargs["top_k"] = top_k
    if "repeat_penalty" in sig.parameters:
        kwargs["repeat_penalty"] = rep_pen
    return llm_engine.generate_chat(**kwargs)


def _clean_card_bm(raw_text: str, self_ref: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    text = clean_and_scrub_bm_story(text, max_chars=210)
    text = re.sub(r"^(?:story|nota|kapsyen|status|hasil|output|admin|min)[,\s:!]+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^(?:halo\s+|hai\s+)?geng[,!.\s]+", "", text, flags=re.IGNORECASE).strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]

    for pattern, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\b(aku|saya)\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"[^\x20-\x7E]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def generate_story_card_and_caption(
    visual_style: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    chosen_mood: Dict[str, Any],
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    Menghasilkan:
    - card_text (ASCII bersih untuk dilukis tajam di atas kad 1080x1920)
    - post_caption (Teks Bluesky lengkap dengan emoji templat & hashtag <= 285 grapheme)
    - story_hash (SHA-256)
    """
    em_a, em_b = random.choice(TEMPLATE_EMOJI_PAIRS)

    if visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        q_text = versus_obj["question"]
        q_hash = hashlib.sha256(q_text.lower().encode("utf-8")).hexdigest()
        post_caption = (
            f"{em_a} {q_text}\n"
            f"A: {versus_obj['option_a']} | B: {versus_obj['option_b']} {em_b}\n\n"
            f"Balas A atau B kat bawah! #PilihManaSatu #SantaiMalaysia #Story24Jam"
        )
        return q_text, post_caption, q_hash, {
            "source": "VERSUS_POLL",
            "mood_id": chosen_mood["mood_id"],
            "chars": len(q_text),
        }

    self_ref = random.choice(["admin", "min"])
    photo_hint = f"\nSuasana gambar latar: {str(bg_photo['description'])[:100]}" if (bg_photo and bg_photo.get("description")) else ""

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berumur 35 tahun yang matang dan santai.\n"
        f"MOOD ({chosen_mood['label']}): {chosen_mood['instruction']}\n\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis SATU nota santai (1 ayat padat atau 2 ayat sangat ringkas) sepanjang 85 hingga 125 aksara.\n"
        "2. DILARANG memulakan ayat dengan 'Geng,', 'Malam ni', atau 'Pagi ni'. Terus masuk isi cerita.\n"
        f"3. Guna Bahasa Melayu Malaysia harian yang natural (sapa pembaca sebagai 'korang', rujuk diri sebagai '{self_ref}' jika perlu). DILARANG perkataan Indonesia ('ayo', 'bisa', 'banget', 'nggak', 'yuk', 'kalian', 'seru', 'keren').\n"
        f"4. Sekarang waktu {cal_ctx['period']}; elakkan sapaan waktu yang bercanggah.\n"
        "5. Akhiri dengan noktah (.) atau tanda soal (?), SIFAR emoji, tanpa hashtag, dan tanpa URL."
    )
    vibe_hint = f"\nSuasana Muzik Latar: {music_info.get('vibe', 'Alunan Santai & Harmoni')}"
    user_prompt = (
        f"Kategori: {topic_obj['category']}\n"
        f"Idea: {topic_obj['prompt_angle']}\n"
        f"Konteks: {topic_obj['facts']}{photo_hint}{vibe_hint}\n\n"
        "Tulis 1 nota Story ringkas Bahasa Melayu Malaysia (85 - 125 aksara, tanpa emoji):"
    )

    card_text = ""
    meta: Dict[str, Any] = {"source": "FALLBACK", "mood_id": chosen_mood["mood_id"]}

    for attempt in range(1, 3):
        inf = _invoke_stateless_llm(system_prompt=system_prompt, user_prompt=user_prompt, mood=chosen_mood)
        cleaned = _clean_card_bm(inf["raw_text"], self_ref=self_ref)

        if len(cleaned) > CARD_TEXT_MAX_CHARS:
            cut_zone = cleaned[:CARD_TEXT_MAX_CHARS]
            last_end = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
            if last_end >= CARD_TEXT_MIN_CHARS - 1:
                cleaned = cut_zone[: last_end + 1].strip()

        if CARD_TEXT_MIN_CHARS <= len(cleaned) <= CARD_TEXT_MAX_CHARS and cleaned[-1] in ".!?":
            low = cleaned.lower()
            if not re.search(cal_ctx["forbidden_regex"], low):
                s_hash = hashlib.sha256(low.encode("utf-8")).hexdigest()
                is_dup, _, vec_shard = bsky_stories_vector.check_semantic_duplicate(
                    game_title=f"bsky_story:{topic_obj['category']}",
                    candidate_story=cleaned,
                    similarity_threshold=0.78,
                    exact_threshold=0.94,
                    exact_cooldown_days=60,
                    similar_cooldown_days=7,
                    now_epoch=cal_ctx["now_epoch"],
                )
                if not is_dup:
                    card_text = cleaned
                    meta = {
                        "source": "LLM_STATELESS",
                        "mood_id": chosen_mood["mood_id"],
                        "attempt": attempt,
                        "elapsed_sec": inf["elapsed_sec"],
                        "tok_per_sec": inf["tok_per_sec"],
                        "vector_shard": vec_shard,
                    }
                    break

    if not card_text:
        card_text = (
            f"Tarik nafas sekejap dan layan alunan {music_info['title']}, bagi ruang kat kepala "
            f"untuk rehat dari kesibukan hari ni."
        )[:CARD_TEXT_MAX_CHARS]
        if card_text[-1] not in ".!?":
            card_text = card_text.rsplit(" ", 1)[0] + "."

    s_hash = hashlib.sha256(card_text.lower().encode("utf-8")).hexdigest()
    tags = topic_obj.get("hashtags", "#SantaiMalaysia #Story24Jam")
    post_caption = f"{em_a} {card_text} {em_b}\n\n🎵 {music_info['title']}\n{tags}"

    if count_graphemes(post_caption) > BSKY_SAFE_MAX_GRAPHEMES:
        post_caption = f"{em_a} {card_text} {em_b}\n\n{tags}"

    return card_text, post_caption, s_hash, meta


# ==============================================================================
# 9. PENJANA KAD VISUAL 1080x1920 & VIDEO MUZIK 15 SAAT (.MP4)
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
        alpha = min(210, int(115 + norm * 75))
        g_draw.line([(0, y), (STORY_WIDTH, y)], fill=(tint[0], tint[1], tint[2], alpha))

    comp = Image.alpha_composite(base_rgba, grad)
    glass = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glass)
    acc = palette["accent"]
    gl_draw.rounded_rectangle([(90, 410), (990, 1410)], radius=44, fill=(10, 14, 24, 178), outline=(acc[0], acc[1], acc[2], 230), width=4)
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

    is_photo = bool(visual_style == PHOTO_OVERLAY_STYLE and bg_photo and Path(bg_photo["local_path"]).exists())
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

    font_tag = _load_font(30, bold=True)
    font_header = _load_font(28, bold=False)
    font_credit = _load_font(24, bold=False)
    font_main = _load_font(52, bold=True)
    font_sub = _load_font(34, bold=False)
    font_vs = _load_font(44, bold=True)

    draw.rounded_rectangle([(90, 140), (990, 235)], radius=28, fill=card_bg, outline=accent, width=3)
    _draw_wrapped(draw, f"{cal_ctx['badge']}  •  {cal_ctx['short_header']}", font_tag, STORY_WIDTH // 2, 170, 42, accent)

    if is_photo and bg_photo is not None:
        cat_lbl = topic_obj["category"].replace("_", " ")
        _draw_wrapped(draw, f"LENSA SANTAI  •  {cat_lbl}", font_tag, STORY_WIDTH // 2, 475, 34, accent)
        draw.line([(240, 545), (840, 545)], fill=accent, width=3)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 640, 24, (255, 255, 255), spacing=22)
        _draw_wrapped(draw, f"Muzik Latar: {music_info['title']}", font_sub, STORY_WIDTH // 2, 1295, 36, accent)
        photog = str(bg_photo.get("photographer_name") or "Unsplash Creator").strip()
        _draw_wrapped(draw, f"Foto: {photog} / Unsplash", font_credit, STORY_WIDTH // 2, 1485, 44, (220, 230, 245))

    elif visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        draw.rounded_rectangle([(90, 340), (990, 1460)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_wrapped(draw, "PILIH MANA SATU?", font_tag, STORY_WIDTH // 2, 400, 30, accent)
        _draw_wrapped(draw, versus_obj["question"], font_main, STORY_WIDTH // 2, 490, 24, (255, 255, 255), spacing=18)

        draw.rounded_rectangle([(150, 760), (930, 940)], radius=32, fill=(36, 52, 92), outline=accent, width=3)
        _draw_wrapped(draw, f"A :  {versus_obj['option_a']}", font_vs, STORY_WIDTH // 2, 822, 26, (255, 255, 255))

        _draw_wrapped(draw, "ATAU", font_tag, STORY_WIDTH // 2, 985, 12, accent)

        draw.rounded_rectangle([(150, 1055), (930, 1235)], radius=32, fill=(58, 36, 86), outline=accent, width=3)
        _draw_wrapped(draw, f"B :  {versus_obj['option_b']}", font_vs, STORY_WIDTH // 2, 1117, 26, (255, 255, 255))

        _draw_wrapped(draw, "Balas post ni & komen A atau B!", font_sub, STORY_WIDTH // 2, 1335, 34, accent)

    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        draw.rounded_rectangle([(90, 340), (990, 1460)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_wrapped(draw, "NOW PLAYING  •  MOOD HARIAN", font_tag, STORY_WIDTH // 2, 405, 34, accent)

        bpm_val = float(music_info.get("bpm") or 96.0)
        bar_count, bar_w, gap = 22, 18, 14
        start_bx = (STORY_WIDTH - (bar_count * (bar_w + gap) - gap)) // 2
        for i in range(bar_count):
            bar_h = 36 + int(abs(((i * 37 + int(bpm_val)) % 130) - 65) * 2.1)
            bx1 = start_bx + i * (bar_w + gap)
            draw.rounded_rectangle([(bx1, 660 - bar_h), (bx1 + bar_w, 660)], radius=8, fill=accent if i % 2 == 0 else (225, 235, 255))

        _draw_wrapped(draw, f"Lagu: {music_info['title'].upper()[:28]}", font_sub, STORY_WIDTH // 2, 705, 34, accent)
        _draw_wrapped(draw, f"\"{card_text}\"", font_main, STORY_WIDTH // 2, 840, 24, (255, 255, 255), spacing=20)

    else:
        draw.rounded_rectangle([(90, 360), (990, 1430)], radius=44, fill=card_bg, outline=accent, width=4)
        cat_lbl = topic_obj["category"].replace("_", " ")
        _draw_wrapped(draw, f"NOTA SANTAI  •  {cat_lbl}", font_tag, STORY_WIDTH // 2, 430, 34, accent)
        draw.line([(240, 505), (840, 505)], fill=accent, width=3)
        _draw_wrapped(draw, card_text, font_main, STORY_WIDTH // 2, 610, 24, (255, 255, 255), spacing=22)
        _draw_wrapped(draw, f"Muzik Latar: {music_info['title']}", font_sub, STORY_WIDTH // 2, 1315, 36, accent)

    _draw_wrapped(draw, "STORY 24-JAM  •  KOMUNITI MALAYSIA", font_header, STORY_WIDTH // 2, 1560, 44, (210, 220, 240))
    img.save(out_png, format="PNG")
    return out_png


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
        raise RuntimeError(f"FFmpeg gagal menjana video Story: {res_s.stderr[-250:]}")
    return out_mp4


# ==============================================================================
# 10. KLIEN BLUESKY AT PROTOCOL (MUAT NAIK VIDEO + AUTO-PADAM 24 JAM PINTAR)
# ==============================================================================
class BlueskyStoryManager:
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
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.user_pds = str(svc["serviceEndpoint"]).rstrip("/")
                break
        return data

    def cleanup_expired_24h_stories(self, brain: BskyStoriesBrain, now_epoch: int, now_iso: str) -> Tuple[int, int]:
        """
        Menyemak semua Story yang berusia >= 24 jam:
        - Jika ada interaksi (like, reply, repost, quote > 0), kekalkan (`PRESERVED_ENGAGED`).
        - Jika sifar interaksi, padam melalui `deleteRecord` (`DELETED_24H`).
        """
        expired_rows = brain.get_expired_active_stories(now_epoch=now_epoch)
        if not expired_rows:
            return 0, 0

        if not self.session:
            self.login()
        assert self.session is not None

        deleted_count = 0
        preserved_count = 0
        headers = {"Authorization": f"Bearer {self.session['accessJwt']}"}

        for row in expired_rows:
            row_id = int(row["id"])
            uri = str(row["bsky_post_uri"]).strip()
            likes = replies = reposts = quotes = 0
            post_exists = True

            try:
                p_resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.getPosts",
                    headers=headers,
                    params={"uris": uri},
                    timeout=20,
                )
                if p_resp.status_code == 200:
                    posts = p_resp.json().get("posts") or []
                    if not posts:
                        post_exists = False
                    else:
                        p_obj = posts[0]
                        likes = int(p_obj.get("likeCount") or 0)
                        replies = int(p_obj.get("replyCount") or 0)
                        reposts = int(p_obj.get("repostCount") or 0)
                        quotes = int(p_obj.get("quoteCount") or 0)
            except Exception:
                pass

            total_eng = likes + replies + reposts + quotes
            summary = f"likes={likes},replies={replies},reposts={reposts},quotes={quotes}"

            if post_exists and total_eng > 0:
                brain.update_lifecycle_status(
                    row_id=row_id,
                    new_status="PRESERVED_ENGAGED",
                    checked_at_iso=now_iso,
                    engagement_summary=summary,
                )
                preserved_count += 1
                console.print(f"[green]🌟 Kekal di profil (>24j ada interaksi pengikut: {summary}):[/green] {uri}")
                continue

            # Padam rekod daripada repositori Bluesky
            m = re.match(r"^at://([^/]+)/([^/]+)/([^/]+)$", uri)
            if post_exists and m:
                repo_did, collection, rkey = m.group(1), m.group(2), m.group(3)
                try:
                    del_resp = requests.post(
                        f"{self.user_pds}/xrpc/com.atproto.repo.deleteRecord",
                        headers=headers,
                        json={"repo": repo_did, "collection": collection, "rkey": rkey},
                        timeout=25,
                    )
                    if del_resp.status_code not in (200, 400):
                        console.print(f"[yellow]⚠️ Amaran padam {uri} (HTTP {del_resp.status_code})[/yellow]")
                        continue
                except Exception as exc:
                    console.print(f"[yellow]⚠️ Gagal sambungan padam {uri}: {exc}[/yellow]")
                    continue

            brain.update_lifecycle_status(
                row_id=row_id,
                new_status="DELETED_24H",
                checked_at_iso=now_iso,
                engagement_summary=summary if post_exists else "already_removed",
            )
            deleted_count += 1
            console.print(f"[cyan]🧹 Story >24j dipadam automatik (0 interaksi):[/cyan] {uri}")

        return deleted_count, preserved_count

    def upload_video_and_wait(self, video_path: Path) -> Dict[str, Any]:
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

        video_bytes = video_path.read_bytes()
        up_resp = requests.post(
            f"{BSKY_VIDEO_SERVICE}/xrpc/app.bsky.video.uploadVideo",
            params={"did": self.session["did"], "name": video_path.name},
            headers={"Authorization": f"Bearer {service_jwt}", "Content-Type": "video/mp4"},
            data=video_bytes,
            timeout=120,
        )
        up_data = up_resp.json()
        if up_resp.status_code not in (200, 409):
            raise RuntimeError(f"Gagal muat naik video Story ({up_resp.status_code}): {json.dumps(up_data)}")

        js = up_data.get("jobStatus") if isinstance(up_data.get("jobStatus"), dict) else up_data
        job_id = str(js.get("jobId") or "")
        state = str(js.get("state") or "")
        blob = js.get("blob")

        if state == "JOB_STATE_COMPLETED" and blob:
            return blob
        if not job_id:
            raise RuntimeError(f"Tiada jobId dari video.bsky.app: {json.dumps(up_data)}")

        for _ in range(1, 50):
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
                return blob
            if state == "JOB_STATE_FAILED":
                raise RuntimeError(f"Pemprosesan video Story gagal: {json.dumps(js)}")

        raise TimeoutError("Tamat masa menunggu pemprosesan video Story Bluesky.")

    def publish_story_video_post(self, caption: str, video_blob: Dict[str, Any], alt_text: str) -> Dict[str, str]:
        if count_graphemes(caption) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Kapsyen melebihi 300 grapheme ({count_graphemes(caption)}).")
        if not self.session:
            self.login()
        assert self.session is not None

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": caption,
            "langs": ["ms"],
            "createdAt": now_z,
            "embed": {
                "$type": "app.bsky.embed.video",
                "video": video_blob,
                "alt": alt_text,
                "aspectRatio": {"width": STORY_WIDTH, "height": STORY_HEIGHT},
            },
        }
        facets = build_bluesky_facets(caption)
        if facets:
            record_obj["facets"] = facets

        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {self.session['accessJwt']}"},
            json={"repo": self.session["did"], "collection": "app.bsky.feed.post", "record": record_obj},
            timeout=30,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal terbit Story ke Bluesky ({resp.status_code}): {json.dumps(data)}")
        return {"uri": str(data["uri"]), "cid": str(data["cid"])}


# ==============================================================================
# 11. ORKESTRATOR UTAMA CLI (`B20`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="B20: Bluesky Story 24-Jam Bermuzik & Auto-Cleanup")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan kad & video tanpa pos ke Bluesky.")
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
        lock_token = bsky_stories_redis.acquire_lock("b20_bsky_story_post", ttl_seconds=480)
        if not lock_token:
            console.print("[yellow]⚠️ Proses B20 lain sedang berjalan. Larian ini dihentikan.[/yellow]")
            return

    try:
        cal_ctx = get_dynamic_myt_context()
        brain = BskyStoriesBrain(BSKY_STORIES_DB_PATH)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY STORY 24-JAM BERMUZIK (B20)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['timestamp_display']} | "
                "Auto-Padam >24j (Kecuali Ada Interaksi)[/dim]",
                border_style="cyan",
            )
        )

        # Langkah 0: Semak & padam Story lama > 24 jam (kecuali jika ada interaksi pengikut)
        deleted_24h = 0
        preserved_24h = 0
        if not args.dry_run and BSKY_HANDLE and BSKY_APP_PASSWORD:
            mgr_clean = BlueskyStoryManager(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
            deleted_24h, preserved_24h = mgr_clean.cleanup_expired_24h_stories(
                brain=brain,
                now_epoch=cal_ctx["now_epoch"],
                now_iso=cal_ctx["now_iso"],
            )
            if deleted_24h or preserved_24h:
                console.print(
                    f"[bold cyan]🧹 Semakan 24-Jam:[/bold cyan] {deleted_24h} dipadam | {preserved_24h} dikekalkan (ada interaksi)."
                )

        if args.cleanup_only:
            return

        recent = brain.get_recent_stories(limit=15)
        used_photo_ids = {str(r.get("unsplash_photo_id") or "") for r in recent if r.get("unsplash_photo_id")}

        # 1. Pilih Mood 4B secara bergilir
        last_mood = str(recent[0].get("mood_id") or "") if recent else ""
        avail_moods = [m for m in STORY_PERSONA_MOODS if m["mood_id"] != last_mood] or STORY_PERSONA_MOODS
        chosen_mood = random.choice(avail_moods)

        # 2. Pilih Gaya Visual (50% Foto Bertindih / 50% Grafik Minimalis & Undian)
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
            if random.random() < 0.50:
                chosen_style = PHOTO_OVERLAY_STYLE
            else:
                last_style = str(recent[0].get("visual_style") or "") if recent else ""
                s_pool = [s for s in MINIMALIST_STORY_STYLES if s != last_style] or MINIMALIST_STORY_STYLES
                chosen_style = random.choice(s_pool)

        # 3. Pilih Topik Bebas & Hidup (30 Tema atau 24 Undian A vs B)
        recent_topics = {str(r.get("topic_id") or "") for r in recent[:10]}
        versus_obj: Optional[Dict[str, str]] = None

        if chosen_style == "STYLE_COMMUNITY_VERSUS":
            avail_vs = [v for v in VERSUS_POLL_TOPICS_24 if v["vs_id"] not in recent_topics] or VERSUS_POLL_TOPICS_24
            versus_obj = random.choice(avail_vs)
            topic_obj = {
                "topic_id": versus_obj["vs_id"],
                "category": "UNDIAN_KOMUNITI",
                "hashtags": "#PilihManaSatu #SantaiMalaysia #Story24Jam",
                "prompt_angle": versus_obj["question"],
                "facts": versus_obj["question"],
                "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
            }
        else:
            avail_t = [t for t in FREE_STORY_TOPICS_30 if t["topic_id"] not in recent_topics] or FREE_STORY_TOPICS_30
            topic_obj = random.choice(avail_t)

        # 4. Tarik Foto Latar Unsplash (jika mod foto) & Pilih Trek Muzik Adil dari 200+ Koleksi
        bg_photo: Optional[Dict[str, Any]] = None
        if chosen_style == PHOTO_OVERLAY_STYLE:
            bg_photo, _ = fetch_clean_unsplash_photo(topic_obj=topic_obj, work_dir=WORK_DIR, used_photo_ids=used_photo_ids)
            if bg_photo is None:
                chosen_style = "STYLE_MOOD_ATMOSPHERE"

        music_info = brain.pick_fair_music_track()

        # 5. Jana Teks Kad & Kapsyen Bluesky (Stateless 1-Call)
        card_text, post_caption, story_hash, gen_meta = generate_story_card_and_caption(
            visual_style=chosen_style,
            topic_obj=topic_obj,
            versus_obj=versus_obj,
            bg_photo=bg_photo,
            music_info=music_info,
            cal_ctx=cal_ctx,
            chosen_mood=chosen_mood,
        )
        llm_engine.unload()

        # 6. Lukis Kad 1080x1920 & Cantum Video Muzik 15 Saat
        card_png = WORK_DIR / f"b20_card_{cal_ctx['now_epoch']}.png"
        out_mp4 = WORK_DIR / f"b20_story_{cal_ctx['now_epoch']}.mp4"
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

        cap_g = count_graphemes(post_caption)
        tbl = Table(title="Pratonton Bluesky Story 24-Jam Bermuzik (B20)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Gaya Visual & Mood", f"{chosen_style} | {chosen_mood['mood_id']}")
        tbl.add_row("Kategori & Topik", f"{topic_obj['category']} ({topic_obj['topic_id']})")
        tbl.add_row(
            "Muzik Latar (204 Koleksi)",
            f"{music_info['title']} ({music_info['filename']})\n"
            f"[dim]Vibe: {music_info.get('vibe', '-')} | Artis: {music_info.get('artist', 'Retro Nostalgia Composer')}[/dim]",
        )
        tbl.add_row("Teks Atas Kad (1080x1920)", f"{card_text} ({len(card_text)} aksara)")
        tbl.add_row("Kapsyen Bluesky", f"{post_caption}\n[dim]({cap_g}/300 grapheme)[/dim]")
        console.print(tbl)

        # 7. Terbitkan ke Bluesky
        bsky_res = {"uri": "DRY_RUN", "cid": "DRY_RUN"}
        if not args.dry_run:
            with console.status("[bold cyan]Memuat naik video Story 15s bermuzik ke Bluesky...[/bold cyan]"):
                pub = BlueskyStoryManager(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
                pub.login()
                v_blob = pub.upload_video_and_wait(out_mp4)
                bsky_res = pub.publish_story_video_post(
                    caption=post_caption,
                    video_blob=v_blob,
                    alt_text=f"Story 24-Jam: {card_text} (Muzik: {music_info['title']})",
                )
            console.print(f"[bold green]🚀 BERJAYA TERBIT STORY KE BLUESKY![/bold green] URI: [white]{bsky_res['uri']}[/white]")

        post_uid = f"b20_{cal_ctx['now_epoch']}_{story_hash[:10]}"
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
            "post_graphemes": cap_g,
            "story_hash": story_hash,
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "unsplash_photo_id": str(bg_photo["id"]) if bg_photo else "",
            "bsky_post_uri": bsky_res["uri"],
            "bsky_post_cid": bsky_res["cid"],
            "lifecycle_status": "ACTIVE_24H" if not args.dry_run else "DRY_RUN",
            "cleanup_stats": {"deleted_24h": deleted_24h, "preserved_engaged": preserved_24h},
            "gen_meta": gen_meta,
        }

        if not args.dry_run:
            brain.save_new_story(final_record)
            try:
                bsky_stories_vector.upsert_story_vector(
                    post_uid=post_uid,
                    game_title=f"bsky_story:{topic_obj['category']}",
                    story_text=card_text,
                    extra_meta={"platform": "bluesky_story", "posted_epoch": cal_ctx["now_epoch"]},
                )
            except Exception:
                pass
            console.print("[bold green]✅ Rekod disimpan ke data/ps2_bsky_stories_history.db (Auto-padam 24j aktif).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        if lock_token:
            bsky_stories_redis.release_lock("b20_bsky_story_post", lock_token)


if __name__ == "__main__":
    main()
