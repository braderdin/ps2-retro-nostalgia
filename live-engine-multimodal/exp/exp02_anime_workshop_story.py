#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 02: SIRI ANIMASI BENGKEL PS2 (448x768 -> 4X HD)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp02_anime_workshop_story.py
# MODUL : Mengimport kesemua 7 modul (Z01..Z07) secara berperingkat & stateless:
#         - Z01: Jana 5 prompt animasi terperinci -> unload()
#         - Z03+Z04+Z05+Z06+Z07: Sesi berkelompok (Batch Session) 448x768 + LoRA +
#           RealESRGAN 4x (1792x3072) dengan rekod timestamp setiap bingkai
#         - Z02: Semakan visual OCR 1-demi-1 (40 patah perkataan kemas) -> unload()
# ==============================================================================

# [PENANDA FUNGSI: EXP02_01_AUTO_VENV_DAN_IMPORT_7_MODUL]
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
from typing import Any, Dict, List, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

from Z01_multimodal_llm_engine import clean_generated_prompt_line, load_prompt_template, z01_llm_engine
from Z02_multimodal_vlm_ocr import z02_vlm_ocr
from Z03_flux_text_encoder import z03_text_encoder
from Z04_flux_diffusion_model import z04_diffusion_model
from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z06_flux_lora_manager import z06_lora_manager
from Z07_flux_upscaler_engine import z07_upscaler_engine

console = Console()

# [PENANDA FUNGSI: EXP02_02_TETAPAN_CERITA_ANIMASI_448X768_UPSCALE_4X]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output"
PROMPT_FILE_SYSTEM: str = "exp02_01_anime_system.txt"
PROMPT_FILE_STORY: str = "exp02_02_anime_story_beats.txt"

EXP02_RESOLUTION_PRESET: str = "VERTICAL_448_768"
EXP02_BASE_SEED: int = 20261212
EXP02_T2I_LORAS: List[str] = ["COMIC"]
EXP02_I2I_LORAS: List[str] = ["COMIC", "CONSISTENCY"]
EXP02_LORA_WEIGHTS: Dict[str, float] = {"COMIC": 0.85, "CONSISTENCY": 0.80}
EXP02_ENABLE_UPSCALE_4X: bool = True
EXP02_UPSCALE_PROFILE: str = "PTH_ANIME_4X"

FRAME_FILENAMES: List[str] = [
    "exp02_01_inspect_console.png",
    "exp02_02_soldering_repair.png",
    "exp02_03_connect_crt_tv.png",
    "exp02_04_console_boot_glow.png",
    "exp02_05_victory_controller.png",
]

