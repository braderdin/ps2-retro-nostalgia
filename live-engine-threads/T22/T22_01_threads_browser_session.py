#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL KHUSUS PELAYAR & SESI THREADS (T22_01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T22/T22_01_threads_browser_session.py
#
# FUNGSI UTAMA:
# 1. Mengurus pelayar Camoufox/Camoucat Stealth dengan cap jari Windows tulen
#    (`os="windows"`, `geoip=True`, `locale="en-US"`, `humanize=True`, `block_webrtc=True`).
# 2. Menyimpan & memulihkan data pelayar lengkap secara kekal ke Upstash Redis (`F03`):
#    - `cookies` + `localStorage` + `IndexedDB` (`storage_state(indexed_db=True)`)
#    - `sessionStorage` penuh mengikut origin (disuntik semula melalui `add_init_script`)
#    - Profil perkakasan & pelayar (`user_agent`, `platform`, `languages`, `timezone`,
#      `webgl_vendor`, `webgl_renderer`, `hardware_concurrency`, `device_memory`, `viewport`)
# 3. Menyediakan pengesanan log masuk ketat (`--capture-session`), semakan sesi
#    (`--verify-session`), ritme manusiawi, penyelesaian Turnstile, dan tindakan DOM.
# ==============================================================================

from __future__ import annotations

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika skrip dijalankan terus menggunakan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parents[2]
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
import base64
import hashlib
import importlib
import importlib.util
import json
import random
import re
import time
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import quote

from rich.console import Console

console = Console()
MYT = timezone(timedelta(hours=8))

# [PENANDA FUNGSI: T22_01_KONFIGURASI_LALUAN_DAN_REDIS]
PROJECT_ROOT: Path = _PROJECT_ROOT
T22_DIR: Path = _THIS_FILE.parent
ENGINE_F_DIR: Path = PROJECT_ROOT / "live-engine-02-F"
TEMP_T22_DIR: Path = PROJECT_ROOT / "temp" / "t22_threads"

LOCAL_STATE_PATH: Path = TEMP_T22_DIR / "t22_threads_session_state.json"
REDIS_SESSION_KV_KEY: str = "t22:threads:session_state"
THREADS_BASE_URL: str = os.getenv("PS2N_THREADS_BASE_URL", "https://www.threads.com").rstrip("/")
FORCED_BROWSER_LOCALE: str = "en-US"


def _load_env_fallback() -> None:
    env_file = PROJECT_ROOT / ".env.local"
    if not env_file.exists():
        return
    try:
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and not os.getenv(k):
                os.environ[k] = v
    except Exception:
        pass


_load_env_fallback()


def _load_f03_redis() -> Any:
    mod_name = "F03_scraper_redis_sharded"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    file_path = ENGINE_F_DIR / "F03_scraper_redis_sharded.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_f03_mod = _load_f03_redis()
ps2art_redis: Any = getattr(_f03_mod, "ps2art_redis")


def _ts_myt() -> str:
    return datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def _fmt_elapsed(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.2f}s"
    mins = int(sec // 60)
    rem = sec - (mins * 60)
    return f"{mins}m {rem:.1f}s"


def log_browser(msg: str, elapsed_sec: Optional[float] = None) -> None:
    dur_tag = f" [bold green](siap dalam {_fmt_elapsed(elapsed_sec)})[/bold green]" if elapsed_sec is not None else ""
    console.print(f"[dim][{_ts_myt()}][/dim] [bold cyan]T22-BROWSER[/bold cyan] {msg}{dur_tag}")


# [PENANDA FUNGSI: T22_02_PELANCAR_CAMOUFOX_STEALTH_DAN_RITME_MANUSIA]
def get_camoufox_cls() -> Any:
    for mod_name, attr_name in (("camoucat.sync_api", "Camoucat"), ("camoufox.sync_api", "Camoufox")):
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, attr_name, None)
            if cls is not None:
                return cls
        except Exception:
            continue
    raise RuntimeError("Pakej camoufox / camoucat tidak ditemui dalam venv.")


def launch_camoufox_stealth(*, headless: bool) -> Any:
    """Membuka pelayar Camoufox Stealth dengan cap jari Windows + bahasa tetap en-US."""
    CamoufoxCls = get_camoufox_cls()
    full_kw: Dict[str, Any] = {
        "headless": headless,
        "os": "windows",
        "geoip": True,
        "locale": FORCED_BROWSER_LOCALE,
        "humanize": True,
        "block_webrtc": True,
        "i_know_what_im_doing": True,
        "window": (1366, 768),
    }
    try:
        return CamoufoxCls(**full_kw)
    except TypeError:
        safe_kw = {
            k: v for k, v in full_kw.items()
            if k in ("headless", "os", "geoip", "locale", "humanize", "i_know_what_im_doing")
        }
        return CamoufoxCls(**safe_kw)


