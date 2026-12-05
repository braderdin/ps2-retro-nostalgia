#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - UJIAN DRY-RUN SEMBANG KOMUNITI THREADS (exp22)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp22_threads_community_reply_dryrun.py
#
# FUNGSI UTAMA (100% DRY-RUN - TIADA BALASAN SEBENAR DIHANTAR KE THREADS):
# 1. Membaca 10 hantaran segar (<= 45 hari, terkini) merentasi semua segmen
#    komuniti Malaysia di Threads (Berita, Politik, Sukan, Affiliate/Shopee,
#    Peniaga Kecil, Cerita Rakyat, Makanan, Automotif, Nostalgia & Retro).
# 2. Mengutamakan pengguna Malaysia & hantaran Bahasa Melayu melalui modul T03.
# 3. Jika hantaran mengandungi gambar, menjalankan OCR pada saiz 384px melalui
#    `X07_vision_ocr_analyzer.py` secara 1 gambar per panggilan + `reset()`,
#    maksimum 2 gambar pertama sahaja per pos (jika tiada gambar, skip OCR).
# 4. Menjana 10 balasan santai (1 pos = 1 balasan) menggunakan `Qwen3.5-4B`
#    dengan `llm.reset()` stateless dan 4 Mood Penalaan Stabil (0.30 - 0.52).
# 5. Memaparkan setiap pos dan balasan dalam gaya Rich untuk semakan & debugging.
# ==============================================================================

