#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENGINE 3: BATCH BETA, CANTUMAN & TELETHON (Y03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/live/Y03_chibi_image_batch_beta_publish.py
# MODUL : Mengimport Z03..Z07 (Z05_flux_vae_pipeline), FFmpeg (Z08 helper),
#         dan Z10_telethon_media_sender (Penghantar Video MP4 ke Telegram Channel)
# FUNGSI: Menyambung Slide 31..60 merujuk anchor_character.png dari Y02,
#         menggabungkan Batch Alpha + Batch Beta + Audio edge-tts + Sarikata ASS
#         kepada 1 MP4 1080x1920, menghantar ke Telegram via Z10, dan simpan ke .db.
# ==============================================================================

# [PENANDA FUNGSI: Y03_01_AUTO_VENV_DAN_IMPORT_MODUL]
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
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from Z05_flux_vae_pipeline import z05_vae_pipeline
from Z08_wan22_video_engine import find_ffmpeg_binary
from Z10_telethon_media_sender import z10_telethon_sender

# [PENANDA FUNGSI: Y03_02_TETAPAN_LALUAN_DB_TEMP_DAN_OUTPUT]
DATA_DIR: Path = _MULTIMODAL_DIR / "data"
TEMP_DIR: Path = _MULTIMODAL_DIR / "temp"
OUTPUT_VIDEO_DIR: Path = _MULTIMODAL_DIR / "output" / "live_chibi_stories"

Y01_MANIFEST_PRIMARY: Path = TEMP_DIR / "y01_job_manifest.json"
Y01_MANIFEST_BUNDLE: Path = TEMP_DIR / "y01_bundle" / "y01_job_manifest.json"

Y02_MANIFEST_PRIMARY: Path = TEMP_DIR / "y02_batch_alpha_manifest.json"
Y02_MANIFEST_BUNDLE: Path = TEMP_DIR / "y02_alpha_bundle" / "y02_batch_alpha_manifest.json"

BETA_SLIDES_DIR: Path = TEMP_DIR / "y03_beta_slides"
FINAL_RELEASE_JSON: Path = TEMP_DIR / "y03_final_release.json"
DB_PATH: Path = DATA_DIR / "y03_batch_beta.db"

MYT_TZ = timezone(timedelta(hours=8))
Y03_IMAGE_PRESET: str = "VERTICAL_272_480"
Y03_I2I_REF_MAX_DIM: int = 480
Y03_BASE_SEED: int = 20261220


def _now_myt_str() -> str:
    return datetime.now(MYT_TZ).strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: Y03_03_PENGURUS_PANGKALAN_DATA_SQLITE_Y03]
