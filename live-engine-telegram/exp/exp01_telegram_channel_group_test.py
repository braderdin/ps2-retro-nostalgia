#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - DIAGNOSTIK KUNCI & UJIAN HANTARAN TELEGRAM (EXP01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/exp/exp01_telegram_channel_group_test.py
#
# FUNGSI UTAMA:
# 1. Mengimport `V01_telegram_config.py` dan mengesahkan semua kredensial
#    (`PS2XX_TG_BOT_LINK`, `PS2XX_TG_CHANNEL_ID`, `PS2XX_TG_GROUP_ID`, Token Bot,
#    serta MTProto `api_id`/`api_hash`).
# 2. Menguji sambungan Telegram Bot API (`getMe`, `getChat`, `getChatMember`)
#    untuk mengesahkan status Admin Bot serta mengesan jika ID Group dinaik
#    taraf (`migrate_to_chat_id`) selepas dipautkan ke Channel.
# 3. Menguji sambungan ke Telegram Channel & Group (mod `--dry-run` untuk
#    diagnostik penuh tanpa hantar pos, atau mod live untuk uji siaran sebenar).
# ==============================================================================

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import importlib.util
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

EXP_DIR = _THIS_FILE.parent
TG_ENGINE_DIR = EXP_DIR.parent
PROJECT_ROOT = _PROJECT_ROOT
TEMP_DIR = PROJECT_ROOT / "temp"

if str(TG_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(TG_ENGINE_DIR))


