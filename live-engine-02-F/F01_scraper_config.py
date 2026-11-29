#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - KONFIGURASI PUSAT KATALOG SKRAPER PS2 (F01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F01_scraper_config.py
#
# FUNGSI UTAMA:
# 1. Konfigurasi terasing sepenuhnya untuk modul `live-engine-02-F` (F01..Fxx).
# 2. Memuatkan pemboleh ubah persekitaran `PS2ART_*` secara hibrid daripada:
#    - Local WSL: `/home/braderdin/ps2-retro-nostalgia/.env.local`
#    - GitHub Actions: Secrets (`PS2ART_B2_MULTI_ACCOUNTS`,
#      `PS2ART_REDIS_MULTI_ACCOUNTS`, `PS2ART_VECTOR_MULTI_ACCOUNTS`,
#      `CF_WORKER_B2_PROXY_STORAGE_02`, `PS2ART_PROXY_SECRET`)
# 3. Menyokong pengembangan akaun B2 masa hadapan (sehingga 50 baldi & pecahan
#    JSON `_V1`..`_V5`) sambil mengekalkan 10 Redis & 10 Vector.
# 4. Menguatkuasakan ambang amaran 9.0 GB, had berhenti muat naik 9.5 GB,
#    mod arkib kekal (tiada pemadaman fail), dan amaran terus ke Telegram.
# ==============================================================================

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import requests
from dotenv import load_dotenv
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

# ------------------------------------------------------------------------------
# 1. LALUAN DIREKTORI PROJEK & STORAN DATA SKRAPER
# ------------------------------------------------------------------------------
ENGINE_F_DIR: Path = Path(__file__).resolve().parent
PROJECT_ROOT: Path = ENGINE_F_DIR.parent

SCRAPER_DATA_DIR: Path = PROJECT_ROOT / "scraper-data"
SCRAPER_TEMP_DIR: Path = SCRAPER_DATA_DIR / "temp"
DATA_DIR: Path = PROJECT_ROOT / "data"
TEMP_DIR: Path = PROJECT_ROOT / "temp"

for _folder in (SCRAPER_DATA_DIR, SCRAPER_TEMP_DIR, DATA_DIR, TEMP_DIR):
    _folder.mkdir(parents=True, exist_ok=True)

# Pangkalan data katalog induk & lejar arkib B2 PS2ART (< 26 MB setiap satu)
CATALOG_MASTER_DB_PATH: Path = SCRAPER_DATA_DIR / "ps2_games_master_catalog.db"
PS2ART_LEDGER_DB_PATH: Path = SCRAPER_DATA_DIR / "ps2art_b2_catalog_ledger.db"

# ------------------------------------------------------------------------------
# 2. MUAT PEMBOLEH UBAH PERSEKITARAN (.env.local vs GITHUB ACTIONS)
# ------------------------------------------------------------------------------
ENV_LOCAL_PATH: Path = PROJECT_ROOT / ".env.local"
IS_GITHUB_ACTIONS: bool = os.getenv("GITHUB_ACTIONS", "").lower() == "true"

if ENV_LOCAL_PATH.exists():
    load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=False)
else:
    load_dotenv(override=False)


def get_env(key: str, default: str = "") -> str:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().strip('"').strip("'")


# ------------------------------------------------------------------------------
# 3. HAD KAPASITI SELAMAT B2 (AMARAN 9.0 GB | BERHENTI 9.5 GB) & SQLITE
# ------------------------------------------------------------------------------
PERMANENT_ARCHIVE_MODE: bool = True
ALLOW_REMOTE_DELETE: bool = False

B2_WARN_GB_PER_ACCOUNT: float = 9.0
B2_HARD_STOP_GB_PER_ACCOUNT: float = 9.5
B2_CEILING_GB_PER_ACCOUNT: float = 10.0

B2_WARN_BYTES_PER_ACCOUNT: int = int(B2_WARN_GB_PER_ACCOUNT * (1024**3))
B2_HARD_STOP_BYTES_PER_ACCOUNT: int = int(B2_HARD_STOP_GB_PER_ACCOUNT * (1024**3))
B2_CEILING_BYTES_PER_ACCOUNT: int = int(B2_CEILING_GB_PER_ACCOUNT * (1024**3))

# Had selamat muat naik per fail untuk Cloudflare Worker (had mutlak 100 MB)
CF_WORKER_MAX_UPLOAD_BYTES: int = 95 * 1024 * 1024

