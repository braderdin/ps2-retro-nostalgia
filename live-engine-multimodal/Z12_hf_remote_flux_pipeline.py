#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN LUKISAN FLUX JARAK JAUH HF SPACE (Z12)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z12_hf_remote_flux_pipeline.py
# FUNGSI: Membungkus 4 model lukisan dalam HF Vault (Z03 Text Encoder,
#         Z04 Denoiser, Z05 VAE, Z06 LoRA Consistency) untuk menjana imej
#         T2I & I2I secara jarak jauh di GPU A10G (braderdin007/mini-engine).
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

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

import json
import time
from typing import Any, Dict, Optional

from Z11_hf_token_vault_gateway import HFVaultSpaceGateway


class HFRemoteFluxPipeline:
    """Pelanggan T2I & I2I untuk 4 model FLUX.2-klein-4B di HF Space ZeroGPU."""

    def __init__(self, gateway: Optional[HFVaultSpaceGateway] = None) -> None:
        self.gateway = gateway or HFVaultSpaceGateway()

    def build_inference_payload(
        self,
        *,
        mode: str,
        prompt: str,
        output_path: Path,
        reference_image: Optional[Path] = None,
        width: int = 448,
        height: int = 768,
        steps: int = 4,
        cfg_scale: float = 1.0,
        strength: float = 0.62,
        seed: int = -1,
        lora_key: str = "CONSISTENCY",
        lora_weight: float = 0.80,
        upscale_4x: bool = True,
    ) -> Dict[str, Any]:
        ref_b64 = ""
        if mode.upper() == "I2I":
            if not reference_image or not Path(reference_image).exists():
                raise FileNotFoundError(f"Imej rujukan I2I tidak ditemui: {reference_image}")
            ref_b64 = self.gateway.encode_file_b64(Path(reference_image))

        return {
            "mode": mode.upper(),
            "prompt": prompt.strip(),
            "width": int(width),
            "height": int(height),
            "steps": int(steps),
            "cfg_scale": float(cfg_scale),
            "strength": float(strength),
            "seed": int(seed),
            "lora_key": lora_key,
            "lora_weight": float(lora_weight),
            "upscale_4x": bool(upscale_4x),
            "reference_image_b64": ref_b64,
            "requested_output_name": Path(output_path).name,
        }

    def _dispatch_generation(
        self,
        payload: Dict[str, Any],
        output_path: Path,
        timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        resp = self.gateway.call_gradio_endpoint(
            api_name="generate_flux",
            data=[json.dumps(payload, ensure_ascii=False)],
            timeout_sec=timeout_sec,
        )
        if not isinstance(resp, dict) or not resp.get("ok"):
            raise RuntimeError(f"Penjanaan HF Space gagal: {resp}")

        img_b64 = resp.get("image_b64", "")
        if not img_b64:
            raise RuntimeError("HF Space memulangkan ok=True tetapi image_b64 kosong.")

        saved_path = self.gateway.save_b64_to_file(img_b64, output_path)
        elapsed_sec = round(time.perf_counter() - t0, 2)
        return {
            "ok": True,
            "backend": "HF_ZEROGPU_A10G",
            "mode": payload["mode"],
            "output_path": str(saved_path),
            "size_kb": round(saved_path.stat().st_size / 1024, 1),
            "elapsed_sec": elapsed_sec,
            "remote_metrics": resp.get("metrics", {}),
        }

    def generate_text_to_image(
        self,
        prompt: str,
        output_path: Path,
        *,
        width: int = 448,
        height: int = 768,
        steps: int = 4,
        cfg_scale: float = 1.0,
        seed: int = -1,
        lora_key: str = "CONSISTENCY",
        lora_weight: float = 0.80,
        upscale_4x: bool = True,
        timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        payload = self.build_inference_payload(
            mode="T2I",
            prompt=prompt,
            output_path=output_path,
            width=width,
            height=height,
            steps=steps,
            cfg_scale=cfg_scale,
            seed=seed,
            lora_key=lora_key,
            lora_weight=lora_weight,
            upscale_4x=upscale_4x,
        )
        return self._dispatch_generation(payload, output_path, timeout_sec=timeout_sec)

    def generate_image_to_image(
        self,
        prompt: str,
        reference_image: Path,
        output_path: Path,
        *,
        width: int = 448,
        height: int = 768,
        steps: int = 4,
        cfg_scale: float = 1.0,
        strength: float = 0.62,
        seed: int = -1,
        lora_key: str = "CONSISTENCY",
        lora_weight: float = 0.80,
        upscale_4x: bool = True,
        timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        payload = self.build_inference_payload(
            mode="I2I",
            prompt=prompt,
            reference_image=reference_image,
            output_path=output_path,
            width=width,
            height=height,
            steps=steps,
            cfg_scale=cfg_scale,
            strength=strength,
            seed=seed,
            lora_key=lora_key,
            lora_weight=lora_weight,
            upscale_4x=upscale_4x,
        )
        return self._dispatch_generation(payload, output_path, timeout_sec=timeout_sec)
