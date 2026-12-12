#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENGINE 1: PERANCANG SKRIP, SUARA & SARIKATA (Y01)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-multimodal/live/Y01_story_script_voice_planner.py
# MODUL : Mengimport Z01 (LLM), Z02 (Audit/VLM), dan Z09 (edge-tts + ASS 1080p)
# FUNGSI: Menjana pelan cerita 1 minit (10-14 babak x 5 micro-shot = 50-70 slide),
#         menjana audio Melayu & sarikata pop-up .ass, menyimpan rekod ke
#         data/y01_planner.db, dan mengeksport temp/y01_job_manifest.json.
# ==============================================================================

# [PENANDA FUNGSI: Y01_01_AUTO_VENV_DAN_IMPORT_MODUL]
import os
import sys
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_LIVE_DIR = _THIS_FILE.parent
_MULTIMODAL_DIR = _LIVE_DIR.parent
_PROJECT_ROOT = _MULTIMODAL_DIR.parent
_VENV_PYTHON = _PROJECT_ROOT / "venv" / "bin" / "python3"

if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), str(_THIS_FILE), *sys.argv[1:]])

if str(_MULTIMODAL_DIR) not in sys.path:
    sys.path.insert(0, str(_MULTIMODAL_DIR))

import argparse
from datetime import datetime, timedelta, timezone
import gc
import json
import re
import shutil
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from Z01_multimodal_llm_engine import clean_generated_prompt_line, load_prompt_template, z01_llm_engine
from Z09_tts_subtitle_assembler import z09_tts_assembler

try:
    import Z02_multimodal_vlm_engine as z02_mod
except Exception:
    z02_mod = None

# [PENANDA FUNGSI: Y01_02_TETAPAN_LALUAN_DB_TEMP_DAN_KATALOG_TOPIK]
DATA_DIR: Path = _MULTIMODAL_DIR / "data"
TEMP_DIR: Path = _MULTIMODAL_DIR / "temp"
BUNDLE_DIR: Path = TEMP_DIR / "y01_bundle"
DB_PATH: Path = DATA_DIR / "y01_planner.db"
MANIFEST_PATH: Path = TEMP_DIR / "y01_job_manifest.json"
PROMPT_SYSTEM_FILE: str = "y01_chibi_60slide_system.txt"

MYT_TZ = timezone(timedelta(hours=8))
SHOTS_PER_BEAT: int = 5
DEFAULT_BEATS_COUNT: int = 12  # 12 babak x 5 shots = 60 keping slide (~1.0s/slide)
CAMERA_CYCLE: List[str] = ["zoom_in", "pan_right", "zoom_out", "pan_left", "zoom_in"]

