#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - DIAGNOSTIK PENUH BLUESKY AT-PROTOCOL (EXP17)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp17_bluesky_atproto_diagnostic.py
#
# FUNGSI UJIAN:
# 1. Membaca PS2N_BLUESKY_HANDLE & PS2N_BLUESKY_APP_PASSWORD dari .env.local.
# 2. Menyemak sesi AT-Protocol, DID, PDS, status emel, & skop kebenaran JWT.
# 3. Ujian Pos Teks (<300 aksara) + Facets Hashtag + Komen Pertama (Reply Thread).
# 4. Ujian Pos Gambar (uploadBlob + aspectRatio) + Komen Pertama.
# 5. Ujian Pos Video MP4 (video.bsky.app + getJobStatus) + Komen Pertama.
# 6. Pilihan --cleanup untuk memadam semua pos ujian selepas disemak.
# ==============================================================================

import argparse
import base64
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"
TEMP_DIR = PROJECT_ROOT / "temp" / "exp17_bluesky_test"
REPORT_JSON_PATH = PROJECT_ROOT / "temp" / "exp17_bluesky_report.json"

MYT = timezone(timedelta(hours=8))
BSKY_PUBLIC_PDS = "https://bsky.social"
BSKY_VIDEO_SERVICE = "https://video.bsky.app"
BSKY_MAX_CHARS = 300


# ==============================================================================
# 1. PEMUAT .ENV.LOCAL & PENYAHKOD JWT KEBENARAN
# ==============================================================================
def load_env_local(env_path: Path) -> Dict[str, str]:
    loaded: Dict[str, str] = {}
    if not env_path.exists():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and v and "xxxxx" not in v.lower():
            os.environ[k] = v
            loaded[k] = v
    return loaded


def decode_jwt_payload(jwt_token: str) -> Dict[str, Any]:
    try:
        parts = jwt_token.split(".")
        if len(parts) < 2:
            return {}
        payload_b64 = parts[1]
        padding = "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8")
        return json.loads(decoded)
    except Exception:
        return {}


# ==============================================================================
# 2. PEMBINA FACETS (HASHTAG & LINK BOLEH KLIK DALAM BLUESKY)
# ==============================================================================
def build_bsky_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    text_bytes = text.encode("utf-8")

    # 1. Kesan URL penuh (https://...)
    for m in re.finditer(r"https?://[^\s)\]]+", text):
        url_str = m.group(0).rstrip(".,!?")
        start_b = len(text[: m.start()].encode("utf-8"))
        end_b = start_b + len(url_str.encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": start_b, "byteEnd": end_b},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url_str}],
            }
        )

    # 2. Kesan Hashtag (#PS2Malaysia dll.)
    for m in re.finditer(r"(?:^|\s)(#[A-Za-z0-9_]+)", text):
        tag_full = m.group(1)
        tag_clean = tag_full[1:]
        tag_char_start = m.start(1)
        start_b = len(text[:tag_char_start].encode("utf-8"))
        end_b = start_b + len(tag_full.encode("utf-8"))
        if end_b <= len(text_bytes):
            facets.append(
                {
                    "index": {"byteStart": start_b, "byteEnd": end_b},
                    "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag_clean}],
                }
            )

    return facets


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ==============================================================================
# 3. PENJANA MEDIA UJIAN (KAD PNG 1280x720 & VIDEO MP4 H.264 4 SAAT)
# ==============================================================================
def _resolve_ffmpeg_exe() -> str:
    try:
        iio = importlib.import_module("imageio_ffmpeg")
        exe = str(iio.get_ffmpeg_exe()).strip()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff
    raise FileNotFoundError("FFmpeg tidak ditemui melalui imageio_ffmpeg atau PATH sistem.")


