#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGESAH 30 AKAUN MULTI-CLOUD KATALOG PS2 (EXP15)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp15_ps2art_multi_cloud_verifier.py
#
# FUNGSI UTAMA:
# 1. Membaca pemboleh ubah persekitaran `PS2ART_*` terus daripada:
#    `/home/braderdin/ps2-retro-nostalgia/.env.local`
# 2. Menguji 10 Akaun Backblaze B2 baharu (`PS2ART_B2_ACC1` .. `ACC10`) secara
#    terus melalui Backblaze B2 Native REST API (tanpa Cloudflare Proxy):
#    - Pengesahan `KEY_ID` + `APP_KEY` (`b2_authorize_account`)
#    - Padanan `BUCKET_ID` & `BUCKET_NAME` + keupayaan `writeFiles` (`b2_get_upload_url`)
#    - Semakan saiz storan semasa berbanding had selamat 9.5 GB
# 3. Menguji 10 Akaun Upstash Redis baharu (`PS2ART_REDIS_01` .. `10`):
#    - `PING`, `SET` -> `GET` -> `DEL` (kunci ujian dipadam serta-merta) & `DBSIZE`
# 4. Menguji 10 Akaun Upstash Vector baharu (`PS2ART_VECTOR_01` .. `10`):
#    - Semakan metadata indeks (`/info`: dimensi, jumlah vektor, model embedding)
#    - Ujian bacaan `/query` tanpa memasukkan vektor palsu ke dalam indeks
# 5. Menjana laporan ringan (< 100 KB) dengan token bertopeng di:
#    `/home/braderdin/ps2-retro-nostalgia/scraper-data/temp/exp15_ps2art_accounts_audit.json`
# ==============================================================================

import base64
import json
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

console = Console()

# ==============================================================================
# KONFIGURASI LALUAN & PARAMETER HAD SELAMAT
# ==============================================================================
MYT = timezone(timedelta(hours=8))

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"
AUDIT_REPORT_PATH = PROJECT_ROOT / "scraper-data" / "temp" / "exp15_ps2art_accounts_audit.json"

SAFE_BUCKET_LIMIT_GB = 9.5
SAFE_BUCKET_LIMIT_BYTES = int(SAFE_BUCKET_LIMIT_GB * (1024**3))


# ==============================================================================
# 1. PEMBACA `.ENV.LOCAL` & PENYAMAR KUNCI RAHSIA
# ==============================================================================
def load_env_local_dict(env_path: Path) -> Dict[str, str]:
    """Membaca semua pasangan KEY=VALUE dari .env.local dengan bersih."""
    if not env_path.exists():
        raise FileNotFoundError(f"Fail .env.local tidak ditemui di: {env_path}")

    parsed: Dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        k_clean = key.strip()
        v_clean = val.strip()

        if len(v_clean) >= 2 and (
            (v_clean.startswith('"') and v_clean.endswith('"'))
            or (v_clean.startswith("'") and v_clean.endswith("'"))
        ):
            v_clean = v_clean[1:-1]

        if k_clean:
            parsed[k_clean] = v_clean
            os.environ[k_clean] = v_clean

    return parsed


def mask_secret(secret: str, show_prefix: int = 5, show_suffix: int = 4) -> str:
    """Menyamarkan token/kunci rahsia supaya selamat dipaparkan di terminal & JSON."""
    if not secret:
        return "<KOSONG>"
    if len(secret) <= (show_prefix + show_suffix + 2):
        return f"{secret[:2]}***{secret[-2:]}"
    return f"{secret[:show_prefix]}...{secret[-show_suffix:]}"


def _get_env_val(env_map: Dict[str, str], *keys: str) -> str:
    for k in keys:
        val = env_map.get(k) or os.getenv(k, "")
        if val and val.strip():
            return val.strip()
    return ""


