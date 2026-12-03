# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""和风天气 v1 接口：逐日预报、逐时预报和气象预警。用法见 --help。"""

from __future__ import annotations

import argparse
import gzip
import http.client
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import config

# 输出保留的字段：值为 None 的整个保留，为字典的再往下挑
HALF_DAY = {"condition": {"text": None}, "precipitation": None, "wind": {"scale": None}}
DAY = {
    "forecastStartTime": None,
    "temperatureMax": None,
    "temperatureMin": None,
    "daytime": HALF_DAY,
    "nighttime": HALF_DAY,
    "astro": {"sunrise": None, "sunset": None},
}
HOUR = {"forecastTime": None, "condition": {"text": None}, "temperature": None, "precipitation": None, "wind": {"scale": None}}


def pick(obj: dict, spec: dict) -> dict:
    result = {}
    for name, sub in spec.items():
        value = obj.get(name)
        if value is not None:
            result[name] = pick(value, sub) if sub else value
    return result


class SourceError(Exception):
    pass


def read(resp) -> bytes:
    """读出响应正文。和风的响应都经 gzip 压缩，不论请求是否声明接受。"""
    body = resp.read()
    return gzip.decompress(body) if resp.headers.get("Content-Encoding") == "gzip" else body


def http_error(e: urllib.error.HTTPError) -> str:
    """HTTP 状态码加和风在 error 里给出的原因，key 或 Host 不对时提示检查哪一项。"""
    try:
        error = json.loads(read(e))["error"]
        title, detail = error["title"], error["detail"]
    except (OSError, ValueError, KeyError, TypeError):
        title, detail = e.reason, ""
    message = f"和风返回 HTTP {e.code} {title}：{detail}"
    name = {"Unauthorized": "QWEATHER_API_KEY", "Invalid Host": "QWEATHER_API_HOST"}.get(title)
    if name:
        message += f"，请检查 {config.env_file()} 或环境变量里的 {name}"
    return message


def request(path: str, params: dict) -> dict:
    """发出请求，返回解析后的响应。时间取当地时间，文字取中文。"""
    host = config.require_key("QWEATHER_API_HOST")
    req = urllib.request.Request(
        f"https://{host}{path}?{urllib.parse.urlencode({**params, 'localTime': 'true', 'lang': 'zh'})}",
        headers={"X-QW-Api-Key": config.require_key("QWEATHER_API_KEY")},
    )
    for retry in (True, False):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = read(resp)
            break
        except urllib.error.HTTPError as e:
            with e:
                raise SourceError(http_error(e)) from None
        except (OSError, http.client.HTTPException) as e:
            if not retry:
                raise SourceError(f"网络错误：{e}") from None
            time.sleep(1)
    try:
        return json.loads(body)
    except ValueError:
        raise SourceError("和风返回的内容不是 JSON") from None


def listed(data: dict, name: str, empty: bool = False, key: str | None = None) -> list:
    """响应里名为 name 的列表。不是列表、不该为空却是空的，或者有一项没有 key，按接口改了报错。"""
    value = data.get(name)
    if not isinstance(value, list) or not (value or empty) or (key and not all(isinstance(item, dict) and item.get(key) for item in value)):
        raise SourceError(f"和风返回的内容格式不对，{name} 不是预期的列表，可能是接口改了")
    return value


def daily(args) -> dict:
    data = request(f"/weather/v1/daily/{args.location}", {"days": 10})
    return {"days": [pick(day, DAY) for day in listed(data, "days", key="forecastStartTime")]}


def hourly(args) -> dict:
    data = request(f"/weather/v1/hourly/{args.location}", {"hours": args.hours})
    return {"hours": [pick(hour, HOUR) for hour in listed(data, "hours", key="forecastTime")]}


def alerts(args) -> dict:
    return {"alerts": listed(request(f"/weatheralert/v1/current/{args.location}", {}), "alerts", empty=True)}


def hours_arg(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 240:
        raise argparse.ArgumentTypeError(f"应为 1 到 240 的整数：{text}")
    return int(text)


def location_arg(text: str) -> str:
    """高德的“经度,纬度”转成和风路径里的“纬度/经度”，和风只认两位小数。"""
    try:
        lng, lat = (float(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为“经度,纬度”，例如 120.21,30.29：{text}") from None
    return f"{lat:.2f}/{lng:.2f}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qweather.py", description="查和风天气的预报和预警。")
    commands = parser.add_subparsers(dest="command", required=True)
    location_help = "坐标，经度在前，和高德的 location 相同，例如 120.212605,30.290846"
    command = commands.add_parser("daily", help="未来 10 天的逐日预报，分白天和夜间")
    command.add_argument("location", type=location_arg, help=location_help)
    command.set_defaults(run=daily)

    command = commands.add_parser("hourly", help="逐时预报，含降水概率")
    command.add_argument("location", type=location_arg, help=location_help)
    command.add_argument("--hours", type=hours_arg, default=24, help="从现在起的小时数，1 到 240，默认 24")
    command.set_defaults(run=hourly)

    command = commands.add_parser("alerts", help="当前生效的气象预警，没有时为空列表")
    command.add_argument("location", type=location_arg, help=location_help)
    command.set_defaults(run=alerts)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except (SourceError, config.MissingKey) as e:
        print(f"error: {config.mask(str(e))}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:  # 返回的 JSON 结构和预期不同
        print(f"error: 和风返回的内容格式不对，可能是接口改了（{type(e).__name__}: {config.mask(str(e))}）", file=sys.stderr)
        return 1
    print(config.mask(json.dumps(result, ensure_ascii=False, separators=(",", ":"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
