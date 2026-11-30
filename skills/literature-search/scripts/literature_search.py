#!/usr/bin/env python3
"""学术文献检索命令行工具，只依赖 Python 标准库。用法见 --help。"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import html
import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

__version__ = "0.1.0"

S2_API = "https://api.semanticscholar.org/graph/v1"
S2_FIELDS = "paperId,corpusId,externalIds,title,authors,year,venue,citationCount"
S2_CITATIONS_CAP = 10000  # 施引文献接口的硬限制：offset 加 limit 必须小于它
S2_SEARCH_CAP = 1000  # 检索接口的硬限制，同上
S2_SNIPPETS_CAP = 1000  # 正文片段接口每次最多返回的条数，不支持翻页
S2_BATCH_SIZE = 500  # 批量查询每次最多的 ID 数

OPENALEX_API = "https://api.openalex.org"
OPENALEX_ARXIV_SOURCE = "https://openalex.org/S4306400194"
OPENALEX_SELECT = "id,doi,title,display_name,publication_year,primary_location,authorships,locations,cited_by_count"
OPENALEX_SORTS = {"citations": "cited_by_count:desc", "date": "publication_date:desc"}
KEY_VARS = {"s2": "S2_API_KEY", "openalex": "OPENALEX_API_KEY"}

DBLP_API = "https://dblp.org/search/publ/api"
ARXIV_API = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"
# Lucene 默认英文停用词。arXiv 不为它们建索引，用 AND 连接时结果几乎为零
ARXIV_STOPWORDS = frozenset(
    "a an and are as at be but by for if in into is it no not of on or such that the their then there these they this to was will with".split()
)

INTERVALS = {"arxiv": 3.0, "s2": 1.0, "dblp": 1.0, "openalex": 0.1}  # 最小请求间隔，秒
MAX_WAIT = 30.0  # 一次调用的总等待上限，秒。search 并发查询，每个数据源各自计算
LOCK_STALE = 30.0  # 锁持有超过这个秒数视为失效
BACKOFF = (2.0, 4.0, 8.0)  # 没有 Retry-After 时每次重试前的等待，秒
_budget = threading.local()  # waited 为本线程已等待的秒数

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


def config_file() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "literature-search", ".env")


def read_config() -> dict:
    """读取 .env 文件里每行的 名称=值，文件不存在时返回空字典。"""
    try:
        with open(config_file(), encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return {}
    # 注释行和空行解析出的名称不会与 key 同名，不必单独跳过
    pairs = (line.partition("=") for line in lines)
    return {name.strip().removeprefix("export ").strip(): value.strip().strip("\"'") for name, _, value in pairs}


def api_key(source: str) -> str:
    """环境变量有非空值时用环境变量，否则用 .env 文件里的同名项。"""
    var = KEY_VARS.get(source)
    if not var:
        return ""
    return os.environ.get(var, "").strip() or read_config().get(var, "")


def key_setting(source: str) -> str:
    return f"{config_file()} 或环境变量中的 {KEY_VARS[source]}"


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
        message += f"，请检查 {key_setting(source)} 是否有效"
    return message


def wait(seconds: float) -> bool:
    """等待并计入本线程的总等待。会超过上限时不等待，返回 False。"""
    if _budget.waited + seconds > MAX_WAIT:
        return False
    if seconds > 0:
        _budget.waited += seconds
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
        if _budget.waited + delay > MAX_WAIT:
            raise SourceError(source, f"等待限速超过 {MAX_WAIT:g} 秒上限")
        with open(state, "w") as f:
            f.write(str(now + delay))
    finally:
        os.remove(lock)
    wait(delay)


def request(source: str, url: str, body: dict | None = None) -> bytes:
    """发出请求并返回响应体。带 body 时以 JSON 请求体 POST。限速，429、5xx 和网络超时时重试。"""
    headers = {"User-Agent": f"literature-search/{__version__}"}
    key = api_key(source)
    if key and source == "s2":
        headers["x-api-key"] = key
    if key and source == "openalex":
        headers["Authorization"] = f"Bearer {key}"
    data = None if body is None else json.dumps(body).encode()
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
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
                    hint = f"，设置 {key_setting(source)} 可提高额度"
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


def request_json(source: str, url: str, body: dict | None = None):
    try:
        return json.loads(request(source, url, body))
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
    except (AttributeError, KeyError, TypeError, ValueError):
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


def s2_search(query: str, year: str | None, limit: int) -> list:
    params = {"query": query, "fields": S2_FIELDS + ",abstract"}
    if year:
        params["year"] = year
    results = []
    while True:
        size = min(limit - len(results), 100, S2_SEARCH_CAP - 1 - len(results))
        if size == 0:
            raise SourceError(
                "s2", f"检索接口要求 offset 加 limit 小于 {S2_SEARCH_CAP}，取到 {len(results)} 条时结果还没取完。请减小 --limit"
            )
        query_string = urllib.parse.urlencode({**params, "offset": len(results), "limit": size})
        page = request_json("s2", f"{S2_API}/paper/search?{query_string}")
        if not (isinstance(page, dict) and isinstance(page.get("total"), int) and isinstance(page.get("data", []), list)):
            raise SourceError("s2", "返回内容不是论文列表")
        data = page.get("data", [])  # 零结果时没有 data
        results += [parse_record("s2", s2_record, p) for p in data]
        if page.get("next") is None or not data or len(results) >= limit:
            return results


def split_snippet(item: dict) -> tuple[dict, dict]:
    """返回片段自带的论文字段和片段字段。"""
    paper, snippet = item["paper"], item["snippet"]
    # corpusId 是数字字符串，转成整数，不是数字时按失败处理
    paper_fields = record(title=paper.get("title"), authors=paper.get("authors"), s2_id=f"CorpusId:{int(paper['corpusId'])}")
    snippet_fields = record(text=snippet["text"], section=snippet.get("section"), kind=snippet.get("snippetKind"), score=item.get("score"))
    return paper_fields, snippet_fields


def s2_snippets(args) -> dict:
    """检索正文片段，再用批量查询补齐所属论文的元数据。补齐失败时片段照常返回，按部分失败处理。"""
    params = {"query": args.query, "fields": "snippet.text,snippet.section,snippet.snippetKind", "limit": args.limit}
    if args.year:
        params["year"] = args.year
    page = request_json("s2", f"{S2_API}/snippet/search?{urllib.parse.urlencode(params)}")
    if not (isinstance(page, dict) and isinstance(page.get("data"), list)):
        raise SourceError("s2", "返回内容不是正文片段列表")
    hits = [parse_record("s2", split_snippet, item) for item in page["data"]]
    ids = list(dict.fromkeys(paper["s2_id"] for paper, _ in hits))  # CorpusId:<数字>
    url = f"{S2_API}/paper/batch?{urllib.parse.urlencode({'fields': S2_FIELDS})}"
    enriched, errors = {}, {}
    try:
        for start in range(0, len(ids), S2_BATCH_SIZE):
            batch = ids[start : start + S2_BATCH_SIZE]
            data = request_json("s2", url, {"ids": batch})
            if not (isinstance(data, list) and len(data) == len(batch)):
                raise SourceError("s2", "返回内容不是论文列表")
            # 查不到的论文为 null，保留片段自带的字段
            enriched.update((i, parse_record("s2", s2_record, p)) for i, p in zip(batch, data) if p is not None)
    except SourceError as e:
        errors["s2"] = "补齐论文元数据失败：" + " ".join(str(e).split())
    results = [{**paper, **enriched.get(paper["s2_id"], {}), **snippet} for paper, snippet in hits]
    return {"source": "s2", "count": len(results), "results": results, **({"errors": errors} if errors else {})}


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
    # 按页码翻页只能取前 10000 条，游标翻页过了第一页就要 key
    by_cursor = limit > 10000 and bool(api_key("openalex"))
    per_page = min(limit, 200)
    results, page, cursor = [], 1, "*"
    while True:
        position = {"cursor": cursor} if by_cursor else {"page": page}
        query = {**params, "select": select, "per-page": per_page, **position}
        data = request_json("openalex", f"{OPENALEX_API}/works?{urllib.parse.urlencode(query)}")
        meta = data.get("meta") if isinstance(data, dict) else None
        if not (isinstance(meta, dict) and isinstance(meta.get("count"), int) and isinstance(data.get("results"), list)):
            raise SourceError("openalex", "返回内容不是论文列表")
        if not by_cursor and min(limit, meta["count"]) > 10000:
            raise SourceError(
                "openalex",
                f"结果共 {meta['count']} 条，不带 key 时按页码翻页最多取 10000 条。"
                f"请设置 {key_setting('openalex')}，或把 --limit 减到 10000 以内",
            )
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


def openalex_search(query: str, year: str | None, limit: int) -> list:
    params = {"search": query}
    if year:
        params["filter"] = f"publication_year:{year}"
    return openalex_list(params, limit, abstract=True)[0]


def year_bounds(year: str) -> tuple[str, str]:
    start, _, end = year.partition("-")
    return start, end or start


def arxiv_text(element, tag: str) -> str:
    return " ".join((element.findtext(tag) or "").split())


def arxiv_record(entry) -> dict:
    arxiv = ARXIV_URL.search(entry.findtext(ATOM + "id") or "")  # 条目 id 带版本号
    published = entry.findtext(ATOM + "published") or ""
    return record(
        title=arxiv_text(entry, ATOM + "title"),
        authors=[arxiv_text(a, ATOM + "name") for a in entry.findall(ATOM + "author")],
        year=int(published[:4]) if published else None,
        venue="arXiv",
        abstract=arxiv_text(entry, ATOM + "summary"),
        doi=arxiv_text(entry, ARXIV_NS + "doi").lower(),
        arxiv_id=arxiv and arxiv.group(1),
    )


def arxiv_query(query: str) -> str:
    """去掉停用词，逐词加引号后用 AND 连接。原样传入时 arXiv 逐词取“或”，排在前面的结果常与检索词无关。"""
    words = [w.replace('"', "") for w in query.split()]
    words = [w for w in words if w.lower() not in ARXIV_STOPWORDS and any(c.isalnum() for c in w)]
    return " AND ".join(f'all:"{w}"' for w in words) or query


def arxiv_search(query: str, year: str | None, limit: int) -> list:
    query = arxiv_query(query)
    if year:  # 不加括号时结果数会变
        start, end = year_bounds(year)
        query = f"({query}) AND submittedDate:[{start}01010000 TO {end}12312359]"
    results = []
    while True:
        size = min(limit - len(results), 2000)  # 官方建议每次最多取 2000 条
        params = {"search_query": query, "start": len(results), "max_results": size}
        body = request("arxiv", f"{ARXIV_API}?{urllib.parse.urlencode(params)}")
        if body.strip() == b"Rate exceeded.":
            raise SourceError("arxiv", "请求被限流（Rate exceeded.）")
        try:
            feed = ET.fromstring(body)
        except ET.ParseError:
            feed = None
        if feed is None or feed.tag != ATOM + "feed":
            raise SourceError("arxiv", "返回内容不是 Atom XML")
        entries = feed.findall(ATOM + "entry")
        for entry in entries:  # 参数错误时返回 2xx，feed 里只有一条标题为 Error 的条目
            if entry.findtext(ATOM + "title") == "Error":
                raise SourceError("arxiv", f"返回了错误条目：{arxiv_text(entry, ATOM + 'summary')}")
        results += [parse_record("arxiv", arxiv_record, e) for e in entries]
        if len(entries) < size or len(results) >= limit:
            return results


def dblp_record(info: dict) -> dict:
    authors = (info.get("authors") or {}).get("author") or []
    if isinstance(authors, dict):  # 只有一个作者时是对象
        authors = [authors]
    doi = (info.get("doi") or "").lower()
    arxiv = ARXIV_DOI.fullmatch(doi)  # CoRR 记录带 arXiv 的 DataCite DOI
    return record(
        title=re.sub(r"\.$", "", html.unescape(info.get("title") or "")),  # DBLP 标题末尾带句点
        authors=[re.sub(r" \d{4}$", "", html.unescape(a["text"])) for a in authors],  # 去掉同名作者的编号，如 0001
        year=int(info["year"]) if info.get("year") else None,
        venue=info.get("venue"),
        doi=doi,
        arxiv_id=arxiv and arxiv.group(1),
        dblp_key=info.get("key"),
    )


def dblp_search(query: str, year: str | None, limit: int) -> list:
    if year:  # 不支持区间写法，展开成用竖线连接的多个年份
        start, end = year_bounds(year)
        query += " " + "|".join(f"year:{y}:" for y in range(int(start), int(end) + 1))
    results = []
    while True:
        size = min(limit - len(results), 1000)
        # app 参数绕过 Anubis 人机验证，见 docs/adr/0001-dblp-app-parameter.md
        params = {"q": query, "format": "json", "h": size, "f": len(results), "c": 0, "app": "literature-search"}
        data = request_json("dblp", f"{DBLP_API}?{urllib.parse.urlencode(params)}")
        hits = parse_record("dblp", lambda d: d["result"]["hits"].get("hit", []), data)  # 零结果时没有 hit
        if not isinstance(hits, list):
            raise SourceError("dblp", "返回内容不是论文列表")
        results += [parse_record("dblp", lambda hit: dblp_record(hit["info"]), hit) for hit in hits]
        if len(hits) < size or len(results) >= limit:
            return results


PAPER_LOOKUPS = {"s2": s2_paper, "openalex": openalex_paper}
SEARCHES = {"s2": s2_search, "openalex": openalex_search, "dblp": dblp_search, "arxiv": arxiv_search}  # 顺序即合并时的优先级
VENUE_ORDER = ["dblp", "openalex", "s2", "arxiv"]  # 合并时 venue 和 year 的优先级
PREPRINT_VENUES = {"arxiv", "arxiv.org", "arxiv (cornell university)", "corr"}  # 各数据源对 arXiv 的写法，OpenAlex 新旧两种


def dedup_keys(rec: dict) -> list:
    title = "".join(c for c in (rec.get("title") or "").lower() if c.isalnum())
    return [key for key in (("doi", rec.get("doi")), ("arxiv", rec.get("arxiv_id")), ("title", title)) if key[1]]


def merge(lists: dict, limit: int) -> list:
    """lists 为各数据源按排名排列的记录。任一去重键相同即归为一组，按各数据源的排名轮流取组。"""
    entries = [(source, rec) for source in SEARCHES for rec in lists.get(source, [])]  # 按优先级、再按排名
    parent = list(range(len(entries)))

    def root(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    owner = {}  # 去重键 -> 首个带这个键的记录
    for i, (_, rec) in enumerate(entries):
        for key in dedup_keys(rec):
            if key in owner:
                a, b = sorted((root(owner[key]), root(i)))
                parent[b] = a  # 组的根总是组内优先级最高的记录
            else:
                owner[key] = i
    groups = {}
    for i in range(len(entries)):
        groups.setdefault(root(i), []).append(entries[i])

    queues = [collections.deque(root(i) for i, (s, _) in enumerate(entries) if s == source) for source in SEARCHES]
    picked = {}  # 按取出顺序排列的组根
    while len(picked) < limit and any(queues):
        for queue in queues:
            while queue and queue[0] in picked:
                queue.popleft()
            if queue and len(picked) < limit:
                picked[queue.popleft()] = None

    results = []
    for group in map(groups.get, picked):
        merged, counts = {}, {}
        for _, rec in group:  # 缺失字段按优先级从组内补齐
            for field, value in rec.items():
                merged.setdefault(field, value)
            for source, count in rec.get("citation_counts", {}).items():
                counts.setdefault(source, count)
        # venue 和 year 取自同一条记录：按 VENUE_ORDER 取第一条正式 venue，都没有就落到顺序里最后一个数据源
        by_venue = sorted(group, key=lambda item: VENUE_ORDER.index(item[0]))  # 同一数据源内保持排名
        last = next(rec for source, rec in by_venue if source == by_venue[-1][0])
        chosen = next((rec for _, rec in by_venue if rec.get("venue") and rec["venue"].lower() not in PREPRINT_VENUES), last)
        for field in ("venue", "year"):
            if field in chosen:
                merged[field] = chosen[field]
            else:
                merged.pop(field, None)
        if counts:
            merged["citation_counts"] = counts
        merged["sources"] = list(dict.fromkeys(source for source, _ in group))
        results.append(merged)
    return results


def search_source(source: str, args) -> list:
    _budget.waited = 0.0  # 线程池的线程可能被复用
    return SEARCHES[source](args.query, args.year, args.limit)


def search(args) -> dict:
    with concurrent.futures.ThreadPoolExecutor(len(args.source)) as pool:
        futures = {source: pool.submit(search_source, source, args) for source in args.source}
    lists, errors = {}, {}
    for source, future in futures.items():
        try:
            lists[source] = future.result()
        except SourceError as e:
            errors[source] = " ".join(str(e).split())
    if not lists:  # 错误行写成 error: s2: <信息>; dblp: <信息>
        (source, message), *others = errors.items()
        raise SourceError(source, "; ".join([message] + [f"{s}: {m}" for s, m in others]))
    results = merge(lists, args.limit)
    return {"count": len(results), "results": results, **({"errors": errors} if errors else {})}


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


def source_list(text: str) -> list:
    """逗号分隔的数据源，按合并优先级排列。"""
    sources = text.split(",")
    unknown = [s for s in sources if s not in SEARCHES]
    if unknown:
        raise argparse.ArgumentTypeError(f"未知的数据源：{','.join(unknown)}，可选 {','.join(SEARCHES)}")
    return [s for s in SEARCHES if s in sources]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="literature_search.py", description="学术文献检索。")
    commands = parser.add_subparsers(dest="command", required=True)

    search_command = commands.add_parser(
        "search", help="在多个数据源检索论文，合并去重", description="同时检索多个数据源，合并去重，记录带完整摘要。"
    )
    search_command.add_argument("query", help="检索词。arXiv 去掉停用词后逐词用 AND 连接，其他数据源原样使用")
    search_command.add_argument(
        "--source", type=source_list, default=list(SEARCHES), help=f"逗号分隔的数据源，默认全部：{','.join(SEARCHES)}"
    )
    search_command.add_argument("--limit", type=positive_int, default=20, help="合并去重后的返回条数，默认 20")
    search_command.add_argument("--year", type=year_range, help="单个年份或闭区间，如 2023 或 2023-2025")
    search_command.add_argument("--output", metavar="FILE", help="把完整 JSON 写入文件，stdout 只输出摘要")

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

    snippets = commands.add_parser(
        "snippets",
        help="跨文献检索正文片段",
        description="在 S2 有全文的论文里检索正文片段（来自标题、摘要或正文），并补齐所属论文的元数据。",
    )
    snippets.add_argument("query", help="检索词，原样传给 S2")
    snippets.add_argument("--limit", type=positive_int, default=20, help=f"返回条数，默认 20，最多 {S2_SNIPPETS_CAP}")
    snippets.add_argument("--year", type=year_range, help="单个年份或闭区间，如 2023 或 2023-2025")
    snippets.add_argument("--output", metavar="FILE", help="把完整 JSON 写入文件，stdout 只输出摘要")
    commands.add_parser("config", help="报告两个 key 是否已在环境变量或 .env 文件中设置，不输出 key 的值")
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
    _budget.waited = 0.0
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "config":
        emit({var: bool(api_key(source)) for source, var in KEY_VARS.items()})
        return 0
    if args.command not in ("search", "snippets"):
        try:
            paper_id, implied = resolve_id(args.id)
        except ValueError as e:
            parser.error(str(e))
        if implied and args.source and args.source != implied:
            parser.error(f"{args.id} 只能查 {implied}，与 --source {args.source} 冲突")
        source = implied or args.source or DEFAULT_SOURCES[args.command]
        if source == "s2" and getattr(args, "sort", None):
            parser.error("--sort 只对 openalex 有效，S2 的施引文献不支持排序")
    if args.command == "snippets" and args.limit > S2_SNIPPETS_CAP:
        parser.error(f"--limit 最多 {S2_SNIPPETS_CAP}，S2 的正文片段接口不支持翻页")
    try:
        if args.command == "search":
            result = search(args)
        elif args.command == "snippets":
            result = s2_snippets(args)
        elif args.command == "paper":
            result = {"source": source, "count": 1, "results": [PAPER_LOOKUPS[source](paper_id)]}
        elif source == "s2":
            result = s2_links(paper_id, args)
        elif args.command == "citations":
            result = openalex_citations(paper_id, args)
        else:
            result = openalex_references(paper_id, args)
        emit(result, args.output)
        if result.get("errors"):
            failures = "; ".join(f"{source}: {message}" for source, message in result["errors"].items())
            print(f"warning: 部分请求失败，结果不完整：{failures}", file=sys.stderr)
    except SourceError as e:
        print(f"error: {e.source}: {' '.join(str(e).split())}", file=sys.stderr)
        return 1
    except OSError as e:  # 写 --output 文件或限速状态目录失败
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
