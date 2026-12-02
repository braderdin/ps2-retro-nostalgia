#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI BLUESKY VERTICAL REELS POSTER (B17)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B17_bsky_reels_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Muzik Tempatan `assets/music/` + Analisis Akustik Librosa (Gaya B20):
#    - Menggilirkan koleksi muzik di `assets/music/` melalui jadual terasing
#      dalam `data/ps2_bsky_reels_history.db`.
#    - Mengesan BPM sebenar, cap masa ketukan (beat_timestamps), dan 26 variasi
#      Vibe Bahasa Melayu Malaysia sebagai input suasana penceritaan.
# 2. Penarikan 3-5 Klip Pexels 9:16 + 2 Snapshot/Video @ 384px (1 Gambar/Panggilan):
#    - Setiap video diekstrak tepat 2 snapshot (28% & 72% durasi) -> dimampat
#      ke 384px -> diproses satu gambar demi satu gambar (`llm.reset()` setiap
#      panggilan VLM) dengan rujukan sementara disimpan dalam `temp/b17_ocr_sessions.json`.
#    - Penggantian pintar klip berwajah daripada `reserve_candidates`.
# 3. 4 Mood Penalaan Stabil (temp=0.30 hingga 0.52) + Gaya Diperluaskan:
#    - Setiap panggilan teks menjalankan `llm.reset()` (1 tugasan = 1 panggilan).
#    - Menggabungkan 7 watak harian, 6 sudut pembuka dinamik, babak OCR, dan
#      Vibe Librosa dalam Bahasa Melayu Malaysia santai (<= 285 grapheme).
# 4. Connected Thread 2 Peringkat Bluesky AT Protocol:
#    - Post #1 (Root): Video Reels 1080x1920 (30-50s) di `video.bsky.app`.
#    - Reply #1: 70% Komen Interaksi Komuniti / 30% Promo Shopee Bersasar
#      (baca `data/ps2_shopee_products.db?mode=ro` + External Link Card).
# ==============================================================================

import argparse
import hashlib
import importlib
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import requests
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS PROJEK (TANPA MENULIS KE .DB LAIN)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR):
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

cfg: Any = importlib.import_module("X01_config")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
_vision_mod: Any = importlib.import_module("X07_vision_ocr_analyzer")
_x14_mod: Any = importlib.import_module("X14_pexels_video_fetcher")
_x16_mod: Any = importlib.import_module("X16_reels_video_editor_ocr")

PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
vision_analyzer: Any = getattr(_vision_mod, "vision_analyzer")

PEXELS_REELS_CATEGORIES: Dict[str, Any] = getattr(_x14_mod, "PEXELS_REELS_CATEGORIES")
build_cinematic_visual_brief: Any = getattr(_x16_mod, "build_cinematic_visual_brief")
render_vertical_reels_video: Any = getattr(_x16_mod, "render_vertical_reels_video")

AudioFileClip: Any
VideoFileClip: Any
try:
    _mpy: Any = importlib.import_module("moviepy")
    AudioFileClip = getattr(_mpy, "AudioFileClip")
    VideoFileClip = getattr(_mpy, "VideoFileClip")
except Exception:
    _mpy_ed: Any = importlib.import_module("moviepy.editor")
    AudioFileClip = getattr(_mpy_ed, "AudioFileClip")
    VideoFileClip = getattr(_mpy_ed, "VideoFileClip")

# ==============================================================================
# KONFIGURASI TERASING UNTUK B17 (BLUESKY VERTICAL REELS)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "b17_reels_run"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Satu-satunya fail pangkalan data Baca & Tulis untuk B17
BSKY_REELS_DB_PATH: Path = DATA_DIR / "ps2_bsky_reels_history.db"
# Pangkalan data Shopee dibuka dalam mod READ-ONLY (?mode=ro) sahaja
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

# Fail rujukan sementara dalam /temp/
OCR_SESSIONS_JSON: Path = TEMP_DIR / "b17_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "b17_last_bsky_reels.json"

# Ruang nama Redis & Vector eksklusif untuk B17
bsky_reels_redis = PS2RedisShardedManager(namespace="ps2n_bsky_reels")
bsky_reels_vector = PS2VectorShardedManager(namespace="ps2n_bsky_reels")

# Arahkan rujukan modul X14 ke ruang nama & DB B17 supaya tiada sentuhan pada DB X17
setattr(_x14_mod, "reels_redis", bsky_reels_redis)
setattr(_x14_mod, "reels_vector", bsky_reels_vector)
setattr(_x14_mod, "REELS_HISTORY_DB_PATH", BSKY_REELS_DB_PATH)

fetch_and_prepare_pexels_clips: Any = getattr(_x14_mod, "fetch_and_prepare_pexels_clips")
download_and_prepare_reserve_clips: Any = getattr(_x14_mod, "download_and_prepare_reserve_clips")
mark_rejected_face_clips_180d: Any = getattr(_x14_mod, "mark_rejected_face_clips_180d")
mark_pexels_clips_used_6_months: Any = getattr(_x14_mod, "mark_pexels_clips_used_6_months")

BSKY_PDS_DEFAULT: str = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_VIDEO_SERVICE: str = "https://video.bsky.app"
BSKY_HANDLE: str = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
BSKY_APP_PASSWORD: str = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()

BSKY_SAFE_MAX_GRAPHEMES: int = 285
BSKY_HARD_PROTOCOL_LIMIT: int = 300
REEL_WIDTH: int = 1080
REEL_HEIGHT: int = 1920

# Tetapan OCR: 2 Snapshot per Video @ 384px, 1 Gambar per Panggilan VLM
SNAPSHOTS_PER_CLIP: int = 2
OCR_VISION_MAX_DIM: int = 384
OCR_VISION_TARGET_BYTES: int = 20 * 1024
MIN_CLEAN_CLIPS_TARGET: int = 3
MAX_FACE_REPLACEMENT_ROUNDS: int = 2

VIDEO_COOLDOWN_DAYS: int = 180
STORY_EXACT_COOLDOWN_DAYS: int = 180
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 - 0.52)
# ==============================================================================
REELS_AI_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATIAN_SAHAJA",
        "label": "Mood 1 :: Pemerhatian Bersahaja & Padat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "style_directive": (
            "Gaya catatan harian yang jujur, tenang, dan bersahaja. Terangkan suasana visual dan rentak "
            "muzik secara terus terang tanpa ayat berbunga-bunga."
        ),
    },
    {
        "mood_id": "M2_REFLEKSI_TENANG",
        "label": "Mood 2 :: Refleksi Ketenangan & Terapi Minda",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "style_directive": (
            "Gaya renungan lelaki Malaysia berusia 35 tahun yang menghargai ketenangan selepas penat bekerja, "
            "menghubungkan paparan skrin dan muzik latar sebagai ruang rehat minda."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KEDAI_KOPI",
        "label": "Mood 3 :: Sembang Santai & Pancing Interaksi",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "style_directive": (
            "Gaya borak santai macam kawan lama di kedai kopi Malaysia—mesra, ringan, dan menyelitkan "
            "nada mengajak komuniti berkongsi rasa atau pengalaman mereka."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP_2000",
        "label": "Mood 4 :: Nostalgia Hidup & Aura Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "style_directive": (
            "Gaya penceritaan hidup yang menggamit kenangan zaman sekolah, kedai game, dan ruang tamu era "
            "2000-an berpandukan objek, cahaya, serta irama muzik dalam klip."
        ),
    },
]

# ==============================================================================
# 2. GAYA & IDEA DIPERLUASKAN (SUDUT PEMBUKA DINAMIK + WATAK HARIAN)
# ==============================================================================
DYNAMIC_HOOK_ANGLES: List[Dict[str, str]] = [
    {
        "hook_id": "HOOK_VISUAL_CAHAYA",
        "directive": "Mulakan ayat pertama dengan memerhati cahaya, warna, atau objek utama yang kelihatan dalam video.",
    },
    {
        "hook_id": "HOOK_ALUNAN_MUZIK",
        "directive": "Mulakan ayat pertama dengan menyentuh bagaimana rentak dan suasana muzik latar menemani babak video ini.",
    },
    {
        "hook_id": "HOOK_SOALAN_KOMUNITI",
        "directive": "Mulakan ayat pertama dengan soalan ringkas yang dekat dengan rutin harian geng di Malaysia.",
    },
    {
        "hook_id": "HOOK_TERAPI_REHAT",
        "directive": "Mulakan ayat pertama dengan mengajak pembaca memperlahankan rentak sekejap daripada kesibukan kerja.",
    },
    {
        "hook_id": "HOOK_NOSTALGIA_2000",
        "directive": "Mulakan ayat pertama dengan mengimbau kenangan zaman membesar era 2000-an di rumah atau kedai game.",
    },
    {
        "hook_id": "HOOK_PERKAKASAN_KLASIK",
        "directive": "Mulakan ayat pertama dengan menghargai keunikan perkakasan klasik dan susun atur retro yang ada jiwa.",
    },
]

