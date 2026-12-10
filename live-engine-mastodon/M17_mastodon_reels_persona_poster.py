#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN VIDEO REELS PERSONA MASTODON (M17)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M17_mastodon_reels_persona_poster.py
#
# FUNGSI UTAMA:
# 1. Muzik Tempatan `assets/music/` + Analisis Akustik Librosa + Durasi Unik
#    Rawak (`30-60` Saat):
#    - Menggilirkan koleksi muzik di `assets/music/` melalui jadual terasing
#      dalam `data/ps2_mastodon_reels_history.db`.
#    - Memilih durasi rawak unik antara 30 hingga 60 saat yang tidak sama
#      dengan siaran terdahulu.
# 2. Penarikan 3-6 Klip Pexels 9:16 (16 Kategori & 130+ Kata Kunci) + Penggantian
#    Pintar Klip Berwajah (180-Hari Cooldown):
#    - Mengekstrak tepat 2 snapshot per video @ 384px (6-12 snapshot bagi 3-6
#      video).
# 3. OCR M07 (`384px`, `2500` Token, `no_thinking`, `1` Gambar/Proses `llm.reset()`):
#    - Setiap snapshot diproses satu demi satu secara stateless dengan
#      `llm.reset()` sebelum setiap panggilan, diikuti `unload()` VLM.
#    - Keseluruhan catatan OCR daripada semua snapshot diberikan SEPENUHNYA
#      kepada LLM teks tanpa sebarang pemotongan aksara.
# 4. Inferens Model 4B Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`):
#    - 1 tugasan = 1 panggilan menggunakan 4 Mood Penalaan Stabil (`temp=0.30-0.52`).
# 5. Siaran Video Reels ke Mastodon + Balasan Pertama (70% Organik / 30% Shopee
#    Read-Only `?mode=ro` dari `data/ps2_shopee_products.db`).
# ==============================================================================

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import gc
import hashlib
import importlib
import importlib.util
import json
import random
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import urlparse

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS F01, F03 (10-AKAUN REDIS) & M07 (OCR MASTODON 384PX)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_env_fallback() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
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


fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")
m07_mod: Any = _load_module("M07_mastodon_vision_ocr", CURRENT_DIR / "M07_mastodon_vision_ocr.py")

ps2art_redis: Any = getattr(f03, "ps2art_redis")
mastodon_vision_ocr: Any = getattr(m07_mod, "mastodon_vision_ocr")

# ==============================================================================
# KONFIGURASI PENALAAN M17
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
WORK_DIR: Path = TEMP_DIR / "m17_reels_run"
MUSIC_DIR: Path = PROJECT_ROOT / "assets" / "music"

# Pangkalan Data Eksklusif M17 (Baca & Tulis)
M17_REELS_DB_PATH: Path = DATA_DIR / "ps2_mastodon_reels_history.db"
# Pangkalan Data Shopee (Baca Sahaja ?mode=ro)
SHOPEE_DB_RO_PATH: Path = DATA_DIR / "ps2_shopee_products.db"

OCR_SESSIONS_JSON: Path = TEMP_DIR / "m17_ocr_sessions.json"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m17_last_mastodon_reels.json"

# Tepat 3 Fail .txt dalam live-engine-mastodon/prompts/
M17_CATEGORIES_TXT: Path = PROMPTS_DIR / "m17_pexels_categories.txt"
M17_PROMPTS_TXT: Path = PROMPTS_DIR / "m17_prompts_bm.txt"
M17_FILTERS_TXT: Path = PROMPTS_DIR / "m17_filters_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()
PEXELS_API_KEY: str = os.getenv("PS2N_PEXELS_API_KEY", "").strip()

REEL_WIDTH: int = 1080
REEL_HEIGHT: int = 1920
MIN_CLIPS_COUNT: int = 3
MAX_CLIPS_COUNT: int = 6
MIN_DURATION_SEC: int = 30
MAX_DURATION_SEC: int = 60
MAX_FACE_REPLACEMENT_ROUNDS: int = 2

SNAPSHOTS_PER_CLIP: int = 2
OCR_MAX_DIM: int = 384
OCR_MAX_TOKENS: int = 2500

M17_N_CTX: int = 8192
M17_THINKING_MAX_TOKENS: int = 5000

VIDEO_COOLDOWN_DAYS: int = 180
STORY_EXACT_COOLDOWN_DAYS: int = 180
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

# 4 Mood Penalaan Stabil untuk Text-Only (temp=0.30 hingga 0.52)
M17_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_PEMERHATIAN_SAHAJA",
        "label": "Mood 1 :: Pemerhatian Bersahaja & Padat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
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
        "instruction": (
            "Gaya renungan lelaki Malaysia berusia 35 tahun yang menghargai ketenangan selepas penat bekerja, "
            "menghubungkan paparan visual dan muzik latar sebagai ruang rehat minda."
        ),
    },
    {
        "mood_id": "M3_SEMBANG_KEDAI_KOPI",
        "label": "Mood 3 :: Sembang Santai & Pancing Interaksi",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya borak santai macam kawan lama di kedai kopi Malaysia — mesra, ringan, dan menyelitkan "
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
        "instruction": (
            "Gaya penceritaan hidup yang menggamit kenangan zaman sekolah, kedai game, dan ruang tamu era "
            "2000-an berpandukan objek, cahaya, serta irama muzik dalam klip."
        ),
    },
]

GAMING_CATEGORY_KEYS: Set[str] = {
    "PS2_RETRO_CONSOLE",
    "HARDWARE_TECH_MACRO",
    "DESK_SETUP_MINIMAL",
}


# ==============================================================================
# 1. PEMUAT 3 FAIL `.TXT` (`m17_pexels_categories.txt`, `m17_prompts_bm.txt`, `m17_filters_guard.txt`)
# ==============================================================================
def load_m17_categories_txt() -> Dict[str, List[str]]:
    cats: Dict[str, List[str]] = {}
    cur_cat = ""
    if M17_CATEGORIES_TXT.exists():
        for raw in M17_CATEGORIES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                m = re.search(r"\[([A-Z0-9_]+)\]", s.upper())
                if m:
                    cur_cat = m.group(1)
                    cats.setdefault(cur_cat, [])
                continue
            if cur_cat:
                for q in s.split(","):
                    clean_q = re.sub(r"\s+", " ", q).strip()
                    if clean_q and clean_q not in cats[cur_cat]:
                        cats[cur_cat].append(clean_q)

    if not cats:
        cats = {
            "PS2_RETRO_CONSOLE": ["retro video game controller", "playstation controller close up", "crt television static"],
            "CYBER_NEON_VIBE": ["cyberpunk neon street night", "neon city rain reflection"],
            "COZY_RAIN_NIGHT": ["raindrops on window night", "cozy rainy night window"],
            "NATURE_CALM_ESCAPE": ["misty mountain sunrise", "calm ocean waves sunset"],
        }
    return cats


