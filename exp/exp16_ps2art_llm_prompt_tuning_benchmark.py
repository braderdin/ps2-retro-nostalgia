#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - UJIAN PENALAAN MODEL AI KATALOG PS2 (EXP16)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp16_ps2art_llm_prompt_tuning_benchmark.py
#
# FUNGSI UTAMA:
# 1. Membaca tajuk game & sinopsis rasmi daripada:
#    `/home/braderdin/ps2-retro-nostalgia/data/ps2_skraper_catalog.db`
# 2. Menguji 5 tetapan (*preset*) berbeza pada model tempatan `Qwen3.5-4B-Q4_K_M.gguf`
#    (atau fallback Hugging Face Hub jika dijalankan di persekitaran tanpa model lokal).
# 3. Setiap 1 tetapan menjana 2 ayat berasingan (jumlah = 10 ayat janaan AI)
#    menggunakan pemprosesan berasingan tanpa sejarah chat (*1 Tugasan = 1 Panggilan
#    Stateless*) supaya model tidak melalut atau berhalusinasi.
# 4. Sasaran panjang setiap ayat: 450 hingga 750 aksara (Bahasa Melayu santai Malaysia,
#    tiada tanda pagar/hashtag berlebihan, tiada pautan Shopee dalam kapsyen utama).
# 5. Memaparkan kesemua 10 hasil di terminal berserta jadual perbandingan prestasi
#    dan menyimpan laporan ringan (< 90 KB) di:
#    `/home/braderdin/ps2-retro-nostalgia/scraper-data/temp/exp16_llm_tuning_results.json`
# ==============================================================================

import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from llama_cpp import Llama
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
import importlib.util

ENGINE_F_DIR = PROJECT_ROOT / "live-engine-02-F"
if str(ENGINE_F_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_F_DIR))

_f01_spec = importlib.util.spec_from_file_location("F01_scraper_config", str(ENGINE_F_DIR / "F01_scraper_config.py"))
assert _f01_spec is not None and _f01_spec.loader is not None
fcfg = importlib.util.module_from_spec(_f01_spec)
_f01_spec.loader.exec_module(fcfg)

MYT = timezone(timedelta(hours=8))

SKRAPER_DB_PATH: Path = fcfg.DATA_DIR / "ps2_skraper_catalog.db"
REPORT_JSON_PATH: Path = fcfg.SCRAPER_TEMP_DIR / "exp16_llm_tuning_results.json"

MIN_CHARS_TARGET = 450
MAX_CHARS_TARGET = 750

# ==============================================================================
# 5 TETAPAN PENALAAN MODEL (PARAMETER + GAYA PENCERITAAN ANTI-HALUSINASI)
# ==============================================================================
TUNING_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "S1_FAKTA_KETAT",
        "label": "Setting 1 :: Fakta Sinopsis Ketat (Anti-Halusinasi Maksimum)",
        "temperature": 0.35,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.15,
        "style_instruction": (
            "Tulis dalam gaya penceritaan informatif dan jelas dalam Bahasa Melayu santai Malaysia. "
            "Terangkan jalan cerita utama dan ciri permainan ini berpandukan 100% fakta daripada "
            "sinopsis yang dibekalkan tanpa menambah watak, misi, atau ciri yang tiada dalam teks."
        ),
    },
    {
        "code": "S2_NOSTALGIA_SANTAI",
        "label": "Setting 2 :: Nostalgia Santai Ruang Tamu (Gaya Komuniti PS2)",
        "temperature": 0.55,
        "top_p": 0.88,
        "top_k": 40,
        "repeat_penalty": 1.14,
        "style_instruction": (
            "Tulis seperti peminat tegar PlayStation 2 di Malaysia yang berkongsi kenangan lama "
            "dengan kawan-kawan. Mulakan dengan ayat pembuka yang menggamit memori era PS2, "
            "ceritakan ringkasan permainan berdasarkan sinopsis rasmi, dan tutup dengan soalan "
            "ringkas yang mengajak pengikut berkongsi pengalaman mereka."
        ),
    },
    {
        "code": "S3_SINOPSIS_DRAMATIK",
        "label": "Setting 3 :: Hook Sinematik & Plot Utama (Gaya Penceritaan Aksi)",
        "temperature": 0.65,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.15,
        "style_instruction": (
            "Tulis dengan rentak penceritaan yang dramatik dan menarik perhatian sejak ayat pertama. "
            "Fokuskan pada konflik utama atau tarikan gameplay permainan ini mengikut fakta sinopsis "
            "asal, gunakan bahasa Melayu semula jadi (bukan terjemahan kaku), dan akhiri dengan ajakan "
            "bersembang di ruangan komen."
        ),
    },
    {
        "code": "S4_REVIEW_KOLEKTOR",
        "label": "Setting 4 :: Ulasan Kolektor Retro (Seimbang & Teratur)",
        "temperature": 0.45,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.16,
        "style_instruction": (
            "Tulis sebagai pengumpul koleksi game PS2 yang mengulas khazanah permainan klasik. "
            "Sebutkan tahun keluaran, pembangun/penerbit, genre, dan inti pati permainan berdasarkan "
            "sinopsis rasmi dengan nada menghargai nostalgia tanpa membuat andaian luar."
        ),
    },
    {
        "code": "S5_KREATIF_SEIMBANG",
        "label": "Setting 5 :: Ekspresif & Mesra Pembaca (Suhu Tinggi Terkawal)",
        "temperature": 0.72,
        "top_p": 0.92,
        "top_k": 50,
        "repeat_penalty": 1.18,
        "style_instruction": (
            "Tulis dengan gaya bercerita yang hidup, mesra, dan mudah dihadam pengguna Facebook Malaysia. "
            "Olahan ayat mestilah segar dan tidak berulang, tetapi setiap maklumat tentang permainan "
            "wajib kekal setia kepada sinopsis rasmi yang diberikan."
        ),
    },
]


