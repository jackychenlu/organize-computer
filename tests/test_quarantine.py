import json
import os
import time

import pytest

from organize_computer import plan as plan_mod
from organize_computer import quarantine as q
from organize_computer.plan import build_plans, load_rules, protect, write_plan
from organize_computer.scan import norm, scan_zone


def yes(prompt):
    return True


def write(p, text="x", age_days=100):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    t = time.time() - age_days * 86400
    os.utime(p, (t, t))


def tree(root):
    """整棵樹的路徑、修改時間與內容；資料夾的修改時間會因搬走子項目而變，只比檔案的。"""
    return {
        p.relative_to(root).as_posix(): (p.lstat().st_mtime_ns, p.read_bytes()) if p.is_file() else "dir"
        for p in sorted(root.rglob("*"))
    }


class Env:
    """假的磁碟、規則、隔離區與計畫。"""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.disk = tmp_path / "disk"
        self.disk.mkdir()
        self.qdir = tmp_path / "quarantine"
        self.config = tmp_path / "quarantine.yaml"
        self.config.write_text(json.dumps({"dirs": [str(self.qdir)]}), encoding="utf-8")
        self.dirs = [norm(self.qdir)]
        self.rules_path = tmp_path / "rules.yaml"
        self.set_rules()

    def set_rules(self, keep=(), pattern="junk*"):
        rule = {"id": "r", "type": "dir", "paths": [f"{self.disk.as_posix()}/{pattern}"], "reason": "測試"}
        self.rules_path.write_text(json.dumps({"keep": list(keep), "rules": [rule]}), encoding="utf-8")
        self.rules = load_rules(self.rules_path)

    def plan(self, depth=1):
        snap = scan_zone({"id": "t", "paths": [str(self.disk)], "depth": depth})
        [plan] = build_plans([snap], self.rules)
        plan["items"].sort(key=lambda i: i["path"])
        return plan

    def apply(self, plan=None, confirm=yes):
        return q.apply_plan(plan or self.plan(), self.tmp / "plan.json", self.rules, self.dirs, confirm)

    def batch_ids(self):
        return sorted(p.name for p in self.qdir.iterdir()) if self.qdir.exists() else []

    def restore(self, batch_id=None, confirm=yes):
        return q.restore(batch_id or self.batch_ids()[0], self.dirs, confirm)


