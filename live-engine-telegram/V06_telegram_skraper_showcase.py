#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PAMERAN KATALOG PS2 TELEGRAM (V06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V06_telegram_skraper_showcase.py
#
# FUNGSI UTAMA:
# 1. Pengoptimuman Semua Kolum `ps2_skraper_catalog.db` (?mode=ro):
#    - Membaca semua kolum metadata (`game_uid`, `ss_game_id`, `norm_key`, `title`,
#      `alt_titles`, `iso_filename`, `region`, `batch_folder`, `release_date`,
#      `release_year`, `developer`, `publisher`, `genre`, `genre_id`, `players`,
#      `rating`, `wiki_url`) berserta `synopsis_en` PENUH TANPA PEMOTONGAN.
#    - Tiada OCR digunakan dalam enjin ini.
# 2. Post #1 Di Channel (Album 2 Gambar Asal B2 Tanpa Kompress: Box 2D + Screenshot):
#    - Memuat turun bait asal `box2d_proxy_url` & `screenshot_proxy_url` dari B2
#      tanpa sebarang pemampatan imej.
#    - Menjana ulasan AI stateless (`V02_telegram_llm_engine.py`, `n_ctx=8192`,
#      `5000` token thinking, `llm.reset()`, 4 mood `temp=0.30-0.52`) sepanjang
#      500 hingga 750 aksara sahaja, bebas berdasarkan sumber tanpa mengulang prompt.
# 3. Post #2 Di Channel (Video Gameplay MP4 Asal B2 + Butang Inline Keyboard):
#    - Memuat naik video `video_proxy_url` asal tanpa kompress (`sendVideo`)
#      bersama butang `Kedai Shopee PS2`, `Senarai Game PS2`, dan `Wikipedia`.
#    - 70% dengan pautan produk bergilir daripada `ps2_shopee_products.db?mode=ro`
#      dan 30% interaksi pembaca sahaja (tanpa link produk).
#    - Membalas terus di dalam utas komen pos tersebut pada Group terpaut
#      (`PS2XX_TG_GROUP_ID`) supaya ruang sembang Group kekal tersusun.
# 4. Pengasingan Pangkalan Data:
#    - Baca & Tulis: `data/ps2_telegram_showcase_history.db` (Auto-Split < 26 MB).
#    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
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
import html
import importlib.util
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# IMPORT MODUL TERAS V01 (CONFIG), V02 (LLM STATELESS), F01, F02 & F03 (REDIS)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
PROMPTS_DIR = CURRENT_DIR / "prompts"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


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


v01_mod: Any = _load_module("V01_telegram_config", CURRENT_DIR / "V01_telegram_config.py")
v02_mod: Any = _load_module("V02_telegram_llm_engine", CURRENT_DIR / "V02_telegram_llm_engine.py")
fcfg: Any = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f02: Any = _load_module("F02_scraper_b2_proxy_client", ENGINE_F_DIR / "F02_scraper_b2_proxy_client.py")
f03: Any = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

tg_cfg: Any = getattr(v01_mod, "tg_pub_config")
tg_llm: Any = getattr(v02_mod, "tg_llm_engine")
ps2art_redis: Any = getattr(f03, "ps2art_redis")
b2_proxy_client: Any = getattr(f02, "b2_proxy_client", None) or getattr(f02, "scraper_b2_client", None)

# ==============================================================================
# 1. KONFIGURASI LALUAN, HAD TEKS POST #1 (500-850 AKSARA) & TELEGRAM API
# ==============================================================================
MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# Pangkalan Data Eksklusif V06 (Baca & Tulis Sahaja, Auto-Split < 26 MB)
TG_SHOWCASE_DB_PATH: Path = DATA_DIR / "ps2_telegram_showcase_history.db"

# Pangkalan Data Induk (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "v06_last_telegram_showcase.json"

# Maksimum 3 Fail .txt dalam live-engine-telegram/prompts/
V06_PROMPTS_TXT: Path = PROMPTS_DIR / "v06_showcase_prompts_bilingual.txt"
V06_TEMPLATES_TXT: Path = PROMPTS_DIR / "v06_templates_and_buttons.txt"
V06_GUARD_TXT: Path = PROMPTS_DIR / "v06_bm_and_safety_guard.txt"

SHOPEE_STORE_SHORT_URL: str = "https://my.shp.ee/ChYR95yu"
DEFAULT_GAME_LIST_URL: str = "https://bit.ly/3fgGyQa"

POST1_AI_MIN_CHARS: int = 500
POST1_AI_MAX_CHARS: int = 850
TG_CAPTION_HARD_LIMIT: int = 1015
TG_MAX_VIDEO_BYTES: int = 49_000_000
DB_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 6

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)

_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b|"
    r"\bperaturan\s+wajib\b|\bmandatory\s+post\b)",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`v06_showcase_prompts_bilingual.txt`, `v06_templates_and_buttons.txt`, `v06_bm_and_safety_guard.txt`)
# ==============================================================================
def load_v06_prompts_txt() -> Dict[str, Any]:
    sections: Dict[str, List[str]] = {
        "BM_STORY": [],
        "EN_STORY": [],
        "BM_CONT": [],
        "EN_CONT": [],
    }
    daily_bm: Dict[str, str] = {}
    daily_en: Dict[str, str] = {}
    openers: List[Dict[str, str]] = []
    sec = ""

    if V06_PROMPTS_TXT.exists():
        for raw in V06_PROMPTS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[POST1_BM_SYSTEM]" in up:
                    sec = "BM_STORY"
                elif "[POST1_EN_SYSTEM]" in up:
                    sec = "EN_STORY"
                elif "[POST2_BM_CONT_SYSTEM]" in up:
                    sec = "BM_CONT"
                elif "[POST2_EN_CONT_SYSTEM]" in up:
                    sec = "EN_CONT"
                elif "[DAILY_PROMPTS_BM]" in up:
                    sec = "DAY_BM"
                elif "[DAILY_PROMPTS_EN]" in up:
                    sec = "DAY_EN"
                elif "[OPENER_STYLES]" in up:
                    sec = "OP"
                continue
            if sec in sections:
                sections[sec].append(raw)
            elif sec == "DAY_BM" and "=>" in s:
                dk, dv = [x.strip() for x in s.split("=>", 1)]
                if dk and dv:
                    daily_bm[dk.upper()] = dv
            elif sec == "DAY_EN" and "=>" in s:
                dk, dv = [x.strip() for x in s.split("=>", 1)]
                if dk and dv:
                    daily_en[dk.upper()] = dv
            elif sec == "OP" and "=>" in s:
                oid, guide = [x.strip() for x in s.split("=>", 1)]
                if oid and guide:
                    openers.append({"opener_id": oid, "guide": guide})

    if not openers:
        openers = [
            {
                "opener_id": "OP01_PLOT_TERUS",
                "guide": "Buka terus dengan konflik utama, latar dunia, atau misi teras permainan ini.",
            }
        ]

    return {
        "bm_story_system": "\n".join(sections["BM_STORY"]).strip(),
        "en_story_system": "\n".join(sections["EN_STORY"]).strip(),
        "bm_cont_system": "\n".join(sections["BM_CONT"]).strip(),
        "en_cont_system": "\n".join(sections["EN_CONT"]).strip(),
        "daily_bm": daily_bm,
        "daily_en": daily_en,
        "openers": openers,
    }