WEEKLY_REELS_CHARACTERS: List[Dict[str, str]] = [
    {
        "char_id": "WATAK_ISNIN_BENGKEL",
        "label": "Abang Bengkel Konsol (Praktikal & Teliti)",
        "guide": "Menghargai perkakasan klasik, susun atur meja, dan ketahanan teknologi era 2000-an.",
    },
    {
        "char_id": "WATAK_SELASA_NOSTALGIA",
        "label": "Member Kedai Game Era 2000-an",
        "guide": "Mengimbau kenangan balik sekolah singgah kedai game dan perasaan puas hati bermain bersama kawan.",
    },
    {
        "char_id": "WATAK_RABU_TERAPI",
        "label": "Penglipur Lara Santai Tengah Minggu",
        "guide": "Nada tenang dan relaks, menjadikan visual dan muzik latar sebagai terapi melepaskan penat kerja.",
    },
    {
        "char_id": "WATAK_KHAMIS_KURATOR",
        "label": "Kurator Visual & Audio Retro",
        "guide": "Menghargai gabungan pencahayaan neon, skrin klasik, dan alunan melodi instrumental.",
    },
    {
        "char_id": "WATAK_JUMAAT_MARATHON",
        "label": "Kaki Lepak Malam Minggu",
        "guide": "Aura lega menyambut hujung minggu—masa terbaik untuk pasang muzik dan layan hobi lama.",
    },
    {
        "char_id": "WATAK_SABTU_ESTETIKA",
        "label": "Peminat Ruang Santai & Suasana Bilik",
        "guide": "Memerhati sudut ruang kecil, lampu bilik, dan suasana damai hujung minggu di rumah.",
    },
    {
        "char_id": "WATAK_AHAD_REFLEKSI",
        "label": "Abang Santai Hujung Minggu",
        "guide": "Nada hangat dan bersahaja meluangkan masa berkualiti sebelum memulakan minggu baharu.",
    },
]

TEMPLATE_EMOJI_PAIRS: List[Tuple[str, str]] = [
    ("🎬", "🎧"),
    ("🕹️", "✨"),
    ("🎶", "🌙"),
    ("🎮", "🔥"),
    ("☕", "🌿"),
    ("📺", "💫"),
]

# 50 Variasi Komen Interaksi Komuniti Dinamik (70% Mod Organik — Tanpa Link)
ORGANIC_REPLY_COMMENTS_50: List[str] = [
    "🎧 Alunan '{music_title}' dengan vibe {vibe} ni memang ngam untuk waktu {period} macam ni. Korang tengah buat apa tu geng?",
    "💬 Korang kalau dapat masa lapang waktu {period}, lagi suka layan suasana {topic} sorang-sorang ke lepak dengan member?",
    "🎶 Rentak {bpm} BPM macam ni memang juara untuk sejukkan kepala lepas seharian menghadap kerja. Korang dah rehat ke belum?",
    "🎮 Jujur cakap geng, antara game era 2000-an dengan game moden sekarang, mana satu paling melekat dalam ingatan korang?",
    "🕹️ Siapa kat sini masih simpan lagi konsol atau aksesori lama kat rumah? Cuba kongsi model apa yang masih elok!",
    "✨ Kadang-kadang visual {topic} dengan muzik {vibe} macam ni pun dah cukup buat fikiran rasa lapang. Setuju tak?",
    "📺 Cuba kongsi satu tajuk game klasik yang kalau korang dengar muzik latar dia je terus teringat zaman sekolah dulu!",
    "💾 Ingat lagi tak perasaan cemas bila save data lama tiba-tiba hilang masa tengah syok main? Apa kenangan paling epik korang?",
    "🌿 Suasana tenang macam ni memang terapi mata! Korang dari negeri mana yang tengah singgah tengok klip ni di Bluesky?",
    "⚡ Kalau diberi peluang ulang balik satu hari zaman remaja dulu kat kedai game, korang nak main game apa dulu?",
    "🎯 Korang lebih minat setup meja yang penuh lampu neon warna-warni ke gaya ringkas dan kemas?",
    "🏆 Antara game lumba kereta, bola sepak klasik, dengan game pengembaraan dunia terbuka, mana satu pilihan nombor satu korang?",
    "☕ Waktu {period} macam ni paling sedap layan kopi panas sambil dengar trek '{music_title}'. Korang team kopi ke team teh tarik?",
    "👾 Ramai geng 30-an sekarang mula kumpul balik barang retro zaman membesar dulu. Korang pun ada koleksi klasik ke?",
    "🌙 Gabungan visual {topic} dengan vibe {vibe} ni lebih masuk dengan mood petang redup ke mood malam sunyi bagi korang?",
    "🚀 Kalau korang kena pilih SATU konsol sepanjang zaman untuk dibawa ke pulau terpencil, konsol apa yang korang pilih?",
    "🎲 Korang lagi suka main mode cerita seorang diri ke mode berdua yang selalu buat satu bilik riuh rendah?",
    "📀 Zaman dulu sanggup kumpul duit belanja sekolah semata-mata nak beli CD atau aksesori baru. Siapa pernah buat macam ni? 😄",
    "🎼 Malam-malam lengang macam ni memang syok pasang fon kepala dan layan '{music_title}' ({bpm} BPM) tanpa gangguan!",
    "🕹️ Antara PS2 Fat yang tebal dengan PS2 Slim yang nipis, mana satu yang pernah jadi peneman setia kat ruang tamu korang?",
    "💡 Tip santai dari min: sekali-sekala bagi masa kat diri sendiri untuk relaks dan layan hobi lama supaya stres kerja hilang.",
    "🎬 Dari 1 sampai 10, berapa markah korang bagi untuk ketenangan visual {topic} dan muzik latar dalam klip kali ni?",
    "🔥 Siapa kat sini jenis buat kerja atau ulang kaji sambil pasang muzik instrumental kat sebelah? Memang layan!",
    "🌟 Terima kasih yang sudi singgah dan tonton sampai habis! Jangan lupa follow supaya tak terlepas video santai seterusnya.",
    "🤝 Kalau korang jumpa balik kawan lama yang pernah lepak main game sama-sama dulu, mesti terus borak panjang punya!",
    "🎹 Vibe {vibe} daripada lagu '{music_title}' ni terus menggamit memori zaman lepas sekolah era 2000-an. Betul tak geng?",
    "🌧️ Bila luar rumah hujan atau cuaca redup, memang ngam layan suasana {topic} macam ni sambil tarik nafas lega.",
    "🕹️ Dulu kalau pergi kedai game sewa sejam RM2, game apa yang wajib korang buka dulu sebelum masa tamat? 😂",
    "📻 Bunyi rentak {bpm} BPM ni mengingatkan min pada zaman susun playlist lagu dalam Winamp dan CD-R dulu!",
    "🛋️ Lepas penat urus kerja seharian, sudut rehat ringkas kat rumah macam ni pun dah rasa macam syurga kecil. Setuju?",
    "🎮 Antara butang X, Petak, Segitiga dengan Bulat kat DualShock 2, butang mana yang paling cepat haus kat controller korang dulu?",
    "🌌 Waktu {period} macam ni, korang jenis tidur awal ke spesis burung hantu yang baru nak layan hobi?",
    "🍜 Lepas layan video santai ni, kalau pekena nasi lemak bungkus atau roti canai garing memang padu! Korang dah makan ke?",
    "🎧 Korang lagi suka dengar muzik latar guna speaker bilik atau pasang fon kepala biar rasa tenggelam dalam vibe {vibe}?",
    "📀 Siapa dulu pernah guna teknik tiup cakera atau lap CD guna baju semata-mata nak lepas skrin loading merah PS2? 😆",
    "🏞️ Sekali-sekala tengok visual {topic} yang tenang macam ni memang mujarab untuk rehatkan mata dari skrin kerja.",
    "🕹️ Dalam banyak-banyak game klasik era 2000-an, game mana yang korang pernah tamatkan lebih daripada 3 kali?",
    "💫 Aura nostalgia era 2000-an memang ada jiwa tersendiri—tak perlu internet laju pun dah cukup meriah satu ruang tamu!",
    "🎯 Kalau hujung minggu ni ada masa terluang 2 jam tanpa gangguan, korang nak guna untuk tidur, layan muzik, atau main game?",
    "🔥 Lagu '{music_title}' dengan rentak {vibe} ni memang sesuai jadi peneman waktu santai. Korang suka tak pilihan trek kali ni?",
    "🧩 Kadang-kadang benda paling ringkas dalam hidup macam secawan air panas dan muzik tenang dah cukup buat hati lega.",
    "🚗 Bila memandu santai balik kampung atau ronda petang, muzik berentak {bpm} BPM macam ni memang sedap dilayan!",
    "🕹️ Korang dulu jenis main game ikut jalan cerita sampai habis, atau jenis suka pusing-pusing eksplor peta je? 😄",
    "🌟 Geng Bluesky Malaysia! Cuba drop satu emoji yang paling menggambarkan mood korang waktu {period} ni 👇",
    "📺 Rindu betul zaman duduk bersila depan TV kotak kat ruang tamu sambil tunggu giliran pegang alat kawalan!",
    "🎶 Setiap lagu dalam koleksi kami ada cerita tersendiri—trek '{music_title}' ni membawakan vibe {vibe} khas untuk korang.",
    "💾 Zaman sekarang semua dah mudah dalam satu pendrive OPL, tak payah risau lagi lens konsol calar. Korang dah cuba ke?",
    "🌿 Semoga urusan korang hari ni dipermudahkan! Ambil masa sekejap untuk rehatkan minda bersama visual {topic} ni.",
    "🎮 Kalau boleh bawa balik SATU kenangan zaman sekolah tahun 2000-an, kenangan apa yang paling korang rindu?",
    "👏 Respect untuk geng retro yang masih menghargai seni visual dan muzik klasik sampai hari ni! Korang memang otai sejati.",
]

