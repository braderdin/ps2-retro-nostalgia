#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - ENJIN METADATA & MEMORI REDIS 10-SHARD (F03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-02-F/F03_scraper_redis_sharded.py
#
# FUNGSI UTAMA (TERASING SEPENUHNYA UNTUK `live-engine-02-F`):
# 1. Pengagihan beban sekata merentasi 10 shard Upstash Redis (`PS2ART_REDIS_01..10`)
#    menggunakan penghalaan deterministik CRC32 (`zlib.crc32 % 10`) dan titik
#    hujung REST `/pipeline` untuk menjimatkan kuota arahan harian.
# 2. Penapis cap jari anti-duplikasi (`mark_dedup_fingerprint` &
#    `is_duplicate_fingerprint`) untuk mengelakkan game atau cerita sama berulang.
# 3. Enjin Memori Berputar (`push_rolling_history` & `get_rolling_history`)
#    supaya penjana cerita katalog PS2 sentiasa tahu 10–20 siaran terakhir.
# 4. Pengawal Kuota Gelongsor (`check_sliding_quota` & `record_quota_event`).
# 5. Penggiliran Adil (`pick_least_used_item` & `increment_rotation_score`)
#    untuk mengimbangi pilihan tajuk game, pautan Shopee, dan variasi komen.
# 6. Kunci Pelaksanaan (`acquire_lock` & `release_lock`) + rekod statistik
#    harian ringan ke `scraper-data/ps2art_b2_catalog_ledger.db`.
# ==============================================================================

import json
import random
import re
import sqlite3
import sys
import time
import zlib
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
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

import F01_scraper_config as fcfg

MYT = timezone(timedelta(hours=8))


def _record_redis_daily_ops(shard_index: int, ops_delta: int = 1) -> None:
    """Merekodkan kiraan arahan harian setiap shard Redis ke SQLite lejar PS2ART."""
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
                VALUES (?, 'redis', ?, ?, ?)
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


