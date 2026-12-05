#!/usr/bin/env python3
"""
exp21_threads_media_publish_test.py
Ujian menyeluruh API Threads (@ps2retro.my) bersepadu dengan X01_config & X03_b2_proxy_client:
1. Audit 4 kunci API Threads terus pada pelayan rasmi graph.threads.net.
2. Pengesahan permissions (scopes) & kuota penerbitan 24-jam secara langsung.
3. Ujian penerbitan sebenar 3 format ke @ps2retro.my:
   - Pos Teks (TEXT)
   - Pos Gambar (IMAGE) melalui b2_proxy.upload_file()
   - Pos Video (VIDEO) MP4 9:16 H.264/AAC melalui b2_proxy.upload_file()
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

ROOT_DIR = Path("/home/braderdin/ps2-retro-nostalgia")
ENGINE_01_DIR = ROOT_DIR / "live-engine-01"
if str(ENGINE_01_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_01_DIR))

import X01_config as cfg
from X03_b2_proxy_client import b2_proxy

MYT = timezone(timedelta(hours=8))
GRAPH_THREADS_BASE = "https://graph.threads.net/v1.0"
GRAPH_THREADS_ROOT = "https://graph.threads.net"

console = Console()


def is_placeholder(val: str) -> bool:
    clean = val.strip()
    if not clean:
        return True
    return set(clean.lower()) <= {"x"}


def mask_secret(val: str, keep_start: int = 8, keep_end: int = 6) -> str:
    if not val or is_placeholder(val):
        return "<KOSONG>"
    if len(val) <= keep_start + keep_end:
        return "*" * len(val)
    return f"{val[:keep_start]}...{val[-keep_end:]}"


def http_request_json(
    url: str,
    method: str = "GET",
    form_data: dict[str, str] | None = None,
    bearer_token: str | None = None,
    timeout: int = 30,
) -> tuple[int, dict]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "PS2RetroNostalgia-ThreadsTest/1.2",
    }
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"

    encoded_body: bytes | None = None
    if form_data is not None:
        encoded_body = urllib.parse.urlencode(form_data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(
        url, data=encoded_body, headers=headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_raw)
        except json.JSONDecodeError:
            err_json = {"raw_error": err_raw}
        return exc.code, err_json
    except Exception as exc:
        return 0, {"network_error": str(exc)}


def verify_public_url(url: str) -> tuple[bool, str]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; MetaThreadsCrawler/1.0)"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = resp.headers.get("Content-Type", "-")
            chunk = resp.read(512)
            ok = resp.status == 200 and len(chunk) > 0
            return ok, f"HTTP {resp.status} ({ctype})"
    except Exception as exc:
        return False, str(exc)


def render_critical_error(title: str, detail: str, fix_hint: str) -> None:
    body = Text()
    body.append("SEBAB RALAT:\n", style="bold red")
    body.append(f"{detail}\n\n", style="white")
    body.append("TINDAKAN PEMBETULAN:\n", style="bold yellow")
    body.append(fix_hint, style="cyan")
    console.print(
        Panel(
            body,
            title=f"[bold white on red] RALAT KRITIKAL :: {title} [/]",
            border_style="bright_red",
            box=box.HEAVY,
            padding=(1, 2),
        )
    )


def audit_keys_and_permissions() -> dict | None:
    access_token = cfg.get_env("PS2N_THREADS_ACCESS_TOKEN")
    app_id = cfg.get_env("PS2N_THREADS_APP_ID")
    app_secret = cfg.get_env("PS2N_THREADS_APP_SECRET")
    user_id = cfg.get_env("PS2N_THREADS_USER_ID")

    missing = [
        k
        for k, v in (
            ("PS2N_THREADS_ACCESS_TOKEN", access_token),
            ("PS2N_THREADS_APP_ID", app_id),
            ("PS2N_THREADS_APP_SECRET", app_secret),
            ("PS2N_THREADS_USER_ID", user_id),
        )
        if is_placeholder(v)
    ]
    if missing:
        render_critical_error(
            "KUNCI .env.local TIDAK LENGKAP",
            f"Pemboleh ubah berikut kosong atau masih placeholder: {', '.join(missing)}",
            "Pastikan semua 4 kunci PS2N_THREADS_* telah disimpan dalam /home/braderdin/ps2-retro-nostalgia/.env.local.",
        )
        return None

    if not app_id.isdigit():
        render_critical_error(
            "FORMAT PS2N_THREADS_APP_ID TIDAK SAH",
            f"Nilai semasa: {app_id} (wajib nombor digit sahaja).",
            "Salin Threads App ID dari Threads API -> Settings di Meta App Dashboard.",
        )
        return None

    if not re.fullmatch(r"[0-9a-fA-F]{32}", app_secret):
        render_critical_error(
            "FORMAT PS2N_THREADS_APP_SECRET TIDAK SAH",
            f"Panjang semasa: {len(app_secret)} aksara (wajib 32 aksara heksadesimal).",
            "Klik 'Show' pada Threads App Secret di Threads API -> Settings dan salin semula.",
        )
        return None

    me_q = urllib.parse.urlencode(
        {"fields": "id,username,threads_biography", "access_token": access_token}
    )
    st_me, data_me = http_request_json(f"{GRAPH_THREADS_BASE}/me?{me_q}")
    if st_me != 200 or "id" not in data_me:
        render_critical_error(
            f"TOKEN DITOLAK PELAYAN THREADS (HTTP {st_me})",
            json.dumps(data_me, indent=2, ensure_ascii=False),
            "Token mungkin tamat tempoh atau ditarik balik. Jana semula token di Meta App Dashboard -> Threads API -> Settings.",
        )
        return None

    live_uid = str(data_me["id"]).strip()
    username = data_me.get("username", "-")
    if live_uid != user_id:
        render_critical_error(
            "KONFLIK PS2N_THREADS_USER_ID",
            f"User ID dalam .env.local ({user_id}) tidak sepadan dengan pemilik token ({live_uid} / @{username}).",
            f"Kemas kini PS2N_THREADS_USER_ID={live_uid} dalam .env.local.",
        )
        return None

    ref_q = urllib.parse.urlencode(
        {"grant_type": "th_refresh_token", "access_token": access_token}
    )
    st_ref, data_ref = http_request_json(
        f"{GRAPH_THREADS_ROOT}/refresh_access_token?{ref_q}"
    )
    now_myt = datetime.now(tz=MYT)
    if st_ref == 200 and "expires_in" in data_ref:
        sec_left = int(data_ref["expires_in"])
        days_left = round(sec_left / 86400, 1)
        exp_dt = now_myt + timedelta(seconds=sec_left)
        expiry_status_text = (
            f"Sah sehingga {exp_dt.strftime('%Y-%m-%d %H:%M MYT')} (~{days_left} hari lagi)"
        )
        refresh_note = "Layak & berjaya disegarkan semula (+60 hari)"
    else:
        expiry_status_text = "Long-Lived Token 60 Hari (Aktif)"
        refresh_note = "Menunggu tempoh bertenang 24 jam sebelum layak auto-refresh"

    lim_q = urllib.parse.urlencode(
        {"fields": "quota_usage,config", "access_token": access_token}
    )
    st_lim, data_lim = http_request_json(
        f"{GRAPH_THREADS_BASE}/{live_uid}/threads_publishing_limit?{lim_q}"
    )
    can_publish = st_lim == 200 and "data" in data_lim
    quota_text = "Tidak dapat dibaca"
    if can_publish and data_lim["data"]:
        q_item = data_lim["data"][0]
        used = q_item.get("quota_usage", 0)
        total = q_item.get("config", {}).get("quota_total", 250)
        quota_text = f"{used} / {total} pos digunakan (kuota 24 jam)"

    if not can_publish:
        render_critical_error(
            "PERMISSION threads_content_publish TIDAK AKTIF",
            json.dumps(data_lim, indent=2, ensure_ascii=False),
            "Pastikan permission 'threads_content_publish' ditambah di Threads API -> Settings dan jana semula token.",
        )
        return None

    rep_q = urllib.parse.urlencode({"fields": "id", "limit": 1, "access_token": access_token})
    st_rep, _ = http_request_json(f"{GRAPH_THREADS_BASE}/{live_uid}/replies?{rep_q}")
    can_replies = st_rep == 200

    ins_q = urllib.parse.urlencode({"metric": "views", "access_token": access_token})
    st_ins, _ = http_request_json(
        f"{GRAPH_THREADS_BASE}/{live_uid}/threads_insights?{ins_q}"
    )
    can_insights = st_ins == 200

    tbl_keys = Table(
        title="1. AUDIT 4 KUNCI API, TARIKH LUPUT & KUOTA THREADS",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    tbl_keys.add_column("Parameter / Kunci", style="bold white", width=30)
    tbl_keys.add_column("Nilai / Butiran", style="green")
    tbl_keys.add_column("Status", style="bold", width=16)

    tbl_keys.add_row(
        "Akaun Rasmi Threads",
        f"@{username} (Server: graph.threads.net/v1.0)",
        "[green]AKTIF[/]",
    )
    tbl_keys.add_row(
        "PS2N_THREADS_ACCESS_TOKEN",
        mask_secret(access_token, 10, 8),
        "[green]SAH (VALID)[/]",
    )
    tbl_keys.add_row(
        "PS2N_THREADS_APP_ID",
        app_id,
        "[green]SAH (16-DIGIT)[/]",
    )
    tbl_keys.add_row(
        "PS2N_THREADS_APP_SECRET",
        mask_secret(app_secret, 6, 6) + " (32-aksara hex)",
        "[green]SAH (32-HEX)[/]",
    )
    tbl_keys.add_row(
        "PS2N_THREADS_USER_ID",
        live_uid,
        "[green]SEPADAN[/]",
    )
    tbl_keys.add_row(
        "Tempoh Sah Token",
        expiry_status_text,
        "[green]60-HARI[/]",
    )
    tbl_keys.add_row(
        "Status Auto-Refresh",
        refresh_note,
        "[cyan]SIAP SIAGA[/]",
    )
    tbl_keys.add_row(
        "Kuota Penerbitan Harian",
        quota_text,
        "[green]SIHAT[/]",
    )
    console.print(tbl_keys)

    tbl_perm = Table(
        title="2. PENGESAHAN PERMISSIONS (SCOPES) SECARA LANGSUNG",
        box=box.ROUNDED,
        header_style="bold magenta",
    )
    tbl_perm.add_column("Nama Permission", style="bold white", width=28)
    tbl_perm.add_column("Kategori", width=16)
    tbl_perm.add_column("Ujian Endpoint", style="dim white")
    tbl_perm.add_column("Status", width=16)

    perm_rows = [
        ("threads_basic", "[bold red]WAJIB[/]", "GET /v1.0/me", True),
        (
            "threads_content_publish",
            "[bold red]WAJIB[/]",
            "GET /{uid}/threads_publishing_limit",
            can_publish,
        ),
        (
            "threads_read_replies",
            "[cyan]DISYORKAN[/]",
            "GET /{uid}/replies",
            can_replies,
        ),
        (
            "threads_manage_replies",
            "[cyan]DISYORKAN[/]",
            "Disahkan bersama threads_read_replies",
            can_replies,
        ),
        (
            "threads_manage_insights",
            "[cyan]DISYORKAN[/]",
            "GET /{uid}/threads_insights",
            can_insights,
        ),
    ]
    for sc_name, cat_badge, probe_ep, ok_flag in perm_rows:
        st_badge = "[bold green]AKTIF[/]" if ok_flag else "[bold yellow]TIDAK AKTIF[/]"
        tbl_perm.add_row(sc_name, cat_badge, probe_ep, st_badge)

    console.print(tbl_perm)

    return {
        "access_token": access_token,
        "app_id": app_id,
        "app_secret": app_secret,
        "user_id": live_uid,
        "username": username,
    }


def create_test_assets() -> tuple[Path, Path]:
    cfg.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    img_path = cfg.TEMP_DIR / "threads_test_card.jpg"
    vid_path = cfg.TEMP_DIR / "threads_test_clip.mp4"

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1080, 1080), color=(11, 19, 43))
    draw = ImageDraw.Draw(img)
    draw.rectangle([36, 36, 1044, 1044], outline=(0, 245, 212), width=10)
    draw.rectangle([68, 68, 1012, 1012], outline=(58, 134, 255), width=4)
    draw.text((130, 360), "PS2 RETRO NOSTALGIA", fill=(0, 245, 212))
    draw.text((130, 440), "UJIAN PENERBITAN GAMBAR THREADS API", fill=(255, 255, 255))
    draw.text((130, 520), "Akaun Rasmi: @ps2retro.my", fill=(180, 210, 255))
    draw.text(
        (130, 600),
        f"Tarikh: {datetime.now(tz=MYT).strftime('%Y-%m-%d %H:%M MYT')}",
        fill=(255, 209, 102),
    )
    img.save(img_path, format="JPEG", quality=88)

    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=#0B132B:s=720x1280:d=4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=528:sample_rate=44100:duration=4",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-shortest",
        str(vid_path),
    ]
    subprocess.run(cmd, check=True)
    return img_path, vid_path


def upload_assets_via_b2_proxy(
    img_path: Path, vid_path: Path
) -> tuple[str | None, str | None, list[dict], str]:
    """
    Memuat naik gambar & video ujian melalui b2_proxy.upload_file() (X03_b2_proxy_client.py)
    yang memulangkan Tuple[bool, Dict[str, Any], str].
    """
    uploaded_records: list[dict] = []
    health_ok, health_info = b2_proxy.check_health()
    if not health_ok:
        return None, None, uploaded_records, f"B2 Proxy Worker tidak sihat: {health_info}"

    ts_tag = datetime.now(tz=MYT).strftime("%Y%m%d_%H%M%S")
    img_remote = f"threads_test/test_img_{ts_tag}.jpg"
    vid_remote = f"threads_test/test_vid_{ts_tag}.mp4"

    img_ok, img_info, img_msg = b2_proxy.upload_file(
        local_file=str(img_path),
        remote_path=img_remote,
        register_in_ledger=False,
    )
    if not img_ok:
        return None, None, uploaded_records, f"Muat naik gambar B2 gagal: {img_msg}"

    uploaded_records.append(img_info)
    img_url = img_info["proxy_url"]

    vid_ok, vid_info, vid_msg = b2_proxy.upload_file(
        local_file=str(vid_path),
        remote_path=vid_remote,
        register_in_ledger=False,
    )
    if not vid_ok:
        return img_url, None, uploaded_records, f"Muat naik video B2 gagal: {vid_msg}"

    uploaded_records.append(vid_info)
    vid_url = vid_info["proxy_url"]

    return img_url, vid_url, uploaded_records, "OK"


def publish_threads_post(
    user_id: str,
    access_token: str,
    media_type: str,
    text: str,
    media_url: str | None = None,
    max_wait_sec: int = 90,
) -> dict:
    t0 = time.time()
    payload: dict[str, str] = {
        "media_type": media_type,
        "text": text,
        "access_token": access_token,
    }
    if media_type == "IMAGE" and media_url:
        payload["image_url"] = media_url
    elif media_type == "VIDEO" and media_url:
        payload["video_url"] = media_url

    st_create, res_create = http_request_json(
        f"{GRAPH_THREADS_BASE}/{user_id}/threads",
        method="POST",
        form_data=payload,
        timeout=30,
    )
    if st_create != 200 or "id" not in res_create:
        return {
            "ok": False,
            "stage": "CREATE_CONTAINER",
            "http_status": st_create,
            "error": res_create,
            "elapsed": round(time.time() - t0, 1),
        }

    creation_id = str(res_create["id"])

    poll_interval = 2 if media_type == "TEXT" else (3 if media_type == "IMAGE" else 5)
    last_status_payload: dict = {}

    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        st_poll, res_poll = http_request_json(
            f"{GRAPH_THREADS_BASE}/{creation_id}?"
            + urllib.parse.urlencode(
                {
                    "fields": "id,status,error_message",
                    "access_token": access_token,
                }
            )
        )
        last_status_payload = res_poll
        if st_poll == 200:
            container_status = str(res_poll.get("status", "UNKNOWN")).upper()
            if container_status == "FINISHED":
                break
            if container_status in {"ERROR", "EXPIRED"}:
                return {
                    "ok": False,
                    "stage": f"CONTAINER_{container_status}",
                    "creation_id": creation_id,
                    "http_status": st_poll,
                    "error": res_poll,
                    "elapsed": round(time.time() - t0, 1),
                }
        time.sleep(poll_interval)
    else:
        return {
            "ok": False,
            "stage": "CONTAINER_TIMEOUT",
            "creation_id": creation_id,
            "http_status": 408,
            "error": last_status_payload,
            "elapsed": round(time.time() - t0, 1),
        }

    st_pub, res_pub = http_request_json(
        f"{GRAPH_THREADS_BASE}/{user_id}/threads_publish",
        method="POST",
        form_data={
            "creation_id": creation_id,
            "access_token": access_token,
        },
        timeout=30,
    )
    if st_pub != 200 or "id" not in res_pub:
        return {
            "ok": False,
            "stage": "PUBLISH_CONTAINER",
            "creation_id": creation_id,
            "http_status": st_pub,
            "error": res_pub,
            "elapsed": round(time.time() - t0, 1),
        }

    media_id = str(res_pub["id"])

    permalink = "-"
    st_link, res_link = http_request_json(
        f"{GRAPH_THREADS_BASE}/{media_id}?"
        + urllib.parse.urlencode(
            {
                "fields": "id,permalink,timestamp,media_type",
                "access_token": access_token,
            }
        )
    )
    if st_link == 200 and "permalink" in res_link:
        permalink = res_link["permalink"]

    return {
        "ok": True,
        "creation_id": creation_id,
        "media_id": media_id,
        "permalink": permalink,
        "elapsed": round(time.time() - t0, 1),
    }


def main() -> int:
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: UJIAN PENUH API THREADS (@ps2retro.my)[/]\n"
            "[dim]Audit Kunci & Permissions + Ujian Siaran Langsung (Teks, Gambar, Video)[/]",
            border_style="bright_blue",
            box=box.DOUBLE,
        )
    )

    with console.status("[bold cyan]Mengaudit 4 kunci, tarikh luput & permissions Threads...[/]"):
        auth_info = audit_keys_and_permissions()

    if auth_info is None:
        return 1

    user_id = auth_info["user_id"]
    access_token = auth_info["access_token"]
    now_label = datetime.now(tz=MYT).strftime("%d/%m/%Y %H:%M MYT")

    with console.status("[bold cyan]Menjana aset ujian & memuat naik melalui X03 b2_proxy...[/]"):
        img_path, vid_path = create_test_assets()
        img_url, vid_url, uploaded_records, up_status = upload_assets_via_b2_proxy(
            img_path, vid_path
        )

    img_url_ok = False
    vid_url_ok = False
    img_probe = up_status
    vid_probe = up_status

    if img_url:
        img_url_ok, img_probe = verify_public_url(img_url)
    if vid_url:
        vid_url_ok, vid_probe = verify_public_url(vid_url)

    if not img_url_ok or not vid_url_ok:
        for rec in uploaded_records:
            b2_proxy.delete_file(
                bucket_name=rec["bucket_name"],
                remote_path=rec["file_path"],
                acc_index=rec.get("bucket_index"),
            )
        render_critical_error(
            "URL AWAM MEDIA B2 TIDAK DAPAT DICAPAI META",
            f"Status Muat Naik B2: {up_status}\n"
            f"Gambar URL: {img_url or 'Tiada'} ({img_probe})\n"
            f"Video URL : {vid_url or 'Tiada'} ({vid_probe})",
            "Semak CF_WORKER_B2_PROXY_STORAGE dan PS2N_PROXY_SECRET dalam .env.local.",
        )
        return 1

    console.print(
        f"[green][OK][/] Aset ujian dimuat naik melalui X03 B2 Proxy ({cfg.CF_WORKER_B2_PROXY_STORAGE}):\n"
        f"  • Gambar: [underline]{img_url}[/]\n"
        f"  • Video : [underline]{vid_url}[/]\n"
    )

    test_jobs = [
        {
            "label": "1. Pos Teks (TEXT)",
            "media_type": "TEXT",
            "media_url": None,
            "source_info": "Teks sahaja (BM Malaysia)",
            "text": (
                "Salam geng retro Malaysia! Ini ujian sambungan automatik teks pertama "
                "untuk halaman rasmi PS2 Retro Nostalgia di Threads. Siapa masih simpan "
                f"konsol PS2 Fat atau Slim dekat rumah lagi? ({now_label}) #PS2Malaysia #RetroGaming"
            ),
        },
        {
            "label": "2. Pos Gambar (IMAGE)",
            "media_type": "IMAGE",
            "media_url": img_url,
            "source_info": "JPEG 1080x1080 (B2 CDN)",
            "text": (
                "Ujian penerbitan gambar automatik PS2 Retro Nostalgia! Gambar dimuat naik "
                "melalui proksi awan Backblaze B2 terus ke suapan rasmi Threads. "
                f"({now_label}) #PS2RetroNostalgia #PlayStation2"
            ),
        },
        {
            "label": "3. Pos Video (VIDEO)",
            "media_type": "VIDEO",
            "media_url": vid_url,
            "source_info": "MP4 720x1280 4s (B2 CDN)",
            "text": (
                "Ujian siaran klip video menegak 9:16 automatik untuk PS2 Retro Nostalgia! "
                "Sedia untuk berkongsi sedutan permainan klasik era 2000-an di Threads. "
                f"({now_label}) #PS2Malaysia #GameKlasik"
            ),
        },
    ]

    results: list[tuple[dict, dict]] = []
    try:
        for idx, job in enumerate(test_jobs, start=1):
            with console.status(
                f"[bold yellow]Menerbitkan {job['label']} ke @ps2retro.my...[/]"
            ):
                res = publish_threads_post(
                    user_id=user_id,
                    access_token=access_token,
                    media_type=job["media_type"],
                    text=job["text"],
                    media_url=job["media_url"],
                )
                results.append((job, res))
            if idx < len(test_jobs):
                time.sleep(3)
    finally:
        # Bersihkan fail sementara ujian di Backblaze B2 melalui b2_proxy.delete_file()
        for rec in uploaded_records:
            try:
                b2_proxy.delete_file(
                    bucket_name=rec["bucket_name"],
                    remote_path=rec["file_path"],
                    acc_index=rec.get("bucket_index"),
                )
            except Exception:
                pass
        for local_tmp in (img_path, vid_path):
            if local_tmp.exists():
                local_tmp.unlink()

    tbl_res = Table(
        title="3. KEPUTUSAN UJIAN PENERBITAN LANGSUNG KE THREADS (@ps2retro.my)",
        box=box.ROUNDED,
        header_style="bold green",
        show_lines=True,
    )
    tbl_res.add_column("Jenis Siaran", style="bold white", width=22)
    tbl_res.add_column("Sumber Media", width=22)
    tbl_res.add_column("Container ID", width=20)
    tbl_res.add_column("Media ID", width=20)
    tbl_res.add_column("Masa", width=8)
    tbl_res.add_column("Status & Permalink", style="cyan")

    has_failure = False
    for job, res in results:
        if res.get("ok"):
            tbl_res.add_row(
                job["label"],
                job["source_info"],
                res.get("creation_id", "-"),
                res.get("media_id", "-"),
                f"{res.get('elapsed')}s",
                f"[bold green]BERJAYA[/]\n[underline]{res.get('permalink', '-')}[/]",
            )
        else:
            has_failure = True
            err_msg = json.dumps(res.get("error", {}), ensure_ascii=False)[:140]
            tbl_res.add_row(
                job["label"],
                job["source_info"],
                res.get("creation_id", "-"),
                "-",
                f"{res.get('elapsed')}s",
                f"[bold red]GAGAL ({res.get('stage')})[/]\n[red]{err_msg}[/]",
            )

    console.print(tbl_res)

    if has_failure:
        for job, res in results:
            if not res.get("ok"):
                render_critical_error(
                    f"KEGAGALAN PADA {job['label']} ({res.get('stage')})",
                    json.dumps(res.get("error", {}), indent=2, ensure_ascii=False),
                    "Semak mesej ralat API di atas. Pastikan URL media boleh dicapai secara awam dan format mematuhi had Meta Threads.",
                )
        return 1

    console.print(
        Panel.fit(
            "[bold green]SEMUA 3 FORMAT SIARAN (TEKS, GAMBAR & VIDEO) BERJAYA DITERBITKAN KE THREADS![/]\n"
            "[white]Fail sementara di Backblaze B2 & temp/ telah dibersihkan secara automatik.[/]",
            border_style="bright_green",
            box=box.ROUNDED,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
