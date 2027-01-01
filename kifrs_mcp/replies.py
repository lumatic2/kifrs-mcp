"""질의회신을 한국회계기준원 게시판에서 받아 SQLite 에 넣고 찾는다.

기준서와 따로 `replies.db` 하나에 둔다. 판이 바뀌어도 질의회신은 그대로이기 때문이다. 게시판의 목록을 post 표에 먼저
적고 본문을 하나씩 채우므로, 끊기면 남은 것만 이어서 받는다. 받은 본문은 그대로 남아 있어 나누는 규칙이 바뀌면
다시 받지 않고 reply 와 cites 표만 새로 만든다.

더는 쓰지 않는 종전기업회계기준의 게시판(016004)은 뺐다. 지금도 쓰는 것은 일반기업회계기준의 번호로 다시 올라와 있다.
"""
from __future__ import annotations

import html
import json
import math
import re
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any, Callable, Iterable, Iterator, NamedTuple

import requests

from . import attachments, kasb, store
from .editions import PAST
from .lock import alone
from .paths import DB_PATH

DB = DB_PATH.with_name("replies.db")
VERSION = 1   # 본문을 나누거나 문단을 잇는 규칙이 바뀌면 올린다
DELAY = 1.0   # 게시판에 요청을 보내는 간격(초)
WHOLE = timedelta(days=30)  # 목록을 모두 다시 읽는 주기. 고치거나 폐기한 글은 이때 맞춘다
SITE = "002000000000000"


class Board(NamedTuple):
    name: str               # 게시판이 글의 「분류」에 적는 이름
    kind: str               # 답에 붙는 이름
    official: bool          # 한국회계기준원이나 IFRS 해석위원회가 정해진 절차를 거쳐 낸 답
    note: str               # 이 글을 근거로 댈 때 알아야 할 것
    attached: bool = False  # 글이 화면이 아니라 첨부 파일에 있다


_ASKED = "질의에 적힌 조건에서만 성립하는 답이고, 그 일이 있던 때 시행된 기준을 따랐다."
_PERSONAL = "한국회계기준원 연구원의 개인 견해다. 정규 절차를 거치지 않아 공식 의견과 다를 수 있다."
BOARDS = {
    "016001": Board("한국채택국제회계기준", "K-IFRS 질의회신", True, _ASKED, attached=True),
    "016008": Board("정착지원TF", "정착지원TF 논의내용", False, "한국회계기준원의 담당 연구원이 정리한 참고 자료다. 공식 의견과 다를 수 있다.", attached=True),
    "016002": Board("IFRS 해석위원회 논의 결과", "IFRS 해석위원회 논의 결과", True, "IFRS 해석위원회가 기준을 고치지 않기로 하며 밝힌 설명을 한국회계기준원이 옮긴 것이다."),
    "016005": Board("K-IFRS 신속처리질의", "K-IFRS 신속처리질의", False, _PERSONAL),
    "016003": Board("일반기업회계기준", "일반기업회계기준 질의회신", True, _ASKED),
    "016006": Board("일반기준 신속처리질의", "일반기업회계기준 신속처리질의", False, _PERSONAL),
}
GAAP = {"016003", "016006"}
TF = "016008"  # 글 하나에 안건이 여럿이다


class Post(NamedTuple):
    """게시판의 글 하나."""
    board: str
    seq: str
    title: str
    replied_on: str
    published_on: str
    files: tuple[tuple[str, str, str], ...] = ()  # (파일 번호, 차례, 이름)
    topic: str = ""                               # 목록에 적힌 기준서. 정착지원TF 에만 있다

    @property
    def sign(self) -> str:
        """목록에 적힌 것. 이것이 달라지면 글을 다시 받는다."""
        return json.dumps(self[2:], ensure_ascii=False)


def url(board: str, seq: str) -> str:
    return f"{kasb.BASE}/front/board/View{board}.do?seq={seq}&ctgCd={board}&siteCd={SITE}"


# ── 게시판 읽기 ───────────────────────────────────────────────────────────
_LINK = re.compile(r"(?s)fn_Detail\('(\d+)',\s*'(\d+)'\)[^>]*>(.*?)</a>")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")
_STRUCK = re.compile(r"(?i)</?(?:strike|del|s)>")


