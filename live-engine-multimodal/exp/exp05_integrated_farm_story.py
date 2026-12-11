#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 05: VIDEO BERCERITA KOLAM KELI 3-IN-1
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp05_integrated_farm_story.py
# ALIRAN: 1) Z01 (LLM) jana skrip BM + prompt Flat 2D (8 babak) -> unload()
#         2) Z09 (edge-tts) jana suara Melayu + sarikata .srt (Master Clock)
#         3) Z03..Z07 jana lukisan Flat 2D (272x480 -> 1080x1920 Full HD)
#         4) Z08 (Wan 2.2 I2V 9-bingkai 192x336) + Z09 cantum sarikata & MP4 akhir
# ==============================================================================

# [PENANDA FUNGSI: EXP05_01_AUTO_VENV_DAN_IMPORT_SEMUA_MODUL]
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
from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z08_wan22_video_engine import z08_video_engine
from Z09_tts_subtitle_assembler import z09_tts_assembler

console = Console()

# [PENANDA FUNGSI: EXP05_02_TETAPAN_CERITA_FLAT_2D_DAN_9_BINGKAI]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp05_catfish_story"
PROMPT_FILE_SYSTEM: str = "exp05_01_story_system.txt"
PROMPT_FILE_BEATS: str = "exp05_02_catfish_farm_beats.txt"

EXP05_IMAGE_PRESET: str = "VERTICAL_272_480"
EXP05_VIDEO_PRESET: str = "VID_MICRO_192x336"
EXP05_VIDEO_FRAMES: int = 9
EXP05_VIDEO_STEPS: int = 6
EXP05_BASE_SEED: int = 20261215

