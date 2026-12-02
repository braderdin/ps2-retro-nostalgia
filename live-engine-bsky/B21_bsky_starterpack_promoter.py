#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENERBIT MINGGUAN STARTER PACK BLUESKY (B21)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B21_bsky_starterpack_promoter.py
#
# FUNGSI UTAMA:
# 1. Mempromosikan Starter Pack "Komuniti Retro Gaming & PlayStation Malaysia"
#    (https://go.bsky.app/NSTjF4g) seminggu sekali (Setiap Ahad 8:30 malam MYT).
# 2. Menyematkan kad pratonton asli Bluesky (`app.bsky.embed.record`) bagi rekod
#    `app.bsky.graph.starterpack` berserta facet pautan UTF-8 & tanda pagar.
# 3. Menyematkan (Pin) pos terkini ke bahagian atas profil `@ps2retro.bsky.social`
#    dan membersihkan pos promosi minggu lalu (`deleteRecord`) jika tiada komen/repost.
# 4. Mengasingkan semua rekod ke `data/ps2_bsky_starterpack_history.db` sahaja.
# ==============================================================================

import argparse
import hashlib
import json
import os
import random
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

# 1 Fail Baca & Tulis Sahaja (Sifar konflik Git)
STARTERPACK_DB_PATH = DATA_DIR / "ps2_bsky_starterpack_history.db"
LAST_OUTPUT_JSON = TEMP_DIR / "b21_last_starterpack_post.json"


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

STARTER_PACK_SHORT_URL = "https://go.bsky.app/NSTjF4g"
STARTER_PACK_RKEY = "3n3otmsqptl26"
STARTER_PACK_DEFAULT_NAME = "Komuniti Retro Gaming & PlayStation Malaysia"

BSKY_SAFE_MAX_GRAPHEMES = 285
BSKY_HARD_PROTOCOL_LIMIT = 300

