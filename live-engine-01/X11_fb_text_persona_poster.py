#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI TEXT-ONLY FB AUTO-POSTER (X11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-01/X11_fb_text_persona_poster.py
#
# FUNGSI UTAMA (EDISI PENALAAN BAHASA & ANTI-HALUSINASI):
# 1. Persona AI (Tanpa Gambar / Tanpa OCR): Lelaki Malaysia berumur 35 tahun
#    yang matang dan arif tentang dunia PlayStation 2 (modchip Matrix vs
#    Non-Matrix, Mod Card FMCB / OpenTuna / Fortuna + Code Breaker, Pendrive /
#    HDD OPL, & nostalgia era 2000-an). Bahasakan diri "admin" atau "min".
# 2. 4 Mood Setting Stabil (Calibrated untuk Text-Only Tanpa Rujukan Gambar):
#    - M1_FAKTA_TEKNIKAL      (temp=0.30, top_p=0.80, top_k=25, repeat_penalty=1.15)
#    - M2_ULASAN_KOLEKTOR    (temp=0.38, top_p=0.84, top_k=30, repeat_penalty=1.16)
#    - M3_SEMBANG_KOMUNITI   (temp=0.45, top_p=0.86, top_k=35, repeat_penalty=1.15)
#    - M4_NOSTALGIA_EKSPRESIF(temp=0.52, top_p=0.88, top_k=40, repeat_penalty=1.16)
# 3. 16 Sudut Topik Berfakta + Sinopsis Sebenar (`ps2_skraper_catalog.db`):
#    - Topik teknikal diberi fakta perkakasan konkrit supaya AI tidak mereka-reka.
#    - Topik game hanya menarik tajuk yang mempunyai sinopsis rasmi > 100 aksara.
# 4. Komen Pertama Automatik (50 Variasi Templat Siap Emoji Cantik) + 10 Link
#    Shopee bergilir dari `data/ps2_shopee_products.db` + arkib B2 (X03).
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
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS DARI live-engine-01 (X01 - X06 | TANPA OCR X07)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
for p in [CURRENT_DIR, PROJECT_ROOT]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

cfg: Any = importlib.import_module("X01_config")
_ledger_mod: Any = importlib.import_module("X02_sqlite_ledger")
_b2_mod: Any = importlib.import_module("X03_b2_proxy_client")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")

ledger_db: Any = getattr(_ledger_mod, "ledger_db")
b2_proxy: Any = getattr(_b2_mod, "b2_proxy")
redis_sharded: Any = getattr(_redis_mod, "redis_sharded")
vector_sharded: Any = getattr(_vector_mod, "vector_sharded")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
clean_and_scrub_bm_story: Any = getattr(_llm_mod, "clean_and_scrub_bm_story")
validate_story_quality: Any = getattr(_llm_mod, "validate_story_quality")


# ==============================================================================
# [BAHAGIAN TUNING MANUAL X11 - PENALAAN BAHASA MALAYSIA & STATELESS]
# ==============================================================================
STORY_MIN_CHARS: int = int(os.getenv("PS2N_X11_MIN_CHARS", "500"))
STORY_MAX_CHARS: int = int(os.getenv("PS2N_X11_MAX_CHARS", "650"))
STORY_SOFT_TRIM: int = int(os.getenv("PS2N_X11_TRIM_CHARS", "642"))
STORY_MAX_TOKENS: int = int(os.getenv("PS2N_X11_MAX_TOKENS", "360"))

# Ambang Jarak Masa Penapis Semantik Vector & Redis
EXACT_MATCH_THRESHOLD: float = 1.0
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_MATCH_THRESHOLD: float = 0.90
SIMILAR_COOLDOWN_DAYS: int = 5

# Laluan Fail Data Tempatan
DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
GAMES_DB_PATH: Path = DATA_DIR / "ps2_games_catalog.db"
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
TEXT_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_text_posts_history.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "x11_last_text_post.json"
# ==============================================================================

MYT = timezone(timedelta(hours=8))


# ==============================================================================
# 1. KESEDARAN KALENDAR & TARIKH ISTIMEWA MALAYSIA (TANPA SUNTIKAN CUACA)
# ==============================================================================
FIXED_SPECIAL_DATES_MY: Dict[Tuple[int, int], str] = {
    (1, 1): "Sambutan Tahun Baru — permulaan tahun baharu dengan semangat mengemas sudut hiburan retro di rumah.",
    (3, 4): "Tarikh Bersejarah PlayStation 2 (4 Mac 2000) — ulang tahun pelancaran rasmi konsol PS2 di Jepun.",
    (5, 1): "Hari Pekerja (1 Mei) — cuti umum untuk warga bekerja berehat di rumah sambil melayan hobi klasik.",
    (5, 16): "Hari Guru (16 Mei) — mengimbau kenangan zaman sekolah tahun 2000-an.",
    (8, 31): "Hari Kebangsaan / Merdeka (31 Ogos) — cuti umum santai bersama rakan dan keluarga di Malaysia.",
    (9, 16): "Hari Malaysia (16 September) — meraikan komuniti peminat retro di seluruh Malaysia.",
    (10, 26): "Tarikh Pelancaran PS2 Amerika Utara (26 Oktober 2000) — detik bermulanya fenomena global PlayStation 2.",
    (12, 25): "Cuti Umum Hari Krismas & musim percutian hujung tahun di Malaysia.",
}


def get_rich_myt_calendar_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]

    day_name = days_bm[now.weekday()]
    month_name = months_bm[now.month - 1]
    week_of_month = ((now.day - 1) // 7) + 1
    iso_week = now.isocalendar()[1]
    is_weekend = now.weekday() >= 5 or (now.weekday() == 4 and now.hour >= 17)

    hour = now.hour
    minute = now.minute

    if 5 <= hour < 12:
        period = "Pagi"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
    elif 15 <= hour < 19:
        period = "Petang"
    else:
        period = "Malam"

    special_occasion = FIXED_SPECIAL_DATES_MY.get((now.month, now.day), "")
    if not special_occasion:
        if is_weekend:
            special_occasion = "Hujung minggu — masa santai di rumah bersama keluarga atau melayan koleksi konsol retro."
        else:
            special_occasion = "Perkongsian santai dan info berguna untuk komuniti peminat PlayStation 2 di Malaysia."

    full_timestamp = (
        f"{day_name}, {now.day} {month_name} {now.year} | "
        f"Jam {hour:02d}:{minute:02d} ({now.strftime('%I:%M %p')} MYT)"
    )

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": day_name,
        "day_num": now.day,
        "month_name": month_name,
        "year": now.year,
        "hour": hour,
        "minute": minute,
        "week_of_month": week_of_month,
        "iso_week": iso_week,
        "period": period,
        "special_occasion": special_occasion,
        "full_timestamp": full_timestamp,
    }


# ==============================================================================
# 2. EMPAT (4) MOOD SETTING STABIL (CALIBRATED UNTUK TEXT-ONLY)
# ==============================================================================
TEXT_PERSONA_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Ilmu Perkakasan Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya penerangan yang jelas, padat dengan fakta, dan mudah difahami pemilik PS2 di Malaysia. "
            "Huraikan fungsi perkakasan atau tip penjagaan konsol secara terus terang tanpa bunga bahasa berlebihan."
        ),
    },
    {
        "mood_id": "M2_ULASAN_KOLEKTOR",
        "label": "Mood 2 :: Ulasan Kolektor Retro Seimbang",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya perkongsian seorang pengumpul konsol PlayStation 2 berusia 35 tahun di Malaysia. "
            "Terangkan kelebihan menyimpan koleksi game klasik dalam pendrive atau hardisk supaya konsol "
            "lama kekal terjaga dan senang dimainkan bila-bila masa."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai & Soalan Komuniti",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya sembang mesra macam abang kedai game yang suka bertanya khabar komuniti. "
            "Tutup perenggan terakhir dengan satu soalan santai yang mengajak pembaca berkongsi "
            "pengalaman mereka di ruangan komen."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Nostalgia Era 2000-an Hidup",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Gaya penceritaan yang menggamit kenangan lepak main PS2 bersama kawan-kawan atau adik-beradik "
            "di ruang tamu pada era 2000-an, dengan ayat Bahasa Melayu Malaysia yang kemas dan semula jadi."
        ),
    },
]


