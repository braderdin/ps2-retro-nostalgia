#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - KLIEN STORAN KEKAL B2 SKRAPER VIA PROXY 02 (F02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F02_scraper_b2_proxy_client.py
#
# FUNGSI UTAMA:
# 1. Mengurus muat naik kekal (PUT) dan muat turun Edge-Cached (GET) aset
#    Skraper PS2 (Box Art 2D/3D, Screenshot, Video Gameplay, & gamelist.xml)
#    melalui Cloudflare Worker `ps2art-skraper-b2-proxy` tanpa had egress.
# 2. Pengagihan Purata Sebenar (*Least-Loaded Balanced Distribution*):
#    Menyemak penggunaan bait semasa setiap baldi (`GET /bucket-usage/:bucket`)
#    dan sentiasa memilih baldi yang mempunyai saiz paling rendah supaya
#    kesemua 10+ akaun B2 diisi secara sekata dan purata.
# 3. Penguatkuasaan Had Selamat & Notifikasi Telegram:
#    - Amaran pada 9.0 GB (`B2_WARN_BYTES_PER_ACCOUNT`): Menghantar amaran
#      segera ke Telegram dan konsol supaya anda bersedia menambah akaun B2 baharu.
#    - Berhenti pada 9.5 GB (`B2_HARD_STOP_BYTES_PER_ACCOUNT`): Mengunci baldi
#      daripada muat naik baharu secara automatik. Jika kesemua baldi mencapai
#      9.5 GB, proses muat naik berhenti dengan selamat.
# 4. Mod Arkib Kekal (*Zero-Delete*):
#    Tiada fail yang dimuat naik boleh dipadam sampai bila-bila.
# 5. Lejar SQLite Tempatan (`scraper-data/ps2art_b2_catalog_ledger.db` < 26 MB).
# ==============================================================================

import argparse
import hashlib
import json
import mimetypes
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import quote

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import F01_scraper_config as fcfg

MYT = timezone(timedelta(hours=8))


