#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 01: SIRI CERITA MEMANCING (512PX)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp01_fishing_story_chain.py
# MODUL : Mengimport Z01 (LLM), Z02 (VLM OCR), Z03 (Text Encoder),
#         Z04 (Diffusion), dan Z05 (VAE Pipeline) secara bersiri 1-demi-1.
# ==============================================================================

# [PENANDA FUNGSI: EXP01_01_AUTO_VENV_DAN_IMPORT_MODUL]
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
import gc
import json
import re
import time
from typing import Any, Dict, List, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

from Z01_multimodal_llm_engine import load_prompt_template, z01_llm_engine
from Z02_multimodal_vlm_ocr import z02_vlm_ocr
from Z03_flux_text_encoder import z03_text_encoder
from Z04_flux_diffusion_model import z04_diffusion_model
from Z05_flux_vae_pipeline import z05_vae_pipeline

# [PENANDA FUNGSI: EXP01_02_TETAPAN_FAIL_PROMPT_DAN_OUTPUT]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output"
PROMPT_FILE_SYSTEM: str = "exp01_01_system_prompt.txt"
PROMPT_FILE_STORY: str = "exp01_02_story_beats.txt"

EXP01_IMAGE_PRESET: str = "DRAFT_512"
EXP01_BASE_SEED: int = 20261211

FRAME_FILENAMES: List[str] = [
    "exp01_01_prepare.png",
    "exp01_02_journey.png",
    "exp01_03_relax_river.png",
    "exp01_04_hook_fish.png",
    "exp01_05_catch_proud.png",
]

FALLBACK_CONSISTENT_PROMPTS: List[str] = [
    (
        "Natural candid photograph of a friendly 28-year-old Southeast Asian man with short black hair, "
        "wearing a weathered brown canvas bucket hat, olive-green utility fishing vest over a faded navy t-shirt, "
        "and khaki cargo pants, sitting on a wooden village porch in warm golden morning light, inspecting his "
        "spinning fishing rod and open tackle box, 35mm lens, realistic textures."
    ),
    (
        "Keep the exact same man, face, brown canvas bucket hat, olive-green utility fishing vest, faded navy t-shirt, "
        "khaki pants, and spinning rod from the reference image. He is walking along a lush tropical riverside dirt "
        "trail surrounded by green ferns, bamboo, and soft morning mist, carrying his tackle bag, natural golden sunlight."
    ),
    (
        "Keep the exact same man, face, brown canvas bucket hat, olive-green utility fishing vest, faded navy t-shirt, "
        "and spinning rod from the reference image. He sits calmly on a flat mossy boulder beside a clear flowing "
        "jungle river, holding his fishing rod with the line cast into the sunlit water, peaceful morning atmosphere."
    ),
    (
        "Keep the exact same man, face, brown canvas bucket hat, olive-green utility fishing vest, faded navy t-shirt, "
        "and spinning rod from the reference image. He stands excited on the rocky riverbank gripping his bent fishing "
        "rod with both hands as a shiny silver river fish splashes out of the clear water on the taut fishing line."
    ),
    (
        "Keep the exact same man, face, brown canvas bucket hat, olive-green utility fishing vest, faded navy t-shirt, "
        "and spinning rod from the reference image. He smiles proudly beside the clear sunlit jungle river, holding "
        "up his freshly caught shiny silver fish in one hand and his fishing rod in the other, warm natural lighting."
    ),
]


