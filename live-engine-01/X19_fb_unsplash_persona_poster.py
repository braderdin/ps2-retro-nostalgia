#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI #4: UNSPLASH GALLERY STORYTELLER (X19)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-01/X19_fb_unsplash_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Jadual Dinamik 2-3 Hari Sekali (1-2 Hantaran / 60-72 Jam, 8:25 AM - 11:25 PM MYT):
#    Menyemak kuota gelongsor Upstash Redis (`fb_unsplash_dynamic_cycle` dalam
#    ruang nama `ps2n_unsplash`) + kebarangkalian rawak setiap jam SEBELUM
#    memuatkan model AI supaya masa runner GitHub Actions sifar pembaziran.
# 2. Penarikan & Penggantian Pintar Gambar Unsplash (X18 + X07):
#    - Tarik maksimum 30 gambar dalam 1 panggilan API (`per_page=30`), pilih
#      secara dinamik 2 hingga 4 gambar terbaik, dan simpan `reserve_candidates`.
#    - Jalankan OCR stateless (`384px`, `<= 20 KB`, 2 gambar/panggilan) ke
#      `temp/x19_ocr_sessions.json` & `temp/x19_unsplash_ocr_state.db`.
#    - Jika ada gambar dikesan berwajah hadapan/crowd, kunci 180 hari di Redis
#      (`unsplash:face_reject:<id>`) dan gantikan terus daripada `reserve_candidates`.
# 3. Penceritaan Hidup Berbilang Gambar (2-4 Gambar) + Anti-Priming + Failsafe:
#    - 7 watak harian berbeza (Isnin-Ahad) + 5 slot masa MYT + kalendar Malaysia.
#    - Menyusun alur cerita mengikut urutan gambar (Gambar 1 -> Gambar 2..4),
#      menyekat pembuka ayat lama, serta menyertakan atribusi rasmi Unsplash.
# 4. Album Multi-Photo Facebook (Tanpa Muzik Luaran) + Komen Hibrid 70% / 30%:
#    - 70% Komen interaksi santai (20 variasi) untuk menarik follower baharu.
#    - 30% Komen produk Shopee bersasar dengan 18 templat berbeza.
# 5. Rekod SQLite Tempatan (< 30 MB), Arkib Backblaze B2 (X03), & Laporan X12.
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

# ------------------------------------------------------------------------------
# PENYEDIAAN LALUAN & IMPORT MODUL TERAS (X01 - X07) + MODUL UNSPLASH (X18)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
for p in [CURRENT_DIR, PROJECT_ROOT]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

_x18_mod: Any = importlib.import_module("X18_unsplash_curated_fetcher")
getattr(_x18_mod, "_load_env_local_if_present")()

cfg: Any = importlib.import_module("X01_config")
_b2_mod: Any = importlib.import_module("X03_b2_proxy_client")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
_vision_mod: Any = importlib.import_module("X07_vision_ocr_analyzer")

b2_proxy: Any = getattr(_b2_mod, "b2_proxy")
PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
vision_analyzer: Any = getattr(_vision_mod, "vision_analyzer")

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")
mark_rejected_face_photos_180d: Any = getattr(_x18_mod, "mark_rejected_face_photos_180d")
mark_unsplash_photos_used_6_months: Any = getattr(_x18_mod, "mark_unsplash_photos_used_6_months")

# Ruang nama khusus Unsplash pada Upstash Redis & Upstash Vector
unsplash_redis = PS2RedisShardedManager(namespace="ps2n_unsplash")
unsplash_vector = PS2VectorShardedManager(namespace="ps2n_unsplash")

# ==============================================================================
# KONFIGURASI PRODUKSI X19
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "x19_unsplash_run"

UNSPLASH_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_unsplash_posts_history.db"
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "x19_last_unsplash_post.json"
OCR_LEDGER_JSON: Path = TEMP_DIR / "x19_ocr_sessions.json"
OCR_LEDGER_DB: Path = TEMP_DIR / "x19_unsplash_ocr_state.db"

# Kawalan Kuota Dinamik: 1-2 Hantaran Setiap 2-3 Hari (60 - 72 Jam)
UNSPLASH_QUOTA_KEY: str = "fb_unsplash_dynamic_cycle"
UNSPLASH_MIN_WINDOW_SEC: int = 60 * 3600   # 2.5 Hari
UNSPLASH_MAX_WINDOW_SEC: int = 72 * 3600   # 3.0 Hari

# Kawalan Gambar & OCR Stateless
MIN_CLEAN_PHOTOS_TARGET: int = 2
MAX_FACE_REPLACEMENT_ROUNDS: int = 2
OCR_BATCH_SIZE: int = 2
OCR_MAX_TOKENS: int = 1280
UNSPLASH_VISION_MAX_DIM: int = int(os.getenv("PS2N_UNSPLASH_VISION_MAX_DIM", "384"))
UNSPLASH_VISION_TARGET_BYTES: int = int(os.getenv("PS2N_UNSPLASH_VISION_TARGET_BYTES", str(20 * 1024)))

# Kawalan Teks & Anti-Ulangan
CAPTION_MIN_CHARS: int = 360
CAPTION_MAX_CHARS: int = 600
CAPTION_SOFT_TRIM: int = 580
STORY_EXACT_COOLDOWN_DAYS: int = 180
STORY_SEMANTIC_EXACT_DAYS: int = 60
STORY_SEMANTIC_SIMILAR_DAYS: int = 5

# Had Saiz SQLite < 30 MB untuk GitHub
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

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

# Sudut Pembuka Dinamik (Anti-Priming)
DYNAMIC_HOOK_ANGLES: List[Dict[str, str]] = [
    {
        "hook_id": "HOOK_ALBUM_CERITA",
        "directive": (
            "Mulakan ayat pertama dengan mengajak pembaca meneliti susunan gambar dalam hantaran ni "
            "(contoh: 'Cuba korang perhati satu-satu gambar ni...', 'Bila tengok sudut dalam gambar pertama ni...', 'Sekali pandang koleksi gambar kali ni...')."
        ),
    },
    {
        "hook_id": "HOOK_SOALAN_KOMUNITI",
        "directive": (
            "Mulakan ayat pertama dengan SOALAN santai kepada geng/korang "
            "(contoh: 'Pernah tak korang rasa...', 'Siapa kat sini yang masih...', 'Korang perasan tak...')."
        ),
    },
    {
        "hook_id": "HOOK_NOSTALGIA_ERA",
        "directive": (
            "Mulakan ayat pertama dengan mengimbau kenangan zaman sekolah atau suasana tahun 2000-an "
            "(contoh: 'Zaman balik sekolah dulu...', 'Kalau ingat balik era 2000-an...', 'Dulu masa lepak depan TV...')."
        ),
    },
    {
        "hook_id": "HOOK_SUASANA_RUANG",
        "directive": (
            "Mulakan ayat pertama dengan menggambarkan pencahayaan, warna, atau ketenangan ruang dalam gambar "
            "(contoh: 'Gabungan cahaya dan suasana dalam gambar ni...', 'Kadang-kadang sudut ringkas macam ni...', 'Tenang je mata bila tengok...')."
        ),
    },
    {
        "hook_id": "HOOK_REHAT_MINDA",
        "directive": (
            "Mulakan ayat pertama dengan mengajak pembaca berehat sekejap daripada kesibukan kerja "
            "(contoh: 'Lepas seharian menghadap kerja...', 'Tarik nafas sekejap geng...', 'Sekali-sekala berhenti sekejap dari rutin...')."
        ),
    },
]

# 7 Watak Baharu Khusus Persona AI #4 (Berbeza daripada X17)
WEEKLY_UNSPLASH_CHARACTERS: List[Dict[str, str]] = [
    {
        "day_idx": "0",
        "char_id": "UNSPLASH_ISNIN_KOLEKTOR",
        "label": "Pengumpul Barang Klasik & Memori",
        "persona_guide": (
            "Gaya lelaki Malaysia 35 tahun yang gemar mengumpul dan menjaga barangan lama supaya kekal hidup. "
            "Bercerita dengan nada menghargai nilai sentimental setiap objek dan sudut ruang."
        ),
    },
    {
        "day_idx": "1",
        "char_id": "UNSPLASH_SELASA_PENULIS",
        "label": "Pencerita Santai Kedai Kopi",
        "persona_guide": (
            "Gaya abang-abang bercerita bersahaja di meja kopi bersama kawan lama, mengaitkan visual "
            "dalam gambar dengan pengalaman hidup dan zaman membesar era 2000-an."
        ),
    },
    {
        "day_idx": "2",
        "char_id": "UNSPLASH_RABU_GALERI",
        "label": "Kurator Galeri Visual & Cahaya",
        "persona_guide": (
            "Peka dengan permainan cahaya, bayang, dan warna retro dalam fotografi. Menjelaskan "
            "kenapa gabungan beberapa gambar ini membangkitkan rasa tenang."
        ),
    },
    {
        "day_idx": "3",
        "char_id": "UNSPLASH_KHAMIS_TEKNOLOGI",
        "label": "Pemerhati Evolusi Teknologi Klasik",
        "persona_guide": (
            "Suka membandingkan kesederhanaan perkakasan dan hiburan era lama dengan dunia serba pantas "
            "hari ini tanpa bunyi macam pensyarah—kekal santai dan membumi."
        ),
    },
    {
        "day_idx": "4",
        "char_id": "UNSPLASH_JUMAAT_PENGEMBARA",
        "label": "Perantau Malam & Suasana Bandar",
        "persona_guide": (
            "Menghayati suasana petang Jumaat hingga malam minggu—lampu jalan, hujan renyai, "
            "dan ruang bilik yang jadi tempat paling selesa selepas seminggu bekerja."
        ),
    },
    {
        "day_idx": "5",
        "char_id": "UNSPLASH_SABTU_ARKITEK_RUANG",
        "label": "Pereka Sudut Santai & Meja",
        "persona_guide": (
            "Gemar melihat susun atur meja, lampu meja hangat, dan inspirasi ruang kecil yang kemas "
            "untuk lepak atau layan hobi hujung minggu."
        ),
    },
    {
        "day_idx": "6",
        "char_id": "UNSPLASH_AHAD_NOSTALGIA",
        "label": "Penjaga Arkib Era 2000-an",
        "persona_guide": (
            "Nada hangat, mesra, dan penuh rasa syukur menikmati hari Ahad bersama keluarga atau "
            "mengimbau kenangan manis zaman remaja."
        ),
    },
]

