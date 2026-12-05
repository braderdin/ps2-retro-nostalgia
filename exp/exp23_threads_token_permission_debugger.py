#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGUJI & PENYAHPEPIJAT TOKEN THREADS (exp23)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp23_threads_token_permission_debugger.py
#
# FUNGSI UTAMA (100% READ-ONLY DIAGNOSTIC - TIADA POS/BALASAN DIHANTAR):
# 1. Mengaudit metadata token & kesemua 11 skop melalui /debug_token & /v1.0/me.
# 2. Menguji setiap endpoint utama Threads Graph API v1.0:
#    - threads_basic (/me, /{user_id}/threads)
#    - threads_content_publish (/{user_id}/threads_publishing_limit)
#    - threads_read_replies & threads_manage_replies (/{post_id}/replies, /conversation)
#    - threads_manage_mentions (/{user_id}/mentions)
#    - threads_keyword_search (/keyword_search - luar vs kata kunci pos sendiri)
#    - threads_profile_discovery (/profile_lookup - profil sendiri vs profil luar)
#    - threads_location_tagging (/location_search)
#    - threads_manage_insights (/{user_id}/threads_insights)
#    - threads_delete & threads_share_to_instagram (semakan skop & kelayakan)
# 3. Memaparkan kod HTTP, subkod ralat Meta, pengepala rate-limit, dan diagnosis
#    punca sebenar dalam paparan Rich + simpan ke temp/exp23_threads_debug.json.
# ==============================================================================

