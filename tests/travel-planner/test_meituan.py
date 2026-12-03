"""meituan.py：经 npx 调用固定版本的美团酒旅 ht-ai，按城市提问。"""

import json
import subprocess
import unittest

from harness import CliTestCase, Run, config, fixture, live, load_script, run_cli

meituan = load_script("meituan")

PACKAGE = f"@meituan-travel/ht-ai@{config.VERSIONS['@meituan-travel/ht-ai']}"
CHECK = (
    "请分别告诉我以下各项在美团上的信息：1. 知味观(湖滨总店)的美团评分和营业时间；"
    "2. 灵隐飞来峰是否收费、开放时间、是否需要预约；3. 雷峰塔是否收费、开放时间、是否需要预约；"
    "4. 浙江省博物馆之江馆区是否收费、开放时间、是否需要预约。"
)


def output(name):
    """夹具存的是 ht-ai 写到标准输出或标准错误的原文。"""
    return fixture(name).decode()


class MeituanTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_env("MEITUAN_HT_TOKEN=meituan-test-token\n")

    def run_ok(self, *argv):
        code, out, err = self.cli(meituan, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class QueryTest(MeituanTestCase):
    def test_answer_to_a_check_question(self):
        self.npx.add("query", Run(output("meituan_check_hangzhou.json")))

        answer = self.run_ok("query", CHECK, "--city", "杭州")["data"]

        self.assertIn("[**知味观（湖滨店）**](http://dpurl.cn/AN9XLM5z)\n**美团评分**：4.0分", answer)
        self.assertIn("**开放时间**：08:00-17:30（17:00停止入场", answer)

    def test_runs_the_pinned_cli_with_the_city_and_the_token(self):
        self.npx.add("query", Run(output("meituan_check_hangzhou.json")))

        self.run_ok("query", CHECK, "--city", "杭州")

        call = self.npx.calls[0]
        self.assertEqual(call.args, ["npx", "-y", PACKAGE, "-o", "json", "query", "--city", "杭州", "--query", CHECK])
        self.assertEqual(call.env["MEITUAN_HT_TOKEN"], "meituan-test-token")

    def test_city_is_required_because_ht_ai_defaults_to_beijing(self):
        code, _, err = self.cli(meituan, "query", "西湖附近的景点")

        self.assertEqual(code, 2)
        self.assertIn("--city", err)
        self.assertEqual(self.npx.calls, [])

    def test_out_of_scope_question_gets_an_ordinary_answer(self):
        self.npx.add("query", Run(output("meituan_out_of_scope.json")))

        answer = self.run_ok("query", "12月20日杭州到千岛湖的汽车票", "--city", "杭州")["data"]

        self.assertIn("这些业务目前还不在小团的服务范围内", answer)


class ErrorTest(MeituanTestCase):
    def test_missing_token_says_where_to_put_it_and_where_to_apply(self):
        self.write_env("")

        code, out, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("MEITUAN_HT_TOKEN", err)
        self.assertIn(str(self.config_home / "travel-planner" / ".env"), err)
        self.assertIn("https://developer.meituan.com/zh/v2/dev/token", err)
        self.assertEqual(self.npx.calls, [])

    def test_invalid_token_names_the_token_and_the_env_file(self):
        self.npx.add("query", Run(stderr=output("meituan_invalid_token.txt"), returncode=3))

        code, out, err = self.cli(meituan, "query", "西湖附近的景点", "--city", "杭州")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("Unauthorized", err)
        self.assertIn("MEITUAN_HT_TOKEN", err)
        self.assertIn(str(self.config_home / "travel-planner" / ".env"), err)

    def test_network_error_is_retried_once(self):
        network_error = Run(stderr=output("meituan_network_error.txt"), returncode=1)
        self.npx.add("query", network_error, Run(output("meituan_check_hangzhou.json")))

        self.assertIn("知味观", self.run_ok("query", CHECK, "--city", "杭州")["data"])
        self.assertEqual(len(self.npx.calls), 2)

    def test_network_error_twice_fails(self):
        network_error = Run(stderr=output("meituan_network_error.txt"), returncode=1)
        self.npx.add("query", network_error, network_error)

        code, out, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("网络错误", err)
        self.assertIn("ECONNREFUSED", err)
        self.assertEqual(len(self.npx.calls), 2)

    def test_other_cli_failures_are_reported_without_retry(self):
        self.npx.add("query", Run(stderr=output("meituan_npx_no_version.txt"), returncode=1))

        code, out, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("No matching version found", err)
        self.assertEqual(len(self.npx.calls), 1)

    def test_missing_npx_asks_for_node(self):
        self.npx.add("query", FileNotFoundError("npx"))

        code, _, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual(code, 1)
        self.assertIn("Node.js", err)

    def test_a_hung_cli_is_stopped(self):
        self.npx.add("query", subprocess.TimeoutExpired("npx", 180))

        code, _, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual(code, 1)
        self.assertIn("没有返回", err)
        self.assertTrue(self.npx.calls[0].timeout)

    def test_unexpected_json_is_reported(self):
        cases = {
            "标准输出": Run("[]"),
            "标准错误": Run(stderr='{"status":"error","error":{"code":"E_API_ERROR"}}', returncode=1),
        }
        for name, reply in cases.items():
            with self.subTest(name):
                self.npx.add("query", reply)

                code, out, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

                self.assertEqual((code, out), (1, ""))
                self.assertIn("美团输出的内容格式不对", err)

    def test_empty_answer_is_reported(self):
        for data in ("null", '""', "{}"):
            with self.subTest(data):
                self.npx.add("query", Run(f'{{"status":"success","data":{data}}}'))

                code, out, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

                self.assertEqual((code, out), (1, ""))
                self.assertIn("美团输出的内容格式不对", err)

    def test_token_in_cli_output_is_masked(self):
        self.npx.add("query", Run(stderr='{"status":"error","error":{"code":"E_API_ERROR","message":"bad token meituan-test-token"}}', returncode=1))

        code, _, err = self.cli(meituan, "query", CHECK, "--city", "杭州")

        self.assertEqual(code, 1)
        self.assertNotIn("meituan-test-token", err)
        self.assertIn("bad token ***", err)


@live
class LiveTest(unittest.TestCase):
    def test_answers_a_question_about_a_city(self):
        code, out, err = run_cli(meituan, "query", "雷峰塔的开放时间", "--city", "杭州")

        self.assertEqual(code, 0, err)
        answer = json.loads(out)["data"]
        self.assertIsInstance(answer, str)
        self.assertIn("雷峰塔", answer)


if __name__ == "__main__":
    unittest.main()