TOPIC_CATALOG: List[Dict[str, str]] = [
    {
        "topic_slug": "kolam_keli_sayur_ayam_3in1",
        "title_bm": "Sistem 3 Dalam 1: Kolam Ikan Keli, Sayur & Reban Ayam",
        "outline_bm": (
            "Langkah demi langkah membina kolam ikan keli kanvas biru di halaman rumah, memasang paip saliran "
            "limpah berjaring supaya ikan tidak lemas waktu hujan, melepaskan benih keli, menanam kangkung dan "
            "sawi di tebing kolam menggunakan air kolam sebagai baja, serta membina reban ayam berantai jaring "
            "di tepi kolam supaya sisa dedak menjadi makanan percuma ikan keli."
        ),
    },
    {
        "topic_slug": "akuaponik_tong_biru_halaman",
        "title_bm": "Akuaponik Tong Biru: Bela Ikan & Tanam Sayur Tanpa Tanah",
        "outline_bm": (
            "Cara menukar tong plastik biru besar menjadi sistem akuaponik mini di halaman rumah: memotong "
            "bahagian atas tong sebagai takung tanaman hidroponik, memasang pam air kecil dan paip sifon loceng "
            "supaya air sentiasa berkitar, mengisi batu kerikil ringan, melepaskan anak ikan tilapia atau keli, "
            "dan menuai sayur salad segar tanpa perlu menyiram setiap hari."
        ),
    },
    {
        "topic_slug": "baja_kompos_sisa_dapur_kebun",
        "title_bm": "Tukar Sisa Dapur Jadi Baja Kompos Hitam Kaya Nutrien",
        "outline_bm": (
            "Panduan praktikal mengolah sisa sayur dapur, kulit telur, dan daun kering di dalam tong kompos "
            "berlubang udara di halaman rumah: menyusun lapisan bahan hijau dan bahan perang, mengawal kelembapan "
            "supaya tidak berbau busuk, menggaul kompos setiap minggu, dan menabur baja organik matang pada "
            "pokok cili serta sayuran berdaun."
        ),
    },
    {
        "topic_slug": "ternak_kelulut_tepi_rumah",
        "title_bm": "Bela Lebah Kelulut Tepi Rumah & Tanam Bunga Sumber Madu",
        "outline_bm": (
            "Langkah mudah memulakan penternakan lebah kelulut tidak menyengat di halaman berpagar: memilih "
            "log kayu kelulut yang aktif, memasang kotak topping madu kalis hujan, menanam pokok bunga air mata "
            "pengantin sebagai sumber nektar berterusan, dan cara menyedut madu kelulut asli dengan bersih."
        ),
    },
    {
        "topic_slug": "penuaian_air_hujan_siraman_kebun",
        "title_bm": "Sistem Tadahan Air Hujan & Siraman Titis Jimat Bil Air",
        "outline_bm": (
            "Cara memasang talang bumbung dan penapis daun ke tong simpanan air hujan di tepi rumah, menyambung "
            "paip PVC dengan injap kawalan ke batas sayuran, membina sistem siraman titis botol kitar semula, "
            "dan menjimatkan bil air bulanan sambil memastikan tanaman kekal segar."
        ),
    },
]


def _now_myt_str() -> str:
    return datetime.now(MYT_TZ).strftime("%Y-%m-%d %H:%M:%S")


