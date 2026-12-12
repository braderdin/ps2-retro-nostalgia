#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENGINE 2: PENJANA IMEJ BATCH ALPHA (Y02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/live/Y02_chibi_image_batch_alpha.py
# MODUL : Mengimport Z03..Z07 (Z05_flux_vae_pipeline: FLUX.2-klein-4B T2I/I2I +
#         LoRA Konsistensi + Upscale 4x RealESRGAN) & FFmpeg (Z08 helper)
# FUNGSI: Memproses separuh pertama slide (Slide 01..30), mengunci Slide 01
#         sebagai anchor_character.png, membina batch_alpha_video.mp4, dan
#         merekodkan status ke data/y02_batch_alpha.db.
# ==============================================================================

# [PENANDA FUNGSI: Y02_01_AUTO_VENV_DAN_IMPORT_MODUL]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_LIVE_DIR = _THIS_FILE.parent
_MULTIMODAL_DIR = _LIVE_DIR.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

import argparse
from datetime import datetime, timedelta, timezone
import gc
import json
import shutil
import sqlite3
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z08_wan22_video_engine import find_ffmpeg_binary

# [PENANDA FUNGSI: Y02_02_TETAPAN_LALUAN_DB_TEMP_DAN_PRESET_IMEJ]
DATA_DIR: Path = _MULTIMODAL_DIR / "data"
TEMP_DIR: Path = _MULTIMODAL_DIR / "temp"
Y01_MANIFEST_PRIMARY: Path = TEMP_DIR / "y01_job_manifest.json"
Y01_MANIFEST_BUNDLE: Path = TEMP_DIR / "y01_bundle" / "y01_job_manifest.json"

ALPHA_BUNDLE_DIR: Path = TEMP_DIR / "y02_alpha_bundle"
ALPHA_SLIDES_DIR: Path = TEMP_DIR / "y02_alpha_slides"
ALPHA_MANIFEST_PATH: Path = TEMP_DIR / "y02_batch_alpha_manifest.json"
DB_PATH: Path = DATA_DIR / "y02_batch_alpha.db"

MYT_TZ = timezone(timedelta(hours=8))
Y02_IMAGE_PRESET: str = "VERTICAL_272_480"
Y02_I2I_REF_MAX_DIM: int = 480
Y02_BASE_SEED: int = 20261220


def _now_myt_str() -> str:
    return datetime.now(MYT_TZ).strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: Y02_03_PENGURUS_PANGKALAN_DATA_SQLITE_Y02]
def init_y02_database() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS y02_alpha_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE NOT NULL,
                title_bm TEXT NOT NULL,
                slide_start INTEGER NOT NULL,
                slide_end INTEGER NOT NULL,
                slides_rendered INTEGER NOT NULL,
                anchor_image_path TEXT NOT NULL,
                batch_video_path TEXT NOT NULL,
                total_elapsed_sec REAL NOT NULL,
                status TEXT NOT NULL,
                completed_at_myt TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS y02_alpha_slide_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                slide_no INTEGER NOT NULL,
                beat_no INTEGER NOT NULL,
                generation_mode TEXT NOT NULL,
                camera_motion TEXT NOT NULL,
                duration_sec REAL NOT NULL,
                render_sec REAL NOT NULL,
                output_png TEXT NOT NULL,
                created_at_myt TEXT NOT NULL
            )
            """
        )
        conn.commit()


def save_y02_records(job_row: Dict[str, Any], slide_rows: List[Dict[str, Any]]) -> None:
    init_y02_database()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO y02_alpha_jobs (
                job_id, title_bm, slide_start, slide_end, slides_rendered,
                anchor_image_path, batch_video_path, total_elapsed_sec, status, completed_at_myt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_row["job_id"],
                job_row["title_bm"],
                int(job_row["slide_start"]),
                int(job_row["slide_end"]),
                int(job_row["slides_rendered"]),
                job_row["anchor_image_path"],
                job_row["batch_video_path"],
                float(job_row["total_elapsed_sec"]),
                job_row["status"],
                job_row["completed_at_myt"],
            ),
        )
        for sr in slide_rows:
            conn.execute(
                """
                INSERT INTO y02_alpha_slide_logs (
                    job_id, slide_no, beat_no, generation_mode, camera_motion,
                    duration_sec, render_sec, output_png, created_at_myt
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_row["job_id"],
                    int(sr["slide_no"]),
                    int(sr["beat_no"]),
                    sr["generation_mode"],
                    sr["camera_motion"],
                    float(sr["duration_sec"]),
                    float(sr["render_sec"]),
                    sr["output_png"],
                    sr["created_at_myt"],
                ),
            )
        conn.commit()


