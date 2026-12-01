#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - BENCHMARK 4 MOOD BLUESKY (12 STATELESS POSTS)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp18_bsky_4mood_12posts_benchmark.py
#
# FUNGSI UJIAN (DRY-RUN SAHAJA - TIADA POST KE BLUESKY):
# 1. Menguji 4 Mood Penalaan Stabil (3 ayat setiap mood = 12 ayat keseluruhan):
#    - M1: temp=0.30 | top_p=0.80 | top_k=25 | repeat_penalty=1.15
#    - M2: temp=0.38 | top_p=0.84 | top_k=30 | repeat_penalty=1.16
#    - M3: temp=0.45 | top_p=0.86 | top_k=35 | repeat_penalty=1.15
#    - M4: temp=0.52 | top_p=0.88 | top_k=40 | repeat_penalty=1.16
# 2. Pemprosesan Berasingan Tanpa Sejarah Chat (1 Tugasan = 1 Panggilan Stateless):
#    - Wajib memanggil `llm.reset()` sebelum setiap panggilan dan membina
#      senarai `messages` segar ([system, user]) tanpa menyuap sejarah lama.
# 3. Penggiliran Unik 10 Produk Shopee (`data/ps2_shopee_products.db`):
#    - 70% pautan Shopee dimasukkan terus dalam post utama (8 daripada 12 post).
#    - 30% pautan Shopee diletakkan di balasan pertama (4 daripada 12 post).
# 4. Kawalan Ketat Had Aksara Bluesky:
#    - Sasaran ketat antara 200 hingga 290 grapheme (had mutlak protokol <= 300)
#      lengkap dengan emoji cantik dan Bahasa Melayu Malaysia yang natural.
# ==============================================================================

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

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS DARI live-engine-01 (X01_config & X06_local_llm_engine)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for p in [CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

cfg: Any = importlib.import_module("X01_config")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")
llm_engine: Any = getattr(_llm_mod, "llm_engine")

# ==============================================================================
# KONFIGURASI SASARAN BLUESKY & LALUAN DATA
# ==============================================================================
BSKY_TARGET_MIN_GRAPHEMES: int = 200
BSKY_TARGET_MAX_GRAPHEMES: int = 290
BSKY_HARD_PROTOCOL_LIMIT: int = 300
BSKY_MAX_TOKENS: int = 190
POSTS_PER_MOOD: int = 3

DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
SHOPEE_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
BENCHMARK_JSON_PATH: Path = TEMP_DIR / "exp18_bsky_12posts_benchmark.json"

MYT = timezone(timedelta(hours=8))


# ==============================================================================
# 1. PENGIRA GRAPHEME UNICODE TEPAT (SELARI DENGAN PROTOKOL BLUESKY)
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
    """Memecahkan teks kepada unit Extended Grapheme Clusters mengikut piawaian Unicode."""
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
            if nxt_cp == 0x200D:  # Zero-Width Joiner (gabungan emoji kompleks)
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


# ==============================================================================
# 2. EMPAT (4) MOOD PENALAAN STABIL UNTUK BLUESKY TEXT-ONLY
# ==============================================================================
BSKY_4_MOODS: List[Dict[str, Any]] = [
    {
        "mood_id": "M1_FAKTA_TEKNIKAL",
        "label": "Mood 1 :: Fakta & Ilmu Perkakasan Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "instruction": (
            "Gaya penerangan padat, berfakta tepat, dan terus terang tentang tip perkakasan PS2 "
            "(cip Matrix, Mod Card FMCB/OpenTuna, atau storan USB OPL) tanpa bunga bahasa panjang."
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
            "Gaya ulasan santai seorang pengumpul konsol PS2 berusia 35 tahun di Malaysia yang berkongsi "
            "kelebihan menghidupkan semula konsol lama menggunakan storan USB supaya kekal terjaga."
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
            "Gaya sembang mesra macam abang kedai game yang suka bertanya khabar geng retro dan menutup "
            "ayat dengan satu soalan pendek yang mengundang balasan di Bluesky."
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
            "Gaya penceritaan ringkas yang menggamit memori lepak main PS2 bersama kawan-kawan atau "
            "adik-beradik di ruang tamu pada era 2000-an dalam Bahasa Melayu Malaysia yang hidup."
        ),
    },
]


