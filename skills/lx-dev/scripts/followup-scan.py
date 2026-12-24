#!/usr/bin/env python3
"""LX-DEV S6 遗留项台账巡检（follow-up ledger scanner）。

仅依赖 Python 3 标准库，可在任意项目 / agent 工具 / CI 中运行。

用法：
  python3 followup-scan.py [台账路径 ...] [--due-days 7] [--today YYYY-MM-DD] [--json]

台账发现顺序：
  1. 命令行位置参数（可多个文件/目录）；
  2. 环境变量 LX_DEV_FOLLOWUPS（多个路径用 os.pathsep 分隔，Unix 为 `:`，Windows 为 `;`）；
  3. 默认候选：docs/follow-ups.md、docs/follow-ups.json、FOLLOWUPS.md、follow-ups.md、
     .lx-dev/follow-ups.md、.lx-dev/follow-ups.json（在 cwd 下探测）。

支持的台账格式（按扩展名自动识别，.md/.markdown 与 .json）：
  - Markdown 表格：需包含 ID 与状态列；列名中英文均可，自动识别别名：
    ID/编号/Key · 标题/Title/事项 · 优先级/Priority · 类型/Type · 状态/Status ·
    到期日/Due/Deadline · 来源/Source · 验收标准/触发条件/Acceptance/Trigger ·
    负责人/Owner/Assignee · 创建日/Created · 复核日/Review
  - JSON：顶层数组，或 {"items":[...]} / {"followups":[...]}；对象字段名大小写不敏感，
    支持 id/title/priority/type/status/due/dueDate/owner/source/acceptance/created/reviewed。
    也可用 {"closed": true} 显式标记已关闭。

状态判定：
  - 已关闭（不计 OPEN）：DONE / ACCEPTED / CLOSED / RESOLVED / WONTFIX / CANCELLED /
    已完成 / 已关闭 / 已备案 / 备案 / 已接受 / 已取消
  - 其余（含 OPEN / DOING / 待处理 / 进行中 / 空）视为 OPEN
  - ACCEPTED 表示「已备案接受风险」，视为已收口但应保留复核日；脚本不再告警。

到期日：支持 YYYY-MM-DD（也接受 YYYY/M/D、带时间后缀）；写 `—` / `-` / 空视为无硬期限。

退出码：
  0 = 正常（无超期且无到期窗口内项；或未找到台账）
  1 = 无超期，但有 due-days（默认 7）天内到期项
  2 = 存在超期项（本轮必须处置）
  3 = 参数/台账文件缺失/解析错误
"""

import argparse
import datetime as dt
import json
import os
import re
import sys

CLOSED_STATUSES = {
    "DONE", "ACCEPTED", "CLOSED", "RESOLVED", "WONTFIX", "CANCELLED", "CANCELED",
    "已完成", "已关闭", "已备案", "备案", "已接受", "已取消", "不处理",
}

DEFAULT_CANDIDATES = [
    "docs/follow-ups.md",
    "docs/follow-ups.json",
    "FOLLOWUPS.md",
    "follow-ups.md",
    ".lx-dev/follow-ups.md",
    ".lx-dev/follow-ups.json",
]

DATE_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})")


def norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


def parse_date(raw):
    if raw is None:
        return None
    m = DATE_RE.search(str(raw))
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def split_md_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def header_index(header):
    """返回标准化列索引映射；只要求 ID 与状态存在。"""
    aliases = {
        "id": ("id", "编号", "key", "序号"),
        "title": ("标题", "title", "事项", "summary", "任务", "name"),
        "priority": ("优先级", "priority", "prio", "级别"),
        "type": ("类型", "type", "category", "类别"),
        "status": ("状态", "status", "state"),
        "due": ("到期", "due", "deadline", "截止"),
        "source": ("来源", "source", "origin", "出处"),
        "acceptance": ("验收", "触发", "acceptance", "trigger", "done", "完成标准"),
        "owner": ("负责人", "owner", "assignee", "责任"),
        "created": ("创建", "created"),
        "review": ("复核", "review"),
    }
    idx = {}
    norm_headers = [norm(h) for h in header]
    for key, names in aliases.items():
        for j, h in enumerate(norm_headers):
            if any(norm(n) in h for n in names):
                idx[key] = j
                break
    return idx


