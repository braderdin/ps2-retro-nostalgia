#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - BENCHMARK LLM QWEN3.5-4B 6 MOOD PRESETS (EXP_T2)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/exp/exp_T2_qwen35_llm_mood_benchmark.py
#
# FUNGSI UTAMA:
# 1. Mengimport terus `get_mini_llm_engine`, `MOOD_PRESETS`, dan `parse_clean_json_payload`
#    daripada `core_mini_engine/F02_hf_qwen35_llm_engine.py`.
# 2. Menguji kesemua 6 tetapan suhu/Mood (`M1_JSON_METADATA` hingga `M6_KREATIF_INSPIRASI`):
#    - Ujian A: Mod `no_thinking` (`enable_thinking=False`, `max_tokens=1500` [1000-2000]).
#    - Ujian B: Mod `thinking` (`enable_thinking=True`, `max_tokens=4000` [3000-5000]).
# 3. Memaparkan log kemajuan dengan timestamp MYT & masa siap per panggilan serta
#    jadual perbandingan Rich terperinci + menyimpan laporan JSON penuh.
# ==============================================================================

from __future__ import annotations

import os
import sys
from pathlib import Path

# Auto-aktifkan venv projek jika dijalankan dengan python3 global
_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parents[2]
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

import argparse
from datetime import datetime, timedelta, timezone
import json
import time
from typing import Any, Dict, List, Optional

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core_mini_engine.F02_hf_qwen35_llm_engine import (
    DEFAULT_N_CTX,
    LLM_API_ENDPOINT,
    LLM_MODEL_FILENAME,
    MOOD_PRESETS,
    get_mini_llm_engine,
    parse_clean_json_payload,
)

MYT = timezone(timedelta(hours=8))
TEMP_DIR = _PROJECT_ROOT / "temp" / "t22_threads"
console = Console()