# Had selamat saiz fail SQLite untuk GitHub (< 30 MB)
SQLITE_MAX_SAFE_BYTES: int = 26 * 1024 * 1024
SQLITE_MAX_ARCHIVE_SHARDS: int = 8

# Had selamat operasi harian Upstash Free-Tier (10 akaun)
REDIS_SAFE_DAILY_CMDS_PER_ACCOUNT: int = 8500
REDIS_MAX_MEMORY_BYTES: int = 256 * 1024 * 1024
VECTOR_SAFE_DAILY_QUERIES_PER_ACCOUNT: int = 8500
VECTOR_MAX_RECORDS_PER_ACCOUNT: int = 9500

# ------------------------------------------------------------------------------
# 4. KONFIGURASI CLOUDFLARE WORKER B2 PROXY 02 (KHUSUS KATALOG SKRAPER)
# ------------------------------------------------------------------------------
CF_WORKER_B2_PROXY_STORAGE_02: str = get_env(
    "CF_WORKER_B2_PROXY_STORAGE_02",
    "https://ps2art-skraper-b2-proxy.braderdinphoto002.workers.dev",
).rstrip("/")
PS2ART_PROXY_SECRET: str = get_env("PS2ART_PROXY_SECRET")

# ------------------------------------------------------------------------------
# 5. KONFIGURASI FACEBOOK / META GRAPH API & MODEL GGUF
# ------------------------------------------------------------------------------
PS2N_FB_APP_ID: str = get_env("PS2N_FB_APP_ID")
PS2N_FB_APP_SECRET: str = get_env("PS2N_FB_APP_SECRET")
PS2N_FB_PAGE_ID: str = get_env("PS2N_FB_PAGE_ID")
PS2N_FB_PAGE_TOKEN: str = get_env("PS2N_FB_PAGE_TOKEN")
PS2N_FB_GRAPH_VERSION: str = get_env("PS2N_FB_GRAPH_VERSION", "v26.0")
PS2N_FB_GRAPH_BASE: str = f"https://graph.facebook.com/{PS2N_FB_GRAPH_VERSION}"

PS2N_SHOPEE_STORE_URL: str = get_env("PS2N_SHOPEE_STORE_URL", "https://my.shp.ee/ChYR95yu")
PS2N_SHOPEE_MC_URL: str = get_env("PS2N_SHOPEE_MC_URL", PS2N_SHOPEE_STORE_URL)
PS2N_SHOPEE_PENDRIVE_URL: str = get_env("PS2N_SHOPEE_PENDRIVE_URL", PS2N_SHOPEE_STORE_URL)

HF_REPO_ID: str = get_env("PS2N_HF_REPO_ID", "unsloth/Qwen3.5-4B-GGUF")
HF_MODEL_FILENAME: str = get_env("PS2N_HF_MODEL_FILENAME", "Qwen3.5-4B-Q4_K_M.gguf")
HF_MMPROJ_FILENAME: str = get_env("PS2N_HF_MMPROJ_FILENAME", "mmproj-F16.gguf")

PS2N_LOCAL_GGUF_DIR: Path = Path(get_env("PS2N_LOCAL_GGUF_DIR", "/home/braderdin/X-HF-model-gguf"))
PS2N_LOCAL_LLM_MODEL: Path = Path(get_env("PS2N_LOCAL_LLM_MODEL", str(PS2N_LOCAL_GGUF_DIR / HF_MODEL_FILENAME)))
PS2N_LOCAL_LLM_MMPROJ: Path = Path(get_env("PS2N_LOCAL_LLM_MMPROJ", str(PS2N_LOCAL_GGUF_DIR / HF_MMPROJ_FILENAME)))


def resolve_gguf_paths() -> Dict[str, Any]:
    local_ready = PS2N_LOCAL_LLM_MODEL.exists() and PS2N_LOCAL_LLM_MMPROJ.exists()
    return {
        "mode": "local_disk" if local_ready else "huggingface_cache",
        "local_ready": local_ready,
        "model_path": str(PS2N_LOCAL_LLM_MODEL),
        "mmproj_path": str(PS2N_LOCAL_LLM_MMPROJ),
        "hf_repo_id": HF_REPO_ID,
        "hf_model_filename": HF_MODEL_FILENAME,
        "hf_mmproj_filename": HF_MMPROJ_FILENAME,
    }


