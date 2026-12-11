#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 03: BENCHMARK SAIZ & 5 GAYA KARTUN
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp03_benchmark_size_and_styles.py
# TUJUAN: Membandingkan Pilihan A (272x480 -> 1080x1920) vs Pilihan B (320x576 -> 1080x1920)
#         merentas 5 tetapan gaya/LoRA berbeza x 2 gambar (T2I + I2I) = 20 gambar,
#         dengan penyelarasan i2i_ref_max_dim (480px/576px) & PNG compress_level=9.
# ==============================================================================

# [PENANDA FUNGSI: EXP03_01_AUTO_VENV_DAN_IMPORT_MODUL]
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
from Z03_flux_text_encoder import z03_text_encoder
from Z04_flux_diffusion_model import z04_diffusion_model
from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z06_flux_lora_manager import z06_lora_manager
from Z07_flux_upscaler_engine import z07_upscaler_engine

console = Console()

# [PENANDA FUNGSI: EXP03_02_KONFIGURASI_2_SAIZ_DAN_5_TETAPAN_GAYA]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp03_benchmark"
PROMPT_FILE_SYSTEM: str = "exp03_01_style_benchmark_system.txt"
PROMPT_FILE_THEMES: str = "exp03_02_style_benchmark_themes.txt"
EXP03_BASE_SEED: int = 20261213

SIZE_CANDIDATES: List[Dict[str, Any]] = [
    {
        "size_code": "A_272x480",
        "label": "Pilihan A (272x480 -> 1080x1920)",
        "preset": "VERTICAL_272_480",
        "base_dim": "272x480",
        "i2i_ref_max_dim": 480,
    },
    {
        "size_code": "B_320x576",
        "label": "Pilihan B (320x576 -> 1080x1920)",
        "preset": "VERTICAL_320_576",
        "base_dim": "320x576",
        "i2i_ref_max_dim": 576,
    },
]

STYLE_SETTINGS: List[Dict[str, Any]] = [
    {
        "style_code": "S1",
        "name": "S1_FLAT_2D_REELS",
        "desc": "Kartun 2D Rata Reels (Tanpa LoRA - Paling Ringan)",
        "t2i_loras": [],
        "i2i_loras": [],
        "lora_weights": {},
        "include_hints": False,
    },
    {
        "style_code": "S2",
        "name": "S2_COMIC_CELSHADED",
        "desc": "Komik & Anime 2D (LoRA COMIC + CONSISTENCY)",
        "t2i_loras": ["COMIC"],
        "i2i_loras": ["COMIC", "CONSISTENCY"],
        "lora_weights": {"COMIC": 0.85, "CONSISTENCY": 0.80},
        "include_hints": True,
    },
    {
        "style_code": "S3",
        "name": "S3_STORYBOOK_SOFT",
        "desc": "Ilustrasi Buku Cerita Lembut (COMIC 0.55 + CONSISTENCY)",
        "t2i_loras": ["COMIC"],
        "i2i_loras": ["COMIC", "CONSISTENCY"],
        "lora_weights": {"COMIC": 0.55, "CONSISTENCY": 0.80},
        "include_hints": False,
    },
    {
        "style_code": "S4",
        "name": "S4_RETRO_PIXEL_PS2",
        "desc": "Seni Piksel Retro 32-Bit (LoRA PIXELART + CONSISTENCY)",
        "t2i_loras": ["PIXELART"],
        "i2i_loras": ["PIXELART", "CONSISTENCY"],
        "lora_weights": {"PIXELART": 0.85, "CONSISTENCY": 0.75},
        "include_hints": True,
    },
    {
        "style_code": "S5",
        "name": "S5_DYNAMIC_POSE_ANIME",
        "desc": "Aksi Dinamik (LoRA COMIC + CONSISTENCY + POSE)",
        "t2i_loras": ["COMIC"],
        "i2i_loras": ["COMIC", "CONSISTENCY", "POSE"],
        "lora_weights": {"COMIC": 0.80, "CONSISTENCY": 0.75, "POSE": 0.75},
        "include_hints": True,
    },
]

