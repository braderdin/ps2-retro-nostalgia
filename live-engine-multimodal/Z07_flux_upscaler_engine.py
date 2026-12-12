#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL UPSCALER 4X ANIME/KARTUN (Z07)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z07_flux_upscaler_engine.py
# MODEL : ximso__RealESRGAN_x4plus_anime_6B.pth &
#         hlky__RealESRGAN_x4plus_anime_6B__diffusion_pytorch_model.safetensors
# FUNGSI: Membesarkan gambar 4x ganda (contoh: 448x768 -> 1792x3072) untuk
#         kualiti HD video slide media sosial menggunakan CPU + RAM.
# ==============================================================================

# [PENANDA FUNGSI: Z07_01_AUTO_VENV_DAN_IMPORT]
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
from typing import Any, Dict, List, Tuple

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

# [PENANDA FUNGSI: Z07_02_DAFTAR_2_MODEL_UPSCALER_ANIME]
Z07_UPSCALER_CATALOG: Dict[str, Dict[str, Any]] = {
    "PTH_ANIME_4X": {
        "filename": "ximso__RealESRGAN_x4plus_anime_6B.pth",
        "repo_id": "ximso/RealESRGAN_x4plus_anime_6B",
        "format": "PyTorch Checkpoint (.pth) — Utama untuk sd-cli",
        "scale_factor": 4,
    },
    "SAFETENSORS_ANIME_4X": {
        "filename": "hlky__RealESRGAN_x4plus_anime_6B__diffusion_pytorch_model.safetensors",
        "repo_id": "hlky/RealESRGAN_x4plus_anime_6B",
        "format": "Safetensors (.safetensors) — Sandaran",
        "scale_factor": 4,
    },
}

Z07_DEFAULT_PROFILE: str = "PTH_ANIME_4X"


# [PENANDA FUNGSI: Z07_03_PENGESAN_FAIL_DAN_BINA_ARGUMEN_UPSCALE]
def get_upscaler_dir() -> Path:
    return Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))


def inspect_upscaler_entry(profile_key: str = Z07_DEFAULT_PROFILE) -> Dict[str, Any]:
    key = (profile_key or Z07_DEFAULT_PROFILE).strip().upper()
    if key not in Z07_UPSCALER_CATALOG:
        raise KeyError(f"Profil upscaler tidak sah: '{profile_key}'. Pilihan: {list(Z07_UPSCALER_CATALOG.keys())}")

    spec = Z07_UPSCALER_CATALOG[key]
    model_path = get_upscaler_dir() / spec["filename"]
    is_ready = model_path.exists() and model_path.stat().st_size > 1024 * 1024
    size_mb = round(model_path.stat().st_size / (1024.0 * 1024.0), 2) if is_ready else 0.0

    return {
        "key": key,
        "filename": spec["filename"],
        "repo_id": spec["repo_id"],
        "format": spec["format"],
        "scale_factor": int(spec["scale_factor"]),
        "full_path": str(model_path),
        "is_ready_on_disk": is_ready,
        "file_size_mb": size_mb,
    }


# [PENANDA FUNGSI: Z07_04_KELAS_PENGURUS_UPSCALER_ANIME]
class FluxAnimeUpscalerModule:
    """Modul Z07 untuk pengurusan 2 model RealESRGAN_x4plus_anime_6B (4x Super-Resolution)."""

    def get_all_status(self) -> Dict[str, Dict[str, Any]]:
        return {k: inspect_upscaler_entry(k) for k in Z07_UPSCALER_CATALOG}

    def build_cli_args(
        self,
        profile_key: str = Z07_DEFAULT_PROFILE,
        repeats: int = 1,
    ) -> Tuple[List[str], Dict[str, Any]]:
        """Menghasilkan bendera `--upscale-model` untuk sd-cli."""
        info = inspect_upscaler_entry(profile_key)
        if not info["is_ready_on_disk"]:
            # Cuba jatuh balik ke profil kedua jika profil utama tiada
            fallback_key = "SAFETENSORS_ANIME_4X" if info["key"] == "PTH_ANIME_4X" else "PTH_ANIME_4X"
            fb_info = inspect_upscaler_entry(fallback_key)
            if fb_info["is_ready_on_disk"]:
                info = fb_info
            else:
                raise FileNotFoundError(f"Tiada fail upscaler RealESRGAN ditemui di {get_upscaler_dir()}")

        rep = max(1, min(2, int(repeats)))
        args = ["--upscale-model", info["full_path"], "--upscale-repeats", str(rep)]
        return args, {
            "upscaler_key": info["key"],
            "upscaler_file": info["filename"],
            "scale_factor": info["scale_factor"] ** rep,
            "repeats": rep,
        }

    def get_settings_summary(self) -> Dict[str, Any]:
        statuses = self.get_all_status()
        all_ready = all(item["is_ready_on_disk"] for item in statuses.values())
        return {
            "module": "Z07_flux_upscaler_engine",
            "component": "RealESRGAN_x4plus_anime_6B (4x Cartoon/Anime Super-Resolution)",
            "default_profile": Z07_DEFAULT_PROFILE,
            "all_2_upscalers_ready": all_ready,
            "example_448x768_output": "1792x3072 (4x HD)",
            "upscalers": statuses,
        }


# [PENANDA FUNGSI: Z07_05_SINGLETON_DAN_CLI_DRYRUN]
z07_upscaler_engine = FluxAnimeUpscalerModule()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z07: Pengurus Upscaler 4x RealESRGAN Anime")
    parser.add_argument("--dry-run", action="store_true", help="Papar status kedua-dua fail upscaler.")
    args = parser.parse_args()
    print(json.dumps(z07_upscaler_engine.get_settings_summary(), indent=2, ensure_ascii=False))
