#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN KATALOG VISUAL & VIDEO MASTODON (M06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M06_mastodon_skraper_showcase_poster.py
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
import importlib.util
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple, cast
from urllib.parse import urlparse

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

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


# Import konfigurasi & pengurus B2, Redis daripada F01-F03
fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f02 = _load_module("F02_scraper_b2_proxy_client", ENGINE_F_DIR / "F02_scraper_b2_proxy_client.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

ps2art_redis = f03.ps2art_redis
b2_proxy_client = getattr(f02, "b2_proxy_client", None) or getattr(f02, "scraper_b2_client", None)

MYT = timezone(timedelta(hours=8))

DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

# Pangkalan Data Eksklusif M06 (Baca & Tulis)
MASTODON_SKRAPER_DB_PATH: Path = DATA_DIR / "ps2_mastodon_skraper_history.db"

# Pangkalan Data Luaran (Baca Sahaja ?mode=ro)
SKRAPER_CATALOG_DB_PATH: Path = DATA_DIR / "ps2_skraper_catalog.db"
SHOPEE_PRODUCTS_DB_PATH: Path = DATA_DIR / "ps2_shopee_products.db"
LAST_OUTPUT_JSON: Path = TEMP_DIR / "m06_last_mastodon_showcase.json"

# Maksimum 3 Fail .txt Sahaja di live-engine-mastodon/prompts/
PROMPTS_BM_TXT: Path = PROMPTS_DIR / "m06_prompts_bm.txt"
TEMPLATES_EMOJIS_TXT: Path = PROMPTS_DIR / "m06_templates_emojis.txt"
BM_GUARD_TXT: Path = PROMPTS_DIR / "m06_bm_guard.txt"

MASTODON_ACCESS_TOKEN: str = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
MASTODON_RAW_URL: str = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social").strip()

MASTODON_MAX_TOKENS: int = 2500
MASTODON_MAX_VIDEO_BYTES: int = 38_000_000
MASTODON_URL_CHAR_COST: int = 23
DB_MAX_SPLIT_BYTES: int = 30 * 1024 * 1024  # Auto-split 30MB

# ==============================================================================
# 1. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 HINGGA 0.52)
#    Penalti dilembutkan (1.06 - 1.08) supaya pilihan perkataan BM kekal natural
# ==============================================================================
M06_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "name": "Mod 1 :: Fakta Sinopsis Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.06,
        "enable_thinking": True,
        "style": (
            "Gaya penceritaan berfakta, kemas, dan terus terang berpandukan sinopsis rasmi, "
            "pembangun, penerbit, serta tahun terbitan tanpa menambah rekaan luar."
        ),
    },
    {
        "code": "M2_ULASAN_KOLEKTOR",
        "name": "Mod 2 :: Ulasan Kolektor Retro",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya renungan matang pengumpul konsol PS2 di Malaysia yang menghargai sejarah terbitan, "
            "studio pembangun, mod pemain, dan keunikan permainan ini."
        ),
    },
    {
        "code": "M3_SEMBANG_KOMUNITI",
        "name": "Mod 3 :: Hook Plot & Sembang Santai",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.07,
        "enable_thinking": True,
        "style": (
            "Gaya borak santai yang menyerlahkan misi utama serta cabaran gameplay dalam Bahasa "
            "Melayu Malaysia semula jadi."
        ),
    },
    {
        "code": "M4_NOSTALGIA_2000AN",
        "name": "Mod 4 :: Nostalgia Era 2000-an",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.08,
        "enable_thinking": True,
        "style": (
            "Gaya mesra yang mengimbau suasana ruang tamu dan kedai sewa PS2 era 2000-an berpandukan "
            "fakta sinopsis asal."
        ),
    },
]

METADATA_PADDING_POOL: List[str] = [
    "Judul {genre} terbitan {publisher} pada {release_date_label} ini membuktikan sentuhan kreatif {developer} di konsol PS2.",
    "Dengan sokongan {players_label}, pengalaman bermain {title} versi {region} ini terasa cukup padat dan memuaskan.",
    "Bagi peminat genre {genre} era 2000-an, khazanah keluaran {release_year} ini kekal sebagai koleksi retro yang wajib dikenang.",
    "Kawalan DualShock 2 dan rekaan dunia permainan sebegini sememangnya memberikan identiti tersendiri pada zaman PlayStation 2.",
]

DANGLING_END_WORDS: Tuple[str, ...] = (
    "dan", "atau", "yang", "untuk", "dengan", "tanpa", "jadi", "sebab",
    "kerana", "bila", "kalau", "jika", "pada", "di", "ke", "dari",
    "daripada", "kepada", "seperti", "macam", "supaya", "agar", "serta",
    "dalam", "atas", "bawah", "masa", "ketika", "walaupun", "namun", "tapi",
)

DANGLING_START_WORDS: Tuple[str, ...] = (
    "kerana", "sebab", "dan", "tetapi", "tapi", "namun", "walaupun", "atau", "jadi", "maka", "malah",
)

_RE_META_REFUSAL = re.compile(
    r"(?:\bcikgu\b|\btak\s+boleh\s+buat\b|\btidak\s+dapat\s+memenuhi\b|"
    r"\bsyarat\s+(?:kau|anda|awak)\b|\bperaturan\s+nombor\b|\bbertentangan\b|"
    r"\bmelanggar\b|\bsebagai\s+(?:ai|model|pembantu)\b|\bkau\s+minta\b|"
    r"\banda\s+minta\b|\barahan\s+(?:kau|anda)\b|\bmaaf[,\s]+(?:min|saya|aku)\b)",
    re.IGNORECASE,
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"[\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF]"
)


