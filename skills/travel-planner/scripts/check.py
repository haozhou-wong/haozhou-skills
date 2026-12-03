# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""检查旅行档案的结构，报出“未核实”和“待确认”所在的行。用法见 --help。"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys
from decimal import Decimal, InvalidOperation

SECTIONS = ["出行需求", "行程总览", "行前准备", "每日行程", "预算明细", "数据来源", "修改记录"]
REVIEW = "行后复盘"
TRIP = re.compile(r"- 出行日期：(\d{4}-\d{2}-\d{2}) 至 (\d{4}-\d{2}-\d{2})")
WEEKDAYS = "一二三四五六日"
QUERIED = re.compile(r"(\d{2}-\d{2})( \d{2}:\d{2})? 重?查")
TOTAL = re.compile(r"总计 (\d[\d,]*(?:\.\d+)?) 元")
# 模板和草稿里常见的占位写法，<目的地> 这类尖括号里只有汉字的也算
PLACEHOLDER = re.compile(r"TODO|TBD|XXX|待填|待补|\{\{|【[^】]*】|<[\u4e00-\u9fff]+>")


class Dossier:
    """旅行档案按二级标题分节。行号从 1 数起。"""

    def __init__(self, text: str):
        self.lines = text.splitlines()
        self.headings = []  # [(行号, 二级标题)]
        self.sections = {}  # 二级标题 → [(行号, 行)]，同名的节合在一起
        current = None
        for number, line in enumerate(self.lines, 1):
            if line.startswith("## "):
                current = line[3:].strip()
                self.headings.append((number, current))
                self.sections.setdefault(current, [])
            elif current:
                self.sections[current].append((number, line))

    def days(self) -> list[tuple[int, str]]:
        """每日行程里每一天的三级标题。"""
        return [(number, line) for number, line in self.sections.get("每日行程", []) if line.startswith("### ")]


def check_sections(doc: Dossier) -> list[str]:
    names = [name for _, name in doc.headings]
    if names in (SECTIONS, SECTIONS + [REVIEW]):
        return []
    return [f"二级标题应依次为 {'、'.join(SECTIONS)}，行后复盘时在最后加“{REVIEW}”。现在是 {'、'.join(names) or '无'}"]


def trip_days(doc: Dossier) -> list[dt.date] | None:
    """出行日期一行里的每一天。没有这一行、日期解析不了或结束早于开始时为 None。"""
    for _, line in doc.sections.get("出行需求", []):
        match = TRIP.match(line)
        if match:
            try:
                start, end = (dt.date.fromisoformat(text) for text in match.groups())
            except ValueError:
                return None
            return [start + dt.timedelta(n) for n in range((end - start).days + 1)] or None
    return None


def label(day: dt.date) -> str:
    return f"{day:%m-%d} 周{WEEKDAYS[day.weekday()]}"


def check_dates(doc: Dossier) -> list[str]:
    days = trip_days(doc)
    if days is None:
        return ["出行需求里应有一行“- 出行日期：2026-12-19 至 2026-12-21，3 天 2 晚”，日期能解析，结束不早于开始"]
    headings = doc.days()
    fails = []
    for n, (number, line) in enumerate(headings):
        if n >= len(days):
            fails.append(f"第 {number} 行：出行日期只有 {len(days)} 天，每日行程多出了这一天")
            continue
        want = f"### 第 {n + 1} 天 · {label(days[n])} · "
        if not (line.startswith(want) and line[len(want) :].strip()):
            fails.append(f"第 {number} 行：按出行日期，这一天的标题应为“{want}<城市>”")
    for n in range(len(headings), len(days)):
        fails.append(f"每日行程缺少第 {n + 1} 天（{label(days[n])}）")
    return fails


def check_day_labels(doc: Dossier) -> list[str]:
    lines = doc.sections.get("每日行程", [])
    headings = [number for number, _ in doc.days()]
    fails = []
    for start, end in zip(headings, headings[1:] + [float("inf")]):
        body = [line for number, line in lines if start < number < end]
        for label in ("**天气**：", "**住宿**："):
            if not any(line.startswith(label) for line in body):
                fails.append(f"第 {start} 行：这一天缺少“{label}”一行")
    return fails


def queried(line: str) -> bool:
    """这一行有能解析的查询日期。"""
    for match in QUERIED.finditer(line):
        try:
            dt.datetime.strptime(f"2000-{match[1]}{match[2] or ' 00:00'}", "%Y-%m-%d %H:%M")  # 2000 年是闰年，02-29 也算
            return True
        except ValueError:
            pass
    return False


def check_sources(doc: Dossier) -> list[str]:
    return [
        f"第 {number} 行：数据来源缺少查询日期，写成“12-01 查”，行程中重查写成“12-20 07:30 重查”"
        for number, line in doc.sections.get("数据来源", [])
        if line.strip() and not queried(line)
    ]


def table_rows(lines: list[tuple[int, str]]) -> list[tuple[int, list[str]]]:
    """表格的数据行，跳过表头和分隔行，每行拆成单元格。"""
    rows = [
        (number, [cell.strip() for cell in line.strip().strip("|").split("|")])
        for number, line in lines
        if line.lstrip().startswith("|")
    ]
    return [(number, cells) for number, cells in rows[1:] if set("".join(cells)) - set("-: ")]


def check_budget(doc: Dossier) -> list[str]:
    lines = doc.sections.get("预算明细", [])
    fails, total = [], Decimal(0)
    for number, cells in table_rows(lines):
        if len(cells) != 5 or not cells[4]:
            fails.append(f"第 {number} 行：预算缺少依据，表格的列应为类别、项目、日期、金额、依据")
        try:
            total += Decimal(cells[3].replace(",", ""))
        except (IndexError, InvalidOperation):
            fails.append(f"第 {number} 行：预算的金额应为数字，例如 1,260")
    stated = next((match for _, line in lines if (match := TOTAL.match(line))), None)
    if stated is None:
        fails.append("预算明细首行应为“总计 X 元，N 人，人均 Y 元”")
    elif Decimal(stated[1].replace(",", "")) != total:
        fails.append(f"预算明细的总计 {stated[1]} 元与明细之和 {total:,} 元不符")
    return fails


def check_placeholders(doc: Dossier) -> list[str]:
    return [
        f"第 {number} 行：有占位符“{match[0]}”"
        for number, line in enumerate(doc.lines, 1)
        if (match := PLACEHOLDER.search(line))
    ]


CHECKS = [check_sections, check_dates, check_day_labels, check_sources, check_budget, check_placeholders]


def dossier(args) -> dict:
    doc = Dossier(pathlib.Path(args.path).read_text(encoding="utf-8"))
    result = {"fails": [fail for run in CHECKS for fail in run(doc)]}
    for word in ("未核实", "待确认"):
        lines = [number for number, line in enumerate(doc.lines, 1) if word in line]
        result[word] = {"count": len(lines), "lines": lines}
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="check.py", description="检查旅行档案。")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("dossier", help="检查一份旅行档案的结构")
    command.add_argument("path", help="旅行档案的路径")
    command.set_defaults(run=dossier)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except (OSError, UnicodeDecodeError) as e:
        print(f"error: 读不了 {args.path}：{e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 1 if result["fails"] else 0


if __name__ == "__main__":
    sys.exit(main())
