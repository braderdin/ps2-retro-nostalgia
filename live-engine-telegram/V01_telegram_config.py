#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PUSAT KONFIGURASI KUNCI TELEGRAM AWAM (V01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/V01_telegram_config.py
#
# FUNGSI UTAMA:
# 1. Modul berpusat khusus untuk enjin penerbitan Channel & moderasi Group
#    Telegram (`live-engine-telegram/`) yang membaca kredensial daripada:
#    - GitHub Actions Secrets (`PS2XX_TG_*` / `TELEGRAM_ALL_KEY_JSON`)
#    - Persekitaran Tempatan WSL (`/home/braderdin/ps2-retro-nostalgia/.env.local`)
# 2. Mengabaikan sepenuhnya kunci channel laporan lama (`PS2N_TG_CHANNEL_URL` dan
#    `PS2N_TG_CHANNEL_ID`) dan menggunakan kunci sasaran awam baharu:
#    - `PS2XX_TG_BOT_LINK`
#    - `PS2XX_TG_CHANNEL_ID` (termasuk pembersih automatik awalan `Id:`)
#    - `PS2XX_TG_GROUP_ID`
# 3. Menyediakan konfigurasi serasi untuk kedua-dua Telegram Bot HTTP API
#    (`python-telegram-bot` / `requests`) dan klien MTProto (`telethon`).
# ==============================================================================

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import json
import re
from typing import Any, Dict, List, Tuple

try:
    from dotenv import dotenv_values, load_dotenv
except ImportError:
    dotenv_values = None  # type: ignore[assignment]
    load_dotenv = None  # type: ignore[assignment]

CURRENT_DIR = _THIS_FILE.parent
PROJECT_ROOT = _PROJECT_ROOT
DEFAULT_ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"


