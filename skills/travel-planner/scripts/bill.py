# /// script
# requires-python = ">=3.9"
# dependencies = ["XlsxWriter>=3.0", "openpyxl>=3.1"]
# ///
"""行后复盘的 Excel 账单：按明细生成账单，读出现有账单的明细。用法见 --help。"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
import pathlib
import re
import sys
import tempfile
import zipfile
from fractions import Fraction

import openpyxl
import xlsxwriter
from openpyxl.utils.exceptions import InvalidFileException
from xlsxwriter.utility import xl_col_to_name

CATEGORIES = ["大交通", "市内交通", "住宿", "餐饮", "门票", "其他"]
INFO = re.compile(r"出行日期 (.+)，(\d+) 人，(.+) 生成。")  # 汇总表第 2 行
TOP = ["标题", "出行日期", "人数", "生成日期", "预算", "明细"]  # 交换格式里必填的键
DETAIL = ["日期", "类别", "项目", "金额", "时间", "来源", "备注"]  # 明细的字段，表头里金额写作“金额（元）”
REQUIRED = ["日期", "类别", "项目", "金额", "来源"]
FIRST = 5  # 汇总表里第一个类别所在的行，从 1 数起
ME = "本人"  # 同行人里的用户自己，每位同伴都和本人结算


class BillError(Exception):
    pass


def header(name: str) -> str:
    return "金额（元）" if name == "金额" else name


def number(value: Fraction) -> int | float:
    """写进单元格的计算结果，不舍入，和 Excel 重算的结果一致。"""
    return int(value) if value.denominator == 1 else float(value)


def cents(value: Fraction) -> Fraction:
    """保留到分，正好半分时远离 0 进位，和 Excel 的 ROUND 一致。Python 的 round 是五成双，不能用。"""
    whole = math.floor(abs(value) * 100 + Fraction(1, 2))
    return Fraction(whole if value >= 0 else -whole, 100)


def yuan(value: Fraction) -> int | float:
    """输出给 agent 的金额，保留到分。"""
    return number(cents(value))


def transfer(name: str, balance: Fraction) -> str:
    """同伴按差额（已付减应付）和本人结算，谁付给谁。和分摊表里转账一列的公式一致。"""
    due = cents(balance)
    return f"{name} → {ME}" if due < 0 else f"{ME} → {name}" if due > 0 else f"{name} 无需转账"


def validate(data) -> list[str]:
    """检查 write 的输入，返回发现的问题。"""
    if not isinstance(data, dict):
        return ["应为一个 JSON 对象"]
    problems = [f"缺少 {key}" for key in TOP if key not in data]
    problems += [f"多出了 {key}" for key in data if key not in TOP + ["原因", "同行人", "指纹"]]
    problems += [f"{key}应为文字" for key in ("标题", "出行日期", "生成日期", "指纹") if key in data and not isinstance(data[key], str)]
    shapes = {"预算": dict, "原因": dict, "明细": list, "同行人": list}
    wrong = [f"{key}应为 JSON {'对象' if kind is dict else '数组'}" for key, kind in shapes.items() if not isinstance(data.get(key, kind()), kind)]
    if wrong:
        return problems + wrong
    people = data.get("人数")
    if not (isinstance(people, int) and not isinstance(people, bool) and people > 0):
        problems.append(f"人数应为正整数，现在是 {json.dumps(people, ensure_ascii=False)}")
    budget = data.get("预算", {})
    missing = [cat for cat in CATEGORIES if not is_amount(budget.get(cat))]
    extra = [cat for cat in budget if cat not in CATEGORIES]
    if missing or extra:
        problems.append(
            f"预算要写 6 个类别（{'、'.join(CATEGORIES)}）的金额，没有预算的写 0。"
            f"缺少或不是数字（绝对值小于 1 万亿）：{'、'.join(missing) or '无'}，多出：{'、'.join(extra) or '无'}"
        )
    fine = [f"{cat} {budget[cat]}" for cat in CATEGORIES if is_amount(budget.get(cat)) and not whole_cents(budget[cat])]
    if fine:
        problems.append(f"预算最多两位小数，现在是 {'、'.join(fine)}")
    reasons = data.get("原因", {})
    if set(reasons) - set(CATEGORIES) or not all(isinstance(text, str) for text in reasons.values()):
        problems.append(f"原因的类别应为 {'、'.join(CATEGORIES)} 之一，原因应为文字")
    names = data.get("同行人", [])
    if not (all(isinstance(name, str) and name for name in names) and len(set(names)) == len(names)):
        return problems + [f"同行人应为不重复的名字，现在是 {json.dumps(names, ensure_ascii=False)}"]
    if names and people != len(names):
        problems.append(f"人数是 {people}，同行人有 {len(names)} 个，分摊时两者应相等")
    if names and ME not in names:
        problems.append(f"同行人里要有“{ME}”，指用户自己，转账按每位同伴和{ME}结算")
    keys = DETAIL + (["付款人", "分摊"] if names else [])
    for n, row in enumerate(data.get("明细", []), 1):
        where = f"明细第 {n} 笔"
        if not isinstance(row, dict):
            problems.append(f"{where}：应为一个 JSON 对象")
            continue
        problems += [f"{where}：缺少{key}" for key in REQUIRED + (["付款人"] if names else []) if key not in row]
        extra = [key for key in row if key not in keys]
        if extra:
            hint = "，不分摊时没有付款人和分摊，分摊时要写同行人" if {"付款人", "分摊"} & set(extra) else ""
            problems.append(f"{where}：多出了 {'、'.join(extra)}{hint}")
        texts = [key for key in row if key in keys and key not in ("金额", "分摊") and not isinstance(row[key], str)]
        if texts:
            problems.append(f"{where}：{'、'.join(texts)}应为文字")
        if "类别" in row and row["类别"] not in CATEGORIES:
            problems.append(f"{where}：类别“{row['类别']}”应为 {'、'.join(CATEGORIES)} 之一")
        if "金额" in row and not is_amount(row["金额"]):
            problems.append(f"{where}：金额应为数字（绝对值小于 1 万亿），现在是 {json.dumps(row['金额'], ensure_ascii=False)}")
        elif "金额" in row and not whole_cents(row["金额"]):
            problems.append(f"{where}：金额最多两位小数，现在是 {row['金额']}")
        if names and "付款人" in row and row["付款人"] not in names:
            problems.append(f"{where}：付款人“{row['付款人']}”不在同行人里")
        split = row.get("分摊")
        if not names or "分摊" not in row:
            continue
        if isinstance(split, dict):
            if not (split and set(split) <= set(names) and all(is_amount(share) for share in split.values())):
                problems.append(f"{where}：分摊应为同行人里几人各自的金额，现在是 {json.dumps(split, ensure_ascii=False)}")
            elif not all(whole_cents(share) for share in split.values()):
                problems.append(f"{where}：分摊的金额最多两位小数，现在是 {json.dumps(split, ensure_ascii=False)}")
            elif is_amount(row.get("金额")) and sum(map(exact, split.values())) != exact(row["金额"]):
                problems.append(f"{where}：分摊的金额加起来应等于金额 {row['金额']}，现在是 {json.dumps(split, ensure_ascii=False)}")
        elif not (
            isinstance(split, list) and split and all(isinstance(name, str) for name in split)
            and set(split) <= set(names) and len(set(split)) == len(split)
        ):
            problems.append(f"{where}：分摊应为同行人里不重复的几人，现在是 {json.dumps(split, ensure_ascii=False)}")
    return problems


def is_amount(value) -> bool:
    # NaN 和无穷大比较时也不成立。Excel 只有 15 位有效数字，超过 1 万亿元就算不准到分
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 10**12


def exact(value) -> Fraction:
    """JSON 里的金额按写出来的十进制转成分数，不带二进制浮点的误差。"""
    return Fraction(str(value))


def whole_cents(value) -> bool:
    return (exact(value) * 100).denominator == 1


def equal_formulas(r: int, k: int) -> tuple[str, str]:
    """第 r 行由 k 人均摊时 write 写的公式：第一人的和其他人的。

    其他人摊的朝零舍到分，零头都算在第一人头上，第一人和金额同号。先换成整数分再除，免得浮点误差把 0.01 舍成 0。
    """
    if k == 1:
        return f"=D{r}", f"=D{r}"
    other = f"TRUNC(ROUND(D{r}*100,0)/{k})/100"
    return f"=D{r}-{other}*{k - 1}", f"={other}"


def split_evenly(amount: Fraction, k: int) -> tuple[Fraction, Fraction]:
    """k 人均摊时第一人和其他人各摊多少，和 equal_formulas 的公式一致。"""
    other = Fraction(int(amount * 100 / k), 100)  # int 朝零取整，同 TRUNC
    return amount - other * (k - 1), other


def shares(row: dict, names: list[str]) -> dict[str, Fraction]:
    """这一笔每人应摊多少：分摊是对象时按其中的金额，是名单时由名单里的人均摊，省略时全员均摊。

    均摊时零头算在同行人里排在最前的那位分摊人头上。
    """
    split = row.get("分摊", names)
    if isinstance(split, dict):
        return {name: exact(share) for name, share in split.items()}
    sharers = [name for name in names if name in split]
    first, other = split_evenly(exact(row["金额"]), len(sharers))
    return {name: first if i == 0 else other for i, name in enumerate(sharers)}


def equal_split(cell, r: int) -> int | None:
    """单元格是 write 在第 r 行写的均摊公式时，返回是几人均摊，否则为 None。"""
    if not isinstance(cell, str):
        return None
    match = re.search(r"/(\d+)\)/100", cell)
    k = int(match[1]) if match else 1
    return k if cell in equal_formulas(r, k) else None


def write(args) -> dict:
    path = pathlib.Path(args.path)
    if path.exists() and not args.overwrite:
        raise BillError(f"账单已存在：{path}。先用 read 读出明细（里面有用户在 Excel 里的修改），合并新的几笔后加 --overwrite 重新生成")
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError as e:
        raise BillError(f"标准输入不是 UTF-8 的 JSON：{e}") from None
    problems = validate(data)
    if problems:
        raise BillError("明细的格式不对，见 write --help：\n" + "\n".join(problems))
    try:
        current = path.read_bytes()  # 只看一次，另一个会话可能正好在这期间生成了同一份账单
    except FileNotFoundError:
        current = None
    if current is not None and "指纹" not in data:
        raise BillError("替换现有账单时，输入里要带上 read 输出的“指纹”。先 read，合并新的几笔后再 write --overwrite")
    if current is not None and data["指纹"] != fingerprint(current):
        raise BillError("账单在 read 之后又改过（例如用户在 Excel 里又存了一次），没有替换。先重新 read，合并新的几笔后再 write --overwrite")
    # 先写到同一文件夹的临时文件再替换，生成失败时原有的账单不受影响
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".", suffix=".xlsx", delete=False) as tmp:
        pass
    try:
        build(data, tmp.name)
        os.replace(tmp.name, path)
    finally:
        if os.path.exists(tmp.name):
            os.remove(tmp.name)
    return {"账单": args.path, **report(data)}


def fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def tally(data: dict) -> tuple[dict, dict, dict, dict]:
    """按明细算出各类别的预算和实际，以及每位同行人的已付和应付，都是分数，和账单里公式的结果一致。"""
    rows, names = data["明细"], data.get("同行人", [])
    budget = {cat: exact(data["预算"][cat]) for cat in CATEGORIES}
    actual = {cat: sum((exact(row["金额"]) for row in rows if row["类别"] == cat), Fraction(0)) for cat in CATEGORIES}
    paid = {name: Fraction(0) for name in names}
    owed = {name: Fraction(0) for name in names}
    for row in rows if names else []:
        paid[row["付款人"]] += exact(row["金额"])
        for name, share in shares(row, names).items():
            owed[name] += share
    return budget, actual, paid, owed


def report(data: dict) -> dict:
    """给 agent 的汇总数：各类别、合计和人均，AA 时还有每人的已付、应付、差额和转账方案，金额保留到分。"""
    budget, actual, paid, owed = tally(data)
    budget_total, actual_total = sum(budget.values()), sum(actual.values())
    result = {
        "汇总": [
            {"类别": cat, "预算": yuan(budget[cat]), "实际": yuan(actual[cat]), "差额": yuan(actual[cat] - budget[cat])}
            for cat in CATEGORIES
        ],
        "合计": {"预算": yuan(budget_total), "实际": yuan(actual_total), "差额": yuan(actual_total - budget_total)},
        "人均": {"预算": yuan(budget_total / data["人数"]), "实际": yuan(actual_total / data["人数"])},
    }
    if paid:
        balance = {name: paid[name] - owed[name] for name in paid}
        result["分摊"] = [
            {"同行人": name, "已付": yuan(paid[name]), "应付": yuan(owed[name]), "差额": yuan(balance[name])} for name in paid
        ]
        result["转账"] = [
            f"{transfer(name, value)} {float(abs(cents(value))):,.2f} 元" for name, value in balance.items() if name != ME and cents(value)
        ] or ["无需转账"]
    return result


def build(data: dict, filename: str):
    """生成账单，公式和计算结果一起写入。"""
    rows = data["明细"]
    people = data["人数"]
    budget, actual, paid, owed = tally(data)

    book = xlsxwriter.Workbook(filename)
    bold = book.add_format({"bold": True})
    head = book.add_format({"bold": True, "bg_color": "#DDEBF7"})
    money = book.add_format({"num_format": "#,##0.00"})
    money_bold = book.add_format({"num_format": "#,##0.00", "bold": True})

    summary = book.add_worksheet("汇总")
    summary.write_string(0, 0, data["标题"], book.add_format({"bold": True, "font_size": 14}))
    summary.write_string(1, 0, f"出行日期 {data['出行日期']}，{people} 人，{data['生成日期']} 生成。")
    summary.write_row(3, 0, ["类别", "预算（元）", "实际（元）", "差额（元）", "原因"], head)
    for i, cat in enumerate(CATEGORIES):
        r = FIRST + i
        summary.write(r - 1, 0, cat)
        summary.write_number(r - 1, 1, number(budget[cat]), money)
        summary.write_formula(r - 1, 2, f"=SUMIFS('明细'!D:D,'明细'!B:B,A{r})", money, number(actual[cat]))
        summary.write_formula(r - 1, 3, f"=C{r}-B{r}", money, number(actual[cat] - budget[cat]))
        if data.get("原因", {}).get(cat):
            summary.write_string(r - 1, 4, data["原因"][cat])
    total = FIRST + len(CATEGORIES)
    budget_total, actual_total = sum(budget.values()), sum(actual.values())
    summary.write(total - 1, 0, "合计", bold)
    for col, value in zip("BCD", (budget_total, actual_total, actual_total - budget_total)):
        summary.write_formula(f"{col}{total}", f"=SUM({col}{FIRST}:{col}{total - 1})", money_bold, number(value))
    summary.write(total, 0, "人均")
    for col, value in zip("BC", (budget_total, actual_total)):
        summary.write_formula(f"{col}{total + 1}", f"={col}{total}/{people}", money, number(value / people))
    summary.set_column("A:A", 10)
    summary.set_column("B:D", 12)
    summary.set_column("E:E", 40)

    detail = book.add_worksheet("明细")
    names = data.get("同行人", [])
    for c, name in enumerate([header(name) for name in DETAIL] + (["付款人"] + names if names else [])):
        detail.write_string(0, c, name, head)  # 人名原样写入，以“=”开头的也不当公式
    for r, row in enumerate(rows, 1):
        detail.write_number(r, DETAIL.index("金额"), row["金额"], money)
        for c, name in enumerate(DETAIL):
            if name != "金额" and row.get(name, "") != "":
                detail.write_string(r, c, row[name])  # 文字原样写入，以“=”开头的也不当公式
        if not names:
            continue
        owe = shares(row, names)
        detail.write_string(r, len(DETAIL), row["付款人"])
        for c, name in enumerate(names, len(DETAIL) + 1):
            if name in owe and not isinstance(row.get("分摊"), dict):  # 均摊的写公式，改了金额跟着变
                first, other = equal_formulas(r + 1, len(owe))
                detail.write_formula(r, c, first if name == next(iter(owe)) else other, money, number(owe[name]))
            else:
                detail.write_number(r, c, number(owe.get(name, Fraction(0))), money)
    detail.freeze_panes(1, 0)
    detail.set_column("A:B", 9)
    detail.set_column("C:C", 40)
    detail.set_column("D:D", 11)
    detail.set_column("E:F", 18)
    detail.set_column("G:G", 30)

    if names:
        split = book.add_worksheet("分摊")
        split.write_row(0, 0, ["同行人", "已付（元）", "应付（元）", "差额（元）"], head)
        for i, name in enumerate(names, 1):
            column = xl_col_to_name(len(DETAIL) + i)
            split.write_string(i, 0, name)
            split.write_formula(i, 1, f"=SUMIFS('明细'!D:D,'明细'!H:H,A{i + 1})", money, number(paid[name]))
            split.write_formula(i, 2, f"=SUM('明细'!{column}:{column})", money, number(owed[name]))
            split.write_formula(i, 3, f"=B{i + 1}-C{i + 1}", money, number(paid[name] - owed[name]))
        top = len(names) + 2
        split.write(top, 0, f"差额为正的应收回，为负的应付出。每位同伴和{ME}结算：", bold)
        split.write_row(top + 1, 0, ["转账", "金额（元）"], head)
        for r, name in enumerate([name for name in names if name != ME], top + 2):
            i = names.index(name) + 2  # 这位同伴在上表的行号
            balance = paid[name] - owed[name]
            formula = f'=IF(ROUND(D{i},2)<0,A{i}&" → {ME}",IF(ROUND(D{i},2)>0,"{ME} → "&A{i},A{i}&" 无需转账"))'
            split.write_formula(r, 0, formula, None, transfer(name, balance))
            split.write_formula(r, 1, f"=ABS(D{i})", money, number(abs(balance)))
        split.set_column("A:A", 12)
        split.set_column("B:D", 12)
    book.close()


def text(value, name: str):
    """单元格的值转成明细里的写法。用户在 Excel 里输入的日期和时间会被存成日期，转回文字。"""
    if isinstance(value, dt.date):
        return value.strftime("%m-%d" if name == "日期" else "%Y-%m-%d %H:%M")
    return value


def read(args) -> dict:
    content = pathlib.Path(args.path).read_bytes()
    try:
        book = openpyxl.load_workbook(io.BytesIO(content))  # 公式读出来是文字
        saved = openpyxl.load_workbook(io.BytesIO(content), data_only=True)  # Excel 存下的公式计算结果
    except (zipfile.BadZipFile, InvalidFileException) as e:
        raise BillError(f"读不了 {args.path}，不是 xlsx 文件：{e}") from None
    if not {"汇总", "明细"} <= set(book.sheetnames):
        raise BillError(f"{args.path} 不是 bill.py 生成的账单，应有“汇总”和“明细”两张工作表")
    summary, detail = book["汇总"], book["明细"]
    match = INFO.fullmatch(str(summary["A2"].value))
    if not match:
        raise BillError(f"汇总表 A2 应写成“出行日期 2026-12-19 至 2026-12-21，2 人，12-22 生成。”，现在是“{summary['A2'].value}”")
    data = {"标题": summary["A1"].value, "出行日期": match[1], "人数": int(match[2]), "生成日期": match[3]}
    data["预算"], data["原因"] = {}, {}
    for cells in summary.iter_rows(min_col=1, max_col=5, values_only=True):
        if cells[0] in CATEGORIES:
            data["预算"][cells[0]] = cells[1]
            if cells[4]:
                data["原因"][cells[0]] = cells[4]
    if not data["原因"]:
        del data["原因"]

    headers = [cell.value for cell in detail[1]]
    lost = [header(name) for name in DETAIL if header(name) not in headers]
    if lost:
        raise BillError(f"明细表第 1 行缺少这几列：{'、'.join(lost)}")
    columns = [headers.index(header(name)) for name in DETAIL]
    payer = headers.index("付款人") if "付款人" in headers else None
    names = [name for name in headers[payer + 1 :] if name] if payer is not None else []
    if names:
        data["同行人"] = names
    data["明细"] = []
    rows = zip(detail.iter_rows(min_row=2, values_only=True), saved["明细"].iter_rows(min_row=2, values_only=True))
    for r, (cells, values) in enumerate(rows, 2):
        row = {name: text(cells[c], name) for name, c in zip(DETAIL, columns) if cells[c] not in (None, "")}
        if not row:
            continue
        if names:
            row["付款人"] = cells[payer]
            owe = {name: share for name, share in zip(names, cells[payer + 1 : payer + 1 + len(names)]) if share not in (None, "", 0)}
            equal = {name: k for name, share in owe.items() if (k := equal_split(share, r))}
            if len(equal) == len(owe) and len(set(equal.values())) <= 1:  # 都是 write 写的均摊公式时按名单均摊
                if owe and list(owe) != names:  # 一个人都没摊的行按全员均摊
                    row["分摊"] = list(owe)
            else:  # 用户填了金额或公式：照记每格的值
                saved_shares = dict(zip(names, values[payer + 1 : payer + 1 + len(names)]))
                for name, share in owe.items():
                    if name in equal and is_amount(row.get("金额")):
                        first, other = split_evenly(exact(row["金额"]), equal[name])
                        owe[name] = number(first if share == equal_formulas(r, equal[name])[0] else other)
                    elif name not in equal and isinstance(share, str) and share.startswith("="):
                        if not is_amount(saved_shares[name]):
                            raise BillError(f"明细表第 {r} 行“{name}”的分摊是公式 {share}，账单里没存它算出的金额，请用户在 Excel 里把这一格改成金额")
                        owe[name] = saved_shares[name]
                    if name not in equal and is_amount(owe[name]) and not whole_cents(owe[name]):
                        raise BillError(f"明细表第 {r} 行“{name}”的分摊是 {owe[name]}，不是整分，请用户在 Excel 里把这一格改成到分的金额")
                row["分摊"] = owe
        data["明细"].append(row)
    data["指纹"] = fingerprint(content)
    return data


def totals(args) -> dict:
    data = read(args)
    problems = validate(data)
    if problems:
        raise BillError("账单里有几处算不了，请用户在 Excel 里改正：\n" + "\n".join(problems))
    return {"账单": args.path, **report(data)}


FORMAT = """\
明细的交换格式：write 从标准输入读一个 JSON 对象，read 输出同样格式的对象，加上新的几笔后可以直接交给 write。

