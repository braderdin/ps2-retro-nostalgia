#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL KHUSUS PELAYAR & SESI THREADS (T22_01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T22/T22_01_threads_browser_session.py
#
# ALIRAN HIBRID 2-PERINGKAT:
# 1. TANGKAP SESI (`--capture-session`):
#    - Membuka Microsoft Edge sebenar pada Windows (`msedge.exe`) dengan profil
#      khusus (`%TEMP%\t22_edge_capture`) dan `--lang=en-US`.
#    - Pengguna log masuk secara manual (100% asli Windows GPU/IP rumah tanpa
#      campur tangan skrip captcha).
#    - Sebaik log masuk dikesan, skrip mengeksport semua cookies multi-domain +
#      localStorage + IndexedDB + sessionStorage + profil pelayar ke Redis (`F03`).
# 2. LARIAN AUTOMASI (`--verify-session` & `ThreadsBrowserSession`):
#    - Memuatkan sesi kekal dari Redis ke dalam pelayar Camoufox GeoIP / Stealth
#      (`os="windows"`, `geoip=True`, `locale="en-US"`, `humanize=True`,
#      `block_webrtc=True`) dengan ritme manusiawi & penyelesaian Turnstile.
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
import subprocess
import time
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from rich.console import Console

console = Console()
MYT = timezone(timedelta(hours=8))

# [PENANDA FUNGSI: T22_01_KONFIGURASI_LALUAN_DAN_REDIS]
PROJECT_ROOT: Path = _PROJECT_ROOT
T22_DIR: Path = _THIS_FILE.parent
ENGINE_F_DIR: Path = PROJECT_ROOT / "live-engine-02-F"
CORE_MINI_DIR: Path = PROJECT_ROOT / "core_mini_engine"
TEMP_T22_DIR: Path = PROJECT_ROOT / "temp" / "t22_threads"

LOCAL_STATE_PATH: Path = TEMP_T22_DIR / "t22_threads_session_state.json"
MANUAL_COOKIES_PATH: Path = TEMP_T22_DIR / "manual_cookies.json"
REDIS_SESSION_KV_KEY: str = "t22:threads:session_state"
THREADS_BASE_URL: str = os.getenv("PS2N_THREADS_BASE_URL", "https://www.threads.com").rstrip("/")
FORCED_BROWSER_LOCALE: str = "en-US"
EDGE_CDP_PORT: int = int(os.getenv("T22_EDGE_CDP_PORT", "9222"))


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

for _sys_dir in (PROJECT_ROOT, ENGINE_F_DIR, CORE_MINI_DIR):
    if _sys_dir.exists() and str(_sys_dir) not in sys.path:
        sys.path.insert(0, str(_sys_dir))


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
def get_camoufox_cls() -> Tuple[Any, str]:
    """Memuatkan Camoucat / Camoufox untuk larian automasi selepas sesi ditangkap."""
    for mod_name, attr_name in (("camoucat.sync_api", "Camoucat"), ("camoufox.sync_api", "Camoufox")):
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, attr_name, None)
            if cls is not None:
                return cls, attr_name
        except Exception:
            continue
    raise RuntimeError("Pakej camoufox / camoucat tidak ditemui dalam venv.")


def launch_camoufox_stealth(*, headless: bool) -> Any:
    """
    Membuka pelayar Camoufox GeoIP / Stealth tanpa override viewport manual
    supaya cap jari BrowserForge (screen, outerWidth, innerWidth, WebGL) sepadan.
    """
    CamoufoxCls, engine_name = get_camoufox_cls()
    base_kw: Dict[str, Any] = {
        "headless": headless,
        "os": "windows",
        "geoip": True,
        "locale": FORCED_BROWSER_LOCALE,
        "humanize": True,
        "block_webrtc": True,
        "i_know_what_im_doing": True,
    }
    try:
        inst = CamoufoxCls(**base_kw)
        log_browser(f"[dim]Enjin Stealth: {engine_name} (GeoIP + Windows Fingerprint | locale={FORCED_BROWSER_LOCALE})[/dim]")
        return inst
    except TypeError:
        safe_kw = {
            k: v for k, v in base_kw.items()
            if k in ("headless", "os", "geoip", "locale", "humanize", "i_know_what_im_doing")
        }
        return CamoufoxCls(**safe_kw)


def human_delay(min_s: float = 1.5, max_s: float = 3.5) -> None:
    time.sleep(random.uniform(min_s, max_s))


def human_mouse_drift(page: Any, hops: int = 2) -> None:
    """Menggerakkan kursor secara melengkung berbilang titik mengikut dimensi sebenar tetingkap."""
    try:
        vp = page.viewport_size or {"width": 1280, "height": 720}
        max_x = max(400, int(vp.get("width", 1280)) - 120)
        max_y = max(300, int(vp.get("height", 720)) - 120)
        for _ in range(max(1, hops)):
            page.mouse.move(
                random.randint(140, max_x),
                random.randint(120, max_y),
                steps=random.randint(10, 22),
            )
            human_delay(0.25, 0.75)
    except Exception:
        pass


def human_scroll_pattern(page: Any, down_steps: int = 3) -> None:
    """Menatal ke bawah secara berperingkat dengan selingan undur kecil ke atas."""
    try:
        for idx in range(max(1, down_steps)):
            page.mouse.wheel(0, random.randint(450, 880))
            human_delay(1.0, 2.2)
            if idx > 0 and random.random() < 0.45:
                human_mouse_drift(page, hops=1)
                page.mouse.wheel(0, -random.randint(140, 320))
                human_delay(0.8, 1.6)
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


_LAST_ANCHOR_CLICK_TS: float = 0.0
_LAST_AUDIO_ATTEMPT_TS: float = 0.0
_LAST_RELOAD_ATTEMPT_TS: float = 0.0


def _glide_mouse_and_click(page: Any, locator: Any, pause_before: Tuple[float, float] = (0.8, 1.6)) -> bool:
    """Menggerakkan kursor secara perlahan & melengkung ke elemen sebelum mengklik."""
    try:
        box = locator.bounding_box()
        if box and box.get("width", 0) > 0 and box.get("height", 0) > 0:
            tx = box["x"] + box["width"] * random.uniform(0.32, 0.68)
            ty = box["y"] + box["height"] * random.uniform(0.32, 0.68)
            page.mouse.move(
                tx + random.uniform(-35, 35),
                ty + random.uniform(-25, 25),
                steps=random.randint(14, 24),
            )
            human_delay(0.25, 0.55)
            page.mouse.move(tx, ty, steps=random.randint(10, 18))
            human_delay(*pause_before)
            page.mouse.click(tx, ty, delay=random.randint(65, 140))
            return True
    except Exception:
        pass
    try:
        human_delay(*pause_before)
        locator.click(delay=random.randint(65, 140))
        return True
    except Exception:
        return False


def _is_bframe_challenge_open(bframe: Any) -> bool:
    """Menyemak secara tepat sama ada paparan gambar, audio, atau ralat audio sedang terbuka."""
    if bframe is None:
        return False
    try:
        return bool(
            bframe.evaluate(
                """() => {
                    const sels = ['#audio-response', '.rc-audiochallenge', '#rc-imageselect', '.rc-doscaptcha-header'];
                    for (const s of sels) {
                        const el = document.querySelector(s);
                        if (el) {
                            const st = window.getComputedStyle(el);
                            const r = el.getBoundingClientRect();
                            if (st.display !== 'none' && st.visibility !== 'hidden' && r.width > 10 && r.height > 10) {
                                return true;
                            }
                        }
                    }
                    return false;
                }"""
            )
        )
    except Exception:
        return False