def _plain(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _title(fragment: str) -> str:
    """제목. 폐기한 글은 제목에 줄을 그어 두었는데, 그 표시가 글자로 적혀 있다."""
    raw = html.unescape(fragment)
    title = _plain(_STRUCK.sub("", raw))
    return title + " (폐기)" if _STRUCK.search(raw) and "폐기" not in title else title


def read_list(page: str) -> tuple[list[Post], list[Post], int]:
    """목록 한 쪽의 (글, 맨 위에 늘 걸려 있는 공지, 첫 글의 차례). 오래된 글이 1번이라, 첫 쪽에서는 차례가 곧 글의 수다."""
    page = re.sub(r"(?s)<!--.*?-->", "", page)
    posts, notices, top = [], [], 0
    for row in re.findall(r"(?s)<tr>(.*?)</tr>", page[page.find("<tbody"):page.find("</tbody>")]):
        cells = re.findall(r"(?s)<td[^>]*>(.*?)</td>", row)
        link = _LINK.search(row)
        if not link:
            continue
        days = [*(_DAY.search(cell) for cell in cells[-2:])]
        post = Post(link[2], link[1], _title(link[3]), *(day[0] if day else "" for day in days),
                    tuple((f.file_no, f.file_seq, f.filename) for f in kasb.read_files(row)),
                    "" if "fn_Detail" in cells[1] else _plain(cells[1]))
        order = _plain(cells[0])
        (posts if order.isdigit() else notices).append(post)
        if order.isdigit() and not top:
            top = int(order)
    return posts, notices, top


def read_view(page: str) -> tuple[dict[str, str], str]:
    """상세 화면의 (표에 적힌 것, 본문). 본문은 문단 하나나 표의 행 하나가 한 줄이다."""
    page = re.sub(r"(?s)<!--.*?-->", "", page)
    at = page.find('class="board_view_cont')
    head, body = page[:at], page[page.find(">", at) + 1:]
    info = {_plain(k): _plain(v) for k, v in re.findall(r"(?s)<th[^>]*>([^<]*)</th>\s*<td[^>]*>((?:(?!<table|</td>).)*)</td>", head)}
    title = re.search(r'(?s)<h3 class="sub_tit_h3 sty02">(.*?)</h3>', head)
    info["제목"] = _title(title[1]) if title else ""
    body = re.split(r">\s*목록\s*<|<script", body, maxsplit=1)[0]
    body = re.sub(r"[\r\n]+", " ", body)
    body = re.sub(r"(?i)<t[dh][^>]*>(.*?)</t[dh]>", lambda m: re.sub(r"(?i)<(?:br|/p|/div|/li)[^>]*>", " ", m[1]) + " | ", body)
    body = re.sub(r"(?i)<(?:br|/p|/li|/tr|/h\d|/div)[^>]*>", "\n", body)
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip(" |") for line in html.unescape(re.sub(r"<[^>]*>?", "", body)).split("\n"))
    return info, "\n".join(line for line in lines if line)


def _list_page(session, name: str, page: int, **search: str) -> tuple[list[Post], list[Post], int]:
    found = read_list(kasb.read_page(session.get(
        f"{kasb.BASE}/front/board/{name}.do", params={"siteCd": SITE, "page": page, **search}, timeout=40)))
    time.sleep(DELAY)
    return found


def _view(session, board: str, seq: str) -> str:
    r = session.get(url(board, seq), timeout=40)
    time.sleep(DELAY)
    return kasb.read_page(r)


def _lost(session, board: str, posts: list[Post], missing: int, seen: set[str]) -> list[Post]:
    """목록에서 빠진 글. 같은 날의 글이 두 쪽에 걸치면 하나가 두 번 나오고 다른 하나가 빠진다.

    빠진 글은 두 번 나온 글과 회신일자가 같고 번호가 가깝다. 아직 못 본 번호를 가까운 것부터 열어 본다.
    """
    found: list[Post] = []
    twice = [post for post, n in Counter(posts).items() if n > 1]
    for step in range(1, 41):
        for seq in dict.fromkeys(str(int(post.seq) + side * step) for post in twice for side in (1, -1)):
            if len(found) == missing:
                return found
            if seq in seen:
                continue
            seen.add(seq)
            try:
                page = _view(session, board, seq)
            except requests.HTTPError:  # 그 번호의 글이 없다
                continue
            info, _ = read_view(page)
            if info.get("분류") == BOARDS[board].name and info.get("회신일자") in {post.replied_on for post in twice}:
                files = tuple((f.file_no, f.file_seq, f.filename) for f in kasb.read_files(page))
                found.append(Post(board, seq, info["제목"], info["회신일자"], info.get("공개일", ""), files))
    return found


def fetch_list(session, say: Callable[[str], None] = print) -> list[Post]:
    """게시판에 지금 있는 글 모두. 폐기한 번호를 모은 정비목록도 함께 준다."""
    lists: dict[str, list[Post]] = {}
    counts: dict[str, int] = {}
    notes: list[Post] = []
    for board, about in BOARDS.items():
        lists[board], notices, counts[board] = _list_page(session, f"List{board}", 1)
        notes += [n for n in notices if "정비목록" in n.title]
        for page in range(2, math.ceil(counts[board] / 10) + 1):
            say(f"[질의회신 목록 {about.kind} {page}/{math.ceil(counts[board] / 10)}]")
            lists[board] += _list_page(session, f"List{board}", page)[0]
    seen = {post.seq for posts in [*lists.values(), notes] for post in posts}
    for board, posts in lists.items():
        posts += _lost(session, board, posts, counts[board] - len(set(posts)), seen)
    every = dict.fromkeys(post for posts in [*lists.values(), notes] for post in posts)
    # 엑셀만 붙은 글은 질의회신이 아니라 옛 번호와 새 번호를 견준 표다
    return [p for p in every if not (p.files and all(f[2].endswith(".xlsx") for f in p.files))]


