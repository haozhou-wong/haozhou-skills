"""flyai.py：经 npx 调用固定版本的飞猪 flyai-cli，查火车、航班、酒店、景点和关键词。"""

import datetime
import json
import subprocess
import unittest

from harness import CliTestCase, Run, config, fixture, live, load_script, run_cli

flyai = load_script("flyai")

PACKAGE = f"@fly-ai/flyai-cli@{config.VERSIONS['@fly-ai/flyai-cli']}"


def output(name):
    """夹具存的是 flyai-cli 写到标准输出或标准错误的原文。"""
    return fixture(name).decode()


def options(call):
    """npx 命令行里子命令之后的 --名称 值，转成字典。"""
    rest = call.args[call.args.index(PACKAGE) + 2 :]
    return dict(zip(rest[::2], rest[1::2]))


class FlyaiTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_env("FLYAI_API_KEY=flyai-test-key\n")

    def run_ok(self, *argv):
        code, out, err = self.cli(flyai, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)


TRAIN = ("--origin", "杭州", "--destination", "上海", "--dep-date", "2026-12-19")


class TrainTest(FlyaiTestCase):
    def test_trains_with_stations_times_and_price(self):
        self.npx.add("search-train", Run(output("flyai_train_hangzhou_shanghai.json")))

        items = self.run_ok("search-train", *TRAIN)["itemList"]

        self.assertEqual(len(items), 10)
        segment = items[0]["journeys"][0]["segments"][0]
        self.assertEqual(segment["marketingTransportNo"], "G7400")
        self.assertEqual((segment["depStationName"], segment["arrStationName"]), ("杭州东站", "上海虹桥站"))
        self.assertEqual((segment["depDateTime"], segment["arrDateTime"]), ("2026-12-19 08:43:00", "2026-12-19 09:42:00"))
        self.assertEqual((segment["seatClassName"], items[0]["price"]), ("二等座", "73.00"))

    def test_runs_the_pinned_cli_with_the_key(self):
        self.npx.add("search-train", Run(output("flyai_train_hangzhou_shanghai.json")))

        self.run_ok("search-train", *TRAIN, "--dep-hour-start", "8", "--dep-hour-end", "10", "--journey-type", "1")

        call = self.npx.calls[0]
        self.assertEqual(call.args[:4], ["npx", "-y", PACKAGE, "search-train"])
        self.assertEqual(
            options(call),
            {
                "--origin": "杭州",
                "--destination": "上海",
                "--dep-date": "2026-12-19",
                "--dep-hour-start": "8",
                "--dep-hour-end": "10",
                "--journey-type": "1",
            },
        )
        self.assertEqual(call.env["FLYAI_API_KEY"], "flyai-test-key")


class FlightTest(FlyaiTestCase):
    def test_flights_with_airports_terminals_and_price(self):
        self.npx.add("search-flight", Run(output("flyai_flight_beijing_hangzhou.json")))

        items = self.run_ok("search-flight", "--origin", "北京", "--destination", "杭州", "--dep-date", "2026-12-19")["itemList"]

        segment = items[0]["journeys"][0]["segments"][0]
        self.assertEqual(segment["marketingTransportNo"], "MU5193")
        self.assertEqual((segment["depStationName"], segment["arrStationName"], segment["arrTerm"]), ("大兴国际机场", "萧山国际机场", "T4"))
        self.assertEqual(items[0]["ticketPrice"], "300.00")

    def test_one_flight_by_number_and_cabin(self):
        self.npx.add("search-flight", Run(output("flyai_flight_beijing_hangzhou.json")))

        self.run_ok("search-flight", "--origin", "北京", "--destination", "杭州", "--dep-date", "2026-12-19", "--transport-no", "MU5193", "--seat-class-name", "经济舱")

        call = self.npx.calls[0]
        self.assertEqual(call.args[3], "search-flight")
        self.assertEqual((options(call)["--transport-no"], options(call)["--seat-class-name"]), ("MU5193", "经济舱"))


