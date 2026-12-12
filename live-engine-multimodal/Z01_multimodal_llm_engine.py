#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL TERAS LLM STATELESS MULTIMODAL (Z01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z01_multimodal_llm_engine.py
# MODEL : Qwen3.5-4B-Q4_K_M.gguf (Text-Only Stateless Inference Engine)
# ==============================================================================

# [PENANDA FUNGSI: Z01_01_AUTO_VENV_DAN_IMPORT]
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
import importlib
import json
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple, cast

MULTIMODAL_DIR = _THIS_FILE.parent
PROMPTS_DIR = MULTIMODAL_DIR / "prompts"
EXP_DIR = MULTIMODAL_DIR / "exp"
PROJECT_ROOT = _PROJECT_ROOT

# [PENANDA FUNGSI: Z01_02_TETAPAN_TERAS_4B_STATELESS_6500_TOK]
Z01_N_CTX: int = int(os.getenv("PS2MM_LLM_N_CTX", "8192"))
Z01_MAX_TOKENS: int = int(os.getenv("PS2MM_LLM_MAX_TOKENS", "6500"))
Z01_N_THREADS: int = int(os.getenv("PS2MM_LLM_N_THREADS", str(min(6, max(4, os.cpu_count() or 4)))))
Z01_N_BATCH: int = int(os.getenv("PS2MM_LLM_N_BATCH", "512"))
Z01_KV_CACHE_TYPE: int = int(os.getenv("PS2MM_LLM_KV_CACHE_TYPE", "8"))
Z01_FLASH_ATTN: bool = os.getenv("PS2MM_LLM_FLASH_ATTN", "true").lower() in ("1", "true", "yes")
Z01_ENABLE_THINKING: bool = True

HF_DEFAULT_REPO_ID: str = "unsloth/Qwen3.5-4B-GGUF"
HF_DEFAULT_MODEL_FILE: str = "Qwen3.5-4B-Q4_K_M.gguf"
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

# [PENANDA FUNGSI: Z01_03_EMPAT_MOOD_PENALAAN_STABIL]
Z01_4_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "label": "Mood 1 :: Fakta & Pemerhatian Ketat",
        "temperature": 0.30,
        "top_p": 0.80,
        "top_k": 25,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
    },
    {
        "code": "M2_ULASAN_SEIMBANG",
        "label": "Mood 2 :: Ulasan Seimbang & Kurator",
        "temperature": 0.38,
        "top_p": 0.84,
        "top_k": 30,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
    },
    {
        "code": "M3_SEMBANG_KOMUNITI",
        "label": "Mood 3 :: Sembang Mesra Komuniti",
        "temperature": 0.45,
        "top_p": 0.86,
        "top_k": 35,
        "repeat_penalty": 1.15,
        "enable_thinking": True,
    },
    {
        "code": "M4_NOSTALGIA_CERIA",
        "label": "Mood 4 :: Nostalgia & Inspirasi Ceria",
        "temperature": 0.52,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.16,
        "enable_thinking": True,
    },
]

Z01_MOOD_MAP: Dict[str, Dict[str, Any]] = {m["code"]: m for m in Z01_4_MOOD_PRESETS}


# [PENANDA FUNGSI: Z01_04_PENGESAN_MODEL_DAN_PEMBERSIH_THINKING]
def resolve_z01_gguf_model() -> Tuple[str, str, str]:
    """Mengesan laluan fail GGUF tempatan di /home/braderdin/X-HF-model-gguf atau HF Hub."""
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    local_candidate = local_dir / HF_DEFAULT_MODEL_FILE
    if local_candidate.exists() and local_candidate.stat().st_size > 100 * 1024 * 1024:
        return str(local_candidate), HF_DEFAULT_REPO_ID, "LOCAL_DISK"
    return HF_DEFAULT_MODEL_FILE, HF_DEFAULT_REPO_ID, "HF_HUB_CACHE"


