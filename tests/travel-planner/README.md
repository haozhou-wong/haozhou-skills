# travel-planner 的测试

在仓库根目录运行全部离线测试：

```bash
uv run --no-project --with XlsxWriter --with openpyxl python -m unittest discover -s tests/travel-planner
```

`bill.py` 用 XlsxWriter 写账单、用 openpyxl 读账单，测试在进程内加载它，所以命令带上这两个库。

联网测试默认跳过。设了下面的环境变量才运行，运行时不替换网络和配置目录，读的是 `~/.config/travel-planner/` 里真实的 key 和登录态：

- `TRAVEL_PLANNER_LIVE=1`：高德、和风、flyai、美团。
- `TRAVEL_PLANNER_LIVE_XHS=1`：小红书，要事先登录。

例如：

```bash
TRAVEL_PLANNER_LIVE=1 uv run --no-project --with XlsxWriter --with openpyxl python -m unittest discover -s tests/travel-planner
```

写新测试时，离线测试继承 `harness.CliTestCase`，它把配置目录换成临时目录，清掉环境变量里的 key，替换网络、npx 子进程和时钟。联网测试用 `harness.live` 或 `harness.live_xhs` 装饰，直接调用 `harness.run_cli`。

夹具放在 `fixtures/`，用录下来的真实响应，一个场景一个文件，命名为“数据源_场景”。录制时查询公开地点（例如杭州东站到西湖），不用用户住址。只存响应正文，不存带 key 的请求网址。小红书的用户昵称、用户 ID 和头像换成占位值。`test_fixtures.py` 扫描全部夹具，发现像 key 的字符串或 cookie 字段名就失败。