def parse_markdown(text, path):
    items = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "|" not in line:
            i += 1
            continue
        header = split_md_row(line)
        idx = header_index(header)
        # 至少要有 ID 与状态列；跳过非台账表格
        if "id" not in idx or "status" not in idx:
            i += 1
            continue
        i += 1
        # 跳过表头分隔行（|---|---|）以及可能存在的多行表头？
        while i < len(lines) and re.match(r"^\s*\|?[\s:|\-]+\|?\s*$", lines[i]):
            i += 1
        while i < len(lines) and "|" in lines[i]:
            cells = split_md_row(lines[i])
            if len(cells) < len(header):
                cells += [""] * (len(header) - len(cells))

            def cell(key):
                j = idx.get(key)
                return cells[j] if j is not None and j < len(cells) else ""

            item_id = cell("id")
            if not item_id or norm(item_id) in ("id", "编号"):
                i += 1
                continue
            status_raw = cell("status") or "OPEN"
            status = status_raw.strip().upper()
            items.append({
                "id": item_id,
                "title": cell("title"),
                "priority": cell("priority"),
                "type": cell("type"),
                "status": status,
                "closed": status in CLOSED_STATUSES,
                "due": parse_date(cell("due")),
                "due_raw": cell("due"),
                "owner": cell("owner"),
                "source": cell("source"),
                "acceptance": cell("acceptance"),
                "file": path,
                "line": i + 1,
            })
            i += 1
        continue
    return items


def parse_json_ledger(data, path):
    if isinstance(data, dict):
        raw_items = data.get("items") or data.get("followups") or data.get("followUps") or []
    elif isinstance(data, list):
        raw_items = data
    else:
        raise ValueError("JSON 顶层必须是数组或包含 items 的对象")
    items = []
    for k, obj in enumerate(raw_items):
        if not isinstance(obj, dict):
            raise ValueError(f"第 {k + 1} 项不是对象")
        low = {str(key).lower(): val for key, val in obj.items()}
        item_id = low.get("id") or low.get("编号") or low.get("key")
        if not item_id:
            raise ValueError(f"第 {k + 1} 项缺少 id")
        status = str(low.get("status") or low.get("状态") or "OPEN").strip().upper()
        closed = low.get("closed")
        if closed is not None:
            is_closed = bool(closed)
        else:
            is_closed = status in CLOSED_STATUSES
        due_raw = low.get("due") or low.get("duedate") or low.get("到期日") or ""
        items.append({
            "id": str(item_id),
            "title": str(low.get("title") or low.get("标题") or ""),
            "priority": str(low.get("priority") or low.get("优先级") or ""),
            "type": str(low.get("type") or low.get("类型") or ""),
            "status": status,
            "closed": is_closed,
            "due": parse_date(due_raw),
            "due_raw": str(due_raw),
            "owner": str(low.get("owner") or low.get("assignee") or low.get("负责人") or ""),
            "source": str(low.get("source") or low.get("来源") or ""),
            "acceptance": str(low.get("acceptance") or low.get("验收标准") or ""),
            "file": path,
            "line": None,
        })
    return items


def parse_file(path):
    ext = os.path.splitext(path)[1].lower()
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if ext == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"JSON 解析失败: {e}") from e
        return parse_json_ledger(data, path)
    if ext in (".md", ".markdown", ".txt", ""):
        return parse_markdown(text, path)
    raise ValueError(f"不支持的台账格式: {path}（支持 .md/.markdown/.json）")


