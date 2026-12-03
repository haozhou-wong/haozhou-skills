# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""小红书：经固定版本的 xiaohongshu-mcp 搜索笔记、读详情，扫码登录。用法见 --help。"""

from __future__ import annotations

import argparse
import base64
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
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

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
QRCODE_TIMEOUT = 60
LOGIN_WINDOW = 5 * 60  # 登录时服务开这么久，上游的二维码 4 分钟内有效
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


def has_cookies() -> bool:
    """cookie 文件里有没有 cookie。上游只在扫码登录成功时写入 cookie，一个也没有就是从没登录过。

    没登录时搜索要等到超时才失败（实测连重试和查登录状态约 3 分半），这里先判断，不访问小红书。
    """
    try:
        saved = json.loads(cookie_file().read_text(encoding="utf-8") or "[]")
    except ValueError:
        return True  # 读不懂的格式交给上游判断
    return bool(saved.get("cookies") if isinstance(saved, dict) else saved)


@contextlib.contextmanager
def file_lock(path: pathlib.Path):
    """以 path 为锁文件的跨进程独占锁，进程退出时由系统释放。"""
    with open(path, "a+") as f:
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
        yield


@contextlib.contextmanager
def locked():
    """覆盖起停服务和访问的锁。拿到锁后先结束上次没关的服务。"""
    with file_lock(data_dir() / "xiaohongshu.lock"):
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
        except (ValueError, KeyError, TypeError):
            raise ApiError("返回的内容格式不对，不是带 data 的 JSON") from None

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
    installed()
    if not has_cookies():
        raise SourceError(NOT_LOGGED_IN)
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
    feeds = data["feeds"]
    if not (isinstance(feeds, list) and all(isinstance(feed.get(key), str) and feed[key] for feed in feeds for key in ("id", "xsecToken"))):
        raise SourceError("小红书返回的内容格式不对，笔记没有 id 或 xsecToken，可能是 xiaohongshu-mcp 的接口改了")
    for feed in feeds:
        feed["noteCard"].pop("cover", None)
        strip(feed["noteCard"], "user")
    return data


def detail(args) -> dict:
    data = read("/api/v1/feeds/detail", {"feed_id": args.feed_id, "xsec_token": args.xsec_token})["data"]
    note = data["note"]
    if not isinstance(note.get("desc"), str):
        raise SourceError("小红书返回的内容格式不对，笔记没有正文 desc，可能是 xiaohongshu-mcp 的接口改了")
    note.pop("imageList", None)
    strip(note, "user")
    note["time"] = date_of(note["time"])
    comments = list(data["comments"]["list"] or [])
    for comment in comments:  # 楼中楼回复和一级评论结构相同
        strip(comment, "userInfo")
        comment["createTime"] = date_of(comment["createTime"])
        comments += comment.get("subComments") or []
    return data


# ---- 二维码：读 PNG、采样小方格、解码、画成文字 ----