def load_m17_prompts_txt() -> Dict[str, Any]:
    sys_lines: List[str] = []
    hooks: List[Dict[str, str]] = []
    chars: List[Dict[str, str]] = []
    org_replies: List[str] = []
    shp_replies: List[str] = []
    sec = ""

    if M17_PROMPTS_TXT.exists():
        for raw in M17_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[REELS_SYSTEM_PROMPT]" in up:
                    sec = "SYS"
                elif "[HOOK_ANGLES]" in up:
                    sec = "HOOK"
                elif "[WEEKLY_CHARACTERS]" in up:
                    sec = "CHAR"
                elif "[ORGANIC_REPLIES_BM]" in up:
                    sec = "ORG"
                elif "[SHOPEE_REPLIES_BM]" in up:
                    sec = "SHP"
                continue
            if sec == "SYS":
                sys_lines.append(raw)
            elif sec == "HOOK" and "|" in s:
                parts = [p.strip() for p in s.split("|", 1)]
                if len(parts) == 2:
                    hooks.append({"hook_id": parts[0], "directive": parts[1]})
            elif sec == "CHAR" and "|" in s:
                parts = [p.strip() for p in s.split("|", 2)]
                if len(parts) == 3:
                    chars.append({"day": parts[0], "label": parts[1], "guide": parts[2]})
            elif sec == "ORG" and s:
                org_replies.append(s.replace("\\n", "\n"))
            elif sec == "SHP" and s:
                shp_replies.append(s.replace("\\n", "\n"))

    if not hooks:
        hooks = [{"hook_id": "HOOK_VISUAL_CAHAYA", "directive": "Mulakan ayat dengan menggambarkan visual dan suasana klip."}]
    if not chars:
        chars = [{"day": "0", "label": "Abang Santai Retro", "guide": "Nada santai dan mesra lelaki Malaysia 35 tahun."}]

    return {
        "reels_system": "\n".join(sys_lines).strip(),
        "hooks": hooks,
        "chars": chars,
        "organic_replies": org_replies or ["🎧 Alunan '{music_title}' ni memang ngam untuk waktu {period}. Korang tengah buat apa tu?"],
        "shopee_replies": shp_replies or ["🎮 Semak {product_name} ({game_hint}) di Shopee:\n👉 {shopee_url}"],
    }


def load_m17_filters_txt() -> Dict[str, Any]:
    face_hints: List[str] = []
    sens_tokens: List[str] = []
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    sec = ""

    if M17_FILTERS_TXT.exists():
        for raw in M17_FILTERS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[FACE_AND_CROWD_HINTS]" in up:
                    sec = "FACE"
                elif "[SENSITIVE_AND_TOXIC_TOKENS]" in up:
                    sec = "SENS"
                elif "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                continue
            if sec == "FACE":
                face_hints.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "SENS":
                sens_tokens.extend([x.strip().lower() for x in s.split(",") if x.strip()])
            elif sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))

    sens_src = list(dict.fromkeys(sens_tokens or ["kemalangan", "meninggal", "politik", "nsfw", "slot", "gacor"]))
    return {
        "face_hints": set(face_hints or ["selfie", "portrait", "headshot", "crowd", "human face", "wajah", "muka"]),
        "re_sensitive": re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sens_src) + r")\b", re.IGNORECASE),
        "phrases": phrases,
        "words": words,
    }


FILTERS_BUNDLE: Dict[str, Any] = load_m17_filters_txt()


# ==============================================================================
# 2. PANGKALAN DATA EKSKLUSIF M17 (`data/ps2_mastodon_reels_history.db`)
#    + ANALISIS MUZIK LIBROSA (`assets/music/`)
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


def _classify_music_vibe(bpm: float, centroid_hz: float = 1800.0, rms_energy: float = 0.08, track_title: str = "") -> str:
    bpm_int = int(round(bpm))
    is_bright = centroid_hz >= 1950.0
    is_punchy = rms_energy >= 0.085

    if bpm < 80.0:
        pool = (
            ["Melodi Akustik Perlahan & Angin Petang", "Alunan Klasik Nostalgia & Memori Silam", "Sentuhan Piano Lembut & Langit Senja"]
            if is_bright
            else ["Alunan Hening Malam & Terapi Minda Tenang", "Suasana Sunyi Hujan Renyai & Damai Jiwa", "Gema Malam Lengang & Refleksi Diri"]
        )
    elif bpm < 95.0:
        pool = (
            ["Petikan Gitar Santai & Udara Pagi Nyaman", "Alunan Santai Lepas Kerja & Lega Fikiran", "Melodi Damai Desa & Suasana Kampung"]
            if is_bright
            else ["Rentak Lo-Fi Hangat & Kopi Panas Santai", "Alunan Vinyl Klasik & Suasana Ruang Tamu", "Groove Malam Tenang & Lampu Kota"]
        )
    elif bpm < 110.0:
        if is_bright and is_punchy:
            pool = ["Harmoni Akustik Segar & Mood Positif", "Alunan Pemanduan Santai Balik Kampung", "Melodi Ceria Ringan & Langkah Tenang"]
        elif is_bright:
            pool = ["Alunan Sederhana Santai & Harmoni Ruang", "Irama Santai Petang & Secawan Teh Tarik", "Sentuhan Melodi Klasik & Fikiran Lapang"]
        else:
            pool = ["Rentak Santai Lepak Mamak & Borak Lama", "Groove Retro 2000-an & Kenangan Sekolah", "Alunan Bass Hangat & Suasana Santai"]
    elif bpm < 128.0:
        pool = (
            ["Rentak Segar Positif & Mood Santai", "Irama Ceria Hujung Minggu & Senyuman", "Melodi Rancak Ringan & Tenaga Pagi"]
            if is_bright
            else ["Rentak Funky Retro & Aura Nostalgia Hidup", "Groove Bandar Malam & Semangat Baharu", "Irama Moden Santai & Rentak Konsisten"]
        )
    else:
        pool = (
            ["Rentak Rancak Bertenaga & Semangat Membara", "Irama Laju Penuh Gaya & Mood Aktif"]
            if is_bright
            else ["Rentak Arked Klasik & Adrenalin Era 2000-an", "Beat Sintetik Bertenaga & Nostalgia Hidup"]
        )

    seed_key = f"{track_title.lower()}_{bpm_int}_{int(centroid_hz)}"
    idx = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return f"{pool[idx]} ({bpm_int} BPM)"


def analyze_track_with_librosa(media_path: Path, work_dir: Path, track_title: str = "") -> Tuple[float, List[float], int, str]:
    try:
        librosa: Any = importlib.import_module("librosa")
        np: Any = importlib.import_module("numpy")
        ffmpeg_exe = _resolve_ffmpeg()
        work_dir.mkdir(parents=True, exist_ok=True)
        probe_wav = work_dir / "m17_probe_beat_22k.wav"
        cmd = [ffmpeg_exe, "-y", "-i", str(media_path), "-t", "35", "-vn", "-ac", "1", "-ar", "22050", str(probe_wav)]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and probe_wav.exists() and probe_wav.stat().st_size > 2000:
            y, sr = librosa.load(str(probe_wav), sr=22050)
            tempo_raw, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
            bpm_val = float(np.asarray(tempo_raw).reshape(-1)[0]) if np.size(tempo_raw) > 0 else 96.0
            if bpm_val <= 10.0:
                bpm_val = 96.0
            bpm_rounded = round(bpm_val, 1)
            beat_times = [round(float(t), 2) for t in librosa.frames_to_time(beat_frames, sr=sr)]
            cent_arr = librosa.feature.spectral_centroid(y=y, sr=sr)
            rms_arr = librosa.feature.rms(y=y)
            centroid_hz = float(np.mean(cent_arr)) if np.size(cent_arr) > 0 else 1800.0
            rms_energy = float(np.mean(rms_arr)) if np.size(rms_arr) > 0 else 0.08
            probe_wav.unlink(missing_ok=True)
            vibe_label = _classify_music_vibe(bpm_rounded, centroid_hz, rms_energy, track_title or media_path.stem)
            return bpm_rounded, beat_times, len(beat_times), vibe_label
    except Exception:
        pass

    fallback_beats = [round(i * 0.625, 2) for i in range(1, 100)]
    return 96.0, fallback_beats, len(fallback_beats), _classify_music_vibe(96.0, track_title=track_title or media_path.stem)


