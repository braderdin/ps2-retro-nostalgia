#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - AUDIT ENDPOINTS & SKOP THREADS GRAPH API (EXP_T1)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/exp/exp_T1_threads_api_endpoints_audit.py
#
# FUNGSI UTAMA:
# 1. Memuatkan token aktif Threads (@ps2retro.my) melalui T02_threads_config_loader.py
#    dan menyemak rekod kekal Redis daripada T01_threads_token_auto_refresher.py.
# 2. Menguji semua endpoint bacaan & penemuan merentasi 11 skop token:
#    - threads_basic (/me, /{user_id}/threads)
#    - threads_content_publish & threads_manage_replies (/{user_id}/threads_publishing_limit)
#    - threads_read_replies (/{media_id}/replies & /{media_id}/conversation)
#    - threads_manage_mentions (/{user_id}/mentions)
#    - threads_manage_insights (/{user_id}/threads_insights & /{media_id}/insights)
#    - threads_keyword_search (/keyword_search TOP & RECENT — kritikal untuk T22)
#    - threads_profile_discovery (/profile_lookup — kritikal untuk T22)
#    - threads_location_tagging (/location_search)
# 3. Memaparkan hasil terperinci bergaya Rich di terminal + menyimpan laporan JSON.
# ==============================================================================

from __future__ import annotations

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika dijalankan terus dengan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parents[2]
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

from datetime import datetime, timedelta, timezone
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

THREADS_DIR = _THIS_FILE.parents[1]
ENGINE_01_DIR = _PROJECT_ROOT / "live-engine-01"
TEMP_AUDIT_DIR = _PROJECT_ROOT / "temp" / "t22_threads"

