<h1 align="center">haozhou-skills</h1>

<p align="center">
  <a href="./LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/haozhou-wong/haozhou-skills?style=flat-square"></a>
  <a href="https://agents.md"><img alt="AGENTS.md" src="https://img.shields.io/badge/AGENTS.md-000000?style=flat-square&logo=markdown"></a>
  <img alt="语言: 简体中文" src="https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-red?style=flat-square">
</p>

个人的 agent 全局指令和 skills 集合。全局指令写在 [`AGENTS.global.md`](./AGENTS.global.md) 里，可供 Claude Code、Codex CLI、Antigravity CLI、Grok Build、OpenCode、Pi、DeepSeek Harness 等 agent 使用，其中包含个人偏好，可以自行修改。skills 放在 [`skills/`](./skills) 目录下，每个子目录是一个 skill。

## 全局指令

`AGENTS.global.md` 分为七部分：

- 协作约定：发现问题直接指出，不覆盖用户的手动修改。
- 语言规则：用中文回复用户，文档、注释和提交信息沿用项目惯例。
- 写作风格：检查空话、模板化表达等问题的规则清单。
- 行为指南：编码前先思考，优先采用最简方案，只改必须改的代码，以可验证的目标推进任务。
- 编码准则：优先复用已有代码和依赖，做最小的完整改动，安全和信任边界上的校验不可省略。
- 工程规范：仓库整洁、文件命名和 uv、nvm、Docker 等环境管理约定。
- 提交规范：采用 Conventional Commits，提交和创建 PR 前须经用户确认，禁止添加 AI 署名。

### 安装

以下两种方式任选其一。

#### 软链共享

把指令文件下载为中心文件 `~/.agents/AGENTS.md`。各 agent 统一链接到中心文件，更新时只需重新下载这一个文件。`~/.agents/AGENTS.md` 已存在时会被覆盖，需要保留的先备份。

```bash
mkdir -p ~/.agents
curl -fsSL https://raw.githubusercontent.com/haozhou-wong/haozhou-skills/main/AGENTS.global.md -o ~/.agents/AGENTS.md
```

再为每个要使用的 agent 建立指向中心文件的软链，`<路径>` 按需替换为下表中对应的文件：

```bash
ln -s ~/.agents/AGENTS.md <路径>
```

| Agent | 全局指令文件 |
| ----- | ------------ |
| Claude Code | `~/.claude/CLAUDE.md` |
| Codex CLI | `~/.codex/AGENTS.md` |
| Antigravity CLI（agy） | `~/.gemini/AGENTS.md` |
| Grok Build（grok） | `~/.grok/AGENTS.md` |
| OpenCode | `~/.config/opencode/AGENTS.md` |
| Pi | `~/.pi/agent/AGENTS.md` |
| DeepSeek Harness（dsh） | `~/.dsh/AGENTS.md` |

报错 `File exists` 表示目标位置已有文件，先改名备份再重新执行，例如：

```bash
mv ~/.claude/CLAUDE.md ~/.claude/CLAUDE.md.bak
```

#### 复制粘贴

在 GitHub 上打开 [`AGENTS.global.md`](./AGENTS.global.md)，点击 Copy raw file 按钮复制全文，粘贴到上表中对应的文件里。已有全局指令时，可以只合并需要的部分。

### 更新

软链共享方式重新下载中心文件即可更新，所有 agent 立即生效：

```bash
curl -fsSL https://raw.githubusercontent.com/haozhou-wong/haozhou-skills/main/AGENTS.global.md -o ~/.agents/AGENTS.md
```

复制粘贴方式需要手动重新复制。

### 卸载

软链共享方式删除各 agent 的软链和中心文件，有备份的改回原名：

```bash
rm <路径> ~/.agents/AGENTS.md
mv <路径>.bak <路径>
```

复制粘贴方式从文件中删除相应内容即可。

## Skills