# ------------------------------------------------------------------------------
# 6. PENGEKSTRAKAN MULTI-AKAUN PS2ART (B2, UPSTASH REDIS & UPSTASH VECTOR)
# ------------------------------------------------------------------------------
def _parse_json_secret(env_key: str) -> List[Dict[str, Any]]:
    raw = get_env(env_key)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except Exception as exc:
        console.print(f"[bold yellow]⚠️ Amaran JSON tidak sah pada {env_key}: {exc}[/bold yellow]")
    return []


def get_ps2art_b2_accounts(max_scan: int = 50) -> List[Dict[str, Any]]:
    """
    Mengekstrak senarai akaun Backblaze B2 khusus katalog Skraper PS2.
    Menyokong:
    - GitHub Secret / Env: `PS2ART_B2_MULTI_ACCOUNTS` (serta `_V1`..`_V5` untuk penambahan masa depan)
    - Local `.env.local`: `PS2ART_B2_ACC1_KEY_ID` .. `PS2ART_B2_ACC50_KEY_ID`
    """
    accounts: List[Dict[str, Any]] = []
    seen_buckets = set()

    combined_json: List[Dict[str, Any]] = []
    for k in (
        "PS2ART_B2_MULTI_ACCOUNTS",
        "PS2ART_B2_MULTI_ACCOUNTS_V1",
        "PS2ART_B2_MULTI_ACCOUNTS_V2",
        "PS2ART_B2_MULTI_ACCOUNTS_V3",
        "PS2ART_B2_MULTI_ACCOUNTS_V4",
        "PS2ART_B2_MULTI_ACCOUNTS_V5",
    ):
        combined_json.extend(_parse_json_secret(k))

    if combined_json:
        for idx, item in enumerate(combined_json, 1):
            key_id = str(item.get("key_id", "")).strip()
            app_key = str(item.get("app_key", "")).strip()
            bucket_name = str(item.get("bucket_name", "")).strip()
            if key_id and app_key and bucket_name and bucket_name.lower() not in seen_buckets:
                seen_buckets.add(bucket_name.lower())
                accounts.append({
                    "index": int(item.get("index", idx)),
                    "bucket_name": bucket_name,
                    "bucket_id": str(item.get("bucket_id", "")).strip(),
                    "key_name": str(item.get("key_name", f"key-{idx:03d}-ps2art-bot-din")).strip(),
                    "key_id": key_id,
                    "app_key": app_key,
                    "endpoint": str(item.get("endpoint", "s3.us-west-004.backblazeb2.com")).strip(),
                })
        if accounts:
            accounts.sort(key=lambda x: x["index"])
            return accounts

    for idx in range(1, max_scan + 1):
        for fmt in (f"{idx}", f"{idx:02d}", f"{idx:03d}"):
            pfx = f"PS2ART_B2_ACC{fmt}_"
            key_id = get_env(f"{pfx}KEY_ID")
            app_key = get_env(f"{pfx}APP_KEY")
            bucket_name = get_env(f"{pfx}BUCKET_NAME")
            if key_id and app_key and bucket_name and bucket_name.lower() not in seen_buckets:
                seen_buckets.add(bucket_name.lower())
                accounts.append({
                    "index": len(accounts) + 1,
                    "bucket_name": bucket_name,
                    "bucket_id": get_env(f"{pfx}BUCKET_ID"),
                    "key_name": get_env(f"{pfx}KEY_NAME", f"key-{idx:03d}-ps2art-bot-din"),
                    "key_id": key_id,
                    "app_key": app_key,
                    "endpoint": get_env(f"{pfx}S3_API_ENDPOINT", "s3.us-west-004.backblazeb2.com"),
                })
                break
    return accounts


