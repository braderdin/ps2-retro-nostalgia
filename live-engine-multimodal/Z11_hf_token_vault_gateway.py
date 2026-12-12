#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - GERBANG TOKEN & API HF VAULT / SPACE (Z11)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z11_hf_token_vault_gateway.py
# FUNGSI: Menguruskan pembacaan HF_TOKEN (.env.local / GitHub Secrets), katalog
#         5 model terpilih di braderdin007/chibi-models-vault, serta panggilan
#         API beratur (FIFO Queue) ke Space braderdin007/mini-engine.
# ==============================================================================

import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import base64
import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from huggingface_hub import HfApi, hf_hub_url

DEFAULT_ENV_FILE = _PROJECT_ROOT / ".env.local"
DEFAULT_VAULT_REPO = os.getenv("HF_VAULT_REPO", "braderdin007/chibi-models-vault")
DEFAULT_SPACE_REPO = os.getenv("HF_SPACE_REPO", "braderdin007/mini-engine")
DEFAULT_SPACE_URL = os.getenv("HF_SPACE_URL", "https://braderdin007-mini-engine.hf.space").rstrip("/")

# Katalog rasmi 5 model terpilih untuk enjin Chibi 2D (Z03..Z07)
HF_VAULT_5_MODELS: Dict[str, Dict[str, Any]] = {
    "Z03_TEXT_ENCODER": {
        "filename": "Qwen3-4B-Q4_K_M.gguf",
        "role": "Text Encoder FLUX.2-klein-4B",
        "expected_mb": 2381.6,
    },
    "Z04_DIFFUSION_DENOISER": {
        "filename": "flux-2-klein-4b-Q4_K_M.gguf",
        "role": "4-Step Distilled Rectified Flow Denoiser",
        "expected_mb": 2483.7,
    },
    "Z05_VAE": {
        "filename": "flux2-vae.safetensors",
        "role": "FLUX.2 Autoencoder (VAE)",
        "expected_mb": 320.6,
    },
    "Z06_LORA_CONSISTENCY": {
        "filename": "xocialize__f2k_4B_consist_20260314.safetensors",
        "role": "LoRA Konsistensi Watak Merentas Babak I2I",
        "expected_mb": 367.5,
    },
    "Z07_UPSCALER_4X": {
        "filename": "ximso__RealESRGAN_x4plus_anime_6B.pth",
        "role": "Upscaler 4x Anime/Kartun",
        "expected_mb": 17.1,
    },
}


def resolve_hf_token(env_path: Optional[Path] = None) -> str:
    """Membaca HF_TOKEN daripada persekitaran aktif atau fail .env.local."""
    target_env = Path(env_path) if env_path else DEFAULT_ENV_FILE
    if target_env.exists():
        load_dotenv(target_env, override=False)
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            f"HF_TOKEN tidak ditemui dalam pemboleh ubah persekitaran atau {target_env}."
        )
    return token


class HFVaultSpaceGateway:
    """Pelanggan berpusat untuk berinteraksi dengan HF Vault & Space mini-engine."""

    def __init__(
        self,
        token: Optional[str] = None,
        vault_repo: str = DEFAULT_VAULT_REPO,
        space_repo: str = DEFAULT_SPACE_REPO,
        space_url: str = DEFAULT_SPACE_URL,
    ) -> None:
        self.token = (token or resolve_hf_token()).strip()
        self.vault_repo = vault_repo.strip()
        self.space_repo = space_repo.strip()
        self.space_url = space_url.rstrip("/")
        self._api = HfApi(token=self.token)

    def get_model_catalog(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for key, spec in HF_VAULT_5_MODELS.items():
            out[key] = {
                **spec,
                "vault_repo": self.vault_repo,
                "hub_url": hf_hub_url(
                    repo_id=self.vault_repo,
                    filename=spec["filename"],
                    repo_type="model",
                ),
            }
        return out

    def verify_vault_models(self) -> Dict[str, Any]:
        """Mengesahkan semua 5 model wujud dan boleh diakses dengan HF_TOKEN."""
        t0 = time.perf_counter()
        repo_files = set(self._api.list_repo_files(repo_id=self.vault_repo, repo_type="model"))
        checked: List[Dict[str, Any]] = []
        for key, spec in HF_VAULT_5_MODELS.items():
            fname = spec["filename"]
            exists = fname in repo_files
            checked.append(
                {
                    "slot": key,
                    "filename": fname,
                    "role": spec["role"],
                    "available": exists,
                }
            )
        return {
            "ok": all(item["available"] for item in checked),
            "vault_repo": self.vault_repo,
            "models_count": len(checked),
            "models": checked,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def get_space_runtime_stage(self) -> str:
        rt = self._api.get_space_runtime(repo_id=self.space_repo)
        return str(rt.stage)

    def call_gradio_endpoint(
        self,
        api_name: str,
        data: List[Any],
        timeout_sec: int = 180,
    ) -> Any:
        """Memanggil fungsi Gradio beratur (FIFO Queue) di Space menggunakan HF_TOKEN."""
        clean_name = api_name.lstrip("/")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        errors: List[str] = []

        for prefix in (f"/gradio_api/call/{clean_name}", f"/call/{clean_name}"):
            try:
                post_req = urllib.request.Request(
                    f"{self.space_url}{prefix}",
                    data=json.dumps({"data": data}).encode("utf-8"),
                    method="POST",
                    headers=headers,
                )
                with urllib.request.urlopen(post_req, timeout=30) as resp:
                    post_body = json.loads(resp.read().decode("utf-8"))
                event_id = post_body.get("event_id")
                if not event_id:
                    raise RuntimeError(f"Tiada event_id dipulangkan oleh Space: {post_body}")

                sse_req = urllib.request.Request(
                    f"{self.space_url}{prefix}/{event_id}",
                    headers={"Authorization": f"Bearer {self.token}"},
                )
                with urllib.request.urlopen(sse_req, timeout=timeout_sec) as sresp:
                    raw_sse = sresp.read().decode("utf-8", errors="ignore")

                current_event = ""
                for line in raw_sse.splitlines():
                    if line.startswith("event: "):
                        current_event = line[7:].strip()
                    elif line.startswith("data: "):
                        payload_str = line[6:].strip()
                        if current_event == "error":
                            raise RuntimeError(f"Ralat dalaman Space ({clean_name}): {payload_str}")
                        parsed = json.loads(payload_str)
                        if isinstance(parsed, list) and parsed:
                            return parsed[0] if len(parsed) == 1 else parsed
                raise RuntimeError(f"Strim SSE tamat tanpa data daripada {clean_name}")
            except Exception as exc:
                errors.append(f"{prefix} -> {exc}")

        raise RuntimeError(f"Gagal memanggil endpoint Space '{clean_name}': {' | '.join(errors)}")

    def check_space_health(self, timeout_sec: int = 90) -> Dict[str, Any]:
        res = self.call_gradio_endpoint("health", data=[], timeout_sec=timeout_sec)
        return res if isinstance(res, dict) else {"ok": False, "raw": res}

    @staticmethod
    def encode_file_b64(file_path: Path) -> str:
        return base64.b64encode(Path(file_path).read_bytes()).decode("ascii")

    @staticmethod
    def save_b64_to_file(b64_str: str, output_path: Path) -> Path:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        raw_b64 = b64_str.split(",", 1)[1] if "," in b64_str else b64_str
        out_p.write_bytes(base64.b64decode(raw_b64))
        return out_p


if __name__ == "__main__":
    gw = HFVaultSpaceGateway()
    print(json.dumps(gw.verify_vault_models(), indent=2, ensure_ascii=False))