# ==============================================================================
# 3. ENAM BELAS (16) SUDUT TOPIK BERFAKTA (DENGAN GROUNDING KONKRIT)
# ==============================================================================
PERSONA_TOPIC_PILLARS: List[Dict[str, Any]] = [
    {
        "pillar_id": "GAME_NOSTALGIA",
        "label": "Kisah & Sinopsis Judul Game PS2",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": True,
        "facts": (
            "Fakta 1: Ramai pemilik PS2 lama kini menghidupkan semula tajuk klasik kegemaran mereka melalui pendrive atau hardisk USB.\n"
            "Fakta 2: Main melalui storan USB mengelakkan masalah cakera calar atau skrin tersekat semasa loading."
        ),
    },
    {
        "pillar_id": "MATRIX_VS_NON_MATRIX",
        "label": "Ilmu Teknikal Modchip Matrix vs PS2 Standard",
        "preferred_compat": "MATRIX_ONLY",
        "use_game": False,
        "facts": (
            "Fakta 1: Konsol PS2 yang dipasang cip Matrix akan memaparkan logo Matrix ketika dihidupkan dan menyokong tetapan boot MASS.\n"
            "Fakta 2: Untuk PS2 Matrix, pendrive atau hardisk berisi sistem OPL boleh terus dicucuk pada port USB tanpa memerlukan Mod Card tambahan.\n"
            "Fakta 3: Bagi PS2 standard tanpa cip Matrix, pemilik hanya perlu menambah Mod Card (FMCB atau OpenTuna) di slot kad memori untuk melancarkan game USB."
        ),
    },
    {
        "pillar_id": "MODCARD_FMCB_OPENTUNA",
        "label": "Penyelamat PS2 Lens Rosak: FMCB, OpenTuna & Fortuna",
        "preferred_compat": "NON_MATRIX_OPL_SET",
        "use_game": False,
        "facts": (
            "Fakta 1: Masalah paling biasa pada konsol PS2 lama ialah lens optik yang sudah lemah dan gagal membaca cakera DVD.\n"
            "Fakta 2: Pemilik tidak perlu membuang konsol atau membuka skru perkakasan; cukup menggunakan Mod Card FMCB (untuk PS2 Fat) atau OpenTuna/Fortuna (untuk PS2 Slim).\n"
            "Fakta 3: Mod Card ini membolehkan PS2 melancarkan menu OPL terus daripada pendrive USB dengan pantas dan selamat."
        ),
    },
    {
        "pillar_id": "MEMORY_CARD_CHEATS",
        "label": "Nostalgia Memory Card 8MB & Code Breaker",
        "preferred_compat": "MOD_CARD_ONLY",
        "use_game": False,
        "facts": (
            "Fakta 1: Pada era 2000-an, Memory Card 8MB sangat berharga untuk menyimpan fail kemajuan misi permainan PS2.\n"
            "Fakta 2: Ramai pemain juga menggunakan cakera Code Breaker untuk membuka watak rahsia atau menambah nyawa dalam misi sukar.\n"
            "Fakta 3: Kini, fungsi OPL dan Code Breaker sudah siap terbina dalam satu Mod Card moden tanpa perlu bertukar-tukar cakera lagi."
        ),
    },
    {
        "pillar_id": "HARDWARE_EMOTION_ENGINE",
        "label": "Kehebatan Perkakasan PS2 & Emotion Engine",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: PlayStation 2 kekal sebagai konsol permainan video terlaris sepanjang zaman dengan lebih 155 juta unit terjual di seluruh dunia.\n"
            "Fakta 2: Cip pemprosesan Emotion Engine pada PS2 terkenal dengan ketahanannya sehingga banyak unit dari awal tahun 2000-an masih berfungsi elok hari ini.\n"
            "Fakta 3: Menggantikan bacaan cakera dengan storan USB membantu memanjangkan lagi jangka hayat konsol legenda ini."
        ),
    },
    {
        "pillar_id": "KEDAI_GAME_SEWA_RM2",
        "label": "Memori Kedai Game Sewa Sejam RM2 Zaman Sekolah",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Pada awal tahun 2000-an, kedai game yang menyewakan PS2 pada kadar RM2 sejam menjadi tempat tumpuan pelajar selepas tamat waktu sekolah.\n"
            "Fakta 2: Pemain sering berkongsi masa dan mencatat kod butang penting di atas kertas supaya tidak membazir masa sewaan.\n"
            "Fakta 3: Hari ini, semua koleksi permainan zaman itu boleh dimainkan semula di ruang tamu rumah sendiri menggunakan pendrive Plug & Play."
        ),
    },
    {
        "pillar_id": "MULTIPLAYER_RUANG_TAMU",
        "label": "Meriahnya Lepak Multiplayer 2-Player di Ruang Tamu",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Kelebihan utama PlayStation 2 ialah keseronokan bermain berdua secara bersemuka menggunakan dua alat kawalan DualShock 2 pada satu skrin TV.\n"
            "Fakta 2: Tanpa memerlukan sambungan internet atau langganan dalam talian, pemain boleh terus bertarung atau bekerjasama menghabiskan misi.\n"
            "Fakta 3: Suasana riuh-rendah bersama adik-beradik dan rakan di ruang tamu menjadikan PS2 sentiasa dirindui."
        ),
    },
    {
        "pillar_id": "PS2_FAT_VS_SLIM",
        "label": "Perbandingan Klasik PS2 Fat (Tebal) vs PS2 Slim (Nipis)",
        "preferred_compat": "NON_MATRIX_OPL_SET",
        "use_game": False,
        "facts": (
            "Fakta 1: Model PS2 Fat (siri SCPH-30000 dan SCPH-50000) digemari kerana reka bentuknya yang teguh dan mempunyai ruang Expansion Bay di bahagian belakang.\n"
            "Fakta 2: Model PS2 Slim (siri SCPH-70000 dan SCPH-90000) pula jauh lebih nipis, ringan, dan senyap apabila dihidupkan.\n"
            "Fakta 3: Kedua-dua model PS2 Fat dan Slim menyokong permainan melalui port USB OPL apabila dipadankan dengan tetapan yang sesuai."
        ),
    },
    {
        "pillar_id": "BUNYI_BOOT_SKRIN_MERAH",
        "label": "Debaran Bunyi Boot PS2 & Skrin Merah RSOD",
        "preferred_compat": "MOD_CARD_ONLY",
        "use_game": False,
        "facts": (
            "Fakta 1: Bunyi permulaan (boot sound) PlayStation 2 dengan menara kristal biru merupakan antara bunyi paling ikonik dalam sejarah permainan video.\n"
            "Fakta 2: Namun, pemain zaman cakera sering berdebar takut melihat skrin merah amaran (Red Screen of Death) akibat disk calar atau lens kotor.\n"
            "Fakta 3: Dengan sistem OPL moden melalui pendrive USB, permainan terus dimuatkan dengan lancar tanpa lagi berdepan masalah cakera gagal dibaca."
        ),
    },
    {
        "pillar_id": "BUKU_NOTA_CHEAT_KOD",
        "label": "Zaman Buku Latihan Penuh Kod Cheat & Panduan Misi",
        "preferred_compat": "MOD_CARD_ONLY",
        "use_game": False,
        "facts": (
            "Fakta 1: Sebelum zaman telefon pintar, pemain PS2 menyimpan buku latihan khas yang penuh dengan tulisan tangan kod butang rahsia.\n"
            "Fakta 2: Kertas kod cheat sering dilipat dan disimpan kemas di dalam kotak cakera atau bersebelahan konsol supaya mudah dirujuk.\n"
            "Fakta 3: Hari ini, sistem Mod Card OPL turut menyertakan perisian Code Breaker bagi memudahkan pemain mengaktifkan kod bantuan secara terus."
        ),
    },
    {
        "pillar_id": "SOALAN_KOMUNITI_PILIHAN",
        "label": "Topik Sembang & Undian Komuniti PS2 Malaysia",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Setiap peminat PlayStation 2 di Malaysia mempunyai tajuk permainan pertama yang memperkenalkan mereka kepada konsol ini.\n"
            "Fakta 2: Ada yang meminati permainan bola sepak, perlumbaan kereta, pertarungan arked, dan ada juga yang gemar permainan pengembaraan dunia terbuka.\n"
            "Fakta 3: Kini kesemua genre kegemaran itu boleh digabungkan dalam satu pendrive atau cakera keras mengikut pilihan sendiri."
        ),
    },
    {
        "pillar_id": "PENJAGAAN_KONSOL_RETRO",
        "label": "Tip Penjagaan Konsol PS2 & DualShock 2 Supaya Awet",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Simpan konsol PS2 di tempat yang kering, mempunyai pengudaraan baik, dan jauh daripada habuk tebal agar kipas penyejuk berfungsi lancar.\n"
            "Fakta 2: Elakkan menggulung kabel alat kawalan DualShock 2 terlalu ketat pada badan kontroler supaya wayar dalaman tidak mudah putus.\n"
            "Fakta 3: Menggunakan pendrive USB untuk bermain game mengurangkan haba dan kehausan mekanikal pada bahagian pemacu cakera."
        ),
    },
    {
        "pillar_id": "KOLEKSI_BOLA_SEPAK_KLASIK",
        "label": "Nostalgia Malam Liga Bola Sepak Klasik PS2",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Permainan bola sepak era PS2 seperti siri Winning Eleven dan Pro Evolution Soccer menjadi acara wajib setiap kali rakan berkumpul.\n"
            "Fakta 2: Pemain sanggup menghabiskan masa menyusun formasi, memilih pemain utama, dan mengadakan kejohanan liga mini sesama sendiri.\n"
            "Fakta 3: Keseronokan permainan bola sepak klasik ini masih kekal terasa apabila dimainkan semula menggunakan DualShock 2 di TV rumah."
        ),
    },
    {
        "pillar_id": "GAME_OPEN_WORLD_PETA_LUAS",
        "label": "Terpesona dengan Dunia Terbuka (Open World) Era PS2",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": True,
        "facts": (
            "Fakta 1: Era PlayStation 2 mempopularkan permainan dunia terbuka (open world) dengan peta bandar yang luas dan kebebasan meneroka.\n"
            "Fakta 2: Storan pendrive atau hardisk USB membolehkan permainan bersaiz besar dimuatkan dengan lebih stabil tanpa sangkut."
        ),
    },
    {
        "pillar_id": "KELEBIHAN_USB_OPL_MODEN",
        "label": "Evolusi Main Game PS2 Guna Pendrive & Hardisk OPL",
        "preferred_compat": "MATRIX_ONLY",
        "use_game": False,
        "facts": (
            "Fakta 1: Antara muka Open PS2 Loader (OPL) memaparkan senarai permainan lengkap bersama kulit kotak (box art) yang kemas di skrin TV.\n"
            "Fakta 2: Satu pemacu USB 64GB hingga 500GB mampu memuatkan antara 10 hingga 170 judul permainan PS2 dalam satu tempat.\n"
            "Fakta 3: Pengguna hanya perlu cucuk pemacu USB pada port konsol dan terus memilih permainan yang ingin dimainkan."
        ),
    },
    {
        "pillar_id": "WARISAN_GENERASI_BARU",
        "label": "Mengenalkan Game Klasik PS2 kepada Anak & Generasi Muda",
        "preferred_compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Fakta 1: Ramai peminat PS2 yang kini berusia 30-an menghidupkan semula konsol lama mereka untuk dikongsi bersama anak-anak di rumah.\n"
            "Fakta 2: Permainan PS2 bersifat luar talian (offline), bebas iklan pop-up, dan mudah dikawal menggunakan butang fizikal DualShock 2.\n"
            "Fakta 3: Dengan set pendrive siap game, ibu bapa boleh memilih sendiri senarai permainan mesra keluarga untuk dilayan bersama."
        ),
    },
]


