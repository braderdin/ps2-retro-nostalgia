#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI BLUESKY UNSPLASH GALLERY POSTER (B19)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B19_bsky_unsplash_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Penarikan & Penggantian Pintar Gambar Unsplash (X18 + X07):
#    - Menarik 2–4 gambar berkualiti dari Unsplash dalam 1 panggilan API dan
#      menyimpan calon simpanan (`reserve_candidates`).
#    - Menjalankan OCR struktur gambar secara berasingan (1 Gambar = 1 Panggilan
#      VLM @ 384px, max_tokens=1000, reset()) dengan rujukan dalam
#      `temp/b19_ocr_sessions.json`.
#    - Menyingkirkan gambar berwajah hadapan/orang ramai (kunci 180 hari) dan
#      menggantikannya secara automatik daripada calon simpanan.
# 2. Penjanaan Cerita Galeri Bluesky (THINKING Aktif, max_tokens=2500, <= 285 Grapheme):
#    - Mengguna pakai 4 Mood Penalaan Stabil (temp=0.30 hingga 0.52) dengan mod
#      penaakulan aktif (`enable_thinking=True`), `llm.reset()`, pembersih
#      Bahasa Melayu Malaysia `T03`, atribusi rasmi jurugambar Unsplash, dan
#      potongan tepat pada noktah lengkap <= 285 grapheme.
# 3. Pengasingan Pangkalan Data SQLite3 (< 26 MB):
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_bsky_unsplash_history.db` sahaja.
#    - `data/ps2_shopee_products.db` dibuka secara READ-ONLY (`?mode=ro`) sahaja.
# 4. Connected Thread 2 Peringkat Bluesky AT Protocol (@ps2retro.bsky.social):
#    - Post #1 (Root): Galeri Multi-Foto (2–4 gambar) + Kapsyen (<= 285 grapheme).
#    - Reply #1: 70% Interaksi Komuniti (tanpa pautan) / 30% Promo Shopee Bersasar
#      (`app.bsky.embed.external` + UTF-8 Link Facets, <= 285 grapheme).
# ==============================================================================

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# PENYEDIAAN LALUAN & IMPORT MODUL TERAS (TANPA MENULIS KE .DB LAIN)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, THREADS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("PS2N_VISION_MAX_DIM", "384")
os.environ.setdefault("PS2N_VISION_MAX_TOKENS", "1000")
os.environ.setdefault("PS2N_LLM_N_CTX", "4096")

_x18_mod: Any = importlib.import_module("X18_unsplash_curated_fetcher")
getattr(_x18_mod, "_load_env_local_if_present")()

cfg: Any = importlib.import_module("X01_config")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
_vision_mod: Any = importlib.import_module("X07_vision_ocr_analyzer")

try:
    _t03_spec = importlib.util.spec_from_file_location(
        "T03_threads_bm_language_guard",
        str(THREADS_DIR / "T03_threads_bm_language_guard.py"),
    )
    if _t03_spec and _t03_spec.loader:
        t03: Any = importlib.util.module_from_spec(_t03_spec)
        _t03_spec.loader.exec_module(t03)
    else:
        t03 = None
except Exception:
    t03 = None

# Pastikan X04 & X05 tidak menulis ke ps2_sqlite_ledger.db supaya hanya DB B19 disentuh
for _mod in (_redis_mod, _vector_mod):
    _ledger_obj = getattr(_mod, "ledger_db", None)
    if _ledger_obj is not None and hasattr(_ledger_obj, "record_account_activity"):
        _ledger_obj.record_account_activity = lambda *a, **kw: None

PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
vision_analyzer: Any = getattr(_vision_mod, "vision_analyzer")

# ==============================================================================
# KONFIGURASI TERASING UNTUK B19 (BLUESKY UNSPLASH GALLERY)
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "b19_unsplash_run"

# Satu-satunya fail pangkalan data Baca & Tulis untuk B19
BSKY_UNSPLASH_DB_PATH: Path = DATA_DIR / "ps2_bsky_unsplash_history.db"
# Pangkalan data Shopee dibuka dalam mod READ-ONLY (?mode=ro) sahaja
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

OCR_LEDGER_JSON: Path = TEMP_DIR / "b19_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "b19_last_bsky_unsplash.json"

# Ruang nama Redis & Vector eksklusif untuk B19
bsky_unsplash_redis = PS2RedisShardedManager(namespace="ps2n_bsky_unsplash")
bsky_unsplash_vector = PS2VectorShardedManager(namespace="ps2n_bsky_unsplash")

# Arahkan atribut X18 ke ruang nama & DB B19 supaya sifar sentuhan pada DB/Redis X19
for _r_attr in ("unsplash_redis", "redis_sharded"):
    if hasattr(_x18_mod, _r_attr):
        setattr(_x18_mod, _r_attr, bsky_unsplash_redis)
for _v_attr in ("unsplash_vector", "vector_sharded"):
    if hasattr(_x18_mod, _v_attr):
        setattr(_x18_mod, _v_attr, bsky_unsplash_vector)
for _db_attr in ("UNSPLASH_HISTORY_DB_PATH", "HISTORY_DB_PATH"):
    if hasattr(_x18_mod, _db_attr):
        setattr(_x18_mod, _db_attr, BSKY_UNSPLASH_DB_PATH)

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")
mark_rejected_face_photos_180d: Any = getattr(_x18_mod, "mark_rejected_face_photos_180d")
mark_unsplash_photos_used_6_months: Any = getattr(_x18_mod, "mark_unsplash_photos_used_6_months")

BSKY_PDS_DEFAULT: str = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_HANDLE: str = (
    getattr(cfg, "PS2N_BLUESKY_HANDLE", "")
    or os.getenv("PS2N_BLUESKY_HANDLE", "")
).strip()
BSKY_APP_PASSWORD: str = (
    getattr(cfg, "PS2N_BLUESKY_APP_PASSWORD", "")
    or os.getenv("PS2N_BLUESKY_APP_PASSWORD", "")
).strip()

BSKY_MIN_GRAPHEMES: int = 190
BSKY_SAFE_MAX_GRAPHEMES: int = 285
BSKY_HARD_PROTOCOL_LIMIT: int = 300
BSKY_MAX_IMAGE_BYTES: int = 920 * 1024  # Selamat bawah had 976.56 KB Bluesky

STORY_MAX_TOKENS: int = 2500
OCR_MAX_TOKENS: int = 1000
UNSPLASH_VISION_MAX_DIM: int = 384
UNSPLASH_VISION_TARGET_BYTES: int = 22 * 1024

MIN_CLEAN_PHOTOS_TARGET: int = 2
MAX_FACE_REPLACEMENT_ROUNDS: int = 2

STORY_EXACT_COOLDOWN_DAYS: int = 180
STORY_SEMANTIC_EXACT_DAYS: int = 60
STORY_SEMANTIC_SIMILAR_DAYS: int = 5
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL (THINKING AKTIF, MAX_TOKENS=2500)
# ==============================================================================
UNSPLASH_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATI_VISUAL",
        "label": "Mood 1 :: Pemerhatian Struktur & Cahaya",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style_directive": "Fokus pada komposisi objek, pencahayaan, dan suasana sebenar yang kelihatan dalam galeri gambar.",
    },
    {
        "mood_id": "M2_KURATOR_ESTETIKA",
        "label": "Mood 2 :: Kurator Galeri & Ketenangan",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_directive": "Gaya renungan matang seorang pengumpul retro yang menghubungkan susunan gambar sebagai ruang rehat minda.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai Kedai Kopi",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_directive": "Gaya borak mesra macam kawan lama di Malaysia dan mengajak pembaca berkongsi pandangan mereka.",
    },
    {
        "mood_id": "M4_NOSTALGIA_2000AN",
        "label": "Mood 4 :: Nostalgia Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style_directive": "Kaitkan tona warna, objek, dan suasana gambar dengan kenangan zaman membesar era 2000-an.",
    },
]

WEEKLY_UNSPLASH_CHARACTERS: List[Dict[str, str]] = [
    {
        "char_id": "UNSPLASH_ISNIN_KOLEKTOR",
        "label": "Pengumpul Barang Klasik",
        "persona_guide": "Gaya abang-abang santai yang menghargai barangan klasik dan perkakasan lama.",
    },
    {
        "char_id": "UNSPLASH_SELASA_PENULIS",
        "label": "Sembang Santai Kedai Kopi",
        "persona_guide": "Bercerita bersahaja macam bersembang dengan kawan lama di kedai kopi.",
    },
    {
        "char_id": "UNSPLASH_RABU_GALERI",
        "label": "Kurator Visual & Cahaya",
        "persona_guide": "Menghayati suasana, pencahayaan, dan ketenangan ruang dalam gambar.",
    },
    {
        "char_id": "UNSPLASH_KHAMIS_TEKNOLOGI",
        "label": "Pemerhati Teknologi Klasik",
        "persona_guide": "Mengimbau keseronokan hiburan dan gajet era 2000-an dengan nada santai.",
    },
    {
        "char_id": "UNSPLASH_JUMAAT_PENGEMBARA",
        "label": "Kaki Lepak Hujung Minggu",
        "persona_guide": "Nada ceria dan relaks melepaskan penat selepas seminggu bekerja.",
    },
    {
        "char_id": "UNSPLASH_SABTU_ARKITEK_RUANG",
        "label": "Peminat Setup & Sudut Meja",
        "persona_guide": "Suka berkongsi inspirasi susun atur ruang dan sudut santai di rumah.",
    },
    {
        "char_id": "UNSPLASH_AHAD_NOSTALGIA",
        "label": "Penjaga Arkib Era 2000-an",
        "persona_guide": "Nada mesra dan hangat meluangkan masa lapang hujung minggu di rumah.",
    },
]

TEMPLATE_EMOJI_PAIRS: List[Tuple[str, str]] = [
    ("📸", "✨"),
    ("🕹️", "🌙"),
    ("🎮", "🔥"),
    ("☕", "🌿"),
    ("📺", "💫"),
    ("💾", "✨"),
]

# 20 Variasi Komen Interaksi Komuniti (70% Mod Organik — Tanpa Link)
BSKY_UNSPLASH_ORGANIC_REPLIES_20: List[str] = [
    "💬 Antara gambar-gambar dalam galeri ni, gambar nombor berapa yang paling kena dengan citarasa korang?",
    "🕹️ Jujur cakap geng, kalau diberi peluang susun balik satu sudut santai kat rumah, tema macam mana korang pilih?",
    "🌙 Suasana dalam koleksi gambar ni memang menggamit memori lama. Korang dari negeri mana yang tengah singgah tengok?",
    "🎮 Cuba kongsi satu kenangan paling mahal zaman korang membesar era 2000-an yang sampai sekarang masih teringat!",
    "✨ Kadang-kadang tengok gambar yang tenang macam ni pun dah cukup buat fikiran rasa lapang lepas penat kerja. Betul tak?",
    "☕ Korang jenis suka layan masa santai sambil minum kopi panas ke teh tarik kat rumah?",
    "📺 Siapa kat sini pernah merasa zaman TV kotak CRT dan bunyi skrin boot konsol klasik? Cuba angkat tangan sikit kat komen!",
    "🔥 Kalau korang dapat cuti sehari tanpa gangguan kerja atau telefon, apa aktiviti santai pertama yang korang nak buat?",
    "💾 Benda lama ni nilai dia bukan pada harga semata-mata, tapi pada kenangan yang melekat kat situ. Korang setuju tak?",
    "🌿 Visual bersih dan pencahayaan kemas macam ni memang sedap mata memandang. Korang lebih suka suasana siang ke malam?",
    "🎧 Korang jenis buat kerja atau lepak dalam bilik terang-benderang ke lebih suka lampu malap yang tenang?",
    "🏆 Antara game lumba kereta, bola sepak klasik, dengan game pengembaraan, mana satu yang paling banyak habiskan masa korang dulu?",
    "💡 Tip santai dari min: sekali-sekala jauhkan diri sekejap dari skrin dan nikmati suasana sekeliling supaya minda segar semula.",
    "👾 Ramai geng 30-an sekarang mula minat balik gaya retro dan barang klasik. Korang pun ada simpan lagi barang lama zaman sekolah?",
    "🎯 Gambar macam ni kalau dijadikan wallpaper telefon atau komputer pun memang ngam! Korang suka gaya minimalis ke neon?",
    "🚀 Terima kasih yang sudi singgah dan baca sampai habis! Jangan lupa follow untuk koleksi visual & cerita nostalgia seterusnya.",
    "🎲 Korang lagi suka suasana rumah yang sunyi tenang ke suasana riuh-rendah bila member atau adik-beradik berkumpul?",
    "⚡ Kalau boleh putar balik masa ke tahun 2004 selama satu petang sahaja, perkara pertama apa yang korang nak buat?",
    "🌟 Apa perkataan pertama yang terlintas dalam fikiran korang bila tengok koleksi gambar kali ni?",
    "🛠️ Korang jenis suka kemas dan susun sendiri sudut meja kat rumah ke biarkan je gaya bebas asalkan selesa?",
]

# 16 Variasi Komen Promo Shopee Bersasar (30% Mod Promo + External Link Card)
BSKY_UNSPLASH_SHOPEE_REPLIES_16: List[str] = [
    "🎮 Rindu nak hidupkan semula konsol PS2 lama kat rumah tanpa risau CD calar atau lens rosak? Semak {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🕹️ Ramai geng 30-an dah keluarkan balik PS2 dari stor dan main guna storan OPL! Tengok pakej {product_name} ({game_hint}):\n👉 {shopee_url}",
    "💾 Konsol PS2 kat rumah lens dah lemah tak baca disk? Terus guna {product_name} ({game_hint}) siap isi game pilihan:\n👉 {shopee_url}",
    "🔥 Nak pilih sendiri senarai game klasik PS2 siap masuk dalam pendrive atau hardisk? Klik pautan {product_name} di Shopee:\n👉 {shopee_url}",
    "⚡ Senang kerja sekarang, cucuk je kat port USB PS2 terus keluar menu OPL! Usha {product_name} kat sini:\n👉 {shopee_url}",
    "🎯 Khas untuk peminat PS2 di Malaysia! Pilih set {product_name} ({game_hint}) yang serasi dengan konsol anda:\n👉 {shopee_url}",
    "📀 Dah penat tiup disk PS2 tapi masih sangkut kat skrin loading? Beralih ke {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}",
    "✨ Cara paling selamat untuk main ratusan game PS2 tanpa perlu ubah suai bahagian dalam konsol. Semak {product_name}:\n👉 {shopee_url}",
    "🚀 Nak marathon game klasik PS2 hujung minggu ni dengan member atau anak-anak? Tempah {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🛡️ Setiap unit {product_name} diuji satu per satu sebelum pos supaya lancar di PS2 Fat & Slim. Klik sini:\n👉 {shopee_url}",
    "🎲 Dari game aksi, lumba kereta sampai bola sepak era 2000-an, semuanya ada dalam {product_name} ({game_hint}):\n👉 {shopee_url}",
    "🔧 Tak kira konsol PS2 Matrix mahupun Non-Matrix, ada jalan mudah untuk main dari USB. Semak {product_name}:\n👉 {shopee_url}",
    "🌟 Hidupkan semula bunyi skrin boot ikonik PS2 kat TV ruang tamu malam ni! Tengok {product_name} ({game_hint}):\n👉 {shopee_url}",
    "👾 Nak bagi anak-anak rasa pengalaman game zaman kita membesar dulu? Klik pautan {product_name} di Shopee kami:\n👉 {shopee_url}",
    "📦 Stok set pendrive & hardisk PS2 siap sedia dengan pelbagai saiz untuk geng retro Malaysia. Semak di Shopee:\n👉 {shopee_url}",
    "📺 Lengkapkan sudut gaming retro kat rumah korang dengan koleksi game PS2 pilihan sendiri! Klik {product_name}:\n👉 {shopee_url}",
]

CROWD_AND_FRONT_FACE_HINTS: Set[str] = {
    "selfie", "portrait", "headshot", "crowd", "audience", "group of people",
    "many people", "facing camera", "looking at camera", "wajah", "muka",
    "ramai orang", "kumpulan orang",
}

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
# 3. KONTEKS MASA MALAYSIA (MYT) & OCR STRUKTUR GAMBAR (1 GAMBAR / PANGGILAN)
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
    character = WEEKLY_UNSPLASH_CHARACTERS[wd % len(WEEKLY_UNSPLASH_CHARACTERS)]

    if 5 <= hour < 12:
        period = "Pagi"
        allowed_cues = "pagi ni, hari ni"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        allowed_cues = "tengah hari ni, hari ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
    elif 15 <= hour < 19:
        period = "Petang"
        allowed_cues = "petang ni, hari ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
    elif 19 <= hour < 23:
        period = "Malam"
        allowed_cues = "malam ni, malam-malam macam ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
    else:
        period = "Lewat Malam"
        allowed_cues = "lewat malam ni, malam ni"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"

    ts_display = (
        f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | "
        f"{now.strftime('%I:%M %p')} MYT ({period})"
    )
    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "hour": hour,
        "day_name": days_bm[wd],
        "period": period,
        "allowed_cues": allowed_cues,
        "forbidden_regex": forbidden_re,
        "timestamp_display": ts_display,
        "character": character,
    }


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


def _is_photo_flagged_face_or_crowd(v_res: Dict[str, Any]) -> bool:
    if bool(v_res.get("has_human_face", False)):
        return True
    objs_str = " ".join(str(x) for x in v_res.get("detected_objects", [])).lower()
    desc_str = str(v_res.get("retro_nostalgia_angle", "")).lower()
    combined = f"{objs_str} {desc_str}"
    if any(ok_w in combined for ok_w in ("from behind", "back view", "side view", "dari belakang", "dari sisi", "hands only")):
        return False
    return any(bad_term in combined for bad_term in CROWD_AND_FRONT_FACE_HINTS)


def _save_ocr_json_reference(json_path: Path, items: List[Dict[str, Any]], status: str) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at_myt": datetime.now(tz=MYT).isoformat(),
        "status": status,
        "vision_max_dim": UNSPLASH_VISION_MAX_DIM,
        "vision_max_tokens": OCR_MAX_TOKENS,
        "total_clean_photos": len(items),
        "photos": items,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def build_multi_photo_story_brief(
    records: List[Dict[str, Any]],
    photos: List[Dict[str, Any]],
) -> str:
    """Menyusun ringkasan struktur visual terperinci mengikut urutan galeri (Gambar 1 -> Gambar N)."""
    if not records:
        return "Koleksi gambar estetik dengan pencahayaan tenang yang menggamit nostalgia."

    by_id = {str(r["photo_id"]): r for r in records}
    photo_meta_by_id = {str(p["id"]): p for p in photos}
    ordered = [by_id[str(p["id"])] for p in photos if str(p["id"]) in by_id] or records
    total_n = len(ordered)

    lines: List[str] = []
    for idx, rec in enumerate(ordered, 1):
        pid = str(rec.get("photo_id", ""))
        p_meta = photo_meta_by_id.get(pid, {})
        role_tag = (
            "Pembuka Visual"
            if idx == 1
            else ("Penutup Galeri" if idx == total_n else f"Perincian Babak #{idx}")
        )
        objs = ", ".join(rec.get("detected_objects", [])[:4]) or "suasana santai"
        platform_tag = str(rec.get("console_platform") or "").strip()
        ocr_val = str(rec.get("ocr_text", "None")).strip()
        ocr_note = f" | Teks Terbaca: '{ocr_val}'" if (ocr_val and ocr_val.lower() != "none") else ""
        raw_alt = str(p_meta.get("description") or "").strip()
        alt_note = f" | Konteks Asal: {raw_alt[:90]}" if raw_alt else ""
        desc = rec.get("scene_description") or "Sudut visual menarik dengan pencahayaan kemas."
        lines.append(
            f"- Gambar {idx}/{total_n} [{role_tag}]: {desc} "
            f"(Elemen Utama: {objs} | Kategori Visual: {platform_tag}{ocr_note}{alt_note})"
        )
    return "\n".join(lines)


def analyze_photos_with_smart_face_replacement(
    pex_pkg: Dict[str, Any],
    work_dir: Path,
    dry_run_redis: bool = False,
) -> Dict[str, Any]:
    """
    Menganalisis struktur setiap gambar secara berasingan (1 Gambar = 1 Panggilan VLM @ 384px,
    max_tokens=1000, reset()), menyingkirkan wajah hadapan/orang ramai, dan menggantikannya
    daripada `reserve_candidates`.
    """
    desired_target = max(MIN_CLEAN_PHOTOS_TARGET, int(pex_pkg.get("target_photos_requested") or len(pex_pkg["photos"])))
    queue_photos: List[Dict[str, Any]] = list(pex_pkg["photos"])
    reserve_pool: List[Dict[str, Any]] = list(pex_pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pex_pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pex_pkg.get("seen_ids") or []) if i)

    verified_clean_photos: List[Dict[str, Any]] = []
    verified_records: List[Dict[str, Any]] = []
    rejected_face_ids: List[str] = []
    call_counter = 0
    order_counter = 0
    replacement_rounds = 0

    _save_ocr_json_reference(OCR_LEDGER_JSON, verified_records, "INIT")

    try:
        for round_idx in range(0, MAX_FACE_REPLACEMENT_ROUNDS + 1):
            if not queue_photos:
                break

            round_clean: List[Dict[str, Any]] = []
            round_rejected: List[str] = []
            vlm_candidates: List[Tuple[int, Dict[str, Any]]] = []

            for ph in queue_photos:
                order_counter += 1
                pid = str(ph["id"])
                if _detect_front_face_opencv(Path(ph["local_path"])):
                    round_rejected.append(pid)
                else:
                    vlm_candidates.append((order_counter, ph))

            for p_ord, ph_obj in vlm_candidates:
                call_counter += 1
                pid = str(ph_obj["id"])
                single_path = [Path(ph_obj["local_path"])]

                console.print(
                    f"  [cyan]🔍 [Panggilan OCR #{call_counter} — Gambar #{p_ord}][/cyan] "
                    f"Menganalisis struktur 1 gambar @ {UNSPLASH_VISION_MAX_DIM}px (max_tokens={OCR_MAX_TOKENS})..."
                )

                raw_vlm = getattr(vision_analyzer, "_llm", None)
                if raw_vlm is not None and hasattr(raw_vlm, "reset"):
                    raw_vlm.reset()

                photo_desc_hint = str(ph_obj.get("description") or "").strip()[:110]
                ok_v, v_items, v_meta = vision_analyzer.analyze_images(
                    image_sources=single_path,
                    save_compressed_dir=work_dir / f"ocr_single_{call_counter:02d}",
                    auto_unload=False,
                    max_tokens=OCR_MAX_TOKENS,
                    context_hint=(
                        f"Category: {pex_pkg['category']} | Query: {pex_pkg['query']} | "
                        f"Alt Note: {photo_desc_hint or 'None'}. "
                        "Analyze the complete visual structure: foreground subject, background setting, "
                        "lighting & color tone, key objects, and any visible text/labels. "
                        "In 'retro_nostalgia_angle', write 1 rich natural Bahasa Melayu Malaysia sentence "
                        "(15-24 words) describing the scene's composition, lighting, and atmosphere clearly. "
                        "STRICT RULE: Set has_human_face=true if ANY front/side human face, selfie, or crowd is visible. "
                        "Set has_human_face=false ONLY for pure objects/scenery, hands-only, or pure back-of-head views."
                    ),
                    skip_failed=True,
                    max_dim=UNSPLASH_VISION_MAX_DIM,
                    target_bytes=UNSPLASH_VISION_TARGET_BYTES,
                )

                if not ok_v or not v_items:
                    rec = {
                        "batch_no": call_counter,
                        "photo_order": p_ord,
                        "photo_id": pid,
                        "compressed_kb": 0.0,
                        "detected_objects": [pex_pkg["query"]],
                        "ocr_text": "None",
                        "console_platform": "General Gaming",
                        "is_ps2_relevant": bool(pex_pkg["is_gaming_promo_eligible"]),
                        "has_human_face": False,
                        "scene_description": ph_obj.get("description") or f"Visual {pex_pkg['query']} dengan pencahayaan kemas.",
                    }
                    verified_records.append(rec)
                    round_clean.append(ph_obj)
                    _save_ocr_json_reference(OCR_LEDGER_JSON, verified_records, "RUNNING")
                    continue

                v_res = v_items[0]
                if _is_photo_flagged_face_or_crowd(v_res):
                    round_rejected.append(pid)
                    continue

                rec = {
                    "batch_no": call_counter,
                    "photo_order": p_ord,
                    "photo_id": pid,
                    "compressed_kb": float(v_res.get("compressed_kb", 0.0)),
                    "detected_objects": list(v_res.get("detected_objects", [])),
                    "ocr_text": str(v_res.get("ocr_text", "None")).strip(),
                    "console_platform": str(v_res.get("console_platform", "General Gaming")).strip(),
                    "is_ps2_relevant": bool(v_res.get("is_ps2_relevant", False)),
                    "has_human_face": False,
                    "scene_description": str(v_res.get("retro_nostalgia_angle", "")).strip(),
                }
                verified_records.append(rec)
                round_clean.append(ph_obj)
                _save_ocr_json_reference(OCR_LEDGER_JSON, verified_records, "RUNNING")

                console.print(
                    f"  [green]✅ OCR #{call_counter} selesai[/green] "
                    f"({v_meta.get('inference_sec', 0)}s | {v_meta.get('max_compressed_kb', 0)} KB)"
                )

            for c_ph in round_clean:
                if str(c_ph["id"]) not in {str(x["id"]) for x in verified_clean_photos}:
                    verified_clean_photos.append(c_ph)

            for r_pid in round_rejected:
                verified_records = [x for x in verified_records if str(x.get("photo_id")) != r_pid]
                if r_pid not in rejected_face_ids:
                    rejected_face_ids.append(r_pid)

            if round_rejected and not dry_run_redis:
                mark_rejected_face_photos_180d(round_rejected, post_uid="b19_face_reject")

            if len(verified_clean_photos) >= desired_target or round_idx >= MAX_FACE_REPLACEMENT_ROUNDS:
                break

            needed = desired_target - len(verified_clean_photos)
            replacement_rounds += 1
            console.print(
                f"[bold yellow]🔄 [Penggantian Pintar Gambar #{replacement_rounds}][/bold yellow] "
                f"Gambar bersih: {len(verified_clean_photos)}/{desired_target}. Menarik {needed} gambar ganti..."
            )
            replacements, reserve_pool = download_and_prepare_reserve_photos(
                reserve_candidates=reserve_pool,
                work_dir=work_dir,
                needed_count=needed,
                seen_batch_sha256=seen_shas,
                existing_ids=seen_ids,
            )

            if len(replacements) < needed:
                safe_cats = ["UNSPLASH_NATURE_SERENITY", "UNSPLASH_CYBER_NEON_CITY", "UNSPLASH_RAINY_NIGHT_MOOD"]
                fb_cat = random.choice(safe_cats)
                fb_q = random.choice(UNSPLASH_CURATED_CATEGORIES[fb_cat]["queries"])
                try:
                    fb_pkg = fetch_and_prepare_unsplash_photos(
                        work_dir=work_dir,
                        desired_count=needed - len(replacements),
                        custom_query=fb_q,
                        force_gaming_promo=False,
                        use_ai_keywords=False,
                    )
                    for fph in fb_pkg.get("photos") or []:
                        if str(fph["id"]) not in seen_ids:
                            seen_ids.add(str(fph["id"]))
                            replacements.append(fph)
                    reserve_pool.extend(fb_pkg.get("reserve_candidates") or [])
                except Exception as exc:
                    console.print(f"  [yellow]⚠️ Amaran carian ganti Unsplash: {exc}[/yellow]")

            queue_photos = replacements
    finally:
        vision_analyzer.unload()

    _save_ocr_json_reference(OCR_LEDGER_JSON, verified_records, "COMPLETED")

    gaming_hits = sum(
        1
        for r in verified_records
        if r.get("is_ps2_relevant")
        or any(
            kw in f"{' '.join(r.get('detected_objects', []))} {r.get('ocr_text', '')} {r.get('console_platform', '')}".lower()
            for kw in ("ps2", "playstation", "console", "controller", "dualshock", "crt", "arcade", "usb", "hdd", "game")
        )
    )
    story_brief = build_multi_photo_story_brief(verified_records, verified_clean_photos)

    return {
        "clean_photos": verified_clean_photos,
        "rejected_face_ids": rejected_face_ids,
        "replacement_rounds": replacement_rounds,
        "total_vlm_calls": call_counter,
        "records": verified_records,
        "visual_has_gaming_elements": gaming_hits >= 1,
        "story_brief": story_brief,
    }


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA EKSKLUSIF B19 (`data/ps2_bsky_unsplash_history.db`)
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


class BskyUnsplashStore:
    """
    Pengurus pangkalan data eksklusif untuk B19:
    - Baca & Tulis EKSKLUSIF: `data/ps2_bsky_unsplash_history.db`.
    - Baca Sahaja (?mode=ro): `data/ps2_shopee_products.db`.
    """

    def __init__(self, db_path: Path = BSKY_UNSPLASH_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS unsplash_post_history (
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
                    post_graphemes INTEGER DEFAULT 0,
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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_buh_epoch ON unsplash_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_buh_hash ON unsplash_post_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 10) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM unsplash_post_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def decide_and_build_reply(
        self,
        is_gaming_eligible: bool,
        topic_hint: str,
        recent_posts: List[Dict[str, Any]],
        force_promo_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Membina Balasan #1 Bluesky (<= 285 grapheme): 70% Interaksi / 30% Shopee (?mode=ro)."""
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
            total_org = len(BSKY_UNSPLASH_ORGANIC_REPLIES_20)
            cands = [f"buorg_{i:02d}" for i in range(total_org)]
            excl = [f"buorg_{i:02d}" for i in used_org[:12]]
            picked = bsky_unsplash_redis.pick_least_used_item("b19_organic_replies", cands, exclude_ids=excl)
            idx = int(picked.split("_")[1]) if (picked and picked.startswith("buorg_")) else random.randrange(total_org)

            return {
                "reply_mode": "ORGANIC_FOLLOWER_70",
                "shopee_product_code": "TRAFFIC_ONLY",
                "shopee_product_name": "Mod Interaksi Komuniti (Tanpa Link)",
                "shopee_game_hint": "",
                "shopee_url": "-",
                "reply_variant_idx": idx,
                "reply_text": BSKY_UNSPLASH_ORGANIC_REPLIES_20[idx],
            }

        low = topic_hint.lower()
        if "matrix" in low:
            target_compat = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "memory card", "fortuna")):
            target_compat = "MOD_CARD_ONLY"
        elif any(k in low for k in ("console", "ps2", "playstation", "crt", "controller", "opl")):
            target_compat = "NON_MATRIX_OPL_SET"
        else:
            target_compat = "UNIVERSAL_STORAGE"

        ro_conn = _open_readonly_sqlite(SHOPEE_DB_PATH)
        if ro_conn is None:
            raise FileNotFoundError(f"Fail Shopee tidak ditemui: {SHOPEE_DB_PATH}")

        ro_conn.row_factory = sqlite3.Row
        try:
            all_prods = [
                dict(r)
                for r in ro_conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
            ]
        finally:
            ro_conn.close()

        recent_codes = [
            str(p.get("shopee_product_code", ""))
            for p in recent_posts[:5]
            if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
        ]
        fresh_prods = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
        compat_prods = [r for r in fresh_prods if r["compatibility"] == target_compat] or fresh_prods
        by_code = {r["product_code"]: r for r in compat_prods}

        picked_code = bsky_unsplash_redis.pick_least_used_item(
            "b19_shopee_products",
            list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        prod = by_code.get(picked_code or "", compat_prods[0])

        used_shp = [
            int(p["reply_variant_idx"])
            for p in recent_posts
            if p.get("reply_mode") == "SHOPEE_PROMO_30" and p.get("reply_variant_idx") is not None
        ]
        total_shp = len(BSKY_UNSPLASH_SHOPEE_REPLIES_16)
        s_cands = [f"bushp_{i:02d}" for i in range(total_shp)]
        s_excl = [f"bushp_{i:02d}" for i in used_shp[:10]]
        picked_s = bsky_unsplash_redis.pick_least_used_item("b19_shopee_replies", s_cands, exclude_ids=s_excl)
        s_idx = int(picked_s.split("_")[1]) if (picked_s and picked_s.startswith("bushp_")) else random.randrange(total_shp)

        p_name = format_shopee_tier_label(prod)
        g_hint = str(prod.get("game_count_hint") or "koleksi game PS2").strip()
        url = str(prod["shopee_url"]).strip()
        rendered = BSKY_UNSPLASH_SHOPEE_REPLIES_16[s_idx].format(
            product_name=p_name,
            game_hint=g_hint,
            shopee_url=url,
        )
        if count_graphemes(rendered) > BSKY_SAFE_MAX_GRAPHEMES:
            rendered = f"🎮 Rindu nak layan koleksi klasik PS2 kat rumah tanpa pening CD calar? Semak {p_name}:\n👉 {url}"

        return {
            "reply_mode": "SHOPEE_PROMO_30",
            "shopee_product_code": str(prod["product_code"]),
            "shopee_product_name": p_name,
            "shopee_game_hint": g_hint,
            "shopee_url": url,
            "reply_variant_idx": s_idx,
            "reply_text": rendered,
        }

    def save_record(self, rec: Dict[str, Any], photos: List[Dict[str, Any]]) -> None:
        post_uid = rec["post_uid"]
        unsplash_ids = [str(p["id"]) for p in photos]
        photo_shas = [str(p["sha256"]) for p in photos if p.get("sha256")]
        photographers = [str(p["photographer_name"]) for p in photos]

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO unsplash_post_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, unsplash_query, unsplash_ids_json,
                    photo_sha256_json, photographers_json, photo_count, story_bm,
                    post_caption, post_graphemes, story_hash, reply_mode,
                    shopee_product_code, shopee_url, reply_variant_idx, reply_text,
                    bsky_post_uri, bsky_post_cid, bsky_reply_uri, bsky_reply_cid, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uid,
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
                    len(photos),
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
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

        mark_unsplash_photos_used_6_months(
            photos=photos,
            category=rec["topic_category"],
            query_str=rec["unsplash_query"],
            post_uid=post_uid,
        )

        bsky_unsplash_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "bsky_unsplash",
                "published_at": rec["posted_epoch"],
                "bsky_post_uri": rec["bsky_post_uri"],
                "topic_category": rec["topic_category"],
                "unsplash_ids": unsplash_ids,
            },
            dedup_fingerprint=f"b19_story:{rec['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        bsky_unsplash_redis.increment_rotation_score("b19_mood_presets", rec["mood_id"])
        if rec["reply_mode"] == "ORGANIC_FOLLOWER_70":
            bsky_unsplash_redis.increment_rotation_score("b19_organic_replies", f"buorg_{rec['reply_variant_idx']:02d}")
        else:
            bsky_unsplash_redis.increment_rotation_score("b19_shopee_products", rec["shopee_product_code"])
            bsky_unsplash_redis.increment_rotation_score("b19_shopee_replies", f"bushp_{rec['reply_variant_idx']:02d}")

        try:
            bsky_unsplash_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"b19_unsplash:{rec['topic_category']}:{rec['unsplash_query']}",
                story_text=rec["story_bm"],
                extra_meta={
                    "platform": "bluesky_unsplash",
                    "topic_category": rec["topic_category"],
                    "posted_epoch": rec["posted_epoch"],
                },
            )
        except Exception:
            pass


# ==============================================================================
# 5. PENJANA CERITA GALERI BLUESKY (THINKING 2500 TOKEN + <= 285 GRAPHEME)
# ==============================================================================
def _format_compact_unsplash_credit(photos: List[Dict[str, Any]]) -> str:
    unique_names: List[str] = []
    for ph in photos:
        name = str(ph.get("photographer_name", "")).strip()
        if name and name not in unique_names:
            unique_names.append(name)
    if not unique_names:
        return "📸 Koleksi Unsplash"
    if len(unique_names) <= 2:
        return f"📸 {', '.join(unique_names)} / Unsplash"
    return f"📸 {unique_names[0]}, {unique_names[1]} & rakan / Unsplash"


def _polish_bm_story_body(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    if t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        txt = str(
            t03.scrub_indonesian_to_bm(
                txt,
                replace_first_person=True,
                strip_emojis=True,
                strip_hashtags=True,
                self_ref=self_ref,
            )
        )
    txt = clean_and_scrub_bm_story(txt, max_chars=240)
    txt = re.sub(r"^(?:kapsyen|cerita|nota|hasil|output|post|admin|min)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"\b(aku|saya)\b", self_ref, txt, flags=re.IGNORECASE)
    txt = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"[^\x20-\x7E]", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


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
        if count_graphemes(cand) >= 75:
            words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
            if words and words[-1] not in DANGLING_END_WORDS:
                return cand
    return None


def _invoke_stateless_thinking_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = STORY_MAX_TOKENS,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    use_thinking = bool(mood.get("enable_thinking", True))

    if use_thinking:
        sys_msg = system_prompt.strip()
        usr_msg = (
            f"{user_prompt.strip()}\n\n"
            "(Fikirkan dahulu secara ringkas dalam <think>...</think> tentang bagaimana susunan "
            "gambar-gambar ini saling berkait dalam Bahasa Melayu Malaysia yang santai sebelum "
            "menulis jawapan akhir selepas </think>.)"
        )
    else:
        sys_msg = f"{system_prompt.strip()}\n/no_think"
        usr_msg = f"{user_prompt.strip()}\n/no_think"

    raw_llm = llm_engine.ensure_loaded()
    if hasattr(raw_llm, "reset"):
        raw_llm.reset()

    ctx_limit = raw_llm.n_ctx() if hasattr(raw_llm, "n_ctx") else 4096
    safe_max_tokens = min(max_tokens, max(1200, int(ctx_limit) - 450))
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
        "max_tokens": safe_max_tokens,
    }
    try:
        resp: Any = raw_llm.create_chat_completion(
            **call_kwargs,
            chat_template_kwargs={"enable_thinking": use_thinking},
        )
    except TypeError:
        resp = raw_llm.create_chat_completion(**call_kwargs)

    elapsed = round(time.perf_counter() - t0, 2)
    raw_text = str(resp["choices"][0]["message"].get("content") or "")
    return {"raw_text": raw_text, "elapsed_sec": elapsed}


def generate_bsky_unsplash_caption_stateless(
    mood: Dict[str, Any],
    story_brief: str,
    topic_category: str,
    unsplash_query: str,
    photos: List[Dict[str, Any]],
    cal_ctx: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Tuple[str, str, str, int]:
    """
    Menjana kapsyen galeri Bluesky (<= 285 grapheme) menggunakan mod THINKING aktif
    (max_tokens=2500) + atribusi jurugambar Unsplash + noktah lengkap.
    """
    self_ref = random.choice(["min", "admin"])
    char_obj = cal_ctx["character"]
    photo_count = len(photos)
    credit_line = _format_compact_unsplash_credit(photos)

    is_retro_cat = any(k in topic_category.upper() for k in ("RETRO", "GAMING", "ARCADE", "CRT", "TECH", "SETUP"))
    hashtags = "#PS2Malaysia #RetroGaming" if is_retro_cat else "#RetroVibes #SantaiMalaysia"
    em_a, em_b = random.choice(TEMPLATE_EMOJI_PAIRS)

    footer_block = f"\n\n{credit_line}\n{hashtags}"
    max_body_g = BSKY_SAFE_MAX_GRAPHEMES - count_graphemes(footer_block) - 6

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai Malaysia berusia 35 tahun yang mengendalikan akaun Bluesky "
        "'PS2 Retro Nostalgia'.\n"
        f"Watak hari ni: {char_obj['label']} — {char_obj['persona_guide']}\n"
        f"Gaya penulisan ({mood['label']}): {mood['style_directive']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"- Tulis 1 hingga 2 ayat santai dalam Bahasa Melayu Malaysia harian (sepanjang 125 hingga {max(145, max_body_g - 5)} aksara) "
        f"yang menghubungkan {photo_count} keping gambar dalam galeri ini.\n"
        f"- Bahasakan diri sebagai '{self_ref}' dan sapa pembaca sebagai 'korang' atau 'geng'.\n"
        f"- Waktu sekarang ialah {cal_ctx['period']} ({cal_ctx['allowed_cues']}).\n"
        "- Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa URL, dan tutup dengan noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"Tema galeri ({photo_count} keping gambar): {unsplash_query}\n"
        f"Struktur & Susunan Gambar (OCR):\n{story_brief}\n\n"
        f"Tulis kapsyen ringkas Bluesky daripada '{self_ref}' (125-{max(145, max_body_g - 5)} aksara):"
    )

    for _ in range(1, 5):
        inf = _invoke_stateless_thinking_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=mood,
            max_tokens=STORY_MAX_TOKENS,
        )
        cleaned = _polish_bm_story_body(inf["raw_text"], self_ref=self_ref)
        if not cleaned or len(cleaned) < 80:
            continue
        if re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
            continue

        fitted = _fit_complete_sentence_under_budget(cleaned, max_g=max_body_g)
        if not fitted:
            continue

        s_hash = hashlib.sha256(fitted.lower().encode("utf-8")).hexdigest()
        dup_r, _ = bsky_unsplash_redis.is_duplicate_fingerprint(f"b19_story:{s_hash}")
        if dup_r:
            continue

        try:
            is_dup_v, _, vec_shard = bsky_unsplash_vector.check_semantic_duplicate(
                game_title=f"b19_unsplash:{topic_category}:{unsplash_query}",
                candidate_story=fitted,
                similarity_threshold=0.80,
                exact_threshold=0.95,
                exact_cooldown_days=STORY_SEMANTIC_EXACT_DAYS,
                similar_cooldown_days=STORY_SEMANTIC_SIMILAR_DAYS,
                now_epoch=cal_ctx["now_epoch"],
            )
            if is_dup_v:
                continue
        except Exception:
            vec_shard = 0

        final_caption = f"{em_a} {fitted} {em_b}{footer_block}"
        if count_graphemes(final_caption) > BSKY_SAFE_MAX_GRAPHEMES:
            final_caption = f"{fitted}{footer_block}"
        return fitted, final_caption, s_hash, vec_shard

    fallback_body = (
        f"Susunan {photo_count} gambar bertema {unsplash_query} ni memang tenang pandangan mata dan "
        f"menggamit kenangan santai {cal_ctx['period'].lower()} {self_ref} dengan korang."
    )
    fitted_fb = _fit_complete_sentence_under_budget(fallback_body, max_g=max_body_g) or (
        f"Koleksi {photo_count} gambar bertema {unsplash_query} ni memang menggamit suasana santai era 2000-an."
    )
    s_hash = hashlib.sha256(fitted_fb.lower().encode("utf-8")).hexdigest()
    final_caption = f"{em_a} {fitted_fb} {em_b}{footer_block}"
    if count_graphemes(final_caption) > BSKY_SAFE_MAX_GRAPHEMES:
        final_caption = f"{fitted_fb}{footer_block}"
    return fitted_fb, final_caption, s_hash, 0


# ==============================================================================
# 6. PENERBIT GALERI MULTI-FOTO BLUESKY AT PROTOCOL (POST #1 + REPLY #1)
# ==============================================================================
def _prepare_bsky_jpeg_items(clean_photos: List[Dict[str, Any]], work_dir: Path) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for idx, ph in enumerate(clean_photos[:4], 1):
        src_p = Path(ph["local_path"])
        if not src_p.exists():
            continue
        with Image.open(src_p) as im_raw:
            im = im_raw.convert("RGB")
            if max(im.size) > 1280:
                im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            out_file = work_dir / f"b19_upload_{idx:02d}_{ph['id']}.jpg"
            for q in (88, 80, 72, 62):
                im.save(out_file, format="JPEG", quality=q, optimize=True)
                if out_file.stat().st_size <= BSKY_MAX_IMAGE_BYTES:
                    break
            if out_file.exists() and out_file.stat().st_size <= BSKY_MAX_IMAGE_BYTES:
                items.append(
                    {
                        "path": out_file,
                        "width": int(im.size[0]),
                        "height": int(im.size[1]),
                        "photographer": str(ph.get("photographer_name") or "Unsplash"),
                    }
                )
    return items


class BlueskyUnsplashPublisher:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.did: str = ""
        self.access_jwt: str = ""

    def authenticate(self) -> None:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({self.handle}): {json.dumps(data)}")
        self.did = str(data["did"])
        self.access_jwt = str(data["accessJwt"])

    def upload_image_blob(self, img_path: Path) -> Dict[str, Any]:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.repo.uploadBlob",
            headers={
                "Authorization": f"Bearer {self.access_jwt}",
                "Content-Type": "image/jpeg",
            },
            data=img_path.read_bytes(),
            timeout=45,
        )
        data = resp.json()
        if resp.status_code != 200 or "blob" not in data:
            raise RuntimeError(f"Gagal muat naik blob gambar {img_path.name}: {json.dumps(data)}")
        return data["blob"]

    def publish_gallery_with_reply(
        self,
        post_caption: str,
        image_items: List[Dict[str, Any]],
        alt_base: str,
        reply_pkg: Dict[str, Any],
    ) -> Dict[str, str]:
        if count_graphemes(post_caption) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Kapsyen melebihi 300 grapheme ({count_graphemes(post_caption)}).")
        if not image_items:
            raise RuntimeError("Tiada gambar bersih untuk diterbitkan ke Bluesky.")

        self.authenticate()
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        embedded_images: List[Dict[str, Any]] = []
        for idx, item in enumerate(image_items[:4], 1):
            blob = self.upload_image_blob(item["path"])
            embedded_images.append(
                {
                    "alt": f"{alt_base[:140]} — Foto {idx} oleh {item['photographer']} (Unsplash)",
                    "image": blob,
                    "aspectRatio": {"width": item["width"], "height": item["height"]},
                }
            )

        post_record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": post_caption,
            "langs": ["ms"],
            "createdAt": now_z,
            "embed": {
                "$type": "app.bsky.embed.images",
                "images": embedded_images,
            },
        }
        facets = build_bluesky_facets(post_caption)
        if facets:
            post_record["facets"] = facets

        res_main = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {self.access_jwt}"},
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": post_record,
            },
            timeout=30,
        )
        main_data = res_main.json()
        if res_main.status_code != 200 or "uri" not in main_data:
            raise RuntimeError(f"Gagal terbit galeri Bluesky: {json.dumps(main_data)}")

        root_ref = {"uri": str(main_data["uri"]), "cid": str(main_data["cid"])}
        time.sleep(2.0)

        reply_text = str(reply_pkg["reply_text"]).strip()
        if count_graphemes(reply_text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Balasan melebihi 300 grapheme ({count_graphemes(reply_text)}).")

        reply_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        reply_record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": reply_text,
            "langs": ["ms"],
            "createdAt": reply_z,
            "reply": {"root": root_ref, "parent": root_ref},
        }
        r_facets = build_bluesky_facets(reply_text)
        if r_facets:
            reply_record["facets"] = r_facets

        if reply_pkg["reply_mode"] == "SHOPEE_PROMO_30" and str(reply_pkg["shopee_url"]).startswith("http"):
            reply_record["embed"] = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": str(reply_pkg["shopee_url"]).strip(),
                    "title": f"{reply_pkg['shopee_product_name']} ({reply_pkg['shopee_game_hint']})",
                    "description": "Set Plug & Play PlayStation 2 siap game pilihan untuk PS2 Fat & Slim.",
                },
            }

        res_rep = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {self.access_jwt}"},
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": reply_record,
            },
            timeout=30,
        )
        rep_data = res_rep.json()
        if res_rep.status_code != 200 or "uri" not in rep_data:
            raise RuntimeError(f"Pos utama berjaya ({root_ref['uri']}) tetapi gagal Reply #1: {json.dumps(rep_data)}")

        return {
            "post_uri": root_ref["uri"],
            "post_cid": root_ref["cid"],
            "reply_uri": str(rep_data["uri"]),
            "reply_cid": str(rep_data["cid"]),
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`B19`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="B19: Bluesky Unsplash Gallery Persona Auto-Poster")
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa terbit ke Bluesky.")
    parser.add_argument("--force", action="store_true", help="Keserasian bendera workflow.")
    parser.add_argument("--query", type=str, default="", help="Kata kunci carian Unsplash khusus.")
    parser.add_argument("--photos", type=int, default=0, choices=[0, 2, 3, 4], help="Bilangan gambar (0=dinamik 2-4).")
    parser.add_argument("--promo-mode", type=str, default="auto", choices=["auto", "organic", "shopee"], help="Mod komen pertama.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    cal_ctx = get_dynamic_myt_context()

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = bsky_unsplash_redis.acquire_lock("b19_bsky_unsplash_post", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses B19 lain sedang aktif. Larian dihentikan.[/yellow]")
            return 0

    try:
        store = BskyUnsplashStore(BSKY_UNSPLASH_DB_PATH)
        recent_posts = store.get_recent_posts(limit=10)
        char_obj = cal_ctx["character"]

        last_mood_id = str(recent_posts[0].get("mood_id", "")) if recent_posts else ""
        avail_moods = [m for m in UNSPLASH_4_MOOD_PRESETS if m["mood_id"] != last_mood_id] or UNSPLASH_4_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY UNSPLASH GALLERY (B19)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['timestamp_display']}\n"
                f"Watak: {char_obj['label']} | Mood AI: {chosen_mood['label']}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Tarik 2-4 Gambar Terbaik dari Unsplash (X18)
        desired_photos_arg = None if args.photos == 0 else args.photos
        with console.status("[bold cyan]1. Menarik 2-4 gambar kurasi Unsplash (X18)...[/bold cyan]"):
            pex_pkg = fetch_and_prepare_unsplash_photos(
                work_dir=WORK_DIR,
                desired_count=desired_photos_arg,
                custom_query=args.query,
                use_ai_keywords=True,
            )
        if len(pex_pkg["photos"]) < MIN_CLEAN_PHOTOS_TARGET:
            raise RuntimeError(f"Hanya {len(pex_pkg['photos'])} gambar Unsplash sah ditemui.")

        # 2. OCR Struktur 1-Gambar/Panggilan @ 384px (max_tokens=1000) + Penapis Wajah Pintar
        console.print(
            "[bold cyan]2. Analisis struktur gambar 1-per-panggilan @ 384px (max_tokens=1000) + Penapis Wajah...[/bold cyan]"
        )
        ocr_pkg = analyze_photos_with_smart_face_replacement(
            pex_pkg=pex_pkg,
            work_dir=WORK_DIR,
            dry_run_redis=bool(args.dry_run),
        )
        clean_photos = ocr_pkg["clean_photos"]
        if not clean_photos:
            raise RuntimeError("Tiada gambar bersih tanpa wajah manusia selepas penapisan.")

        # 3. Penjanaan Kapsyen Galeri Bluesky (THINKING 2500 Token + <= 285 Grapheme)
        try:
            with console.status("[bold cyan]3. Menjana kapsyen galeri Bluesky (THINKING 2500 token, <= 285 grapheme)...[/bold cyan]"):
                story_bm, post_caption, story_hash, vec_shard = generate_bsky_unsplash_caption_stateless(
                    mood=chosen_mood,
                    story_brief=ocr_pkg["story_brief"],
                    topic_category=pex_pkg["category"],
                    unsplash_query=pex_pkg["query"],
                    photos=clean_photos,
                    cal_ctx=cal_ctx,
                    recent_posts=recent_posts,
                )
        finally:
            llm_engine.unload()

        # 4. Bina Balasan #1 (70% Interaksi / 30% Shopee Bersasar)
        is_gaming_eligible = bool(pex_pkg["is_gaming_promo_eligible"] or ocr_pkg["visual_has_gaming_elements"])
        force_mode = None if args.promo_mode == "auto" else args.promo_mode
        reply_pkg = store.decide_and_build_reply(
            is_gaming_eligible=is_gaming_eligible,
            topic_hint=f"{pex_pkg['category']} {pex_pkg['query']} {ocr_pkg['story_brief']}",
            recent_posts=recent_posts,
            force_promo_mode=force_mode,
        )

        g_post = count_graphemes(post_caption)
        g_rep = count_graphemes(reply_pkg["reply_text"])
        photographers_str = ", ".join(dict.fromkeys(str(p["photographer_name"]) for p in clean_photos))

        tbl = Table(title="Ringkasan Produksi Galeri Unsplash Bluesky (B19)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Unsplash", f"{pex_pkg['category']} ('{pex_pkg['query']}') | {len(clean_photos)} gambar")
        tbl.add_row("Jurugambar", photographers_str)
        tbl.add_row("OCR & Penapis Wajah", f"{ocr_pkg['total_vlm_calls']} panggilan VLM | Ditolak: {len(ocr_pkg['rejected_face_ids'])}")
        tbl.add_row("Mood Penalaan AI", f"{chosen_mood['label']} (temp={chosen_mood['temperature']}, THINKING)")
        tbl.add_row("Strategi Reply #1", f"{reply_pkg['reply_mode']} ({reply_pkg['shopee_product_code']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]1/2 POST GALERI UTAMA BLUESKY ({g_post}/300 grapheme):[/bold yellow]\n"
                f"[white]{post_caption}[/white]\n\n"
                f"[bold green]2/2 BALASAN PERTAMA ({reply_pkg['reply_mode']} | {g_rep}/300 grapheme):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Galeri Unsplash Bluesky B19",
                border_style="green",
            )
        )

        # 5. Terbitkan Galeri ke Bluesky AT Protocol
        bsky_res = {"post_uri": "DRY_RUN", "post_cid": "DRY_RUN", "reply_uri": "DRY_RUN", "reply_cid": "DRY_RUN"}
        if not args.dry_run:
            upload_items = _prepare_bsky_jpeg_items(clean_photos, work_dir=WORK_DIR)
            with console.status("[bold cyan]4. Menerbitkan galeri gambar ke Bluesky (@ps2retro.bsky.social)...[/bold cyan]"):
                pub = BlueskyUnsplashPublisher(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
                bsky_res = pub.publish_gallery_with_reply(
                    post_caption=post_caption,
                    image_items=upload_items,
                    alt_base=f"Galeri {pex_pkg['query']}",
                    reply_pkg=reply_pkg,
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT GALERI KE BLUESKY![/bold green]\n"
                f"• Post URI  : [white]{bsky_res['post_uri']}[/white]\n"
                f"• Reply URI : [white]{bsky_res['reply_uri']}[/white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Bluesky.[/yellow]")

        post_uid = f"b19_{cal_ctx['now_epoch']}_{story_hash[:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "mood_id": chosen_mood["mood_id"],
            "character_id": char_obj["char_id"],
            "topic_category": pex_pkg["category"],
            "unsplash_query": pex_pkg["query"],
            "photo_count": len(clean_photos),
            "photographers": photographers_str,
            "story_bm": story_bm,
            "post_caption": post_caption,
            "post_graphemes": g_post,
            "story_hash": story_hash,
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_variant_idx": reply_pkg["reply_variant_idx"],
            "reply_text": reply_pkg["reply_text"],
            "bsky_post_uri": bsky_res["post_uri"],
            "bsky_post_cid": bsky_res["post_cid"],
            "bsky_reply_uri": bsky_res["reply_uri"],
            "bsky_reply_cid": bsky_res["reply_cid"],
            "vector_shard": vec_shard,
        }

        if not args.dry_run:
            store.save_record(rec=final_record, photos=clean_photos)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif B19 (ps2_bsky_unsplash_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
        return 0
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        _clean_wal(BSKY_UNSPLASH_DB_PATH)
        if lock_token:
            bsky_unsplash_redis.release_lock("b19_bsky_unsplash_post", lock_token)


if __name__ == "__main__":
    sys.exit(main())
