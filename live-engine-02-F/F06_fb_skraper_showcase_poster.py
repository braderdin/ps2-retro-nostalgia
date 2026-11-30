#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN PENERBITAN KATALOG SKRAPER KE FB (F06)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F06_fb_skraper_showcase_poster.py
#
# FUNGSI UTAMA:
# 1. Memilih 1 game PS2 berstatus `READY` & `UNPOSTED` daripada:
#    `/home/braderdin/ps2-retro-nostalgia/data/ps2_skraper_catalog.db`
#    (mengecualikan 100% rekod `NOT_FOUND`, menyemak kunci pendua di 10 shard
#    Redis `F03`, dan mengitar semula pusingan hanya apabila semua game sah
#    telah selesai diterbitkan).
# 2. Menggilirkan 4 Mod Penalaan Model `Qwen3.5-4B-Q4_K_M.gguf` secara adil:
#    - M1_FAKTA_KETAT       (temp=0.35, top_p=0.82, top_k=30, repeat_penalty=1.15)
#    - M2_ULASAN_KOLEKTOR   (temp=0.45, top_p=0.85, top_k=35, repeat_penalty=1.16)
#    - M3_PLOT_SINEMATIK    (temp=0.65, top_p=0.90, top_k=45, repeat_penalty=1.15)
#    - M4_NOSTALGIA_EKSPRESIF (temp=0.72, top_p=0.92, top_k=50, repeat_penalty=1.18)
# 3. Pemprosesan Berasingan Tanpa Sejarah Chat (`1 Tugasan = 1 Panggilan Stateless`):
#    - Panggilan 1: Kapsyen utama Bahasa Melayu (450–850 aksara) berpandukan
#      sinopsis rasmi + soalan interaksi di penghujung ayat.
#    - Panggilan 2: Komen Pertama (soalan interaksi pembaca spesifik sinopsis).
# 4. Muat naik serentak 3 aset media B2 (`Box 2D` + `Screenshot` + `Video Gameplay`):
#    - Album Utama FB: Foto #1 `Box 2D` + Foto #2 `Screenshot Gameplay`.
#    - Komen #1: Soalan interaksi janaan AI + pautan tontonan klip `Video Gameplay`.
#    - Komen #2: 18 variasi templat promosi santai + pautan produk Shopee.
# ==============================================================================

import argparse
import importlib.util
import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from llama_cpp import Llama
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))


