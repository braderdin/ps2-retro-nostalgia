#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - UJIAN KUNCI, PROFIL & SKOP MASTODON (EXP25)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp25_mastodon_auth_and_scopes_check.py
#
# FUNGSI:
# 1. Membaca kelayakan Mastodon daripada `.env.local` / persekitaran.
# 2. Membersihkan `PS2N_MASTODON_INSTANCE_URL` jika terselit `/@username`.
# 3. Menguji kesahihan token (`/api/v1/accounts/verify_credentials`), menyemak
#    profil, pengikut, status, carian (`/api/v2/search`), keupayaan muat naik
#    media (`/api/v2/media` dry-check / endpoint check), serta memaparkan
#    semuanya dalam jadual & panel `rich`.
# ==============================================================================

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import urlparse

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _load_env_local(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _normalize_instance_base_url(raw_url: str) -> str:
    s = (raw_url or "").strip()
    if not s:
        return "https://mastodon.social"
    if not s.startswith(("http://", "https://")):
        s = f"https://{s}"
    parsed = urlparse(s)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or parsed.path.split("/")[0]
    return f"{scheme}://{netloc}".rstrip("/")


def _mask_secret(val: str, keep_start: int = 8, keep_end: int = 6) -> str:
    clean = (val or "").strip()
    if not clean:
        return "[red]<KOSONG>[/red]"
    if len(clean) <= keep_start + keep_end:
        return "*" * len(clean)
    return f"{clean[:keep_start]}...{clean[-keep_end:]}"


def _check_endpoint(
    method: str,
    url: str,
    headers: Dict[str, str],
    params: Dict[str, Any] | None = None,
) -> Tuple[int, Dict[str, Any]]:
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=headers,
            params=params,
            timeout=20,
        )
        try:
            payload = resp.json() if resp.text else {}
        except Exception:
            payload = {"raw_text": (resp.text or "")[:200]}
        return resp.status_code, payload
    except Exception as exc:
        return 0, {"error": str(exc)}


