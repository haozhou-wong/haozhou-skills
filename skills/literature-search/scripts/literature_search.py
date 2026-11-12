#!/usr/bin/env python3
"""学术文献检索命令行工具，只依赖 Python 标准库。用法见 --help。"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

__version__ = "0.1.0"

S2_API = "https://api.semanticscholar.org/graph/v1"
S2_FIELDS = "paperId,corpusId,externalIds,title,authors,year,venue,citationCount"
S2_CITATIONS_CAP = 10000  # 施引文献接口的硬限制：offset 加 limit 必须小于它

OPENALEX_API = "https://api.openalex.org"
OPENALEX_ARXIV_SOURCE = "https://openalex.org/S4306400194"
OPENALEX_SELECT = "id,doi,title,display_name,publication_year,primary_location,authorships,locations,cited_by_count"
OPENALEX_SORTS = {"citations": "cited_by_count:desc", "date": "publication_date:desc"}
KEY_VARS = {"s2": "S2_API_KEY", "openalex": "OPENALEX_API_KEY"}

INTERVALS = {"arxiv": 3.0, "s2": 1.0, "dblp": 1.0, "openalex": 0.1}  # 最小请求间隔，秒
MAX_WAIT = 30.0  # 一次调用的总等待上限，秒
LOCK_STALE = 30.0  # 锁持有超过这个秒数视为失效
BACKOFF = (2.0, 4.0, 8.0)  # 没有 Retry-After 时每次重试前的等待，秒
_waited = 0.0  # 本次调用已等待的秒数

# 新式编号如 2307.09288，旧式编号如 hep-th/9901001、math.GT/0309136
ARXIV_NUMBER = r"\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7}"
ARXIV_ID = re.compile(rf"(?:arxiv:)?({ARXIV_NUMBER})(?:v\d+)?", re.I)
ARXIV_DOI = re.compile(rf"10\.48550/arxiv\.({ARXIV_NUMBER})", re.I)
ARXIV_URL = re.compile(rf"arxiv\.org/(?:abs|pdf)/({ARXIV_NUMBER})(?:v\d+)?(?:\.pdf)?$", re.I)
OPENALEX_ID = re.compile(r"(?:https?://openalex\.org/)?(W\d+)")
S2_ID = re.compile(r"[0-9a-f]{40}|CorpusId:\d+")


def resolve_id(raw: str) -> tuple[str, str | None]:
    """返回发给数据源的 ID 写法，以及这种 ID 限定的数据源。无法识别时抛出 ValueError。"""
    if S2_ID.fullmatch(raw):
        return raw, "s2"
    match = OPENALEX_ID.fullmatch(raw)
    if match:
        return match.group(1), "openalex"
    if raw.startswith("10."):
        return raw, None
    match = ARXIV_ID.fullmatch(raw)
    if match:
        return "arXiv:" + match.group(1), None
    raise ValueError(f"无法识别的论文 ID：{raw}，可用 DOI、arXiv ID、S2 ID 或 OpenAlex ID")


class SourceError(Exception):
    """某个数据源的请求失败，包括返回 2xx 但内容不对的情况。"""

    def __init__(self, source: str, message: str):
        super().__init__(message)
        self.source = source


def api_key(source: str) -> str:
    return os.environ.get(KEY_VARS.get(source, ""), "").strip()


def http_error_message(source: str, e: urllib.error.HTTPError) -> str:
    """HTTP 状态码，附上数据源在 JSON 响应体里给出的原因。"""
    try:
        body = json.loads(e.read())
    except (OSError, ValueError, http.client.HTTPException):
        body = None
    detail = None
    if isinstance(body, dict):
        # OpenAlex 的 message 字段可能夹带给 agent 的指令，优先取简短的 error 字段
        detail = body.get("error") or body.get("message")
    message = f"HTTP {e.code}：{detail}" if isinstance(detail, str) and detail else f"HTTP {e.code}"
    if e.code in (401, 403) and api_key(source):
        message += f"，请检查环境变量 {KEY_VARS[source]} 是否有效"
    return message


def wait(seconds: float) -> bool:
    """等待并计入一次调用的总等待。会超过上限时不等待，返回 False。"""
    global _waited
    if _waited + seconds > MAX_WAIT:
        return False
    if seconds > 0:
        _waited += seconds
        time.sleep(seconds)
    return True


def throttle(source: str) -> None:
    """跨进程限速：持锁预约本次请求的时刻并写入状态文件，释放锁后再等到那一刻。

    锁只在读写状态文件时持有，进程在等待中被杀掉也不会留下锁。
    """
    folder = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "literature-search")
    os.makedirs(folder, exist_ok=True)
    lock = os.path.join(folder, f"{source}.lock")
    state = os.path.join(folder, f"{source}.last")
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            pass
        try:
            if time.time() - os.path.getmtime(lock) > LOCK_STALE:
                os.remove(lock)  # 持锁进程可能已崩溃
                continue
        except FileNotFoundError:
            continue
        if not wait(0.05):
            raise SourceError(source, f"等待限速超过 {MAX_WAIT:g} 秒上限")
    try:
        try:
            with open(state) as f:
                last = float(f.read())
        except (OSError, ValueError):
            last = 0.0
        now = time.time()
        delay = max(0.0, last + INTERVALS[source] - now)
        if _waited + delay > MAX_WAIT:
            raise SourceError(source, f"等待限速超过 {MAX_WAIT:g} 秒上限")
        with open(state, "w") as f:
            f.write(str(now + delay))
    finally:
        os.remove(lock)
    wait(delay)


def request(source: str, url: str) -> bytes:
    """发出请求并返回响应体。限速，429、5xx 和网络超时时重试。"""
    headers = {"User-Agent": f"literature-search/{__version__}"}
    key = api_key(source)
    if key and source == "s2":
        headers["x-api-key"] = key
    if key and source == "openalex":
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    for backoff in (*BACKOFF, None):
        throttle(source)
        retry_after, hint = None, ""
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            with e:
                if e.code != 429 and e.code < 500:
                    raise SourceError(source, http_error_message(source, e)) from None
                problem = "请求被限流（HTTP 429）" if e.code == 429 else f"服务器错误（HTTP {e.code}）"
                if e.code == 429 and source in KEY_VARS and not key:
                    hint = f"，设置环境变量 {KEY_VARS[source]} 可提高额度"
                try:
                    retry_after = max(0.0, float(e.headers.get("Retry-After", "")))
                except ValueError:
                    pass
        except (OSError, http.client.HTTPException) as e:
            reason = getattr(e, "reason", e)
            if not isinstance(reason, socket.timeout):
                raise SourceError(source, f"网络错误：{reason}") from None
            problem = "网络超时"
        if backoff is None:
            break
        delay = backoff if retry_after is None else retry_after
        if not wait(delay):
            raise SourceError(source, f"{problem}，再等 {delay:g} 秒会超过 {MAX_WAIT:g} 秒的等待上限{hint}")
    raise SourceError(source, f"{problem}，重试 {len(BACKOFF)} 次后仍失败{hint}")


def request_json(source: str, url: str):
    try:
        return json.loads(request(source, url))
    except ValueError:
        raise SourceError(source, "返回内容不是 JSON") from None


def record(**fields) -> dict:
    """组装论文记录，省略空字段。"""
    return {k: v for k, v in fields.items() if v not in (None, "", [], {})}


def s2_record(paper: dict) -> dict:
    ids = paper.get("externalIds") or {}
    count = paper.get("citationCount")
    return record(
        title=paper.get("title"),
        authors=[a["name"] for a in paper.get("authors") or [] if a.get("name")],
        year=paper.get("year"),
        venue=paper.get("venue"),
        abstract=paper.get("abstract"),
        doi=(ids.get("DOI") or "").lower(),
        arxiv_id=ids.get("ArXiv"),
        s2_id=paper.get("paperId"),
        dblp_key=ids.get("DBLP"),
        citation_counts=None if count is None else {"s2": count},
    )


def parse_record(source: str, convert, data) -> dict:
    """把数据源的响应转成论文记录，字段类型不对时按失败处理。"""
    try:
        return convert(data)
    except (AttributeError, KeyError, TypeError):
        raise SourceError(source, "返回内容的字段格式不对") from None


def s2_paper(paper_id: str) -> dict:
    query = urllib.parse.urlencode({"fields": S2_FIELDS + ",abstract"})
    paper = request_json("s2", f"{S2_API}/paper/{urllib.parse.quote(paper_id, safe=':/')}?{query}")
    if not (isinstance(paper, dict) and paper.get("paperId")):
        raise SourceError("s2", "返回内容不是论文记录")
    return parse_record("s2", s2_record, paper)


def s2_links(paper_id: str, args) -> dict:
    """施引文献（citations）或参考文献（references），按 offset 翻页。"""
    key = "citingPaper" if args.command == "citations" else "citedPaper"
    params = {"fields": S2_FIELDS + (",abstract" if args.abstract else "")}
    if getattr(args, "year", None):  # 参考文献接口不支持年份过滤
        params["publicationDateOrYear"] = args.year.replace("-", ":")
    results = []
    while True:
        size = min(args.limit - len(results), 1000)
        if args.command == "citations":
            size = min(size, S2_CITATIONS_CAP - 1 - len(results))
            if size == 0:
                raise SourceError(
                    "s2",
                    f"施引文献接口要求 offset 加 limit 小于 {S2_CITATIONS_CAP}，取到 {len(results)} 条时结果还没取完。"
                    "请减小 --limit 或改用 --source openalex",
                )
        query = urllib.parse.urlencode({**params, "offset": len(results), "limit": size})
        page = request_json("s2", f"{S2_API}/paper/{urllib.parse.quote(paper_id, safe=':/')}/{args.command}?{query}")
        if not (isinstance(page, dict) and isinstance(page.get("data"), list)):
            raise SourceError("s2", "返回内容不是论文列表")
        results += [parse_record("s2", lambda item: s2_record(item[key]), item) for item in page["data"]]
        if page.get("next") is None or not page["data"] or len(results) >= args.limit:
            return {"source": "s2", "count": len(results), "results": results}


def openalex_abstract(index: dict | None) -> str | None:
    """从倒排索引（词 -> 位置列表）还原摘要。"""
    if not index:
        return None
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in words)


def openalex_record(work: dict) -> dict:
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", work.get("doi") or "", flags=re.I).lower()
    # OpenAlex 的 ids 里没有 arXiv ID，只能从 DataCite DOI 或落地页网址推出
    urls = [(loc or {}).get("landing_page_url") or "" for loc in work.get("locations") or []]
    arxiv = ARXIV_DOI.fullmatch(doi) or next((m for m in map(ARXIV_URL.search, urls) if m), None)
    authors = [(a.get("author") or {}).get("display_name") for a in work.get("authorships") or []]
    source = (work.get("primary_location") or {}).get("source") or {}
    venue = source.get("display_name")
    # 大学论文库等仓储不是会议或期刊，arXiv 保留，用来表示预印本
    if source.get("type") == "repository" and source.get("id") != OPENALEX_ARXIV_SOURCE:
        venue = None
    count = work.get("cited_by_count")
    return record(
        title=work.get("title") or work.get("display_name"),
        authors=[name for name in authors if name],
        year=work.get("publication_year"),
        venue=venue,
        abstract=openalex_abstract(work.get("abstract_inverted_index")),
        doi=doi,
        arxiv_id=arxiv and arxiv.group(1),
        openalex_id=work["id"].rsplit("/", 1)[-1],
        citation_counts=None if count is None else {"openalex": count},
    )


def openalex_work(paper_id: str, **params) -> dict:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    work = request_json("openalex", f"{OPENALEX_API}/works/{urllib.parse.quote(paper_id, safe=':/')}{query}")
    if not (isinstance(work, dict) and OPENALEX_ID.fullmatch(str(work.get("id")))):
        raise SourceError("openalex", "返回内容不是论文记录")
    return work


def openalex_paper(paper_id: str) -> dict:
    return parse_record("openalex", openalex_record, openalex_work(paper_id))


def openalex_list(params: dict, limit: int, abstract: bool) -> tuple[list, int]:
    """按过滤条件取论文列表，按需翻页。返回记录和数据源报告的结果总数。"""
    select = OPENALEX_SELECT + (",abstract_inverted_index" if abstract else "")
    by_cursor = limit > 10000  # 按页码翻页只能取前 10000 条
    per_page = min(limit, 200)
    results, page, cursor = [], 1, "*"
    while True:
        position = {"cursor": cursor} if by_cursor else {"page": page}
        query = {**params, "select": select, "per-page": per_page, **position}
        data = request_json("openalex", f"{OPENALEX_API}/works?{urllib.parse.urlencode(query)}")
        meta = data.get("meta") if isinstance(data, dict) else None
        if not (isinstance(meta, dict) and isinstance(meta.get("count"), int) and isinstance(data.get("results"), list)):
            raise SourceError("openalex", "返回内容不是论文列表")
        results += [parse_record("openalex", openalex_record, w) for w in data["results"]]
        page, cursor = page + 1, meta.get("next_cursor")
        if len(data["results"]) < per_page or len(results) >= min(limit, meta["count"]) or (by_cursor and not cursor):
            return results[:limit], meta["count"]


def openalex_citations(paper_id: str, args) -> dict:
    if not OPENALEX_ID.fullmatch(paper_id):  # 施引过滤只认 OpenAlex ID
        seed = openalex_work(paper_id, select="id")
        paper_id = seed["id"].rsplit("/", 1)[-1]
    filters = f"cites:{paper_id}" + (f",publication_year:{args.year}" if args.year else "")
    sort = OPENALEX_SORTS[args.sort or "citations"]
    results, total = openalex_list({"filter": filters, "sort": sort}, args.limit, args.abstract)
    return {"source": "openalex", "count": len(results), "total": total, "results": results}


def openalex_references(paper_id: str, args) -> dict:
    """查出种子论文的参考文献 ID 列表，再分批补全成完整记录。"""
    refs = openalex_work(paper_id, select="id,referenced_works").get("referenced_works")
    if not (isinstance(refs, list) and all(isinstance(r, str) and OPENALEX_ID.fullmatch(r) for r in refs)):
        raise SourceError("openalex", "返回内容的字段格式不对")
    ids = [r.rsplit("/", 1)[-1] for r in refs[: args.limit]]
    results = []
    for start in range(0, len(ids), 100):  # OR 过滤每次最多 100 个值
        batch = ids[start : start + 100]
        results += openalex_list({"filter": "openalex:" + "|".join(batch)}, len(batch), args.abstract)[0]
    return {"source": "openalex", "count": len(results), "total": len(refs), "results": results}


PAPER_LOOKUPS = {"s2": s2_paper, "openalex": openalex_paper}


DEFAULT_SOURCES = {"paper": "s2", "citations": "openalex", "references": "s2"}


def positive_int(text: str) -> int:
    if not re.fullmatch(r"[0-9]+", text) or int(text) == 0:
        raise argparse.ArgumentTypeError(f"应为正整数：{text}")
    return int(text)


def year_range(text: str) -> str:
    """单个年份或闭区间，原样返回，如 2023 或 2023-2025。"""
    match = re.fullmatch(r"([0-9]{4})(?:-([0-9]{4}))?", text)
    if not match or (match.group(2) and match.group(1) > match.group(2)):
        raise argparse.ArgumentTypeError(f"应为年份或年份区间，如 2023 或 2023-2025：{text}")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="literature_search.py", description="学术文献检索。")
    commands = parser.add_subparsers(dest="command", required=True)

    def id_command(name: str, summary: str, description: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=summary, description=description)
        command.add_argument(
            "id",
            help="DOI（10. 开头）、arXiv ID（可带 arXiv: 前缀和版本号）、S2 ID（40 位十六进制或 CorpusId:<数字>，只查 s2）"
            "或 OpenAlex ID（W<数字>，只查 openalex）",
        )
        command.add_argument(
            "--source", choices=list(PAPER_LOOKUPS), help=f"数据源，默认 {DEFAULT_SOURCES[name]}。S2 ID 和 OpenAlex ID 自动选源"
        )
        command.add_argument("--output", metavar="FILE", help="把完整 JSON 写入文件，stdout 只输出摘要")
        return command

    id_command("paper", "查一篇论文的详情", "查一篇论文的详情，带摘要。")
    citations = id_command("citations", "查种子论文的施引文献", "查引用了种子论文的论文。")
    references = id_command("references", "查种子论文的参考文献", "查种子论文引用的论文。")
    for command in (citations, references):
        command.add_argument("--limit", type=positive_int, default=50, help="返回条数，默认 50，超过单页上限时自动翻页")
        command.add_argument("--abstract", action="store_true", help="记录带上摘要，默认不带")
    citations.add_argument("--year", type=year_range, help="单个年份或闭区间，如 2023 或 2023-2025")
    citations.add_argument(
        "--sort", choices=list(OPENALEX_SORTS), help="citations 按被引次数从高到低（默认），date 按发表日期从新到旧。只对 openalex 有效"
    )
    commands.add_parser("config", help="报告 key 的环境变量是否已设置，不输出 key 的值")
    return parser


def to_json(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def emit(result: dict, output: str | None = None) -> None:
    if output:
        with open(output, "w", encoding="utf-8") as f:
            f.write(to_json(result) + "\n")
        result = {"output": output, **{k: result[k] for k in ("count", "total") if k in result}}
    print(to_json(result))


def main(argv: list[str] | None = None) -> int:
    global _waited
    _waited = 0.0
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "config":
        emit({var: bool(api_key(source)) for source, var in KEY_VARS.items()})
        return 0
    try:
        paper_id, implied = resolve_id(args.id)
    except ValueError as e:
        parser.error(str(e))
    if implied and args.source and args.source != implied:
        parser.error(f"{args.id} 只能查 {implied}，与 --source {args.source} 冲突")
    source = implied or args.source or DEFAULT_SOURCES[args.command]
    if source == "s2" and getattr(args, "sort", None):
        parser.error("--sort 只对 openalex 有效，S2 的施引文献不支持排序")
    try:
        if args.command == "paper":
            result = {"source": source, "count": 1, "results": [PAPER_LOOKUPS[source](paper_id)]}
        elif source == "s2":
            result = s2_links(paper_id, args)
        elif args.command == "citations":
            result = openalex_citations(paper_id, args)
        else:
            result = openalex_references(paper_id, args)
        emit(result, args.output)
    except SourceError as e:
        print(f"error: {e.source}: {' '.join(str(e).split())}", file=sys.stderr)
        return 1
    except OSError as e:  # 写 --output 文件或限速状态目录失败
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
