#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENANDA ARAS T11: NO_THINK VS THINKING (EXP24)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp24_t11_thinking_vs_nothink_benchmark.py
#
# FUNGSI UTAMA:
# 1. Menguji kesemua 4 Mood Penalaan Stabil (`temp=0.30, 0.38, 0.45, 0.52`)
#    menggunakan tetapan, kamus `T03`, dan pembina 440–490 aksara daripada `T11`.
# 2. Bagi setiap mood (4 mood x 2 mod = 8 panggilan terasing):
#    - Panggilan A: `NO_THINK` (`/no_think`, `max_tokens=560`)
#    - Panggilan B: `THINKING` (mod penaakulan aktif, `max_tokens=1400`)
# 3. Setiap panggilan dijalankan secara stateless 1-tugasan 1-panggilan dengan
#    `llm.reset()` supaya KV cache & sejarah perbualan dikosongkan sepenuhnya.
# 4. Tiada sebarang penulisan ke SQLite/Redis/Threads (ujian perbandingan sahaja).
# ==============================================================================

import argparse
import importlib.util
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
ENGINE_01_DIR = PROJECT_ROOT / "live-engine-01"
THREADS_DIR = PROJECT_ROOT / "live-engine-threads"

for _p in (CURRENT_DIR, PROJECT_ROOT, ENGINE_01_DIR, THREADS_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load_module(mod_name: str, file_path: Path) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


x06: Any = _load_module("X06_local_llm_engine", ENGINE_01_DIR / "X06_local_llm_engine.py")
t03: Any = _load_module("T03_threads_bm_language_guard", THREADS_DIR / "T03_threads_bm_language_guard.py")
t11: Any = _load_module("T11_threads_text_persona_poster", THREADS_DIR / "T11_threads_text_persona_poster.py")

llm_engine: Any = getattr(x06, "llm_engine")
MYT = timezone(timedelta(hours=8))
REPORT_JSON_PATH: Path = PROJECT_ROOT / "temp" / "exp24_t11_thinking_comparison.json"


def _extract_think_and_answer(raw_text: str) -> Tuple[str, str]:
    """Memisahkan kandungan dalam <think>...</think> daripada jawapan akhir."""
    think_matches = re.findall(r"<think>([\s\S]*?)</think>", raw_text, flags=re.IGNORECASE)
    think_block = "\n".join(m.strip() for m in think_matches if m.strip()).strip()
    answer_block = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text, flags=re.IGNORECASE).strip()
    return think_block, answer_block


