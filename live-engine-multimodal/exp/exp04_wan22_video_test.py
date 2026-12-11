#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 04: UJIAN VIDEO WAN 2.2 TI2V 5B
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp04_wan22_video_test.py
# MODUL : Mengimport Z01 (LLM Prompt) & Z08 (Wan2.2-TI2V-5B T2V + I2V) secara
#         stateless 1-demi-1 dengan resolusi pantas 256x448 -> 1080x1920 MP4.
# ==============================================================================

# [PENANDA FUNGSI: EXP04_01_AUTO_VENV_DAN_IMPORT_MODUL]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
from datetime import datetime
import gc
import json
import re
import time
from typing import Any, Dict, Optional, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

from Z01_multimodal_llm_engine import clean_generated_prompt_line, load_prompt_template, z01_llm_engine
from Z08_wan22_video_engine import z08_video_engine

console = Console()

# [PENANDA FUNGSI: EXP04_02_TETAPAN_VIDEO_256X448_KE_1080X1920]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp04_video_test"
EXP03_BENCHMARK_DIR: Path = _MULTIMODAL_DIR / "output" / "exp03_benchmark"
PROMPT_FILE_SYSTEM: str = "exp04_01_video_system.txt"
PROMPT_FILE_SCENES: str = "exp04_02_video_scenes.txt"

EXP04_VIDEO_PRESET: str = "VID_FAST_256x448"
EXP04_VIDEO_FRAMES: int = 17  # 17 bingkai @ 16 fps = ~1.06 saat klip ujian CPU
EXP04_VIDEO_FPS: int = 16
EXP04_VIDEO_STEPS: int = 10   # 10 steps untuk keseimbangan kelajuan CPU & kestabilan
EXP04_BASE_SEED: int = 20261214

FALLBACK_VIDEO_PROMPTS: Dict[str, str] = {
    "t2v_prompt": (
        "Clean flat 2D vector cartoon animation, bold outlines, cel-shaded vibrant colors, vertical framing. "
        "A cheerful Malay kampung farmer in a woven straw sun hat and light blue collared shirt bends slightly "
        "forward in a sunny green backyard, tossing feed from a red bowl while cute white ducks waddle forward "
        "flapping their wings and pecking happily at the ground, steady camera, smooth 2D animation."
    ),
    "i2v_prompt": (
        "Smooth 2D cartoon animation bringing the starting scene to life. The character blinks and smiles warmly "
        "while gently moving their hand, subtle breeze rustling the green leaves and plants in the background, "
        "soft natural daylight shimmer, steady camera framing without changing character appearance."
    ),
}


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve_exp03_anchor_image() -> Optional[Path]:
    """Mencari gambar kartun Pilihan A (272x480 -> 1080x1920) daripada exp03 untuk ujian I2V."""
    preferred = [
        EXP03_BENCHMARK_DIR / "A_272x480__S1_FLAT_2D_REELS__01_T2I.png",
        EXP03_BENCHMARK_DIR / "A_272x480__S2_COMIC_CELSHADED__01_T2I.png",
        EXP03_BENCHMARK_DIR / "A_272x480__S4_RETRO_PIXEL_PS2__01_T2I.png",
    ]
    for p in preferred:
        if p.exists():
            return p
    if EXP03_BENCHMARK_DIR.exists():
        found = sorted(EXP03_BENCHMARK_DIR.glob("A_272x480__*__01_T2I.png"))
        if found:
            return found[0]
    return None