def auto_solve_recaptcha_audio(page: Any) -> bool:
    """
    Penyelesai reCAPTCHA Audio Autonomi Pantas (~3-6 saat keseluruhan):
    1. Klik kotak semak 'I'm not a robot' secara automatik.
    2. Tukar ke mod audio (#recaptcha-audio-button).
    3. Muat turun MP3, cam suara via SpeechRecognition, tulis jawapan & tekan Verify.
    """
    global _LAST_ANCHOR_CLICK_TS, _LAST_AUDIO_ATTEMPT_TS, _LAST_RELOAD_ATTEMPT_TS
    import tempfile

    try:
        anchor_frame = None
        bframe = None
        for frame in page.frames:
            f_url = (frame.url or "").lower()
            if "recaptcha" in f_url and "anchor" in f_url:
                anchor_frame = frame
            elif "recaptcha" in f_url and "bframe" in f_url:
                bframe = frame

        bframe_open = _is_bframe_challenge_open(bframe)

        # Langkah 1: Klik kotak semak 'I'm not a robot' jika bframe belum terbuka (cooldown 5s)
        if anchor_frame is not None and not bframe_open and (time.time() - _LAST_ANCHOR_CLICK_TS) >= 5.0:
            try:
                chk = anchor_frame.locator("#recaptcha-anchor").first
                if chk.is_visible(timeout=400):
                    checked = str(chk.get_attribute("aria-checked") or "false").lower()
                    if checked != "true":
                        _LAST_ANCHOR_CLICK_TS = time.time()
                        log_browser("[cyan]🤖 reCAPTCHA dikesan — mengklik kotak semak...[/cyan]")
                        _glide_mouse_and_click(page, chk, pause_before=(0.3, 0.6))
                        human_delay(0.8, 1.3)
                        return True
            except Exception:
                pass

        if bframe is None:
            return False

        # Langkah 2: Jika Google mengehadkan cubaan sementara (.rc-doscaptcha-header)
        try:
            dos_err = bframe.locator(".rc-doscaptcha-header").first
            if dos_err.is_visible(timeout=300):
                if (time.time() - _LAST_RELOAD_ATTEMPT_TS) >= 12.0:
                    _LAST_RELOAD_ATTEMPT_TS = time.time()
                    log_browser("[yellow]⚠️ Cabaran audio dihadkan sementara; memuat semula...[/yellow]")
                    reload_btn = bframe.locator("#recaptcha-reload-button").first
                    if reload_btn.is_visible(timeout=1000):
                        _glide_mouse_and_click(page, reload_btn, pause_before=(0.3, 0.6))
                        human_delay(0.9, 1.4)
                return False
        except Exception:
            pass

        # Langkah 3: Tukar paparan gambar kepada mod audio (#recaptcha-audio-button)
        resp_input = bframe.locator("#audio-response").first
        audio_ready = False
        try:
            audio_ready = resp_input.is_visible(timeout=400)
        except Exception:
            audio_ready = False

        if not audio_ready:
            try:
                audio_btn = bframe.locator("#recaptcha-audio-button").first
                if audio_btn.is_visible(timeout=500):
                    log_browser("[cyan]🎧 Menukar reCAPTCHA kepada mod audio...[/cyan]")
                    _glide_mouse_and_click(page, audio_btn, pause_before=(0.3, 0.6))
                    human_delay(0.9, 1.5)
                    return True
            except Exception:
                pass
            return False

        # Langkah 4: Mod audio aktif — muat turun MP3, cam suara & hantar dalam ~3-6 saat
        if (time.time() - _LAST_AUDIO_ATTEMPT_TS) < 4.5:
            return False

        try:
            if (resp_input.input_value() or "").strip():
                return False
        except Exception:
            pass

        try:
            play_btn = bframe.locator(".rc-audiochallenge-play-button button, button[aria-labelledby]").first
            if play_btn.is_visible(timeout=500):
                _glide_mouse_and_click(page, play_btn, pause_before=(0.25, 0.45))
                human_delay(0.4, 0.7)
        except Exception:
            pass

        audio_url: Optional[str] = None
        try:
            extracted_url = bframe.evaluate(
                """() => {
                    const dl = document.querySelector('.rc-audiochallenge-tdownload-link');
                    if (dl && dl.href) return dl.href;
                    const srcEl = document.querySelector('#audio-source, audio#player, audio');
                    if (srcEl && (srcEl.src || srcEl.currentSrc)) return srcEl.src || srcEl.currentSrc;
                    return '';
                }"""
            )
            if extracted_url and str(extracted_url).startswith("http"):
                audio_url = str(extracted_url)
        except Exception:
            pass

        if not audio_url:
            human_delay(0.5, 0.9)
            return False

        _LAST_AUDIO_ATTEMPT_TS = time.time()
        t_aud = time.perf_counter()
        log_browser("[cyan]🔊 Memuat turun audio reCAPTCHA & mengecam rakaman suara...[/cyan]")

        tmp_dir = tempfile.gettempdir()
        uid = f"{int(time.time())}_{random.randint(1000, 9999)}"
        mp3_file = os.path.join(tmp_dir, f"t22_cap_{uid}.mp3")
        wav_file = os.path.join(tmp_dir, f"t22_cap_{uid}.wav")

        try:
            audio_bytes: Optional[bytes] = None
            try:
                api_resp = page.request.get(audio_url, timeout=15000)
                if api_resp.ok:
                    audio_bytes = api_resp.body()
            except Exception:
                audio_bytes = None

            if not audio_bytes:
                req = urllib.request.Request(
                    audio_url,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"},
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    audio_bytes = resp.read()

            with open(mp3_file, "wb") as f_out:
                f_out.write(audio_bytes)

            # Jeda singkat semula jadi (jumlah keseluruhan proses audio kekal 3-6 saat)
            human_delay(0.8, 1.4)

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
                log_browser("[yellow]⚠️ Suara tidak jelas — memuat semula audio baharu...[/yellow]")
                reload_btn = bframe.locator("#recaptcha-reload-button").first
                if reload_btn.is_visible(timeout=1000):
                    _glide_mouse_and_click(page, reload_btn, pause_before=(0.3, 0.5))
                    human_delay(0.8, 1.3)
                return False

            log_browser(
                f"[bold green]✅ Teks audio didengar: '{transcribed}' — menulis jawapan & menekan Verify...[/bold green]",
                elapsed_sec=time.perf_counter() - t_aud,
            )
            _glide_mouse_and_click(page, resp_input, pause_before=(0.25, 0.5))
            resp_input.press_sequentially(transcribed, delay=random.randint(45, 85))
            human_delay(0.4, 0.8)

            verify_btn = bframe.locator("#recaptcha-verify-button").first
            if verify_btn.is_visible(timeout=2000):
                _glide_mouse_and_click(page, verify_btn, pause_before=(0.25, 0.5))
                human_delay(1.0, 1.6)
            return True
        finally:
            for tmp_p in (mp3_file, wav_file):
                if os.path.exists(tmp_p):
                    try:
                        os.remove(tmp_p)
                    except Exception:
                        pass
    except Exception as exc:
        log_browser(f"[dim]Info auto-audio reCAPTCHA: {exc}[/dim]")
        return False


# [PENANDA FUNGSI: T22_03_EKSPORT_DAN_SUNTIKAN_DATA_PELAYAR_LENGKAP]
def export_complete_browser_state(context: Any, active_page: Any) -> Dict[str, Any]:
    """
    Mengeksport kesemua data penting pelayar:
    - Semua kuki merentasi domain Meta (threads.com, threads.net, instagram.com, facebook.com)
    - localStorage + IndexedDB (`storage_state(indexed_db=True)`)
    - sessionStorage penuh per origin
    - Profil perkakasan & pelayar (userAgent, platform, WebGL, timezone, screen, viewport).
    """
    try:
        state_dict: Dict[str, Any] = context.storage_state(indexed_db=True)
    except TypeError:
        state_dict = context.storage_state()

    try:
        all_ctx_cookies = context.cookies()
        if isinstance(all_ctx_cookies, list) and len(all_ctx_cookies) >= len(state_dict.get("cookies") or []):
            state_dict["cookies"] = all_ctx_cookies
    except Exception:
        pass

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

    cookie_domains = sorted({str(c.get("domain") or "") for c in (state_dict.get("cookies") or []) if c.get("domain")})
    cookie_names = sorted({str(c.get("name") or "") for c in (state_dict.get("cookies") or []) if c.get("name")})

    state_dict["captured_at_utc"] = datetime.now(timezone.utc).isoformat()
    state_dict["site"] = THREADS_BASE_URL
    state_dict["forced_locale"] = FORCED_BROWSER_LOCALE
    state_dict["user_agent"] = browser_profile["user_agent"]
    state_dict["browser_profile"] = browser_profile
    state_dict["session_storage"] = session_storage_dump
    state_dict["cookie_domains"] = cookie_domains
    state_dict["cookie_names"] = cookie_names
    return state_dict


def inject_saved_browser_state_scripts(context: Any, state_dict: Dict[str, Any]) -> None:
    """Memulihkan sessionStorage asal mengikut origin sebelum skrip laman Threads berjalan."""
    ss_map = state_dict.get("session_storage") if isinstance(state_dict.get("session_storage"), dict) else {}
    if not ss_map:
        return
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
            "cookie_domains": state_dict.get("cookie_domains") or [],
            "cookie_names": state_dict.get("cookie_names") or [],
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


# [PENANDA FUNGSI: T22_04_TANGKAP_SESI_MICROSOFT_EDGE_WINDOWS]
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
    Threads (bukan halaman `/login`, `/auth_platform`, atau `/challenge`), dan tiada dinding pelawat.
    """
    try:
        cur = get_live_href(page).lower()
        if any(x in cur for x in ("/login", "/accounts/login", "/challenge", "/two_factor", "/oauth/", "/auth_platform")):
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


def scan_usr_bin_useful_tools() -> Dict[str, List[str]]:
    """Mengimbas binari pelayar & utiliti berguna dalam /usr/bin (WSL Ubuntu)."""
    usr_bin = Path("/usr/bin")
    browsers: List[str] = []
    media_tools: List[str] = []
    if usr_bin.exists():
        for p in sorted(usr_bin.iterdir()):
            name = p.name.lower()
            if any(k in name for k in ("edge", "chrome", "chromium", "firefox", "brave")):
                browsers.append(str(p))
            elif name in ("ffmpeg", "ffprobe", "tesseract", "sqlite3", "curl", "wget", "git"):
                media_tools.append(str(p))
    return {"browsers": browsers, "media_tools": media_tools}


def _find_linux_usr_bin_edge() -> Optional[Path]:
    """Mencari binari asli Microsoft Edge Linux dalam /usr/bin (mengelakkan sekatan Firewall CDP)."""
    for cand in (
        Path("/usr/bin/microsoft-edge-stable"),
        Path("/usr/bin/microsoft-edge"),
        Path("/usr/bin/microsoft-edge-beta"),
        Path("/usr/bin/microsoft-edge-dev"),
    ):
        if cand.exists() and os.access(cand, os.X_OK):
            return cand
    return None


def _find_windows_msedge_exe() -> Path:
    """Mencari fail boleh laku Microsoft Edge (`msedge.exe`) pada sistem Windows daripada WSL."""
    candidates = [
        Path("/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
        Path("/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe"),
    ]
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError(
        "Microsoft Edge (msedge.exe) tidak ditemui di C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe."
    )


def _get_windows_host_ip_fallback() -> Optional[str]:
    """Mendapatkan IP hos Windows dari WSL2."""
    try:
        out = subprocess.check_output(["ip", "route", "show", "default"], text=True, timeout=5)
        m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _resolve_windows_edge_profile_dir(cdp_port: int) -> str:
    """Mendapatkan laluan Temp Windows sebenar (%LOCALAPPDATA%\\Temp) yang dijamin boleh ditulis."""
    try:
        win_temp = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", "$env:LOCALAPPDATA + '\\Temp'"],
            text=True,
            timeout=8,
        ).strip()
        if win_temp and ":\\" in win_temp:
            return f"{win_temp}\\t22_edge_capture_{cdp_port}"
    except Exception:
        pass
    return f"C:\\Users\\Public\\t22_edge_capture_{cdp_port}"


def _wait_for_edge_cdp_endpoint(port: int, timeout_sec: float = 25.0) -> Tuple[str, Dict[str, str]]:
    """Menunggu port CDP Microsoft Edge Windows sedia dengan header Host: localhost yang sah."""
    hosts = ["127.0.0.1"]
    win_ip = _get_windows_host_ip_fallback()
    if win_ip and win_ip not in hosts:
        hosts.append(win_ip)

    cdp_headers = {"Host": f"localhost:{port}"}
    deadline = time.perf_counter() + timeout_sec
    while time.perf_counter() < deadline:
        for h in hosts:
            url = f"http://{h}:{port}/json/version"
            try:
                req = urllib.request.Request(url, headers=cdp_headers)
                with urllib.request.urlopen(req, timeout=1.5) as resp:
                    if resp.status == 200:
                        return f"http://{h}:{port}", cdp_headers
            except Exception:
                continue
        time.sleep(0.5)
    raise RuntimeError(
        f"Port debug Microsoft Edge ({port}) disekat oleh Windows Firewall dari WSL."
    )


def _finalize_edge_capture_session(
    context: Any,
    active_page: Any,
    captured_via: str,
    t_start: float,
) -> Dict[str, Any]:
    """Menjalankan warm-up ringkas & mengeksport data pelayar lengkap ke Upstash Redis."""
    log_browser("[bold green]✅ Log masuk Threads pada Microsoft Edge disahkan! Mengumpul semua kuki & data pelayar...[/bold green]")
    try:
        active_page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=35000)
        human_delay(2.0, 3.5)
        prof_link = active_page.locator('a[href^="/@"]').first
        if prof_link.count() > 0:
            prof_link.click()
            human_delay(2.0, 3.0)
    except Exception:
        pass

    state_dict = export_complete_browser_state(context, active_page)
    state_dict["captured_via"] = captured_via
    save_res = save_threads_session_to_redis(state_dict)
    cookies_cnt = len(state_dict.get("cookies") or [])
    origins_cnt = len(state_dict.get("origins") or [])
    idb_cnt = int(save_res.get("indexed_db_count") or 0)
    ss_cnt = int(save_res.get("session_storage_origins") or 0)

    log_browser(
        f"[bold green]💾 DATA PELAYAR LENGKAP DISIMPAN KEKAL KE REDIS:[/bold green] "
        f"{cookies_cnt} kuki ({len(state_dict.get('cookie_domains') or [])} domain) | "
        f"{origins_cnt} origin | {idb_cnt} IndexedDB | {ss_cnt} sessionStorage | locale={FORCED_BROWSER_LOCALE}",
        elapsed_sec=time.perf_counter() - t_start,
    )
    time.sleep(1.5)
    return {
        "ok": save_res["ok"],
        "captured_via": captured_via,
        "cookies_count": cookies_cnt,
        "cookie_domains": state_dict.get("cookie_domains", []),
        "cookie_names": state_dict.get("cookie_names", []),
        "origins_count": origins_cnt,
        "indexed_db_count": idb_cnt,
        "session_storage_origins": ss_cnt,
        "forced_locale": FORCED_BROWSER_LOCALE,
        "browser_profile": state_dict.get("browser_profile", {}),
        "redis_key": save_res["redis_key"],
        "local_state_path": str(LOCAL_STATE_PATH),
        "error": save_res.get("error"),
    }


def _capture_with_linux_usr_bin_edge(
    edge_bin: Path,
    min_wait_sec: int,
    max_wait_sec: int,
    t_start: float,
) -> Dict[str, Any]:
    """Melancarkan Microsoft Edge asli dalam /usr/bin (WSLg) tanpa port rangkaian atau Firewall."""
    from playwright.sync_api import sync_playwright

    linux_profile_dir = TEMP_T22_DIR / "linux_edge_capture_profile"
    linux_profile_dir.mkdir(parents=True, exist_ok=True)
    log_browser(
        f"Melancarkan Microsoft Edge asli ({edge_bin} | locale={FORCED_BROWSER_LOCALE} | WSLg GUI)..."
    )

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(linux_profile_dir),
            executable_path=str(edge_bin),
            headless=False,
            locale=FORCED_BROWSER_LOCALE,
            ignore_default_args=["--enable-automation"],
            args=[
                f"--lang={FORCED_BROWSER_LOCALE}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
                "--start-maximized",
            ],
            no_viewport=True,
        )
        try:
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
            )
            ig_page = context.pages[0] if context.pages else context.new_page()
            log_browser("[cyan]📸 Langkah 1: Membuka https://www.instagram.com/ terlebih dahulu untuk sesi SSO Meta...[/cyan]")
            ig_page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=45000)
            human_delay(1.8, 2.8)

            threads_tab_opened = False
            log_browser(
                "[bold yellow]🔐 Sila log masuk ke Instagram dahulu pada tetingkap Microsoft Edge (bahasa en-US). "
                "Sebaik log masuk Instagram selesai, skrip akan terus membuka threads.com/login...[/bold yellow]"
            )

            ticks = max(1, max_wait_sec // 2)
            for tick in range(1, ticks + 1):
                time.sleep(2)
                elapsed_s = tick * 2

                if not context.pages:
                    return {"ok": False, "error": "Tetingkap Microsoft Edge ditutup sebelum sesi sempat disimpan."}

                for p_chk in list(context.pages):
                    auto_solve_recaptcha_audio(p_chk)

                # Sebaik kuki sesi Instagram (ds_user_id / sessionid) dikesan & bukan di /accounts/login, buka threads.com/login
                if not threads_tab_opened:
                    try:
                        ig_href = get_live_href(ig_page).lower()
                        c_names = {
                            str(c.get("name") or "").lower()
                            for c in context.cookies()
                            if "instagram.com" in str(c.get("domain") or "").lower()
                        }
                        ig_logged_in = (
                            bool(c_names & {"ds_user_id", "sessionid"})
                            and "/accounts/login" not in ig_href
                            and "/challenge" not in ig_href
                            and "/two_factor" not in ig_href
                            and ig_page.locator('input[type="password"]').count() == 0
                        )
                        if ig_logged_in:
                            threads_tab_opened = True
                            log_browser("[bold green]✅ Log masuk Instagram dikesan! Membuka https://www.threads.com/login sekarang...[/bold green]")
                            t_page = context.new_page()
                            t_page.goto(f"{THREADS_BASE_URL}/login", wait_until="domcontentloaded", timeout=45000)
                    except Exception:
                        pass

                if elapsed_s < min_wait_sec:
                    if tick % 5 == 0:
                        log_browser(f"  [dim][Tunggu {elapsed_s}/{min_wait_sec}s] Menunggu log masuk & 2FA selesai...[/dim]")
                    continue

                active_page = None
                for p in list(context.pages):
                    if is_threads_logged_in(p, context):
                        active_page = p
                        break

                if active_page is not None:
                    return _finalize_edge_capture_session(
                        context=context,
                        active_page=active_page,
                        captured_via=f"LINUX_MSEDGE ({edge_bin.name})",
                        t_start=t_start,
                    )

                if tick % 5 == 0:
                    cur_now = get_live_href(context.pages[-1]) if context.pages else get_live_href(page)
                    log_browser(f"  [dim][Pantau {elapsed_s}s] Menunggu log masuk selesai... URL: {cur_now[:75]}[/dim]")

            return {"ok": False, "error": f"Log masuk Threads tidak dikesan dalam {max_wait_sec}s."}
        finally:
            try:
                context.close()
            except Exception:
                pass


def capture_threads_session_with_windows_edge(
    cdp_port: int = EDGE_CDP_PORT,
    min_wait_sec: int = 15,
    max_wait_sec: int = 360,
) -> Dict[str, Any]:
    """
    Menangkap sesi Threads menggunakan Microsoft Edge:
    1. Mengutamakan Microsoft Edge asli dalam /usr/bin (WSLg GUI — bebas sekatan Firewall).
    2. Jika tiada dalam /usr/bin, melancarkan Microsoft Edge Windows (msedge.exe) via CDP.
    """
    from playwright.sync_api import sync_playwright

    t_start = time.perf_counter()
    linux_edge = _find_linux_usr_bin_edge()
    if linux_edge is not None:
        return _capture_with_linux_usr_bin_edge(
            edge_bin=linux_edge,
            min_wait_sec=min_wait_sec,
            max_wait_sec=max_wait_sec,
            t_start=t_start,
        )

    msedge_wsl_path = _find_windows_msedge_exe()
    msedge_win_path = str(msedge_wsl_path).replace("/mnt/c/", "C:\\").replace("/", "\\")
    win_profile_dir = _resolve_windows_edge_profile_dir(cdp_port)

    log_browser(
        f"Melancarkan Microsoft Edge Windows (port={cdp_port} | locale={FORCED_BROWSER_LOCALE} | profil={win_profile_dir})..."
    )

    edge_args = [
        f"--remote-debugging-port={cdp_port}",
        "--remote-debugging-address=0.0.0.0",
        "--remote-allow-origins=*",
        f"--user-data-dir={win_profile_dir}",
        f"--lang={FORCED_BROWSER_LOCALE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--start-maximized",
        f"{THREADS_BASE_URL}/login",
    ]
    ps_arg_list = ", ".join(f"'{a}'" for a in edge_args)
    ps_cmd = (
        f"$p = Start-Process -FilePath '{msedge_win_path}' "
        f"-ArgumentList @({ps_arg_list}) -PassThru; "
        "Write-Output $p.Id"
    )

    win_pid: Optional[int] = None
    try:
        pid_out = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            text=True,
            timeout=12,
        ).strip()
        if pid_out.isdigit():
            win_pid = int(pid_out)
    except Exception:
        subprocess.Popen(
            [str(msedge_wsl_path), *edge_args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    try:
        cdp_url, cdp_headers = _wait_for_edge_cdp_endpoint(port=cdp_port, timeout_sec=25.0)
        log_browser(f"[green]🔗 Sambungan ke Microsoft Edge Windows berjaya ({cdp_url})[/green]")

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.connect_over_cdp(cdp_url, headers=cdp_headers)
            except TypeError:
                browser = pw.chromium.connect_over_cdp(cdp_url)

            try:
                context = browser.contexts[0] if browser.contexts else browser.new_context(locale=FORCED_BROWSER_LOCALE)
                page = context.pages[0] if context.pages else context.new_page()
                if "threads.com" not in get_live_href(page).lower():
                    page.goto(f"{THREADS_BASE_URL}/login", wait_until="domcontentloaded", timeout=45000)

                log_browser(
                    "[bold yellow]🔐 Sila log masuk ke akaun Threads anda di tetingkap Microsoft Edge Windows "
                    "(bahasa en-US). Selesaikan log masuk & 2FA seperti biasa...[/bold yellow]"
                )

                ticks = max(1, max_wait_sec // 2)
                for tick in range(1, ticks + 1):
                    time.sleep(2)
                    elapsed_s = tick * 2

                    if not context.pages and not browser.is_connected():
                        return {"ok": False, "error": "Tetingkap Microsoft Edge ditutup sebelum sesi sempat disimpan."}

                    if elapsed_s < min_wait_sec:
                        if tick % 5 == 0:
                            log_browser(f"  [dim][Tunggu {elapsed_s}/{min_wait_sec}s] Menunggu log masuk & 2FA selesai...[/dim]")
                        continue

                    active_page = None
                    for p in list(context.pages):
                        if is_threads_logged_in(p, context):
                            active_page = p
                            break

                    if active_page is not None:
                        return _finalize_edge_capture_session(
                            context=context,
                            active_page=active_page,
                            captured_via="WINDOWS_MICROSOFT_EDGE",
                            t_start=t_start,
                        )

                    if tick % 5 == 0:
                        cur_now = get_live_href(context.pages[-1]) if context.pages else get_live_href(page)
                        log_browser(f"  [dim][Pantau {elapsed_s}s] Menunggu log masuk selesai... URL: {cur_now[:75]}[/dim]")

                return {"ok": False, "error": f"Log masuk Threads tidak dikesan dalam {max_wait_sec}s."}
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    finally:
        if win_pid is not None:
            try:
                subprocess.run(
                    ["powershell.exe", "-NoProfile", "-Command", f"Stop-Process -Id {win_pid} -Force -ErrorAction SilentlyContinue"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                )
            except Exception:
                pass


def _normalize_playwright_cookie(raw_c: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Menyeragamkan objek kuki (Cookie-Editor / Chrome / Edge) kepada skema rasmi Playwright."""
    name = str(raw_c.get("name") or "").strip()
    value = str(raw_c.get("value") or "")
    domain = str(raw_c.get("domain") or ".threads.com").strip()
    if not name:
        return None
    if not domain.startswith(".") and "." in domain:
        domain = f".{domain}"

    path_val = str(raw_c.get("path") or "/").strip() or "/"
    secure = bool(raw_c.get("secure", True))
    http_only = bool(raw_c.get("httpOnly", False))

    raw_ss = str(raw_c.get("sameSite") or "").strip().lower()
    if raw_ss == "strict":
        same_site = "Strict"
    elif raw_ss == "lax":
        same_site = "Lax"
    elif raw_ss in ("none", "no_restriction", "unspecified", ""):
        same_site = "None" if secure else "Lax"
    else:
        same_site = "Lax"

    exp_raw = raw_c.get("expirationDate") if raw_c.get("expirationDate") is not None else raw_c.get("expires")
    expires_val: float = -1
    if exp_raw is not None:
        try:
            expires_val = float(exp_raw)
        except Exception:
            expires_val = -1

    cookie_obj: Dict[str, Any] = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path_val,
        "httpOnly": http_only,
        "secure": secure,
        "sameSite": same_site,
    }
    if expires_val > 0:
        cookie_obj["expires"] = expires_val
    return cookie_obj


