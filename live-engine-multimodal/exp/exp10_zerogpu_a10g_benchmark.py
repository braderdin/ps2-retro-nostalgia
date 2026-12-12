#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 10: PENANDA ARAS ZEROGPU NVIDIA A10G
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp10_zerogpu_a10g_benchmark.py
# FUNGSI: Menguji kelajuan sebenar ke-5 model di Space braderdin007/mini-engine
#         (NVIDIA A10G 24GB VRAM + 96.8GB RAM) menggunakan modul Z11-Z14.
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

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

import json
import time
from datetime import datetime
from PIL import Image
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from Z11_hf_token_vault_gateway import HFVaultSpaceGateway
from Z14_hybrid_inference_router import ChibiHybridInferenceRouter

console = Console()
OUT_DIR = _MULTIMODAL_DIR / "temp" / "exp10_a10g_outputs"


def wait_for_space_ready(gw: HFVaultSpaceGateway, max_wait_sec: int = 360) -> dict:
    deadline = time.time() + max_wait_sec
    time.sleep(6)  # Beri masa HF memulakan kitaran build baharu
    while True:
        stage = gw.get_space_runtime_stage()
        if stage == "RUNNING":
            try:
                health = gw.check_space_health(timeout_sec=300)
                if "sd_cli_variant" in health and health.get("ok"):
                    return health
                console.print("  [yellow]⏳ Menunggu kontena lama bertukar ke versi CUDA baharu...[/yellow]")
            except Exception as exc:
                console.print(f"  [yellow]⏳ Pelayan sedang memulakan API ({exc})...[/yellow]")
        else:
            console.print(f"  [yellow]⏳ Space sedang '{stage}', menunggu 5s...[/yellow]")
        if time.time() >= deadline:
            raise RuntimeError(f"Space belum sedia dengan versi CUDA baharu selepas {max_wait_sec}s (stage={stage}).")
        time.sleep(5)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    console.print(
        Panel.fit(
            "[bold white]EKSPERIMEN 10 :: PENANDA ARAS SEBENAR ZEROGPU NVIDIA A10G (24GB VRAM)[/bold white]\n"
            f"[dim]Masa: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Modul: Z11 + Z12 + Z13 + Z14[/dim]",
            border_style="bright_green",
        )
    )

    router = ChibiHybridInferenceRouter(prefer_remote=True, fallback_local=False)
    gw = router.gateway
    if gw is None:
        raise RuntimeError("HFVaultSpaceGateway gagal dimulakan. Semak HF_TOKEN di .env.local.")

    # 1. Semak telemetri pelayan & binari CUDA
    console.print("\n[bold cyan][1/4] Menyemak kesihatan Space & binari CUDA NVIDIA A10G...[/bold cyan]")
    health = wait_for_space_ready(gw, max_wait_sec=360)
    console.print_json(json.dumps(health, ensure_ascii=False))

    # 2. Ujian T2I Anchor + 4x Upscale (1080x1920)
    anchor_png = OUT_DIR / "exp10_shot01_t2i_anchor_1080x1920.png"
    console.print("\n[bold cyan][2/4] Menjana Shot 01 (T2I_ANCHOR + CONSISTENCY LoRA + 4x Upscale) di A10G...[/bold cyan]")
    res_t2i = router.generate_chibi_shot(
        mode="T2I",
        prompt=(
            "cute 2d chibi anime Malay young farmer wearing straw hat and green t-shirt, "
            "standing cheerfully beside a clean backyard catfish pond with lush hydroponic vegetables, "
            "vibrant cel-shaded 2d anime illustration, crisp clean ink lineart, bright morning sunlight"
        ),
        output_path=anchor_png,
        width=448,
        height=768,
        steps=4,
        cfg_scale=1.0,
        seed=202612,
        lora_key="CONSISTENCY",
        lora_weight=0.80,
        upscale_4x=True,
    )

    # 3. Ujian I2I Character Consistency + 4x Upscale (1080x1920)
    shot2_png = OUT_DIR / "exp10_shot02_i2i_char_1080x1920.png"
    console.print("\n[bold cyan][3/4] Menjana Shot 02 (I2I_CHARACTER merujuk Shot 01 + 4x Upscale) di A10G...[/bold cyan]")
    res_i2i = router.generate_chibi_shot(
        mode="I2I",
        prompt=(
            "same 2d chibi anime Malay young farmer wearing straw hat and green t-shirt, "
            "holding a small basket of fresh chicken eggs near a wooden coop next to the fish pond, "
            "vibrant cel-shaded 2d anime illustration, crisp clean ink lineart"
        ),
        reference_image=anchor_png,
        output_path=shot2_png,
        width=448,
        height=768,
        steps=4,
        cfg_scale=1.0,
        strength=0.62,
        seed=202613,
        lora_key="CONSISTENCY",
        lora_weight=0.80,
        upscale_4x=True,
    )

    # 4. Ujian Standalone Upscaler 4x (Z13)
    mini_in = OUT_DIR / "exp10_mini_input_270x480.png"
    with Image.open(anchor_png) as im:
        im.resize((270, 480), Image.Resampling.LANCZOS).save(mini_in, format="PNG")
    up_out = OUT_DIR / "exp10_shot03_upscale_only_1080x1920.png"
    console.print("\n[bold cyan][4/4] Menguji Standalone Upscaler 4x (Z13 RealESRGAN) di A10G...[/bold cyan]")
    if router.remote_upscaler is None:
        raise RuntimeError("HFRemoteUpscalerClient belum dimulakan.")
    res_up = router.remote_upscaler.upscale_image_4x(
        input_image=mini_in,
        output_path=up_out,
        tile_size=256,
        target_width=1080,
        target_height=1920,
    )

    # Jadual perbandingan kelajuan sebenar
    tbl = Table(title="Penanda Aras Sebenar: GitHub Actions CPU vs HF ZeroGPU NVIDIA A10G")
    tbl.add_column("Ujian", style="cyan")
    tbl.add_column("Resolusi Output", style="white")
    tbl.add_column("Saiz Fail", justify="right", style="yellow")
    tbl.add_column("Masa CPU GHA", justify="right", style="red")
    tbl.add_column("Masa GPU A10G (Dalaman)", justify="right", style="green")
    tbl.add_column("Jumlah Round-Trip", justify="right", style="bright_green")

    m1 = res_t2i.get("remote_metrics", {})
    m2 = res_i2i.get("remote_metrics", {})
    m3 = res_up.get("remote_metrics", {})

    tbl.add_row(
        "Shot 01: T2I + LoRA + 4x Upscale",
        "1080x1920",
        f"{res_t2i['size_kb']} KB",
        "96.51s",
        f"{m1.get('total_gpu_sec', '-')}s (gen {m1.get('gen_sec')}s + up {m1.get('upscale_sec')}s)",
        f"{res_t2i['elapsed_sec']}s",
    )
    tbl.add_row(
        "Shot 02: I2I + LoRA + 4x Upscale",
        "1080x1920",
        f"{res_i2i['size_kb']} KB",
        "117.75s",
        f"{m2.get('total_gpu_sec', '-')}s (gen {m2.get('gen_sec')}s + up {m2.get('upscale_sec')}s)",
        f"{res_i2i['elapsed_sec']}s",
    )
    tbl.add_row(
        "Shot 03: Standalone 4x Upscale",
        "1080x1920",
        f"{res_up['size_kb']} KB",
        "~18.0s",
        f"{m3.get('upscale_sec', '-')}s",
        f"{res_up['elapsed_sec']}s",
    )
    console.print(tbl)
    console.print(f"\n[bold green]✔ Imej ujian disimpan di:[/bold green] {OUT_DIR}")


if __name__ == "__main__":
    main()
