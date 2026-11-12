---
name: literature-search
description: >-
  查学术论文的详情：按 DOI、arXiv ID、Semantic Scholar（S2）ID 或 OpenAlex ID 取回标题、作者、年份、venue、
  摘要、各种论文 ID 和被引次数，数据来自 S2 和 OpenAlex。用于“查一下这篇论文”“这篇 arXiv 论文的摘要”
  “这个 DOI 是哪篇论文”“这篇论文被引了多少次”。Use when the user asks to look up a paper, get paper details,
  metadata or abstract by DOI or arXiv ID, or check a paper's citation count.
compatibility: 需要 Python 3.9 及以上，只用标准库，不需要安装第三方包。S2_API_KEY 和 OPENALEX_API_KEY 可选。
---

# literature-search

用命令行脚本查学术论文，数据源是 Semantic Scholar（下称 S2）、OpenAlex、arXiv 和 DBLP。成功时 stdout 只有一个 JSON 对象，失败时退出码非零，stderr 只有一行原因。

## 运行方式

脚本路径相对本 SKILL.md 所在的目录：

```bash
python3 scripts/literature_search.py <子命令> [参数]
```

参数细节用 `--help` 查看，例如 `python3 scripts/literature_search.py paper --help`。

| 子命令 | 用途 | 数据源 |
|---|---|---|
| `search <检索词>` | 一次检索多个数据源，合并去重，默认 20 条且带摘要，每条记录的 `sources` 列出来自哪些数据源。部分数据源失败时照常返回其他结果，失败的数据源列在 `errors` 里 | 默认四个全查，可用 `--source` 选子集，如 `--source s2,dblp` |
| `paper <ID>` | 查一篇论文的详情，ID 可以是 DOI、arXiv ID、S2 ID 或 OpenAlex ID | 默认 S2，可用 `--source openalex` |
| `citations <ID>` | 查种子论文的施引文献，默认 50 条且不带摘要，可按年份过滤，按被引次数或日期排序 | 默认 OpenAlex，可用 `--source s2` |
| `references <ID>` | 查种子论文的参考文献，默认 50 条且不带摘要 | 默认 S2，可用 `--source openalex` |
| `snippets <检索词>` | 跨文献检索正文片段，默认 20 条，可按年份过滤。每条带片段文字 `text`、章节 `section`、类型 `kind`（`title`、`abstract` 或 `body`）、相关度 `score` 和所属论文的元数据。补齐元数据失败时片段照常返回，失败信息在 `errors` 里 | 只有 S2 |
| `config` | 报告两个 key 的环境变量是否已设置，不输出 key 的值 | 无 |

## 环境变量

| 变量 | 用途 |
|---|---|
| `S2_API_KEY` | S2 的 key。不设时匿名请求，很容易被限流 |
| `OPENALEX_API_KEY` | OpenAlex 的 key。不设时与同一 IP 的其他用户共享每日额度 |

两个变量都可以不设。被限流时错误信息会写明该设置哪个变量。用 `config` 检查 key 是否已设置，不要让用户把 key 贴进对话。
