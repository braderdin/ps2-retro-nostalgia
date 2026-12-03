#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - BLUESKY PERSONA & AFFILIATE AUTO-POSTER (B11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B11_bsky_text_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Enjin Penerbitan Bluesky (AT Protocol) Tanpa Media (100% Teks + Thread Hidup)
#    dengan kawalan ketat Unicode Grapheme <= 290 (had protokol <= 300) serta
#    indeks byte UTF-8 Facets tepat untuk pautan URL dan #hashtag.
# 2. Otak Memori Berkembar:
#    - Pangkalan data tempatan `data/ps2_bsky_posts_history.db` untuk mengawal
#      giliran 24 sudut cerita, 14 gaya pembuka ayat, 4 mood penalaan stabil,
#      sinopsis game sebenar (`ps2_skraper_catalog.db`), dan 10 produk Shopee.
#    - Penapis semantik 10-shard `X05_vector_sharded.py` + `X04_redis_sharded.py`
#      supaya gaya dan maksud ayat sentiasa segar (tidak berulang).
# 3. Taburan Kandungan 80% / 20% (Setiap Post Wajib Ada Balasan Pertama Hidup):
#    - 50% PROMO_IN_POST     : Cerita PS2 + Link Shopee di Post Utama + Komen Interaksi.
#    - 30% PROMO_IN_REPLY    : Cerita PS2 di Post Utama + Komen Promosi Link Shopee.
#    - 20% COMMUNITY_NO_LINK : Penceritaan Awam Nostalgia PS2 + Komen Sembang Pembaca.
# ==============================================================================

import argparse
import hashlib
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
# IMPORT MODUL ASAS DARI live-engine-01 (X01, X04, X05, X06 SAHAJA | TANPA B2)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for p in [CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

cfg: Any = importlib.import_module("X01_config")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")

redis_sharded: Any = getattr(_redis_mod, "redis_sharded")
_ledger_obj: Any = getattr(_redis_mod, "ledger_db", None)
if _ledger_obj is not None and hasattr(_ledger_obj, "record_account_activity"):
    _ledger_obj.record_account_activity = lambda *a, **kw: None
vector_sharded: Any = getattr(_vector_mod, "vector_sharded")
llm_engine: Any = getattr(_llm_mod, "llm_engine")


def _load_env_fallback() -> None:
    """Memastikan pemboleh ubah Bluesky dimuatkan dari .env.local jika belum ada dalam os.environ."""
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


# ==============================================================================
# KONFIGURASI BLUESKY, HAD GRAPHEME & LALUAN PANGKALAN DATA
# ==============================================================================
BSKY_PDS_URL: str = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_HANDLE: str = (
    getattr(cfg, "PS2N_BLUESKY_HANDLE", "")
    or os.getenv("PS2N_BLUESKY_HANDLE", "")
).strip()
BSKY_APP_PASSWORD: str = (
    getattr(cfg, "PS2N_BLUESKY_APP_PASSWORD", "")
    or os.getenv("PS2N_BLUESKY_APP_PASSWORD", "")
).strip()

BSKY_MIN_GRAPHEMES: int = 195
BSKY_MAX_GRAPHEMES: int = 290
BSKY_HARD_LIMIT: int = 300
BSKY_MAX_TOKENS: int = 195

# Ambang Penapis Semantik Vector & Redis (X05 / X04)
EXACT_MATCH_THRESHOLD: float = 1.0
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_MATCH_THRESHOLD: float = 0.90
SIMILAR_COOLDOWN_DAYS: int = 5

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
BSKY_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_bsky_posts_history.db"
SHOPEE_DB_PATH: Path = BSKY_HISTORY_DB_PATH
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "b11_last_bsky_post.json"

MYT = timezone(timedelta(hours=8))


# ==============================================================================
# 1. PENGIRA GRAPHEME UNICODE & PEMBINA FACETS UTF-8 BLUESKY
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
    """Membina tatasusunan facets (pautan URL & #hashtag) mengikut indeks byte UTF-8 sebenar."""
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
# 2. EMPAT (4) MOOD PENALAAN STABIL UNTUK MODEL 4B
# ==============================================================================
BSKY_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Trivia Konsol Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Nada santai tapi berfakta tepat macam abang otai PS2 berkongsi trivia atau tip perkakasan "
            "sebenar. Terus kepada isi penting tanpa ayat meleret."
        ),
    },
    {
        "mood_id": "M2_ULASAN_KOLEKTOR",
        "label": "Mood 2 :: Perspektif Kolektor Retro",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "instruction": (
            "Nada seorang pengumpul konsol PS2 berusia 35 tahun di Malaysia yang menghargai khazanah "
            "permainan klasik dan berkongsi pandangan jujur dari pengalaman sendiri."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai & Pancing Balasan",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Nada borak santai macam kawan lama di kedai game yang suka tanya pendapat atau tabiat "
            "pemain PS2 zaman dulu."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Imbauan Memori Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "instruction": (
            "Nada penceritaan hidup yang menghidupkan semula suasana ruang tamu, bunyi TV CRT, dan "
            "kenangan zaman sekolah era PlayStation 2."
        ),
    },
]


# ==============================================================================
# 3. EMPAT BELAS (14) GAYA PEMBUKA AYAT BERBEZA (ANTI-TEMPLATE / ANTI-"GENG,")
# ==============================================================================
OPENER_STYLES: List[Dict[str, str]] = [
    {
        "opener_id": "OP01_SOALAN_TERUS",
        "guide": "Mulakan terus dengan satu soalan pendek dan tajam kepada pembaca (contoh: 'Ingat lagi tak...', 'Siapa pernah...', 'Perasan tak...').",
    },
    {
        "opener_id": "OP02_IMBAUAN_ZAMAN",
        "guide": "Mulakan dengan latar masa atau situasi zaman sekolah tahun 2000-an (contoh: 'Balik sekolah je dulu...', 'Zaman TV kotak dulu...').",
    },
    {
        "opener_id": "OP03_FAKTA_MENGEJUT",
        "guide": "Mulakan dengan satu fakta menarik atau rahsia kecil tentang PS2 yang ramai terlepas pandang.",
    },
    {
        "opener_id": "OP04_PENGAKUAN_JUJUR",
        "guide": "Mulakan dengan pengalaman peribadi atau tabiat lucu pemain PS2 (contoh: 'Sampai hari ni masih terngiang...', 'Antara benda paling mendebarkan...').",
    },
    {
        "opener_id": "OP05_PERBANDINGAN_DULU_KINI",
        "guide": "Mulakan dengan perbandingan ringkas antara cara main PS2 zaman cakera dulu berbanding kemudahan sekarang.",
    },
    {
        "opener_id": "OP06_TERUS_KE_TAJUK",
        "guide": "Mulakan terus dengan menyebut nama ciri, perkakasan, atau tajuk game di awal ayat tanpa kata sapaan.",
    },
    {
        "opener_id": "OP07_SITUASI_DEBAR",
        "guide": "Mulakan dengan menggambarkan detik mendebarkan ketika bermain PS2 (contoh: masa loading, lawan bos akhir, atau save data).",
    },
    {
        "opener_id": "OP08_MITOS_VS_REALITI",
        "guide": "Mulakan dengan membetulkan tanggapan biasa pemilik PS2 lama yang menyangka konsol mereka sudah rosak.",
    },
    {
        "opener_id": "OP09_TABIAT_LEPAK",
        "guide": "Mulakan dengan suasana lepak bermain berdua bersama adik-beradik atau kawan di ruang tamu.",
    },
    {
        "opener_id": "OP10_KOLEKSI_KHAZANAH",
        "guide": "Mulakan dengan cerita tentang menjaga atau menghidupkan semula konsol PS2 lama yang tersimpan dalam almari.",
    },
    {
        "opener_id": "OP11_BUNYI_VISUAL",
        "guide": "Mulakan dengan menggambarkan bunyi ikonik atau paparan skrin klasik PlayStation 2.",
    },
    {
        "opener_id": "OP12_CABARAN_SANTAI",
        "guide": "Mulakan dengan kenyataan santai yang menguji ingatan peminat tegar PS2.",
    },
    {
        "opener_id": "OP13_TIP_RINGKAS",
        "guide": "Mulakan dengan satu tip penjagaan atau keselesaan bermain PS2 yang praktikal.",
    },
    {
        "opener_id": "OP14_NOUVEAU_RETRO",
        "guide": "Mulakan dengan keterujaan melihat game era 2000-an masih seronok dilayan walaupun tanpa grafik moden.",
    },
]


