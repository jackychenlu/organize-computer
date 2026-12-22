"""依 config/rules.yaml 從最新快照產生清理計畫。只讀磁碟，只寫計畫檔。

設計重點：
- 快照用來找候選，磁碟才是依據：每個候選都重新走訪一次，大小、修改時間與保留清單以當下為準。
- 保留清單優先：候選本身、它的上層或它底下任何東西符合保留清單，就整個不列入。
- 無法確認就不列入：有讀不到的內容、雲端佔位檔、連結或掛載點，都寫進 skipped 並附原因。
- 規則檔有不認得的欄位就停下。打錯的條件若被忽略，規則會比使用者想的更寬。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from organize_computer.scan import (
    _FILE_ATTRIBUTE_OFFLINE,
    _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    _FILE_ATTRIBUTE_RECALL_ON_OPEN,
    DEFAULT_SNAPSHOT_DIR,
    PROJECT_ROOT,
    ROOT_FILES_KEY,
    _is_link,
    _iso,
    _long_path,
    disk_size,
    human,
    is_link_path,
    norm,
    require_python,
    use_utf8_console,
)
from organize_computer.stale import latest_snapshots

DEFAULT_RULES = PROJECT_ROOT / "config" / "rules.yaml"
DEFAULT_QUARANTINE = PROJECT_ROOT / "config" / "quarantine.yaml"
DEFAULT_PLAN_DIR = PROJECT_ROOT / "data" / "plans"

PLAN_VERSION = 1
MB = 1024 * 1024
DAY = 86400

_CLOUD_ATTRS = (
    _FILE_ATTRIBUTE_OFFLINE | _FILE_ATTRIBUTE_RECALL_ON_OPEN | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
_RULE_FIELDS = {"id", "type", "paths", "reason", "extensions", "min_mb", "older_than_days"}


class RulesError(ValueError):
    """規則檔寫錯；訊息直接給使用者看。"""


class QuarantineError(Exception):
    """隔離區不能用；訊息直接給使用者看。"""


# ---- 路徑樣式 ----


def path_key(path: str) -> str:
    """比對用的路徑：Windows 上統一成小寫與 /；其他系統不變。"""
    return os.path.normcase(path).replace(os.sep, "/")


def _ancestors(key: str) -> list[str]:
    """key 本身與它的每一層上層。"""
    out = [key]
    while True:
        head = key.rsplit("/", 1)[0]
        if not head and key != "/":
            head = "/"
        if not head or head == key:
            return out
        out.append(head)
        key = head


def is_within(key: str, parent: str) -> bool:
    return key == parent or key.startswith(parent.rstrip("/") + "/")


def _component_regex(part: str) -> str:
    return "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part)


def _glob_regex(pattern: str) -> str:
    parts = pattern.split("/")
    out = []
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            out.append(".+" if last else "(?:.*/)?")
        else:
            out.append(_component_regex(part) + ("" if last else "/"))
    return "".join(out)


def compile_pattern(pattern: str) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern.strip():
        raise RulesError(f"路徑樣式必須是文字：{pattern!r}")
    text = os.path.expanduser(pattern).replace(os.sep, "/")
    if text != "/":
        text = text.rstrip("/")
    parts = text.split("/")
    if not (text.startswith("/") or parts[0] == "**" or re.fullmatch(r"[A-Za-z]:", parts[0])):
        raise RulesError(f"路徑樣式要以絕對路徑、~ 或 ** 開頭：{pattern}")
    if any(p in (".", "..") for p in parts):
        raise RulesError(f"路徑樣式不能有 . 或 ..：{pattern}")
    if any("**" in p and p != "**" for p in parts):
        raise RulesError(f"** 必須自成一層：{pattern}")

    variants = {os.path.normcase(text).replace(os.sep, "/")}
    # 樣式裡固定的那一段可能經過 junction（例如「文件」被移到 D 槽），指向的實際位置也要算符合
    fixed = parts[: next((i for i, p in enumerate(parts) if "*" in p or "?" in p), len(parts))]
    if len(fixed) > 1:
        real = path_key(os.path.realpath("/".join(fixed)))
        variants.add("/".join([real.rstrip("/"), *(path_key(p) for p in parts[len(fixed) :])]))
    return re.compile("|".join(f"(?:{_glob_regex(v)})" for v in sorted(variants)), re.DOTALL)


# ---- 規則檔 ----


@dataclass(frozen=True)
class Rule:
    id: str
    type: str
    patterns: tuple[re.Pattern[str], ...]
    reason: str
    extensions: frozenset[str] | None = None
    min_bytes: float = 0
    older_than_days: float | None = None

    def matches_path(self, key: str) -> bool:
        if self.extensions is not None and os.path.splitext(key)[1].lower() not in self.extensions:
            return False
        return any(p.fullmatch(key) for p in self.patterns)

    def matches_stats(self, size: int, newest: float, now: float) -> bool:
        if size < self.min_bytes:
            return False
        if self.older_than_days is None:
            return True
        # 沒有任何檔案時間可以判斷，就不當作過期
        return bool(newest) and newest < now - self.older_than_days * DAY


@dataclass(frozen=True)
class Rules:
    keep: tuple[tuple[str, re.Pattern[str]], ...]
    rules: tuple[Rule, ...]

    def kept_by(self, key: str) -> str | None:
        """key 本身是否符合保留清單；回傳符合的樣式。"""
        return next((text for text, p in self.keep if p.fullmatch(key)), None)

    def kept_by_ancestry(self, key: str) -> str | None:
        """key 或它的任何上層是否符合保留清單。"""
        return next((hit for k in _ancestors(key) if (hit := self.kept_by(k))), None)


def _number(value: object, name: str, rule_id: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value >= 0:
        raise RulesError(f"規則 {rule_id} 的 {name} 必須是 0 以上的數字")
    return value


def _strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise RulesError(f"{where} 必須是至少一項的文字清單")
    return value


def _parse_rule(raw: object) -> Rule:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
        raise RulesError("每條規則都要有 id（文字）")
    rid = raw["id"]
    unknown = set(raw) - _RULE_FIELDS
    if unknown:
        raise RulesError(f"規則 {rid} 有不認得的欄位：{sorted(map(str, unknown))}")
    if raw.get("type") not in ("dir", "file"):
        raise RulesError(f"規則 {rid} 的 type 必須是 dir 或 file")
    if not isinstance(raw.get("reason"), str) or not raw["reason"].strip():
        raise RulesError(f"規則 {rid} 要寫 reason")

    extensions = None
    if "extensions" in raw:
        if raw["type"] != "file":
            raise RulesError(f"規則 {rid}：extensions 只能用在 type: file")
        values = _strings(raw["extensions"], f"規則 {rid} 的 extensions")
        if not all(re.fullmatch(r"\.[^./\\]+", v) for v in values):
            raise RulesError(f"規則 {rid} 的副檔名要寫成 .iso 這種格式")
        extensions = frozenset(v.lower() for v in values)

    return Rule(
        id=rid,
        type=raw["type"],
        patterns=tuple(compile_pattern(p) for p in _strings(raw.get("paths"), f"規則 {rid} 的 paths")),
        reason=raw["reason"].strip(),
        extensions=extensions,
        min_bytes=_number(raw.get("min_mb", 0), "min_mb", rid) * MB,
        older_than_days=_number(raw["older_than_days"], "older_than_days", rid)
        if "older_than_days" in raw
        else None,
    )


def load_rules(path: Path = DEFAULT_RULES) -> Rules:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RulesError(f"規則檔不是合法的 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise RulesError("規則檔要有 keep 與 rules 兩段")
    unknown = set(data) - {"keep", "rules"}
    if unknown:
        raise RulesError(f"規則檔有不認得的段落：{sorted(map(str, unknown))}")
    # 少了 keep 多半是漏寫或打錯字，不能當成「沒有要保留的東西」
    if not isinstance(data.get("keep"), list) or not isinstance(data.get("rules"), list):
        raise RulesError("規則檔要有 keep 與 rules 兩段；沒有要保留的東西請寫 keep: []")

    rules = tuple(_parse_rule(r) for r in data["rules"])
    ids = [r.id for r in rules]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise RulesError(f"規則檔有重複的 id：{sorted(dup)}")
    return Rules(keep=tuple((p, compile_pattern(p)) for p in data["keep"]), rules=rules)


def load_quarantine_dirs(path: Path = DEFAULT_QUARANTINE) -> list[str]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    dirs = data.get("dirs") if isinstance(data, dict) else None
    if not isinstance(dirs, list) or not dirs or not all(isinstance(d, str) and d for d in dirs):
        raise QuarantineError("隔離區設定要有 dirs，至少一個路徑")
    for d in dirs:
        if not os.path.isabs(os.path.expanduser(d)):
            raise QuarantineError(f"隔離區要用絕對路徑：{d}")
    return [norm(d) for d in dirs]


def protect(rules: Rules, label: str, paths: list[str]) -> Rules:
    """把這些位置當成保留清單的一部分；paths 是實際路徑，不是樣式。"""
    extra = []
    for p in paths:
        keys = {path_key(norm(p)), path_key(os.path.realpath(p))}
        extra.append((f"{label} {p}", re.compile("|".join(re.escape(k) for k in sorted(keys)))))
    return Rules(keep=(*rules.keep, *extra), rules=rules.rules)


# ---- 檢查磁碟上的現況（只讀） ----


@dataclass
class Found:
    type: str
    bytes: int = 0
    files: int = 0
    newest: float = 0.0


class Blocked(Exception):
    """這個項目不能清理；訊息是原因。"""


def _guard(path: str, key: str) -> None:
    """跟規則怎麼寫無關，一律不能搬的位置。"""
    if os.path.ismount(path):
        raise Blocked("是磁碟或掛載點的根目錄")
    for name, place in (("家目錄", os.path.expanduser("~")), ("本工具", str(PROJECT_ROOT))):
        if any(is_within(path_key(p), key) for p in (norm(place), os.path.realpath(place))):
            raise Blocked(f"包含{name}")


def inspect_path(path: str, rules: Rules) -> Found:
    """走訪 path，回傳現況；碰到保留清單或無法確認的內容就丟 Blocked。"""
    path = norm(path)
    real = os.path.realpath(path)
    try:
        st = os.stat(_long_path(path), follow_symlinks=False)
    except FileNotFoundError:
        raise Blocked("已經不存在") from None
    except OSError as exc:
        raise Blocked(f"讀不到：{exc.strerror or exc}") from exc
    if is_link_path(path):
        raise Blocked("是連結（symlink／junction）")

    for key in {path_key(path), path_key(real)}:
        _guard(path, key)
        if hit := rules.kept_by_ancestry(key):
            raise Blocked(f"在保留清單（{hit}）")

    is_dir = os.path.isdir(_long_path(path))
    found = Found(type="dir" if is_dir else "file")

    def add(file_path: str, file_st: os.stat_result) -> None:
        if getattr(file_st, "st_file_attributes", 0) & _CLOUD_ATTRS:
            raise Blocked(f"含有雲端佔位檔，搬移會影響雲端：{file_path}")
        found.bytes += disk_size(file_path, file_st)
        found.files += 1
        found.newest = max(found.newest, file_st.st_mtime)

    if not is_dir:
        add(path, st)
        return found

    # 堆疊元素：(資料夾路徑, 經過連結解析的同一個資料夾)；底下不跟隨連結，兩者的相對路徑相同
    stack = [(path, real)]
    while stack:
        folder, real_folder = stack.pop()
        try:
            with os.scandir(_long_path(folder)) as it:
                for entry in it:
                    child = os.path.join(folder, entry.name)
                    real_child = os.path.join(real_folder, entry.name)
                    for key in {path_key(child), path_key(real_child)}:
                        if hit := rules.kept_by(key):
                            raise Blocked(f"底下有保留清單的項目（{hit}）：{child}")
                    if _is_link(entry):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if os.path.ismount(_long_path(child)):
                            raise Blocked(f"底下有掛載點：{child}")
                        stack.append((child, real_child))
                    else:
                        add(child, entry.stat(follow_symlinks=False))
        except OSError as exc:
            raise Blocked(f"有讀不到的內容，無法確認：{folder}（{exc.strerror or exc}）") from exc
    return found


# ---- 計畫 ----


def _candidates(snap: dict):
    """快照裡的每個資料夾與大檔案：(type, 路徑, 大小, 最新修改時間)。檔案的修改時間快照沒記，給 None。"""
    for r in snap["roots"]:
        for key, b in r.get("buckets", {}).items():
            if key != ROOT_FILES_KEY and b.get("newest"):
                newest = datetime.fromisoformat(b["newest"]).timestamp()
                yield "dir", os.path.join(r["root"], *key.split("/")), b["bytes"], newest
        for f in r.get("largest_files", []):
            yield "file", f["path"], f["bytes"], None


def build_plans(snapshots: list[dict], rules: Rules, now: float | None = None) -> list[dict]:
    """每份快照產生一份計畫。上層資料夾已列入時，底下的項目不重複列（跨區也一樣）。"""
    now = time.time() if now is None else now
    plans = []
    matched = []  # (路徑層數, 計畫, 路徑, 比對用路徑, 候選類型, 規則)
    seen: set[str] = set()
    zone_rules: dict[int, Rules] = {}
    for snap in snapshots:
        plan = {
            "version": PLAN_VERSION,
            "zone": snap["zone"],
            "name": snap.get("name", snap["zone"]),
            "scanned_at": snap.get("scanned_at"),
            "created_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "items": [],
            "skipped": [],
        }
        plans.append(plan)
        zone_rules[id(plan)] = protect(rules, "掃描時排除的", snap.get("exclude", []))
        for kind, path, size, newest in _candidates(snap):
            key = path_key(path)
            if key in seen:
                continue
            hits = [
                rule
                for rule in rules.rules
                if rule.type == kind
                and rule.matches_path(key)
                and (newest is None or rule.matches_stats(size, newest, now))
            ]
            if hits:
                seen.add(key)
                matched.append((key.count("/"), plan, path, key, kind, hits))

    # 由上層往下處理，才知道上層是不是真的列入了
    matched.sort(key=lambda m: (m[0], m[3]))
    planned: set[str] = set()
    for _, plan, path, key, kind, hits in matched:
        if any(a in planned for a in _ancestors(key)[1:]):
            continue
        try:
            found = inspect_path(path, zone_rules[id(plan)])
            if found.type != kind:
                raise Blocked("類型跟快照不同")
            rule = next((r for r in hits if r.matches_stats(found.bytes, found.newest, now)), None)
            if rule is None:
                # 快照沒有檔案的修改時間，檔案到這裡才知道夠不夠舊；不夠舊只是沒命中，不用回報
                if kind == "file":
                    continue
                raise Blocked("掃描後有變動，已不符合規則")
        except Blocked as exc:
            plan["skipped"].append({"path": path, "rule": hits[0].id, "reason": str(exc)})
            continue
        planned.add(key)
        plan["items"].append(
            {
                "action": "quarantine",
                "type": kind,
                "path": path,
                "bytes": found.bytes,
                "files": found.files,
                "newest": _iso(found.newest),
                "rule": rule.id,
                "reason": rule.reason,
            }
        )
    for plan in plans:
        plan["items"].sort(key=lambda i: -i["bytes"])
    return plans


def write_plan(plan: dict, out_dir: Path) -> Path:
    """寫入計畫；同一秒重跑也不蓋掉舊計畫。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(plan, ensure_ascii=False, indent=1)
    stem = f"{plan['zone']}_{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while True:
        out = out_dir / (f"{stem}.json" if n == 1 else f"{stem}-{n}.json")
        try:
            # 不成對的 surrogate 寫成跳脫，做法與 write_snapshot 相同
            with open(out, "x", encoding="utf-8", errors="backslashreplace") as f:
                f.write(text)
            return out
        except FileExistsError:
            n += 1


