import json
import os

import pytest

from organize_computer import duplicates
from organize_computer.duplicates import find_duplicates, main

KB = 1024


def write(p, data, mtime=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


def names(group):
    return [os.path.basename(f["path"]) for f in group["files"]]


def find(*roots, min_bytes=1, exclude=()):
    return find_duplicates([(str(r), [str(e) for e in exclude]) for r in roots], min_bytes)


def test_groups_identical_files_biggest_saving_first(tmp_path):
    write(tmp_path / "a" / "new", b"x" * 300 * KB, mtime=2_000_000)
    write(tmp_path / "b" / "old", b"x" * 300 * KB, mtime=1_000_000)
    for n in "123":
        write(tmp_path / f"s{n}", b"y" * 200 * KB, mtime=1_000_000)
    write(tmp_path / "unique", b"z" * 300 * KB)
    res = find(tmp_path)
    assert [names(g) for g in res.groups] == [["s1", "s2", "s3"], ["old", "new"]]
    assert res.checked == 6


def test_same_size_and_edges_but_different_middle(tmp_path):
    edge = b"e" * 64 * KB
    write(tmp_path / "a", edge + b"1" * 64 * KB + edge)
    write(tmp_path / "b", edge + b"2" * 64 * KB + edge)
    assert find(tmp_path).groups == []


@pytest.mark.parametrize("size", [1, 64 * KB, 64 * KB + 1, 128 * KB, 128 * KB + 1])
def test_last_byte_difference_around_the_edge_sizes(tmp_path, size):
    write(tmp_path / "a", b"x" * (size - 1) + b"1")
    write(tmp_path / "b", b"x" * (size - 1) + b"2")
    assert find(tmp_path).groups == []


def test_savings_use_the_space_on_disk(tmp_path, monkeypatch):
    # 壓縮過的大檔案刪掉省不了多少，不該排在前面
    for n in "ab":
        write(tmp_path / f"packed{n}", b"x" * 900 * KB)
        write(tmp_path / f"plain{n}", b"y" * 100 * KB)
    real = {"packeda": 10 * KB, "packedb": 30 * KB}
    monkeypatch.setattr(duplicates, "disk_size", lambda p, st: real.get(os.path.basename(p), st.st_size))
    groups = find(tmp_path).groups
    assert [(g["bytes"], duplicates.wasted(g)) for g in groups] == [(100 * KB, 100 * KB), (900 * KB, 10 * KB)]


def test_small_empty_and_excluded_files_are_left_out(tmp_path):
    for n in "ab":
        write(tmp_path / f"small{n}", b"x" * 10)
        write(tmp_path / f"empty{n}", b"")
    write(tmp_path / "keep", b"x" * KB)
    write(tmp_path / "skip" / "copy", b"x" * KB)
    assert find(tmp_path, min_bytes=100, exclude=[tmp_path / "skip"]).groups == []
    found = [sorted(names(g)) for g in find(tmp_path, min_bytes=0).groups]
    assert found == [["copy", "keep"], ["smalla", "smallb"]]


def test_hard_links_do_not_count_as_copies(tmp_path):
    a = write(tmp_path / "a", b"x" * KB)
    os.link(a, tmp_path / "b")
    assert find(tmp_path).groups == []
    write(tmp_path / "c", b"x" * KB)
    assert len(find(tmp_path).groups[0]["files"]) == 2


def test_links_are_not_followed(tmp_path):
    a = write(tmp_path / "real" / "a", b"x" * KB)
    try:
        os.symlink(a, tmp_path / "link")
        os.symlink(tmp_path / "real", tmp_path / "dirlink", target_is_directory=True)
    except OSError:
        pytest.skip("沒有建立 symlink 的權限")
    assert find(tmp_path).groups == []
    assert find(tmp_path / "dirlink").missing


def test_overlapping_and_missing_roots(tmp_path):
    write(tmp_path / "d" / "a", b"x" * KB)
    res = find(tmp_path, tmp_path / "d", tmp_path / "nope")
    assert res.groups == []
    assert res.checked == 1
    assert len(res.missing) == 1


def test_cloud_placeholders_are_never_read(tmp_path, monkeypatch):
    for n in "ab":
        write(tmp_path / n, b"x" * KB)
    real = os.scandir

    class Entry:
        def __init__(self, e):
            self.e, self.path, self.name = e, e.path, e.name

        def __getattr__(self, k):
            return getattr(self.e, k)

        def stat(self, **kw):
            st = self.e.stat(**kw)
            return type("St", (), {"st_size": st.st_size, "st_file_attributes": 0x400000})()

    class Scan:
        def __init__(self, p):
            self.it = real(p)

        def __enter__(self):
            return (Entry(e) for e in self.it)

        def __exit__(self, *a):
            self.it.close()

    monkeypatch.setattr(duplicates.os, "scandir", Scan)
    monkeypatch.setattr(duplicates, "_edges", lambda *a: pytest.fail("讀了雲端檔"))
    res = find(tmp_path)
    assert (res.cloud, res.checked, res.groups) == (2, 0, [])


def test_file_changed_while_comparing_is_not_reported(tmp_path, monkeypatch):
    for n in "ab":
        write(tmp_path / n, b"x" * KB, mtime=1_000_000)
    real = duplicates._sha256

    def slow(path):
        digest = real(path)
        if path.endswith("b"):
            os.utime(path, (2_000_000, 2_000_000))
        return digest

    monkeypatch.setattr(duplicates, "_sha256", slow)
    res = find(tmp_path)
    assert res.groups == []
    assert res.errors == 1


def test_command_writes_a_report_and_touches_nothing(tmp_path, capsys):
    disk = tmp_path / "disk"
    for n in "ab":
        write(disk / n, b"x" * 20 * KB)
    config = tmp_path / "zones.yaml"
    config.write_text(json.dumps({"zones": [{"id": "t", "paths": [str(disk)]}]}))
    before = {p: p.stat().st_mtime_ns for p in disk.iterdir()}

    assert main(["t", "--min-mb", str(10 / KB), "--config", str(config), "--out", str(tmp_path / "out")]) == 0
    assert "可省 20.0K" in capsys.readouterr().out
    report = json.loads(next((tmp_path / "out").iterdir()).read_text(encoding="utf-8"))
    assert len(report["groups"][0]["files"]) == 2
    assert before == {p: p.stat().st_mtime_ns for p in disk.iterdir()}
    assert main(["nope", "--config", str(config)]) == 2