FALLBACK_STORY_SCENES: List[Dict[str, Any]] = [
    {
        "scene_no": 1,
        "title_bm": "Idea Sistem 3 Dalam 1",
        "narration_bm": "Halaman rumah masih kosong? Jom bina sistem tiga dalam satu: ikan keli, sayur segar, dan ayam kampung!",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing with open sky at top and clean grass at bottom. A cheerful Malay farmer wearing a woven straw sun "
            "hat, light blue collared shirt, and brown trousers stands in a sunny green backyard pointing happily at "
            "three cute icons of a catfish, green leafy vegetable, and brown chicken, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, the cheerful Malay farmer smiles and waves his hand gently while "
            "soft clouds drift across the bright blue sky and green grass sways in a light breeze."
        ),
    },
    {
        "scene_no": 2,
        "title_bm": "Langkah 1: Bina Kolam Keli",
        "narration_bm": "Langkah pertama, bina kolam segiempat kemas menggunakan kanvas biru tebal dan pastikan tapaknya betul-betul rata.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. The same cheerful Malay farmer in a woven straw sun hat and light blue shirt stands beside a neat "
            "rectangular blue canvas fish pond in the green backyard, holding a wooden spade with clean water filling "
            "the pond, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, clean blue water ripples gently inside the rectangular pond while "
            "the farmer nods cheerfully beside the pond edge."
        ),
    },
    {
        "scene_no": 3,
        "title_bm": "Langkah 2: Baiki Sistem Saliran",
        "narration_bm": "Paling penting, pasang paip saliran limpah berjaring di dinding kolam supaya air hujan tak melimpah dan ikan tak lemas.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. Close-up cutaway view showing the cheerful Malay farmer installing a white PVC overflow drainage "
            "pipe fitted with a fine wire mesh screen near the top edge of the blue fish pond while rainwater drains "
            "safely outside, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, excess water flows smoothly out through the white PVC overflow pipe "
            "while the mesh filter keeps fish safely inside the pond."
        ),
    },
    {
        "scene_no": 4,
        "title_bm": "Langkah 3: Lepas Benih Keli",
        "narration_bm": "Bila air kolam sudah stabil dan bebas klorin, barulah kita lepaskan anak ikan keli yang sihat ke dalam kolam.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. The cheerful Malay farmer in a straw sun hat and light blue shirt kneels beside the blue canvas "
            "pond, tilting a blue plastic pail to gently release cute dark catfish fingerlings into the clear rippling "
            "water, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, baby catfish swim playfully into the rippling pond water as gentle "
            "splashes sparkle in the warm sunlight."
        ),
    },
    {
        "scene_no": 5,
        "title_bm": "Langkah 4: Tanam Sayur Tepi Kolam",
        "narration_bm": "Di sepanjang tebing kolam pula, susun batas tanah dan polibeg berisi sayur kangkung serta sawi yang subur.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. The cheerful Malay farmer plants lush green kangkung and sawi leafy vegetables inside neat brown "
            "raised garden beds lined up right next to the blue catfish pond under a bright sunny sky, uncluttered "
            "background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, lush green vegetable leaves sway gently in the breeze beside the "
            "calm blue pond as the farmer tends the garden bed."
        ),
    },
    {
        "scene_no": 6,
        "title_bm": "Langkah 5: Siram Guna Air Kolam",
        "narration_bm": "Gunakan air kolam ikan keli untuk menyiram sayur kerana ia kaya baja semula jadi yang buat pokok cepat gemuk.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. The cheerful Malay farmer uses a green watering can filled from the catfish pond to sprinkle "
            "water droplets over the thriving green sawi and kangkung plants beside the pond, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, sparkling water droplets shower from the watering can onto the bright "
            "green vegetable leaves beside the rippling pond."
        ),
    },
    {
        "scene_no": 7,
        "title_bm": "Langkah 6: Bina Sangkar Ayam",
        "narration_bm": "Seterusnya, bina sangkar ayam bertiang di atas pinggir kolam dengan lantai berjaring jarang supaya mudah diurus.",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. A tidy wooden chicken coop with a blue roof and wire-mesh floor stands on sturdy stilts overhanging "
            "the edge of the blue catfish pond while the smiling Malay farmer checks the coop door, uncluttered "
            "background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, brown hens move happily inside the wooden coop above the pond while "
            "gentle ripples shimmer on the water below."
        ),
    },
    {
        "scene_no": 8,
        "title_bm": "Langkah 7: Kitaran Makanan & Hasil",
        "narration_bm": "Sisa dedak ayam yang jatuh terus jadi makanan ikan keli. Jimat kos, tiada pembaziran, hasil pun berganda!",
        "image_prompt": (
            "Clean flat 2D vector cartoon illustration, bold dark outlines, bright cel-shaded colors, centered vertical "
            "framing. Inside the elevated wire-floor coop, brown chickens peck feed while tiny crumbs drop into the "
            "pond for happy catfish below, and the smiling Malay farmer holds a woven basket full of fresh vegetables "
            "and eggs, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Smooth 2D flat cartoon animation, chickens peck cheerfully in the coop, catfish splash happily in the "
            "pond below, and the farmer beams proudly holding his harvest basket."
        ),
    },
]


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: EXP05_03_FASA_1_JANA_SKRIP_DAN_PROMPT_Z01]
def step1_generate_story_scenes_via_z01(max_scenes: int) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    ts_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/3[/bold cyan] :: Menyusun Skrip & Prompt Flat 2D ([yellow]Z01 - Qwen3.5-4B[/yellow]) | "
            f"Mula: [bold]{ts_start}[/bold]",
            border_style="cyan",
        )
    )
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    usr_p = load_prompt_template(PROMPT_FILE_BEATS)
    timing: Dict[str, Any] = {
        "timestamp_start": ts_start,
        "timestamp_end": "",
        "load_sec": 0.0,
        "infer_sec": 0.0,
        "unload_sec": 0.0,
        "source": "FALLBACK_8_SCENES",
    }

    scenes = [dict(s) for s in FALLBACK_STORY_SCENES]
    try:
        with console.status("[bold cyan]Memuatkan Z01 ke RAM...[/bold cyan]", spinner="dots"):
            t0 = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t0, 2)

        with console.status("[bold cyan]Menjana 8 babak penceritaan kolam keli & ayam...[/bold cyan]", spinner="dots"):
            res = z01_llm_engine.generate_stateless(
                system_prompt=sys_p,
                user_prompt=usr_p,
                mood_code="M4_NOSTALGIA_CERIA",
            )
            timing["infer_sec"] = float(res.get("elapsed_sec") or 0.0)

        m = re.search(r"\{[\s\S]*\}", res.get("text") or "")
        if m:
            try:
                parsed = json.loads(m.group(0))
                raw_scenes = parsed.get("scenes")
                if isinstance(raw_scenes, list) and len(raw_scenes) >= 6:
                    cleaned_list: List[Dict[str, Any]] = []
                    for idx, item in enumerate(raw_scenes[:8], 1):
                        if not isinstance(item, dict):
                            continue
                        nar = clean_generated_prompt_line(str(item.get("narration_bm") or ""))
                        img_p = clean_generated_prompt_line(str(item.get("image_prompt") or ""))
                        mot_p = clean_generated_prompt_line(str(item.get("motion_prompt") or ""))
                        if nar and img_p and mot_p:
                            cleaned_list.append(
                                {
                                    "scene_no": idx,
                                    "title_bm": str(item.get("title_bm") or f"Babak {idx}").strip(),
                                    "narration_bm": nar,
                                    "image_prompt": img_p,
                                    "motion_prompt": mot_p,
                                }
                            )
                    if len(cleaned_list) >= 6:
                        scenes = cleaned_list
                        timing["source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        chosen = scenes[: max(1, min(len(scenes), int(max_scenes)))]
        console.print(
            f"  [green]✔[/green] [{_now_ts()}] {len(chosen)} babak cerita siap ([bold]{timing['source']}[/bold]) | "
            f"Muat: {timing['load_sec']}s | Inferens: {timing['infer_sec']}s"
        )
        return chosen, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z01 dinyahmuat sepenuhnya ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP05_04_FASA_2_DAN_3_SUARA_LUKISAN_VIDEO_DAN_CANTUMAN]