FALLBACK_ANIME_PROMPTS: List[str] = [
    (
        "Vibrant 2D hand-drawn anime illustration, clean bold ink lineart, cel-shaded lighting. "
        "Medium vertical shot inside a cozy cluttered retro electronics workshop on a rainy night. "
        "A cheerful 22-year-old Southeast Asian female retro hardware technician with messy dark brown hair "
        "tied in a loose side ponytail, wearing oversized round glasses, a mustard-yellow cropped utility jacket "
        "over a dark charcoal t-shirt, and rolled-up denim overalls with a small silver wrench in the pocket, "
        "leans over a wooden workbench under a warm amber desk lamp inspecting the open circuit board of a classic "
        "black PlayStation 2 console surrounded by precision screwdrivers, memory cards, and retro game cases, "
        "cool blue neon rain reflections on the window behind her, no text or watermarks."
    ),
    (
        "Keep the exact same 2D anime girl, face, oversized round glasses, loose side ponytail, mustard-yellow "
        "cropped utility jacket, dark charcoal t-shirt, and denim overalls from the reference image. "
        "Close-up dynamic vertical angle inside the cozy rainy night electronics workshop as she leans forward "
        "with focused concentration, carefully holding a glowing precision soldering iron to repair a tiny "
        "component on the PlayStation 2 motherboard while a thin wisp of white flux smoke curls upward into the "
        "warm amber desk lamp light, detailed solder spools, pliers, and blurred blue neon window reflections "
        "in the background, vibrant cel-shaded anime style, clean bold ink lineart, no text or watermarks."
    ),
    (
        "Keep the exact same 2D anime girl, face, oversized round glasses, loose side ponytail, mustard-yellow "
        "cropped utility jacket, dark charcoal t-shirt, and denim overalls from the reference image. "
        "Three-quarter vertical view inside the cozy rainy night workshop as she kneels beside a vintage silver "
        "CRT television resting on a wooden shelf, plugging the red, white, and yellow AV cables from the restored "
        "black PlayStation 2 into the front input ports, warm amber lamp light contrasting with cool blue rain "
        "streaks running down the glass window behind her, vibrant cel-shaded anime illustration, clean ink lineart, "
        "no text or watermarks."
    ),
    (
        "Keep the exact same 2D anime girl, face, oversized round glasses, loose side ponytail, mustard-yellow "
        "cropped utility jacket, dark charcoal t-shirt, and denim overalls from the reference image. "
        "Over-the-shoulder vertical perspective inside the dim rainy night workshop as she reaches out to press "
        "the glowing green power button on the reassembled black PlayStation 2 console while the vintage silver CRT "
        "television screen suddenly illuminates the entire room with bright ethereal blue startup light, casting "
        "dramatic cel-shaded highlights across her hair, glasses, and workbench tools, clean bold anime lineart, "
        "no text or watermarks."
    ),
    (
        "Keep the exact same 2D anime girl, face, oversized round glasses, loose side ponytail, mustard-yellow "
        "cropped utility jacket, dark charcoal t-shirt, and denim overalls from the reference image. "
        "Medium vertical portrait inside the cozy rainy night workshop as she turns toward the viewer with a "
        "triumphant radiant smile, holding up a classic black DualShock 2 game controller with both hands in "
        "celebration while the restored PlayStation 2 and brightly glowing blue CRT television screen shine warmly "
        "behind her amidst shelves of retro game boxes and rainy window reflections, vibrant 2D anime illustration, "
        "clean bold ink lineart, no text or watermarks."
    ),
]


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: EXP02_03_FASA_1_JANA_5_PROMPT_ANIMASI_Z01_TIMESTAMP]
def step1_generate_anime_prompts_via_z01() -> Tuple[List[str], Dict[str, Any]]:
    """Memuatkan Z01 sahaja untuk menjana 5 prompt animasi terperinci dengan timestamp, kemudian unload()."""
    ts_phase_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/3[/bold cyan] :: Enjin LLM Teks ([yellow]Z01 - Qwen3.5-4B[/yellow]) | "
            f"Mula: [bold]{ts_phase_start}[/bold]",
            border_style="cyan",
        )
    )
    sys_prompt = load_prompt_template(PROMPT_FILE_SYSTEM)
    usr_prompt = load_prompt_template(PROMPT_FILE_STORY)
    timing: Dict[str, Any] = {
        "timestamp_start": ts_phase_start,
        "timestamp_end": "",
        "load_sec": 0.0,
        "infer_sec": 0.0,
        "unload_sec": 0.0,
        "prompt_source": "FALLBACK_ANIME",
    }

    try:
        with console.status("[bold cyan]Memuatkan model Z01 ke dalam RAM...[/bold cyan]", spinner="dots"):
            t_load = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t_load, 2)
        console.print(f"  [green]✔[/green] [{_now_ts()}] Model Z01 siap dimuatkan dalam [bold]{timing['load_sec']}s[/bold]")

        with console.status("[bold cyan]Menjana 5 prompt animasi terperinci (stateless)...[/bold cyan]", spinner="dots"):
            res = z01_llm_engine.generate_stateless(
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                mood_code="M4_NOSTALGIA_CERIA",
            )
            timing["infer_sec"] = float(res.get("elapsed_sec") or 0.0)

        raw_out = res.get("text") or ""
        m = re.search(r"\{[\s\S]*\}", raw_out)
        selected_prompts = list(FALLBACK_ANIME_PROMPTS)
        if m:
            try:
                parsed = json.loads(m.group(0))
                prompts = parsed.get("prompts")
                if isinstance(prompts, list) and len(prompts) >= 5:
                    cleaned = [clean_generated_prompt_line(str(p)) for p in prompts[:5] if str(p).strip()]
                    if len(cleaned) == 5:
                        selected_prompts = cleaned
                        timing["prompt_source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        console.print(
            f"  [green]✔[/green] [{_now_ts()}] 5 prompt animasi siap ([bold]{timing['prompt_source']}[/bold]) | "
            f"Masa inferens: [bold]{timing['infer_sec']}s[/bold] "
            f"({res.get('completion_tokens', 0)} token)"
        )
        return selected_prompts, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z01 dinyahmuat dari RAM ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP02_04_FASA_2_BATCH_SESSION_448X768_LORA_UPSCALE_4X]
