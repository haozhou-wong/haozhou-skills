"""bill.py：按明细生成 Excel 账单，读出现有账单的明细。"""

import datetime
import hashlib
import io
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import openpyxl
import xlsxwriter

from harness import fixture, load_script, run_cli

bill = load_script("bill")

HANGZHOU = json.loads(fixture("bill_hangzhou.json"))
XIAN = json.loads(fixture("bill_xian_aa.json"))
# 本人付了两笔，各和一位同伴两人均摊，摊到的数正好是半分
HALF_CENT = {
    **XIAN,
    "标题": "西安 3 日游 账单（半分）",
    "明细": [
        {**XIAN["明细"][3], "金额": 10.01, "付款人": "本人", "分摊": ["本人", "老周"]},
        {**XIAN["明细"][6], "金额": 0.01, "付款人": "本人", "分摊": ["本人", "小林"]},
    ],
}


# 老周付了 0.02 元、又收到 0.05 元的部分退款，都由四人均摊，每人摊的都不到 1 分
FOUR = {
    **XIAN,
    "标题": "西安 3 日游 账单（四人均摊零头）",
    "人数": 4,
    "同行人": ["本人", "老周", "小林", "阿杰"],
    "明细": [{**XIAN["明细"][4], "金额": 0.02}, {**XIAN["明细"][5], "金额": -0.05}],
}


class BillTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)

    def write(self, data, *flags, name="账单.xlsx"):
        """把 data 作为标准输入交给 write，返回 (退出码, 解析后的输出, 标准错误, 账单路径)。"""
        path = self.folder / name
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8")), encoding="utf-8")
        with mock.patch("sys.stdin", stdin):
            code, out, err = run_cli(bill, "write", *flags, str(path))
        return code, json.loads(out) if out else None, err, path

    def generate(self, data, name="账单.xlsx"):
        """生成账单并确认成功，返回账单路径。"""
        code, _, err, path = self.write(data, name=name)
        self.assertEqual((code, err), (0, ""))
        return path


def rows(sheet):
    return [list(row) for row in sheet.iter_rows(values_only=True)]


