#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENEMUAN KOMUNITI & PEMINAT MALAYSIA (B22)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B22_bsky_malaysia_community_discovery.py
#
# JADUAL & KEUPAYAAN:
# 1. Berjalan automatik 3x seminggu (Isnin, Rabu, Jumaat jam 4:10 pagi MYT) atau
#    secara manual bila-bila masa di terminal WSL.
# 2. Sasaran tepat per larian: Follow 25 akaun aktif baharu Malaysia + Like 25
#    hantaran menarik komuniti Malaysia + 1 Repost organik terpilih.
# 3. Perlindungan Ketat Bahasa & Anti-Ulangan:
#    - Penapis Bahasa Melayu Deterministik (`is_genuine_malay_post`): menyekat
#      aksara/bahasa Vietnam, Portugis/Brazil, Sepanyol, Turki, CJK, Cyrillic &
#      Thai serta mewajibkan kosa kata Bahasa Melayu sebenar sebelum Like/Repost.
#    - Kelonggaran terkawal untuk komuniti retro gaming & konsol handheld
#      (PS2, Anbernic, RG35XX, Miyoo Mini, Retroid, PSP) berbahasa Inggeris
#      yang mempunyai identiti jelas Malaysia.
#    - Semakan 5 pos terkini (`getAuthorFeed`, limit=5) sebelum menekan Follow.
#    - Maksimum 1 Like bagi setiap penulis dalam satu larian.
#    - Nisbah kata kunci tepat: 40% AI (Qwen3.5-4B) : 60% Templat Kurasi Malaysia.
# ==============================================================================

import argparse
import importlib.util
import json
import os
import random
import re
import sqlite3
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
DATA_DIR = PROJECT_ROOT / "data"
TEMP_DIR = PROJECT_ROOT / "temp"

# Satu-satunya fail Baca & Tulis untuk B22 (Sifar konflik Git dengan enjin lain)
DISCOVERY_DB_PATH = DATA_DIR / "ps2_bsky_malaysia_discovery.db"
LAST_REPORT_JSON = TEMP_DIR / "b22_last_discovery_report.json"


def _load_env_local() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and not os.getenv(k):
            os.environ[k] = v


_load_env_local()

MYT = timezone(timedelta(hours=8))

BSKY_PDS_DEFAULT = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_HANDLE = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
BSKY_APP_PASSWORD = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()

MAX_INACTIVE_DAYS = 60  # Tolak akaun yang tidak aktif melebihi 60 hari
MIN_POSTS_REQUIRED = 3  # Tolak akaun kosong / kurang 3 pos

# Nisbah rasmi kata kunci setiap sesi: 40% AI : 60% Templat Kurasi Malaysia
AI_KEYWORD_RATIO = 0.40
ROUND1_KEYWORD_BUDGET = 35   # 14 AI (40%) + 21 Templat (60%)
ROUND2_KEYWORD_BUDGET = 15   # 6 AI (40%) + 9 Templat (60%)
MAX_QUALIFIED_CANDIDATES = 200  # Had kolam calon layak sehingga 200 (Paparan Top 35)

# ==============================================================================
# 1. BANK 380+ KATA KUNCI MALAYSIA (50% KATA KUNCI PENDEK : 50% FRASA | 12 SEGMEN)
# ==============================================================================
MALAYSIA_CURATED_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "AFFILIATE_SHOPEE_PARCEL_MY": {
        "label": "Affiliate Shopee, Lazada & TikTok Shop MY",
        "ai_topic": "affiliate Shopee Malaysia, Lazada, TikTok Shop, link shope.ee, beg kuning, racun shopee, baucar dan ulasan parcel",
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
        "ai_topic": "peniaga kecil Malaysia, bisnes online, jual preloved, bundle Malaysia, dropship, stokis, ready stock dan jualan murah",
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
        "ai_topic": "berita semasa Malaysia, Malaysiakini, Astro Awani, Bernama, Sinar Harian, Berita Harian, Buletin TV3 dan Amanz",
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
        "ai_topic": "politik Malaysia, Parlimen Malaysia, Dewan Rakyat, Kerajaan Madani, pemimpin Malaysia, ekonomi dan ringgit",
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
        "ai_topic": "sukan Malaysia termasuk Harimau Malaya, Liga Super Malaysia, JDT, Selangor FC, badminton negara dan Litar Sepang",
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
        "ai_topic": "cerita rakyat Malaysia, kisah benar, luahan hati, pengalaman kerja, cerita seram dan kisah kelakar warganet Malaysia",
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
        "ai_topic": "bahasa pasar harian rakyat Malaysia seperti gaji masuk, kena sidai, balik kerja, jalan jem, hujan lebat dan sembang santai",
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
        "ai_topic": "makanan dan minuman kegemaran rakyat Malaysia seperti nasi lemak, teh tarik, roti canai, kedai mamak dan pasar malam",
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
        "ai_topic": "bandar dan negeri di Malaysia seperti Kuala Lumpur, Shah Alam, Johor Bahru, Penang, Sabah, Sarawak serta MRT LRT",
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
        "ai_topic": "drama Melayu, lagu Melayu, filem tempatan, muzik rock kapak, zaman sekolah dan kenangan zaman 90an 2000an",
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
        "ai_topic": "komuniti gamer Malaysia, peminat PS2, konsol retro dan retro handheld seperti Anbernic RG35XX, Miyoo Mini dan Retroid",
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
        "ai_topic": "cuaca Malaysia, banjir kilat, teknologi dan kereta tempatan Myvi Proton Saga Perodua Bezza serta motor kapcai",
        "keywords": [
            "myvi", "proton", "perodua", "bezza", "axia",
            "kapcai", "banjir", "puspakom", "roadtax", "gajet",
            "kereta myvi", "proton saga", "perodua bezza", "motor kapcai",
            "kos sara hidup", "harga barang", "subsidi minyak", "banjir kilat",
            "gajet malaysia", "proton x50", "perodua axia", "amaran hujan",
        ],
    },
}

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
    "shopee malaysia", "lazada malaysia", "carousell malaysia",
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
    r"gue|gw|banget|nggak|bgt|rp\s?\d"
    r")\b)",
    re.IGNORECASE,
)


