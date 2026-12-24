import json
import shutil

from organize_computer.growth import changed_folders, compare, main, pick_pair, snapshots_by_zone
from organize_computer.scan import ROOT_FILES_KEY, scan_zone
from organize_computer.stale import find_stale

KB = 1024


def write(p, n):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * n)


def zone(root, **extra):
    return {"id": "t", "name": "測試", "paths": [str(root)], "depth": 2, **extra}


def save(snap, out, stamp):
    out.mkdir(exist_ok=True)
    (out / f"t_{stamp}.json").write_text(json.dumps(snap), encoding="utf-8")


def test_reports_what_grew_shrank_appeared_and_vanished(tmp_path, capsys):
    disk, snaps = tmp_path / "disk", tmp_path / "snaps"
    write(disk / "cache" / "a" / "f", 10 * KB)
    write(disk / "gone" / "f", 50 * KB)
    write(disk / "same" / "f", 500 * KB)
    save(scan_zone(zone(disk)), snaps, "20260101-000000")
    write(disk / "cache" / "a" / "f", 200 * KB)
    write(disk / "new" / "f", 80 * KB)
    write(disk / "top.bin", 30 * KB)
    shutil.rmtree(disk / "gone")
    save(scan_zone(zone(disk)), snaps, "20260201-000000")

    old, new = (json.loads(p.read_text()) for p in pick_pair(snapshots_by_zone(snaps)["t"], None))
    folders = compare(old, new)["roots"][0]["folders"]
    rows = changed_folders(folders, 20 * KB)
    assert rows == [
        ("cache", 10 * KB, 200 * KB),
        ("cache/a", 10 * KB, 200 * KB),
        ("new", 0, 80 * KB),
        ("gone", 50 * KB, 0),
        (ROOT_FILES_KEY, 0, 30 * KB),
    ]

    assert main(["--snapshots", str(snaps), "--min-mb", str(20 / KB)]) == 0
    out = capsys.readouterr().out
    assert "+190.0K" in out and "新出現" in out and "已不見" in out and "same" not in out
    assert "（原本 10.0K）" in out


def test_child_changes_that_cancel_out_are_still_listed():
    folders = {"p": (100, 100), "p/a": (90, 10), "p/b": (10, 90), "q": (5, 6)}
    assert changed_folders(folders, 50) == [("p/a", 90, 10), ("p/b", 10, 90)]


def test_unscanned_root_is_a_warning_not_a_loss(tmp_path):
    write(tmp_path / "d" / "f", KB)
    old = scan_zone(zone(tmp_path))
    new = scan_zone(zone(tmp_path))
    new["roots"] = [{"root": old["roots"][0]["root"], "missing": True}]
    result = compare(old, new)
    assert result["roots"] == []
    assert "沒有掃到" in result["warnings"][0]


def test_different_scope_is_pointed_out(tmp_path):
    write(tmp_path / "d" / "sub" / "f", KB)
    old = scan_zone(zone(tmp_path))
    new = scan_zone(zone(tmp_path, depth=1, exclude=[str(tmp_path / "x")]))
    new["roots"][0]["errors"] = 3
    result = compare(old, new)
    assert len(result["warnings"]) == 3
    assert set(result["roots"][0]["folders"]) == {"d"}


def test_days_picks_the_closest_old_enough_snapshot(tmp_path):
    for stamp in ("20260101-000000", "20260120-000000", "20260130-000000", "20260201-000000"):
        (tmp_path / f"a_b_{stamp}.json").write_text("{}")
    (tmp_path / "notes.json").write_text("{}")
    items = snapshots_by_zone(tmp_path)["a_b"]
    names = lambda days: [p.stem[4:12] for p in pick_pair(items, days)]
    assert names(None) == ["20260130", "20260201"]
    assert names(7) == ["20260120", "20260201"]
    assert names(365) == ["20260101", "20260201"]
    assert pick_pair(items[:1], None) is None


def test_single_or_unknown_snapshot_exits_2(tmp_path):
    (tmp_path / "a_20260101-000000.json").write_text("{}")
    assert main(["--snapshots", str(tmp_path)]) == 2
    assert main(["nope", "--snapshots", str(tmp_path)]) == 2


def test_stale_skips_a_root_that_is_a_link():
    """分區的根目錄是 junction 時，快照沒有資料夾統計，stale 以前會停在 KeyError。"""
    from datetime import datetime

    snap = {"zone": "t", "roots": [{"root": "/x", "skipped_link": True}]}
    assert find_stale([snap], 1, datetime.now()) == []