def human_delay(min_s: float = 1.5, max_s: float = 3.5) -> None:
    time.sleep(random.uniform(min_s, max_s))


def human_mouse_drift(page: Any, hops: int = 2) -> None:
    """Menggerakkan kursor secara melengkung berbilang titik seperti pengguna sebenar."""
    try:
        for _ in range(max(1, hops)):
            page.mouse.move(
                random.randint(210, 1080),
                random.randint(160, 620),
                steps=random.randint(8, 18),
            )
            human_delay(0.25, 0.75)
    except Exception:
        pass


def human_scroll_pattern(page: Any, down_steps: int = 3) -> None:
    """Menatal ke bawah secara berperingkat dengan selingan undur kecil ke atas."""
    try:
        for idx in range(max(1, down_steps)):
            page.mouse.wheel(0, random.randint(480, 920))
            human_delay(0.9, 2.0)
            if idx > 0 and random.random() < 0.45:
                human_mouse_drift(page, hops=1)
                page.mouse.wheel(0, -random.randint(140, 320))
                human_delay(0.7, 1.5)
    except Exception:
        pass


def resolve_cloudflare_turnstile(page: Any, max_retries: int = 8) -> None:
    """Pemeriksaan dan klik cabaran Cloudflare Turnstile jika muncul."""
    for _ in range(max_retries):
        try:
            for frame in page.frames:
                if "challenges.cloudflare.com" in frame.url or "turnstile" in frame.url:
                    chk = frame.query_selector("input[type=checkbox], .ctp-checkbox-label, #challenge-stage")
                    if chk:
                        log_browser("[yellow]🛡️ Mengklik cabaran Cloudflare Turnstile...[/yellow]")
                        chk.click()
                        page.wait_for_timeout(3000)
            content = page.content().lower()
            if (
                "just a moment" not in content
                and "attention required" not in content
                and "checking your browser" not in content
            ):
                break
        except Exception:
            pass
        page.wait_for_timeout(2000)


