#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN SEMANTIK UPSTASH VECTOR 10-SHARD (F04)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F04_scraper_vector_sharded.py
#
# FUNGSI UTAMA (TERASING SEPENUHNYA UNTUK `live-engine-02-F`):
# 1. Mengagihkan vektor merentasi 10 indeks Upstash Vector (`PS2ART_VECTOR_01..10`)
#    mengikut hash kunci penghalaan (`zlib.crc32 % 10`) supaya beban carian dan
#    simpanan tersebar secara purata (~10% setiap akaun).
# 2. Penjanaan Vektor Semantik L2-Normalized 1536-Dimensi (`build_local_semantic_vector`)
#    yang selari 100% dengan indeks 1536D COSINE PS2ART tanpa sebarang kos API luar.
# 3. Pengindeksan & Carian Semantik Katalog Game PS2 (Skraper):
#    - `upsert_game_catalog_vector`: Menyimpan vektor sinopsis, genre, dan
#      pembangun bagi setiap tajuk game PS2.
#    - `find_similar_ps2_games`: Mencari game PS2 yang mempunyai tema, genre,
#      atau jalan cerita paling serasi untuk cadangan siri atau kompilasi.
# 4. Penapis Cerita AI Bertingkat (`check_semantic_duplicate`):
#    - Persamaan >= 95% -> disekat 60 hari.
#    - Persamaan >= 76% -> disekat 5 hari.
# 5. Pengkelasan & Carian Media Skraper (`cat_boxart_2d`, `cat_boxart_3d`,
#    `cat_screenshot_gameplay`, `cat_video_gameplay`, `cat_disc_wheel`).
# ==============================================================================

import hashlib
import math
import re
import sqlite3
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from upstash_vector import Index as VectorIndex

console = Console()

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import F01_scraper_config as fcfg

MYT = timezone(timedelta(hours=8))

# Prototaip kategori aset visual Skraper PS2
PS2_SKRAPER_MEDIA_PROTOTYPES: Dict[str, str] = {
    "cat_boxart_2d": (
        "playstation 2 front cover box art case jacket illustration official logo ntsc pal"
    ),
    "cat_boxart_3d": (
        "playstation 2 3d dvd case box spine cover angled render packaging"
    ),
    "cat_screenshot_gameplay": (
        "in-game screenshot gameplay hud health bar character action racing stadium battle scene"
    ),
    "cat_video_gameplay": (
        "gameplay video preview clip trailer motion recording ps2 footage"
    ),
    "cat_disc_wheel": (
        "game title logo wheel png transparent emblem cd dvd disc art"
    ),
}


