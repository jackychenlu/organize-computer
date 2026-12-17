import os

import pytest

from organize_computer.scan import ROOT_FILES_KEY, human, load_zones, scan_path


def write(p, n):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * n)


def test_aggregates_by_depth(tmp_path):
    write(tmp_path / "a.txt", 10)
    write(tmp_path / "d1" / "f", 100)
    write(tmp_path / "d1" / "sub" / "g", 1000)
    write(tmp_path / "d2" / "deep" / "deeper" / "h", 5)

    r = scan_path(tmp_path, depth=2)

    assert r.total.size == 1115
    assert r.total.files == 4
    assert r.buckets[ROOT_FILES_KEY].size == 10
    assert r.buckets["d1"].size == 1100
    assert r.buckets["d1/sub"].size == 1000
    assert r.buckets["d2/deep"].size == 5
    # 超過 depth 的層級不另外建桶
    assert "d2/deep/deeper" not in r.buckets


def test_largest_files_bounded(tmp_path):
    for i in range(10):
        write(tmp_path / f"f{i}", i + 1)
    r = scan_path(tmp_path, depth=1, top_files=3)
    assert [s for s, _, _ in r.largest] == [10, 9, 8]


@pytest.mark.skipif(os.name != "nt", reason="稀疏檔測試只在 Windows 跑")
def test_sparse_file_counts_allocated_size(tmp_path):
    import subprocess

    p = tmp_path / "sparse.img"
    p.write_bytes(b"")
    done = subprocess.run(["fsutil", "sparse", "setflag", str(p)], capture_output=True)
    if done.returncode != 0:
        pytest.skip("無法設定稀疏旗標")
    with open(p, "r+b") as f:
        f.truncate(256 * 1024 * 1024)  # 帳面 256MB，實際幾乎 0

    # NTFS 對稀疏檔實際配置的量不固定（實測 3MB～33MB），只驗證明顯小於帳面大小
    limit = 128 * 1024 * 1024
    r = scan_path(tmp_path, depth=1)
    assert r.logical_total == 256 * 1024 * 1024
    assert r.total.size < limit
    size, _, logical = r.largest[0]
    assert logical == 256 * 1024 * 1024
    assert size < limit


def test_exclude(tmp_path):
    write(tmp_path / "keep" / "a", 1)
    write(tmp_path / "skip" / "b", 99)
    r = scan_path(tmp_path, depth=1, excludes=[str(tmp_path / "skip")])
    assert r.total.size == 1
    assert "skip" not in r.buckets


def test_does_not_follow_symlink(tmp_path):
    write(tmp_path / "real" / "a", 50)
    try:
        os.symlink(tmp_path / "real", tmp_path / "link", target_is_directory=True)
    except OSError:
        pytest.skip("此環境不能建立 symlink")
    r = scan_path(tmp_path, depth=1)
    assert r.total.size == 50
    assert r.skipped_links == 1


@pytest.mark.skipif(os.name != "nt", reason="junction 只存在於 Windows")
def test_does_not_follow_junction(tmp_path):
    import subprocess

    write(tmp_path / "real" / "a", 50)
    done = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(tmp_path / "jn"), str(tmp_path / "real")],
        capture_output=True,
    )
    if done.returncode != 0:
        pytest.skip("無法建立 junction")
    r = scan_path(tmp_path, depth=1)
    assert r.total.size == 50
    assert r.skipped_links == 1


@pytest.mark.skipif(os.name != "nt", reason="junction 只存在於 Windows")
def test_zone_root_that_is_junction_is_skipped(tmp_path):
    import subprocess

    from organize_computer.scan import scan_zone

    write(tmp_path / "real" / "a", 50)
    done = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(tmp_path / "jn"), str(tmp_path / "real")],
        capture_output=True,
    )
    if done.returncode != 0:
        pytest.skip("無法建立 junction")
    snap = scan_zone({"id": "t", "paths": [str(tmp_path / "jn")]})
    assert snap["roots"][0].get("skipped_link") is True


def test_unreadable_root_counts_error(tmp_path):
    """scandir 失敗（這裡用不存在的路徑模擬）記一筆錯誤，不中斷掃描。"""
    r = scan_path(tmp_path / "nope", depth=1)
    assert r.errors == 1


def test_snapshot_with_lone_surrogate_roundtrips(tmp_path):
    import json

    from organize_computer.scan import write_snapshot

    bad = "C:\\x\\壞\udc80名.txt"
    out = tmp_path / "snap.json"
    write_snapshot({"path": bad}, out)
    assert json.loads(out.read_text(encoding="utf-8"))["path"] == bad


def test_empty_dirs_only_counts_truly_empty(tmp_path):
    (tmp_path / "e1").mkdir()
    (tmp_path / "nest" / "e2").mkdir(parents=True)  # nest 有子資料夾，不算空；e2 算
    write(tmp_path / "full" / "f", 1)
    r = scan_path(tmp_path, depth=1)
    names = sorted(os.path.basename(p) for p in r.empty_dirs)
    assert names == ["e1", "e2"]
    assert r.empty_dirs_total == 2


def test_empty_dirs_list_is_capped(tmp_path):
    for i in range(10):
        (tmp_path / f"e{i}").mkdir()
    r = scan_path(tmp_path, depth=1, max_empty=3)
    assert len(r.empty_dirs) == 3
    assert r.empty_dirs_total == 10


def test_root_itself_not_counted_empty(tmp_path):
    r = scan_path(tmp_path, depth=1)
    assert r.empty_dirs_total == 0


def test_human():
    assert human(512) == "512B"
    assert human(2048) == "2.0K"
    assert human(3 * 1024**3) == "3.0G"


def test_default_zones_load_with_unique_ids():
    zones = load_zones()
    assert len(zones) == len({z["id"] for z in zones})
    for z in zones:
        assert z["paths"]