def init_y03_database() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS y03_published_videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE NOT NULL,
                title_bm TEXT NOT NULL,
                slide_start INTEGER NOT NULL,
                slide_end INTEGER NOT NULL,
                beta_slides_rendered INTEGER NOT NULL,
                total_slides_combined INTEGER NOT NULL,
                final_video_path TEXT NOT NULL,
                final_video_mb REAL NOT NULL,
                final_duration_sec REAL NOT NULL,
                tg_sent_ok INTEGER NOT NULL,
                tg_channel_id TEXT NOT NULL,
                tg_message_id TEXT NOT NULL,
                total_elapsed_sec REAL NOT NULL,
                published_at_myt TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS y03_beta_slide_logs (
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


def save_y03_records(pub_row: Dict[str, Any], slide_rows: List[Dict[str, Any]]) -> None:
    init_y03_database()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO y03_published_videos (
                job_id, title_bm, slide_start, slide_end, beta_slides_rendered,
                total_slides_combined, final_video_path, final_video_mb, final_duration_sec,
                tg_sent_ok, tg_channel_id, tg_message_id, total_elapsed_sec, published_at_myt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pub_row["job_id"],
                pub_row["title_bm"],
                int(pub_row["slide_start"]),
                int(pub_row["slide_end"]),
                int(pub_row["beta_slides_rendered"]),
                int(pub_row["total_slides_combined"]),
                pub_row["final_video_path"],
                float(pub_row["final_video_mb"]),
                float(pub_row["final_duration_sec"]),
                1 if pub_row["tg_sent_ok"] else 0,
                str(pub_row["tg_channel_id"]),
                str(pub_row["tg_message_id"]),
                float(pub_row["total_elapsed_sec"]),
                pub_row["published_at_myt"],
            ),
        )
        for sr in slide_rows:
            conn.execute(
                """
                INSERT INTO y03_beta_slide_logs (
                    job_id, slide_no, beat_no, generation_mode, camera_motion,
                    duration_sec, render_sec, output_png, created_at_myt
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pub_row["job_id"],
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


# [PENANDA FUNGSI: Y03_04_PENJANA_KLIP_SLIDE_25D_AUDIO_DAN_SARIKATA_ASS]
def _render_single_slide_motion_mp4(
    *,
    png_path: Path,
    out_mp4: Path,
    duration_sec: float,
    camera_motion: str,
) -> Dict[str, Any]:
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


def _concat_mp4_files(mp4_list: List[Path], out_mp4: Path) -> Dict[str, Any]:
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

    valid = [p.resolve() for p in mp4_list if p.exists()]
    if not valid:
        return {"ok": False, "error": "Tiada fail MP4 sah untuk dicantumkan."}

    list_txt = out_mp4.parent / f".tmp_concat_{out_mp4.stem}.txt"
    list_txt.write_text("\n".join(f"file '{p}'" for p in valid) + "\n", encoding="utf-8")
    try:
        cmd = [
            ff_bin,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_txt),
            "-c",
            "copy",
            str(out_mp4),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, check=False)
        if proc.returncode != 0 or not out_mp4.exists():
            return {"ok": False, "stderr_tail": (proc.stderr or "")[-500:]}
        return {"ok": True, "output_path": str(out_mp4)}
    finally:
        if list_txt.exists():
            try:
                list_txt.unlink()
            except Exception:
                pass


def _parse_ass_time_to_sec(t_str: str) -> float:
    m = re.match(r"(\d+):(\d{2}):(\d{2})\.(\d{2})", t_str.strip())
    if not m:
        return 0.0
    return int(m.group(1)) * 3600.0 + int(m.group(2)) * 60.0 + int(m.group(3)) + int(m.group(4)) / 100.0


def _format_ass_time(sec: float) -> str:
    s = max(0.0, float(sec))
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    secs = int(s % 60)
    centis = int(round((s - int(s)) * 100.0))
    if centis >= 100:
        secs += 1
        centis -= 100
    return f"{hrs}:{mins:02d}:{secs:02d}.{centis:02d}"


def build_merged_audio_and_ass(
    *,
    y01_manifest: Dict[str, Any],
    work_dir: Path,
) -> Tuple[Path, Path, float]:
    """
    Menyatukan kesemua fail .mp3 setiap babak (dipadankan tepat dengan jumlah durasi
    5 slide per babak supaya tiada hanyutan suara) dan menyusun semula cap masa
    kesemua fail sarikata pop-up .ass ke dalam satu garis masa 1080x1920 penuh.
    """
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        raise RuntimeError("Binari ffmpeg tidak ditemui.")

    beats_audio: List[Dict[str, Any]] = y01_manifest["beats_audio"]
    all_slides: List[Dict[str, Any]] = y01_manifest["slides"]

    # Kira tempoh visual sebenar setiap babak berdasarkan 5 slide miliknya
    beat_visual_dur: Dict[int, float] = {}
    for sl in all_slides:
        b_no = int(sl["beat_no"])
        beat_visual_dur[b_no] = round(beat_visual_dur.get(b_no, 0.0) + float(sl["duration_sec"]), 3)

    padded_wavs: List[Path] = []
    merged_dialogues: List[str] = []
    ass_header_block: str = ""
    timeline_offset: float = 0.0

    for bt in beats_audio:
        b_no = int(bt["beat_no"])
        target_dur = beat_visual_dur.get(b_no, float(bt["duration_sec"]))

        mp3_cand_1 = TEMP_DIR / str(bt["mp3_rel_path"])
        mp3_cand_2 = TEMP_DIR / "y01_bundle" / Path(str(bt["mp3_rel_path"])).name
        mp3_src = mp3_cand_1 if mp3_cand_1.exists() else mp3_cand_2
        if not mp3_src.exists():
            raise FileNotFoundError(f"Fail audio babak {b_no} tidak ditemui: {mp3_src}")

        # Selaraskan panjang audio babak supaya tepat sama dengan jumlah durasi 5 slide babak
        aligned_m4a = work_dir / f".aligned_beat_{b_no:02d}.m4a"
        cmd_aud = [
            ff_bin,
            "-y",
            "-i",
            str(mp3_src),
            "-af",
            f"apad=whole_dur={target_dur:.3f}",
            "-t",
            f"{target_dur:.3f}",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(aligned_m4a),
        ]
        p_aud = subprocess.run(cmd_aud, capture_output=True, text=True, timeout=60, check=False)
        if p_aud.returncode != 0 or not aligned_m4a.exists():
            raise RuntimeError(f"Gagal menyelaraskan audio babak {b_no}: {(p_aud.stderr or '')[-400:]}")
        padded_wavs.append(aligned_m4a)

        # Baca & anjakkan masa sarikata .ass babak ini mengikut timeline_offset
        ass_cand_1 = TEMP_DIR / str(bt["ass_rel_path"])
        ass_cand_2 = TEMP_DIR / "y01_bundle" / Path(str(bt["ass_rel_path"])).name
        ass_src = ass_cand_1 if ass_cand_1.exists() else ass_cand_2
        if ass_src.exists():
            raw_ass = ass_src.read_text(encoding="utf-8")
            if not ass_header_block and "[Events]" in raw_ass:
                ass_header_block = raw_ass.split("[Events]")[0] + "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            for line in raw_ass.splitlines():
                if line.startswith("Dialogue:"):
                    parts = line.split(",", 9)
                    if len(parts) == 10:
                        t_start = _parse_ass_time_to_sec(parts[1]) + timeline_offset
                        t_end = _parse_ass_time_to_sec(parts[2]) + timeline_offset
                        parts[1] = _format_ass_time(t_start)
                        parts[2] = _format_ass_time(t_end)
                        merged_dialogues.append(",".join(parts))

        timeline_offset = round(timeline_offset + target_dur, 3)

    if not ass_header_block:
        ass_header_block = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
            "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: PopCaption,DejaVu Sans,68,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
            "-1,0,0,0,100,100,1,0,1,6,2,2,60,60,360,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

    full_ass_path = work_dir / "full_story_pop_captions.ass"
    full_ass_path.write_text(ass_header_block + "\n".join(merged_dialogues) + "\n", encoding="utf-8")

    full_audio_path = work_dir / "full_story_narration.m4a"
    aud_list = work_dir / ".tmp_audio_list.txt"
    aud_list.write_text("\n".join(f"file '{p.resolve()}'" for p in padded_wavs) + "\n", encoding="utf-8")
    try:
        cmd_cat = [
            ff_bin,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(aud_list),
            "-c",
            "copy",
            str(full_audio_path),
        ]
        p_cat = subprocess.run(cmd_cat, capture_output=True, text=True, timeout=120, check=False)
        if p_cat.returncode != 0 or not full_audio_path.exists():
            raise RuntimeError(f"Gagal mencantum audio penuh: {(p_cat.stderr or '')[-400:]}")
    finally:
        if aud_list.exists():
            try:
                aud_list.unlink()
            except Exception:
                pass

    return full_audio_path, full_ass_path, timeline_offset


def mux_final_video_with_audio_and_ass(
    *,
    silent_video_path: Path,
    full_audio_path: Path,
    full_ass_path: Path,
    final_output_mp4: Path,
) -> Dict[str, Any]:
    """Membakar sarikata pop-up .ass (1080x1920) & audio edge-tts ke video penuh."""
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

    final_output_mp4.parent.mkdir(parents=True, exist_ok=True)
    ass_esc = str(full_ass_path.resolve()).replace("\\", "/").replace(":", "\\:")

    cmd = [
        ff_bin,
        "-y",
        "-i",
        str(silent_video_path),
        "-i",
        str(full_audio_path),
        "-vf",
        f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,ass='{ass_esc}',format=yuv420p",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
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
        str(final_output_mp4),
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
    if proc.returncode != 0 or not final_output_mp4.exists():
        return {"ok": False, "stderr_tail": (proc.stderr or "")[-600:]}

    return {
        "ok": True,
        "output_path": str(final_output_mp4),
        "output_mb": round(final_output_mp4.stat().st_size / (1024.0 * 1024.0), 2),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }


# [PENANDA FUNGSI: Y03_05_PEMPROSES_UTAMA_BATCH_BETA_CANTUM_DAN_TELETHON]
def _load_json_from_candidates(paths: Tuple[Path, ...], label: str) -> Dict[str, Any]:
    for p in paths:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Manifes {label} tidak ditemui di mana-mana laluan: {[str(x) for x in paths]}")


def _resolve_alpha_assets(alpha_manifest: Dict[str, Any]) -> Tuple[Path, Path]:
    anchor_cands = [
        TEMP_DIR / str(alpha_manifest.get("anchor_rel_path", "y02_alpha_bundle/anchor_character.png")),
        TEMP_DIR / "y02_alpha_bundle" / "anchor_character.png",
    ]
    vid_cands = [
        TEMP_DIR / str(alpha_manifest.get("batch_video_rel_path", "y02_alpha_bundle/batch_alpha_video.mp4")),
        TEMP_DIR / "y02_alpha_bundle" / "batch_alpha_video.mp4",
    ]
    anchor_p = next((p for p in anchor_cands if p.exists()), anchor_cands[-1])
    vid_p = next((p for p in vid_cands if p.exists()), vid_cands[-1])
    return anchor_p, vid_p


def run_batch_beta_and_publish(
    *,
    max_slides_override: int = 0,
    skip_telegram: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    y01_manifest = _load_json_from_candidates((Y01_MANIFEST_PRIMARY, Y01_MANIFEST_BUNDLE), "Y01")
    alpha_manifest = _load_json_from_candidates((Y02_MANIFEST_PRIMARY, Y02_MANIFEST_BUNDLE), "Y02")

    job_id = str(y01_manifest["job_id"])
    title_bm = str(y01_manifest["title_bm"])
    beta_start, beta_end = y01_manifest["batch_beta_range"]
    all_slides: List[Dict[str, Any]] = y01_manifest["slides"]

    target_slides = [
        s for s in all_slides if int(beta_start) <= int(s["slide_no"]) <= int(beta_end)
    ]
    if max_slides_override > 0:
        target_slides = target_slides[: int(max_slides_override)]

    anchor_path, alpha_video_path = _resolve_alpha_assets(alpha_manifest)
    OUTPUT_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    final_mp4_path = OUTPUT_VIDEO_DIR / f"{job_id}_1080x1920.mp4"

    if dry_run:
        release_info = {
            "ok": True,
            "engine": "Y03_chibi_image_batch_beta_publish",
            "dry_run": True,
            "job_id": job_id,
            "title_bm": title_bm,
            "assigned_range": [int(beta_start), int(beta_end)],
            "slides_to_render": len(target_slides),
            "anchor_image_expected": str(anchor_path),
            "alpha_video_expected": str(alpha_video_path),
            "final_mp4_target": str(final_mp4_path),
            "z10_telegram_summary": z10_telethon_sender.get_settings_summary(),
        }
        FINAL_RELEASE_JSON.write_text(json.dumps(release_info, indent=2, ensure_ascii=False), encoding="utf-8")
        return release_info

    if not alpha_video_path.exists():
        raise FileNotFoundError(f"Video Batch Alpha dari Y02 tidak ditemui: {alpha_video_path}")

    if BETA_SLIDES_DIR.exists():
        shutil.rmtree(BETA_SLIDES_DIR, ignore_errors=True)
    BETA_SLIDES_DIR.mkdir(parents=True, exist_ok=True)

    t_job0 = time.perf_counter()
    slide_logs: List[Dict[str, Any]] = []
    beta_clip_files: List[Path] = []

    for sl in target_slides:
        s_no = int(sl["slide_no"])
        b_no = int(sl["beat_no"])
        dur_sec = float(sl["duration_sec"])
        cam_m = str(sl.get("camera_motion") or "zoom_in")
        has_char = bool(sl.get("has_character", True))
        prompt_txt = str(sl["image_prompt"])

        png_out = BETA_SLIDES_DIR / f"slide_{s_no:03d}.png"
        mp4_out = BETA_SLIDES_DIR / f"slide_{s_no:03d}.mp4"

        use_i2i = bool(has_char and anchor_path.exists())
        if use_i2i:
            img_res = z05_vae_pipeline.generate_image_to_image(
                reference_image=anchor_path,
                prompt=prompt_txt,
                output_path=png_out,
                preset=Y03_IMAGE_PRESET,
                seed=Y03_BASE_SEED + s_no,
                lora_keys=["CONSISTENCY"],
                lora_weights={"CONSISTENCY": 0.75},
                include_lora_hints=False,
                i2i_ref_max_dim=Y03_I2I_REF_MAX_DIM,
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
            actual_mode = "I2I_CHARACTER"
        else:
            img_res = z05_vae_pipeline.generate_text_to_image(
                prompt=prompt_txt,
                output_path=png_out,
                preset=Y03_IMAGE_PRESET,
                seed=Y03_BASE_SEED + s_no,
                lora_keys=[],
                enable_upscale_4x=True,
                upscale_profile="PTH_ANIME_4X",
                final_target_size=(1080, 1920),
            )
            actual_mode = "T2I_DIAGRAM"

        if not img_res.get("ok") or not png_out.exists():
            raise RuntimeError(f"Y03 gagal menjana gambar Slide {s_no:03d}: {json.dumps(img_res, ensure_ascii=False)}")

        clip_res = _render_single_slide_motion_mp4(
            png_path=png_out,
            out_mp4=mp4_out,
            duration_sec=dur_sec,
            camera_motion=cam_m,
        )
        if not clip_res.get("ok"):
            raise RuntimeError(f"Y03 gagal merender klip Slide {s_no:03d}: {clip_res.get('stderr_tail')}")

        beta_clip_files.append(mp4_out)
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
            f"[Y03] Slide {s_no:03d}/{target_slides[-1]['slide_no']:03d} ({actual_mode}) siap | "
            f"Durasi: {dur_sec}s | Lukis: {img_res.get('elapsed_sec')}s",
            flush=True,
        )
        gc.collect()

    # Cantum klip Batch Beta -> gabung dengan Batch Alpha -> tampal audio edge-tts & sarikata ASS
    beta_segment_mp4 = BETA_SLIDES_DIR / "batch_beta_video.mp4"
    cat_beta = _concat_mp4_files(beta_clip_files, beta_segment_mp4)
    if not cat_beta.get("ok"):
        raise RuntimeError(f"Y03 gagal mencantum batch_beta_video.mp4: {cat_beta}")

    full_silent_mp4 = BETA_SLIDES_DIR / "full_silent_60slides.mp4"
    cat_full = _concat_mp4_files([alpha_video_path, beta_segment_mp4], full_silent_mp4)
    if not cat_full.get("ok"):
        raise RuntimeError(f"Y03 gagal menggabungkan Batch Alpha + Batch Beta: {cat_full}")

    full_audio_path, full_ass_path, total_timeline_sec = build_merged_audio_and_ass(
        y01_manifest=y01_manifest,
        work_dir=BETA_SLIDES_DIR,
    )

    mux_res = mux_final_video_with_audio_and_ass(
        silent_video_path=full_silent_mp4,
        full_audio_path=full_audio_path,
        full_ass_path=full_ass_path,
        final_output_mp4=final_mp4_path,
    )
    if not mux_res.get("ok"):
        raise RuntimeError(f"Y03 gagal menghasilkan video akhir bersarikata: {mux_res}")

    total_combined_slides = int(alpha_manifest.get("slides_rendered", 0)) + len(slide_logs)
    total_sec = round(time.perf_counter() - t_job0, 2)

    # Hantar terus ke Telegram Channel menggunakan Z10 (Telethon)
    tg_res: Dict[str, Any] = {"ok": False, "skipped": True}
    if not skip_telegram:
        caption_html = (
            f"🎬 <b>VIDEO CHIBI 2D EDUTAINMENT SIAP (1080x1920)</b>\n\n"
            f"📌 <b>Tajuk:</b> {title_bm}\n"
            f"🆔 <b>Job ID:</b> <code>{job_id}</code>\n"
            f"🖼 <b>Jumlah Slide:</b> {total_combined_slides} keping gambar (T2I + I2I)\n"
            f"⏱ <b>Durasi Video:</b> {round(total_timeline_sec, 1)} saat\n"
            f"📦 <b>Saiz Fail:</b> {mux_res.get('output_mb', 0.0)} MB\n"
            f"⚙️ <b>Enjin:</b> Y01 (LLM/TTS) → Y02 (Alpha) → Y03 (Beta + Z10 Telethon)"
        )
        tg_res = z10_telethon_sender.send_media_file(
            media_path=final_mp4_path,
            caption=caption_html,
            channel_alias="default",
            also_dm_admin=True,
        )

    published_ts = _now_myt_str()
    release_info = {
        "ok": True,
        "engine": "Y03_chibi_image_batch_beta_publish",
        "dry_run": False,
        "job_id": job_id,
        "title_bm": title_bm,
        "slide_start": int(target_slides[0]["slide_no"]),
        "slide_end": int(target_slides[-1]["slide_no"]),
        "beta_slides_rendered": len(slide_logs),
        "total_slides_combined": total_combined_slides,
        "final_video_path": str(final_mp4_path),
        "final_video_mb": mux_res.get("output_mb", 0.0),
        "final_duration_sec": round(total_timeline_sec, 2),
        "telegram_delivery": tg_res,
        "total_elapsed_sec": total_sec,
        "published_at_myt": published_ts,
    }
    FINAL_RELEASE_JSON.write_text(json.dumps(release_info, indent=2, ensure_ascii=False), encoding="utf-8")

    save_y03_records(
        {
            "job_id": job_id,
            "title_bm": title_bm,
            "slide_start": release_info["slide_start"],
            "slide_end": release_info["slide_end"],
            "beta_slides_rendered": release_info["beta_slides_rendered"],
            "total_slides_combined": total_combined_slides,
            "final_video_path": str(final_mp4_path),
            "final_video_mb": release_info["final_video_mb"],
            "final_duration_sec": release_info["final_duration_sec"],
            "tg_sent_ok": bool(tg_res.get("ok")),
            "tg_channel_id": str(tg_res.get("channel_id") or ""),
            "tg_message_id": str(tg_res.get("message_id") or ""),
            "total_elapsed_sec": total_sec,
            "published_at_myt": published_ts,
        },
        slide_logs,
    )
    return release_info


# [PENANDA FUNGSI: Y03_06_CLI_RUNNER_DAN_GITHUB_OUTPUT]
def main() -> None:
    parser = argparse.ArgumentParser(description="Y03: Engine 3 Batch Beta + Cantuman Akhir + Z10 Telethon")
    parser.add_argument("--dry-run", action="store_true", help="Semak konfigurasi Batch Beta & Telethon tanpa render.")
    parser.add_argument(
        "--max-slides",
        type=int,
        default=0,
        help="Hadkan bilangan slide Batch Beta untuk ujian tempatan pantas (0 = semua slide Batch Beta).",
    )
    parser.add_argument("--skip-telegram", action="store_true", help="Jangan hantar ke Telegram selepas siap.")
    args = parser.parse_args()

    init_y03_database()
    res = run_batch_beta_and_publish(
        max_slides_override=args.max_slides,
        skip_telegram=bool(args.skip_telegram),
        dry_run=bool(args.dry_run),
    )

    gh_out = os.getenv("GITHUB_OUTPUT", "").strip()
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f_out:
            f_out.write(f"job_id={res['job_id']}\n")
            f_out.write(f"final_video_path={res.get('final_video_path', '')}\n")

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
