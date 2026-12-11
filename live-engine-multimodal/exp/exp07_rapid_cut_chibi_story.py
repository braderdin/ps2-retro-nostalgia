#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - EKSPERIMEN 07: VIDEO RAPID-CUT 2.5 SAAT + ASS SUBS
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/exp/exp07_rapid_cut_chibi_story.py
# PENAMBAHBAIKAN DARI EXP06:
#   1. Setiap 1 babak (~5s) dipecah kepada 2 visual pantas (~2.5s setiap satu)
#      dengan gerakan kamera aktif (Zoom-In, Zoom-Out, Pan Kiri, Pan Kanan).
#   2. Konsistensi watak dikunci melalui rantaian I2I (Z05) merujuk Shot 1A
#      serta latar belakang halaman kampung berpagar (tiada latar putih kosong).
#   3. Sari kata pop-up 2 patah perkataan (Putih & Kuning bergilir) dalam format
#      ASS natif 1080x1920 yang muncul jelas di bahagian bawah-tengah skrin.
# ==============================================================================

# [PENANDA FUNGSI: EXP07_01_AUTO_VENV_DAN_IMPORT_MODUL]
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
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

from Z01_multimodal_llm_engine import clean_generated_prompt_line, load_prompt_template, z01_llm_engine
from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z08_wan22_video_engine import find_ffmpeg_binary, z08_video_engine
from Z09_tts_subtitle_assembler import z09_tts_assembler

console = Console()

# [PENANDA FUNGSI: EXP07_02_TETAPAN_RAPID_CUT_DAN_KONSISTENSI_I2I]
OUTPUT_DIR: Path = _MULTIMODAL_DIR / "output" / "exp07_rapid_chibi_story"
PROMPT_FILE_SYSTEM: str = "exp07_01_rapid_chibi_system.txt"
PROMPT_FILE_BEATS: str = "exp07_02_rapid_catfish_beats.txt"

EXP07_IMAGE_PRESET: str = "VERTICAL_272_480"
EXP07_I2I_REF_MAX_DIM: int = 480
EXP07_BASE_SEED: int = 20261217

CAMERA_MOTIONS: List[str] = ["zoom_in", "pan_right", "zoom_out", "pan_left"]