import argparse
import html
import importlib.util
import json
import random
import re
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
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
TEMP_DIR = PROJECT_ROOT / "temp"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, THREADS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_module_from_path(mod_name: str, file_path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul: {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


t02: Any = _load_module_from_path("T02_threads_config_loader", THREADS_DIR / "T02_threads_config_loader.py")
t03: Any = _load_module_from_path("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
x06: Any = _load_module_from_path("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
x07: Any = _load_module_from_path("X07_vision_ocr_analyzer", ENGINE_01_DIR / "X07_vision_ocr_analyzer.py")

MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"
MAX_POST_AGE_DAYS = 45
TARGET_POSTS_COUNT = 10
OCR_MAX_DIM_PX = 384
MAX_IMAGES_PER_POST_OCR = 2  # Jika ada 4 gambar dalam 1 pos, baca 2 gambar sahaja
DEBUG_REPORT_PATH = TEMP_DIR / "exp22_threads_dryrun_debug.json"

# ==============================================================================
# 4 MOOD PENALAAN STABIL UNTUK TEXT-ONLY (temp=0.30 hingga 0.52)
# ==============================================================================
STABILIZED_4_MOODS: List[Dict[str, Any]] = [
    {
        "code": "M1",
        "name": "Fakta & Pemerhatian Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "style_hint": "Berikan fakta atau pemerhatian terus terang secara ringkas dan tepat mengikut topik pos.",
    },
    {
        "code": "M2",
        "name": "Ulasan & Refleksi Matang",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "style_hint": "Berikan ulasan matang dan menyokong sebagai rakan komuniti Malaysia yang memahami situasi tersebut.",
    },
    {
        "code": "M3",
        "name": "Sembang Santai & Komuniti",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "style_hint": "Berbual santai macam kawan di kedai mamak dan selitkan satu soalan ringan yang relevan dengan pos.",
    },
    {
        "code": "M4",
        "name": "Nostalgia & Pengalaman Harian",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "style_hint": "Kaitkan dengan pengalaman hidup seharian rakyat Malaysia atau kenangan lama dengan nada mesra.",
    },
]

# Kata kunci merentasi SEMUA kategori pengguna Threads di Malaysia:
# Berita, Politik, Sukan, Geng Affiliate, Peniaga Kecil, Cerita, Makanan, Automotif, Bahasa Pasar & Retro
ALL_MALAYSIA_COMMUNITY_KEYWORDS: Dict[str, List[str]] = {
    "AFFILIATE_SHOPEE_MY": ["shopee", "parcel", "voucher", "lazada", "affiliate"],
    "PENIAGA_KECIL_MY": ["bundle", "preloved", "dropship", "stokis", "niaga", "bisnes", "bazar"],
    "BERITA_SEMASA_MY": ["bernama", "kwsp", "lhdn", "jpj", "kkm", "malaysiakini", "rtm"],
    "POLITIK_DASAR_MY": ["pmx", "anwar", "rafizi", "khairy", "parlimen", "madani", "ringgit", "subsidi"],
    "SUKAN_MALAYSIA_MY": ["jdt", "badminton", "sepang", "motogp", "harimau malaya", "liga super"],
    "CERITA_VIRAL_MY": ["cerita", "kisah", "luahan", "viral", "gaji", "kahwin", "uitm", "seram"],
    "MAKANAN_LEPAK_MY": ["mamak", "laksa", "satay", "rendang", "kopi", "sarapan", "lepak"],
    "AUTOMOTIF_GAJET_MY": ["myvi", "proton", "perodua", "bezza", "kapcai", "banjir", "roadtax"],
    "NEGERI_BANDAR_MY": ["malaysia", "selangor", "johor", "penang", "sabah", "sarawak", "kelantan", "perak"],
    "BAHASA_PASAR_MY": ["korang", "geng", "alhamdulillah", "sembang", "hujan", "penat", "syok"],
    "RETRO_GAMING_MY": ["ps2", "playstation", "psp", "retro", "nostalgia", "gamer"],
}


def _parse_threads_timestamp(ts_str: str, now_utc: datetime) -> Optional[float]:
    if not ts_str:
        return None
    try:
        cleaned = ts_str.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        elif re.search(r"[+-]\d{4}$", cleaned):
            cleaned = cleaned[:-5] + cleaned[-5:-2] + ":" + cleaned[-2:]
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 86400.0)
    except Exception:
        return None


def _extract_post_image_urls(post_obj: Dict[str, Any]) -> Tuple[int, List[str]]:
    """
    Mengeluarkan jumlah gambar asal pos dan mengambil maksimum 2 gambar pertama
    untuk diproses oleh VLM OCR (384px).
    """
    urls: List[str] = []
    mtype = str(post_obj.get("media_type") or "").upper()
    main_url = html.unescape(str(post_obj.get("media_url") or "")).strip()

    if mtype == "IMAGE" and main_url.startswith(("http://", "https://")):
        urls.append(main_url)
    elif mtype == "CAROUSEL_ALBUM":
        children = (post_obj.get("children") or {}).get("data") or []
        for ch in children:
            ctype = str(ch.get("media_type") or "").upper()
            curl = html.unescape(str(ch.get("media_url") or "")).strip()
            if ctype == "IMAGE" and curl.startswith(("http://", "https://")):
                urls.append(curl)
        if not urls and main_url.startswith(("http://", "https://")):
            urls.append(main_url)

    dedup_urls = list(dict.fromkeys(urls))
    return len(dedup_urls), dedup_urls[:MAX_IMAGES_PER_POST_OCR]


class ThreadsDryRunDiscoveryClient:
    """Klien bacaan sahaja (READ-ONLY) untuk Threads Graph API v1.0."""

    def __init__(self, access_token: str, own_username: str) -> None:
        self.access_token = access_token
        self.own_username = own_username.lower().lstrip("@")
        self._profile_cache: Dict[str, Dict[str, Any]] = {}

    def lookup_public_profile(self, username: str) -> Dict[str, Any]:
        uname = username.strip().lstrip("@")
        if not uname:
            return {}
        low = uname.lower()
        if low in self._profile_cache:
            return self._profile_cache[low]

        try:
            resp = requests.get(
                f"{THREADS_GRAPH_V1}/profile_lookup",
                params={
                    "username": uname,
                    "fields": "username,name,biography,follower_count,is_verified",
                    "access_token": self.access_token,
                },
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json() or {}
                if isinstance(data, dict) and data.get("username"):
                    self._profile_cache[low] = data
                    return data
        except Exception:
            pass

        self._profile_cache[low] = {}
        return {}

    def search_keyword_posts(
        self,
        keyword: str,
        search_type: str = "RECENT",
        limit: int = 50,
    ) -> Tuple[bool, List[Dict[str, Any]], str]:
        field_sets = [
            "id,text,media_type,media_url,permalink,timestamp,username,is_reply,reply_audience,children{id,media_type,media_url}",
            "id,text,media_type,media_url,permalink,timestamp,username,is_reply",
            "id,text,media_type,media_url,permalink,timestamp,username",
        ]
        last_err = ""
        for fields in field_sets:
            try:
                resp = requests.get(
                    f"{THREADS_GRAPH_V1}/keyword_search",
                    params={
                        "q": keyword,
                        "search_type": search_type,
                        "limit": limit,
                        "fields": fields,
                        "access_token": self.access_token,
                    },
                    timeout=20,
                )
                data = resp.json() if resp.text else {}
                if resp.status_code == 200 and isinstance(data.get("data"), list):
                    return True, data["data"], "OK"
                err_msg = (data.get("error") or {}).get("message", resp.text[:160])
                last_err = f"HTTP {resp.status_code}: {err_msg}"
                if resp.status_code != 400:
                    break
            except Exception as exc:
                last_err = str(exc)
                break
        return False, [], last_err


def _build_diverse_malaysian_keyword_plan(max_keywords: int = 16) -> List[Tuple[str, str]]:
    """Memilih 1-2 kata kunci secara rawak daripada setiap kategori Malaysia supaya menyeluruh."""
    plan: List[Tuple[str, str]] = []
    categories = list(ALL_MALAYSIA_COMMUNITY_KEYWORDS.keys())
    random.shuffle(categories)

    # Pusingan 1: 1 kata kunci per kategori
    for cat in categories:
        if len(plan) >= max_keywords:
            break
        kw = random.choice(ALL_MALAYSIA_COMMUNITY_KEYWORDS[cat])
        plan.append((kw, cat))

    # Pusingan 2: tambah lagi jika masih bawah bajet
    for cat in categories:
        if len(plan) >= max_keywords:
            break
        rem = [k for k in ALL_MALAYSIA_COMMUNITY_KEYWORDS[cat] if (k, cat) not in plan]
        if rem:
            plan.append((random.choice(rem), cat))

    return plan[:max_keywords]


def collect_10_fresh_malaysian_posts(
    client: ThreadsDryRunDiscoveryClient,
    target_count: int = TARGET_POSTS_COUNT,
    max_keywords: int = 16,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Mengumpul 10 hantaran segar (<= 45 hari) & terkini daripada Threads merentasi
    semua segmen komuniti Malaysia (1 pos = 1 penulis unik).
    """
    kw_plan = _build_diverse_malaysian_keyword_plan(max_keywords=max_keywords)

    now_utc = datetime.now(timezone.utc)
    seen_post_ids: Set[str] = set()
    qualified_pool: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {
        "keywords_queried": 0,
        "raw_posts_scanned": 0,
        "skipped_dup_id": 0,
        "skipped_short_text": 0,
        "skipped_old_over_45d": 0,
        "skipped_non_my_or_id": 0,
        "skipped_restricted_reply": 0,
        "api_errors": [],
    }

    console.print("[bold cyan]🔎 Mengimbas suapan Threads Malaysia (Berita, Politik, Sukan, Affiliate, Bisnes, Cerita & Retro)...[/bold cyan]")

    for kw, source_cat in kw_plan:
        unique_authors_now = {p["username"].lower() for p in qualified_pool}
        if len(unique_authors_now) >= target_count + 5:
            break

        stats["keywords_queried"] += 1
        kw_raw_hits = 0
        kw_my_hits = 0

        for s_mode in ("RECENT", "TOP"):
            ok, items, err = client.search_keyword_posts(keyword=kw, search_type=s_mode, limit=50)
            if not ok:
                stats["api_errors"].append(f"{kw}({s_mode}): {err}")
                if "429" in err or "rate limit" in err.lower():
                    break
                continue

            for raw_post in items:
                stats["raw_posts_scanned"] += 1
                kw_raw_hits += 1
                pid = str(raw_post.get("id") or "").strip()
                if not pid or pid in seen_post_ids:
                    stats["skipped_dup_id"] += 1
                    continue
                seen_post_ids.add(pid)

                username = str(raw_post.get("username") or "").strip().lstrip("@")
                if not username or username.lower() == client.own_username:
                    continue

                reply_aud = str(raw_post.get("reply_audience") or "EVERYONE").upper()
                if reply_aud not in ("EVERYONE", ""):
                    stats["skipped_restricted_reply"] += 1
                    continue

                ts_str = str(raw_post.get("timestamp") or "")
                age_days = _parse_threads_timestamp(ts_str, now_utc)
                if age_days is None or age_days > MAX_POST_AGE_DAYS:
                    stats["skipped_old_over_45d"] += 1
                    continue

                total_imgs_in_post, ocr_target_urls = _extract_post_image_urls(raw_post)
                raw_text = re.sub(r"\s+", " ", str(raw_post.get("text") or "")).strip()
                min_txt = 6 if total_imgs_in_post > 0 else 10
                if len(raw_text) < min_txt:
                    stats["skipped_short_text"] += 1
                    continue

                prof = client.lookup_public_profile(username)
                bio_text = re.sub(r"\s+", " ", str(prof.get("biography") or "")).strip()
                display_name = str(prof.get("name") or username).strip()
                followers_cnt = int(prof.get("follower_count") or 0)

                eligible, my_score, my_tag, detected_seg = t03.evaluate_malaysian_priority(
                    post_text=raw_text,
                    username=username,
                    bio_text=f"{display_name} {bio_text}",
                    has_images=(total_imgs_in_post > 0),
                )
                if not eligible:
                    stats["skipped_non_my_or_id"] += 1
                    continue

                kw_my_hits += 1
                is_reply_post = bool(raw_post.get("is_reply"))
                root_bonus = 18 if not is_reply_post else 0
                freshness_bonus = max(0, int((MAX_POST_AGE_DAYS - age_days) * 0.9))

                qualified_pool.append(
                    {
                        "post_id": pid,
                        "username": username,
                        "display_name": display_name,
                        "bio": bio_text[:140],
                        "followers_count": followers_cnt,
                        "text": raw_text,
                        "permalink": str(raw_post.get("permalink") or f"https://www.threads.net/@{username}"),
                        "timestamp": ts_str,
                        "age_days": round(age_days, 2),
                        "is_reply": is_reply_post,
                        "media_type": str(raw_post.get("media_type") or "TEXT_POST").upper(),
                        "total_images_count": total_imgs_in_post,
                        "image_urls": ocr_target_urls,
                        "matched_keyword": f"{kw} ({s_mode})",
                        "segment": detected_seg if detected_seg != "KOMUNITI_HARIAN_MY" else source_cat,
                        "my_tag": my_tag,
                        "priority_score": my_score + freshness_bonus + root_bonus,
                    }
                )
            time.sleep(0.22)

        console.print(
            f"  [dim]• [{source_cat}] Kata kunci [bold white]'{kw}'[/bold white]: "
            f"{kw_raw_hits} pos mentah → [green]{kw_my_hits} pos Malaysia layak[/green][/dim]"
        )

    qualified_pool.sort(key=lambda x: (x["priority_score"], -x["age_days"]), reverse=True)
    chosen_10: List[Dict[str, Any]] = []
    used_authors: Set[str] = set()

    for post in qualified_pool:
        ukey = post["username"].lower()
        if ukey in used_authors:
            continue
        used_authors.add(ukey)
        chosen_10.append(post)
        if len(chosen_10) >= target_count:
            break

    return chosen_10, stats


def run_single_image_ocr_384px(posts: List[Dict[str, Any]]) -> int:
    """
    Memproses OCR gambar pada saiz 384px melalui X07_vision_ocr_analyzer.py:
    - Jika pos TIADA gambar, OCR tidak dijalankan langsung.
    - Jika pos ada gambar (walaupun 4 gambar), baca maksimum 2 gambar pertama sahaja.
    - 1 gambar per panggilan VLM berserta `reset()`.
    """
    posts_with_imgs = [p for p in posts if p.get("image_urls")]
    if not posts_with_imgs:
        console.print("\n[dim]ℹ️ Tiada gambar dalam 10 pos terpilih — langkau pemuatan VLM OCR.[/dim]")
        return 0

    total_imgs = sum(len(p["image_urls"]) for p in posts_with_imgs)
    console.print(
        f"\n[bold cyan]👁️ Memulakan Vision OCR ({OCR_MAX_DIM_PX}px | Maks {MAX_IMAGES_PER_POST_OCR} gambar/pos | "
        f"1 Gambar = 1 Panggilan VLM + reset()) untuk {total_imgs} gambar...[/bold cyan]"
    )

    processed_calls = 0
    try:
        vlm_llm = x07.vision_analyzer.ensure_loaded()
        for post in posts_with_imgs:
            img_urls: List[str] = post["image_urls"][:MAX_IMAGES_PER_POST_OCR]
            total_orig = int(post.get("total_images_count") or len(img_urls))
            ocr_records: List[Dict[str, Any]] = []

            for idx, img_url in enumerate(img_urls, 1):
                if vlm_llm is not None and hasattr(vlm_llm, "reset"):
                    vlm_llm.reset()

                t0 = time.perf_counter()
                ok_v, items_v, meta_v = x07.vision_analyzer.analyze_images(
                    image_sources=[img_url],
                    auto_unload=False,
                    max_dim=OCR_MAX_DIM_PX,
                    context_hint=f"Threads post by @{post['username']}: {post['text'][:120]}",
                    skip_failed=True,
                )
                elapsed_s = round(time.perf_counter() - t0, 2)
                processed_calls += 1

                if ok_v and items_v:
                    it = items_v[0]
                    ocr_records.append(
                        {
                            "image_index": idx,
                            "dimensions": it.get("dimensions", f"<={OCR_MAX_DIM_PX}px"),
                            "compressed_kb": it.get("compressed_kb", 0.0),
                            "ocr_text": it.get("ocr_text", "None"),
                            "detected_objects": it.get("detected_objects", []),
                            "retro_angle": it.get("retro_nostalgia_angle", ""),
                            "latency_sec": elapsed_s,
                        }
                    )
                    console.print(
                        f"  [green]✅ OCR @{post['username']} [Gambar {idx}/{len(img_urls)} "
                        f"(asal: {total_orig}) | {it.get('dimensions')} | {it.get('compressed_kb')} KB | {elapsed_s}s]:[/green] "
                        f"OCR='{it.get('ocr_text')}' | Objek={it.get('detected_objects')}"
                    )
                else:
                    err_txt = meta_v.get("error") or str(meta_v.get("skipped_errors") or "Tiada hasil")
                    console.print(
                        f"  [yellow]⚠️ OCR @{post['username']} [Gambar {idx}/{len(img_urls)} | {elapsed_s}s]: {err_txt}[/yellow]"
                    )

            post["ocr_results"] = ocr_records
    finally:
        x07.vision_analyzer.unload()

    return processed_calls


def generate_stateless_malay_replies(posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Menjana tepat 1 balasan santai Bahasa Melayu Malaysia bagi setiap pos (10 pos = 10 balasan)
    menggunakan Qwen3.5-4B dengan `llm.reset()` stateless dan 4 Mood Penalaan Stabil (0.30-0.52).
    """
    if not posts:
        return []

    console.print(
        f"\n[bold cyan]🧠 Memuatkan Qwen3.5-4B untuk penjanaan {len(posts)} balasan "
        f"(Stateless 1-Tugas 1-Panggilan dengan llm.reset() & 4 Mood Stabil 0.30-0.52)...[/bold cyan]"
    )

    llm = x06.llm_engine.ensure_loaded()
    results: List[Dict[str, Any]] = []

    try:
        for idx, post in enumerate(posts, 1):
            mood = STABILIZED_4_MOODS[(idx - 1) % len(STABILIZED_4_MOODS)]

            ocr_summary_lines: List[str] = []
            for orec in post.get("ocr_results") or []:
                ocr_summary_lines.append(
                    f"Gambar #{orec['image_index']}: OCR='{orec['ocr_text']}', "
                    f"Objek={', '.join(orec.get('detected_objects') or [])}, "
                    f"Konteks='{orec.get('retro_angle')}'"
                )
            ocr_block = (
                "\nMAKLUMAT GAMBAR (OCR 384px):\n" + "\n".join(ocr_summary_lines)
                if ocr_summary_lines
                else ""
            )

            system_prompt = (
                "Anda ialah admin halaman 'PS2 Retro Nostalgia' (@ps2retro.my) di Malaysia. "
                "Tugas anda ialah menulis 1 balasan komen ringkas (1 hingga 2 ayat sahaja, 60 hingga 240 aksara) "
                "dalam Bahasa Melayu harian Malaysia yang tepat mengikut topik hantaran rakan komuniti.\n"
                "CONTOH GAYA BAHASA MALAYSIA YANG BETUL:\n"
                "- 'Betul sangat tu geng, bila parcel dah sampai depan pintu memang hilang penat kerja seharian. Berbaloi tak barang tu bila dah cuba?'\n"
                "- 'Padu betul perkongsian ni, teringat zaman lepak dengan kawan-kawan sambil sembang isu semasa kat kedai mamak.'\n"
                "PERATURAN WAJIB:\n"
                "1. Balas terus mengikut isi hantaran asal (sama ada berita, sukan, bisnes kecil, Shopee, cerita harian, atau retro gaming) tanpa memaksa topik luar.\n"
                "2. Guna ganti nama diri 'min' atau 'admin' dan sapaan 'korang' atau 'geng' (jangan guna 'Hey geng, admin sini lagi').\n"
                "3. Dilarang guna kosa kata Indonesia (seperti sore, ribet, banget, nggak, bisa, bikin, bareng, kalian, kamu).\n"
                "4. Dilarang letak sebarang emoji, hashtag (#), pautan URL, atau promosi jualan.\n"
                f"ARAHAN MOOD ({mood['code']} - {mood['name']}): {mood['style_hint']}"
            )

            user_prompt = (
                f"SEGMEN KOMUNITI: {post.get('segment', 'KOMUNITI_MY')}\n"
                f"PENULIS HANTARAN: @{post['username']} ({post['display_name']})\n"
                f"TEKS HANTARAN ASAL:\n\"{post['text']}\"{ocr_block}\n\n"
                "Tulis 1 balasan komen santai Bahasa Melayu Malaysia yang relevan dengan pos di atas (1-2 ayat, 0 emoji, 0 hashtag, 0 pautan):"
            )

            best_reply = ""
            raw_reply = ""
            inf_meta: Dict[str, Any] = {}

            for attempt in range(1, 4):
                if hasattr(llm, "reset"):
                    llm.reset()

                inf = x06.llm_engine.generate_chat(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=mood["temperature"],
                    max_tokens=180,
                    top_p=mood["top_p"],
                    top_k=mood["top_k"],
                    repeat_penalty=mood["repeat_penalty"],
                    enforce_natural_bm=False,
                )
                raw_reply = inf["raw_text"]
                cleaned_reply = t03.scrub_indonesian_to_bm(
                    raw_reply,
                    replace_first_person=True,
                    strip_emojis=True,
                    strip_hashtags=True,
                )
                if len(cleaned_reply) > 320:
                    cleaned_reply = x06.trim_to_sentence_boundary(cleaned_reply, max_chars=320, min_keep=60)

                inf_meta = {
                    "attempt": attempt,
                    "elapsed_sec": inf["elapsed_sec"],
                    "completion_tokens": inf["completion_tokens"],
                    "tok_per_sec": inf["tok_per_sec"],
                }
                if len(cleaned_reply) >= 25:
                    best_reply = cleaned_reply
                    break

            if not best_reply:
                best_reply = "Memang padu perkongsian ni geng, harap urusan korang hari ni dipermudahkan."

            item_out = dict(post)
            item_out["mood"] = mood
            item_out["raw_llm_output"] = raw_reply.strip()
            item_out["final_reply_bm"] = best_reply
            item_out["reply_chars"] = len(best_reply)
            item_out["llm_metrics"] = inf_meta
            results.append(item_out)

    finally:
        x06.llm_engine.unload()

    return results


def render_rich_debugging_report(
    creds: Any,
    search_stats: Dict[str, Any],
    ocr_calls_count: int,
    replied_items: List[Dict[str, Any]],
) -> None:
    """Memaparkan laporan debugging gaya Rich bagi setiap pos dan balasan di terminal."""
    summary_tbl = Table(
        title="RINGKASAN UJIAN DRY-RUN THREADS (exp22 :: BACA & BALAS DI TERMINAL SAHAJA)",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    summary_tbl.add_column("Parameter Sesi", style="bold white", width=30)
    summary_tbl.add_column("Nilai / Status", style="green")

    summary_tbl.add_row("Mod Pelaksanaan", "DRY-RUN 100% (TIADA BALASAN DIHANTAR KE THREADS)")
    summary_tbl.add_row("Akaun & Sumber Token", f"@{creds.username} (ID: {creds.user_id}) | {creds.source}")
    summary_tbl.add_row("Kata Kunci Diimbas", f"{search_stats['keywords_queried']} kata kunci pelbagai segmen MY")
    summary_tbl.add_row("Hantaran Diimbas", f"{search_stats['raw_posts_scanned']} pos mentah (Had umur <= {MAX_POST_AGE_DAYS} hari)")
    summary_tbl.add_row(
        "Tapisan Komuniti MY (T03)",
        f"Dipilih: {len(replied_items)}/{TARGET_POSTS_COUNT} | "
        f"Tolak >45h: {search_stats['skipped_old_over_45d']} | "
        f"Tolak Bukan-MY/ID: {search_stats['skipped_non_my_or_id']}",
    )
    summary_tbl.add_row("Panggilan OCR VLM (384px)", f"{ocr_calls_count} panggilan terasing (Maks 2 gambar/pos, 1 reset()/gambar)")
    console.print(Panel.fit(summary_tbl, border_style="bright_blue"))

    for idx, item in enumerate(replied_items, 1):
        mood = item["mood"]
        metrics = item["llm_metrics"]
        ocr_list = item.get("ocr_results") or []
        total_orig_imgs = int(item.get("total_images_count") or 0)
        ocr_read_imgs = len(item.get("image_urls") or [])

        detail_tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        detail_tbl.add_column("Kunci", style="bold yellow", width=22)
        detail_tbl.add_column("Kandungan", style="white")

        detail_tbl.add_row(
            "Penulis & Segmen",
            f"@{item['username']} ({item['display_name']}) | Pengikut: {item['followers_count']} | "
            f"Segmen: [bold magenta]{item.get('segment', 'KOMUNITI_MY')}[/bold magenta] | Tag: [green]{item['my_tag']}[/green]",
        )
        detail_tbl.add_row(
            "Kesegaran & Media",
            f"{item['age_days']} hari lalu | Jenis: {item['media_type']} (Gambar: {total_orig_imgs}, OCR: {ocr_read_imgs}) | Kata Kunci: '{item['matched_keyword']}'",
        )
        detail_tbl.add_row("Pautan Hantaran", item["permalink"])
        detail_tbl.add_row("Hantaran Asal", f"[cyan]{item['text']}[/cyan]")

        if ocr_list:
            ocr_formatted = " || ".join(
                f"Img#{o['image_index']} ({o['dimensions']}, {o['compressed_kb']}KB): OCR=[{o['ocr_text']}]"
                for o in ocr_list
            )
            detail_tbl.add_row("Hasil OCR (384px)", f"[magenta]{ocr_formatted}[/magenta]")

        detail_tbl.add_row(
            "Mood & Parameter LLM",
            f"[bold]{mood['code']} ({mood['name']})[/bold] | "
            f"temp={mood['temperature']} | top_p={mood['top_p']} | top_k={mood['top_k']} | "
            f"repeat_penalty={mood['repeat_penalty']} | {metrics['elapsed_sec']}s ({metrics['tok_per_sec']} tok/s)",
        )
        detail_tbl.add_row(
            f"Balasan AI ({item['reply_chars']} aksara)",
            f"[bold green]{item['final_reply_bm']}[/bold green]",
        )

        console.print(
            Panel(
                detail_tbl,
                title=f"[bold white]POS #{idx:02d}/{len(replied_items):02d} :: @{item['username']} ({item.get('segment', 'MY')})[/bold white]",
                subtitle="[dim]DRY-RUN TERMINAL SAHAJA (1 POS = 1 BALASAN)[/dim]",
                border_style="cyan" if idx % 2 == 1 else "green",
            )
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="exp22: Ujian Dry-Run Baca 10 Pos Threads Malaysia & Jana 10 Balasan LLM di Terminal"
    )
    parser.add_argument("--limit", type=int, default=10, help="Bilangan pos & balasan dry-run (lalai: 10).")
    parser.add_argument("--keywords", type=int, default=16, help="Bilangan kata kunci carian pelbagai kategori (lalai: 16).")
    args = parser.parse_args()

    target_limit = max(1, min(10, args.limit))
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: DRY-RUN SEMBANG KOMUNITI THREADS MALAYSIA (exp22)[/bold cyan]\n"
            "[dim]Mod Selamat: Baca 10 pos segar (<=45 hari) merentasi semua kategori Malaysia, OCR 384px "
            "(maks 2 gambar/pos, 1 gambar/panggilan), & jana 10 balasan di terminal sahaja.[/dim]",
            border_style="cyan",
        )
    )

    creds = t02.load_threads_credentials(sync_gh_secret=False)
    client = ThreadsDryRunDiscoveryClient(
        access_token=creds.access_token,
        own_username=creds.username,
    )

    selected_posts, search_stats = collect_10_fresh_malaysian_posts(
        client=client,
        target_count=target_limit,
        max_keywords=max(8, min(22, args.keywords)),
    )

    if not selected_posts:
        console.print(
            Panel(
                f"[bold yellow]Tiada hantaran segar (<=45 hari) yang sepadan ditemui pada larian ini.[/bold yellow]\n"
                f"Statistik Imbasan: {json.dumps(search_stats, ensure_ascii=False)}",
                border_style="yellow",
            )
        )
        return 0

    ocr_calls_count = run_single_image_ocr_384px(selected_posts)
    replied_items = generate_stateless_malay_replies(selected_posts)
    render_rich_debugging_report(
        creds=creds,
        search_stats=search_stats,
        ocr_calls_count=ocr_calls_count,
        replied_items=replied_items,
    )

    debug_payload = {
        "run_at_myt": datetime.now(tz=MYT).isoformat(),
        "mode": "DRY_RUN_TERMINAL_ONLY",
        "account": creds.username,
        "search_stats": search_stats,
        "ocr_calls_count": ocr_calls_count,
        "items": replied_items,
    }
    DEBUG_REPORT_PATH.write_text(json.dumps(debug_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(
        f"\n[bold green]✅ Ujian Dry-Run Selesai ({len(replied_items)}/{target_limit} balasan dijana di terminal sahaja).[/bold green]\n"
        f"[dim]Salinan log JSON debugging disimpan di: {DEBUG_REPORT_PATH}[/dim]"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
