#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL TEXT ENCODER FLUX.2-KLEIN (Z03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z03_flux_text_encoder.py
# MODEL : Qwen3-4B-Q4_K_M.gguf (Text Encoder untuk FLUX.2-klein-4B)
# ==============================================================================

# [PENANDA FUNGSI: Z03_01_AUTO_VENV_DAN_IMPORT]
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
from typing import Any, Dict, List, Tuple

MULTIMODAL_DIR = _THIS_FILE.parent
PROMPTS_DIR = MULTIMODAL_DIR / "prompts"
EXP_DIR = MULTIMODAL_DIR / "exp"

# [PENANDA FUNGSI: Z03_02_TETAPAN_TEXT_ENCODER_QWEN3_4B_1750_CHARS]
Z03_MODEL_FILENAME: str = "Qwen3-4B-Q4_K_M.gguf"
Z03_HF_REPO_ID: str = "unsloth/Qwen3-4B-GGUF"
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
Z03_MAX_PROMPT_CHARS: int = 1750


# [PENANDA FUNGSI: Z03_03_PENGESAN_FAIL_DAN_PENYEDIA_PROMPT]
def resolve_z03_text_encoder() -> Tuple[str, bool, float]:
    """Mengesan fail Qwen3-4B-Q4_K_M.gguf dan mengesahkan saiz fail tempatan."""
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    target = local_dir / Z03_MODEL_FILENAME
    if target.exists() and target.stat().st_size > 500 * 1024 * 1024:
        size_mb = round(target.stat().st_size / (1024.0 * 1024.0), 2)
        return str(target), True, size_mb
    return str(target), False, 0.0


def sanitize_diffusion_prompt(raw_prompt: str) -> str:
    """Membersihkan tanda petik luar & aksara kawalan supaya prompt panjang tepat untuk Qwen3-4B."""
    cleaned = re.sub(r"\s+", " ", (raw_prompt or "").strip())
    while len(cleaned) >= 2 and cleaned[0] in ('"', "'", "“") and cleaned[-1] in ('"', "'", "”"):
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.lstrip('"').lstrip("'").strip()
    if len(cleaned) > Z03_MAX_PROMPT_CHARS:
        cleaned = cleaned[:Z03_MAX_PROMPT_CHARS].rsplit(" ", 1)[0].strip()
    return cleaned


# [PENANDA FUNGSI: Z03_04_KELAS_PENGURUS_TEXT_ENCODER]
class FluxTextEncoderModule:
    """Modul Z03 untuk pengurusan komponen Text Encoder Qwen3-4B-Q4_K_M.gguf."""

    def __init__(self) -> None:
        self.model_path, self.is_ready, self.size_mb = resolve_z03_text_encoder()

    def refresh(self) -> None:
        self.model_path, self.is_ready, self.size_mb = resolve_z03_text_encoder()

    def build_cli_args(self, prompt: str) -> List[str]:
        self.refresh()
        if not self.is_ready:
            raise FileNotFoundError(f"Fail Text Encoder tidak ditemui: {self.model_path}")
        clean_p = sanitize_diffusion_prompt(prompt)
        if not clean_p:
            raise ValueError("Prompt penjanaan gambar tidak boleh kosong.")
        return ["--llm", self.model_path, "-p", clean_p]

    def get_settings_summary(self) -> Dict[str, Any]:
        self.refresh()
        return {
            "module": "Z03_flux_text_encoder",
            "component": "Text Encoder (Conditioning)",
            "model_file": Z03_MODEL_FILENAME,
            "hf_repo_id": Z03_HF_REPO_ID,
            "model_path": self.model_path,
            "is_ready_on_disk": self.is_ready,
            "file_size_mb": self.size_mb,
            "max_prompt_chars": Z03_MAX_PROMPT_CHARS,
            "negative_prompt_used": False,
        }


# [PENANDA FUNGSI: Z03_05_SINGLETON_DAN_CLI_DRYRUN]
z03_text_encoder = FluxTextEncoderModule()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z03: Text Encoder Qwen3-4B untuk FLUX.2-klein")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan Z03.")
    args = parser.parse_args()
    print(json.dumps(z03_text_encoder.get_settings_summary(), indent=2, ensure_ascii=False))
