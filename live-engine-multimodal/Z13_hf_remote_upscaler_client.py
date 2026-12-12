#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PELANGGAN UPSCALER 4X JARAK JAUH HF SPACE (Z13)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z13_hf_remote_upscaler_client.py
# FUNGSI: Membungkus model ke-5 dalam HF Vault (Z07: ximso__RealESRGAN_x4plus_anime_6B.pth)
#         untuk kerja pembesaran resolusi 4x secara berasingan di GPU A10G.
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


class HFRemoteUpscalerClient:
    """Pelanggan jarak jauh untuk model RealESRGAN_x4plus_anime_6B.pth di HF Space."""

    def __init__(self, gateway: Optional[HFVaultSpaceGateway] = None) -> None:
        self.gateway = gateway or HFVaultSpaceGateway()

    def upscale_image_4x(
        self,
        input_image: Path,
        output_path: Path,
        *,
        tile_size: int = 256,
        target_width: int = 1080,
        target_height: int = 1920,
        timeout_sec: int = 120,
    ) -> Dict[str, Any]:
        in_p = Path(input_image)
        if not in_p.exists():
            raise FileNotFoundError(f"Imej input upscaler tidak ditemui: {in_p}")

        t0 = time.perf_counter()
        payload = {
            "model_file": "ximso__RealESRGAN_x4plus_anime_6B.pth",
            "tile_size": int(tile_size),
            "target_width": int(target_width),
            "target_height": int(target_height),
            "image_b64": self.gateway.encode_file_b64(in_p),
        }
        resp = self.gateway.call_gradio_endpoint(
            api_name="upscale_anime",
            data=[json.dumps(payload, ensure_ascii=False)],
            timeout_sec=timeout_sec,
        )
        if not isinstance(resp, dict) or not resp.get("ok"):
            raise RuntimeError(f"Upscale 4x HF Space gagal: {resp}")

        img_b64 = resp.get("image_b64", "")
        if not img_b64:
            raise RuntimeError("HF Space memulangkan ok=True tetapi image_b64 kosong.")

        saved_path = self.gateway.save_b64_to_file(img_b64, output_path)
        return {
            "ok": True,
            "backend": "HF_ZEROGPU_A10G_UPSCALER",
            "output_path": str(saved_path),
            "size_kb": round(saved_path.stat().st_size / 1024, 1),
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "remote_metrics": resp.get("metrics", {}),
        }