def fetch_new(session, since: date) -> list[Post]:
    """since 부터 공개한 글. 모든 게시판을 합친 목록을 먼저 보고, 새 글이 있는 게시판만 읽는다."""
    found: list[Post] = []
    for page in range(1, 100):
        posts = _list_page(session, "allReplySummaryList", page, replySummary="Y", categoryList="", searchfield="ALL", searchword="",
                           s_date_start=since.isoformat(), s_date_end=date.today().isoformat())[0]
        found += posts
        if len(posts) < 10:
            break
    new: list[Post] = []
    for board in {p.board for p in found} & BOARDS.keys():
        wanted = {p.seq for p in found if p.board == board}
        for page in range(1, 100):
            posts = _list_page(session, f"List{board}", page)[0]
            new += [p for p in posts if p.seq in wanted]
            wanted -= {p.seq for p in posts}
            if not wanted or not posts:
                break
    return new


def _download(session, post: Post, kinds: str) -> list[str]:
    """첨부 파일마다의 글."""
    texts = []
    for file_no, file_seq, name in post.files:
        if re.search(rf"\.(?:{kinds})$", name, re.I):
            r = session.post(f"{kasb.BASE}/commonFile/fileDownload.do", data={"fileNo": file_no, "fileSeq": file_seq},
                             headers={"Referer": url(post.board, post.seq)}, timeout=120)
            r.raise_for_status()
            time.sleep(DELAY)
            texts.append("\n".join(attachments.read(r.content)))
    return texts


def fetch_text(session, post: Post) -> str:
    """글 하나의 본문. 첨부에 있는 것은 첨부를 읽고, 거기 답이 없으면 화면의 글을 읽는다."""
    text = ""
    if post.board not in BOARDS or BOARDS[post.board].attached:
        # 같은 글을 두 형식으로 함께 올렸으면 한글 파일을 읽는다
        text = "\n".join(_download(session, post, "hwpx?") or _download(session, post, "pdf"))
        if post.board not in BOARDS or post.board == TF or split(text)["answer"]:
            return text
    info, body = read_view(_view(session, post.board, post.seq))
    return f"관련 회계기준\n{info.get('기준서 명', '')}\n본문\n{body}\n{text}".rstrip()


# ── 나누기 ────────────────────────────────────────────────────────────────
PARTS = {
    "question": "질의 질의내용 질의요약 질의사항 질의현황 배경및질의 사실조회내용 현황 상황 쟁점사항 이슈사항",
    "answer": "회신 회신내용 회신요약 검토내용과결정 조사결과와결론 논의내용 주요논의내용 공개된논의내용 재논의내용 추가논의필요사항 향후계획",
    "basis": "판단근거",
    "rules": "관련회계기준 관련규정 관련기준서등 관련기준및참고자료 관련규정및참고자료",
    "extra": "참고자료",
    "keywords": "색인어",
    "preface": "본문",  # 어느 절에도 들지 않는 글
}
_PART_OF = {name: part for part, names in PARTS.items() for name in names.split()}
_MARKS = re.compile(r"^(?:[IVⅠⅡⅢⅣⅤ]+|\d|[⑴-⒇])\s*\.?\s*(?=\D)|^참고\s*\.?\s*\d*\s*\||[(\[]안[)\]]|\([^()]*\)$|\d\)$|[\s\[\]<>【】□●•:|]")
_INLINE = re.compile(r"[ \t]*(\[(?:질의|회신|관련 ?회계기준)\])[ \t]*|[ \t]*(?=\[색인어\])")  # 제목과 글을 한 줄에 적은 것이 있다
_KEYWORDS = re.compile(r"\W*색인어\W+(?=\w)")
# 글마다 되풀이되는 알림. 조심할 것은 답마다 note 로 알린다
_NOTICE = re.compile(r"""\W*(?:
    이\ 자료는\ 한국회계기준원이 | (?:동\ )?질의에\ 대한\ 회신은\ 주어진 | 한국회계기준원의\ 질의회신\ ?요약은\ 공개
    | 그러므로\ 이\ 자료 | 신속처리질의’는\ 신속한 | 본\ 자료[는의] | K-IFRS\ 질의회신\ 요약$ | 질의회신\ Reference$
    | (?:Notice|알림)$ | Copyright\ © | The\ Korean\ translation | 이\ (?:국제회계기준위원회의|IASB)
)""", re.X)
_ASIDE = re.compile(r"\W*이 참고 ?자료는 ‘K-IFRS")


