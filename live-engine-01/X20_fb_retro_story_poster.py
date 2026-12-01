#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI #5: FB PAGE STORIES 24-JAM BERMUZIK (X20)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-01/X20_fb_retro_story_poster.py
#
# FUNGSI UTAMA (MOD HIBRID 50% KAD GRAFIK MINIMALIS / 50% KAD FOTO + TEKS BERTINDIH):
# 1. Enjin Visual Hibrid 1080x1920 (Pillow + Integrasi X18 Unsplash):
#    - 50% Kad Foto Sebenar + Teks Bertindih (`STYLE_PHOTO_OVERLAY_STORY`):
#      Menarik foto Unsplash mengikut mood/topik melalui X18, tapisan pantas OpenCV,
#      potongan tengah 1080x1920, lapisan gelap lutsinar (Dark Gradient Overlay),
#      kredit jurugambar rasmi, & kunci anti-ulangan 180 hari.
#    - 50% Kad Teks & Grafik Minimalis (4 Gaya Sedia Ada):
#      `STYLE_MOOD_ATMOSPHERE`, `STYLE_NOW_PLAYING_VIBE`, `STYLE_COMMUNITY_VERSUS`,
#      dan `STYLE_Y2K_CRT_CAPSULE`.
# 2. 4 Mood Penalaan Stabil (Stateless 1 Tugasan = 1 Panggilan | Bergilir Setiap Post):
#    - M1_FAKTA_SANTAI      (temp=0.30, top_p=0.80, top_k=25, repeat_penalty=1.15)
#    - M2_REFLEKSI_HARIAN   (temp=0.38, top_p=0.84, top_k=30, repeat_penalty=1.16)
#    - M3_SEMBANG_KOMUNITI  (temp=0.45, top_p=0.86, top_k=35, repeat_penalty=1.15)
#    - M4_NOSTALGIA_HIDUP   (temp=0.52, top_p=0.88, top_k=40, repeat_penalty=1.16)
# 3. 18 Tema Penceritaan Luas & 16 Topik Debat Komuniti:
#    Meliputi gaya hidup santai di Malaysia, kopi/teh tarik, cuaca hujan,
#    lepas kerja, lepak mamak, balik kampung, kenangan sekolah, muzik & retro.
# 4. Video Story 15 Saat Bermuzik (`X15` + `imageio_ffmpeg`) & Meta Graph API:
#    - Laluan Utama: `/{page-id}/video_stories` (3 fasa: start -> upload -> finish).
#    - Sandaran Automatik: `/{page-id}/photo_stories` jika video gagal.
# ==============================================================================

import argparse
import hashlib
import hmac
import importlib
import inspect
import json
import os
import random
import re
import sqlite3
import shutil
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
# PENYEDIAAN LALUAN, .ENV.LOCAL & IMPORT MODUL TERAS (X01, X04-X06, X15, X18)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
for p in [CURRENT_DIR, PROJECT_ROOT]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

_x18_mod: Any = importlib.import_module("X18_unsplash_curated_fetcher")
getattr(_x18_mod, "_load_env_local_if_present")()

cfg: Any = importlib.import_module("X01_config")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
_x15_mod: Any = importlib.import_module("X15_reels_audio_beat_engine")

PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
prepare_reels_music_track: Any = getattr(_x15_mod, "prepare_reels_music_track")
mark_music_track_used: Any = getattr(_x15_mod, "mark_music_track_used")

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")
mark_rejected_face_photos_180d: Any = getattr(_x18_mod, "mark_rejected_face_photos_180d")
mark_unsplash_photos_used_6_months: Any = getattr(_x18_mod, "mark_unsplash_photos_used_6_months")


# Ruang nama khusus Facebook Stories pada Upstash Redis & Upstash Vector
stories_redis = PS2RedisShardedManager(namespace="ps2n_stories")
stories_vector = PS2VectorShardedManager(namespace="ps2n_stories")

# ==============================================================================
# KONFIGURASI PRODUKSI X20
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "x20_story_run"

STORIES_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_stories_history.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "x20_last_story_post.json"

# Kawalan Kuota Dinamik: 1-2 Story Setiap 2-3 Hari (66 Jam) jika tanpa --force
STORIES_QUOTA_KEY: str = "fb_stories_dynamic_cycle"
STORY_DURATION_SEC: float = 15.0
STORY_WIDTH: int = 1080
STORY_HEIGHT: int = 1920

# Kawalan Teks Kad Story (Padat, Jelas & Mudah Dibaca pada Skrin Telefon)
STORY_TEXT_MIN_CHARS: int = 85
STORY_TEXT_MAX_CHARS: int = 135
STORY_EXACT_COOLDOWN_DAYS: int = 180

# Had Saiz SQLite < 30 MB untuk GitHub
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024

# 4 Gaya Kad Teks & Grafik Minimalis (50%) + 1 Gaya Kad Foto Sebenar Bertindih (50%)
MINIMALIST_STORY_STYLES: List[str] = [
    "STYLE_MOOD_ATMOSPHERE",
    "STYLE_NOW_PLAYING_VIBE",
    "STYLE_COMMUNITY_VERSUS",
    "STYLE_Y2K_CRT_CAPSULE",
]
PHOTO_OVERLAY_STYLE: str = "STYLE_PHOTO_OVERLAY_STORY"


# ==============================================================================
# 4 MOOD PENALAAN STABIL UNTUK TEXT-ONLY (BERGILIR SETIAP POST)
# ==============================================================================
STORY_PERSONA_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_SANTAI",
        "label": "Mood 1 :: Nota Ringkas & Fakta Santai",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Tulis ayat yang ringkas, jelas, bersahaja, dan terus ke maksud tanpa bunga bahasa berlebihan."
        ),
    },
    {
        "mood_id": "M2_REFLEKSI_HARIAN",
        "label": "Mood 2 :: Refleksi Hidup & Ketenangan",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya renungan matang lelaki Malaysia berusia 35 tahun tentang nikmat rehat, ketenangan minda, "
            "dan menghargai detik kecil dalam kehidupan seharian."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Mesra & Tanya Khabar",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya borak santai macam member lama menyapa pengikut di Story dengan nada ramah atau soalan ringan."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP",
        "label": "Mood 4 :: Nostalgia Kenangan Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya penceritaan yang menggamit kenangan zaman remaja, sekolah, lepak bersama kawan-kawan, "
            "dan suasana santai era 2000-an di Malaysia."
        ),
    },
]


