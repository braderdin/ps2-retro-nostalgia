#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL PENGHANTAR MEDIA TELETHON (Z10)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/Z10_telethon_media_sender.py
# FUNGSI: Menghantar video MP4 HD (1080x1920) & laporan siap ke Telegram Channel
#         menggunakan protokol MTProto Telethon (sokongan fail sehingga 2GB)
#         dengan kredensial berpusat daripada live-engine-01/X10_telegram_config.py.
# ==============================================================================

# [PENANDA FUNGSI: Z10_01_AUTO_VENV_DAN_IMPORT_KONFIGURASI_X10]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_MULTIMODAL_DIR = _THIS_FILE.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_LIVE_ENGINE_01_DIR = _PROJECT_ROOT / "live-engine-01"
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

for _p in (str(_MULTIMODAL_DIR), str(_LIVE_ENGINE_01_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import argparse
import asyncio
from datetime import datetime
import json
import re
import subprocess
import tempfile
import time
import traceback
from typing import Any, Callable, Dict, Optional, Tuple, Union

from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl.types import DocumentAttributeVideo

from X10_telegram_config import tg_config
from Z08_wan22_video_engine import find_ffmpeg_binary

# [PENANDA FUNGSI: Z10_02_PENGEKSTRAK_METADATA_VIDEO_DAN_THUMBNAIL]
Z10_DEFAULT_CHANNEL_ALIAS: str = "default"
Z10_DEFAULT_WIDTH: int = 1080
Z10_DEFAULT_HEIGHT: int = 1920


def probe_video_stream_info(video_path: Union[str, Path]) -> Dict[str, Any]:
    """Mengesan durasi (saat), lebar, dan tinggi sebenar fail video menggunakan ffmpeg."""
    vid_p = Path(video_path)
    info: Dict[str, Any] = {
        "duration_sec": 0,
        "width": Z10_DEFAULT_WIDTH,
        "height": Z10_DEFAULT_HEIGHT,
    }
    ff_bin = find_ffmpeg_binary()
    if not ff_bin or not vid_p.exists():
        return info

    proc = subprocess.run(
        [ff_bin, "-i", str(vid_p)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    stderr_txt = proc.stderr or ""
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_txt)
    if m_dur:
        total_sec = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
        info["duration_sec"] = max(1, int(round(total_sec)))

    m_res = re.search(r"Video:.*?(\d{3,4})x(\d{3,4})", stderr_txt)
    if m_res:
        info["width"] = int(m_res.group(1))
        info["height"] = int(m_res.group(2))

    return info


def extract_video_thumbnail(video_path: Union[str, Path], out_thumb_path: Path) -> Optional[Path]:
    """Mengekstrak 1 bingkai pratonton JPEG daripada video untuk paparan Telegram."""
    ff_bin = find_ffmpeg_binary()
    vid_p = Path(video_path)
    if not ff_bin or not vid_p.exists():
        return None

    cmd = [
        ff_bin,
        "-y",
        "-ss",
        "00:00:00.800",
        "-i",
        str(vid_p),
        "-vframes",
        "1",
        "-q:v",
        "3",
        str(out_thumb_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode == 0 and out_thumb_path.exists() and out_thumb_path.stat().st_size > 1024:
        return out_thumb_path
    return None


def _resolve_peer_id(raw_target: str) -> Union[int, str]:
    """Menukar ID chat/channel berbentuk rentetan (-100...) kepada integer untuk Telethon."""
    val = (raw_target or "").strip()
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


# [PENANDA FUNGSI: Z10_03_PENGHANTAR_MTPROTO_TELETHON_ASYNC]
async def _send_media_mtproto_async(
    *,
    media_path: Path,
    caption: str,
    target_chat_id: str,
    also_dm_admin: bool = False,
    parse_mode: str = "html",
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> Dict[str, Any]:
    tg_config.reload()
    is_valid, errs = tg_config.validate()
    if not is_valid:
        return {"ok": False, "error": f"Konfigurasi Telegram X10 tidak lengkap: {errs}"}

    peer = _resolve_peer_id(target_chat_id)
    v_info = probe_video_stream_info(media_path)
    is_video = media_path.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")

    tmp_dir = Path(tempfile.mkdtemp(prefix="z10_tg_"))
    thumb_file: Optional[Path] = None
    if is_video:
        thumb_file = extract_video_thumbnail(media_path, tmp_dir / "thumb.jpg")

    attributes = []
    if is_video:
        attributes.append(
            DocumentAttributeVideo(
                duration=int(v_info.get("duration_sec", 0)),
                w=int(v_info.get("width", Z10_DEFAULT_WIDTH)),
                h=int(v_info.get("height", Z10_DEFAULT_HEIGHT)),
                supports_streaming=True,
            )
        )

    client = TelegramClient(
        MemorySession(),
        int(tg_config.api_id),
        str(tg_config.api_hash),
    )

    t0 = time.perf_counter()
    try:
        await client.start(bot_token=str(tg_config.bot_token))
        sent_msg = await client.send_file(
            entity=peer,
            file=str(media_path),
            caption=(caption or "")[:1024],
            parse_mode=parse_mode,
            thumb=str(thumb_file) if thumb_file else None,
            attributes=attributes if attributes else None,
            supports_streaming=is_video,
            progress_callback=progress_callback,
        )

        dm_msg_id: Optional[int] = None
        if also_dm_admin and tg_config.admin_chat_id:
            admin_peer = _resolve_peer_id(tg_config.admin_chat_id)
            if admin_peer != peer:
                dm_res = await client.send_message(
                    entity=admin_peer,
                    message=f"✅ <b>[Z10 Telethon] Media Berjaya Dihantar ke Channel</b>\n\n{caption[:900]}",
                    parse_mode=parse_mode,
                )
                dm_msg_id = getattr(dm_res, "id", None)

        return {
            "ok": True,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "channel_id": str(target_chat_id),
            "message_id": getattr(sent_msg, "id", None),
            "dm_message_id": dm_msg_id,
            "file_name": media_path.name,
            "file_mb": round(media_path.stat().st_size / (1024.0 * 1024.0), 2),
            "video_info": v_info if is_video else None,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
        }
    except Exception as exc:
        return {
            "ok": False,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "channel_id": str(target_chat_id),
            "error": str(exc),
            "error_type": type(exc).__name__,
            "traceback": traceback.format_exc(),
            "elapsed_sec": round(time.perf_counter() - t0, 2),
        }
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
        if thumb_file and thumb_file.exists():
            try:
                thumb_file.unlink()
            except Exception:
                pass
        try:
            tmp_dir.rmdir()
        except Exception:
            pass


# [PENANDA FUNGSI: Z10_04_KELAS_SINGLETON_DAN_ANTARAMUKA_SEGERAK]
class TelethonMediaSender:
    """Modul Z10 (Singleton) untuk penghantaran fail video & media melalui Telethon."""

    def get_settings_summary(self, channel_alias: str = Z10_DEFAULT_CHANNEL_ALIAS) -> Dict[str, Any]:
        tg_config.reload()
        is_valid, errs = tg_config.validate()
        target_cid = tg_config.get_channel_id(channel_alias, fallback_to_default=True)
        return {
            "module": "Z10_telethon_media_sender",
            "component": "Telethon MTProto Bot Media Uploader (Up to 2GB)",
            "config_source": tg_config.source_mode,
            "x10_credentials_valid": is_valid,
            "validation_errors": errs,
            "target_channel_alias": channel_alias,
            "target_channel_id": target_cid or "NOT_SET",
            "target_channel_url": tg_config.default_channel_url or "NOT_SET",
            "masked_x10_summary": tg_config.get_masked_summary(),
            "ffmpeg_binary": find_ffmpeg_binary() or "NOT_FOUND",
        }

    def send_media_file(
        self,
        *,
        media_path: Union[str, Path],
        caption: str = "",
        channel_alias: str = Z10_DEFAULT_CHANNEL_ALIAS,
        explicit_chat_id: Optional[str] = None,
        also_dm_admin: bool = False,
        parse_mode: str = "html",
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Menghantar fail media (MP4/PNG/ZIP) ke channel sasaran secara segerak."""
        file_p = Path(media_path)
        if not file_p.exists() or not file_p.is_file():
            return {"ok": False, "error": f"Fail media tidak ditemui: {file_p}"}

        tg_config.reload()
        target_cid = (explicit_chat_id or "").strip() or tg_config.get_channel_id(
            channel_alias, fallback_to_default=True
        )
        if not target_cid:
            return {"ok": False, "error": f"ID channel untuk alias '{channel_alias}' tidak ditemui."}

        return asyncio.run(
            _send_media_mtproto_async(
                media_path=file_p,
                caption=caption,
                target_chat_id=target_cid,
                also_dm_admin=also_dm_admin,
                parse_mode=parse_mode,
                progress_callback=progress_callback,
            )
        )


# [PENANDA FUNGSI: Z10_05_SINGLETON_DAN_CLI_RUNNER]
z10_telethon_sender = TelethonMediaSender()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Z10: Penghantar Video/Media Telegram via Telethon")
    parser.add_argument("--dry-run", action="store_true", help="Semak status konfigurasi X10 & Telethon tanpa menghantar.")
    parser.add_argument("--file", type=str, default="", help="Laluan fail video/imej untuk dihantar.")
    parser.add_argument("--caption", type=str, default="", help="Kapsyen mesej Telegram (HTML).")
    parser.add_argument("--channel", type=str, default="default", help="Alias channel (lalai: default) atau ID -100...")
    parser.add_argument("--also-dm", action="store_true", help="Hantar salinan pengesahan ke DM Admin.")
    args = parser.parse_args()

    if args.dry_run or not args.file:
        print(json.dumps(z10_telethon_sender.get_settings_summary(channel_alias=args.channel), indent=2, ensure_ascii=False))
        sys.exit(0)

    res = z10_telethon_sender.send_media_file(
        media_path=args.file,
        caption=args.caption,
        channel_alias=args.channel,
        also_dm_admin=bool(args.also_dm),
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    sys.exit(0 if res.get("ok") else 1)
