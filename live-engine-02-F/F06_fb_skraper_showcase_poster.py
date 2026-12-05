#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENERBITAN 2-POST KATALOG SKRAPER FB (F06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F06_fb_skraper_showcase_poster.py
#
# ALIRAN PENERBITAN 2 HANTARAN BERASINGAN DI FACEBOOK PAGE:
# 1. POST PERTAMA (Album 2 Foto: Box 2D + Screenshot):
#    - Kapsyen AI #1 (Stateless, 450–850 aksara Bahasa Melayu Malaysia)
#      berpandukan sinopsis rasmi + interaksi pembaca di akhir ayat.
#    - 1 Komen Sahaja (Tanpa foto/video): Templat promosi bergilir + pautan
#      produk sebenar daripada `data/ps2_shopee_products.db`.
# 2. POST KEDUA (Video Gameplay MP4 Sahaja):
#    - Kapsyen AI #2 (Stateless, 240–420 aksara): Ayat sambungan daripada Post #1
#      yang memperkenalkan klip video gameplay permainan tersebut.
#    - 1 Komen Interaksi Selamat (Fail-safe, tanpa media/link): Soalan sembang
#      santai untuk memancing komen tanpa risiko ralat pemprosesan video FB.
# ==============================================================================

import argparse
import importlib.util
import io
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from llama_cpp import Llama
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))


def _load_local_module(mod_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


fcfg = _load_local_module("F01_scraper_config", CURRENT_DIR / "F01_scraper_config.py")
f02 = _load_local_module("F02_scraper_b2_proxy_client", CURRENT_DIR / "F02_scraper_b2_proxy_client.py")
f03 = _load_local_module("F03_scraper_redis_sharded", CURRENT_DIR / "F03_scraper_redis_sharded.py")
f04 = _load_local_module("F04_scraper_vector_sharded", CURRENT_DIR / "F04_scraper_vector_sharded.py")

try:
    t03: Any = _load_local_module("T03_threads_bm_language_guard", PROJECT_ROOT / "live-engine-threads" / "T03_threads_bm_language_guard.py")
except Exception:
    t03 = None

ps2art_b2_proxy = f02.ps2art_b2_proxy
ps2art_redis = f03.ps2art_redis
ps2art_vector = f04.ps2art_vector

MYT = timezone(timedelta(hours=8))

SKRAPER_DB_PATH: Path = fcfg.DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = fcfg.DATA_DIR / "ps2_shopee_products.db"

MIN_POST1_CHARS = 450
MAX_POST1_CHARS = 850
MIN_POST2_CHARS = 220
MAX_POST2_CHARS = 450
FB_MAX_TOKENS = 2500

# ==============================================================================
# 1. EMPAT MOD PENALAAN AI TERPILIH (BERGILIR-GILIR SECARA ADIL)
# ==============================================================================
AI_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "name": "Mod 1 :: Fakta Sinopsis Ketat",
        "temperature": 0.30,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style_prompt": (
            "Gaya penceritaan berfakta, jelas, dan tersusun dalam Bahasa Melayu Malaysia yang santai. "
            "Huraikan jalan cerita utama, watak, dan tarikan permainan ini berpandukan 100% sinopsis "
            "rasmi tanpa menambah maklumat rekaan. Akhiri perenggan terakhir dengan satu ayat soalan "
            "ringkas yang mengajak pembaca berkongsi kenangan mereka."
        ),
    },
    {
        "code": "M2_ULASAN_KOLEKTOR",
        "name": "Mod 2 :: Ulasan Kolektor Retro",
        "temperature": 0.38,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_prompt": (
            "Gaya ulasan santai seorang pengumpul khazanah PlayStation 2 di Malaysia. "
            "Sentuh tahun terbitan, pembangun/penerbit, genre, serta inti pati cerita permainan "
            "berdasarkan sinopsis rasmi dengan nada menghargai nostalgia. Tutup kapsyen dengan "
            "satu pertanyaan mesra kepada komuniti berkaitan pengalaman bermain tajuk ini."
        ),
    },
    {
        "code": "M3_PLOT_SINEMATIK",
        "name": "Mod 3 :: Hook Sinematik & Plot Utama",
        "temperature": 0.45,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style_prompt": (
            "Gaya penceritaan kemas yang memikat perhatian sejak ayat pertama. "
            "Gambarkan konflik utama atau misi mendebarkan permainan ini mengikut fakta sinopsis asal "
            "dalam Bahasa Melayu Malaysia semula jadi, dan akhiri dengan ajakan bersembang di ruangan komen."
        ),
    },
    {
        "code": "M4_NOSTALGIA_EKSPRESIF",
        "name": "Mod 4 :: Ekspresif & Mesra Ruang Tamu",
        "temperature": 0.52,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style_prompt": (
            "Gaya bercerita yang mesra dan menggamit memori lepak main PS2 bersama kawan atau "
            "adik-beradik di ruang tamu era 2000-an. Terangkan keunikan plot dan gameplay permainan ini "
            "berpandukan sinopsis rasmi, kemudian tutup dengan soalan santai untuk pembaca."
        ),
    },
]