# ==============================================================================
# 18 TEMA PENCERITAAN LUAS (GAYA HIDUP MALAYSIA, KENANGAN, MUZIK & RETRO)
# ==============================================================================
DIVERSE_STORY_TOPICS: List[Dict[str, Any]] = [
    {
        "topic_id": "LIFE_KOPI_REHAT",
        "category": "GAYA_HIDUP_SANTAI",
        "prompt_angle": "Nikmat secawan kopi atau teh tarik panas waktu rehat untuk segarkan semula fikiran.",
        "facts": "Secawan kopi panas atau teh tarik di kedai kopi tempatan sering menjadi terapi ringkas di tengah kesibukan kerja.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_HUJAN_TENANG",
        "category": "SUASANA_CUACA",
        "prompt_angle": "Suasana hujan renyai di Malaysia yang menyejukkan udara dan buat hati rasa damai.",
        "facts": "Bunyi hujan turun di luar rumah memberikan ketenangan semula jadi dan membuatkan suasana rehat terasa lebih nyaman.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_RAINY_NIGHT_MOOD", "UNSPLASH_NATURE_SERENITY"],
    },
    {
        "topic_id": "LIFE_LEPAS_KERJA",
        "category": "TERAPI_MINDA",
        "prompt_angle": "Perasaan lega bila tamat waktu kerja, sampai rumah dan dapat rehat tanpa memikirkan tugasan.",
        "facts": "Selepas seharian bekerja keras, ruang rehat yang tenang di rumah sangat penting untuk memulihkan tenaga.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_CYBER_NEON_CITY"],
    },
    {
        "topic_id": "LIFE_MEMORI_SEKOLAH",
        "category": "KENANGAN_ZAMAN_DULU",
        "prompt_angle": "Mengimbau zaman balik sekolah tahun 2000-an—singgah kedai runcit dan lepak santai tanpa stres kerja.",
        "facts": "Zaman persekolahan tahun 2000-an penuh dengan kenangan ringkas bersama rakan sebaya sebelum komitmen dewasa bermula.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_PORT_MAMAK",
        "category": "BUDAYA_LEPAK",
        "prompt_angle": "Budaya lepak kedai mamak di Malaysia—order air segelas tapi bersembang macam-macam cerita sampai lewat.",
        "facts": "Kedai mamak menjadi tempat pertemuan paling santai untuk bertanya khabar kawan lama dan berkongsi cerita hidup.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_BALIK_KAMPUNG",
        "category": "PERJALANAN_TENANG",
        "prompt_angle": "Suasana memandu santai pulang ke kampung halaman sambil ditemani lagu-lagu lama di radio kereta.",
        "facts": "Perjalanan pulang ke kampung sentiasa membawa rasa teruja dan mengubat rindu kepada suasana tenang desa.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_SEMANGAT_HARIAN",
        "category": "MOTIVASI_HARIAN",
        "prompt_angle": "Pesan ringkas supaya melangkah tenang hari ini, selesaikan satu perkara pada satu masa tanpa terburu-buru.",
        "facts": "Ketenangan dalam merancang tugasan harian membantu kita kekal fokus dan tidak mudah tertekan.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_KAWAN_LAMA",
        "category": "PERSAHABATAN",
        "prompt_angle": "Bila umur makin meningkat, makin jarang berjumpa kawan lama tapi sekali bersembang tetap mesra macam dulu.",
        "facts": "Persahabatan sejati tidak luntur walaupun masing-masing sibuk dengan kerjaya dan keluarga sendiri.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_RUANG_HOBI",
        "category": "TERAPI_HOBI",
        "prompt_angle": "Pentingnya ada satu sudut hobi kecil di rumah sebagai tempat melepaskan penat selepas seharian bekerja.",
        "facts": "Meluangkan masa sekejap untuk hobi kegemaran membantu menyegarkan semula emosi dan kreativiti diri.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_DESK_SETUP_RGB", "UNSPLASH_COZY_COFFEE_DESK"],
    },
    {
        "topic_id": "LIFE_KETENANGAN_MALAM",
        "category": "SUASANA_MALAM",
        "prompt_angle": "Suasana malam yang tenang bila jalan raya mulai lengang dan fikiran boleh berehat seketika.",
        "facts": "Waktu malam yang sunyi memberi ruang terbaik untuk berehat dan menenangkan fikiran sebelum hari esok.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_CYBER_NEON_CITY", "UNSPLASH_RAINY_NIGHT_MOOD"],
    },
    {
        "topic_id": "LIFE_JUADAH_RINGKAS",
        "category": "SELERA_MALAYSIA",
        "prompt_angle": "Juadah ringkas macam nasi lemak bungkus atau mi panas tetap jadi pilihan paling padu bila perut lapar.",
        "facts": "Makanan tempatan yang ringkas sering membangkitkan selera dan kenangan zaman membesar di Malaysia.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "LIFE_HUJUNG_MINGGU",
        "category": "HUJUNG_MINGGU",
        "prompt_angle": "Suasana hujung minggu di Malaysia—sama ada keluar cari makan bersama keluarga atau lepak santai di rumah.",
        "facts": "Hujung minggu menjadi masa berkualiti untuk berehat daripada jadual kerja harian.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_NOSTALGIC_STREETS"],
    },
    {
        "topic_id": "MUSIC_THERAPY_CHILL",
        "category": "ALUNAN_MUZIK",
        "prompt_angle": "Kuasa muzik latar yang mampu menukar mood penat menjadi tenang dalam masa beberapa minit.",
        "facts": "Alunan muzik instrumental membantu meredakan tekanan dan mencipta suasana santai di ruang rehat.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "MUSIC_LAGU_ERA_2000",
        "category": "NOSTALGIA_MUZIK",
        "prompt_angle": "Lagu-lagu era 2000-an punya aura tersendiri—sekali dengar terus teringat zaman remaja dulu.",
        "facts": "Muzik era 2000-an kekal malar segar dan sering menggamit memori indah zaman sekolah dan kolej.",
        "preferred_styles": ["STYLE_NOW_PLAYING_VIBE", "STYLE_Y2K_CRT_CAPSULE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO"],
    },
    {
        "topic_id": "TECH_KHAZANAH_LAMA",
        "category": "KOLEKSI_BERHARGA",
        "prompt_angle": "Barang lama yang dijaga elok bukan sekadar objek, tapi menyimpan cerita zaman kita membesar.",
        "facts": "Barangan klasik era 2000-an mempunyai nilai sentimental yang tinggi bagi generasi berusia 30-an.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_VINYL_RETRO_AUDIO", "UNSPLASH_RETRO_GAMING"],
    },
    {
        "topic_id": "RETRO_NOSTALGIA_TOUCH",
        "category": "NOSTALGIA_RETRO",
        "prompt_angle": "Bunyi kipas konsol lama dan skrin TV klasik sentiasa ada tempat istimewa dalam memori geng era 2000-an.",
        "facts": "Konsol klasik PlayStation 2 menjadi simbol hiburan ruang tamu paling ikonik bagi generasi 2000-an.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_NOW_PLAYING_VIBE"],
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_ARCADE_CRT"],
    },
    {
        "topic_id": "RETRO_MAIN_BERDUA",
        "category": "LEPAK_RETRO",
        "prompt_angle": "Seronoknya zaman lepak main berdua depan satu skrin TV tanpa perlu sambungan internet laju.",
        "facts": "Hiburan luar talian bersama adik-beradik dan kawan di ruang tamu mencipta kemeriahan sebenar.",
        "preferred_styles": ["STYLE_Y2K_CRT_CAPSULE", "STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_RETRO_GAMING", "UNSPLASH_DESK_SETUP_RGB"],
    },
    {
        "topic_id": "LIFE_SYUKUR_HARI_INI",
        "category": "RENUNGAN_SANTAI",
        "prompt_angle": "Walaupun jadual harian padat, sempat tarik nafas dan bersyukur dengan apa yang ada sudah cukup bermakna.",
        "facts": "Menghargai detik tenang di tengah kesibukan menjadikan hidup terasa lebih seimbang.",
        "preferred_styles": ["STYLE_MOOD_ATMOSPHERE"],
        "unsplash_categories": ["UNSPLASH_NATURE_SERENITY"],
    },
]


# ==============================================================================
# 16 TOPIK DEBAT "PILIH MANA SATU?" (PELBAGAI KATEGORI HARIAN & RETRO)
# ==============================================================================
VERSUS_POLL_TOPICS: List[Dict[str, str]] = [
    {
        "vs_id": "VS_KOPI_TEH",
        "question": "Waktu santai macam ni, korang team mana satu?",
        "option_a": "KOPI PANAS KAW",
        "option_b": "TEH TARIK AIS",
    },
    {
        "vs_id": "VS_HUJAN_MODE",
        "question": "Bila luar hujan lebat, mana lagi syok buat?",
        "option_a": "TARIK SELIMUT TIDUR",
        "option_b": "LAYAN MOVIE / MUZIK",
    },
    {
        "vs_id": "VS_LEPAK_PORT",
        "question": "Malam minggu korang lagi suka port mana?",
        "option_a": "LEPAK KEDAI MAMAK",
        "option_b": "SANTAI KAT RUMAH",
    },
    {
        "vs_id": "VS_CUTI_ESCAPE",
        "question": "Kalau dapat cuti 3 hari, mana pilihan hati?",
        "option_a": "PANTAI & ANGIN LAUT",
        "option_b": "BUKIT & HUTAN SEJUK",
    },
    {
        "vs_id": "VS_JADUAL_HIDUP",
        "question": "Korang sebenarnya spesis yang mana satu?",
        "option_a": "BANGUN AWAL PAGI",
        "option_b": "BURUNG HANTU MALAM",
    },
    {
        "vs_id": "VS_MAKAN_MALAM",
        "question": "Menu wajib bila perut lapar lewat malam?",
        "option_a": "NASI GORENG KAMPUNG",
        "option_b": "MAGGI KARI TELUR",
    },
    {
        "vs_id": "VS_SARAPAN_PAGI",
        "question": "Sarapan pagi paling padu kat Malaysia?",
        "option_a": "NASI LEMAK BUNGKUS",
        "option_b": "ROTI CANAI BANJIR",
    },
    {
        "vs_id": "VS_LAGU_MOOD",
        "question": "Tengah memandu jauh, lagu mana lagi layan?",
        "option_a": "LAGU ERA 2000-AN",
        "option_b": "MUZIK CHILL SANTAI",
    },
    {
        "vs_id": "VS_BALIK_KAMPUNG",
        "question": "Kalau balik kampung, korang lagi suka laluan mana?",
        "option_a": "LEBUHRAYA TERUS",
        "option_b": "JALAN LAMA SANTAI",
    },
    {
        "vs_id": "VS_CUACA_MALAYSIA",
        "question": "Suasana mana paling kena dengan mood korang?",
        "option_a": "PETANG REDUP BERANGIN",
        "option_b": "MALAM SUNYI TENANG",
    },
    {
        "vs_id": "VS_HIBURAN_MALAM",
        "question": "Lepas penat kerja seharian, mana pilihan korang?",
        "option_a": "TENGOK BOLA LIVE",
        "option_b": "REHAT AWAL KAT BILIK",
    },
    {
        "vs_id": "VS_ERA_HIBURAN",
        "question": "Hiburan mana yang paling melekat kat jiwa?",
        "option_a": "KLASIK ERA 2000-AN",
        "option_b": "MODEN SERBA PANTAS",
    },
    {
        "vs_id": "VS_GAYA_MAIN",
        "question": "Bila layan game klasik, mana lagi best?",
        "option_a": "MAIN SORANG FOKUS",
        "option_b": "BERDUA KECOH SEKALI",
    },
    {
        "vs_id": "VS_KONSOL_LEGEND",
        "question": "Geng retro Malaysia, mana pilihan korang?",
        "option_a": "PS2 FAT (LEGEND)",
        "option_b": "PS2 SLIM (RINGKAS)",
    },
    {
        "vs_id": "VS_MINUMAN_PETANG",
        "question": "Minum petang paling ngam pekena apa?",
        "option_a": "PISANG GORENG PANAS",
        "option_b": "KARIPAP & TEH O",
    },
    {
        "vs_id": "VS_GAYA_CUTI",
        "question": "Hujung minggu ideal bagi korang macam mana?",
        "option_a": "JALAN CARI MAKAN",
        "option_b": "REHAT PENUH KAT RUMAH",
    },
]

