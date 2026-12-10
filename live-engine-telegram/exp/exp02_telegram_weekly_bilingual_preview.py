#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - SIMULASI MINGGUAN DWIBAHASA TELEGRAM (EXP02)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-telegram/exp/exp02_telegram_weekly_bilingual_preview.py
#
# FUNGSI UTAMA:
# 1. Mengimport terus `V06_telegram_skraper_showcase.py`, `V02_telegram_llm_engine.py`,
#    dan 3 fail `.txt` rasmi daripada `live-engine-telegram/prompts/` supaya 100%
#    menggunakan prompt, penapis, pangkalan data `?mode=ro`, dan tetapan yang sama.
# 2. Mensimulasikan jadual 1 minggu penuh (Isnin hingga Ahad, 2 siaran sehari =
#    14 slot keseluruhan: 10 slot Bahasa Melayu [71%] & 4 slot English [29%])
#    dengan arahan prompt harian `DAY_0`..`DAY_6` dan 4 mood stabil (0.30-0.52).
# 3. Memaparkan semua 14 output (Post #1 Album + Post #2 Video + Komen Group)
#    terus di terminal dalam gaya `rich` dan menyimpannya ke `temp/exp02_weekly_preview.json`
#    tanpa sebarang muat naik ke Telegram atau perubahan pada `.db` utama.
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
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Set, cast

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


v06 = _load_module("V06_telegram_skraper_showcase", TG_ENGINE_DIR / "V06_telegram_skraper_showcase.py")
v02 = _load_module("V02_telegram_llm_engine", TG_ENGINE_DIR / "V02_telegram_llm_engine.py")

tg_llm = getattr(v02, "tg_llm_engine")
MYT = timezone(timedelta(hours=8))

DAY_NAMES_MY = ["Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu", "Ahad"]
SLOT_LABELS = ["Slot 1 (Pagi/Siang 09:35 MYT)", "Slot 2 (Petang/Malam 17:35 MYT)"]