# 14 Variasi Komen Promo Shopee Bersasar (30% Mod Promo + External Link Card)
SHOPEE_REPLY_COMMENTS_14: List[str] = [
    "🎮 Rindu nak layan semula koleksi klasik PS2 kat rumah tanpa risau CD calar atau lens rosak? Semak {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🕹️ Ramai geng 30-an dah hidupkan balik konsol PS2 lama kat rumah guna storan OPL! Tengok pakej {product_name} ({game_hint}):\n👉 {shopee_url}",
    "💾 Konsol PS2 kat rumah lens dah lemah tak baca disk? Terus guna {product_name} ({game_hint}) siap isi game pilihan:\n👉 {shopee_url}",
    "🔥 Nak pilih sendiri senarai game legend PS2 siap masuk pendrive atau hardisk? Klik pautan {product_name} di Shopee:\n👉 {shopee_url}",
    "⚡ Cucuk je terus keluar menu OPL & boleh layan ratusan game klasik PS2 dengan lancar! Semak {product_name} kat sini:\n👉 {shopee_url}",
    "🎯 Khas untuk peminat retro PS2 di Malaysia! Pilih set {product_name} ({game_hint}) yang serasi dengan konsol anda:\n👉 {shopee_url}",
    "📀 Dah penat tiup disk PS2 tapi masih sangkut kat skrin loading? Beralih ke {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}",
    "✨ Cara paling selamat untuk main koleksi klasik PS2 tanpa perlu ubah suai dalaman konsol. Usha {product_name} di sini:\n👉 {shopee_url}",
    "🚀 Nak marathon game klasik PS2 hujung minggu ni dengan member atau anak-anak? Tempah {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🛡️ Setiap unit {product_name} diuji satu per satu sebelum pos supaya lancar di PS2 Fat & Slim. Klik sini:\n👉 {shopee_url}",
    "🎲 Dari game aksi, lumba kereta sampai bola sepak legend era 2000-an, semuanya ada dalam {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🔧 Tak kira konsol PS2 Matrix mahupun Non-Matrix, ada jalan mudah untuk main dari USB. Semak {product_name}:\n👉 {shopee_url}",
    "🌟 Hidupkan semula bunyi skrin boot ikonik PS2 kat TV ruang tamu malam ni! Tengok {product_name} ({game_hint}):\n👉 {shopee_url}",
    "👾 Nak bagi anak-anak rasa pengalaman game zaman kita membesar dulu? Klik pautan {product_name} di Shopee kami:\n👉 {shopee_url}",
]

