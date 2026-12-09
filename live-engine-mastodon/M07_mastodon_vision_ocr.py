#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN VISION & OCR KHUSUS MASTODON (M07)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-mastodon/M07_mastodon_vision_ocr.py
#
# FUNGSI UTAMA:
# 1. Membaca teks dan konteks visual daripada maksimum 2 gambar sumber (Reddit,
#    PSX-Place, atau Wikipedia) untuk dijadikan bahan rujukan teks kepada M11.
# 2. Spesifikasi Ketat:
#    - Resolusi gambar: 384px (< 30 KB JPEG).
#    - Had token: 2500 token per sesi.
#    - 1 Gambar = 1 Sesi VLM stateless (`llm.reset()` sebelum setiap gambar).
#    - Maksimum 2 gambar sahaja diproses setiap larian, kemudian model VLM
#      dinyahmuat (`unload()`) sebelum model teks 4B dimuatkan.
# ==============================================================================

import base64
import gc
import html
import importlib
import importlib.util
import json
import os
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import requests
from PIL import Image

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"


def _load_opt_module(mod_name: str, path: Path) -> Any:
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_fcfg: Any = _load_opt_module("F01_scraper_config_m07", ENGINE_F_DIR / "F01_scraper_config.py")
_xcfg: Any = _load_opt_module("X01_config_m07", ENGINE_01_DIR / "X01_config.py")

# ==============================================================================
# TETAPAN TUNING M07 (384PX, 2500 TOKEN, 1 GAMBAR PER SESI, MAX 2 GAMBAR)
# ==============================================================================
M07_HARD_MAX_BYTES: int = 30 * 1024
M07_TARGET_BYTES: int = 22 * 1024
M07_IMAGE_MAX_DIM: int = 384
M07_INITIAL_QUALITY: int = 76
M07_MAX_IMAGES_PER_SESSION: int = 2

M07_TEMPERATURE: float = 0.20
M07_TOP_P: float = 0.88
M07_REPEAT_PENALTY: float = 1.08
M07_MAX_TOKENS: int = 2500
M07_N_CTX: int = 8192
M07_N_THREADS: int = min(6, max(4, os.cpu_count() or 4))
M07_N_BATCH: int = 512

HF_DEFAULT_REPO_ID: str = "unsloth/Qwen3.5-4B-GGUF"
HF_DEFAULT_MODEL_FILE: str = "Qwen3.5-4B-Q4_K_M.gguf"
HF_DEFAULT_MMPROJ_FILE: str = "mmproj-F16.gguf"

HTTP_IMAGE_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _resolve_m07_model_files() -> Tuple[str, str, str]:
    repo_id = HF_DEFAULT_REPO_ID
    model_file = HF_DEFAULT_MODEL_FILE
    mmproj_file = HF_DEFAULT_MMPROJ_FILE
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", "/home/braderdin/X-HF-model-gguf"))

    for cfg_mod in (_fcfg, _xcfg):
        if cfg_mod is not None and hasattr(cfg_mod, "resolve_gguf_paths"):
            try:
                info = cfg_mod.resolve_gguf_paths()
                repo_id = info.get("hf_repo_id") or info.get("repo_id") or repo_id
                if info.get("model_path"):
                    mp = Path(info["model_path"])
                    if mp.exists():
                        local_dir = mp.parent
                        model_file = mp.name
                if info.get("mmproj_path"):
                    mmp = Path(info["mmproj_path"])
                    if mmp.exists():
                        mmproj_file = mmp.name
                break
            except Exception:
                continue

    local_model = local_dir / model_file
    local_mmproj = local_dir / mmproj_file

    if (
        local_model.exists()
        and local_mmproj.exists()
        and local_model.stat().st_size > 100 * 1024 * 1024
        and local_mmproj.stat().st_size > 50 * 1024 * 1024
    ):
        return str(local_model), str(local_mmproj), "LOCAL_DISK"

    hf_hub: Any = importlib.import_module("huggingface_hub")
    hf_hub_download: Any = getattr(hf_hub, "hf_hub_download")
    token = os.getenv("HF_TOKEN") or None
    return (
        str(hf_hub_download(repo_id=repo_id, filename=model_file, token=token)),
        str(hf_hub_download(repo_id=repo_id, filename=mmproj_file, token=token)),
        "HF_HUB_CACHE",
    )