# Jadual mingguan 14 slot (10 BM = 71% | 4 EN = 29%) selari dengan V06
WEEKLY_SCHEDULE_14: List[Dict[str, Any]] = [
    {"day_idx": 0, "slot_idx": 0, "hour": 9,  "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 0, "slot_idx": 1, "hour": 17, "lang": "EN", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 1, "slot_idx": 0, "hour": 9,  "lang": "BM", "post2_mode": "INTERACTION_30"},
    {"day_idx": 1, "slot_idx": 1, "hour": 17, "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 2, "slot_idx": 0, "hour": 9,  "lang": "EN", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 2, "slot_idx": 1, "hour": 17, "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 3, "slot_idx": 0, "hour": 9,  "lang": "BM", "post2_mode": "INTERACTION_30"},
    {"day_idx": 3, "slot_idx": 1, "hour": 17, "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 4, "slot_idx": 0, "hour": 9,  "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 4, "slot_idx": 1, "hour": 17, "lang": "EN", "post2_mode": "INTERACTION_30"},
    {"day_idx": 5, "slot_idx": 0, "hour": 9,  "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 5, "slot_idx": 1, "hour": 17, "lang": "BM", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 6, "slot_idx": 0, "hour": 9,  "lang": "EN", "post2_mode": "PROMO_SHOP_70"},
    {"day_idx": 6, "slot_idx": 1, "hour": 17, "lang": "BM", "post2_mode": "INTERACTION_30"},
]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="EXP02: Simulasi Mingguan 14 Slot (2x Sehari BM & EN) Menggunakan Tetapan & Prompt V06"
    )
    parser.add_argument(
        "--slots",
        type=int,
        default=14,
        help="Bilangan slot simulasi untuk dijalankan (lalai: 14 = penuh 1 minggu Isnin-Ahad).",
    )
    args = parser.parse_args()

    t_start = time.time()
    total_slots = max(1, min(14, int(args.slots)))
    plan = WEEKLY_SCHEDULE_14[:total_slots]

    store = v06.TelegramShowcaseStore(v06.TG_SHOWCASE_DB_PATH)
    prompts_bundle = v06.load_v06_prompts_txt()
    templates_bundle = v06.load_v06_templates_txt()
    opener_pool: List[Dict[str, str]] = cast(List[Dict[str, str]], prompts_bundle["openers"])

    bm_cnt = sum(1 for x in plan if x["lang"] == "BM")
    en_cnt = sum(1 for x in plan if x["lang"] == "EN")

    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: SIMULASI MINGGUAN DWIBAHASA TELEGRAM (EXP02)[/bold cyan]\n"
            f"[dim]Mod: 100% DRY-RUN | Jumlah Slot: {total_slots} (7 Hari x 2x Sehari) | "
            f"Bahasa: {bm_cnt} BM (~70%) & {en_cnt} EN (~30%)\n"
            f"Sumber: ps2_skraper_catalog.db?mode=ro & ps2_shopee_products.db?mode=ro | "
            f"LLM: V02 Stateless (n_ctx={v02.V02_N_CTX}, {v02.V02_MAX_TOKENS} tok)[/dim]",
            border_style="cyan",
        )
    )

    used_game_uids: Set[str] = set()
    simulated_recent: List[Dict[str, Any]] = store.get_recent_history(limit=10)
    results_archive: List[Dict[str, Any]] = []
    last_mood_code = ""

    # Cari tarikh Isnin minggu semasa sebagai asas hari
    now_myt = datetime.now(tz=MYT)
    monday_base = now_myt - timedelta(days=now_myt.weekday())

    try:
        for idx, slot in enumerate(plan, 1):
            day_idx = int(slot["day_idx"])
            slot_idx = int(slot["slot_idx"])
            lang = str(slot["lang"])
            post2_mode = str(slot["post2_mode"])
            day_name = DAY_NAMES_MY[day_idx]
            day_key = f"DAY_{day_idx}"
            slot_label = SLOT_LABELS[slot_idx]

            # Pilih permainan unik yang belum digunakan dalam simulasi 14 slot ini
            game: Dict[str, Any] = {}
            cycle_no = 1
            for _ in range(25):
                cand_g, c_no = store.select_next_game_readonly()
                if cand_g and str(cand_g["game_uid"]) not in used_game_uids:
                    game = cand_g
                    cycle_no = c_no
                    used_game_uids.add(str(cand_g["game_uid"]))
                    break
            if not game:
                cand_g, cycle_no = store.select_next_game_readonly()
                game = cand_g or {}

            meta = v06.extract_full_catalog_metadata(game, lang=lang)

            product = None
            if post2_mode == "PROMO_SHOP_70":
                product = store.pick_rotating_shopee_product_readonly(recent=simulated_recent)
                if not product:
                    post2_mode = "INTERACTION_30"

            chosen_mood = tg_llm.get_mood(exclude_code=last_mood_code)
            last_mood_code = str(chosen_mood["code"])
            chosen_opener = opener_pool[(idx - 1) % len(opener_pool)]

            # Suntik arahan prompt harian mengikut day_idx simulasi (Isnin..Ahad)
            sim_prompts = dict(prompts_bundle)
            if lang == "BM":
                sim_prompts["daily_bm"] = {
                    f"DAY_{now_myt.weekday()}": prompts_bundle.get("daily_bm", {}).get(day_key, "")
                }
            else:
                sim_prompts["daily_en"] = {
                    f"DAY_{now_myt.weekday()}": prompts_bundle.get("daily_en", {}).get(day_key, "")
                }

            console.print(
                f"\n[bold yellow]⏳ [{idx:02d}/{total_slots}] Menjana {day_name} ({day_key}) - {slot_label} | "
                f"Bahasa: {lang} | Game: {meta['title']} ({meta['region']}) | Mood: {chosen_mood['code']}...[/bold yellow]"
            )

            gen = v06.generate_telegram_showcase_texts(
                meta=meta,
                lang=lang,
                mood=chosen_mood,
                opener=chosen_opener,
                post2_mode=post2_mode,
                product=product,
                prompts_bundle=sim_prompts,
                templates_bundle=templates_bundle,
            )

            sim_dt = (monday_base + timedelta(days=day_idx)).replace(
                hour=int(slot["hour"]), minute=35, second=0, microsecond=0
            )
            prod_code = str(product["product_code"]) if product else "-"

            console.print(
                Panel(
                    f"[bold green]1/2 POST ALBUM (Ulasan AI: {gen['story_chars']} aksara [500-850]):[/bold green]\n"
                    f"[white]{gen['post1_caption']}[/white]\n\n"
                    f"[bold cyan]2/2 POST VIDEO ({post2_mode} | Produk: {prod_code} | {len(gen['post2_caption'])} aksara):[/bold cyan]\n"
                    f"[white]{gen['post2_caption']}[/white]\n\n"
                    f"[bold magenta]AUTO-KOMEN GROUP:[/bold magenta]\n"
                    f"[dim]{gen['group_comment_text']}[/dim]",
                    title=(
                        f"[{idx:02d}/{total_slots}] {day_name} ({day_key}) :: {slot_label} | "
                        f"Bahasa: {lang} | {meta['title']} ({meta['region']}) | "
                        f"Mood: {chosen_mood['code']} | Masa AI: {gen['p1_elapsed_sec'] + gen['p2_elapsed_sec']:.1f}s"
                    ),
                    border_style="green" if lang == "BM" else "blue",
                )
            )

            rec_item = {
                "slot_number": idx,
                "day_name": day_name,
                "day_key": day_key,
                "slot_label": slot_label,
                "simulated_myt": sim_dt.isoformat(),
                "lang_code": lang,
                "post2_mode": post2_mode,
                "mood_code": chosen_mood["code"],
                "opener_id": chosen_opener["opener_id"],
                "game_uid": str(game.get("game_uid") or ""),
                "title": meta["title"],
                "region": meta["region"],
                "synopsis_chars": len(meta["full_synopsis"]),
                "story_chars": gen["story_chars"],
                "shopee_product_code": prod_code,
                "post1_caption": gen["post1_caption"],
                "post2_caption": gen["post2_caption"],
                "group_comment_text": gen["group_comment_text"],
            }
            results_archive.append(rec_item)
            simulated_recent.insert(0, rec_item)
    finally:
        tg_llm.unload()

    # Jadual Ringkasan Keseluruhan Minggu
    tbl = Table(
        title=f"Ringkasan Simulasi Mingguan Telegram V06 ({total_slots} Slot | {bm_cnt} BM : {en_cnt} EN)",
        box=box.ROUNDED,
        header_style="bold yellow",
    )
    tbl.add_column("#", style="dim", width=3)
    tbl.add_column("Hari & Slot", style="cyan")
    tbl.add_column("Bahasa", style="bold green")
    tbl.add_column("Permainan PS2", style="white")
    tbl.add_column("Aksara AI", justify="right", style="magenta")
    tbl.add_column("Mod Post #2", style="yellow")
    tbl.add_column("Mood", style="dim")

    for r in results_archive:
        tbl.add_row(
            str(r["slot_number"]),
            f"{r['day_name']} (S{1 if 'Slot 1' in r['slot_label'] else 2})",
            r["lang_code"],
            f"{r['title'][:32]} ({r['region']})",
            f"{r['story_chars']} aks",
            f"{r['post2_mode']} ({r['shopee_product_code']})",
            r["mood_code"],
        )
    console.print(tbl)

    out_json = TEMP_DIR / "exp02_weekly_preview.json"
    out_json.write_text(
        json.dumps(
            {
                "generated_at_iso": datetime.now(tz=MYT).isoformat(),
                "total_slots": total_slots,
                "bm_slots": bm_cnt,
                "en_slots": en_cnt,
                "elapsed_sec": round(time.time() - t_start, 2),
                "slots": results_archive,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    console.print(
        f"[bold green]✅ Simulasi mingguan selesai dalam {round(time.time() - t_start, 1)}s![/bold green] "
        f"Arkib JSON penuh disimpan di: [cyan]{out_json}[/cyan]"
    )


if __name__ == "__main__":
    main()