INDONESIAN_REPLACEMENTS: List[Tuple[str, str]] = [
    (r"\bayo\b", "jom"),
    (r"\byuk\b", "jom"),
    (r"\bbisa\b", "boleh"),
    (r"\bbanget\b", "sangat"),
    (r"\bnggak\b", "tak"),
    (r"\bngak\b", "tak"),
    (r"\bgak\b", "tak"),
    (r"\benggak\b", "tak"),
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
    (r"\bkerusakan\b", "kerosakan"),
    (r"\brusak\b", "rosak"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\bbeda\b", "berbeza"),
    (r"\bberbeda\b", "berbeza"),
    (r"\bautentik\b", "asli"),
    (r"\bnyata\b", "sebenar"),
    (r"\blegendaris\b", "legenda"),
    (r"\btetesan\b", "titisan"),
    (r"\btetes\b", "titis"),
    (r"\banda\b", "korang"),
    (r"\baku\b", "min"),
    (r"\bsaya\b", "min"),
]

CROWD_AND_FRONT_FACE_HINTS: Set[str] = {
    "selfie",
    "portrait",
    "headshot",
    "crowd",
    "audience",
    "group of people",
    "many people",
    "facing camera",
    "looking at camera",
    "wajah",
    "muka",
    "ramai orang",
    "kumpulan orang",
}


# ==============================================================================
# 3. PENGIRA GRAPHEME UNICODE & PEMBINA FACETS UTF-8 BLUESKY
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
# 4. PENGURUS PANGKALAN DATA TERASING (`data/ps2_bsky_reels_history.db`)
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


def _classify_music_vibe(
    bpm: float,
    centroid_hz: float = 1800.0,
    rms_energy: float = 0.08,
    track_title: str = "",
) -> str:
    """Mengelaskan 26 variasi Vibe muzik gaya B20 berdasarkan BPM, frekuensi & tenaga audio."""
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


def analyze_track_with_librosa(
    media_path: Path,
    work_dir: Path,
    track_title: str = "",
) -> Tuple[float, List[float], int, str]:
    """Mengesan BPM sebenar, cap masa ketukan (beat_timestamps), dan Vibe menggunakan FFmpeg + Librosa."""
    try:
        librosa: Any = importlib.import_module("librosa")
        np: Any = importlib.import_module("numpy")
        ffmpeg_exe = _resolve_ffmpeg()
        work_dir.mkdir(parents=True, exist_ok=True)
        probe_wav = work_dir / "b17_probe_beat_22k.wav"
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i",
            str(media_path),
            "-t",
            "32",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "22050",
            str(probe_wav),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and probe_wav.exists() and probe_wav.stat().st_size > 2000:
            y, sr = librosa.load(str(probe_wav), sr=22050)
            tempo_raw, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
            bpm_val = float(np.asarray(tempo_raw).reshape(-1)[0]) if np.size(tempo_raw) > 0 else 96.0
            if bpm_val <= 10.0:
                bpm_val = 96.0
            bpm_rounded = round(bpm_val, 1)
            beat_times = [round(float(t), 2) for t in librosa.frames_to_time(beat_frames, sr=sr)]
            beat_count = len(beat_times)

            cent_arr = librosa.feature.spectral_centroid(y=y, sr=sr)
            rms_arr = librosa.feature.rms(y=y)
            centroid_hz = float(np.mean(cent_arr)) if np.size(cent_arr) > 0 else 1800.0
            rms_energy = float(np.mean(rms_arr)) if np.size(rms_arr) > 0 else 0.08

            probe_wav.unlink(missing_ok=True)
            vibe_label = _classify_music_vibe(
                bpm=bpm_rounded,
                centroid_hz=centroid_hz,
                rms_energy=rms_energy,
                track_title=track_title or media_path.stem,
            )
            return bpm_rounded, beat_times, beat_count, vibe_label
    except Exception:
        pass

    fallback_beats = [round(i * 0.625, 2) for i in range(1, 80)]
    return 96.0, fallback_beats, len(fallback_beats), _classify_music_vibe(96.0, track_title=track_title or media_path.stem)


class BskyReelsStore:
    """Menguruskan satu-satunya fail DB baca/tulis `data/ps2_bsky_reels_history.db`."""

    def __init__(self, db_path: Path = BSKY_REELS_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            # Jadual sejarah siaran Reels Bluesky (selari dengan medan semakan 180 hari)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reels_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    topic_category TEXT NOT NULL,
                    pexels_query TEXT NOT NULL,
                    pexels_ids_json TEXT NOT NULL,
                    video_sha256_json TEXT NOT NULL,
                    music_filename TEXT NOT NULL,
                    music_title TEXT NOT NULL,
                    music_bpm REAL DEFAULT 0.0,
                    music_vibe TEXT DEFAULT '',
                    video_duration_sec REAL DEFAULT 0.0,
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    post_graphemes INTEGER NOT NULL,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    reply_variant_idx INTEGER DEFAULT 0,
                    reply_text TEXT NOT NULL,
                    bsky_post_uri TEXT DEFAULT '',
                    bsky_post_cid TEXT DEFAULT '',
                    bsky_reply_uri TEXT DEFAULT '',
                    bsky_reply_cid TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_brh_epoch ON reels_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_brh_hash ON reels_post_history(story_hash)")

            # Jadual giliran adil koleksi muzik tempatan `assets/music/`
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
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM reels_post_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def prepare_music_from_assets(self, target_duration_sec: int) -> Tuple[Optional[Any], Dict[str, Any]]:
        """
        Memilih 1 trek lagu secara adil daripada `assets/music/`, menganalisisnya dengan
        Librosa (gaya B20), dan membina klip audio sepanjang `target_duration_sec`.
        """
        supported_exts = {".mp4", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"}
        all_files: List[Path] = []
        if MUSIC_DIR.exists():
            all_files = sorted(
                [f for f in MUSIC_DIR.rglob("*") if f.is_file() and f.suffix.lower() in supported_exts]
            )

        if not all_files:
            raise FileNotFoundError(f"Tiada fail muzik ditemui dalam direktori: {MUSIC_DIR}")

        file_map: Dict[str, Path] = {f.name: f for f in all_files}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            for f in all_files:
                c_title = re.sub(r"[_-]+", " ", f.stem).strip()
                c_title = re.sub(r"\s+", " ", c_title)[:48] or "Retro Chill"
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

        bpm_val, beat_times, beat_count, vibe_str = analyze_track_with_librosa(
            media_path=chosen_file,
            work_dir=WORK_DIR,
            track_title=clean_title,
        )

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

        # Ekstrak trek audio bersih ke WAV sementara supaya serasi 100% dengan MoviePy (sama ada sumber .mp4 atau .mp3)
        ffmpeg_exe = _resolve_ffmpeg()
        extracted_wav = WORK_DIR / f"b17_music_{int(time.time())}.wav"
        cmd_ext = [
            ffmpeg_exe,
            "-y",
            "-loglevel",
            "error",
            "-stream_loop",
            "-1",
            "-i",
            str(chosen_file),
            "-t",
            str(target_duration_sec + 2),
            "-vn",
            "-ac",
            "2",
            "-ar",
            "44100",
            str(extracted_wav),
        ]
        proc = subprocess.run(cmd_ext, capture_output=True, text=True)
        if proc.returncode != 0 or not extracted_wav.exists():
            raise RuntimeError(f"Gagal mengekstrak audio daripada {chosen_file.name}: {proc.stderr[-180:]}")

        audio_clip = AudioFileClip(str(extracted_wav))
        console.print(
            f"[cyan]🥁 [LIBROSA BEAT-SYNC] {bpm_val:.1f} BPM | {beat_count} Ketukan | Vibe:[/cyan] "
            f"[yellow]{vibe_str}[/yellow]"
        )
        return audio_clip, {
            "filename": chosen_file.name,
            "file_path": str(chosen_file.resolve()),
            "title": clean_title,
            "bpm": bpm_val,
            "beat_count": beat_count,
            "beat_timestamps": beat_times,
            "vibe": vibe_str,
            "total_library_tracks": len(rows),
        }

    def decide_and_build_reply(
        self,
        is_gaming_eligible: bool,
        topic_hint: str,
        recent_posts: List[Dict[str, Any]],
        force_promo_mode: Optional[str] = None,
        music_info: Optional[Dict[str, Any]] = None,
        cal_ctx: Optional[Dict[str, Any]] = None,
        topic_category: str = "",
    ) -> Dict[str, Any]:
        """
        Strategi Balasan Hibrid 70% Organik / 30% Shopee Bersasar.
        Membaca `data/ps2_shopee_products.db` dalam mod READ-ONLY (?mode=ro) sahaja.
        """
        recent_promo_cnt = sum(
            1 for p in recent_posts[:6] if str(p.get("reply_mode", "")) == "SHOPEE_PROMO_30"
        )
        if force_promo_mode == "shopee":
            use_shopee = True
        elif force_promo_mode == "organic":
            use_shopee = False
        else:
            use_shopee = bool(is_gaming_eligible and recent_promo_cnt < 2 and SHOPEE_DB_PATH.exists())

        if not use_shopee or not SHOPEE_DB_PATH.exists():
            used_org = [
                int(p["reply_variant_idx"])
                for p in recent_posts
                if p.get("reply_mode") == "ORGANIC_FOLLOWER_70" and p.get("reply_variant_idx") is not None
            ]
            total_org = len(ORGANIC_REPLY_COMMENTS_50)
            cands = [f"org_{i:02d}" for i in range(total_org)]
            excl = [f"org_{i:02d}" for i in used_org[:25]]
            picked = bsky_reels_redis.pick_least_used_item("b17_organic_replies_50", cands, exclude_ids=excl)
            idx = int(picked.split("_")[1]) if (picked and picked.startswith("org_")) else random.randrange(total_org)

            m_obj = music_info or {}
            m_title = str(m_obj.get("title") or "alunan retro").strip()
            raw_vibe = str(m_obj.get("vibe") or "Alunan Santai & Harmoni").strip()
            clean_vibe = re.sub(r"\s*\(\d+\s*BPM\)\s*$", "", raw_vibe).strip().lower()
            bpm_str = str(int(round(float(m_obj.get("bpm") or 96.0))))
            period_str = str((cal_ctx or {}).get("period") or "santai").strip().lower()

            topic_map_bm = {
                "PS2_RETRO_CONSOLE": "konsol klasik",
                "CRT_ARCADE_NOSTALGIA": "arkad & skrin retro",
                "GAMING_SETUP_RGB": "setup ruang santai",
                "CONTROLLER_HANDS_BACKVIEW": "aksi kawalan klasik",
                "STORAGE_TECH_HARDWARE": "perkakasan retro",
                "COZY_RAIN_NIGHT": "suasana hujan & lampu hangat",
                "CYBER_NEON_VIBE": "cahaya neon malam",
                "NATURE_CALM_ESCAPE": "alam semula jadi tenang",
                "LATE_NIGHT_CHILL": "suasana rehat malam",
                "TECH_AUDIO_RETRO": "audio klasik & vinyl",
            }
            topic_bm = topic_map_bm.get(topic_category.upper(), "suasana santai")

            rendered_org = ORGANIC_REPLY_COMMENTS_50[idx].format(
                vibe=clean_vibe,
                music_title=m_title,
                bpm=bpm_str,
                period=period_str,
                topic=topic_bm,
            )
            if count_graphemes(rendered_org) > BSKY_SAFE_MAX_GRAPHEMES:
                rendered_org = truncate_by_graphemes(rendered_org, BSKY_SAFE_MAX_GRAPHEMES - 1).rstrip(" ,;-") + "."

            return {
                "reply_mode": "ORGANIC_FOLLOWER_70",
                "shopee_product_code": "TRAFFIC_ONLY",
                "shopee_product_name": "Mod Interaksi Komuniti 50-Templat (Tanpa Link)",
                "shopee_game_hint": "",
                "shopee_url": "-",
                "reply_variant_idx": idx,
                "reply_text": rendered_org,
            }

        # Baca produk Shopee secara READ-ONLY (?mode=ro)
        low = topic_hint.lower()
        if "matrix" in low:
            target_compat = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "memory card", "fortuna")):
            target_compat = "MOD_CARD_ONLY"
        elif any(k in low for k in ("console", "ps2", "playstation", "crt", "controller", "opl")):
            target_compat = "NON_MATRIX_OPL_SET"
        else:
            target_compat = "UNIVERSAL_STORAGE"

        ro_uri = f"file:{SHOPEE_DB_PATH.resolve()}?mode=ro"
        s_conn = sqlite3.connect(ro_uri, uri=True)
        s_conn.row_factory = sqlite3.Row
        try:
            all_prods = [
                dict(r)
                for r in s_conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
            ]
        finally:
            s_conn.close()

        recent_codes = [
            str(p.get("shopee_product_code", ""))
            for p in recent_posts[:5]
            if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
        ]
        fresh_prods = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
        compat_prods = [r for r in fresh_prods if r["compatibility"] == target_compat] or fresh_prods
        by_code = {r["product_code"]: r for r in compat_prods}

        picked_code = bsky_reels_redis.pick_least_used_item(
            "b17_shopee_products",
            list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        prod = by_code.get(picked_code or "", compat_prods[0])

        used_shp = [
            int(p["reply_variant_idx"])
            for p in recent_posts
            if p.get("reply_mode") == "SHOPEE_PROMO_30" and p.get("reply_variant_idx") is not None
        ]
        total_shp = len(SHOPEE_REPLY_COMMENTS_14)
        s_cands = [f"shp_{i:02d}" for i in range(total_shp)]
        s_excl = [f"shp_{i:02d}" for i in used_shp[:8]]
        picked_s = bsky_reels_redis.pick_least_used_item("b17_shopee_replies", s_cands, exclude_ids=s_excl)
        s_idx = int(picked_s.split("_")[1]) if (picked_s and picked_s.startswith("shp_")) else random.randrange(total_shp)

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
        rendered = SHOPEE_REPLY_COMMENTS_14[s_idx].format(
            product_name=p_name,
            game_hint=g_hint,
            shopee_url=url,
        )
        if count_graphemes(rendered) > BSKY_SAFE_MAX_GRAPHEMES:
            rendered = f"🎮 Nak layan koleksi klasik PS2 kat rumah tanpa pening CD calar? Semak {p_name}:\n👉 {url}"

        return {
            "reply_mode": "SHOPEE_PROMO_30",
            "shopee_product_code": str(prod["product_code"]),
            "shopee_product_name": p_name,
            "shopee_game_hint": g_hint,
            "shopee_url": url,
            "reply_variant_idx": s_idx,
            "reply_text": rendered,
        }

    def save_record(
        self,
        rec: Dict[str, Any],
        clips: List[Dict[str, Any]],
        music_info: Dict[str, Any],
    ) -> None:
        post_uid = rec["post_uid"]
        pexels_ids = [str(c["id"]) for c in clips]
        video_shas = [str(c["sha256"]) for c in clips if c.get("sha256")]

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO reels_post_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, pexels_query, pexels_ids_json,
                    video_sha256_json, music_filename, music_title, music_bpm,
                    music_vibe, video_duration_sec, story_bm, post_caption,
                    post_graphemes, story_hash, reply_mode, shopee_product_code,
                    shopee_url, reply_variant_idx, reply_text, bsky_post_uri,
                    bsky_post_cid, bsky_reply_uri, bsky_reply_cid, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uid,
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["mood_id"],
                    rec["character_id"],
                    rec["topic_category"],
                    rec["pexels_query"],
                    json.dumps(pexels_ids),
                    json.dumps(video_shas),
                    music_info["filename"],
                    music_info["title"],
                    float(music_info.get("bpm", 0.0)),
                    str(music_info.get("vibe", "")),
                    float(rec["video_duration_sec"]),
                    rec["story_bm"],
                    rec["post_caption"],
                    int(rec["post_graphemes"]),
                    rec["story_hash"],
                    rec["reply_mode"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    int(rec["reply_variant_idx"]),
                    rec["reply_text"],
                    rec["bsky_post_uri"],
                    rec["bsky_post_cid"],
                    rec["bsky_reply_uri"],
                    rec["bsky_reply_cid"],
                    int(rec["vector_shard"]),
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
                (rec["posted_epoch"], rec["posted_at_iso"], music_info["filename"]),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

        mark_pexels_clips_used_6_months(
            clips=clips,
            category=rec["topic_category"],
            query_str=rec["pexels_query"],
            post_uid=post_uid,
        )

        bsky_reels_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "bsky_reels",
                "published_at": rec["posted_epoch"],
                "bsky_post_uri": rec["bsky_post_uri"],
                "topic_category": rec["topic_category"],
                "pexels_ids": pexels_ids,
                "music_filename": music_info["filename"],
            },
            dedup_fingerprint=f"b17_story:{rec['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        bsky_reels_redis.push_rolling_history(
            record={
                "post_uid": post_uid,
                "posted_epoch": rec["posted_epoch"],
                "mood_id": rec["mood_id"],
                "topic_category": rec["topic_category"],
                "pexels_query": rec["pexels_query"],
                "story_bm": rec["story_bm"],
                "story_hash": rec["story_hash"],
            },
            stream="b17_reels",
            max_items=20,
            also_push_global=False,
        )
        bsky_reels_redis.increment_rotation_score("b17_mood_presets", rec["mood_id"])

        if rec["reply_mode"] == "ORGANIC_FOLLOWER_70":
            bsky_reels_redis.increment_rotation_score("b17_organic_replies_50", f"org_{rec['reply_variant_idx']:02d}")
        else:
            bsky_reels_redis.increment_rotation_score("b17_shopee_products", rec["shopee_product_code"])
            bsky_reels_redis.increment_rotation_score("b17_shopee_replies", f"shp_{rec['reply_variant_idx']:02d}")

        try:
            bsky_reels_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"b17_reels:{rec['topic_category']}:{rec['pexels_query']}",
                story_text=rec["story_bm"],
                extra_meta={
                    "platform": "bluesky_reels",
                    "topic_category": rec["topic_category"],
                    "posted_epoch": rec["posted_epoch"],
                },
            )
        except Exception:
            pass


