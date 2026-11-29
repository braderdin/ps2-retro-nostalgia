#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - PENGIKIS KATALOG INDUK GAME PS2 (EXP14)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/exp/exp14_ps2_games_catalog_scraper.py
#
# FUNGSI UTAMA:
# 1. Pengambil HTML Pintar 3-Lapisan (`curl_cffi` -> `Camoufox` -> `requests`):
#    - Cuba `curl_cffi` (impersonate Chrome) terlebih dahulu untuk kelajuan tinggi.
#    - Jika `curl_cffi` gagal / disekat / HTML tidak lengkap, beralih secara
#      automatik kepada pelayar anti-pengesanan `Camoufox` (headless).
# 2. Penghurai Jadual Wikipedia Parsoid (`rowspan`/`colspan` + Ikon `Check-green.svg`):
#    - Mengesan ketersediaan wilayah melalui `data-sort-value="Yes"`, `table-yes2`,
#      dan `<img alt="Yes">` pada lajur `JP`, `EU / PAL`, dan `NA`.
#    - Mengasingkan `title` utama daripada `alt_titles` (judul alternatif selepas `•`).
# 3. Penapisan Keutamaan Wilayah Ketat (`USA > Europe > Japan`):
#    - Jika wujud di USA -> pilih `USA` (langkau Europe & Japan).
#    - Jika tiada di USA tetapi wujud di Europe -> pilih `Europe` (langkau Japan).
#    - Jika tiada di USA & Europe -> pilih `Japan` (eksklusif Jepun).
# 4. Menyimpan pangkalan data lengkap ke:
#    `/home/braderdin/ps2-retro-nostalgia/scraper-data/ps2_games_master_catalog.db`
# 5. Menyimpan 2 fail rujukan ringan (< 100 KB setiap satu) di:
#    - `/home/braderdin/ps2-retro-nostalgia/scraper-data/temp/wiki_ps2_table_sample.html`
#    - `/home/braderdin/ps2-retro-nostalgia/scraper-data/temp/ps2_catalog_sample_report.json`
# ==============================================================================

import importlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

console = Console()

# ==============================================================================
# KONFIGURASI LALUAN & URL SUMBER WIKIPEDIA
# ==============================================================================
MYT = timezone(timedelta(hours=8))

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
SCRAPER_DATA_DIR = PROJECT_ROOT / "scraper-data"
SCRAPER_TEMP_DIR = SCRAPER_DATA_DIR / "temp"

CATALOG_DB_PATH = SCRAPER_DATA_DIR / "ps2_games_master_catalog.db"
SAMPLE_HTML_PATH = SCRAPER_TEMP_DIR / "wiki_ps2_table_sample.html"
SAMPLE_JSON_PATH = SCRAPER_TEMP_DIR / "ps2_catalog_sample_report.json"

MAX_SAMPLE_FILE_BYTES = 92 * 1024  # Had ketat < 100 KB (92 KB)

WIKIPEDIA_PS2_SOURCES: List[Dict[str, str]] = [
    {
        "code": "WIKI_PS2_A_K",
        "label": "Wikipedia PS2 Games (A–K)",
        "url": "https://en.wikipedia.org/wiki/List_of_PlayStation_2_games_(A%E2%80%93K)",
    },
    {
        "code": "WIKI_PS2_L_Z",
        "label": "Wikipedia PS2 Games (L–Z)",
        "url": "https://en.wikipedia.org/wiki/List_of_PlayStation_2_games_(L%E2%80%93Z)",
    },
]

REGION_PRIORITY: Dict[str, int] = {
    "USA": 1,
    "Europe": 2,
    "Japan": 3,
}

UNRELEASED_TOKENS = {
    "",
    "—",
    "–",
    "-",
    "n/a",
    "na",
    "unreleased",
    "cancelled",
    "canceled",
    "tba",
    "tbd",
    "no",
    "none",
}


