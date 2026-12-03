"""假的 xiaohongshu-mcp，测试里装成真二进制、用真进程起停。

行为由环境变量 FAKE_XHS 指向的 JSON 设定：
- events：事件文件，每次启动、请求和退出追加一行 JSON，测试据此断言。
- fixtures：夹具目录。
- bind_failures：前几次启动报“服务器启动失败”并以退出码 1 退出，模拟端口被占。
- start_delay：启动后过几秒才监听，模拟首次下载浏览器。
- 接口路径 → 依次的响应列表，每项是 {"fixture": 文件名, "delay": 秒}，按这个接口之前收到的请求数（跨进程）取第几项，
  超出时用最后一项。夹具里有 error 字段的按 HTTP 500 返回。
- scan_after：返回二维码后过几秒在日志里写“cookies 已保存”并记一个 scan 事件，模拟用户扫码。
"""

import http.server
import json
import os
import pathlib
import signal
import sys
import threading
import time
import urllib.parse

settings = json.loads(pathlib.Path(os.environ["FAKE_XHS"]).read_text())
events = pathlib.Path(settings["events"])
fixtures = pathlib.Path(settings["fixtures"])


def log(message):
    """和真服务一样用 logrus 的文本格式写到标准输出。"""
    print(f'time="{time.strftime("%Y-%m-%dT%H:%M:%S")}" level=info msg="{message}"', flush=True)


def record(kind, **fields):
    with events.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": kind, "pid": os.getpid(), "time": time.time(), **fields}, ensure_ascii=False) + "\n")


def count(kind, **match):
    if not events.exists():
        return 0
    lines = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
    return sum(e["event"] == kind and all(e.get(k) == v for k, v in match.items()) for e in lines)


def scanned():
    log("扫码登录成功，cookies 已保存，会话 #1")
    record("scan")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.answer()

    def answer(self):
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        authorized = self.headers.get("Authorization") == f"Bearer {os.environ.get('AUTH_TOKEN')}"
        seen = count("request", path=path)
        record("request", path=path, body=body, authorized=authorized)
        if path == "/health":
            return self.reply(200, {"success": True, "data": {"status": "healthy", "version": "v2.8.0"}, "message": "服务正常"})
        if not authorized:
            return self.reply(401, {"error": "未授权", "code": "UNAUTHORIZED"})
        replies = settings.get(path) or [{}]
        reply = replies[min(seen, len(replies) - 1)]
        time.sleep(reply.get("delay", 0))
        data = json.loads((fixtures / reply["fixture"]).read_text(encoding="utf-8"))
        if path == "/api/v1/login/qrcode" and not data["data"]["is_logged_in"]:
            log("等待扫码登录，会话 #1，超时 4m0s")
            if "scan_after" in settings:
                threading.Timer(settings["scan_after"], scanned).start()
        self.reply(500 if "error" in data else 200, data)

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def stop(*_):
    record("exit")
    os._exit(0)


def main():
    address = sys.argv[sys.argv.index("-port") + 1]
    host, port = address.rsplit(":", 1)
    failures_left = count("start") < settings.get("bind_failures", 0)
    record("start", address=address, tmpdir=os.environ.get("TMPDIR"), cookies=os.environ.get("COOKIES_PATH"))
    signal.signal(signal.SIGTERM, stop)
    if failures_left:
        log(f"服务器启动失败: listen tcp {address}: bind: address already in use")
        record("exit")
        sys.exit(1)
    time.sleep(settings.get("start_delay", 0))
    # 真服务启动时，cookie 文件里没有 seed 就写一个进去，保留已有的 cookie，文件不存在时以 0644 新建
    cookies = pathlib.Path(os.environ["COOKIES_PATH"])
    saved = json.loads(cookies.read_text() or "{}") if cookies.exists() else {}
    if not saved.get("seed"):
        with open(os.open(cookies, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), "w") as f:
            json.dump({"version": 2, "seed": 1, "cookies": saved.get("cookies") or []}, f)
    log(f"启动 HTTP 服务器: {address}")
    server = http.server.ThreadingHTTPServer((host, int(port)), Handler)
    server.daemon_threads = True
    server.serve_forever()


main()
