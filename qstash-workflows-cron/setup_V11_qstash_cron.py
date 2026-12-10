#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENJADUAL UPSTASH QSTASH UNTUK V11 (AKAUN 004)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/qstash-workflows-cron/setup_V11_qstash_cron.py
# ==============================================================================

import argparse
import os
from pathlib import Path
from typing import Dict, List

import requests
from dotenv import load_dotenv
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"

REPO_OWNER = "braderdin"
REPO_NAME = "ps2-retro-nostalgia"
WORKFLOW_FILE = "V11_telegram_group_discussion_2d_staggered.yml"
BRANCH = "main"

# 9 Baris Cron Putaran Sebulan (2 Hari Sekali Antara 07:35 - 23:35 MYT pada Minit :35)
V11_MYT_SCHEDULES: List[Dict[str, str]] = [
    {
        "schedule_id": "ps2art-v11-01-hb01-19-0735myt",
        "tarikh": "1 & 19 haribulan",
        "waktu_myt": "07:35 MYT (23:35 UTC hari sblm)",
        "cron": "35 23 1,19 * *",
    },
    {
        "schedule_id": "ps2art-v11-02-hb04-22-0935myt",
        "tarikh": "4 & 22 haribulan",
        "waktu_myt": "09:35 MYT (01:35 UTC)",
        "cron": "35 1 4,22 * *",
    },
    {
        "schedule_id": "ps2art-v11-03-hb06-24-1135myt",
        "tarikh": "6 & 24 haribulan",
        "waktu_myt": "11:35 MYT (03:35 UTC)",
        "cron": "35 3 6,24 * *",
    },
    {
        "schedule_id": "ps2art-v11-04-hb08-26-1335myt",
        "tarikh": "8 & 26 haribulan",
        "waktu_myt": "13:35 MYT (05:35 UTC)",
        "cron": "35 5 8,26 * *",
    },
    {
        "schedule_id": "ps2art-v11-05-hb10-28-1535myt",
        "tarikh": "10 & 28 haribulan",
        "waktu_myt": "15:35 MYT (07:35 UTC)",
        "cron": "35 7 10,28 * *",
    },
    {
        "schedule_id": "ps2art-v11-06-hb12-30-1735myt",
        "tarikh": "12 & 30 haribulan",
        "waktu_myt": "17:35 MYT (09:35 UTC)",
        "cron": "35 9 12,30 * *",
    },
    {
        "schedule_id": "ps2art-v11-07-hb14-1935myt",
        "tarikh": "14 haribulan",
        "waktu_myt": "19:35 MYT (11:35 UTC)",
        "cron": "35 11 14 * *",
    },
    {
        "schedule_id": "ps2art-v11-08-hb16-2135myt",
        "tarikh": "16 haribulan",
        "waktu_myt": "21:35 MYT (13:35 UTC)",
        "cron": "35 13 16 * *",
    },
    {
        "schedule_id": "ps2art-v11-09-hb18-2335myt",
        "tarikh": "18 haribulan",
        "waktu_myt": "23:35 MYT (15:35 UTC)",
        "cron": "35 15 18 * *",
    },
]


