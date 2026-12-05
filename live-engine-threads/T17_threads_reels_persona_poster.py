#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI THREADS VERTICAL REELS POSTER (T17)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T17_threads_reels_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Muzik Tempatan `assets/music/` + Analisis Akustik Librosa:
#    - Menggilirkan koleksi muzik di `assets/music/` melalui jadual terasing
#      dalam `data/ps2_threads_reels_history.db`.
#    - Mengesan BPM sebenar, cap masa ketukan (beat_timestamps), dan 26 variasi
#      Vibe Bahasa Melayu Malaysia sebagai input suasana penceritaan.
# 2. Penarikan 3-5 Klip Pexels 9:16 + 2 Snapshot/Video @ 384px (1 Gambar/Panggilan):
#    - Setiap video diekstrak tepat 2 snapshot (28% & 72% durasi) -> dimampat
#      ke 384px -> diproses satu gambar demi satu gambar (`llm.reset()` +
#      `max_tokens=1000` setiap panggilan VLM) dengan rujukan sementara disimpan
#      dalam `temp/t17_ocr_sessions.json`.
#    - Penggantian pintar klip berwajah daripada `reserve_candidates`.
# 3. 4 Mood Penalaan Stabil (THINKING aktif, max_tokens=2500, temp=0.30-0.52):
#    - Setiap panggilan teks menjalankan `llm.reset()` (1 tugasan = 1 panggilan).
#    - Pembersih Bahasa Melayu Malaysia `T03_threads_bm_language_guard.py` +
#      kawalan panjang ketat 440–490 aksara pada noktah lengkap.
# 4. Bebenang 2 Peringkat Threads Graph API v1.0 (@ps2retro.my):
#    - Pos Utama (`media_type="VIDEO"` + 1 Topic Tag boleh klik, 440–490 aksara
#      tanpa pautan): dimuat naik sementara ke B2 melalui `X03_b2_proxy_client.py`
#      (`register_in_ledger=False`) dan dipadam semula selepas terbit.
#    - Balasan #1 (`reply_to_id`, 440–490 aksara): 70% Interaksi Komuniti /
#      30% Promosi Shopee Bersasar (`data/ps2_shopee_products.db?mode=ro`).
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
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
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
# LALUAN PROJEK & PEMUATAN MODUL TERAS (TANPA MENULIS KE .DB LAIN)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _bootstrap_local_env_if_needed() -> None:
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


os.environ.setdefault("PS2N_VISION_MAX_DIM", "384")
os.environ.setdefault("PS2N_VISION_MAX_TOKENS", "1000")

cfg: Any = _load_module("X01_config", ENGINE_01_DIR / "X01_config.py")
_b2_mod: Any = _load_module("X03_b2_proxy_client", ENGINE_01_DIR / "X03_b2_proxy_client.py")
_redis_mod: Any = _load_module("X04_redis_sharded", ENGINE_01_DIR / "X04_redis_sharded.py")
_vector_mod: Any = _load_module("X05_vector_sharded", ENGINE_01_DIR / "X05_vector_sharded.py")
_llm_mod: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
_vision_mod: Any = _load_module("X07_vision_ocr_analyzer", ENGINE_01_DIR / "X07_vision_ocr_analyzer.py")
_x14_mod: Any = _load_module("X14_pexels_video_fetcher", ENGINE_01_DIR / "X14_pexels_video_fetcher.py")
_x16_mod: Any = _load_module("X16_reels_video_editor_ocr", ENGINE_01_DIR / "X16_reels_video_editor_ocr.py")
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")

# Pastikan X03, X04, X05 tidak menulis ke ps2_sqlite_ledger.db supaya hanya DB T17 disentuh
for _mod in (_b2_mod, _redis_mod, _vector_mod):
    _ledger_obj = getattr(_mod, "ledger_db", None)
    if _ledger_obj is not None and hasattr(_ledger_obj, "record_account_activity"):
        _ledger_obj.record_account_activity = lambda *a, **kw: None

b2_proxy: Any = getattr(_b2_mod, "b2_proxy")
PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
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
# KONFIGURASI TERASING UNTUK T17 (THREADS VERTICAL REELS)
# ==============================================================================
MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "t17_reels_run"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Satu-satunya fail pangkalan data Baca & Tulis untuk T17
THREADS_REELS_DB_PATH: Path = DATA_DIR / "ps2_threads_reels_history.db"
# Pangkalan data Shopee dibuka dalam mod READ-ONLY (?mode=ro) sahaja
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

# Fail rujukan sementara dalam /temp/
OCR_SESSIONS_JSON: Path = TEMP_DIR / "t17_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "t17_last_threads_reels.json"

# Ruang nama Redis & Vector eksklusif untuk T17
threads_reels_redis = PS2RedisShardedManager(namespace="ps2n_threads_reels")
threads_reels_vector = PS2VectorShardedManager(namespace="ps2n_threads_reels")

# Arahkan rujukan modul X14 ke ruang nama & DB T17 supaya tiada sentuhan pada DB X17/B17
setattr(_x14_mod, "reels_redis", threads_reels_redis)
setattr(_x14_mod, "reels_vector", threads_reels_vector)
setattr(_x14_mod, "REELS_HISTORY_DB_PATH", THREADS_REELS_DB_PATH)

fetch_and_prepare_pexels_clips: Any = getattr(_x14_mod, "fetch_and_prepare_pexels_clips")
download_and_prepare_reserve_clips: Any = getattr(_x14_mod, "download_and_prepare_reserve_clips")
mark_rejected_face_clips_180d: Any = getattr(_x14_mod, "mark_rejected_face_clips_180d")
mark_pexels_clips_used_6_months: Any = getattr(_x14_mod, "mark_pexels_clips_used_6_months")

