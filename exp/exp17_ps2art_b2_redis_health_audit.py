#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - AUDIT KESIHATAN B2, REDIS & SQLITE (EXP17)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp17_ps2art_b2_redis_health_audit.py
#
# FUNGSI UTAMA:
# 1. Menguji sambungan & kesihatan Cloudflare Worker Proxy 02.
# 2. Menyemak status, jumlah fail, ruang terpakai (GB/MB), baki had selamat
#    9.5 GB, dan sebarang ralat API bagi kesemua 10 baldi Backblaze B2 (`F02`).
# 3. Menguji operasi baca/tulis/padam (`SET` / `GET` / `DEL`) serta kependaman
#    (ms) pada kesemua 10 shard Upstash Redis (`F03`) satu per satu.
# 4. Mengaudit `data/ps2_skraper_catalog.db` untuk mengesan rekod tidak lengkap
#    (`PARTIAL`, `NO_MEDIA`, atau `box2d/screenshot/video_uploaded = 0`) serta
#    mengesahkan kesegerakan kunci dengan Redis dan status HTTP 200 URL proksi.
# 5. Memaparkan semua ralat yang dikesan dalam panel merah terperinci di terminal
#    dan menyimpan laporan JSON ringan di `scraper-data/temp/exp17_health_audit.json`.
# ==============================================================================

import argparse
import importlib.util
import json
import sqlite3
import sys
import time
import zlib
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
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"