# ==============================================================================
# 1. PEMBACA DATA GAME DARI `data/ps2_skraper_catalog.db`
# ==============================================================================
def fetch_sample_games_from_db(db_path: Path, count: int = 10) -> List[Dict[str, Any]]:
    if not db_path.exists():
        raise FileNotFoundError(f"Pangkalan data tidak ditemui di: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT game_uid, ss_game_id, title, region, release_year,
                   developer, publisher, genre, players, rating, synopsis_en
            FROM skraper_games
            WHERE catalog_status = 'READY'
              AND LENGTH(TRIM(synopsis_en)) >= 140
            ORDER BY RANDOM()
            LIMIT ?
            """,
            (count,),
        ).fetchall()

        if len(rows) < count:
            rows = conn.execute(
                """
                SELECT game_uid, ss_game_id, title, region, release_year,
                       developer, publisher, genre, players, rating, synopsis_en
                FROM skraper_games
                WHERE LENGTH(TRIM(synopsis_en)) >= 80
                ORDER BY RANDOM()
                LIMIT ?
                """,
                (count,),
            ).fetchall()

        return [dict(r) for r in rows]
    finally:
        conn.close()


# ==============================================================================
# 2. PEMUAT MODEL `QWEN3.5-4B-Q4_K_M.GGUF` (TEXT-ONLY TANPA VISION)
# ==============================================================================
def load_local_qwen_text_model() -> Llama:
    gguf_info = fcfg.resolve_gguf_paths()
    model_path = Path(gguf_info["model_path"])

    if model_path.exists():
        console.print(f"[cyan]⏳ Memuatkan model GGUF tempatan:[/cyan] {model_path.name} ...")
        return Llama(
            model_path=str(model_path),
            n_ctx=2048,
            n_threads=4,
            n_gpu_layers=0,
            verbose=False,
        )

    console.print(
        f"[yellow]⏳ Model tempatan tiada, memuat turun dari HF Hub ({gguf_info['hf_repo_id']})...[/yellow]"
    )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=2048,
        n_threads=4,
        verbose=False,
    )


# ==============================================================================
# 3. PEMBERSIH OUTPUT & PENJANA 1 TUGASAN = 1 PANGGILAN (STATELESS)
# ==============================================================================
def clean_generated_caption(raw_text: str) -> str:
    txt = raw_text or ""
    # Buang blok pemikiran <think>...</think> jika muncul
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE)
    # Buang awalan label meta seperti "Kapsyen:" atau "Berikut ialah..."
    txt = re.sub(r"^(?:kapsyen|tajuk|cerita|hasil|output)\s*:\s*", "", txt.strip(), flags=re.IGNORECASE)
    # Buang hashtag (#...) dan URL jika model cuba menyelitkannya
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    # Kemaskan baris kosong berlebihan
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    cleaned = "\n\n".join(ln for ln in lines if ln)
    return cleaned.strip()


def trim_to_safe_ceiling_if_needed(text: str, max_chars: int = MAX_CHARS_TARGET) -> str:
    """Jika sedikit melebihi 750 aksara, potong kemas pada penghujung ayat terakhir."""
    if len(text) <= max_chars:
        return text
    cut_zone = text[:max_chars]
    last_stop = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
    if last_stop >= MIN_CHARS_TARGET:
        return cut_zone[: last_stop + 1].strip()
    return cut_zone.rstrip(" ,;:-") + "."


def generate_single_stateless_post(
    llm: Llama,
    preset: Dict[str, Any],
    game: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Menjalankan SATU panggilan bebas konteks (*stateless*) untuk SATU game.
    Setiap panggilan menetapkan semula KV cache (`llm.reset()`) dan tidak membawa
    sejarah perbualan terdahulu bagi mengelakkan halusinasi atau percampuran plot.
    """
    system_prompt = (
        "Anda ialah penulis kandungan halaman Facebook 'PS2 Retro Nostalgia' di Malaysia.\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis dalam Bahasa Melayu Malaysia yang natural, santai, dan sedap dibaca (elak terjemahan Google Translate yang kaku).\n"
        "2. PANJANG WAJIB: Mesti antara 480 hingga 720 aksara (termasuk ruang & perenggan). Jangan terlalu pendek di bawah 450 aksara dan jangan melebihi 750 aksara.\n"
        "3. ANTI-HALUSINASI KETAT: Gunakan HANYA fakta yang ada dalam maklumat game dan sinopsis yang diberikan. Jangan reka watak, jalan cerita, atau ciri yang tiada dalam teks.\n"
        "4. FORMAT BERSIH: Terus mulakan dengan isi kapsyen dalam 2 hingga 3 perenggan pendek. JANGAN letak tajuk berlabel seperti 'Kapsyen:', JANGAN letak hashtag (#), dan JANGAN letak sebarang pautan/link."
    )

    user_prompt = (
        f"ARAHAN GAYA PENULISAN:\n{preset['style_instruction']}\n\n"
        f"MAKLUMAT RASMI GAME PS2:\n"
        f"- Tajuk Rasmi: {game['title']}\n"
        f"- Wilayah: {game['region']}\n"
        f"- Tahun Keluaran: {game.get('release_year') or 'Era PS2'}\n"
        f"- Pembangun: {game.get('developer') or '-'}\n"
        f"- Penerbit: {game.get('publisher') or '-'}\n"
        f"- Genre: {game.get('genre') or '-'}\n"
        f"- Bilangan Pemain: {game.get('players') or '1'}\n"
        f"- Sinopsis Rasmi: {game['synopsis_en']}\n\n"
        "Sila hasilkan 1 kapsyen Facebook Bahasa Melayu yang mematuhi had 480–720 aksara sekarang:"
    )

    t0 = time.perf_counter()
    llm.reset()

    response: Any = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=float(preset["temperature"]),
        top_p=float(preset["top_p"]),
        top_k=int(preset["top_k"]),
        repeat_penalty=float(preset["repeat_penalty"]),
        max_tokens=360,
    )

    raw_out = str(response["choices"][0]["message"]["content"] or "")
    cleaned_out = clean_generated_caption(raw_out)
    final_out = trim_to_safe_ceiling_if_needed(cleaned_out, max_chars=MAX_CHARS_TARGET)
    elapsed_sec = round(time.perf_counter() - t0, 2)
    char_len = len(final_out)
    in_range = MIN_CHARS_TARGET <= char_len <= MAX_CHARS_TARGET

    return {
        "preset_code": preset["code"],
        "preset_label": preset["label"],
        "params": {
            "temperature": preset["temperature"],
            "top_p": preset["top_p"],
            "top_k": preset["top_k"],
            "repeat_penalty": preset["repeat_penalty"],
        },
        "game_uid": game["game_uid"],
        "game_title": game["title"],
        "release_year": game.get("release_year") or "-",
        "genre": game.get("genre") or "-",
        "char_count": char_len,
        "within_450_750": in_range,
        "elapsed_sec": elapsed_sec,
        "generated_caption": final_out,
    }


