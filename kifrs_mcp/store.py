"""기준서 문단을 SQLite 에 넣고 찾는다. 단어 검색은 FTS5 trigram 을 쓴다.

지금 시행 중인 판은 paths.DB_PATH, 지난 판은 그 옆의 kifrs-2026.db 처럼 판마다 파일이 하나다.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .paths import DB_PATH

_year: ContextVar[int | None] = ContextVar("year", default=None)


@contextmanager
def edition(year: int | None) -> Iterator[None]:
    """이 안에서는 그해 판의 DB 를 읽고 쓴다. None 이면 지금 시행 중인 판이다."""
    token = _year.set(year)
    try:
        yield
    finally:
        _year.reset(token)


def db_path() -> Path:
    year = _year.get()
    return DB_PATH.with_name(f"{DB_PATH.stem}-{year}.db") if year else DB_PATH


def _conn() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ── 스키마 ────────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS standard (
    id               TEXT PRIMARY KEY,   -- '1115', '1116', ...
    source           TEXT,               -- 원본 PDF 파일명
    total_paragraphs INTEGER,
    parsed_at        TEXT,
    ingested_at      TEXT
);

CREATE TABLE IF NOT EXISTS paragraph (
    standard    TEXT NOT NULL,
    no          TEXT NOT NULL,           -- '5', '한4.1', 'B5', '부록A'
    appendix    TEXT,                    -- 부록의 글자 'A', 딸린 글의 이름 'BC' / '적용사례' / '참고사항' / '실무지침' / '소수의견', 본문이면 NULL
    ko_added    INTEGER NOT NULL DEFAULT 0,
    page        INTEGER,
    section     TEXT,
    body        TEXT NOT NULL,
    ord         INTEGER NOT NULL,        -- 파일 안의 순서. 앞뒤 문단을 읽을 때 쓴다
    PRIMARY KEY (standard, no),
    FOREIGN KEY (standard) REFERENCES standard(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_paragraph_ord       ON paragraph(standard, ord);
CREATE INDEX IF NOT EXISTS idx_paragraph_section   ON paragraph(standard, section);
CREATE INDEX IF NOT EXISTS idx_paragraph_appendix  ON paragraph(standard, appendix);

-- 단어 색인. 띄어쓰기로 자르면 조사가 붙은 말을 못 찾으므로 세 글자씩 자른다
CREATE VIRTUAL TABLE IF NOT EXISTS paragraph_fts USING fts5(
    standard, no, section, body,
    content='paragraph', content_rowid='rowid',
    tokenize='trigram'
);
"""


def init_db() -> None:
    with _conn() as conn:
        conn.executescript(SCHEMA)


# ── 넣기 ──────────────────────────────────────────────────────────────────
def upsert_from_json(path: Path, *, rebuild_fts: bool = True) -> dict[str, Any]:
    """PDF 를 읽어 만든 JSON 한 개를 standard 와 paragraph 테이블에 넣는다.

    rebuild_fts=False 면 단어 색인을 이 기준서 몫만 고친다. 여러 권을 이어 넣을 때 빠르다.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    std = str(data["standard"])
    paragraphs = data.get("paragraphs", [])
    now = datetime.now().isoformat(timespec="seconds")

    with _conn() as conn:
        conn.execute(
            """
            INSERT INTO standard (id, source, total_paragraphs, parsed_at, ingested_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                source=excluded.source,
                total_paragraphs=excluded.total_paragraphs,
                parsed_at=excluded.parsed_at,
                ingested_at=excluded.ingested_at
            """,
            (std, data.get("source"), data.get("total_paragraphs", len(paragraphs)),
             data.get("parsed_at"), now),
        )
        if rebuild_fts:
            conn.execute("DELETE FROM paragraph WHERE standard=?", (std,))
        else:
            _delete_paragraphs(conn, std)
        # 같은 번호가 또 나오면(되풀이되는 부록 제목 등) 뒤에 #2, #3 을 붙인다
        seen: dict[str, int] = {}
        rows = []
        for i, p in enumerate(paragraphs):
            no = p["no"]
            seen[no] = seen.get(no, 0) + 1
            if seen[no] > 1:
                no = f"{no}#{seen[no]}"
            rows.append((
                std, no, p.get("appendix"),
                1 if p.get("ko_added") else 0,
                p.get("page"), p.get("section"),
                p.get("body") or "", i,
            ))
        conn.executemany(
            """
            INSERT INTO paragraph (standard, no, appendix, ko_added, page, section, body, ord)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        if rebuild_fts:
            # 단어 색인은 본문을 따로 갖지 않으므로 통째로 다시 만든다
            conn.execute("INSERT INTO paragraph_fts(paragraph_fts) VALUES('rebuild')")
        else:
            conn.execute(
                "INSERT INTO paragraph_fts(rowid, standard, no, section, body)"
                " SELECT rowid, standard, no, section, body FROM paragraph WHERE standard=?",
                (std,),
            )
    return {"standard": std, "paragraphs": len(paragraphs)}


def _delete_paragraphs(conn: sqlite3.Connection, standard: str) -> None:
    # 단어 색인에서 빼려면 본문이 지워지기 전에 같은 값을 줘야 한다
    conn.execute(
        "INSERT INTO paragraph_fts(paragraph_fts, rowid, standard, no, section, body)"
        " SELECT 'delete', rowid, standard, no, section, body FROM paragraph WHERE standard=?",
        (standard,),
    )
    conn.execute("DELETE FROM paragraph WHERE standard=?", (standard,))


def drop_standard(standard: str) -> None:
    with _conn() as conn:
        _delete_paragraphs(conn, standard)
        conn.execute("DELETE FROM standard WHERE id=?", (standard,))


# ── 읽기 ──────────────────────────────────────────────────────────────────
def get_paragraph(standard: str, no: str) -> dict[str, Any] | None:
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM paragraph WHERE standard=? AND no=?", (standard, no)
        ).fetchone()
        return dict(row) if row else None