# Penapis perkataan Indonesia supaya kekal 100% Bahasa Melayu Malaysia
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
# 1. KONTEKS MASA MALAYSIA (MYT) & PALET WARNA DINAMIK
# ==============================================================================
def get_dynamic_myt_story_context() -> Dict[str, Any]:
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
        allowed_cues = "pagi ni, hari ni"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
        palette = {
            "bg_top": (28, 42, 68),
            "bg_bottom": (146, 86, 56),
            "accent": (255, 198, 108),
            "card_bg": (20, 28, 44),
        }
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        badge = "REHAT TENGAH HARI"
        allowed_cues = "tengah hari ni, hari ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
        palette = {
            "bg_top": (18, 66, 82),
            "bg_bottom": (38, 118, 122),
            "accent": (124, 240, 214),
            "card_bg": (14, 38, 48),
        }
    elif 15 <= hour < 19:
        period = "Petang"
        badge = "SANTAI PETANG"
        allowed_cues = "petang ni, hari ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
        palette = {
            "bg_top": (48, 32, 72),
            "bg_bottom": (166, 74, 88),
            "accent": (255, 174, 138),
            "card_bg": (28, 20, 44),
        }
    elif 19 <= hour < 23:
        period = "Malam"
        badge = "MOOD MALAM"
        allowed_cues = "malam ni, malam-malam macam ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
        palette = {
            "bg_top": (16, 22, 54),
            "bg_bottom": (64, 30, 102),
            "accent": (118, 206, 255),
            "card_bg": (14, 18, 38),
        }
    else:
        period = "Lewat Malam"
        badge = "LEWAT MALAM"
        allowed_cues = "lewat malam ni, malam ni"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"
        palette = {
            "bg_top": (10, 14, 32),
            "bg_bottom": (26, 36, 68),
            "accent": (144, 184, 255),
            "card_bg": (10, 14, 26),
        }

    ts_display = f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | {now.strftime('%I:%M %p')} MYT"
    short_header = f"{days_bm[wd].upper()} • {now.day:02d} {months_bm[now.month - 1][:3].upper()} • {now.strftime('%I:%M %p')}"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "hour": hour,
        "day_name": days_bm[wd],
        "period": period,
        "badge": badge,
        "allowed_cues": allowed_cues,
        "forbidden_regex": forbidden_re,
        "timestamp_display": ts_display,
        "short_header": short_header,
        "palette": palette,
    }


# ==============================================================================
# 2. PENARIK FOTO UNSPLASH PANTAS (UNTUK 50% KAD FOTO + TEKS BERTINDIH)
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


def fetch_single_clean_story_photo(
    topic_obj: Dict[str, Any],
    work_dir: Path,
    dry_run: bool = False,
) -> Tuple[Optional[Dict[str, Any]], str, str]:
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
        console.print(f"[yellow]⚠️ Gagal tarik foto Unsplash untuk Story ({exc}). Beralih ke kad grafik...[/yellow]")
        return None, chosen_cat, chosen_q

    candidates: List[Dict[str, Any]] = list(pkg.get("photos") or [])
    reserve_pool: List[Dict[str, Any]] = list(pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pkg.get("seen_ids") or []) if i)
    rejected_ids: List[str] = []

    candidates.sort(key=lambda x: 1 if int(x.get("height", 0)) >= int(x.get("width", 0)) else 0, reverse=True)

    for _ in range(3):
        for ph in candidates:
            pid = str(ph.get("id", ""))
            local_p = Path(ph["local_path"])
            if not local_p.exists():
                continue
            if _detect_front_face_opencv(local_p):
                if pid and pid not in rejected_ids:
                    rejected_ids.append(pid)
                continue

            if rejected_ids and not dry_run:
                mark_rejected_face_photos_180d(rejected_ids, post_uid="x20_story_face_reject")
            return ph, chosen_cat, chosen_q

        if not reserve_pool:
            break
        candidates, reserve_pool = download_and_prepare_reserve_photos(
            reserve_candidates=reserve_pool,
            work_dir=work_dir / "unsplash_bg",
            needed_count=2,
            seen_batch_sha256=seen_shas,
            existing_ids=seen_ids,
        )

    if rejected_ids and not dry_run:
        mark_rejected_face_photos_180d(rejected_ids, post_uid="x20_story_face_reject")
    return None, chosen_cat, chosen_q


