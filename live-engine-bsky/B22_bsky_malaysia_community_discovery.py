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
# 3. Perlindungan Ketat:
#    - Segerak senarai `getFollows` terkini + rekod DB + `viewer.following` supaya
#      TIDAK PERNAH follow akaun yang sudah di-follow.
#    - Semak `liked_posts` DB + `viewer.like` supaya TIDAK PERNAH like pos yang
#      sudah di-like dan TIDAK PERNAH klik unlike.
#    - Tapis akaun mati (`>60 hari` tiada pos) & akaun kosong (`<3 pos`).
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

# ==============================================================================
# 1. BANK 140+ KATA KUNCI KURASI MALAYSIA (8 SEGMEN KOMUNITI & TOKOH)
# ==============================================================================
MALAYSIA_CURATED_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "AFFILIATE_SHOPEE_LAZADA": {
        "label": "Pembeli & Affiliate (Shopee / TikTok / Lazada)",
        "ai_topic": "pembeli online Malaysia, affiliate Shopee, TikTok Shop, Lazada, racun barang murah dan ulasan parcel",
        "keywords": [
            "shopee malaysia", "affiliate shopee", "racun shopee", "lazada malaysia",
            "tiktok shop malaysia", "beli kat shopee", "link shopee", "voucher shopee",
            "barang murah shopee", "parcel sampai", "cod malaysia", "beg kuning",
            "review barang shopee", "sale shopee", "promo lazada", "shopping online malaysia",
            "checkout shopee", "free shipping shopee",
        ],
    },
    "BERITA_MEDIA_MY": {
        "label": "Berita, Media & Isu Semasa Malaysia",
        "ai_topic": "berita semasa Malaysia, TV3, Buletin Utama, Malaysiakini, Astro Awani, Bernama dan akhbar tempatan",
        "keywords": [
            "buletin utama", "tv3 malaysia", "malaysiakini", "astro awani",
            "bernama", "sinar harian", "berita harian", "harian metro",
            "kosmo online", "berita malaysia", "isu semasa malaysia", "terkini malaysia",
            "malaysia gazette", "free malaysia today", "utusan malaysia", "rtm berita",
            "berita terkini", "laporan khas",
        ],
    },
    "POLITIK_TOKOH_MY": {
        "label": "Tokoh & Politik Malaysia",
        "ai_topic": "tokoh politik Malaysia, pemimpin negara, parlimen, kerajaan dan perbincangan semasa di Malaysia",
        "keywords": [
            "anwar ibrahim", "pmx", "rafizi ramli", "khairy jamaluddin",
            "syed saddiq", "anthony loke", "hannah yeoh", "politik malaysia",
            "parlimen malaysia", "dewan rakyat", "kerajaan madani", "menteri malaysia",
            "pilihan raya malaysia", "rakyat malaysia", "ekonomi malaysia", "belanjawan malaysia",
            "ahli parlimen", "kabinet malaysia",
        ],
    },
    "SUKAN_MALAYSIA": {
        "label": "Sukan & Atlet Malaysia",
        "ai_topic": "sukan Malaysia, bola sepak tempatan, badminton negara, Harimau Malaya, JDT dan atlet Malaysia",
        "keywords": [
            "harimau malaya", "jdt", "selangor fc", "liga super malaysia",
            "badminton malaysia", "lee zii jia", "fam malaysia", "sukan malaysia",
            "sepang circuit", "motogp malaysia", "skuad kebangsaan", "stadium bukit jalil",
            "piala malaysia", "futsal malaysia", "aaron chia", "stadium sultan ibrahim",
            "terengganu fc", "sabah fc",
        ],
    },
    "GAMER_RETRO_HANDHELD_MY": {
        "label": "Gamer, Konsol Retro & Handheld Malaysia",
        "ai_topic": "gamer Malaysia, peminat PS2, konsol retro, retro handheld seperti Anbernic RG35XX dan Miyoo Mini",
        "keywords": [
            "gamer malaysia", "ps2 malaysia", "playstation malaysia", "konsol retro",
            "game retro", "anbernic", "rg35xx", "miyoo mini",
            "retroid pocket", "handheld gaming", "layan game", "main game",
            "zaman ps2", "kedai game", "psp malaysia", "pc gaming malaysia",
            "game zaman dulu", "emulator ps2",
        ],
    },
    "GAYA_HIDUP_NEGERI_MY": {
        "label": "Gaya Hidup, Makanan & Warga Negeri Malaysia",
        "ai_topic": "kehidupan harian rakyat Malaysia, makanan tempatan, kedai mamak, kopi dan negeri-negeri di Malaysia",
        "keywords": [
            "kuala lumpur", "selangor", "pulau pinang", "johor bahru",
            "sarawak", "sabah", "kedai mamak", "nasi lemak",
            "teh tarik", "kopi malaysia", "balik kampung", "lepas kerja",
            "warga malaysia", "geng malaysia", "hujan lebat kl", "lrt mrt",
            "roti canai", "pasar malam",
        ],
    },
    "HIBURAN_MUZIK_FILEM_MY": {
        "label": "Hiburan, Filem & Muzik Tempatan",
        "ai_topic": "filem tempatan Malaysia, lagu Melayu, konsert di Kuala Lumpur, drama dan hiburan Malaysia",
        "keywords": [
            "filem malaysia", "wayang malaysia", "lagu melayu", "muzik malaysia",
            "konsert kl", "drama melayu", "artis malaysia", "band tempatan",
            "indie malaysia", "ost drama", "pawagam malaysia", "hiburan malaysia",
            "lagu rock kapak", "lagu 2000an",
        ],
    },
    "TECH_AUTOMOTIF_MY": {
        "label": "Teknologi, Gajet & Automotif Malaysia",
        "ai_topic": "teknologi dan gajet di Malaysia, kereta tempatan Proton Perodua, motosikal dan komuniti tech Malaysia",
        "keywords": [
            "proton", "perodua", "kereta malaysia", "motor malaysia",
            "tech malaysia", "gajet malaysia", "telefon pintar", "iphone malaysia",
            "android malaysia", "komuniti tech", "lebuhraya plus", "kapcai malaysia",
            "myvi", "saga",
        ],
    },
}