class MastodonReelsStore:
    def __init__(self, db_path: Path = M17_REELS_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_reels_history (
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
                    video_duration_sec INTEGER NOT NULL,
                    story_bm TEXT NOT NULL,
                    post_caption TEXT NOT NULL,
                    story_hash TEXT NOT NULL,
                    reply_mode TEXT NOT NULL,
                    shopee_product_code TEXT DEFAULT 'TRAFFIC_ONLY',
                    shopee_url TEXT DEFAULT '-',
                    reply_text TEXT NOT NULL,
                    mastodon_status_id TEXT DEFAULT '',
                    mastodon_status_url TEXT DEFAULT '',
                    mastodon_reply_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS used_pexels_clips (
                    pexels_id TEXT PRIMARY KEY,
                    sha256 TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'USED',
                    used_epoch INTEGER NOT NULL
                )
                """
            )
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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m17_epoch ON mastodon_reels_history(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m17_hash ON mastodon_reels_history(story_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_m17_pex_ep ON used_pexels_clips(used_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.commit()
        finally:
            conn.close()
        if self.db_path.stat().st_size < SQLITE_MAX_SAFE_BYTES:
            _clean_wal(self.db_path)
            return

        existing = sorted(DATA_DIR.glob("ps2_mastodon_reels_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_mastodon_reels_history_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM mastodon_reels_history").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM mastodon_reels_history ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(mastodon_reels_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO mastodon_reels_history ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM mastodon_reels_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_mastodon_reels_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 12) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM mastodon_reels_history ORDER BY posted_epoch DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def pick_unique_random_duration(self, recent_posts: List[Dict[str, Any]]) -> int:
        """Memilih durasi integer rawak 30-60 saat yang tidak berulang dengan siaran terkini."""
        recent_durs = {
            int(round(float(p.get("video_duration_sec") or 0)))
            for p in recent_posts[:10]
            if int(round(float(p.get("video_duration_sec") or 0))) > 0
        }
        pool = [d for d in range(MIN_DURATION_SEC, MAX_DURATION_SEC + 1) if d not in recent_durs]
        if not pool:
            last_dur = int(round(float(recent_posts[0].get("video_duration_sec") or 0))) if recent_posts else 0
            pool = [d for d in range(MIN_DURATION_SEC, MAX_DURATION_SEC + 1) if d != last_dur]
        return random.choice(pool)

    def get_blocked_pexels_ids_180d(self, now_epoch: int) -> Set[str]:
        cutoff = now_epoch - (VIDEO_COOLDOWN_DAYS * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT pexels_id FROM used_pexels_clips WHERE used_epoch > ?", (cutoff,)).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def mark_pexels_clips_status(self, clip_items: List[Tuple[str, str, str]], now_epoch: int) -> None:
        if not clip_items:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            for pid, sha, status in clip_items:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO used_pexels_clips (pexels_id, sha256, status, used_epoch)
                    VALUES (?, ?, ?, ?)
                    """,
                    (str(pid), str(sha), str(status), now_epoch),
                )
                try:
                    ps2art_redis.mark_dedup_fingerprint(
                        f"m17_pex:{pid}",
                        post_uid=f"m17_{status.lower()}",
                        ttl_seconds=VIDEO_COOLDOWN_DAYS * 86400,
                    )
                except Exception:
                    pass
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def prepare_music_from_assets(self, target_duration_sec: int) -> Tuple[Path, Dict[str, Any]]:
        supported_exts = {".mp4", ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus", ".webm"}
        all_files: List[Path] = []
        if MUSIC_DIR.exists():
            all_files = sorted([f for f in MUSIC_DIR.rglob("*") if f.is_file() and f.suffix.lower() in supported_exts])
        if not all_files:
            raise FileNotFoundError(f"Tiada fail muzik ditemui dalam direktori: {MUSIC_DIR}")

        file_map: Dict[str, Path] = {f.name: f for f in all_files}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            for f in all_files:
                c_title = re.sub(r"\s+", " ", re.sub(r"[_-]+", " ", f.stem)).strip()[:48] or "Retro Chill"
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
                for r in conn.execute("SELECT * FROM music_library_catalog ORDER BY times_used ASC, last_used_epoch ASC").fetchall()
                if str(r["filename"]) in file_map
            ]
        finally:
            conn.close()
        _clean_wal(self.db_path)

        min_used = min(int(r["times_used"]) for r in rows)
        picked_row = random.choice([r for r in rows if int(r["times_used"]) <= min_used])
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
        extracted_wav = WORK_DIR / f"m17_music_{int(time.time())}.wav"
        cmd_ext = [
            ffmpeg_exe, "-y", "-loglevel", "error",
            "-stream_loop", "-1",
            "-i", str(chosen_file),
            "-t", str(target_duration_sec + 2),
            "-vn", "-ac", "2", "-ar", "44100",
            str(extracted_wav),
        ]
        proc = subprocess.run(cmd_ext, capture_output=True, text=True)
        if proc.returncode != 0 or not extracted_wav.exists():
            raise RuntimeError(f"Gagal mengekstrak audio daripada {chosen_file.name}: {proc.stderr[-180:]}")

        console.print(
            f"[cyan]🥁 [LIBROSA BEAT-SYNC] {bpm_val:.1f} BPM | {beat_count} Ketukan | Vibe:[/cyan] "
            f"[yellow]{vibe_str}[/yellow]"
        )
        return extracted_wav, {
            "filename": chosen_file.name,
            "title": clean_title,
            "bpm": bpm_val,
            "beat_count": beat_count,
            "beat_timestamps": beat_times,
            "vibe": vibe_str,
        }

    def build_first_reply_pkg(
        self,
        *,
        is_gaming_eligible: bool,
        topic_hint: str,
        topic_category: str,
        music_info: Dict[str, Any],
        cal_ctx: Dict[str, Any],
        recent_posts: List[Dict[str, Any]],
        prompts_bundle: Dict[str, Any],
        force_promo_mode: str = "auto",
    ) -> Dict[str, Any]:
        recent_promo_cnt = sum(1 for p in recent_posts[:6] if str(p.get("reply_mode") or "") == "SHOPEE_PROMO_30")
        if force_promo_mode == "shopee":
            use_shopee = True
        elif force_promo_mode == "organic":
            use_shopee = False
        else:
            use_shopee = bool(is_gaming_eligible and recent_promo_cnt < 2 and SHOPEE_DB_RO_PATH.exists())

        if use_shopee and SHOPEE_DB_RO_PATH.exists():
            ro_uri = f"file:{SHOPEE_DB_RO_PATH.resolve()}?mode=ro"
            s_conn = sqlite3.connect(ro_uri, uri=True)
            s_conn.row_factory = sqlite3.Row
            try:
                all_prods = [
                    dict(r)
                    for r in s_conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
                ]
            finally:
                s_conn.close()

            if all_prods:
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
                    str(p.get("shopee_product_code") or "")
                    for p in recent_posts[:5]
                    if p.get("shopee_product_code") and p.get("shopee_product_code") != "TRAFFIC_ONLY"
                ]
                fresh = [r for r in all_prods if r["product_code"] not in recent_codes] or all_prods
                compat_pool = [r for r in fresh if r["compatibility"] == target_compat] or fresh
                prod = random.choice(compat_pool)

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
                tpl = random.choice(cast(List[str], prompts_bundle["shopee_replies"]))
                return {
                    "reply_mode": "SHOPEE_PROMO_30",
                    "shopee_product_code": str(prod["product_code"]),
                    "shopee_url": url,
                    "reply_text": tpl.format(product_name=p_name, game_hint=g_hint, shopee_url=url),
                }

        org_tpl = random.choice(cast(List[str], prompts_bundle["organic_replies"]))
        raw_vibe = str(music_info.get("vibe") or "Alunan Santai").strip()
        clean_vibe = re.sub(r"\s*\(\d+\s*BPM\)\s*$", "", raw_vibe).strip().lower()
        topic_bm = topic_category.replace("_", " ").lower()
        rendered = org_tpl.format(
            vibe=clean_vibe,
            music_title=str(music_info.get("title") or "alunan retro"),
            bpm=str(int(round(float(music_info.get("bpm") or 96)))),
            period=str(cal_ctx.get("period") or "santai").lower(),
            topic=topic_bm,
        )
        return {
            "reply_mode": "ORGANIC_FOLLOWER_70",
            "shopee_product_code": "TRAFFIC_ONLY",
            "shopee_url": "-",
            "reply_text": rendered,
        }

    def save_record(self, rec: Dict[str, Any], clean_clips: List[Dict[str, Any]], music_info: Dict[str, Any]) -> None:
        pexels_ids = [str(c["id"]) for c in clean_clips]
        video_shas = [str(c["sha256"]) for c in clean_clips if c.get("sha256")]

        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO mastodon_reels_history (
                    post_uid, posted_at_iso, posted_epoch, run_env, mood_id,
                    character_id, topic_category, pexels_query, pexels_ids_json,
                    video_sha256_json, music_filename, music_title, music_bpm,
                    music_vibe, video_duration_sec, story_bm, post_caption,
                    story_hash, reply_mode, shopee_product_code, shopee_url,
                    reply_text, mastodon_status_id, mastodon_status_url, mastodon_reply_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["post_uid"],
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
                    int(rec["video_duration_sec"]),
                    rec["story_bm"],
                    rec["post_caption"],
                    rec["story_hash"],
                    rec["reply_mode"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["reply_text"],
                    rec["mastodon_status_id"],
                    rec["mastodon_status_url"],
                    rec["mastodon_reply_id"],
                ),
            )
            conn.execute(
                """
                UPDATE music_library_catalog
                SET times_used = times_used + 1, last_used_epoch = ?, last_used_iso = ?
                WHERE filename = ?
                """,
                (rec["posted_epoch"], rec["posted_at_iso"], music_info["filename"]),
            )
            conn.commit()
        finally:
            conn.close()

        self.mark_pexels_clips_status(
            [(str(c["id"]), str(c.get("sha256") or ""), "USED") for c in clean_clips],
            now_epoch=int(rec["posted_epoch"]),
        )
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            ps2art_redis.mark_dedup_fingerprint(
                f"m17_story:{rec['story_hash']}",
                post_uid=rec["post_uid"],
                ttl_seconds=STORY_EXACT_COOLDOWN_DAYS * 86400,
            )
        except Exception:
            pass