# ==============================================================================
# 5. OCR 2 SNAPSHOT/VIDEO @ 384PX (1 GAMBAR PER PANGGILAN STATELESS)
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


def _is_frame_flagged_face_or_crowd(v_res: Dict[str, Any]) -> bool:
    if bool(v_res.get("has_human_face", False)):
        return True
    objs_str = " ".join(str(x) for x in v_res.get("detected_objects", [])).lower()
    desc_str = str(v_res.get("retro_nostalgia_angle", "")).lower()
    combined = f"{objs_str} {desc_str}"
    if any(ok_w in combined for ok_w in ("from behind", "back view", "side view", "dari belakang", "dari sisi", "hands only")):
        return False
    return any(bad_term in combined for bad_term in CROWD_AND_FRONT_FACE_HINTS)


def _save_ocr_json_reference(json_path: Path, frames: List[Dict[str, Any]], meta_note: str) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at_myt": datetime.now(tz=MYT).isoformat(),
        "mode": meta_note,
        "snapshots_per_clip": SNAPSHOTS_PER_CLIP,
        "vision_max_dim_px": OCR_VISION_MAX_DIM,
        "inference_pattern": "1_IMAGE_PER_CALL_STATELESS_RESET",
        "total_clean_snapshots": len(frames),
        "frames": frames,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def analyze_clips_2_snapshots_384px_single_call(
    pex_pkg: Dict[str, Any],
    work_dir: Path,
    dry_run_redis: bool = False,
) -> Dict[str, Any]:
    """
    Mengekstrak TEPAT 2 snapshot setiap video (jumlah 6-10 snapshot bagi 3-5 video),
    memampatkan ke 384px, dan menghantar SATU GAMBAR DEMI SATU GAMBAR kepada VLM
    dengan `llm.reset()` sebelum setiap panggilan serta menyimpan rujukan ke
    `temp/b17_ocr_sessions.json`.
    """
    desired_target = max(MIN_CLEAN_CLIPS_TARGET, int(pex_pkg.get("target_clips_requested") or len(pex_pkg["clips"])))
    queue_clips: List[Dict[str, Any]] = list(pex_pkg["clips"])
    reserve_pool: List[Dict[str, Any]] = list(pex_pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pex_pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pex_pkg.get("seen_ids") or []) if i)

    verified_clean_clips: List[Dict[str, Any]] = []
    all_rejected_face_ids: List[str] = []
    verified_frames: List[Dict[str, Any]] = []
    frame_counter = 0
    vlm_call_counter = 0
    clip_order_cursor = 0
    replacement_rounds = 0

    _save_ocr_json_reference(OCR_SESSIONS_JSON, verified_frames, "INIT")

    try:
        for round_idx in range(0, MAX_FACE_REPLACEMENT_ROUNDS + 1):
            if not queue_clips:
                break

            readable_round_clips: List[Dict[str, Any]] = []
            round_tasks: List[Dict[str, Any]] = []
            face_hits: Dict[str, int] = {}

            # 1. Ekstrak tepat 2 snapshot per klip video (pada 28% & 72% durasi)
            for rel_idx, c_obj in enumerate(queue_clips, 1):
                clip_order_cursor += 1
                cid = str(c_obj["id"])
                vc: Any = None
                try:
                    vc = VideoFileClip(str(c_obj["local_path"]))
                    dur = float(vc.duration or 1.0)
                    snaps_ok = 0
                    for snap_idx, ratio in enumerate((0.28, 0.72), 1):
                        t_sec = round(min(max(0.25, dur * ratio), max(0.35, dur - 0.25)), 2)
                        arr = vc.get_frame(t_sec)
                        if arr is None:
                            continue
                        frame_counter += 1
                        snaps_ok += 1
                        snap_path = work_dir / f"b17_snap_{frame_counter:02d}_c{clip_order_cursor}_id{cid}.jpg"
                        Image.fromarray(arr).convert("RGB").save(snap_path, format="JPEG", quality=86)

                        cv_hit = _detect_front_face_opencv(snap_path)
                        if cv_hit:
                            face_hits[cid] = face_hits.get(cid, 0) + 1

                        round_tasks.append(
                            {
                                "frame_no": frame_counter,
                                "clip_order": clip_order_cursor,
                                "clip_id": cid,
                                "snap_in_clip": snap_idx,
                                "timestamp_sec": t_sec,
                                "snap_path": snap_path,
                                "cv_face_hit": cv_hit,
                            }
                        )
                    if snaps_ok > 0:
                        readable_round_clips.append(c_obj)
                except Exception as exc:
                    console.print(f"  [yellow]⚠️ Amaran Snapshot Klip #{cid}: {exc}[/yellow]")
                finally:
                    if vc is not None:
                        try:
                            vc.close()
                        except Exception:
                            pass

            # 2. Proses VLM OCR 1-GAMBAR PER PANGGILAN (384px + llm.reset())
            for task in round_tasks:
                cid = task["clip_id"]
                if face_hits.get(cid, 0) > 0:
                    continue

                vlm_call_counter += 1
                # Pastikan konteks VLM diset semula sepenuhnya sebelum setiap 1 gambar
                raw_vlm = getattr(vision_analyzer, "_llm", None)
                if raw_vlm is not None and hasattr(raw_vlm, "reset"):
                    raw_vlm.reset()

                ok_v, v_items, v_meta = vision_analyzer.analyze_images(
                    image_sources=[task["snap_path"]],
                    save_compressed_dir=work_dir / f"ocr_single_{vlm_call_counter:02d}",
                    auto_unload=False,
                    max_tokens=420,
                    context_hint=(
                        f"{pex_pkg['category']} {pex_pkg['query']} | Describe objects, mood, lighting & visible text. "
                        "STRICT RULE: Set has_human_face=true if ANY front/side human face, selfie, or crowd is visible."
                    ),
                    skip_failed=True,
                    max_dim=OCR_VISION_MAX_DIM,
                    target_bytes=OCR_VISION_TARGET_BYTES,
                )

                if not ok_v or not v_items:
                    continue

                v_res = v_items[0]
                flagged = _is_frame_flagged_face_or_crowd(v_res)
                if flagged:
                    face_hits[cid] = face_hits.get(cid, 0) + 1
                    continue

                verified_frames.append(
                    {
                        "vlm_call_no": vlm_call_counter,
                        "clip_order": task["clip_order"],
                        "clip_id": cid,
                        "frame_no": task["frame_no"],
                        "snap_in_clip": task["snap_in_clip"],
                        "timestamp_sec": task["timestamp_sec"],
                        "compressed_kb": float(v_res.get("compressed_kb", 0.0)),
                        "dimensions": str(v_res.get("dimensions", "384x384")),
                        "detected_objects": list(v_res.get("detected_objects", [])),
                        "ocr_text": str(v_res.get("ocr_text", "None")).strip(),
                        "console_platform": str(v_res.get("console_platform", "General Gaming")).strip(),
                        "is_ps2_relevant": bool(v_res.get("is_ps2_relevant", False)),
                        "has_human_face": False,
                        "scene_description": str(v_res.get("retro_nostalgia_angle", "")).strip(),
                    }
                )
                _save_ocr_json_reference(OCR_SESSIONS_JSON, verified_frames, "RUNNING")
                console.print(
                    f"  [dim]• OCR 1-Gambar #{vlm_call_counter} (Klip #{cid} Snap {task['snap_in_clip']}/2 @ "
                    f"{v_res.get('dimensions', '384px')}, {v_res.get('compressed_kb', 0)} KB): "
                    f"{str(v_res.get('retro_nostalgia_angle', ''))[:72]}[/dim]"
                )

            # 3.asingkan klip bersih vs klip berwajah untuk pusingan ini
            bad_ids = {cid for cid, cnt in face_hits.items() if cnt > 0}
            if bad_ids:
                verified_frames = [f for f in verified_frames if f["clip_id"] not in bad_ids]
                _save_ocr_json_reference(OCR_SESSIONS_JSON, verified_frames, "FILTERED")

            for c_obj in readable_round_clips:
                cid = str(c_obj["id"])
                if cid in bad_ids:
                    if cid not in all_rejected_face_ids:
                        all_rejected_face_ids.append(cid)
                else:
                    if cid not in {str(x["id"]) for x in verified_clean_clips}:
                        verified_clean_clips.append(c_obj)

            if all_rejected_face_ids and not dry_run_redis:
                mark_rejected_face_clips_180d(all_rejected_face_ids, post_uid="b17_face_rejected")

            if len(verified_clean_clips) >= desired_target or round_idx >= MAX_FACE_REPLACEMENT_ROUNDS:
                break

            needed = desired_target - len(verified_clean_clips)
            replacement_rounds += 1
            console.print(
                f"[yellow]🔄 [Penggantian Pintar Klip #{replacement_rounds}] Klip bersih: "
                f"{len(verified_clean_clips)}/{desired_target}. Menarik {needed} klip ganti...[/yellow]"
            )
            replacements, reserve_pool = download_and_prepare_reserve_clips(
                reserve_candidates=reserve_pool,
                work_dir=work_dir,
                needed_count=needed,
                seen_batch_sha256=seen_shas,
                existing_ids=seen_ids,
            )
            queue_clips = replacements
    finally:
        vision_analyzer.unload()

    _save_ocr_json_reference(OCR_SESSIONS_JSON, verified_frames, "COMPLETED")

    ps2_hits = sum(
        1
        for f in verified_frames
        if f.get("is_ps2_relevant")
        or any(
            kw in f"{' '.join(f.get('detected_objects', []))} {f.get('ocr_text', '')} {f.get('console_platform', '')}".lower()
            for kw in ("ps2", "playstation", "console", "controller", "dualshock", "crt", "arcade", "usb", "hdd", "game")
        )
    )
    cinematic_brief = build_cinematic_visual_brief(verified_frames, verified_clean_clips)

    return {
        "clean_clips": verified_clean_clips,
        "rejected_face_ids": all_rejected_face_ids,
        "replacement_rounds": replacement_rounds,
        "total_vlm_single_calls": vlm_call_counter,
        "frames": verified_frames,
        "visual_has_gaming_elements": ps2_hits >= 2,
        "cinematic_brief": cinematic_brief,
    }