def load_v06_templates_txt() -> Dict[str, str]:
    buckets: Dict[str, List[str]] = {
        "ALBUM_POST1_BM": [],
        "ALBUM_POST1_EN": [],
        "VIDEO_POST2_SHOPEE_70_BM": [],
        "VIDEO_POST2_SHOPEE_70_EN": [],
        "VIDEO_POST2_INTERACTION_30_BM": [],
        "VIDEO_POST2_INTERACTION_30_EN": [],
        "GROUP_COMMENT_SHOPEE_70_BM": [],
        "GROUP_COMMENT_INTERACTION_30_BM": [],
        "GROUP_COMMENT_EN": [],
    }
    sec = ""

    if V06_TEMPLATES_TXT.exists():
        for raw in V06_TEMPLATES_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                matched_key = next((k for k in buckets if f"[{k}]" in up), "")
                if matched_key:
                    sec = matched_key
                continue
            if sec in buckets:
                buckets[sec].append(s.replace("\\n", "\n"))

    defaults = {
        "ALBUM_POST1_BM": "🎮 {title} ({region}, {release_year})\n{alt_line}🏢 {developer} / {publisher} | 🕹️ {genre} | 👥 {players_label}{rating_line}\n\n{story_text}",
        "ALBUM_POST1_EN": "🎮 {title} ({region}, {release_year})\n{alt_line}🏢 {developer} / {publisher} | 🕹️ {genre} | 👥 {players_label}{rating_line}\n\n{story_text}",
        "VIDEO_POST2_SHOPEE_70_BM": "🎬 Sedutan Gameplay PS2 :: {title}\n\n{cont_text}\n\n{cta_comment_template}\n\n📋 Senarai Game: {game_list_url}",
        "VIDEO_POST2_SHOPEE_70_EN": "🎬 PS2 Gameplay Clip :: {title}\n\n{cont_text}\n\n🛒 {product_name} ({game_count_hint})\n👉 {shopee_url}",
        "VIDEO_POST2_INTERACTION_30_BM": "🎬 Sedutan Gameplay PS2 :: {title}\n\n{cont_text}\n\n💬 Korang pernah layan {title} masa zaman PS2 dulu? Komen kat bawah! 👇",
        "VIDEO_POST2_INTERACTION_30_EN": "🎬 PS2 Gameplay Clip :: {title}\n\n{cont_text}\n\n💬 Did you play {title} back on the PlayStation 2? Share your memories below! 👇",
        "GROUP_COMMENT_SHOPEE_70_BM": "🕹️ Nak main {title} kat PS2 tanpa pening CD calar?\n\n{cta_comment_template}",
        "GROUP_COMMENT_INTERACTION_30_BM": "🎮 Siapa pernah tamatkan {title} zaman PS2 dulu? Komen pengalaman korang! 👇",
        "GROUP_COMMENT_EN": "🎮 Browse our full PS2 game catalog here: https://bit.ly/3fgGyQa",
    }

    return {
        k: ("\n".join(v).strip() if v else defaults[k])
        for k, v in buckets.items()
    }


def load_v06_guard_txt() -> Dict[str, Any]:
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: Set[str] = set()
    sensitive_titles: List[str] = []
    sec = ""

    if V06_GUARD_TXT.exists():
        for raw in V06_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[PHRASE_FIXES]" in up:
                    sec = "PHRASE"
                elif "[WORD_FIXES]" in up:
                    sec = "WORD"
                elif "[FORBIDDEN_TOKENS]" in up:
                    sec = "FORBID"
                elif "[SENSITIVE_TITLE_TOKENS]" in up:
                    sec = "SENS_T"
                continue
            if sec == "PHRASE" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    phrases.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "WORD" and "=>" in s:
                k, v = [x.strip() for x in s.split("=>", 1)]
                if k and v:
                    words.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v))
            elif sec == "FORBID":
                for tok in s.split(","):
                    t_c = tok.strip().lower()
                    if t_c:
                        forbidden.add(t_c)
            elif sec == "SENS_T":
                for tok in s.split(","):
                    t_c = tok.strip().lower()
                    if t_c:
                        sensitive_titles.append(t_c)

    return {
        "phrases": phrases,
        "words": words,
        "forbidden": forbidden,
        "sensitive_titles": sensitive_titles or ["war on terror", "osama", "strip poker", "playboy", "hentai"],
    }


GUARD_RULES = load_v06_guard_txt()


# ==============================================================================
# 3. PEMBERSIH TEKS, EKSTRAK SEMUA KOLUM KATALOG & PENJAGA BAHASA
# ==============================================================================
def _tg_html_safe(text: str) -> str:
    """Membersihkan semua entiti HTML (&amp;, &#x27;) dan membuang sebarang tanda tag <...>."""
    clean = normalize_mojibake(text or "")
    clean = re.sub(r"<[^>]+>", "", clean)
    return clean.replace("<", "").replace(">", "").strip()


def _format_english_product_labels(product: Dict[str, Any]) -> Tuple[str, str]:
    """Menyediakan nama produk & kapasiti 100% dalam Bahasa Inggeris apabila giliran siaran EN."""
    raw_tier = str(product.get("storage_tier") or "PS2 USB Storage").replace("_", " ").strip()
    raw_tier = re.sub(r"\bOr\b", "/", raw_tier, flags=re.IGNORECASE)
    raw_tier = re.sub(r"\b(\d+)gb\b", lambda m: f"{m.group(1)}GB", raw_tier, flags=re.IGNORECASE)
    if "multi" in raw_tier.lower():
        raw_tier = "PS2 Pendrive / HDD (32GB - 500GB)"
    compat = str(product.get("compatibility") or "")
    if compat == "MATRIX_ONLY":
        en_name = f"{raw_tier} for PS2 Matrix Chip"
    elif compat == "NON_MATRIX_OPL_SET":
        en_name = f"{raw_tier} + FMCB / OpenTuna Mod Card Set"
    elif compat == "MOD_CARD_ONLY":
        en_name = "PS2 OPL Mod Memory Card (FMCB / OpenTuna + Code Breaker)"
    else:
        en_name = f"{raw_tier} Plug & Play PS2 Game Drive"

    raw_hint = normalize_mojibake(str(product.get("game_count_hint") or "Custom PS2 Games"))
    en_hint = re.sub(r"\bhingga\b", "to", raw_hint, flags=re.IGNORECASE)
    en_hint = re.sub(r"\bgame\b", "games", en_hint, flags=re.IGNORECASE)
    return en_name, en_hint


def select_weekly_bilingual_language(now_myt: datetime, recent: List[Dict[str, Any]], forced_lang: str = "") -> str:
    """
    Putaran mingguan 70% Bahasa Melayu (10/14 slot) & 30% English (4/14 slot)
    secara bergilir tanpa mengulang bahasa yang sama terlalu lama.
    """
    if forced_lang in ("BM", "EN"):
        return forced_lang
    # Jadual 7 hari x 2 slot (Pagi/Siang < 14:00 MYT vs Petang/Malam >= 14:00 MYT): 10 BM, 4 EN
    weekly_matrix = {
        0: ("BM", "EN"),  # Isnin
        1: ("BM", "BM"),  # Selasa
        2: ("EN", "BM"),  # Rabu
        3: ("BM", "BM"),  # Khamis
        4: ("BM", "EN"),  # Jumaat
        5: ("BM", "BM"),  # Sabtu
        6: ("EN", "BM"),  # Ahad
    }
    slot_idx = 0 if now_myt.hour < 14 else 1
    scheduled_lang = weekly_matrix.get(now_myt.weekday(), ("BM", "BM"))[slot_idx]

    last_2 = [str(r.get("lang_code") or "") for r in recent[:2] if r.get("lang_code")]
    if len(last_2) >= 2 and last_2[0] == "EN" and last_2[1] == "EN":
        return "BM"
    if len(last_2) >= 3 and all(x == "BM" for x in last_2[:3]):
        return "EN"
    return scheduled_lang


