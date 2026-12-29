# Modified 2026-12-07: Chinese learning comments only; upstream logic unchanged.
# 修改说明：仅增加中文学习注释；保留上游代码、声明与项目 Apache-2.0 LICENSE。
# 模块作用：接收搜索参数字典，构造 arXiv 查询，发送 HTTP 请求，再整理结果。
# 输入如 {"query": "Gaussian Splatting", "max_results": 3}；输出是 List[TextContent]。
# 建议阅读：search_tool（说明书）→ handle_search（执行入口）→ _raw_arxiv_search，
# 再追 build_arxiv_search_url、_rate_limited_get 和 XML 解析函数。
# 本模块获取的是论文元数据和摘要，不下载或读取论文全文，也不访问本地笔记。
# 这些注释来自静态阅读，不表示联网、限流和模型调用已实际验证。
"""Search functionality for the arXiv MCP server."""

import json
import logging
import httpx
import asyncio
import xml.etree.ElementTree as ET
from urllib.parse import quote
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from dateutil import parser
import mcp.types as types
from mcp.types import ToolAnnotations
from ..config import Settings
from ..arxiv_api import (
    ARXIV_RATE_LIMITER,
    ArxivRateLimitError,
    retry_with_backoff,
)
from .content import CONTENT_WARNING

logger = logging.getLogger("arxiv-mcp-server")
settings = Settings()

# Tool defaults (#128): compact pages by default.
# 默认每页 5 篇是“没传 max_results 时用多少”；Settings.MAX_RESULTS 默认 50 是上限。
# 上限可由配置覆盖；两者都不是总命中数，也不保证一定能返回这么多篇。
DEFAULT_MAX_RESULTS = 5
DEFAULT_ABSTRACT_MODE = "snippet"
ABSTRACT_SNIPPET_CHARS = 280
ABSTRACT_MODES = ("none", "snippet", "full")
SORT_BY_VALUES = ("relevance", "date")
_ABSTRACT_TRUNCATION_MARK = "… [truncated]"

ARXIV_HEADERS = {
    "User-Agent": (
        f"{settings.APP_NAME}/{settings.APP_VERSION} "
        "(https://github.com/blazickjp/arxiv-mcp-server; research tool)"
    )
}

# Legacy retry constants for backward compatibility
# (now managed by retry_with_backoff in arxiv_api)
_HTTP_406_RETRY_AFTER_SECONDS = 600.0
_DEFAULT_RETRY_AFTER_SECONDS = 60.0
_HTTP_406_MAX_RETRIES = 1

RATE_LIMIT_MESSAGE = (
    "arXiv is rate limiting this IP (HTTP 429). " "Please wait before retrying."
)


# 失败/限流的公共包装：Python 字典 → json.dumps 得到 JSON 字符串
# → 放入 TextContent.text → 用列表返回给 call_tool。TextContent 是 MCP 内容对象。
def _status_response(
    status: str, message: str, **extra: Any
) -> List[types.TextContent]:
    """Return a structured {status, message} tool payload."""
    payload: Dict[str, Any] = {"status": status, "message": message}
    payload.update(extra)
    return [types.TextContent(type="text", text=json.dumps(payload, indent=2))]


# 一般失败用 status=error；server.py 随后会识别并抛异常，不能把它当成正常无结果。
def _error_response(message: str) -> List[types.TextContent]:
    """Structured error payload used by search_papers failure paths."""
    return _status_response("error", message)


# 持续限流用 status=rate_limited，并附建议等待秒数；不是 papers=[]，也不保证届时恢复。
# 共享层将 429/503/406 作为限流相关可重试状态处理。
def _rate_limited_response(
    message: str | None = None,
    *,
    retry_after_seconds: float | None = None,
    status_code: int = 429,
) -> List[types.TextContent]:
    """Soft rate-limit result so callers can continue without a bare Error: stall."""
    extra: Dict[str, Any] = {"http_status": status_code}
    if retry_after_seconds is None:
        retry_after_seconds = _DEFAULT_RETRY_AFTER_SECONDS
    extra["retry_after_seconds"] = retry_after_seconds
    return _status_response(
        "rate_limited",
        message or RATE_LIMIT_MESSAGE,
        **extra,
    )