# ==============================================================================
# 4. DUA PULUH EMPAT (24) SUDUT CERITA DUNIA PS2 (BERVARIASI & BERFAKTA)
# ==============================================================================
PS2_STORY_ANGLES: List[Dict[str, Any]] = [
    {
        "angle_id": "ANG01_BOOT_TOWERS",
        "label": "Rahsia Menara Kristal Skrin Boot PS2",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Tiang kristal biru pada skrin permulaan PS2 sebenarnya mewakili fail simpanan (save data) di dalam "
            "Memory Card; lagi banyak game disimpan, lagi tinggi dan padat menara kristal itu muncul."
        ),
    },
    {
        "angle_id": "ANG02_MC8MB_ICONS",
        "label": "Animasi Ikon Save Data Memory Card 8MB",
        "use_game": False,
        "allow_product_pitch": False,
        "facts": (
            "Dalam menu Browser Memory Card 8MB PS2, setiap game ada ikon 3D tersendiri yang bergerak, malah ada "
            "ikon yang menangis atau marah kalau kita cuba pilih pilihan Delete."
        ),
    },
    {
        "angle_id": "ANG03_RSOD_DEBARAN",
        "label": "Debaran Skrin Merah RSOD Zaman Cakera",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Bunyi deruman kipas diikuti skrin merah 'Please insert a PlayStation or PlayStation 2 format disc' "
            "ialah mimpi ngeri zaman DVD calar; kini storan USB OPL memuatkan game terus tanpa risiko disk gagal dibaca."
        ),
    },
    {
        "angle_id": "ANG04_DUALSHOCK2_PRESSURE",
        "label": "Butang Sensitif Tekanan pada DualShock 2",
        "use_game": False,
        "allow_product_pitch": False,
        "facts": (
            "Ramai tak sedar hampir semua butang muka pada alat kawalan DualShock 2 (X, Bulat, Segi Tiga, Petak) "
            "sensitif pada tekanan jari—tekan perlahan kereta bergerak perlahan, tekan kuat baru pecut penuh."
        ),
    },
    {
        "angle_id": "ANG05_KERTAS_CHEAT_LIPAT",
        "label": "Buku Latihan & Kertas Kod Cheat dalam Kotak DVD",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Zaman sebelum telefon pintar, pemain PS2 sanggup salin kod R1, R2, L1, L2 atas kertas buku latihan "
            "dan lipat kemas dalam kotak game; hari ini Mod Card OPL sudah siap terbina Code Breaker."
        ),
    },
    {
        "angle_id": "ANG06_ROBERTO_CARLOS_STRIKER",
        "label": "Taktik Legenda Winning Eleven PS2",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Dalam siri Winning Eleven era PS2, meletakkan Roberto Carlos sebagai penyerang utama atau mengambil "
            "sepakan percuma jarak jauh menjadi taktik klasik yang sering mencetuskan perang mulut dengan kawan."
        ),
    },
    {
        "angle_id": "ANG07_GAME_KLASIK_SINOPSIS_1",
        "label": "Sorotan Judul Klasik Katalog PS2 (Aksi & Pengembaraan)",
        "use_game": True,
        "allow_product_pitch": True,
        "facts": (
            "Permainan klasik era PS2 terkenal dengan jalan cerita padat tanpa sambungan internet dan kini lebih "
            "lancar dimainkan melalui pemacu USB tanpa gangguan loading panjang."
        ),
    },
    {
        "angle_id": "ANG08_KEDAI_SEWA_RM2",
        "label": "Suasana Kedai Game Sewa RM2 Sejam",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Dulu sanggup beratur tunggu giliran dan kongsi duit RM2 sejam di kedai game taman perumahan; sekarang "
            "semua koleksi game zaman itu boleh disimpan dalam satu storan kecil di rumah."
        ),
    },
    {
        "angle_id": "ANG09_PS2_FAT_VS_SLIM",
        "label": "Perbezaan Karakter PS2 Fat vs PS2 Slim",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "PS2 Fat digemari kerana reka bentuk teguh dengan ruang Expansion Bay belakang, manakala PS2 Slim "
            "pula ringan serta senyap—kedua-duanya menyokong permainan USB OPL dengan tetapan yang tepat."
        ),
    },
    {
        "angle_id": "ANG10_MATRIX_LOGO_BOOT",
        "label": "Kelebihan Konsol PS2 Cip Matrix",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Jika konsol PS2 memaparkan logo Matrix ketika dihidupkan, ia menyokong boot MASS terus daripada "
            "pendrive atau hardisk USB tanpa memerlukan Mod Card tambahan di slot kad memori."
        ),
    },
    {
        "angle_id": "ANG11_FMCB_OPENTUNA_RESCUE",
        "label": "Penyelamat PS2 Lens Uzur Tanpa Buka Skru",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Konsol PS2 yang lens optiknya sudah lemah tak perlu dibuang atau dibedah; cukup cucuk Mod Card FMCB "
            "(PS2 Fat) atau OpenTuna (PS2 Slim) untuk terus melancarkan game daripada pendrive."
        ),
    },
    {
        "angle_id": "ANG12_LOGO_BERPUSING_VERTICAL",
        "label": "Logo PlayStation Depan Konsol Boleh Dipusing",
        "use_game": False,
        "allow_product_pitch": False,
        "facts": (
            "Perincian kecil rekaan Sony pada PS2: logo berwarna PlayStation di bahagian hadapan konsol boleh "
            "dipusing 90 darjah supaya kekal tegak sama ada konsol diletakkan melintang atau menegak."
        ),
    },
    {
        "angle_id": "ANG13_OPL_BOXART_LIBRARY",
        "label": "Paparan Kulit Kotak Game Tersusun di Skrin TV",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Melalui antaramuka Open PS2 Loader (OPL), senarai puluhan hingga ratusan permainan PS2 muncul "
            "lengkap dengan gambar kulit kotak di skrin TV, mudah dipilih guna alat kawalan."
        ),
    },
    {
        "angle_id": "ANG14_GAME_KLASIK_SINOPSIS_2",
        "label": "Imbauan Misi & Watak Ikonik PS2",
        "use_game": True,
        "allow_product_pitch": False,
        "facts": (
            "Banyak permainan PS2 era 2000-an masih menjadi penanda aras rekaan misi dan runut bunyi sehingga "
            "ramai pemain dewasa kembali memainkannya hari ini."
        ),
    },
    {
        "angle_id": "ANG15_MULTIPLAYER_SOFA",
        "label": "Keseronokan Multiplayer 2-Player Tanpa Internet",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Tiada isu lag atau langganan dalam talian—cukup dua alat kawalan DualShock 2 di ruang tamu untuk "
            "bergelak ketawa bermain bersama keluarga atau kawan lama."
        ),
    },
    {
        "angle_id": "ANG16_TIP_JAGA_KABEL_DS2",
        "label": "Tip Elak Wayar DualShock 2 Cepat Rosak",
        "use_game": False,
        "allow_product_pitch": False,
        "facts": (
            "Menggulung kabel DualShock 2 terlalu ketat pada badan kontroler sering menyebabkan wayar dalaman "
            "putus di pangkal; gulung longgar secara berasingan supaya alat kawalan tahan berpuluh tahun."
        ),
    },
    {
        "angle_id": "ANG17_GAME_KLASIK_SINOPSIS_3",
        "label": "Permata Tersembunyi (Hidden Gem) Katalog PS2",
        "use_game": True,
        "allow_product_pitch": True,
        "facts": (
            "Dengan lebih 4,000 tajuk dalam perpustakaan PlayStation 2, sentiasa ada permainan klasik yang dulu "
            "terlepas pandang tetapi sangat mengasyikkan bila dicuba semula."
        ),
    },
    {
        "angle_id": "ANG18_EMOTION_ENGINE_TAHAN",
        "label": "Ketahanan Cip Emotion Engine PS2",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Seni bina cip Emotion Engine pada PS2 terkenal lasak sehinggakan banyak unit berusia lebih 20 tahun "
            "masih menyala elok apabila beban pemacu cakera digantikan dengan storan USB."
        ),
    },
    {
        "angle_id": "ANG19_WARISAN_ANAK_ANAK",
        "label": "Perkenalkan Game Klasik PS2 kepada Generasi Muda",
        "use_game": False,
        "allow_product_pitch": True,
        "facts": (
            "Permainan PS2 bebas iklan pop-up dan transaksi mikro, menjadikannya pilihan santai untuk ibu bapa "
            "berkongsi keseronokan permainan zaman membesar bersama anak-anak di rumah."
        ),
    },
    {
        "angle_id": "ANG20_BUNYI_PEMBUKA_IKONIK",
        "label": "Nostalgia Bunyi Desiran Permulaan PS2",
        "use_game": False,
        "allow_product_pitch": False,
        "facts": (
            "Bunyi ambient lembut ketika PS2 dihidupkan sering mengembalikan memori malam hujung minggu zaman "
            "sekolah—tenang sebelum bertukar menjadi bunyi deruman kipas ketika permainan bermula."
        ),
    },
]