def run_story_production_pipeline(
    scenes: List[Dict[str, Any]],
    *,
    animate_with_wan22: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    scenes_dir = OUTPUT_DIR / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)

    console.print(
        Panel(
            f"[bold magenta]FASA 2/3[/bold magenta] :: Suara edge-tts + Lukisan Flat 2D (272x480 -> 1080x1920) "
            f"+ {'Gerakan 9-Bingkai Wan 2.2' if animate_with_wan22 else 'Zoom Ken Burns Pantas'}",
            border_style="magenta",
        )
    )

    scene_records: List[Dict[str, Any]] = []
    ready_mp4s: List[str] = []

    for sc in scenes:
        s_no = int(sc["scene_no"])
        stem = f"scene_{s_no:02d}"
        ts_sc_start = _now_ts()
        t_sc0 = time.perf_counter()
        console.print(f"\n[bold yellow]>>> BABAK {s_no}/{len(scenes)}: {sc['title_bm']} <<<[/bold yellow]")

        # A. Jana Audio edge-tts + Sarikata .srt (Master Clock)
        tts_res = z09_tts_assembler.generate_scene_voice_and_srt(
            narration_text=sc["narration_bm"],
            output_dir=scenes_dir,
            scene_stem=stem,
        )
        dur_sec = float(tts_res["duration_sec"])
        console.print(
            f"  [green]✔[/green] Suara Melayu & SRT siap ({dur_sec}s audio | {tts_res['elapsed_sec']}s proses)"
        )

        # B. Jana Gambar Flat 2D (272x480 -> 1080x1920 Full HD, Tanpa LoRA)
        img_path = scenes_dir / f"{stem}_flat2d_1080p.png"
        img_res = z05_vae_pipeline.generate_text_to_image(
            prompt=sc["image_prompt"],
            output_path=img_path,
            preset=EXP05_IMAGE_PRESET,
            seed=EXP05_BASE_SEED + s_no,
            lora_keys=[],
            enable_upscale_4x=True,
            upscale_profile="PTH_ANIME_4X",
            final_target_size=(1080, 1920),
        )
        if not img_res.get("ok"):
            console.print(f"  [bold red]✘ GAGAL Lukisan Babak {s_no}:[/bold red] {img_res.get('stderr_tail')}")
            break
        console.print(
            f"  [green]✔[/green] Lukisan Flat 2D HD siap ({img_res['output_mb']} MB | {img_res['elapsed_sec']}s)"
        )

        # C. Animasikan 9-Bingkai Wan 2.2 (jika aktif) & Tampal Sarikata + Audio
        visual_for_sub: Path = img_path
        vid_elapsed = 0.0
        if animate_with_wan22:
            raw_loop_mp4 = scenes_dir / f"{stem}_micro_loop.mp4"
            with console.status(
                f"[bold magenta]Menjana gerakan mikro {EXP05_VIDEO_FRAMES} bingkai ({EXP05_VIDEO_PRESET})...[/bold magenta]",
                spinner="bouncingBar",
            ):
                vid_res = z08_video_engine.generate_micro_motion_slide(
                    init_image=img_path,
                    motion_prompt=sc["motion_prompt"],
                    output_mp4_path=raw_loop_mp4,
                    target_duration_sec=dur_sec,
                    preset=EXP05_VIDEO_PRESET,
                    video_frames=EXP05_VIDEO_FRAMES,
                    steps=EXP05_VIDEO_STEPS,
                    seed=EXP05_BASE_SEED + 100 + s_no,
                )
            if vid_res.get("ok"):
                visual_for_sub = raw_loop_mp4
                vid_elapsed = float(vid_res.get("elapsed_sec") or 0.0)
                console.print(
                    f"  [green]✔[/green] Gerakan 9-bingkai siap ({vid_elapsed}s) -> menggabungkan sarikata & suara..."
                )
            else:
                console.print(
                    f"  [yellow]⚠ Wan 2.2 gagal pada Babak {s_no}, guna gambar HD dengan zoom lembut.[/yellow]"
                )

        final_scene_mp4 = scenes_dir / f"{stem}_subtitled.mp4"
        sub_res = z09_tts_assembler.render_subtitled_scene_mp4(
            visual_source_path=visual_for_sub,
            mp3_path=tts_res["mp3_path"],
            srt_path=tts_res["srt_path"],
            output_mp4_path=final_scene_mp4,
            duration_sec=dur_sec,
        )
        sc_total = round(time.perf_counter() - t_sc0, 2)
        ts_sc_end = _now_ts()

        if sub_res.get("ok"):
            ready_mp4s.append(str(final_scene_mp4))
            console.print(
                f"  [bold green]✔ BABAK {s_no} SELESAI[/bold green] [{ts_sc_start} -> {ts_sc_end}] | "
                f"Tempoh Video: [bold]{dur_sec}s[/bold] | Masa Proses: [bold yellow]{sc_total}s[/bold yellow]"
            )
        else:
            console.print(f"  [bold red]✘ GAGAL Cantum Babak {s_no}:[/bold red] {sub_res.get('stderr_tail')}")

        scene_records.append(
            {
                "scene_no": s_no,
                "title_bm": sc["title_bm"],
                "narration_bm": sc["narration_bm"],
                "timestamp_start": ts_sc_start,
                "timestamp_end": ts_sc_end,
                "video_duration_sec": dur_sec,
                "image_sec": img_res.get("elapsed_sec", 0.0),
                "video_gen_sec": vid_elapsed,
                "total_process_sec": sc_total,
                "final_scene_mp4": str(final_scene_mp4) if sub_res.get("ok") else None,
            }
        )
        gc.collect()

    # Fasa 3: Cantum semua babak menjadi 1 video penuh Reels/TikTok
    console.print(
        Panel(
            f"[bold green]FASA 3/3[/bold green] :: Mencantum {len(ready_mp4s)} Babak ke Video Akhir 1080x1920 MP4",
            border_style="green",
        )
    )
    final_video_path = OUTPUT_DIR / "exp05_KOLAM_KELI_SAYUR_AYAM_FULL_1080x1920.mp4"
    concat_res = z09_tts_assembler.concat_scene_videos(
        scene_mp4_paths=ready_mp4s,
        final_mp4_path=final_video_path,
    )
    return scene_records, concat_res


