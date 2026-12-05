#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENARIK & PENAPIS GAMBAR UNSPLASH (X18)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-01/X18_unsplash_curated_fetcher.py
#
# FUNGSI UTAMA:
# 1. Membaca kredensial Unsplash daripada .env.local (WSL) atau GitHub Secrets:
#    PS2N_UNSPLASH_APPLICATION_ID, PS2N_UNSPLASH_ACCESS_KEY, PS2N_UNSPLASH_SECRET_KEY.
# 2. Penjana Kata Kunci AI Pintar (X06 Qwen3.5-4B): Menjana 8 calon kata kunci
#    pendek (2-3 perkataan Inggeris) merentasi 10 kategori pelbagai (70% Gaya
#    Hidup/Estetika/Alam/Malam vs 30% Konsol/Retro/Gaming).
# 3. Guardrail Kata Kunci Berlapis (X04 Redis + X05 Upstash Vector `ps2n_unsplash`):
#    - Kunci tepat `unsplash:kw:<slug>` selama 14 hari + sejarah 15 carian lepas.
#    - Penapis semantik Vector `unsplash:kw:<category>` (skor >= 0.84 dalam 7 hari).
# 4. Tarik Maksimum 30 Gambar Per 1 Request Unsplash API (`per_page=30`):
#    - Menapis deskripsi/tag berunsur wajah hadapan, potret, selfie, atau crowd.
#    - Memilih secara dinamik 2 hingga 4 gambar terbaik (mengutamakan nisbah
#      skrin telefon 4:5 & 1:1) serta menyimpan baki calon (`reserve_candidates`)
#      untuk penggantian automatik jika OCR mengesan wajah manusia.
# 5. Penjara Anti-Ulangan Gambar 180 Hari (6 Bulan) + Atribusi Jurugambar Rasmi.
# ==============================================================================

import hashlib
import importlib
import json
import os
import random
import re
import sqlite3
import sys
import time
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
# PENYEDIAAN LALUAN & PEMUAT .ENV.LOCAL + MODUL TERAS (X01, X03, X04, X05, X06)
# ------------------------------------------------------------------------------
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
for p in [CURRENT_DIR, PROJECT_ROOT]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _load_env_local_if_present() -> None:
    """Memuatkan pemboleh ubah daripada .env.local jika wujud (untuk larian tempatan WSL)."""
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            k_clean = key.strip()
            v_clean = val.strip().strip('"').strip("'")
            if k_clean and k_clean not in os.environ:
                os.environ[k_clean] = v_clean
    except Exception:
        pass


_load_env_local_if_present()

cfg: Any = importlib.import_module("X01_config")
_b2_mod: Any = importlib.import_module("X03_b2_proxy_client")
_redis_mod: Any = importlib.import_module("X04_redis_sharded")
_vector_mod: Any = importlib.import_module("X05_vector_sharded")
_llm_mod: Any = importlib.import_module("X06_local_llm_engine")

compute_file_sha256: Any = getattr(_b2_mod, "compute_file_sha256")
PS2RedisShardedManager: Any = getattr(_redis_mod, "PS2RedisShardedManager")
PS2VectorShardedManager: Any = getattr(_vector_mod, "PS2VectorShardedManager")
llm_engine: Any = getattr(_llm_mod, "llm_engine")

# Ruang nama khusus Unsplash pada Upstash Redis & Upstash Vector
unsplash_redis = PS2RedisShardedManager(namespace="ps2n_unsplash")
unsplash_vector = PS2VectorShardedManager(namespace="ps2n_unsplash")

