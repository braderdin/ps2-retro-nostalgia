#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENARIK & PENAPIS GAMBAR UNSPLASH MASTODON (M18)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M18_mastodon_unsplash_fetcher.py
#
# FUNGSI UTAMA (100% TERASING UNTUK ENJIN MASTODON):
# 1. Membaca kredensial Unsplash daripada .env.local (WSL) atau GitHub Secrets:
#    PS2N_UNSPLASH_APPLICATION_ID, PS2N_UNSPLASH_ACCESS_KEY, PS2N_UNSPLASH_SECRET_KEY.
# 2. Menggunakan 10-akaun Upstash Redis (`F03_scraper_redis_sharded.py` melalui
#    `PS2ART_REDIS_MULTI_ACCOUNTS`) sahaja — SIFAR `REDIS_ACCOUNTS_JSON`,
#    SIFAR Vector DB, dan SIFAR penulisan ke `ps2n_ledger_001.db`.
# 3. Tarik Maksimum 30 Gambar Per 1 Request Unsplash API (`per_page=30`):
#    - Menapis deskripsi/tag berunsur wajah hadapan, potret, selfie, crowd,
#      atau haiwan sensitif, serta menyokong penapis wajah OpenCV.
#    - Mengutamakan nisbah skrin telefon menegak (9:16 / 4:5) & menyimpan
#      baki calon (`reserve_candidates`) untuk penggantian automatik.
# 4. Penjara Anti-Ulangan Gambar 180 Hari (6 Bulan) dalam 10-Akaun Redis `F03`
#    + semakan baca-sahaja (`?mode=ro`) ke pangkalan data sejarah sedia ada.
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

import hashlib
import importlib.util
import random
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from PIL import Image
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# PENYEDIAAN LALUAN & PEMUAT .ENV.LOCAL + MODUL TERAS F01 & F03 (10-AKAUN REDIS)
# ------------------------------------------------------------------------------
CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_env_local_if_present() -> None:
    """Memuatkan pemboleh ubah daripada .env.local jika wujud (untuk larian tempatan WSL)."""
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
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


fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

ps2art_redis = f03.ps2art_redis

# ==============================================================================
# KONFIGURASI UNSPLASH MASTODON & PENJARA ANTI-ULANGAN 180 HARI
# ==============================================================================
DATA_DIR: Path = Path(getattr(fcfg, "DATA_DIR", PROJECT_ROOT / "data"))
TEMP_DIR: Path = Path(getattr(fcfg, "TEMP_DIR", PROJECT_ROOT / "temp"))

MASTODON_STORIES_DB_PATH: Path = DATA_DIR / "ps2_mastodon_stories_history.db"
UNSPLASH_HISTORY_DB_PATH: Path = DATA_DIR / "ps2_unsplash_posts_history.db"

PHOTO_COOLDOWN_DAYS: int = 180
PHOTO_COOLDOWN_SECONDS: int = PHOTO_COOLDOWN_DAYS * 86400
KEYWORD_EXACT_COOLDOWN_DAYS: int = 14
UNSPLASH_MAX_PER_REQUEST: int = 30

# 10 Kategori Pelbagai (30% Retro/Konsol/Gaming + 70% Gaya Hidup/Estetika/Alam/Malam)
UNSPLASH_CURATED_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "UNSPLASH_RETRO_GAMING": {
        "is_gaming_promo_eligible": True,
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
    "face", "faces", "portrait", "portraits", "selfie", "vlog", "headshot",
    "smiling", "smile", "laughing", "model", "models", "posing", "makeup",
    "beauty", "bride", "wedding", "crowd", "crowds", "audience", "party",
    "concert", "festival", "group", "team", "friends", "family", "couple",
    "kid", "kids", "child", "children", "baby", "teen", "teenager",
    "boy", "boys", "girl", "girls", "dog", "dogs", "puppy", "puppies",
    "canine", "pig", "pigs", "pork", "swine", "boar", "eyes", "looking", "gazing",
}

GENERIC_HUMAN_TOKENS: Set[str] = {
    "man", "men", "woman", "women", "person", "people", "guy", "guys",
    "lady", "gamer", "gamers", "player", "players", "actor", "pedestrian", "pedestrians",
}

