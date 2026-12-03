#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENEMUAN KOMUNITI & PEMINAT MALAYSIA (B22)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B22_bsky_malaysia_community_discovery.py
#
# JADUAL & KEUPAYAAN:
# 1. Berjalan automatik 3x seminggu (Isnin, Rabu, Jumaat jam 4:10 pagi MYT) atau
#    secara manual bila-bila masa di terminal WSL.
# 2. Enjin Kata Kunci AI Dinamik (70% AI : 30% Templat Kurasi):
#    - 1x pemuatan model GGUF Qwen3.5-4B + 8 panggilan mikro pantas stateless
#      (`llm.reset()`, 3-4 kata kunci per panggilan) berpandukan 48 Sudut Tema
#      Pelbagai Kategori Malaysia tanpa contoh literal berulang.
#    - Rujukan sementara disimpan di `temp/b22_ai_keywords_session.json`.
#    - Penapis Anti-Ulangan 3 Lapisan: SQLite + Upstash Redis (`X04`) + Upstash Vector (`X05`).
# 3. Peluasan Kolam 400 Calon & Sasaran 25/25 Follow:
#    - Sapuan kata tugas teras Bahasa Melayu (`lang="ms"`), lombong pengulas pos
#      viral Malaysia (`getPostThread`), serta rangkaian pengikut/kenalan akaun MY.
#    - Fasa 1: Like 25 pos segar (<= 45 hari, utamakan penulis belum di-follow) +
#      Follow sehingga 15 akaun aktif MY (akaun Indonesia kekal Like sahaja).
#    - Fasa 2 + 3x Auto Follow Top-Up (Like & Follow): Lengkapkan baki follower
#      sehingga cukup 25/25 dengan perlindungan sifar unfollow/re-follow.
# ==============================================================================

import argparse
import hashlib
import importlib.util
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

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"

for _sys_p in (CURRENT_DIR, PROJECT_ROOT, LIVE_ENGINE_01_DIR):
    if _sys_p.exists() and str(_sys_p) not in sys.path:
        sys.path.insert(0, str(_sys_p))


def _load_engine01_module(mod_name: str) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    mod_path = LIVE_ENGINE_01_DIR / f"{mod_name}.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(mod_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Tidak dapat memuatkan modul: {mod_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


cfg: Any = _load_engine01_module("X01_config")
PS2RedisShardedManager: Any = None
PS2VectorShardedManager: Any = None

try:
    _x04_mod: Any = _load_engine01_module("X04_redis_sharded")
    PS2RedisShardedManager = getattr(_x04_mod, "PS2RedisShardedManager", None)
except Exception as _exc_x04:
    console.print(f"[yellow]⚠️ Amaran import X04_redis_sharded: {_exc_x04}[/yellow]")

try:
    _x05_mod: Any = _load_engine01_module("X05_vector_sharded")
    PS2VectorShardedManager = getattr(_x05_mod, "PS2VectorShardedManager", None)
    compute_local_cosine_similarity = getattr(_x05_mod, "compute_local_cosine_similarity")
except Exception as _exc_x05:
    console.print(f"[yellow]⚠️ Amaran import X05_vector_sharded: {_exc_x05}[/yellow]")

    def compute_local_cosine_similarity(text_a: str, text_b: str, dimension: int = 512) -> float:
        return 0.0

# Fail Pangkalan Data Eksklusif B22 & Fail Rujukan Sementara
DISCOVERY_DB_PATH = DATA_DIR / "ps2_bsky_malaysia_discovery.db"
LEDGER_DB_PATH = DATA_DIR / "ps2n_ledger_001.db"
LAST_REPORT_JSON = TEMP_DIR / "b22_last_discovery_report.json"
AI_SESSION_JSON = TEMP_DIR / "b22_ai_keywords_session.json"

MYT = timezone(timedelta(hours=8))

BSKY_PDS_DEFAULT = cfg.get_env("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_HANDLE = cfg.get_env("PS2N_BLUESKY_HANDLE")
BSKY_APP_PASSWORD = cfg.get_env("PS2N_BLUESKY_APP_PASSWORD")

MAX_INACTIVE_DAYS = 60          # Tolak akaun yang tidak aktif melebihi 60 hari
MAX_LIKE_POST_AGE_DAYS = 45     # Pos untuk Like wajib segar (<= 45 hari) supaya penulis aktif
MIN_POSTS_REQUIRED = 3          # Tolak akaun kosong / kurang 3 pos

# Nisbah baharu: 70% AI (panggilan mikro pantas 3-4 kata kunci) : 30% Templat Kurasi
AI_KEYWORD_RATIO = 0.70
ROUND1_KEYWORD_BUDGET = 40      # 28 AI (8 panggilan x 3-4) + 12 Templat
ROUND2_KEYWORD_BUDGET = 20      # 14 AI (4 panggilan x 3-4) + 6 Templat
MAX_QUALIFIED_CANDIDATES = 400  # Kolam calon layak maksimum sehingga 400
MIN_QUALIFIED_POOL_TARGET = 120 # Sasaran minimum kolam calon layak (>100/400)
LIKE_TO_FOLLOW_SHARE = 0.60     # 60% sasaran follow (cth: 15/25) dijana daripada pos yang di-like
MAX_TOPUP_ROUNDS = 3            # 3x pusingan Auto Follow Top-Up (Like & Follow)

# Kata tugas teras Bahasa Melayu untuk sapuan suapan segar `lang="ms"`
MALAY_CORE_SWEEP_TERMS: Tuple[str, ...] = (
    "aku", "tak", "nak", "dah", "korang", "weh", "macam", "kena",
    "buat", "balik", "kerja", "makan", "hari", "orang", "memang", "sangat",
    "rumah", "duit", "beli", "layan", "sembang", "hujan", "pagi", "malam",
)

# Singleton Model GGUF (Dimuatkan sekali sahaja per larian)
_B22_LLM_INSTANCE: Any = None
_B22_LLM_FAILED: bool = False


def _get_or_load_b22_llm() -> Any:
    """Memuatkan model Qwen3.5-4B GGUF sekali sahaja untuk semua panggilan stateless."""
    global _B22_LLM_INSTANCE, _B22_LLM_FAILED
    if _B22_LLM_INSTANCE is not None:
        return _B22_LLM_INSTANCE
    if _B22_LLM_FAILED:
        return None

    try:
        from llama_cpp import Llama
    except Exception as exc:
        _B22_LLM_FAILED = True
        console.print(f"[yellow]⚠️ Pustaka llama_cpp tidak tersedia ({exc}), guna mod kurasi DB.[/yellow]")
        return None

    gguf_info = cfg.resolve_gguf_paths()
    local_path = Path(gguf_info["model_path"])
    hf_repo = str(gguf_info["hf_repo_id"])
    hf_file = str(gguf_info["hf_model_filename"])

    try:
        if local_path.exists():
            console.print(f"[cyan]🧠 Memuatkan model AI sekali sahaja ({local_path.name})...[/cyan]")
            _B22_LLM_INSTANCE = Llama(
                model_path=str(local_path),
                n_ctx=2048,
                n_threads=4,
                n_batch=256,
                n_gpu_layers=0,
                verbose=False,
            )
        else:
            console.print(f"[cyan]🧠 Memuatkan model AI dari HF Cache ({hf_file})...[/cyan]")
            _B22_LLM_INSTANCE = Llama.from_pretrained(
                repo_id=hf_repo,
                filename=hf_file,
                n_ctx=2048,
                n_threads=4,
                n_batch=256,
                verbose=False,
            )
        return _B22_LLM_INSTANCE
    except Exception as exc:
        _B22_LLM_FAILED = True
        console.print(f"[yellow]⚠️ Gagal memuatkan model GGUF ({exc}), beralih ke kata kunci kurasi.[/yellow]")
        return None


# ==============================================================================
# 1. BANK KATA KUNCI KURASI (30%) & 48 SUDUT TEMA PELBAGAI KATEGORI MALAYSIA (70% AI)
# ==============================================================================
MALAYSIA_CURATED_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "AFFILIATE_SHOPEE_PARCEL_MY": {
        "label": "Affiliate Shopee, Lazada & TikTok Shop MY",
        "keywords": [
            "shopee", "shope.ee", "lazada", "tiktok shop", "beg kuning",
            "racun shopee", "link bio", "voucher", "parcel", "pos laju",
            "j&t", "spx", "cod", "affiliate", "checkout",
            "shopee malaysia", "affiliate shopee", "lazada malaysia", "tiktok shop malaysia",
            "beli kat shopee", "parcel sampai", "abang j&t", "barang murah",
            "berbaloi beli", "review barang", "sale shopee", "free shipping malaysia",
            "barang dah sampai", "kurier hantar", "kedai shopee", "harga rahmah",
        ],
    },
    "PENIAGA_KECIL_BISNES_MY": {
        "label": "Peniaga Kecil, Preloved, Bundle & Dropship MY",
        "keywords": [
            "preloved", "bundle", "dropship", "stokis", "ready stock",
            "niaga", "bisnes", "order", "pm tepi", "dm tepi",
            "bazar", "kuih raya", "kek batik", "sambal", "telekung",
            "peniaga kecil", "bisnes kecil", "jualan murah", "preloved malaysia",
            "bundle malaysia", "open order", "trusted seller", "support bisnes",
            "rezeki berniaga", "pos seluruh malaysia", "cod area", "agent sah",
            "barang rare", "kasut bundle", "baju preloved", "makanan viral",
        ],
    },
    "BERITA_SEMASA_MY": {
        "label": "Berita, Media & Isu Semasa Malaysia",
        "keywords": [
            "malaysiakini", "astro awani", "bernama", "sinar harian",
            "amanz", "soyacincau", "paultan", "kwsp", "lhdn", "jpj",
            "kkm", "sprm", "unifi", "rtm", "utusan",
            "berita harian", "harian metro", "buletin tv3", "berita malaysia",
            "isu semasa", "bank negara", "tabung haji", "terkini malaysia",
        ],
    },
    "POLITIK_DASAR_MY": {
        "label": "Politik, Parlimen & Dasar Negara Malaysia",
        "keywords": [
            "pmx", "anwar", "rafizi", "khairy", "syed saddiq",
            "anthony loke", "hannah yeoh", "fahmi fadzil", "parlimen", "madani",
            "ringgit", "subsidi", "belanjawan", "ekonomi", "kabinet",
            "anwar ibrahim", "parlimen malaysia", "dewan rakyat", "kerajaan madani",
            "pilihan raya", "belanjawan malaysia", "ekonomi malaysia", "ringgit malaysia",
            "subsidi bersasar", "gaji minimum", "ahli parlimen", "kabinet malaysia",
        ],
    },
    "SUKAN_MALAYSIA_MY": {
        "label": "Sukan, Bola Sepak & Badminton Malaysia",
        "keywords": [
            "jdt", "harimau malaya", "selangor fc", "terengganu fc", "sabah fc",
            "badminton", "lee zii jia", "aaron chia", "sepang", "motogp",
            "liga super", "piala malaysia", "bukit jalil", "arif aiman", "faisal halim",
            "liga super malaysia", "fam malaysia", "soh wooi yik", "pearly tan",
            "badminton malaysia", "stadium bukit jalil", "stadium sultan ibrahim", "litar sepang",
            "azizulhasni awang", "skuad kebangsaan", "sukan malaysia", "gol cantik",
        ],
    },
    "CERITA_KISAH_VIRAL_MY": {
        "label": "Cerita Rakyat, Luahan & Kisah Viral Malaysia",
        "keywords": [
            "cerita", "kisah", "luahan", "seram", "lawak",
            "viral", "netizen", "warganet", "uitm", "ukm",
            "upm", "utm", "kahwin", "kenduri", "gaji",
            "cerita malaysia", "kisah benar", "pengalaman kerja", "luahan hati",
            "cerita seram", "lawak malaysia", "viral malaysia", "warganet malaysia",
            "tip kewangan", "simpanan emas", "rumah pertama", "beli rumah",
        ],
    },
    "BAHASA_PASAR_HARIAN_MY": {
        "label": "Bahasa Pasar & Ekspresi Harian Malaysia",
        "keywords": [
            "korang", "geng", "sidai", "jem", "lepak",
            "padu", "syok", "ngantuk", "penat", "hujan",
            "rezeki", "alhamdulillah", "sembang", "kopi", "sarapan",
            "gaji masuk", "tengah bulan", "hujung bulan", "kena sidai",
            "balik kerja", "lepas kerja", "jalan jem", "hujan lebat",
            "panas terik", "tak larat", "ngantuk gila", "alhamdulillah rezeki",
        ],
    },
    "MAKANAN_LEPAK_MY": {
        "label": "Makanan, Minuman & Budaya Lepak Malaysia",
        "keywords": [
            "nasi lemak", "teh tarik", "roti canai", "mamak", "nasi kandar",
            "kuey teow", "ayam gepuk", "kopi ais", "satay", "rendang",
            "laksa", "nasi kerabu", "milo ais", "pisang goreng", "pasar malam",
            "kedai mamak", "bazar ramadan", "makan tengah hari", "lapar gila",
            "nasi goreng kampung", "mee goreng mamak", "teh o ais", "char kuey teow",
            "lemang ketupat", "laksa penang", "ayam gunting", "port makan",
        ],
    },
    "NEGERI_BANDAR_TRANSIT_MY": {
        "label": "Negeri, Bandar & Pengangkutan Tempatan",
        "keywords": [
            "malaysia", "kuala lumpur", "selangor", "johor", "penang",
            "sarawak", "sabah", "perak", "kelantan", "terengganu",
            "pahang", "melaka", "putrajaya", "cyberjaya", "mrt", "lrt",
            "shah alam", "petaling jaya", "johor bahru", "pulau pinang",
            "kota kinabalu", "kuching sarawak", "ipoh perak", "kuantan pahang",
            "naik mrt", "naik lrt", "tol plus", "balik kampung",
        ],
    },
    "HIBURAN_NOSTALGIA_MY": {
        "label": "Hiburan, Drama, Muzik & Nostalgia Tempatan",
        "keywords": [
            "drama melayu", "lagu melayu", "filem melayu", "rock kapak", "wayang",
            "konsert", "indie", "nostalgia", "budak 90an", "zaman sekolah",
            "lagu raya", "lagu jiwang", "ost", "pawagam", "kartun",
            "layan movie", "konsert kl", "artis malaysia", "band tempatan",
            "indie malaysia", "pawagam malaysia", "hiburan malaysia", "lagu 2000an",
            "cerita hantu", "muzik tempatan", "kenangan lama", "drama pukul 7",
        ],
    },
    "GAMER_RETRO_HANDHELD_MY": {
        "label": "Gamer, Konsol Retro & Handheld Malaysia",
        "keywords": [
            "ps2", "ps1", "psp", "anbernic", "miyoo mini",
            "rg35xx", "retroid", "steam deck", "nintendo", "retro",
            "emulator", "handheld", "gamer", "playstation", "opl",
            "gamer malaysia", "ps2 malaysia", "playstation malaysia", "konsol retro",
            "game retro", "zaman ps2", "main game", "layan game",
            "psp malaysia", "anbernic malaysia", "miyoo mini malaysia", "rg35xx malaysia",
        ],
    },
    "ISU_TEKNOLOGI_AUTOMOTIF_MY": {
        "label": "Cuaca, Teknologi, Gajet & Kereta Tempatan",
        "keywords": [
            "myvi", "proton", "perodua", "bezza", "axia",
            "kapcai", "banjir", "puspakom", "roadtax", "gajet",
            "kereta myvi", "proton saga", "perodua bezza", "motor kapcai",
            "kos sara hidup", "harga barang", "subsidi minyak", "banjir kilat",
            "gajet malaysia", "proton x50", "perodua axia", "amaran hujan",
        ],
    },
}