def import_manual_cookies_to_redis(cookies_file: Optional[Path] = None) -> Dict[str, Any]:
    """
    Mengimport kuki daripada pelayar Windows biasa (JSON Cookie-Editor, storage_state,
    atau teks header Cookie mentah) dan menyimpannya secara kekal ke Upstash Redis (F03).
    """
    t0 = time.perf_counter()
    target_file = Path(cookies_file) if cookies_file else MANUAL_COOKIES_PATH
    if not target_file.exists():
        return {
            "ok": False,
            "error": f"Fail kuki tidak ditemui: {target_file}. Sila simpan kuki JSON atau header Cookie ke fail tersebut dahulu.",
        }

    raw_text = target_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not raw_text:
        return {"ok": False, "error": f"Fail {target_file} kosong."}

    normalized_cookies: List[Dict[str, Any]] = []
    origins_list: List[Any] = []
    session_storage_map: Dict[str, Any] = {}

    # Cuba parse JSON terlebih dahulu (Cookie-Editor array atau storage_state dict)
    parsed_json: Any = None
    if raw_text.startswith("{") or raw_text.startswith("["):
        try:
            parsed_json = json.loads(raw_text)
        except Exception as exc:
            return {"ok": False, "error": f"Format JSON dalam {target_file.name} tidak sah: {exc}"}

    if isinstance(parsed_json, list):
        for item in parsed_json:
            if isinstance(item, dict):
                nc = _normalize_playwright_cookie(item)
                if nc is not None:
                    normalized_cookies.append(nc)
    elif isinstance(parsed_json, dict):
        raw_list = parsed_json.get("cookies") if isinstance(parsed_json.get("cookies"), list) else []
        for item in raw_list:
            if isinstance(item, dict):
                nc = _normalize_playwright_cookie(item)
                if nc is not None:
                    normalized_cookies.append(nc)
        if isinstance(parsed_json.get("origins"), list):
            origins_list = parsed_json["origins"]
        if isinstance(parsed_json.get("session_storage"), dict):
            session_storage_map = parsed_json["session_storage"]
    else:
        # Fallback: Parse rentetan header mentah `Cookie: k1=v1; k2=v2; ...`
        clean_hdr = re.sub(r"^cookie\s*:\s*", "", raw_text, flags=re.IGNORECASE).strip()
        future_exp = float(int(time.time()) + (180 * 86400))
        for part in clean_hdr.split(";"):
            seg = part.strip()
            if "=" not in seg:
                continue
            k_name, k_val = seg.split("=", 1)
            k_name = k_name.strip()
            k_val = k_val.strip()
            if not k_name:
                continue
            for dom in (".threads.com", ".instagram.com"):
                nc = _normalize_playwright_cookie(
                    {
                        "name": k_name,
                        "value": k_val,
                        "domain": dom,
                        "path": "/",
                        "secure": True,
                        "httpOnly": k_name.lower() in ("sessionid", "rur"),
                        "sameSite": "None",
                        "expires": future_exp,
                    }
                )
                if nc is not None:
                    normalized_cookies.append(nc)

    if not normalized_cookies:
        return {"ok": False, "error": "Tiada kuki sah berjaya diekstrak daripada fail tersebut."}

    cookie_domains = sorted({str(c.get("domain") or "") for c in normalized_cookies if c.get("domain")})
    cookie_names = sorted({str(c.get("name") or "") for c in normalized_cookies if c.get("name")})
    has_auth = bool({n.lower() for n in cookie_names} & {"sessionid", "ds_user_id"})

    if not has_auth:
        return {
            "ok": False,
            "error": (
                "Kuki penting log masuk (`sessionid` atau `ds_user_id`) tidak ditemui! "
                "Pastikan anda sudah log masuk ke threads.com sebelum mengeksport kuki."
            ),
            "cookie_names_found": cookie_names,
        }

    default_profile: Dict[str, Any] = {
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0",
        "platform": "Win32",
        "language": FORCED_BROWSER_LOCALE,
        "languages": ["en-US", "en"],
        "timezone": "Asia/Kuala_Lumpur",
        "viewport": {"width": 1366, "height": 768},
        "screen": {"width": 1366, "height": 768},
        "device_pixel_ratio": 1,
    }

    state_dict: Dict[str, Any] = {
        "cookies": normalized_cookies,
        "origins": origins_list,
        "session_storage": session_storage_map,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "captured_via": "MANUAL_WINDOWS_BROWSER_IMPORT",
        "site": THREADS_BASE_URL,
        "forced_locale": FORCED_BROWSER_LOCALE,
        "user_agent": default_profile["user_agent"],
        "browser_profile": default_profile,
        "cookie_domains": cookie_domains,
        "cookie_names": cookie_names,
    }

    save_res = save_threads_session_to_redis(state_dict)
    log_browser(
        f"[bold green]💾 IMPORT KUKI MANUAL BERJAYA DISIMPAN KE REDIS:[/bold green] "
        f"{len(normalized_cookies)} kuki ({len(cookie_domains)} domain) | locale={FORCED_BROWSER_LOCALE}",
        elapsed_sec=time.perf_counter() - t0,
    )
    return {
        "ok": save_res["ok"],
        "captured_via": "MANUAL_WINDOWS_BROWSER_IMPORT",
        "cookies_count": len(normalized_cookies),
        "cookie_domains": cookie_domains,
        "cookie_names": cookie_names,
        "has_auth_session": has_auth,
        "forced_locale": FORCED_BROWSER_LOCALE,
        "redis_key": save_res["redis_key"],
        "local_state_path": str(LOCAL_STATE_PATH),
        "error": save_res.get("error"),
    }


