#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGHALA PINTAR HIBRID HF ZEROGPU / LOCAL (Z14)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z14_hybrid_inference_router.py
# FUNGSI: Menyatukan panggilan enjin imej untuk Y02, Y03, dan exp10. Mengutamakan
#         HF Space ZeroGPU A10G (Z11-Z13) melalui HF_TOKEN dan beralih secara
#         automatik ke enjin tempatan (Z05) jika kuota ZeroGPU tamat.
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

from typing import Any, Dict, Optional

from Z11_hf_token_vault_gateway import HFVaultSpaceGateway
from Z12_hf_remote_flux_pipeline import HFRemoteFluxPipeline
from Z13_hf_remote_upscaler_client import HFRemoteUpscalerClient


class ChibiHybridInferenceRouter:
    """Penghala dwi-mod (HF ZeroGPU A10G sebagai utama, Local Z05 sebagai sandaran)."""

    def __init__(self, prefer_remote: bool = True, fallback_local: bool = True) -> None:
        self.prefer_remote = prefer_remote
        self.fallback_local = fallback_local
        self.gateway: Optional[HFVaultSpaceGateway] = None
        self.remote_flux: Optional[HFRemoteFluxPipeline] = None
        self.remote_upscaler: Optional[HFRemoteUpscalerClient] = None

        if self.prefer_remote:
            try:
                gw = HFVaultSpaceGateway()
                self.gateway = gw
                self.remote_flux = HFRemoteFluxPipeline(gw)
                self.remote_upscaler = HFRemoteUpscalerClient(gw)
            except Exception as exc:
                print(f"[Z14-ROUTER] Amaran inisialisasi HF Gateway: {exc}", flush=True)

    def _run_local_fallback(
        self,
        *,
        mode: str,
        prompt: str,
        output_path: Path,
        reference_image: Optional[Path] = None,
        width: int = 448,
        height: int = 768,
        seed: int = -1,
        lora_key: str = "CONSISTENCY",
        lora_weight: float = 0.80,
        upscale_4x: bool = True,
    ) -> Dict[str, Any]:
        from Z05_flux_vae_pipeline import z05_vae_pipeline as local_pipe

        if mode.upper() == "I2I":
            if reference_image is None:
                raise ValueError("Mod I2I memerlukan reference_image yang sah.")
            res = local_pipe.generate_image_to_image(
                prompt=prompt,
                reference_image=Path(reference_image),
                output_path=Path(output_path),
                width=width,
                height=height,
                seed=seed,
                lora_keys=[lora_key] if lora_key else None,
                lora_weights={lora_key: lora_weight} if lora_key else None,
                enable_upscale_4x=upscale_4x,
            )
        else:
            res = local_pipe.generate_text_to_image(
                prompt=prompt,
                output_path=Path(output_path),
                width=width,
                height=height,
                seed=seed,
                lora_keys=[lora_key] if lora_key else None,
                lora_weights={lora_key: lora_weight} if lora_key else None,
                enable_upscale_4x=upscale_4x,
            )
        if not res.get("ok"):
            raise RuntimeError(f"Sandaran tempatan Z05 gagal: {res}")
        return {**res, "backend": "LOCAL_CPU_Z05_FALLBACK"}

    def generate_chibi_shot(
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
        if self.prefer_remote and self.remote_flux is not None:
            try:
                if mode.upper() == "I2I":
                    if reference_image is None:
                        raise ValueError("Mod I2I memerlukan reference_image yang sah.")
                    return self.remote_flux.generate_image_to_image(
                        prompt=prompt,
                        reference_image=Path(reference_image),
                        output_path=Path(output_path),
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
                return self.remote_flux.generate_text_to_image(
                    prompt=prompt,
                    output_path=Path(output_path),
                    width=width,
                    height=height,
                    steps=steps,
                    cfg_scale=cfg_scale,
                    seed=seed,
                    lora_key=lora_key,
                    lora_weight=lora_weight,
                    upscale_4x=upscale_4x,
                )
            except Exception as remote_exc:
                if not self.fallback_local:
                    raise
                print(
                    f"[Z14-ROUTER] HF Space tidak tersedia ({remote_exc}), beralih ke sandaran tempatan Z05...",
                    flush=True,
                )

        return self._run_local_fallback(
            mode=mode,
            prompt=prompt,
            output_path=Path(output_path),
            reference_image=reference_image,
            width=width,
            height=height,
            seed=seed,
            lora_key=lora_key,
            lora_weight=lora_weight,
            upscale_4x=upscale_4x,
        )
