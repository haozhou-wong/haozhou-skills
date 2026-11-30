"""测试公共部分：进程内调用入口函数，替换网络、时钟、key、限速状态目录和配置目录。"""

import contextlib
import email.message
import importlib.util
import io
import os
import pathlib
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
import urllib.response
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "skills/literature-search/scripts/literature_search.py"

# 各数据源请求网址的前缀，用于 Network.add
S2 = "https://api.semanticscholar.org/graph/v1/"
OPENALEX = "https://api.openalex.org/"
ARXIV = "https://export.arxiv.org/"
DBLP = "https://dblp.org/"


def load_script():
    spec = importlib.util.spec_from_file_location("literature_search", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script()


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


class CliTestCase(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.cache_dir = pathlib.Path(cache.name)
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        self.config_dir = pathlib.Path(config.name)
        self.clock = Clock()
        self.net = Network(self.clock)
        patches = [
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache.name, "XDG_CONFIG_HOME": config.name}),
            mock.patch("urllib.request.urlopen", self.net.urlopen),
            mock.patch("time.time", self.clock.time),
            mock.patch("time.sleep", self.clock.sleep),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("S2_API_KEY", None)
        os.environ.pop("OPENALEX_API_KEY", None)

    def cli(self, *argv):
        return run_cli(*argv)

    def write_config(self, text):
        path = self.config_dir / "literature-search" / ".env"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_cli(*argv):
    """在进程内调用入口函数，返回 (退出码, stdout, stderr)。"""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = script.main(list(argv))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()