# ==============================================================================
# 2. PENGUJI BACKBLAZE B2 TERUS (NATIVE B2 API — TANPA PROXY)
# ==============================================================================
def test_single_b2_account(idx: int, env_map: Dict[str, str]) -> Dict[str, Any]:
    prefix = f"PS2ART_B2_ACC{idx}"
    key_id = _get_env_val(env_map, f"{prefix}_KEY_ID", f"PS2ART_B2_ACC{idx:02d}_KEY_ID")
    app_key = _get_env_val(env_map, f"{prefix}_APP_KEY", f"PS2ART_B2_ACC{idx:02d}_APP_KEY")
    bucket_name = _get_env_val(env_map, f"{prefix}_BUCKET_NAME", f"PS2ART_B2_ACC{idx:02d}_BUCKET_NAME")
    bucket_id = _get_env_val(env_map, f"{prefix}_BUCKET_ID", f"PS2ART_B2_ACC{idx:02d}_BUCKET_ID")
    key_name = _get_env_val(env_map, f"{prefix}_KEY_NAME", f"PS2ART_B2_ACC{idx:02d}_KEY_NAME")
    s3_endpoint = _get_env_val(env_map, f"{prefix}_S3_API_ENDPOINT", f"PS2ART_B2_ACC{idx:02d}_S3_API_ENDPOINT")

    base_res: Dict[str, Any] = {
        "slot": f"B2 #{idx:02d}",
        "bucket_name": bucket_name or "<TIADA>",
        "bucket_id": bucket_id or "<TIADA>",
        "key_id_masked": mask_secret(key_id),
        "key_name": key_name or "-",
        "s3_endpoint": s3_endpoint or "-",
        "ok": False,
        "latency_ms": 0.0,
        "used_mb": 0.0,
        "free_safe_gb": SAFE_BUCKET_LIMIT_GB,
        "capabilities": [],
        "error": "",
    }

    if not key_id or not app_key or not bucket_id:
        base_res["error"] = "Kunci KEY_ID / APP_KEY / BUCKET_ID tidak lengkap dalam .env.local"
        return base_res

    t0 = time.time()
    try:
        # Langkah A: Pengesahan terus melalui Backblaze B2 Native API
        basic_token = base64.b64encode(f"{key_id}:{app_key}".encode("utf-8")).decode("ascii")
        auth_resp = requests.get(
            "https://api.backblazeb2.com/b2api/v2/b2_authorize_account",
            headers={"Authorization": f"Basic {basic_token}"},
            timeout=25,
        )
        if auth_resp.status_code != 200:
            base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
            base_res["error"] = f"Auth gagal (HTTP {auth_resp.status_code}): {auth_resp.text[:140]}"
            return base_res

        auth_json = auth_resp.json()
        api_url = str(auth_json.get("apiUrl", "")).rstrip("/")
        auth_token = str(auth_json.get("authorizationToken", ""))
        allowed = auth_json.get("allowed") or {}
        caps = list(allowed.get("capabilities") or [])
        base_res["capabilities"] = caps

        allowed_bid = str(allowed.get("bucketId") or "")
        allowed_bname = str(allowed.get("bucketName") or "")
        if allowed_bid and allowed_bid != bucket_id:
            base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
            base_res["error"] = f"Mismatch BUCKET_ID (Key terikat pada {allowed_bid}, .env={bucket_id})"
            return base_res
        if allowed_bname and bucket_name and allowed_bname != bucket_name:
            base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
            base_res["error"] = f"Mismatch BUCKET_NAME (Key={allowed_bname}, .env={bucket_name})"
            return base_res

        # Langkah B: Uji `b2_get_upload_url` untuk sahkan hak menulis tanpa tinggal fail sampah
        up_resp = requests.post(
            f"{api_url}/b2api/v2/b2_get_upload_url",
            headers={"Authorization": auth_token},
            json={"bucketId": bucket_id},
            timeout=25,
        )
        if up_resp.status_code != 200 or "uploadUrl" not in up_resp.json():
            base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
            base_res["error"] = f"GetUploadUrl gagal (HTTP {up_resp.status_code}): {up_resp.text[:140]}"
            return base_res

        # Langkah C: Semak saiz fail sedia ada dalam bucket (jika `listFiles` dibenarkan)
        total_bytes = 0
        if "listFiles" in caps:
            ls_resp = requests.post(
                f"{api_url}/b2api/v2/b2_list_file_names",
                headers={"Authorization": auth_token},
                json={"bucketId": bucket_id, "maxFileCount": 1000},
                timeout=25,
            )
            if ls_resp.status_code == 200:
                for f_item in ls_resp.json().get("files") or []:
                    total_bytes += int(f_item.get("contentLength") or 0)

        # Langkah D: Semak resolusi DNS S3 endpoint
        if s3_endpoint:
            host_only = s3_endpoint.replace("https://", "").replace("http://", "").split("/")[0]
            socket.gethostbyname(host_only)

        used_mb = round(total_bytes / (1024.0 * 1024.0), 2)
        free_safe_gb = round(max(0.0, (SAFE_BUCKET_LIMIT_BYTES - total_bytes) / (1024.0**3)), 2)

        base_res["ok"] = True
        base_res["used_mb"] = used_mb
        base_res["free_safe_gb"] = free_safe_gb
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
        return base_res
    except Exception as exc:
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
        base_res["error"] = str(exc)[:180]
        return base_res