MALAY_IDENTITY_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "penang", "pulau pinang",
    "sarawak", "sabah", "perak", "kedah", "kelantan", "terengganu", "pahang",
    "melaka", "negeri sembilan", "putrajaya", "cyberjaya", "shah alam", "petaling jaya",
    "subang", "cheras", "ampang", "rawang", "ipoh", "kuantan", "kuching", "kota kinabalu",
    "korang", "geng", "layan", "padu", "syok", "memang", "tak boleh", "kat mana",
    "macam mana", "sebab", "sangat", "sedap", "murah", "shopee", "lazada", "mamak",
    "ringgit", "rm", "pmx", "jdt", "harimau malaya", "buletin utama", "awani",
)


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

            for cat_key, info in MALAYSIA_CURATED_CATEGORIES.items():
                for kw in info["keywords"]:
                    kw_norm = kw.strip().lower()
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO keyword_history (
                            keyword, category, source, times_used, last_used_epoch, hits_found
                        ) VALUES (?, ?, 'CURATED_MY', 0, 0, 0)
                        """,
                        (kw_norm, cat_key),
                    )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_keywords(self, limit: int = 45) -> List[str]:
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
        count: int = 8,
        exclude_keywords: Optional[Set[str]] = None,
    ) -> List[Tuple[str, str]]:
        excl = exclude_keywords or set()
        conn = sqlite3.connect(str(self.db_path))
        try:
            if category_filter != "auto" and category_filter in MALAYSIA_CURATED_CATEGORIES:
                rows = conn.execute(
                    """
                    SELECT keyword, category FROM keyword_history
                    WHERE category = ?
                    ORDER BY times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (category_filter, count * 3),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT keyword, category FROM keyword_history
                    ORDER BY times_used ASC, last_used_epoch ASC, RANDOM()
                    LIMIT ?
                    """,
                    (count * 4,),
                ).fetchall()
        finally:
            conn.close()

        pool = [(str(r[0]), str(r[1])) for r in rows if str(r[0]) not in excl]
        random.shuffle(pool)

        selected: List[Tuple[str, str]] = []
        seen_cats: Set[str] = set()
        for kw, cat in pool:
            if len(selected) >= count:
                break
            if category_filter == "auto" and cat in seen_cats and len(seen_cats) < len(MALAYSIA_CURATED_CATEGORIES):
                continue
            selected.append((kw, cat))
            seen_cats.add(cat)

        if len(selected) < count:
            for kw, cat in pool:
                if len(selected) >= count:
                    break
                if (kw, cat) not in selected:
                    selected.append((kw, cat))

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
                    acc.get("category", "GAYA_HIDUP_NEGERI_MY"),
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
# 3. PENJANA KATA KUNCI AI (`QWEN3.5-4B` — STATELESS DENGAN SANDARAN CI)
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


def generate_ai_malaysian_keywords(
    recent_keywords: List[str],
    category_filter: str = "auto",
    target_count: int = 6,
) -> List[Tuple[str, str]]:
    """
    Menggunakan model `Qwen3.5-4B` (tempatan WSL atau muat turun otomatis di CI)
    untuk menjana kata kunci carian baharu khusus rakyat Malaysia yang belum digunakan.
    """
    try:
        from llama_cpp import Llama
    except Exception:
        return []

    local_path, hf_repo, hf_file = _resolve_gguf_model()

    if category_filter != "auto" and category_filter in MALAYSIA_CURATED_CATEGORIES:
        chosen_cats = [category_filter]
    else:
        chosen_cats = random.sample(list(MALAYSIA_CURATED_CATEGORIES.keys()), k=min(3, len(MALAYSIA_CURATED_CATEGORIES)))

    cat_descriptions = "\n".join(
        f"- {c}: {MALAYSIA_CURATED_CATEGORIES[c]['ai_topic']}" for c in chosen_cats
    )
    avoid_str = ", ".join(recent_keywords[:30]) if recent_keywords else "tiada"

    sys_prompt = (
        "Anda ialah pakar carian media sosial di Malaysia. Tugas anda ialah mencadangkan frasa kata kunci "
        "carian pendek (1 hingga 3 patah perkataan sahaja) yang biasa ditaip atau ditulis oleh rakyat Malaysia "
        "di media sosial dalam Bahasa Melayu Malaysia atau istilah tempatan.\n"
        "PERATURAN WAJIB:\n"
        "1. Jawab HANYA dalam format JSON senarai objek seperti: "
        '[{"category": "KOD_KATEGORI", "keyword": "frasa carian"}]\n'
        "2. Jangan guna sebarang kata kunci yang ada dalam senarai ELAKKAN.\n"
        "3. Jangan tulis penerangan tambahan di luar JSON."
    )
    usr_prompt = (
        f"KATEGORI SASARAN:\n{cat_descriptions}\n\n"
        f"SENARAI KATA KUNCI PERLU DIELAKKAN (SUDAH DIGUNA):\n{avoid_str}\n\n"
        f"Jana {target_count} kata kunci carian baharu yang segar dan semula jadi untuk rakyat Malaysia:"
    )

    try:
        if local_path is not None:
            console.print(f"[cyan]🧠 Menjana kata kunci segar Malaysia menggunakan AI ({local_path.name})...[/cyan]")
            llm = Llama(model_path=str(local_path), n_ctx=1536, n_threads=4, n_gpu_layers=0, verbose=False)
        else:
            console.print(f"[cyan]🧠 Memuatkan model AI ({hf_file}) untuk menjana kata kunci segar Malaysia...[/cyan]")
            llm = Llama.from_pretrained(repo_id=hf_repo, filename=hf_file, n_ctx=1536, n_threads=4, verbose=False)

        resp: Any = llm.create_chat_completion(
            messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
            temperature=0.52,
            top_p=0.88,
            top_k=35,
            repeat_penalty=1.15,
            max_tokens=260,
        )
        raw = str(resp["choices"][0]["message"]["content"] or "")
        raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()

        m = re.search(r"\[.*\]", raw, flags=re.DOTALL)
        if not m:
            return []
        parsed = json.loads(m.group(0))
        avoid_set = {k.lower().strip() for k in recent_keywords}
        results: List[Tuple[str, str]] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            kw = re.sub(r"\s+", " ", str(item.get("keyword") or "")).strip().lower()
            cat = str(item.get("category") or chosen_cats[0]).strip()
            if cat not in MALAYSIA_CURATED_CATEGORIES:
                cat = chosen_cats[0]
            if 3 <= len(kw) <= 35 and kw not in avoid_set:
                avoid_set.add(kw)
                results.append((kw, cat))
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

    def fetch_current_following_dids(self, max_pages: int = 8) -> List[Dict[str, str]]:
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

            for lang_param in (None, "ms"):
                params: Dict[str, Any] = {"q": kw, "limit": 25, "sort": "latest"}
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
                            if txt and not entry["sample_post"]:
                                entry["sample_post"] = txt[:160]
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
                                and len(txt) >= 22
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
                    params={"q": kw, "limit": 15},
                    timeout=20,
                )
                if r_act.status_code == 200:
                    for actor in r_act.json().get("actors") or []:
                        adid = str(actor.get("did") or "")
                        ahandle = str(actor.get("handle") or "")
                        if not adid or adid == self.did:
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

    def verify_account_recent_activity(self, did: str) -> Tuple[bool, str, str, str, bool]:
        """
        Menyemak suapan terkini pemilik akaun (`getAuthorFeed`) bagi memastikan:
        - Akaun aktif (pos terakhir <= 60 hari).
        - Menyemak sama ada pos teratas sudah pernah di-like (`viewer.like`) supaya
          tidak pernah like dua kali atau unlike.
        """
        now_utc = datetime.now(timezone.utc)
        try:
            resp = requests.get(
                f"{self.user_pds}/xrpc/app.bsky.feed.getAuthorFeed",
                headers=self._headers(),
                params={"actor": did, "limit": 2, "filter": "posts_no_replies"},
                timeout=20,
            )
            if resp.status_code != 200:
                return False, "", "", "", True
            feed = resp.json().get("feed") or []
            if not feed:
                return False, "", "", "", True

            top_post = feed[0].get("post") or {}
            rec = top_post.get("record") or {}
            viewer_p = top_post.get("viewer") or {}
            already_liked = bool(viewer_p.get("like"))

            created_at = str(rec.get("createdAt") or top_post.get("indexedAt") or "")
            age_days = _parse_iso_age_days(created_at, now_utc)
            if age_days is None or age_days > MAX_INACTIVE_DAYS:
                return False, created_at, "", "", already_liked

            return (
                True,
                created_at,
                str(top_post.get("uri") or ""),
                str(top_post.get("cid") or ""),
                already_liked,
            )
        except Exception:
            return False, "", "", "", True

    def evaluate_and_filter_accounts(
        self,
        candidate_map: Dict[str, Dict[str, Any]],
        known_dids: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        all_dids = [d for d in candidate_map.keys() if known_dids.get(d) != "FOLLOWED"]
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
                disp_name = str(prof.get("displayName") or handle).strip()
                bio = re.sub(r"\s+", " ", str(prof.get("description") or "")).strip()
                sample_post = str(c_info.get("sample_post") or "")
                blob = f"{handle} {disp_name} {bio} {sample_post}".lower()

                my_hits = sum(1 for sig in MALAY_IDENTITY_SIGNALS if sig in blob)
                is_ms = bool(c_info.get("is_ms_lang")) or (my_hits >= 1)

                if not is_ms and my_hits == 0:
                    continue

                score = 20
                if c_info.get("is_ms_lang"):
                    score += 35
                score += min(5, my_hits) * 15
                score += min(3, len(c_info.get("matched_keywords") or [])) * 12

                if 5 <= followers_cnt <= 50000:
                    score += 12
                if posts_cnt >= 15:
                    score += 12
                if follows_cnt >= 10:
                    score += 8

                last_iso = str(c_info.get("latest_post_iso") or "")
                if last_iso:
                    age_d = _parse_iso_age_days(last_iso, now_utc)
                    if age_d is not None and age_d > MAX_INACTIVE_DAYS:
                        continue

                evaluated.append(
                    {
                        "did": did,
                        "handle": handle,
                        "display_name": disp_name[:28],
                        "category": str(c_info.get("category") or "GAYA_HIDUP_NEGERI_MY"),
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
        return evaluated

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
    parser.add_argument("--repost-limit", type=int, default=1, help="Had repost organik pos tempatan menarik (lalai: 1).")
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
    target_reposts = max(0, min(2, args.repost_limit)) if do_like else 0

    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    store = MalaysiaDiscoveryStore(DISCOVERY_DB_PATH)
    recent_kws = store.get_recent_keywords(limit=45)
    liked_uris = store.get_liked_uris()
    reposted_uris = store.get_reposted_uris()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENEMUAN KOMUNITI & PEMINAT MALAYSIA (B22)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Akaun: @{BSKY_HANDLE} | Kategori: {args.category} | "
            f"Sasaran: {target_follows} Follow Baharu + {target_likes} Like Organik[/dim]",
            border_style="cyan",
        )
    )

    engine = BlueskyMalaysiaEngine(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    engine.login()

    # Segerakkan senarai akaun yang sudah diikuti di Bluesky supaya 0% risiko re-follow
    with console.status("[cyan]Menyegerakkan senarai following semasa untuk elak ulangan...[/cyan]"):
        live_follows = engine.fetch_current_following_dids(max_pages=8)
        synced_new = store.sync_live_follows_into_db(live_follows, now_myt.isoformat())
    known_dids = store.get_known_dids()
    already_followed_set = {d for d, st in known_dids.items() if st == "FOLLOWED"}
    console.print(f"[dim]🛡️ Perlindungan Anti-Ulangan Aktif: {len(already_followed_set)} akaun sudah di-follow & {len(liked_uris)} pos sudah di-like dikecualikan.[/dim]")

    # Susun pelan kata kunci pusingan #1 (AI + Bank Kurasi DB)
    keyword_plan: List[Tuple[str, str, str]] = []
    if not args.no_ai:
        ai_kws = generate_ai_malaysian_keywords(
            recent_keywords=recent_kws,
            category_filter=args.category,
            target_count=6,
        )
        for kw, cat in ai_kws:
            keyword_plan.append((kw, cat, "AI_QWEN"))

    needed_curated = max(6, 14 - len(keyword_plan))
    curated_kws = store.pick_fresh_curated_keywords(
        category_filter=args.category,
        count=needed_curated,
        exclude_keywords={k[0] for k in keyword_plan},
    )
    for kw, cat in curated_kws:
        keyword_plan.append((kw, cat, "CURATED_MY"))

    kw_summary = ", ".join(f"{k[0]} [{k[2]}]" for k in keyword_plan)
    console.print(Panel(f"[bold yellow]Kata Kunci Pusingan #1 ({len(keyword_plan)}):[/bold yellow]\n[white]{kw_summary}[/white]", border_style="yellow"))

    with console.status("[bold cyan]Mengimbas hantaran & komuniti aktif Malaysia di Bluesky...[/bold cyan]"):
        cand_map, interesting_posts = engine.search_malaysian_posts_and_actors(
            keyword_plan=keyword_plan,
            store=store,
            now_epoch=now_epoch,
        )
        candidates = engine.evaluate_and_filter_accounts(candidate_map=cand_map, known_dids=known_dids)

    # Pusingan #2 (Auto Top-Up) jika calon aktif baharu atau pos belum cukup untuk target 25 + 25
    if (do_follow and len(candidates) < target_follows + 8) or (do_like and len(interesting_posts) < target_likes + 8):
        extra_kws = store.pick_fresh_curated_keywords(
            category_filter=args.category,
            count=10,
            exclude_keywords={k[0] for k in keyword_plan},
        )
        if extra_kws:
            extra_plan = [(kw, cat, "CURATED_TOPUP") for kw, cat in extra_kws]
            console.print(f"[cyan]🔄 Menambah {len(extra_plan)} kata kunci pusingan #2 supaya cukup sasaran 25 follow & 25 like...[/cyan]")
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

    for c in candidates:
        store.save_account(c)

    top_view = candidates[:35]
    tbl = Table(
        title=f"Calon Baharu Rakyat & Komuniti Malaysia Aktif ({len(candidates)} layak | Paparan Top {len(top_view)})",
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
                "[bold green]Simulasi Selesai! Untuk jalankan mod organik penuh (25 Follow + 25 Like):[/bold green]\n"
                "[cyan]python3 live-engine-bsky/B22_bsky_malaysia_community_discovery.py --engage --follow-limit 25 --like-limit 25[/cyan]",
                border_style="green",
            )
        )
        return

    # 1. Pelaksanaan Like Organik (Tepat sehingga target_likes, 0 risiko unlike/duplicate)
    liked_done = 0
    reposted_done = 0
    if do_like and interesting_posts:
        fresh_posts = [p for p in interesting_posts if p["uri"] not in liked_uris]
        random.shuffle(fresh_posts)
        fresh_posts.sort(key=lambda x: 1 if x.get("is_ms") else 0, reverse=True)
        like_targets = fresh_posts[:target_likes]

        console.print(f"\n[bold cyan]❤️ Menyukai {len(like_targets)} hantaran menarik komuniti Malaysia (Anti-Unlike Aktif)...[/bold cyan]")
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
                    f"[dim]{p['text'][:70]}...[/dim]"
                )
            except Exception as exc:
                console.print(f"  [yellow]⚠️ Langkau like pos @{p['author_handle']}: {exc}[/yellow]")
                if "429" in str(exc) or "RateLimit" in str(exc):
                    break

            if idx < len(like_targets):
                time.sleep(max(2.0, args.delay + random.uniform(-0.5, 1.5)))

        # 1 Repost organik pada pos tempatan paling menarik supaya profil abang sentiasa hidup
        if target_reposts > 0:
            repost_pool = [
                p for p in fresh_posts
                if p.get("is_ms")
                and p["uri"] not in reposted_uris
                and not p.get("already_reposted_live")
                and p.get("engagement", 0) >= 1
            ]
            if repost_pool:
                repost_pool.sort(key=lambda x: x.get("engagement", 0), reverse=True)
                chosen_rp = repost_pool[0]
                try:
                    time.sleep(2.2)
                    engine.repost_post(chosen_rp["uri"], chosen_rp["cid"])
                    reposted_uris.add(chosen_rp["uri"])
                    reposted_done += 1
                    store.save_reposted_post(
                        post_uri=chosen_rp["uri"],
                        post_cid=chosen_rp["cid"],
                        author_handle=chosen_rp["author_handle"],
                        category=chosen_rp["category"],
                        snippet=chosen_rp["text"],
                        reposted_at_iso=datetime.now(tz=MYT).isoformat(),
                    )
                    console.print(
                        f"  [blue]🔁 Repost organik pos menarik @{chosen_rp['author_handle']}:[/blue] "
                        f"[dim]{chosen_rp['text'][:70]}...[/dim]"
                    )
                except Exception:
                    pass

    # 2. Pelaksanaan Follow Organik (Tepat 25 akaun aktif baharu, 0 risiko re-follow)
    followed_done = 0
    skipped_inactive = 0
    if do_follow and candidates:
        console.print(f"\n[bold cyan]🤝 Mengesahkan keaktifan & mengikuti {target_follows} akaun baharu Malaysia...[/bold cyan]")

        for cand in candidates:
            if followed_done >= target_follows:
                break
            if cand["did"] in already_followed_set:
                continue

            is_alive, last_iso, top_uri, top_cid, top_already_liked = engine.verify_account_recent_activity(cand["did"])
            if not is_alive:
                skipped_inactive += 1
                cand["follow_status"] = "SKIPPED_INACTIVE"
                cand["last_post_iso"] = last_iso
                store.save_account(cand)
                console.print(f"  [dim]⏭️ Langkau @{cand['handle']} (akaun tidak aktif >{MAX_INACTIVE_DAYS} hari)[/dim]")
                time.sleep(0.5)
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

                # Jika kuota like masih belum cukup 25, like sekali pos terkini akaun baharu ini
                if (
                    do_like
                    and liked_done < target_likes
                    and top_uri
                    and top_cid
                    and not top_already_liked
                    and top_uri not in liked_uris
                ):
                    time.sleep(1.4)
                    engine.like_post(top_uri, top_cid)
                    liked_uris.add(top_uri)
                    liked_done += 1
                    store.save_liked_post(
                        post_uri=top_uri,
                        post_cid=top_cid,
                        author_handle=cand["handle"],
                        category=cand["category"],
                        snippet=cand["sample_post"],
                        liked_at_iso=datetime.now(tz=MYT).isoformat(),
                    )
                    console.print(f"     [magenta]❤️ [{liked_done}/{target_likes}] Like pos terkini @{cand['handle']}[/magenta]")

            except Exception as exc:
                console.print(f"  [red]❌ Gagal follow @{cand['handle']}: {exc}[/red]")
                if "429" in str(exc) or "RateLimit" in str(exc):
                    console.print("[bold red]⚠️ Had kadar Bluesky dicapai. Menghentikan sesi dengan selamat.[/bold red]")
                    break

            time.sleep(max(2.2, args.delay + random.uniform(-0.5, 1.8)))

    report = {
        "run_at_iso": now_myt.isoformat(),
        "run_env": run_env,
        "category": args.category,
        "keywords_used": [k[0] for k in keyword_plan],
        "candidates_found": len(candidates),
        "followed_new_count": followed_done,
        "liked_new_count": liked_done,
        "reposted_count": reposted_done,
        "skipped_inactive": skipped_inactive,
        "db_path": str(DISCOVERY_DB_PATH),
    }
    LAST_REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        f"\n[bold green]🎉 Selesai Sesi B22 ({run_env})![/bold green] "
        f"Follow Baharu: [bold]{followed_done}/{target_follows}[/bold] | "
        f"Like Organik: [bold]{liked_done}/{target_likes}[/bold] | "
        f"Repost: [bold]{reposted_done}[/bold] | "
        f"Akaun Mati Ditapis: [bold]{skipped_inactive}[/bold]"
    )


if __name__ == "__main__":
    main()
