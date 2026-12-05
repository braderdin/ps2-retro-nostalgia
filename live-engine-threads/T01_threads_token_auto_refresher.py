#!/usr/bin/env python3
"""
T01_threads_token_auto_refresher.py
Enjin Auto-Refresh Long-Lived Token Threads (@ps2retro.my) & Simpanan Kekal Redis.
- Menyegarkan token Threads melalui https://graph.threads.net/refresh_access_token
- Menyimpan token aktif secara kekal (tanpa TTL / tidak akan dipadam) ke Upstash Redis
  di bawah kunci unik: ps2n_threads_auth:active_token_permanent
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
if str(ENGINE_01_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_01_DIR))

import X01_config as cfg
from X04_redis_sharded import PS2RedisShardedManager

MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"
THREADS_REFRESH_URL = "https://graph.threads.net/refresh_access_token"

# Kunci unik berasingan tanpa TTL (kekal selamanya dalam Upstash Redis)
REDIS_NAMESPACE = "ps2n_threads_auth"
REDIS_PERMANENT_KEY = "ps2n_threads_auth:active_token_permanent"
REDIS_BACKUP_KEY = "ps2n_threads_auth:previous_token_backup"

console = Console()
threads_redis = PS2RedisShardedManager(
    accounts=cfg.REDIS_ACCOUNTS,
    namespace=REDIS_NAMESPACE,
    timeout=12.0,
)


def mask_token(token: str) -> str:
    clean = (token or "").strip()
    if len(clean) <= 18:
        return "<KOSONG>"
    return f"{clean[:10]}...{clean[-8:]}"


def verify_threads_token(token: str) -> Tuple[bool, Dict[str, Any]]:
    """Mengesahkan token dengan pelayan Threads /v1.0/me."""
    if not token or len(token) < 25:
        return False, {"error": "Token kosong atau terlalu pendek"}
    try:
        resp = requests.get(
            f"{THREADS_GRAPH_V1}/me",
            params={"fields": "id,username", "access_token": token},
            timeout=20,
        )
        data = resp.json() if resp.text else {}
        if resp.status_code == 200 and "id" in data:
            return True, data
        return False, {"http_status": resp.status_code, "detail": data}
    except Exception as exc:
        return False, {"network_error": str(exc)}


def read_newest_record_from_redis() -> Optional[Dict[str, Any]]:
    """Membaca rekod token kekal paling baharu merentasi semua shard Redis aktif."""
    candidates: List[Dict[str, Any]] = []
    for shard in threads_redis.accounts:
        ok, raw = threads_redis.execute_command(
            shard, "GET", REDIS_PERMANENT_KEY, track_ops=False
        )
        if ok and raw:
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict) and parsed.get("access_token"):
                    candidates.append(parsed)
            except Exception:
                continue
    if not candidates:
        return None
    candidates.sort(key=lambda x: int(x.get("refreshed_at_epoch", 0)), reverse=True)
    return candidates[0]


def save_permanent_record_to_redis(
    payload: Dict[str, Any],
    previous_payload: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int]:
    """
    Menyimpan rekod token secara KEKAL (SET tanpa EX / tanpa TTL) pada semua shard
    Redis supaya tidak akan tamat tempoh atau terpadam secara automatik.
    """
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    backup_serialized = (
        json.dumps(previous_payload, ensure_ascii=False, separators=(",", ":"))
        if previous_payload
        else None
    )
    total_shards = len(threads_redis.accounts)
    success_shards = 0

    for shard in threads_redis.accounts:
        cmds: List[List[Any]] = [["SET", REDIS_PERMANENT_KEY, serialized]]
        if backup_serialized:
            cmds.append(["SET", REDIS_BACKUP_KEY, backup_serialized])
        ok, res = threads_redis.execute_pipeline(shard, cmds, track_ops=False)
        if ok and res and res[0] == "OK":
            success_shards += 1

    return success_shards, total_shards


def sync_local_env_token(new_token: str) -> bool:
    """Kemas kini .env.local di WSL jika berjalan secara tempatan dan token berubah."""
    if cfg.IS_GITHUB_ACTIONS or not cfg.ENV_LOCAL_PATH.exists():
        return False
    lines = cfg.ENV_LOCAL_PATH.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(r"^\s*(?:export\s+)?PS2N_THREADS_ACCESS_TOKEN\s*=")
    updated_lines: List[str] = []
    changed = False
    for line in lines:
        if pattern.match(line):
            current_val = line.split("=", 1)[1].strip().strip('"').strip("'")
            if current_val != new_token:
                changed = True
            updated_lines.append(f"PS2N_THREADS_ACCESS_TOKEN={new_token}")
        else:
            updated_lines.append(line)
    if changed:
        cfg.ENV_LOCAL_PATH.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    return changed


def request_threads_token_refresh(current_token: str) -> Tuple[bool, str, int, str]:
    """Memanggil API Meta Threads untuk memperbaharui Long-Lived Token (+60 hari)."""
    try:
        resp = requests.get(
            THREADS_REFRESH_URL,
            params={"grant_type": "th_refresh_token", "access_token": current_token},
            timeout=25,
        )
        data = resp.json() if resp.text else {}
        if resp.status_code == 200 and data.get("access_token"):
            new_tok = str(data["access_token"]).strip()
            exp_sec = int(data.get("expires_in", 5184000))
            return True, new_tok, exp_sec, "OK"
        err_msg = data.get("error", {}).get("message", resp.text[:180])
        return False, "", 0, f"HTTP {resp.status_code}: {err_msg}"
    except Exception as exc:
        return False, "", 0, f"Ralat Rangkaian: {exc}"


def main() -> int:
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: AUTO-REFRESH TOKEN THREADS (T01)[/]\n"
            f"[dim]Kunci Redis Kekal: {REDIS_PERMANENT_KEY} (Tanpa TTL)[/]",
            border_style="bright_blue",
            box=box.DOUBLE,
        )
    )

    if not threads_redis.accounts:
        console.print("[bold red][GAGAL] Tiada konfigurasi Upstash Redis ditemui.[/]")
        return 1

    env_token = cfg.get_env("PS2N_THREADS_ACCESS_TOKEN")
    redis_rec = read_newest_record_from_redis()
    redis_token = str(redis_rec.get("access_token", "")).strip() if redis_rec else ""

    # Pilih sumber token aktif (utamakan rekod Redis jika masih sah)
    source_used = "ENV / SECRETS"
    active_token = env_token
    if redis_token:
        ok_redis, _ = verify_threads_token(redis_token)
        if ok_redis:
            active_token = redis_token
            source_used = "UPSTASH REDIS (KEKAL)"

    ok_before, profile_before = verify_threads_token(active_token)
    if not ok_before:
        console.print(f"[bold red][GAGAL] Token semasa tidak sah: {profile_before}[/]")
        return 1

    username = profile_before.get("username", "ps2retro.my")
    user_id = str(profile_before.get("id", cfg.get_env("PS2N_THREADS_USER_ID")))

    # Jalankan panggilan refresh_access_token ke Meta
    ref_ok, refreshed_token, expires_in, ref_note = request_threads_token_refresh(active_token)
    now_ts = int(time.time())
    now_myt = datetime.fromtimestamp(now_ts, tz=MYT)

    if ref_ok:
        ok_after, _ = verify_threads_token(refreshed_token)
        if not ok_after:
            console.print("[bold red][GAGAL] Token baharu gagal pengesahan /v1.0/me.[/]")
            return 1
        final_token = refreshed_token
        final_expires_in = expires_in
        refresh_status = "DIPERBAHARUI (+60 HARI)"
    else:
        # Jika token baru dijana (<24 jam) dan belum layak refresh, simpan token sah sedia ada
        final_token = active_token
        final_expires_in = int(redis_rec.get("expires_in", 5184000)) if redis_rec else 5184000
        refresh_status = f"KEKAL AKTIF ({ref_note})"

    exp_myt = now_myt + timedelta(seconds=final_expires_in)
    record_payload: Dict[str, Any] = {
        "platform": "threads",
        "username": username,
        "user_id": user_id,
        "app_id": cfg.get_env("PS2N_THREADS_APP_ID"),
        "access_token": final_token,
        "token_type": "long_lived_60d",
        "expires_in": final_expires_in,
        "refreshed_at_epoch": now_ts,
        "refreshed_at_myt": now_myt.strftime("%Y-%m-%d %H:%M:%S MYT"),
        "expires_at_epoch": now_ts + final_expires_in,
        "expires_at_myt": exp_myt.strftime("%Y-%m-%d %H:%M:%S MYT"),
        "persistent_no_ttl": True,
    }

    prev_backup = (
        redis_rec
        if (redis_rec and redis_rec.get("access_token") != final_token)
        else None
    )
    saved_shards, total_shards = save_permanent_record_to_redis(
        record_payload, previous_payload=prev_backup
    )
    if saved_shards == 0:
        console.print("[bold red][GAGAL] Gagal menyimpan token ke mana-mana shard Redis.[/]")
        return 1

    env_updated = sync_local_env_token(final_token)

    tbl = Table(
        title="RINGKASAN AUTO-REFRESH & STORAN KEKAL UPSTASH REDIS",
        box=box.ROUNDED,
        header_style="bold green",
        show_lines=True,
    )
    tbl.add_column("Komponen", style="bold white", width=28)
    tbl.add_column("Maklumat", style="cyan")

    tbl.add_row("Akaun Rasmi Threads", f"@{username} (ID: {user_id})")
    tbl.add_row("Sumber Token Dibaca", source_used)
    tbl.add_row("Status Refresh Meta", refresh_status)
    tbl.add_row("Token Aktif Terkini", mask_token(final_token))
    tbl.add_row("Anggaran Tarikh Luput", f"{record_payload['expires_at_myt']} (~{round(final_expires_in / 86400, 1)} hari)")
    tbl.add_row("Kunci Unik Redis", f"{REDIS_PERMANENT_KEY} (KEKAL / TIADA TTL)")
    tbl.add_row("Replikasi Shard Redis", f"{saved_shards} / {total_shards} shard berjaya disimpan")
    tbl.add_row(
        "Kemas Kini .env.local",
        "Dikemas kini ke token baharu" if env_updated else "Sudah sepadan / mod GitHub Actions",
    )
    console.print(tbl)
    return 0


if __name__ == "__main__":
    sys.exit(main())
