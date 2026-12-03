# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""飞猪 flyai：火车、航班、酒店、景点和关键词搜索，经 npx 调用固定版本的 @fly-ai/flyai-cli。用法见 --help。"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time

import config

PACKAGE = "@fly-ai/flyai-cli"
TIMEOUT = 240  # 秒。flyai-cli 自己等服务器 180 秒，另留出 npx 第一次下载的时间


class SourceError(Exception):
    pass


def run(command: str, options: dict) -> dict:
    """运行 flyai-cli 的一个子命令，返回 data。options 的键是去掉 -- 的选项名，值为 None 的不传。"""
    argv = [f"{PACKAGE}@{config.VERSIONS[PACKAGE]}", command]
    for name, value in options.items():
        if value is not None:
            argv += [f"--{name}", str(value)]
    env = dict(os.environ)
    env["FLYAI_API_KEY"] = config.key("FLYAI_API_KEY")
    for retry in (True, False):
        try:
            proc = subprocess.run(["npx", "-y", *argv], capture_output=True, text=True, env=env, timeout=TIMEOUT)
        except FileNotFoundError:
            raise SourceError("没找到 npx，请先安装 Node.js 18 或以上版本") from None
        except subprocess.TimeoutExpired:
            raise SourceError(f"flyai 超过 {TIMEOUT} 秒没有返回") from None
        # 连不上服务器时 flyai-cli 报 fetch failed，原因在 [cause] 一行
        network_error = "fetch failed" in proc.stderr
        if proc.returncode == 0 or not network_error or not retry:
            break
        time.sleep(1)
    if proc.returncode != 0:
        if network_error:
            cause = re.search(r"\[cause\]: (?:Error: )?(.+)", proc.stderr)
            raise SourceError(f"网络错误：{cause.group(1) if cause else 'fetch failed'}")
        message = f"flyai 出错（退出码 {proc.returncode}）：{' '.join(proc.stderr.split())}"
        if "HTTP 401" in proc.stderr:
            message += f"，请检查 {config.env_file()} 或环境变量里的 FLYAI_API_KEY"
        raise SourceError(message)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        raise SourceError("flyai 输出的内容不是 JSON") from None
    # status 非 0 是 flyai 拒绝了这次查询（日期已过、时段内没有车次等），message 写了原因
    if result["status"] != 0:
        raise SourceError(f"flyai 没有给出结果：{result['message']}")
    if result["data"] is None:  # 没有结果时 data 为 null
        return {"itemList": []}
    if not (isinstance(result["data"], dict) and isinstance(result["data"].get("itemList"), list)):
        raise SourceError("flyai 输出的内容格式不对，data 里没有 itemList，可能是接口改了")
    return result["data"]


def date_arg(text: str) -> str:
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为 YYYY-MM-DD：{text}") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="flyai.py", description="查飞猪的火车、航班、酒店和景点门票，每次最多返回 10 条。")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, kind, place, seats in (
        ("search-train", "火车", "城市或车站，例如 杭州 或 杭州东站", "二等座、一等座、商务座、硬卧、软卧"),
        ("search-flight", "航班", "城市或机场，例如 北京 或 大兴国际机场", "经济舱、公务舱、头等舱"),
    ):
        command = commands.add_parser(name, help=f"查{kind}的时刻和价格，结果里有直达也有中转")
        command.add_argument("--origin", required=True, help=f"出发地，{place}")
        command.add_argument("--destination", required=True, help=f"目的地，{place}")
        command.add_argument("--dep-date", required=True, type=date_arg, help="出发日期 YYYY-MM-DD")
        command.add_argument("--dep-hour-start", type=int, help="出发时段从这个整点起（0 到 23）。每次最多 10 条，班次多时按时段分次查")
        command.add_argument("--dep-hour-end", type=int, help="出发时段到这个钟头为止（0 到 23），例如 10 含 10:59")
        command.add_argument("--journey-type", choices=["1", "2"], help="1 只要直达，2 只要中转，不填两种都有")
        command.add_argument("--transport-no", help=f"只查这些{'车次' if kind == '火车' else '航班号'}，多个用逗号分隔")
        command.add_argument("--seat-class-name", help=f"席别，例如 {seats}。每条结果只有一个席别的价格")

    command = commands.add_parser("search-hotel", help="按酒店名查飞猪的每晚价、星级档次和地址")
    command.add_argument("--dest-name", required=True, help="酒店所在的城市或区县，例如 杭州")
    command.add_argument("--key-words", required=True, help="酒店名称，结果里会混有别的酒店")
    command.add_argument("--check-in-date", required=True, type=date_arg, help="入住日期 YYYY-MM-DD")
    command.add_argument("--check-out-date", required=True, type=date_arg, help="退房日期 YYYY-MM-DD")

    command = commands.add_parser("search-poi", help="查景点是否收费（freePoiStatus）和景点等级")
    command.add_argument("--city-name", required=True, help="景点所在城市，例如 杭州")
    command.add_argument("--keyword", required=True, help="景点名称")

    command = commands.add_parser("keyword-search", help="搜飞猪在售的商品，例如“雷峰塔门票”，每条有标题和价格")
    command.add_argument("--query", required=True, help="搜索词")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = vars(build_parser().parse_args(argv))
    command = args.pop("command")
    try:
        result = run(command, {name.replace("_", "-"): value for name, value in args.items()})
    except SourceError as e:
        print(f"error: {config.mask(str(e))}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:  # 返回的 JSON 结构和预期不同
        print(f"error: flyai 输出的内容格式不对，可能是接口改了（{type(e).__name__}: {config.mask(str(e))}）", file=sys.stderr)
        return 1
    print(config.mask(json.dumps(result, ensure_ascii=False, separators=(",", ":"))))
    if not config.key("FLYAI_API_KEY"):
        print(f"note: flyai 以体验模式运行，部分结果受限，火车价格打码（如 7x）。{config.MissingKey('FLYAI_API_KEY')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