# 20 Variasi Komen Interaksi Murni (70% Mod Trafik & Follower Baru — Tiada Link)
UNSPLASH_ORGANIC_COMMENTS_20: List[str] = [
    "💬 Antara gambar-gambar dalam hantaran ni, gambar nombor berapa yang paling kena dengan citarasa korang?",
    "🕹️ Jujur cakap geng, kalau korang diberi peluang susun balik satu sudut santai kat rumah, tema macam mana korang pilih?",
    "🌙 Suasana dalam gambar ni memang menggamit memori lama. Korang dari negeri mana yang tengah singgah tengok halaman ni?",
    "🎮 Cuba kongsi satu kenangan paling mahal zaman korang membesar era 2000-an yang sampai sekarang masih teringat!",
    "✨ Kadang-kadang tengok gambar yang tenang macam ni pun dah cukup buat fikiran rasa lapang lepas penat kerja. Betul tak geng?",
    "☕ Korang jenis suka layan masa santai sambil minum kopi panas ke teh tarik kat rumah?",
    "📺 Siapa kat sini pernah merasa zaman TV kotak CRT dan bunyi skrin boot konsol klasik? Cuba angkat tangan sikit kat komen!",
    "🔥 Kalau korang dapat cuti sehari tanpa gangguan kerja atau telefon, apa aktiviti santai pertama yang korang nak buat?",
    "💾 Benda lama ni nilai dia bukan pada harga semata-mata, tapi pada kenangan yang melekat kat situ. Korang setuju tak?",
    "🌿 Visual bersih dan pencahayaan kemas macam ni memang sedap mata memandang. Korang lebih suka suasana siang ke malam?",
    "🎧 Korang jenis buat kerja atau lepak dalam bilik terang-benderang ke lebih suka lampu malap yang tenang?",
    "🏆 Antara game lumba kereta, bola sepak klasik, dengan game aksi pengembaraan, mana satu yang paling banyak habiskan masa korang dulu?",
    "💡 Tip santai dari min: sekali-sekala jauhkan diri sekejap dari skrin telefon dan nikmati suasana sekeliling supaya minda segar semula.",
    "👾 Ramai geng 30-an sekarang mula minat balik gaya retro dan barang klasik. Korang pun ada simpan lagi barang lama dari zaman sekolah?",
    "🎯 Gambar macam ni kalau dijadikan wallpaper telefon atau komputer pun memang ngam! Korang suka wallpaper gaya minimalis ke neon?",
    "🚀 Terima kasih yang sudi singgah, like, dan baca sampai habis! Jangan lupa tekan follow untuk koleksi visual & cerita nostalgia seterusnya.",
    "🎲 Korang lagi suka suasana rumah yang sunyi tenang ke suasana riuh-rendah bila member atau adik-beradik berkumpul?",
    "⚡ Kalau boleh putar balik masa ke tahun 2004 selama satu petang sahaja, perkara pertama apa yang korang nak buat?",
    "🌟 Apa perkataan pertama yang terlintas dalam fikiran korang bila tengok koleksi gambar kali ni?",
    "🛠️ Korang jenis suka kemas dan susun sendiri sudut meja kat rumah ke biarkan je gaya bebas asalkan selesa?",
]

# 18 Templat Berbeza Komen Shopee Bersasar (30% Mod Promo — Hanya Bila Visual/Topik Berkait)
UNSPLASH_SHOPEE_COMMENTS_18: List[str] = [
    "🎮 Rindu nak hidupkan semula konsol PS2 lama kat rumah tanpa risau CD calar atau lens rosak? Tekan link Shopee di bawah untuk tengok set siap game:\n👉 {url}",
    "🕹️ Ramai geng 30-an dah keluarkan balik PS2 dari stor dan main guna pendrive atau hardisk OPL! Klik pautan di bawah untuk pilih pakej yang sesuai:\n👉 {url}",
    "💾 Konsol PS2 kat rumah lens dah lemah tak baca disk? Jangan biar tersimpan je, tekan link Shopee di bawah untuk set Plug & Play:\n👉 {url}",
    "🔥 Nak pilih sendiri senarai game klasik PS2 siap masuk dalam pendrive atau hardisk? Boleh terus klik pautan rasmi di bawah ni geng:\n👉 {url}",
    "⚡ Senang kerja sekarang, cucuk terus boleh main game legend PS2 dengan lancar! Tekan link di bawah untuk semak pilihan kapasiti:\n👉 {url}",
    "🎯 Khas untuk peminat PS2 di Malaysia! Semak sama ada konsol korang jenis Matrix atau standard dan pilih set yang ngam kat sini:\n👉 {url}",
    "📀 Dah penat tiup disk PS2 tapi masih sangkut kat skrin loading? Jom beralih ke sistem OPL USB yang lebih pantas, tekan link di bawah:\n👉 {url}",
    "✨ Cara paling selamat untuk main ratusan game PS2 tanpa perlu ubah suai bahagian dalam konsol. Klik pautan Shopee di bawah sekarang:\n👉 {url}",
    "🚀 Nak layan marathon game klasik PS2 hujung minggu ni dengan member atau anak-anak? Tekan link kat bawah untuk susun senarai game korang:\n👉 {url}",
    "🛡️ Pastikan korang pilih versi yang tepat untuk model PS2 Fat atau PS2 Slim di rumah. Tekan link di bawah untuk baca panduan penuh:\n👉 {url}",
    "🎲 Dari game aksi, lumba kereta sampai bola sepak era 2000-an, semua boleh pilih ikut citarasa sendiri! Klik link kat sini:\n👉 {url}",
    "🔧 Tak kira konsol PS2 Matrix mahupun Non-Matrix, ada jalan mudah untuk terus main dari USB. Klik pautan di bawah untuk semak:\n👉 {url}",
    "🌟 Hidupkan semula bunyi skrin boot ikonik PS2 kat TV ruang tamu malam ni! Klik link di bawah untuk tengok kelengkapan siap sedia:\n👉 {url}",
    "👾 Nak bagi anak-anak rasa pengalaman game zaman kita membesar dulu? Set PS2 plug and play ni memang mudah nak guna, tekan link bawah:\n👉 {url}",
    "📦 Stok set pendrive & hardisk PS2 siap sedia dengan pelbagai pilihan saiz untuk geng retro Malaysia. Semak butiran penuh di Shopee:\n👉 {url}",
    "📺 Ada TV lama atau TV moden kat ruang tamu tapi konsol PS2 tak ada game? Dapatkan set lengkap Plug & Play terus melalui link di bawah:\n👉 {url}",
    "🏆 Pilihan paling praktikal untuk kaki retro yang nak terus main tanpa pening kepala setting fail sendiri. Klik pautan Shopee kat bawah:\n👉 {url}",
    "🎉 Lengkapkan sudut gaming retro kat rumah korang dengan koleksi game PS2 pilihan sendiri! Tekan link Shopee di bawah untuk tengok pakej:\n👉 {url}",
]


