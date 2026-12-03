# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""小红书：经固定版本的 xiaohongshu-mcp 搜索笔记、读详情，扫码登录。用法见 --help。"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import pathlib
import platform
import random
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import config

NAME = "xiaohongshu-mcp"
RELEASE = "https://github.com/xpzouying/xiaohongshu-mcp/releases/download/{version}/{asset}"
PLATFORMS = {("darwin", "arm64"): "darwin-arm64", ("linux", "x86_64"): "linux-amd64", ("win32", "amd64"): "windows-amd64"}
# 超时（秒）
START_TIMEOUT = 15
REQUEST_TIMEOUT = 90  # 搜索和详情
STATUS_TIMEOUT = 60  # 查登录状态，上游打开页面最多等 30 秒
INSTALL_TIMEOUT = 30 * 60  # 第一次启动要下载并解压约 150 MB 的浏览器，下载失败时上游重试 3 次
STOP_TIMEOUT = 10  # 上游收到 SIGTERM 后最多等 5 秒
BEIJING = datetime.timezone(datetime.timedelta(hours=8))
INTERVAL = (20, 30)  # 两次访问之间至少隔这么多秒，每次在范围内随机取
SEARCH = "/api/v1/feeds/search"
# 上游只有搜索接口能认出这两种情况，写在 details 里
LOGIN_REQUIRED = "未登录或登录态已失效"
VERIFICATION_REQUIRED = "小红书要求安全验证"
NOT_LOGGED_IN = "小红书未登录或登录已失效，按登录流程运行 login，请用户扫码后再查"
# 只连本机的服务，不走环境变量里的代理
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SourceError(Exception):
    pass


class ApiError(Exception):
    """xiaohongshu-mcp 的接口报错或超时，消息是上游的 details。"""


def data_dir() -> pathlib.Path:
    """$XDG_DATA_HOME/travel-planner，未设置时为 ~/.local/share/travel-planner，放二进制和起停服务的状态。"""
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    path = pathlib.Path(base) / "travel-planner"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def binary_path() -> pathlib.Path:
    """当前平台、固定版本的二进制应在的位置。平台不支持时抛出 SourceError。"""
    system, machine = sys.platform, platform.machine().lower()
    if (system, machine) not in PLATFORMS:
        raise SourceError(f"小红书工具不支持当前平台（{system} {machine}），只支持 Apple 芯片的 macOS 和 x64 的 Windows、Linux")
    asset = f"{NAME}-{PLATFORMS[system, machine]}" + (".exe" if system == "win32" else "")
    return data_dir() / NAME / config.VERSIONS[NAME] / asset


def installed() -> pathlib.Path:
    path = binary_path()
    if not path.exists():
        raise SourceError(f"小红书工具还没装好，先运行 install（xiaohongshu-mcp {config.VERSIONS[NAME]}）")
    return path


def cookie_file() -> pathlib.Path:
    """事先建好只有本人可读写的 cookie 文件，上游写入时保留这个权限。"""
    path = config.config_dir() / "xiaohongshu-cookies.json"
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    path.chmod(0o600)
    return path


@contextlib.contextmanager
def locked():
    """跨进程的锁，进程退出时由系统释放。拿到锁后先结束上次没关的服务。"""
    with open(data_dir() / "xiaohongshu.lock", "a+") as f:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # 等 10 秒仍拿不到时报错，接着等
                    break
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        stop_leftover()
        yield


def pid_file() -> pathlib.Path:
    return data_dir() / "xiaohongshu.pid"


def command_of(pid: int) -> str:
    if os.name == "nt":
        argv = ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]
    else:
        argv = ["ps", "-p", str(pid), "-o", "command="]
    return subprocess.run(argv, capture_output=True, text=True).stdout


def stop_leftover():
    """上次调用被强行中断时服务可能没关。只结束记下的那个进程，并先确认它还是 xiaohongshu-mcp，以免进程号已被别的进程复用。"""
    try:
        pid = int(pid_file().read_text())
    except (FileNotFoundError, ValueError):
        return
    if NAME in command_of(pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)  # Windows 上这一步直接结束进程
            if os.name != "nt":
                deadline = time.monotonic() + STOP_TIMEOUT
                while time.monotonic() < deadline:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                os.kill(pid, signal.SIGKILL)
    pid_file().unlink()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tail(path: pathlib.Path, lines: int = 5) -> str:
    return " | ".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


