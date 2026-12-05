#!/usr/bin/env python3
"""
T02_threads_config_loader.py
Modul Konfigurasi & Pengurus Kredensial Hibrid Threads (@ps2retro.my).
- Larian Tempatan (WSL): Semak token .env.local dahulu; jika mati/tamat tempoh,
  tarik token aktif daripada Upstash Redis (REDIS_ACCOUNTS_JSON) dan kemas kini
  .env.local secara automatik.
- Larian GitHub Actions: Utamakan token terkini daripada Upstash Redis, dengan
  keupayaan pilihan mengemas kini GitHub Repository Secret melalui REST API + PyNaCl.
"""

import base64
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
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

THREADS_GRAPH_VERSION = "v1.0"
THREADS_GRAPH_BASE = f"https://graph.threads.net/{THREADS_GRAPH_VERSION}"
THREADS_REFRESH_URL = "https://graph.threads.net/refresh_access_token"

REDIS_AUTH_NAMESPACE = "ps2n_threads_auth"
REDIS_PERMANENT_KEY = "ps2n_threads_auth:active_token_permanent"

GITHUB_REPO_FULL = "braderdin/ps2-retro-nostalgia"
GITHUB_SECRET_NAME = "PS2N_THREADS_ACCESS_TOKEN"

console = Console()
threads_auth_redis = PS2RedisShardedManager(
    accounts=cfg.REDIS_ACCOUNTS,
    namespace=REDIS_AUTH_NAMESPACE,
    timeout=12.0,
)


@dataclass
class ThreadsCredentials:
    access_token: str
    app_id: str
    app_secret: str
    user_id: str
    username: str
    source: str
    env_updated: bool = False
    gh_secret_status: str = "Tidak dijalankan"


def mask_secret(val: str, keep_start: int = 10, keep_end: int = 8) -> str:
    clean = (val or "").strip()
    if len(clean) <= keep_start + keep_end:
        return "<KOSONG>" if not clean else "*" * len(clean)
    return f"{clean[:keep_start]}...{clean[-keep_end:]}"


def verify_threads_token(token: str) -> Tuple[bool, Dict[str, Any]]:
    """Menguji kesahihan token Threads pada endpoint /v1.0/me."""
    clean = (token or "").strip()
    if len(clean) < 25 or set(clean.lower()) <= {"x"}:
        return False, {"error": "Token kosong atau placeholder"}
    try:
        resp = requests.get(
            f"{THREADS_GRAPH_BASE}/me",
            params={"fields": "id,username", "access_token": clean},
            timeout=15,
        )
        data = resp.json() if resp.text else {}
        if resp.status_code == 200 and "id" in data:
            return True, data
        return False, {"http_status": resp.status_code, "detail": data}
    except Exception as exc:
        return False, {"network_error": str(exc)}


def fetch_token_record_from_redis() -> Optional[Dict[str, Any]]:
    """Membaca rekod token kekal paling baharu daripada kolam REDIS_ACCOUNTS_JSON."""
    if not threads_auth_redis.accounts:
        return None
    records: List[Dict[str, Any]] = []
    for shard in threads_auth_redis.accounts:
        ok, raw = threads_auth_redis.execute_command(
            shard, "GET", REDIS_PERMANENT_KEY, track_ops=False
        )
        if ok and raw:
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict) and parsed.get("access_token"):
                    records.append(parsed)
            except Exception:
                continue
    if not records:
        return None
    records.sort(key=lambda r: int(r.get("refreshed_at_epoch", 0)), reverse=True)
    return records[0]