def generate_test_media(work_dir: Path, timestamp_str: str) -> Tuple[Path, Path]:
    work_dir.mkdir(parents=True, exist_ok=True)
    img_path = work_dir / "bsky_test_card.png"
    vid_path = work_dir / "bsky_test_video.mp4"

    # Lukis kad gambar 1280x720 (nisbah 16:9)
    im = Image.new("RGB", (1280, 720), (14, 22, 48))
    draw = ImageDraw.Draw(im)
    for y in range(720):
        r = int(12 + (y / 720) * 18)
        g = int(20 + (y / 720) * 42)
        b = int(48 + (y / 720) * 78)
        draw.line([(0, y), (1280, y)], fill=(r, g, b))

    draw.rounded_rectangle([(60, 60), (1220, 660)], radius=32, fill=(10, 16, 34), outline=(56, 189, 248), width=4)

    try:
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 54)
        f_sub = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 32)
        f_tag = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
    except Exception:
        f_title = f_sub = f_tag = ImageFont.load_default()

    draw.text((110, 120), "BLUESKY AT-PROTOCOL DIAGNOSTIC", font=f_tag, fill=(56, 189, 248))
    draw.text((110, 220), "PS2 RETRO NOSTALGIA", font=f_title, fill=(255, 255, 255))
    draw.text((110, 310), "Klip Klasik • Kisah Retro • Koleksi Era 2000-an", font=f_sub, fill=(186, 230, 253))
    draw.text((110, 440), f"Ujian Automasi Media & Video ({timestamp_str})", font=f_sub, fill=(148, 163, 184))
    draw.text((110, 560), "@ps2retro.bsky.social  |  Komuniti Gamer Malaysia", font=f_tag, fill=(125, 211, 252))
    im.save(img_path, format="PNG")

    # Bina video MP4 4 saat (H.264 yuv420p + AAC stereo) serasi spesifikasi video.bsky.app
    ffmpeg_exe = _resolve_ffmpeg_exe()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-loop", "1",
        "-framerate", "24",
        "-i", str(img_path),
        "-f", "lavfi",
        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", "4.0",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-r", "24",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(vid_path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 or not vid_path.exists():
        raise RuntimeError(f"FFmpeg gagal bina video ujian: {res.stderr[-250:]}")

    return img_path, vid_path


# ==============================================================================
# 4. KLIEN UJIAN BLUESKY AT-PROTOCOL
# ==============================================================================
class BlueskyDiagnosticClient:
    def __init__(self, handle: str, app_password: str) -> None:
        self.handle = handle.strip().lstrip("@")
        self.app_password = app_password.strip()
        self.did: str = ""
        self.pds_url: str = BSKY_PUBLIC_PDS
        self.access_jwt: str = ""
        self.refresh_jwt: str = ""
        self.session_info: Dict[str, Any] = {}
        self.jwt_claims: Dict[str, Any] = {}

    def login_and_inspect(self) -> Dict[str, Any]:
        url = f"{BSKY_PUBLIC_PDS}/xrpc/com.atproto.server.createSession"
        resp = requests.post(
            url,
            json={"identifier": self.handle, "password": self.app_password},
            timeout=25,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Log masuk Bluesky gagal (HTTP {resp.status_code}): {resp.text}")

        data = resp.json()
        self.did = str(data.get("did", ""))
        self.handle = str(data.get("handle", self.handle))
        self.access_jwt = str(data.get("accessJwt", ""))
        self.refresh_jwt = str(data.get("refreshJwt", ""))

        # Kesan PDS sebenar akaun daripada didDoc
        did_doc = data.get("didDoc") or {}
        for svc in did_doc.get("service") or []:
            if svc.get("id") == "#atproto_pds" and svc.get("serviceEndpoint"):
                self.pds_url = str(svc["serviceEndpoint"]).rstrip("/")
                break

        # Semak maklumat sesi penuh (getSession)
        s_resp = requests.get(
            f"{self.pds_url}/xrpc/com.atproto.server.getSession",
            headers={"Authorization": f"Bearer {self.access_jwt}"},
            timeout=20,
        )
        self.session_info = s_resp.json() if s_resp.status_code == 200 else data
        self.jwt_claims = decode_jwt_payload(self.access_jwt)
        return self.session_info

    def _auth_headers(self, content_type: Optional[str] = "application/json") -> Dict[str, str]:
        h = {"Authorization": f"Bearer {self.access_jwt}"}
        if content_type:
            h["Content-Type"] = content_type
        return h

    def post_record(
        self,
        text: str,
        embed: Optional[Dict[str, Any]] = None,
        reply_ref: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if len(text) > BSKY_MAX_CHARS:
            raise ValueError(f"Teks melebihi had 300 aksara Bluesky ({len(text)} aksara).")

        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "langs": ["ms", "en"],
            "createdAt": utc_now_iso(),
        }
        facets = build_bsky_facets(text)
        if facets:
            record["facets"] = facets
        if embed:
            record["embed"] = embed
        if reply_ref:
            record["reply"] = reply_ref

        resp = requests.post(
            f"{self.pds_url}/xrpc/com.atproto.repo.createRecord",
            headers=self._auth_headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "record": record,
            },
            timeout=30,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"createRecord gagal (HTTP {resp.status_code}): {resp.text}")
        res_json = resp.json()
        uri = str(res_json["uri"])
        rkey = uri.split("/")[-1]
        res_json["web_url"] = f"https://bsky.app/profile/{self.handle}/post/{rkey}"
        res_json["rkey"] = rkey
        return res_json

    def upload_image_blob(self, image_path: Path) -> Dict[str, Any]:
        with Image.open(image_path) as im:
            w, h = im.size
        img_bytes = image_path.read_bytes()
        resp = requests.post(
            f"{self.pds_url}/xrpc/com.atproto.repo.uploadBlob",
            headers=self._auth_headers(content_type="image/png"),
            data=img_bytes,
            timeout=45,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"uploadBlob gambar gagal (HTTP {resp.status_code}): {resp.text}")
        blob_obj = resp.json()["blob"]
        return {
            "$type": "app.bsky.embed.images",
            "images": [
                {
                    "alt": "Kad diagnostik PS2 Retro Nostalgia Malaysia",
                    "image": blob_obj,
                    "aspectRatio": {"width": int(w), "height": int(h)},
                }
            ],
        }

    def _get_video_service_token(self) -> str:
        # Dapatkan lxm token khusus untuk video.bsky.app
        pds_host = self.pds_url.replace("https://", "").replace("http://", "")
        aud = f"did:web:{pds_host}"
        resp = requests.get(
            f"{self.pds_url}/xrpc/com.atproto.server.getServiceAuth",
            headers=self._auth_headers(content_type=None),
            params={
                "aud": aud,
                "lxm": "com.atproto.repo.uploadBlob",
                "exp": int(time.time()) + 1800,
            },
            timeout=20,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"getServiceAuth untuk video gagal (HTTP {resp.status_code}): {resp.text}")
        return str(resp.json()["token"])

    def upload_video_and_wait(self, video_path: Path) -> Dict[str, Any]:
        service_token = self._get_video_service_token()
        vid_bytes = video_path.read_bytes()

        up_url = f"{BSKY_VIDEO_SERVICE}/xrpc/app.bsky.video.uploadVideo"
        resp = requests.post(
            up_url,
            headers={
                "Authorization": f"Bearer {service_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(vid_bytes)),
            },
            params={"did": self.did, "name": video_path.name},
            data=vid_bytes,
            timeout=90,
        )

        # HTTP 409 bermaksud video serupa sudah wujud dan dipulangkan terus dalam JSON
        if resp.status_code not in (200, 409):
            raise RuntimeError(f"uploadVideo gagal (HTTP {resp.status_code}): {resp.text}")

        job_data = resp.json()
        job_id = str(job_data.get("jobId") or (job_data.get("jobStatus") or {}).get("jobId") or "")
        blob_obj = job_data.get("blob")

        if not blob_obj and job_id:
            status_url = f"{BSKY_VIDEO_SERVICE}/xrpc/app.bsky.video.getJobStatus"
            for _ in range(30):
                st_resp = requests.get(
                    status_url,
                    headers={"Authorization": f"Bearer {service_token}"},
                    params={"jobId": job_id},
                    timeout=20,
                )
                if st_resp.status_code == 200:
                    st_json = st_resp.json().get("jobStatus") or st_resp.json()
                    state = str(st_json.get("state", ""))
                    if state == "JOB_STATE_COMPLETED" and st_json.get("blob"):
                        blob_obj = st_json["blob"]
                        break
                    if state == "JOB_STATE_FAILED":
                        raise RuntimeError(f"Pemprosesan video Bluesky gagal: {json.dumps(st_json)}")
                time.sleep(2.0)

        if not blob_obj:
            raise RuntimeError(f"Tamat masa menunggu pemprosesan video Bluesky (jobId={job_id}).")

        return {
            "$type": "app.bsky.embed.video",
            "video": blob_obj,
            "alt": "Klip video ujian PS2 Retro Nostalgia",
            "aspectRatio": {"width": 1280, "height": 720},
        }

    def delete_record(self, rkey: str) -> bool:
        resp = requests.post(
            f"{self.pds_url}/xrpc/com.atproto.repo.deleteRecord",
            headers=self._auth_headers(),
            json={
                "repo": self.did,
                "collection": "app.bsky.feed.post",
                "rkey": rkey,
            },
            timeout=20,
        )
        return resp.status_code == 200


# ==============================================================================
# 5. ORKESTRASI UJIAN & PAPARAN RICH TERMINAL
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(description="EXP17: Diagnostik Penuh Bluesky AT-Protocol")
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Padam semula semua pos & komen ujian daripada profil Bluesky selepas selesai.",
    )
    args = parser.parse_args()

    loaded_map = load_env_local(ENV_LOCAL_PATH)
    bsky_handle = (
        os.getenv("PS2N_BLUESKY_HANDLE")
        or os.getenv("BLUESKY_HANDLE")
        or os.getenv("BSKY_HANDLE")
        or ""
    ).strip()
    bsky_pass = (
        os.getenv("PS2N_BLUESKY_APP_PASSWORD")
        or os.getenv("BLUESKY_APP_PASSWORD")
        or os.getenv("BSKY_APP_PASSWORD")
        or ""
    ).strip()

    now_myt = datetime.now(tz=MYT)
    ts_display = now_myt.strftime("%d/%m/%Y %I:%M:%S %p MYT")

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: UJIAN DIAGNOSTIK BLUESKY AT-PROTOCOL (EXP17)[/bold cyan]\n"
            f"[dim]Masa Semakan: {ts_display} | Sumber Kunci: {ENV_LOCAL_PATH}[/dim]",
            border_style="cyan",
        )
    )

    if not bsky_handle or not bsky_pass:
        bsky_keys_found = [k for k in loaded_map if "BSKY" in k.upper() or "BLUESKY" in k.upper()]
        console.print(
            Panel(
                "[bold red]❌ RALAT KREDENSIAL:[/bold red] Kunci Bluesky belum terbaca dari [cyan].env.local[/cyan].\n"
                f"Kunci dikesan: [yellow]{bsky_keys_found or 'Tiada'}[/yellow] | "
                f"Handle: [yellow]{bsky_handle or '(kosong)'}[/yellow] | "
                f"Pass len: [yellow]{len(bsky_pass)}[/yellow]",
                border_style="red",
            )
        )
        sys.exit(1)

    client = BlueskyDiagnosticClient(handle=bsky_handle, app_password=bsky_pass)

    # Langkah 1: Pengesahan Sesi & Permission JWT
    with console.status("[bold cyan]1. Mengesahkan log masuk & menyemak kebenaran kunci App Password...[/bold cyan]"):
        sess = client.login_and_inspect()

    scope_str = str(client.jwt_claims.get("scope", "tidak diketahui"))
    email_confirmed = bool(sess.get("emailConfirmed", False))
    active_status = bool(sess.get("active", True))
    dm_allowed = "Privileged" in scope_str

    perm_tbl = Table(title="Status Akaun & Kebenaran Kunci Bluesky", box=box.ROUNDED, header_style="bold yellow")
    perm_tbl.add_column("Parameter", style="bold white")
    perm_tbl.add_column("Nilai / Status", style="cyan")
    perm_tbl.add_row("Handle Rasmi", f"@{client.handle}")
    perm_tbl.add_row("DID Unik Akaun", client.did)
    perm_tbl.add_row("Pelayan PDS", client.pds_url)
    perm_tbl.add_row("Status Akaun", "[green]AKTIF[/green]" if active_status else "[red]TIDAK AKTIF[/red]")
    perm_tbl.add_row(
        "Pengesahan Emel",
        "[green]DISAHKAN (Video Upload Dibenarkan)[/green]"
        if email_confirmed
        else "[bold red]BELUM DISAHKAN (Video Upload Mungkin Disekat!)[/bold red]",
    )
    perm_tbl.add_row("Skop App Password", f"{scope_str} (Akses DM: {'Ya' if dm_allowed else 'Tidak — Selamat'})")
    perm_tbl.add_row("Had Aksara Pos / Komen", f"{BSKY_MAX_CHARS} aksara (Graphemes)")
    console.print(perm_tbl)

    if not email_confirmed:
        console.print(
            "[bold yellow]⚠️ PERINGATAN:[/bold yellow] Sila buka peti masuk emel pendaftaran anda dan klik pautan pengesahan Bluesky "
            "supaya muat naik video (`video.bsky.app`) dibenarkan sepenuhnya."
        )

    created_rkeys: List[str] = []
    results_summary: List[Tuple[str, str, str, str]] = []

    # Langkah 2: Ujian Pos Teks + Komen Pertama (Reply Thread)
    with console.status("[bold cyan]2. Menghantar Ujian 1: Pos Teks + Komen Pertama (Reply Thread)...[/bold cyan]"):
        text_post_body = (
            "Salam geng retro Malaysia! Malam-malam macam ni memang menggamit memori zaman balik sekolah dulu "
            "singgah kedai game layan PS2 dengan kawan-kawan. Game apa paling korang susah nak lupa sampai sekarang? "
            "#PS2Malaysia #RetroGamingMY"
        )
        res_t1 = client.post_record(text=text_post_body)
        created_rkeys.append(res_t1["rkey"])

        reply_t1 = client.post_record(
            text="Info lanjut & koleksi plug-and-play PS2 boleh usha terus di kedai rasmi kami atau klik pautan di bio profil.",
            reply_ref={
                "root": {"uri": res_t1["uri"], "cid": res_t1["cid"]},
                "parent": {"uri": res_t1["uri"], "cid": res_t1["cid"]},
            },
        )
        created_rkeys.append(reply_t1["rkey"])
        results_summary.append(("1. Pos Teks + Komen", "[green]BERJAYA[/green]", f"{len(text_post_body)}/300 aksara", res_t1["web_url"]))

    # Langkah 3: Jana Media Ujian & Hantar Ujian 2: Pos Bergambar + Komen Pertama
    with console.status("[bold cyan]3. Menjana media & menghantar Ujian 2: Pos Gambar + Komen Pertama...[/bold cyan]"):
        img_path, vid_path = generate_test_media(TEMP_DIR, ts_display)
        img_embed = client.upload_image_blob(img_path)
        img_post_body = (
            "Ujian paparan kad visual beresolusi tinggi untuk komuniti PS2 Retro Nostalgia di Bluesky. "
            "Gambar bersih di pos utama, pautan info di ruangan komen pertama! #PlayStation2 #PS2Retro"
        )
        res_t2 = client.post_record(text=img_post_body, embed=img_embed)
        created_rkeys.append(res_t2["rkey"])

        reply_t2 = client.post_record(
            text="Komen pertama automatik pada pos bergambar berfungsi dengan lancar.",
            reply_ref={
                "root": {"uri": res_t2["uri"], "cid": res_t2["cid"]},
                "parent": {"uri": res_t2["uri"], "cid": res_t2["cid"]},
            },
        )
        created_rkeys.append(reply_t2["rkey"])
        results_summary.append(("2. Pos Gambar + Komen", "[green]BERJAYA[/green]", "PNG 1280x720 + aspectRatio", res_t2["web_url"]))

    # Langkah 4: Ujian 3: Pos Video MP4 + Komen Pertama
    with console.status("[bold cyan]4. Memuat naik & memproses Ujian 3: Video MP4 (video.bsky.app)...[/bold cyan]"):
        try:
            vid_embed = client.upload_video_and_wait(vid_path)
            vid_post_body = (
                "Ujian klip video MP4 berdefinisi tinggi terus ke suapan Bluesky! "
                "Klip nostalgia era 2000-an kini sedia dimainkan. #PS2Malaysia #GamingNostalgia"
            )
            res_t3 = client.post_record(text=vid_post_body, embed=vid_embed)
            created_rkeys.append(res_t3["rkey"])

            reply_t3 = client.post_record(
                text="Komen pertama automatik pada pos video MP4 berjaya diterbitkan.",
                reply_ref={
                    "root": {"uri": res_t3["uri"], "cid": res_t3["cid"]},
                    "parent": {"uri": res_t3["uri"], "cid": res_t3["cid"]},
                },
            )
            created_rkeys.append(reply_t3["rkey"])
            results_summary.append(("3. Pos Video + Komen", "[green]BERJAYA[/green]", "MP4 H.264 + AAC 4s", res_t3["web_url"]))
        except Exception as vid_exc:
            results_summary.append(("3. Pos Video + Komen", "[bold red]GAGAL[/bold red]", str(vid_exc)[:80], "-"))

    # Paparan Jadual Keputusan Ujian
    res_tbl = Table(title="Keputusan Ujian Penerbitan Bluesky (EXP17)", box=box.ROUNDED, header_style="bold green")
    res_tbl.add_column("Jenis Ujian", style="bold white")
    res_tbl.add_column("Status", style="cyan")
    res_tbl.add_column("Spesifikasi", style="white")
    res_tbl.add_column("Pautan Pos Terus", style="bright_blue")
    for row in results_summary:
        res_tbl.add_row(*row)
    console.print(res_tbl)

    # Pilihan Cleanup jika --cleanup disertakan
    if args.cleanup and created_rkeys:
        with console.status("[bold yellow]Membersihkan semula semua pos & komen ujian daripada profil...[/bold yellow]"):
            deleted_cnt = sum(1 for rk in reversed(created_rkeys) if client.delete_record(rk))
        console.print(f"[bold yellow]🧹 Selesai memadam {deleted_cnt}/{len(created_rkeys)} rekod ujian daripada profil Bluesky.[/bold yellow]")
    else:
        console.print(
            "[dim]💡 Tip: Semak paparan pos teks, gambar, video & komen di profil Bluesky anda. "
            "Jika mahu padam semula pos ujian ini secara automatik, jalankan dengan bendera [bold]--cleanup[/bold].[/dim]"
        )

    REPORT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON_PATH.write_text(
        json.dumps(
            {
                "tested_at_myt": ts_display,
                "handle": client.handle,
                "did": client.did,
                "pds_url": client.pds_url,
                "email_confirmed": email_confirmed,
                "scope": scope_str,
                "results": [
                    {"test": r[0], "status": re.sub(r"\[/?[^\]]+\]", "", r[1]), "spec": r[2], "url": r[3]}
                    for r in results_summary
                ],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