# 由 _raw_arxiv_search 调用，具体限流/重试在 arxiv_api.py。
# 进程内共享请求门让请求串行，开始时间至少间隔约 3 秒；不是跨进程、全机器限流。
# 每次尝试经门执行，退避等待时释放门；次数、退避及时间预算交给 retry_with_backoff。
# 不能把共享层的时间预算直接说成整个 Agent 任务的硬超时。
async def _rate_limited_get(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """Make an HTTP request through the process-wide arXiv request gate with retry.

    Retries HTTP 429/503/406 and timeouts/connection errors with exponential backoff.
    Uses the unified retry_with_backoff infrastructure from arxiv_api.
    Rate limiter lock is acquired per attempt, not held through sleeps.
    """

    async def single_request() -> httpx.Response:
        """Single request wrapped with rate limiting."""

        async def request() -> httpx.Response:
            response = await client.get(url, headers=ARXIV_HEADERS)
            # 把 HTTP 失败状态转成异常，外层据异常类型/状态决定是否重试，而不是重试所有失败。
            response.raise_for_status()
            return response

        # Rate limiter only holds lock for the actual request
        return await ARXIV_RATE_LIMITER.run_async(request)

    # Retry logic outside rate limiter so lock is released during sleeps
    return await retry_with_backoff(
        single_request,
        max_retries=settings.ARXIV_MAX_RETRIES,
        initial_backoff=settings.ARXIV_INITIAL_BACKOFF,
        max_backoff=settings.ARXIV_MAX_BACKOFF,
        max_total_time=float(settings.ARXIV_MAX_TOTAL_TIME),
        operation_name="arXiv API request",
    )


# arXiv API endpoint for raw queries (bypasses arxiv package URL encoding issues)
# Use HTTPS to avoid redirect from http -> https
ARXIV_API_URL = "https://export.arxiv.org/api/query"

# XML namespaces used in arXiv Atom feed
ARXIV_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}

# Valid arXiv category prefixes for validation
VALID_CATEGORIES = {
    "cs",
    "econ",
    "eess",
    "math",
    "physics",
    "q-bio",
    "q-fin",
    "stat",
    "astro-ph",
    "cond-mat",
    "gr-qc",
    "hep-ex",
    "hep-lat",
    "hep-ph",
    "hep-th",
    "math-ph",
    "nlin",
    "nucl-ex",
    "nucl-th",
    "quant-ph",
}


_USER_QUERY_FIELD_PREFIXES = (
    "ti:",
    "au:",
    "abs:",
    "cat:",
    "co:",
    "jr:",
    "rn:",
    "all:",
)


# 供 _scope_user_query 检测字段；只做字符串包含判断，不是完整查询语法解析器。
def _user_query_has_field_prefix(query: str) -> bool:
    """Return True if the user already targeted an arXiv search field."""
    lowered = query.lower()
    return any(prefix in lowered for prefix in _USER_QUERY_FIELD_PREFIXES)


# 普通词限制到标题 ti: 或摘要 abs:，避免误匹配作者名。
# 例如 Gaussian → (ti:(Gaussian) OR abs:(Gaussian))；已有字段的查询只加括号。
def _scope_user_query(query: str) -> str:
    """Group a user query and keep unprefixed terms in title/abstract.

    Bare tokens are mapped by arXiv to ``all:``, which includes authors. A
    short ``OR`` term such as ``MoE`` then matches author-name fragments
    (for example ``Moe Jafari`` or ``Mo Zhou``). Under date sort that
    collapses to "newest papers in these categories."
    """
    query = query.strip()
    if not query:
        return query
    if _user_query_has_field_prefix(query):
        return f"({query})"
    return f"(ti:({query}) OR abs:({query}))"


# 构建提交日期范围；dateutil.parser 接受多种日期写法，不是严格只接受 YYYY-MM-DD。
# 此处也未检查起止日期先后，不能把错误提示当成已经实现的完整校验。
def _format_submitted_date_filter(
    date_from: Optional[str], date_to: Optional[str]
) -> str:
    """Build an arXiv submittedDate range using spaces around TO."""
    try:
        if date_from:
            start_date = parser.parse(date_from).strftime("%Y%m%d0000")
        else:
            start_date = "199107010000"  # arXiv started July 1991

        if date_to:
            end_date = parser.parse(date_to).strftime("%Y%m%d2359")
        else:
            end_date = datetime.now().strftime("%Y%m%d2359")
    except (ValueError, TypeError) as e:
        logger.error(f"Error parsing dates: {e}")
        raise ValueError(f"Invalid date format. Use YYYY-MM-DD format: {e}")

    # Spaces, not pre-baked '+TO+'. Percent-encoding then yields %20TO%20,
    # which decodes to the required range operator. Encoding a literal '+'
    # as %2B is what breaks the arxiv package date filter.
    return f"submittedDate:[{start_date} TO {end_date}]"