def expand_paths(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for name in sorted(os.listdir(p)):
                if name.lower().endswith((".md", ".markdown", ".json")):
                    out.append(os.path.join(p, name))
        else:
            out.append(p)
    return out


def discover(explicit):
    if explicit:
        return expand_paths(explicit), True
    env = os.environ.get("LX_DEV_FOLLOWUPS", "").strip()
    if env:
        parts = [x.strip() for x in env.split(os.pathsep) if x.strip()]
        return expand_paths(parts), True
    found = [p for p in DEFAULT_CANDIDATES if os.path.isfile(p)]
    return found, False


def main():
    ap = argparse.ArgumentParser(description="LX-DEV S6 遗留项台账巡检")
    ap.add_argument("paths", nargs="*", help="台账路径（.md/.json，或目录）；缺省按 LX_DEV_FOLLOWUPS / 默认候选探测")
    ap.add_argument("--due-days", type=int, default=7, help="到期提醒窗口天数（默认 7）")
    ap.add_argument("--today", help="覆盖今天日期 YYYY-MM-DD（复现/测试用）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    if args.due_days < 0:
        print("followup-scan: --due-days 不能为负数", file=sys.stderr)
        return 3
    if args.today:
        try:
            today = dt.date.fromisoformat(args.today)
        except ValueError:
            print(f"followup-scan: --today 非法（需要 YYYY-MM-DD）: {args.today}", file=sys.stderr)
            return 3
    else:
        today = dt.date.today()

    paths, explicit = discover(args.paths)
    if not paths:
        if explicit:
            print("followup-scan: 指定的台账路径为空", file=sys.stderr)
            return 3
        print("followup-scan: 未找到台账（docs/follow-ups.md / FOLLOWUPS.md 等）；无遗留台账视为 0 项。")
        return 0

    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        print(f"followup-scan: 台账不存在: {', '.join(missing)}", file=sys.stderr)
        return 3

    all_items = []
    for p in paths:
        try:
            all_items.extend(parse_file(p))
        except (OSError, ValueError) as e:
            print(f"followup-scan: 解析台账失败 {p}: {e}", file=sys.stderr)
            return 3

    open_items = [x for x in all_items if not x["closed"]]
    overdue, due_soon, no_due = [], [], []
    for it in open_items:
        if not it["due"]:
            no_due.append(it)
            continue
        delta = (dt.date.fromisoformat(it["due"]) - today).days
        it["days_left"] = delta
        if delta < 0:
            overdue.append(it)
        elif delta <= args.due_days:
            due_soon.append(it)
    overdue.sort(key=lambda x: x["due"])
    due_soon.sort(key=lambda x: x["due"])

    if args.json:
        print(json.dumps({
            "today": today.isoformat(),
            "dueDays": args.due_days,
            "files": paths,
            "total": len(all_items),
            "open": len(open_items),
            "overdue": overdue,
            "dueSoon": due_soon,
            "noDue": no_due,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"followup-scan  today={today.isoformat()}  due-days={args.due_days}")
        print(f"台账: {', '.join(paths)}")
        print(f"OPEN: {len(open_items)} | {args.due_days}天内到期: {len(due_soon)} | 超期: {len(overdue)} | 无截止日: {len(no_due)}")
        if overdue:
            print(f"\n[超期项] 本轮必须处置（修复 / 重排日期并写理由 / 转 ACCEPTED 备案）：")
            for it in overdue:
                loc = f" ({it['file']}:{it['line']})" if it.get("line") else f" ({it['file']})"
                print(f"  - [{it['id']}] {it['priority']} {it['title']} 到期={it['due']} 超期={-it['days_left']}天 负责人={it['owner']}{loc}")
        if due_soon:
            print(f"\n[{args.due_days}天内到期]：")
            for it in due_soon:
                loc = f" ({it['file']}:{it['line']})" if it.get("line") else f" ({it['file']})"
                print(f"  - [{it['id']}] {it['priority']} {it['title']} 到期={it['due']} 剩余={it['days_left']}天 负责人={it['owner']}{loc}")
        if no_due:
            print("\n[无截止日（建议补到期日或触发条件）]：")
            for it in no_due:
                print(f"  - [{it['id']}] {it['priority']} {it['title']}")

    if overdue:
        return 2
    if due_soon:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