# ==============================================================================
# 3. PENGUJI UPSTASH REDIS REST API (10 AKAUN)
# ==============================================================================
def test_single_redis_account(idx: int, env_map: Dict[str, str]) -> Dict[str, Any]:
    rest_url = _get_env_val(env_map, f"PS2ART_REDIS_{idx:02d}_REST_URL", f"PS2ART_REDIS_{idx}_REST_URL").rstrip("/")
    rest_token = _get_env_val(env_map, f"PS2ART_REDIS_{idx:02d}_REST_TOKEN", f"PS2ART_REDIS_{idx}_REST_TOKEN")

    base_res: Dict[str, Any] = {
        "slot": f"REDIS #{idx:02d}",
        "endpoint": rest_url or "<TIADA>",
        "token_masked": mask_secret(rest_token),
        "ok": False,
        "latency_ms": 0.0,
        "dbsize": 0,
        "rw_verified": False,
        "error": "",
    }

    if not rest_url or not rest_token:
        base_res["error"] = "REST_URL atau REST_TOKEN tidak ditemui dalam .env.local"
        return base_res

    probe_key = f"ps2art:exp15:healthcheck:{idx:02d}"
    probe_val = f"OK_{int(time.time())}"

    t0 = time.time()
    try:
        resp = requests.post(
            f"{rest_url}/pipeline",
            headers={
                "Authorization": f"Bearer {rest_token}",
                "Content-Type": "application/json",
            },
            json=[
                ["PING"],
                ["SET", probe_key, probe_val, "EX", "60"],
                ["GET", probe_key],
                ["DBSIZE"],
                ["DEL", probe_key],
            ],
            timeout=20,
        )
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)

        if resp.status_code != 200:
            base_res["error"] = f"HTTP {resp.status_code}: {resp.text[:140]}"
            return base_res

        results = resp.json()
        if not isinstance(results, list) or len(results) < 5:
            base_res["error"] = f"Format respons pipeline tidak sah: {str(results)[:140]}"
            return base_res

        for step_res in results:
            if isinstance(step_res, dict) and step_res.get("error"):
                base_res["error"] = f"Ralat perintah Redis: {step_res['error']}"
                return base_res

        ping_ok = str(results[0].get("result", "")).upper() == "PONG"
        get_ok = str(results[2].get("result", "")) == probe_val
        dbsize_val = int(results[3].get("result") or 0)

        base_res["ok"] = bool(ping_ok and get_ok)
        base_res["rw_verified"] = bool(ping_ok and get_ok)
        base_res["dbsize"] = dbsize_val
        if not base_res["ok"]:
            base_res["error"] = f"Semakan PING/GET gagal (PING={results[0]}, GET={results[2]})"
        return base_res
    except Exception as exc:
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
        base_res["error"] = str(exc)[:180]
        return base_res