所有 skill 都用 `npx skills` 安装，这个工具来自 [vercel-labs/skills](https://github.com/vercel-labs/skills)，需要 Node.js 22.20 及以上。安装时按提示选择目标 agent，例如 Claude Code、Codex CLI 和 OpenCode。默认只安装到当前项目，加 `-g` 安装到用户目录，所有项目都能用。

### literature-search

让 agent 检索学术文献：同时查 Semantic Scholar（S2）、OpenAlex、arXiv 和 DBLP 并合并去重，按 DOI 或 arXiv ID 查论文详情，查施引文献和参考文献，跨文献检索正文片段。脚本只用 Python 标准库，需要 Python 3.9 及以上。

安装：

```bash
npx skills add haozhou-wong/haozhou-skills --skill literature-search
```

literature-search 用到两个 key：

| 名称 | 用途 | 申请地址 |
| ---- | ---- | -------- |
| `S2_API_KEY` | 获得独立的 S2 请求额度（每秒 1 次），不再与所有匿名用户共享每秒 1000 次的额度 | [semanticscholar.org](https://www.semanticscholar.org/product/api#api-key-form) |
| `OPENALEX_API_KEY` | OpenAlex 每天的额度从 0.1 美元提高到 1 美元，每秒请求数从 10 次提高到 30 次，一次调用能取 10000 条以上结果 | [openalex.org](https://openalex.org/settings/api-key) |

两个 key 都可以不设，但不设 S2 的 key 时，实测几乎所有 S2 请求都会被限流。`paper`、`references` 和 `snippets` 默认都查 S2，所以建议至少申请 S2 的 key。

推荐把 key 写在 `~/.config/literature-search/.env`。脚本每次调用都会读这个文件，改完不用重启 agent，从终端、桌面版或 IDE 插件启动的 agent 都能读到。先创建文件，并设为只有自己可以读写：

```bash
mkdir -p ~/.config/literature-search
touch ~/.config/literature-search/.env
chmod 600 ~/.config/literature-search/.env
```

再用编辑器打开这个文件，写入下面两行，只申请了一个 key 就只写一行。不要用 `echo` 或 `cat` 在终端里写入，否则 key 会留在 shell 历史里。

```dotenv
S2_API_KEY=<S2 的 key>
OPENALEX_API_KEY=<OpenAlex 的 key>
```

设置了 `XDG_CONFIG_HOME` 时，文件位置是 `$XDG_CONFIG_HOME/literature-search/.env`。同名环境变量仍然有效，并且优先于文件。

更新和卸载：

```bash
npx skills update literature-search
npx skills remove literature-search
```

安装到用户目录时，两条命令都加 `-g`。

### travel-planner

让 agent 帮忙安排国内旅行，覆盖三个阶段：出发前规划行程，旅途中遇到下雨、闭馆、身体不适等情况时调整行程，旅行回来后整理账单、总结经验。每次旅行在当前目录建一个文件夹，里面是一份 Markdown 旅行档案和一份 Excel 账单。旅行档案从规划一直写到行后复盘。账单在行后复盘时根据微信、支付宝等导出的账单原件生成，和预算对比。车次、票价、路线、天气等信息由 skill 自带的脚本联网查询，数据来自 flyai（飞猪）、高德、和风天气、美团和小红书。

脚本用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 运行，flyai 和美团的命令行工具经 npx 运行，所以需要先装好 uv 和 Node.js。

安装：

```bash
npx skills add haozhou-wong/haozhou-skills --skill travel-planner
```

travel-planner 用到下面这些 key：

| 名称 | 用途 | 申请方法 |
| ---- | ---- | -------- |
| `AMAP_API_KEY` | 高德：查地点、营业时间、评分和路线用时 | 在[高德开放平台](https://lbs.amap.com/)注册，先在控制台的“账号权限”里完成个人开发者认证（未认证的账号不能新建 key），再[创建应用并添加“Web 服务”类型的 key](https://lbs.amap.com/api/webservice/create-project-and-key) |
| `QWEATHER_API_KEY` | 和风天气：查逐日、逐时预报和气象预警 | 在[和风控制台](https://console.qweather.com/project)创建项目，凭据选 API KEY |
| `QWEATHER_API_HOST` | 和风天气的专属 API Host | 在[和风控制台的设置页](https://console.qweather.com/setting)查看，只写域名，不带 `https://`。新账号必须用它，用公共域名会返回 HTTP 403 |
| `FLYAI_API_KEY` | flyai（飞猪）：查火车、航班、酒店价格和景点门票 | 在[飞猪 AI 开放平台的控制台](https://open.fly.ai/console)登录后获取，按使用条款需年满 18 岁并实名。可以不配，不配时以体验模式运行，部分结果受限，火车票价打码 |
| `MEITUAN_HT_TOKEN` | 美团酒旅：给行程思路、回答拿不准的问题、核对餐厅和景点的信息 | 先在[美团技术服务合作中心](https://developer.meituan.com/)入驻个人开发者（要求年满 18 岁的中国大陆公民，在线提交身份证明），再到 [Token 管理页](https://developer.meituan.com/zh/v2/dev/token)创建 Token |

key 写在 `~/.config/travel-planner/.env`。脚本每次调用都会读这个文件，改完不用重启 agent，从终端、桌面版或 IDE 插件启动的 agent 都能读到。先建好目录和文件，并设为只有自己可以访问：

```bash
mkdir -p ~/.config/travel-planner
chmod 700 ~/.config/travel-planner
touch ~/.config/travel-planner/.env
chmod 600 ~/.config/travel-planner/.env
```

再用编辑器打开这个文件，按下面的格式写入，每行一个 `名称=值`。不要用 `echo` 或 `cat` 在终端里写入，否则 key 会留在 shell 历史里。

```dotenv
AMAP_API_KEY=<高德的 key>
QWEATHER_API_KEY=<和风的 API KEY>
QWEATHER_API_HOST=<和风的 API Host>
FLYAI_API_KEY=<flyai 的 key>
MEITUAN_HT_TOKEN=<美团的 Token>
```

设置了 `XDG_CONFIG_HOME` 时，文件位置是 `$XDG_CONFIG_HOME/travel-planner/.env`。同名环境变量仍然有效，并且优先于文件。

小红书不用 key，通过 [xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp) 读取，只支持 Apple 芯片的 macOS 和 x64 的 Windows、Linux。第一次用到小红书时，agent 会先告诉你下载量，再运行脚本的 `install` 自动下载：xiaohongshu-mcp 的二进制和它自带的浏览器共约 165 MB（Windows 约 210 MB），解压后占约 730 MB。需要登录时，agent 会在回复里同时给出登录链接和文字二维码。实测用小红书 App 扫码可以登录，在手机上打开登录链接点确认的方式还没有验证过。电脑浏览器里登录的小红书网页版会被顶掉，手机 App 不受影响。

已知限制：扫码确认后，小红书有时会再要求一次设备验证，这种情况脚本处理不了，登录不会成功，只能稍后重试。

行后复盘整理账单时，agent 会请你把这次旅行的消费记录存进旅行文件夹里的 `账单原件/`。微信、支付宝、银行卡和美团的记录都可以，在 App 的账单或订单页导出，也可以直接截图。导出的压缩包和加密的 PDF 要先自己解开，agent 不会问密码。和同伴 AA 时，同伴的记录放进 `账单原件/<同伴名>/`，账单会附上每人的分摊和转账方案。

更新和卸载：

```bash
npx skills update travel-planner
npx skills remove travel-planner
```

安装到用户目录时，两条命令都加 `-g`。卸载 skill 不会删除下面这些目录和文件，不再需要时手动删除：

- `~/.config/travel-planner/`：key、旅行资料（`profile.md`，记录个人偏好和复盘经验）和小红书的登录态（`xiaohongshu-cookies.json`）。
- `~/.local/share/travel-planner/`：xiaohongshu-mcp 的二进制和起停服务用的状态文件，设置了 `XDG_DATA_HOME` 时在 `$XDG_DATA_HOME/travel-planner/`。
- xiaohongshu-mcp 自带浏览器的缓存：Linux 在 `~/.cache/xiaohongshu-mcp/`（设置了 `XDG_CACHE_HOME` 时在 `$XDG_CACHE_HOME/xiaohongshu-mcp/`），macOS 在 `~/Library/Caches/xiaohongshu-mcp/`，Windows 在 `%LocalAppData%\xiaohongshu-mcp\`。升级 xiaohongshu-mcp 后旧版本的浏览器也留在这里。

## 致谢

- [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills)：`AGENTS.global.md` 中行为指南部分的来源，MIT 许可证
- [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail)：`AGENTS.global.md` 中编码准则部分的来源，MIT 许可证
- [openags/paper-search-mcp](https://github.com/openags/paper-search-mcp)：literature-search 的设计参考，MIT 许可证
- [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills) 中的 [paper-lookup](https://github.com/K-Dense-AI/scientific-agent-skills/tree/main/skills/paper-lookup)：literature-search 的设计参考，MIT 许可证
- [awangwang123/jianhao-travel-planner](https://github.com/awangwang123/jianhao-travel-planner)：travel-planner 中止损线和冲突信息并列写出的做法参考了它，MIT 许可证

## 许可证

本项目采用 [MIT 许可证](./LICENSE)。