# ==============================================================================
# 3. PILAR TOPIK BERFAKTA & PEMETAAN KESERASIAN PRODUK SHOPEE
# ==============================================================================
BSKY_TOPIC_PILLARS: List[Dict[str, Any]] = [
    {
        "pillar_id": "MATRIX_USB_PLUG_PLAY",
        "label": "PS2 Matrix Terus Cucuk Pendrive/HDD",
        "compat": "MATRIX_ONLY",
        "use_game": False,
        "facts": (
            "Konsol PS2 cip Matrix keluar logo Matrix masa ON dan menyokong boot MASS terus dari port USB "
            "tanpa perlukan Mod Card tambahan."
        ),
    },
    {
        "pillar_id": "LENS_ROSAK_FMCB_OPENTUNA",
        "label": "Penyelamat Lens Rosak: Mod Card FMCB & OpenTuna",
        "compat": "NON_MATRIX_OPL_SET",
        "use_game": False,
        "facts": (
            "PS2 lens lemah tak baca cakera tak perlu dibuang; cucuk Mod Card FMCB (PS2 Fat) atau OpenTuna "
            "(PS2 Slim) terus boleh lancar game dari pendrive USB."
        ),
    },
    {
        "pillar_id": "MODCARD_CODE_BREAKER",
        "label": "Mod Card Sistem OPL Siap Code Breaker (Cheat)",
        "compat": "MOD_CARD_ONLY",
        "use_game": False,
        "facts": (
            "Mod Card OPL moden siap terbina perisian Code Breaker untuk buka watak rahsia atau tambah nyawa "
            "tanpa perlu tukar-tukar cakera cheat lama."
        ),
    },
    {
        "pillar_id": "GAME_KLASIK_PILIHAN",
        "label": "Nostalgia Judul Game Klasik PS2",
        "compat": "UNIVERSAL_STORAGE",
        "use_game": True,
        "facts": (
            "Main tajuk klasik kegemaran era 2000-an melalui pendrive atau hardisk USB mengelakkan skrin "
            "tersekat akibat cakera calar."
        ),
    },
    {
        "pillar_id": "KEDAI_GAME_SEWA_RM2",
        "label": "Kenangan Kedai Game Sewa RM2 Sejam",
        "compat": "UNIVERSAL_STORAGE",
        "use_game": False,
        "facts": (
            "Zaman sekolah dulu sanggup kumpul duit sewa PS2 RM2 sejam di kedai game; sekarang ratusan tajuk "
            "zaman itu muat dalam satu storan USB di rumah."
        ),
    },
    {
        "pillar_id": "KOLEKSI_HDD_BESAR_MATRIX",
        "label": "Simpan Puluhan Hingga Ratusan Game dalam Satu Storan",
        "compat": "MATRIX_ONLY",
        "use_game": False,
        "facts": (
            "Antara muka Open PS2 Loader (OPL) susun kulit kotak game kemas di skrin TV dan muatkan 60 hingga "
            "170 judul PS2 dalam satu hardisk atau pendrive."
        ),
    },
]

# CTA pendek untuk mod 70% link terus dalam post (supaya muat <= 290 grapheme)
IN_POST_CTA_TEMPLATES: List[str] = [
    "👉 Tengok set {tier} kat Shopee:",
    "🛒 Usha pakej {tier} kat sini:",
    "⚡ Semak stok {tier} di Shopee:",
    "🎮 Pilih game masuk {tier} kat sini:",
]

