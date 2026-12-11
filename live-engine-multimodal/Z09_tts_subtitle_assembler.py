#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL SUARA EDGE-TTS & PENCANTUM VIDEO (Z09)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z09_tts_subtitle_assembler.py
# FUNGSI: Menjana suara latar Bahasa Melayu (Microsoft edge-tts), menghasilkan
#         sarikata .srt berjadual mengikut perkataan, menampal sarikata & audio
#         ke setiap babak 1080x1920, dan mencantum kesemua babak ke 1 MP4 akhir.
# ==============================================================================

# [PENANDA FUNGSI: Z09_01_AUTO_VENV_DAN_IMPORT]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import asyncio
import json
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple, Union

import edge_tts

MULTIMODAL_DIR = _THIS_FILE.parent
if str(MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(MULTIMODAL_DIR))

from Z08_wan22_video_engine import find_ffmpeg_binary

# [PENANDA FUNGSI: Z09_02_TETAPAN_SUARA_MELAYU_DAN_GAYA_SARIKATA]
Z09_DEFAULT_VOICE: str = "ms-MY-OsmanNeural"
Z09_ALT_VOICE: str = "ms-MY-YasminNeural"
Z09_DEFAULT_RATE: str = "+4%"
Z09_WORDS_PER_CAPTION: int = 2