# Had Aksara Threads (Hard limit = 500 | Sasaran Ketat = 440 - 490 aksara)
THREADS_MIN_CHARS: int = 440
THREADS_MAX_CHARS: int = 490
THREADS_HARD_LIMIT: int = 500
THREADS_MAX_TOKENS: int = 2500

REEL_WIDTH: int = 1080
REEL_HEIGHT: int = 1920

# Tetapan OCR: 2 Snapshot per Video @ 384px, 1 Gambar per Panggilan VLM (max_tokens=1000)
SNAPSHOTS_PER_CLIP: int = 2
OCR_VISION_MAX_DIM: int = 384
OCR_VISION_MAX_TOKENS: int = 1000
OCR_VISION_TARGET_BYTES: int = 22 * 1024
MIN_CLEAN_CLIPS_TARGET: int = 3
MAX_FACE_REPLACEMENT_ROUNDS: int = 2

STORY_EXACT_COOLDOWN_DAYS: int = 180
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024

TOPIC_TAGS_POOL: Tuple[str, ...] = (
    "PS2Malaysia",
    "RetroGaming",
    "PlayStation2",
    "PS2RetroNostalgia",
)

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL (THINKING AKTIF, MAX_TOKENS=2500)
# ==============================================================================
REELS_AI_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATIAN_SAHAJA",
        "label": "Mood 1 :: Pemerhatian Bersahaja & Padat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style_directive": (
            "Gaya catatan harian yang jujur, tenang, dan bersahaja. Terangkan suasana visual dan rentak "
            "muzik secara terus terang tanpa ayat berbunga-bunga."
        ),
    },
    {
        "mood_id": "M2_REFLEKSI_TENANG",
        "label": "Mood 2 :: Refleksi Ketenangan & Terapi Minda",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_directive": (
            "Gaya renungan lelaki Malaysia berusia 35 tahun yang menghargai ketenangan selepas penat bekerja, "
            "menghubungkan paparan skrin dan muzik latar sebagai ruang rehat minda."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KEDAI_KOPI",
        "label": "Mood 3 :: Sembang Santai & Pancing Interaksi",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_directive": (
            "Gaya borak santai macam kawan lama di kedai kopi Malaysia—mesra, ringan, dan menyelitkan "
            "nada mengajak komuniti berkongsi rasa atau pengalaman mereka."
        ),
    },
    {
        "mood_id": "M4_NOSTALGIA_HIDUP_2000",
        "label": "Mood 4 :: Nostalgia Hidup & Aura Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style_directive": (
            "Gaya penceritaan hidup yang menggamit kenangan zaman sekolah, kedai game, dan ruang tamu era "
            "2000-an berpandukan objek, cahaya, serta irama muzik dalam klip."
        ),
    },
]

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
        "label": "Peminat Setup Bilik & Estetika",
        "guide": "Memerhati sudut ruang kecil, lampu bilik, dan suasana damai hujung minggu di rumah.",
    },
    {
        "char_id": "WATAK_AHAD_REFLEKSI",
        "label": "Abang Santai Hujung Minggu",
        "guide": "Nada hangat dan bersahaja meluangkan masa berkualiti di rumah pada hari Ahad sebelum minggu baharu.",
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

POST1_FOOTER_TEMPLATES: List[str] = [
    "\n\n🧵 Sembang lanjut & perkongsian komuniti ada di balasan bawah 👇",
    "\n\n💬 Apa pandangan korang pasal suasana ni? Sambung sembang kat balasan bawah 👇",
    "\n\n🕹️ Tengok balasan pertama kat bawah untuk sembang lanjut dengan geng retro 👇",
    "\n\n✨ Korang suka tak gabungan visual dan alunan muzik kali ni? Kongsi kat bawah 👇",
]

REELS_PADDING_POOL: List[str] = [
    "Gabungan visual sebegini dengan alunan muzik latar yang tenang memang membantu meredakan penat selepas seharian berurusan dengan kerja.",
    "Bagi peminat permainan retro di Malaysia, suasana ringkas tetapi penuh jiwa era 2000-an sentiasa memberikan ketenangan yang sukar diganti.",
    "Kadang-kadang kita hanya perlukan beberapa minit ruang rehat untuk menghargai melodi instrumental dan paparan visual yang mendamaikan mata.",
    "Setiap kali melayan klip santai sebegini, pasti teringat semula memori zaman lepak bersama rakan-rakan selepas tamat waktu sekolah dahulu.",
    "Walaupun dunia teknologi semakin pantas bergerak, aura klasik dan bunyi rentak retro tetap mempunyai tempat istimewa dalam ingatan kita.",
]

REELS_MICRO_CLOSERS: List[str] = [
    "Memang menggamit kenangan zaman sekolah dulu.",
    "Suasana tenang macam ni memang terapi minda.",
    "Nostalgia era 2000-an sentiasa segar dalam ingatan.",
    "Minat peminat retro di Malaysia memang tak pernah padam.",
]

ORGANIC_REPLY_HEADS: List[str] = [
    "🎧 Alunan '{music_title}' dengan vibe {vibe} ni memang ngam untuk menemani waktu {period} korang hari ni! Kadang-kadang bila dapat tengok visual {topic} sambil pasang muzik instrumental perlahan macam ni, terus hilang rasa penat menghadap kerja seharian.",
    "💬 Korang kalau dapat masa lapang waktu {period}, lagi suka layan suasana {topic} seorang diri sambil pasang fon kepala atau lepak santai dengan member? Min sendiri rasa rentak {bpm} BPM daripada trek '{music_title}' ni cukup mendamaikan fikiran.",
    "🕹️ Siapa kat sini masih simpan lagi konsol klasik atau aksesori lama era 2000-an kat rumah? Bila tengok paparan {topic} dengan iringan muzik {vibe} macam ni, automatik teringat balik zaman balik sekolah terus pasang TV kotak kat ruang tamu.",
    "📺 Cuba kongsi satu tajuk game klasik yang kalau korang terdengar muzik latar dia je terus teringat kenangan zaman sekolah dulu! Rentak '{music_title}' ({bpm} BPM) dalam klip ni memang bawa aura nostalgia era PlayStation yang cukup kuat.",
    "☕ Waktu {period} macam ni paling sedap layan secawan kopi panas atau teh tarik sambil menikmati alunan '{music_title}' dengan vibe {vibe}. Korang dari negeri mana yang tengah singgah tonton video santai ni kat Threads hari ni?",
    "💾 Ingat lagi tak perasaan cemas masa zaman sekolah dulu bila save data dalam Memory Card 8MB tiba-tiba hilang masa tengah syok main? Sambil layan visual {topic} dengan muzik {vibe} ni, cuba cerita kenangan paling epik korang kat bawah!",
]

ORGANIC_REPLY_PADDING: List[str] = [
    "Sekali-sekala bagi ruang kat diri sendiri untuk memperlahankan rentak memang buat fikiran kembali lapang.",
    "Komuniti retro di Malaysia sentiasa meriah bila berkongsi kisah koleksi lama dan lagu kegemaran masing-masing.",
    "Terima kasih kepada korang yang sudi singgah menonton sampai habis dan memeriahkan ruang sembang santai kita.",
]

SHOPEE_REPLY_HEADS: List[str] = [
    "🎮 Rindu nak hidupkan semula konsol PS2 lama kat rumah tanpa risau cakera calar atau lens optik lemah? Korang boleh pilih sendiri senarai tajuk kegemaran masuk dalam {short_product} ({game_hint}) siap sistem OPL yang stabil.",
    "🕹️ Ramai geng 30-an di Malaysia dah keluarkan balik konsol PS2 dari stor dan layan terus guna {short_product} ({game_hint})! Tak perlu pening kepala cari CD lama yang susah nak baca lagi bila semuanya sudah tersusun kemas.",
    "💾 Kalau lens PS2 kat rumah dah lambat baca disk, cara paling kemas dan selamat ialah beralih kepada {short_product} ({game_hint}) supaya terus cucuk di port USB dan main tanpa perlu buka skru dalaman konsol.",
    "🔥 Nak marathon game klasik zaman sekolah hujung minggu ni dengan member atau anak-anak? Semak pakej {short_product} ({game_hint}) yang sudah diuji satu per satu sebelum penghantaran dari Malaysia.",
    "⚡ Senang kerja sekarang bila semua tajuk kegemaran tersusun kemas dalam {short_product} ({game_hint})! Lepas buat pesanan di Shopee, korang boleh terus hantar senarai game pilihan di ruangan chat kedai.",
    "🎯 Khas untuk peminat PlayStation 2 di seluruh Malaysia yang nak setup kemas di ruang tamu! Tengok pilihan {short_product} ({game_hint}) yang serasi sama ada untuk model PS2 Fat atau PS2 Slim.",
]

SHOPEE_REPLY_PADDING: List[str] = [
    "Setiap unit disediakan dengan susunan menu OPL yang kemas supaya masa loading lebih pantas dan lancar.",
    "Pastikan korang semak keserasian konsol PS2 Matrix atau Non-Matrix supaya terus berfungsi tanpa masalah.",
    "Pilihan tajuk merangkumi game aksi, lumba kereta, bola sepak klasik, RPG, serta permainan 2-player.",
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

CROWD_AND_FRONT_FACE_HINTS: Set[str] = {
    "selfie", "portrait", "headshot", "crowd", "audience", "group of people",
    "many people", "facing camera", "looking at camera", "wajah", "muka",
    "ramai orang", "kumpulan orang",
}


# ==============================================================================
# 2. PENGURUS PANGKALAN DATA EKSKLUSIF T17 (`data/ps2_threads_reels_history.db`)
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
    """Mengelaskan 26 variasi Vibe muzik berdasarkan BPM, frekuensi & tenaga audio."""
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
        probe_wav = work_dir / "t17_probe_beat_22k.wav"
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


class ThreadsReelsStore:
    """
    Menguruskan satu-satunya fail DB baca/tulis `data/ps2_threads_reels_history.db`:
    - Jadual sejarah siaran Reels Threads (`threads_reels_history`)
    - Jadual giliran koleksi muzik tempatan `assets/music/` (`music_library_catalog`)
    """

    def __init__(self, db_path: Path = THREADS_REELS_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS threads_reels_history (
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
                    topic_tag TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    post_chars INTEGER NOT NULL,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    reply_text TEXT NOT NULL,
                    reply_chars INTEGER NOT NULL,
                    threads_post_id TEXT DEFAULT '',
                    threads_reply_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trh_epoch ON threads_reels_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trh_hash ON threads_reels_history(story_hash)")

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
                "SELECT * FROM threads_reels_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def prepare_music_from_assets(self, target_duration_sec: int) -> Tuple[Optional[Any], Dict[str, Any]]:
        """Memilih 1 trek lagu secara adil daripada `assets/music/` & menganalisisnya dengan Librosa."""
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

        ffmpeg_exe = _resolve_ffmpeg()
        extracted_wav = WORK_DIR / f"t17_music_{int(time.time())}.wav"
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

    def pick_rotating_shopee_product_readonly(
        self,
        topic_hint: str,
        recent_posts: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Membaca `data/ps2_shopee_products.db` dalam mod READ-ONLY (?mode=ro) sahaja."""
        ro_conn = _open_readonly_sqlite(SHOPEE_DB_PATH)
        if ro_conn is None:
            return None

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

        if not all_prods:
            return None

        low = topic_hint.lower()
        if "matrix" in low:
            target_compat = "MATRIX_ONLY"
        elif any(k in low for k in ("fmcb", "opentuna", "memory card", "fortuna")):
            target_compat = "MOD_CARD_ONLY"
        elif any(k in low for k in ("console", "ps2", "playstation", "crt", "controller", "opl")):
            target_compat = "NON_MATRIX_OPL_SET"
        else:
            target_compat = "UNIVERSAL_STORAGE"

        recent_codes = [
            str(p.get("shopee_product_code", ""))
            for p in recent_posts[:5]
            if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
        ]
        fresh_prods = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
        compat_prods = [r for r in fresh_prods if r["compatibility"] == target_compat] or fresh_prods
        by_code = {r["product_code"]: r for r in compat_prods}

        picked_code = threads_reels_redis.pick_least_used_item(
            "t17_shopee_products",
            list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        return by_code.get(picked_code or "", compat_prods[0])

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
                INSERT OR REPLACE INTO threads_reels_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, pexels_query, pexels_ids_json,
                    video_sha256_json, music_filename, music_title, music_bpm,
                    music_vibe, video_duration_sec, topic_tag, story_bm,
                    post_caption, post_chars, story_hash, reply_mode,
                    shopee_product_code, shopee_url, reply_text, reply_chars,
                    threads_post_id, threads_reply_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    rec["topic_tag"],
                    rec["story_bm"],
                    rec["post_caption"],
                    int(rec["post_chars"]),
                    rec["story_hash"],
                    rec["reply_mode"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["reply_text"],
                    int(rec["reply_chars"]),
                    rec["threads_post_id"],
                    rec["threads_reply_id"],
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

        threads_reels_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "threads_reels",
                "published_at": rec["posted_epoch"],
                "threads_post_id": rec["threads_post_id"],
                "threads_reply_id": rec["threads_reply_id"],
                "topic_category": rec["topic_category"],
                "pexels_ids": pexels_ids,
                "music_filename": music_info["filename"],
            },
            dedup_fingerprint=f"t17_story:{rec['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        threads_reels_redis.push_rolling_history(
            record={
                "post_uid": post_uid,
                "posted_epoch": rec["posted_epoch"],
                "mood_id": rec["mood_id"],
                "topic_category": rec["topic_category"],
                "pexels_query": rec["pexels_query"],
                "story_bm": rec["story_bm"],
                "story_hash": rec["story_hash"],
            },
            stream="t17_reels",
            max_items=20,
            also_push_global=False,
        )
        threads_reels_redis.increment_rotation_score("t17_mood_presets", rec["mood_id"])
        if rec["reply_mode"] == "SHOPEE_PROMO_30" and rec["shopee_product_code"] != "TRAFFIC_ONLY":
            threads_reels_redis.increment_rotation_score("t17_shopee_products", rec["shopee_product_code"])

        try:
            threads_reels_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"t17_reels:{rec['topic_category']}:{rec['pexels_query']}",
                story_text=rec["story_bm"],
                extra_meta={
                    "platform": "threads_reels",
                    "topic_category": rec["topic_category"],
                    "posted_epoch": rec["posted_epoch"],
                },
            )
        except Exception:
            pass


# ==============================================================================
# 3. OCR 2 SNAPSHOT/VIDEO @ 384PX (1 GAMBAR PER PANGGILAN | MAX_TOKENS=1000)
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
        "vision_max_tokens": OCR_VISION_MAX_TOKENS,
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
    Mengekstrak TEPAT 2 snapshot setiap video (pada 28% & 72% durasi),
    memampatkan ke 384px, dan menghantar SATU GAMBAR DEMI SATU GAMBAR kepada VLM
    dengan `llm.reset()` + `max_tokens=1000` sebelum setiap panggilan.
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

            for c_obj in queue_clips:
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
                        snap_path = work_dir / f"t17_snap_{frame_counter:02d}_c{clip_order_cursor}_id{cid}.jpg"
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

            for task in round_tasks:
                cid = task["clip_id"]
                if face_hits.get(cid, 0) > 0:
                    continue

                vlm_call_counter += 1
                raw_vlm = getattr(vision_analyzer, "_llm", None)
                if raw_vlm is not None and hasattr(raw_vlm, "reset"):
                    raw_vlm.reset()

                ok_v, v_items, _ = vision_analyzer.analyze_images(
                    image_sources=[task["snap_path"]],
                    save_compressed_dir=work_dir / f"ocr_single_{vlm_call_counter:02d}",
                    auto_unload=False,
                    max_tokens=OCR_VISION_MAX_TOKENS,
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
                if _is_frame_flagged_face_or_crowd(v_res):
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
                mark_rejected_face_clips_180d(all_rejected_face_ids, post_uid="t17_face_rejected")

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
# 4. PENJANA TEKS THREADS 440–490 AKSARA (THINKING AKTIF, MAX_TOKENS=2500 + T03)
# ==============================================================================
def get_myt_context() -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    wd = now.weekday()
    hour = now.hour
    char_obj = WEEKLY_REELS_CHARACTERS[wd % len(WEEKLY_REELS_CHARACTERS)]

    if 5 <= hour < 12:
        period = "Pagi"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
    elif 15 <= hour < 19:
        period = "Petang"
    elif 19 <= hour <= 23:
        period = "Malam"
    else:
        period = "Lewat Malam"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": days_bm[wd],
        "period": period,
        "character": char_obj,
    }


def _is_meta_refusal_or_chatter(text: str) -> bool:
    low = text.strip().lower()
    return any(m in low for m in META_REFUSAL_MARKERS)


def _clean_narrative_with_t03(raw_text: str, self_ref: str = "min") -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    txt = t03.scrub_indonesian_to_bm(
        txt,
        replace_first_person=True,
        strip_emojis=True,
        strip_hashtags=True,
        self_ref=self_ref,
    )
    txt = re.sub(
        r"^(?:kapsyen|cerita|nota|hasil|output|post|ayat|balasan|komen|admin|min|threads)\s*[:\-]\s*",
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


def _invoke_stateless_thinking_llm(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = THREADS_MAX_TOKENS,
) -> Dict[str, Any]:
    """Menjalankan 1 panggilan inferens teks terasing (stateless) dengan THINKING aktif + llm.reset()."""
    t0 = time.perf_counter()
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

    raw_llm = llm_engine.ensure_loaded()
    if hasattr(raw_llm, "reset"):
        raw_llm.reset()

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
        "max_tokens": max_tokens,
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


def generate_threads_reels_caption_440_to_490(
    mood: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    cinematic_brief: str,
    topic_category: str,
    pexels_query: str,
    music_info: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
    used_sentences: Set[str],
) -> Tuple[str, str, str, int]:
    """
    Menjana kapsyen Pos Utama Video Threads (440–490 aksara, bebas pautan)
    menggunakan 1 panggilan stateless model 4B (THINKING aktif, max_tokens=2500).
    """
    self_ref = random.choice(["min", "admin"])
    char_obj = cal_ctx["character"]
    hook_obj = random.choice(DYNAMIC_HOOK_ANGLES)
    em_a, em_b = random.choice(TEMPLATE_EMOJI_PAIRS)

    topic_map_bm = {
        "PS2_RETRO_CONSOLE": "Sorotan Konsol Klasik PS2",
        "CRT_ARCADE_NOSTALGIA": "Nostalgia Skrin CRT & Arkad",
        "GAMING_SETUP_RGB": "Suasana Ruang Santai & Neon",
        "CONTROLLER_HANDS_BACKVIEW": "Detik Kawalan & Aksi Klasik",
        "STORAGE_TECH_HARDWARE": "Perkakasan & Teknologi Retro",
        "COZY_RAIN_NIGHT": "Suasana Hujan & Lampu Hangat",
        "CYBER_NEON_VIBE": "Aura Cahaya Neon & Malam",
        "NATURE_CALM_ESCAPE": "Terapi Minda & Alam Tenang",
        "LATE_NIGHT_CHILL": "Suasana Santai & Rehat Minda",
        "TECH_AUDIO_RETRO": "Audio Klasik & Melodi Retro",
    }
    header_title = topic_map_bm.get(topic_category.upper(), "Catatan Visual & Muzik Retro")
    header_line = f"{em_a} {header_title} {em_b}\n\n"
    footer_block = random.choice(POST1_FOOTER_TEMPLATES)

    target_min = max(260, THREADS_MIN_CHARS - len(header_line) - len(footer_block))
    target_max = max(target_min + 25, THREADS_MAX_CHARS - len(header_line) - len(footer_block))

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai PlayStation 2 di Malaysia yang mengendalikan akaun Threads "
        "'PS2 Retro Nostalgia' (@ps2retro.my). Tulis dengan bahasa Melayu Malaysia yang santai, "
        "semula jadi, dan mudah difahami macam borak dengan kawan lama.\n\n"
        f"MOOD PENULISAN ({mood['label']}): {mood['style_directive']}\n"
        f"WATAK HARI INI ({char_obj['label']}): {char_obj['guide']}\n"
        f"ARAHAN PEMBUKA ({hook_obj['hook_id']}): {hook_obj['directive']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"1. Tulis 2 hingga 3 ayat lengkap sepanjang {target_min} hingga {target_max} aksara yang "
        "menggabungkan suasana visual babak video dengan alunan muzik latar yang diberi.\n"
        f"2. Guna panggilan '{self_ref}' untuk diri sendiri dan 'korang' atau 'geng' untuk pembaca. "
        "Jangan mulakan ayat dengan 'Geng,' atau 'Halo'.\n"
        "3. Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa pautan URL, dan tanpa sapaan waktu.\n"
        "4. Pastikan setiap ayat ditutup kemas dengan tanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"Tema Visual: {topic_category} ({pexels_query})\n"
        f"Muzik Latar & Vibe Librosa: {music_info['title']} — {music_info['vibe']}\n"
        f"Babak Visual Video (Hasil OCR):\n{cinematic_brief}\n\n"
        f"Tulis kapsyen Threads Bahasa Melayu Malaysia sepanjang {target_min}-{target_max} aksara sekarang:"
    )

    chosen_body = ""
    vec_shard = 0

    for _ in range(1, 6):
        inf = _invoke_stateless_thinking_llm(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=mood,
            max_tokens=THREADS_MAX_TOKENS,
        )
        raw_out = str(inf.get("raw_text") or "")
        if _is_meta_refusal_or_chatter(raw_out):
            continue

        cleaned = _clean_narrative_with_t03(raw_out, self_ref=self_ref)
        ok_bm, _ = t03.validate_clean_bm_text(cleaned)
        if not ok_bm or len(cleaned) < 170:
            continue

        s_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
        dup_r, _ = threads_reels_redis.is_duplicate_fingerprint(f"t17_story:{s_hash}")
        if dup_r:
            continue

        try:
            is_dup_v, _, v_shard = threads_reels_vector.check_semantic_duplicate(
                game_title=f"t17_reels:{topic_category}:{pexels_query}",
                candidate_story=cleaned,
                similarity_threshold=0.82,
                exact_threshold=0.95,
                exact_cooldown_days=60,
                similar_cooldown_days=5,
                now_epoch=cal_ctx["now_epoch"],
            )
            if is_dup_v:
                continue
            vec_shard = v_shard
        except Exception:
            vec_shard = 0

        chosen_body = cleaned
        if len(cleaned) >= max(210, target_min - 40):
            break

    if not chosen_body:
        chosen_body = (
            f"Gabungan paparan visual {pexels_query} dengan alunan muzik {music_info['title']} berentak "
            f"{music_info['vibe']} ini memang serasi untuk menenangkan fikiran {self_ref} dan korang semua."
        )

    final_caption = _assemble_strict_440_to_490(
        header_line=header_line,
        narrative_body=chosen_body,
        footer_block=footer_block,
        padding_pool=REELS_PADDING_POOL,
        micro_closers=REELS_MICRO_CLOSERS,
        used_sentences=used_sentences,
    )
    final_hash = hashlib.sha256(final_caption.lower().encode("utf-8")).hexdigest()
    return chosen_body, final_caption, final_hash, vec_shard


def build_threads_reels_reply_440_to_490(
    is_gaming_eligible: bool,
    topic_hint: str,
    recent_posts: List[Dict[str, Any]],
    store: ThreadsReelsStore,
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    topic_category: str,
    used_sentences: Set[str],
    force_promo_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Membina Balasan #1 Threads tepat pada julat 440–490 aksara:
    - 70% Mod Interaksi Komuniti (`ORGANIC_FOLLOWER_70`, tanpa pautan).
    - 30% Mod Promosi Shopee Bersasar (`SHOPEE_PROMO_30`, baca `ps2_shopee_products.db?mode=ro`).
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

    product: Optional[Dict[str, Any]] = None
    if use_shopee:
        product = store.pick_rotating_shopee_product_readonly(topic_hint, recent_posts)
        if product is None:
            use_shopee = False

    if use_shopee and product is not None:
        short_prod = format_shopee_short_label(product)
        g_hint = str(product.get("game_count_hint") or "koleksi game PS2").strip()
        shopee_url = str(product["shopee_url"]).strip()
        head_text = random.choice(SHOPEE_REPLY_HEADS).format(
            short_product=short_prod,
            game_hint=g_hint,
        )
        footer_link = f"\n\n👉 Semak butiran & stok di Shopee:\n{shopee_url}"
        reply_final = _assemble_strict_440_to_490(
            header_line="",
            narrative_body=head_text,
            footer_block=footer_link,
            padding_pool=SHOPEE_REPLY_PADDING,
            micro_closers=REELS_MICRO_CLOSERS,
            used_sentences=used_sentences,
        )
        return {
            "reply_mode": "SHOPEE_PROMO_30",
            "shopee_product_code": str(product["product_code"]),
            "shopee_product_name": short_prod,
            "shopee_url": shopee_url,
            "reply_text": reply_final,
        }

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
    raw_vibe = str(music_info.get("vibe") or "Alunan Santai & Harmoni").strip()
    clean_vibe = re.sub(r"\s*\(\d+\s*BPM\)\s*$", "", raw_vibe).strip().lower()
    bpm_str = str(int(round(float(music_info.get("bpm") or 96.0))))
    period_str = str(cal_ctx.get("period") or "santai").strip().lower()

    head_org = random.choice(ORGANIC_REPLY_HEADS).format(
        music_title=str(music_info.get("title") or "alunan retro").strip(),
        vibe=clean_vibe,
        bpm=bpm_str,
        period=period_str,
        topic=topic_bm,
    )
    reply_org_final = _assemble_strict_440_to_490(
        header_line="",
        narrative_body=head_org,
        footer_block="",
        padding_pool=ORGANIC_REPLY_PADDING,
        micro_closers=REELS_MICRO_CLOSERS,
        used_sentences=used_sentences,
    )
    return {
        "reply_mode": "ORGANIC_FOLLOWER_70",
        "shopee_product_code": "TRAFFIC_ONLY",
        "shopee_product_name": "Interaksi Komuniti (Tanpa Link)",
        "shopee_url": "-",
        "reply_text": reply_org_final,
    }


# ==============================================================================
# 5. MUAT NAIK SEMENTARA & AUTO-PADAM B2 (X03) + PENERBIT THREADS VIDEO v1.0
# ==============================================================================
def upload_temp_video_to_b2(video_path: Path, post_uid: str) -> Dict[str, Any]:
    """Memuat naik video MP4 sementara ke B2 melalui X03 (`register_in_ledger=False`)."""
    remote_key = f"temp/t17_threads_reels/{post_uid}.mp4"
    ok_up, info_up, msg_up = b2_proxy.upload_file(
        local_file=video_path,
        remote_path=remote_key,
        register_in_ledger=False,
    )
    if not ok_up or not isinstance(info_up, dict):
        raise RuntimeError(f"Gagal muat naik video sementara Reels ke B2: {msg_up}")

    pub_url = str(info_up.get("proxy_url") or "").strip()
    bucket_name = str(info_up.get("bucket_name") or "").strip()
    file_path = str(info_up.get("file_path") or remote_key).strip()
    b_idx = info_up.get("bucket_index")

    if not pub_url.startswith("http") or not bucket_name:
        raise RuntimeError(f"Respons proksi B2 tidak lengkap bagi {video_path.name}: {info_up}")

    return {
        "public_url": pub_url,
        "bucket_name": bucket_name,
        "file_path": file_path,
        "bucket_index": b_idx,
    }


def cleanup_temp_b2_video(b2_info: Optional[Dict[str, Any]]) -> None:
    """Memadam semula fail video sementara dari Backblaze B2 selepas Threads selesai terbit."""
    if not b2_info:
        return
    try:
        b_name = str(b2_info.get("bucket_name") or "").strip()
        f_path = str(b2_info.get("file_path") or "").strip()
        b_idx = b2_info.get("bucket_index")
        if b_name and f_path:
            ok_del, del_msg = b2_proxy.delete_file(
                bucket_name=b_name,
                remote_path=f_path,
                acc_index=int(b_idx) if b_idx is not None else None,
            )
            if ok_del:
                console.print(f"[dim]🧹 Video sementara B2 dipadam bersih: {b_name}/{f_path}[/dim]")
            else:
                console.print(f"[yellow]⚠️ Amaran padam B2 ({f_path}): {del_msg}[/yellow]")
    except Exception as exc:
        console.print(f"[yellow]⚠️ Amaran padam fail sementara B2: {exc}[/yellow]")


class ThreadsReelsPublisher:
    def __init__(self, user_id: str, access_token: str) -> None:
        self.user_id = user_id
        self.access_token = access_token

    def _post_form(self, endpoint: str, payload: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
        body = dict(payload)
        body["access_token"] = self.access_token
        resp = requests.post(f"{THREADS_GRAPH_V1}/{endpoint}", data=body, timeout=timeout)
        data = resp.json() if resp.text else {}
        if resp.status_code != 200 or "id" not in data:
            raise RuntimeError(f"Threads API ralat pada {endpoint} (HTTP {resp.status_code}): {json.dumps(data)}")
        return data

    def wait_container_finished(self, container_id: str, max_wait_sec: int = 120) -> None:
        deadline = time.time() + max_wait_sec
        while time.time() < deadline:
            resp = requests.get(
                f"{THREADS_GRAPH_V1}/{container_id}",
                params={"fields": "status,error_message", "access_token": self.access_token},
                timeout=20,
            )
            data = resp.json() if resp.text else {}
            status = str(data.get("status") or "").upper()
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Kontena video Threads gagal diproses ({container_id}): {json.dumps(data)}")
            time.sleep(3.5)
        raise TimeoutError(f"Tamat masa menunggu status FINISHED bagi kontena video Threads: {container_id}")

    def publish_video_post_with_reply(
        self,
        video_url: str,
        main_caption: str,
        reply_text: str,
        topic_tag: str,
        alt_text: str,
    ) -> Dict[str, str]:
        if len(main_caption) > THREADS_HARD_LIMIT:
            raise ValueError(f"Pos Utama melebihi had 500 aksara ({len(main_caption)}).")
        if len(reply_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Balasan #1 melebihi had 500 aksara ({len(reply_text)}).")

        c_vid = self._post_form(
            f"{self.user_id}/threads",
            {
                "media_type": "VIDEO",
                "video_url": video_url,
                "text": main_caption,
                "topic_tag": topic_tag,
                "alt_text": alt_text[:180],
            },
            timeout=60,
        )
        vid_container_id = str(c_vid["id"])
        console.print(f"[cyan]⏳ Menunggu pemprosesan video Threads (container={vid_container_id})...[/cyan]")
        self.wait_container_finished(vid_container_id, max_wait_sec=120)
        time.sleep(3.0)

        root_post_id = ""
        last_err: Optional[Exception] = None
        for pub_try in range(1, 4):
            try:
                p_vid = self._post_form(
                    f"{self.user_id}/threads_publish",
                    {"creation_id": vid_container_id},
                )
                root_post_id = str(p_vid["id"])
                break
            except Exception as exc:
                last_err = exc
                time.sleep(3.0 * pub_try)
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
# 6. ORKESTRATOR UTAMA CLI (`T17`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="T17: Threads Vertical Reels Persona Auto-Poster (440-490 Aksara)")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan video & kapsyen tanpa terbit ke Threads.")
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
        lock_token = threads_reels_redis.acquire_lock("t17_threads_reels_post", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses T17 lain sedang aktif. Larian dihentikan.[/yellow]")
            return 0

    b2_temp_info: Optional[Dict[str, Any]] = None
    try:
        store = ThreadsReelsStore(THREADS_REELS_DB_PATH)
        recent_posts = store.get_recent_posts(limit=12)

        last_mood_id = str(recent_posts[0].get("mood_id", "")) if recent_posts else ""
        avail_moods = [m for m in REELS_AI_MOOD_PRESETS if m["mood_id"] != last_mood_id] or REELS_AI_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)
        chosen_topic_tag = random.choice(TOPIC_TAGS_POOL)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS VERTICAL REELS POSTER (T17)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: @ps2retro.my | {cal_ctx['day_name']} ({cal_ctx['period']}) | "
                f"Mood AI: {chosen_mood['label']}[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih & Analisis Muzik dari assets/music/ dengan Librosa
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

        # 3. Ekstrak 2 Snapshot/Video @ 384px & Proses OCR 1-Gambar Per Panggilan (max_tokens=1000)
        console.print(
            f"[bold cyan]Mengekstrak {SNAPSHOTS_PER_CLIP} snapshot/video @ {OCR_VISION_MAX_DIM}px "
            f"(1 Gambar = 1 Panggilan VLM Stateless, max_tokens={OCR_VISION_MAX_TOKENS})...[/bold cyan]"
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
        out_mp4 = WORK_DIR / f"t17_threads_reels_{cal_ctx['now_epoch']}.mp4"
        with console.status("[bold cyan]Menyunting video menegak 1080x1920 + muzik latar...[/bold cyan]"):
            final_video_path, final_video_dur = render_vertical_reels_video(
                clips=clean_clips,
                audio_clip=audio_clip,
                music_info=music_info,
                output_mp4_path=out_mp4,
                target_duration_sec=target_dur,
            )

        used_sentences: Set[str] = set()

        # 5. Jana Kapsyen Pos Utama Video Threads (440–490 Aksara, THINKING aktif, max_tokens=2500)
        try:
            with console.status("[bold cyan]Menjana kapsyen Video Threads (440–490 aksara, THINKING max_tokens=2500)...[/bold cyan]"):
                story_bm, post_caption, story_hash, vec_shard = generate_threads_reels_caption_440_to_490(
                    mood=chosen_mood,
                    cal_ctx=cal_ctx,
                    cinematic_brief=ocr_pkg["cinematic_brief"],
                    topic_category=pex_res["category"],
                    pexels_query=pex_res["query"],
                    music_info=music_info,
                    recent_posts=recent_posts,
                    used_sentences=used_sentences,
                )
        finally:
            llm_engine.unload()

        # 6. Bina Balasan #1 Threads (440–490 Aksara: 70% Komuniti / 30% Shopee Bersasar)
        is_gaming_eligible = bool(pex_res["is_gaming_promo_eligible"] or ocr_pkg["visual_has_gaming_elements"])
        force_mode = None if args.promo_mode == "auto" else args.promo_mode
        reply_pkg = build_threads_reels_reply_440_to_490(
            is_gaming_eligible=is_gaming_eligible,
            topic_hint=f"{pex_res['category']} {pex_res['query']} {ocr_pkg['cinematic_brief']}",
            recent_posts=recent_posts,
            store=store,
            music_info=music_info,
            cal_ctx=cal_ctx,
            topic_category=pex_res["category"],
            used_sentences=used_sentences,
            force_promo_mode=force_mode,
        )

        c_post = len(post_caption)
        c_reply = len(reply_pkg["reply_text"])

        tbl = Table(title="Ringkasan Produksi Threads Vertical Reels (T17)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Pexels", f"{pex_res['category']} ('{pex_res['query']}') | {len(clean_clips)} klip bersih")
        tbl.add_row(
            "OCR 2-Snap @ 384px",
            f"{ocr_pkg['total_vlm_single_calls']} panggilan VLM tunggal | Klip ditolak wajah: {len(ocr_pkg['rejected_face_ids'])}",
        )
        tbl.add_row("Muzik & Vibe Librosa", f"{music_info['title']} | {music_info['vibe']}")
        tbl.add_row("Video Reels 9:16", f"1080x1920 | {final_video_dur}s | {round(final_video_path.stat().st_size/(1024*1024), 2)} MB")
        tbl.add_row("Mood Penalaan AI", f"{chosen_mood['label']} (temp={chosen_mood['temperature']}, THINKING)")
        tbl.add_row("Strategi Reply #1", f"{reply_pkg['reply_mode']} ({reply_pkg['shopee_product_code']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]1/2 POS VIDEO UTAMA THREADS ({c_post}/500 aksara | Topic: #{chosen_topic_tag} | Tanpa Pautan):[/bold yellow]\n"
                f"[white]{post_caption}[/white]\n\n"
                f"[bold green]2/2 BALASAN PERTAMA ({reply_pkg['reply_mode']} | {c_reply}/500 aksara):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Threads Vertical Reels T17",
                border_style="green",
            )
        )

        # 7. Muat Naik Sementara ke B2 -> Terbit ke Threads -> Auto-Padam Fail B2
        threads_res = {"post_id": "DRY_RUN", "reply_id": "DRY_RUN"}
        post_uid = f"t17_{cal_ctx['now_epoch']}_{story_hash[:10]}"

        if not args.dry_run:
            creds = t02.load_threads_credentials(sync_gh_secret=False)
            with console.status("[bold cyan]Memuat naik video sementara ke Backblaze B2 (X03)...[/bold cyan]"):
                b2_temp_info = upload_temp_video_to_b2(final_video_path, post_uid=post_uid)

            with console.status("[bold cyan]Menerbitkan Video & Balasan #1 ke Threads (@ps2retro.my)...[/bold cyan]"):
                pub = ThreadsReelsPublisher(user_id=creds.user_id, access_token=creds.access_token)
                threads_res = pub.publish_video_post_with_reply(
                    video_url=b2_temp_info["public_url"],
                    main_caption=post_caption,
                    reply_text=reply_pkg["reply_text"],
                    topic_tag=chosen_topic_tag,
                    alt_text=f"Reels Nostalgia: {story_bm[:140]} (Muzik: {music_info['title']})",
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT VIDEO REELS KE THREADS (@ps2retro.my)![/bold green]\n"
                f"• Post ID  : [white]{threads_res['post_id']}[/white]\n"
                f"• Reply ID : [white]{threads_res['reply_id']}[/white]"
            )
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau muat naik B2 & penerbitan Threads.[/yellow]")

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
            "topic_tag": chosen_topic_tag,
            "story_bm": story_bm,
            "post_caption": post_caption,
            "post_chars": c_post,
            "story_hash": story_hash,
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_text": reply_pkg["reply_text"],
            "reply_chars": c_reply,
            "threads_post_id": threads_res["post_id"],
            "threads_reply_id": threads_res["reply_id"],
            "vector_shard": vec_shard,
        }

        if not args.dry_run:
            store.save_record(rec=final_record, clips=clean_clips, music_info=music_info)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif T17 (ps2_threads_reels_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
        return 0
    finally:
        if b2_temp_info is not None:
            time.sleep(2.0)
            cleanup_temp_b2_video(b2_temp_info)
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        _clean_wal(THREADS_REELS_DB_PATH)
        if lock_token:
            threads_reels_redis.release_lock("t17_threads_reels_post", lock_token)


if __name__ == "__main__":
    sys.exit(main())
