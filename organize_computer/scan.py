"""分區掃描磁碟用量，一次只掃一區，記憶體用量有上限。

設計重點：
- 用 os.scandir 迭代走訪（不遞迴），stat 直接取自 Windows FindFirstFile 的快取，幾乎不多打系統呼叫。
- 只為「深度 <= depth」的資料夾保留彙總數字，記憶體跟資料夾層數無關，只跟前幾層的資料夾數有關。
- 最大檔案只留前 N 名（heap），不會把整份檔案清單放進記憶體。
- 不跟隨 symlink / junction（Windows 家目錄裡有 "Application Data" 這類指回自己的 junction）。
- 大小以「實際佔用磁碟」計算：稀疏檔、NTFS 壓縮檔、OneDrive 雲端佔位檔的帳面大小
  可能遠大於實際佔用，這些檔案才額外呼叫 GetCompressedFileSizeW 取實際大小；
  其他檔案直接用帳面大小（不含叢集進位）。帳面大小另外記在 logical 欄位。
- 硬連結會被重複計算（例如 C:\\Windows\\WinSxS），所以 Windows 區的數字會偏高。
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ZONES = PROJECT_ROOT / "config" / "zones.yaml"
DEFAULT_SNAPSHOT_DIR = PROJECT_ROOT / "data" / "snapshots"

ROOT_FILES_KEY = "<根目錄的檔案>"

# 帳面大小可能不等於實際佔用的檔案屬性
_FILE_ATTRIBUTE_SPARSE_FILE = 0x200
_FILE_ATTRIBUTE_COMPRESSED = 0x800
_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_SIZE_MISMATCH_ATTRS = (
    _FILE_ATTRIBUTE_SPARSE_FILE
    | _FILE_ATTRIBUTE_COMPRESSED
    | _FILE_ATTRIBUTE_OFFLINE
    | _FILE_ATTRIBUTE_RECALL_ON_OPEN
    | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _GetCompressedFileSizeW = _kernel32.GetCompressedFileSizeW
    _GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    _GetCompressedFileSizeW.restype = wintypes.DWORD

    def _long_path(path: str) -> str:
        """超過 MAX_PATH 的路徑加上 \\\\?\\ 前綴，Win32 API 才讀得到。"""
        if len(path) < 260 or path.startswith("\\\\?\\"):
            return path
        if path.startswith("\\\\"):
            return "\\\\?\\UNC\\" + path[2:]
        return "\\\\?\\" + path

    def allocated_size(path: str) -> int | None:
        """實際佔用磁碟的位元組數；失敗回 None。"""
        high = wintypes.DWORD(0)
        ctypes.set_last_error(0)
        low = _GetCompressedFileSizeW(_long_path(path), ctypes.byref(high))
        if low == 0xFFFFFFFF and ctypes.get_last_error() != 0:
            return None
        return (high.value << 32) | low

else:

    def _long_path(path: str) -> str:
        return path

    def allocated_size(path: str) -> int | None:
        try:
            return os.stat(path, follow_symlinks=False).st_blocks * 512
        except (OSError, AttributeError):
            return None


def disk_size(path: str, st: os.stat_result) -> int:
    """檔案實際佔用磁碟的大小；只有屬性顯示可能不同時才多打一次系統呼叫。"""
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & _SIZE_MISMATCH_ATTRS:
        real = allocated_size(path)
        if real is not None:
            return real
    return st.st_size


def norm(p: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(p))))


@dataclass
class Bucket:
    size: int = 0
    files: int = 0
    newest: float = 0.0  # 底下最新一個檔案的修改時間（epoch 秒），用來判斷還有沒有在用

    def add(self, size: int, mtime: float = 0.0) -> None:
        self.size += size
        self.files += 1
        if mtime > self.newest:
            self.newest = mtime


@dataclass
class ScanResult:
    root: str
    total: Bucket = field(default_factory=Bucket)
    logical_total: int = 0
    buckets: dict[str, Bucket] = field(default_factory=dict)
    # (實際佔用, 路徑, 帳面大小)
    largest: list[tuple[int, str, int]] = field(default_factory=list)
    dirs_scanned: int = 0
    errors: int = 0
    error_samples: list[str] = field(default_factory=list)
    skipped_links: int = 0
    # 完全沒有任何項目的資料夾（不含 root 本身）；只留前 max_empty 筆路徑，總數另計
    empty_dirs: list[str] = field(default_factory=list)
    empty_dirs_total: int = 0
    seconds: float = 0.0


# DirEntry.is_junction 與 os.path.isjunction 從 3.12 才有；更舊的版本認不出 junction 會走進去
MIN_PYTHON = (3, 12)


def require_python() -> None:
    """Python 太舊就直接停下，不要在認不出 junction 的情況下掃描。"""
    if sys.version_info < MIN_PYTHON:
        raise SystemExit(
            f"需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 以上（目前 {sys.version.split()[0]}）：舊版認不出 junction"
        )


def use_utf8_console() -> None:
    """Windows 主控台預設 cp950，中文路徑會亂碼；stdout 與 stderr 都改用 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


