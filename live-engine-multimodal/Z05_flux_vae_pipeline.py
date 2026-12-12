#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL VAE & ENJIN PENJANAAN T2I/I2I (Z05)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z05_flux_vae_pipeline.py
# MODEL : flux2-vae.safetensors (Menggabungkan Z03 + Z04 + Z05 secara Stateless)
# FUNGSI: Penjanaan Text-to-Image (T2I) & Image-to-Image (I2I) CPU + RAM Sahaja,
#         1 Gambar = 1 Proses Subprocess Terasing (Sifar Kebocoran Memori).
# ==============================================================================

# [PENANDA FUNGSI: Z05_01_AUTO_VENV_DAN_IMPORT]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import gc
import json
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from PIL import Image

MULTIMODAL_DIR = _THIS_FILE.parent
EXP_DIR = MULTIMODAL_DIR / "exp"
if str(MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(MULTIMODAL_DIR))

from datetime import datetime
from Z03_flux_text_encoder import z03_text_encoder
from Z04_flux_diffusion_model import z04_diffusion_model
from Z06_flux_lora_manager import z06_lora_manager
from Z07_flux_upscaler_engine import z07_upscaler_engine

# [PENANDA FUNGSI: Z05_02_TETAPAN_VAE_TILING_DAN_SD_CLI]
Z05_VAE_FILENAME: str = "flux2-vae.safetensors"
Z05_HF_REPO_ID: str = "Comfy-Org/Flux-2-Klein-4B"
def _resolve_smart_model_dir() -> str:
    env_dir = os.getenv("PS2N_LOCAL_GGUF_DIR", "").strip()
    if env_dir:
        return env_dir
    local_wsl = Path("/home/braderdin/X-HF-model-gguf")
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        gh_cache_dir = Path.home() / ".cache" / "flux2-multimodal" / "X-HF-model-gguf"
        gh_cache_dir.mkdir(parents=True, exist_ok=True)
        return str(gh_cache_dir)
    if local_wsl.exists():
        return str(local_wsl)
    fallback_cache = Path.home() / ".cache" / "flux2-multimodal" / "X-HF-model-gguf"
    fallback_cache.mkdir(parents=True, exist_ok=True)
    return str(fallback_cache)

DEFAULT_LOCAL_GGUF_DIR: str = _resolve_smart_model_dir()

Z05_VAE_TILING: bool = True
Z05_I2I_REF_MAX_DIM: int = 768
Z05_PROCESS_TIMEOUT_SEC: int = int(os.getenv("PS2MM_SD_TIMEOUT_SEC", "900"))


# [PENANDA FUNGSI: Z05_03_PENGESAN_VAE_DAN_BINARI_SD_CLI]
def resolve_z05_vae() -> Tuple[str, bool, float]:
    """Mengesan fail flux2-vae.safetensors dan mengesahkan saiz fail tempatan."""
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    target = local_dir / Z05_VAE_FILENAME
    if target.exists() and target.stat().st_size > 100 * 1024 * 1024:
        size_mb = round(target.stat().st_size / (1024.0 * 1024.0), 2)
        return str(target), True, size_mb
    return str(target), False, 0.0