def _head(line: str) -> str:
    """번호와 괄호를 뗀 제목. `II. 회신 내용` → `회신내용`"""
    return _MARKS.sub("", _MARKS.sub("", line))


def split(text: str) -> dict[str, str]:
    """본문을 PARTS 로 나눈다."""
    parts: dict[str, list[str]] = {part: [] for part in PARTS}
    here = "preface"
    for line in _INLINE.sub(lambda m: f"\n{m[1]}\n" if m[1] else "\n", text).split("\n"):
        line = line.strip().removeprefix("| ")
        if not line or _NOTICE.match(line):
            continue
        if _ASIDE.match(line):
            here = "extra"
            continue
        mark = _KEYWORDS.match(line)
        part = "keywords" if mark else _PART_OF.get(_head(line))
        if part:
            # 참고 자료에 든 절은 참고 자료로 둔다
            here = here if here == "extra" and part != "rules" else part
            line = line[mark.end():] if mark else ""
        elif here == "keywords" and not line.startswith("ㅁ"):
            here = "preface"
        if line:
            parts[here].append(line)
    if not parts["answer"]:
        _guess(parts)
    joined = {part: "\n".join(lines) for part, lines in parts.items()}
    joined["keywords"] = ", ".join(filter(None, (w.strip(" ㅁ.") for w in re.split(r"[,\n]", joined["keywords"]))))
    return joined


def _guess(parts: dict[str, list[str]]) -> None:
    """회신의 제목이 그림으로 들어간 PDF 가 있다. `5 (질의) …` 의 다음 번호부터를 회신으로 본다."""
    for part in ("question", "preface"):
        lines = parts[part]
        asked = [n for n, line in enumerate(lines) if re.match(r"\d+ \(질의", line)]
        answers = [n for n, line in enumerate(lines) if asked and n > asked[-1] and re.match(r"\d+ ", line)]
        if answers:
            parts["answer"] = lines[answers[0]:]
            about, asking = [line for line in lines if line.startswith("ㅁ")], lines[:answers[0]]
            parts[part] = []
            parts["question"] = [line for line in asking if line not in about]
            parts["rules"] += [line for line in about if re.match(r"ㅁ (?:기업회계기준|재무보고|일반기업)", line)]
            parts["keywords"] += [line for line in about if line not in parts["rules"] and "KQA" not in line]
            return
    if not parts["question"]:
        parts["answer"], parts["preface"] = parts["preface"], []


_AGENDA = re.compile(r"(?:(안건)\s*\.?\s*\d*|\d{1,2}(?:[-~]\d{1,2})?)\s*\|\s*([^|\n]+)")


def _agenda(text: str) -> list[tuple[str, str]]:
    """정착지원TF 의 논의를 안건마다 (제목, 글)로 나눈다."""
    lines = [line.strip() for line in text.split("\n")]
    contents = {re.sub(r"\s|^[\d~.-]+", "", line[:m.start()]) for line in lines if (m := re.search(r"\s+\d+$", line))}  # 차례
    rows = [(n, m) for n, line in enumerate(lines) if (m := _AGENDA.fullmatch(line))]
    if any(m[1] for _, m in rows):
        rows = [(n, m) for n, m in rows if m[1]]
    starts = [(n, re.sub(r"\d\)$", "", m[2]).strip()) for n, m in rows if re.sub(r"\s", "", m[2]) in contents
              or any(_PART_OF.get(_head(after)) == "question" for after in lines[n + 1:n + 4])]
    return [(title, "\n".join(lines[n + 1:end])) for (n, title), (end, _) in zip(starts, [*starts[1:], (len(lines), "")])]


_NUMBER = re.compile(r"\[?\s*(20\d\d-[IG]\s?-?\s?K[QA]{2}\s?\d{3}|GKQA\s?\d\d-\d{3})\s*\]?[\s,._]*")
_CHANGED = re.compile(r"\s*\(\s*(?:(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*)?(폐기|수정)\s*\)?")


def _name(title: str) -> dict[str, str | None]:
    """게시판의 제목을 번호, 제목, 폐기한 날, 고친 날로 나눈다. 날이 적혀 있지 않으면 빈 글이다."""
    m = _NUMBER.search(title)
    rest = title[:m.start()] + title[m.end():] if m else title
    when = {kind: "-".join((y, mo.zfill(2), d.zfill(2))) if y else "" for y, mo, d, kind in _CHANGED.findall(rest)}
    return {"number": _number(m[1]) if m else None, "title": _CHANGED.sub("", rest).strip(" _."),
            "withdrawn": when.get("폐기"), "revised": when.get("수정")}


def _number(text: str) -> str:
    """질의회신 번호를 한 가지로 적는다. 게시판에는 KQA 를 KAQ 로 잘못 적은 것이 섞여 있다."""
    return re.sub(r"[\s\[\]]", "", text).upper().replace("KAQ", "KQA")


