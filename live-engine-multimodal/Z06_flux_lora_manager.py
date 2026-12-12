#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL PENGURUS LORA FLUX.2-KLEIN-4B (Z06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z06_flux_lora_manager.py
# MODEL : 4 Fail LoRA (.safetensors) di /home/braderdin/X-HF-model-gguf/
# ==============================================================================

# [PENANDA FUNGSI: Z06_01_AUTO_VENV_DAN_IMPORT]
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
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

MULTIMODAL_DIR = _THIS_FILE.parent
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

# [PENANDA FUNGSI: Z06_02_DAFTAR_4_MODEL_LORA_FLUX2_KLEIN]
Z06_LORA_CATALOG: Dict[str, Dict[str, Any]] = {
    "COMIC": {
        "filename": "itslenoid__flux2-klein-4b__comic-illustration-lora.safetensors",
        "repo_id": "itslenoid/flux2-klein-4b-comic-lora",
        "purpose": "Gaya ilustrasi komik & animasi 2D dengan garisan dakwat jelas",
        "default_weight": 0.85,
        "trigger_hint": "comic book illustration style, clean bold ink lineart, cel-shaded vibrant colors",
    },
    "PIXELART": {
        "filename": "adirik__flux2-klein-4B__pixelart_lora.safetensors",
        "repo_id": "adirik/pixel-art-lora-flux.2-klein-4B",
        "purpose": "Gaya seni piksel retro klasik 16-bit/32-bit",
        "default_weight": 0.85,
        "trigger_hint": "detailed retro pixel art style, crisp pixel edges",
    },
    "CONSISTENCY": {
        "filename": "xocialize__f2k_4B_consist_20260314.safetensors",
        "repo_id": "xocialize/consistence-edit-FLUX.2-klein-4B-lora",
        "purpose": "Mengekalkan identiti watak & pakaian merentas babak I2I",
        "default_weight": 0.80,
        "trigger_hint": "consistent character identity and outfit from reference",
    },
    "POSE": {
        "filename": "xocialize__refcontrol-pose-klein-4b.safetensors",
        "repo_id": "xocialize/refcontrol-FLUX.2-klein-4B-pose-lora",
        "purpose": "Kawalan perubahan pose & sudut kamera dalam mod I2I",
        "default_weight": 0.75,
        "trigger_hint": "dynamic natural pose variation",
    },
}


# [PENANDA FUNGSI: Z06_03_PENGESAN_LORA_DAN_SUNTIKAN_TAG_PROMPT]
def get_lora_dir() -> Path:
    return Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))


def inspect_lora_entry(lora_key: str) -> Dict[str, Any]:
    key = (lora_key or "").strip().upper()
    if key not in Z06_LORA_CATALOG:
        raise KeyError(f"Kunci LoRA tidak dikenali: '{lora_key}'. Pilihan sah: {list(Z06_LORA_CATALOG.keys())}")

    spec = Z06_LORA_CATALOG[key]
    lora_path = get_lora_dir() / spec["filename"]
    is_ready = lora_path.exists() and lora_path.stat().st_size > 1024 * 1024
    size_mb = round(lora_path.stat().st_size / (1024.0 * 1024.0), 2) if is_ready else 0.0

    return {
        "key": key,
        "filename": spec["filename"],
        "lora_tag_name": lora_path.stem,
        "repo_id": spec["repo_id"],
        "purpose": spec["purpose"],
        "default_weight": float(spec["default_weight"]),
        "trigger_hint": spec["trigger_hint"],
        "full_path": str(lora_path),
        "is_ready_on_disk": is_ready,
        "file_size_mb": size_mb,
    }


# [PENANDA FUNGSI: Z06_04_KELAS_PENGURUS_LORA_FLUX]
class FluxLoRAManagerModule:
    """Modul Z06 untuk mengurus 4 model LoRA FLUX.2-klein-4B bagi sd-cli."""

    def get_all_status(self) -> Dict[str, Dict[str, Any]]:
        return {k: inspect_lora_entry(k) for k in Z06_LORA_CATALOG}

    def build_cli_dir_args(self, active_keys: Optional[Sequence[str]] = None) -> List[str]:
        """Menghasilkan bendera `--lora-model-dir` jika sekurang-kurangnya 1 LoRA diaktifkan."""
        keys = [k.strip().upper() for k in (active_keys or []) if k and k.strip()]
        if not keys:
            return []
        for k in keys:
            info = inspect_lora_entry(k)
            if not info["is_ready_on_disk"]:
                raise FileNotFoundError(f"Fail LoRA [{k}] tidak ditemui di cakera: {info['full_path']}")
        return ["--lora-model-dir", str(get_lora_dir())]

    def inject_lora_tags(
        self,
        prompt: str,
        active_keys: Optional[Sequence[str]] = None,
        weight_overrides: Optional[Dict[str, float]] = None,
        include_trigger_hints: bool = False,
    ) -> Tuple[str, List[str]]:
        """Menyuntik tag `<lora:nama_fail:berat>` yang sah untuk sd-cli ke dalam prompt."""
        clean_prompt = re.sub(r"\s+", " ", (prompt or "").strip())
        keys = [k.strip().upper() for k in (active_keys or []) if k and k.strip()]
        if not keys:
            return clean_prompt, []

        overrides = {k.strip().upper(): float(v) for k, v in (weight_overrides or {}).items()}
        tags: List[str] = []
        hints: List[str] = []

        for k in keys:
            info = inspect_lora_entry(k)
            if not info["is_ready_on_disk"]:
                raise FileNotFoundError(f"Fail LoRA [{k}] tidak ditemui: {info['full_path']}")
            w = overrides.get(k, info["default_weight"])
            tags.append(f"<lora:{info['lora_tag_name']}:{w:.2f}>")
            if include_trigger_hints and info["trigger_hint"]:
                hints.append(str(info["trigger_hint"]))

        prefix = ", ".join(hints) + ", " if hints else ""
        suffix = " " + " ".join(tags)
        final_prompt = f"{prefix}{clean_prompt}{suffix}".strip()
        return final_prompt, tags

    def get_settings_summary(self) -> Dict[str, Any]:
        statuses = self.get_all_status()
        all_ready = all(item["is_ready_on_disk"] for item in statuses.values())
        return {
            "module": "Z06_flux_lora_manager",
            "component": "LoRA Style & Consistency Adapter Manager (4 Models)",
            "lora_model_dir": str(get_lora_dir()),
            "all_4_loras_ready": all_ready,
            "loras": statuses,
        }


# [PENANDA FUNGSI: Z06_05_SINGLETON_DAN_CLI_DRYRUN]
z06_lora_manager = FluxLoRAManagerModule()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z06: Pengurus 4 Model LoRA FLUX.2-klein-4B")
    parser.add_argument("--dry-run", action="store_true", help="Papar status kesemua 4 fail LoRA.")
    args = parser.parse_args()
    print(json.dumps(z06_lora_manager.get_settings_summary(), indent=2, ensure_ascii=False))