def solve_active_audio_captcha(page: Any) -> bool:
    """
    Penyelesai pintar audio reCAPTCHA:
    Apabila pengguna menekan ikon fon kepala / speaker (atau cabaran audio terbuka),
    enjin mengesan #audio-response, memuat turun MP3, menukar ke WAV, mengecam suara
    kepada teks (SpeechRecognition), menaip jawapan & menekan Verify secara automatik.
    """
    import tempfile
    import urllib.request

    try:
        bframe = None
        for frame in page.frames:
            f_url = (frame.url or "").lower()
            if "recaptcha" in f_url and "bframe" in f_url:
                bframe = frame
                break
        if bframe is None:
            return False

        # Jika Google mengehadkan cubaan audio ('automated queries'), muat semula cabaran
        dos_err = bframe.locator(".rc-doscaptcha-header, .rc-audiochallenge-error-message").first
        try:
            if dos_err.is_visible(timeout=600):
                log_browser("[yellow]⚠️ Audio reCAPTCHA dihadkan sementara; memuat semula cabaran...[/yellow]")
                reload_btn = bframe.locator("#recaptcha-reload-button").first
                if reload_btn.is_visible(timeout=1500):
                    reload_btn.click(force=True)
                    human_delay(1.5, 2.5)
                return False
        except Exception:
            pass

        # Hanya bertindak apabila mod audio aktif (#audio-response kelihatan)
        resp_input = bframe.locator("#audio-response").first
        try:
            if not resp_input.is_visible(timeout=600):
                return False
        except Exception:
            return False

        # Jangan proses semula jika medan jawapan sudah diisi
        try:
            if (resp_input.input_value() or "").strip():
                return False
        except Exception:
            pass

        audio_url: Optional[str] = None
        audio_el = bframe.locator(".rc-audiochallenge-tdownload-link, a[href*='payload/audio.mp3'], a[href*='audio']").first
        try:
            if audio_el.is_visible(timeout=2000):
                audio_url = audio_el.get_attribute("href")
        except Exception:
            pass

        if not audio_url:
            audio_src = bframe.locator("audio#player, #audio-source").first
            try:
                if audio_src.count() > 0:
                    audio_url = audio_src.get_attribute("src")
            except Exception:
                pass

        if not audio_url:
            return False

        log_browser("[cyan]🎧 Cabaran audio reCAPTCHA dikesan! Memuat turun & mengecam suara...[/cyan]")
        tmp_dir = tempfile.gettempdir()
        uid = f"{int(time.time())}_{random.randint(1000, 9999)}"
        mp3_file = os.path.join(tmp_dir, f"t22_cap_{uid}.mp3")
        wav_file = os.path.join(tmp_dir, f"t22_cap_{uid}.wav")

        try:
            req = urllib.request.Request(
                audio_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp, open(mp3_file, "wb") as f_out:
                f_out.write(resp.read())

            pydub_mod = importlib.import_module("pydub")
            AudioSegment = getattr(pydub_mod, "AudioSegment")
            try:
                ff_mod = importlib.import_module("imageio_ffmpeg")
                ff_exe = getattr(ff_mod, "get_ffmpeg_exe")()
                if ff_exe:
                    AudioSegment.converter = ff_exe
            except Exception:
                pass

            sound = AudioSegment.from_mp3(mp3_file)
            sound.export(wav_file, format="wav")

            sr_mod = importlib.import_module("speech_recognition")
            recognizer = getattr(sr_mod, "Recognizer")()
            with getattr(sr_mod, "AudioFile")(wav_file) as src:
                audio_data = recognizer.record(src)
                transcribed = str(recognizer.recognize_google(audio_data) or "").strip()

            if not transcribed:
                return False

            log_browser(f"[bold green]✅ Teks audio dikesan: '{transcribed}' — mengisi & menekan Verify...[/bold green]")
            resp_input.click()
            human_delay(0.4, 0.9)
            resp_input.press_sequentially(transcribed, delay=random.randint(85, 165))
            human_delay(0.8, 1.6)

            verify_btn = bframe.locator("#recaptcha-verify-button").first
            if verify_btn.is_visible(timeout=2500):
                verify_btn.click(force=True)
                human_delay(2.0, 3.5)
            return True
        finally:
            for tmp_p in (mp3_file, wav_file):
                if os.path.exists(tmp_p):
                    try:
                        os.remove(tmp_p)
                    except Exception:
                        pass
    except Exception as exc:
        log_browser(f"[yellow]⚠️ Info audio reCAPTCHA: {exc}[/yellow]")
        return False


# [PENANDA FUNGSI: T22_03_EKSPORT_DAN_SUNTIKAN_DATA_PELAYAR_LENGKAP]
def export_complete_browser_state(context: Any, active_page: Any) -> Dict[str, Any]:
    """Mengeksport cookies + localStorage + IndexedDB + sessionStorage + profil perkakasan."""
    try:
        state_dict: Dict[str, Any] = context.storage_state(indexed_db=True)
    except TypeError:
        state_dict = context.storage_state()

    session_storage_dump: Dict[str, Dict[str, str]] = {}
    for p in list(context.pages):
        try:
            origin_and_ss = p.evaluate(
                """() => {
                    const out = {};
                    for (let i = 0; i < window.sessionStorage.length; i++) {
                        const k = window.sessionStorage.key(i);
                        if (k) out[k] = window.sessionStorage.getItem(k) || '';
                    }
                    return { origin: window.location.origin || '', items: out };
                }"""
            )
            if isinstance(origin_and_ss, dict):
                orig = str(origin_and_ss.get("origin") or "")
                items = origin_and_ss.get("items")
                if orig.startswith("http") and isinstance(items, dict) and items:
                    session_storage_dump[orig] = {str(k): str(v) for k, v in items.items()}
        except Exception:
            continue

    browser_profile: Dict[str, Any] = {
        "user_agent": "",
        "platform": "Win32",
        "language": FORCED_BROWSER_LOCALE,
        "languages": ["en-US", "en"],
        "timezone": "",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "webgl_vendor": "",
        "webgl_renderer": "",
        "viewport": {"width": 1366, "height": 768},
        "screen": {"width": 1366, "height": 768},
        "device_pixel_ratio": 1,
    }
    try:
        meta = active_page.evaluate(
            """() => {
                let glVendor = '';
                let glRenderer = '';
                try {
                    const c = document.createElement('canvas');
                    const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
                    if (gl) {
                        const dbg = gl.getExtension('WEBGL_debug_renderer_info');
                        if (dbg) {
                            glVendor = gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) || '';
                            glRenderer = gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '';
                        }
                    }
                } catch (e) {}
                return {
                    user_agent: navigator.userAgent || '',
                    platform: navigator.platform || 'Win32',
                    language: navigator.language || 'en-US',
                    languages: Array.from(navigator.languages || ['en-US', 'en']),
                    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || '',
                    hardware_concurrency: navigator.hardwareConcurrency || 8,
                    device_memory: navigator.deviceMemory || 8,
                    webgl_vendor: glVendor,
                    webgl_renderer: glRenderer,
                    viewport: { width: window.innerWidth || 1366, height: window.innerHeight || 768 },
                    screen: { width: screen.width || 1366, height: screen.height || 768 },
                    device_pixel_ratio: window.devicePixelRatio || 1
                };
            }"""
        )
        if isinstance(meta, dict):
            browser_profile.update(meta)
    except Exception:
        pass

    state_dict["captured_at_utc"] = datetime.now(timezone.utc).isoformat()
    state_dict["site"] = THREADS_BASE_URL
    state_dict["forced_locale"] = FORCED_BROWSER_LOCALE
    state_dict["user_agent"] = browser_profile["user_agent"]
    state_dict["browser_profile"] = browser_profile
    state_dict["session_storage"] = session_storage_dump
    return state_dict


def inject_saved_browser_state_scripts(context: Any, state_dict: Dict[str, Any]) -> None:
    """Memulihkan sessionStorage dan menyelaraskan navigator.languages/locale sebelum halaman dimuat."""
    ss_map = state_dict.get("session_storage") if isinstance(state_dict.get("session_storage"), dict) else {}
    serialized_ss = json.dumps(ss_map, ensure_ascii=False)
    try:
        context.add_init_script(
            f"""(() => {{
                try {{
                    const dump = {serialized_ss};
                    const items = dump[window.location.origin];
                    if (items && typeof items === 'object') {{
                        for (const [k, v] of Object.entries(items)) {{
                            window.sessionStorage.setItem(k, String(v));
                        }}
                    }}
                }} catch (e) {{}}
            }})();"""
        )
    except Exception:
        pass


def save_threads_session_to_redis(state_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Menyimpan keseluruhan data pelayar Threads secara kekal ke Upstash Redis (F03)."""
    TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_STATE_PATH.write_text(json.dumps(state_dict, indent=2, ensure_ascii=False), encoding="utf-8")

    try:
        raw_bytes = json.dumps(state_dict, separators=(",", ":")).encode("utf-8")
        encoded = base64.b64encode(zlib.compress(raw_bytes, level=9)).decode("ascii")
        origins = state_dict.get("origins") or []
        idb_count = sum(len(o.get("indexedDB") or []) for o in origins if isinstance(o, dict))
        ss_origins = len(state_dict.get("session_storage") or {})
        payload = {
            "compressed_b64": encoded,
            "captured_at_utc": state_dict.get("captured_at_utc", ""),
            "cookies_count": len(state_dict.get("cookies") or []),
            "origins_count": len(origins),
            "indexed_db_count": idb_count,
            "session_storage_origins": ss_origins,
            "forced_locale": FORCED_BROWSER_LOCALE,
            "browser_profile": state_dict.get("browser_profile") or {},
            "site": THREADS_BASE_URL,
        }
        ok = ps2art_redis.set_json(REDIS_SESSION_KV_KEY, payload, ttl_seconds=None)
        return {
            "ok": bool(ok),
            "redis_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}",
            "indexed_db_count": idb_count,
            "session_storage_origins": ss_origins,
        }
    except Exception as exc:
        return {"ok": False, "redis_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}", "error": str(exc)}


def load_threads_session_from_redis() -> Optional[Dict[str, Any]]:
    """Memuat turun storage_state lengkap Threads daripada Redis (atau fallback fail lokal)."""
    try:
        data = ps2art_redis.get_json(REDIS_SESSION_KV_KEY)
        if isinstance(data, dict) and data.get("compressed_b64"):
            raw_json = zlib.decompress(base64.b64decode(str(data["compressed_b64"]))).decode("utf-8")
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and parsed.get("cookies"):
                TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
                LOCAL_STATE_PATH.write_text(json.dumps(parsed, indent=2, ensure_ascii=False), encoding="utf-8")
                return parsed
    except Exception as exc:
        log_browser(f"[yellow]⚠️ Info baca sesi Redis Threads: {exc}[/yellow]")

    if LOCAL_STATE_PATH.exists():
        try:
            parsed_local = json.loads(LOCAL_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(parsed_local, dict) and parsed_local.get("cookies"):
                return parsed_local
        except Exception:
            pass
    return None


# [PENANDA FUNGSI: T22_04_PENGESANAN_LOG_MASUK_DAN_CAPTURE_SESSION]
def get_live_href(page: Any) -> str:
    try:
        href = page.evaluate("() => window.location.href")
        if href:
            return str(href)
    except Exception:
        pass
    return str(getattr(page, "url", "") or "")


def is_threads_logged_in(page: Any, context: Any) -> bool:
    """
    Mengesan log masuk sah merentasi threads.com / threads.net:
    Mewajibkan kuki sesi akaun sebenar (`sessionid` atau `ds_user_id`), berada pada domain
    Threads (bukan halaman `/login` atau `/challenge`), dan tiada dinding pelawat.
    """
    try:
        cur = get_live_href(page).lower()
        if any(x in cur for x in ("/login", "/accounts/login", "/challenge", "/two_factor", "/oauth/")):
            return False
        if "threads.com" not in cur and "threads.net" not in cur:
            return False
        if page.locator('input[type="password"], input[name="username"]').count() > 0:
            return False

        cookies = context.cookies()
        meta_cookies = [
            c for c in cookies
            if any(dom in str(c.get("domain") or "").lower() for dom in ("threads.com", "threads.net", "instagram.com"))
        ]
        cookie_names = {str(c.get("name") or "").lower() for c in meta_cookies}
        has_real_account_cookie = bool(cookie_names & {"sessionid", "ds_user_id"})

        ui_check = page.evaluate(
            """() => {
                const hasNavLinks = !!document.querySelector('a[href^="/@"], a[href*="/activity"], a[href*="/search"]');
                const hasCreateBtn = !!document.querySelector('svg[aria-label="Create"], [aria-label*="Create" i]');
                const txt = (document.body.innerText || '').toLowerCase();
                const isGuestWall = txt.includes('log in with instagram') || txt.includes('continue with instagram') || txt.includes('say more with threads');
                return { hasNavLinks, hasCreateBtn, isGuestWall };
            }"""
        )
        not_guest = not bool(ui_check.get("isGuestWall"))
        positive_ui = bool(ui_check.get("hasCreateBtn") or ui_check.get("hasNavLinks"))
        return bool(has_real_account_cookie and not_guest and positive_ui)
    except Exception:
        return False


def capture_threads_session_interactive(min_wait_sec: int = 35, max_wait_sec: int = 300) -> Dict[str, Any]:
    """
    Membuka Camoufox Stealth (Windows fingerprint, locale=en-US, humanize=True) untuk log masuk
    manual ke Threads, menunggu sekurang-kurangnya `min_wait_sec` saat supaya 2FA selesai,
    menjalankan warm-up sesi, dan menyimpan semua data pelayar ke Redis secara kekal.
    """
    t_start = time.perf_counter()
    log_browser(
        f"Membuka Camoufox Stealth (os=windows | locale={FORCED_BROWSER_LOCALE} | humanize=True | tunggu min {min_wait_sec}s)..."
    )

    with launch_camoufox_stealth(headless=False) as browser:
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale=FORCED_BROWSER_LOCALE,
        )
        page = context.new_page()
        try:
            page.goto(f"{THREADS_BASE_URL}/login", wait_until="domcontentloaded", timeout=45000)
            resolve_cloudflare_turnstile(page)
            human_mouse_drift(page, hops=2)
            log_browser(
                "[yellow]🔐 Sila log masuk ke akaun Threads anda di tetingkap pelayar (bahasa en-US). "
                "Selepas selesai log masuk & 2FA, biarkan halaman utama terbuka; skrip akan simpan automatik...[/yellow]"
            )

            ticks = max(1, max_wait_sec // 2)
            for tick in range(1, ticks + 1):
                time.sleep(2)
                elapsed_s = tick * 2
                for p_chk in list(context.pages):
                    solve_active_audio_captcha(p_chk)
                if elapsed_s < min_wait_sec:
                    if tick % 5 == 0:
                        log_browser(f"  [dim][Tunggu {elapsed_s}/{min_wait_sec}s] Sila selesaikan log masuk & 2FA...[/dim]")
                    continue

                active_page = None
                for p in list(context.pages):
                    if is_threads_logged_in(p, context):
                        active_page = p
                        break

                if active_page is not None:
                    log_browser("[bold green]✅ Log masuk Threads disahkan! Menjalankan warm-up & kumpul data pelayar lengkap...[/bold green]")
                    try:
                        active_page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=35000)
                        human_delay(2.5, 4.0)
                        human_scroll_pattern(active_page, down_steps=2)
                        prof_link = active_page.locator('a[href^="/@"]').first
                        if prof_link.count() > 0:
                            prof_link.click()
                            human_delay(2.5, 4.0)
                    except Exception:
                        pass

                    state_dict = export_complete_browser_state(context, active_page)
                    save_res = save_threads_session_to_redis(state_dict)
                    cookies_cnt = len(state_dict.get("cookies") or [])
                    origins_cnt = len(state_dict.get("origins") or [])
                    idb_cnt = int(save_res.get("indexed_db_count") or 0)
                    ss_cnt = int(save_res.get("session_storage_origins") or 0)
                    log_browser(
                        f"[bold green]💾 DATA PELAYAR LENGKAP DISIMPAN KEKAL:[/bold green] "
                        f"{cookies_cnt} kuki | {origins_cnt} origin | {idb_cnt} IndexedDB | "
                        f"{ss_cnt} sessionStorage | locale={FORCED_BROWSER_LOCALE}",
                        elapsed_sec=time.perf_counter() - t_start,
                    )
                    time.sleep(2)
                    return {
                        "ok": save_res["ok"],
                        "cookies_count": cookies_cnt,
                        "origins_count": origins_cnt,
                        "indexed_db_count": idb_cnt,
                        "session_storage_origins": ss_cnt,
                        "forced_locale": FORCED_BROWSER_LOCALE,
                        "browser_profile": state_dict.get("browser_profile", {}),
                        "redis_key": save_res["redis_key"],
                        "local_state_path": str(LOCAL_STATE_PATH),
                        "error": save_res.get("error"),
                    }

                if tick % 4 == 0:
                    cur_now = get_live_href(context.pages[-1]) if context.pages else get_live_href(page)
                    log_browser(f"  [dim][Pantau {elapsed_s}s] Menunggu log masuk selesai... URL: {cur_now[:75]}[/dim]")

            return {"ok": False, "error": f"Log masuk Threads tidak dikesan dalam {max_wait_sec}s."}
        finally:
            try:
                for p in list(context.pages):
                    p.close()
                context.close()
            except Exception:
                pass


# [PENANDA FUNGSI: T22_05_KELAS_SESI_PELAYAR_DAN_TINDAKAN_DOM]
def compute_post_sha256(username: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{username.lower()}:{norm}".encode("utf-8", errors="ignore")).hexdigest()


class ThreadsBrowserSession:
    """Pengurus sesi pelayar Camoufox Stealth untuk carian, Like dan Follow di Threads."""

    def __init__(
        self,
        state_dict: Dict[str, Any],
        headless: bool = True,
        action_delay: float = 4.5,
    ) -> None:
        self.state_dict = state_dict
        self.headless = headless
        self.action_delay = max(2.0, float(action_delay))
        self.browser: Any = None
        self.context: Any = None
        self.page: Any = None
        self.empty_pages_total: int = 0
        self.empty_pages_streak: int = 0
        self.stopped_early_by_block: bool = False

    def __enter__(self) -> "ThreadsBrowserSession":
        raw_prof = self.state_dict.get("browser_profile")
        saved_prof: Dict[str, Any] = cast(Dict[str, Any], raw_prof) if isinstance(raw_prof, dict) else {}
        raw_vp = saved_prof.get("viewport")
        vp: Any = cast(Dict[str, int], raw_vp) if isinstance(raw_vp, dict) else {"width": 1366, "height": 768}

        self.browser = launch_camoufox_stealth(headless=self.headless)
        self.browser.__enter__()
        self.context = self.browser.new_context(
            viewport=vp,
            locale=FORCED_BROWSER_LOCALE,
            storage_state=self.state_dict,
        )
        inject_saved_browser_state_scripts(self.context, self.state_dict)
        self.page = self.context.new_page()
        self.page.set_default_timeout(40000)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if self.page is not None:
                self.page.close()
            if self.context is not None:
                self.context.close()
        except Exception:
            pass
        if self.browser is not None:
            self.browser.__exit__(exc_type, exc_val, exc_tb)

    def save_diagnostic_snapshot(self, tag: str) -> None:
        if self.page is None:
            return
        try:
            TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(tz=MYT).strftime("%Y%m%d_%H%M%S")
            png_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.png"
            html_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.html"
            self.page.screenshot(path=str(png_p), full_page=False)
            html_p.write_text(self.page.content()[:250000], encoding="utf-8")
            log_browser(f"[yellow]📸 Snapshot diagnostik disimpan: {png_p.name} & {html_p.name}[/yellow]")
        except Exception as exc:
            log_browser(f"[dim]Gagal simpan snapshot diagnostik: {exc}[/dim]")

    def verify_active_session(self) -> bool:
        """Membuka halaman utama Threads dan mengesahkan sesi pelayar masih sah."""
        t0 = time.perf_counter()
        log_browser("Mengesahkan sesi aktif Threads dalam pelayar Stealth...")
        self.page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=45000)
        resolve_cloudflare_turnstile(self.page, max_retries=6)
        solve_active_audio_captcha(self.page)
        try:
            self.page.wait_for_selector(
                'a[href^="/@"], a[href*="/search"], a[href*="/post/"], input[type="password"]',
                timeout=12000,
            )
        except Exception:
            pass
        human_delay(2.2, 3.8)
        human_mouse_drift(self.page, hops=2)

        ok = is_threads_logged_in(self.page, self.context)
        if not ok:
            self.save_diagnostic_snapshot("session_expired")
            log_browser("[bold red]❌ Sesi Threads tidak aktif atau memerlukan log masuk semula.[/bold red]", elapsed_sec=time.perf_counter() - t0)
            return False

        log_browser("[bold green]✅ Sesi Threads aktif & disahkan![/bold green]", elapsed_sec=time.perf_counter() - t0)
        return True

    def search_posts_for_keyword(
        self,
        *,
        keyword: str,
        default_tier: str,
        tier_classifier: Callable[[str, str, str], Optional[str]],
        is_first_keyword: bool = False,
    ) -> List[Dict[str, Any]]:
        """Mencari dan mengekstrak hantaran Threads bagi satu kata kunci."""
        t0 = time.perf_counter()
        if not is_first_keyword:
            human_mouse_drift(self.page, hops=2)
            human_delay(3.0, 6.0)

        search_url = f"{THREADS_BASE_URL}/search?q={quote(keyword)}&serp_type=default"
        self.page.goto(search_url, wait_until="domcontentloaded", timeout=40000)
        resolve_cloudflare_turnstile(self.page, max_retries=4)
        solve_active_audio_captcha(self.page)
        human_delay(2.6, 4.4)
        human_scroll_pattern(self.page, down_steps=random.randint(2, 4))

        raw_cards: List[Dict[str, Any]] = self.page.evaluate(
            """() => {
                const out = [];
                const seenKeys = new Set();
                const postLinks = Array.from(document.querySelectorAll('a[href*="/post/"]'));
                for (const pLink of postLinks) {
                    const href = pLink.getAttribute('href') || '';
                    const m = href.match(/^\\/@([^/]+)\\/post\\/([^/?#]+)/);
                    if (!m) continue;
                    const username = m[1].toLowerCase();
                    const postCode = m[2];
                    const postKey = `${username}:${postCode}`;
                    if (seenKeys.has(postKey)) continue;

                    let card = pLink.closest('article') || pLink.parentElement;
                    for (let i = 0; i < 6 && card; i++) {
                        if ((card.innerText || '').length > 40 && card.querySelector('a[href^="/@"]')) {
                            break;
                        }
                        card = card.parentElement;
                    }
                    if (!card) continue;

                    const rawText = (card.innerText || '').trim();
                    const imgs = Array.from(card.querySelectorAll('img'))
                        .map(im => im.currentSrc || im.getAttribute('src') || '')
                        .filter(src => src.startsWith('http') && !src.includes('s150x150') && !src.includes('profile'));

                    seenKeys.add(postKey);
                    out.push({
                        post_key: postKey,
                        username: username,
                        post_code: postCode,
                        post_url: href.startsWith('http') ? href : `https://www.threads.com${href}`,
                        raw_text: rawText.slice(0, 700),
                        image_url: imgs.length > 0 ? imgs[0] : ''
                    });
                }
                return out;
            }"""
        )

        parsed: List[Dict[str, Any]] = []
        for item in raw_cards:
            uname = str(item.get("username") or "").strip().lower()
            raw_txt = re.sub(r"\s+", " ", str(item.get("raw_text") or "")).strip()
            if not uname or len(raw_txt) < 12:
                continue
            tier = tier_classifier(raw_txt, uname, default_tier)
            if tier is None:
                continue
            parsed.append(
                {
                    "post_key": str(item.get("post_key") or f"{uname}:unknown"),
                    "username": uname,
                    "profile_url": f"{THREADS_BASE_URL}/@{uname}",
                    "post_url": str(item.get("post_url") or ""),
                    "text": raw_txt,
                    "image_url": str(item.get("image_url") or ""),
                    "tier": tier,
                    "matched_keyword": keyword,
                    "sha256": compute_post_sha256(uname, raw_txt),
                }
            )

        if len(parsed) == 0:
            self.empty_pages_total += 1
            self.empty_pages_streak += 1
            if self.empty_pages_total == 1:
                self.save_diagnostic_snapshot("empty_search")
            if self.empty_pages_streak >= 3:
                self.stopped_early_by_block = True
        else:
            self.empty_pages_streak = 0

        log_browser(
            f"Carian '{keyword}' -> {len(parsed)} pos layak (kosong_berturut={self.empty_pages_streak}/3)",
            elapsed_sec=time.perf_counter() - t0,
        )
        return parsed

    def like_post(self, post_url: str) -> bool:
        """Membuka hantaran dan menekan butang Like mengikut ritme manusia."""
        if not post_url:
            return False
        try:
            self.page.goto(post_url, wait_until="domcontentloaded", timeout=35000)
            resolve_cloudflare_turnstile(self.page, max_retries=4)
            human_delay(1.8, 3.4)
            human_mouse_drift(self.page, hops=2)
            self.page.mouse.wheel(0, random.randint(120, 280))
            human_delay(0.6, 1.3)

            liked_clicked: bool = self.page.evaluate(
                """() => {
                    const unlikeBtn = document.querySelector('[aria-label="Unlike"], svg[aria-label="Unlike"]');
                    if (unlikeBtn) return false;
                    const likeSvg = document.querySelector('svg[aria-label="Like"], svg[aria-label="Suka"]');
                    if (likeSvg) {
                        const btn = likeSvg.closest('[role="button"], button') || likeSvg.parentElement;
                        if (btn) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            if liked_clicked:
                human_delay(1.2, 2.4)
            return bool(liked_clicked)
        except Exception:
            return False

    def follow_user(self, username: str) -> str:
        """Membuka profil @username dan menekan butang Follow jika belum diikuti."""
        uname = username.strip().lstrip("@").lower()
        if not uname:
            return "INVALID"
        try:
            self.page.goto(f"{THREADS_BASE_URL}/@{uname}", wait_until="domcontentloaded", timeout=35000)
            resolve_cloudflare_turnstile(self.page, max_retries=4)
            human_delay(2.0, 3.6)
            human_mouse_drift(self.page, hops=2)
            self.page.mouse.wheel(0, random.randint(180, 380))
            human_delay(0.8, 1.6)

            status: str = self.page.evaluate(
                """() => {
                    const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
                    for (const b of buttons) {
                        const txt = (b.innerText || '').trim().toLowerCase();
                        if (txt === 'following' || txt === 'requested' || txt === 'mengikuti' || txt === 'diminta') {
                            return 'ALREADY_FOLLOWING';
                        }
                    }
                    for (const b of buttons) {
                        const txt = (b.innerText || '').trim().toLowerCase();
                        if (txt === 'follow' || txt === 'follow back' || txt === 'ikuti') {
                            b.click();
                            return 'FOLLOWED';
                        }
                    }
                    return 'NOT_FOUND';
                }"""
            )
            if status == "FOLLOWED":
                human_delay(1.5, 2.8)
            return status
        except Exception:
            return "ERROR"

    def refresh_session_if_healthy(self, keywords_checked: int) -> bool:
        """Mengemas kini data pelayar lengkap ke Redis HANYA jika larian bebas sekatan."""
        if self.empty_pages_total == 0 and not self.stopped_early_by_block and keywords_checked > 0:
            refreshed = export_complete_browser_state(self.context, self.page)
            res = save_threads_session_to_redis(refreshed)
            log_browser("[dim]🔄 Data pelayar lengkap Threads dikemas kini ke Redis (sesi sihat).[/dim]")
            return bool(res.get("ok"))
        log_browser(
            f"[yellow]🛡️ Langkau kemas kini kuki Redis (kosong={self.empty_pages_total}) — kuki bersih lama dikekalkan.[/yellow]"
        )
        return False


# [PENANDA FUNGSI: T22_06_CLI_UJIAN_PELAYAR_DAN_SESI]
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="T22_01: Modul Khusus Pelayar Stealth & Sesi Threads")
    parser.add_argument("--dry-run", action="store_true", help="Semak status sesi Redis & fail lokal tanpa buka pelayar.")
    parser.add_argument("--capture-session", action="store_true", help="Buka Camoufox Stealth untuk log masuk manual & simpan data pelayar lengkap.")
    parser.add_argument("--verify-session", action="store_true", help="Buka pelayar dengan sesi tersimpan untuk sahkan log masuk aktif.")
    parser.add_argument("--wait-sec", type=int, default=35, help="Tempoh menunggu minimum (saat) semasa --capture-session.")
    parser.add_argument("--headful", action="store_true", help="Papar tetingkap pelayar semasa --verify-session.")
    args = parser.parse_args()

    if args.capture_session:
        out = capture_threads_session_interactive(min_wait_sec=max(10, args.wait_sec))
        print(json.dumps(out, indent=2, ensure_ascii=False))
    elif args.verify_session:
        st = load_threads_session_from_redis()
        if not st:
            print(json.dumps({"ok": False, "error": "Tiada sesi tersimpan di Redis."}, indent=2))
            sys.exit(1)
        with ThreadsBrowserSession(state_dict=st, headless=not args.headful) as sess:
            ok = sess.verify_active_session()
            print(json.dumps({"ok": ok, "url": get_live_href(sess.page)}, indent=2, ensure_ascii=False))
    else:
        st = load_threads_session_from_redis()
        summary = {
            "ok": True,
            "module": "T22_01_threads_browser_session",
            "mode": "DRY_RUN",
            "redis_session_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}",
            "session_loaded": bool(st),
            "cookies_count": len(st.get("cookies") or []) if isinstance(st, dict) else 0,
            "forced_locale": FORCED_BROWSER_LOCALE,
            "browser_profile": st.get("browser_profile", {}) if isinstance(st, dict) else {},
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