{"标题": "杭州 3 日游 账单", "出行日期": "2026-12-19 至 2026-12-21", "人数": 2, "生成日期": "12-22",
 "预算": {"大交通": 2606, "市内交通": 300, "住宿": 1414, "餐饮": 800, "门票": 260, "其他": 300},
 "原因": {"餐饮": "楼外楼点了 4 个菜，人均 210 元"},
 "明细": [{"日期": "12-19", "类别": "住宿", "项目": "浙江省人民大会堂宾馆，双床房含早 2 晚", "金额": 1414,
           "时间": "2026-12-02 21:15", "来源": "支付宝账单", "备注": "入住 12-19，退房 12-21"}]}

- 标题、出行日期、人数、生成日期：写进汇总表的前两行。出行日期照抄旅行档案，人数用来算人均，
  生成日期写当天 MM-DD。read 读出的是上次生成的日期，重新生成前改成当天。
- 预算：6 个类别都要写，取自旅行档案的预算明细，单位是元，最多两位小数，没有预算的写 0。
- 原因：各类别实际和预算差多少的原因，没有原因的类别不写。
- 明细：一笔一行，表里按这个顺序排。日期写使用日 MM-DD，类别是 6 类之一，金额的单位是元，
  最多两位小数，部分退款记负数，时间写付款时间 YYYY-MM-DD HH:MM。时间和备注可以省略，其余必填。
