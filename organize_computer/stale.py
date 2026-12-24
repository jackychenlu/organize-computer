"""從最新的掃描快照找出「很大但很久沒動」的資料夾，當作清理候選。

只讀快照、不碰磁碟。修改時間只能代表「最近有沒有寫入」，
不能代表「有沒有在用」（例如只讀不寫的程式），所以結果是候選清單，要人判斷。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from organize_computer.scan import DEFAULT_SNAPSHOT_DIR, ROOT_FILES_KEY, human, use_utf8_console


def latest_snapshots(snap_dir: Path) -> list[Path]:
    """每一區只取最新一份快照。"""
    latest: dict[str, Path] = {}
    for p in sorted(snap_dir.glob("*.json")):
        zone = p.stem.rsplit("_", 1)[0]
        latest[zone] = p  # 檔名含時間戳，排序後最後一份就是最新
    return list(latest.values())


def find_stale(snapshots: list[dict], min_bytes: int, older_than: datetime) -> list[dict]:
    out = []
    for snap in snapshots:
        for r in snap["roots"]:
            # 不存在、或本身是連結而沒有掃的根目錄，沒有資料夾統計
            if "buckets" not in r:
                continue
            for key, b in r["buckets"].items():
                newest = b.get("newest")
                if key == ROOT_FILES_KEY or newest is None or b["bytes"] < min_bytes:
                    continue
                if datetime.fromisoformat(newest) < older_than:
                    parts = key.split("/")
                    out.append(
                        {
                            "zone": snap["zone"],
                            "path": os.path.join(r["root"], *parts),
                            "bytes": b["bytes"],
                            "files": b["files"],
                            "newest": newest,
                            "depth": len(parts),
                            # 用路徑元件判斷父子，字串排序會被 "old-x" 這類兄弟資料夾插在 "old" 與 "old\\sub" 中間
                            "_parts": (r["root"], *parts),
                        }
                    )
    # 父資料夾已經整個過期時，子資料夾不重複列（也不重複算進總量）
    out.sort(key=lambda x: len(x["_parts"]))
    kept: set[tuple[str, ...]] = set()
    pruned: list[dict] = []
    for item in out:
        p = item.pop("_parts")
        if any(p[:i] in kept for i in range(2, len(p))):
            continue
        kept.add(p)
        pruned.append(item)
    pruned.sort(key=lambda x: -x["bytes"])
    return pruned


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="列出很大但很久沒修改的資料夾")
    ap.add_argument("--days", type=int, default=180, help="多少天沒修改算過期（預設 180）")
    ap.add_argument("--min-mb", type=int, default=100, help="至少多大才列（MB，預設 100）")
    ap.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    args = ap.parse_args(argv)

    use_utf8_console()

    snaps = []
    for p in latest_snapshots(args.snapshots):
        snap = json.loads(p.read_text(encoding="utf-8"))
        buckets = [b for r in snap["roots"] for b in r.get("buckets", {}).values()]
        # 有資料夾統計、卻都沒有修改時間才是舊格式；所有路徑都不存在的區沒有統計，照常處理
        if buckets and not any("newest" in b for b in buckets):
            print(f"[略過] {p.name} 是舊格式快照（沒有修改時間），請重掃這一區", file=sys.stderr)
            continue
        snaps.append(snap)

    cutoff = datetime.now() - timedelta(days=args.days)
    items = find_stale(snaps, args.min_mb * 1024 * 1024, cutoff)
    total = sum(i["bytes"] for i in items)
    print(f"超過 {args.days} 天沒修改、至少 {args.min_mb}MB 的資料夾：{len(items)} 個，共 {human(total)}\n")
    for i in items:
        print(f"{human(i['bytes']):>8}  最後修改 {i['newest'][:10]}  {i['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