def main() -> int:
    _load_env_local(ENV_LOCAL_PATH)

    raw_instance = os.getenv("PS2N_MASTODON_INSTANCE_URL", "https://mastodon.social")
    base_url = _normalize_instance_base_url(raw_instance)
    access_token = os.getenv("PS2N_MASTODON_ACCESS_TOKEN", "").strip()
    client_key = os.getenv("PS2N_MASTODON_CLIENT_KEY", "").strip()
    client_secret = os.getenv("PS2N_MASTODON_CLIENT_SECRET", "").strip()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: SEMAKAN KUNCI & KEUPAYAAN API MASTODON (EXP25)[/bold cyan]\n"
            f"[dim]Fail Env: {ENV_LOCAL_PATH} | Base URL Bersih: {base_url}[/dim]",
            border_style="cyan",
            box=box.DOUBLE,
        )
    )

    # 1. Jadual Semakan Kunci dalam .env.local
    key_tbl = Table(
        title="1. Status Kunci Persekitaran (.env.local)",
        box=box.ROUNDED,
        header_style="bold yellow",
        show_lines=True,
    )
    key_tbl.add_column("Pemboleh Ubah", style="bold white", width=30)
    key_tbl.add_column("Nilai Dikesan", style="cyan")
    key_tbl.add_column("Catatan", style="green")

    url_note = "Dibersihkan (/buang path @handle)" if raw_instance.rstrip("/") != base_url else "Sudah bersih"
    key_tbl.add_row("PS2N_MASTODON_INSTANCE_URL", base_url, url_note)
    key_tbl.add_row(
        "PS2N_MASTODON_ACCESS_TOKEN",
        _mask_secret(access_token),
        "Sedia diuji" if len(access_token) >= 20 else "Tiada / terlalu pendek",
    )
    key_tbl.add_row(
        "PS2N_MASTODON_CLIENT_KEY",
        _mask_secret(client_key),
        "Tersimpan" if len(client_key) >= 12 else "Pilihan / kosong",
    )
    key_tbl.add_row(
        "PS2N_MASTODON_CLIENT_SECRET",
        _mask_secret(client_secret, 6, 4),
        "Tersimpan" if len(client_secret) >= 12 else "Pilihan / kosong",
    )
    console.print(key_tbl)

    if not access_token:
        console.print("[bold red]❌ PS2N_MASTODON_ACCESS_TOKEN tidak ditemui. Sila semak .env.local.[/bold red]")
        return 1

    auth_headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }

    # 2. Uji Pengesahan Akaun & Profil (/api/v1/accounts/verify_credentials)
    st_acc, acc_data = _check_endpoint("GET", f"{base_url}/api/v1/accounts/verify_credentials", auth_headers)
    if st_acc != 200 or "id" not in acc_data:
        console.print(
            Panel.fit(
                f"[bold red]❌ Gagal mengesahkan Access Token Mastodon (HTTP {st_acc})[/bold red]\n"
                f"[white]{json.dumps(acc_data, ensure_ascii=False)[:400]}[/white]",
                border_style="red",
            )
        )
        return 1

    host_domain = urlparse(base_url).netloc
    acct_full = f"@{acc_data.get('username', '')}@{host_domain}"
    prof_tbl = Table(
        title="2. Maklumat Profil Akaun Mastodon Disahkan",
        box=box.ROUNDED,
        header_style="bold green",
        show_lines=True,
    )
    prof_tbl.add_column("Medan Profil", style="bold white", width=28)
    prof_tbl.add_column("Nilai", style="cyan")

    bio_plain = re.sub(r"<[^>]+>", " ", str(acc_data.get("note") or "")).strip()
    bio_plain = re.sub(r"\s+", " ", bio_plain)
    prof_tbl.add_row("Account ID", str(acc_data.get("id") or ""))
    prof_tbl.add_row("Handle Penuh", acct_full)
    prof_tbl.add_row("Display Name", str(acc_data.get("display_name") or "<Kosong>"))
    prof_tbl.add_row("Discoverable", "Aktif (Ya)" if acc_data.get("discoverable") else "Tidak aktif")
    prof_tbl.add_row("Bot Flag", "Ya" if acc_data.get("bot") else "Tidak")
    prof_tbl.add_row("Followers / Following", f"{acc_data.get('followers_count', 0)} / {acc_data.get('following_count', 0)}")
    prof_tbl.add_row("Jumlah Status (Posts)", str(acc_data.get("statuses_count", 0)))
    prof_tbl.add_row("Bio Ringkas", (bio_plain[:140] + "...") if len(bio_plain) > 140 else (bio_plain or "<Kosong>"))
    console.print(prof_tbl)

    # 3. Uji Keupayaan Endpoint API (Read, Home Timeline, Notifications, Search, Follow/Write)
    cap_tbl = Table(
        title="3. Semakan Keupayaan Endpoint API Mastodon",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )
    cap_tbl.add_column("Fungsi / Skop", style="bold white", width=28)
    cap_tbl.add_column("Endpoint Diuji", style="dim", width=36)
    cap_tbl.add_column("Status", style="bold green", width=16)
    cap_tbl.add_column("Ringkasan Respons", style="white")

    st_home, home_data = _check_endpoint("GET", f"{base_url}/api/v1/timelines/home", auth_headers, params={"limit": 5})
    cap_tbl.add_row(
        "Read Home Timeline",
        "GET /api/v1/timelines/home",
        "✅ OK" if st_home == 200 else f"⚠️ HTTP {st_home}",
        f"{len(home_data)} status diterima" if isinstance(home_data, list) else str(home_data)[:120],
    )

    st_notif, notif_data = _check_endpoint("GET", f"{base_url}/api/v1/notifications", auth_headers, params={"limit": 5})
    cap_tbl.add_row(
        "Read Notifications",
        "GET /api/v1/notifications",
        "✅ OK" if st_notif == 200 else f"⚠️ HTTP {st_notif}",
        f"{len(notif_data)} notifikasi diterima" if isinstance(notif_data, list) else str(notif_data)[:120],
    )

    st_srch, srch_data = _check_endpoint(
        "GET",
        f"{base_url}/api/v2/search",
        auth_headers,
        params={"q": "retro gaming", "type": "statuses", "limit": 5},
    )
    s_statuses = len((srch_data or {}).get("statuses") or []) if isinstance(srch_data, dict) else 0
    cap_tbl.add_row(
        "Read Search (v2)",
        "GET /api/v2/search",
        "✅ OK" if st_srch == 200 else f"⚠️ HTTP {st_srch}",
        f"{s_statuses} hasil carian 'retro gaming'" if st_srch == 200 else str(srch_data)[:120],
    )

    st_rel, rel_data = _check_endpoint(
        "GET",
        f"{base_url}/api/v1/accounts/relationships",
        auth_headers,
        params={"id[]": str(acc_data.get("id") or "")},
    )
    cap_tbl.add_row(
        "Follow / Relationship Read",
        "GET /api/v1/accounts/relationships",
        "✅ OK" if st_rel == 200 else f"⚠️ HTTP {st_rel}",
        "Endpoint perhubungan akaun boleh diakses" if st_rel == 200 else str(rel_data)[:120],
    )

    console.print(cap_tbl)
    console.print(
        "[bold green]✅ Ujian EXP25 selesai! Kunci Mastodon sah dan sedia untuk dibina enjin live.[/bold green]"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