# ==============================================================================
# 4. PENGUJI UPSTASH VECTOR REST API (10 AKAUN)
# ==============================================================================
def test_single_vector_account(idx: int, env_map: Dict[str, str]) -> Dict[str, Any]:
    rest_url = _get_env_val(env_map, f"PS2ART_VECTOR_{idx:02d}_REST_URL", f"PS2ART_VECTOR_{idx}_REST_URL").rstrip("/")
    rest_token = _get_env_val(env_map, f"PS2ART_VECTOR_{idx:02d}_REST_TOKEN", f"PS2ART_VECTOR_{idx}_REST_TOKEN")

    base_res: Dict[str, Any] = {
        "slot": f"VECTOR #{idx:02d}",
        "endpoint": rest_url or "<TIADA>",
        "token_masked": mask_secret(rest_token),
        "ok": False,
        "latency_ms": 0.0,
        "dimension": 0,
        "similarity": "-",
        "vector_count": 0,
        "embedding_model": "RAW_VECTOR",
        "query_verified": False,
        "error": "",
    }

    if not rest_url or not rest_token:
        base_res["error"] = "REST_URL atau REST_TOKEN tidak ditemui dalam .env.local"
        return base_res

    headers = {
        "Authorization": f"Bearer {rest_token}",
        "Content-Type": "application/json",
    }

    t0 = time.time()
    try:
        # Langkah A: Dapatkan maklumat indeks (`/info`)
        info_resp = requests.get(f"{rest_url}/info", headers=headers, timeout=20)
        if info_resp.status_code != 200:
            info_resp = requests.post(f"{rest_url}/info", headers=headers, json={}, timeout=20)

        if info_resp.status_code != 200:
            base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
            base_res["error"] = f"/info gagal (HTTP {info_resp.status_code}): {info_resp.text[:140]}"
            return base_res

        raw_info = info_resp.json()
        info_data = raw_info.get("result") if isinstance(raw_info.get("result"), dict) else raw_info

        dim = int(info_data.get("dimension") or 0)
        sim_fn = str(info_data.get("similarityFunction") or info_data.get("similarity_function") or "-")
        vec_cnt = int(info_data.get("vectorCount") or info_data.get("vector_count") or 0)

        dense_info = info_data.get("denseIndex") if isinstance(info_data.get("denseIndex"), dict) else {}
        emb_model = str(dense_info.get("embeddingModel") or info_data.get("embeddingModel") or "").strip()

        base_res["dimension"] = dim
        base_res["similarity"] = sim_fn
        base_res["vector_count"] = vec_cnt
        base_res["embedding_model"] = emb_model if emb_model else "RAW_VECTOR"

        # Langkah B: Uji bacaan `/query` tanpa menyuntik sebarang vektor baharu
        if emb_model:
            q_payload: Dict[str, Any] = {"data": "PlayStation 2 retro classic game", "topK": 1, "includeMetadata": False}
        elif dim > 0:
            q_payload = {"vector": [0.01] * dim, "topK": 1, "includeMetadata": False}
        else:
            q_payload = {"data": "PlayStation 2", "topK": 1}

        q_resp = requests.post(f"{rest_url}/query", headers=headers, json=q_payload, timeout=20)
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)

        if q_resp.status_code != 200:
            base_res["error"] = f"/query gagal (HTTP {q_resp.status_code}): {q_resp.text[:140]}"
            return base_res

        base_res["ok"] = True
        base_res["query_verified"] = True
        return base_res
    except Exception as exc:
        base_res["latency_ms"] = round((time.time() - t0) * 1000.0, 1)
        base_res["error"] = str(exc)[:180]
        return base_res