# Templat balasan pertama untuk mod 30% link di komen pertama (<= 290 grapheme)
FIRST_REPLY_TEMPLATES: List[str] = [
    "🎮 Rindu nak layan game klasik PS2 tanpa pening CD calar? Tengok pilihan {tier} ({hint}) kat Shopee:\n👉 {url}",
    "🕹️ Hidupkan balik PS2 lama kat rumah! Semak kesesuaian {tier} ({hint}) kat pautan Shopee ni geng:\n👉 {url}",
    "💾 Lens PS2 dah lemah? Guna {tier} ({hint}) terus cucuk dan main dengan lancar:\n👉 {url}",
    "🔥 Nak susun sendiri senarai game PS2 zaman sekolah? Klik link Shopee ni untuk pilih kapasiti:\n👉 {url}",
]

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
    (r"\bkerusakan\b", "kerosakan"),
    (r"\brusak\b", "rosak"),
    (r"\bmaupun\b", "mahupun"),
    (r"\bmenantang\b", "mencabar"),
    (r"\banda\b", "korang"),
]


# ==============================================================================
# 4. PEMUAT DATA KEKAL DARI data/*.db (SHOPEE & KATALOG GAME SKRAPER)
# ==============================================================================
def load_all_shopee_products() -> List[Dict[str, Any]]:
    if not SHOPEE_DB_PATH.exists():
        raise FileNotFoundError(f"Fail pangkalan data Shopee tidak ditemui: {SHOPEE_DB_PATH}")

    conn = sqlite3.connect(str(SHOPEE_DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, product_code, product_name, shopee_url, compatibility,
                   storage_tier, game_count_hint, includes_mod_card, requires_mod_card,
                   cta_comment_template, times_promoted
            FROM shopee_products
            WHERE is_active = 1
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def build_unique_12_product_rotation(products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Menyusun 12 giliran produk supaya kesemua 10 produk unik digunakan dahulu
    sebelum 2 produk paling kurang dipromosi diulang untuk slot ke-11 dan ke-12.
    """
    pool = list(products)
    random.shuffle(pool)
    if len(pool) >= 12:
        return pool[:12]

    least_used = sorted(pool, key=lambda x: int(x.get("times_promoted", 0)))
    extra = [p for p in least_used if p["product_code"] != pool[-1]["product_code"]][: 12 - len(pool)]
    return pool + extra


def build_70_30_link_schedule(total_posts: int = 12) -> List[bool]:
    """
    Menghasilkan jadual tepat 70% pautan terus dalam post (8/12 = 66.7% atau 9/12 = 75.0%;
    menggunakan 8 In-Post & 4 First-Reply untuk liputan seimbang kedua-dua mod).
    """
    in_post_count = round(total_posts * 0.70)  # 8 daripada 12
    reply_count = total_posts - in_post_count  # 4 daripada 12
    schedule = [True] * in_post_count + [False] * reply_count
    random.shuffle(schedule)
    return schedule


def pick_random_grounded_games(limit: int = 12) -> List[Dict[str, Any]]:
    games: List[Dict[str, Any]] = []
    if SKRAPER_DB_PATH.exists():
        conn = sqlite3.connect(str(SKRAPER_DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT title, genre, release_year, synopsis_en
                FROM skraper_games
                WHERE catalog_status = 'READY' AND LENGTH(TRIM(synopsis_en)) >= 120
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            for r in rows:
                d = dict(r)
                games.append(
                    {
                        "title": d["title"],
                        "genre": d.get("genre") or "Retro PS2",
                        "release_year": d.get("release_year") or "Era PS2",
                        "synopsis": str(d.get("synopsis_en") or "")[:360],
                    }
                )
        except Exception:
            pass
        finally:
            conn.close()

    if not games:
        games = [
            {
                "title": "Grand Theft Auto: San Andreas",
                "genre": "Action-Adventure",
                "release_year": "2004",
                "synopsis": "CJ kembali ke Los Santos untuk menyelamatkan keluarganya dan menguasai semula jalanan San Andreas.",
            },
            {
                "title": "Need for Speed: Most Wanted",
                "genre": "Racing",
                "release_year": "2005",
                "synopsis": "Perlumbaan jalanan menentang senarai 15 pelumba Blacklist sambil mengelak kejaran polis di Rockport City.",
            },
            {
                "title": "God of War II",
                "genre": "Action-Adventure",
                "release_year": "2007",
                "synopsis": "Kratos mengembara ke Island of Creation mencari Sisters of Fate demi membalas pengkhianatan Zeus.",
            },
            {
                "title": "Winning Eleven 10",
                "genre": "Sports",
                "release_year": "2006",
                "synopsis": "Permainan bola sepak klasik PS2 paling ikonik untuk perlawanan liga bersama kawan-kawan.",
            },
        ]
    return games


# ==============================================================================
# 5. PEMBERSIH TEKS & PENYUSUN GRAPHEME PINTAR (200 - 290 GRAPHEME)
# ==============================================================================
def scrub_bm_with_emojis(raw_text: str, self_ref: str) -> str:
    """Membersihkan output LLM kepada Bahasa Melayu Malaysia tanpa membuang emoji cantik."""
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    text = text.strip().strip('"').strip("'")
    text = re.sub(
        r"^(?:kapsyen|cerita|hasil|output|post|ayat|admin|min)\s*[:\-]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()

    for pat, repl in INDONESIAN_REPLACEMENTS:
        text = re.sub(pat, repl, text, flags=re.IGNORECASE)

    text = re.sub(r"\baku\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(r"\bsaya\b", self_ref, text, flags=re.IGNORECASE)
    text = re.sub(rf"(^|[.!?]\s+){self_ref}\b", lambda m: f"{m.group(1)}{self_ref.capitalize()}", text)

    # Buang URL mentah jika AI terlepas tulis sendiri (URL sebenar dimasukkan oleh sistem)
    text = re.sub(r"https?://\S+", "", text)
    # Buang sapaan waktu bercanggah
    text = re.sub(r"\b(selamat\s+)?(pagi|petang|malam)\s+(geng|korang|semua)[,!.]?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def trim_story_cleanly_at_sentence(story: str, max_g: int) -> str:
    """Memotong cerita pada sempadan ayat terakhir (., !, ?) supaya tidak melebihi max_g grapheme."""
    if count_graphemes(story) <= max_g:
        return story

    sliced = truncate_by_graphemes(story, max_g)
    # Cari tanda noktah, tanda soal, atau tanda seru terakhir
    last_end = max(sliced.rfind("."), sliced.rfind("!"), sliced.rfind("?"))
    if last_end >= int(len(sliced) * 0.55):
        candidate = sliced[: last_end + 1].strip()
        # Kekalkan emoji hujung jika berada tepat selepas tanda baca
        rest = sliced[last_end + 1 :].strip()
        trailing_emojis = "".join(
            g for g in split_graphemes(rest) if ord(g[0]) > 0x2600
        )
        combined = f"{candidate} {trailing_emojis}".strip() if trailing_emojis else candidate
        if count_graphemes(combined) <= max_g:
            return combined
        return candidate

    # Jika tiada tanda noktah sesuai, potong pada ruang perkataan terakhir dan tutup dengan noktah
    word_cut = sliced.rsplit(" ", 1)[0].rstrip(",;:- ")
    return f"{word_cut}."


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


def assemble_bluesky_post_and_reply(
    story_bm: str,
    product: Dict[str, Any],
    link_in_post: bool,
    run_idx: int,
) -> Dict[str, Any]:
    """
    Menyusun teks akhir Post Bluesky supaya sentiasa berada dalam lingkungan
    200 - 290 grapheme (dan tidak pernah melebihi 300 grapheme).
    """
    tier_label = format_tier_label(str(product["storage_tier"]))
    url = str(product["shopee_url"]).strip()
    hint = str(product["game_count_hint"]).strip()

    if link_in_post:
        cta_tpl = IN_POST_CTA_TEMPLATES[run_idx % len(IN_POST_CTA_TEMPLATES)]
        cta_line = f"{cta_tpl.format(tier=tier_label)} {url}"
        hashtags = "#PS2Malaysia #RetroGaming"
        suffix = f"\n\n{cta_line}\n{hashtags}"
        suffix_g = count_graphemes(suffix)

        max_story_g = BSKY_TARGET_MAX_GRAPHEMES - suffix_g
        story_fitted = trim_story_cleanly_at_sentence(story_bm, max_g=max(115, max_story_g))
        final_post = f"{story_fitted}{suffix}"

        # Jika masih di bawah 200 grapheme, tambah satu ayat pelengkap ringkas
        if count_graphemes(final_post) < BSKY_TARGET_MIN_GRAPHEMES:
            booster = " Memang puas hati layan semula kat TV rumah! 🕹️"
            if count_graphemes(f"{story_fitted}{booster}{suffix}") <= BSKY_TARGET_MAX_GRAPHEMES:
                story_fitted = f"{story_fitted}{booster}"
                final_post = f"{story_fitted}{suffix}"

        reply_text = ""
    else:
        hashtags = "#PS2Malaysia #RetroGaming #PS2"
        suffix = f"\n\n{hashtags}"
        suffix_g = count_graphemes(suffix)

        max_story_g = BSKY_TARGET_MAX_GRAPHEMES - suffix_g
        story_fitted = trim_story_cleanly_at_sentence(story_bm, max_g=max(165, max_story_g))
        final_post = f"{story_fitted}{suffix}"

        if count_graphemes(final_post) < BSKY_TARGET_MIN_GRAPHEMES:
            booster = " Korang dulu paling kerap layan game apa masa zaman PS2? 🎮"
            if count_graphemes(f"{story_fitted}{booster}{suffix}") <= BSKY_TARGET_MAX_GRAPHEMES:
                story_fitted = f"{story_fitted}{booster}"
                final_post = f"{story_fitted}{suffix}"

        reply_tpl = FIRST_REPLY_TEMPLATES[run_idx % len(FIRST_REPLY_TEMPLATES)]
        reply_raw = reply_tpl.format(tier=tier_label, hint=hint, url=url)
        reply_text = reply_raw if count_graphemes(reply_raw) <= BSKY_TARGET_MAX_GRAPHEMES else (
            f"🎮 Set {tier_label} ({hint}) siap game PS2:\n👉 {url}"
        )

    post_g = count_graphemes(final_post)
    post_bytes = len(final_post.encode("utf-8"))
    reply_g = count_graphemes(reply_text) if reply_text else 0

    return {
        "final_post": final_post,
        "post_graphemes": post_g,
        "post_utf8_bytes": post_bytes,
        "within_target_200_290": BSKY_TARGET_MIN_GRAPHEMES <= post_g <= BSKY_TARGET_MAX_GRAPHEMES,
        "safe_under_300": post_g <= BSKY_HARD_PROTOCOL_LIMIT and reply_g <= BSKY_HARD_PROTOCOL_LIMIT,
        "reply_text": reply_text,
        "reply_graphemes": reply_g,
    }


# ==============================================================================
# 6. PANGGILAN STATELESS MODEL 4B (1 TUGASAN = 1 PANGGILAN + llm.reset())
# ==============================================================================
def invoke_stateless_bsky_llm(
    mood: Dict[str, Any],
    pillar: Dict[str, Any],
    product: Dict[str, Any],
    game_rec: Optional[Dict[str, Any]],
    link_in_post: bool,
) -> Dict[str, Any]:
    self_ref = random.choice(["admin", "min"])
    tier_label = format_tier_label(str(product["storage_tier"]))

    # Kira bajet grapheme khusus untuk badan cerita sahaja
    target_story_range = "135 hingga 170 aksara" if link_in_post else "185 hingga 225 aksara"

    if game_rec:
        fact_context = (
            f"Tajuk Game: {game_rec['title']} ({game_rec['release_year']})\n"
            f"Sinopsis: {game_rec['synopsis']}\n"
            f"Fakta Tambahan: {pillar['facts']}"
        )
    else:
        fact_context = f"Topik: {pillar['label']}\nFakta Konkrit: {pillar['facts']}"

    system_prompt = (
        f"Anda ialah '{self_ref}', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Bluesky "
        "'PS2 Retro Nostalgia'. Anda arif tentang PlayStation 2 Fat & Slim, cip Matrix, Mod Card "
        "(FMCB, OpenTuna, Code Breaker), dan main game melalui pendrive/hardisk OPL.\n\n"
        f"MOOD PENULISAN ({mood['label']}):\n{mood['instruction']}\n\n"
        "PERATURAN WAJIB:\n"
        f"1. Tulis 1 perenggan pendek sahaja sepanjang {target_story_range} (termasuk 2 hingga 3 emoji cantik seperti 🎮 🕹️ 💾 🔥 ✨).\n"
        f"2. Bahasakan diri sebagai '{self_ref}' (JANGAN guna 'aku' atau 'saya') dan sapa pembaca sebagai 'korang' atau 'geng'.\n"
        "3. Guna 100% Bahasa Melayu Malaysia santai. DILARANG perkataan Indonesia (bisa, banget, nggak, yuk, ayo, kalian, seru, keren, rusak).\n"
        "4. JANGAN tulis pautan URL, harga RM, hashtag, atau sapaan waktu (pagi/petang/malam) dalam ayat ini.\n"
        "5. Tamatkan dengan ayat lengkap bertanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"{fact_context}\n"
        f"Konteks Perkakasan Berkaitan: {tier_label} ({product['game_count_hint']})\n\n"
        f"Tulis 1 ayat/perenggan pendek Bluesky sepanjang {target_story_range} dengan 2-3 emoji cantik:"
    )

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
        # Wajib kosongkan KV Cache sebelum setiap panggilan (Stateless 1 Tugasan = 1 Panggilan)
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
    cleaned_story = scrub_bm_with_emojis(raw_text, self_ref=self_ref)

    return {
        "self_ref": self_ref,
        "cleaned_story": cleaned_story,
        "elapsed_sec": elapsed,
        "completion_tokens": comp_tokens,
        "tok_per_sec": tok_s,
    }


def main() -> None:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    now_myt = datetime.now(tz=MYT)

    console.print(
        Panel.fit(
            "[bold cyan]EXP18 :: BENCHMARK BLUESKY 4 MOOD X 3 AYAT = 12 POST (DRY-RUN SAHAJA)[/bold cyan]\n"
            f"[dim]Masa MYT: {now_myt.strftime('%Y-%m-%d %H:%M:%S')} | Model: Qwen3.5-4B-Q4_K_M.gguf (Stateless 1-Call)\n"
            "Had Bluesky: Sasaran 200-290 Grapheme (Siling Keras <= 300) | Nisbah Link: 70% Dalam Post / 30% Komen Pertama[/dim]",
            border_style="cyan",
        )
    )

    products = load_all_shopee_products()
    rotated_products = build_unique_12_product_rotation(products)
    link_schedule = build_70_30_link_schedule(total_posts=len(BSKY_4_MOODS) * POSTS_PER_MOOD)
    grounded_games = pick_random_grounded_games(limit=12)

    results: List[Dict[str, Any]] = []
    run_counter = 0

    try:
        for mood in BSKY_4_MOODS:
            for sub_idx in range(POSTS_PER_MOOD):
                product = rotated_products[run_counter]
                link_in_post = link_schedule[run_counter]

                # Padankan pilar topik dengan keserasian produk Shopee terpilih
                matching_pillars = [
                    p for p in BSKY_TOPIC_PILLARS if p["compat"] == product["compatibility"]
                ] or BSKY_TOPIC_PILLARS
                pillar = matching_pillars[(run_counter + sub_idx) % len(matching_pillars)]
                game_rec = grounded_games[run_counter % len(grounded_games)] if pillar["use_game"] else None

                with console.status(
                    f"[bold yellow]Menjana Post #{run_counter + 1:02d}/12 [{mood['mood_id']}] "
                    f"({product['product_code']})...[/bold yellow]"
                ):
                    llm_out = invoke_stateless_bsky_llm(
                        mood=mood,
                        pillar=pillar,
                        product=product,
                        game_rec=game_rec,
                        link_in_post=link_in_post,
                    )

                packed = assemble_bluesky_post_and_reply(
                    story_bm=llm_out["cleaned_story"],
                    product=product,
                    link_in_post=link_in_post,
                    run_idx=run_counter,
                )

                post_g = packed["post_graphemes"]
                g_badge = (
                    f"[bold green]{post_g} / 300 grapheme (LULUS 200-290)[/bold green]"
                    if packed["within_target_200_290"]
                    else f"[bold yellow]{post_g} / 300 grapheme (SELAMAT <= 300)[/bold yellow]"
                )
                link_mode_label = (
                    "[bold magenta]70% LINK TERUS DALAM POST[/bold magenta]"
                    if link_in_post
                    else "[bold cyan]30% LINK DI KOMEN PERTAMA[/bold cyan]"
                )

                reply_section = (
                    f"\n\n[bold cyan]💬 BALASAN PERTAMA (First Reply | {packed['reply_graphemes']} / 300 grapheme):[/bold cyan]\n"
                    f"[cyan]{packed['reply_text']}[/cyan]"
                    if not link_in_post
                    else "\n\n[dim]💬 Balasan Pertama: Tidak diperlukan (Pautan Shopee sudah disertakan terus di dalam post utama).[/dim]"
                )

                panel_body = (
                    f"[bold white]{packed['final_post']}[/bold white]"
                    f"{reply_section}\n\n"
                    f"[dim]──────────────────────────────────────────────────────────────────────────[/dim]\n"
                    f"📏 Ukuran Bluesky : {g_badge} | UTF-8 Bytes: {packed['post_utf8_bytes']} / 3000\n"
                    f"🛍️ Produk Shopee  : [bold yellow]{product['product_code']}[/bold yellow] ({product['compatibility']} | {product['storage_tier']})\n"
                    f"⚙️ Penalaan LLM   : temp={mood['temperature']} | top_p={mood['top_p']} | top_k={mood['top_k']} | "
                    f"rep={mood['repeat_penalty']} ({llm_out['elapsed_sec']}s, {llm_out['tok_per_sec']} tok/s)"
                )

                console.print(
                    Panel(
                        panel_body,
                        title=(
                            f"[bold green]Post #{run_counter + 1:02d}/12[/bold green] | "
                            f"[bold yellow]{mood['mood_id']}[/bold yellow] | {link_mode_label}"
                        ),
                        border_style="green" if packed["safe_under_300"] else "red",
                    )
                )

                results.append(
                    {
                        "post_no": run_counter + 1,
                        "mood_id": mood["mood_id"],
                        "params": {
                            "temperature": mood["temperature"],
                            "top_p": mood["top_p"],
                            "top_k": mood["top_k"],
                            "repeat_penalty": mood["repeat_penalty"],
                        },
                        "pillar_id": pillar["pillar_id"],
                        "game_ref": game_rec["title"] if game_rec else "",
                        "product_code": product["product_code"],
                        "shopee_url": product["shopee_url"],
                        "link_placement": "IN_POST_70" if link_in_post else "FIRST_REPLY_30",
                        "final_post": packed["final_post"],
                        "post_graphemes": post_g,
                        "post_utf8_bytes": packed["post_utf8_bytes"],
                        "reply_text": packed["reply_text"],
                        "reply_graphemes": packed["reply_graphemes"],
                        "within_target_200_290": packed["within_target_200_290"],
                        "safe_under_300": packed["safe_under_300"],
                        "elapsed_sec": llm_out["elapsed_sec"],
                        "tok_per_sec": llm_out["tok_per_sec"],
                    }
                )

                run_counter += 1
    finally:
        llm_engine.unload()

    # --------------------------------------------------------------------------
    # JADUAL RUMUSAN AKHIR KESEMUA 12 POST
    # --------------------------------------------------------------------------
    summary_tbl = Table(
        title="RUMUSAN UJIAN 12 AYAT BLUESKY (4 MOOD X 3 AYAT | HAD PROTOKOL <= 300 GRAPHEME)",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    summary_tbl.add_column("#", justify="right", style="bold white")
    summary_tbl.add_column("Mood", style="yellow")
    summary_tbl.add_column("Temp", justify="center")
    summary_tbl.add_column("Produk", style="green")
    summary_tbl.add_column("Lokasi Link", style="magenta")
    summary_tbl.add_column("Post Grapheme", justify="right")
    summary_tbl.add_column("Reply Grapheme", justify="right")
    summary_tbl.add_column("Masa", justify="right")
    summary_tbl.add_column("Status Had Bluesky", style="bold green")

    in_post_total = sum(1 for r in results if r["link_placement"] == "IN_POST_70")
    reply_total = len(results) - in_post_total
    unique_codes = len({r["product_code"] for r in results})
    all_safe = all(r["safe_under_300"] for r in results)

    for r in results:
        status_txt = (
            "✅ 200-290 OPTIMUM"
            if r["within_target_200_290"]
            else ("✅ SELAMAT <= 300" if r["safe_under_300"] else "❌ MELEBIHI 300")
        )
        summary_tbl.add_row(
            f"{r['post_no']:02d}",
            r["mood_id"],
            f"{r['params']['temperature']:.2f}",
            r["product_code"],
            "Dalam Post (70%)" if r["link_placement"] == "IN_POST_70" else "Komen 1 (30%)",
            f"{r['post_graphemes']}/300",
            f"{r['reply_graphemes']}/300" if r["reply_graphemes"] > 0 else "-",
            f"{r['elapsed_sec']}s",
            status_txt,
        )

    console.print(summary_tbl)

    report_payload = {
        "generated_at_myt": now_myt.isoformat(),
        "total_posts": len(results),
        "unique_shopee_products_used": unique_codes,
        "link_distribution": {
            "in_post_count": in_post_total,
            "in_post_pct": round((in_post_total / max(1, len(results))) * 100, 1),
            "first_reply_count": reply_total,
            "first_reply_pct": round((reply_total / max(1, len(results))) * 100, 1),
        },
        "all_posts_safe_under_300_graphemes": all_safe,
        "posts": results,
    }
    BENCHMARK_JSON_PATH.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        Panel.fit(
            f"[bold green]✅ SELESAI UJIAN 12 AYAT BLUESKY (DRY-RUN)[/bold green]\n"
            f"• Produk Unik Digunakan : [bold]{unique_codes} / {len(products)}[/bold] produk Shopee\n"
            f"• Taburan Pautan       : [bold]{in_post_total}/12 ({report_payload['link_distribution']['in_post_pct']}%)[/bold] Dalam Post | "
            f"[bold]{reply_total}/12 ({report_payload['link_distribution']['first_reply_pct']}%)[/bold] Komen Pertama\n"
            f"• Keselamatan Had 300  : [bold]{'100% LULUS (Sifar Ralat Had Aksara)' if all_safe else 'SEMAK SEMULA'}[/bold]\n"
            f"• Fail Rekod Sementara : [cyan]{BENCHMARK_JSON_PATH}[/cyan]",
            border_style="green",
        )
    )


if __name__ == "__main__":
    main()