# ==============================================================================
# 5. TEMPLAT CTA PENDEK & 30 BALASAN PERTAMA HIDUP (INTERAKSI / PROMO SHOPEE)
# ==============================================================================
IN_POST_CTA_SHORT: List[str] = [
    "👉 Usha set {tier} kat Shopee:",
    "🛒 Semak stok {tier} kat sini:",
    "⚡ Pilih game masuk {tier}:",
    "🎮 Tengok pakej {tier} di Shopee:",
]

# 15 Balasan Pertama Interaksi Hidup (Tanpa Pautan - Untuk Mod PROMO_IN_POST & COMMUNITY_NO_LINK)
INTERACTIVE_REPLIES_15: List[str] = [
    "Kalau korang keluarkan balik PS2 hari ni, tajuk pertama apa yang wajib korang buka dulu? 🎮",
    "Jujur sikit, dulu korang jenis jaga CD dalam bekas kemas atau jenis tindih atas konsol je? 😂",
    "Antara PS2 Fat dengan PS2 Slim, model mana satu yang pernah berjasa kat ruang tamu rumah korang? 🕹️",
    "Memory Card 8MB korang dulu penuh dengan fail save game apa paling banyak? 💾",
    "Siapa pernah rasa debar tunggu logo PlayStation 2 keluar lepas tiup cakera calar? 🤣",
    "Game 2-player mana paling kerap buat gaduh manja dengan adik-beradik atau kawan zaman dulu? 🔥",
    "Kalau boleh simpan 10 game PS2 wajib dalam satu pendrive, tajuk apa mesti ada dalam senarai korang?",
    "Zaman sekolah dulu korang team main kat rumah kawan atau team lepak kedai game RM2 sejam? 👾",
    "Ada tak misi atau bos dalam game PS2 dulu yang sampai sekarang korang ingat betapa susahnya nak lepas?",
    "Antara bola sepak, lumba kereta, lawan-lawan dengan open world, genre mana paling lama korang layan kat PS2?",
    "Konsol PS2 lama kat rumah korang sekarang masih dalam kotak atau masih bersambung kat TV? 📺",
    "Dulu ada simpan buku latihan penuh kod cheat tulisan tangan tak? Mengaku cepat! 📝",
    "Watak mana dari era PS2 yang paling melekat dalam kepala korang sampai hari ni? 🌟",
    "Bila dengar je bunyi boot PS2, memori zaman sekolah mana yang terus terlintas kat fikiran korang?",
    "Kalau bagi anak-anak atau anak buah cuba game PS2 hari ni, korang rasa game mana paling ngam untuk mula?",
]

# 15 Balasan Pertama Promosi Shopee Hidup (Untuk Mod PROMO_IN_REPLY)
PROMO_REPLIES_15: List[str] = [
    "🎮 Rindu nak layan semula game klasik PS2 kat rumah tanpa pening CD calar? Tengok pilihan {tier} ({hint}) kat Shopee:\n👉 {url}",
    "🕹️ Untuk yang masih simpan PS2 lama kat rumah, jom hidupkan balik! Semak kesesuaian {tier} ({hint}) kat sini:\n👉 {url}",
    "💾 Lens PS2 dah lemah tak baca cakera? Guna {tier} ({hint}) terus cucuk dan main dengan lancar:\n👉 {url}",
    "🔥 Nak pilih sendiri senarai game PS2 kegemaran zaman dulu terus masuk storan? Klik pautan Shopee ni:\n👉 {url}",
    "⚡ Senang kerja sekarang, cucuk je kat port USB PS2 terus keluar menu OPL! Usha {tier} kat sini:\n👉 {url}",
    "🎯 Khas untuk peminat retro PS2 di Malaysia! Semak pakej {tier} ({hint}) yang padan dengan model PS2 korang:\n👉 {url}",
    "📀 Dah penat tiup disk tapi masih sangkut kat skrin merah? Beralih ke {tier} yang jauh lebih stabil:\n👉 {url}",
    "🏆 Ramai geng 30-an dah hidupkan balik PS2 lama masing-masing! Tengok pilihan {tier} ({hint}) kat Shopee:\n👉 {url}",
    "✨ Satu-satunya cara paling kemas simpan koleksi PS2 tanpa buka skru konsol. Semak {tier} kat sini:\n👉 {url}",
    "🚀 Nak marathon game klasik PS2 hujung minggu ni? Pilih sendiri senarai game untuk {tier} di Shopee:\n👉 {url}",
    "🛡️ Pastikan pilih versi yang ngam dengan PS2 Matrix atau standard kat rumah. Baca info penuh {tier} kat sini:\n👉 {url}",
    "🎲 Dari game aksi, bola sepak sampai lumba kereta zaman 2000-an, semua boleh susun dalam {tier} ({hint}):\n👉 {url}",
    "💡 Tip mudah: guna storan USB siap sistem OPL supaya laser PS2 tak terbeban. Semak stok {tier} kat sini:\n👉 {url}",
    "📦 Penghantaran pantas dari Malaysia & siap diuji satu per satu sebelum pos! Tengok {tier} kat Shopee:\n👉 {url}",
    "🌟 Hidupkan semula bunyi boot ikonik PS2 kat TV ruang tamu! Klik link rasmi Shopee ni untuk pilih {tier}:\n👉 {url}",
]

# Penapis perkataan Indonesia & kesilapan ejaan biasa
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
    (r"\bkerosak\b", "rosak"),
    (r"\brusak\b", "rosak"),
    (r"\bkendor\b", "perlahan"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\banda\b", "korang"),
    (r"\blegendaris\b", "legenda"),
    (r"\bbawaan\b", "terbina"),
    (r"\bkemasukan\b", "masukkan"),
    (r"\btengap\b", "tengok"),
    (r"\bkangen\b", "rindu"),
    (r"\bmisterius\b", "misteri"),
    (r"\bdiletuk\b", "diletakkan"),
    (r"\bberesonans\b", "bergema"),
    (r"\bresonans\b", "gema"),
]

BLOCKED_WEIRD_PHRASES: Tuple[str, ...] = (
    r"\bdarah\b",
    r"\bbunuh\b",
    r"\bmembunuh\b",
    r"\bmayat\b",
    r"\bberdarah\b",
)

TEMPLATE_EMOJI_PAIRS: List[Tuple[str, str]] = [
    ("🎮", "✨"),
    ("🕹️", "🔥"),
    ("💾", "📺"),
    ("📀", "⚡"),
    ("🏆", "🎮"),
    ("👾", "🕹️"),
]

# Kata tugas yang tidak boleh menjadi perkataan terakhir sebelum noktah (elak ayat tergantung)
DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)


