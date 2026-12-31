"""색인이 있는지, 어느 규칙으로 나눈 것인지. 서버와 명령이 함께 쓴다(서로의 무거운 부품을 불러오지 않게 따로 둔다)."""
from __future__ import annotations

from . import store
from .paths import HOME

# 문단을 나누는 규칙이 바뀌면 올린다. 중간 파일과 색인 기록의 이름에 들어가, 다음 setup 이 PDF 를 다시 읽는다
PARSER_VERSION = 4
INDEXED_PATH = HOME / f"indexed-v{PARSER_VERSION}.json"

NO_INDEX = "아직 색인이 없습니다. 터미널에서 `uvx kifrs-mcp setup` 을 먼저 실행하세요."


def index_ready() -> bool:
    # 파일이 없을 때 DB 를 열면 빈 파일이 생기므로 먼저 본다
    return store.db_path().exists() and store.has_paragraphs()
