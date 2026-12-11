#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL ENJIN VIDEO WAN 2.2 TI2V 5B (Z08)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z08_wan22_video_engine.py
# MODEL : Wan2.2-TI2V-5B-Q4_K_M.gguf + Wan2.2_VAE.safetensors +
#         umt5-xxl-encoder-Q5_K_M.gguf
# FUNGSI: Penjanaan Text-to-Video (T2V) & Image-to-Video (I2V) secara stateless
#         (1 klip = 1 proses terasing) + pilihan upscale 4x (Z07) ke MP4 HD.
# ==============================================================================

# [PENANDA FUNGSI: Z08_01_AUTO_VENV_DAN_IMPORT]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
from datetime import datetime
import gc
import json
import random
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from PIL import Image

MULTIMODAL_DIR = _THIS_FILE.parent
EXP_DIR = MULTIMODAL_DIR / "exp"
if str(MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(MULTIMODAL_DIR))

from Z05_flux_vae_pipeline import find_sd_cli_binary
from Z07_flux_upscaler_engine import z07_upscaler_engine

# [PENANDA FUNGSI: Z08_02_TETAPAN_MODEL_DAN_RESOLUSI_VIDEO_WAN22]
DEFAULT_WAN22_DIR: str = "/home/braderdin/X-HF-model-gguf/unsloth-Wan2.2-TI2V-5B-GGUF"
Z08_DIFFUSION_FILE: str = "Wan2.2-TI2V-5B-Q4_K_M.gguf"
Z08_VAE_FILE: str = "Wan2.2_VAE.safetensors"
Z08_T5_FILE: str = "umt5-xxl-encoder-Q5_K_M.gguf"

Z08_CPU_THREADS: int = int(os.getenv("PS2MM_VID_THREADS", str(min(6, max(4, os.cpu_count() or 4)))))
Z08_DEFAULT_STEPS: int = 12
Z08_DEFAULT_CFG_SCALE: float = 5.0
Z08_DEFAULT_FLOW_SHIFT: float = 5.0
Z08_DEFAULT_FPS: int = 16
Z08_DEFAULT_FRAMES: int = 17  # Formula wajib Wan2.2: 4k + 1 (contoh: 9, 13, 17, 21, 25, 33)
Z08_TIMEOUT_SEC: int = int(os.getenv("PS2MM_VID_TIMEOUT_SEC", "2400"))

Z08_MICRO_FRAMES: int = 5
Z08_MICRO_STEPS: int = 6

Z08_VIDEO_PRESETS: Dict[str, Tuple[int, int]] = {
    "VID_MICRO_192x336": (192, 336),
    "VID_FAST_256x448": (256, 448),
    "VID_STD_272x480": (272, 480),
    "VID_LAND_448x256": (448, 256),
}


# [PENANDA FUNGSI: Z08_03_PENGESAN_FAIL_WAN22_DAN_BINARI_FFMPEG]
def resolve_z08_wan22_files() -> Dict[str, Any]:
    """Mengesan ketiga-tiga fail model Wan2.2-TI2V-5B di folder unsloth-Wan2.2-TI2V-5B-GGUF."""
    base_dir = Path(os.getenv("PS2N_WAN22_DIR", DEFAULT_WAN22_DIR))
    diff_p = base_dir / Z08_DIFFUSION_FILE
    vae_p = base_dir / Z08_VAE_FILE
    t5_p = base_dir / Z08_T5_FILE

    diff_ok = diff_p.exists() and diff_p.stat().st_size > 1024 * 1024 * 1024
    vae_ok = vae_p.exists() and vae_p.stat().st_size > 500 * 1024 * 1024
    t5_ok = t5_p.exists() and t5_p.stat().st_size > 1024 * 1024 * 1024

    return {
        "wan22_dir": str(base_dir),
        "diffusion_path": str(diff_p),
        "diffusion_ready": diff_ok,
        "diffusion_gb": round(diff_p.stat().st_size / (1024.0 ** 3), 2) if diff_ok else 0.0,
        "vae_path": str(vae_p),
        "vae_ready": vae_ok,
        "vae_gb": round(vae_p.stat().st_size / (1024.0 ** 3), 2) if vae_ok else 0.0,
        "t5_path": str(t5_p),
        "t5_ready": t5_ok,
        "t5_gb": round(t5_p.stat().st_size / (1024.0 ** 3), 2) if t5_ok else 0.0,
        "all_3_video_models_ready": bool(diff_ok and vae_ok and t5_ok),
    }


