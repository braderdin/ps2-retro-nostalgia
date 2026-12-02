#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENCARI & AUTO-FOLLOW KOMUNITI RETRO & HANDHELD (EXP19)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp19_bsky_retro_finder_follower.py
#
# FUNGSI UTAMA:
# 1. Mengimbas profil (`searchActors`) & hantaran terkini (`searchPosts` global +
#    `lang=ms`) meliputi PS2, PS1, PSP, konsol retro, retro handheld (Anbernic,
#    RG35XX, Miyoo Mini, Retroid Pocket, Trimui) & perbualan game Bahasa Melayu.
# 2. Menganalisis bio + sampel teks pos terkini untuk mengesan penutur Bahasa
#    Melayu / warga Malaysia yang aktif bercerita atau berkongsi tentang game.
# 3. Menyokong imbasan selamat, penapis `--malay-only`, dan `--follow` berjeda
#    untuk menambah ahli ke dalam Starter Pack Bluesky.
# ==============================================================================

import argparse
import json
import os
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMP_DIR = PROJECT_ROOT / "temp"
OUTPUT_JSON = TEMP_DIR / "exp19_bsky_retro_accounts.json"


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

BSKY_PDS_DEFAULT = os.getenv("PS2N_BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
BSKY_HANDLE = os.getenv("PS2N_BLUESKY_HANDLE", "").strip()
BSKY_APP_PASSWORD = os.getenv("PS2N_BLUESKY_APP_PASSWORD", "").strip()

# 1. Kata kunci global: PS2, Konsol Retro & Retro Handheld (Anbernic, RG35XX, dll.)
GLOBAL_QUERIES: List[str] = [
    "PS2",
    "PlayStation 2",
    "PS1",
    "PSP",
    "PS Vita",
    "PCSX2",
    "PPSSPP",
    "Retro Gaming",
    "Konsol Retro",
    "Game Retro",
    "Game Klasik",
    "Retro Console",
    "Handheld Gaming",
    "Handheld Console",
    "Retro Handheld",
    "Anbernic",
    "RG35XX",
    "RG35XX Plus",
    "RG35XX H",
    "RG35XX SP",
    "RG40XX",
    "Miyoo Mini",
    "Retroid Pocket",
    "Trimui",
    "PS2 Malaysia",
    "Gaming Malaysia",
    "PlayStation Malaysia",
    "Gamer Malaysia",
]

# 2. Kata kunci khusus imbasan pos berbahasa Melayu (`lang=ms`)
MALAY_POST_QUERIES: List[str] = [
    "main game",
    "layan game",
    "cerita pasal game",
    "game retro",
    "konsol retro",
    "zaman ps2",
    "ps2",
    "psp",
    "handheld",
    "anbernic",
    "rg35xx",
    "game zaman dulu",
    "kedai game",
    "emulator",
]

RETRO_CONSOLE_TERMS: Tuple[str, ...] = (
    "ps2", "playstation 2", "playstation2", "pcsx2", "opl", "fmcb",
    "dualshock", "ps1", "psx", "psp", "ps vita", "psvita", "ppsspp",
    "ps3", "memory card", "game boy", "gba", "snes", "sega", "dreamcast",
    "n64", "nds", "retro gaming", "retrogaming", "retro game", "game retro",
    "konsol retro", "retro console", "game klasik", "crt", "emulator", "emulation",
)

HANDHELD_TERMS: Tuple[str, ...] = (
    "anbernic", "rg35xx", "rg40xx", "rg353", "rg556", "rg351",
    "miyoo", "miyoo mini", "retroid", "retroid pocket", "trimui",
    "powkiddy", "ayn odin", "handheld gaming", "handheld console",
    "retro handheld", "batocera", "muos", "onion os", "arkos", "steam deck",
)

MALAY_AND_MY_TERMS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "penang", "pulau pinang",
    "sarawak", "sabah", "perak", "kedah", "kelantan", "terengganu", "pahang",
    "melaka", "negeri sembilan", "putrajaya", "cyberjaya", "shah alam",
    "korang", "geng", "layan", "main game", "cerita pasal", "zaman dulu",
    "zaman sekolah", "kedai game", "padu", "syok", "best gila", "pernah main",
    "memang", "tak boleh", "macam mana", "kat mana", "sangat", "sebab",
)