class WriteTest(BillTestCase):
    def test_detail_sheet_lists_each_payment(self):
        book = openpyxl.load_workbook(self.generate(HANGZHOU))

        self.assertEqual(book.sheetnames, ["汇总", "明细"])
        detail = rows(book["明细"])
        self.assertEqual(detail[0], ["日期", "类别", "项目", "金额（元）", "时间", "来源", "备注"])
        self.assertEqual(len(detail), 1 + 22)
        self.assertEqual(
            detail[3],
            ["12-19", "住宿", "浙江省人民大会堂宾馆，双床房含早 2 晚", 1414, "2026-12-02 21:15", "支付宝账单", "入住 12-19，退房 12-21"],
        )
        self.assertEqual(detail[1][6], None)

    def test_summary_compares_budget_and_actual_by_category(self):
        path = self.generate(HANGZHOU)
        formulas = rows(openpyxl.load_workbook(path)["汇总"])
        values = rows(openpyxl.load_workbook(path, data_only=True)["汇总"])

        self.assertEqual(formulas[0][0], "杭州 3 日游 账单")
        self.assertEqual(formulas[1][0], "出行日期 2026-12-19 至 2026-12-21，2 人，12-22 生成。")
        self.assertEqual(formulas[3], ["类别", "预算（元）", "实际（元）", "差额（元）", "原因"])
        self.assertEqual(
            formulas[5],
            ["市内交通", 300, "=SUMIFS('明细'!D:D,'明细'!B:B,A6)", "=C6-B6", "第 2 天上下午对调，打车路线变长"],
        )
        self.assertEqual(formulas[10][:4], ["合计", "=SUM(B5:B10)", "=SUM(C5:C10)", "=SUM(D5:D10)"])
        self.assertEqual(formulas[11][:3], ["人均", "=B11/2", "=C11/2"])
        # 写入的计算结果：按明细手算的各类别合计
        self.assertEqual(
            [row[:4] for row in values[4:12]],
            [
                ["大交通", 2606, 2606, 0],
                ["市内交通", 300, 421, 121],
                ["住宿", 1414, 1414, 0],
                ["餐饮", 800, 905, 105],
                ["门票", 260, 170, -90],
                ["其他", 300, 120, -180],
                ["合计", 5680, 5636, -44],
                ["人均", 2840, 2818, None],
            ],
        )
        self.assertEqual(values[6][4], None)

    def test_reports_totals_for_the_reply(self):
        code, out, _, path = self.write(HANGZHOU)

        self.assertEqual(code, 0)
        self.assertEqual(out["账单"], str(path))
        self.assertEqual(out["汇总"][1], {"类别": "市内交通", "预算": 300, "实际": 421, "差额": 121})
        self.assertEqual(len(out["汇总"]), 6)
        self.assertEqual(out["合计"], {"预算": 5680, "实际": 5636, "差额": -44})
        self.assertEqual(out["人均"], {"预算": 2840, "实际": 2818})
        self.assertNotIn("转账", out)

    def test_existing_bill_is_replaced_only_with_overwrite(self):
        path = self.generate(HANGZHOU)
        before = path.read_bytes()
        changed = {**HANGZHOU, "生成日期": "12-25"}

        code, out, err, _ = self.write(changed)

        self.assertEqual((code, out), (1, None))
        self.assertIn("read", err)
        self.assertIn("--overwrite", err)
        self.assertEqual(path.read_bytes(), before)

        code, _, err, _ = self.write({**changed, "指纹": fingerprint(path)}, "--overwrite")

        self.assertEqual((code, err), (0, ""))
        self.assertIn("12-25 生成", openpyxl.load_workbook(path)["汇总"]["A2"].value)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["账单.xlsx"])

    def test_a_bill_created_meanwhile_by_another_session_is_kept(self):
        other = self.generate(XIAN, "另一个会话.xlsx")
        path = self.folder / "账单.xlsx"
        real_exists, calls = pathlib.Path.exists, []

        def exists(self):
            """另一个会话正好在这个会话查过账单在不在之后，生成了同一份账单。"""
            if self == path:
                calls.append(self)
                if len(calls) <= 2:
                    shutil.copy(other, path)
                    return False
            return real_exists(self)

        with mock.patch.object(pathlib.Path, "exists", exists):
            code, out, err, _ = self.write(HANGZHOU)

        self.assertEqual((code, out), (1, None))
        self.assertIn("read", err)
        self.assertEqual(path.read_bytes(), other.read_bytes())

    def test_overwrite_needs_the_fingerprint_from_read(self):
        path = self.generate(HANGZHOU)
        before = path.read_bytes()

        code, out, err, _ = self.write(HANGZHOU, "--overwrite")

        self.assertEqual((code, out), (1, None))
        self.assertIn("指纹", err)
        self.assertEqual(path.read_bytes(), before)

    def test_overwrite_refuses_a_bill_saved_again_after_read(self):
        path = self.generate(HANGZHOU)
        code, out, _ = run_cli(bill, "read", str(path))
        data = json.loads(out)
        edit_detail(path, D19=400)  # agent 读完之后，用户又在 Excel 里改了一笔并存盘
        edited = path.read_bytes()

        code, out, err, _ = self.write({**data, "生成日期": "12-25"}, "--overwrite")

        self.assertEqual((code, out), (1, None))
        self.assertIn("重新 read", err)
        self.assertEqual(path.read_bytes(), edited)


