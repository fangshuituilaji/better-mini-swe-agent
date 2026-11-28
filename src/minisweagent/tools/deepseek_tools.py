"""DeepSeek native tool endpoints: web_search, web_fetch, and ocr_file."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from minisweagent.config.providers import resolve_deepseek_tools_api_key, resolve_deepseek_tools_base_url
from minisweagent.tools.base import ToolSpec
from minisweagent.tools.files import _resolve_path

_DEFAULT_BASE_URL = "https://api.deepseek.com"
_DEFAULT_FETCH_MAX_CHARS = 12000
_MISSING_KEY_MSG = (
    "DEEPSEEK_API_KEY is not set (use /tools in TUI or `mini-extra tools set` to configure DeepSeek Tools API)"
)


def _get_api_key() -> str | None:
    key, _ = resolve_deepseek_tools_api_key()
    return key or None


def _base_url() -> str:
    return resolve_deepseek_tools_base_url() or _DEFAULT_BASE_URL


def _http_error(resp: requests.Response) -> dict[str, Any]:
    msg = resp.text.strip()
    try:
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            msg = data["error"].get("message") or msg
    except Exception:
        pass
    return {"output": "", "returncode": 1, "exception_info": f"HTTP {resp.status_code}: {msg}"}


def _web_search_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    api_key = _get_api_key()
    if not api_key:
        return {"output": "", "returncode": 1, "exception_info": _MISSING_KEY_MSG}
    query = str(args.get("query", "")).strip()
    if not query:
        return {"output": "", "returncode": 1, "exception_info": "Missing required argument: query"}
    count = max(1, min(20, int(args.get("count") or 5)))
    need_content = bool(args.get("need_content", False))

    resp = requests.post(
        f"{_base_url()}/v1/tools/search",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"query": query, "count": count, "need_content": need_content},
        timeout=30,
    )
    if not resp.ok:
        return _http_error(resp)

    results = resp.json().get("results", [])
    if not results:
        return {"output": f"No results found for: {query}", "returncode": 0, "exception_info": ""}

    blocks: list[str] = []
    for idx, item in enumerate(results, 1):
        title = item.get("title") or "(untitled)"
        url = item.get("url") or ""
        summary = (item.get("summary") or "").strip()
        lines = [f"{idx}. {title}", f"   URL: {url}"]
        if summary:
            lines.append(f"   {summary}")
        if need_content and (content := (item.get("content") or "").strip()):
            snippet = content[:1500] + ("..." if len(content) > 1500 else "")
            lines.append(f"   Content: {snippet}")
        blocks.append("\n".join(lines))
    return {"output": "\n\n".join(blocks), "returncode": 0, "exception_info": ""}


def _web_fetch_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    api_key = _get_api_key()
    if not api_key:
        return {"output": "", "returncode": 1, "exception_info": _MISSING_KEY_MSG}
    url = str(args.get("url", "")).strip()
    if not url:
        return {"output": "", "returncode": 1, "exception_info": "Missing required argument: url"}
    max_chars = max(500, int(args.get("max_chars") or _DEFAULT_FETCH_MAX_CHARS))

    resp = requests.post(
        f"{_base_url()}/v1/tools/fetch",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"url": url},
        timeout=30,
    )
    if not resp.ok:
        return _http_error(resp)

    page = resp.json()
    title = (page.get("title") or "").strip()
    content = (page.get("content") or "").strip()
    output = f"# {title}\n\n{content}" if title else content
    if len(output) > max_chars:
        output = output[:max_chars] + f"\n\n... (truncated at {max_chars} chars)"
    return {"output": output or "(empty page)", "returncode": 0, "exception_info": ""}


def _ocr_file_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    api_key = _get_api_key()
    if not api_key:
        return {"output": "", "returncode": 1, "exception_info": _MISSING_KEY_MSG}
    path_str = str(args.get("path", "")).strip()
    if not path_str:
        return {"output": "", "returncode": 1, "exception_info": "Missing required argument: path"}
    target = _resolve_path(path_str, cwd)
    if not target.exists():
        return {"output": "", "returncode": 1, "exception_info": f"File not found: {target}"}
    if target.is_dir():
        return {"output": "", "returncode": 1, "exception_info": f"Path is a directory: {target}"}

    purpose = str(args.get("purpose") or "text_recognition")
    if purpose not in ("text_recognition", "rich_layout_recognition"):
        purpose = "text_recognition"

    with target.open("rb") as f:
        resp = requests.post(
            f"{_base_url()}/v1/tools/ocr",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"purpose": purpose},
            files={"file": (target.name, f)},
            timeout=180,
        )
    if not resp.ok:
        return _http_error(resp)

    data = resp.json()
    pages = data.get("pages", [])
    page_count = data.get("page_count", len(pages))
    start_page = max(1, int(args.get("start_page") or 1))
    end_page = min(page_count, int(args.get("end_page") or page_count)) if page_count else 0

    rendered: list[str] = []
    for p in pages:
        page_num = int(p.get("index", 0)) + 1
        if start_page <= page_num <= end_page:
            text = (p.get("text") or "").strip()
            rendered.append(f"--- Page {page_num}/{page_count} ---\n{text}")
    output = "\n\n".join(rendered) if rendered else "(no text recognized)"
    return {"output": output, "returncode": 0, "exception_info": ""}


def _search_summary(args: dict[str, Any]) -> str:
    q = str(args.get("query", "")).strip()
    if len(q) > 36:
        q = q[:33] + "..."
    return f'"{q}"'


def _fetch_summary(args: dict[str, Any]) -> str:
    url = str(args.get("url", "")).strip()
    parsed = urlparse(url)
    short = f"{parsed.netloc}{parsed.path}" if parsed.netloc else url
    return short[:47] + "..." if len(short) > 50 else short


def _ocr_summary(args: dict[str, Any]) -> str:
    name = Path(str(args.get("path", ""))).name or str(args.get("path", ""))
    s, e = args.get("start_page"), args.get("end_page")
    if s is not None or e is not None:
        return f"{name} (p.{s or 1}-{e or ''})"
    return name


WEB_SEARCH_SPEC = ToolSpec(
    name="web_search",
    label="WebSearch",
    icon="🔍",
    read_only=True,
    handler=_web_search_handler,
    summarize=_search_summary,
    format_input=lambda args: f"web_search({args.get('query', '')!r}, count={args.get('count', 5)})",
    schema={
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web via DeepSeek Search API and return titles, URLs, and summaries.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (supports site: and OR operators)"},
                    "count": {"type": "integer", "description": "Number of results (1-20, default 5)"},
                    "need_content": {"type": "boolean", "description": "Include snippet of page content (default false)"},
                },
                "required": ["query"],
            },
        },
    },
)

WEB_FETCH_SPEC = ToolSpec(
    name="web_fetch",
    label="WebFetch",
    icon="🌐",
    read_only=True,
    handler=_web_fetch_handler,
    summarize=_fetch_summary,
    format_input=lambda args: f"web_fetch({args.get('url', '')!r})",
    schema={
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Fetch a web page via DeepSeek Fetch API and return clean Markdown text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "HTTP/HTTPS URL to fetch"},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return (default 12000)"},
                },
                "required": ["url"],
            },
        },
    },
)

OCR_FILE_SPEC = ToolSpec(
    name="ocr_file",
    label="OCR",
    icon="📑",
    read_only=True,
    handler=_ocr_file_handler,
    summarize=_ocr_summary,
    format_input=lambda args: f"ocr_file({args.get('path', '')!r}, purpose={args.get('purpose', 'text_recognition')!r})",
    schema={
        "type": "function",
        "function": {
            "name": "ocr_file",
            "description": "Extract text from local PDF, Word, PowerPoint, or image files via DeepSeek OCR API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Local file path (PDF, DOC/DOCX, PPT/PPTX, PNG/JPEG/WebP/...)"},
                    "purpose": {
                        "type": "string",
                        "enum": ["text_recognition", "rich_layout_recognition"],
                        "description": "Recognition mode (default text_recognition)",
                    },
                    "start_page": {"type": "integer", "description": "1-based start page filter"},
                    "end_page": {"type": "integer", "description": "1-based inclusive end page filter"},
                },
                "required": ["path"],
            },
        },
    },
)