def _sanitize_telegram_chat_id(raw_val: str) -> str:
    """Membersihkan format ID chat/channel/group (contoh: membuang awalan 'Id:' jika ada)."""
    s = (raw_val or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = re.sub(r"^id\s*:\s*", "", s, flags=re.IGNORECASE).strip()
    return s


def _read_env_file_fallback(env_path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not env_path.exists():
        return out
    if dotenv_values is not None:
        raw = dotenv_values(env_path)
        for k, v in raw.items():
            if k and v is not None:
                out[str(k).strip()] = str(v).strip()
        return out

    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


class TelegramPublicConfigManager:
    """
    Pengurus konfigurasi Telegram (Singleton) khusus untuk ekosistem penerbitan
    Channel & Group awam (`live-engine-telegram/`).
    """

    def __init__(self, env_path: Path = DEFAULT_ENV_LOCAL_PATH) -> None:
        self.env_path = env_path
        self.source_mode: str = "UNINITIALIZED"

        # 1. Kredensial Bot Telegram
        self.bot_id: str = ""
        self.bot_token: str = ""
        self.bot_link: str = ""

        # 2. Sasaran Channel & Group Awam Baharu (PS2XX_TG_*)
        self.channel_id: str = ""
        self.channel_url: str = ""
        self.group_id: str = ""
        self.group_url: str = ""
        self.admin_chat_id: str = ""

        # 3. Kredensial MTProto API (Telethon)
        self.api_id: int = 0
        self.api_hash: str = ""
        self.app_title: str = ""
        self.short_name: str = ""
        self.session_dir: Path = PROJECT_ROOT / "data" / "tg_sessions"

        self.reload()

    def reload(self) -> None:
        merged_env: Dict[str, str] = {}

        if self.env_path.exists():
            if load_dotenv is not None:
                load_dotenv(dotenv_path=self.env_path, override=False)
            merged_env.update(_read_env_file_fallback(self.env_path))

        for k, v in os.environ.items():
            if k.startswith(("PS2XX_TG_", "PS2N_TG_")) or k == "TELEGRAM_ALL_KEY_JSON":
                merged_env[k] = v.strip()

        # Baca TELEGRAM_ALL_KEY_JSON hanya untuk token bot, admin_dm & api_app (abaikan channel lama)
        gh_json_raw = merged_env.get("TELEGRAM_ALL_KEY_JSON", "").strip()
        loaded_json = False
        if gh_json_raw:
            try:
                bundle = json.loads(gh_json_raw)
                if isinstance(bundle, dict):
                    self._apply_shared_json_credentials(bundle)
                    loaded_json = True
            except Exception as exc:
                raise RuntimeError(f"Format JSON dalam TELEGRAM_ALL_KEY_JSON tidak sah: {exc}") from exc

        if loaded_json:
            self.source_mode = "GITHUB_SECRET_AND_PS2XX"
        elif self.env_path.exists():
            self.source_mode = "LOCAL_ENV_FILE"
        else:
            self.source_mode = "OS_ENV_VARS"

        self._apply_ps2xx_and_shared_env(merged_env)

    def _apply_shared_json_credentials(self, bundle: Dict[str, Any]) -> None:
        bot_sec = bundle.get("bot")
        if isinstance(bot_sec, dict):
            self.bot_id = str(bot_sec.get("bot_id", "")).strip()
            self.bot_token = str(bot_sec.get("bot_token", "")).strip()
            if not self.bot_link:
                self.bot_link = str(bot_sec.get("bot_link", "")).strip()

        dm_sec = bundle.get("admin_dm")
        if isinstance(dm_sec, dict):
            self.admin_chat_id = _sanitize_telegram_chat_id(str(dm_sec.get("chat_id", "")))

        app_sec = bundle.get("api_app")
        if isinstance(app_sec, dict):
            raw_id = str(app_sec.get("api_id", "")).strip()
            if raw_id.isdigit():
                self.api_id = int(raw_id)
            self.api_hash = str(app_sec.get("api_hash", "")).strip()
            self.app_title = str(app_sec.get("app_title", "")).strip()
            self.short_name = str(app_sec.get("short_name", "")).strip()

    def _apply_ps2xx_and_shared_env(self, env_map: Dict[str, str]) -> None:
        # Token Bot (utamakan PS2XX_TG_BOT_TOKEN jika berbeza, jika tidak guna PS2N_TG_BOT_TOKEN)
        tok = env_map.get("PS2XX_TG_BOT_TOKEN") or env_map.get("PS2N_TG_BOT_TOKEN") or ""
        if tok:
            self.bot_token = tok.strip()

        bid = env_map.get("PS2XX_TG_BOT_ID") or env_map.get("PS2N_TG_BOT_ID") or ""
        if bid:
            self.bot_id = bid.strip()
        elif not self.bot_id and ":" in self.bot_token:
            self.bot_id = self.bot_token.split(":", 1)[0]

        # Pautan Bot Rasmi Baharu (PS2XX_TG_BOT_LINK)
        if env_map.get("PS2XX_TG_BOT_LINK"):
            self.bot_link = env_map["PS2XX_TG_BOT_LINK"].strip()
        elif not self.bot_link and env_map.get("PS2N_TG_BOT_LINK"):
            self.bot_link = env_map["PS2N_TG_BOT_LINK"].strip()

        # Kunci Channel & Group Baharu (PS2N_TG_CHANNEL_ID & PS2N_TG_CHANNEL_URL diabaikan sepenuhnya)
        if env_map.get("PS2XX_TG_CHANNEL_ID"):
            self.channel_id = _sanitize_telegram_chat_id(env_map["PS2XX_TG_CHANNEL_ID"])
        if env_map.get("PS2XX_TG_CHANNEL_URL"):
            self.channel_url = env_map["PS2XX_TG_CHANNEL_URL"].strip()

        if env_map.get("PS2XX_TG_GROUP_ID"):
            self.group_id = _sanitize_telegram_chat_id(env_map["PS2XX_TG_GROUP_ID"])
        if env_map.get("PS2XX_TG_GROUP_URL"):
            self.group_url = env_map["PS2XX_TG_GROUP_URL"].strip()

        admin_id = env_map.get("PS2XX_TG_CHAT_ID") or env_map.get("PS2N_TG_CHAT_ID") or ""
        if admin_id:
            self.admin_chat_id = _sanitize_telegram_chat_id(admin_id)

        # MTProto API (Telethon)
        raw_api_id = (env_map.get("PS2XX_TG_APP_API_ID") or env_map.get("PS2N_TG_APP_API_ID") or "").strip()
        if raw_api_id.isdigit():
            self.api_id = int(raw_api_id)

        api_hash = env_map.get("PS2XX_TG_APP_API_HASH") or env_map.get("PS2N_TG_APP_API_HASH") or ""
        if api_hash:
            self.api_hash = api_hash.strip()

        app_title = env_map.get("PS2XX_TG_APP_TITLE") or env_map.get("PS2N_TG_APP_TITLE") or ""
        if app_title:
            self.app_title = app_title.strip()

        short_name = env_map.get("PS2XX_TG_SHORT_NAME") or env_map.get("PS2N_TG_SHORT_NAME") or ""
        if short_name:
            self.short_name = short_name.strip()

    @property
    def bot_api_base_url(self) -> str:
        if not self.bot_token:
            return ""
        return f"https://api.telegram.org/bot{self.bot_token}"

    def validate(self, require_mtproto: bool = False) -> Tuple[bool, List[str]]:
        errors: List[str] = []
        if not self.bot_token or ":" not in self.bot_token:
            errors.append("Token Bot Telegram (PS2XX_TG_BOT_TOKEN / PS2N_TG_BOT_TOKEN) tiada atau tidak sah.")
        if not self.bot_link:
            errors.append("PS2XX_TG_BOT_LINK tiada.")
        if not self.channel_id or not self.channel_id.startswith("-100"):
            errors.append("PS2XX_TG_CHANNEL_ID tiada atau mesti bermula dengan -100.")
        if not self.group_id or not self.group_id.startswith("-"):
            errors.append("PS2XX_TG_GROUP_ID tiada atau tidak sah (mesti negatif seperti -5506... atau -100...).")
        if require_mtproto:
            if self.api_id <= 0:
                errors.append("PS2N_TG_APP_API_ID tiada untuk sambungan Telethon MTProto.")
            if not self.api_hash or len(self.api_hash) != 32:
                errors.append("PS2N_TG_APP_API_HASH tiada atau panjang bukan 32 aksara.")
        return len(errors) == 0, errors

    def get_masked_summary(self) -> Dict[str, Any]:
        tok_masked = (
            f"{self.bot_token[:6]}...{self.bot_token[-6:]}"
            if len(self.bot_token) > 14
            else ("ADA" if self.bot_token else "TIADA")
        )
        hash_masked = (
            f"{self.api_hash[:6]}...{self.api_hash[-6:]}"
            if len(self.api_hash) > 14
            else ("ADA" if self.api_hash else "TIADA")
        )
        return {
            "source_mode": self.source_mode,
            "bot_id": self.bot_id,
            "bot_link": self.bot_link,
            "bot_token": tok_masked,
            "channel_id": self.channel_id,
            "channel_url": self.channel_url,
            "group_id": self.group_id,
            "group_url": self.group_url,
            "admin_chat_id": self.admin_chat_id,
            "api_id": self.api_id,
            "api_hash": hash_masked,
            "mtproto_ready": self.api_id > 0 and len(self.api_hash) == 32,
        }


# Instans Singleton utama untuk diimport oleh semua enjin TG01..TG04
tg_pub_config = TelegramPublicConfigManager()
tg_config = tg_pub_config


if __name__ == "__main__":
    is_ok, errs = tg_pub_config.validate(require_mtproto=False)
    print("Status Pengesahan V01_telegram_config:", is_ok)
    if errs:
        print("Ralat / Amaran:", errs)
    print(json.dumps(tg_pub_config.get_masked_summary(), indent=2, ensure_ascii=False))