# ==============================================================================
# 2. PEMUAT 3 FAIL `.TXT` (`m06_prompts_bm.txt`, `m06_templates_emojis.txt`, `m06_bm_guard.txt`)
# ==============================================================================
def load_prompts_txt() -> Dict[str, str]:
    cap_lines: List[str] = []
    int_lines: List[str] = []
    sec = ""
    if PROMPTS_BM_TXT.exists():
        for raw in PROMPTS_BM_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if s.startswith("#"):
                up = s.upper()
                if "[CAPTION_SYSTEM_PROMPT]" in up:
                    sec = "CAP"
                elif "[INTERACTION_SYSTEM_PROMPT]" in up:
                    sec = "INT"
                continue
            if sec == "CAP":
                cap_lines.append(raw)
            elif sec == "INT":
                int_lines.append(raw)

    cap_txt = "\n".join(cap_lines).strip() or (
        "Anda ialah 'min', lelaki Malaysia berusia 35 tahun yang mengendalikan akaun Mastodon 'PS2 Retro Nostalgia'."
    )
    int_txt = "\n".join(int_lines).strip() or cap_txt
    return {"caption_system": cap_txt, "interaction_system": int_txt}


def load_templates_and_emojis_txt() -> Dict[str, Any]:
    p1_tpls: List[str] = []
    shop_tpls: List[str] = []
    inter_tpls: List[str] = []
    emojis: Dict[str, List[str]] = {"RETRO": [], "SHOP": [], "CHAT": []}
    sec = ""

    if TEMPLATES_EMOJIS_TXT.exists():
        for raw in TEMPLATES_EMOJIS_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("#"):
                up = s.upper()
                if "[POST1_MAIN]" in up:
                    sec = "P1"
                elif "[REPLY1_SHOPEE]" in up:
                    sec = "SHOP"
                elif "[REPLY1_INTERACTION]" in up:
                    sec = "INTER"
                elif "[RETRO_EMOJIS]" in up:
                    sec = "E_RETRO"
                elif "[SHOP_EMOJIS]" in up:
                    sec = "E_SHOP"
                elif "[CHAT_EMOJIS]" in up:
                    sec = "E_CHAT"
                continue
            unesc = s.replace("\\n", "\n")
            if sec == "P1":
                p1_tpls.append(unesc)
            elif sec == "SHOP":
                shop_tpls.append(unesc)
            elif sec == "INTER":
                inter_tpls.append(unesc)
            elif sec == "E_RETRO":
                emojis["RETRO"].extend([t.strip() for t in s.split("|") if t.strip()])
            elif sec == "E_SHOP":
                emojis["SHOP"].extend([t.strip() for t in s.split("|") if t.strip()])
            elif sec == "E_CHAT":
                emojis["CHAT"].extend([t.strip() for t in s.split("|") if t.strip()])

    if not p1_tpls:
        p1_tpls = ["{em_a} {story_text} {em_b}\n\n{hashtags}"]
    if not shop_tpls:
        shop_tpls = [
            "{em_a} {cont_text} Nak layan {title} & koleksi klasik PS2 di rumah tanpa pening cakera calar? Semak {product_name} kat Shopee:\n👉 {shopee_url} {em_b}\n\n{hashtags}"
        ]
    if not inter_tpls:
        inter_tpls = [
            "{em_a} {cont_text} Siapa kat sini pernah layan {title} ({release_year}) masa zaman PS2 dulu, dan bahagian mana paling melekat di ingatan? {em_b}\n\n{hashtags}"
        ]
    if not emojis["RETRO"]:
        emojis["RETRO"] = ["🎮", "🕹️", "📀", "📺", "💾", "🏆"]
    if not emojis["SHOP"]:
        emojis["SHOP"] = ["🛒", "📦", "✨", "🔥"]
    if not emojis["CHAT"]:
        emojis["CHAT"] = ["💬", "🤔", "😄", "🌟"]

    return {
        "post1_templates": p1_tpls,
        "shop_templates": shop_tpls,
        "interaction_templates": inter_tpls,
        "emojis": emojis,
    }


def load_bm_guard_txt() -> Dict[str, Any]:
    phrases: List[Tuple[re.Pattern[str], str]] = []
    words: List[Tuple[re.Pattern[str], str]] = []
    forbidden: set = set()
    sec = ""

    if BM_GUARD_TXT.exists():
        for raw in BM_GUARD_TXT.read_text(encoding="utf-8", errors="ignore").splitlines():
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
                    t_clean = tok.strip().lower()
                    if t_clean:
                        forbidden.add(t_clean)

    return {"phrases": phrases, "words": words, "forbidden": forbidden}


BM_GUARD_RULES = load_bm_guard_txt()


