"""测试公共部分：进程内加载脚本，替换网络、npx 子进程、时钟和配置目录。运行方法见本目录的 README.md。"""

import contextlib
import email.message
import importlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
import urllib.response
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "skills/travel-planner/scripts"
sys.path.insert(0, str(SCRIPTS))  # 和 uv run 一样，脚本用 import config 引用共用模块

import config  # noqa: E402

# 联网测试的开关，默认跳过
live = unittest.skipUnless(os.environ.get("TRAVEL_PLANNER_LIVE") == "1", "设置 TRAVEL_PLANNER_LIVE=1 时运行")
live_xhs = unittest.skipUnless(os.environ.get("TRAVEL_PLANNER_LIVE_XHS") == "1", "设置 TRAVEL_PLANNER_LIVE_XHS=1 时运行")


def load_script(name):
    """按文件名加载 scripts/ 下的脚本，例如 load_script("amap")。"""
    return importlib.import_module(name)


def fixture(name):
    return (HERE / "fixtures" / name).read_bytes()


class Reply:
    """一个预设的 HTTP 响应。"""

    def __init__(self, body=b"", status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}

    def open(self, url):
        headers = email.message.Message()
        for name, value in self.headers.items():
            headers[name] = value
        body = io.BytesIO(self.body)
        if self.status >= 400:
            raise urllib.error.HTTPError(url, self.status, "", headers, body)
        return urllib.response.addinfourl(body, headers, url, self.status)


class Clock:
    """假时钟：调用 sleep 就向前拨，不真实等待。"""

    def __init__(self):
        self.now = 1_800_000_000.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Network:
    """按网址前缀依次返回预设响应，并记录每个请求。"""

    def __init__(self, clock):
        self.clock = clock
        self.routes = []
        self.requests = []

    def add(self, prefix, *replies):
        """replies 可以是 Reply、bytes（200 响应）或要抛出的异常。"""
        self.routes.append((prefix, list(replies)))

    def urlopen(self, req, timeout=None):
        url = req.full_url
        parts = urllib.parse.urlsplit(url)
        self.requests.append(
            types.SimpleNamespace(
                method=req.get_method(),
                body=req.data,
                url=url,
                path=urllib.parse.unquote(parts.path),
                query=dict(urllib.parse.parse_qsl(parts.query)),
                headers={k.lower(): v for k, v in req.header_items()},
                time=self.clock.now,
            )
        )
        for prefix, replies in self.routes:
            if url.startswith(prefix) and replies:
                reply = replies.pop(0)
                break
        else:
            raise AssertionError(f"没有预设响应：{url}")
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, bytes):
            reply = Reply(reply)
        return reply.open(url)


class Run:
    """一次预设的子进程结果。"""

    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class Npx:
    """替换 subprocess.run：按命令行里出现的片段依次返回预设结果，并记录每次调用。"""

    def __init__(self):
        self.routes = []
        self.calls = []

    def add(self, needle, *replies):
        """replies 可以是 Run 或要抛出的异常，例如 subprocess.TimeoutExpired。"""
        self.routes.append((needle, list(replies)))

    def run(self, args, **kwargs):
        args = [str(arg) for arg in args]
        self.calls.append(types.SimpleNamespace(args=args, env=kwargs.get("env"), timeout=kwargs.get("timeout")))
        line = " ".join(args)
        for needle, replies in self.routes:
            if needle in line and replies:
                reply = replies.pop(0)
                break
        else:
            raise AssertionError(f"没有预设结果：{line}")
        if isinstance(reply, BaseException):
            raise reply
        return subprocess.CompletedProcess(args, reply.returncode, reply.stdout, reply.stderr)


class CliTestCase(unittest.TestCase):
    """配置目录换成临时目录，清掉环境变量里的 key，替换网络、npx 子进程和时钟。"""

    def setUp(self):
        config_home = tempfile.TemporaryDirectory()
        self.addCleanup(config_home.cleanup)
        self.config_home = pathlib.Path(config_home.name)
        self.clock = Clock()
        self.net = Network(self.clock)
        self.npx = Npx()
        patches = [
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": config_home.name}),
            mock.patch("urllib.request.urlopen", self.net.urlopen),
            mock.patch("subprocess.run", self.npx.run),
            mock.patch("time.time", self.clock.time),
            mock.patch("time.sleep", self.clock.sleep),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in config.KEYS:
            os.environ.pop(name, None)

    def cli(self, script, *argv):
        return run_cli(script, *argv)

    def write_env(self, text):
        path = self.config_home / "travel-planner" / ".env"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_cli(script, *argv):
    """在进程内调用脚本的 main，返回 (退出码, stdout, stderr)。联网测试直接调用它，不替换外部世界。"""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = script.main(list(argv))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()
