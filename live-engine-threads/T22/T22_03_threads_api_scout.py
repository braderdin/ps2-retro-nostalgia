#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL API SCOUT THREADS GRAPH API PANTAS (T22_03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T22/T22_03_threads_api_scout.py
# ==============================================================================

from __future__ import annotations

import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parents[2]
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

from datetime import datetime, timedelta, timezone
import hashlib
import json
import random
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests
from rich.console import Console

THREADS_DIR = _THIS_FILE.parents[1]
ENGINE_01_DIR = _PROJECT_ROOT / "live-engine-01"
for _p in (_PROJECT_ROOT, THREADS_DIR, ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import T01_threads_token_auto_refresher as t01_refresher
import T02_threads_config_loader as t02_loader

MYT = timezone(timedelta(hours=8))
GRAPH_V1 = "https://graph.threads.net/v1.0"
THREADS_BASE_URL = "https://www.threads.com"
console = Console()

# Kata kunci teras yang terbukti memulangkan hasil pantas pada Meta Graph /keyword_search
API_CORE_SEED_QUERIES: List[Tuple[str, str]] = [
    ("PS2", "TIER_4_INTERNATIONAL"),
    ("PlayStation 2", "TIER_4_INTERNATIONAL"),
    ("retrogaming", "TIER_4_INTERNATIONAL"),
    ("retro gaming", "TIER_4_INTERNATIONAL"),
    ("PCSX2", "TIER_4_INTERNATIONAL"),
    ("PSP", "TIER_4_INTERNATIONAL"),
    ("PlayStation", "TIER_4_INTERNATIONAL"),
]


def _ts_myt() -> str:
    return datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def _fmt_elapsed(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.2f}s"
    mins = int(sec // 60)
    rem = sec - (mins * 60)
    return f"{mins}m {rem:.1f}s"


def log_scout(msg: str, elapsed_sec: Optional[float] = None) -> None:
    dur_tag = f" [bold green](siap dalam {_fmt_elapsed(elapsed_sec)})[/bold green]" if elapsed_sec is not None else ""
    console.print(f"[dim][{_ts_myt()}][/dim] [bold blue]T22-API-SCOUT[/bold blue] {msg}{dur_tag}")


def _compute_sha256(username: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{username.lower()}:{norm}".encode("utf-8", errors="ignore")).hexdigest()


def _extract_post_code_from_permalink(permalink: str, fallback_id: str) -> str:
    m = re.search(r"/post/([^/?#]+)", permalink or "")
    return m.group(1) if m else str(fallback_id)


class ThreadsGraphAPIScout:
    """Pengutip calon komuniti pantas melalui Threads Graph API v1.0 (T01 + T02)."""

    def __init__(self, timeout: int = 18) -> None:
        t0 = time.perf_counter()
        self.timeout = timeout
        self.creds = t02_loader.load_threads_credentials(sync_gh_secret=False)
        self.token = self.creds.access_token
        self.own_user_id = str(self.creds.user_id)
        self.own_username = str(self.creds.username or "ps2retro.my").strip().lstrip("@").lower()
        log_scout(
            f"Kredensial dimuatkan: @{self.own_username} ({self.creds.source})",
            elapsed_sec=time.perf_counter() - t0,
        )

    def _get_json(self, endpoint: str, params: Dict[str, Any]) -> Tuple[bool, Any]:
        q = {"access_token": self.token, **params}
        try:
            resp = requests.get(f"{GRAPH_V1}/{endpoint.lstrip('/')}", params=q, timeout=self.timeout)
            data = resp.json() if resp.text else {}
            ok = (resp.status_code == 200) and not (isinstance(data, dict) and "error" in data)
            return ok, data
        except Exception as exc:
            return False, {"error": str(exc)}

    def search_keyword_candidates(
        self,
        *,
        keyword: str,
        default_tier: str,
        tier_classifier: Callable[[str, str, str], Optional[str]],
        search_type: str = "RECENT",
        limit: int = 30,
        max_pages: int = 2,
    ) -> List[Dict[str, Any]]:
        """Mencari hantaran awam melalui GET /v1.0/keyword_search dengan sokongan pagination `after`."""
        t0 = time.perf_counter()
        candidates: List[Dict[str, Any]] = []
        seen_local: Set[str] = set()
        after_cursor: Optional[str] = None
        total_raw = 0
        skipped_self = 0

        for _page_idx in range(max(1, max_pages)):
            params: Dict[str, Any] = {
                "q": keyword,
                "search_type": search_type.upper(),
                "fields": "id,text,media_type,media_url,permalink,timestamp,username,has_replies,is_quote_post",
                "limit": max(10, min(50, int(limit))),
            }
            if after_cursor:
                params["after"] = after_cursor

            ok, payload = self._get_json("keyword_search", params)
            if not ok or not isinstance(payload, dict):
                break

            rows = [x for x in (payload.get("data") or []) if isinstance(x, dict)]
            total_raw += len(rows)
            if not rows:
                break

            for item in rows:
                uname = str(item.get("username") or "").strip().lstrip("@").lower()
                if not uname or uname == self.own_username:
                    skipped_self += 1
                    continue

                raw_txt = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
                if len(raw_txt) < 10:
                    continue

                tier = tier_classifier(raw_txt, uname, default_tier)
                if tier is None:
                    continue

                media_id = str(item.get("id") or "")
                permalink = str(item.get("permalink") or "").strip()
                if not permalink:
                    continue
                post_code = _extract_post_code_from_permalink(permalink, media_id)
                pk = f"{uname}:{post_code}"
                if pk in seen_local:
                    continue
                seen_local.add(pk)

                media_type = str(item.get("media_type") or "").upper()
                media_url = str(item.get("media_url") or "").strip()
                image_url = media_url if (media_type in ("IMAGE", "CAROUSEL_ALBUM") and media_url.startswith("http")) else ""

                candidates.append(
                    {
                        "post_key": pk,
                        "media_id": media_id,
                        "username": uname,
                        "profile_url": f"{THREADS_BASE_URL}/@{uname}",
                        "post_url": permalink,
                        "text": raw_txt[:700],
                        "image_url": image_url,
                        "media_type": media_type,
                        "tier": tier,
                        "matched_keyword": keyword,
                        "discovery_source": f"API_KEYWORD_{search_type.upper()}",
                        "sha256": _compute_sha256(uname, raw_txt),
                    }
                )

            cursors = ((payload.get("paging") or {}).get("cursors") or {})
            after_cursor = cursors.get("after")
            if not after_cursor:
                break

        log_scout(
            f"API '{keyword}' ({search_type}) -> {len(candidates)} calon luar (mentah={total_raw}, sendiri={skipped_self})",
            elapsed_sec=time.perf_counter() - t0,
        )
        return candidates

    def harvest_pool_for_quota(
        self,
        *,
        target_count: int,
        tier_classifier: Callable[[str, str, str], Optional[str]],
        extra_keywords: Optional[List[Dict[str, str]]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Mengutip interaksi daripada Replies/Mentions serta melakukan 1 ujian pantas
        pada /keyword_search; jika API hanya memulangkan pos sendiri (@ps2retro.my),
        terus pulangkan hasil supaya Camoufox Search mengambil alih tanpa lengah.
        """
        t0 = time.perf_counter()
        pool: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()

        def _merge(items: List[Dict[str, Any]]) -> None:
            for it in items:
                pk = str(it.get("post_key") or "")
                if pk and pk not in seen_keys:
                    seen_keys.add(pk)
                    pool.append(it)

        # 1. Peminat sebenar yang membalas pos kita atau menyebut @ps2retro.my
        _merge(self.harvest_engagers_from_replies_and_mentions(max_own_posts=4))

        # 2. Ujian pantas 1 kata kunci teras ('PS2'); jika tiada calon luar, jangan buang masa ulang 14x
        probe_hits = self.search_keyword_candidates(
            keyword="PS2",
            default_tier="TIER_4_INTERNATIONAL",
            tier_classifier=tier_classifier,
            search_type="RECENT",
            limit=25,
            max_pages=1,
        )
        _merge(probe_hits)

        if probe_hits:
            seeds = [s for s in API_CORE_SEED_QUERIES if s[0] != "PS2"]
            random.shuffle(seeds)
            for q_str, def_tier in seeds:
                if len(pool) >= target_count:
                    break
                _merge(
                    self.search_keyword_candidates(
                        keyword=q_str,
                        default_tier=def_tier,
                        tier_classifier=tier_classifier,
                        search_type="RECENT",
                        limit=30,
                        max_pages=1,
                    )
                )

        log_scout(
            f"[bold green]Kolam API Scout siap: {len(pool)} calon unik luar dikumpul[/bold green]",
            elapsed_sec=time.perf_counter() - t0,
        )
        return pool

    def harvest_engagers_from_replies_and_mentions(self, max_own_posts: int = 4) -> List[Dict[str, Any]]:
        t0 = time.perf_counter()
        engagers: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()

        ok_p, p_data = self._get_json(
            f"{self.own_user_id}/threads",
            {"fields": "id,permalink,has_replies", "limit": max(1, max_own_posts)},
        )
        if ok_p and isinstance(p_data, dict):
            for own_post in p_data.get("data") or []:
                if not isinstance(own_post, dict):
                    continue
                mid = str(own_post.get("id") or "")
                if not mid:
                    continue
                ok_r, r_data = self._get_json(
                    f"{mid}/replies",
                    {"fields": "id,text,username,permalink,timestamp,media_type,media_url", "limit": 20},
                )
                if ok_r and isinstance(r_data, dict):
                    for rep in r_data.get("data") or []:
                        if not isinstance(rep, dict):
                            continue
                        uname = str(rep.get("username") or "").strip().lstrip("@").lower()
                        if not uname or uname == self.own_username:
                            continue
                        permalink = str(rep.get("permalink") or "").strip()
                        txt = re.sub(r"\s+", " ", str(rep.get("text") or "")).strip()
                        if not permalink or not txt:
                            continue
                        pk = f"{uname}:{_extract_post_code_from_permalink(permalink, str(rep.get('id') or ''))}"
                        if pk in seen_keys:
                            continue
                        seen_keys.add(pk)
                        engagers.append(
                            {
                                "post_key": pk,
                                "media_id": str(rep.get("id") or ""),
                                "username": uname,
                                "profile_url": f"{THREADS_BASE_URL}/@{uname}",
                                "post_url": permalink,
                                "text": txt[:700],
                                "image_url": "",
                                "media_type": str(rep.get("media_type") or "TEXT_POST"),
                                "tier": "TIER_1_MELAYU",
                                "matched_keyword": "ENGAGER_REPLY",
                                "discovery_source": "API_OWN_POST_REPLY",
                                "sha256": _compute_sha256(uname, txt),
                            }
                        )

        ok_m, m_data = self._get_json(
            f"{self.own_user_id}/mentions",
            {"fields": "id,text,username,permalink,timestamp,media_type,media_url", "limit": 15},
        )
        if ok_m and isinstance(m_data, dict):
            for men in m_data.get("data") or []:
                if not isinstance(men, dict):
                    continue
                uname = str(men.get("username") or "").strip().lstrip("@").lower()
                if not uname or uname == self.own_username:
                    continue
                permalink = str(men.get("permalink") or "").strip()
                txt = re.sub(r"\s+", " ", str(men.get("text") or "")).strip()
                if not permalink or not txt:
                    continue
                pk = f"{uname}:{_extract_post_code_from_permalink(permalink, str(men.get('id') or ''))}"
                if pk in seen_keys:
                    continue
                seen_keys.add(pk)
                engagers.append(
                    {
                        "post_key": pk,
                        "media_id": str(men.get("id") or ""),
                        "username": uname,
                        "profile_url": f"{THREADS_BASE_URL}/@{uname}",
                        "post_url": permalink,
                        "text": txt[:700],
                        "image_url": "",
                        "media_type": str(men.get("media_type") or "TEXT_POST"),
                        "tier": "TIER_1_MELAYU",
                        "matched_keyword": "ENGAGER_MENTION",
                        "discovery_source": "API_MENTION",
                        "sha256": _compute_sha256(uname, txt),
                    }
                )

        log_scout(
            f"Imbasan peminat (Replies + Mentions) -> {len(engagers)} interaksi aktif",
            elapsed_sec=time.perf_counter() - t0,
        )
        return engagers