def _record_vector_daily_ops(shard_index: int, ops_delta: int = 1) -> None:
    """Merekodkan kiraan operasi harian setiap indeks Vector ke SQLite lejar PS2ART."""
    if ops_delta <= 0:
        return
    day_str = datetime.now(tz=MYT).strftime("%Y-%m-%d")
    now_iso = datetime.now(tz=MYT).isoformat()
    db_path = fcfg.PS2ART_LEDGER_DB_PATH
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ps2art_cloud_ops_daily (
                    day_myt TEXT NOT NULL,
                    service_type TEXT NOT NULL,
                    account_index INTEGER NOT NULL,
                    ops_count INTEGER NOT NULL DEFAULT 0,
                    updated_at_iso TEXT NOT NULL,
                    PRIMARY KEY (day_myt, service_type, account_index)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO ps2art_cloud_ops_daily (day_myt, service_type, account_index, ops_count, updated_at_iso)
                VALUES (?, 'vector', ?, ?, ?)
                ON CONFLICT(day_myt, service_type, account_index) DO UPDATE SET
                    ops_count = ops_count + excluded.ops_count,
                    updated_at_iso = excluded.updated_at_iso
                """,
                (day_str, int(shard_index), int(ops_delta), now_iso),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def normalize_text_for_embedding(text: str) -> str:
    cleaned = re.sub(r"https?://\S+", " ", text.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return " ".join(cleaned.split())


def build_local_semantic_vector(text: str, dimension: int = 1536) -> List[float]:
    """
    Menjana vektor ciri semantik L2-normalized (default 1536 dimensi) daripada
    perkataan penuh, frasa 2-perkataan, dan trigram aksara.
    """
    norm_text = normalize_text_for_embedding(text)
    if not norm_text:
        norm_text = "playstation 2 classic game"

    vec = [0.0] * dimension
    words = norm_text.split()

    features: List[Tuple[str, float]] = [(w, 2.5) for w in words if len(w) >= 2]
    for i in range(len(words) - 1):
        features.append((f"{words[i]}_{words[i + 1]}", 3.0))

    padded = f" {norm_text} "
    for i in range(len(padded) - 2):
        features.append((padded[i : i + 3], 1.0))

    for feat, weight in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % dimension
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def compute_local_cosine_similarity(text_a: str, text_b: str, dimension: int = 512) -> float:
    va = build_local_semantic_vector(text_a, dimension=dimension)
    vb = build_local_semantic_vector(text_b, dimension=dimension)
    dot = sum(x * y for x, y in zip(va, vb))
    return round(max(0.0, min(1.0, dot)), 4)


def classify_ps2_media_category(filename_or_desc: str, hint_text: str = "") -> Tuple[str, float]:
    combined = f"{filename_or_desc} {hint_text}".strip()
    if not combined:
        return "cat_boxart_2d", 0.0

    best_cat = "cat_boxart_2d"
    best_score = -1.0
    for cat_key, proto_desc in PS2_SKRAPER_MEDIA_PROTOTYPES.items():
        score = compute_local_cosine_similarity(combined, proto_desc, dimension=512)
        if score > best_score:
            best_score = score
            best_cat = cat_key

    return best_cat, round(max(0.0, best_score), 4)


class PS2ArtVectorShardedManager:
    """
    Pengurus Semantik Berpusat Upstash Vector 10-Indeks khusus Katalog PS2 (`ps2art`).
    """

    def __init__(
        self,
        accounts: List[Dict[str, Any]] = fcfg.PS2ART_VECTOR_ACCOUNTS,
        namespace: str = "ps2art",
    ) -> None:
        self.accounts = sorted(accounts, key=lambda x: int(x.get("index", 0)))
        self.namespace = re.sub(r"[^a-zA-Z0-9_-]", "", namespace).lower() or "ps2art"
        self._clients: Dict[int, VectorIndex] = {}
        self._dim_cache: Dict[int, int] = {}

    def _ns_id(self, raw_id: str) -> str:
        clean_id = raw_id.strip()
        prefix = f"{self.namespace}:"
        return clean_id if clean_id.startswith(prefix) else f"{prefix}{clean_id}"

    def _strip_ns(self, stored_id: str) -> str:
        prefix = f"{self.namespace}:"
        return stored_id[len(prefix) :] if stored_id.startswith(prefix) else stored_id

    def select_shard_for_key(self, routing_key: str) -> Dict[str, Any]:
        """Memilih 1 daripada 10 indeks Upstash Vector secara purata (~10% setiap akaun)."""
        if not self.accounts:
            raise RuntimeError("Tiada akaun Upstash Vector PS2ART dikonfigurasikan dalam F01.")
        crc = zlib.crc32(routing_key.encode("utf-8")) & 0xFFFFFFFF
        slot = crc % len(self.accounts)
        return self.accounts[slot]

    def _get_client(self, shard: Dict[str, Any]) -> VectorIndex:
        idx = int(shard["index"])
        if idx not in self._clients:
            self._clients[idx] = VectorIndex(url=shard["url"], token=shard["token"])
        return self._clients[idx]

    def _get_dimension(self, shard: Dict[str, Any]) -> int:
        idx = int(shard["index"])
        if idx not in self._dim_cache:
            try:
                info = self._get_client(shard).info()
                self._dim_cache[idx] = int(getattr(info, "dimension", 1536) or 1536)
            except Exception:
                self._dim_cache[idx] = 1536
        return self._dim_cache[idx]

    # --------------------------------------------------------------------------
    # 1. OPERASI TERAS GENERIK (1536D L2-NORMALIZED VECTOR)
    # --------------------------------------------------------------------------
    def upsert_semantic_item(
        self,
        item_id: str,
        routing_key: str,
        semantic_text: str,
        metadata: Optional[Dict[str, Any]] = None,
        record_type: str = "game_catalog",
    ) -> Tuple[bool, int]:
        shard = self.select_shard_for_key(f"{self.namespace}:{routing_key.strip().lower()}")
        shard_idx = int(shard["index"])
        namespaced_id = self._ns_id(item_id)
        now_ts = int(time.time())

        full_meta: Dict[str, Any] = {
            "namespace": self.namespace,
            "record_type": record_type,
            "item_id": self._strip_ns(namespaced_id),
            "routing_key": routing_key.strip(),
            "snippet": semantic_text.strip()[:260],
            "vector_shard_index": shard_idx,
            "created_at": now_ts,
            "posted_epoch": now_ts,
        }
        if metadata:
            full_meta.update(metadata)
            if "posted_epoch" in metadata and "created_at" not in metadata:
                full_meta["created_at"] = int(metadata["posted_epoch"])
            elif "created_at" in metadata and "posted_epoch" not in metadata:
                full_meta["posted_epoch"] = int(metadata["created_at"])

        try:
            dim = self._get_dimension(shard)
            dense_vec = build_local_semantic_vector(semantic_text.strip(), dimension=dim)
            client = self._get_client(shard)
            client.upsert(
                vectors=[
                    {
                        "id": namespaced_id,
                        "vector": dense_vec,
                        "metadata": full_meta,
                    }
                ]
            )
            _record_vector_daily_ops(shard_idx, ops_delta=1)
            return True, shard_idx
        except Exception as exc:
            console.print(f"[bold red]❌ Ralat upsert PS2ART Vector #{shard_idx:02d}: {exc}[/bold red]")
            return False, shard_idx

    def search_semantic_items(
        self,
        routing_key: str,
        query_text: str,
        top_k: int = 5,
        record_type: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        shard = self.select_shard_for_key(f"{self.namespace}:{routing_key.strip().lower()}")
        shard_idx = int(shard["index"])

        try:
            dim = self._get_dimension(shard)
            dense_vec = build_local_semantic_vector(query_text.strip(), dimension=dim)
            client = self._get_client(shard)
            raw_matches = client.query(
                vector=dense_vec,
                top_k=max(top_k * 2, 8),
                include_metadata=True,
            )
            _record_vector_daily_ops(shard_idx, ops_delta=1)

            cleaned_results: List[Dict[str, Any]] = []
            for m in list(raw_matches or []):
                score = float(getattr(m, "score", 0.0) or 0.0)
                meta = dict(getattr(m, "metadata", None) or {})
                raw_id = str(getattr(m, "id", "") or "")

                item_ns = str(meta.get("namespace") or self.namespace).lower()
                if item_ns != self.namespace:
                    continue

                if record_type:
                    item_rtype = str(meta.get("record_type") or "").lower()
                    if item_rtype != record_type.lower():
                        continue

                cleaned_results.append(
                    {
                        "matched_id": self._strip_ns(raw_id),
                        "raw_vector_id": raw_id,
                        "score": round(score, 4),
                        "metadata": meta,
                    }
                )
                if len(cleaned_results) >= top_k:
                    break

            return cleaned_results, shard_idx
        except Exception as exc:
            console.print(f"[bold yellow]⚠️ Amaran carian PS2ART Vector #{shard_idx:02d}: {exc}[/bold yellow]")
            return [], shard_idx

    def delete_semantic_item(self, item_id: str, routing_key: str) -> bool:
        shard = self.select_shard_for_key(f"{self.namespace}:{routing_key.strip().lower()}")
        shard_idx = int(shard["index"])
        namespaced_id = self._ns_id(item_id)
        try:
            self._get_client(shard).delete(ids=[namespaced_id])
            _record_vector_daily_ops(shard_idx, ops_delta=1)
            return True
        except Exception:
            return False

    # --------------------------------------------------------------------------
    # 2. OPERASI KATALOG GAME PS2 SKRAPER (SINOPSIS, GENRE & CARIAN GAME SERUPA)
    # --------------------------------------------------------------------------
    def upsert_game_catalog_vector(
        self,
        norm_key: str,
        game_title: str,
        genre: str = "",
        developer: str = "",
        publisher: str = "",
        synopsis: str = "",
        region: str = "USA",
        extra_meta: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, int]:
        """Menyimpan profil semantik game PS2 dari Skraper/gamelist.xml ke indeks Vector."""
        clean_genre = genre.strip() or "Action"
        semantic_blob = (
            f"{game_title.strip()} | Genre: {clean_genre} | "
            f"Dev: {developer.strip()} | {synopsis.strip()}"
        )
        meta: Dict[str, Any] = {
            "norm_key": norm_key.strip(),
            "game_title": game_title.strip(),
            "genre": clean_genre,
            "developer": developer.strip(),
            "publisher": publisher.strip(),
            "region": region.strip(),
        }
        if extra_meta:
            meta.update(extra_meta)

        return self.upsert_semantic_item(
            item_id=f"game_{norm_key.strip()}",
            routing_key=f"genre:{clean_genre.lower()}",
            semantic_text=semantic_blob,
            metadata=meta,
            record_type="game_catalog",
        )

    def find_similar_ps2_games(
        self,
        genre: str,
        query_text: str,
        top_k: int = 5,
        min_score: float = 0.45,
        exclude_norm_keys: Optional[List[str]] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Mencari tajuk game PS2 lain yang mempunyai genre/sinopsis paling serasi."""
        clean_genre = genre.strip() or "Action"
        excluded = set(exclude_norm_keys or [])
        matches, shard_idx = self.search_semantic_items(
            routing_key=f"genre:{clean_genre.lower()}",
            query_text=f"Genre: {clean_genre} | {query_text.strip()}",
            top_k=max(top_k * 2, 10),
            record_type="game_catalog",
        )

        results: List[Dict[str, Any]] = []
        for m in matches:
            if m["score"] < min_score:
                continue
            meta = m["metadata"]
            n_key = str(meta.get("norm_key") or m["matched_id"].replace("game_", ""))
            if n_key in excluded:
                continue
            results.append(
                {
                    "norm_key": n_key,
                    "game_title": meta.get("game_title", ""),
                    "genre": meta.get("genre", clean_genre),
                    "region": meta.get("region", ""),
                    "score": m["score"],
                    "snippet": meta.get("snippet", ""),
                    "metadata": meta,
                }
            )
            if len(results) >= top_k:
                break

        return results, shard_idx

    # --------------------------------------------------------------------------
    # 3. PENAPIS PENDUA CERITA AI BERTINGKAT (60 HARI / 5 HARI)
    # --------------------------------------------------------------------------
    def upsert_story_vector(
        self,
        post_uid: str,
        game_title: str,
        story_text: str,
        extra_meta: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, int]:
        merged_meta: Dict[str, Any] = {"game_title": game_title.strip(), "post_uid": post_uid}
        if extra_meta:
            merged_meta.update(extra_meta)

        combined_text = f"{game_title.strip()} | {story_text.strip()}"
        return self.upsert_semantic_item(
            item_id=post_uid,
            routing_key=game_title or "ps2_showcase",
            semantic_text=combined_text,
            metadata=merged_meta,
            record_type="story",
        )

    def check_semantic_duplicate(
        self,
        game_title: str,
        candidate_story: str,
        similarity_threshold: float = 0.76,
        exact_threshold: float = 0.95,
        exact_cooldown_days: int = 60,
        similar_cooldown_days: int = 5,
        now_epoch: Optional[int] = None,
    ) -> Tuple[bool, Optional[Dict[str, Any]], int]:
        combined_text = f"{game_title.strip()} | {candidate_story.strip()}"
        matches, shard_idx = self.search_semantic_items(
            routing_key=game_title or "ps2_showcase",
            query_text=combined_text,
            top_k=5,
            record_type="story",
        )
        if not matches:
            return False, None, shard_idx

        current_ts = int(now_epoch or time.time())
        top_preview: Optional[Dict[str, Any]] = None

        for m in matches:
            score = float(m["score"])
            meta = m["metadata"]
            prev_ts = int(meta.get("posted_epoch") or meta.get("created_at") or current_ts)
            age_days = max(0.0, (current_ts - prev_ts) / 86400.0)

            info_obj = {
                "matched_id": m["matched_id"],
                "score": score,
                "age_days": round(age_days, 2),
                "game_title": meta.get("game_title", ""),
                "snippet": meta.get("snippet", ""),
                "metadata": meta,
            }
            if top_preview is None:
                top_preview = info_obj

            if score >= exact_threshold and age_days < exact_cooldown_days:
                info_obj["block_reason"] = f"Ayat hampir sama ({score*100:.1f}%) dalam {age_days:.1f} hari."
                return True, info_obj, shard_idx

            if score >= similarity_threshold and age_days < similar_cooldown_days:
                info_obj["block_reason"] = f"Ayat serupa ({score*100:.1f}%) dalam {age_days:.1f} hari."
                return True, info_obj, shard_idx

        return False, top_preview, shard_idx

    def delete_story_vector(self, post_uid: str, game_title: str) -> bool:
        return self.delete_semantic_item(item_id=post_uid, routing_key=game_title or "ps2_showcase")

    # --------------------------------------------------------------------------
    # 4. OPERASI SEMANTIK ASET MEDIA SKRAPER
    # --------------------------------------------------------------------------
    def upsert_media_vector(
        self,
        media_uid: str,
        category: str,
        visual_description: str,
        extra_meta: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, int]:
        clean_cat = category.strip().lower() or "cat_boxart_2d"
        meta: Dict[str, Any] = {"media_uid": media_uid, "category": clean_cat}
        if extra_meta:
            meta.update(extra_meta)

        return self.upsert_semantic_item(
            item_id=f"media_{media_uid}",
            routing_key=f"media:{clean_cat}",
            semantic_text=f"{clean_cat} | {visual_description.strip()}",
            metadata=meta,
            record_type="media",
        )

    # --------------------------------------------------------------------------
    # 5. SEMAKAN KESIHATAN KESEMUA 10 INDEKS UPSTASH VECTOR PS2ART
    # --------------------------------------------------------------------------
    def inspect_all_indexes(self) -> List[Dict[str, Any]]:
        summaries: List[Dict[str, Any]] = []
        for shard in self.accounts:
            idx = int(shard["index"])
            t0 = time.perf_counter()
            try:
                info = self._get_client(shard).info()
                latency_ms = (time.perf_counter() - t0) * 1000.0
                dim = int(getattr(info, "dimension", 0) or 0)
                self._dim_cache[idx] = dim or 1536
                summaries.append(
                    {
                        "index": idx,
                        "host": shard["url"].replace("https://", ""),
                        "online": True,
                        "dimension": dim,
                        "metric": str(getattr(info, "similarity_function", "-") or "-"),
                        "vector_count": int(getattr(info, "vector_count", 0) or 0),
                        "latency_ms": latency_ms,
                    }
                )
            except Exception:
                summaries.append(
                    {
                        "index": idx,
                        "host": shard["url"].replace("https://", ""),
                        "online": False,
                        "dimension": 0,
                        "metric": "-",
                        "vector_count": 0,
                        "latency_ms": (time.perf_counter() - t0) * 1000.0,
                    }
                )
        return summaries


# Singleton Instance utama untuk diimport oleh semua modul projek Skraper PS2
ps2art_vector = PS2ArtVectorShardedManager()
vector_sharded = ps2art_vector


# ==============================================================================
# DIAGNOSTIK KENDIRI (APABILA DIJALANKAN SECARA TERUS)
# ==============================================================================
if __name__ == "__main__":
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PS2ART VECTOR 10-INDEX ENGINE TEST (F04)[/bold cyan]\n"
            f"[dim]Namespace: '{ps2art_vector.namespace}' | Bilangan Indeks: {len(ps2art_vector.accounts)}[/dim]",
            border_style="cyan",
        )
    )

    probe_norm = f"f04_probe_gtasa_{int(time.time())}"
    up_ok, used_idx = ps2art_vector.upsert_game_catalog_vector(
        norm_key=probe_norm,
        game_title="Grand Theft Auto: San Andreas",
        genre="Action-Adventure",
        developer="Rockstar North",
        publisher="Rockstar Games",
        synopsis="Carl CJ Johnson returns to Los Santos to save his family and take control of the streets.",
        region="USA",
    )
    time.sleep(0.8)

    sim_games, _ = ps2art_vector.find_similar_ps2_games(
        genre="Action-Adventure",
        query_text="Los Santos open world street gang action mission",
        top_k=2,
    )
    clean_ok = ps2art_vector.delete_semantic_item(f"game_{probe_norm}", routing_key="genre:action-adventure")

    all_stats = ps2art_vector.inspect_all_indexes()

    tbl = Table(title="Status Langsung 10 Indeks Upstash Vector (PS2ART)", box=box.ROUNDED, header_style="bold yellow")
    tbl.add_column("Indeks", justify="center", style="cyan")
    tbl.add_column("Host Upstash Vector", style="white")
    tbl.add_column("Dimensi", justify="right", style="yellow")
    tbl.add_column("Metrik", justify="center", style="magenta")
    tbl.add_column("Bil. Vektor", justify="right", style="white")
    tbl.add_column("Latensi", justify="right", style="dim")
    tbl.add_column("Status", justify="center")

    for st in all_stats:
        tbl.add_row(
            f"#{st['index']:02d}",
            st["host"],
            str(st["dimension"]),
            st["metric"],
            str(st["vector_count"]),
            f"{st['latency_ms']:.0f} ms",
            "[bold green]ONLINE[/bold green]" if st["online"] else "[bold red]OFFLINE[/bold red]",
        )
    console.print(tbl)

    top_hit = sim_games[0]["game_title"] if sim_games else "-"
    top_sc = sim_games[0]["score"] if sim_games else 0.0
    console.print(
        Panel(
            f"• Upsert Katalog Game (Indeks #{used_idx:02d}): [bold green]{'BERJAYA' if up_ok else 'GAGAL'}[/bold green]\n"
            f"• Carian Semantik Game Serupa: [bold cyan]{top_hit}[/bold cyan] (Skor: {top_sc})\n"
            f"• Pembersihan Vektor Ujian: [bold green]{'BERSIH' if clean_ok else 'RALAT'}[/bold green]",
            title="Ringkasan Ujian F04 (10-Index Vector)",
            border_style="green",
        )
    )