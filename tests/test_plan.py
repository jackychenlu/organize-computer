import json
import os
import subprocess
import time

import pytest

from organize_computer import plan as plan_mod
from organize_computer.plan import (
    DEFAULT_RULES,
    RulesError,
    build_plans,
    compile_pattern,
    load_rules,
    main,
    path_key,
)
from organize_computer.scan import scan_zone, write_snapshot

MB = 1024 * 1024


@pytest.fixture(autouse=True)
def fake_home(tmp_path_factory, monkeypatch):
    """家目錄換成假的，測試不受真正的家目錄影響。"""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.fixture
def disk(tmp_path):
    d = tmp_path / "disk"
    d.mkdir()
    return d


def write(p, n=1, age_days=0):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * n)
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))


def make_rules(tmp_path, rules, keep=()):
    p = tmp_path / "rules.yaml"
    # JSON 是合法的 YAML，路徑裡的反斜線也不用另外跳脫
    p.write_text(json.dumps({"keep": list(keep), "rules": rules}), encoding="utf-8")
    return p


def rule(root, pattern="*", **extra):
    return {"id": "r", "type": "dir", "paths": [f"{root.as_posix()}/{pattern}"], "reason": "測試", **extra}


def run(tmp_path, disk, rules, keep=(), depth=1):
    snap = scan_zone({"id": "t", "paths": [str(disk)], "depth": depth})
    [plan] = build_plans([snap], load_rules(make_rules(tmp_path, rules, keep)))
    return plan


def names(entries):
    return sorted(os.path.basename(e["path"]) for e in entries)


def tree(root):
    """整棵樹的路徑、大小、修改時間與內容。"""
    out = {}
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        out[p.relative_to(root).as_posix()] = (st.st_mode, st.st_mtime_ns, p.read_bytes() if p.is_file() else None)
    return out


# ---- 命中與不命中 ----


def test_dir_rule_needs_every_condition(tmp_path, disk):
    write(disk / "old-big" / "f", 2 * MB, age_days=100)
    write(disk / "old-small" / "f", 10, age_days=100)
    write(disk / "new-big" / "f", 2 * MB)
    write(disk / "other" / "f", 2 * MB, age_days=100)

    plan = run(tmp_path, disk, [rule(disk, "*-*", min_mb=1, older_than_days=30)])

    assert names(plan["items"]) == ["old-big"]
    item = plan["items"][0]
    assert item["action"] == "quarantine"
    assert (item["bytes"], item["files"], item["rule"], item["reason"]) == (2 * MB, 1, "r", "測試")


def test_one_new_file_makes_dir_not_stale(tmp_path, disk):
    write(disk / "d" / "old", age_days=100)
    write(disk / "d" / "deep" / "new")
    assert run(tmp_path, disk, [rule(disk, older_than_days=30)])["items"] == []


def test_file_rule_by_extension_and_age(tmp_path, disk):
    write(disk / "a.ISO", 10, age_days=100)
    write(disk / "sub" / "b.iso", 20, age_days=100)
    write(disk / "new.iso", 30)
    write(disk / "c.txt", 40, age_days=100)

    plan = run(tmp_path, disk, [rule(disk, "**", type="file", extensions=[".iso"], older_than_days=30)])

    assert names(plan["items"]) == ["a.ISO", "b.iso"]
    assert plan["skipped"] == []


def test_child_of_planned_dir_is_not_listed_again(tmp_path, disk):
    write(disk / "top" / "sub" / "f", 5)
    plan = run(tmp_path, disk, [rule(disk, "**"), rule(disk, "**", id="f", type="file")], depth=2)
    assert names(plan["items"]) == ["top"]


# ---- 保留清單優先 ----


def test_keep_wins_over_rule(tmp_path, disk):
    write(disk / "keep-me" / "f")
    write(disk / "junk" / "f")
    plan = run(tmp_path, disk, [rule(disk)], keep=[f"{disk.as_posix()}/keep-*"])
    assert names(plan["items"]) == ["junk"]
    assert names(plan["skipped"]) == ["keep-me"]


def test_everything_under_kept_dir_is_kept(tmp_path, disk):
    write(disk / "docs" / "sub" / "f.iso")
    plan = run(tmp_path, disk, [rule(disk, "**", type="file")], keep=[f"{disk.as_posix()}/docs"])
    assert plan["items"] == []


