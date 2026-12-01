#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGIMPORT KATALOG SKRAPER KE B2, REDIS & SQLITE (F05)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F05_skraper_b2_catalog_importer.py
#
# FUNGSI UTAMA:
# 1. Membaca `gamelist.xml` serta folder media (`box2dfront`, `screenshot`, `videos`)
#    daripada folder batch Skraper (`batch_001_USA`, `batch_002_USA`, dll.) secara
#    boleh laras (`--batch 1`, `--batch 1-3`, `--batch batch_001_USA`, `--all-ready`).
# 2. Menormalisasi nama fail kepada format URL bersih bertitik (`.` sahaja, sifar ruang,
#    sifar kurungan/simbol pelik) berserta ID ScreenScraper & cincangan SHA-256:
#    `ps2-catalog/{region}/{jenis}/{Tajuk.Bersih}.{REGION}.ss{ID}.{SHA8}.{ext}`
# 3. Menyemak integriti fail (*magic bytes* PNG/JPG/WEBP/MP4 & saiz > 100 bait)
#    sebelum memuat naik secara kekal & purata ke 10 baldi B2 melalui Proxy 02 (`F02`).
#    Berhenti serta-merta jika baldi mencapai had selamat 9.5 GB.
# 4. Menyimpan metadata penuh (tajuk, sinopsis, genre, pembangun, penerbit, tahun,
#    rating, pemain, URL B2, status muat naik, & status siaran) ke pangkalan data
#    SQLite bersih di `/home/braderdin/ps2-retro-nostalgia/data/ps2_skraper_catalog.db`
#    (< 26 MB, selamat untuk GitHub Actions) supaya tidak berulang apabila dijalankan
#    berkali-kali (*100% Idempotent*).
# 5. Merekodkan indeks pantas setiap game ke 10 shard Upstash Redis (`F03`) dan
#    vektor sinopsis semantik ke 10 indeks Upstash Vector (`F04`).
# 6. Mengasingkan game `NOT_FOUND` (tiada dalam `gamelist.xml`) supaya tidak pernah
#    disiarkan oleh enjin penerbitan.
# ==============================================================================

import argparse
import html
import json
import re
import sqlite3
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import F01_scraper_config as fcfg
from F02_scraper_b2_proxy_client import compute_file_sha256, format_bytes, ps2art_b2_proxy
from F03_scraper_redis_sharded import ps2art_redis
from F04_scraper_vector_sharded import ps2art_vector

MYT = timezone(timedelta(hours=8))

DUMMY_ISO_ROOT: Path = fcfg.SCRAPER_DATA_DIR / "dummy-ps2-iso"
SKRAPER_CATALOG_DB_PATH: Path = fcfg.DATA_DIR / "ps2_skraper_catalog.db"


# ==============================================================================
# 1. FUNGSI PEMBERSIH NAMA FAIL URL (TITIK SAHAJA) & SEMAKAN INTEGRITI MEDIA
# ==============================================================================
def sanitize_dot_slug(text: str, fallback: str = "PS2.Game") -> str:
    """
    Menukar semua aksara beraksen (ä, ū, é, ñ), ruang kosong, kurungan `()`,
    titik bertindih `:`, dan simbol pelik kepada titik tunggal `.`.
    """
    if not text:
        return fallback
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    dotted = re.sub(r"[^A-Za-z0-9]+", ".", ascii_only)
    dotted = re.sub(r"\.{2,}", ".", dotted).strip(".")
    return dotted or fallback


def normalize_title_key(title: str) -> str:
    decomposed = unicodedata.normalize("NFKD", title or "")
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii").lower().strip()
    ascii_only = re.sub(r"\s*\([^)]*\)\s*$", "", ascii_only)
    return re.sub(r"[^a-z0-9]+", "", ascii_only)


def infer_region_from_text(iso_or_batch: str) -> str:
    low = (iso_or_batch or "").lower()
    if "(usa)" in low or "_usa" in low:
        return "USA"
    if "(europe)" in low or "_europe" in low or "(pal)" in low:
        return "Europe"
    if "(japan)" in low or "_japan" in low:
        return "Japan"
    return "USA"


def parse_skraper_release_date(raw_date: str) -> Tuple[str, str]:
    """Menukar `20011130T000000` kepada `(YYYY-MM-DD, YYYY)`."""
    clean = (raw_date or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})", clean)
    if m:
        yyyy, mm, dd = m.group(1), m.group(2), m.group(3)
        return f"{yyyy}-{mm}-{dd}", yyyy
    y_match = re.match(r"^(\d{4})", clean)
    if y_match:
        return y_match.group(1), y_match.group(1)
    return clean, ""


def verify_media_file_integrity(file_path: Optional[Path], expected_kind: str) -> Tuple[bool, int, str]:
    """
    Mengesahkan fail wujud, tidak kosong (> 100 bait), dan mempunyai mengepala
    fail (*magic bytes*) yang sah bagi gambar atau video MP4.
    """
    if file_path is None or not file_path.exists() or not file_path.is_file():
        return False, 0, "Fail tidak ditemui"

    size_bytes = file_path.stat().st_size
    if size_bytes < 100:
        return False, size_bytes, f"Fail terlalu kecil / rosak ({size_bytes} bait)"

    try:
        with open(file_path, "rb") as f:
            head = f.read(32)
    except Exception as exc:
        return False, size_bytes, f"Gagal baca fail: {exc}"

    if expected_kind == "image":
        is_png = head.startswith(b"\x89PNG\r\n\x1a\n")
        is_jpg = head.startswith(b"\xff\xd8\xff")
        is_webp = head.startswith(b"RIFF") and b"WEBP" in head[:16]
        if not (is_png or is_jpg or is_webp):
            return False, size_bytes, "Tandatangan binari imej tidak sah"
    elif expected_kind == "video":
        if b"ftyp" not in head[:20]:
            return False, size_bytes, "Tandatangan binari video MP4 tidak sah"

    return True, size_bytes, "OK"


