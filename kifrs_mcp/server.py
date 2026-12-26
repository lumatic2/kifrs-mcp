"""MCP 서버: 단어 검색과 문단 읽기."""
from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from . import store
from .index_state import NO_INDEX, index_ready

# 읽기 전용 표시가 없으면 codex 가 승인 없이 부르지 못한다
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}

mcp = FastMCP("kifrs")


def _need_index() -> None:
    if not index_ready():
        raise ToolError(NO_INDEX)


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def list_standards() -> list[dict]:
    """기준서 목록. K-IFRS 는 1116 처럼, 일반기업회계기준은 gaap_18 처럼 부른다."""
    _need_index()
    return store.list_standards()


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def search(query: str, standard: str | None = None, limit: int = 20) -> list[dict]:
    """본문에 실제로 쓰였을 법한 회계 용어로 찾는 단어 검색. 결과가 어긋나면 다른 용어로 다시 찾는다. standard 로 한 기준서만 볼 수 있다."""
    _need_index()
    return store.search_fts(query, standard, limit=limit)


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def list_sections(standard: str) -> list[dict]:
    """기준서 하나의 절 차례."""
    _need_index()
    return store.list_sections(standard)


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def get_paragraph(standard: str, no: str) -> dict | None:
    """문단 하나의 본문."""
    _need_index()
    return store.get_paragraph(standard, no)


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def get_context(standard: str, no: str, around: int = 2) -> list[dict]:
    """문단과 앞뒤 문단의 본문."""
    _need_index()
    return store.get_context(standard, no, around)