# [PENANDA FUNGSI: EXP05_05_LAPORAN_JADUAL_DAN_MAIN_RUNNER]
def render_final_report_table(
    ts_start: str,
    ts_end: str,
    total_sec: float,
    scene_records: List[Dict[str, Any]],
    concat_res: Dict[str, Any],
) -> None:
    tbl = Table(
        title=f"LAPORAN VIDEO BERCERITA EKSPERIMEN 05 ({ts_start} -> {ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Babak", style="bold cyan")
    tbl.add_column("Tajuk Pengajaran", style="white")
    tbl.add_column("Durasi Video", justify="right", style="green")
    tbl.add_column("Masa Lukis", justify="right", style="yellow")
    tbl.add_column("Masa 9-Bingkai", justify="right", style="magenta")
    tbl.add_column("Jumlah Proses", justify="right", style="bold yellow")

    for r in scene_records:
        tbl.add_row(
            f"Babak {r['scene_no']}",
            r["title_bm"],
            f"{r['video_duration_sec']}s",
            f"{r['image_sec']}s",
            f"{r['video_gen_sec']}s",
            f"{r['total_process_sec']}s",
        )

    tbl.add_section()
    final_dur = concat_res.get("total_duration_sec", 0.0) if concat_res.get("ok") else 0.0
    final_mb = concat_res.get("output_mb", 0.0) if concat_res.get("ok") else 0.0
    tbl.add_row(
        "[bold]VIDEO AKHIR[/bold]",
        f"1080x1920 MP4 ({final_mb} MB)",
        f"[bold green]{final_dur}s[/bold green]",
        "-",
        "-",
        f"[bold yellow]{total_sec}s[/bold yellow]",
    )
    console.print()
    console.print(tbl)


