#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 09: UJIAN RINGAN HF VAULT & SPACE
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp09_hf_vault_and_space_test.py
# FUNGSI: Membaca HF_TOKEN dari .env.local, menguji ping Cloudflare Worker,
#         mengesahkan capaian HTTP Range (1 KB) ke-5 model terpilih dalam repo
#         persendirian braderdin007/chibi-models-vault, dan menyemak status
#         cache serta FIFO Queue pada Space braderdin007/mini-engine.
# ==============================================================================

import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import json
import time
import urllib.error
import urllib.request
from datetime import datetime

from dotenv import load_dotenv
from huggingface_hub import HfApi, hf_hub_url
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

ENV_FILE = _PROJECT_ROOT / ".env.local"
VAULT_REPO = "braderdin007/chibi-models-vault"
SPACE_REPO = "braderdin007/mini-engine"
SPACE_URL = "https://braderdin007-mini-engine.hf.space"
WORKER_URL = "https://hf-mini-engine-keepalive.salwaweng.workers.dev"

SELECTED_5_MODELS = [
    ("Z03 Text Encoder", "Qwen3-4B-Q4_K_M.gguf"),
    ("Z04 Denoiser", "flux-2-klein-4b-Q4_K_M.gguf"),
    ("Z05 VAE", "flux2-vae.safetensors"),
    ("Z06 LoRA Consistency", "xocialize__f2k_4B_consist_20260314.safetensors"),
    ("Z07 Upscaler 4x", "ximso__RealESRGAN_x4plus_anime_6B.pth"),
]


def load_hf_token() -> str:
    load_dotenv(ENV_FILE, override=True)
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise RuntimeError(f"HF_TOKEN tidak ditemui dalam {ENV_FILE}")
    return token


