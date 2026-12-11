#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 06: VIDEO HIBRID CHIBI 2D (GAMBAR + 5-BINGKAI)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp06_chibi_2d_hybrid_story.py
# KONSEP: - Gaya kartun 2D rata muka bulat lucu (chibi flat 2D) & keratan rentas
#         - Tukaran visual pantas setiap ~4-5 saat (gabungan Gambar 2.5D + Video 5-Bingkai)
#         - Sari kata pop-up 2 patah perkataan (Putih/Kuning) di zon selamat bawah
# ==============================================================================

# [PENANDA FUNGSI: EXP06_01_AUTO_VENV_DAN_IMPORT_MODUL]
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

# [PENANDA FUNGSI: EXP06_02_TETAPAN_HIBRID_GAMBAR_25D_DAN_VIDEO_5_BINGKAI]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp06_chibi_hybrid_story"
PROMPT_FILE_SYSTEM: str = "exp06_01_chibi_hybrid_system.txt"
PROMPT_FILE_BEATS: str = "exp06_02_chibi_catfish_beats.txt"

EXP06_IMAGE_PRESET: str = "VERTICAL_272_480"
EXP06_VIDEO_PRESET: str = "VID_MICRO_192x336"
EXP06_VIDEO_FRAMES: int = 5   # 5 bingkai sahaja (4k + 1 = 5) untuk kelajuan CPU maksimum
EXP06_VIDEO_STEPS: int = 6
EXP06_BASE_SEED: int = 20261216