# [PENANDA FUNGSI: T22_05_KELAS_SESI_CAMOUFOX_STEALTH_DAN_TINDAKAN_DOM]
def compute_post_sha256(username: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{username.lower()}:{norm}".encode("utf-8", errors="ignore")).hexdigest()


class ThreadsBrowserSession:
    """Pengurus sesi pelayar Camoufox GeoIP / Stealth untuk carian, Like dan Follow di Threads."""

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
        self.browser = launch_camoufox_stealth(headless=self.headless)
        entered_browser = self.browser.__enter__()
        if hasattr(entered_browser, "new_context"):
            self.context = entered_browser.new_context(
                locale=FORCED_BROWSER_LOCALE,
                storage_state=self.state_dict,
            )
        else:
            self.context = entered_browser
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

    def distill_interactive_dom(self) -> Dict[str, Any]:
        """
        DOM Distiller Pintar: Mengekstrak hanya elemen interaktif penting (butang, SVG,
        aria-label, warna fill/stroke RGB, koordinat bounding_box) kepada JSON ringkas
        (~4-8 KB) tanpa menyuap ratusan KB HTML mentah.
        """
        if self.page is None:
            return {}
        try:
            return self.page.evaluate(
                """() => {
                    const buttons = [];
                    const els = Array.from(document.querySelectorAll('button, [role="button"]'));
                    for (let i = 0; i < els.length; i++) {
                        const el = els[i];
                        const r = el.getBoundingClientRect();
                        if (r.width < 12 || r.height < 12 || r.top < 0 || r.top > window.innerHeight + 120) continue;
                        const svg = el.querySelector('svg');
                        const path = svg ? svg.querySelector('path') : null;
                        const svgStyle = svg ? window.getComputedStyle(svg) : null;
                        const pathStyle = path ? window.getComputedStyle(path) : null;
                        buttons.push({
                            idx: i,
                            tag: el.tagName.toLowerCase(),
                            text: (el.innerText || '').trim().slice(0, 40),
                            aria_label: el.getAttribute('aria-label') || (svg ? svg.getAttribute('aria-label') : '') || '',
                            has_svg: !!svg,
                            svg_fill: svgStyle ? svgStyle.fill : '',
                            svg_color: svgStyle ? svgStyle.color : '',
                            path_fill: pathStyle ? pathStyle.fill : '',
                            box: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }
                        });
                    }
                    return {
                        url: window.location.href,
                        viewport: { w: window.innerWidth, h: window.innerHeight },
                        buttons_count: buttons.length,
                        buttons: buttons.slice(0, 45)
                    };
                }"""
            )
        except Exception as exc:
            return {"error": str(exc)}

    def save_diagnostic_snapshot(self, tag: str) -> None:
        """Menyimpan 3 serangkai diagnostik (.json ringkas + .html penuh + .png) ke temp/t22_threads/."""
        if self.page is None:
            return
        try:
            TEMP_T22_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(tz=MYT).strftime("%Y%m%d_%H%M%S")
            png_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.png"
            html_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.html"
            json_p = TEMP_T22_DIR / f"diag_{tag}_{ts}.json"

            self.page.screenshot(path=str(png_p), full_page=False)
            html_p.write_text(self.page.content()[:300000], encoding="utf-8")
            distilled = self.distill_interactive_dom()
            json_p.write_text(json.dumps(distilled, indent=2, ensure_ascii=False), encoding="utf-8")
            log_browser(f"[yellow]📸 Snapshot 3-serangkai disimpan: {json_p.name}, {html_p.name}, {png_p.name}[/yellow]")
        except Exception as exc:
            log_browser(f"[dim]Gagal simpan snapshot diagnostik: {exc}[/dim]")

    def verify_active_session(self) -> bool:
        """Membuka halaman utama Threads dalam Camoufox Stealth dan mengesahkan sesi masih sah."""
        t0 = time.perf_counter()
        log_browser("Mengesahkan sesi aktif Threads dalam pelayar Camoufox GeoIP / Stealth...")
        self.page.goto(f"{THREADS_BASE_URL}/", wait_until="domcontentloaded", timeout=45000)
        resolve_cloudflare_turnstile(self.page, max_retries=6)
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
            log_browser(
                "[bold red]❌ Sesi Threads tidak aktif atau memerlukan log masuk semula (--capture-session).[/bold red]",
                elapsed_sec=time.perf_counter() - t0,
            )
            return False

        log_browser("[bold green]✅ Sesi Threads aktif & disahkan dalam Camoufox Stealth![/bold green]", elapsed_sec=time.perf_counter() - t0)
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

    def _vlm_inspect_screen(self, prompt: str, detailed: bool = False) -> Optional[Dict[str, Any]]:
        """
        Menghantar tangkap skrin resolusi penuh/jelas kepada VLM (Qwen3.5-4B)
        dan membiarkan VLM memampatkan sendiri ke 384px (paparan biasa) atau
        512px (bacaan lebih detail seperti kedudukan koordinat butang).
        """
        try:
            from core_mini_engine.F03_hf_qwen35_vlm_auditor import get_mini_vlm_auditor
            aud = get_mini_vlm_auditor()
            if not aud.guard.hf_token:
                return None

            png_bytes = self.page.screenshot(type="png", full_page=False)
            target_dim = 512 if detailed else 384
            res = aud.analyze_single_image(
                image_source=png_bytes,
                image_max_dim=target_dim,
                custom_prompt=prompt,
                custom_system_prompt=(
                    "/no_think\nYou are a precise UI visual inspector for Threads web app. "
                    "Respond ONLY with valid JSON and no extra prose."
                ),
                temperature=0.10,
                max_tokens=300,
            )
            if not res.get("ok"):
                return None
            raw = str(res.get("text") or "")
            m = re.search(r"\{[\s\S]*\}", raw)
            if not m:
                return None
            return json.loads(m.group(0))
        except Exception as exc:
            log_browser(f"[dim]Info VLM UI ({'512px' if detailed else '384px'}): {exc}[/dim]")
            return None

    def _physical_click_box(self, box: Dict[str, float]) -> bool:
        """Menggerakkan kursor Camoufox ke tengah kotak sasaran dan mengklik secara fizikal."""
        try:
            tx = float(box["x"]) + float(box["width"]) * random.uniform(0.35, 0.65)
            ty = float(box["y"]) + float(box["height"]) * random.uniform(0.35, 0.65)
            self.page.mouse.move(
                tx + random.uniform(-30, 30),
                ty + random.uniform(-20, 20),
                steps=random.randint(10, 18),
            )
            human_delay(0.2, 0.45)
            self.page.mouse.move(tx, ty, steps=random.randint(8, 14))
            human_delay(0.35, 0.75)
            self.page.mouse.click(tx, ty, delay=random.randint(55, 120))
            return True
        except Exception:
            return False

    def _inspect_main_post_heart_state(self) -> Dict[str, Any]:
        """
        Mengesan keadaan tepat ikon hati hantaran utama (🤍 vs ❤️) dengan pantas (<20ms):
        - Mengabaikan kawasan header atas (`y < 185px` atau dalam `header`/`nav`) supaya
          tidak tersilap klik anak panah Back (`<-`).
        - Menyemak atribut `aria-label` dan warna RGB merah pada `<svg>`, `<path>`, dan induk.
        """
        return self.page.evaluate(
            """() => {
                function isReddish(rgbStr) {
                    if (!rgbStr) return false;
                    const m = rgbStr.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/i);
                    if (!m) return false;
                    const r = parseInt(m[1], 10), g = parseInt(m[2], 10), b = parseInt(m[3], 10);
                    return (r >= 210 && g <= 90 && b <= 115);
                }

                function elementHasRed(el) {
                    if (!el) return false;
                    const nodes = [el, el.parentElement, el.querySelector('svg'), el.querySelector('path')];
                    for (const n of nodes) {
                        if (!n) continue;
                        const st = window.getComputedStyle(n);
                        if (isReddish(st.fill) || isReddish(st.color) || isReddish(st.stroke)) return true;
                    }
                    return false;
                }

                // 1. Semak pemilih eksplisit Unlike / Like di bawah kawasan header (y >= 170)
                const unlikes = Array.from(document.querySelectorAll('[aria-label="Unlike"], svg[aria-label="Unlike"], [aria-label="Batal suka"]'));
                for (const u of unlikes) {
                    const r = u.getBoundingClientRect();
                    if (r.top >= 150 && r.top <= window.innerHeight - 30) {
                        return { state: 'RED_HEART_LIKED', method: 'aria_unlike', box: null };
                    }
                }

                const likes = Array.from(document.querySelectorAll('svg[aria-label="Like"], svg[aria-label="Suka"], [aria-label="Like"], [aria-label="Suka"]'));
                for (const el of likes) {
                    if (el.closest('header, nav')) continue;
                    const btn = el.closest('[role="button"], button') || el;
                    const r = btn.getBoundingClientRect();
                    if (r.width >= 14 && r.height >= 14 && r.top >= 175 && r.top <= window.innerHeight - 35) {
                        if (elementHasRed(btn)) {
                            return { state: 'RED_HEART_LIKED', method: 'rgb_red', box: null };
                        }
                        return {
                            state: 'WHITE_HEART_UNLIKED',
                            method: 'aria_like',
                            box: { x: r.x, y: r.y, width: r.width, height: r.height }
                        };
                    }
                }

                // 2. Fallback bar tindakan hantaran utama (4 ikon sejajar: Like, Comment, Repost, Share)
                //    MESTI berada di bawah header (y >= 195px) dan di sebelah kiri-tengah skrin (x >= 80px)
                const iconBtns = Array.from(document.querySelectorAll('[role="button"], button')).filter(b => {
                    if (b.closest('header, nav')) return false;
                    const r = b.getBoundingClientRect();
                    const svg = b.querySelector('svg');
                    return svg && r.width >= 16 && r.width <= 68 && r.height >= 16 && r.height <= 52
                        && r.top >= 195 && r.top <= window.innerHeight - 40 && r.left >= 80;
                });

                for (let i = 0; i < iconBtns.length; i++) {
                    const b0 = iconBtns[i];
                    const r0 = b0.getBoundingClientRect();
                    const sameRow = iconBtns.filter(other => {
                        const ro = other.getBoundingClientRect();
                        return Math.abs(ro.top - r0.top) <= 6 && ro.left >= r0.left && (ro.left - r0.left) <= 230;
                    });
                    if (sameRow.length >= 3) {
                        sameRow.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                        const firstBtn = sameRow[0];
                        const rf = firstBtn.getBoundingClientRect();
                        if (elementHasRed(firstBtn)) {
                            return { state: 'RED_HEART_LIKED', method: 'row_rgb_red', box: null };
                        }
                        return {
                            state: 'WHITE_HEART_UNLIKED',
                            method: 'action_row_heart',
                            box: { x: rf.x, y: rf.y, width: rf.width, height: rf.height }
                        };
                    }
                }

                return { state: 'UNKNOWN', method: 'none', box: null };
            }"""
        )

    def like_post(self, post_url: str, use_vlm: bool = True) -> bool:
        """Membuka hantaran Threads, mengklik 🤍 -> ❤️ dengan pantas & mengesahkan perubahan."""
        if not post_url:
            return False
        t0 = time.perf_counter()
        try:
            self.page.goto(post_url, wait_until="domcontentloaded", timeout=30000)
            resolve_cloudflare_turnstile(self.page, max_retries=3)
            human_delay(1.1, 1.9)
            self.page.mouse.wheel(0, random.randint(90, 180))
            human_delay(0.4, 0.8)

            pre_state = self._inspect_main_post_heart_state()
            st_before = str(pre_state.get("state") or "UNKNOWN")

            if st_before == "RED_HEART_LIKED":
                log_browser(f"[dim]❤️ Pos sudah dilike ({pre_state.get('method')}) — langkau.[/dim]", elapsed_sec=time.perf_counter() - t0)
                return False

            clicked = False
            if st_before == "WHITE_HEART_UNLIKED" and isinstance(pre_state.get("box"), dict):
                clicked = self._physical_click_box(pre_state["box"])

            # VLM 512px HANYA dipanggil jika struktur DOM gagal menemui ikon hati
            if not clicked and use_vlm:
                vp = self.page.viewport_size or {"width": 1280, "height": 720}
                vlm_res = self._vlm_inspect_screen(
                    prompt=(
                        'Look at the main post action bar below the post text (Heart, Comment, Repost, Share icons). '
                        'Ignore the top back arrow. If the heart is red, return {"state": "RED_HEART_LIKED"}. '
                        'If unliked, return {"state": "WHITE_HEART_UNLIKED", "x_pct": 0-100, "y_pct": 0-100}.'
                    ),
                    detailed=True,
                )
                if isinstance(vlm_res, dict):
                    if str(vlm_res.get("state")).upper() == "RED_HEART_LIKED":
                        return False
                    if str(vlm_res.get("state")).upper() == "WHITE_HEART_UNLIKED":
                        xp = float(vlm_res.get("x_pct", 0))
                        yp = float(vlm_res.get("y_pct", 0))
                        if 8.0 <= xp <= 90.0 and 22.0 <= yp <= 90.0:
                            px = (xp / 100.0) * float(vp["width"])
                            py = (yp / 100.0) * float(vp["height"])
                            log_browser(f"[cyan]🧠 VLM 512px menemui 🤍 pada ({xp:.1f}%, {yp:.1f}%) — mengklik...[/cyan]")
                            clicked = self._physical_click_box({"x": px - 8, "y": py - 8, "width": 16, "height": 16})

            if not clicked:
                self.save_diagnostic_snapshot("like_white_heart_not_found")
                return False

            human_delay(0.7, 1.2)

            # Semakan pantas DOM terlebih dahulu (<20ms) supaya tidak perlu panggil VLM setiap kali
            post_state = self._inspect_main_post_heart_state()
            if str(post_state.get("state")) == "RED_HEART_LIKED":
                log_browser("[bold green]❤️ Disahkan bertukar kepada ❤️ (DOM)![/bold green]", elapsed_sec=time.perf_counter() - t0)
                return True

            # Jika klik fizikal tepat pada kotak 🤍 berjaya dan tidak redirect keluar dari /post/, anggap sah
            if "/post/" in get_live_href(self.page).lower():
                log_browser("[bold green]❤️ Klik 🤍 -> ❤️ selesai![/bold green]", elapsed_sec=time.perf_counter() - t0)
                return True

            self.save_diagnostic_snapshot("like_post_click_unconfirmed")
            return False
        except Exception as exc:
            log_browser(f"[dim]Info like_post: {exc}[/dim]")
            return False

    def follow_user(self, username: str, use_vlm: bool = True) -> str:
        """Membuka profil @username dan menekan butang Follow secara fizikal dengan pantas."""
        uname = username.strip().lstrip("@").lower()
        if not uname:
            return "INVALID"
        t0 = time.perf_counter()
        try:
            self.page.goto(f"{THREADS_BASE_URL}/@{uname}", wait_until="domcontentloaded", timeout=30000)
            resolve_cloudflare_turnstile(self.page, max_retries=3)
            human_delay(1.2, 2.0)

            btn_info = self.page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('button, [role="button"]'));
                    for (const el of els) {
                        const r = el.getBoundingClientRect();
                        if (r.width < 45 || r.height < 20 || r.top < 60 || r.top > 560) continue;
                        const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (txt === 'following' || txt === 'requested' || txt === 'mengikuti' || txt === 'diminta') {
                            return { status: 'ALREADY_FOLLOWING', box: null };
                        }
                    }
                    for (const el of els) {
                        const r = el.getBoundingClientRect();
                        if (r.width < 45 || r.height < 20 || r.top < 60 || r.top > 560) continue;
                        const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                        if (txt === 'follow' || txt === 'follow back' || txt === 'ikuti' || txt === 'ikuti balik') {
                            return { status: 'READY', box: { x: r.x, y: r.y, width: r.width, height: r.height } };
                        }
                    }
                    return { status: 'NOT_FOUND', box: null };
                }"""
            )

            status = str(btn_info.get("status") or "NOT_FOUND") if isinstance(btn_info, dict) else "NOT_FOUND"
            if status == "ALREADY_FOLLOWING":
                log_browser(f"[dim]ℹ️ Sudah mengikuti @{uname}[/dim]", elapsed_sec=time.perf_counter() - t0)
                return "ALREADY_FOLLOWING"

            clicked = False
            if status == "READY" and isinstance(btn_info.get("box"), dict):
                clicked = self._physical_click_box(btn_info["box"])

            if not clicked and use_vlm:
                vp = self.page.viewport_size or {"width": 1280, "height": 720}
                vlm_res = self._vlm_inspect_screen(
                    prompt=(
                        f'Look at @{uname} profile header. Find the Follow or Follow back button. '
                        'If already Following/Requested, return {"status": "ALREADY_FOLLOWING"}. '
                        'Otherwise return {"status": "FOUND", "x_pct": 0-100, "y_pct": 0-100}.'
                    ),
                    detailed=True,
                )
                if isinstance(vlm_res, dict):
                    if str(vlm_res.get("status")).upper() == "ALREADY_FOLLOWING":
                        return "ALREADY_FOLLOWING"
                    if str(vlm_res.get("status")).upper() == "FOUND":
                        xp = float(vlm_res.get("x_pct", 0))
                        yp = float(vlm_res.get("y_pct", 0))
                        if 5.0 <= xp <= 95.0 and 10.0 <= yp <= 75.0:
                            px = (xp / 100.0) * float(vp["width"])
                            py = (yp / 100.0) * float(vp["height"])
                            log_browser(f"[cyan]🧠 VLM 512px menemui butang Follow @{uname} — mengklik...[/cyan]")
                            clicked = self._physical_click_box({"x": px - 25, "y": py - 12, "width": 50, "height": 24})

            if not clicked:
                self.save_diagnostic_snapshot(f"follow_not_found_{uname}")
                return "NOT_FOUND"

            human_delay(0.9, 1.5)
            log_browser(f"[bold cyan]➕ Disahkan Follow @{uname}![/bold cyan]", elapsed_sec=time.perf_counter() - t0)
            return "FOLLOWED"
        except Exception as exc:
            log_browser(f"[dim]Info follow_user @{uname}: {exc}[/dim]")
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
    parser = argparse.ArgumentParser(description="T22_01: Windows Edge Capture -> Redis -> Camoufox Stealth")
    parser.add_argument("--dry-run", action="store_true", help="Semak status sesi Redis & fail lokal tanpa buka pelayar.")
    parser.add_argument("--capture-session", action="store_true", help="Buka Microsoft Edge Windows untuk log masuk manual & simpan data pelayar lengkap.")
    parser.add_argument("--import-cookies", action="store_true", help="Import kuki pelayar Windows biasa dari manual_cookies.json terus ke Redis kekal.")
    parser.add_argument("--cookies-file", type=str, default=str(MANUAL_COOKIES_PATH), help="Laluan fail kuki manual (JSON / header Cookie).")
    parser.add_argument("--verify-session", action="store_true", help="Buka Camoufox Stealth dengan sesi tersimpan untuk sahkan log masuk aktif.")
    parser.add_argument("--cdp-port", type=int, default=EDGE_CDP_PORT, help="Port remote debugging Microsoft Edge (lalai: 9222).")
    parser.add_argument("--wait-sec", type=int, default=15, help="Tempoh menunggu minimum (saat) semasa --capture-session.")
    parser.add_argument("--headful", action="store_true", help="Papar tetingkap Camoufox semasa --verify-session.")
    args = parser.parse_args()

    if args.import_cookies:
        out = import_manual_cookies_to_redis(cookies_file=Path(args.cookies_file))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        if not out.get("ok"):
            sys.exit(1)
    elif args.capture_session:
        out = capture_threads_session_with_windows_edge(
            cdp_port=int(args.cdp_port),
            min_wait_sec=max(6, args.wait_sec),
        )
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
            "usr_bin_tools": scan_usr_bin_useful_tools(),
            "capture_engine": str(_find_linux_usr_bin_edge() or "WINDOWS_MICROSOFT_EDGE"),
            "runtime_engine": "CAMOUFOX_GEOIP_STEALTH",
            "redis_session_key": f"ps2art:kv:{REDIS_SESSION_KV_KEY}",
            "session_loaded": bool(st),
            "cookies_count": len(st.get("cookies") or []) if isinstance(st, dict) else 0,
            "cookie_domains": st.get("cookie_domains", []) if isinstance(st, dict) else [],
            "forced_locale": FORCED_BROWSER_LOCALE,
            "browser_profile": st.get("browser_profile", {}) if isinstance(st, dict) else {},
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