# ── 관련 문단 ─────────────────────────────────────────────────────────────
_IFRS = {"IAS": 1000, "IFRS": 1100, "IFRIC": 2100, "SIC": 2000}
_NO = r"(?:[한실결소])?(?:[A-Z]{1,3})?\d+(?:\.A?\d+)*(?:의\d+)?[A-Z]{0,2}(?![\d%년월일개원])"
_SUB = r"(?:\s?[⑴-⒇㈎-㈛①-⑳]|\s?\([a-z\d가-힣]{1,3}\))*"
_ITEM = rf"{_NO}{_SUB}(?:\s?[~∼～–-]\s?{_NO}{_SUB})?"
_MENTION = re.compile(
    rf"제\s?(?P<std>\d{{4}})\s?호|(?<![\d.])(?P<bare>[12]\d{{3}})(?:(?=\s?호|\s?문단)|\.(?P<bare_no>{_NO}))"
    rf"|(?<![A-Za-z])(?P<ifrs>IAS|IFRS|IFRIC|SIC)[ -]?(?P<n>\d{{1,2}})(?!\d)(?:\.(?P<ifrs_no>{_NO}))?|제\s?(?P<chapter>\d{{1,2}})\s?장"
    rf"|(?P<frame>개념체계)|문단\s?(?P<list>{_ITEM}(?:\s?(?:,|·|ㆍ|및|와|과|또는)\s?(?:문단\s?)?{_ITEM})*)")
Known = dict[str, dict[str, int]]  # {기준서: {문단: 차례}}


def known_paragraphs() -> Known:
    """두 판의 색인에 있는 문단. 지금 판에 없는 기준서는 지난 판에서 가져온다."""
    known: Known = {}
    for year in (None, *PAST):
        with store.edition(year):
            if store.db_path().exists():
                for std, nos in store.paragraph_orders().items():
                    known.setdefault(std, nos)
    return known


def _expand(nos: dict[str, int], items: str) -> Iterator[str]:
    """`3.1.1, B63~B63B` 에서 색인에 있는 문단을 하나씩."""
    for item in re.finditer(_ITEM, items):
        ends = re.findall(_NO, re.sub(_SUB + r"(?=\s?[~∼～–,-]|$)", "", item[0]))
        first, last = ends[0], ends[-1]
        if first in nos and last in nos and 0 < nos[last] - nos[first] <= 80:
            yield from (no for no, at in nos.items() if nos[first] <= at <= nos[last])
        else:
            yield from (no for no in (first, last) if no in nos)


def cited(parts: dict[str, str], known: Known, gaap: bool) -> tuple[list[str], list[tuple[str, str]]]:
    """(다룬 기준서, 근거로 댄 문단). 참고 자료에만 나온 것은 넣지 않는다."""
    named: Counter[str] = Counter()
    found: dict[tuple[str, str], None] = {}

    def add(std: str, items: str) -> None:
        for no in _expand(known.get(std, {}), items):
            found[std, no] = None

    only = ""  # 관련 회계기준이 하나뿐이면, 기준서를 대지 않은 문단은 거기 것이다
    for part in ("rules", "question", "answer", "basis"):
        std = only
        for line in parts[part].split("\n"):
            end = None
            for m in _MENTION.finditer(line):
                if m["list"]:
                    for item in re.split(r",|·|ㆍ|및|와|과|또는", m["list"]) if gaap else (m["list"],):
                        chapter = re.match(r"\s*(?:문단\s?)?[실결소]?(\d{1,2})\.", item) if gaap else None
                        add(f"gaap_{int(chapter[1]):02d}" if chapter else std, item)
                    continue
                if m["std"] or m["bare"] or m["ifrs"]:
                    std = m["std"] or m["bare"] or str(_IFRS[m["ifrs"]] + int(m["n"]))
                elif m["chapter"] and gaap:
                    std = f"gaap_{int(m['chapter']):02d}"
                elif m["frame"]:
                    std = "gaap_재무회계개념체계" if gaap else "재무보고를_위한_개념체계"
                else:
                    continue
                end = m.end()
                named[std] += 100 if part == "rules" else 1
                add(std, m["bare_no"] or m["ifrs_no"] or "")
            if part == "rules":  # 기준서 뒤에 번호만 늘어놓거나, 번호로 시작하는 기준서의 문단을 그대로 옮겨 놓았다
                if end is not None:
                    add(std, line[end:])
                elif m := re.match(rf"{_NO}(?=\s|[가-힣‘“(])", line):
                    add(std, m[0])
        if part == "rules" and len(named) == 1:
            only = next(iter(named))
    return [std for std, _ in named.most_common() if std in known or re.fullmatch(r"[12]\d{3}", std)][:6], list(found)