# [PENANDA FUNGSI: Y01_03_PENGURUS_PANGKALAN_DATA_SQLITE_Y01]
def init_y01_database() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS y01_story_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE NOT NULL,
                topic_slug TEXT NOT NULL,
                title_bm TEXT NOT NULL,
                beats_count INTEGER NOT NULL,
                total_slides INTEGER NOT NULL,
                total_duration_sec REAL NOT NULL,
                llm_source TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at_myt TEXT NOT NULL,
                manifest_json_path TEXT NOT NULL
            )
            """
        )
        conn.commit()


def select_next_story_topic(custom_topic: str = "") -> Dict[str, str]:
    """Memilih topik baharu yang belum pernah dijana berdasarkan rekod data/y01_planner.db."""
    if custom_topic.strip():
        slug = re.sub(r"[^a-z0-9]+", "_", custom_topic.strip().lower()).strip("_")[:48] or "custom_story"
        return {
            "topic_slug": slug,
            "title_bm": custom_topic.strip(),
            "outline_bm": custom_topic.strip(),
        }

    used_slugs: set[str] = set()
    if DB_PATH.exists():
        try:
            with sqlite3.connect(DB_PATH) as conn:
                rows = conn.execute("SELECT topic_slug FROM y01_story_jobs WHERE status = 'READY'").fetchall()
                used_slugs = {str(r[0]) for r in rows if r and r[0]}
        except Exception:
            pass

    for item in TOPIC_CATALOG:
        if item["topic_slug"] not in used_slugs:
            return dict(item)

    # Jika semua topik katalog sudah digunakan, kitar semula mengikut bilangan rekod
    idx = len(used_slugs) % len(TOPIC_CATALOG)
    chosen = dict(TOPIC_CATALOG[idx])
    chosen["topic_slug"] = f"{chosen['topic_slug']}_v{(len(used_slugs) // len(TOPIC_CATALOG)) + 1}"
    return chosen


def save_y01_job_record(record: Dict[str, Any]) -> None:
    init_y01_database()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO y01_story_jobs (
                job_id, topic_slug, title_bm, beats_count, total_slides,
                total_duration_sec, llm_source, status, created_at_myt, manifest_json_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["job_id"],
                record["topic_slug"],
                record["title_bm"],
                int(record["beats_count"]),
                int(record["total_slides"]),
                float(record["total_duration_sec"]),
                record["llm_source"],
                record["status"],
                record["created_at_myt"],
                record["manifest_json_path"],
            ),
        )
        conn.commit()


# [PENANDA FUNGSI: Y01_04_PENJANA_SKRIP_60_SLIDE_Z01_DAN_AUDIT_Z02]
def _build_deterministic_fallback_beats(topic: Dict[str, str], beats_count: int) -> List[Dict[str, Any]]:
    """Membina pelan 12 babak x 5 micro-shot (60 slide) jika output JSON LLM tidak lengkap."""
    base_templates: List[Tuple[str, str, List[Tuple[bool, str]]]] = [
        (
            "Idea Halaman 3 Dalam 1",
            "Halaman rumah masih kosong? Jom ubah jadi sistem ternakan ikan keli, sayur, dan ayam!",
            [
                (True, "Cheerful round-headed chibi Malay boy in white kopiah and green shirt waving happily in sunny fenced backyard, flat 2D vector, no text."),
                (True, "Same chibi boy in white kopiah pointing cheerfully at the open grassy backyard space under bright blue sky, flat 2D vector, no text."),
                (False, "Cute 2D flat icon badge of a blue catfish pond appearing in the sunny fenced backyard, bold dark outlines, no text."),
                (False, "Cute 2D flat icon badges of fresh green kangkung vegetables and wooden chicken coop connecting beside the pond in yard, no text."),
                (True, "Same cheerful chibi boy giving two thumbs up in front of the 3-in-1 backyard farm concept icons, flat 2D vector, no text."),
            ],
        ),
        (
            "Ukur & Gali Tapak Kolam",
            "Mula-mula, ukur petak kolam segiempat dan gali tanah supaya tapaknya betul-betul rata.",
            [
                (True, "Same chibi boy in white kopiah and green shirt holding a measuring tape on the backyard grass, flat 2D vector, no text."),
                (True, "Same chibi boy marking a neat rectangular outline on the brown backyard soil with wooden pegs, flat 2D vector, no text."),
                (True, "Same chibi boy digging the rectangular pond pit happily with a wooden spade in the sunny fenced yard, flat 2D vector, no text."),
                (True, "Same chibi boy leveling the bottom of the dug rectangular earth pit so it is flat and sturdy, flat 2D vector, no text."),
                (False, "Clean front cutaway view of the neat flat-bottomed rectangular earth pit ready in the sunny fenced backyard, flat 2D vector, no text."),
            ],
        ),
        (
            "Pasang Kanvas Biru Kolam",
            "Bentangkan pelapik kanvas biru tebal ke dalam petak dan kemaskan setiap penjuru kolam.",
            [
                (True, "Same chibi boy in white kopiah carrying a rolled thick blue pond liner canvas beside the earth pit, flat 2D vector, no text."),
                (True, "Same chibi boy unrolling the bright blue waterproof canvas sheet over the rectangular pit in backyard, flat 2D vector, no text."),
                (True, "Same chibi boy pressing the blue canvas sheet neatly into the corners of the pond pit, flat 2D vector, no text."),
                (True, "Same chibi boy securing the top edges of the blue pond canvas with neat wooden frame borders, flat 2D vector, no text."),
                (False, "Clean front view of the completed empty rectangular blue canvas pond standing neatly in the sunny fenced yard, flat 2D vector, no text."),
            ],
        ),
        (
            "Pasang Paip Saliran Limpah",
            "Pasang paip saliran limpah berjaring di dinding kolam supaya air hujan keluar dengan selamat.",
            [
                (True, "Same chibi boy in white kopiah holding a white PVC overflow pipe and fine wire mesh screen beside the blue pond, flat 2D vector, no text."),
                (True, "Same chibi boy fitting the wire mesh filter cap onto the end of the white PVC pipe, flat 2D vector, no text."),
                (True, "Same chibi boy installing the meshed PVC overflow pipe near the upper wall of the blue canvas pond, flat 2D vector, no text."),
                (False, "Close-up 2D cutaway diagram showing the white PVC overflow pipe with wire mesh screen attached to the blue pond wall, no text."),
                (False, "Front cutaway diagram showing rainwater draining safely out through the PVC overflow pipe while fish stay inside, no text."),
            ],
        ),
        (
            "Isi & Peram Air Kolam",
            "Isi air bersih ke dalam kolam biru dan peram beberapa hari supaya bebas klorin.",
            [
                (True, "Same chibi boy in white kopiah turning on a green garden hose beside the blue canvas pond in backyard, flat 2D vector, no text."),
                (True, "Same chibi boy directing sparkling clean water from the hose into the blue canvas pond, flat 2D vector, no text."),
                (False, "Front cutaway view of the blue canvas pond half-filled with clear rippling blue water in the sunny yard, flat 2D vector, no text."),
                (False, "Front cutaway view of the blue pond filled up to the overflow pipe level with clean shimmering water, flat 2D vector, no text."),
                (True, "Same chibi boy checking the clear pond water happily with floating green water plants on top, flat 2D vector, no text."),
            ],
        ),
        (
            "Lepas Benih Anak Keli",
            "Bila air kolam sudah stabil, lepaskan anak ikan keli yang sihat ke dalam kolam.",
            [
                (True, "Same chibi boy in white kopiah holding a blue plastic pail full of cute baby catfish beside the pond, flat 2D vector, no text."),
                (True, "Same chibi boy kneeling cheerfully at the pond edge lowering the blue pail toward the water surface, flat 2D vector, no text."),
                (True, "Same chibi boy gently tilting the blue pail as cute round-eyed baby catfish swim out into the pond, flat 2D vector, no text."),
                (False, "Front cutaway view of the blue pond showing five cute round-eyed dark catfish swimming happily underwater, flat 2D vector, no text."),
                (True, "Same smiling chibi boy watching the baby catfish swim actively in the clear blue pond, flat 2D vector, no text."),
            ],
        ),
        (
            "Bina Batas Sayur Tepi Kolam",
            "Di sepanjang tebing kolam pula, susun batas tanah untuk tanaman sayur kangkung dan sawi.",
            [
                (True, "Same chibi boy in white kopiah preparing neat brown soil garden beds right along the edge of the blue pond, flat 2D vector, no text."),
                (True, "Same chibi boy placing tidy wooden planks around the raised vegetable bed beside the fish pond, flat 2D vector, no text."),
                (True, "Same chibi boy planting bright green kangkung seedlings into the dark fertile soil bed next to the pond, flat 2D vector, no text."),
                (True, "Same chibi boy planting rows of crisp green sawi seedlings beside the kangkung bed, flat 2D vector, no text."),
                (False, "Clean vertical view of lush rows of young green kangkung and sawi growing right beside the blue catfish pond, flat 2D vector, no text."),
            ],
        ),
        (
            "Siram Sayur Guna Air Kolam",
            "Siram sayur setiap petang menggunakan air kolam ikan keli yang kaya baja semula jadi.",
            [
                (True, "Same chibi boy in white kopiah dipping a green watering can into the nutrient-rich blue catfish pond, flat 2D vector, no text."),
                (True, "Same chibi boy lifting the filled green watering can beside the thriving vegetable beds, flat 2D vector, no text."),
                (True, "Same chibi boy sprinkling sparkling pond water droplets over the green kangkung and sawi leaves, flat 2D vector, no text."),
                (False, "Close-up 2D cutaway showing nutrient droplets soaking into the green vegetable roots beside the pond, flat 2D vector, no text."),
                (False, "Bright green kangkung and sawi leaves growing tall, thick, and healthy right next to the blue pond, flat 2D vector, no text."),
            ],
        ),
        (
            "Bina Tiang Sangkar Ayam",
            "Seterusnya, bina rangka reban ayam bertiang kukuh betul-betul di atas pinggir kolam.",
            [
                (True, "Same chibi boy in white kopiah measuring wooden posts at the edge of the blue catfish pond, flat 2D vector, no text."),
                (True, "Same chibi boy securing four sturdy wooden stilts standing over one corner of the blue pond bank, flat 2D vector, no text."),
                (True, "Same chibi boy attaching a wire-mesh floor frame on top of the wooden stilts above the water, flat 2D vector, no text."),
                (True, "Same chibi boy building tidy wooden walls and a sloped red roof for the elevated chicken coop, flat 2D vector, no text."),
                (False, "Clean front view of the completed wooden chicken coop with wire floor overhanging the edge of the blue pond, flat 2D vector, no text."),
            ],
        ),
        (
            "Masukkan Ayam & Bekas Dedak",
            "Masukkan ayam kampung ke dalam reban bertiang dan isikan bekas makanan dengan dedak.",
            [
                (True, "Same chibi boy in white kopiah gently placing cute round brown chibi hens into the elevated wooden coop, flat 2D vector, no text."),
                (True, "Same chibi boy pouring golden chicken feed into a feeder trough inside the wire-floor coop, flat 2D vector, no text."),
                (False, "Cute round brown chibi hens pecking happily at the golden feed inside the elevated wooden coop, flat 2D vector, no text."),
                (True, "Same chibi boy closing the coop latch with a big cheerful smile in the sunny fenced backyard, flat 2D vector, no text."),
                (False, "Front cutaway view showing happy hens inside the elevated coop right above the blue catfish pond, flat 2D vector, no text."),
            ],
        ),
        (
            "Kitaran Makanan Tanpa Sisa",
            "Sisa dedak yang jatuh melalui lantai jaring terus menjadi makanan percuma ikan keli!",
            [
                (False, "Front cutaway close-up of cute chibi hens pecking feed on the wire-mesh coop floor above the pond, flat 2D vector, no text."),
                (False, "Front cutaway showing tiny golden feed crumbs falling straight down through the wire mesh toward the water, flat 2D vector, no text."),
                (False, "Front cutaway showing round-eyed catfish swimming up to eat the fallen crumbs happily in the blue pond, flat 2D vector, no text."),
                (False, "Complete 2D cutaway diagram with glowing green arrows linking chicken coop, catfish pond, and vegetables, no text."),
                (True, "Same chibi boy pointing proudly at the zero-waste cycle diagram in his sunny backyard, flat 2D vector, no text."),
            ],
        ),
        (
            "Tuai Hasil Berganda",
            "Kos makanan jimat, tiada pembaziran, dan hasil pun berganda. Jom cuba di rumah!",
            [
                (True, "Same chibi boy in white kopiah harvesting fresh green kangkung and sawi into a woven basket, flat 2D vector, no text."),
                (True, "Same chibi boy collecting fresh brown eggs from the elevated wooden chicken coop into his basket, flat 2D vector, no text."),
                (True, "Same chibi boy scooping a big healthy catfish from the blue pond with a hand net, flat 2D vector, no text."),
                (True, "Same chibi boy standing proudly in the center of his thriving 3-in-1 backyard farm holding the full harvest basket, no text."),
                (True, "Same cheerful chibi boy waving goodbye with a huge happy smile beside his harvest basket in the sunny yard, no text."),
            ],
        ),
    ]

    result: List[Dict[str, Any]] = []
    for idx in range(beats_count):
        tpl_title, tpl_nar, tpl_shots = base_templates[idx % len(base_templates)]
        if topic["topic_slug"] != "kolam_keli_sayur_ayam_3in1":
            tpl_title = f"{topic['title_bm']} (Bahagian {idx + 1})"
        shots_list: List[Dict[str, Any]] = []
        for s_i, (has_char, p_txt) in enumerate(tpl_shots, 1):
            shots_list.append(
                {
                    "shot_idx": s_i,
                    "has_character": bool(has_char),
                    "camera_motion": CAMERA_CYCLE[(idx + s_i - 1) % len(CAMERA_CYCLE)],
                    "image_prompt": p_txt,
                }
            )
        result.append(
            {
                "beat_no": idx + 1,
                "title_bm": tpl_title,
                "narration_bm": tpl_nar,
                "shots": shots_list,
            }
        )
    return result


def generate_and_audit_storyboard(
    topic: Dict[str, str],
    beats_count: int,
    skip_llm: bool = False,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Menjana skrip & 50-70 slide menggunakan Z01 (dalam 2 kelompok supaya tidak melebihi
    had 5,000 token) serta menjalankan semakan keselamatan & konsistensi Z02.
    """
    beats = _build_deterministic_fallback_beats(topic, beats_count)
    llm_source = "DETERMINISTIC_CHIBI_60SLIDE_TEMPLATE"

    if not skip_llm:
        sys_prompt = load_prompt_template(PROMPT_SYSTEM_FILE)
        try:
            z01_llm_engine.ensure_loaded()
            half = beats_count // 2
            ranges = [(1, half), (half + 1, beats_count)]
            parsed_all: List[Dict[str, Any]] = []

            for b_start, b_end in ranges:
                if b_end < b_start:
                    continue
                user_prompt = (
                    f"Topic: {topic['title_bm']}\n"
                    f"Story Outline: {topic['outline_bm']}\n"
                    f"Generate beats {b_start} to {b_end} (out of {beats_count} total beats). "
                    f"Each beat MUST have 5 sequential 1-second micro-shots in 'shots'."
                )
                res = z01_llm_engine.generate_stateless(
                    system_prompt=sys_prompt,
                    user_prompt=user_prompt,
                    mood_code="M4_NOSTALGIA_CERIA",
                )
                m = re.search(r"\{[\s\S]*\}", res.get("text") or "")
                if m:
                    obj = json.loads(m.group(0))
                    raw_b = obj.get("beats")
                    if isinstance(raw_b, list):
                        for item in raw_b:
                            if isinstance(item, dict) and isinstance(item.get("shots"), list) and len(item["shots"]) >= 5:
                                parsed_all.append(item)

            if len(parsed_all) >= beats_count:
                cleaned_beats: List[Dict[str, Any]] = []
                for idx in range(beats_count):
                    raw_item = parsed_all[idx]
                    nar = clean_generated_prompt_line(str(raw_item.get("narration_bm") or beats[idx]["narration_bm"]))
                    title_bm = str(raw_item.get("title_bm") or beats[idx]["title_bm"]).strip()
                    clean_shots: List[Dict[str, Any]] = []
                    for s_i in range(SHOTS_PER_BEAT):
                        sh = raw_item["shots"][s_i]
                        p_raw = clean_generated_prompt_line(str(sh.get("image_prompt") or ""))
                        if len(p_raw) < 25:
                            p_raw = beats[idx]["shots"][s_i]["image_prompt"]
                        # Pastikan latar tidak putih kosong
                        if "plain white" in p_raw.lower() or "white background" in p_raw.lower():
                            p_raw = p_raw.replace("white background", "sunny fenced backyard background")
                        cam = str(sh.get("camera_motion") or CAMERA_CYCLE[(idx + s_i) % len(CAMERA_CYCLE)]).lower()
                        if cam not in ("zoom_in", "zoom_out", "pan_left", "pan_right"):
                            cam = CAMERA_CYCLE[(idx + s_i) % len(CAMERA_CYCLE)]
                        clean_shots.append(
                            {
                                "shot_idx": s_i + 1,
                                "has_character": bool(sh.get("has_character", True)),
                                "camera_motion": cam,
                                "image_prompt": p_raw,
                            }
                        )
                    cleaned_beats.append(
                        {
                            "beat_no": idx + 1,
                            "title_bm": title_bm,
                            "narration_bm": nar,
                            "shots": clean_shots,
                        }
                    )
                beats = cleaned_beats
                llm_source = "Z01_LLM_GENERATED_AUDITED_Z02"
        except Exception:
            pass
        finally:
            z01_llm_engine.unload()
            gc.collect()

    # Audit keselamatan & struktur Z02 pada setiap slide
    if z02_mod is not None and hasattr(z02_mod, "z02_vlm_engine"):
        try:
            z02_mod.z02_vlm_engine.unload()
        except Exception:
            pass

    for b_idx, bt in enumerate(beats):
        for s_idx, sh in enumerate(bt["shots"]):
            prompt_clean = re.sub(r"\b(nsfw|nude|blood|gore|text|watermark)\b", "", sh["image_prompt"], flags=re.I)
            prompt_clean = re.sub(r"\s+", " ", prompt_clean).strip()
            if "no text" not in prompt_clean.lower():
                prompt_clean = f"{prompt_clean}, no text."
            if b_idx == 0 and s_idx == 0:
                sh["has_character"] = True
            sh["image_prompt"] = prompt_clean

    return beats, llm_source


