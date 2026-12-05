#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - THREADS PERSONA & AFFILIATE AUTO-POSTER (T11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T11_threads_text_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Enjin Penerbitan Teks Harian Threads (@ps2retro.my) Tanpa Media (Graph API v1.0):
#    - Kawalan ketat 440–490 aksara (di bawah had mutlak 500 aksara Threads) pada
#      sempadan noktah lengkap (., !, ?) tanpa ayat tergantung.
#    - 1 Topic Tag boleh klik (`PS2Malaysia`, `RetroGaming`, `PlayStation2`,
#      `PS2RetroNostalgia`) melalui medan rasmi `topic_tag`.
# 2. Otak Memori & Anti-Halusinasi Model 4B (Stateless 1-Task 1-Call):
#    - 4 Mood Penalaan Stabil (temp=0.30 hingga 0.52), 20 sudut cerita PS2,
#      14 gaya pembuka ayat berbeza, `llm.reset()` + `/no_think`, dan penapis
#      Bahasa Melayu Malaysia `T03_threads_bm_language_guard.py`.
# 3. Pengasingan Pangkalan Data SQLite3 Sifar Konflik Git:
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_threads_text_posts_history.db` sahaja.
#    - `ps2_skraper_catalog.db` & `ps2_shopee_products.db` dibuka secara READ-ONLY
#      (`?mode=ro`) sahaja; skor penggiliran diuruskan melalui Upstash Redis (X04).
# 4. Bebenang 2-Peringkat (Pos Utama + Balasan Pertama `reply_to_id`):
#    - Pos Utama (440–490 aksara): Cerita/trivia/sinopsis PS2 bebas 100% pautan luar.
#    - Balasan #1 (440–490 aksara): 80% promosi produk Shopee bergilir (`PROMO_IN_REPLY`)
#      / 20% soalan interaksi komuniti tanpa pautan (`COMMUNITY_NO_LINK`).
# ==============================================================================

import argparse
import hashlib
import importlib.util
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
# LALUAN PROJEK & PEMUATAN MODUL TERAS (X01, X04, X05, X06, T02, T03)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR):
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


cfg: Any = _load_module("X01_config", ENGINE_01_DIR / "X01_config.py")
x04: Any = _load_module("X04_redis_sharded", ENGINE_01_DIR / "X04_redis_sharded.py")
x05: Any = _load_module("X05_vector_sharded", ENGINE_01_DIR / "X05_vector_sharded.py")
x06: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")

# Pastikan X04/X05 tidak menulis ke ps2_sqlite_ledger.db supaya hanya DB T11 disentuh
for _mod in (x04, x05):
    _ledger_obj = getattr(_mod, "ledger_db", None)
    if _ledger_obj is not None and hasattr(_ledger_obj, "record_account_activity"):
        _ledger_obj.record_account_activity = lambda *a, **kw: None

PS2RedisShardedManager: Any = getattr(x04, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(x05, "PS2VectorShardedManager")
llm_engine: Any = getattr(x06, "llm_engine")

# Ruang nama Redis & Vector terasing khusus untuk T11 (Threads Text Persona)
threads_text_redis = PS2RedisShardedManager(namespace="ps2n_threads_text")
threads_text_vector = PS2VectorShardedManager(namespace="ps2n_threads_text")


# ==============================================================================
# KONFIGURASI THREADS, HAD AKSARA (440–490) & LALUAN PANGKALAN DATA
# ==============================================================================
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"

THREADS_MIN_CHARS: int = 440
THREADS_MAX_CHARS: int = 490
THREADS_HARD_LIMIT: int = 500
THREADS_MAX_TOKENS: int = 2500

# Ambang Penapis Semantik Vector & Redis (60 Hari Tepat / 5 Hari 90% Serupa)
EXACT_MATCH_THRESHOLD: float = 0.95
EXACT_COOLDOWN_DAYS: int = 60
SIMILAR_MATCH_THRESHOLD: float = 0.90
SIMILAR_COOLDOWN_DAYS: int = 5

# Nisbah Balasan Pertama: 80% Promosi Shopee Bergilir / 20% Interaksi Komuniti
PROMO_REPLY_RATIO: float = 0.80

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# Fail .db READ/WRITE EKSKLUSIF untuk T11 sahaja
THREADS_TEXT_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_threads_text_posts_history.db"

# Fail .db READ-ONLY (?mode=ro) — DILARANG KERAS TULIS/UBAH
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"

LAST_OUTPUT_JSON: Path = TEMP_DIR / "t11_last_threads_post.json"

MYT = timezone(timedelta(hours=8))

TOPIC_TAGS_POOL: Tuple[str, ...] = (
    "PS2Malaysia",
    "RetroGaming",
    "PlayStation2",
    "PS2RetroNostalgia",
)

HEADER_EMOJI_BANNERS: List[Tuple[str, str]] = [
    ("🎮", "🕹️"),
    ("🕹️", "✨"),
    ("💾", "🎮"),
    ("📺", "🔥"),
    ("📀", "⚡"),
    ("🏆", "🎮"),
    ("👾", "🕹️"),
    ("💎", "✨"),
]


# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK MODEL 4B (temp=0.30 hingga 0.52)
# ==============================================================================
STABILIZED_4_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Trivia Konsol Ketat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "instruction": (
            "Nada santai tetapi berfakta tepat macam abang otai PS2 berkongsi trivia atau tip "
            "perkakasan sebenar. Terus kepada isi penting tanpa ayat meleret."
        ),
    },
    {
        "mood_id": "M2_ULASAN_KOLEKTOR",
        "label": "Mood 2 :: Perspektif Kolektor Retro",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "instruction": (
            "Nada seorang pengumpul konsol PS2 berusia 35 tahun di Malaysia yang menghargai khazanah "
            "permainan klasik dan berkongsi pandangan jujur dari pengalaman sendiri."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Santai & Pancing Balasan",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "instruction": (
            "Nada borak santai macam kawan lama di kedai game yang suka bertanya pendapat atau tabiat "
            "pemain PS2 zaman dulu."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_EKSPRESIF",
        "label": "Mood 4 :: Imbauan Memori Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "instruction": (
            "Nada penceritaan hidup yang menggamit semula suasana ruang tamu, bunyi TV kotak, dan "
            "kenangan zaman sekolah era PlayStation 2."
        ),
    },
]


# ==============================================================================
# 2. EMPAT BELAS (14) GAYA PEMBUKA AYAT BERBEZA (ANTI-TEMPLATE / ANTI-"GENG,")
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
        "guide": "Mulakan dengan pengalaman peribadi atau tabiat lucu pemain PS2 (contoh: 'Sampai hari ni masih terngiang...', 'Antara detik paling mendebarkan...').",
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
# 3. DUA PULUH (20) SUDUT CERITA DUNIA PS2 (BERVARIASI & BERFAKTA)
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

POST1_FOOTER_TEMPLATES: List[str] = [
    "\n\n🧵 Sembang lanjut & perkongsian komuniti ada di balasan bawah 👇",
    "\n\n💬 Apa pandangan korang pasal ni? Sambung sembang kat balasan bawah 👇",
    "\n\n🕹️ Tengok balasan pertama kat bawah untuk sembang lanjut dengan geng PS2 👇",
    "\n\n✨ Korang ada pengalaman sama zaman PS2 dulu? Kongsi kat bawah 👇",
]

MAIN_POST_PADDING_POOL: List[str] = [
    "Bagi peminat PlayStation 2 di Malaysia, perkara kecil macam inilah yang membuatkan konsol era 2000-an terus kekal istimewa sampai hari ini.",
    "Walaupun konsol moden sekarang jauh lebih canggih, kepuasan menghidupkan semula PS2 di ruang tamu tetap memberikan rasa nostalgia yang sukar diganti.",
    "Ramai geng 30-an di seluruh negara masih menjaga rapi konsol lama mereka supaya khazanah zaman sekolah ini terus boleh dilayan bersama keluarga.",
    "Setiap kali bercerita semula tentang ekosistem PlayStation 2, pasti teringat suasana lepak bersama kawan-kawan sambil bergilir memegang DualShock 2.",
    "Ketahanan perkakasan serta kepelbagaian judul klasik menjadikan PS2 terus relevan sebagai ruang hiburan santai tanpa gangguan iklan atau internet.",
]

MICRO_CLOSERS: List[str] = [
    "Memang menggamit kenangan zaman sekolah dulu.",
    "Khazanah PlayStation 2 memang wajar terus dijaga.",
    "Nostalgia era 2000-an sentiasa segar dalam ingatan.",
    "Minat peminat PS2 di Malaysia memang tak pernah padam.",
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
        "💬 Kalau korang keluarkan semula konsol PlayStation 2 hari ni, tajuk pertama apa yang wajib korang "
        "buka dulu? Min sendiri masih teringat suasana lepak depan TV kotak sambil bergilir-gilir memegang "
        "DualShock 2 dengan kawan-kawan lepas habis waktu sekolah dulu. Cuba kongsi tajuk paling melekat "
        "dalam ingatan korang kat ruangan balas!"
    ),
    (
        "🕹️ Jujur sikit, masa zaman sekolah dulu korang jenis jaga cakera game dalam bekas kemas atau jenis "
        "tindih atas konsol sampai calar? Setiap kali bunyi kipas berpusing masa skrin loading, hati memang "
        "berdebar takut keluar skrin merah amaran. Apa petua paling pelik korang pernah cuba masa zaman PS2 dulu?"
    ),
    (
        "💾 Siapa kat sini masih simpan Memory Card 8MB lama dengan fail save data zaman sekolah dulu? "
        "Kadang-kadang bila buka balik senarai ikon 3D dalam pelayar kad memori tu, terus teringat betapa "
        "gigihnya kita berjaga malam semata-mata nak habiskan misi terakhir. Game apa yang paling sayang nak padam?"
    ),
    (
        "📺 Antara PS2 Fat yang teguh dengan PS2 Slim yang nipis dan ringan, model mana satu yang pernah "
        "berjasa kat ruang tamu rumah korang? Sampai hari ni reka bentuk kedua-dua model tersebut masih nampak "
        "klasik bila diletakkan sebelah TV. Kongsikan kisah konsol pertama korang kat ruangan balas!"
    ),
    (
        "🔥 Antara bola sepak klasik, lumba kereta jalanan, aksi pengembaraan dengan RPG panjang, genre mana "
        "yang paling banyak habiskan masa cuti sekolah korang dulu? Zaman sebelum internet laju dulu, segala "
        "rahsia dan kod cheat memang bergantung pada buku latihan tulisan tangan. Cerita sikit pengalaman korang!"
    ),
    (
        "🎯 Kalau korang buka semula kedai game sewa RM2 sejam macam zaman awal 2000-an, tiga tajuk permainan "
        "PS2 apa yang wajib dipasang pada setiap skrin TV? Dulu setiap kali lalu depan kedai game, sorakan "
        "pemain multiplayer memang buat kaki automatik berhenti menjenguk. Kongsikan senarai wajib korang!"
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
# 4. PENGURUS PANGKALAN DATA EKSKLUSIF T11 (`ps2_threads_text_posts_history.db`)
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


def _clean_skraper_title(raw_title: str) -> str:
    t = re.sub(r"\s+", " ", raw_title).strip()
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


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


class ThreadsTextBrainCoordinator:
    """
    Pengurus pangkalan data eksklusif untuk T11:
    - Baca & Tulis EKSKLUSIF: `data/ps2_threads_text_posts_history.db`.
    - Baca Sahaja (?mode=ro): `ps2_skraper_catalog.db` & `ps2_shopee_products.db`.
    """

    def __init__(self, db_path: Path = THREADS_TEXT_HISTORY_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS threads_text_post_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    persona_ref TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    mood_id TEXT NOT NULL,
                    angle_id TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    topic_tag TEXT DEFAULT '',
                    game_title TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    final_post_text TEXT NOT NULL,
                    post_chars INTEGER NOT NULL,
                    story_hash TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    reply_text TEXT NOT NULL,
                    reply_chars INTEGER NOT NULL,
                    threads_post_id TEXT DEFAULT '',
                    threads_reply_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ttph_epoch ON threads_text_post_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ttph_hash ON threads_text_post_history(story_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ttph_angle ON threads_text_post_history(angle_id)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen_hashes: Set[str] = set()

        try:
            r_items = threads_text_redis.get_rolling_history(stream="threads_text", limit=limit)
            for obj in r_items:
                if isinstance(obj, dict):
                    h = str(obj.get("story_hash", ""))
                    if h and h not in seen_hashes:
                        seen_hashes.add(h)
                        records.append(obj)
        except Exception:
            pass

        if self.db_path.exists():
            conn = sqlite3.connect(str(self.db_path))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT posted_at_iso, posted_epoch, persona_ref, reply_mode, mood_id,
                           angle_id, opener_id, topic_tag, game_title, story_bm,
                           story_hash, shopee_product_code, shopee_url
                    FROM threads_text_post_history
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

    def choose_reply_mode_80_20(self, recent: List[Dict[str, Any]], forced_mode: str = "") -> str:
        valid = ("PROMO_IN_REPLY", "COMMUNITY_NO_LINK")
        if forced_mode and forced_mode.upper() in valid:
            return forced_mode.upper()

        last_10 = [str(r.get("reply_mode", "")) for r in recent[:10]]
        if len(last_10) >= 4 and last_10.count("COMMUNITY_NO_LINK") == 0:
            return "COMMUNITY_NO_LINK"

        return "PROMO_IN_REPLY" if (random.random() < PROMO_REPLY_RATIO) else "COMMUNITY_NO_LINK"

    def choose_fresh_angle(self, recent: List[Dict[str, Any]], reply_mode: str, forced_game: str = "") -> Dict[str, Any]:
        if forced_game.strip():
            return next((a for a in PS2_STORY_ANGLES if a["use_game"]), PS2_STORY_ANGLES[6])

        used_angles = [str(r.get("angle_id", "")) for r in recent[:12] if r.get("angle_id")]
        last_angle = used_angles[0] if used_angles else ""

        pool = [a for a in PS2_STORY_ANGLES if a["angle_id"] != last_angle]
        if reply_mode == "COMMUNITY_NO_LINK":
            comm_pool = [a for a in pool if not a["allow_product_pitch"] or a["use_game"]]
            if comm_pool:
                pool = comm_pool

        by_id = {a["angle_id"]: a for a in pool}
        picked_id = threads_text_redis.pick_least_used_item(
            pool_name="t11_story_angles",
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
            m = next((x for x in STABILIZED_4_MOODS if x["mood_id"].lower() == forced_mood.strip().lower()), None)
            if m:
                return m
        last_mood = str(recent[0].get("mood_id", "")) if recent else ""
        avail = [m for m in STABILIZED_4_MOODS if m["mood_id"] != last_mood] or STABILIZED_4_MOODS
        return random.choice(avail)

    def pick_grounded_game_readonly(self, recent: List[Dict[str, Any]], forced_title: str = "") -> Dict[str, Any]:
        """Membaca `data/ps2_skraper_catalog.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        recent_games = {str(r.get("game_title", "")).strip().lower() for r in recent[:20] if r.get("game_title")}
        pool: List[Dict[str, Any]] = []

        if SKRAPER_DB_PATH.exists():
            ro_uri = f"file:{SKRAPER_DB_PATH.resolve()}?mode=ro"
            conn = sqlite3.connect(ro_uri, uri=True)
            conn.row_factory = sqlite3.Row
            try:
                if forced_title.strip():
                    row = conn.execute(
                        """
                        SELECT title, genre, release_year, developer, publisher, synopsis_en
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
                            "release_year": str(d.get("release_year") or "Era PS2"),
                            "developer": str(d.get("developer") or ""),
                            "publisher": str(d.get("publisher") or ""),
                            "synopsis": t03.normalize_mojibake_text(str(d.get("synopsis_en") or ""))[:420],
                        }

                rows = conn.execute(
                    """
                    SELECT title, genre, release_year, developer, publisher, synopsis_en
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
                            "release_year": str(d.get("release_year") or "Era PS2"),
                            "developer": str(d.get("developer") or ""),
                            "publisher": str(d.get("publisher") or ""),
                            "synopsis": t03.normalize_mojibake_text(str(d.get("synopsis_en") or ""))[:420],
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
                "developer": "Rockstar North",
                "publisher": "Rockstar Games",
                "synopsis": "CJ kembali ke Los Santos pada awal 90-an untuk menyelamatkan keluarganya dan menyatukan semula jalanan San Andreas.",
            },
            {
                "title": "Need for Speed: Most Wanted",
                "genre": "Racing",
                "release_year": "2005",
                "developer": "EA Black Box",
                "publisher": "Electronic Arts",
                "synopsis": "Berlumba menentang 15 pelumba Blacklist di Rockport City sambil mengelak sekatan polis untuk merampas semula BMW M3 GTR.",
            },
            {
                "title": "God of War II",
                "genre": "Action-Adventure",
                "release_year": "2007",
                "developer": "Santa Monica Studio",
                "publisher": "Sony Computer Entertainment",
                "synopsis": "Dikhianati Zeus, Kratos mengembara ke Island of Creation mencari Sisters of Fate demi mengubah takdirnya.",
            },
        ]
        fresh_fb = [g for g in fallback_games if g["title"].lower() not in recent_games] or fallback_games
        return random.choice(fresh_fb)

    def pick_rotating_shopee_product_readonly(self, recent: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Membaca `data/ps2_shopee_products.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        if not SHOPEE_DB_PATH.exists():
            raise FileNotFoundError(f"Fail pangkalan data Shopee tidak ditemui: {SHOPEE_DB_PATH}")

        recent_codes = [str(r.get("shopee_product_code", "")) for r in recent[:6] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""

        ro_uri = f"file:{SHOPEE_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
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
            raise RuntimeError("Tiada produk aktif dalam data/ps2_shopee_products.db.")

        pool = [r for r in rows if r["product_code"] != last_code] or rows
        fresh = [r for r in pool if r["product_code"] not in recent_codes[:5]]
        working = fresh if fresh else pool

        by_code = {r["product_code"]: r for r in working}
        picked_code = threads_text_redis.pick_least_used_item(
            pool_name="t11_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:5],
        )
        if picked_code and picked_code in by_code:
            return by_code[picked_code]
        return working[0]

    def record_published_post(self, record: Dict[str, Any], vec_uid: str) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO threads_text_post_history (
                    posted_at_iso, posted_epoch, run_env, persona_ref, reply_mode,
                    mood_id, angle_id, opener_id, topic_tag, game_title,
                    story_bm, final_post_text, post_chars, story_hash,
                    shopee_product_code, shopee_url, reply_text, reply_chars,
                    threads_post_id, threads_reply_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["posted_at_iso"],
                    record["posted_epoch"],
                    record["run_env"],
                    record["persona_ref"],
                    record["reply_mode"],
                    record["mood_id"],
                    record["angle_id"],
                    record["opener_id"],
                    record["topic_tag"],
                    record["game_title"],
                    record["story_bm"],
                    record["final_post_text"],
                    record["post_chars"],
                    record["story_hash"],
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
        _clean_wal(self.db_path)

        try:
            threads_text_vector.upsert_story_vector(
                post_uid=vec_uid,
                game_title=record["game_title"] or record["angle_id"],
                story_text=record["story_bm"],
                extra_meta={
                    "platform": "threads_text",
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "story_hash": record["story_hash"],
                    "reply_mode": record["reply_mode"],
                    "angle_id": record["angle_id"],
                    "shopee_product_code": record["shopee_product_code"],
                },
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Vector T11: {exc}[/yellow]")

        try:
            threads_text_redis.save_published_post(
                post_uid=vec_uid,
                post_meta={
                    "platform": "threads_text",
                    "published_at": record["posted_epoch"],
                    "reply_mode": record["reply_mode"],
                    "angle_id": record["angle_id"],
                    "game_title": record["game_title"],
                    "shopee_product_code": record["shopee_product_code"],
                    "threads_post_id": record["threads_post_id"],
                    "threads_reply_id": record["threads_reply_id"],
                },
                dedup_fingerprint=record["story_hash"],
                dedup_ttl_seconds=EXACT_COOLDOWN_DAYS * 86400,
            )
            threads_text_redis.increment_rotation_score("t11_story_angles", record["angle_id"])
            if record["shopee_product_code"]:
                threads_text_redis.increment_rotation_score("t11_shopee_products", record["shopee_product_code"])
            threads_text_redis.push_rolling_history(
                record={
                    "post_uid": vec_uid,
                    "posted_at_iso": record["posted_at_iso"],
                    "posted_epoch": record["posted_epoch"],
                    "reply_mode": record["reply_mode"],
                    "mood_id": record["mood_id"],
                    "angle_id": record["angle_id"],
                    "opener_id": record["opener_id"],
                    "game_title": record["game_title"],
                    "story_bm": record["story_bm"],
                    "story_hash": record["story_hash"],
                    "shopee_product_code": record["shopee_product_code"],
                },
                stream="threads_text",
                max_items=30,
                also_push_global=False,
            )
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan Redis T11: {exc}[/yellow]")


# ==============================================================================
# 5. PENJANAAN TEKS 440–490 AKSARA (QWEN 3.5 4B STATELESS + PENAPIS T03)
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
        r"^(?:kapsyen|cerita|hasil|output|post|ayat|balasan|komen|admin|min|threads)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+|eh\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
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
    for pad_sent in pads:
        if len(body) >= min_body:
            break
        if pad_sent in used_sentences:
            continue
        candidate_body = f"{body} {pad_sent}".strip()
        if len(candidate_body) <= max_body:
            body = candidate_body
            used_sentences.add(pad_sent)

    closers = list(micro_closers)
    random.shuffle(closers)
    for mc_sent in closers:
        if len(body) >= min_body:
            break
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


def check_t11_semantic_cooldown(
    candidate_story: str,
    topic_key: str,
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
            return False, f"Ditolak: Ayat 100% sama pernah dipost T11 {age_days:.1f} hari lalu.", 0

        prev_tokens = set(re.findall(r"\b[a-z0-9]{3,}\b", prev_story))
        if cand_tokens and prev_tokens:
            jaccard = len(cand_tokens & prev_tokens) / max(1, len(cand_tokens | prev_tokens))
            if jaccard >= SIMILAR_MATCH_THRESHOLD and age_days < SIMILAR_COOLDOWN_DAYS:
                return False, f"Ditolak: Pertindihan kata {jaccard*100:.0f}% dalam {age_days:.1f} hari.", 0

    try:
        is_dup, dup_match, vec_shard = threads_text_vector.check_semantic_duplicate(
            game_title=f"threads_text:{topic_key[:60]}",
            candidate_story=candidate_story,
            similarity_threshold=SIMILAR_MATCH_THRESHOLD,
            exact_threshold=EXACT_MATCH_THRESHOLD,
            exact_cooldown_days=EXACT_COOLDOWN_DAYS,
            similar_cooldown_days=SIMILAR_COOLDOWN_DAYS,
            now_epoch=now_epoch,
        )
        if is_dup and isinstance(dup_match, dict):
            reason = dup_match.get("block_reason") or "Persamaan tinggi dalam tempoh sekatan."
            return False, f"Ditolak Vector T11 (#{vec_shard}): {reason}", vec_shard
        return True, f"Lulus Semantik Vector T11 (Shard #{vec_shard})", vec_shard
    except Exception as exc:
        return True, f"Lulus (Amaran Vector: {exc})", 0


def _invoke_stateless_single_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = THREADS_MAX_TOKENS,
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

        msg_obj = resp["choices"][0]["message"]
        raw_text = str(msg_obj.get("content") or "")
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


def generate_threads_main_post_440_to_490(
    mood: Dict[str, Any],
    angle: Dict[str, Any],
    opener: Dict[str, str],
    game_rec: Optional[Dict[str, Any]],
    recent: List[Dict[str, Any]],
    now_epoch: int,
    used_sentences: Set[str],
) -> Dict[str, Any]:
    """
    Menjana Pos Utama Threads (440–490 aksara, 0 pautan luar) dalam Bahasa Melayu Malaysia
    menggunakan panggilan stateless 1-tugasan 1-panggilan (`llm.reset()` + `/no_think`).
    """
    self_ref = random.choice(["admin", "min"])
    em1, em2 = random.choice(HEADER_EMOJI_BANNERS)

    if game_rec:
        header_title = f"{game_rec['title']} ({game_rec['release_year']})"
        topic_key = game_rec["title"]
        fact_block = (
            f"TAJUK GAME PS2: {game_rec['title']} ({game_rec['release_year']})\n"
            f"GENRE: {game_rec['genre']}\n"
            f"SINOPSIS RASMI: {game_rec['synopsis']}\n"
            f"SUDUT CERITA: {angle['facts']}"
        )
    else:
        header_title = angle["label"]
        topic_key = angle["label"]
        fact_block = f"TOPIK PS2: {angle['label']}\nFAKTA SEBENAR: {angle['facts']}"

    header_line = f"{em1} {header_title} {em2}\n\n"
    footer_block = random.choice(POST1_FOOTER_TEMPLATES)

    target_body_min = max(270, THREADS_MIN_CHARS - len(header_line) - len(footer_block))
    target_body_max = max(target_body_min + 25, THREADS_MAX_CHARS - len(header_line) - len(footer_block))

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai PlayStation 2 di Malaysia yang mengendalikan akaun Threads "
        "'PS2 Retro Nostalgia' (@ps2retro.my). Tulis dengan bahasa Melayu Malaysia yang santai, "
        "semula jadi, dan mudah difahami macam borak dengan kawan lama.\n\n"
        f"MOOD ({mood['label']}): {mood['instruction']}\n"
        f"GAYA PEMBUKA ({opener['opener_id']}): {opener['guide']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"1. Tulis 2 hingga 3 ayat lengkap sepanjang {target_body_min} hingga {target_body_max} aksara "
        "berpandukan fakta yang diberi.\n"
        f"2. Guna panggilan '{self_ref}' untuk diri sendiri dan 'korang' atau 'geng' untuk pembaca. "
        "Jangan mulakan ayat dengan 'Geng,' atau 'Halo'.\n"
        "3. Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa pautan URL, dan tanpa sapaan waktu.\n"
        "4. Pastikan setiap ayat ditutup kemas dengan tanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"{fact_block}\n\n"
        f"Tulis catatan Threads Bahasa Melayu Malaysia sepanjang {target_body_min}-{target_body_max} aksara "
        "mengikut gaya pembuka di atas sekarang:"
    )

    chosen_body = ""
    vec_shard = 0
    last_diag: Dict[str, Any] = {}

    for attempt in range(1, 6):
        inf = _invoke_stateless_single_call(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=mood,
            max_tokens=THREADS_MAX_TOKENS,
        )
        raw_out = str(inf.get("raw_text") or "")
        if _is_meta_refusal_or_chatter(raw_out):
            last_diag = {"attempt": attempt, "status": "Ditolak anti-bantahan AI"}
            continue

        cleaned = _clean_narrative_with_t03(raw_out, self_ref=self_ref)
        ok_bm, bm_reason = t03.validate_clean_bm_text(cleaned)
        if not ok_bm or len(cleaned) < 170:
            last_diag = {"attempt": attempt, "status": f"Tapisan BM: {bm_reason}"}
            continue

        ok_sem, sem_msg, v_shard = check_t11_semantic_cooldown(
            candidate_story=cleaned,
            topic_key=topic_key,
            recent_posts=recent,
            now_epoch=now_epoch,
        )
        last_diag = {
            "attempt": attempt,
            "elapsed_sec": inf.get("elapsed_sec", 0.0),
            "tok_per_sec": inf.get("tok_per_sec", 0.0),
            "status": sem_msg,
        }
        if not ok_sem:
            continue

        chosen_body = cleaned
        vec_shard = v_shard
        if len(cleaned) >= max(220, target_body_min - 40):
            break

    if not chosen_body:
        chosen_body = (
            f"{angle['facts']} Bagi {self_ref} dan rakan-rakan seangkatan era 2000-an di Malaysia, "
            f"perincian macam inilah yang membuatkan PlayStation 2 terus melekat dalam ingatan sampai hari ni."
        )

    final_post_text = _assemble_strict_440_to_490(
        header_line=header_line,
        narrative_body=chosen_body,
        footer_block=footer_block,
        padding_pool=MAIN_POST_PADDING_POOL,
        micro_closers=MICRO_CLOSERS,
        used_sentences=used_sentences,
    )
    story_hash = hashlib.sha256(final_post_text.lower().encode("utf-8")).hexdigest()

    return {
        "persona_ref": self_ref,
        "topic_key": topic_key,
        "story_bm": chosen_body,
        "final_post_text": final_post_text,
        "post_chars": len(final_post_text),
        "story_hash": story_hash,
        "vector_shard": vec_shard,
        "metrics": last_diag,
    }


def build_threads_first_reply_440_to_490(
    reply_mode: str,
    product: Optional[Dict[str, Any]],
    used_sentences: Set[str],
) -> str:
    """
    Membina Balasan #1 Threads tepat pada julat 440–490 aksara:
    - 80% `PROMO_IN_REPLY`: Promosi produk Shopee bergilir + pautan aktif.
    - 20% `COMMUNITY_NO_LINK`: Soalan interaksi komuniti tanpa sebarang pautan.
    """
    if reply_mode == "PROMO_IN_REPLY" and product is not None:
        short_prod = format_shopee_short_label(product)
        shopee_url = str(product["shopee_url"]).strip()
        head_text = random.choice(SHOPEE_REPLY_HEADS).format(short_product=short_prod)
        footer_link = f"\n\n👉 Semak butiran & stok di Shopee:\n{shopee_url}"
        return _assemble_strict_440_to_490(
            header_line="",
            narrative_body=head_text,
            footer_block=footer_link,
            padding_pool=SHOPEE_REPLY_PADDING_SENTENCES,
            micro_closers=MICRO_CLOSERS,
            used_sentences=used_sentences,
        )

    base_inter = random.choice(INTERACTION_REPLY_BLOCKS)
    return _assemble_strict_440_to_490(
        header_line="",
        narrative_body=base_inter,
        footer_block="",
        padding_pool=INTERACTION_PADDING_SENTENCES,
        micro_closers=MICRO_CLOSERS,
        used_sentences=used_sentences,
    )


# ==============================================================================
# 6. PENERBIT THREADS GRAPH API v1.0 (POS UTAMA TEKS + BALASAN #1)
# ==============================================================================
class ThreadsTextOnlyPublisher:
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

    def publish_text_post_with_reply(
        self,
        main_text: str,
        reply_text: str,
        topic_tag: str,
    ) -> Dict[str, str]:
        if len(main_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Pos Utama melebihi had 500 aksara ({len(main_text)}).")
        if len(reply_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Balasan #1 melebihi had 500 aksara ({len(reply_text)}).")

        c_main = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "TEXT",
                "text": main_text,
                "topic_tag": topic_tag,
            },
        )
        main_container_id = str(c_main["id"])
        time.sleep(2.5)

        root_post_id = ""
        last_err: Optional[Exception] = None
        for pub_try in range(1, 4):
            try:
                p_main = self._post_form(
                    f"{self.user_id}/threads_publish",
                    {"creation_id": main_container_id},
                )
                root_post_id = str(p_main["id"])
                break
            except Exception as exc:
                last_err = exc
                time.sleep(2.5 * pub_try)
        if not root_post_id:
            assert last_err is not None
            raise last_err

        time.sleep(3.0)
        c_rep = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "TEXT",
                "text": reply_text,
                "reply_to_id": root_post_id,
            },
        )
        rep_container_id = str(c_rep["id"])
        time.sleep(2.5)
        p_rep = self._post_form(
            f"{self.user_id}/threads_publish",
            {"creation_id": rep_container_id},
        )
        reply_post_id = str(p_rep["id"])

        return {
            "post_id": root_post_id,
            "reply_id": reply_post_id,
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`T11`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="T11: Threads Persona & Shopee Affiliate Auto-Poster (440-490 Aksara)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji penjanaan tanpa menerbitkan ke Threads sebenar.")
    parser.add_argument(
        "--mode",
        type=str,
        default="",
        help="Paksa mod balasan pertama (PROMO_IN_REPLY atau COMMUNITY_NO_LINK).",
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
        lock_token = threads_text_redis.acquire_lock("t11_threads_text_post", ttl_seconds=420)
        if not lock_token:
            console.print("[bold yellow]⚠️ Proses T11 lain sedang berjalan. Menghentikan larian ini.[/bold yellow]")
            return 0

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        brain = ThreadsTextBrainCoordinator(THREADS_TEXT_HISTORY_DB_PATH)
        recent = brain.get_recent_history(limit=20)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS TEXT PERSONA PUBLISHER (T11)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: @ps2retro.my | {now_myt.strftime('%Y-%m-%d %H:%M:%S MYT')}\n"
                f"Nisbah Balasan: 80 peratus Promosi Shopee / 20 peratus Komuniti | Sasaran: {THREADS_MIN_CHARS}-{THREADS_MAX_CHARS} aksara[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih mod balasan (80/20), mood penalaan 4B, sudut cerita (20), pembuka ayat (14) & topic tag
        reply_mode = brain.choose_reply_mode_80_20(recent=recent, forced_mode=args.mode)
        chosen_mood = brain.choose_fresh_mood(recent=recent, forced_mood=args.mood)
        chosen_angle = brain.choose_fresh_angle(recent=recent, reply_mode=reply_mode, forced_game=args.game)
        chosen_opener = brain.choose_fresh_opener(recent=recent)
        chosen_topic_tag = random.choice(TOPIC_TAGS_POOL)

        game_rec: Optional[Dict[str, Any]] = None
        if chosen_angle["use_game"] or args.game.strip():
            game_rec = brain.pick_grounded_game_readonly(recent=recent, forced_title=args.game)

        product_rec: Optional[Dict[str, Any]] = None
        if reply_mode == "PROMO_IN_REPLY":
            product_rec = brain.pick_rotating_shopee_product_readonly(recent=recent)

        plan_tbl = Table(title="1. Pelan Kandungan Threads T11 (Otak Memori & Giliran)", box=box.ROUNDED, header_style="bold yellow")
        plan_tbl.add_column("Komponen", style="bold white")
        plan_tbl.add_column("Pilihan Sesi Ini", style="cyan")
        plan_tbl.add_row("Mod Balasan #1 (80/20)", reply_mode)
        plan_tbl.add_row(
            "Mood Penalaan 4B",
            f"{chosen_mood['mood_id']} (temp={chosen_mood['temperature']}, top_p={chosen_mood['top_p']}, top_k={chosen_mood['top_k']})",
        )
        plan_tbl.add_row("Sudut Cerita (20 Pilihan)", f"{chosen_angle['angle_id']} :: {chosen_angle['label']}")
        plan_tbl.add_row("Gaya Pembuka Ayat (14)", chosen_opener["opener_id"])
        plan_tbl.add_row("Topic Tag Boleh Klik", f"#{chosen_topic_tag}")
        plan_tbl.add_row(
            "Rujukan Game",
            f"{game_rec['title']} ({game_rec['release_year']})" if game_rec else "Trivia & Nostalgia Ekosistem PS2",
        )
        plan_tbl.add_row(
            "Produk Shopee",
            f"{product_rec['product_code']} ({product_rec['storage_tier']})" if product_rec else "TIADA (Mod 20 peratus Komuniti Tanpa Link)",
        )
        console.print(plan_tbl)

        used_sentences: Set[str] = set()

        # 2. Jana Pos Utama Threads (440–490 aksara, tanpa pautan luar) secara stateless
        try:
            with console.status("[bold cyan]Menjana Pos Utama Threads (440–490 aksara, THINKING max_tokens=2500 + llm.reset())...[/bold cyan]"):
                gen_pkg = generate_threads_main_post_440_to_490(
                    mood=chosen_mood,
                    angle=chosen_angle,
                    opener=chosen_opener,
                    game_rec=game_rec,
                    recent=recent,
                    now_epoch=now_epoch,
                    used_sentences=used_sentences,
                )
        finally:
            llm_engine.unload()

        # 3. Bina Balasan #1 Threads (440–490 aksara)
        reply_text = build_threads_first_reply_440_to_490(
            reply_mode=reply_mode,
            product=product_rec,
            used_sentences=used_sentences,
        )

        c_main = gen_pkg["post_chars"]
        c_rep = len(reply_text)
        bm = gen_pkg["metrics"]

        console.print(
            Panel(
                f"[bold yellow]1/2 POS UTAMA THREADS ({c_main}/500 aksara | Topic: #{chosen_topic_tag} | Tanpa Pautan):[/bold yellow]\n"
                f"[white]{gen_pkg['final_post_text']}[/white]\n\n"
                f"[bold green]2/2 BALASAN PERTAMA ({reply_mode} | {c_rep}/500 aksara"
                f"{' | ' + product_rec['product_code'] if product_rec else ''}):[/bold green]\n"
                f"[cyan]{reply_text}[/cyan]\n\n"
                f"[dim]Metrik LLM: {bm.get('elapsed_sec', 0.0)}s ({bm.get('tok_per_sec', 0.0)} tok/s, cubaan #{bm.get('attempt', 1)}) | {bm.get('status', 'OK')}[/dim]",
                title="2. Pratonton Bebenang Teks Threads T11",
                border_style="green",
            )
        )

        # 4. Terbit ke Threads Graph API v1.0 jika bukan --dry-run
        threads_res = {"post_id": "DRY_RUN", "reply_id": "DRY_RUN"}
        if not args.dry_run:
            creds = t02.load_threads_credentials(sync_gh_secret=False)
            with console.status("[bold cyan]Menerbitkan Pos Utama & Balasan #1 ke Threads (@ps2retro.my)...[/bold cyan]"):
                publisher = ThreadsTextOnlyPublisher(user_id=creds.user_id, access_token=creds.access_token)
                threads_res = publisher.publish_text_post_with_reply(
                    main_text=gen_pkg["final_post_text"],
                    reply_text=reply_text,
                    topic_tag=chosen_topic_tag,
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT KE THREADS (@ps2retro.my)![/bold green]\n"
                f"• Post ID  : [white]{threads_res['post_id']}[/white]\n"
                f"• Reply ID : [white]{threads_res['reply_id']}[/white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Threads.[/yellow]")

        final_record = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "persona_ref": gen_pkg["persona_ref"],
            "reply_mode": reply_mode,
            "mood_id": chosen_mood["mood_id"],
            "angle_id": chosen_angle["angle_id"],
            "opener_id": chosen_opener["opener_id"],
            "topic_tag": chosen_topic_tag,
            "game_title": game_rec["title"] if game_rec else "",
            "story_bm": gen_pkg["story_bm"],
            "final_post_text": gen_pkg["final_post_text"],
            "post_chars": c_main,
            "story_hash": gen_pkg["story_hash"],
            "shopee_product_code": product_rec["product_code"] if product_rec else "",
            "shopee_url": product_rec["shopee_url"] if product_rec else "",
            "reply_text": reply_text,
            "reply_chars": c_rep,
            "threads_post_id": threads_res["post_id"],
            "threads_reply_id": threads_res["reply_id"],
            "vector_shard": gen_pkg["vector_shard"],
            "llm_metrics": bm,
        }

        if not args.dry_run:
            vec_uid = f"ps2n_t11_{now_epoch}_{gen_pkg['story_hash'][:10]}"
            brain.record_published_post(record=final_record, vec_uid=vec_uid)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif T11 (ps2_threads_text_posts_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
        return 0
    finally:
        _clean_wal(THREADS_TEXT_HISTORY_DB_PATH)
        if lock_token:
            threads_text_redis.release_lock("t11_threads_text_post", lock_token)


if __name__ == "__main__":
    sys.exit(main())