def test_dir_containing_kept_item_is_kept_but_siblings_are_not(tmp_path, disk):
    """搬走上層會一起搬走要保留的東西，所以上層不能列入；其他子資料夾仍可以。"""
    write(disk / "proj" / "deep" / ".git" / "HEAD")
    write(disk / "proj" / "cache" / "f")
    plan = run(tmp_path, disk, [rule(disk, "**")], keep=["**/.git"], depth=2)
    assert names(plan["items"]) == ["cache"]
    assert {"proj", "deep"} <= set(names(plan["skipped"]))


def test_keep_applies_through_linked_parent(tmp_path, disk):
    """掃描的根目錄經過連結時，用實際位置比對保留清單。"""
    write(disk / "real" / "zone" / "secret" / "f")
    try:
        os.symlink(disk / "real", disk / "link", target_is_directory=True)
    except OSError:
        pytest.skip("此環境不能建立 symlink")
    snap = scan_zone({"id": "t", "paths": [str(disk / "link" / "zone")], "depth": 1})
    rules = load_rules(make_rules(tmp_path, [rule(disk, "**")], keep=[f"{disk.as_posix()}/real/zone/secret"]))
    assert build_plans([snap], rules)[0]["items"] == []


def test_keep_written_through_link_protects_real_location(tmp_path, disk):
    write(disk / "real" / "f")
    try:
        os.symlink(disk / "real", disk / "docs", target_is_directory=True)
    except OSError:
        pytest.skip("此環境不能建立 symlink")
    plan = run(tmp_path, disk, [rule(disk)], keep=[f"{disk.as_posix()}/docs"])
    assert plan["items"] == []


def test_keep_root_protects_everything(tmp_path, disk):
    write(disk / "junk" / "f")
    root = disk.anchor.replace("\\", "/")  # / 或 C:/
    assert run(tmp_path, disk, [rule(disk)], keep=[root])["items"] == []


def test_dir_containing_zone_exclude_is_not_planned(tmp_path, disk):
    """掃描時排除的資料夾不在快照的統計裡，也不能跟著上層一起被搬走。"""
    write(disk / "d" / "private" / "f", 100)
    write(disk / "d" / "cache" / "f", 10)
    zone = {"id": "t", "paths": [str(disk)], "depth": 2, "exclude": [str(disk / "d" / "private")]}
    [plan] = build_plans([scan_zone(zone)], load_rules(make_rules(tmp_path, [rule(disk, "**")])))
    assert names(plan["items"]) == ["cache"]
    assert "排除" in plan["skipped"][0]["reason"]


def test_dir_containing_mount_point_is_not_planned(tmp_path, disk, monkeypatch):
    write(disk / "d" / "mnt" / "f")
    write(disk / "ok" / "f")
    real = os.path.ismount
    monkeypatch.setattr(plan_mod.os.path, "ismount", lambda p: os.path.basename(p) == "mnt" or real(p))
    plan = run(tmp_path, disk, [rule(disk)])
    assert names(plan["items"]) == ["ok"]
    assert "掛載點" in plan["skipped"][0]["reason"]


# ---- 以磁碟現況為準 ----


def test_changes_after_scan_are_rechecked(tmp_path, disk):
    for n in ("gone", "touched", "same"):
        write(disk / n / "f", 10, age_days=100)
    snap = scan_zone({"id": "t", "paths": [str(disk)], "depth": 1})
    (disk / "gone" / "f").unlink()
    (disk / "gone").rmdir()
    write(disk / "touched" / "new")

    rules = load_rules(make_rules(tmp_path, [rule(disk, older_than_days=30)]))
    [plan] = build_plans([snap], rules)
    assert names(plan["items"]) == ["same"]
    assert names(plan["skipped"]) == ["gone", "touched"]


def test_unreadable_content_blocks_dir(tmp_path, disk, monkeypatch):
    write(disk / "d" / "locked" / "f")
    write(disk / "ok" / "f")
    snap = scan_zone({"id": "t", "paths": [str(disk)], "depth": 1})
    real_scandir = os.scandir

    def scandir(path):
        if str(path).endswith("locked"):
            raise PermissionError(13, "Permission denied")
        return real_scandir(path)

    monkeypatch.setattr(plan_mod.os, "scandir", scandir)
    [plan] = build_plans([snap], load_rules(make_rules(tmp_path, [rule(disk)])))
    assert names(plan["items"]) == ["ok"]
    assert "讀不到" in plan["skipped"][0]["reason"]


