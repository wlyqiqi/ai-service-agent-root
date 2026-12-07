"""Demo data snapshot / restore for the single-laptop demo (T1).

Only two SQLite files carry demo state:

  data/ai_service.db        conversation / checkpoint / approval / handoff / users
  data/mock_ecommerce.db    order domain (address, tickets, refunds, idempotency)

Both are copied through the sqlite3 backup API rather than shutil, so WAL
content is included and a half-written page is never captured. Snapshot is
safe while the runtime is up; restore is not, and refuses to run if the port
is still listening.

Usage:
  python scripts/demo_data.py snapshot [--name NAME]
  python scripts/demo_data.py list
  python scripts/demo_data.py restore  [--name NAME]
  python scripts/demo_data.py verify   [--name NAME]
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

DATA_FILES = ("ai_service.db", "mock_ecommerce.db")
PORT = 8766


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


def _snapshot_root(data_dir: Path) -> Path:
    return data_dir / "backups"


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _port_open(port: int) -> bool:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _copy_db(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(dst)) as target:
            source.backup(target)


def _quick_check(path: Path) -> str:
    try:
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as conn:
            row = conn.execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row else "unknown"
    except sqlite3.Error as exc:
        return f"error: {exc}"


def _newest(snapshot_root: Path) -> Path | None:
    if not snapshot_root.exists():
        return None
    dirs = sorted((p for p in snapshot_root.iterdir() if p.is_dir()), reverse=True)
    return dirs[0] if dirs else None


def _resolve(snapshot_root: Path, name: str | None) -> Path:
    if name:
        path = snapshot_root / name
        if not path.is_dir():
            raise SystemExit(f"snapshot not found: {path}")
        return path
    newest = _newest(snapshot_root)
    if newest is None:
        raise SystemExit(f"no snapshots under {snapshot_root}; run: snapshot")
    return newest


def cmd_snapshot(data_dir: Path, name: str | None) -> int:
    target = _snapshot_root(data_dir) / (name or _stamp())
    if target.exists():
        raise SystemExit(f"snapshot already exists: {target}")
    target.mkdir(parents=True)

    captured: dict[str, dict] = {}
    for filename in DATA_FILES:
        src = data_dir / filename
        if not src.exists():
            print(f"  skip {filename} (missing)")
            continue
        dst = target / filename
        _copy_db(src, dst)
        captured[filename] = {
            "bytes": dst.stat().st_size,
            "quick_check": _quick_check(dst),
        }

    if not captured:
        shutil.rmtree(target, ignore_errors=True)
        raise SystemExit(f"no database found under {data_dir}; nothing to snapshot")

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "files": captured,
        "port": PORT,
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"snapshot: {target}")
    for filename, meta in captured.items():
        print(f"  {filename:22s} {meta['bytes'] / 1024:8.1f} KB  {meta['quick_check']}")
    return 0


def cmd_list(data_dir: Path) -> int:
    root = _snapshot_root(data_dir)
    if not root.exists():
        print(f"no snapshots under {root}")
        return 0
    dirs = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)
    if not dirs:
        print(f"no snapshots under {root}")
        return 0
    for index, path in enumerate(dirs):
        manifest_path = path / "manifest.json"
        stamp = "?"
        valid = []
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                stamp = manifest.get("created_at", "?")
                valid = [k for k, v in manifest.get("files", {}).items() if v.get("quick_check") == "ok"]
            except json.JSONDecodeError:
                stamp = "unreadable manifest"
        mark = " (newest)" if index == 0 else ""
        print(f"{path.name:20s} {stamp:20s} {len(valid)}/{len(DATA_FILES)} db ok{mark}")
    return 0


def cmd_verify(data_dir: Path, name: str | None) -> int:
    snapshot = _resolve(_snapshot_root(data_dir), name)
    bad = 0
    print(f"verify: {snapshot}")
    for filename in DATA_FILES:
        path = snapshot / filename
        if not path.exists():
            print(f"  {filename:22s} missing")
            bad += 1
            continue
        result = _quick_check(path)
        print(f"  {filename:22s} {result}")
        if result != "ok":
            bad += 1
    return 1 if bad else 0


def cmd_restore(data_dir: Path, name: str | None, port: int) -> int:
    if _port_open(port):
        raise SystemExit(
            f"port {port} is still listening: stop the runtime first "
            f"(scripts/stop_demo.ps1), then re-run restore"
        )
    snapshot = _resolve(_snapshot_root(data_dir), name)

    # Keep whatever is on disk right now, so a wrong restore is still reversible.
    safety = cmd_snapshot(data_dir, f"pre-restore-{_stamp()}")
    if safety != 0:
        raise SystemExit("failed to snapshot current state; aborting restore")

    for filename in DATA_FILES:
        src = snapshot / filename
        if not src.exists():
            print(f"  skip {filename} (not in snapshot)")
            continue
        _copy_db(src, data_dir / filename)
        print(f"  restored {filename}  {_quick_check(data_dir / filename)}")

    print(f"restored from: {snapshot}")
    print("start the demo again with: .\\scripts\\start_demo.ps1")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Demo data snapshot / restore (T1)")
    parser.add_argument("command", choices=["snapshot", "list", "restore", "verify"])
    parser.add_argument("--name", default=None, help="snapshot folder name (default: timestamp)")
    parser.add_argument("--port", type=int, default=PORT, help="runtime port guard (default: 8766)")
    parser.add_argument("--data-dir", default=None, help="override data directory")
    args = parser.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else _root() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    if args.command == "snapshot":
        return cmd_snapshot(data_dir, args.name)
    if args.command == "list":
        return cmd_list(data_dir)
    if args.command == "verify":
        return cmd_verify(data_dir, args.name)
    return cmd_restore(data_dir, args.name, args.port)


if __name__ == "__main__":
    sys.exit(main())
