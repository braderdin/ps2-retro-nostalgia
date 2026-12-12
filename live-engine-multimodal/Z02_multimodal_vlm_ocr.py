#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL ENJIN VLM & OCR STATELESS (Z02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z02_multimodal_vlm_ocr.py
# MODEL : Qwen3.5-4B-Q4_K_M.gguf + mmproj-F16.gguf
# SPEK  : 384px (< 30 KB JPEG), temp=0.20, top_p=0.88, repeat_penalty=1.08,
#         /no_think, max_tokens=2500, 1 gambar per llm.reset() (max 4 gambar),
#         output tepat 40 patah perkataan (bilangan objek, senarai objek, teks,
#         dan warna latar belakang terperinci).
# ==============================================================================

# [PENANDA FUNGSI: Z02_01_AUTO_VENV_DAN_IMPORT]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import base64
import gc
import html
import importlib
import json
import re
import time
from io import BytesIO
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import requests
from PIL import Image, ImageFilter, ImageOps

MULTIMODAL_DIR = _THIS_FILE.parent
PROMPTS_DIR = MULTIMODAL_DIR / "prompts"
EXP_DIR = MULTIMODAL_DIR / "exp"

# [PENANDA FUNGSI: Z02_02_TETAPAN_OCR_384PX_40_PERKATAAN]
Z02_HARD_MAX_BYTES: int = 30 * 1024
Z02_TARGET_BYTES: int = 22 * 1024
Z02_IMAGE_MAX_DIM: int = 384
Z02_INITIAL_QUALITY: int = 78
Z02_MAX_IMAGES_PER_SESSION: int = 4

Z02_TEMPERATURE: float = 0.20
Z02_TOP_P: float = 0.88
Z02_REPEAT_PENALTY: float = 1.08
Z02_MAX_TOKENS: int = 2500
Z02_N_CTX: int = 8192
Z02_N_THREADS: int = min(6, max(4, os.cpu_count() or 4))
Z02_N_BATCH: int = 512
Z02_ENABLE_THINKING: bool = False

Z02_EXACT_WORD_COUNT: int = 40

HF_DEFAULT_REPO_ID: str = "unsloth/Qwen3.5-4B-GGUF"
HF_DEFAULT_MODEL_FILE: str = "Qwen3.5-4B-Q4_K_M.gguf"
HF_DEFAULT_MMPROJ_FILE: str = "mmproj-F16.gguf"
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

HTTP_IMAGE_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


# [PENANDA FUNGSI: Z02_03_PENGESAN_MODEL_DAN_MMPROJ]
def resolve_z02_vlm_files() -> Tuple[str, str, str]:
    """Mengesan fail Qwen3.5-4B-Q4_K_M.gguf dan mmproj-F16.gguf di folder model tempatan."""
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))
    local_model = local_dir / HF_DEFAULT_MODEL_FILE
    local_mmproj = local_dir / HF_DEFAULT_MMPROJ_FILE

    if (
        local_model.exists()
        and local_mmproj.exists()
        and local_model.stat().st_size > 100 * 1024 * 1024
        and local_mmproj.stat().st_size > 50 * 1024 * 1024
    ):
        return str(local_model), str(local_mmproj), "LOCAL_DISK"

    return HF_DEFAULT_MODEL_FILE, HF_DEFAULT_MMPROJ_FILE, "HF_HUB_CACHE"