# [PENANDA FUNGSI: EXP01_03_FASA_1_JANA_5_PROMPT_KONSISTEN_Z01_RICH_TIMING]
def step1_generate_story_prompts_via_z01() -> Tuple[List[str], Dict[str, float]]:
    """Memuatkan Z01, mengukur masa muat/inferens/unload dengan Rich, dan menjana 5 prompt."""
    console.print(Panel("[bold cyan]FASA 1/3[/bold cyan] :: Enjin LLM Teks ([yellow]Z01 - Qwen3.5-4B[/yellow])", border_style="cyan"))
    sys_prompt = load_prompt_template(PROMPT_FILE_SYSTEM)
    usr_prompt = load_prompt_template(PROMPT_FILE_STORY)
    timing: Dict[str, float] = {"load_sec": 0.0, "infer_sec": 0.0, "unload_sec": 0.0}

    try:
        with console.status("[bold cyan]Memuatkan model Z01 ke dalam RAM...[/bold cyan]", spinner="dots"):
            t_load = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t_load, 2)
        console.print(f"  [green]✔[/green] Model Z01 siap dimuatkan dalam [bold]{timing['load_sec']}s[/bold]")

        with console.status("[bold cyan]Menjana 5 prompt cerita konsisten (stateless)...[/bold cyan]", spinner="dots"):
            res = z01_llm_engine.generate_stateless(
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                mood_code="M2_ULASAN_SEIMBANG",
            )
            timing["infer_sec"] = float(res.get("elapsed_sec") or 0.0)

        raw_out = res.get("text") or ""
        m = re.search(r"\{[\s\S]*\}", raw_out)
        selected_prompts = list(FALLBACK_CONSISTENT_PROMPTS)
        source_tag = "FALLBACK_KONSISTEN"
        if m:
            parsed = json.loads(m.group(0))
            prompts = parsed.get("prompts")
            if isinstance(prompts, list) and len(prompts) >= 5:
                cleaned = [str(p).strip() for p in prompts[:5] if str(p).strip()]
                if len(cleaned) == 5:
                    selected_prompts = cleaned
                    source_tag = "Z01_LLM_GENERATED"

        console.print(
            f"  [green]✔[/green] 5 prompt siap ([bold]{source_tag}[/bold]) | "
            f"Masa inferens: [bold]{timing['infer_sec']}s[/bold] "
            f"({res.get('completion_tokens', 0)} token)"
        )
        return selected_prompts, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        console.print(f"  [dim]↳ Z01 dinyahmuat dari RAM ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP01_04_FASA_2_JANA_5_GAMBAR_BERSIRI_Z03_Z04_Z05_RICH]
def step2_generate_5_sequential_images(prompts: List[str]) -> List[Dict[str, Any]]:
    """
    Menjana 5 gambar 512px satu demi satu (1 proses terasing per gambar)
    dengan paparan status semasa & masa saat bagi setiap gambar.
    """
    console.print(
        Panel(
            "[bold magenta]FASA 2/3[/bold magenta] :: Penjanaan 5 Gambar 512px Bersiri "
            "([yellow]Z03 + Z04 + Z05 - FLUX.2-klein-4B[/yellow])",
            border_style="magenta",
        )
    )
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []
    anchor_image_path = OUTPUT_DIR / FRAME_FILENAMES[0]

    for idx, (fname, prompt_text) in enumerate(zip(FRAME_FILENAMES, prompts), 1):
        out_path = OUTPUT_DIR / fname
        frame_seed = EXP01_BASE_SEED + idx
        mode_tag = "T2I (Induk)" if idx == 1 else "I2I (Rujuk Frame 1)"
        status_msg = (
            f"[bold magenta]Gambar {idx}/5 [{mode_tag}][/bold magenta] "
            f"Memuat & memproses [cyan]{fname}[/cyan] (4 steps, 512px)..."
        )

        with console.status(status_msg, spinner="bouncingBar"):
            if idx == 1:
                gen_res = z05_vae_pipeline.generate_text_to_image(
                    prompt=prompt_text,
                    output_path=out_path,
                    preset=EXP01_IMAGE_PRESET,
                    seed=frame_seed,
                )
            else:
                if not anchor_image_path.exists():
                    gen_res = {
                        "ok": False,
                        "mode": "I2I",
                        "error": f"Gambar rujukan induk (Frame 1) tidak ditemui: {anchor_image_path}",
                    }
                else:
                    gen_res = z05_vae_pipeline.generate_image_to_image(
                        reference_image=anchor_image_path,
                        prompt=prompt_text,
                        output_path=out_path,
                        preset=EXP01_IMAGE_PRESET,
                        seed=frame_seed,
                    )

        gen_res["frame"] = idx
        gen_res["filename"] = fname
        gen_res["prompt"] = prompt_text
        results.append(gen_res)

        if gen_res.get("ok"):
            console.print(
                f"  [green]✔[/green] Gambar {idx}/5 siap: [bold]{fname}[/bold] | "
                f"Mod: [cyan]{gen_res.get('mode')}[/cyan] | "
                f"Masa (Muat+Jana+Tutup): [bold yellow]{gen_res.get('elapsed_sec')}s[/bold yellow] | "
                f"Saiz: [bold]{gen_res.get('output_kb')} KB[/bold]"
            )
        else:
            console.print(
                f"  [bold red]✘ GAGAL[/bold red] Gambar {idx}/5 ({fname}): "
                f"{gen_res.get('error') or gen_res.get('stderr_tail')}"
            )
            break

        gc.collect()

    console.print()
    return results


# [PENANDA FUNGSI: EXP01_05_FASA_3_SEMAKAN_OCR_1_PER_1_Z02_RICH]
def step3_verify_images_via_z02(image_results: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """Memuatkan Z02 untuk menyemak hasil gambar 1 demi 1 dengan pengukuran masa Rich."""
    timing: Dict[str, float] = {"load_sec": 0.0, "total_ocr_sec": 0.0, "unload_sec": 0.0}
    valid_paths = [Path(r["output_path"]) for r in image_results if r.get("ok") and r.get("output_path")]
    if not valid_paths:
        console.print("[yellow]FASA 3/3 dilangkau: Tiada gambar berjaya dijana untuk semakan Z02.[/yellow]\n")
        return [], timing

    console.print(
        Panel(
            f"[bold blue]FASA 3/3[/bold blue] :: Semakan OCR Visual 1-demi-1 "
            f"([yellow]Z02 - Qwen3.5-4B + mmproj-F16 | {len(valid_paths)} gambar[/yellow])",
            border_style="blue",
        )
    )
    ocr_reports: List[Dict[str, Any]] = []
    try:
        with console.status("[bold blue]Memuatkan model VLM & mmproj Z02 ke dalam RAM...[/bold blue]", spinner="dots"):
            t_load = time.perf_counter()
            z02_vlm_ocr.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t_load, 2)
        console.print(f"  [green]✔[/green] Model Z02 siap dimuatkan dalam [bold]{timing['load_sec']}s[/bold]")

        t_ocr_all = time.perf_counter()
        for idx, img_p in enumerate(valid_paths, 1):
            with console.status(f"[bold blue]Menganalisis OCR Gambar {idx}/{len(valid_paths)} (384px)...[/bold blue]", spinner="dots"):
                ok, info = z02_vlm_ocr.analyze_single_image(
                    image_source=img_p,
                    image_index=idx,
                    lang="BM",
                    topic_hint="Siri cerita memancing di sungai",
                )
            if ok:
                ocr_reports.append(info)
                console.print(
                    f"  [green]✔[/green] OCR Gambar {idx} ([bold yellow]{info['inference_sec']}s[/bold yellow] | "
                    f"{info['word_count']}w): [dim]{info['summary_40w']}[/dim]"
                )
        timing["total_ocr_sec"] = round(time.perf_counter() - t_ocr_all, 2)
        return ocr_reports, timing
    finally:
        t_un = time.perf_counter()
        z02_vlm_ocr.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        console.print(f"  [dim]↳ Z02 dinyahmuat dari RAM ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP01_06_DRYRUN_DAN_MAIN_RUNNER_RICH_SUMMARY]
def render_rich_timing_summary(
    *,
    total_sec: float,
    z01_timing: Dict[str, float],
    gen_results: List[Dict[str, Any]],
    z02_timing: Dict[str, float],
    ocr_reports: List[Dict[str, Any]],
) -> None:
    """Memaparkan jadual ringkasan masa muat model, masa setiap gambar, dan masa keseluruhan."""
    tbl = Table(
        title="LAPORAN MASA EKSPERIMEN 01 (CPU + RAM SAHAJA)",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Fasa / Komponen", style="bold cyan")
    tbl.add_column("Mod / Butiran", style="white")
    tbl.add_column("Masa Muat", justify="right", style="yellow")
    tbl.add_column("Masa Proses", justify="right", style="bold green")
    tbl.add_column("Nyahmuat / Saiz", justify="right", style="dim")

    tbl.add_row(
        "Fasa 1: Z01 (LLM)",
        "Jana 5 Prompt Konsisten",
        f"{z01_timing.get('load_sec', 0.0)}s",
        f"{z01_timing.get('infer_sec', 0.0)}s",
        f"Unload: {z01_timing.get('unload_sec', 0.0)}s",
    )

    ocr_sec_map = {int(item.get("image_number", 0)): item.get("inference_sec", 0.0) for item in ocr_reports}
    for r in gen_results:
        f_idx = int(r.get("frame", 0))
        status_str = (
            f"{r.get('elapsed_sec', 0.0)}s"
            if r.get("ok")
            else "[bold red]GAGAL[/bold red]"
        )
        size_str = f"{r.get('output_kb', 0.0)} KB" if r.get("ok") else "-"
        tbl.add_row(
            f"Fasa 2: Gambar {f_idx}/5",
            f"{r.get('filename')} ({r.get('mode', '-')})",
            "Termasuk",
            status_str,
            size_str,
        )
        if f_idx in ocr_sec_map:
            tbl.add_row(
                f"Fasa 3: OCR Gambar {f_idx}",
                "384px /no_think (40w)",
                "-",
                f"{ocr_sec_map[f_idx]}s",
                "stateless",
            )

    tbl.add_row(
        "Fasa 3: Z02 (VLM)",
        f"Jumlah {len(ocr_reports)} Gambar",
        f"{z02_timing.get('load_sec', 0.0)}s",
        f"{z02_timing.get('total_ocr_sec', 0.0)}s",
        f"Unload: {z02_timing.get('unload_sec', 0.0)}s",
    )
    tbl.add_section()
    tbl.add_row(
        "[bold]JUMLAH KESELURUHAN[/bold]",
        "Semua Fasa 1-demi-1",
        "-",
        f"[bold yellow]{total_sec}s[/bold yellow]",
        "-",
    )
    console.print(tbl)


def run_dry_run_check() -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    story_p = load_prompt_template(PROMPT_FILE_STORY)
    summary = {
        "experiment": "exp01_fishing_story_chain",
        "rich_ui_enabled": True,
        "execution_order": [
            "1. Load Z01 (LLM) -> Generate 5 English prompts -> Unload Z01",
            "2. Run Z03+Z04+Z05 (512px): Frame 1 T2I -> Frames 2..5 I2I chained to Frame 1 (1 process per image)",
            "3. Load Z02 (VLM OCR) -> Inspect generated frames 1-by-1 -> Unload Z02",
        ],
        "prompt_files": {
            "system_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SYSTEM),
            "system_prompt_chars": len(sys_p),
            "story_beats": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_STORY),
            "story_beats_chars": len(story_p),
        },
        "output_dir": str(OUTPUT_DIR),
        "target_frames": FRAME_FILENAMES,
        "modules_status": {
            "Z01": z01_llm_engine.get_settings_summary()["source_mode"],
            "Z02": z02_vlm_ocr.get_settings_summary()["source_mode"],
            "Z03_ready": z03_text_encoder.is_ready,
            "Z04_ready": z04_diffusion_model.is_ready,
            "Z05_ready": z05_vae_pipeline.is_ready,
            "sd_cli_binary": z05_vae_pipeline.get_settings_summary()["sd_cli_binary"],
        },
    }
    console.print_json(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP01: Ujian Siri Cerita Memancing 5 Gambar (512px)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi & semua 5 modul tanpa menjana gambar.")
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run_check()
        return

    console.print(
        Panel.fit(
            "[bold white]EKSPERIMEN 01 :: SIRI CERITA MEMANCING (5 GAMBAR 512PX)[/bold white]\n"
            "[dim]Mod: Stateless 1-demi-1 (Z01 -> Z03+Z04+Z05 -> Z02) | CPU + RAM Sahaja[/dim]",
            border_style="bright_green",
        )
    )

    t_start = time.perf_counter()
    prompts, z01_timing = step1_generate_story_prompts_via_z01()
    gen_results = step2_generate_5_sequential_images(prompts)
    ocr_reports, z02_timing = step3_verify_images_via_z02(gen_results)
    total_sec = round(time.perf_counter() - t_start, 2)

    render_rich_timing_summary(
        total_sec=total_sec,
        z01_timing=z01_timing,
        gen_results=gen_results,
        z02_timing=z02_timing,
        ocr_reports=ocr_reports,
    )

    report_path = OUTPUT_DIR / "exp01_summary_report.json"
    report_data = {
        "total_elapsed_sec": total_sec,
        "z01_timing": z01_timing,
        "z02_timing": z02_timing,
        "generated_frames": gen_results,
        "vlm_ocr_verification": ocr_reports,
    }
    report_path.write_text(json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[bold green]✔ Laporan penuh disimpan di:[/bold green] {report_path}")


if __name__ == "__main__":
    main()