# 15 Variasi Kapsyen Bahasa Melayu Malaysia Semula Jadi (<= 285 Grapheme)
WEEKLY_STARTERPACK_TEMPLATES_15: List[str] = [
    (
        "🎮 Geng peminat PlayStation 2 & konsol klasik di Malaysia! Min dah himpunkan {member_count} akaun "
        "komuniti retro & PS2 dalam satu senarai.\n\n"
        "Klik pautan ni & tekan 'Follow All' untuk meriahkan suapan retro kita:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🕹️ Baru sertai Bluesky dan tengah cari geng sembang pasal PS2, PS1 & koleksi game era 2000-an? "
        "Tekan sekali je 'Follow All' kat Starter Pack {pack_name} ({member_count} ahli):\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PlayStation2"
    ),
    (
        "📀 Hujung minggu ni jom rapatkan saf komuniti retro tempatan! Senarai {pack_name} dah ada "
        "{member_count} akaun kaki game klasik & PS2 untuk korang ikuti serentak:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🔥 Tak perlu cari satu per satu lagi—min dah susun {member_count} akaun peminat PlayStation & retro "
        "gaming dalam satu pek khas untuk geng Malaysia!\n\n"
        "Klik sini & tekan 'Follow All':\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "👾 Hidupkan semula suasana lepak kedai game era 2000-an kat suapan Bluesky korang! Ikuti {member_count} "
        "akaun komuniti PS2 & konsol klasik dengan satu klik di sini:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🏆 Khas untuk geng 30-an & 40-an yang masih simpan jiwa PlayStation 2! Jom sertai rangkaian {member_count} "
        "akaun peminat retro dalam {pack_name}:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PlayStation2"
    ),
    (
        "💾 Nak suapan Bluesky korang penuh dengan klip gameplay PS2, koleksi fizikal & info konsol klasik? "
        "Tekan 'Follow All' kat senarai {member_count} ahli ni:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "📺 Rindu zaman TV kotak & DualShock 2? Min dah kumpulkan {member_count} akaun pencinta retro gaming "
        "dan PlayStation dalam satu Starter Pack kemas:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "⚡ Satu klik untuk sambung terus dengan {member_count} akaun komuniti PS2 & retro gaming! "
        "Jom meriahkan lagi komuniti gaming klasik Malaysia di Bluesky:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🎯 Masih sunyi lagi suapan Bluesky korang? Jom tambah {member_count} akaun peminat PlayStation 2 "
        "& pengumpul konsol retro sekaligus melalui pautan ni:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PlayStation2"
    ),
    (
        "🌟 Senarai pilihan minggu ni untuk semua peminat PS2 tanah air! Klik kad {pack_name} ({member_count} ahli) "
        "dan tekan 'Follow All' sekarang:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🕹️ Dari peminat JRPG klasik sampai ke kaki bola Winning Eleven era PS2—semua ada dalam senarai "
        "{member_count} akaun komuniti retro ni! Klik untuk 'Follow All':\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🚀 Jom besarkan lagi komuniti PlayStation 2 & retro gaming Malaysia kat Bluesky! Tekan pautan "
        "Starter Pack ({member_count} akaun) kat bawah ni:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
    (
        "🎮 Nak kenal lebih ramai pengumpul game klasik & peminat PS2 di Bluesky? Min dah sediakan "
        "Starter Pack dengan {member_count} akaun aktif untuk korang:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PlayStation2"
    ),
    (
        "💫 Simpan pautan ni geng! Starter Pack {pack_name} menghimpunkan {member_count} akaun kaki retro "
        "& PS2—klik je 'Follow All' untuk terus berhubung:\n"
        "👉 {short_url}\n\n"
        "#PS2Malaysia #RetroGaming #PS2"
    ),
]


# ==============================================================================
# 1. PENGIRA GRAPHEME UNICODE & PEMBINA FACETS UTF-8 BLUESKY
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
            if nxt_cp == 0x200D:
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


def build_bluesky_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    for m in re.finditer(r"https?://[^\s<>()\"']+", text):
        url_val = m.group(0).rstrip(".,;:!?")
        end_char = m.start() + len(url_val)
        byte_start = len(text[: m.start()].encode("utf-8"))
        byte_end = len(text[:end_char].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url_val}],
            }
        )
    for m in re.finditer(r"(?:^|(?<=\s))#([A-Za-z0-9_]{2,40})", text):
        byte_start = len(text[: m.start()].encode("utf-8"))
        byte_end = len(text[: m.end()].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}],
            }
        )
    facets.sort(key=lambda f: f["index"]["byteStart"])
    return facets


# ==============================================================================
# 2. PENGURUS PANGKALAN DATA TUNGGAL (`data/ps2_bsky_starterpack_history.db`)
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


