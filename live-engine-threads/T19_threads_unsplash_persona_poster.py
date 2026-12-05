#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PERSONA AI THREADS UNSPLASH GALLERY POSTER (T19)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T19_threads_unsplash_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Penarikan & Penggantian Pintar Gambar Unsplash (X18 + X07):
#    - Menarik 2–4 gambar berkualiti dari Unsplash dalam 1 panggilan API dan
#      menyimpan calon simpanan (`reserve_candidates`).
#    - Menjalankan OCR struktur gambar secara berasingan (1 Gambar = 1 Panggilan
#      VLM @ 384px, max_tokens=1000, reset()) dengan rujukan dalam
#      `temp/t19_ocr_sessions.json`.
#    - Menyingkirkan gambar berwajah hadapan/orang ramai (kunci 180 hari) dan
#      menggantikannya secara automatik daripada calon simpanan.
# 2. Penjanaan Cerita Galeri Threads (THINKING Aktif, max_tokens=2500, 440–490 Aksara):
#    - Mengguna pakai 4 Mood Penalaan Stabil (temp=0.30 hingga 0.52) dengan mod
#      penaakulan aktif (`enable_thinking=True`), `llm.reset()`, pembersih
#      Bahasa Melayu Malaysia `T03`, atribusi rasmi jurugambar Unsplash, dan
#      potongan tepat pada noktah lengkap dalam julat 440–490 aksara.
# 3. Pengasingan Pangkalan Data SQLite3 (< 26 MB):
#    - Baca & Tulis EKSKLUSIF ke `data/ps2_threads_unsplash_history.db` sahaja.
#    - `data/ps2_shopee_products.db` dibuka secara READ-ONLY (`?mode=ro`) sahaja.
# 4. Bebenang 2 Peringkat Threads Graph API v1.0 (@ps2retro.my):
#    - Pos Utama (Root Carousel 2–4 Foto + 1 Topic Tag, 440–490 aksara bebas pautan):
#      dimuat naik sementara ke B2 melalui `X03_b2_proxy_client.py`
#      (`register_in_ledger=False`) dan dipadam semula selepas terbit.
#    - Balasan #1 (`reply_to_id`, 440–490 aksara): 70% Interaksi Komuniti
#      (tanpa pautan) / 30% Promosi Shopee Bersasar.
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
# PENYEDIAAN LALUAN & IMPORT MODUL TERAS (TANPA MENULIS KE .DB LAIN)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("PS2N_VISION_MAX_DIM", "384")
os.environ.setdefault("PS2N_VISION_MAX_TOKENS", "1000")
os.environ.setdefault("PS2N_LLM_N_CTX", "4096")