FALLBACK_STYLE_PROMPTS: Dict[str, Dict[str, str]] = {
    "S1": {
        "frame1": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, simple cel-shaded colors, "
            "centered vertical composition with open sky at top and clean ground at bottom. A cheerful Malay "
            "kampung farmer wearing a woven straw sun hat, light blue collared shirt, and brown trousers stands "
            "in the center of a tidy backyard beside a wooden duck coop, feeding five cute white ducks from a "
            "red plastic bowl under bright daylight, clean uncluttered background, no text."
        ),
        "frame2": (
            "Keep the exact same 2D vector cartoon Malay farmer, woven straw sun hat, light blue collared shirt, "
            "and brown trousers from the reference image. Centered vertical framing, he smiles warmly and points "
            "with one hand toward a clean dry bamboo duck shelter with a blue roof while the white ducks gather "
            "happily around a water drinker in the tidy backyard, clean bold outlines, flat vibrant cartoon colors, no text."
        ),
    },
    "S2": {
        "frame1": (
            "Vibrant 2D cel-shaded anime illustration, clean bold ink lineart, centered vertical composition. "
            "A friendly young Southeast Asian street-food chef with short spiky black hair, white cloth headband, "
            "and red apron over a black t-shirt stands behind a glowing night-market noodle stall, tossing golden "
            "noodles in a steaming iron wok under warm hanging paper lanterns, clean uncluttered background, no text."
        ),
        "frame2": (
            "Keep the exact same 2D anime chef, face, short spiky black hair, white headband, and red apron from "
            "the reference image. Centered vertical shot as he leans forward with a proud cheerful smile, holding "
            "up a steaming ceramic bowl of soup noodles with chopsticks in both hands in front of the warm glowing "
            "night-market stall lanterns, vibrant cel-shaded colors, clean bold lineart, no text."
        ),
    },
    "S3": {
        "frame1": (
            "Warm hand-drawn children's storybook cartoon illustration, soft gouache and ink outlines, centered "
            "vertical framing. A curious little girl wearing a bright yellow hooded raincoat and red rubber boots "
            "stands in the center of a misty tropical bamboo garden path after rain, holding a small glowing "
            "wooden lantern amidst large green ferns, clean simple background, no text."
        ),
        "frame2": (
            "Keep the exact same storybook cartoon little girl, face, yellow hooded raincoat, and red rubber boots "
            "from the reference image. Centered vertical framing as she kneels happily on the mossy stone path, "
            "smiling closely at a bright green tree frog sitting on a wide taro leaf with sparkling raindrops, "
            "warm soft storybook colors, clean ink outlines, no text."
        ),
    },
    "S4": {
        "frame1": (
            "Crisp 32-bit retro console pixel art illustration, vibrant nostalgic color palette, centered vertical "
            "framing. A young gamer boy wearing a blue cap backwards, oversized silver headphones, and a green "
            "hoodie sits cross-legged on a bedroom rug in the center of the frame, holding a classic wired controller "
            "in front of a glowing silver CRT television on a wooden stand, clean pixel edges, no text."
        ),
        "frame2": (
            "Keep the exact same 32-bit pixel art gamer boy, blue cap, oversized headphones, and green hoodie from "
            "the reference image. Centered vertical shot as he jumps up cheering with both arms raised in victory "
            "while colorful pixel fireworks flash across the glowing CRT television screen in his cozy bedroom, "
            "crisp nostalgic pixel art style, no text."
        ),
    },
    "S5": {
        "frame1": (
            "Dynamic 2D action anime illustration, clean bold ink lineart, cel-shaded sunrise lighting, centered "
            "vertical framing. A young Malaysian silat martial artist wearing a traditional navy blue baju silat "
            "uniform and gold waist sash stands centered on a wooden riverside platform in a calm focused opening "
            "stance against a warm golden morning sky, uncluttered background, no text."
        ),
        "frame2": (
            "Keep the exact same 2D anime martial artist, face, navy blue baju silat uniform, and gold waist sash "
            "from the reference image. Centered vertical dynamic angle as he leaps into a powerful mid-air martial "
            "arts kick above the wooden riverside platform with crisp wind motion lines and golden sunrise rim light, "
            "vibrant cel-shaded comic style, no text."
        ),
    },
}


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: EXP03_03_FASA_1_JANA_5_PASANGAN_PROMPT_Z01]
def step1_prepare_style_prompts_via_z01() -> Tuple[Dict[str, Dict[str, str]], Dict[str, Any]]:
    """Memuatkan Z01 untuk menjana 5 pasangan prompt gaya berbeza, kemudian terus unload()."""
    ts_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/2[/bold cyan] :: Menyediakan 5 Pasangan Prompt Gaya Kartun ([yellow]Z01[/yellow]) | "
            f"Mula: [bold]{ts_start}[/bold]",
            border_style="cyan",
        )
    )
    sys_prompt = load_prompt_template(PROMPT_FILE_SYSTEM)
    usr_prompt = load_prompt_template(PROMPT_FILE_THEMES)
    timing: Dict[str, Any] = {
        "timestamp_start": ts_start,
        "timestamp_end": "",
        "load_sec": 0.0,
        "infer_sec": 0.0,
        "unload_sec": 0.0,
        "source": "FALLBACK_5_STYLES",
    }

    prompts_map: Dict[str, Dict[str, str]] = {k: dict(v) for k, v in FALLBACK_STYLE_PROMPTS.items()}
    try:
        with console.status("[bold cyan]Memuatkan Z01 ke RAM...[/bold cyan]", spinner="dots"):
            t0 = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t0, 2)

        with console.status("[bold cyan]Menjana 5 pasangan prompt (S1..S5)...[/bold cyan]", spinner="dots"):
            res = z01_llm_engine.generate_stateless(
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                mood_code="M3_SEMBANG_KOMUNITI",
            )
            timing["infer_sec"] = float(res.get("elapsed_sec") or 0.0)

        m = re.search(r"\{[\s\S]*\}", res.get("text") or "")
        if m:
            try:
                parsed = json.loads(m.group(0))
                styles_obj = parsed.get("styles")
                if isinstance(styles_obj, dict):
                    valid_cnt = 0
                    for scode in ("S1", "S2", "S3", "S4", "S5"):
                        entry = styles_obj.get(scode)
                        if isinstance(entry, dict) and entry.get("frame1") and entry.get("frame2"):
                            prompts_map[scode] = {
                                "frame1": clean_generated_prompt_line(str(entry["frame1"])),
                                "frame2": clean_generated_prompt_line(str(entry["frame2"])),
                            }
                            valid_cnt += 1
                    if valid_cnt == 5:
                        timing["source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        console.print(
            f"  [green]✔[/green] [{_now_ts()}] 5 pasangan prompt gaya siap ([bold]{timing['source']}[/bold]) | "
            f"Muat: {timing['load_sec']}s | Inferens: {timing['infer_sec']}s"
        )
        return prompts_map, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z01 dinyahmuat ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP03_04_FASA_2_UJIAN_20_GAMBAR_2_SAIZ_X_5_GAYA]