# ==============================================================================
# 3. PENARIK KLIP PEXELS 9:16 (3-6 VIDEO) & OCR 2 SNAPSHOT/VIDEO @ 384PX (M07)
# ==============================================================================
def _pick_best_portrait_video_url(video_files: List[Dict[str, Any]]) -> Optional[str]:
    portrait_candidates: List[Tuple[int, str]] = []
    for vf in video_files:
        if not isinstance(vf, dict):
            continue
        if str(vf.get("file_type") or "") != "video/mp4":
            continue
        w = int(vf.get("width") or 0)
        h = int(vf.get("height") or 0)
        link = str(vf.get("link") or "").strip()
        if not link.startswith("http") or h <= w or w < 480:
            continue
        score = 1000 - abs(1080 - w)
        portrait_candidates.append((score, link))
    if not portrait_candidates:
        return None
    portrait_candidates.sort(key=lambda x: x[0], reverse=True)
    return portrait_candidates[0][1]


def fetch_pexels_portrait_candidates(
    *,
    categories_map: Dict[str, List[str]],
    blocked_ids: Set[str],
    custom_query: str = "",
) -> Tuple[str, str, List[Dict[str, Any]]]:
    if not PEXELS_API_KEY:
        raise RuntimeError("PS2N_PEXELS_API_KEY tiada dalam persekitaran / .env.local.")

    cat_keys = list(categories_map.keys())
    chosen_cat = random.choice(cat_keys)
    chosen_query = custom_query.strip() if custom_query.strip() else random.choice(categories_map[chosen_cat])

    headers = {"Authorization": PEXELS_API_KEY, "Accept": "application/json"}
    candidates: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    queries_to_try = [chosen_query]
    if not custom_query.strip():
        extra_cat = random.choice([k for k in cat_keys if k != chosen_cat] or cat_keys)
        queries_to_try.append(random.choice(categories_map[extra_cat]))

    for q_str in queries_to_try:
        resp = requests.get(
            "https://api.pexels.com/videos/search",
            headers=headers,
            params={
                "query": q_str,
                "orientation": "portrait",
                "size": "medium",
                "per_page": 25,
                "page": random.randint(1, 2),
            },
            timeout=25,
        )
        if resp.status_code != 200:
            continue
        videos = cast(List[Dict[str, Any]], resp.json().get("videos") or [])
        random.shuffle(videos)
        for v in videos:
            vid = str(v.get("id") or "")
            if not vid or vid in blocked_ids or vid in seen_ids:
                continue
            try:
                dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m17_pex:{vid}")
                if dup_r:
                    continue
            except Exception:
                pass
            dur = float(v.get("duration") or 0.0)
            if dur < 4.0 or dur > 35.0:
                continue
            mp4_url = _pick_best_portrait_video_url(cast(List[Dict[str, Any]], v.get("video_files") or []))
            if not mp4_url:
                continue
            seen_ids.add(vid)
            candidates.append(
                {
                    "id": vid,
                    "duration": dur,
                    "url": mp4_url,
                    "query": q_str,
                }
            )
        if len(candidates) >= 14:
            break

    return chosen_cat, chosen_query, candidates


