#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENJANA FAIL DUMMY .ISO 0KB UNTUK SKRAPER
# LOKASI: /home/braderdin/ps2-retro-nostalgia/scraper-data/generate_dummy_ps2_isos.py
#
# FUNGSI (JALANKAN SEKALI SAHAJA):
# 1. Membaca kesemua 4,472 rekod game daripada:
#    `/home/braderdin/ps2-retro-nostalgia/scraper-data/ps2_games_master_catalog.db`
# 2. Menyusun mengikut keutamaan wilayah: USA -> Europe -> Japan (A-Z).
# 3. Memecahkan fail kepada folder berasingan dengan had maksimum 200 fail
#    setiap folder di dalam:
#    `/home/braderdin/ps2-retro-nostalgia/scraper-data/dummy-ps2-iso/`
#    - batch_001_USA .. batch_010_USA (1,812 fail)
#    - batch_011_Europe .. batch_014_Europe (771 fail)
#    - batch_015_Japan .. batch_024_Japan (1,889 fail)
# 4. Mencipta fail kosong 0 KB (0 bait) yang serasi dengan sistem fail Windows
#    supaya SkraperUI.exe dapat memuat turun Box Art, Screenshot, Video Gameplay,
#    & gamelist.xml tanpa memerlukan fail ISO sebenar.
# ==============================================================================

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

console = Console()

MYT = timezone(timedelta(hours=8))

SCRAPER_DATA_DIR = Path(__file__).resolve().parent
CATALOG_DB_PATH = SCRAPER_DATA_DIR / "ps2_games_master_catalog.db"
DUMMY_ISO_ROOT = SCRAPER_DATA_DIR / "dummy-ps2-iso"
MANIFEST_JSON_PATH = DUMMY_ISO_ROOT / "dummy_iso_batches_manifest.json"