def step2_run_20_image_benchmark(prompts_map: Dict[str, Dict[str, str]]) -> List[Dict[str, Any]]:
    """
    Menjalankan 20 gambar ujian:
    2 Saiz (Pilihan A 272x480 vs Pilihan B 320x576) x 5 Gaya (S1..S5) x 2 Gambar (T2I + I2I),
    semuanya dibesarkan 4x dan dilaraskan kepada 1080x1920 PNG optimum.
    """
    ts_phase = _now_ts()
    console.print(
        Panel(
            f"[bold magenta]FASA 2/2[/bold magenta] :: Benchmark 20 Gambar (2 Saiz x 5 Gaya x 2 Bingkai -> 1080x1920) | "
            f"Mula: [bold]{ts_phase}[/bold]",
            border_style="magenta",
        )
    )
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    all_runs: List[Dict[str, Any]] = []
    img_counter = 0

    for s_idx, sz in enumerate(SIZE_CANDIDATES, 1):
        size_code = sz["size_code"]
        preset_name = sz["preset"]
        ref_dim = int(sz["i2i_ref_max_dim"])
        console.print(f"\n[bold yellow]>>> MENGUJI {sz['label']} (I2I Ref Max: {ref_dim}px) <<<[/bold yellow]")

        for st_idx, st in enumerate(STYLE_SETTINGS, 1):
            scode = st["style_code"]
            sname = st["name"]
            pair_prompts = prompts_map[scode]
            seed_base = EXP03_BASE_SEED + (s_idx * 100) + (st_idx * 10)

            frames_spec = [
                {
                    "filename": f"{size_code}__{sname}__01_T2I.png",
                    "prompt": pair_prompts["frame1"],
                    "seed": seed_base + 1,
                },
                {
                    "filename": f"{size_code}__{sname}__02_I2I.png",
                    "prompt": pair_prompts["frame2"],
                    "seed": seed_base + 2,
                },
            ]

            def _on_done(res: Dict[str, Any], _sc: str = size_code, _sn: str = sname) -> None:
                nonlocal img_counter
                img_counter += 1
                res["global_index"] = img_counter
                res["size_code"] = _sc
                res["style_name"] = _sn
                if res.get("ok"):
                    console.print(
                        f"  [green]✔[/green] [{img_counter:02d}/20] [{res.get('timestamp_start')} -> {res.get('timestamp_end')}] "
                        f"[bold]{res.get('filename')}[/bold] | Mod: [cyan]{res.get('mode')}[/cyan] | "
                        f"Jana: [yellow]{res.get('gen_sec')}s[/yellow] + Upscale: [yellow]{res.get('upscale_sec')}s[/yellow] = "
                        f"[bold green]{res.get('elapsed_sec')}s[/bold green] | "
                        f"Saiz: [bold]{res.get('output_mb')} MB[/bold] ({res.get('final_dimensions')})"
                    )
                else:
                    console.print(
                        f"  [bold red]✘ GAGAL[/bold red] [{img_counter:02d}/20] {res.get('filename')}: "
                        f"{res.get('error') or res.get('stderr_tail')}"
                    )

            batch_res = z05_vae_pipeline.generate_batch_story_session(
                frames_spec=frames_spec,
                output_dir=OUTPUT_DIR,
                preset=preset_name,
                base_seed=seed_base,
                t2i_lora_keys=st["t2i_loras"],
                i2i_lora_keys=st["i2i_loras"],
                lora_weights=st["lora_weights"],
                include_lora_hints=bool(st["include_hints"]),
                i2i_ref_max_dim=ref_dim,
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
                on_frame_done=_on_done,
            )
            all_runs.append(
                {
                    "size_code": size_code,
                    "size_label": sz["label"],
                    "base_dim": sz["base_dim"],
                    "i2i_ref_max_dim": ref_dim,
                    "style_code": scode,
                    "style_name": sname,
                    "style_desc": st["desc"],
                    "batch_total_sec": batch_res["batch_total_sec"],
                    "ok": batch_res["ok"],
                    "frames": batch_res["frames"],
                }
            )
            gc.collect()

    return all_runs