# ==============================================================================
# 6. PENJANA KAPSYEN STATELESS BLUESKY (1 TUGASAN = 1 PANGGILAN + LLM.RESET())
# ==============================================================================
def get_myt_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    wd = now.weekday()
    hour = now.hour
    char_obj = WEEKLY_REELS_CHARACTERS[wd % len(WEEKLY_REELS_CHARACTERS)]

    if 5 <= hour < 12:
        period = "Pagi"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
    elif 15 <= hour < 19:
        period = "Petang"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
    elif 19 <= hour <= 23:
        period = "Malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
    else:
        period = "Lewat Malam"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": days_bm[wd],
        "period": period,
        "forbidden_regex": forbidden_re,
        "character": char_obj,
    }


def _invoke_stateless_text_llm(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = 240,
) -> Dict[str, Any]:
    """Memanggil model 4B secara terasing (llm.reset() sebelum setiap panggilan)."""
    llm = llm_engine.ensure_loaded()
    if hasattr(llm, "reset"):
        llm.reset()

    t0 = time.perf_counter()
    res: Any = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"{user_prompt.strip()}\n/no_think"},
        ],
        temperature=float(mood["temperature"]),
        top_p=float(mood["top_p"]),
        top_k=int(mood["top_k"]),
        repeat_penalty=float(mood["repeat_penalty"]),
        max_tokens=max_tokens,
        stream=False,
    )
    elapsed = round(time.perf_counter() - t0, 2)
    raw_text = str(res["choices"][0]["message"]["content"] or "")
    return {"raw_text": raw_text, "elapsed_sec": elapsed}