# ==============================================================================
# 5. ORKESTRATOR UTAMA DENGAN PAPARAN PROGRESS TERMINAL (RICH)
# ==============================================================================
def main() -> None:
    t_start = time.time()
    console.print(
        Panel.fit(
            "[bold cyan]EXP15 :: UJIAN PENGESAHAN 10 AKAUN B2 + 10 REDIS + 10 VECTOR (PS2ART)[/bold cyan]\n"
            f"[dim]Sumber Kunci: {ENV_LOCAL_PATH} | Mod B2: Native REST API Terus (Tanpa Proxy)[/dim]",
            border_style="cyan",
        )
    )

    env_map = load_env_local_dict(ENV_LOCAL_PATH)
    b2_results: List[Dict[str, Any]] = []
    redis_results: List[Dict[str, Any]] = []
    vector_results: List[Dict[str, Any]] = []

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task_b2 = progress.add_task("1/3 Menguji 10 Akaun Backblaze B2...", total=10)
        for i in range(1, 11):
            progress.update(task_b2, description=f"1/3 Menguji B2 #{i:02d} (bucket-{i:03d}-ps2art-bot-din)...")
            b2_results.append(test_single_b2_account(i, env_map))
            progress.advance(task_b2)

        task_redis = progress.add_task("2/3 Menguji 10 Akaun Upstash Redis...", total=10)
        for i in range(1, 11):
            progress.update(task_redis, description=f"2/3 Menguji Redis #{i:02d} (PING/SET/GET/DEL)...")
            redis_results.append(test_single_redis_account(i, env_map))
            progress.advance(task_redis)

        task_vec = progress.add_task("3/3 Menguji 10 Akaun Upstash Vector...", total=10)
        for i in range(1, 11):
            progress.update(task_vec, description=f"3/3 Menguji Vector #{i:02d} (/info & /query)...")
            vector_results.append(test_single_vector_account(i, env_map))
            progress.advance(task_vec)

    # Jadual 1: Keputusan 10 Akaun Backblaze B2
    tbl_b2 = Table(title="1. Laporan Pengesahan 10 Akaun Backblaze B2 (Tanpa Proxy)", box=box.ROUNDED, header_style="bold yellow")
    tbl_b2.add_column("Slot", style="bold white")
    tbl_b2.add_column("Nama Bucket", style="cyan")
    tbl_b2.add_column("Key ID", style="dim")
    tbl_b2.add_column("Status", justify="center")
    tbl_b2.add_column("Diguna / Baki Selamat", justify="right", style="green")
    tbl_b2.add_column("Latensi", justify="right")
    tbl_b2.add_column("Catatan / Ralat", style="yellow")

    for r in b2_results:
        st = "[bold green]LULUS[/bold green]" if r["ok"] else "[bold red]GAGAL[/bold red]"
        cap_txt = f"{r['used_mb']} MB / {r['free_safe_gb']} GB" if r["ok"] else "-"
        note = ", ".join(r["capabilities"][:3]) if r["ok"] else r["error"]
        tbl_b2.add_row(r["slot"], r["bucket_name"], r["key_id_masked"], st, cap_txt, f"{r['latency_ms']} ms", note)
    console.print(tbl_b2)

    # Jadual 2: Keputusan 10 Akaun Upstash Redis
    tbl_rd = Table(title="2. Laporan Pengesahan 10 Akaun Upstash Redis", box=box.ROUNDED, header_style="bold yellow")
    tbl_rd.add_column("Slot", style="bold white")
    tbl_rd.add_column("Endpoint REST URL", style="cyan")
    tbl_rd.add_column("Status", justify="center")
    tbl_rd.add_column("Ujian R/W", justify="center")
    tbl_rd.add_column("DBSIZE", justify="right")
    tbl_rd.add_column("Latensi", justify="right")
    tbl_rd.add_column("Catatan / Ralat", style="yellow")

    for r in redis_results:
        st = "[bold green]LULUS[/bold green]" if r["ok"] else "[bold red]GAGAL[/bold red]"
        rw = "[green]PING+SET+GET+DEL[/green]" if r["rw_verified"] else "-"
        tbl_rd.add_row(r["slot"], r["endpoint"], st, rw, str(r["dbsize"]), f"{r['latency_ms']} ms", r["error"] or "OK")
    console.print(tbl_rd)

    # Jadual 3: Keputusan 10 Akaun Upstash Vector
    tbl_vc = Table(title="3. Laporan Pengesahan 10 Akaun Upstash Vector", box=box.ROUNDED, header_style="bold yellow")
    tbl_vc.add_column("Slot", style="bold white")
    tbl_vc.add_column("Endpoint REST URL", style="cyan")
    tbl_vc.add_column("Status", justify="center")
    tbl_vc.add_column("Dimensi / Model", style="green")
    tbl_vc.add_column("Jumlah Vektor", justify="right")
    tbl_vc.add_column("Latensi", justify="right")
    tbl_vc.add_column("Catatan / Ralat", style="yellow")

    for r in vector_results:
        st = "[bold green]LULUS[/bold green]" if r["ok"] else "[bold red]GAGAL[/bold red]"
        dim_info = f"{r['dimension']}D ({r['embedding_model']})" if r["ok"] else "-"
        tbl_vc.add_row(
            r["slot"],
            r["endpoint"],
            st,
            dim_info,
            str(r["vector_count"]),
            f"{r['latency_ms']} ms",
            r["error"] or f"Query OK ({r['similarity']})",
        )
    console.print(tbl_vc)

    b2_ok = sum(1 for x in b2_results if x["ok"])
    rd_ok = sum(1 for x in redis_results if x["ok"])
    vc_ok = sum(1 for x in vector_results if x["ok"])
    total_free_gb = round(sum(float(x["free_safe_gb"]) for x in b2_results if x["ok"]), 2)
    elapsed_sec = round(time.time() - t_start, 2)

    report_payload = {
        "tested_at_myt": datetime.now(tz=MYT).isoformat(),
        "elapsed_sec": elapsed_sec,
        "summary": {
            "b2_passed": f"{b2_ok}/10",
            "b2_total_safe_capacity_gb": total_free_gb,
            "redis_passed": f"{rd_ok}/10",
            "vector_passed": f"{vc_ok}/10",
            "all_30_accounts_ready": bool(b2_ok == 10 and rd_ok == 10 and vc_ok == 10),
        },
        "b2_accounts": b2_results,
        "redis_accounts": redis_results,
        "vector_accounts": vector_results,
    }
    AUDIT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    AUDIT_REPORT_PATH.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    verdict_style = "bold green" if (b2_ok == 10 and rd_ok == 10 and vc_ok == 10) else "bold yellow"
    console.print(
        Panel(
            f"[{verdict_style}]KEPUTUSAN KESELURUHAN ({elapsed_sec}s):[/{verdict_style}]\n"
            f"• Backblaze B2 : [bold]{b2_ok}/10 Lulus[/bold] (Jumlah Kapasiti Selamat Tersedia: [bold green]{total_free_gb} GB[/bold green])\n"
            f"• Upstash Redis: [bold]{rd_ok}/10 Lulus[/bold]\n"
            f"• Upstash Vector: [bold]{vc_ok}/10 Lulus[/bold]\n"
            f"• Laporan JSON : {AUDIT_REPORT_PATH}",
            border_style="green" if (b2_ok == 10 and rd_ok == 10 and vc_ok == 10) else "yellow",
        )
    )


if __name__ == "__main__":
    main()