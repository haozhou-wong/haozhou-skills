"""xiaohongshu.py：安装、起停服务、访问间隔、跨进程锁、搜索、详情、扫码登录和二维码识别。

服务用 fake_xiaohongshu_mcp.py 冒充，经 install 装成真二进制，测试用真进程起停它。
"""

import base64
import hashlib
import io
import json
import os
import pathlib
import platform
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zlib
from unittest import mock

from harness import HERE, config, fixture, live_xhs, load_script, run_cli

xhs = load_script("xiaohongshu")

VERSION = config.VERSIONS["xiaohongshu-mcp"]
FAKE = f"#!{sys.executable}\n".encode() + (HERE / "fake_xiaohongshu_mcp.py").read_bytes()
real_time, real_sleep = time.time, time.sleep


class Clock:
    """1 秒以上的 sleep（等访问间隔）不真睡，只把 time.time 往后拨。轮询用的短 sleep 照常真睡，和别的进程对得上时间。"""

    def __init__(self):
        self.offset = 0.0
        self.sleeps = []

    def time(self):
        return real_time() + self.offset

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if seconds >= 1:
            self.offset += seconds
        else:
            real_sleep(seconds)


def release(asset, body):
    """替换 urllib.request.urlopen：从发布页下载固定版本的 asset 时返回 body。"""

    def urlopen(url, timeout=None):
        url = getattr(url, "full_url", url)
        version = config.VERSIONS["xiaohongshu-mcp"]
        assert url == f"https://github.com/xpzouying/xiaohongshu-mcp/releases/download/{version}/{asset}", url
        return io.BytesIO(body)

    return urlopen


