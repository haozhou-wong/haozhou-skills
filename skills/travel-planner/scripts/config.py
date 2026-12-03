"""travel-planner 各脚本共用：配置目录、读 key、缺 key 提示、遮 key、固定版本和 SHA256。"""

from __future__ import annotations

import os
import pathlib

# 配置项名称（与环境变量同名）和申请地址
KEYS = {
    "AMAP_API_KEY": "https://lbs.amap.com/api/webservice/create-project-and-key",
    "QWEATHER_API_KEY": "https://console.qweather.com/project",
    "QWEATHER_API_HOST": "https://console.qweather.com/setting",
    "FLYAI_API_KEY": "https://open.fly.ai/console",
    "MEITUAN_HT_TOKEN": "https://developer.meituan.com/zh/v2/dev/token",
}

# 固定版本，取联网测试通过的版本。升级前先在新版本上跑联网测试。
VERSIONS = {  # npm 包名或 xiaohongshu-mcp → 版本
    "@fly-ai/flyai-cli": "1.0.16",
    "@meituan-travel/ht-ai": "0.0.6",
    "xiaohongshu-mcp": "v2.8.0",
}
SHA256 = {  # xiaohongshu-mcp 各平台的二进制 → SHA256，取自发布页
    "xiaohongshu-mcp-darwin-arm64": "0153025d0c3b05d51e93f8d281fd05bbcc4c63727a9ff54f174c2449b674384b",
    "xiaohongshu-mcp-linux-amd64": "6bdf39856c42afa0c60c226b82441817ec49511579ba7bbe3a87b164cb3d9cdd",
    "xiaohongshu-mcp-windows-amd64.exe": "b687e45f5368c419b8657f93e3247bbec49cd6b11a71c6629b128365f53e54b2",
}


def config_dir(create: bool = True) -> pathlib.Path:
    """$XDG_CONFIG_HOME/travel-planner，未设置时为 ~/.config/travel-planner。

    只有本人可访问：create 为真时不存在就建立，已存在而权限比 700 宽时收紧。
    """
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = pathlib.Path(base) / "travel-planner"
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_dir() and path.stat().st_mode & 0o077:
        path.chmod(0o700)
    return path


def env_file() -> pathlib.Path:
    return config_dir(create=False) / ".env"  # 只读 key 时不建目录


def read_env() -> dict:
    """读取 .env 里每行的 名称=值，文件不存在时返回空字典。"""
    try:
        lines = env_file().read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    # 注释行和空行解析出的名称不会与配置项同名，不必单独跳过
    pairs = (line.partition("=") for line in lines)
    return {name.strip().removeprefix("export ").strip(): value.strip().strip("\"'") for name, _, value in pairs}


def key(name: str) -> str:
    """环境变量有非空值时用环境变量，否则用 .env 里的同名项。"""
    return os.environ.get(name, "").strip() or read_env().get(name, "")


class MissingKey(Exception):
    def __init__(self, name: str):
        super().__init__(f"缺少 {name}。请用编辑器在 {env_file()} 里写一行 {name}=<值>，申请地址：{KEYS[name]}")


def require_key(name: str) -> str:
    """同 key，没有值时抛出 MissingKey，消息里有 key 名、.env 的实际路径和申请地址。"""
    value = key(name)
    if not value:
        raise MissingKey(name)
    return value


def mask(text: str) -> str:
    """把文本里出现的 key 换成 ***。QWEATHER_API_HOST 是接口域名，不是凭据，不遮。"""
    for name in KEYS.keys() - {"QWEATHER_API_HOST"}:
        value = key(name)
        if value:
            text = text.replace(value, "***")
    return text