FILES_PER_FOLDER = 200

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def sanitize_windows_iso_filename(raw_name: str, fallback_id: int) -> str:
    """Memastikan nama fail .iso sah 100% apabila dibaca oleh SkraperUI.exe di Windows."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", raw_name).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean.lower().endswith(".iso"):
        clean = f"{clean}.iso"

    stem = clean[:-4].strip(" .")
    if not stem:
        stem = f"PS2_Game_{fallback_id:04d}"
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_PS2"

    return f"{stem}.iso"


def load_games_ordered_by_region(db_path: Path) -> List[Dict[str, Any]]:
    if not db_path.exists():
        raise FileNotFoundError(f"Pangkalan data katalog tidak ditemui di: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, norm_key, title, selected_region, skraper_iso_filename
            FROM ps2_games_catalog
            ORDER BY
                CASE selected_region
                    WHEN 'USA' THEN 1
                    WHEN 'Europe' THEN 2
                    WHEN 'Japan' THEN 3
                    ELSE 4
                END ASC,
                LOWER(title) ASC,
                id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_catalog_batch_tracking(db_path: Path, updates: List[Tuple[str, int]]) -> None:
    """Merekodkan lokasi folder batch setiap game ke dalam ps2_games_master_catalog.db."""
    conn = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(ps2_games_catalog)").fetchall()]
        if "dummy_batch_folder" not in cols:
            conn.execute("ALTER TABLE ps2_games_catalog ADD COLUMN dummy_batch_folder TEXT DEFAULT ''")

        conn.executemany(
            """
            UPDATE ps2_games_catalog
            SET dummy_batch_folder = ?,
                skraper_status = CASE
                    WHEN skraper_status = 'PENDING' THEN 'DUMMY_ISO_READY'
                    ELSE skraper_status
                END
            WHERE id = ?
            """,
            updates,
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def main() -> None:
    t0 = time.time()
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PENJANA DUMMY .ISO 0KB (200 FAIL / FOLDER)[/bold cyan]\n"
            f"[dim]Sumber DB: {CATALOG_DB_PATH}\nOutput   : {DUMMY_ISO_ROOT}[/dim]",
            border_style="cyan",
        )
    )

    all_games = load_games_ordered_by_region(CATALOG_DB_PATH)
    if not all_games:
        console.print("[bold red]❌ Tiada rekod game ditemui dalam ps2_games_master_catalog.db![/bold red]")
        return

    DUMMY_ISO_ROOT.mkdir(parents=True, exist_ok=True)

    # Kumpulkan game mengikut wilayah (USA -> Europe -> Japan) dan pecahkan 200 fail/folder
    region_order = ["USA", "Europe", "Japan"]
    grouped_by_region: Dict[str, List[Dict[str, Any]]] = {r: [] for r in region_order}
    for g in all_games:
        reg = str(g.get("selected_region") or "USA")
        grouped_by_region.setdefault(reg, []).append(g)

    batch_plan: List[Tuple[str, str, List[Dict[str, Any]]]] = []
    batch_counter = 1
    for reg in region_order:
        reg_games = grouped_by_region.get(reg, [])
        for start_i in range(0, len(reg_games), FILES_PER_FOLDER):
            chunk = reg_games[start_i : start_i + FILES_PER_FOLDER]
            folder_name = f"batch_{batch_counter:03d}_{reg}"
            batch_plan.append((folder_name, reg, chunk))
            batch_counter += 1

    db_updates: List[Tuple[str, int]] = []
    manifest_batches: List[Dict[str, Any]] = []
    total_created = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Menjana fail dummy .iso (0 KB)...", total=len(all_games))

        for folder_name, reg, chunk in batch_plan:
            folder_path = DUMMY_ISO_ROOT / folder_name
            folder_path.mkdir(parents=True, exist_ok=True)
            progress.update(task, description=f"Menulis {folder_name} ({len(chunk)} fail)...")

            seen_names_in_folder = set()
            for game in chunk:
                gid = int(game["id"])
                safe_iso = sanitize_windows_iso_filename(str(game["skraper_iso_filename"]), gid)

                if safe_iso.lower() in seen_names_in_folder:
                    safe_iso = f"{safe_iso[:-4]}_{gid}.iso"
                seen_names_in_folder.add(safe_iso.lower())

                target_iso_file = folder_path / safe_iso
                target_iso_file.write_bytes(b"")  # Fail kosong 0 KB (0 bait)

                db_updates.append((folder_name, gid))
                total_created += 1
                progress.advance(task)

            manifest_batches.append(
                {
                    "folder_name": folder_name,
                    "region": reg,
                    "file_count": len(chunk),
                    "first_game": chunk[0]["title"] if chunk else "",
                    "last_game": chunk[-1]["title"] if chunk else "",
                }
            )

    update_catalog_batch_tracking(CATALOG_DB_PATH, db_updates)

    manifest_payload = {
        "generated_at_myt": datetime.now(tz=MYT).isoformat(),
        "total_dummy_iso_files": total_created,
        "total_folders": len(batch_plan),
        "max_files_per_folder": FILES_PER_FOLDER,
        "dummy_iso_root_wsl": str(DUMMY_ISO_ROOT),
        "dummy_iso_root_windows_unc": r"\\wsl.localhost\Ubuntu\home\braderdin\ps2-retro-nostalgia\scraper-data\dummy-ps2-iso",
        "batches": manifest_batches,
    }
    MANIFEST_JSON_PATH.write_text(json.dumps(manifest_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    elapsed = round(time.time() - t0, 2)

    tbl = Table(title="Senarai Folder Batch Dummy .ISO (200 Fail / Folder)", box=box.ROUNDED, header_style="bold green")
    tbl.add_column("Nama Folder", style="bold cyan")
    tbl.add_column("Wilayah", justify="center", style="yellow")
    tbl.add_column("Bil. Fail", justify="right", style="bold white")
    tbl.add_column("Judul Pertama  ➔  Judul Terakhir", style="dim")

    for b in manifest_batches:
        span_txt = f"{b['first_game'][:28]}  ➔  {b['last_game'][:28]}"
        tbl.add_row(b["folder_name"], b["region"], str(b["file_count"]), span_txt)
    console.print(tbl)

    console.print(
        Panel(
            f"• [bold green]Jumlah Fail Dummy .ISO Dijana:[/bold green] {total_created:,} fail (0 KB setiap satu, jumlah storan 0 MB)\n"
            f"• [bold green]Jumlah Folder Batch:[/bold green] {len(batch_plan)} folder (maksimum {FILES_PER_FOLDER} fail/folder)\n"
            f"• [bold cyan]Laluan Windows UNC (Untuk SkraperUI.exe):[/bold cyan]\n"
            f"  [bold white]\\\\wsl.localhost\\Ubuntu\\home\\braderdin\\ps2-retro-nostalgia\\scraper-data\\dummy-ps2-iso[/bold white]\n"
            f"• [bold]Masa Siap:[/bold] {elapsed} saat",
            title="Selesai Dijana — Sedia untuk Skraper.net",
            border_style="green",
        )
    )


if __name__ == "__main__":
    main()