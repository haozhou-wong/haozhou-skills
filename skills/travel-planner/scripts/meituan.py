# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""美团酒旅：按城市用一句话提问，经 npx 调用固定版本的 @meituan-travel/ht-ai。用法见 --help。"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

import config

PACKAGE = "@meituan-travel/ht-ai"
TIMEOUT = 180  # 秒。ht-ai 自己等服务器 120 秒，另留出 npx 第一次下载的时间
# 连不上服务器时 ht-ai 报 E_API_ERROR，message 是 Node 的网络错误。超时已经等了 120 秒，不重试
NETWORK_ERROR = re.compile(r"ECONNREFUSED|ECONNRESET|ENOTFOUND|ETIMEDOUT|EAI_AGAIN|socket hang up")


class SourceError(Exception):
    pass


def error_of(stderr: str) -> dict | None:
    """ht-ai 出错时先在标准错误写一行进度，再写 {"status":"error","error":{"code","message"}}。不是这种格式时返回 None。"""
    try:
        return json.loads(stderr[stderr.index("{") :])["error"]
    except (ValueError, KeyError, TypeError):
        return None


def query(args) -> dict:
    env = dict(os.environ)
    env["MEITUAN_HT_TOKEN"] = config.require_key("MEITUAN_HT_TOKEN")
    argv = ["npx", "-y", f"{PACKAGE}@{config.VERSIONS[PACKAGE]}", "-o", "json", "query", "--city", args.city, "--query", args.question]
    for retry in (True, False):
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=TIMEOUT)
        except FileNotFoundError:
            raise SourceError("没找到 npx，请先安装 Node.js 18 或以上版本") from None
        except subprocess.TimeoutExpired:
            raise SourceError(f"美团超过 {TIMEOUT} 秒没有返回") from None
        error = error_of(proc.stderr) if proc.returncode else None
        network_error = bool(error and NETWORK_ERROR.search(error["message"]))
        if not network_error or not retry:
            break
        time.sleep(1)
    if proc.returncode:
        if not error:
            raise SourceError(f"美团的命令行工具出错（退出码 {proc.returncode}）：{' '.join(proc.stderr.split())}")
        if network_error:
            raise SourceError(f"网络错误：{error['message']}")
        message = f"美团返回 {error['code']}：{error['message']}"
        if error["code"] == "E_AUTH":
            message += f"，请检查 {config.env_file()} 或环境变量里的 MEITUAN_HT_TOKEN"
        raise SourceError(message)
    try:
        answer = json.loads(proc.stdout)["data"]
    except (ValueError, KeyError):
        raise SourceError("美团输出的内容不是预期的 JSON") from None
    if not (isinstance(answer, str) and answer.strip()):
        raise SourceError("美团输出的内容格式不对，data 不是回答的文字，可能是接口改了")
    return {"data": answer}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meituan.py", description="向美团酒旅提问。回答是大模型写的 Markdown 文本，在 data 字段里，一次约 5 到 25 秒。"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("query", help="按城市用一句话提问")
    command.add_argument("question", help="问题，一句自然语言")
    command.add_argument("--city", required=True, help="问题所在的城市，例如 杭州。不填时美团按北京回答，所以必填")
    command.set_defaults(run=query)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except (SourceError, config.MissingKey) as e:
        print(f"error: {config.mask(str(e))}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:  # 返回的 JSON 结构和预期不同
        print(f"error: 美团输出的内容格式不对，可能是接口改了（{type(e).__name__}: {config.mask(str(e))}）", file=sys.stderr)
        return 1
    print(config.mask(json.dumps(result, ensure_ascii=False, separators=(",", ":"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