FALLBACK_RAPID_SCENES: List[Dict[str, Any]] = [
    {
        "scene_no": 1,
        "title_bm": "Hook Sistem 3 Dalam 1",
        "narration_bm": "Halaman rumah kosong? Jom ubah jadi sistem ternakan ikan keli, sayur, dan ayam!",
        "shot_a_has_character": True,
        "shot_a_prompt": (
            "Clean flat 2D vector chibi cartoon illustration, bold dark outlines, bright cel-shaded colors, "
            "centered vertical framing. A cheerful round-headed Malay boy wearing a white kopiah cap, bright green "
            "long-sleeve shirt, grey shorts, and brown shoes waves happily in a sunny backyard with a wooden fence, "
            "blue sky, and clean brown earth ground, no text."
        ),
        "shot_b_has_character": False,
        "shot_b_prompt": (
            "Clean flat 2D vector chibi cartoon illustration, bold dark outlines, bright cel-shaded colors, "
            "centered vertical framing inside a sunny backyard with wooden fence and blue sky. Three cute connected "
            "2D badges showing a blue catfish pond, fresh green leafy vegetables, and a wooden chicken coop, no text."
        ),
    },
    {
        "scene_no": 2,
        "title_bm": "Bina Kolam Kanvas Biru",
        "narration_bm": "Mula-mula, gali petak kolam rata dan pasang kanvas biru tebal yang kukuh.",
        "shot_a_has_character": True,
        "shot_a_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he happily digs a "
            "neat rectangular pit in the brown backyard soil using a wooden spade, bold dark outlines, no text."
        ),
        "shot_b_has_character": True,
        "shot_b_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he smiles and fits "
            "a thick blue pond liner canvas neatly inside the rectangular pit, bold dark outlines, no text."
        ),
    },
    {
        "scene_no": 3,
        "title_bm": "Pasang Paip Saliran Limpah",
        "narration_bm": "Pasang paip saliran limpah berjaring supaya air hujan keluar selamat dan ikan tidak lemas.",
        "shot_a_has_character": True,
        "shot_a_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he holds a white "
            "PVC overflow pipe fitted with a wire mesh filter screen beside the blue fish pond, no text."
        ),
        "shot_b_has_character": False,
        "shot_b_prompt": (
            "Clean flat 2D vector cutaway diagram cartoon illustration, bold dark outlines, bright cel-shaded colors, "
            "centered vertical framing in a sunny fenced backyard. Front cross-section of the blue canvas pond showing "
            "excess rainwater draining safely out through a meshed white PVC overflow pipe, no text."
        ),
    },
    {
        "scene_no": 4,
        "title_bm": "Isi Air & Lepas Benih Keli",
        "narration_bm": "Selepas air kolam dirawat, lepaskan anak ikan keli yang sihat ke dalam kolam.",
        "shot_a_has_character": True,
        "shot_a_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he fills the blue "
            "canvas pond with sparkling clean water from a green garden hose, bold outlines, no text."
        ),
        "shot_b_has_character": True,
        "shot_b_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he smiles and tilts "
            "a blue pail to release cute round-eyed baby catfish into the clear blue pond, no text."
        ),
    },
    {
        "scene_no": 5,
        "title_bm": "Tanam & Siram Sayur",
        "narration_bm": "Tanam sayur kangkung di tebing kolam dan siram guna air kolam kaya baja.",
        "shot_a_has_character": True,
        "shot_a_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he plants bright "
            "green kangkung seedlings in neat garden beds right beside the blue catfish pond, no text."
        ),
        "shot_b_has_character": True,
        "shot_b_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he uses a green "
            "watering can to sprinkle nutrient-rich pond water over the green kangkung plants, no text."
        ),
    },
    {
        "scene_no": 6,
        "title_bm": "Reban Ayam & Hasil Berganda",
        "narration_bm": "Bina reban ayam di tepi kolam supaya sisa dedak jadi makanan percuma ikan keli!",
        "shot_a_has_character": False,
        "shot_a_prompt": (
            "Clean flat 2D vector cutaway cartoon illustration, bold dark outlines, bright cel-shaded colors, "
            "centered vertical framing in a sunny fenced backyard. Elevated wooden chicken coop with wire floor over "
            "the blue pond edge as cute hens peck feed and crumbs drop down to happy catfish, no text."
        ),
        "shot_b_has_character": True,
        "shot_b_prompt": (
            "Keep the exact same cheerful round-headed Malay boy with white kopiah cap, bright green shirt, and "
            "sunny fenced backyard from the reference image. Centered vertical 2D flat cartoon as he beams proudly "
            "holding a woven basket full of fresh vegetables, eggs, and catfish, no text."
        ),
    },
]


