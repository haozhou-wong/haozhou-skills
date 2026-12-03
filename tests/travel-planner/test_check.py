"""check.py：检查旅行档案的结构，报出“未核实”和“待确认”的位置。"""

import json
import pathlib
import tempfile
import unittest

from harness import HERE, load_script, run_cli

check = load_script("check")

EXAMPLE = (HERE.parents[1] / "skills/travel-planner/assets/examples/dossier.md").read_text(encoding="utf-8")


class CheckTestCase(unittest.TestCase):
    def run_check(self, text):
        """把 text 写成旅行档案再检查，返回 (退出码, 解析后的输出)。"""
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "2026-12-19-杭州-旅行档案.md"
            path.write_text(text, encoding="utf-8")
            code, out, err = run_cli(check, "dossier", str(path))
        self.assertEqual(err, "")
        return code, json.loads(out)

    def assert_one_fail(self, text, *fragments):
        """检查不通过，只有一条 FAIL，并且包含 fragments 里的每一段文字。"""
        code, result = self.run_check(text)
        self.assertEqual(code, 1)
        self.assertEqual(len(result["fails"]), 1, result["fails"])
        for fragment in fragments:
            self.assertIn(fragment, result["fails"][0])


def broken(old, new):
    """把示例里唯一的一处 old 换成 new。"""
    assert EXAMPLE.count(old) == 1, old
    return EXAMPLE.replace(old, new)


def line_of(text, fragment):
    """text 里唯一含 fragment 的那一行的行号，从 1 数起。"""
    (number,) = [i for i, line in enumerate(text.splitlines(), 1) if fragment in line]
    return number


class ExampleTest(CheckTestCase):
    def test_example_passes(self):
        code, result = self.run_check(EXAMPLE)

        self.assertEqual(result["fails"], [])
        self.assertEqual(code, 0)

    def test_example_before_review_passes(self):
        planning = EXAMPLE[: EXAMPLE.index("## 行后复盘")]

        code, result = self.run_check(planning)

        self.assertEqual((code, result["fails"]), (0, []))

    def test_reports_lines_with_unverified_and_conflicting_values(self):
        _, result = self.run_check(EXAMPLE)

        self.assertEqual(result["未核实"], {"count": 2, "lines": [88, 128]})
        self.assertEqual(result["待确认"], {"count": 3, "lines": [72, 111, 128]})


class SectionsTest(CheckTestCase):
    def test_renamed_section(self):
        self.assert_one_fail(broken("## 行程总览", "## 行程概览"), "二级标题", "行程概览")

    def test_sections_out_of_order(self):
        review = EXAMPLE.index("## 行后复盘")
        moved = EXAMPLE[review:] + "\n" + EXAMPLE[:review]

        self.assert_one_fail(moved, "二级标题")


class DatesTest(CheckTestCase):
    def test_day_heading_with_wrong_date(self):
        text = broken("### 第 2 天 · 12-20 周日", "### 第 2 天 · 12-21 周日")

        self.assert_one_fail(text, f"第 {line_of(text, '### 第 2 天')} 行", "12-20 周日")

    def test_day_heading_with_wrong_weekday(self):
        text = broken("### 第 2 天 · 12-20 周日", "### 第 2 天 · 12-20 周六")

        self.assert_one_fail(text, f"第 {line_of(text, '### 第 2 天')} 行", "12-20 周日")

    def test_trip_longer_than_daily_plan(self):
        text = broken("2026-12-21，3 天 2 晚", "2026-12-22，4 天 3 晚")

        self.assert_one_fail(text, "第 4 天", "12-22 周二")

    def test_trip_shorter_than_daily_plan(self):
        text = broken("2026-12-21，3 天 2 晚", "2026-12-20，2 天 1 晚")

        self.assert_one_fail(text, f"第 {line_of(text, '### 第 3 天')} 行")

    def test_unparsable_trip_dates(self):
        self.assert_one_fail(broken("2026-12-21，3 天 2 晚", "2026-12-32，3 天 2 晚"), "出行日期")


class DayLabelsTest(CheckTestCase):
    def test_day_without_weather(self):
        text = broken("**天气**：小雨转阴", "小雨转阴")

        self.assert_one_fail(text, f"第 {line_of(text, '### 第 2 天')} 行", "**天气**：")

    def test_day_without_lodging(self):
        text = broken("**住宿**：无\n", "")

        self.assert_one_fail(text, f"第 {line_of(text, '### 第 3 天')} 行", "**住宿**：")


class SourcesTest(CheckTestCase):
    def test_source_without_query_date(self):
        text = broken("- 火车：飞猪，12-01 查。", "- 火车：飞猪。")

        self.assert_one_fail(text, f"第 {line_of(text, '- 火车：')} 行", "查询日期")

    def test_source_with_an_impossible_date(self):
        for date in ("99-99 查", "02-30 查", "12-20 25:30 重查"):
            with self.subTest(date):
                text = broken("- 火车：飞猪，12-01 查。", f"- 火车：飞猪，{date}。")

                self.assert_one_fail(text, f"第 {line_of(text, '- 火车：')} 行", "查询日期")

    def test_source_written_without_a_list_marker(self):
        text = broken("- 火车：飞猪，12-01 查。", "火车：飞猪。")

        self.assert_one_fail(text, f"第 {line_of(text, '火车：飞猪')} 行", "查询日期")

    def test_recheck_during_trip_counts_as_query_date(self):
        text = broken("- 天气：和风，12-12 查。第 2 天 12-20 07:30 重查。", "- 天气：和风，12-20 07:30 重查。")

        code, result = self.run_check(text)

        self.assertEqual((code, result["fails"]), (0, []))


class BudgetTest(CheckTestCase):
    def test_total_differs_from_items(self):
        self.assert_one_fail(broken("| 1,414 | 707 × 2", "| 1,404 | 707 × 2"), "5,680", "5,670")

    def test_total_without_digits(self):
        self.assert_one_fail(broken("总计 5,680 元，2 人", "总计 , 元，2 人"), "总计 X 元")

    def test_item_without_basis(self):
        text = broken("打车 11 段 | 12-19 至 12-21 | 300 | 估算 |", "打车 11 段 | 12-19 至 12-21 | 300 |  |")

        self.assert_one_fail(text, f"第 {line_of(text, '| 市内交通 |')} 行", "依据")

    def test_amount_not_a_number(self):
        text = broken("打车 11 段 | 12-19 至 12-21 | 300 |", "打车 11 段 | 12-19 至 12-21 | 约 300 |")

        code, result = self.run_check(text)

        self.assertEqual(code, 1)
        self.assertIn(f"第 {line_of(text, '| 市内交通 |')} 行", result["fails"][0])
        self.assertIn("金额", result["fails"][0])


class PlaceholderTest(CheckTestCase):
    def test_todo_left_in_text(self):
        text = broken("- 不去：宋城", "- 不去：TODO")

        self.assert_one_fail(text, f"第 {line_of(text, '- 不去：')} 行", "占位符")

    def test_template_slot_left_in_text(self):
        text = broken("# 杭州 3 日游", "# <目的地> 3 日游")

        self.assert_one_fail(text, "第 1 行", "占位符")


class ErrorTest(unittest.TestCase):
    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "没有这个文件.md"
            code, out, err = run_cli(check, "dossier", str(path))

        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("没有这个文件.md", err)


if __name__ == "__main__":
    unittest.main()