def recording(started):
    """替换 subprocess.Popen：照常起进程，并把它记进 started。"""

    class Popen(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            started.append(self)

    return Popen


@unittest.skipUnless(
    (sys.platform, platform.machine()) == ("linux", "x86_64"), "假的 xiaohongshu-mcp 装成 x64 Linux 版、靠 shebang 运行，只在 x64 Linux 上测"
)
class XhsTestCase(unittest.TestCase):
    """配置目录、数据目录和 TMPDIR 换成临时目录，装好假的 xiaohongshu-mcp，替换时钟。

    结束前等起过的进程都退出：login 的后台进程在服务退出后还要删进程号文件，会重建刚被删掉的数据目录。
    """

    asset = "xiaohongshu-mcp-linux-amd64"
    install = True

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = pathlib.Path(root.name)
        (self.root / "tmp").mkdir()
        self.settings = {"events": str(self.root / "events.jsonl"), "fixtures": str(HERE / "fixtures")}
        self.clock = Clock()
        self.started = []
        patches = [
            mock.patch.dict(
                os.environ,
                {
                    "XDG_CONFIG_HOME": str(self.root / "config"),
                    "XDG_DATA_HOME": str(self.root / "data"),
                    "FAKE_XHS": str(self.root / "fake.json"),
                    "TMPDIR": str(self.root / "tmp"),
                },
            ),
            mock.patch("time.time", self.clock.time),
            mock.patch("time.sleep", self.clock.sleep),
            mock.patch("subprocess.Popen", recording(self.started)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.configure()
        self.addCleanup(self.wait_until_quiet)
        if self.install:
            self.run_ok("install", sha256=hashlib.sha256(FAKE).hexdigest())
            self.events_path().unlink()
            self.save_cookies([{"name": "session", "value": "test"}])  # 当作扫码登录过

    def save_cookies(self, cookies):
        """按上游的格式写 cookie 文件，上游只在扫码登录成功时写入 cookie。"""
        path = self.root / "config/travel-planner/xiaohongshu-cookies.json"
        path.write_text(json.dumps({"version": 2, "seed": 1, "cookies": cookies}))

    def configure(self, **settings):
        self.settings.update(settings)
        (self.root / "fake.json").write_text(json.dumps(self.settings, ensure_ascii=False))

    def events_path(self):
        return pathlib.Path(self.settings["events"])

    def events(self, kind=None):
        if not self.events_path().exists():
            return []
        lines = [json.loads(line) for line in self.events_path().read_text(encoding="utf-8").splitlines()]
        return [e for e in lines if kind in (None, e["event"])]

    def cli(self, *argv, sha256=None, body=FAKE):
        with mock.patch.dict(config.SHA256, {self.asset: sha256 or config.SHA256[self.asset]}):
            with mock.patch("urllib.request.urlopen", release(self.asset, body)):
                return run_cli(xhs, *argv)

    def run_ok(self, *argv, **kwargs):
        code, out, err = self.cli(*argv, **kwargs)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def run_error(self, *argv, **kwargs):
        code, out, err = self.cli(*argv, **kwargs)
        self.assertEqual((code, out), (1, ""), err)
        return err

    def reply(self, path, *fixtures, delay=0):
        """接口 path 依次返回这些夹具，最后一个之后一直返回最后一个。"""
        self.configure(**{path: [{"fixture": name, "delay": delay} for name in fixtures]})

    def requests(self, path):
        return [e for e in self.events("request") if e["path"] == path]

    def all_stopped(self):
        return {e["pid"] for e in self.events("start")} <= {e["pid"] for e in self.events("exit")}

    def assert_all_stopped(self):
        self.assertTrue(self.all_stopped(), "有服务没关")

    def wait_until_quiet(self):
        """等脚本和测试起的进程都退出，再等上次被中断的运行留下、由脚本结束的服务也退出。"""
        for proc in self.started:
            proc.wait(20)
        self.wait_for(self.all_stopped, 20)

    def waits(self):
        """脚本等访问间隔的那几次 sleep（轮询用的短 sleep 不算）。"""
        return [s for s in self.clock.sleeps if s >= 1]

    def wait_for(self, condition, timeout=10):
        deadline = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), deadline, "等待超时")
            real_sleep(0.05)


class InstallTest(XhsTestCase):
    install = False

    def binaries(self):
        return sorted(p.relative_to(self.root / "data") for p in (self.root / "data").rglob("xiaohongshu-mcp-*") if p.is_file())

    def test_downloads_the_pinned_binary_and_starts_it_once(self):
        result = self.run_ok("install", sha256=hashlib.sha256(FAKE).hexdigest())

        binary = pathlib.Path(result["binary"])
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(binary.read_bytes(), FAKE)
        self.assertTrue(binary.stat().st_mode & stat.S_IXUSR)
        self.assertIn(VERSION, binary.parts)
        self.assertEqual([e["event"] for e in self.events() if e["event"] != "request"], ["start", "exit"])
        self.assertIsInstance(result["seconds"], int)

    def test_wrong_sha256_installs_nothing(self):
        err = self.run_error("install", sha256="0" * 64)

        self.assertIn("SHA256", err)
        self.assertEqual(self.binaries(), [])
        self.assertEqual(self.events(), [])

    def test_upgrade_removes_the_old_version(self):
        sha256 = hashlib.sha256(FAKE).hexdigest()
        with mock.patch.dict(config.VERSIONS, {"xiaohongshu-mcp": "v2.7.6"}):
            old = self.run_ok("install", sha256=sha256)["binary"]

        new = self.run_ok("install", sha256=sha256)["binary"]

        self.assertNotEqual(old, new)
        self.assertEqual(self.binaries(), [pathlib.Path(new).relative_to(self.root / "data")])

    def test_unsupported_platform(self):
        with mock.patch("platform.machine", return_value="aarch64"):
            err = self.run_error("install")

        self.assertIn("不支持", err)
        self.assertEqual(self.binaries(), [])

    def test_other_commands_ask_for_install_first(self):
        for argv in (["search", "杭州 攻略"], ["detail", "64f1a2b3c4d5e6f7a8b9c0d1", "--xsec-token", "t"], ["login"], ["login-check"]):
            with self.subTest(argv[0]):
                self.assertIn("install", self.run_error(*argv))


SEARCH = "/api/v1/feeds/search"
DETAIL = "/api/v1/feeds/detail"
STATUS = "/api/v1/login/status"


class ServiceTest(XhsTestCase):
    """每次查询起一个只听本机、带随机 token 的服务，查完就关。"""

    def setUp(self):
        super().setUp()
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")

    def test_service_listens_on_localhost_with_a_token_and_is_stopped_afterwards(self):
        self.run_ok("search", "杭州 攻略")

        (start,) = self.events("start")
        self.assertTrue(start["address"].startswith("127.0.0.1:"))
        self.assertTrue(all(e["authorized"] for e in self.requests(SEARCH)))
        self.assertEqual(self.events()[-1]["event"], "exit")

    def test_each_search_starts_its_own_service(self):
        self.run_ok("search", "杭州 攻略")
        self.run_ok("search", "西湖 游船")

        starts = self.events("start")
        self.assertEqual(len(starts), 2)
        self.assert_all_stopped()

    def test_cookie_file_is_private_and_in_the_config_dir(self):
        self.run_ok("search", "杭州 攻略")

        cookies = self.root / "config/travel-planner/xiaohongshu-cookies.json"
        self.assertEqual(self.events("start")[0]["cookies"], str(cookies))
        self.assertEqual(stat.S_IMODE(cookies.stat().st_mode), 0o600)

    def test_tries_another_port_when_binding_fails(self):
        self.configure(bind_failures=1)

        self.run_ok("search", "杭州 攻略")

        first, second = self.events("start")
        self.assertNotEqual(first["address"], second["address"])
        self.assertEqual(len(self.requests(SEARCH)), 1)

    def test_gives_up_after_three_ports(self):
        self.configure(bind_failures=3)

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("服务器启动失败", err)
        self.assertEqual(len(self.events("start")), 3)
        self.assertEqual(self.requests(SEARCH), [])

    def test_service_that_does_not_start_in_time_is_stopped(self):
        self.configure(start_delay=30)

        with mock.patch.object(xhs, "START_TIMEOUT", 0.5):
            err = self.run_error("search", "杭州 攻略")

        self.assertIn("没有启动", err)
        self.assert_all_stopped()

    def test_long_tmpdir_is_replaced_with_a_short_one(self):
        long_tmp = self.root / ("t" * 60)
        long_tmp.mkdir()
        os.environ["TMPDIR"] = str(long_tmp)

        self.run_ok("search", "杭州 攻略")

        tmpdir = self.events("start")[0]["tmpdir"]
        self.assertLessEqual(len(tmpdir), 50)
        self.assertFalse(os.path.exists(tmpdir), "短临时目录用完没删")

    def test_short_tmpdir_is_kept(self):
        os.environ["TMPDIR"] = "/tmp"

        self.run_ok("search", "杭州 攻略")

        self.assertEqual(self.events("start")[0]["tmpdir"], "/tmp")

    def test_service_left_by_an_interrupted_run_is_stopped_next_time(self):
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json", delay=60)
        interrupted = subprocess.Popen([sys.executable, xhs.__file__, "search", "杭州 攻略"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(interrupted.wait)
        self.wait_for(lambda: self.requests(SEARCH))
        interrupted.kill()
        (leftover,) = self.events("start")
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")

        self.run_ok("search", "西湖 游船")

        self.assertIn(leftover["pid"], [e["pid"] for e in self.events("exit")])
        self.assert_all_stopped()


def has_open(pid, path):
    """进程 pid 打开了文件 path，看 Linux 的 /proc。"""
    try:
        return any(os.path.realpath(fd) == str(path) for fd in pathlib.Path(f"/proc/{pid}/fd").iterdir())
    except FileNotFoundError:
        return False


def walk(value):
    """依次给出 value 里所有的键和值。"""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)


class OutputTest(XhsTestCase):
    """内容全给，只去掉图片和视频链接、头像、用户 ID，以及笔记本身 xsecToken 以外的 token。"""

    def setUp(self):
        super().setUp()
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")
        self.reply(DETAIL, "xiaohongshu_detail_hangzhou.json")

    def assert_no_links_or_ids(self, result):
        keys = {k for k, _ in walk(result)}
        self.assertEqual(keys & {"userId", "avatar", "cover", "imageList"}, set())
        self.assertFalse([v for _, v in walk(result) if isinstance(v, str) and "://" in v])

    def test_search_keeps_every_note_with_id_token_title_author_and_counts(self):
        result = self.run_ok("search", "杭州 攻略", "--sort-by", "最多收藏", "--publish-time", "半年内")

        self.assertEqual((result["count"], len(result["feeds"])), (20, 20))
        note = result["feeds"][0]
        self.assertEqual((note["id"], note["xsecToken"]), ("6a929e60000000001f01df94", "ABplaceholderXsecToken0001="))
        self.assertEqual((note["noteCard"]["type"], note["noteCard"]["displayTitle"]), ("video", "杭州景点从夯到拉排名！"))
        self.assertEqual(note["noteCard"]["user"], {"nickname": "用户1", "nickName": "用户1"})
        self.assertEqual(
            note["noteCard"]["interactInfo"],
            {"liked": False, "likedCount": "56302", "sharedCount": "25369", "commentCount": "1626", "collectedCount": "55818", "collected": False},
        )
        self.assert_no_links_or_ids(result)

    def test_search_sends_the_keyword_and_filters(self):
        self.run_ok("search", "杭州 湖滨 杭帮菜 推荐", "--sort-by", "最多收藏", "--publish-time", "半年内")
        self.run_ok("search", "灵隐寺 攻略")

        bodies = [r["body"] for r in self.requests(SEARCH)]
        self.assertEqual(
            bodies,
            [
                {"keyword": "杭州 湖滨 杭帮菜 推荐", "filters": {"sort_by": "最多收藏", "publish_time": "半年内"}},
                {"keyword": "灵隐寺 攻略", "filters": {"sort_by": "综合", "publish_time": "不限"}},
            ],
        )

    def test_unknown_filter_value_is_rejected_before_starting_the_service(self):
        code, _, err = self.cli("search", "灵隐寺", "--publish-time", "一年内")

        self.assertEqual(code, 2)
        self.assertIn("半年内", err)
        self.assertEqual(self.events(), [])

    def test_detail_keeps_the_text_counts_and_all_comments(self):
        result = self.run_ok("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        note = result["note"]
        self.assertEqual(note["title"], "杭州景点从夯到拉排名！")
        self.assertIn("锐评一下杭州各个风很大的景点", note["desc"])
        self.assertIn("#西湖[话题]#", note["desc"])
        self.assertEqual(note["type"], "video")
        self.assertEqual(note["video"], {"capa": {"duration": 162}})
        self.assertEqual(note["xsecToken"], "ABplaceholderXsecToken0001=")
        self.assertEqual(note["interactInfo"]["collectedCount"], "5.6万")
        comments = result["comments"]["list"]
        self.assertEqual(len(comments), 10)
        first = comments[0]
        self.assertTrue(first["content"].startswith("看到评论区漂亮的西溪湿地有被种草到！"))
        self.assertEqual((first["likeCount"], first["ipLocation"], first["showTags"]), ("119", "浙江", ["is_author", "user_top"]))
        self.assertEqual(first["userInfo"], {"nickname": "用户1", "nickName": ""})
        self.assertTrue(first["subComments"][0]["content"].startswith("读书的时候我也这么想"))
        self.assertEqual(comments[8]["ipLocation"], "贵州")
        self.assert_no_links_or_ids(result)

    def test_detail_times_become_beijing_dates(self):
        result = self.run_ok("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        self.assertEqual(result["note"]["time"], "2026-08-29")
        comment = result["comments"]["list"][0]
        # 回复的 1788040043000 是北京时间 08-30 05:47，UTC 还是 08-29
        self.assertEqual((comment["createTime"], comment["subComments"][0]["createTime"]), ("2026-08-29", "2026-08-30"))

    def test_detail_sends_the_note_id_and_token(self):
        self.run_ok("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        self.assertEqual(self.requests(DETAIL)[0]["body"], {"feed_id": "6a929e60000000001f01df94", "xsec_token": "ABplaceholderXsecToken0001="})


class IntervalTest(XhsTestCase):
    """每次搜索或读详情前，等到距上次访问满 20 到 30 秒（随机）。"""

    def setUp(self):
        super().setUp()
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")
        self.reply(DETAIL, "xiaohongshu_detail_hangzhou.json")

    def test_back_to_back_searches_wait_20_to_30_seconds(self):
        self.run_ok("search", "杭州 攻略")
        self.assertEqual(self.waits(), [])

        self.run_ok("search", "西湖 游船")
        self.run_ok("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        waits = self.waits()
        self.assertEqual(len(waits), 2)
        self.assertTrue(all(19 < w <= 30 for w in waits), waits)
        self.assertNotEqual(waits[0], waits[1], "间隔应是随机的")

    def test_no_wait_when_the_last_access_is_long_ago(self):
        self.run_ok("search", "杭州 攻略")
        self.clock.offset += 31

        self.run_ok("search", "西湖 游船")

        self.assertEqual(self.waits(), [])


class LockTest(XhsTestCase):
    """跨进程的锁覆盖等访问间隔、发请求、关服务，几个会话同时用时排队。"""

    def test_a_search_from_another_process_waits_for_the_running_one(self):
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json", delay=1)
        first = subprocess.Popen([sys.executable, xhs.__file__, "search", "杭州 攻略"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(first.wait)
        self.wait_for(lambda: self.requests(SEARCH))

        self.run_ok("search", "西湖 游船")

        (first_exit, second_start, *_) = [e for e in self.events() if e["event"] in ("start", "exit")][1:]
        self.assertEqual((first_exit["event"], second_start["event"]), ("exit", "start"))
        self.assertEqual(len(self.waits()), 1, "第二次搜索还要等访问间隔")


class ErrorTest(XhsTestCase):
    """报错分未登录、安全验证和其他三类。其他错误按访问间隔重试一次，仍失败就查一次登录状态。"""

    def test_never_logged_in_fails_at_once(self):
        self.save_cookies([])
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("未登录", err)
        self.assertEqual(self.events(), [])  # 没起服务，没访问小红书
        self.assertEqual(self.waits(), [])

    def test_not_logged_in(self):
        self.reply(SEARCH, "xiaohongshu_search_login_required.json")

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("未登录", err)
        self.assertIn("login", err)
        self.assertEqual(len(self.requests(SEARCH)), 1)
        self.assert_all_stopped()

    def test_verification_required(self):
        self.reply(SEARCH, "xiaohongshu_search_verification.json")

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("安全验证", err)
        self.assertEqual(len(self.requests(SEARCH)), 1)

    def test_other_error_is_retried_once_after_the_interval(self):
        self.reply(SEARCH, "xiaohongshu_search_timeout.json", "xiaohongshu_search_hangzhou.json")

        self.assertEqual(len(self.run_ok("search", "杭州 攻略")["feeds"]), 20)
        self.assertEqual(len(self.requests(SEARCH)), 2)
        self.assertEqual(len(self.waits()), 1)
        self.assertEqual(self.requests(STATUS), [])

    def test_other_error_twice_and_logged_out_means_not_logged_in(self):
        self.reply(SEARCH, "xiaohongshu_search_timeout.json")
        self.reply(STATUS, "xiaohongshu_login_status_logged_out.json")

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("未登录", err)
        self.assertEqual((len(self.requests(SEARCH)), len(self.requests(STATUS))), (2, 1))
        self.assert_all_stopped()

    def test_other_error_twice_while_logged_in_is_unknown(self):
        self.reply(DETAIL, "xiaohongshu_detail_unavailable.json")
        self.reply(STATUS, "xiaohongshu_login_status_logged_in.json")

        err = self.run_error("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        self.assertIn("当前笔记暂时无法浏览", err)
        self.assertIn("原因不明", err)
        self.assertEqual((len(self.requests(DETAIL)), len(self.requests(STATUS))), (2, 1))

    def test_detail_cannot_tell_login_errors_apart(self):
        self.reply(DETAIL, "xiaohongshu_search_login_required.json", "xiaohongshu_detail_hangzhou.json")

        self.run_ok("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        self.assertEqual(len(self.requests(DETAIL)), 2)

    def test_reply_without_data_counts_as_other_error(self):
        (self.root / "no_data.json").write_text('{"success": true, "message": "ok"}')
        self.reply(SEARCH, str(self.root / "no_data.json"))
        self.reply(STATUS, "xiaohongshu_login_status_logged_in.json")

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("格式不对", err)
        self.assertIn("原因不明", err)
        self.assertEqual((len(self.requests(SEARCH)), len(self.requests(STATUS))), (2, 1))

    def test_unexpected_search_result_is_reported(self):
        (self.root / "no_feeds.json").write_text('{"success": true, "data": {"count": 0}}')
        self.reply(SEARCH, str(self.root / "no_feeds.json"))

        err = self.run_error("search", "杭州 攻略")

        self.assertIn("小红书返回的内容格式不对", err)
        self.assert_all_stopped()

    def test_notes_without_id_or_token_are_reported(self):
        for ids in ({}, {"id": "", "xsecToken": "ABplaceholderXsecToken0001="}, {"id": "6a929e60000000001f01df94", "xsecToken": ""}):
            with self.subTest(ids):
                note = {"modelType": "note", **ids, "noteCard": {"displayTitle": "杭州攻略", "user": {"nickname": "某用户"}}}
                (self.root / "no_ids.json").write_text(json.dumps({"success": True, "data": {"feeds": [note], "count": 1}}, ensure_ascii=False))
                self.reply(SEARCH, str(self.root / "no_ids.json"))

                err = self.run_error("search", "杭州 攻略")

                self.assertIn("小红书返回的内容格式不对", err)

    def test_note_without_text_is_reported(self):
        reply = json.loads(fixture("xiaohongshu_detail_hangzhou.json"))
        del reply["data"]["data"]["note"]["desc"]
        (self.root / "no_desc.json").write_text(json.dumps(reply, ensure_ascii=False))
        self.reply(DETAIL, str(self.root / "no_desc.json"))

        err = self.run_error("detail", "6a929e60000000001f01df94", "--xsec-token", "ABplaceholderXsecToken0001=")

        self.assertIn("小红书返回的内容格式不对", err)

    def test_a_hung_request_is_stopped_and_counts_as_other_error(self):
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json", delay=60)
        self.reply(STATUS, "xiaohongshu_login_status_logged_in.json")

        with mock.patch.object(xhs, "REQUEST_TIMEOUT", 0.5):
            err = self.run_error("search", "杭州 攻略")

        self.assertIn("超过 0.5 秒没有返回", err)
        self.assertEqual(len(self.requests(SEARCH)), 2)
        self.assert_all_stopped()


QRCODE = "/api/v1/login/qrcode"
LOGIN_URL = (
    "https://www.xiaohongshu.com/mobile/login?qrId=1451796269595794&ruleId=4&xhs_code=539202"
    "&timestamp=1796269595808&channel_type=web&component_id=18a9940e3f55801d7d6a981889fbeeb7"
)  # 夹具里那张早已过期的真二维码，用 zxing-cpp 解出的内容


def qr_png():
    return base64.b64decode(json.loads(fixture("xiaohongshu_login_qrcode.json"))["data"]["img"].split(",", 1)[1])


def text_to_grid(lines, light_background=False):
    """把文字二维码转回小方格，去掉四周 4 格留白，True 表示深色。"""
    halves = {"█": (True, True), "▀": (True, False), "▄": (False, True), " ": (False, False)}
    rows = []
    for line in lines:
        top, bottom = zip(*(halves[c] for c in line))
        rows += [list(top), list(bottom)]
    size = len(rows[0]) - 8
    return [[ink if light_background else not ink for ink in row[4:-4]] for row in rows[4 : 4 + size]]


def png_of(grid, scale=3):
    """把小方格画成 8 位灰度 PNG，四周留 4 格白边。"""
    n = len(grid) + 8
    pixels = [[0 if 4 <= y < n - 4 and 4 <= x < n - 4 and grid[y - 4][x - 4] else 255 for x in range(n)] for y in range(n)]
    raw = b"".join(b"\0" + bytes(v for v in row for _ in range(scale)) for row in pixels for _ in range(scale))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", n * scale, n * scale, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class QrTest(unittest.TestCase):
    """二维码识别只用标准库：读 PNG、采样小方格、解码，并用纠错码校验。"""

    def setUp(self):
        self.grid = xhs.qr_modules(qr_png())

    def test_decodes_the_login_url(self):
        self.assertEqual(len(self.grid), 53)
        self.assertEqual(xhs.qr_decode(self.grid), LOGIN_URL)

    def test_text_turns_back_into_the_same_modules(self):
        for light_background in (False, True):
            with self.subTest(light_background=light_background):
                lines = xhs.qr_text(self.grid, light_background)

                self.assertEqual({len(line) for line in lines}, {61})
                self.assertEqual(text_to_grid(lines, light_background), self.grid)

    def test_dark_background_version_draws_the_light_modules(self):
        dark, light = xhs.qr_text(self.grid), xhs.qr_text(self.grid, light_background=True)

        self.assertEqual(dark[0], "█" * 61)  # 留白是浅色，画满
        self.assertEqual(light[0], " " * 61)
        flip = str.maketrans("█▀▄ ", " ▄▀█")
        self.assertEqual([line.translate(flip) for line in dark], light)

    def test_one_flipped_module_fails_the_error_correction_check(self):
        n = len(self.grid)
        self.grid[n - 1][n - 1] = not self.grid[n - 1][n - 1]  # 右下角放的是数据

        self.assertIsNone(xhs.qr_decode(self.grid))

    def test_modules_survive_a_png_round_trip(self):
        self.assertEqual(xhs.qr_modules(png_of(self.grid)), self.grid)


class LoginTest(XhsTestCase):
    """login 在后台起服务、取二维码后立即返回，login-check 以服务日志里的“cookies 已保存”为准。"""

    def setUp(self):
        super().setUp()
        self.reply(QRCODE, "xiaohongshu_login_qrcode.json")
        patch = mock.patch.object(xhs, "LOGIN_WINDOW", 3)  # 测试里不等 5 分钟
        patch.start()
        self.addCleanup(patch.stop)

    def test_login_gives_the_link_the_text_qr_and_a_private_png_and_returns_at_once(self):
        result = self.run_ok("login")

        self.assertEqual(result["url"], LOGIN_URL)
        self.assertEqual(text_to_grid(result["qr"]), xhs.qr_modules(qr_png()))
        png = pathlib.Path(result["png"])
        self.assertEqual(png.read_bytes(), qr_png())
        self.assertEqual(stat.S_IMODE(png.stat().st_mode), 0o600)
        self.assertEqual(len(self.events("start")), 1)
        self.assertFalse(self.all_stopped(), "等扫码时服务应该还开着")

    def test_text_qr_is_printed_one_line_per_row(self):
        code, out, _ = self.cli("login")

        self.assertEqual(code, 0)
        self.assertIn("\n  \"" + "█" * 61 + "\",\n", out)

    def test_light_flag_gives_the_light_background_version(self):
        lines = self.run_ok("login", "--light")["qr"]

        self.assertEqual(text_to_grid(lines, light_background=True), xhs.qr_modules(qr_png()))

    def test_broken_qr_gives_only_the_text_version(self):
        grid = xhs.qr_modules(qr_png())
        grid[-1][-1] = not grid[-1][-1]
        broken = {"success": True, "data": {"timeout": "4m0s", "is_logged_in": False, "img": "data:image/png;base64," + base64.b64encode(png_of(grid)).decode()}}
        (self.root / "broken.json").write_text(json.dumps(broken))
        self.configure(fixtures=str(self.root))
        self.reply(QRCODE, "broken.json")

        result = self.run_ok("login")

        self.assertNotIn("url", result)
        self.assertEqual(text_to_grid(result["qr"]), grid)

    def test_already_logged_in(self):
        self.reply(QRCODE, "xiaohongshu_login_qrcode_logged_in.json")

        self.assertEqual(self.run_ok("login"), {"logged_in": True, "message": "已登录"})
        self.wait_for(self.all_stopped)

    def test_qrcode_failure_is_reported(self):
        self.reply(QRCODE, "xiaohongshu_login_qrcode_failed.json")

        self.assertIn("取登录二维码失败", self.run_error("login"))

    def test_login_check_after_the_scan(self):
        self.configure(scan_after=0.5)
        png = pathlib.Path(self.run_ok("login")["png"])
        self.wait_for(lambda: self.events("scan"))

        self.assertEqual(self.run_ok("login-check"), {"logged_in": True})
        self.assert_all_stopped()
        self.assertFalse(png.exists())

    def test_login_check_before_the_scan(self):
        self.run_ok("login")

        result = self.run_ok("login-check")

        self.assertFalse(result["logged_in"])
        self.assertIn("还没检测到", result["message"])

    def test_service_closes_by_itself_when_the_window_ends(self):
        png = pathlib.Path(self.run_ok("login")["png"])

        self.wait_for(self.all_stopped)
        result = self.run_ok("login-check")

        self.assertFalse(result["logged_in"])
        self.assertIn("重新运行 login", result["message"])
        self.assertFalse(png.exists())

    def test_login_check_without_a_login(self):
        self.assertIn("先运行 login", self.run_error("login-check"))

    def test_a_new_login_replaces_the_pending_one(self):
        first = pathlib.Path(self.run_ok("login")["png"])

        second = pathlib.Path(self.run_ok("login")["png"])

        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        first_service, second_service = self.events("start")
        self.assertIn(first_service["pid"], [e["pid"] for e in self.events("exit")])

    def test_login_check_leaves_a_newer_login_alone(self):
        self.configure(scan_after=0.5)
        self.run_ok("login")
        self.wait_for(lambda: self.events("scan"))
        self.wait_for(self.all_stopped)
        import fcntl  # Windows 没有，测试类只在 Linux 上运行

        lock = self.root / "data/travel-planner/xiaohongshu.lock"
        newer = {}
        with open(lock, "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # 另一个会话正占着锁
            check = subprocess.Popen([sys.executable, xhs.__file__, "login-check"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.wait_for(lambda: has_open(check.pid, lock))  # login-check 读完了这次登录，在等锁
            started = len(self.started)
            thread = threading.Thread(target=lambda: newer.update(result=self.cli("login")))
            thread.start()
            self.wait_for(lambda: len(self.started) > started)  # 新的 login 记下了自己，起了后台进程
        thread.join(30)
        check.wait(30)

        code, out, err = newer["result"]
        self.assertEqual(code, 0, err)
        self.assertIn("png", json.loads(out))
        code, _, err = self.cli("login-check")
        self.assertEqual(code, 0, err)

    def test_a_new_login_between_the_check_and_the_cleanup_survives(self):
        self.configure(scan_after=0.5)
        self.run_ok("login")
        self.wait_for(lambda: self.events("scan"))
        self.wait_for(self.all_stopped)
        reads, newer = [], []
        real_state = xhs.login_state

        def racing_state():
            """login-check 第二次读登录状态（结束这次登录前核对）时，另一个会话正好运行了新的 login。"""
            state = real_state()
            reads.append(state)
            if len(reads) == 2:
                newer.append(subprocess.Popen([sys.executable, xhs.__file__, "login"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
                deadline = time.monotonic() + 3
                while real_state().get("session") in (None, state["session"]) and time.monotonic() < deadline:
                    real_sleep(0.05)
            return state

        with mock.patch.object(xhs, "login_state", racing_state):
            self.assertEqual(self.run_ok("login-check"), {"logged_in": True})
        out, err = newer[0].communicate(timeout=60)

        self.assertEqual(newer[0].returncode, 0, err)
        self.assertIn("png", json.loads(out))

    def test_search_waits_until_the_login_window_ends_and_login_is_not_an_access(self):
        self.reply(SEARCH, "xiaohongshu_search_hangzhou.json")
        self.run_ok("login")

        self.run_ok("search", "杭州 攻略")

        login_exit, search_start = [e for e in self.events() if e["event"] in ("start", "exit")][1:3]
        self.assertEqual((login_exit["event"], search_start["event"]), ("exit", "start"))
        self.assertEqual(self.waits(), [])


@live_xhs
class LiveTest(unittest.TestCase):
    """要事先装好并登录。两次查询之间按访问间隔等 20 到 30 秒。"""

    def test_search_then_read_the_first_note(self):
        code, out, err = run_cli(xhs, "search", "杭州 攻略")
        self.assertEqual(code, 0, err)
        note = json.loads(out)["feeds"][0]
        self.assertTrue(note["id"] and note["xsecToken"] and note["noteCard"]["displayTitle"])
        self.assertIn("collectedCount", note["noteCard"]["interactInfo"])

        code, out, err = run_cli(xhs, "detail", note["id"], "--xsec-token", note["xsecToken"])
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertTrue(result["note"]["desc"])
        self.assertRegex(result["note"]["time"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIsInstance(result["comments"]["list"], list)


if __name__ == "__main__":
    unittest.main()