# ── 넣기 ──────────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS post (       -- 게시판의 글
    seq   TEXT PRIMARY KEY,
    board TEXT NOT NULL,
    sign  TEXT NOT NULL,                -- 목록에 지금 적힌 것
    got   TEXT,                         -- 본문을 받을 때 목록에 적혀 있던 것. sign 과 다르면 다시 받는다
    text  TEXT
);
CREATE TABLE IF NOT EXISTS reply (      -- 질의회신. 글 하나에 하나이고, 정착지원TF 만 안건마다 하나다
    id        TEXT PRIMARY KEY,         -- '40697', 안건은 '40664.1'
    seq       TEXT NOT NULL REFERENCES post(seq) ON DELETE CASCADE,
    number    TEXT,                     -- '2026-I-KQA004'. 해석위원회, 신속처리질의, 정착지원TF 에는 없다
    title     TEXT NOT NULL,
    withdrawn TEXT,                     -- 폐기한 날. 날을 모르면 빈 글
    revised   TEXT,
    standards TEXT NOT NULL,
    keywords  TEXT, question TEXT, answer TEXT, basis TEXT, rules TEXT, extra TEXT
);
CREATE INDEX IF NOT EXISTS idx_reply_seq    ON reply(seq);
CREATE INDEX IF NOT EXISTS idx_reply_number ON reply(number);
CREATE TABLE IF NOT EXISTS cites (      -- 질의회신이 근거로 댄 문단
    standard TEXT NOT NULL,
    no       TEXT NOT NULL,
    reply    TEXT NOT NULL REFERENCES reply(id) ON DELETE CASCADE,
    PRIMARY KEY (standard, no, reply)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_cites_reply ON cites(reply);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


@contextmanager
def _open() -> Iterator[sqlite3.Connection]:
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                # 도중에 꺼져도 반만 바뀌지 않게 한 번에 한다
                conn.executescript("BEGIN IMMEDIATE; DROP TABLE IF EXISTS cites; DROP TABLE IF EXISTS reply;" + SCHEMA)
                _rebuild(conn, known_paragraphs())
                conn.execute(f"PRAGMA user_version = {VERSION}")
            yield conn
    finally:
        conn.close()


def _put(conn: sqlite3.Connection, post: Post, text: str, known: Known) -> None:
    """본문을 나눠 넣는다. 있던 것은 바꾼다."""
    conn.execute("DELETE FROM reply WHERE seq=?", (post.seq,))
    if post.board not in BOARDS:
        return
    name = _name(post.title)
    items = [(post.seq, name, text)]
    if post.board == TF:
        items = [(f"{post.seq}.{n}", {**name, "title": title}, f"관련 회계기준\n{post.topic}\n본문\n{body}")
                 for n, (title, body) in enumerate(_agenda(text), 1)]
    for key, named, body in items:
        parts = split(body)
        if "더 이상 유효하지 않게 되었음" in parts["answer"]:
            named["withdrawn"] = named["withdrawn"] or ""
        standards, paragraphs = cited(parts, known, post.board in GAAP)
        conn.execute(
            "INSERT INTO reply (id, seq, number, title, withdrawn, revised, standards, keywords, question, answer, basis, rules, extra)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, post.seq, named["number"], named["title"], named["withdrawn"], named["revised"], json.dumps(standards, ensure_ascii=False),
             *(parts[part] for part in ("keywords", "question", "answer", "basis", "rules", "extra"))))
        conn.executemany("INSERT OR IGNORE INTO cites VALUES (?,?,?)", [(std, no, key) for std, no in paragraphs])


def _post(row: sqlite3.Row) -> Post:
    title, replied, published, files, topic = json.loads(row["sign"])
    return Post(row["board"], row["seq"], title, replied, published, tuple(map(tuple, files)), topic)


def _mark_withdrawn(conn: sqlite3.Connection) -> None:
    """정비목록에서 폐기한 것에 표시한다. 글의 제목에는 표시가 빠진 것이 있다."""
    for row in conn.execute("SELECT text FROM post WHERE text IS NOT NULL AND board NOT IN (%s)" % ",".join("?" * len(BOARDS)), [*BOARDS]):
        listed = re.search(r"(?s)\n1\. 폐기\(\d+건\)\n(.*?)\n※", row["text"])
        day = re.search(r"(?m)^(\d{4})\. (\d{1,2})\. (\d{1,2})\.$", row["text"])
        when = "-".join(part.zfill(2) for part in day.groups()) if day else ""
        conn.executemany("UPDATE reply SET withdrawn=? WHERE number=? AND IFNULL(withdrawn, '') = ''",
                         [(when, _number(n)) for n in _NUMBER.findall(listed[1])] if listed else [])


def _rebuild(conn: sqlite3.Connection, known: Known) -> None:
    """받아 둔 글을 모두 다시 나눈다."""
    for row in conn.execute("SELECT * FROM post WHERE text IS NOT NULL").fetchall():
        _put(conn, _post(row), row["text"], known)
    _mark_withdrawn(conn)
    _state(conn, "paragraphs", str(sum(map(len, known.values()))))


