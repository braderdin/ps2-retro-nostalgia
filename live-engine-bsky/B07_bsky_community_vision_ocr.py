#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN VISION & OCR KOMUNITI BLUESKY (B07)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-bsky/B07_bsky_community_vision_ocr.py
#
# FUNGSI UTAMA:
# 1. Modul OCR khusus untuk enjin balasan komuniti Bluesky (B24):
#    - Memproses maksimum 2 gambar / snapshot bagi setiap pos pada resolusi 384px (< 30 KB).
#    - 1 Gambar = 1 Panggilan VLM stateless (`llm.reset()` wajib sebelum setiap
#      gambar) dalam mod pantas tanpa thinking (`max_tokens=1000`, `/no_think`).
#    - Menyokong snapshot video (maksimum 1 video -> 2 snapshot @ 384px) serta
#      ekstraksi imej / snapshot kad pautan luaran (`384px`).
# 2. Penapis Keselamatan Visual (`is_safe_to_reply`):
#    - Mengesan dan menolak gambar berunsur kemalangan, kecederaan/hospital,
#      kematian/jenazah, politik, jenayah, peperangan, atau kandungan lucah/judi.
# 3. Pengkelasan Visual Komuniti Harian Malaysia:
#    - Mengenal pasti objek utama, teks pada gambar (`visible_text`), dan
#      ringkasan fakta 1 ayat dalam Bahasa Melayu Malaysia (`scene_summary_bm`).
# ==============================================================================

import base64
import gc
import hashlib
import html
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import urljoin

import requests
from PIL import Image

# ==============================================================================
# KONFIGURASI LALUAN & MODUL SOKONGAN B07
# ==============================================================================
CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
LIVE_ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"