# ==============================================================================
# KONFIGURASI UNSPLASH & PENJARA ANTI-ULANGAN 180 HARI
# ==============================================================================
DATA_DIR: Path = Path(getattr(cfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(cfg, "TEMP_DIR", PROJECT_ROOT / "temp"))
UNSPLASH_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_unsplash_posts_history.db"

PHOTO_COOLDOWN_DAYS: int = 180
PHOTO_COOLDOWN_SECONDS: int = PHOTO_COOLDOWN_DAYS * 86400  # 6 Bulan (15,552,000 saat)
KEYWORD_EXACT_COOLDOWN_DAYS: int = 14
KEYWORD_SEMANTIC_COOLDOWN_DAYS: int = 7
UNSPLASH_MAX_PER_REQUEST: int = 30  # Had maksimum per 1 request Unsplash API

# 10 Kategori Pelbagai (30% Retro/Konsol/Gaming + 70% Gaya Hidup/Estetika/Alam/Malam)
UNSPLASH_CURATED_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "UNSPLASH_RETRO_GAMING": {
        "is_gaming_promo_eligible": True,
        "ai_theme_hint": "close up photography of classic PlayStation consoles, retro controllers, memory cards, and vintage gaming gear without faces",
        "queries": [
            "retro game controller",
            "playstation console",
            "classic video game",
            "vintage gaming setup",
            "gamepad neon light",
        ],
    },
    "UNSPLASH_ARCADE_CRT": {
        "is_gaming_promo_eligible": True,
        "ai_theme_hint": "glowing retro arcade cabinets, CRT television screens, and neon game room corners with no people",
        "queries": [
            "arcade machine neon",
            "retro crt television",
            "vintage arcade buttons",
            "neon game room",
            "classic arcade cabinet",
        ],
    },
    "UNSPLASH_DESK_SETUP_RGB": {
        "is_gaming_promo_eligible": True,
        "ai_theme_hint": "aesthetic RGB gaming desks, mechanical keyboards, glowing monitors, and dark cozy room setups without faces",
        "queries": [
            "rgb gaming desk",
            "mechanical keyboard neon",
            "cozy gaming setup",
            "pc desk aesthetic",
            "gaming monitor night",
        ],
    },
    "UNSPLASH_TECH_HARDWARE": {
        "is_gaming_promo_eligible": True,
        "ai_theme_hint": "macro photography of USB flash drives, portable hard drives, circuit boards, and electronic cables",
        "queries": [
            "usb flash drive",
            "portable hard drive",
            "circuit board macro",
            "electronic hardware closeup",
            "computer microchip glow",
        ],
    },
    "UNSPLASH_RAINY_NIGHT_MOOD": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "atmospheric rainy night windows, wet asphalt neon reflections, and warm indoor lamps during rain",
        "queries": [
            "rainy night window",
            "wet street neon",
            "raindrops glass night",
            "cozy rainy evening",
            "night city rain",
        ],
    },
    "UNSPLASH_CYBER_NEON_CITY": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "moody purple and blue neon alleyways, retro cyberpunk signs, and quiet night city architecture without crowds",
        "queries": [
            "purple neon alley",
            "cyberpunk night street",
            "blue neon sign",
            "retro synthwave lights",
            "tokyo night neon",
        ],
    },
    "UNSPLASH_NATURE_SERENITY": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "peaceful morning mist in green forests, calm streams, morning dew on leaves, and golden sunset skies",
        "queries": [
            "misty green forest",
            "calm mountain stream",
            "morning dew leaves",
            "golden hour clouds",
            "peaceful nature path",
        ],
    },
    "UNSPLASH_COZY_COFFEE_DESK": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "warm minimalist desk corners with steaming coffee cups, warm table lamps, notebooks, and evening calm",
        "queries": [
            "coffee cup desk",
            "warm desk lamp",
            "minimalist workspace night",
            "evening tea mug",
            "cozy room light",
        ],
    },
    "UNSPLASH_VINYL_RETRO_AUDIO": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "vintage audio gear like vinyl turntables, cassette tapes, walkman players, and over-ear headphones on wooden tables",
        "queries": [
            "vinyl record player",
            "retro cassette tape",
            "vintage headphones desk",
            "classic audio amplifier",
            "walkman retro music",
        ],
    },
    "UNSPLASH_NOSTALGIC_STREETS": {
        "is_gaming_promo_eligible": False,
        "ai_theme_hint": "nostalgic 2000s era shopfronts, quiet evening neighborhoods, vintage streetlamps, and retro vending machines",
        "queries": [
            "vintage street lamp",
            "retro vending machine",
            "quiet evening street",
            "nostalgic alleyway night",
            "old town evening",
        ],
    },
}

STRICT_FACE_CROWD_AND_SENSITIVE_TOKENS: Set[str] = {
    "face",
    "faces",
    "portrait",
    "portraits",
    "selfie",
    "vlog",
    "headshot",
    "smiling",
    "smile",
    "laughing",
    "model",
    "models",
    "posing",
    "makeup",
    "beauty",
    "bride",
    "wedding",
    "crowd",
    "crowds",
    "audience",
    "party",
    "concert",
    "festival",
    "group",
    "team",
    "friends",
    "family",
    "couple",
    "kid",
    "kids",
    "child",
    "children",
    "baby",
    "teen",
    "teenager",
    "boy",
    "boys",
    "girl",
    "girls",
    "dog",
    "dogs",
    "puppy",
    "puppies",
    "canine",
    "pig",
    "pigs",
    "pork",
    "swine",
    "boar",
    "eyes",
    "looking",
    "gazing",
}