def normalize_mojibake(text: str) -> str:
    if not text:
        return ""
    fixes = {
        "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"', "â€": '"',
        "â€“": "-", "â€”": "-", "â€¦": "...",
        "’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "...",
    }
    out = html.unescape(text).replace("\xa0", " ")
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def _clean_skraper_title(raw_title: str) -> str:
    t = normalize_mojibake(raw_title)
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def clean_generated_narrative(raw_text: str, lang: str, self_ref: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = normalize_mojibake(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"<[^>]*>", "", txt).replace("<", "").replace(">", "")
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:kapsyen|cerita|ulasan|hasil|output|post|ayat|admin|min|caption|overview)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()

    if lang == "BM":
        txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
        txt = re.sub(
            r"^(?:tahukah\s+anda|maklum\s+tak|salam\s+sejahtera|salam\s+semua|hai\s+semua)[,!.\s]+",
            "",
            txt,
            flags=re.IGNORECASE,
        ).strip()
        for pat, rep in GUARD_RULES["phrases"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        for pat, rep in GUARD_RULES["words"]:
            txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
        txt = re.sub(r"\b(?:aku|saya)\b", lambda m: _preserve_case(m.group(0), self_ref), txt, flags=re.IGNORECASE)
        txt = re.sub(r"\b(?:min|admin)\s+(?:min|admin)\b", self_ref, txt, flags=re.IGNORECASE)
    else:
        txt = re.sub(
            r"^(?:hello\s+everyone|hi\s+everyone|hey\s+guys|did\s+you\s+know)[,!.\s]+",
            "",
            txt,
            flags=re.IGNORECASE,
        ).strip()

    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def validate_narrative(text: str, lang: str, min_len: int = 80) -> Tuple[bool, str]:
    if not text or len(text.strip()) < min_len:
        return False, "TERLALU_PENDEK"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"
    if _RE_META_REFUSAL.search(text):
        return False, "META_REFUSAL_AI"

    if lang == "BM":
        tokens = re.findall(r"[A-Za-z]+", text.lower())
        for tok in tokens:
            if tok in GUARD_RULES["forbidden"]:
                return False, f"PERKATAAN_DITOLAK:{tok}"
    return True, "OK"


def trim_to_complete_sentence(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= max_chars:
        if cleaned and cleaned[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", cleaned[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return cleaned

    sliced = cleaned[:max_chars]
    ends = [m.end() for m in re.finditer(r"[.!?]", sliced)]
    for pos in reversed(ends):
        cand = sliced[:pos].strip()
        words = re.findall(r"[a-zA-Z0-9\-]+", cand[:-1].lower())
        if len(cand) >= 60 and (not words or words[-1] not in DANGLING_END_WORDS):
            return cand
    sp = sliced.rfind(" ")
    if sp > 40:
        cand2 = sliced[:sp].strip().rstrip(",;:-")
        words2 = re.findall(r"[a-zA-Z0-9\-]+", cand2.lower())
        if words2 and words2[-1] in DANGLING_END_WORDS and len(words2) > 2:
            last_w_pos = cand2.lower().rfind(words2[-1])
            cand2 = cand2[:last_w_pos].strip().rstrip(",;:-")
        return f"{cand2}." if cand2 else sliced.strip()
    return sliced.strip()


def extract_full_catalog_metadata(game: Dict[str, Any], lang: str) -> Dict[str, str]:
    # perubahan fungsi: manfaatkan semua sumber berharga katalog (tanpa ID teknikal bising) & bersihkan sinopsis penuh
    title = str(game.get("clean_title") or _clean_skraper_title(str(game.get("title") or ""))).strip()
    region = str(game.get("region") or "USA").strip()
    release_year = str(game.get("release_year") or "Era PS2").strip()
    release_date = str(game.get("release_date") or "").strip()
    rel_date_label = release_date if len(release_date) >= 7 else release_year

    developer = normalize_mojibake(str(game.get("developer") or "")) or "Studio Klasik"
    publisher = normalize_mojibake(str(game.get("publisher") or "")) or developer

    raw_genre = str(game.get("genre") or "Retro PS2").strip()
    genre_parts = list(dict.fromkeys(g.strip() for g in raw_genre.split(",") if g.strip()))
    genre_full = ", ".join(genre_parts) if genre_parts else "Retro PS2"

    raw_alt = normalize_mojibake(str(game.get("alt_titles") or ""))
    alt_candidates = [a.strip() for a in raw_alt.split("|") if a.strip() and a.strip().lower() != title.lower()]
    alt_joined = " | ".join(alt_candidates)

    raw_players = str(game.get("players") or "").strip()
    if lang == "BM":
        players_label = "1 Pemain (Solo)" if (not raw_players or raw_players == "1") else f"{raw_players} Pemain"
    else:
        players_label = "1 Player (Solo)" if (not raw_players or raw_players == "1") else f"{raw_players} Players"

    try:
        rating_val = float(game.get("rating") or 0.0)
    except Exception:
        rating_val = 0.0
    rating_score = f"{rating_val * 10:.1f}/10" if rating_val > 0.0 else ""

    wiki_url = str(game.get("wiki_url") or "").strip()

    # Sinopsis PENUH tanpa pemotongan aksara (buang artifak 'nnnn', rujukan [1], & jadual trek [edit])
    raw_syn = normalize_mojibake(str(game.get("synopsis_en") or ""))
    raw_syn = re.split(r"\[edit\]|\bArtist\s+Song\s+Title\b", raw_syn, flags=re.IGNORECASE)[0]
    raw_syn = re.sub(r"\bn{3,}\b", " ", raw_syn)
    raw_syn = re.sub(r"\[\d+\]", "", raw_syn)
    full_synopsis = re.sub(r"\s+", " ", raw_syn).strip()

    alt_line = (
        f"🏷️ Tajuk Lain: {_tg_html_safe(alt_joined)}\n"
        if (alt_joined and lang == "BM")
        else (f"🏷️ Alt Title: {_tg_html_safe(alt_joined)}\n" if alt_joined else "")
    )
    rating_line = f" | ⭐ {rating_score}" if rating_score else ""

    alt_fact = f"- Tajuk Alternatif / Wilayah Lain: {alt_joined}\n" if alt_joined else ""
    rat_fact = f"- Penarafan Arkib Komuniti: {rating_score}\n" if rating_score else ""
    full_fact_sheet = (
        f"- Tajuk Rasmi Permainan: {title}\n"
        f"{alt_fact}"
        f"- Wilayah & Tarikh Terbitan: {region} ({rel_date_label})\n"
        f"- Pembangun (Developer): {developer}\n"
        f"- Penerbit (Publisher): {publisher}\n"
        f"- Genre Permainan: {genre_full}\n"
        f"- Mod & Bilangan Pemain: {players_label}\n"
        f"{rat_fact}"
        f"- SINOPSIS RASMI PENUH (WAJIB PETIK FAKTA SEBENAR DARI SINI):\n{full_synopsis}"
    )

    return {
        "title": title,
        "alt_joined": alt_joined,
        "alt_line": alt_line,
        "region": region,
        "release_year": release_year,
        "release_date_label": rel_date_label,
        "developer": developer,
        "publisher": publisher,
        "genre_full": genre_full,
        "players_label": players_label,
        "rating_score": rating_score,
        "rating_line": rating_line,
        "wiki_url": wiki_url,
        "full_synopsis": full_synopsis,
        "full_fact_sheet": full_fact_sheet,
    }


# ==============================================================================
# 4. PENGURUS PANGKALAN DATA V06 (`< 26 MB` AUTO-SPLIT + `?mode=ro` + REDIS)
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


class TelegramShowcaseStore:
    """
    - Baca & Tulis: `data/ps2_telegram_showcase_history.db` sahaja (Auto-Split < 26 MB).
    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
    - Redis 10 Akaun: `ps2art_redis` (`F03_scraper_redis_sharded.py`).
    """

    def __init__(self, db_path: Path = TG_SHOWCASE_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db(self.db_path)
        self.enforce_sqlite_size_guard()

    def _init_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_showcase_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    cycle_no INTEGER NOT NULL DEFAULT 1,
                    game_uid TEXT NOT NULL,
                    ss_game_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    region TEXT DEFAULT '',
                    lang_code TEXT NOT NULL,
                    mood_code TEXT NOT NULL,
                    opener_id TEXT NOT NULL,
                    post2_mode TEXT NOT NULL,
                    post1_story_text TEXT NOT NULL,
                    post1_story_chars INTEGER NOT NULL DEFAULT 0,
                    post1_caption TEXT NOT NULL,
                    post2_caption TEXT NOT NULL,
                    group_comment_text TEXT DEFAULT '',
                    shopee_product_code TEXT DEFAULT '',
                    shopee_url TEXT DEFAULT '',
                    channel_album_msg_ids TEXT DEFAULT '',
                    channel_video_msg_id TEXT DEFAULT '',
                    group_comment_msg_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_cycle_uid ON telegram_showcase_history(cycle_no, game_uid)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tsh_epoch ON telegram_showcase_history(posted_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(db_path)

    def enforce_sqlite_size_guard(self) -> None:
        if not self.db_path.exists() or self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.commit()
        finally:
            conn.close()
        if self.db_path.stat().st_size < DB_MAX_SAFE_BYTES:
            _clean_wal(self.db_path)
            return

        existing = sorted(DATA_DIR.glob("ps2_telegram_showcase_history_part*.db"))
        shard_path = DATA_DIR / f"ps2_telegram_showcase_history_part{len(existing) + 1:03d}.db"
        self._init_db(shard_path)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(shard_path))
        try:
            total = int(src.execute("SELECT COUNT(*) FROM telegram_showcase_history").fetchone()[0])
            move_n = max(1, total // 2)
            rows = src.execute("SELECT * FROM telegram_showcase_history ORDER BY posted_epoch ASC LIMIT ?", (move_n,)).fetchall()
            if rows:
                cols = [d[1] for d in src.execute("PRAGMA table_info(telegram_showcase_history)").fetchall()]
                non_id = [c for c in cols if c != "id"]
                id_i = cols.index("id")
                idxs = [cols.index(c) for c in non_id]
                sql_ins = f"INSERT OR IGNORE INTO telegram_showcase_history ({', '.join(non_id)}) VALUES ({', '.join(['?']*len(non_id))})"
                del_ids: List[Tuple[int]] = []
                for r in rows:
                    del_ids.append((int(r[id_i]),))
                    dst.execute(sql_ins, [r[i] for i in idxs])
                dst.commit()
                src.executemany("DELETE FROM telegram_showcase_history WHERE id = ?", del_ids)
                src.commit()
                src.execute("VACUUM;")
                src.commit()
        finally:
            src.close()
            dst.close()

        all_shards = sorted(DATA_DIR.glob("ps2_telegram_showcase_history_part*.db"))
        while len(all_shards) > SQLITE_MAX_ARCHIVE_SHARDS:
            all_shards.pop(0).unlink(missing_ok=True)
        _clean_wal(self.db_path)

    def get_current_cycle(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT MAX(cycle_no) FROM telegram_showcase_history").fetchone()
            return max(1, int(row[0])) if (row and row[0] is not None) else 1
        finally:
            conn.close()

    def get_posted_uids_in_cycle(self, cycle_no: int) -> Set[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT game_uid FROM telegram_showcase_history WHERE cycle_no = ?",
                (cycle_no,),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM telegram_showcase_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def select_next_game_readonly(self, forced_title: str = "") -> Tuple[Optional[Dict[str, Any]], int]:
        """Membaca SEMUA kolum daripada `ps2_skraper_catalog.db?mode=ro`."""
        conn = _open_readonly_sqlite(SKRAPER_CATALOG_DB_PATH)
        if conn is None:
            raise FileNotFoundError(f"Katalog Skraper tidak ditemui: {SKRAPER_CATALOG_DB_PATH}")

        cycle_no = self.get_current_cycle()
        posted_uids = self.get_posted_uids_in_cycle(cycle_no)
        sens_tokens: List[str] = cast(List[str], GUARD_RULES["sensitive_titles"])

        conn.row_factory = sqlite3.Row
        try:
            if forced_title.strip():
                row = conn.execute(
                    """
                    SELECT *
                    FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND box2d_uploaded = 1
                      AND screenshot_uploaded = 1
                      AND video_uploaded = 1
                      AND LOWER(title) LIKE ?
                    LIMIT 1
                    """,
                    (f"%{forced_title.strip().lower()}%",),
                ).fetchone()
                if row:
                    g = dict(row)
                    g["clean_title"] = _clean_skraper_title(str(g["title"]))
                    return g, cycle_no

            rows = conn.execute(
                """
                SELECT *
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND box2d_uploaded = 1
                  AND screenshot_uploaded = 1
                  AND video_uploaded = 1
                  AND LENGTH(TRIM(box2d_proxy_url)) > 10
                  AND LENGTH(TRIM(screenshot_proxy_url)) > 10
                  AND LENGTH(TRIM(video_proxy_url)) > 10
                  AND LENGTH(TRIM(synopsis_en)) >= 80
                ORDER BY RANDOM()
                LIMIT 100
                """
            ).fetchall()

            safe_candidates: List[Dict[str, Any]] = []
            for r in rows:
                g = dict(r)
                t_low = str(g.get("title") or "").lower()
                if any(st in t_low for st in sens_tokens):
                    continue
                g["clean_title"] = _clean_skraper_title(str(g.get("title") or ""))
                safe_candidates.append(g)

            unposted = [g for g in safe_candidates if str(g["game_uid"]) not in posted_uids]
            if not unposted and safe_candidates:
                total_ready = conn.execute(
                    """
                    SELECT COUNT(*) FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND box2d_uploaded = 1
                      AND screenshot_uploaded = 1
                      AND video_uploaded = 1
                    """
                ).fetchone()[0]
                if len(posted_uids) >= int(total_ready):
                    cycle_no += 1
                unposted = safe_candidates

            if not unposted:
                return None, cycle_no

            return random.choice(unposted), cycle_no
        finally:
            conn.close()

    def pick_rotating_shopee_product_readonly(self, recent: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Membaca `data/ps2_shopee_products.db?mode=ro` & menggilirkan 10 produk melalui Redis."""
        conn = _open_readonly_sqlite(SHOPEE_PRODUCTS_DB_PATH)
        if conn is None:
            return None
        conn.row_factory = sqlite3.Row
        try:
            rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM shopee_products WHERE is_active = 1 ORDER BY id ASC").fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            return None

        recent_codes = [str(r.get("shopee_product_code") or "") for r in recent[:5] if r.get("shopee_product_code")]
        last_code = recent_codes[0] if recent_codes else ""
        pool = [r for r in rows if str(r["product_code"]) != last_code] or rows

        by_code = {str(r["product_code"]): r for r in pool}
        picked = ps2art_redis.pick_least_used_item(
            pool_name="v06_tg_shopee_products",
            candidate_ids=list(by_code.keys()),
            exclude_ids=recent_codes[:4],
        )
        return by_code.get(picked or "", pool[0])

    def save_record(self, rec: Dict[str, Any], dry_run: bool = False) -> None:
        if dry_run:
            return
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO telegram_showcase_history (
                    posted_at_iso, posted_epoch, run_env, cycle_no, game_uid,
                    ss_game_id, title, region, lang_code, mood_code, opener_id,
                    post2_mode, post1_story_text, post1_story_chars, post1_caption,
                    post2_caption, group_comment_text, shopee_product_code,
                    shopee_url, channel_album_msg_ids, channel_video_msg_id,
                    group_comment_msg_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    int(rec["cycle_no"]),
                    rec["game_uid"],
                    rec["ss_game_id"],
                    rec["title"],
                    rec["region"],
                    rec["lang_code"],
                    rec["mood_code"],
                    rec["opener_id"],
                    rec["post2_mode"],
                    rec["post1_story_text"],
                    int(rec["post1_story_chars"]),
                    rec["post1_caption"],
                    rec["post2_caption"],
                    rec["group_comment_text"],
                    rec["shopee_product_code"],
                    rec["shopee_url"],
                    rec["channel_album_msg_ids"],
                    rec["channel_video_msg_id"],
                    rec["group_comment_msg_id"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.enforce_sqlite_size_guard()
        _clean_wal(self.db_path)

        try:
            post_uid = f"v06_tg_{rec['game_uid']}_c{rec['cycle_no']}_{rec['posted_epoch']}"
            ps2art_redis.save_published_post(
                post_uid=post_uid,
                post_meta={
                    "platform": "telegram_showcase",
                    "published_at": rec["posted_epoch"],
                    "game_uid": rec["game_uid"],
                    "title": rec["title"],
                    "lang_code": rec["lang_code"],
                    "post2_mode": rec["post2_mode"],
                    "shopee_product_code": rec["shopee_product_code"],
                },
                dedup_fingerprint=f"v06_tg_c{rec['cycle_no']}:{rec['game_uid']}",
                dedup_ttl_seconds=180 * 86400,
            )
            ps2art_redis.increment_rotation_score("v06_tg_moods", rec["mood_code"], delta=1.0)
            ps2art_redis.increment_rotation_score("v06_tg_openers", rec["opener_id"], delta=1.0)
            if rec["shopee_product_code"]:
                ps2art_redis.increment_rotation_score("v06_tg_shopee_products", rec["shopee_product_code"], delta=1.0)
        except Exception as exc:
            console.print(f"[yellow]⚠️ Amaran simpan skor Redis (F03): {exc}[/yellow]")


# ==============================================================================
# 5. PENJANA TEKS DWIBAHASA STATELESS (`V02` | POST #1: 500-850 AKSARA)
# ==============================================================================
def _fit_story_500_to_750(text: str, min_c: int = POST1_AI_MIN_CHARS, max_c: int = POST1_AI_MAX_CHARS) -> Optional[str]:
    """Memastikan ulasan AI Post #1 tepat antara 500 hingga 750 aksara pada noktah lengkap."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if min_c <= len(cleaned) <= max_c and cleaned[-1] in ".!?":
        words = re.findall(r"[a-zA-Z0-9\-]+", cleaned[:-1].lower())
        if not words or words[-1] not in DANGLING_END_WORDS:
            return cleaned

    if len(cleaned) > max_c:
        trimmed = trim_to_complete_sentence(cleaned, max_chars=max_c)
        if min_c <= len(trimmed) <= max_c:
            return trimmed
    return None


def generate_telegram_showcase_texts(
    *,
    meta: Dict[str, str],
    lang: str,
    mood: Dict[str, Any],
    opener: Dict[str, str],
    post2_mode: str,
    product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, Any],
    templates_bundle: Dict[str, str],
) -> Dict[str, Any]:
    self_ref = random.choice(["admin", "min"]) if lang == "BM" else "I"

    # --- PANGGILAN STATELESS #1 (`V02`): Ulasan Post #1 (500 - 750 aksara sahaja) ---
    base_sys_1 = (
        prompts_bundle["bm_story_system"].format(self_ref=self_ref)
        if lang == "BM"
        else prompts_bundle["en_story_system"]
    )
    day_key = f"DAY_{datetime.now(tz=MYT).weekday()}"
    daily_directive = (
        prompts_bundle.get("daily_bm", {}).get(day_key, "")
        if lang == "BM"
        else prompts_bundle.get("daily_en", {}).get(day_key, "")
    )
    daily_line = f"\nARAHAN KHAS HARI INI ({day_key}): {daily_directive}" if daily_directive else ""
    sys_p1 = (
        f"{base_sys_1}{daily_line}\n\n"
        f"SUDUT PEMBUKA PILIHAN ({opener['opener_id']}): {opener['guide']}"
    )

    if lang == "BM":
        usr_p1 = (
            f"DATA LENGKAP KATALOG PS2:\n{meta['full_fact_sheet']}\n\n"
            f"Tulis ulasan cerita dan fakta permainan ini dalam Bahasa Melayu Malaysia yang bebas dan semula jadi "
            f"sepanjang {POST1_AI_MIN_CHARS} hingga {POST1_AI_MAX_CHARS} aksara sahaja:"
        )
    else:
        usr_p1 = (
            f"COMPLETE PS2 CATALOG DATA:\n{meta['full_fact_sheet']}\n\n"
            f"Write a natural, original English overview of this game strictly between "
            f"{POST1_AI_MIN_CHARS} and {POST1_AI_MAX_CHARS} characters:"
        )

    story_text = ""
    p1_elapsed = 0.0
    best_candidate = ""

    for attempt in range(1, 6):
        res1 = tg_llm.generate_stateless(
            system_prompt=sys_p1,
            user_prompt=usr_p1,
            mood=mood,
        )
        p1_elapsed = round(p1_elapsed + float(res1.get("elapsed_sec") or 0.0), 2)
        cleaned1 = clean_generated_narrative(str(res1.get("text") or ""), lang=lang, self_ref=self_ref)
        ok_v, reason_v = validate_narrative(cleaned1, lang=lang, min_len=250)
        if not ok_v:
            console.print(f"[yellow]⚠️ Cubaan Post #1 #{attempt} ditolak ({reason_v}), menjana semula...[/yellow]")
            continue

        fitted1 = _fit_story_500_to_750(cleaned1, min_c=POST1_AI_MIN_CHARS, max_c=POST1_AI_MAX_CHARS)
        if fitted1:
            story_text = fitted1
            break

        # Jika dalam julat 340-499 aksara, minta sambungan 1 ayat secara stateless
        trimmed_under = trim_to_complete_sentence(cleaned1, max_chars=POST1_AI_MAX_CHARS)
        if 340 <= len(trimmed_under) < POST1_AI_MIN_CHARS:
            rem_min = POST1_AI_MIN_CHARS - len(trimmed_under) - 1
            rem_max = POST1_AI_MAX_CHARS - len(trimmed_under) - 1
            if rem_max >= 60:
                console.print(
                    f"[cyan]➕ Cubaan #{attempt} ({len(trimmed_under)} aksara): menambah 1 ayat penutup stateless supaya capai 500-850 aksara...[/cyan]"
                )
                sys_ext = (
                    f"Anda ialah '{self_ref}'. Tulis 1 ayat tambahan dalam Bahasa Melayu Malaysia ({rem_min}-{rem_max} aksara) "
                    "yang melengkapkan perenggan sedia ada berdasarkan fakta katalog tanpa mengulang ayat terdahulu, "
                    "tanpa emoji, tanpa hashtag, dan tamat dengan noktah."
                    if lang == "BM"
                    else f"Write 1 concluding sentence in English ({rem_min}-{rem_max} characters) completing the paragraph "
                    "based on the catalog facts without repeating earlier sentences, emojis, or hashtags."
                )
                usr_ext = (
                    f"DATA KATALOG:\n{meta['full_fact_sheet']}\n\n"
                    f"PERENGGAN SEDIA ADA:\n{trimmed_under}\n\n"
                    "Tulis 1 ayat penutup lengkap:"
                )
                res_ext = tg_llm.generate_stateless(
                    system_prompt=sys_ext,
                    user_prompt=usr_ext,
                    mood=mood,
                )
                p1_elapsed = round(p1_elapsed + float(res_ext.get("elapsed_sec") or 0.0), 2)
                ext_clean = clean_generated_narrative(str(res_ext.get("text") or ""), lang=lang, self_ref=self_ref)
                ext_fit = trim_to_complete_sentence(ext_clean, max_chars=rem_max)
                ok_e, _ = validate_narrative(ext_fit, lang=lang, min_len=35)
                if ok_e:
                    merged = f"{trimmed_under} {ext_fit}".strip()
                    fitted_m = _fit_story_500_to_750(merged)
                    if fitted_m:
                        story_text = fitted_m
                        break

        if len(trimmed_under) > len(best_candidate) and len(trimmed_under) <= POST1_AI_MAX_CHARS:
            best_candidate = trimmed_under

    if not story_text:
        if 420 <= len(best_candidate) <= POST1_AI_MAX_CHARS:
            story_text = best_candidate
        else:
            if lang == "BM":
                fallback_raw = (
                    f"Dilancarkan untuk konsol PlayStation 2 pada {meta['release_date_label']} bagi wilayah {meta['region']}, "
                    f"{meta['title']} merupakan karya {meta['genre_full']} yang dibangunkan oleh {meta['developer']} "
                    f"dan diterbitkan oleh {meta['publisher']}. Permainan ini menyokong {meta['players_label']} dengan "
                    f"jalan cerita serta cabaran misi yang tersendiri daripada era kegemilangan PS2. Bagi peminat koleksi "
                    f"klasik yang menghargai rekaan dunia dan mekanik permainan era 2000-an, judul ini menawarkan pengalaman "
                    f"retro yang cukup memuaskan untuk dimainkan semula di skrin ruang tamu hari ini."
                )
            else:
                fallback_raw = (
                    f"Released for the PlayStation 2 on {meta['release_date_label']} in the {meta['region']} region, "
                    f"{meta['title']} is a {meta['genre_full']} title developed by {meta['developer']} and published by "
                    f"{meta['publisher']}. Supporting {meta['players_label']}, this classic release captures the distinct "
                    f"design philosophy and memorable gameplay depth of the PS2 golden era. For retro collectors revisiting "
                    f"the PlayStation 2 library today, it stands as an engaging piece of gaming history worth experiencing again."
                )
            story_text = trim_to_complete_sentence(fallback_raw, max_chars=POST1_AI_MAX_CHARS)

    album_tpl = templates_bundle["ALBUM_POST1_BM" if lang == "BM" else "ALBUM_POST1_EN"]
    post1_caption = album_tpl.format(
        title=_tg_html_safe(meta["title"]),
        region=_tg_html_safe(meta["region"]),
        release_year=_tg_html_safe(meta["release_year"]),
        alt_line=meta["alt_line"],
        developer=_tg_html_safe(meta["developer"]),
        publisher=_tg_html_safe(meta["publisher"]),
        genre=_tg_html_safe(meta["genre_full"]),
        players_label=_tg_html_safe(meta["players_label"]),
        rating_line=meta["rating_line"],
        story_text=_tg_html_safe(story_text),
    ).strip()

    if len(post1_caption) > TG_CAPTION_HARD_LIMIT:
        excess = len(post1_caption) - TG_CAPTION_HARD_LIMIT + 10
        shorter_story = trim_to_complete_sentence(story_text, max_chars=max(450, len(story_text) - excess))
        post1_caption = album_tpl.format(
            title=_tg_html_safe(meta["title"]),
            region=_tg_html_safe(meta["region"]),
            release_year=_tg_html_safe(meta["release_year"]),
            alt_line=meta["alt_line"],
            developer=_tg_html_safe(meta["developer"]),
            publisher=_tg_html_safe(meta["publisher"]),
            genre=_tg_html_safe(meta["genre_full"]),
            players_label=_tg_html_safe(meta["players_label"]),
            rating_line=meta["rating_line"],
            story_text=_tg_html_safe(shorter_story),
        ).strip()

    # --- PANGGILAN STATELESS #2 (`V02`): Ayat Sambungan Post #2 (Video Gameplay) ---
    sys_p2 = (
        prompts_bundle["bm_cont_system"].format(self_ref=self_ref)
        if lang == "BM"
        else prompts_bundle["en_cont_system"]
    )
    usr_p2 = (
        f"DATA PERMAINAN PS2:\n{meta['full_fact_sheet']}\n"
        f"ULASAN ALBUM PERTAMA (JANGAN ULANG AYAT INI): {story_text}\n\n"
        + (
            "Tulis 1 hingga 2 ayat sambungan ringkas dalam Bahasa Melayu Malaysia (140-235 aksara) untuk klip video gameplay:"
            if lang == "BM"
            else "Write 1 to 2 crisp follow-up sentences in English (140-235 characters) introducing the gameplay video clip:"
        )
    )

    cont_text = ""
    p2_elapsed = 0.0
    for attempt in range(1, 5):
        res2 = tg_llm.generate_stateless(
            system_prompt=sys_p2,
            user_prompt=usr_p2,
            mood=mood,
        )
        p2_elapsed = round(p2_elapsed + float(res2.get("elapsed_sec") or 0.0), 2)
        cleaned2 = clean_generated_narrative(str(res2.get("text") or ""), lang=lang, self_ref=self_ref)
        fitted2 = trim_to_complete_sentence(cleaned2, max_chars=240)
        ok_c, _ = validate_narrative(fitted2, lang=lang, min_len=70)
        if ok_c:
            cont_text = fitted2
            break

    if not cont_text:
        cont_text = (
            f"Ini pula sedutan gameplay sebenar {meta['title']} di konsol PlayStation 2—tengok sendiri rentak aksi "
            f"serta kawalan permainannya dalam {meta['players_label']}."
            if lang == "BM"
            else f"Here is actual PlayStation 2 gameplay footage of {meta['title']}—check out the pacing, visuals, "
            f"and mechanics in {meta['players_label']}."
        )

    # Susun Post #2 (70% Shopee / 30% Interaksi) + Balasan Group
    if post2_mode == "PROMO_SHOP_70" and product:
        if lang == "EN":
            en_p_name, en_g_hint = _format_english_product_labels(product)
            p_name = _tg_html_safe(en_p_name)
            g_hint = _tg_html_safe(en_g_hint)
        else:
            p_name = _tg_html_safe(str(product.get("product_name") or "Set PS2 Plug & Play"))
            g_hint = _tg_html_safe(str(product.get("game_count_hint") or "Koleksi Game PS2"))
        s_url = str(product.get("shopee_url") or SHOPEE_STORE_SHORT_URL).strip()
        g_list = str(product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip()
        cta_raw = str(product.get("cta_comment_template") or "").strip()
        cta_html = _tg_html_safe(cta_raw) if cta_raw else f"👉 {s_url}"

        tpl_v2 = templates_bundle["VIDEO_POST2_SHOPEE_70_BM" if lang == "BM" else "VIDEO_POST2_SHOPEE_70_EN"]
        post2_caption = tpl_v2.format(
            title=_tg_html_safe(meta["title"]),
            cont_text=_tg_html_safe(cont_text),
            cta_comment_template=cta_html,
            product_name=p_name,
            game_count_hint=g_hint,
            shopee_url=s_url,
            game_list_url=g_list,
        ).strip()

        if lang == "BM":
            group_comment = templates_bundle["GROUP_COMMENT_SHOPEE_70_BM"].format(
                title=_tg_html_safe(meta["title"]),
                cta_comment_template=cta_html,
            ).strip()
        else:
            group_comment = templates_bundle["GROUP_COMMENT_EN"].format(
                title=_tg_html_safe(meta["title"]),
            ).strip()
    else:
        tpl_v2_int = templates_bundle["VIDEO_POST2_INTERACTION_30_BM" if lang == "BM" else "VIDEO_POST2_INTERACTION_30_EN"]
        post2_caption = tpl_v2_int.format(
            title=_tg_html_safe(meta["title"]),
            release_year=_tg_html_safe(meta["release_year"]),
            cont_text=_tg_html_safe(cont_text),
        ).strip()

        if lang == "BM":
            group_comment = templates_bundle["GROUP_COMMENT_INTERACTION_30_BM"].format(
                title=_tg_html_safe(meta["title"]),
            ).strip()
        else:
            group_comment = templates_bundle["GROUP_COMMENT_EN"].format(
                title=_tg_html_safe(meta["title"]),
            ).strip()

    if len(post2_caption) > TG_CAPTION_HARD_LIMIT:
        post2_caption = post2_caption[:TG_CAPTION_HARD_LIMIT].rstrip()

    return {
        "story_text": story_text,
        "story_chars": len(story_text),
        "post1_caption": post1_caption,
        "post2_caption": post2_caption,
        "group_comment_text": group_comment,
        "p1_elapsed_sec": p1_elapsed,
        "p2_elapsed_sec": p2_elapsed,
    }


# ==============================================================================
# 6. MUAT TURUN MEDIA ASAL B2 (TANPA KOMPRESS) & KLIEN TELEGRAM BOT API
# ==============================================================================
def fetch_raw_b2_media_uncompressed(url: str, label: str) -> bytes:
    """Memuat turun fail gambar/video asal dari B2 proxy TANPA SEBARANG PEMAMPATAN."""
    clean_url = (url or "").strip()
    if not clean_url:
        raise ValueError(f"URL kosong untuk {label}")

    if b2_proxy_client is not None:
        for fn_name in ("download_bytes", "fetch_bytes", "get_bytes", "download_from_proxy"):
            fn = getattr(b2_proxy_client, fn_name, None)
            if callable(fn):
                try:
                    data = fn(clean_url)
                    if isinstance(data, (bytes, bytearray)) and len(data) > 512:
                        return bytes(data)
                except Exception:
                    pass

    resp = requests.get(clean_url, timeout=90)
    resp.raise_for_status()
    if len(resp.content) < 512:
        raise RuntimeError(f"Fail {label} terlalu kecil ({len(resp.content)} bytes).")
    return resp.content


class TelegramShowcaseClient:
    def __init__(self, base_url: str, channel_id: str, group_id: str) -> None:
        if not base_url or not channel_id:
            raise RuntimeError("Kredensial Bot Token atau PS2XX_TG_CHANNEL_ID tiada dalam V01_telegram_config.")
        self.base_url = base_url.rstrip("/")
        self.channel_id = str(channel_id).strip()
        self.group_id = str(group_id).strip()

    def send_album_uncompressed(
        self,
        *,
        box2d_bytes: bytes,
        box2d_ext: str,
        scr_bytes: bytes,
        scr_ext: str,
        caption_html: str,
    ) -> List[int]:
        media_payload = [
            {
                "type": "photo",
                "media": "attach://photo_box2d",
                "caption": caption_html,
            },
            {
                "type": "photo",
                "media": "attach://photo_screen",
            },
        ]
        files = {
            "photo_box2d": (f"box2d.{box2d_ext}", box2d_bytes, f"image/{'png' if box2d_ext == 'png' else 'jpeg'}"),
            "photo_screen": (f"screenshot.{scr_ext}", scr_bytes, f"image/{'png' if scr_ext == 'png' else 'jpeg'}"),
        }
        resp = requests.post(
            f"{self.base_url}/sendMediaGroup",
            data={
                "chat_id": self.channel_id,
                "media": json.dumps(media_payload, ensure_ascii=False),
            },
            files=files,
            timeout=120,
        )
        data = resp.json()
        if resp.status_code != 200 or not data.get("ok"):
            raise RuntimeError(f"Gagal hantar Album ke Telegram Channel: {data}")
        return [int(m.get("message_id") or 0) for m in cast(List[Dict[str, Any]], data.get("result") or []) if m.get("message_id")]

    def send_video_with_buttons_uncompressed(
        self,
        *,
        video_bytes: bytes,
        filename: str,
        caption_html: str,
        reply_markup: Dict[str, Any],
    ) -> int:
        resp = requests.post(
            f"{self.base_url}/sendVideo",
            data={
                "chat_id": self.channel_id,
                "caption": caption_html,
                "supports_streaming": "true",
                "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
            },
            files={"video": (filename, video_bytes, "video/mp4")},
            timeout=180,
        )
        data = resp.json()
        if resp.status_code != 200 or not data.get("ok"):
            raise RuntimeError(f"Gagal hantar Video ke Telegram Channel: {data}")
        return int((data.get("result") or {}).get("message_id") or 0)

    def post_comment_in_linked_group_thread(
        self,
        *,
        channel_post_id: int,
        comment_html: str,
    ) -> int:
        """
        Mengesan salinan automatik pos Channel di dalam Discussion Group terpaut
        dan membalas terus di dalam utas komen pos tersebut (bukan sembang luar).
        """
        if not self.group_id or channel_post_id <= 0:
            return 0

        linked_group_msg_id = 0
        for _ in range(3):
            time.sleep(2.0)
            try:
                r = requests.post(
                    f"{self.base_url}/getUpdates",
                    json={"limit": 25, "allowed_updates": ["message"]},
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                for upd in cast(List[Dict[str, Any]], r.json().get("result") or []):
                    msg = cast(Dict[str, Any], upd.get("message") or {})
                    chat_id_str = str((msg.get("chat") or {}).get("id") or "")
                    fwd_msg_id = int(msg.get("forward_from_message_id") or 0)
                    if chat_id_str == self.group_id and fwd_msg_id == channel_post_id:
                        linked_group_msg_id = int(msg.get("message_id") or 0)
                        break
            except Exception:
                pass
            if linked_group_msg_id > 0:
                break

        if linked_group_msg_id <= 0:
            return 0

        try:
            r_rep = requests.post(
                f"{self.base_url}/sendMessage",
                json={
                    "chat_id": self.group_id,
                    "text": comment_html,
                        "reply_to_message_id": linked_group_msg_id,
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if r_rep.status_code == 200 and r_rep.json().get("ok"):
                return int((r_rep.json().get("result") or {}).get("message_id") or 0)
        except Exception:
            pass
        return 0


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`V06`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="V06: Penerbit Katalog PS2 Telegram Channel & Group (500-850 Aksara + Media Asal Tanpa Kompress)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa terbit ke Telegram.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk permainan tertentu dari katalog.")
    parser.add_argument(
        "--lang",
        type=str,
        default="",
        choices=["", "BM", "EN"],
        help="Paksa bahasa siaran (BM atau EN; kosongkan untuk giliran automatik).",
    )
    parser.add_argument(
        "--post2-mode",
        type=str,
        default="",
        choices=["", "PROMO_SHOP_70", "INTERACTION_30"],
        help="Paksa mod Post #2 (PROMO_SHOP_70 atau INTERACTION_30).",
    )
    args = parser.parse_args()

    t_start = time.time()
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    cfg_ok, cfg_errs = tg_cfg.validate(require_mtproto=False)
    if not cfg_ok:
        raise RuntimeError(f"Konfigurasi V01_telegram_config tidak lengkap: {cfg_errs}")

    lock_token: Optional[str] = None
    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("v06_tg_showcase_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses V06 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = TelegramShowcaseStore(TG_SHOWCASE_DB_PATH)
        recent = store.get_recent_history(limit=20)
        prompts_bundle = load_v06_prompts_txt()
        templates_bundle = load_v06_templates_txt()

        # 1. Tentukan Bahasa Siaran (Putaran Mingguan 70% BM / 30% EN & bergilir kemas)
        lang = select_weekly_bilingual_language(now_myt=now_myt, recent=recent, forced_lang=args.lang)

        # 2. Pilih Game daripada ps2_skraper_catalog.db?mode=ro (Semua kolum + sinopsis penuh)
        game, cycle_no = store.select_next_game_readonly(forced_title=args.game)
        if not game:
            console.print("[bold red]❌ Tiada tajuk permainan lengkap ditemui dalam ps2_skraper_catalog.db.[/bold red]")
            sys.exit(1)

        meta = extract_full_catalog_metadata(game, lang=lang)

        # 3. Tentukan Mod Post #2: 70% Produk Shopee vs 30% Interaksi Pembaca Sahaja
        if args.post2_mode in ("PROMO_SHOP_70", "INTERACTION_30"):
            post2_mode = args.post2_mode
        else:
            last_5 = [str(r.get("post2_mode") or "") for r in recent[:5]]
            if len(last_5) >= 4 and last_5.count("INTERACTION_30") == 0:
                post2_mode = "INTERACTION_30"
            else:
                post2_mode = "PROMO_SHOP_70" if random.random() < 0.70 else "INTERACTION_30"

        product: Optional[Dict[str, Any]] = None
        if post2_mode == "PROMO_SHOP_70":
            product = store.pick_rotating_shopee_product_readonly(recent=recent)
            if not product:
                post2_mode = "INTERACTION_30"

        # 4. Pilih Mood (0.30-0.52) & Gaya Pembuka melalui Redis 10-Akaun
        last_mood = str(recent[0].get("mood_code") or "") if recent else ""
        chosen_mood = tg_llm.get_mood(exclude_code=last_mood)

        recent_openers = [str(r.get("opener_id") or "") for r in recent[:6] if r.get("opener_id")]
        opener_pool: List[Dict[str, str]] = cast(List[Dict[str, str]], prompts_bundle["openers"])
        opener_map = {o["opener_id"]: o for o in opener_pool}
        picked_o = ps2art_redis.pick_least_used_item(
            pool_name="v06_tg_openers",
            candidate_ids=list(opener_map.keys()),
            exclude_ids=recent_openers[:4],
        )
        chosen_opener = opener_map.get(picked_o or "", random.choice(opener_pool))

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PAMERAN KATALOG TELEGRAM (V06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE TELEGRAM'} | Bahasa: {lang} | "
                f"Sinopsis Penuh: {len(meta['full_synopsis'])} aksara (Tanpa Potong & Tanpa OCR)\n"
                f"Sasaran Teks AI Post #1: 500-850 aksara | Post #2: {post2_mode} | "
                f"Media B2: Asal Tanpa Kompress[/dim]",
                border_style="cyan",
            )
        )

        # 5. Jana Teks Post #1 (500-850 aksara) & Post #2 melalui V02 Stateless
        try:
            gen = generate_telegram_showcase_texts(
                meta=meta,
                lang=lang,
                mood=chosen_mood,
                opener=chosen_opener,
                post2_mode=post2_mode,
                product=product,
                prompts_bundle=prompts_bundle,
                templates_bundle=templates_bundle,
            )
        finally:
            tg_llm.unload()

        # Bina Butang Inline Keyboard untuk Post #2
        shopee_btn_url = str(product.get("shopee_url") or SHOPEE_STORE_SHORT_URL).strip() if product else SHOPEE_STORE_SHORT_URL
        game_list_btn_url = str(product.get("game_list_url") or DEFAULT_GAME_LIST_URL).strip() if product else DEFAULT_GAME_LIST_URL
        row1_buttons = [
            {
                "text": "🕹️ Kedai Shopee PS2" if lang == "BM" else "🕹️ PS2 Shopee Store",
                "url": shopee_btn_url if post2_mode == "PROMO_SHOP_70" else SHOPEE_STORE_SHORT_URL,
            },
            {
                "text": "📋 Senarai Game PS2" if lang == "BM" else "📋 Full PS2 Game List",
                "url": game_list_btn_url,
            },
        ]
        keyboard_rows = [row1_buttons]
        if meta["wiki_url"].startswith("http"):
            keyboard_rows.append(
                [
                    {
                        "text": "📖 Info Wikipedia" if lang == "BM" else "📖 Wikipedia Entry",
                        "url": meta["wiki_url"],
                    }
                ]
            )
        reply_markup = {"inline_keyboard": keyboard_rows}

        console.print(
            Panel(
                f"[bold yellow]1/2 POST ALBUM (Box 2D + Screenshot Tanpa Kompress | Teks AI: {gen['story_chars']} aksara [500-850]):[/bold yellow]\n"
                f"[white]{gen['post1_caption']}[/white]\n\n"
                f"[bold green]2/2 POST VIDEO GAMEPLAY ({post2_mode} | {len(gen['post2_caption'])} aksara):[/bold green]\n"
                f"[cyan]{gen['post2_caption']}[/cyan]\n\n"
                f"[bold magenta]AUTO-KOMEN UTAS GROUP ({tg_cfg.group_id}):[/bold magenta]\n"
                f"[dim]{gen['group_comment_text']}[/dim]",
                title=f"Pratonton Siaran Telegram (V06) :: {meta['title']} ({meta['region']}) [Cycle #{cycle_no}]",
                border_style="green",
            )
        )

        album_ids_str = "DRY_RUN"
        video_id_str = "DRY_RUN"
        group_cmt_id_str = "DRY_RUN"

        if not args.dry_run:
            console.print("[cyan]⏳ Memuat turun gambar & video asal dari proksi B2 (tanpa kompress)...[/cyan]")
            box_url = str(game["box2d_proxy_url"]).strip()
            scr_url = str(game["screenshot_proxy_url"]).strip()
            vid_url = str(game["video_proxy_url"]).strip()

            box_bytes = fetch_raw_b2_media_uncompressed(box_url, "Box2D")
            scr_bytes = fetch_raw_b2_media_uncompressed(scr_url, "Screenshot")
            vid_bytes = fetch_raw_b2_media_uncompressed(vid_url, "VideoGameplay")

            box_ext = "png" if (box_url.lower().endswith(".png") or box_bytes.startswith(b"\x89PNG")) else "jpg"
            scr_ext = "png" if (scr_url.lower().endswith(".png") or scr_bytes.startswith(b"\x89PNG")) else "jpg"

            console.print(f"[dim]  • Box2D Asal: {len(box_bytes)/(1024*1024):.2f} MB ({box_ext.upper()})[/dim]")
            console.print(f"[dim]  • Screenshot Asal: {len(scr_bytes)/(1024*1024):.2f} MB ({scr_ext.upper()})[/dim]")
            console.print(f"[dim]  • Video Gameplay Asal: {len(vid_bytes)/(1024*1024):.2f} MB (MP4)[/dim]")

            tg_client = TelegramShowcaseClient(
                base_url=tg_cfg.bot_api_base_url,
                channel_id=tg_cfg.channel_id,
                group_id=tg_cfg.group_id,
            )

            album_msg_ids = tg_client.send_album_uncompressed(
                box2d_bytes=box_bytes,
                box2d_ext=box_ext,
                scr_bytes=scr_bytes,
                scr_ext=scr_ext,
                caption_html=gen["post1_caption"],
            )
            album_ids_str = ",".join(str(x) for x in album_msg_ids)
            console.print(f"[green]🚀 1/2 Album Gambar Asal diterbitkan ke Channel:[/green] message_id={album_ids_str}")

            time.sleep(2.0)
            video_msg_id = tg_client.send_video_with_buttons_uncompressed(
                video_bytes=vid_bytes,
                filename=f"{game['game_uid']}.mp4",
                caption_html=gen["post2_caption"],
                reply_markup=reply_markup,
            )
            video_id_str = str(video_msg_id)
            console.print(f"[green]🚀 2/2 Video Gameplay ({post2_mode}) diterbitkan ke Channel:[/green] message_id={video_id_str}")

            grp_cmt_id = tg_client.post_comment_in_linked_group_thread(
                channel_post_id=video_msg_id,
                comment_html=gen["group_comment_text"],
            )
            group_cmt_id_str = str(grp_cmt_id) if grp_cmt_id > 0 else "SKIPPED_NO_FORWARD_UPDATE"
            if grp_cmt_id > 0:
                console.print(f"[green]💬 Auto-komen utas Group berjaya:[/green] message_id={group_cmt_id_str}")
        else:
            console.print("[yellow]ℹ️ Mod --dry-run aktif: melangkau penerbitan sebenar ke Telegram.[/yellow]")

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "run_env": run_env,
            "cycle_no": cycle_no,
            "game_uid": str(game["game_uid"]),
            "ss_game_id": str(game.get("ss_game_id") or ""),
            "title": meta["title"],
            "region": meta["region"],
            "lang_code": lang,
            "mood_code": chosen_mood["code"],
            "opener_id": chosen_opener["opener_id"],
            "post2_mode": post2_mode,
            "post1_story_text": gen["story_text"],
            "post1_story_chars": gen["story_chars"],
            "post1_caption": gen["post1_caption"],
            "post2_caption": gen["post2_caption"],
            "group_comment_text": gen["group_comment_text"],
            "shopee_product_code": str(product["product_code"]) if product else "",
            "shopee_url": str(product["shopee_url"]) if product else "",
            "channel_album_msg_ids": album_ids_str,
            "channel_video_msg_id": video_id_str,
            "group_comment_msg_id": group_cmt_id_str,
        }
        store.save_record(final_rec, dry_run=args.dry_run)
        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Siaran Katalog Telegram (V06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Permainan & Bahasa", f"{meta['title']} ({meta['region']}) | {lang} [Cycle #{cycle_no}]")
        tbl.add_row("1/2 Post Album (2 Foto)", f"msg_id={album_ids_str} (Ulasan AI: {gen['story_chars']} aksara)")
        tbl.add_row("2/2 Post Video Gameplay", f"{post2_mode} -> msg_id={video_id_str}")
        tbl.add_row("Utas Komen Group", f"msg_id={group_cmt_id_str}")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("v06_tg_showcase_lock", lock_token)


if __name__ == "__main__":
    main()