FALLBACK_CHIBI_BEATS: List[Dict[str, Any]] = [
    {
        "beat_no": 1,
        "title_bm": "Hook Halaman Kosong",
        "visual_mode": "VIDEO_5F",
        "camera_motion": "zoom_in",
        "narration_bm": "Halaman rumah masih kosong? Jom ubah jadi sistem tiga dalam satu!",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing with open sky at top and clean grass at bottom. A cheerful chibi Malay farmer "
            "with a round face, simple dot eyes, small white kopiah cap, and green shirt waves happily in a sunny "
            "empty backyard, uncluttered background, no text."
        ),
        "motion_prompt": (
            "Cute 2D flat cartoon animation, the round-headed chibi farmer waves his hand happily and blinks while "
            "soft white clouds drift slowly across the bright blue sky."
        ),
    },
    {
        "beat_no": 2,
        "title_bm": "Konsep 3 Dalam 1",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "zoom_out",
        "narration_bm": "Kita gabungkan kolam ikan keli, sayur segar, dan reban ayam kampung.",
        "image_prompt": (
            "Simple cute 2D flat vector infographic cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. Three cute round badges connected by arrows in the center: a blue fish pond "
            "with a round-eyed catfish, fresh green leafy vegetables, and a cozy wooden chicken coop, clean pastel "
            "background, no text."
        ),
        "motion_prompt": "Gentle 2D cartoon animation with subtle floating icons and bright sunlight.",
    },
    {
        "beat_no": 3,
        "title_bm": "Langkah 1: Bina Kolam",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "pan_right",
        "narration_bm": "Mula-mula, gali petak kolam rata dan pasang pelapik kanvas biru tebal.",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. The round-headed chibi farmer in white kopiah and green shirt stands beside "
            "a neat rectangular blue canvas fish pond in the green backyard holding a small spade, clean simple "
            "background, no text."
        ),
        "motion_prompt": "Gentle 2D cartoon animation as the chibi farmer nods beside the blue pond.",
    },
    {
        "beat_no": 4,
        "title_bm": "Langkah 2: Baiki Saliran",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "zoom_in",
        "narration_bm": "Pasang paip saliran limpah berjaring supaya hujan lebat tak melimpah keluar.",
        "image_prompt": (
            "Simple cute 2D flat cutaway diagram cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. Front cross-section view of the blue fish pond showing a white PVC overflow "
            "drainage pipe with a wire mesh filter screen near the top rim draining excess rainwater safely, clean "
            "simple background, no text."
        ),
        "motion_prompt": "Simple 2D cartoon animation showing clear water draining through the PVC overflow pipe.",
    },
    {
        "beat_no": 5,
        "title_bm": "Langkah 3: Isi & Rawat Air",
        "visual_mode": "VIDEO_5F",
        "camera_motion": "zoom_in",
        "narration_bm": "Isi air bersih ke dalam kolam dan peram supaya bebas klorin.",
        "image_prompt": (
            "Simple cute 2D flat cutaway cartoon illustration, bold dark outlines, bright flat colors, centered vertical "
            "framing. Front cross-section of the rectangular blue canvas pond being filled with clear sparkling blue "
            "water from a garden pipe with cute water bubbles, clean backyard background, no text."
        ),
        "motion_prompt": (
            "Cute 2D flat cartoon animation, clear blue water pours from the pipe into the pond creating gentle "
            "ripples and rising water bubbles."
        ),
    },
    {
        "beat_no": 6,
        "title_bm": "Langkah 4: Lepas Benih Keli",
        "visual_mode": "VIDEO_5F",
        "camera_motion": "zoom_out",
        "narration_bm": "Air dah stabil, barulah kita lepaskan anak ikan keli yang sihat.",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. Front cutaway view of the blue pond where the chibi farmer tilts a blue pail "
            "to release cute round-eyed dark catfish swimming happily inside the clear water, clean background, no text."
        ),
        "motion_prompt": (
            "Cute 2D flat cartoon animation, cute round-eyed catfish swim smoothly inside the blue pond water with "
            "gentle tail wiggles and water ripples."
        ),
    },
    {
        "beat_no": 7,
        "title_bm": "Langkah 5: Tanam Sayur Tepi Kolam",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "pan_left",
        "narration_bm": "Di tebing kolam pula, susun batas sayur kangkung dan sawi hijau.",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. The round-headed chibi farmer in white kopiah plants cute bright green kangkung "
            "and sawi seedlings inside neat brown garden beds right beside the blue catfish pond, clean background, no text."
        ),
        "motion_prompt": "Gentle 2D cartoon animation with green leaves swaying slightly beside the pond.",
    },
    {
        "beat_no": 8,
        "title_bm": "Langkah 6: Siram Air Baja Kolam",
        "visual_mode": "VIDEO_5F",
        "camera_motion": "zoom_in",
        "narration_bm": "Siram sayur guna air kolam yang kaya baja semula jadi setiap petang.",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. The cheerful chibi farmer uses a green watering can to sprinkle sparkling water "
            "droplets onto lush green sawi vegetables growing beside the blue fish pond, clean background, no text."
        ),
        "motion_prompt": (
            "Cute 2D flat cartoon animation, sparkling blue water droplets fall from the watering can onto the bright "
            "green vegetable leaves while leaves wiggle gently."
        ),
    },
    {
        "beat_no": 9,
        "title_bm": "Langkah 7: Bina Sangkar Ayam",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "zoom_out",
        "narration_bm": "Seterusnya, bina reban ayam bertiang berantai jaring di atas pinggir kolam.",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. A neat wooden chicken coop with a red roof and wire-mesh floor built on sturdy "
            "stilts overhanging the edge of the blue catfish pond while the chibi farmer smiles beside it, no text."
        ),
        "motion_prompt": "Gentle 2D cartoon animation of the wooden chicken coop above the calm blue pond.",
    },
    {
        "beat_no": 10,
        "title_bm": "Langkah 8: Kitaran Makanan Percuma",
        "visual_mode": "VIDEO_5F",
        "camera_motion": "zoom_in",
        "narration_bm": "Sisa dedak ayam yang jatuh terus jadi makanan percuma untuk ikan keli.",
        "image_prompt": (
            "Simple cute 2D flat cutaway cartoon illustration, bold dark outlines, bright flat colors, centered vertical "
            "framing. Cross-section showing cute round chibi chickens pecking yellow feed inside the wire-floor coop "
            "while tiny food crumbs fall straight into the blue pond below for happy catfish, clean background, no text."
        ),
        "motion_prompt": (
            "Cute 2D flat cartoon animation, cute chibi chickens peck feed in the coop while tiny yellow crumbs fall "
            "down into the pond as catfish swim up."
        ),
    },
    {
        "beat_no": 11,
        "title_bm": "Kitaran Lengkap Tanpa Sisa",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "pan_right",
        "narration_bm": "Ayam kenyang, ikan gemuk, sayur subur—semua saling melengkapi tanpa pembaziran!",
        "image_prompt": (
            "Simple cute 2D flat cutaway diagram cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. Complete side-by-side view of the elevated chicken coop, blue catfish pond "
            "with green overflow pipe, and lush green vegetable bed connected by clean circular arrows, no text."
        ),
        "motion_prompt": "Simple 2D cartoon animation showing the complete backyard farm setup.",
    },
    {
        "beat_no": 12,
        "title_bm": "Tuai Hasil Berganda",
        "visual_mode": "IMAGE_25D",
        "camera_motion": "zoom_in",
        "narration_bm": "Kos dedak jimat, hasil pun berganda. Jom cuba di halaman rumah anda!",
        "image_prompt": (
            "Simple cute round-headed 2D flat chibi vector cartoon illustration, bold dark outlines, bright flat colors, "
            "centered vertical framing. The round-headed chibi farmer in white kopiah and green shirt beams with a big "
            "happy smile holding a basket full of green vegetables, eggs, and catfish in his backyard, no text."
        ),
        "motion_prompt": "Cute 2D flat cartoon animation of the smiling chibi farmer holding his harvest basket.",
    },
]


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: EXP06_03_FASA_1_JANA_12_BEAT_CHIBI_Z01]
def step1_generate_chibi_beats_via_z01(max_beats: int) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    ts_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/3[/bold cyan] :: Menyusun 12 Beat Chibi 2D Hibrid ([yellow]Z01 - Qwen3.5-4B[/yellow]) | "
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
        "source": "FALLBACK_12_BEATS",
    }

    beats = [dict(b) for b in FALLBACK_CHIBI_BEATS]
    try:
        with console.status("[bold cyan]Memuatkan Z01 ke RAM...[/bold cyan]", spinner="dots"):
            t0 = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t0, 2)

        with console.status("[bold cyan]Menjana 12 beat penceritaan Chibi 2D...[/bold cyan]", spinner="dots"):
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
                raw_beats = parsed.get("beats")
                if isinstance(raw_beats, list) and len(raw_beats) >= 8:
                    cleaned_list: List[Dict[str, Any]] = []
                    for idx, item in enumerate(raw_beats[:12], 1):
                        if not isinstance(item, dict):
                            continue
                        nar = clean_generated_prompt_line(str(item.get("narration_bm") or ""))
                        img_p = clean_generated_prompt_line(str(item.get("image_prompt") or ""))
                        mot_p = clean_generated_prompt_line(str(item.get("motion_prompt") or ""))
                        v_mode = str(item.get("visual_mode") or "IMAGE_25D").strip().upper()
                        if v_mode not in ("IMAGE_25D", "VIDEO_5F"):
                            v_mode = "VIDEO_5F" if idx in (1, 5, 6, 8, 10) else "IMAGE_25D"
                        cam_m = str(item.get("camera_motion") or "zoom_in").strip().lower()
                        if nar and img_p:
                            cleaned_list.append(
                                {
                                    "beat_no": idx,
                                    "title_bm": str(item.get("title_bm") or f"Beat {idx}").strip(),
                                    "visual_mode": v_mode,
                                    "camera_motion": cam_m,
                                    "narration_bm": nar,
                                    "image_prompt": img_p,
                                    "motion_prompt": mot_p or img_p,
                                }
                            )
                    if len(cleaned_list) >= 8:
                        beats = cleaned_list
                        timing["source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        chosen = beats[: max(1, min(len(beats), int(max_beats)))]
        console.print(
            f"  [green]✔[/green] [{_now_ts()}] {len(chosen)} beat cerita Chibi 2D siap ([bold]{timing['source']}[/bold]) | "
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


# [PENANDA FUNGSI: EXP06_04_FASA_2_DAN_3_PROSES_HIBRID_GAMBAR_DAN_VIDEO_5F]
def run_hybrid_story_pipeline(
    beats: List[Dict[str, Any]],
    *,
    enable_video_5f: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    beats_dir = OUTPUT_DIR / "beats"
    beats_dir.mkdir(parents=True, exist_ok=True)

    console.print(
        Panel(
            f"[bold magenta]FASA 2/3[/bold magenta] :: Hibrid Gambar 2.5D + Video 5-Bingkai (Pop-up 2 Perkataan) | "
            f"Jumlah Beat: [bold]{len(beats)}[/bold]",
            border_style="magenta",
        )
    )

    beat_records: List[Dict[str, Any]] = []
    ready_mp4s: List[str] = []

    for bt in beats:
        b_no = int(bt["beat_no"])
        stem = f"beat_{b_no:02d}"
        v_mode = str(bt.get("visual_mode") or "IMAGE_25D").upper()
        use_wan = bool(enable_video_5f and v_mode == "VIDEO_5F")
        ts_b_start = _now_ts()
        t_b0 = time.perf_counter()

        console.print(
            f"\n[bold yellow]>>> BEAT {b_no:02d}/{len(beats):02d} [{v_mode}]: {bt['title_bm']} <<<[/bold yellow]"
        )

        # A. Suara Melayu edge-tts + Sari Kata Pop-up 2 Perkataan (.srt)
        tts_res = z09_tts_assembler.generate_scene_voice_and_srt(
            narration_text=bt["narration_bm"],
            output_dir=beats_dir,
            scene_stem=stem,
        )
        dur_sec = float(tts_res["duration_sec"])
        console.print(
            f"  [green]✔[/green] Suara & SRT Pop-up 2-perkataan siap ({dur_sec}s | {tts_res['elapsed_sec']}s proses)"
        )

        # B. Lukisan Chibi Flat 2D (272x480 -> 1080x1920 Full HD, Tanpa LoRA)
        img_path = beats_dir / f"{stem}_chibi_1080p.png"
        img_res = z05_vae_pipeline.generate_text_to_image(
            prompt=bt["image_prompt"],
            output_path=img_path,
            preset=EXP06_IMAGE_PRESET,
            seed=EXP06_BASE_SEED + b_no,
            lora_keys=[],
            enable_upscale_4x=True,
            upscale_profile="PTH_ANIME_4X",
            final_target_size=(1080, 1920),
        )
        if not img_res.get("ok"):
            console.print(f"  [bold red]✘ GAGAL Lukisan Beat {b_no}:[/bold red] {img_res.get('stderr_tail')}")
            break
        console.print(
            f"  [green]✔[/green] Gambar Chibi 2D HD siap ({img_res['output_mb']} MB | {img_res['elapsed_sec']}s)"
        )

        # C. Video 5-Bingkai Wan 2.2 (untuk beat VIDEO_5F) atau Motion 2.5D (untuk beat IMAGE_25D)
        visual_source: Path = img_path
        vid_elapsed = 0.0
        actual_mode = "IMAGE_25D"

        if use_wan:
            raw_loop_mp4 = beats_dir / f"{stem}_5f_loop.mp4"
            with console.status(
                f"[bold magenta]Menjana Video 5-Bingkai ({EXP06_VIDEO_PRESET}, 6 steps)...[/bold magenta]",
                spinner="bouncingBar",
            ):
                vid_res = z08_video_engine.generate_micro_motion_slide(
                    init_image=img_path,
                    motion_prompt=bt["motion_prompt"],
                    output_mp4_path=raw_loop_mp4,
                    target_duration_sec=dur_sec,
                    preset=EXP06_VIDEO_PRESET,
                    video_frames=EXP06_VIDEO_FRAMES,
                    steps=EXP06_VIDEO_STEPS,
                    seed=EXP06_BASE_SEED + 200 + b_no,
                )
            if vid_res.get("ok"):
                visual_source = raw_loop_mp4
                vid_elapsed = float(vid_res.get("elapsed_sec") or 0.0)
                actual_mode = "VIDEO_5F"
                console.print(f"  [green]✔[/green] Klip Video 5-Bingkai siap ({vid_elapsed}s)")
            else:
                console.print(f"  [yellow]⚠ Wan 2.2 gagal pada Beat {b_no}, jatuh balik ke IMAGE_25D.[/yellow]")

        final_beat_mp4 = beats_dir / f"{stem}_subtitled.mp4"
        sub_res = z09_tts_assembler.render_subtitled_scene_mp4(
            visual_source_path=visual_source,
            mp3_path=tts_res["mp3_path"],
            srt_path=tts_res["srt_path"],
            output_mp4_path=final_beat_mp4,
            duration_sec=dur_sec,
            motion_style=str(bt.get("camera_motion") or "zoom_in"),
        )
        b_total = round(time.perf_counter() - t_b0, 2)
        ts_b_end = _now_ts()

        if sub_res.get("ok"):
            ready_mp4s.append(str(final_beat_mp4))
            console.print(
                f"  [bold green]✔ BEAT {b_no:02d} ({actual_mode}) SELESAI[/bold green] "
                f"[{ts_b_start} -> {ts_b_end}] | Durasi: [bold]{dur_sec}s[/bold] | Proses: [bold yellow]{b_total}s[/bold yellow]"
            )
        else:
            console.print(f"  [bold red]✘ GAGAL Cantum Beat {b_no}:[/bold red] {sub_res.get('stderr_tail')}")

        beat_records.append(
            {
                "beat_no": b_no,
                "title_bm": bt["title_bm"],
                "actual_mode": actual_mode,
                "narration_bm": bt["narration_bm"],
                "timestamp_start": ts_b_start,
                "timestamp_end": ts_b_end,
                "video_duration_sec": dur_sec,
                "image_sec": img_res.get("elapsed_sec", 0.0),
                "video_5f_sec": vid_elapsed,
                "total_process_sec": b_total,
                "final_beat_mp4": str(final_beat_mp4) if sub_res.get("ok") else None,
            }
        )
        gc.collect()

    console.print(
        Panel(
            f"[bold green]FASA 3/3[/bold green] :: Mencantum {len(ready_mp4s)} Beat ke Video Akhir 1080x1920 MP4",
            border_style="green",
        )
    )
    final_video_path = OUTPUT_DIR / "exp06_CHIBI_2D_HIBRID_KOLAM_KELI_1080x1920.mp4"
    concat_res = z09_tts_assembler.concat_scene_videos(
        scene_mp4_paths=ready_mp4s,
        final_mp4_path=final_video_path,
    )
    return beat_records, concat_res


# [PENANDA FUNGSI: EXP06_05_LAPORAN_JADUAL_DAN_MAIN_RUNNER]
def render_hybrid_report_table(
    ts_start: str,
    ts_end: str,
    total_sec: float,
    beat_records: List[Dict[str, Any]],
    concat_res: Dict[str, Any],
) -> None:
    tbl = Table(
        title=f"LAPORAN VIDEO HIBRID CHIBI 2D EKSPERIMEN 06 ({ts_start} -> {ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Beat", style="bold cyan")
    tbl.add_column("Mod", style="bold magenta")
    tbl.add_column("Tajuk", style="white")
    tbl.add_column("Durasi", justify="right", style="green")
    tbl.add_column("Lukis", justify="right", style="yellow")
    tbl.add_column("Video 5F", justify="right", style="magenta")
    tbl.add_column("Jumlah", justify="right", style="bold yellow")

    for r in beat_records:
        tbl.add_row(
            f"Beat {r['beat_no']:02d}",
            r["actual_mode"],
            r["title_bm"],
            f"{r['video_duration_sec']}s",
            f"{r['image_sec']}s",
            f"{r['video_5f_sec']}s" if r["video_5f_sec"] > 0 else "-",
            f"{r['total_process_sec']}s",
        )

    tbl.add_section()
    final_dur = concat_res.get("total_duration_sec", 0.0) if concat_res.get("ok") else 0.0
    final_mb = concat_res.get("output_mb", 0.0) if concat_res.get("ok") else 0.0
    tbl.add_row(
        "[bold]VIDEO AKHIR[/bold]",
        "HIBRID",
        f"1080x1920 MP4 ({final_mb} MB)",
        f"[bold green]{final_dur}s[/bold green]",
        "-",
        "-",
        f"[bold yellow]{total_sec}s[/bold yellow]",
    )
    console.print()
    console.print(tbl)


def run_dry_run_check(max_beats: int, enable_video_5f: bool) -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    bts_p = load_prompt_template(PROMPT_FILE_BEATS)
    summary = {
        "experiment": "exp06_chibi_2d_hybrid_story",
        "style": "Chibi Flat 2D Muka Bulat Lucu + Rajah Keratan Rentas (272x480 -> 1080x1920)",
        "hybrid_mix": {
            "total_beats_planned": max_beats,
            "video_5f_enabled": enable_video_5f,
            "video_preset": EXP06_VIDEO_PRESET,
            "video_frames": EXP06_VIDEO_FRAMES,
            "video_steps": EXP06_VIDEO_STEPS,
            "subtitle_style": "Pop-up 2 patah perkataan (Putih/Kuning) zon selamat bawah",
        },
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
    parser = argparse.ArgumentParser(description="EXP06: Video Hibrid Chibi 2D (Gambar 2.5D + Video 5-Bingkai)")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi tanpa menjana.")
    parser.add_argument(
        "--max-beats",
        type=int,
        default=12,
        help="Bilangan beat untuk dijana (lalai: 12 beat penuh ~60s; guna --max-beats 4 untuk ujian pantas ~20s).",
    )
    parser.add_argument(
        "--image-25d-only",
        action="store_true",
        help="Jana semua beat sebagai Gambar 2.5D sahaja tanpa Wan 2.2.",
    )
    args = parser.parse_args()

    use_5f = not bool(args.image_25d_only)
    if args.dry_run:
        run_dry_run_check(max_beats=args.max_beats, enable_video_5f=use_5f)
        return

    ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 06 :: VIDEO HIBRID CHIBI 2D (GAMBAR 2.5D + VIDEO 5-BINGKAI)[/bold white]\n"
            f"[dim]Mula: {ts_start} | Beat: {args.max_beats} | Video 5F: {use_5f} | Sari Kata: Pop-up 2 Perkataan[/dim]",
            border_style="bright_green",
        )
    )

    t0 = time.perf_counter()
    beats, z01_timing = step1_generate_chibi_beats_via_z01(max_beats=args.max_beats)
    beat_records, concat_res = run_hybrid_story_pipeline(beats, enable_video_5f=use_5f)
    total_sec = round(time.perf_counter() - t0, 2)
    ts_end = _now_ts()

    render_hybrid_report_table(ts_start, ts_end, total_sec, beat_records, concat_res)

    report_path = OUTPUT_DIR / "exp06_chibi_hybrid_report.json"
    report_path.write_text(
        json.dumps(
            {
                "experiment": "exp06_chibi_2d_hybrid_story",
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "total_elapsed_sec": total_sec,
                "z01_timing": z01_timing,
                "beats": beat_records,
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
