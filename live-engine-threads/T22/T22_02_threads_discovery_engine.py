#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENEMUAN KOMUNITI THREADS & AI/VLM (T22_02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T22/T22_02_threads_discovery_engine.py
#
# FUNGSI UTAMA:
# 1. Mengimport modul pelayar Stealth `T22_01_threads_browser_session.py`.
# 2. Mengurus SQLite `data/threads/ps2_threads_community_discovery.db` + Redis (`F03`)
#    untuk merekodkan semua hantaran yang di-Like & akaun yang di-Follow secara
#    kekal bagi rujukan enjin seterusnya.
# 3. Menjana kata kunci 4-Tier (70% AI `/no_think` + sudut penemuan organik : 30%
#    Templat) serta menapis spam/toksik secara menyeluruh.
# 4. Menggunakan VLM `Qwen3.5-4B` dengan sumber resolusi tinggi:
#    - 384px: Semakan imej hantaran & pengesahan paparan biasa.
#    - 512px: Bacaan terperinci koordinat UI Like/Follow jika DOM berubah.
# ==============================================================================

from __future__ import annotations

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parents[2]
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import importlib
import importlib.util
import json
import random
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from rich.console import Console

console = Console()
MYT = timezone(timedelta(hours=8))

# [PENANDA FUNGSI: T22_02_01_KONFIGURASI_DAN_IMPORT_MODUL]
PROJECT_ROOT: Path = _PROJECT_ROOT
T22_DIR: Path = _THIS_FILE.parent
PROMPTS_DIR: Path = PROJECT_ROOT / "prompts"
DATA_THREADS_DIR: Path = PROJECT_ROOT / "data" / "threads"
DB_PATH: Path = DATA_THREADS_DIR / "ps2_threads_community_discovery.db"

REDIS_LIKED_SET_KEY: str = "t22:threads:liked_post_keys"
REDIS_FOLLOWED_SET_KEY: str = "t22:threads:followed_usernames"
REDIS_RECENT_KW_KEY: str = "t22:threads:recent_keywords"


def _load_t22_01_module() -> Any:
    mod_name = "T22_01_threads_browser_session"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    file_path = T22_DIR / "T22_01_threads_browser_session.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul pelayar {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_t22_01 = _load_t22_01_module()
ThreadsBrowserSession = getattr(_t22_01, "ThreadsBrowserSession")
load_threads_session_from_redis = getattr(_t22_01, "load_threads_session_from_redis")
compute_post_sha256 = getattr(_t22_01, "compute_post_sha256")
ps2art_redis = getattr(_t22_01, "ps2art_redis")
human_delay = getattr(_t22_01, "human_delay")
THREADS_BASE_URL: str = getattr(_t22_01, "THREADS_BASE_URL")
CORE_MINI_DIR: Path = getattr(_t22_01, "CORE_MINI_DIR")
ENGINE_F_DIR: Path = getattr(_t22_01, "ENGINE_F_DIR")