def update_local_env_keys(new_token: str, user_id: str = "") -> bool:
    """Mengemas kini PS2N_THREADS_ACCESS_TOKEN (dan USER_ID jika perlu) dalam .env.local."""
    if cfg.IS_GITHUB_ACTIONS or not cfg.ENV_LOCAL_PATH.exists():
        return False
    lines = cfg.ENV_LOCAL_PATH.read_text(encoding="utf-8").splitlines()
    updates = {"PS2N_THREADS_ACCESS_TOKEN": new_token.strip()}
    if user_id.strip():
        updates["PS2N_THREADS_USER_ID"] = user_id.strip()

    changed = False
    seen = set()
    out_lines: List[str] = []
    for line in lines:
        matched_key = None
        for k in updates:
            if re.match(rf"^\s*(?:export\s+)?{re.escape(k)}\s*=", line):
                matched_key = k
                break
        if matched_key:
            seen.add(matched_key)
            old_val = line.split("=", 1)[1].strip().strip('"').strip("'")
            if old_val != updates[matched_key]:
                changed = True
            out_lines.append(f"{matched_key}={updates[matched_key]}")
        else:
            out_lines.append(line)

    for k, v in updates.items():
        if k not in seen and v:
            out_lines.append(f"{k}={v}")
            changed = True

    if changed:
        cfg.ENV_LOCAL_PATH.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return changed


def update_github_repo_secret(
    secret_value: str,
    secret_name: str = GITHUB_SECRET_NAME,
    repo_full: str = GITHUB_REPO_FULL,
) -> Tuple[bool, str]:
    """
    Menyulitkan nilai token menggunakan kunci awam GitHub Actions (PyNaCl SealedBox)
    dan mengemas kini Repository Secret melalui GitHub REST API menggunakan GH_PAT.
    """
    gh_pat = cfg.get_env("GH_PAT") or cfg.get_env("PS2N_GH_PAT")
    if not gh_pat:
        return False, "GH_PAT tiada dalam persekitaran"

    try:
        from nacl import encoding, public
    except ImportError:
        return False, "Pustaka PyNaCl belum dipasang (pip install pynacl)"

    headers = {
        "Authorization": f"Bearer {gh_pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        pk_resp = requests.get(
            f"https://api.github.com/repos/{repo_full}/actions/secrets/public-key",
            headers=headers,
            timeout=15,
        )
        if pk_resp.status_code != 200:
            return False, f"Gagal ambil public-key GitHub (HTTP {pk_resp.status_code})"

        pk_data = pk_resp.json()
        public_key = public.PublicKey(
            pk_data["key"].encode("utf-8"), encoding.Base64Encoder()
        )
        sealed_box = public.SealedBox(public_key)
        encrypted_b64 = base64.b64encode(
            sealed_box.encrypt(secret_value.encode("utf-8"))
        ).decode("utf-8")

        put_resp = requests.put(
            f"https://api.github.com/repos/{repo_full}/actions/secrets/{secret_name}",
            headers=headers,
            json={"encrypted_value": encrypted_b64, "key_id": pk_data["key_id"]},
            timeout=15,
        )
        if put_resp.status_code in (201, 204):
            return True, f"GitHub Secret {secret_name} berjaya dikemas kini"
        return False, f"Gagal PUT Secret (HTTP {put_resp.status_code}): {put_resp.text[:120]}"
    except Exception as exc:
        return False, f"Ralat kemas kini GitHub Secret: {exc}"