def _format_srt_timestamp(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    secs = int(sec % 60)
    millis = int(round((sec - int(sec)) * 1000.0))
    if millis >= 1000:
        secs += 1
        millis -= 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"


def _format_ass_timestamp(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    secs = int(sec % 60)
    centis = int(round((sec - int(sec)) * 100.0))
    if centis >= 100:
        secs += 1
        centis -= 100
    return f"{hrs}:{mins:02d}:{secs:02d}.{centis:02d}"


def probe_media_duration(media_path: Union[str, Path]) -> float:
    """Mengukur tempoh sebenar fail audio/video dalam saat menggunakan ffmpeg."""
    ff_bin = find_ffmpeg_binary()
    if not ff_bin:
        return 0.0
    proc = subprocess.run(
        [ff_bin, "-i", str(media_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not m:
        return 0.0
    return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)


# [PENANDA FUNGSI: Z09_03_PENJANA_AUDIO_EDGETTS_DAN_SRT]
async def _synthesize_tts_async(
    narration_text: str,
    mp3_path: Path,
    voice: str,
    rate: str,
) -> List[Dict[str, Any]]:
    communicate = edge_tts.Communicate(text=narration_text, voice=voice, rate=rate)
    word_events: List[Dict[str, Any]] = []
    with open(mp3_path, "wb") as f_audio:
        async for chunk in communicate.stream():
            c_type = chunk.get("type")
            if c_type == "audio":
                data = chunk.get("data")
                if isinstance(data, (bytes, bytearray)):
                    f_audio.write(data)
            elif c_type == "WordBoundary":
                offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_sec = float(chunk.get("duration", 0)) / 10_000_000.0
                txt = str(chunk.get("text") or "").strip()
                if txt:
                    word_events.append({"start": offset_sec, "end": offset_sec + dur_sec, "text": txt})
    return word_events


def build_srt_from_words(
    narration_text: str,
    word_events: List[Dict[str, Any]],
    total_duration_sec: float,
    srt_path: Path,
) -> None:
    """
    Membina sarikata pop-up 2 patah perkataan (Putih & Kuning bergilir) dalam
    format ASS natif beresolusi tepat PlayResX=1080, PlayResY=1920 supaya sentiasa
    muncul tajam di zon selamat bawah-tengah Reels/TikTok.
    """
    ass_header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: PopCaption,DejaVu Sans,68,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,1,0,1,6,2,2,60,60,360,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: List[str] = []
    if word_events:
        idx = 1
        for i in range(0, len(word_events), Z09_WORDS_PER_CAPTION):
            grp = word_events[i : i + Z09_WORDS_PER_CAPTION]
            t0 = float(grp[0]["start"])
            t1 = float(grp[-1]["end"]) + 0.14
            if i + Z09_WORDS_PER_CAPTION < len(word_events):
                next_t0 = float(word_events[i + Z09_WORDS_PER_CAPTION]["start"])
                t1 = min(t1, max(t0 + 0.22, next_t0 - 0.01))
            else:
                t1 = max(t1, total_duration_sec)
            raw_txt = " ".join(w["text"] for w in grp).strip().upper()
            raw_txt = raw_txt.replace("{", "").replace("}", "")
            color_tag = "{\\c&H0000E6FF&}" if (idx % 2 == 0) else "{\\c&H00FFFFFF&}"
            events.append(
                f"Dialogue: 0,{_format_ass_timestamp(t0)},{_format_ass_timestamp(t1)},PopCaption,,0,0,0,,{color_tag}{raw_txt}"
            )
            idx += 1
    else:
        words = narration_text.split()
        chunks = [
            " ".join(words[i : i + Z09_WORDS_PER_CAPTION])
            for i in range(0, len(words), Z09_WORDS_PER_CAPTION)
        ] or [narration_text]
        step = max(0.45, total_duration_sec / len(chunks))
        for idx, ch in enumerate(chunks, 1):
            t0 = (idx - 1) * step
            t1 = min(total_duration_sec, idx * step)
            raw_txt = ch.upper().replace("{", "").replace("}", "")
            color_tag = "{\\c&H0000E6FF&}" if (idx % 2 == 0) else "{\\c&H00FFFFFF&}"
            events.append(
                f"Dialogue: 0,{_format_ass_timestamp(t0)},{_format_ass_timestamp(t1)},PopCaption,,0,0,0,,{color_tag}{raw_txt}"
            )

    srt_path.write_text(ass_header + "\n".join(events) + "\n", encoding="utf-8")


# [PENANDA FUNGSI: Z09_04_KELAS_PENCANTUM_VIDEO_DAN_SARIKATA]
class EdgeTTSSubtitleAssembler:
    """Modul Z09 untuk penjanaan suara Melayu edge-tts, sarikata .srt, dan cantuman MP4 1080x1920."""

    def get_settings_summary(self) -> Dict[str, Any]:
        return {
            "module": "Z09_tts_subtitle_assembler",
            "component": "Microsoft edge-tts Malay Voiceover + Auto SRT Subtitles + FFmpeg Assembler",
            "default_voice": Z09_DEFAULT_VOICE,
            "alt_voice": Z09_ALT_VOICE,
            "default_rate": Z09_DEFAULT_RATE,
            "ffmpeg_binary": find_ffmpeg_binary() or "NOT_FOUND",
        }

    def generate_scene_voice_and_srt(
        self,
        *,
        narration_text: str,
        output_dir: Union[str, Path],
        scene_stem: str,
        voice: str = Z09_DEFAULT_VOICE,
        rate: str = Z09_DEFAULT_RATE,
    ) -> Dict[str, Any]:
        """Menjana fail .mp3 dan .srt bagi 1 babak cerita dan memulangkan tempoh tepat dalam saat."""
        out_root = Path(output_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        mp3_p = out_root / f"{scene_stem}.mp3"
        srt_p = out_root / f"{scene_stem}.ass"

        clean_txt = re.sub(r"\s+", " ", (narration_text or "").strip())
        t0 = time.perf_counter()
        word_events = asyncio.run(_synthesize_tts_async(clean_txt, mp3_p, voice=voice, rate=rate))
        audio_dur = probe_media_duration(mp3_p)
        if audio_dur <= 0.1:
            audio_dur = max(2.5, len(clean_txt.split()) * 0.42)
        build_srt_from_words(clean_txt, word_events, audio_dur, srt_p)

        return {
            "ok": mp3_p.exists() and srt_p.exists(),
            "mp3_path": str(mp3_p),
            "srt_path": str(srt_p),
            "duration_sec": round(audio_dur + 0.25, 2),
            "raw_audio_sec": audio_dur,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
        }

    def render_subtitled_scene_mp4(
        self,
        *,
        visual_source_path: Union[str, Path],
        mp3_path: Union[str, Path],
        srt_path: Union[str, Path],
        output_mp4_path: Union[str, Path],
        duration_sec: float,
        motion_style: str = "zoom_in",
    ) -> Dict[str, Any]:
        """
        Menggabungkan klip video atau gambar HD (1080x1920) bersama suara .mp3 dan
        sarikata .srt di bahagian bawah zon selamat Reels.
        """
        ff_bin = find_ffmpeg_binary()
        if not ff_bin:
            return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

        src_p = Path(visual_source_path)
        out_p = Path(output_mp4_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        dur = max(1.5, float(duration_sec))

        # Escape laluan fail .srt untuk penapis FFmpeg subtitles
        srt_escaped = str(Path(srt_path).resolve()).replace("\\", "/").replace(":", "\\:")
        is_image = src_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        t0 = time.perf_counter()
        if is_image:
            total_frames = max(18, int(round(dur * 24)))
            m_key = (motion_style or "zoom_in").strip().lower()
            if m_key == "zoom_out":
                zp_expr = f"zoompan=z='max(1.14-on*0.0022,1.0)':d={total_frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
            elif m_key == "pan_right":
                zp_expr = f"zoompan=z='1.12':d={total_frames}:x='min(on*2.2,iw-iw/zoom)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
            elif m_key == "pan_left":
                zp_expr = f"zoompan=z='1.12':d={total_frames}:x='max((iw-iw/zoom)-on*2.2,0)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
            else:
                zp_expr = f"zoompan=z='min(zoom+0.0022,1.15)':d={total_frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=24"
            vf = (
                f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                f"{zp_expr},"
                f"ass='{srt_escaped}',format=yuv420p"
            )
            cmd = [
                ff_bin,
                "-y",
                "-loop",
                "1",
                "-i",
                str(src_p),
                "-i",
                str(mp3_path),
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
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
                str(out_p),
            ]
        else:
            vf = (
                f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=24,"
                f"ass='{srt_escaped}',format=yuv420p"
            )
            cmd = [
                ff_bin,
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                str(src_p),
                "-i",
                str(mp3_path),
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
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
                str(out_p),
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, check=False)
        if proc.returncode != 0 or not out_p.exists():
            return {"ok": False, "stderr_tail": (proc.stderr or "")[-600:]}

        return {
            "ok": True,
            "output_path": str(out_p),
            "output_mb": round(out_p.stat().st_size / (1024.0 * 1024.0), 2),
            "duration_sec": round(dur, 2),
            "elapsed_sec": round(time.perf_counter() - t0, 2),
        }

    def concat_scene_videos(
        self,
        *,
        scene_mp4_paths: List[Union[str, Path]],
        final_mp4_path: Union[str, Path],
    ) -> Dict[str, Any]:
        """Mencantum kesemua babak MP4 bersarikata kepada 1 fail video penuh Reels/TikTok."""
        ff_bin = find_ffmpeg_binary()
        if not ff_bin:
            return {"ok": False, "error": "Binari ffmpeg tidak ditemui."}

        valid_clips = [Path(p).resolve() for p in scene_mp4_paths if Path(p).exists()]
        if not valid_clips:
            return {"ok": False, "error": "Tiada klip babak sah untuk dicantumkan."}

        out_final = Path(final_mp4_path)
        out_final.parent.mkdir(parents=True, exist_ok=True)
        list_txt = out_final.parent / ".tmp_concat_list.txt"
        list_txt.write_text("\n".join(f"file '{p}'" for p in valid_clips) + "\n", encoding="utf-8")

        t0 = time.perf_counter()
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
                str(out_final),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
            if proc.returncode != 0 or not out_final.exists():
                return {"ok": False, "stderr_tail": (proc.stderr or "")[-600:]}

            total_dur = probe_media_duration(out_final)
            return {
                "ok": True,
                "output_path": str(out_final),
                "output_mb": round(out_final.stat().st_size / (1024.0 * 1024.0), 2),
                "total_duration_sec": total_dur,
                "scene_count": len(valid_clips),
                "elapsed_sec": round(time.perf_counter() - t0, 2),
            }
        finally:
            if list_txt.exists():
                try:
                    list_txt.unlink()
                except Exception:
                    pass


# [PENANDA FUNGSI: Z09_05_SINGLETON_DAN_CLI_DRYRUN]
z09_tts_assembler = EdgeTTSSubtitleAssembler()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z09: Enjin Suara edge-tts + Sarikata + Pencantum Video")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan modul Z09.")
    args = parser.parse_args()
    print(json.dumps(z09_tts_assembler.get_settings_summary(), indent=2, ensure_ascii=False))