for _p in (PROJECT_ROOT, T22_DIR, CORE_MINI_DIR, ENGINE_F_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _ts_myt() -> str:
    return datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def _fmt_elapsed(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.2f}s"
    mins = int(sec // 60)
    rem = sec - (mins * 60)
    return f"{mins}m {rem:.1f}s"


def log_t22(msg: str, elapsed_sec: Optional[float] = None) -> None:
    dur_tag = f" [bold green](siap dalam {_fmt_elapsed(elapsed_sec)})[/bold green]" if elapsed_sec is not None else ""
    console.print(f"[dim][{_ts_myt()}][/dim] [bold magenta]T22-DISCOVERY[/bold magenta] {msg}{dur_tag}")


# [PENANDA FUNGSI: T22_02_02_PENGURUSAN_SQLITE_DAN_DEDUPLIKASI_REDIS]
class ThreadsDiscoveryDB:
    """Pengurus SQLite `ps2_threads_community_discovery.db` + penyegerakan Redis untuk enjin seterusnya."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS discovered_posts (
                    post_key TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    username TEXT NOT NULL,
                    profile_url TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    post_text TEXT NOT NULL,
                    image_url TEXT DEFAULT '',
                    tier TEXT NOT NULL,
                    matched_keyword TEXT NOT NULL,
                    ai_score INTEGER DEFAULT 0,
                    ai_reason TEXT DEFAULT '',
                    vlm_verified INTEGER DEFAULT 0,
                    liked INTEGER DEFAULT 0,
                    liked_at_utc TEXT DEFAULT '',
                    liked_at_myt TEXT DEFAULT '',
                    replied_by_next_engine INTEGER DEFAULT 0,
                    discovered_at_utc TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_posts_sha256 ON discovered_posts(sha256);
                CREATE INDEX IF NOT EXISTS idx_posts_username ON discovered_posts(username);
                CREATE INDEX IF NOT EXISTS idx_posts_liked ON discovered_posts(liked);

                CREATE TABLE IF NOT EXISTS discovered_users (
                    username TEXT PRIMARY KEY,
                    profile_url TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    sample_post_url TEXT DEFAULT '',
                    ai_score INTEGER DEFAULT 0,
                    followed INTEGER DEFAULT 0,
                    follow_status TEXT DEFAULT 'PENDING',
                    followed_at_utc TEXT DEFAULT '',
                    followed_at_myt TEXT DEFAULT '',
                    last_seen_utc TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_users_followed ON discovered_users(followed);

                CREATE TABLE IF NOT EXISTS discovery_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at_utc TEXT NOT NULL,
                    finished_at_utc TEXT DEFAULT '',
                    mode TEXT NOT NULL,
                    keywords_used TEXT DEFAULT '[]',
                    posts_found INTEGER DEFAULT 0,
                    posts_approved INTEGER DEFAULT 0,
                    likes_done INTEGER DEFAULT 0,
                    follows_done INTEGER DEFAULT 0,
                    stopped_early INTEGER DEFAULT 0,
                    notes TEXT DEFAULT ''
                );
                """
            )
            # Migrasi selamat jika jadual lama belum ada lajur baharu
            post_cols = {r["name"] for r in conn.execute("PRAGMA table_info(discovered_posts)")}
            if "vlm_verified" not in post_cols:
                conn.execute("ALTER TABLE discovered_posts ADD COLUMN vlm_verified INTEGER DEFAULT 0")
            if "liked_at_myt" not in post_cols:
                conn.execute("ALTER TABLE discovered_posts ADD COLUMN liked_at_myt TEXT DEFAULT ''")
            if "replied_by_next_engine" not in post_cols:
                conn.execute("ALTER TABLE discovered_posts ADD COLUMN replied_by_next_engine INTEGER DEFAULT 0")

            user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(discovered_users)")}
            if "followed_at_myt" not in user_cols:
                conn.execute("ALTER TABLE discovered_users ADD COLUMN followed_at_myt TEXT DEFAULT ''")

    def get_known_liked_keys(self) -> Set[str]:
        keys: Set[str] = set()
        with self._connect() as conn:
            for r in conn.execute("SELECT post_key FROM discovered_posts WHERE liked = 1"):
                keys.add(str(r["post_key"]))
        try:
            cached = ps2art_redis.get_json(REDIS_LIKED_SET_KEY)
            if isinstance(cached, list):
                keys.update(str(x) for x in cached if x)
        except Exception:
            pass
        return keys

    def get_known_followed_users(self) -> Set[str]:
        users: Set[str] = set()
        with self._connect() as conn:
            for r in conn.execute(
                "SELECT username FROM discovered_users WHERE followed = 1 OR follow_status = 'ALREADY_FOLLOWING'"
            ):
                users.add(str(r["username"]).lower())
        try:
            cached = ps2art_redis.get_json(REDIS_FOLLOWED_SET_KEY)
            if isinstance(cached, list):
                users.update(str(x).lower() for x in cached if x)
        except Exception:
            pass
        return users

    def upsert_discovered_post(
        self,
        post: Dict[str, Any],
        ai_score: int,
        ai_reason: str,
        vlm_verified: bool = False,
    ) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO discovered_posts (
                    post_key, sha256, username, profile_url, post_url, post_text,
                    image_url, tier, matched_keyword, ai_score, ai_reason, vlm_verified, discovered_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(post_key) DO UPDATE SET
                    ai_score = MAX(discovered_posts.ai_score, excluded.ai_score),
                    ai_reason = CASE WHEN excluded.ai_reason != '' THEN excluded.ai_reason ELSE discovered_posts.ai_reason END,
                    vlm_verified = MAX(discovered_posts.vlm_verified, excluded.vlm_verified)
                """,
                (
                    str(post["post_key"]),
                    str(post["sha256"]),
                    str(post["username"]).lower(),
                    str(post["profile_url"]),
                    str(post["post_url"]),
                    str(post["text"]),
                    str(post.get("image_url") or ""),
                    str(post["tier"]),
                    str(post["matched_keyword"]),
                    int(ai_score),
                    str(ai_reason),
                    1 if vlm_verified else 0,
                    now_utc,
                ),
            )
            conn.execute(
                """
                INSERT INTO discovered_users (
                    username, profile_url, tier, sample_post_url, ai_score, last_seen_utc
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    ai_score = MAX(discovered_users.ai_score, excluded.ai_score),
                    sample_post_url = excluded.sample_post_url,
                    last_seen_utc = excluded.last_seen_utc
                """,
                (
                    str(post["username"]).lower(),
                    str(post["profile_url"]),
                    str(post["tier"]),
                    str(post["post_url"]),
                    int(ai_score),
                    now_utc,
                ),
            )

    def mark_post_liked(self, post_key: str) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        now_myt = _ts_myt()
        with self._connect() as conn:
            conn.execute(
                "UPDATE discovered_posts SET liked = 1, liked_at_utc = ?, liked_at_myt = ? WHERE post_key = ?",
                (now_utc, now_myt, post_key),
            )
        try:
            cur = ps2art_redis.get_json(REDIS_LIKED_SET_KEY)
            arr = [str(x) for x in cur] if isinstance(cur, list) else []
            if post_key not in arr:
                arr.append(post_key)
                ps2art_redis.set_json(REDIS_LIKED_SET_KEY, arr[-5000:], ttl_seconds=None)
        except Exception:
            pass

    def mark_user_followed(self, username: str, status: str) -> None:
        uname = username.strip().lstrip("@").lower()
        now_utc = datetime.now(timezone.utc).isoformat()
        now_myt = _ts_myt()
        is_followed = 1 if status in ("FOLLOWED", "ALREADY_FOLLOWING") else 0
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE discovered_users
                SET followed = ?, follow_status = ?, followed_at_utc = ?, followed_at_myt = ?
                WHERE username = ?
                """,
                (is_followed, status, now_utc if is_followed else "", now_myt if is_followed else "", uname),
            )
        if is_followed:
            try:
                cur = ps2art_redis.get_json(REDIS_FOLLOWED_SET_KEY)
                arr = [str(x).lower() for x in cur] if isinstance(cur, list) else []
                if uname not in arr:
                    arr.append(uname)
                    ps2art_redis.set_json(REDIS_FOLLOWED_SET_KEY, arr[-5000:], ttl_seconds=None)
            except Exception:
                pass

    def log_run_summary(
        self,
        *,
        run_id: str,
        started_at_utc: str,
        mode: str,
        keywords_used: List[str],
        posts_found: int,
        posts_approved: int,
        likes_done: int,
        follows_done: int,
        stopped_early: bool,
        notes: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO discovery_runs (
                    run_id, started_at_utc, finished_at_utc, mode, keywords_used,
                    posts_found, posts_approved, likes_done, follows_done, stopped_early, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    started_at_utc,
                    datetime.now(timezone.utc).isoformat(),
                    mode,
                    json.dumps(keywords_used, ensure_ascii=False),
                    int(posts_found),
                    int(posts_approved),
                    int(likes_done),
                    int(follows_done),
                    1 if stopped_early else 0,
                    notes,
                ),
            )

    def get_stats(self) -> Dict[str, int]:
        with self._connect() as conn:
            total_posts = int(conn.execute("SELECT COUNT(*) FROM discovered_posts").fetchone()[0])
            total_liked = int(conn.execute("SELECT COUNT(*) FROM discovered_posts WHERE liked = 1").fetchone()[0])
            total_users = int(conn.execute("SELECT COUNT(*) FROM discovered_users").fetchone()[0])
            total_followed = int(conn.execute("SELECT COUNT(*) FROM discovered_users WHERE followed = 1").fetchone()[0])
            total_runs = int(conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0])
        return {
            "total_posts": total_posts,
            "total_liked": total_liked,
            "total_users": total_users,
            "total_followed": total_followed,
            "total_runs": total_runs,
        }


# [PENANDA FUNGSI: T22_02_03_PENJANA_KATA_KUNCI_70_AI_30_TEMPLAT]
BUILTIN_TIER_TEMPLATES: Dict[str, List[str]] = {
    "TIER_1_MELAYU": [
        "PS2 nostalgia",
        "game PS2 legend",
        "PlayStation 2 kenangan",
        "zaman sekolah PS2",
        "kedai game PS2",
        "main PS2 dulu",
        "kenangan zaman sekolah",
    ],
    "TIER_2_MALAYSIA": [
        "PS2 Malaysia",
        "retro gaming Malaysia",
        "retro malaysia",
        "PlayStation 2 Malaysia",
        "koleksi PS2 Malaysia",
        "console retro MY",
    ],
    "TIER_3_INDONESIA": [
        "rental PS2",
        "nostalgia PS2",
        "ps2 indonesia",
        "nostalgia 2000an",
        "game PS2 legendaris",
        "konsol retro",
    ],
    "TIER_4_INTERNATIONAL": [
        "PlayStation 2 nostalgia",
        "PS2 collection",
        "retro gaming",
        "crt gaming",
        "open ps2 loader",
        "pcsx2",
    ],
}

DISCOVERY_ANGLES_4TIER: List[Tuple[str, str]] = [
    ("TIER_1_MELAYU", "Kenangan zaman persekolahan awal tahun 2000-an, lepak kedai game dan main PS2 bersama kawan"),
    ("TIER_1_MELAYU", "Nostalgia permainan klasik PlayStation 2, bola Winning Eleven dan cerita santai pengguna Melayu"),
    ("TIER_2_MALAYSIA", "Local retro console collectors, PlayStation 2 memories and handheld gamers in Malaysia"),
    ("TIER_2_MALAYSIA", "Urban retro gaming hobbyists in Kuala Lumpur, Selangor, Penang and Johor sharing classic setups"),
    ("TIER_3_INDONESIA", "Obrolan santai pencinta konsol klasik era 2000-an, rental PS2 dan koleksi permainan lama di Nusantara"),
    ("TIER_4_INTERNATIONAL", "Classic PlayStation 2 hardware, homebrew loaders, memory cards and CRT display enthusiasts"),
    ("TIER_4_INTERNATIONAL", "Pocket retro handheld consoles, emulation tinkering and portable classic gaming fans"),
]


def _load_template_keywords_by_tier() -> Dict[str, List[str]]:
    merged: Dict[str, List[str]] = {k: list(v) for k, v in BUILTIN_TIER_TEMPLATES.items()}
    file_map = {
        "TIER_1_MELAYU": PROMPTS_DIR / "t22_tier1_melayu.txt",
        "TIER_2_MALAYSIA": PROMPTS_DIR / "t22_tier2_malaysia.txt",
        "TIER_3_INDONESIA": PROMPTS_DIR / "t22_tier3_indonesia.txt",
        "TIER_4_INTERNATIONAL": PROMPTS_DIR / "t22_tier4_international.txt",
    }
    for tier, fpath in file_map.items():
        if fpath.exists():
            try:
                lines = [
                    ln.strip()
                    for ln in fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
                if lines:
                    merged[tier] = list(dict.fromkeys([*lines, *merged[tier]]))
            except Exception:
                pass
    return merged


def _call_hf_mini_llm(prompt_text: str, system_prompt: str, max_tokens: int = 600) -> Optional[str]:
    """Menghantar permintaan teks pantas (`/no_think`) kepada enjin LLM HF Space."""
    try:
        from core_mini_engine.F03_hf_qwen35_vlm_auditor import get_mini_vlm_auditor
        aud = get_mini_vlm_auditor()
        if not aud.guard.hf_token:
            return None
        client = aud.guard.get_client()

        # Cuba endpoint teks dahulu, kemudian vlm_chat (tanpa gambar) sebagai sandaran pasti
        for api_ep in ("/llm_chat", "/chat", "/text_chat"):
            try:
                out = client.predict(
                    prompt=prompt_text,
                    system_prompt=system_prompt,
                    temperature=0.45,
                    max_tokens=max_tokens,
                    api_name=api_ep,
                )
                if isinstance(out, str) and out.strip():
                    return out.strip()
                if isinstance(out, (list, tuple)) and out and str(out[0]).strip():
                    return str(out[0]).strip()
            except Exception:
                continue
    except Exception:
        pass
    return None


def build_discovery_keyword_plan(
    *,
    total_keywords: int = 8,
    use_ai: bool = True,
) -> List[Dict[str, str]]:
    """
    Membina pelan kata kunci carian 4-Tier (70% AI `/no_think` : 30% Templat).
    """
    t0 = time.perf_counter()
    templates_by_tier = _load_template_keywords_by_tier()
    tiers_order = ["TIER_1_MELAYU", "TIER_2_MALAYSIA", "TIER_3_INDONESIA", "TIER_4_INTERNATIONAL"]

    recent_used: Set[str] = set()
    try:
        rec = ps2art_redis.get_json(REDIS_RECENT_KW_KEY)
        if isinstance(rec, list):
            recent_used = {str(x).lower().strip() for x in rec if x}
    except Exception:
        pass

    ai_quota = max(1, round(total_keywords * 0.70)) if use_ai else 0
    tpl_quota = max(0, total_keywords - ai_quota)

    plan: List[Dict[str, str]] = []
    seen_kw: Set[str] = set()

    if ai_quota > 0:
        chosen_angles = random.sample(DISCOVERY_ANGLES_4TIER, k=min(3, len(DISCOVERY_ANGLES_4TIER)))
        angles_desc = "\n".join(f"- {t}: {desc}" for t, desc in chosen_angles)
        sys_p = (
            "/no_think\n"
            "Anda ialah penyelidik carian sosial media Malaysia yang kreatif.\n"
            "Tugas anda ialah memikirkan frasa carian baharu (TEPAT 2 hingga 3 patah perkataan berjarak) "
            "yang sering ditulis oleh pengguna sebenar di Threads mengikut tema PS2 & retro gaming.\n"
            "PERATURAN WAJIB:\n"
            "1. Setiap frasa MESTI mengandungi 2 hingga 3 patah perkataan dipisahkan dengan ruang (space).\n"
            "2. Tanpa simbol #, tanpa garis bawah (_), dan tanpa tanda baca.\n"
            "3. Jawab HANYA JSON sah: {\"keywords\": [{\"tier\": \"TIER_1_MELAYU\", \"keyword\": \"frasa dua tiga\"}]}"
        )
        usr_p = (
            f"Jana {ai_quota + 2} frasa carian baharu berdasarkan sudut berikut:\n{angles_desc}\n"
            f"Elakkan ulangan frasa ini: {sorted(list(recent_used))[:15]}"
        )
        ai_raw = _call_hf_mini_llm(usr_p, system_prompt=sys_p, max_tokens=500)
        if ai_raw:
            m = re.search(r"\{[\s\S]*\}", ai_raw)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    for item in parsed.get("keywords") or []:
                        if len(plan) >= ai_quota:
                            break
                        if not isinstance(item, dict):
                            continue
                        kw = re.sub(r"[#_\"'`.,!?]+", " ", str(item.get("keyword") or ""))
                        kw = re.sub(r"\s+", " ", kw).strip()
                        tier = str(item.get("tier") or "TIER_4_INTERNATIONAL").strip().upper()
                        if tier not in templates_by_tier:
                            tier = "TIER_4_INTERNATIONAL"
                        words_cnt = len(kw.split())
                        if 2 <= words_cnt <= 4 and kw.lower() not in seen_kw:
                            seen_kw.add(kw.lower())
                            plan.append({"keyword": kw, "tier": tier, "source": "AI_70"})
                except Exception:
                    pass

    tier_idx = 0
    attempts = 0
    while len(plan) < total_keywords and attempts < 80:
        attempts += 1
        tier = tiers_order[tier_idx % len(tiers_order)]
        tier_idx += 1
        pool = [k for k in templates_by_tier[tier] if k.lower() not in seen_kw]
        if not pool:
            continue
        fresh_pool = [k for k in pool if k.lower() not in recent_used] or pool
        chosen = random.choice(fresh_pool)
        seen_kw.add(chosen.lower())
        plan.append({"keyword": chosen, "tier": tier, "source": "TEMPLATE_30"})

    random.shuffle(plan)
    ai_cnt = sum(1 for x in plan if x["source"] == "AI_70")
    tpl_cnt = sum(1 for x in plan if x["source"] == "TEMPLATE_30")
    log_t22(
        f"Pelan kata kunci siap: {len(plan)} jumlah ({ai_cnt} AI + {tpl_cnt} Templat)",
        elapsed_sec=time.perf_counter() - t0,
    )
    return plan[:total_keywords]


# [PENANDA FUNGSI: T22_02_04_PENAPIS_TIER_DAN_AUDITOR_AI_LLM_VLM]
PS2_AND_RETRO_POSITIVE_TERMS: Tuple[str, ...] = (
    "ps2", "playstation 2", "playstation2", "pcsx2", "opl", "open ps2 loader", "fmcb",
    "memory card", "dualshock 2", "winning eleven", "pes 6", "gta san andreas",
    "need for speed", "nfs most wanted", "god of war", "harvest moon", "bully",
    "downhill domination", "smackdown", "resident evil 4", "final fantasy x",
    "kingdom hearts", "burnout", "rental ps", "kedai game", "retro gaming",
    "retrogaming", "retro console", "handheld gaming", "anbernic", "miyoo mini",
    "retroid", "psp", "ps1", "crt", "nostalgia", "zaman sekolah", "kenangan",
)

REJECT_SPAM_AND_TOXIC_TERMS: Tuple[str, ...] = (
    "slot", "gacor", "rtp", "toto", "parlay", "judi", "casino", "kasino", "togel",
    "maxwin", "zeus", "olympus", "bo terpercaya", "crypto pump", "forex signal",
    "porn", "nsfw", "nude", "xxx", "onlyfans", "escort", "viagra", "loan shark",
    "ah long", "pinjaman wang", "pilkada", "capres", "cawapres", "pemilu",
    "bawaslu", "kpu ri", "dpr ri", "prabowo", "jokowi", "anies", "ganjar",
    "open bo", "vcs", "lucah", "18sx", "pornografi",
)

MALAY_CORE_SIGNALS: Tuple[str, ...] = (
    "aku", "kau", "saya", "awak", "korang", "geng", "abang", "akak", "adik",
    "dulu", "zaman", "main", "layan", "sembang", "lepak", "kedai", "kenangan",
    "zaman sekolah", "memang", "teringat", "seronok", "padu", "syok", "tak", "boleh",
)

MALAYSIA_MARKERS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "penang", "pulau pinang",
    "sarawak", "sabah", "perak", "kedah", "kelantan", "terengganu", "pahang",
    "melaka", "putrajaya", "cyberjaya", "shah alam", "petaling jaya", "rawang",
    "ringgit", "myr", "mamak", "teh tarik", "nasi lemak", "melayu",
)

INDONESIA_MARKERS: Tuple[str, ...] = (
    "indonesia", "jakarta", "bandung", "surabaya", "yogyakarta", "jogja",
    "medan", "makassar", "semarang", "bali", "rupiah", "wib", "rental ps",
    "jadul", "gue", "gw", "nggak", "banget", "bgt", "gimana", "doang", "temen",
)


def classify_post_tier_and_prefilter(text: str, username: str, default_tier: str) -> Optional[str]:
    """Menapis spam/toksik & mengkelaskan hantaran ke dalam 4 Tier komuniti."""
    low = f" {username} {text} ".lower()
    if any(bad in low for bad in REJECT_SPAM_AND_TOXIC_TERMS):
        return None
    if not any(pos in low for pos in PS2_AND_RETRO_POSITIVE_TERMS):
        return None

    if any(m in low for m in MALAYSIA_MARKERS):
        return "TIER_2_MALAYSIA"
    if any(m in low for m in INDONESIA_MARKERS):
        return "TIER_3_INDONESIA"
    if any(m in low for m in MALAY_CORE_SIGNALS):
        return "TIER_1_MELAYU"
    return default_tier


def evaluate_post_relevance_with_ai(
    post: Dict[str, Any],
    *,
    use_ai: bool = True,
    use_vlm: bool = True,
) -> Tuple[bool, int, str, bool]:
    """
    Menilai kaitan hantaran dengan PS2 / retro gaming / nostalgia.
    Jika ada imej pos, VLM (384px untuk paparan biasa) akan mengaudit imej tersebut
    daripada sumber URL resolusi besar asal.
    Memulangkan: (is_approved, score_0_to_100, reason, vlm_verified)
    """
    txt = str(post.get("text") or "")
    low = txt.lower()
    hits = sum(1 for kw in PS2_AND_RETRO_POSITIVE_TERMS if kw in low)
    base_score = min(94, 58 + (hits * 11))
    vlm_verified = False
    reason = f"Padanan PS2/Retro ({hits})"

    # 1. Jika hantaran mempunyai imej & VLM aktif, biar VLM (384px) sahkan imej dari sumber asal
    img_url = str(post.get("image_url") or "")
    if use_vlm and img_url.startswith("http"):
        try:
            from core_mini_engine.F03_hf_qwen35_vlm_auditor import get_mini_vlm_auditor
            aud = get_mini_vlm_auditor()
            if aud.guard.hf_token:
                vres = aud.analyze_single_image(
                    image_source=img_url,
                    image_max_dim=384,
                    custom_prompt=(
                        "Check if this Threads post image relates to PlayStation 2, classic video games, "
                        "retro consoles, CRT TV gaming, or 2000s childhood gaming nostalgia (not gambling/spam). "
                        "Reply JSON: {\"approve\": true/false, \"score\": 0-100, \"reason\": \"short note\"}."
                    ),
                    custom_system_prompt="/no_think\nRespond ONLY with valid JSON.",
                    temperature=0.10,
                    max_tokens=180,
                )
                if vres.get("ok"):
                    vm = re.search(r"\{[\s\S]*\}", str(vres.get("text") or ""))
                    if vm:
                        vp = json.loads(vm.group(0))
                        v_app = bool(vp.get("approve", True))
                        v_sc = max(0, min(100, int(vp.get("score", base_score))))
                        vlm_verified = True
                        reason = f"VLM-384px: {str(vp.get('reason') or 'visual verified')[:90]}"
                        if not v_app or v_sc < 55:
                            return False, v_sc, reason, True
                        base_score = max(base_score, v_sc)
        except Exception:
            pass

    # 2. Penilaian LLM teks jika tersedia
    if use_ai:
        sys_p = (
            "/no_think\n"
            "You are a community relevance auditor for a PlayStation 2 (PS2) & retro gaming nostalgia page. "
            "Respond ONLY with valid JSON: {\"approve\": true, \"score\": 85, \"reason\": \"short reason\"}."
        )
        usr_p = f"@{post.get('username')} [{post.get('tier')}]: {txt[:450]}"
        ai_out = _call_hf_mini_llm(usr_p, system_prompt=sys_p, max_tokens=180)
        if ai_out:
            m = re.search(r"\{[\s\S]*\}", ai_out)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    approve = bool(parsed.get("approve", True))
                    score = max(0, min(100, int(parsed.get("score", base_score))))
                    llm_reason = str(parsed.get("reason") or reason)[:120]
                    return (approve and score >= 55), score, llm_reason, vlm_verified
                except Exception:
                    pass

    approved = hits >= 1 and len(txt) >= 12
    return approved, base_score if approved else 25, reason, vlm_verified


# [PENANDA FUNGSI: T22_02_05_ORKESTRATOR_PENEMUAN_LIKE_DAN_FOLLOW]
def run_threads_community_discovery(
    *,
    max_follow: int = 20,
    max_like: int = 20,
    keywords_limit: int = 8,
    use_ai: bool = True,
    use_vlm: bool = True,
    headless: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Menjalankan kitaran penuh penemuan komuniti Threads, VLM/LLM audit, Like, Follow & rekod .db."""
    t_run_start = time.perf_counter()
    started_at_utc = datetime.now(timezone.utc).isoformat()
    run_id = f"t22_{datetime.now(tz=MYT).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    db = ThreadsDiscoveryDB(DB_PATH)
    keyword_plan = build_discovery_keyword_plan(total_keywords=max(1, keywords_limit), use_ai=use_ai)
    keywords_only = [k["keyword"] for k in keyword_plan]

    if dry_run:
        st = load_threads_session_from_redis()
        stats = db.get_stats()
        out_dry = {
            "ok": True,
            "mode": "DRY_RUN",
            "run_id": run_id,
            "db_path": str(DB_PATH),
            "db_stats": stats,
            "session_ready": bool(st),
            "cookies_count": len(st.get("cookies") or []) if isinstance(st, dict) else 0,
            "quotas": {"max_follow": max_follow, "max_like": max_like, "keywords_limit": keywords_limit},
            "vlm_compression_policy": {"standard_view_px": 384, "detailed_ui_read_px": 512},
            "use_ai": use_ai,
            "use_vlm": use_vlm,
            "keyword_plan": keyword_plan,
        }
        log_t22("[bold green]✅ Semakan DRY-RUN T22_02 selesai.[/bold green]", elapsed_sec=time.perf_counter() - t_run_start)
        return out_dry

    state_dict = load_threads_session_from_redis()
    if not state_dict:
        return {
            "ok": False,
            "error": "Tiada sesi Threads di Redis. Jalankan T22_01 --import-cookies atau --capture-session dahulu.",
        }

    known_liked = db.get_known_liked_keys()
    known_followed = db.get_known_followed_users()

    posts_found_total = 0
    posts_approved_total = 0
    likes_done = 0
    follows_done = 0
    keywords_checked = 0
    stopped_early = False
    candidate_posts: List[Dict[str, Any]] = []
    seen_post_keys: Set[str] = set()

    with ThreadsBrowserSession(state_dict=state_dict, headless=headless) as browser_sess:
        if not browser_sess.verify_active_session():
            db.log_run_summary(
                run_id=run_id,
                started_at_utc=started_at_utc,
                mode="LIVE_ABORTED_SESSION",
                keywords_used=keywords_only,
                posts_found=0,
                posts_approved=0,
                likes_done=0,
                follows_done=0,
                stopped_early=True,
                notes="Sesi Threads tamat tempoh semasa pengesahan awal.",
            )
            return {"ok": False, "error": "Sesi Threads tamat tempoh. Sila kemas kini kuki di T22_01."}

        # Fasa 1: Carian kata kunci 4-Tier
        for idx, item in enumerate(keyword_plan):
            if browser_sess.stopped_early_by_block:
                stopped_early = True
                log_t22("[bold yellow]🛑 Berhenti awal: 3 carian berturut-turut memulangkan 0 hasil.[/bold yellow]")
                break

            kw = item["keyword"]
            tier = item["tier"]
            keywords_checked += 1
            raw_posts = browser_sess.search_posts_for_keyword(
                keyword=kw,
                default_tier=tier,
                tier_classifier=classify_post_tier_and_prefilter,
                is_first_keyword=(idx == 0),
            )
            posts_found_total += len(raw_posts)

            for p in raw_posts:
                pk = str(p["post_key"])
                if pk in seen_post_keys:
                    continue
                seen_post_keys.add(pk)

                approved, score, reason, vlm_ok = evaluate_post_relevance_with_ai(
                    p,
                    use_ai=use_ai,
                    use_vlm=use_vlm,
                )
                db.upsert_discovered_post(p, ai_score=score, ai_reason=reason, vlm_verified=vlm_ok)
                if approved:
                    posts_approved_total += 1
                    p["ai_score"] = score
                    p["ai_reason"] = reason
                    p["vlm_verified"] = vlm_ok
                    candidate_posts.append(p)

            if len(candidate_posts) >= max(max_like, max_follow) + 4:
                break

        candidate_posts.sort(key=lambda x: int(x.get("ai_score", 0)), reverse=True)
        log_t22(
            f"[cyan]📋 Calon lulus audit: {len(candidate_posts)} hantaran — memulakan fasa Like ({max_like}) & Follow ({max_follow})...[/cyan]"
        )

        # Fasa 2: Tindakan Like fizikal (+ VLM 512px/384px) & rekod ke .db
        for p in candidate_posts:
            if likes_done >= max_like or browser_sess.stopped_early_by_block:
                break
            pk = str(p["post_key"])
            if pk in known_liked:
                continue
            if browser_sess.like_post(str(p["post_url"]), use_vlm=use_vlm):
                db.mark_post_liked(pk)
                known_liked.add(pk)
                likes_done += 1
                log_t22(
                    f"[bold green]❤️ LIKE ({likes_done}/{max_like})[/bold green] @{p['username']} [{p['tier']}] "
                    f"(skor={p.get('ai_score')} | rekod .db OK)"
                )
                human_delay(2.5, 5.0)

        # Fasa 3: Tindakan Follow fizikal (+ VLM 512px/384px) & rekod ke .db
        for p in candidate_posts:
            if follows_done >= max_follow or browser_sess.stopped_early_by_block:
                break
            uname = str(p["username"]).lower()
            if uname in known_followed:
                continue
            f_status = browser_sess.follow_user(uname, use_vlm=use_vlm)
            db.mark_user_followed(uname, f_status)
            if f_status in ("FOLLOWED", "ALREADY_FOLLOWING"):
                known_followed.add(uname)
            if f_status == "FOLLOWED":
                follows_done += 1
                log_t22(
                    f"[bold cyan]➕ FOLLOW ({follows_done}/{max_follow})[/bold cyan] @{uname} [{p['tier']}] "
                    f"(skor={p.get('ai_score')} | rekod .db OK)"
                )
                human_delay(3.0, 6.2)

        browser_sess.refresh_session_if_healthy(keywords_checked=keywords_checked)

    try:
        prev_kw = ps2art_redis.get_json(REDIS_RECENT_KW_KEY)
        merged_kw = ([str(x) for x in prev_kw] if isinstance(prev_kw, list) else []) + keywords_only[:keywords_checked]
        ps2art_redis.set_json(REDIS_RECENT_KW_KEY, list(dict.fromkeys(merged_kw))[-60:], ttl_seconds=None)
    except Exception:
        pass

    db.log_run_summary(
        run_id=run_id,
        started_at_utc=started_at_utc,
        mode="LIVE_AI_VLM" if (use_ai or use_vlm) else "LIVE_HEURISTIC",
        keywords_used=keywords_only[:keywords_checked],
        posts_found=posts_found_total,
        posts_approved=posts_approved_total,
        likes_done=likes_done,
        follows_done=follows_done,
        stopped_early=stopped_early,
        notes=f"keywords_checked={keywords_checked}",
    )

    elapsed_total = time.perf_counter() - t_run_start
    log_t22(
        f"[bold green]🏁 LARIAN T22_02 SELESAI:[/bold green] "
        f"Pos={posts_found_total} | Lulus={posts_approved_total} | Like={likes_done}/{max_like} | Follow={follows_done}/{max_follow}",
        elapsed_sec=elapsed_total,
    )
    return {
        "ok": True,
        "mode": "LIVE_AI_VLM" if (use_ai or use_vlm) else "LIVE_HEURISTIC",
        "run_id": run_id,
        "db_path": str(DB_PATH),
        "keywords_checked": keywords_checked,
        "posts_found": posts_found_total,
        "posts_approved": posts_approved_total,
        "likes_done": likes_done,
        "follows_done": follows_done,
        "stopped_early": stopped_early,
        "db_stats": db.get_stats(),
        "elapsed_sec": round(elapsed_total, 2),
    }


# [PENANDA FUNGSI: T22_02_06_CLI_UTAMA_T22_02]
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="T22_02: Enjin Penemuan Komuniti Threads & VLM/LLM Auditor")
    parser.add_argument("--dry-run", action="store_true", help="Semak SQLite, sesi Redis & pelan kata kunci tanpa buka pelayar.")
    parser.add_argument("--no-ai", action="store_true", help="Guna kata kunci templat & penapis heuristik sahaja.")
    parser.add_argument("--skip-vlm", action="store_true", help="Langkau semakan imej & bantuan UI VLM.")
    parser.add_argument("--headful", action="store_true", help="Papar tetingkap Camoufox Stealth semasa larian langsung.")
    parser.add_argument("--max-follow", type=int, default=20, help="Had maksimum akaun untuk di-Follow per larian (lalai: 20).")
    parser.add_argument("--max-like", type=int, default=20, help="Had maksimum hantaran untuk di-Like per larian (lalai: 20).")
    parser.add_argument("--keywords-limit", type=int, default=8, help="Bilangan kata kunci carian per larian (lalai: 8).")
    args = parser.parse_args()

    result = run_threads_community_discovery(
        max_follow=max(0, int(args.max_follow)),
        max_like=max(0, int(args.max_like)),
        keywords_limit=max(1, int(args.keywords_limit)),
        use_ai=not bool(args.no_ai),
        use_vlm=not bool(args.skip_vlm),
        headless=not bool(args.headful),
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
