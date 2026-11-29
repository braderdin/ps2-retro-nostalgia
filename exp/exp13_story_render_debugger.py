#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - DIAGNOSTIK & PENYAHPEPIJAT STORY X20 (EXP13)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp13_story_render_debugger.py
#
# FUNGSI DIAGNOSTIK:
# 1. Mengaudit ketersediaan binari FFmpeg sistem (`shutil.which("ffmpeg")`)
#    berbanding binari FFmpeg terbina dalam Python (`imageio_ffmpeg.get_ffmpeg_exe()`).
# 2. Menginspeksi kontrak pulangan sebenar modul `X15_reels_audio_beat_engine`
#    (`audio_clip` & struktur kunci `music_info`) bagi mengenal pasti punca
#    ralat `MoviePy` (`NoneType has no attribute stdout`) dan kunci laluan fail audio.
# 3. Mengaudit fail `live-engine-01/X20_fb_retro_story_poster.py` dan fail workflow
#    `.github/workflows/X20_fb_retro_story_poster.yml` berbanding `X17`.
# 4. Menjalankan ujian simulasi penuh penjana kad visual 1080x1920 (Foto Unsplash +
#    Teks Bertindih & Grafik Minimalis) serta mencantum video MP4 15s bermuzik
#    menggunakan binari `imageio_ffmpeg` (simulasi persekitaran GitHub Actions).
# ==============================================================================

import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_DIR = PROJECT_ROOT / "live-engine-01"
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
TEMP_DIR = PROJECT_ROOT / "temp"
DEBUG_WORK_DIR = TEMP_DIR / "exp13_story_debug"
DEBUG_REPORT_JSON = TEMP_DIR / "exp13_story_debug_report.json"

for p in [CURRENT_DIR, ENGINE_DIR, PROJECT_ROOT]:
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))


def resolve_all_ffmpeg_binaries() -> Dict[str, Any]:
    """Menyemak semua sumber binari FFmpeg dalam persekitaran tempatan & pakej Python."""
    sys_ffmpeg = shutil.which("ffmpeg")
    sys_ffprobe = shutil.which("ffprobe")

    imageio_ffmpeg_exe: Optional[str] = None
    imageio_err: str = ""
    try:
        iio_mod: Any = importlib.import_module("imageio_ffmpeg")
        exe_candidate = str(iio_mod.get_ffmpeg_exe()).strip()
        if exe_candidate and Path(exe_candidate).exists():
            imageio_ffmpeg_exe = exe_candidate
    except Exception as exc:
        imageio_err = str(exc)

    effective_exe = imageio_ffmpeg_exe or sys_ffmpeg
    return {
        "system_ffmpeg_in_path": sys_ffmpeg,
        "system_ffprobe_in_path": sys_ffprobe,
        "imageio_ffmpeg_exe": imageio_ffmpeg_exe,
        "imageio_error": imageio_err,
        "recommended_ffmpeg_exe": effective_exe,
        "github_actions_safe": bool(imageio_ffmpeg_exe),
    }


def audit_x15_audio_contract() -> Tuple[Dict[str, Any], Optional[Any], Dict[str, Any]]:
    """Menguji X15_reels_audio_beat_engine dan memeriksa struktur sebenar `music_info` & `audio_clip`."""
    x15: Any = importlib.import_module("X15_reels_audio_beat_engine")
    t0 = time.time()
    audio_clip, music_info = x15.prepare_reels_music_track(target_duration_sec=15)
    elapsed = round(time.time() - t0, 2)

    clip_type = type(audio_clip).__name__ if audio_clip is not None else "None"
    clip_dur = getattr(audio_clip, "duration", None) if audio_clip is not None else None
    reader_obj = getattr(audio_clip, "reader", None) if audio_clip is not None else None
    reader_proc = getattr(reader_obj, "proc", "NO_READER") if reader_obj is not None else "NO_READER"

    # Cari laluan fail audio sebenar daripada kunci music_info atau folder assets/music
    info_dict: Dict[str, Any] = dict(music_info or {})
    detected_path = ""
    matched_key = ""
    for k in ("filepath", "file_path", "path", "audio_path", "full_path", "track_path"):
        val = str(info_dict.get(k) or "").strip()
        if val and Path(val).exists():
            detected_path = val
            matched_key = k
            break

    if not detected_path:
        fname = str(info_dict.get("filename") or "").strip()
        cand = PROJECT_ROOT / "assets" / "music" / fname
        if fname and cand.exists():
            detected_path = str(cand)
            matched_key = "assets/music/<filename>"

    diag = {
        "x15_elapsed_sec": elapsed,
        "audio_clip_type": clip_type,
        "audio_clip_duration": clip_dur,
        "audio_reader_proc_state": str(reader_proc),
        "moviepy_pipe_bug_explanation": (
            "AudioFileClip dari X15 menggunakan subclip/pipe yang boleh menjadi None apabila dipotong "
            "semula oleh MoviePy 2.x; FFmpeg terus pada fail asal jauh lebih stabil."
        ),
        "music_info_keys": list(info_dict.keys()),
        "music_info_sample": {k: str(v) for k, v in info_dict.items()},
        "resolved_audio_filepath": detected_path,
        "resolved_via_key": matched_key,
    }
    return diag, audio_clip, info_dict