- 和同伴 AA、要分摊表时：加“同行人”，列出全部同行人，用户写“本人”，个数等于人数。
  每笔加“付款人”。省略“分摊”时全员均摊。只由其中几人均摊的写名单，例如 ["小林"]。均摊时其他人
  摊的朝零舍到分，零头都算在同行人里排在最前的那位分摊人头上。
  不均摊的写每人摊多少，例如 {"本人": 158, "老周": 80}，加起来等于金额。用户在 Excel 里
  改过某笔的分摊（填了金额或公式）时，read 读出的就是这种写法，公式取 Excel 存下的计算结果，
  原样交给 write 即可。
- 指纹：read 输出的账单文件的 SHA-256，原样留着交给 write。替换现有账单（--overwrite）时必须有。
  账单在 read 之后又被改过（例如用户在 Excel 里又存了一次）时，write 拒绝替换，这时先重新 read。

read 的输出省略空的字段。write 输出各类别的预算、实际和差额，合计和人均，AA 时还有每人的已付、
应付、差额和转账方案。转账方案是每位同伴和本人结算：差额为负的付给本人，为正的由本人付给他。"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bill.py", description="生成和读取行后复盘的 Excel 账单。明细的格式见 write --help。")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser(
        "write", help="从标准输入读明细，生成账单", epilog=FORMAT, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    command.add_argument("path", help="账单的路径，例如 2026-12-19-杭州/2026-12-19-杭州-账单.xlsx")
    command.add_argument("--overwrite", action="store_true", help="账单已存在时替换它。输入里要有 read 输出的指纹，账单在 read 之后改过时拒绝替换")
    command.set_defaults(run=write)

    command = commands.add_parser(
        "read", help="读出现有账单的明细，包括用户在 Excel 里的修改", description="输出格式同 write 的输入，见 write --help。"
    )
    command.add_argument("path", help="账单的路径")
    command.set_defaults(run=read)

    command = commands.add_parser(
        "totals",
        help="按现有账单的明细（包括用户在 Excel 里的修改）算出汇总数，不改账单",
        description="输出同 write：各类别的预算、实际和差额，合计和人均，AA 时还有分摊和转账方案。用户只在 Excel 里改了账单时，用它同步旅行档案里的总数。",
    )
    command.add_argument("path", help="账单的路径")
    command.set_defaults(run=totals)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except (BillError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