def _is_link(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or entry.is_junction()


def is_link_path(path: str) -> bool:
    """路徑本身是 symlink 或 junction。"""
    return os.path.islink(path) or os.path.isjunction(path)


def scan_path(
    root: str,
    depth: int = 1,
    top_files: int = 50,
    excludes: list[str] | None = None,
    progress_every: int = 5000,
    progress=None,
    max_empty: int = 5000,
) -> ScanResult:
    """掃描 root，回傳前 depth 層的彙總與最大的 top_files 個檔案。"""
    root_n = norm(root)
    excluded = {norm(e) for e in (excludes or [])}
    res = ScanResult(root=root_n)
    started = time.perf_counter()

    def bucket(key: str) -> Bucket:
        b = res.buckets.get(key)
        if b is None:
            b = res.buckets[key] = Bucket()
        return b

    def record_error(path: str, exc: OSError) -> None:
        res.errors += 1
        if len(res.error_samples) < 20:
            res.error_samples.append(f"{path}: {exc.strerror or exc}")

    # 堆疊元素：(資料夾路徑, 相對於 root 的前 depth 層名稱)
    stack: list[tuple[str, tuple[str, ...]]] = [(root_n, ())]
    while stack:
        path, rel = stack.pop()
        res.dirs_scanned += 1
        if progress and progress_every and res.dirs_scanned % progress_every == 0:
            progress(res)
        try:
            it = os.scandir(path)
        except OSError as exc:
            record_error(path, exc)
            continue
        has_entries = False
        # 這個資料夾的檔案要累加到哪些統計（前 depth 層各一個）；每個資料夾只算一次，第一個檔案出現時才建立
        dir_buckets: list[Bucket] | None = None
        with it:
            while True:
                # 讀取中途也可能失敗（裝置錯誤、雲端檔、掃描途中被刪）：記一筆錯誤，這個資料夾到此為止
                try:
                    entry = next(it)
                except StopIteration:
                    break
                except OSError as exc:
                    record_error(path, exc)
                    break
                has_entries = True
                try:
                    if _is_link(entry):
                        res.skipped_links += 1
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if excluded and norm(entry.path) in excluded:
                            continue
                        child_rel = rel + (entry.name,) if len(rel) < depth else rel
                        stack.append((entry.path, child_rel))
                        continue
                    st = entry.stat(follow_symlinks=False)
                    logical = st.st_size
                    size = disk_size(entry.path, st)
                except OSError as exc:
                    record_error(entry.path, exc)
                    continue

                mtime = st.st_mtime
                res.total.add(size, mtime)
                res.logical_total += logical
                if dir_buckets is None:
                    keys = ["/".join(rel[:k]) for k in range(1, len(rel) + 1)] if rel else [ROOT_FILES_KEY]
                    dir_buckets = [bucket(k) for k in keys]
                for b in dir_buckets:
                    b.add(size, mtime)

                if top_files:
                    item = (size, entry.path, logical)
                    if len(res.largest) < top_files:
                        heapq.heappush(res.largest, item)
                    elif size > res.largest[0][0]:
                        heapq.heapreplace(res.largest, item)

        if not has_entries and path != root_n:
            res.empty_dirs_total += 1
            if len(res.empty_dirs) < max_empty:
                res.empty_dirs.append(path)

    res.largest.sort(reverse=True)
    res.seconds = time.perf_counter() - started
    return res


def human(n: float) -> str:
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024
    return f"{n:.1f}T"


def load_zones(path: Path = DEFAULT_ZONES) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    zones = data.get("zones", [])
    ids = [z["id"] for z in zones]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"zones.yaml 有重複的 id：{sorted(dup)}")
    return zones


def _iso(ts: float) -> str | None:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else None