# [PENANDA FUNGSI: Z02_04_PEMAMPAT_DAN_PENAJAM_IMEJ_384PX]
def compress_and_sharpen_384px(
    source: Union[str, Path, bytes, Image.Image],
    save_path: Optional[Union[str, Path]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Mengecilkan gambar kepada 384px, menajamkan teks kecil, dan memampatkan JPEG < 30 KB."""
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
        img.thumbnail((Z02_IMAGE_MAX_DIM, Z02_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)

        img = ImageOps.autocontrast(img, cutoff=1)
        img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=115, threshold=2))

        quality = Z02_INITIAL_QUALITY
        best_buf: Optional[bytes] = None
        while True:
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            best_buf = data
            if len(data) <= Z02_TARGET_BYTES:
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

        if not best_buf or len(best_buf) >= Z02_HARD_MAX_BYTES:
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


# [PENANDA FUNGSI: Z02_05_PENGHURAI_JSON_DAN_PENYELARAS_40_PERKATAAN_KEMAS]
class _SuppressCppStderr:
    """Menyenyapkan log teknikal C++ sementara supaya paparan Rich kekal bersih."""
    def __enter__(self) -> "_SuppressCppStderr":
        self._stderr_fd = sys.stderr.fileno()
        self._saved_fd = os.dup(self._stderr_fd)
        self._devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(self._devnull, self._stderr_fd)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        os.dup2(self._saved_fd, self._stderr_fd)
        os.close(self._saved_fd)
        os.close(self._devnull)


def _load_vision_handler(mmproj_path: str) -> Tuple[Any, str]:
    chat_fmt: Any = importlib.import_module("llama_cpp.llama_chat_format")
    for name in ("Qwen3VLChatHandler", "Qwen25VLChatHandler", "Qwen2VLChatHandler", "Llava15ChatHandler"):
        cls = getattr(chat_fmt, name, None)
        if cls is not None:
            try:
                with _SuppressCppStderr():
                    return cls(clip_model_path=mmproj_path, verbose=False), name
            except Exception:
                continue
    raise RuntimeError("Tiada vision chat handler serasi ditemui untuk Z02.")


def _parse_ocr_json(cleaned: str) -> Dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return dict(obj)
        except Exception:
            pass

    cnt_m = re.search(r'"object_count"\s*:\s*(\d+)', cleaned)
    txt_m = re.search(r'"visible_text"\s*:\s*"([^"]*)"', cleaned)
    bg_m = re.search(r'"background_color_detail"\s*:\s*"([^"]*)"', cleaned)
    com_m = re.search(r'"image_commentary"\s*:\s*"([^"]*)"', cleaned)
    objs: List[str] = []
    obj_m = re.search(r'"objects_list"\s*:\s*\[([^\]]*)', cleaned)
    if obj_m:
        objs = list(dict.fromkeys(x.strip() for x in re.findall(r'"([^"]+)"', obj_m.group(1)) if x.strip()))[:5]

    return {
        "object_count": int(cnt_m.group(1)) if cnt_m else max(1, len(objs)),
        "objects_list": objs or ["paparan utama"],
        "visible_text": txt_m.group(1) if txt_m else "tiada",
        "background_color_detail": bg_m.group(1) if bg_m else "latar gelap",
        "image_commentary": com_m.group(1) if com_m else "Paparan visual berkaitan jalan cerita.",
    }


def enforce_exact_40_words(
    *,
    object_count: int,
    objects_list: List[str],
    visible_text: str,
    bg_detail: str,
    commentary: str,
    lang: str = "BM",
) -> Tuple[str, int]:
    """Menyelaras laporan OCR tepat 40 patah perkataan tanpa pengulangan frasa atau ayat tergantung."""
    objs_str = ", ".join(objects_list[:4]) if objects_list else ("paparan utama" if lang == "BM" else "main display")
    txt_clean = re.sub(r"\s+", " ", (visible_text or "").strip()).strip('"').strip("'")
    if not txt_clean or txt_clean.lower() in ("none", "tiada", "n/a", "null"):
        txt_clean = "tiada teks jelas" if lang == "BM" else "no clear text"

    bg_clean = re.sub(r"\s+", " ", (bg_detail or "").strip()).rstrip(".")
    bg_clean = re.sub(r"^(latar\s+belakang|background)\s+", "", bg_clean, flags=re.IGNORECASE).strip()
    if bg_clean:
        bg_clean = bg_clean[0].lower() + bg_clean[1:]

    com_clean = re.sub(r"\s+", " ", (commentary or "").strip()).rstrip(".")
    if com_clean:
        com_clean = com_clean[0].lower() + com_clean[1:]

    if lang == "EN":
        draft = (
            f"Detected {object_count} objects ({objs_str}) against a {bg_clean} background, "
            f"displaying visible text '{txt_clean}', showing {com_clean}."
        )
        pad_phrases = [
            "The composition maintains clear visual framing.",
            "Color contrast and character details remain sharp.",
            "Scene elements align accurately with the story.",
            "Lighting tones enhance overall visual clarity.",
        ]
    else:
        draft = (
            f"Terdapat {object_count} objek ({objs_str}) berlatarbelakangkan {bg_clean}, "
            f"memaparkan teks '{txt_clean}', yang menunjukkan {com_clean}."
        )
        pad_phrases = [
            "Komposisi paparan visual kelihatan sangat kemas.",
            "Kontras warna dan perincian watak amat jelas.",
            "Susunan elemen selari dengan jalan cerita.",
            "Pencahayaan latar mengukuhkan suasana babak ini.",
        ]

    words = draft.split()
    if len(words) > Z02_EXACT_WORD_COUNT:
        words = words[:Z02_EXACT_WORD_COUNT]
        words[-1] = words[-1].rstrip(",;:-")
        if not words[-1].endswith("."):
            words[-1] += "."
    elif len(words) < Z02_EXACT_WORD_COUNT:
        if not words[-1].endswith("."):
            words[-1] += "."
        for phrase in pad_phrases:
            p_words = phrase.split()
            rem = Z02_EXACT_WORD_COUNT - len(words)
            if rem <= 0:
                break
            if len(p_words) <= rem:
                words.extend(p_words)
            else:
                words.extend(p_words[:rem])
                words[-1] = words[-1].rstrip(",;:-") + "."
                break

    final_line = " ".join(words)
    return final_line, len(words)


# [PENANDA FUNGSI: Z02_06_KELAS_ENJIN_VLM_OCR_STATELESS]
class MultimodalStatelessVLMOCR:
    """
    Enjin Z02 untuk pemeriksaan OCR & visual menggunakan Qwen3.5-4B + mmproj-F16.
    1 Gambar = 1 Panggilan `llm.reset()` (maksimum 4 gambar dipanggil 4 kali bersiri).
    """

    def __init__(self) -> None:
        self._llm: Any = None
        self._chat_handler: Any = None
        self._handler_name: str = ""
        self._source_mode: str = "UNLOADED"

    def get_settings_summary(self) -> Dict[str, Any]:
        model_ref, mmproj_ref, mode = resolve_z02_vlm_files()
        return {
            "module": "Z02_multimodal_vlm_ocr",
            "n_ctx": Z02_N_CTX,
            "max_tokens": Z02_MAX_TOKENS,
            "temperature": Z02_TEMPERATURE,
            "top_p": Z02_TOP_P,
            "repeat_penalty": Z02_REPEAT_PENALTY,
            "enable_thinking": Z02_ENABLE_THINKING,
            "image_max_dim_px": Z02_IMAGE_MAX_DIM,
            "image_hard_max_kb": round(Z02_HARD_MAX_BYTES / 1024.0, 1),
            "exact_ocr_word_count": Z02_EXACT_WORD_COUNT,
            "max_images_per_session": Z02_MAX_IMAGES_PER_SESSION,
            "stateless_reset_per_image": True,
            "model_ref": model_ref,
            "mmproj_ref": mmproj_ref,
            "source_mode": mode,
            "exp_dir": str(EXP_DIR),
        }

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_path, mmproj_path, source_mode = resolve_z02_vlm_files()
        if source_mode != "LOCAL_DISK":
            hf_hub: Any = importlib.import_module("huggingface_hub")
            hf_hub_download: Any = getattr(hf_hub, "hf_hub_download")
            token = os.getenv("HF_TOKEN") or None
            model_path = str(hf_hub_download(repo_id=HF_DEFAULT_REPO_ID, filename=model_path, token=token))
            mmproj_path = str(hf_hub_download(repo_id=HF_DEFAULT_REPO_ID, filename=mmproj_path, token=token))

        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")
        chat_handler, handler_name = _load_vision_handler(mmproj_path)

        try:
            llm: Any = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=Z02_N_CTX,
                n_threads=Z02_N_THREADS,
                n_threads_batch=Z02_N_THREADS,
                n_batch=Z02_N_BATCH,
                type_k=8,
                type_v=8,
                flash_attn=True,
                verbose=False,
            )
        except TypeError:
            llm = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=Z02_N_CTX,
                n_threads=Z02_N_THREADS,
                n_batch=Z02_N_BATCH,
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
        self._source_mode = "UNLOADED"
        gc.collect()

    def analyze_single_image(
        self,
        image_source: Union[str, Path, bytes, Image.Image],
        image_index: int = 1,
        lang: str = "BM",
        topic_hint: str = "",
        save_compressed_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Memproses tepat 1 gambar (384px) dengan `llm.reset()` dan output 40 patah perkataan."""
        c_ok, comp_meta = compress_and_sharpen_384px(
            source=image_source,
            save_path=save_compressed_path,
        )
        if not c_ok:
            return False, {"error": str(comp_meta.get("error") or "Gagal memampatkan gambar 384px.")}

        llm = self.ensure_loaded()
        if hasattr(llm, "reset"):
            llm.reset()

        hint_line = f"Topic Context: {topic_hint.strip()[:260]}\n" if topic_hint.strip() else ""
        target_lang_note = (
            "Write `background_color_detail` and `image_commentary` in natural Bahasa Melayu Malaysia."
            if lang == "BM"
            else "Write `background_color_detail` and `image_commentary` in natural English."
        )

        prompt_text = (
            "You are a precision OCR & visual inspector.\n"
            f"{hint_line}"
            "Analyze ONLY this single 384px image and return strict valid JSON with these exact keys:\n"
            "- object_count (integer: exact count of distinct primary objects visible)\n"
            "- objects_list (list of 2 to 4 concrete object names)\n"
            "- visible_text (exact readable text, numbers, labels, or codes inside the image; 'None' if none)\n"
            "- background_color_detail (detailed description of background colors, lighting, and surface in 5 to 8 words)\n"
            "- image_commentary (factual commentary explaining what is shown in 10 to 16 words)\n"
            f"{target_lang_note}\n"
            "/no_think\nOutput strict valid JSON only without thinking or markdown fences."
        )

        messages = [
            {
                "role": "system",
                "content": "/no_think\nYou are a factual OCR & visual extractor. Output strict valid JSON only without thinking.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": comp_meta["data_url"]}},
                    {"type": "text", "text": "Extract the 5-field OCR JSON now."},
                ],
            },
        ]

        t0 = time.perf_counter()
        try:
            with _SuppressCppStderr():
                resp: Any = llm.create_chat_completion(
                messages=messages,
                temperature=Z02_TEMPERATURE,
                top_p=Z02_TOP_P,
                repeat_penalty=Z02_REPEAT_PENALTY,
                max_tokens=Z02_MAX_TOKENS,
                stream=False,
                    chat_template_kwargs={"enable_thinking": False},
                )
        except TypeError:
            with _SuppressCppStderr():
                resp = llm.create_chat_completion(
                messages=messages,
                temperature=Z02_TEMPERATURE,
                top_p=Z02_TOP_P,
                    max_tokens=Z02_MAX_TOKENS,
                    stream=False,
                )

        inf_sec = round(time.perf_counter() - t0, 2)
        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.DOTALL)
        cleaned = re.sub(r"```json\s*|```\s*", "", cleaned).strip()

        parsed = _parse_ocr_json(cleaned)
        objs_raw = parsed.get("objects_list")
        if isinstance(objs_raw, list):
            objs = [str(x).strip() for x in objs_raw if str(x).strip()][:4]
        elif isinstance(objs_raw, str):
            objs = [x.strip() for x in objs_raw.split(",") if x.strip()][:4]
        else:
            objs = ["paparan_utama"]

        try:
            obj_cnt = max(1, int(parsed.get("object_count") or len(objs)))
        except Exception:
            obj_cnt = max(1, len(objs))

        vis_text = str(parsed.get("visible_text") or "None").strip() or "None"
        bg_detail = str(parsed.get("background_color_detail") or "").strip()
        commentary = str(parsed.get("image_commentary") or "").strip()

        summary_40w, word_cnt = enforce_exact_40_words(
            object_count=obj_cnt,
            objects_list=objs,
            visible_text=vis_text,
            bg_detail=bg_detail,
            commentary=commentary,
            lang=lang,
        )

        return True, {
            "image_number": image_index,
            "object_count": obj_cnt,
            "objects_list": objs,
            "visible_text": vis_text,
            "background_color_detail": bg_detail,
            "image_commentary": commentary,
            "summary_40w": summary_40w,
            "word_count": word_cnt,
            "compressed_kb": comp_meta.get("compressed_kb", 0.0),
            "dimensions": comp_meta.get("dimensions", "384x384"),
            "inference_sec": inf_sec,
        }

    def analyze_batch_up_to_4(
        self,
        image_sources: Sequence[Union[str, Path, bytes, Image.Image]],
        lang: str = "BM",
        topic_hint: str = "",
        temp_work_dir: Optional[Path] = None,
        auto_unload: bool = True,
    ) -> Dict[str, Any]:
        """Memanggil `analyze_single_image` secara bersiri 1-demi-1 (maksimum 4 gambar = 4 panggilan)."""
        capped = list(image_sources)[:Z02_MAX_IMAGES_PER_SESSION]
        if not capped:
            return {"vlm_calls": 0, "items": [], "ocr_summary": ""}

        items: List[Dict[str, Any]] = []
        notes: List[str] = []
        vlm_calls = 0

        try:
            for idx, src in enumerate(capped, 1):
                save_p = (temp_work_dir / f"z02_ocr384_{idx:02d}.jpg") if temp_work_dir is not None else None
                ok, res = self.analyze_single_image(
                    image_source=src,
                    image_index=idx,
                    lang=lang,
                    topic_hint=topic_hint,
                    save_compressed_path=save_p,
                )
                if not ok:
                    continue

                vlm_calls += 1
                items.append(res)
                prefix = f"Image {idx}" if lang == "EN" else f"Gambar {idx}"
                notes.append(f"{prefix} ({res['word_count']}w): {res['summary_40w']}")

            return {
                "vlm_calls": vlm_calls,
                "items": items,
                "ocr_summary": " | ".join(notes),
            }
        finally:
            if auto_unload:
                self.unload()


# [PENANDA FUNGSI: Z02_07_SINGLETON_DAN_CLI_DRYRUN]
z02_vlm_ocr = MultimodalStatelessVLMOCR()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z02: Enjin VLM & OCR Stateless (384px | 40 Perkataan)")
    parser.add_argument("--dry-run", action="store_true", help="Papar ringkasan tetapan tanpa memuatkan model VLM.")
    args = parser.parse_args()
    print(json.dumps(z02_vlm_ocr.get_settings_summary(), indent=2, ensure_ascii=False))