# ==============================================================================
# 1. PENGAMBIL HTML PINTAR 3-LAPISAN (`CURL_CFFI` -> `CAMOUFOX` -> `REQUESTS`)
# ==============================================================================
def _is_valid_wikipedia_games_html(html_text: str) -> bool:
    """Mengesahkan HTML yang dimuat turun benar-benar mengandungi jadual game PS2."""
    if not html_text or len(html_text) < 15_000:
        return False
    low = html_text.lower()
    return ("wikitable" in low) and ("playstation 2" in low) and ("title" in low)


def fetch_html_smart_fallback(url: str) -> Tuple[str, str]:
    """
    Memuat turun HTML dengan rantaian fallback pintar:
    1. `curl_cffi` (impersonate Chrome TLS fingerprint)
    2. `Camoufox` (pelayar headless anti-pengesanan jika curl_cffi gagal/disekat)
    3. `requests` (sandaran HTTP piawai)
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    errors: List[str] = []

    # Lapisan 1: curl_cffi
    try:
        cffi_req: Any = importlib.import_module("curl_cffi.requests")
        for profile in ("chrome", "safari"):
            resp = cffi_req.get(url, headers=headers, impersonate=profile, timeout=35)
            html_candidate = str(resp.text or "")
            if resp.status_code == 200 and _is_valid_wikipedia_games_html(html_candidate):
                return html_candidate, f"curl_cffi ({profile})"
            errors.append(f"curl_cffi({profile}): HTTP {resp.status_code}, len={len(html_candidate)}")
    except Exception as exc:
        errors.append(f"curl_cffi error: {exc}")

    # Lapisan 2: Camoufox (pelayar anti-bot apabila curl_cffi gagal)
    console.print(f"  [yellow]⚠️ curl_cffi gagal ({'; '.join(errors)}). Beralih ke Camoufox...[/yellow]")
    try:
        camou_sync: Any = importlib.import_module("camoufox.sync_api")
        CamoufoxCls: Any = getattr(camou_sync, "Camoufox")
        with CamoufoxCls(headless=True) as browser:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_selector("table.wikitable", timeout=25_000)
            html_camou = str(page.content() or "")
            if _is_valid_wikipedia_games_html(html_camou):
                return html_camou, "camoufox (headless)"
            errors.append(f"camoufox: jadual wikitable tidak lengkap (len={len(html_camou)})")
    except Exception as exc:
        errors.append(f"camoufox error: {exc}")

    # Lapisan 3: requests piawai
    console.print(f"  [yellow]⚠️ Camoufox tidak tersedia ({errors[-1]}). Mencuba requests...[/yellow]")
    std_req: Any = importlib.import_module("requests")
    resp2 = std_req.get(
        url,
        headers={
            "User-Agent": "PS2RetroNostalgiaCatalogBot/1.0 (https://github.com/braderdin/ps2-retro-nostalgia)",
            "Accept": "text/html,application/xhtml+xml",
        },
        timeout=35,
    )
    resp2.raise_for_status()
    return str(resp2.text), "requests (fallback)"


# ==============================================================================
# 2. PENGHURAI JADUAL WIKIPEDIA PARSOID + IKON WILAYAH (`CHECK-GREEN.SVG`)
# ==============================================================================
def _clean_cell_text(raw_tag: Tag) -> str:
    """Membersihkan teks sel jadual daripada nota kaki `[1]`, `<br>` dan ruang berlebihan."""
    clone = BeautifulSoup(str(raw_tag), "lxml")
    for sup in clone.find_all(["sup", "style", "script"]):
        sup.decompose()
    for br in clone.find_all("br"):
        br.replace_with(", ")
    txt = clone.get_text(" ", strip=True)
    txt = re.sub(r"\[[^\]]+\]", "", txt)
    txt = re.sub(r"\s*,\s*", ", ", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" ,")
    return txt


def _extract_primary_and_alt_titles(title_tag: Optional[Tag], fallback_text: str) -> Tuple[str, str]:
    """
    Memisahkan tajuk utama (English/Antarabangsa) daripada tajuk alternatif wilayah
    yang dipisahkan dengan simbol `•` atau `<br>` pada jadual Wikipedia.
    """
    if not isinstance(title_tag, Tag):
        parts = [p.strip(" •,") for p in fallback_text.split("•") if p.strip(" •,")]
        if not parts:
            return fallback_text.strip(), ""
        return parts[0], " | ".join(parts[1:])

    clone = BeautifulSoup(str(title_tag), "lxml")
    for junk in clone.find_all(["sup", "style", "script"]):
        junk.decompose()
    for br in clone.find_all("br"):
        br.replace_with("\n")

    raw_text = clone.get_text("", strip=False)
    raw_text = re.sub(r"\[[^\]]+\]", "", raw_text)
    segments: List[str] = []
    for line in raw_text.splitlines():
        for sub in line.split("•"):
            cleaned = re.sub(r"\s+", " ", sub).strip(" •\t\r\n")
            if cleaned:
                segments.append(cleaned)

    if not segments:
        return fallback_text.strip(), ""
    primary = segments[0]
    alt = " | ".join(segments[1:]) if len(segments) > 1 else ""
    return primary, alt


def _sanitize_iso_filename(title: str, region: str) -> str:
    """Menjana nama fail `.iso` piawai ScreenScraper / No-Intro / Redump."""
    clean = title.replace("//", "-").replace(":", " -").replace("/", "-").replace("\\", "-")
    clean = re.sub(r'[<>"|?*]', "", clean)
    clean = re.sub(r"-{2,}", "-", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    return f"{clean} ({region}).iso"


def _normalize_title_key(title: str) -> str:
    """Kunci penormalan tajuk untuk mengesan judul sama merentasi wilayah."""
    low = title.lower().strip()
    low = re.sub(r"\s*\([^)]*\)\s*$", "", low)
    return re.sub(r"[^a-z0-9]+", "", low)


def _is_region_released(cell_text: str, cell_tag: Optional[Tag] = None) -> bool:
    """
    Mengesahkan sama ada game diterbitkan di wilayah tersebut.
    Menyokong format Parsoid Wikipedia (`data-sort-value="Yes"`, `class="table-yes2"`,
    dan `<img alt="Yes" src="...Check-green.svg">`) serta teks tarikh biasa.
    """
    if isinstance(cell_tag, Tag):
        sort_val = str(cell_tag.get("data-sort-value", "")).strip().lower()
        if sort_val == "yes":
            return True
        if sort_val == "no":
            return False

        raw_classes = cell_tag.get("class")
        if isinstance(raw_classes, list):
            classes = [str(c).lower() for c in raw_classes]
        elif isinstance(raw_classes, str):
            classes = [raw_classes.lower()]
        else:
            classes = []

        if any("table-yes" in c for c in classes):
            return True
        if any("table-no" in c for c in classes):
            return False

        for img in cell_tag.find_all("img"):
            alt_txt = str(img.get("alt", "")).strip().lower()
            src_txt = str(img.get("src", "")).strip().lower()
            if alt_txt == "yes" or "check-green" in src_txt:
                return True

    if not cell_text:
        return False
    low = cell_text.lower().strip()
    if low in UNRELEASED_TOKENS:
        return False
    if "unreleased" in low or "cancel" in low or "not released" in low:
        return False
    if low in ("yes", "ya", "released"):
        return True
    return bool(re.search(r"(199\d|200\d|201\d|[a-z]{3,9}\s+\d{1,2})", low))


def _locate_game_tables(soup: BeautifulSoup) -> List[Tag]:
    """Mencari semua jadual senarai game PS2 yang sah pada halaman Wikipedia."""
    matched: List[Tag] = []
    for tbl in soup.find_all("table", class_="wikitable"):
        if not isinstance(tbl, Tag):
            continue
        header_txt = " ".join(th.get_text(" ", strip=True).lower() for th in tbl.find_all("th")[:14])
        has_title = "title" in header_txt
        has_region = any(k in header_txt for k in ("jp", "japan", "na", "north america", "eu", "europe", "pal"))
        if has_title and has_region and len(tbl.find_all("tr")) >= 5:
            matched.append(tbl)

    if not matched:
        raise RuntimeError("Jadual utama senarai game PS2 tidak ditemui pada halaman Wikipedia.")
    return matched


def _expand_table_grid(table_tag: Tag) -> List[List[Tuple[str, Optional[Tag]]]]:
    """Menukar jadual HTML ber-`rowspan`/`colspan` kepada grid 2D yang sekata."""
    grid: List[List[Tuple[str, Optional[Tag]]]] = []
    active_spans: Dict[int, Tuple[int, str, Optional[Tag]]] = {}

    for tr in table_tag.find_all("tr"):
        if not isinstance(tr, Tag):
            continue
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells and not active_spans:
            continue

        row_cells: List[Tuple[str, Optional[Tag]]] = []
        cell_iter = iter(cells)
        col_idx = 0

        while True:
            if col_idx in active_spans and active_spans[col_idx][0] > 0:
                rem, sp_text, sp_tag = active_spans[col_idx]
                row_cells.append((sp_text, sp_tag))
                if rem - 1 > 0:
                    active_spans[col_idx] = (rem - 1, sp_text, sp_tag)
                else:
                    del active_spans[col_idx]
                col_idx += 1
                continue

            next_cell = next(cell_iter, None)
            if next_cell is None:
                break

            c_text = _clean_cell_text(next_cell)
            try:
                r_span = max(1, int(str(next_cell.get("rowspan", "1"))))
            except ValueError:
                r_span = 1
            try:
                c_span = max(1, int(str(next_cell.get("colspan", "1"))))
            except ValueError:
                c_span = 1

            for offset in range(c_span):
                target_col = col_idx + offset
                row_cells.append((c_text, next_cell))
                if r_span > 1:
                    active_spans[target_col] = (r_span - 1, c_text, next_cell)

            col_idx += c_span

        if row_cells:
            grid.append(row_cells)

    return grid


def _map_header_columns(grid: List[List[Tuple[str, Optional[Tag]]]]) -> Tuple[int, Dict[str, int]]:
    """Memetakan kedudukan lajur `Title`, `Developer`, `Publisher`, `First released`, `JP`, `EU`, `NA`."""
    header_row_idx = 0
    col_map: Dict[str, int] = {}

    for r_i in range(min(3, len(grid))):
        headers = [c[0].lower() for c in grid[r_i]]
        if any("title" in h for h in headers):
            header_row_idx = r_i
            for idx, h in enumerate(headers):
                if "title" in h and "title" not in col_map:
                    col_map["title"] = idx
                elif "developer" in h and "developer" not in col_map:
                    col_map["developer"] = idx
                elif "publisher" in h and "publisher" not in col_map:
                    col_map["publisher"] = idx
                elif ("first" in h or "released" in h) and not any(x in h for x in ("japan", "america", "europe", "jp", "na", "eu")):
                    if "first_released" not in col_map:
                        col_map["first_released"] = idx
                elif h == "jp" or "japan" in h:
                    col_map["japan"] = idx
                elif h == "na" or "north america" in h or h == "usa":
                    col_map["north_america"] = idx
                elif h.startswith("eu") or "europe" in h or "pal" in h:
                    col_map["europe"] = idx
            break

    # Jika wilayah berada pada baris sub-header kedua
    if "japan" not in col_map and header_row_idx + 1 < len(grid):
        sub_headers = [c[0].lower() for c in grid[header_row_idx + 1]]
        if any(k in " ".join(sub_headers) for k in ("japan", "north america", "europe", "pal", "jp", "na", "eu")):
            for idx, h in enumerate(sub_headers):
                if h == "jp" or "japan" in h:
                    col_map["japan"] = idx
                elif h == "na" or "north america" in h or h == "usa":
                    col_map["north_america"] = idx
                elif h.startswith("eu") or "europe" in h or "pal" in h:
                    col_map["europe"] = idx
            header_row_idx += 1

    return header_row_idx, col_map


def parse_wikipedia_ps2_page(
    html_text: str,
    source_code: str,
    base_url: str,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Menghuraikan satu halaman senarai game PS2 Wikipedia dan mengembalikan
    senarai rekod mentah serta potongan HTML jadual (< 90 KB) untuk rujukan.
    """
    soup = BeautifulSoup(html_text, "lxml")
    tables = _locate_game_tables(soup)
    parsed_records: List[Dict[str, Any]] = []

    for tbl in tables:
        grid = _expand_table_grid(tbl)
        if len(grid) < 3:
            continue

        header_row_idx, col_map = _map_header_columns(grid)
        title_i = col_map.get("title", 0)
        dev_i = col_map.get("developer", 1)
        pub_i = col_map.get("publisher", 2)
        first_i = col_map.get("first_released", 3)
        jp_i = col_map.get("japan", 4)
        eu_i = col_map.get("europe", 5)
        na_i = col_map.get("north_america", 6)

        for row in grid[header_row_idx + 1 :]:
            if len(row) <= title_i:
                continue
            raw_title_txt, title_tag = row[title_i]
            if not raw_title_txt or raw_title_txt.lower() in ("title", "game"):
                continue

            primary_title, alt_titles = _extract_primary_and_alt_titles(title_tag, raw_title_txt)
            if not primary_title:
                continue

            wiki_href = ""
            if isinstance(title_tag, Tag):
                a_tag = title_tag.find("a", href=True)
                if isinstance(a_tag, Tag):
                    href_val = str(a_tag.get("href", ""))
                    if ("/wiki/" in href_val) and ("redlink=1" not in href_val):
                        wiki_href = urljoin(base_url, href_val)

            dev_txt = row[dev_i][0] if len(row) > dev_i else ""
            pub_txt = row[pub_i][0] if len(row) > pub_i else ""
            first_txt = row[first_i][0] if len(row) > first_i else ""

            jp_txt, jp_tag = row[jp_i] if len(row) > jp_i else ("", None)
            eu_txt, eu_tag = row[eu_i] if len(row) > eu_i else ("", None)
            na_txt, na_tag = row[na_i] if len(row) > na_i else ("", None)

            has_usa = _is_region_released(na_txt, na_tag)
            has_eu = _is_region_released(eu_txt, eu_tag)
            has_jp = _is_region_released(jp_txt, jp_tag)

            if has_usa:
                selected_region = "USA"
            elif has_eu:
                selected_region = "Europe"
            elif has_jp:
                selected_region = "Japan"
            else:
                continue

            parsed_records.append(
                {
                    "norm_key": _normalize_title_key(primary_title),
                    "title": primary_title,
                    "alt_titles": alt_titles,
                    "selected_region": selected_region,
                    "skraper_iso_filename": _sanitize_iso_filename(primary_title, selected_region),
                    "has_usa": 1 if has_usa else 0,
                    "has_europe": 1 if has_eu else 0,
                    "has_japan": 1 if has_jp else 0,
                    "first_released": first_txt,
                    "developer": dev_txt,
                    "publisher": pub_txt,
                    "wiki_url": wiki_href,
                    "source_page": source_code,
                }
            )

    sample_trs = tables[0].find_all("tr")[:24]
    sample_rows_html = "\n".join(str(tr) for tr in sample_trs)
    sample_doc = (
        "<!DOCTYPE html>\n<html lang='en'>\n<head><meta charset='utf-8'>"
        "<title>Sample Struktur Jadual Wikipedia PS2</title></head>\n<body>\n"
        "<table class='wikitable'>\n"
        f"{sample_rows_html}\n"
        "</table>\n</body>\n</html>\n"
    )
    return parsed_records, sample_doc