def format_bytes(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{num_bytes} B"


def compute_file_sha256(file_path: Union[str, Path]) -> str:
    p = Path(file_path)
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_mime_type(file_path: Union[str, Path]) -> str:
    p = Path(file_path)
    ext = p.suffix.lower()
    explicit_map = {
        ".mp4": "video/mp4",
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".xml": "application/xml; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }
    if ext in explicit_map:
        return explicit_map[ext]
    guessed, _ = mimetypes.guess_type(str(p))
    return guessed or "application/octet-stream"


def encode_remote_path(remote_path: str) -> str:
    clean = remote_path.strip().lstrip("/")
    return "/".join(quote(seg, safe="") for seg in clean.split("/") if seg)


def _clean_sqlite_wal_files(db_path: Path) -> None:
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


# ==============================================================================
# LEJAR SQLITE TEMPATAN KHUSUS ARKIB B2 PS2ART (< 26 MB)
# ==============================================================================
class PS2ArtB2InventoryLedger:
    def __init__(self, db_path: Path = fcfg.PS2ART_LEDGER_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ps2art_permanent_assets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_uid TEXT NOT NULL UNIQUE,
                    game_norm_key TEXT DEFAULT '',
                    game_title TEXT DEFAULT '',
                    asset_type TEXT DEFAULT 'media',
                    b2_account_index INTEGER NOT NULL,
                    b2_bucket TEXT NOT NULL,
                    b2_file_path TEXT NOT NULL,
                    proxy_url TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    uploaded_at_iso TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ps2art_bucket_usage_cache (
                    bucket_name TEXT PRIMARY KEY,
                    account_index INTEGER NOT NULL,
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    warn_9gb_notified INTEGER NOT NULL DEFAULT 0,
                    stop_9_5gb_notified INTEGER NOT NULL DEFAULT 0,
                    last_synced_iso TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ps2art_game_key ON ps2art_permanent_assets(game_norm_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ps2art_sha256 ON ps2art_permanent_assets(sha256)")
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(self.db_path)

    def get_asset_by_sha256(self, sha256_hex: str) -> Optional[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM ps2art_permanent_assets WHERE sha256 = ? LIMIT 1",
                (sha256_hex,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def register_permanent_asset(self, meta: Dict[str, Any]) -> None:
        now_iso = datetime.now(tz=MYT).isoformat()
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO ps2art_permanent_assets (
                    asset_uid, game_norm_key, game_title, asset_type,
                    b2_account_index, b2_bucket, b2_file_path, proxy_url,
                    size_bytes, sha256, uploaded_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_uid) DO UPDATE SET
                    proxy_url = excluded.proxy_url,
                    size_bytes = excluded.size_bytes,
                    sha256 = excluded.sha256,
                    uploaded_at_iso = excluded.uploaded_at_iso
                """,
                (
                    meta["asset_uid"],
                    meta.get("game_norm_key", ""),
                    meta.get("game_title", ""),
                    meta.get("asset_type", "media"),
                    int(meta["b2_account_index"]),
                    meta["b2_bucket"],
                    meta["b2_file_path"],
                    meta["proxy_url"],
                    int(meta["size_bytes"]),
                    meta["sha256"],
                    now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        _clean_sqlite_wal_files(self.db_path)

    def update_bucket_usage(
        self,
        bucket_name: str,
        account_index: int,
        total_bytes: int,
        file_count: int,
    ) -> Tuple[bool, bool]:
        """
        Mengemas kini rekod penggunaan baldi dan mengembalikan bendera
        `(perlu_notifikasi_9gb, perlu_notifikasi_9_5gb)` supaya amaran tidak berulang.
        """
        now_iso = datetime.now(tz=MYT).isoformat()
        warn_reached = total_bytes >= fcfg.B2_WARN_BYTES_PER_ACCOUNT
        stop_reached = total_bytes >= fcfg.B2_HARD_STOP_BYTES_PER_ACCOUNT

        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            prev = conn.execute(
                "SELECT warn_9gb_notified, stop_9_5gb_notified FROM ps2art_bucket_usage_cache WHERE bucket_name = ?",
                (bucket_name,),
            ).fetchone()

            prev_warn = int(prev["warn_9gb_notified"]) if prev else 0
            prev_stop = int(prev["stop_9_5gb_notified"]) if prev else 0

            trigger_warn_alert = bool(warn_reached and prev_warn == 0)
            trigger_stop_alert = bool(stop_reached and prev_stop == 0)

            new_warn_flag = 1 if (warn_reached or prev_warn == 1) else 0
            new_stop_flag = 1 if (stop_reached or prev_stop == 1) else 0

            conn.execute(
                """
                INSERT INTO ps2art_bucket_usage_cache (
                    bucket_name, account_index, total_bytes, file_count,
                    warn_9gb_notified, stop_9_5gb_notified, last_synced_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bucket_name) DO UPDATE SET
                    account_index = excluded.account_index,
                    total_bytes = excluded.total_bytes,
                    file_count = excluded.file_count,
                    warn_9gb_notified = excluded.warn_9gb_notified,
                    stop_9_5gb_notified = excluded.stop_9_5gb_notified,
                    last_synced_iso = excluded.last_synced_iso
                """,
                (
                    bucket_name,
                    int(account_index),
                    int(total_bytes),
                    int(file_count),
                    new_warn_flag,
                    new_stop_flag,
                    now_iso,
                ),
            )
            conn.commit()
            return trigger_warn_alert, trigger_stop_alert
        finally:
            conn.close()

    def get_all_bucket_usage_map(self) -> Dict[str, Dict[str, Any]]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM ps2art_bucket_usage_cache").fetchall()
            return {str(r["bucket_name"]): dict(r) for r in rows}
        finally:
            conn.close()


# ==============================================================================
# KLIEN UTAMA STORAN KEKAL B2 SKRAPER VIA CLOUDFLARE PROXY 02
# ==============================================================================
class PS2ArtB2ProxyStorageClient:
    """
    Klien Storan Kekal Backblaze B2 untuk Katalog Game PS2 (Skraper):
    - Pengagihan purata merentasi 10+ baldi B2 (`bucket-001` .. `bucket-010+`).
    - Amaran Telegram automatik apabila baldi mencapai 9.0 GB.
    - Henti muat naik automatik pada 9.5 GB setiap baldi.
    - Arkib kekal selamanya (tiada pemadaman fail).
    """

    def __init__(
        self,
        proxy_base: str = fcfg.CF_WORKER_B2_PROXY_STORAGE_02,
        proxy_secret: str = fcfg.PS2ART_PROXY_SECRET,
    ) -> None:
        self.proxy_base = proxy_base.rstrip("/")
        self.proxy_secret = proxy_secret.strip()
        self.ledger = PS2ArtB2InventoryLedger()
        self._live_usage_synced: bool = False
        self._all_buckets_full_notified: bool = False

    def build_public_url(self, bucket_name: str, remote_path: str) -> str:
        encoded = encode_remote_path(remote_path)
        return f"{self.proxy_base}/{bucket_name}/{encoded}"

    def check_health(self) -> Tuple[bool, Dict[str, Any]]:
        """Menyemak status kesihatan Worker `ps2art-skraper-b2-proxy`."""
        t0 = time.perf_counter()
        try:
            resp = requests.get(f"{self.proxy_base}/health", timeout=15)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            if resp.status_code != 200:
                return False, {"latency_ms": latency_ms, "error": f"HTTP {resp.status_code}"}
            data = resp.json()
            data["latency_ms"] = latency_ms
            ok = (
                data.get("status") == "ok"
                and bool(data.get("proxy_secret_configured"))
                and bool(data.get("permanent_archive_mode"))
            )
            return ok, data
        except Exception as exc:
            return False, {"latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "error": str(exc)}

    def fetch_live_bucket_usage(self, bucket_identifier: Union[str, int]) -> Tuple[bool, Dict[str, Any]]:
        """Menyemak penggunaan bait semasa bagi satu baldi B2 melalui Worker `/bucket-usage`."""
        if not self.proxy_secret:
            return False, {"error": "PS2ART_PROXY_SECRET tiada dalam konfigurasi."}

        url = f"{self.proxy_base}/bucket-usage/{quote(str(bucket_identifier), safe='')}"
        try:
            resp = requests.get(
                url,
                headers={"X-PS2ART-Proxy-Key": self.proxy_secret},
                timeout=25,
            )
            if resp.status_code != 200:
                return False, {"http_status": resp.status_code, "error": resp.text[:160]}
            return True, resp.json()
        except Exception as exc:
            return False, {"error": str(exc)}

    def sync_all_buckets_usage(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        """Menyelaras saiz sebenar kesemua baldi B2 PS2ART dan menghantar amaran 9.0 GB / 9.5 GB."""
        if self._live_usage_synced and not force_refresh:
            cached = self.ledger.get_all_bucket_usage_map()
            out: List[Dict[str, Any]] = []
            for acc in fcfg.PS2ART_B2_ACCOUNTS:
                bname = acc["bucket_name"]
                c_row = cached.get(bname, {})
                t_bytes = int(c_row.get("total_bytes", 0))
                out.append({
                    "index": acc["index"],
                    "bucket_name": bname,
                    "total_bytes": t_bytes,
                    "total_gb": round(t_bytes / (1024.0**3), 4),
                    "file_count": int(c_row.get("file_count", 0)),
                    "warn_9gb": t_bytes >= fcfg.B2_WARN_BYTES_PER_ACCOUNT,
                    "hard_stop_9_5gb": t_bytes >= fcfg.B2_HARD_STOP_BYTES_PER_ACCOUNT,
                })
            return out

        synced_list: List[Dict[str, Any]] = []
        for acc in fcfg.PS2ART_B2_ACCOUNTS:
            bname = acc["bucket_name"]
            idx = int(acc["index"])
            ok, u_data = self.fetch_live_bucket_usage(bname)
            if ok:
                t_bytes = int(u_data.get("total_bytes", 0))
                f_count = int(u_data.get("file_count", 0))
                trig_warn, trig_stop = self.ledger.update_bucket_usage(bname, idx, t_bytes, f_count)
                self._dispatch_threshold_alerts(bname, idx, t_bytes, trig_warn, trig_stop)
            else:
                cached_row = self.ledger.get_all_bucket_usage_map().get(bname, {})
                t_bytes = int(cached_row.get("total_bytes", 0))
                f_count = int(cached_row.get("file_count", 0))

            synced_list.append({
                "index": idx,
                "bucket_name": bname,
                "total_bytes": t_bytes,
                "total_gb": round(t_bytes / (1024.0**3), 4),
                "file_count": f_count,
                "warn_9gb": t_bytes >= fcfg.B2_WARN_BYTES_PER_ACCOUNT,
                "hard_stop_9_5gb": t_bytes >= fcfg.B2_HARD_STOP_BYTES_PER_ACCOUNT,
            })

        self._live_usage_synced = True
        return synced_list

    def _dispatch_threshold_alerts(
        self,
        bucket_name: str,
        account_index: int,
        total_bytes: int,
        trigger_warn: bool,
        trigger_stop: bool,
    ) -> None:
        gb_used = total_bytes / (1024.0**3)
        if trigger_stop:
            msg = (
                f"Baldi *#{account_index:02d} ({bucket_name})* telah mencapai *{gb_used:.2f} GB* "
                f"(had berhenti selamat *9.50 GB*).\n"
                f"Muat naik ke baldi ini telah *DIHENTIKAN* secara automatik untuk melindungi pelan percuma 10 GB.\n"
                f"Sila tambah akaun B2 baharu (`PS2ART_B2_ACC11+`) jika baki baldi lain hampir penuh."
            )
            console.print(f"[bold red]🛑 HAD 9.5 GB DICAPAI: {bucket_name} ({gb_used:.2f} GB)[/bold red]")
            fcfg.send_ps2art_telegram_alert("HAD 9.5 GB B2 PS2ART DICAPAI (MUAT NAIK DIHENTIKAN)", msg)
        elif trigger_warn:
            msg = (
                f"Baldi *#{account_index:02d} ({bucket_name})* telah mencapai *{gb_used:.2f} GB* "
                f"(ambang amaran *9.00 GB*).\n"
                f"Baldi ini akan berhenti menerima fail apabila mencecah *9.50 GB*.\n"
                f"Cadangan: Sediakan akaun B2 tambahan dalam `.env.local` dan `PS2ART_B2_MULTI_ACCOUNTS`."
            )
            console.print(f"[bold yellow]⚠️ AMARAN 9.0 GB: {bucket_name} ({gb_used:.2f} GB)[/bold yellow]")
            fcfg.send_ps2art_telegram_alert("AMARAN KAPASITI 9.0 GB B2 PS2ART", msg)

    def select_balanced_b2_account(self, required_bytes: int) -> Optional[Dict[str, Any]]:
        """
        Memilih baldi B2 secara purata (*Least-Loaded*) merentasi kesemua 10+ akaun:
        1. Menyingkirkan baldi yang akan melebihi had keras 9.5 GB.
        2. Memilih baldi dengan jumlah bait paling rendah (dan jumlah fail terendah)
           supaya kesemua akaun B2 digunakan secara sekata.
        """
        if not fcfg.PS2ART_B2_ACCOUNTS:
            return None

        usage_list = self.sync_all_buckets_usage(force_refresh=False)
        usage_by_name = {u["bucket_name"]: u for u in usage_list}

        eligible_candidates: List[Tuple[int, int, int, Dict[str, Any]]] = []
        for acc in fcfg.PS2ART_B2_ACCOUNTS:
            bname = acc["bucket_name"]
            u_info = usage_by_name.get(bname, {"total_bytes": 0, "file_count": 0})
            curr_bytes = int(u_info.get("total_bytes", 0))
            curr_files = int(u_info.get("file_count", 0))

            if (curr_bytes + required_bytes) >= fcfg.B2_HARD_STOP_BYTES_PER_ACCOUNT:
                continue

            eligible_candidates.append((curr_bytes, curr_files, int(acc["index"]), acc))

        if not eligible_candidates:
            if not self._all_buckets_full_notified:
                self._all_buckets_full_notified = True
                fcfg.send_ps2art_telegram_alert(
                    "SEMUA BALDI B2 PS2ART MENCAPAI 9.5 GB!",
                    (
                        f"Kesemua *{len(fcfg.PS2ART_B2_ACCOUNTS)}* baldi B2 katalog PS2 telah mencapai "
                        f"had berhenti selamat *9.50 GB*.\n"
                        f"Semua muat naik baharu dihentikan serta-merta. Sila tambah akaun B2 baharu "
                        f"(`PS2ART_B2_ACC{len(fcfg.PS2ART_B2_ACCOUNTS) + 1}+`) dan kemas kini `key03`."
                    ),
                )
            return None

        # Susun mengikut jumlah bait paling sedikit -> fail paling sedikit -> indeks baldi
        eligible_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        return eligible_candidates[0][3]

    def file_exists(self, bucket_name: str, remote_path: str) -> bool:
        target_url = self.build_public_url(bucket_name, remote_path)
        try:
            resp = requests.head(target_url, timeout=12, allow_redirects=True)
            if resp.status_code == 200:
                return True
            if resp.status_code == 405:
                r_get = requests.get(target_url, stream=True, timeout=12)
                ok = r_get.status_code == 200
                r_get.close()
                return ok
        except Exception:
            pass
        return False

    def _put_stream_to_worker(
        self,
        data_source: Any,
        file_size: int,
        content_type: str,
        file_sha256: str,
        remote_path: str,
        target_account: Optional[Dict[str, Any]] = None,
        asset_meta: Optional[Dict[str, Any]] = None,
        skip_if_sha256_exists: bool = True,
    ) -> Tuple[bool, Dict[str, Any], str]:
        if not self.proxy_secret:
            return False, {}, "PS2ART_PROXY_SECRET tiada dalam konfigurasi."

        if file_size <= 0:
            return False, {}, "Fail kosong (0 bait) tidak dibenarkan."
        if file_size > fcfg.CF_WORKER_MAX_UPLOAD_BYTES:
            return (
                False,
                {},
                f"Saiz fail ({format_bytes(file_size)}) melebihi had selamat Worker (95.0 MB).",
            )

        # Elakkan muat naik pendua jika SHA-256 fail yang sama sudah kekal di B2
        if skip_if_sha256_exists:
            existing_asset = self.ledger.get_asset_by_sha256(file_sha256)
            if existing_asset:
                return (
                    True,
                    {
                        "bucket_index": existing_asset["b2_account_index"],
                        "bucket_name": existing_asset["b2_bucket"],
                        "file_path": existing_asset["b2_file_path"],
                        "size_bytes": existing_asset["size_bytes"],
                        "sha256": file_sha256,
                        "proxy_url": existing_asset["proxy_url"],
                        "deduplicated": True,
                        "latency_ms": 0.0,
                    },
                    "Fail sudah wujud dalam arkib kekal B2 (Langkau muat naik pendua).",
                )

        chosen_acc = target_account or self.select_balanced_b2_account(required_bytes=file_size)
        if not chosen_acc:
            return (
                False,
                {},
                "BERHENTI MUAT NAIK: Semua baldi B2 PS2ART telah mencapai had selamat 9.5 GB.",
            )

        bucket_name = chosen_acc["bucket_name"]
        acc_index = int(chosen_acc["index"])
        clean_remote = remote_path.strip().lstrip("/")
        upload_url = self.build_public_url(bucket_name, clean_remote)

        headers = {
            "X-PS2ART-Proxy-Key": self.proxy_secret,
            "Content-Type": content_type,
            "Content-Length": str(file_size),
        }

        t0 = time.perf_counter()
        try:
            resp = requests.put(upload_url, headers=headers, data=data_source, timeout=150)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            if resp.status_code != 200:
                return (
                    False,
                    {"http_status": resp.status_code, "latency_ms": latency_ms},
                    f"Gagal muat naik melalui Proxy 02 (HTTP {resp.status_code}): {resp.text[:180]}",
                )

            payload = resp.json()
            if not payload.get("success"):
                return False, payload, f"Worker 02 memulangkan ralat: {payload}"

            public_url = payload.get("proxy_url") or upload_url

            # Kemas kini cache saiz baldi & semak ambang amaran 9.0 GB / berhenti 9.5 GB
            cached_row = self.ledger.get_all_bucket_usage_map().get(bucket_name, {})
            new_total_bytes = int(cached_row.get("total_bytes", 0)) + file_size
            new_file_count = int(cached_row.get("file_count", 0)) + 1
            trig_warn, trig_stop = self.ledger.update_bucket_usage(
                bucket_name, acc_index, new_total_bytes, new_file_count
            )
            self._dispatch_threshold_alerts(bucket_name, acc_index, new_total_bytes, trig_warn, trig_stop)

            meta = asset_meta or {}
            asset_uid = str(meta.get("asset_uid") or f"ps2art_{file_sha256[:16]}")
            self.ledger.register_permanent_asset(
                {
                    "asset_uid": asset_uid,
                    "game_norm_key": meta.get("game_norm_key", ""),
                    "game_title": meta.get("game_title", ""),
                    "asset_type": meta.get("asset_type", "media"),
                    "b2_account_index": acc_index,
                    "b2_bucket": bucket_name,
                    "b2_file_path": clean_remote,
                    "proxy_url": public_url,
                    "size_bytes": file_size,
                    "sha256": file_sha256,
                }
            )

            result_info = {
                "bucket_index": acc_index,
                "bucket_name": bucket_name,
                "file_path": clean_remote,
                "file_id": payload.get("file_id", ""),
                "size_bytes": file_size,
                "sha256": file_sha256,
                "content_type": content_type,
                "proxy_url": public_url,
                "deduplicated": False,
                "latency_ms": latency_ms,
            }
            return True, result_info, "Muat naik kekal ke B2 PS2ART berjaya."
        except Exception as exc:
            return False, {}, f"Ralat sambungan semasa muat naik B2 Proxy 02: {exc}"

    def upload_file(
        self,
        local_file: Optional[Union[str, Path]] = None,
        remote_path: str = "",
        target_account: Optional[Dict[str, Any]] = None,
        asset_meta: Optional[Dict[str, Any]] = None,
        skip_if_sha256_exists: bool = True,
        *,
        local_path: Optional[Union[str, Path]] = None,
        file_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[bool, Dict[str, Any], str]:
        """Memuat naik fail aset Skraper tempatan secara kekal ke B2 melalui Proxy 02."""
        raw_src = local_file if local_file is not None else (local_path if local_path is not None else file_path)
        if raw_src is None:
            return False, {}, "Tiada laluan fail tempatan dibekalkan."

        src_path = Path(raw_src)
        if not src_path.exists() or not src_path.is_file():
            return False, {}, f"Fail tempatan tidak ditemui: {src_path}"

        dest_remote = remote_path.strip() or f"skraper_assets/{src_path.name}"
        file_size = src_path.stat().st_size
        content_type = detect_mime_type(src_path)
        file_sha256 = compute_file_sha256(src_path)

        with open(src_path, "rb") as f_stream:
            return self._put_stream_to_worker(
                data_source=f_stream,
                file_size=file_size,
                content_type=content_type,
                file_sha256=file_sha256,
                remote_path=dest_remote,
                target_account=target_account,
                asset_meta=asset_meta,
                skip_if_sha256_exists=skip_if_sha256_exists,
            )

    def upload_bytes(
        self,
        data: bytes,
        remote_path: str,
        content_type: str = "application/octet-stream",
        target_account: Optional[Dict[str, Any]] = None,
        asset_meta: Optional[Dict[str, Any]] = None,
        skip_if_sha256_exists: bool = True,
    ) -> Tuple[bool, Dict[str, Any], str]:
        if not isinstance(data, (bytes, bytearray)):
            return False, {}, "Data mestilah dalam format bytes."
        raw_bytes = bytes(data)
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        return self._put_stream_to_worker(
            data_source=raw_bytes,
            file_size=len(raw_bytes),
            content_type=content_type,
            file_sha256=sha256_hex,
            remote_path=remote_path,
            target_account=target_account,
            asset_meta=asset_meta,
            skip_if_sha256_exists=skip_if_sha256_exists,
        )

    def download_file(
        self,
        bucket_name: str,
        remote_path: str,
        local_dest: Union[str, Path],
    ) -> Tuple[bool, int, str]:
        """Memuat turun aset PS2 dari B2 melalui Edge Cache Cloudflare Worker 02 (GET)."""
        dest_path = Path(local_dest)
        download_url = self.build_public_url(bucket_name, remote_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            with requests.get(download_url, stream=True, timeout=120) as resp:
                if resp.status_code != 200:
                    return False, 0, f"Gagal muat turun (HTTP {resp.status_code})"

                total_written = 0
                with open(dest_path, "wb") as out_f:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            out_f.write(chunk)
                            total_written += len(chunk)

            return True, total_written, "Muat turun aset PS2 selesai."
        except Exception as exc:
            return False, 0, f"Ralat muat turun B2 Proxy 02: {exc}"

    def delete_file(self, bucket_name: str, remote_path: str) -> Tuple[bool, str]:
        """Dilumpuhkan sepenuhnya kerana PS2ART adalah arkib kekal tanpa pemadaman."""
        return (
            False,
            f"DITOLAK (Arkib Kekal): Pemadaman fail '{remote_path}' di '{bucket_name}' tidak dibenarkan.",
        )


# Singleton Instance utama untuk diimport oleh semua modul F03..Fxx
ps2art_b2_proxy = PS2ArtB2ProxyStorageClient()


# ==============================================================================
# DIAGNOSTIK KENDIRI (TANPA MENCEMARKAN BALDI KEKAL)
# ==============================================================================
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="F02: Diagnostik Klien Storan Kekal B2 PS2ART")
    parser.add_argument(
        "--probe-upload",
        action="store_true",
        help="Uji muat naik sebenar 1 fail kecil (Nota: fail kekal tidak dipadam).",
    )
    args = parser.parse_args()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PS2ART B2 PROXY CLIENT AUDIT (F02)[/bold cyan]\n"
            f"[dim]Endpoint: {ps2art_b2_proxy.proxy_base} | Polisi: Arkib Kekal (Amaran 9.0GB / Henti 9.5GB)[/dim]",
            border_style="cyan",
        )
    )

    health_ok, health_info = ps2art_b2_proxy.check_health()
    if not health_ok:
        console.print(f"[bold red]❌ Worker 02 tidak sedia: {health_info}[/bold red]")
        sys.exit(1)

    usage_rows = ps2art_b2_proxy.sync_all_buckets_usage(force_refresh=True)
    next_acc = ps2art_b2_proxy.select_balanced_b2_account(required_bytes=1024)

    # Sahkan polisi Zero-Delete (DELETE mesti dipulangkan HTTP 403)
    del_resp = requests.delete(f"{ps2art_b2_proxy.proxy_base}/bucket-001-ps2art-bot-din/test.txt", timeout=15)
    zero_delete_enforced = del_resp.status_code == 403

    tbl = Table(title="Status Langsung 10 Baldi Kekal B2 (Proxy 02)", box=box.ROUNDED, header_style="bold green")
    tbl.add_column("Indeks", style="bold white", justify="center")
    tbl.add_column("Nama Baldi B2", style="cyan")
    tbl.add_column("Bil. Fail", justify="right")
    tbl.add_column("Saiz Diguna", justify="right", style="yellow")
    tbl.add_column("Had Amaran / Henti", justify="center")
    tbl.add_column("Status Kapasiti", justify="center")

    for u in usage_rows:
        if u["hard_stop_9_5gb"]:
            st_lbl = "[bold red]PENUH (>=9.5GB)[/bold red]"
        elif u["warn_9gb"]:
            st_lbl = "[bold yellow]AMARAN (>=9.0GB)[/bold yellow]"
        else:
            st_lbl = "[bold green]TERSEDIA[/bold green]"

        tbl.add_row(
            f"#{u['index']:02d}",
            u["bucket_name"],
            str(u["file_count"]),
            f"{u['total_gb']:.4f} GB",
            "9.0 GB / 9.5 GB",
            st_lbl,
        )
    console.print(tbl)

    console.print(
        Panel(
            f"• [bold]Health Worker 02:[/bold] OK ({health_info.get('buckets_loaded')} baldi | {health_info.get('latency_ms')} ms)\n"
            f"• [bold]Polisi Zero-Delete (HTTP 403):[/bold] {'AKTIF & DILINDUNGI' if zero_delete_enforced else 'PERLU SEMAKAN'}\n"
            f"• [bold]Baldi Seterusnya (Agihan Purata):[/bold] {next_acc['bucket_name'] if next_acc else 'TIADA (SEMUA PENUH)'}",
            title="Ringkasan Pengesahan F02",
            border_style="green",
        )
    )

    if args.probe_upload:
        probe_bytes = f"PS2ART PERMANENT ARCHIVE PROBE @ {datetime.now(tz=MYT).isoformat()}".encode("utf-8")
        up_ok, up_info, up_msg = ps2art_b2_proxy.upload_bytes(
            data=probe_bytes,
            remote_path="_system_check/f02_probe.txt",
            content_type="text/plain; charset=utf-8",
            asset_meta={"asset_uid": "f02_system_probe", "game_title": "SYSTEM_CHECK", "asset_type": "probe"},
        )
        console.print(f"[cyan]Keputusan Ujian Muat Naik:[/cyan] ok={up_ok} | {up_msg} | {up_info}")