# ==============================================================================
# 3. ENJIN PENJANA STATELESS (1 TUGASAN = 1 PANGGILAN | 4 MOOD STABIL)
# ==============================================================================
def _invoke_stateless_story_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = 150,
) -> Dict[str, Any]:
    """
    Pemprosesan Berasingan Tanpa Sejarah Chat (1 Tugasan = 1 Panggilan Stateless):
    - Menetapkan semula memori KV cache (`reset()`) sebelum panggilan.
    - Menghantar senarai `messages` baharu (`[system, user]`) tanpa sejarah chat.
    - Mengunci parameter tepat (`temperature`, `top_p`, `top_k`, `repeat_penalty`).
    """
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
            max_tokens=max_tokens,
        )
        raw_text = str(resp["choices"][0]["message"]["content"] or "")
        usage = resp.get("usage") or {}
        comp_tokens = int(usage.get("completion_tokens") or max(1, len(raw_text) // 4))
        elapsed = round(time.perf_counter() - t0, 2)
        tok_s = round(comp_tokens / max(0.01, elapsed), 1)
        return {
            "raw_text": raw_text,
            "elapsed_sec": elapsed,
            "completion_tokens": comp_tokens,
            "tok_per_sec": tok_s,
        }

    sig = inspect.signature(llm_engine.generate_chat)
    kwargs: Dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "temperature": temp,
        "max_tokens": max_tokens,
    }
    if "top_p" in sig.parameters:
        kwargs["top_p"] = top_p
    if "top_k" in sig.parameters:
        kwargs["top_k"] = top_k
    if "repeat_penalty" in sig.parameters:
        kwargs["repeat_penalty"] = rep_pen
    return llm_engine.generate_chat(**kwargs)


def _clean_story_text_bm(raw_text: str, self_ref: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    text = clean_and_scrub_bm_story(text, max_chars=220)
    text = re.sub(r"^(?:story|nota|kapsyen|status|hasil|output)[,\s:!]+", "", text, flags=re.IGNORECASE).strip()

    for pattern, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\b(aku|saya)\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"[^\x20-\x7E]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _build_failsafe_story_line(
    topic_obj: Dict[str, Any],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
) -> str:
    period_low = cal_ctx["period"].lower()
    tid = topic_obj["topic_id"]
    song = str(music_info.get("title", "muzik santai"))

    fallbacks: Dict[str, List[str]] = {
        "LIFE_KOPI_REHAT": [
            f"Secawan kopi panas waktu {period_low} macam ni memang ngam untuk tenangkan kepala sekejap.",
            "Rehat lima minit layan teh tarik dulu geng, kerja banyak mana pun kepala kena bagi ruang bernafas.",
        ],
        "LIFE_HUJAN_TENANG": [
            "Cuaca redup dengan hujan renyai memang buat fikiran rasa tenang dan menggamit memori lama.",
            f"Bunyi hujan di luar dengan alunan {song} memang kombinasi paling damai {period_low} ni.",
        ],
        "LIFE_LEPAS_KERJA": [
            "Masa paling mahal adalah bila dapat duduk relaks di rumah tanpa fikir hal kerja langsung.",
            "Tarik nafas dalam-dalam geng, bagi ruang kat diri sendiri untuk rehat secukupnya hari ni.",
        ],
        "LIFE_MEMORI_SEKOLAH": [
            "Zaman balik sekolah dulu tak ada duit banyak pun hati tetap rasa cukup dan gembira.",
            "Kadang-kadang rindu betul suasana santai tahun 2000-an masa semua benda rasa ringkas.",
        ],
        "LIFE_PORT_MAMAK": [
            "Order teh tarik segelas kat kedai mamak tapi sembang dengan member sampai berjam-jam tak sedar masa.",
            "Port lepak paling legend kat Malaysia tetap kedai mamak bila berkumpul dengan geng lama.",
        ],
        "LIFE_BALIK_KAMPUNG": [
            "Dapat memandu santai balik kampung sambil layan lagu lama memang ubat paling mujarab hilangkan stres.",
            "Suasana tenang kat kampung sentiasa buat hati rasa lapang dari hiruk-pikuk bandar.",
        ],
        "LIFE_SEMANGAT_HARIAN": [
            "Jalan perlahan-lahan pun tak apa geng, janji setiap hari ada kemajuan dan hati kekal tenang.",
            "Fokus satu perkara pada satu masa, insya-Allah urusan hari ni dipermudahkan.",
        ],
        "LIFE_KAWAN_LAMA": [
            "Makin meningkat umur makin jarang jumpa kawan lama, tapi sekali berborak tetap mesra macam dulu.",
            "Sahabat zaman susah senang dulu sentiasa ada tempat istimewa dalam ingatan kita.",
        ],
        "LIFE_RUANG_HOBI": [
            "Simpan satu hobi kecil kat rumah sebagai terapi untuk sejukkan kepala lepas penat bekerja.",
            "Luangkan masa sekejap buat benda yang kita minat supaya emosi kekal segar.",
        ],
        "LIFE_KETENANGAN_MALAM": [
            "Bila malam makin sunyi dan lampu dah malap, itulah masa terbaik untuk tenangkan fikiran.",
            "Rehatkan badan dan minda malam ni supaya esok bangun dengan tenaga baharu.",
        ],
        "LIFE_JUADAH_RINGKAS": [
            "Nasi lemak bungkus panas dengan kopi o pun dah cukup buat hati rasa bahagia hari ni.",
            "Juadah ringkas tempatan tetap juara bila perut mula berbunyi waktu santai.",
        ],
        "LIFE_HUJUNG_MINGGU": [
            "Hujung minggu ni korang plan keluar jalan cari makan ke lagi suka lepak santai kat rumah?",
            "Selamat berhujung minggu semua, manfaatkan masa rehat bersama keluarga tersayang.",
        ],
        "MUSIC_THERAPY_CHILL": [
            f"Layan rentak '{song}' kejap, biar alunan muzik ni sejukkan kepala yang tengah serabut.",
            f"Muzik yang kena dengan jiwa memang boleh ubah terus suasana {period_low} jadi lebih tenang.",
        ],
        "MUSIC_LAGU_ERA_2000": [
            "Lagu-lagu era 2000-an memang ada aura lain, sekali dengar terus terbayang zaman remaja dulu.",
            "Playlist lagu lama tetap jadi peneman setia waktu memandu atau berehat kat rumah.",
        ],
        "TECH_KHAZANAH_LAMA": [
            "Barang lama yang dijaga elok bukan sekadar koleksi, tapi menyimpan cerita zaman kita membesar.",
            "Setiap generasi ada kenangan tersendiri yang buat kita tersenyum bila teringat semula.",
        ],
        "RETRO_NOSTALGIA_TOUCH": [
            "Bunyi kipas konsol lama pun dah cukup buat geng era 2000-an tersenyum sorang-sorang.",
            "Teknologi makin canggih, tapi jiwa hiburan klasik era dulu tetap tak terganti.",
        ],
        "RETRO_MAIN_BERDUA": [
            "Zaman lepak main berdua depan satu TV tanpa internet laju tetap jadi kenangan paling meriah.",
            "Dapat luangkan masa santai kat ruang tamu bersama keluarga memang nikmat tak ternilai.",
        ],
        "LIFE_SYUKUR_HARI_INI": [
            "Sempat tarik nafas tenang dan bersyukur dengan rezeki hari ni pun dah satu nikmat besar.",
            "Semoga segala urusan korang hari ni berjalan lancar dan dipermudahkan.",
        ],
    }
    choices = fallbacks.get(tid, fallbacks["LIFE_LEPAS_KERJA"])
    return random.choice(choices)


def generate_diverse_story_caption(
    visual_style: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    chosen_mood: Dict[str, Any],
    recent_stories: List[Dict[str, Any]],
) -> Tuple[str, str, Dict[str, Any]]:
    """
    Menjana ayat ringkas untuk kad Story 24-jam (75 - 165 aksara, tanpa emoji)
    menggunakan Pemprosesan Berasingan Tanpa Sejarah Chat (1 Tugasan = 1 Panggilan)
    dan 4 Mood Penalaan Stabil.
    """
    if visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        q_text = versus_obj["question"]
        q_hash = hashlib.sha256(q_text.lower().encode("utf-8")).hexdigest()
        return q_text, q_hash, {
            "source": "VERSUS_CURATED",
            "mood_id": chosen_mood["mood_id"],
            "chars": len(q_text),
        }

    self_ref = random.choice(["admin", "min"])
    photo_hint = ""
    if bg_photo and bg_photo.get("description"):
        photo_hint = f"\nSuasana gambar latar: {str(bg_photo['description'])[:110]}"

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berumur 35 tahun yang matang, santai, "
        "dan mengendalikan halaman 'PS2 Retro Nostalgia'.\n"
        f"MOOD PENULISAN ({chosen_mood['label']}):\n"
        f"{chosen_mood['instruction']}\n\n"
        "PERATURAN WAJIB (STATELESS & ANTI-HALUSINASI):\n"
        "1. Tulis SATU nota pendek (1 ayat padat atau 2 ayat sangat ringkas) untuk Facebook Story 24-jam.\n"
        "2. Terus masuk kepada isi cerita secara kreatif—DILARANG memulakan ayat dengan perkataan 'Malam ni' atau 'Pagi ni'.\n"
        "3. Guna Bahasa Melayu Malaysia harian yang natural (sapa pembaca sebagai 'korang' atau 'geng', "
        f"bahasakan diri sebagai '{self_ref}' jika perlu). DILARANG guna perkataan Indonesia ('ayo', 'bisa', 'banget', 'nggak', 'yuk', 'kalian', 'seru', 'keren').\n"
        f"4. Sekarang waktu {cal_ctx['period']}; elakkan sebarang sapaan waktu yang bercanggah.\n"
        "5. Panjang MESTI antara 90 hingga 130 aksara, diakhiri noktah (.) atau tanda soal (?) yang lengkap, SIFAR emoji, tanpa hashtag, dan tanpa link."
    )

    user_prompt = (
        f"Kategori: {topic_obj['category']}\n"
        f"Idea Utama: {topic_obj['prompt_angle']}\n"
        f"Fakta Ringkas: {topic_obj.get('facts', '')}{photo_hint}\n\n"
        "Tulis 1 nota Story ringkas yang lengkap dan natural dalam Bahasa Melayu Malaysia (90 - 130 aksara, tanpa emoji):"
    )

    # 1 Tugasan = 1 Panggilan Stateless (maksimum 2 cubaan dengan parameter mood kekal)
    for attempt in range(1, 3):
        inf = _invoke_stateless_story_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=chosen_mood,
            max_tokens=150,
        )
        cleaned = _clean_story_text_bm(inf["raw_text"], self_ref=self_ref)

        if len(cleaned) > STORY_TEXT_MAX_CHARS:
            cut_zone = cleaned[:STORY_TEXT_MAX_CHARS]
            last_end = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
            if last_end >= STORY_TEXT_MIN_CHARS - 1:
                cleaned = cut_zone[: last_end + 1].strip()
        if len(cleaned) < STORY_TEXT_MIN_CHARS or len(cleaned) > STORY_TEXT_MAX_CHARS:
            continue
        if cleaned[-1] not in ".!?":
            continue

        low = cleaned.lower()
        if "http://" in low or "https://" in low or re.search(cal_ctx["forbidden_regex"], low):
            continue

        s_hash = hashlib.sha256(low.encode("utf-8")).hexdigest()
        dup_r, _ = stories_redis.is_duplicate_fingerprint(f"story:quote:{s_hash}")
        if dup_r:
            continue

        is_dup_vec, _, vec_shard = stories_vector.check_semantic_duplicate(
            game_title=f"story:{topic_obj['category']}",
            candidate_story=cleaned,
            similarity_threshold=0.80,
            exact_threshold=0.95,
            exact_cooldown_days=60,
            similar_cooldown_days=7,
            now_epoch=cal_ctx["now_epoch"],
        )
        if is_dup_vec:
            continue

        return cleaned, s_hash, {
            "source": "LLM_STATELESS",
            "mood_id": chosen_mood["mood_id"],
            "attempt": attempt,
            "elapsed_sec": inf["elapsed_sec"],
            "tok_per_sec": inf["tok_per_sec"],
            "chars": len(cleaned),
            "vector_shard": vec_shard,
        }

    fb_line = _build_failsafe_story_line(topic_obj, music_info, cal_ctx)
    fb_hash = hashlib.sha256(fb_line.lower().encode("utf-8")).hexdigest()
    return fb_line, fb_hash, {
        "source": "FAILSAFE_SYNTHESIZER",
        "mood_id": chosen_mood["mood_id"],
        "chars": len(fb_line),
        "vector_shard": 0,
    }


# ==============================================================================
# 4. PENJANA KAD VISUAL MENEGAK 1080x1920 (50% FOTO BERTINDIH / 50% GRAFIK)
# ==============================================================================
def _load_truetype_font(size: int, bold: bool = False) -> Any:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        ]
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _create_vertical_gradient(
    width: int,
    height: int,
    top_rgb: Tuple[int, int, int],
    bot_rgb: Tuple[int, int, int],
) -> Image.Image:
    base = Image.new("RGB", (width, height), top_rgb)
    draw = ImageDraw.Draw(base)
    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return base