def load_env_keys() -> Dict[str, str]:
    if ENV_LOCAL_PATH.exists():
        load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=False)

    qstash_url = os.getenv("QSTASH_004_URL", "").strip().rstrip("/")
    qstash_token = os.getenv("QSTASH_004_TOKEN", "").strip()
    gh_pat = (
        os.getenv("GH_PAT", "").strip()
        or os.getenv("GITHUB_PAT", "").strip()
        or os.getenv("PS2N_GH_PAT", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )

    if not qstash_url or not qstash_token:
        raise RuntimeError(f"QSTASH_004_URL atau QSTASH_004_TOKEN tidak ditemui dalam {ENV_LOCAL_PATH}")
    if not gh_pat:
        raise RuntimeError(
            f"GH_PAT tidak ditemui dalam {ENV_LOCAL_PATH}. "
            "Sila tambah baris: GH_PAT=\"ghp_token_github_anda\" di dalam .env.local dahulu."
        )

    return {"qstash_url": qstash_url, "qstash_token": qstash_token, "gh_pat": gh_pat}


def list_existing_schedules(qstash_url: str, qstash_token: str) -> List[Dict]:
    resp = requests.get(
        f"{qstash_url}/v2/schedules",
        headers={"Authorization": f"Bearer {qstash_token}"},
        timeout=20,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Gagal menyemak jadual QStash 004 ({resp.status_code}): {resp.text}")
    return resp.json() if isinstance(resp.json(), list) else []


def delete_v11_schedules(qstash_url: str, qstash_token: str) -> None:
    existing = list_existing_schedules(qstash_url, qstash_token)
    deleted = 0
    for item in existing:
        sid = str(item.get("scheduleId") or "")
        dest = str(item.get("destination") or "")
        if sid.startswith("ps2art-v11-") or WORKFLOW_FILE in dest:
            r = requests.delete(
                f"{qstash_url}/v2/schedules/{sid}",
                headers={"Authorization": f"Bearer {qstash_token}"},
                timeout=20,
            )
            if r.status_code in (200, 204):
                deleted += 1
                console.print(f"[yellow]🗑️ Dipadam schedule lama: {sid}[/yellow]")
    console.print(f"[bold green]✅ Selesai memadam {deleted} schedule V11 di QStash 004.[/bold green]")


def upsert_v11_schedules(qstash_url: str, qstash_token: str, gh_pat: str) -> None:
    github_dispatch_url = (
        f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}"
        f"/actions/workflows/{WORKFLOW_FILE}/dispatches"
    )

    tbl = Table(
        title="Pendaftaran 9 Jadual Cron QStash 004 -> GitHub Actions (V11)",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("Schedule ID", style="cyan")
    tbl.add_column("Tarikh Sebulan", style="bold white")
    tbl.add_column("Waktu MYT / UTC", style="green")
    tbl.add_column("Ungkapan Cron QStash", style="white")
    tbl.add_column("Status", style="bold green")

    for row in V11_MYT_SCHEDULES:
        endpoint = f"{qstash_url}/v2/schedules/{github_dispatch_url}"
        headers = {
            "Authorization": f"Bearer {qstash_token}",
            "Content-Type": "application/json",
            "Upstash-Schedule-Id": row["schedule_id"],
            "Upstash-Cron": row["cron"],
            "Upstash-Method": "POST",
            "Upstash-Retries": "3",
            "Upstash-Forward-Authorization": f"Bearer {gh_pat}",
            "Upstash-Forward-Accept": "application/vnd.github+json",
            "Upstash-Forward-X-GitHub-Api-Version": "2022-11-28",
            "Upstash-Forward-User-Agent": "Upstash-QStash-CronTrigger",
        }
        resp = requests.post(
            endpoint,
            headers=headers,
            json={"ref": BRANCH, "inputs": {"trigger_source": "qstash"}},
            timeout=25,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Gagal daftar {row['schedule_id']} ({resp.status_code}): {resp.text}")

        tbl.add_row(row["schedule_id"], row["tarikh"], row["waktu_myt"], row["cron"], "AKTIF (200 OK)")

    console.print(tbl)
    all_scheds = list_existing_schedules(qstash_url, qstash_token)
    console.print(
        f"[bold cyan]📊 Jumlah Active Schedules di akaun QStash 004 ini: {len(all_scheds)} / 10 slot percuma.[/bold cyan]"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Urus jadual Upstash QStash 004 untuk V11_telegram_group_discussion_2d_staggered.yml"
    )
    parser.add_argument("--list", action="store_true", help="Papar semua jadual aktif dalam QStash 004 sahaja.")
    parser.add_argument("--delete", action="store_true", help="Padam semua jadual V11 daripada QStash 004.")
    args = parser.parse_args()

    keys = load_env_keys()
    console.print(
        Panel.fit(
            f"[bold cyan]UPSTASH QSTASH 004 SCHEDULER :: {WORKFLOW_FILE}[/bold cyan]\n"
            f"[dim]Endpoint QStash: {keys['qstash_url']} | Sasaran: {REPO_OWNER}/{REPO_NAME} ({BRANCH})[/dim]",
            border_style="cyan",
        )
    )

    if args.list:
        items = list_existing_schedules(keys["qstash_url"], keys["qstash_token"])
        console.print(f"[green]Ditemui {len(items)} jadual aktif di QStash 004:[/green]")
        for it in items:
            console.print(f" - {it.get('scheduleId')} | {it.get('cron')} -> {it.get('destination')}")
        return

    if args.delete:
        delete_v11_schedules(keys["qstash_url"], keys["qstash_token"])
        return

    upsert_v11_schedules(keys["qstash_url"], keys["qstash_token"], keys["gh_pat"])


if __name__ == "__main__":
    main()
