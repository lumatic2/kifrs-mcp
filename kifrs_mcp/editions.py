"""회계연도마다 다른 기준서의 판.

지금 시행 중인 판은 게시판의 목록에서 받고, 지난 판은 `editions.json` 에 적어 둔 파일에서 받는다.
판은 회계연도가 시작한 해로 부른다. 2026년판은 2026년에 시작한 회계연도에 쓴다.
"""
from __future__ import annotations

import json
from pathlib import Path

# {해: {"as_of": 게시판에서 그 판을 마지막으로 본 날, "entries": [기준서마다의 파일]}}
PAST: dict[int, dict] = {
    int(year): past for year, past in json.loads(
        Path(__file__).with_name("editions.json").read_text(encoding="utf-8")).items()
}


def choose(year: int | None, synced_on: str | None = None) -> int | None:
    """year 에 시작한 회계연도에 쓰는 판. 지금 시행 중인 판이면 None 이다.

    synced_on 은 지금 색인을 게시판에 맞춘 날이다. 그 전에 끝난 해의 판은 editions.json 에만 있다.
    """
    if year is None or year in PAST:
        return year
    if year > max(PAST):
        if not (synced_on and year < int(synced_on[:4])):
            return None
        raise ValueError(f"{year}년판은 이 버전에 없습니다. 터미널에서 `uvx kifrs-mcp@latest setup` 을 실행하거나, "
                         "Claude 앱에 설치했다면 https://kifrs.askewly.com 에서 새 설치 파일을 받으세요.")
    raise ValueError(f"{year}년판은 없습니다. 지난 판은 {', '.join(f'{y}년판' for y in PAST)}이 있고, "
                     "year 를 비우면 지금 시행 중인 판입니다.")