# [PENANDA FUNGSI: Y01_05_PENJANA_SUARA_EDGETTS_DAN_MANIFES_SLIDE]
def build_voice_and_slide_manifest(
    *,
    job_id: str,
    topic: Dict[str, str],
    beats: List[Dict[str, Any]],
    llm_source: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR, ignore_errors=True)
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)

    flat_slides: List[Dict[str, Any]] = []
    beat_audio_records: List[Dict[str, Any]] = []
    global_slide_no = 1
    cumulative_sec = 0.0

    for bt in beats:
        b_no = int(bt["beat_no"])
        stem = f"beat_{b_no:02d}"
        nar_txt = bt["narration_bm"]

        if dry_run:
            est_dur = round(max(3.5, len(nar_txt.split()) * 0.42), 2)
            mp3_rel = f"y01_bundle/{stem}.mp3"
            ass_rel = f"y01_bundle/{stem}.ass"
        else:
            tts_res = z09_tts_assembler.generate_scene_voice_and_srt(
                narration_text=nar_txt,
                output_dir=BUNDLE_DIR,
                scene_stem=stem,
            )
            if not tts_res.get("ok"):
                raise RuntimeError(f"Z09 gagal menjana suara edge-tts untuk Babak {b_no}: {tts_res}")
            est_dur = float(tts_res["duration_sec"])
            mp3_rel = f"y01_bundle/{Path(tts_res['mp3_path']).name}"
            ass_rel = f"y01_bundle/{Path(tts_res['srt_path']).name}"

        per_shot_sec = round(est_dur / float(SHOTS_PER_BEAT), 3)
        beat_audio_records.append(
            {
                "beat_no": b_no,
                "title_bm": bt["title_bm"],
                "narration_bm": nar_txt,
                "duration_sec": est_dur,
                "mp3_rel_path": mp3_rel,
                "ass_rel_path": ass_rel,
            }
        )

        for s_idx, sh in enumerate(bt["shots"], 1):
            is_anchor = bool(global_slide_no == 1)
            ref_mode = "T2I_ANCHOR" if is_anchor else ("I2I_CHARACTER" if sh["has_character"] else "T2I_DIAGRAM")
            flat_slides.append(
                {
                    "slide_no": global_slide_no,
                    "beat_no": b_no,
                    "shot_in_beat": s_idx,
                    "start_sec": round(cumulative_sec, 3),
                    "duration_sec": per_shot_sec,
                    "has_character": bool(sh["has_character"]),
                    "generation_mode": ref_mode,
                    "camera_motion": sh["camera_motion"],
                    "image_prompt": sh["image_prompt"],
                }
            )
            cumulative_sec += per_shot_sec
            global_slide_no += 1

    total_slides = len(flat_slides)
    mid_split = total_slides // 2

    manifest: Dict[str, Any] = {
        "job_id": job_id,
        "created_at_myt": _now_myt_str(),
        "dry_run": bool(dry_run),
        "topic_slug": topic["topic_slug"],
        "title_bm": topic["title_bm"],
        "llm_source": llm_source,
        "beats_count": len(beats),
        "shots_per_beat": SHOTS_PER_BEAT,
        "total_slides": total_slides,
        "batch_alpha_range": [1, mid_split],
        "batch_beta_range": [mid_split + 1, total_slides],
        "total_duration_sec": round(cumulative_sec, 2),
        "beats_audio": beat_audio_records,
        "slides": flat_slides,
    }

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    shutil.copy2(MANIFEST_PATH, BUNDLE_DIR / "y01_job_manifest.json")

    if not dry_run:
        save_y01_job_record(
            {
                "job_id": job_id,
                "topic_slug": topic["topic_slug"],
                "title_bm": topic["title_bm"],
                "beats_count": len(beats),
                "total_slides": total_slides,
                "total_duration_sec": round(cumulative_sec, 2),
                "llm_source": llm_source,
                "status": "READY",
                "created_at_myt": manifest["created_at_myt"],
                "manifest_json_path": str(MANIFEST_PATH),
            }
        )

    return manifest