class Service:
    """一个只监听 127.0.0.1、带随机 token 的 xiaohongshu-mcp 进程。"""

    def __init__(self, log: pathlib.Path, timeout: float | None = None):
        """起服务，等到 /health 有响应。timeout 默认为 START_TIMEOUT。"""
        binary = installed()
        self.log = log
        self.token = secrets.token_urlsafe(32)
        env = dict(os.environ, COOKIES_PATH=str(cookie_file()), AUTH_TOKEN=self.token)
        self.tmp = None
        # Chromium 的 SingletonSocket 在 TMPDIR 下，Unix 套接字路径限 104 到 108 字节，TMPDIR 太长时浏览器起不来
        if os.name != "nt" and len(os.environ.get("TMPDIR", "")) > 50:
            self.tmp = env["TMPDIR"] = tempfile.mkdtemp(prefix="xhs-", dir="/tmp")
        for _ in range(3):  # 端口被占时换一个
            self.port = free_port()
            with open(log, "wb") as out:
                self.proc = subprocess.Popen(
                    [str(binary), "-port", f"127.0.0.1:{self.port}"],
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=data_dir(),
                )
            pid_file().write_text(str(self.proc.pid))
            try:
                if self.wait_healthy(timeout or START_TIMEOUT):
                    return
            except BaseException:
                self.stop()
                raise
        self.stop()
        raise SourceError(f"xiaohongshu-mcp 换了 3 个端口都没能启动：{tail(log)}")

    def wait_healthy(self, timeout: float) -> bool:
        """等到 /health 有响应时返回 True，端口被占而退出时返回 False，其他情况抛出 SourceError。"""
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None:
            try:
                with LOCAL.open(f"http://127.0.0.1:{self.port}/health", timeout=1):
                    return True
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise SourceError(f"xiaohongshu-mcp 超过 {timeout} 秒没有启动：{tail(self.log)}")
            time.sleep(0.1)
        if "服务器启动失败" in tail(self.log):
            return False
        raise SourceError(f"xiaohongshu-mcp 启动后退出了（退出码 {self.proc.returncode}）：{tail(self.log)}")

    def call(self, path: str, body: dict | None = None, timeout: float | None = None):
        """调一个接口，返回 data。出错或超时（默认 REQUEST_TIMEOUT）时抛出 ApiError。"""
        timeout = timeout or REQUEST_TIMEOUT
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=None if body is None else json.dumps(body, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with LOCAL.open(req, timeout=timeout) as resp:
                return json.load(resp)["data"]
        except urllib.error.HTTPError as e:
            # 上游出错时返回 HTTP 500 加 {"error","code","details"}
            try:
                error = json.load(e)
            except ValueError:
                error = {}
            raise ApiError(error.get("details") or error.get("error") or f"HTTP {e.code}") from None
        except OSError as e:
            raise ApiError(f"超过 {timeout:g} 秒没有返回" if "timed out" in str(e) else str(e)) from None

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        pid_file().unlink(missing_ok=True)
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stop()


def download(binary: pathlib.Path):
    """下载固定版本的二进制并校验 SHA256，不符时删掉下载的文件。网络错误重试 1 次。"""
    url = RELEASE.format(version=config.VERSIONS[NAME], asset=binary.name)
    binary.parent.mkdir(parents=True, exist_ok=True)
    part = binary.with_name(binary.name + ".part")
    for retry in (True, False):
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    digest.update(chunk)
                    out.write(chunk)
            break
        except OSError as e:
            part.unlink(missing_ok=True)
            if not retry:
                raise SourceError(f"下载 {url} 失败：{e}") from None
            time.sleep(1)
    if digest.hexdigest() != config.SHA256[binary.name]:
        part.unlink()
        raise SourceError(f"下载的 {binary.name} 与 config.py 里固定的 SHA256 不符，已删除。可能没下载完整，稍后重试")
    part.chmod(0o755)
    part.replace(binary)


def install(args) -> dict:
    started = time.monotonic()
    binary = binary_path()
    with locked():
        if not binary.exists():
            download(binary)
        print("note: 正在启动一次 xiaohongshu-mcp，第一次会下载并解压它自带的浏览器", file=sys.stderr)
        with Service(data_dir() / "xiaohongshu.log", INSTALL_TIMEOUT):
            pass
        for old in binary.parents[1].iterdir():
            if old != binary.parent:
                shutil.rmtree(old)
    return {"version": config.VERSIONS[NAME], "binary": str(binary), "seconds": round(time.monotonic() - started)}


def wait_turn(last_access: pathlib.Path):
    try:
        last = float(last_access.read_text())
    except (FileNotFoundError, ValueError):
        return
    wait = last + random.uniform(*INTERVAL) - time.time()
    if wait > 0:
        time.sleep(wait)


def read(path: str, body: dict) -> dict:
    """搜索或读详情：等访问间隔，起服务，调接口，关服务，都在锁里。

    搜索报未登录或安全验证时直接报错。其他错误（包括详情的所有报错）等访问间隔后重试 1 次，仍失败就查一次登录状态。
    """
    last_access = data_dir() / "xiaohongshu-last-access"
    log = data_dir() / "xiaohongshu.log"
    with locked():
        for retry in (True, False):
            wait_turn(last_access)
            with Service(log) as service:
                try:
                    return service.call(path, body)
                except ApiError as e:
                    error = e
                finally:
                    last_access.write_text(str(time.time()))
            if path == SEARCH and LOGIN_REQUIRED in str(error):
                raise SourceError(NOT_LOGGED_IN)
            if path == SEARCH and VERIFICATION_REQUIRED in str(error):
                raise SourceError("小红书要求安全验证。停下告诉用户，建议过一段时间再试，或运行 login 重新扫码")
        with Service(log) as service:
            try:
                logged_in = service.call("/api/v1/login/status", timeout=STATUS_TIMEOUT)["is_logged_in"]
            except ApiError as e:
                raise SourceError(f"小红书读取失败，重试 1 次仍失败：{error}。查登录状态也失败：{e}") from None
    if not logged_in:
        raise SourceError(NOT_LOGGED_IN)
    raise SourceError(f"小红书读取失败，重试 1 次仍失败：{error}。登录状态正常，原因不明，停下请用户决定")


def strip(item: dict, user: str):
    """去掉作者的用户 ID 和头像。视频只留时长，其余是播放链接、封面文件和编码参数。"""
    item[user] = {k: v for k, v in item[user].items() if k not in ("userId", "avatar")}
    if item.get("video"):
        item["video"] = {"capa": item["video"]["capa"]}


def date_of(ms: int) -> str:
    """上游的毫秒时间戳转成北京时间的日期。"""
    return datetime.datetime.fromtimestamp(ms / 1000, BEIJING).date().isoformat()


def search(args) -> dict:
    body = {"keyword": args.keyword, "filters": {"sort_by": args.sort_by, "publish_time": args.publish_time}}
    data = read(SEARCH, body)
    for feed in data["feeds"]:
        feed["noteCard"].pop("cover", None)
        strip(feed["noteCard"], "user")
    return data


def detail(args) -> dict:
    data = read("/api/v1/feeds/detail", {"feed_id": args.feed_id, "xsec_token": args.xsec_token})["data"]
    note = data["note"]
    note.pop("imageList", None)
    strip(note, "user")
    note["time"] = date_of(note["time"])
    comments = list(data["comments"]["list"] or [])
    for comment in comments:  # 楼中楼回复和一级评论结构相同
        strip(comment, "userInfo")
        comment["createTime"] = date_of(comment["createTime"])
        comments += comment.get("subComments") or []
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="xiaohongshu.py", description="搜索小红书笔记、读详情，扫码登录。")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("install", help="下载固定版本的 xiaohongshu-mcp 并启动一次，第一次要下载约 150 MB 的浏览器")
    command.set_defaults(run=install)
    command = commands.add_parser("search", help="搜索笔记，返回第一页的全部笔记")
    command.add_argument("keyword", help="搜索词")
    command.add_argument("--sort-by", choices=["综合", "最新", "最多点赞", "最多评论", "最多收藏"], default="综合", help="排序，默认综合")
    command.add_argument("--publish-time", choices=["不限", "一天内", "一周内", "半年内"], default="不限", help="发布时间，默认不限")
    command.set_defaults(run=search)
    command = commands.add_parser("detail", help="读一篇笔记的正文和首屏评论")
    command.add_argument("feed_id", help="笔记 ID，即搜索结果里的 id")
    command.add_argument("--xsec-token", required=True, help="搜索结果里同一篇笔记的 xsecToken")
    command.set_defaults(run=detail)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