def step2_run_batch_anime_generation(prompts: List[str]) -> Dict[str, Any]:
    """
    Menjalankan Mod Sesi Berkelompok (Batch Session) melalui Z05 (menggabungkan Z03+Z04+Z05+Z06+Z07):
    - Nisbah menegak terus 448x768 (tanpa --offload-to-cpu).
    - LoRA COMIC untuk Frame 1 (T2I), dan COMIC+CONSISTENCY untuk Frame 2..5 (I2I).
    - Pembesar gambar automatik 4x (RealESRGAN_x4plus_anime_6B.pth -> 1792x3072).
    """
    ts_phase_start = _now_ts()
    console.print(
        Panel(
            f"[bold magenta]FASA 2/3[/bold magenta] :: Batch Session Animasi 448x768 -> 4x HD "
            f"([yellow]Z03..Z07[/yellow]) | Mula: [bold]{ts_phase_start}[/bold]",
            border_style="magenta",
        )
    )

    frames_spec: List[Dict[str, Any]] = [
        {
            "filename": fname,
            "prompt": p_txt,
            "seed": EXP02_BASE_SEED + idx,
        }
        for idx, (fname, p_txt) in enumerate(zip(FRAME_FILENAMES, prompts), 1)
    ]

    def _on_frame_completed(res: Dict[str, Any]) -> None:
        f_num = res.get("frame", 0)
        fname = res.get("filename", "-")
        if res.get("ok"):
            up_info = res.get("upscale_4x") or {}
            up_tag = f" + 4x Upscale ({up_info.get('scale_factor', 4)}x)" if up_info.get("enabled") else ""
            console.print(
                f"  [green]✔[/green] [{res.get('timestamp_start')} -> {res.get('timestamp_end')}] "
                f"Gambar {f_num}/5: [bold]{fname}[/bold] | Mod: [cyan]{res.get('mode')}[/cyan]{up_tag} | "
                f"Tempoh: [bold yellow]{res.get('elapsed_sec')}s[/bold yellow] | "
                f"Saiz: [bold]{res.get('output_kb')} KB[/bold]"
            )
        else:
            console.print(
                f"  [bold red]✘ GAGAL[/bold red] [{res.get('timestamp_end', _now_ts())}] "
                f"Gambar {f_num}/5 ({fname}): {res.get('error') or res.get('stderr_tail')}"
            )

    console.print(
        "  [dim]Memproses 5 bingkai animasi menegak (448x768 + LoRA + RealESRGAN 4x) secara bersiri...[/dim]"
    )
    batch_report = z05_vae_pipeline.generate_batch_story_session(
        frames_spec=frames_spec,
        output_dir=OUTPUT_DIR,
        preset=EXP02_RESOLUTION_PRESET,
        base_seed=EXP02_BASE_SEED,
        t2i_lora_keys=EXP02_T2I_LORAS,
        i2i_lora_keys=EXP02_I2I_LORAS,
        lora_weights=EXP02_LORA_WEIGHTS,
        enable_upscale_4x=EXP02_ENABLE_UPSCALE_4X,
        upscale_profile=EXP02_UPSCALE_PROFILE,
        on_frame_done=_on_frame_completed,
    )
    console.print(
        f"  [dim]↳ Sesi Kelompok Fasa 2 tamat [{batch_report.get('batch_timestamp_end')}] "
        f"(Jumlah: {batch_report.get('batch_total_sec')}s)[/dim]\n"
    )
    return batch_report


