"""夹具防泄露：夹具里出现像 key 的字符串或 cookie 字段名就失败。"""

import re
import unittest

from harness import HERE

# 名称 → 正则。报错时只给文件、行号和名称，不打印匹配到的内容，以免把 key 带进输出
PATTERNS = {
    "32 位十六进制（高德、和风的 key）": re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", re.I),
    "网址里的 key 参数": re.compile(r"[?&](key|token|access_token)=", re.I),
    ".env 的写法": re.compile(r"\b(AMAP_API_KEY|QWEATHER_API_KEY|FLYAI_API_KEY|MEITUAN_HT_TOKEN)\s*[=:]\s*\S"),
    "和风的专属 API Host": re.compile(r"\b[a-z0-9]+\.[a-z0-9]+\.qweatherapi\.com\b", re.I),
    "请求头里的凭据": re.compile(r"\b(authorization|x-api-key|cookie|set-cookie)\s*[\"']?\s*:", re.I),
    "小红书 cookie 名": re.compile(r"\b(web_session|websectiga|sec_poison_id|webId)\b|[\"'\s;]a1[\"'=]"),
    "cookie 文件的字段": re.compile(r"[\"'](httpOnly|sameSite|sameParty|sourceScheme)[\"']"),
}


def leaks(text):
    """返回 [(行号, 名称)]。"""
    return [(number, name) for number, line in enumerate(text.splitlines(), 1) for name, pattern in PATTERNS.items() if pattern.search(line)]


class FixtureLeakTest(unittest.TestCase):
    def test_no_fixture_looks_like_it_holds_a_key_or_cookie(self):
        found = []
        for path in sorted((HERE / "fixtures").rglob("*")):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "replace")
                found += [f"{path.relative_to(HERE)}:{number} {name}" for number, name in leaks(text)]

        self.assertEqual(found, [], "夹具里疑似有 key 或 cookie，去掉后再提交")

    def test_scanner_catches_each_kind(self):
        samples = {
            "32 位十六进制（高德、和风的 key）": '{"key": "0123456789abcdef0123456789ABCDEF"}',
            "网址里的 key 参数": "https://restapi.amap.com/v5/place/text?keywords=西湖&key=abc",
            ".env 的写法": "export MEITUAN_HT_TOKEN='abc'",
            "和风的专属 API Host": "https://h2a9cf3mhs.re.qweatherapi.com/v7/weather/7d",
            "请求头里的凭据": '{"Authorization": "abc"}',
            "小红书 cookie 名": '[{"name": "a1", "value": "abc"}]',
            "cookie 文件的字段": '{"name": "gid", "httpOnly": false}',
        }
        self.assertEqual(samples.keys(), PATTERNS.keys())
        for name, sample in samples.items():
            with self.subTest(name):
                self.assertIn((1, name), leaks(sample))

    def test_scanner_passes_ordinary_responses(self):
        samples = [
            '{"status":"1","pois":[{"id":"B0FFFAB6J2","name":"杭州东站","business":{"rating":"4.6","cost":"68.00"}}]}',
            '{"id":"64f1a2b3c4d5e6f7a8b9c0d1","xsec_token":"ABcd1234efGH5678ijKL9012mnOP3456qrST7890uvWX=","title":"杭州 3 天 2 晚攻略"}',
            '{"fxLink":"https://www.qweather.com/weather/hangzhou-101210101.html","code":"200"}',
            "扫码登录成功，cookies 已保存，会话 #1",
        ]
        for sample in samples:
            with self.subTest(sample):
                self.assertEqual(leaks(sample), [])


if __name__ == "__main__":
    unittest.main()