def _clean_bm_bluesky_body(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.DOTALL | re.IGNORECASE)
    txt = clean_and_scrub_bm_story(txt, max_chars=260)
    txt = re.sub(r"^(?:kapsyen|cerita|nota|hasil|output|post|admin|min)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()

    for pat, rep in INDONESIAN_REPLACEMENTS:
        txt = re.sub(pat, rep, txt, flags=re.IGNORECASE)

    txt = re.sub(r"\b(aku|saya)\b", self_ref, txt, flags=re.IGNORECASE)
    txt = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"[^\x20-\x7E]", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def generate_bluesky_reels_caption_stateless(
    mood: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    cinematic_brief: str,
    topic_category: str,
    pexels_query: str,
    music_info: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Tuple[str, str, str, int]:
    """
    Menjana kapsyen Bluesky (<= 285 grapheme) menggunakan 1 panggilan stateless
    model 4B dengan 4 mod penalaan stabil + Vibe Librosa + babak OCR.
    """
    self_ref = random.choice(["min", "admin"])
    char_obj = cal_ctx["character"]
    hook_obj = random.choice(DYNAMIC_HOOK_ANGLES)

    is_retro_cat = any(k in topic_category.upper() for k in ("PS2", "RETRO", "GAMING", "CRT", "ARCADE", "CONTROLLER", "STORAGE"))
    hashtags = "#PS2Malaysia #RetroGaming #BlueskyMY" if is_retro_cat else "#RetroVibes #SantaiMalaysia #BlueskyMY"
    em_a, em_b = random.choice(TEMPLATE_EMOJI_PAIRS)

    suffix = f"\n\n{hashtags}"
    max_body_g = BSKY_SAFE_MAX_GRAPHEMES - count_graphemes(suffix) - 6

    forbidden_openings: List[str] = []
    for p in recent_posts[:10]:
        w = re.findall(r"\b[a-zA-Z0-9]{2,}\b", str(p.get("story_bm", "")))
        if len(w) >= 3:
            forbidden_openings.append(" ".join(w[:3]))
    forbid_str = ", ".join(f"'{x}'" for x in forbidden_openings[:8]) if forbidden_openings else "'Malam ni', 'Geng, malam'"

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berumur 35 tahun yang mengendalikan akaun Bluesky "
        "'PS2 Retro Nostalgia'.\n\n"
        "CONTOH GAYA AYAT BAHASA MELAYU MALAYSIA YANG BETUL:\n"
        "\"Cahaya lampu neon dengan alunan muzik santai macam ni memang ngam untuk sejukkan kepala lepas seharian "
        "penat bekerja. Sekali-sekala bagi ruang kat diri sendiri berehat depan skrin memang buat fikiran rasa lapang.\"\n\n"
        f"MOOD PENULISAN ({mood['label']}): {mood['style_directive']}\n"
        f"WATAK HARI INI ({char_obj['label']}): {char_obj['guide']}\n"
        f"ARAHAN PEMBUKA AYAT ({hook_obj['hook_id']}): {hook_obj['directive']}\n\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis 2 ayat padat Bahasa Melayu Malaysia santai sepanjang 165 hingga 220 aksara.\n"
        f"2. HARAM mulakan ayat dengan: {forbid_str}.\n"
        "3. DILARANG perkataan Indonesia ('ayo', 'yuk', 'bisa', 'banget', 'nggak', 'kalian', 'seru', 'keren', 'rusak').\n"
        f"4. Sekarang waktu {cal_ctx['period']}; elakkan sapaan waktu yang salah.\n"
        "5. DILARANG emoji, hashtag (#), harga RM, atau URL. Wajib tamat dengan noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"Tema Visual: {topic_category} ({pexels_query})\n"
        f"Muzik Latar & Vibe Librosa: {music_info['title']} — {music_info['vibe']}\n"
        f"Babak Visual Video (Hasil OCR):\n{cinematic_brief}\n\n"
        "Tulis 1 kapsyen ringkas Bluesky (165-220 aksara, tanpa emoji):"
    )

    chosen_body = ""
    for _ in range(1, 4):
        inf = _invoke_stateless_text_llm(system_prompt=system_prompt, user_prompt=user_prompt, mood=mood, max_tokens=220)
        cleaned = _clean_bm_bluesky_body(inf["raw_text"], self_ref=self_ref)

        if not cleaned or len(cleaned) < 95:
            continue
        if re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
            continue

        if count_graphemes(cleaned) > max_body_g:
            sliced = truncate_by_graphemes(cleaned, max_body_g)
            last_end = max(sliced.rfind("."), sliced.rfind("!"), sliced.rfind("?"))
            if last_end >= 90:
                cleaned = sliced[: last_end + 1].strip()
            else:
                continue

        if cleaned[-1] not in ".!?":
            continue

        s_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
        dup_r, _ = bsky_reels_redis.is_duplicate_fingerprint(f"b17_story:{s_hash}")
        if dup_r:
            continue

        is_dup_v, _, vec_shard = bsky_reels_vector.check_semantic_duplicate(
            game_title=f"b17_reels:{topic_category}:{pexels_query}",
            candidate_story=cleaned,
            similarity_threshold=0.78,
            exact_threshold=0.95,
            exact_cooldown_days=60,
            similar_cooldown_days=7,
            now_epoch=cal_ctx["now_epoch"],
        )
        if is_dup_v:
            continue

        chosen_body = cleaned
        final_caption = f"{em_a} {chosen_body} {em_b}{suffix}"
        if count_graphemes(final_caption) > BSKY_SAFE_MAX_GRAPHEMES:
            final_caption = f"{chosen_body}{suffix}"
        return chosen_body, final_caption, s_hash, vec_shard

    # Sandaran pantas jika semua cubaan ditolak
    fallback_body = (
        f"Gabungan paparan {pexels_query} dengan alunan {music_info['title']} memang ngam untuk menemani "
        f"suasana santai {cal_ctx['period'].lower()} {self_ref} dan korang semua."
    )
    fallback_body = truncate_by_graphemes(fallback_body, max_body_g).rstrip(" ,;-") + "."
    s_hash = hashlib.sha256(fallback_body.lower().encode("utf-8")).hexdigest()
    final_caption = f"{em_a} {fallback_body} {em_b}{suffix}"
    if count_graphemes(final_caption) > BSKY_SAFE_MAX_GRAPHEMES:
        final_caption = f"{fallback_body}{suffix}"
    return fallback_body, final_caption, s_hash, 0


# ==============================================================================
# 7. PENERBIT VIDEO REELS & CONNECTED REPLY KE BLUESKY AT PROTOCOL
# ==============================================================================
class BlueskyReelsPublisher:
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
            timeout=150,
        )
        up_data = up_resp.json()
        if up_resp.status_code not in (200, 409):
            raise RuntimeError(f"Gagal muat naik video ke video.bsky.app ({up_resp.status_code}): {json.dumps(up_data)}")

        js = up_data.get("jobStatus") if isinstance(up_data.get("jobStatus"), dict) else up_data
        job_id = str(js.get("jobId") or "")
        state = str(js.get("state") or "")
        blob = js.get("blob")

        if state == "JOB_STATE_COMPLETED" and blob:
            return blob
        if not job_id:
            raise RuntimeError(f"Tiada jobId dipulangkan oleh video.bsky.app: {json.dumps(up_data)}")

        console.print(f"[cyan]⏳ Menunggu pemprosesan video Bluesky (jobId={job_id})...[/cyan]")
        for attempt in range(1, 55):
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
                console.print(f"[green]  ✅ Video Reels siap diproses ({attempt * 2}s).[/green]")
                return blob
            if state == "JOB_STATE_FAILED":
                raise RuntimeError(f"Pemprosesan video Bluesky gagal: {json.dumps(js)}")

        raise TimeoutError("Tamat masa menunggu pemprosesan video Bluesky.")

    def create_record(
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
            json={"repo": self.session["did"], "collection": "app.bsky.feed.post", "record": record_obj},
            timeout=30,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal cipta rekod Bluesky ({resp.status_code}): {json.dumps(data)}")
        return {"uri": str(data["uri"]), "cid": str(data["cid"])}


# ==============================================================================
# 8. ORKESTRATOR UTAMA CLI (`B17`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="B17: Bluesky Vertical Reels Persona Auto-Poster")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan video & kapsyen tanpa terbit ke Bluesky.")
    parser.add_argument("--force", action="store_true", help="Keserasian bendera workflow harian.")
    parser.add_argument("--query", type=str, default="", help="Kata kunci carian Pexels khusus.")
    parser.add_argument("--clips", type=int, default=0, choices=[0, 3, 4, 5], help="Bilangan klip Pexels (0=dinamik 3-5).")
    parser.add_argument("--promo-mode", type=str, default="auto", choices=["auto", "organic", "shopee"], help="Mod komen pertama.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    cal_ctx = get_myt_context()

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = bsky_reels_redis.acquire_lock("b17_bsky_reels_post", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses B17 lain sedang aktif. Larian dihentikan.[/yellow]")
            return

    try:
        store = BskyReelsStore(BSKY_REELS_DB_PATH)
        recent_posts = store.get_recent_posts(limit=12)

        # Pilih 1 daripada 4 Mood Penalaan Stabil secara bergilir
        last_mood_id = str(recent_posts[0].get("mood_id", "")) if recent_posts else ""
        avail_moods = [m for m in REELS_AI_MOOD_PRESETS if m["mood_id"] != last_mood_id] or REELS_AI_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY VERTICAL REELS POSTER (B17)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['day_name']} ({cal_ctx['period']}) | "
                f"Mood AI: {chosen_mood['label']}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih & Analisis Muzik dari assets/music/ dengan Librosa (Gaya B20)
        target_dur = random.randint(32, 46)
        audio_clip, music_info = store.prepare_music_from_assets(target_duration_sec=target_dur)

        # 2. Tarik 3-5 Klip Pexels 9:16
        desired_clips_arg = None if args.clips == 0 else args.clips
        with console.status("[bold cyan]Menarik 3-5 klip Pexels 9:16...[/bold cyan]"):
            pex_res = fetch_and_prepare_pexels_clips(
                work_dir=WORK_DIR,
                desired_count=desired_clips_arg,
                custom_query=args.query,
                use_ai_keywords=True,
            )
        if len(pex_res.get("clips") or []) < MIN_CLEAN_CLIPS_TARGET:
            if audio_clip:
                audio_clip.close()
            raise RuntimeError(f"Klip Pexels tidak mencukupi (< 3): {pex_res.get('stats')}")

        # 3. Ekstrak 2 Snapshot/Video @ 384px & Proses OCR 1-Gambar Per Panggilan
        console.print(
            f"[bold cyan]Mengekstrak {SNAPSHOTS_PER_CLIP} snapshot/video @ {OCR_VISION_MAX_DIM}px "
            "(1 Gambar = 1 Panggilan VLM Stateless)...[/bold cyan]"
        )
        ocr_pkg = analyze_clips_2_snapshots_384px_single_call(
            pex_pkg=pex_res,
            work_dir=WORK_DIR,
            dry_run_redis=bool(args.dry_run),
        )
        clean_clips = ocr_pkg["clean_clips"]
        if not clean_clips:
            if audio_clip:
                audio_clip.close()
            raise RuntimeError("Tiada klip bersih bebas wajah manusia selepas penapisan.")

        # 4. Cantum Video Menegak 1080x1920 + Muzik Latar Librosa
        out_mp4 = WORK_DIR / f"b17_bsky_reels_{cal_ctx['now_epoch']}.mp4"
        with console.status("[bold cyan]Menyunting video menegak 1080x1920 + muzik latar...[/bold cyan]"):
            final_video_path, final_video_dur = render_vertical_reels_video(
                clips=clean_clips,
                audio_clip=audio_clip,
                music_info=music_info,
                output_mp4_path=out_mp4,
                target_duration_sec=target_dur,
            )

        # 5. Jana Kapsyen Bluesky (Stateless 1-Call + llm.reset())
        story_bm, post_caption, story_hash, vec_shard = generate_bluesky_reels_caption_stateless(
            mood=chosen_mood,
            cal_ctx=cal_ctx,
            cinematic_brief=ocr_pkg["cinematic_brief"],
            topic_category=pex_res["category"],
            pexels_query=pex_res["query"],
            music_info=music_info,
            recent_posts=recent_posts,
        )
        llm_engine.unload()

        # 6. Bina Balasan #1 (70% Interaksi Komuniti / 30% Shopee Bersasar)
        is_gaming_eligible = bool(pex_res["is_gaming_promo_eligible"] or ocr_pkg["visual_has_gaming_elements"])
        force_mode = None if args.promo_mode == "auto" else args.promo_mode
        reply_pkg = store.decide_and_build_reply(
            is_gaming_eligible=is_gaming_eligible,
            topic_hint=f"{pex_res['category']} {pex_res['query']} {ocr_pkg['cinematic_brief']}",
            recent_posts=recent_posts,
            force_promo_mode=force_mode,
            music_info=music_info,
            cal_ctx=cal_ctx,
            topic_category=pex_res["category"],
        )

        g_post = count_graphemes(post_caption)
        g_reply = count_graphemes(reply_pkg["reply_text"])

        tbl = Table(title="Ringkasan Produksi Bluesky Vertical Reels (B17)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Pexels", f"{pex_res['category']} ('{pex_res['query']}') | {len(clean_clips)} klip bersih")
        tbl.add_row(
            "OCR 2-Snap @ 384px",
            f"{ocr_pkg['total_vlm_single_calls']} panggilan VLM tunggal | Klip ditolak wajah: {len(ocr_pkg['rejected_face_ids'])}",
        )
        tbl.add_row("Muzik & Vibe Librosa", f"{music_info['title']} | {music_info['vibe']}")
        tbl.add_row("Video Reels 9:16", f"1080x1920 | {final_video_dur}s | {round(final_video_path.stat().st_size/(1024*1024), 2)} MB")
        tbl.add_row("Mood Penalaan AI", f"{chosen_mood['label']} (temp={chosen_mood['temperature']})")
        tbl.add_row("Strategi Reply #1", f"{reply_pkg['reply_mode']} ({reply_pkg['shopee_product_code']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]1/2 POST VIDEO UTAMA ({g_post}/300 grapheme):[/bold yellow]\n"
                f"[white]{post_caption}[/white]\n\n"
                f"[bold green]2/2 REPLY #1 ({reply_pkg['reply_mode']} | {g_reply}/300 grapheme):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Bluesky Reels",
                border_style="green",
            )
        )

        # 7. Terbitkan ke Bluesky AT Protocol
        post_res = {"uri": "DRY_RUN", "cid": "DRY_RUN"}
        reply_res = {"uri": "DRY_RUN", "cid": "DRY_RUN"}

        if not args.dry_run:
            pub = BlueskyReelsPublisher(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
            pub.login()
            video_blob = pub.upload_video_and_wait(final_video_path)
            video_embed = {
                "$type": "app.bsky.embed.video",
                "video": video_blob,
                "alt": f"Reels Nostalgia: {story_bm[:140]} (Muzik: {music_info['title']})",
                "aspectRatio": {"width": REEL_WIDTH, "height": REEL_HEIGHT},
            }
            post_res = pub.create_record(text=post_caption, embed=video_embed, reply_ref=None)
            console.print(f"[bold green]🚀 1/2 Video Reels Bluesky diterbitkan:[/bold green] {post_res['uri']}")

            time.sleep(2.0)
            reply_embed: Optional[Dict[str, Any]] = None
            if reply_pkg["reply_mode"] == "SHOPEE_PROMO_30" and reply_pkg["shopee_url"].startswith("http"):
                reply_embed = {
                    "$type": "app.bsky.embed.external",
                    "external": {
                        "uri": reply_pkg["shopee_url"],
                        "title": f"{reply_pkg['shopee_product_name']} ({reply_pkg['shopee_game_hint']})",
                        "description": "Set Plug & Play PlayStation 2 siap game pilihan untuk PS2 Fat & Slim.",
                    },
                }

            reply_ref = {
                "root": {"uri": post_res["uri"], "cid": post_res["cid"]},
                "parent": {"uri": post_res["uri"], "cid": post_res["cid"]},
            }
            reply_res = pub.create_record(text=reply_pkg["reply_text"], embed=reply_embed, reply_ref=reply_ref)
            console.print(f"[bold green]🚀 2/2 Reply Penutup diterbitkan:[/bold green] {reply_res['uri']}")

        post_uid = f"b17_{cal_ctx['now_epoch']}_{story_hash[:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "mood_id": chosen_mood["mood_id"],
            "character_id": cal_ctx["character"]["char_id"],
            "topic_category": pex_res["category"],
            "pexels_query": pex_res["query"],
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "music_vibe": music_info["vibe"],
            "video_duration_sec": final_video_dur,
            "story_bm": story_bm,
            "post_caption": post_caption,
            "post_graphemes": g_post,
            "story_hash": story_hash,
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_variant_idx": reply_pkg["reply_variant_idx"],
            "reply_text": reply_pkg["reply_text"],
            "bsky_post_uri": post_res["uri"],
            "bsky_post_cid": post_res["cid"],
            "bsky_reply_uri": reply_res["uri"],
            "bsky_reply_cid": reply_res["cid"],
            "vector_shard": vec_shard,
        }

        if not args.dry_run:
            store.save_record(rec=final_record, clips=clean_clips, music_info=music_info)
            console.print("[bold green]✅ Rekod disimpan ke data/ps2_bsky_reels_history.db (Terasing).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        if lock_token:
            bsky_reels_redis.release_lock("b17_bsky_reels_post", lock_token)


if __name__ == "__main__":
    main()