def scan_zone(zone: dict, top_files: int = 50, progress=None) -> dict:
    depth = int(zone.get("depth", 1))
    excludes = zone.get("exclude", [])
    roots = []
    for p in zone["paths"]:
        if not os.path.isdir(os.path.expanduser(p)):
            roots.append({"root": norm(p), "missing": True})
            continue
        # 根目錄本身是連結也不跟隨，否則內容會在指向的那一區再算一次
        if is_link_path(os.path.expanduser(p)):
            roots.append({"root": norm(p), "skipped_link": True})
            continue
        r = scan_path(p, depth=depth, top_files=top_files, excludes=excludes, progress=progress)
        roots.append(
            {
                "root": r.root,
                "total_bytes": r.total.size,
                "logical_bytes": r.logical_total,
                "total_files": r.total.files,
                "dirs_scanned": r.dirs_scanned,
                "errors": r.errors,
                "error_samples": r.error_samples,
                "skipped_links": r.skipped_links,
                "empty_dirs_total": r.empty_dirs_total,
                "empty_dirs": sorted(r.empty_dirs),
                "seconds": round(r.seconds, 2),
                "buckets": {
                    k: {"bytes": b.size, "files": b.files, "newest": _iso(b.newest)}
                    for k, b in sorted(r.buckets.items(), key=lambda kv: -kv[1].size)
                },
                "largest_files": [
                    {"bytes": s, "logical_bytes": lg, "path": p} for s, p, lg in r.largest
                ],
            }
        )
    return {
        "zone": zone["id"],
        "name": zone.get("name", zone["id"]),
        "depth": depth,
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        # 上面的大小不含這些資料夾；plan 要知道才不會連它們一起搬走
        "exclude": [norm(e) for e in excludes],
        "roots": roots,
    }


def write_snapshot(snap: dict, out: Path) -> None:
    """寫入快照。Windows 檔名可能含不成對的 surrogate（UTF-16 殘字），
    用 backslashreplace 寫成 \\udcxx 跳脫，仍是合法 JSON，讀回來路徑不變。"""
    text = json.dumps(snap, ensure_ascii=False, indent=1)
    out.write_text(text, encoding="utf-8", errors="backslashreplace")


def print_summary(snap: dict, limit: int = 20) -> None:
    print(f"\n=== {snap['zone']}：{snap['name']} ===")
    for r in snap["roots"]:
        if r.get("missing"):
            print(f"[不存在] {r['root']}")
            continue
        if r.get("skipped_link"):
            print(f"[略過連結] {r['root']}（symlink／junction 不跟隨）")
            continue
        logical = ""
        if r["logical_bytes"] != r["total_bytes"]:
            logical = f"（帳面 {human(r['logical_bytes'])}）"
        print(
            f"{r['root']}  實際佔用 {human(r['total_bytes'])}{logical}，{r['total_files']:,} 個檔案，"
            f"{r['dirs_scanned']:,} 個資料夾，{r['seconds']}s，"
            f"錯誤 {r['errors']}，略過連結 {r['skipped_links']}，空資料夾 {r['empty_dirs_total']:,}"
        )
        top_level = [(k, v) for k, v in r["buckets"].items() if "/" not in k][:limit]
        for k, v in top_level:
            print(f"  {human(v['bytes']):>8}  {v['files']:>9,}  {k}")
        print("  最大檔案：")
        for f in r["largest_files"][:10]:
            note = f"（帳面 {human(f['logical_bytes'])}）" if f["logical_bytes"] != f["bytes"] else ""
            print(f"  {human(f['bytes']):>8}{note}  {f['path']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="分區掃描磁碟用量（一次一區）")
    ap.add_argument("zones", nargs="*", help="要掃的區 id；不給就列出所有區")
    ap.add_argument("--config", type=Path, default=DEFAULT_ZONES)
    ap.add_argument("--out", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    ap.add_argument("--top-files", type=int, default=50)
    args = ap.parse_args(argv)

    require_python()
    use_utf8_console()

    zones = {z["id"]: z for z in load_zones(args.config)}
    if not args.zones:
        for z in zones.values():
            print(f"{z['id']:<20} {z.get('name', '')}  {', '.join(z['paths'])}")
        return 0

    unknown = [z for z in args.zones if z not in zones]
    if unknown:
        print(f"未知的區：{unknown}", file=sys.stderr)
        return 2

    def progress(r: ScanResult) -> None:
        print(f"  …{r.dirs_scanned:,} 個資料夾，{human(r.total.size)}", file=sys.stderr, flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    # 依序一次一區，掃完寫檔、釋放結果，再掃下一區
    for zid in args.zones:
        snap = scan_zone(zones[zid], top_files=args.top_files, progress=progress)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = args.out / f"{zid}_{stamp}.json"
        write_snapshot(snap, out)
        print_summary(snap)
        print(f"快照：{out}")
        del snap
    return 0


if __name__ == "__main__":
    sys.exit(main())