# ==============================================================================
# 1. KONTEKS KALENDAR MALAYSIA (MYT), WATAK HARIAN & SLOT MASA DINAMIK
# ==============================================================================
def get_malaysia_calendar_note(now: datetime) -> str:
    m, d, wd = now.month, now.day, now.weekday()
    notes: List[str] = []

    fixed = {
        (1, 1): "Sambutan Tahun Baru di Malaysia",
        (2, 1): "Hari Wilayah Persekutuan",
        (3, 4): "Ulang Tahun Pelancaran PlayStation 2 (4 Mac 2000)",
        (5, 1): "Hari Pekerja — cuti rehat santai di rumah",
        (8, 31): "Hari Kebangsaan (Merdeka)",
        (9, 16): "Hari Malaysia",
        (12, 25): "Hari Krismas & musim cuti hujung tahun",
    }
    if (m, d) in fixed:
        notes.append(fixed[(m, d)])

    if m in (11, 12):
        notes.append("Musim cuti sekolah hujung tahun & cuaca hujan monsun di Malaysia")
    elif m in (5, 6) and d <= 15:
        notes.append("Musim cuti pertengahan tahun sekolah")

    if wd == 4 and now.hour >= 17:
        notes.append("Malam minggu (Jumaat malam) — waktu paling santai lepaskan penat seminggu")
    elif wd in (5, 6):
        notes.append("Hujung minggu (Sabtu/Ahad) — masa lapang santai di rumah")

    return " | ".join(notes) if notes else "Hari biasa — suasana santai komuniti Malaysia"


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
        mood = "Segar, tenang & membangkitkan semangat pagi"
        allowed_cues = "pagi ni, awal pagi ni, hari ni"
        forbidden_cues = "tengah hari ni, petang ni, petang tadi, malam ni, malam tadi, tengah malam"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        mood = "Santai waktu rehat tengah hari"
        allowed_cues = "tengah hari ni, waktu rehat ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, petang ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
    elif 15 <= hour < 19:
        period = "Petang"
        mood = "Relaks lepas habis waktu kerja atau sekolah"
        allowed_cues = "petang ni, lewat petang ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, tengah hari ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
    elif 19 <= hour < 23:
        period = "Malam"
        mood = "Nostalgia malam & lepak santai"
        allowed_cues = "malam ni, malam-malam macam ni, waktu malam ni"
        forbidden_cues = "pagi ni, pagi ini, pagi tadi, selamat pagi, tengah hari ni, petang ni, tengah malam ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
    else:
        period = "Lewat Malam"
        mood = "Sunyi, mendalam & layan fikiran lewat malam"
        allowed_cues = "lewat malam ni, tengah malam ni, malam ni"
        forbidden_cues = "pagi yang cerah, selamat pagi, tengah hari ni, petang ni, petang tadi"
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
        "mood": mood,
        "allowed_cues": allowed_cues,
        "forbidden_cues": forbidden_cues,
        "forbidden_regex": forbidden_re,
        "special_note": get_malaysia_calendar_note(now),
        "timestamp_display": ts_display,
        "character": character,
    }