# ==============================================================================
# 4. LIMA PULUH (50) VARIASI TEMPLAT KOMEN PROMOSI SHOPEE SIAP EMOJI CANTIK
# ==============================================================================
COMMENT_VARIATIONS_50: List[str] = [
    "🎮 Rindu nak layan semula game klasik PS2 kat rumah tanpa pening kepala CD calar? Tekan link Shopee di bawah untuk tengok pilihan siap isi game:\n👉 {url}",
    "🕹️ Untuk geng yang masih simpan konsol PS2 lama dalam almari, jom hidupkan balik nostalgia zaman sekolah! Klik link ni untuk semak kesesuaian konsol korang:\n👉 {url}",
    "💾 Konsol PS2 kat rumah lens dah tak baca disk? Jangan simpan dalam stor dulu, tekan link kat bawah ni untuk tengok penyelesaian Plug & Play:\n👉 {url}",
    "🔥 Nak pilih sendiri senarai game PS2 kegemaran zaman dulu terus masuk pendrive atau hardisk? Boleh terus klik link Shopee kat sini geng:\n👉 {url}",
    "⚡ Senang kerja zaman sekarang, cucuk je terus boleh layan game klasik PS2 dengan lancar! Tekan pautan di bawah untuk tengok butiran penuh:\n👉 {url}",
    "🎯 Khas untuk peminat retro PS2 di Malaysia! Kalau nak tengok pakej pendrive, hardisk atau mod card yang padan dengan model PS2 korang, klik sini:\n👉 {url}",
    "📀 Dah penat tiup disk PS2 tapi masih sangkut kat skrin loading? Jom beralih ke sistem USB yang lebih stabil, tekan link di bawah sekarang:\n👉 {url}",
    "🏆 Ramai geng 30-an dah hidupkan balik PS2 lama masing-masing kat rumah! Nak tahu macam mana nak mula? Tekan link Shopee kat bawah ni:\n👉 {url}",
    "✨ Satu-satunya cara paling selamat untuk main game PS2 tanpa perlu ubah suai dalaman konsol. Klik pautan di bawah untuk semak pilihan kapasiti:\n👉 {url}",
    "🚀 Nak marathon game klasik PS2 hujung minggu ni dengan member atau anak-anak? Tekan link kat bawah untuk pilih koleksi game korang:\n👉 {url}",
    "🛡️ Pastikan korang pilih versi yang ngam dengan model PS2 Fat atau Slim kat rumah. Tekan link Shopee kat bawah untuk baca info lengkap:\n👉 {url}",
    "🎲 Dari game aksi sampai game bola legend zaman 2000-an, semua boleh susun ikut citarasa sendiri! Klik pautan di bawah untuk tengok katalog:\n👉 {url}",
    "💡 Tip mudah dari min: guna storan USB siap sistem OPL supaya laser PS2 tak terbeban. Tekan link di bawah untuk tengok set yang tersedia:\n👉 {url}",
    "🎉 Mengimbau kenangan zaman lepak kedai game dulu memang tak pernah jemu! Kalau nak rasa semula suasana tu kat rumah, klik link kat sini:\n👉 {url}",
    "🔧 Tak kira PS2 jenis Matrix atau standard, ada penyelesaian mudah untuk terus main dari USB. Tekan link Shopee di bawah untuk semak:\n👉 {url}",
    "📲 Boleh terus pilih tajuk game pilihan korang lepas buat pesanan! Tekan pautan rasmi di bawah untuk lihat senarai penuh:\n👉 {url}",
    "🌟 Hidupkan semula bunyi boot ikonik PS2 kat TV ruang tamu sekarang! Klik link di bawah untuk tengok kelengkapan PS2 yang siap sedia:\n👉 {url}",
    "🏁 Jangan biarkan konsol legenda PS2 tersadai berhabuk! Tekan link kat bawah ni untuk tengok pakej plug and play yang sesuai untuk korang:\n👉 {url}",
    "📦 Penghantaran pantas dari Malaysia & dibungkus kemas dengan bubble wrap! Klik pautan di bawah untuk tengok pakej PS2 pilihan:\n👉 {url}",
    "🎁 Nak buat kejutan untuk suami, abang, atau member kaki game PS2? Hadiahkan set PS2 siap game ni—klik link Shopee di bawah:\n👉 {url}",
    "📺 Kalau ada TV lama atau monitor kat rumah, terus sambung PS2 guna set siap game ni memang puas hati. Tengok pilihan penuh kat link bawah:\n👉 {url}",
    "🧩 Susah nak cari CD game lama yang elok sekarang? Simpan je dalam pendrive atau hardisk siap susun ikut tajuk. Klik sini untuk semak:\n👉 {url}",
    "👾 Nak bagi anak-anak rasa pengalaman game zaman kita membesar dulu? Set PS2 plug and play ni memang senang nak guna, tekan link bawah:\n👉 {url}",
    "💎 Khazanah game era PlayStation 2 memang rugi kalau tak disimpan kemas! Tekan link Shopee di bawah untuk tempah storan siap game:\n👉 {url}",
    "🕹️ Tak perlu setting rumit—terima barang terus cucuk kat port USB PS2 dan main! Semak pilihan kapasiti di pautan bawah:\n👉 {url}",
    "🔥 Mood nostalgia PS2 dah datang balik kan? Jom hidupkan semula konsol kesayangan korang dengan pakej lengkap kat sini:\n👉 {url}",
    "💾 Risau save data game hilang tengah jalan? Lengkapkan setup PS2 anda dengan kad memori & storan game yang diuji stabil di sini:\n👉 {url}",
    "⚡ Jimat masa & jimat kos! Satu pendrive atau hardisk dah cukup untuk muatkan puluhan hingga ratusan tajuk popular PS2:\n👉 {url}",
    "🎮 Dulu kena sewa kat kedai game sejam dua je, sekarang boleh layan game PS2 puas-puas kat ruang tamu! Klik link di bawah:\n👉 {url}",
    "🛡️ Setiap unit storan & mod card kami uji satu per satu sebelum pos supaya anda tinggal cucuk dan terus main:\n👉 {url}",
    "🚀 Dari PS2 Fat tebal sampai ke PS2 Slim nipis, semuanya boleh main game melalui USB dengan set yang tepat! Semak di sini:\n👉 {url}",
    "🎯 Nak kumpul balik semua siri game ikonik PlayStation 2 dalam satu tempat? Pilih kapasiti ikut bajet anda kat Shopee:\n👉 {url}",
    "📺 Hidupkan suasana kedai game zaman 2000-an terus di rumah anda! Klik pautan Shopee di bawah untuk lihat senarai pakej:\n👉 {url}",
    "✨ Menu OPL tersusun kemas, loading pantas, dan tak perlu risau cakera calar lagi! Tekan link di bawah untuk tempahan:\n👉 {url}",
    "🕹️ Jangan simpan konsol PS2 lama dalam kotak lama-lama! Keluarkan balik dan layan game kegemaran guna set ini:\n👉 {url}",
    "💡 Tak pasti konsol PS2 korang jenis Matrix atau standard? Klik pautan di bawah untuk baca panduan ringkas & pilih set tepat:\n👉 {url}",
    "🔥 Antara set paling laris dicari geng retro Malaysia! Klik link Shopee di bawah untuk tengok pilihan 32GB hingga 500GB:\n👉 {url}",
    "🎲 Boleh campur game aksi, fighting, RPG, lumba kereta & sukan dalam satu pendrive atau hardisk! Usha pakejnya di sini:\n👉 {url}",
    "📲 Ada senarai game idaman zaman sekolah dulu? Klik pautan Shopee di bawah dan terus request tajuk pilihan korang:\n👉 {url}",
    "🏆 Pilihan ramai peminat konsol klasik di seluruh Malaysia! Tekan link di bawah untuk semak stok terkini kedai kami:\n👉 {url}",
    "👾 Nostalgia zaman lepak dengan kawan-kawan kini kembali di hujung jari! Dapatkan set game PS2 siap pasang di sini:\n👉 {url}",
    "💾 Dah ada pendrive sendiri tapi perlukan Mod Card FMCB / OpenTuna siap Code Breaker (cheat)? Klik pautan ini geng:\n👉 {url}",
    "⚡ Plug, Play & terus mengimbau memori zaman 2000-an! Tengok tawaran terkini kelengkapan PS2 di Shopee kami:\n👉 {url}",
    "🎮 Satu pendrive penuh dengan kenangan zaman sekolah! Klik link Shopee di bawah untuk pilih kapasiti yang sesuai:\n👉 {url}",
    "🔧 Penyelesaian paling praktikal bila optik laser PS2 dah uzur—terus main melalui port USB tanpa buka skru konsol:\n👉 {url}",
    "🌟 Kualiti storan gred terbaik supaya permainan berjalan lancar tanpa sangkut di tengah misi! Semak butiran di sini:\n👉 {url}",
    "🏁 Jom sambung semula misi yang belum sempat habis zaman dulu! Klik pautan Shopee di bawah untuk tengok set tersedia:\n👉 {url}",
    "📺 Pasang balik DualShock 2 dan rasai semula kepuasan bermain game klasik PS2 di TV rumah! Klik link ini:\n👉 {url}",
    "🛒 Tekan pautan rasmi kedai Shopee kami di bawah untuk melihat kesemua pakej game & aksesori PlayStation 2:\n👉 {url}",
    "👏 Terima kasih sokong komuniti PS2 Retro Nostalgia! Yang nak tambah koleksi game PS2 boleh terus klik sini:\n👉 {url}",
]