# 由 URL 构造函数调用，返回未编码的查询字符串。
# 关键词、分类、日期条件用 AND 连接；多个分类用 OR，括号保留分组关系。
def build_arxiv_search_query(
    query: str,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    categories: Optional[List[str]] = None,
) -> str:
    """Return the unencoded arXiv search_query string."""
    query_parts: list[str] = []

    if query.strip():
        query_parts.append(_scope_user_query(query))

    if categories:
        category_filter = " OR ".join(f"cat:{cat}" for cat in categories)
        query_parts.append(f"({category_filter})")

    if date_from or date_to:
        date_filter = _format_submitted_date_filter(date_from, date_to)
        query_parts.append(date_filter)
        logger.debug(f"Added date filter: {date_filter}")

    if not query_parts:
        raise ValueError("No search criteria provided")

    return " AND ".join(query_parts)


# 由 _raw_arxiv_search 调用，把查询、排序、分页拼成 URL。
# quote 是 URL 百分号编码，保证空格等字符正确传输；不是 JSON 编码或完整安全校验。
def build_arxiv_search_url(
    query: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    sort_by: str = "relevance",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    categories: Optional[List[str]] = None,
    start: int = 0,
    sort_order: str = "descending",
) -> str:
    """Build a raw arXiv API URL with a percent-encoded search_query."""
    final_query = build_arxiv_search_query(
        query,
        date_from=date_from,
        date_to=date_to,
        categories=categories,
    )
    logger.debug(f"Raw API query: {final_query}")

    sort_map = {
        "relevance": "relevance",
        "date": "submittedDate",
    }
    order = sort_order if sort_order in ("ascending", "descending") else "descending"
    encoded_query = quote(final_query, safe="")
    start = max(0, int(start))
    base_params = (
        f"start={start}"
        f"&max_results={max_results}"
        f"&sortBy={sort_map.get(sort_by, 'relevance')}"
        f"&sortOrder={order}"
    )
    return f"{ARXIV_API_URL}?search_query={encoded_query}&{base_params}"


# 由 handle_search 调用，返回 (论文字典列表, 总命中数或 None)。
# 这里直接使用 httpx 访问 Atom API，不经过 config.py 的 arxiv.Client。
async def _raw_arxiv_search(
    query: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    sort_by: str = "relevance",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    categories: Optional[List[str]] = None,
    start: int = 0,
    sort_order: str = "descending",
) -> tuple[List[Dict[str, Any]], Optional[int]]:
    """
    Perform arXiv search using raw HTTP requests.

    This bypasses the arxiv Python package to avoid URL encoding issues
    with date filters. The arxiv package encodes '+' as '%2B' which breaks
    the submittedDate:[YYYYMMDD TO YYYYMMDD] syntax.

    Returns (papers, total_results) where total_results is the OpenSearch
    corpus hit count from the Atom feed, not the page size.
    """
    url = build_arxiv_search_url(
        query,
        max_results=max_results,
        sort_by=sort_by,
        date_from=date_from,
        date_to=date_to,
        categories=categories,
        start=start,
        sort_order=sort_order,
    )
    logger.debug(f"Raw API URL: {url}")

    # Make the request via rate-limited helper with generous timeout for slow searches
    # 分别设置连接、读取、写入和连接池等待超时；单项超时不等于整个任务总超时。
    timeout = httpx.Timeout(
        connect=float(settings.ARXIV_CONNECT_TIMEOUT),
        read=float(settings.get_request_timeout()),
        write=30.0,
        pool=30.0,
    )
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await _rate_limited_get(client, url)

    # arXiv 返回 Atom XML 文本，不是 JSON；先解析成 Python 论文字典列表，
    # 再取 OpenSearch 总命中数。给客户端的 JSON 是我们重新组织的。
    papers = _parse_arxiv_atom_response(response.text)
    return papers, _parse_opensearch_total_results(response.text)