# [PENANDA FUNGSI: EXP04_03_FASA_1_JANA_PROMPT_GERAKAN_Z01]
def step1_prepare_video_prompts_via_z01() -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Memuatkan Z01 sahaja untuk menyusun prompt T2V & I2V, kemudian wajib unload() sebelum Wan 2.2."""
    ts_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/2[/bold cyan] :: Menyusun Prompt Pergerakan Video ([yellow]Z01 - Qwen3.5-4B[/yellow]) | "
            f"Mula: [bold]{ts_start}[/bold]",
            border_style="cyan",
        )
    )
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    usr_p = load_prompt_template(PROMPT_FILE_SCENES)
    timing: Dict[str, Any] = {
        "timestamp_start": ts_start,
        "timestamp_end": "",
        "load_sec": 0.0,
        "infer_sec": 0.0,
        "unload_sec": 0.0,
        "source": "FALLBACK_VIDEO_PROMPTS",
    }

    prompts = dict(FALLBACK_VIDEO_PROMPTS)
    try:
        with console.status("[bold cyan]Memuatkan Z01 ke RAM...[/bold cyan]", spinner="dots"):
            t0 = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t0, 2)

        with console.status("[bold cyan]Menjana prompt gerakan T2V & I2V...[/bold cyan]", spinner="dots"):
            res = z01_llm_engine.generate_stateless(
                system_prompt=sys_p,
                user_prompt=usr_p,
                mood_code="M2_ULASAN_SEIMBANG",
            )
            timing["infer_sec"] = float(res.get("elapsed_sec") or 0.0)

        m = re.search(r"\{[\s\S]*\}", res.get("text") or "")
        if m:
            try:
                parsed = json.loads(m.group(0))
                t2v_p = clean_generated_prompt_line(str(parsed.get("t2v_prompt") or ""))
                i2v_p = clean_generated_prompt_line(str(parsed.get("i2v_prompt") or ""))
                if len(t2v_p) > 30 and len(i2v_p) > 30:
                    prompts["t2v_prompt"] = t2v_p
                    prompts["i2v_prompt"] = i2v_p
                    timing["source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        console.print(
            f"  [green]✔[/green] [{_now_ts()}] Prompt video siap ([bold]{timing['source']}[/bold]) | "
            f"Muat: {timing['load_sec']}s | Inferens: {timing['infer_sec']}s"
        )
        return prompts, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z01 dinyahmuat sepenuhnya ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP04_04_FASA_2_JANA_2_KLIP_VIDEO_T2V_DAN_I2V]
def step2_generate_t2v_and_i2v_clips(prompts: Dict[str, str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Menjalankan 2 klip video secara terasing (1 klip = 1 proses OS Wan2.2-TI2V-5B):
    - Klip 1: Text-to-Video (T2V) 256x448 -> 1080x1920 MP4
    - Klip 2: Image-to-Video (I2V) daripada gambar exp03 -> 1080x1920 MP4
    """
    ts_phase = _now_ts()
    console.print(
        Panel(
            f"[bold magenta]FASA 2/2[/bold magenta] :: Penjanaan Video Wan 2.2 TI2V 5B (256x448 -> 1080x1920 MP4) | "
            f"Mula: [bold]{ts_phase}[/bold]",
            border_style="magenta",
        )
    )
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Klip T2V
    t2v_out = OUTPUT_DIR / "exp04_01_T2V_duck_farm_cartoon.mp4"
    with console.status(
        f"[bold magenta]Klip 1/2 [T2V][/bold magenta] Menjana {t2v_out.name} ({EXP04_VIDEO_FRAMES} bingkai, {EXP04_VIDEO_STEPS} steps)...",
        spinner="bouncingBar",
    ):
        t2v_res = z08_video_engine.generate_text_to_video(
            prompt=prompts["t2v_prompt"],
            output_mp4_path=t2v_out,
            preset=EXP04_VIDEO_PRESET,
            video_frames=EXP04_VIDEO_FRAMES,
            fps=EXP04_VIDEO_FPS,
            steps=EXP04_VIDEO_STEPS,
            seed=EXP04_BASE_SEED + 1,
            upscale_to_1080p=True,
        )

    if t2v_res.get("ok"):
        console.print(
            f"  [green]✔[/green] [{t2v_res.get('timestamp_start')} -> {t2v_res.get('timestamp_end')}] "
            f"Klip 1/2 (T2V) siap: [bold]{t2v_out.name}[/bold] | "
            f"Jana: [yellow]{t2v_res.get('gen_sec')}s[/yellow] + MP4: [yellow]{t2v_res.get('encode_sec')}s[/yellow] = "
            f"[bold green]{t2v_res.get('elapsed_sec')}s[/bold green] | Saiz: [bold]{t2v_res.get('output_mb')} MB[/bold]"
        )
    else:
        console.print(f"  [bold red]✘ GAGAL[/bold red] Klip 1/2 (T2V): {t2v_res.get('error') or t2v_res.get('stderr_tail')}")

    gc.collect()

    # 2. Klip I2V (dari gambar kartun exp03)
    anchor_img = resolve_exp03_anchor_image()
    i2v_out = OUTPUT_DIR / "exp04_02_I2V_animate_exp03_frame.mp4"
    if anchor_img is None:
        i2v_res: Dict[str, Any] = {
            "ok": False,
            "mode": "I2V",
            "error": f"Tiada gambar rujukan exp03 ditemui di {EXP03_BENCHMARK_DIR}",
        }
        console.print(f"  [yellow]⚠ Langkau Klip 2/2 (I2V):[/yellow] {i2v_res['error']}")
    else:
        with console.status(
            f"[bold magenta]Klip 2/2 [I2V][/bold magenta] Menganimasikan {anchor_img.name} -> {i2v_out.name}...",
            spinner="bouncingBar",
        ):
            i2v_res = z08_video_engine.generate_image_to_video(
                init_image=anchor_img,
                prompt=prompts["i2v_prompt"],
                output_mp4_path=i2v_out,
                preset=EXP04_VIDEO_PRESET,
                video_frames=EXP04_VIDEO_FRAMES,
                fps=EXP04_VIDEO_FPS,
                steps=EXP04_VIDEO_STEPS,
                seed=EXP04_BASE_SEED + 2,
                upscale_to_1080p=True,
            )
            i2v_res["source_image"] = str(anchor_img)

        if i2v_res.get("ok"):
            console.print(
                f"  [green]✔[/green] [{i2v_res.get('timestamp_start')} -> {i2v_res.get('timestamp_end')}] "
                f"Klip 2/2 (I2V) siap: [bold]{i2v_out.name}[/bold] | "
                f"Jana: [yellow]{i2v_res.get('gen_sec')}s[/yellow] + MP4: [yellow]{i2v_res.get('encode_sec')}s[/yellow] = "
                f"[bold green]{i2v_res.get('elapsed_sec')}s[/bold green] | Saiz: [bold]{i2v_res.get('output_mb')} MB[/bold]"
            )
        else:
            console.print(f"  [bold red]✘ GAGAL[/bold red] Klip 2/2 (I2V): {i2v_res.get('error') or i2v_res.get('stderr_tail')}")

    console.print()
    return t2v_res, i2v_res