@pytest.fixture
def env(tmp_path, tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return Env(tmp_path)


# ---- 完整來回 ----


def test_apply_list_restore_roundtrip(env, capsys):
    write(env.disk / "Junk1" / "Sub" / "檔案.TXT", "內容一")
    write(env.disk / "junk2" / "b", "內容二")
    (env.disk / "junk2" / "empty").mkdir()
    write(env.disk / "other" / "c", "不該動")
    env.set_rules(pattern="*unk*")
    before = tree(env.disk)

    assert env.apply() == 0
    assert set(tree(env.disk)) == {"other", "other/c"}
    capsys.readouterr()

    assert q.list_batches(env.dirs) == 0
    assert capsys.readouterr().out.count("[隔離中]") == 2

    assert env.restore() == 0
    assert tree(env.disk) == before  # 檔名大小寫、內容、時間戳都一樣

    q.list_batches(env.dirs)
    assert capsys.readouterr().out.count("[已還原]") == 2


def test_manifest_records_where_things_came_from(env):
    write(env.disk / "junk" / "a", "12345")
    env.apply()
    manifest = json.loads((env.qdir / env.batch_ids()[0] / "manifest.json").read_text(encoding="utf-8"))
    [item] = manifest["items"]
    assert q.path_key(item["path"]) == q.path_key(str(env.disk / "junk"))
    assert (item["bytes"], item["rule"], item["reason"]) == (5, "r", "測試")
    assert item["moved_at"] and manifest["plan"].endswith("plan.json")


def test_restore_recreates_missing_parent(env):
    env.set_rules(pattern="group/junk")
    write(env.disk / "group" / "junk" / "a")
    assert env.apply(env.plan(depth=2)) == 0
    (env.disk / "group").rmdir()
    assert env.restore() == 0
    assert (env.disk / "group" / "junk" / "a").exists()


def test_read_only_file_roundtrips(env):
    f = env.disk / "junk" / "ro"
    write(f)
    f.chmod(0o444)
    try:
        assert env.apply() == 0
        assert env.restore() == 0
        assert not os.stat(f).st_mode & 0o200
    finally:
        if f.exists():
            f.chmod(0o644)


# ---- 沒有確認就不搬 ----


@pytest.mark.parametrize("answer", ["", "y", "no", None])
def test_nothing_moves_without_yes(env, monkeypatch, answer):
    write(env.disk / "junk" / "a")
    before = tree(env.tmp)

    def fake_input(prompt):
        if answer is None:
            raise EOFError  # 不是互動環境
        return answer

    monkeypatch.setattr("builtins.input", fake_input)
    assert env.apply(confirm=q._confirm) == 1
    assert tree(env.tmp) == before


def test_restore_without_yes_moves_nothing(env):
    write(env.disk / "junk" / "a")
    env.apply()
    before = tree(env.tmp)
    assert env.restore(confirm=lambda prompt: False) == 1
    assert tree(env.tmp) == before


# ---- 搬之前重新檢查 ----


def test_item_changed_after_plan_is_not_moved(env):
    write(env.disk / "junk1" / "a")
    write(env.disk / "junk2" / "a")
    plan = env.plan()
    write(env.disk / "junk1" / "new", age_days=0)
    assert env.apply(plan) == 0
    assert (env.disk / "junk1" / "new").exists()
    assert not (env.disk / "junk2").exists()


def test_item_changed_while_confirming_is_not_moved(env, capsys):
    write(env.disk / "junk1" / "a")
    write(env.disk / "junk2" / "a")

    def change_then_yes(prompt):
        write(env.disk / "junk2" / "new", age_days=0)
        return True

    assert env.apply(confirm=change_then_yes) == 1
    assert (env.disk / "junk2" / "new").exists()
    assert "有變動" in capsys.readouterr().err
    assert env.restore() == 0
    assert (env.disk / "junk1" / "a").exists()


def test_keep_added_after_plan_is_respected(env):
    write(env.disk / "junk" / "a")
    plan = env.plan()
    env.set_rules(keep=[f"{env.disk.as_posix()}/junk"])
    assert env.apply(plan) == 1
    assert (env.disk / "junk" / "a").exists()


def test_item_containing_quarantine_is_not_moved(env):
    write(env.disk / "junk" / "a")
    env.dirs = [norm(env.disk / "junk" / "q")]
    assert env.apply() == 1
    assert (env.disk / "junk" / "a").exists()


def test_other_volume_is_not_moved(env, monkeypatch):
    write(env.disk / "junk" / "a")
    monkeypatch.setattr(q, "_device", lambda path: -1)
    assert env.apply() == 1
    assert (env.disk / "junk" / "a").exists()


def test_overlapping_items_in_edited_plan(env):
    write(env.disk / "junk" / "sub" / "a")
    plan = env.plan()
    env.set_rules(pattern="junk/sub")
    plan["items"] += env.plan(depth=2)["items"]
    assert len(plan["items"]) == 2
    assert env.apply(plan) == 0
    assert env.restore() == 0
    assert (env.disk / "junk" / "sub" / "a").exists()


def test_quarantined_items_are_not_planned_again(env):
    env.qdir = env.disk / "junk-q"
    env.dirs = [norm(env.qdir)]
    write(env.disk / "junk" / "a")
    assert env.apply() == 0
    env.set_rules(pattern="**")
    env.rules = protect(env.rules, "隔離區", env.dirs)
    assert env.plan(depth=3)["items"] == []


# ---- 路徑衝突 ----


def test_restore_refuses_whole_batch_when_a_path_is_taken(env, capsys):
    write(env.disk / "junk1" / "a", "舊")
    write(env.disk / "junk2" / "a", "舊")
    env.apply()
    write(env.disk / "junk2" / "a", "新")
    before = tree(env.tmp)

    assert env.restore() == 1
    assert tree(env.tmp) == before  # 沒有衝突的 junk1 也不搬，新檔案沒被蓋掉
    assert "junk2" in capsys.readouterr().err


def test_restore_refuses_even_an_empty_dir(env):
    """有些系統的改名會默默取代空資料夾。"""
    write(env.disk / "junk" / "a")
    env.apply()
    (env.disk / "junk").mkdir()
    assert env.restore() == 1
    assert list((env.disk / "junk").iterdir()) == []


def test_child_batch_waits_for_parent_batch(env):
    write(env.disk / "junk" / "sub" / "a", "子")
    write(env.disk / "junk" / "b", "父")
    before = tree(env.disk)
    env.set_rules(pattern="junk/sub")
    env.apply(env.plan(depth=2))
    [child] = env.batch_ids()
    env.set_rules()
    env.apply()
    [parent] = set(env.batch_ids()) - {child}

    with pytest.raises(q.QuarantineError, match=parent):
        env.restore(child)
    assert env.restore(parent) == 0
    assert env.restore(child) == 0
    assert tree(env.disk) == before


# ---- 中途失敗 ----


def failing_rename(monkeypatch, fail_on):
    """第 fail_on 次搬移失敗。os.replace（寫 manifest）不受影響。"""
    real, calls = os.rename, []

    def rename(src, dst):
        calls.append(src)
        if len(calls) == fail_on:
            raise PermissionError(13, "檔案使用中", str(src))
        real(src, dst)

    monkeypatch.setattr(q.os, "rename", rename)


def test_failure_midway_stops_and_can_be_restored(env, monkeypatch, capsys):
    for n in "123":
        write(env.disk / f"junk{n}" / "a", n)
    before = tree(env.disk)
    with monkeypatch.context() as m:
        failing_rename(m, fail_on=2)
        assert env.apply() == 1
    assert sorted(p.name for p in env.disk.iterdir()) == ["junk2", "junk3"]
    [batch] = env.batch_ids()
    assert f"restore {batch}" in capsys.readouterr().err

    q.list_batches(env.dirs)
    out = capsys.readouterr().out
    assert (out.count("[隔離中]"), out.count("[沒有搬]")) == (1, 2)

    assert env.restore() == 0
    assert tree(env.disk) == before


def test_crash_between_move_and_manifest_update_is_recoverable(env, monkeypatch, capsys):
    """搬完、還沒更新 manifest 就中斷：manifest 說沒搬，實際已經在隔離區。"""
    write(env.disk / "junk" / "a")
    before = tree(env.disk)
    real, calls = q._write_manifest, []

    def write_once(batch, manifest):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(28, "磁碟已滿")
        real(batch, manifest)

    with monkeypatch.context() as m:
        m.setattr(q, "_write_manifest", write_once)
        assert env.apply() == 1
    assert not (env.disk / "junk").exists()
    capsys.readouterr()

    q.list_batches(env.dirs)
    assert "[隔離中]" in capsys.readouterr().out
    assert env.restore() == 0
    assert tree(env.disk) == before


def test_restore_failure_midway_can_be_retried(env, monkeypatch):
    for n in "12":
        write(env.disk / f"junk{n}" / "a", n)
    before = tree(env.disk)
    env.apply()
    with monkeypatch.context() as m:
        failing_rename(m, fail_on=2)
        assert env.restore() == 1
    assert [p.name for p in env.disk.iterdir()] == ["junk1"]
    assert env.restore() == 0
    assert tree(env.disk) == before


# ---- 指令與設定檔 ----


def test_commands_end_to_end(env, monkeypatch, capsys):
    write(env.disk / "junk" / "a")
    before = tree(env.disk)
    plan_file = write_plan(env.plan(), env.tmp / "plans")
    monkeypatch.setattr("builtins.input", lambda prompt: "yes")
    base = ["--config", str(env.config)]

    assert q.main([*base, "apply", str(plan_file), "--rules", str(env.rules_path)]) == 0
    assert q.main([*base, "list"]) == 0
    assert q.main([*base, "restore", "nope"]) == 2
    assert q.main([*base, "restore", env.batch_ids()[0]]) == 0
    assert tree(env.disk) == before


@pytest.mark.parametrize("bad", ["not json", "{}", '{"version": 1, "items": [{"action": "delete"}]}'])
def test_bad_plan_file_is_rejected(env, bad):
    p = env.tmp / "bad.json"
    p.write_text(bad, encoding="utf-8")
    assert q.main(["--config", str(env.config), "apply", str(p), "--rules", str(env.rules_path)]) == 2


def test_manifest_pointing_outside_batch_is_rejected(env):
    write(env.disk / "junk" / "a")
    env.apply()
    path = env.qdir / env.batch_ids()[0] / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["items"][0]["stored"] = "items/../../../disk"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(q.QuarantineError):
        env.restore()


def test_default_quarantine_config_loads():
    assert plan_mod.load_quarantine_dirs()


def test_relative_quarantine_dir_is_rejected(tmp_path):
    p = tmp_path / "q.yaml"
    p.write_text('dirs: ["trash"]', encoding="utf-8")
    with pytest.raises(q.QuarantineError):
        plan_mod.load_quarantine_dirs(p)


def test_no_delete_calls_in_package():
    """CLAUDE.md 規定不寫直接刪除的程式路徑。"""
    import ast

    banned = {"remove", "unlink", "rmdir", "removedirs", "rmtree"}
    package = plan_mod.PROJECT_ROOT / "organize_computer"
    for f in package.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute):
                assert node.attr not in banned, f"{f.name}:{node.lineno}"
