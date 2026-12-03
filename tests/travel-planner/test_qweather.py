"""qweather.py：和风天气 v1 接口的逐日、逐时预报和预警。"""

import gzip
import json
import unittest
import urllib.error

from harness import CliTestCase, Reply, fixture, live, load_script, run_cli

qweather = load_script("qweather")

HOST = "test.re.qweatherapi.com"
API = f"https://{HOST}"
EAST = "120.212605,30.290846"  # 杭州东站，高德坐标，经度在前


def gzipped(name, status=200):
    """和风的响应都经 gzip 压缩，夹具存的是解压后的正文。"""
    return Reply(gzip.compress(fixture(name)), status, {"Content-Encoding": "gzip"})


class QweatherTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_env(f"QWEATHER_API_KEY=qweather-test-key\nQWEATHER_API_HOST={HOST}\n")

    def run_ok(self, *argv):
        code, out, err = self.cli(qweather, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class DailyTest(QweatherTestCase):
    def test_ten_days_in_local_time_with_precipitation_probability(self):
        self.net.add(f"{API}/weather/v1/daily/", gzipped("qweather_daily_hangzhou.json"))

        days = self.run_ok("daily", EAST)["days"]

        self.assertEqual(len(days), 10)
        self.assertEqual(days[0]["forecastStartTime"], "2026-12-03T00:00+08:00")
        self.assertEqual(days[0]["daytime"]["condition"]["text"], "多云")
        self.assertEqual(days[0]["temperatureMax"], {"value": 21.05, "unit": "°C"})
        self.assertIn("probability", days[0]["daytime"]["precipitation"])

    def test_asks_for_ten_days_at_the_location_with_the_key(self):
        self.net.add(f"{API}/weather/v1/daily/", gzipped("qweather_daily_hangzhou.json"))

        self.run_ok("daily", EAST)

        request = self.net.requests[0]
        self.assertEqual(request.path, "/weather/v1/daily/30.29/120.21")
        self.assertEqual((request.query["days"], request.query["localTime"]), ("10", "true"))
        self.assertEqual(request.headers["x-qw-api-key"], "qweather-test-key")


class HourlyTest(QweatherTestCase):
    def test_each_hour_has_condition_temperature_and_precipitation_probability(self):
        self.net.add(f"{API}/weather/v1/hourly/", gzipped("qweather_hourly_hangzhou.json"))

        hours = self.run_ok("hourly", EAST)["hours"]

        self.assertEqual(len(hours), 24)
        first = hours[0]
        self.assertEqual(first["forecastTime"], "2026-12-03T11:00+08:00")
        self.assertEqual(first["condition"]["text"], "晴间多云")
        self.assertEqual(first["temperature"], {"value": 21.04, "unit": "°C"})
        self.assertEqual(first["precipitation"]["probability"], 0)
        self.assertNotIn("pressure", first)
        self.assertEqual(self.net.requests[0].query["hours"], "24")

    def test_up_to_240_hours(self):
        self.net.add(f"{API}/weather/v1/hourly/", gzipped("qweather_hourly_hangzhou.json"))

        self.run_ok("hourly", EAST, "--hours", "240")

        self.assertEqual(self.net.requests[0].query["hours"], "240")

    def test_more_than_240_hours_is_rejected_before_any_request(self):
        code, _, err = self.cli(qweather, "hourly", EAST, "--hours", "241")

        self.assertEqual(code, 2)
        self.assertIn("--hours", err)
        self.assertEqual(self.net.requests, [])


class AlertsTest(QweatherTestCase):
    def test_active_alerts_with_headline_level_and_validity(self):
        self.net.add(f"{API}/weatheralert/v1/current/", gzipped("qweather_alerts_urumqi.json"))

        alerts = self.run_ok("alerts", "87.62,43.83")["alerts"]

        self.assertEqual(len(alerts), 3)
        self.assertEqual(alerts[0]["headline"], "乌鲁木齐市气象台发布道路结冰黄色预警")
        self.assertEqual((alerts[0]["severity"], alerts[0]["color"]["code"]), ("moderate", "yellow"))
        self.assertEqual(alerts[0]["expireTime"], "2026-12-05T11:51+08:00")
        self.assertEqual(self.net.requests[0].path, "/weatheralert/v1/current/43.83/87.62")

    def test_no_alert_is_an_empty_list(self):
        self.net.add(f"{API}/weatheralert/v1/current/", gzipped("qweather_alerts_empty.json"))

        self.assertEqual(self.run_ok("alerts", EAST), {"alerts": []})


class ErrorTest(QweatherTestCase):
    def assert_fails_with(self, *needles):
        code, out, err = self.cli(qweather, "daily", EAST)
        self.assertEqual((code, out), (1, ""))
        for needle in needles:
            self.assertIn(needle, err)
        return err

    def test_invalid_key_names_the_key_and_the_env_file(self):
        self.net.add(f"{API}/weather/v1/daily/", gzipped("qweather_invalid_key.json", 401))

        self.assert_fails_with("401", "Unauthorized", "QWEATHER_API_KEY", str(self.config_home / "travel-planner" / ".env"))

    def test_invalid_host_names_the_host_setting(self):
        self.net.add(f"{API}/weather/v1/daily/", gzipped("qweather_invalid_host.json", 403))

        self.assert_fails_with("403", "Invalid Host", "QWEATHER_API_HOST")

    def test_missing_host_says_where_to_put_it_and_where_to_find_it(self):
        self.write_env("QWEATHER_API_KEY=qweather-test-key\n")

        self.assert_fails_with("QWEATHER_API_HOST", "https://console.qweather.com/setting")
        self.assertEqual(self.net.requests, [])

    def test_missing_key_says_where_to_put_it_and_where_to_apply(self):
        self.write_env(f"QWEATHER_API_HOST={HOST}\n")

        self.assert_fails_with("QWEATHER_API_KEY", "https://console.qweather.com/project")
        self.assertEqual(self.net.requests, [])

    def test_network_error_is_retried_once(self):
        self.net.add(f"{API}/weather/v1/daily/", urllib.error.URLError("timed out"), gzipped("qweather_daily_hangzhou.json"))

        self.assertEqual(len(self.run_ok("daily", EAST)["days"]), 10)
        self.assertEqual(len(self.net.requests), 2)

    def test_network_error_twice_fails(self):
        self.net.add(f"{API}/weather/v1/daily/", urllib.error.URLError("timed out"), ConnectionResetError("reset"))

        self.assert_fails_with("网络错误")
        self.assertEqual(len(self.net.requests), 2)

    def test_unexpected_json_is_reported(self):
        self.net.add(f"{API}/weather/v1/daily/", b'{"code":"200"}')

        self.assert_fails_with("和风返回的内容格式不对", "days")

    def test_reply_without_the_expected_list_is_reported(self):
        cases = {
            "预警是 null": ("/weatheralert/v1/current/", "alerts", b'{"metadata":{"zeroResult":true},"alerts":null}'),
            "逐日预报是空的": ("/weather/v1/daily/", "daily", b'{"metadata":{},"days":[]}'),
            "逐时预报不是列表": ("/weather/v1/hourly/", "hourly", b'{"metadata":{},"hours":{}}'),
            "逐日预报项是空的": ("/weather/v1/daily/", "daily", b'{"metadata":{},"days":[{}]}'),
            "逐时预报项没有时间": ("/weather/v1/hourly/", "hourly", b'{"metadata":{},"hours":[{"temperature":{"value":8}}]}'),
        }
        for name, (path, command, body) in cases.items():
            with self.subTest(name):
                self.net.add(f"{API}{path}", body)

                code, out, err = self.cli(qweather, command, EAST)

                self.assertEqual((code, out), (1, ""))
                self.assertIn("和风返回的内容格式不对", err)

    def test_key_in_an_error_message_is_masked(self):
        self.net.add(f"{API}/weather/v1/daily/", *[urllib.error.URLError("X-QW-Api-Key: qweather-test-key")] * 2)

        err = self.assert_fails_with("X-QW-Api-Key: ***")
        self.assertNotIn("qweather-test-key", err)


@live
class LiveTest(unittest.TestCase):
    def run_live(self, *argv):
        code, out, err = run_cli(qweather, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_daily(self):
        days = self.run_live("daily", EAST)["days"]

        self.assertEqual(len(days), 10)
        self.assertTrue({"forecastStartTime", "temperatureMax", "temperatureMin", "daytime", "nighttime"} <= days[0].keys())
        self.assertIn("text", days[0]["daytime"]["condition"])

    def test_hourly_240_hours(self):
        hours = self.run_live("hourly", EAST, "--hours", "240")["hours"]

        self.assertGreater(len(hours), 200)  # 实测有时只返回 238 小时
        self.assertIn("probability", hours[0]["precipitation"])
        self.assertTrue(hours[0]["forecastTime"].endswith("+08:00"))


if __name__ == "__main__":
    unittest.main()