def find_ffmpeg_binary() -> Optional[str]:
    """Mencari binari ffmpeg dari sistem atau imageio_ffmpeg di dalam venv."""
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff
    try:
        import imageio_ffmpeg
        ff_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if ff_exe and Path(ff_exe).is_file():
            return str(ff_exe)
    except Exception:
        pass
    return None


def probe_sd_cli_vid_flags(sd_bin: str) -> Dict[str, Any]:
    """Menyemak bendera video yang disokong oleh binari sd-cli tempatan."""
    try:
        proc = subprocess.run([sd_bin, "--help"], capture_output=True, text=True, timeout=15, check=False)
        help_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return {
            "supports_vid_gen": "vid_gen" in help_txt,
            "supports_video_frames": "--video-frames" in help_txt,
            "supports_flow_shift": "--flow-shift" in help_txt,
            "supports_t5xxl": "--t5xxl" in help_txt,
            "supports_init_img": ("-i," in help_txt or "--init-img" in help_txt),
        }
    except Exception as exc:
        return {"error": str(exc)}


# [PENANDA FUNGSI: Z08_04_PENYELARAS_BINGKAI_DAN_IMEJ_PERMULAAN_I2V]
def normalize_wan_frame_count(requested_frames: int) -> int:
    """Menyelaras bilangan bingkai mengikut formula Wan 2.2 (`4k + 1`, minimum 5 bingkai)."""
    n = max(5, int(requested_frames))
    rem = (n - 1) % 4
    if rem != 0:
        n += (4 - rem)
    return n


def prepare_i2v_init_frame(
    source_image: Union[str, Path],
    work_dir: Path,
    target_wh: Tuple[int, int],
) -> Path:
    """Menyelaras gambar permulaan I2V kepada resolusi video tepat (contoh: 256x448)."""
    src_p = Path(source_image)
    if not src_p.exists():
        raise FileNotFoundError(f"Gambar permulaan I2V tidak ditemui: {src_p}")

    work_dir.mkdir(parents=True, exist_ok=True)
    out_p = work_dir / f"z08_init_{int(time.time() * 1000)}.png"
    with Image.open(src_p) as img:
        rgb = img.convert("RGB").resize(target_wh, Image.Resampling.LANCZOS)
        rgb.save(out_p, format="PNG")
    return out_p


