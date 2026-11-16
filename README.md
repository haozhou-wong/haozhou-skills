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

literature-search 从两个环境变量读取 key：

| 环境变量 | 用途 | 申请地址 |
| -------- | ---- | -------- |
| `S2_API_KEY` | 获得独立的 S2 请求额度（每秒 1 次），不再与所有匿名用户共享每秒 1000 次的额度 | [semanticscholar.org](https://www.semanticscholar.org/product/api#api-key-form) |
| `OPENALEX_API_KEY` | OpenAlex 每天的额度从 0.1 美元提高到 1 美元，每秒请求数从 10 次提高到 30 次，一次调用能取 10000 条以上结果 | [openalex.org](https://openalex.org/settings/api-key) |

两个 key 都可以不设，但不设 S2 的 key 时，实测几乎所有 S2 请求都会被限流。`paper`、`references` 和 `snippets` 默认都查 S2，所以建议至少申请 S2 的 key。

从终端启动 agent 时，在 shell 配置文件（如 `~/.zshrc` 或 `~/.bashrc`）末尾加上下面两行，新开一个终端再启动 agent：

```bash
export S2_API_KEY="<S2 的 key>"
export OPENALEX_API_KEY="<OpenAlex 的 key>"
```

也可以写在 agent 自己的配置里，这样不依赖从哪里启动。桌面版、IDE 插件等不从终端启动的 agent 读不到 shell 配置文件，只能用这种方式。各 agent 的配置方法不同，请查阅各自的文档，改完重启 agent。下面以 Claude Code 和 Codex 为例。

Claude Code 写在 `~/.claude/settings.json` 的 `env` 字段：

```json
{
  "env": {
    "S2_API_KEY": "<S2 的 key>",
    "OPENALEX_API_KEY": "<OpenAlex 的 key>"
  }
}
```

Codex 写在 `~/.codex/config.toml`：

```toml
[shell_environment_policy]
set = { S2_API_KEY = "<S2 的 key>", OPENALEX_API_KEY = "<OpenAlex 的 key>" }
```

key 只写在用户目录下的配置文件里。项目里的配置文件（如 `.claude/settings.json`、`.codex/config.toml`）可能随项目提交。

更新和卸载：

```bash
npx skills update literature-search
npx skills remove literature-search
```

安装到用户目录时，两条命令都加 `-g`。

## 致谢

- [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills)：`AGENTS.global.md` 中行为指南部分的来源，MIT 许可证
- [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail)：`AGENTS.global.md` 中编码准则部分的来源，MIT 许可证
- [openags/paper-search-mcp](https://github.com/openags/paper-search-mcp)：literature-search 的设计参考，MIT 许可证
- [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills) 中的 [paper-lookup](https://github.com/K-Dense-AI/scientific-agent-skills/tree/main/skills/paper-lookup)：literature-search 的设计参考，MIT 许可证

## 许可证

本项目采用 [MIT 许可证](./LICENSE)。