def _state(conn: sqlite3.Connection, key: str, value: str | None = None) -> str | None:
    """value 를 주면 적고, 안 주면 읽는다."""
    if value is not None:
        conn.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, value))
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row and row["value"]


# ── 게시판과 맞추기 ───────────────────────────────────────────────────────
def _save_list(conn: sqlite3.Connection, posts: Iterable[Post], *, whole: bool) -> None:
    """목록에 적힌 것을 post 표에 적는다. whole 이면 목록에 없는 글은 지운다."""
    conn.executemany("INSERT INTO post (seq, board, sign) VALUES (?,?,?) ON CONFLICT (seq) DO UPDATE SET sign=excluded.sign",
                     [(p.seq, p.board, p.sign) for p in posts])
    today = date.today().isoformat()
    if whole:
        here = {p.seq for p in posts}
        conn.executemany("DELETE FROM post WHERE seq=?",
                         [(r["seq"],) for r in conn.execute("SELECT seq FROM post").fetchall() if r["seq"] not in here])
        _state(conn, "listed_on", today)
    _state(conn, "checked_on", today)


def sync(say: Callable[[str], None] = print) -> list[str]:
    """게시판과 맞춘다. 없던 글과 바뀐 글만 받고, 받지 못한 것의 설명을 돌려준다. 끊기면 다음에 이어서 한다.

    평소에는 마지막으로 본 뒤에 공개한 글만 본다. 처음과, 목록을 모두 읽은 지 한 달이 지났을 때는 모두 읽는다.
    """
    with alone("replies") as free:
        if not free:
            say("질의회신은 다른 창이나 앱에서 이미 받고 있다")
            return []
        session = kasb.build_session()
        with _open() as conn:
            listed_on, checked_on = _state(conn, "listed_on"), _state(conn, "checked_on")
        whole = not listed_on or date.today() - date.fromisoformat(listed_on) >= WHOLE
        posts = fetch_list(session, say) if whole else fetch_new(session, date.fromisoformat(checked_on) - timedelta(days=1))
        with _open() as conn:
            _save_list(conn, posts, whole=whole)
        return _fetch_missing(session, say)


def _fetch_missing(session, say: Callable[[str], None]) -> list[str]:
    """목록에는 있는데 본문을 아직 받지 않은 글을 받는다."""
    known = known_paragraphs()
    with _open() as conn:
        if _state(conn, "paragraphs") != str(sum(map(len, known.values()))):  # 기준서의 색인이 바뀌었다
            _rebuild(conn, known)
        todo = conn.execute("SELECT * FROM post WHERE got IS NOT sign ORDER BY rowid").fetchall()
    failures: list[str] = []
    in_a_row = 0
    for n, row in enumerate(todo, 1):
        post = _post(row)
        label = f"[질의회신 {n}/{len(todo)}] {post.title}"
        try:
            text = fetch_text(session, post)
        except Exception as e:
            say(f"{label}: 실패 ({e})")
            failures.append(f"{post.title}: {e}")
            in_a_row += 1
            if in_a_row == 5:
                failures.append("잇달아 실패해 멈췄다")
                break
            continue
        in_a_row = 0
        with _open() as conn:
            conn.execute("UPDATE post SET text=?, got=sign WHERE seq=?", (text, post.seq))
            _put(conn, post, text, known)
        say(f"{label}: 받았다")
    with _open() as conn:
        _mark_withdrawn(conn)
    return failures


# ── 찾고 읽기 ─────────────────────────────────────────────────────────────
_WEIGHTS = {"title": 5, "keywords": 3, "question": 2, "answer": 2, "basis": 1}
_ROWS = "SELECT reply.*, post.board, post.sign FROM reply JOIN post USING (seq)"


def status() -> dict[str, Any]:
    """{total: 게시판에 있는 질의회신의 수, missing: 아직 받지 않은 수, checked_on: 게시판을 마지막으로 본 날}. 받은 적이 없으면 비어 있다."""
    if not DB.exists():
        return {}
    with _open() as conn:
        total, missing = conn.execute(
            f"SELECT count(*), IFNULL(sum(got IS NOT sign), 0) FROM post WHERE board IN ({','.join('?' * len(BOARDS))})", [*BOARDS]).fetchone()
        return {"total": total, "missing": missing, "checked_on": _state(conn, "checked_on")} if total else {}


def _grams(query: str) -> list[str]:
    """검색어를 두 글자씩 끊는다. 띄어쓰기와 어미가 달라도 맞는다."""
    grams: dict[str, None] = {}
    for word in re.findall(r"[가-힣]+|[a-z0-9.]{2,}", query.lower()):
        if re.match(r"[가-힣]", word):
            word = store.strip_josa(word)
            grams |= dict.fromkeys(word[n:n + 2] for n in range(len(word) - 1))
        else:
            grams[word] = None
    return list(grams)


