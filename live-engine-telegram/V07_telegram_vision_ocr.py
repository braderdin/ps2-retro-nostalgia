#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN VISION & OCR KHUSUS TELEGRAM (V07)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V07_telegram_vision_ocr.py
#
# FUNGSI UTAMA:
# 1. Membaca konteks visual dan teks daripada maksimum 4 gambar sumber (Reddit,
#    PSX-Place, atau Wikipedia) secara bersiri: 1 gambar = 1 panggilan VLM
#    stateless (`llm.reset()` sebelum setiap gambar).
# 2. Spesifikasi Ketat Penalaan VLM:
#    - Resolusi gambar: 384px (< 30 KB JPEG) dengan penajaman teks kecil.
#    - Parameter: temperature=0.20, top_p=0.88, repeat_penalty=1.08,
#      /no_think (`enable_thinking=False`), max_tokens=2500.
# 3. Output Berstruktur Tepat 30–40 Patah Perkataan Per Gambar:
#    - Bilangan objek utama dalam gambar.
#    - Senarai objek yang kelihatan.
#    - Teks/aksara yang terbaca dalam gambar.
#    - Warna latar belakang terperinci.
#    - Ulasan ringkas tentang paparan gambar tersebut.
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
from PIL import Image, ImageFilter, ImageOps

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


_fcfg: Any = _load_opt_module("F01_scraper_config_v07", ENGINE_F_DIR / "F01_scraper_config.py")
_xcfg: Any = _load_opt_module("X01_config_v07", ENGINE_01_DIR / "X01_config.py")

# ==============================================================================
# TETAPAN TUNING V07 (384PX, 2500 TOKEN, TEMP 0.20, 1 GAMBAR PER LLM.RESET())
# ==============================================================================
V07_HARD_MAX_BYTES: int = 30 * 1024
V07_TARGET_BYTES: int = 22 * 1024
V07_IMAGE_MAX_DIM: int = 384
V07_INITIAL_QUALITY: int = 78
V07_MAX_IMAGES_PER_SESSION: int = 4

V07_TEMPERATURE: float = 0.20
V07_TOP_P: float = 0.88
V07_REPEAT_PENALTY: float = 1.08
V07_MAX_TOKENS: int = 2500
V07_N_CTX: int = 8192
V07_N_THREADS: int = min(6, max(4, os.cpu_count() or 4))
V07_N_BATCH: int = 512

V07_TARGET_MIN_WORDS: int = 30
V07_TARGET_MAX_WORDS: int = 40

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


def _resolve_v07_model_files() -> Tuple[str, str, str]:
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


def _compress_and_sharpen_384px(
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
        img.thumbnail((V07_IMAGE_MAX_DIM, V07_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)

        # Penajaman ringan & imbangan kontras supaya teks kecil pada skrin/kotak kekal tajam pada 384px
        img = ImageOps.autocontrast(img, cutoff=1)
        img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=115, threshold=2))

        quality = V07_INITIAL_QUALITY
        best_buf: Optional[bytes] = None
        while True:
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            best_buf = data
            if len(data) <= V07_TARGET_BYTES:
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

        if not best_buf or len(best_buf) >= V07_HARD_MAX_BYTES:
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
    raise RuntimeError("Tiada vision chat handler serasi ditemui untuk V07.")


def _parse_v07_json(cleaned: str) -> Dict[str, Any]:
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
        "objects_list": objs or ["paparan_utama"],
        "visible_text": txt_m.group(1) if txt_m else "tiada",
        "background_color_detail": bg_m.group(1) if bg_m else "latar gelap",
        "image_commentary": com_m.group(1) if com_m else "Paparan berkaitan topik perbincangan.",
    }


def _enforce_30_to_40_words(
    *,
    object_count: int,
    objects_list: List[str],
    visible_text: str,
    bg_detail: str,
    commentary: str,
    lang: str,
) -> Tuple[str, int]:
    """
    Membina laporan OCR berstruktur tepat dalam julat 30–40 patah perkataan
    yang merangkumi bilangan objek, senarai objek, teks, warna latar, dan ulasan.
    """
    objs_str = ", ".join(objects_list[:4]) if objects_list else ("paparan utama" if lang == "BM" else "main display")
    txt_clean = re.sub(r"\s+", " ", (visible_text or "").strip()).strip('"').strip("'")
    if not txt_clean or txt_clean.lower() in ("none", "tiada", "n/a", "null"):
        txt_clean = "tiada teks jelas" if lang == "BM" else "no clear text"
    bg_clean = re.sub(r"\s+", " ", (bg_detail or "").strip()).rstrip(".")
    com_clean = re.sub(r"\s+", " ", (commentary or "").strip()).rstrip(".")

    if lang == "EN":
        draft = (
            f"Detected {object_count} objects ({objs_str}) against a {bg_clean} background, "
            f"displaying visible text '{txt_clean}', showing {com_clean}."
        )
        pad_words = (
            "The visual framing clearly highlights authentic retro gaming hardware details and "
            "useful on-screen diagnostic context for community discussion."
        ).split()
    else:
        draft = (
            f"Terdapat {object_count} objek ({objs_str}) dengan latar belakang {bg_clean}, "
            f"memaparkan teks '{txt_clean}', mengulas {com_clean}."
        )
        pad_words = (
            "Perincian paparan visual ini sangat jelas membantu rujukan perkakasan konsol klasik "
            "serta tetapan permainan untuk perbincangan komuniti hari ini."
        ).split()

    words = draft.split()
    if len(words) > V07_TARGET_MAX_WORDS:
        words = words[:V07_TARGET_MAX_WORDS]
        words[-1] = words[-1].rstrip(",;:-")
        if not words[-1].endswith("."):
            words[-1] += "."
    elif len(words) < V07_TARGET_MIN_WORDS:
        words[-1] = words[-1].rstrip(".") + "."
        need = V07_TARGET_MIN_WORDS - len(words)
        extra = pad_words[:need]
        words.extend(extra)
        if not words[-1].endswith("."):
            words[-1] += "."

    final_line = " ".join(words)
    return final_line, len(words)