# ==============================================================================
# 3. PENYIMPANAN KE SQLITE (`ps2_games_master_catalog.db`) & FAIL SAMPEL < 100 KB
# ==============================================================================
def save_catalog_to_sqlite(db_path: Path, unique_games: List[Dict[str, Any]], scraped_iso: str) -> float:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ps2_games_catalog (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norm_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                alt_titles TEXT DEFAULT '',
                selected_region TEXT NOT NULL,
                skraper_iso_filename TEXT NOT NULL,
                has_usa INTEGER NOT NULL DEFAULT 0,
                has_europe INTEGER NOT NULL DEFAULT 0,
                has_japan INTEGER NOT NULL DEFAULT 0,
                first_released TEXT DEFAULT '',
                developer TEXT DEFAULT '',
                publisher TEXT DEFAULT '',
                wiki_url TEXT DEFAULT '',
                source_page TEXT DEFAULT '',
                skraper_status TEXT DEFAULT 'PENDING',
                b2_sync_status TEXT DEFAULT 'PENDING',
                fb_post_status TEXT DEFAULT 'PENDING',
                scraped_at_iso TEXT NOT NULL
            )
            """
        )
        cols = [r[1] for r in conn.execute("PRAGMA table_info(ps2_games_catalog)").fetchall()]
        if "alt_titles" not in cols:
            conn.execute("ALTER TABLE ps2_games_catalog ADD COLUMN alt_titles TEXT DEFAULT ''")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_ps2_region ON ps2_games_catalog(selected_region)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ps2_title ON ps2_games_catalog(title)")

        rows_payload = [
            (
                g["norm_key"],
                g["title"],
                g["alt_titles"],
                g["selected_region"],
                g["skraper_iso_filename"],
                g["has_usa"],
                g["has_europe"],
                g["has_japan"],
                g["first_released"],
                g["developer"],
                g["publisher"],
                g["wiki_url"],
                g["source_page"],
                scraped_iso,
            )
            for g in unique_games
        ]

        conn.executemany(
            """
            INSERT INTO ps2_games_catalog (
                norm_key, title, alt_titles, selected_region, skraper_iso_filename,
                has_usa, has_europe, has_japan,
                first_released, developer, publisher, wiki_url, source_page,
                scraped_at_iso
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(norm_key) DO UPDATE SET
                title = excluded.title,
                alt_titles = excluded.alt_titles,
                selected_region = excluded.selected_region,
                skraper_iso_filename = excluded.skraper_iso_filename,
                has_usa = excluded.has_usa,
                has_europe = excluded.has_europe,
                has_japan = excluded.has_japan,
                first_released = excluded.first_released,
                developer = excluded.developer,
                publisher = excluded.publisher,
                wiki_url = excluded.wiki_url,
                source_page = excluded.source_page,
                scraped_at_iso = excluded.scraped_at_iso
            """,
            rows_payload,
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)

    return round(db_path.stat().st_size / 1024.0, 1)


def write_bounded_reference_files(
    sample_html_path: Path,
    sample_json_path: Path,
    html_snippet: str,
    summary_stats: Dict[str, Any],
    unique_games: List[Dict[str, Any]],
) -> Tuple[float, float]:
    """Menyimpan fail rujukan HTML & JSON dengan jaminan saiz ketat < 100 KB."""
    sample_html_path.parent.mkdir(parents=True, exist_ok=True)

    encoded_html = html_snippet.encode("utf-8")
    if len(encoded_html) > MAX_SAMPLE_FILE_BYTES:
        trimmed_html = encoded_html[: MAX_SAMPLE_FILE_BYTES - 60].decode("utf-8", errors="ignore") + "\n</table></body></html>\n"
    else:
        trimmed_html = html_snippet
    sample_html_path.write_text(trimmed_html, encoding="utf-8")

    usa_samples = [g for g in unique_games if g["selected_region"] == "USA"][:15]
    eu_samples = [g for g in unique_games if g["selected_region"] == "Europe"][:15]
    jp_samples = [g for g in unique_games if g["selected_region"] == "Japan"][:15]

    json_payload = {
        "generated_at_myt": datetime.now(tz=MYT).isoformat(),
        "region_priority_rule": "USA > Europe (skip if USA exists) > Japan (skip if USA or Europe exists)",
        "summary_stats": summary_stats,
        "samples_by_selected_region": {
            "USA_samples": usa_samples,
            "Europe_exclusive_samples": eu_samples,
            "Japan_exclusive_samples": jp_samples,
        },
    }
    json_str = json.dumps(json_payload, indent=2, ensure_ascii=False)
    while len(json_str.encode("utf-8")) > MAX_SAMPLE_FILE_BYTES and len(usa_samples) > 3:
        usa_samples.pop()
        if eu_samples:
            eu_samples.pop()
        if jp_samples:
            jp_samples.pop()
        json_str = json.dumps(json_payload, indent=2, ensure_ascii=False)

    sample_json_path.write_text(json_str, encoding="utf-8")

    html_kb = round(sample_html_path.stat().st_size / 1024.0, 2)
    json_kb = round(sample_json_path.stat().st_size / 1024.0, 2)
    return html_kb, json_kb


# ==============================================================================
# 4. ORKESTRATOR UTAMA DENGAN PAPARAN PROGRESS TERMINAL (RICH)
# ==============================================================================
def main() -> None:
    t_start = time.time()
    now_iso = datetime.now(tz=MYT).isoformat()

    console.print(
        Panel.fit(
            "[bold cyan]EXP14 :: PENGIKIS KATALOG INDUK PLAYSTATION 2 (USA > EUROPE > JAPAN)[/bold cyan]\n"
            "[dim]Sumber: Wikipedia PS2 Games (A–K & L–Z) | Fallback: curl_cffi -> Camoufox -> requests[/dim]",
            border_style="cyan",
        )
    )

    raw_all: List[Dict[str, Any]] = []
    first_html_sample: str = ""
    fetch_backends: Dict[str, str] = {}

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Memulakan pengikisan senarai PS2...", total=len(WIKIPEDIA_PS2_SOURCES))

        for src in WIKIPEDIA_PS2_SOURCES:
            progress.update(task, description=f"Memuat turun & menghurai {src['label']}...")
            html_doc, backend_used = fetch_html_smart_fallback(src["url"])
            fetch_backends[src["code"]] = backend_used

            records, html_sample = parse_wikipedia_ps2_page(
                html_text=html_doc,
                source_code=src["code"],
                base_url=src["url"],
            )
            raw_all.extend(records)
            if not first_html_sample:
                first_html_sample = html_sample

            console.print(
                f"  [green]✅ {src['label']}[/green] selesai via [cyan]{backend_used}[/cyan] "
                f"— ditemui [bold white]{len(records):,}[/bold white] entri sah."
            )
            progress.advance(task)

    # Penapisan & Penyahduplikasian Mengikut Keutamaan Wilayah: USA > Europe > Japan
    dedup_map: Dict[str, Dict[str, Any]] = {}
    skipped_duplicates = 0
    upgraded_regions = 0

    for item in raw_all:
        n_key = item["norm_key"]
        if not n_key:
            continue

        if n_key not in dedup_map:
            dedup_map[n_key] = item
            continue

        existing = dedup_map[n_key]
        existing["has_usa"] = max(int(existing["has_usa"]), int(item["has_usa"]))
        existing["has_europe"] = max(int(existing["has_europe"]), int(item["has_europe"]))
        existing["has_japan"] = max(int(existing["has_japan"]), int(item["has_japan"]))

        new_prio = REGION_PRIORITY[item["selected_region"]]
        old_prio = REGION_PRIORITY[existing["selected_region"]]
        if new_prio < old_prio:
            item["has_usa"] = existing["has_usa"]
            item["has_europe"] = existing["has_europe"]
            item["has_japan"] = existing["has_japan"]
            dedup_map[n_key] = item
            upgraded_regions += 1
        else:
            skipped_duplicates += 1

    unique_games = sorted(dedup_map.values(), key=lambda x: x["title"].lower())

    usa_count = sum(1 for g in unique_games if g["selected_region"] == "USA")
    eu_count = sum(1 for g in unique_games if g["selected_region"] == "Europe")
    jp_count = sum(1 for g in unique_games if g["selected_region"] == "Japan")

    db_kb = save_catalog_to_sqlite(CATALOG_DB_PATH, unique_games, scraped_iso=now_iso)

    elapsed_sec = round(time.time() - t_start, 2)
    summary_stats = {
        "total_raw_entries_parsed": len(raw_all),
        "total_unique_games_saved": len(unique_games),
        "selected_usa_count": usa_count,
        "selected_europe_only_count": eu_count,
        "selected_japan_only_count": jp_count,
        "skipped_duplicate_entries": skipped_duplicates,
        "upgraded_to_higher_priority_region": upgraded_regions,
        "sqlite_db_path": str(CATALOG_DB_PATH),
        "sqlite_db_size_kb": db_kb,
        "fetch_backends": fetch_backends,
        "elapsed_sec": elapsed_sec,
    }

    html_kb, json_kb = write_bounded_reference_files(
        sample_html_path=SAMPLE_HTML_PATH,
        sample_json_path=SAMPLE_JSON_PATH,
        html_snippet=first_html_sample,
        summary_stats=summary_stats,
        unique_games=unique_games,
    )

    tbl = Table(title="Ringkasan Katalog Induk Game PS2 (EXP14)", box=box.ROUNDED, header_style="bold yellow")
    tbl.add_column("Metrik / Fail Output", style="bold white")
    tbl.add_column("Keputusan", style="cyan")
    tbl.add_row("Jumlah Entri Mentah Diimbas", f"{len(raw_all):,} entri")
    tbl.add_row("Jumlah Judul Unik Disimpan", f"[bold green]{len(unique_games):,} judul[/bold green]")
    tbl.add_row("Wilayah USA (Keutamaan #1)", f"{usa_count:,} game (Europe & Japan dilangkau)")
    tbl.add_row("Wilayah Europe (Keutamaan #2)", f"{eu_count:,} game (Tiada USA; Japan dilangkau)")
    tbl.add_row("Wilayah Japan (Keutamaan #3)", f"{jp_count:,} game (Eksklusif Jepun)")
    tbl.add_row("Duplikat Dilangkau / Dinaik Taraf", f"{skipped_duplicates:,} dilangkau | {upgraded_regions:,} dinaik taraf")
    tbl.add_row("Pangkalan Data SQLite (.db)", f"{CATALOG_DB_PATH} ({db_kb} KB)")
    tbl.add_row("Fail Rujukan HTML (<100 KB)", f"{SAMPLE_HTML_PATH} ({html_kb} KB)")
    tbl.add_row("Fail Rujukan JSON (<100 KB)", f"{SAMPLE_JSON_PATH} ({json_kb} KB)")
    tbl.add_row("Masa Siap Keseluruhan", f"{elapsed_sec} saat")
    console.print(tbl)

    prev_tbl = Table(title="Pratonton 12 Nama Fail Dummy ISO untuk Aplikasi Skraper", box=box.SIMPLE_HEAVY, header_style="bold green")
    prev_tbl.add_column("Judul Rasmi", style="white")
    prev_tbl.add_column("Wilayah Dipilih", justify="center", style="bold cyan")
    prev_tbl.add_column("Nama Fail Dummy ISO (Skraper)", style="yellow")
    for sample_g in unique_games[:12]:
        prev_tbl.add_row(sample_g["title"], sample_g["selected_region"], sample_g["skraper_iso_filename"])
    console.print(prev_tbl)


if __name__ == "__main__":
    main()