class StarterPackHistoryStore:
    def __init__(self, db_path: Path = STARTERPACK_DB_PATH) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bsky_starterpack_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    posted_at_iso TEXT NOT NULL,
                    posted_epoch INTEGER NOT NULL,
                    run_env TEXT NOT NULL,
                    template_idx INTEGER NOT NULL,
                    starterpack_uri TEXT DEFAULT '',
                    starterpack_cid TEXT DEFAULT '',
                    short_url TEXT NOT NULL,
                    member_count INTEGER DEFAULT 0,
                    post_text TEXT NOT NULL,
                    post_graphemes INTEGER NOT NULL,
                    bsky_post_uri TEXT DEFAULT '',
                    bsky_post_cid TEXT DEFAULT '',
                    is_pinned INTEGER DEFAULT 0,
                    lifecycle_status TEXT NOT NULL DEFAULT 'ACTIVE'
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsp_epoch ON bsky_starterpack_posts(posted_epoch DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bsp_status ON bsky_starterpack_posts(lifecycle_status)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def get_recent_posts(self, limit: int = 10) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM bsky_starterpack_posts ORDER BY posted_epoch DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_previous_active_posts(self) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM bsky_starterpack_posts
                WHERE lifecycle_status = 'ACTIVE'
                  AND bsky_post_uri LIKE 'at://%'
                ORDER BY posted_epoch ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def mark_status(self, row_id: int, new_status: str) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "UPDATE bsky_starterpack_posts SET lifecycle_status = ?, is_pinned = 0 WHERE id = ?",
                (new_status, row_id),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)

    def save_post(self, rec: Dict[str, Any]) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO bsky_starterpack_posts (
                    posted_at_iso, posted_epoch, run_env, template_idx,
                    starterpack_uri, starterpack_cid, short_url, member_count,
                    post_text, post_graphemes, bsky_post_uri, bsky_post_cid,
                    is_pinned, lifecycle_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["posted_at_iso"],
                    rec["posted_epoch"],
                    rec["run_env"],
                    rec["template_idx"],
                    rec["starterpack_uri"],
                    rec["starterpack_cid"],
                    rec["short_url"],
                    rec["member_count"],
                    rec["post_text"],
                    rec["post_graphemes"],
                    rec["bsky_post_uri"],
                    rec["bsky_post_cid"],
                    rec["is_pinned"],
                    rec["lifecycle_status"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal(self.db_path)


# ==============================================================================
# 3. KLIEN BLUESKY AT PROTOCOL (EMBED KAD STARTER PACK + PIN + CLEANUP)
# ==============================================================================
class BlueskyStarterPackPromoter:
    def __init__(self, handle: str, app_password: str) -> None:
        if not handle or not app_password:
            raise RuntimeError("Kredensial PS2N_BLUESKY_HANDLE atau PS2N_BLUESKY_APP_PASSWORD tiada.")
        self.handle = handle
        self.app_password = app_password
        self.session: Optional[Dict[str, Any]] = None
        self.user_pds: str = BSKY_PDS_DEFAULT

    def login(self) -> Dict[str, Any]:
        resp = requests.post(
            f"{BSKY_PDS_DEFAULT}/xrpc/com.atproto.server.createSession",
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        data = resp.json()
        if resp.status_code != 200 or "accessJwt" not in data:
            raise RuntimeError(f"Gagal log masuk Bluesky ({resp.status_code}): {json.dumps(data)}")
        self.session = data
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.user_pds = str(svc["serviceEndpoint"]).rstrip("/")
                break
        return data

    def _headers(self) -> Dict[str, str]:
        if not self.session:
            self.login()
        assert self.session is not None
        return {"Authorization": f"Bearer {self.session['accessJwt']}"}

    def fetch_starterpack_metadata(self) -> Dict[str, Any]:
        """
        Mengambil rekod rasmi `app.bsky.graph.starterpack` (`uri`, `cid`, `name`,
        `description`, dan bilangan ahli terkini dalam senarai).
        """
        if not self.session:
            self.login()
        assert self.session is not None
        did = str(self.session["did"])

        sp_uri = ""
        sp_cid = ""
        sp_name = STARTER_PACK_DEFAULT_NAME
        sp_desc = "Himpunan peminat konsol klasik & PlayStation 2 di Malaysia."
        list_uri = ""

        # 1. Cuba baca terus rkey 3n3otmsqptl26
        try:
            r_get = requests.get(
                f"{self.user_pds}/xrpc/com.atproto.repo.getRecord",
                headers=self._headers(),
                params={
                    "repo": did,
                    "collection": "app.bsky.graph.starterpack",
                    "rkey": STARTER_PACK_RKEY,
                },
                timeout=20,
            )
            if r_get.status_code == 200:
                j = r_get.json()
                sp_uri = str(j.get("uri") or "")
                sp_cid = str(j.get("cid") or "")
                val = j.get("value") or {}
                sp_name = str(val.get("name") or sp_name)
                sp_desc = str(val.get("description") or sp_desc)
                list_uri = str(val.get("list") or "")
        except Exception:
            pass

        # 2. Jika belum ditemui, imbas senarai starterpack dalam repositori
        if not sp_uri or not sp_cid:
            try:
                r_list = requests.get(
                    f"{self.user_pds}/xrpc/com.atproto.repo.listRecords",
                    headers=self._headers(),
                    params={
                        "repo": did,
                        "collection": "app.bsky.graph.starterpack",
                        "limit": 10,
                    },
                    timeout=20,
                )
                if r_list.status_code == 200:
                    recs = r_list.json().get("records") or []
                    if recs:
                        first = recs[0]
                        sp_uri = str(first.get("uri") or "")
                        sp_cid = str(first.get("cid") or "")
                        val = first.get("value") or {}
                        sp_name = str(val.get("name") or sp_name)
                        sp_desc = str(val.get("description") or sp_desc)
                        list_uri = str(val.get("list") or "")
            except Exception:
                pass

        # 3. Kira bilangan ahli terkini dalam Starter Pack
        member_count = 60
        if sp_uri:
            try:
                r_view = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.graph.getStarterPack",
                    headers=self._headers(),
                    params={"starterPack": sp_uri},
                    timeout=20,
                )
                if r_view.status_code == 200:
                    sp_obj = r_view.json().get("starterPack") or {}
                    lst_obj = sp_obj.get("list") or {}
                    cnt = int(lst_obj.get("listItemCount") or 0)
                    if cnt > 0:
                        member_count = cnt
            except Exception:
                pass

        return {
            "uri": sp_uri,
            "cid": sp_cid,
            "name": sp_name,
            "description": sp_desc,
            "list_uri": list_uri,
            "member_count": member_count,
        }

    def cleanup_previous_promo_posts(self, store: StarterPackHistoryStore) -> int:
        """
        Memadam pos promosi Starter Pack minggu-minggu sebelumnya jika tiada interaksi
        balasan/repost supaya profil sentiasa bersih dengan 1 kad promosi aktif sahaja.
        """
        prev_rows = store.get_previous_active_posts()
        if not prev_rows:
            return 0

        cleaned = 0
        for row in prev_rows:
            row_id = int(row["id"])
            uri = str(row["bsky_post_uri"]).strip()
            replies = reposts = quotes = 0
            exists = True

            try:
                p_resp = requests.get(
                    f"{self.user_pds}/xrpc/app.bsky.feed.getPosts",
                    headers=self._headers(),
                    params={"uris": uri},
                    timeout=20,
                )
                if p_resp.status_code == 200:
                    posts = p_resp.json().get("posts") or []
                    if not posts:
                        exists = False
                    else:
                        replies = int(posts[0].get("replyCount") or 0)
                        reposts = int(posts[0].get("repostCount") or 0)
                        quotes = int(posts[0].get("quoteCount") or 0)
            except Exception:
                pass

            if exists and (replies + reposts + quotes) > 0:
                store.mark_status(row_id, "PRESERVED_ENGAGED")
                continue

            m = re.match(r"^at://([^/]+)/([^/]+)/([^/]+)$", uri)
            if exists and m:
                try:
                    requests.post(
                        f"{self.user_pds}/xrpc/com.atproto.repo.deleteRecord",
                        headers=self._headers(),
                        json={"repo": m.group(1), "collection": m.group(2), "rkey": m.group(3)},
                        timeout=20,
                    )
                except Exception:
                    pass

            store.mark_status(row_id, "REPLACED_WEEKLY")
            cleaned += 1

        return cleaned

    def publish_starterpack_post(self, text: str, sp_meta: Dict[str, Any]) -> Dict[str, str]:
        if count_graphemes(text) > BSKY_HARD_PROTOCOL_LIMIT:
            raise ValueError(f"Teks melebihi 300 grapheme ({count_graphemes(text)}).")
        if not self.session:
            self.login()
        assert self.session is not None

        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        record_obj: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "langs": ["ms"],
            "createdAt": now_z,
        }

        facets = build_bluesky_facets(text)
        if facets:
            record_obj["facets"] = facets

        # Embed kad interaktif rasmi Starter Pack jika URI & CID tersedia
        if sp_meta.get("uri") and sp_meta.get("cid"):
            record_obj["embed"] = {
                "$type": "app.bsky.embed.record",
                "record": {
                    "uri": str(sp_meta["uri"]),
                    "cid": str(sp_meta["cid"]),
                },
            }
        else:
            record_obj["embed"] = {
                "$type": "app.bsky.embed.external",
                "external": {
                    "uri": STARTER_PACK_SHORT_URL,
                    "title": f"{sp_meta['name']} — Starter Pack oleh @{self.handle}",
                    "description": str(sp_meta["description"])[:220],
                },
            }

        resp = requests.post(
            f"{self.user_pds}/xrpc/com.atproto.repo.createRecord",
            headers=self._headers(),
            json={
                "repo": self.session["did"],
                "collection": "app.bsky.feed.post",
                "record": record_obj,
            },
            timeout=30,
        )
        data = resp.json()
        if resp.status_code != 200 or "uri" not in data:
            raise RuntimeError(f"Gagal terbit pos Starter Pack ({resp.status_code}): {json.dumps(data)}")

        return {"uri": str(data["uri"]), "cid": str(data["cid"])}

    def pin_post_to_profile(self, post_uri: str, post_cid: str) -> bool:
        """Menyematkan (Pin) pos Starter Pack terkini ke bahagian atas profil Bluesky."""
        if not self.session:
            self.login()
        assert self.session is not None
        did = str(self.session["did"])

        try:
            r_prof = requests.get(
                f"{self.user_pds}/xrpc/com.atproto.repo.getRecord",
                headers=self._headers(),
                params={
                    "repo": did,
                    "collection": "app.bsky.actor.profile",
                    "rkey": "self",
                },
                timeout=20,
            )
            if r_prof.status_code != 200:
                return False

            prof_json = r_prof.json()
            prof_val = dict(prof_json.get("value") or {"$type": "app.bsky.actor.profile"})
            swap_cid = str(prof_json.get("cid") or "")
            prof_val["pinnedPost"] = {"uri": post_uri, "cid": post_cid}

            payload: Dict[str, Any] = {
                "repo": did,
                "collection": "app.bsky.actor.profile",
                "rkey": "self",
                "record": prof_val,
            }
            if swap_cid:
                payload["swapRecord"] = swap_cid

            r_put = requests.post(
                f"{self.user_pds}/xrpc/com.atproto.repo.putRecord",
                headers=self._headers(),
                json=payload,
                timeout=25,
            )
            return r_put.status_code == 200
        except Exception:
            return False


# ==============================================================================
# 4. ORKESTRATOR UTAMA CLI (`B21`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="B21: Penerbit Mingguan Kad Starter Pack Komuniti Retro Bluesky"
    )
    parser.add_argument("--dry-run", action="store_true", help="Uji tanpa terbit ke Bluesky.")
    parser.add_argument("--no-pin", action="store_true", help="Jangan sematkan (pin) pos di profil.")
    args = parser.parse_args()

    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    run_env = "GITHUB_ACTIONS" if is_ci else "LOCAL_WSL"

    now_myt = datetime.now(tz=MYT)
    now_epoch = int(now_myt.timestamp())
    store = StarterPackHistoryStore(STARTERPACK_DB_PATH)
    recent = store.get_recent_posts(limit=10)

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PROMOSI MINGGUAN STARTER PACK (B21)[/bold cyan]\n"
            f"[dim]Persekitaran: {run_env} | Pautan: {STARTER_PACK_SHORT_URL} | "
            f"Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'PRODUKSI LIVE BLUESKY'}[/dim]",
            border_style="cyan",
        )
    )

    sp_meta: Dict[str, Any] = {
        "uri": "",
        "cid": "",
        "name": STARTER_PACK_DEFAULT_NAME,
        "description": "Himpunan peminat konsol klasik & PlayStation 2 di Malaysia.",
        "member_count": 60,
    }

    promoter: Optional[BlueskyStarterPackPromoter] = None
    if BSKY_HANDLE and BSKY_APP_PASSWORD:
        try:
            promoter = BlueskyStarterPackPromoter(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
            promoter.login()
            sp_meta = promoter.fetch_starterpack_metadata()
        except Exception as exc:
            console.print(f"[yellow]⚠️ Info sambungan metadata Starter Pack: {exc}[/yellow]")

    # Pilih 1 daripada 15 templat tanpa ulang templat yang baru digunakan
    used_indices = {int(r["template_idx"]) for r in recent[:8]}
    avail_indices = [i for i in range(len(WEEKLY_STARTERPACK_TEMPLATES_15)) if i not in used_indices]
    if not avail_indices:
        avail_indices = list(range(len(WEEKLY_STARTERPACK_TEMPLATES_15)))

    chosen_idx = random.choice(avail_indices)
    raw_tpl = WEEKLY_STARTERPACK_TEMPLATES_15[chosen_idx]
    post_text = raw_tpl.format(
        member_count=sp_meta["member_count"],
        pack_name=sp_meta["name"],
        short_url=STARTER_PACK_SHORT_URL,
    )

    if count_graphemes(post_text) > BSKY_SAFE_MAX_GRAPHEMES:
        post_text = (
            f"🎮 Geng PS2 & retro gaming Malaysia! Jom klik & tekan 'Follow All' kat Starter Pack "
            f"({sp_meta['member_count']} akaun komuniti retro):\n👉 {STARTER_PACK_SHORT_URL}\n\n"
            f"#PS2Malaysia #RetroGaming #PS2"
        )

    g_count = count_graphemes(post_text)

    console.print(
        Panel(
            f"[bold white]{post_text}[/bold white]\n\n"
            f"[dim]Panjang: {g_count}/300 grapheme | Templat #{chosen_idx + 1}/15 | "
            f"Ahli Starter Pack: {sp_meta['member_count']} akaun | "
            f"URI Kad Rasmi: {sp_meta['uri'] or 'Fallback External Card'}[/dim]",
            title=f"Pratonton Siaran Mingguan :: {sp_meta['name']}",
            border_style="green",
        )
    )

    if args.dry_run:
        console.print("[bold green]✅ Simulasi --dry-run B21 selesai tanpa terbit ke Bluesky.[/bold green]")
        return

    if promoter is None:
        promoter = BlueskyStarterPackPromoter(handle=BSKY_HANDLE, app_password=BSKY_APP_PASSWORD)
        promoter.login()

    replaced_cnt = promoter.cleanup_previous_promo_posts(store)
    if replaced_cnt:
        console.print(f"[cyan]🧹 Membersihkan {replaced_cnt} pos promosi Starter Pack minggu lalu.[/cyan]")

    pub_res = promoter.publish_starterpack_post(text=post_text, sp_meta=sp_meta)
    console.print(f"[bold green]🚀 BERJAYA TERBIT STARTER PACK KE BLUESKY![/bold green] URI: [white]{pub_res['uri']}[/white]")

    pinned_ok = False
    if not args.no_pin:
        pinned_ok = promoter.pin_post_to_profile(post_uri=pub_res["uri"], post_cid=pub_res["cid"])
        if pinned_ok:
            console.print("[green]📌 Pos Starter Pack berjaya disematkan (Pinned) di bahagian atas profil![/green]")

    final_rec = {
        "status": "PUBLISHED",
        "posted_at_iso": now_myt.isoformat(),
        "posted_epoch": now_epoch,
        "run_env": run_env,
        "template_idx": chosen_idx,
        "starterpack_uri": str(sp_meta.get("uri") or ""),
        "starterpack_cid": str(sp_meta.get("cid") or ""),
        "short_url": STARTER_PACK_SHORT_URL,
        "member_count": int(sp_meta["member_count"]),
        "post_text": post_text,
        "post_graphemes": g_count,
        "bsky_post_uri": pub_res["uri"],
        "bsky_post_cid": pub_res["cid"],
        "is_pinned": 1 if pinned_ok else 0,
        "lifecycle_status": "ACTIVE",
    }
    store.save_post(final_rec)
    LAST_OUTPUT_JSON.write_text(json.dumps(final_rec, indent=2, ensure_ascii=False), encoding="utf-8")

    tbl = Table(title="Laporan Siaran Mingguan Starter Pack (B21)", box=box.ROUNDED, header_style="bold green")
    tbl.add_column("Medan", style="bold white")
    tbl.add_column("Nilai", style="cyan")
    tbl.add_row("Starter Pack", f"{sp_meta['name']} ({sp_meta['member_count']} ahli)")
    tbl.add_row("Pautan Rasmi", STARTER_PACK_SHORT_URL)
    tbl.add_row("URI Pos Bluesky", pub_res["uri"])
    tbl.add_row("Disematkan (Pin Profil)", "YA (Pinned di atas profil)" if pinned_ok else "Tidak")
    tbl.add_row("Pangkalan Data", str(STARTERPACK_DB_PATH))
    console.print(tbl)


if __name__ == "__main__":
    main()
