#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENYEDIA AUTOMATIK MODEL IMEJ & SD-CLI (Y02/Y03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/live/ensure_flux_models.py
# FUNGSI: Memastikan model teras Z03-Z05 (termasuk split_files/vae/flux2-vae.safetensors),
#         LoRA CONSISTENCY (Z06), Upscaler PTH_ANIME_4X (Z07), dan binari sd-cli
#         wujud dalam folder aktif (Local WSL atau GitHub Actions Cache).
# ==============================================================================

import io
import json
import os
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import List

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent.parent
if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

from huggingface_hub import hf_hub_download

from Z03_flux_text_encoder import DEFAULT_LOCAL_GGUF_DIR, Z03_HF_REPO_ID, Z03_MODEL_FILENAME
from Z04_flux_diffusion_model import Z04_HF_REPO_ID, Z04_MODEL_FILENAME
from Z05_flux_vae_pipeline import Z05_HF_REPO_ID, Z05_VAE_FILENAME, find_sd_cli_binary
from Z06_flux_lora_manager import Z06_LORA_CATALOG
from Z07_flux_upscaler_engine import Z07_UPSCALER_CATALOG

MODEL_DIR = Path(os.getenv("PS2N_LOCAL_GGUF_DIR", DEFAULT_LOCAL_GGUF_DIR))