# Penapis perkataan Indonesia & kesilapan ejaan biasa supaya kekal 100% Bahasa Melayu Malaysia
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
    (r"\brusak\b", "rosak"),
    (r"\bkendor\b", "perlahan"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\bkesian\b", "teruja"),
]

# Frasa halusinasi / pelik yang wajib ditolak jika muncul
HALLUCINATION_BLOCK_PATTERNS: Tuple[str, ...] = (
    r"\bpayung\b",
    r"\bletupan\b",
    r"\blensa\s+lcd\b",
    r"\bletar\b",
    r"\bcakara\b",
    r"\btangan\s+manusia\b",
    r"\blangit\s+malam\b",
    r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)\b",
    r"\b(pagi|petang|malam|tengah\s+malam)\s+(ni|ini|tadi)\b",
)


# ==============================================================================
# 5. PENGURUS DATA: KATALOG GAME PS2, PRODUK SHOPEE & SEJARAH ANTI-DUPLIKASI
# ==============================================================================
class PS2DataCoordinator:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self._init_history_db()

    def _init_history_db(self) -> None:
        conn = sqlite3.connect(str(TEXT_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS text_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    pillar_id TEXT NOT NULL,
                    mood_id TEXT DEFAULT '',
                    game_title TEXT NOT NULL,
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    shopee_product_code TEXT NOT NULL,
                    shopee_url TEXT NOT NULL,
                    comment_variant_idx INTEGER NOT NULL,
                    comment_text TEXT NOT NULL,
                    fb_post_id TEXT DEFAULT '',
                    fb_comment_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            existing_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(text_post_history)").fetchall()
            }
            if "mood_id" not in existing_cols:
                conn.execute("ALTER TABLE text_post_history ADD COLUMN mood_id TEXT DEFAULT ''")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_tph_epoch ON text_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tph_hash ON text_post_history(story_hash)")
            conn.commit()
        finally:
            conn.close()

    def get_recent_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen_hashes = set()

        for stream_name in ("text", "global"):
            try:
                redis_items = redis_sharded.get_rolling_history(stream=stream_name, limit=limit)
                for obj in redis_items:
                    if isinstance(obj, dict):
                        h = obj.get("story_hash", "")
                        if h and h not in seen_hashes:
                            seen_hashes.add(h)
                            records.append(obj)
            except Exception:
                pass

        if TEXT_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(TEXT_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT posted_at_iso, posted_epoch, persona_ref, pillar_id, mood_id,
                           game_title, story_bm, story_hash, shopee_product_code,
                           shopee_url, comment_variant_idx
                    FROM text_post_history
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

    def pick_grounded_game_from_catalog(
        self,
        recent_posts: List[Dict[str, Any]],
        forced_title: str = "",
        open_world_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Hanya memilih game yang mempunyai SINOPSIS SEBENAR (> 100 aksara) daripada
        `ps2_skraper_catalog.db` supaya AI berpandukan fakta rasmi tanpa meneka.
        """
        recent_games = {str(p.get("game_title", "")).strip().lower() for p in recent_posts[:12]}
        pool: List[Dict[str, Any]] = []

        if SKRAPER_DB_PATH.exists():
            s_conn = sqlite3.connect(str(SKRAPER_DB_PATH))
            s_conn.row_factory = sqlite3.Row
            try:
                if forced_title.strip():
                    row = s_conn.execute(
                        """
                        SELECT title, genre, release_year, developer, synopsis_en
                        FROM skraper_games
                        WHERE LOWER(title) LIKE ? AND LENGTH(TRIM(synopsis_en)) >= 80
                        LIMIT 1
                        """,
                        (f"%{forced_title.strip().lower()}%",),
                    ).fetchone()
                    if row:
                        sd = dict(row)
                        return {
                            "title": sd["title"],
                            "genre": sd.get("genre") or "Retro PS2",
                            "release_year": sd.get("release_year") or "Era PS2",
                            "developer": sd.get("developer") or "",
                            "synopsis": str(sd.get("synopsis_en") or "")[:500],
                        }

                where_extra = "AND LOWER(genre) LIKE '%adventure%'" if open_world_only else ""
                s_rows = s_conn.execute(
                    f"""
                    SELECT title, genre, release_year, developer, synopsis_en
                    FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND LENGTH(TRIM(synopsis_en)) >= 120
                      {where_extra}
                    ORDER BY RANDOM()
                    LIMIT 30
                    """
                ).fetchall()
                for sr in s_rows:
                    sd = dict(sr)
                    pool.append(
                        {
                            "title": sd["title"],
                            "genre": sd.get("genre") or "Retro PS2",
                            "release_year": sd.get("release_year") or "Era PS2",
                            "developer": sd.get("developer") or "",
                            "synopsis": str(sd.get("synopsis_en") or "")[:500],
                        }
                    )
            except Exception:
                pass
            finally:
                s_conn.close()

        if pool:
            fresh = [g for g in pool if str(g["title"]).strip().lower() not in recent_games]
            return random.choice(fresh if fresh else pool)

        fallback_classics = [
            {
                "title": "Grand Theft Auto: San Andreas",
                "genre": "Action-Adventure",
                "release_year": "2004",
                "developer": "Rockstar North",
                "synopsis": "Carl Johnson (CJ) returns to Los Santos in the early 90s to save his family and take control of the streets across three major cities in San Andreas.",
            },
            {
                "title": "Need for Speed: Most Wanted",
                "genre": "Racing",
                "release_year": "2005",
                "developer": "EA Black Box",
                "synopsis": "Players compete in illegal street races and evade intense police pursuits in Rockport City to defeat the 15 racers on the Blacklist and reclaim their BMW M3 GTR.",
            },
            {
                "title": "God of War II",
                "genre": "Action-Adventure",
                "release_year": "2007",
                "developer": "Santa Monica Studio",
                "synopsis": "Betrayed by Zeus and stripped of his godly powers, Kratos journeys to the Island of Creation to find the Sisters of Fate and change his destiny.",
            },
            {
                "title": "Resident Evil 4",
                "genre": "Survival Horror",
                "release_year": "2005",
                "developer": "Capcom",
                "synopsis": "Special agent Leon S. Kennedy is sent to a rural village in Spain to rescue the US President's daughter, Ashley Graham, from a mysterious cult.",
            },
            {
                "title": "Bully",
                "genre": "Action-Adventure",
                "release_year": "2006",
                "developer": "Rockstar Vancouver",
                "synopsis": "Teenager Jimmy Hopkins navigates classes, cliques, and campus missions at Bullworth Academy boarding school to restore order among students.",
            },
        ]
        fresh_fb = [g for g in fallback_classics if g["title"].lower() not in recent_games] or fallback_classics
        return random.choice(fresh_fb)

    def pick_rotating_shopee_product(
        self,
        preferred_compat: str,
        recent_posts: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        recent_codes = [str(p.get("shopee_product_code", "")) for p in recent_posts[:5] if p.get("shopee_product_code")]
        recent_urls = [str(p.get("shopee_url", "")) for p in recent_posts[:5] if p.get("shopee_url")]
        last_code = recent_codes[0] if recent_codes else ""
        last_url = recent_urls[0] if recent_urls else ""

        if not SHOPEE_DB_PATH.exists():
            raise FileNotFoundError(f"Fail katalog Shopee tidak ditemui: {SHOPEE_DB_PATH}")

        conn = sqlite3.connect(str(SHOPEE_DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            all_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY times_promoted ASC, id ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        if not all_rows:
            raise RuntimeError("Tiada produk aktif dalam ps2_shopee_products.db.")

        non_repeat_pool = [
            r for r in all_rows
            if r["product_code"] != last_code and r["shopee_url"] != last_url
        ] or all_rows

        fresh_pool = [
            r for r in non_repeat_pool
            if r["product_code"] not in recent_codes[:4] and r["shopee_url"] not in recent_urls[:4]
        ]
        working_pool = fresh_pool if fresh_pool else non_repeat_pool

        compat_matched = [r for r in working_pool if r["compatibility"] == preferred_compat]
        final_pool = compat_matched if compat_matched else working_pool

        by_code = {r["product_code"]: r for r in final_pool}
        picked_code = redis_sharded.pick_least_used_item(
            pool_name="x11_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:4],
        )
        if picked_code and picked_code in by_code:
            return by_code[picked_code]

        return random.choice(final_pool[:2]) if len(final_pool) >= 2 else final_pool[0]

    def build_rotating_first_comment(
        self,
        product: Dict[str, Any],
        recent_posts: List[Dict[str, Any]],
    ) -> Tuple[str, int]:
        used_indices = [
            int(p["comment_variant_idx"])
            for p in recent_posts
            if p.get("comment_variant_idx") is not None
        ]

        total_vars = len(COMMENT_VARIATIONS_50)
        candidate_ids = [f"var_{i:02d}" for i in range(total_vars)]
        exclude_ids = [f"var_{i:02d}" for i in used_indices[:25]]

        picked_var = redis_sharded.pick_least_used_item(
            pool_name="x11_comment_variants",
            candidate_ids=candidate_ids,
            exclude_ids=exclude_ids,
        )
        if picked_var and picked_var.startswith("var_"):
            next_idx = int(picked_var.split("_")[1])
        else:
            avail = [i for i in range(total_vars) if i not in used_indices[:20]] or list(range(total_vars))
            next_idx = random.choice(avail)

        template = COMMENT_VARIATIONS_50[next_idx]
        url = str(product["shopee_url"]).strip()
        compat = str(product.get("compatibility", ""))
        tier = str(product.get("storage_tier", "")).replace("_", " ").title()
        hint = str(product.get("game_count_hint", ""))

        if compat == "MATRIX_ONLY":
            spec_note = f"📌 Khas PS2 Matrix ({tier} | {hint})"
        elif compat == "NON_MATRIX_OPL_SET":
            spec_note = f"📌 Set Lengkap Mod Card FMCB/OpenTuna + {tier} ({hint})"
        elif compat == "MOD_CARD_ONLY":
            spec_note = "📌 Mod Card Sistem OPL + Code Breaker (PS2 Fat & Slim)"
        else:
            spec_note = f"📌 Pilihan Kapasiti {tier} ({hint}) — Boleh pilih game sendiri!"

        comment_body = f"{template.format(url=url)}\n\n{spec_note}"
        return comment_body, next_idx

    def record_published_post(
        self,
        record: Dict[str, Any],
        vec_story_id: str,
        b2_archive: bool = True,
    ) -> None:
        conn = sqlite3.connect(str(TEXT_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT INTO text_post_history (
                    posted_at_iso, posted_epoch, run_env, persona_ref, pillar_id,
                    mood_id, game_title, story_bm, post_caption, story_hash,
                    shopee_product_code, shopee_url, comment_variant_idx,
                    comment_text, fb_post_id, fb_comment_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["persona_ref"],
                    record["pillar_id"],
                    record.get("mood_id", ""),
                    record["game_title"],
                    record["story_bm"],
                    record["post_caption"],
                    record["story_hash"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    record["comment_variant_idx"],
                    record["comment_text"],
                    record["fb_post_id"],
                    record["fb_comment_id"],
                    record["vector_shard"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        if SHOPEE_DB_PATH.exists():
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

        try:
            vec_ok, vec_idx = vector_sharded.upsert_story_vector(
                post_uid=vec_story_id,
                game_title=record["game_title"],
                story_text=record["story_bm"],
                extra_meta={
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                    "game_title": record["game_title"],
                    "pillar_id": record["pillar_id"],
                    "mood_id": record.get("mood_id", ""),
                    "shopee_product_code": record["shopee_product_code"],
                },
            )
            if not vec_ok:
                console.print(f"[yellow]⚠️ Amaran simpan Vector X05 pada Shard #{vec_idx:03d}.[/yellow]")
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector X05: {exc}[/yellow]")

        try:
            redis_sharded.save_published_post(
                post_uid=vec_story_id,
                post_meta={
                    "published_at": record["posted_epoch"],
                    "posted_at_iso": record["posted_at_iso"],
                    "fb_post_id": record["fb_post_id"],
                    "fb_comment_id": record["fb_comment_id"],
                    "game_title": record["game_title"],
                    "pillar_id": record["pillar_id"],
                    "mood_id": record.get("mood_id", ""),
                    "shopee_product_code": record["shopee_product_code"],
                    "shopee_url": record["shopee_url"],
                },
                dedup_fingerprint=record["story_hash"],
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )

            redis_sharded.push_rolling_history(
                record={
                    "post_uid": vec_story_id,
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "persona_ref": record["persona_ref"],
                    "pillar_id": record["pillar_id"],
                    "mood_id": record.get("mood_id", ""),
                    "game_title": record["game_title"],
                    "story_bm": record["story_bm"],
                    "story_hash": record["story_hash"],
                    "shopee_product_code": record["shopee_product_code"],
                    "shopee_url": record["shopee_url"],
                    "comment_variant_idx": record["comment_variant_idx"],
                },
                stream="text",
                max_items=20,
                also_push_global=True,
            )

            redis_sharded.increment_rotation_score("x11_shopee_products", record["shopee_product_code"])
            redis_sharded.increment_rotation_score("x11_comment_variants", f"var_{record['comment_variant_idx']:02d}")
            redis_sharded.increment_rotation_score("x11_topic_pillars", record["pillar_id"])
            if record.get("mood_id"):
                redis_sharded.increment_rotation_score("x11_moods", record["mood_id"])
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Redis X04: {exc}[/yellow]")

        if b2_archive and getattr(cfg, "CF_WORKER_B2_PROXY_STORAGE", ""):
            try:
                month_tag = datetime.now(tz=MYT).strftime("%Y%m")
                tmp_log = TEMP_DIR / f"x11_post_{record['posted_epoch']}.json"
                tmp_log.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")

                sig = inspect.signature(b2_proxy.upload_file)
                params = list(sig.parameters.keys())
                remote_key = f"logs/text_posts/{month_tag}/{tmp_log.name}"
                if "local_path" in params and "remote_path" in params:
                    b2_proxy.upload_file(local_path=str(tmp_log), remote_path=remote_key)
                elif "file_path" in params and "remote_path" in params:
                    b2_proxy.upload_file(file_path=str(tmp_log), remote_path=remote_key)
                else:
                    b2_proxy.upload_file(str(tmp_log), remote_key)
                tmp_log.unlink(missing_ok=True)
            except Exception:
                pass


# ==============================================================================
# 6. PENAPIS ANTI-DUPLIKASI SEMANTIK (60 HARI 100% EXACT / 5 HARI 90% SIMILAR)
# ==============================================================================
def check_semantic_cooldown(
    candidate_story: str,
    game_title: str,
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
            return False, f"Ditolak: Ayat 100% sama pernah dipost {age_days:.1f} hari lalu (had 60 hari).", 0

        prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
        if cand_tokens and prev_tokens:
            jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
            if jaccard >= SIMILAR_MATCH_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                return False, f"Ditolak: Pertindihan kata {jaccard*100:.0f}% dalam tempoh {age_days:.1f} hari (had {SIMILAR_COOLDOWN_DAYS} hari).", 0

    try:
        is_dup, dup_match, vec_shard = vector_sharded.check_semantic_duplicate(
            game_title=game_title,
            candidate_story=candidate_story,
            similarity_threshold=SIMILAR_MATCH_THRESHOLD,
            exact_threshold=EXACT_MATCH_THRESHOLD,
            exact_cooldown_days=EXACT_COOLDOWN_DAYS,
            similar_cooldown_days=SIMILAR_COOLDOWN_DAYS,
            now_epoch=now_epoch,
        )
        if is_dup and isinstance(dup_match, dict):
            reason = dup_match.get("block_reason") or (
                f"Persamaan {float(dup_match.get('score', 0.0))*100:.1f}% dalam tempoh sekatan."
            )
            return False, f"Ditolak Vector (#{vec_shard}): {reason}", vec_shard

        return True, f"Lulus Semantik Vector (Shard #{vec_shard})", vec_shard
    except Exception as exc:
        return True, f"Lulus (Amaran Vector: {exc})", 0


# ==============================================================================
# 7. ENJIN PENJANA STATELESS (1 TUGASAN = 1 PANGGILAN | 4 MOOD STABIL)
# ==============================================================================
def enforce_clean_text_only_rules(text: str, self_ref: str) -> str:
    """Membersihkan teks supaya 100% Bahasa Melayu Malaysia, tanpa emoji & tanpa tag <think>."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(
        r"^(?:kapsyen|cerita|hasil|output|cikgu|tuan|puan|bos|masa siaran[^\n]*)[,\s:!]+",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()

    for pattern, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\baku\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(r"\bsaya\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)

    # Buang sebarang aksara bukan ASCII standard (tiada emoji / simbol pelik dalam kapsyen utama)
    text = re.sub(r"[^\x20-\x7E\n]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def validate_strict_text_only_post(
    story_bm: str,
    full_caption: str,
) -> Tuple[bool, str]:
    ok_base, msg_base = validate_story_quality(story_bm, min_len=STORY_MIN_CHARS, max_len=STORY_MAX_CHARS)
    if not ok_base:
        return False, msg_base

    strict_ascii_re = re.compile(r"^[a-zA-Z0-9\s.,!?'\"\-\(\)/%:;&#]+$")
    if not strict_ascii_re.match(full_caption):
        return False, "Dikesan emoji atau simbol pelik dalam kapsyen utama."

    low_cap = full_caption.lower()
    if "http://" in low_cap or "https://" in low_cap or "shopee" in low_cap:
        return False, "Dikesan pautan atau sebutan Shopee terus dalam hantaran utama."

    for bad_pat in HALLUCINATION_BLOCK_PATTERNS:
        m_bad = re.search(bad_pat, story_bm.lower())
        if m_bad:
            return False, f"Ditolak penapis kualiti bahasa/waktu: '{m_bad.group(0)}'."

    return True, "Lulus"


def _invoke_stateless_single_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = STORY_MAX_TOKENS,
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

    if hasattr(llm_engine, "reset"):
        try:
            llm_engine.reset()
        except Exception:
            pass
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


def generate_admin_text_only_post(
    cal_ctx: Dict[str, Any],
    pillar: Dict[str, Any],
    chosen_mood: Dict[str, Any],
    game_rec: Optional[Dict[str, Any]],
    product_rec: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["admin", "min"])
    topic_label = game_rec["title"] if game_rec else pillar["label"]

    if game_rec:
        fact_block = (
            f"FAKTA RASMI GAME PS2:\n"
            f"- Tajuk: {game_rec['title']} ({game_rec.get('release_year') or 'Era PS2'})\n"
            f"- Genre: {game_rec.get('genre') or 'Retro PS2'}\n"
            f"- Sinopsis Rasmi: {game_rec['synopsis']}\n"
            f"- Fakta Tambahan:\n{pillar['facts']}"
        )
    else:
        fact_block = f"FAKTA KONKRIT TOPIK ({pillar['label']}):\n{pillar['facts']}"

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berumur 35 tahun yang matang, santai, "
        "dan mengendalikan halaman Facebook 'PS2 Retro Nostalgia'. Anda mahir tentang konsol "
        "PlayStation 2 Fat dan Slim, cip Matrix vs PS2 standard, Mod Card (FMCB, OpenTuna, Fortuna, "
        "Code Breaker), serta bermain game PS2 melalui pendrive dan hardisk OPL.\n\n"
        f"MOOD PENULISAN ({chosen_mood['label']}):\n"
        f"{chosen_mood['instruction']}\n\n"
        "CONTOH GAYA AYAT BAHASA MELAYU MALAYSIA YANG BETUL:\n"
        f"\"Ramai geng PS2 masih simpan konsol lama dalam almari sebab lens dah lemah dan susah baca cakera. "
        f"Sebenarnya sayang kalau dibiarkan tersadai, sebab dengan Mod Card FMCB atau OpenTuna terus boleh "
        f"layan ratusan game klasik dari pendrive dengan lancar. {self_ref.capitalize()} sendiri lebih selesa "
        "guna storan USB sebab loading jauh lebih pantas dan tak perlu risau CD calar lagi.\"\n\n"
        "PERATURAN WAJIB (ANTI-HALUSINASI):\n"
        "1. Huraikan HANYA berdasarkan FAKTA KONKRIT yang dibekalkan di bawah. Jangan reka cerita pelik di luar fakta.\n"
        f"2. Bahasakan diri HANYA sebagai '{self_ref}' (DILARANG guna 'aku' atau 'saya') dan sapa pembaca sebagai 'korang' atau 'geng'.\n"
        "3. DILARANG KERAS guna perkataan Indonesia ('ayo', 'bisa', 'banget', 'nggak', 'yuk', 'kalian', 'seru', 'keren', 'rusak', 'anda').\n"
        "4. DILARANG memulakan atau menyebut sapaan waktu seperti 'pagi', 'petang', atau 'malam'.\n"
        "5. Panjang cerita MESTI antara 515 hingga 625 aksara (had mutlak 500–650 aksara), SIFAR emoji, tanpa tajuk "
        "di baris pertama, tanpa harga RM atau pautan URL, dan diakhiri dengan ayat lengkap bertanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"{fact_block}\n\n"
        f"KONTEKS PRODUK KOMEN PERTAMA (selitan halus sahaja, JANGAN sebut link/harga): "
        f"{product_rec['product_name']} ({product_rec['game_count_hint']})\n\n"
        f"Tulis 1 hingga 2 perenggan perkongsian santai Bahasa Melayu Malaysia daripada sudut pandang '{self_ref}' "
        f"berpandukan fakta di atas sepanjang 515 hingga 625 aksara tanpa emoji:"
    )

    last_meta: Dict[str, Any] = {}
    for attempt in range(1, 6):
        inf = _invoke_stateless_single_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=chosen_mood,
            max_tokens=STORY_MAX_TOKENS,
        )

        cleaned = clean_and_scrub_bm_story(inf["raw_text"], max_chars=STORY_SOFT_TRIM)
        cleaned = enforce_clean_text_only_rules(cleaned, self_ref=self_ref)

        slug_tag = re.sub(r"[^a-zA-Z0-9]", "", topic_label)[:22] or "PS2Klasik"
        hashtags = f"#PS2RetroNostalgia #PS2Malaysia #RetroGaming #{slug_tag} #Nostalgia2000an"
        post_caption = f"{cleaned}\n\n{hashtags}"

        ok_format, fmt_msg = validate_strict_text_only_post(cleaned, post_caption)
        if not ok_format:
            last_meta = {
                "attempt": attempt,
                "elapsed_sec": inf["elapsed_sec"],
                "tok_per_sec": inf["tok_per_sec"],
                "story_chars": len(cleaned),
                "status": fmt_msg,
            }
            continue

        ok_sem, sem_msg, vec_shard = check_semantic_cooldown(
            candidate_story=cleaned,
            game_title=topic_label,
            recent_posts=recent_posts,
            now_epoch=cal_ctx["now_epoch"],
        )
        last_meta = {
            "attempt": attempt,
            "elapsed_sec": inf["elapsed_sec"],
            "completion_tokens": inf["completion_tokens"],
            "tok_per_sec": inf["tok_per_sec"],
            "story_chars": len(cleaned),
            "status": sem_msg,
            "vector_shard": vec_shard,
        }

        if ok_sem:
            story_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
            return True, {
                "persona_ref": self_ref,
                "topic_label": topic_label,
                "story_bm": cleaned,
                "story_chars": len(cleaned),
                "post_caption": post_caption,
                "caption_chars": len(post_caption),
                "story_hash": story_hash,
                "vector_shard": vec_shard,
                "metrics": last_meta,
            }

    return False, {"error": "Gagal menjana cerita yang melepasi semakan kualiti/semantik.", "metrics": last_meta}


# ==============================================================================
# 8. PENERBIT FACEBOOK GRAPH API v26.0 (STATUS TEKS SAHAJA + KOMEN PERTAMA)
# ==============================================================================
class FacebookTextOnlyPublisher:
    def __init__(self) -> None:
        self.app_secret: str = getattr(cfg, "PS2N_FB_APP_SECRET", "") or os.getenv("PS2N_FB_APP_SECRET", "")
        self.page_id: str = getattr(cfg, "PS2N_FB_PAGE_ID", "") or os.getenv("PS2N_FB_PAGE_ID", "")
        self.page_token: str = getattr(cfg, "PS2N_FB_PAGE_TOKEN", "") or os.getenv("PS2N_FB_PAGE_TOKEN", "")
        self.graph_ver: str = (
            getattr(cfg, "PS2N_FB_GRAPH_VERSION", "")
            or os.getenv("PS2N_FB_GRAPH_VERSION", "")
            or "v26.0"
        )
        self.base_url: str = f"https://graph.facebook.com/{self.graph_ver}"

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

    def publish_text_post_and_comment(self, post_caption: str, comment_text: str) -> Dict[str, str]:
        feed_url = f"{self.base_url}/{self.page_id}/feed"
        payload = self._auth_params()
        payload["message"] = post_caption

        resp = requests.post(feed_url, data=payload, timeout=35)
        data = resp.json()
        if resp.status_code != 200 or "error" in data:
            raise RuntimeError(f"Gagal menerbitkan status teks FB: {json.dumps(data)}")

        post_id = str(data.get("id", ""))
        if not post_id:
            raise RuntimeError("Meta Graph API tidak memulangkan post_id.")

        time.sleep(2.5)
        comment_url = f"{self.base_url}/{post_id}/comments"
        c_payload = self._auth_params()
        c_payload["message"] = comment_text

        c_resp = requests.post(comment_url, data=c_payload, timeout=30)
        c_data = c_resp.json()
        if c_resp.status_code != 200 or "error" in c_data:
            raise RuntimeError(f"Status berjaya ({post_id}) tetapi gagal hantar komen: {json.dumps(c_data)}")

        return {"post_id": post_id, "comment_id": str(c_data.get("id", ""))}


def main() -> None:
    parser = argparse.ArgumentParser(description="X11: Persona AI Text-Only Facebook Auto-Poster")
    parser.add_argument("--dry-run", action="store_true", help="Uji penjanaan tanpa menerbitkan ke Facebook sebenar.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk game tertentu dari katalog Skraper PS2.")
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood tertentu (M1_FAKTA_TEKNIKAL, M2_ULASAN_KOLEKTOR, M3_SEMBANG_KOMUNITI, M4_NOSTALGIA_EKSPRESIF).",
    )
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = redis_sharded.acquire_lock("x11_fb_text_post", ttl_seconds=360)
        if not lock_token:
            console.print("[bold yellow]⚠️ Proses X11 lain sedang berjalan. Menghentikan larian ini bagi mengelak post berganda.[/bold yellow]")
            return

    try:
        cal_ctx = get_rich_myt_calendar_context()
        coordinator = PS2DataCoordinator()
        recent_posts = coordinator.get_recent_posts(limit=12)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PERSONA AI TEXT-ONLY FB PUBLISHER (X11)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {cal_ctx['full_timestamp']}\n"
                f"Mod AI: Tanpa Gambar/OCR | 1 Tugasan = 1 Panggilan Stateless | 16 Sudut Berfakta[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih 1 daripada 4 Mood Stabil secara rawak (elak ulang mood terakhir)
        last_mood = recent_posts[0].get("mood_id", "") if recent_posts else ""
        if args.mood:
            chosen_mood = next(
                (m for m in TEXT_PERSONA_MOODS if m["mood_id"].lower() == args.mood.strip().lower()),
                random.choice(TEXT_PERSONA_MOODS),
            )
        else:
            avail_moods = [m for m in TEXT_PERSONA_MOODS if m["mood_id"] != last_mood] or TEXT_PERSONA_MOODS
            chosen_mood = random.choice(avail_moods)

        # 2. Pilih 1 daripada 16 Pilar Topik secara bergilir
        last_pillar = recent_posts[0].get("pillar_id", "") if recent_posts else ""
        recent_pillars = [str(p.get("pillar_id", "")) for p in recent_posts[:6] if p.get("pillar_id")]
        if args.game.strip():
            chosen_pillar = PERSONA_TOPIC_PILLARS[0]
        else:
            avail_pillars = [p for p in PERSONA_TOPIC_PILLARS if p["pillar_id"] != last_pillar] or PERSONA_TOPIC_PILLARS
            pillar_by_id = {p["pillar_id"]: p for p in avail_pillars}
            picked_pillar_id = redis_sharded.pick_least_used_item(
                pool_name="x11_topic_pillars",
                candidate_ids=list(pillar_by_id.keys()),
                exclude_ids=recent_pillars[:5],
            )
            chosen_pillar = pillar_by_id.get(picked_pillar_id or "", random.choice(avail_pillars))

        # 3. Tarik sinopsis game sebenar HANYA jika topik ini berfokuskan game
        game_rec: Optional[Dict[str, Any]] = None
        if chosen_pillar.get("use_game") or args.game.strip():
            game_rec = coordinator.pick_grounded_game_from_catalog(
                recent_posts=recent_posts,
                forced_title=args.game,
                open_world_only=(chosen_pillar["pillar_id"] == "GAME_OPEN_WORLD_PETA_LUAS"),
            )

        product_rec = coordinator.pick_rotating_shopee_product(
            preferred_compat=chosen_pillar["preferred_compat"],
            recent_posts=recent_posts,
        )
        comment_text, comment_var_idx = coordinator.build_rotating_first_comment(
            product=product_rec,
            recent_posts=recent_posts,
        )

        mood_params_str = (
            f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']}, "
            f"top_p={chosen_mood['top_p']}, top_k={chosen_mood['top_k']}, "
            f"repeat_penalty={chosen_mood['repeat_penalty']})"
        )
        ref_display = (
            f"{game_rec['title']} ({game_rec.get('release_year') or 'Era PS2'}) [Sinopsis Rasmi]"
            if game_rec
            else "Fakta Teknikal & Nostalgia Konsol PS2 (Tanpa Teka Game)"
        )

        plan_tbl = Table(title="1. Pelan Kandungan Text-Only & Giliran Produk Shopee", box=box.ROUNDED, header_style="bold yellow")
        plan_tbl.add_column("Komponen", style="bold white")
        plan_tbl.add_column("Pilihan Sesi Ini", style="cyan")
        plan_tbl.add_row("Mood Stabil Terpilih", mood_params_str)
        plan_tbl.add_row("Sudut Idea (1/16)", f"{chosen_pillar['label']} ({chosen_pillar['pillar_id']})")
        plan_tbl.add_row("Rujukan Fakta", ref_display)
        plan_tbl.add_row("Produk Shopee (Bergilir)", f"{product_rec['product_code']} | {product_rec['compatibility']} | {product_rec['storage_tier']}")
        plan_tbl.add_row("Pautan Shopee Komen", product_rec["shopee_url"])
        plan_tbl.add_row("Variasi Komen Siap Emoji", f"#{comment_var_idx + 1} daripada {len(COMMENT_VARIATIONS_50)} templat")
        console.print(plan_tbl)

        # 4. Jana Cerita Persona Admin (Stateless 1-Call, 500-650 aksara, 0 emoji)
        with console.status("[bold cyan]Menjana penceritaan Persona Admin (Stateless 1-Call) dengan semakan Vector...[/bold cyan]"):
            ok_gen, gen_pkg = generate_admin_text_only_post(
                cal_ctx=cal_ctx,
                pillar=chosen_pillar,
                chosen_mood=chosen_mood,
                game_rec=game_rec,
                product_rec=product_rec,
                recent_posts=recent_posts,
            )
        llm_engine.unload()

        if not ok_gen:
            console.print(f"[bold red]❌ Gagal menjana hantaran sah: {gen_pkg}[/bold red]")
            sys.exit(1)

        bm = gen_pkg["metrics"]
        console.print(
            Panel(
                f"[bold yellow]KAPSYEN HANTARAN UTAMA FB (Tanpa Gambar | Persona: {gen_pkg['persona_ref']} | "
                f"Cerita: {gen_pkg['story_chars']} aksara | Sifar Emoji):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]KOMEN PERTAMA AUTOMATIK (Variasi #{comment_var_idx + 1}/50 | {product_rec['product_code']}):[/bold green]\n"
                f"[cyan]{comment_text}[/cyan]\n\n"
                f"[dim]Metrik LLM: {bm['elapsed_sec']}s ({bm['tok_per_sec']} tok/s, cubaan #{bm['attempt']}) | {bm['status']}[/dim]",
                title="2. Pratonton Hantaran & Komen Pertama",
                border_style="green",
            )
        )

        # 5. Terbit ke Facebook Page & Hantar Komen Pertama
        fb_res = {"post_id": "DRY_RUN", "comment_id": "DRY_RUN"}
        if not args.dry_run:
            with console.status("[bold cyan]Menerbitkan status teks ke Facebook Page & menghantar komen pertama...[/bold cyan]"):
                publisher = FacebookTextOnlyPublisher()
                fb_res = publisher.publish_text_post_and_comment(
                    post_caption=gen_pkg["post_caption"],
                    comment_text=comment_text,
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE FACEBOOK![/bold green] "
                f"Post ID: [bold white]{fb_res['post_id']}[/bold white] | "
                f"Comment ID: [bold white]{fb_res['comment_id']}[/bold white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Facebook.[/yellow]")

        # 6. Simpan Rekod ke SQLite, Upstash Vector, Upstash Redis & Backblaze B2
        final_record = {
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "pillar_id": chosen_pillar["pillar_id"],
            "mood_id": chosen_mood["mood_id"],
            "mood_params": {
                "temperature": chosen_mood["temperature"],
                "top_p": chosen_mood["top_p"],
                "top_k": chosen_mood["top_k"],
                "repeat_penalty": chosen_mood["repeat_penalty"],
            },
            "game_title": gen_pkg["topic_label"],
            "story_bm": gen_pkg["story_bm"],
            "story_chars": gen_pkg["story_chars"],
            "post_caption": gen_pkg["post_caption"],
            "story_hash": gen_pkg["story_hash"],
            "shopee_product_code": product_rec["product_code"],
            "shopee_product_name": product_rec["product_name"],
            "shopee_url": product_rec["shopee_url"],
            "comment_variant_idx": comment_var_idx,
            "comment_text": comment_text,
            "fb_post_id": fb_res["post_id"],
            "fb_comment_id": fb_res["comment_id"],
            "vector_shard": gen_pkg["vector_shard"],
            "llm_metrics": bm,
        }

        if not args.dry_run:
            vec_id = f"ps2n_x11_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
            coordinator.record_published_post(record=final_record, vec_story_id=vec_id, b2_archive=True)
            console.print("[bold green]✅ Rekod disimpan ke SQLite, Upstash Vector (X05), Upstash Redis (X04), dan Backblaze B2 (X03).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
    finally:
        if lock_token:
            redis_sharded.release_lock("x11_fb_text_post", lock_token)


if __name__ == "__main__":
    main()