def print_summary(plan: dict) -> None:
    items = plan["items"]
    print(f"\n=== {plan['zone']}：{plan['name']} ===")
    print(f"{len(items)} 項，搬走後這些位置會少 {human(sum(i['bytes'] for i in items))}")
    groups: dict[str, list[dict]] = {}
    for i in items:
        groups.setdefault(i["rule"], []).append(i)
    for rule, members in groups.items():
        print(f"\n  [{rule}] {members[0]['reason']}：{len(members)} 項，{human(sum(i['bytes'] for i in members))}")
        for i in members:
            newest = f"最後修改 {i['newest'][:10]}" if i["newest"] else "沒有檔案"
            print(f"  {human(i['bytes']):>8}  {newest}  {i['path']}")
    if plan["skipped"]:
        print(f"\n  符合規則但不列入：{len(plan['skipped'])} 項")
        for s in plan["skipped"]:
            print(f"    {s['path']}\n      {s['reason']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="依規則從最新快照產生清理計畫（不動檔案）")
    ap.add_argument("zones", nargs="*", help="要產生計畫的區 id；不給就用所有有快照的區")
    ap.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    ap.add_argument("--quarantine", type=Path, default=DEFAULT_QUARANTINE, help="隔離區設定檔")
    ap.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_PLAN_DIR)
    args = ap.parse_args(argv)

    require_python()
    use_utf8_console()

    try:
        rules = protect(load_rules(args.rules), "隔離區", load_quarantine_dirs(args.quarantine))
    except (RulesError, QuarantineError, yaml.YAMLError, OSError) as exc:
        print(f"設定檔有問題，沒有產生計畫：{exc}", file=sys.stderr)
        return 2

    snaps = [json.loads(p.read_text(encoding="utf-8")) for p in latest_snapshots(args.snapshots)]
    missing = set(args.zones) - {s["zone"] for s in snaps}
    if missing:
        print(f"沒有這些區的快照，請先執行 scan：{sorted(missing)}", file=sys.stderr)
        return 2
    if args.zones:
        snaps = [s for s in snaps if s["zone"] in args.zones]
    if not snaps:
        print("沒有快照，請先執行 scan", file=sys.stderr)
        return 2

    for snap in snaps:
        buckets = [b for r in snap["roots"] for b in r.get("buckets", {}).values()]
        if buckets and not any("newest" in b for b in buckets):
            print(f"[注意] {snap['zone']} 是舊格式快照（沒有修改時間），資料夾不會列入，請重掃這一區", file=sys.stderr)

    for plan in build_plans(snaps, rules):
        print_summary(plan)
        print(f"\n計畫：{write_plan(plan, args.out)}")
    print("\n以上只是計畫，沒有動任何檔案。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