for _p in (_PROJECT_ROOT, THREADS_DIR, ENGINE_01_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import T01_threads_token_auto_refresher as t01_refresher
import T02_threads_config_loader as t02_loader

MYT = timezone(timedelta(hours=8))
GRAPH_V1 = "https://graph.threads.net/v1.0"
console = Console()


def _ts_myt() -> str:
    return datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def _call_threads_get(
    endpoint: str,
    access_token: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> Tuple[bool, int, float, Any]:
    """Menjalankan panggilan GET ke Threads Graph API v1.0 dan mengukur masa tindak balas."""
    url = f"{GRAPH_V1}/{endpoint.lstrip('/')}"
    query: Dict[str, Any] = {"access_token": access_token}
    if params:
        query.update(params)

    t0 = time.perf_counter()
    try:
        resp = requests.get(url, params=query, timeout=timeout)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        try:
            payload = resp.json() if resp.text else {}
        except Exception:
            payload = {"raw_text": resp.text[:400]}
        ok = (resp.status_code == 200) and not (isinstance(payload, dict) and "error" in payload)
        return ok, resp.status_code, elapsed_ms, payload
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return False, 0, elapsed_ms, {"network_error": str(exc)}


def _extract_error_summary(payload: Any) -> str:
    if not isinstance(payload, dict):
        return str(payload)[:140]
    err = payload.get("error")
    if isinstance(err, dict):
        code = err.get("code", "")
        sub = err.get("error_subcode", "")
        msg = err.get("message", "")
        sub_tag = f" (sub={sub})" if sub else ""
        return f"[Code {code}{sub_tag}] {msg}"[:150]
    return json.dumps(payload, ensure_ascii=False)[:150]


def run_full_threads_api_audit() -> Dict[str, Any]:
    t_all_start = time.perf_counter()
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: AUDIT LENGKAP ENDPOINTS THREADS GRAPH API (EXP_T1)[/bold cyan]\n"
            f"[dim]Masa Semakan: {_ts_myt()} | Integrasi T01 + T02 -> T22 & T24[/dim]",
            border_style="bright_blue",
            box=box.DOUBLE,
        )
    )

    # 1. Muatkan kredensial dari T02 & semak status simpanan kekal T01 Redis
    creds = t02_loader.load_threads_credentials(sync_gh_secret=False)
    redis_rec = t01_refresher.read_newest_record_from_redis()

    cred_tbl = Table(
        title="1. STATUS KREDENSIAL & REKOD REDIS (T01 + T02)",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    cred_tbl.add_column("Parameter", style="bold white", width=28)
    cred_tbl.add_column("Nilai / Status", style="green")
    cred_tbl.add_row("Akaun Rasmi", f"@{creds.username} (User ID: {creds.user_id})")
    cred_tbl.add_row("App ID", creds.app_id or "<TIADA>")
    cred_tbl.add_row("Sumber Token Aktif", creds.source)
    cred_tbl.add_row("Token (Bertopeng)", t02_loader.mask_secret(creds.access_token))
    if isinstance(redis_rec, dict):
        cred_tbl.add_row("T01 Redis Tarikh Refresh", str(redis_rec.get("refreshed_at_myt", "-")))
        cred_tbl.add_row("T01 Redis Anggaran Luput", str(redis_rec.get("expires_at_myt", "-")))
    else:
        cred_tbl.add_row("T01 Redis Rekod Kekal", "[yellow]Belum ada dalam Redis (ambil dari .env.local)[/yellow]")
    console.print(cred_tbl)

    token = creds.access_token
    uid = creds.user_id
    audit_results: List[Dict[str, Any]] = []
    raw_samples: Dict[str, Any] = {}

    def record_test(
        code_id: str,
        scope_name: str,
        endpoint_label: str,
        engine_target: str,
        ok: bool,
        http_status: int,
        ms: float,
        summary: str,
        sample_data: Any = None,
    ) -> None:
        audit_results.append(
            {
                "id": code_id,
                "scope": scope_name,
                "endpoint": endpoint_label,
                "engine_target": engine_target,
                "ok": ok,
                "http_status": http_status,
                "latency_ms": ms,
                "summary": summary,
            }
        )
        if sample_data is not None:
            raw_samples[code_id] = sample_data

    # --------------------------------------------------------------------------
    # UJIAN 01: threads_basic -> GET /me
    # --------------------------------------------------------------------------
    ok_01, st_01, ms_01, data_01 = _call_threads_get(
        "me",
        token,
        {"fields": "id,username,name,threads_profile_picture_url,threads_biography,is_verified"},
    )
    if ok_01 and isinstance(data_01, dict):
        bio_snip = str(data_01.get("threads_biography") or "").replace("\n", " ")[:45]
        sum_01 = f"@{data_01.get('username')} | Name='{data_01.get('name')}' | Verified={data_01.get('is_verified')} | Bio='{bio_snip}'"
    else:
        sum_01 = _extract_error_summary(data_01)
    record_test("EP01", "threads_basic", "GET /v1.0/me", "T01 / T02 / T22 / T24", ok_01, st_01, ms_01, sum_01, data_01)

    # --------------------------------------------------------------------------
    # UJIAN 02: threads_content_publish & threads_manage_replies -> Publishing Limit
    # --------------------------------------------------------------------------
    ok_02, st_02, ms_02, data_02 = _call_threads_get(
        f"{uid}/threads_publishing_limit",
        token,
        {"fields": "quota_usage,config,reply_quota_usage,reply_config"},
    )
    if ok_02 and isinstance(data_02, dict):
        rows_02 = data_02.get("data") or []
        q_item = rows_02[0] if rows_02 and isinstance(rows_02[0], dict) else data_02
        p_used = q_item.get("quota_usage", "?")
        p_total = (q_item.get("config") or {}).get("quota_total", "?")
        r_used = q_item.get("reply_quota_usage", "?")
        r_total = (q_item.get("reply_config") or {}).get("reply_quota_total", "?")
        sum_02 = f"Kuota Pos: {p_used}/{p_total} | Kuota Reply (T24): {r_used}/{r_total}"
    else:
        sum_02 = _extract_error_summary(data_02)
    record_test(
        "EP02",
        "threads_content_publish + threads_manage_replies",
        "GET /{user_id}/threads_publishing_limit",
        "T24 (Had Balasan Harian)",
        ok_02,
        st_02,
        ms_02,
        sum_02,
        data_02,
    )

    # --------------------------------------------------------------------------
    # UJIAN 03: threads_basic -> GET /{user_id}/threads (Senarai pos akaun sendiri)
    # --------------------------------------------------------------------------
    ok_03, st_03, ms_03, data_03 = _call_threads_get(
        f"{uid}/threads",
        token,
        {
            "fields": "id,media_product_type,media_type,media_url,permalink,username,text,timestamp,shortcode,has_replies,is_quote_post",
            "limit": 5,
        },
    )
    latest_media_id: Optional[str] = None
    own_posts_list: List[Dict[str, Any]] = []
    if ok_03 and isinstance(data_03, dict):
        own_posts_list = [x for x in (data_03.get("data") or []) if isinstance(x, dict)]
        if own_posts_list:
            latest_media_id = str(own_posts_list[0].get("id") or "")
            first_txt = str(own_posts_list[0].get("text") or "").replace("\n", " ")[:48]
            sum_03 = f"{len(own_posts_list)} pos ditemui | Terbaru ID={latest_media_id} ('{first_txt}...')"
        else:
            sum_03 = "0 pos ditemui pada akaun sendiri"
    else:
        sum_03 = _extract_error_summary(data_03)
    record_test("EP03", "threads_basic", "GET /{user_id}/threads", "T24 (Konteks Pos Sendiri)", ok_03, st_03, ms_03, sum_03, data_03)

    # --------------------------------------------------------------------------
    # UJIAN 04: threads_read_replies -> GET /{media_id}/replies & /conversation
    # --------------------------------------------------------------------------
    if latest_media_id:
        ok_04, st_04, ms_04, data_04 = _call_threads_get(
            f"{latest_media_id}/replies",
            token,
            {"fields": "id,text,username,permalink,timestamp,media_type,has_replies,hide_status", "limit": 5},
        )
        if ok_04 and isinstance(data_04, dict):
            rep_rows = data_04.get("data") or []
            sum_04 = f"{len(rep_rows)} balasan dibaca pada pos {latest_media_id}"
        else:
            sum_04 = _extract_error_summary(data_04)
    else:
        ok_04, st_04, ms_04, data_04 = False, 0, 0.0, {"note": "Tiada media_id pos sendiri untuk diuji"}
        sum_04 = "Dilangkau (tiada pos sendiri ditemui)"
    record_test("EP04", "threads_read_replies", "GET /{media_id}/replies", "T22 & T24 (Audit Komen)", ok_04, st_04, ms_04, sum_04, data_04)

    # --------------------------------------------------------------------------
    # UJIAN 05: threads_manage_mentions -> GET /{user_id}/mentions
    # --------------------------------------------------------------------------
    ok_05, st_05, ms_05, data_05 = _call_threads_get(
        f"{uid}/mentions",
        token,
        {"fields": "id,text,username,permalink,timestamp,media_type,media_url", "limit": 5},
    )
    if ok_05 and isinstance(data_05, dict):
        men_rows = data_05.get("data") or []
        sum_05 = f"{len(men_rows)} sebutan (@{creds.username}) ditemui"
    else:
        sum_05 = _extract_error_summary(data_05)
    record_test("EP05", "threads_manage_mentions", "GET /{user_id}/mentions", "T22 & T24 (Tarik Peminat)", ok_05, st_05, ms_05, sum_05, data_05)

    # --------------------------------------------------------------------------
    # UJIAN 06: threads_manage_insights -> GET /{user_id}/threads_insights
    # --------------------------------------------------------------------------
    ok_06, st_06, ms_06, data_06 = _call_threads_get(
        f"{uid}/threads_insights",
        token,
        {"metric": "views,likes,replies,reposts,quotes,followers_count"},
    )
    if ok_06 and isinstance(data_06, dict):
        ins_items = data_06.get("data") or []
        metric_pairs = []
        for m_obj in ins_items:
            if not isinstance(m_obj, dict):
                continue
            m_name = m_obj.get("name", "")
            val = (m_obj.get("total_value") or {}).get("value")
            if val is None and isinstance(m_obj.get("values"), list) and m_obj["values"]:
                val = m_obj["values"][-1].get("value")
            metric_pairs.append(f"{m_name}={val}")
        sum_06 = ", ".join(metric_pairs) if metric_pairs else "Berjaya (tiada data metrik lagi)"
    else:
        sum_06 = _extract_error_summary(data_06)
    record_test("EP06", "threads_manage_insights", "GET /{user_id}/threads_insights", "Analitik Pertumbuhan", ok_06, st_06, ms_06, sum_06, data_06)

    # --------------------------------------------------------------------------
    # UJIAN 07A: threads_keyword_search (TOP) -> GET /keyword_search?q=PS2
    # --------------------------------------------------------------------------
    ok_07a, st_07a, ms_07a, data_07a = _call_threads_get(
        "keyword_search",
        token,
        {
            "q": "PS2",
            "search_type": "TOP",
            "fields": "id,text,media_type,media_url,permalink,timestamp,username,has_replies,is_quote_post",
            "limit": 5,
        },
    )
    discovered_kw_posts: List[Dict[str, Any]] = []
    if ok_07a and isinstance(data_07a, dict):
        discovered_kw_posts = [x for x in (data_07a.get("data") or []) if isinstance(x, dict)]
        sum_07a = f"LULUS! {len(discovered_kw_posts)} pos ditemui untuk q='PS2' (search_type=TOP)"
    else:
        sum_07a = _extract_error_summary(data_07a)
    record_test(
        "EP07A",
        "threads_keyword_search",
        "GET /v1.0/keyword_search (TOP)",
        "T22 (API Scout Utama)",
        ok_07a,
        st_07a,
        ms_07a,
        sum_07a,
        data_07a,
    )

    # --------------------------------------------------------------------------
    # UJIAN 07B: threads_keyword_search (RECENT) -> GET /keyword_search?q=PlayStation 2
    # --------------------------------------------------------------------------
    ok_07b, st_07b, ms_07b, data_07b = _call_threads_get(
        "keyword_search",
        token,
        {
            "q": "PlayStation 2",
            "search_type": "RECENT",
            "fields": "id,text,media_type,media_url,permalink,timestamp,username",
            "limit": 5,
        },
    )
    if ok_07b and isinstance(data_07b, dict):
        rec_kw_posts = [x for x in (data_07b.get("data") or []) if isinstance(x, dict)]
        if not discovered_kw_posts:
            discovered_kw_posts = rec_kw_posts
        sum_07b = f"LULUS! {len(rec_kw_posts)} pos terkini ditemui untuk q='PlayStation 2' (RECENT)"
    else:
        sum_07b = _extract_error_summary(data_07b)
    record_test(
        "EP07B",
        "threads_keyword_search",
        "GET /v1.0/keyword_search (RECENT)",
        "T22 (API Scout Terkini)",
        ok_07b,
        st_07b,
        ms_07b,
        sum_07b,
        data_07b,
    )

    # --------------------------------------------------------------------------
    # UJIAN 08: threads_profile_discovery -> GET /profile_lookup
    # --------------------------------------------------------------------------
    target_lookup_user = "playstation"
    for kp in discovered_kw_posts:
        cand_u = str(kp.get("username") or "").strip().lstrip("@")
        if cand_u and cand_u.lower() != creds.username.lower():
            target_lookup_user = cand_u
            break

    ok_08, st_08, ms_08, data_08 = _call_threads_get(
        "profile_lookup",
        token,
        {
            "username": target_lookup_user,
            "fields": "username,name,profile_picture_url,biography,follower_count,is_verified",
        },
    )
    if ok_08 and isinstance(data_08, dict):
        f_cnt = data_08.get("follower_count", "?")
        bio_u = str(data_08.get("biography") or "").replace("\n", " ")[:40]
        sum_08 = f"LULUS! @{data_08.get('username')} | Followers={f_cnt} | Bio='{bio_u}'"
    else:
        sum_08 = _extract_error_summary(data_08)
    record_test(
        "EP08",
        "threads_profile_discovery",
        f"GET /v1.0/profile_lookup (@{target_lookup_user})",
        "T22 (Audit Profil Sebelum Follow)",
        ok_08,
        st_08,
        ms_08,
        sum_08,
        data_08,
    )

    # --------------------------------------------------------------------------
    # UJIAN 09: threads_location_tagging -> GET /location_search
    # --------------------------------------------------------------------------
    ok_09, st_09, ms_09, data_09 = _call_threads_get(
        "location_search",
        token,
        {"q": "Kuala Lumpur", "fields": "id,name,address,city,country"},
    )
    if ok_09 and isinstance(data_09, dict):
        loc_rows = data_09.get("data") or []
        first_loc = loc_rows[0].get("name") if loc_rows and isinstance(loc_rows[0], dict) else "-"
        sum_09 = f"{len(loc_rows)} lokasi ditemui (cth: '{first_loc}')"
    else:
        sum_09 = _extract_error_summary(data_09)
    record_test(
        "EP09",
        "threads_location_tagging",
        "GET /v1.0/location_search",
        "Geo-Tagging Malaysia",
        ok_09,
        st_09,
        ms_09,
        sum_09,
        data_09,
    )

    # ==========================================================================
    # PAPARAN JADUAL RICH KEPUTUSAN AUDIT ENDPOINTS
    # ==========================================================================
    res_tbl = Table(
        title="2. KEPUTUSAN UJIAN SEMUA ENDPOINTS THREADS GRAPH API v1.0",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )
    res_tbl.add_column("ID", style="bold white", width=6)
    res_tbl.add_column("Skop Token", style="cyan", width=26)
    res_tbl.add_column("Endpoint Diuji", style="white", width=32)
    res_tbl.add_column("Status", width=11)
    res_tbl.add_column("Masa", justify="right", width=9)
    res_tbl.add_column("Kegunaan Enjin", style="yellow", width=22)
    res_tbl.add_column("Hasil / Butiran", style="white")

    passed_count = 0
    for r in audit_results:
        if r["ok"]:
            passed_count += 1
            st_badge = f"[bold green]OK ({r['http_status']})[/bold green]"
        else:
            st_badge = f"[bold red]GAGAL ({r['http_status']})[/bold red]"
        res_tbl.add_row(
            r["id"],
            r["scope"],
            r["endpoint"],
            st_badge,
            f"{r['latency_ms']}ms",
            r["engine_target"],
            r["summary"],
        )
    console.print(res_tbl)

    # Papar sampel hasil carian keyword_search jika berjaya (untuk semakan integrasi T22)
    if discovered_kw_posts:
        kw_tbl = Table(
            title="3. SAMPEL HASIL TERUS DARI API `keyword_search` (UNTUK INTEGRASI T22)",
            box=box.ROUNDED,
            header_style="bold green",
            show_lines=True,
        )
        kw_tbl.add_column("Username", style="bold cyan", width=20)
        kw_tbl.add_column("Jenis", style="yellow", width=12)
        kw_tbl.add_column("Permalink", style="blue", width=38)
        kw_tbl.add_column("Teks Hantaran", style="white")

        for item in discovered_kw_posts[:5]:
            kw_tbl.add_row(
                f"@{item.get('username', '-')}",
                str(item.get("media_type", "-")),
                str(item.get("permalink", "-")),
                str(item.get("text") or "").replace("\n", " ")[:95],
            )
        console.print(kw_tbl)

    # Simpan laporan JSON penuh ke temp/t22_threads/
    TEMP_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = TEMP_AUDIT_DIR / "exp_T1_threads_api_audit_report.json"
    full_report = {
        "audited_at_myt": _ts_myt(),
        "account": {"username": creds.username, "user_id": uid, "app_id": creds.app_id},
        "passed": passed_count,
        "total_endpoints": len(audit_results),
        "elapsed_sec": round(time.perf_counter() - t_all_start, 2),
        "results": audit_results,
        "raw_samples": raw_samples,
    }
    report_path.write_text(json.dumps(full_report, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        Panel.fit(
            f"[bold green]SELESAI AUDIT EXP_T1:[/bold green] {passed_count}/{len(audit_results)} endpoint berjaya "
            f"(dalam {full_report['elapsed_sec']}s)\n"
            f"[dim]Laporan JSON penuh disimpan di: {report_path}[/dim]\n"
            "[yellow]Nota Penting: Like & Follow tiada dalam Graph API rasmi, jadi gabungan terbaik ialah "
            "API (`keyword_search` + `profile_lookup`) -> Penapis AI/VLM -> Camoufox Stealth (`Like` & `Follow`).[/yellow]",
            border_style="green",
        )
    )
    return full_report


if __name__ == "__main__":
    run_full_threads_api_audit()