BACK_SIDE_HANDS_HINTS: Set[str] = {
    "behind", "back", "rear", "side", "silhouette", "hands", "hand",
    "holding", "fingers", "wrist", "pov", "shoulder",
}


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def get_unsplash_credentials() -> Dict[str, str]:
    """Membaca kredensial Unsplash daripada persekitaran / .env.local / GitHub Secrets."""
    _load_env_local_if_present()
    app_id = os.getenv("PS2N_UNSPLASH_APPLICATION_ID", "").strip()
    access_key = os.getenv("PS2N_UNSPLASH_ACCESS_KEY", "").strip()
    secret_key = os.getenv("PS2N_UNSPLASH_SECRET_KEY", "").strip()

    if not access_key:
        raise RuntimeError(
            "Kunci PS2N_UNSPLASH_ACCESS_KEY tiada dalam .env.local atau GitHub Secrets."
        )

    return {
        "application_id": app_id,
        "access_key": access_key,
        "secret_key": secret_key,
    }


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


def _is_photo_used_in_readonly_dbs_180d(photo_id: str, file_sha256: str = "") -> bool:
    """Semakan sandaran baca-sahaja (?mode=ro) ke pangkalan data SQLite tempatan dalam 180 hari."""
    cutoff = int(time.time()) - PHOTO_COOLDOWN_SECONDS

    if MASTODON_STORIES_DB_PATH.exists():
        ro_uri = f"file:{MASTODON_STORIES_DB_PATH.resolve()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True)
        try:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='mastodon_stories_history'"
            ).fetchone()
            if cur:
                row = conn.execute(
                    """
                    SELECT id FROM mastodon_stories_history
                    WHERE posted_epoch > ? AND unsplash_photo_id = ?
                    LIMIT 1
                    """,
                    (cutoff, photo_id),
                ).fetchone()
                if row is not None:
                    return True
        except Exception:
            pass
        finally:
            conn.close()

    if UNSPLASH_HISTORY_DB_PATH.exists():
        ro_uri2 = f"file:{UNSPLASH_HISTORY_DB_PATH.resolve()}?mode=ro"
        conn2 = sqlite3.connect(ro_uri2, uri=True)
        try:
            cur2 = conn2.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='unsplash_post_history'"
            ).fetchone()
            if cur2:
                row2 = conn2.execute(
                    """
                    SELECT id FROM unsplash_post_history
                    WHERE posted_epoch > ?
                      AND (unsplash_ids_json LIKE ? OR (? != '' AND photo_sha256_json LIKE ?))
                    LIMIT 1
                    """,
                    (cutoff, f'%"{photo_id}"%', file_sha256, f'%"{file_sha256}"%'),
                ).fetchone()
                if row2 is not None:
                    return True
        except Exception:
            pass
        finally:
            conn2.close()

    return False


def _verify_image_readable(image_path: Path) -> bool:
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
    use_ai_keywords: bool = False,
) -> Tuple[str, str, bool, str]:
    """
    Memilih kategori & kata kunci Unsplash menggunakan 10-akaun Redis `F03` (`ps2art_redis`).
    Memulangkan: (category_name, chosen_query, is_gaming_eligible, keyword_source)
    """
    _ = use_ai_keywords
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

    picked_cat = ps2art_redis.pick_least_used_item(
        pool_name="m18_unsplash_categories",
        candidate_ids=eligible_cats,
    ) or random.choice(eligible_cats)

    cat_obj = UNSPLASH_CURATED_CATEGORIES[picked_cat]
    is_gaming_eligible = bool(cat_obj["is_gaming_promo_eligible"])

    seed_list: List[str] = list(cat_obj["queries"])
    random.shuffle(seed_list)
    for seed_kw in seed_list:
        slug = re.sub(r"[^a-z0-9]+", "_", seed_kw.lower()).strip("_")
        dup_r, _ = ps2art_redis.is_duplicate_fingerprint(f"m18_unsplash_kw:{slug}")
        if not dup_r:
            return picked_cat, seed_kw, is_gaming_eligible, "F03_REDIS_VETTED"

    return picked_cat, random.choice(seed_list), is_gaming_eligible, "SEED_BANK_FALLBACK"