def test_cloudflare_worker(worker_url: str) -> dict:
    t0 = time.perf_counter()
    req = urllib.request.Request(worker_url, headers={"User-Agent": "PS2N-EXP09-Test/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            body["http_code"] = resp.status
            body["client_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return body
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "client_ms": round((time.perf_counter() - t0) * 1000, 1),
        }


def test_5_models_via_hf_token(token: str) -> list:
    api = HfApi(token=token)
    whoami = api.whoami()
    console.print(
        f"  [green]✔[/green] Autentikasi HF berjaya sebagai: [bold]{whoami.get('name')}[/bold] "
        f"(Jenis token: {whoami.get('auth', {}).get('type', 'unknown')})"
    )

    repo_files = set(api.list_repo_files(repo_id=VAULT_REPO, repo_type="model"))
    results = []

    for label, fname in SELECTED_5_MODELS:
        t0 = time.perf_counter()
        if fname not in repo_files:
            results.append(
                {
                    "role": label,
                    "file": fname,
                    "ok": False,
                    "size_mb": 0.0,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "detail": "Tidak ditemui dalam repo",
                }
            )
            continue

        file_url = hf_hub_url(repo_id=VAULT_REPO, filename=fname, repo_type="model")
        req = urllib.request.Request(
            file_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Range": "bytes=0-1023",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                chunk = resp.read()
                content_range = resp.headers.get("Content-Range", "")
                total_bytes = 0
                if "/" in content_range:
                    try:
                        total_bytes = int(content_range.rsplit("/", 1)[1])
                    except ValueError:
                        total_bytes = 0
                size_mb = round(total_bytes / (1024 ** 2), 1) if total_bytes else 0.0
                results.append(
                    {
                        "role": label,
                        "file": fname,
                        "ok": resp.status in (200, 206) and len(chunk) > 0,
                        "size_mb": size_mb,
                        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                        "detail": f"HTTP {resp.status} ({len(chunk)}B header stream OK)",
                    }
                )
        except Exception as exc:
            results.append(
                {
                    "role": label,
                    "file": fname,
                    "ok": False,
                    "size_mb": 0.0,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "detail": f"Ralat: {exc}",
                }
            )
    return results


def test_space_runtime_and_cache(token: str, wait_sec: int = 90) -> dict:
    api = HfApi(token=token)
    deadline = time.time() + wait_sec
    stage = "UNKNOWN"

    while True:
        runtime = api.get_space_runtime(repo_id=SPACE_REPO)
        stage = str(runtime.stage)
        if stage == "RUNNING" or time.time() >= deadline:
            break
        console.print(f"  [yellow]⏳ Space {SPACE_REPO} sedang '{stage}', menunggu 5s...[/yellow]")
        time.sleep(5)

    out = {"space_repo": SPACE_REPO, "runtime_stage": stage, "health_payload": None}
    if stage != "RUNNING":
        return out

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    for prefix in ("/gradio_api/call/health", "/call/health"):
        try:
            call_req = urllib.request.Request(
                f"{SPACE_URL}{prefix}",
                data=json.dumps({"data": []}).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            with urllib.request.urlopen(call_req, timeout=20) as resp:
                event_id = json.loads(resp.read().decode("utf-8")).get("event_id")

            if event_id:
                res_req = urllib.request.Request(
                    f"{SPACE_URL}{prefix}/{event_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urllib.request.urlopen(res_req, timeout=90) as sresp:
                    raw_sse = sresp.read().decode("utf-8", errors="ignore")
                    for line in raw_sse.splitlines():
                        if line.startswith("data: "):
                            parsed = json.loads(line[6:])
                            if isinstance(parsed, list) and parsed:
                                out["health_payload"] = parsed[0]
                                return out
        except Exception as exc:
            out["health_error"] = str(exc)

    return out


def main() -> None:
    console.print(
        Panel.fit(
            "[bold white]EKSPERIMEN 09 :: UJIAN RINGAN 5 MODEL HF VAULT & SPACE MINI-ENGINE[/bold white]\n"
            f"[dim]Masa: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Sumber Token: {ENV_FILE}[/dim]",
            border_style="bright_cyan",
        )
    )

    # 1. Baca HF_TOKEN dari .env.local
    token = load_hf_token()
    masked = f"{token[:7]}...{token[-4:]}"
    console.print(f"\n[bold cyan][1/4] Token HF dibaca dari .env.local:[/bold cyan] [green]{masked}[/green]")

    # 2. Uji panggilan ringan ke-5 model menggunakan HF_TOKEN
    console.print(f"\n[bold cyan][2/4] Menguji capaian berpagar HF_TOKEN ke-5 model di {VAULT_REPO}...[/bold cyan]")
    model_rows = test_5_models_via_hf_token(token)

    tbl = Table(title=f"Status 5 Model Terpilih ({VAULT_REPO})")
    tbl.add_column("Peranan", style="cyan")
    tbl.add_column("Nama Fail Model", style="white")
    tbl.add_column("Saiz", justify="right", style="yellow")
    tbl.add_column("Respons", justify="right", style="magenta")
    tbl.add_column("Status", style="green")

    for r in model_rows:
        status_txt = f"[green]✔ {r['detail']}[/green]" if r["ok"] else f"[red]✘ {r['detail']}[/red]"
        tbl.add_row(r["role"], r["file"], f"{r['size_mb']} MB", f"{r['latency_ms']} ms", status_txt)
    console.print(tbl)

    # 3. Semak status Space mini-engine & cache dalaman
    console.print(f"\n[bold cyan][3/4] Menyemak runtime & cache 5 model di Space {SPACE_REPO}...[/bold cyan]")
    space_info = test_space_runtime_and_cache(token, wait_sec=45)
    console.print_json(json.dumps(space_info, ensure_ascii=False))

    # 4. Uji ping Cloudflare Worker
    console.print(f"\n[bold cyan][4/4] Menguji ping Cloudflare Worker ({WORKER_URL})...[/bold cyan]")
    cf_res = test_cloudflare_worker(WORKER_URL)
    console.print_json(json.dumps(cf_res, ensure_ascii=False))

    all_models_ok = all(r["ok"] for r in model_rows)
    if all_models_ok:
        console.print("\n[bold green]✔ UJIAN EXP09 SELESAI: Ke-5 model berjaya dipanggil dan disahkan menggunakan HF_TOKEN![/bold green]")
    else:
        console.print("\n[bold red]✘ Terdapat model yang gagal dicapai. Semak jadual di atas.[/bold red]")
        sys.exit(1)


if __name__ == "__main__":
    main()