def get_ps2art_redis_accounts(max_scan: int = 10) -> List[Dict[str, Any]]:
    """
    Mengekstrak 10 akaun Upstash Redis khusus katalog PS2ART.
    Keutamaan 1: `PS2ART_REDIS_MULTI_ACCOUNTS`
    Keutamaan 2: `.env.local` (`PS2ART_REDIS_01_REST_URL` .. `10`)
    """
    accounts: List[Dict[str, Any]] = []
    json_items = _parse_json_secret("PS2ART_REDIS_MULTI_ACCOUNTS")
    if json_items:
        for idx, item in enumerate(json_items, 1):
            url = str(item.get("url") or item.get("redis_rest_url") or "").strip().rstrip("/")
            token = str(item.get("token") or item.get("redis_rest_token") or "").strip()
            if url and token:
                accounts.append({
                    "index": int(item.get("index", idx)),
                    "url": url,
                    "token": token,
                    "tcp_url": str(item.get("tcp_url", "")).strip(),
                })
        if accounts:
            accounts.sort(key=lambda x: x["index"])
            return accounts

    for idx in range(1, max_scan + 1):
        for fmt in (f"{idx:02d}", f"{idx}", f"{idx:03d}"):
            url = get_env(f"PS2ART_REDIS_{fmt}_REST_URL").rstrip("/")
            token = get_env(f"PS2ART_REDIS_{fmt}_REST_TOKEN")
            if url and token:
                accounts.append({
                    "index": len(accounts) + 1,
                    "url": url,
                    "token": token,
                    "tcp_url": get_env(f"PS2ART_REDIS_{fmt}_TCP_URL"),
                })
                break
    return accounts


def get_ps2art_vector_accounts(max_scan: int = 10) -> List[Dict[str, Any]]:
    """
    Mengekstrak 10 akaun Upstash Vector khusus katalog PS2ART.
    Keutamaan 1: `PS2ART_VECTOR_MULTI_ACCOUNTS`
    Keutamaan 2: `.env.local` (`PS2ART_VECTOR_01_REST_URL` .. `10`)
    """
    accounts: List[Dict[str, Any]] = []
    json_items = _parse_json_secret("PS2ART_VECTOR_MULTI_ACCOUNTS")
    if json_items:
        for idx, item in enumerate(json_items, 1):
            url = str(item.get("url") or "").strip().rstrip("/")
            token = str(item.get("token") or "").strip()
            if url and token:
                accounts.append({
                    "index": int(item.get("index", idx)),
                    "url": url,
                    "token": token,
                })
        if accounts:
            accounts.sort(key=lambda x: x["index"])
            return accounts

    for idx in range(1, max_scan + 1):
        for fmt in (f"{idx:02d}", f"{idx}", f"{idx:03d}"):
            url = get_env(f"PS2ART_VECTOR_{fmt}_REST_URL").rstrip("/")
            token = get_env(f"PS2ART_VECTOR_{fmt}_REST_TOKEN")
            if url and token:
                accounts.append({
                    "index": len(accounts) + 1,
                    "url": url,
                    "token": token,
                })
                break
    return accounts