# ==============================================================================
# 2. PENGURUS PANGKALAN DATA SQLITE (`data/ps2_skraper_catalog.db` < 26 MB)
# ==============================================================================
def _clean_wal_files(db_path: Path) -> None:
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


class PS2SkraperCatalogDB:
    def __init__(self, db_path: Path = SKRAPER_CATALOG_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS skraper_games (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_uid TEXT NOT NULL UNIQUE,
                    ss_game_id TEXT DEFAULT '',
                    norm_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    alt_titles TEXT DEFAULT '',
                    iso_filename TEXT NOT NULL,
                    region TEXT NOT NULL,
                    batch_folder TEXT NOT NULL,
                    release_date TEXT DEFAULT '',
                    release_year TEXT DEFAULT '',
                    developer TEXT DEFAULT '',
                    publisher TEXT DEFAULT '',
                    genre TEXT DEFAULT '',
                    genre_id TEXT DEFAULT '',
                    players TEXT DEFAULT '',
                    rating REAL DEFAULT 0.0,
                    synopsis_en TEXT DEFAULT '',
                    wiki_url TEXT DEFAULT '',
                    b2_bucket_name TEXT DEFAULT '',
                    b2_bucket_index INTEGER DEFAULT 0,
                    box2d_proxy_url TEXT DEFAULT '',
                    box2d_remote_path TEXT DEFAULT '',
                    box2d_sha256 TEXT DEFAULT '',
                    box2d_size_bytes INTEGER DEFAULT 0,
                    box2d_uploaded INTEGER NOT NULL DEFAULT 0,
                    screenshot_proxy_url TEXT DEFAULT '',
                    screenshot_remote_path TEXT DEFAULT '',
                    screenshot_sha256 TEXT DEFAULT '',
                    screenshot_size_bytes INTEGER DEFAULT 0,
                    screenshot_uploaded INTEGER NOT NULL DEFAULT 0,
                    video_proxy_url TEXT DEFAULT '',
                    video_remote_path TEXT DEFAULT '',
                    video_sha256 TEXT DEFAULT '',
                    video_size_bytes INTEGER DEFAULT 0,
                    video_uploaded INTEGER NOT NULL DEFAULT 0,
                    media_complete_count INTEGER NOT NULL DEFAULT 0,
                    redis_synced INTEGER NOT NULL DEFAULT 0,
                    vector_indexed INTEGER NOT NULL DEFAULT 0,
                    catalog_status TEXT NOT NULL DEFAULT 'PENDING',
                    fb_post_status TEXT NOT NULL DEFAULT 'UNPOSTED',
                    fb_post_count INTEGER NOT NULL DEFAULT 0,
                    last_posted_at_iso TEXT DEFAULT '',
                    imported_at_iso TEXT NOT NULL,
                    updated_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS skraper_batch_runs (
                    batch_folder TEXT PRIMARY KEY,
                    region TEXT DEFAULT '',
                    xml_games_count INTEGER NOT NULL DEFAULT 0,
                    ready_games_count INTEGER NOT NULL DEFAULT 0,
                    not_found_count INTEGER NOT NULL DEFAULT 0,
                    uploaded_files_count INTEGER NOT NULL DEFAULT 0,
                    uploaded_bytes_total INTEGER NOT NULL DEFAULT 0,
                    last_run_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sk_norm_key ON skraper_games(norm_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sk_region ON skraper_games(region)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sk_status ON skraper_games(catalog_status, fb_post_status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sk_batch ON skraper_games(batch_folder)")
            conn.commit()
        finally:
            conn.close()
        _clean_wal_files(self.db_path)

    def get_game_by_uid(self, game_uid: str) -> Optional[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM skraper_games WHERE game_uid = ? LIMIT 1", (game_uid,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def upsert_game_record(self, rec: Dict[str, Any]) -> None:
        now_iso = datetime.now(tz=MYT).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO skraper_games (
                    game_uid, ss_game_id, norm_key, title, alt_titles,
                    iso_filename, region, batch_folder,
                    release_date, release_year, developer, publisher,
                    genre, genre_id, players, rating, synopsis_en, wiki_url,
                    b2_bucket_name, b2_bucket_index,
                    box2d_proxy_url, box2d_remote_path, box2d_sha256, box2d_size_bytes, box2d_uploaded,
                    screenshot_proxy_url, screenshot_remote_path, screenshot_sha256, screenshot_size_bytes, screenshot_uploaded,
                    video_proxy_url, video_remote_path, video_sha256, video_size_bytes, video_uploaded,
                    media_complete_count, redis_synced, vector_indexed,
                    catalog_status, fb_post_status, imported_at_iso, updated_at_iso
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(game_uid) DO UPDATE SET
                    ss_game_id = excluded.ss_game_id,
                    norm_key = excluded.norm_key,
                    title = excluded.title,
                    alt_titles = excluded.alt_titles,
                    iso_filename = excluded.iso_filename,
                    region = excluded.region,
                    batch_folder = excluded.batch_folder,
                    release_date = excluded.release_date,
                    release_year = excluded.release_year,
                    developer = excluded.developer,
                    publisher = excluded.publisher,
                    genre = excluded.genre,
                    genre_id = excluded.genre_id,
                    players = excluded.players,
                    rating = excluded.rating,
                    synopsis_en = excluded.synopsis_en,
                    wiki_url = excluded.wiki_url,
                    b2_bucket_name = excluded.b2_bucket_name,
                    b2_bucket_index = excluded.b2_bucket_index,
                    box2d_proxy_url = excluded.box2d_proxy_url,
                    box2d_remote_path = excluded.box2d_remote_path,
                    box2d_sha256 = excluded.box2d_sha256,
                    box2d_size_bytes = excluded.box2d_size_bytes,
                    box2d_uploaded = excluded.box2d_uploaded,
                    screenshot_proxy_url = excluded.screenshot_proxy_url,
                    screenshot_remote_path = excluded.screenshot_remote_path,
                    screenshot_sha256 = excluded.screenshot_sha256,
                    screenshot_size_bytes = excluded.screenshot_size_bytes,
                    screenshot_uploaded = excluded.screenshot_uploaded,
                    video_proxy_url = excluded.video_proxy_url,
                    video_remote_path = excluded.video_remote_path,
                    video_sha256 = excluded.video_sha256,
                    video_size_bytes = excluded.video_size_bytes,
                    video_uploaded = excluded.video_uploaded,
                    media_complete_count = excluded.media_complete_count,
                    redis_synced = excluded.redis_synced,
                    vector_indexed = excluded.vector_indexed,
                    catalog_status = excluded.catalog_status,
                    fb_post_status = CASE
                        WHEN skraper_games.fb_post_status = 'POSTED' THEN 'POSTED'
                        ELSE excluded.fb_post_status
                    END,
                    updated_at_iso = excluded.updated_at_iso
                """,
                (
                    rec["game_uid"],
                    rec.get("ss_game_id", ""),
                    rec["norm_key"],
                    rec["title"],
                    rec.get("alt_titles", ""),
                    rec["iso_filename"],
                    rec["region"],
                    rec["batch_folder"],
                    rec.get("release_date", ""),
                    rec.get("release_year", ""),
                    rec.get("developer", ""),
                    rec.get("publisher", ""),
                    rec.get("genre", ""),
                    rec.get("genre_id", ""),
                    rec.get("players", ""),
                    float(rec.get("rating", 0.0)),
                    rec.get("synopsis_en", ""),
                    rec.get("wiki_url", ""),
                    rec.get("b2_bucket_name", ""),
                    int(rec.get("b2_bucket_index", 0)),
                    rec.get("box2d_proxy_url", ""),
                    rec.get("box2d_remote_path", ""),
                    rec.get("box2d_sha256", ""),
                    int(rec.get("box2d_size_bytes", 0)),
                    int(rec.get("box2d_uploaded", 0)),
                    rec.get("screenshot_proxy_url", ""),
                    rec.get("screenshot_remote_path", ""),
                    rec.get("screenshot_sha256", ""),
                    int(rec.get("screenshot_size_bytes", 0)),
                    int(rec.get("screenshot_uploaded", 0)),
                    rec.get("video_proxy_url", ""),
                    rec.get("video_remote_path", ""),
                    rec.get("video_sha256", ""),
                    int(rec.get("video_size_bytes", 0)),
                    int(rec.get("video_uploaded", 0)),
                    int(rec.get("media_complete_count", 0)),
                    int(rec.get("redis_synced", 0)),
                    int(rec.get("vector_indexed", 0)),
                    rec.get("catalog_status", "READY"),
                    rec.get("fb_post_status", "UNPOSTED"),
                    now_iso,
                    now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def record_batch_summary(
        self,
        batch_folder: str,
        region: str,
        xml_count: int,
        ready_count: int,
        not_found_count: int,
        uploaded_files: int,
        uploaded_bytes: int,
    ) -> None:
        now_iso = datetime.now(tz=MYT).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO skraper_batch_runs (
                    batch_folder, region, xml_games_count, ready_games_count,
                    not_found_count, uploaded_files_count, uploaded_bytes_total, last_run_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_folder) DO UPDATE SET
                    region = excluded.region,
                    xml_games_count = excluded.xml_games_count,
                    ready_games_count = excluded.ready_games_count,
                    not_found_count = excluded.not_found_count,
                    uploaded_files_count = skraper_batch_runs.uploaded_files_count + excluded.uploaded_files_count,
                    uploaded_bytes_total = skraper_batch_runs.uploaded_bytes_total + excluded.uploaded_bytes_total,
                    last_run_at_iso = excluded.last_run_at_iso
                """,
                (
                    batch_folder,
                    region,
                    int(xml_count),
                    int(ready_count),
                    int(not_found_count),
                    int(uploaded_files),
                    int(uploaded_bytes),
                    now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_wal_files(self.db_path)

    def get_overall_stats(self) -> Dict[str, Any]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            total_rows = conn.execute("SELECT COUNT(*) FROM skraper_games").fetchone()[0]
            ready_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY'").fetchone()[0]
            nf_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'NOT_FOUND'").fetchone()[0]
            unposted_rows = conn.execute(
                "SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY' AND fb_post_status = 'UNPOSTED'"
            ).fetchone()[0]
            total_b2_bytes = conn.execute(
                "SELECT COALESCE(SUM(box2d_size_bytes + screenshot_size_bytes + video_size_bytes), 0) FROM skraper_games"
            ).fetchone()[0]
        finally:
            conn.close()

        db_kb = round(self.db_path.stat().st_size / 1024.0, 1) if self.db_path.exists() else 0.0
        return {
            "total_records": int(total_rows),
            "ready_to_post": int(ready_rows),
            "not_found_skipped": int(nf_rows),
            "unposted_remaining": int(unposted_rows),
            "total_b2_bytes": int(total_b2_bytes),
            "sqlite_size_kb": db_kb,
        }


# ==============================================================================
# 3. PEMBACA `GAMELIST.XML` & PADANAN KATALOG INDUK (`ps2_games_master_catalog.db`)
# ==============================================================================
def load_master_catalog_lookup() -> Dict[str, Dict[str, Any]]:
    """Memuatkan metadata tambahan (wiki_url, alt_titles) daripada ps2_games_master_catalog.db."""
    if not fcfg.CATALOG_MASTER_DB_PATH.exists():
        return {}
    conn = sqlite3.connect(str(fcfg.CATALOG_MASTER_DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM ps2_games_catalog").fetchall()
        lookup: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            if d.get("skraper_iso_filename"):
                lookup[d["skraper_iso_filename"].lower()] = d
            if d.get("norm_key"):
                lookup[f"norm:{d['norm_key']}"] = d
        return lookup
    finally:
        conn.close()


def mark_unscraped_batch_games_not_found(
    batch_folder_name: str,
    found_iso_filenames_lower: Set[str],
    catalog_db: PS2SkraperCatalogDB,
    dry_run: bool = False,
) -> int:
    """
    Mengesan tajuk game dalam `ps2_games_master_catalog.db` bagi folder batch ini
    yang tiada dalam `gamelist.xml` (Games not found oleh Skraper) dan menandanya
    sebagai `NOT_FOUND` supaya tidak pernah disiarkan.
    """
    if not fcfg.CATALOG_MASTER_DB_PATH.exists():
        return 0

    conn = sqlite3.connect(str(fcfg.CATALOG_MASTER_DB_PATH))
    conn.row_factory = sqlite3.Row
    not_found_items: List[Dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT * FROM ps2_games_catalog WHERE dummy_batch_folder = ?",
            (batch_folder_name,),
        ).fetchall()

        for r in rows:
            item = dict(r)
            iso_low = str(item.get("skraper_iso_filename") or "").lower()
            if iso_low and iso_low not in found_iso_filenames_lower:
                not_found_items.append(item)

        if not_found_items and not dry_run:
            conn.executemany(
                """
                UPDATE ps2_games_catalog
                SET skraper_status = 'NOT_FOUND',
                    fb_post_status = 'SKIP_NOT_FOUND'
                WHERE id = ?
                """,
                [(int(x["id"]),) for x in not_found_items],
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.commit()
    finally:
        conn.close()

    if not dry_run:
        for suffix in ("-wal", "-shm"):
            Path(f"{fcfg.CATALOG_MASTER_DB_PATH}{suffix}").unlink(missing_ok=True)

        for nf in not_found_items:
            n_key = str(nf.get("norm_key") or normalize_title_key(nf.get("title", "")))
            reg = str(nf.get("selected_region") or infer_region_from_text(batch_folder_name))
            uid = f"nf_{n_key}_{reg.lower()}"
            catalog_db.upsert_game_record(
                {
                    "game_uid": uid,
                    "ss_game_id": "",
                    "norm_key": n_key,
                    "title": str(nf.get("title") or ""),
                    "alt_titles": str(nf.get("alt_titles") or ""),
                    "iso_filename": str(nf.get("skraper_iso_filename") or ""),
                    "region": reg,
                    "batch_folder": batch_folder_name,
                    "developer": str(nf.get("developer") or ""),
                    "publisher": str(nf.get("publisher") or ""),
                    "wiki_url": str(nf.get("wiki_url") or ""),
                    "catalog_status": "NOT_FOUND",
                    "fb_post_status": "SKIP_NOT_FOUND",
                }
            )

    return len(not_found_items)


def update_master_catalog_synced(iso_filenames_lower: List[str]) -> None:
    if not iso_filenames_lower or not fcfg.CATALOG_MASTER_DB_PATH.exists():
        return
    conn = sqlite3.connect(str(fcfg.CATALOG_MASTER_DB_PATH))
    try:
        conn.executemany(
            """
            UPDATE ps2_games_catalog
            SET skraper_status = 'SCRAPED',
                b2_sync_status = 'SYNCED'
            WHERE LOWER(skraper_iso_filename) = ?
            """,
            [(iso,) for iso in iso_filenames_lower],
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        Path(f"{fcfg.CATALOG_MASTER_DB_PATH}{suffix}").unlink(missing_ok=True)


def _resolve_xml_media_path(batch_dir: Path, xml_rel_path: str, subfolder: str, iso_stem: str, exts: Tuple[str, ...]) -> Optional[Path]:
    """Menyelesaikan laluan media daripada tag XML atau carian sandaran dalam subfolder."""
    clean_rel = (xml_rel_path or "").strip().replace("\\", "/")
    if clean_rel.startswith("./"):
        clean_rel = clean_rel[2:]
    if clean_rel:
        cand = batch_dir / clean_rel
        if cand.exists() and cand.is_file():
            return cand

    for ext in exts:
        fallback = batch_dir / "media" / subfolder / f"{iso_stem}{ext}"
        if fallback.exists() and fallback.is_file():
            return fallback
    return None


def parse_gamelist_xml_entries(batch_dir: Path) -> List[Dict[str, Any]]:
    """Menghuraikan semua entri `<game>` daripada fail `gamelist.xml` dalam folder batch."""
    xml_path = batch_dir / "gamelist.xml"
    if not xml_path.exists():
        raise FileNotFoundError(f"Fail gamelist.xml tidak ditemui di: {xml_path}")

    tree = ET.parse(str(xml_path))
    root = tree.getroot()
    entries: List[Dict[str, Any]] = []

    for game_el in root.findall("game"):
        ss_id = str(game_el.get("id") or "").strip()
        raw_path = (game_el.findtext("path") or "").strip().replace("\\", "/")
        iso_filename = Path(raw_path).name if raw_path else ""
        iso_stem = Path(iso_filename).stem if iso_filename else ""

        raw_name = html.unescape((game_el.findtext("name") or "").strip())
        clean_title = re.sub(r"\s+:\s+", ": ", raw_name).strip() or iso_stem
        if not clean_title:
            continue

        raw_desc = html.unescape((game_el.findtext("desc") or "").strip())
        clean_desc = re.sub(r"\s+", " ", raw_desc).strip()

        raw_rel_date = (game_el.findtext("releasedate") or "").strip()
        rel_date_fmt, rel_year = parse_skraper_release_date(raw_rel_date)

        developer = html.unescape((game_el.findtext("developer") or "").strip())
        publisher = html.unescape((game_el.findtext("publisher") or "").strip())
        genre = html.unescape((game_el.findtext("genre") or "").strip())
        genre_id = (game_el.findtext("genreid") or "").strip()
        players = (game_el.findtext("players") or "").strip()
        try:
            rating_val = round(float((game_el.findtext("rating") or "0").strip()), 3)
        except ValueError:
            rating_val = 0.0

        region = infer_region_from_text(iso_filename or batch_dir.name)
        norm_key = normalize_title_key(clean_title)
        game_uid = f"ss_{ss_id}" if ss_id else f"norm_{norm_key}_{region.lower()}"

        box_path = _resolve_xml_media_path(
            batch_dir, game_el.findtext("box") or "", "box2dfront", iso_stem, (".png", ".jpg", ".jpeg", ".webp")
        )
        scr_path = _resolve_xml_media_path(
            batch_dir, game_el.findtext("image") or "", "screenshot", iso_stem, (".png", ".jpg", ".jpeg", ".webp")
        )
        vid_path = _resolve_xml_media_path(
            batch_dir, game_el.findtext("video") or "", "videos", iso_stem, (".mp4", ".mkv", ".webm")
        )

        entries.append(
            {
                "game_uid": game_uid,
                "ss_game_id": ss_id,
                "norm_key": norm_key,
                "title": clean_title,
                "iso_filename": iso_filename,
                "region": region,
                "batch_folder": batch_dir.name,
                "release_date": rel_date_fmt,
                "release_year": rel_year,
                "developer": developer,
                "publisher": publisher,
                "genre": genre,
                "genre_id": genre_id,
                "players": players,
                "rating": rating_val,
                "synopsis_en": clean_desc,
                "local_box2d_path": box_path,
                "local_screenshot_path": scr_path,
                "local_video_path": vid_path,
            }
        )

    return entries


# ==============================================================================
# 4. PEMILIH FOLDER BATCH BOLEH LARAS (`--batch` / `--all-ready`)
# ==============================================================================
def resolve_target_batch_folders(batch_args: Optional[List[str]], all_ready: bool) -> List[Path]:
    if not DUMMY_ISO_ROOT.exists():
        raise FileNotFoundError(f"Direktori batch dummy ISO tidak ditemui: {DUMMY_ISO_ROOT}")

    all_dirs = sorted([d for d in DUMMY_ISO_ROOT.iterdir() if d.is_dir() and d.name.startswith("batch_")])

    if all_ready or not batch_args:
        ready_dirs = [d for d in all_dirs if (d / "gamelist.xml").exists()]
        return ready_dirs

    wanted_indices: Set[int] = set()
    wanted_names: Set[str] = set()

    for token in batch_args:
        t = token.strip()
        if not t:
            continue
        # Julat nombor contoh: `1-3`
        m_range = re.match(r"^(\d+)\s*-\s*(\d+)$", t)
        if m_range:
            start_n, end_n = int(m_range.group(1)), int(m_range.group(2))
            for n in range(min(start_n, end_n), max(start_n, end_n) + 1):
                wanted_indices.add(n)
            continue

        # Nombor tunggal contoh: `1` atau `001`
        if t.isdigit():
            wanted_indices.add(int(t))
            continue

        # Nama folder penuh contoh: `batch_001_USA`
        wanted_names.add(t.lower())

    selected: List[Path] = []
    for d in all_dirs:
        if d.name.lower() in wanted_names:
            selected.append(d)
            continue
        m_idx = re.match(r"^batch_(\d+)_", d.name)
        if m_idx and int(m_idx.group(1)) in wanted_indices:
            selected.append(d)

    return selected


# ==============================================================================
# 5. PROSES IMPORT SATU GAME (B2 PROXY 02 + REDIS 10-SHARD + VECTOR + SQLITE)
# ==============================================================================
def _pick_alternate_b2_bucket(exclude_indices: Set[int], required_bytes: int) -> Optional[Dict[str, Any]]:
    """Memilih baldi B2 lain yang lapang apabila baldi semasa menerima ralat 503/520."""
    for attr in ("accounts", "b2_accounts", "_accounts"):
        pool = getattr(ps2art_b2_proxy, attr, None)
        if isinstance(pool, list) and pool:
            cands = [
                a for a in pool
                if int(a.get("index", 0)) not in exclude_indices
                and (int(a.get("used_bytes", 0)) + required_bytes) < int(9.4 * (1024 ** 3))
            ]
            if cands:
                cands.sort(key=lambda x: int(x.get("used_bytes", 0)))
                return cands[0]
    return ps2art_b2_proxy.select_balanced_b2_account(required_bytes=required_bytes)


def process_single_game_import(
    entry: Dict[str, Any],
    master_lookup: Dict[str, Dict[str, Any]],
    catalog_db: PS2SkraperCatalogDB,
    dry_run: bool = False,
    skip_vector: bool = False,
) -> Dict[str, Any]:
    game_uid = entry["game_uid"]
    ss_id = entry["ss_game_id"]
    norm_key = entry["norm_key"]
    title = entry["title"]
    region = entry["region"]
    region_slug = region.lower()
    dot_title = sanitize_dot_slug(title, fallback=f"Game.{ss_id or 'PS2'}")
    id_tag = f"ss{ss_id}" if ss_id else f"nk{norm_key[:12]}"

    # Perkaya dengan wiki_url & alt_titles daripada ps2_games_master_catalog.db
    master_hit = (
        master_lookup.get(entry["iso_filename"].lower())
        or master_lookup.get(f"norm:{norm_key}")
        or {}
    )
    wiki_url = str(master_hit.get("wiki_url") or "")
    alt_titles = str(master_hit.get("alt_titles") or "")

    existing_row = catalog_db.get_game_by_uid(game_uid) or {}

    # Semak 3 aset tempatan (box2dfront, screenshot, videos)
    media_specs = [
        ("box2d", "box2dfront", "image", entry["local_box2d_path"]),
        ("screenshot", "screenshot", "image", entry["local_screenshot_path"]),
        ("video", "videos", "video", entry["local_video_path"]),
    ]

    prepared_media: Dict[str, Dict[str, Any]] = {}
    total_new_upload_bytes = 0

    for key_prefix, folder_slug, kind, local_p in media_specs:
        valid_ok, size_b, reason = verify_media_file_integrity(local_p, expected_kind=kind)
        if not valid_ok:
            prepared_media[key_prefix] = {
                "valid": False,
                "reason": reason,
                "uploaded": int(existing_row.get(f"{key_prefix}_uploaded", 0)),
                "proxy_url": str(existing_row.get(f"{key_prefix}_proxy_url") or ""),
                "remote_path": str(existing_row.get(f"{key_prefix}_remote_path") or ""),
                "sha256": str(existing_row.get(f"{key_prefix}_sha256") or ""),
                "size_bytes": int(existing_row.get(f"{key_prefix}_size_bytes", 0)),
            }
            continue

        assert local_p is not None
        sha_full = compute_file_sha256(local_p)
        sha8 = sha_full[:8]
        ext = local_p.suffix.lower() or (".mp4" if kind == "video" else ".png")
        clean_filename = f"{dot_title}.{region}.{id_tag}.{sha8}{ext}"
        remote_path = f"ps2-catalog/{region_slug}/{folder_slug}/{clean_filename}"

        already_done = (
            int(existing_row.get(f"{key_prefix}_uploaded", 0)) == 1
            and str(existing_row.get(f"{key_prefix}_sha256") or "") == sha_full
            and bool(str(existing_row.get(f"{key_prefix}_proxy_url") or "").strip())
        )
        if not already_done:
            total_new_upload_bytes += size_b

        prepared_media[key_prefix] = {
            "valid": True,
            "local_path": local_p,
            "sha256": sha_full,
            "size_bytes": size_b,
            "remote_path": remote_path,
            "already_done": already_done,
            "uploaded": 1 if already_done else 0,
            "proxy_url": str(existing_row.get(f"{key_prefix}_proxy_url") or "") if already_done else "",
        }

    # Pilih satu baldi B2 secara purata untuk menampung semua aset baharu game ini
    chosen_bucket_acc: Optional[Dict[str, Any]] = None
    existing_bname = str(existing_row.get("b2_bucket_name") or "").strip()
    existing_bidx = int(existing_row.get("b2_bucket_index") or 0)

    if not dry_run and total_new_upload_bytes > 0:
        chosen_bucket_acc = ps2art_b2_proxy.select_balanced_b2_account(required_bytes=total_new_upload_bytes)
        if chosen_bucket_acc is None:
            return {"halted_9_5gb": True, "game_uid": game_uid, "title": title}

    files_uploaded_now = 0
    bytes_uploaded_now = 0
    active_bname = (
        chosen_bucket_acc["bucket_name"]
        if chosen_bucket_acc
        else (existing_bname or "bucket-001-ps2art-bot-din")
    )
    active_bidx = int(chosen_bucket_acc["index"]) if chosen_bucket_acc else (existing_bidx or 1)

    for key_prefix, folder_slug, kind, _ in media_specs:
        m_info = prepared_media[key_prefix]
        if not m_info.get("valid"):
            continue
        if m_info.get("already_done"):
            continue

        if dry_run:
            m_info["proxy_url"] = ps2art_b2_proxy.build_public_url(active_bname, m_info["remote_path"])
            m_info["uploaded"] = 1
            files_uploaded_now += 1
            bytes_uploaded_now += m_info["size_bytes"]
            continue

        up_ok, up_res, up_msg = False, {}, ""
        failed_bucket_indices: Set[int] = set()
        current_target_acc = chosen_bucket_acc

        for _retry in range(1, 6):
            up_ok, up_res, up_msg = ps2art_b2_proxy.upload_file(
                local_file=m_info["local_path"],
                remote_path=m_info["remote_path"],
                target_account=current_target_acc,
                asset_meta={
                    "asset_uid": f"{game_uid}_{key_prefix}",
                    "game_norm_key": norm_key,
                    "game_title": title,
                    "asset_type": folder_slug,
                },
                skip_if_sha256_exists=True,
            )
            if up_ok:
                break
            low_err = up_msg.lower()
            if re.search(r"\b5\d{2}\b", low_err) or any(k in low_err for k in ("429", "no tomes available", "service_unavailable", "timeout", "timed out", "reset", "connection")):
                if isinstance(current_target_acc, dict) and current_target_acc.get("index"):
                    failed_bucket_indices.add(int(current_target_acc["index"]))
                alt_acc = _pick_alternate_b2_bucket(failed_bucket_indices, int(m_info["size_bytes"]))
                if alt_acc is not None:
                    current_target_acc = alt_acc
                time.sleep(_retry * 3)
                continue
            break
            low_err = up_msg.lower()
            if any(k in low_err for k in ("503", "520", "502", "504", "no tomes available", "service_unavailable", "500", "429", "timeout", "reset", "connection")):
                time.sleep(_retry * 4)
                continue
            break
        if not up_ok:
            if "9.5 GB" in up_msg or "BERHENTI MUAT NAIK" in up_msg:
                return {"halted_9_5gb": True, "game_uid": game_uid, "title": title}
            console.print(f"  [yellow]⚠️ Gagal upload {key_prefix} untuk '{title}': {up_msg}[/yellow]")
            continue

        m_info["uploaded"] = 1
        m_info["proxy_url"] = up_res["proxy_url"]
        m_info["remote_path"] = up_res["file_path"]
        active_bname = up_res["bucket_name"]
        active_bidx = int(up_res["bucket_index"])
        if not up_res.get("deduplicated"):
            files_uploaded_now += 1
            bytes_uploaded_now += int(m_info["size_bytes"])
        time.sleep(0.5)

    complete_cnt = sum(int(prepared_media[k]["uploaded"]) for k in ("box2d", "screenshot", "video"))
    if prepared_media["box2d"]["uploaded"] == 1 and prepared_media["screenshot"]["uploaded"] == 1:
        cat_status = "READY"
    elif complete_cnt > 0:
        cat_status = "PARTIAL"
    else:
        cat_status = "NO_MEDIA"

    redis_synced = int(existing_row.get("redis_synced", 0))
    vector_indexed = int(existing_row.get("vector_indexed", 0))

    if not dry_run and cat_status in ("READY", "PARTIAL"):
        # Simpan metadata lengkap + semua pautan URL B2 ke Upstash Redis (10-Shard F03)
        redis_payload = {
            "game_uid": game_uid,
            "ss_game_id": ss_id,
            "norm_key": norm_key,
            "title": title,
            "region": region,
            "batch_folder": entry["batch_folder"],
            "release_date": entry["release_date"],
            "release_year": entry["release_year"],
            "developer": entry["developer"],
            "publisher": entry["publisher"],
            "genre": entry["genre"],
            "players": entry["players"],
            "rating": entry["rating"],
            "synopsis_short": entry["synopsis_en"][:600],
            "b2_bucket_name": active_bname,
            "b2_bucket_index": active_bidx,
            "box2d_url": prepared_media["box2d"]["proxy_url"],
            "screenshot_url": prepared_media["screenshot"]["proxy_url"],
            "video_url": prepared_media["video"]["proxy_url"],
            "catalog_status": cat_status,
            "updated_at_myt": datetime.now(tz=MYT).isoformat(),
        }
        if ps2art_redis.set_json(f"catalog:game:{game_uid}", redis_payload):
            redis_synced = 1

        # Indeks vektor sinopsis game ke Upstash Vector (10-Indeks F04) jika belum diindeks
        if not skip_vector and vector_indexed == 0 and entry["synopsis_en"]:
            vec_ok, _ = ps2art_vector.upsert_game_catalog_vector(
                norm_key=norm_key,
                game_title=title,
                genre=entry["genre"],
                developer=entry["developer"],
                publisher=entry["publisher"],
                synopsis=entry["synopsis_en"][:800],
                region=region,
                extra_meta={"game_uid": game_uid, "ss_game_id": ss_id},
            )
            if vec_ok:
                vector_indexed = 1

        catalog_db.upsert_game_record(
            {
                "game_uid": game_uid,
                "ss_game_id": ss_id,
                "norm_key": norm_key,
                "title": title,
                "alt_titles": alt_titles,
                "iso_filename": entry["iso_filename"],
                "region": region,
                "batch_folder": entry["batch_folder"],
                "release_date": entry["release_date"],
                "release_year": entry["release_year"],
                "developer": entry["developer"],
                "publisher": entry["publisher"],
                "genre": entry["genre"],
                "genre_id": entry["genre_id"],
                "players": entry["players"],
                "rating": entry["rating"],
                "synopsis_en": entry["synopsis_en"],
                "wiki_url": wiki_url,
                "b2_bucket_name": active_bname,
                "b2_bucket_index": active_bidx,
                "box2d_proxy_url": prepared_media["box2d"]["proxy_url"],
                "box2d_remote_path": prepared_media["box2d"]["remote_path"],
                "box2d_sha256": prepared_media["box2d"]["sha256"],
                "box2d_size_bytes": prepared_media["box2d"]["size_bytes"],
                "box2d_uploaded": prepared_media["box2d"]["uploaded"],
                "screenshot_proxy_url": prepared_media["screenshot"]["proxy_url"],
                "screenshot_remote_path": prepared_media["screenshot"]["remote_path"],
                "screenshot_sha256": prepared_media["screenshot"]["sha256"],
                "screenshot_size_bytes": prepared_media["screenshot"]["size_bytes"],
                "screenshot_uploaded": prepared_media["screenshot"]["uploaded"],
                "video_proxy_url": prepared_media["video"]["proxy_url"],
                "video_remote_path": prepared_media["video"]["remote_path"],
                "video_sha256": prepared_media["video"]["sha256"],
                "video_size_bytes": prepared_media["video"]["size_bytes"],
                "video_uploaded": prepared_media["video"]["uploaded"],
                "media_complete_count": complete_cnt,
                "redis_synced": redis_synced,
                "vector_indexed": vector_indexed,
                "catalog_status": cat_status,
                "fb_post_status": "UNPOSTED",
            }
        )

    return {
        "halted_9_5gb": False,
        "game_uid": game_uid,
        "title": title,
        "catalog_status": cat_status,
        "files_uploaded": files_uploaded_now,
        "bytes_uploaded": bytes_uploaded_now,
        "sample_box_url": prepared_media["box2d"]["proxy_url"],
    }


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`F05`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="F05: Pengimport Katalog Game PS2 (Skraper) ke B2 Proxy 02, Redis & SQLite"
    )
    parser.add_argument(
        "--batch",
        nargs="+",
        default=None,
        help="Nama atau nombor folder batch (contoh: --batch 1 | --batch 1-3 | --batch batch_001_USA batch_002_USA)",
    )
    parser.add_argument(
        "--all-ready",
        action="store_true",
        help="Proses semua folder batch yang sudah mempunyai fail gamelist.xml.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Hadkan bilangan game per folder batch (contoh: --limit 5 untuk ujian pantas).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulasi semakan XML, media, & URL tanpa memuat naik ke B2 atau menulis DB.",
    )
    parser.add_argument(
        "--skip-vector",
        action="store_true",
        help="Langkau pengindeksan Upstash Vector (hanya muat naik B2 + Redis + SQLite).",
    )
    args = parser.parse_args()

    t_start = time.time()
    target_batches = resolve_target_batch_folders(args.batch, args.all_ready)
    if not target_batches:
        console.print("[bold red]❌ Tiada folder batch yang mempunyai `gamelist.xml` ditemui![/bold red]")
        sys.exit(1)

    mode_label = "SIMULASI (--dry-run)" if args.dry_run else "PRODUKSI (B2 KEKAL + REDIS + SQLITE)"
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENGIMPORT KATALOG SKRAPER B2 (F05)[/bold cyan]\n"
            f"[dim]Mod: {mode_label} | Sasaran Batch: {', '.join(b.name for b in target_batches)}[/dim]",
            border_style="cyan",
        )
    )

    if not args.dry_run:
        h_ok, h_info = ps2art_b2_proxy.check_health()
        if not h_ok:
            console.print(f"[bold red]❌ Cloudflare Worker Proxy 02 tidak sedia: {h_info}[/bold red]")
            sys.exit(1)
        ps2art_b2_proxy.sync_all_buckets_usage(force_refresh=True)

    catalog_db = PS2SkraperCatalogDB()
    master_lookup = load_master_catalog_lookup()

    grand_files_uploaded = 0
    grand_bytes_uploaded = 0
    grand_ready_games = 0
    grand_not_found = 0
    sample_urls_preview: List[Tuple[str, str]] = []
    halted_by_quota = False

    for batch_dir in target_batches:
        batch_name = batch_dir.name
        batch_region = infer_region_from_text(batch_name)
        entries = parse_gamelist_xml_entries(batch_dir)

        found_iso_set = {e["iso_filename"].lower() for e in entries if e.get("iso_filename")}
        nf_count = mark_unscraped_batch_games_not_found(
            batch_folder_name=batch_name,
            found_iso_filenames_lower=found_iso_set,
            catalog_db=catalog_db,
            dry_run=args.dry_run,
        )
        grand_not_found += nf_count

        if args.limit and args.limit > 0:
            entries = entries[: args.limit]

        batch_files_up = 0
        batch_bytes_up = 0
        batch_ready_cnt = 0
        synced_isos_lower: List[str] = []

        with Progress(
            SpinnerColumn(),
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(f"Mengimport {batch_name}...", total=len(entries))

            for ent in entries:
                progress.update(task, description=f"[{batch_name}] {ent['title'][:36]}...")
                res = process_single_game_import(
                    entry=ent,
                    master_lookup=master_lookup,
                    catalog_db=catalog_db,
                    dry_run=args.dry_run,
                    skip_vector=args.skip_vector,
                )
                if res.get("halted_9_5gb"):
                    halted_by_quota = True
                    console.print(
                        "\n[bold red]🛑 MUAT NAIK DIHENTIKAN: Semua baldi B2 mencapai had selamat 9.5 GB![/bold red]"
                    )
                    break

                batch_files_up += int(res.get("files_uploaded", 0))
                batch_bytes_up += int(res.get("bytes_uploaded", 0))
                if res.get("catalog_status") == "READY":
                    batch_ready_cnt += 1
                    if ent.get("iso_filename"):
                        synced_isos_lower.append(ent["iso_filename"].lower())

                if len(sample_urls_preview) < 5 and res.get("sample_box_url"):
                    sample_urls_preview.append((ent["title"], res["sample_box_url"]))

                progress.advance(task)

        # Sapuan ulangan automatik hujung batch bagi sebarang fail yang belum lengkap (uploaded=0)
        if not args.dry_run and not halted_by_quota:
            stragglers: List[Dict[str, Any]] = []
            for ent in entries:
                row_now = catalog_db.get_game_by_uid(ent["game_uid"])
                if not row_now:
                    stragglers.append(ent)
                    continue
                need_box = ent.get("local_box2d_path") is not None and int(row_now.get("box2d_uploaded", 0)) == 0
                need_scr = ent.get("local_screenshot_path") is not None and int(row_now.get("screenshot_uploaded", 0)) == 0
                need_vid = ent.get("local_video_path") is not None and int(row_now.get("video_uploaded", 0)) == 0
                if need_box or need_scr or need_vid:
                    stragglers.append(ent)

            if stragglers:
                console.print(
                    f"  [yellow]🔄 Mengesan {len(stragglers)} tajuk belum lengkap dalam {batch_name} — menunggu 8s & muat naik semula ke baldi B2 lain...[/yellow]"
                )
                time.sleep(8.0)
                for s_ent in stragglers:
                    s_res = process_single_game_import(
                        entry=s_ent,
                        master_lookup=master_lookup,
                        catalog_db=catalog_db,
                        dry_run=False,
                        skip_vector=args.skip_vector,
                    )
                    batch_files_up += int(s_res.get("files_uploaded", 0))
                    batch_bytes_up += int(s_res.get("bytes_uploaded", 0))
                    if s_res.get("catalog_status") == "READY" and s_ent.get("iso_filename"):
                        iso_low = s_ent["iso_filename"].lower()
                        if iso_low not in synced_isos_lower:
                            synced_isos_lower.append(iso_low)
                            batch_ready_cnt += 1

        grand_files_uploaded += batch_files_up
        grand_bytes_uploaded += batch_bytes_up
        grand_ready_games += batch_ready_cnt

        if not args.dry_run:
            update_master_catalog_synced(synced_isos_lower)
            catalog_db.record_batch_summary(
                batch_folder=batch_name,
                region=batch_region,
                xml_count=len(entries),
                ready_count=batch_ready_cnt,
                not_found_count=nf_count,
                uploaded_files=batch_files_up,
                uploaded_bytes=batch_bytes_up,
            )

        console.print(
            f"  [green]✅ {batch_name}[/green]: {batch_ready_cnt}/{len(entries)} game READY | "
            f"{nf_count} NOT_FOUND | {batch_files_up} fail baharu ({format_bytes(batch_bytes_up)})"
        )
        if halted_by_quota:
            break

    overall = catalog_db.get_overall_stats()
    elapsed = round(time.time() - t_start, 2)

    tbl = Table(title="Ringkasan Pengimport Katalog PS2 (F05)", box=box.ROUNDED, header_style="bold green")
    tbl.add_column("Metrik / Pangkalan Data", style="bold white")
    tbl.add_column("Keputusan", style="cyan")
    tbl.add_row("Fail Media Dimuat Naik Sesi Ini", f"{grand_files_uploaded:,} fail ({format_bytes(grand_bytes_uploaded)})")
    tbl.add_row("Pangkalan Data SQLite Produksi", f"{SKRAPER_CATALOG_DB_PATH} ({overall['sqlite_size_kb']} KB)")
    tbl.add_row("Jumlah Game Sedia Disiarkan (READY)", f"[bold green]{overall['ready_to_post']:,} tajuk[/bold green]")
    tbl.add_row("Game Belum Disiarkan (UNPOSTED)", f"{overall['unposted_remaining']:,} tajuk")
    tbl.add_row("Game Tiada di ScreenScraper (NOT_FOUND)", f"{overall['not_found_skipped']:,} tajuk (dikecualikan)")
    tbl.add_row("Jumlah Saiz Arkib Kekal di B2", format_bytes(overall["total_b2_bytes"]))
    tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
    console.print(tbl)

    if sample_urls_preview:
        url_tbl = Table(title="Contoh URL Proksi B2 Bersih (Sedia untuk Redis & AI)", box=box.SIMPLE_HEAVY, header_style="bold yellow")
        url_tbl.add_column("Tajuk Game", style="white")
        url_tbl.add_column("URL Box 2D (Proxy 02)", style="cyan")
        for g_title, u_str in sample_urls_preview:
            url_tbl.add_row(g_title, u_str)
        console.print(url_tbl)


if __name__ == "__main__":
    main()