class InvalidInputTest(BillTestCase):
    def assert_rejected(self, data, *fragments):
        code, out, err, path = self.write(data)
        self.assertEqual((code, out), (1, None))
        for fragment in fragments:
            self.assertIn(fragment, err)
        self.assertFalse(path.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_rejects_malformed_details(self):
        def row(index, **changes):
            rows = [dict(r) for r in XIAN["明细"]]
            rows[index].update(changes)
            return {**XIAN, "明细": rows}

        cases = {
            "类别不在 6 类里": (row(0, 类别="交通"), "明细第 1 笔", "交通"),
            "金额不是数字": (row(1, 金额="48"), "明细第 2 笔", "金额"),
            "付款人不是同行人": (row(2, 付款人="小王"), "明细第 3 笔", "小王"),
            "分摊里有不是同行人的": (row(3, 分摊=["本人", "小王"]), "明细第 4 笔", "小王"),
            "字段名写错": (row(4, **{"金额（元）": 75}), "明细第 5 笔", "金额（元）"),
            "缺少必填字段": ({**HANGZHOU, "明细": [{"日期": "12-19", "类别": "餐饮", "金额": 10}]}, "明细第 1 笔", "项目", "来源"),
            "预算缺少类别": ({**HANGZHOU, "预算": {"大交通": 2606}}, "预算", "市内交通"),
            "人数和同行人对不上": ({**XIAN, "人数": 2}, "人数", "同行人"),
            "人数不是正整数": ({**HANGZHOU, "人数": "2"}, "人数"),
            "不分摊却写了付款人": ({**HANGZHOU, "明细": [{**HANGZHOU["明细"][0], "付款人": "本人"}]}, "同行人", "付款人"),
            "金额不是有限的数": (row(1, 金额=float("nan")), "明细第 2 笔", "金额"),
            "预算不是有限的数": ({**HANGZHOU, "预算": {**HANGZHOU["预算"], "住宿": float("inf")}}, "预算", "住宿"),
            "金额不是整分": (row(1, 金额=48.005), "明细第 2 笔", "两位小数"),
            "分摊的金额不是整分": (row(8, 分摊={"本人": 158.005, "老周": 79.995}), "明细第 9 笔", "两位小数"),
            "金额大到 Excel 算不准": (row(1, 金额=10**400), "明细第 2 笔", "金额", "1 万亿"),
            "预算不是整分": ({**HANGZHOU, "预算": {**HANGZHOU["预算"], "住宿": 1414.005}}, "预算", "住宿", "两位小数"),
            "预算大到 Excel 算不准": ({**HANGZHOU, "预算": {**HANGZHOU["预算"], "住宿": 1e13}}, "预算", "住宿", "1 万亿"),
            "分摊的金额大到 Excel 算不准": (row(8, 分摊={"本人": 10**13, "老周": 238 - 10**13}), "明细第 9 笔", "分摊"),
            "文字字段不是文字": (row(0, 项目=123), "明细第 1 笔", "项目"),
            "分摊不是名字列表": (row(3, 分摊="本人"), "明细第 4 笔", "分摊"),
            "分摊里有重名": (row(3, 分摊=["本人", "本人"]), "明细第 4 笔", "分摊"),
            "分摊的金额之和不等于金额": (row(8, 分摊={"本人": 158, "老周": 70}), "明细第 9 笔", "238"),
            "分摊的金额不是数字": (row(8, 分摊={"本人": 158, "老周": "=D10*0.4"}), "明细第 9 笔", "=D10*0.4"),
            "分摊的金额给了别人": (row(8, 分摊={"本人": 158, "小王": 80}), "明细第 9 笔", "小王"),
            "同行人有重名": ({**XIAN, "同行人": ["本人", "老周", "老周"]}, "同行人", "老周"),
            "同行人不是列表": ({**XIAN, "同行人": "本人、老周、小林"}, "同行人"),
            "预算不是对象": ({**HANGZHOU, "预算": [2606, 300, 1414, 800, 260, 300]}, "预算"),
            "明细不是列表": ({**HANGZHOU, "明细": HANGZHOU["明细"][0]}, "明细"),
            "原因不是文字": ({**HANGZHOU, "原因": {"餐饮": 210}}, "原因"),
            "标题不是文字": ({**HANGZHOU, "标题": 3}, "标题"),
            "指纹不是文字": ({**HANGZHOU, "指纹": 3}, "指纹"),
            "同行人里没有本人": (json.loads(json.dumps(XIAN, ensure_ascii=False).replace("本人", "阿杰")), "同行人", "本人"),
        }
        for name, (data, *fragments) in cases.items():
            with self.subTest(name):
                self.assert_rejected(data, *fragments)

    def test_rejects_text_that_is_not_json(self):
        path = self.folder / "账单.xlsx"
        stdin = io.TextIOWrapper(io.BytesIO("明细见上".encode("utf-8")), encoding="utf-8")
        with mock.patch("sys.stdin", stdin):
            code, out, err = run_cli(bill, "write", str(path))

        self.assertEqual((code, out), (1, ""))
        self.assertIn("JSON", err)
        self.assertFalse(path.exists())


class SplitTest(BillTestCase):
    def test_detail_sheet_has_payer_and_share_columns(self):
        detail = rows(openpyxl.load_workbook(self.generate(XIAN))["明细"])

        self.assertEqual(detail[0][7:], ["付款人", "本人", "老周", "小林"])
        self.assertEqual(
            detail[1][7:], ["本人", "=D2-TRUNC(ROUND(D2*100,0)/3)/100*2", "=TRUNC(ROUND(D2*100,0)/3)/100", "=TRUNC(ROUND(D2*100,0)/3)/100"]
        )
        # 小林自己买的冰箱贴只算在他头上
        self.assertEqual(detail[8][2], "纪念品：兵马俑冰箱贴")
        self.assertEqual(detail[8][7:], ["小林", 0, 0, "=D9"])

    def test_names_are_written_as_text(self):
        data = json.loads(json.dumps(XIAN, ensure_ascii=False).replace("老周", "=老周"))

        book = openpyxl.load_workbook(self.generate(data), data_only=True)

        self.assertEqual(rows(book["明细"])[0][9], "=老周")
        self.assertEqual(rows(book["分摊"])[2][0], "=老周")

    def test_split_sheet_shows_paid_owed_and_transfers(self):
        path = self.generate(XIAN)
        book = openpyxl.load_workbook(path)
        formulas = rows(book["分摊"])
        values = rows(openpyxl.load_workbook(path, data_only=True)["分摊"])

        self.assertEqual(book.sheetnames, ["汇总", "明细", "分摊"])
        self.assertEqual(formulas[0], ["同行人", "已付（元）", "应付（元）", "差额（元）"])
        self.assertEqual(formulas[2], ["老周", "=SUMIFS('明细'!D:D,'明细'!H:H,A3)", "=SUM('明细'!J:J)", "=B3-C3"])
        # 按明细手算：本人付了车票、酒店、地铁、烧烤、兵马俑和自己的水晶饼。
        # 酒店 1960、烧烤 238、打车 52 三人均摊除不尽，零头各 1 分算在本人头上
        self.assertEqual(
            [[name, paid, round(owed, 2), round(diff, 2)] for name, paid, owed, diff in values[1:4]],
            [["本人", 4255, 2223.02, 2031.98], ["老周", 1828, 2094.99, -266.99], ["小林", 396, 2160.99, -1764.99]],
        )
        # 每位同伴一行，和本人结算
        self.assertEqual(formulas[6][:2], ["转账", "金额（元）"])
        self.assertEqual(
            formulas[7][:2],
            ['=IF(ROUND(D3,2)<0,A3&" → 本人",IF(ROUND(D3,2)>0,"本人 → "&A3,A3&" 无需转账"))', "=ABS(D3)"],
        )
        self.assertEqual(transfers(values), [["老周 → 本人", 266.99], ["小林 → 本人", 1764.99]])

    def test_reports_transfers(self):
        _, out, _, _ = self.write(XIAN)

        self.assertEqual(out["分摊"][0], {"同行人": "本人", "已付": 4255, "应付": 2223.02, "差额": 2031.98})
        self.assertEqual(out["转账"], ["老周 → 本人 266.99 元", "小林 → 本人 1,764.99 元"])
        self.assertEqual(out["人均"]["实际"], 2159.67)

    def test_each_companion_settles_with_me(self):
        data = json.loads(json.dumps(XIAN))
        data["明细"][2]["付款人"] = "老周"  # 酒店改由老周付

        _, out, _, path = self.write(data)

        # 本人已付 2295、应付 2223.02，老周已付 3788、应付 2094.99，小林欠 1764.99
        self.assertEqual(out["转账"], ["本人 → 老周 1,693.01 元", "小林 → 本人 1,764.99 元"])
        values = rows(openpyxl.load_workbook(path, data_only=True)["分摊"])
        self.assertEqual(transfers(values), [["本人 → 老周", 1693.01], ["小林 → 本人", 1764.99]])

    def test_shares_are_whole_cents_so_transfers_add_up(self):
        data = {**XIAN, "明细": [{**XIAN["明细"][0], "金额": 100}]}  # 本人付了 100 元，三人均摊

        _, out, _, path = self.write(data)

        self.assertEqual([person["应付"] for person in out["分摊"]], [33.34, 33.33, 33.33])  # 零头算在第一位同行人头上
        self.assertEqual(out["分摊"][0]["差额"], 66.66)
        self.assertEqual(out["转账"], ["老周 → 本人 33.33 元", "小林 → 本人 33.33 元"])
        self.assertEqual(transfers(rows(openpyxl.load_workbook(path, data_only=True)["分摊"])), [["老周 → 本人", 33.33], ["小林 → 本人", 33.33]])

    def test_transfers_are_rounded_to_cents(self):
        cases = {
            "三人均摊 100 元": (100, ["老周 → 本人 33.33 元", "小林 → 本人 33.33 元"]),
            "每人欠不到半分": (0.01, ["无需转账"]),
        }
        for name, (amount, expected) in cases.items():
            with self.subTest(name):
                data = {**XIAN, "明细": [{**XIAN["明细"][0], "金额": amount}]}

                _, out, _, _ = self.write(data, name=f"{name}.xlsx")

                self.assertEqual(out["转账"], expected)

    def test_half_a_cent_goes_to_the_first_sharer(self):
        _, out, _, _ = self.write(HALF_CENT)

        # 10.01 两人均摊，老周摊 5.005 舍到 5，本人摊余下的 5.01。0.01 两人均摊，小林摊 0，本人摊 0.01
        self.assertEqual(
            [[person["应付"], person["差额"]] for person in out["分摊"]], [[5.02, 5], [5, -5], [0, 0]]
        )
        self.assertEqual(out["转账"], ["老周 → 本人 5.00 元"])
        self.assertEqual(out["人均"]["实际"], 3.34)

    def test_shares_smaller_than_a_cent_never_turn_negative(self):
        _, out, _, path = self.write(FOUR)

        # 其余三人朝零舍到分，零头都给排最前的本人：0.02 摊成 0.02、0、0、0，退款 -0.05 摊成 -0.02、-0.01、-0.01、-0.01
        detail = rows(openpyxl.load_workbook(path, data_only=True)["明细"])
        self.assertEqual([detail[1][8:], detail[2][8:]], [[0.02, 0, 0, 0], [-0.02, -0.01, -0.01, -0.01]])
        self.assertEqual([person["应付"] for person in out["分摊"]], [0, -0.01, -0.01, -0.01])
        self.assertEqual(out["转账"], ["老周 → 本人 0.02 元", "本人 → 小林 0.01 元", "本人 → 阿杰 0.01 元"])

    def test_no_transfer_when_everyone_paid_their_share(self):
        data = {**XIAN, "明细": [{**row, "付款人": "本人", "分摊": ["本人"]} for row in XIAN["明细"]]}

        _, out, _, path = self.write(data)

        self.assertEqual(out["转账"], ["无需转账"])
        values = rows(openpyxl.load_workbook(path, data_only=True)["分摊"])
        self.assertEqual(transfers(values), [["老周 无需转账", 0], ["小林 无需转账", 0]])


def fingerprint(path):
    """账单文件的 SHA-256，read 输出的“指纹”。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def edit_detail(path, **cells):
    """像用户在 Excel 里一样改明细表的几个单元格，用 openpyxl 存，不存公式的计算结果。"""
    book = openpyxl.load_workbook(path)
    for cell, value in cells.items():
        book["明细"][cell] = value
    book.save(path)


def transfers(split):
    """分摊表最后几行的转账：[谁付给谁, 金额]，金额保留到分。"""
    return [[text, round(amount, 2)] for text, amount, *_ in split[7:]]


class TotalsTest(BillTestCase):
    def edit(self, path, **cells):
        book = openpyxl.load_workbook(path)
        for cell, value in cells.items():
            book["明细"][cell] = value
        book.save(path)

    def test_reports_totals_after_the_user_edits_amounts(self):
        path = self.generate(XIAN)
        self.edit(path, D10=298)  # 烧烤从 238 元改成 298 元
        edited = path.read_bytes()

        code, out, err = run_cli(bill, "totals", str(path))

        self.assertEqual((code, err), (0, ""))
        out = json.loads(out)
        self.assertEqual(out["汇总"][3], {"类别": "餐饮", "预算": 1200, "实际": 736, "差额": -464})
        self.assertEqual(out["合计"], {"预算": 6900, "实际": 6539, "差额": -361})
        self.assertEqual(out["人均"], {"预算": 2300, "实际": 2179.67})
        self.assertEqual(out["转账"], ["老周 → 本人 286.99 元", "小林 → 本人 1,784.99 元"])
        self.assertEqual(path.read_bytes(), edited)

    def test_reports_what_the_user_needs_to_fix(self):
        path = self.generate(XIAN)
        self.edit(path, D10="约 300")

        code, out, err = run_cli(bill, "totals", str(path))

        self.assertEqual((code, out), (1, ""))
        self.assertIn("明细第 9 笔", err)
        self.assertIn("约 300", err)


SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
# 让 LibreOffice 打开 xlsx 时总是重算，默认设置下它直接用文件里的计算结果
RECALC_ALWAYS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


@unittest.skipUnless(SOFFICE, "没有 LibreOffice 时跳过重算")
class LibreOfficeTest(BillTestCase):
    def recalculate(self, *paths):
        """用 LibreOffice 打开、重算并另存，返回另存的路径。"""
        profile = self.folder / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user/registrymodifications.xcu").write_text(RECALC_ALWAYS, encoding="utf-8")
        out = self.folder / "recalculated"
        command = [SOFFICE, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore"]
        subprocess.run(command + ["--convert-to", "xlsx", "--outdir", str(out), *map(str, paths)], capture_output=True, timeout=120, check=True)
        return [out / path.name for path in paths]

    def test_recalculated_values_match_written_ones(self):
        guard = self.folder / "guard.xlsx"
        book = xlsxwriter.Workbook(str(guard))
        book.add_worksheet().write_formula("A1", "=1+1", None, 0)  # 故意写错的计算结果
        book.close()
        bills = [self.generate(data, f"{data['标题']}.xlsx") for data in (HANGZHOU, XIAN, HALF_CENT, FOUR)]

        *recalculated, guard_after = self.recalculate(*bills, guard)

        self.assertEqual(openpyxl.load_workbook(guard_after, data_only=True).active["A1"].value, 2, "LibreOffice 没有重算")
        for path, after in zip(bills, recalculated):
            formulas = openpyxl.load_workbook(path)
            written = openpyxl.load_workbook(path, data_only=True)
            computed = openpyxl.load_workbook(after, data_only=True)
            for sheet in formulas.sheetnames:
                for row in formulas[sheet].iter_rows():
                    for cell in row:
                        if isinstance(cell.value, str) and cell.value.startswith("="):
                            with self.subTest(f"{path.name} {sheet}!{cell.coordinate}"):
                                self.assertAlmostEqual(computed[sheet][cell.coordinate].value, written[sheet][cell.coordinate].value, places=6)

    def test_transfers_follow_edited_details(self):
        path = self.generate(XIAN, "西安.xlsx")
        book = openpyxl.load_workbook(path)
        book["明细"]["H4"] = "老周"  # 酒店改由老周付
        book.save(path)

        (after,) = self.recalculate(path)

        self.assertEqual(transfers(rows(openpyxl.load_workbook(after, data_only=True)["分摊"])), [["本人 → 老周", 1693.01], ["小林 → 本人", 1764.99]])

    def test_share_formulas_written_by_the_user_keep_their_saved_values(self):
        path = self.generate(XIAN, "西安.xlsx")
        edit_detail(path, I10="=D10*0.5", J10="=D10*0.25", K10="=D10*0.25")  # 烧烤按 50%、25%、25% 摊
        (after,) = self.recalculate(path)  # 像 Excel 一样存下公式的计算结果

        code, out, err = run_cli(bill, "read", str(after))

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["明细"][8]["分摊"], {"本人": 119, "老周": 59.5, "小林": 59.5})


class ReadTest(BillTestCase):
    def read(self, path):
        code, out, err = run_cli(bill, "read", str(path))
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def test_reads_back_what_was_written(self):
        uneven = json.loads(json.dumps(XIAN))
        uneven["标题"] = "西安 3 日游 账单（不均摊）"
        uneven["明细"][8]["分摊"] = {"本人": 158, "老周": 80}  # 烧烤
        for data in (HANGZHOU, XIAN, uneven):
            with self.subTest(data["标题"]):
                path = self.generate(data, f"{data['标题']}.xlsx")

                self.assertEqual(self.read(path), {**data, "指纹": fingerprint(path)})

    def test_keeps_cells_edited_by_the_user(self):
        path = self.generate(HANGZHOU)
        book = openpyxl.load_workbook(path)
        detail, summary = book["明细"], book["汇总"]
        detail["D19"] = 400  # 楼外楼
        detail["G19"] = "少点了一个菜"
        detail["A15"] = datetime.datetime(2026, 12, 20)  # Excel 会把用户输入的 12-20 存成日期
        detail["E15"] = datetime.datetime(2026, 12, 20, 17, 55)
        summary["E9"] = "飞来峰免费，游船按 55 元一张"
        book.save(path)

        data = self.read(path)

        self.assertEqual(data["明细"][17]["项目"], "午饭：楼外楼(杭州西湖风景名胜区店)")
        self.assertEqual((data["明细"][17]["金额"], data["明细"][17]["备注"]), (400, "少点了一个菜"))
        self.assertEqual((data["明细"][13]["日期"], data["明细"][13]["时间"]), ("12-20", "2026-12-20 17:55"))
        self.assertEqual(data["原因"]["门票"], "飞来峰免费，游船按 55 元一张")
        self.assertEqual(data["明细"][16], HANGZHOU["明细"][16])

    def test_keeps_payer_and_shares_edited_by_the_user(self):
        path = self.generate(XIAN)
        book = openpyxl.load_workbook(path)
        detail = book["明细"]
        detail["H10"] = "老周"  # 烧烤改为老周付，小林没吃
        detail["K10"] = 0
        detail.append(["10-03", "其他", "矿泉水", 9, None, "口述", None, "小林"])  # 用户加的一行，没填分摊
        book.save(path)

        details = self.read(path)["明细"]

        self.assertEqual(details[8]["付款人"], "老周")
        self.assertEqual(details[8]["分摊"], ["本人", "老周"])
        self.assertEqual(details[14], {"日期": "10-03", "类别": "其他", "项目": "矿泉水", "金额": 9, "来源": "口述", "付款人": "小林"})

    def test_keeps_share_amounts_typed_by_the_user(self):
        path = self.generate(XIAN)
        book = openpyxl.load_workbook(path)
        detail = book["明细"]
        detail["I10"], detail["J10"], detail["K10"] = 158, 80, 0  # 烧烤 238 元不均摊，小林没吃
        book.save(path)

        data = self.read(path)
        _, out, _, _ = self.write(data, "--overwrite", name=path.name)

        self.assertEqual(data["明细"][8]["分摊"], {"本人": 158, "老周": 80})
        self.assertEqual(rows(openpyxl.load_workbook(path)["明细"])[9][7:], ["本人", 158, 80, 0])
        # 烧烤以外的 6047 元三人均摊，零头 2 分算在本人头上，本人另有水晶饼 128 元，小林另有冰箱贴 66 元
        self.assertEqual([person["应付"] for person in out["分摊"]], [2301.68, 2095.66, 2081.66])
        self.assertEqual(self.read(path)["明细"][8]["分摊"], {"本人": 158, "老周": 80})

    def test_share_formulas_written_by_the_user_are_kept(self):
        path = self.generate(XIAN)
        # 烧烤 238 元按 50%、25%、25% 摊，用户照着均摊公式的样子写了三个公式
        half, quarter = "=TRUNC(ROUND(D10*100,0)/2)/100", "=TRUNC(ROUND(D10*100,0)/4)/100"
        edit_detail(path, I10=half, J10=quarter, K10=quarter)

        self.assertEqual(self.read(path)["明细"][8]["分摊"], {"本人": 119, "老周": 59.5, "小林": 59.5})

    def test_share_formula_without_a_saved_value_asks_for_an_amount(self):
        path = self.generate(XIAN)
        edit_detail(path, I10="=D10*0.5", J10="=D10*0.25", K10="=D10*0.25")  # openpyxl 存的文件里没有公式的计算结果

        code, out, err = run_cli(bill, "read", str(path))

        self.assertEqual((code, out), (1, ""))
        self.assertIn("=D10*0.5", err)
        self.assertIn("改成金额", err)

    def test_share_amounts_finer_than_a_cent_ask_the_user_to_fix_them(self):
        path = self.generate(XIAN)
        edit_detail(path, I10=79.334, J10=79.333, K10=79.333)  # 烧烤 238 元，用户按三分之一填到了厘

        code, out, err = run_cli(bill, "read", str(path))

        self.assertEqual((code, out), (1, ""))
        self.assertIn("第 10 行", err)
        self.assertIn("到分", err)

    def test_reports_files_it_cannot_read(self):
        other = self.folder / "别的表.xlsx"
        openpyxl.Workbook().save(other)
        edited = self.generate(HANGZHOU)
        book = openpyxl.load_workbook(edited)
        book["汇总"]["A2"] = "12-22 生成"
        book.save(edited)
        cases = {
            "不存在": (self.folder / "没有.xlsx", "没有.xlsx"),
            "不是 xlsx": (pathlib.Path(__file__), "test_bill.py"),
            "不是账单": (other, "汇总"),
            "说明行被改了": (edited, "A2"),
        }
        for name, (path, fragment) in cases.items():
            with self.subTest(name):
                code, out, err = run_cli(bill, "read", str(path))
                self.assertEqual((code, out), (1, ""))
                self.assertIn(fragment, err)


if __name__ == "__main__":
    unittest.main()