GENERIC_HUMAN_TOKENS: Set[str] = {
    "man",
    "men",
    "woman",
    "women",
    "person",
    "people",
    "guy",
    "guys",
    "lady",
    "gamer",
    "gamers",
    "player",
    "players",
    "actor",
    "pedestrian",
    "pedestrians",
}

BACK_SIDE_HANDS_HINTS: Set[str] = {
    "behind",
    "back",
    "rear",
    "side",
    "silhouette",
    "hands",
    "hand",
    "holding",
    "fingers",
    "wrist",
    "pov",
    "shoulder",
}


def get_unsplash_credentials() -> Dict[str, str]:
    """Membaca kredensial Unsplash daripada persekitaran / .env.local / GitHub Secrets."""
    _load_env_local_if_present()
    app_id = (
        getattr(cfg, "PS2N_UNSPLASH_APPLICATION_ID", "")
        or os.getenv("PS2N_UNSPLASH_APPLICATION_ID", "")
    ).strip()
    access_key = (
        getattr(cfg, "PS2N_UNSPLASH_ACCESS_KEY", "")
        or os.getenv("PS2N_UNSPLASH_ACCESS_KEY", "")
    ).strip()
    secret_key = (
        getattr(cfg, "PS2N_UNSPLASH_SECRET_KEY", "")
        or os.getenv("PS2N_UNSPLASH_SECRET_KEY", "")
    ).strip()

    if not access_key:
        raise RuntimeError(
            "Kunci PS2N_UNSPLASH_ACCESS_KEY tiada dalam .env.local atau GitHub Secrets."
        )

    return {
        "application_id": app_id,
        "access_key": access_key,
        "secret_key": secret_key,
    }


def sanitize_unsplash_keyword(raw_kw: str, max_words: int = 3) -> str:
    """Membersihkan kata kunci carian Unsplash supaya ringkas (2-3 perkataan Inggeris) & bebas wajah."""
    if not raw_kw:
        return ""
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", str(raw_kw).lower())
    words = [w.strip() for w in cleaned.split() if len(w.strip()) >= 2]
    if not words:
        return ""

    if set(words).intersection(STRICT_FACE_CROWD_AND_SENSITIVE_TOKENS):
        return ""
    if set(words).intersection(GENERIC_HUMAN_TOKENS) and not set(words).intersection(BACK_SIDE_HANDS_HINTS):
        return ""

    trimmed = words[:max_words]
    if len(trimmed) < 2:
        return ""
    return " ".join(trimmed)


def is_unsplash_photo_safe_faceless_or_backview(photo_obj: Dict[str, Any]) -> bool:
    """
    Menolak gambar Unsplash yang berunsur potret muka hadapan, selfie, kumpulan ramai,
    atau haiwan sensitif berdasarkan metadata `description`, `alt_description`, `slug`, & `tags`.
    """
    desc = str(photo_obj.get("description") or "")
    alt_desc = str(photo_obj.get("alt_description") or "")
    slug = str(photo_obj.get("slug") or "")
    tags_list = [str(t.get("title", "")) for t in (photo_obj.get("tags") or []) if isinstance(t, dict)]
    crumbs_list = [str(b.get("title", "")) for b in (photo_obj.get("breadcrumbs") or []) if isinstance(b, dict)]

    combined = f"{desc} {alt_desc} {slug} {' '.join(tags_list)} {' '.join(crumbs_list)}".lower()
    tokens = set(re.split(r"[^a-z0-9]+", combined))

    if tokens.intersection(STRICT_FACE_CROWD_AND_SENSITIVE_TOKENS):
        return False

    if tokens.intersection(GENERIC_HUMAN_TOKENS):
        if not tokens.intersection(BACK_SIDE_HANDS_HINTS):
            return False

    return True