def _load_local_module(mod_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Gagal memuatkan modul {mod_name} dari {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


fcfg = _load_local_module("F01_scraper_config", CURRENT_DIR / "F01_scraper_config.py")
f02 = _load_local_module("F02_scraper_b2_proxy_client", CURRENT_DIR / "F02_scraper_b2_proxy_client.py")
f03 = _load_local_module("F03_scraper_redis_sharded", CURRENT_DIR / "F03_scraper_redis_sharded.py")
f04 = _load_local_module("F04_scraper_vector_sharded", CURRENT_DIR / "F04_scraper_vector_sharded.py")

ps2art_b2_proxy = f02.ps2art_b2_proxy
ps2art_redis = f03.ps2art_redis
ps2art_vector = f04.ps2art_vector

MYT = timezone(timedelta(hours=8))

SKRAPER_DB_PATH: Path = fcfg.DATA_DIR / "ps2_skraper_catalog.db"
MIN_CAPTION_CHARS = 450
MAX_CAPTION_CHARS = 850

# ==============================================================================
# 1. EMPAT MOD PENALAAN AI TERPILIH (BERGILIR-GILIR SECARA ADIL)
# ==============================================================================
AI_MOOD_PRESETS: List[Dict[str, Any]] = [
    {
        "code": "M1_FAKTA_KETAT",
        "name": "Mod 1 :: Fakta Sinopsis Ketat",
        "temperature": 0.35,
        "top_p": 0.82,
        "top_k": 30,
        "repeat_penalty": 1.15,
        "style_prompt": (
            "Gaya penceritaan berfakta, jelas, dan tersusun dalam Bahasa Melayu santai Malaysia. "
            "Huraikan jalan cerita utama, watak, dan tarikan permainan ini berpandukan 100% sinopsis "
            "rasmi tanpa menambah maklumat rekaan. Akhiri perenggan terakhir dengan satu ayat soalan "
            "ringkas yang mengajak pembaca berkongsi kenangan mereka."
        ),
    },
    {
        "code": "M2_ULASAN_KOLEKTOR",
        "name": "Mod 2 :: Ulasan Kolektor Retro",
        "temperature": 0.45,
        "top_p": 0.85,
        "top_k": 35,
        "repeat_penalty": 1.16,
        "style_prompt": (
            "Gaya ulasan santai seorang pengumpul khazanah PlayStation 2 di Malaysia. "
            "Sentuh tahun terbitan, pembangun/penerbit, genre, serta inti pati cerita permainan "
            "berdasarkan sinopsis rasmi dengan nada menghargai nostalgia. Tutup kapsyen dengan "
            "satu pertanyaan mesra kepada komuniti berkaitan pengalaman bermain tajuk ini."
        ),
    },
    {
        "code": "M3_PLOT_SINEMATIK",
        "name": "Mod 3 :: Hook Sinematik & Plot Utama",
        "temperature": 0.65,
        "top_p": 0.90,
        "top_k": 45,
        "repeat_penalty": 1.15,
        "style_prompt": (
            "Gaya penceritaan dramatik yang memikat perhatian sejak ayat pertama. "
            "Gambarkan konflik utama atau misi mendebarkan permainan ini mengikut fakta sinopsis asal "
            "dalam Bahasa Melayu semula jadi, dan akhiri dengan ajakan bersembang di ruangan komen."
        ),
    },
    {
        "code": "M4_NOSTALGIA_EKSPRESIF",
        "name": "Mod 4 :: Ekspresif & Mesra Ruang Tamu",
        "temperature": 0.72,
        "top_p": 0.92,
        "top_k": 50,
        "repeat_penalty": 1.18,
        "style_prompt": (
            "Gaya bercerita yang hidup, mesra, dan menggamit memori lepak main PS2 bersama kawan atau "
            "adik-beradik di ruang tamu. Terangkan keunikan plot dan gameplay permainan ini berpandukan "
            "sinopsis rasmi, kemudian tutup dengan soalan santai yang memancing reaksi pembaca."
        ),
    },
]

# ==============================================================================
# 2. LAPAN BELAS (18) VARIASI TEMPLAT KOMEN PROMOSI PRODUK SHOPEE
# ==============================================================================
SHOPEE_COMMENT_TEMPLATES: List[Dict[str, str]] = [
    {
        "id": "SHP_T01",
        "text": (
            "Rindu nak layan balik game {title} atau koleksi PS2 zaman dulu? Kami ada sediakan "
            "Pendrive Game PS2 Plug & Play siap isi game pilihan terus cucuk kat konsol:\n"
            "👉 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T02",
        "text": (
            "Konsol PS2 lama kat rumah masih elok tapi CD dah calar? Boleh guna Pendrive PS2 siap game "
            "macam {title} dan puluhan tajuk klasik lain, terus main tanpa pening kepala:\n"
            "🎮 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T03",
        "text": (
            "Nak simpan progress misi {title} supaya tak hilang bila tutup konsol? Pastikan guna "
            "Memory Card PS2 yang stabil serta Pendrive Game siap pasang di sini:\n"
            "💾 Memory Card: {mc_url}\n"
            "🕹️ Pendrive Game: {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T04",
        "text": (
            "Bagi peminat genre {genre}, memang puas hati kalau dapat layan semula {title} di skrin TV. "
            "Boleh tengok pakej Pendrive PS2 & aksesori lengkap kedai kami di Shopee:\n"
            "🛒 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T05",
        "text": (
            "Hujung minggu ni kalau nak mengimbau nostalgia era 2000-an dengan {title}, kami ada "
            "stok Pendrive PS2 siap uji satu per satu sebelum pos:\n"
            "🔥 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T06",
        "text": (
            "Tak perlu susah payah cari CD lama lagi—cucuk sahaja Pendrive PS2 terus boleh layan "
            "koleksi klasik termasuk {title}. Semak pilihan kapasiti di sini:\n"
            "👉 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T07",
        "text": (
            "Tengah mencari Memory Card PS2 untuk save game {title} atau nak tambah koleksi game "
            "dalam Pendrive? Singgah tengok senarai penuh di Shopee kami:\n"
            "💾 {mc_url}\n"
            "🎮 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T08",
        "text": (
            "Ramai tanya kat mana nak dapat koleksi game PS2 macam {title} yang terus boleh main kat "
            "PS2 Fat atau Slim. Boleh terus semak pautan kedai Shopee di bawah:\n"
            "🕹️ {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T09",
        "text": (
            "Simpan nostalgia PS2 anda elok-elok! Untuk yang nak tambah koleksi game retro seperti "
            "{title} dalam satu pendrive kemas, boleh tengok kat sini:\n"
            "✨ {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T10",
        "text": (
            "Layan {title} memang makan berjam-jam nak habiskan setiap misi. Jangan lupa sediakan "
            "Memory Card PS2 yang cukup ruang save & Pendrive game siap isi:\n"
            "💾 {mc_url}\n"
            "🔥 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T11",
        "text": (
            "Khas untuk geng PS2 Malaysia yang masih simpan konsol legenda kat rumah—boleh tambah "
            "koleksi {title} dan ratusan tajuk lain melalui Pendrive PS2 kami:\n"
            "👉 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T12",
        "text": (
            "Lens PS2 dah lemah nak baca cakera? Tukar ke cara moden guna Pendrive Game PS2—lebih "
            "lancar untuk layan {title} dan game kegemaran anda:\n"
            "🎮 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T13",
        "text": (
            "Nak hadiahkan diri sendiri kenangan zaman sekolah dulu dengan {title}? Jom usha "
            "pakej Pendrive Game PS2 siap pasang di kedai Shopee kami:\n"
            "🛒 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T14",
        "text": (
            "Setiap pendrive PS2 kami diuji terlebih dahulu supaya anda tinggal cucuk dan terus "
            "main tajuk klasik seperti {title}. Lihat pilihan di sini:\n"
            "🕹️ {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T15",
        "text": (
            "Dari game aksi sampai ke sukan dan pengembaraan macam {title}, semuanya boleh dimuatkan "
            "dalam Pendrive PS2 mengikut pilihan saiz anda:\n"
            "👉 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T16",
        "text": (
            "Pastikan save data {title} anda selamat dengan Memory Card PS2 yang diuji berfungsi "
            "baik, atau dapatkan sekali set Pendrive Game PS2 di sini:\n"
            "💾 {mc_url}\n"
            "🎮 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T17",
        "text": (
            "Bila tengok balik paparan {title} ni memang rasa nak pasang semula PS2 malam ni! "
            "Kalau perlukan Pendrive siap game PS2, boleh terus klik pautan ini:\n"
            "🔥 {pendrive_url}"
        ),
    },
    {
        "id": "SHP_T18",
        "text": (
            "Koleksi lengkap era PlayStation 2 termasuk {title} sedia untuk dibawa pulang dalam "
            "Pendrive Plug & Play. Semak harga & senarai game di Shopee:\n"
            "🛒 {pendrive_url}"
        ),
    },
]


# ==============================================================================
# 3. PEMILIHAN GAME PINTAR (ELAK NOT_FOUND & KITAR SEMULA BILA SEMUA HABIS)
# ==============================================================================
def _clean_wal(db_path: Path) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def get_active_cycle_number() -> int:
    val = ps2art_redis.get_json("showcase:cycle_number")
    if isinstance(val, int) and val >= 1:
        return val
    return 1


def select_next_unposted_game(db_path: Path) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Memilih 1 tajuk game berstatus `READY` (mengabaikan `NOT_FOUND` sepenuhnya)
    yang belum diterbitkan pada pusingan semasa. Jika kesemua tajuk sah sudah
    diterbitkan, pusingan ditetapkan semula secara automatik.
    """
    if not db_path.exists():
        raise FileNotFoundError(f"Pangkalan data katalog tidak ditemui: {db_path}")

    cycle_no = get_active_cycle_number()
    recent_hist = ps2art_redis.get_rolling_history(stream="skraper_showcase", limit=15)
    recent_uids = {str(h.get("game_uid") or "") for h in recent_hist}

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        candidates = conn.execute(
            """
            SELECT *
            FROM skraper_games
            WHERE catalog_status = 'READY'
              AND fb_post_status = 'UNPOSTED'
              AND box2d_uploaded = 1
              AND screenshot_uploaded = 1
              AND LENGTH(TRIM(box2d_proxy_url)) > 10
              AND LENGTH(TRIM(screenshot_proxy_url)) > 10
            ORDER BY fb_post_count ASC, RANDOM()
            LIMIT 40
            """
        ).fetchall()

        # Jika semua game READY dalam DB sudah POSTED -> mulakan pusingan baharu
        if not candidates:
            ready_total = conn.execute(
                "SELECT COUNT(*) FROM skraper_games WHERE catalog_status = 'READY'"
            ).fetchone()[0]
            if ready_total == 0:
                return None, cycle_no

            cycle_no += 1
            ps2art_redis.set_json("showcase:cycle_number", cycle_no)
            conn.execute(
                """
                UPDATE skraper_games
                SET fb_post_status = 'UNPOSTED'
                WHERE catalog_status = 'READY'
                """
            )
            conn.commit()

            candidates = conn.execute(
                """
                SELECT *
                FROM skraper_games
                WHERE catalog_status = 'READY'
                  AND fb_post_status = 'UNPOSTED'
                  AND box2d_uploaded = 1
                  AND screenshot_uploaded = 1
                ORDER BY fb_post_count ASC, RANDOM()
                LIMIT 40
                """
            ).fetchall()

        for row in candidates:
            g = dict(row)
            uid = str(g["game_uid"])
            if uid in recent_uids:
                continue
            dup_fp = f"showcase_cycle_{cycle_no}:{uid}"
            is_dup, _ = ps2art_redis.is_duplicate_fingerprint(dup_fp)
            if is_dup:
                conn.execute(
                    "UPDATE skraper_games SET fb_post_status = 'POSTED' WHERE game_uid = ?",
                    (uid,),
                )
                conn.commit()
                continue
            return g, cycle_no

        if candidates:
            return dict(candidates[0]), cycle_no
        return None, cycle_no
    finally:
        conn.close()
        _clean_wal(db_path)


def mark_game_as_posted_in_db(db_path: Path, game_uid: str) -> None:
    now_iso = datetime.now(tz=MYT).isoformat()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            UPDATE skraper_games
            SET fb_post_status = 'POSTED',
                fb_post_count = fb_post_count + 1,
                last_posted_at_iso = ?,
                updated_at_iso = ?
            WHERE game_uid = ?
            """,
            (now_iso, now_iso, game_uid),
        )
        conn.commit()
    finally:
        conn.close()
    _clean_wal(db_path)


# ==============================================================================
# 4. ENJIN AI STATELESS (`QWEN3.5-4B-Q4_K_M.GGUF` — 1 TUGASAN = 1 PANGGILAN)
# ==============================================================================
def load_qwen_text_engine() -> Llama:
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
        f"[yellow]⏳ Memuat turun model dari Hugging Face Hub ({gguf_info['hf_repo_id']})...[/yellow]"
    )
    return Llama.from_pretrained(
        repo_id=gguf_info["hf_repo_id"],
        filename=gguf_info["hf_model_filename"],
        n_ctx=2048,
        n_threads=4,
        verbose=False,
    )


def _clean_ai_output(raw_text: str) -> str:
    txt = raw_text or ""
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE)
    txt = re.sub(
        r"^(?:kapsyen|komen|tajuk|cerita|hasil|output)\s*:\s*",
        "",
        txt.strip(),
        flags=re.IGNORECASE,
    )
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"#\w+", "", txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n\n".join(ln for ln in lines if ln).strip()


def _trim_at_sentence_boundary(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut_zone = text[:max_chars]
    last_stop = max(cut_zone.rfind("."), cut_zone.rfind("!"), cut_zone.rfind("?"))
    if last_stop >= MIN_CAPTION_CHARS:
        return cut_zone[: last_stop + 1].strip()
    return cut_zone.rstrip(" ,;:-") + "."


def pick_next_ai_mood() -> Dict[str, Any]:
    codes = [m["code"] for m in AI_MOOD_PRESETS]
    picked_code = ps2art_redis.pick_least_used_item("llm_mood_presets", codes) or codes[0]
    for m in AI_MOOD_PRESETS:
        if m["code"] == picked_code:
            return m
    return AI_MOOD_PRESETS[0]


def generate_main_caption_stateless(
    llm: Llama,
    mood: Dict[str, Any],
    game: Dict[str, Any],
) -> str:
    """
    Panggilan AI #1 (Stateless): Menjana kapsyen utama 450–850 aksara berdasarkan
    sinopsis rasmi game berserta ayat interaksi pembaca di bahagian akhir.
    """
    system_prompt = (
        "Anda ialah penulis kandungan halaman Facebook 'PS2 Retro Nostalgia' di Malaysia.\n"
        "PERATURAN WAJIB:\n"
        "1. Tulis dalam Bahasa Melayu Malaysia yang natural, lancar, dan sedap dibaca.\n"
        "2. PANJANG SASARAN: Mesti antara 520 hingga 820 aksara (had mutlak 450–850 aksara) "
        "supaya penceritaan sempat dihabiskan dengan sempurna.\n"
        "3. ANTI-HALUSINASI: Gunakan HANYA fakta daripada maklumat game dan sinopsis rasmi yang "
        "diberikan. Jangan reka watak atau jalan cerita palsu.\n"
        "4. INTERAKSI PEMBACA: Pada akhir perenggan terakhir, wajib sertakan satu ayat soalan atau "
        "ajakan komen santai yang berkait terus dengan jalan cerita game ini.\n"
        "5. FORMAT BERSIH: Terus tulis 2 hingga 3 perenggan tanpa label 'Kapsyen:', tanpa hashtag (#), "
        "dan tanpa sebarang pautan URL."
    )

    user_prompt = (
        f"MOD GAYA PENULISAN ({mood['name']}):\n{mood['style_prompt']}\n\n"
        f"MAKLUMAT RASMI GAME PS2:\n"
        f"- Tajuk Rasmi: {game['title']}\n"
        f"- Wilayah: {game['region']}\n"
        f"- Tahun Keluaran: {game.get('release_year') or 'Era PS2'}\n"
        f"- Pembangun: {game.get('developer') or '-'}\n"
        f"- Penerbit: {game.get('publisher') or '-'}\n"
        f"- Genre: {game.get('genre') or '-'}\n"
        f"- Bilangan Pemain: {game.get('players') or '1'}\n"
        f"- Sinopsis Rasmi: {game['synopsis_en']}\n\n"
        "Hasilkan 1 kapsyen lengkap Bahasa Melayu (520–820 aksara) yang diakhiri dengan "
        "interaksi pembaca berdasarkan sinopsis di atas:"
    )

    best_caption = ""
    for attempt in range(1, 3):
        llm.reset()
        resp: Any = llm.create_chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=float(mood["temperature"]),
            top_p=float(mood["top_p"]),
            top_k=int(mood["top_k"]),
            repeat_penalty=float(mood["repeat_penalty"]),
            max_tokens=430,
        )
        cleaned = _clean_ai_output(str(resp["choices"][0]["message"]["content"] or ""))
        trimmed = _trim_at_sentence_boundary(cleaned, MAX_CAPTION_CHARS)
        if len(trimmed) > len(best_caption):
            best_caption = trimmed
        if MIN_CAPTION_CHARS <= len(trimmed) <= MAX_CAPTION_CHARS:
            return trimmed

    return best_caption


def generate_first_comment_interaction_stateless(
    llm: Llama,
    mood: Dict[str, Any],
    game: Dict[str, Any],
) -> str:
    """
    Panggilan AI #2 (Stateless Berasingan): Menjana 1 komen pertama berbentuk
    soalan sembang santai yang spesifik mengikut plot/sinopsis game tersebut.
    """
    system_prompt = (
        "Anda ialah admin halaman Facebook 'PS2 Retro Nostalgia' di Malaysia. "
        "Tugas anda hanya menulis SATU komen pertama yang ringkas (110 hingga 230 aksara) "
        "untuk memulakan perbualan di ruangan komen berdasarkan sinopsis game PS2 yang diberi. "
        "Gunakan Bahasa Melayu santai, mesra, tanpa hashtag (#), tanpa link, dan tanpa label."
    )
    user_prompt = (
        f"Tajuk Game: {game['title']} ({game.get('release_year') or 'PS2'})\n"
        f"Genre: {game.get('genre') or '-'}\n"
        f"Sinopsis: {str(game.get('synopsis_en') or '')[:450]}\n\n"
        "Tulis 1 soalan komen santai yang membuatkan peminat PS2 teringat momen atau misi dalam game ini:"
    )

    llm.reset()
    resp: Any = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=min(0.75, float(mood["temperature"]) + 0.08),
        top_p=float(mood["top_p"]),
        top_k=int(mood["top_k"]),
        repeat_penalty=float(mood["repeat_penalty"]),
        max_tokens=140,
    )
    comment_txt = _clean_ai_output(str(resp["choices"][0]["message"]["content"] or ""))
    if len(comment_txt) > 260:
        comment_txt = comment_txt[:255].rstrip(" ,;:-") + "?"
    if not comment_txt:
        comment_txt = f"Korang dulu sempat habiskan game {game['title']} ni ke atau sangkut kat misi mana?"
    return comment_txt


def build_second_shopee_comment(game: Dict[str, Any]) -> Tuple[str, str]:
    """Memilih 1 daripada 18 templat promosi Shopee secara adil (Least-Used)."""
    tpl_ids = [t["id"] for t in SHOPEE_COMMENT_TEMPLATES]
    picked_id = ps2art_redis.pick_least_used_item("shopee_comment_templates", tpl_ids) or tpl_ids[0]
    chosen_tpl = next((t for t in SHOPEE_COMMENT_TEMPLATES if t["id"] == picked_id), SHOPEE_COMMENT_TEMPLATES[0])

    genre_first = str(game.get("genre") or "aksi klasik").split(",")[0].strip()
    rendered = chosen_tpl["text"].format(
        title=game["title"],
        genre=genre_first,
        pendrive_url=fcfg.PS2N_SHOPEE_PENDRIVE_URL,
        mc_url=fcfg.PS2N_SHOPEE_MC_URL,
    )
    return picked_id, rendered


# ==============================================================================
# 5. PENERBITAN KE FACEBOOK GRAPH API (ALBUM 2 GAMBAR + 2 KOMEN + VIDEO URL)
# ==============================================================================
def _fb_upload_unpublished_photo(photo_url: str) -> str:
    endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/photos"
    resp = requests.post(
        endpoint,
        data={
            "url": photo_url,
            "published": "false",
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=60,
    )
    data = resp.json()
    if resp.status_code != 200 or "id" not in data:
        raise RuntimeError(f"Gagal muat naik foto FB ({photo_url}): {data}")
    return str(data["id"])


def _fb_post_comment(fb_post_id: str, message_text: str) -> str:
    endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fb_post_id}/comments"
    resp = requests.post(
        endpoint,
        data={
            "message": message_text,
            "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
        },
        timeout=45,
    )
    data = resp.json()
    if resp.status_code != 200 or "id" not in data:
        raise RuntimeError(f"Gagal hantar komen FB pada {fb_post_id}: {data}")
    return str(data["id"])


def publish_showcase_to_facebook(
    game: Dict[str, Any],
    caption_text: str,
    comment_1_ai: str,
    comment_2_shopee: str,
) -> Dict[str, str]:
    if not fcfg.PS2N_FB_PAGE_ID or not fcfg.PS2N_FB_PAGE_TOKEN:
        raise RuntimeError("PS2N_FB_PAGE_ID atau PS2N_FB_PAGE_TOKEN tiada dalam konfigurasi.")

    box_url = str(game["box2d_proxy_url"]).strip()
    scr_url = str(game["screenshot_proxy_url"]).strip()
    vid_url = str(game.get("video_proxy_url") or "").strip()

    # 1. Muat naik 2 gambar tajam (Box 2D sebagai gambar utama + Screenshot Gameplay)
    photo_id_box = _fb_upload_unpublished_photo(box_url)
    photo_id_scr = _fb_upload_unpublished_photo(scr_url)

    # 2. Terbitkan hantaran album ke suapan Facebook Page
    feed_endpoint = f"{fcfg.PS2N_FB_GRAPH_BASE}/{fcfg.PS2N_FB_PAGE_ID}/feed"
    feed_payload = {
        "message": caption_text,
        "attached_media[0]": json.dumps({"media_fbid": photo_id_box}),
        "attached_media[1]": json.dumps({"media_fbid": photo_id_scr}),
        "access_token": fcfg.PS2N_FB_PAGE_TOKEN,
    }
    feed_resp = requests.post(feed_endpoint, data=feed_payload, timeout=60)
    feed_data = feed_resp.json()
    if feed_resp.status_code != 200 or "id" not in feed_data:
        raise RuntimeError(f"Gagal menerbitkan hantaran album FB: {feed_data}")

    fb_post_id = str(feed_data["id"])

    # 3. Komen #1: Soalan interaksi AI + pautan klip video gameplay B2 (jika ada)
    full_comment_1 = comment_1_ai
    if vid_url:
        full_comment_1 = f"{comment_1_ai}\n\n🎬 Tonton klip gameplay asal PS2 di sini:\n{vid_url}"

    c1_id = _fb_post_comment(fb_post_id, full_comment_1)
    time.sleep(1.5)

    # 4. Komen #2: Templat promosi produk Shopee
    c2_id = _fb_post_comment(fb_post_id, comment_2_shopee)

    return {
        "fb_post_id": fb_post_id,
        "photo_id_box2d": photo_id_box,
        "photo_id_screenshot": photo_id_scr,
        "comment_1_id": c1_id,
        "comment_2_id": c2_id,
    }


# ==============================================================================
# 6. ORKESTRATOR UTAMA CLI (`F06`)
# ==============================================================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="F06: Penerbit Automatik Katalog Game PS2 (Skraper) ke Facebook Page"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Uji pemilihan game, penjanaan 2 panggilan AI stateless & 2 komen tanpa post ke FB.",
    )
    parser.add_argument(
        "--mood",
        type=str,
        default="",
        help="Paksa kod mood tertentu (M1_FAKTA_KETAT, M2_ULASAN_KOLEKTOR, M3_PLOT_SINEMATIK, M4_NOSTALGIA_EKSPRESIF).",
    )
    args = parser.parse_args()

    t_start = time.time()
    lock_token: Optional[str] = None

    if not args.dry_run:
        lock_token = ps2art_redis.acquire_lock("f06_fb_showcase_run", ttl_seconds=600)
        if not lock_token:
            console.print("[yellow]⚠️ Satu proses F06 sedang berjalan. Larian ini dibatalkan untuk elak pertindihan.[/yellow]")
            return

    try:
        console.print(
            Panel.fit(
                "[bold cyan]PS2-RETRO-NOSTALGIA :: PENERBIT KATALOG SKRAPER FB (F06)[/bold cyan]\n"
                f"[dim]Mod: {'SIMULASI (--dry-run)' if args.dry_run else 'PRODUKSI LIVE FB'} | Sasaran: 450–850 Aksara + 2 Komen[/dim]",
                border_style="cyan",
            )
        )

        game, cycle_no = select_next_unposted_game(SKRAPER_DB_PATH)
        if not game:
            console.print("[bold red]❌ Tiada game berstatus READY ditemui dalam data/ps2_skraper_catalog.db![/bold red]")
            sys.exit(1)

        if args.mood:
            chosen_mood = next(
                (m for m in AI_MOOD_PRESETS if m["code"].lower() == args.mood.strip().lower()),
                pick_next_ai_mood(),
            )
        else:
            chosen_mood = pick_next_ai_mood()

        llm = load_qwen_text_engine()

        # Panggilan #1 (Stateless): Kapsyen Utama
        caption_text = generate_main_caption_stateless(llm=llm, mood=chosen_mood, game=game)

        # Panggilan #2 (Stateless): Komen Interaksi Pembaca
        comment_1_ai = generate_first_comment_interaction_stateless(llm=llm, mood=chosen_mood, game=game)

        # Komen #2: Templat Shopee
        tpl_id, comment_2_shopee = build_second_shopee_comment(game)

        console.print(
            Panel(
                f"[bold white]{caption_text}[/bold white]",
                title=(
                    f"[bold cyan]Kapsyen Utama ({len(caption_text)} aksara)[/bold cyan] | "
                    f"Game: [bold yellow]{game['title']}[/bold yellow] | Mood: [green]{chosen_mood['code']}[/green]"
                ),
                border_style="green",
            )
        )
        console.print(
            Panel(
                f"[bold cyan]Komen #1 (Interaksi AI + Video B2):[/bold cyan]\n{comment_1_ai}\n"
                f"[dim]Video Gameplay URL: {game.get('video_proxy_url') or '-'}[/dim]\n\n"
                f"[bold yellow]Komen #2 (Templat Shopee {tpl_id}):[/bold yellow]\n{comment_2_shopee}",
                title="Pratonton 2 Komen Bertingkat",
                border_style="yellow",
            )
        )

        if args.dry_run:
            console.print("[bold green]✅ Simulasi --dry-run F06 selesai tanpa menghantar ke Facebook.[/bold green]")
            return

        fb_res = publish_showcase_to_facebook(
            game=game,
            caption_text=caption_text,
            comment_1_ai=comment_1_ai,
            comment_2_shopee=comment_2_shopee,
        )

        post_uid = f"ps2art_fb_{game['game_uid']}_c{cycle_no}_{int(time.time())}"
        dup_fp = f"showcase_cycle_{cycle_no}:{game['game_uid']}"

        ps2art_redis.save_published_post(
            post_uid=post_uid,
            post_meta={
                "fb_post_id": fb_res["fb_post_id"],
                "game_uid": game["game_uid"],
                "game_title": game["title"],
                "region": game["region"],
                "cycle_no": cycle_no,
                "mood_code": chosen_mood["code"],
                "shopee_template_id": tpl_id,
                "box2d_url": game["box2d_proxy_url"],
                "screenshot_url": game["screenshot_proxy_url"],
                "video_url": game.get("video_proxy_url") or "",
            },
            dedup_fingerprint=dup_fp,
            dedup_ttl_seconds=180 * 86400,
        )
        ps2art_redis.push_rolling_history(
            {
                "post_uid": post_uid,
                "game_uid": game["game_uid"],
                "game_title": game["title"],
                "mood_code": chosen_mood["code"],
                "fb_post_id": fb_res["fb_post_id"],
            },
            stream="skraper_showcase",
            max_items=25,
        )
        ps2art_redis.increment_rotation_score("llm_mood_presets", chosen_mood["code"], delta=1.0)
        ps2art_redis.increment_rotation_score("shopee_comment_templates", tpl_id, delta=1.0)

        ps2art_vector.upsert_story_vector(
            post_uid=post_uid,
            game_title=game["title"],
            story_text=caption_text,
            extra_meta={
                "game_uid": game["game_uid"],
                "mood_code": chosen_mood["code"],
                "fb_post_id": fb_res["fb_post_id"],
            },
        )

        mark_game_as_posted_in_db(SKRAPER_DB_PATH, game["game_uid"])

        elapsed = round(time.time() - t_start, 2)
        tbl = Table(title="Laporan Siaran Katalog PS2 Berjaya (F06)", box=box.ROUNDED, header_style="bold green")
        tbl.add_column("Medan", style="bold white")
        tbl.add_column("Nilai", style="cyan")
        tbl.add_row("Tajuk Game PS2", f"{game['title']} ({game['region']})")
        tbl.add_row("Pusingan Katalog", f"Cycle #{cycle_no}")
        tbl.add_row("Mod AI Digunakan", f"{chosen_mood['name']} ({len(caption_text)} aksara)")
        tbl.add_row("Facebook Post ID", fb_res["fb_post_id"])
        tbl.add_row("Komen #1 (AI Interaksi + Video)", fb_res["comment_1_id"])
        tbl.add_row("Komen #2 (Shopee " + tpl_id + ")", fb_res["comment_2_id"])
        tbl.add_row("Masa Siap Keseluruhan", f"{elapsed} saat")
        console.print(tbl)

    finally:
        if lock_token:
            ps2art_redis.release_lock("f06_fb_showcase_run", lock_token)


if __name__ == "__main__":
    main()