def audit_x20_source_and_workflow() -> Dict[str, Any]:
    """Mengimbas kod X20_fb_retro_story_poster.py & workflow untuk semua potensi pepijat."""
    x20_path = ENGINE_DIR / "X20_fb_retro_story_poster.py"
    wf20_path = WORKFLOWS_DIR / "X20_fb_retro_story_poster.yml"
    wf17_path = WORKFLOWS_DIR / "X17_fb_reels_poster.yml"

    issues_found: List[Dict[str, str]] = []

    if not x20_path.exists():
        issues_found.append({"severity": "CRITICAL", "area": "X20_SCRIPT", "detail": "Fail X20 tidak ditemui."})
    else:
        code = x20_path.read_text(encoding="utf-8")
        if '"ffmpeg"' in code and "imageio_ffmpeg" not in code:
            issues_found.append(
                {
                    "severity": "CRITICAL",
                    "area": "FFMPEG_BINARY",
                    "detail": (
                        "X20 memanggil string literal 'ffmpeg' tanpa menggunakan `imageio_ffmpeg.get_ffmpeg_exe()`. "
                        "Pada GitHub Actions (tanpa apt-get install ffmpeg), ini menyebabkan `FileNotFoundError: [Errno 2]`."
                    ),
                }
            )
        if "import imageio_ffmpeg" not in code:
            issues_found.append(
                {
                    "severity": "HIGH",
                    "area": "PORTABILITY",
                    "detail": "X20 belum mengimport `imageio_ffmpeg` untuk sokongan silang-persekitaran (WSL & CI).",
                }
            )

    wf17_has_apt_ffmpeg = False
    if wf17_path.exists():
        wf17_has_apt_ffmpeg = "apt-get install" in wf17_path.read_text(encoding="utf-8") and "ffmpeg" in wf17_path.read_text(encoding="utf-8")

    wf20_has_apt_ffmpeg = False
    wf20_has_unsplash_keys = False
    if wf20_path.exists():
        wf20_txt = wf20_path.read_text(encoding="utf-8")
        wf20_has_apt_ffmpeg = "ffmpeg" in wf20_txt
        wf20_has_unsplash_keys = "PS2N_UNSPLASH_ACCESS_KEY" in wf20_txt
        if not wf20_has_unsplash_keys:
            issues_found.append(
                {
                    "severity": "HIGH",
                    "area": "WORKFLOW_SECRETS",
                    "detail": "Workflow X20 kekurangan `PS2N_UNSPLASH_ACCESS_KEY` untuk mod foto bertindih.",
                }
            )

    return {
        "x20_exists": x20_path.exists(),
        "wf20_exists": wf20_path.exists(),
        "wf17_uses_apt_ffmpeg": wf17_has_apt_ffmpeg,
        "wf20_has_apt_ffmpeg": wf20_has_apt_ffmpeg,
        "wf20_has_unsplash_secrets": wf20_has_unsplash_keys,
        "issues_found": issues_found,
    }