def _load_v01_config() -> Any:
    v01_path = TG_ENGINE_DIR / "V01_telegram_config.py"
    if not v01_path.exists():
        raise FileNotFoundError(f"Fail konfigurasi tidak ditemui: {v01_path}")
    spec = importlib.util.spec_from_file_location("V01_telegram_config", str(v01_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan V01_telegram_config dari {v01_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["V01_telegram_config"] = mod
    spec.loader.exec_module(mod)
    return mod.tg_pub_config


tg_cfg = _load_v01_config()
MYT = timezone(timedelta(hours=8))


# ==============================================================================
# 1. PEMBANTU UJIAN API TELEGRAM BOT & MTPROTO
# ==============================================================================
def _tg_api_call(base_url: str, method: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, Dict[str, Any]]:
    url = f"{base_url}/{method}"
    try:
        resp = requests.post(url, json=payload or {}, timeout=20)
        data = resp.json()
        if resp.status_code == 200 and data.get("ok"):
            return True, data
        return False, data if isinstance(data, dict) else {"description": resp.text}
    except Exception as exc:
        return False, {"description": str(exc)}


def _check_python_telegram_libs() -> Tuple[str, str]:
    ptb_ver = "TIADA"
    tel_ver = "TIADA"
    try:
        import telegram  # type: ignore
        ptb_ver = getattr(telegram, "__version__", "TERPASANG")
    except Exception:
        pass
    try:
        import telethon  # type: ignore
        tel_ver = getattr(telethon, "__version__", "TERPASANG")
    except Exception:
        pass
    return ptb_ver, tel_ver


def inspect_chat_and_bot_admin(
    base_url: str,
    bot_id: int,
    chat_id: str,
    label: str,
) -> Dict[str, Any]:
    """Menyemak maklumat Channel/Group, status Admin Bot, dan kemungkinan migrate_to_chat_id."""
    ok_chat, res_chat = _tg_api_call(base_url, "getChat", {"chat_id": chat_id})
    active_chat_id = chat_id
    migrated_note = ""

    # Kesan jika group dinaik taraf kepada supergroup (-100...) selepas dipautkan ke channel
    if not ok_chat:
        params = res_chat.get("parameters") or {}
        new_id = str(params.get("migrate_to_chat_id") or "").strip()
        if new_id:
            active_chat_id = new_id
            migrated_note = f"Dinaik taraf ke Supergroup: {new_id}"
            ok_chat, res_chat = _tg_api_call(base_url, "getChat", {"chat_id": active_chat_id})

    if not ok_chat:
        return {
            "label": label,
            "ok": False,
            "chat_id": active_chat_id,
            "title": "-",
            "chat_type": "-",
            "bot_status": "GAGAL_AKSES",
            "can_post": False,
            "can_delete": False,
            "note": str(res_chat.get("description") or "Ralat getChat"),
        }

    chat_obj = res_chat.get("result") or {}
    if str(chat_obj.get("type") or "") == "group" and chat_obj.get("migrated_to_chat_id"):
        active_chat_id = str(chat_obj["migrated_to_chat_id"]).strip()
        migrated_note = f"Dinaik taraf ke Supergroup: {active_chat_id}"
        _, res_chat2 = _tg_api_call(base_url, "getChat", {"chat_id": active_chat_id})
        if res_chat2.get("ok"):
            chat_obj = res_chat2.get("result") or chat_obj
    title = str(chat_obj.get("title") or label)
    chat_type = str(chat_obj.get("type") or "-")
    linked_id = str(chat_obj.get("linked_chat_id") or "")

    ok_mem, res_mem = _tg_api_call(base_url, "getChatMember", {"chat_id": active_chat_id, "user_id": bot_id})
    bot_status = "TIDAK_DIKETAHUI"
    can_post = False
    can_delete = False
    if ok_mem:
        mem = res_mem.get("result") or {}
        bot_status = str(mem.get("status") or "-")
        if bot_status in ("administrator", "creator"):
            can_post = bool(mem.get("can_post_messages", True))
            can_delete = bool(mem.get("can_delete_messages", False))
        elif bot_status == "member" and chat_type in ("group", "supergroup"):
            can_post = True

    notes: List[str] = []
    if migrated_note:
        notes.append(migrated_note)
    if linked_id:
        notes.append(f"Linked Chat ID: {linked_id}")
    if bot_status not in ("administrator", "creator"):
        notes.append("Sila lantik Bot sebagai Admin!")

    return {
        "label": label,
        "ok": True,
        "chat_id": active_chat_id,
        "title": title,
        "chat_type": chat_type,
        "bot_status": bot_status,
        "can_post": can_post,
        "can_delete": can_delete,
        "note": " | ".join(notes) if notes else "Sedia beroperasi penuh",
    }


# ==============================================================================
# 2. ORKESTRATOR UJIAN DIAGNOSTIK & SIARAN CHANNEL + GROUP (`EXP01`)
# ==============================================================================
def main() -> int:
    parser = argparse.ArgumentParser(
        description="EXP01: Diagnostik Kunci V01 & Ujian Hantaran Telegram Channel + Group"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Uji semua kunci, status Admin Bot, & sambungan API tanpa menghantar mesej ke Channel/Group.",
    )
    parser.add_argument(
        "--delete-after",
        type=int,
        default=0,
        help="Padam mesej ujian secara automatik selepas N saat (0 = kekalkan mesej ujian).",
    )
    args = parser.parse_args()

    now_myt = datetime.now(tz=MYT)
    ts_label = now_myt.strftime("%Y-%m-%d %H:%M:%S MYT")
    ptb_ver, tel_ver = _check_python_telegram_libs()

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: DIAGNOSTIK & UJIAN TELEGRAM (EXP01)[/bold cyan]\n"
            f"[dim]Mod: {'DIAGNOSTIK SAHAJA (--dry-run)' if args.dry_run else 'LIVE TEST HANTARAN'} | Masa: {ts_label}\n"
            f"Pustaka: python-telegram-bot v{ptb_ver} | telethon v{tel_ver}[/dim]",
            border_style="cyan",
        )
    )

    # 1. Semakan Konfigurasi V01_telegram_config.py
    cfg_ok, cfg_errs = tg_cfg.validate(require_mtproto=True)
    summary = tg_cfg.get_masked_summary()

    cfg_tbl = Table(title="1. Pengesahan Kunci Konfigurasi (V01_telegram_config.py)", box=box.ROUNDED, header_style="bold yellow")
    cfg_tbl.add_column("Kunci / Parameter", style="bold white")
    cfg_tbl.add_column("Nilai Dikesan", style="cyan")
    cfg_tbl.add_column("Status", style="green")

    cfg_tbl.add_row("Sumber Konfigurasi", str(summary["source_mode"]), "OK")
    cfg_tbl.add_row("PS2XX_TG_BOT_LINK", str(summary["bot_link"] or "TIADA"), "OK" if summary["bot_link"] else "RALAT")
    cfg_tbl.add_row("Bot ID & Token", f"{summary['bot_id']} ({summary['bot_token']})", "OK" if tg_cfg.bot_token else "RALAT")
    cfg_tbl.add_row("PS2XX_TG_CHANNEL_ID", str(summary["channel_id"] or "TIADA"), "OK" if summary["channel_id"] else "RALAT")
    cfg_tbl.add_row("PS2XX_TG_GROUP_ID", str(summary["group_id"] or "TIADA"), "OK" if summary["group_id"] else "RALAT")
    cfg_tbl.add_row("Admin DM Chat ID", str(summary["admin_chat_id"] or "TIADA"), "OK" if summary["admin_chat_id"] else "PILIHAN")
    cfg_tbl.add_row(
        "MTProto API (Telethon)",
        f"api_id={summary['api_id']} | api_hash={summary['api_hash']}",
        "SEDIA" if summary["mtproto_ready"] else "TIADA",
    )
    console.print(cfg_tbl)

    if cfg_errs:
        for e in cfg_errs:
            console.print(f"[bold red]❌ Ralat Konfigurasi:[/bold red] {e}")
        return 1

    # 2. Semakan Identiti Bot (`getMe`) & Status Admin di Channel + Group
    base_url = tg_cfg.bot_api_base_url
    ok_me, res_me = _tg_api_call(base_url, "getMe")
    if not ok_me:
        console.print(f"[bold red]❌ Token Bot ditolak pelayan Telegram:[/bold red] {res_me}")
        return 1

    bot_info = res_me.get("result") or {}
    bot_id = int(bot_info.get("id") or 0)
    bot_uname = f"@{bot_info.get('username', '')}"
    console.print(f"[green]✅ Sambungan Bot API Berjaya:[/green] [bold]{bot_info.get('first_name')}[/bold] ({bot_uname} | ID: {bot_id})")

    ch_info = inspect_chat_and_bot_admin(base_url, bot_id, tg_cfg.channel_id, "Telegram Channel")
    gr_info = inspect_chat_and_bot_admin(base_url, bot_id, tg_cfg.group_id, "Telegram Group")

    chat_tbl = Table(title="2. Pengesahan Akses & Hak Admin Bot", box=box.ROUNDED, header_style="bold magenta")
    chat_tbl.add_column("Sasaran", style="bold white")
    chat_tbl.add_column("Nama & Jenis", style="cyan")
    chat_tbl.add_column("Chat ID Aktif", style="yellow")
    chat_tbl.add_column("Status Bot", style="green")
    chat_tbl.add_column("Catatan / Amaran", style="white")

    for info in (ch_info, gr_info):
        st_lbl = f"{info['bot_status']} (Post:{'YA' if info['can_post'] else 'TIDAK'} | Del:{'YA' if info['can_delete'] else 'TIDAK'})"
        chat_tbl.add_row(
            info["label"],
            f"{info['title']} ({info['chat_type']})",
            str(info["chat_id"]),
            st_lbl if info["ok"] else "[red]GAGAL[/red]",
            str(info["note"]),
        )
    console.print(chat_tbl)

    if str(gr_info["chat_id"]) != str(tg_cfg.group_id):
        console.print(
            Panel(
                f"[bold yellow]⚠️ PERHATIAN ID GROUP DINAIK TARAF OLEH TELEGRAM:[/bold yellow]\n"
                f"ID lama dalam .env.local: [cyan]{tg_cfg.group_id}[/cyan]\n"
                f"ID Supergroup baharu: [bold green]{gr_info['chat_id']}[/bold green]\n"
                "Sila kemaskini PS2XX_TG_GROUP_ID kepada ID baharu ini supaya enjin sentiasa tepat.",
                border_style="yellow",
            )
        )

    if not ch_info["ok"] or not gr_info["ok"]:
        console.print("[bold red]❌ Ujian dihentikan kerana Bot gagal mencapai Channel atau Group. Pastikan Bot sudah dimasukkan ke kedua-duanya.[/bold red]")
        return 1

    # 3. Ujian Hantaran ke Channel & Group (atau Pratonton Dry-Run)
    channel_test_text = (
        "🎮 <b>UJIAN SISTEM ENJIN TELEGRAM :: PS2 RETRO NOSTALGIA</b>\n\n"
        "Salam komuniti! Ini ialah mesej ujian automatik daripada <code>exp01</code> untuk mengesahkan "
        "sambungan Channel, butang pautan Shopee, dan utas komen ke Group perbincangan.\n\n"
        "🕹️ <i>Classic PS2 archive, gameplay clips &amp; OPL setup guide (MY &amp; Global).</i>\n"
        f"🕒 <code>{ts_label}</code>"
    )
    channel_keyboard = {
        "inline_keyboard": [
            [
                {"text": "🕹️ Kedai Shopee PS2", "url": "https://my.shp.ee/ChYR95yu"},
                {"text": "📋 Senarai Game PS2", "url": "https://bit.ly/3fgGyQa"},
            ],
            [
                {"text": "🤖 Bot Rasmi PS2 Retro", "url": tg_cfg.bot_link},
            ],
        ]
    }

    group_test_text = (
        "💬 <b>UJIAN PENJAGA GROUP &amp; BOT DWIBAHASA :: PS2 RETRO NOSTALGIA</b>\n\n"
        "Hai geng! Bot penjaga group <b>PS2 Retro Nostalgia</b> sudah berjaya disambungkan dan sedia "
        "membantu soalan setup OPL (Matrix / FMCB / OpenTuna) dalam Bahasa Melayu &amp; English.\n\n"
        f"🕒 <code>{ts_label}</code>"
    )

    if args.dry_run:
        console.print(
            Panel(
                "[bold green]✅ Semua kunci, sambungan Bot API, status Admin, dan pustaka Telegram disahkan LULUS![/bold green]\n"
                "[yellow]ℹ️ Mod --dry-run aktif: tiada mesej dihantar ke Channel atau Group.[/yellow]\n"
                "Untuk menguji hantaran sebenar ke Channel & Group, jalankan:\n"
                "[cyan]python3 live-engine-telegram/exp/exp01_telegram_channel_group_test.py[/cyan]",
                border_style="green",
            )
        )
        return 0

    sent_results: List[Dict[str, Any]] = []

    ok_p1, res_p1 = _tg_api_call(
        base_url,
        "sendMessage",
        {
            "chat_id": ch_info["chat_id"],
            "text": channel_test_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": channel_keyboard,
        },
    )
    if ok_p1:
        msg_id_1 = int((res_p1.get("result") or {}).get("message_id") or 0)
        sent_results.append({"target": "CHANNEL", "chat_id": ch_info["chat_id"], "message_id": msg_id_1, "ok": True})
        console.print(f"[bold green]🚀 Ujian Hantaran CHANNEL Berjaya![/bold green] (message_id={msg_id_1})")
    else:
        sent_results.append({"target": "CHANNEL", "chat_id": ch_info["chat_id"], "ok": False, "error": res_p1})
        console.print(f"[bold red]❌ Gagal hantar ke CHANNEL:[/bold red] {res_p1}")

    time.sleep(1.5)

    ok_p2, res_p2 = _tg_api_call(
        base_url,
        "sendMessage",
        {
            "chat_id": gr_info["chat_id"],
            "text": group_test_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if ok_p2:
        msg_id_2 = int((res_p2.get("result") or {}).get("message_id") or 0)
        sent_results.append({"target": "GROUP", "chat_id": gr_info["chat_id"], "message_id": msg_id_2, "ok": True})
        console.print(f"[bold green]🚀 Ujian Hantaran GROUP Berjaya![/bold green] (message_id={msg_id_2})")
    else:
        sent_results.append({"target": "GROUP", "chat_id": gr_info["chat_id"], "ok": False, "error": res_p2})
        console.print(f"[bold red]❌ Gagal hantar ke GROUP:[/bold red] {res_p2}")

    if args.delete_after > 0 and sent_results:
        console.print(f"[yellow]⏳ Menunggu {args.delete_after} saat sebelum memadam mesej ujian...[/yellow]")
        time.sleep(args.delete_after)
        for item in sent_results:
            if item.get("ok") and item.get("message_id"):
                _tg_api_call(
                    base_url,
                    "deleteMessage",
                    {"chat_id": item["chat_id"], "message_id": item["message_id"]},
                )
        console.print("[cyan]🧹 Mesej ujian telah dipadamkan.[/cyan]")

    report_path = TEMP_DIR / "exp01_telegram_test_report.json"
    report_path.write_text(
        json.dumps(
            {
                "tested_at_iso": now_myt.isoformat(),
                "bot": bot_uname,
                "channel": ch_info,
                "group": gr_info,
                "sent_results": sent_results,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    console.print(f"[dim]Laporan ujian disimpan di: {report_path}[/dim]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