# ==============================================================================
# 2. LIMA PULUH (50) VARIASI TEMPLAT KOMEN PRODUK SHOPEE (POST #1 SAHAJA)
# ==============================================================================
SHOPEE_COMMENT_TEMPLATES_50: List[Dict[str, str]] = [
    {
        "id": "SHP_T01",
        "text": (
            "🎮 Rindu nak layan semula game {title} atau koleksi klasik PS2 kat rumah tanpa pening kepala CD calar? "
            "Boleh tengok pakej {product_name} ({game_hint}) kat Shopee ni geng:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T02",
        "text": (
            "🕹️ Konsol PS2 lama kat rumah masih elok tapi disk dah susah nak baca? Boleh terus guna "
            "{product_name} ({game_hint}) siap isi game pilihan macam {title}:\n"
"\n"
            "🔥 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T03",
        "text": (
            "💾 Nak simpan progress misi {title} dengan selamat dan main terus melalui USB? Semak pilihan "
            "{product_name} ({game_hint}) di kedai Shopee kami:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T04",
        "text": (
            "🛒 Bagi peminat genre {genre}, memang puas hati kalau dapat layan balik {title} kat TV ruang tamu. "
            "Usha pakej {product_name} ({game_hint}) di sini:\n"
"\n"
            "✨ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T05",
        "text": (
            "🔥 Hujung minggu ni kalau nak mengimbau kenangan zaman 2000-an dengan {title}, kami ada sediakan "
            "{product_name} ({game_hint}) siap uji sebelum pos:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T06",
        "text": (
            "⚡ Tak perlu susah payah cari CD lama lagi—cucuk je terus boleh layan koleksi klasik termasuk {title}. "
            "Tengok butiran {product_name} kat sini:\n"
"\n"
            "🎮 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T07",
        "text": (
            "🕹️ Khas untuk geng PS2 Fat & Slim yang nak hidupkan semula konsol lama kat rumah untuk main {title}! "
            "Klik pautan {product_name} ({game_hint}) di bawah:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T08",
        "text": (
            "✨ Ramai tanya kat mana nak dapat set game PS2 macam {title} yang terus Plug & Play. "
            "Boleh semak {product_name} ({game_hint}) di Shopee rasmi kami:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T09",
        "text": (
            "🎮 Simpan nostalgia PS2 anda elok-elok! Untuk yang nak tambah koleksi game retro seperti {title}, "
            "boleh pilih pakej {product_name} di sini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T10",
        "text": (
            "🔥 Layan {title} memang makan berjam-jam nak habiskan setiap misi. Pastikan konsol korang lengkap dengan "
            "{product_name} ({game_hint}) dari kedai kami:\n"
"\n"
            "💾 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T11",
        "text": (
            "🏆 Untuk geng PS2 Malaysia yang masih simpan konsol legenda dalam almari—boleh tambah tajuk {title} "
            "melalui {product_name} ({game_hint}) kat sini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T12",
        "text": (
            "📀 Laser PS2 dah lemah nak baca cakera? Tukar ke sistem USB yang lebih lancar untuk layan {title} "
            "dengan {product_name} ({game_hint}):\n"
"\n"
            "⚡ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T13",
        "text": (
            "🛒 Nak imbau semula kenangan zaman sekolah dulu dengan {title}? Jom tengok pilihan "
            "{product_name} ({game_hint}) di kedai Shopee kami:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T14",
        "text": (
            "🛡️ Setiap unit {product_name} kami uji satu per satu supaya anda tinggal cucuk dan terus main "
            "tajuk klasik seperti {title}. Semak di sini:\n"
"\n"
            "🕹️ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T15",
        "text": (
            "🎯 Dari game aksi sampai ke sukan dan pengembaraan macam {title}, semuanya boleh disusun dalam "
            "{product_name} ({game_hint}) mengikut pilihan anda:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T16",
        "text": (
            "⚡ Jangan biarkan PS2 lama tersadai berhabuk kat rumah! Hidupkan semula untuk layan {title} "
            "menggunakan {product_name} ({game_hint}) kat sini:\n"
"\n"
            "🔥 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T17",
        "text": (
            "📺 Bila tengok balik paparan {title} ni memang rasa nak pasang semula PS2 malam ni! "
            "Kalau perlukan {product_name}, boleh terus klik pautan ini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T18",
        "text": (
            "🌟 Koleksi era PlayStation 2 termasuk {title} sedia untuk dibawa pulang dengan "
            "{product_name} ({game_hint}). Semak senarai penuh di Shopee:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T19",
        "text": (
            "🚀 Dah penat tiup CD PS2 tapi masih sangkut kat skrin loading? Jom beralih ke {product_name} "
            "({game_hint}) untuk layan {title} dengan tenang:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T20",
        "text": (
            "👾 Geng retro 30-an & 40-an! Jom hidupkan balik bunyi boot ikonik PS2 kat TV ruang tamu dengan {title}. "
            "Usha pakej {product_name} di sini:\n"
"\n"
            "🎮 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T21",
        "text": (
            "💡 Tip mudah dari min: main {title} terus melalui USB supaya lens PS2 tak cepat rosak! "
            "Tengok pilihan {product_name} ({game_hint}) kat Shopee:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T22",
        "text": (
            "🎉 Nak layan {title} beramai-ramai dengan adik-beradik atau anak-anak cuti nanti? "
            "Sediakan siap-siap {product_name} ({game_hint}) kat sini:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T23",
        "text": (
            "🔧 Tak kira konsol PS2 Fat atau Slim kat rumah, kami ada set {product_name} ({game_hint}) "
            "yang serasi untuk main {title}. Klik sini geng:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T24",
        "text": (
            "📲 Boleh pilih sendiri senarai tajuk game PS2 kegemaran korang termasuk {title}! "
            "Tekan pautan {product_name} ({game_hint}) di bawah:\n"
"\n"
            "🔥 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T25",
        "text": (
            "🏁 Jangan tunggu lama-lama kalau dah teringin nak habiskan misi {title}! "
            "Dapatkan {product_name} ({game_hint}) terus dari kedai Shopee kami:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T26",
        "text": (
            "💎 Khazanah game {genre} terbaik zaman PlayStation 2 macam {title} memang rugi kalau tak simpan. "
            "Semak pakej {product_name} di sini:\n"
"\n"
            "✨ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T27",
        "text": (
            "🕹️ Nak pasang balik DualShock 2 dan layan {title} sampai pagi macam zaman bujang dulu? "
            "Klik sini untuk tengok {product_name} ({game_hint}):\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T28",
        "text": (
            "📦 Penghantaran pantas dari Malaysia & dibungkus kemas dengan bubble wrap! "
            "Order {product_name} ({game_hint}) siap game {title} kat sini:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T29",
        "text": (
            "🎮 Masih tercari-cari kat mana nak beli game PS2 macam {title} dalam bentuk pendrive atau hardisk? "
            "Terus klik {product_name} di bawah:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T30",
        "text": (
            "⚡ Jimat masa & jimat duit! Satu {product_name} ({game_hint}) dah cukup untuk muatkan {title} "
            "bersama puluhan tajuk popular lain:\n"
"\n"
            "🔥 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T31",
        "text": (
            "💾 Risau save data {title} hilang tengah jalan? Lengkapkan set PS2 anda dengan "
            "{product_name} ({game_hint}) yang diuji stabil:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T32",
        "text": (
            "🌟 Buat kejutan untuk suami, abang, atau member kaki game PS2 dengan menghadiahkan {title}! "
            "Tengok {product_name} ({game_hint}) di Shopee:\n"
"\n"
            "🎁 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T33",
        "text": (
            "🕹️ Tak payah pening kepala setting rumit—terima barang terus cucuk kat port USB PS2 dan main {title}! "
            "Semak {product_name} di sini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T34",
        "text": (
            "🔥 Antara tajuk paling ramai peminat {genre} minta masukkan dalam pendrive ialah {title}! "
            "Korang pun boleh tempah {product_name} ({game_hint}) kat sini:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T35",
        "text": (
            "🎯 Nak kumpul balik semua siri legenda PlayStation 2 termasuk {title}? "
            "Pilih kapasiti {product_name} ({game_hint}) ikut bajet anda:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T36",
        "text": (
            "📺 Hidupkan suasana kedai game zaman 2000-an terus di ruang tamu rumah anda dengan {title}! "
            "Klik {product_name} ({game_hint}) di bawah:\n"
"\n"
            "🎮 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T37",
        "text": (
            "🛡️ Kami hanya guna storan berkualiti tinggi supaya loading {title} di PS2 lancar tanpa sangkut. "
            "Lihat pakej {product_name} di sini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T38",
        "text": (
            "🚀 Dari PS2 Fat tebal sampai ke PS2 Slim nipis, semua boleh layan {title} dengan set yang tepat! "
            "Semak {product_name} ({game_hint}) kat Shopee:\n"
"\n"
            "⚡ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T39",
        "text": (
            "🎮 Dulu kena sewa kat kedai game sejam dua je, sekarang boleh main {title} puas-puas kat rumah! "
            "Dapatkan {product_name} ({game_hint}) di sini:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T40",
        "text": (
            "✨ Nak tahu berapa banyak game PS2 boleh muat sekali dengan {title}? "
            "Klik pautan {product_name} ({game_hint}) untuk tengok senarai penuh:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T41",
        "text": (
            "🕹️ Jangan simpan PS2 kesayangan dalam kotak lama-lama! Keluarkan balik dan layan {title} "
            "guna {product_name} ({game_hint}):\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T42",
        "text": (
            "🔥 Mood retro dah sampai bila tengok gambar {title} ni! Jom tambah koleksi game PS2 korang "
            "dengan {product_name} ({game_hint}) kat sini:\n"
"\n"
            "🎮 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T43",
        "text": (
            "💾 Lengkapkan setup PlayStation 2 kat rumah dengan {product_name} ({game_hint})—senang nak "
            "layan {title} bila-bila masa tanpa cakera:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T44",
        "text": (
            "🏆 Pilihan nombor satu peminat konsol klasik Malaysia! Tempah {product_name} ({game_hint}) "
            "siap masukkan {title} di Shopee kami:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T45",
        "text": (
            "🎯 Tak jumpa CD {title} kat kedai biasa? Jangan risau, kami boleh masukkan terus dalam "
            "{product_name} ({game_hint}) untuk anda:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T46",
        "text": (
            "⚡ Plug, Play & terus layan nostalgia {title}! Semak stok terkini {product_name} ({game_hint}) "
            "di kedai Shopee rasmi kami:\n"
"\n"
            "🔥 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T47",
        "text": (
            "🕹️ Sambil-sambil imbau kenangan {title}, jom tengok pakej {product_name} ({game_hint}) "
            "yang sedia dihantar terus ke pintu rumah anda:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T48",
        "text": (
            "🎮 Satu pendrive penuh dengan memori zaman sekolah! Masukkan {title} dalam senarai tempahan "
            "{product_name} ({game_hint}) anda kat sini:\n"
"\n"
            "✨ {shopee_url}"
        ),
    },
    {
        "id": "SHP_T49",
        "text": (
            "📺 Lagi syok layan {title} bila semua game tersusun kemas dalam menu OPL! "
            "Dapatkan {product_name} ({game_hint}) di Shopee sekarang:\n"
"\n"
            "👉 {shopee_url}"
        ),
    },
    {
        "id": "SHP_T50",
        "text": (
            "🚀 Klik pautan di bawah untuk lihat koleksi lengkap PS2 termasuk {title} dalam pakej "
            "{product_name} ({game_hint})—terus main tanpa tunggu lama:\n"
"\n"
            "🛒 {shopee_url}"
        ),
    },
]

# ==============================================================================
# 2B. LIMA PULUH (50) VARIASI TEMPLAT KOMEN INTERAKSI POST #2 (VIDEO GAMEPLAY)
# ==============================================================================
VIDEO_INTERACTION_TEMPLATES_50: List[Dict[str, str]] = [
    {"id": "VID_I01", "text": "🎮 Tengok balik klip gameplay {title} ni memang menggamit memori zaman PS2 dulu! Korang dulu sempat habiskan sampai tamat ke?"},
    {"id": "VID_I02", "text": "🕹️ Siapa kat sini pernah layan {title} ({release_year}) masa zaman sekolah atau kolej dulu? Cuba komen sikit part mana paling best!"},
    {"id": "VID_I03", "text": "🔥 Padu betul bila tengok semula aksi {title} kat PS2 ni! Korang dulu main solo ke bergilir-gilir dengan member kat ruang tamu?"},
    {"id": "VID_I04", "text": "📺 Bila dengar bunyi & tengok paparan gameplay {title} ni terus teringat TV kotak kat rumah dulu. Korang bagi berapa bintang untuk game ni?"},
    {"id": "VID_I05", "text": "💾 Masa main {title} dulu, berapa banyak ruang Memory Card 8MB korang habis simpan save data game ni?"},
    {"id": "VID_I06", "text": "⚡ Antara banyak-banyak game genre {genre} kat PS2, {title} ni memang ada aura tersendiri. Pernah main tak geng?"},
    {"id": "VID_I07", "text": "🎯 Jujur cakap, masa korang layan {title} dulu senang ke susah nak lepas misi-misi awal dia?"},
    {"id": "VID_I08", "text": "🏆 Kalau korang masih simpan konsol PS2 kat rumah, {title} ni memang antara tajuk wajib ada dalam senarai main semula!"},
    {"id": "VID_I09", "text": "👾 Nostalgia betul tengok grafik & pergerakan {title} ni! Agak-agak kalau main balik malam ni masih ingat lagi tak kawalan butang dia?"},
    {"id": "VID_I10", "text": "🕹️ Geng PS2 Malaysia! Siapa kat sini kenal sangat dengan tajuk {title} ni? Cuba angkat tangan sikit kat ruangan komen 👇"},
    {"id": "VID_I11", "text": "🔥 Dulu kat kedai game atau rumah kawan, {title} ni antara yang selalu jadi pilihan! Korang paling suka bahagian mana dalam gameplay ni?"},
    {"id": "VID_I12", "text": "🎬 Baru tengok sedutan video {title} ni pun dah rasa nak pasang balik DualShock 2! Korang pernah tamatkan game ni berapa kali?"},
    {"id": "VID_I13", "text": "💬 Min nak tanya geng retro semua—apa kenangan paling kelakar atau epik korang masa layan {title} zaman PS2 dulu?"},
    {"id": "VID_I14", "text": "🚀 Zaman PS2 dulu tak payah internet laju pun dah cukup puas hati layan {title} berjam-jam! Setuju tak geng?"},
    {"id": "VID_I15", "text": "🎮 Antara {title} dengan game-game {genre} PS2 yang lain, mana satu paling lama melekat dalam memori korang?"},
    {"id": "VID_I16", "text": "🛡️ Siapa dulu main {title} jenis terus redah misi tanpa tengok panduan, dan siapa jenis guna kod cheat atau buku panduan? 😆"},
    {"id": "VID_I17", "text": "✨ Tengok gameplay {title} ({release_year}) ni buat min teringat zaman kumpul duit belanja semata-mata nak beli CD game baru!"},
    {"id": "VID_I18", "text": "🕹️ Kalau diberi peluang hidupkan semula PS2 hujung minggu ni, korang nak layan balik {title} ni dulu atau game lain?"},
    {"id": "VID_I19", "text": "🔥 Gameplay klasik macam {title} ni walaupun dah berbelas tahun, feel dia kat konsol PS2 tetap tak boleh lawan!"},
    {"id": "VID_I20", "text": "🎯 Cuba teka—dalam {title} ni, bahagian mana yang selalu buat korang rasa paling mencabar masa mula-mula main dulu?"},
    {"id": "VID_I21", "text": "📺 Dulu berebut alat kawalan dengan adik-beradik kat rumah semata-mata nak giliran main {title}! Siapa pernah macam ni? 😄"},
    {"id": "VID_I22", "text": "💾 Nasib baik zaman sekarang dah boleh simpan ratusan game PS2 termasuk {title} dalam satu pendrive. Korang dah cuba ke belum?"},
    {"id": "VID_I23", "text": "🌟 Satu perkataan untuk menggambarkan pengalaman korang main {title} di PlayStation 2 dulu—apa dia geng?"},
    {"id": "VID_I24", "text": "🎮 Ramai peminat PS2 terlepas pandang tajuk {title} ni dulu, padahal gameplay dia memang layan! Korang sempat cuba tak?"},
    {"id": "VID_I25", "text": "🕹️ Lepas tengok video gameplay {title} ni, terus rasa rindu bunyi boot skrin merah/biru PS2 kan? Komen sikit geng!"},
    {"id": "VID_I26", "text": "⏱️ Paling lama korang pernah duduk depan TV layan {title} tanpa henti berapa jam geng? Min dulu sampai mak panggil makan pun tak dengar 😂"},
    {"id": "VID_I27", "text": "🎧 Bunyi kesan khas & muzik latar dalam {title} ni memang ikonik! Siapa masih ingat lagi suasana masa main game ni?"},
    {"id": "VID_I28", "text": "🥇 Dalam skala 1 sampai 10, berapa markah korang bagi untuk keseronokan gameplay {title} ({release_year}) ni?"},
    {"id": "VID_I29", "text": "🕹️ Siapa kat sini pernah pinjam atau tukar-tukar CD {title} dengan kawan sekolah dulu? Mengaku cepat! 😆"},
    {"id": "VID_I30", "text": "🔥 Tengok pergerakan watak & aksi dalam klip {title} ni—memang tak hairan kenapa PS2 jadi konsol paling legenda sepanjang zaman!"},
    {"id": "VID_I31", "text": "🎮 Kalau korang jumpa balik kawan lama yang pernah main {title} sama-sama dulu, mesti terus borak panjang punya! Tag member korang kat bawah 👇"},
    {"id": "VID_I32", "text": "💥 Momen paling cemas masa main {title} dulu—bila tengah lawan musuh kuat tapi terlupa nak save game kat Memory Card! Pernah kena tak? 😅"},
    {"id": "VID_I33", "text": "🌟 Apa yang buat {title} ni lain daripada game {genre} biasa pada era PlayStation 2 dulu? Kongsi pendapat korang sikit!"},
    {"id": "VID_I34", "text": "🕹️ Dulu kalau pergi kedai game sewa sejam RM2, sempat ke nak habiskan satu misi {title} ni geng? 😂"},
    {"id": "VID_I35", "text": "🎬 Sedutan video {title} ni bukti grafik PS2 tahun {release_year} memang dah cukup padu pada zamannya! Setuju tak?"},
    {"id": "VID_I36", "text": "👾 Antara semua watak atau kenderaan dalam {title}, mana satu yang selalu jadi pilihan utama korang masa mula-mula main?"},
    {"id": "VID_I37", "text": "🔥 Siapa kat sini jenis suka ulang main {title} walaupun dah pernah tamatkan jalan cerita dia? Memang legend!"},
    {"id": "VID_I38", "text": "🎯 Cuba bagitahu satu sebab kenapa generasi gamer sekarang patut cuba rasa pengalaman main {title} di PS2!"},
    {"id": "VID_I39", "text": "📺 Dulu masa main {title}, korang duduk bersila atas lantai depan TV ke baring atas sofa? Nostalgia betul bila ingat balik!"},
    {"id": "VID_I40", "text": "⚡ Tengok aksi pantas dalam klip {title} ni—butang X, Petak, Segitiga, Bulat kat DualShock 2 memang berpeluh jari menekan!"},
    {"id": "VID_I41", "text": "🏆 Kalau ada pertandingan {title} antara geng PS2 Retro Nostalgia, agak-agak korang boleh menang tak? 💪"},
    {"id": "VID_I42", "text": "🎮 Siapa yang baru pertama kali tengok gameplay {title} ({release_year}) ni, nampak menarik tak untuk dicuba hujung minggu ni?"},
    {"id": "VID_I43", "text": "💾 Zaman dulu sanggup padam save data game lain kat Memory Card 8MB semata-mata nak bagi ruang untuk {title}! Siapa pernah buat macam ni? 😆"},
    {"id": "VID_I44", "text": "🌟 Antara grafik, jalan cerita, dengan kawalan gameplay dalam {title}—mana satu yang paling korang puji?"},
    {"id": "VID_I45", "text": "🕹️ Rindu betul zaman balik sekolah terus campak beg dan tekan butang kuasa PS2 untuk sambung misi {title}!"},
    {"id": "VID_I46", "text": "🔥 Tengok klip {title} ni baru teringat betapa kreatifnya pembangun game era PS2 dulu—setiap tajuk ada identiti sendiri!"},
    {"id": "VID_I47", "text": "🎯 Geng {genre} sejati mesti kenal punya dengan {title}! Cuba komen emoji 🔥 kalau korang pernah layan game ni!"},
    {"id": "VID_I48", "text": "🎬 Minit mana dalam klip gameplay {title} ni yang paling buat korang rasa teruja nak pasang konsol balik?"},
    {"id": "VID_I49", "text": "👾 Walaupun konsol moden sekarang grafik lagi realistik, keseronokan lepak main {title} kat PS2 tetap tiada tandingan!"},
    {"id": "VID_I50", "text": "🕹️ Siapa masih simpan lagi salinan atau save data lama {title} kat rumah sampai hari ni? Korang memang pengumpul sejati! 👏"},
]

# Penapis perkataan Indonesia supaya kekal 100% Bahasa Melayu Malaysia
INDONESIAN_REPLACEMENTS: List[Tuple[str, str]] = [
    (r"\bayo\b", "jom"),
    (r"\bdinosaurus\b", "dinosaur"),
    (r"\bmengendalikan\b", "mengawal"),
    (r"\bmelaju\b", "memecut"),
    (r"\bbalapan\b", "perlumbaan"),
    (r"\byuk\b", "jom"),
    (r"\bbisa\b", "boleh"),
    (r"\bbanget\b", "sangat"),
    (r"\bnggak\b", "tak"),
    (r"\bngak\b", "tak"),
    (r"\bgak\b", "tak"),
    (r"\benggak\b", "tak"),
    (r"\bbikin\b", "buat"),
    (r"\bgampang\b", "senang"),
    (r"\bcobain\b", "cuba"),
    (r"\bcoba\b", "cuba"),
    (r"\bcocok\b", "sesuai"),
    (r"\bkalian\b", "korang"),
    (r"\bteman-teman\b", "kawan-kawan"),
    (r"\bkeren\b", "hebat"),
    (r"\bseru\b", "menarik"),
    (r"\bkeseruan\b", "keseronokan"),
    (r"\bgame ini\b", "game ni"),
    (r"\bkepribadian\b", "perwatakan"),
    (r"\bkerusakan\b", "kerosakan"),
    (r"\brusak\b", "rosak"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\bkesian\b", "teruja"),
    (r"\bbeda\b", "berbeza"),
    (r"\bberbeda\b", "berbeza"),
    (r"\bautentik\b", "asli"),
    (r"\bnyata\b", "sebenar"),
    (r"\bbatasnya\b", "tahap maksimum"),
    (r"\bdilewatkan\b", "dilepaskan"),
    (r"\bmelewatkan\b", "melepaskan"),
    (r"\bintens\b", "sengit"),
    (r"\blegendaris\b", "legenda"),
    (r"\bmisterius\b", "misteri"),
    (r"\bketahuan\b", "dapat tahu"),
    (r"\bsebalihnya\b", "sebaliknya"),
    (r"\btengam\b", "tengok"),
    (r"\btengap\b", "tengok"),
    (r"\bciter\b", "cerita"),
    (r"\btempak\b", "tempat"),
    (r"\bkemasukan\b", "bawa"),
    (r"\bmembalikkan\b", "mengubah"),
    (r"\bbawahan-bawahannya\b", "orang suruhannya"),
    (r"\bbawahan\b", "orang suruhan"),
    (r"\bgue\b", "min"),
    (r"\blu\b", "korang"),
    (r"\banda\b", "korang"),
    (r"\baku\b", "min"),
    (r"\bsaya\b", "min"),
]


# ==============================================================================
# 3. PEMBACA PRODUK SHOPEE SEBENAR (`data/ps2_shopee_products.db`) & GAME KATALOG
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


def pick_rotating_shopee_product_from_db(
    db_path: Path = SHOPEE_PRODUCTS_DB_PATH,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Membaca 10 produk Shopee sebenar (`SHP_001` .. `SHP_010`) terus daripada
    `/home/braderdin/ps2-retro-nostalgia/data/ps2_shopee_products.db` dan menggilirkan
    setiap link secara adil menggunakan Redis (`ps2art:rotate:shopee_products`).
    """
    if not db_path.exists():
        raise FileNotFoundError(f"Pangkalan data produk Shopee tidak ditemui di: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY times_promoted ASC, id ASC"
            ).fetchall()
        ]
    finally:
        conn.close()

    if not rows:
        raise RuntimeError("Tiada produk aktif ditemui dalam data/ps2_shopee_products.db!")

    by_code = {str(r["product_code"]): r for r in rows}
    last_code = str(ps2art_redis.get_json("showcase:last_shopee_code") or "")
    exclude_list = [last_code] if (last_code and len(by_code) > 1) else []

    picked_code = ps2art_redis.pick_least_used_item(
        pool_name="shopee_products",
        candidate_ids=list(by_code.keys()),
        exclude_ids=exclude_list,
    )
    chosen = by_code.get(picked_code or "", rows[0])

    if not dry_run:
        ps2art_redis.increment_rotation_score("shopee_products", str(chosen["product_code"]), delta=1.0)
        ps2art_redis.set_json("showcase:last_shopee_code", str(chosen["product_code"]), ttl_seconds=30 * 86400)

        now_iso = datetime.now(tz=MYT).isoformat()
        conn_w = sqlite3.connect(str(db_path))
        try:
            conn_w.execute(
                """
                UPDATE shopee_products
                SET times_promoted = times_promoted + 1,
                    last_promoted_at = ?
                WHERE product_code = ?
                """,
                (now_iso, str(chosen["product_code"])),
            )
            conn_w.commit()
        finally:
            conn_w.close()
        _clean_wal(db_path)

    return chosen


def get_active_cycle_number() -> int:
    val = ps2art_redis.get_json("showcase:cycle_number")
    if isinstance(val, int) and val >= 1:
        return val
    return 1


def select_next_unposted_game(db_path: Path = SKRAPER_DB_PATH) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Memilih 1 tajuk game berstatus `READY` (mengabaikan `NOT_FOUND` sepenuhnya)
    yang belum diterbitkan pada pusingan semasa.
    """
    if not db_path.exists():
        raise FileNotFoundError(f"Pangkalan data katalog tidak ditemui: {db_path}")

    cycle_no = get_active_cycle_number()
    recent_hist = ps2art_redis.get_rolling_history(stream="skraper_showcase", limit=15)
    recent_uids = {str(h.get("game_uid") or "") for h in recent_hist}

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        candidates = conn.execute(
            """
            SELECT *
            FROM skraper_games
            WHERE catalog_status = 'READY'
              AND fb_post_status = 'UNPOSTED'
              AND box2d_uploaded = 1
              AND screenshot_uploaded = 1
              AND LENGTH(TRIM(box2d_proxy_url)) > 10
              AND LENGTH(TRIM(screenshot_proxy_url)) > 10
            ORDER BY fb_post_count ASC, RANDOM()
            LIMIT 40
            """
        ).fetchall()

        if not candidates:
            ready_total = conn.execute(
                "SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY'"
            ).fetchone()[0]
            if ready_total == 0:
                return None, cycle_no

            cycle_no += 1
            ps2art_redis.set_json("showcase:cycle_number", cycle_no)
            conn.execute(
                "UPDATE skraper_games SET fb_post_status = 'UNPOSTED' WHERE catalog_status = 'READY'"
            )
            conn.commit()

            candidates = conn.execute(
                """
                SELECT *
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND fb_post_status = 'UNPOSTED'
                  AND box2d_uploaded = 1
                  AND screenshot_uploaded = 1
                ORDER BY fb_post_count ASC, RANDOM()
                LIMIT 40
                """
            ).fetchall()

        for row in candidates:
            g = dict(row)
            uid = str(g["game_uid"])
            if uid in recent_uids:
                continue
            dup_fp = f"showcase_cycle_{cycle_no}:{uid}"
            is_dup, _ = ps2art_redis.is_duplicate_fingerprint(dup_fp)
            if is_dup:
                conn.execute(
                    "UPDATE skraper_games SET fb_post_status = 'POSTED' WHERE game_uid = ?",
                    (uid,),
                )
                conn.commit()
                continue
            return g, cycle_no

        if candidates:
            return dict(candidates[0]), cycle_no
        return None, cycle_no
    finally:
        conn.close()
        _clean_wal(db_path)


def mark_game_as_posted_in_db(db_path: Path, game_uid: str) -> None:
    now_iso = datetime.now(tz=MYT).isoformat()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            UPDATE skraper_games
            SET fb_post_status = 'POSTED',
                fb_post_count = fb_post_count + 1,
                last_posted_at_iso = ?,
                updated_at_iso = ?
            WHERE game_uid = ?
            """,
            (now_iso, now_iso, game_uid),
        )
        conn.commit()
    finally:
        conn.close()
    _clean_wal(db_path)


# ==============================================================================
# 4. ENJIN AI STATELESS (`QWEN3.5-4B-Q4_K_M.GGUF` — 1 TUGASAN = 1 PANGGILAN)
# ==============================================================================
def load_qwen_text_engine() -> Llama:
    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]⏳ Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(
            model_path=str(model_path),
            n_ctx=4096,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )

    console.print(
        f"[yellow]⏳ Memuat turun model dari Hugging Face Hub ({gguf_info['hf_repo_id']})...[/yellow]"
    )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=4096,
        n_threads=4,
        verbose=False,
    )


_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b)",
    re.IGNORECASE,
)


def _normalize_mojibake_fb(text: str) -> str:
    if t03 is not None and hasattr(t03, "normalize_mojibake_text"):
        return str(t03.normalize_mojibake_text(text))
    fixes = {
        "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"', "â€": '"',
        "â€“": "-", "â€”": "-", "â€¦": "...",
        "’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "...",
    }
    out = text or ""
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def _scrub_indonesian_to_bm_malaysia(text: str) -> str:
    out = _normalize_mojibake_fb(text)
    if t03 is not None and hasattr(t03, "scrub_indonesian_to_bm"):
        out = str(
            t03.scrub_indonesian_to_bm(
                out,
                replace_first_person=True,
                strip_emojis=True,
                strip_hashtags=True,
            )
        )
    for pattern, repl in INDONESIAN_REPLACEMENTS:
        out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
    return out


def _is_meta_refusal_or_chatter(text: str) -> Tuple[bool, str]:
    """Mengesan dan menyekat ayat bantahan/sembang bot AI sebelum diterbitkan ke FB."""
    if not text or len(text.strip()) < 60:
        return True, "TERLALU_PENDEK"
    if _RE_META_REFUSAL.search(text):
        return True, "META_REFUSAL_AI"
    if t03 is not None and hasattr(t03, "validate_clean_bm_text"):
        ok_bm, reason = t03.validate_clean_bm_text(text)
        if not ok_bm:
            return True, reason
    return False, "OK"


def _extract_fb_rich_game_facts(game: Dict[str, Any]) -> Dict[str, str]:
    title = str(game.get("title") or "").strip()
    region = str(game.get("region") or "USA").strip()
    year = str(game.get("release_year") or "Era PS2").strip()
    rel_date = str(game.get("release_date") or "").strip()
    rel_label = rel_date if len(rel_date) >= 7 else f"tahun {year}"

    dev = str(game.get("developer") or "").strip() or "pembangun klasik"
    pub = str(game.get("publisher") or "").strip() or dev

    raw_genre = str(game.get("genre") or "Retro PS2").strip()
    g_parts = list(dict.fromkeys(g.strip() for g in raw_genre.split(",") if g.strip()))
    genre_full = ", ".join(g_parts) if g_parts else "Retro PS2"
    genre_first = g_parts[0] if g_parts else "Retro PS2"

    raw_alt = str(game.get("alt_titles") or "").strip()
    alt_first = ""
    if raw_alt:
        alts = [a.strip() for a in raw_alt.split("|") if a.strip() and a.strip().lower() != title.lower()]
        if alts:
            alt_first = alts[0]

    raw_players = str(game.get("players") or "").strip()
    players_label = "mod solo 1 pemain" if (not raw_players or raw_players == "1") else f"mod {raw_players} pemain"

    try:
        r_val = float(game.get("rating") or 0.0)
    except Exception:
        r_val = 0.0
    rating_label = f"{r_val * 10:.1f}/10" if r_val > 0.0 else "Tiada rekod"

    syn_clean = _normalize_mojibake_fb(str(game.get("synopsis_en") or ""))[:750]
    alt_line = f"- Tajuk Alternatif: {alt_first}\n" if alt_first else ""
    rat_line = f"- Penarafan Arkib: {rating_label}\n" if rating_label != "Tiada rekod" else ""

    fact_sheet = (
        f"- Tajuk Rasmi: {title} ({region})\n"
        f"{alt_line}"
        f"- Tarikh / Tahun Terbitan: {rel_label}\n"
        f"- Pembangun: {dev} | Penerbit: {pub}\n"
        f"- Genre: {genre_full} | Bilangan Pemain: {players_label}\n"
        f"{rat_line}"
        f"- Sinopsis Rasmi: {syn_clean}"
    )
    return {
        "title": title,
        "alt_first": alt_first,
        "region": region,
        "year": year,
        "rel_label": rel_label,
        "developer": dev,
        "publisher": pub,
        "genre_full": genre_full,
        "genre_first": genre_first,
        "players_label": players_label,
        "rating_label": rating_label,
        "synopsis_clean": syn_clean,
        "fact_sheet": fact_sheet,
    }


def _clean_ai_output(raw_text: str) -> str:
    txt = raw_text or ""
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", txt, flags=re.IGNORECASE)
    txt = re.sub(
        r"^(?:kapsyen|komen|tajuk|cerita|hasil|output|post\s*\d*)\s*:\s*",
        "",
        txt.strip(),
        flags=re.IGNORECASE,
    )
    txt = re.sub(
        r"^(?:hey|hai|halo|sokong)\s+geng[,!.]?\s*(?:admin\s+sini\s+lagi[^.!?]*[.!?]\s*)?",
        "",
        txt.strip(),
        flags=re.IGNORECASE,
    )
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    txt = _scrub_indonesian_to_bm_malaysia(txt)
    txt = re.sub(r"(\d)([a-zA-Z]{3,})", r"\1 \2", txt)
    txt = re.sub(r"[^\x00-\x7F]+", " ", txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    cleaned = "\n\n".join(ln for ln in lines if ln).strip()
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def _trim_at_sentence_boundary(text: str, max_chars: int, min_chars: int = 120) -> str:
    if len(text) <= max_chars:
        return text
    cut_zone = text[:max_chars]
    last_stop = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
    if last_stop >= min_chars:
        return cut_zone[: last_stop + 1].strip()
    return cut_zone.rstrip(" ,;:-") + "."


def pick_next_ai_mood() -> Dict[str, Any]:
    codes = [m["code"] for m in AI_MOOD_PRESETS]
    picked_code = ps2art_redis.pick_least_used_item("llm_mood_presets", codes) or codes[0]
    for m in AI_MOOD_PRESETS:
        if m["code"] == picked_code:
            return m
    return AI_MOOD_PRESETS[0]


def _call_llm_stateless_thinking(
    llm: Llama,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = FB_MAX_TOKENS,
) -> str:
    llm.reset()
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
        sys_msg = f"/no_think\n{system_prompt.strip()}"
        usr_msg = f"{user_prompt.strip()}\n/no_think"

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
        resp: Any = llm.create_chat_completion(
            **call_kwargs,
            chat_template_kwargs={"enable_thinking": use_thinking},
        )
    except TypeError:
        resp = llm.create_chat_completion(**call_kwargs)
    return str(resp["choices"][0]["message"].get("content") or "")


def generate_post1_album_caption_stateless(
    llm: Llama,
    mood: Dict[str, Any],
    game: Dict[str, Any],
) -> str:
    """
    Panggilan AI #1 (Stateless + /no_think + Anti-Refusal): Menjana kapsyen Post #1
    sepanjang 450–850 aksara berpandukan metadata penuh & sinopsis rasmi.
    """
    facts = _extract_fb_rich_game_facts(game)

    system_prompt = (
        "Anda ialah 'min', pengendali lelaki Malaysia berumur 35 tahun bagi halaman Facebook 'PS2 Retro Nostalgia'.\n\n"
        "CONTOH GAYA AYAT BAHASA MELAYU MALAYSIA YANG BETUL:\n"
        "\"Siapa pernah layan game ni masa zaman PS2 dulu? Keluaran tahun 2004 ni memang antara tajuk yang cukup "
        "mengasyikkan sebab jalan ceritanya padat dan kawalan permainannya kemas. Korang akan mengembara merentasi "
        "pelbagai lokasi mencabar untuk menyelesaikan misi utama sambil berdepan musuh yang semakin sukar. "
        "Min sendiri masih ingat betapa puas hatinya bila berjaya tamatkan misi akhir tanpa guna kod bantuan. "
        "Korang dulu sempat habiskan game ni sampai tamat ke?\"\n\n"
        "ARAHAN PENULISAN:\n"
        "1. Terus tulis 2 hingga 3 perenggan ulasan dalam Bahasa Melayu harian Malaysia yang santai ('min', 'korang', 'geng').\n"
        "2. Panjang sasaran antara 520 hingga 820 aksara (had mutlak 450–850 aksara) dengan ayat lengkap.\n"
        "3. Ceritakan plot, pembangun/penerbit, tajuk alternatif (jika ada), dan mod pemain berdasarkan maklumat rasmi sahaja.\n"
        "4. Akhiri perenggan terakhir dengan satu soalan santai untuk pembaca di ruangan komen.\n"
        "5. Jangan tulis tajuk, label, hashtag (#), URL, atau sebarang ulasan kepada pengguna."
    )

    user_prompt = (
        f"MOD GAYA PENULISAN ({mood['name']}):\n{mood['style_prompt']}\n\n"
        f"MAKLUMAT LENGKAP KATALOG PS2:\n{facts['fact_sheet']}\n\n"
        "Tulis 1 kapsyen lengkap Bahasa Melayu Malaysia (520–820 aksara) untuk Post #1 (Gambar Kotak & Screenshot):"
    )

    best_caption = ""
    for attempt in range(1, 6):
        raw = _call_llm_stateless_thinking(
            llm=llm,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=mood,
            max_tokens=FB_MAX_TOKENS,
        )
        cleaned = _clean_ai_output(raw)
        trimmed = _trim_at_sentence_boundary(cleaned, MAX_POST1_CHARS, min_chars=MIN_POST1_CHARS)
        is_bad, bad_reason = _is_meta_refusal_or_chatter(trimmed)
        if is_bad:
            console.print(f"[yellow]⚠️ Cubaan Post #1 #{attempt} ditolak ({bad_reason}), menjana semula...[/yellow]")
            continue

        if len(trimmed) > len(best_caption):
            best_caption = trimmed
        if MIN_POST1_CHARS <= len(trimmed) <= MAX_POST1_CHARS:
            return trimmed

    if len(best_caption) >= 240:
        return best_caption

    alt_note = f" (juga dikenali sebagai {facts['alt_first']})" if facts["alt_first"] else ""
    return (
        f"Siapa masih ingat dengan {facts['title']}{alt_note} di konsol PlayStation 2? "
        f"Diterbitkan oleh {facts['publisher']} dan dibangunkan oleh {facts['developer']} pada {facts['rel_label']}, "
        f"judul {facts['genre_full']} versi {facts['region']} ini menawarkan pengalaman permainan dengan "
        f"{facts['players_label']} yang cukup mengasyikkan pada era 2000-an.\n\n"
        f"Bagi peminat koleksi klasik PS2, setiap misi dan rekaan dunia dalam permainan ini memang menggamit "
        f"kenangan zaman lepak depan TV kotak selepas waktu sekolah. Korang dulu sempat layan dan tamatkan "
        f"{facts['title']} ni kat PS2 ke?"
    )


def generate_post2_video_continuation_stateless(
    llm: Llama,
    mood: Dict[str, Any],
    game: Dict[str, Any],
) -> str:
    """
    Panggilan AI #2 (Stateless + /no_think + Anti-Refusal): Menjana ayat sambungan
    untuk Post #2 (Video Gameplay Sahaja) sepanjang 220–450 aksara.
    """
    facts = _extract_fb_rich_game_facts(game)

    system_prompt = (
        "Anda ialah 'min', pengendali halaman Facebook 'PS2 Retro Nostalgia' di Malaysia.\n\n"
        "CONTOH AYAT SAMBUNGAN BAHASA MELAYU MALAYSIA YANG BETUL:\n"
        "\"Sambungan daripada gambar tadi, ini pula sedutan video gameplay sebenar di konsol PS2. "
        "Korang boleh tengok sendiri rentak aksi dan kawalan permainannya yang cukup lancar pada zamannya.\"\n\n"
        "ARAHAN PENULISAN:\n"
        "1. Terus tulis 1 hingga 2 perenggan pendek (240 hingga 420 aksara) sebagai ayat sambungan daripada "
        "hantaran gambar sebelumnya untuk memperkenalkan video gameplay sebenar permainan PS2 ini.\n"
        "2. Huraikan aksi permainan dan mod pemain berdasarkan fakta rasmi dalam Bahasa Melayu harian Malaysia ('min', 'korang', 'geng').\n"
        "3. Jangan tulis tajuk, label, hashtag (#), URL, atau sebarang ulasan kepada pengguna."
    )
    user_prompt = (
        f"MAKLUMAT GAMEPLAY PS2:\n{facts['fact_sheet']}\n\n"
        "Tulis ayat sambungan yang menarik untuk hantaran Video Gameplay PS2 ini (240–420 aksara):"
    )

    for attempt in range(1, 6):
        raw = _call_llm_stateless_thinking(
            llm=llm,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            mood=mood,
            max_tokens=FB_MAX_TOKENS,
        )
        cleaned = _clean_ai_output(raw)
        trimmed = _trim_at_sentence_boundary(cleaned, MAX_POST2_CHARS, min_chars=MIN_POST2_CHARS)
        is_bad, bad_reason = _is_meta_refusal_or_chatter(trimmed)
        if is_bad:
            console.print(f"[yellow]⚠️ Cubaan Post #2 #{attempt} ditolak ({bad_reason}), menjana semula...[/yellow]")
            continue
        if MIN_POST2_CHARS <= len(trimmed) <= MAX_POST2_CHARS:
            return trimmed

    return (
        f"Sambungan daripada paparan gambar tadi—ini pula sedutan video gameplay sebenar {facts['title']} "
        f"keluaran {facts['publisher']} di konsol PlayStation 2! Jom tengok sendiri rentak aksi dengan "
        f"{facts['players_label']} ni, mana tahu terus teringat balik kenangan zaman lepak main PS2 dulu."
    )


def build_post2_interaction_comment_from_templates(
    game: Dict[str, Any],
    dry_run: bool = False,
) -> Tuple[str, str]:
    """Memilih 1 daripada 25 templat komen interaksi siap emoji untuk Post #2 (Video Gameplay)."""
    tpl_ids = [t["id"] for t in VIDEO_INTERACTION_TEMPLATES_50]
    last_vid_tpl = str(ps2art_redis.get_json("showcase:last_video_interaction_tpl") or "")
    exclude_ids = [last_vid_tpl] if (last_vid_tpl and len(tpl_ids) > 1) else []

    picked_id = ps2art_redis.pick_least_used_item(
        pool_name="video_interaction_templates",
        candidate_ids=tpl_ids,
        exclude_ids=exclude_ids,
    ) or tpl_ids[0]

    chosen_tpl = next(
        (t for t in VIDEO_INTERACTION_TEMPLATES_50 if t["id"] == picked_id),
        VIDEO_INTERACTION_TEMPLATES_50[0],
    )

    if not dry_run:
        ps2art_redis.increment_rotation_score("video_interaction_templates", picked_id, delta=1.0)
        ps2art_redis.set_json("showcase:last_video_interaction_tpl", picked_id, ttl_seconds=30 * 86400)

    genre_first = str(game.get("genre") or "klasik").split(",")[0].strip()
    release_year = str(game.get("release_year") or "era PS2").strip()
    rendered = chosen_tpl["text"].format(
        title=game["title"],
        genre=genre_first,
        release_year=release_year,
    )
    return picked_id, rendered


def build_post1_shopee_comment(
    game: Dict[str, Any],
    shopee_product: Dict[str, Any],
) -> Tuple[str, str]:
    """Membina 1 komen produk Shopee untuk Post #1 menggunakan data/ps2_shopee_products.db."""
    tpl_ids = [t["id"] for t in SHOPEE_COMMENT_TEMPLATES_50]
    picked_id = ps2art_redis.pick_least_used_item("shopee_comment_templates", tpl_ids) or tpl_ids[0]
    chosen_tpl = next(
        (t for t in SHOPEE_COMMENT_TEMPLATES_50 if t["id"] == picked_id),
        SHOPEE_COMMENT_TEMPLATES_50[0],
    )

    genre_first = str(game.get("genre") or "aksi klasik").split(",")[0].strip()
    shopee_url = str(shopee_product["shopee_url"]).strip()
    tier_clean = str(shopee_product.get("storage_tier") or "Pendrive PS2").replace("_", " ").title()
    compat_raw = str(shopee_product.get("compatibility") or "")
    if compat_raw == "MATRIX_ONLY":
        product_name = f"{tier_clean} Khas PS2 Matrix"
    elif compat_raw == "NON_MATRIX_OPL_SET":
        product_name = f"Set {tier_clean} + Mod Card FMCB/OpenTuna"
    elif compat_raw == "MOD_CARD_ONLY":
        product_name = "Mod Card OPL + Code Breaker (PS2 Fat & Slim)"
    else:
        product_name = f"{tier_clean} PS2 Plug & Play"
    game_hint = str(shopee_product.get("game_count_hint") or "koleksi game PS2").strip()

    rendered = chosen_tpl["text"].format(
        title=game["title"],
        genre=genre_first,
        product_name=product_name,
        game_hint=game_hint,
        shopee_url=shopee_url,
    )
    return picked_id, rendered


# ==============================================================================
# 5. PENERBITAN 2 POST KE FACEBOOK GRAPH API (POST #1 ALBUM + POST #2 VIDEO)
# ==============================================================================
def _download_and_normalize_fb_image(photo_url: str) -> bytes:
    """Memuat turun foto dari proksi B2 & menukar ke JPEG RGB bersih supaya 100% diterima Meta API."""
    last_exc: Optional[Exception] = None
    raw_bytes: bytes = b""
    for attempt in range(1, 4):
        try:
            dl_resp = requests.get(photo_url, timeout=45)
            dl_resp.raise_for_status()
            if len(dl_resp.content) < 512:
                raise RuntimeError(f"Saiz fail imej terlalu kecil ({len(dl_resp.content)} bytes).")
            raw_bytes = dl_resp.content
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(2.0 * attempt)

    if last_exc is not None or not raw_bytes:
        raise RuntimeError(f"Gagal memuat turun foto dari proksi B2 ({photo_url}): {last_exc}")

    with Image.open(io.BytesIO(raw_bytes)) as im:
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            bg = Image.new("RGB", im.size, (0, 0, 0))
            rgba = im.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg
        else:
            rgb = im.convert("RGB")

        w, h = rgb.size
        if w < 200 or h < 200:
            scale = max(200 / max(1, w), 200 / max(1, h))
            rgb = rgb.resize((max(200, int(w * scale)), max(200, int(h * scale))), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue()


def _fb_upload_unpublished_photo(photo_url: str) -> str:
    endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/photos"
    img_bytes = _download_and_normalize_fb_image(photo_url)

    last_data: Any = {}
    for attempt in range(1, 4):
        resp = requests.post(
            endpoint,
            data={
                "published": "false",
                "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
            },
            files={"source": ("ps2_artwork.jpg", img_bytes, "image/jpeg")},
            timeout=60,
        )
        data = resp.json()
        if resp.status_code == 200 and "id" in data:
            return str(data["id"])
        last_data = data
        time.sleep(2.5 * attempt)

    raise RuntimeError(f"Gagal muat naik foto FB ({photo_url}): {last_data}")


def _fb_post_text_comment(fb_target_id: str, message_text: str) -> str:
    endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fb_target_id}/comments"
    resp = requests.post(
        endpoint,
        data={
            "message": message_text,
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=45,
    )
    data = resp.json()
    if resp.status_code != 200 or "id" not in data:
        raise RuntimeError(f"Gagal hantar komen FB pada {fb_target_id}: {data}")
    return str(data["id"])


def _fb_publish_page_reel(video_url: str, description_text: str) -> str:
    """
    Menerbitkan video MP4 terus ke Facebook Page Reels melalui Meta Graph API
    (upload_phase: start -> rupload -> finish) menggunakan kapsyen sama Post #2.
    """
    reels_endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/video_reels"

    # Fasa 1: Mulakan sesi muat naik Reels
    init_resp = requests.post(
        reels_endpoint,
        data={
            "upload_phase": "start",
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=45,
    )
    init_data = init_resp.json()
    if init_resp.status_code != 200 or "video_id" not in init_data or "upload_url" not in init_data:
        raise RuntimeError(f"Gagal memulakan sesi FB Reels: {init_data}")

    reel_video_id = str(init_data["video_id"])
    upload_url = str(init_data["upload_url"])

    # Fasa 2: Muat naik video melalui file_url (dengan sandaran strim binari)
    up_resp = requests.post(
        upload_url,
        headers={
            "Authorization": f"OAuth {fcfg.PS2N_FB_PAGE_TOKEN}",
            "file_url": video_url,
        },
        timeout=120,
    )
    if up_resp.status_code != 200:
        dl_resp = requests.get(video_url, timeout=90)
        dl_resp.raise_for_status()
        raw_bytes = dl_resp.content
        up_resp = requests.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {fcfg.PS2N_FB_PAGE_TOKEN}",
                "offset": "0",
                "file_size": str(len(raw_bytes)),
                "Content-Type": "application/octet-stream",
            },
            data=raw_bytes,
            timeout=120,
        )
        if up_resp.status_code != 200:
            raise RuntimeError(f"Gagal memuat naik video ke rupload Reels ({up_resp.status_code}): {up_resp.text}")

    # Fasa 3: Sahkan & terbitkan ke suapan FB Reels dengan kapsyen sama Post #2
    fin_resp = requests.post(
        reels_endpoint,
        data={
            "upload_phase": "finish",
            "video_id": reel_video_id,
            "video_state": "PUBLISHED",
            "description": description_text,
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=60,
    )
    fin_data = fin_resp.json()
    if fin_resp.status_code != 200 or not fin_data.get("success"):
        raise RuntimeError(f"Gagal menerbitkan FB Reels ({reel_video_id}): {fin_data}")

    return reel_video_id


def publish_two_posts_to_facebook(
    game: Dict[str, Any],
    post1_caption: str,
    post1_shopee_comment: str,
    post2_video_caption: str,
    post2_interaction_comment: str,
) -> Dict[str, str]:
    """
    Menerbitkan 2 hantaran berasingan di Facebook Page:
    1. Post #1: Album 2 gambar (Box 2D + Screenshot) + 1 komen link produk Shopee.
    2. Post #2: Video Gameplay MP4 + ayat sambungan + 1 komen interaksi selamat.
    """
    if not fcfg.PS2N_FB_PAGE_ID or not fcfg.PS2N_FB_PAGE_TOKEN:
        raise RuntimeError("PS2N_FB_PAGE_ID atau PS2N_FB_PAGE_TOKEN tiada dalam konfigurasi.")

    box_url = str(game["box2d_proxy_url"]).strip()
    scr_url = str(game["screenshot_proxy_url"]).strip()
    vid_url = str(game.get("video_proxy_url") or "").strip()
    has_video = int(game.get("video_uploaded") or 0) == 1 and bool(vid_url)

    # --- POST #1: Album 2 Gambar (Box 2D + Screenshot) ---
    photo_id_box = _fb_upload_unpublished_photo(box_url)
    photo_id_scr = _fb_upload_unpublished_photo(scr_url)

    feed_endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/feed"
    p1_resp = requests.post(
        feed_endpoint,
        data={
            "message": post1_caption,
            "attached_media[0]": json.dumps({"media_fbid": photo_id_box}),
            "attached_media[1]": json.dumps({"media_fbid": photo_id_scr}),
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=60,
    )
    p1_data = p1_resp.json()
    if p1_resp.status_code != 200 or "id" not in p1_data:
        raise RuntimeError(f"Gagal menerbitkan Post #1 (Album 2 Foto): {p1_data}")

    post1_id = str(p1_data["id"])
    time.sleep(2.0)

    # 1 Komen Sahaja di Post #1 (Templat + Link Produk Shopee dari DB)
    post1_comment_id = _fb_post_text_comment(post1_id, post1_shopee_comment)

    # --- POST #2: Video Gameplay MP4 Sahaja + Ayat Sambungan ---
    post2_video_id = ""
    post2_comment_id = "SKIPPED_NO_VIDEO"
    post3_reel_id = "SKIPPED_NO_VIDEO"

    if has_video:
        time.sleep(3.5)
        video_endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/videos"
        v_resp = requests.post(
            video_endpoint,
            data={
                "file_url": vid_url,
                "title": f"{game['title']} ({game['region']}) - Gameplay PS2",
                "description": post2_video_caption,
                "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
            },
            timeout=120,
        )
        v_data = v_resp.json()
        if v_resp.status_code != 200 or "id" not in v_data:
            raise RuntimeError(f"Post #1 berjaya ({post1_id}), tetapi gagal terbit Post #2 Video: {v_data}")

        post2_video_id = str(v_data["id"])
        candidate_targets: List[str] = []

        # Cuba kesan post_id suapan bagi video tersebut dan pastikan berformat {page_id}_{post_id}
        time.sleep(3.0)
        try:
            info_resp = requests.get(
                f"{fcfg.PS2N_FB_GRAPH_BASE}/{post2_video_id}",
                params={"fields": "post_id", "access_token": fcfg.PS2N_FB_PAGE_TOKEN},
                timeout=20,
            )
            if info_resp.status_code == 200:
                linked_pid = str(info_resp.json().get("post_id") or "").strip()
                if linked_pid:
                    full_post_id = (
                        linked_pid
                        if "_" in linked_pid
                        else f"{fcfg.PS2N_FB_PAGE_ID}_{linked_pid}"
                    )
                    candidate_targets.append(full_post_id)
        except Exception:
            pass

        # Tambah video_id sebagai sandaran terus pada nod video Graph API
        if post2_video_id not in candidate_targets:
            candidate_targets.append(post2_video_id)

        # Komen interaksi selamat di Post #2 (cuba nod post suapan dahulu, kemudian nod video)
        last_c_err: Optional[Exception] = None
        for target_id in candidate_targets:
            try:
                post2_comment_id = _fb_post_text_comment(target_id, post2_interaction_comment)
                last_c_err = None
                break
            except Exception as c_exc:
                last_c_err = c_exc

        if last_c_err is not None:
            console.print(f"[yellow]⚠️ Info: Komen Post #2 dilangkau (video sedang diproses FB): {last_c_err}[/yellow]")
            post2_comment_id = "SKIPPED_FB_VIDEO_PROCESSING"

        # --- POST #3: Kongsi Terus ke Facebook Page Reels dengan Ayat Sama Post #2 ---
        time.sleep(2.0)
        try:
            post3_reel_id = _fb_publish_page_reel(
                video_url=vid_url,
                description_text=post2_video_caption,
            )
        except Exception as r_exc:
            console.print(f"[yellow]⚠️ Info: Kongsi ke FB Reels dilangkau: {r_exc}[/yellow]")
            post3_reel_id = "SKIPPED_REEL_API_ERROR"

    return {
        "post1_album_id": post1_id,
        "post1_shopee_comment_id": post1_comment_id,
        "post2_video_id": post2_video_id or "NO_VIDEO_AVAILABLE",
        "post2_interaction_comment_id": post2_comment_id,
        "post3_reel_id": post3_reel_id,
    }


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`F06`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="F06: Penerbit 2-Post Katalog PS2 (Post #1 Album + Shopee | Post #2 Video Gameplay)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Uji pemilihan game, produk Shopee DB, & 3 panggilan AI stateless tanpa post ke FB.",
    )
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood tertentu (M1_FAKTA_KETAT, M2_ULASAN_KOLEKTOR, M3_PLOT_SINEMATIK, M4_NOSTALGIA_EKSPRESIF).",
    )
    args = parser.parse_args()

    t_start = time.time()
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("f06_fb_showcase_run", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses F06 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PENERBIT 2-POST KATALOG PS2 (F06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'PRODUKSI LIVE FB'} | "
                "Post #1: Album 2 Foto + 1 Komen Shopee | Post #2: Video Gameplay[/dim]",
                border_style="cyan",
            )
        )

        game, cycle_no = select_next_unposted_game(SKRAPER_DB_PATH)
        if not game:
            console.print("[bold red]❌ Tiada game berstatus READY ditemui dalam data/ps2_skraper_catalog.db![/bold red]")
            sys.exit(1)

        shopee_prod = pick_rotating_shopee_product_from_db(
            db_path=SHOPEE_PRODUCTS_DB_PATH,
            dry_run=args.dry_run,
        )

        if args.mood:
            chosen_mood = next(
                (m for m in AI_MOOD_PRESETS if m["code"].lower() == args.mood.strip().lower()),
                pick_next_ai_mood(),
            )
        else:
            chosen_mood = pick_next_ai_mood()

        llm = load_qwen_text_engine()

        # Panggilan #1 (Stateless): Kapsyen Post #1 (Album Box 2D + Screenshot)
        post1_caption = generate_post1_album_caption_stateless(llm=llm, mood=chosen_mood, game=game)

        # Komen Tunggal Post #1: Templat + Link Produk Shopee Sebenar
        tpl_id, post1_shopee_comment = build_post1_shopee_comment(game=game, shopee_product=shopee_prod)

        # Panggilan #2 (Stateless): Kapsyen Sambungan Post #2 (Video Gameplay Sahaja)
        post2_video_caption = generate_post2_video_continuation_stateless(llm=llm, mood=chosen_mood, game=game)

        # Komen Interaksi Post #2 (50 Templat Siap Emoji Bergilir)
        vid_tpl_id, post2_interaction_comment = build_post2_interaction_comment_from_templates(
            game=game, dry_run=args.dry_run
        )

        console.print(
            Panel(
                f"[bold white]{post1_caption}[/bold white]\n\n"
                f"[bold yellow]1 Komen Sahaja di Post #1 (Templat {tpl_id} | {shopee_prod['product_code']}):[/bold yellow]\n"
                f"[cyan]{post1_shopee_comment}[/cyan]",
                title=(
                    f"[bold green]POST #1 :: ALBUM 2 FOTO (Box 2D + Screenshot) ({len(post1_caption)} aksara)[/bold green] | "
                    f"Game: [bold yellow]{game['title']}[/bold yellow] | Mood: [cyan]{chosen_mood['code']}[/cyan]"
                ),
                border_style="green",
            )
        )
        console.print(
            Panel(
                f"[bold white]{post2_video_caption}[/bold white]\n\n"
                f"[bold cyan]Komen Interaksi Post #2 (Templat {vid_tpl_id} | Siap Emoji, Tanpa Link):[/bold cyan]\n"
                f"[white]{post2_interaction_comment}[/white]\n\n"
                f"[bold green]Auto-Share ke FB Reels:[/bold green] Aktif (guna ayat sama seperti Post #2)\n"
                f"[dim]Sumber Video MP4 B2: {game.get('video_proxy_url') or 'Tiada'}[/dim]",
                title=f"[bold magenta]POST #2 & REELS :: VIDEO GAMEPLAY ({len(post2_video_caption)} aksara)[/bold magenta]",
                border_style="magenta",
            )
        )

        if args.dry_run:
            console.print("[bold green]✅ Simulasi --dry-run F06 selesai tanpa menghantar ke Facebook.[/bold green]")
            return

        fb_res = publish_two_posts_to_facebook(
            game=game,
            post1_caption=post1_caption,
            post1_shopee_comment=post1_shopee_comment,
            post2_video_caption=post2_video_caption,
            post2_interaction_comment=post2_interaction_comment,
        )

        post_uid = f"ps2art_fb_{game['game_uid']}_c{cycle_no}_{int(time.time())}"
        dup_fp = f"showcase_cycle_{cycle_no}:{game['game_uid']}"

        ps2art_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "post1_album_id": fb_res["post1_album_id"],
                "post1_shopee_comment_id": fb_res["post1_shopee_comment_id"],
                "post2_video_id": fb_res["post2_video_id"],
                "post2_interaction_comment_id": fb_res["post2_interaction_comment_id"],
                "post3_reel_id": fb_res["post3_reel_id"],
                "game_uid": game["game_uid"],
                "game_title": game["title"],
                "region": game["region"],
                "cycle_no": cycle_no,
                "mood_code": chosen_mood["code"],
                "shopee_product_code": shopee_prod["product_code"],
                "shopee_url": shopee_prod["shopee_url"],
                "shopee_template_id": tpl_id,
            },
            dedup_fingerprint=dup_fp,
            dedup_ttl_seconds=180 * 86400,
        )
        ps2art_redis.push_rolling_history(
            {
                "post_uid": post_uid,
                "game_uid": game["game_uid"],
                "game_title": game["title"],
                "mood_code": chosen_mood["code"],
                "shopee_product_code": shopee_prod["product_code"],
                "post1_album_id": fb_res["post1_album_id"],
                "post2_video_id": fb_res["post2_video_id"],
            },
            stream="skraper_showcase",
            max_items=25,
        )
        ps2art_redis.increment_rotation_score("llm_mood_presets", chosen_mood["code"], delta=1.0)
        ps2art_redis.increment_rotation_score("shopee_comment_templates", tpl_id, delta=1.0)

        ps2art_vector.upsert_story_vector(
            post_uid=post_uid,
            game_title=game["title"],
            story_text=post1_caption,
            extra_meta={
                "game_uid": game["game_uid"],
                "mood_code": chosen_mood["code"],
                "post1_album_id": fb_res["post1_album_id"],
                "post2_video_id": fb_res["post2_video_id"],
            },
        )

        mark_game_as_posted_in_db(SKRAPER_DB_PATH, game["game_uid"])

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Siaran 2-Post Katalog PS2 Berjaya (F06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Nilai", style="cyan")
        tbl.add_row("Tajuk Game PS2", f"{game['title']} ({game['region']})")
        tbl.add_row("Pusingan Katalog", f"Cycle #{cycle_no}")
        tbl.add_row("Mod AI Digunakan", f"{chosen_mood['name']}")
        tbl.add_row("Post #1 (Album Box 2D + Screenshot)", f"{fb_res['post1_album_id']} ({len(post1_caption)} aksara)")
        tbl.add_row("Komen Post #1 (Shopee DB)", f"{shopee_prod['product_code']} -> {shopee_prod['shopee_url']}")
        tbl.add_row("Post #2 (Video Gameplay Sahaja)", f"{fb_res['post2_video_id']} ({len(post2_video_caption)} aksara)")
        tbl.add_row("Komen Post #2 (Interaksi)", fb_res["post2_interaction_comment_id"])
        tbl.add_row("Post #3 (Auto-Share FB Reels)", fb_res["post3_reel_id"])
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("f06_fb_showcase_run", lock_token)


if __name__ == "__main__":
    main()
