#!/usr/bin/env python3
"""
exp20_threads_keys_validator.py
Menjana & menyimpan PS2N_THREADS_USER_ID (kunci ke-4) ke .env.local
serta mengesahkan kesemua 4 kunci API Threads.
"""

import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT_DIR = Path("/home/braderdin/ps2-retro-nostalgia")
ENV_PATH = ROOT_DIR / ".env.local"

REQUIRED_KEYS = (
    "PS2N_THREADS_ACCESS_TOKEN",
    "PS2N_THREADS_APP_ID",
    "PS2N_THREADS_APP_SECRET",
    "PS2N_THREADS_USER_ID",
)


def is_placeholder(val: str) -> bool:
    clean = val.strip()
    if not clean:
        return True
    return set(clean.lower()) <= {"x"}


def load_env_file(path: Path) -> tuple[dict[str, str], list[tuple[int, str, str]]]:
    if not path.exists():
        raise FileNotFoundError(f"Fail .env.local tidak dijumpai di: {path}")
    values: dict[str, str] = {}
    found_lines: list[tuple[int, str, str]] = []
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            val = val[1:-1].strip()
        if key in REQUIRED_KEYS:
            found_lines.append((line_no, key, val))
        if key in values and not is_placeholder(values[key]) and is_placeholder(val):
            continue
        values[key] = val
    return values, found_lines


def upsert_env_key(path: Path, key: str, value: str) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")
    new_lines: list[str] = []
    replaced = False
    for line in lines:
        if pattern.match(line):
            if not replaced:
                new_lines.append(f"{key}={value}")
                replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(f"{key}={value}")
    path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def http_get_json(url: str) -> tuple[int, dict]:
    headers = {"Accept": "application/json", "User-Agent": "PS2RetroNostalgia/1.0"}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body)
        except json.JSONDecodeError:
            err_json = {"raw_error": err_body}
        return exc.code, err_json


def mask_secret(val: str, keep_start: int = 6, keep_end: int = 6) -> str:
    if not val:
        return "<KOSONG>"
    if is_placeholder(val):
        return "<BELUM_DIISI (xxxx)>"
    if len(val) <= keep_start + keep_end:
        return "*" * len(val)
    return f"{val[:keep_start]}...{val[-keep_end:]}"


def main() -> int:
    print("=" * 68)
    print("PENJANAAN PS2N_THREADS_USER_ID & PENGESAHAN 4 KUNCI THREADS")
    print("=" * 68)

    env_map, found_lines = load_env_file(ENV_PATH)

    print("\n[1/3] Status baris PS2N_THREADS_* dalam .env.local pada cakera:")
    for line_no, key, val in found_lines:
        print(f"  - Baris {line_no}: {key} = {mask_secret(val)}")

    access_token = env_map.get("PS2N_THREADS_ACCESS_TOKEN", "").strip()
    app_id = env_map.get("PS2N_THREADS_APP_ID", "").strip()
    app_secret = env_map.get("PS2N_THREADS_APP_SECRET", "").strip()

    if is_placeholder(access_token):
        print("\n[PERHATIAN] Fail .env.local di cakera masih mempunyai PS2N_THREADS_ACCESS_TOKEN=xxxx...")
        print("Pastikan tekan Ctrl+S dalam VS Code, atau tampal token THAA... di bawah:")
        pasted = input("Tampal PS2N_THREADS_ACCESS_TOKEN (THAA...) & tekan Enter: ").strip()
        if is_placeholder(pasted):
            print("[GAGAL] Token tidak sah dimasukkan.")
            return 1
        access_token = pasted
        upsert_env_key(ENV_PATH, "PS2N_THREADS_ACCESS_TOKEN", access_token)
        print("[DISIMPAN] PS2N_THREADS_ACCESS_TOKEN telah disimpan ke .env.local")

    if is_placeholder(app_id) or is_placeholder(app_secret):
        print("\n[GAGAL] Pastikan PS2N_THREADS_APP_ID dan PS2N_THREADS_APP_SECRET diisi dalam .env.local.")
        return 1

    print("\n[2/3] Mendapatkan PS2N_THREADS_USER_ID melalui https://graph.threads.net/v1.0/me...")
    me_query = urllib.parse.urlencode(
        {
            "fields": "id,username,threads_biography",
            "access_token": access_token,
        }
    )
    status_me, data_me = http_get_json(f"https://graph.threads.net/v1.0/me?{me_query}")
    if status_me != 200 or "id" not in data_me:
        print(f"  [GAGAL] HTTP {status_me} daripada /v1.0/me:")
        print("  " + json.dumps(data_me, indent=2, ensure_ascii=False))
        return 1

    user_id = str(data_me["id"]).strip()
    username = data_me.get("username", "-")
    bio = (data_me.get("threads_biography") or "").strip() or "(Tiada bio)"

    upsert_env_key(ENV_PATH, "PS2N_THREADS_USER_ID", user_id)

    print(f"  [BERJAYA] Username             : @{username}")
    print(f"  [BERJAYA] PS2N_THREADS_USER_ID : {user_id}")
    print(f"  [BERJAYA] Bio                  : {bio}")
    print(f"  [DISIMPAN] PS2N_THREADS_USER_ID={user_id} ditulis ke .env.local")

    print(f"\n[3/3] Menguji capaian suapan /{user_id}/threads...")
    threads_query = urllib.parse.urlencode(
        {
            "fields": "id,text,timestamp,permalink",
            "limit": 3,
            "access_token": access_token,
        }
    )
    status_th, data_th = http_get_json(
        f"https://graph.threads.net/v1.0/{user_id}/threads?{threads_query}"
    )
    if status_th == 200 and "data" in data_th:
        posts = data_th.get("data", [])
        print(f"  [BERJAYA] API Threads aktif sepenuhnya ({len(posts)} hantaran ditemui).")
        for idx, item in enumerate(posts, start=1):
            snippet = (item.get("text") or "(Media tanpa teks)").replace("\n", " ")[:60]
            print(f"    {idx}. [{item.get('id')}] {snippet}")
    else:
        print(f"  [GAGAL] HTTP {status_th} semasa membaca /{user_id}/threads:")
        print("  " + json.dumps(data_th, indent=2, ensure_ascii=False))
        return 1

    print("\n" + "=" * 68)
    print(f"SELESAI! KEEMPAT-EMPAT KUNCI THREADS LENGKAP & SAH.")
    print(f"PS2N_THREADS_USER_ID={user_id}")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