# [PENANDA FUNGSI: EXP04_05_JADUAL_LAPORAN_VIDEO_DAN_MAIN_RUNNER]
def render_video_summary_table(
    ts_start: str,
    ts_end: str,
    total_sec: float,
    z01_timing: Dict[str, Any],
    t2v_res: Dict[str, Any],
    i2v_res: Dict[str, Any],
) -> None:
    tbl = Table(
        title=f"LAPORAN MASA EKSPERIMEN 04 :: VIDEO WAN 2.2 TI2V 5B ({ts_start} -> {ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Fasa / Klip", style="bold cyan")
    tbl.add_column("Resolusi & Bingkai", style="white")
    tbl.add_column("Timestamp (Mula -> Tamat)", style="dim")
    tbl.add_column("Tempoh", justify="right", style="bold green")
    tbl.add_column("Saiz MP4", justify="right", style="yellow")

    tbl.add_row(
        "Fasa 1: Z01 (LLM)",
        "Jana Prompt T2V & I2V",
        f"{z01_timing.get('timestamp_start')} -> {z01_timing.get('timestamp_end')}",
        f"{round(float(z01_timing.get('load_sec', 0)) + float(z01_timing.get('infer_sec', 0)), 2)}s",
        f"Unload: {z01_timing.get('unload_sec')}s",
    )

    for label, r in [("Klip 1: T2V (Teks -> Video)", t2v_res), ("Klip 2: I2V (Gambar -> Video)", i2v_res)]:
        if r.get("ok"):
            tbl.add_row(
                label,
                f"{r.get('base_dimensions')} -> {r.get('final_dimensions')} ({r.get('video_frames')}f)",
                f"{r.get('timestamp_start')} -> {r.get('timestamp_end')}",
                f"{r.get('elapsed_sec')}s",
                f"{r.get('output_mb')} MB",
            )
        else:
            tbl.add_row(label, "-", "-", "[bold red]GAGAL[/bold red]", "-")

    tbl.add_section()
    tbl.add_row(
        "[bold]JUMLAH KESELURUHAN[/bold]",
        "Z01 + 2 Klip Video HD",
        f"{ts_start} -> {ts_end}",
        f"[bold yellow]{total_sec}s[/bold yellow]",
        "Selesai",
    )
    console.print(tbl)