class BlueskyCommunityFinder:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada dalam .env.local")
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

    def discover_candidates(
        self,
        global_queries: List[str],
        malay_queries: List[str],
        per_query: int = 25,
    ) -> Tuple[Dict[str, str], Dict[str, List[str]], Set[str]]:
        """
        Mengumpul DID calon daripada:
        - `searchActors` (profil pengguna)
        - `searchPosts` (pos global & pos berbahasa Melayu `lang=ms`)
        Turut menyimpan sampel teks hantaran pengguna untuk penilaian bahasa & minat.
        """
        did_sources: Dict[str, str] = {}
        did_snippets: Dict[str, List[str]] = {}
        malay_tagged_dids: Set[str] = set()

        def _record_hit(adid: str, source_label: str, text_snippet: str = "", is_ms: bool = False) -> None:
            if not adid or adid == self.did:
                return
            if adid not in did_sources:
                did_sources[adid] = source_label
            elif is_ms and "[BM]" not in did_sources[adid]:
                did_sources[adid] = f"[BM] {did_sources[adid]}"
            if is_ms:
                malay_tagged_dids.add(adid)
            if text_snippet:
                bucket = did_snippets.setdefault(adid, [])
                if len(bucket) < 4 and text_snippet not in bucket:
                    bucket.append(text_snippet)

        # 1. Carian global (Profil + Pos)
        for q in global_queries:
            try:
                r_act = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.actor.searchActors",
                    headers=self._headers(),
                    params={"q": q, "limit": per_query},
                    timeout=20,
                )
                if r_act.status_code == 200:
                    for actor in r_act.json().get("actors") or []:
                        _record_hit(str(actor.get("did") or ""), f"Profil ({q})")
            except Exception:
                pass

            try:
                r_post = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                    headers=self._headers(),
                    params={"q": q, "limit": per_query, "sort": "latest"},
                    timeout=20,
                )
                if r_post.status_code == 200:
                    for post in r_post.json().get("posts") or []:
                        author = post.get("author") or {}
                        rec = post.get("record") or {}
                        langs = rec.get("langs") or []
                        txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                        _record_hit(
                            str(author.get("did") or ""),
                            f"Post ({q})",
                            text_snippet=txt[:220],
                            is_ms=("ms" in [str(l).lower() for l in langs]),
                        )
            except Exception:
                pass

            time.sleep(0.25)

        # 2. Carian khusus hantaran Bahasa Melayu (`lang=ms`)
        for mq in malay_queries:
            try:
                r_ms = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.searchPosts",
                    headers=self._headers(),
                    params={"q": mq, "lang": "ms", "limit": per_query, "sort": "latest"},
                    timeout=20,
                )
                if r_ms.status_code == 200:
                    for post in r_ms.json().get("posts") or []:
                        author = post.get("author") or {}
                        rec = post.get("record") or {}
                        txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                        _record_hit(
                            str(author.get("did") or ""),
                            f"[BM] Post ({mq})",
                            text_snippet=txt[:220],
                            is_ms=True,
                        )
            except Exception:
                pass

            time.sleep(0.25)

        return did_sources, did_snippets, malay_tagged_dids

    def fetch_and_score_profiles(
        self,
        did_sources: Dict[str, str],
        did_snippets: Dict[str, List[str]],
        malay_tagged_dids: Set[str],
        include_already_following: bool = False,
        malay_only: bool = False,
    ) -> List[Dict[str, Any]]:
        all_dids = list(did_sources.keys())
        scored: List[Dict[str, Any]] = []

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
                is_following = bool(viewer.get("following"))
                if is_following and not include_already_following:
                    continue

                posts_cnt = int(prof.get("postsCount") or 0)
                followers_cnt = int(prof.get("followersCount") or 0)
                follows_cnt = int(prof.get("followsCount") or 0)
                if posts_cnt < 2:
                    continue

                disp_name = str(prof.get("displayName") or handle).strip()
                bio = re.sub(r"\s+", " ", str(prof.get("description") or "")).strip()
                snippets_joined = " | ".join(did_snippets.get(did, []))
                blob_text = f"{handle} {disp_name} {bio} {snippets_joined} {did_sources.get(did, '')}".lower()

                retro_hits = sum(1 for kw in RETRO_CONSOLE_TERMS if kw in blob_text)
                handheld_hits = sum(1 for kw in HANDHELD_TERMS if kw in blob_text)
                malay_hits = sum(1 for kw in MALAY_AND_MY_TERMS if kw in blob_text)
                is_malay_user = (did in malay_tagged_dids) or (malay_hits >= 1)

                if malay_only and not is_malay_user:
                    continue

                # Kira skor keserasian
                score = 10
                score += min(4, retro_hits) * 24
                score += min(4, handheld_hits) * 26
                if is_malay_user:
                    score += 36 + (min(3, malay_hits) * 10)

                if 5 <= followers_cnt <= 25000:
                    score += 14
                if follows_cnt >= 10:
                    score += 10
                if posts_cnt >= 8:
                    score += 10

                tags: List[str] = []
                if is_malay_user:
                    tags.append("🇲🇾 BM")
                if handheld_hits > 0:
                    tags.append("🕹️ Handheld")
                if retro_hits > 0:
                    tags.append("🎮 Retro/PS2")
                if not tags:
                    tags.append("🎯 Gaming")

                scored.append(
                    {
                        "did": did,
                        "handle": handle,
                        "display_name": disp_name[:28],
                        "followers": followers_cnt,
                        "following": follows_cnt,
                        "posts": posts_cnt,
                        "score": score,
                        "is_malay": is_malay_user,
                        "focus_tag": " + ".join(tags),
                        "already_following": is_following,
                        "source": did_sources.get(did, "-"),
                        "sample_post": snippets_joined[:120],
                    }
                )

        scored.sort(key=lambda x: (x["score"], x["posts"]), reverse=True)
        return scored

    def follow_account(self, target_did: str) -> str:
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


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP19: Cari & Auto-Follow Komuniti Retro, Handheld & BM Bluesky")
    parser.add_argument("--query", type=str, default="", help="Kata kunci tambahan (dipisah koma).")
    parser.add_argument("--malay-only", action="store_true", help="Tapis calon berbahasa Melayu / Malaysia sahaja.")
    parser.add_argument("--follow", action="store_true", help="Aktifkan auto-follow calon terbaik.")
    parser.add_argument("--limit", type=int, default=30, help="Had maksimum akaun di-follow setiap sesi (lalai: 30).")
    parser.add_argument("--delay", type=float, default=3.0, help="Jeda purata (saat) antara setiap follow.")
    parser.add_argument("--show-all", action="store_true", help="Papar termasuk akaun yang sudah di-follow.")
    args = parser.parse_args()

    g_queries = list(GLOBAL_QUERIES)
    if args.query.strip():
        extra = [q.strip() for q in args.query.split(",") if q.strip()]
        g_queries = extra + g_queries

    console.print(
        Panel.fit(
            "[bold cyan]EXP19 :: PENCARI KOMUNITI RETRO, HANDHELD (ANBERNIC/RG35XX) & BAHASA MELAYU[/bold cyan]\n"
            f"[dim]Akaun: @{BSKY_HANDLE} | Penapis: {'BM/MALAYSIA SAHAJA' if args.malay_only else 'SEMUA (BM + RETRO + HANDHELD)'} | "
            f"Mod: {'AUTO-FOLLOW AKTIF' if args.follow else 'IMBASAN SAHAJA'}[/dim]",
            border_style="cyan",
        )
    )

    finder = BlueskyCommunityFinder(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
    finder.login()

    with console.status("[bold cyan]Mengimbas pos Bahasa Melayu, Retro Gaming & Handheld (Anbernic/RG35XX/Miyoo)...[/bold cyan]"):
        did_map, snippet_map, ms_dids = finder.discover_candidates(
            global_queries=g_queries,
            malay_queries=MALAY_POST_QUERIES,
            per_query=25,
        )
        candidates = finder.fetch_and_score_profiles(
            did_sources=did_map,
            did_snippets=snippet_map,
            malay_tagged_dids=ms_dids,
            include_already_following=bool(args.show_all),
            malay_only=bool(args.malay_only),
        )

    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON.write_text(json.dumps(candidates, indent=2, ensure_ascii=False), encoding="utf-8")

    malay_total = sum(1 for c in candidates if c["is_malay"])
    top_view = candidates[:40]
    tbl = Table(
        title=(
            f"Calon Ditemui: {len(candidates)} Akaun Layak "
            f"({malay_total} Akaun BM/MY | Paparan Top {len(top_view)})"
        ),
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Handle Bluesky", style="bold cyan")
    tbl.add_column("Nama", style="white")
    tbl.add_column("Fokus / Bahasa", style="bold green")
    tbl.add_column("Pengikut", justify="right", style="cyan")
    tbl.add_column("Skor", justify="right", style="bold yellow")
    tbl.add_column("Sumber Carian", style="dim")

    for idx, c in enumerate(top_view, 1):
        tbl.add_row(
            str(idx),
            f"@{c['handle']}",
            c["display_name"],
            c["focus_tag"],
            str(c["followers"]),
            str(c["score"]),
            c["source"][:26],
        )
    console.print(tbl)

    if not args.follow:
        console.print(
            Panel(
                "[bold green]Pilihan Arahan Seterusnya:[/bold green]\n"
                "• Follow 30 calon teratas (Gabungan BM + Retro + Handheld): "
                "[cyan]python3 exp/exp19_bsky_retro_finder_follower.py --follow --limit 30[/cyan]\n"
                "• Follow 25 calon berbahasa Melayu / Malaysia sahaja: "
                "[cyan]python3 exp/exp19_bsky_retro_finder_follower.py --malay-only --follow --limit 25[/cyan]",
                border_style="green",
            )
        )
        return

    targets = [c for c in candidates if not c["already_following"]][: max(1, min(60, args.limit))]
    if not targets:
        console.print("[yellow]Tiada calon baharu yang belum di-follow dalam senarai ini.[/yellow]")
        return

    console.print(f"\n[bold cyan]🚀 Memulakan proses follow {len(targets)} akaun dengan jeda selamat ~{args.delay}s...[/bold cyan]")
    followed_ok = 0
    for idx, t in enumerate(targets, 1):
        try:
            finder.follow_account(t["did"])
            followed_ok += 1
            console.print(
                f"  [green]✅ [{idx}/{len(targets)}] Berjaya follow @{t['handle']}[/green] "
                f"[dim]({t['focus_tag']} | Skor: {t['score']})[/dim]"
            )
        except Exception as exc:
            console.print(f"  [red]❌ [{idx}/{len(targets)}] Gagal follow @{t['handle']}: {exc}[/red]")
            if "RateLimit" in str(exc) or "429" in str(exc):
                console.print("[bold red]⚠️ Had kadar Bluesky dicapai. Menghentikan sesi dengan selamat.[/bold red]")
                break

        if idx < len(targets):
            time.sleep(max(1.5, args.delay + random.uniform(-0.5, 1.0)))

    console.print(
        f"\n[bold green]🎉 Selesai! Berjaya follow {followed_ok}/{len(targets)} akaun.[/bold green]\n"
        "[cyan]Tip Starter Pack:[/cyan] Buka profil abang $\rightarrow$ tab [bold]Starter Packs[/bold] $\rightarrow$ "
        "klik [bold]Edit[/bold] pada Starter Pack abang untuk masukkan ahli baharu (maksimum 150 orang)!"
    )


if __name__ == "__main__":
    main()