class HotelTest(FlyaiTestCase):
    def test_hotel_by_name_with_nightly_price_and_star_class(self):
        self.npx.add("search-hotel", Run(output("flyai_hotel_west_lake_state_guesthouse.json")))

        argv = ("--dest-name", "杭州", "--key-words", "杭州西湖国宾馆", "--check-in-date", "2026-12-19", "--check-out-date", "2026-12-20")
        hotel = self.run_ok("search-hotel", *argv)["itemList"][0]

        self.assertEqual((hotel["name"], hotel["price"], hotel["star"]), ("杭州西湖国宾馆·西湖第一名园", "¥1880", "豪华型"))
        self.assertEqual(options(self.npx.calls[0]), dict(zip(argv[::2], argv[1::2])))


class PoiTest(FlyaiTestCase):
    def test_free_and_paid_attractions(self):
        self.npx.add("search-poi", Run(output("flyai_poi_west_lake.json")))

        items = {item["name"]: item for item in self.run_ok("search-poi", "--city-name", "杭州", "--keyword", "西湖")["itemList"]}

        self.assertEqual(items["西湖风景名胜区"]["freePoiStatus"], "FREE")
        self.assertEqual(items["雷峰塔"]["freePoiStatus"], "NOT_FREE")
        self.assertEqual(items["西湖游船"]["ticketInfo"]["ticketName"], "上岛游船票（可上三潭印月岛） 成人票")
        self.assertEqual(options(self.npx.calls[0]), {"--city-name": "杭州", "--keyword": "西湖"})


class KeywordSearchTest(FlyaiTestCase):
    def test_tickets_on_sale_with_title_and_price(self):
        self.npx.add("keyword-search", Run(output("flyai_keyword_leifeng_ticket.json")))

        items = self.run_ok("keyword-search", "--query", "雷峰塔门票")["itemList"]

        self.assertEqual((items[1]["info"]["title"], items[1]["info"]["price"]), ("[雷峰塔-大门票+电子导览]浙江杭州", "47"))
        self.assertEqual(options(self.npx.calls[0]), {"--query": "雷峰塔门票"})


class NoResultTest(FlyaiTestCase):
    def test_no_match_is_an_empty_list(self):
        self.npx.add("search-poi", Run(output("flyai_poi_empty.json")))

        self.assertEqual(self.run_ok("search-poi", "--city-name", "杭州", "--keyword", "zzqxjqxzzq不存在的景点"), {"itemList": []})

    def test_a_rejected_query_fails_with_flyai_s_reason(self):
        self.npx.add("search-train", Run(output("flyai_train_no_match.json")))

        code, out, err = self.cli(flyai, "search-train", *TRAIN, "--dep-hour-start", "2", "--dep-hour-end", "3")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("已查询的候选未满足日期、时段或出发提前量要求", err)