def _download_single_unsplash_candidate(
    cand: Dict[str, Any],
    work_dir: Path,
    seen_batch_sha256: Set[str],
    existing_ids: Set[str],
    access_key: str,
) -> bool:
    pid = str(cand["id"])
    img_path = work_dir / f"unsplash_{pid}.jpg"
    try:
        r_dl = requests.get(
            cand["download_url"],
            headers={"User-Agent": "PS2RetroNostalgiaMastodonBot/1.0"},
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
        dup_sha, _ = ps2art_redis.is_duplicate_fingerprint(f"m18_unsplash_sha256:{sha256_hex}")
        if dup_sha or sha256_hex in seen_batch_sha256 or _is_photo_used_in_readonly_dbs_180d(pid, sha256_hex):
            img_path.unlink(missing_ok=True)
            return False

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

        dup_used, _ = ps2art_redis.is_duplicate_fingerprint(f"m18_unsplash_photo:{pid}")
        dup_face, _ = ps2art_redis.is_duplicate_fingerprint(f"m18_unsplash_face_reject:{pid}")
        if dup_used or dup_face or _is_photo_used_in_readonly_dbs_180d(pid):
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

        aspect_bonus = 50 if h >= w else 15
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
    use_ai_keywords: bool = False,
) -> Dict[str, Any]:
    """
    Menarik gambar Unsplash bebas wajah menggunakan 10-akaun Redis `F03` (`ps2art_redis`)
    dan memulangkan foto siap muat turun bersama `reserve_candidates`.
    """
    creds = get_unsplash_credentials()
    work_dir.mkdir(parents=True, exist_ok=True)
    target_photos = 2 if desired_count is None else max(1, min(4, int(desired_count)))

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

    if len(prepared_photos) < 1 and category_name in UNSPLASH_CURATED_CATEGORIES:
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
    post_uid: str = "m18_unsplash_face_reject",
) -> None:
    """Mengunci ID gambar Unsplash yang ditolak pengesan wajah selama 180 hari dalam Redis F03."""
    for pid in rejected_photo_ids:
        clean_id = str(pid).strip()
        if clean_id:
            try:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m18_unsplash_face_reject:{clean_id}",
                    post_uid=post_uid,
                    ttl_seconds=PHOTO_COOLDOWN_SECONDS,
                )
            except Exception:
                pass


def mark_unsplash_photos_used_180d(
    photos: List[Dict[str, Any]],
    category: str,
    query_str: str,
    post_uid: str,
) -> None:
    """Mengunci kata kunci (14 hari) serta ID gambar & SHA-256 (180 hari) dalam 10-Akaun Redis F03."""
    q_slug = re.sub(r"[^a-z0-9]+", "_", query_str.lower()).strip("_")
    try:
        if q_slug:
            ps2art_redis.mark_dedup_fingerprint(
                f"m18_unsplash_kw:{q_slug}",
                post_uid=post_uid,
                ttl_seconds=KEYWORD_EXACT_COOLDOWN_DAYS * 86400,
            )
        if category:
            ps2art_redis.increment_rotation_score("m18_unsplash_categories", category, delta=1.0)
        for ph in photos:
            pid = str(ph.get("id", "")).strip()
            sha = str(ph.get("sha256", "")).strip()
            if pid:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m18_unsplash_photo:{pid}",
                    post_uid=post_uid,
                    ttl_seconds=PHOTO_COOLDOWN_SECONDS,
                )
            if sha:
                ps2art_redis.mark_dedup_fingerprint(
                    f"m18_unsplash_sha256:{sha}",
                    post_uid=post_uid,
                    ttl_seconds=PHOTO_COOLDOWN_SECONDS,
                )
    except Exception:
        pass


if __name__ == "__main__":
    probe_dir = TEMP_DIR / "m18_unsplash_probe"
    res = fetch_and_prepare_unsplash_photos(work_dir=probe_dir, desired_count=2)
    tbl = Table(
        title=f"Ujian Kendiri M18 (F03 10-Akaun Redis) :: {res['category']} ('{res['query']}')",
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
