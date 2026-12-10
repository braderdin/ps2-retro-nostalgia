#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN TERAS LLM STATELESS TELEGRAM (V02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V02_telegram_llm_engine.py
#
# FUNGSI UTAMA (TETAPAN & INFERENS SAHAJA — SIFAR PROMPT TERBINA):
# 1. Modul inferens terpusat untuk semua enjin Telegram (`V06`, `V25`, dll.)
#    menggunakan model GGUF tempatan / Hugging Face (`Qwen3.5-4B-Q4_K_M.gguf`).
# 2. Pemprosesan Stateless Mutlak (`1 Tugasan = 1 Panggilan`):
#    - Wajib memanggil `llm.reset()` sebelum setiap panggilan bagi mengelakkan
#      pencemaran konteks, halusinasi, atau pengulangan ayat.
# 3. Spesifikasi Penalaan Model 4B:
#    - `n_ctx = 8192`
#    - `max_tokens = 5000` (dengan sokongan mod penaakulan `<think>...</think>`)
#    - 4 Mood Penalaan Stabil (`temperature` antara `0.30` hingga `0.52`)
#    - Pembersih blok penaakulan `</think>` tanpa menyuntik sebarang prompt.
# ==============================================================================

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import gc
import importlib
import importlib.util
import json
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple, cast

CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_F_DIR, ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_opt_module(mod_name: str, file_path: Path) -> Any:
    if not file_path.exists():
        return None
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_fcfg: Any = _load_opt_module("F01_scraper_config_v02", ENGINE_F_DIR / "F01_scraper_config.py")
_xcfg: Any = _load_opt_module("X01_config_v02", ENGINE_01_DIR / "X01_config.py")

# ==============================================================================
# 1. TETAPAN TERAS INFERENS MODEL 4B (`n_ctx=8192`, `5000` TOKEN THINKING)
# ==============================================================================
V02_N_CTX: int = int(os.getenv("PS2XX_TG_LLM_N_CTX", "8192"))
V02_MAX_TOKENS: int = int(os.getenv("PS2XX_TG_LLM_MAX_TOKENS", "5000"))
V02_N_THREADS: int = int(os.getenv("PS2XX_TG_LLM_N_THREADS", str(min(6, max(4, os.cpu_count() or 4)))))
V02_N_BATCH: int = int(os.getenv("PS2XX_TG_LLM_N_BATCH", "512"))
V02_KV_CACHE_TYPE: int = int(os.getenv("PS2XX_TG_LLM_KV_CACHE_TYPE", "8"))
V02_FLASH_ATTN: bool = os.getenv("PS2XX_TG_LLM_FLASH_ATTN", "true").lower() in ("1", "true", "yes")
V02_ENABLE_THINKING: bool = True

HF_DEFAULT_REPO_ID: str = "unsloth/Qwen3.5-4B-GGUF"
HF_DEFAULT_MODEL_FILE: str = "Qwen3.5-4B-Q4_K_M.gguf"