def _is_keyword_blocked_by_guardrails(
    candidate_kw: str,
    category_name: str,
    recent_kw_records: List[Dict[str, Any]],
    now_epoch: int,
) -> Tuple[bool, str]:
    """
    Menyemak sama ada kata kunci carian Unsplash disekat oleh:
    1. Redis exact cooldown `unsplash:kw:<slug>` (14 hari).
    2. Sejarah 15 kata kunci terakhir dalam stream `unsplash_keywords`.
    3. Upstash Vector semantic similarity `unsplash:kw:<category>` (skor >= 0.84 dalam 7 hari).
    """
    slug = re.sub(r"[^a-z0-9]+", "_", candidate_kw.lower()).strip("_")
    dup_r, _ = unsplash_redis.is_duplicate_fingerprint(f"unsplash:kw:{slug}")
    if dup_r:
        return True, "Kata kunci dikunci dalam Redis (< 14 hari)"

    for rec in recent_kw_records[:15]:
        prev_kw = str(rec.get("keyword", "")).strip().lower()
        if prev_kw == candidate_kw.lower():
            return True, "Kata kunci ada dalam memori 15 carian terakhir"

    try:
        matches, _ = unsplash_vector.search_semantic_items(
            routing_key=f"unsplash:kw:{category_name}",
            query_text=candidate_kw,
            top_k=3,
            record_type="keyword",
        )
        for m in matches:
            score = float(m.get("score", 0.0))
            meta = m.get("metadata", {}) or {}
            prev_ts = int(meta.get("posted_epoch") or meta.get("created_at") or now_epoch)
            age_days = max(0.0, (now_epoch - prev_ts) / 86400.0)
            if score >= 0.84 and age_days < KEYWORD_SEMANTIC_COOLDOWN_DAYS:
                return True, f"Terlalu mirip secara semantik ({score*100:.0f}%) dengan '{meta.get('keyword', '')}'"
    except Exception:
        pass

    return False, "OK"


def generate_ai_unsplash_keywords(
    category_name: str,
    cat_info: Dict[str, Any],
    recent_kw_records: List[Dict[str, Any]],
) -> List[str]:
    """
    Menggunakan LLM tempatan X06 (Qwen3.5-4B) untuk menjana 8 calon kata kunci
    pendek (2-3 perkataan Inggeris) bagi carian Unsplash yang estetik & bebas wajah.
    """
    recent_list = [str(r.get("keyword", "")).strip() for r in recent_kw_records[:12] if r.get("keyword")]
    recent_str = ", ".join(recent_list) if recent_list else "none"
    seed_examples = ", ".join(cat_info.get("queries", [])[:4])

    system_prompt = (
        "You are an expert visual photography curator for Unsplash Search.\n"
        "Generate EXACTLY 8 short English search queries for Unsplash Photos.\n"
        "STRICT RULES:\n"
        "1. Each query MUST be 2 to 3 plain English words ONLY (never longer than 3 words).\n"
        "2. Focus ONLY on objects, retro hardware, lighting, moody streets, desks, audio gear, or calm scenery.\n"
        "3. NEVER include words related to faces, portraits, selfies, weddings, crowds, kids, or animals.\n"
        "4. Return ONLY a valid JSON array of 8 strings. No markdown, no explanations.\n"
        "/no_think"
    )

    user_prompt = (
        f"Category: {category_name}\n"
        f"Photography Mood: {cat_info.get('ai_theme_hint', '')}\n"
        f"Reference Examples (2-3 words): {seed_examples}\n"
        f"Recently Used Queries (DO NOT REPEAT): {recent_str}\n\n"
        "Output JSON array of 8 fresh 2-3 word Unsplash queries:\n/no_think"
    )

    valid_ai_queries: List[str] = []
    try:
        raw_llm = getattr(llm_engine, "_llm", None) or getattr(llm_engine, "llm", None)
        if raw_llm is not None and hasattr(raw_llm, "reset"):
            raw_llm.reset()
        res = llm_engine.generate_chat(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.68,
            max_tokens=360,
            enforce_natural_bm=False,
        )
        raw_out = str(res.get("raw_text", ""))
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.DOTALL)
        arr_match = re.search(r"\[[\s\S]*?\]", cleaned)
        if arr_match:
            parsed = json.loads(arr_match.group(0))
            if isinstance(parsed, list):
                for item in parsed:
                    sanitized = sanitize_unsplash_keyword(str(item), max_words=3)
                    if sanitized and sanitized not in valid_ai_queries:
                        valid_ai_queries.append(sanitized)
    except Exception as exc:
        console.print(f"[yellow]⚠️ Amaran Penjana Kata Kunci AI X18: {exc}[/yellow]")
    finally:
        llm_engine.unload()

    return valid_ai_queries


def _is_photo_used_in_sqlite_180d(photo_id: str, file_sha256: str = "") -> bool:
    """Semakan sandaran dalam SQLite tempatan sekiranya rekod wujud dalam tempoh 180 hari."""
    if not UNSPLASH_HISTORY_DB_PATH.exists():
        return False

    cutoff = int(time.time()) - PHOTO_COOLDOWN_SECONDS
    ro_uri = f"file:{UNSPLASH_HISTORY_DB_PATH.resolve()}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    try:
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='unsplash_post_history'"
        ).fetchone()
        if not cur:
            return False

        row = conn.execute(
            """
            SELECT id FROM unsplash_post_history
            WHERE posted_epoch > ?
              AND (unsplash_ids_json LIKE ? OR (? != '' AND photo_sha256_json LIKE ?))
            LIMIT 1
            """,
            (cutoff, f'%"{photo_id}"%', file_sha256, f'%"{file_sha256}"%'),
        ).fetchone()
        return row is not None
    except Exception:
        return False
    finally:
        conn.close()