# [PENANDA FUNGSI: EXP03_05_JADUAL_PERBANDINGAN_RICH_DAN_MAIN_RUNNER]
def render_comparison_table(runs: List[Dict[str, Any]], ts_start: str, ts_end: str, total_sec: float) -> None:
    tbl = Table(
        title=f"PERBANDINGAN BENCHMARK 20 GAMBAR: PILIHAN A (272x480) VS PILIHAN B (320x576) ({ts_start} -> {ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Saiz Asas", style="bold yellow")
    tbl.add_column("Gaya / Tetapan LoRA", style="bold cyan")
    tbl.add_column("Masa Frame 1 (T2I)", justify="right", style="green")
    tbl.add_column("Masa Frame 2 (I2I)", justify="right", style="green")
    tbl.add_column("Jumlah 2 Gambar", justify="right", style="bold yellow")
    tbl.add_column("Saiz Fail (F1 / F2)", justify="right", style="white")

    for r in runs:
        f_list = r.get("frames") or []
        f1 = f_list[0] if len(f_list) > 0 else {}
        f2 = f_list[1] if len(f_list) > 1 else {}
        t1 = f"{f1.get('elapsed_sec', 0.0)}s" if f1.get("ok") else "GAGAL"
        t2 = f"{f2.get('elapsed_sec', 0.0)}s" if f2.get("ok") else "GAGAL"
        sz_str = (
            f"{f1.get('output_mb', 0.0)} MB / {f2.get('output_mb', 0.0)} MB"
            if (f1.get("ok") and f2.get("ok"))
            else "-"
        )
        tbl.add_row(
            r["base_dim"],
            r["style_name"],
            t1,
            t2,
            f"{r['batch_total_sec']}s",
            sz_str,
        )

    tbl.add_section()
    tbl.add_row(
        "[bold]JUMLAH 20 GAMBAR[/bold]",
        "Semua 10 Pasangan Ujian",
        "-",
        "-",
        f"[bold yellow]{total_sec}s[/bold yellow]",
        "1080x1920 HD",
    )
    console.print()
    console.print(tbl)


