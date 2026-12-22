"""把計畫裡的項目搬到隔離區，之後可以完整還原。這裡沒有任何刪除檔案的程式路徑。

設計重點：
- apply 與 restore 都先逐項檢查並列出，輸入 yes 才搬；檢查不過的項目不搬。
- 只用同一個磁碟內的改名（os.rename），不跨磁碟複製，所以每一項不是整個搬完就是完全沒搬。
- 搬之前先把整批寫進 manifest.json（含每項的目的地）。中途失敗或當機時，
  以「隔離區裡有沒有那一項」判斷搬了沒，不靠 manifest 的狀態欄位，兩者不會兜不起來。
- 任何一項失敗就停下，已搬的留在隔離區，可用 restore 還原。
- 還原時只要有一項的原路徑已經有東西，就整批不還原，不覆蓋。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import yaml

from organize_computer.plan import (
    DEFAULT_QUARANTINE,
    DEFAULT_RULES,
    PLAN_VERSION,
    Blocked,
    QuarantineError,
    Rules,
    RulesError,
    inspect_path,
    is_within,
    load_quarantine_dirs,
    load_rules,
    path_key,
)
from organize_computer.scan import _iso, _long_path, human, require_python, use_utf8_console

MANIFEST = "manifest.json"
MANIFEST_VERSION = 1


def exists(path: str) -> bool:
    return os.path.lexists(_long_path(path))


def _device(path: str) -> int | None:
    """path 所在的磁碟；還不存在時看最近的上層，整個磁碟都不在（例如外接碟沒插）回 None。"""
    while not os.path.exists(_long_path(path)):
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
    return os.stat(_long_path(path)).st_dev


# ---- manifest ----


def _write_manifest(batch: Path, manifest: dict) -> None:
    """先寫暫存檔再換上，寫到一半當機也不會留下壞掉的 manifest。"""
    tmp = batch / (MANIFEST + ".tmp")
    with open(_long_path(str(tmp)), "w", encoding="utf-8", errors="backslashreplace") as f:
        f.write(json.dumps(manifest, ensure_ascii=False, indent=1))
        f.flush()
        os.fsync(f.fileno())
    os.replace(_long_path(str(tmp)), _long_path(str(batch / MANIFEST)))


def _stored_path(batch: Path, item: dict) -> str:
    """項目在隔離區裡的位置；manifest 被改過而指到這一批外面時停下。"""
    path = os.path.normpath(os.path.join(batch, item["stored"]))
    if os.path.isabs(item["stored"]) or not is_within(path_key(path), path_key(str(batch / "items"))):
        raise QuarantineError(f"manifest 的位置不在這一批裡面：{batch / MANIFEST}")
    return path


def _read_manifest(batch: Path) -> dict:
    try:
        data = json.loads((batch / MANIFEST).read_text(encoding="utf-8"))
        if data["version"] != MANIFEST_VERSION:
            raise QuarantineError(f"不支援的 manifest 版本：{batch / MANIFEST}")
        for item in data["items"]:
            if not os.path.isabs(item["path"]):
                raise QuarantineError(f"manifest 的原路徑不是絕對路徑：{batch / MANIFEST}")
            _stored_path(batch, item)
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QuarantineError(f"讀不到 manifest：{batch / MANIFEST}（{exc}）") from exc


def _batches(dirs: list[str], batch_id: str | None = None) -> list[Path]:
    """隔離區裡的每一批；同一次 apply 跨多個磁碟時，各磁碟有同名的一批。"""
    out = []
    for d in dirs:
        try:
            names = sorted(os.listdir(d))
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"[注意] 讀不到隔離區 {d}：{exc.strerror or exc}", file=sys.stderr)
            continue
        out += [Path(d) / n for n in names if batch_id in (None, n) and (Path(d) / n / MANIFEST).is_file()]
    return out


# ---- apply ----


def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
        if plan["version"] != PLAN_VERSION:
            raise QuarantineError(f"不支援的計畫版本：{plan['version']}")
        for i in plan["items"]:
            if i["action"] != "quarantine":
                raise QuarantineError(f"計畫有不支援的動作：{i['action']}")
            if not os.path.isabs(i["path"]):
                raise QuarantineError(f"計畫的路徑不是絕對路徑：{i['path']}")
            i["type"], i["bytes"], i["files"], i["newest"], i["rule"], i["reason"]  # 缺欄位就當成壞掉的計畫
        return plan
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QuarantineError(f"讀不到計畫檔：{path}（{exc!r}）") from exc


def _check_item(item: dict, rules: Rules, dirs: list[str]) -> str:
    """確認項目跟計畫當時一樣、而且可以搬；回傳要用的隔離區。"""
    path = os.path.abspath(item["path"])
    for key in {path_key(path), path_key(os.path.realpath(path))}:
        for d in dirs:
            for q in {path_key(d), path_key(os.path.realpath(d))}:
                if is_within(key, q) or is_within(q, key):
                    raise Blocked("跟隔離區重疊")
    found = inspect_path(path, rules)
    if (found.type, found.bytes, found.files, _iso(found.newest)) != (
        item["type"],
        item["bytes"],
        item["files"],
        item["newest"],
    ):
        raise Blocked("產生計畫後有變動，請重新產生計畫")
    device = os.stat(_long_path(path)).st_dev
    for d in dirs:
        if _device(d) == device:
            return d
    raise Blocked("這個磁碟沒有設定隔離區")


def _confirm(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def _new_batch_id(dirs: list[str]) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 1
    while True:
        batch_id = stamp if n == 1 else f"{stamp}-{n}"
        if not any(exists(os.path.join(d, batch_id)) for d in dirs):
            return batch_id
        n += 1


def apply_plan(plan: dict, plan_path: Path, rules: Rules, dirs: list[str], confirm=_confirm) -> int:
    ready: list[tuple[dict, str]] = []
    blocked = 0
    seen: set[str] = set()
    for item in plan["items"]:
        key = path_key(os.path.abspath(item["path"]))
        try:
            if any(is_within(key, s) or is_within(s, key) for s in seen):
                raise Blocked("跟計畫裡的另一項重疊")
            target = _check_item(item, rules, dirs)
        except Blocked as exc:
            blocked += 1
            print(f"[不搬] {item['path']}\n       {exc}")
            continue
        seen.add(key)
        ready.append((item, target))

    if not ready:
        print("沒有可以搬的項目，沒有動任何檔案。")
        return 1 if blocked else 0

    print(f"\n要搬到隔離區的項目（{len(ready)} 項，{human(sum(i['bytes'] for i, _ in ready))}）：")
    for item, target in ready:
        print(f"  {human(item['bytes']):>8}  {item['path']}\n            [{item['rule']}] {item['reason']}，搬到 {target}")
    if not confirm("\n輸入 yes 開始搬移，其他輸入取消："):
        print("已取消，沒有動任何檔案。")
        return 1

    batch_id = _new_batch_id(dirs)
    by_dir: dict[str, list[dict]] = {}
    for item, target in ready:
        by_dir.setdefault(target, []).append(item)

    # 每個磁碟的 manifest 都寫好才開始搬
    batches: list[tuple[Path, dict]] = []

    def count_moved() -> int:
        return sum(exists(_stored_path(b, i)) for b, m in batches for i in m["items"])

    try:
        for target, items in by_dir.items():
            batch = Path(target) / batch_id
            manifest = {
                "version": MANIFEST_VERSION,
                "id": batch_id,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "plan": str(Path(plan_path).resolve()),
                "zone": plan.get("zone"),
                "items": [
                    {
                        "path": os.path.abspath(item["path"]),  # 保留大小寫，還原時檔名才會一樣
                        "stored": f"items/{n:04d}/{os.path.basename(os.path.abspath(item['path']))}",
                        "type": item["type"],
                        "bytes": item["bytes"],
                        "files": item["files"],
                        "newest": item["newest"],
                        "rule": item["rule"],
                        "reason": item["reason"],
                        "moved_at": None,
                        "restored_at": None,
                    }
                    for n, item in enumerate(items, 1)
                ],
            }
            os.makedirs(_long_path(str(batch)))
            for item in manifest["items"]:
                os.makedirs(_long_path(os.path.dirname(_stored_path(batch, item))))
            _write_manifest(batch, manifest)
            batches.append((batch, manifest))

        for batch, manifest in batches:
            for item in manifest["items"]:
                # 使用者看清單的時候檔案可能又變了，搬之前再確認一次
                _check_item(item, rules, dirs)
                os.rename(_long_path(item["path"]), _long_path(_stored_path(batch, item)))
                item["moved_at"] = datetime.now().isoformat(timespec="seconds")
                _write_manifest(batch, manifest)
    except (OSError, Blocked, KeyboardInterrupt) as exc:
        moved = count_moved()
        print(f"\n搬移中斷，已停下：{exc!r}", file=sys.stderr)
        print(f"已搬 {moved} 項，其餘留在原處。", file=sys.stderr)
        if moved:
            print(f"要搬回去請執行：python -m organize_computer.quarantine restore {batch_id}", file=sys.stderr)
        return 1

    print(f"\n已搬 {count_moved()} 項到隔離區，批次 {batch_id}")
    print(f"還原：python -m organize_computer.quarantine restore {batch_id}")
    print("檔案還在同一個磁碟上，空間要等你自己刪除隔離區裡的這一批才會釋放。")
    return 0


# ---- list ----


def _state(batch: Path, item: dict) -> str:
    if exists(_stored_path(batch, item)):
        return "隔離中"
    if item["restored_at"]:
        return "已還原"
    if item["moved_at"] is None:
        return "沒有搬"
    return "已還原" if exists(item["path"]) else "不在隔離區"


def list_batches(dirs: list[str]) -> int:
    batches = _batches(dirs)
    if not batches:
        print("隔離區是空的。")
        return 0
    status = 0
    for batch in batches:
        try:
            manifest = _read_manifest(batch)
        except QuarantineError as exc:
            print(f"\n{batch}\n  {exc}", file=sys.stderr)
            status = 1
            continue
        states = [(item, _state(batch, item)) for item in manifest["items"]]
        size = sum(item["bytes"] for item, state in states if state == "隔離中")
        print(f"\n{manifest['id']}（{batch.parent}）隔離中 {human(size)}")
        for item, state in states:
            print(f"  [{state}] {human(item['bytes']):>8}  {item['path']}")
    return status


# ---- restore ----


def restore(batch_id: str, dirs: list[str], confirm=_confirm) -> int:
    batches = [(b, _read_manifest(b)) for b in _batches(dirs, batch_id)]
    if not batches:
        raise QuarantineError(f"隔離區沒有這一批：{batch_id}")
    todo = [
        (batch, manifest, item)
        for batch, manifest in batches
        for item in manifest["items"]
        if exists(_stored_path(batch, item))
    ]
    if not todo:
        print("這一批沒有還在隔離區的項目。")
        return 0

    conflicts = [item["path"] for _, _, item in todo if exists(item["path"])]
    if conflicts:
        print("這些原路徑已經有東西，沒有還原任何項目。請先移開再重試：", file=sys.stderr)
        for path in conflicts:
            print(f"  {path}", file=sys.stderr)
        return 1

    # 上層資料夾在另一批時要先還原那一批，否則這裡重建的空資料夾會擋住它
    for other in _batches(dirs):
        if other.name == batch_id:
            continue
        try:
            other_items = _read_manifest(other)["items"]
        except QuarantineError as exc:
            # 別批的 manifest 壞掉不該擋住這一批
            print(f"[注意] {exc}", file=sys.stderr)
            continue
        for parent in other_items:
            if exists(_stored_path(other, parent)) and any(
                is_within(path_key(item["path"]), path_key(parent["path"])) for _, _, item in todo
            ):
                raise QuarantineError(f"上層資料夾 {parent['path']} 在批次 {other.name}，請先還原那一批")

    print(f"要還原的項目（{len(todo)} 項，{human(sum(i['bytes'] for _, _, i in todo))}）：")
    for _, _, item in todo:
        print(f"  {human(item['bytes']):>8}  {item['path']}")
    if not confirm("\n輸入 yes 開始還原，其他輸入取消："):
        print("已取消，沒有動任何檔案。")
        return 1

    try:
        for batch, manifest, item in todo:
            os.makedirs(_long_path(os.path.dirname(item["path"])), exist_ok=True)
            # 有些系統的改名會直接覆蓋同名檔案，搬之前再看一次
            if exists(item["path"]):
                raise FileExistsError(17, "原路徑已經有東西", item["path"])
            os.rename(_long_path(_stored_path(batch, item)), _long_path(item["path"]))
            item["restored_at"] = datetime.now().isoformat(timespec="seconds")
            _write_manifest(batch, manifest)
    except (OSError, KeyboardInterrupt) as exc:
        done = sum(not exists(_stored_path(batch, item)) for batch, _, item in todo)
        print(f"\n還原中斷，已停下：{exc!r}", file=sys.stderr)
        print(f"已還原 {done} 項，其餘還在隔離區，排除問題後可以再執行一次。", file=sys.stderr)
        return 1
    print(f"\n已還原 {len(todo)} 項。")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把計畫裡的項目搬到隔離區，或還原")
    ap.add_argument("--config", type=Path, default=DEFAULT_QUARANTINE, help="隔離區設定檔")
    sub = ap.add_subparsers(dest="command", required=True)
    p_apply = sub.add_parser("apply", help="逐項列出計畫，輸入 yes 後搬到隔離區")
    p_apply.add_argument("plan", type=Path)
    p_apply.add_argument("--rules", type=Path, default=DEFAULT_RULES, help="用來再檢查一次保留清單")
    sub.add_parser("list", help="列出隔離區的每一批")
    p_restore = sub.add_parser("restore", help="輸入 yes 後把一批搬回原位")
    p_restore.add_argument("id")
    args = ap.parse_args(argv)

    require_python()
    use_utf8_console()

    try:
        dirs = load_quarantine_dirs(args.config)
        if args.command == "apply":
            return apply_plan(load_plan(args.plan), args.plan, load_rules(args.rules), dirs)
        if args.command == "list":
            return list_batches(dirs)
        return restore(args.id, dirs)
    except (QuarantineError, RulesError, yaml.YAMLError, OSError) as exc:
        print(f"沒有動任何檔案：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