def _load_module(mod_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


fcfg = _load_module("F01_scraper_config", ENGINE_F_DIR / "F01_scraper_config.py")
f02 = _load_module("F02_scraper_b2_proxy_client", ENGINE_F_DIR / "F02_scraper_b2_proxy_client.py")
f03 = _load_module("F03_scraper_redis_sharded", ENGINE_F_DIR / "F03_scraper_redis_sharded.py")

ps2art_b2_proxy = f02.ps2art_b2_proxy
ps2art_redis = f03.ps2art_redis
format_bytes = f02.format_bytes

MYT = timezone(timedelta(hours=8))
SKRAPER_DB_PATH: Path = fcfg.DATA_DIR / "ps2_skraper_catalog.db"
REPORT_JSON_PATH: Path = fcfg.SCRAPER_TEMP_DIR / "exp17_health_audit.json"


# ==============================================================================
# 1. SEMAKAN KESIHATAN CLOUDFLARE WORKER PROXY 02 & 10 BALDI BACKBLAZE B2
# ==============================================================================
def audit_b2_proxy_and_buckets(errors_log: List[Dict[str, str]]) -> Dict[str, Any]:
    console.rule("[bold cyan]1. Audit Cloudflare Worker Proxy 02 & 10 Baldi Backblaze B2[/bold cyan]")

    t0 = time.perf_counter()
    h_ok, h_info = ps2art_b2_proxy.check_health()
    proxy_ms = round((time.perf_counter() - t0) * 1000, 1)

    if not h_ok:
        errors_log.append(
            {
                "component": "Cloudflare Worker Proxy 02",
                "target": str(getattr(fcfg, "CF_WORKER_B2_PROXY_STORAGE_02", "PROXY_02")),
                "error": str(h_info),
            }
        )

    raw_sync = ps2art_b2_proxy.sync_all_buckets_usage(force_refresh=True)
    accounts_list: List[Dict[str, Any]] = []

    if isinstance(raw_sync, list):
        accounts_list = raw_sync
    elif isinstance(raw_sync, dict):
        accounts_list = list(raw_sync.values())
    else:
        for attr_name in ("accounts", "b2_accounts", "_accounts"):
            cand = getattr(ps2art_b2_proxy, attr_name, None)
            if isinstance(cand, list):
                accounts_list = cand
                break

    b2_table = Table(
        title=f"Status 10 Baldi Backblaze B2 (Proxy Health: {'OK' if h_ok else 'RALAT'} | {proxy_ms} ms)",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    b2_table.add_column("Indeks", justify="center", style="bold white")
    b2_table.add_column("Nama Baldi B2", style="white")
    b2_table.add_column("Bil. Fail", justify="right", style="cyan")
    b2_table.add_column("Saiz Terpakai", justify="right", style="yellow")
    b2_table.add_column("Had Selamat", justify="right", style="dim")
    b2_table.add_column("Status Kesihatan", justify="center")

    total_b2_bytes = 0
    total_b2_files = 0
    healthy_buckets = 0

    for idx, acc in enumerate(accounts_list, start=1):
        b_idx = int(acc.get("index") or idx)
        b_name = str(acc.get("bucket_name") or f"bucket-{b_idx:03d}")
        used_bytes = int(acc.get("used_bytes") or acc.get("bytes_used") or 0)
        file_cnt = int(acc.get("file_count") or acc.get("files_count") or 0)
        err_msg = str(acc.get("error") or acc.get("last_error") or "").strip()
        is_ok = bool(acc.get("ok", True)) and not err_msg

        total_b2_bytes += used_bytes
        total_b2_files += file_cnt
        used_gb = used_bytes / (1024 ** 3)

        if not is_ok:
            status_badge = "[bold red]RALAT API[/bold red]"
            errors_log.append(
                {
                    "component": "Backblaze B2 Bucket",
                    "target": f"#{b_idx:02d} ({b_name})",
                    "error": err_msg or "Gagal menyegerak statistik baldi B2",
                }
            )
        elif used_gb >= 9.5:
            status_badge = "[bold red]PENUH (>=9.5GB)[/bold red]"
            errors_log.append(
                {
                    "component": "Backblaze B2 Quota",
                    "target": f"#{b_idx:02d} ({b_name})",
                    "error": f"Mencapai had selamat 9.5 GB ({used_gb:.2f} GB)",
                }
            )
        elif used_gb >= 8.5:
            healthy_buckets += 1
            status_badge = "[bold yellow]AMARAN (>=8.5GB)[/bold yellow]"
        else:
            healthy_buckets += 1
            status_badge = "[bold green]SIHAT[/bold green]"

        b2_table.add_row(
            f"#{b_idx:02d}",
            b_name,
            f"{file_cnt:,}",
            f"{format_bytes(used_bytes)} ({used_gb:.2f} GB)",
            "9.50 GB",
            status_badge,
        )

    console.print(b2_table)
    return {
        "proxy_ok": h_ok,
        "proxy_latency_ms": proxy_ms,
        "proxy_info": str(h_info),
        "buckets_total": len(accounts_list),
        "buckets_healthy": healthy_buckets,
        "total_b2_files": total_b2_files,
        "total_b2_bytes": total_b2_bytes,
        "total_b2_human": format_bytes(total_b2_bytes),
    }


# ==============================================================================
# 2. SEMAKAN KESIHATAN SEMUA 10 SHARD UPSTASH REDIS (`F03`)
# ==============================================================================
def _find_probe_key_for_shard(target_shard_idx: int, total_shards: int) -> str:
    for n in range(1, 5000):
        cand = f"health_probe:shard_{target_shard_idx:02d}:k{n}"
        full_key = f"{getattr(fcfg, 'PS2ART_REDIS_PREFIX', 'ps2art')}:kv:{cand}"
        if (zlib.crc32(full_key.encode("utf-8")) % total_shards) == target_shard_idx:
            return cand
    return f"health_probe:shard_{target_shard_idx:02d}"


def audit_all_redis_shards(errors_log: List[Dict[str, str]]) -> Dict[str, Any]:
    console.rule("[bold cyan]2. Audit Kesihatan 10 Shard Upstash Redis (SET / GET / DEL)[/bold cyan]")

    shards_raw: List[Any] = []
    for attr in ("shards", "clients", "accounts", "_shards"):
        val = getattr(ps2art_redis, attr, None)
        if isinstance(val, list) and val:
            shards_raw = val
            break

    total_shards = len(shards_raw) if shards_raw else 10

    redis_table = Table(
        title=f"Ujian Baca/Tulis Masa Nyata {total_shards} Shard Upstash Redis",
        box=box.ROUNDED,
        header_style="bold magenta",
    )
    redis_table.add_column("Shard", justify="center", style="bold white")
    redis_table.add_column("Endpoint / Nama Akaun", style="white")
    redis_table.add_column("Kependaman", justify="right", style="cyan")
    redis_table.add_column("Ujian SET/GET", justify="center")
    redis_table.add_column("Status", justify="center")

    healthy_shards = 0
    shard_reports: List[Dict[str, Any]] = []

    for idx in range(total_shards):
        shard_obj = shards_raw[idx] if idx < len(shards_raw) else {}
        label = (
            shard_obj.get("name")
            or shard_obj.get("url")
            or shard_obj.get("rest_url")
            or f"Redis-Shard-{idx + 1:02d}"
            if isinstance(shard_obj, dict)
            else f"Redis-Shard-{idx + 1:02d}"
        )
        label_str = str(label).replace("https://", "")[:42]

        probe_subkey = _find_probe_key_for_shard(idx, total_shards)
        probe_payload = {"ts": int(time.time()), "shard": idx + 1}

        t0 = time.perf_counter()
        try:
            set_ok = bool(ps2art_redis.set_json(probe_subkey, probe_payload, ttl_seconds=60))
            got_val = ps2art_redis.get_json(probe_subkey) if set_ok else None
            if hasattr(ps2art_redis, "delete_key"):
                ps2art_redis.delete_key(probe_subkey)
            lat_ms = round((time.perf_counter() - t0) * 1000, 1)

            if set_ok and isinstance(got_val, dict) and got_val.get("shard") == (idx + 1):
                healthy_shards += 1
                redis_table.add_row(
                    f"#{idx + 1:02d}",
                    label_str,
                    f"{lat_ms} ms",
                    "PASS",
                    "[bold green]SIHAT[/bold green]",
                )
                shard_reports.append({"shard": idx + 1, "ok": True, "latency_ms": lat_ms})
            else:
                err_txt = f"SET={set_ok}, GET={got_val}"
                errors_log.append(
                    {
                        "component": "Upstash Redis Shard",
                        "target": f"Shard #{idx + 1:02d} ({label_str})",
                        "error": f"Gagal pengesahan tulis/baca: {err_txt}",
                    }
                )
                redis_table.add_row(
                    f"#{idx + 1:02d}",
                    label_str,
                    f"{lat_ms} ms",
                    "FAIL",
                    "[bold red]RALAT[/bold red]",
                )
                shard_reports.append({"shard": idx + 1, "ok": False, "error": err_txt})
        except Exception as exc:
            lat_ms = round((time.perf_counter() - t0) * 1000, 1)
            errors_log.append(
                {
                    "component": "Upstash Redis Shard",
                    "target": f"Shard #{idx + 1:02d} ({label_str})",
                    "error": str(exc),
                }
            )
            redis_table.add_row(
                f"#{idx + 1:02d}",
                label_str,
                f"{lat_ms} ms",
                "ERROR",
                "[bold red]TERPUTUS[/bold red]",
            )
            shard_reports.append({"shard": idx + 1, "ok": False, "error": str(exc)})

    console.print(redis_table)
    return {
        "shards_total": total_shards,
        "shards_healthy": healthy_shards,
        "details": shard_reports,
    }


# ==============================================================================
# 3. AUDIT PANGKALAN DATA SQLITE (`ps2_skraper_catalog.db`), REDIS SYNC & URL PROKSI
# ==============================================================================
def audit_sqlite_and_sync(
    errors_log: List[Dict[str, str]],
    verify_http_samples: int = 5,
) -> Dict[str, Any]:
    console.rule("[bold cyan]3. Audit Pangkalan Data SQLite & Kesegerakan B2/Redis[/bold cyan]")

    if not SKRAPER_DB_PATH.exists():
        msg = f"Fail pangkalan data tidak ditemui di {SKRAPER_DB_PATH}"
        errors_log.append({"component": "SQLite Catalog DB", "target": str(SKRAPER_DB_PATH), "error": msg})
        return {"exists": False}

    conn = sqlite3.connect(str(SKRAPER_DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        total_rows = conn.execute("SELECT COUNT(*) FROM skraper_games").fetchone()[0]
        ready_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY'").fetchone()[0]
        partial_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'PARTIAL'").fetchone()[0]
        nomedia_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'NO_MEDIA'").fetchone()[0]
        notfound_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'NOT_FOUND'").fetchone()[0]
        posted_rows = conn.execute("SELECT COUNT(*) FROM skraper_games WHERE fb_post_status = 'POSTED'").fetchone()[0]
        unposted_rows = conn.execute(
            "SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY' AND fb_post_status = 'UNPOSTED'"
        ).fetchone()[0]

        incomplete_games = [
            dict(r)
            for r in conn.execute(
                """
                SELECT game_uid, title, batch_folder, catalog_status,
                       box2d_uploaded, screenshot_uploaded, video_uploaded
                FROM skraper_games
                WHERE catalog_status != 'NOT_FOUND'
                  AND (
                      catalog_status != 'READY'
                      OR box2d_uploaded = 0
                      OR screenshot_uploaded = 0
                      OR video_uploaded = 0
                  )
                ORDER BY batch_folder ASC, title ASC
                """
            ).fetchall()
        ]

        sample_ready = [
            dict(r)
            for r in conn.execute(
                """
                SELECT game_uid, title, box2d_proxy_url, screenshot_proxy_url, video_proxy_url
                FROM skraper_games
                WHERE catalog_status = 'READY'
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (verify_http_samples,),
            ).fetchall()
        ]
    finally:
        conn.close()

    # Semak kesegerakan Redis & HTTP HEAD bagi sampel game READY
    redis_missing_count = 0
    http_ok_count = 0
    for s in sample_ready:
        uid = str(s["game_uid"])
        r_doc = ps2art_redis.get_json(f"catalog:game:{uid}")
        if not r_doc:
            redis_missing_count += 1
            errors_log.append(
                {
                    "component": "Redis Catalog Sync",
                    "target": f"catalog:game:{uid} ({s['title']})",
                    "error": "Rekod READY dalam SQLite tetapi tiada kunci dalam Redis!",
                }
            )

        test_url = str(s.get("box2d_proxy_url") or "").strip()
        if test_url:
            try:
                resp = requests.head(test_url, timeout=15, allow_redirects=True)
                if resp.status_code == 200:
                    http_ok_count += 1
                else:
                    errors_log.append(
                        {
                            "component": "B2 Proxy HTTP Check",
                            "target": f"{s['title']} ({test_url})",
                            "error": f"HTTP {resp.status_code} diterima daripada Cloudflare Worker",
                        }
                    )
            except Exception as exc:
                errors_log.append(
                    {
                        "component": "B2 Proxy HTTP Check",
                        "target": f"{s['title']}",
                        "error": str(exc),
                    }
                )

    db_tbl = Table(title="Statistik Katalog SQLite (data/ps2_skraper_catalog.db)", box=box.ROUNDED, header_style="bold green")
    db_tbl.add_column("Kategori Rekod", style="bold white")
    db_tbl.add_column("Jumlah", justify="right", style="cyan")
    db_tbl.add_row("Jumlah Keseluruhan Rekod", f"{total_rows:,}")
    db_tbl.add_row("Sedia Disiarkan (READY)", f"[bold green]{ready_rows:,}[/bold green]")
    db_tbl.add_row("Belum Disiarkan (UNPOSTED)", f"{unposted_rows:,}")
    db_tbl.add_row("Sudah Disiarkan ke FB (POSTED)", f"{posted_rows:,}")
    db_tbl.add_row("Belum Lengkap (PARTIAL / Media Tertinggal)", f"[bold yellow]{partial_rows:,}[/bold yellow]")
    db_tbl.add_row("Tiada Media (NO_MEDIA)", f"{nomedia_rows:,}")
    db_tbl.add_row("Tiada di ScreenScraper (NOT_FOUND)", f"{notfound_rows:,}")
    db_tbl.add_row("Semakan Sampel URL Proksi B2 (HTTP 200)", f"{http_ok_count}/{len(sample_ready)} lulus")
    console.print(db_tbl)

    if incomplete_games:
        inc_tbl = Table(
            title="Senarai Game Belum Lengkap Upload (Akan Dimuat Naik Semula Bila F05 Dijalankan)",
            box=box.SIMPLE_HEAVY,
            header_style="bold yellow",
        )
        inc_tbl.add_column("Batch", style="cyan")
        inc_tbl.add_column("Tajuk Game", style="white")
        inc_tbl.add_column("Status", style="yellow")
        inc_tbl.add_column("Box2D", justify="center")
        inc_tbl.add_column("Screen", justify="center")
        inc_tbl.add_column("Video", justify="center")

        for g in incomplete_games[:30]:
            b_mark = "[green]1[/green]" if int(g["box2d_uploaded"]) == 1 else "[bold red]0 (BELUM)[/bold red]"
            s_mark = "[green]1[/green]" if int(g["screenshot_uploaded"]) == 1 else "[bold red]0 (BELUM)[/bold red]"
            v_mark = "[green]1[/green]" if int(g["video_uploaded"]) == 1 else "[bold red]0 (BELUM)[/bold red]"
            inc_tbl.add_row(
                str(g["batch_folder"]),
                str(g["title"]),
                str(g["catalog_status"]),
                b_mark,
                s_mark,
                v_mark,
            )
        console.print(inc_tbl)

    return {
        "exists": True,
        "total_rows": total_rows,
        "ready_rows": ready_rows,
        "partial_rows": partial_rows,
        "incomplete_count": len(incomplete_games),
        "incomplete_titles": [g["title"] for g in incomplete_games],
        "http_samples_passed": f"{http_ok_count}/{len(sample_ready)}",
        "redis_missing_samples": redis_missing_count,
    }


# ==============================================================================
# 4. ORKESTRATOR UTAMA CLI (`EXP17`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="EXP17: Audit Kesihatan 10 Baldi B2, 10 Shard Redis & SQLite Catalog"
    )
    parser.add_argument(
        "--http-samples",
        type=int,
        default=5,
        help="Bilangan sampel URL proksi B2 untuk diuji dengan HTTP HEAD (lalai: 5).",
    )
    args = parser.parse_args()

    t_start = time.time()
    errors_log: List[Dict[str, str]] = []

    console.print(
        Panel.fit(
            "[bold cyan]EXP17 :: PEMERIKSAAN KESIHATAN MENYELURUH B2, REDIS & SQLITE[/bold cyan]\n"
            f"[dim]Masa Semakan: {datetime.now(tz=MYT).strftime('%Y-%m-%d %H:%M:%S MYT')}[/dim]",
            border_style="cyan",
        )
    )

    b2_summary = audit_b2_proxy_and_buckets(errors_log)
    redis_summary = audit_all_redis_shards(errors_log)
    db_summary = audit_sqlite_and_sync(errors_log, verify_http_samples=args.http_samples)

    elapsed = round(time.time() - t_start, 2)

    REPORT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON_PATH.write_text(
        json.dumps(
            {
                "checked_at_myt": datetime.now(tz=MYT).isoformat(),
                "elapsed_sec": elapsed,
                "errors_count": len(errors_log),
                "errors": errors_log,
                "b2": b2_summary,
                "redis": redis_summary,
                "sqlite": db_summary,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    console.rule("[bold white]Rumusan Akhir Audit EXP17[/bold white]")
    if errors_log:
        err_tbl = Table(title=f"Dikesan {len(errors_log)} Ralat / Amaran Sistem", box=box.ROUNDED, header_style="bold red")
        err_tbl.add_column("Komponen", style="bold yellow")
        err_tbl.add_column("Sasaran", style="white")
        err_tbl.add_column("Butiran Ralat", style="red")
        for err in errors_log:
            err_tbl.add_row(err["component"], err["target"], err["error"])
        console.print(err_tbl)
    else:
        console.print(
            Panel(
                "[bold green]✅ SEMUA SISTEM SIHAT 100% — TIADA SEBARANG RALAT B2, REDIS ATAU PROXY DIKESAN![/bold green]\n"
                f"• B2 Buckets Sihat: {b2_summary['buckets_healthy']}/{b2_summary['buckets_total']} "
                f"({b2_summary['total_b2_human']} | {b2_summary['total_b2_files']:,} fail)\n"
                f"• Redis Shards Sihat: {redis_summary['shards_healthy']}/{redis_summary['shards_total']}\n"
                f"• Masa Audit: {elapsed} saat | Laporan: {REPORT_JSON_PATH}",
                border_style="green",
            )
        )


if __name__ == "__main__":
    main()