def _download_pexels_clip(cand: Dict[str, Any], work_dir: Path, seen_shas: Set[str]) -> Optional[Dict[str, Any]]:
    vid = str(cand["id"])
    out_mp4 = work_dir / f"pex_{vid}.mp4"
    try:
        r = requests.get(str(cand["url"]), timeout=45, stream=True)
        if r.status_code != 200:
            return None
        with open(out_mp4, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
        if not out_mp4.exists() or out_mp4.stat().st_size < 40 * 1024:
            out_mp4.unlink(missing_ok=True)
            return None
        sha = hashlib.sha256(out_mp4.read_bytes()).hexdigest()
        if sha in seen_shas:
            out_mp4.unlink(missing_ok=True)
            return None
        seen_shas.add(sha)
        item = dict(cand)
        item["local_path"] = out_mp4
        item["sha256"] = sha
        return item
    except Exception:
        out_mp4.unlink(missing_ok=True)
        return None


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


def _is_snapshot_face_or_crowd(v_res: Dict[str, Any]) -> bool:
    objs = " ".join(str(x) for x in (v_res.get("detected_objects") or [])).lower()
    desc = str(v_res.get("scene_summary_bm") or "").lower()
    blob = f"{objs} {desc}"
    if any(ok in blob for ok in ("from behind", "back view", "side view", "dari belakang", "hands only")):
        return False
    return any(bad in blob for bad in FILTERS_BUNDLE["face_hints"])


def extract_and_ocr_clips_2_snapshots_384px(
    *,
    raw_candidates: List[Dict[str, Any]],
    desired_clips: int,
    topic_category: str,
    pexels_query: str,
    store: MastodonReelsStore,
    now_epoch: int,
    dry_run: bool,
) -> Tuple[List[Dict[str, Any]], str, int]:
    """
    - Setiap video diekstrak tepat 2 snapshot @ 384px (pada 28% & 72% durasi klip).
    - 3-6 video menghasilkan 6-12 snapshot 384px.
    - OCR M07: 384px, 2500 token, no_thinking, 1 gambar per proses (`llm.reset()`).
    - Keseluruhan catatan OCR daripada semua snapshot digabung PENUH tanpa pemotongan.
    """
    ffmpeg_exe = _resolve_ffmpeg()
    seen_shas: Set[str] = set()
    clean_clips: List[Dict[str, Any]] = []
    rejected_items: List[Tuple[str, str, str]] = []
    clean_snapshot_notes: List[str] = []
    vlm_calls_total = 0

    # Konfigurasi M07: 384px, 2500 token, no_thinking, 1 gambar per panggilan
    setattr(m07_mod, "M07_MAX_TOKENS", OCR_MAX_TOKENS)
    setattr(m07_mod, "M07_IMAGE_MAX_DIM", OCR_MAX_DIM)

    try:
        for cand in raw_candidates:
            if len(clean_clips) >= desired_clips:
                break

            dl_clip = _download_pexels_clip(cand, WORK_DIR, seen_shas)
            if dl_clip is None:
                continue

            cid = str(dl_clip["id"])
            dur = float(dl_clip["duration"])
            mp4_p = cast(Path, dl_clip["local_path"])
            snap_paths: List[Path] = []
            cv_face_found = False

            for s_idx, ratio in enumerate((0.28, 0.72), 1):
                t_sec = round(min(max(0.25, dur * ratio), max(0.35, dur - 0.25)), 2)
                snap_jpg = WORK_DIR / f"m17_snap_{cid}_{s_idx:02d}.jpg"
                cmd = [ffmpeg_exe, "-y", "-loglevel", "error", "-ss", str(t_sec), "-i", str(mp4_p), "-frames:v", "1", "-q:v", "3", str(snap_jpg)]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if snap_jpg.exists() and snap_jpg.stat().st_size > 1500:
                    snap_paths.append(snap_jpg)
                    if _detect_front_face_opencv(snap_jpg):
                        cv_face_found = True

            if len(snap_paths) < SNAPSHOTS_PER_CLIP or cv_face_found:
                rejected_items.append((cid, str(dl_clip["sha256"]), "REJECTED_FACE_OR_BAD_FRAME"))
                mp4_p.unlink(missing_ok=True)
                continue

            clip_notes: List[str] = []
            clip_rejected = False
            for s_idx, sp in enumerate(snap_paths[:SNAPSHOTS_PER_CLIP], 1):
                vlm_calls_total += 1
                ok_v, v_res = mastodon_vision_ocr.analyze_single_image_stateless(
                    image_source=sp,
                    image_index=vlm_calls_total,
                    topic_hint=(
                        f"{topic_category} ({pexels_query}) | Extract visible objects, lighting, mood & text. "
                        "If any front human face or crowd is visible, include 'human_face' or 'crowd' in detected_objects."
                    ),
                    save_compressed_path=WORK_DIR / f"ocr384_{cid}_{s_idx:02d}.jpg",
                )
                if not ok_v:
                    clip_rejected = True
                    break
                if _is_snapshot_face_or_crowd(v_res):
                    clip_rejected = True
                    break

                objs = ", ".join(str(x) for x in (v_res.get("detected_objects") or []))
                v_txt = str(v_res.get("visible_text") or "None").strip()
                s_bm = str(v_res.get("scene_summary_bm") or "").strip()
                console.print(
                    f"  [dim]• OCR 1-Gambar #{vlm_calls_total} (Klip #{cid} Snap {s_idx}/2 @ {v_res.get('dimensions', '384px')}): {s_bm}[/dim]"
                )
                clip_notes.append(
                    f"Klip {len(clean_clips) + 1} (Snapshot {s_idx}/2): Objek=[{objs}] | TeksOCR=[{v_txt}] | Suasana=[{s_bm}]"
                )

            if clip_rejected or len(clip_notes) < SNAPSHOTS_PER_CLIP:
                rejected_items.append((cid, str(dl_clip["sha256"]), "REJECTED_FACE_VLM"))
                mp4_p.unlink(missing_ok=True)
                continue

            clean_clips.append(dl_clip)
            clean_snapshot_notes.extend(clip_notes)
    finally:
        try:
            mastodon_vision_ocr.unload()
        except Exception:
            pass

    if rejected_items and not dry_run:
        store.mark_pexels_clips_status(rejected_items, now_epoch=now_epoch)

    OCR_SESSIONS_JSON.write_text(
        json.dumps(
            {
                "updated_at_myt": datetime.now(tz=MYT).isoformat(),
                "clean_clips_count": len(clean_clips),
                "total_snapshots_ocr": len(clean_snapshot_notes),
                "vlm_single_calls": vlm_calls_total,
                "snapshots": clean_snapshot_notes,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Pulangkan KESELURUHAN catatan OCR tanpa pemotongan aksara
    full_ocr_brief = "\n".join(clean_snapshot_notes)
    return clean_clips, full_ocr_brief, vlm_calls_total


# ==============================================================================
# 4. PENYUNTING VIDEO MENEGAK 1080x1920 SELARAS KETUKAN (30-60 SAAT UNIK)
# ==============================================================================
def render_vertical_reels_ffmpeg(
    *,
    clean_clips: List[Dict[str, Any]],
    extracted_wav: Path,
    music_info: Dict[str, Any],
    output_mp4: Path,
    target_duration_sec: int,
) -> int:
    ffmpeg_exe = _resolve_ffmpeg()
    n = len(clean_clips)
    base_len = target_duration_sec / float(n)
    beat_ts = [float(b) for b in (music_info.get("beat_timestamps") or [])]

    # Selaraskan titik potongan pada ketukan muzik Librosa
    cut_durations: List[float] = []
    acc_t = 0.0
    for idx in range(n):
        if idx == n - 1:
            rem = max(3.0, round(float(target_duration_sec) - acc_t, 2))
            cut_durations.append(rem)
        else:
            ideal_end = acc_t + base_len
            nearest_beat = min(beat_ts, key=lambda b: abs(b - ideal_end)) if beat_ts else ideal_end
            seg_d = max(3.0, min(base_len + 2.5, round(nearest_beat - acc_t, 2)))
            cut_durations.append(seg_d)
            acc_t += seg_d

    seg_files: List[Path] = []
    for idx, (clip, seg_dur) in enumerate(zip(clean_clips, cut_durations), 1):
        seg_out = WORK_DIR / f"seg_norm_{idx:02d}.mp4"
        vf = (
            f"scale={REEL_WIDTH}:{REEL_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={REEL_WIDTH}:{REEL_HEIGHT},setsar=1,fps=30,format=yuv420p"
        )
        cmd = [
            ffmpeg_exe, "-y", "-loglevel", "error",
            "-stream_loop", "-1",
            "-i", str(clip["local_path"]),
            "-t", f"{seg_dur:.2f}",
            "-vf", vf,
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            str(seg_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not seg_out.exists():
            raise RuntimeError(f"Gagal menormalkan segmen video #{idx}: {res.stderr[-180:]}")
        seg_files.append(seg_out)

    concat_txt = WORK_DIR / "concat_list.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in seg_files) + "\n",
        encoding="utf-8",
    )

    fade_out_start = max(1.0, float(target_duration_sec) - 2.0)
    af = f"afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.2f}:d=2.0"
    cmd_final = [
        ffmpeg_exe, "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        "-i", str(extracted_wav),
        "-t", str(target_duration_sec),
        "-af", af,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", "-movflags", "+faststart",
        str(output_mp4),
    ]
    res_f = subprocess.run(cmd_final, capture_output=True, text=True)
    if res_f.returncode != 0 or not output_mp4.exists():
        raise RuntimeError(f"Gagal mencantum video Reels akhir: {res_f.stderr[-200:]}")

    return int(target_duration_sec)


# ==============================================================================
# 5. INFERENS MODEL 4B STATELESS (`n_ctx=8192`, `5000` TOKEN THINKING, `llm.reset()`)
# ==============================================================================
def get_dynamic_myt_context(chars_list: List[Dict[str, str]]) -> Dict[str, Any]:
    now = datetime.now(tz=MYT)
    days_bm = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
    months_bm = [
        "Januari", "Februari", "Mac", "April", "Mei", "Jun",
        "Julai", "Ogos", "September", "Oktober", "November", "Disember",
    ]
    wd = now.weekday()
    hour = now.hour
    char_obj = chars_list[wd % len(chars_list)]

    if 5 <= hour < 12:
        period = "Pagi"
        allowed_cues = "pagi ni, awal pagi ni, hari ni"
        forbidden_cues = "tengah hari ni, petang ni, petang tadi, malam ni, malam tadi, tengah malam"
        forbidden_re = r"\b(tengah hari ni|petang ni|petang tadi|malam ni|malam tadi|tengah malam)\b"
    elif 12 <= hour < 15:
        period = "Tengah Hari"
        allowed_cues = "tengah hari ni, waktu rehat ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, petang ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|petang ni|malam ni|tengah malam)\b"
    elif 15 <= hour < 19:
        period = "Petang"
        allowed_cues = "petang ni, lewat petang ni, hari ni"
        forbidden_cues = "pagi ni, pagi tadi, selamat pagi, tengah hari ni, malam ni, tengah malam"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|malam ni|tengah malam)\b"
    elif 19 <= hour <= 23:
        period = "Malam"
        allowed_cues = "malam ni, malam-malam macam ni, waktu malam ni"
        forbidden_cues = "pagi ni, pagi ini, pagi tadi, selamat pagi, tengah hari ni, petang ni, tengah malam ni"
        forbidden_re = r"\b(pagi ni|pagi ini|pagi tadi|selamat pagi|tengah hari ni|petang ni|tengah malam ni)\b"
    else:
        period = "Lewat Malam"
        allowed_cues = "lewat malam ni, tengah malam ni"
        forbidden_cues = "pagi yang cerah, selamat pagi, tengah hari ni, petang ni, petang tadi"
        forbidden_re = r"\b(pagi yang cerah|selamat pagi|tengah hari ni|petang ni|petang tadi)\b"

    special_note = "Hujung minggu santai di Malaysia" if wd in (5, 6) else "Suasana santai harian komuniti Malaysia"
    ts_display = f"{days_bm[wd]}, {now.day:02d} {months_bm[now.month - 1]} {now.year} | {now.strftime('%I:%M %p')} MYT ({period})"

    return {
        "now_iso": now.isoformat(),
        "now_epoch": int(now.timestamp()),
        "day_name": days_bm[wd],
        "period": period,
        "allowed_cues": allowed_cues,
        "forbidden_cues": forbidden_cues,
        "forbidden_regex": forbidden_re,
        "special_note": special_note,
        "timestamp_display": ts_display,
        "character": char_obj,
    }


def load_qwen_text_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(
            f"[cyan]🧠 Memuatkan model GGUF tempatan ({model_path.name} | n_ctx={M17_N_CTX} | thinking={M17_THINKING_MAX_TOKENS} tok)...[/cyan]"
        )
        return Llama(
            model_path=str(model_path),
            n_ctx=M17_N_CTX,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=M17_N_CTX,
        n_threads=4,
        verbose=False,
    )


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _clean_bm_reels_story(raw_text: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE).strip()
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = re.sub(r"^(?:kapsyen|cerita|hasil|output|post|status|min|saya|admin)\s*[:\-]\s*", "", txt, flags=re.IGNORECASE).strip()
    txt = txt.strip('"').strip("'")

    for pat, rep in FILTERS_BUNDLE["phrases"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
    for pat, rep in FILTERS_BUNDLE["words"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)

    txt = re.sub(r"\b(?:admin|aku)\b", self_ref, txt, flags=re.IGNORECASE)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"[^\x20-\x7E\n]", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def generate_m17_reels_story_stateless(
    *,
    llm: Any,
    full_ocr_brief: str,
    topic_category: str,
    pexels_query: str,
    music_info: Dict[str, Any],
    cal_ctx: Dict[str, Any],
    prompts_bundle: Dict[str, Any],
    recent_posts: List[Dict[str, Any]],
) -> Dict[str, Any]:
    self_ref = random.choice(["saya", "min"])
    char_obj = cal_ctx["character"]
    hooks_pool = list(cast(List[Dict[str, str]], prompts_bundle["hooks"]))
    random.shuffle(hooks_pool)

    forbidden_openings: List[str] = []
    for p in recent_posts[:12]:
        w = re.findall(r"\b[a-zA-Z0-9]{2,}\b", str(p.get("story_bm") or "").strip())
        if len(w) >= 3:
            ph = " ".join(w[:3])
            if ph.lower() not in {x.lower() for x in forbidden_openings}:
                forbidden_openings.append(ph)
    forbid_open_str = ", ".join(f"'{x}'" for x in forbidden_openings) if forbidden_openings else "'Malam ni', 'Geng, malam'"

    last_mood = str(recent_posts[0].get("mood_id") or "") if recent_posts else ""
    avail_moods = [m for m in M17_4_MOOD_PRESETS if m["mood_id"] != last_mood] or M17_4_MOOD_PRESETS
    base_idx = M17_4_MOOD_PRESETS.index(random.choice(avail_moods))

    hashtags = (
        "#PS2RetroNostalgia #PS2Malaysia #ReelsMalaysia #RetroGaming #Nostalgia2000an"
        if topic_category in GAMING_CATEGORY_KEYS
        else "#PS2RetroNostalgia #ReelsMalaysia #SantaiMalaysia #RetroVibes #Nostalgia"
    )
    max_story_chars = 490 - len(f"\n\n{hashtags}")
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    recent_hashes = {str(p.get("story_hash") or "") for p in recent_posts}

    for attempt in range(1, 5):
        mood = M17_4_MOOD_PRESETS[(base_idx + attempt - 1) % len(M17_4_MOOD_PRESETS)]
        hook = hooks_pool[(attempt - 1) % len(hooks_pool)]

        sys_prompt = str(prompts_bundle["reels_system"]).format(
            self_ref=self_ref,
            mood_label=mood["label"],
            mood_instruction=mood["instruction"],
            day_name=cal_ctx["day_name"],
            char_label=char_obj["label"],
            char_guide=char_obj["guide"],
            hook_id=hook["hook_id"],
            hook_directive=hook["directive"],
            forbidden_openings=forbid_open_str,
            timestamp_display=cal_ctx["timestamp_display"],
            special_note=cal_ctx["special_note"],
            allowed_cues=cal_ctx["allowed_cues"],
            forbidden_cues=cal_ctx["forbidden_cues"],
        )

        # Suapan OCR PENUH tanpa sebarang pemotongan aksara
        usr_prompt = (
            f"KATEGORI VISUAL ({topic_category}): {pexels_query}\n"
            f"MUZIK LATAR & VIBE LIBROSA: '{music_info['title']}' — {music_info['vibe']}\n\n"
            f"KESELURUHAN CATATAN BABAK VISUAL OCR (384PX — PENUH TANPA POTONGAN):\n"
            f"{full_ocr_brief}\n\n"
            f"Fikirkan secara teratur dalam <think>...</think> supaya cerita natural, matang, selari dengan semua babak visual dan muzik, "
            f"kemudian tulis 1 perenggan cerita Bahasa Melayu Malaysia (310 hingga {max_story_chars} aksara, 0 emoji):"
        )

        # 1 Tugasan = 1 Panggilan Stateless (llm.reset() setiap kali)
        llm.reset()
        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": usr_prompt},
            ],
            "temperature": float(mood["temperature"]),
            "top_p": float(mood["top_p"]),
            "top_k": int(mood["top_k"]),
            "repeat_penalty": float(mood["repeat_penalty"]),
            "max_tokens": M17_THINKING_MAX_TOKENS,
        }
        try:
            raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": True})
        except TypeError:
            raw_resp = _chat_fn(**call_kwargs)

        resp = cast(Dict[str, Any], raw_resp)
        choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
        msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
        raw_out = str(msg.get("content") or "")

        cleaned = _clean_bm_reels_story(raw_out, self_ref=self_ref)
        if not cleaned or FILTERS_BUNDLE["re_sensitive"].search(cleaned):
            continue
        if re.search(cal_ctx["forbidden_regex"], cleaned.lower()):
            continue

        sliced = cleaned[:max_story_chars]
        stops = [m.end() for m in re.finditer(r"[.!?]", sliced)]
        fitted = ""
        for pos in reversed(stops):
            sub_s = sliced[:pos].strip()
            if len(sub_s) >= 240:
                fitted = sub_s
                break
        if not fitted and 240 <= len(cleaned) <= max_story_chars and cleaned[-1] in ".!?":
            fitted = cleaned
        if not fitted:
            continue

        s_hash = hashlib.sha256(fitted.lower().encode("utf-8")).hexdigest()
        if s_hash in recent_hashes:
            continue
        try:
            dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m17_story:{s_hash}")
            if dup_r:
                continue
        except Exception:
            pass

        return {
            "persona_ref": self_ref,
            "mood_id": mood["mood_id"],
            "mood_label": mood["label"],
            "temperature": mood["temperature"],
            "story_bm": fitted,
            "post_caption": f"{fitted}\n\n{hashtags}",
            "story_hash": s_hash,
            "attempt": attempt,
        }

    # Sandaran pantas jika semua cubaan ditolak
    fb_story = (
        f"Gabungan paparan {pexels_query} dengan alunan muzik '{music_info['title']}' ({music_info['vibe']}) "
        f"memang ngam untuk menemani suasana santai {cal_ctx['period'].lower()} {self_ref} dan korang semua. "
        "Sekali-sekala bagi ruang kat diri sendiri berehat sekejap daripada rutin harian memang buat fikiran kembali lapang."
    )[:max_story_chars].strip()
    s_hash = hashlib.sha256(fb_story.lower().encode("utf-8")).hexdigest()
    return {
        "persona_ref": self_ref,
        "mood_id": "M1_PEMERHATIAN_SAHAJA",
        "mood_label": "Mood 1 :: Sandaran Pantas",
        "temperature": 0.30,
        "story_bm": fb_story,
        "post_caption": f"{fb_story}\n\n{hashtags}",
        "story_hash": s_hash,
        "attempt": 5,
    }


# ==============================================================================
# 6. PENERBIT VIDEO REELS KE MASTODON API (`/api/v2/media` + `/api/v1/statuses`)
# ==============================================================================
def normalize_mastodon_base_url(raw_url: str) -> str:
    s = (raw_url or "").strip()
    if not s:
        return "https://mastodon.social"
    if not s.startswith(("http://", "https://")):
        s = f"https://{s}"
    parsed = urlparse(s)
    scheme = parsed.scheme or "https"
    host = parsed.netloc or parsed.path.split("/")[0]
    return f"{scheme}://{host}".rstrip("/")


class MastodonReelsPublisher:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.my_acct: str = ""

    def verify_account(self) -> None:
        resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        resp.raise_for_status()
        acc = cast(Dict[str, Any], resp.json())
        host = urlparse(self.base_url).netloc
        self.my_acct = f"@{acc.get('username', '')}@{host}"

    def upload_video_and_wait(self, video_path: Path, description: str) -> str:
        with open(video_path, "rb") as vf:
            resp = requests.post(
                f"{self.base_url}/api/v2/media",
                headers=self.headers,
                files={"file": (video_path.name, vf, "video/mp4")},
                data={"description": description[:400]},
                timeout=120,
            )
        if resp.status_code not in (200, 202):
            raise RuntimeError(f"Gagal muat naik video Mastodon ({resp.status_code}): {resp.text[:200]}")

        data = cast(Dict[str, Any], resp.json())
        media_id = str(data.get("id") or "")
        if not media_id:
            raise RuntimeError("API Mastodon tidak memulangkan media_id.")

        if resp.status_code == 202:
            console.print(f"[cyan]⏳ Menunggu pemprosesan pelayan Mastodon (media_id={media_id})...[/cyan]")
            for _ in range(30):
                time.sleep(2.0)
                chk = requests.get(f"{self.base_url}/api/v1/media/{media_id}", headers=self.headers, timeout=20)
                if chk.status_code == 200:
                    break
        return media_id

    def publish_reels_and_reply(
        self,
        *,
        video_path: Path,
        post_caption: str,
        alt_description: str,
        reply_text: str,
    ) -> Dict[str, str]:
        media_id = self.upload_video_and_wait(video_path, alt_description)
        json_headers = {**self.headers, "Content-Type": "application/json"}

        res_main = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers=json_headers,
            json={
                "status": post_caption[:500],
                "media_ids": [media_id],
                "language": "ms",
                "visibility": "public",
            },
            timeout=30,
        )
        res_main.raise_for_status()
        main_data = cast(Dict[str, Any], res_main.json())
        status_id = str(main_data.get("id") or "")
        status_url = str(main_data.get("url") or "")

        reply_id = ""
        if status_id and reply_text.strip():
            time.sleep(2.0)
            res_rep = requests.post(
                f"{self.base_url}/api/v1/statuses",
                headers=json_headers,
                json={
                    "status": reply_text.strip()[:500],
                    "in_reply_to_id": status_id,
                    "language": "ms",
                    "visibility": "public",
                },
                timeout=30,
            )
            if res_rep.status_code == 200:
                reply_id = str(cast(Dict[str, Any], res_rep.json()).get("id") or "")

        return {
            "status_id": status_id,
            "status_url": status_url,
            "reply_id": reply_id,
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`M17`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="M17: Enjin Video Reels Persona Mastodon (3-6 Video, 30-60s Unik, 384px OCR)")
    parser.add_argument("--dry-run", action="store_true", help="Uji janaan video & kapsyen tanpa post ke Mastodon.")
    parser.add_argument("--force", action="store_true", help="Keserasian bendera workflow harian.")
    parser.add_argument("--query", type=str, default="", help="Kata kunci Pexels khusus (pilihan).")
    parser.add_argument("--clips", type=int, default=0, choices=[0, 3, 4, 5, 6], help="Bilangan klip Pexels (0=rawak 3-6).")
    parser.add_argument("--promo-mode", type=str, default="auto", choices=["auto", "organic", "shopee"], help="Mod balasan pertama.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m17_mastodon_reels_lock", ttl_seconds=900)
        if not lock_token:
            console.print("[yellow]⚠️ Proses M17 lain sedang aktif. Larian dihentikan.[/yellow]")
            return 0

    try:
        categories_map = load_m17_categories_txt()
        prompts_bundle = load_m17_prompts_txt()
        cal_ctx = get_dynamic_myt_context(cast(List[Dict[str, str]], prompts_bundle["chars"]))

        store = MastodonReelsStore(M17_REELS_DB_PATH)
        recent_posts = store.get_recent_posts(limit=12)

        publisher = MastodonReelsPublisher(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        publisher.verify_account()

        # Durasi rawak & unik antara 30-60 saat + bilangan klip 3-6 video
        target_dur = store.pick_unique_random_duration(recent_posts)
        desired_clips = args.clips if args.clips in (3, 4, 5, 6) else random.randint(MIN_CLIPS_COUNT, MAX_CLIPS_COUNT)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MASTODON VERTICAL REELS PERSONA (M17)[/bold cyan]\n"
                f"[dim]Persekitaran: {run_env} | Akaun: {publisher.my_acct} | {cal_ctx['timestamp_display']}\n"
                f"Sasaran: {desired_clips} Klip ({desired_clips * 2} Snapshot @ 384px) | Durasi Unik: {target_dur}s[/dim]",
                border_style="cyan",
            )
        )

        # 1. Pilih & Analisis Muzik dari assets/music/ dengan Librosa
        extracted_wav, music_info = store.prepare_music_from_assets(target_duration_sec=target_dur)

        # 2. Tarik Calon Klip Pexels 9:16
        blocked_ids = store.get_blocked_pexels_ids_180d(cal_ctx["now_epoch"])
        with console.status("[bold cyan]Menarik calon video menegak 9:16 dari Pexels...[/bold cyan]"):
            topic_category, pexels_query, pex_cands = fetch_pexels_portrait_candidates(
                categories_map=categories_map,
                blocked_ids=blocked_ids,
                custom_query=args.query,
            )

        if len(pex_cands) < MIN_CLIPS_COUNT:
            raise RuntimeError(f"Calon video Pexels tidak mencukupi ({len(pex_cands)} ditemui).")

        # 3. Ekstrak 2 Snapshot/Video @ 384px & Proses OCR M07 (1 Gambar = 1 Panggilan `llm.reset()`, 2500 Token, no_thinking)
        console.print(
            f"[bold cyan]Mengekstrak 2 snapshot/video @ {OCR_MAX_DIM}px "
            f"(1 Gambar = 1 Panggilan M07 OCR Stateless, {OCR_MAX_TOKENS} token, no_thinking)...[/bold cyan]"
        )
        clean_clips, full_ocr_brief, vlm_calls = extract_and_ocr_clips_2_snapshots_384px(
            raw_candidates=pex_cands,
            desired_clips=desired_clips,
            topic_category=topic_category,
            pexels_query=pexels_query,
            store=store,
            now_epoch=cal_ctx["now_epoch"],
            dry_run=bool(args.dry_run),
        )
        if len(clean_clips) < MIN_CLIPS_COUNT:
            raise RuntimeError(f"Klip bersih bebas wajah tidak mencukupi ({len(clean_clips)}/{MIN_CLIPS_COUNT}).")

        # 4. Sunting & Cantum Video Menegak 1080x1920 (Durasi Unik 30-60s) + Muzik Latar
        out_mp4 = WORK_DIR / f"m17_mastodon_reels_{cal_ctx['now_epoch']}.mp4"
        with console.status(f"[bold cyan]Menyunting video menegak 1080x1920 ({target_dur}s) + muzik latar...[/bold cyan]"):
            final_dur = render_vertical_reels_ffmpeg(
                clean_clips=clean_clips,
                extracted_wav=extracted_wav,
                music_info=music_info,
                output_mp4=out_mp4,
                target_duration_sec=target_dur,
            )

        # 5. Jana Kapsyen Stateless (`n_ctx=8192`, `5000` Token Thinking, `llm.reset()`) + Suapan OCR Penuh
        llm_text = load_qwen_text_llm()
        try:
            gen_pkg = generate_m17_reels_story_stateless(
                llm=llm_text,
                full_ocr_brief=full_ocr_brief,
                topic_category=topic_category,
                pexels_query=pexels_query,
                music_info=music_info,
                cal_ctx=cal_ctx,
                prompts_bundle=prompts_bundle,
                recent_posts=recent_posts,
            )
        finally:
            try:
                if hasattr(llm_text, "close"):
                    llm_text.close()
            except Exception:
                pass
            del llm_text
            gc.collect()

        # 6. Bina Balasan Pertama (70% Interaksi Komuniti / 30% Shopee Read-Only)
        is_gaming = (topic_category in GAMING_CATEGORY_KEYS) or bool(
            re.search(r"\b(?:ps2|playstation|console|controller|retro|arcade|game)\b", full_ocr_brief, re.IGNORECASE)
        )
        reply_pkg = store.build_first_reply_pkg(
            is_gaming_eligible=is_gaming,
            topic_hint=f"{topic_category} {pexels_query} {full_ocr_brief}",
            topic_category=topic_category,
            music_info=music_info,
            cal_ctx=cal_ctx,
            recent_posts=recent_posts,
            prompts_bundle=prompts_bundle,
            force_promo_mode=args.promo_mode,
        )

        tbl = Table(title="Ringkasan Produksi Mastodon Reels (M17)", box=box.ROUNDED, header_style="bold yellow")
        tbl.add_column("Komponen", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Kategori & Pexels", f"{topic_category} ('{pexels_query}') | {len(clean_clips)} klip bersih")
        tbl.add_row("OCR 2-Snap @ 384px", f"{vlm_calls} panggilan tunggal M07 (OCR penuh {len(full_ocr_brief)} aksara)")
        tbl.add_row("Muzik & Vibe Librosa", f"{music_info['title']} | {music_info['vibe']}")
        tbl.add_row("Video Reels 9:16", f"1080x1920 | {final_dur}s (Unik) | {round(out_mp4.stat().st_size / (1024*1024), 2)} MB")
        tbl.add_row("Mood LLM (5000 Tok)", f"{gen_pkg['mood_label']} (temp={gen_pkg['temperature']})")
        tbl.add_row("Strategi Balasan #1", f"{reply_pkg['reply_mode']} ({reply_pkg['shopee_product_code']})")
        console.print(tbl)

        console.print(
            Panel(
                f"[bold yellow]STATUS VIDEO MASTODON ({len(gen_pkg['post_caption'])}/500 aksara):[/bold yellow]\n"
                f"[white]{gen_pkg['post_caption']}[/white]\n\n"
                f"[bold green]BALASAN PERTAMA ({reply_pkg['reply_mode']}):[/bold green]\n"
                f"[cyan]{reply_pkg['reply_text']}[/cyan]",
                title="Pratonton Siaran Mastodon Reels M17",
                border_style="green",
            )
        )

        # 7. Terbit ke Mastodon & Simpan Rekod
        pub_res = {"status_id": "DRY_RUN", "status_url": "DRY_RUN", "reply_id": "DRY_RUN"}
        if not args.dry_run:
            pub_res = publisher.publish_reels_and_reply(
                video_path=out_mp4,
                post_caption=gen_pkg["post_caption"],
                alt_description=f"Reels Nostalgia: {gen_pkg['story_bm'][:180]} (Muzik: {music_info['title']})",
                reply_text=reply_pkg["reply_text"],
            )
            console.print(
                f"[bold green]🚀 BERJAYA TERBIT REELS KE MASTODON![/bold green] "
                f"URL: [bold white]{pub_res['status_url']}[/bold white]"
            )

        post_uid = f"m17_{cal_ctx['now_epoch']}_{gen_pkg['story_hash'][:10]}"
        final_record = {
            "status": "PUBLISHED" if not args.dry_run else "DRY_RUN",
            "post_uid": post_uid,
            "posted_at_iso": cal_ctx["now_iso"],
            "posted_epoch": cal_ctx["now_epoch"],
            "run_env": run_env,
            "mood_id": gen_pkg["mood_id"],
            "character_id": cal_ctx["character"]["label"],
            "topic_category": topic_category,
            "pexels_query": pexels_query,
            "clips_count": len(clean_clips),
            "vlm_single_calls": vlm_calls,
            "music_filename": music_info["filename"],
            "music_title": music_info["title"],
            "music_bpm": music_info["bpm"],
            "music_vibe": music_info["vibe"],
            "video_duration_sec": final_dur,
            "story_bm": gen_pkg["story_bm"],
            "post_caption": gen_pkg["post_caption"],
            "story_hash": gen_pkg["story_hash"],
            "reply_mode": reply_pkg["reply_mode"],
            "shopee_product_code": reply_pkg["shopee_product_code"],
            "shopee_url": reply_pkg["shopee_url"],
            "reply_text": reply_pkg["reply_text"],
            "mastodon_status_id": pub_res["status_id"],
            "mastodon_status_url": pub_res["status_url"],
            "mastodon_reply_id": pub_res["reply_id"],
        }

        if not args.dry_run:
            store.save_record(rec=final_record, clean_clips=clean_clips, music_info=music_info)
            console.print("[bold green]✅ Rekod disimpan ke DB eksklusif M17 (ps2_mastodon_reels_history.db).[/bold green]")

        LAST_OUTPUT_JSON.write_text(json.dumps(final_record, indent=2, ensure_ascii=False), encoding="utf-8")
        return 0
    finally:
        if not args.dry_run:
            shutil.rmtree(WORK_DIR, ignore_errors=True)
        if lock_token:
            ps2art_redis.release_lock("m17_mastodon_reels_lock", lock_token)


if __name__ == "__main__":
    sys.exit(main())