def _verify_image_readable(image_path: Path) -> bool:
    """Mengesahkan fail gambar JPG sah, tidak rosak, dan memenuhi dimensi minimum."""
    if not image_path.exists() or image_path.stat().st_size < 25_000:
        return False
    try:
        with Image.open(image_path) as im:
            im.verify()
        with Image.open(image_path) as im2:
            w, h = im2.size
            return w >= 600 and h >= 600
    except Exception:
        return False


def choose_balanced_unsplash_category_and_query(
    custom_query: str = "",
    force_gaming_promo: Optional[bool] = None,
    use_ai_keywords: bool = True,
) -> Tuple[str, str, bool, str]:
    """
    Memilih kategori (70% Gaya Hidup/Estetika/Alam vs 30% Konsol/Retro/Gaming)
    dan menjana kata kunci pendek 2-3 perkataan menggunakan AI X06 + Redis/Vector.
    Memulangkan: (category_name, chosen_query, is_gaming_eligible, keyword_source)
    """
    if custom_query.strip():
        q_low = custom_query.lower()
        is_gaming = any(
            k in q_low
            for k in ("ps2", "playstation", "console", "retro", "controller", "arcade", "crt", "gaming", "usb", "hdd")
        )
        return "CUSTOM_TOPIC", custom_query.strip(), is_gaming, "MANUAL_CUSTOM"

    if force_gaming_promo is None:
        want_gaming = random.random() < 0.30
    else:
        want_gaming = force_gaming_promo

    eligible_cats = [
        cat
        for cat, info in UNSPLASH_CURATED_CATEGORIES.items()
        if bool(info["is_gaming_promo_eligible"]) == want_gaming
    ]
    if not eligible_cats:
        eligible_cats = list(UNSPLASH_CURATED_CATEGORIES.keys())

    picked_cat = unsplash_redis.pick_least_used_item(
        pool_name="unsplash_topic_categories",
        candidate_ids=eligible_cats,
    ) or random.choice(eligible_cats)

    cat_obj = UNSPLASH_CURATED_CATEGORIES[picked_cat]
    is_gaming_eligible = bool(cat_obj["is_gaming_promo_eligible"])
    recent_kw_records = unsplash_redis.get_rolling_history(stream="unsplash_keywords", limit=15)
    now_ep = int(time.time())

    # 1. Cuba kata kunci janaan AI X06 dahulu
    if use_ai_keywords:
        ai_candidates = generate_ai_unsplash_keywords(
            category_name=picked_cat,
            cat_info=cat_obj,
            recent_kw_records=recent_kw_records,
        )
        for cand_kw in ai_candidates:
            blocked, _ = _is_keyword_blocked_by_guardrails(cand_kw, picked_cat, recent_kw_records, now_ep)
            if not blocked:
                return picked_cat, cand_kw, is_gaming_eligible, "AI_GENERATED_X06"

    # 2. Sandaran daripada bank benih kategori yang melepasi guardrail Redis/Vector
    seed_list: List[str] = list(cat_obj["queries"])
    random.shuffle(seed_list)
    for seed_kw in seed_list:
        blocked, _ = _is_keyword_blocked_by_guardrails(seed_kw, picked_cat, recent_kw_records, now_ep)
        if not blocked:
            return picked_cat, seed_kw, is_gaming_eligible, "SEED_BANK_VETTED"

    return picked_cat, random.choice(seed_list), is_gaming_eligible, "SEED_BANK_FALLBACK"


