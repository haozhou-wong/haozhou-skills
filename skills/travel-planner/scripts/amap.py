# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""高德 Web 服务 API 2.0：地点搜索、周边搜索、驾车、公交和步行。用法见 --help。"""

from __future__ import annotations

import argparse
import datetime
import http.client
import json
import sys
import time
import urllib.parse
import urllib.request

import config

API = "https://restapi.amap.com"
KEY_ERRORS = {"10001", "10009", "10013"}  # key 不正确或过期、不是 Web 服务的 key、key 被删除


class SourceError(Exception):
    pass


def request(path: str, params: dict, need: str, empty: bool = True) -> dict:
    """发出请求，返回去掉 status、info、infocode 的响应。值为 None 的参数不发。高德出错时 HTTP 状态仍是 200，看 status 判断。

    need 是响应里必须有的列表：地点的 pois，路线的 route.paths 或 route.transits，不是列表时按接口改了报错。
    没有结果、没有公交方案时列表为空。步行和驾车规划不出路线时高德报错，不回空的 paths，这两种传 empty=False。
    """
    params = {k: v for k, v in params.items() if v is not None}
    query = urllib.parse.urlencode({**params, "key": config.require_key("AMAP_API_KEY")})
    req = urllib.request.Request(f"{API}{path}?{query}")
    for retry in (True, False):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
            break
        except (OSError, http.client.HTTPException) as e:
            if not retry:
                raise SourceError(f"网络错误：{e}") from None
            time.sleep(1)
    try:
        data = json.loads(body)
    except ValueError:
        raise SourceError("高德返回的内容不是 JSON") from None
    if data.get("status") != "1":
        message = f"高德返回错误 {data.get('info')}（infocode {data.get('infocode')}）"
        if data.get("infocode") in KEY_ERRORS:
            message += f"，请检查 {config.env_file()} 或环境变量里的 AMAP_API_KEY"
        raise SourceError(message)
    value = data
    for key in need.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, list) or not (value or empty):
        raise SourceError(f"高德返回的内容格式不对，{need} 不是预期的列表，可能是接口改了")
    return {k: v for k, v in data.items() if k not in ("status", "info", "infocode")}


def poi(args) -> dict:
    params = {"keywords": args.keywords, "show_fields": "business,children"}
    if args.city:
        params.update(region=args.city, city_limit="true")
    return request("/v5/place/text", params, "pois")


def around(args) -> dict:
    params = {"location": args.location, "keywords": args.keywords, "types": args.types, "radius": args.radius}
    return request("/v5/place/around", {**params, "show_fields": "business"}, "pois")


def drop(obj, keys: set):
    """递归去掉字典里名为 keys 的字段。"""
    if isinstance(obj, dict):
        return {k: drop(v, keys) for k, v in obj.items() if k not in keys}
    if isinstance(obj, list):
        return [drop(v, keys) for v in obj]
    return obj


def driving(args) -> dict:
    params = {"origin": args.origin, "destination": args.destination, "show_fields": "cost"}
    return drop(request("/v5/direction/driving", params, "route.paths", empty=False), {"steps"})


def transit(args) -> dict:
    params = {"origin": args.origin, "destination": args.destination, "city1": args.city1, "city2": args.city2 or args.city1}
    params.update(date=args.date, time=args.time, show_fields="cost")
    return drop(request("/v5/direction/transit/integrated", params, "route.transits"), {"steps", "via_stops"})


def walking(args) -> dict:
    return request("/v5/direction/walking", {"origin": args.origin, "destination": args.destination, "show_fields": "cost"}, "route.paths", empty=False)


def date_arg(text: str) -> str:
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为 YYYY-MM-DD：{text}") from None


def time_arg(text: str) -> str:
    """HH:MM 转成高德文档的写法，例如 09:30 → 9-30。"""
    try:
        moment = datetime.datetime.strptime(text, "%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为 HH:MM：{text}") from None
    return f"{moment.hour}-{moment.minute:02d}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="amap.py", description="查高德地图的地点和路线。")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("poi", help="按关键词搜地点")
    command.add_argument("keywords", help="地点名称或关键词")
    command.add_argument("--city", help="限定城市，例如 杭州")
    command.set_defaults(run=poi)

    command = commands.add_parser("around", help="搜某个坐标周边的地点，按距离排序")
    command.add_argument("location", help="中心点坐标，经度在前，例如 120.212605,30.290846")
    command.add_argument("--keywords", help="关键词，例如 停车场")
    command.add_argument("--types", help="高德 POI 分类编码，多个用 | 分隔，例如停车场 150900")
    command.add_argument("--radius", type=int, help="搜索半径（米），0 到 50000，默认 5000")
    command.set_defaults(run=around)

    command = commands.add_parser("driving", help="驾车路线，用时按查询时的路况，不含逐段导航")
    command.add_argument("origin", help="起点坐标，经度在前")
    command.add_argument("destination", help="终点坐标，经度在前")
    command.set_defaults(run=driving)

    command = commands.add_parser("transit", help="公交和地铁路线，可指定出发日期和时刻，含地铁进出口")
    command.add_argument("origin", help="起点坐标，经度在前")
    command.add_argument("destination", help="终点坐标，经度在前")
    command.add_argument("--city1", required=True, help="起点城市的 citycode，取自 poi 结果，例如杭州 0571")
    command.add_argument("--city2", help="终点城市的 citycode，跨城时填，默认同 --city1")
    command.add_argument("--date", type=date_arg, help="出发日期 YYYY-MM-DD，不填时按查询当天")
    command.add_argument("--time", type=time_arg, help="出发时刻 HH:MM（当地时间），不填时按查询时刻")
    command.set_defaults(run=transit)

    command = commands.add_parser("walking", help="步行路线，含逐段的步行方向")
    command.add_argument("origin", help="起点坐标，经度在前")
    command.add_argument("destination", help="终点坐标，经度在前")
    command.set_defaults(run=walking)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except (SourceError, config.MissingKey) as e:
        print(f"error: {config.mask(str(e))}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:  # 返回的 JSON 结构和预期不同
        print(f"error: 高德返回的内容格式不对，可能是接口改了（{type(e).__name__}: {config.mask(str(e))}）", file=sys.stderr)
        return 1
    print(config.mask(json.dumps(result, ensure_ascii=False, separators=(",", ":"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