def _download_hf_with_candidates(
    repo_id: str,
    candidate_repo_paths: List[str],
    local_save_name: str,
    dest_dir: Path,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / local_save_name
    if target.exists() and target.stat().st_size > 1024 * 1024:
        print(f"  [OK] Sedia ada: {target.name} ({round(target.stat().st_size / (1024**2), 1)} MB)", flush=True)
        return target

    last_err = None
    for repo_path in candidate_repo_paths:
        try:
            print(f"  [MUAT TURUN] {repo_id} -> {repo_path} ...", flush=True)
            cached_path = hf_hub_download(
                repo_id=repo_id,
                filename=repo_path,
                token=os.getenv("HF_TOKEN") or None,
            )
            shutil.copy2(cached_path, target)
            print(f"  [SIAP] Disimpan ke {target} ({round(target.stat().st_size / (1024**2), 1)} MB)", flush=True)
            return target
        except Exception as exc:
            last_err = exc
            print(f"  [CUBA LALUAN LAIN] {repo_path} tidak ditemui ({type(exc).__name__})", flush=True)

    raise RuntimeError(f"Gagal memuat turun {local_save_name} daripada {repo_id} ({candidate_repo_paths}): {last_err}")


def _build_repo_path_candidates(local_filename: str) -> List[str]:
    cands = [local_filename]
    if "__" in local_filename:
        stripped = local_filename.split("__", 1)[1]
        if stripped not in cands:
            cands.append(stripped)
    return cands


def _ensure_linux_sd_cli(dest_dir: Path) -> Path:
    existing = find_sd_cli_binary()
    if existing and Path(existing).exists():
        print(f"  [OK] Binari sd-cli sedia ada: {existing}", flush=True)
        return Path(existing)

    dest_bin = dest_dir / "sd-cli"
    if dest_bin.exists() and dest_bin.stat().st_size > 1024 * 1024:
        dest_bin.chmod(dest_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return dest_bin

    print("  [MUAT TURUN] Mengambil binari sd-cli Linux terkini daripada leejet/stable-diffusion.cpp ...", flush=True)
    api_url = "https://api.github.com/repos/leejet/stable-diffusion.cpp/releases/latest"
    headers = {"Accept": "application/vnd.github+json"}
    gh_tok = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if gh_tok:
        headers["Authorization"] = f"Bearer {gh_tok}"

    req = urllib.request.Request(api_url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        rel = json.loads(resp.read().decode("utf-8"))

    assets = rel.get("assets", [])
    chosen_asset = None
    for kw in ("ubuntu", "linux"):
        for a in assets:
            name_l = a.get("name", "").lower()
            if kw in name_l and "avx2" in name_l and "cuda" not in name_l and "rocm" not in name_l and "vulkan" not in name_l and name_l.endswith(".zip"):
                chosen_asset = a
                break
        if chosen_asset:
            break

    if not chosen_asset:
        for a in assets:
            name_l = a.get("name", "").lower()
            if ("ubuntu" in name_l or "linux" in name_l) and name_l.endswith(".zip") and not any(g in name_l for g in ("cuda", "rocm", "vulkan", "sycl", "opencl")):
                chosen_asset = a
                break

    if not chosen_asset:
        raise RuntimeError(f"Aset binari Linux sd-cli tidak ditemui: {[a.get('name') for a in assets]}")

    print(f"  [MUAT TURUN] Aset dipilih: {chosen_asset['name']} ...", flush=True)
    dl_req = urllib.request.Request(chosen_asset["browser_download_url"], headers=headers)
    with urllib.request.urlopen(dl_req, timeout=120) as dl_resp:
        zip_bytes = dl_resp.read()

    tmp_extract = Path(tempfile.mkdtemp(prefix="sd_cli_dl_"))
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            zf.extractall(tmp_extract)
        found_bin = None
        for cand_name in ("sd-cli", "sd"):
            for p in tmp_extract.rglob(cand_name):
                if p.is_file():
                    found_bin = p
                    break
            if found_bin:
                break
        if not found_bin:
            raise RuntimeError("Fail boleh laku sd-cli / sd tidak ditemui di dalam arkib zip.")

        shutil.copy2(found_bin, dest_bin)
        dest_bin.chmod(dest_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        for so_file in found_bin.parent.glob("*.so*"):
            if so_file.is_file():
                shutil.copy2(so_file, dest_dir / so_file.name)
        print(f"  [SIAP] Binari sd-cli dipasang di {dest_bin}", flush=True)
        return dest_bin
    finally:
        shutil.rmtree(tmp_extract, ignore_errors=True)


def main() -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    env_label = "GITHUB_ACTIONS_CACHE" if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else "LOCAL_WSL_DISK"
    print(f"=== SEMAKAN & MUAT TURUN MODEL IMEJ [{env_label}] -> {MODEL_DIR} ===", flush=True)

    # 1. Text Encoder (Z03) & Diffusion Denoiser (Z04)
    _download_hf_with_candidates(Z03_HF_REPO_ID, [Z03_MODEL_FILENAME], Z03_MODEL_FILENAME, MODEL_DIR)
    _download_hf_with_candidates(Z04_HF_REPO_ID, [Z04_MODEL_FILENAME], Z04_MODEL_FILENAME, MODEL_DIR)

    # 2. VAE (Z05) — Laluan sebenar di Comfy-Org/Flux-2-Klein-4B ialah split_files/vae/flux2-vae.safetensors
    _download_hf_with_candidates(
        Z05_HF_REPO_ID,
        ["split_files/vae/flux2-vae.safetensors", Z05_VAE_FILENAME],
        Z05_VAE_FILENAME,
        MODEL_DIR,
    )

    # 3. LoRA Konsistensi Watak (Z06)
    lora_spec = Z06_LORA_CATALOG["CONSISTENCY"]
    _download_hf_with_candidates(
        lora_spec["repo_id"],
        _build_repo_path_candidates(lora_spec["filename"]),
        lora_spec["filename"],
        MODEL_DIR,
    )

    # 4. Upscaler 4x Anime/Kartun (Z07)
    up_spec = Z07_UPSCALER_CATALOG["PTH_ANIME_4X"]
    _download_hf_with_candidates(
        up_spec["repo_id"],
        _build_repo_path_candidates(up_spec["filename"]),
        up_spec["filename"],
        MODEL_DIR,
    )

    # 5. Binari sd-cli Linux
    _ensure_linux_sd_cli(MODEL_DIR)
    print("=== SEMUA MODEL & BINARI SD-CLI SEDIA UNTUK Y02/Y03 ===", flush=True)


if __name__ == "__main__":
    main()