def _prepare_photo_background_1080x1920(
    photo_path: Path,
    palette: Dict[str, Tuple[int, int, int]],
) -> Image.Image:
    with Image.open(photo_path) as raw_im:
        rgb_im = raw_im.convert("RGB")
        fitted = ImageOps.fit(rgb_im, (STORY_WIDTH, STORY_HEIGHT), method=Image.Resampling.LANCZOS)

    base_rgba = fitted.convert("RGBA")

    tint_rgb = palette["card_bg"]
    grad_overlay = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(grad_overlay)
    for y in range(STORY_HEIGHT):
        norm = abs((y / max(1, STORY_HEIGHT - 1)) - 0.48) * 2.0
        alpha = int(115 + (norm * 75))
        g_draw.line([(0, y), (STORY_WIDTH, y)], fill=(tint_rgb[0], tint_rgb[1], tint_rgb[2], min(210, alpha)))

    composited = Image.alpha_composite(base_rgba, grad_overlay)

    glass_layer = Image.new("RGBA", (STORY_WIDTH, STORY_HEIGHT), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glass_layer)
    accent = palette["accent"]
    gl_draw.rounded_rectangle(
        [(90, 410), (990, 1410)],
        radius=44,
        fill=(10, 14, 24, 178),
        outline=(accent[0], accent[1], accent[2], 230),
        width=4,
    )
    composited = Image.alpha_composite(composited, glass_layer)
    return composited.convert("RGB")