def is_non_malaysian_regional_account(text: str) -> bool:
    """Mengesan akaun berita/politik/wilayah khusus Indonesia supaya senarai Follow fokus Malaysia."""
    if not text:
        return False
    low = text.lower()
    if "malaysia" in low or ".my" in low:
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
    Penapis Bahasa Melayu Malaysia deterministik:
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

    # Buang hashtag semasa mengira kosa kata Melayu supaya hashtag tunggal tidak menipu teks English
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reposted_posts (
                    post_uri TEXT PRIMARY KEY,
                    post_cid TEXT NOT NULL,
                    author_handle TEXT NOT NULL,
                    category TEXT NOT NULL,
                    post_snippet TEXT DEFAULT '',
                    reposted_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kw_used ON keyword_history(times_used ASC, last_used_epoch ASC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_acc_status ON discovered_accounts(follow_status, score DESC)")

            # Semai 224+ kata kunci kurasi baharu tanpa mengganggu sejarah sedia ada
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

            # Buang kata kunci templat lama yang terlalu umum/antarabangsa (seperti 'sabah' / 'anbernic' tunggal)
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

    def get_recent_keywords(self, limit: int = 50) -> List[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT keyword FROM keyword_history WHERE last_used_epoch > 0 ORDER BY last_used_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        finally:
            conn.close()

    def pick_fresh_curated_keywords(
        self,
        category_filter: str,
        count: int = 9,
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
            if category_filter == "auto":
                for kw, cat in subpool:
                    if len(chosen) >= min(2, need):
                        break
                    if cat in ("AFFILIATE_SHOPEE_PARCEL_MY", "PENIAGA_KECIL_BISNES_MY") and (kw, cat) not in chosen:
                        chosen.append((kw, cat))
                        seen_cats.add(cat)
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
        """Menyimpan semua akaun yang sudah diikuti di Bluesky supaya tidak akan difollow semula."""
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

    def get_malaysian_seed_dids(self, limit: int = 10) -> List[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                """
                SELECT did FROM discovered_accounts
                WHERE follow_status = 'FOLLOWED'
                  AND category != 'SYNCED_EXISTING_FOLLOW'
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

    def get_reposted_uris(self) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute("SELECT post_uri FROM reposted_posts").fetchall()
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

    def save_reposted_post(
        self,
        post_uri: str,
        post_cid: str,
        author_handle: str,
        category: str,
        snippet: str,
        reposted_at_iso: str,
    ) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO reposted_posts (
                    post_uri, post_cid, author_handle, category, post_snippet, reposted_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (post_uri, post_cid, author_handle, category, snippet[:200], reposted_at_iso),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 3. PENJANA KATA KUNCI AI (`QWEN3.5-4B` — OTAK MALAYSIA 8 DIMENSI)
# ==============================================================================
def _resolve_gguf_model() -> Tuple[Optional[Path], str, str]:
    f01_path = PROJECT_ROOT / "live-engine-02-F" / "F01_scraper_config.py"
    hf_repo = "unsloth/Qwen3.5-4B-GGUF"
    hf_file = "Qwen3.5-4B-Q4_K_M.gguf"
    if f01_path.exists():
        try:
            spec = importlib.util.spec_from_file_location("F01_scraper_config", str(f01_path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                info = mod.resolve_gguf_paths()
                hf_repo = str(info.get("hf_repo_id") or hf_repo)
                hf_file = str(info.get("hf_model_filename") or hf_file)
                p = Path(info["model_path"])
                if p.exists():
                    return p, hf_repo, hf_file
        except Exception:
            pass

    for search_dir in (PROJECT_ROOT / "models", Path.home() / ".cache" / "huggingface"):
        if search_dir.exists():
            matches = sorted(search_dir.rglob("*Qwen3.5-4B*.gguf"))
            if matches:
                return matches[0], hf_repo, hf_file
    return None, hf_repo, hf_file


def _is_valid_ai_malaysian_keyword(kw: str, cat: str) -> bool:
    """Memastikan kata kunci AI sama ada istilah pendek Malaysia/Affiliate/Retro atau frasa Melayu sah."""
    if not kw or len(kw) < 3 or len(kw) > 34:
        return False
    if has_foreign_script_or_language(kw):
        return False
    words = kw.split()
    if len(words) < 1 or len(words) > 3:
        return False
    has_malay = bool(_RE_MALAY_CORE.search(kw))
    has_my = bool(_RE_MY_LOC_CULTURE.search(kw))
    has_aff = bool(_RE_AFFILIATE_SELLER.search(kw))
    has_retro = bool(_RE_RETRO_GAMING.search(kw))
    return bool(has_malay or has_my or has_aff or has_retro)


def generate_ai_malaysian_keywords(
    recent_keywords: List[str],
    category_filter: str = "auto",
    target_count: int = 6,
) -> List[Tuple[str, str]]:
    """
    Menggunakan model `Qwen3.5-4B` (stateless dengan `llm.reset()`) berpandukan
    8 Dimensi Kehidupan & Bahasa Pasar Malaysia untuk menjana 40% kata kunci segar.
    """
    try:
        from llama_cpp import Llama
    except Exception:
        return []

    local_path, hf_repo, hf_file = _resolve_gguf_model()

    sys_prompt = (
        "Anda ialah pakar carian media sosial rakyat Malaysia. Tugas anda ialah menjana frasa carian "
        "pendek (2 hingga 3 patah perkataan sahaja) dalam Bahasa Melayu Malaysia yang tulen dan hanya ditaip "
        "oleh rakyat Malaysia di media sosial.\n"
        "8 DIMENSI KEHIDUPAN & BAHASA PASAR MALAYSIA:\n"
        "1. Bahasa Pasar: gaji masuk, tengah bulan, kena sidai, balik kerja, jalan jem, hujan lebat, penat kerja\n"
        "2. Makanan & Lepak: nasi lemak, teh tarik, roti canai, kedai mamak, ayam gepuk, pasar malam, kopi ais\n"
        "3. Beli-Belah & Parcel: racun shopee, beg kuning, parcel sampai, abang j&t, pos laju, barang murah\n"
        "4. Negeri & Bandar: kuala lumpur, shah alam, johor bahru, pulau pinang, kota kinabalu, kuching, naik mrt\n"
        "5. Hiburan & Nostalgia: drama melayu, lagu melayu, rock kapak, zaman sekolah, zaman ps2, budak 90an\n"
        "6. Sukan Tempatan: harimau malaya, liga super, beregu lelaki, stadium bukit jalil, jdt menang\n"
        "7. Isu Rakyat & Cuaca: kos sara hidup, harga barang, subsidi minyak, banjir kilat, balik kampung\n"
        "8. Kereta & Gajet: kereta myvi, proton saga, perodua bezza, motor kapcai, internet laju\n\n"
        "CONTOH OUTPUT YANG TEPAT (50% PENDEK 1-2 PERKATAAN + 50% FRASA 2-3 PERKATAAN):\n"
        '[{"category": "AFFILIATE_SHOPEE_PARCEL_MY", "keyword": "racun shopee"}, '
        '{"category": "PENIAGA_KECIL_BISNES_MY", "keyword": "preloved"}, '
        '{"category": "MAKANAN_LEPAK_MY", "keyword": "nasi lemak paru"}, '
        '{"category": "GAMER_RETRO_HANDHELD_MY", "keyword": "ps2"}]\n\n'
        "PERATURAN WAJIB:\n"
        "1. Jawab HANYA dalam format JSON senarai objek seperti contoh di atas.\n"
        "2. Separuh (50%) mestilah kata kunci pendek 1-2 patah perkataan tajam (cth: 'preloved', 'bundle', 'beg kuning', 'myvi', 'mamak') dan separuh lagi frasa 2-3 patah perkataan.\n"
        "3. Utamakan istilah Malaysia, affiliate Shopee/Lazada/TikTok, peniaga kecil, cerita harian dan retro gaming.\n"
        "4. Jangan guna sebarang kata kunci yang ada dalam senarai ELAKKAN."
    )

    try:
        if local_path is not None:
            console.print(f"[cyan]🧠 Menjana {target_count} kata kunci segar Malaysia (40% AI) menggunakan {local_path.name}...[/cyan]")
            llm = Llama(model_path=str(local_path), n_ctx=2048, n_threads=4, n_gpu_layers=0, verbose=False)
        else:
            console.print(f"[cyan]🧠 Memuatkan model AI ({hf_file}) untuk menjana {target_count} kata kunci segar Malaysia...[/cyan]")
            llm = Llama.from_pretrained(repo_id=hf_repo, filename=hf_file, n_ctx=2048, n_threads=4, verbose=False)

        all_cats = list(MALAYSIA_CURATED_CATEGORIES.keys())
        random.shuffle(all_cats)
        avoid_set = {k.lower().strip() for k in recent_keywords}
        results: List[Tuple[str, str]] = []
        batch_idx = 0

        while len(results) < target_count and batch_idx < 3:
            need_now = min(7, target_count - len(results))
            if category_filter != "auto" and category_filter in MALAYSIA_CURATED_CATEGORIES:
                chosen_cats = [category_filter]
            else:
                start_i = (batch_idx * 4) % len(all_cats)
                chosen_cats = (all_cats[start_i:] + all_cats[:start_i])[:4]

            cat_descriptions = "\n".join(
                f"- {c}: {MALAYSIA_CURATED_CATEGORIES[c]['ai_topic']}" for c in chosen_cats
            )
            avoid_str = ", ".join(list(avoid_set)[:45]) if avoid_set else "tiada"
            usr_prompt = (
                f"KATEGORI SASARAN:\n{cat_descriptions}\n\n"
                f"SENARAI FRASA PERLU DIELAKKAN (SUDAH DIGUNA):\n{avoid_str}\n\n"
                f"Jana {need_now + 2} frasa carian Bahasa Melayu Malaysia baharu yang semula jadi:"
            )

            llm.reset()
            resp: Any = llm.create_chat_completion(
                messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
                temperature=0.45,
                top_p=0.85,
                top_k=32,
                repeat_penalty=1.16,
                max_tokens=650,
            )
            raw = str(resp["choices"][0]["message"]["content"] or "")
            raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()

            m = re.search(r"\[.*\]", raw, flags=re.DOTALL)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    for item in parsed:
                        if not isinstance(item, dict):
                            continue
                        kw = re.sub(r"\s+", " ", str(item.get("keyword") or "")).strip().lower()
                        cat = str(item.get("category") or chosen_cats[0]).strip()
                        if cat not in MALAYSIA_CURATED_CATEGORIES:
                            cat = chosen_cats[0]
                        if kw not in avoid_set and _is_valid_ai_malaysian_keyword(kw, cat):
                            avoid_set.add(kw)
                            results.append((kw, cat))
                except Exception:
                    pass
            batch_idx += 1

        return results[:target_count]
    except Exception as exc:
        console.print(f"[yellow]⚠️ Penjanaan AI dilangkau ({exc}), menggunakan bank kata kunci kurasi Malaysia.[/yellow]")
        return []


# ==============================================================================
# 4. KLIEN BLUESKY AT PROTOCOL (SEGERAK FOLLOWS, IMBASAN, LIKE, FOLLOW & REPOST)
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

    def fetch_current_following_dids(self, max_pages: int = 12) -> List[Dict[str, str]]:
        """Mengambil senarai akaun yang sudah diikuti di Bluesky supaya tidak pernah follow semula."""
        follows: List[Dict[str, str]] = []
        cursor: Optional[str] = None
        for _ in range(max_pages):
            params: Dict[str, Any] = {"actor": self.did, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.graph.getFollows",
                    headers=self._headers(),
                    params=params,
                    timeout=20,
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

    def search_malaysian_posts_and_actors(
        self,
        keyword_plan: List[Tuple[str, str, str]],
        store: MalaysiaDiscoveryStore,
        now_epoch: int,
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        candidate_map: Dict[str, Dict[str, Any]] = {}
        interesting_posts: List[Dict[str, Any]] = []
        seen_post_uris: Set[str] = set()

        for kw, cat, src in keyword_plan:
            hits_this_kw = 0
            is_retro_cat = (cat == "GAMER_RETRO_HANDHELD_MY")

            for lang_param, sort_mode in ((None, "latest"), ("ms", "latest")):
                params: Dict[str, Any] = {"q": kw, "limit": 40, "sort": sort_mode}
                if lang_param:
                    params["lang"] = lang_param
                try:
                    r_post = requests.get(
                        f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                        headers=self._headers(),
                        params=params,
                        timeout=20,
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

                            # Penapis ketat: pos mesti Bahasa Melayu sebenar (atau retro gaming Malaysia)
                            post_is_genuine_my = is_genuine_malay_post(
                                txt, allow_my_retro_english=is_retro_cat
                            )
                            if not post_is_genuine_my:
                                continue

                            created_at = str(rec.get("createdAt") or post.get("indexedAt") or "")
                            p_uri = str(post.get("uri") or "")
                            p_cid = str(post.get("cid") or "")
                            langs = [str(l).lower() for l in (rec.get("langs") or [])]
                            like_cnt = int(post.get("likeCount") or 0)
                            repost_cnt = int(post.get("repostCount") or 0)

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
                            already_reposted_live = bool(viewer_p.get("repost"))

                            if (
                                p_uri
                                and p_cid
                                and p_uri not in seen_post_uris
                                and not already_liked_live
                                and len(txt) >= 18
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
                                        "is_ms": ("ms" in langs or lang_param == "ms"),
                                        "engagement": like_cnt + (repost_cnt * 2),
                                        "already_reposted_live": already_reposted_live,
                                    }
                                )
                except Exception:
                    pass

            try:
                r_act = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.actor.searchActors",
                    headers=self._headers(),
                    params={"q": kw, "limit": 5},
                    timeout=20,
                )
                if r_act.status_code == 200:
                    for actor in r_act.json().get("actors") or []:
                        adid = str(actor.get("did") or "")
                        ahandle = str(actor.get("handle") or "")
                        disp = str(actor.get("displayName") or "")
                        desc = str(actor.get("description") or "")
                        if not adid or adid == self.did:
                            continue
                        if has_foreign_script_or_language(f"{ahandle} {disp} {desc}"):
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
            time.sleep(0.25)

        return candidate_map, interesting_posts

    def harvest_malaysian_network_neighbors(
        self,
        seed_dids: List[str],
        candidate_map: Dict[str, Dict[str, Any]],
        known_dids: Dict[str, str],
        max_seeds: int = 5,
    ) -> int:
        """Mengumpul calon aktif Malaysia daripada rantaian pengikut akaun Malaysia yang sah."""
        added = 0
        skip_statuses = {"FOLLOWED", "SKIPPED_NON_MY", "SKIPPED_INACTIVE"}
        for seed in seed_dids[:max_seeds]:
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.graph.getFollowers",
                    headers=self._headers(),
                    params={"actor": seed, "limit": 40},
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                for fol in resp.json().get("followers") or []:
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
                            "latest_post_iso": "",
                            "latest_post_uri": "",
                            "latest_post_cid": "",
                            "sample_post": desc[:180],
                        }
                        added += 1
            except Exception:
                pass
            time.sleep(0.2)
        return added

    def verify_account_recent_activity(
        self,
        did: str,
        allow_my_retro_english: bool = False,
        profile_blob: str = "",
    ) -> Tuple[bool, str, str, str, str, bool]:
        """
        Menyemak 5 hantaran terkini pemilik akaun (`getAuthorFeed`, limit=5) sebelum Follow:
        1. Tolak jika akaun tidak aktif (> 60 hari).
        2. Tolak jika terdapat aksara/bahasa asing (Vietnam, Brazil/PT, Turki, CJK, dll).
        3. Pastikan di halaman profilnya terdapat Bahasa Melayu sebenar (atau komuniti
           retro gaming/handheld Malaysia yang sah).
        4. Kembalikan pos Bahasa Melayu terbaik daripada 5 pos terkini untuk calon Like.
        """
        now_utc = datetime.now(timezone.utc)
        try:
            resp = requests.get(
                f"{self.user_pds}/xrpc/app.bsky.feed.getAuthorFeed",
                headers=self._headers(),
                params={"actor": did, "limit": 5, "filter": "posts_no_replies"},
                timeout=20,
            )
            if resp.status_code != 200:
                return False, "API_ERR", "", "", "", True
            feed = resp.json().get("feed") or []
            if not feed:
                return False, "EMPTY_FEED", "", "", "", True

            top_post = feed[0].get("post") or {}
            top_rec = top_post.get("record") or {}
            latest_created_at = str(top_rec.get("createdAt") or top_post.get("indexedAt") or "")
            age_days = _parse_iso_age_days(latest_created_at, now_utc)
            if age_days is None or age_days > MAX_INACTIVE_DAYS:
                return False, "INACTIVE", latest_created_at, "", "", True

            malay_post_count = 0
            best_like_uri = ""
            best_like_cid = ""
            best_like_already = True
            combined_texts: List[str] = [profile_blob] if profile_blob else []

            for item in feed[:5]:
                p = item.get("post") or {}
                rec = p.get("record") or {}
                txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                if not txt:
                    continue
                if has_foreign_script_or_language(txt) or is_non_malaysian_regional_account(txt):
                    return False, "FOREIGN_LANG", latest_created_at, "", "", True

                combined_texts.append(txt)
                if is_genuine_malay_post(txt, allow_my_retro_english=allow_my_retro_english):
                    malay_post_count += 1
                    viewer_p = p.get("viewer") or {}
                    already_liked = bool(viewer_p.get("like"))
                    if not best_like_uri and not already_liked:
                        best_like_uri = str(p.get("uri") or "")
                        best_like_cid = str(p.get("cid") or "")
                        best_like_already = already_liked

            # Sekurang-kurangnya 1 daripada 5 pos terkini mesti lulus penapis Melayu/MY Retro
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
        skip_statuses = {"FOLLOWED", "SKIPPED_NON_MY", "SKIPPED_INACTIVE"}
        all_dids = [d for d in candidate_map.keys() if known_dids.get(d) not in skip_statuses]
        evaluated: List[Dict[str, Any]] = []
        now_utc = datetime.now(timezone.utc)

        for i in range(0, len(all_dids), 25):
            chunk = all_dids[i : i + 25]
            params: List[Tuple[str, str]] = [("actors", d) for d in chunk]
            try:
                resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.actor.getProfiles",
                    headers=self._headers(),
                    params=params,
                    timeout=25,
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

                # Wajib ada tanda Bahasa Melayu ATAU komuniti retro gaming Malaysia
                is_eligible = (
                    has_verified_post
                    or (malay_word_hits >= 2)
                    or (malay_word_hits >= 1 and my_loc_hits >= 1)
                    or ((is_retro_cat or has_retro_signal) and my_loc_hits >= 1)
                )
                if not is_eligible:
                    continue

                score = 20
                if c_info.get("is_ms_lang"):
                    score += 30
                if has_verified_post:
                    score += 25
                score += min(6, malay_word_hits) * 10
                score += min(4, my_loc_hits) * 14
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
                    # Akaun dari carian profil tanpa bukti pos terkini diletak di bawah akaun aktif
                    score -= 25

                evaluated.append(
                    {
                        "did": did,
                        "handle": handle,
                        "display_name": disp_name[:28],
                        "category": cat,
                        "allow_my_retro_english": bool(is_retro_cat or has_retro_signal),
                        "profile_blob": f"{disp_name} {bio}".strip(),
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
        """Hanya mencipta rekod follow baharu (tiada fungsi unfollow)."""
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers=self._headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.graph.follow",
                "record": {
                    "$type": "app.bsky.graph.follow",
                    "subject": target_did,
                    "createdAt": now_z,
                },
            },
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal follow ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])

    def like_post(self, post_uri: str, post_cid: str) -> str:
        """Hanya mencipta rekod like baharu (tiada fungsi unlike)."""
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers=self._headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.like",
                "record": {
                    "$type": "app.bsky.feed.like",
                    "subject": {"uri": post_uri, "cid": post_cid},
                    "createdAt": now_z,
                },
            },
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal like ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])

    def repost_post(self, post_uri: str, post_cid: str) -> str:
        """Mencipta 1 repost organik pada hantaran tempatan menarik (tiada fungsi unrepost)."""
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers=self._headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.repost",
                "record": {
                    "$type": "app.bsky.feed.repost",
                    "subject": {"uri": post_uri, "cid": post_cid},
                    "createdAt": now_z,
                },
            },
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal repost ({resp.status_code}): {json.dumps(data)}")
        return str(data["uri"])


# ==============================================================================
# 5. ORKESTRATOR UTAMA CLI (`B22`)
# ==============================================================================
def _build_balanced_keyword_plan(
    store: MalaysiaDiscoveryStore,
    recent_kws: List[str],
    category_filter: str,
    total_budget: int,
    use_ai: bool,
    exclude_keywords: Optional[Set[str]] = None,
    curated_tag: str = "CURATED_MY",
) -> List[Tuple[str, str, str]]:
    """Membina pelan kata kunci dengan nisbah tepat 40% AI : 60% Templat Kurasi Malaysia."""
    excl = set(exclude_keywords or set())
    plan: List[Tuple[str, str, str]] = []

    ai_target = round(total_budget * AI_KEYWORD_RATIO) if use_ai else 0
    if ai_target > 0:
        ai_kws = generate_ai_malaysian_keywords(
            recent_keywords=list(set(recent_kws) | excl),
            category_filter=category_filter,
            target_count=ai_target,
        )
        for kw, cat in ai_kws:
            if kw not in excl:
                excl.add(kw)
                plan.append((kw, cat, "AI_QWEN"))

    curated_target = max(1, total_budget - len(plan))
    curated_kws = store.pick_fresh_curated_keywords(
        category_filter=category_filter,
        count=curated_target,
        exclude_keywords=excl,
    )
    for kw, cat in curated_kws:
        excl.add(kw)
        plan.append((kw, cat, curated_tag))

    return plan


def main() -> None:
    parser = argparse.ArgumentParser(
        description="B22: Enjin Penemuan Komuniti, Pembeli & Tokoh Malaysia di Bluesky"
    )
    parser.add_argument("--dry-run", action="store_true", help="Imbas & tapis calon sahaja tanpa follow/like.")
    parser.add_argument("--follow", action="store_true", help="Follow calon aktif baharu Malaysia yang ditemui.")
    parser.add_argument("--like", action="store_true", help="Like hantaran menarik rakyat Malaysia secara organik.")
    parser.add_argument("--engage", action="store_true", help="Aktifkan kedua-dua --follow dan --like sekali gus.")
    parser.add_argument("--follow-limit", type=int, default=25, help="Had tepat akaun baharu di-follow per run (lalai: 25).")
    parser.add_argument("--like-limit", type=int, default=25, help="Had tepat pos di-like per run (lalai: 25).")
    parser.add_argument("--delay", type=float, default=3.2, help="Jeda purata (saat) antara tindakan organik.")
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

    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    store = MalaysiaDiscoveryStore(DISCOVERY_DB_PATH)
    recent_kws = store.get_recent_keywords(limit=80)
    liked_uris = store.get_liked_uris()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENEMUAN KOMUNITI & PEMINAT MALAYSIA (B22)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Kategori: {args.category} | "
            f"Sasaran: {target_follows} Follow Baharu + {target_likes} Like (Max 1/Penulis)[/dim]",
            border_style="cyan",
        )
    )

    engine = BlueskyMalaysiaEngine(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    engine.login()

    # Segerakkan senarai akaun yang sudah diikuti di Bluesky supaya 0% risiko re-follow
    with console.status("[cyan]Menyegerakkan senarai following semasa untuk elak ulangan...[/cyan]"):
        live_follows = engine.fetch_current_following_dids(max_pages=20)
        store.sync_live_follows_into_db(live_follows, now_myt.isoformat())
    known_dids = store.get_known_dids()
    already_followed_set = {d for d, st in known_dids.items() if st == "FOLLOWED"}
    console.print(
        f"[dim]🛡️ Perlindungan Aktif: {len(already_followed_set)} akaun sudah di-follow & "
        f"{len(liked_uris)} pos sudah di-like dikecualikan.[/dim]"
    )

    # Pusingan #1: Nisbah 40% AI : 60% Templat Kurasi Malaysia (15 kata kunci = 6 AI + 9 Templat)
    used_kw_set: Set[str] = set()
    keyword_plan = _build_balanced_keyword_plan(
        store=store,
        recent_kws=recent_kws,
        category_filter=args.category,
        total_budget=ROUND1_KEYWORD_BUDGET,
        use_ai=not args.no_ai,
        exclude_keywords=used_kw_set,
        curated_tag="CURATED_MY",
    )
    for k, _, _ in keyword_plan:
        used_kw_set.add(k)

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

    with console.status("[bold cyan]Mengimbas & menapis hantaran Bahasa Melayu Malaysia di Bluesky...[/bold cyan]"):
        cand_map, interesting_posts = engine.search_malaysian_posts_and_actors(
            keyword_plan=keyword_plan,
            store=store,
            now_epoch=now_epoch,
        )
        candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)

    # Pusingan #2 & #3 (Auto Top-Up + Rangkaian Komuniti Malaysia) supaya calon layak mencukupi
    for topup_round in (2, 3):
        if len(candidates) >= max(130, target_follows * 5) and len(interesting_posts) >= max(60, target_likes * 2):
            break
        extra_plan = _build_balanced_keyword_plan(
            store=store,
            recent_kws=recent_kws,
            category_filter=args.category,
            total_budget=ROUND2_KEYWORD_BUDGET,
            use_ai=(not args.no_ai and topup_round == 2),
            exclude_keywords=used_kw_set,
            curated_tag=f"CURATED_R{topup_round}",
        )
        if extra_plan:
            for k, _, _ in extra_plan:
                used_kw_set.add(k)
            console.print(
                f"[cyan]🔄 Menambah {len(extra_plan)} kata kunci pusingan #{topup_round} "
                f"untuk meluaskan kolam calon aktif Malaysia...[/cyan]"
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

    # Kumpul pengikut aktif daripada calon berprofil Malaysia paling kukuh jika kolam masih < 140
    if len(candidates) < 140 and candidates:
        seed_dids = [c["did"] for c in candidates[:6]]
        added_net = engine.harvest_malaysian_network_neighbors(
            seed_dids=seed_dids,
            candidate_map=cand_map,
            known_dids=known_dids,
            max_seeds=5,
        )
        if added_net > 0:
            console.print(f"[cyan]🕸️ Rangkaian Komuniti Malaysia: +{added_net} calon baharu ditemui daripada pengikut akaun tempatan.[/cyan]")
            candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)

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
        console.print(
            Panel(
                "[bold green]Simulasi Selesai! Untuk jalankan mod organik penuh (25 Follow + 25 Like Bahasa Melayu):[/bold green]\n"
                "[cyan]python3 live-engine-bsky/B22_bsky_malaysia_community_discovery.py --engage --follow-limit 25 --like-limit 25[/cyan]",
                border_style="green",
            )
        )
        return

    # 1. Pelaksanaan Like Organik (100% Bahasa Melayu / Retro MY, Maksimum 1 Like per Penulis)
    liked_done = 0
    liked_authors_this_run: Set[str] = set()

    if do_like and interesting_posts:
        fresh_posts = [p for p in interesting_posts if p["uri"] not in liked_uris]
        random.shuffle(fresh_posts)
        fresh_posts.sort(
            key=lambda x: (
                2 if (x.get("category") in ("AFFILIATE_SHOPEE_PARCEL_MY", "PENIAGA_KECIL_BISNES_MY") or _RE_AFFILIATE_SELLER.search(x.get("text", ""))) else 0
            ) + (1 if x.get("is_ms") else 0),
            reverse=True,
        )

        like_targets: List[Dict[str, Any]] = []
        for p in fresh_posts:
            if len(like_targets) >= target_likes:
                break
            author_key = str(p.get("author_did") or p.get("author_handle") or "").lower()
            if not author_key or author_key in liked_authors_this_run:
                continue
            is_retro_p = (p.get("category") == "GAMER_RETRO_HANDHELD_MY")
            if not is_genuine_malay_post(p.get("text", ""), allow_my_retro_english=is_retro_p):
                continue
            liked_authors_this_run.add(author_key)
            like_targets.append(p)

        console.print(
            f"\n[bold cyan]❤️ Menyukai {len(like_targets)} hantaran Bahasa Melayu Malaysia "
            f"(Max 1 Like/Penulis & Anti-Unlike Aktif)...[/bold cyan]"
        )
        for idx, p in enumerate(like_targets, 1):
            if p["uri"] in liked_uris:
                continue
            try:
                engine.like_post(p["uri"], p["cid"])
                liked_uris.add(p["uri"])
                liked_done += 1
                store.save_liked_post(
                    post_uri=p["uri"],
                    post_cid=p["cid"],
                    author_handle=p["author_handle"],
                    category=p["category"],
                    snippet=p["text"],
                    liked_at_iso=datetime.now(tz=MYT).isoformat(),
                )
                console.print(
                    f"  [magenta]❤️ [{liked_done}/{target_likes}] Like pos @{p['author_handle']}:[/magenta] "
                    f"[dim]{p['text'][:72]}...[/dim]"
                )
            except Exception as exc:
                console.print(f"  [yellow]⚠️ Langkau like pos @{p['author_handle']}: {exc}[/yellow]")
                if "429" in str(exc) or "RateLimit" in str(exc):
                    break

            if idx < len(like_targets):
                time.sleep(max(2.0, args.delay + random.uniform(-0.5, 1.5)))


    # 2. Pelaksanaan Follow Organik (Semak 5 pos terkini dahulu sebelum Follow)
    followed_done = 0
    skipped_inactive = 0
    skipped_non_my = 0
    if do_follow and candidates:
        console.print(
            f"\n[bold cyan]🤝 Menyemak 5 pos terkini & mengikuti {target_follows} akaun Malaysia aktif...[/bold cyan]"
        )

        for cand in candidates:
            if followed_done >= target_follows:
                break
            if cand["did"] in already_followed_set:
                continue

            is_alive, reason, last_iso, top_uri, top_cid, top_already_liked = engine.verify_account_recent_activity(
                did=cand["did"],
                allow_my_retro_english=bool(cand.get("allow_my_retro_english")),
                profile_blob=str(cand.get("profile_blob") or ""),
            )
            if not is_alive:
                if reason in ("FOREIGN_LANG", "NON_MY_PAGE"):
                    skipped_non_my += 1
                    cand["follow_status"] = "SKIPPED_NON_MY"
                    console.print(
                        f"  [dim]⏭️ Langkau @{cand['handle']} (tiada hantaran Bahasa Melayu / identiti MY dalam 5 pos terkini)[/dim]"
                    )
                else:
                    skipped_inactive += 1
                    cand["follow_status"] = "SKIPPED_INACTIVE"
                    console.print(
                        f"  [dim]⏭️ Langkau @{cand['handle']} (akaun tidak aktif >{MAX_INACTIVE_DAYS} hari)[/dim]"
                    )
                cand["last_post_iso"] = last_iso
                store.save_account(cand)
                time.sleep(0.45)
                continue

            try:
                engine.follow_user(cand["did"])
                already_followed_set.add(cand["did"])
                followed_done += 1
                cand["follow_status"] = "FOLLOWED"
                cand["followed_at_iso"] = datetime.now(tz=MYT).isoformat()
                cand["last_post_iso"] = last_iso
                store.save_account(cand)
                console.print(
                    f"  [green]✅ [{followed_done}/{target_follows}] Follow baharu @{cand['handle']}[/green] "
                    f"[dim]({cand['category']} | Pos: {cand['posts']} | Skor: {cand['score']})[/dim]"
                )

                # Jika kuota like masih belum cukup 25 & penulis ini belum di-like, like pos Melayu terkininya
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
                    time.sleep(1.4)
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

            time.sleep(max(2.2, args.delay + random.uniform(-0.5, 1.8)))

        emergency_round = 0
        while followed_done < target_follows and emergency_round < 2:
            emergency_round += 1
            still_need = target_follows - followed_done
            console.print(
                f"\n[cyan]🔄 Auto Follow Top-Up #{emergency_round}: Mencari baki {still_need} akaun aktif Malaysia "
                f"menggunakan kata kunci pendek terkini...[/cyan]"
            )
            em_kws = store.pick_fresh_curated_keywords(
                category_filter=args.category,
                count=12,
                exclude_keywords=used_kw_set,
            )
            if not em_kws:
                break
            em_plan = [(kw, cat, f"EMERGENCY_R{emergency_round}") for kw, cat in em_kws]
            for kw, _, _ in em_plan:
                used_kw_set.add(kw)

            em_cands, _ = engine.search_malaysian_posts_and_actors(
                keyword_plan=em_plan,
                store=store,
                now_epoch=now_epoch,
            )
            known_dids = store.get_known_dids()
            em_evaluated = engine.evaluate_and_filter_accounts(candidate_map=em_cands, known_dids=known_dids)
            for cand in em_evaluated:
                if followed_done >= target_follows:
                    break
                if cand["did"] in already_followed_set:
                    continue
                is_alive, reason, last_iso, top_uri, top_cid, top_already_liked = engine.verify_account_recent_activity(
                    did=cand["did"],
                    allow_my_retro_english=bool(cand.get("allow_my_retro_english")),
                    profile_blob=str(cand.get("profile_blob") or ""),
                )
                if not is_alive:
                    cand["follow_status"] = "SKIPPED_NON_MY" if reason in ("FOREIGN_LANG", "NON_MY_PAGE") else "SKIPPED_INACTIVE"
                    cand["last_post_iso"] = last_iso
                    store.save_account(cand)
                    continue
                try:
                    engine.follow_user(cand["did"])
                    already_followed_set.add(cand["did"])
                    followed_done += 1
                    cand["follow_status"] = "FOLLOWED"
                    cand["followed_at_iso"] = datetime.now(tz=MYT).isoformat()
                    cand["last_post_iso"] = last_iso
                    store.save_account(cand)
                    console.print(
                        f"  [green]✅ [{followed_done}/{target_follows}] Follow baharu @{cand['handle']}[/green] "
                        f"[dim]({cand['category']} | Pos: {cand['posts']} | Skor: {cand['score']})[/dim]"
                    )
                except Exception as exc:
                    if "429" in str(exc) or "RateLimit" in str(exc):
                        break
                time.sleep(max(2.2, args.delay + random.uniform(-0.5, 1.5)))

    report = {
        "run_at_iso": now_myt.isoformat(),
        "run_env": run_env,
        "category": args.category,
        "keywords_used": [k[0] for k in keyword_plan],
        "candidates_found": len(candidates),
        "followed_new_count": followed_done,
        "liked_new_count": liked_done,
        "skipped_inactive": skipped_inactive,
        "skipped_non_my": skipped_non_my,
        "db_path": str(DISCOVERY_DB_PATH),
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        f"\n[bold green]🎉 Selesai Sesi B22 ({run_env})![/bold green] "
        f"Follow Baharu: [bold]{followed_done}/{target_follows}[/bold] | "
        f"Like Bahasa Melayu: [bold]{liked_done}/{target_likes}[/bold] | "
        f"Tapis Bukan-MY: [bold]{skipped_non_my}[/bold] | "
        f"Tapis Tidak Aktif: [bold]{skipped_inactive}[/bold]"
    )


if __name__ == "__main__":
    main()
