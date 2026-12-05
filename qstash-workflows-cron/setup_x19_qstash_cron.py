#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENJADUAL UPSTASH QSTASH UNTUK X19 (AKAUN 002)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/qstash-workflows-cron/setup_x19_qstash_cron.py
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
WORKFLOW_FILE = "X19_fb_unsplash_poster.yml"
BRANCH = "main"

# 7 Baris Cron MYT (UTC+8) untuk X19 Unsplash Gallery Auto-Poster
X19_MYT_SCHEDULES: List[Dict[str, str]] = [
    {
        "schedule_id": "ps2art-x19-01-isnin",
        "hari": "Isnin",
        "waktu_myt": "21:15 MYT (13:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 21 * * 1",
    },
    {
        "schedule_id": "ps2art-x19-02-selasa",
        "hari": "Selasa",
        "waktu_myt": "22:15 MYT (14:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 22 * * 2",
    },
    {
        "schedule_id": "ps2art-x19-03-rabu",
        "hari": "Rabu",
        "waktu_myt": "07:15 MYT (Selasa 23:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 7 * * 3",
    },
    {
        "schedule_id": "ps2art-x19-04-khamis",
        "hari": "Khamis",
        "waktu_myt": "14:15 MYT (06:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 14 * * 4",
    },
    {
        "schedule_id": "ps2art-x19-05-jumaat",
        "hari": "Jumaat",
        "waktu_myt": "15:15 MYT (07:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 15 * * 5",
    },
    {
        "schedule_id": "ps2art-x19-06-sabtu",
        "hari": "Sabtu",
        "waktu_myt": "11:15 MYT (03:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 11 * * 6",
    },
    {
        "schedule_id": "ps2art-x19-07-ahad",
        "hari": "Ahad",
        "waktu_myt": "12:15 MYT (04:15 UTC)",
        "cron": "CRON_TZ=Asia/Kuala_Lumpur 15 12 * * 0",
    },
]


def load_env_keys() -> Dict[str, str]:
    if ENV_LOCAL_PATH.exists():
        load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=False)

    qstash_url = os.getenv("QSTASH_002_URL", "").strip().rstrip("/")
    qstash_token = os.getenv("QSTASH_002_TOKEN", "").strip()
    gh_pat = (
        os.getenv("GH_PAT", "").strip()
        or os.getenv("GITHUB_PAT", "").strip()
        or os.getenv("PS2N_GH_PAT", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )

    if not qstash_url or not qstash_token:
        raise RuntimeError(f"QSTASH_002_URL atau QSTASH_002_TOKEN tidak ditemui dalam {ENV_LOCAL_PATH}")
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
        raise RuntimeError(f"Gagal menyemak jadual QStash 002 ({resp.status_code}): {resp.text}")
    return resp.json() if isinstance(resp.json(), list) else []


def delete_x19_schedules(qstash_url: str, qstash_token: str) -> None:
    existing = list_existing_schedules(qstash_url, qstash_token)
    deleted = 0
    for item in existing:
        sid = str(item.get("scheduleId") or "")
        dest = str(item.get("destination") or "")
        if sid.startswith("ps2art-x19-") or WORKFLOW_FILE in dest:
            r = requests.delete(
                f"{qstash_url}/v2/schedules/{sid}",
                headers={"Authorization": f"Bearer {qstash_token}"},
                timeout=20,
            )
            if r.status_code in (200, 204):
                deleted += 1
                console.print(f"[yellow]🗑️ Dipadam schedule lama: {sid}[/yellow]")
    console.print(f"[bold green]✅ Selesai memadam {deleted} schedule X19 di QStash 002.[/bold green]")


def upsert_x19_schedules(qstash_url: str, qstash_token: str, gh_pat: str) -> None:
    github_dispatch_url = (
        f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}"
        f"/actions/workflows/{WORKFLOW_FILE}/dispatches"
    )

    tbl = Table(
        title="Pendaftaran 7 Jadual Cron QStash 002 -> GitHub Actions (X19)",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("Schedule ID", style="cyan")
    tbl.add_column("Hari", style="bold white")
    tbl.add_column("Waktu MYT", style="green")
    tbl.add_column("Ungkapan Cron QStash", style="white")
    tbl.add_column("Status", style="bold green")

    for row in X19_MYT_SCHEDULES:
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

        tbl.add_row(row["schedule_id"], row["hari"], row["waktu_myt"], row["cron"], "AKTIF (200 OK)")

    console.print(tbl)
    all_scheds = list_existing_schedules(qstash_url, qstash_token)
    console.print(
        f"[bold cyan]📊 Jumlah Active Schedules di akaun QStash 002 ini: {len(all_scheds)} / 10 slot percuma.[/bold cyan]"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Urus jadual Upstash QStash 002 untuk X19_fb_unsplash_poster.yml")
    parser.add_argument("--list", action="store_true", help="Papar semua jadual aktif dalam QStash 002 sahaja.")
    parser.add_argument("--delete", action="store_true", help="Padam semua jadual X19 daripada QStash 002.")
    args = parser.parse_args()

    keys = load_env_keys()
    console.print(
        Panel.fit(
            f"[bold cyan]UPSTASH QSTASH 002 SCHEDULER :: {WORKFLOW_FILE}[/bold cyan]\n"
            f"[dim]Endpoint QStash: {keys['qstash_url']} | Sasaran: {REPO_OWNER}/{REPO_NAME} ({BRANCH})[/dim]",
            border_style="cyan",
        )
    )

    if args.list:
        items = list_existing_schedules(keys["qstash_url"], keys["qstash_token"])
        console.print(f"[green]Ditemui {len(items)} jadual aktif di QStash 002:[/green]")
        for it in items:
            console.print(f" - {it.get('scheduleId')} | {it.get('cron')} -> {it.get('destination')}")
        return

    if args.delete:
        delete_x19_schedules(keys["qstash_url"], keys["qstash_token"])
        return

    upsert_x19_schedules(keys["qstash_url"], keys["qstash_token"], keys["gh_pat"])


if __name__ == "__main__":
    main()