def normalize_mojibake(text: str) -> str:
    if not text:
        return ""
    fixes = {
        "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"', "â€": '"',
        "â€“": "-", "â€”": "-", "â€¦": "...",
        "’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "...",
    }
    out = text.replace("\xa0", " ")
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def clean_narrative_bm(raw_text: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text or "", flags=re.IGNORECASE)
    txt = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", txt)
    txt = normalize_mojibake(txt)
    txt = re.sub(
        r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
        "",
        txt,
    )
    txt = re.sub(r"#\w+", "", txt)
    txt = txt.strip().strip('"').strip("'")
    txt = re.sub(
        r"^(?:kapsyen|cerita|ulasan|balasan|hasil|output|post|ayat|komen|admin|min)\s*[:\-]\s*",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"^(?:halo\s+|hai\s+|hey\s+)?geng[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"^(?:maklum\s+tak|salam\s+sejahtera)[,!.\s]+", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", txt).replace("*", "")

    for pat, rep in BM_GUARD_RULES["phrases"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)
    for pat, rep in BM_GUARD_RULES["words"]:
        txt = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), txt)

    txt = re.sub(r"\b(?:aku|saya)\b", lambda m: _preserve_case(m.group(0), "min"), txt, flags=re.IGNORECASE)
    txt = re.sub(r"\b(?:min|admin)\s+(?:min|admin)\b", "min", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s+([,.!?])", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt and txt[0].islower():
        txt = txt[0].upper() + txt[1:]
    return txt


def validate_narrative_bm(text: str, disallow_dangling_start: bool = False) -> Tuple[bool, str]:
    if not text or len(text.strip()) < 55:
        return False, "TERLALU_PENDEK"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"
    if _RE_META_REFUSAL.search(text):
        return False, "META_REFUSAL_AI"

    tokens = re.findall(r"[A-Za-z]+", text.lower())
    freq: Dict[str, int] = {}
    for tok in tokens:
        if tok in BM_GUARD_RULES["forbidden"]:
            return False, f"PERKATAAN_DITOLAK:{tok}"
        if len(tok) >= 7 and tok.endswith(("eran", "nyeran", "nyalahin")):
            return False, f"IMBUHAN_PELIK:{tok}"
        if len(tok) > 4:
            freq[tok] = freq.get(tok, 0) + 1
            if freq[tok] > 5:
                return False, f"ULANGAN_BERLEBIHAN:{tok}"

    if disallow_dangling_start and tokens and tokens[0] in DANGLING_START_WORDS:
        return False, f"AYAT_PERMULAAN_TERGANTUNG:{tokens[0]}"

    return True, "OK"


# ==============================================================================
# 3. FUNGSI PEMBANTU MASTODON & EKSTRAK METADATA KATALOG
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


def compute_char_target_band(server_limit: int) -> Tuple[int, int]:
    if server_limit <= 500:
        return 430, min(480, server_limit - 10)
    if server_limit >= 1500:
        return 450, min(750, server_limit - 20)
    hi = max(430, min(server_limit - 15, int(server_limit * 0.65)))
    return 430, hi


def effective_mastodon_length(text: str) -> int:
    replaced = re.sub(r"https?://\S+", "X" * MASTODON_URL_CHAR_COST, text or "")
    return len(replaced)


def build_mastodon_hashtags(genre_primary: str) -> str:
    g_clean = re.sub(r"[^A-Za-z0-9]", "", genre_primary.title())
    genre_tag = f"#PS2{g_clean}" if g_clean and len(g_clean) <= 14 else "#PlayStation2"
    if genre_tag.lower() in ("#ps2retro", "#ps2retrops2"):
        genre_tag = "#PlayStation2"
    return f"#PS2Malaysia #RetroGaming {genre_tag}"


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


def trim_to_complete_sentence(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if effective_mastodon_length(cleaned) <= max_chars:
        stripped = cleaned.strip()
        if stripped and stripped[-1] in ".!?":
            words = re.findall(r"[a-zA-Z0-9\-]+", stripped[:-1].lower())
            if not words or words[-1] not in DANGLING_END_WORDS:
                return stripped

    limit_idx = min(len(cleaned), max_chars)
    while limit_idx > 40 and effective_mastodon_length(cleaned[:limit_idx]) > max_chars:
        limit_idx -= 1
    sliced = cleaned[:limit_idx]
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


def _clean_skraper_title(raw_title: str) -> str:
    t = normalize_mojibake(raw_title)
    t = re.sub(r"^(.*?)\s*,\s*(The|A|An)$", r"\2 \1", t, flags=re.IGNORECASE)
    return t.strip()


def _extract_rich_game_metadata(game: Dict[str, Any]) -> Dict[str, str]:
    title = str(game.get("clean_title") or _clean_skraper_title(str(game.get("title") or ""))).strip()
    region = str(game.get("region") or "USA").strip()
    year = str(game.get("release_year") or "Era PS2").strip()
    rel_date = str(game.get("release_date") or "").strip()
    rel_date_label = rel_date if len(rel_date) >= 7 else f"tahun {year}"

    developer = normalize_mojibake(str(game.get("developer") or "")) or "pembangun klasik"
    publisher = normalize_mojibake(str(game.get("publisher") or "")) or developer

    raw_genre = str(game.get("genre") or "Retro PS2").strip()
    genre_parts = list(dict.fromkeys(g.strip() for g in raw_genre.split(",") if g.strip()))
    genre_full = ", ".join(genre_parts) if genre_parts else "Retro PS2"
    genre_primary = genre_parts[0] if genre_parts else "Retro PS2"

    raw_alt = normalize_mojibake(str(game.get("alt_titles") or ""))
    alt_first = ""
    if raw_alt:
        alt_candidates = [a.strip() for a in raw_alt.split("|") if a.strip() and a.strip().lower() != title.lower()]
        if alt_candidates:
            alt_first = alt_candidates[0]

    raw_players = str(game.get("players") or "").strip()
    players_label = "mod solo 1 pemain" if (not raw_players or raw_players == "1") else f"mod {raw_players} pemain"

    try:
        rating_val = float(game.get("rating") or 0.0)
    except Exception:
        rating_val = 0.0
    rating_label = f"{rating_val * 10:.1f}/10" if rating_val > 0.0 else "Tiada rekod"

    raw_syn = normalize_mojibake(str(game.get("synopsis_en") or ""))
    alt_line = f"- Tajuk Alternatif: {alt_first}\n" if alt_first else ""
    rating_line = f"- Penarafan Arkib: {rating_label}\n" if rating_label != "Tiada rekod" else ""
    fact_sheet = (
        f"- Tajuk Rasmi: {title} ({region})\n"
        f"{alt_line}"
        f"- Tarikh / Tahun Terbitan: {rel_date_label}\n"
        f"- Pembangun: {developer} | Penerbit: {publisher}\n"
        f"- Genre: {genre_full} | Bilangan Pemain: {players_label}\n"
        f"{rating_line}"
        f"- Sinopsis Rasmi: {raw_syn[:1100]}"
    )

    return {
        "title": title,
        "alt_title": alt_first,
        "region": region,
        "year": year,
        "release_date_label": rel_date_label,
        "developer": developer,
        "publisher": publisher,
        "genre_full": genre_full,
        "genre_primary": genre_primary,
        "players_raw": raw_players or "1",
        "players_label": players_label,
        "rating_label": rating_label,
        "synopsis_clean": raw_syn[:1100],
        "fact_sheet": fact_sheet,
    }


# ==============================================================================
# 4. PANGKALAN DATA EKSKLUSIF M06 (BACA/TULIS DB SENDIRI + READ-ONLY DB LUAR)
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


class MastodonSkraperStore:
    """
    - Baca & Tulis: `data/ps2_mastodon_skraper_history.db` sahaja (data minimum + auto-split 30MB).
    - Baca Sahaja (?mode=ro): `data/ps2_skraper_catalog.db` & `data/ps2_shopee_products.db`.
    """

    def __init__(self, db_path: Path = MASTODON_SKRAPER_DB_PATH, split_limit_bytes: int = DB_MAX_SPLIT_BYTES) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.split_limit_bytes = split_limit_bytes
        self._init_db()
        self._split_if_exceeds_30mb()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mastodon_skraper_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    cycle_no INTEGER NOT NULL DEFAULT 1,
                    game_uid TEXT NOT NULL,
                    title TEXT NOT NULL,
                    mood_code TEXT NOT NULL,
                    post_type TEXT NOT NULL,
                    post1_text TEXT NOT NULL,
                    post1_chars INTEGER NOT NULL DEFAULT 0,
                    reply1_text TEXT NOT NULL,
                    reply1_chars INTEGER NOT NULL DEFAULT 0,
                    shopee_product_code TEXT DEFAULT '',
                    post1_status_id TEXT DEFAULT '',
                    reply1_status_id TEXT DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msh_cycle_uid ON mastodon_skraper_history(cycle_no, game_uid)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_msh_epoch ON mastodon_skraper_history(posted_epoch DESC)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def _next_split_archive_path(self) -> Path:
        stem = self.db_path.stem
        parent = self.db_path.parent
        idx = 1
        while True:
            cand = parent / f"{stem}_part{idx:02d}.db"
            if not cand.exists():
                return cand
            idx += 1

    def _split_if_exceeds_30mb(self) -> None:
        _clean_wal(self.db_path)
        if not self.db_path.exists() or self.db_path.stat().st_size < self.split_limit_bytes:
            return
        archive_path = self._next_split_archive_path()
        conn = sqlite3.connect(str(self.db_path))
        try:
            total_rows = conn.execute("SELECT COUNT(*) FROM mastodon_skraper_history").fetchone()[0]
            if int(total_rows) <= 20:
                return
            cutoff_row = conn.execute(
                "SELECT id FROM mastodon_skraper_history ORDER BY id DESC LIMIT 1 OFFSET 19"
            ).fetchone()
            if not cutoff_row:
                return
            cutoff_id = int(cutoff_row[0])

            arc_conn = sqlite3.connect(str(archive_path))
            try:
                arc_conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS mastodon_skraper_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        posted_at_iso TEXT NOT NULL,
                        posted_epoch INTEGER NOT NULL,
                        cycle_no INTEGER NOT NULL DEFAULT 1,
                        game_uid TEXT NOT NULL,
                        title TEXT NOT NULL,
                        mood_code TEXT NOT NULL,
                        post_type TEXT NOT NULL,
                        post1_text TEXT NOT NULL,
                        post1_chars INTEGER NOT NULL DEFAULT 0,
                        reply1_text TEXT NOT NULL,
                        reply1_chars INTEGER NOT NULL DEFAULT 0,
                        shopee_product_code TEXT DEFAULT '',
                        post1_status_id TEXT DEFAULT '',
                        reply1_status_id TEXT DEFAULT ''
                    )
                    """
                )
                old_rows = conn.execute(
                    """
                    SELECT posted_at_iso, posted_epoch, cycle_no, game_uid, title,
                           mood_code, post_type, post1_text, post1_chars, reply1_text,
                           reply1_chars, shopee_product_code, post1_status_id, reply1_status_id
                    FROM mastodon_skraper_history
                    WHERE id < ?
                    ORDER BY id ASC
                    """,
                    (cutoff_id,),
                ).fetchall()
                if old_rows:
                    arc_conn.executemany(
                        """
                        INSERT INTO mastodon_skraper_history (
                            posted_at_iso, posted_epoch, cycle_no, game_uid, title,
                            mood_code, post_type, post1_text, post1_chars, reply1_text,
                            reply1_chars, shopee_product_code, post1_status_id, reply1_status_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        old_rows,
                    )
                    arc_conn.commit()
                    conn.execute("DELETE FROM mastodon_skraper_history WHERE id < ?", (cutoff_id,))
                    conn.commit()
            finally:
                arc_conn.close()
            conn.execute("VACUUM;")
            conn.commit()
            console.print(
                f"[cyan]📦 DB melebihi 30MB: rekod lama dipindahkan ke {archive_path.name} & DB utama dikecilkan.[/cyan]"
            )
        finally:
            conn.close()
        _clean_wal(self.db_path)
        _clean_wal(archive_path)

    def get_current_cycle(self) -> int:
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute("SELECT MAX(cycle_no) FROM mastodon_skraper_history").fetchone()
            return max(1, int(row[0])) if (row and row[0] is not None) else 1
        finally:
            conn.close()

    def get_posted_uids_in_cycle(self, cycle_no: int) -> set:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT DISTINCT game_uid FROM mastodon_skraper_history WHERE cycle_no = ?",
                (cycle_no,),
            ).fetchall()
            return {str(r[0]) for r in rows if r and r[0]}
        finally:
            conn.close()

    def get_recent_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM mastodon_skraper_history ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def select_next_game_readonly(self, forced_title: str = "") -> Tuple[Optional[Dict[str, Any]], int]:
        if not SKRAPER_CATALOG_DB_PATH.exists():
            raise FileNotFoundError(f"Katalog Skraper tidak ditemui: {SKRAPER_CATALOG_DB_PATH}")

        cycle_no = self.get_current_cycle()
        posted_uids = self.get_posted_uids_in_cycle(cycle_no)

        ro_uri = f"file:{SKRAPER_CATALOG_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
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
                  AND LENGTH(TRIM(box2d_proxy_url)) > 10
                  AND LENGTH(TRIM(screenshot_proxy_url)) > 10
                  AND LENGTH(TRIM(synopsis_en)) >= 50
                ORDER BY RANDOM()
                LIMIT 80
                """
            ).fetchall()

            unposted = [dict(r) for r in rows if str(r["game_uid"]) not in posted_uids]
            if not unposted and rows:
                total_ready = conn.execute(
                    """
                    SELECT COUNT(*) FROM skraper_games
                    WHERE catalog_status = 'READY'
                      AND box2d_uploaded = 1
                      AND screenshot_uploaded = 1
                    """
                ).fetchone()[0]
                if len(posted_uids) >= int(total_ready):
                    cycle_no += 1
                unposted = [dict(r) for r in rows]

            if not unposted:
                return None, cycle_no

            chosen = random.choice(unposted)
            chosen["clean_title"] = _clean_skraper_title(str(chosen["title"]))
            return chosen, cycle_no
        finally:
            conn.close()

    def pick_shopee_product_readonly(self, recent: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not SHOPEE_PRODUCTS_DB_PATH.exists():
            return None
        last_code = str(recent[0].get("shopee_product_code", "")) if recent else ""
        ro_uri = f"file:{SHOPEE_PRODUCTS_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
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
            return None

        pool = [r for r in rows if str(r["product_code"]) != last_code] or rows
        by_code = {str(r["product_code"]): r for r in pool}
        picked_id = ps2art_redis.pick_least_used_item(
            pool_name="m06_mstdn_shop_ids",
            candidate_ids=list(by_code.keys()),
            exclude_ids=[last_code] if last_code else [],
        )
        return by_code.get(picked_id or "", pool[0])

    def save_record(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            existing_cols = [
                str(r[1])
                for r in conn.execute("PRAGMA table_info(mastodon_skraper_history)").fetchall()
                if str(r[1]) != "id"
            ]
            col_values: Dict[str, Any] = {
                "posted_at_iso": rec["posted_at_iso"],
                "posted_epoch": rec["posted_epoch"],
                "cycle_no": rec["cycle_no"],
                "game_uid": rec["game_uid"],
                "ss_game_id": rec.get("ss_game_id", ""),
                "title": rec["title"],
                "region": rec.get("region", ""),
                "mood_code": rec["mood_code"],
                "post_type": rec["post_type"],
                "post1_text": rec["post1_text"],
                "post1_chars": rec.get("post1_chars", effective_mastodon_length(rec["post1_text"])),
                "reply1_text": rec["reply1_text"],
                "reply1_chars": rec.get("reply1_chars", effective_mastodon_length(rec["reply1_text"])),
                "shopee_product_code": rec.get("shopee_product_code", ""),
                "shopee_url": rec.get("shopee_url", ""),
                "post1_status_id": rec.get("post1_status_id", ""),
                "post1_status_url": rec.get("post1_status_url", ""),
                "reply1_status_id": rec.get("reply1_status_id", ""),
                "reply1_status_url": rec.get("reply1_status_url", ""),
            }
            insert_cols = [c for c in existing_cols if c in col_values]
            placeholders = ", ".join(["?"] * len(insert_cols))
            cols_sql = ", ".join(insert_cols)
            vals = tuple(col_values[c] for c in insert_cols)
            conn.execute(
                f"INSERT INTO mastodon_skraper_history ({cols_sql}) VALUES ({placeholders})",
                vals,
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)
        self._split_if_exceeds_30mb()


# ==============================================================================
# 5. ENJIN LLM STATELESS (`1 TUGASAN = 1 PANGGILAN` + `LLM.RESET()` + THINKING 2500)
# ==============================================================================
def load_qwen_llm() -> Any:
    from llama_cpp import Llama

    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])
    if model_path.exists():
        console.print(f"[cyan]🧠 Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(
            model_path=str(model_path),
            n_ctx=4096,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )
    console.print(f"[yellow]⏳ Memuat turun model dari Hugging Face ({gguf_info['hf_repo_id']})...[/yellow]")
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=4096,
        n_threads=4,
        verbose=False,
    )


def _call_llm_stateless_single_task(
    llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    max_tokens: int = MASTODON_MAX_TOKENS,
) -> str:
    """1 tugasan = 1 panggilan terasing secara stateless dengan llm.reset() dan THINKING 2500 token."""
    llm.reset()
    use_thinking = bool(mood.get("enable_thinking", True))
    sys_msg = system_prompt.strip()
    usr_msg = (
        f"{user_prompt.strip()}\n\n"
        "(Fikirkan susunan idea dan pemilihan perkataan Bahasa Melayu Malaysia yang paling "
        "semula jadi secara ringkas dalam <think>...</think> dahulu, kemudian terus tulis "
        "jawapan akhir sahaja selepas </think>.)"
    )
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
    _chat_fn: Any = cast(Any, llm.create_chat_completion)
    try:
        resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": use_thinking})
    except TypeError:
        resp = _chat_fn(**call_kwargs)
    return str(resp["choices"][0]["message"].get("content") or "")


def generate_mastodon_thread_content(
    llm: Any,
    mood: Dict[str, Any],
    game: Dict[str, Any],
    post_type: str,
    product: Optional[Dict[str, Any]],
    prompts_bundle: Dict[str, str],
    tpl_bundle: Dict[str, Any],
    server_char_limit: int,
) -> Tuple[str, str]:
    target_min, target_max = compute_char_target_band(server_char_limit)
    meta = _extract_rich_game_metadata(game)
    title = meta["title"]
    year = meta["year"]
    genre = meta["genre_primary"]
    hashtags = build_mastodon_hashtags(genre)

    emojis = tpl_bundle["emojis"]
    em1_a = random.choice(emojis["RETRO"])
    em1_b_pool = [e for e in emojis["RETRO"] if e != em1_a] or emojis["RETRO"]
    em1_b = random.choice(em1_b_pool)

    em2_a_pool = [e for e in emojis["RETRO"] if e != em1_a] or emojis["RETRO"]
    em2_a = random.choice(em2_a_pool)
    em2_b = random.choice(emojis["SHOP"] if post_type == "PROMO_SHOP_REPLY" else emojis["CHAT"])

    frame1_cost = effective_mastodon_length(f"{em1_a}  {em1_b}\n\n{hashtags}")
    max_story_chars = max(220, min(target_max, server_char_limit - 6) - frame1_cost)
    min_story_chars = max(180, target_min - frame1_cost)

    sys_cap = (
        f"{prompts_bundle['caption_system']}\n\n"
        f"MOD GAYA PENULISAN ({mood['name']}): {mood['style']}"
    )
    usr_cap = (
        f"MAKLUMAT LENGKAP KATALOG PS2:\n{meta['fact_sheet']}\n\n"
        f"Tulis ulasan sinopsis lengkap Bahasa Melayu Malaysia ({min_story_chars} hingga {max_story_chars} aksara) "
        f"supaya apabila digabung dengan emoji dan hashtag ia berada dalam julat {target_min}-{target_max} aksara:"
    )

    story_body = ""
    for attempt in range(1, 6):
        raw_s = _call_llm_stateless_single_task(
            llm=llm,
            system_prompt=sys_cap,
            user_prompt=usr_cap,
            mood=mood,
            max_tokens=MASTODON_MAX_TOKENS,
        )
        cleaned_s = clean_narrative_bm(raw_s)
        fitted_s = trim_to_complete_sentence(cleaned_s, max_chars=max_story_chars)
        ok_s, reason_s = validate_narrative_bm(fitted_s, disallow_dangling_start=False)
        if not ok_s:
            console.print(f"[yellow]⚠️ Cubaan Post #1 #{attempt} ditolak ({reason_s}), menjana semula...[/yellow]")
            continue
        if effective_mastodon_length(fitted_s) > effective_mastodon_length(story_body):
            story_body = fitted_s
        if effective_mastodon_length(fitted_s) >= min_story_chars:
            break

    if not story_body:
        story_body = trim_to_complete_sentence(
            f"Menelusuri {title} ({year}) terbitan {meta['publisher']} dan dibangunkan oleh {meta['developer']}, "
            f"judul {meta['genre_full']} versi {meta['region']} ini menawarkan pengalaman {meta['players_label']} "
            f"yang cukup mengasyikkan di konsol PlayStation 2.",
            max_chars=max_story_chars,
        )

    if effective_mastodon_length(story_body) < min_story_chars:
        pads = list(METADATA_PADDING_POOL)
        random.shuffle(pads)
        for pad_tpl in pads:
            pad_sent = pad_tpl.format(
                title=title,
                genre=genre,
                release_year=year,
                release_date_label=meta["release_date_label"],
                developer=meta["developer"],
                publisher=meta["publisher"],
                players_label=meta["players_label"],
                region=meta["region"],
            ).strip()
            cand = f"{story_body} {pad_sent}".strip()
            if effective_mastodon_length(cand) <= max_story_chars:
                story_body = cand
                if effective_mastodon_length(story_body) >= min_story_chars:
                    break

    p1_tpl = random.choice(tpl_bundle["post1_templates"])
    post1_text = p1_tpl.format(
        em_a=em1_a,
        em_b=em1_b,
        story_text=story_body,
        hashtags=hashtags,
    ).strip()
    if effective_mastodon_length(post1_text) > min(target_max, server_char_limit - 5):
        post1_text = trim_to_complete_sentence(post1_text, max_chars=min(target_max, server_char_limit - 5))

    # --- Panggilan Stateless #2: Sambungan Cerita & Mekanik untuk Klip Video (Reply #1) ---
    sys_cont = (
        f"{prompts_bundle['interaction_system']}\n\n"
        f"MOD GAYA PENULISAN ({mood['name']}): {mood['style']}"
    )
    usr_cont = (
        f"MAKLUMAT GAMEPLAY PS2:\n{meta['fact_sheet']}\n"
        f"- Ulasan Pos Utama: {story_body}\n\n"
        "Tulis 1 hingga 2 ayat sambungan yang lengkap (125 hingga 185 aksara) mengenai aksi atau mekanik "
        "permainan untuk klip video gameplay tanpa mengulang ayat pos utama:"
    )

    cont_text = ""
    for attempt in range(1, 6):
        raw_c = _call_llm_stateless_single_task(
            llm=llm,
            system_prompt=sys_cont,
            user_prompt=usr_cont,
            mood=mood,
            max_tokens=MASTODON_MAX_TOKENS,
        )
        cleaned_c = clean_narrative_bm(raw_c)
        fitted_c = trim_to_complete_sentence(cleaned_c, max_chars=190)
        ok_c, reason_c = validate_narrative_bm(fitted_c, disallow_dangling_start=True)
        if not ok_c:
            console.print(f"[yellow]⚠️ Cubaan Reply #1 #{attempt} ditolak ({reason_c}), menjana semula...[/yellow]")
            continue
        if len(fitted_c) >= 85:
            cont_text = fitted_c
            break

    if not cont_text:
        cont_text = (
            f"Dalam sedutan gameplay sebenar {title} di PlayStation 2 ni, rentak aksi serta kawalan "
            f"permainannya dengan {meta['players_label']} kekal menggamit nostalgia era 2000-an."
        )

    if post_type == "PROMO_SHOP_REPLY" and product:
        p_name = format_shopee_short_label(product)
        s_url = str(product.get("shopee_url") or "").strip()
        shop_tpl = random.choice(tpl_bundle["shop_templates"])
        reply1_text = shop_tpl.format(
            em_a=em2_a,
            em_b=em2_b,
            title=title,
            genre=genre,
            release_year=year,
            cont_text=cont_text,
            product_name=p_name,
            shopee_url=s_url,
            hashtags=hashtags,
        ).strip()
    else:
        inter_tpl = random.choice(tpl_bundle["interaction_templates"])
        reply1_text = inter_tpl.format(
            em_a=em2_a,
            em_b=em2_b,
            title=title,
            genre=genre,
            release_year=year,
            cont_text=cont_text,
            hashtags=hashtags,
        ).strip()

    if effective_mastodon_length(reply1_text) > min(target_max, server_char_limit - 5):
        reply1_text = trim_to_complete_sentence(reply1_text, max_chars=min(target_max, server_char_limit - 5))

    return post1_text, reply1_text


# ==============================================================================
# 6. MUAT TURUN ASET ASAL B2 (TANPA COMPRESS) & KLIEN REST API MASTODON
# ==============================================================================
def _fetch_asset_via_f02_or_http(url: str, label: str) -> bytes:
    clean_url = (url or "").strip()
    if not clean_url:
        raise ValueError(f"URL kosong untuk {label}")
    if b2_proxy_client is not None:
        for fn_name in ("download_bytes", "fetch_bytes", "get_bytes", "download_from_proxy"):
            fn = getattr(b2_proxy_client, fn_name, None)
            if callable(fn):
                try:
                    data = fn(clean_url)
                    if isinstance(data, (bytes, bytearray)) and len(data) > 0:
                        return bytes(data)
                except Exception:
                    pass
    resp = requests.get(clean_url, timeout=90)
    resp.raise_for_status()
    return resp.content


class MastodonClient:
    def __init__(self, base_url: str, access_token: str) -> None:
        if not access_token:
            raise RuntimeError("PS2N_MASTODON_ACCESS_TOKEN tiada dalam persekitaran / .env.local.")
        self.base_url = normalize_mastodon_base_url(base_url)
        self.access_token = access_token.strip()
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        self.max_characters: int = 500
        self.acct: str = ""

    def verify_and_detect_limits(self) -> Dict[str, Any]:
        acc_resp = requests.get(f"{self.base_url}/api/v1/accounts/verify_credentials", headers=self.headers, timeout=20)
        acc_resp.raise_for_status()
        acc = acc_resp.json()
        host = urlparse(self.base_url).netloc
        self.acct = f"@{acc.get('username', '')}@{host}"

        try:
            inst_resp = requests.get(f"{self.base_url}/api/v2/instance", headers=self.headers, timeout=15)
            if inst_resp.status_code == 200:
                inst = inst_resp.json()
                mc = ((inst.get("configuration") or {}).get("statuses") or {}).get("max_characters")
                if mc and int(mc) > 0:
                    self.max_characters = int(mc)
        except Exception:
            pass
        return acc

    def upload_media(
        self,
        file_bytes: bytes,
        *,
        filename: str,
        mime_type: str,
        description: str,
    ) -> str:
        up_url = f"{self.base_url}/api/v2/media"
        resp = requests.post(
            up_url,
            headers={"Authorization": f"Bearer {self.access_token}"},
            files={"file": (filename, file_bytes, mime_type)},
            data={"description": description[:1500]},
            timeout=120,
        )
        if resp.status_code == 404:
            resp = requests.post(
                f"{self.base_url}/api/v1/media",
                headers={"Authorization": f"Bearer {self.access_token}"},
                files={"file": (filename, file_bytes, mime_type)},
                data={"description": description[:1500]},
                timeout=120,
            )
        resp.raise_for_status()
        data = resp.json()
        media_id = str(data.get("id") or "").strip()
        if not media_id:
            raise RuntimeError(f"Tiada media id dipulangkan Mastodon: {json.dumps(data)}")

        if resp.status_code == 202:
            for _ in range(25):
                time.sleep(2.0)
                chk = requests.get(f"{self.base_url}/api/v1/media/{media_id}", headers=self.headers, timeout=20)
                if chk.status_code == 200:
                    break
        return media_id

    def publish_status(
        self,
        *,
        status_text: str,
        media_ids: Optional[List[str]] = None,
        in_reply_to_id: Optional[str] = None,
    ) -> Dict[str, str]:
        payload: Dict[str, Any] = {
            "status": status_text,
            "language": "ms",
            "visibility": "public",
        }
        if media_ids:
            payload["media_ids"] = media_ids[:4]
        if in_reply_to_id:
            payload["in_reply_to_id"] = str(in_reply_to_id)

        resp = requests.post(
            f"{self.base_url}/api/v1/statuses",
            headers={**self.headers, "Content-Type": "application/json"},
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "id": str(data.get("id") or ""),
            "url": str(data.get("url") or ""),
        }


# ==============================================================================
# 7. ORKESTRATOR UTAMA CLI (`M06`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="M06: Penerbit Bebenang Katalog PS2 ke Mastodon (3 Media Asal B2 + 3 Fail Prompts .txt)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa terbit ke Mastodon.")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk permainan tertentu.")
    parser.add_argument(
        "--post-type",
        type=str,
        default="",
        help="Paksa mod Reply #1: PROMO_SHOP_REPLY atau INTERACTION_REPLY.",
    )
    parser.add_argument(
        "--no-video",
        action="store_true",
        help="Langkau muat naik klip video gameplay .mp4 pada Reply #1.",
    )
    args = parser.parse_args()

    t_start = time.time()
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("m06_mstdn_lock", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses M06 sedang berjalan. Larian ini dibatalkan.[/yellow]")
            return

    try:
        now_myt = datetime.now(tz=MYT)
        now_epoch = int(now_myt.timestamp())
        store = MastodonSkraperStore(MASTODON_SKRAPER_DB_PATH, split_limit_bytes=DB_MAX_SPLIT_BYTES)
        recent = store.get_recent_history(limit=15)
        prompts_bundle = load_prompts_txt()
        tpl_bundle = load_templates_and_emojis_txt()

        client = MastodonClient(base_url=MASTODON_RAW_URL, access_token=MASTODON_ACCESS_TOKEN)
        server_char_limit = 500
        acct_label = f"@ps2retro@{urlparse(client.base_url).netloc}"
        if not args.dry_run:
            client.verify_and_detect_limits()
            server_char_limit = client.max_characters
            acct_label = client.acct

        t_min, t_max = compute_char_target_band(server_char_limit)

        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: MASTODON CATALOG SHOWCASE THREAD (M06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'LIVE MASTODON'} | Akaun: {acct_label}\n"
                f"Had Pelayan: {server_char_limit} aksara (Sasaran: {t_min}-{t_max} aksara) | "
                f"Thinking: {MASTODON_MAX_TOKENS} tok | DB Split: 30MB ({MASTODON_SKRAPER_DB_PATH.name})[/dim]",
                border_style="cyan",
            )
        )

        game, cycle_no = store.select_next_game_readonly(forced_title=args.game)
        if not game:
            console.print("[bold red]❌ Tiada tajuk permainan lengkap ditemui dalam katalog baca-sahaja.[/bold red]")
            sys.exit(1)

        if args.post_type.upper() in ("PROMO_SHOP_REPLY", "INTERACTION_REPLY"):
            post_type = args.post_type.upper()
        else:
            last_5 = [str(r.get("post_type", "")) for r in recent[:5]]
            if len(last_5) >= 4 and last_5.count("INTERACTION_REPLY") == 0:
                post_type = "INTERACTION_REPLY"
            else:
                post_type = "PROMO_SHOP_REPLY" if random.random() < 0.70 else "INTERACTION_REPLY"

        product: Optional[Dict[str, Any]] = None
        if post_type == "PROMO_SHOP_REPLY":
            product = store.pick_shopee_product_readonly(recent=recent)
            if not product:
                post_type = "INTERACTION_REPLY"

        last_mood = str(recent[0].get("mood_code", "")) if recent else ""
        avail_moods = [m for m in M06_4_MOOD_PRESETS if m["code"] != last_mood] or M06_4_MOOD_PRESETS
        chosen_mood = random.choice(avail_moods)

        llm = load_qwen_llm()
        try:
            post1_text, reply1_text = generate_mastodon_thread_content(
                llm=llm,
                mood=chosen_mood,
                game=game,
                post_type=post_type,
                product=product,
                prompts_bundle=prompts_bundle,
                tpl_bundle=tpl_bundle,
                server_char_limit=server_char_limit,
            )
        finally:
            try:
                if hasattr(llm, "close"):
                    llm.close()
            except Exception:
                pass
            del llm
            gc.collect()

        c1 = effective_mastodon_length(post1_text)
        c2 = effective_mastodon_length(reply1_text)

        console.print(
            Panel(
                f"[bold yellow]1/2 POST UTAMA (Album Box 2D + Screenshot | {c1}/{server_char_limit} aksara):[/bold yellow]\n"
                f"[white]{post1_text}[/white]\n\n"
                f"[bold green]2/2 REPLY #1 ({post_type} | {c2}/{server_char_limit} aksara):[/bold green]\n"
                f"[cyan]{reply1_text}[/cyan]",
                title=f"Pratonton Bebenang Mastodon :: {game['clean_title']} ({game['region']}) [Cycle #{cycle_no}]",
                border_style="green",
            )
        )

        if args.dry_run:
            console.print("[bold green]✅ Simulasi --dry-run M06 selesai tanpa terbit ke Mastodon.[/bold green]")
            return

        console.print("[cyan]⏳ Memuat turun & memuat naik aset gambar asal dari B2 ke Mastodon (tanpa compress)...[/cyan]")
        box_url = str(game["box2d_proxy_url"]).strip()
        scr_url = str(game["screenshot_proxy_url"]).strip()
        box_raw = _fetch_asset_via_f02_or_http(box_url, "Box2D")
        scr_raw = _fetch_asset_via_f02_or_http(scr_url, "Screenshot")

        box_is_png = box_url.lower().endswith(".png") or box_raw.startswith(b"\x89PNG")
        scr_is_png = scr_url.lower().endswith(".png") or scr_raw.startswith(b"\x89PNG")

        console.print(f"[dim]  • Imej Box2D Asal: {len(box_raw)/1024:.1f} KB ({'PNG' if box_is_png else 'JPEG'})[/dim]")
        console.print(f"[dim]  • Imej Screenshot Asal: {len(scr_raw)/1024:.1f} KB ({'PNG' if scr_is_png else 'JPEG'})[/dim]")

        m_box = client.upload_media(
            box_raw,
            filename=f"{game['game_uid']}_box2d.{'png' if box_is_png else 'jpg'}",
            mime_type="image/png" if box_is_png else "image/jpeg",
            description=f"Kulit kotak depan {game['clean_title']} ({game['region']}) PlayStation 2",
        )
        m_scr = client.upload_media(
            scr_raw,
            filename=f"{game['game_uid']}_screen.{'png' if scr_is_png else 'jpg'}",
            mime_type="image/png" if scr_is_png else "image/jpeg",
            description=f"Paparan permainan {game['clean_title']} di PlayStation 2",
        )

        p1_res = client.publish_status(
            status_text=post1_text,
            media_ids=[m_box, m_scr],
            in_reply_to_id=None,
        )
        console.print(f"[green]🚀 1/2 Post Utama diterbitkan:[/green] {p1_res.get('url') or p1_res.get('id')}")

        r1_media_ids: List[str] = []
        vid_url = str(game.get("video_proxy_url") or "").strip()
        if (not args.no_video) and vid_url:
            try:
                vid_bytes = _fetch_asset_via_f02_or_http(vid_url, "VideoGameplay")
                if 4096 <= len(vid_bytes) <= MASTODON_MAX_VIDEO_BYTES:
                    console.print(f"[dim]  • Video Gameplay Asal: {len(vid_bytes)/1024:.1f} KB (MP4)[/dim]")
                    m_vid = client.upload_media(
                        vid_bytes,
                        filename=f"{game['game_uid']}.mp4",
                        mime_type="video/mp4",
                        description=f"Sedutan gameplay {game['clean_title']} ({game['region']}) PlayStation 2",
                    )
                    r1_media_ids.append(m_vid)
            except Exception as v_err:
                console.print(f"[yellow]⚠️ Video Reply #1 dilangkau: {v_err}[/yellow]")

        time.sleep(2.0)
        r1_res = client.publish_status(
            status_text=reply1_text,
            media_ids=r1_media_ids or None,
            in_reply_to_id=p1_res.get("id"),
        )
        console.print(f"[green]🚀 2/2 Reply #1 ({post_type}) diterbitkan:[/green] {r1_res.get('url') or r1_res.get('id')}")

        final_rec = {
            "posted_at_iso": now_myt.isoformat(),
            "posted_epoch": now_epoch,
            "cycle_no": cycle_no,
            "game_uid": str(game["game_uid"]),
            "ss_game_id": str(game.get("ss_game_id") or ""),
            "title": game["clean_title"],
            "region": str(game.get("region") or ""),
            "mood_code": chosen_mood["code"],
            "post_type": post_type,
            "post1_text": post1_text,
            "post1_chars": c1,
            "reply1_text": reply1_text,
            "reply1_chars": c2,
            "shopee_product_code": str(product["product_code"]) if product else "",
            "shopee_url": str(product["shopee_url"]) if product else "",
            "post1_status_id": p1_res.get("id", ""),
            "post1_status_url": p1_res.get("url", ""),
            "reply1_status_id": r1_res.get("id", ""),
            "reply1_status_url": r1_res.get("url", ""),
        }
        store.save_record(final_rec)

        LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Bebenang Katalog Mastodon Berjaya (M06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Bahagian Bebenang", style="bold white")
        tbl.add_column("Butiran", style="cyan")
        tbl.add_row("Tajuk Permainan PS2", f"{game['clean_title']} ({game['region']}) [Cycle #{cycle_no}]")
        tbl.add_row("1/2 Post Utama (2 Gambar)", f"{p1_res.get('url') or p1_res.get('id')} ({c1}/{server_char_limit} aks)")
        tbl.add_row("2/2 Reply #1", f"{post_type} -> {r1_res.get('url') or r1_res.get('id')} ({c2}/{server_char_limit} aks)")
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("m06_mstdn_lock", lock_token)


if __name__ == "__main__":
    main()
