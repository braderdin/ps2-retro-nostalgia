#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 08: UJIAN TELETHON FAIL DUMMY 1.9 GB
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp08_telethon_dummy_test.py
# FUNGSI: Menguji X10_telegram_config.py & Z10_telethon_media_sender.py dengan
#         menjana fail dummy bersaiz 1.9 GiB (2,040,109,465 bait) dan memuat
#         naiknya ke Telegram Channel melalui Telethon MTProto berserta log masa
#         nyata dan paparan ralat lengkap di terminal.
# ==============================================================================

import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_LIVE_ENGINE_01_DIR = _PROJECT_ROOT / "live-engine-01"
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

for _p in (str(_MULTIMODAL_DIR), str(_LIVE_ENGINE_01_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import argparse
from datetime import datetime
import json
import shutil
import time
import traceback

from rich.console import Console
from rich.panel import Panel

from X10_telegram_config import tg_config
from Z10_telethon_media_sender import z10_telethon_sender

console = Console()

OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp08_telethon_test"
DEFAULT_SIZE_GIB: float = 1.9  # 1.9 GiB = 2,040,109,465 bait (~1,945.6 MiB < had 2,000 MiB Telegram)


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def create_dummy_file(target_path: Path, size_gib: float) -> dict:
    """Membina fail dummy bersaiz tepat (lalai 1.9 GiB) dan menyemak ruang cakera."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_bytes = int(round(float(size_gib) * (1024 ** 3)))

    disk = shutil.disk_usage(target_path.parent)
    free_gib = round(disk.free / (1024 ** 3), 2)
    needed_gib = round(target_bytes / (1024 ** 3), 2)
    if disk.free < target_bytes + (512 * 1024 * 1024):
        raise RuntimeError(
            f"Ruang cakera WSL tidak mencukupi! Bebas: {free_gib} GiB, Diperlukan: {needed_gib} GiB + 0.5 GiB penampan."
        )

    t0 = time.perf_counter()
    with open(target_path, "wb") as f:
        # Tulis header pengecam + peruntukan saiz penuh supaya Telethon membaca bait sebenar
        header = f"PS2N_EXP08_TELETHON_DUMMY_TEST_{_now_ts()}\n".encode("utf-8")
        f.write(header)
        f.seek(target_bytes - 1)
        f.write(b"\x00")

    actual_bytes = target_path.stat().st_size
    return {
        "path": str(target_path),
        "actual_bytes": actual_bytes,
        "actual_gib": round(actual_bytes / (1024 ** 3), 3),
        "actual_mib": round(actual_bytes / (1024 ** 2), 2),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP08: Ujian Penghantaran Fail Dummy 1.9GB ke Telegram via Telethon")
    parser.add_argument("--size-gib", type=float, default=DEFAULT_SIZE_GIB, help="Saiz fail dummy dalam GiB (lalai: 1.9).")
    parser.add_argument("--channel", type=str, default="default", help="Alias channel X10 (lalai: default).")
    parser.add_argument("--keep-dummy", action="store_true", help="Jangan padam fail dummy selepas selesai.")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi X10 & Z10 tanpa muat naik.")
    args = parser.parse_args()

    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 08 :: UJIAN TELETHON FAIL DUMMY {args.size_gib} GiB (X10 + Z10)[/bold white]\n"
            f"[dim]Mula: {_now_ts()} | Channel Sasaran: {args.channel}[/dim]",
            border_style="bright_cyan",
        )
    )

    # 1. Uji & papar konfigurasi X10_telegram_config.py
    console.print("\n[bold cyan][1/3] Menyemak Konfigurasi X10_telegram_config.py & Z10...[/bold cyan]")
    tg_config.reload()
    is_valid, errs = tg_config.validate()
    summary = z10_telethon_sender.get_settings_summary(channel_alias=args.channel)
    console.print_json(json.dumps(summary, ensure_ascii=False))

    if not is_valid:
        console.print(f"[bold red]✘ RALAT KONFIGURASI X10:[/bold red] {errs}")
        sys.exit(1)

    if args.dry_run:
        console.print("[bold green]✔ Dry-run X10 & Z10 lulus tanpa ralat.[/bold green]")
        return

    dummy_file = OUTPUT_DIR / f"exp08_dummy_{str(args.size_gib).replace('.', '_')}GB.bin"
    try:
        # 2. Bina fail dummy 1.9 GiB
        console.print(f"\n[bold yellow][2/3] Membina fail dummy {args.size_gib} GiB di {dummy_file}...[/bold yellow]")
        f_info = create_dummy_file(dummy_file, size_gib=args.size_gib)
        console.print(
            f"  [green]✔[/green] Fail dummy siap: [bold]{f_info['actual_gib']} GiB[/bold] "
            f"({f_info['actual_mib']} MiB / {f_info['actual_bytes']:,} bait) dalam {f_info['elapsed_sec']}s"
        )

        # 3. Muat naik menggunakan Z10_telethon_media_sender.py dengan paparan kemajuan langsung
        console.print(
            f"\n[bold magenta][3/3] Memuat naik ke Telegram Channel ({summary['target_channel_id']}) via Telethon...[/bold magenta]"
        )
        t_up0 = time.perf_counter()
        last_print_t = [t_up0]

        def _on_progress(sent_bytes: int, total_bytes: int) -> None:
            now_t = time.perf_counter()
            if now_t - last_print_t[0] >= 3.0 or sent_bytes >= total_bytes:
                pct = (sent_bytes / max(1, total_bytes)) * 100.0
                sent_mib = sent_bytes / (1024 ** 2)
                tot_mib = total_bytes / (1024 ** 2)
                elapsed = max(0.1, now_t - t_up0)
                speed_mbps = sent_mib / elapsed
                print(
                    f"  [Telethon Upload] {pct:6.2f}% | {sent_mib:7.1f} / {tot_mib:7.1f} MiB | "
                    f"Kelajuan: {speed_mbps:5.2f} MB/s | Masa: {elapsed:5.1f}s",
                    flush=True,
                )
                last_print_t[0] = now_t

        caption_html = (
            f"🧪 <b>UJIAN TELETHON MTPROTO (EXP08)</b>\n\n"
            f"📦 <b>Fail Dummy:</b> <code>{dummy_file.name}</code>\n"
            f"📏 <b>Saiz:</b> {f_info['actual_gib']} GiB ({f_info['actual_mib']} MiB)\n"
            f"🕒 <b>Masa Ujian:</b> {_now_ts()}"
        )
        send_res = z10_telethon_sender.send_media_file(
            media_path=dummy_file,
            caption=caption_html,
            channel_alias=args.channel,
            also_dm_admin=True,
            progress_callback=_on_progress,
        )

        console.print("\n[bold cyan]=== KEPUTUSAN PENGHANTARAN Z10 TELETHON ===[/bold cyan]")
        console.print_json(json.dumps(send_res, ensure_ascii=False))

        if not send_res.get("ok"):
            console.print("\n[bold red]✘ PENGHANTARAN GAGAL! BUTIRAN RALAT PENUH:[/bold red]")
            if send_res.get("traceback"):
                print(send_res["traceback"])
            sys.exit(1)

        console.print(
            f"\n[bold green]✔ BERJAYA! Fail {f_info['actual_gib']} GiB dihantar ke Telegram Channel "
            f"(Message ID: {send_res.get('message_id')}) dalam {send_res.get('elapsed_sec')}s.[/bold green]"
        )
    except Exception as exc:
        console.print(f"\n[bold red]✘ RALAT KRITIKAL EXP08 ({type(exc).__name__}):[/bold red] {exc}")
        traceback.print_exc()
        sys.exit(1)
    finally:
        if dummy_file.exists() and not args.keep_dummy:
            try:
                dummy_file.unlink()
                console.print(f"[dim]↳ Fail sementara {dummy_file.name} dipadam untuk menjimatkan ruang WSL.[/dim]")
            except Exception as del_exc:
                console.print(f"[yellow]⚠ Gagal memadam fail sementara: {del_exc}[/yellow]")


if __name__ == "__main__":
    main()