def _download_single_unsplash_candidate(
    cand: Dict[str, Any],
    work_dir: Path,
    seen_batch_sha256: Set[str],
    existing_ids: Set[str],
    access_key: str,
) -> bool:
    """Memuat turun satu gambar Unsplash (`regular` 1080px), menyemak integriti & SHA-256."""
    pid = str(cand["id"])
    img_path = work_dir / f"unsplash_{pid}.jpg"
    try:
        r_dl = requests.get(
            cand["download_url"],
            headers={"User-Agent": "PS2RetroNostalgiaBot/1.0"},
            stream=True,
            timeout=30,
        )
        if r_dl.status_code != 200:
            return False

        with open(img_path, "wb") as f_out:
            for chunk in r_dl.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f_out.write(chunk)

        if not _verify_image_readable(img_path):
            img_path.unlink(missing_ok=True)
            return False

        sha256_hex = compute_file_sha256(img_path)
        dup_sha, _ = unsplash_redis.is_duplicate_fingerprint(f"unsplash:sha256:{sha256_hex}")
        if dup_sha or sha256_hex in seen_batch_sha256 or _is_photo_used_in_sqlite_180d(pid, sha256_hex):
            img_path.unlink(missing_ok=True)
            return False

        # Trigger Unsplash download endpoint mengikut garis panduan rasmi API (non-blocking)
        dl_loc = str(cand.get("download_location", "")).strip()
        if dl_loc and access_key:
            try:
                requests.get(
                    dl_loc,
                    headers={"Authorization": f"Client-ID {access_key}", "Accept-Version": "v1"},
                    timeout=8,
                )
            except Exception:
                pass

        seen_batch_sha256.add(sha256_hex)
        existing_ids.add(pid)
        cand["local_path"] = img_path
        cand["sha256"] = sha256_hex
        cand["size_kb"] = round(img_path.stat().st_size / 1024.0, 1)
        return True
    except Exception:
        img_path.unlink(missing_ok=True)
        return False