# [PENANDA FUNGSI: Z08_05_KELAS_ENJIN_VIDEO_WAN22_STATELESS]
class Wan22VideoEngine:
    """
    Modul Z08 untuk penjanaan video T2V & I2V menggunakan Wan2.2-TI2V-5B
    secara stateless (1 klip = 1 proses OS terasing) dengan sokongan upscale MP4.
    """

    def get_settings_summary(self) -> Dict[str, Any]:
        files_info = resolve_z08_wan22_files()
        sd_bin = find_sd_cli_binary()
        ff_bin = find_ffmpeg_binary()
        cli_probe = probe_sd_cli_vid_flags(sd_bin) if sd_bin else {}
        return {
            "module": "Z08_wan22_video_engine",
            "component": "Wan2.2-TI2V-5B Unified Text-to-Video & Image-to-Video Runner",
            "models": files_info,
            "default_presets": {k: f"{v[0]}x{v[1]}" for k, v in Z08_VIDEO_PRESETS.items()},
            "default_frames": Z08_DEFAULT_FRAMES,
            "default_fps": Z08_DEFAULT_FPS,
            "default_steps": Z08_DEFAULT_STEPS,
            "default_cfg_scale": Z08_DEFAULT_CFG_SCALE,
            "default_flow_shift": Z08_DEFAULT_FLOW_SHIFT,
            "cpu_threads": Z08_CPU_THREADS,
            "sd_cli_binary": sd_bin or "NOT_FOUND",
            "ffmpeg_binary": ff_bin or "NOT_FOUND",
            "sd_cli_video_flags": cli_probe,
            "z07_upscaler_ready": z07_upscaler_engine.get_settings_summary()["all_2_upscalers_ready"],
        }

    def _run_wan22_clip(
        self,
        *,
        mode_label: str,
        prompt: str,
        output_mp4_path: Union[str, Path],
        init_image: Optional[Union[str, Path]] = None,
        preset: str = "VID_FAST_256x448",
        video_frames: int = Z08_DEFAULT_FRAMES,
        fps: int = Z08_DEFAULT_FPS,
        steps: int = Z08_DEFAULT_STEPS,
        cfg_scale: float = Z08_DEFAULT_CFG_SCALE,
        flow_shift: float = Z08_DEFAULT_FLOW_SHIFT,
        seed: int = -1,
        upscale_to_1080p: bool = True,
    ) -> Dict[str, Any]:
        files_info = resolve_z08_wan22_files()
        if not files_info["all_3_video_models_ready"]:
            return {"ok": False, "mode": mode_label, "error": "Fail model Wan2.2 belum lengkap di cakera."}

        sd_bin = find_sd_cli_binary()
        ff_bin = find_ffmpeg_binary()
        if not sd_bin or not ff_bin:
            return {"ok": False, "mode": mode_label, "error": "Binari sd-cli atau ffmpeg tidak ditemui."}

        w, h = Z08_VIDEO_PRESETS.get(preset.strip().upper(), Z08_VIDEO_PRESETS["VID_FAST_256x448"])
        n_frames = normalize_wan_frame_count(video_frames)
        active_seed = int(seed) if int(seed) >= 0 else random.randint(1, 2_147_483_646)

        out_mp4 = Path(output_mp4_path)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_tmp = EXP_DIR / f"_tmp_vid_{int(time.time() * 1000)}"
        work_tmp.mkdir(parents=True, exist_ok=True)
        raw_webm = work_tmp / "raw_wan22.webm"
        temp_init: Optional[Path] = None

        ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_prompt = re.sub(r"\s+", " ", (prompt or "").strip())

        try:
            cmd: List[str] = [
                sd_bin,
                "-M",
                "vid_gen",
                "--diffusion-model",
                files_info["diffusion_path"],
                "--t5xxl",
                files_info["t5_path"],
                "--vae",
                files_info["vae_path"],
                "-p",
                clean_prompt,
                "-W",
                str(w),
                "-H",
                str(h),
                "--video-frames",
                str(n_frames),
                "--fps",
                str(int(fps)),
                "--steps",
                str(int(steps)),
                "--cfg-scale",
                str(float(cfg_scale)),
                "--flow-shift",
                str(float(flow_shift)),
                "--seed",
                str(active_seed),
                "--threads",
                str(Z08_CPU_THREADS),
                "--diffusion-fa",
                "--vae-tiling",
            ]

            if init_image is not None:
                temp_init = prepare_i2v_init_frame(init_image, work_dir=work_tmp, target_wh=(w, h))
                cmd.extend(["-i", str(temp_init)])

            cmd.extend(["-o", str(raw_webm)])

            gc.collect()
            t0 = time.perf_counter()
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=Z08_TIMEOUT_SEC,
                check=False,
            )
            gen_sec = round(time.perf_counter() - t0, 2)

            if proc.returncode != 0 or not raw_webm.exists():
                return {
                    "ok": False,
                    "mode": mode_label,
                    "timestamp_start": ts_start,
                    "timestamp_end": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "returncode": proc.returncode,
                    "elapsed_sec": gen_sec,
                    "stderr_tail": (proc.stderr or "")[-800:],
                }

            # Tukar/Upscale klip WebM kepada MP4 HD (1080x1920 atau saiz asal) via FFmpeg
            t_enc = time.perf_counter()
            vf_filter = (
                "scale=1080:1920:flags=lanczos,unsharp=5:5:0.65:3:3:0.0"
                if (upscale_to_1080p and h > w)
                else ("scale=1920:1080:flags=lanczos,unsharp=5:5:0.65:3:3:0.0" if upscale_to_1080p else "null")
            )
            ff_cmd: List[str] = [
                ff_bin,
                "-y",
                "-i",
                str(raw_webm),
                "-vf",
                vf_filter,
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(int(fps)),
                str(out_mp4),
            ]
            ff_proc = subprocess.run(ff_cmd, capture_output=True, text=True, timeout=180, check=False)
            encode_sec = round(time.perf_counter() - t_enc, 2)

            if ff_proc.returncode != 0 or not out_mp4.exists():
                return {
                    "ok": False,
                    "mode": f"{mode_label}+FFMPEG",
                    "timestamp_start": ts_start,
                    "timestamp_end": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "stderr_tail": (ff_proc.stderr or "")[-600:],
                }

            ts_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return {
                "ok": True,
                "mode": mode_label,
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "output_path": str(out_mp4),
                "output_mb": round(out_mp4.stat().st_size / (1024.0 * 1024.0), 2),
                "base_dimensions": f"{w}x{h}",
                "final_dimensions": "1080x1920" if (upscale_to_1080p and h > w) else f"{w}x{h}",
                "video_frames": n_frames,
                "fps": int(fps),
                "duration_sec": round(n_frames / float(fps), 2),
                "steps": int(steps),
                "gen_sec": gen_sec,
                "encode_sec": encode_sec,
                "elapsed_sec": round(gen_sec + encode_sec, 2),
            }
        finally:
            shutil.rmtree(work_tmp, ignore_errors=True)
            gc.collect()

    def generate_text_to_video(
        self,
        *,
        prompt: str,
        output_mp4_path: Union[str, Path],
        preset: str = "VID_FAST_256x448",
        video_frames: int = Z08_DEFAULT_FRAMES,
        fps: int = Z08_DEFAULT_FPS,
        steps: int = Z08_DEFAULT_STEPS,
        cfg_scale: float = Z08_DEFAULT_CFG_SCALE,
        flow_shift: float = Z08_DEFAULT_FLOW_SHIFT,
        seed: int = -1,
        upscale_to_1080p: bool = True,
    ) -> Dict[str, Any]:
        """Menjana 1 klip video daripada teks (T2V) secara stateless."""
        return self._run_wan22_clip(
            mode_label="T2V",
            prompt=prompt,
            output_mp4_path=output_mp4_path,
            init_image=None,
            preset=preset,
            video_frames=video_frames,
            fps=fps,
            steps=steps,
            cfg_scale=cfg_scale,
            flow_shift=flow_shift,
            seed=seed,
            upscale_to_1080p=upscale_to_1080p,
        )

    def generate_image_to_video(
        self,
        *,
        init_image: Union[str, Path],
        prompt: str,
        output_mp4_path: Union[str, Path],
        preset: str = "VID_FAST_256x448",
        video_frames: int = Z08_DEFAULT_FRAMES,
        fps: int = Z08_DEFAULT_FPS,
        steps: int = Z08_DEFAULT_STEPS,
        cfg_scale: float = Z08_DEFAULT_CFG_SCALE,
        flow_shift: float = Z08_DEFAULT_FLOW_SHIFT,
        seed: int = -1,
        upscale_to_1080p: bool = True,
    ) -> Dict[str, Any]:
        """Menganimasikan 1 gambar rujukan (I2V) menjadi klip video MP4 secara stateless."""
        return self._run_wan22_clip(
            mode_label="I2V",
            prompt=prompt,
            output_mp4_path=output_mp4_path,
            init_image=init_image,
            preset=preset,
            video_frames=video_frames,
            fps=fps,
            steps=steps,
            cfg_scale=cfg_scale,
            flow_shift=flow_shift,
            seed=seed,
            upscale_to_1080p=upscale_to_1080p,
        )


    def generate_micro_motion_slide(
        self,
        *,
        init_image: Union[str, Path],
        motion_prompt: str,
        output_mp4_path: Union[str, Path],
        target_duration_sec: float,
        preset: str = "VID_MICRO_192x336",
        video_frames: int = Z08_MICRO_FRAMES,
        steps: int = Z08_MICRO_STEPS,
        fps: int = 12,
        seed: int = -1,
    ) -> Dict[str, Any]:
        """
        Menjana klip gerakan mikro 9-bingkai daripada gambar HD sedia ada dan
        memanjangkannya secara ulang-alik lembut (ping-pong loop) pada 1080x1920
        supaya tepat mengikut tempoh suara latar edge-tts (target_duration_sec).
        """
        ff_bin = find_ffmpeg_binary()
        if not ff_bin:
            return {"ok": False, "mode": "I2V_MICRO", "error": "Binari ffmpeg tidak ditemui."}

        out_mp4 = Path(output_mp4_path)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        raw_clip = out_mp4.parent / f".tmp_micro_{out_mp4.stem}.mp4"

        try:
            base_res = self._run_wan22_clip(
                mode_label="I2V_MICRO",
                prompt=motion_prompt,
                output_mp4_path=raw_clip,
                init_image=init_image,
                preset=preset,
                video_frames=video_frames,
                fps=fps,
                steps=steps,
                seed=seed,
                upscale_to_1080p=True,
            )
            if not base_res.get("ok") or not raw_clip.exists():
                return base_res

            dur = max(1.5, float(target_duration_sec))
            t_loop = time.perf_counter()
            loop_cmd: List[str] = [
                ff_bin,
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                str(raw_clip),
                "-filter_complex",
                "[0:v]split[f][r];[r]reverse[rev];[f][rev]concat=n=2:v=1:a=0,fps=24,format=yuv420p[v]",
                "-map",
                "[v]",
                "-t",
                f"{dur:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "20",
                str(out_mp4),
            ]
            lp_proc = subprocess.run(loop_cmd, capture_output=True, text=True, timeout=180, check=False)
            loop_sec = round(time.perf_counter() - t_loop, 2)
            if lp_proc.returncode != 0 or not out_mp4.exists():
                return {
                    "ok": False,
                    "mode": "I2V_MICRO_LOOP",
                    "stderr_tail": (lp_proc.stderr or "")[-600:],
                }

            base_res["output_path"] = str(out_mp4)
            base_res["output_mb"] = round(out_mp4.stat().st_size / (1024.0 * 1024.0), 2)
            base_res["target_duration_sec"] = round(dur, 2)
            base_res["loop_sec"] = loop_sec
            base_res["elapsed_sec"] = round(float(base_res.get("elapsed_sec", 0.0)) + loop_sec, 2)
            return base_res
        finally:
            if raw_clip.exists():
                try:
                    raw_clip.unlink()
                except Exception:
                    pass


# [PENANDA FUNGSI: Z08_06_SINGLETON_DAN_CLI_DRYRUN]
z08_video_engine = Wan22VideoEngine()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z08: Enjin Video Wan2.2-TI2V-5B (T2V & I2V)")
    parser.add_argument("--dry-run", action="store_true", help="Semak status model Wan2.2 & bendera sd-cli.")
    args = parser.parse_args()
    print(json.dumps(z08_video_engine.get_settings_summary(), indent=2, ensure_ascii=False))