def _ts_myt() -> str:
    return datetime.now(tz=MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def _fmt_elapsed(sec: float) -> str:
    if sec < 60.0:
        return f"{sec:.2f}s"
    mins = int(sec // 60)
    rem = sec - (mins * 60)
    return f"{mins}m {rem:.1f}s"


def log_step(msg: str, elapsed_sec: Optional[float] = None) -> None:
    dur_tag = f" [bold green](siap dalam {_fmt_elapsed(elapsed_sec)})[/bold green]" if elapsed_sec is not None else ""
    console.print(f"[dim][{_ts_myt()}][/dim] [bold cyan]EXP-T2-LLM[/bold cyan] {msg}{dur_tag}")


MOOD_TEST_ANGLES: Dict[str, Tuple[str, str]] = {
    "M1_JSON_METADATA": (
        "TIER_1_MELAYU",
        "Kenangan main PlayStation 2 di kedai game dan zaman persekolahan awal tahun 2000-an di Malaysia",
    ),
    "M2_ANALISIS_TEPAT": (
        "TIER_2_MALAYSIA",
        "Perkakasan retro PS2 Fat/Slim, OPL, FMCB, dan peminat konsol klasik di Kuala Lumpur serta Selangor",
    ),
    "M3_FAKTA_KETAT": (
        "TIER_4_INTERNATIONAL",
        "PlayStation 2 classic library, PCSX2 emulation, CRT display setups and original memory cards",
    ),
    "M4_ULASAN_SEIMBANG": (
        "TIER_3_INDONESIA",
        "Nostalgia rental PS2 legendaris, game Winning Eleven, GTA San Andreas dan konsol jadul di Indonesia",
    ),
    "M5_SEMBANG_KOMUNITI": (
        "TIER_1_MELAYU",
        "Sembang santai hujung minggu tentang game PS2 paling susah tamat dan memori bersama kawan rapat",
    ),
    "M6_KREATIF_INSPIRASI": (
        "TIER_2_MALAYSIA",
        "Suasana malam hujan dengan bunyi startup PS2 ikonik, TV kotak CRT dan sudut retro gaming di rumah",
    ),
}


def run_llm_mood_benchmark(
    *,
    no_think_tokens: int = 700,
    think_tokens: int = 5000,
    skip_thinking_phase: bool = False,
) -> Dict[str, Any]:
    t_bench_start = time.perf_counter()
    llm = get_mini_llm_engine()
    summary_cfg = llm.get_settings_summary()

    console.print(
        Panel.fit(
            f"[bold cyan]PS2-RETRO-NOSTALGIA :: BENCHMARK 6 MOOD LLM {LLM_MODEL_FILENAME} (EXP_T2)[/bold cyan]\n"
            f"[dim]Masa Mula: {_ts_myt()} | Space: {llm.space_id} | Endpoint: {LLM_API_ENDPOINT} | n_ctx={DEFAULT_N_CTX}[/dim]",
            border_style="bright_blue",
            box=box.DOUBLE,
        )
    )

    if not summary_cfg.get("hf_token_configured"):
        console.print("[bold red][GAGAL] HF_TOKEN tidak ditemui dalam persekitaran (.env.local).[/bold red]")
        return {"ok": False, "error": "HF_TOKEN tidak dikonfigurasi."}

    # Papar jadual konfigurasi 6 Mood Presets daripada F02
    cfg_tbl = Table(
        title="1. KONFIGURASI 6 TETAPAN MOOD & SUHU (F02_hf_qwen35_llm_engine.py)",
        box=box.ROUNDED,
        header_style="bold cyan",
        show_lines=True,
    )
    cfg_tbl.add_column("Kod Mood", style="bold white", width=22)
    cfg_tbl.add_column("Label Preset", style="cyan", width=44)
    cfg_tbl.add_column("Temp", justify="right", width=7)
    cfg_tbl.add_column("Top-P", justify="right", width=7)
    cfg_tbl.add_column("Top-K", justify="right", width=7)
    cfg_tbl.add_column("Repeat Pen.", justify="right", width=12)

    for m_code, m_cfg in MOOD_PRESETS.items():
        cfg_tbl.add_row(
            m_code,
            str(m_cfg["label"]),
            f"{m_cfg['temperature']:.2f}",
            f"{m_cfg['top_p']:.2f}",
            str(m_cfg["top_k"]),
            f"{m_cfg['repeat_penalty']:.2f}",
        )
    console.print(cfg_tbl)

    system_prompt = (
        "Anda ialah penyelidik carian sosial media Malaysia yang kreatif.\n"
        "Tugas anda ialah menjana TEPAT 4 frasa carian baharu (setiap frasa 2 hingga 3 patah perkataan berjarak) "
        "yang sering ditulis pengguna sebenar di Threads mengikut tema diberikan.\n"
        "PERATURAN WAJIB:\n"
        "1. Setiap frasa MESTI 2 hingga 3 patah perkataan berjarak (space).\n"
        "2. Tanpa simbol #, tanpa garis bawah (_), dan tanpa tanda baca.\n"
        "3. Jawab HANYA tatasusunan JSON sah tanpa teks lain:\n"
        '["frasa satu dua", "frasa tiga empat", "frasa lima enam", "frasa tujuh lapan"]'
    )

    no_think_results: List[Dict[str, Any]] = []
    think_results: List[Dict[str, Any]] = []

    # ==========================================================================
    # FASA 1: UJIAN SEMUA 6 MOOD DALAM MOD `no_thinking` (1000 - 2000 TOKEN)
    # ==========================================================================
    log_step(
        f"[bold yellow]MEMULAKAN FASA 1: Mod `no_thinking` (max_tokens={no_think_tokens}) merentasi 6 Mood...[/bold yellow]"
    )
    for idx, (mood_code, preset) in enumerate(MOOD_PRESETS.items(), start=1):
        tier_name, angle_desc = MOOD_TEST_ANGLES.get(
            mood_code,
            ("TIER_1_MELAYU", "Nostalgia permainan PlayStation 2 klasik"),
        )
        user_prompt = (
            f"Sasaran Komuniti: {tier_name}\n"
            f"Sudut Tema: {angle_desc}\n"
            "Jana 4 frasa carian Threads baharu dalam format tatasusunan JSON."
        )

        log_step(f"Fasa 1 [{idx}/6] Memanggil {mood_code} (temp={preset['temperature']}, no_thinking=True, max_tokens={no_think_tokens})...")
        t_call = time.perf_counter()
        res = llm.generate_stateless(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            mood_code=mood_code,
            n_ctx=DEFAULT_N_CTX,
            max_tokens=no_think_tokens,
            no_thinking=True,
            json_mode=False,
            task_tag=f"EXP_T2_NOTHINK_{mood_code}",
        )
        wall_sec = round(time.perf_counter() - t_call, 2)

        json_valid = False
        keywords_out: List[str] = []
        parse_err = ""
        if res.get("ok"):
            try:
                parsed = parse_clean_json_payload(str(res.get("text") or ""))
                if isinstance(parsed, list):
                    keywords_out = [str(x).strip() for x in parsed if str(x).strip()]
                    json_valid = len(keywords_out) > 0
                elif isinstance(parsed, dict):
                    arr = parsed.get("keywords") or list(parsed.values())
                    if isinstance(arr, list):
                        keywords_out = [str(x).strip() for x in arr if str(x).strip()]
                        json_valid = len(keywords_out) > 0
            except Exception as exc:
                parse_err = str(exc)[:90]

        comp_tok = int(res.get("completion_tokens") or 0)
        prompt_tok = int(res.get("prompt_tokens") or 0)
        tok_per_sec = round(comp_tok / wall_sec, 1) if (wall_sec > 0 and comp_tok > 0) else 0.0

        row_rec = {
            "phase": "NO_THINKING",
            "mood_code": mood_code,
            "temperature": preset["temperature"],
            "max_tokens": no_think_tokens,
            "ok": bool(res.get("ok")),
            "json_valid": json_valid,
            "prompt_tokens": prompt_tok,
            "completion_tokens": comp_tok,
            "tok_per_sec": tok_per_sec,
            "thinking_chars": len(str(res.get("thinking_text") or "")),
            "elapsed_sec": wall_sec,
            "keywords": keywords_out,
            "raw_preview": str(res.get("text") or "")[:140],
            "error": res.get("error") or parse_err,
        }
        no_think_results.append(row_rec)

        status_lbl = (
            f"[green]OK | JSON={json_valid} | tok={comp_tok} ({tok_per_sec} tok/s) | kw={keywords_out}[/green]"
            if res.get("ok")
            else f"[red]GAGAL: {row_rec['error']}[/red]"
        )
        log_step(f"Fasa 1 [{idx}/6] {mood_code} -> {status_lbl}", elapsed_sec=wall_sec)

    # ==========================================================================
    # FASA 2: UJIAN SEMUA 6 MOOD DALAM MOD `thinking` (3000 - 5000 TOKEN)
    # ==========================================================================
    if not skip_thinking_phase:
        log_step(
            f"[bold yellow]MEMULAKAN FASA 2: Mod `thinking` (enable_thinking=True, max_tokens={think_tokens}) merentasi 6 Mood...[/bold yellow]"
        )
        for idx, (mood_code, preset) in enumerate(MOOD_PRESETS.items(), start=1):
            tier_name, angle_desc = MOOD_TEST_ANGLES.get(
                mood_code,
                ("TIER_1_MELAYU", "Nostalgia permainan PlayStation 2 klasik"),
            )
            user_prompt = (
                f"Sasaran Komuniti: {tier_name}\n"
                f"Sudut Tema: {angle_desc}\n"
                "Fikirkan konteks audiens tempatan secara ringkas, kemudian hasilkan TEPAT 4 frasa carian Threads baharu "
                "(2-3 patah perkataan berjarak) dalam format tatasusunan JSON sah."
            )

            log_step(f"Fasa 2 [{idx}/6] Memanggil {mood_code} (temp={preset['temperature']}, enable_thinking=True, max_tokens={think_tokens})...")
            t_call = time.perf_counter()
            res = llm.generate_stateless(
                user_prompt=user_prompt,
                system_prompt=system_prompt,
                mood_code=mood_code,
                n_ctx=DEFAULT_N_CTX,
                max_tokens=think_tokens,
                enable_thinking=True,
                json_mode=False,
                task_tag=f"EXP_T2_THINK_{mood_code}",
            )
            wall_sec = round(time.perf_counter() - t_call, 2)

            json_valid = False
            keywords_out = []
            parse_err = ""
            if res.get("ok"):
                try:
                    parsed = parse_clean_json_payload(str(res.get("text") or ""))
                    if isinstance(parsed, list):
                        keywords_out = [str(x).strip() for x in parsed if str(x).strip()]
                        json_valid = len(keywords_out) > 0
                    elif isinstance(parsed, dict):
                        arr = parsed.get("keywords") or list(parsed.values())
                        if isinstance(arr, list):
                            keywords_out = [str(x).strip() for x in arr if str(x).strip()]
                            json_valid = len(keywords_out) > 0
                except Exception as exc:
                    parse_err = str(exc)[:90]

            comp_tok = int(res.get("completion_tokens") or 0)
            prompt_tok = int(res.get("prompt_tokens") or 0)
            tok_per_sec = round(comp_tok / wall_sec, 1) if (wall_sec > 0 and comp_tok > 0) else 0.0
            think_len = len(str(res.get("thinking_text") or ""))

            row_rec = {
                "phase": "THINKING",
                "mood_code": mood_code,
                "temperature": preset["temperature"],
                "max_tokens": think_tokens,
                "ok": bool(res.get("ok")),
                "json_valid": json_valid,
                "prompt_tokens": prompt_tok,
                "completion_tokens": comp_tok,
                "tok_per_sec": tok_per_sec,
                "thinking_chars": think_len,
                "elapsed_sec": wall_sec,
                "keywords": keywords_out,
                "raw_preview": str(res.get("text") or "")[:140],
                "error": res.get("error") or parse_err,
            }
            think_results.append(row_rec)

            status_lbl = (
                f"[green]OK | JSON={json_valid} | think_chars={think_len} | tok={comp_tok} ({tok_per_sec} tok/s) | kw={keywords_out}[/green]"
                if res.get("ok")
                else f"[red]GAGAL: {row_rec['error']}[/red]"
            )
            log_step(f"Fasa 2 [{idx}/6] {mood_code} -> {status_lbl}", elapsed_sec=wall_sec)

    # ==========================================================================
    # PAPARAN JADUAL RICH HASIL BENCHMARK LENGKAP
    # ==========================================================================
    def _render_phase_table(title: str, rows: List[Dict[str, Any]], show_think_col: bool) -> None:
        if not rows:
            return
        tbl = Table(title=title, box=box.ROUNDED, header_style="bold magenta", show_lines=True)
        tbl.add_column("Mood Preset", style="bold white", width=21)
        tbl.add_column("Temp", justify="right", width=6)
        tbl.add_column("Status", width=11)
        tbl.add_column("JSON", width=7)
        tbl.add_column("Masa Siap", justify="right", style="bold green", width=10)
        tbl.add_column("Tokens (P/C)", justify="right", width=13)
        tbl.add_column("Kelajuan", justify="right", width=11)
        if show_think_col:
            tbl.add_column("Blok <think>", justify="right", width=12)
        tbl.add_column("Output Kata Kunci / Nota", style="cyan")

        for r in rows:
            st_b = "[bold green]BERJAYA[/bold green]" if r["ok"] else "[bold red]GAGAL[/bold red]"
            js_b = "[green]YA[/green]" if r["json_valid"] else "[yellow]TIDAK[/yellow]"
            out_txt = ", ".join(r["keywords"]) if r["keywords"] else (r["error"] or r["raw_preview"])
            cells = [
                r["mood_code"],
                f"{r['temperature']:.2f}",
                st_b,
                js_b,
                f"{r['elapsed_sec']:.2f}s",
                f"{r['prompt_tokens']}/{r['completion_tokens']}",
                f"{r['tok_per_sec']} t/s",
            ]
            if show_think_col:
                cells.append(f"{r['thinking_chars']} aks")
            cells.append(out_txt[:95])
            tbl.add_row(*cells)
        console.print(tbl)

    _render_phase_table(
        f"2. BENCHMARK FASA 1 :: MOD `no_thinking` (max_tokens={no_think_tokens})",
        no_think_results,
        show_think_col=False,
    )
    _render_phase_table(
        f"3. BENCHMARK FASA 2 :: MOD `thinking` (max_tokens={think_tokens})",
        think_results,
        show_think_col=True,
    )

    # Ringkasan Statistik Perbandingan
    nt_ok = [r for r in no_think_results if r["ok"]]
    th_ok = [r for r in think_results if r["ok"]]
    avg_nt_sec = round(sum(r["elapsed_sec"] for r in nt_ok) / len(nt_ok), 2) if nt_ok else 0.0
    avg_th_sec = round(sum(r["elapsed_sec"] for r in th_ok) / len(th_ok), 2) if th_ok else 0.0
    avg_nt_tps = round(sum(r["tok_per_sec"] for r in nt_ok) / len(nt_ok), 1) if nt_ok else 0.0
    avg_th_tps = round(sum(r["tok_per_sec"] for r in th_ok) / len(th_ok), 1) if th_ok else 0.0

    sum_tbl = Table(
        title="4. RUMUSAN PERBANDINGAN PRESTASI (`no_thinking` vs `thinking`)",
        box=box.ROUNDED,
        header_style="bold green",
        show_lines=True,
    )
    sum_tbl.add_column("Metrik Benchmark", style="bold white", width=34)
    sum_tbl.add_column(f"Mod no_thinking ({no_think_tokens} tok)", style="cyan", width=26)
    sum_tbl.add_column(f"Mod thinking ({think_tokens} tok)", style="yellow", width=26)

    sum_tbl.add_row("Panggilan Berjaya", f"{len(nt_ok)} / {len(no_think_results)}", f"{len(th_ok)} / {len(think_results)}")
    sum_tbl.add_row(
        "JSON Sah Terus",
        f"{sum(1 for r in no_think_results if r['json_valid'])} / {len(no_think_results)}",
        f"{sum(1 for r in think_results if r['json_valid'])} / {len(think_results)}",
    )
    sum_tbl.add_row("Purata Masa Siap / Panggilan", f"{avg_nt_sec:.2f}s", f"{avg_th_sec:.2f}s")
    sum_tbl.add_row("Purata Kelajuan Penjanaan", f"{avg_nt_tps:.1f} tok/s", f"{avg_th_tps:.1f} tok/s")
    console.print(sum_tbl)

    total_elapsed = round(time.perf_counter() - t_bench_start, 2)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    report_file = TEMP_DIR / "exp_T2_qwen35_llm_benchmark_report.json"
    full_report = {
        "ok": True,
        "benchmarked_at_myt": _ts_myt(),
        "model": LLM_MODEL_FILENAME,
        "endpoint": LLM_API_ENDPOINT,
        "n_ctx": DEFAULT_N_CTX,
        "total_elapsed_sec": total_elapsed,
        "summary": {
            "no_thinking_avg_sec": avg_nt_sec,
            "no_thinking_avg_tps": avg_nt_tps,
            "thinking_avg_sec": avg_th_sec,
            "thinking_avg_tps": avg_th_tps,
        },
        "no_thinking_results": no_think_results,
        "thinking_results": think_results,
    }
    report_file.write_text(json.dumps(full_report, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        Panel.fit(
            f"[bold green]SELESAI BENCHMARK EXP_T2[/bold green] (jumlah masa: {_fmt_elapsed(total_elapsed)})\n"
            f"[dim]Laporan JSON disimpan di: {report_file}[/dim]",
            border_style="green",
        )
    )
    return full_report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="EXP_T2: Benchmark Qwen3.5-4B 6 Mood Presets (no_thinking & thinking)")
    parser.add_argument("--no-think-tokens", type=int, default=700, help="Max tokens untuk mod no_thinking (lalai: 700).")
    parser.add_argument("--think-tokens", type=int, default=5000, help="Max tokens untuk mod thinking (lalai: 5000).")
    parser.add_argument("--skip-thinking", action="store_true", help="Uji fasa no_thinking sahaja.")
    args = parser.parse_args()

    run_llm_mood_benchmark(
        no_think_tokens=max(256, min(700, int(args.no_think_tokens))),
        think_tokens=max(1000, min(5000, int(args.think_tokens))),
        skip_thinking_phase=bool(args.skip_thinking),
    )