def strip_thinking_block(raw_text: str) -> str:
    """Membuang blok penaakulan `<think>...</think>` atau tag penutup `</think>`."""
    txt = raw_text or ""
    if "</think>" in txt.lower():
        txt = re.split(r"</think>", txt, flags=re.IGNORECASE)[-1]
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", txt, flags=re.IGNORECASE)
    return txt.strip()


def load_prompt_template(filename: str) -> str:
    """Membaca fail prompt luar daripada folder live-engine-multimodal/prompts/."""
    target = PROMPTS_DIR / filename
    if not target.exists():
        raise FileNotFoundError(f"Fail prompt tidak ditemui: {target}")
    return target.read_text(encoding="utf-8").strip()


def clean_generated_prompt_line(text: str) -> str:
    """Membuang tanda petik pembuka/penutup berlebihan dan ruang kosong berganda."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    while len(cleaned) >= 2 and cleaned[0] in ('"', "'", "“") and cleaned[-1] in ('"', "'", "”"):
        cleaned = cleaned[1:-1].strip()
    return cleaned.lstrip('"').lstrip("'").strip()


# [PENANDA FUNGSI: Z01_05_KELAS_ENJIN_LLM_STATELESS]
class MultimodalStatelessLLMEngine:
    """
    Enjin Z01 untuk inferens teks Qwen3.5-4B secara stateless mutlak (`llm.reset()`).
    1 Tugasan = 1 Panggilan terasing tanpa sejarah chat.
    """

    def __init__(self) -> None:
        self._llm: Any = None
        self._model_ref: str = ""
        self._source_mode: str = "UNLOADED"
        self._load_sec: float = 0.0

    def get_mood(self, mood_code: str = "", exclude_code: str = "") -> Dict[str, Any]:
        key = (mood_code or "").strip().upper()
        if key in Z01_MOOD_MAP:
            return dict(Z01_MOOD_MAP[key])
        pool = [m for m in Z01_4_MOOD_PRESETS if m["code"] != exclude_code] or Z01_4_MOOD_PRESETS
        return dict(random.choice(pool))

    def get_settings_summary(self) -> Dict[str, Any]:
        model_ref, repo_id, mode = resolve_z01_gguf_model()
        return {
            "module": "Z01_multimodal_llm_engine",
            "n_ctx": Z01_N_CTX,
            "max_tokens": Z01_MAX_TOKENS,
            "n_threads": Z01_N_THREADS,
            "n_batch": Z01_N_BATCH,
            "kv_cache_type": Z01_KV_CACHE_TYPE,
            "flash_attn": Z01_FLASH_ATTN,
            "enable_thinking": Z01_ENABLE_THINKING,
            "stateless_reset_per_call": True,
            "model_ref": model_ref,
            "hf_repo_id": repo_id,
            "source_mode": mode,
            "prompts_dir": str(PROMPTS_DIR),
            "exp_dir": str(EXP_DIR),
            "mood_presets": [
                {
                    "code": m["code"],
                    "temperature": m["temperature"],
                    "top_p": m["top_p"],
                    "top_k": m["top_k"],
                    "repeat_penalty": m["repeat_penalty"],
                }
                for m in Z01_4_MOOD_PRESETS
            ],
        }

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_ref, repo_id, mode = resolve_z01_gguf_model()
        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")

        t0 = time.perf_counter()
        if mode == "LOCAL_DISK":
            try:
                self._llm = Llama(
                    model_path=model_ref,
                    n_ctx=Z01_N_CTX,
                    n_threads=Z01_N_THREADS,
                    n_threads_batch=Z01_N_THREADS,
                    n_batch=Z01_N_BATCH,
                    type_k=Z01_KV_CACHE_TYPE,
                    type_v=Z01_KV_CACHE_TYPE,
                    flash_attn=Z01_FLASH_ATTN,
                    verbose=False,
                )
            except TypeError:
                self._llm = Llama(
                    model_path=model_ref,
                    n_ctx=Z01_N_CTX,
                    n_threads=Z01_N_THREADS,
                    n_batch=Z01_N_BATCH,
                    verbose=False,
                )
        else:
            self._llm = Llama.from_pretrained(
                repo_id=repo_id,
                filename=model_ref,
                n_ctx=Z01_N_CTX,
                n_threads=Z01_N_THREADS,
                verbose=False,
            )

        self._load_sec = round(time.perf_counter() - t0, 2)
        self._model_ref = model_ref
        self._source_mode = mode
        return self._llm

    def unload(self) -> None:
        if self._llm is not None:
            try:
                if hasattr(self._llm, "close"):
                    self._llm.close()
            except Exception:
                pass
            del self._llm
            self._llm = None
        self._source_mode = "UNLOADED"
        gc.collect()

    def generate_stateless(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        mood: Optional[Dict[str, Any]] = None,
        mood_code: str = "",
        max_tokens: int = Z01_MAX_TOKENS,
        enable_thinking: Optional[bool] = None,
        temperature_override: Optional[float] = None,
        presence_penalty: float = 0.02,
        frequency_penalty: float = 0.02,
    ) -> Dict[str, Any]:
        """Menjalankan 1 tugasan teks terasing dengan `llm.reset()` sebelum setiap panggilan."""
        llm = self.ensure_loaded()
        active_mood = dict(mood) if mood is not None else self.get_mood(mood_code=mood_code)
        use_thinking = (
            bool(enable_thinking)
            if enable_thinking is not None
            else bool(active_mood.get("enable_thinking", Z01_ENABLE_THINKING))
        )
        temp_val = (
            float(temperature_override)
            if temperature_override is not None
            else float(active_mood["temperature"])
        )

        # Wajib reset KV cache & sejarah sebelum setiap panggilan
        if hasattr(llm, "reset"):
            llm.reset()

        call_kwargs: Dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system_prompt.strip()},
                {"role": "user", "content": user_prompt.strip()},
            ],
            "temperature": temp_val,
            "top_p": float(active_mood["top_p"]),
            "top_k": int(active_mood["top_k"]),
            "repeat_penalty": float(active_mood["repeat_penalty"]),
            "presence_penalty": float(presence_penalty),
            "frequency_penalty": float(frequency_penalty),
            "max_tokens": int(max_tokens),
            "stream": False,
        }

        t0 = time.perf_counter()
        _chat_fn: Any = cast(Any, llm.create_chat_completion)
        try:
            raw_resp = _chat_fn(**call_kwargs, chat_template_kwargs={"enable_thinking": use_thinking})
        except TypeError:
            raw_resp = _chat_fn(**call_kwargs)

        elapsed = round(time.perf_counter() - t0, 2)
        resp = cast(Dict[str, Any], raw_resp)
        choices = cast(List[Dict[str, Any]], resp.get("choices") or [])
        msg = cast(Dict[str, Any], choices[0].get("message") or {}) if choices else {}
        raw_text = str(msg.get("content") or "")
        clean_text = strip_thinking_block(raw_text)
        usage = cast(Dict[str, Any], resp.get("usage") or {})

        return {
            "text": clean_text,
            "raw_text": raw_text,
            "mood_code": str(active_mood["code"]),
            "temperature": temp_val,
            "top_p": float(active_mood["top_p"]),
            "top_k": int(active_mood["top_k"]),
            "repeat_penalty": float(active_mood["repeat_penalty"]),
            "enable_thinking": use_thinking,
            "elapsed_sec": elapsed,
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "source_mode": self._source_mode,
        }


# [PENANDA FUNGSI: Z01_06_SINGLETON_DAN_CLI_DRYRUN]
z01_llm_engine = MultimodalStatelessLLMEngine()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z01: Enjin LLM Stateless Qwen3.5-4B")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan tanpa memuatkan model GGUF.")
    args = parser.parse_args()
    print(json.dumps(z01_llm_engine.get_settings_summary(), indent=2, ensure_ascii=False))