# 从 XML 提取全部匹配论文的总数；缺失或不能转整数就返回 None，不拿本页数冒充。
def _parse_opensearch_total_results(xml_text: str) -> Optional[int]:
    """Return arXiv OpenSearch totalResults, or None if the feed omits it."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    elem = root.find("opensearch:totalResults", ARXIV_NS)
    if elem is None:
        # Some feeds use a different prefix or the 1.0 namespace.
        for child in list(root):
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "totalResults":
                elem = child
                break
    if elem is None or elem.text is None:
        return None
    try:
        return int(elem.text.strip())
    except ValueError:
        return None


# 入口等函数调用它处理 None、空白、大小写，拒绝不支持的摘要模式；这是运行时校验。
def _normalize_abstract_mode(value: Any) -> str:
    """Return a valid abstract_mode or raise ValueError."""
    if value is None:
        return DEFAULT_ABSTRACT_MODE
    if not isinstance(value, str):
        raise ValueError(
            "abstract_mode must be one of: none, snippet, full "
            f"(got {type(value).__name__})"
        )
    mode = value.strip().lower()
    if mode not in ABSTRACT_MODES:
        raise ValueError(
            f"abstract_mode must be one of: none, snippet, full (got {value!r})"
        )
    return mode


# 规范化排序，仅接受 relevance/date；类型提示本身不会替代这段显式校验。
def _normalize_sort_by(value: Any) -> str:
    """Return a valid sort_by or raise ValueError.

    Only the documented values ``relevance`` and ``date`` are accepted.
    Aliases such as ``submittedDate`` are intentionally rejected (HOLD).
    """
    if value is None:
        return "relevance"
    if not isinstance(value, str):
        allowed = ", ".join(SORT_BY_VALUES)
        raise ValueError(f"Invalid sort_by value {value!r}. Allowed values: {allowed}")
    sort_by = value.strip().lower()
    if sort_by not in SORT_BY_VALUES:
        allowed = ", ".join(SORT_BY_VALUES)
        raise ValueError(f"Invalid sort_by value {value!r}. Allowed values: {allowed}")
    return sort_by


# 取前约 280 字符并另加截断标记，最终字符串可能超过 280 字符。
# 这是固定字符切片，不是模型总结，也不保证在句子边界截断。
def _snippet_abstract(abstract: str, max_chars: int = ABSTRACT_SNIPPET_CHARS) -> str:
    """Return a deterministic bounded abstract snippet, marked when truncated."""
    if len(abstract) <= max_chars:
        return abstract

    # Fixed-length slice (no word-boundary heuristics) for stable output.
    return abstract[:max_chars].rstrip() + _ABSTRACT_TRUNCATION_MARK


# 复制每篇论文的字典再处理摘要：none 去掉摘要；snippet 返回片段；full 保留完整摘要。
# full 仍只是摘要，不是 PDF 正文；三种模式均不会取得全文。
def _apply_abstract_mode(
    papers: List[Dict[str, Any]], abstract_mode: str
) -> List[Dict[str, Any]]:
    """Project paper dicts according to abstract_mode without mutating inputs."""
    mode = _normalize_abstract_mode(abstract_mode)
    projected: List[Dict[str, Any]] = []
    for paper in papers:
        item = dict(paper)
        if mode == "none":
            item.pop("abstract", None)
        elif mode == "snippet":
            abstract = item.get("abstract")
            if isinstance(abstract, str):
                item["abstract"] = _snippet_abstract(abstract)
        # mode == "full": keep abstract as parsed
        projected.append(item)
    return projected


# 由 handle_search 组装 Python 字典：returned 是本页数，total_results 是远端总命中数。
# next_start 是下一页偏移；总数未知时不虚构。正常零篇也走此结构，通常 returned=0。
# content_warning 只是外部内容提示，不会自动消除内容中的恶意指令。
def _build_search_response(
    papers: List[Dict[str, Any]],
    *,
    total_results: Optional[int] = None,
    has_more: Optional[bool] = None,
    start: int = 0,
    abstract_mode: str = DEFAULT_ABSTRACT_MODE,
) -> Dict[str, Any]:
    """Assemble search JSON. Never report page size as total_results.

    Pagination mirrors read_paper / content helpers: ``start`` is the
    zero-based offset for this page and ``next_start`` is set when more
    results remain (otherwise None). ``abstract_mode`` is echoed so
    clients can continue pagination with the same projection.
    """
    returned = len(papers)
    start = max(0, int(start))
    mode = _normalize_abstract_mode(abstract_mode)
    response: Dict[str, Any] = {
        "returned": returned,
        "start": start,
        "abstract_mode": mode,
        "papers": papers,
    }
    # Once per response (#230): avoid repeating EXTERNAL CONTENT on every abstract.
    if mode != "none":
        response["content_warning"] = CONTENT_WARNING
    if total_results is not None:
        response["total_results"] = total_results
        if has_more is None:
            has_more = total_results > (start + returned)
    if has_more is not None:
        response["has_more"] = bool(has_more)
    if response.get("has_more"):
        response["next_start"] = start + returned
    else:
        response["next_start"] = None
    return response


# 逐个解析 XML entry，抽取 ID、标题、作者、摘要、分类、日期、PDF 链接。
# ARXIV_NS 将 atom/arxiv 等前缀映射到命名空间，帮助 find 找到标签。
# 缺 ID 的条目跳过，部分缺失字段用空值；XML 解析失败抛 ValueError，由入口回传错误。
def _parse_arxiv_atom_response(xml_text: str) -> List[Dict[str, Any]]:
    """Parse arXiv Atom XML response into paper dictionaries."""
    results = []

    try:
        root = ET.fromstring(xml_text)

        for entry in root.findall("atom:entry", ARXIV_NS):
            # Extract paper ID from the id URL
            id_elem = entry.find("atom:id", ARXIV_NS)
            if id_elem is None or id_elem.text is None:
                continue

            # ID format: http://arxiv.org/abs/XXXX.XXXXX or http://arxiv.org/abs/category/XXXXXXX
            paper_id = id_elem.text.split("/abs/")[-1]
            # Remove version suffix for short ID
            short_id = paper_id.split("v")[0] if "v" in paper_id else paper_id

            # Title
            title_elem = entry.find("atom:title", ARXIV_NS)
            title = (
                title_elem.text.strip().replace("\n", " ")
                if title_elem is not None and title_elem.text
                else ""
            )

            # Authors
            authors = []
            for author in entry.findall("atom:author", ARXIV_NS):
                name_elem = author.find("atom:name", ARXIV_NS)
                if name_elem is not None and name_elem.text:
                    authors.append(name_elem.text)

            # Abstract/Summary
            summary_elem = entry.find("atom:summary", ARXIV_NS)
            abstract = (
                summary_elem.text.strip().replace("\n", " ")
                if summary_elem is not None and summary_elem.text
                else ""
            )

            # Categories
            categories = []
            for cat in entry.findall("arxiv:primary_category", ARXIV_NS):
                term = cat.get("term")
                if term:
                    categories.append(term)
            for cat in entry.findall("atom:category", ARXIV_NS):
                term = cat.get("term")
                if term and term not in categories:
                    categories.append(term)

            # Published date
            published_elem = entry.find("atom:published", ARXIV_NS)
            published = (
                published_elem.text
                if published_elem is not None and published_elem.text
                else ""
            )

            # PDF URL
            pdf_url = None
            for link in entry.findall("atom:link", ARXIV_NS):
                if link.get("title") == "pdf":
                    pdf_url = link.get("href")
                    break
            if not pdf_url:
                pdf_url = f"http://arxiv.org/pdf/{paper_id}"

            results.append(
                {
                    "id": short_id,
                    "versioned_id": paper_id,
                    "title": title,
                    "authors": authors,
                    "abstract": abstract,
                    "categories": categories,
                    "published": published,
                    "url": pdf_url,
                    "resource_uri": f"arxiv://{short_id}",
                }
            )

    except ET.ParseError as e:
        logger.error(f"Failed to parse arXiv XML response: {e}")
        raise ValueError(f"Failed to parse arXiv API response: {e}")

    return results


# 这是工具说明对象，不是执行函数：list_tools 返回它，客户端据此向模型介绍工具。
# name 用于路由，description 解释用途，inputSchema 描述输入格式。
# readOnlyHint/openWorldHint 是行为提示，不是权限沙箱；实际行为取决于代码与环境。
# Schema 要求 query 且禁止额外字段，但 max_results 没写 minimum/maximum；
# 不能看到描述里的“max: 50”就认定严格范围校验已实现。
search_tool = types.Tool(
    name="search_papers",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    description=(
        "Search arXiv by query with optional categories, date range, sort, and pagination.\n\n"
        "Query: prefer quoted phrases; ti:/au:/abs:/cat:; AND/OR/ANDNOT. "
        "Unprefixed terms match title+abstract (not authors). "
        "Use categories (cs.AI, cs.LG, cs.CL, cs.CV, cs.MA, cs.RO, stat.ML, quant-ph). "
        "Catalog/examples: README 'search_papers query guide'.\n\n"
        "Dates YYYY-MM-DD (date_from/date_to). sort_by relevance|date. "
        "max_results default 5 (cap 50). abstract_mode none|snippet|full (default snippet). "
        "start default 0; response: total_results, returned, has_more, next_start, "
        "abstract_mode. Pass next_start with same abstract_mode. "
        "Use get_abstract after compact search — not after abstract_mode=full.\n\n"
        "arXiv ~3s between requests (server-side). Transient 429/503 are retried "
        "with backoff; persistent rate limits return status=rate_limited."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "arXiv query string. Prefer quoted phrases and ti:/au:/abs:/cat: "
                    "field prefixes; AND/OR/ANDNOT supported."
                ),
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum results to return (default: 5, max: 50).",
            },
            "start": {
                "type": "integer",
                "minimum": 0,
                "description": (
                    "Zero-based result offset (default: 0). Pass next_start from a "
                    "previous response to fetch the next page."
                ),
            },
            "abstract_mode": {
                "type": "string",
                "enum": ["none", "snippet", "full"],
                "description": (
                    "Abstract projection (default snippet ~280 chars, marked if "
                    "truncated; full=complete; none=omit)."
                ),
            },
            "date_from": {
                "type": "string",
                "description": "Inclusive start date (YYYY-MM-DD).",
            },
            "date_to": {
                "type": "string",
                "description": "Inclusive end date (YYYY-MM-DD).",
            },
            "categories": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "arXiv category filters (e.g. ['cs.LG', 'cs.AI']). Strongly "
                    "improves relevance."
                ),
            },
            "sort_by": {
                "type": "string",
                "enum": ["relevance", "date"],
                "description": (
                    "Sort by 'relevance' (default) or 'date' (newest first)."
                ),
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)


# 只检查分类前缀，例如 cs.不存在 的前缀 cs 也能通过；不是完整子分类白名单。
# 这不是防注入或目录访问安全机制。
def _validate_categories(categories: List[str]) -> bool:
    """Validate that all provided categories are valid arXiv categories."""
    for category in categories:
        if "." in category:
            prefix = category.split(".")[0]
        else:
            prefix = category
        if prefix not in VALID_CATEGORIES:
            logger.warning(f"Unknown category prefix: {prefix}")
            return False
    return True


# 当前所有分支都原样返回查询，主要判断和提示长查询；不要把函数名理解成复杂优化。
# 真正限定普通词到标题/摘要的步骤在 _scope_user_query。
def _optimize_query(query: str) -> str:
    """Minimal query optimization - preserve user intent while fixing obvious issues."""

    # Don't modify queries with existing field specifiers (ti:, au:, abs:, cat:)
    if any(
        field in query
        for field in ["ti:", "au:", "abs:", "cat:", "AND", "OR", "ANDNOT"]
    ):
        logger.debug("Field-specific or boolean query detected - no optimization")
        return query

    # Don't modify queries that are already quoted
    if query.startswith('"') and query.endswith('"'):
        logger.debug("Pre-quoted query detected - no optimization")
        return query

    # For very long queries (>10 terms), suggest user be more specific rather than auto-converting
    terms = query.split()
    if len(terms) > 10:
        logger.warning(
            f"Very long query ({len(terms)} terms) - consider using quotes for phrases or field-specific searches"
        )

    # Only optimization: preserve the original query exactly as intended
    return query


# 真正执行入口，由 server.call_tool 的 search_papers 分支调用。
# arguments 是普通 Python 字典；.get(key, 默认值) 处理未传字段，["query"] 缺失会抛 KeyError。
# 返回 List[TextContent]；客户端需要从 text 中解析 JSON，才能得到 papers 等字段。
async def handle_search(arguments: Dict[str, Any]) -> List[types.TextContent]:
    """Handle paper search requests via the arXiv Atom API.

    Always uses raw HTTP so OpenSearch ``totalResults`` (corpus hit count)
    is available for every query — including those without date filters
    (see #189). Raw requests also avoid the arxiv package URL-encoding
    bug that breaks ``submittedDate`` ranges.
    """
    try:
        # 例：未传数量用 5，传 100 默认压到 50；这里只限制上界，未限制为正数。
        # int(...) 可能接受数值字符串或截断浮点数；这不是严格、完整的参数校验。
        max_results = min(
            int(arguments.get("max_results", DEFAULT_MAX_RESULTS)),
            settings.MAX_RESULTS,
        )
        # start 是从 0 开始的偏移；负数压成 0，无法转整数也回退 0。
        # 这是容错选择，不是所有非法参数都会明确报错。
        start_arg = arguments.get("start", 0)
        try:
            start = max(0, int(start_arg))
        except (TypeError, ValueError):
            start = 0
        try:
            abstract_mode = _normalize_abstract_mode(
                arguments.get("abstract_mode", DEFAULT_ABSTRACT_MODE)
            )
        except ValueError as e:
            return _error_response(str(e))
        base_query = arguments["query"]
        date_from_arg = arguments.get("date_from")
        date_to_arg = arguments.get("date_to")
        categories = arguments.get("categories")
        try:
            sort_by_arg = _normalize_sort_by(arguments.get("sort_by", "relevance"))
        except ValueError as e:
            return [
                types.TextContent(
                    type="text",
                    text=json.dumps({"status": "error", "message": str(e)}),
                )
            ]

        logger.debug(
            "Starting search with query: %r, max_results: %s, start: %s, "
            "abstract_mode: %s",
            base_query,
            max_results,
            start,
            abstract_mode,
        )

        # Validate categories if provided
        if categories and not _validate_categories(categories):
            return _error_response(
                "Invalid category provided. Please check arXiv category names."
            )

        try:
            # await 下游 HTTP 搜索，得到论文列表和总数后处理摘要模式，再组织分页响应。
            optimized_query = _optimize_query(base_query) if base_query.strip() else ""
            results, total_results = await _raw_arxiv_search(
                query=optimized_query,
                max_results=max_results,
                sort_by=sort_by_arg,
                date_from=date_from_arg,
                date_to=date_to_arg,
                categories=categories,
                start=start,
            )
            results = _apply_abstract_mode(results, abstract_mode)

            logger.info(f"Search completed: {len(results)} results returned")
            # 先生成 Python 字典，再由下方 json.dumps 转为 JSON 字符串并装入 TextContent 列表。
            # SDK 处理外层 MCP 协议；text 内部的这段 JSON 需要客户端自行解析。
            response_data = _build_search_response(
                results,
                total_results=total_results,
                start=start,
                abstract_mode=abstract_mode,
            )

            return [
                types.TextContent(type="text", text=json.dumps(response_data, indent=2))
            ]

        # 持续限流走专门分支；HTTP 或解析失败走 error；正常零篇走上面的成功结构。
        # 三者应分别处理，不能统一解释成“没有相关论文”。
        except ArxivRateLimitError as e:
            logger.warning("arXiv search rate limited after retries: %s", e)
            return _rate_limited_response(
                str(e),
                retry_after_seconds=e.retry_after_seconds,
                status_code=e.status_code,
            )
        except httpx.HTTPStatusError as e:
            logger.error(f"arXiv API HTTP error: {e}")
            # Never leak upstream URLs (parity with get_abstract / #166).
            status = e.response.status_code if e.response is not None else "unknown"
            return _error_response(f"arXiv API HTTP error (HTTP {status})")
        except ValueError as e:
            return _error_response(str(e))

    except ArxivRateLimitError as e:
        logger.warning("arXiv search rate limited after retries: %s", e)
        return _rate_limited_response(
            str(e),
            retry_after_seconds=e.retry_after_seconds,
            status_code=e.status_code,
        )
    # 兜底捕获剩余参数/网络等异常，记录日志并返回 error；部分路径直接带出异常字符串，
    # 不能声称所有错误文本都已脱敏，后续 Agent 仍需补充错误分类与脱敏。
    except Exception as e:
        logger.error(f"Unexpected search error: {e}")
        return _error_response(str(e))