# [PENANDA FUNGSI: Y02_04_PENJANA_KLIP_SLIDE_25D_DAN_PENCANTUM_SEGMEN]
def render_single_slide_motion_mp4(
    *,
    png_path: Path,
    out_mp4: Path,
    duration_sec: float,
    camera_motion: str,
) -> Dict[str, Any]:
    """Menukar 1 gambar HD (1080x1920) kepada klip video pantas (~1.0s) dengan gerakan kamera."""
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

    dur = max(0.5, float(duration_sec))
    frames = max(12, int(round(dur * 24)))
    mk = (camera_motion or "zoom_in").strip().lower()

    if mk == "zoom_out":
        zp = f"zoompan=z='max(1.14-on*0.0045,1.0)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
    elif mk == "pan_right":
        zp = f"zoompan=z='1.12':d={frames}:x='min(on*3.5,iw-iw/zoom)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
    elif mk == "pan_left":
        zp = f"zoompan=z='1.12':d={frames}:x='max((iw-iw/zoom)-on*3.5,0)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
    else:
        zp = f"zoompan=z='min(zoom+0.0045,1.14)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"

    vf = f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,{zp},format=yuv420p"
    cmd = [
        ff_bin,
        "-y",
        "-loop",
        "1",
        "-i",
        str(png_path),
        "-vf",
        vf,
        "-t",
        f"{dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "20",
        "-an",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if proc.returncode != 0 or not out_mp4.exists():
        return {"ok": False, "stderr_tail": (proc.stderr or "")[-500:]}
    return {"ok": True, "output_path": str(out_mp4)}


def concat_silent_clips(clip_paths: List[Path], final_segment_mp4: Path) -> Dict[str, Any]:
    """Mencantum semua klip slide Batch Alpha menjadi satu segmen video MP4."""
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

    valid = [p.resolve() for p in clip_paths if p.exists()]
    if not valid:
        return {"ok": False, "error": "Tiada klip sah untuk dicantumkan."}

    list_file = final_segment_mp4.parent / ".tmp_alpha_concat.txt"
    list_file.write_text("\n".join(f"file '{p}'" for p in valid) + "\n", encoding="utf-8")
    try:
        cmd = [
            ff_bin,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            str(final_segment_mp4),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        if proc.returncode != 0 or not final_segment_mp4.exists():
            return {"ok": False, "stderr_tail": (proc.stderr or "")[-500:]}
        return {
            "ok": True,
            "output_path": str(final_segment_mp4),
            "output_mb": round(final_segment_mp4.stat().st_size / (1024.0 * 1024.0), 2),
        }
    finally:
        if list_file.exists():
            try:
                list_file.unlink()
            except Exception:
                pass


# [PENANDA FUNGSI: Y02_05_PEMPROSES_UTAMA_BATCH_ALPHA_Z03_Z07]
def load_y01_manifest() -> Dict[str, Any]:
    for cand in (Y01_MANIFEST_PRIMARY, Y01_MANIFEST_BUNDLE):
        if cand.exists():
            return json.loads(cand.read_text(encoding="utf-8"))
    raise FileNotFoundError(
        f"Manifes Y01 tidak ditemui di {Y01_MANIFEST_PRIMARY} atau {Y01_MANIFEST_BUNDLE}. Jalankan Y01 dahulu."
    )


def run_batch_alpha(
    *,
    max_slides_override: int = 0,
    dry_run: bool = False,
) -> Dict[str, Any]:
    manifest = load_y01_manifest()
    job_id = str(manifest["job_id"])
    title_bm = str(manifest["title_bm"])
    alpha_start, alpha_end = manifest["batch_alpha_range"]
    all_slides: List[Dict[str, Any]] = manifest["slides"]

    target_slides = [
        s for s in all_slides if int(alpha_start) <= int(s["slide_no"]) <= int(alpha_end)
    ]
    if max_slides_override > 0:
        target_slides = target_slides[: int(max_slides_override)]

    ALPHA_BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
    if ALPHA_SLIDES_DIR.exists():
        shutil.rmtree(ALPHA_SLIDES_DIR, ignore_errors=True)
    ALPHA_SLIDES_DIR.mkdir(parents=True, exist_ok=True)

    anchor_path = ALPHA_BUNDLE_DIR / "anchor_character.png"
    batch_video_path = ALPHA_BUNDLE_DIR / "batch_alpha_video.mp4"

    if dry_run:
        alpha_manifest = {
            "ok": True,
            "engine": "Y02_chibi_image_batch_alpha",
            "dry_run": True,
            "job_id": job_id,
            "title_bm": title_bm,
            "assigned_range": [int(alpha_start), int(alpha_end)],
            "slides_to_render": len(target_slides),
            "first_slide_mode": target_slides[0]["generation_mode"] if target_slides else "NONE",
            "anchor_target_path": str(anchor_path),
            "batch_video_target_path": str(batch_video_path),
            "z05_pipeline_summary": z05_vae_pipeline.get_settings_summary(),
        }
        ALPHA_MANIFEST_PATH.write_text(json.dumps(alpha_manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        return alpha_manifest

    t_job0 = time.perf_counter()
    slide_logs: List[Dict[str, Any]] = []
    clip_files: List[Path] = []

    for sl in target_slides:
        s_no = int(sl["slide_no"])
        b_no = int(sl["beat_no"])
        dur_sec = float(sl["duration_sec"])
        cam_m = str(sl.get("camera_motion") or "zoom_in")
        has_char = bool(sl.get("has_character", True))
        prompt_txt = str(sl["image_prompt"])

        png_out = ALPHA_SLIDES_DIR / f"slide_{s_no:03d}.png"
        mp4_out = ALPHA_SLIDES_DIR / f"slide_{s_no:03d}.mp4"

        use_i2i = bool(s_no > 1 and has_char and anchor_path.exists())
        if use_i2i:
            img_res = z05_vae_pipeline.generate_image_to_image(
                reference_image=anchor_path,
                prompt=prompt_txt,
                output_path=png_out,
                preset=Y02_IMAGE_PRESET,
                seed=Y02_BASE_SEED + s_no,
                lora_keys=["CONSISTENCY"],
                lora_weights={"CONSISTENCY": 0.75},
                include_lora_hints=False,
                i2i_ref_max_dim=Y02_I2I_REF_MAX_DIM,
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
            actual_mode = "I2I_CHARACTER"
        else:
            img_res = z05_vae_pipeline.generate_text_to_image(
                prompt=prompt_txt,
                output_path=png_out,
                preset=Y02_IMAGE_PRESET,
                seed=Y02_BASE_SEED + s_no,
                lora_keys=[],
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
            actual_mode = "T2I_ANCHOR" if s_no == 1 else "T2I_DIAGRAM"

        if not img_res.get("ok") or not png_out.exists():
            raise RuntimeError(f"Y02 gagal menjana gambar Slide {s_no:03d}: {json.dumps(img_res, ensure_ascii=False)}")

        # Kunci Slide 01 sebagai gambar rujukan watak utama untuk Y02 & Y03
        if s_no == 1:
            shutil.copy2(png_out, anchor_path)

        clip_res = render_single_slide_motion_mp4(
            png_path=png_out,
            out_mp4=mp4_out,
            duration_sec=dur_sec,
            camera_motion=cam_m,
        )
        if not clip_res.get("ok"):
            raise RuntimeError(f"Y02 gagal merender klip Slide {s_no:03d}: {clip_res.get('stderr_tail')}")

        clip_files.append(mp4_out)
        slide_logs.append(
            {
                "slide_no": s_no,
                "beat_no": b_no,
                "generation_mode": actual_mode,
                "camera_motion": cam_m,
                "duration_sec": dur_sec,
                "render_sec": float(img_res.get("elapsed_sec", 0.0)),
                "output_png": str(png_out),
                "created_at_myt": _now_myt_str(),
            }
        )
        print(
            f"[Y02] Slide {s_no:03d}/{target_slides[-1]['slide_no']:03d} ({actual_mode}) siap | "
            f"Durasi: {dur_sec}s | Lukis: {img_res.get('elapsed_sec')}s",
            flush=True,
        )
        gc.collect()

    concat_res = concat_silent_clips(clip_files, batch_video_path)
    if not concat_res.get("ok"):
        raise RuntimeError(f"Y02 gagal mencantum batch_alpha_video.mp4: {concat_res}")

    total_sec = round(time.perf_counter() - t_job0, 2)
    completed_ts = _now_myt_str()

    alpha_manifest = {
        "ok": True,
        "engine": "Y02_chibi_image_batch_alpha",
        "dry_run": False,
        "job_id": job_id,
        "title_bm": title_bm,
        "slide_start": int(target_slides[0]["slide_no"]),
        "slide_end": int(target_slides[-1]["slide_no"]),
        "slides_rendered": len(slide_logs),
        "anchor_rel_path": "y02_alpha_bundle/anchor_character.png",
        "batch_video_rel_path": "y02_alpha_bundle/batch_alpha_video.mp4",
        "batch_video_mb": concat_res.get("output_mb", 0.0),
        "total_elapsed_sec": total_sec,
        "completed_at_myt": completed_ts,
        "slides": slide_logs,
    }
    ALPHA_MANIFEST_PATH.write_text(json.dumps(alpha_manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    shutil.copy2(ALPHA_MANIFEST_PATH, ALPHA_BUNDLE_DIR / "y02_batch_alpha_manifest.json")

    save_y02_records(
        {
            "job_id": job_id,
            "title_bm": title_bm,
            "slide_start": alpha_manifest["slide_start"],
            "slide_end": alpha_manifest["slide_end"],
            "slides_rendered": alpha_manifest["slides_rendered"],
            "anchor_image_path": str(anchor_path),
            "batch_video_path": str(batch_video_path),
            "total_elapsed_sec": total_sec,
            "status": "READY",
            "completed_at_myt": completed_ts,
        },
        slide_logs,
    )
    return alpha_manifest


# [PENANDA FUNGSI: Y02_06_CLI_RUNNER_DAN_GITHUB_OUTPUT]
def main() -> None:
    parser = argparse.ArgumentParser(description="Y02: Engine 2 Penjana Imej Batch Alpha (Slide 01..30)")
    parser.add_argument("--dry-run", action="store_true", help="Semak pelan Batch Alpha tanpa menjana gambar.")
    parser.add_argument(
        "--max-slides",
        type=int,
        default=0,
        help="Hadkan bilangan slide untuk ujian tempatan pantas (0 = semua slide Batch Alpha).",
    )
    args = parser.parse_args()

    init_y02_database()
    res = run_batch_alpha(max_slides_override=args.max_slides, dry_run=bool(args.dry_run))

    gh_out = os.getenv("GITHUB_OUTPUT", "").strip()
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f_out:
            f_out.write(f"job_id={res['job_id']}\n")
            f_out.write(f"slides_rendered={res.get('slides_rendered', res.get('slides_to_render', 0))}\n")

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