# [PENANDA FUNGSI: EXP02_05_FASA_3_SEMAKAN_OCR_KEMAS_Z02_TIMESTAMP]
def step3_verify_anime_frames_via_z02(batch_report: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Memuatkan Z02 untuk menyemak hasil gambar animasi 1 demi 1 dengan rekod timestamp."""
    ts_phase_start = _now_ts()
    timing: Dict[str, Any] = {
        "timestamp_start": ts_phase_start,
        "timestamp_end": "",
        "load_sec": 0.0,
        "total_ocr_sec": 0.0,
        "unload_sec": 0.0,
    }
    frames = batch_report.get("frames") or []
    valid_paths = [Path(r["output_path"]) for r in frames if r.get("ok") and r.get("output_path")]
    if not valid_paths:
        timing["timestamp_end"] = _now_ts()
        console.print("[yellow]FASA 3/3 dilangkau: Tiada gambar berjaya dijana untuk semakan Z02.[/yellow]\n")
        return [], timing

    console.print(
        Panel(
            f"[bold blue]FASA 3/3[/bold blue] :: Semakan OCR Visual 1-demi-1 "
            f"([yellow]Z02 - Qwen3.5-4B + mmproj-F16 | {len(valid_paths)} gambar[/yellow]) | "
            f"Mula: [bold]{ts_phase_start}[/bold]",
            border_style="blue",
        )
    )
    ocr_reports: List[Dict[str, Any]] = []
    try:
        with console.status("[bold blue]Memuatkan model VLM & mmproj Z02 ke dalam RAM...[/bold blue]", spinner="dots"):
            t_load = time.perf_counter()
            z02_vlm_ocr.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t_load, 2)
        console.print(f"  [green]✔[/green] [{_now_ts()}] Model Z02 siap dimuatkan dalam [bold]{timing['load_sec']}s[/bold]")

        t_ocr_all = time.perf_counter()
        for idx, img_p in enumerate(valid_paths, 1):
            ts_item_start = _now_ts()
            with console.status(f"[bold blue]Menganalisis OCR Gambar {idx}/{len(valid_paths)} (384px)...[/bold blue]", spinner="dots"):
                ok, info = z02_vlm_ocr.analyze_single_image(
                    image_source=img_p,
                    image_index=idx,
                    lang="BM",
                    topic_hint="Siri animasi membaik pulih konsol PlayStation 2 di bengkel",
                )
            if ok:
                info["timestamp_start"] = ts_item_start
                info["timestamp_end"] = _now_ts()
                ocr_reports.append(info)
                console.print(
                    f"  [green]✔[/green] [{info['timestamp_start']} -> {info['timestamp_end']}] "
                    f"OCR Gambar {idx} ([bold yellow]{info['inference_sec']}s[/bold yellow] | "
                    f"{info['word_count']}w): [dim]{info['summary_40w']}[/dim]"
                )
        timing["total_ocr_sec"] = round(time.perf_counter() - t_ocr_all, 2)
        return ocr_reports, timing
    finally:
        t_un = time.perf_counter()
        z02_vlm_ocr.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z02 dinyahmuat dari RAM ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP02_06_JADUAL_LAPORAN_TIMESTAMP_DAN_MAIN_RUNNER]
def render_rich_timestamp_summary(
    *,
    exp_ts_start: str,
    exp_ts_end: str,
    total_sec: float,
    z01_timing: Dict[str, Any],
    batch_report: Dict[str, Any],
    z02_timing: Dict[str, Any],
    ocr_reports: List[Dict[str, Any]],
) -> None:
    """Memaparkan jadual ringkasan timestamp mula/tamat, tempoh saat, dan saiz fail bagi setiap langkah."""
    tbl = Table(
        title=f"LAPORAN MASA & TIMESTAMP EKSPERIMEN 02 ({exp_ts_start} -> {exp_ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Langkah / Komponen", style="bold cyan")
    tbl.add_column("Butiran & Mod", style="white")
    tbl.add_column("Timestamp (Mula -> Tamat)", style="dim")
    tbl.add_column("Tempoh", justify="right", style="bold green")
    tbl.add_column("Saiz / Nota", justify="right", style="yellow")

    tbl.add_row(
        "Fasa 1: Z01 (LLM)",
        f"Muat ({z01_timing.get('load_sec')}s) + Jana 5 Prompt",
        f"{z01_timing.get('timestamp_start')} -> {z01_timing.get('timestamp_end')}",
        f"{round(float(z01_timing.get('load_sec', 0)) + float(z01_timing.get('infer_sec', 0)), 2)}s",
        f"Unload: {z01_timing.get('unload_sec')}s",
    )

    ocr_map = {int(item.get("image_number", 0)): item for item in ocr_reports}
    for r in batch_report.get("frames") or []:
        f_idx = int(r.get("frame", 0))
        ts_span = f"{r.get('timestamp_start', '-')} -> {r.get('timestamp_end', '-')}"
        dur_str = f"{r.get('elapsed_sec', 0.0)}s" if r.get("ok") else "[bold red]GAGAL[/bold red]"
        size_str = f"{r.get('output_kb', 0.0)} KB (4x HD)" if r.get("ok") else "-"
        tbl.add_row(
            f"Fasa 2: Slide {f_idx}/5",
            f"{r.get('filename')} ({r.get('mode', '-')})",
            ts_span,
            dur_str,
            size_str,
        )
        if f_idx in ocr_map:
            o_item = ocr_map[f_idx]
            tbl.add_row(
                f"Fasa 3: OCR Slide {f_idx}",
                "384px /no_think (40w)",
                f"{o_item.get('timestamp_start', '-')} -> {o_item.get('timestamp_end', '-')}",
                f"{o_item.get('inference_sec', 0.0)}s",
                "stateless",
            )

    tbl.add_row(
        "Fasa 3: Z02 (VLM)",
        f"Muat ({z02_timing.get('load_sec')}s) + {len(ocr_reports)} OCR",
        f"{z02_timing.get('timestamp_start')} -> {z02_timing.get('timestamp_end')}",
        f"{round(float(z02_timing.get('load_sec', 0)) + float(z02_timing.get('total_ocr_sec', 0)), 2)}s",
        f"Unload: {z02_timing.get('unload_sec')}s",
    )
    tbl.add_section()
    tbl.add_row(
        "[bold]JUMLAH KESELURUHAN[/bold]",
        "Semua Fasa 1-demi-1",
        f"{exp_ts_start} -> {exp_ts_end}",
        f"[bold yellow]{total_sec}s[/bold yellow]",
        "Selesai",
    )
    console.print(tbl)


def run_dry_run_check() -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    story_p = load_prompt_template(PROMPT_FILE_STORY)
    z05_sum = z05_vae_pipeline.get_settings_summary()
    summary = {
        "experiment": "exp02_anime_workshop_story",
        "story_theme": "Pemulihan Konsol PlayStation 2 di Bengkel Malam Hujan (Gaya Animasi 2D)",
        "resolution_and_upscale": {
            "base_preset": EXP02_RESOLUTION_PRESET,
            "base_dimensions": "448x768",
            "upscale_4x_enabled": EXP02_ENABLE_UPSCALE_4X,
            "upscale_profile": EXP02_UPSCALE_PROFILE,
            "final_hd_dimensions": "1792x3072",
            "offload_to_cpu": z05_sum["offload_to_cpu"],
        },
        "loras_configured": {
            "frame_1_t2i": EXP02_T2I_LORAS,
            "frames_2_to_5_i2i": EXP02_I2I_LORAS,
            "weights": EXP02_LORA_WEIGHTS,
        },
        "prompt_files": {
            "system_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SYSTEM),
            "system_prompt_chars": len(sys_p),
            "story_beats": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_STORY),
            "story_beats_chars": len(story_p),
        },
        "output_dir": str(OUTPUT_DIR),
        "target_frames": FRAME_FILENAMES,
        "all_7_modules_status": {
            "Z01_llm_max_tokens": z01_llm_engine.get_settings_summary()["max_tokens"],
            "Z02_vlm_source": z02_vlm_ocr.get_settings_summary()["source_mode"],
            "Z03_max_prompt_chars": z03_text_encoder.get_settings_summary()["max_prompt_chars"],
            "Z04_diffusion_ready": z04_diffusion_model.is_ready,
            "Z05_batch_ready": z05_sum["all_core_models_ready"],
            "Z06_all_4_loras_ready": z06_lora_manager.get_settings_summary()["all_4_loras_ready"],
            "Z07_all_2_upscalers_ready": z07_upscaler_engine.get_settings_summary()["all_2_upscalers_ready"],
            "sd_cli_binary": z05_sum["sd_cli_binary"],
        },
    }
    console.print_json(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP02: Siri Cerita Animasi Bengkel PS2 (448x768 -> 4x HD)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi & semua 7 modul tanpa menjana gambar.")
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run_check()
        return

    exp_ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 02 :: SIRI ANIMASI BENGKEL PS2 (448x768 -> 1792x3072 4x HD)[/bold white]\n"
            f"[dim]Mula: {exp_ts_start} | LoRA: COMIC + CONSISTENCY | Upscaler: RealESRGAN Anime 4x[/dim]",
            border_style="bright_green",
        )
    )

    t_start = time.perf_counter()
    prompts, z01_timing = step1_generate_anime_prompts_via_z01()
    batch_report = step2_run_batch_anime_generation(prompts)
    ocr_reports, z02_timing = step3_verify_anime_frames_via_z02(batch_report)
    total_sec = round(time.perf_counter() - t_start, 2)
    exp_ts_end = _now_ts()

    render_rich_timestamp_summary(
        exp_ts_start=exp_ts_start,
        exp_ts_end=exp_ts_end,
        total_sec=total_sec,
        z01_timing=z01_timing,
        batch_report=batch_report,
        z02_timing=z02_timing,
        ocr_reports=ocr_reports,
    )

    report_path = OUTPUT_DIR / "exp02_summary_report.json"
    report_data = {
        "experiment": "exp02_anime_workshop_story",
        "experiment_timestamp_start": exp_ts_start,
        "experiment_timestamp_end": exp_ts_end,
        "total_elapsed_sec": total_sec,
        "z01_timing": z01_timing,
        "batch_generation": batch_report,
        "z02_timing": z02_timing,
        "vlm_ocr_verification": ocr_reports,
    }
    report_path.write_text(json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[bold green]✔ Laporan penuh dengan timestamp disimpan di:[/bold green] {report_path}")


if __name__ == "__main__":
    main()
