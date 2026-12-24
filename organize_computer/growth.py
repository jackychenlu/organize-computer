"""比對同一區的兩份快照，列出哪些資料夾變大、哪些變小。只讀快照、不碰磁碟。

設計重點：
- 每份快照都保留，所以「空間是什麼時候、被誰用掉的」不必重掃就能回答。
- 只比對兩份快照都有統計到的層級；深度、排除清單或讀取錯誤不同時會提醒，
  因為那時候的差額可能是掃描範圍不同，不是檔案真的變多。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from organize_computer.scan import DEFAULT_SNAPSHOT_DIR, ROOT_FILES_KEY, human, use_utf8_console

MB = 1024 * 1024


def snapshots_by_zone(snap_dir: Path) -> dict[str, list[tuple[datetime, Path]]]:
    """每一區的快照，依檔名裡的時間由舊到新。檔名不符格式的略過。"""
    zones: dict[str, list[tuple[datetime, Path]]] = {}
    for p in snap_dir.glob("*.json"):
        zone, _, stamp = p.stem.rpartition("_")
        try:
            when = datetime.strptime(stamp, "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        if zone:
            zones.setdefault(zone, []).append((when, p))
    for items in zones.values():
        items.sort()
    return zones


def pick_pair(items: list[tuple[datetime, Path]], days: float | None) -> tuple[Path, Path] | None:
    """最新一份，和要拿來比的舊快照。

    不給 days 就用前一份；給了就用「最新一份往前至少 days 天」裡最近的一份，
    沒有那麼舊的就用手上最舊的。
    """
    if len(items) < 2:
        return None
    newest_at, newest = items[-1]
    older = items[:-1]
    if days is None:
        return older[-1][1], newest
    cutoff = newest_at - timedelta(days=days)
    old_enough = [p for when, p in older if when <= cutoff]
    return (old_enough[-1] if old_enough else older[0][1]), newest


def _scanned(root: dict) -> bool:
    return "buckets" in root


def compare(old: dict, new: dict) -> dict:
    """兩份快照的差異。每個資料夾：(原本, 現在)；某一邊沒有的當作 0。"""
    depth = min(old["depth"], new["depth"])
    warnings = []
    if old["depth"] != new["depth"]:
        warnings.append(f"兩次掃描的深度不同（{old['depth']} 與 {new['depth']}），只比對前 {depth} 層")
    if sorted(old.get("exclude", [])) != sorted(new.get("exclude", [])):
        warnings.append("兩次掃描排除的資料夾不同，差額可能來自範圍改變")

    old_roots = {r["root"]: r for r in old["roots"]}
    new_roots = {r["root"]: r for r in new["roots"]}
    roots = []
    for path in [*new_roots, *(p for p in old_roots if p not in new_roots)]:
        a, b = old_roots.get(path), new_roots.get(path)
        # 沒掃到不等於沒有檔案（例如外接磁碟沒插），不能算成全部變少
        if a is None or b is None or not _scanned(a) or not _scanned(b):
            which = "舊" if a is None or not _scanned(a) else "新"
            warnings.append(f"{path} 在{which}快照沒有掃到，不比對")
            continue
        if a["errors"] != b["errors"]:
            warnings.append(f"{path} 讀不到的項目從 {a['errors']} 變成 {b['errors']}，差額可能不準")
        keys = {k for r in (a, b) for k in r["buckets"] if k.count("/") < depth}
        folders = {
            k: (a["buckets"].get(k, {}).get("bytes", 0), b["buckets"].get(k, {}).get("bytes", 0)) for k in keys
        }
        before = {f["path"]: f["bytes"] for f in a["largest_files"]}
        files = [(f["path"], before.get(f["path"]), f["bytes"]) for f in b["largest_files"]]
        roots.append(
            {"root": path, "total": (a["total_bytes"], b["total_bytes"]), "folders": folders, "files": files}
        )
    return {
        "zone": new["zone"],
        "name": new.get("name", new["zone"]),
        "from": old["scanned_at"],
        "to": new["scanned_at"],
        "warnings": warnings,
        "roots": roots,
    }


def signed(n: float) -> str:
    return ("+" if n > 0 else "-" if n < 0 else "") + human(abs(n))


def changed_folders(folders: dict[str, tuple[int, int]], min_bytes: int) -> list[tuple[str, int, int]]:
    """變動達 min_bytes 的資料夾，變動大的在前，子資料夾緊接在上層後面。

    上層變大、子資料夾變小會互相抵銷，所以上層沒達標時，達標的子資料夾仍然要列。
    """

    def delta(key: str) -> int:
        a, b = folders.get(key, (0, 0))
        return b - a

    def children(parent: str) -> list[str]:
        found = [k for k in folders if k.rpartition("/")[0] == parent]
        return sorted(found, key=lambda k: (-abs(delta(k)), k))

    out: list[tuple[str, int, int]] = []

    def visit(key: str) -> None:
        if abs(delta(key)) >= min_bytes:
            out.append((key, *folders[key]))
        for child in children(key):
            visit(child)

    for top in children(""):
        visit(top)
    return out


def print_report(result: dict, min_bytes: int, limit: int) -> None:
    print(f"\n=== {result['zone']}：{result['name']} ===")
    print(f"{result['from'].replace('T', ' ')} → {result['to'].replace('T', ' ')}")
    for w in result["warnings"]:
        print(f"[注意] {w}")
    for r in result["roots"]:
        a, b = r["total"]
        print(f"\n{r['root']}  {human(a)} → {human(b)}（{signed(b - a)}）")
        rows = changed_folders(r["folders"], min_bytes)
        for key, before, after in rows[:limit]:
            note = "  新出現" if not before else "  已不見" if not after else ""
            name = "  " * key.count("/") + (key if key == ROOT_FILES_KEY else key.rpartition("/")[2])
            print(f"  {signed(after - before):>9}  {human(before):>8} → {human(after):>8}  {name}{note}")
        if len(rows) > limit:
            print(f"  …另外 {len(rows) - limit} 個（用 --limit 看更多）")
        if not rows:
            print(f"  沒有變動達 {human(min_bytes)} 的資料夾")

        grown = [(p, x, y) for p, x, y in r["files"] if y - (x or 0) >= min_bytes and (x is None or y > x)]
        if grown:
            print("  新進最大檔案清單，或變大的檔案：")
            for path, before, after in grown[:10]:
                # 舊快照只記最大的 N 個檔案，不在裡面不代表當時不存在
                note = "" if before is None else f"（原本 {human(before)}）"
                print(f"  {human(after):>9}{note}  {path}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="比對兩份快照，列出哪些資料夾變大（只讀快照）")
    ap.add_argument("zones", nargs="*", help="要比對的區 id；不給就比對所有有兩份以上快照的區")
    ap.add_argument("--days", type=float, help="跟至少幾天前的快照比；不給就跟前一份比")
    ap.add_argument("--min-mb", type=float, default=100, help="變動至少多大才列（MB，預設 100）")
    ap.add_argument("--limit", type=int, default=30, help="每個根目錄最多列幾個資料夾（預設 30）")
    ap.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    args = ap.parse_args(argv)

    use_utf8_console()

    available = snapshots_by_zone(args.snapshots)
    unknown = [z for z in args.zones if z not in available]
    if unknown:
        print(f"沒有這些區的快照，請先執行 scan：{unknown}", file=sys.stderr)
        return 2
    compared = 0
    for zone in args.zones or sorted(available):
        pair = pick_pair(available[zone], args.days)
        if pair is None:
            print(f"[略過] {zone} 只有一份快照；之後再掃一次就能比對", file=sys.stderr)
            continue
        old, new = (json.loads(p.read_text(encoding="utf-8")) for p in pair)
        print_report(compare(old, new), int(args.min_mb * MB), args.limit)
        compared += 1
    if not compared:
        print("沒有可以比對的區：同一區要有兩份以上快照", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