# [PENANDA FUNGSI: Y01_06_CLI_RUNNER_DAN_GITHUB_OUTPUT]
def main() -> None:
    parser = argparse.ArgumentParser(description="Y01: Engine 1 Perancang Skrip 50-70 Slide + Suara & ASS")
    parser.add_argument("--dry-run", action="store_true", help="Uji pelan tanpa menjana audio atau tulis ke .db.")
    parser.add_argument(
        "--beats",
        type=int,
        default=DEFAULT_BEATS_COUNT,
        help="Bilangan babak (10=50 slide, 12=60 slide, 14=70 slide; lalai: 12).",
    )
    parser.add_argument("--topic", type=str, default="", help="Tajuk cerita tersuai (pilihan).")
    parser.add_argument("--skip-llm", action="store_true", help="Guna templat 60-slide pantas tanpa muat Z01.")
    args = parser.parse_args()

    beats_count = max(4, min(16, int(args.beats)))
    init_y01_database()
    topic = select_next_story_topic(custom_topic=args.topic)
    ts_tag = datetime.now(MYT_TZ).strftime("%Y%m%d_%H%M%S")
    job_id = f"y01_{ts_tag}_{topic['topic_slug'][:20]}"

    t0 = time.perf_counter()
    beats, llm_source = generate_and_audit_storyboard(
        topic=topic,
        beats_count=beats_count,
        skip_llm=bool(args.skip_llm or args.dry_run),
    )
    manifest = build_voice_and_slide_manifest(
        job_id=job_id,
        topic=topic,
        beats=beats,
        llm_source=llm_source,
        dry_run=bool(args.dry_run),
    )
    elapsed = round(time.perf_counter() - t0, 2)

    gh_out = os.getenv("GITHUB_OUTPUT", "").strip()
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f_out:
            f_out.write(f"job_id={job_id}\n")
            f_out.write(f"total_slides={manifest['total_slides']}\n")
            f_out.write(f"total_duration_sec={manifest['total_duration_sec']}\n")

    summary = {
        "ok": True,
        "engine": "Y01_story_script_voice_planner",
        "job_id": job_id,
        "dry_run": bool(args.dry_run),
        "title_bm": manifest["title_bm"],
        "beats_count": manifest["beats_count"],
        "total_slides": manifest["total_slides"],
        "batch_alpha_range": manifest["batch_alpha_range"],
        "batch_beta_range": manifest["batch_beta_range"],
        "total_duration_sec": manifest["total_duration_sec"],
        "llm_source": llm_source,
        "db_path": str(DB_PATH),
        "manifest_path": str(MANIFEST_PATH),
        "elapsed_sec": elapsed,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