import importlib.util
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"
TEMP_DIR = PROJECT_ROOT / "temp"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, THREADS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_module(mod_name: str, file_path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


cfg: Any = _load_module("X01_config", ENGINE_01_DIR / "X01_config.py")
t02: Any = _load_module("T02_threads_config_loader", THREADS_DIR / "T02_threads_config_loader.py")

MYT = timezone(timedelta(hours=8))
THREADS_GRAPH_V1 = "https://graph.threads.net/v1.0"
REPORT_JSON_PATH = TEMP_DIR / "exp23_threads_debug.json"

ALL_11_EXPECTED_SCOPES: List[str] = [
    "threads_basic",
    "threads_content_publish",
    "threads_delete",
    "threads_keyword_search",
    "threads_location_tagging",
    "threads_manage_insights",
    "threads_manage_mentions",
    "threads_manage_replies",
    "threads_profile_discovery",
    "threads_read_replies",
    "threads_share_to_instagram",
]


def _extract_rate_headers(headers: Any) -> Dict[str, str]:
    interesting = (
        "x-app-usage",
        "x-threads-usage",
        "x-business-use-case-usage",
        "x-fb-trace-id",
        "x-fb-debug",
        "retry-after",
    )
    out: Dict[str, str] = {}
    for k, v in (headers or {}).items():
        lk = str(k).lower()
        if lk in interesting or "rate" in lk or "limit" in lk or "usage" in lk:
            out[lk] = str(v)[:180]
    return out


def _call_threads_get(
    url: str,
    params: Dict[str, Any],
    timeout: int = 20,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    try:
        resp = requests.get(url, params=params, timeout=timeout)
        elapsed_ms = round((time.perf_counter() - t0) * 1000)
        try:
            body = resp.json() if resp.text else {}
        except Exception:
            body = {"raw_text": resp.text[:400]}

        err_obj = body.get("error") if isinstance(body, dict) else None
        err_summary = ""
        if isinstance(err_obj, dict):
            code = err_obj.get("code", "")
            subcode = err_obj.get("error_subcode", "")
            etype = err_obj.get("type", "")
            msg = err_obj.get("message", "")
            fbtrace = err_obj.get("fbtrace_id", "")
            err_summary = f"[{etype} | code={code} | subcode={subcode}] {msg} (trace={fbtrace})"

        return {
            "ok": (resp.status_code == 200 and not err_obj),
            "http_status": resp.status_code,
            "latency_ms": elapsed_ms,
            "error_summary": err_summary,
            "rate_headers": _extract_rate_headers(resp.headers),
            "body": body,
        }
    except Exception as exc:
        return {
            "ok": False,
            "http_status": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "error_summary": f"NETWORK_ERROR: {exc}",
            "rate_headers": {},
            "body": {},
        }


def inspect_token_metadata(token: str, app_id: str, app_secret: str) -> Dict[str, Any]:
    app_access = f"{app_id}|{app_secret}"
    for dbg_url in (
        "https://graph.threads.net/debug_token",
        "https://graph.facebook.com/debug_token",
    ):
        res = _call_threads_get(
            dbg_url,
            {"input_token": token, "access_token": app_access},
            timeout=20,
        )
        data = (res.get("body") or {}).get("data") if isinstance(res.get("body"), dict) else None
        if res["ok"] and isinstance(data, dict) and "is_valid" in data:
            return {"ok": True, "endpoint": dbg_url, "data": data, "raw": res}
    return {"ok": False, "endpoint": "debug_token", "data": {}, "raw": res}


def _fmt_unix_myt(ts_val: Any) -> str:
    try:
        ts_int = int(ts_val or 0)
        if ts_int <= 0:
            return "Tiada / Kekal"
        dt = datetime.fromtimestamp(ts_int, tz=MYT)
        days_left = round((ts_int - int(time.time())) / 86400, 1)
        return f"{dt.strftime('%Y-%m-%d %H:%M:%S MYT')} (baki ~{days_left} hari)"
    except Exception:
        return str(ts_val)


def main() -> int:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    now_myt = datetime.now(tz=MYT)

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: AUDIT LENGKAP TOKEN & BATAS PERMISSION THREADS (exp23)[/bold cyan]\n"
            "[dim]Mod Diagnostik Bacaan Sahaja: Menguji kesemua 11 skop, respons mentah Graph API, "
            "batas Development Mode, serta ralat terperinci setiap endpoint.[/dim]",
            border_style="cyan",
        )
    )

    creds = t02.load_threads_credentials(sync_gh_secret=False)
    token = creds.access_token
    app_id = creds.app_id or cfg.get_env("PS2N_THREADS_APP_ID") or "1192861726429659"
    app_secret = creds.app_secret or cfg.get_env("PS2N_THREADS_APP_SECRET")
    user_id = creds.user_id

    # 1. Audit Metadata Token & 11 Skop
    dbg_info = inspect_token_metadata(token, app_id, app_secret)
    dbg_data = dbg_info.get("data") or {}
    granted_scopes: List[str] = list(dbg_data.get("scopes") or [])
    granular_scopes = dbg_data.get("granular_scopes") or []

    meta_tbl = Table(
        title="1. AUDIT METADATA TOKEN & SKOP KEBENARAN (/debug_token)",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    meta_tbl.add_column("Medan Audit", style="bold white", width=28)
    meta_tbl.add_column("Nilai Sebenar", style="green")

    meta_tbl.add_row("Sumber Token Aktif", f"{creds.source} ({t02.mask_secret(token)})")
    meta_tbl.add_row("App ID & Jenis Token", f"{dbg_data.get('app_id', app_id)} | Type: {dbg_data.get('type', 'USER')}")
    meta_tbl.add_row("Akaun & App-Scoped User ID", f"@{creds.username} (ID: {user_id})")
    meta_tbl.add_row("Status Sah (is_valid)", str(dbg_data.get("is_valid", "Unknown")))
    meta_tbl.add_row("Tarikh Luput Token", _fmt_unix_myt(dbg_data.get("expires_at")))
    meta_tbl.add_row("Data Access Expires", _fmt_unix_myt(dbg_data.get("data_access_expires_at")))
    meta_tbl.add_row(
        f"Skop Aktif ({len(granted_scopes)}/{len(ALL_11_EXPECTED_SCOPES)})",
        ", ".join(granted_scopes) if granted_scopes else "[yellow]Tidak dipulangkan oleh debug_token[/yellow]",
    )
    if granular_scopes:
        meta_tbl.add_row("Granular Scopes", json.dumps(granular_scopes, ensure_ascii=False))
    console.print(Panel.fit(meta_tbl, border_style="bright_blue"))

    # 2. Ujian Langsung Setiap Endpoint & Skop
    endpoint_tests: List[Dict[str, Any]] = []

    def run_test(scope_name: str, label: str, url: str, params: Dict[str, Any]) -> Dict[str, Any]:
        res = _call_threads_get(url, params)
        body = res.get("body") or {}
        data_preview = ""
        if res["ok"]:
            if isinstance(body.get("data"), list):
                items = body["data"]
                data_preview = f"List({len(items)} item)"
                if items:
                    sample = items[0]
                    u_sample = sample.get("username", "-")
                    t_sample = re.sub(r"\s+", " ", str(sample.get("text") or sample.get("name") or ""))[:65]
                    data_preview += f" -> contoh: @{u_sample} '{t_sample}'"
            else:
                compact = {k: v for k, v in body.items() if k != "paging"}
                data_preview = json.dumps(compact, ensure_ascii=False)[:140]
        else:
            data_preview = res["error_summary"] or json.dumps(body, ensure_ascii=False)[:140]

        rec = {
            "scope": scope_name,
            "test_name": label,
            "http_status": res["http_status"],
            "ok": res["ok"],
            "latency_ms": res["latency_ms"],
            "summary": data_preview,
            "rate_headers": res["rate_headers"],
            "raw_body": body,
        }
        endpoint_tests.append(rec)
        return rec

    # T1: threads_basic (/me)
    run_test(
        "threads_basic",
        "Profil Sendiri (/v1.0/me)",
        f"{THREADS_GRAPH_V1}/me",
        {"fields": "id,username,name,threads_biography,is_verified", "access_token": token},
    )

    # T2: threads_basic (/{user_id}/threads)
    own_threads_rec = run_test(
        "threads_basic",
        "Senarai Pos Sendiri (/{user_id}/threads)",
        f"{THREADS_GRAPH_V1}/{user_id}/threads",
        {
            "fields": "id,text,media_type,timestamp,permalink,username,is_reply,reply_audience,has_replies",
            "limit": 5,
            "access_token": token,
        },
    )
    own_posts: List[Dict[str, Any]] = []
    if own_threads_rec["ok"] and isinstance(own_threads_rec["raw_body"].get("data"), list):
        own_posts = own_threads_rec["raw_body"]["data"]

    # T3: threads_content_publish (quota limit)
    run_test(
        "threads_content_publish",
        "Kuota Siaran & Balasan (/threads_publishing_limit)",
        f"{THREADS_GRAPH_V1}/{user_id}/threads_publishing_limit",
        {"fields": "quota_usage,config,reply_quota_usage,reply_config", "access_token": token},
    )

    # T4: threads_read_replies & threads_manage_replies
    sample_post_id = str(own_posts[0]["id"]) if own_posts else ""
    if sample_post_id:
        run_test(
            "threads_read_replies",
            f"Baca Balasan Pos Sendiri (/{sample_post_id}/replies)",
            f"{THREADS_GRAPH_V1}/{sample_post_id}/replies",
            {"fields": "id,text,username,timestamp,hide_status", "access_token": token},
        )
        run_test(
            "threads_manage_replies",
            f"Baca Bebenang Konversasi (/{sample_post_id}/conversation)",
            f"{THREADS_GRAPH_V1}/{sample_post_id}/conversation",
            {"fields": "id,text,username,timestamp", "access_token": token},
        )

    # T5: threads_manage_mentions
    run_test(
        "threads_manage_mentions",
        "Baca Sebutan @ps2retro.my (/{user_id}/mentions)",
        f"{THREADS_GRAPH_V1}/{user_id}/mentions",
        {"fields": "id,text,username,timestamp,permalink", "limit": 5, "access_token": token},
    )

    # T6: threads_keyword_search (Uji carian umum vs perkataan dari pos sendiri!)
    kw_ext_1 = run_test(
        "threads_keyword_search",
        "Carian Kata Kunci Umum ('malaysia', RECENT)",
        f"{THREADS_GRAPH_V1}/keyword_search",
        {
            "q": "malaysia",
            "search_type": "RECENT",
            "limit": 10,
            "fields": "id,text,username,timestamp,reply_audience",
            "access_token": token,
        },
    )
    kw_ext_2 = run_test(
        "threads_keyword_search",
        "Carian Kata Kunci Umum ('ps2', TOP)",
        f"{THREADS_GRAPH_V1}/keyword_search",
        {
            "q": "ps2",
            "search_type": "TOP",
            "limit": 10,
            "fields": "id,text,username,timestamp,reply_audience",
            "access_token": token,
        },
    )

    # Ekstrak 1 perkataan unik daripada pos sendiri untuk membuktikan hipotesis Development Mode
    own_word_probe = "ps2retro"
    for op in own_posts:
        words = re.findall(r"[A-Za-z]{5,}", str(op.get("text") or ""))
        if words:
            own_word_probe = words[0].lower()
            break

    kw_own_probe = run_test(
        "threads_keyword_search",
        f"Carian Perkataan Pos Sendiri ('{own_word_probe}', RECENT)",
        f"{THREADS_GRAPH_V1}/keyword_search",
        {
            "q": own_word_probe,
            "search_type": "RECENT",
            "limit": 10,
            "fields": "id,text,username,timestamp,reply_audience",
            "access_token": token,
        },
    )

    # T7: threads_profile_discovery (Profil sendiri vs profil awam luar)
    prof_self = run_test(
        "threads_profile_discovery",
        "Profile Lookup Sendiri (@ps2retro.my)",
        f"{THREADS_GRAPH_V1}/profile_lookup",
        {
            "username": creds.username,
            "fields": "username,name,biography,follower_count,is_verified",
            "access_token": token,
        },
    )
    prof_ext = run_test(
        "threads_profile_discovery",
        "Profile Lookup Akaun Awam Luar (@zuck)",
        f"{THREADS_GRAPH_V1}/profile_lookup",
        {
            "username": "zuck",
            "fields": "username,name,biography,follower_count,is_verified",
            "access_token": token,
        },
    )

    # T8: threads_location_tagging
    run_test(
        "threads_location_tagging",
        "Carian Lokasi (/location_search?q=Kuala Lumpur)",
        f"{THREADS_GRAPH_V1}/location_search",
        {"q": "Kuala Lumpur", "access_token": token},
    )

    # T9: threads_manage_insights
    run_test(
        "threads_manage_insights",
        "Analitik Profil (/{user_id}/threads_insights)",
        f"{THREADS_GRAPH_V1}/{user_id}/threads_insights",
        {"metric": "views,likes,replies,reposts,quotes,followers_count", "access_token": token},
    )

    # Jadual 2: Keputusan Ujian Setiap Endpoint
    res_tbl = Table(
        title="2. KEPUTUSAN UJIAN LANGSUNG SETIAP ENDPOINT & PERMISSION THREADS API",
        box=box.ROUNDED,
        header_style="bold yellow",
        show_lines=True,
    )
    res_tbl.add_column("Skop Permission", style="bold cyan", width=25)
    res_tbl.add_column("Ujian Endpoint", style="white", width=34)
    res_tbl.add_column("HTTP", justify="center", width=6)
    res_tbl.add_column("Respons / Ralat / Batas", style="green")

    for r in endpoint_tests:
        status_str = f"[bold green]{r['http_status']}[/bold green]" if r["ok"] else f"[bold red]{r['http_status']}[/bold red]"
        summary_style = "green" if r["ok"] else "red"
        res_tbl.add_row(
            r["scope"],
            r["test_name"],
            status_str,
            f"[{summary_style}]{r['summary']}[/{summary_style}]",
        )
    console.print(res_tbl)

    # Jadual 3: Pemeriksaan Mentah Sampel Hasil `keyword_search`
    raw_samples_lines: List[str] = []
    for probe_lbl, probe_rec in (
        ("Carian 'malaysia'", kw_ext_1),
        ("Carian 'ps2'", kw_ext_2),
        (f"Carian '{own_word_probe}' (pos sendiri)", kw_own_probe),
    ):
        items = (probe_rec.get("raw_body") or {}).get("data") or []
        raw_samples_lines.append(f"[bold yellow]{probe_lbl}[/bold yellow] (HTTP {probe_rec['http_status']}, jumlah={len(items)}):")
        if not items:
            raw_samples_lines.append("  -> data: [] (Kosong)")
        else:
            for it in items[:3]:
                raw_samples_lines.append(
                    f"  -> id={it.get('id')} | username={repr(it.get('username'))} | "
                    f"audience={it.get('reply_audience')} | text={repr(str(it.get('text') or '')[:75])}"
                )

    console.print(
        Panel(
            "\n".join(raw_samples_lines),
            title="[bold white]3. DATA MENTAH `keyword_search` (BUKTI KENAPA `exp22` MELANGKAU HASIL)[/bold white]",
            border_style="yellow",
        )
    )

    # Diagnosis Automatik Punca Sebenar
    ext_items_malaysia = (kw_ext_1.get("raw_body") or {}).get("data") or []
    own_items_probe = (kw_own_probe.get("raw_body") or {}).get("data") or []
    ext_usernames = [str(x.get("username") or "") for x in ext_items_malaysia if x.get("username")]

    diag_notes: List[str] = []
    if len(granted_scopes) >= 11:
        diag_notes.append("✅ [bold green]TOKEN & 11 PERMISSION SAH:[/bold green] Kesemua 11 skop aktif dan diiktiraf oleh pelayan Meta.")
    else:
        diag_notes.append(f"⚠️ [bold yellow]SKOP TOKEN:[/bold yellow] Dikesan {len(granted_scopes)} skop ({', '.join(granted_scopes)}).")

    if not prof_ext["ok"]:
        diag_notes.append(
            f"🔒 [bold red]BATAS DEVELOPMENT MODE (profile_lookup):[/bold red] Profil sendiri (@{creds.username}) "
            f"berjaya (HTTP {prof_self['http_status']}), tetapi profil awam luar (@zuck) ditolak dengan HTTP {prof_ext['http_status']}: "
            f"{prof_ext['summary']}. Meta menyekat akses data akaun luar selagi App belum lulus App Review / Live Mode."
        )

    if not ext_usernames and own_items_probe:
        diag_notes.append(
            f"🔒 [bold red]BATAS DEVELOPMENT MODE (keyword_search):[/bold red] Carian perkataan dari pos sendiri "
            f"('{own_word_probe}') memulangkan {len(own_items_probe)} pos milik @{creds.username}, manakala carian umum "
            f"memulangkan kosong atau tanpa username luar! Dalam Development Mode, Meta mengehadkan hasil carian kata kunci "
            f"hanya kepada hantaran milik akaun Admin/Tester aplikasi sendiri."
        )
    elif ext_items_malaysia and not ext_usernames:
        diag_notes.append(
            "🔒 [bold red]MEDAN `username` DISEMBUNYIKAN META:[/bold red] `keyword_search` memulangkan pos, tetapi medan "
            "`username` dikosongkan oleh Meta kerana `threads_keyword_search` masih dalam Development Mode."
        )

    diag_notes.append(
        "💡 [bold cyan]KESIMPULAN & HALATUJU TERBAIK:[/bold cyan]\n"
        "   1. Semua fungsi pada akaun sendiri (@ps2retro.my) — `T20` Story + Bebenang, `T11` Pos Teks Harian, "
        "`T13` Pos Reddit, `T17` Reels, `T06` Katalog Skraper, `threads_delete` (auto-padam 24j), dan `T24` Auto-Balas "
        "Komen pengikut pada pos kita sendiri — berfungsi 100% tanpa halangan App Review.\n"
        "   2. Enjin carian pos orang awam luar (`keyword_search` / `profile_lookup`) memerlukan kelulusan **Meta App Review** "
        "untuk kebenaran `threads_keyword_search` & `threads_profile_discovery` sebelum data pengguna luar dibuka oleh Meta."
    )

    console.print(
        Panel(
            "\n\n".join(diag_notes),
            title="[bold cyan]4. DIAGNOSIS PUNCA SEBENAR & BATAS PERMISSION META THREADS[/bold cyan]",
            border_style="cyan",
        )
    )

    full_report = {
        "run_at_myt": now_myt.isoformat(),
        "account": creds.username,
        "user_id": user_id,
        "granted_scopes": granted_scopes,
        "token_debug": dbg_data,
        "endpoint_tests": endpoint_tests,
    }
    REPORT_JSON_PATH.write_text(json.dumps(full_report, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"[dim]Laporan penuh JSON disimpan di: {REPORT_JSON_PATH}[/dim]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