class PS2ArtRedisShardedManager:
    """
    Pengurus Berpusat Upstash Redis 10-Shard khusus Katalog Skraper PS2 (`ps2art`).
    """

    def __init__(
        self,
        accounts: List[Dict[str, Any]] = fcfg.PS2ART_REDIS_ACCOUNTS,
        namespace: str = "ps2art",
        timeout: float = 12.0,
    ) -> None:
        self.accounts = sorted(accounts, key=lambda x: int(x.get("index", 0)))
        self.namespace = re.sub(r"[^a-zA-Z0-9_-]", "", namespace).lower() or "ps2art"
        self.timeout = timeout

    def _k(self, suffix: str) -> str:
        clean_suffix = suffix.lstrip(":")
        return f"{self.namespace}:{clean_suffix}"

    def _get_shard_by_index(self, shard_index: int) -> Optional[Dict[str, Any]]:
        for acc in self.accounts:
            if int(acc["index"]) == int(shard_index):
                return acc
        return None

    def select_shard_for_key(self, routing_key: str) -> Dict[str, Any]:
        """
        Memilih 1 daripada 10 shard Redis secara deterministik dan sekata (~10% setiap akaun)
        berdasarkan CRC32 kunci supaya operasi baca & tulis sentiasa menemui shard yang sama.
        """
        if not self.accounts:
            raise RuntimeError("Tiada akaun Upstash Redis PS2ART dikonfigurasikan dalam F01.")
        crc = zlib.crc32(routing_key.encode("utf-8")) & 0xFFFFFFFF
        slot = crc % len(self.accounts)
        return self.accounts[slot]

    # --------------------------------------------------------------------------
    # TERAS KOMUNIKASI REST & PIPELINE UPSTASH REDIS
    # --------------------------------------------------------------------------
    def execute_command(
        self,
        shard: Dict[str, Any],
        command: str,
        *args: Any,
        track_ops: bool = True,
    ) -> Tuple[bool, Any]:
        url = shard["url"].rstrip("/")
        headers = {
            "Authorization": f"Bearer {shard['token']}",
            "Content-Type": "application/json",
        }
        payload = [command] + [str(a) for a in args]

        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            if resp.status_code == 200:
                if track_ops:
                    _record_redis_daily_ops(int(shard["index"]), ops_delta=1)
                return True, resp.json().get("result")
            return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
        except Exception as exc:
            return False, str(exc)

    def execute_pipeline(
        self,
        shard: Dict[str, Any],
        commands: List[List[Any]],
        track_ops: bool = True,
    ) -> Tuple[bool, List[Any]]:
        if not commands:
            return True, []

        url = f"{shard['url'].rstrip('/')}/pipeline"
        headers = {
            "Authorization": f"Bearer {shard['token']}",
            "Content-Type": "application/json",
        }
        serialized_cmds = [[str(part) for part in cmd] for cmd in commands]

        try:
            resp = requests.post(url, headers=headers, json=serialized_cmds, timeout=self.timeout)
            if resp.status_code != 200:
                return False, []

            raw_list = resp.json()
            if track_ops:
                _record_redis_daily_ops(int(shard["index"]), ops_delta=len(commands))
            results = [item.get("result") if isinstance(item, dict) else None for item in raw_list]
            return True, results
        except Exception:
            return False, []

    # --------------------------------------------------------------------------
    # 1. PENGURUSAN METADATA SIARAN KATALOG & GARIS MASA
    # --------------------------------------------------------------------------
    def save_published_post(
        self,
        post_uid: str,
        post_meta: Dict[str, Any],
        dedup_fingerprint: Optional[str] = None,
        dedup_ttl_seconds: int = 180 * 86400,
    ) -> Tuple[bool, int]:
        full_key = self._k(f"post:{post_uid}")
        shard = self.select_shard_for_key(full_key)
        shard_idx = int(shard["index"])
        published_ts = int(post_meta.get("published_at") or post_meta.get("posted_epoch") or time.time())

        enriched_meta = dict(post_meta)
        enriched_meta["post_uid"] = post_uid
        enriched_meta["redis_shard_index"] = shard_idx
        enriched_meta["published_at"] = published_ts

        serialized_json = json.dumps(enriched_meta, ensure_ascii=False, separators=(",", ":"))
        pipeline_cmds: List[List[Any]] = [
            ["SET", full_key, serialized_json],
            ["ZADD", self._k("timeline"), published_ts, post_uid],
        ]

        ok, res_list = self.execute_pipeline(shard, pipeline_cmds, track_ops=True)
        if not ok or not res_list or res_list[0] != "OK":
            return False, shard_idx

        if dedup_fingerprint:
            self.mark_dedup_fingerprint(dedup_fingerprint, post_uid=post_uid, ttl_seconds=dedup_ttl_seconds)

        return True, shard_idx

    def get_published_post(self, post_uid: str) -> Optional[Dict[str, Any]]:
        full_key = self._k(f"post:{post_uid}")
        shard = self.select_shard_for_key(full_key)
        ok, raw = self.execute_command(shard, "GET", full_key, track_ops=True)
        if not ok or not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    def delete_published_post(self, post_uid: str, shard_index: Optional[int] = None) -> bool:
        full_key = self._k(f"post:{post_uid}")
        shard = self._get_shard_by_index(shard_index) if shard_index else self.select_shard_for_key(full_key)
        if not shard:
            return False

        cmds = [
            ["DEL", full_key],
            ["ZREM", self._k("timeline"), post_uid],
        ]
        ok, _ = self.execute_pipeline(shard, cmds, track_ops=True)
        return ok

    # --------------------------------------------------------------------------
    # 2. PENAPIS ANTI-DUPLIKASI (GAME NORM_KEY / SHA256 / CERITA)
    # --------------------------------------------------------------------------
    def mark_dedup_fingerprint(
        self,
        fingerprint: str,
        post_uid: Optional[str] = None,
        ttl_seconds: int = 180 * 86400,
    ) -> bool:
        clean_fp = fingerprint.strip().lower()
        if not clean_fp:
            return False
        owner_uid = (post_uid or f"fp_{int(time.time())}").strip()
        dedup_key = self._k(f"dedup:{clean_fp}")
        shard = self.select_shard_for_key(dedup_key)
        ok, res = self.execute_command(
            shard,
            "SET",
            dedup_key,
            owner_uid,
            "EX",
            ttl_seconds,
            track_ops=True,
        )
        return ok and res == "OK"

    def is_duplicate_fingerprint(self, fingerprint: str) -> Tuple[bool, Optional[str]]:
        clean_fp = fingerprint.strip().lower()
        if not clean_fp:
            return False, None
        dedup_key = self._k(f"dedup:{clean_fp}")
        shard = self.select_shard_for_key(dedup_key)
        ok, existing_post_uid = self.execute_command(shard, "GET", dedup_key, track_ops=True)
        if ok and existing_post_uid:
            return True, str(existing_post_uid)
        return False, None

    # --------------------------------------------------------------------------
    # 3. MEMORI BERPUTAR (ROLLING HISTORY)
    # --------------------------------------------------------------------------
    def push_rolling_history(
        self,
        record: Dict[str, Any],
        stream: str = "skraper_showcase",
        max_items: int = 25,
        also_push_global: bool = True,
    ) -> bool:
        clean_stream = re.sub(r"[^a-zA-Z0-9_-]", "", stream).lower() or "skraper_showcase"
        enriched = dict(record)
        enriched.setdefault("posted_epoch", int(time.time()))
        enriched.setdefault("stream", clean_stream)
        payload_json = json.dumps(enriched, ensure_ascii=False, separators=(",", ":"))

        target_streams = [clean_stream]
        if also_push_global and clean_stream != "global":
            target_streams.append("global")

        all_ok = True
        for st in target_streams:
            list_key = self._k(f"rolling_history:{st}")
            shard = self.select_shard_for_key(list_key)
            ok, _ = self.execute_pipeline(
                shard,
                [
                    ["LPUSH", list_key, payload_json],
                    ["LTRIM", list_key, 0, max(1, max_items - 1)],
                ],
                track_ops=True,
            )
            if not ok:
                all_ok = False
        return all_ok

    def get_rolling_history(self, stream: str = "skraper_showcase", limit: int = 10) -> List[Dict[str, Any]]:
        clean_stream = re.sub(r"[^a-zA-Z0-9_-]", "", stream).lower() or "skraper_showcase"
        list_key = self._k(f"rolling_history:{clean_stream}")
        shard = self.select_shard_for_key(list_key)

        ok, raw_list = self.execute_command(shard, "LRANGE", list_key, 0, max(0, limit - 1), track_ops=True)
        if not ok or not isinstance(raw_list, list):
            return []

        items: List[Dict[str, Any]] = []
        for raw in raw_list:
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict):
                    items.append(parsed)
            except Exception:
                continue
        return items

    # --------------------------------------------------------------------------
    # 4. PENGAWAL KUOTA GELONGSOR (SLIDING-WINDOW RATE LIMITER)
    # --------------------------------------------------------------------------
    def check_sliding_quota(
        self,
        quota_name: str,
        max_events: int,
        window_seconds: int,
    ) -> Tuple[bool, int, int]:
        clean_q = re.sub(r"[^a-zA-Z0-9_-]", "", quota_name).lower() or "default"
        zset_key = self._k(f"quota:{clean_q}")
        shard = self.select_shard_for_key(zset_key)

        now_ts = int(time.time())
        cutoff_ts = now_ts - max(1, window_seconds)

        ok, res = self.execute_pipeline(
            shard,
            [
                ["ZREMRANGEBYSCORE", zset_key, "-inf", cutoff_ts],
                ["ZCARD", zset_key],
                ["ZRANGE", zset_key, 0, 0, "WITHSCORES"],
            ],
            track_ops=True,
        )
        if not ok or len(res) < 3:
            return True, 0, 0

        current_count = int(res[1] or 0)
        if current_count < max_events:
            return True, current_count, 0

        oldest_pair = res[2]
        wait_sec = 0
        if isinstance(oldest_pair, list) and len(oldest_pair) >= 2:
            oldest_score = int(float(oldest_pair[1]))
            wait_sec = max(1, (oldest_score + window_seconds) - now_ts)

        return False, current_count, wait_sec

    def record_quota_event(
        self,
        quota_name: str,
        event_id: Optional[str] = None,
        window_seconds: int = 48 * 3600,
    ) -> bool:
        clean_q = re.sub(r"[^a-zA-Z0-9_-]", "", quota_name).lower() or "default"
        zset_key = self._k(f"quota:{clean_q}")
        shard = self.select_shard_for_key(zset_key)

        now_ts = int(time.time())
        member = (event_id or f"evt_{now_ts}_{random.randint(100, 999)}").strip()
        cutoff_ts = now_ts - max(1, window_seconds)

        ok, _ = self.execute_pipeline(
            shard,
            [
                ["ZREMRANGEBYSCORE", zset_key, "-inf", cutoff_ts],
                ["ZADD", zset_key, now_ts, member],
                ["EXPIRE", zset_key, max(60, window_seconds + 3600)],
            ],
            track_ops=True,
        )
        return ok

    # --------------------------------------------------------------------------
    # 5. PENGGILIRAN ADIL (LEAST-USED ROTATOR)
    # --------------------------------------------------------------------------
    def pick_least_used_item(
        self,
        pool_name: str,
        candidate_ids: List[str],
        exclude_ids: Optional[List[str]] = None,
    ) -> Optional[str]:
        if not candidate_ids:
            return None

        excluded = set(exclude_ids or [])
        filtered = [c for c in candidate_ids if c not in excluded] or list(candidate_ids)

        clean_pool = re.sub(r"[^a-zA-Z0-9_-]", "", pool_name).lower() or "default"
        zset_key = self._k(f"rotate:{clean_pool}")
        shard = self.select_shard_for_key(zset_key)

        init_cmds: List[List[Any]] = [["ZADD", zset_key, "NX", 0, cid] for cid in filtered]
        init_cmds.append(["ZRANGE", zset_key, 0, -1, "WITHSCORES"])

        ok, res = self.execute_pipeline(shard, init_cmds, track_ops=True)
        if not ok or not res:
            return random.choice(filtered)

        raw_scores = res[-1]
        score_map: Dict[str, float] = {cid: 0.0 for cid in filtered}
        if isinstance(raw_scores, list):
            for i in range(0, len(raw_scores) - 1, 2):
                member = str(raw_scores[i])
                if member in score_map:
                    score_map[member] = float(raw_scores[i + 1])

        min_score = min(score_map.values())
        lowest_group = [cid for cid, sc in score_map.items() if sc <= min_score]
        return random.choice(lowest_group)

    def increment_rotation_score(self, pool_name: str, item_id: str, delta: float = 1.0) -> bool:
        clean_pool = re.sub(r"[^a-zA-Z0-9_-]", "", pool_name).lower() or "default"
        zset_key = self._k(f"rotate:{clean_pool}")
        shard = self.select_shard_for_key(zset_key)
        ok, _ = self.execute_command(shard, "ZINCRBY", zset_key, delta, item_id, track_ops=True)
        return ok

    # --------------------------------------------------------------------------
    # 6. KUNCI EDARAN (DISTRIBUTED LOCK) & CACHE JSON AM
    # --------------------------------------------------------------------------
    def acquire_lock(self, lock_name: str, ttl_seconds: int = 600) -> Optional[str]:
        clean_lock = re.sub(r"[^a-zA-Z0-9_-]", "", lock_name).lower() or "default"
        lock_key = self._k(f"lock:{clean_lock}")
        shard = self.select_shard_for_key(lock_key)
        token = f"lk_{int(time.time())}_{random.randint(1000, 9999)}"

        ok, res = self.execute_command(
            shard,
            "SET",
            lock_key,
            token,
            "NX",
            "EX",
            max(5, ttl_seconds),
            track_ops=True,
        )
        return token if (ok and res == "OK") else None

    def release_lock(self, lock_name: str, token: str) -> bool:
        clean_lock = re.sub(r"[^a-zA-Z0-9_-]", "", lock_name).lower() or "default"
        lock_key = self._k(f"lock:{clean_lock}")
        shard = self.select_shard_for_key(lock_key)
        ok_get, current = self.execute_command(shard, "GET", lock_key, track_ops=True)
        if ok_get and str(current or "") == token:
            ok_del, _ = self.execute_command(shard, "DEL", lock_key, track_ops=True)
            return ok_del
        return False

    def set_json(self, key_name: str, payload: Any, ttl_seconds: Optional[int] = None) -> bool:
        full_key = self._k(f"kv:{key_name}")
        shard = self.select_shard_for_key(full_key)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if ttl_seconds and ttl_seconds > 0:
            ok, res = self.execute_command(shard, "SET", full_key, raw, "EX", ttl_seconds, track_ops=True)
        else:
            ok, res = self.execute_command(shard, "SET", full_key, raw, track_ops=True)
        return ok and res == "OK"

    def get_json(self, key_name: str) -> Any:
        full_key = self._k(f"kv:{key_name}")
        shard = self.select_shard_for_key(full_key)
        ok, raw = self.execute_command(shard, "GET", full_key, track_ops=True)
        if not ok or not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    # --------------------------------------------------------------------------
    # 7. SEMAKAN KESIHATAN KESEMUA 10 SHARD REDIS PS2ART
    # --------------------------------------------------------------------------
    def inspect_all_shards(self) -> List[Dict[str, Any]]:
        summaries: List[Dict[str, Any]] = []
        for shard in self.accounts:
            t0 = time.perf_counter()
            ok, results = self.execute_pipeline(
                shard,
                [["PING"], ["DBSIZE"], ["ZCARD", self._k("timeline")]],
                track_ops=False,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            online = ok and len(results) >= 3 and results[0] == "PONG"
            summaries.append(
                {
                    "index": int(shard["index"]),
                    "host": shard["url"].replace("https://", ""),
                    "online": online,
                    "dbsize": int(results[1] or 0) if online else 0,
                    "timeline_count": int(results[2] or 0) if online else 0,
                    "latency_ms": latency_ms,
                }
            )
        return summaries


# Singleton Instance utama untuk diimport oleh semua modul projek Skraper PS2
ps2art_redis = PS2ArtRedisShardedManager()
redis_sharded = ps2art_redis


# ==============================================================================
# DIAGNOSTIK KENDIRI (APABILA DIJALANKAN SECARA TERUS)
# ==============================================================================
if __name__ == "__main__":
    console.print(
        Panel.fit(
            "[bold cyan]PS2-RETRO-NOSTALGIA :: PS2ART REDIS 10-SHARD ENGINE TEST (F03)[/bold cyan]\n"
            f"[dim]Namespace: '{ps2art_redis.namespace}' | Bilangan Shard: {len(ps2art_redis.accounts)}[/dim]",
            border_style="cyan",
        )
    )

    test_uid = f"f03_probe_{int(time.time())}"
    test_fp = f"game_norm:gtasanandreas_{int(time.time())}"

    saved_ok, used_shard = ps2art_redis.save_published_post(
        post_uid=test_uid,
        post_meta={
            "game_title": "Grand Theft Auto: San Andreas",
            "region": "USA",
            "source": "skraper_catalog",
        },
        dedup_fingerprint=test_fp,
        dedup_ttl_seconds=60,
    )

    fetched = ps2art_redis.get_published_post(test_uid) if saved_ok else None
    is_dup, dup_owner = ps2art_redis.is_duplicate_fingerprint(test_fp)
    quota_ok, q_used, _ = ps2art_redis.check_sliding_quota("f03_test_quota", max_events=2, window_seconds=86400)
    picked_item = ps2art_redis.pick_least_used_item("f03_test_pool", ["GAME_A", "GAME_B", "GAME_C"])

    # Bersihkan semua kunci ujian sementara
    del_ok = ps2art_redis.delete_published_post(test_uid, shard_index=used_shard)
    fp_key = ps2art_redis._k(f"dedup:{test_fp}")
    ps2art_redis.execute_command(ps2art_redis.select_shard_for_key(fp_key), "DEL", fp_key, track_ops=False)
    q_key = ps2art_redis._k("quota:f03_test_quota")
    ps2art_redis.execute_command(ps2art_redis.select_shard_for_key(q_key), "DEL", q_key, track_ops=False)
    r_key = ps2art_redis._k("rotate:f03_test_pool")
    ps2art_redis.execute_command(ps2art_redis.select_shard_for_key(r_key), "DEL", r_key, track_ops=False)

    shard_stats = ps2art_redis.inspect_all_shards()

    tbl = Table(title="Status Langsung 10 Shard Upstash Redis (PS2ART)", box=box.ROUNDED, header_style="bold cyan")
    tbl.add_column("Shard", justify="center", style="cyan")
    tbl.add_column("Host Upstash Redis", style="white")
    tbl.add_column("Kunci (DBSIZE)", justify="right", style="yellow")
    tbl.add_column("Timeline", justify="right", style="magenta")
    tbl.add_column("Latensi", justify="right", style="dim")
    tbl.add_column("Status", justify="center")

    for s in shard_stats:
        tbl.add_row(
            f"#{s['index']:02d}",
            s["host"],
            str(s["dbsize"]),
            str(s["timeline_count"]),
            f"{s['latency_ms']:.0f} ms",
            "[bold green]ONLINE[/bold green]" if s["online"] else "[bold red]OFFLINE[/bold red]",
        )
    console.print(tbl)

    console.print(
        Panel(
            f"• Pipeline Write (Shard #{used_shard:02d}): [bold green]{'BERJAYA' if saved_ok else 'GAGAL'}[/bold green]\n"
            f"• Baca Semula Metadata: [bold green]{fetched.get('game_title') if fetched else 'GAGAL'}[/bold green]\n"
            f"• Semakan Anti-Duplikasi: [bold green]{'LULUS (' + str(dup_owner) + ')' if is_dup else 'GAGAL'}[/bold green]\n"
            f"• Kuota Gelongsor: [bold green]{'DIBENARKAN (' + str(q_used) + '/2)' if quota_ok else 'PENUH'}[/bold green] | "
            f"Rotator: [bold cyan]{picked_item}[/bold cyan] | Pembersihan: [bold green]{'BERSIH' if del_ok else 'RALAT'}[/bold green]",
            title="Ringkasan Ujian F03 (10-Shard Redis)",
            border_style="green",
        )
    )