def download_and_prepare_reserve_photos(
    reserve_candidates: List[Dict[str, Any]],
    work_dir: Path,
    needed_count: int,
    seen_batch_sha256: Set[str],
    existing_ids: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Memuat turun `needed_count` gambar pengganti daripada `reserve_candidates`
    tanpa membuat sebarang panggilan carian Unsplash API tambahan.
    """
    creds = get_unsplash_credentials()
    work_dir.mkdir(parents=True, exist_ok=True)
    new_photos: List[Dict[str, Any]] = []
    remaining_pool = list(reserve_candidates)

    while remaining_pool and len(new_photos) < needed_count:
        cand = remaining_pool.pop(0)
        pid = str(cand.get("id", "")).strip()
        if not pid or pid in existing_ids:
            continue
        if _download_single_unsplash_candidate(
            cand=cand,
            work_dir=work_dir,
            seen_batch_sha256=seen_batch_sha256,
            existing_ids=existing_ids,
            access_key=creds["access_key"],
        ):
            new_photos.append(cand)

    return new_photos, remaining_pool


def _query_and_download_unsplash_batch(
    access_key: str,
    query_str: str,
    work_dir: Path,
    desired_count: int,
    seen_batch_sha256: Set[str],
    existing_ids: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    """Menjalankan 1 permintaan Unsplash API (`per_page=30`), menapis & memuat turun gambar terbaik."""
    def _fetch_unsplash_page(page_no: int) -> List[Dict[str, Any]]:
        last_err = ""
        for attempt in range(1, 3):
            r = requests.get(
                "https://api.unsplash.com/search/photos",
                headers={
                    "Authorization": f"Client-ID {access_key}",
                    "Accept-Version": "v1",
                },
                params={
                    "query": query_str,
                    "page": page_no,
                    "per_page": UNSPLASH_MAX_PER_REQUEST,
                    "content_filter": "high",
                },
                timeout=25,
            )
            if r.status_code == 200:
                return list(r.json().get("results") or [])
            last_err = f"HTTP {r.status_code}: {r.text[:180]}"
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2.5)
                continue
            break
        raise RuntimeError(f"Unsplash API gagal ({last_err})")

    chosen_page = random.choice([1, 1, 2])
    raw_results = _fetch_unsplash_page(chosen_page)
    if chosen_page > 1 and len(raw_results) < max(6, desired_count * 2):
        raw_results = _fetch_unsplash_page(1)
    candidates: List[Dict[str, Any]] = []
    skipped_face = 0
    skipped_180d = 0

    for item in raw_results:
        pid = str(item.get("id", "")).strip()
        if not pid or pid in existing_ids:
            continue

        if not is_unsplash_photo_safe_faceless_or_backview(item):
            skipped_face += 1
            continue

        dup_used, _ = unsplash_redis.is_duplicate_fingerprint(f"unsplash:photo:{pid}")
        dup_face, _ = unsplash_redis.is_duplicate_fingerprint(f"unsplash:face_reject:{pid}")
        if dup_used or dup_face or _is_photo_used_in_sqlite_180d(pid):
            skipped_180d += 1
            continue

        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        if w < 800 or h < 800:
            continue

        urls = item.get("urls") or {}
        dl_url = str(urls.get("regular") or urls.get("full") or "").strip()
        if not dl_url:
            continue

        user_obj = item.get("user") or {}
        links_obj = item.get("links") or {}
        likes = int(item.get("likes") or 0)

        # Utamakan gambar menegak (4:5) atau segi empat (1:1) untuk paparan telefon FB
        aspect_bonus = 45 if h >= w else 15
        res_score = min(100, int(max(w, h) / 30))
        pop_score = min(40, int(likes / 25))

        candidates.append(
            {
                "id": pid,
                "width": w,
                "height": h,
                "orientation": "portrait_or_square" if h >= w else "landscape",
                "description": str(item.get("description") or item.get("alt_description") or "").strip(),
                "photographer_name": str(user_obj.get("name") or "Unsplash Creator").strip(),
                "photographer_username": str(user_obj.get("username") or "").strip(),
                "unsplash_html_link": str(links_obj.get("html") or f"https://unsplash.com/photos/{pid}").strip(),
                "download_location": str(links_obj.get("download_location") or "").strip(),
                "download_url": dl_url,
                "score": aspect_bonus + res_score + pop_score,
            }
        )

    candidates.sort(key=lambda x: x["score"], reverse=True)
    top_slice = candidates[: max(desired_count * 4, 14)]
    random.shuffle(top_slice)
    tail_slice = candidates[max(desired_count * 4, 14) :]
    ordered_candidates = top_slice + tail_slice

    downloaded: List[Dict[str, Any]] = []
    reserve_candidates: List[Dict[str, Any]] = []

    for idx, cand in enumerate(ordered_candidates):
        if len(downloaded) >= desired_count:
            reserve_candidates.extend(ordered_candidates[idx:])
            break
        if _download_single_unsplash_candidate(
            cand=cand,
            work_dir=work_dir,
            seen_batch_sha256=seen_batch_sha256,
            existing_ids=existing_ids,
            access_key=access_key,
        ):
            downloaded.append(cand)

    batch_stats = {
        "raw_candidates": len(raw_results),
        "skipped_face_filter": skipped_face,
        "skipped_180d_dedup": skipped_180d,
    }
    return downloaded, reserve_candidates, batch_stats


def fetch_and_prepare_unsplash_photos(
    work_dir: Path,
    desired_count: Optional[int] = None,
    custom_query: str = "",
    force_gaming_promo: Optional[bool] = None,
    use_ai_keywords: bool = True,
) -> Dict[str, Any]:
    """
    Menarik maksimum 30 gambar daripada 1 panggilan Unsplash API menggunakan kata kunci AI,
    memilih secara dinamik 2 hingga 4 gambar terbaik, dan menyimpan baki calon
    (`reserve_candidates`) untuk penggantian automatik jika OCR mengesan wajah.
    """
    creds = get_unsplash_credentials()
    work_dir.mkdir(parents=True, exist_ok=True)
    target_photos = random.choice([2, 3, 4]) if desired_count is None else max(2, min(4, int(desired_count)))

    category_name, query_str, is_gaming_eligible, kw_source = choose_balanced_unsplash_category_and_query(
        custom_query=custom_query,
        force_gaming_promo=force_gaming_promo,
        use_ai_keywords=use_ai_keywords,
    )

    seen_shas: Set[str] = set()
    seen_ids: Set[str] = set()
    api_requests_used = 1

    prepared_photos, reserve_pool, st1 = _query_and_download_unsplash_batch(
        access_key=creds["access_key"],
        query_str=query_str,
        work_dir=work_dir,
        desired_count=target_photos,
        seen_batch_sha256=seen_shas,
        existing_ids=seen_ids,
    )

    total_raw = st1["raw_candidates"]
    total_skip_face = st1["skipped_face_filter"]
    total_skip_180d = st1["skipped_180d_dedup"]

    # Jika kata kunci AI terlalu sempit (< 2 gambar sah), buat 1 sandaran dari kata kunci benih
    if len(prepared_photos) < 2 and category_name in UNSPLASH_CURATED_CATEGORIES:
        backup_seeds = [q for q in UNSPLASH_CURATED_CATEGORIES[category_name]["queries"] if q != query_str]
        if backup_seeds:
            backup_q = random.choice(backup_seeds)
            api_requests_used += 1
            extra_photos, extra_reserves, st2 = _query_and_download_unsplash_batch(
                access_key=creds["access_key"],
                query_str=backup_q,
                work_dir=work_dir,
                desired_count=target_photos - len(prepared_photos),
                seen_batch_sha256=seen_shas,
                existing_ids=seen_ids,
            )
            prepared_photos.extend(extra_photos)
            reserve_pool.extend(extra_reserves)
            total_raw += st2["raw_candidates"]
            total_skip_face += st2["skipped_face_filter"]
            total_skip_180d += st2["skipped_180d_dedup"]

    return {
        "category": category_name,
        "query": query_str,
        "keyword_source": kw_source,
        "is_gaming_promo_eligible": is_gaming_eligible,
        "target_photos_requested": target_photos,
        "photos": prepared_photos,
        "reserve_candidates": reserve_pool,
        "seen_shas": list(seen_shas),
        "seen_ids": list(seen_ids),
        "stats": {
            "api_requests_used": api_requests_used,
            "raw_candidates": total_raw,
            "skipped_face_filter": total_skip_face,
            "skipped_180d_dedup": total_skip_180d,
            "selected_count": len(prepared_photos),
            "reserve_count": len(reserve_pool),
        },
    }


def mark_rejected_face_photos_180d(
    rejected_photo_ids: List[str],
    post_uid: str = "unsplash_face_reject",
) -> None:
    """Mengunci ID gambar Unsplash yang ditolak OCR kerana wajah hadapan selama 180 hari."""
    for pid in rejected_photo_ids:
        clean_id = str(pid).strip()
        if clean_id:
            unsplash_redis.mark_dedup_fingerprint(
                f"unsplash:face_reject:{clean_id}",
                post_uid=post_uid,
                ttl_seconds=PHOTO_COOLDOWN_SECONDS,
            )


def mark_unsplash_photos_used_6_months(
    photos: List[Dict[str, Any]],
    category: str,
    query_str: str,
    post_uid: str,
) -> None:
    """
    Mengunci:
    1. Kata kunci Unsplash dalam Redis (`unsplash:kw:<slug>`, 14 hari), sejarah rolling 20,
       & Upstash Vector (`unsplash:kw:<category>`).
    2. ID gambar Unsplash (`unsplash:photo:<id>`) & SHA-256 (`unsplash:sha256:<sha>`)
       selama 180 hari (6 bulan) dalam Redis.
    """
    now_ep = int(time.time())
    q_slug = re.sub(r"[^a-z0-9]+", "_", query_str.lower()).strip("_")

    unsplash_redis.mark_dedup_fingerprint(
        f"unsplash:kw:{q_slug}",
        post_uid=post_uid,
        ttl_seconds=KEYWORD_EXACT_COOLDOWN_DAYS * 86400,
    )
    unsplash_redis.push_rolling_history(
        record={"keyword": query_str.strip(), "category": category, "posted_epoch": now_ep},
        stream="unsplash_keywords",
        max_items=20,
        also_push_global=False,
    )
    unsplash_redis.increment_rotation_score("unsplash_topic_categories", category)

    try:
        kw_hash = hashlib.sha1(query_str.strip().lower().encode("utf-8")).hexdigest()[:12]
        unsplash_vector.upsert_semantic_item(
            item_id=f"ukw_{kw_hash}_{now_ep}",
            routing_key=f"unsplash:kw:{category}",
            semantic_text=query_str.strip(),
            metadata={"keyword": query_str.strip(), "category": category, "posted_epoch": now_ep},
            record_type="keyword",
        )
    except Exception:
        pass

    for ph in photos:
        pid = str(ph.get("id", "")).strip()
        sha = str(ph.get("sha256", "")).strip()
        if pid:
            unsplash_redis.mark_dedup_fingerprint(
                f"unsplash:photo:{pid}",
                post_uid=post_uid,
                ttl_seconds=PHOTO_COOLDOWN_SECONDS,
            )
        if sha:
            unsplash_redis.mark_dedup_fingerprint(
                f"unsplash:sha256:{sha}",
                post_uid=post_uid,
                ttl_seconds=PHOTO_COOLDOWN_SECONDS,
            )


if __name__ == "__main__":
    probe_dir = TEMP_DIR / "x18_unsplash_probe"
    res = fetch_and_prepare_unsplash_photos(work_dir=probe_dir, use_ai_keywords=True)
    tbl = Table(
        title=f"Ujian Kendiri X18 :: {res['category']} ('{res['query']}' | {res['keyword_source']})",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    tbl.add_column("ID Unsplash", style="bold white")
    tbl.add_column("Dimensi", justify="center")
    tbl.add_column("Jurugambar", style="cyan")
    tbl.add_column("Saiz", justify="right")
    tbl.add_column("SHA-256 (16 aksara)", style="dim")
    for ph in res["photos"]:
        tbl.add_row(
            ph["id"],
            f"{ph['width']}x{ph['height']}",
            ph["photographer_name"],
            f"{ph['size_kb']} KB",
            ph["sha256"][:16],
        )
    console.print(tbl)
    console.print(Panel(f"Statistik: {res['stats']}", border_style="green"))