# ------------------------------------------------------------------------------
# 7. PENGHANTAR NOTIFIKASI AMARAN STORAN KE TELEGRAM (9.0 GB & 9.5 GB)
# ------------------------------------------------------------------------------
def send_ps2art_telegram_alert(title: str, body: str) -> bool:
    """
    Menghantar amaran segera ke Telegram Admin menggunakan `TELEGRAM_ALL_KEY_JSON`
    apabila mana-mana baldi B2 PS2ART mencecah 9.0 GB (Amaran) atau 9.5 GB (Berhenti).
    """
    raw_tg = get_env("TELEGRAM_ALL_KEY_JSON")
    if not raw_tg:
        console.print(f"[yellow]⚠️ Amaran Telegram tidak dihantar (TELEGRAM_ALL_KEY_JSON tiada): {title}[/yellow]")
        return False

    try:
        tg_cfg = json.loads(raw_tg)
        bot_token = str(
            tg_cfg.get("bot_token")
            or tg_cfg.get("token")
            or tg_cfg.get("TELEGRAM_BOT_TOKEN")
            or ""
        ).strip()

        chat_ids: List[str] = []
        for k in ("dm_chat_id", "admin_chat_id", "default_channel_id", "channel_id", "chat_id"):
            val = str(tg_cfg.get(k) or "").strip()
            if val and val not in chat_ids:
                chat_ids.append(val)

        channels_map = tg_cfg.get("channels")
        if isinstance(channels_map, dict):
            for c_val in channels_map.values():
                s_val = str(c_val or "").strip()
                if s_val and s_val not in chat_ids:
                    chat_ids.append(s_val)

        if not bot_token or not chat_ids:
            return False

        full_text = f"🚨 *{title}*\n\n{body}"
        sent_any = False
        for cid in chat_ids[:2]:
            resp = requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={
                    "chat_id": cid,
                    "text": full_text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if resp.status_code == 200:
                sent_any = True
        return sent_any
    except Exception as exc:
        console.print(f"[yellow]⚠️ Ralat menghantar notifikasi Telegram PS2ART: {exc}[/yellow]")
        return False


PS2ART_B2_ACCOUNTS: List[Dict[str, Any]] = get_ps2art_b2_accounts()
PS2ART_REDIS_ACCOUNTS: List[Dict[str, Any]] = get_ps2art_redis_accounts()
PS2ART_VECTOR_ACCOUNTS: List[Dict[str, Any]] = get_ps2art_vector_accounts()


# ------------------------------------------------------------------------------
# 8. DIAGNOSTIK KENDIRI (APABILA DIJALANKAN SECARA TERUS)
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    mode_label = "GITHUB ACTIONS (SECRETS)" if IS_GITHUB_ACTIONS else "LOCAL WSL (.env.local)"
    gguf_info = resolve_gguf_paths()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PS2ART SCRAPER CENTRAL CONFIG (F01)[/bold cyan]\n"
            f"[dim]Mod Persekitaran: {mode_label} | Engine Dir: {ENGINE_F_DIR}[/dim]",
            border_style="cyan",
        )
    )

    tbl = Table(box=box.ROUNDED, header_style="bold magenta")
    tbl.add_column("Komponen Konfigurasi (PS2ART)", style="bold white")
    tbl.add_column("Nilai / Laluan", style="cyan")
    tbl.add_column("Status", justify="center")

    tbl.add_row("Folder Data Skraper", str(SCRAPER_DATA_DIR), "[green]SEDIA[/green]")
    tbl.add_row("Katalog Induk Game PS2", str(CATALOG_MASTER_DB_PATH.name), "[green]SEDIA[/green]")
    tbl.add_row("Lejar Arkib B2 PS2ART", str(PS2ART_LEDGER_DB_PATH.name), "[green]SEDIA[/green]")
    tbl.add_row(
        "Polisi Storan & Had Selamat",
        f"Kekal (No-Delete) | Amaran: {B2_WARN_GB_PER_ACCOUNT} GB | Berhenti: {B2_HARD_STOP_GB_PER_ACCOUNT} GB",
        "[bold green]AKTIF[/bold green]",
    )
    tbl.add_row(
        "Cloudflare Worker Proxy 02",
        CF_WORKER_B2_PROXY_STORAGE_02,
        "[bold green]OK[/bold green]" if PS2ART_PROXY_SECRET else "[bold red]TIADA SECRET[/bold red]",
    )
    tbl.add_row(
        "Backblaze B2 (PS2ART)",
        f"{len(PS2ART_B2_ACCOUNTS)} baldi ({len(PS2ART_B2_ACCOUNTS) * B2_HARD_STOP_GB_PER_ACCOUNT:.1f} GB had selamat)",
        "[bold green]10/10[/bold green]" if len(PS2ART_B2_ACCOUNTS) >= 10 else f"[yellow]{len(PS2ART_B2_ACCOUNTS)}[/yellow]",
    )
    tbl.add_row(
        "Upstash Redis (PS2ART)",
        f"{len(PS2ART_REDIS_ACCOUNTS)} shard ({len(PS2ART_REDIS_ACCOUNTS) * 10000:,} cmds/hari)",
        "[bold green]10/10[/bold green]" if len(PS2ART_REDIS_ACCOUNTS) == 10 else f"[yellow]{len(PS2ART_REDIS_ACCOUNTS)}[/yellow]",
    )
    tbl.add_row(
        "Upstash Vector (PS2ART)",
        f"{len(PS2ART_VECTOR_ACCOUNTS)} indeks ({len(PS2ART_VECTOR_ACCOUNTS) * 10000:,} carian/hari)",
        "[bold green]10/10[/bold green]" if len(PS2ART_VECTOR_ACCOUNTS) == 10 else f"[yellow]{len(PS2ART_VECTOR_ACCOUNTS)}[/yellow]",
    )
    tbl.add_row(
        "Telegram Alert (9GB / 9.5GB)",
        "TELEGRAM_ALL_KEY_JSON",
        "[bold green]AKTIF[/bold green]" if get_env("TELEGRAM_ALL_KEY_JSON") else "[yellow]TIADA[/yellow]",
    )
    tbl.add_row(
        "Local LLM GGUF",
        f"{gguf_info['mode']} -> {Path(gguf_info['model_path']).name}",
        "[bold green]FAIL WUJUD[/bold green]" if gguf_info["local_ready"] else "[yellow]HF CACHE MODE[/yellow]",
    )

    console.print(tbl)