def _draw_centered_wrapped_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    center_x: int,
    start_y: int,
    wrap_chars: int,
    fill: Tuple[int, int, int],
    line_spacing: int = 16,
) -> int:
    lines = textwrap.wrap(text, width=wrap_chars)
    curr_y: int = int(start_y)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        w = int(bbox[2] - bbox[0])
        h = int(bbox[3] - bbox[1])
        draw.text((center_x - (w // 2), curr_y), line, font=font, fill=fill)
        curr_y += h + line_spacing
    return int(curr_y)


def render_story_card_image(
    output_png_path: Path,
    visual_style: str,
    story_text: str,
    topic_obj: Dict[str, Any],
    versus_obj: Optional[Dict[str, str]],
    bg_photo: Optional[Dict[str, Any]],
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
) -> Path:
    output_png_path.parent.mkdir(parents=True, exist_ok=True)
    pal = cal_ctx["palette"]
    accent: Tuple[int, int, int] = pal["accent"]
    card_bg: Tuple[int, int, int] = pal["card_bg"]

    is_photo_mode = bool(
        visual_style == PHOTO_OVERLAY_STYLE
        and bg_photo is not None
        and Path(bg_photo["local_path"]).exists()
    )

    if is_photo_mode and bg_photo is not None:
        img = _prepare_photo_background_1080x1920(Path(bg_photo["local_path"]), pal)
    elif visual_style == "STYLE_Y2K_CRT_CAPSULE":
        img = _create_vertical_gradient(STORY_WIDTH, STORY_HEIGHT, (10, 18, 48), (22, 46, 112))
    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        img = _create_vertical_gradient(STORY_WIDTH, STORY_HEIGHT, (18, 20, 36), (48, 34, 76))
    else:
        img = _create_vertical_gradient(STORY_WIDTH, STORY_HEIGHT, pal["bg_top"], pal["bg_bottom"])

    draw = ImageDraw.Draw(img)

    if not is_photo_mode:
        for y in range(0, STORY_HEIGHT, 8):
            draw.line([(0, y), (STORY_WIDTH, y)], fill=(12, 16, 28))

    font_tag = _load_truetype_font(30, bold=True)
    font_header = _load_truetype_font(28, bold=False)
    font_credit = _load_truetype_font(24, bold=False)
    font_main = _load_truetype_font(52, bold=True)
    font_sub = _load_truetype_font(34, bold=False)
    font_vs = _load_truetype_font(44, bold=True)

    draw.rounded_rectangle([(90, 140), (990, 235)], radius=28, fill=card_bg, outline=accent, width=3)
    _draw_centered_wrapped_text(
        draw,
        f"{cal_ctx['badge']}  •  {cal_ctx['short_header']}",
        font_tag,
        STORY_WIDTH // 2,
        170,
        wrap_chars=42,
        fill=accent,
    )

    if is_photo_mode and bg_photo is not None:
        cat_label = topic_obj["category"].replace("_", " ")
        _draw_centered_wrapped_text(
            draw,
            f"LENSA SANTAI  •  {cat_label}",
            font_tag,
            STORY_WIDTH // 2,
            475,
            wrap_chars=34,
            fill=accent,
        )
        draw.line([(240, 545), (840, 545)], fill=accent, width=3)

        _draw_centered_wrapped_text(
            draw,
            story_text,
            font_main,
            STORY_WIDTH // 2,
            640,
            wrap_chars=24,
            fill=(255, 255, 255),
            line_spacing=22,
        )

        song_note = f"Muzik Latar: {music_info.get('title', 'Chill Instrumental')}"
        _draw_centered_wrapped_text(
            draw,
            song_note,
            font_sub,
            STORY_WIDTH // 2,
            1295,
            wrap_chars=36,
            fill=accent,
        )

        photog = str(bg_photo.get("photographer_name") or "Unsplash Creator").strip()
        _draw_centered_wrapped_text(
            draw,
            f"Foto: {photog} / Unsplash",
            font_credit,
            STORY_WIDTH // 2,
            1485,
            wrap_chars=44,
            fill=(220, 230, 245),
        )

    elif visual_style == "STYLE_COMMUNITY_VERSUS" and versus_obj is not None:
        draw.rounded_rectangle([(90, 340), (990, 1460)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_centered_wrapped_text(
            draw,
            "PILIH MANA SATU?",
            font_tag,
            STORY_WIDTH // 2,
            400,
            wrap_chars=30,
            fill=accent,
        )
        _draw_centered_wrapped_text(
            draw,
            versus_obj["question"],
            font_main,
            STORY_WIDTH // 2,
            490,
            wrap_chars=24,
            fill=(255, 255, 255),
            line_spacing=18,
        )

        draw.rounded_rectangle([(150, 760), (930, 940)], radius=32, fill=(36, 52, 92), outline=accent, width=3)
        _draw_centered_wrapped_text(
            draw,
            f"A :  {versus_obj['option_a']}",
            font_vs,
            STORY_WIDTH // 2,
            822,
            wrap_chars=26,
            fill=(255, 255, 255),
        )

        _draw_centered_wrapped_text(draw, "ATAU", font_tag, STORY_WIDTH // 2, 985, wrap_chars=12, fill=accent)

        draw.rounded_rectangle([(150, 1055), (930, 1235)], radius=32, fill=(58, 36, 86), outline=accent, width=3)
        _draw_centered_wrapped_text(
            draw,
            f"B :  {versus_obj['option_b']}",
            font_vs,
            STORY_WIDTH // 2,
            1117,
            wrap_chars=26,
            fill=(255, 255, 255),
        )

        _draw_centered_wrapped_text(
            draw,
            "Balas Story ni & komen A atau B!",
            font_sub,
            STORY_WIDTH // 2,
            1335,
            wrap_chars=34,
            fill=accent,
        )

    elif visual_style == "STYLE_NOW_PLAYING_VIBE":
        draw.rounded_rectangle([(90, 340), (990, 1460)], radius=44, fill=card_bg, outline=accent, width=4)
        _draw_centered_wrapped_text(
            draw,
            "NOW PLAYING  •  MOOD HARIAN",
            font_tag,
            STORY_WIDTH // 2,
            405,
            wrap_chars=34,
            fill=accent,
        )

        bpm_val = float(music_info.get("bpm") or 100.0)
        bar_count = 22
        bar_w = 18
        gap = 14
        total_bw = bar_count * (bar_w + gap) - gap
        start_bx = (STORY_WIDTH - total_bw) // 2
        base_by = 660
        for i in range(bar_count):
            bar_h = 36 + int(abs(((i * 37 + int(bpm_val)) % 130) - 65) * 2.1)
            bx1 = start_bx + i * (bar_w + gap)
            draw.rounded_rectangle(
                [(bx1, base_by - bar_h), (bx1 + bar_w, base_by)],
                radius=8,
                fill=accent if i % 2 == 0 else (225, 235, 255),
            )

        song_title = str(music_info.get("title", "Retro Chill")).upper()[:30]
        _draw_centered_wrapped_text(
            draw,
            f"Lagu: {song_title} ({int(round(bpm_val))} BPM)",
            font_sub,
            STORY_WIDTH // 2,
            705,
            wrap_chars=34,
            fill=accent,
        )

        _draw_centered_wrapped_text(
            draw,
            f"\"{story_text}\"",
            font_main,
            STORY_WIDTH // 2,
            840,
            wrap_chars=24,
            fill=(255, 255, 255),
            line_spacing=20,
        )

    else:
        draw.rounded_rectangle([(90, 360), (990, 1430)], radius=44, fill=card_bg, outline=accent, width=4)
        cat_label = topic_obj["category"].replace("_", " ")
        _draw_centered_wrapped_text(
            draw,
            f"NOTA SANTAI  •  {cat_label}",
            font_tag,
            STORY_WIDTH // 2,
            430,
            wrap_chars=34,
            fill=accent,
        )

        draw.line([(240, 505), (840, 505)], fill=accent, width=3)

        _draw_centered_wrapped_text(
            draw,
            story_text,
            font_main,
            STORY_WIDTH // 2,
            610,
            wrap_chars=24,
            fill=(255, 255, 255),
            line_spacing=22,
        )

        song_note = f"Muzik Latar: {music_info.get('title', 'Chill Instrumental')}"
        _draw_centered_wrapped_text(
            draw,
            song_note,
            font_sub,
            STORY_WIDTH // 2,
            1315,
            wrap_chars=36,
            fill=accent,
        )

    _draw_centered_wrapped_text(
        draw,
        "PS2 RETRO NOSTALGIA  •  KOMUNITI MALAYSIA",
        font_header,
        STORY_WIDTH // 2,
        1560,
        wrap_chars=44,
        fill=(210, 220, 240),
    )

    img.save(output_png_path, format="PNG")
    return output_png_path


def _resolve_ffmpeg_binary() -> str:
    try:
        iio_ffmpeg = importlib.import_module("imageio_ffmpeg")
        exe = str(iio_ffmpeg.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    sys_exe = shutil.which("ffmpeg")
    if sys_exe:
        return sys_exe
    raise FileNotFoundError("Binari FFmpeg tidak ditemui melalui imageio_ffmpeg atau PATH sistem.")


def render_15s_music_story_video(
    card_png_path: Path,
    audio_clip: Optional[Any],
    output_mp4_path: Path,
    duration_sec: float = STORY_DURATION_SEC,
    music_info: Optional[Dict[str, Any]] = None,
) -> Path:
    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    if audio_clip is not None:
        try:
            audio_clip.close()
        except Exception:
            pass

    ffmpeg_exe = _resolve_ffmpeg_binary()
    m_info = music_info or {}
    raw_path = str(
        m_info.get("file_path")
        or m_info.get("filepath")
        or m_info.get("path")
        or ""
    ).strip()
    fname = str(m_info.get("filename") or "").strip()
    audio_path = Path(raw_path) if raw_path else (PROJECT_ROOT / "assets" / "music" / fname)
    start_sec = max(0.0, float(m_info.get("clip_start_sec") or m_info.get("start_sec") or 0.0))

    if audio_path.exists() and audio_path.is_file():
        for offset in ([start_sec, 0.0] if start_sec > 0 else [0.0]):
            cmd = [
                ffmpeg_exe,
                "-y",
                "-loop", "1",
                "-framerate", "24",
                "-i", str(card_png_path),
                "-ss", f"{offset:.2f}",
                "-t", f"{duration_sec:.2f}",
                "-i", str(audio_path),
                "-t", f"{duration_sec:.2f}",
                "-c:v", "libx264",
                "-tune", "stillimage",
                "-pix_fmt", "yuv420p",
                "-r", "24",
                "-c:a", "aac",
                "-b:a", "192k",
                "-ar", "44100",
                "-ac", "2",
                "-movflags", "+faststart",
                str(output_mp4_path),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode == 0 and output_mp4_path.exists() and output_mp4_path.stat().st_size > 10_000:
                return output_mp4_path

    silent_cmd = [
        ffmpeg_exe,
        "-y",
        "-loop", "1",
        "-framerate", "24",
        "-i", str(card_png_path),
        "-f", "lavfi",
        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", f"{duration_sec:.2f}",
        "-c:v", "libx264",
        "-tune", "stillimage",
        "-pix_fmt", "yuv420p",
        "-r", "24",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(output_mp4_path),
    ]
    res_silent = subprocess.run(silent_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res_silent.returncode != 0 or not output_mp4_path.exists():
        raise RuntimeError(f"FFmpeg gagal menjana video Story: {res_silent.stderr[-250:]}")
    return output_mp4_path


# ==============================================================================
# 5. PENERBIT RASMI FACEBOOK PAGE STORIES (VIDEO_STORIES -> FALLBACK PHOTO_STORIES)
# ==============================================================================
class FacebookPageStoryPublisher:
    def __init__(self) -> None:
        self.app_secret = (getattr(cfg, "PS2N_FB_APP_SECRET", "") or os.getenv("PS2N_FB_APP_SECRET", "")).strip()
        self.page_id = (getattr(cfg, "PS2N_FB_PAGE_ID", "") or os.getenv("PS2N_FB_PAGE_ID", "")).strip()
        self.page_token = (getattr(cfg, "PS2N_FB_PAGE_TOKEN", "") or os.getenv("PS2N_FB_PAGE_TOKEN", "")).strip()
        self.graph_ver = (getattr(cfg, "PS2N_FB_GRAPH_VERSION", "") or os.getenv("PS2N_FB_GRAPH_VERSION", "") or "v26.0").strip()

        if not self.page_id or not self.page_token:
            raise RuntimeError("Kredensial PS2N_FB_PAGE_ID atau PS2N_FB_PAGE_TOKEN tiada.")

    def _auth_params(self) -> Dict[str, str]:
        params: Dict[str, str] = {"access_token": self.page_token}
        if self.app_secret:
            params["appsecret_proof"] = hmac.new(
                self.app_secret.encode("utf-8"),
                self.page_token.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
        return params

    def publish_story(self, video_path: Path, card_png_path: Path) -> Dict[str, str]:
        video_story_url = f"https://graph.facebook.com/{self.graph_ver}/{self.page_id}/video_stories"
        fallback_reason = ""

        try:
            if not video_path.exists():
                raise RuntimeError("Fail video Story tidak dijumpai.")

            file_size = video_path.stat().st_size
            p_start = self._auth_params()
            p_start["upload_phase"] = "start"
            r_start = requests.post(video_story_url, data=p_start, timeout=30)
            j_start = r_start.json()
            if r_start.status_code != 200 or "video_id" not in j_start:
                raise RuntimeError(f"Fasa Start video_stories gagal: {json.dumps(j_start)}")

            video_id = str(j_start["video_id"])
            upload_url = str(j_start["upload_url"])

            with open(video_path, "rb") as vf:
                video_bytes = vf.read()

            r_up = requests.post(
                upload_url,
                headers={
                    "Authorization": f"OAuth {self.page_token}",
                    "offset": "0",
                    "file_size": str(file_size),
                    "Content-Type": "application/octet-stream",
                },
                data=video_bytes,
                timeout=120,
            )
            if r_up.status_code != 200:
                raise RuntimeError(f"Fasa Rupload video_stories gagal (HTTP {r_up.status_code}): {r_up.text[:140]}")

            p_fin = self._auth_params()
            p_fin.update(
                {
                    "upload_phase": "finish",
                    "video_id": video_id,
                }
            )
            r_fin = requests.post(video_story_url, data=p_fin, timeout=45)
            j_fin = r_fin.json()
            if r_fin.status_code != 200 or not j_fin.get("success"):
                raise RuntimeError(f"Fasa Finish video_stories gagal: {json.dumps(j_fin)}")

            story_post_id = str(j_fin.get("post_id") or video_id)
            return {
                "publish_mode": "FB_VIDEO_STORY_MUSIC",
                "fb_post_id": story_post_id,
                "fallback_reason": "",
            }
        except Exception as exc:
            fallback_reason = str(exc)
            console.print(f"[yellow]⚠️ video_stories tidak berjaya ({fallback_reason}). Beralih ke photo_stories...[/yellow]")

        photos_url = f"https://graph.facebook.com/{self.graph_ver}/{self.page_id}/photos"
        photo_story_url = f"https://graph.facebook.com/{self.graph_ver}/{self.page_id}/photo_stories"

        p_up = self._auth_params()
        p_up["published"] = "false"
        with open(card_png_path, "rb") as f_img:
            r_photo = requests.post(
                photos_url,
                data=p_up,
                files={"source": (card_png_path.name, f_img, "image/png")},
                timeout=60,
            )
        j_photo = r_photo.json()
        if r_photo.status_code not in (200, 201) or "id" not in j_photo:
            raise RuntimeError(f"Gagal muat naik foto untuk photo_stories: {json.dumps(j_photo)}")

        photo_id = str(j_photo["id"])
        p_pub = self._auth_params()
        p_pub["photo_id"] = photo_id
        r_ps = requests.post(photo_story_url, data=p_pub, timeout=45)
        j_ps = r_ps.json()
        if r_ps.status_code not in (200, 201) or not j_ps.get("success"):
            raise RuntimeError(f"Gagal kedua-dua video_stories ({fallback_reason}) dan photo_stories ({json.dumps(j_ps)}).")

        return {
            "publish_mode": "FB_PHOTO_STORY_FALLBACK",
            "fb_post_id": str(j_ps.get("post_id") or photo_id),
            "fallback_reason": fallback_reason,
        }


# ==============================================================================
# 6. PENYELARAS REKOD SQLITE (< 30 MB) & PINTU KUOTA
# ==============================================================================
def _clean_sqlite_wal_files(db_path: Path) -> None:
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


class StoriesHistoryCoordinator:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self._init_db(STORIES_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fb_stories_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    publish_mode TEXT NOT NULL,
                    visual_style TEXT NOT NULL,
                    mood_id TEXT DEFAULT '',
                    topic_category TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    story_text TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    music_filename TEXT NOT NULL,
                    music_bpm REAL DEFAULT 0.0,
                    unsplash_photo_id TEXT DEFAULT '',
                    fb_post_id TEXT DEFAULT ''
                )
                """
            )
            cols = [r[1] for r in conn.execute("PRAGMA table_info(fb_stories_history)").fetchall()]
            if "unsplash_photo_id" not in cols:
                conn.execute("ALTER TABLE fb_stories_history ADD COLUMN unsplash_photo_id TEXT DEFAULT ''")
            if "mood_id" not in cols:
                conn.execute("ALTER TABLE fb_stories_history ADD COLUMN mood_id TEXT DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_epoch ON fb_stories_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_hash ON fb_stories_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not STORIES_HISTORY_DB_PATH.exists():
            return
        if STORIES_HISTORY_DB_PATH.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(STORIES_HISTORY_DB_PATH))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(STORIES_HISTORY_DB_PATH)

    def get_recent_stories(self, limit: int = 10) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen = set()
        try:
            for item in stories_redis.get_rolling_history(stream="stories", limit=limit):
                if isinstance(item, dict):
                    h = item.get("story_hash", "")
                    if h and h not in seen:
                        seen.add(h)
                        records.append(item)
        except Exception:
            pass

        if STORIES_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(STORIES_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT post_uid, posted_at_iso, posted_epoch, visual_style,
                           mood_id, topic_category, topic_id, story_text, story_hash
                    FROM fb_stories_history
                    ORDER BY posted_epoch DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    h = d.get("story_hash", "")
                    if h and h not in seen:
                        seen.add(h)
                        records.append(d)
            finally:
                conn.close()

        records.sort(key=lambda x: int(x.get("posted_epoch", 0)), reverse=True)
        return records[:limit]

    def save_record(
        self,
        record: Dict[str, Any],
        music_info: Dict[str, Any],
        bg_photo: Optional[Dict[str, Any]] = None,
        unsplash_cat: str = "",
        unsplash_q: str = "",
    ) -> None:
        post_uid = record["post_uid"]
        photo_id_str = str(bg_photo.get("id", "")) if bg_photo else ""

        conn = sqlite3.connect(str(STORIES_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO fb_stories_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, publish_mode,
                    visual_style, mood_id, topic_category, topic_id, story_text,
                    story_hash, music_filename, music_bpm, unsplash_photo_id, fb_post_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uid,
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["publish_mode"],
                    record["visual_style"],
                    record.get("mood_id", ""),
                    record["topic_category"],
                    record["topic_id"],
                    record["story_text"],
                    record["story_hash"],
                    music_info["filename"],
                    float(music_info.get("bpm", 0.0)),
                    photo_id_str,
                    record["fb_post_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(STORIES_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

        mark_music_track_used(music_info=music_info, post_uid=post_uid)

        if bg_photo is not None and unsplash_cat and unsplash_q:
            mark_unsplash_photos_used_6_months(
                photos=[bg_photo],
                category=unsplash_cat,
                query_str=unsplash_q,
                post_uid=post_uid,
            )

        dynamic_window = random.choice([60 * 3600, 66 * 3600, 72 * 3600])
        stories_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "fb_page_story_24h",
                "published_at": record["posted_epoch"],
                "posted_at_iso": record["posted_at_iso"],
                "publish_mode": record["publish_mode"],
                "fb_post_id": record["fb_post_id"],
                "visual_style": record["visual_style"],
                "mood_id": record.get("mood_id", ""),
                "topic_category": record["topic_category"],
                "music_filename": music_info["filename"],
                "unsplash_photo_id": photo_id_str,
            },
            dedup_fingerprint=f"story:quote:{record['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        stories_redis.record_quota_event(
            quota_name=STORIES_QUOTA_KEY,
            event_id=post_uid,
            window_seconds=dynamic_window,
        )
        stories_redis.push_rolling_history(
            record={
                "post_uid": post_uid,
                "posted_at_iso": record["posted_at_iso"],
                "posted_epoch": record["posted_epoch"],
                "visual_style": record["visual_style"],
                "mood_id": record.get("mood_id", ""),
                "topic_category": record["topic_category"],
                "topic_id": record["topic_id"],
                "story_text": record["story_text"],
                "story_hash": record["story_hash"],
            },
            stream="stories",
            max_items=20,
            also_push_global=False,
        )
        stories_redis.increment_rotation_score("story_visual_styles", record["visual_style"])
        stories_redis.increment_rotation_score("story_topics", record["topic_id"])
        if record.get("mood_id"):
            stories_redis.increment_rotation_score("story_moods", record["mood_id"])

        try:
            stories_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"story:{record['topic_category']}",
                story_text=record["story_text"],
                extra_meta={
                    "source": "fb_page_story_24h",
                    "visual_style": record["visual_style"],
                    "mood_id": record.get("mood_id", ""),
                    "posted_epoch": record["posted_epoch"],
                },
            )
        except Exception:
            pass


def should_execute_story_slot(force_run: bool = False) -> Tuple[bool, str]:
    if force_run:
        return True, "Mod --force aktif (terbit terus mengikut jadual)."

    max_events_cycle = 2 if (datetime.now(tz=MYT).isocalendar().week % 2 == 0) else 1
    window_sec = 66 * 3600

    allowed, used_in_cycle, wait_sec = stories_redis.check_sliding_quota(
        quota_name=STORIES_QUOTA_KEY,
        max_events=max_events_cycle,
        window_seconds=window_sec,
    )
    if not allowed:
        hrs_left = round(wait_sec / 3600.0, 1)
        return (
            False,
            f"Kuota Story sudah dipenuhi ({used_in_cycle}/{max_events_cycle} Story). Tunggu ~{hrs_left} jam lagi.",
        )

    now = datetime.now(tz=MYT)
    remaining_needed = max_events_cycle - used_in_cycle
    hours_left_today = max(1, 23 - max(9, now.hour))
    estimated_remaining_slots = hours_left_today + 24

    prob = min(1.0, max(0.08, remaining_needed / max(1, estimated_remaining_slots)))
    roll = random.random()
    if roll <= prob:
        return (
            True,
            f"Slot rawak Story terpilih (Roll {roll:.2f} <= {prob:.2f}).",
        )
    return (
        False,
        f"Slot jam ini dilangkau secara rawak (Roll {roll:.2f} > {prob:.2f}).",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="X20: Persona AI #5 FB Page Stories 24-Jam Bermuzik")
    parser.add_argument("--dry-run", action="store_true", help="Jana kad & video Story tanpa pos ke Facebook.")
    parser.add_argument("--force", action="store_true", help="Paksa larian tanpa melalui pintu rawak.")
    parser.add_argument(
        "--style",
        type=str,
        default="auto",
        choices=["auto", "photo", "mood", "music", "versus", "retro"],
        help="Gaya kad visual Story (auto = 50%% Foto Bertindih / 50%% Grafik Minimalis).",
    )
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood tertentu (M1_FAKTA_SANTAI, M2_REFLEKSI_HARIAN, M3_SEMBANG_KOMUNITI, M4_NOSTALGIA_HIDUP).",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    cal_ctx = get_dynamic_myt_story_context()

    should_run, gate_msg = should_execute_story_slot(force_run=(args.force or args.dry_run))
    if not should_run:
        console.print(Panel(f"[bold yellow]⏭️ LANGKAU SESI STORY:[/bold yellow] {gate_msg}", border_style="yellow"))
        skip_payload = {
            "status": "SKIPPED_QUOTA_OR_RANDOM_SLOT",
            "reason": gate_msg,
            "posted_at_iso": cal_ctx["now_iso"],
            "fb_post_id": "SKIPPED",
        }
        LAST_OUTPUT_JSON.write_text(json.dumps(skip_payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = stories_redis.acquire_lock("x20_fb_story_post", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses X20 lain sedang aktif. Menghentikan larian.[/yellow]")
            return

    try:
        coordinator = StoriesHistoryCoordinator()
        recent_stories = coordinator.get_recent_stories(limit=10)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PERSONA AI #5 FB STORY 24-JAM BERMUZIK (X20)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['timestamp_display']} | {gate_msg}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih 1 daripada 4 Mood Penalaan Stabil (elak ulang mood terakhir)
        last_mood = recent_stories[0].get("mood_id", "") if recent_stories else ""
        if args.mood:
            chosen_mood = next(
                (m for m in STORY_PERSONA_MOODS if m["mood_id"].lower() == args.mood.strip().lower()),
                random.choice(STORY_PERSONA_MOODS),
            )
        else:
            avail_moods = [m for m in STORY_PERSONA_MOODS if m["mood_id"] != last_mood] or STORY_PERSONA_MOODS
            mood_by_id = {m["mood_id"]: m for m in avail_moods}
            picked_mid = stories_redis.pick_least_used_item(
                pool_name="story_moods",
                candidate_ids=list(mood_by_id.keys()),
                exclude_ids=[last_mood] if last_mood else [],
            )
            chosen_mood = mood_by_id.get(picked_mid or "", random.choice(avail_moods))

        # 2. Pilih Gaya Visual (50% Foto Bertindih vs 50% Grafik Minimalis 4 Gaya)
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
                chosen_style = stories_redis.pick_least_used_item(
                    "story_visual_styles",
                    MINIMALIST_STORY_STYLES,
                ) or random.choice(MINIMALIST_STORY_STYLES)

        recent_topic_ids = [str(r.get("topic_id", "")) for r in recent_stories[:6] if r.get("topic_id")]
        versus_obj: Optional[Dict[str, str]] = None
        if chosen_style == "STYLE_COMMUNITY_VERSUS":
            vs_ids = [v["vs_id"] for v in VERSUS_POLL_TOPICS]
            picked_vs_id = stories_redis.pick_least_used_item(
                "story_topics",
                vs_ids,
                exclude_ids=recent_topic_ids[:4],
            ) or random.choice(vs_ids)
            versus_obj = next((v for v in VERSUS_POLL_TOPICS if v["vs_id"] == picked_vs_id), VERSUS_POLL_TOPICS[0])
            topic_obj = {
                "topic_id": versus_obj["vs_id"],
                "category": "DEBAT_KOMUNITI",
                "prompt_angle": versus_obj["question"],
                "facts": versus_obj["question"],
                "unsplash_categories": ["UNSPLASH_COZY_COFFEE_DESK"],
            }
        elif chosen_style == PHOTO_OVERLAY_STYLE:
            t_ids = [t["topic_id"] for t in DIVERSE_STORY_TOPICS]
            picked_tid = stories_redis.pick_least_used_item(
                "story_topics",
                t_ids,
                exclude_ids=recent_topic_ids[:5],
            ) or random.choice(t_ids)
            topic_obj = next((t for t in DIVERSE_STORY_TOPICS if t["topic_id"] == picked_tid), DIVERSE_STORY_TOPICS[0])
        else:
            matching_topics = [
                t for t in DIVERSE_STORY_TOPICS if chosen_style in t.get("preferred_styles", [])
            ] or DIVERSE_STORY_TOPICS
            t_ids = [t["topic_id"] for t in matching_topics]
            picked_tid = stories_redis.pick_least_used_item(
                "story_topics",
                t_ids,
                exclude_ids=recent_topic_ids[:5],
            ) or random.choice(t_ids)
            topic_obj = next((t for t in matching_topics if t["topic_id"] == picked_tid), matching_topics[0])

        # 3. Jika mod Foto Bertindih terpilih, tarik 1 foto bersih Unsplash melalui X18
        bg_photo: Optional[Dict[str, Any]] = None
        unsplash_cat = ""
        unsplash_q = ""
        if chosen_style == PHOTO_OVERLAY_STYLE:
            with console.status("[bold cyan]1a. Menarik foto latar Unsplash & semakan wajah OpenCV (X18)...[/bold cyan]"):
                bg_photo, unsplash_cat, unsplash_q = fetch_single_clean_story_photo(
                    topic_obj=topic_obj,
                    work_dir=WORK_DIR,
                    dry_run=bool(args.dry_run),
                )
            if bg_photo is None:
                chosen_style = "STYLE_MOOD_ATMOSPHERE"

        # 4. Pilih Muzik Latar 15 Saat daripada assets/music/ (X15)
        with console.status("[bold cyan]1b. Memilih lagu segar dari assets/music/ (15 saat)...[/bold cyan]"):
            audio_clip, music_info = prepare_reels_music_track(target_duration_sec=int(STORY_DURATION_SEC))

        # 5. Jana Nota Story Santai (Stateless 1-Call | 75 - 165 Aksara)
        with console.status("[bold cyan]2. Menjana nota santai Story 24-jam (Stateless 1-Call)...[/bold cyan]"):
            story_text, story_hash, gen_meta = generate_diverse_story_caption(
                visual_style=chosen_style,
                topic_obj=topic_obj,
                versus_obj=versus_obj,
                bg_photo=bg_photo,
                music_info=music_info,
                cal_ctx=cal_ctx,
                chosen_mood=chosen_mood,
                recent_stories=recent_stories,
            )
        llm_engine.unload()

        # 6. Lukis Kad Visual 1080x1920 & Cantum Video 15 Saat Bermuzik
        card_png = WORK_DIR / f"story_card_{cal_ctx['now_epoch']}.png"
        out_mp4 = WORK_DIR / f"story_video_{cal_ctx['now_epoch']}.mp4"
        with console.status("[bold cyan]3. Melukis kad visual 1080x1920 & mencantum video muzik 15s...[/bold cyan]"):
            render_story_card_image(
                output_png_path=card_png,
                visual_style=chosen_style,
                story_text=story_text,
                topic_obj=topic_obj,
                versus_obj=versus_obj,
                bg_photo=bg_photo,
                music_info=music_info,
                cal_ctx=cal_ctx,
            )
            render_15s_music_story_video(
                card_png_path=card_png,
                audio_clip=audio_clip,
                output_mp4_path=out_mp4,
                duration_sec=STORY_DURATION_SEC,
                music_info=music_info,
            )

        mood_params_str = (
            f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']}, "
            f"top_p={chosen_mood['top_p']}, top_k={chosen_mood['top_k']}, "
            f"repeat_penalty={chosen_mood['repeat_penalty']})"
        )
        photo_detail = (
            f"{bg_photo['id']} ({bg_photo['photographer_name']} | '{unsplash_q}')"
            if bg_photo
            else "Mod Grafik Minimalis (Tanpa Foto)"
        )
        summary_tbl = Table(title="Ringkasan Produksi FB Story 24-Jam (X20)", box=box.ROUNDED, header_style="bold yellow")
        summary_tbl.add_column("Komponen", style="bold white")
        summary_tbl.add_column("Butiran", style="cyan")
        summary_tbl.add_row("Mood Penalaan", mood_params_str)
        summary_tbl.add_row("Gaya Visual", chosen_style)
        summary_tbl.add_row("Foto Latar", photo_detail)
        summary_tbl.add_row("Kategori & Topik", f"{topic_obj['category']} ({topic_obj['topic_id']})")
        summary_tbl.add_row("Muzik Latar (15s)", f"{music_info['title']} ({music_info['bpm']} BPM)")
        summary_tbl.add_row("Teks Kad Story", f"{story_text} ({len(story_text)} aksara)")
        console.print(summary_tbl)

        # 7. Terbitkan ke Facebook Page Stories (video_stories -> fallback photo_stories)
        fb_res = {"publish_mode": "DRY_RUN", "fb_post_id": "DRY_RUN", "fallback_reason": ""}
        if not args.dry_run:
            with console.status("[bold cyan]4. Menerbitkan ke Facebook Page Stories (24 Jam)...[/bold cyan]"):
                publisher = FacebookPageStoryPublisher()
                fb_res = publisher.publish_story(video_path=out_mp4, card_png_path=card_png)
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT STORY ({fb_res['publish_mode']})![/bold green] "
                f"ID: [bold white]{fb_res['fb_post_id']}[/bold white]"
            )

        post_uid = f"x20_{cal_ctx['now_epoch']}_{story_hash[:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "publish_mode": fb_res["publish_mode"],
            "visual_style": chosen_style,
            "mood_id": chosen_mood["mood_id"],
            "mood_params": {
                "temperature": chosen_mood["temperature"],
                "top_p": chosen_mood["top_p"],
                "top_k": chosen_mood["top_k"],
                "repeat_penalty": chosen_mood["repeat_penalty"],
            },
            "unsplash_photo_id": str(bg_photo["id"]) if bg_photo else "",
            "photographer": str(bg_photo["photographer_name"]) if bg_photo else "",
            "topic_category": topic_obj["category"],
            "topic_id": topic_obj["topic_id"],
            "game_title": f"Story 24h ({topic_obj['category']})",
            "story_text": story_text,
            "story_bm": story_text,
            "post_caption": story_text,
            "story_hash": story_hash,
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "fb_post_id": fb_res["fb_post_id"],
            "gen_meta": gen_meta,
        }

        if not args.dry_run:
            coordinator.save_record(
                record=final_record,
                music_info=music_info,
                bg_photo=bg_photo,
                unsplash_cat=unsplash_cat,
                unsplash_q=unsplash_q,
            )
            console.print("[bold green]✅ Rekod Story disimpan ke SQLite (<30MB), Redis 180-hari & Vector.[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
    finally:
        if lock_token:
            stories_redis.release_lock("x20_fb_story_post", lock_token)


if __name__ == "__main__":
    main()