def _rank(rows: list[sqlite3.Row], grams: list[str]) -> list[sqlite3.Row]:
    """BM25. 글이 천여 건이라 색인을 따로 두지 않고 모두 훑는다."""
    texts = [{part: "".join((row[part] or "").split()).lower() for part in _WEIGHTS} for row in rows]
    usual = {part: sum(len(text[part]) for text in texts) / max(1, len(texts)) or 1 for part in _WEIGHTS}
    found = [{gram: seen for gram in grams if (seen := sum(
        weight * text[part].count(gram) / (0.5 + 0.5 * len(text[part]) / usual[part]) for part, weight in _WEIGHTS.items()))} for text in texts]
    many = Counter(gram for each in found for gram in each)
    rare = {gram: math.log(1 + (len(rows) - n + 0.5) / (n + 0.5)) for gram, n in many.items()}
    scores = [sum(rare[gram] * seen / (seen + 1.2) for gram, seen in each.items()) for each in found]
    return [rows[n] for n in sorted(range(len(rows)), key=lambda n: -scores[n]) if scores[n]]


def search(query: str = "", standard: str | None = None, no: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
    """질의회신을 찾는다. standard 와 no 를 주면 그 기준서나 문단을 다룬 것만 본다. 검색어가 없으면 새것부터 준다. 폐기한 것은 뺀다."""
    where, args = ["withdrawn IS NULL"], []
    if standard and no:
        where.append("id IN (SELECT reply FROM cites WHERE standard=? AND no=?)")
        args += [standard, no]
    elif standard:
        where.append("EXISTS (SELECT 1 FROM json_each(standards) WHERE value=?)")
        args.append(standard)
    with _open() as conn:
        rows = conn.execute(f"{_ROWS} WHERE {' AND '.join(where)}", args).fetchall()
    grams = _grams(query)
    rows = _rank(rows, grams) if grams else sorted(rows, key=lambda row: _post(row).replied_on, reverse=True)
    now = _standards_now()
    return [{**_about(row, now), "answer": _cut(row["answer"], 200)} for row in rows[:limit]]


def get(key: str, *, whole: bool = False) -> dict[str, Any] | None:
    """질의회신 하나. key 는 id 나 질의회신 번호다. whole 이면 인용한 기준서 글과 공식 의견이 아닌 참고 자료까지 준다."""
    number, now = re.sub(r"[^0-9A-Z]", "", _number(key)), _standards_now()
    with _open() as conn:
        row = conn.execute(f"{_ROWS} WHERE id=? OR REPLACE(number, '-', '')=? ORDER BY withdrawn IS NOT NULL", (key.strip(), number)).fetchone()
        if not row:
            agenda = conn.execute(f"{_ROWS} WHERE seq=? ORDER BY length(id), id", (key.strip(),)).fetchall()
            return {"id": key.strip(), "title": _post(agenda[0]).title, "agenda": [_about(each, now) for each in agenda]} if agenda else None
        paragraphs: dict[str, list[str]] = {}
        for std, no in conn.execute("SELECT standard, no FROM cites WHERE reply=?", (row["id"],)):
            paragraphs.setdefault(std, []).append(no)
    parts = ("question", "answer", "basis", *(("rules", "extra") if whole else ()))
    return {**_about(row, now), "note": BOARDS[row["board"]].note, "keywords": row["keywords"],
            **{part: row[part] for part in parts if row[part]}, "paragraphs": paragraphs}


def count(standard: str, nos: Iterable[str]) -> dict[str, int]:
    """문단마다 그것을 근거로 댄 질의회신의 수."""
    nos = list(nos)
    if not DB.exists():
        return {}
    with _open() as conn:
        return dict(conn.execute(
            "SELECT no, count(*) FROM cites JOIN reply ON reply.id = cites.reply"
            f" WHERE withdrawn IS NULL AND standard=? AND no IN ({','.join('?' * len(nos))}) GROUP BY no", (standard, *nos)).fetchall())


def _standards_now() -> set[str]:
    """지금 시행 중인 판에 있는 기준서."""
    with store.edition(None):
        return {each["standard"] for each in store.list_standards()} if store.db_path().exists() else set()


def _about(row: sqlite3.Row, now: set[str]) -> dict[str, Any]:
    post, board, standards = _post(row), BOARDS[row["board"]], json.loads(row["standards"])
    found = {"id": row["id"], "number": row["number"], "title": row["title"], "kind": board.kind, "official": board.official,
             "replied_on": post.replied_on, "standards": standards}
    if old := [std for std in standards if now and std not in now]:
        found["old_standards"] = old
    if row["revised"] is not None:
        found["revised"] = row["revised"]
    if row["withdrawn"] is not None:
        found["withdrawn"] = f"{row['withdrawn']} 폐기".strip()
    return {**found, "url": url(row["board"], row["seq"])}


def _cut(text: str, size: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size].rstrip() + "…"


if __name__ == "__main__":
    for failure in sync():
        print("실패", failure)
    print(status())