def find_sd_cli_binary() -> Optional[str]:
    """Mencari binari `sd-cli` (stable-diffusion.cpp) dalam ENV, projek, atau PATH sistem."""
    env_bin = os.getenv("PS2MM_SD_CLI_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    candidates = [
        local_dir / "sd-cli",
        Path("/home/braderdin/X-HF-model-gguf/sd-cli"),
        _PROJECT_ROOT / "stable-diffusion.cpp" / "build" / "bin" / "sd-cli",
        Path("/usr/local/bin/sd-cli"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)

    which_bin = shutil.which("sd-cli")
    return which_bin if which_bin else None


# [PENANDA FUNGSI: Z05_04_PRAPEMPROSESAN_I2I_DAN_PENYELARASAN_1080X1920]
def prepare_i2i_reference_image(
    source_image: Union[str, Path],
    work_dir: Path,
    max_dim: int = Z05_I2I_REF_MAX_DIM,
) -> Path:
    """
    Mengecilkan gambar rujukan I2I kepada maksimum 768px (gandaan 16) sebelum
    disuap ke VAE supaya penggunaan RAM tidak melonjak.
    """
    src_p = Path(source_image)
    if not src_p.exists():
        raise FileNotFoundError(f"Gambar rujukan I2I tidak ditemui: {src_p}")

    work_dir.mkdir(parents=True, exist_ok=True)
    out_ref = work_dir / f"z05_ref_{int(time.time() * 1000)}.png"

    with Image.open(src_p) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        nw = max(256, (rgb.width // 16) * 16)
        nh = max(256, (rgb.height // 16) * 16)
        if (nw, nh) != (rgb.width, rgb.height):
            rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
        rgb.save(out_ref, format="PNG")

    return out_ref


def finalize_hd_png_output(
    image_path: Path,
    target_size: Optional[Tuple[int, int]] = (1080, 1920),
) -> Tuple[str, float]:
    """
    Menskalakan hasil 4x upscale kepada resolusi tepat Full HD (contoh: 1080x1920)
    dan menyimpan PNG dengan mampatan optimum (compress_level=9) supaya saiz fail
    kekal sekitar 1.5MB - 2.5MB dengan garisan kartun tajam.
    """
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        if target_size is not None and rgb.size != target_size:
            rgb = rgb.resize(target_size, Image.Resampling.LANCZOS)
        rgb.save(image_path, format="PNG", optimize=True, compress_level=9)
        final_dim = f"{rgb.width}x{rgb.height}"
    final_kb = round(image_path.stat().st_size / 1024.0, 2)
    return final_dim, final_kb


# [PENANDA FUNGSI: Z05_05_KELAS_PIPELINE_VAE_LORA_2STEP_1080P_BATCH]
class FluxVAEPipelineEngine:
    """
    Modul Z05 yang menggabungkan Z03 (Text Encoder) + Z04 (Denoiser) + Z05 (VAE)
    + Z06 (LoRA) + Z07 (4x Anime Upscaler) dengan sokongan Mod Sesi Berkelompok
    (Batch Session) untuk penghasilan slide video serta rekod timestamp setiap proses.
    """

    def __init__(self) -> None:
        self.vae_path, self.is_ready, self.size_mb = resolve_z05_vae()

    def refresh(self) -> None:
        self.vae_path, self.is_ready, self.size_mb = resolve_z05_vae()
        z03_text_encoder.refresh()
        z04_diffusion_model.refresh()

    def build_vae_cli_args(self) -> List[str]:
        self.refresh()
        if not self.is_ready:
            raise FileNotFoundError(f"Fail VAE tidak ditemui: {self.vae_path}")
        args = ["--vae", self.vae_path]
        if Z05_VAE_TILING:
            args.append("--vae-tiling")
        return args

    def get_settings_summary(self) -> Dict[str, Any]:
        self.refresh()
        sd_bin = find_sd_cli_binary()
        return {
            "module": "Z05_flux_vae_pipeline",
            "component": "VAE + Unified T2I/I2I/LoRA/Upscale Batch Runner",
            "vae_file": Z05_VAE_FILENAME,
            "hf_repo_id": Z05_HF_REPO_ID,
            "vae_path": self.vae_path,
            "vae_ready_on_disk": self.is_ready,
            "vae_size_mb": self.size_mb,
            "vae_tiling": Z05_VAE_TILING,
            "offload_to_cpu": z04_diffusion_model.get_settings_summary()["offload_to_cpu"],
            "default_resolution": "448x768 (VERTICAL_448_768)",
            "i2i_ref_max_dim": Z05_I2I_REF_MAX_DIM,
            "sd_cli_binary": sd_bin or "NOT_INSTALLED_YET",
            "all_core_models_ready": bool(
                z03_text_encoder.is_ready and z04_diffusion_model.is_ready and self.is_ready
            ),
            "z06_all_4_loras_ready": z06_lora_manager.get_settings_summary()["all_4_loras_ready"],
            "z07_all_2_upscalers_ready": z07_upscaler_engine.get_settings_summary()["all_2_upscalers_ready"],
            "batch_session_supported": True,
            "exp_dir": str(EXP_DIR),
        }

    def _execute_sd_cli_single(
        self,
        *,
        mode_label: str,
        prompt: str,
        output_path: Union[str, Path],
        reference_image: Optional[Union[str, Path]] = None,
        preset: str = "VERTICAL_448_768",
        width: Optional[int] = None,
        height: Optional[int] = None,
        seed: int = -1,
        lora_keys: Optional[List[str]] = None,
        lora_weights: Optional[Dict[str, float]] = None,
        include_lora_hints: bool = False,
        i2i_ref_max_dim: Optional[int] = None,
        enable_upscale_4x: bool = False,
        upscale_profile: str = "PTH_ANIME_4X",
        final_target_size: Optional[Tuple[int, int]] = (1080, 1920),
    ) -> Dict[str, Any]:
        sd_bin = find_sd_cli_binary()
        if not sd_bin:
            return {
                "ok": False,
                "mode": mode_label,
                "error": "Binari `sd-cli` (stable-diffusion.cpp) belum ditemui di sistem.",
            }

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        temp_ref: Optional[Path] = None
        ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            final_prompt, injected_tags = z06_lora_manager.inject_lora_tags(
                prompt=prompt,
                active_keys=lora_keys,
                weight_overrides=lora_weights,
                include_trigger_hints=include_lora_hints,
            )

            diff_args, diff_meta = z04_diffusion_model.build_cli_args(
                preset=preset,
                width=width,
                height=height,
                seed=seed,
            )

            cmd: List[str] = [sd_bin]
            cmd.extend(diff_args)
            cmd.extend(z03_text_encoder.build_cli_args(prompt=final_prompt))
            cmd.extend(self.build_vae_cli_args())
            cmd.extend(z06_lora_manager.build_cli_dir_args(active_keys=lora_keys))

            upscale_meta: Dict[str, Any] = {"enabled": False}
            up_args: List[str] = []
            if enable_upscale_4x:
                up_args, up_info = z07_upscaler_engine.build_cli_args(profile_key=upscale_profile, repeats=1)
                upscale_meta = {"enabled": True, **up_info}

            if reference_image is not None:
                eff_ref_dim = (
                    int(i2i_ref_max_dim)
                    if i2i_ref_max_dim is not None
                    else max(int(diff_meta["width"]), int(diff_meta["height"]))
                )
                temp_ref = prepare_i2i_reference_image(
                    reference_image,
                    work_dir=EXP_DIR / "_tmp_ref",
                    max_dim=eff_ref_dim,
                )
                cmd.extend(["-r", str(temp_ref)])

            # Jika upscale 4x aktif, simpan hasil asas 448x768 ke fail sementara dahulu
            base_out_p = (
                out_p.parent / f".tmp_base_{out_p.name}"
                if enable_upscale_4x
                else out_p
            )
            cmd.extend(["-o", str(base_out_p)])

            gc.collect()
            t0 = time.perf_counter()
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=Z05_PROCESS_TIMEOUT_SEC,
                check=False,
            )
            gen_sec = round(time.perf_counter() - t0, 2)

            if proc.returncode != 0 or not base_out_p.exists():
                ts_fail = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                return {
                    "ok": False,
                    "mode": mode_label,
                    "timestamp_start": ts_start,
                    "timestamp_end": ts_fail,
                    "returncode": proc.returncode,
                    "elapsed_sec": gen_sec,
                    "stderr_tail": (proc.stderr or "")[-600:],
                }

            # Langkah 2 (Berasingan): Jalankan sd-cli -M upscale selepas RAM FLUX dibebaskan
            upscale_sec = 0.0
            if enable_upscale_4x:
                gc.collect()
                t_up = time.perf_counter()
                up_cmd: List[str] = [
                    sd_bin,
                    "-M",
                    "upscale",
                    "-i",
                    str(base_out_p),
                    "-o",
                    str(out_p),
                    "--threads",
                    str(diff_meta["threads"]),
                ]
                up_cmd.extend(up_args)
                up_proc = subprocess.run(
                    up_cmd,
                    capture_output=True,
                    text=True,
                    timeout=Z05_PROCESS_TIMEOUT_SEC,
                    check=False,
                )
                upscale_sec = round(time.perf_counter() - t_up, 2)
                try:
                    if base_out_p.exists():
                        base_out_p.unlink()
                except Exception:
                    pass

                if up_proc.returncode != 0 or not out_p.exists():
                    ts_up_fail = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    return {
                        "ok": False,
                        "mode": f"{mode_label}+UPSCALE",
                        "timestamp_start": ts_start,
                        "timestamp_end": ts_up_fail,
                        "returncode": up_proc.returncode,
                        "elapsed_sec": round(gen_sec + upscale_sec, 2),
                        "stderr_tail": (up_proc.stderr or "")[-600:],
                    }
                upscale_meta["upscale_sec"] = upscale_sec

            final_dim = f"{diff_meta['width']}x{diff_meta['height']}"
            if enable_upscale_4x:
                final_dim, final_kb = finalize_hd_png_output(out_p, target_size=final_target_size)
                upscale_meta["final_dimensions"] = final_dim
            else:
                final_kb = round(out_p.stat().st_size / 1024.0, 2)

            total_step_sec = round(gen_sec + upscale_sec, 2)
            ts_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            return {
                "ok": True,
                "mode": mode_label,
                "timestamp_start": ts_start,
                "timestamp_end": ts_end,
                "output_path": str(out_p),
                "output_kb": final_kb,
                "output_mb": round(final_kb / 1024.0, 2),
                "gen_sec": gen_sec,
                "upscale_sec": upscale_sec,
                "elapsed_sec": total_step_sec,
                "base_dimensions": f"{diff_meta['width']}x{diff_meta['height']}",
                "final_dimensions": final_dim,
                "steps": diff_meta["steps"],
                "cfg_scale": diff_meta["cfg_scale"],
                "lora_tags": injected_tags,
                "upscale_4x": upscale_meta,
            }
        finally:
            if temp_ref is not None and temp_ref.exists():
                try:
                    temp_ref.unlink()
                except Exception:
                    pass
            gc.collect()

    def generate_text_to_image(
        self,
        *,
        prompt: str,
        output_path: Union[str, Path],
        preset: str = "VERTICAL_448_768",
        width: Optional[int] = None,
        height: Optional[int] = None,
        seed: int = -1,
        lora_keys: Optional[List[str]] = None,
        lora_weights: Optional[Dict[str, float]] = None,
        include_lora_hints: bool = False,
        enable_upscale_4x: bool = False,
        upscale_profile: str = "PTH_ANIME_4X",
        final_target_size: Optional[Tuple[int, int]] = (1080, 1920),
    ) -> Dict[str, Any]:
        """Menjana 1 gambar daripada teks (T2I) dengan sokongan LoRA (Z06) & Upscale 4x (Z07)."""
        return self._execute_sd_cli_single(
            mode_label="T2I",
            prompt=prompt,
            output_path=output_path,
            reference_image=None,
            preset=preset,
            width=width,
            height=height,
            seed=seed,
            lora_keys=lora_keys,
            lora_weights=lora_weights,
            include_lora_hints=include_lora_hints,
            enable_upscale_4x=enable_upscale_4x,
            upscale_profile=upscale_profile,
            final_target_size=final_target_size,
        )

    def generate_image_to_image(
        self,
        *,
        reference_image: Union[str, Path],
        prompt: str,
        output_path: Union[str, Path],
        preset: str = "VERTICAL_448_768",
        width: Optional[int] = None,
        height: Optional[int] = None,
        seed: int = -1,
        lora_keys: Optional[List[str]] = None,
        lora_weights: Optional[Dict[str, float]] = None,
        include_lora_hints: bool = False,
        i2i_ref_max_dim: Optional[int] = None,
        enable_upscale_4x: bool = False,
        upscale_profile: str = "PTH_ANIME_4X",
        final_target_size: Optional[Tuple[int, int]] = (1080, 1920),
    ) -> Dict[str, Any]:
        """Menyunting 1 gambar rujukan (I2I) dengan sokongan LoRA (Z06) & Upscale 4x (Z07)."""
        return self._execute_sd_cli_single(
            mode_label="I2I",
            prompt=prompt,
            output_path=output_path,
            reference_image=reference_image,
            preset=preset,
            width=width,
            height=height,
            seed=seed,
            lora_keys=lora_keys,
            lora_weights=lora_weights,
            include_lora_hints=include_lora_hints,
            i2i_ref_max_dim=i2i_ref_max_dim,
            enable_upscale_4x=enable_upscale_4x,
            upscale_profile=upscale_profile,
            final_target_size=final_target_size,
        )

    def generate_batch_story_session(
        self,
        *,
        frames_spec: List[Dict[str, Any]],
        output_dir: Union[str, Path],
        preset: str = "VERTICAL_448_768",
        base_seed: int = 20261212,
        t2i_lora_keys: Optional[List[str]] = None,
        i2i_lora_keys: Optional[List[str]] = None,
        lora_weights: Optional[Dict[str, float]] = None,
        include_lora_hints: bool = True,
        i2i_ref_max_dim: Optional[int] = None,
        enable_upscale_4x: bool = True,
        upscale_profile: str = "PTH_ANIME_4X",
        final_target_size: Optional[Tuple[int, int]] = (1080, 1920),
        on_frame_done: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Mod Sesi Berkelompok (Batch Session) untuk penghasilan slide video penceritaan:
        - Bingkai 1 dijalankan sebagai T2I (watak induk + gaya animasi).
        - Bingkai 2..N diikat secara automatik kepada Bingkai 1 (I2I) berserta LoRA
          konsistensi watak dan pembesar gambar HD 4x (448x768 -> 1792x3072).
        - Merekod timestamp mula, tamat, dan tempoh bagi setiap bingkai serta keseluruhan sesi.
        """
        out_root = Path(output_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        batch_ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        t_batch_0 = time.perf_counter()

        results: List[Dict[str, Any]] = []
        anchor_path: Optional[Path] = None

        for idx, item in enumerate(frames_spec, 1):
            fname = str(item.get("filename") or f"slide_{idx:02d}.png")
            prompt_txt = str(item.get("prompt") or "").strip()
            out_file = out_root / fname
            raw_seed = item.get("seed")
            frame_seed = int(raw_seed) if raw_seed is not None else (base_seed + idx)

            if idx == 1:
                res = self.generate_text_to_image(
                    prompt=prompt_txt,
                    output_path=out_file,
                    preset=preset,
                    seed=frame_seed,
                    lora_keys=t2i_lora_keys,
                    lora_weights=lora_weights,
                    include_lora_hints=include_lora_hints,
                    enable_upscale_4x=enable_upscale_4x,
                    upscale_profile=upscale_profile,
                    final_target_size=final_target_size,
                )
                if res.get("ok"):
                    anchor_path = out_file
            else:
                if anchor_path is None or not anchor_path.exists():
                    res = {
                        "ok": False,
                        "mode": "I2I",
                        "error": "Gambar rujukan induk (Bingkai 1) tiada untuk sambungan sesi.",
                    }
                else:
                    res = self.generate_image_to_image(
                        reference_image=anchor_path,
                        prompt=prompt_txt,
                        output_path=out_file,
                        preset=preset,
                        seed=frame_seed,
                        lora_keys=i2i_lora_keys,
                        lora_weights=lora_weights,
                        include_lora_hints=include_lora_hints,
                        i2i_ref_max_dim=i2i_ref_max_dim,
                        enable_upscale_4x=enable_upscale_4x,
                        upscale_profile=upscale_profile,
                        final_target_size=final_target_size,
                    )

            res["frame"] = idx
            res["filename"] = fname
            res["prompt"] = prompt_txt
            results.append(res)

            if callable(on_frame_done):
                on_frame_done(res)

            if not res.get("ok"):
                break

        batch_elapsed = round(time.perf_counter() - t_batch_0, 2)
        batch_ts_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return {
            "ok": all(r.get("ok") for r in results) and len(results) == len(frames_spec),
            "batch_timestamp_start": batch_ts_start,
            "batch_timestamp_end": batch_ts_end,
            "batch_total_sec": batch_elapsed,
            "total_frames_requested": len(frames_spec),
            "total_frames_completed": sum(1 for r in results if r.get("ok")),
            "frames": results,
        }


# [PENANDA FUNGSI: Z05_06_SINGLETON_DAN_CLI_DRYRUN]
z05_vae_pipeline = FluxVAEPipelineEngine()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z05: VAE & Pipeline T2I/I2I/LoRA/Upscale FLUX.2-klein")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan Z05 & semua modul sokongan.")
    args = parser.parse_args()
    print(json.dumps(z05_vae_pipeline.get_settings_summary(), indent=2, ensure_ascii=False))