def run_dry_run_check() -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    scn_p = load_prompt_template(PROMPT_FILE_SCENES)
    anchor = resolve_exp03_anchor_image()
    z08_sum = z08_video_engine.get_settings_summary()
    summary = {
        "experiment": "exp04_wan22_video_test",
        "video_config": {
            "preset": EXP04_VIDEO_PRESET,
            "base_dimensions": "256x448",
            "final_mp4_dimensions": "1080x1920",
            "video_frames": EXP04_VIDEO_FRAMES,
            "fps": EXP04_VIDEO_FPS,
            "steps": EXP04_VIDEO_STEPS,
        },
        "i2v_reference_image": str(anchor) if anchor else "NOT_FOUND_YET",
        "prompt_files": {
            "system_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SYSTEM),
            "system_chars": len(sys_p),
            "scenes_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SCENES),
            "scenes_chars": len(scn_p),
        },
        "output_dir": str(OUTPUT_DIR),
        "z08_status": {
            "all_3_video_models_ready": z08_sum["models"]["all_3_video_models_ready"],
            "sd_cli_binary": z08_sum["sd_cli_binary"],
            "ffmpeg_binary": z08_sum["ffmpeg_binary"],
            "sd_cli_video_flags": z08_sum["sd_cli_video_flags"],
        },
    }
    console.print_json(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP04: Ujian Video Wan 2.2 TI2V 5B (T2V & I2V)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi video tanpa menjana.")
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run_check()
        return

    ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 04 :: UJIAN VIDEO WAN 2.2 TI2V 5B (256x448 -> 1080x1920 MP4)[/bold white]\n"
            f"[dim]Mula: {ts_start} | Klip 1: Text-to-Video | Klip 2: Image-to-Video (dari exp03)[/dim]",
            border_style="bright_green",
        )
    )

    t0 = time.perf_counter()
    prompts, z01_timing = step1_prepare_video_prompts_via_z01()
    t2v_res, i2v_res = step2_generate_t2v_and_i2v_clips(prompts)
    total_sec = round(time.perf_counter() - t0, 2)
    ts_end = _now_ts()

    render_video_summary_table(ts_start, ts_end, total_sec, z01_timing, t2v_res, i2v_res)

    report_path = OUTPUT_DIR / "exp04_video_report.json"
    report_path.write_text(
        json.dumps(
            {
                "experiment": "exp04_wan22_video_test",
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "total_elapsed_sec": total_sec,
                "z01_timing": z01_timing,
                "prompts_used": prompts,
                "clip_1_t2v": t2v_res,
                "clip_2_i2v": i2v_res,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    console.print(f"[bold green]✔ Laporan penuh ujian video disimpan di:[/bold green] {report_path}")


if __name__ == "__main__":
    main()