# ==============================================================================
# 2. LEJAR OCR STATELESS (.JSON & .DB) + PENAPIS WAJAH 2-LAPISAN + REPLACEMENT
# ==============================================================================
class UnsplashOcrBatchLedger:
    """Merekodkan hasil OCR setiap gambar sesi demi sesi ke temp/*.json & temp/*.db."""

    def __init__(self, json_path: Path, db_path: Path) -> None:
        self.json_path = json_path
        self.db_path = db_path
        self.items: List[Dict[str, Any]] = []
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._save_json()

    def _init_db(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE unsplash_ocr_frames (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_no INTEGER NOT NULL,
                    photo_order INTEGER NOT NULL,
                    photo_id TEXT NOT NULL,
                    compressed_kb REAL NOT NULL,
                    detected_objects TEXT NOT NULL,
                    ocr_text TEXT NOT NULL,
                    console_platform TEXT NOT NULL,
                    is_ps2_relevant INTEGER NOT NULL,
                    has_human_face INTEGER NOT NULL,
                    visual_category TEXT NOT NULL,
                    scene_description TEXT NOT NULL,
                    recorded_at_iso TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _save_json(self) -> None:
        payload = {
            "updated_at_myt": datetime.now(tz=MYT).isoformat(),
            "total_photos_analyzed": len(self.items),
            "photos": self.items,
        }
        self.json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def add_record(self, row: Dict[str, Any]) -> None:
        self.items.append(row)
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO unsplash_ocr_frames (
                    batch_no, photo_order, photo_id, compressed_kb,
                    detected_objects, ocr_text, console_platform,
                    is_ps2_relevant, has_human_face, visual_category,
                    scene_description, recorded_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["batch_no"],
                    row["photo_order"],
                    row["photo_id"],
                    row["compressed_kb"],
                    json.dumps(row["detected_objects"], ensure_ascii=False),
                    row["ocr_text"],
                    row["console_platform"],
                    1 if row["is_ps2_relevant"] else 0,
                    1 if row["has_human_face"] else 0,
                    row["visual_category"],
                    row["scene_description"],
                    row["recorded_at_iso"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self._save_json()

    def remove_photo(self, photo_id: str) -> None:
        pid = str(photo_id)
        self.items = [x for x in self.items if str(x.get("photo_id")) != pid]
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("DELETE FROM unsplash_ocr_frames WHERE photo_id = ?", (pid,))
            conn.commit()
        finally:
            conn.close()
        self._save_json()


def _detect_front_face_opencv(image_path: Path) -> bool:
    """Lapisan 1: Pengesan wajah pantas OpenCV Haar Cascade jika tersedia."""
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


def build_multi_photo_story_brief(
    records: List[Dict[str, Any]],
    photos: List[Dict[str, Any]],
) -> str:
    """Menyusun urutan penceritaan visual mengikut susunan gambar (Gambar 1 -> Gambar 2..4)."""
    if not records:
        return "Koleksi visual estetik penuh pencahayaan klasik yang menggamit nostalgia era 2000-an."

    by_id = {str(r["photo_id"]): r for r in records}
    ordered = [by_id[str(p["id"])] for p in photos if str(p["id"]) in by_id] or records

    lines: List[str] = []
    for idx, rec in enumerate(ordered, 1):
        objs = ", ".join(rec.get("detected_objects", [])[:4]) or "suasana estetik"
        ocr_val = str(rec.get("ocr_text", "None")).strip()
        ocr_note = f" | Teks: {ocr_val}" if (ocr_val and ocr_val.lower() != "none") else ""
        desc = rec.get("scene_description") or "Sudut visual menarik yang tenang."
        lines.append(f"- Gambar {idx}: {desc} (Objek: {objs}{ocr_note})")
    return "\n".join(lines)


def analyze_photos_with_smart_face_replacement(
    pex_pkg: Dict[str, Any],
    work_dir: Path,
    dry_run_redis: bool = False,
) -> Dict[str, Any]:
    """
    Memampat & menganalisis 2-4 gambar Unsplash secara stateless (2 gambar/panggilan @ 384px),
    menyimpan rekod terus ke `.json` & `.db`, menyingkirkan gambar berwajah (kunci 180 hari),
    dan menggantikannya daripada `reserve_candidates` sehingga mencukupi sasaran gambar bersih.
    """
    desired_target = max(MIN_CLEAN_PHOTOS_TARGET, int(pex_pkg.get("target_photos_requested") or len(pex_pkg["photos"])))
    queue_photos: List[Dict[str, Any]] = list(pex_pkg["photos"])
    reserve_pool: List[Dict[str, Any]] = list(pex_pkg.get("reserve_candidates") or [])
    seen_shas: Set[str] = set(str(s) for s in (pex_pkg.get("seen_shas") or []) if s)
    seen_ids: Set[str] = set(str(i) for i in (pex_pkg.get("seen_ids") or []) if i)

    ledger = UnsplashOcrBatchLedger(json_path=OCR_LEDGER_JSON, db_path=OCR_LEDGER_DB)
    verified_clean_photos: List[Dict[str, Any]] = []
    rejected_face_ids: List[str] = []
    batch_counter = 0
    order_counter = 0
    replacement_rounds = 0

    try:
        for round_idx in range(0, MAX_FACE_REPLACEMENT_ROUNDS + 1):
            if not queue_photos:
                break

            round_clean: List[Dict[str, Any]] = []
            round_rejected: List[str] = []
            vlm_candidates: List[Tuple[int, Dict[str, Any]]] = []

            # Lapisan 1: Semakan pantas OpenCV Haar Cascade
            for ph in queue_photos:
                order_counter += 1
                pid = str(ph["id"])
                if _detect_front_face_opencv(Path(ph["local_path"])):
                    round_rejected.append(pid)
                else:
                    vlm_candidates.append((order_counter, ph))

            # Lapisan 2: Panggilan OCR stateless (maksimum 2 gambar per panggilan @ 384px)
            for start_i in range(0, len(vlm_candidates), OCR_BATCH_SIZE):
                batch_counter += 1
                chunk = vlm_candidates[start_i : start_i + OCR_BATCH_SIZE]
                chunk_paths = [Path(item[1]["local_path"]) for item in chunk]

                console.print(
                    f"  [cyan]🔍 [Panggilan OCR #{batch_counter}][/cyan] "
                    f"Memampat & menganalisis {len(chunk_paths)} gambar Unsplash @ {UNSPLASH_VISION_MAX_DIM}px..."
                )

                ok_v, v_items, v_meta = vision_analyzer.analyze_images(
                    image_sources=chunk_paths,
                    save_compressed_dir=work_dir / f"ocr_batch_{batch_counter:02d}",
                    auto_unload=False,
                    max_tokens=OCR_MAX_TOKENS,
                    context_hint=(
                        f"{pex_pkg['category']} {pex_pkg['query']} | Describe lighting, colors, objects & visible text. "
                        "STRICT RULE: Set has_human_face=true if ANY front/side human face, selfie, or crowd of people is visible. "
                        "Set has_human_face=false ONLY for pure objects/scenery, hands-only, or pure back-of-head views."
                    ),
                    skip_failed=True,
                    max_dim=UNSPLASH_VISION_MAX_DIM,
                    target_bytes=UNSPLASH_VISION_TARGET_BYTES,
                )

                if not ok_v or not v_items:
                    # Jika VLM gagal pulangkan JSON lengkap, gunakan metadata Unsplash sebagai sandaran selamat
                    for p_ord, ph_obj in chunk:
                        pid = str(ph_obj["id"])
                        rec = {
                            "batch_no": batch_counter,
                            "photo_order": p_ord,
                            "photo_id": pid,
                            "compressed_kb": 0.0,
                            "detected_objects": [pex_pkg["query"]],
                            "ocr_text": "None",
                            "console_platform": "General Gaming",
                            "is_ps2_relevant": bool(pex_pkg["is_gaming_promo_eligible"]),
                            "has_human_face": False,
                            "visual_category": "cat_unsplash_curated",
                            "scene_description": ph_obj.get("description") or f"Visual {pex_pkg['query']} dengan pencahayaan kemas.",
                            "recorded_at_iso": datetime.now(tz=MYT).isoformat(),
                        }
                        ledger.add_record(rec)
                        round_clean.append(ph_obj)
                    continue

                for local_idx, (p_ord, ph_obj) in enumerate(chunk):
                    pid = str(ph_obj["id"])
                    v_res = v_items[local_idx] if local_idx < len(v_items) else v_items[-1]
                    flagged = _is_photo_flagged_face_or_crowd(v_res)
                    if flagged:
                        round_rejected.append(pid)
                        continue

                    rec = {
                        "batch_no": batch_counter,
                        "photo_order": p_ord,
                        "photo_id": pid,
                        "compressed_kb": float(v_res.get("compressed_kb", 0.0)),
                        "detected_objects": list(v_res.get("detected_objects", [])),
                        "ocr_text": str(v_res.get("ocr_text", "None")).strip(),
                        "console_platform": str(v_res.get("console_platform", "General Gaming")).strip(),
                        "is_ps2_relevant": bool(v_res.get("is_ps2_relevant", False)),
                        "has_human_face": False,
                        "visual_category": str(v_res.get("visual_category", "cat_unsplash_curated")).strip(),
                        "scene_description": str(v_res.get("retro_nostalgia_angle", "")).strip(),
                        "recorded_at_iso": datetime.now(tz=MYT).isoformat(),
                    }
                    ledger.add_record(rec)
                    round_clean.append(ph_obj)

                console.print(
                    f"  [green]✅ Panggilan OCR #{batch_counter} selesai & disimpan ke .json/.db[/green] "
                    f"({v_meta.get('inference_sec', 0)}s | Max saiz: {v_meta.get('max_compressed_kb', 0)} KB)"
                )

            for c_ph in round_clean:
                if str(c_ph["id"]) not in {str(x["id"]) for x in verified_clean_photos}:
                    verified_clean_photos.append(c_ph)

            for r_pid in round_rejected:
                ledger.remove_photo(r_pid)
                if r_pid not in rejected_face_ids:
                    rejected_face_ids.append(r_pid)

            if round_rejected:
                console.print(
                    f"  [yellow]🛡️ Penapis Wajah Unsplash: {len(round_rejected)} gambar berwajah disingkirkan "
                    f"({round_rejected}).[/yellow]"
                )
                if not dry_run_redis:
                    mark_rejected_face_photos_180d(round_rejected, post_uid="x19_face_reject")

            if len(verified_clean_photos) >= desired_target:
                break

            needed = desired_target - len(verified_clean_photos)
            if round_idx >= MAX_FACE_REPLACEMENT_ROUNDS:
                break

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

    final_records = list(ledger.items)
    gaming_hits = sum(
        1
        for r in final_records
        if r.get("is_ps2_relevant")
        or any(
            kw in f"{' '.join(r.get('detected_objects', []))} {r.get('ocr_text', '')} {r.get('console_platform', '')}".lower()
            for kw in ("ps2", "playstation", "console", "controller", "dualshock", "crt", "arcade", "usb", "hdd", "game")
        )
    )
    visual_has_gaming_elements = gaming_hits >= 1
    story_brief = build_multi_photo_story_brief(final_records, verified_clean_photos)

    return {
        "clean_photos": verified_clean_photos,
        "rejected_face_ids": rejected_face_ids,
        "replacement_rounds": replacement_rounds,
        "records": final_records,
        "visual_has_gaming_elements": visual_has_gaming_elements,
        "story_brief": story_brief,
    }


# ==============================================================================
# 3. PENYELARAS SQLITE (< 30 MB), MEMORI SEJARAH & KOMEN HIBRID 70% / 30%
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


class UnsplashHistoryCoordinator:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self._init_db(UNSPLASH_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS unsplash_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_uid TEXT NOT NULL UNIQUE,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    publish_mode TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    topic_category TEXT NOT NULL,
                    unsplash_query TEXT NOT NULL,
                    unsplash_ids_json TEXT NOT NULL,
                    photo_sha256_json TEXT NOT NULL,
                    photographers_json TEXT NOT NULL,
                    photo_count INTEGER DEFAULT 0,
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    comment_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    comment_variant_idx INTEGER DEFAULT 0,
                    comment_text TEXT NOT NULL,
                    fb_post_id TEXT DEFAULT '',
                    fb_comment_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_unsplash_epoch ON unsplash_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_unsplash_hash ON unsplash_post_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not UNSPLASH_HISTORY_DB_PATH.exists():
            return
        if UNSPLASH_HISTORY_DB_PATH.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            return

        conn = sqlite3.connect(str(UNSPLASH_HISTORY_DB_PATH))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()

        if UNSPLASH_HISTORY_DB_PATH.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            _clean_sqlite_wal_files(UNSPLASH_HISTORY_DB_PATH)
            return

        existing = sorted(DATA_DIR.glob("ps2_unsplash_posts_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_unsplash_posts_history_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(UNSPLASH_HISTORY_DB_PATH))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM unsplash_post_history").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM unsplash_post_history ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(unsplash_post_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                c_idx = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO unsplash_post_history ({', '.join(non_id)}) VALUES ({', '.join(['?'] * len(non_id))})"
                del_ids = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in c_idx])
                dst.commit()
                src.executemany("DELETE FROM unsplash_post_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM")
                src.commit()
        finally:
            src.close()
            dst.close()

        _clean_sqlite_wal_files(UNSPLASH_HISTORY_DB_PATH)
        _clean_sqlite_wal_files(shard_path)

        all_shards = sorted(DATA_DIR.glob("ps2_unsplash_posts_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)

    def get_recent_unsplash_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen = set()

        try:
            for item in unsplash_redis.get_rolling_history(stream="unsplash", limit=limit):
                if isinstance(item, dict):
                    h = item.get("story_hash", "")
                    if h and h not in seen:
                        seen.add(h)
                        records.append(item)
        except Exception:
            pass

        if UNSPLASH_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(UNSPLASH_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT post_uid, posted_at_iso, posted_epoch, character_id,
                           topic_category, unsplash_query, story_bm, story_hash,
                           comment_mode, shopee_product_code, comment_variant_idx
                    FROM unsplash_post_history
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

    def decide_and_build_hybrid_comment(
        self,
        is_gaming_eligible: bool,
        topic_hint: str,
        recent_posts: List[Dict[str, Any]],
        force_promo_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Strategi Komen Hibrid 70% / 30%:
        - 70% Mod Interaksi Follower (soalan santai tanpa link).
        - 30% Mod Promo Shopee Bersasar dengan 18 templat berbeza.
        """
        recent_promo_count = sum(
            1 for p in recent_posts[:6] if str(p.get("comment_mode", "")) == "SHOPEE_PROMO_30"
        )

        if force_promo_mode == "shopee":
            use_shopee = True
        elif force_promo_mode == "organic":
            use_shopee = False
        else:
            use_shopee = bool(is_gaming_eligible and recent_promo_count < 2 and SHOPEE_DB_PATH.exists())

        if not use_shopee:
            used_org = [
                int(p["comment_variant_idx"])
                for p in recent_posts
                if p.get("comment_mode") == "ORGANIC_FOLLOWER_70" and p.get("comment_variant_idx") is not None
            ]
            total_org = len(UNSPLASH_ORGANIC_COMMENTS_20)
            cands = [f"uorg_{i:02d}" for i in range(total_org)]
            excl = [f"uorg_{i:02d}" for i in used_org[:12]]
            picked = unsplash_redis.pick_least_used_item("unsplash_organic_comments", cands, exclude_ids=excl)
            idx = int(picked.split("_")[1]) if (picked and picked.startswith("uorg_")) else random.randrange(total_org)

            return {
                "comment_mode": "ORGANIC_FOLLOWER_70",
                "shopee_product_code": "TRAFFIC_ONLY",
                "shopee_product_name": "Mod Interaksi Follower (Tiada Link Produk)",
                "shopee_url": "-",
                "comment_variant_idx": idx,
                "comment_text": UNSPLASH_ORGANIC_COMMENTS_20[idx],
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

        conn = sqlite3.connect(str(SHOPEE_DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            all_prods = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY times_promoted ASC, id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        recent_codes = [
            str(p.get("shopee_product_code", ""))
            for p in recent_posts[:5]
            if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
        ]
        fresh_prods = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
        compat_prods = [r for r in fresh_prods if r["compatibility"] == target_compat] or fresh_prods
        by_code = {r["product_code"]: r for r in compat_prods}

        picked_code = unsplash_redis.pick_least_used_item(
            "unsplash_shopee_products",
            list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        prod = by_code.get(picked_code or "", compat_prods[0])

        used_shp = [
            int(p["comment_variant_idx"])
            for p in recent_posts
            if p.get("comment_mode") == "SHOPEE_PROMO_30" and p.get("comment_variant_idx") is not None
        ]
        total_shp = len(UNSPLASH_SHOPEE_COMMENTS_18)
        s_cands = [f"ushp_{i:02d}" for i in range(total_shp)]
        s_excl = [f"ushp_{i:02d}" for i in used_shp[:10]]
        picked_s = unsplash_redis.pick_least_used_item("unsplash_shopee_comments", s_cands, exclude_ids=s_excl)
        s_idx = int(picked_s.split("_")[1]) if (picked_s and picked_s.startswith("ushp_")) else random.randrange(total_shp)

        url = str(prod["shopee_url"]).strip()
        tier = str(prod.get("storage_tier", "")).replace("_", " ")
        hint = str(prod.get("game_count_hint", ""))
        compat = str(prod.get("compatibility", ""))

        if compat == "MATRIX_ONLY":
            spec = f"📌 Khas PS2 Matrix ({tier} | {hint})"
        elif compat == "NON_MATRIX_OPL_SET":
            spec = f"📌 Set Lengkap Mod Card FMCB/OpenTuna + {tier} ({hint})"
        elif compat == "MOD_CARD_ONLY":
            spec = "📌 Mod Card Sistem OPL + Code Breaker (PS2 Fat & Slim)"
        else:
            spec = f"📌 Pilihan Kapasiti ({hint}) — Boleh pilih game sendiri!"

        comment_body = f"{UNSPLASH_SHOPEE_COMMENTS_18[s_idx].format(url=url)}\n\n{spec}"
        return {
            "comment_mode": "SHOPEE_PROMO_30",
            "shopee_product_code": prod["product_code"],
            "shopee_product_name": prod["product_name"],
            "shopee_url": url,
            "comment_variant_idx": s_idx,
            "comment_text": comment_body,
        }

    def archive_photos_to_b2(self, photos: List[Dict[str, Any]], post_uid: str) -> List[Dict[str, Any]]:
        proxy_url = (getattr(cfg, "CF_WORKER_B2_PROXY_STORAGE", "") or os.getenv("CF_WORKER_B2_PROXY_STORAGE", "")).strip()
        proxy_secret = (getattr(cfg, "PS2N_PROXY_SECRET", "") or os.getenv("PS2N_PROXY_SECRET", "")).strip()
        if not proxy_url or not proxy_secret:
            return []

        month_tag = datetime.now(tz=MYT).strftime("%Y%m")
        uploaded: List[Dict[str, Any]] = []
        sig = inspect.signature(b2_proxy.upload_file)
        params = list(sig.parameters.keys())

        for idx, ph in enumerate(photos, 1):
            local_p = Path(ph["local_path"])
            if not local_p.exists():
                continue
            remote_key = f"unsplash_gallery/{month_tag}/{post_uid}_{idx:02d}_{ph['id']}.jpg"
            try:
                if "local_path" in params and "remote_path" in params:
                    res = b2_proxy.upload_file(local_path=local_p, remote_path=remote_key)
                elif "file_path" in params and "remote_path" in params:
                    res = b2_proxy.upload_file(file_path=local_p, remote_path=remote_key)
                else:
                    res = b2_proxy.upload_file(local_p, remote_key)
                uploaded.append({"file": local_p.name, "remote_key": remote_key, "result": res})
            except Exception as exc:
                console.print(f"[yellow]⚠️ Amaran muat naik gambar #{idx} ke B2: {exc}[/yellow]")
        return uploaded

    def save_all_records(
        self,
        record: Dict[str, Any],
        photos: List[Dict[str, Any]],
        b2_records: List[Dict[str, Any]],
    ) -> None:
        post_uid = record["post_uid"]
        unsplash_ids = [str(p["id"]) for p in photos]
        photo_shas = [str(p["sha256"]) for p in photos if p.get("sha256")]
        photographers = [str(p["photographer_name"]) for p in photos]

        conn = sqlite3.connect(str(UNSPLASH_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO unsplash_post_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, publish_mode,
                    persona_ref, character_id, topic_category, unsplash_query,
                    unsplash_ids_json, photo_sha256_json, photographers_json,
                    photo_count, story_bm, post_caption, story_hash,
                    comment_mode, shopee_product_code, shopee_url,
                    comment_variant_idx, comment_text, fb_post_id, fb_comment_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_uid,
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["publish_mode"],
                    record["persona_ref"],
                    record["character_id"],
                    record["topic_category"],
                    record["unsplash_query"],
                    json.dumps(unsplash_ids),
                    json.dumps(photo_shas),
                    json.dumps(photographers, ensure_ascii=False),
                    len(photos),
                    record["story_bm"],
                    record["post_caption"],
                    record["story_hash"],
                    record["comment_mode"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    int(record["comment_variant_idx"]),
                    record["comment_text"],
                    record["fb_post_id"],
                    record["fb_comment_id"],
                    int(record["vector_shard"]),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(UNSPLASH_HISTORY_DB_PATH)
        self.enforce_sqlite_size_guard()

        if record["comment_mode"] == "SHOPEE_PROMO_30" and SHOPEE_DB_PATH.exists():
            s_conn = sqlite3.connect(str(SHOPEE_DB_PATH))
            try:
                s_conn.execute(
                    """
                    UPDATE shopee_products
                    SET times_promoted = times_promoted + 1, last_promoted_at = ?
                    WHERE product_code = ?
                    """,
                    (record["posted_at_iso"], record["shopee_product_code"]),
                )
                s_conn.commit()
            finally:
                s_conn.close()
            _clean_sqlite_wal_files(SHOPEE_DB_PATH)

        mark_unsplash_photos_used_6_months(
            photos=photos,
            category=record["topic_category"],
            query_str=record["unsplash_query"],
            post_uid=post_uid,
        )

        # Kunci cerita & kuota dinamik 2.5 - 3 hari (60 - 72 jam) dalam Upstash Redis (`ps2n_unsplash`)
        dynamic_window = random.choice([60 * 3600, 66 * 3600, 72 * 3600])
        unsplash_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "unsplash_gallery",
                "published_at": record["posted_epoch"],
                "posted_at_iso": record["posted_at_iso"],
                "publish_mode": record["publish_mode"],
                "fb_post_id": record["fb_post_id"],
                "fb_comment_id": record["fb_comment_id"],
                "topic_category": record["topic_category"],
                "unsplash_ids": unsplash_ids,
                "comment_mode": record["comment_mode"],
                "shopee_product_code": record["shopee_product_code"],
                "b2_media": b2_records,
            },
            dedup_fingerprint=f"unsplash:story:{record['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        unsplash_redis.record_quota_event(
            quota_name=UNSPLASH_QUOTA_KEY,
            event_id=post_uid,
            window_seconds=dynamic_window,
        )
        unsplash_redis.push_rolling_history(
            record={
                "post_uid": post_uid,
                "posted_at_iso": record["posted_at_iso"],
                "posted_epoch": record["posted_epoch"],
                "character_id": record["character_id"],
                "topic_category": record["topic_category"],
                "unsplash_query": record["unsplash_query"],
                "story_bm": record["story_bm"],
                "story_hash": record["story_hash"],
                "comment_mode": record["comment_mode"],
                "shopee_product_code": record["shopee_product_code"],
                "comment_variant_idx": record["comment_variant_idx"],
            },
            stream="unsplash",
            max_items=20,
            also_push_global=True,
        )

        if record["comment_mode"] == "ORGANIC_FOLLOWER_70":
            unsplash_redis.increment_rotation_score("unsplash_organic_comments", f"uorg_{record['comment_variant_idx']:02d}")
        else:
            unsplash_redis.increment_rotation_score("unsplash_shopee_products", record["shopee_product_code"])
            unsplash_redis.increment_rotation_score("unsplash_shopee_comments", f"ushp_{record['comment_variant_idx']:02d}")

        try:
            unsplash_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"unsplash:{record['topic_category']}:{record['unsplash_query']}",
                story_text=record["story_bm"],
                extra_meta={
                    "source": "unsplash_gallery",
                    "character_id": record["character_id"],
                    "topic_category": record["topic_category"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                },
            )
            unsplash_vector.upsert_media_vector(
                media_uid=post_uid,
                category="cat_unsplash_curated",
                visual_description=f"{record['topic_category']} | {record['unsplash_query']}",
                extra_meta={"unsplash_ids": unsplash_ids},
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector Unsplash: {exc}[/yellow]")


# ==============================================================================
# 4. PENJANA CERITA BERBILANG GAMBAR ANTI-PRIMING + SELF-CORRECTION + FAILSAFE
# ==============================================================================
def _extract_forbidden_openings(recent_posts: List[Dict[str, Any]], limit: int = 12) -> List[str]:
    openings: List[str] = []
    for p in recent_posts[:limit]:
        words = re.findall(r"\b[a-zA-Z0-9]{2,}\b", str(p.get("story_bm", "")).strip())
        if len(words) >= 3:
            phrase = " ".join(words[:3])
            if phrase.lower() not in {o.lower() for o in openings}:
                openings.append(phrase)
    return openings


def polish_unsplash_bm_phrasing(text: str, self_ref: str) -> str:
    text = re.sub(r"\b(aku|saya)\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)

    local_fixes = {
        r"\btetesan\b": "titisan",
        r"\btetes\b": "titis",
        r"\bfinally\b": "akhirnya",
        r"\bkejauhan\b": "dari jauh",
        r"\blewat masuk\b": "menembusi",
    }
    for pat, rep in local_fixes.items():
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)

    text = re.sub(r"[^\x20-\x7E\n]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _format_unsplash_credit_line(photos: List[Dict[str, Any]]) -> str:
    unique_names: List[str] = []
    for ph in photos:
        name = str(ph.get("photographer_name", "")).strip()
        if name and name not in unique_names:
            unique_names.append(name)
    if not unique_names:
        return "Foto: Koleksi Kurasi Unsplash"
    return f"Foto: {', '.join(unique_names)} / Unsplash"


def build_failsafe_unsplash_story(
    self_ref: str,
    topic_category: str,
    unsplash_query: str,
    photo_count: int,
    cal_ctx: Dict[str, Any],
) -> str:
    period_low = str(cal_ctx.get("period", "Santai")).lower()
    openers = [
        f"Cuba korang perhati susunan {photo_count} gambar bertema {unsplash_query} kali ni, terus rasa tenang pandangan mata.",
        f"Sekali pandang koleksi {photo_count} gambar ni, suasana pencahayaan dan sudut ruang dia memang menggamit nostalgia.",
        f"Bila tengok satu-satu gambar dalam album kali ni, {self_ref} terus teringat zaman santai era 2000-an dulu.",
    ]
    chosen_open = random.choice(openers)
    middle = (
        f" Gabungan visual bertema {topic_category.replace('UNSPLASH_', '').replace('_', ' ').lower()} ni "
        f"memang ngam untuk menemani waktu {period_low} {self_ref} dan korang semua di Malaysia."
    )
    closing = (
        " Kadang-kadang benda ringkas macam ni pun dah cukup buat fikiran rasa lapang lepas seharian sibuk urus kerja."
    )
    return f"{chosen_open}{middle}{closing}"


def generate_curated_unsplash_story(
    story_brief: str,
    topic_category: str,
    unsplash_query: str,
    photos: List[Dict[str, Any]],
    cal_ctx: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["admin", "min"])
    char_obj = cal_ctx["character"]
    photo_count = len(photos)
    credit_line = _format_unsplash_credit_line(photos)

    forbidden_openings = _extract_forbidden_openings(recent_posts, limit=12)
    forbidden_open_str = ", ".join(f"'{o}'" for o in forbidden_openings) if forbidden_openings else "'Malam ni', 'Geng, malam'"

    recent_themes = [
        f"- {p.get('topic_category', '-')}: {p.get('unsplash_query', '-')}"
        for p in recent_posts[:6]
    ]
    themes_block = "\n".join(recent_themes) if recent_themes else "- Tiada rekod tema lepas."

    hooks_shuffled = list(DYNAMIC_HOOK_ANGLES)
    random.shuffle(hooks_shuffled)

    hashtags = (
        "#PS2RetroNostalgia #PS2Malaysia #RetroGaming #GamingMalaysia #Nostalgia2000an"
        if "GAMING" in topic_category or "ARCADE" in topic_category or "SETUP" in topic_category
        else "#PS2RetroNostalgia #NostalgiaMalaysia #RetroVibes #SantaiMalaysia #Era2000an"
    )

    retry_feedback = ""
    last_diag: Dict[str, Any] = {}

    for attempt in range(1, 5):
        hook_choice = hooks_shuffled[(attempt - 1) % len(hooks_shuffled)]
        adj_temp = min(0.88, round(0.72 + ((attempt - 1) * 0.04), 2))

        system_prompt = (
            f"Kau ialah '{self_ref}', lelaki Malaysia berusia 35 tahun yang mengendalikan halaman "
            "Facebook 'PS2 Retro Nostalgia'.\n\n"
            f"WATAK HARI INI ({cal_ctx['day_name']} — {char_obj['label']}):\n"
            f"{char_obj['persona_guide']}\n\n"
            f"ARAHAN GAYA PEMBUKA AYAT WAJIB ({hook_choice['hook_id']}):\n"
            f"{hook_choice['directive']}\n\n"
            "PERATURAN KETAT:\n"
            f"1. HARAM mulakan ayat dengan frasa pembuka yang sudah digunakan ini: {forbidden_open_str}.\n"
            f"2. Hantaran ini memaparkan {photo_count} keping gambar berturutan. Tulis 1 perenggan cerita hidup "
            "dan santai dalam Bahasa Melayu Malaysia harian (macam abang-abang bersembang di kedai kopi, sifar campuran Bahasa Inggeris).\n"
            f"3. Bahasakan diri sebagai '{self_ref}' (DILARANG guna 'aku' atau 'saya') dan sapa pembaca sebagai 'korang' atau 'geng'.\n"
            f"4. MASA SEBENAR MALAYSIA: {cal_ctx['timestamp_display']} | Mood: {cal_ctx['mood']} | Suasana: {cal_ctx['special_note']}.\n"
            f"   Jika sebut waktu, HANYA guna '{cal_ctx['allowed_cues']}' dan HARAM sebut '{cal_ctx['forbidden_cues']}'.\n"
            "5. Panjang teks antara 380 hingga 560 aksara, SIFAR emoji, tanpa tajuk di baris atas, tanpa link URL atau harga RM, "
            "dan tutup dengan tanda noktah (.) yang lengkap."
        )

        feedback_section = f"\n\nPEMBETULAN WAJIB DARI CUBAAN SEBELUM INI:\n{retry_feedback}\n" if retry_feedback else ""

        user_prompt = (
            f"KATEGORI ALBUM ({topic_category} — {photo_count} GAMBAR): {unsplash_query}\n\n"
            f"ALUR VISUAL GAMBAR (HASIL OCR):\n{story_brief}\n\n"
            f"TEMA LEPAS (ELAKKAN SUDUT SAMA):\n{themes_block}"
            f"{feedback_section}\n"
            f"Tulis kapsyen cerita {photo_count} gambar daripada watak '{self_ref}' (380 - 560 aksara, tanpa emoji):"
        )

        inf = llm_engine.generate_chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=adj_temp,
            max_tokens=400,
        )

        cleaned = clean_and_scrub_bm_story(inf["raw_text"], max_chars=CAPTION_SOFT_TRIM)
        cleaned = polish_unsplash_bm_phrasing(cleaned, self_ref=self_ref)

        if len(cleaned) < CAPTION_MIN_CHARS or len(cleaned) > CAPTION_MAX_CHARS:
            retry_feedback = f"Cubaan lepas mempunyai {len(cleaned)} aksara. Pastikan panjang antara 390 hingga 540 aksara."
            last_diag = {"attempt": attempt, "status": f"Panjang luar julat ({len(cleaned)} aksara)"}
            continue

        low = cleaned.lower()
        if "http://" in low or "https://" in low or re.search(r"\brm\s?\d+", low):
            retry_feedback = "Dilarang meletakkan URL atau harga RM dalam kapsyen."
            last_diag = {"attempt": attempt, "status": "Dikesan URL atau harga RM"}
            continue

        if re.search(cal_ctx["forbidden_regex"], low):
            retry_feedback = f"Jangan sebut waktu yang salah. Sekarang ialah slot waktu {cal_ctx['period']}."
            last_diag = {"attempt": attempt, "status": f"Percanggahan waktu dengan slot {cal_ctx['period']}"}
            continue

        cand_hash = hashlib.sha256(low.encode("utf-8")).hexdigest()
        cand_words = re.findall(r"\b[a-z0-9]{3,}\b", low)
        cand_open_4 = cand_words[:4]
        cand_set = set(cand_words)

        is_clone = False
        for prev in recent_posts[:12]:
            p_low = str(prev.get("story_bm", "")).lower()
            p_hash = str(prev.get("story_hash") or hashlib.sha256(p_low.encode("utf-8")).hexdigest())
            if cand_hash == p_hash:
                is_clone = True
                retry_feedback = "Ayat terlalu sama dengan rekod lepas. Tulis sudut penceritaan baharu."
                last_diag = {"attempt": attempt, "status": "Ayat 100% sama dengan rekod lepas"}
                break

            p_words = re.findall(r"\b[a-z0-9]{3,}\b", p_low)
            if len(cand_open_4) >= 4 and cand_open_4 == p_words[:4]:
                is_clone = True
                bad_open = " ".join(cand_open_4)
                retry_feedback = f"Permulaan '{bad_open}' sama dengan rekod lepas. Tukar perkataan pertama ayat."
                last_diag = {"attempt": attempt, "status": f"4 perkataan pembuka sama ('{bad_open}')"}
                break

            p_set = set(p_words)
            if cand_set and p_set:
                jaccard = len(cand_set & p_set) / max(1, len(cand_set | p_set))
                if jaccard >= 0.72:
                    is_clone = True
                    retry_feedback = "Terlalu banyak perkataan sama dengan post lepas. Gunakan perbendaharaan kata baharu."
                    last_diag = {"attempt": attempt, "status": f"Pertindihan kata terlalu tinggi ({jaccard*100:.0f}%)"}
                    break

        if is_clone:
            continue

        dup_r, _ = unsplash_redis.is_duplicate_fingerprint(f"unsplash:story:{cand_hash}")
        if dup_r:
            retry_feedback = "Cerita ini sudah wujud dalam rekod Redis 180 hari."
            last_diag = {"attempt": attempt, "status": "Hash cerita dikunci dalam Redis (180 hari)"}
            continue

        is_dup_vec, dup_match, vec_shard = unsplash_vector.check_semantic_duplicate(
            game_title=f"unsplash:{topic_category}:{unsplash_query}",
            candidate_story=cleaned,
            similarity_threshold=0.76,
            exact_threshold=0.95,
            exact_cooldown_days=STORY_SEMANTIC_EXACT_DAYS,
            similar_cooldown_days=STORY_SEMANTIC_SIMILAR_DAYS,
            now_epoch=cal_ctx["now_epoch"],
        )
        if is_dup_vec:
            retry_feedback = "Maksud cerita terlalu mirip dengan post kebelakangan ini. Tukar sudut cerita."
            last_diag = {"attempt": attempt, "status": f"Ditolak Vector (#{vec_shard}): {dup_match}"}
            continue

        full_caption = f"{cleaned}\n\n{credit_line}\n{hashtags}"
        return True, {
            "persona_ref": self_ref,
            "story_bm": cleaned,
            "story_chars": len(cleaned),
            "post_caption": full_caption,
            "story_hash": cand_hash,
            "vector_shard": vec_shard,
            "llm_metrics": {
                "attempt": attempt,
                "hook_id": hook_choice["hook_id"],
                "temperature_used": adj_temp,
                "elapsed_sec": inf["elapsed_sec"],
                "completion_tokens": inf["completion_tokens"],
                "tok_per_sec": inf["tok_per_sec"],
                "story_chars": len(cleaned),
                "status": "Lulus Unik (Anti-Priming + Redis + Vector)",
            },
        }

    # Failsafe Story Synthesizer (Sandaran terakhir supaya workflow 100% kalis ralat)
    console.print(f"[yellow]🛡️ [Failsafe Synthesizer Aktif] Menjana kapsyen sandaran unik ({last_diag})...[/yellow]")
    fb_story = build_failsafe_unsplash_story(
        self_ref=self_ref,
        topic_category=topic_category,
        unsplash_query=unsplash_query,
        photo_count=photo_count,
        cal_ctx=cal_ctx,
    )
    fb_story = polish_unsplash_bm_phrasing(fb_story, self_ref=self_ref)[:CAPTION_SOFT_TRIM].strip()
    fb_hash = hashlib.sha256(fb_story.lower().encode("utf-8")).hexdigest()
    return True, {
        "persona_ref": self_ref,
        "story_bm": fb_story,
        "story_chars": len(fb_story),
        "post_caption": f"{fb_story}\n\n{credit_line}\n{hashtags}",
        "story_hash": fb_hash,
        "vector_shard": 0,
        "llm_metrics": {
            "attempt": 5,
            "temperature_used": 0.0,
            "elapsed_sec": 0.0,
            "completion_tokens": 0,
            "tok_per_sec": 0.0,
            "story_chars": len(fb_story),
            "status": f"Failsafe Synthesizer ({last_diag.get('status', 'LLM retries exhausted')})",
        },
    }


# ==============================================================================
# 5. PENERBIT ALBUM MULTI-PHOTO FACEBOOK + KOMEN PERTAMA
# ==============================================================================
class FacebookMultiPhotoPublisher:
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

    def publish_album_and_comment(
        self,
        photos: List[Dict[str, Any]],
        caption: str,
        comment_text: str,
    ) -> Dict[str, str]:
        photos_endpoint = f"https://graph.facebook.com/{self.graph_ver}/{self.page_id}/photos"
        feed_endpoint = f"https://graph.facebook.com/{self.graph_ver}/{self.page_id}/feed"

        media_ids: List[str] = []
        for idx, ph in enumerate(photos, 1):
            local_p = Path(ph["local_path"])
            if not local_p.exists():
                continue
            p_data = self._auth_params()
            p_data["published"] = "false"
            with open(local_p, "rb") as f_img:
                resp = requests.post(
                    photos_endpoint,
                    data=p_data,
                    files={"source": (local_p.name, f_img, "image/jpeg")},
                    timeout=60,
                )
            j_res = resp.json()
            if resp.status_code in (200, 201) and "id" in j_res:
                media_ids.append(str(j_res["id"]))
            else:
                console.print(f"[yellow]⚠️ Amaran muat naik foto #{idx}: {json.dumps(j_res)}[/yellow]")

        if not media_ids:
            raise RuntimeError("Gagal memuat naik sebarang gambar Unsplash ke Facebook Graph API.")

        publish_mode = "FB_MULTI_PHOTO_ALBUM" if len(media_ids) >= 2 else "FB_SINGLE_PHOTO"
        fb_post_id = ""

        if len(media_ids) >= 2:
            f_data = self._auth_params()
            f_data["message"] = caption
            for i, mid in enumerate(media_ids):
                f_data[f"attached_media[{i}]"] = json.dumps({"media_fbid": mid})

            r_feed = requests.post(feed_endpoint, data=f_data, timeout=45)
            j_feed = r_feed.json()
            if r_feed.status_code in (200, 201) and "id" in j_feed:
                fb_post_id = str(j_feed["id"])
            else:
                console.print(f"[yellow]⚠️ Fallback ke Single Photo ({json.dumps(j_feed)})...[/yellow]")
                publish_mode = "FB_SINGLE_PHOTO_FALLBACK"

        if not fb_post_id:
            first_p = Path(photos[0]["local_path"])
            s_data = self._auth_params()
            s_data["caption"] = caption
            with open(first_p, "rb") as f_img:
                r_single = requests.post(
                    photos_endpoint,
                    data=s_data,
                    files={"source": (first_p.name, f_img, "image/jpeg")},
                    timeout=60,
                )
            j_single = r_single.json()
            if r_single.status_code not in (200, 201) or "id" not in j_single:
                raise RuntimeError(f"Gagal menerbitkan hantaran gambar Facebook: {json.dumps(j_single)}")
            fb_post_id = str(j_single.get("post_id") or j_single["id"])

        time.sleep(3.0)
        comment_url = f"https://graph.facebook.com/{self.graph_ver}/{fb_post_id}/comments"
        c_data = self._auth_params()
        c_data["message"] = comment_text
        r_com = requests.post(comment_url, data=c_data, timeout=30)
        j_com = r_com.json()
        fb_comment_id = str(j_com.get("id", "")) if (r_com.status_code == 200 and "id" in j_com) else ""

        return {
            "publish_mode": publish_mode,
            "fb_post_id": fb_post_id,
            "fb_comment_id": fb_comment_id,
        }


# ==============================================================================
# 6. PINTU KUOTA DINAMIK 2-3 HARI (8:25 PAGI - 11:25 MALAM MYT)
# ==============================================================================
def should_execute_unsplash_slot(force_run: bool = False) -> Tuple[bool, str]:
    """
    Mengawal kekerapan hantaran Unsplash supaya terbit 1 hingga 2 kali setiap
    2 hingga 3 hari (60-72 jam) pada jam rawak antara 8:25 AM hingga 11:25 PM MYT.
    """
    if force_run:
        return True, "Mod --force aktif (melepasi pintu rawak & kuota)."

    # Giliran dinamik: maksimum 1 atau 2 hantaran dalam tetingkap 66 jam (~2.75 hari)
    max_events_cycle = 2 if (datetime.now(tz=MYT).isocalendar().week % 2 == 0) else 1
    window_sec = 66 * 3600

    allowed, used_in_cycle, wait_sec = unsplash_redis.check_sliding_quota(
        quota_name=UNSPLASH_QUOTA_KEY,
        max_events=max_events_cycle,
        window_seconds=window_sec,
    )
    if not allowed:
        hrs_left = round(wait_sec / 3600.0, 1)
        return (
            False,
            f"Kuota kitaran 2-3 hari sudah dipenuhi ({used_in_cycle}/{max_events_cycle} hantaran). Tunggu ~{hrs_left} jam lagi.",
        )

    now = datetime.now(tz=MYT)
    remaining_needed = max_events_cycle - used_in_cycle

    # Terdapat 16 slot jam sehari (8:25 AM .. 11:25 PM MYT) -> ~44 slot dalam 66 jam
    hours_left_today = max(1, 24 - max(8, now.hour))
    estimated_remaining_slots = hours_left_today + 24

    prob = min(1.0, max(0.08, remaining_needed / max(1, estimated_remaining_slots)))
    roll = random.random()
    if roll <= prob:
        return (
            True,
            f"Slot rawak terpilih (Roll {roll:.2f} <= {prob:.2f} | Kitaran 2-3 hari: {used_in_cycle}/{max_events_cycle}).",
        )
    return (
        False,
        f"Slot jam ini dilangkau secara rawak (Roll {roll:.2f} > {prob:.2f} | Kitaran 2-3 hari: {used_in_cycle}/{max_events_cycle}).",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="X19: Persona AI #4 Unsplash Gallery Auto-Poster")
    parser.add_argument("--dry-run", action="store_true", help="Jana cerita & pilih gambar tanpa pos sebenar ke Facebook.")
    parser.add_argument("--force", action="store_true", help="Paksa larian tanpa melalui pintu kebarangkalian rawak.")
    parser.add_argument("--query", type=str, default="", help="Kata kunci carian Unsplash khusus (pilihan).")
    parser.add_argument("--photos", type=int, default=0, choices=[0, 2, 3, 4], help="Bilangan gambar (0=dinamik 2-4, atau 2/3/4).")
    parser.add_argument("--promo-mode", type=str, default="auto", choices=["auto", "organic", "shopee"], help="Mod komen pertama.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"
    cal_ctx = get_dynamic_myt_context()

    should_run, gate_msg = should_execute_unsplash_slot(force_run=(args.force or args.dry_run))
    if not should_run:
        console.print(Panel(f"[bold yellow]⏭️ LANGKAU SESI UNSPLASH:[/bold yellow] {gate_msg}", border_style="yellow"))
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
        lock_token = unsplash_redis.acquire_lock("x19_fb_unsplash_post", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses X19 lain sedang aktif. Menghentikan larian bagi mengelak pertindihan.[/yellow]")
            return

    try:
        coordinator = UnsplashHistoryCoordinator()
        recent_posts = coordinator.get_recent_unsplash_posts(limit=12)
        char_obj = cal_ctx["character"]

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PERSONA AI #4 UNSPLASH GALLERY (X19)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['timestamp_display']}\n"
                f"Watak Hari Ini: {char_obj['label']} ({char_obj['char_id']}) | {gate_msg}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Tarik Maksimum 30 Gambar Unsplash (1 Request) & Pilih 2-4 Gambar Terbaik (X18)
        desired_photos_arg = None if args.photos == 0 else args.photos
        with console.status("[bold cyan]1. Menjana kata kunci AI & menarik 2-4 gambar terbaik Unsplash (X18)...[/bold cyan]"):
            pex_pkg = fetch_and_prepare_unsplash_photos(
                work_dir=WORK_DIR,
                desired_count=desired_photos_arg,
                custom_query=args.query,
                use_ai_keywords=True,
            )
        if len(pex_pkg["photos"]) < MIN_CLEAN_PHOTOS_TARGET:
            raise RuntimeError(f"Hanya {len(pex_pkg['photos'])} gambar Unsplash sah ditemui. Stats: {pex_pkg['stats']}")

        # 2. Mampat & Analisis OCR Stateless (384px, 2 Gambar/Panggilan) + Penggantian Gambar Berwajah
        console.print(
            "[bold cyan]2. Memampat & menganalisis OCR berperingkat 384px + Penapis Wajah Pintar...[/bold cyan]"
        )
        ocr_pkg = analyze_photos_with_smart_face_replacement(
            pex_pkg=pex_pkg,
            work_dir=WORK_DIR,
            dry_run_redis=bool(args.dry_run),
        )
        clean_photos = ocr_pkg["clean_photos"]
        if not clean_photos:
            raise RuntimeError("Tiada gambar bersih tanpa wajah manusia selepas gelung penggantian.")

        # 3. Penjanaan Cerita Berbilang Gambar Anti-Priming + Pembetulan Kendiri + Failsafe
        with console.status("[bold cyan]3. Menjana cerita berbilang gambar Persona AI (Anti-Priming + Redis + Vector)...[/bold cyan]"):
            ok_gen, gen_pkg = generate_curated_unsplash_story(
                story_brief=ocr_pkg["story_brief"],
                topic_category=pex_pkg["category"],
                unsplash_query=pex_pkg["query"],
                photos=clean_photos,
                cal_ctx=cal_ctx,
                recent_posts=recent_posts,
            )
        llm_engine.unload()

        if not ok_gen:
            raise RuntimeError(f"Gagal menjana kapsyen Unsplash sah: {gen_pkg}")

        # 4. Komen Pertama Hibrid (70% Interaksi Santai / 30% Link Shopee 18 Templat)
        is_gaming_eligible = bool(pex_pkg["is_gaming_promo_eligible"] or ocr_pkg["visual_has_gaming_elements"])
        force_mode = None if args.promo_mode == "auto" else args.promo_mode
        comment_pkg = coordinator.decide_and_build_hybrid_comment(
            is_gaming_eligible=is_gaming_eligible,
            topic_hint=f"{pex_pkg['category']} {pex_pkg['query']} {ocr_pkg['story_brief']}",
            recent_posts=recent_posts,
            force_promo_mode=force_mode,
        )

        photographers_str = ", ".join(dict.fromkeys(str(p["photographer_name"]) for p in clean_photos))
        summary_tbl = Table(title="Ringkasan Produksi Galeri Unsplash X19", box=box.ROUNDED, header_style="bold yellow")
        summary_tbl.add_column("Komponen", style="bold white")
        summary_tbl.add_column("Butiran", style="cyan")
        summary_tbl.add_row(
            "Kategori & Unsplash",
            f"{pex_pkg['category']} ('{pex_pkg['query']}' | {pex_pkg.get('keyword_source', '-')}) | {len(clean_photos)} gambar",
        )
        summary_tbl.add_row("Jurugambar", photographers_str)
        summary_tbl.add_row(
            "Penapis Wajah & Ganti",
            f"Ditolak: {len(ocr_pkg['rejected_face_ids'])} | Pusingan ganti: {ocr_pkg['replacement_rounds']}",
        )
        summary_tbl.add_row("Watak & Persona", f"{char_obj['char_id']} ({gen_pkg['persona_ref']})")
        summary_tbl.add_row("Strategi Komen", f"{comment_pkg['comment_mode']} ({comment_pkg['shopee_product_code']})")
        console.print(summary_tbl)

        console.print(
            Panel(
                f"[bold yellow]KAPSYEN UTAMA ({gen_pkg['story_chars']} aksara | Sifar Emoji):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]KOMEN PERTAMA ({comment_pkg['comment_mode']}):[/bold green]\n"
                f"[cyan]{comment_pkg['comment_text']}[/cyan]",
                title="Pratonton Siaran Galeri Unsplash",
                border_style="green",
            )
        )

        # 5. Terbitkan Album Multi-Photo ke Facebook + Komen Pertama
        fb_res = {"publish_mode": "DRY_RUN", "fb_post_id": "DRY_RUN", "fb_comment_id": "DRY_RUN"}
        if not args.dry_run:
            with console.status("[bold cyan]4. Menerbitkan album gambar Unsplash ke Facebook + Komen Pertama...[/bold cyan]"):
                publisher = FacebookMultiPhotoPublisher()
                fb_res = publisher.publish_album_and_comment(
                    photos=clean_photos,
                    caption=gen_pkg["post_caption"],
                    comment_text=comment_pkg["comment_text"],
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT ({fb_res['publish_mode']})![/bold green] "
                f"ID: [bold white]{fb_res['fb_post_id']}[/bold white]"
            )

        post_uid = f"x19_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
        b2_records: List[Dict[str, Any]] = []
        if not args.dry_run:
            b2_records = coordinator.archive_photos_to_b2(clean_photos, post_uid=post_uid)

        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "publish_mode": fb_res["publish_mode"],
            "persona_ref": gen_pkg["persona_ref"],
            "character_id": char_obj["char_id"],
            "pillar_id": f"{char_obj['char_id']}:{pex_pkg['category']}",
            "topic_category": pex_pkg["category"],
            "unsplash_query": pex_pkg["query"],
            "keyword_source": pex_pkg.get("keyword_source", ""),
            "photo_count": len(clean_photos),
            "photographers": photographers_str,
            "rejected_face_ids": ocr_pkg["rejected_face_ids"],
            "replacement_rounds": ocr_pkg["replacement_rounds"],
            "game_title": f"Unsplash ({pex_pkg['category']}: {pex_pkg['query']})",
            "story_bm": gen_pkg["story_bm"],
            "story_chars": gen_pkg["story_chars"],
            "post_caption": gen_pkg["post_caption"],
            "story_hash": gen_pkg["story_hash"],
            "comment_mode": comment_pkg["comment_mode"],
            "shopee_product_code": comment_pkg["shopee_product_code"],
            "shopee_product_name": comment_pkg["shopee_product_name"],
            "shopee_url": comment_pkg["shopee_url"],
            "comment_variant_idx": comment_pkg["comment_variant_idx"],
            "comment_text": comment_pkg["comment_text"],
            "fb_post_id": fb_res["fb_post_id"],
            "fb_comment_id": fb_res["fb_comment_id"],
            "vector_shard": gen_pkg["vector_shard"],
            "llm_metrics": gen_pkg["llm_metrics"],
            "b2_uploaded_media": b2_records,
        }

        if not args.dry_run:
            coordinator.save_all_records(
                record=final_record,
                photos=clean_photos,
                b2_records=b2_records,
            )
            console.print("[bold green]✅ Rekod disimpan ke SQLite (<30MB), Redis 180-hari, Vector, & B2 Proxy.[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
    finally:
        if lock_token:
            unsplash_redis.release_lock("x19_fb_unsplash_post", lock_token)


if __name__ == "__main__":
    main()