# ==============================================================================
# 4. ORKESTRATOR UTAMA: 5 SETTING x 2 AYAT = 10 JANAAN BERASINGAN
# ==============================================================================
def main() -> None:
    t_all = time.time()
    console.print(
        Panel.fit(
            "[bold cyan]EXP16 :: PENALAAN MODEL AI KATALOG PS2 (5 SETTING x 2 AYAT = 10 OUTPUT)[/bold cyan]\n"
            f"[dim]Sumber DB: {SKRAPER_DB_PATH} | Mod: 1 Tugasan = 1 Panggilan Stateless | Had: 450–750 Aksara[/dim]",
            border_style="cyan",
        )
    )

    sample_games = fetch_sample_games_from_db(SKRAPER_DB_PATH, count=10)
    if len(sample_games) < 10:
        console.print(
            f"[bold red]❌ Hanya {len(sample_games)} game ditemui dalam {SKRAPER_DB_PATH}. Perlukan sekurang-kurangnya 10 game.[/bold red]"
        )
        sys.exit(1)

    llm = load_local_qwen_text_model()

    all_runs: List[Dict[str, Any]] = []
    game_cursor = 0

    for s_idx, preset in enumerate(TUNING_PRESETS, start=1):
        console.rule(f"[bold yellow]{preset['label']}[/bold yellow]")
        console.print(
            f"[dim]Parameter: temp={preset['temperature']} | top_p={preset['top_p']} | "
            f"top_k={preset['top_k']} | repeat_penalty={preset['repeat_penalty']}[/dim]\n"
        )

        for attempt_no in range(1, 3):
            target_game = sample_games[game_cursor]
            game_cursor += 1

            res = generate_single_stateless_post(llm=llm, preset=preset, game=target_game)
            res["run_number"] = len(all_runs) + 1
            res["attempt_in_setting"] = attempt_no
            all_runs.append(res)

            badge = (
                f"[bold green]LULUS ({res['char_count']} aksara)[/bold green]"
                if res["within_450_750"]
                else f"[bold red]LUAR HAD ({res['char_count']} aksara)[/bold red]"
            )

            console.print(
                Panel(
                    f"[bold white]{res['generated_caption']}[/bold white]",
                    title=(
                        f"[bold cyan]#{res['run_number']:02d} [{preset['code']} - Ayat {attempt_no}/2][/bold cyan] "
                        f"| Game: [bold yellow]{res['game_title']}[/bold yellow] ({res['release_year']})"
                    ),
                    subtitle=f"Status Panjang: {badge} | Masa: {res['elapsed_sec']}s",
                    border_style="green" if res["within_450_750"] else "red",
                )
            )

    # Jadual Ringkasan Perbandingan 5 Setting
    summary_tbl = Table(
        title="Jadual Perbandingan 5 Setting Model AI (10 Ayat Stateless)",
        box=box.ROUNDED,
        header_style="bold magenta",
    )
    summary_tbl.add_column("No.", justify="center", style="bold white")
    summary_tbl.add_column("Kod Setting", style="cyan")
    summary_tbl.add_column("Tajuk Game PS2", style="white")
    summary_tbl.add_column("Aksara", justify="right", style="yellow")
    summary_tbl.add_column("Had 450–750", justify="center")
    summary_tbl.add_column("Masa", justify="right", style="dim")

    for r in all_runs:
        st_txt = "[bold green]LULUS[/bold green]" if r["within_450_750"] else "[bold red]LUAR HAD[/bold red]"
        summary_tbl.add_row(
            f"#{r['run_number']:02d}",
            r["preset_code"],
            r["game_title"][:34],
            f"{r['char_count']} aksara",
            st_txt,
            f"{r['elapsed_sec']}s",
        )
    console.print(summary_tbl)

    passed_total = sum(1 for r in all_runs if r["within_450_750"])
    total_sec = round(time.time() - t_all, 2)

    REPORT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON_PATH.write_text(
        json.dumps(
            {
                "generated_at_myt": datetime.now(tz=MYT).isoformat(),
                "target_char_range": f"{MIN_CHARS_TARGET}-{MAX_CHARS_TARGET}",
                "passed_count": f"{passed_total}/10",
                "total_elapsed_sec": total_sec,
                "results": all_runs,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    console.print(
        Panel(
            f"• [bold green]Kadar Lulus Julat 450–750 Aksara:[/bold green] {passed_total}/10 ayat\n"
            f"• [bold cyan]Jumlah Masa Ujian:[/bold cyan] {total_sec} saat\n"
            f"• [bold]Laporan JSON Rujukan:[/bold] {REPORT_JSON_PATH}",
            title="Selesai Ujian Penalaan EXP16",
            border_style="green",
        )
    )


if __name__ == "__main__":
    main()