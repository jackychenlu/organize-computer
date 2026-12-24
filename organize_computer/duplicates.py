"""找出內容完全相同的檔案。只讀磁碟，不搬移也不刪除任何檔案。

設計重點：
- 先比大小，再比頭尾各 64K，最後才算整個檔案的 SHA-256；大多數檔案不必讀完。
- 只記住達到 min_mb 的檔案，記憶體用量跟大檔案數量有關，跟檔案總數無關。
- 雲端佔位檔不讀，否則會觸發下載；硬連結指向同一份資料，不佔兩份空間，只算一個。
- 跟掃描一樣不跟隨 symlink／junction，也跳過分區設定裡 exclude 的資料夾。
- 內容相同不代表可以刪（兩個程式可能各需要一份），所以只列清單，留哪一份由人決定。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from organize_computer.plan import _CLOUD_ATTRS
from organize_computer.scan import (
    DEFAULT_ZONES,
    PROJECT_ROOT,
    _is_link,
    _iso,
    _long_path,
    disk_size,
    human,
    is_link_path,
    load_zones,
    norm,
    require_python,
    use_utf8_console,
)

DEFAULT_OUT = PROJECT_ROOT / "data" / "duplicates"
MB = 1024 * 1024
EDGE = 64 * 1024
CHUNK = 1024 * 1024


@dataclass
class Result:
    # 每組：{"bytes": 單一檔案的內容大小, "sha256": ..., "files": [{"path", "modified", "on_disk"}, ...]}
    # on_disk 是實際佔用的空間；NTFS 壓縮或稀疏檔會比內容小很多
    groups: list[dict] = field(default_factory=list)
    checked: int = 0  # 達到大小門檻的檔案數
    cloud: int = 0
    errors: int = 0
    error_samples: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def error(self, path: str, reason: object) -> None:
        self.errors += 1
        if len(self.error_samples) < 20:
            self.error_samples.append(f"{path}: {reason}")


def collect(root: str, excludes: list[str], min_bytes: int, by_size: dict[int, set[str]], res: Result) -> None:
    """把 root 底下達到大小門檻的檔案依大小分組，累加到 by_size。"""
    excluded = {norm(e) for e in excludes}
    stack = [norm(root)]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    try:
                        if _is_link(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if norm(entry.path) not in excluded:
                                stack.append(entry.path)
                            continue
                        # 具名管道、裝置檔一讀就會卡住
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        res.error(entry.path, exc.strerror or exc)
                        continue
                    if st.st_size < min_bytes:
                        continue
                    if getattr(st, "st_file_attributes", 0) & _CLOUD_ATTRS:
                        res.cloud += 1
                        continue
                    # 兩區範圍重疊時同一個路徑只算一次
                    by_size[st.st_size].add(entry.path)
        except OSError as exc:
            res.error(folder, exc.strerror or exc)


def _edges(path: str, size: int) -> bytes:
    with open(_long_path(path), "rb") as f:
        head = f.read(EDGE)
        if size > EDGE:
            f.seek(max(EDGE, size - EDGE))
            head += f.read(EDGE)
    return hashlib.sha256(head).digest()


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(_long_path(path), "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def _identity(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


def find_duplicates(roots: list[tuple[str, list[str]]], min_bytes: int, progress=None) -> Result:
    """roots：[(根目錄, 要跳過的資料夾)]，依序走訪、一起比對。"""
    # 空檔案彼此都「相同」，但沒有空間可省
    min_bytes = max(1, min_bytes)
    res = Result()
    by_size: dict[int, set[str]] = defaultdict(set)
    for root, excludes in roots:
        expanded = os.path.expanduser(root)
        if not os.path.isdir(expanded) or is_link_path(expanded):
            res.missing.append(norm(root))
            continue
        collect(root, excludes, min_bytes, by_size, res)
    res.checked = sum(len(paths) for paths in by_size.values())

    def split(paths: list[str], fingerprint) -> list[list[str]]:
        groups = defaultdict(list)
        for p in paths:
            try:
                groups[fingerprint(p)].append(p)
            except OSError as exc:
                res.error(p, exc.strerror or exc)
        return [g for g in groups.values() if len(g) > 1]

    for size, all_paths in sorted(by_size.items(), reverse=True):
        if len(all_paths) < 2:
            continue
        stats: dict[str, os.stat_result] = {}
        seen: set[tuple[int, int]] = set()
        for p in sorted(all_paths):
            try:
                # DirEntry.stat 在 Windows 沒有 inode，要重新讀一次才認得出硬連結
                st = os.stat(_long_path(p), follow_symlinks=False)
            except OSError as exc:
                res.error(p, exc.strerror or exc)
                continue
            if st.st_size != size:
                res.error(p, "比對途中檔案有變動")
            elif _identity(st) not in seen:
                seen.add(_identity(st))
                stats[p] = st

        for same_edges in split(list(stats), lambda p: _edges(p, size)):
            if progress:
                progress(size, len(same_edges))
            hashes: dict[str, str] = {}

            def full(p: str) -> str:
                hashes[p] = _sha256(p)
                after = os.stat(_long_path(p), follow_symlinks=False)
                if (after.st_size, after.st_mtime_ns) != (size, stats[p].st_mtime_ns):
                    raise OSError("比對途中檔案有變動")
                return hashes[p]

            for group in split(same_edges, full):
                # 舊的在前，通常是原始那一份；只是排序，不代表該留哪一份
                group.sort(key=lambda p: (stats[p].st_mtime, p))
                res.groups.append(
                    {
                        "bytes": size,
                        "sha256": hashes[group[0]],
                        "files": [
                            {"path": p, "modified": _iso(stats[p].st_mtime), "on_disk": disk_size(p, stats[p])}
                            for p in group
                        ],
                    }
                )
    res.groups.sort(key=lambda g: (-wasted(g), g["files"][0]["path"]))
    return res


def wasted(group: dict) -> int:
    """只留一份時至少可以省下的磁碟空間（假設留下佔用最多的那一份）。"""
    sizes = [f["on_disk"] for f in group["files"]]
    return sum(sizes) - max(sizes)


def write_report(res: Result, zones: list[str], min_bytes: int, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    data = {
        "zones": zones,
        "created_at": now.isoformat(timespec="seconds"),
        "min_bytes": min_bytes,
        "files_checked": res.checked,
        "cloud_skipped": res.cloud,
        "errors": res.errors,
        "error_samples": res.error_samples,
        "not_scanned": res.missing,
        "groups": res.groups,
    }
    text = json.dumps(data, ensure_ascii=False, indent=1)
    n = 1
    while True:
        out = out_dir / f"{now:%Y%m%d-%H%M%S}{'' if n == 1 else f'-{n}'}.json"
        try:
            # 不成對的 surrogate 寫成跳脫，做法與 write_snapshot 相同
            with open(out, "x", encoding="utf-8", errors="backslashreplace") as f:
                f.write(text)
            return out
        except FileExistsError:
            n += 1


def print_summary(res: Result, limit: int) -> None:
    total = sum(wasted(g) for g in res.groups)
    print(f"檢查 {res.checked:,} 個檔案，{len(res.groups)} 組內容相同；每組只留一份，至少可省 {human(total)}")
    for path in res.missing:
        print(f"[沒有掃] {path}（不存在，或本身是連結）")
    if res.cloud:
        print(f"[沒有比對] {res.cloud} 個雲端佔位檔（讀取會觸發下載）")
    if res.errors:
        print(f"[沒有比對] {res.errors} 個讀不到或比對途中有變動的項目，例如：{res.error_samples[0]}")
    for g in res.groups[:limit]:
        print(f"\n  {human(g['bytes'])} × {len(g['files'])}，至少可省 {human(wasted(g))}")
        for f in g["files"]:
            print(f"    {f['modified'][:10] if f['modified'] else '—':10}  {f['path']}")
    if len(res.groups) > limit:
        print(f"\n…另外 {len(res.groups) - limit} 組在報告檔裡")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="找出內容完全相同的檔案（只讀，不動檔案）")
    ap.add_argument("zones", nargs="+", help="要比對的區 id；給多個會一起比對")
    ap.add_argument("--min-mb", type=float, default=10, help="至少多大的檔案才比對（MB，預設 10）")
    ap.add_argument("--limit", type=int, default=20, help="畫面上最多列幾組（預設 20，報告檔有全部）")
    ap.add_argument("--config", type=Path, default=DEFAULT_ZONES)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)

    require_python()
    use_utf8_console()

    zones = {z["id"]: z for z in load_zones(args.config)}
    unknown = [z for z in args.zones if z not in zones]
    if unknown:
        print(f"未知的區：{unknown}", file=sys.stderr)
        return 2

    def progress(size: int, count: int) -> None:
        print(f"  …比對 {count} 個 {human(size)} 的檔案", file=sys.stderr, flush=True)

    roots = [(p, zones[z].get("exclude", [])) for z in args.zones for p in zones[z]["paths"]]
    min_bytes = int(args.min_mb * MB)
    res = find_duplicates(roots, min_bytes, progress)
    print_summary(res, args.limit)
    print(f"\n報告：{write_report(res, args.zones, min_bytes, args.out)}")
    print("以上只是清單，沒有動任何檔案。內容相同不代表用不到，刪除前請確認沒有程式需要那一份。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
