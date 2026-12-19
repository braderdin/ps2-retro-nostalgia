#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGHALA SALURAN PAIP BERSEPADU MINI-ENGINE (F04)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/core_mini_engine/F04_hf_mini_pipeline_router.py
# SPACE : braderdin007/mini-engine (16 vCPU + 98 GB RAM | 26 Model Vault)
#
# FUNGSI TERAS:
# 1. Menghubungkan modul teras `F01` (Space Guard), `F02` (Qwen3.5-4B LLM),
#    dan `F03` (Qwen3.5-4B VLM Auditor) dalam satu penghala bersepadu stateless.
# 2. Menyediakan aliran terus untuk tugasan LLM (teks & JSON berstruktur) serta
#    VLM (OCR & audit visual imej) tanpa menulis ke `.db`.
# 3. Menyokong sambungan modular automatik sekiranya enjin penjanaan imej
#    atau ONNX tambahan dipasang ke dalam `core_mini_engine/` pada masa hadapan.
# ==============================================================================

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core_mini_engine.F01_hf_mini_space_guard import get_mini_space_guard
from core_mini_engine.F02_hf_qwen35_llm_engine import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_N_CTX,
    DEFAULT_SHORT_NO_THINK_MAX_TOKENS,
    get_mini_llm_engine,
)
from core_mini_engine.F03_hf_qwen35_vlm_auditor import (
    DEFAULT_IMAGE_DIM_PX,
    get_mini_vlm_auditor,
)

# [PENANDA FUNGSI: F04_01_TETAPAN_PENGHALA_DAN_MODUL_OPSIONAL]
SUPPORTED_TASK_MODES: List[str] = [
    "LLM_TEXT",
    "LLM_JSON",
    "VLM_OCR",
    "VLM_AUDIT",
]

MAX_CLIENT_BATCH_WORKERS: int = 4


def _try_optional_getter(module_path: str, getter_name: str) -> Any:
    try:
        mod = importlib.import_module(module_path)
        fn = getattr(mod, getter_name, None)
        return fn() if callable(fn) else None
    except Exception:
        return None