def test_home_and_its_parents_are_never_planned(tmp_path, disk, monkeypatch):
    home = disk / "users" / "me"
    write(home / "f")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    plan = run(tmp_path, disk, [rule(disk, "**")], depth=2)
    assert plan["items"] == []
    assert names(plan["skipped"]) == ["me", "users"]


@pytest.mark.skipif(os.name != "nt", reason="junction 只存在於 Windows")
def test_junction_inside_dir_is_not_followed(tmp_path, disk):
    write(disk / "outside" / "big", 5 * MB)
    write(disk / "d" / "f", 10)
    done = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(disk / "d" / "jn"), str(disk / "outside")], capture_output=True
    )
    if done.returncode != 0:
        pytest.skip("無法建立 junction")
    plan = run(tmp_path, disk, [rule(disk, "d")])
    assert plan["items"][0]["bytes"] == 10


# ---- plan 只讀 ----


def test_plan_command_changes_nothing_but_writes_plan(tmp_path, disk, capsys):
    write(disk / "junk" / "sub" / "f", 100, age_days=100)
    write(disk / "keep" / "f", 100, age_days=100)
    snaps, out = tmp_path / "snaps", tmp_path / "plans"
    snaps.mkdir()
    write_snapshot(scan_zone({"id": "t", "name": "測試區", "paths": [str(disk)], "depth": 1}), snaps / "t_20260101-000000.json")
    rules = make_rules(tmp_path, [rule(disk)], keep=[f"{disk.as_posix()}/keep"])
    args = ["--rules", str(rules), "--snapshots", str(snaps), "--out", str(out)]

    before = tree(disk)
    assert main(args) == 0
    assert main(args) == 0
    assert tree(disk) == before

    plans = list(out.glob("*.json"))
    assert len(plans) == 2  # 同一秒重跑也不蓋掉前一份
    assert names(json.loads(plans[0].read_text(encoding="utf-8"))["items"]) == ["junk"]
    assert "沒有動任何檔案" in capsys.readouterr().out


def test_unknown_zone_is_an_error(tmp_path, disk):
    rules = make_rules(tmp_path, [rule(disk)])
    out = tmp_path / "plans"
    assert main(["nope", "--rules", str(rules), "--snapshots", str(tmp_path), "--out", str(out)]) == 2
    assert not out.exists()


# ---- 規則檔 ----


def test_default_rules_load():
    rules = load_rules(DEFAULT_RULES)
    assert rules.keep and rules.rules


@pytest.mark.parametrize(
    "change",
    [
        {"older_than_day": 30},  # 打錯字：忽略的話規則會變寬
        {"type": "folder"},
        {"paths": []},
        {"paths": ["relative/dir"]},
        {"paths": ["/a/../b"]},
        {"paths": ["/a/b**"]},
        {"reason": ""},
        {"min_mb": -1},
        {"min_mb": True},
        {"older_than_days": "30"},
        {"extensions": [".iso"]},  # dir 不能用副檔名
        {"type": "file", "extensions": ["iso"]},
    ],
)
def test_bad_rule_is_rejected(tmp_path, change):
    with pytest.raises(RulesError):
        load_rules(make_rules(tmp_path, [{**rule(tmp_path), **change}]))


def test_missing_keep_section_is_rejected(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text("rules: []\n", encoding="utf-8")
    with pytest.raises(RulesError):
        load_rules(p)


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("/a/*", "/a/b", True),
        ("/a/*", "/a/b/c", False),
        ("/a/**", "/a/b/c", True),
        ("/a/**", "/a", False),
        ("/a/**/x", "/a/x", True),
        ("/a/**/x", "/a/b/c/x", True),
        ("**/.git", "/a/b/.git", True),
        ("**/.git", "/a/b/x.git", False),
        ("/a/b?", "/a/bc", True),
        ("/a/b.c", "/a/bxc", False),
        ("/a/[x]", "/a/[x]", True),
    ],
)
def test_patterns(pattern, path, expected):
    assert bool(compile_pattern(pattern).fullmatch(path_key(path))) is expected


@pytest.mark.skipif(os.name != "nt", reason="只有 Windows 的路徑不分大小寫")
def test_patterns_ignore_case_on_windows():
    assert compile_pattern("C:/Users/*/Temp").fullmatch(path_key("c:\\users\\Me\\TEMP"))