def _like_snippet(body: str, query: str, window: int = 40) -> str:
    m = re.search(re.escape(query), body, re.IGNORECASE)
    if not m:
        return body[:120]
    s, e = max(0, m.start() - window), min(len(body), m.end() + window * 2)
    return f"{body[s:m.start()]}[{body[m.start():m.end()]}]{body[m.end():e]}"


# ── 검색어 다듬기 ────────────────────────────────────────────────────────
# 긴 질문은 모든 단어를 함께 담은 문단이 없어 결과가 빈다. 키워드만 뽑아 하나라도 맞는 문단을 찾는다.
# 형태소 분석기 없이 조사만 떼어 낸다.

_FTS_STOPWORDS = frozenset({
    "무엇", "무엇인가", "무엇인가요", "어떻게", "어떤", "경우", "대한", "대하여", "대해",
    "위한", "위하여", "위해", "따라", "또는", "그리고", "있는", "하는", "한다", "한가",
    "설명", "서술", "기술", "약술", "제시", "각각", "모두", "관련", "관하여", "관한",
    "이란", "이며", "인가", "되는", "되는가", "해야", "하며", "어디", "언제", "얼마",
    "이를", "이것", "그것", "있다", "한다면", "보유", "회사", "고객", "기준", "근거",
    "조항", "처리", "회계처리", "기준서", "어느", "그리", "몇개", "이내", "이후", "이전",
})

# 조사와 어미. 긴 것부터 뗀다
_JOSA = (
    "으로서", "으로써", "이라고", "에서는", "에게는", "으로", "로서", "로써", "라고",
    "이라", "에서", "에게", "에는", "까지", "부터", "처럼", "만큼", "보다", "조차",
    "마저", "이나", "거나", "든지", "라도", "이든", "에", "은", "는", "이", "가",
    "을", "를", "의", "와", "과", "도", "만", "로", "라", "며", "고", "나", "들",
)


def _strip_josa(tok: str) -> str:
    for j in _JOSA:
        if tok.endswith(j) and len(tok) - len(j) >= 2:
            return tok[: -len(j)]
    return tok


def extract_keywords(query: str) -> list[str]:
    """검색어에서 조사를 떼고 흔한 말을 뺀 키워드."""
    out: list[str] = []
    seen: set[str] = set()
    for tok in re.findall(r"[가-힣]+|[A-Za-z0-9]+", query):
        stem = tok if re.fullmatch(r"[A-Za-z0-9]+", tok) else _strip_josa(tok)
        if len(stem) < 2 or stem in _FTS_STOPWORDS:
            continue
        if stem not in seen:
            seen.add(stem)
            out.append(stem)
    return out


