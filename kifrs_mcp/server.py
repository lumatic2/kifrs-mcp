"""MCP 서버: 단어 검색과 문단 읽기."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from . import __version__, editions, freshness, revisions, store
from .index_state import NO_INDEX, index_ready

# 읽기 전용 표시가 없으면 codex 가 승인 없이 부르지 못한다
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}

mcp = FastMCP("kifrs", version=__version__, instructions="""\
한국채택국제회계기준(K-IFRS)과 일반기업회계기준의 본문을 찾아 읽는다. 기억으로 답하지 말고 문단을 읽은 뒤 기준서와 문단 번호를 댄다.

기준서는 회계연도에 따라 판이 다르다. year 에 회계연도가 시작한 해를 넣으면 그해 판을 읽고, 비우면 지금 시행 중인 판을 읽는다. \
2026년에 시작한 회계연도를 결산하면 year=2026 이다. 2027년에 시작하는 회계연도부터는 제1118호가 제1001호를 대신한다. \
어느 회계연도인지에 따라 답이 달라지면 먼저 묻고, 답에 어느 해의 판인지 밝힌다. \
결과의 as_of 는 그 글이 시행 중인 것을 게시판에서 마지막으로 확인한 날이다. outdated 가 붙어 있으면 그 내용을 사용자에게 알린다.

결과의 appendix 가 비었으면 본문이고 A, B 처럼 글자 하나면 부록이다. BC(결론도출근거), 적용사례, 참고사항, 실무지침, 소수의견은 \
본문에 딸린 글이라, 근거로 댈 때 그렇다고 밝힌다.""")

Year = Annotated[int | None, Field(description="회계연도가 시작한 해. 비우면 지금 시행 중인 판")]


@contextmanager
def _edition(year: int | None, standard: str | None = None):
    """그해 판의 색인을 열고, 결과에 판을 붙이는 함수를 준다. 열 수 없으면 무엇을 하면 되는지 알려 준다."""
    status = freshness.load_status()
    try:
        past = editions.choose(year, status.get("synced_on"))
    except ValueError as e:
        raise ToolError(str(e))
    with store.edition(past):
        if not index_ready():
            raise ToolError(f"{past}년판의 색인이 없습니다. 터미널에서 `uvx kifrs-mcp setup` 을 실행하세요." if past else NO_INDEX)
        if standard and not store.has_standard(standard):
            raise ToolError(_elsewhere(standard, past))
        freshness.watch(status)
        yield lambda found: freshness.label(found, past, status)


def _elsewhere(standard: str, here: int | None) -> str:
    for year in (None, *editions.PAST):
        with store.edition(year):
            if year != here and index_ready() and store.has_standard(standard):
                return f"{standard} 은(는) 이 판에 없습니다. " + (
                    f"{year}년판에 있으니 year={year} 로 찾으세요." if year else "지금 시행 중인 판에 있으니 year 를 비우고 찾으세요.")
    return f"{standard} 이(가) 없습니다. list_standards 에서 번호를 확인하세요."


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def list_standards(year: Year = None) -> list[dict]:
    """기준서 목록. K-IFRS 는 1116, 일반기업회계기준은 gaap_18, 특수분야는 special_5003 처럼 부른다."""
    with _edition(year) as label:
        titles = revisions.titles()
        return label([{"standard": s["standard"], "title": titles.get(s["source"]), **s} for s in store.list_standards()])


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def search(query: str, standard: str | None = None, limit: int = 20, year: Year = None) -> list[dict]:
    """본문에 실제로 쓰였을 법한 회계 용어로 찾는 단어 검색. 결과가 어긋나면 다른 용어로 다시 찾는다. standard 로 한 기준서만 볼 수 있다."""
    with _edition(year, standard) as label:
        return label(store.search_fts(query, standard, limit=limit))


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def list_sections(standard: str, year: Year = None) -> list[dict]:
    """기준서 하나의 절 차례."""
    with _edition(year, standard):
        return store.list_sections(standard)


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def get_paragraph(standard: str, no: str, year: Year = None) -> dict | None:
    """문단 하나의 본문."""
    with _edition(year, standard) as label:
        return label(store.get_paragraph(standard, no))


@mcp.tool(output_schema=None, annotations=READ_ONLY)
def get_context(standard: str, no: str, around: int = 2, year: Year = None) -> list[dict]:
    """문단과 앞뒤 문단의 본문."""
    with _edition(year, standard) as label:
        return label(store.get_context(standard, no, around))