# ==============================================================================
# 6. OTAK MEMORI & PENYELARAS DATA (`ps2_bsky_posts_history.db`)
# ==============================================================================
class BlueskyBrainCoordinator:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self._init_bsky_db()

    def _init_bsky_db(self) -> None:
        conn = sqlite3.connect(str(BSKY_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bsky_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    post_mode TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    angle_id TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    game_title TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    final_post_text TEXT NOT NULL,
                    post_graphemes INTEGER NOT NULL,
                    story_hash TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    reply_variant_idx INTEGER DEFAULT -1,
                    reply_text TEXT NOT NULL,
                    reply_graphemes INTEGER NOT NULL,
                    bsky_post_uri TEXT DEFAULT '',
                    bsky_post_cid TEXT DEFAULT '',
                    bsky_reply_uri TEXT DEFAULT '',
                    bsky_reply_cid TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bph_epoch ON bsky_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bph_hash ON bsky_post_history(story_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bph_angle ON bsky_post_history(angle_id)")
            conn.commit()
        finally:
            conn.close()

    def get_recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen_hashes = set()

        try:
            redis_items = redis_sharded.get_rolling_history(stream="bluesky", limit=limit)
            for obj in redis_items:
                if isinstance(obj, dict):
                    h = str(obj.get("story_hash", ""))
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(obj)
        except Exception:
            pass

        if BSKY_HISTORY_DB_PATH.exists():
            conn = sqlite3.connect(str(BSKY_HISTORY_DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT posted_at_iso, posted_epoch, persona_ref, post_mode, mood_id,
                           angle_id, opener_id, game_title, story_bm, story_hash,
                           shopee_product_code, shopee_url, reply_variant_idx
                    FROM bsky_post_history
                    ORDER BY posted_epoch DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    h = str(d.get("story_hash", ""))
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(d)
            finally:
                conn.close()

        records.sort(key=lambda x: int(x.get("posted_epoch", 0)), reverse=True)
        return records[:limit]

    def choose_post_mode_80_20(self, recent: List[Dict[str, Any]], forced_mode: str = "") -> str:
        """
        Memilih mod kandungan mengikut nisbah 80% Promosi/Dunia PS2 & 20% Komuniti Awam:
        - 50% PROMO_IN_POST     : Link Shopee dalam post utama + Komen interaksi hidup.
        - 30% PROMO_IN_REPLY    : Post utama cerita PS2 tanpa link + Komen promosi link Shopee.
        - 20% COMMUNITY_NO_LINK : Penceritaan awam tanpa sebarang link + Komen interaksi pembaca.
        """
        valid_modes = ("PROMO_IN_POST", "PROMO_IN_REPLY", "COMMUNITY_NO_LINK")
        if forced_mode and forced_mode.upper() in valid_modes:
            return forced_mode.upper()

        recent_modes = [str(r.get("post_mode", "")) for r in recent[:5]]
        # Pastikan taburan 10 post terakhir mengekalkan ~20% COMMUNITY_NO_LINK
        last_10 = [str(r.get("post_mode", "")) for r in recent[:10]]
        if len(last_10) >= 4 and last_10.count("COMMUNITY_NO_LINK") == 0:
            return "COMMUNITY_NO_LINK"

        roll = random.random()
        if roll < 0.50:
            chosen = "PROMO_IN_POST"
        elif roll < 0.80:
            chosen = "PROMO_IN_REPLY"
        else:
            chosen = "COMMUNITY_NO_LINK"

        if recent_modes[:2] == [chosen, chosen]:
            alternatives = [m for m in valid_modes if m != chosen]
            chosen = random.choice(alternatives)
        return chosen

    def choose_fresh_angle(self, recent: List[Dict[str, Any]], post_mode: str, forced_game: str = "") -> Dict[str, Any]:
        if forced_game.strip():
            return next((a for a in PS2_STORY_ANGLES if a["use_game"]), PS2_STORY_ANGLES[6])

        used_angles = [str(r.get("angle_id", "")) for r in recent[:12] if r.get("angle_id")]
        last_angle = used_angles[0] if used_angles else ""

        pool = [a for a in PS2_STORY_ANGLES if a["angle_id"] != last_angle]
        if post_mode == "COMMUNITY_NO_LINK":
            # Keutamaan pada sudut nostalgia/trivia komuniti
            comm_pool = [a for a in pool if not a["allow_product_pitch"] or a["use_game"]]
            if comm_pool:
                pool = comm_pool

        by_id = {a["angle_id"]: a for a in pool}
        picked_id = redis_sharded.pick_least_used_item(
            pool_name="b11_story_angles",
            candidate_ids=list(by_id.keys()),
            exclude_ids=used_angles[:10],
        )
        if picked_id and picked_id in by_id:
            return by_id[picked_id]

        fresh = [a for a in pool if a["angle_id"] not in used_angles[:10]] or pool
        return random.choice(fresh)

    def choose_fresh_opener(self, recent: List[Dict[str, Any]]) -> Dict[str, str]:
        used_openers = [str(r.get("opener_id", "")) for r in recent[:8] if r.get("opener_id")]
        fresh = [o for o in OPENER_STYLES if o["opener_id"] not in used_openers] or OPENER_STYLES
        return random.choice(fresh)

    def choose_fresh_mood(self, recent: List[Dict[str, Any]], forced_mood: str = "") -> Dict[str, Any]:
        if forced_mood.strip():
            m = next((x for x in BSKY_MOODS if x["mood_id"].lower() == forced_mood.strip().lower()), None)
            if m:
                return m
        last_mood = str(recent[0].get("mood_id", "")) if recent else ""
        avail = [m for m in BSKY_MOODS if m["mood_id"] != last_mood] or BSKY_MOODS
        return random.choice(avail)

    def pick_grounded_game(self, recent: List[Dict[str, Any]], forced_title: str = "") -> Dict[str, Any]:
        recent_games = {str(r.get("game_title", "")).strip().lower() for r in recent[:20] if r.get("game_title")}
        pool: List[Dict[str, Any]] = []

        if SKRAPER_DB_PATH.exists():
            conn = sqlite3.connect(f"file:{SKRAPER_DB_PATH.resolve()}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                if forced_title.strip():
                    row = conn.execute(
                        """
                        SELECT title, genre, release_year, synopsis_en
                        FROM skraper_games
                        WHERE LOWER(title) LIKE ? AND LENGTH(TRIM(synopsis_en)) >= 80
                        LIMIT 1
                        """,
                        (f"%{forced_title.strip().lower()}%",),
                    ).fetchone()
                    if row:
                        d = dict(row)
                        return {
                            "title": _clean_skraper_title(str(d["title"])),
                            "genre": d.get("genre") or "Retro PS2",
                            "release_year": d.get("release_year") or "Era PS2",
                            "synopsis": str(d.get("synopsis_en") or "")[:360],
                        }

                rows = conn.execute(
                    """
                    SELECT title, genre, release_year, synopsis_en
                    FROM skraper_games
                    WHERE catalog_status = 'READY' AND LENGTH(TRIM(synopsis_en)) >= 120
                    ORDER BY RANDOM()
                    LIMIT 30
                    """
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    pool.append(
                        {
                            "title": _clean_skraper_title(str(d["title"])),
                            "genre": d.get("genre") or "Retro PS2",
                            "release_year": d.get("release_year") or "Era PS2",
                            "synopsis": str(d.get("synopsis_en") or "")[:360],
                        }
                    )
            except Exception:
                pass
            finally:
                conn.close()

        if pool:
            fresh = [g for g in pool if g["title"].strip().lower() not in recent_games]
            return random.choice(fresh if fresh else pool)

        fallback_games = [
            {
                "title": "Grand Theft Auto: San Andreas",
                "genre": "Action-Adventure",
                "release_year": "2004",
                "synopsis": "CJ kembali ke Los Santos pada awal 90-an untuk menyelamatkan keluarganya dan menyatukan semula jalanan San Andreas.",
            },
            {
                "title": "Need for Speed: Most Wanted",
                "genre": "Racing",
                "release_year": "2005",
                "synopsis": "Berlumba menentang 15 pelumba Blacklist di Rockport City sambil mengelak sekatan polis untuk merampas semula BMW M3 GTR.",
            },
            {
                "title": "God of War II",
                "genre": "Action-Adventure",
                "release_year": "2007",
                "synopsis": "Dikhianati Zeus, Kratos mengembara ke Island of Creation mencari Sisters of Fate demi mengubah takdirnya.",
            },
            {
                "title": "Resident Evil 4",
                "genre": "Survival Horror",
                "release_year": "2005",
                "synopsis": "Ejen khas Leon S. Kennedy dihantar ke sebuah kampung terpencil di Sepanyol untuk menyelamatkan Ashley Graham.",
            },
            {
                "title": "Bully",
                "genre": "Action-Adventure",
                "release_year": "2006",
                "synopsis": "Jimmy Hopkins mengharungi kehidupan asrama Bullworth Academy, kelas, dan tugasan kampus untuk mengawal keadaan.",
            },
        ]
        fresh_fb = [g for g in fallback_games if g["title"].lower() not in recent_games] or fallback_games
        return random.choice(fresh_fb)

    def pick_rotating_shopee_product(self, recent: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not SHOPEE_DB_PATH.exists():
            raise FileNotFoundError(f"Fail pangkalan data Shopee tidak ditemui: {SHOPEE_DB_PATH}")

        recent_codes = [str(r.get("shopee_product_code", "")) for r in recent[:6] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""

        conn = sqlite3.connect(f"file:{SHOPEE_DB_PATH.resolve()}?mode=ro", uri=True)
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
            raise RuntimeError("Tiada produk aktif dalam ps2_shopee_products.db.")

        pool = [r for r in rows if r["product_code"] != last_code] or rows
        fresh = [r for r in pool if r["product_code"] not in recent_codes[:5]]
        working = fresh if fresh else pool

        by_code = {r["product_code"]: r for r in working}
        picked_code = redis_sharded.pick_least_used_item(
            pool_name="b11_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:5],
        )
        if picked_code and picked_code in by_code:
            return by_code[picked_code]
        return working[0]

    def build_lively_first_reply(
        self,
        post_mode: str,
        product: Optional[Dict[str, Any]],
        recent: List[Dict[str, Any]],
    ) -> Tuple[str, int]:
        """
        Membina balasan pertama (First Reply) yang hidup untuk setiap post (<= 290 grapheme):
        - PROMO_IN_REPLY: Promosi produk Shopee + URL aktif.
        - PROMO_IN_POST & COMMUNITY_NO_LINK: Soalan/sembang komuniti hidup tanpa URL.
        """
        used_idx = [
            int(r["reply_variant_idx"])
            for r in recent[:12]
            if r.get("reply_variant_idx") is not None and int(r["reply_variant_idx"]) >= 0
        ]

        if post_mode == "PROMO_IN_REPLY" and product:
            pool_size = len(PROMO_REPLIES_15)
            avail = [i for i in range(pool_size) if i not in used_idx[:8]] or list(range(pool_size))
            idx = random.choice(avail)
            tier = format_tier_label(str(product["storage_tier"]))
            hint = str(product["game_count_hint"]).strip()
            url = str(product["shopee_url"]).strip()
            raw_reply = PROMO_REPLIES_15[idx].format(tier=tier, hint=hint, url=url)
            if count_graphemes(raw_reply) > BSKY_MAX_GRAPHEMES:
                raw_reply = f"🎮 Set {tier} ({hint}) siap game PS2:\n👉 {url}"
            return raw_reply, idx

        pool_size = len(INTERACTIVE_REPLIES_15)
        avail = [i for i in range(pool_size) if i not in used_idx[:8]] or list(range(pool_size))
        idx = random.choice(avail)
        return INTERACTIVE_REPLIES_15[idx], idx

    def record_published_post(self, record: Dict[str, Any], vec_uid: str) -> None:
        conn = sqlite3.connect(str(BSKY_HISTORY_DB_PATH))
        try:
            conn.execute(
                """
                INSERT INTO bsky_post_history (
                    posted_at_iso, posted_epoch, run_env, persona_ref, post_mode,
                    mood_id, angle_id, opener_id, game_title, story_bm,
                    final_post_text, post_graphemes, story_hash, shopee_product_code,
                    shopee_url, reply_variant_idx, reply_text, reply_graphemes,
                    bsky_post_uri, bsky_post_cid, bsky_reply_uri, bsky_reply_cid,
                    vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["persona_ref"],
                    record["post_mode"],
                    record["mood_id"],
                    record["angle_id"],
                    record["opener_id"],
                    record["game_title"],
                    record["story_bm"],
                    record["final_post_text"],
                    record["post_graphemes"],
                    record["story_hash"],
                    record["shopee_product_code"],
                    record["shopee_url"],
                    record["reply_variant_idx"],
                    record["reply_text"],
                    record["reply_graphemes"],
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

        # Penggiliran produk Shopee diuruskan 100% melalui Upstash Redis (X04) tanpa menulis ke ps2_shopee_products.db
        # Simpan benaman semantik ke 10-shard Upstash Vector (X05)
        try:
            vector_sharded.upsert_story_vector(
                post_uid=vec_uid,
                game_title=record["game_title"] or record["angle_id"],
                story_text=record["story_bm"],
                extra_meta={
                    "platform": "bluesky",
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                    "post_mode": record["post_mode"],
                    "angle_id": record["angle_id"],
                    "shopee_product_code": record["shopee_product_code"],
                },
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector X05: {exc}[/yellow]")

        # Kemas kini skor penggiliran Redis (X04)
        try:
            redis_sharded.save_published_post(
                post_uid=vec_uid,
                post_meta={
                    "platform": "bluesky",
                    "published_at": record["posted_epoch"],
                    "post_mode": record["post_mode"],
                    "angle_id": record["angle_id"],
                    "game_title": record["game_title"],
                    "shopee_product_code": record["shopee_product_code"],
                    "bsky_post_uri": record["bsky_post_uri"],
                },
                dedup_fingerprint=record["story_hash"],
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            redis_sharded.increment_rotation_score("b11_story_angles", record["angle_id"])
            if record["shopee_product_code"]:
                redis_sharded.increment_rotation_score("b11_shopee_products", record["shopee_product_code"])
            redis_sharded.push_rolling_history(
                record={
                    "post_uid": vec_uid,
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "post_mode": record["post_mode"],
                    "angle_id": record["angle_id"],
                    "game_title": record["game_title"],
                    "story_bm": record["story_bm"],
                    "story_hash": record["story_hash"],
                    "shopee_product_code": record["shopee_product_code"],
                },
                stream="bluesky",
                max_items=30,
                also_push_global=False,
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Redis X04: {exc}[/yellow]")


# ==============================================================================
# 7. PENAPIS KUALITI BAHASA, SEMPADAN AYAT & ANTI-DUPLIKASI SEMANTIK
# ==============================================================================
def _clean_skraper_title(raw_title: str) -> str:
    t = re.sub(r"\s+", " ", raw_title).strip()
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


def format_tier_label(storage_tier: str) -> str:
    mapping = {
        "PENDRIVE_32GB": "Pendrive 32GB PS2",
        "PENDRIVE_64GB": "Pendrive 64GB PS2",
        "HDD_250GB": "HDD 250GB PS2",
        "HDD_320GB": "HDD 320GB PS2",
        "MOD_CARD_8MB_64MB": "Mod Card FMCB/OpenTuna",
        "PENDRIVE_OR_HDD_MULTI": "Pendrive / HDD Game PS2",
    }
    return mapping.get(storage_tier, storage_tier.replace("_", " ").title())


def scrub_human_bm_text(raw_text: str, self_ref: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    text = text.strip().strip('"').strip("'")
    text = re.sub(
        r"^(?:kapsyen|cerita|hasil|output|post|ayat|admin|min|bluesky)\s*[:\-]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()

    # Buang sapaan berulang "Geng," / "Halo geng," di permulaan ayat supaya tidak berbunyi templat AI
    text = re.sub(r"^(?:halo\s+|hai\s+|eh\s+)?geng[,!.\s]+", "", text, flags=re.IGNORECASE).strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]

    for pat, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pat, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\baku\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(r"\bsaya\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)

    # Buang URL mentah atau hashtag jika AI terselit sendiri
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)[,!.]?\s*", "", text, flags=re.IGNORECASE)
    # Buang semua emoji rawak daripada AI supaya diganti dengan emoji templat tersusun
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_complete_natural_sentence(story: str) -> Tuple[bool, str]:
    """Memastikan ayat tamat dengan tanda baca sah dan TIDAK tergantung pada kata sendi/hubung."""
    if not story or len(story) < 60:
        return False, "Teks terlalu pendek."

    # Buang emoji hujung sementara untuk semak perkataan terakhir sebenar
    no_trail_emoji = re.sub(r"[\s\U0001F300-\U0001FAFF\u2600-\u27BF]+$", "", story).strip()
    if not no_trail_emoji or no_trail_emoji[-1] not in ".!?":
        return False, "Ayat tidak ditutup dengan tanda noktah, soal, atau seru."

    body_without_punct = no_trail_emoji[:-1].strip()
    words = re.findall(r"[a-zA-Z0-9\-]+", body_without_punct.lower())
    if not words:
        return False, "Tiada perkataan sah."

    last_word = words[-1]
    if last_word in DANGLING_END_WORDS:
        return False, f"Ayat tergantung pada kata tugas '{last_word}.'"

    return True, "Lulus"


def fit_story_to_grapheme_budget(story: str, max_g: int) -> Optional[str]:
    """
    Memadankan cerita ke dalam bajet grapheme tanpa pernah memotong di tengah ayat tergantung.
    Jika tidak dapat dipotong pada sempadan ayat lengkap, pulangkan None untuk dijana semula.
    """
    if count_graphemes(story) <= max_g:
        ok, _ = is_complete_natural_sentence(story)
        return story if ok else None

    sliced = truncate_by_graphemes(story, max_g)
    # Cari semua kedudukan tamat ayat lengkap (., !, ?)
    sentence_ends = [m.end() for m in re.finditer(r"[.!?](?:\s*[\U0001F300-\U0001FAFF\u2600-\u27BF])*", sliced)]
    for pos in reversed(sentence_ends):
        cand = sliced[:pos].strip()
        if count_graphemes(cand) >= 95:
            ok, _ = is_complete_natural_sentence(cand)
            if ok:
                return cand
    return None


def check_semantic_and_history_uniqueness(
    candidate_story: str,
    topic_key: str,
    recent: List[Dict[str, Any]],
    now_epoch: int,
) -> Tuple[bool, str, int]:
    norm = re.sub(r"\s+", " ", candidate_story.strip().lower())
    cand_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    cand_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", norm))

    for prev in recent:
        prev_story = re.sub(r"\s+", " ", str(prev.get("story_bm", "")).strip().lower())
        prev_hash = str(prev.get("story_hash") or (hashlib.sha256(prev_story.encode("utf-8")).hexdigest() if prev_story else ""))
        prev_epoch = int(prev.get("posted_epoch", 0))
        age_days = max(0.0, (now_epoch - prev_epoch) / 86400.0) if prev_epoch > 0 else 0.0

        if prev_hash and cand_hash == prev_hash and age_days < EXACT_COOLDOWN_DAYS:
            return False, f"Ditolak: Ayat 100% sama pernah dipost {age_days:.1f} hari lalu (had {EXACT_COOLDOWN_DAYS} hari).", 0

        if not prev_story:
            continue

        prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
        if cand_tokens and prev_tokens:
            jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
            if jaccard >= SIMILAR_MATCH_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                return False, f"Ditolak: Pertindihan kata {jaccard*100:.0f}% dalam {age_days:.1f} hari (had {SIMILAR_COOLDOWN_DAYS} hari).", 0

    try:
        is_dup, dup_match, vec_shard = vector_sharded.check_semantic_duplicate(
            game_title=topic_key,
            candidate_story=candidate_story,
            similarity_threshold=SIMILAR_MATCH_THRESHOLD,
            exact_threshold=EXACT_MATCH_THRESHOLD,
            exact_cooldown_days=EXACT_COOLDOWN_DAYS,
            similar_cooldown_days=SIMILAR_COOLDOWN_DAYS,
            now_epoch=now_epoch,
        )
        if is_dup and isinstance(dup_match, dict):
            reason = dup_match.get("block_reason") or "Terlalu mirip dengan hantaran terdahulu."
            return False, f"Ditolak Vector (#{vec_shard}): {reason}", vec_shard
        return True, f"Lulus Semantik Vector (Shard #{vec_shard})", vec_shard
    except Exception as exc:
        return True, f"Lulus (Amaran Vector: {exc})", 0


# ==============================================================================
# 8. ENJIN PENJANA STATELESS MODEL 4B (1 TUGASAN = 1 PANGGILAN + llm.reset())
# ==============================================================================
def _call_stateless_llm(system_prompt: str, user_prompt: str, mood: Dict[str, Any]) -> Dict[str, Any]:
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    t0 = time.perf_counter()
    raw_llm = getattr(llm_engine, "llm", None) or getattr(llm_engine, "model", None)
    if raw_llm is None and hasattr(llm_engine, "_ensure_loaded"):
        llm_engine._ensure_loaded()
        raw_llm = getattr(llm_engine, "llm", None) or getattr(llm_engine, "model", None)

    if raw_llm is not None and hasattr(raw_llm, "create_chat_completion"):
        if hasattr(raw_llm, "reset"):
            raw_llm.reset()
        resp: Any = raw_llm.create_chat_completion(
            messages=messages,
            temperature=float(mood["temperature"]),
            top_p=float(mood["top_p"]),
            top_k=int(mood["top_k"]),
            repeat_penalty=float(mood["repeat_penalty"]),
            max_tokens=BSKY_MAX_TOKENS,
        )
        raw_text = str(resp["choices"][0]["message"]["content"] or "")
        usage = resp.get("usage") or {}
        comp_tokens = int(usage.get("completion_tokens") or max(1, len(raw_text) // 4))
    else:
        if hasattr(llm_engine, "reset"):
            try:
                llm_engine.reset()
            except Exception:
                pass
        sig = inspect.signature(llm_engine.generate_chat)
        kwargs: Dict[str, Any] = {
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "temperature": float(mood["temperature"]),
            "max_tokens": BSKY_MAX_TOKENS,
        }
        if "top_p" in sig.parameters:
            kwargs["top_p"] = float(mood["top_p"])
        if "top_k" in sig.parameters:
            kwargs["top_k"] = int(mood["top_k"])
        if "repeat_penalty" in sig.parameters:
            kwargs["repeat_penalty"] = float(mood["repeat_penalty"])
        out = llm_engine.generate_chat(**kwargs)
        raw_text = str(out.get("raw_text", ""))
        comp_tokens = int(out.get("completion_tokens", max(1, len(raw_text) // 4)))

    elapsed = round(time.perf_counter() - t0, 2)
    tok_s = round(comp_tokens / max(0.01, elapsed), 1)
    return {
        "raw_text": raw_text,
        "elapsed_sec": elapsed,
        "completion_tokens": comp_tokens,
        "tok_per_sec": tok_s,
    }


def generate_and_pack_bluesky_post(
    post_mode: str,
    mood: Dict[str, Any],
    angle: Dict[str, Any],
    opener: Dict[str, str],
    game_rec: Optional[Dict[str, Any]],
    product: Optional[Dict[str, Any]],
    recent: List[Dict[str, Any]],
    now_epoch: int,
) -> Tuple[bool, Dict[str, Any]]:
    self_ref = random.choice(["admin", "min"])
    topic_key = game_rec["title"] if game_rec else angle["label"]

    # Bina bahagian akhiran (CTA + URL untuk PROMO_IN_POST, atau hashtag sahaja)
    if post_mode == "PROMO_IN_POST" and product:
        tier_label = format_tier_label(str(product["storage_tier"]))
        cta_prefix = random.choice(IN_POST_CTA_SHORT).format(tier=tier_label)
        url = str(product["shopee_url"]).strip()
        hashtags = "#PS2Malaysia #RetroGaming"
        suffix = f"\n\n{cta_prefix} {url}\n{hashtags}"
        target_story_hint = "125 hingga 165 aksara (2 ayat pendek padat)"
    else:
        hashtags = "#PS2Malaysia #RetroGaming #PS2"
        suffix = f"\n\n{hashtags}"
        target_story_hint = "175 hingga 225 aksara (2 ayat santai lengkap)"

    suffix_g = count_graphemes(suffix)
    max_story_g = BSKY_MAX_GRAPHEMES - suffix_g
    min_story_g = max(95, BSKY_MIN_GRAPHEMES - suffix_g)

    if game_rec:
        fact_block = (
            f"TAJUK GAME: {game_rec['title']} ({game_rec['release_year']})\n"
            f"SINOPSIS: {game_rec['synopsis']}\n"
            f"SUDUT CERITA: {angle['facts']}"
        )
    else:
        fact_block = f"TOPIK: {angle['label']}\nFAKTA SEBENAR: {angle['facts']}"

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Bluesky "
        "'PS2 Retro Nostalgia'. Tulis macam manusia sebenar yang membesar dengan PlayStation 2.\n\n"
        f"MOOD ({mood['label']}): {mood['instruction']}\n"
        f"GAYA PEMBUKA WAJIB ({opener['opener_id']}): {opener['guide']}\n\n"
        "PERATURAN KETAT:\n"
        f"1. Panjang teks MESTI sekitar {target_story_hint} dan wajib diakhiri dengan ayat penuh bertanda noktah (.) atau tanda soal (?).\n"
        "2. DILARANG memulakan ayat dengan perkataan 'Geng,' atau 'Halo geng'. Terus masuk isi mengikut gaya pembuka.\n"
        f"3. Jika merujuk diri sendiri, guna '{self_ref}' sahaja (JANGAN guna 'aku' atau 'saya').\n"
        "4. Guna Bahasa Melayu Malaysia santai yang semula jadi. DILARANG perkataan Indonesia (bisa, banget, nggak, yuk, ayo, kalian, seru, keren, rusak, legendaris, bawaan).\n"
        "5. JANGAN letak sebarang emoji (emoji templat akan dimasukkan oleh sistem).\n"
        "6. JANGAN tulis pautan URL, harga RM, hashtag, atau sapaan waktu (pagi/petang/malam).\n"
        "7. Jika menceritakan game, ringkaskan jalan cerita atau cara main daripada SINOPSIS sahaja tanpa ayat ganas atau pelik."
    )

    user_prompt = (
        f"{fact_block}\n\n"
        f"Tulis catatan Bluesky manusiawi sepanjang {target_story_hint} mengikut gaya pembuka di atas:"
    )

    last_diag: Dict[str, Any] = {}
    for attempt in range(1, 6):
        inf = _call_stateless_llm(system_prompt=system_prompt, user_prompt=user_prompt, mood=mood)
        cleaned = scrub_human_bm_text(inf["raw_text"], self_ref=self_ref)

        if any(re.search(pat, cleaned.lower()) for pat in BLOCKED_WEIRD_PHRASES):
            last_diag = {
                "attempt": attempt,
                "elapsed_sec": inf["elapsed_sec"],
                "tok_per_sec": inf["tok_per_sec"],
                "reason": "Ditolak penapis frasa kurang sesuai.",
            }
            continue

        # Masukkan pasangan emoji templat secara kemas (bukan emoji rawak AI)
        lead_em, end_em = random.choice(TEMPLATE_EMOJI_PAIRS)
        cleaned = f"{lead_em} {cleaned} {end_em}"

        fitted_story = fit_story_to_grapheme_budget(cleaned, max_g=max_story_g)
        if not fitted_story:
            last_diag = {
                "attempt": attempt,
                "elapsed_sec": inf["elapsed_sec"],
                "tok_per_sec": inf["tok_per_sec"],
                "reason": "Ayat terpotong tidak lengkap atau melebihi bajet grapheme.",
            }
            continue

        # Jika masih sedikit pendek di bawah sasaran 195 grapheme, tambah penutup santai ringkas
        if count_graphemes(fitted_story) < min_story_g:
            tail_options = [
                " Memang tak jemu layan! 🕹️",
                " Nostalgia betul era ni! ✨",
                " Korang pernah rasa macam ni? 🎮",
            ]
            for tail in tail_options:
                if min_story_g <= count_graphemes(fitted_story + tail) <= max_story_g:
                    fitted_story = fitted_story + tail
                    break

        final_post_text = f"{fitted_story}{suffix}"
        total_g = count_graphemes(final_post_text)
        if total_g > BSKY_HARD_LIMIT:
            last_diag = {
                "attempt": attempt,
                "elapsed_sec": inf["elapsed_sec"],
                "tok_per_sec": inf["tok_per_sec"],
                "reason": f"Jumlah grapheme {total_g} melebihi had 300.",
            }
            continue

        ok_sem, sem_msg, vec_shard = check_semantic_and_history_uniqueness(
            candidate_story=fitted_story,
            topic_key=topic_key,
            recent=recent,
            now_epoch=now_epoch,
        )
        last_diag = {
            "attempt": attempt,
            "elapsed_sec": inf["elapsed_sec"],
            "completion_tokens": inf["completion_tokens"],
            "tok_per_sec": inf["tok_per_sec"],
            "post_graphemes": total_g,
            "status": sem_msg,
            "vector_shard": vec_shard,
        }

        if ok_sem:
            story_hash = hashlib.sha256(fitted_story.lower().encode("utf-8")).hexdigest()
            return True, {
                "persona_ref": self_ref,
                "topic_key": topic_key,
                "story_bm": fitted_story,
                "final_post_text": final_post_text,
                "post_graphemes": total_g,
                "post_utf8_bytes": len(final_post_text.encode("utf-8")),
                "story_hash": story_hash,
                "vector_shard": vec_shard,
                "metrics": last_diag,
            }

    return False, {"error": "Gagal menjana hantaran Bluesky yang melepasi semakan kualiti.", "metrics": last_diag}


# ==============================================================================
# 9. PENERBIT AT PROTOCOL BLUESKY (POST UTAMA + BALASAN PERTAMA THREAD)
# ==============================================================================
class BlueskyATProtoPublisher:
    def __init__(self, handle: str, app_password: str, pds_url: str = BSKY_PDS_URL) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.pds_url = pds_url.rstrip("/")
        self.session: Optional[Dict[str, Any]] = None

    def create_session(self) -> Dict[str, Any]:
        url = f"{self.pds_url}/xrpc/com.atproto.server.createSession"
        resp = requests.post(
            url,
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({resp.status_code}): {json.dumps(data)}")
        self.session = data
        return data

    def _post_record(
        self,
        text: str,
        reply_ref: Optional[Dict[str, Dict[str, str]]] = None,
        external_card: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        if count_graphemes(text) > BSKY_HARD_LIMIT:
            raise ValueError(f"Teks melebihi had mutlak 300 grapheme ({count_graphemes(text)}).")

        if not self.session:
            self.create_session()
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
        if reply_ref:
            record_obj["reply"] = reply_ref
        if external_card and external_card.get("uri"):
            record_obj["embed"] = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": external_card["uri"],
                    "title": external_card.get("title", "Koleksi Game & Aksesori PS2 Retro Malaysia"),
                    "description": external_card.get("description", "Set Plug & Play PS2 siap game pilihan di Shopee Malaysia."),
                },
            }

        url = f"{self.pds_url}/xrpc/com.atproto.repo.createRecord"
        headers = {"Authorization": f"Bearer {self.session['accessJwt']}"}
        payload = {
            "repo": self.session["did"],
            "collection": "app.bsky.feed.post",
            "record": record_obj,
        }

        resp = requests.post(url, headers=headers, json=payload, timeout=30)
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal terbit rekod Bluesky ({resp.status_code}): {json.dumps(data)}")

        return {"uri": str(data["uri"]), "cid": str(data["cid"])}

    def publish_post_with_first_reply(
        self,
        main_text: str,
        reply_text: str,
        product_card: Optional[Dict[str, str]] = None,
        link_in_post: bool = False,
    ) -> Dict[str, str]:
        root_card = product_card if (product_card and link_in_post) else None
        reply_card = product_card if (product_card and not link_in_post) else None
        root_res = self._post_record(text=main_text, reply_ref=None, external_card=root_card)
        time.sleep(3.0)
        reply_ref = {
            "root": {"uri": root_res["uri"], "cid": root_res["cid"]},
            "parent": {"uri": root_res["uri"], "cid": root_res["cid"]},
        }
        reply_res = self._post_record(text=reply_text, reply_ref=reply_ref, external_card=reply_card)
        return {
            "post_uri": root_res["uri"],
            "post_cid": root_res["cid"],
            "reply_uri": reply_res["uri"],
            "reply_cid": reply_res["cid"],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="B11: Bluesky Persona & Shopee Affiliate Auto-Poster")
    parser.add_argument("--dry-run", action="store_true", help="Uji penjanaan tanpa menerbitkan ke Bluesky sebenar.")
    parser.add_argument(
        "--mode",
        type=str,
        default="",
        help="Paksa mod kandungan (PROMO_IN_POST, PROMO_IN_REPLY, COMMUNITY_NO_LINK).",
    )
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood (M1_FAKTA_TEKNIKAL, M2_ULASAN_KOLEKTOR, M3_SEMBANG_KOMUNITI, M4_NOSTALGIA_EKSPRESIF).",
    )
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk game tertentu daripada katalog Skraper PS2.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = redis_sharded.acquire_lock("b11_bsky_post", ttl_seconds=420)
        if not lock_token:
            console.print("[bold yellow]⚠️ Proses B11 lain sedang berjalan. Menghentikan larian ini.[/bold yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        brain = BlueskyBrainCoordinator()
        recent = brain.get_recent_history(limit=20)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: BLUESKY AUTO-PUBLISHER (B11)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | {now_myt.strftime('%Y-%m-%d %H:%M:%S MYT')}\n"
                "Nisbah Kandungan: 80% Dunia PS2 & Produk Shopee / 20% Komuniti Tanpa Link | 100% Thread Hidup[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih mod kandungan (80% Promo+PS2 / 20% Komuniti), mood, sudut cerita & pembuka ayat
        post_mode = brain.choose_post_mode_80_20(recent=recent, forced_mode=args.mode)
        chosen_mood = brain.choose_fresh_mood(recent=recent, forced_mood=args.mood)
        chosen_angle = brain.choose_fresh_angle(recent=recent, post_mode=post_mode, forced_game=args.game)
        chosen_opener = brain.choose_fresh_opener(recent=recent)

        game_rec: Optional[Dict[str, Any]] = None
        if chosen_angle["use_game"] or args.game.strip():
            game_rec = brain.pick_grounded_game(recent=recent, forced_title=args.game)

        # Produk Shopee dipilih hanya untuk mod 80% (PROMO_IN_POST / PROMO_IN_REPLY)
        product_rec: Optional[Dict[str, Any]] = None
        if post_mode in ("PROMO_IN_POST", "PROMO_IN_REPLY"):
            product_rec = brain.pick_rotating_shopee_product(recent=recent)

        reply_text, reply_var_idx = brain.build_lively_first_reply(
            post_mode=post_mode,
            product=product_rec,
            recent=recent,
        )

        plan_tbl = Table(title="1. Pelan Kandungan Bluesky (Otak Memori & Giliran)", box=box.ROUNDED, header_style="bold yellow")
        plan_tbl.add_column("Komponen", style="bold white")
        plan_tbl.add_column("Pilihan Sesi Ini", style="cyan")
        plan_tbl.add_row("Mod Kandungan (80/20)", post_mode)
        plan_tbl.add_row(
            "Mood Penalaan 4B",
            f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']}, top_p={chosen_mood['top_p']}, top_k={chosen_mood['top_k']})",
        )
        plan_tbl.add_row("Sudut Cerita (20 Pilihan)", f"{chosen_angle['angle_id']} :: {chosen_angle['label']}")
        plan_tbl.add_row("Gaya Pembuka Ayat (14)", chosen_opener["opener_id"])
        plan_tbl.add_row(
            "Rujukan Game",
            f"{game_rec['title']} ({game_rec['release_year']})" if game_rec else "Trivia & Nostalgia Ekosistem PS2",
        )
        plan_tbl.add_row(
            "Produk Shopee",
            f"{product_rec['product_code']} ({product_rec['storage_tier']})" if product_rec else "TIADA (Mod 20% Komuniti Tanpa Link)",
        )
        console.print(plan_tbl)

        # 2. Jana post utama secara stateless (1 tugasan = 1 panggilan)
        with console.status("[bold cyan]Menjana hantaran Bluesky natural (Stateless 1-Call + Semakan Vector)...[/bold cyan]"):
            ok_gen, gen_pkg = generate_and_pack_bluesky_post(
                post_mode=post_mode,
                mood=chosen_mood,
                angle=chosen_angle,
                opener=chosen_opener,
                game_rec=game_rec,
                product=product_rec,
                recent=recent,
                now_epoch=now_epoch,
            )
        llm_engine.unload()

        if not ok_gen:
            console.print(f"[bold red]❌ Gagal menjana hantaran Bluesky: {gen_pkg}[/bold red]")
            sys.exit(1)

        bm = gen_pkg["metrics"]
        post_g = gen_pkg["post_graphemes"]
        reply_g = count_graphemes(reply_text)

        console.print(
            Panel(
                f"[bold yellow]POST UTAMA BLUESKY ({post_g} / 300 grapheme | {gen_pkg['post_utf8_bytes']} UTF-8 bytes):[/bold yellow]\n"
                f"[white]{gen_pkg['final_post_text']}[/white]\n\n"
                f"[bold green]BALASAN PERTAMA HIDUP ({reply_g} / 300 grapheme):[/bold green]\n"
                f"[cyan]{reply_text}[/cyan]\n\n"
                f"[dim]Metrik LLM: {bm['elapsed_sec']}s ({bm['tok_per_sec']} tok/s, cubaan #{bm['attempt']}) | {bm['status']}[/dim]",
                title="2. Pratonton Post & Balasan Pertama Bluesky",
                border_style="green",
            )
        )

        # 3. Terbit ke Bluesky (AT Protocol) jika bukan --dry-run
        bsky_res = {
            "post_uri": "DRY_RUN",
            "post_cid": "DRY_RUN",
            "reply_uri": "DRY_RUN",
            "reply_cid": "DRY_RUN",
        }
        if not args.dry_run:
            with console.status("[bold cyan]Menerbitkan post utama & balasan pertama ke Bluesky...[/bold cyan]"):
                publisher = BlueskyATProtoPublisher(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
                card_meta = (
                    {
                        "uri": str(product_rec["shopee_url"]).strip(),
                        "title": f"{format_tier_label(str(product_rec['storage_tier']))} ({product_rec['game_count_hint']})",
                        "description": "Set Plug & Play PS2 siap game pilihan sendiri — sesuai untuk PS2 Fat & Slim.",
                    }
                    if product_rec
                    else None
                )
                bsky_res = publisher.publish_post_with_first_reply(
                    main_text=gen_pkg["final_post_text"],
                    reply_text=reply_text,
                    product_card=card_meta,
                    link_in_post=(post_mode == "PROMO_IN_POST"),
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE BLUESKY![/bold green]\n"
                f"• Post URI  : [white]{bsky_res['post_uri']}[/white]\n"
                f"• Reply URI : [white]{bsky_res['reply_uri']}[/white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Bluesky.[/yellow]")

        # 4. Simpan ke Otak Pangkalan Data `ps2_bsky_posts_history.db`, Vector & Redis
        final_record = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "post_mode": post_mode,
            "mood_id": chosen_mood["mood_id"],
            "angle_id": chosen_angle["angle_id"],
            "opener_id": chosen_opener["opener_id"],
            "game_title": game_rec["title"] if game_rec else "",
            "story_bm": gen_pkg["story_bm"],
            "final_post_text": gen_pkg["final_post_text"],
            "post_graphemes": post_g,
            "story_hash": gen_pkg["story_hash"],
            "shopee_product_code": product_rec["product_code"] if product_rec else "",
            "shopee_url": product_rec["shopee_url"] if product_rec else "",
            "reply_variant_idx": reply_var_idx,
            "reply_text": reply_text,
            "reply_graphemes": reply_g,
            "bsky_post_uri": bsky_res["post_uri"],
            "bsky_post_cid": bsky_res["post_cid"],
            "bsky_reply_uri": bsky_res["reply_uri"],
            "bsky_reply_cid": bsky_res["reply_cid"],
            "vector_shard": gen_pkg["vector_shard"],
            "llm_metrics": bm,
        }

        if not args.dry_run:
            vec_uid = f"ps2n_b11_{now_epoch}_{gen_pkg['story_hash'][:10]}"
            brain.record_published_post(record=final_record, vec_uid=vec_uid)
            console.print("[bold green]✅ Rekod disimpan ke data/ps2_bsky_posts_history.db, Upstash Vector & Redis.[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
    finally:
        if lock_token:
            redis_sharded.release_lock("b11_bsky_post", lock_token)


if __name__ == "__main__":
    main()