def run_end_to_end_render_simulation(
    ffmpeg_exe: str,
    audio_path_str: str,
    music_info: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Menguji render kad visual 1080x1920 + video MP4 15 saat menggunakan binari `imageio_ffmpeg`
    (simulasi tepat persekitaran GitHub Actions).
    """
    DEBUG_WORK_DIR.mkdir(parents=True, exist_ok=True)
    x20: Any = importlib.import_module("X20_fb_retro_story_poster")

    cal_ctx = x20.get_dynamic_myt_story_context()
    sample_topic = x20.DIVERSE_STORY_TOPICS[0]

    # 1. Uji lukisan kad grafik minimalis
    card_minimalist = DEBUG_WORK_DIR / "debug_card_minimalist.png"
    x20.render_story_card_image(
        output_png_path=card_minimalist,
        visual_style="STYLE_NOW_PLAYING_VIBE",
        story_text="Secawan kopi panas waktu petang memang ngam untuk tenangkan fikiran sekejap.",
        topic_obj=sample_topic,
        versus_obj=None,
        bg_photo=None,
        music_info=music_info,
        cal_ctx=cal_ctx,
    )

    # 2. Uji cantuman video 15 saat menggunakan `ffmpeg_exe` daripada imageio_ffmpeg
    out_mp4 = DEBUG_WORK_DIR / "debug_story_15s.mp4"
    start_sec = max(0.0, float(music_info.get("start_sec") or music_info.get("clip_start_sec") or 0.0))
    audio_file = Path(audio_path_str) if audio_path_str else None

    t0 = time.time()
    if audio_file and audio_file.exists():
        cmd = [
            ffmpeg_exe,
            "-y",
            "-loop", "1",
            "-framerate", "24",
            "-i", str(card_minimalist),
            "-ss", f"{start_sec:.2f}",
            "-t", "15.00",
            "-i", str(audio_file),
            "-t", "15.00",
            "-c:v", "libx264",
            "-tune", "stillimage",
            "-pix_fmt", "yuv420p",
            "-r", "24",
            "-c:a", "aac",
            "-b:a", "192k",
            "-ar", "44100",
            "-ac", "2",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
    else:
        cmd = [
            ffmpeg_exe,
            "-y",
            "-loop", "1",
            "-framerate", "24",
            "-i", str(card_minimalist),
            "-f", "lavfi",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t", "15.00",
            "-c:v", "libx264",
            "-tune", "stillimage",
            "-pix_fmt", "yuv420p",
            "-r", "24",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            str(out_mp4),
        ]

    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    render_sec = round(time.time() - t0, 2)

    success = proc.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 10_000
    size_kb = round(out_mp4.stat().st_size / 1024.0, 1) if out_mp4.exists() else 0.0

    # Semak maklumat strim video/audio output menggunakan ffmpeg -i
    probe_out = subprocess.run(
        [ffmpeg_exe, "-i", str(out_mp4)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    probe_stderr = probe_out.stderr
    has_h264 = "Video: h264" in probe_stderr
    has_aac = "Audio: aac" in probe_stderr
    has_1080x1920 = "1080x1920" in probe_stderr

    return {
        "render_success": success,
        "ffmpeg_binary_used": ffmpeg_exe,
        "render_elapsed_sec": render_sec,
        "output_mp4_path": str(out_mp4),
        "output_size_kb": size_kb,
        "verified_h264": has_h264,
        "verified_aac_audio": has_aac,
        "verified_1080x1920": has_1080x1920,
        "ffmpeg_stderr_tail": proc.stderr[-300:] if not success else "OK",
    }


def main() -> None:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    console.print(
        Panel.fit(
            "[bold cyan]EXP13 :: DIAGNOSTIK PENUH KEGAGALAN RENDER STORY X20[/bold cyan]\n"
            "[dim]Mengaudit Binari FFmpeg, Kontrak Audio X15, Kod X20, & Simulasi GitHub Actions[/dim]",
            border_style="cyan",
        )
    )

    # 1. Audit FFmpeg
    ffmpeg_diag = resolve_all_ffmpeg_binaries()
    t_ff = Table(title="1. Audit Binari FFmpeg (Sistem vs Pakej Python)", box=box.ROUNDED, header_style="bold yellow")
    t_ff.add_column("Komponen", style="bold white")
    t_ff.add_column("Nilai / Status", style="cyan")
    t_ff.add_row("System FFmpeg (PATH)", str(ffmpeg_diag["system_ffmpeg_in_path"]))
    t_ff.add_row("imageio_ffmpeg.get_ffmpeg_exe()", str(ffmpeg_diag["imageio_ffmpeg_exe"]))
    t_ff.add_row("Binari Disyorkan (GitHub Safe)", str(ffmpeg_diag["recommended_ffmpeg_exe"]))
    console.print(t_ff)

    # 2. Audit Kontrak Audio X15
    x15_diag, audio_clip, music_info = audit_x15_audio_contract()
    if audio_clip is not None:
        try:
            audio_clip.close()
        except Exception:
            pass

    t_x15 = Table(title="2. Audit Kontrak Audio X15_reels_audio_beat_engine", box=box.ROUNDED, header_style="bold yellow")
    t_x15.add_column("Parameter", style="bold white")
    t_x15.add_column("Butiran", style="cyan")
    t_x15.add_row("Jenis Objek audio_clip", str(x15_diag["audio_clip_type"]))
    t_x15.add_row("Status reader.proc", str(x15_diag["audio_reader_proc_state"]))
    t_x15.add_row("Kunci music_info", ", ".join(x15_diag["music_info_keys"]))
    t_x15.add_row("Fail Audio Dikesan", f"{x15_diag['resolved_audio_filepath']} (via {x15_diag['resolved_via_key']})")
    console.print(t_x15)

    # 3. Audit Kod X20 & Workflow
    code_diag = audit_x20_source_and_workflow()
    t_code = Table(title="3. Senarai Punca Kegagalan Dikesan dalam X20 & Workflow", box=box.ROUNDED, header_style="bold red")
    t_code.add_column("Tahap", style="bold red")
    t_code.add_column("Bahagian", style="bold white")
    t_code.add_column("Penjelasan Punca", style="yellow")
    for iss in code_diag["issues_found"]:
        t_code.add_row(iss["severity"], iss["area"], iss["detail"])
    if not code_diag["issues_found"]:
        t_code.add_row("OK", "SEMUA", "Tiada isu dikesan dalam kod X20.")
    console.print(t_code)

    # 4. Ujian Simulasi Render Penuh dengan imageio_ffmpeg
    sim_diag: Dict[str, Any] = {}
    rec_exe = ffmpeg_diag["recommended_ffmpeg_exe"]
    if rec_exe:
        with console.status("[bold cyan]4. Menjalankan ujian simulasi render 15s MP4 menggunakan imageio_ffmpeg...[/bold cyan]"):
            sim_diag = run_end_to_end_render_simulation(
                ffmpeg_exe=rec_exe,
                audio_path_str=x15_diag["resolved_audio_filepath"],
                music_info=music_info,
            )
        t_sim = Table(title="4. Keputusan Simulasi Render Video Story 15s (GitHub Actions Mode)", box=box.ROUNDED, header_style="bold green")
        t_sim.add_column("Ujian", style="bold white")
        t_sim.add_column("Keputusan", style="green" if sim_diag["render_success"] else "red")
        t_sim.add_row("Status Render MP4", "BERJAYA" if sim_diag["render_success"] else "GAGAL")
        t_sim.add_row("Masa Render", f"{sim_diag['render_elapsed_sec']}s")
        t_sim.add_row("Saiz Output MP4", f"{sim_diag['output_size_kb']} KB ({sim_diag['output_mp4_path']})")
        t_sim.add_row("Codec Video H.264 (1080x1920)", f"H264={sim_diag['verified_h264']} | 1080x1920={sim_diag['verified_1080x1920']}")
        t_sim.add_row("Codec Audio AAC Stereo", str(sim_diag["verified_aac_audio"]))
        console.print(t_sim)

    full_report = {
        "ffmpeg_audit": ffmpeg_diag,
        "x15_audio_audit": x15_diag,
        "x20_code_audit": code_diag,
        "render_simulation": sim_diag,
    }
    DEBUG_REPORT_JSON.write_text(json.dumps(full_report, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(Panel(f"[bold green]✅ Laporan diagnostik penuh disimpan di:[/bold green] {DEBUG_REPORT_JSON}", border_style="green"))


if __name__ == "__main__":
    main()