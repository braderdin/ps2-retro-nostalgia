#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - BLUESKY REDDIT RETRO + VISION OCR POSTER (B13)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B13_bsky_reddit_story_poster.py
#
# FUNGSI UTAMA:
# 1. 100% Gambar Asli Reddit + Vision OCR (384px, 1 Gambar = 1 Panggilan VLM):
#    - Boleh menggunakan gambar & sumber Reddit yang sama daripada X13 (melalui
#      `temp/x13_last_reddit_post.json`), atau menarik pos bergambar asli
#      daripada subreddit retro jika sumber X13 sudah pernah disiarkan di B13.
#    - Tiada pos teks tanpa gambar — sentiasa ada gambar & OCR sebagai rujukan.
# 2. Ayat Lengkap & Semula Jadi (250 - 290 Grapheme) + Emoji Templat Kod:
#    - Model 4B menjana 2 ayat lengkap Bahasa Melayu Malaysia tanpa emoji
#      (stateless 1-task 1-call dengan llm.reset(), maksimum 5 percubaan).
#    - Kod Python menambah emoji pembuka & penutup daripada templat kod secara
#      deterministik dan memastikan tiada ayat terpotong di tengah jalan.
# 3. Pengasingan Pangkalan Data SQLite3 (< 30 MB Auto-Split):
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_bsky_reddit_posts_history.db`.
#    - Semua fail `.db` lain dibuka secara READ-ONLY (`?mode=ro`) sahaja.
# 4. Balasan Pertama (Reply #1):
#    - 70% komen promosi produk Shopee berkaitan + External Link Card.
#    - 30% komen interaksi pembaca Bahasa Melayu Malaysia tanpa sebarang pautan.
# ==============================================================================

import argparse
import hashlib
import html
import importlib
import inspect
import json
import os
import random
import re
import sqlite3
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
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
# LALUAN PROJEK & IMPORT MODUL TERAS (X01 - X07)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
for p in (CURRENT_DIR, ENGINE_01_DIR, PROJECT_ROOT):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _bootstrap_local_env_if_needed() -> None:
    """Memuatkan .env.local hanya apabila berjalan secara lokal (bukan GitHub Actions)."""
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

cfg: Any = importlib.import_module("X01_config")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
os.environ.setdefault("PS2N_VISION_MAX_DIM", "384")
os.environ.setdefault("PS2N_VISION_REPEAT_PENALTY", "1.05")
os.environ.setdefault("PS2N_VISION_MAX_TOKENS", "512")
_vision_mod: Any = importlib.import_module("X07_vision_ocr_analyzer")

PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
vision_analyzer: Any = getattr(_vision_mod, "vision_analyzer")

# Ruang nama Redis & Vector terasing khusus untuk B13 (Bluesky Reddit)
bsky_reddit_redis = PS2RedisShardedManager(namespace="ps2n_bsky_reddit")
bsky_reddit_vector = PS2VectorShardedManager(namespace="ps2n_bsky_reddit")


# ==============================================================================
# [BAHAGIAN TUNING MANUAL B13 - 250-290 GRAPHEME, 100% GAMBAR & EMOJI TEMPLAT]
# ==============================================================================
POST_MIN_GRAPHEMES: int = int(os.getenv("PS2N_B13_MIN_GRAPHEMES", "215"))
POST_MAX_GRAPHEMES: int = int(os.getenv("PS2N_B13_MAX_GRAPHEMES", "290"))
STORY_MAX_TOKENS: int = int(os.getenv("PS2N_B13_MAX_TOKENS", "260"))
OCR_MAX_DIM: int = int(os.getenv("PS2N_B13_OCR_MAX_DIM", "384"))
OCR_MAX_IMAGES: int = int(os.getenv("PS2N_B13_OCR_MAX_IMAGES", "4"))
BSKY_MAX_BLOB_BYTES: int = 920 * 1024  # Selamat bawah had 976.56 KB Bluesky

# Nisbah Balasan Pertama: 70% Link Produk (jika berkaitan) / 30% Interaksi Tanpa Link
PROMO_REPLY_RATIO: float = 0.70

# Tempoh Sekatan Ulangan B13 Sendiri (60 Hari)
EXACT_MATCH_THRESHOLD: float = 0.95
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_MATCH_THRESHOLD: float = 0.85
SIMILAR_COOLDOWN_DAYS: int = 5
IMAGE_SHA256_COOLDOWN_DAYS: int = 60
REDDIT_POST_COOLDOWN_DAYS: int = 60

# Had Saiz Fail SQLite3 untuk GitHub (< 30 MB per fail; mula split pada 26 MB)
SQLITE_MAX_SAFE_BYTES: int = int(os.getenv("PS2N_SQLITE_MAX_BYTES", str(26 * 1024 * 1024)))
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

# Laluan Data & Temp
DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_MEDIA_DIR: Path = TEMP_DIR / "b13_bsky_reddit_media"

# Fail .db READ/WRITE EKSKLUSIF untuk B13 sahaja
BSKY_REDDIT_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_bsky_reddit_posts_history.db"

# Fail .db READ-ONLY (?mode=ro) — DILARANG KERAS TULIS/UBAH
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
GAMES_DB_PATH: Path = DATA_DIR / "ps2_games_catalog.db"

X13_LAST_OUTPUT_JSON: Path = TEMP_DIR / "x13_last_reddit_post.json"
B13_LAST_OUTPUT_JSON: Path = TEMP_DIR / "b13_last_reddit_post.json"
# ==============================================================================

MYT = timezone(timedelta(hours=8))
BSKY_PDS_HOST = "https://bsky.social"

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
    "User-Agent": "linux:ps2-retro-nostalgia-bsky-curator:v1.1.0 (by /u/ps2retronostalgia)",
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

# Emoji Templat Deterministik dalam Kod (Bukan dijana oleh AI)
BSKY_POST_EMOJI_WRAPPERS: List[Tuple[str, str]] = [
    ("🎮 ", "🕹️"),
    ("🕹️ ", "✨"),
    ("💾 ", "🎮"),
    ("📺 ", "🔥"),
    ("✨ ", "🕹️"),
    ("👾 ", "🎮"),
    ("📀 ", "✨"),
    ("🔥 ", "🎯"),
    ("🎯 ", "🎮"),
    ("💎 ", "🕹️"),
]

THREE_PERSONA_CYCLES: List[Dict[str, str]] = [
    {
        "persona_id": "P_KAKI_LEPAK",
        "title": "Abang Kedai Game (Santai & Mengimbau)",
        "style_note": "Bercerita macam member lama kat kedai game era 2000-an. Santai, ramah, dan semula jadi.",
    },
    {
        "persona_id": "P_DOKTOR_KONSOL",
        "title": "Pakar Perkakasan & Modding PS2",
        "style_note": "Gaya abang 35 tahun yang mahir selok-belok PS2 Fat/Slim, OPL, Matrix, dan konsol retro.",
    },
    {
        "persona_id": "P_KURATOR_RETRO",
        "title": "Kurator Koleksi & Sejarah Klasik",
        "style_note": "Menghargai nilai sentimental kover game asal, ketahanan konsol klasik, dan setup retro.",
    },
]

# 4 Mood Penalaan Stabil (0.30 - 0.52)
BSKY_REDDIT_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Perkakasan Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": "Fokus pada fakta sebenar yang kelihatan dalam gambar, teks OCR, dan tajuk sumber tanpa menambah rekaan.",
    },
    {
        "mood_id": "M2_ULASAN_KOLEKTOR",
        "label": "Mood 2 :: Ulasan Kolektor Retro Seimbang",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": "Ulas butiran menarik dalam gambar konsol, kover game, atau handheld retro dengan nada kolektor Malaysia.",
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang & Soalan Komuniti Retro",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": "Angkat topik komuniti retro daripada gambar tersebut dengan gaya borak santai Malaysia dan akhiri dengan soalan ringkas.",
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Nostalgia Era 2000-an Ekspresif",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": "Kaitkan visual gambar tersebut dengan memori sebenar pemain konsol klasik di Malaysia secara padat dan lengkap.",
    },
]

# 50 Variasi Balasan Promosi Shopee (<= 285 grapheme, untuk 70% komen berkaitan produk)
BSKY_REDDIT_PROMO_REPLIES_50: List[str] = [
    "🎮 Rindu nak layan semula koleksi klasik PS2 kat rumah tanpa risau CD calar? Pilih sendiri senarai game kegemaran korang di Shopee:\n👉 {url}",
    "🕹️ Ramai geng 30-an dah hidupkan balik konsol PS2 lama guna pendrive & hardisk OPL! Semak pakej yang sesuai kat sini:\n👉 {url}",
    "💾 Konsol PS2 kat rumah lens dah lemah tak baca disk? Jangan simpan dalam stor dulu, tengok set Plug & Play di Shopee:\n👉 {url}",
    "🔥 Nak susun sendiri tajuk game legend PS2 siap masuk storan USB? Boleh terus klik pautan rasmi kedai kami di bawah:\n👉 {url}",
    "⚡ Senang kerja sekarang, cucuk terus kat port USB PS2 dan main! Tengok pilihan kapasiti 32GB hingga 500GB kat sini:\n👉 {url}",
    "🎯 Khas untuk peminat retro PS2 di Malaysia! Semak sama ada PS2 korang jenis Matrix atau standard & pilih set ngam di sini:\n👉 {url}",
    "📀 Dah penat tiup disk PS2 tapi masih sangkut kat skrin loading? Beralih ke sistem OPL USB lebih pantas kat pautan ini:\n👉 {url}",
    "✨ Cara paling selamat main ratusan game PS2 tanpa buka skru dalaman konsol. Klik pautan Shopee kami di bawah:\n👉 {url}",
    "🚀 Nak marathon game klasik PS2 hujung minggu ni dengan member atau anak-anak? Usha pakej siap game kat sini:\n👉 {url}",
    "🛡️ Pastikan pilih versi tepat untuk model PS2 Fat atau PS2 Slim di rumah. Baca panduan & semak stok di Shopee:\n👉 {url}",
    "🎲 Dari game aksi, lumba kereta sampai bola sepak legend era 2000-an, semua boleh request tajuk sendiri kat sini:\n👉 {url}",
    "💡 Tip ringkas dari min: guna storan USB siap sistem OPL supaya laser PS2 tak terbeban. Semak set tersedia di bawah:\n👉 {url}",
    "🔧 Tak kira konsol PS2 Matrix mahupun Non-Matrix, ada jalan mudah terus main dari USB. Klik pautan ini untuk semak:\n👉 {url}",
    "📲 Lepas buat pesanan boleh terus hantar senarai game pilihan korang di chat Shopee! Lihat butiran penuh kat sini:\n👉 {url}",
    "🌟 Hidupkan semula bunyi skrin boot ikonik PS2 kat TV ruang tamu sekarang! Tengok kelengkapan siap sedia di Shopee:\n👉 {url}",
    "🏁 Jangan biarkan konsol legenda PS2 tersadai berhabuk! Klik pautan di bawah untuk tengok pakej plug and play:\n👉 {url}",
    "📺 Kalau ada TV lama atau monitor kat rumah, sambung PS2 guna set siap game ni memang puas hati. Semak di sini:\n👉 {url}",
    "🧩 Susah nak cari CD game lama yang elok sekarang? Simpan je dalam pendrive atau hardisk siap susun. Klik sini:\n👉 {url}",
    "👾 Nak bagi anak-anak rasa pengalaman game zaman kita membesar dulu? Set PS2 plug and play ni memang senang guna:\n👉 {url}",
    "🏆 Korang team bola sepak klasik, game lumba kereta, atau RPG? Semua tajuk popular PS2 boleh pilih kat pautan ni:\n👉 {url}",
    "💎 Khazanah game era PlayStation 2 memang rugi kalau tak disimpan kemas! Tempah storan siap game di Shopee kami:\n👉 {url}",
    "📦 Penghantaran pantas dari Malaysia & dibungkus kemas! Klik pautan di bawah untuk tengok pakej PS2 pilihan:\n👉 {url}",
    "🎁 Nak buat kejutan untuk suami, abang, atau member kaki game retro? Hadiahkan set PS2 siap game kat pautan ini:\n👉 {url}",
    "🕹️ Tak perlu setting rumit—terima barang terus cucuk kat port USB PS2 dan main! Semak pilihan kapasiti di bawah:\n👉 {url}",
    "🔥 Mood nostalgia retro dah datang balik kan? Jom hidupkan semula konsol PS2 kesayangan korang kat sini:\n👉 {url}",
    "💾 Lengkapkan setup PS2 korang dengan Mod Card FMCB / OpenTuna siap Code Breaker & storan game yang diuji stabil:\n👉 {url}",
    "⚡ Jimat masa & jimat kos! Satu pendrive atau hardisk dah cukup muatkan puluhan hingga ratusan tajuk popular PS2:\n👉 {url}",
    "🎮 Dulu kena sewa kat kedai game sejam dua je, sekarang boleh layan game PS2 puas-puas kat rumah! Klik di bawah:\n👉 {url}",
    "🛡️ Setiap unit storan & mod card diuji satu per satu sebelum pos supaya korang tinggal cucuk dan terus main:\n👉 {url}",
    "🚀 Dari PS2 Fat tebal sampai ke PS2 Slim nipis, semuanya boleh main game melalui USB dengan set yang tepat:\n👉 {url}",
    "🎯 Nak kumpul balik semua siri game ikonik PlayStation 2 dalam satu tempat? Pilih kapasiti ikut bajet kat Shopee:\n👉 {url}",
    "📺 Hidupkan suasana kedai game zaman 2000-an terus di ruang tamu! Klik pautan Shopee kami untuk lihat pakej:\n👉 {url}",
    "✨ Menu OPL tersusun kemas, loading pantas, dan tak perlu risau cakera calar lagi! Tempah set PS2 korang di sini:\n👉 {url}",
    "🕹️ Jangan simpan konsol PS2 lama dalam kotak lama-lama! Keluarkan balik dan layan game kegemaran guna set ini:\n👉 {url}",
    "💡 Tak pasti konsol PS2 korang jenis Matrix atau standard? Klik pautan di bawah untuk baca panduan ringkas:\n👉 {url}",
    "🔥 Antara set paling laris dicari geng retro Malaysia! Klik link Shopee di bawah untuk pilihan 32GB hingga 500GB:\n👉 {url}",
    "🎲 Boleh campur game aksi, fighting, RPG, lumba kereta & sukan dalam satu pendrive atau hardisk! Usha di sini:\n👉 {url}",
    "📲 Ada senarai game idaman zaman sekolah dulu? Klik pautan Shopee di bawah dan terus request tajuk pilihan:\n👉 {url}",
    "🏆 Pilihan ramai peminat konsol klasik di seluruh Malaysia! Tekan link di bawah untuk semak stok terkini kami:\n👉 {url}",
    "👾 Nostalgia zaman lepak dengan kawan-kawan kini kembali di hujung jari! Dapatkan set game PS2 siap pasang di sini:\n👉 {url}",
    "💾 Dah ada pendrive sendiri tapi perlukan Mod Card FMCB / OpenTuna siap Code Breaker? Klik pautan ini geng:\n👉 {url}",
    "⚡ Plug, Play & terus mengimbau memori zaman 2000-an! Tengok tawaran terkini kelengkapan PS2 di Shopee:\n👉 {url}",
    "🎮 Satu pendrive penuh dengan kenangan zaman sekolah! Klik link Shopee di bawah untuk pilih kapasiti sesuai:\n👉 {url}",
    "🔧 Penyelesaian paling praktikal bila optik laser PS2 dah uzur—terus main melalui port USB tanpa buka skru:\n👉 {url}",
    "🌟 Kualiti storan gred terbaik supaya permainan berjalan lancar tanpa sangkut di tengah misi! Semak di sini:\n👉 {url}",
    "🏁 Jom sambung semula misi yang belum sempat habis zaman dulu! Klik pautan Shopee di bawah untuk tengok set:\n👉 {url}",
    "📺 Pasang balik DualShock 2 dan rasai semula kepuasan bermain game klasik PS2 di TV rumah! Klik link ini:\n👉 {url}",
    "🛒 Tekan pautan rasmi kedai Shopee kami di bawah untuk melihat semua pakej game & aksesori PlayStation 2:\n👉 {url}",
    "🎉 Hujung minggu ni confirm meriah ruang tamu bila PS2 lama kembali bernyawa! Usha set lengkapnya di bawah:\n👉 {url}",
    "👏 Terima kasih sokong komuniti PS2 Retro Nostalgia! Yang nak tambah koleksi game PS2 boleh terus klik sini:\n👉 {url}",
]

# 50 Variasi Balasan Interaksi Pembaca Tanpa Sebarang Link (30% komen komuniti)
BSKY_REDDIT_INTERACTION_REPLIES_50: List[str] = [
    "🎮 Kalau korang diberi peluang buka balik satu game klasik zaman 2000-an malam ni, tajuk mana yang paling cepat buat korang lupa masa?",
    "🕹️ Korang lagi selesa layan game retro kat konsol asal dengan TV CRT, atau pakai handheld moden macam Anbernic dan Miyoo Mini masa santai?",
    "💾 Siapa kat sini masih simpan Memory Card 8MB atau kad memori lama dengan save data zaman sekolah dulu? Game apa paling sayang nak padam?",
    "🔥 Antara game aksi, RPG, lumba kereta dengan bola sepak klasik, genre mana yang paling banyak habiskan masa cuti sekolah korang dulu?",
    "📺 Cuba kongsi sikit setup retro idaman korang kat rumah sekarang—korang team skrin 4:3 klasik atau monitor moden?",
    "🎯 Apa game pertama yang korang main masa mula-mula sentuh konsol PlayStation dulu? Min masih ingat lagi rasa teruja masa mula-mula pasang!",
    "👾 Kalau ada satu siri game retro yang korang harap dapat remaster penuh tanpa ubah jalan cerita asal, korang pilih game apa?",
    "🏆 Korang jenis pemain yang wajib habiskan 100% misi sampingan dan rahsia, atau jenis terus kejar jalan cerita utama sampai tamat?",
    "🎲 Masa zaman lepak kedai game dulu, game multiplayer apa yang selalu buat satu kedai riuh rendah berebut kontroler?",
    "✨ Bunyi skrin boot konsol mana paling meremang bulu roma bila dengar balik sekarang—PS1, PS2, atau konsol handheld klasik?",
    "🔧 Korang lebih suka simpan koleksi fizikal atas rak atau susun semua ROM dan ISO kemas dalam satu storan digital?",
    "🌟 Game retro mana yang masa kecil dulu rasa susah gila nak lepas boss dia, tapi bila main balik dah dewasa rasa senang je?",
    "🕹️ Antara kontroler DualShock klasik dengan butang handheld retro sekarang, mana satu yang paling sedap kat tangan untuk sesi marathon?",
    "💿 Pernah tak korang alami detik cemas skrin merah 'Please insert a PlayStation or PlayStation 2 format disc' masa tengah semangat nak main?",
    "🎮 Kalau boleh ajak member lama lepak main game 2-player hujung minggu ni, game klasik apa yang wajib korang pasang dulu?",
    "📀 Korang lebih suka main game retro ikut urutan siri dari nombor satu, atau terus lompat ke edisi yang paling popular?",
    "🔥 Watak utama atau watak jahat dalam game era 2000-an mana yang paling melekat dalam ingatan korang sampai hari ni?",
    "📺 Korang ada simpan lagi tak konsol lama zaman membesar dulu kat rumah mak ayah, atau tengah plan nak kumpul balik satu per satu?",
    "🎯 Dalam banyak-banyak runut bunyi (OST) game klasik, lagu latar game mana yang selalu terngiang-ngiang dalam kepala?",
    "👾 Korang jenis main sambil guna buku kod cheat / Code Breaker dulu, atau jenis main jujur tanpa cheat sampai habis?",
    "🏆 Kalau kena pilih 3 tajuk game klasik wajib ada dalam setiap konsol atau handheld retro, apa senarai Top 3 korang?",
    "🎲 Pernah tak korang sanggup berjaga sampai subuh semata-mata nak habiskan satu misi atau unlock watak rahsia?",
    "✨ Apa aksesori konsol era 2000-an yang paling korang idamkan masa sekolah dulu tapi baru dapat merasa bila dah bekerja?",
    "🕹️ Korang lagi layan main handheld retro masa dalam perjalanan, atau lagi syok duduk depan skrin besar kat ruang tamu?",
    "💾 Berapa banyak save file yang korang biasa simpan untuk satu game RPG panjang—satu slot je atau penuh satu kad memori?",
    "🎮 Game lumba kereta klasik mana yang paling best bagi korang dari segi kawalan kereta dan lagu latar?",
    "🔧 Korang jenis suka godek tetapan grafik, shader CRT, dan firmware kat handheld retro, atau terus pasang dan main je?",
    "🌟 Bila dah meningkat dewasa ni, berapa jam je sempat curi masa dalam seminggu untuk melayan hobi game retro?",
    "📀 Game klasik apa yang jalan cerita dia buat korang termenung lama lepas kredit penamat naik kat skrin?",
    "🔥 Korang lebih minat konsol retro saiz poket yang senang bawa ke mana-mana, atau konsol meja klasik dengan kabel penuh?",
    "🎯 Siapa kat sini pernah tukar-tukar CD game dengan kawan sekolah dalam beg sekolah dulu? Game apa paling selalu bertukar tangan?",
    "👾 Antara game fighting klasik zaman 2000-an, jurus atau watak mana yang jadi kegemaran tetap korang bila lawan kawan?",
    "📺 Pernah tak korang cuba perkenalkan game klasik zaman kita kat anak-anak atau adik-adik? Game apa yang mereka paling suka?",
    "🏆 Kalau korang buka kedai game retro kecil-kecilan, 5 tajuk game apa yang wajib ada kat setiap TV?",
    "🎲 Apa tabiat pelik korang masa main game dulu—contohnya pusing badan sekali masa ambil selekoh tajam?",
    "✨ Dalam banyak-banyak konsol retro yang pernah keluar, reka bentuk fizikal konsol mana yang paling cantik pada mata korang?",
    "🕹️ Korang lebih suka paparan piksel tajam (sharp pixels) atau penapis skrin CRT lembut bila main game PS1 dan 16-bit?",
    "💾 Pernah tak save data berpuluh jam tiba-tiba 'corrupted' masa tengah loading? Game apa yang jadi mangsa masa tu?",
    "🎮 Game sukan klasik era PS1 atau PS2 mana yang paling ikonik dan masih seronok dimainkan sampai sekarang?",
    "🔧 Korang ada projek baiki atau kemas kini konsol lama bulan ni? Kongsi sikit apa yang tengah korang usahakan!",
    "🌟 Kalau diberi bajet untuk tambah satu lagi gajet atau konsol retro dalam koleksi tahun ni, korang tengah intai model apa?",
    "📀 Watak pembantu (sidekick) dalam game retro mana yang paling banyak tolong atau paling kelakar bagi korang?",
    "🔥 Korang lebih suka main game retro dalam gelap dengan lampu malap, atau ruang tamu terang benderang macam zaman dulu?",
    "🎯 Stage atau misi dalam game klasik mana yang paling buat korang berpeluh tangan sampai sekarang?",
    "👾 Korang masih ingat lagi tak kombinasi butang rahsia atau cheat code ikonik tanpa perlu tengok nota?",
    "📺 Antara sambungan kabel AV biasa dengan penukar HDMI pada TV moden, korang rasa mana yang lebih berbaloi untuk PS2?",
    "🏆 Apa momen paling manis masa bermain game bersama adik-beradik atau sepupu masa cuti sekolah dulu?",
    "🎲 Kalau boleh simpan satu sahaja konsol retro untuk dimainkan sepanjang hayat, korang pilih konsol apa?",
    "✨ Hujung minggu ni korang tengah layan game klasik apa kat rumah? Jom kongsi kat ruangan komen!",
    "👏 Terima kasih memeriahkan komuniti retro kita di Bluesky! Dari negeri mana korang tengah layan game klasik hari ni?",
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
    (r"\bkepribadian\b", "perwatakan"),
    (r"\bkerusakan\b", "kerosakan"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\bkesian\b", "teruja"),
]


# ==============================================================================
# 1. PEMBANTU GRAPHEME UNICODE & KREDENSIAL BLUESKY
# ==============================================================================
def count_graphemes(text: str) -> int:
    """Mengira bilangan grapheme Unicode sebenar untuk had 250-290 grapheme Bluesky."""
    if not text:
        return 0
    norm = unicodedata.normalize("NFC", text)
    clusters = 0
    idx = 0
    n = len(norm)
    while idx < n:
        ch = norm[idx]
        cp = ord(ch)
        clusters += 1
        idx += 1
        while idx < n:
            nxt = norm[idx]
            ncp = ord(nxt)
            cat = unicodedata.category(nxt)
            if cat in ("Mn", "Me", "Mc") or ncp in (0xFE0E, 0xFE0F, 0x200D) or (0x1F3FB <= ncp <= 0x1F3FF):
                idx += 1
                if ncp == 0x200D and idx < n:
                    idx += 1
                continue
            if 0x1F1E6 <= cp <= 0x1F1FF and 0x1F1E6 <= ncp <= 0x1F1FF:
                idx += 1
                cp = 0
                continue
            break
    return clusters


def load_bluesky_credentials() -> Tuple[str, str, str]:
    """
    Membaca PS2N_BLUESKY_HANDLE & PS2N_BLUESKY_APP_PASSWORD:
    - GitHub Actions: baca eksklusif daripada Secrets (os.environ).
    - Local WSL: baca daripada /home/braderdin/ps2-retro-nostalgia/.env.local.
    """
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    if is_ci:
        handle = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
        app_pw = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()
        source_label = "GITHUB_SECRETS"
    else:
        _bootstrap_local_env_if_needed()
        handle = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
        app_pw = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()
        source_label = f"LOCAL_ENV ({ENV_LOCAL_PATH})"

    return handle, app_pw, source_label


def get_myt_calendar_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    day_name = days_bm[now.weekday()]
    month_name = months_bm[now.month - 1]
    day_of_year = now.timetuple().tm_yday
    persona_cycle = THREE_PERSONA_CYCLES[(day_of_year // 2) % len(THREE_PERSONA_CYCLES)]
    full_ts = f"{day_name}, {now.day:02d} {month_name} {now.year} | {now.strftime('%I:%M %p')} MYT"
    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": day_name,
        "month_name": month_name,
        "year": now.year,
        "full_timestamp": full_ts,
        "persona_cycle": persona_cycle,
    }


def _open_readonly_sqlite(db_path: Path) -> Optional[sqlite3.Connection]:
    """Membuka fail .db luaran secara READ-ONLY (?mode=ro) supaya sifar pengubahsuaian & sifar konflik Git."""
    if not db_path.exists():
        return None
    uri = f"file:{db_path.resolve()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


# ==============================================================================
# 2. KOORDINATOR PANGKALAN DATA EKSKLUSIF B13 (< 30MB) & SEMAKAN READ-ONLY
# ==============================================================================
class BlueskyRedditCoordinator:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        self._init_db(BSKY_REDDIT_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bsky_reddit_post_history (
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
                    persona_cycle_id TEXT DEFAULT '',
                    mood_id TEXT NOT NULL,
                    image_source_type TEXT NOT NULL,
                    image_count INTEGER NOT NULL,
                    image_sha256_list TEXT DEFAULT '[]',
                    ocr_summary TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    grapheme_count INTEGER DEFAULT 0,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT DEFAULT 'INTERACTION_NO_LINK',
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    reply_variant_idx INTEGER DEFAULT 0,
                    reply_text TEXT DEFAULT '',
                    bsky_post_uri TEXT DEFAULT '',
                    bsky_post_cid TEXT DEFAULT '',
                    bsky_reply_uri TEXT DEFAULT '',
                    bsky_reply_cid TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_brph_epoch ON bsky_reddit_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_brph_rid ON bsky_reddit_post_history(reddit_post_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_brph_hash ON bsky_reddit_post_history(story_hash)")
            conn.commit()
        finally:
            conn.close()

    def _list_all_b13_dbs(self) -> List[Path]:
        dbs: List[Path] = []
        if BSKY_REDDIT_HISTORY_DB_PATH.exists():
            dbs.append(BSKY_REDDIT_HISTORY_DB_PATH)
        shards = sorted(DATA_DIR.glob("ps2_bsky_reddit_posts_history_part*.db"), reverse=True)
        dbs.extend(shards)
        return dbs

    def enforce_sqlite_size_guard(self) -> Dict[str, Any]:
        if not BSKY_REDDIT_HISTORY_DB_PATH.exists():
            return {"status": "NEW_DB", "size_mb": 0.0}

        cur_size = BSKY_REDDIT_HISTORY_DB_PATH.stat().st_size
        if cur_size < SQLITE_MAX_SAFE_BYTES:
            return {"status": "OK_UNDER_30MB", "size_mb": round(cur_size / (1024 * 1024), 2)}

        conn = sqlite3.connect(str(BSKY_REDDIT_HISTORY_DB_PATH))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()

        cur_size = BSKY_REDDIT_HISTORY_DB_PATH.stat().st_size
        if cur_size < SQLITE_MAX_SAFE_BYTES:
            return {"status": "VACUUMED_OK", "size_mb": round(cur_size / (1024 * 1024), 2)}

        existing_shards = sorted(DATA_DIR.glob("ps2_bsky_reddit_posts_history_part*.db"))
        next_idx = len(existing_shards) + 1
        shard_path = DATA_DIR / f"ps2_bsky_reddit_posts_history_part{next_idx:03d}.db"
        self._init_db(shard_path)

        src_conn = sqlite3.connect(str(BSKY_REDDIT_HISTORY_DB_PATH))
        dst_conn = sqlite3.connect(str(shard_path))
        try:
            total_rows = int(src_conn.execute("SELECT COUNT(*) FROM bsky_reddit_post_history").fetchone()[0])
            move_count = max(1, total_rows // 2)
            old_rows = src_conn.execute(
                "SELECT * FROM bsky_reddit_post_history ORDER BY posted_epoch ASC LIMIT ?",
                (move_count,),
            ).fetchall()

            if old_rows:
                cols = [d[1] for d in src_conn.execute("PRAGMA table_info(bsky_reddit_post_history)").fetchall()]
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
                        f"INSERT OR IGNORE INTO bsky_reddit_post_history ({col_names_sql}) VALUES ({placeholders})",
                        vals,
                    )
                dst_conn.commit()
                src_conn.executemany("DELETE FROM bsky_reddit_post_history WHERE id = ?", [(i,) for i in ids_to_delete])
                src_conn.commit()
                src_conn.execute("VACUUM")
                src_conn.commit()
        finally:
            src_conn.close()
            dst_conn.close()

        all_shards = sorted(DATA_DIR.glob("ps2_bsky_reddit_posts_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)

        return {"status": "SPLIT_COMPLETED", "created_shard": shard_path.name}

    def is_reddit_post_used_in_b13(
        self,
        reddit_post_id: str,
        reddit_title: str,
        now_epoch: int,
    ) -> Tuple[bool, str]:
        cutoff_epoch = now_epoch - (REDDIT_POST_COOLDOWN_DAYS * 86400)
        norm_title = re.sub(r"\s+", " ", (reddit_title or "").strip().lower())
        title_hash = hashlib.sha256(norm_title.encode("utf-8")).hexdigest() if norm_title else ""

        if reddit_post_id:
            dup_id, _ = bsky_reddit_redis.is_duplicate_fingerprint(f"b13_reddit_id:{reddit_post_id}")
            if dup_id:
                return True, f"ID Reddit '{reddit_post_id}' sudah digunakan B13 (< 60 hari)."
        if title_hash:
            dup_t, _ = bsky_reddit_redis.is_duplicate_fingerprint(f"b13_title_sha256:{title_hash}")
            if dup_t:
                return True, "Tajuk pos Reddit sama sudah digunakan B13 (< 60 hari)."

        for db_p in self._list_all_b13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                row = conn.execute(
                    """
                    SELECT posted_epoch FROM bsky_reddit_post_history
                    WHERE (reddit_post_id = ? OR (title_sha256 != '' AND title_sha256 = ?))
                      AND posted_epoch > ?
                    LIMIT 1
                    """,
                    (str(reddit_post_id), title_hash, cutoff_epoch),
                ).fetchone()
                if row:
                    age_days = round((now_epoch - int(row[0])) / 86400.0, 1)
                    return True, f"Pos/Tajuk Reddit sama pernah disiarkan B13 {age_days} hari lalu."
            finally:
                conn.close()

        return False, "OK"

    def are_images_used_in_b13(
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

            is_dup_r, _ = bsky_reddit_redis.is_duplicate_fingerprint(f"b13_img_sha256:{sha}")
            if is_dup_r:
                return True, hashes, f"Gambar {p.name} (SHA256:{sha[:12]}...) sudah dipost B13 dalam 60 hari."

        if not hashes:
            return False, [], "Tiada hash gambar"

        for db_p in self._list_all_b13_dbs()[:3]:
            conn = sqlite3.connect(str(db_p))
            try:
                rows = conn.execute(
                    """
                    SELECT posted_epoch, image_sha256_list
                    FROM bsky_reddit_post_history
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
                            return True, hashes, f"Gambar sama (SHA256:{sample_h[:12]}...) pernah dipost B13 {age_days} hari lalu."
                    except Exception:
                        continue
            finally:
                conn.close()

        return False, hashes, "Lulus (Gambar unik dalam rekod 60-hari B13)"

    def fetch_readonly_game_fact(self, topic_text: str) -> str:
        low_topic = topic_text.lower()
        for db_p, table_name in ((SKRAPER_DB_PATH, "skraper_catalog"), (GAMES_DB_PATH, "ps2_games")):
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
                        desc = g.get("synopsis") or g.get("trivia") or g.get("description") or ""
                        return f"{g_title} ({yr}, {genre}): {str(desc)[:140]}"
            except Exception:
                pass
            finally:
                ro_conn.close()
        return ""

    def get_recent_b13_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen_hashes: set[str] = set()

        try:
            r_items = bsky_reddit_redis.get_rolling_history(stream="bsky_reddit", limit=limit)
            for obj in r_items:
                if isinstance(obj, dict):
                    h = obj.get("story_hash", "")
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(obj)
        except Exception:
            pass

        if BSKY_REDDIT_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(BSKY_REDDIT_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT post_uid, reddit_post_id, subreddit, reddit_title,
                           posted_at_iso, posted_epoch, persona_ref, persona_cycle_id,
                           mood_id, story_bm, story_hash, reply_mode,
                           shopee_product_code, shopee_url, reply_variant_idx
                    FROM bsky_reddit_post_history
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
        picked_code = bsky_reddit_redis.pick_least_used_item(
            pool_name="b13_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        if picked_code and picked_code in by_code:
            return by_code[picked_code]
        return random.choice(compat_pool)

    def build_reply_comment(
        self,
        subreddit: str,
        topic_text: str,
        recent_posts: List[Dict[str, Any]],
        forced_mode: str = "auto",
    ) -> Dict[str, Any]:
        is_relevant = self.is_topic_relevant_to_products(subreddit, topic_text)
        if forced_mode == "promo":
            use_promo = True
        elif forced_mode == "interaction":
            use_promo = False
        else:
            use_promo = is_relevant and (random.random() < PROMO_REPLY_RATIO)

        product: Optional[Dict[str, Any]] = None
        if use_promo:
            product = self.pick_rotating_shopee_product_readonly(topic_text, recent_posts)
            if product is None:
                use_promo = False

        if use_promo and product is not None:
            used_indices = [
                int(p["reply_variant_idx"])
                for p in recent_posts
                if p.get("reply_mode") == "PROMO_PRODUCT_LINK" and p.get("reply_variant_idx") is not None
            ]
            total_vars = len(BSKY_REDDIT_PROMO_REPLIES_50)
            candidate_ids = [f"b13p_{i:02d}" for i in range(total_vars)]
            exclude_ids = [f"b13p_{i:02d}" for i in used_indices[:25]]
            picked = bsky_reddit_redis.pick_least_used_item(
                pool_name="b13_promo_reply_variants",
                candidate_ids=candidate_ids,
                exclude_ids=exclude_ids,
            )
            if picked and picked.startswith("b13p_"):
                var_idx = int(picked.split("_")[1])
            else:
                avail = [i for i in range(total_vars) if i not in used_indices[:20]] or list(range(total_vars))
                var_idx = random.choice(avail)

            url = str(product["shopee_url"]).strip()
            reply_text = BSKY_REDDIT_PROMO_REPLIES_50[var_idx].format(url=url)
            return {
                "reply_mode": "PROMO_PRODUCT_LINK",
                "reply_text": reply_text,
                "variant_idx": var_idx,
                "product": product,
                "shopee_url": url,
            }

        used_inter = [
            int(p["reply_variant_idx"])
            for p in recent_posts
            if p.get("reply_mode") == "INTERACTION_NO_LINK" and p.get("reply_variant_idx") is not None
        ]
        total_inter = len(BSKY_REDDIT_INTERACTION_REPLIES_50)
        cand_inter = [f"b13i_{i:02d}" for i in range(total_inter)]
        excl_inter = [f"b13i_{i:02d}" for i in used_inter[:25]]
        picked_i = bsky_reddit_redis.pick_least_used_item(
            pool_name="b13_interaction_reply_variants",
            candidate_ids=cand_inter,
            exclude_ids=excl_inter,
        )
        if picked_i and picked_i.startswith("b13i_"):
            inter_idx = int(picked_i.split("_")[1])
        else:
            avail_i = [i for i in range(total_inter) if i not in used_inter[:20]] or list(range(total_inter))
            inter_idx = random.choice(avail_i)

        return {
            "reply_mode": "INTERACTION_NO_LINK",
            "reply_text": BSKY_REDDIT_INTERACTION_REPLIES_50[inter_idx],
            "variant_idx": inter_idx,
            "product": None,
            "shopee_url": "",
        }

    def record_published_bsky_reddit_post(
        self,
        record: Dict[str, Any],
        post_uid: str,
    ) -> None:
        norm_title = re.sub(r"\s+", " ", record["reddit_title"].strip().lower())
        title_sha256 = hashlib.sha256(norm_title.encode("utf-8")).hexdigest()
        img_hashes: List[str] = record.get("image_sha256_list", [])

        conn = sqlite3.connect(str(BSKY_REDDIT_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO bsky_reddit_post_history (
                    post_uid, reddit_post_id, title_sha256, subreddit, reddit_title,
                    reddit_permalink, posted_at_iso, posted_epoch, run_env,
                    persona_ref, persona_cycle_id, mood_id, image_source_type,
                    image_count, image_sha256_list, ocr_summary, story_bm,
                    post_caption, grapheme_count, story_hash, reply_mode,
                    shopee_product_code, shopee_url, reply_variant_idx, reply_text,
                    bsky_post_uri, bsky_post_cid, bsky_reply_uri, bsky_reply_cid, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    record.get("persona_cycle_id", ""),
                    record["mood_id"],
                    record["image_source_type"],
                    record["image_count"],
                    json.dumps(img_hashes),
                    record["ocr_summary"],
                    record["story_bm"],
                    record["post_caption"],
                    record["grapheme_count"],
                    record["story_hash"],
                    record["reply_mode"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    record["reply_variant_idx"],
                    record["reply_text"],
                    record["bsky_post_uri"],
                    record["bsky_post_cid"],
                    record["bsky_reply_uri"],
                    record["bsky_reply_cid"],
                    record["vector_shard"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        self.enforce_sqlite_size_guard()

        try:
            bsky_reddit_vector.upsert_story_vector(
                post_uid=f"b13_{post_uid}",
                game_title=f"bsky_reddit:{record['subreddit']}:{record['reddit_title'][:60]}",
                story_text=record["story_bm"],
                extra_meta={
                    "source": "bsky_reddit",
                    "reddit_post_id": record["reddit_post_id"],
                    "subreddit": record["subreddit"],
                    "mood_id": record["mood_id"],
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                },
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector B13: {exc}[/yellow]")

        try:
            cooldown_60d_sec = EXACT_COOLDOWN_DAYS * 86400
            bsky_reddit_redis.save_published_post(
                post_uid=f"b13_{post_uid}",
                post_meta={
                    "source": "bsky_reddit",
                    "published_at": record["posted_epoch"],
                    "reddit_post_id": record["reddit_post_id"],
                    "subreddit": record["subreddit"],
                    "bsky_post_uri": record["bsky_post_uri"],
                    "bsky_reply_uri": record["bsky_reply_uri"],
                    "reply_mode": record["reply_mode"],
                    "shopee_product_code": record["shopee_product_code"],
                    "image_sha256_list": img_hashes,
                },
                dedup_fingerprint=f"b13_story:{record['story_hash']}",
                dedup_ttl_seconds=cooldown_60d_sec,
            )
            bsky_reddit_redis.mark_dedup_fingerprint(
                f"b13_reddit_id:{record['reddit_post_id']}",
                post_uid=f"b13_{post_uid}",
                ttl_seconds=cooldown_60d_sec,
            )
            bsky_reddit_redis.mark_dedup_fingerprint(
                f"b13_title_sha256:{title_sha256}",
                post_uid=f"b13_{post_uid}",
                ttl_seconds=cooldown_60d_sec,
            )
            for sha in img_hashes:
                bsky_reddit_redis.mark_dedup_fingerprint(
                    f"b13_img_sha256:{sha}",
                    post_uid=f"b13_{post_uid}",
                    ttl_seconds=cooldown_60d_sec,
                )

            bsky_reddit_redis.push_rolling_history(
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
                    "reply_variant_idx": record["reply_variant_idx"],
                },
                stream="bsky_reddit",
                max_items=20,
                also_push_global=False,
            )

            if record["reply_mode"] == "PROMO_PRODUCT_LINK":
                if record["shopee_product_code"]:
                    bsky_reddit_redis.increment_rotation_score("b13_shopee_products", record["shopee_product_code"])
                bsky_reddit_redis.increment_rotation_score("b13_promo_reply_variants", f"b13p_{record['reply_variant_idx']:02d}")
            else:
                bsky_reddit_redis.increment_rotation_score("b13_interaction_reply_variants", f"b13i_{record['reply_variant_idx']:02d}")
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Redis B13: {exc}[/yellow]")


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
    """Menarik 100% calon pos Reddit yang mempunyai gambar asal."""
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


def fetch_top_reddit_comments(subreddit: str, post_id: str, max_comments: int = 5) -> List[str]:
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


def _prepare_bsky_jpeg_item(im_raw: Image.Image, out_file: Path) -> Optional[Dict[str, Any]]:
    try:
        im = im_raw.convert("RGB")
        if max(im.size) > 1280:
            im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        for q in (88, 80, 72, 62):
            im.save(out_file, format="JPEG", quality=q, optimize=True)
            if out_file.stat().st_size <= BSKY_MAX_BLOB_BYTES:
                break
        if out_file.exists() and out_file.stat().st_size <= BSKY_MAX_BLOB_BYTES:
            return {
                "path": out_file,
                "width": int(im.size[0]),
                "height": int(im.size[1]),
            }
        out_file.unlink(missing_ok=True)
    except Exception:
        out_file.unlink(missing_ok=True)
    return None


def download_reddit_images_for_bsky(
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
                out_file = WORK_MEDIA_DIR / f"b13_reddit_{post_id}_{idx:02d}.jpg"
                item = _prepare_bsky_jpeg_item(im_raw, out_file)
                if item:
                    saved_items.append(item)
        except Exception:
            continue
    return saved_items


def load_shared_x13_image_post(now_epoch: int) -> Optional[Dict[str, Any]]:
    """
    Membaca gambar & pos Reddit terkini daripada X13 (`temp/x13_last_reddit_post.json`)
    supaya B13 boleh menggunakan gambar yang sama dengan X13 dalam larian yang sama.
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
                    out_file = WORK_MEDIA_DIR / f"b13_shared_x13_{pid}_{idx:02d}.jpg"
                    prep = _prepare_bsky_jpeg_item(im_raw, out_file)
                    if prep:
                        local_items.append(prep)

        slots = x13_data.get("image_slots") or []
        if not local_items and slots:
            local_items = download_reddit_images_for_bsky(slots, post_id=pid, max_images=OCR_MAX_IMAGES)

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
                out_ocr = WORK_MEDIA_DIR / f"b13_ocr384_{idx:02d}_{src_p.name}"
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
# 4. PENJANAAN AYAT LENGKAP 250-290 GRAPHEME + EMOJI TEMPLAT DETERMINISTIK
# ==============================================================================
def check_b13_semantic_cooldown(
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
            return False, f"Ditolak: Ayat 100% sama pernah dipost B13 {age_days:.1f} hari lalu.", 0

        prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
        if cand_tokens and prev_tokens:
            jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
            if jaccard >= SIMILAR_MATCH_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                return False, f"Ditolak: Pertindihan kata {jaccard*100:.0f}% dalam {age_days:.1f} hari.", 0

    try:
        is_dup, dup_match, vec_shard = bsky_reddit_vector.check_semantic_duplicate(
            game_title=f"bsky_reddit:{routing_topic[:60]}",
            candidate_story=candidate_story,
            similarity_threshold=SIMILAR_MATCH_THRESHOLD,
            exact_threshold=EXACT_MATCH_THRESHOLD,
            exact_cooldown_days=EXACT_COOLDOWN_DAYS,
            similar_cooldown_days=SIMILAR_COOLDOWN_DAYS,
            now_epoch=now_epoch,
        )
        if is_dup and isinstance(dup_match, dict):
            reason = dup_match.get("block_reason") or "Persamaan tinggi dalam tempoh sekatan."
            return False, f"Ditolak Vector B13 (#{vec_shard}): {reason}", vec_shard
        return True, f"Lulus Semantik Vector B13 (Shard #{vec_shard})", vec_shard
    except Exception as exc:
        return True, f"Lulus (Amaran Vector: {exc})", 0


def polish_malay_narrative_only(text: str, self_ref: str) -> str:
    """Membersihkan output model 4B supaya tiada emoji AI & tiada istilah Indonesia."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"^(?:kapsyen|cerita|hasil|output|cikgu|tuan|puan|bos)[,\s:!]+", "", text, flags=re.IGNORECASE).strip()
    text = text.strip("\"'“”‘’ ")

    for pattern, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\baku\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(r"\bsaya\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)

    # Buang aksara bukan ASCII daripada teks mentah AI (emoji akan ditambah oleh templat kod Python)
    text = re.sub(r"[^\x20-\x7E]", " ", text)
    text = re.sub(r"#\S+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def extract_complete_sentences(text: str) -> List[str]:
    """Memecahkan teks kepada senarai ayat lengkap yang berakhir dengan noktah, tanda soal, atau tanda seru."""
    parts = re.split(r"(?<=[.!?])(?:[\"'”’\)]+)?\s+", text.strip())
    complete: List[str] = []
    for p in parts:
        s = p.strip()
        core_end = s.rstrip("\"'”’)")
        if len(core_end) >= 20 and core_end[-1] in ".!?":
            word_count = len(re.findall(r"\b[a-zA-Z0-9]+\b", core_end))
            if word_count >= 4:
                complete.append(s)
    return complete


def format_complete_bsky_caption_with_template_emojis(
    raw_narrative: str,
    subreddit: str,
) -> Tuple[Optional[Tuple[str, str, int]], Optional[Tuple[str, str, int]]]:
    """
    Membina kapsyen Bluesky 215 - 290 grapheme menggunakan HANYA ayat lengkap
    digabungkan dengan templat emoji dalam kod (tanpa memotong ayat di tengah jalan).
    Memulangkan (ideal_fit, near_fit_fallback).
    """
    sentences = extract_complete_sentences(raw_narrative)
    if not sentences:
        return None, None

    lead_emoji, footer_emoji = random.choice(BSKY_POST_EMOJI_WRAPPERS)
    sub_clean = re.sub(r"[^a-zA-Z0-9]", "", subreddit)
    sub_tag = f" #{sub_clean}" if sub_clean and sub_clean.lower() not in ("ps2", "playstation2") else ""

    tag_variants = [
        f"\n\n{footer_emoji} #PS2Malaysia #RetroGaming #PS2RetroNostalgia{sub_tag}",
        f"\n\n{footer_emoji} #PS2Malaysia #RetroGaming #PS2RetroNostalgia",
        f"\n\n{footer_emoji} #PS2Malaysia #RetroGaming{sub_tag}",
        f"\n\n{footer_emoji} #PS2Malaysia #RetroGaming",
        f"\n\n{footer_emoji} #RetroGaming",
    ]
    # Nyahduplikasi tag_variants sambil mengekalkan susunan
    tag_variants = list(dict.fromkeys(tag_variants))

    candidate_bodies: List[str] = []
    acc = ""
    for s in sentences:
        acc = f"{acc} {s}".strip() if acc else s
        candidate_bodies.append(acc)

    ideal_fit: Optional[Tuple[str, str, int]] = None
    near_fit: Optional[Tuple[str, str, int]] = None

    for body in reversed(candidate_bodies):
        for footer in tag_variants:
            caption = f"{lead_emoji}{body}{footer}"
            g_cnt = count_graphemes(caption)
            if POST_MIN_GRAPHEMES <= g_cnt <= POST_MAX_GRAPHEMES:
                if ideal_fit is None:
                    ideal_fit = (body, caption, g_cnt)
            elif 175 <= g_cnt <= POST_MAX_GRAPHEMES:
                if near_fit is None or g_cnt > near_fit[2]:
                    near_fit = (body, caption, g_cnt)

    return ideal_fit, near_fit


def _invoke_stateless_single_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = STORY_MAX_TOKENS,
) -> Dict[str, Any]:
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
        "max_tokens": max_tokens,
    }
    if "top_p" in sig.parameters:
        kwargs["top_p"] = top_p
    if "top_k" in sig.parameters:
        kwargs["top_k"] = top_k
    if "repeat_penalty" in sig.parameters:
        kwargs["repeat_penalty"] = rep_pen
    return llm_engine.generate_chat(**kwargs)


def generate_bsky_reddit_micro_post(
    reddit_post: Dict[str, Any],
    top_comments: List[str],
    vision_summary: str,
    chosen_mood: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
    game_fact: str,
    cal_ctx: Dict[str, Any],
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["admin", "min"])
    persona_cycle = cal_ctx["persona_cycle"]

    comments_block = (
        "\n".join(f"- {c}" for c in top_comments[:3])
        if top_comments
        else "- Peminat konsol retro berkongsi kenangan era 2000-an."
    )
    fact_line = f"\nFAKTA KATALOG: {game_fact}" if game_fact else ""

    system_prompt = (
        f"Anda ialah '{self_ref}', admin lelaki Malaysia berumur 35 tahun untuk akaun Bluesky 'PS2 Retro Nostalgia'.\n"
        f"WATAK: {persona_cycle['title']} — {persona_cycle['style_note']}\n"
        f"MOOD ({chosen_mood['label']}): {chosen_mood['instruction']}\n\n"
        "CONTOH GAYA 2-3 AYAT LENGKAP YANG BETUL (224 aksara):\n"
        "Menarik betul tengok koleksi majalah permainan video klasik yang masih terjaga rapi macam ni. "
        "Zaman sebelum ada internet laju dulu, majalah macam ni lah jadi rujukan utama kita cari kod rahsia game. "
        "Korang pernah kumpul juga ke?\n\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis 2 hingga 3 ayat lengkap Bahasa Melayu Malaysia yang santai dan habis idea (sapa pembaca 'korang' atau 'geng', bahasakan diri "
        f"'{self_ref}'). DILARANG KERAS guna bahasa Indonesia ('ayo', 'bisa', 'banget', 'nggak', 'yuk', 'kalian', 'seru', 'keren').\n"
        "2. Guna HANYA fakta daripada gambar, OCR, dan tajuk sumber yang diberi.\n"
        "3. Jumlah panjang keseluruhan 2-3 ayat tersebut MESTI sekitar 210 hingga 245 aksara supaya padat dan tidak terpotong.\n"
        "4. JANGAN hasilkan sebarang emoji, tanda pagar #, pautan URL, atau harga RM. Pastikan ayat terakhir ditutup kemas dengan noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"SUMBER GAMBAR & TOPIK (r/{reddit_post['subreddit']}):\n"
        f"- Tajuk Sumber: {reddit_post['title']}\n"
        f"- Dapatan Vision & OCR Gambar:\n{vision_summary}\n"
        f"- Komen Komuniti:\n{comments_block}{fact_line}\n\n"
        f"Tulis 2 hingga 3 ayat lengkap Bahasa Melayu Malaysia (210-245 aksara, 0 emoji, 0 hashtag) sekarang:"
    )

    last_meta: Dict[str, Any] = {}
    best_fallback: Optional[Dict[str, Any]] = None

    for attempt in range(1, 6):
        _reset_ai_contexts()
        inf = _invoke_stateless_single_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=chosen_mood,
            max_tokens=STORY_MAX_TOKENS,
        )

        raw_clean = clean_and_scrub_bm_story(inf["raw_text"], max_chars=340)
        polished_body = polish_malay_narrative_only(raw_clean, self_ref=self_ref)

        ideal_fit, near_fit = format_complete_bsky_caption_with_template_emojis(
            raw_narrative=polished_body,
            subreddit=reddit_post["subreddit"],
        )

        chosen_tuple = ideal_fit or near_fit
        if chosen_tuple is None:
            last_meta = {
                "attempt": attempt,
                "elapsed_sec": inf["elapsed_sec"],
                "tok_per_sec": inf["tok_per_sec"],
                "raw_len": len(polished_body),
                "status": "Tiada ayat lengkap sah dalam julat <=290 grapheme, menjana semula...",
            }
            continue

        final_body, post_caption, g_count = chosen_tuple
        low = post_caption.lower()
        if "http://" in low or "https://" in low or "shopee.com" in low or re.search(r"\brm\s?\d+", low):
            last_meta = {"attempt": attempt, "graphemes": g_count, "status": "Terdapat URL/harga RM"}
            continue

        ok_sem, sem_msg, vec_shard = check_b13_semantic_cooldown(
            candidate_story=final_body,
            routing_topic=reddit_post["title"],
            recent_posts=recent_posts,
            now_epoch=cal_ctx["now_epoch"],
        )
        last_meta = {
            "attempt": attempt,
            "elapsed_sec": inf["elapsed_sec"],
            "tok_per_sec": inf["tok_per_sec"],
            "graphemes": g_count,
            "status": sem_msg,
            "vector_shard": vec_shard,
        }

        if not ok_sem:
            continue

        story_hash = hashlib.sha256(final_body.lower().encode("utf-8")).hexdigest()
        pkg = {
            "persona_ref": self_ref,
            "story_bm": final_body,
            "post_caption": post_caption,
            "grapheme_count": g_count,
            "story_hash": story_hash,
            "vector_shard": vec_shard,
            "ocr_summary": vision_summary,
            "metrics": last_meta,
        }

        if ideal_fit is not None:
            return True, pkg

        if best_fallback is None or g_count > best_fallback["grapheme_count"]:
            best_fallback = pkg

    if best_fallback is not None:
        return True, best_fallback

    return False, {"error": "Gagal menjana ayat lengkap Bluesky sah selepas 5 percubaan.", "metrics": last_meta}


def build_bsky_utf8_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    text_bytes = text.encode("utf-8")

    for m in re.finditer(r"https?://[^\s\)\]\>\"']+", text):
        raw_url = m.group(0).rstrip(".,;:!?")
        start_char = m.start()
        end_char = start_char + len(raw_url)
        b_start = len(text[:start_char].encode("utf-8"))
        b_end = len(text[:end_char].encode("utf-8"))
        if b_end <= len(text_bytes):
            facets.append({
                "index": {"byteStart": b_start, "byteEnd": b_end},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": raw_url}],
            })

    for m in re.finditer(r"(?:^|\s)(#[A-Za-z0-9_]{2,40})", text):
        tag_with_hash = m.group(1)
        tag_name = tag_with_hash[1:]
        start_char = m.start(1)
        end_char = m.end(1)
        b_start = len(text[:start_char].encode("utf-8"))
        b_end = len(text[:end_char].encode("utf-8"))
        if b_end <= len(text_bytes):
            facets.append({
                "index": {"byteStart": b_start, "byteEnd": b_end},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag_name}],
            })

    return facets


# ==============================================================================
# 5. PENERBIT AT PROTOCOL BLUESKY (POST UTAMA + REPLY #1)
# ==============================================================================
class BlueskyAtProtoPublisher:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD kosong.")
        self.handle = handle
        self.app_password = app_password
        self.did: str = ""
        self.access_jwt: str = ""

    def authenticate(self) -> None:
        resp = requests.post(
            f"{BSKY_PDS_HOST}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({self.handle}): {json.dumps(data)}")
        self.did = str(data["did"])
        self.access_jwt = str(data["accessJwt"])

    def _auth_headers(self, content_type: str = "application/json") -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_jwt}",
            "Content-Type": content_type,
        }

    def upload_image_blob(self, img_path: Path) -> Dict[str, Any]:
        raw_bytes = img_path.read_bytes()
        resp = requests.post(
            f"{BSKY_PDS_HOST}/xrpc/com.atproto.repo.uploadBlob",
            headers=self._auth_headers(content_type="image/jpeg"),
            data=raw_bytes,
            timeout=40,
        )
        data = resp.json()
        if resp.status_code != 200 or "blob" not in data:
            raise RuntimeError(f"Gagal muat naik blob gambar {img_path.name}: {json.dumps(data)}")
        return data["blob"]

    def publish_thread_with_reply(
        self,
        post_caption: str,
        image_items: List[Dict[str, Any]],
        alt_text_base: str,
        reply_pkg: Dict[str, Any],
    ) -> Dict[str, str]:
        if not image_items:
            raise RuntimeError("B13 mewajibkan sekurang-kurangnya 1 gambar asli Reddit untuk diterbitkan.")

        self.authenticate()
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        embedded_images: List[Dict[str, Any]] = []
        for idx, item in enumerate(image_items[:4], 1):
            blob = self.upload_image_blob(item["path"])
            embedded_images.append({
                "alt": f"{alt_text_base[:180]} (Gambar {idx})",
                "image": blob,
                "aspectRatio": {"width": item["width"], "height": item["height"]},
            })

        post_record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": post_caption,
            "langs": ["ms"],
            "createdAt": now_utc,
            "embed": {
                "$type": "app.bsky.embed.images",
                "images": embedded_images,
            },
        }
        post_facets = build_bsky_utf8_facets(post_caption)
        if post_facets:
            post_record["facets"] = post_facets

        res_main = requests.post(
            f"{BSKY_PDS_HOST}/xrpc/com.atproto.repo.createRecord",
            headers=self._auth_headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": post_record,
            },
            timeout=30,
        )
        main_data = res_main.json()
        if res_main.status_code != 200 or "uri" not in main_data:
            raise RuntimeError(f"Gagal terbit pos utama Bluesky: {json.dumps(main_data)}")

        root_ref = {"uri": str(main_data["uri"]), "cid": str(main_data["cid"])}

        time.sleep(2.0)
        reply_text = str(reply_pkg["reply_text"]).strip()
        reply_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        reply_record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": reply_text,
            "langs": ["ms"],
            "createdAt": reply_utc,
            "reply": {"root": root_ref, "parent": root_ref},
        }
        reply_facets = build_bsky_utf8_facets(reply_text)
        if reply_facets:
            reply_record["facets"] = reply_facets

        if reply_pkg["reply_mode"] == "PROMO_PRODUCT_LINK" and reply_pkg.get("shopee_url"):
            prod = reply_pkg.get("product") or {}
            card_title = str(prod.get("product_name") or "Pakej Game & Aksesori PS2 Plug & Play (Shopee Malaysia)")[:95]
            card_desc = (
                f"Pilihan game PS2/retro siap susun ({prod.get('game_count_hint', 'Boleh pilih game sendiri')}) — "
                "Penghantaran pantas dari Malaysia."
            )[:180]
            reply_record["embed"] = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": str(reply_pkg["shopee_url"]),
                    "title": card_title,
                    "description": card_desc,
                },
            }

        res_reply = requests.post(
            f"{BSKY_PDS_HOST}/xrpc/com.atproto.repo.createRecord",
            headers=self._auth_headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": reply_record,
            },
            timeout=30,
        )
        reply_data = res_reply.json()
        if res_reply.status_code != 200 or "uri" not in reply_data:
            raise RuntimeError(f"Pos utama berjaya ({root_ref['uri']}) tetapi gagal hantar Reply #1: {json.dumps(reply_data)}")

        return {
            "post_uri": root_ref["uri"],
            "post_cid": root_ref["cid"],
            "reply_uri": str(reply_data["uri"]),
            "reply_cid": str(reply_data["cid"]),
        }


# ==============================================================================
# 6. ALIRAN UTAMA (MAIN)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="B13: Bluesky Reddit Retro + Vision OCR Poster (100% Gambar)")
    parser.add_argument("--dry-run", action="store_true", help="Uji penjanaan tanpa post ke Bluesky sebenar.")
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
        help="Mod balasan pertama: auto (70% promo / 30% interaksi), promo, atau interaction.",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    bsky_handle, bsky_pw, cred_src = load_bluesky_credentials()

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = bsky_reddit_redis.acquire_lock("b13_bsky_reddit_post", ttl_seconds=420)
        if not lock_token:
            console.print("[bold yellow]⚠️ Proses B13 lain sedang berjalan. Menghentikan larian ini.[/bold yellow]")
            return

    try:
        cal_ctx = get_myt_calendar_context()
        persona_cycle = cal_ctx["persona_cycle"]
        coordinator = BlueskyRedditCoordinator()
        recent_posts = coordinator.get_recent_b13_posts(limit=12)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY REDDIT RETRO + VISION OCR (B13)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Kredensial: {cred_src} ({bsky_handle or 'TIADA_HANDLE'})\n"
                f"Mod Media: 100% Gambar Asli Reddit + Vision OCR 384px | Had Grapheme: {POST_MIN_GRAPHEMES}-{POST_MAX_GRAPHEMES}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih 1 daripada 4 Mood Stabil
        last_mood = recent_posts[0].get("mood_id", "") if recent_posts else ""
        if args.mood:
            chosen_mood = next(
                (m for m in BSKY_REDDIT_MOODS if m["mood_id"].lower() == args.mood.strip().lower()),
                random.choice(BSKY_REDDIT_MOODS),
            )
        else:
            avail_moods = [m for m in BSKY_REDDIT_MOODS if m["mood_id"] != last_mood] or BSKY_REDDIT_MOODS
            chosen_mood = random.choice(avail_moods)

        # 2. Cuba guna gambar & pos Reddit sama daripada X13 dahulu (jika belum dipost ke Bluesky dalam 60 hari)
        chosen_post: Optional[Dict[str, Any]] = None
        local_image_items: List[Dict[str, Any]] = []
        image_sha256_list: List[str] = []
        image_source_type = "REDDIT_ORIGINAL"
        vision_summary = ""

        shared_x13 = load_shared_x13_image_post(cal_ctx["now_epoch"])
        if shared_x13 is not None:
            s_cand = shared_x13["candidate"]
            s_items = shared_x13["image_items"]
            s_paths = [it["path"] for it in s_items]
            is_used_b13, _ = coordinator.is_reddit_post_used_in_b13(
                reddit_post_id=s_cand["post_id"],
                reddit_title=s_cand["title"],
                now_epoch=cal_ctx["now_epoch"],
            )
            dup_img_b13, s_hashes, _ = coordinator.are_images_used_in_b13(
                s_paths,
                now_epoch=cal_ctx["now_epoch"],
            )
            if not is_used_b13 and not dup_img_b13:
                chosen_post = s_cand
                local_image_items = s_items
                image_sha256_list = s_hashes
                image_source_type = "REDDIT_SHARED_X13"
                vision_summary = shared_x13.get("x13_ocr_summary", "")

                # Jika ringkasan OCR daripada X13 kosong, jalankan Vision OCR 384px 1-gambar-1-panggilan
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

        # 3. Jika sumber kongsi X13 tiada atau sudah pernah dipost di B13, tarik 100% pos bergambar asli Reddit
        if chosen_post is None:
            with console.status("[bold cyan]Menarik calon pos bergambar asli dari subreddit retro...[/bold cyan]"):
                all_img_cands = harvest_reddit_retro_image_candidates()

            if not all_img_cands:
                raise RuntimeError("Tiada pos bergambar asli berjaya ditarik daripada sumber Reddit retro.")

            fresh_img_cands: List[Dict[str, Any]] = []
            for c in all_img_cands:
                is_used, _ = coordinator.is_reddit_post_used_in_b13(
                    reddit_post_id=c["post_id"],
                    reddit_title=c["title"],
                    now_epoch=cal_ctx["now_epoch"],
                )
                if not is_used:
                    fresh_img_cands.append(c)

            if not fresh_img_cands:
                raise RuntimeError("Semua calon pos bergambar Reddit sudah digunakan B13 dalam tempoh 60 hari.")

            fresh_img_cands.sort(key=lambda x: (x["curation_score"], x["num_comments"]), reverse=True)
            sub_pool = fresh_img_cands[: min(25, len(fresh_img_cands))]
            if len(sub_pool) > 1:
                head = sub_pool[: min(5, len(sub_pool))]
                random.shuffle(head)
                sub_pool = head + sub_pool[min(5, len(sub_pool)) :]

            try:
                for cand in sub_pool:
                    cand_items = download_reddit_images_for_bsky(
                        cand["image_slots"],
                        post_id=cand["post_id"],
                        max_images=OCR_MAX_IMAGES,
                    )
                    if not cand_items:
                        continue

                    cand_paths = [it["path"] for it in cand_items]
                    dup_img, img_hashes, dup_reason = coordinator.are_images_used_in_b13(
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
            raise RuntimeError("Tiada calon pos bergambar asli dengan Vision/OCR sah ditemui untuk B13 pada sesi ini.")

        top_comments = fetch_top_reddit_comments(chosen_post["subreddit"], chosen_post["post_id"], max_comments=4)
        combined_topic = f"{chosen_post['title']} {chosen_post.get('cleaned_text', '')} {' '.join(top_comments)}"
        game_fact = coordinator.fetch_readonly_game_fact(combined_topic)

        # 4. Bina Balasan Pertama (70% Promo Produk Shopee Jika Berkaitan / 30% Interaksi Tanpa Link)
        reply_pkg = coordinator.build_reply_comment(
            subreddit=chosen_post["subreddit"],
            topic_text=combined_topic,
            recent_posts=recent_posts,
            forced_mode=args.reply_mode,
        )

        # 5. Jana 2 Ayat Lengkap 250-290 Grapheme + Templat Emoji Kod (Stateless 5-Try)
        with console.status("[bold cyan]Menjana 2 ayat lengkap Bluesky (250-290 grapheme + emoji templat)...[/bold cyan]"):
            ok_gen, gen_pkg = generate_bsky_reddit_micro_post(
                reddit_post=chosen_post,
                top_comments=top_comments,
                vision_summary=vision_summary,
                chosen_mood=chosen_mood,
                recent_posts=recent_posts,
                game_fact=game_fact,
                cal_ctx=cal_ctx,
            )
        llm_engine.unload()

        if not ok_gen:
            raise RuntimeError(f"Gagal menjana ayat lengkap Bluesky sah: {gen_pkg}")

        prod_obj = reply_pkg.get("product")
        prod_label = (
            f"{prod_obj['product_code']} ({reply_pkg['shopee_url']})"
            if prod_obj
            else "TIADA LINK (Interaksi Pembaca 30%)"
        )
        plan_tbl = Table(title="1. Pelan Siaran Bluesky B13 (100% Gambar + OCR)", box=box.ROUNDED, header_style="bold yellow")
        plan_tbl.add_column("Komponen", style="bold white")
        plan_tbl.add_column("Butiran", style="cyan")
        plan_tbl.add_row("Sumber Reddit", f"r/{chosen_post['subreddit']} ({chosen_post['post_id']}) — {chosen_post['title'][:64]}")
        plan_tbl.add_row("Media Bluesky", f"{len(local_image_items)} gambar ({image_source_type})")
        plan_tbl.add_row("Panjang Kapsyen", f"{gen_pkg['grapheme_count']} / {POST_MAX_GRAPHEMES} grapheme (Ayat Lengkap)")
        plan_tbl.add_row("Mod Balasan #1", f"{reply_pkg['reply_mode']} | {prod_label}")
        console.print(plan_tbl)

        console.print(
            Panel(
                f"[bold yellow]POS UTAMA BLUESKY ({gen_pkg['grapheme_count']} grapheme):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]BALASAN PERTAMA ({reply_pkg['reply_mode']} | {count_graphemes(reply_pkg['reply_text'])} grapheme):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="2. Pratonton Thread Bluesky B13",
                border_style="green",
            )
        )

        # 6. Terbit ke Bluesky AT Protocol
        bsky_res = {"post_uri": "DRY_RUN", "post_cid": "DRY_RUN", "reply_uri": "DRY_RUN", "reply_cid": "DRY_RUN"}
        if not args.dry_run:
            with console.status("[bold cyan]Menerbitkan pos bergambar & balasan ke Bluesky (@ps2retro.bsky.social)...[/bold cyan]"):
                publisher = BlueskyAtProtoPublisher(handle=bsky_handle, app_password=bsky_pw)
                bsky_res = publisher.publish_thread_with_reply(
                    post_caption=gen_pkg["post_caption"],
                    image_items=local_image_items,
                    alt_text_base=chosen_post["title"],
                    reply_pkg=reply_pkg,
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE BLUESKY![/bold green] "
                f"Post URI: [bold white]{bsky_res['post_uri']}[/bold white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Bluesky.[/yellow]")

        post_uid = f"b13_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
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
            "persona_cycle_id": persona_cycle["persona_id"],
            "mood_id": chosen_mood["mood_id"],
            "image_source_type": image_source_type,
            "image_count": len(local_image_items),
            "image_sha256_list": image_sha256_list,
            "ocr_summary": gen_pkg["ocr_summary"],
            "story_bm": gen_pkg["story_bm"],
            "post_caption": gen_pkg["post_caption"],
            "grapheme_count": gen_pkg["grapheme_count"],
            "story_hash": gen_pkg["story_hash"],
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": prod_obj["product_code"] if prod_obj else "",
            "shopee_url": reply_pkg["shopee_url"],
            "reply_variant_idx": reply_pkg["variant_idx"],
            "reply_text": reply_pkg["reply_text"],
            "bsky_post_uri": bsky_res["post_uri"],
            "bsky_post_cid": bsky_res["post_cid"],
            "bsky_reply_uri": bsky_res["reply_uri"],
            "bsky_reply_cid": bsky_res["reply_cid"],
            "vector_shard": gen_pkg["vector_shard"],
        }

        if not args.dry_run:
            coordinator.record_published_bsky_reddit_post(record=final_record, post_uid=post_uid)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif B13 (ps2_bsky_reddit_posts_history.db).[/bold green]")

        B13_LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")

        if BSKY_REDDIT_HISTORY_DB_PATH.exists():
            w_conn = sqlite3.connect(str(BSKY_REDDIT_HISTORY_DB_PATH))
            try:
                w_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            finally:
                w_conn.close()
            for ext in ("-wal", "-shm"):
                sidecar = Path(f"{BSKY_REDDIT_HISTORY_DB_PATH}{ext}")
                sidecar.unlink(missing_ok=True)
    finally:
        if lock_token:
            bsky_reddit_redis.release_lock("b13_bsky_reddit_post", lock_token)


if __name__ == "__main__":
    main()