# [PENANDA FUNGSI: F04_02_KELAS_PENGHALA_PAIP_MINI_ENGINE]
class MiniEnginePipelineRouter:
    """Penghala orkestrasi bersepadu untuk modul core_mini_engine (F01-F04)."""

    def __init__(self) -> None:
        self.guard = get_mini_space_guard()
        self.llm = get_mini_llm_engine()
        self.vlm = get_mini_vlm_auditor()
        self.optional_engines: Dict[str, Any] = {}

        for alias, mod_name, fn_name in (
            ("pixelart", "core_mini_engine.F05_hf_flux2_pixelart_lora_engine", "get_mini_pixelart_engine"),
            ("comic", "core_mini_engine.F06_hf_flux2_comic_lora_engine", "get_mini_comic_engine"),
            ("consistency", "core_mini_engine.F07_hf_flux2_consistency_lora_engine", "get_mini_consistency_engine"),
            ("pose", "core_mini_engine.F08_hf_flux2_pose_refcontrol_engine", "get_mini_pose_refcontrol_engine"),
            ("packager", "core_mini_engine.F12_hf_stock_commercial_packager", "get_mini_stock_packager"),
            ("rmbg2", "core_mini_engine.F20_hf_rmbg2_bg_remover", "get_mini_rmbg2_remover"),
            ("birefnet", "core_mini_engine.F21_hf_birefnet_cutout_engine", "get_mini_birefnet_engine"),
            ("dwpose", "core_mini_engine.F22_hf_dwpose_extractor", "get_mini_dwpose_extractor"),
            ("depth_v2", "core_mini_engine.F23_hf_depth_anything_v2_extractor", "get_mini_depth_v2_extractor"),
        ):
            inst = _try_optional_getter(mod_name, fn_name)
            if inst is not None:
                self.optional_engines[alias] = inst

    def run_llm_task(
        self,
        *,
        user_prompt: str,
        system_prompt: str = "",
        mood_code: str = "M3_FAKTA_KETAT",
        n_ctx: int = DEFAULT_N_CTX,
        max_tokens: Optional[int] = None,
        enable_thinking: bool = True,
        expect_json: bool = False,
        max_json_retries: int = 2,
        task_tag: str = "F04_LLM_TASK",
    ) -> Dict[str, Any]:
        """Menghalakan tugasan teks atau JSON berstruktur ke F02 Qwen3.5-4B secara stateless."""
        if expect_json:
            eff_max = int(max_tokens) if max_tokens is not None else DEFAULT_SHORT_NO_THINK_MAX_TOKENS
            return self.llm.generate_json_strict(
                user_prompt=user_prompt,
                system_prompt=system_prompt,
                mood_code=mood_code,
                n_ctx=n_ctx,
                max_tokens=eff_max,
                enable_thinking=enable_thinking,
                max_json_retries=max_json_retries,
                task_tag=task_tag,
            )

        eff_max = int(max_tokens) if max_tokens is not None else (
            DEFAULT_MAX_TOKENS if enable_thinking else DEFAULT_SHORT_NO_THINK_MAX_TOKENS
        )
        return self.llm.generate_stateless(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            mood_code=mood_code,
            n_ctx=n_ctx,
            max_tokens=eff_max,
            enable_thinking=enable_thinking,
            task_tag=task_tag,
        )

    def run_vlm_task(
        self,
        *,
        image_source: Union[str, Path, bytes, Image.Image],
        custom_prompt: str = "",
        custom_system_prompt: str = "",
        topic_hint: str = "",
        image_max_dim: int = DEFAULT_IMAGE_DIM_PX,
        temperature: float = 0.20,
        max_tokens: int = 2500,
    ) -> Dict[str, Any]:
        """Menghalakan 1 imej terasing ke F03 VLM Auditor (384px, no_thinking, max_tokens=2500)."""
        return self.vlm.analyze_single_image(
            image_source=image_source,
            image_max_dim=image_max_dim,
            topic_hint=topic_hint,
            custom_prompt=custom_prompt,
            custom_system_prompt=custom_system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def run_batch_llm_tasks(
        self,
        jobs: List[Dict[str, Any]],
        max_workers: int = 4,
    ) -> Dict[str, Any]:
        """Menjalankan senarai tugasan LLM secara selari mengikut slot selamat pelayan."""
        t0 = time.perf_counter()
        if not jobs:
            return {"ok": True, "total": 0, "succeeded": 0, "failed": 0, "results": [], "elapsed_sec": 0.0}

        workers = max(1, min(MAX_CLIENT_BATCH_WORKERS, int(max_workers)))
        results: List[Optional[Dict[str, Any]]] = [None] * len(jobs)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            fut_map = {
                pool.submit(self.run_llm_task, **job): idx
                for idx, job in enumerate(jobs)
            }
            for fut in as_completed(fut_map):
                idx = fut_map[fut]
                try:
                    results[idx] = fut.result()
                except Exception as exc:
                    results[idx] = {"ok": False, "job_index": idx, "error": str(exc)}

        final_list = [r if r is not None else {"ok": False, "error": "Tiada hasil"} for r in results]
        ok_cnt = sum(1 for r in final_list if r.get("ok"))
        return {
            "ok": ok_cnt == len(final_list),
            "total": len(final_list),
            "succeeded": ok_cnt,
            "failed": len(final_list) - ok_cnt,
            "workers_used": workers,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "results": final_list,
        }

    def get_router_summary(self) -> Dict[str, Any]:
        """Memulangkan ringkasan konfigurasi keseluruhan penghala F04."""
        connected = [
            "F01_hf_mini_space_guard",
            "F02_hf_qwen35_llm_engine",
            "F03_hf_qwen35_vlm_auditor",
            "F04_hf_mini_pipeline_router",
        ] + sorted(self.optional_engines.keys())
        return {
            "module": "F04_hf_mini_pipeline_router",
            "space_id": self.guard.space_id,
            "vault_repo": self.guard.vault_repo,
            "supported_task_modes": SUPPORTED_TASK_MODES,
            "max_client_batch_workers": MAX_CLIENT_BATCH_WORKERS,
            "connected_modules": connected,
            "total_connected_modules": len(connected),
            "hf_token_configured": bool(self.guard.hf_token),
        }


# [PENANDA FUNGSI: F04_03_SINGLETON_DAN_HELPER_IMPORT]
_DEFAULT_MINI_ROUTER: Optional[MiniEnginePipelineRouter] = None


def get_mini_pipeline_router() -> MiniEnginePipelineRouter:
    global _DEFAULT_MINI_ROUTER
    if _DEFAULT_MINI_ROUTER is None:
        _DEFAULT_MINI_ROUTER = MiniEnginePipelineRouter()
    return _DEFAULT_MINI_ROUTER


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="F04: Penghala Saluran Paip Bersepadu Mini-Engine (F01-F04)")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan modul F01-F04.")
    args = parser.parse_args()
    print(json.dumps(get_mini_pipeline_router().get_router_summary(), indent=2, ensure_ascii=False))