def load_threads_credentials(sync_gh_secret: bool = False) -> ThreadsCredentials:
    """
    Memuatkan kelayakan Threads mengikut mod persekitaran:
    1. WSL Tempatan: Semak .env.local dahulu -> jika mati, ambil dari Redis & tulis ke .env.local.
    2. GitHub Actions: Ambil dari Redis dahulu -> fallback ke GitHub Secrets jika perlu.
    """
    app_id = cfg.get_env("PS2N_THREADS_APP_ID")
    app_secret = cfg.get_env("PS2N_THREADS_APP_SECRET")
    env_user_id = cfg.get_env("PS2N_THREADS_USER_ID")
    env_token = cfg.get_env("PS2N_THREADS_ACCESS_TOKEN")

    active_token = ""
    live_uid = env_user_id
    username = "ps2retro.my"
    source_label = ""
    env_updated = False

    if cfg.IS_GITHUB_ACTIONS:
        # Mod GitHub Actions: Utamakan token kekal dalam Upstash Redis
        redis_rec = fetch_token_record_from_redis()
        redis_tok = str(redis_rec.get("access_token", "")).strip() if redis_rec else ""
        if redis_tok:
            ok_r, prof_r = verify_threads_token(redis_tok)
            if ok_r:
                active_token = redis_tok
                live_uid = str(prof_r.get("id", env_user_id))
                username = prof_r.get("username", username)
                source_label = "UPSTASH REDIS (REDIS_ACCOUNTS_JSON)"

        if not active_token and env_token:
            ok_e, prof_e = verify_threads_token(env_token)
            if ok_e:
                active_token = env_token
                live_uid = str(prof_e.get("id", env_user_id))
                username = prof_e.get("username", username)
                source_label = "GITHUB SECRETS (FALLBACK)"
    else:
        # Mod WSL Tempatan: Semak .env.local dahulu; jika mati baru baca Redis & pulihkan .env.local
        ok_local, prof_local = verify_threads_token(env_token)
        if ok_local:
            active_token = env_token
            live_uid = str(prof_local.get("id", env_user_id))
            username = prof_local.get("username", username)
            source_label = "LOCAL .env.local (MASIH HIDUP)"
        else:
            redis_rec = fetch_token_record_from_redis()
            redis_tok = str(redis_rec.get("access_token", "")).strip() if redis_rec else ""
            ok_r, prof_r = verify_threads_token(redis_tok)
            if ok_r:
                active_token = redis_tok
                live_uid = str(prof_r.get("id", env_user_id))
                username = prof_r.get("username", username)
                source_label = "UPSTASH REDIS -> AUTO-KEMAS KINI .env.local"
                env_updated = update_local_env_keys(active_token, user_id=live_uid)

    if not active_token:
        raise RuntimeError(
            "Semua sumber token Threads (.env.local & Upstash Redis) gagal atau tamat tempoh."
        )

    gh_status = "Tidak diminta"
    if sync_gh_secret and active_token != env_token:
        _, gh_status = update_github_repo_secret(active_token)
    elif sync_gh_secret:
        gh_status = "Token Secret sudah sepadan"

    return ThreadsCredentials(
        access_token=active_token,
        app_id=app_id,
        app_secret=app_secret,
        user_id=live_uid,
        username=username,
        source=source_label,
        env_updated=env_updated,
        gh_secret_status=gh_status,
    )


if __name__ == "__main__":
    creds = load_threads_credentials(sync_gh_secret=False)
    tbl = Table(
        title="T02 :: PENGESAHAN KONFIGURASI & KELAYAKAN THREADS",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    tbl.add_column("Medan Konfigurasi", style="bold white", width=28)
    tbl.add_column("Nilai / Status", style="green")

    tbl.add_row(
        "Mod Persekitaran",
        "GITHUB ACTIONS" if cfg.IS_GITHUB_ACTIONS else "LOCAL WSL (.env.local)",
    )
    tbl.add_row("Sumber Token Digunakan", creds.source)
    tbl.add_row("Akaun Rasmi Threads", f"@{creds.username} (ID: {creds.user_id})")
    tbl.add_row("PS2N_THREADS_ACCESS_TOKEN", mask_secret(creds.access_token))
    tbl.add_row("PS2N_THREADS_APP_ID", creds.app_id or "<TIADA>")
    tbl.add_row("PS2N_THREADS_APP_SECRET", mask_secret(creds.app_secret, 6, 6))
    tbl.add_row("Shard Redis Aktif", f"{len(threads_auth_redis.accounts)} shard (REDIS_ACCOUNTS_JSON)")
    tbl.add_row("Auto-Pulih .env.local", "Ya (Dikemas kini)" if creds.env_updated else "Tidak perlu")
    console.print(Panel.fit(tbl, border_style="bright_blue"))