# 每块纠错码字数和块数，按纠错等级 L、M、Q、H 和版本 1 到 40 排列，取自 QR 码标准（ISO/IEC 18004）的表 9
ECC_PER_BLOCK = (
    (7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    (10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),
    (13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    (17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
)
BLOCKS = (
    (1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25),
    (1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49),
    (1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),
    (1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),
)
# 数据段的模式 → 字符数字段的位数，按版本 1–9、10–26、27–40 分
SEGMENTS = {1: (10, 12, 14), 2: (9, 11, 13), 4: (8, 16, 16)}
ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
LEVELS = {1: 0, 0: 1, 3: 2, 2: 3}  # 格式信息里的纠错等级位 → 上面两张表的行（L、M、Q、H）
MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def read_png(data: bytes):
    """读不隔行扫描的 PNG，返回宽、高和判断像素 (x, y) 是否为深色的函数。透明的像素算浅色。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    pos, idat, palette, alpha = 8, b"", None, b""
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = [body[i : i + 3] for i in range(0, len(body), 3)]
        elif kind == b"tRNS":
            alpha = body
        elif kind == b"IDAT":
            idat += body
    if interlace:
        raise ValueError("不支持隔行扫描的 PNG")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    bpp = max(1, depth * channels // 8)  # 解过滤时向左看的字节数
    stride = (width * depth * channels + 7) // 8
    raw = zlib.decompress(idat)
    rows, prev = [], bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind, line = raw[start], bytearray(raw[start + 1 : start + 1 + stride])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if kind == 1:
                line[i] = (line[i] + a) & 255
            elif kind == 2:
                line[i] = (line[i] + b) & 255
            elif kind == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line

    def dark(x: int, y: int) -> bool:
        line = rows[y]
        if depth < 8:
            per = 8 // depth
            values = [(line[x // per] >> (8 - depth * (x % per + 1))) & ((1 << depth) - 1)]
            if color == 0:
                values = [values[0] * 255 // ((1 << depth) - 1)]
        else:
            step = depth // 8  # 16 位深度只看高位字节
            values = [line[(x * channels + k) * step] for k in range(channels)]
        if color == 3:
            index = values[0]
            values = [*palette[index], alpha[index] if index < len(alpha) else 255]
        if len(values) in (2, 4) and values[-1] < 128:
            return False
        rgb = values[:3] if len(values) >= 3 else values * 3
        return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2] < 128

    return width, height, dark


def qr_modules(png: bytes) -> list[list[bool]]:
    """在二维码图片里采样每个小方格的中心，返回 True 表示深色。"""
    width, height, dark = read_png(png)
    points = [(x, y) for y in range(height) for x in range(width) if dark(x, y)]
    if not points:
        raise ValueError("图里没有二维码")
    x0, x1 = min(x for x, _ in points), max(x for x, _ in points)
    y0 = min(y for _, y in points)
    run = 0
    while x0 + run <= x1 and dark(x0 + run, y0):
        run += 1
    n = round((x1 - x0 + 1) / (run / 7))  # 左上角定位图案的上边是 7 个小方格宽
    size = (x1 - x0 + 1) / n  # 小方格的边长常不是整数像素，按整体宽度重算
    return [[dark(int(x0 + (i + 0.5) * size), int(y0 + (j + 0.5) * size)) for i in range(n)] for j in range(n)]


def gf_mul(x: int, y: int) -> int:
    """GF(256) 上的乘法，本原多项式 0x11D。"""
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def function_modules(version: int) -> list[list[bool]]:
    """定位、分隔、定时、校正图案和格式、版本信息占的小方格，其余放数据。"""
    n = version * 4 + 17
    taken = [[False] * n for _ in range(n)]

    def mark(x0, y0, w, h):
        for y in range(y0, y0 + h):
            for x in range(x0, x0 + w):
                taken[y][x] = True

    for i in range(n):
        taken[6][i] = taken[i][6] = True
    mark(0, 0, 9, 9)
    mark(n - 8, 0, 8, 9)
    mark(0, n - 8, 9, 8)
    if version > 1:
        count = version // 7 + 2
        step = (version * 8 + count * 3 + 5) // (count * 4 - 4) * 2
        centers = [6] + [n - 7 - i * step for i in reversed(range(count - 1))]
        for cy in centers:
            for cx in centers:
                if (cx, cy) not in ((6, 6), (6, centers[-1]), (centers[-1], 6)):
                    mark(cx - 2, cy - 2, 5, 5)
    if version >= 7:
        mark(n - 11, 0, 3, 6)
        mark(0, n - 11, 6, 3)
    return taken


def qr_decode(grid: list[list[bool]]) -> str | None:
    """解出二维码的内容，支持数字、字母数字和字节三种模式。格式信息不对、纠错码校验不通过或有不支持的模式时返回 None。"""
    n = len(grid)
    version, rest = divmod(n - 17, 4)
    if rest or not 1 <= version <= 40:
        return None
    first = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
    second = [(n - 1 - i, 8) for i in range(8)] + [(8, n - 15 + i) for i in range(8, 15)]
    for cells in (first, second):
        bits = sum(grid[y][x] << i for i, (x, y) in enumerate(cells))
        info = (bits ^ 0x5412) >> 10
        rem = info
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        if ((info << 10 | rem) ^ 0x5412) == bits:
            break
    else:
        return None
    level, mask = LEVELS[info >> 3], MASKS[info & 7]

    taken = function_modules(version)
    bits = []
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        upward = (right + 1) & 2 == 0
        for vert in range(n):
            y = n - 1 - vert if upward else vert
            for x in (right, right - 1):
                if not taken[y][x]:
                    bits.append(grid[y][x] ^ mask(x, y))
        right -= 2
    codewords = [int("".join("01"[b] for b in bits[i : i + 8]), 2) for i in range(0, len(bits) - 7, 8)]

    count, ecc = BLOCKS[level][version - 1], ECC_PER_BLOCK[level][version - 1]
    short = len(codewords) // count - ecc  # 短块的数据码字数，长块多 1 个
    lengths = [short] * (count - len(codewords) % count) + [short + 1] * (len(codewords) % count)
    blocks = [[] for _ in range(count)]
    words = iter(codewords)
    for i in range(short + 1):
        for block, length in zip(blocks, lengths):
            if i < length:
                block.append(next(words))
    for _ in range(ecc):
        for block in blocks:
            block.append(next(words))
    for block in blocks:
        for k in range(ecc):  # 码字多项式在 α^0 到 α^(ecc-1) 处的值都为 0 才没有错
            root = 1
            for _ in range(k):
                root = gf_mul(root, 2)
            value = 0
            for word in block:
                value = gf_mul(value, root) ^ word
            if value:
                return None

    data = "".join(f"{word:08b}" for block, length in zip(blocks, lengths) for word in block[:length])
    group = 0 if version <= 9 else 1 if version <= 26 else 2
    text, pos = "", 0

    def take(width: int) -> int:
        nonlocal pos
        if pos + width > len(data):
            raise ValueError("数据不够长")
        pos += width
        return int(data[pos - width : pos], 2)

    try:
        while pos + 4 <= len(data):
            mode = take(4)
            if mode == 0:  # 结束符
                break
            count = take(SEGMENTS[mode][group])
            if mode == 1:  # 数字，每 3 位一组
                for i in range(0, count, 3):
                    digits = min(3, count - i)
                    text += str(take((4, 7, 10)[digits - 1])).zfill(digits)
            elif mode == 2:  # 字母数字，每 2 个一组
                for i in range(0, count, 2):
                    value = take(11 if count - i > 1 else 6)
                    text += ALPHANUMERIC[value // 45] + ALPHANUMERIC[value % 45] if count - i > 1 else ALPHANUMERIC[value]
            else:  # 字节
                text += bytes(take(8) for _ in range(count)).decode()
    except (KeyError, IndexError, ValueError):  # 不认识的模式、超出范围的值、不是 UTF-8
        return None
    return text


def qr_text(grid: list[list[bool]], light_background: bool = False) -> list[str]:
    """用半格字符画二维码，四周留 4 格空白，一行字符画两行小方格。

    默认是深色背景终端用的版本：浅色小方格画成字符，深色小方格留空，让终端背景充当深色。
    """
    quiet = 4
    n = len(grid) + 2 * quiet
    blank = [False] * n
    cells = [blank] * quiet + [[False] * quiet + row + [False] * quiet for row in grid] + [blank] * (quiet + 1)
    chars = {(True, True): "█", (True, False): "▀", (False, True): "▄", (False, False): " "}
    drawn = (lambda dark: dark) if light_background else (lambda dark: not dark)
    return ["".join(chars[drawn(cells[y][x]), drawn(cells[y + 1][x])] for x in range(n)) for y in range(0, n, 2)]


# ---- 登录 ----
# login 在后台起一个 login-session 进程，由它在锁里起服务、取二维码、等扫码，到时或扫码有结果后关服务。
# 两者经 xiaohongshu-login.json 交换状态，login-check 读服务日志判断是否登上。

LOGIN_SAVED = "cookies 已保存"
LOGIN_ENDED = ("保存 cookies 失败", "未检测到扫码")  # 上游的登录会话结束，不会再有结果


def login_files() -> tuple[pathlib.Path, pathlib.Path]:
    return data_dir() / "xiaohongshu-login.json", data_dir() / "xiaohongshu-login.log"


def login_state() -> dict:
    try:
        return json.loads(login_files()[0].read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_login_state(state: dict):
    path = login_files()[0]
    part = path.with_suffix(".part")
    part.write_text(json.dumps(state))
    part.replace(path)


def state_lock():
    """改登录状态文件时拿的锁，核对是哪次登录和改文件之间不让别的进程插进来。"""
    return file_lock(data_dir() / "xiaohongshu-login.lock")


def update_login_state(session: str, **fields):
    """只改本次登录的状态，已被新的 login 取代时不动。"""
    with state_lock():
        state = login_state()
        if state.get("session") == session:
            save_login_state({**state, **fields})


def end_login(state: dict):
    if state.get("png"):
        pathlib.Path(state["png"]).unlink(missing_ok=True)
    with state_lock():
        if login_state().get("session") == state.get("session"):  # 已被新的 login 取代时不动它的状态
            login_files()[0].unlink(missing_ok=True)


def login(args) -> dict:
    installed()
    end_login(login_state())
    session = secrets.token_hex(8)
    with state_lock():
        save_login_state({"session": session, "status": "starting"})
    detach = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    helper = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "login-session", session, str(LOGIN_WINDOW)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detach,
    )
    while login_state().get("status") == "starting" and helper.poll() is None:
        time.sleep(0.2)
    state = login_state()
    if state.get("session") != session:
        raise SourceError("这次登录被另一次 login 取代了")
    if state.get("status") == "logged_in":
        end_login(state)
        return {"logged_in": True, "message": "已登录"}
    if state.get("status") != "waiting":
        end_login(state)
        raise SourceError(state.get("message") or "后台的登录进程意外退出")
    result = {"logged_in": False}
    try:
        grid = qr_modules(pathlib.Path(state["png"]).read_bytes())
    except ValueError:
        grid = None
    if grid:
        url = qr_decode(grid)  # 纠错码校验不通过时为 None，只给文字二维码
        if url:
            result["url"] = url
        result["qr"] = qr_text(grid, args.light)
    result["png"] = state["png"]
    return result


def login_session(session: str, window: float) -> int:
    """login 起的后台进程：在锁里起服务、取二维码，等到扫码有结果、被新的 login 取代或 window 秒后关服务。"""
    log = login_files()[1]
    with locked():
        if login_state().get("session") != session:
            return 0
        try:
            with Service(log) as service:
                deadline = time.time() + window
                data = service.call("/api/v1/login/qrcode", timeout=QRCODE_TIMEOUT)
                if data["is_logged_in"]:
                    update_login_state(session, status="logged_in")
                    return 0
                fd, png = tempfile.mkstemp(prefix="xiaohongshu-login-", suffix=".png")  # 只有本人可读写
                with os.fdopen(fd, "wb") as f:
                    f.write(base64.b64decode(data["img"].split(",", 1)[1]))
                update_login_state(session, status="waiting", png=png, expires=deadline)
                while time.time() < deadline and login_state().get("session") == session:
                    text = log.read_text(encoding="utf-8", errors="replace")
                    if LOGIN_SAVED in text or any(line in text for line in LOGIN_ENDED):
                        break
                    time.sleep(0.5)
        except (SourceError, ApiError) as e:
            update_login_state(session, status="error", message=f"取登录二维码失败：{e}")
    return 0


def login_check(args) -> dict:
    installed()
    state = login_state()
    if state.get("status") != "waiting":
        raise SourceError("没有等待扫码的登录，先运行 login")
    log = login_files()[1].read_text(encoding="utf-8", errors="replace")
    if LOGIN_SAVED not in log and time.time() < state["expires"] and not any(line in log for line in LOGIN_ENDED):
        return {"logged_in": False, "message": "还没检测到扫码确认。二维码 4 分钟内有效，过期后重新运行 login"}
    with locked():  # 等后台关掉服务
        pass
    end_login(state)
    if LOGIN_SAVED in log:
        return {"logged_in": True}
    return {"logged_in": False, "message": "这次登录已结束，没有登上（二维码过期或保存登录态失败），重新运行 login"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xiaohongshu.py",
        description="搜索小红书笔记、读详情，扫码登录。search 和 detail 先等到距上次访问满 20 到 30 秒，出错时还会重试，命令超时要设长。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("install", help="下载固定版本的 xiaohongshu-mcp 并启动一次，第一次共下载约 165 MB（Windows 约 210 MB），要几分钟")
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
    command = commands.add_parser("login", help="取登录二维码，输出登录链接、文字二维码和图片路径后立即返回，服务 5 分钟后自动关闭")
    command.add_argument("--light", action="store_true", help="输出浅色背景终端用的文字二维码，默认是深色背景用的")
    command.set_defaults(run=login)
    command = commands.add_parser("login-check", help="用户扫码确认后运行，检查是否登上")
    command.set_defaults(run=login_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["login-session"]:  # login 起的后台进程，不对外
        return login_session(argv[1], float(argv[2]))
    args = build_parser().parse_args(argv)
    try:
        result = args.run(args)
    except SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as e:  # 返回的 JSON 结构和预期不同
        print(f"error: 小红书返回的内容格式不对，可能是 xiaohongshu-mcp 的接口改了（{type(e).__name__}: {e}）", file=sys.stderr)
        return 1
    # 文字二维码每行单独一行输出，方便原样照抄
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), indent=1 if "qr" in result else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