class ErrorTest(FlyaiTestCase):
    def test_invalid_key_names_the_key_and_the_env_file(self):
        self.npx.add("search-train", Run(stderr=output("flyai_invalid_key.txt"), returncode=1))

        code, out, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual((code, out), (1, ""))
        self.assertIn("Invalid API key", err)
        self.assertIn("FLYAI_API_KEY", err)
        self.assertIn(str(self.config_home / "travel-planner" / ".env"), err)

    def test_network_error_is_retried_once(self):
        network_error = Run(stderr=output("flyai_network_error.txt"), returncode=1)
        self.npx.add("search-train", network_error, Run(output("flyai_train_hangzhou_shanghai.json")))

        items = self.run_ok("search-train", *TRAIN)["itemList"]

        self.assertEqual(len(items), 10)
        self.assertEqual(len(self.npx.calls), 2)

    def test_network_error_twice_fails(self):
        network_error = Run(stderr=output("flyai_network_error.txt"), returncode=1)
        self.npx.add("search-train", network_error, network_error)

        code, out, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual((code, out), (1, ""))
        self.assertIn("网络错误", err)
        self.assertIn("ENOTFOUND", err)
        self.assertEqual(len(self.npx.calls), 2)

    def test_other_cli_failures_are_reported_without_retry(self):
        self.npx.add("search-train", Run(stderr=output("flyai_npx_no_version.txt"), returncode=1))

        code, out, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual((code, out), (1, ""))
        self.assertIn("No matching version found", err)
        self.assertEqual(len(self.npx.calls), 1)

    def test_missing_npx_asks_for_node(self):
        self.npx.add("search-train", FileNotFoundError("npx"))

        code, _, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual(code, 1)
        self.assertIn("Node.js", err)

    def test_a_hung_cli_is_stopped(self):
        self.npx.add("search-train", subprocess.TimeoutExpired("npx", 240))

        code, _, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual(code, 1)
        self.assertIn("没有返回", err)
        self.assertTrue(self.npx.calls[0].timeout)

    def test_unexpected_json_is_reported(self):
        self.npx.add("search-train", Run('{"data":{"itemList":[]}}'))

        code, out, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual((code, out), (1, ""))
        self.assertIn("flyai 输出的内容格式不对", err)
        self.assertIn("status", err)

    def test_data_without_an_item_list_is_reported(self):
        for data in ('{"items":[]}', "[]"):
            with self.subTest(data):
                self.npx.add("search-train", Run(f'{{"status":0,"message":"success","data":{data}}}'))

                code, out, err = self.cli(flyai, "search-train", *TRAIN)

                self.assertEqual((code, out), (1, ""))
                self.assertIn("flyai 输出的内容格式不对", err)

    def test_key_in_cli_output_is_masked(self):
        self.npx.add("search-train", Run(stderr="Authorization: Bearer flyai-test-key\nMCP HTTP 500: Internal Server Error\n", returncode=1))

        code, _, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual(code, 1)
        self.assertNotIn("flyai-test-key", err)
        self.assertIn("Bearer ***", err)


class TrialModeTest(FlyaiTestCase):
    def test_without_a_key_it_still_runs_and_says_train_prices_are_masked(self):
        self.write_env("")
        self.npx.add("search-train", Run(output("flyai_train_trial.json")))

        code, out, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["itemList"][0]["price"], "7x")
        self.assertFalse(self.npx.calls[0].env.get("FLYAI_API_KEY"))
        for text in ("体验模式", "火车价格打码", "FLYAI_API_KEY", str(self.config_home / "travel-planner" / ".env"), "https://open.fly.ai/console"):
            self.assertIn(text, err)

    def test_no_notice_with_a_key(self):
        self.npx.add("search-train", Run(output("flyai_train_hangzhou_shanghai.json")))

        code, _, err = self.cli(flyai, "search-train", *TRAIN)

        self.assertEqual((code, err), (0, ""))


@live
class LiveTest(unittest.TestCase):
    def run_live(self, *argv):
        code, out, err = run_cli(flyai, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)["itemList"]

    def test_direct_trains_next_week(self):
        date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()

        items = self.run_live("search-train", "--origin", "杭州", "--destination", "上海", "--dep-date", date, "--journey-type", "1")

        self.assertTrue(items)
        segment = items[0]["journeys"][0]["segments"][0]
        self.assertTrue({"marketingTransportNo", "depStationName", "arrStationName", "depDateTime", "arrDateTime", "seatClassName"} <= segment.keys())
        self.assertIn("price", items[0])

    def test_attraction_says_whether_it_is_free(self):
        items = self.run_live("search-poi", "--city-name", "杭州", "--keyword", "雷峰塔")

        self.assertTrue(items)
        self.assertTrue({"name", "freePoiStatus", "ticketInfo"} <= items[0].keys())


if __name__ == "__main__":
    unittest.main()