def _call_isolated_llm(
    raw_llm: Any,
    system_prompt: str,
    user_prompt: str,
    mood: Dict[str, Any],
    enable_thinking: bool,
) -> Dict[str, Any]:
    """
    Menjalankan 1 panggilan terasing sepenuhnya (`llm.reset()`):
    - Jika `enable_thinking=False`: sertakan `/no_think` dan `max_tokens=560`.
    - Jika `enable_thinking=True` : aktifkan penaakulan dan beri `max_tokens=1400`
      supaya blok `<think>...</think>` sempat selesai sebelum jawapan akhir ditulis.
    """
    if hasattr(raw_llm, "reset"):
        raw_llm.reset()

    if enable_thinking:
        sys_msg = system_prompt.strip()
        usr_msg = (
            f"{user_prompt.strip()}\n\n"
            "(Fikirkan susunan idea dan pemilihan perkataan Bahasa Melayu Malaysia yang paling "
            "semula jadi secara ringkas dalam <think>...</think> dahulu, kemudian terus tulis "
            "jawapan akhir sahaja selepas </think>.)"
        )
        max_tok = 1400
    else:
        sys_msg = f"{system_prompt.strip()}\n/no_think"
        usr_msg = f"{user_prompt.strip()}\n/no_think"
        max_tok = 560

    messages = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": usr_msg},
    ]

    t0 = time.perf_counter()
    base_kwargs: Dict[str, Any] = {
        "messages": messages,
        "temperature": float(mood["temperature"]),
        "top_p": float(mood["top_p"]),
        "top_k": int(mood["top_k"]),
        "repeat_penalty": float(mood["repeat_penalty"]),
        "presence_penalty": 0.02,
        "frequency_penalty": 0.02,
        "max_tokens": max_tok,
    }

    try:
        resp = raw_llm.create_chat_completion(
            **base_kwargs,
            chat_template_kwargs={"enable_thinking": enable_thinking},
        )
    except TypeError:
        resp = raw_llm.create_chat_completion(**base_kwargs)

    elapsed = round(time.perf_counter() - t0, 2)
    raw_out = str(resp["choices"][0]["message"]["content"] or "")
    usage = resp.get("usage") or {}
    comp_tokens = int(usage.get("completion_tokens") or max(1, len(raw_out) // 4))
    tok_s = round(comp_tokens / max(0.01, elapsed), 1)

    think_txt, answer_txt = _extract_think_and_answer(raw_out)
    return {
        "raw_text": raw_out,
        "think_text": think_txt,
        "answer_text": answer_txt,
        "elapsed_sec": elapsed,
        "completion_tokens": comp_tokens,
        "tok_per_sec": tok_s,
    }


def _build_prompts_like_t11(
    self_ref: str,
    mood: Dict[str, Any],
    angle: Dict[str, Any],
    opener: Dict[str, str],
    game_rec: Optional[Dict[str, Any]],
    target_min: int,
    target_max: int,
) -> Tuple[str, str]:
    if game_rec:
        fact_block = (
            f"TAJUK GAME PS2: {game_rec['title']} ({game_rec['release_year']})\n"
            f"GENRE: {game_rec['genre']}\n"
            f"SINOPSIS RASMI: {game_rec['synopsis']}\n"
            f"SUDUT CERITA: {angle['facts']}"
        )
    else:
        fact_block = f"TOPIK PS2: {angle['label']}\nFAKTA SEBENAR: {angle['facts']}"

    system_prompt = (
        f"Anda ialah '{self_ref}', abang otai PlayStation 2 di Malaysia yang mengendalikan akaun Threads "
        "'PS2 Retro Nostalgia' (@ps2retro.my). Tulis dengan bahasa Melayu Malaysia yang santai, "
        "semula jadi, dan mudah difahami macam borak dengan kawan lama.\n\n"
        f"NADA PENULISAN: {mood['instruction']}\n"
        f"GAYA PEMBUKA ({opener['opener_id']}): {opener['guide']}\n\n"
        "PANDUAN RINGKAS:\n"
        f"1. Tulis 2 hingga 3 ayat lengkap sepanjang {target_min} hingga {target_max} aksara "
        "berpandukan fakta yang diberi.\n"
        f"2. Guna panggilan '{self_ref}' untuk diri sendiri dan 'korang' atau 'geng' untuk pembaca. "
        "Jangan mulakan ayat dengan 'Geng,' atau 'Halo'.\n"
        "3. Tulis teks biasa sahaja tanpa emoji, tanpa hashtag (#), tanpa pautan URL, dan tanpa sapaan waktu.\n"
        "4. Pastikan setiap ayat ditutup kemas dengan tanda noktah (.) atau tanda soal (?)."
    )

    user_prompt = (
        f"{fact_block}\n\n"
        f"Tulis catatan Threads Bahasa Melayu Malaysia sepanjang {target_min}-{target_max} aksara "
        "mengikut gaya pembuka di atas sekarang:"
    )
    return system_prompt, user_prompt


def main() -> int:
    parser = argparse.ArgumentParser(
        description="EXP24: Penanda Aras 4 Mood T11 (NO_THINK vs THINKING dengan llm.reset())"
    )
    parser.add_argument("--angle", type=str, default="", help="Paksa kod sudut cerita (cth: ANG04_DUALSHOCK2_PRESSURE).")
    parser.add_argument("--game", type=str, default="", help="Paksa tajuk game tertentu daripada katalog Skraper PS2.")
    parser.add_argument(
        "--random-angles",
        action="store_true",
        help="Guna sudut cerita berbeza bagi setiap mood (lalai: 1 topik sama merentas 4 mood supaya adil).",
    )
    args = parser.parse_args()

    now_myt = datetime.now(tz=MYT)
    brain = t11.ThreadsTextBrainCoordinator(t11.THREADS_TEXT_HISTORY_DB_PATH)
    recent = brain.get_recent_history(limit=15)

    def _pick_topic_bundle() -> Tuple[Dict[str, Any], Dict[str, str], Optional[Dict[str, Any]]]:
        if args.angle.strip():
            ang = next(
                (a for a in t11.PS2_STORY_ANGLES if a["angle_id"].lower() == args.angle.strip().lower()),
                random.choice(t11.PS2_STORY_ANGLES),
            )
        elif args.game.strip():
            ang = next((a for a in t11.PS2_STORY_ANGLES if a["use_game"]), t11.PS2_STORY_ANGLES[6])
        else:
            ang = brain.choose_fresh_angle(recent=recent, reply_mode="PROMO_IN_REPLY")

        opn = brain.choose_fresh_opener(recent=recent)
        g_rec: Optional[Dict[str, Any]] = None
        if ang.get("use_game") or args.game.strip():
            g_rec = brain.pick_grounded_game_readonly(recent=recent, forced_title=args.game)
        return ang, opn, g_rec

    base_angle, base_opener, base_game = _pick_topic_bundle()
    base_topic_title = (
        f"{base_game['title']} ({base_game['release_year']})" if base_game else base_angle["label"]
    )

    console.print(
        Panel.fit(
            "[bold cyan]EXP24 :: UJIAN PERBANDINGAN T11 (NO_THINK vs THINKING | 4 MOOD)[/bold cyan]\n"
            f"[dim]Tarikh: {now_myt.strftime('%Y-%m-%d %H:%M:%S MYT')} | Model: Qwen3.5-4B-Q4_K_M (Stateless llm.reset())\n"
            f"Topik Rujukan: {base_topic_title} | Pembuka: {base_opener['opener_id']} | Sasaran: 440–490 aksara[/dim]",
            border_style="cyan",
        )
    )

    results_report: List[Dict[str, Any]] = []
    summary_rows: List[Tuple[str, str, str, str, str, str]] = []

    raw_llm = llm_engine.ensure_loaded()
    try:
        for idx, mood in enumerate(t11.STABILIZED_4_MOODS, 1):
            if args.random_angles and idx > 1:
                angle, opener, game_rec = _pick_topic_bundle()
            else:
                angle, opener, game_rec = base_angle, base_opener, base_game

            self_ref = random.choice(["admin", "min"])
            em1, em2 = random.choice(t11.HEADER_EMOJI_BANNERS)
            header_title = f"{game_rec['title']} ({game_rec['release_year']})" if game_rec else angle["label"]
            header_line = f"{em1} {header_title} {em2}\n\n"
            footer_block = random.choice(t11.POST1_FOOTER_TEMPLATES)

            target_min = max(270, t11.THREADS_MIN_CHARS - len(header_line) - len(footer_block))
            target_max = max(target_min + 25, t11.THREADS_MAX_CHARS - len(header_line) - len(footer_block))

            sys_p, usr_p = _build_prompts_like_t11(
                self_ref=self_ref,
                mood=mood,
                angle=angle,
                opener=opener,
                game_rec=game_rec,
                target_min=target_min,
                target_max=target_max,
            )

            mood_outcomes: Dict[str, Any] = {}
            for mode_key, think_flag in (("NO_THINK", False), ("THINKING", True)):
                with console.status(
                    f"[bold cyan][{idx}/4] {mood['mood_id']} (temp={mood['temperature']}) :: "
                    f"Menjana {mode_key} (llm.reset())...[/bold cyan]"
                ):
                    inf = _call_isolated_llm(
                        raw_llm=raw_llm,
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        mood=mood,
                        enable_thinking=think_flag,
                    )

                cleaned = t11._clean_narrative_with_t03(inf["answer_text"], self_ref=self_ref)
                ok_bm, bm_status = t03.validate_clean_bm_text(cleaned)
                if not cleaned:
                    cleaned = (
                        f"{angle['facts']} Bagi {self_ref} dan rakan-rakan seangkatan era 2000-an di Malaysia, "
                        f"perincian macam inilah yang membuatkan PlayStation 2 terus melekat dalam ingatan."
                    )
                    ok_bm, bm_status = False, "FALLBACK_EMPTY_ANSWER"

                used_s: Set[str] = set()
                final_post = t11._assemble_strict_440_to_490(
                    header_line=header_line,
                    narrative_body=cleaned,
                    footer_block=footer_block,
                    padding_pool=t11.MAIN_POST_PADDING_POOL,
                    micro_closers=t11.MICRO_CLOSERS,
                    used_sentences=used_s,
                )

                mood_outcomes[mode_key] = {
                    "elapsed_sec": inf["elapsed_sec"],
                    "completion_tokens": inf["completion_tokens"],
                    "tok_per_sec": inf["tok_per_sec"],
                    "think_chars": len(inf["think_text"]),
                    "think_preview": inf["think_text"][:450],
                    "bm_valid": ok_bm,
                    "bm_status": bm_status,
                    "raw_body_bm": cleaned,
                    "final_post_text": final_post,
                    "final_chars": len(final_post),
                }

                summary_rows.append((
                    f"{mood['mood_id']}\n(temp={mood['temperature']})",
                    mode_key,
                    f"{inf['elapsed_sec']}s\n({inf['tok_per_sec']} tok/s)",
                    f"{inf['completion_tokens']} tok\n(Think: {len(inf['think_text'])} aks)",
                    f"{len(final_post)}/500",
                    bm_status,
                ))

            nt = mood_outcomes["NO_THINK"]
            th = mood_outcomes["THINKING"]
            think_note = (
                f"[dim]Ringkasan Penaakulan Model (<think>): {th['think_preview'][:220]}...[/dim]\n\n"
                if th["think_preview"]
                else "[dim]Ringkasan Penaakulan Model (<think>): (Tiada blok <think> eksplisit dikembalikan)[/dim]\n\n"
            )

            console.print(
                Panel(
                    f"[bold yellow]A) MOD NO_THINK ({nt['final_chars']}/500 aksara | {nt['elapsed_sec']}s | {nt['bm_status']}):[/bold yellow]\n"
                    f"[white]{nt['final_post_text']}[/white]\n\n"
                    f"[bold green]B) MOD THINKING ({th['final_chars']}/500 aksara | {th['elapsed_sec']}s | Think={th['think_chars']} aks | {th['bm_status']}):[/bold green]\n"
                    f"{think_note}"
                    f"[cyan]{th['final_post_text']}[/cyan]",
                    title=f"Perbandingan #{idx}/4 :: {mood['label']} (temp={mood['temperature']}, top_p={mood['top_p']}, rep={mood['repeat_penalty']})",
                    border_style="bright_blue",
                )
            )

            results_report.append({
                "mood_id": mood["mood_id"],
                "temperature": mood["temperature"],
                "top_p": mood["top_p"],
                "top_k": mood["top_k"],
                "repeat_penalty": mood["repeat_penalty"],
                "angle_id": angle["angle_id"],
                "opener_id": opener["opener_id"],
                "game_title": game_rec["title"] if game_rec else "",
                "no_think": nt,
                "thinking": th,
            })
    finally:
        llm_engine.unload()

    tbl = Table(
        title="Ringkasan Prestasi & Kualiti Bahasa (NO_THINK vs THINKING)",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )
    tbl.add_column("Mood (4B)", style="bold white")
    tbl.add_column("Mod", style="bold cyan")
    tbl.add_column("Masa & Kelajuan", style="yellow")
    tbl.add_column("Token & Think", style="white")
    tbl.add_column("Panjang Akhir", justify="center", style="green")
    tbl.add_column("Status BM (T03)", justify="center")

    for r in summary_rows:
        tbl.add_row(*r)
    console.print(tbl)

    REPORT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON_PATH.write_text(
        json.dumps(
            {
                "generated_at_myt": now_myt.isoformat(),
                "base_topic": base_topic_title,
                "results": results_report,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    console.print(f"[bold green]✅ Laporan perbandingan penuh disimpan di: {REPORT_JSON_PATH}[/bold green]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