for _p in (CURRENT_DIR, PROJECT_ROOT, LIVE_ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_opt_module(mod_name: str, path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


cfg: Any = _load_opt_module("X01_config", LIVE_ENGINE_01_DIR / "X01_config.py")
_x07: Any = _load_opt_module("X07_vision_ocr_analyzer", LIVE_ENGINE_01_DIR / "X07_vision_ocr_analyzer.py")

# ==============================================================================
# KONFIGURASI TUNING VISION & OCR KHUSUS B24 (384PX, 1000 TOKEN, TANPA THINKING)
# ==============================================================================
B07_HARD_MAX_BYTES: int = 30 * 1024
B07_TARGET_BYTES: int = 22 * 1024
B07_IMAGE_MAX_DIM: int = 384
B07_INITIAL_QUALITY: int = 76
B07_MAX_IMAGES_PER_POST: int = 2

B07_TEMPERATURE: float = 0.20
B07_TOP_P: float = 0.88
B07_REPEAT_PENALTY: float = 1.18
B07_MAX_TOKENS: int = 1000
B07_N_CTX: int = 3072
B07_N_THREADS: int = min(6, max(4, os.cpu_count() or 4))
B07_N_BATCH: int = 512
B07_KV_CACHE_TYPE: int = 8
B07_FLASH_ATTN: bool = True

HF_DEFAULT_REPO_ID: str = "unsloth/Qwen3.5-4B-GGUF"
HF_DEFAULT_MODEL_FILE: str = "Qwen3.5-4B-Q4_K_M.gguf"
HF_DEFAULT_MMPROJ_FILE: str = "mmproj-F16.gguf"

VALID_B07_CATEGORIES = {
    "makanan_minuman",
    "gaming_retro",
    "parcel_shopping",
    "kucing_haiwan",
    "automotif_gajet",
    "sukan_riadah",
    "suasana_harian",
}

_RE_UNSAFE_VISUAL_TERMS = re.compile(
    r"\b(?:"
    r"accident|crash|wreck|collision|ambulance|hospital|ward|blood|injury|injured|corpse|funeral|grave|cemetery|"
    r"kemalangan|nahas|rempuh|darah|cedera|ambulans|hospital|wad|jenazah|kubur|kematian|maut|meninggal|takziah|"
    r"politician|election|campaign|rally|parliament|protest|riot|police|arrest|handcuff|court|prison|crime|"
    r"politik|pilihan\s*raya|kempen|ceramah|parlimen|rusuhan|polis|gari|mahkamah|penjara|jenayah|rasuah|"
    r"war|bomb|weapon|gun|missile|military|explosion|perang|bom|senjata|letupan|tentera|"
    r"nsfw|nude|nudity|porn|sexy|lingerie|gambling|casino|slot|lucah|bogel|judi|kasino"
    r")\b",
    re.IGNORECASE,
)

HTTP_IMAGE_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

HTTP_WEBPAGE_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ms-MY,ms;q=0.9,en-US;q=0.8,en;q=0.7",
}

_SKIP_BINARY_EXTS: Tuple[str, ...] = (
    ".pdf", ".zip", ".rar", ".7z", ".tar", ".gz", ".mp4", ".mkv", ".avi",
    ".mov", ".webm", ".mp3", ".wav", ".ogg", ".exe", ".apk", ".dmg", ".iso",
)


# ==============================================================================
# PEMUAT MODEL GGUF & PEMAMPAT IMEJ 384PX
# ==============================================================================
def _resolve_b07_model_files() -> Tuple[str, str, str]:
    if _x07 is not None and hasattr(_x07, "resolve_vision_model_files"):
        return _x07.resolve_vision_model_files()

    repo_id = HF_DEFAULT_REPO_ID
    model_file = HF_DEFAULT_MODEL_FILE
    mmproj_file = HF_DEFAULT_MMPROJ_FILE
    local_dir = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", "/home/braderdin/X-HF-model-gguf"))

    if cfg is not None and hasattr(cfg, "resolve_gguf_paths"):
        info = cfg.resolve_gguf_paths()
        repo_id = info.get("repo_id", repo_id)
        if info.get("model_path"):
            local_model = Path(info["model_path"])
            model_file = local_model.name or model_file
        else:
            local_model = local_dir / model_file
        if info.get("mmproj_path"):
            local_mmproj = Path(info["mmproj_path"])
            mmproj_file = local_mmproj.name or mmproj_file
        else:
            local_mmproj = local_dir / mmproj_file
    else:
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
    if _x07 is not None and hasattr(_x07, "compress_image_under_30kb"):
        return _x07.compress_image_under_30kb(
            source=source,
            save_path=save_path,
            target_bytes=B07_TARGET_BYTES,
            initial_max_dim=B07_IMAGE_MAX_DIM,
            initial_quality=B07_INITIAL_QUALITY,
        )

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
        img.thumbnail((B07_IMAGE_MAX_DIM, B07_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)

        quality = B07_INITIAL_QUALITY
        best_buf: Optional[bytes] = None
        while True:
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            best_buf = data
            if len(data) <= B07_TARGET_BYTES:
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

        if not best_buf or len(best_buf) >= B07_HARD_MAX_BYTES:
            return False, {"error": "Gagal memampatkan imej di bawah 30 KB."}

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
    if _x07 is not None and hasattr(_x07, "load_vision_chat_handler"):
        return _x07.load_vision_chat_handler(mmproj_path)

    chat_fmt: Any = importlib.import_module("llama_cpp.llama_chat_format")
    for name in ("Qwen3VLChatHandler", "Qwen25VLChatHandler", "Qwen2VLChatHandler", "Llava15ChatHandler"):
        cls = getattr(chat_fmt, name, None)
        if cls is not None:
            try:
                return cls(clip_model_path=mmproj_path, verbose=False), name
            except Exception:
                continue
    raise RuntimeError("Tiada vision chat handler serasi ditemui.")


# ==============================================================================
# PENGEKSTRAK SNAPSHOT VIDEO (MAX 1 VIDEO = 2 SNAPSHOT @ 384PX) & PAUTAN LUAR
# ==============================================================================
def extract_video_snapshots_384px(
    playlist_url: str,
    thumbnail_url: str,
    temp_work_dir: Path,
    max_snapshots: int = 2,
) -> List[Dict[str, Any]]:
    cap = max(1, min(B07_MAX_IMAGES_PER_POST, int(max_snapshots)))
    temp_work_dir.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []
    seen_hashes: set = set()

    ffmpeg_bin = shutil.which("ffmpeg")
    clean_playlist = html.unescape(str(playlist_url or "")).strip().replace("&amp;", "&")
    clean_thumb = html.unescape(str(thumbnail_url or "")).strip().replace("&amp;", "&")

    if ffmpeg_bin and clean_playlist.startswith(("http://", "https://")):
        seek_candidates = ["1.2", "6.5", "2.8"]
        for seek_sec in seek_candidates:
            if len(results) >= cap:
                break
            out_snap = temp_work_dir / f"vid_snap_{len(results) + 1:02d}.jpg"
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-user_agent",
                HTTP_WEBPAGE_HEADERS["User-Agent"],
                "-ss",
                seek_sec,
                "-i",
                clean_playlist,
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({B07_IMAGE_MAX_DIM},iw)':'min({B07_IMAGE_MAX_DIM},ih)':force_original_aspect_ratio=decrease",
                "-q:v",
                "4",
                str(out_snap),
            ]
            try:
                subprocess.run(cmd, timeout=22, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if out_snap.exists() and out_snap.stat().st_size > 512:
                    raw_b = out_snap.read_bytes()
                    digest = hashlib.sha256(raw_b).hexdigest()
                    if digest in seen_hashes:
                        out_snap.unlink(missing_ok=True)
                        continue
                    seen_hashes.add(digest)
                    idx_no = len(results) + 1
                    results.append(
                        {
                            "source": out_snap,
                            "kind": "video_snapshot",
                            "label": f"Video Snapshot {idx_no}",
                        }
                    )
            except Exception:
                out_snap.unlink(missing_ok=True)
                continue

    if not results and clean_thumb.startswith(("http://", "https://")):
        results.append(
            {
                "source": clean_thumb,
                "kind": "video_thumb",
                "label": "Video Snapshot 1",
            }
        )

    return results[:cap]


def _extract_og_image_from_html(html_text: str, base_url: str) -> str:
    patterns = (
        r'<meta[^>]+(?:property|name)\s*=\s*["\'](?:og:image|og:image:secure_url|twitter:image|twitter:image:src)["\'][^>]+content\s*=\s*["\']([^"\']+)["\']',
        r'<meta[^>]+content\s*=\s*["\']([^"\']+)["\'][^>]+(?:property|name)\s*=\s*["\'](?:og:image|og:image:secure_url|twitter:image|twitter:image:src)["\']',
    )
    for pat in patterns:
        m = re.search(pat, html_text, flags=re.IGNORECASE)
        if m:
            cand = html.unescape(m.group(1)).strip()
            if cand:
                resolved = urljoin(base_url, cand)
                if resolved.startswith(("http://", "https://")):
                    return resolved
    return ""


def extract_external_link_visual_384px(
    external_uri: str,
    external_thumb: str,
    temp_work_dir: Path,
) -> Optional[Dict[str, Any]]:
    clean_thumb = html.unescape(str(external_thumb or "")).strip().replace("&amp;", "&")
    if clean_thumb.startswith(("http://", "https://")):
        return {
            "source": clean_thumb,
            "kind": "link_thumb",
            "label": "Kad Pautan",
        }

    clean_uri = html.unescape(str(external_uri or "")).strip().replace("&amp;", "&")
    if not clean_uri.startswith(("http://", "https://")):
        return None
    low_uri = clean_uri.split("?")[0].lower()
    if any(low_uri.endswith(ext) for ext in _SKIP_BINARY_EXTS):
        return None

    try:
        resp = requests.get(
            clean_uri,
            headers=HTTP_WEBPAGE_HEADERS,
            timeout=9,
            allow_redirects=True,
            stream=True,
        )
        if resp.status_code == 200:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "image/" in ctype:
                return {
                    "source": clean_uri,
                    "kind": "link_direct_image",
                    "label": "Kad Pautan",
                }
            if "text/html" in ctype or "application/xhtml" in ctype or not ctype:
                raw_chunks: List[bytes] = []
                total_read = 0
                for chunk in resp.iter_content(chunk_size=16384):
                    if not chunk:
                        break
                    raw_chunks.append(chunk)
                    total_read += len(chunk)
                    if total_read >= 262144:
                        break
                html_snippet = b"".join(raw_chunks).decode("utf-8", errors="ignore")
                og_img = _extract_og_image_from_html(html_snippet, str(resp.url or clean_uri))
                if og_img:
                    return {
                        "source": og_img,
                        "kind": "link_og_image",
                        "label": "Kad Pautan",
                    }
    except Exception:
        pass

    browser_bin = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if browser_bin:
        temp_work_dir.mkdir(parents=True, exist_ok=True)
        shot_png = temp_work_dir / "ext_link_shot.png"
        cmd = [
            browser_bin,
            "--headless",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--window-size=800,600",
            f"--screenshot={shot_png}",
            clean_uri,
        ]
        try:
            subprocess.run(cmd, timeout=14, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if shot_png.exists() and shot_png.stat().st_size > 1024:
                return {
                    "source": shot_png,
                    "kind": "link_screenshot",
                    "label": "Snapshot Pautan",
                }
        except Exception:
            shot_png.unlink(missing_ok=True)

    return None


# ==============================================================================
# PENGHURAI JSON 3-LAPISAN & PENORMALAN HASIL OCR B07
# ==============================================================================
def _parse_single_image_json(cleaned: str) -> Dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                if isinstance(obj.get("images"), list) and obj["images"] and isinstance(obj["images"][0], dict):
                    return dict(obj["images"][0])
                return dict(obj)
        except Exception:
            pass

    s_idx = cleaned.find("{")
    if s_idx != -1:
        frag = cleaned[s_idx:].rstrip().rstrip(",")
        for suffix in ('"}', '"]}', '}'):
            try:
                repaired = json.loads(frag + suffix)
                if isinstance(repaired, dict):
                    return dict(repaired)
            except Exception:
                continue

    safe_m = re.search(r'"is_safe_to_reply"\s*:\s*(true|false)', cleaned, re.I)
    reason_m = re.search(r'"safety_reason"\s*:\s*"([^"]*)"', cleaned)
    cat_m = re.search(r'"visual_category"\s*:\s*"([^"]+)"', cleaned)
    ocr_m = re.search(r'"visible_text"\s*:\s*"([^"]*)"', cleaned)
    sum_m = re.search(r'"scene_summary_bm"\s*:\s*"([^"]*)"', cleaned)

    objs: List[str] = []
    obj_m = re.search(r'"detected_objects"\s*:\s*\[([^\]]*)', cleaned)
    if obj_m:
        objs = list(dict.fromkeys(x.strip() for x in re.findall(r'"([^"]+)"', obj_m.group(1)) if x.strip()))[:5]

    return {
        "is_safe_to_reply": (safe_m.group(1).lower() == "true") if safe_m else True,
        "safety_reason": reason_m.group(1) if reason_m else "OK",
        "visual_category": cat_m.group(1) if cat_m else "suasana_harian",
        "detected_objects": objs or ["objek_harian"],
        "visible_text": ocr_m.group(1) if ocr_m else "None",
        "scene_summary_bm": sum_m.group(1) if sum_m else "Gambar perkongsian harian pengguna.",
    }


def _normalize_single_result(raw_obj: Dict[str, Any], comp_meta: Dict[str, Any], image_index: int) -> Dict[str, Any]:
    objs_raw = raw_obj.get("detected_objects")
    if isinstance(objs_raw, str):
        objs = [x.strip() for x in objs_raw.split(",") if x.strip()]
    elif isinstance(objs_raw, list):
        objs = [str(x).strip() for x in objs_raw if str(x).strip()]
    else:
        objs = []
    objs = list(dict.fromkeys(objs))[:5]

    vis_text = str(raw_obj.get("visible_text") or raw_obj.get("ocr_text") or "None").strip()
    if "," in vis_text:
        vis_text = ", ".join(list(dict.fromkeys(p.strip() for p in vis_text.split(",") if p.strip()))[:8])
    vis_text = vis_text[:120] if vis_text else "None"

    cat = str(raw_obj.get("visual_category") or "suasana_harian").strip().lower()
    if cat not in VALID_B07_CATEGORIES:
        joined = f"{' '.join(objs)} {vis_text}".lower()
        if any(w in joined for w in ("food", "rice", "noodle", "coffee", "tea", "drink", "nasi", "roti", "kopi", "teh", "makan")):
            cat = "makanan_minuman"
        elif any(w in joined for w in ("ps2", "ps1", "psp", "console", "controller", "game", "anbernic", "miyoo", "retro")):
            cat = "gaming_retro"
        elif any(w in joined for w in ("parcel", "box", "package", "shopee", "lazada", "courier", "bungkusan")):
            cat = "parcel_shopping"
        elif any(w in joined for w in ("cat", "kitten", "kucing", "pet")):
            cat = "kucing_haiwan"
        elif any(w in joined for w in ("car", "motorcycle", "phone", "laptop", "keyboard", "kereta", "motor")):
            cat = "automotif_gajet"
        elif any(w in joined for w in ("badminton", "football", "futsal", "sport", "stadium", "racket")):
            cat = "sukan_riadah"
        else:
            cat = "suasana_harian"

    summary_bm = str(raw_obj.get("scene_summary_bm") or "").strip()
    if not summary_bm:
        summary_bm = f"Gambar menunjukkan {', '.join(objs[:3]) or 'suasana harian'}."

    safety_reason = str(raw_obj.get("safety_reason") or "OK").strip()
    is_safe = bool(raw_obj.get("is_safe_to_reply", True))

    combined_check = f"{' '.join(objs)} {vis_text} {summary_bm} {safety_reason}"
    if _RE_UNSAFE_VISUAL_TERMS.search(combined_check):
        is_safe = False
        if safety_reason in ("", "OK"):
            safety_reason = "Kandungan visual sensitif (kemalangan/kematian/politik/jenayah/NSFW)"

    return {
        "image_number": image_index,
        "is_safe_to_reply": is_safe,
        "safety_reason": safety_reason,
        "visual_category": cat,
        "detected_objects": objs,
        "visible_text": vis_text,
        "scene_summary_bm": summary_bm[:200],
        "compressed_kb": comp_meta.get("compressed_kb", 0.0),
        "dimensions": comp_meta.get("dimensions", "384x384"),
    }


# ==============================================================================
# KELAS ENJIN OCR KOMUNITI BLUESKY (1 GAMBAR = 1 PANGGILAN STATELESS + RESET)
# ==============================================================================
class BlueskyCommunityVisionOCR:
    def __init__(self) -> None:
        self._llm: Any = None
        self._chat_handler: Any = None
        self._handler_name: str = ""
        self._source_mode: str = ""
        self._load_seconds: float = 0.0

    def ensure_loaded(self) -> Any:
        if self._llm is not None:
            return self._llm

        model_path, mmproj_path, source_mode = _resolve_b07_model_files()
        llama_mod: Any = importlib.import_module("llama_cpp")
        Llama: Any = getattr(llama_mod, "Llama")

        t0 = time.perf_counter()
        chat_handler, handler_name = _load_vision_handler(mmproj_path)

        try:
            llm: Any = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=B07_N_CTX,
                n_threads=B07_N_THREADS,
                n_threads_batch=B07_N_THREADS,
                n_batch=B07_N_BATCH,
                type_k=B07_KV_CACHE_TYPE,
                type_v=B07_KV_CACHE_TYPE,
                flash_attn=B07_FLASH_ATTN,
                verbose=False,
            )
        except TypeError:
            llm = Llama(
                model_path=model_path,
                chat_handler=chat_handler,
                n_ctx=B07_N_CTX,
                n_threads=B07_N_THREADS,
                n_batch=B07_N_BATCH,
                verbose=False,
            )

        self._load_seconds = round(time.perf_counter() - t0, 2)
        self._chat_handler = chat_handler
        self._handler_name = handler_name
        self._source_mode = source_mode
        self._llm = llm
        return self._llm

    def unload(self) -> None:
        if self._llm is not None:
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
        post_caption_hint: str = "",
        save_compressed_path: Optional[Union[str, Path]] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        c_ok, comp_meta = _compress_single_image_384px(
            source=image_source,
            save_path=save_compressed_path,
        )
        if not c_ok:
            return False, {"error": str(comp_meta.get("error") or "Gagal memampat gambar.")}

        llm = self.ensure_loaded()
        if hasattr(llm, "reset"):
            llm.reset()

        cap_line = (
            f"Author Post Caption Context: {post_caption_hint.strip()[:300]}\n"
            if post_caption_hint.strip()
            else ""
        )

        prompt_text = (
            "You are a fast, factual visual & OCR scanner for a Malaysian social media community assistant.\n"
            f"{cap_line}"
            "Inspect ONLY this single attached image and return a strict valid JSON object with keys:\n"
            "- is_safe_to_reply (boolean: false if image shows car/road accidents, blood/injuries, hospital emergencies, "
            "funerals/death, political rallies/campaigns, crime/police arrests, war/violence, or NSFW/gambling; true otherwise)\n"
            "- safety_reason (string: 'OK' if safe, or short reason if unsafe)\n"
            "- visual_category (one of: 'makanan_minuman', 'gaming_retro', 'parcel_shopping', 'kucing_haiwan', "
            "'automotif_gajet', 'sukan_riadah', 'suasana_harian')\n"
            "- detected_objects (list of up to 4 UNIQUE main objects visible)\n"
            "- visible_text (concise string under 110 chars of any readable sign, food name, brand, or title; 'None' if none)\n"
            "- scene_summary_bm (1 clear factual sentence in Bahasa Melayu Malaysia under 24 words describing what is shown)\n"
            "Output valid JSON immediately without markdown fences or thinking.\n/no_think"
        )

        messages = [
            {
                "role": "system",
                "content": "You are a concise OCR & visual classifier. Output strict valid JSON only.\n/no_think",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": comp_meta["data_url"]}},
                    {"type": "text", "text": "Return JSON now.\n/no_think"},
                ],
            },
        ]

        t0 = time.perf_counter()
        try:
            resp: Any = llm.create_chat_completion(
                messages=messages,
                temperature=B07_TEMPERATURE,
                top_p=B07_TOP_P,
                repeat_penalty=B07_REPEAT_PENALTY,
                max_tokens=B07_MAX_TOKENS,
                stream=False,
                chat_template_kwargs={"enable_thinking": False},
            )
        except TypeError:
            resp = llm.create_chat_completion(
                messages=messages,
                temperature=B07_TEMPERATURE,
                top_p=B07_TOP_P,
                max_tokens=B07_MAX_TOKENS,
                stream=False,
            )

        inf_sec = round(time.perf_counter() - t0, 2)
        raw_out = str(resp["choices"][0]["message"].get("content") or "")
        cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_out, flags=re.DOTALL)
        cleaned = re.sub(r"```json\s*|```\s*", "", cleaned).strip()

        parsed = _parse_single_image_json(cleaned)
        normalized = _normalize_single_result(parsed, comp_meta, image_index=image_index)
        normalized["inference_sec"] = inf_sec
        return True, normalized

    def analyze_post_images_up_to_2(
        self,
        image_sources: Sequence[Union[str, Path, bytes, Image.Image]],
        post_caption_hint: str = "",
        temp_work_dir: Optional[Path] = None,
        auto_unload: bool = False,
        source_labels: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        capped = list(image_sources)[:B07_MAX_IMAGES_PER_POST]
        labels_list = list(source_labels or [])
        if not capped:
            return {
                "is_safe_to_reply": True,
                "safety_reason": "NO_IMAGES",
                "vlm_calls": 0,
                "items": [],
                "ocr_summary": "",
            }

        items: List[Dict[str, Any]] = []
        notes: List[str] = []
        vlm_calls = 0

        try:
            for idx, src in enumerate(capped, 1):
                save_p = (temp_work_dir / f"b07_img_{idx:02d}.jpg") if temp_work_dir is not None else None
                ok, res = self.analyze_single_image_stateless(
                    image_source=src,
                    image_index=idx,
                    post_caption_hint=post_caption_hint,
                    save_compressed_path=save_p,
                )
                if not ok:
                    continue

                vlm_calls += 1
                lbl = labels_list[idx - 1] if (idx - 1) < len(labels_list) and labels_list[idx - 1] else f"Gambar {idx}"
                res["source_label"] = lbl
                items.append(res)

                if not bool(res.get("is_safe_to_reply", True)):
                    return {
                        "is_safe_to_reply": False,
                        "safety_reason": str(res.get("safety_reason") or "UNSAFE_VISUAL"),
                        "vlm_calls": vlm_calls,
                        "items": items,
                        "ocr_summary": "",
                    }

                objs = ", ".join(res.get("detected_objects") or [])
                v_txt = str(res.get("visible_text") or "None")
                s_bm = str(res.get("scene_summary_bm") or "")
                parts: List[str] = []
                if objs:
                    parts.append(f"Objek: {objs}")
                if v_txt and v_txt.lower() != "none":
                    parts.append(f"Teks: '{v_txt}'")
                if s_bm:
                    parts.append(f"Ulasan: {s_bm}")
                if parts:
                    notes.append(f"{lbl} [{res['visual_category']}]: " + " | ".join(parts))

            return {
                "is_safe_to_reply": True,
                "safety_reason": "OK",
                "vlm_calls": vlm_calls,
                "items": items,
                "ocr_summary": " ; ".join(notes),
            }
        finally:
            if auto_unload:
                self.unload()


bsky_community_ocr = BlueskyCommunityVisionOCR()


if __name__ == "__main__":
    print("B07_bsky_community_vision_ocr sedia digunakan oleh B24.")
