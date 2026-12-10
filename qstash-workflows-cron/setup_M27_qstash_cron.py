#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENJADUAL UPSTASH QSTASH UNTUK M27 (AKAUN 006)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/qstash-workflows-cron/setup_M27_qstash_cron.py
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
WORKFLOW_FILE = "M27_mastodon_curated_list_booster_daily.yml"
BRANCH = "main"

# Pusingan 1 Minggu pada Minit ke-50 (Jarak 2.5 - 3.5 Jam daripada M26)
M27_MYT_SCHEDULES: List[Dict[str, str]] = [
    {
        "schedule_id": "ps2art-m27-01-isnin-0350myt",
        "hari": "Isnin",
        "waktu_myt": "03:50 MYT (Ahad 19:50 UTC)",
        "cron": "50 19 * * 0",
    },
    {
        "schedule_id": "ps2art-m27-02-selasa-0450myt",
        "hari": "Selasa",
        "waktu_myt": "04:50 MYT (Isnin 20:50 UTC)",
        "cron": "50 20 * * 1",
    },
    {
        "schedule_id": "ps2art-m27-03-rabu-0550myt",
        "hari": "Rabu",
        "waktu_myt": "05:50 MYT (Selasa 21:50 UTC)",
        "cron": "50 21 * * 2",
    },
    {
        "schedule_id": "ps2art-m27-04-khamis-0050myt",
        "hari": "Khamis",
        "waktu_myt": "00:50 MYT (Rabu 16:50 UTC)",
        "cron": "50 16 * * 3",
    },
    {
        "schedule_id": "ps2art-m27-05-jumaat-0150myt",
        "hari": "Jumaat",
        "waktu_myt": "01:50 MYT (Khamis 17:50 UTC)",
        "cron": "50 17 * * 4",
    },
    {
        "schedule_id": "ps2art-m27-06-sabtu-0250myt",
        "hari": "Sabtu",
        "waktu_myt": "02:50 MYT (Jumaat 18:50 UTC)",
        "cron": "50 18 * * 5",
    },
    {
        "schedule_id": "ps2art-m27-07-ahad-0350myt",
        "hari": "Ahad",
        "waktu_myt": "03:50 MYT (Sabtu 19:50 UTC)",
        "cron": "50 19 * * 6",
    },
]


def load_env_keys() -> Dict[str, str]:
    if ENV_LOCAL_PATH.exists():
        load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=False)

    qstash_url = os.getenv("QSTASH_006_URL", "").strip().rstrip("/")
    qstash_token = os.getenv("QSTASH_006_TOKEN", "").strip()
    gh_pat = (
        os.getenv("GH_PAT", "").strip()
        or os.getenv("GITHUB_PAT", "").strip()
        or os.getenv("PS2N_GH_PAT", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
    )

    if not qstash_url or not qstash_token:
        raise RuntimeError(f"QSTASH_006_URL atau QSTASH_006_TOKEN tidak ditemui dalam {ENV_LOCAL_PATH}")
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
        raise RuntimeError(f"Gagal menyemak jadual QStash 006 ({resp.status_code}): {resp.text}")
    return resp.json() if isinstance(resp.json(), list) else []


def delete_m27_schedules(qstash_url: str, qstash_token: str) -> None:
    existing = list_existing_schedules(qstash_url, qstash_token)
    deleted = 0
    for item in existing:
        sid = str(item.get("scheduleId") or "")
        dest = str(item.get("destination") or "")
        if sid.startswith("ps2art-m27-") or WORKFLOW_FILE in dest:
            r = requests.delete(
                f"{qstash_url}/v2/schedules/{sid}",
                headers={"Authorization": f"Bearer {qstash_token}"},
                timeout=20,
            )
            if r.status_code in (200, 204):
                deleted += 1
                console.print(f"[yellow]🗑️ Dipadam schedule lama: {sid}[/yellow]")
    console.print(f"[bold green]✅ Selesai memadam {deleted} schedule M27 di QStash 006.[/bold green]")


def upsert_m27_schedules(qstash_url: str, qstash_token: str, gh_pat: str) -> None:
    github_dispatch_url = (
        f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}"
        f"/actions/workflows/{WORKFLOW_FILE}/dispatches"
    )

    tbl = Table(
        title="Pendaftaran 7 Jadual Cron QStash 006 -> GitHub Actions (M27)",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("Schedule ID", style="cyan")
    tbl.add_column("Hari", style="bold white")
    tbl.add_column("Waktu MYT / UTC", style="green")
    tbl.add_column("Ungkapan Cron QStash", style="white")
    tbl.add_column("Status", style="bold green")

    for row in M27_MYT_SCHEDULES:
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
        f"[bold cyan]📊 Jumlah Active Schedules di akaun QStash 006 ini: {len(all_scheds)} / 10 slot percuma.[/bold cyan]"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Urus jadual Upstash QStash 006 untuk M27_mastodon_curated_list_booster_daily.yml"
    )
    parser.add_argument("--list", action="store_true", help="Papar semua jadual aktif dalam QStash 006 sahaja.")
    parser.add_argument("--delete", action="store_true", help="Padam semua jadual M27 daripada QStash 006.")
    args = parser.parse_args()

    keys = load_env_keys()
    console.print(
        Panel.fit(
            f"[bold cyan]UPSTASH QSTASH 006 SCHEDULER :: {WORKFLOW_FILE}[/bold cyan]\n"
            f"[dim]Endpoint QStash: {keys['qstash_url']} | Sasaran: {REPO_OWNER}/{REPO_NAME} ({BRANCH})[/dim]",
            border_style="cyan",
        )
    )

    if args.list:
        items = list_existing_schedules(keys["qstash_url"], keys["qstash_token"])
        console.print(f"[green]Ditemui {len(items)} jadual aktif di QStash 006:[/green]")
        for it in items:
            console.print(f" - {it.get('scheduleId')} | {it.get('cron')} -> {it.get('destination')}")
        return

    if args.delete:
        delete_m27_schedules(keys["qstash_url"], keys["qstash_token"])
        return

    upsert_m27_schedules(keys["qstash_url"], keys["qstash_token"], keys["gh_pat"])


if __name__ == "__main__":
    main()