def _now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _build_two_shot_subtitled_clip(
    *,
    shot_a_img: Path,
    shot_b_img: Path,
    mp3_path: Path,
    ass_path: Path,
    output_mp4: Path,
    total_duration_sec: float,
    motion_a: str,
    motion_b: str,
) -> Dict[str, Any]:
    """
    Menggabungkan 2 gambar pantas (Shot A + Shot B, masing-masing ~2.5 saat)
    dengan gerakan kamera berbeza + transisi xfade pantas (0.25s) + sari kata ASS.
    """
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

    dur = max(2.2, float(total_duration_sec))
    xfade_d = 0.25
    dur_a = round((dur + xfade_d) / 2.0, 3)
    dur_b = round((dur + xfade_d) - dur_a, 3)
    offset_b = round(max(0.5, dur_a - xfade_d), 3)

    def _zp(m_key: str, frames: int) -> str:
        mk = (m_key or "zoom_in").strip().lower()
        if mk == "zoom_out":
            return f"zoompan=z='max(1.16-on*0.0025,1.0)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
        if mk == "pan_right":
            return f"zoompan=z='1.14':d={frames}:x='min(on*2.6,iw-iw/zoom)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
        if mk == "pan_left":
            return f"zoompan=z='1.14':d={frames}:x='max((iw-iw/zoom)-on*2.6,0)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
        return f"zoompan=z='min(zoom+0.0025,1.16)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"

    fa = max(24, int(round(dur_a * 24)))
    fb = max(24, int(round(dur_b * 24)))
    ass_esc = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")

    filter_complex = (
        f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,{_zp(motion_a, fa)},setsar=1[va];"
        f"[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,{_zp(motion_b, fb)},setsar=1[vb];"
        f"[va][vb]xfade=transition=smoothleft:duration={xfade_d}:offset={offset_b},"
        f"ass='{ass_esc}',format=yuv420p[vout]"
    )

    cmd = [
        ff_bin,
        "-y",
        "-loop",
        "1",
        "-t",
        f"{dur_a:.3f}",
        "-i",
        str(shot_a_img),
        "-loop",
        "1",
        "-t",
        f"{dur_b:.3f}",
        "-i",
        str(shot_b_img),
        "-i",
        str(mp3_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "2:a",
        "-t",
        f"{dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "20",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        str(output_mp4),
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, check=False)
    if proc.returncode != 0 or not output_mp4.exists():
        return {"ok": False, "stderr_tail": (proc.stderr or "")[-600:]}
    return {
        "ok": True,
        "output_path": str(output_mp4),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }


# [PENANDA FUNGSI: EXP07_03_FASA_1_JANA_6_BABAK_12_SHOT_Z01]
def step1_prepare_rapid_scenes_via_z01(max_scenes: int) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    ts_start = _now_ts()
    console.print(
        Panel(
            f"[bold cyan]FASA 1/3[/bold cyan] :: Menyusun 6 Babak x 2 Visual Pantas ([yellow]Z01 - Qwen3.5-4B[/yellow]) | "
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
        "source": "FALLBACK_6_SCENES_12_SHOTS",
    }

    scenes = [dict(s) for s in FALLBACK_RAPID_SCENES]
    try:
        with console.status("[bold cyan]Memuatkan Z01 ke RAM...[/bold cyan]", spinner="dots"):
            t0 = time.perf_counter()
            z01_llm_engine.ensure_loaded()
            timing["load_sec"] = round(time.perf_counter() - t0, 2)

        with console.status("[bold cyan]Menjana 6 babak (12 visual pantas ~2.5s)...[/bold cyan]", spinner="dots"):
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
                if isinstance(raw_scenes, list) and len(raw_scenes) >= 4:
                    cleaned: List[Dict[str, Any]] = []
                    for idx, item in enumerate(raw_scenes[:6], 1):
                        if not isinstance(item, dict):
                            continue
                        nar = clean_generated_prompt_line(str(item.get("narration_bm") or ""))
                        sa = clean_generated_prompt_line(str(item.get("shot_a_prompt") or ""))
                        sb = clean_generated_prompt_line(str(item.get("shot_b_prompt") or ""))
                        if nar and sa and sb:
                            cleaned.append(
                                {
                                    "scene_no": idx,
                                    "title_bm": str(item.get("title_bm") or f"Babak {idx}").strip(),
                                    "narration_bm": nar,
                                    "shot_a_has_character": bool(item.get("shot_a_has_character", True)),
                                    "shot_a_prompt": sa,
                                    "shot_b_has_character": bool(item.get("shot_b_has_character", True)),
                                    "shot_b_prompt": sb,
                                }
                            )
                    if len(cleaned) >= 4:
                        scenes = cleaned
                        timing["source"] = "Z01_LLM_GENERATED"
            except Exception:
                pass

        chosen = scenes[: max(1, min(len(scenes), int(max_scenes)))]
        console.print(
            f"  [green]✔[/green] [{_now_ts()}] {len(chosen)} babak ({len(chosen) * 2} visual pantas) siap "
            f"([bold]{timing['source']}[/bold]) | Muat: {timing['load_sec']}s | Inferens: {timing['infer_sec']}s"
        )
        return chosen, timing
    finally:
        t_un = time.perf_counter()
        z01_llm_engine.unload()
        gc.collect()
        timing["unload_sec"] = round(time.perf_counter() - t_un, 2)
        timing["timestamp_end"] = _now_ts()
        console.print(f"  [dim]↳ [{timing['timestamp_end']}] Z01 dinyahmuat sepenuhnya ({timing['unload_sec']}s)[/dim]\n")


# [PENANDA FUNGSI: EXP07_04_FASA_2_DAN_3_JANA_2_SHOT_PER_BABAK_DAN_CANTUM]
def run_rapid_cut_pipeline(
    scenes: List[Dict[str, Any]],
    *,
    animate_first_shot_wan22: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    work_dir = OUTPUT_DIR / "shots"
    work_dir.mkdir(parents=True, exist_ok=True)

    console.print(
        Panel(
            f"[bold magenta]FASA 2/3[/bold magenta] :: Penjanaan Rapid-Cut (~2.5s per visual) + Rantaian I2I Watak + "
            f"Sari Kata Pop-up ASS 1080x1920",
            border_style="magenta",
        )
    )

    character_anchor_img: Optional[Path] = None
    scene_records: List[Dict[str, Any]] = []
    ready_clips: List[str] = []

    for sc in scenes:
        s_no = int(sc["scene_no"])
        stem = f"scene_{s_no:02d}"
        ts_s0 = _now_ts()
        t_s0 = time.perf_counter()
        console.print(f"\n[bold yellow]>>> BABAK {s_no:02d}/{len(scenes):02d}: {sc['title_bm']} <<<[/bold yellow]")

        # A. Suara Melayu edge-tts + Sari Kata ASS 1080x1920 Pop-Up 2 Perkataan
        tts_res = z09_tts_assembler.generate_scene_voice_and_srt(
            narration_text=sc["narration_bm"],
            output_dir=work_dir,
            scene_stem=stem,
        )
        dur_sec = float(tts_res["duration_sec"])
        console.print(
            f"  [green]✔[/green] Suara & Sari Kata ASS 1080p siap ({dur_sec}s total -> ~{round(dur_sec / 2.0, 2)}s per shot)"
        )

        # B. Jana Shot A (~2.5s pertama)
        shot_a_path = work_dir / f"{stem}_A_1080p.png"
        if character_anchor_img is None or not sc.get("shot_a_has_character", True):
            res_a = z05_vae_pipeline.generate_text_to_image(
                prompt=sc["shot_a_prompt"],
                output_path=shot_a_path,
                preset=EXP07_IMAGE_PRESET,
                seed=EXP07_BASE_SEED + (s_no * 10) + 1,
                lora_keys=[],
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
        else:
            res_a = z05_vae_pipeline.generate_image_to_image(
                reference_image=character_anchor_img,
                prompt=sc["shot_a_prompt"],
                output_path=shot_a_path,
                preset=EXP07_IMAGE_PRESET,
                seed=EXP07_BASE_SEED + (s_no * 10) + 1,
                lora_keys=["CONSISTENCY"],
                lora_weights={"CONSISTENCY": 0.75},
                include_lora_hints=False,
                i2i_ref_max_dim=EXP07_I2I_REF_MAX_DIM,
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )

        if not res_a.get("ok"):
            console.print(f"  [bold red]✘ GAGAL Shot A Babak {s_no}:[/bold red] {res_a.get('stderr_tail')}")
            break

        if character_anchor_img is None and sc.get("shot_a_has_character", True):
            character_anchor_img = shot_a_path
            console.print(f"  [cyan]★ Watak Utama Chibi dikunci sebagai rujukan I2I:[/cyan] {shot_a_path.name}")

        console.print(
            f"  [green]✔[/green] Shot A ({res_a['mode']}) siap: {shot_a_path.name} ({res_a['elapsed_sec']}s)"
        )

        # C. Jana Shot B (~2.5s kedua)
        shot_b_path = work_dir / f"{stem}_B_1080p.png"
        if character_anchor_img is not None and sc.get("shot_b_has_character", True):
            res_b = z05_vae_pipeline.generate_image_to_image(
                reference_image=character_anchor_img,
                prompt=sc["shot_b_prompt"],
                output_path=shot_b_path,
                preset=EXP07_IMAGE_PRESET,
                seed=EXP07_BASE_SEED + (s_no * 10) + 2,
                lora_keys=["CONSISTENCY"],
                lora_weights={"CONSISTENCY": 0.75},
                include_lora_hints=False,
                i2i_ref_max_dim=EXP07_I2I_REF_MAX_DIM,
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
        else:
            res_b = z05_vae_pipeline.generate_text_to_image(
                prompt=sc["shot_b_prompt"],
                output_path=shot_b_path,
                preset=EXP07_IMAGE_PRESET,
                seed=EXP07_BASE_SEED + (s_no * 10) + 2,
                lora_keys=[],
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )

        if not res_b.get("ok"):
            console.print(f"  [bold red]✘ GAGAL Shot B Babak {s_no}:[/bold red] {res_b.get('stderr_tail')}")
            break
        console.print(
            f"  [green]✔[/green] Shot B ({res_b['mode']}) siap: {shot_b_path.name} ({res_b['elapsed_sec']}s)"
        )

        # D. Opsional: Wan 2.2 5-bingkai pada Shot 1A jika diminta pengguna
        wan_sec = 0.0
        if animate_first_shot_wan22 and s_no == 1:
            wan_mp4 = work_dir / f"{stem}_A_wan5f.mp4"
            with console.status("[bold magenta]Menjana animasi 5-bingkai Wan 2.2 pada Shot 1A...[/bold magenta]", spinner="bouncingBar"):
                w_res = z08_video_engine.generate_micro_motion_slide(
                    init_image=shot_a_path,
                    motion_prompt="Cute 2D flat cartoon animation, the round-headed chibi boy waves his hand happily and smiles in his sunny fenced backyard.",
                    output_mp4_path=wan_mp4,
                    target_duration_sec=dur_sec / 2.0,
                    preset="VID_MICRO_192x336",
                    video_frames=5,
                    steps=6,
                    seed=EXP07_BASE_SEED + 99,
                )
            if w_res.get("ok"):
                wan_sec = float(w_res.get("elapsed_sec") or 0.0)
                console.print(f"  [green]✔[/green] Klip Wan 2.2 5-bingkai siap ({wan_sec}s)")

        # E. Cantum Shot A + Shot B + Transisi xfade + Sari Kata ASS Pop-up 1080x1920
        mot_a = CAMERA_MOTIONS[(s_no * 2) % len(CAMERA_MOTIONS)]
        mot_b = CAMERA_MOTIONS[(s_no * 2 + 1) % len(CAMERA_MOTIONS)]
        scene_mp4 = work_dir / f"{stem}_rapid_subtitled.mp4"
        clip_res = _build_two_shot_subtitled_clip(
            shot_a_img=shot_a_path,
            shot_b_img=shot_b_path,
            mp3_path=Path(tts_res["mp3_path"]),
            ass_path=Path(tts_res["srt_path"]),
            output_mp4=scene_mp4,
            total_duration_sec=dur_sec,
            motion_a=mot_a,
            motion_b=mot_b,
        )
        s_total = round(time.perf_counter() - t_s0, 2)
        ts_s1 = _now_ts()

        if clip_res.get("ok"):
            ready_clips.append(str(scene_mp4))
            console.print(
                f"  [bold green]✔ BABAK {s_no:02d} (2 SHOT PANTAS) SELESAI[/bold green] [{ts_s0} -> {ts_s1}] | "
                f"Durasi: [bold]{dur_sec}s[/bold] | Proses: [bold yellow]{s_total}s[/bold yellow]"
            )
        else:
            console.print(f"  [bold red]✘ GAGAL Cantum Babak {s_no}:[/bold red] {clip_res.get('stderr_tail')}")

        scene_records.append(
            {
                "scene_no": s_no,
                "title_bm": sc["title_bm"],
                "narration_bm": sc["narration_bm"],
                "timestamp_start": ts_s0,
                "timestamp_end": ts_s1,
                "video_duration_sec": dur_sec,
                "shot_a_sec": res_a.get("elapsed_sec", 0.0),
                "shot_b_sec": res_b.get("elapsed_sec", 0.0),
                "wan22_sec": wan_sec,
                "total_process_sec": s_total,
                "final_scene_mp4": str(scene_mp4) if clip_res.get("ok") else None,
            }
        )
        gc.collect()

    console.print(
        Panel(
            f"[bold green]FASA 3/3[/bold green] :: Mencantum {len(ready_clips)} Babak ({len(ready_clips) * 2} Visual Pantas) ke MP4 Akhir",
            border_style="green",
        )
    )
    final_mp4 = OUTPUT_DIR / "exp07_RAPID_CHIBI_2D_KOLAM_KELI_1080x1920.mp4"
    concat_res = z09_tts_assembler.concat_scene_videos(
        scene_mp4_paths=ready_clips,
        final_mp4_path=final_mp4,
    )
    return scene_records, concat_res


# [PENANDA FUNGSI: EXP07_05_LAPORAN_JADUAL_DAN_MAIN_RUNNER]
def render_rapid_report_table(
    ts_start: str,
    ts_end: str,
    total_sec: float,
    scene_records: List[Dict[str, Any]],
    concat_res: Dict[str, Any],
) -> None:
    tbl = Table(
        title=f"LAPORAN VIDEO RAPID-CUT EKSPERIMEN 07 ({ts_start} -> {ts_end})",
        box=box.ROUNDED,
        header_style="bold white on dark_blue",
    )
    tbl.add_column("Babak", style="bold cyan")
    tbl.add_column("Tajuk (2 Visual / Babak)", style="white")
    tbl.add_column("Durasi", justify="right", style="green")
    tbl.add_column("Shot A", justify="right", style="yellow")
    tbl.add_column("Shot B", justify="right", style="yellow")
    tbl.add_column("Jumlah", justify="right", style="bold yellow")

    for r in scene_records:
        tbl.add_row(
            f"Babak {r['scene_no']:02d}",
            r["title_bm"],
            f"{r['video_duration_sec']}s",
            f"{r['shot_a_sec']}s",
            f"{r['shot_b_sec']}s",
            f"{r['total_process_sec']}s",
        )

    tbl.add_section()
    final_dur = concat_res.get("total_duration_sec", 0.0) if concat_res.get("ok") else 0.0
    final_mb = concat_res.get("output_mb", 0.0) if concat_res.get("ok") else 0.0
    tbl.add_row(
        "[bold]VIDEO AKHIR[/bold]",
        f"{len(scene_records) * 2} Tukaran Visual ({final_mb} MB)",
        f"[bold green]{final_dur}s[/bold green]",
        "-",
        "-",
        f"[bold yellow]{total_sec}s[/bold yellow]",
    )
    console.print()
    console.print(tbl)


def run_dry_run_check(max_scenes: int, with_wan22: bool) -> None:
    sys_p = load_prompt_template(PROMPT_FILE_SYSTEM)
    bts_p = load_prompt_template(PROMPT_FILE_BEATS)
    summary = {
        "experiment": "exp07_rapid_cut_chibi_story",
        "improvements": [
            "Setiap babak (~5s) dipecah kepada 2 visual pantas (~2.5s per visual) dengan transisi smoothleft",
            "Konsistensi watak dikunci melalui rantaian I2I (Z05) + latar halaman kampung berpagar",
            "Sari kata pop-up 2 patah perkataan (Putih/Kuning) menggunakan ASS natif PlayResX=1080, PlayResY=1920",
        ],
        "scenes_planned": max_scenes,
        "total_visual_cuts_planned": max_scenes * 2,
        "with_wan22_hero_shot": with_wan22,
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
    parser = argparse.ArgumentParser(description="EXP07: Video Rapid-Cut 2.5s Chibi 2D + Sari Kata ASS 1080x1920")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi tanpa menjana.")
    parser.add_argument(
        "--max-scenes",
        type=int,
        default=6,
        help="Bilangan babak (lalai: 6 babak = 12 visual pantas ~30s; guna --max-scenes 3 untuk ujian pantas 6 visual ~15s).",
    )
    parser.add_argument(
        "--with-wan22",
        action="store_true",
        help="Aktifkan klip animasi 5-bingkai Wan 2.2 pada Shot 1A.",
    )
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run_check(max_scenes=args.max_scenes, with_wan22=bool(args.with_wan22))
        return

    ts_start = _now_ts()
    console.print(
        Panel.fit(
            f"[bold white]EKSPERIMEN 07 :: VIDEO RAPID-CUT 2.5 SAAT + SARI KATA POP-UP ASS 1080p[/bold white]\n"
            f"[dim]Mula: {ts_start} | Babak: {args.max_scenes} ({args.max_scenes * 2} Visual) | Rantaian I2I: Aktif[/dim]",
            border_style="bright_green",
        )
    )

    t0 = time.perf_counter()
    scenes, z01_timing = step1_prepare_rapid_scenes_via_z01(max_scenes=args.max_scenes)
    scene_records, concat_res = run_rapid_cut_pipeline(
        scenes,
        animate_first_shot_wan22=bool(args.with_wan22),
    )
    total_sec = round(time.perf_counter() - t0, 2)
    ts_end = _now_ts()

    render_rapid_report_table(ts_start, ts_end, total_sec, scene_records, concat_res)

    report_path = OUTPUT_DIR / "exp07_rapid_chibi_report.json"
    report_path.write_text(
        json.dumps(
            {
                "experiment": "exp07_rapid_cut_chibi_story",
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