_x18_mod: Any = importlib.import_module("X18_unsplash_curated_fetcher")
getattr(_x18_mod, "_load_env_local_if_present")()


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
_b2_mod: Any = _load_module("X03_b2_proxy_client", ENGINE_01_DIR / "X03_b2_proxy_client.py")
_redis_mod: Any = _load_module("X04_redis_sharded", ENGINE_01_DIR / "X04_redis_sharded.py")
_vector_mod: Any = _load_module("X05_vector_sharded", ENGINE_01_DIR / "X05_vector_sharded.py")
_llm_mod: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
_vision_mod: Any = _load_module("X07_vision_ocr_analyzer", ENGINE_01_DIR / "X07_vision_ocr_analyzer.py")
t02: Any = _load_module("T02_threads_config_loader", CURRENT_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module("T03_threads_bm_language_guard", CURRENT_DIR / "T03_threads_bm_language_guard.py")

# Pastikan X03, X04, X05 tidak menulis ke ps2_sqlite_ledger.db supaya hanya DB T19 disentuh
for _mod in (_b2_mod, _redis_mod, _vector_mod):
    _ledger_obj = getattr(_mod, "ledger_db", None)
    if _ledger_obj is not None and hasattr(_ledger_obj, "record_account_activity"):
        _ledger_obj.record_account_activity = lambda *a, **kw: None

b2_proxy: Any = getattr(_b2_mod, "b2_proxy")
PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")
vision_analyzer: Any = getattr(_vision_mod, "vision_analyzer")

# ==============================================================================
# KONFIGURASI TERASING UNTUK T19 (THREADS UNSPLASH GALLERY)
# ==============================================================================
MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "t19_unsplash_run"

# Satu-satunya fail pangkalan data Baca & Tulis untuk T19
THREADS_UNSPLASH_DB_PATH: Path = DATA_DIR / "ps2_threads_unsplash_history.db"
# Pangkalan data Shopee dibuka dalam mod READ-ONLY (?mode=ro) sahaja
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

OCR_LEDGER_JSON: Path = TEMP_DIR / "t19_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "t19_last_threads_unsplash.json"

# Ruang nama Redis & Vector eksklusif untuk T19
threads_unsplash_redis = PS2RedisShardedManager(namespace="ps2n_threads_unsplash")
threads_unsplash_vector = PS2VectorShardedManager(namespace="ps2n_threads_unsplash")

# Arahkan atribut X18 ke ruang nama & DB T19 supaya sifar sentuhan pada DB/Redis X19 & B19
for _r_attr in ("unsplash_redis", "redis_sharded"):
    if hasattr(_x18_mod, _r_attr):
        setattr(_x18_mod, _r_attr, threads_unsplash_redis)
for _v_attr in ("unsplash_vector", "vector_sharded"):
    if hasattr(_x18_mod, _v_attr):
        setattr(_x18_mod, _v_attr, threads_unsplash_vector)
for _db_attr in ("UNSPLASH_HISTORY_DB_PATH", "HISTORY_DB_PATH"):
    if hasattr(_x18_mod, _db_attr):
        setattr(_x18_mod, _db_attr, THREADS_UNSPLASH_DB_PATH)

UNSPLASH_CURATED_CATEGORIES: Dict[str, Any] = getattr(_x18_mod, "UNSPLASH_CURATED_CATEGORIES")
fetch_and_prepare_unsplash_photos: Any = getattr(_x18_mod, "fetch_and_prepare_unsplash_photos")
download_and_prepare_reserve_photos: Any = getattr(_x18_mod, "download_and_prepare_reserve_photos")
mark_rejected_face_photos_180d: Any = getattr(_x18_mod, "mark_rejected_face_photos_180d")
mark_unsplash_photos_used_6_months: Any = getattr(_x18_mod, "mark_unsplash_photos_used_6_months")

# Had Aksara Threads (Hard limit = 500 | Sasaran Ketat = 440 - 490 aksara)
THREADS_MIN_CHARS: int = 440
THREADS_MAX_CHARS: int = 490
THREADS_HARD_LIMIT: int = 500
THREADS_MAX_TOKENS: int = 2500

OCR_MAX_TOKENS: int = 1000
UNSPLASH_VISION_MAX_DIM: int = 384
UNSPLASH_VISION_TARGET_BYTES: int = 22 * 1024
UPLOAD_MAX_IMAGE_BYTES: int = 950 * 1024

MIN_CLEAN_PHOTOS_TARGET: int = 2
MAX_FACE_REPLACEMENT_ROUNDS: int = 2

STORY_EXACT_COOLDOWN_DAYS: int = 180
STORY_SEMANTIC_EXACT_DAYS: int = 60
STORY_SEMANTIC_SIMILAR_DAYS: int = 5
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
UNSPLASH_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATI_VISUAL",
        "label": "Mood 1 :: Pemerhatian Struktur & Cahaya",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style_directive": "Fokus pada komposisi objek, pencahayaan, dan suasana sebenar yang kelihatan dalam setiap gambar.",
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
        "persona_guide": "Gaya abang-abang santai yang suka menghargai barangan klasik dan perkakasan lama.",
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

POST1_FOOTER_TEMPLATES: List[str] = [
    "\n\n{credit_line}\n🧵 Sembang lanjut & perkongsian komuniti ada di balasan bawah 👇",
    "\n\n{credit_line}\n💬 Gambar nombor berapa pilihan korang? Sambung sembang kat bawah 👇",
    "\n\n{credit_line}\n🕹️ Tengok balasan pertama kat bawah untuk sembang lanjut dengan geng retro 👇",
    "\n\n{credit_line}\n✨ Suasana macam ni memang menggamit memori kan? Kongsi kat bawah 👇",
]

UNSPLASH_PADDING_POOL: List[str] = [
    "Gabungan tona pencahayaan serta susunan objek dalam galeri kali ini memberikan ketenangan mata selepas seharian berurusan dengan kerja.",
    "Bagi peminat estetika retro di Malaysia, suasana ringkas yang penuh nilai sentimental era 2000-an sentiasa mempunyai daya tarikan tersendiri.",
    "Setiap bingkai gambar seolah-olah membawa semula ingatan zaman lepak santai di ruang tamu sambil menghayati suasana sekeliling tanpa tergesa-gesa.",
    "Kadang-kadang kita hanya perlukan beberapa minit ruang rehat untuk menghargai perincian visual yang mendamaikan fikiran seperti ini.",
    "Walaupun dunia teknologi terus bergerak pantas, keindahan sudut klasik dan pencahayaan hangat tetap menjadi pilihan ramai sampai hari ini.",
]

UNSPLASH_MICRO_CLOSERS: List[str] = [
    "Memang menggamit kenangan zaman sekolah dulu.",
    "Suasana tenang macam ni memang terapi minda.",
    "Nostalgia era 2000-an sentiasa segar dalam ingatan.",
    "Minat peminat retro di Malaysia memang tak pernah padam.",
]

ORGANIC_REPLY_HEADS: List[str] = [
    "💬 Antara gambar-gambar dalam galeri kali ni, gambar nombor berapa yang paling kena dengan citarasa korang? Min sendiri suka tengok bagaimana pencahayaan dan susunan ruang dalam koleksi ni mencipta suasana tenang yang terus menggamit memori zaman sekolah dulu.",
    "🕹️ Jujur cakap geng, kalau korang diberi peluang susun balik satu sudut santai kat rumah, tema macam mana korang pilih? Sama ada gaya minimalis dengan lampu meja hangat atau sudut klasik era PlayStation 2, kedua-duanya memang juara untuk melepaskan penat kerja.",
    "🌙 Suasana dalam koleksi gambar ni memang menggamit kenangan lama zaman lepak depan TV kotak kat ruang tamu! Korang dari negeri mana yang tengah singgah tengok galeri Threads hari ni, dan macam mana cuaca kat tempat korang sekarang?",
    "☕ Waktu {period} macam ni paling sedap layan secawan kopi panas atau teh tarik sambil menikmati suasana damai kat rumah. Korang jenis suka buat kerja atau berehat dalam bilik terang-benderang ke lebih gemar lampu malap yang menenangkan fikiran?",
    "💾 Benda lama dan sudut klasik ni nilai dia bukan pada harga semata-mata, tapi pada kenangan mahal yang melekat di situ! Cuba kongsi satu memori zaman korang membesar era 2000-an yang sampai sekarang masih segar dalam ingatan korang.",
    "🎯 Gambar macam ni kalau dijadikan wallpaper telefon atau skrin komputer pun memang sedap mata memandang! Kalau korang dapat cuti sehari tanpa gangguan kerja atau mesej, apa aktiviti santai pertama yang korang nak buat kat rumah?",
]

ORGANIC_REPLY_PADDING: List[str] = [
    "Sekali-sekala jauhkan diri sekejap dari kesibukan harian memang membantu menyegarkan semula fikiran kita.",
    "Komuniti retro di Malaysia sentiasa meriah bila berkongsi kisah sudut santai dan koleksi lama masing-masing.",
    "Terima kasih kepada korang yang sudi singgah, baca sampai habis, dan memeriahkan ruang sembang kita.",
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
# 2. KONTEKS MASA MALAYSIA (MYT) & OCR STRUKTUR GAMBAR (1 GAMBAR / PANGGILAN)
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
                mark_rejected_face_photos_180d(round_rejected, post_uid="t19_face_reject")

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
# 3. PENGURUS PANGKALAN DATA EKSKLUSIF T19 (`data/ps2_threads_unsplash_history.db`)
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


class ThreadsUnsplashStore:
    """
    Pengurus pangkalan data eksklusif untuk T19:
    - Baca & Tulis EKSKLUSIF: `data/ps2_threads_unsplash_history.db`.
    - Baca Sahaja (?mode=ro): `data/ps2_shopee_products.db`.
    """

    def __init__(self, db_path: Path = THREADS_UNSPLASH_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS threads_unsplash_history (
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
                    topic_tag TEXT DEFAULT '',
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    post_chars INTEGER DEFAULT 0,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    reply_text TEXT NOT NULL,
                    reply_chars INTEGER DEFAULT 0,
                    threads_post_id TEXT DEFAULT '',
                    threads_reply_id TEXT DEFAULT '',
                    vector_shard INTEGER DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tuh_epoch ON threads_unsplash_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tuh_hash ON threads_unsplash_history(story_hash)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 10) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM threads_unsplash_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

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

        picked_code = threads_unsplash_redis.pick_least_used_item(
            "t19_shopee_products",
            list(by_code.keys()),
            exclude_ids=recent_codes,
        )
        return by_code.get(picked_code or "", compat_prods[0])

    def save_record(self, rec: Dict[str, Any], photos: List[Dict[str, Any]]) -> None:
        post_uid = rec["post_uid"]
        unsplash_ids = [str(p["id"]) for p in photos]
        photo_shas = [str(p["sha256"]) for p in photos if p.get("sha256")]
        photographers = [str(p["photographer_name"]) for p in photos]

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO threads_unsplash_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, unsplash_query, unsplash_ids_json,
                    photo_sha256_json, photographers_json, photo_count, topic_tag,
                    story_bm, post_caption, post_chars, story_hash, reply_mode,
                    shopee_product_code, shopee_url, reply_text, reply_chars,
                    threads_post_id, threads_reply_id, vector_shard
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

        threads_unsplash_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "source": "threads_unsplash",
                "published_at": rec["posted_epoch"],
                "threads_post_id": rec["threads_post_id"],
                "threads_reply_id": rec["threads_reply_id"],
                "topic_category": rec["topic_category"],
                "unsplash_ids": unsplash_ids,
            },
            dedup_fingerprint=f"t19_story:{rec['story_hash']}",
            dedup_ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
        )
        threads_unsplash_redis.increment_rotation_score("t19_mood_presets", rec["mood_id"])
        if rec["reply_mode"] == "SHOPEE_PROMO_30" and rec["shopee_product_code"] != "TRAFFIC_ONLY":
            threads_unsplash_redis.increment_rotation_score("t19_shopee_products", rec["shopee_product_code"])

        try:
            threads_unsplash_vector.upsert_story_vector(
                post_uid=post_uid,
                game_title=f"t19_unsplash:{rec['topic_category']}:{rec['unsplash_query']}",
                story_text=rec["story_bm"],
                extra_meta={
                    "platform": "threads_unsplash",
                    "topic_category": rec["topic_category"],
                    "posted_epoch": rec["posted_epoch"],
                },
            )
        except Exception:
            pass


# ==============================================================================
# 4. PENJANA CERITA THREADS 440–490 AKSARA (THINKING AKTIF, MAX_TOKENS=2500)
# ==============================================================================
def _format_unsplash_credit_line(photos: List[Dict[str, Any]]) -> str:
    unique_names: List[str] = []
    for ph in photos:
        name = str(ph.get("photographer_name", "")).strip()
        if name and name not in unique_names:
            unique_names.append(name)
    if not unique_names:
        return "📸 Foto: Koleksi Kurasi Unsplash"
    if len(unique_names) <= 2:
        return f"📸 Foto: {', '.join(unique_names)} / Unsplash"
    return f"📸 Foto: {unique_names[0]}, {unique_names[1]} & rakan / Unsplash"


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


def _invoke_stateless_thinking_call(
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = THREADS_MAX_TOKENS,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    use_thinking = bool(mood.get("enable_thinking", True))

    if use_thinking:
        sys_msg = system_prompt.strip()
        usr_msg = (
            f"{user_prompt.strip()}\n\n"
            "(Fikirkan dahulu secara ringkas dalam <think>...</think> tentang bagaimana susunan "
            "gambar-gambar ini saling berkait dari segi suasana, pencahayaan, dan jalan cerita dalam "
            "Bahasa Melayu Malaysia yang santai sebelum menulis jawapan akhir selepas </think>.)"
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


def generate_threads_unsplash_post_440_to_490(
    mood: Dict[str, Any],
    story_brief: str,
    topic_category: str,
    unsplash_query: str,
    photos: List[Dict[str, Any]],
    cal_ctx: Dict[str, Any],
    used_sentences: Set[str],
) -> Tuple[str, str, str, int]:
    """
    Menjana Pos Utama Galeri Threads (440–490 aksara, bebas pautan) menggunakan
    mod THINKING aktif (max_tokens=2500) + atribusi rasmi jurugambar Unsplash.
    """
    self_ref = random.choice(["min", "admin"])
    char_obj = cal_ctx["character"]
    photo_count = len(photos)
    em_a, em_b = random.choice(TEMPLATE_EMOJI_PAIRS)
    credit_line = _format_unsplash_credit_line(photos)

    topic_map_bm = {
        "UNSPLASH_RETRO_GAMING": "Galeri Konsol & Perkakasan Retro",
        "UNSPLASH_ARCADE_CRT": "Nostalgia Arkad & Skrin Klasik",
        "UNSPLASH_DESK_SETUP_RGB": "Inspirasi Sudut Meja & Neon",
        "UNSPLASH_TECH_HARDWARE": "Perincian Perkakasan & Storan",
        "UNSPLASH_RAINY_NIGHT_MOOD": "Suasana Hujan & Lampu Hangat",
        "UNSPLASH_CYBER_NEON_CITY": "Estetika Cahaya Neon Malam",
        "UNSPLASH_NATURE_SERENITY": "Ketenangan Alam & Ruang Rehat",
        "UNSPLASH_COZY_COFFEE_DESK": "Sudut Kopi & Masa Santai",
        "UNSPLASH_VINYL_RETRO_AUDIO": "Koleksi Audio Klasik & Retro",
        "UNSPLASH_NOSTALGIC_STREETS": "Lorong & Suasana Kenangan Lama",
    }
    header_title = topic_map_bm.get(topic_category.upper(), "Sorotan Galeri Visual Retro")
    header_line = f"{em_a} {header_title} ({photo_count} Foto) {em_b}\n\n"
    footer_block = random.choice(POST1_FOOTER_TEMPLATES).format(credit_line=credit_line)

    target_min = max(220, THREADS_MIN_CHARS - len(header_line) - len(footer_block))
    target_max = max(target_min + 25, THREADS_MAX_CHARS - len(header_line) - len(footer_block))

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai Malaysia berusia 35 tahun yang mengendalikan akaun Threads "
        "'PS2 Retro Nostalgia' (@ps2retro.my).\n"
        f"Watak hari ni: {char_obj['label']} — {char_obj['persona_guide']}\n"
        f"Gaya penulisan ({mood['label']}): {mood['style_directive']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"- Tulis 2 hingga 3 ayat cerita santai dalam Bahasa Melayu Malaysia harian (sepanjang {target_min} hingga {target_max} aksara) "
        f"yang menghubungkan keseluruhan struktur {photo_count} keping gambar dalam galeri ini.\n"
        f"- Bahasakan diri sebagai '{self_ref}' dan sapa pembaca sebagai 'korang' atau 'geng'.\n"
        f"- Waktu sekarang ialah {cal_ctx['period']} ({cal_ctx['allowed_cues']}).\n"
        "- Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa pautan URL, dan tutup dengan noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"Tema galeri ({photo_count} keping gambar): {unsplash_query}\n"
        f"Struktur & Susunan Gambar (OCR):\n{story_brief}\n\n"
        f"Tulis kapsyen Threads Bahasa Melayu Malaysia daripada '{self_ref}' ({target_min}-{target_max} aksara):"
    )

    chosen_body = ""
    vec_shard = 0

    for _ in range(1, 6):
        inf = _invoke_stateless_thinking_call(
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
        if not ok_bm or len(cleaned) < 140:
            continue
        if re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
            continue

        s_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
        dup_r, _ = threads_unsplash_redis.is_duplicate_fingerprint(f"t19_story:{s_hash}")
        if dup_r:
            continue

        try:
            is_dup_v, _, v_shard = threads_unsplash_vector.check_semantic_duplicate(
                game_title=f"t19_unsplash:{topic_category}:{unsplash_query}",
                candidate_story=cleaned,
                similarity_threshold=0.80,
                exact_threshold=0.95,
                exact_cooldown_days=STORY_SEMANTIC_EXACT_DAYS,
                similar_cooldown_days=STORY_SEMANTIC_SIMILAR_DAYS,
                now_epoch=cal_ctx["now_epoch"],
            )
            if is_dup_v:
                continue
            vec_shard = v_shard
        except Exception:
            vec_shard = 0

        chosen_body = cleaned
        if len(cleaned) >= max(185, target_min - 35):
            break

    if not chosen_body:
        chosen_body = (
            f"Susunan {photo_count} gambar bertema {unsplash_query} kali ini memang sedap pandangan mata "
            f"dan menggamit suasana santai {cal_ctx['period'].lower()} {self_ref} bersama korang semua."
        )

    final_caption = _assemble_strict_440_to_490(
        header_line=header_line,
        narrative_body=chosen_body,
        footer_block=footer_block,
        padding_pool=UNSPLASH_PADDING_POOL,
        micro_closers=UNSPLASH_MICRO_CLOSERS,
        used_sentences=used_sentences,
    )
    final_hash = hashlib.sha256(final_caption.lower().encode("utf-8")).hexdigest()
    return chosen_body, final_caption, final_hash, vec_shard


def build_threads_unsplash_reply_440_to_490(
    is_gaming_eligible: bool,
    topic_hint: str,
    recent_posts: List[Dict[str, Any]],
    store: ThreadsUnsplashStore,
    cal_ctx: Dict[str, Any],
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
            micro_closers=UNSPLASH_MICRO_CLOSERS,
            used_sentences=used_sentences,
        )
        return {
            "reply_mode": "SHOPEE_PROMO_30",
            "shopee_product_code": str(product["product_code"]),
            "shopee_product_name": short_prod,
            "shopee_url": shopee_url,
            "reply_text": reply_final,
        }

    period_str = str(cal_ctx.get("period") or "santai").strip().lower()
    head_org = random.choice(ORGANIC_REPLY_HEADS).format(period=period_str)
    reply_org_final = _assemble_strict_440_to_490(
        header_line="",
        narrative_body=head_org,
        footer_block="",
        padding_pool=ORGANIC_REPLY_PADDING,
        micro_closers=UNSPLASH_MICRO_CLOSERS,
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
# 5. MUAT NAIK SEMENTARA & AUTO-PADAM B2 (X03) + PENERBIT THREADS CAROUSEL v1.0
# ==============================================================================
def _prepare_clean_jpeg_bytes(src_path: Path) -> bytes:
    with Image.open(src_path) as im_raw:
        im = im_raw.convert("RGB")
        if max(im.size) > 1280:
            im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        from io import BytesIO

        for q in (88, 80, 72, 62):
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=q, optimize=True)
            raw = buf.getvalue()
            if len(raw) <= UPLOAD_MAX_IMAGE_BYTES:
                return raw
        buf_min = BytesIO()
        im.save(buf_min, format="JPEG", quality=55, optimize=True)
        return buf_min.getvalue()


def upload_temp_photos_to_b2(clean_photos: List[Dict[str, Any]], post_uid: str) -> List[Dict[str, Any]]:
    """Memuat naik gambar sementara ke B2 melalui X03 (`register_in_ledger=False`) untuk Threads Carousel."""
    uploaded: List[Dict[str, Any]] = []
    for idx, ph in enumerate(clean_photos[:4], 1):
        lp = Path(ph["local_path"])
        if not lp.exists():
            continue
        remote_key = f"temp/t19_threads_unsplash/{post_uid}_{idx:02d}_{ph['id']}.jpg"
        raw_bytes = _prepare_clean_jpeg_bytes(lp)

        ok_up, info_up, msg_up = b2_proxy.upload_bytes(
            data=raw_bytes,
            remote_path=remote_key,
            content_type="image/jpeg",
            register_in_ledger=False,
        )
        if not ok_up or not isinstance(info_up, dict):
            raise RuntimeError(f"Gagal muat naik gambar sementara {lp.name} ke B2: {msg_up}")

        pub_url = str(info_up.get("proxy_url") or "").strip()
        bucket_name = str(info_up.get("bucket_name") or "").strip()
        file_path = str(info_up.get("file_path") or remote_key).strip()
        b_idx = info_up.get("bucket_index")

        if not pub_url.startswith("http") or not bucket_name:
            raise RuntimeError(f"Respons proksi B2 tidak lengkap bagi {lp.name}: {info_up}")

        uploaded.append(
            {
                "public_url": pub_url,
                "bucket_name": bucket_name,
                "file_path": file_path,
                "bucket_index": b_idx,
                "photographer": str(ph.get("photographer_name") or "Unsplash"),
            }
        )
    return uploaded


def cleanup_temp_b2_photos(uploaded_records: List[Dict[str, Any]]) -> None:
    """Memadam semula fail gambar sementara dari Backblaze B2 selepas Threads selesai terbit."""
    if not uploaded_records:
        return
    for rec in uploaded_records:
        try:
            b_name = str(rec.get("bucket_name") or "").strip()
            f_path = str(rec.get("file_path") or "").strip()
            b_idx = rec.get("bucket_index")
            if b_name and f_path:
                ok_del, del_msg = b2_proxy.delete_file(
                    bucket_name=b_name,
                    remote_path=f_path,
                    acc_index=int(b_idx) if b_idx is not None else None,
                )
                if not ok_del:
                    console.print(f"[yellow]⚠️ Amaran padam B2 ({f_path}): {del_msg}[/yellow]")
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran padam fail sementara B2: {exc}[/yellow]")


class ThreadsUnsplashPublisher:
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

    def wait_container_finished(self, container_id: str, max_wait_sec: int = 60) -> None:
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
                raise RuntimeError(f"Kontena Threads gagal diproses ({container_id}): {json.dumps(data)}")
            time.sleep(3.0)
        raise TimeoutError(f"Tamat masa menunggu status FINISHED bagi kontena Threads: {container_id}")

    def publish_carousel_with_reply(
        self,
        uploaded_items: List[Dict[str, Any]],
        main_caption: str,
        reply_text: str,
        topic_tag: str,
        alt_base: str,
    ) -> Dict[str, str]:
        if len(main_caption) > THREADS_HARD_LIMIT:
            raise ValueError(f"Pos Utama melebihi had 500 aksara ({len(main_caption)}).")
        if len(reply_text) > THREADS_HARD_LIMIT:
            raise ValueError(f"Balasan #1 melebihi had 500 aksara ({len(reply_text)}).")
        if not uploaded_items:
            raise ValueError("Tiada gambar dimuat naik ke B2 untuk diterbitkan ke Threads.")

        root_post_id = ""
        if len(uploaded_items) >= 2:
            try:
                child_ids: List[str] = []
                for idx, item in enumerate(uploaded_items[:4], 1):
                    c = self._post_form(
                        f"{self.user_id}/threads",
                        {
                            "media_type": "IMAGE",
                            "image_url": item["public_url"],
                            "is_carousel_item": "true",
                            "alt_text": f"{alt_base[:130]} — Foto {idx} oleh {item['photographer']} (Unsplash)",
                        },
                    )
                    cid = str(c["id"])
                    self.wait_container_finished(cid, max_wait_sec=45)
                    child_ids.append(cid)

                parent = self._post_form(
                    f"{self.user_id}/threads",
                    {
                        "media_type": "CAROUSEL",
                        "children": ",".join(child_ids),
                        "text": main_caption,
                        "topic_tag": topic_tag,
                    },
                )
                parent_id = str(parent["id"])
                self.wait_container_finished(parent_id, max_wait_sec=45)
                time.sleep(4.0)

                last_pub_err: Optional[Exception] = None
                for pub_try in range(1, 4):
                    try:
                        pub = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": parent_id})
                        root_post_id = str(pub["id"])
                        break
                    except Exception as p_exc:
                        last_pub_err = p_exc
                        time.sleep(3.0 * pub_try)
                if not root_post_id:
                    assert last_pub_err is not None
                    raise last_pub_err
            except Exception as car_exc:
                console.print(f"[yellow]⚠️ Fallback Carousel ke 1 Gambar pertama ({car_exc})...[/yellow]")

        if not root_post_id:
            first = uploaded_items[0]
            single = self._post_form(
                f"{self.user_id}/threads",
                {
                    "media_type": "IMAGE",
                    "image_url": first["public_url"],
                    "text": main_caption,
                    "topic_tag": topic_tag,
                    "alt_text": f"{alt_base[:140]} — Foto oleh {first['photographer']} (Unsplash)",
                },
            )
            single_id = str(single["id"])
            self.wait_container_finished(single_id, max_wait_sec=45)
            time.sleep(2.5)
            pub_s = self._post_form(f"{self.user_id}/threads_publish", {"creation_id": single_id})
            root_post_id = str(pub_s["id"])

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
# 6. ORKESTRATOR UTAMA CLI (`T19`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="T19: Threads Unsplash Gallery Persona Auto-Poster (440-490 Aksara)")
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa terbit ke Threads atau muat naik B2.")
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
        lock_token = threads_unsplash_redis.acquire_lock("t19_threads_unsplash_post", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Proses T19 lain sedang aktif. Larian dihentikan.[/yellow]")
            return 0

    uploaded_b2_records: List[Dict[str, Any]] = []
    try:
        store = ThreadsUnsplashStore(THREADS_UNSPLASH_DB_PATH)
        recent_posts = store.get_recent_posts(limit=10)
        char_obj = cal_ctx["character"]

        last_mood_id = str(recent_posts[0].get("mood_id", "")) if recent_posts else ""
        avail_moods = [m for m in UNSPLASH_4_MOOD_PRESETS if m["mood_id"] != last_mood_id] or UNSPLASH_4_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)
        chosen_topic_tag = random.choice(TOPIC_TAGS_POOL)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: THREADS UNSPLASH GALLERY (T19)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: @ps2retro.my | {cal_ctx['timestamp_display']}\n"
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

        used_sentences: Set[str] = set()

        # 3. Penjanaan Kapsyen Galeri Threads (THINKING 2500 Token + 440–490 Aksara)
        try:
            with console.status("[bold cyan]3. Menjana kapsyen galeri Threads (THINKING 2500 token, 440–490 aksara)...[/bold cyan]"):
                story_bm, post_caption, story_hash, vec_shard = generate_threads_unsplash_post_440_to_490(
                    mood=chosen_mood,
                    story_brief=ocr_pkg["story_brief"],
                    topic_category=pex_pkg["category"],
                    unsplash_query=pex_pkg["query"],
                    photos=clean_photos,
                    cal_ctx=cal_ctx,
                    used_sentences=used_sentences,
                )
        finally:
            llm_engine.unload()

        # 4. Bina Balasan #1 Threads (440–490 Aksara: 70% Interaksi / 30% Shopee Bersasar)
        is_gaming_eligible = bool(pex_pkg["is_gaming_promo_eligible"] or ocr_pkg["visual_has_gaming_elements"])
        force_mode = None if args.promo_mode == "auto" else args.promo_mode
        reply_pkg = build_threads_unsplash_reply_440_to_490(
            is_gaming_eligible=is_gaming_eligible,
            topic_hint=f"{pex_pkg['category']} {pex_pkg['query']} {ocr_pkg['story_brief']}",
            recent_posts=recent_posts,
            store=store,
            cal_ctx=cal_ctx,
            used_sentences=used_sentences,
            force_promo_mode=force_mode,
        )

        c_post = len(post_caption)
        c_rep = len(reply_pkg["reply_text"])
        photographers_str = ", ".join(dict.fromkeys(str(p["photographer_name"]) for p in clean_photos))

        tbl = Table(title="Ringkasan Produksi Galeri Unsplash Threads (T19)", box=box.ROUNDED, header_style="bold yellow")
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
                f"[bold yellow]1/2 POS GALERI UTAMA THREADS ({c_post}/500 aksara | Topic: #{chosen_topic_tag} | Tanpa Pautan):[/bold yellow]\n"
                f"[white]{post_caption}[/white]\n\n"
                f"[bold green]2/2 BALASAN PERTAMA ({reply_pkg['reply_mode']} | {c_rep}/500 aksara):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Galeri Unsplash Threads T19",
                border_style="green",
            )
        )

        # 5. Muat Naik Sementara ke B2 -> Terbit ke Threads -> Auto-Padam Fail B2
        threads_res = {"post_id": "DRY_RUN", "reply_id": "DRY_RUN"}
        post_uid = f"t19_{cal_ctx['now_epoch']}_{story_hash[:10]}"

        if not args.dry_run:
            creds = t02.load_threads_credentials(sync_gh_secret=False)
            with console.status("[bold cyan]4. Memuat naik gambar sementara ke Backblaze B2 (X03)...[/bold cyan]"):
                uploaded_b2_records = upload_temp_photos_to_b2(clean_photos, post_uid=post_uid)

            with console.status("[bold cyan]5. Menerbitkan Galeri Carousel & Balasan #1 ke Threads (@ps2retro.my)...[/bold cyan]"):
                pub = ThreadsUnsplashPublisher(user_id=creds.user_id, access_token=creds.access_token)
                threads_res = pub.publish_carousel_with_reply(
                    uploaded_items=uploaded_b2_records,
                    main_caption=post_caption,
                    reply_text=reply_pkg["reply_text"],
                    topic_tag=chosen_topic_tag,
                    alt_base=f"Galeri {pex_pkg['query']}",
                )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT GALERI KE THREADS (@ps2retro.my)![/bold green]\n"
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
            "character_id": char_obj["char_id"],
            "topic_category": pex_pkg["category"],
            "unsplash_query": pex_pkg["query"],
            "photo_count": len(clean_photos),
            "photographers": photographers_str,
            "topic_tag": chosen_topic_tag,
            "story_bm": story_bm,
            "post_caption": post_caption,
            "post_chars": c_post,
            "story_hash": story_hash,
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_text": reply_pkg["reply_text"],
            "reply_chars": c_rep,
            "threads_post_id": threads_res["post_id"],
            "threads_reply_id": threads_res["reply_id"],
            "vector_shard": vec_shard,
        }

        if not args.dry_run:
            store.save_record(rec=final_record, photos=clean_photos)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif T19 (ps2_threads_unsplash_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Laporan JSON disimpan di: {LAST_OUTPUT_JSON}[/dim]")
        return 0
    finally:
        if uploaded_b2_records:
            time.sleep(2.0)
            cleanup_temp_b2_photos(uploaded_b2_records)
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        _clean_wal(THREADS_UNSPLASH_DB_PATH)
        if lock_token:
            threads_unsplash_redis.release_lock("t19_threads_unsplash_post", lock_token)


if __name__ == "__main__":
    sys.exit(main())