# 규정이 아니라 배경과 보기를 적은 글. 본문, 부록, 실무지침보다 뒤에 둔다
_ASIDE = "IFNULL(appendix IN ('BC', '적용사례', '참고사항', '소수의견'), 0)"


def search_fts(query: str, standard: str | None = None, limit: int = 20, *, rules_first: bool = True) -> list[dict[str, Any]]:
    """본문 검색. 검색어의 키워드 가운데 하나라도 맞는 문단을 bm25 순으로 돌려준다.

    단어 색인은 세 글자보다 짧은 말을 찾지 못하므로, 결과가 없으면 본문을 LIKE 로 훑는다.
    """
    aside = f"{_ASIDE} * {int(rules_first)}"
    keywords = extract_keywords(query)
    fts_terms = [k for k in keywords if len(k) >= 3]
    match_str = " OR ".join(f'"{k}"' for k in fts_terms) if fts_terms else None

    with _conn() as conn:
        rows = []
        if match_str:
            q = """
                SELECT p.standard, p.no, p.appendix, p.section, p.page,
                       snippet(paragraph_fts, 3, '[', ']', '…', 16) AS snippet
                FROM paragraph_fts
                JOIN paragraph p ON p.rowid = paragraph_fts.rowid
                WHERE paragraph_fts MATCH ?
            """
            params: list[Any] = [match_str]
            if standard:
                q += " AND p.standard=?"
                params.append(standard)
            # rank 는 bm25 라 드문 단어에 무게를 둔다. 잘 맞을수록 작은 음수다
            q += f" ORDER BY rank * (1 - 0.4 * {aside}) LIMIT ?"
            params.append(limit)
            try:
                rows = conn.execute(q, params).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if rows:
            return [dict(r) for r in rows]

        # 본문에 담긴 키워드가 많은 순으로 놓는다
        terms = keywords or [t for t in query.split() if t]
        if not terms:
            return []
        where = " OR ".join("body LIKE ?" for _ in terms)
        like_q = f"SELECT standard, no, appendix, section, page, body FROM paragraph WHERE ({where})"
        like_params: list[Any] = [f"%{t}%" for t in terms]
        if standard:
            like_q += " AND standard=?"
            like_params.append(standard)
        like_q += f" ORDER BY {aside}, standard, appendix, ord"  # 같은 점수면 기준서 차례, 본문 다음에 부록
        scored = []
        for r in conn.execute(like_q, like_params).fetchall():
            body = r["body"] or ""
            low = body.lower()
            hits = [t for t in terms if t.lower() in low]
            if hits:
                scored.append((len(hits), r, max(hits, key=len)))
        scored.sort(key=lambda x: -x[0])
        return [{
            "standard": r["standard"], "no": r["no"],
            "appendix": r["appendix"], "section": r["section"],
            "page": r["page"],
            "snippet": _like_snippet(r["body"] or "", probe),
        } for _, r, probe in scored[:limit]]


def get_context(standard: str, no: str, around: int = 2) -> list[dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT ord FROM paragraph WHERE standard=? AND no=?", (standard, no)
        ).fetchone()
        if not row:
            return []
        lo, hi = row["ord"] - around, row["ord"] + around
        rows = conn.execute(
            "SELECT * FROM paragraph WHERE standard=? AND ord BETWEEN ? AND ? ORDER BY ord",
            (standard, lo, hi),
        ).fetchall()
        return [dict(r) for r in rows]


def has_paragraphs() -> bool:
    """문단이 하나라도 있는지. 비었거나 깨진 DB 를 검색하기 전에 알아본다."""
    try:
        with _conn() as conn:
            return conn.execute("SELECT 1 FROM paragraph LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def has_standard(standard: str) -> bool:
    with _conn() as conn:
        return conn.execute("SELECT 1 FROM standard WHERE id=?", (standard,)).fetchone() is not None


def list_standards() -> list[dict[str, Any]]:
    with _conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id AS standard, source, total_paragraphs, parsed_at, ingested_at FROM standard ORDER BY id"
        ).fetchall()]


def list_sections(standard: str) -> list[dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT appendix, section, COUNT(*) AS paragraph_count, MIN(no) AS first_no
            FROM paragraph
            WHERE standard=?
            GROUP BY appendix, section
            ORDER BY MIN(ord)
            """,
            (standard,),
        ).fetchall()
        return [dict(r) for r in rows]