def _compress_single_image_384px(
    source: Union[str, Path, bytes, Image.Image],
    save_path: Optional[Union[str, Path]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    try:
        raw_size = 0
        source_label = "memory_object"
        if isinstance(source, Image.Image):
            img = source.copy()
        elif isinstance(source, bytes):
            raw_size = len(source)
            img = Image.open(BytesIO(source))
        elif isinstance(source, (str, Path)):
            src_str = str(source).strip()
            if src_str.startswith(("http://", "https://")):
                clean_u = html.unescape(src_str).strip().replace("&amp;", "&")
                r = requests.get(clean_u, headers=HTTP_IMAGE_HEADERS, timeout=20, allow_redirects=True)
                if r.status_code != 200 or len(r.content) < 512:
                    return False, {"error": f"Gagal muat turun imej (HTTP {r.status_code})"}
                raw_size = len(r.content)
                source_label = clean_u
                img = Image.open(BytesIO(r.content))
            else:
                p = Path(src_str)
                if not p.exists():
                    return False, {"error": f"Fail imej tidak ditemui: {p}"}
                raw_size = p.stat().st_size
                source_label = p.name
                img = Image.open(p)
        else:
            return False, {"error": "Jenis input imej tidak disokong."}

        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((M07_IMAGE_MAX_DIM, M07_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)

        quality = M07_INITIAL_QUALITY
        best_buf: Optional[bytes] = None
        while True:
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            best_buf = data
            if len(data) <= M07_TARGET_BYTES:
                break
            if quality > 22:
                quality -= 8
            else:
                nw = max(160, int(img.width * 0.80))
                nh = max(160, int(img.height * 0.80))
                if nw == img.width and nh == img.height:
                    break
                img = img.resize((nw, nh), Image.Resampling.LANCZOS)
                quality = 55

        if not best_buf or len(best_buf) >= M07_HARD_MAX_BYTES:
            return False, {"error": "Gagal memampatkan imej 384px di bawah 30 KB."}

        saved_to = ""
        if save_path is not None:
            out_p = Path(save_path)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(best_buf)
            saved_to = str(out_p)

        return True, {
            "source_ref": source_label,
            "saved_path": saved_to,
            "raw_kb": round(raw_size / 1024.0, 2) if raw_size > 0 else 0.0,
            "compressed_bytes": len(best_buf),
            "compressed_kb": round(len(best_buf) / 1024.0, 2),
            "dimensions": f"{img.width}x{img.height}",
            "quality": quality,
            "data_url": f"data:image/jpeg;base64,{base64.b64encode(best_buf).decode('utf-8')}",
        }
    except Exception as exc:
        return False, {"error": str(exc)}


def _load_vision_handler(mmproj_path: str) -> Tuple[Any, str]:
    chat_fmt: Any = importlib.import_module("llama_cpp.llama_chat_format")
    for name in ("Qwen3VLChatHandler", "Qwen25VLChatHandler", "Qwen2VLChatHandler", "Llava15ChatHandler"):
        cls = getattr(chat_fmt, name, None)
        if cls is not None:
            try:
                return cls(clip_model_path=mmproj_path, verbose=False), name
            except Exception:
                continue
    raise RuntimeError("Tiada vision chat handler serasi ditemui untuk M07.")


def _parse_ocr_json(cleaned: str) -> Dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return dict(obj)
        except Exception:
            pass

    s_idx = cleaned.find("{")
    if s_idx != -1:
        frag = cleaned[s_idx:].rstrip().rstrip(",")
        for suffix in ('"}', '"]}', "}"):
            try:
                repaired = json.loads(frag + suffix)
                if isinstance(repaired, dict):
                    return dict(repaired)
            except Exception:
                continue

    dom_m = re.search(r'"topic_domain"\s*:\s*"([^"]+)"', cleaned)
    ocr_m = re.search(r'"visible_text"\s*:\s*"([^"]*)"', cleaned)
    sum_m = re.search(r'"scene_summary_bm"\s*:\s*"([^"]*)"', cleaned)
    objs: List[str] = []
    obj_m = re.search(r'"detected_objects"\s*:\s*\[([^\]]*)', cleaned)
    if obj_m:
        objs = list(dict.fromkeys(x.strip() for x in re.findall(r'"([^"]+)"', obj_m.group(1)) if x.strip()))[:5]

    return {
        "topic_domain": dom_m.group(1) if dom_m else "teknologi_gaming",
        "detected_objects": objs or ["paparan_sumber"],
        "visible_text": ocr_m.group(1) if ocr_m else "None",
        "scene_summary_bm": sum_m.group(1) if sum_m else "Paparan visual berkaitan topik perbincangan sumber.",
    }


class MastodonSourceVisionOCR:
    """
    Enjin OCR khusus Mastodon (M07):
    - 384px (< 30 KB), 2500 token, 1 gambar per sesi (`llm.reset()`), maksimum 2 gambar.
    """

    def __init__(self) -> None:
        self._llm: Any = None
        self._chat_handler: Any = None
        self._handler_name: str = ""
        self._source_mode: str = ""

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_path, mmproj_path, source_mode = _resolve_m07_model_files()
        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")
        chat_handler, handler_name = _load_vision_handler(mmproj_path)

        try:
            llm: Any = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=M07_N_CTX,
                n_threads=M07_N_THREADS,
                n_threads_batch=M07_N_THREADS,
                n_batch=M07_N_BATCH,
                type_k=8,
                type_v=8,
                flash_attn=True,
                verbose=False,
            )
        except TypeError:
            llm = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=M07_N_CTX,
                n_threads=M07_N_THREADS,
                n_batch=M07_N_BATCH,
                verbose=False,
            )

        self._chat_handler = chat_handler
        self._handler_name = handler_name
        self._source_mode = source_mode
        self._llm = llm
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
        if self._chat_handler is not None:
            del self._chat_handler
            self._chat_handler = None
        gc.collect()

    def analyze_single_image_stateless(
        self,
        image_source: Union[str, Path, bytes, Image.Image],
        image_index: int = 1,
        topic_hint: str = "",
        save_compressed_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        c_ok, comp_meta = _compress_single_image_384px(
            source=image_source,
            save_path=save_compressed_path,
        )
        if not c_ok:
            return False, {"error": str(comp_meta.get("error") or "Gagal memampatkan gambar 384px.")}

        llm = self.ensure_loaded()
        if hasattr(llm, "reset"):
            llm.reset()

        hint_line = (
            f"Source Topic Context: {topic_hint.strip()[:300]}\n"
            if topic_hint.strip()
            else ""
        )

        prompt_text = (
            "You are a precise OCR & technical visual reader for a Malaysian tech, AI, and retro gaming editorial assistant.\n"
            f"{hint_line}"
            "Analyze ONLY this single attached image (384px) and extract readable text and factual visual details.\n"
            "Return strict valid JSON with keys:\n"
            "- topic_domain (short string e.g. 'retro_gaming', 'ai_llm', 'tech_hardware', 'it_software')\n"
            "- detected_objects (list of up to 4 main objects, devices, UI elements, or game titles visible)\n"
            "- visible_text (concise string under 160 chars of any readable text, benchmark numbers, error messages, labels, or titles; 'None' if none)\n"
            "- scene_summary_bm (1 clear factual sentence in Bahasa Melayu Malaysia under 26 words summarizing what the image shows)\n"
            "/no_think\nOutput valid JSON directly without thinking or markdown code fences."
        )

        messages = [
            {
                "role": "system",
                "content": "/no_think\nYou are a factual OCR & technical visual extractor. Output strict valid JSON only without thinking.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": comp_meta["data_url"]}},
                    {"type": "text", "text": "Extract OCR & visual summary JSON now."},
                ],
            },
        ]

        t0 = time.perf_counter()
        try:
            resp: Any = llm.create_chat_completion(
                messages=messages,
                temperature=M07_TEMPERATURE,
                top_p=M07_TOP_P,
                repeat_penalty=M07_REPEAT_PENALTY,
                max_tokens=M07_MAX_TOKENS,
                stream=False,
                chat_template_kwargs={"enable_thinking": False},
            )
        except TypeError:
            resp = llm.create_chat_completion(
                messages=messages,
                temperature=M07_TEMPERATURE,
                top_p=M07_TOP_P,
                max_tokens=M07_MAX_TOKENS,
                stream=False,
            )

        inf_sec = round(time.perf_counter() - t0, 2)
        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.DOTALL)
        cleaned = re.sub(r"```json\s*|```\s*", "", cleaned).strip()

        parsed = _parse_ocr_json(cleaned)
        objs_raw = parsed.get("detected_objects")
        if isinstance(objs_raw, list):
            objs = [str(x).strip() for x in objs_raw if str(x).strip()][:4]
        elif isinstance(objs_raw, str):
            objs = [x.strip() for x in objs_raw.split(",") if x.strip()][:4]
        else:
            objs = ["paparan_visual"]

        vis_text = str(parsed.get("visible_text") or "None").strip() or "None"
        summary_bm = str(parsed.get("scene_summary_bm") or "").strip()
        if not summary_bm:
            summary_bm = f"Gambar memaparkan {', '.join(objs)} berkaitan topik sumber."

        return True, {
            "image_number": image_index,
            "topic_domain": str(parsed.get("topic_domain") or "teknologi_gaming"),
            "detected_objects": objs,
            "visible_text": vis_text,
            "scene_summary_bm": summary_bm,
            "compressed_kb": comp_meta.get("compressed_kb", 0.0),
            "dimensions": comp_meta.get("dimensions", "384x384"),
            "inference_sec": inf_sec,
        }

    def analyze_images_up_to_2(
        self,
        image_sources: Sequence[Union[str, Path, bytes, Image.Image]],
        topic_hint: str = "",
        temp_work_dir: Optional[Path] = None,
        auto_unload: bool = True,
    ) -> Dict[str, Any]:
        """
        Memproses maksimum 2 gambar sahaja, 1 gambar per sesi (`llm.reset()`),
        pada resolusi 384px dan had 2500 token.
        """
        capped = list(image_sources)[:M07_MAX_IMAGES_PER_SESSION]
        if not capped:
            return {"vlm_calls": 0, "items": [], "ocr_summary": ""}

        items: List[Dict[str, Any]] = []
        notes: List[str] = []
        vlm_calls = 0

        try:
            for idx, src in enumerate(capped, 1):
                save_p = (temp_work_dir / f"m07_ocr384_{idx:02d}.jpg") if temp_work_dir is not None else None
                ok, res = self.analyze_single_image_stateless(
                    image_source=src,
                    image_index=idx,
                    topic_hint=topic_hint,
                    save_compressed_path=save_p,
                )
                if not ok:
                    continue

                vlm_calls += 1
                items.append(res)
                objs = ", ".join(res.get("detected_objects") or [])
                v_txt = str(res.get("visible_text") or "None")
                s_bm = str(res.get("scene_summary_bm") or "")
                parts: List[str] = []
                if objs:
                    parts.append(f"Objek: {objs}")
                if v_txt and v_txt.lower() != "none":
                    parts.append(f"Teks OCR: '{v_txt}'")
                if s_bm:
                    parts.append(f"Ringkasan: {s_bm}")
                if parts:
                    notes.append(f"Gambar {idx}: " + " | ".join(parts))

            return {
                "vlm_calls": vlm_calls,
                "items": items,
                "ocr_summary": " ; ".join(notes),
            }
        finally:
            if auto_unload:
                self.unload()


mastodon_vision_ocr = MastodonSourceVisionOCR()


if __name__ == "__main__":
    print("M07_mastodon_vision_ocr sedia digunakan oleh M11 (384px | 2500 token | Max 2 Gambar).")
