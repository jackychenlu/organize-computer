import os
import time
from datetime import datetime, timedelta

from organize_computer.scan import scan_path, scan_zone
from organize_computer.stale import find_stale, latest_snapshots

MB = 1024 * 1024


def write(p, n, age_days=0):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * n)
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))


def test_bucket_tracks_newest_mtime(tmp_path):
    write(tmp_path / "d" / "old", 1, age_days=400)
    write(tmp_path / "d" / "new", 1, age_days=1)
    r = scan_path(tmp_path, depth=1)
    newest = datetime.fromtimestamp(r.buckets["d"].newest)
    assert datetime.now() - newest < timedelta(days=2)


def test_find_stale_filters_and_prunes_children(tmp_path):
    write(tmp_path / "old" / "a" / "f", 2 * MB, age_days=400)
    write(tmp_path / "old" / "b" / "f", 2 * MB, age_days=400)
    write(tmp_path / "fresh" / "f", 5 * MB)
    write(tmp_path / "tiny" / "f", 10, age_days=400)
    snap = scan_zone({"id": "t", "paths": [str(tmp_path)], "depth": 2})

    items = find_stale([snap], min_bytes=1 * MB, older_than=datetime.now() - timedelta(days=180))
    paths = [i["path"].replace("\\", "/").rsplit("/", 1)[-1] for i in items]

    assert paths == ["old"]  # fresh 太新、tiny 太小、old 底下的子資料夾不重複列
    assert items[0]["bytes"] == 4 * MB


def test_prune_children_when_sibling_sorts_between(tmp_path):
    """「old-x」的字串排序夾在「old」與「old\\sub」中間，子資料夾仍不能重複列、重複算。"""
    write(tmp_path / "old" / "sub" / "f", 2 * MB, age_days=400)
    write(tmp_path / "old-x" / "f", 3 * MB, age_days=400)
    snap = scan_zone({"id": "t", "paths": [str(tmp_path)], "depth": 2})

    items = find_stale([snap], min_bytes=1 * MB, older_than=datetime.now() - timedelta(days=180))
    names = sorted(os.path.basename(i["path"]) for i in items)

    assert names == ["old", "old-x"]
    assert sum(i["bytes"] for i in items) == 5 * MB


def test_latest_snapshot_per_zone(tmp_path):
    for name in ["a_20260101-000000", "a_20260201-000000", "b_20260101-000000"]:
        (tmp_path / f"{name}.json").write_text("{}")
    got = sorted(p.stem for p in latest_snapshots(tmp_path))
    assert got == ["a_20260201-000000", "b_20260101-000000"]
