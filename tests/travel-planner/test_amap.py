"""amap.py：高德 Web 服务 API 2.0 的地点、周边和路线查询。"""

import datetime
import json
import unittest
import urllib.error

from harness import CliTestCase, fixture, live, load_script, run_cli

amap = load_script("amap")

API = "https://restapi.amap.com"


class AmapTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_env("AMAP_API_KEY=amap-test-key\n")

    def run_ok(self, *argv):
        code, out, err = self.cli(amap, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class PoiTest(AmapTestCase):
    def test_restaurant_keeps_rating_cost_hours_phone_and_tags(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_poi_zhiweiguan.json"))

        poi = self.run_ok("poi", "知味观", "--city", "杭州")["pois"][0]

        self.assertEqual(poi["name"], "知味观(湖滨总店)")
        self.assertEqual(poi["business"]["rating"], "4.6")
        self.assertEqual(poi["business"]["cost"], "68.00")
        self.assertEqual(poi["business"]["opentime_week"], "周一至周日 08:30-21:30")
        self.assertEqual(poi["business"]["tel"], "0571-87017778")
        self.assertIn("西湖醋鱼", poi["business"]["tag"])

    def test_scenic_spot_keeps_its_grade(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_poi_west_lake.json"))

        poi = self.run_ok("poi", "杭州西湖风景名胜区", "--city", "杭州")["pois"][0]

        self.assertEqual(poi["business"]["keytag"], "5A景区")
        self.assertEqual(poi["business"]["opentime_week"], "周一至周日 00:00-24:00")

    def test_station_lists_its_entrances(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_poi_hangzhou_east.json"))

        station = self.run_ok("poi", "杭州东站", "--city", "杭州")["pois"][0]

        self.assertIn("杭州东站(南进站口)", [child["name"] for child in station["children"]])

    def test_searches_within_the_city_with_the_key(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_poi_zhiweiguan.json"))

        self.run_ok("poi", "知味观", "--city", "杭州")

        query = self.net.requests[0].query
        self.assertEqual((query["keywords"], query["region"], query["city_limit"]), ("知味观", "杭州", "true"))
        self.assertEqual(query["key"], "amap-test-key")

    def test_no_match_is_an_empty_list(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_poi_empty.json"))

        self.assertEqual(self.run_ok("poi", "zzqxjqxzzq不存在的地点", "--city", "杭州")["pois"], [])


class AroundTest(AmapTestCase):
    def test_parking_near_a_scenic_spot_by_distance(self):
        self.net.add(f"{API}/v5/place/around", fixture("amap_around_parking_lingyin.json"))

        pois = self.run_ok("around", "120.101406,30.240826", "--types", "150900", "--radius", "1000")["pois"]

        self.assertEqual(pois[0]["name"], "灵隐寺内部停车场")
        self.assertEqual(pois[0]["distance"], "115")
        self.assertEqual(pois[0]["business"]["parking_type"], "地面")
        query = self.net.requests[0].query
        self.assertEqual((query["location"], query["types"], query["radius"]), ("120.101406,30.240826", "150900", "1000"))

    def test_keywords_alone_are_enough(self):
        self.net.add(f"{API}/v5/place/around", fixture("amap_around_parking_lingyin.json"))

        self.run_ok("around", "120.101406,30.240826", "--keywords", "停车场")

        query = self.net.requests[0].query
        self.assertEqual(query["keywords"], "停车场")
        self.assertNotIn("types", query)


EAST, LAKESIDE, ZHIWEIGUAN = "120.212605,30.290846", "120.158818,30.256583", "120.163591,30.252629"


class DrivingTest(AmapTestCase):
    def test_duration_distance_tolls_and_taxi_fare_without_turn_by_turn_steps(self):
        self.net.add(f"{API}/v5/direction/driving", fixture("amap_driving_east_to_lakeside.json"))

        route = self.run_ok("driving", EAST, LAKESIDE)["route"]

        self.assertEqual(route["taxi_cost"], "24")
        path = route["paths"][0]
        self.assertEqual((path["distance"], path["cost"]["duration"], path["cost"]["tolls"]), ("8680", "1611", "0"))
        self.assertNotIn("steps", path)
        query = self.net.requests[0].query
        self.assertEqual((query["origin"], query["destination"], query["show_fields"]), (EAST, LAKESIDE, "cost"))


class TransitTest(AmapTestCase):
    def test_subway_entrance_exit_duration_and_fare(self):
        self.net.add(f"{API}/v5/direction/transit/integrated", fixture("amap_transit_east_to_lakeside.json"))

        route = self.run_ok("transit", EAST, LAKESIDE, "--city1", "0571")["route"]

        self.assertEqual(route["cost"]["taxi_fee"], "24")
        plan = route["transits"][0]
        self.assertEqual((plan["cost"]["duration"], plan["cost"]["transit_fee"]), ("1843", "4.0"))
        line = plan["segments"][0]["bus"]["buslines"][0]
        self.assertEqual(line["name"], "地铁1号线(萧山国际机场--湘湖)")
        self.assertEqual((line["departure_stop"]["name"], line["departure_stop"]["entrance"]["name"]), ("火车东站", "D口"))
        self.assertEqual((line["arrival_stop"]["name"], line["arrival_stop"]["exit"]["name"]), ("龙翔桥", "B口"))

    def test_no_plan_is_an_empty_list(self):
        self.net.add(f"{API}/v5/direction/transit/integrated", fixture("amap_transit_no_plan.json"))  # 两点只隔 20 米

        self.assertEqual(self.run_ok("transit", EAST, LAKESIDE, "--city1", "0571")["route"]["transits"], [])

    def test_drops_intermediate_stops_and_walking_steps(self):
        self.net.add(f"{API}/v5/direction/transit/integrated", fixture("amap_transit_east_to_lakeside.json"))

        out = json.dumps(self.run_ok("transit", EAST, LAKESIDE, "--city1", "0571"), ensure_ascii=False)

        self.assertNotIn("via_stops", out)
        self.assertNotIn('"steps"', out)
        self.assertIn('"walking_distance"', out)

    def test_future_departure_date_and_time(self):
        self.net.add(f"{API}/v5/direction/transit/integrated", fixture("amap_transit_east_to_lakeside.json"))

        self.run_ok("transit", EAST, LAKESIDE, "--city1", "0571", "--date", "2026-12-19", "--time", "09:30")

        query = self.net.requests[0].query
        self.assertEqual((query["city1"], query["city2"]), ("0571", "0571"))
        self.assertEqual((query["date"], query["time"]), ("2026-12-19", "9-30"))

    def test_cross_city_uses_both_city_codes(self):
        self.net.add(f"{API}/v5/direction/transit/integrated", fixture("amap_transit_east_to_lakeside.json"))

        self.run_ok("transit", EAST, "121.320081,31.194072", "--city1", "0571", "--city2", "021")

        query = self.net.requests[0].query
        self.assertEqual((query["city1"], query["city2"]), ("0571", "021"))
        self.assertNotIn("date", query)

    def test_malformed_time_is_rejected_before_any_request(self):
        code, _, err = self.cli(amap, "transit", EAST, LAKESIDE, "--city1", "0571", "--time", "9点半")

        self.assertEqual(code, 2)
        self.assertIn("--time", err)
        self.assertEqual(self.net.requests, [])


class WalkingTest(AmapTestCase):
    def test_duration_distance_and_directions(self):
        self.net.add(f"{API}/v5/direction/walking", fixture("amap_walking_lakeside_to_zhiweiguan.json"))

        path = self.run_ok("walking", LAKESIDE, ZHIWEIGUAN)["route"]["paths"][0]

        self.assertEqual((path["distance"], path["cost"]["duration"]), ("697", "558"))
        self.assertEqual(path["steps"][-1]["instruction"], "沿仁和路向东步行134米到达目的地")


class ErrorTest(AmapTestCase):
    def test_invalid_key_names_the_key_and_the_env_file(self):
        self.net.add(f"{API}/v5/place/text", fixture("amap_invalid_key.json"))

        code, out, err = self.cli(amap, "poi", "杭州东站")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("INVALID_USER_KEY", err)
        self.assertIn("AMAP_API_KEY", err)
        self.assertIn(str(self.config_home / "travel-planner" / ".env"), err)

    def test_missing_key_says_where_to_put_it_and_where_to_apply(self):
        self.write_env("")

        code, out, err = self.cli(amap, "poi", "杭州东站")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("AMAP_API_KEY", err)
        self.assertIn(str(self.config_home / "travel-planner" / ".env"), err)
        self.assertIn("https://lbs.amap.com/api/webservice/create-project-and-key", err)
        self.assertEqual(self.net.requests, [])

    def test_network_error_is_retried_once(self):
        self.net.add(f"{API}/v5/place/text", urllib.error.URLError("timed out"), fixture("amap_poi_zhiweiguan.json"))

        pois = self.run_ok("poi", "知味观", "--city", "杭州")["pois"]

        self.assertEqual(pois[0]["name"], "知味观(湖滨总店)")
        self.assertEqual(len(self.net.requests), 2)

    def test_network_error_twice_fails(self):
        self.net.add(f"{API}/v5/place/text", urllib.error.URLError("timed out"), ConnectionResetError("reset"))

        code, out, err = self.cli(amap, "poi", "知味观")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("网络错误", err)
        self.assertEqual(len(self.net.requests), 2)

    def test_unexpected_json_is_reported(self):
        self.net.add(f"{API}/v5/place/text", b"[]")

        code, out, err = self.cli(amap, "poi", "知味观")

        self.assertEqual((code, out), (1, ""))
        self.assertIn("高德返回的内容格式不对", err)

    def test_reply_without_the_expected_part_is_reported(self):
        ok = '"status":"1","info":"OK","infocode":"10000","count":"0"'
        route = '"origin":"120.16,30.25","destination":"120.17,30.26"'
        cases = {
            "地点没有 pois": ("/v5/place/text", ("poi", "知味观"), "{" + ok + "}"),
            "路线没有 route": ("/v5/direction/walking", ("walking", EAST, LAKESIDE), "{" + ok + "}"),
            "步行没有方案": ("/v5/direction/walking", ("walking", EAST, LAKESIDE), "{" + ok + ',"route":{' + route + ',"paths":[]}}'),
            "驾车路线没有 paths": ("/v5/direction/driving", ("driving", EAST, LAKESIDE), "{" + ok + ',"route":{' + route + "}}"),
            "公交路线没有 transits": (
                "/v5/direction/transit/integrated", ("transit", EAST, LAKESIDE, "--city1", "0571"), "{" + ok + ',"route":{' + route + "}}"
            ),
        }
        for name, (path, argv, body) in cases.items():
            with self.subTest(name):
                self.net.add(f"{API}{path}", body.encode())

                code, out, err = self.cli(amap, *argv)

                self.assertEqual((code, out), (1, ""))
                self.assertIn("高德返回的内容格式不对", err)

    def test_key_in_an_error_message_is_masked(self):
        self.net.add(f"{API}/v5/place/text", *[urllib.error.URLError(f"{API}/v5/place/text?key=amap-test-key")] * 2)

        code, _, err = self.cli(amap, "poi", "知味观")

        self.assertEqual(code, 1)
        self.assertNotIn("amap-test-key", err)
        self.assertIn("key=***", err)


@live
class LiveTest(unittest.TestCase):
    def run_live(self, *argv):
        code, out, err = run_cli(amap, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_poi(self):
        poi = self.run_live("poi", "杭州东站", "--city", "杭州")["pois"][0]

        self.assertTrue({"name", "location", "citycode", "business"} <= poi.keys())
        self.assertIn("opentime_week", poi["business"])

    def test_transit_next_week(self):
        date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()

        route = self.run_live("transit", EAST, LAKESIDE, "--city1", "0571", "--date", date, "--time", "09:30")["route"]

        plan = route["transits"][0]
        self.assertTrue({"duration", "transit_fee"} <= plan["cost"].keys())
        lines = [line for segment in plan["segments"] for line in segment.get("bus", {}).get("buslines", [])]
        self.assertTrue(lines)
        self.assertTrue({"name", "departure_stop", "arrival_stop"} <= lines[0].keys())


if __name__ == "__main__":
    unittest.main()