# ==============================================================================
# 2. EMPAT (4) MOOD PENALAAN STABIL UNTUK TEXT-ONLY (TEMP 0.30 HINGGA 0.52)
# ==============================================================================
V02_4_MOOD_PRESETS: List[Dict[str, Any]] = [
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

V02_MOOD_MAP: Dict[str, Dict[str, Any]] = {m["code"]: m for m in V02_4_MOOD_PRESETS}


# ==============================================================================
# 3. FUNGSI PEMBANTU LALUAN MODEL & PEMBERSIH TAG PENAAKULAN
# ==============================================================================
def resolve_telegram_gguf_model() -> Tuple[str, str, str]:
    """Mengesan laluan fail GGUF tempatan atau rujukan Hugging Face Hub."""
    repo_id = HF_DEFAULT_REPO_ID
    filename = HF_DEFAULT_MODEL_FILE
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", "/home/braderdin/X-HF-model-gguf"))
    local_candidate: Optional[Path] = None

    for cfg_mod in (_fcfg, _xcfg):
        if cfg_mod is not None and hasattr(cfg_mod, "resolve_gguf_paths"):
            try:
                info = cfg_mod.resolve_gguf_paths()
                repo_id = info.get("hf_repo_id") or info.get("repo_id") or repo_id
                if info.get("model_path"):
                    mp = Path(info["model_path"])
                    filename = mp.name or filename
                    if mp.exists():
                        local_candidate = mp
                break
            except Exception:
                continue

    if local_candidate is None:
        local_candidate = local_dir / filename

    if local_candidate.exists() and local_candidate.stat().st_size > 100 * 1024 * 1024:
        return str(local_candidate), repo_id, "LOCAL_DISK"

    return filename, repo_id, "HF_HUB_CACHE"


def strip_thinking_block(raw_text: str) -> str:
    """Membuang kandungan penaakulan `<think>...</think>` atau penutup `</think>` yang tertinggal."""
    txt = raw_text or ""
    if "</think>" in txt.lower():
        txt = re.split(r"</think>", txt, flags=re.IGNORECASE)[-1]
    txt = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", txt, flags=re.IGNORECASE)
    return txt.strip()


# ==============================================================================
# 4. PENGURUS ENJIN LLM STATELESS (`V02`)
# ==============================================================================
class TelegramStatelessLLMEngine:
    """
    Klien berpusat untuk inferens teks 4B secara stateless (`llm.reset()`).
    Semua arahan sistem dan pengguna dibekalkan sepenuhnya oleh enjin pemanggil.
    """

    def __init__(self) -> None:
        self._llm: Any = None
        self._model_ref: str = ""
        self._source_mode: str = "UNLOADED"
        self._load_sec: float = 0.0

    def get_mood(self, mood_code: str = "", exclude_code: str = "") -> Dict[str, Any]:
        key = (mood_code or "").strip().upper()
        if key in V02_MOOD_MAP:
            return dict(V02_MOOD_MAP[key])
        pool = [m for m in V02_4_MOOD_PRESETS if m["code"] != exclude_code] or V02_4_MOOD_PRESETS
        return dict(random.choice(pool))

    def get_settings_summary(self) -> Dict[str, Any]:
        model_ref, repo_id, mode = resolve_telegram_gguf_model()
        return {
            "n_ctx": V02_N_CTX,
            "max_tokens": V02_MAX_TOKENS,
            "n_threads": V02_N_THREADS,
            "n_batch": V02_N_BATCH,
            "kv_cache_type": V02_KV_CACHE_TYPE,
            "flash_attn": V02_FLASH_ATTN,
            "enable_thinking": V02_ENABLE_THINKING,
            "model_ref": model_ref,
            "hf_repo_id": repo_id,
            "source_mode": mode,
            "mood_presets": [
                {
                    "code": m["code"],
                    "temperature": m["temperature"],
                    "top_p": m["top_p"],
                    "top_k": m["top_k"],
                    "repeat_penalty": m["repeat_penalty"],
                }
                for m in V02_4_MOOD_PRESETS
            ],
        }

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_ref, repo_id, mode = resolve_telegram_gguf_model()
        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")

        t0 = time.perf_counter()
        if mode == "LOCAL_DISK":
            try:
                self._llm = Llama(
                    model_path=model_ref,
                    n_ctx=V02_N_CTX,
                    n_threads=V02_N_THREADS,
                    n_threads_batch=V02_N_THREADS,
                    n_batch=V02_N_BATCH,
                    type_k=V02_KV_CACHE_TYPE,
                    type_v=V02_KV_CACHE_TYPE,
                    flash_attn=V02_FLASH_ATTN,
                    verbose=False,
                )
            except TypeError:
                self._llm = Llama(
                    model_path=model_ref,
                    n_ctx=V02_N_CTX,
                    n_threads=V02_N_THREADS,
                    n_batch=V02_N_BATCH,
                    verbose=False,
                )
        else:
            self._llm = Llama.from_pretrained(
                repo_id=repo_id,
                filename=model_ref,
                n_ctx=V02_N_CTX,
                n_threads=V02_N_THREADS,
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
        max_tokens: int = V02_MAX_TOKENS,
        enable_thinking: Optional[bool] = None,
        temperature_override: Optional[float] = None,
        presence_penalty: float = 0.02,
        frequency_penalty: float = 0.02,
    ) -> Dict[str, Any]:
        """
        Menjalankan 1 panggilan inferens terasing (`llm.reset()`) tanpa sebarang
        suntikan prompt tambahan.
        """
        llm = self.ensure_loaded()
        active_mood = dict(mood) if mood is not None else self.get_mood(mood_code=mood_code)
        use_thinking = (
            bool(enable_thinking)
            if enable_thinking is not None
            else bool(active_mood.get("enable_thinking", V02_ENABLE_THINKING))
        )
        temp_val = (
            float(temperature_override)
            if temperature_override is not None
            else float(active_mood["temperature"])
        )

        # Wajib reset konteks sebelum setiap panggilan supaya 100% stateless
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
            "enable_thinking": use_thinking,
            "elapsed_sec": elapsed,
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "source_mode": self._source_mode,
        }


# Instans Singleton untuk diimport oleh semua enjin Telegram (`V06`, `V25`, dll.)
tg_llm_engine = TelegramStatelessLLMEngine()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="V02: Tetapan Enjin LLM Stateless Telegram")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan tanpa memuatkan model GGUF.")
    args = parser.parse_args()
    print(json.dumps(tg_llm_engine.get_settings_summary(), indent=2, ensure_ascii=False))