def run_dry_run_check() -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    thm_p = load_prompt_template(PROMPT_FILE_THEMES)
    z05_sum = z05_vae_pipeline.get_settings_summary()
    summary = {
        "experiment": "exp03_benchmark_size_and_styles",
        "total_images_planned": len(SIZE_CANDIDATES) * len(STYLE_SETTINGS) * 2,
        "size_candidates": SIZE_CANDIDATES,
        "style_settings": [
            {
                "code": s["style_code"],
                "name": s["name"],
                "desc": s["desc"],
                "t2i_loras": s["t2i_loras"],
                "i2i_loras": s["i2i_loras"],
            }
            for s in STYLE_SETTINGS
        ],
        "final_hd_output": "1080x1920 PNG (optimize=True, compress_level=9)",
        "prompt_files": {
            "system_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SYSTEM),
            "system_chars": len(sys_p),
            "themes_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_THEMES),
            "themes_chars": len(thm_p),
        },
        "output_dir": str(OUTPUT_DIR),
        "modules_ready": {
            "Z01_llm": z01_llm_engine.get_settings_summary()["source_mode"],
            "Z03_text_encoder": z03_text_encoder.is_ready,
            "Z04_diffusion_offload_to_cpu": z04_diffusion_model.get_settings_summary()["offload_to_cpu"],
            "Z05_vae_ready": z05_sum["all_core_models_ready"],
            "Z06_loras_ready": z06_lora_manager.get_settings_summary()["all_4_loras_ready"],
            "Z07_upscalers_ready": z07_upscaler_engine.get_settings_summary()["all_2_upscalers_ready"],
            "sd_cli_binary": z05_sum["sd_cli_binary"],
        },
    }
    console.print_json(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP03: Benchmark 20 Gambar (Pilihan A vs B x 5 Gaya Kartun)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi 20 gambar ujian tanpa menjana.")
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run_check()
        return

    ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 03 :: BENCHMARK 20 GAMBAR (PILIHAN A 272x480 VS PILIHAN B 320x576)[/bold white]\n"
            f"[dim]Mula: {ts_start} | 5 Gaya Kartun x 2 Saiz x 2 Bingkai (T2I + I2I) -> 1080x1920 Full HD[/dim]",
            border_style="bright_green",
        )
    )

    t0 = time.perf_counter()
    prompts_map, z01_timing = step1_prepare_style_prompts_via_z01()
    runs = step2_run_20_image_benchmark(prompts_map)
    total_sec = round(time.perf_counter() - t0, 2)
    ts_end = _now_ts()

    render_comparison_table(runs, ts_start, ts_end, total_sec)

    report_path = OUTPUT_DIR / "exp03_benchmark_report.json"
    report_path.write_text(
        json.dumps(
            {
                "experiment": "exp03_benchmark_size_and_styles",
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "total_elapsed_sec": total_sec,
                "z01_timing": z01_timing,
                "benchmark_runs": runs,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    console.print(f"[bold green]✔ Laporan penuh 20 gambar disimpan di:[/bold green] {report_path}")


if __name__ == "__main__":
    main()