def run_dry_run_check(max_scenes: int, animate_with_wan22: bool) -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    bts_p = load_prompt_template(PROMPT_FILE_BEATS)
    summary = {
        "experiment": "exp05_integrated_farm_story",
        "story_topic": "Cara Bina Kolam Ikan Keli + Baiki Saliran + Sayur + Sangkar Ayam (Flat 2D Edutainment)",
        "scenes_planned": max_scenes,
        "visual_style": "S1_FLAT_2D_REELS (Tanpa LoRA - 272x480 -> 1080x1920 Full HD)",
        "animation_mode": (
            f"Wan 2.2 Micro-Motion ({EXP05_VIDEO_PRESET}, {EXP05_VIDEO_FRAMES} bingkai, {EXP05_VIDEO_STEPS} steps) + Ping-Pong Loop"
            if animate_with_wan22
            else "Fast Ken Burns Zoom Only (Tanpa Wan 2.2)"
        ),
        "voice_and_subtitles": z09_tts_assembler.get_settings_summary(),
        "prompt_files": {
            "system_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_SYSTEM),
            "system_chars": len(sys_p),
            "beats_prompt": str(_MULTIMODAL_DIR / "prompts" / PROMPT_FILE_BEATS),
            "beats_chars": len(bts_p),
        },
        "output_dir": str(OUTPUT_DIR),
    }
    console.print_json(json.dumps(summary, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="EXP05: Video Bercerita Kolam Keli 3-dalam-1 (1-1.5 Minit)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi tanpa menjana video.")
    parser.add_argument(
        "--max-scenes",
        type=int,
        default=8,
        help="Bilangan babak untuk dijalankan (lalai: 8 babak penuh; guna --max-scenes 3 untuk ujian pantas).",
    )
    parser.add_argument(
        "--fast-slide-only",
        action="store_true",
        help="Guna gambar HD + zoom lembut sahaja tanpa Wan 2.2 (siap dalam beberapa minit).",
    )
    args = parser.parse_args()

    animate = not bool(args.fast_slide_only)
    if args.dry_run:
        run_dry_run_check(max_scenes=args.max_scenes, animate_with_wan22=animate)
        return

    ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 05 :: VIDEO BERCERITA KOLAM KELI 3-DALAM-1 (1080x1920 REELS)[/bold white]\n"
            f"[dim]Mula: {ts_start} | Gaya: Flat 2D | Suara: edge-tts BM | Babak: {args.max_scenes}[/dim]",
            border_style="bright_green",
        )
    )

    t0 = time.perf_counter()
    scenes, z01_timing = step1_generate_story_scenes_via_z01(max_scenes=args.max_scenes)
    scene_records, concat_res = run_story_production_pipeline(scenes, animate_with_wan22=animate)
    total_sec = round(time.perf_counter() - t0, 2)
    ts_end = _now_ts()

    render_final_report_table(ts_start, ts_end, total_sec, scene_records, concat_res)

    report_path = OUTPUT_DIR / "exp05_story_report.json"
    report_path.write_text(
        json.dumps(
            {
                "experiment": "exp05_integrated_farm_story",
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "total_elapsed_sec": total_sec,
                "z01_timing": z01_timing,
                "scenes": scene_records,
                "final_video": concat_res,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if concat_res.get("ok"):
        console.print(f"[bold green]✔ VIDEO PENUH SIAP:[/bold green] {concat_res['output_path']}")
    console.print(f"[bold green]✔ Laporan penuh disimpan di:[/bold green] {report_path}")


if __name__ == "__main__":
    main()
