"""색인이 있는지. 서버와 명령이 함께 쓴다(명령이 fastmcp 까지 불러오지 않게 따로 둔다)."""
from __future__ import annotations

from . import store

NO_INDEX = "아직 색인이 없습니다. 터미널에서 `uvx kifrs-mcp setup` 을 먼저 실행하세요."


def index_ready() -> bool:
    # 파일이 없을 때 DB 를 열면 빈 파일이 생기므로 먼저 본다
    return store.db_path().exists() and store.has_paragraphs()