# 48 Sudut Tema Pelbagai Kategori Malaysia untuk AI (70% bajet kata kunci)
MALAYSIA_48_DYNAMIC_ANGLES: List[Dict[str, str]] = [
    {"id": "ANG_01", "category": "MAKANAN_LEPAK_MY", "angle": "Juadah pasar malam dan gerai tepi jalan Malaysia seperti apam balik, murtabak, air balang dan keropok lekor"},
    {"id": "ANG_02", "category": "MAKANAN_LEPAK_MY", "angle": "Sarapan pagi di warung dan kopitiam Malaysia seperti roti bakar, mee kari, lontong dan nasi berlauk"},
    {"id": "ANG_03", "category": "MAKANAN_LEPAK_MY", "angle": "Masakan kampung Melayu, resepi dapur rumah, sambal belacan, masak lemak cili api dan ikan bakar"},
    {"id": "ANG_04", "category": "MAKANAN_LEPAK_MY", "angle": "Budaya lepak kedai mamak tengah malam, teh ais ikat tepi dan menu goreng-goreng mamak"},
    {"id": "ANG_05", "category": "MAKANAN_LEPAK_MY", "angle": "Pencuci mulut tempatan, cendol pulut, ais kacang, kuih muih petang dan pisang goreng cheese"},
    {"id": "ANG_06", "category": "MAKANAN_LEPAK_MY", "angle": "Kafe kopi lokal, matcha tempatan, kedai kek dan port makan viral hujung minggu"},
    {"id": "ANG_07", "category": "AFFILIATE_SHOPEE_PARCEL_MY", "angle": "Pengalaman tunggu abang kurier hantar parcel, unboxing barang rumah dan ulasan beli-belah online"},
    {"id": "ANG_08", "category": "AFFILIATE_SHOPEE_PARCEL_MY", "angle": "Buru baucar diskaun, jualan gaji masuk, barangan dapur murah dan cadangan gajet bajet"},
    {"id": "ANG_09", "category": "PENIAGA_KECIL_BISNES_MY", "angle": "Peniaga kecil jual pakaian bundle, kasut terpakai, beg preloved dan jualan bonet kereta"},
    {"id": "ANG_10", "category": "PENIAGA_KECIL_BISNES_MY", "angle": "Usahawan makanan homemade, kek coklat, biskut raya, sambal botol dan tempahan COD kawasan perumahan"},
    {"id": "ANG_11", "category": "GAMER_RETRO_HANDHELD_MY", "angle": "Nostalgia kedai sewa konsol PS2, cyber cafe era 2000-an, memory card 8MB dan CD game klasik"},
    {"id": "ANG_12", "category": "GAMER_RETRO_HANDHELD_MY", "angle": "Komuniti pemain game PC, konsol retro poket, emulator dan perbincangan game kegemaran rakyat Malaysia"},
    {"id": "ANG_13", "category": "HIBURAN_NOSTALGIA_MY", "angle": "Drama Melayu tempatan, telefilem raya, filem box office Malaysia dan pelakon tempatan"},
    {"id": "ANG_14", "category": "HIBURAN_NOSTALGIA_MY", "angle": "Muzik tempatan, lagu balada Melayu, konsert indie hujung minggu dan lagu karaoke popular"},
    {"id": "ANG_15", "category": "HIBURAN_NOSTALGIA_MY", "angle": "Kenangan zaman sekolah di Malaysia seperti kantin sekolah, hari sukan, rombongan sekolah dan asrama"},
    {"id": "ANG_16", "category": "HIBURAN_NOSTALGIA_MY", "angle": "Buku cerita Melayu, novel cinta/seram tempatan, kedai buku dan komik majalah lama"},
    {"id": "ANG_17", "category": "SUKAN_MALAYSIA_MY", "angle": "Main badminton malam di dewan, gelanggang futsal, larian santai dan sukan riadah hujung minggu"},
    {"id": "ANG_18", "category": "SUKAN_MALAYSIA_MY", "angle": "Penyokong bola sepak tempatan, perlawanan stadium, pemain kebangsaan dan kejohanan sukan Malaysia"},
    {"id": "ANG_19", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Kewangan peribadi rakyat Malaysia, simpanan ASB, Tabung Haji, bajet gaji bulanan dan tip jimat"},
    {"id": "ANG_20", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Pengalaman kerja pejabat, temuduga kerja, kerja syif, ragam rakan sekerja dan cuti tahunan"},
    {"id": "ANG_21", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Kehidupan pelajar universiti, kolej kediaman, tugasan akhir, elaun pelajar dan hari konvokesyen"},
    {"id": "ANG_22", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Urusan rumah sewa, beli rumah pertama, ubah suai dapur dan hiasan dalaman rumah bajet"},
    {"id": "ANG_23", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Suasana kenduri kahwin kampung, hantaran, cuti sekolah dan perjalanan balik kampung"},
    {"id": "ANG_24", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Komuniti pencinta kucing oyen, anak bulus, makanan kucing dan klinik haiwan Malaysia"},
    {"id": "ANG_25", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Pengangkutan awam Lembah Klang, tren komuter, bas perantara dan hentian R&R lebuhraya"},
    {"id": "ANG_26", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Suasana harian di Lembah Klang seperti Bangi, Kajang, Shah Alam, Subang dan Kuala Lumpur"},
    {"id": "ANG_27", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Kehidupan dan makanan Pantai Timur di Kelantan, Terengganu dan Pahang"},
    {"id": "ANG_28", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Kehidupan dan makanan Utara Semenanjung di Kedah, Pulau Pinang dan Perlis"},
    {"id": "ANG_29", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Kehidupan dan makanan Selatan Semenanjung di Johor, Melaka dan Negeri Sembilan"},
    {"id": "ANG_30", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Budaya, lokasi pelancongan dan makanan popular di Sabah dan Sarawak"},
    {"id": "ANG_31", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Penjagaan kereta tempatan, servis minyak hitam, tukar tayar, bengkel dan aksesori kereta"},
    {"id": "ANG_32", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Komuniti penunggang motosikal, konvoi hujung minggu, baju hujan dan bengkel motor"},
    {"id": "ANG_33", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Cuaca ribut petir waktu petang, hujan lebat, jemur kain dan cuaca panas terik"},
    {"id": "ANG_34", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Perbincangan teknologi, AI, telefon pintar baharu, pelan internet dan perbankan digital"},
    {"id": "ANG_35", "category": "BERITA_SEMASA_MY", "angle": "Urusan harian di pejabat pos, pusat UTC, pembaharuan lesen memandu dan klinik kesihatan"},
    {"id": "ANG_36", "category": "BAHASA_PASAR_HARIAN_MY", "angle": "Sembang santai warga Malaysia waktu malam, susah tidur, lapar tengah malam dan rancangan hujung minggu"},
    {"id": "ANG_37", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Kehidupan berkeluarga, urusan anak sekolah, tadika, bekalan anak dan hujung minggu bersama keluarga"},
    {"id": "ANG_38", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Gaya hidup sihat, senaman ringan, joging taman awam, diet suku suku separuh dan tidur cukup"},
    {"id": "ANG_39", "category": "NEGERI_BANDAR_TRANSIT_MY", "angle": "Percutian bajet dalam negara seperti Cameron Highlands, Langkawi, Port Dickson dan Melaka"},
    {"id": "ANG_40", "category": "PENIAGA_KECIL_BISNES_MY", "angle": "Kerja sambilan, berniaga kecil-kecilan dari rumah, affiliate digital dan cari rezeki halal"},
    {"id": "ANG_41", "category": "HIBURAN_NOSTALGIA_MY", "angle": "Fotografi jalanan, kamera digital lama, suntingan gambar dan hobi kreatif anak muda Malaysia"},
    {"id": "ANG_42", "category": "BAHASA_PASAR_HARIAN_MY", "angle": "Perbualan harian tentang trafik sesak pagi Isnin, hari Jumaat penghulu segala hari dan rehat hujung minggu"},
    {"id": "ANG_43", "category": "MAKANAN_LEPAK_MY", "angle": "Buah-buahan tempatan bermusim seperti durian kampung, manggis, rambutan dan cempedak goreng"},
    {"id": "ANG_44", "category": "CERITA_KISAH_VIRAL_MY", "angle": "Hobi berkebun di halaman rumah, tanam pokok cili, pokok bunga dan landskap mini rumah"},
    {"id": "ANG_45", "category": "GAMER_RETRO_HANDHELD_MY", "angle": "Koleksi mainan lama, kad permainan, figura koleksi dan hobi nostalgia zaman kanak-kanak 90-an"},
    {"id": "ANG_46", "category": "BERITA_SEMASA_MY", "angle": "Perbincangan pendidikan, peperiksaan sekolah, cikgu sekolah dan suasana hari pertama persekolahan"},
    {"id": "ANG_47", "category": "BAHASA_PASAR_HARIAN_MY", "angle": "Luahan rasa syukur, doa harian, kata-kata semangat pagi dan motivasi kerja rakyat Malaysia"},
    {"id": "ANG_48", "category": "ISU_TEKNOLOGI_AUTOMOTIF_MY", "angle": "Aplikasi telefon pintar berguna, tip komputer riba, kerja dari rumah dan perkakas meja kerja"},
]

# Isyarat identiti lokasi/budaya Malaysia (dipadankan menggunakan word-boundary \b)
MALAYSIA_LOCATION_CULTURE_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "johor bahru", "penang",
    "pulau pinang", "sarawak", "sabah", "perak", "kedah", "kelantan",
    "terengganu", "pahang", "melaka", "negeri sembilan", "putrajaya",
    "cyberjaya", "shah alam", "petaling jaya", "subang", "subang jaya",
    "cheras", "ampang", "rawang", "klang", "kajang", "bangi", "puchong",
    "ipoh", "kuantan", "kuching", "kota kinabalu", "miri", "sibu",
    "alor setar", "sungai petani", "kota bharu", "kuala terengganu",
    "seremban", "batu pahat", "muar", "kluang", "ringgit", "myr",
    "nasi lemak", "teh tarik", "roti canai", "mamak", "nasi kandar",
    "harimau malaya", "jdt", "buletin utama", "astro awani", "bernama",
    "malaysiakini", "sinar harian", "perodua", "proton", "myvi", "bezza",
    "shopee malaysia", "lazada malaysia", "carousell malaysia", "duitnow", "touch n go",
)

# Kosa kata Bahasa Melayu tulen (bebas kata pinjaman Inggeris umum seperti 'best'/'bro')
MALAY_CORE_WORDS: Tuple[str, ...] = (
    "aku", "kau", "engkau", "saya", "awak", "kamu", "korang", "kalian",
    "dia", "beliau", "mereka", "kita", "kami", "geng", "abang", "akak",
    "kak", "adik", "pakcik", "makcik", "ini", "itu", "sini", "situ", "sana",
    "yang", "yg", "dan", "atau", "tetapi", "tapi", "tp", "sebab", "sbb",
    "kerana", "kalau", "kalu", "klu", "jika", "bila", "masa", "waktu",
    "ketika", "untuk", "utk", "dengan", "dgn", "pada", "kepada", "daripada",
    "dari", "dalam", "dlm", "atas", "bawah", "depan", "belakang", "dekat",
    "dkt", "kat", "macam", "mcm", "seperti", "tentang", "pasal", "tak",
    "tidak", "takde", "tiada", "bukan", "jangan", "jgn", "belum", "sudah",
    "dah", "sedang", "tengah", "akan", "nak", "hendak", "mahu", "boleh",
    "blh", "dapat", "dpt", "kena", "mesti", "wajib", "perlu", "patut",
    "harus", "pernah", "sentiasa", "selalu", "jarang", "ada", "jadi",
    "buat", "bagi", "ambil", "ambik", "pergi", "balik", "datang", "sampai",
    "keluar", "masuk", "naik", "turun", "beli", "jual", "bayar", "cari",
    "jumpa", "tengok", "tgk", "lihat", "dengar", "cakap", "kata", "tanya",
    "jawab", "tahu", "tau", "faham", "ingat", "lupa", "rasa", "suka",
    "sayang", "marah", "penat", "letih", "lapar", "kenyang", "haus",
    "ngantuk", "mengantuk", "tidur", "bangun", "kerja", "keje", "cuti",
    "rehat", "main", "layan", "sembang", "lepak", "makan", "minum",
    "masak", "jalan", "hujan", "panas", "sejuk", "hari", "pagi", "petang",
    "malam", "esok", "semalam", "tadi", "sekarang", "skrg", "nanti",
    "minggu", "bulan", "tahun", "orang", "org", "rakyat", "negara",
    "negeri", "kampung", "bandar", "rumah", "kedai", "kereta", "motor",
    "duit", "harga", "murah", "mahal", "bagus", "baik", "elok", "cantik",
    "lawa", "padu", "syok", "sedap", "teruk", "susah", "senang", "mudah",
    "cepat", "lambat", "besar", "kecil", "kecik", "banyak", "byk", "sikit",
    "kurang", "lebih", "penuh", "kosong", "baru", "baharu", "lama",
    "betul", "salah", "memang", "mmg", "sangat", "sgt", "amat", "paling",
    "agak", "cuma", "sahaja", "saja", "jugak", "juga", "pun", "pulak",
    "pula", "weh", "wei", "kot", "alhamdulillah", "insyaallah",
    "assalamualaikum", "terima", "kasih",
)

# Kata kunci retro gaming / handheld yang diberi kelonggaran English JIKA ada identiti Malaysia
RETRO_GAMING_SIGNALS: Tuple[str, ...] = (
    "ps2", "playstation 2", "ps1", "playstation 1", "psp", "opl", "fmcb",
    "anbernic", "rg35xx", "rg40xx", "miyoo mini", "retroid pocket", "trimui",
    "retro gaming", "retro game", "retro console", "handheld console",
    "handheld gaming", "emulator ps2", "konsol retro", "game retro",
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"["
    r"\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"  # Vietnam
    r"\u1EA0-\u1EF9"  # Tanda nada Vietnam
    r"\u00C3\u00E3\u00D5\u00F5\u00C7\u00E7\u00D1\u00F1"  # Portugis / Sepanyol
    r"\u011E\u011F\u015E\u015F\u0130\u0131"  # Turki (ğ, ş, İ, ı)
    r"\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF"  # CJK (China/Jepun/Korea)
    r"\u0400-\u04FF"  # Cyrillic
    r"\u0E00-\u0E7F"  # Thai
    r"\u0600-\u06FF"  # Arab
    r"]"
)

_RE_FOREIGN_STOPWORDS = re.compile(
    r"\b(?:"
    r"você|voces|não|nao|muito|obrigado|obrigada|entrega|frete|promoção|promocao|"
    r"cupom|desconto|também|tambem|melhor|hola|gracias|buenos|noches|tardes|"
    r"usted|ustedes|nosotros|quiero|tengo|cuando|donde|"
    r"günaydın|gunaydin|teşekkür|tesekkur|merhaba|arkadaşlar|arkadaslar|güzel|guzel|"
    r"evet|hayır|hayir|nasıl|nasil|akşamlar|aksamlar"
    r")\b",
    re.IGNORECASE,
)

_RE_ID_REGION_POLITICS = re.compile(
    r"(?:\.id\b|\b(?:"
    r"indonesia|jakarta|bandung|surabaya|yogyakarta|jogja|medan|makassar|semarang|padang|"
    r"palembang|bali|kalimantan|sulawesi|papua|sumatera|jawa barat|jawa tengah|jawa timur|"
    r"kabupaten|provinsi|pemprov|pemkot|pilkada|bupati|gubernur|dpr ri|kpu ri|"
    r"nasdem|gerindra|pdip|golkar|pkb|pks|pan|demokrat|jokowi|prabowo|anies|ganjar|"
    r"bmkg|bps|citarum|rupiah|wib|wita|wit|netasgard|warteg|menfess|kuy|braw|ngaps|nitip|"
    r"gue|gw|banget|nggak|bgt|rp\s?\d|"
    r"indomaret|alfamart|ojol|gojek|tokopedia|blibli|bukalapak|kominfo|bumn|pertamina|"
    r"telkomsel|indosat|transjakarta|jabodetabek|tangerang|bekasi|depok|bogor|malang|"
    r"surakarta|denpasar|balikpapan|samarinda|manado|lampung|banten|wkwkwk|anjir|anjay|"
    r"jadul|adikara|gokil|kocak|mantul|cuan|gabut|mager|baper|julid|"
    r"sebenernya|sebenarnya|mbak|mas|yuk|kalo|gak|bisa|sih|nih|deh|dong|gimana|kayak|"
    r"doang|aja|udah|beneran|keren|seru|bikin|cobain|cocok|kalian|ongkir|bimtek|opd|"
    r"gacor|slot|rtp|toto|parlay|situs|kasian|mijet|waktu terbaikmu|jateng|jatim|jabar"
    r")\b)",
    re.IGNORECASE,
)


def is_non_malaysian_regional_account(text: str) -> bool:
    """Mengesan akaun berita/politik/wilayah/bahasa/spam khusus Indonesia supaya tidak di-follow."""
    if not text:
        return False
    low = text.lower()
    if ".my.id" in low:
        return True
    if "malaysia" in low or re.search(r"\.my(?:\b|$)", low):
        return False
    return bool(_RE_ID_REGION_POLITICS.search(text))


_RE_MALAY_CORE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b",
    re.IGNORECASE,
)
_RE_MY_LOC_CULTURE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in MALAYSIA_LOCATION_CULTURE_SIGNALS) + r")\b",
    re.IGNORECASE,
)
_RE_RETRO_GAMING = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in RETRO_GAMING_SIGNALS) + r")\b",
    re.IGNORECASE,
)

_RE_AFFILIATE_SELLER = re.compile(
    r"(?:shope\.ee|s\.shopee|vt\.tiktok|\b(?:"
    r"shopee|lazada|tiktok\s*shop|beg\s*kuning|racun\s*shopee|affiliate|"
    r"link\s*(?:kat|di)?\s*bio|ready\s*stock|preloved|bundle|dropship|stokis|"
    r"agent\s*sah|cod|pos\s*laju|j&t|ninjavan|spx|bisnes\s*kecil|peniaga\s*kecil|"
    r"jualan\s*murah|harga\s*rahmah|open\s*order|trusted\s*seller|pm\s*tepi|dm\s*tepi"
    r")\b)",
    re.IGNORECASE,
)


def _strip_urls_and_handles(text: str) -> str:
    cleaned = re.sub(r"https?://\S+", " ", text or "")
    cleaned = re.sub(r"@[A-Za-z0-9._-]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def has_foreign_script_or_language(text: str) -> bool:
    """Menyekat aksara & kata tugas asing (Vietnam, Portugis/Brazil, Sepanyol, Turki, CJK, Cyrillic, Thai)."""
    if not text:
        return False
    if _RE_FOREIGN_SCRIPTS.search(text):
        return True
    if _RE_FOREIGN_STOPWORDS.search(text):
        return True
    return False


def is_genuine_malay_post(text: str, allow_my_retro_english: bool = False) -> bool:
    """
    Penapis Bahasa Melayu deterministik:
    1. Tolak serta-merta jika mengandungi aksara/bahasa asing (Vietnam, Brazil/PT, Turki, CJK, dll).
    2. Wajib ada >= 2 kosa kata Bahasa Melayu tulen (atau >= 1 kata Melayu + isyarat lokasi/budaya Malaysia).
    3. Kelonggaran khas: komuniti retro gaming/handheld (PS2, Anbernic, Miyoo Mini, dll.) dibenarkan
       berbahasa Inggeris JIKA terdapat isyarat identiti Malaysia yang jelas.
    """
    if not text or has_foreign_script_or_language(text):
        return False

    cleaned = _strip_urls_and_handles(text)
    if len(cleaned) < 8:
        return False

    no_hashtags = re.sub(r"#\w+", " ", cleaned)
    malay_hits = {m.group(0).lower() for m in _RE_MALAY_CORE.finditer(no_hashtags)}
    has_my_signal = bool(_RE_MY_LOC_CULTURE.search(cleaned)) or (".my" in text.lower())

    if len(malay_hits) >= 2:
        return True
    if len(malay_hits) >= 1 and has_my_signal:
        return True

    if allow_my_retro_english:
        has_retro = bool(_RE_RETRO_GAMING.search(cleaned))
        if has_retro and has_my_signal:
            return True

    return False


# ==============================================================================
# 2. PENGURUS PANGKALAN DATA TUNGGAL (`data/ps2_bsky_malaysia_discovery.db`)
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


class MalaysiaDiscoveryStore:
    def __init__(self, db_path: Path = DISCOVERY_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS keyword_history (
                    keyword TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'CURATED_MY',
                    times_used INTEGER NOT NULL DEFAULT 0,
                    last_used_epoch INTEGER NOT NULL DEFAULT 0,
                    hits_found INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS discovered_accounts (
                    did TEXT PRIMARY KEY,
                    handle TEXT NOT NULL,
                    display_name TEXT DEFAULT '',
                    category TEXT NOT NULL,
                    followers_count INTEGER DEFAULT 0,
                    following_count INTEGER DEFAULT 0,
                    posts_count INTEGER DEFAULT 0,
                    last_post_iso TEXT DEFAULT '',
                    score INTEGER DEFAULT 0,
                    follow_status TEXT NOT NULL DEFAULT 'DISCOVERED',
                    followed_at_iso TEXT DEFAULT '',
                    sample_post TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS liked_posts (
                    post_uri TEXT PRIMARY KEY,
                    post_cid TEXT NOT NULL,
                    author_handle TEXT NOT NULL,
                    category TEXT NOT NULL,
                    post_snippet TEXT DEFAULT '',
                    liked_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kw_used ON keyword_history(times_used ASC, last_used_epoch ASC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_acc_status ON discovered_accounts(follow_status, score DESC)")

            valid_curated: Set[str] = set()
            for cat_key, info in MALAYSIA_CURATED_CATEGORIES.items():
                for kw in info["keywords"]:
                    kw_norm = kw.strip().lower()
                    valid_curated.add(kw_norm)
                    conn.execute(
                        """
                        INSERT INTO keyword_history (
                            keyword, category, source, times_used, last_used_epoch, hits_found
                        ) VALUES (?, ?, 'CURATED_MY', 0, 0, 0)
                        ON CONFLICT(keyword) DO UPDATE SET
                            category = excluded.category
                        WHERE keyword_history.source = 'CURATED_MY'
                        """,
                        (kw_norm, cat_key),
                    )

            rows_cur = conn.execute(
                "SELECT keyword FROM keyword_history WHERE source = 'CURATED_MY'"
            ).fetchall()
            for (old_kw,) in rows_cur:
                if str(old_kw) not in valid_curated:
                    conn.execute(
                        "DELETE FROM keyword_history WHERE keyword = ? AND source = 'CURATED_MY'",
                        (old_kw,),
                    )

            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_all_known_keywords(self, ai_cooldown_days: int = 15) -> Set[str]:
        """Mengambil kata kunci kurasi & kata kunci AI yang masih dalam tempoh bertenang 15 hari."""
        cutoff_epoch = int(time.time()) - (ai_cooldown_days * 86400)
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT keyword FROM keyword_history
                WHERE source = 'CURATED_MY'
                   OR (source != 'CURATED_MY' AND last_used_epoch >= ?)
                """,
                (cutoff_epoch,),
            ).fetchall()
            return {str(r[0]).strip().lower() for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recent_keywords(self, limit: int = 150) -> List[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT keyword FROM keyword_history WHERE last_used_epoch > 0 ORDER BY last_used_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [str(r[0]).strip().lower() for r in rows if r and r[0]]
        finally:
            conn.close()

    def pick_fresh_curated_keywords(
        self,
        category_filter: str,
        count: int = 12,
        exclude_keywords: Optional[Set[str]] = None,
    ) -> List[Tuple[str, str]]:
        """Memilih kata kunci kurasi dengan nisbah 50% pendek (1-2 perkataan) : 50% frasa."""
        excl = exclude_keywords or set()
        conn = sqlite3.connect(str(self.db_path))
        try:
            if category_filter != "auto" and category_filter in MALAYSIA_CURATED_CATEGORIES:
                rows = conn.execute(
                    """
                    SELECT keyword, category FROM keyword_history
                    WHERE source = 'CURATED_MY' AND category = ?
                    ORDER BY times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (category_filter, count * 5),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT keyword, category FROM keyword_history
                    WHERE source = 'CURATED_MY'
                    ORDER BY times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (count * 6,),
                ).fetchall()
        finally:
            conn.close()

        pool = [(str(r[0]), str(r[1])) for r in rows if str(r[0]) not in excl]
        random.shuffle(pool)

        short_pool = [x for x in pool if len(x[0].split()) == 1 or len(x[0]) <= 12]
        phrase_pool = [x for x in pool if x not in short_pool]

        target_short = count // 2
        target_phrase = count - target_short

        def _pick_from(subpool: List[Tuple[str, str]], need: int) -> List[Tuple[str, str]]:
            chosen: List[Tuple[str, str]] = []
            seen_cats: Set[str] = set()
            for kw, cat in subpool:
                if len(chosen) >= need:
                    break
                if (kw, cat) in chosen:
                    continue
                if category_filter == "auto" and cat in seen_cats and len(seen_cats) < len(MALAYSIA_CURATED_CATEGORIES):
                    continue
                chosen.append((kw, cat))
                seen_cats.add(cat)
            for kw, cat in subpool:
                if len(chosen) >= need:
                    break
                if (kw, cat) not in chosen:
                    chosen.append((kw, cat))
            return chosen

        selected = _pick_from(short_pool, target_short) + _pick_from(phrase_pool, target_phrase)
        if len(selected) < count:
            for item in pool:
                if len(selected) >= count:
                    break
                if item not in selected:
                    selected.append(item)
        random.shuffle(selected)
        return selected[:count]

    def record_keyword_usage(self, keyword: str, category: str, source: str, hits_found: int, now_epoch: int) -> None:
        kw_norm = keyword.strip().lower()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO keyword_history (keyword, category, source, times_used, last_used_epoch, hits_found)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(keyword) DO UPDATE SET
                    times_used = times_used + 1,
                    last_used_epoch = excluded.last_used_epoch,
                    hits_found = hits_found + excluded.hits_found
                """,
                (kw_norm, category, source, now_epoch, hits_found),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def sync_live_follows_into_db(self, live_follows: List[Dict[str, str]], now_iso: str) -> int:
        """Menyimpan semua akaun yang sudah diikuti di Bluesky supaya tidak akan difollow/unfollow semula."""
        if not live_follows:
            return 0
        added = 0
        conn = sqlite3.connect(str(self.db_path))
        try:
            for item in live_follows:
                did = str(item.get("did") or "").strip()
                handle = str(item.get("handle") or "").strip()
                disp = str(item.get("display_name") or handle).strip()
                if not did:
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO discovered_accounts (
                        did, handle, display_name, category, follow_status, followed_at_iso
                    ) VALUES (?, ?, ?, 'SYNCED_EXISTING_FOLLOW', 'FOLLOWED', ?)
                    """,
                    (did, handle, disp[:28], now_iso),
                )
                if cur.rowcount > 0:
                    added += 1
                else:
                    conn.execute(
                        "UPDATE discovered_accounts SET follow_status = 'FOLLOWED' WHERE did = ?",
                        (did,),
                    )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)
        return added

    def get_known_dids(self) -> Dict[str, str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT did, follow_status FROM discovered_accounts").fetchall()
            return {str(r[0]): str(r[1]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_verified_malaysian_seed_dids(self, limit: int = 15) -> List[str]:
        """Mengambil DID akaun Malaysia sah yang pernah di-follow untuk meluaskan rangkaian komuniti MY."""
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT did FROM discovered_accounts
                WHERE follow_status = 'FOLLOWED'
                  AND (
                      category != 'SYNCED_EXISTING_FOLLOW'
                      OR handle LIKE '%.my'
                  )
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        finally:
            conn.close()

    def get_liked_uris(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT post_uri FROM liked_posts").fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def save_account(self, acc: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO discovered_accounts (
                    did, handle, display_name, category, followers_count, following_count,
                    posts_count, last_post_iso, score, follow_status, followed_at_iso, sample_post
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(did) DO UPDATE SET
                    followers_count = excluded.followers_count,
                    posts_count = excluded.posts_count,
                    last_post_iso = COALESCE(NULLIF(excluded.last_post_iso, ''), discovered_accounts.last_post_iso),
                    score = MAX(discovered_accounts.score, excluded.score),
                    follow_status = CASE
                        WHEN excluded.follow_status = 'FOLLOWED' THEN 'FOLLOWED'
                        WHEN discovered_accounts.follow_status = 'FOLLOWED' THEN 'FOLLOWED'
                        ELSE excluded.follow_status
                    END,
                    followed_at_iso = CASE
                        WHEN excluded.followed_at_iso != '' THEN excluded.followed_at_iso
                        ELSE discovered_accounts.followed_at_iso
                    END
                """,
                (
                    acc["did"],
                    acc["handle"],
                    acc.get("display_name", ""),
                    acc.get("category", "BAHASA_PASAR_HARIAN_MY"),
                    int(acc.get("followers", 0)),
                    int(acc.get("following", 0)),
                    int(acc.get("posts", 0)),
                    acc.get("last_post_iso", ""),
                    int(acc.get("score", 0)),
                    acc.get("follow_status", "DISCOVERED"),
                    acc.get("followed_at_iso", ""),
                    acc.get("sample_post", ""),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def save_liked_post(
        self,
        post_uri: str,
        post_cid: str,
        author_handle: str,
        category: str,
        snippet: str,
        liked_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO liked_posts (
                    post_uri, post_cid, author_handle, category, post_snippet, liked_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (post_uri, post_cid, author_handle, category, snippet[:200], liked_at_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 3. PENJANA KATA KUNCI AI 3-LAPISAN ANTI-ULANGAN (SQLITE + REDIS X04 + VECTOR X05)
# ==============================================================================
class B22KeywordNoveltyGuard:
    """
    Pengawal keunikan kata kunci AI merentasi 3 lapisan:
    1. Lapisan 1 (SQLite + Kosain Tempatan): Sekat persamaan exact & kosain >= 0.72.
    2. Lapisan 2 (Upstash Redis X04): Cap jari 90-hari + rolling history + giliran 48 sudut.
    3. Lapisan 3 (Upstash Vector X05): Carian & simpanan semantik 60-hari (skor >= 0.75).
    """

    def __init__(self, store: MalaysiaDiscoveryStore, session_id: str) -> None:
        self.store = store
        self.session_id = session_id
        self.redis_mgr: Any = None
        self.vector_mgr: Any = None

        if cfg.REDIS_ACCOUNTS and PS2RedisShardedManager is not None:
            try:
                self.redis_mgr = PS2RedisShardedManager(
                    accounts=cfg.REDIS_ACCOUNTS,
                    namespace="ps2n_b22",
                    timeout=8.0,
                )
            except Exception:
                self.redis_mgr = None

        if cfg.VECTOR_ACCOUNTS and PS2VectorShardedManager is not None:
            try:
                self.vector_mgr = PS2VectorShardedManager(
                    accounts=cfg.VECTOR_ACCOUNTS,
                    namespace="ps2n_b22",
                )
            except Exception:
                self.vector_mgr = None

        self.known_sqlite_kws: Set[str] = store.get_all_known_keywords()
        self.recent_corpus: List[str] = store.get_recent_keywords(limit=150)

        if self.redis_mgr is not None:
            try:
                rolling = self.redis_mgr.get_rolling_history(stream="ai_keywords", limit=60)
                for item in rolling:
                    k = str(item.get("keyword") or "").strip().lower()
                    if k and k not in self.recent_corpus:
                        self.recent_corpus.append(k)
            except Exception:
                pass

    def pick_rotated_angles(self, category_filter: str, count: int) -> List[Dict[str, str]]:
        """Memilih sudut tema Malaysia yang paling kurang digunakan menggunakan Redis rotator."""
        pool = [
            a for a in MALAYSIA_48_DYNAMIC_ANGLES
            if category_filter == "auto" or a["category"] == category_filter
        ] or list(MALAYSIA_48_DYNAMIC_ANGLES)

        chosen: List[Dict[str, str]] = []
        excluded_ids: List[str] = []
        id_map = {a["id"]: a for a in pool}
        all_ids = list(id_map.keys())

        for _ in range(min(count, len(pool))):
            picked_id: Optional[str] = None
            if self.redis_mgr is not None:
                try:
                    picked_id = self.redis_mgr.pick_least_used_item(
                        pool_name="b22_dynamic_angles_v2",
                        candidate_ids=all_ids,
                        exclude_ids=excluded_ids,
                    )
                    if picked_id:
                        self.redis_mgr.increment_rotation_score("b22_dynamic_angles_v2", picked_id, delta=1.0)
                except Exception:
                    picked_id = None

            if not picked_id or picked_id not in id_map:
                rem = [aid for aid in all_ids if aid not in excluded_ids]
                picked_id = random.choice(rem) if rem else random.choice(all_ids)

            excluded_ids.append(picked_id)
            chosen.append(id_map[picked_id])

        return chosen

    def is_novel_and_register(
        self,
        keyword: str,
        category: str,
        angle_id: str,
        session_used: Set[str],
    ) -> Tuple[bool, str]:
        """Mengesahkan kata kunci baharu melalui 3 lapisan (SQLite -> Redis -> Vector)."""
        kw_norm = re.sub(r"\s+", " ", keyword).strip().lower()
        if not kw_norm or kw_norm in session_used:
            return False, "SESSION_DUP"

        if kw_norm in self.known_sqlite_kws:
            return False, "SQLITE_EXACT"

        kw_tokens = set(kw_norm.split())
        for prev in self.recent_corpus[:150]:
            if kw_norm == prev:
                return False, "LOCAL_EXACT"
            sim = compute_local_cosine_similarity(kw_norm, prev, dimension=512)
            if sim >= 0.80:
                return False, f"LOCAL_SIM({sim:.2f}~{prev})"
            prev_tokens = set(prev.split())
            if len(kw_tokens) >= 2 and len(prev_tokens) >= 2 and len(kw_tokens & prev_tokens) >= 2:
                return False, f"TOKEN_OVERLAP({prev})"

        fp_key = f"kw:{kw_norm}"
        if self.redis_mgr is not None:
            try:
                is_dup, _ = self.redis_mgr.is_duplicate_fingerprint(fp_key)
                if is_dup:
                    return False, "REDIS_DEDUP_15D"
            except Exception:
                pass

        now_ts = int(time.time())
        if self.vector_mgr is not None:
            try:
                matches, _ = self.vector_mgr.search_semantic_items(
                    routing_key="b22_kw_pool",
                    query_text=kw_norm,
                    top_k=4,
                    record_type="keyword",
                )
                for m in matches:
                    score = float(m.get("score") or 0.0)
                    meta = m.get("metadata") or {}
                    prev_ts = int(meta.get("created_at") or meta.get("posted_epoch") or now_ts)
                    age_days = max(0.0, (now_ts - prev_ts) / 86400.0)
                    if score >= 0.75 and age_days < 5.0:
                        prev_kw = str(meta.get("keyword") or m.get("matched_id") or "")
                        return False, f"VECTOR_SIM({score:.2f}~{prev_kw})"
            except Exception:
                pass

        self.known_sqlite_kws.add(kw_norm)
        self.recent_corpus.insert(0, kw_norm)

        if self.redis_mgr is not None:
            try:
                self.redis_mgr.mark_dedup_fingerprint(
                    fp_key,
                    post_uid=self.session_id,
                    ttl_seconds=15 * 86400,
                )
                self.redis_mgr.push_rolling_history(
                    record={"keyword": kw_norm, "category": category, "angle": angle_id},
                    stream="ai_keywords",
                    max_items=80,
                    also_push_global=False,
                )
            except Exception:
                pass

        if self.vector_mgr is not None:
            try:
                kw_uid = f"kw_{hashlib.sha1(kw_norm.encode('utf-8')).hexdigest()[:14]}"
                self.vector_mgr.upsert_semantic_item(
                    item_id=kw_uid,
                    routing_key="b22_kw_pool",
                    semantic_text=kw_norm,
                    metadata={
                        "keyword": kw_norm,
                        "category": category,
                        "angle_id": angle_id,
                        "session_id": self.session_id,
                    },
                    record_type="keyword",
                )
            except Exception:
                pass

        return True, "OK"


_RE_PURE_EN_STOPWORDS = re.compile(
    r"\b(?:the|and|with|for|from|how|what|why|when|where|best|top|good|nice|new|your|our|this|that|are|is|to|of|in|on)\b",
    re.IGNORECASE,
)


_RE_PURE_EN_STOPWORDS = re.compile(
    r"\b(?:the|and|with|for|from|how|what|why|when|where|best|top|good|nice|new|your|our|this|that|are|is|to|of|in|on)\b",
    re.IGNORECASE,
)


def _is_valid_ai_malaysian_keyword(kw: str) -> bool:
    """
    Memastikan kata kunci AI ialah frasa carian Bahasa Melayu / Malaysia yang sah (1-5 perkataan):
    - Membenarkan frasa 1 hingga 5 patah perkataan semula jadi.
    - Menyekat placeholder JSON ('frasa carian'), kod kategori ('_'), aksara asing, dan slanga Indonesia.
    """
    if not kw or len(kw) < 3 or len(kw) > 46:
        return False
    if kw in ("frasa carian", "kata kunci", "kod_kategori", "contoh frasa"):
        return False
    if "_" in kw or kw.upper() in MALAYSIA_CURATED_CATEGORIES:
        return False
    if has_foreign_script_or_language(kw) or is_non_malaysian_regional_account(kw):
        return False
    if any(ch in kw for ch in ('"', "'", "#", "@", "?", "!", "/", "\\", ":", "{", "}", "[", "]")):
        return False
    words = kw.split()
    if len(words) < 1 or len(words) > 5:
        return False

    en_hits = len(_RE_PURE_EN_STOPWORDS.findall(kw))
    if en_hits >= 1:
        has_any_my = bool(
            _RE_MALAY_CORE.search(kw)
            or _RE_MY_LOC_CULTURE.search(kw)
            or _RE_AFFILIATE_SELLER.search(kw)
            or _RE_RETRO_GAMING.search(kw)
        )
        if not has_any_my:
            return False

    return True


def _parse_micro_json_keywords(raw: str, default_cat: str) -> List[Tuple[str, str]]:
    """Menyelamatkan JSON walaupun tatasusunan hampir penuh atau terpotong di hujung."""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw or "", flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()

    parsed_items: List[Any] = []
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if m:
        try:
            parsed_items = json.loads(m.group(0))
        except Exception:
            parsed_items = []

    if not parsed_items and "[" in cleaned:
        start = cleaned.find("[")
        last_brace = cleaned.rfind("}")
        if last_brace > start:
            try:
                parsed_items = json.loads(cleaned[start : last_brace + 1] + "]")
            except Exception:
                parsed_items = []

    out: List[Tuple[str, str]] = []
    for item in parsed_items:
        if not isinstance(item, dict):
            continue
        kw_raw = item.get("keyword") or item.get("k") or ""
        cat_raw = item.get("category") or item.get("c") or default_cat
        kw = re.sub(r"\s+", " ", str(kw_raw)).strip().lower()
        cat = str(cat_raw).strip()
        if cat not in MALAYSIA_CURATED_CATEGORIES:
            cat = default_cat
        if kw:
            out.append((kw, cat))
    return out


def _save_ai_session_reference(
    session_id: str,
    now_myt: datetime,
    round_label: str,
    calls_log: List[Dict[str, Any]],
    accepted: List[Tuple[str, str]],
    rejected: List[Dict[str, str]],
) -> None:
    """Menyimpan rujukan sementara sesi AI ke `temp/b22_ai_keywords_session.json`."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Any] = {}
    if AI_SESSION_JSON.exists():
        try:
            loaded = json.loads(AI_SESSION_JSON.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("session_id") == session_id:
                existing = loaded
        except Exception:
            existing = {}

    rounds_list = list(existing.get("rounds") or [])
    rounds_list.append(
        {
            "round": round_label,
            "timestamp_myt": now_myt.isoformat(),
            "calls_count": len(calls_log),
            "calls": calls_log,
            "accepted_keywords": [{"keyword": k, "category": c} for k, c in accepted],
            "rejected_duplicates": rejected,
        }
    )

    payload = {
        "session_id": session_id,
        "updated_at_myt": now_myt.isoformat(),
        "total_accepted_ai_keywords": sum(len(r.get("accepted_keywords") or []) for r in rounds_list),
        "rounds": rounds_list,
    }
    AI_SESSION_JSON.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def generate_ai_malaysian_keywords_fast_batch(
    novelty_guard: B22KeywordNoveltyGuard,
    session_used: Set[str],
    category_filter: str = "auto",
    target_count: int = 28,
    num_calls: int = 8,
    round_label: str = "ROUND_1",
) -> List[Tuple[str, str]]:
    """
    Menjana kata kunci AI (70% bajet) dalam panggilan mikro pantas stateless (`llm.reset()`):
    - Setiap panggilan menjana tepat 4 kata kunci pendek (2-3 patah perkataan) daripada sudut tema berbeza.
    - Memaparkan kemajuan langsung gaya Rich bagi setiap panggilan `llm.reset()` & setiap kata kunci siap.
    - Keputusan panggilan dirujuk & disimpan ke `temp/b22_ai_keywords_session.json`.
    """
    llm = _get_or_load_b22_llm()
    if llm is None:
        return []

    sys_prompt = (
        "/no_think\n"
        "Anda pakar carian media sosial Bahasa Melayu Malaysia. "
        "Cipta 4 kata kunci carian pendek (2 hingga 3 patah perkataan sahaja) "
        "yang ditaip oleh rakyat Malaysia dalam perbualan harian mengikut sudut tema diberikan.\n"
        "PERATURAN WAJIB:\n"
        '1. Jawab HANYA tatasusunan JSON ringkas tanpa teks lain: [{"c":"KOD_KATEGORI","k":"..."}]\n'
        "2. Setiap kata kunci mesti pendek, semula jadi dan tepat (2 hingga 3 patah perkataan sahaja, tanpa hashtag dan tanpa _).\n"
        "3. Dilarang guna slanga Indonesia atau mana-mana perkataan dalam senarai ELAKKAN."
    )

    max_attempts = max(num_calls, (target_count // 3) + 2)
    sampled_angles = novelty_guard.pick_rotated_angles(category_filter=category_filter, count=max_attempts)
    accepted_results: List[Tuple[str, str]] = []
    rejected_log: List[Dict[str, str]] = []
    calls_log: List[Dict[str, Any]] = []
    batch_t0 = time.perf_counter()

    console.rule(
        f"[bold cyan]⚡ Penjanaan Kata Kunci AI ({round_label} | Sasaran: {target_count} | "
        f"4 Kata Kunci/Panggilan | SQLite + Redis X04 + Vector X05)[/bold cyan]"
    )

    for call_idx in range(max_attempts):
        if len(accepted_results) >= target_count:
            break

        ang = sampled_angles[call_idx % len(sampled_angles)]
        avoid_sample = list(dict.fromkeys(list(session_used) + novelty_guard.recent_corpus[:15]))[:18]
        avoid_str = ", ".join(avoid_sample) if avoid_sample else "tiada"
        need_now = min(4, target_count - len(accepted_results))

        usr_prompt = (
            f"/no_think\n"
            f"KATEGORI: {ang['category']}\n"
            f"SUDUT TEMA: {ang['angle']}\n"
            f"ELAKKAN: {avoid_str}\n"
            f"Jana {max(3, need_now)} kata kunci pendek (2-3 perkataan) rakyat Malaysia dalam JSON:"
        )

        t0 = time.perf_counter()
        call_accepted: List[str] = []
        call_rejected: List[Dict[str, str]] = []

        status_msg = (
            f"[cyan]🔄 Panggilan #{call_idx + 1:02d}/{max_attempts:02d} | "
            f"[bold]llm.reset()[/bold] | Sudut [yellow]{ang['id']}[/yellow] "
            f"({ang['category']})...[/cyan]"
        )
        with console.status(status_msg, spinner="dots"):
            try:
                llm.reset()
                try:
                    resp: Any = llm.create_chat_completion(
                        messages=[
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": usr_prompt},
                        ],
                        temperature=0.52,
                        top_p=0.88,
                        top_k=38,
                        repeat_penalty=1.18,
                        max_tokens=380,
                        chat_template_kwargs={"enable_thinking": False},
                    )
                except TypeError:
                    resp = llm.create_chat_completion(
                        messages=[
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": usr_prompt},
                        ],
                        temperature=0.52,
                        top_p=0.88,
                        top_k=38,
                        repeat_penalty=1.18,
                        max_tokens=380,
                    )

                raw = str(resp["choices"][0]["message"]["content"] or "")
                parsed_pairs = _parse_micro_json_keywords(raw, default_cat=ang["category"])

                for kw, cat in parsed_pairs:
                    if len(accepted_results) >= target_count:
                        break
                    if not _is_valid_ai_malaysian_keyword(kw):
                        rej_item = {"keyword": kw, "reason": "FORMAT/BUKAN_MY"}
                        rejected_log.append(rej_item)
                        call_rejected.append(rej_item)
                        continue

                    ok_novel, reason = novelty_guard.is_novel_and_register(
                        keyword=kw,
                        category=cat,
                        angle_id=ang["id"],
                        session_used=session_used,
                    )
                    if ok_novel:
                        session_used.add(kw)
                        accepted_results.append((kw, cat))
                        call_accepted.append(kw)
                    else:
                        rej_item = {"keyword": kw, "reason": reason}
                        rejected_log.append(rej_item)
                        call_rejected.append(rej_item)
            except Exception as exc:
                err_item = {"keyword": f"CALL_{call_idx + 1}", "reason": f"ERR:{exc}"}
                rejected_log.append(err_item)
                call_rejected.append(err_item)

        elapsed_ms = round((time.perf_counter() - t0) * 1000)

        if call_accepted:
            kw_badges = " ".join(f"[bold black on green] + {k} [/bold black on green]" for k in call_accepted)
            console.print(
                f"  [bold cyan]#{call_idx + 1:02d}[/bold cyan] [dim]({elapsed_ms} ms | llm.reset)[/dim] "
                f"[bold white][{len(accepted_results):02d}/{target_count:02d}][/bold white] "
                f"[yellow]{ang['id']}[/yellow] → {kw_badges}"
            )
        else:
            console.print(
                f"  [bold cyan]#{call_idx + 1:02d}[/bold cyan] [dim]({elapsed_ms} ms | llm.reset)[/dim] "
                f"[bold white][{len(accepted_results):02d}/{target_count:02d}][/bold white] "
                f"[yellow]{ang['id']}[/yellow] → [dim]Tiada padanan baharu lulus tapisan, beralih sudut...[/dim]"
            )

        if call_rejected:
            rej_preview = ", ".join(f"{r['keyword']} [{r['reason']}]" for r in call_rejected[:3])
            console.print(f"      [dim yellow]↳ Tapis 3-Lapisan: {rej_preview}[/dim yellow]")

        calls_log.append(
            {
                "call_index": call_idx + 1,
                "angle": ang["id"],
                "latency_ms": elapsed_ms,
                "accepted": call_accepted,
            }
        )

    total_sec = round(time.perf_counter() - batch_t0, 2)
    console.print(
        f"[bold green]✅ Siap {round_label}: {len(accepted_results)}/{target_count} kata kunci AI unik dijana "
        f"dalam {len(calls_log)} panggilan ({total_sec}s)[/bold green]\n"
    )

    _save_ai_session_reference(
        session_id=novelty_guard.session_id,
        now_myt=datetime.now(tz=MYT),
        round_label=round_label,
        calls_log=calls_log,
        accepted=accepted_results,
        rejected=rejected_log,
    )
    return accepted_results[:target_count]


# ==============================================================================
# 4. KLIEN BLUESKY AT PROTOCOL (SAPUAN BM, LOMBONG KOMEN VIRAL, LIKE & FOLLOW)
# ==============================================================================
def _parse_iso_age_days(iso_str: str, now_utc: datetime) -> Optional[float]:
    if not iso_str:
        return None
    try:
        cleaned = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = now_utc - dt.astimezone(timezone.utc)
        return delta.total_seconds() / 86400.0
    except Exception:
        return None


class BlueskyMalaysiaEngine:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.access_jwt: str = ""
        self.did: str = ""
        self.user_pds: str = BSKY_PDS_DEFAULT

    def login(self) -> None:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({resp.status_code}): {json.dumps(data)}")

        self.access_jwt = str(data["accessJwt"])
        self.did = str(data["did"])
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.user_pds = str(svc["serviceEndpoint"]).rstrip("/")
                break

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.access_jwt}"}

    def _req_with_retry(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        json_body: Any = None,
        timeout: int = 22,
        retries: int = 2,
    ) -> requests.Response:
        """Permintaan HTTP dengan auto-retry apabila PDS Bluesky mengalami ConnectTimeout."""
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                if method == "GET":
                    return requests.get(url, headers=self._headers(), params=params, timeout=timeout)
                return requests.post(url, headers=self._headers(), json=json_body, timeout=timeout)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise RuntimeError(str(last_exc))

    def fetch_current_following_dids(self, max_pages: int = 50) -> List[Dict[str, str]]:
        """Mengambil semua akaun yang sudah diikuti di Bluesky (sehingga 5,000) untuk perlindungan sifar unfollow/re-follow."""
        follows: List[Dict[str, str]] = []
        cursor: Optional[str] = None
        for _ in range(max_pages):
            params: Dict[str, Any] = {"actor": self.did, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            try:
                resp = self._req_with_retry(
                    "GET",
                    f"{self.user_pds}/xrpc/app.bsky.graph.getFollows",
                    params=params,
                    timeout=20,
                    retries=1,
                )
                if resp.status_code != 200:
                    break
                j = resp.json()
                for f in j.get("follows") or []:
                    follows.append(
                        {
                            "did": str(f.get("did") or ""),
                            "handle": str(f.get("handle") or ""),
                            "display_name": str(f.get("displayName") or ""),
                        }
                    )
                cursor = j.get("cursor")
                if not cursor:
                    break
            except Exception:
                break
        return follows

    def get_profiles_map(self, dids: List[str]) -> Dict[str, Dict[str, Any]]:
        """Mengambil profil penuh secara kelompok (25/panggilan) termasuk status `viewer.following`."""
        unique_dids = [d for d in dict.fromkeys(dids) if d]
        prof_map: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(unique_dids), 25):
            chunk = unique_dids[i : i + 25]
            params: List[Tuple[str, str]] = [("actors", d) for d in chunk]
            try:
                resp = self._req_with_retry(
                    "GET",
                    f"{self.user_pds}/xrpc/app.bsky.actor.getProfiles",
                    params=params,
                    timeout=25,
                    retries=1,
                )
                if resp.status_code != 200:
                    continue
                for prof in resp.json().get("profiles") or []:
                    pdid = str(prof.get("did") or "")
                    if pdid:
                        prof_map[pdid] = prof
            except Exception:
                continue
        return prof_map

    def search_malaysian_posts_and_actors(
        self,
        keyword_plan: List[Tuple[str, str, str]],
        store: MalaysiaDiscoveryStore,
        now_epoch: int,
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        candidate_map: Dict[str, Dict[str, Any]] = {}
        interesting_posts: List[Dict[str, Any]] = []
        seen_post_uris: Set[str] = set()
        now_utc = datetime.now(timezone.utc)

        for kw, cat, src in keyword_plan:
            hits_this_kw = 0
            is_retro_cat = (cat == "GAMER_RETRO_HANDHELD_MY")

            for lang_param, sort_mode in ((None, "latest"), ("ms", "latest")):
                params: Dict[str, Any] = {"q": kw, "limit": 50, "sort": sort_mode}
                if lang_param:
                    params["lang"] = lang_param
                try:
                    r_post = self._req_with_retry(
                        "GET",
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        params=params,
                        timeout=20,
                        retries=1,
                    )
                    if r_post.status_code == 200:
                        for post in r_post.json().get("posts") or []:
                            author = post.get("author") or {}
                            adid = str(author.get("did") or "")
                            ahandle = str(author.get("handle") or "")
                            if not adid or adid == self.did:
                                continue

                            rec = post.get("record") or {}
                            txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                            if not txt or has_foreign_script_or_language(txt):
                                continue

                            post_is_genuine_my = is_genuine_malay_post(
                                txt, allow_my_retro_english=is_retro_cat
                            )
                            if not post_is_genuine_my:
                                continue

                            created_at = str(rec.get("createdAt") or post.get("indexedAt") or "")
                            post_age_days = _parse_iso_age_days(created_at, now_utc)
                            if post_age_days is None or post_age_days > MAX_INACTIVE_DAYS:
                                continue

                            is_id_post = is_non_malaysian_regional_account(f"{ahandle} {txt}")
                            p_uri = str(post.get("uri") or "")
                            p_cid = str(post.get("cid") or "")
                            langs = [str(l).lower() for l in (rec.get("langs") or [])]
                            like_cnt = int(post.get("likeCount") or 0)
                            repost_cnt = int(post.get("repostCount") or 0)
                            reply_cnt = int(post.get("replyCount") or 0)

                            hits_this_kw += 1
                            if not is_id_post:
                                entry = candidate_map.setdefault(
                                    adid,
                                    {
                                        "did": adid,
                                        "handle": ahandle,
                                        "category": cat,
                                        "matched_keywords": [],
                                        "is_ms_lang": False,
                                        "has_verified_malay_post": False,
                                        "from_verified_my_network": False,
                                        "latest_post_iso": "",
                                        "latest_post_uri": "",
                                        "latest_post_cid": "",
                                        "sample_post": "",
                                    },
                                )
                                if kw not in entry["matched_keywords"]:
                                    entry["matched_keywords"].append(kw)
                                if "ms" in langs or lang_param == "ms":
                                    entry["is_ms_lang"] = True
                                entry["has_verified_malay_post"] = True
                                if txt and not entry["sample_post"]:
                                    entry["sample_post"] = txt[:180]
                                if created_at and created_at > entry["latest_post_iso"]:
                                    entry["latest_post_iso"] = created_at
                                    entry["latest_post_uri"] = p_uri
                                    entry["latest_post_cid"] = p_cid

                            viewer_p = post.get("viewer") or {}
                            already_liked_live = bool(viewer_p.get("like"))

                            if (
                                p_uri
                                and p_cid
                                and p_uri not in seen_post_uris
                                and not already_liked_live
                                and post_age_days <= MAX_LIKE_POST_AGE_DAYS
                                and len(txt) >= 14
                            ):
                                seen_post_uris.add(p_uri)
                                interesting_posts.append(
                                    {
                                        "uri": p_uri,
                                        "cid": p_cid,
                                        "author_did": adid,
                                        "author_handle": ahandle,
                                        "category": cat,
                                        "text": txt[:180],
                                        "created_at": created_at,
                                        "age_days": round(post_age_days, 2),
                                        "is_ms": ("ms" in langs or lang_param == "ms"),
                                        "is_id_hint": is_id_post,
                                        "reply_count": reply_cnt,
                                        "engagement": like_cnt + (repost_cnt * 2) + (reply_cnt * 2),
                                    }
                                )
                except Exception:
                    pass

            try:
                r_act = self._req_with_retry(
                    "GET",
                    f"{self.user_pds}/xrpc/app.bsky.actor.searchActors",
                    params={"q": kw, "limit": 10},
                    timeout=20,
                    retries=1,
                )
                if r_act.status_code == 200:
                    for actor in r_act.json().get("actors") or []:
                        adid = str(actor.get("did") or "")
                        ahandle = str(actor.get("handle") or "")
                        disp = str(actor.get("displayName") or "")
                        desc = str(actor.get("description") or "")
                        if not adid or adid == self.did:
                            continue
                        blob = f"{ahandle} {disp} {desc}"
                        if has_foreign_script_or_language(blob) or is_non_malaysian_regional_account(blob):
                            continue
                        hits_this_kw += 1
                        entry = candidate_map.setdefault(
                            adid,
                            {
                                "did": adid,
                                "handle": ahandle,
                                "category": cat,
                                "matched_keywords": [],
                                "is_ms_lang": False,
                                "has_verified_malay_post": False,
                                "from_verified_my_network": False,
                                "latest_post_iso": "",
                                "latest_post_uri": "",
                                "latest_post_cid": "",
                                "sample_post": "",
                            },
                        )
                        if kw not in entry["matched_keywords"]:
                            entry["matched_keywords"].append(kw)
            except Exception:
                pass

            store.record_keyword_usage(
                keyword=kw,
                category=cat,
                source=src,
                hits_found=hits_this_kw,
                now_epoch=now_epoch,
            )
            time.sleep(0.18)

        return candidate_map, interesting_posts

    def sweep_malay_core_posts(
        self,
        candidate_map: Dict[str, Dict[str, Any]],
        interesting_posts: List[Dict[str, Any]],
        num_terms: int = 8,
    ) -> int:
        """Sapuan kata tugas teras Bahasa Melayu (`lang="ms"`) untuk menangkap suapan segar rakyat MY."""
        chosen_terms = random.sample(list(MALAY_CORE_SWEEP_TERMS), min(num_terms, len(MALAY_CORE_SWEEP_TERMS)))
        seen_uris = {p["uri"] for p in interesting_posts}
        now_utc = datetime.now(timezone.utc)
        added_cands = 0

        for term in chosen_terms:
            for sort_mode in ("latest", "top"):
                try:
                    resp = self._req_with_retry(
                        "GET",
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        params={"q": term, "lang": "ms", "limit": 50, "sort": sort_mode},
                        timeout=20,
                        retries=1,
                    )
                    if resp.status_code != 200:
                        continue
                    for post in resp.json().get("posts") or []:
                        author = post.get("author") or {}
                        adid = str(author.get("did") or "")
                        ahandle = str(author.get("handle") or "")
                        if not adid or adid == self.did:
                            continue
                        rec = post.get("record") or {}
                        txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                        if not txt or has_foreign_script_or_language(txt):
                            continue
                        if not is_genuine_malay_post(txt, allow_my_retro_english=False):
                            continue
                        created_at = str(rec.get("createdAt") or post.get("indexedAt") or "")
                        age_d = _parse_iso_age_days(created_at, now_utc)
                        if age_d is None or age_d > MAX_INACTIVE_DAYS:
                            continue

                        is_id_post = is_non_malaysian_regional_account(f"{ahandle} {txt}")
                        p_uri = str(post.get("uri") or "")
                        p_cid = str(post.get("cid") or "")
                        reply_cnt = int(post.get("replyCount") or 0)
                        like_cnt = int(post.get("likeCount") or 0)

                        if not is_id_post:
                            if adid not in candidate_map:
                                added_cands += 1
                            entry = candidate_map.setdefault(
                                adid,
                                {
                                    "did": adid,
                                    "handle": ahandle,
                                    "category": "BAHASA_PASAR_HARIAN_MY",
                                    "matched_keywords": [],
                                    "is_ms_lang": True,
                                    "has_verified_malay_post": True,
                                    "from_verified_my_network": False,
                                    "latest_post_iso": created_at,
                                    "latest_post_uri": p_uri,
                                    "latest_post_cid": p_cid,
                                    "sample_post": txt[:180],
                                },
                            )
                            entry["is_ms_lang"] = True
                            entry["has_verified_malay_post"] = True
                            if term not in entry["matched_keywords"]:
                                entry["matched_keywords"].append(f"ms:{term}")

                        viewer_p = post.get("viewer") or {}
                        if (
                            p_uri
                            and p_cid
                            and p_uri not in seen_uris
                            and not bool(viewer_p.get("like"))
                            and age_d <= MAX_LIKE_POST_AGE_DAYS
                            and len(txt) >= 14
                        ):
                            seen_uris.add(p_uri)
                            interesting_posts.append(
                                {
                                    "uri": p_uri,
                                    "cid": p_cid,
                                    "author_did": adid,
                                    "author_handle": ahandle,
                                    "category": "BAHASA_PASAR_HARIAN_MY",
                                    "text": txt[:180],
                                    "created_at": created_at,
                                    "age_days": round(age_d, 2),
                                    "is_ms": True,
                                    "is_id_hint": is_id_post,
                                    "reply_count": reply_cnt,
                                    "engagement": like_cnt + (reply_cnt * 2),
                                }
                            )
                except Exception:
                    pass
                time.sleep(0.15)
        return added_cands

    def harvest_viral_thread_commenters(
        self,
        interesting_posts: List[Dict[str, Any]],
        candidate_map: Dict[str, Dict[str, Any]],
        known_dids: Dict[str, str],
        max_threads: int = 8,
    ) -> int:
        """Melombong penulis balasan/komen daripada pos Malaysia yang aktif mendapat balasan."""
        skip_statuses = {"FOLLOWED", "SKIPPED_NON_MY", "SKIPPED_INACTIVE", "SKIPPED_ID_LIKE_ONLY"}
        thread_cands = [
            p for p in interesting_posts
            if not p.get("is_id_hint") and int(p.get("reply_count", 0)) >= 1
        ]
        thread_cands.sort(key=lambda x: int(x.get("reply_count", 0)), reverse=True)
        added = 0
        seen_uris = {p["uri"] for p in interesting_posts}

        for p in thread_cands[:max_threads]:
            try:
                resp = self._req_with_retry(
                    "GET",
                    f"{self.user_pds}/xrpc/app.bsky.feed.getPostThread",
                    params={"uri": p["uri"], "depth": 2},
                    timeout=20,
                    retries=1,
                )
                if resp.status_code != 200:
                    continue
                thread = resp.json().get("thread") or {}
                replies = thread.get("replies") or []
                for rep in replies:
                    r_post = rep.get("post") or {}
                    r_author = r_post.get("author") or {}
                    rdid = str(r_author.get("did") or "")
                    rhandle = str(r_author.get("handle") or "")
                    if not rdid or rdid == self.did or known_dids.get(rdid) in skip_statuses:
                        continue
                    r_rec = r_post.get("record") or {}
                    r_txt = re.sub(r"\s+", " ", str(r_rec.get("text") or "")).strip()
                    if not r_txt or has_foreign_script_or_language(r_txt):
                        continue
                    if is_non_malaysian_regional_account(f"{rhandle} {r_txt}"):
                        continue
                    if is_genuine_malay_post(r_txt, allow_my_retro_english=False):
                        r_created = str(r_rec.get("createdAt") or r_post.get("indexedAt") or "")
                        r_uri = str(r_post.get("uri") or "")
                        r_cid = str(r_post.get("cid") or "")
                        if rdid not in candidate_map:
                            added += 1
                        entry = candidate_map.setdefault(
                            rdid,
                            {
                                "did": rdid,
                                "handle": rhandle,
                                "category": p.get("category", "BAHASA_PASAR_HARIAN_MY"),
                                "matched_keywords": ["pengulas_komuniti_my"],
                                "is_ms_lang": True,
                                "has_verified_malay_post": True,
                                "from_verified_my_network": False,
                                "latest_post_iso": r_created,
                                "latest_post_uri": r_uri,
                                "latest_post_cid": r_cid,
                                "sample_post": r_txt[:180],
                            },
                        )
                        entry["has_verified_malay_post"] = True
                        if r_uri and r_cid and r_uri not in seen_uris and len(r_txt) >= 14:
                            seen_uris.add(r_uri)
                            interesting_posts.append(
                                {
                                    "uri": r_uri,
                                    "cid": r_cid,
                                    "author_did": rdid,
                                    "author_handle": rhandle,
                                    "category": p.get("category", "BAHASA_PASAR_HARIAN_MY"),
                                    "text": r_txt[:180],
                                    "created_at": r_created,
                                    "age_days": 1.0,
                                    "is_ms": True,
                                    "is_id_hint": False,
                                    "reply_count": 0,
                                    "engagement": 2,
                                }
                            )
            except Exception:
                pass
            time.sleep(0.18)
        return added

    def harvest_malaysian_network_neighbors(
        self,
        seed_candidates: List[Dict[str, Any]],
        candidate_map: Dict[str, Dict[str, Any]],
        known_dids: Dict[str, str],
        max_verified_seeds: int = 10,
        max_pages_per_seed: int = 2,
        used_seed_dids: Optional[Set[str]] = None,
    ) -> Tuple[int, int]:
        """
        Mengesahkan dahulu bahawa akaun benih (seed) benar-benar orang Malaysia yang aktif
        menulis pos/cerita Bahasa Melayu, kemudian mengimbas sehingga 200 pengikut setiap benih
        (`getFollowers`, limit=100 x 2 halaman cursor) supaya kolam calon layak mudah melepasi 100/400.
        Memulangkan: (bilangan_calon_baharu_ditambah, bilangan_benih_my_disahkan)
        """
        added = 0
        skip_statuses = {"FOLLOWED", "SKIPPED_NON_MY", "SKIPPED_INACTIVE", "SKIPPED_ID_LIKE_ONLY"}
        verified_seeds: List[str] = []
        seen_seed_dids: Set[str] = used_seed_dids if used_seed_dids is not None else set()

        for sc in seed_candidates:
            if len(verified_seeds) >= max_verified_seeds:
                break
            sdid = str(sc.get("did") or "").strip()
            shandle = str(sc.get("handle") or "").strip()
            if not sdid or sdid == self.did or sdid in seen_seed_dids:
                continue
            seen_seed_dids.add(sdid)

            prof_blob = str(sc.get("profile_blob") or shandle)
            if is_non_malaysian_regional_account(prof_blob):
                continue

            is_alive, _, _, _, _, _ = self.verify_account_recent_activity(
                did=sdid,
                allow_my_retro_english=bool(sc.get("allow_my_retro_english")),
                profile_blob=prof_blob,
                known_malay_post_text=str(sc.get("sample_post") or "") if sc.get("has_verified_malay_post") else "",
            )
            if is_alive:
                verified_seeds.append(sdid)
            time.sleep(0.14)

        for seed in verified_seeds:
            cursor: Optional[str] = None
            for _ in range(max_pages_per_seed):
                params: Dict[str, Any] = {"actor": seed, "limit": 100}
                if cursor:
                    params["cursor"] = cursor
                try:
                    resp = self._req_with_retry(
                        "GET",
                        f"{self.user_pds}/xrpc/app.bsky.graph.getFollowers",
                        params=params,
                        timeout=20,
                        retries=1,
                    )
                    if resp.status_code != 200:
                        break
                    j = resp.json()
                    for fol in j.get("followers") or []:
                        fdid = str(fol.get("did") or "")
                        fhandle = str(fol.get("handle") or "")
                        disp = str(fol.get("displayName") or "")
                        desc = str(fol.get("description") or "")
                        if not fdid or fdid == self.did or known_dids.get(fdid) in skip_statuses:
                            continue
                        blob = f"{fhandle} {disp} {desc}"
                        if has_foreign_script_or_language(blob) or is_non_malaysian_regional_account(blob):
                            continue
                        if fdid not in candidate_map:
                            candidate_map[fdid] = {
                                "did": fdid,
                                "handle": fhandle,
                                "category": "CERITA_KISAH_VIRAL_MY",
                                "matched_keywords": ["rangkaian_komuniti_my"],
                                "is_ms_lang": False,
                                "has_verified_malay_post": False,
                                "from_verified_my_network": True,
                                "latest_post_iso": "",
                                "latest_post_uri": "",
                                "latest_post_cid": "",
                                "sample_post": desc[:180],
                            }
                            added += 1
                    cursor = j.get("cursor")
                    if not cursor:
                        break
                except Exception:
                    break
                time.sleep(0.16)
        return added, len(verified_seeds)

    def verify_account_recent_activity(
        self,
        did: str,
        allow_my_retro_english: bool = False,
        profile_blob: str = "",
        known_malay_post_text: str = "",
    ) -> Tuple[bool, str, str, str, str, bool]:
        """Menyemak sehingga 8 hantaran asal terkini pemilik akaun (`getAuthorFeed`) sebelum Follow."""
        if profile_blob and is_non_malaysian_regional_account(profile_blob):
            return False, "ID_ACCOUNT", "", "", "", True

        now_utc = datetime.now(timezone.utc)
        try:
            resp = self._req_with_retry(
                "GET",
                f"{self.user_pds}/xrpc/app.bsky.feed.getAuthorFeed",
                params={"actor": did, "limit": 8, "filter": "posts_no_replies"},
                timeout=20,
                retries=1,
            )
            if resp.status_code != 200:
                return False, "API_ERR", "", "", "", True
            feed = resp.json().get("feed") or []
            if not feed:
                return False, "EMPTY_FEED", "", "", "", True

            own_posts = [item for item in feed if not item.get("reason")]
            if not own_posts:
                own_posts = feed

            top_post = own_posts[0].get("post") or {}
            top_rec = top_post.get("record") or {}
            latest_created_at = str(top_rec.get("createdAt") or top_post.get("indexedAt") or "")
            age_days = _parse_iso_age_days(latest_created_at, now_utc)
            if age_days is None or age_days > MAX_INACTIVE_DAYS:
                return False, "INACTIVE", latest_created_at, "", "", True

            malay_post_count = 0
            best_like_uri = ""
            best_like_cid = ""
            best_like_already = True
            combined_texts: List[str] = []
            if profile_blob:
                combined_texts.append(profile_blob)
            if known_malay_post_text:
                combined_texts.append(known_malay_post_text)
                if is_genuine_malay_post(known_malay_post_text, allow_my_retro_english=allow_my_retro_english):
                    malay_post_count += 1

            for item in own_posts[:6]:
                p = item.get("post") or {}
                rec = p.get("record") or {}
                txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                if not txt:
                    continue
                if is_non_malaysian_regional_account(txt):
                    return False, "ID_ACCOUNT", latest_created_at, "", "", True
                if has_foreign_script_or_language(txt):
                    continue

                combined_texts.append(txt)
                if is_genuine_malay_post(txt, allow_my_retro_english=allow_my_retro_english):
                    malay_post_count += 1
                    viewer_p = p.get("viewer") or {}
                    already_liked = bool(viewer_p.get("like"))
                    if not best_like_uri and not already_liked:
                        best_like_uri = str(p.get("uri") or "")
                        best_like_cid = str(p.get("cid") or "")
                        best_like_already = already_liked

            if malay_post_count == 0:
                merged_page = " ".join(combined_texts)
                if not is_genuine_malay_post(merged_page, allow_my_retro_english=allow_my_retro_english):
                    return False, "NON_MY_PAGE", latest_created_at, "", "", True

            return (
                True,
                "OK",
                latest_created_at,
                best_like_uri,
                best_like_cid,
                best_like_already,
            )
        except Exception:
            return False, "ERR", "", "", "", True

    def evaluate_and_filter_accounts(
        self,
        candidate_map: Dict[str, Dict[str, Any]],
        known_dids: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        skip_statuses = {"FOLLOWED", "SKIPPED_NON_MY", "SKIPPED_INACTIVE", "SKIPPED_ID_LIKE_ONLY"}
        all_dids = [d for d in candidate_map.keys() if known_dids.get(d) not in skip_statuses]
        evaluated: List[Dict[str, Any]] = []
        now_utc = datetime.now(timezone.utc)

        for i in range(0, len(all_dids), 25):
            chunk = all_dids[i : i + 25]
            params: List[Tuple[str, str]] = [("actors", d) for d in chunk]
            try:
                resp = self._req_with_retry(
                    "GET",
                    f"{self.user_pds}/xrpc/app.bsky.actor.getProfiles",
                    params=params,
                    timeout=25,
                    retries=1,
                )
                if resp.status_code != 200:
                    continue
                profiles = resp.json().get("profiles") or []
            except Exception:
                continue

            for prof in profiles:
                did = str(prof.get("did") or "")
                handle = str(prof.get("handle") or "")
                if not did or did == self.did or handle.lower() == self.handle.lower():
                    continue

                viewer = prof.get("viewer") or {}
                if bool(viewer.get("following")):
                    continue

                posts_cnt = int(prof.get("postsCount") or 0)
                followers_cnt = int(prof.get("followersCount") or 0)
                follows_cnt = int(prof.get("followsCount") or 0)

                if posts_cnt < MIN_POSTS_REQUIRED:
                    continue

                c_info = candidate_map.get(did) or {}
                cat = str(c_info.get("category") or "BAHASA_PASAR_HARIAN_MY")
                is_retro_cat = (cat == "GAMER_RETRO_HANDHELD_MY")

                disp_name = str(prof.get("displayName") or handle).strip()
                bio = re.sub(r"\s+", " ", str(prof.get("description") or "")).strip()
                sample_post = str(c_info.get("sample_post") or "")
                blob = f"{handle} {disp_name} {bio} {sample_post}".strip()

                if has_foreign_script_or_language(blob) or is_non_malaysian_regional_account(blob):
                    continue

                malay_word_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(blob)})
                my_loc_hits = len({m.group(0).lower() for m in _RE_MY_LOC_CULTURE.finditer(blob)})
                has_retro_signal = bool(_RE_RETRO_GAMING.search(blob))
                has_verified_post = bool(c_info.get("has_verified_malay_post"))
                from_verified_net = bool(c_info.get("from_verified_my_network"))

                # Benarkan juga calon daripada rangkaian pengikut akaun Malaysia sah (bio ringkas/kosong)
                is_eligible = (
                    has_verified_post
                    or (malay_word_hits >= 2)
                    or (malay_word_hits >= 1 and my_loc_hits >= 1)
                    or ((is_retro_cat or has_retro_signal) and my_loc_hits >= 1)
                    or from_verified_net
                )
                if not is_eligible:
                    continue

                score = 20
                if c_info.get("is_ms_lang"):
                    score += 30
                if has_verified_post:
                    score += 35
                if from_verified_net:
                    score += 10
                score += min(6, malay_word_hits) * 10
                score += min(4, my_loc_hits) * 15
                score += min(3, len(c_info.get("matched_keywords") or [])) * 10

                if 5 <= followers_cnt <= 50000:
                    score += 12
                if posts_cnt >= 15:
                    score += 12
                if follows_cnt >= 10:
                    score += 8

                if handle.lower().endswith(".my"):
                    score += 35
                if cat in ("AFFILIATE_SHOPEE_PARCEL_MY", "PENIAGA_KECIL_BISNES_MY") or _RE_AFFILIATE_SELLER.search(blob):
                    score += 38

                last_iso = str(c_info.get("latest_post_iso") or "")
                if last_iso:
                    age_d = _parse_iso_age_days(last_iso, now_utc)
                    if age_d is not None:
                        if age_d > MAX_INACTIVE_DAYS:
                            continue
                        if age_d <= 7:
                            score += 45
                        elif age_d <= 30:
                            score += 28
                        else:
                            score += 15
                else:
                    score -= 12

                evaluated.append(
                    {
                        "did": did,
                        "handle": handle,
                        "display_name": disp_name[:28],
                        "category": cat,
                        "has_verified_malay_post": has_verified_post,
                        "my_loc_hits": my_loc_hits,
                        "allow_my_retro_english": bool(is_retro_cat or has_retro_signal),
                        "profile_blob": f"{handle} {disp_name} {bio}".strip(),
                        "followers": followers_cnt,
                        "following": follows_cnt,
                        "posts": posts_cnt,
                        "score": score,
                        "last_post_iso": last_iso,
                        "latest_post_uri": str(c_info.get("latest_post_uri") or ""),
                        "latest_post_cid": str(c_info.get("latest_post_cid") or ""),
                        "sample_post": sample_post or bio[:120],
                        "matched_keywords": c_info.get("matched_keywords") or [],
                    }
                )

        evaluated.sort(key=lambda x: (x["score"], x["posts"]), reverse=True)
        return evaluated[:MAX_QUALIFIED_CANDIDATES]

    def follow_user(self, target_did: str) -> str:
        """
        Hanya mencipta rekod follow baharu (tiada sebarang fungsi unfollow).
        Turut menyemak `viewer.following` secara langsung + auto-retry bila PDS timeout.
        """
        if not target_did or target_did == self.did:
            return "SKIP_SELF"

        try:
            chk = self._req_with_retry(
                "GET",
                f"{self.user_pds}/xrpc/app.bsky.actor.getProfile",
                params={"actor": target_did},
                timeout=16,
                retries=1,
            )
            if chk.status_code == 200:
                viewer = chk.json().get("viewer") or {}
                if bool(viewer.get("following")):
                    return "ALREADY_FOLLOWING"
        except Exception:
            pass

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        resp = self._req_with_retry(
            "POST",
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            json_body={
                "repo": self.did,
                "collection": "app.bsky.graph.follow",
                "record": {
                    "$type": "app.bsky.graph.follow",
                    "subject": target_did,
                    "createdAt": now_z,
                },
            },
            timeout=25,
            retries=2,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal follow ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])

    def like_post(self, post_uri: str, post_cid: str) -> str:
        """Hanya mencipta rekod like baharu (tiada fungsi unlike)."""
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        resp = self._req_with_retry(
            "POST",
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            json_body={
                "repo": self.did,
                "collection": "app.bsky.feed.like",
                "record": {
                    "$type": "app.bsky.feed.like",
                    "subject": {"uri": post_uri, "cid": post_cid},
                    "createdAt": now_z,
                },
            },
            timeout=25,
            retries=2,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal like ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])


# ==============================================================================
# 5. ORKESTRATOR UTAMA CLI (`B22`)
# ==============================================================================
def _build_balanced_keyword_plan(
    store: MalaysiaDiscoveryStore,
    novelty_guard: B22KeywordNoveltyGuard,
    category_filter: str,
    total_budget: int,
    use_ai: bool,
    exclude_keywords: Set[str],
    curated_tag: str = "CURATED_MY",
    num_ai_calls: int = 8,
    round_label: str = "ROUND_1",
) -> List[Tuple[str, str, str]]:
    """Membina pelan kata kunci dengan nisbah ketat 70% AI : 30% Templat Kurasi."""
    plan: List[Tuple[str, str, str]] = []

    ai_target = round(total_budget * AI_KEYWORD_RATIO) if use_ai else 0
    curated_target = max(1, total_budget - ai_target) if use_ai else total_budget

    if ai_target > 0:
        ai_kws = generate_ai_malaysian_keywords_fast_batch(
            novelty_guard=novelty_guard,
            session_used=exclude_keywords,
            category_filter=category_filter,
            target_count=ai_target,
            num_calls=num_ai_calls,
            round_label=round_label,
        )
        for kw, cat in ai_kws:
            exclude_keywords.add(kw)
            plan.append((kw, cat, "AI_QWEN"))

    curated_kws = store.pick_fresh_curated_keywords(
        category_filter=category_filter,
        count=curated_target,
        exclude_keywords=exclude_keywords,
    )
    for kw, cat in curated_kws:
        exclude_keywords.add(kw)
        plan.append((kw, cat, curated_tag))

    return plan


def _execute_like_and_follow_batch(
    *,
    posts_pool: List[Dict[str, Any]],
    engine: BlueskyMalaysiaEngine,
    store: MalaysiaDiscoveryStore,
    already_followed_set: Set[str],
    checked_author_dids: Set[str],
    liked_uris: Set[str],
    liked_authors_this_run: Set[str],
    do_like: bool,
    do_follow: bool,
    target_likes: int,
    target_follows: int,
    follow_cap_from_likes: int,
    liked_done: int,
    followed_done: int,
    followed_from_likes: int,
    skipped_id_accounts: int,
    skipped_inactive: int,
    skipped_non_my: int,
    delay: float,
    phase_label: str,
) -> Tuple[int, int, int, int, int, int]:
    """Melaksanakan Like pada pos segar (utamakan penulis belum di-follow) & Follow akaun aktif MY."""
    fresh_posts = [p for p in posts_pool if p["uri"] not in liked_uris]
    if not fresh_posts:
        return liked_done, followed_done, followed_from_likes, skipped_id_accounts, skipped_inactive, skipped_non_my

    random.shuffle(fresh_posts)
    # Utamakan penulis BELUM di-follow supaya setiap Like berpeluang tinggi bertukar menjadi Follow
    fresh_posts.sort(
        key=lambda x: (
            6 if (x.get("author_did") not in already_followed_set) else 0
        ) + (
            0 if x.get("is_id_hint") else 4
        ) + (
            2 if float(x.get("age_days", 30)) <= 14.0 else 0
        ) + (
            2 if (x.get("category") in ("AFFILIATE_SHOPEE_PARCEL_MY", "PENIAGA_KECIL_BISNES_MY") or _RE_AFFILIATE_SELLER.search(x.get("text", ""))) else 0
        ) + (
            1 if x.get("is_ms") else 0
        ),
        reverse=True,
    )

    need_likes_now = max(0, target_likes - liked_done) if do_like else 0
    # Jika kuota Like sudah penuh tetapi kuota Follow masih ada, tetap boleh semak & follow penulis aktif daripada pos segar
    scan_limit = need_likes_now if need_likes_now > 0 else max(0, (target_follows - followed_done) * 2)
    if scan_limit == 0:
        return liked_done, followed_done, followed_from_likes, skipped_id_accounts, skipped_inactive, skipped_non_my

    my_pool: List[Dict[str, Any]] = []
    id_pool: List[Dict[str, Any]] = []
    seen_authors_local: Set[str] = set()

    for p in fresh_posts:
        author_key = str(p.get("author_did") or p.get("author_handle") or "").lower()
        if not author_key or author_key in seen_authors_local or author_key in liked_authors_this_run:
            continue
        is_retro_p = (p.get("category") == "GAMER_RETRO_HANDHELD_MY")
        if not is_genuine_malay_post(p.get("text", ""), allow_my_retro_english=is_retro_p):
            continue
        seen_authors_local.add(author_key)
        if p.get("is_id_hint"):
            id_pool.append(p)
        else:
            my_pool.append(p)

    max_id_share = min(len(id_pool), max(2, scan_limit // 5))
    selected_targets: List[Dict[str, Any]] = my_pool[: max(0, scan_limit - max_id_share)]
    selected_targets.extend(id_pool[: max(0, scan_limit - len(selected_targets))])
    if len(selected_targets) < scan_limit:
        for ep in my_pool[len(selected_targets) :]:
            if len(selected_targets) >= scan_limit:
                break
            selected_targets.append(ep)

    if not selected_targets:
        return liked_done, followed_done, followed_from_likes, skipped_id_accounts, skipped_inactive, skipped_non_my

    author_profiles_map = engine.get_profiles_map([str(p.get("author_did") or "") for p in selected_targets])

    console.print(
        f"\n[bold cyan]❤️ {phase_label}: Memproses {len(selected_targets)} hantaran segar "
        f"(Like: {liked_done}/{target_likes} | Follow: {followed_done}/{target_follows})...[/bold cyan]"
    )

    for idx, p in enumerate(selected_targets, 1):
        if (not do_like or liked_done >= target_likes) and (not do_follow or followed_done >= target_follows):
            break

        adid = str(p.get("author_did") or "")
        ahandle = str(p.get("author_handle") or "")
        author_key = (adid or ahandle).lower()

        if do_like and liked_done < target_likes and p["uri"] not in liked_uris:
            try:
                engine.like_post(p["uri"], p["cid"])
                liked_uris.add(p["uri"])
                liked_authors_this_run.add(author_key)
                liked_done += 1
                store.save_liked_post(
                    post_uri=p["uri"],
                    post_cid=p["cid"],
                    author_handle=ahandle,
                    category=p["category"],
                    snippet=p["text"],
                    liked_at_iso=datetime.now(tz=MYT).isoformat(),
                )
                console.print(
                    f"  [magenta]❤️ [{liked_done}/{target_likes}] Like pos @{ahandle} ({p.get('age_days', 0):.0f}h lalu):[/magenta] "
                    f"[dim]{p['text'][:68]}...[/dim]"
                )
            except Exception as exc:
                console.print(f"  [yellow]⚠️ Langkau like pos @{ahandle}: {exc}[/yellow]")
                if "429" in str(exc) or "RateLimit" in str(exc):
                    break

        if (
            do_follow
            and followed_from_likes < follow_cap_from_likes
            and followed_done < target_follows
            and adid
            and adid not in checked_author_dids
        ):
            checked_author_dids.add(adid)
            prof = author_profiles_map.get(adid) or {}
            viewer_live = prof.get("viewer") or {}
            if bool(viewer_live.get("following")) or adid in already_followed_set:
                already_followed_set.add(adid)
                console.print(f"     [dim]🛡️ @{ahandle} sudah di-follow sebelum ini — kekal Like sahaja.[/dim]")
            else:
                disp_name = str(prof.get("displayName") or ahandle).strip()
                bio = re.sub(r"\s+", " ", str(prof.get("description") or "")).strip()
                posts_cnt = int(prof.get("postsCount") or 0)
                followers_cnt = int(prof.get("followersCount") or 0)
                follows_cnt = int(prof.get("followsCount") or 0)
                prof_blob = f"{ahandle} {disp_name} {bio} {p['text']}".strip()

                if is_non_malaysian_regional_account(prof_blob):
                    skipped_id_accounts += 1
                    store.save_account(
                        {
                            "did": adid,
                            "handle": ahandle,
                            "display_name": disp_name[:28],
                            "category": p["category"],
                            "followers": followers_cnt,
                            "following": follows_cnt,
                            "posts": posts_cnt,
                            "follow_status": "SKIPPED_ID_LIKE_ONLY",
                            "sample_post": p["text"],
                        }
                    )
                    console.print(f"     [yellow]🇮🇩 Akaun Indonesia (@{ahandle}) — kekal Like sahaja, tidak Follow.[/yellow]")
                elif posts_cnt < MIN_POSTS_REQUIRED:
                    skipped_inactive += 1
                    console.print(f"     [dim]⏭️ @{ahandle} kurang {MIN_POSTS_REQUIRED} pos — kekal Like sahaja.[/dim]")
                else:
                    is_retro_p = (p.get("category") == "GAMER_RETRO_HANDHELD_MY")
                    is_alive, reason, last_iso, _, _, _ = engine.verify_account_recent_activity(
                        did=adid,
                        allow_my_retro_english=is_retro_p,
                        profile_blob=f"{ahandle} {disp_name} {bio}".strip(),
                        known_malay_post_text=p["text"],
                    )
                    if not is_alive:
                        if reason == "ID_ACCOUNT":
                            skipped_id_accounts += 1
                            st_db = "SKIPPED_ID_LIKE_ONLY"
                            console.print(f"     [yellow]🇮🇩 Akaun Indonesia (@{ahandle}) — kekal Like sahaja, tidak Follow.[/yellow]")
                        elif reason in ("FOREIGN_LANG", "NON_MY_PAGE"):
                            skipped_non_my += 1
                            st_db = "SKIPPED_NON_MY"
                            console.print(f"     [dim]⏭️ Bukan akaun Malaysia (@{ahandle}) — kekal Like sahaja.[/dim]")
                        else:
                            skipped_inactive += 1
                            st_db = "SKIPPED_INACTIVE"
                            console.print(f"     [dim]⏭️ Akaun tidak aktif >{MAX_INACTIVE_DAYS} hari (@{ahandle}) — kekal Like sahaja.[/dim]")
                        store.save_account(
                            {
                                "did": adid,
                                "handle": ahandle,
                                "display_name": disp_name[:28],
                                "category": p["category"],
                                "followers": followers_cnt,
                                "following": follows_cnt,
                                "posts": posts_cnt,
                                "last_post_iso": last_iso,
                                "follow_status": st_db,
                                "sample_post": p["text"],
                            }
                        )
                    else:
                        try:
                            time.sleep(0.9)
                            follow_res = engine.follow_user(adid)
                            if follow_res == "ALREADY_FOLLOWING":
                                already_followed_set.add(adid)
                                console.print(f"     [dim]🛡️ @{ahandle} sudah di-follow (semakan langsung) — dilangkau.[/dim]")
                            elif follow_res != "SKIP_SELF":
                                already_followed_set.add(adid)
                                followed_from_likes += 1
                                followed_done += 1
                                store.save_account(
                                    {
                                        "did": adid,
                                        "handle": ahandle,
                                        "display_name": disp_name[:28],
                                        "category": p["category"],
                                        "followers": followers_cnt,
                                        "following": follows_cnt,
                                        "posts": posts_cnt,
                                        "last_post_iso": last_iso,
                                        "score": 95,
                                        "follow_status": "FOLLOWED",
                                        "followed_at_iso": datetime.now(tz=MYT).isoformat(),
                                        "sample_post": p["text"],
                                    }
                                )
                                console.print(
                                    f"     [green]✅ [Follow via Like {followed_from_likes}/{follow_cap_from_likes} | "
                                    f"Jumlah {followed_done}/{target_follows}] Follow akaun aktif MY @{ahandle}[/green]"
                                )
                        except Exception as exc:
                            console.print(f"     [red]❌ Gagal follow @{ahandle}: {exc}[/red]")
                            if "429" in str(exc) or "RateLimit" in str(exc):
                                break

        if idx < len(selected_targets):
            time.sleep(max(1.5, delay + random.uniform(-0.3, 1.0)))

    return liked_done, followed_done, followed_from_likes, skipped_id_accounts, skipped_inactive, skipped_non_my


def main() -> None:
    parser = argparse.ArgumentParser(
        description="B22: Enjin Penemuan Komuniti, Pembeli & Tokoh Malaysia di Bluesky"
    )
    parser.add_argument("--dry-run", action="store_true", help="Imbas & tapis calon sahaja tanpa follow/like.")
    parser.add_argument("--follow", action="store_true", help="Follow calon aktif baharu Malaysia yang ditemui.")
    parser.add_argument("--like", action="store_true", help="Like hantaran segar secara organik & follow akaun MY aktif.")
    parser.add_argument("--engage", action="store_true", help="Aktifkan kedua-dua --follow dan --like sekali gus.")
    parser.add_argument("--follow-limit", type=int, default=25, help="Had tepat akaun baharu di-follow per run (lalai: 25).")
    parser.add_argument("--like-limit", type=int, default=25, help="Had tepat pos di-like per run (lalai: 25).")
    parser.add_argument("--delay", type=float, default=2.6, help="Jeda purata (saat) antara tindakan organik.")
    parser.add_argument(
        "--category",
        type=str,
        default="auto",
        choices=["auto"] + list(MALAYSIA_CURATED_CATEGORIES.keys()),
        help="Fokus kategori tertentu atau 'auto' untuk campuran pelbagai segmen Malaysia.",
    )
    parser.add_argument("--no-ai", action="store_true", help="Langkau model AI dan guna bank kata kunci DB.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    do_follow = bool(args.follow or args.engage) and not args.dry_run
    do_like = bool(args.like or args.engage) and not args.dry_run

    target_follows = max(1, min(40, args.follow_limit)) if do_follow else 0
    target_likes = max(1, min(40, args.like_limit)) if do_like else 0
    like_follow_quota = int(round(target_follows * LIKE_TO_FOLLOW_SHARE)) if (do_follow and do_like) else 0

    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    session_id = f"b22_{now_myt.strftime('%Y%m%d_%H%M%S')}"

    store = MalaysiaDiscoveryStore(DISCOVERY_DB_PATH)
    novelty_guard = B22KeywordNoveltyGuard(store=store, session_id=session_id)
    liked_uris = store.get_liked_uris()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENEMUAN KOMUNITI & PEMINAT MALAYSIA (B22)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Kategori: {args.category} | "
            f"Kolam: {MAX_QUALIFIED_CANDIDATES} | Sasaran: {target_follows} Follow ({like_follow_quota} via Like + "
            f"{max(0, target_follows - like_follow_quota)} Kolam) + {target_likes} Like[/dim]",
            border_style="cyan",
        )
    )

    engine = BlueskyMalaysiaEngine(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    engine.login()

    with console.status("[cyan]Menyegerakkan senarai following semasa untuk perlindungan sifar unfollow/re-follow...[/cyan]"):
        live_follows = engine.fetch_current_following_dids(max_pages=50)
        store.sync_live_follows_into_db(live_follows, now_myt.isoformat())
    known_dids = store.get_known_dids()
    already_followed_set = {d for d, st in known_dids.items() if st == "FOLLOWED"}
    console.print(
        f"[dim]🛡️ Perlindungan Aktif: {len(already_followed_set)} akaun sudah di-follow & "
        f"{len(liked_uris)} pos sudah di-like dikecualikan | Rujukan AI: {AI_SESSION_JSON.name}[/dim]"
    )

    # Pusingan #1: Nisbah 70% AI (8 panggilan mikro x 3-4 kata kunci) + 30% Templat Kurasi
    used_kw_set: Set[str] = set()
    keyword_plan = _build_balanced_keyword_plan(
        store=store,
        novelty_guard=novelty_guard,
        category_filter=args.category,
        total_budget=ROUND1_KEYWORD_BUDGET,
        use_ai=not args.no_ai,
        exclude_keywords=used_kw_set,
        curated_tag="CURATED_MY",
        num_ai_calls=8,
        round_label="ROUND_1",
    )

    ai_cnt_r1 = sum(1 for _, _, s in keyword_plan if s == "AI_QWEN")
    cur_cnt_r1 = len(keyword_plan) - ai_cnt_r1
    kw_summary = ", ".join(f"{k[0]} [{k[2]}]" for k in keyword_plan)
    console.print(
        Panel(
            f"[bold yellow]Kata Kunci Pusingan #1 ({len(keyword_plan)} | AI: {ai_cnt_r1} [{round(ai_cnt_r1*100/max(1,len(keyword_plan)))}%] : "
            f"Templat: {cur_cnt_r1} [{round(cur_cnt_r1*100/max(1,len(keyword_plan)))}%]):[/bold yellow]\n"
            f"[white]{kw_summary}[/white]",
            border_style="yellow",
        )
    )

    with console.status("[bold cyan]Mengimbas hantaran segar (<=45 hari) & sapuan kata tugas teras BM...[/bold cyan]"):
        cand_map, interesting_posts = engine.search_malaysian_posts_and_actors(
            keyword_plan=keyword_plan,
            store=store,
            now_epoch=now_epoch,
        )
        sweep_added = engine.sweep_malay_core_posts(
            candidate_map=cand_map,
            interesting_posts=interesting_posts,
            num_terms=8,
        )
        thread_added = engine.harvest_viral_thread_commenters(
            interesting_posts=interesting_posts,
            candidate_map=cand_map,
            known_dids=known_dids,
            max_threads=8,
        )
        candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)

    console.print(
        f"[cyan]📡 Sapuan Suapan BM & Pengulas Thread: +{sweep_added} penulis BM & +{thread_added} pengulas aktif ditemui.[/cyan]"
    )

    # Pusingan #2 & #3 (4 panggilan mikro AI pada Pusingan #2 + 30% templat)
    for topup_round in (2, 3):
        if len(candidates) >= max(350, target_follows * 14) and len(interesting_posts) >= max(100, target_likes * 4):
            break
        extra_plan = _build_balanced_keyword_plan(
            store=store,
            novelty_guard=novelty_guard,
            category_filter=args.category,
            total_budget=ROUND2_KEYWORD_BUDGET,
            use_ai=(not args.no_ai and topup_round == 2),
            exclude_keywords=used_kw_set,
            curated_tag=f"CURATED_R{topup_round}",
            num_ai_calls=4,
            round_label=f"ROUND_{topup_round}",
        )
        if extra_plan:
            console.print(
                f"[cyan]🔄 Menambah {len(extra_plan)} kata kunci pusingan #{topup_round} "
                f"untuk meluaskan kolam calon aktif Malaysia ({len(candidates)}/{MAX_QUALIFIED_CANDIDATES})...[/cyan]"
            )
            extra_cands, extra_posts = engine.search_malaysian_posts_and_actors(
                keyword_plan=extra_plan,
                store=store,
                now_epoch=now_epoch,
            )
            for k_did, v_info in extra_cands.items():
                if k_did not in cand_map:
                    cand_map[k_did] = v_info
            seen_u = {p["uri"] for p in interesting_posts}
            for ep in extra_posts:
                if ep["uri"] not in seen_u:
                    interesting_posts.append(ep)
                    seen_u.add(ep["uri"])
            candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)

    # Peluasan rangkaian komuniti daripada AKAUN MALAYSIA YANG DISAHKAN ADA POS CERITA BM
    # Jika calon layak masih < 100/400, teruskan gelombang tambahan sehingga mencapai >= 120/400
    used_network_seeds: Set[str] = set()
    for net_wave in range(1, 4):
        if len(candidates) >= MIN_QUALIFIED_POOL_TARGET and net_wave > 1:
            break
        if len(candidates) >= 380:
            break

        db_seed_limit = 10 if net_wave == 1 else 25
        db_my_seed_objs = [
            {"did": d, "handle": "", "profile_blob": ""}
            for d in store.get_verified_malaysian_seed_dids(limit=db_seed_limit)
        ]
        cand_my_seed_objs = [
            c
            for c in candidates
            if c.get("has_verified_malay_post")
            or str(c.get("handle", "")).endswith(".my")
            or int(c.get("my_loc_hits", 0)) >= 1
        ][:12]

        combined_seed_objs = cand_my_seed_objs + db_my_seed_objs
        if not combined_seed_objs:
            break

        seeds_quota = 10 if net_wave == 1 else 12
        pages_per_seed = 2 if net_wave == 1 else 3
        added_net, verified_cnt = engine.harvest_malaysian_network_neighbors(
            seed_candidates=combined_seed_objs,
            candidate_map=cand_map,
            known_dids=known_dids,
            max_verified_seeds=seeds_quota,
            max_pages_per_seed=pages_per_seed,
            used_seed_dids=used_network_seeds,
        )
        if added_net > 0:
            candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)
            console.print(
                f"[cyan]🕸️ Rangkaian Komuniti Malaysia Sah (Gelombang #{net_wave} | {verified_cnt} benih MY): "
                f"+{added_net} calon baharu → Kolam layak kini [bold]{len(candidates)}/{MAX_QUALIFIED_CANDIDATES}[/bold][/cyan]"
            )
        elif verified_cnt == 0:
            break

    for c in candidates:
        store.save_account(c)

    top_view = candidates[:35]
    tbl = Table(
        title=f"Calon Baharu Komuniti & Penulis Bahasa Melayu Malaysia ({len(candidates)}/{MAX_QUALIFIED_CANDIDATES} layak | Paparan Top {len(top_view)})",
        box=box.ROUNDED,
        header_style="bold green",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Handle Bluesky", style="bold cyan")
    tbl.add_column("Nama", style="white")
    tbl.add_column("Segmen Komuniti", style="yellow")
    tbl.add_column("Pengikut", justify="right", style="green")
    tbl.add_column("Pos", justify="right", style="magenta")
    tbl.add_column("Skor", justify="right", style="bold yellow")

    for idx, c in enumerate(top_view, 1):
        cat_short = MALAYSIA_CURATED_CATEGORIES.get(c["category"], {}).get("label", c["category"])[:26]
        tbl.add_row(
            str(idx),
            f"@{c['handle']}",
            c["display_name"],
            cat_short,
            str(c["followers"]),
            str(c["posts"]),
            str(c["score"]),
        )
    console.print(tbl)

    if not (do_follow or do_like):
        _clean_wal(LEDGER_DB_PATH)
        console.print(
            Panel(
                "[bold green]Simulasi Selesai! Untuk jalankan mod organik penuh (25 Follow [15 via Like + 10 Kolam] + 25 Like):[/bold green]\n"
                "[cyan]python3 live-engine-bsky/B22_bsky_malaysia_community_discovery.py --engage --follow-limit 25 --like-limit 25[/cyan]",
                border_style="green",
            )
        )
        return

    # ==========================================================================
    # FASA 1: LIKE POS SEGAR (<= 45 HARI) + FOLLOW AKAUN MALAYSIA AKTIF (SASARAN 15/25)
    # ==========================================================================
    liked_done = 0
    followed_done = 0
    followed_from_likes = 0
    skipped_id_accounts = 0
    skipped_inactive = 0
    skipped_non_my = 0
    checked_author_dids: Set[str] = set()
    liked_authors_this_run: Set[str] = set()

    if do_like and interesting_posts:
        (
            liked_done,
            followed_done,
            followed_from_likes,
            skipped_id_accounts,
            skipped_inactive,
            skipped_non_my,
        ) = _execute_like_and_follow_batch(
            posts_pool=interesting_posts,
            engine=engine,
            store=store,
            already_followed_set=already_followed_set,
            checked_author_dids=checked_author_dids,
            liked_uris=liked_uris,
            liked_authors_this_run=liked_authors_this_run,
            do_like=do_like,
            do_follow=do_follow,
            target_likes=target_likes,
            target_follows=target_follows,
            follow_cap_from_likes=like_follow_quota,
            liked_done=liked_done,
            followed_done=followed_done,
            followed_from_likes=followed_from_likes,
            skipped_id_accounts=skipped_id_accounts,
            skipped_inactive=skipped_inactive,
            skipped_non_my=skipped_non_my,
            delay=args.delay,
            phase_label="FASA 1 (Like & Follow Utama)",
        )

    # ==========================================================================
    # FASA 2: LENGKAPKAN BAKI FOLLOWER DARIPADA KOLAM 400 CALON LAYAK MALAYSIA
    # ==========================================================================
    followed_from_pool = 0
    if do_follow and followed_done < target_follows and candidates:
        remaining_needed = target_follows - followed_done
        console.print(
            f"\n[bold cyan]🤝 FASA 2: Melengkapkan baki {remaining_needed} follower ({followed_done}/{target_follows}) "
            f"daripada kolam {len(candidates)} calon aktif Malaysia...[/bold cyan]"
        )

        for cand in candidates:
            if followed_done >= target_follows:
                break
            if cand["did"] in already_followed_set or cand["did"] in checked_author_dids:
                continue

            checked_author_dids.add(cand["did"])
            is_alive, reason, last_iso, top_uri, top_cid, top_already_liked = engine.verify_account_recent_activity(
                did=cand["did"],
                allow_my_retro_english=bool(cand.get("allow_my_retro_english")),
                profile_blob=str(cand.get("profile_blob") or ""),
                known_malay_post_text=str(cand.get("sample_post") or "") if cand.get("has_verified_malay_post") else "",
            )
            if not is_alive:
                if reason == "ID_ACCOUNT":
                    skipped_id_accounts += 1
                    cand["follow_status"] = "SKIPPED_ID_LIKE_ONLY"
                    console.print(f"  [dim]⏭️ Langkau @{cand['handle']} (akaun Indonesia)[/dim]")
                elif reason in ("FOREIGN_LANG", "NON_MY_PAGE"):
                    skipped_non_my += 1
                    cand["follow_status"] = "SKIPPED_NON_MY"
                    console.print(
                        f"  [dim]⏭️ Langkau @{cand['handle']} (tiada hantaran Bahasa Melayu / identiti MY dalam pos terkini)[/dim]"
                    )
                else:
                    skipped_inactive += 1
                    cand["follow_status"] = "SKIPPED_INACTIVE"
                    console.print(
                        f"  [dim]⏭️ Langkau @{cand['handle']} (akaun tidak aktif >{MAX_INACTIVE_DAYS} hari)[/dim]"
                    )
                cand["last_post_iso"] = last_iso
                store.save_account(cand)
                time.sleep(0.30)
                continue

            try:
                follow_res = engine.follow_user(cand["did"])
                if follow_res == "ALREADY_FOLLOWING":
                    already_followed_set.add(cand["did"])
                    cand["follow_status"] = "FOLLOWED"
                    store.save_account(cand)
                    continue
                if follow_res == "SKIP_SELF":
                    continue

                already_followed_set.add(cand["did"])
                followed_from_pool += 1
                followed_done += 1
                cand["follow_status"] = "FOLLOWED"
                cand["followed_at_iso"] = datetime.now(tz=MYT).isoformat()
                cand["last_post_iso"] = last_iso
                store.save_account(cand)
                console.print(
                    f"  [green]✅ [Follow Kolam {followed_from_pool} | Jumlah {followed_done}/{target_follows}] "
                    f"Follow baharu @{cand['handle']}[/green] "
                    f"[dim]({cand['category']} | Pos: {cand['posts']} | Skor: {cand['score']})[/dim]"
                )

                cand_author_key = str(cand.get("did") or cand.get("handle") or "").lower()
                if (
                    do_like
                    and liked_done < target_likes
                    and cand_author_key not in liked_authors_this_run
                    and top_uri
                    and top_cid
                    and not top_already_liked
                    and top_uri not in liked_uris
                ):
                    time.sleep(1.0)
                    engine.like_post(top_uri, top_cid)
                    liked_uris.add(top_uri)
                    liked_authors_this_run.add(cand_author_key)
                    liked_done += 1
                    store.save_liked_post(
                        post_uri=top_uri,
                        post_cid=top_cid,
                        author_handle=cand["handle"],
                        category=cand["category"],
                        snippet=cand["sample_post"],
                        liked_at_iso=datetime.now(tz=MYT).isoformat(),
                    )
                    console.print(f"     [magenta]❤️ [{liked_done}/{target_likes}] Like pos Melayu terkini @{cand['handle']}[/magenta]")

            except Exception as exc:
                console.print(f"  [red]❌ Gagal follow @{cand['handle']}: {exc}[/red]")
                if "429" in str(exc) or "RateLimit" in str(exc):
                    console.print("[bold red]⚠️ Had kadar Bluesky dicapai. Menghentikan sesi dengan selamat.[/bold red]")
                    break

            time.sleep(max(1.8, args.delay + random.uniform(-0.3, 1.2)))

        # ======================================================================
        # FASA 3: 3x AUTO FOLLOW TOP-UP (LENGKAP DENGAN POST LIKE & FOLLOW)
        # ======================================================================
        for topup_idx in range(1, MAX_TOPUP_ROUNDS + 1):
            if followed_done >= target_follows:
                break
            still_need = target_follows - followed_done
            console.print(
                f"\n[bold cyan]🔄 Auto Follow Top-Up #{topup_idx}/{MAX_TOPUP_ROUNDS}: Mencari baki {still_need} follower "
                f"(Like & Follow Pos Segar + Kolam Baharu)...[/bold cyan]"
            )

            em_plan = _build_balanced_keyword_plan(
                store=store,
                novelty_guard=novelty_guard,
                category_filter=args.category,
                total_budget=16,
                use_ai=(not args.no_ai and topup_idx == 1),
                exclude_keywords=used_kw_set,
                curated_tag=f"TOPUP_R{topup_idx}",
                num_ai_calls=3,
                round_label=f"TOPUP_{topup_idx}",
            )
            if not em_plan:
                break

            em_cands, em_posts = engine.search_malaysian_posts_and_actors(
                keyword_plan=em_plan,
                store=store,
                now_epoch=now_epoch,
            )
            engine.sweep_malay_core_posts(
                candidate_map=em_cands,
                interesting_posts=em_posts,
                num_terms=4,
            )
            engine.harvest_viral_thread_commenters(
                interesting_posts=em_posts,
                candidate_map=em_cands,
                known_dids=known_dids,
                max_threads=5,
            )

            # 1) Jalankan Like & Follow terlebih dahulu pada pos segar yang ditemui dalam pusingan Top-Up ini
            if em_posts and followed_done < target_follows:
                (
                    liked_done,
                    followed_done,
                    followed_from_likes,
                    skipped_id_accounts,
                    skipped_inactive,
                    skipped_non_my,
                ) = _execute_like_and_follow_batch(
                    posts_pool=em_posts,
                    engine=engine,
                    store=store,
                    already_followed_set=already_followed_set,
                    checked_author_dids=checked_author_dids,
                    liked_uris=liked_uris,
                    liked_authors_this_run=liked_authors_this_run,
                    do_like=do_like,
                    do_follow=do_follow,
                    target_likes=target_likes,
                    target_follows=target_follows,
                    follow_cap_from_likes=target_follows,
                    liked_done=liked_done,
                    followed_done=followed_done,
                    followed_from_likes=followed_from_likes,
                    skipped_id_accounts=skipped_id_accounts,
                    skipped_inactive=skipped_inactive,
                    skipped_non_my=skipped_non_my,
                    delay=args.delay,
                    phase_label=f"Top-Up #{topup_idx} (Like & Follow)",
                )

            if followed_done >= target_follows:
                break

            # 2) Lengkapkan lagi daripada baki calon dinilai dalam pusingan Top-Up ini
            known_dids = store.get_known_dids()
            em_evaluated = engine.evaluate_and_filter_accounts(candidate_map=em_cands, known_dids=known_dids)
            for cand in em_evaluated:
                if followed_done >= target_follows:
                    break
                if cand["did"] in already_followed_set or cand["did"] in checked_author_dids:
                    continue
                checked_author_dids.add(cand["did"])
                is_alive, reason, last_iso, top_uri, top_cid, top_already_liked = engine.verify_account_recent_activity(
                    did=cand["did"],
                    allow_my_retro_english=bool(cand.get("allow_my_retro_english")),
                    profile_blob=str(cand.get("profile_blob") or ""),
                    known_malay_post_text=str(cand.get("sample_post") or "") if cand.get("has_verified_malay_post") else "",
                )
                if not is_alive:
                    cand["follow_status"] = (
                        "SKIPPED_ID_LIKE_ONLY"
                        if reason == "ID_ACCOUNT"
                        else ("SKIPPED_NON_MY" if reason in ("FOREIGN_LANG", "NON_MY_PAGE") else "SKIPPED_INACTIVE")
                    )
                    cand["last_post_iso"] = last_iso
                    store.save_account(cand)
                    continue
                try:
                    follow_res = engine.follow_user(cand["did"])
                    if follow_res in ("ALREADY_FOLLOWING", "SKIP_SELF"):
                        already_followed_set.add(cand["did"])
                        continue
                    already_followed_set.add(cand["did"])
                    followed_from_pool += 1
                    followed_done += 1
                    cand["follow_status"] = "FOLLOWED"
                    cand["followed_at_iso"] = datetime.now(tz=MYT).isoformat()
                    cand["last_post_iso"] = last_iso
                    store.save_account(cand)
                    console.print(
                        f"  [green]✅ [Follow Top-Up #{topup_idx} | Jumlah {followed_done}/{target_follows}] "
                        f"Follow baharu @{cand['handle']}[/green] "
                        f"[dim]({cand['category']} | Pos: {cand['posts']} | Skor: {cand['score']})[/dim]"
                    )

                    cand_author_key = str(cand.get("did") or cand.get("handle") or "").lower()
                    if (
                        do_like
                        and liked_done < target_likes
                        and cand_author_key not in liked_authors_this_run
                        and top_uri
                        and top_cid
                        and not top_already_liked
                        and top_uri not in liked_uris
                    ):
                        time.sleep(0.9)
                        engine.like_post(top_uri, top_cid)
                        liked_uris.add(top_uri)
                        liked_authors_this_run.add(cand_author_key)
                        liked_done += 1
                        store.save_liked_post(
                            post_uri=top_uri,
                            post_cid=top_cid,
                            author_handle=cand["handle"],
                            category=cand["category"],
                            snippet=cand["sample_post"],
                            liked_at_iso=datetime.now(tz=MYT).isoformat(),
                        )
                        console.print(f"     [magenta]❤️ [{liked_done}/{target_likes}] Like pos Melayu terkini @{cand['handle']}[/magenta]")
                except Exception as exc:
                    if "429" in str(exc) or "RateLimit" in str(exc):
                        break
                time.sleep(max(1.8, args.delay + random.uniform(-0.3, 1.1)))

    _clean_wal(DISCOVERY_DB_PATH)
    _clean_wal(LEDGER_DB_PATH)

    report = {
        "session_id": session_id,
        "run_at_iso": now_myt.isoformat(),
        "run_env": run_env,
        "category": args.category,
        "max_candidate_pool": MAX_QUALIFIED_CANDIDATES,
        "keywords_used": [k[0] for k in keyword_plan],
        "ai_session_ref_json": str(AI_SESSION_JSON),
        "candidates_found": len(candidates),
        "followed_new_count": followed_done,
        "followed_from_likes_count": followed_from_likes,
        "followed_from_pool_count": followed_from_pool,
        "liked_new_count": liked_done,
        "skipped_id_like_only": skipped_id_accounts,
        "skipped_inactive": skipped_inactive,
        "skipped_non_my": skipped_non_my,
        "db_path": str(DISCOVERY_DB_PATH),
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        f"\n[bold green]🎉 Selesai Sesi B22 ({run_env})![/bold green] "
        f"Follow Baharu: [bold]{followed_done}/{target_follows}[/bold] "
        f"(Dari Like: [bold]{followed_from_likes}[/bold] + Kolam 400: [bold]{followed_from_pool}[/bold]) | "
        f"Like: [bold]{liked_done}/{target_likes}[/bold] | "
        f"Akaun ID (Like Sahaja): [bold]{skipped_id_accounts}[/bold] | "
        f"Tapis Bukan-MY: [bold]{skipped_non_my}[/bold] | "
        f"Tapis Tidak Aktif: [bold]{skipped_inactive}[/bold]"
    )


if __name__ == "__main__":
    main()
