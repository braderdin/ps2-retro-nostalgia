#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL DIFFUSION DENOISER FLUX.2-KLEIN (Z04)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z04_flux_diffusion_model.py
# MODEL : flux-2-klein-4b-Q4_K_M.gguf (4-Step Distilled Rectified Flow Denoiser)
# ==============================================================================

# [PENANDA FUNGSI: Z04_01_AUTO_VENV_DAN_IMPORT]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import json
import random
from typing import Any, Dict, List, Optional, Tuple

MULTIMODAL_DIR = _THIS_FILE.parent

# [PENANDA FUNGSI: Z04_02_TETAPAN_DISTILLED_4_STEPS_CPU_DIRECT_448X768]
Z04_MODEL_FILENAME: str = "flux-2-klein-4b-Q4_K_M.gguf"
Z04_HF_REPO_ID: str = "unsloth/FLUX.2-klein-4B-GGUF"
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

# Kunci penalaan distilled FLUX.2-klein-4B (tanpa --offload-to-cpu untuk kelajuan CPU+RAM penuh)
Z04_FIXED_STEPS: int = 4
Z04_FIXED_CFG_SCALE: float = 1.0
Z04_SAMPLER: str = "euler"
Z04_SCHEDULER: str = "simple"
Z04_CPU_THREADS: int = int(os.getenv("PS2MM_SD_THREADS", str(min(6, max(4, os.cpu_count() or 4)))))
Z04_OFFLOAD_TO_CPU: bool = False
Z04_DIFFUSION_FA: bool = True

Z04_RESOLUTION_PRESETS: Dict[str, Tuple[int, int]] = {
    "VERTICAL_272_480": (272, 480),
    "VERTICAL_320_576": (320, 576),
    "VERTICAL_448_768": (448, 768),
    "VERTICAL_384_640": (384, 640),
    "DRAFT_512": (512, 512),
    "STD_768": (768, 768),
    "PORTRAIT_4_5": (640, 800),
    "LANDSCAPE_4_3": (832, 624),
    "HIGH_1024": (1024, 1024),
}


# [PENANDA FUNGSI: Z04_03_PENGESAN_MODEL_DENOISER]
def resolve_z04_diffusion_model() -> Tuple[str, bool, float]:
    """Mengesan fail flux-2-klein-4b-Q4_K_M.gguf dan mengesahkan saiz fail tempatan."""
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    target = local_dir / Z04_MODEL_FILENAME
    if target.exists() and target.stat().st_size > 500 * 1024 * 1024:
        size_mb = round(target.stat().st_size / (1024.0 * 1024.0), 2)
        return str(target), True, size_mb
    return str(target), False, 0.0


# [PENANDA FUNGSI: Z04_04_KELAS_PENGURUS_DIFFUSION_MODEL]
class FluxDiffusionDenoiserModule:
    """Modul Z04 untuk pengurusan model penyahhingar flux-2-klein-4b-Q4_K_M.gguf."""

    def __init__(self) -> None:
        self.model_path, self.is_ready, self.size_mb = resolve_z04_diffusion_model()

    def refresh(self) -> None:
        self.model_path, self.is_ready, self.size_mb = resolve_z04_diffusion_model()

    def resolve_dimensions(
        self,
        preset: str = "VERTICAL_448_768",
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> Tuple[int, int]:
        if width is not None and height is not None:
            # Pastikan gandaan 16 untuk keserasian seni bina FLUX
            w = max(256, (int(width) // 16) * 16)
            h = max(256, (int(height) // 16) * 16)
            return w, h
        key = (preset or "STD_768").strip().upper()
        return Z04_RESOLUTION_PRESETS.get(key, Z04_RESOLUTION_PRESETS["VERTICAL_448_768"])

    def build_cli_args(
        self,
        *,
        preset: str = "VERTICAL_448_768",
        width: Optional[int] = None,
        height: Optional[int] = None,
        seed: int = -1,
    ) -> Tuple[List[str], Dict[str, Any]]:
        self.refresh()
        if not self.is_ready:
            raise FileNotFoundError(f"Fail Diffusion Model tidak ditemui: {self.model_path}")

        w, h = self.resolve_dimensions(preset=preset, width=width, height=height)
        active_seed = int(seed) if int(seed) >= 0 else random.randint(1, 2_147_483_646)

        args: List[str] = [
            "--diffusion-model",
            self.model_path,
            "--steps",
            str(Z04_FIXED_STEPS),
            "--cfg-scale",
            str(Z04_FIXED_CFG_SCALE),
            "--sampling-method",
            Z04_SAMPLER,
            "--scheduler",
            Z04_SCHEDULER,
            "-W",
            str(w),
            "-H",
            str(h),
            "--seed",
            str(active_seed),
            "--threads",
            str(Z04_CPU_THREADS),
        ]
        if Z04_OFFLOAD_TO_CPU:
            args.append("--offload-to-cpu")
        if Z04_DIFFUSION_FA:
            args.append("--diffusion-fa")

        meta = {
            "width": w,
            "height": h,
            "steps": Z04_FIXED_STEPS,
            "cfg_scale": Z04_FIXED_CFG_SCALE,
            "sampler": Z04_SAMPLER,
            "scheduler": Z04_SCHEDULER,
            "seed": active_seed,
            "threads": Z04_CPU_THREADS,
        }
        return args, meta

    def get_settings_summary(self) -> Dict[str, Any]:
        self.refresh()
        return {
            "module": "Z04_flux_diffusion_model",
            "component": "Diffusion Denoiser (Rectified Flow 4B)",
            "model_file": Z04_MODEL_FILENAME,
            "hf_repo_id": Z04_HF_REPO_ID,
            "model_path": self.model_path,
            "is_ready_on_disk": self.is_ready,
            "file_size_mb": self.size_mb,
            "fixed_steps": Z04_FIXED_STEPS,
            "fixed_cfg_scale": Z04_FIXED_CFG_SCALE,
            "sampler": Z04_SAMPLER,
            "scheduler": Z04_SCHEDULER,
            "cpu_threads": Z04_CPU_THREADS,
            "offload_to_cpu": Z04_OFFLOAD_TO_CPU,
            "diffusion_flash_attn": Z04_DIFFUSION_FA,
            "resolution_presets": {k: f"{v[0]}x{v[1]}" for k, v in Z04_RESOLUTION_PRESETS.items()},
        }


# [PENANDA FUNGSI: Z04_05_SINGLETON_DAN_CLI_DRYRUN]
z04_diffusion_model = FluxDiffusionDenoiserModule()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z04: Diffusion Model FLUX.2-klein-4B")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan Z04.")
    args = parser.parse_args()
    print(json.dumps(z04_diffusion_model.get_settings_summary(), indent=2, ensure_ascii=False))