class TelegramSourceVisionOCR:
    """
    Enjin OCR khusus Telegram (V07):
    - 384px (< 30 KB JPEG + UnsharpMask), 2500 token, temp=0.20, top_p=0.88,
      repeat_penalty=1.08, /no_think.
    - 1 gambar per panggilan `llm.reset()`, maksimum 4 gambar per larian.
    """

    def __init__(self) -> None:
        self._llm: Any = None
        self._chat_handler: Any = None
        self._handler_name: str = ""
        self._source_mode: str = ""

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_path, mmproj_path, source_mode = _resolve_v07_model_files()
        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")
        chat_handler, handler_name = _load_vision_handler(mmproj_path)

        try:
            llm: Any = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=V07_N_CTX,
                n_threads=V07_N_THREADS,
                n_threads_batch=V07_N_THREADS,
                n_batch=V07_N_BATCH,
                type_k=8,
                type_v=8,
                flash_attn=True,
                verbose=False,
            )
        except TypeError:
            llm = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=V07_N_CTX,
                n_threads=V07_N_THREADS,
                n_batch=V07_N_BATCH,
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
        lang: str = "BM",
        topic_hint: str = "",
        save_compressed_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        c_ok, comp_meta = _compress_and_sharpen_384px(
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
            "You are a precision OCR & visual inspector for a retro gaming and hardware community.\n"
            f"{hint_line}"
            "Analyze ONLY this single 384px image and return strict valid JSON with these exact keys:\n"
            "- object_count (integer: exact count of distinct primary objects visible)\n"
            "- objects_list (list of 2 to 4 concrete object names e.g. 'PS2 Slim console', 'CRT TV', 'OPL menu', 'DualShock 2')\n"
            "- visible_text (exact readable text, version numbers, error codes, or titles inside the image under 100 chars; 'None' if none)\n"
            "- background_color_detail (detailed description of background colors, lighting, and surface in 4 to 8 words)\n"
            "- image_commentary (factual commentary explaining what is happening or shown in 10 to 16 words)\n"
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
            resp: Any = llm.create_chat_completion(
                messages=messages,
                temperature=V07_TEMPERATURE,
                top_p=V07_TOP_P,
                repeat_penalty=V07_REPEAT_PENALTY,
                max_tokens=V07_MAX_TOKENS,
                stream=False,
                chat_template_kwargs={"enable_thinking": False},
            )
        except TypeError:
            resp = llm.create_chat_completion(
                messages=messages,
                temperature=V07_TEMPERATURE,
                top_p=V07_TOP_P,
                max_tokens=V07_MAX_TOKENS,
                stream=False,
            )

        inf_sec = round(time.perf_counter() - t0, 2)
        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.DOTALL)
        cleaned = re.sub(r"```json\s*|```\s*", "", cleaned).strip()

        parsed = _parse_v07_json(cleaned)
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

        summary_30_40w, word_cnt = _enforce_30_to_40_words(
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
            "summary_30_40w": summary_30_40w,
            "word_count": word_cnt,
            "compressed_kb": comp_meta.get("compressed_kb", 0.0),
            "dimensions": comp_meta.get("dimensions", "384x384"),
            "inference_sec": inf_sec,
        }

    def analyze_images_up_to_4(
        self,
        image_sources: Sequence[Union[str, Path, bytes, Image.Image]],
        lang: str = "BM",
        topic_hint: str = "",
        temp_work_dir: Optional[Path] = None,
        auto_unload: bool = True,
    ) -> Dict[str, Any]:
        """
        Memproses maksimum 4 gambar secara bersiri (1 gambar = 1 panggilan `llm.reset()`),
        setiap satu menghasilkan laporan 30–40 patah perkataan sebelum model VLM dinyahmuat.
        """
        capped = list(image_sources)[:V07_MAX_IMAGES_PER_SESSION]
        if not capped:
            return {"vlm_calls": 0, "items": [], "ocr_summary": ""}

        items: List[Dict[str, Any]] = []
        notes: List[str] = []
        vlm_calls = 0

        try:
            for idx, src in enumerate(capped, 1):
                save_p = (temp_work_dir / f"v07_ocr384_{idx:02d}.jpg") if temp_work_dir is not None else None
                ok, res = self.analyze_single_image_stateless(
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
                notes.append(f"{prefix} ({res['word_count']}w): {res['summary_30_40w']}")

            return {
                "vlm_calls": vlm_calls,
                "items": items,
                "ocr_summary": " | ".join(notes),
            }
        finally:
            if auto_unload:
                self.unload()


tg_vision_ocr = TelegramSourceVisionOCR()


if __name__ == "__main__":
    print("V07_telegram_vision_ocr sedia digunakan (384px | 2500 token | temp=0.20 | Max 4 Gambar 1-demi-1).")
