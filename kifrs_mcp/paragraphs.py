"""기준서의 글을 문단으로 나눈다.

결과는 {standard, source, parsed_at, total_paragraphs, paragraphs} 이고,
문단은 {no, body, appendix, ko_added, section} 이다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .hwp import Line, read_parts
from .paths import STANDARDS_DIR, hwp_files


# ── 기준서를 이루는 부분 ──────────────────────────────────────────────────
# 본문과 부록 A, B… 뒤에 기준서에 딸린 글이 이어진다. 딸린 글의 문단에는 부록 이름 대신 아래 이름을 적는다
BASIS = "BC"           # 결론도출근거. K-IFRS 는 소수의견까지
CASES = "적용사례"      # 적용사례와 실무적용지침
NOTES = "참고사항"      # K-IFRS: 국제회계기준과의 관계, 주요 특징, 제·개정 경과
PRACTICE = "실무지침"   # 일반기업회계기준
OPINION = "소수의견"    # 일반기업회계기준

# K-IFRS 는 부분마다 제목을 크게 적은 겉장이 앞에 있다. 값은 (부분, 번호 없는 글을 담을 문단의 이름)
COVER_SIZE = 30
TITLE_SIZE = 15  # 기준서의 이름과 겉장
TEXT_SIZE = 12   # 본문
COVERS = {"본문": (None, None), "적용사례": (CASES, "적용사례"), "실무적용지침": (CASES, "적용사례"),
          "결론도출근거": (BASIS, "결론도출근거"), "기타참고사항": (NOTES, None)}
# 일반기업회계기준은 제목 한 줄로 부분이 바뀐다
TITLES = {"용어의정의": (None, "용어의정의"), "용어정의": (None, "용어의정의"), "결론도출근거": (BASIS, "결론도출근거"),
          "실무지침": (PRACTICE, "실무지침"), "실무지침과적용사례": (PRACTICE, "실무지침"),
          "적용사례": (CASES, "적용사례"), "양식예시": (CASES, "양식예시"), "소수의견": (OPINION, "소수의견")}
# 같은 부분 안에서 번호 없는 글을 담는 문단이 바뀌는 제목
SUBTITLES = {"적용사례": "적용사례", "실무적용지침": "실무적용지침", "국제회계기준과의관계": "국제회계기준과의관계",
             "이기준서의주요특징": "주요특징", "이해석서의주요특징": "주요특징", "이기준서의개요": "개요",
             "제․개정경과": "제·개정경과", "제·개정경과": "제·개정경과",
             "IFRS3(2008년전면개정)과SFAS141(R)과의비교": "SFAS141(R)과의비교"}


# ── 문단 번호 ─────────────────────────────────────────────────────────────
# 끝의 글자는 개정으로 덧붙인 문단이고(5.7.1A, 44DD), 일반기업회계기준은 "의2" 를 붙인다(6.13의2).
# 문단 번호는 180 이 가장 크다. 제26장의 "26.1." 은 뒤에 점이 있다
RE_PARA = re.compile(r"^(?![2-9]\d\d|\d{4})(\d+(?:\.\d+)*[A-Z]{0,2}(?:의\d+)?)(?:(?<=\d\.\d)\.)?(?:\s+(\S.*))?$", re.S)
RE_PREFACE = re.compile(r"^(SP\d+\.\d+)\s+(\S.*)$", re.S)  # 개념체계의 위상과 목적
# 한국에서 덧붙인 문단. 글자 뒤에 점 번호가 이어지는 "한60A.1", 부록에 덧붙인 "한C8.1" 도 한 문단이다
RE_KO = re.compile(r"^(한[A-Z]?\d+(?:\.\d+)*[A-Z]{0,2}(?:\.\d+)*)(?:\s+(.*))?$", re.S)
# 일반기업회계기준과 특수분야: "3. 본문", 세부 문단 "(2-1) 본문", 부록 A 의 "6.A1의2 본문"
RE_DOTTED = re.compile(r"^(\d{1,3}(?:의\d+)?)\.\s+(\S.*)$", re.S)
RE_SUB = re.compile(r"^\((\d+-\d+)\)\s+(\S.*)$", re.S)
RE_GAAP_APP = re.compile(r"^(\d+\.[A-Z]\d+(?:의\d+)?)\s+(\S.*)$", re.S)
# 실무지침 "실9.23", 결론도출근거 "결6.2", 소수의견 "소4.1"
RE_GAAP_NOTE = re.compile(r"^([실결소]\d+(?:\.\d+)*(?:의\d+)?)(?:\s+(.*))?$", re.S)
# 부록 문단: A1, B5.6.2, B4.1.9A. 제1039호와 제2112호의 적용지침은 AG 로 시작한다
RE_APP = re.compile(r"^((?:AG|[A-Z])\d+(?:\.\d+)*[A-Z]{0,2})\.?(?:\s+(\S.*))?$", re.S)
RE_APPENDIX = re.compile(r"^부록\s*([A-Z]|\d+)(?:[.\s]|$)(?!실무서의|\d)")
RE_ONE_APPENDIX = re.compile(r"^부록(?:[.:]?\s[가-힣\s]{2,12})?$")  # 부록이 하나뿐이면 글자가 없다: "부록 적용지침"
# 결론도출근거: "BC1", "BC48EA", "한BC104.1", "BCE.15", "BCIN.1"
RE_BC = re.compile(r"^(한?BC(?:IN|[A-Z])?\.?\d+(?:\.\d+)*[A-Z]{0,2})(?:\s+(\S.*))?$", re.S)
RE_DISSENT = re.compile(r"^(한?DO\d+(?:\.\d+)*[A-Z]{0,2})(?:\s+(\S.*))?$", re.S)  # 소수의견
RE_INTRO = re.compile(r"^(IN\d+[A-Z]{0,2})(?:\s+(\S.*))?$", re.S)    # 도입
RE_OLD_BASIS = re.compile(r"^(B\d+[A-Z]?)\s+(\S.*[가-힣]{2}.*)$", re.S)  # 제1040호와 제1041호에 남아 있는 IASC 의 결론도출근거
# 적용사례 "IE7", 실무적용지침 "IG20D", 제1109호 실무적용지침의 질문 "B.24", "D.2.3"
RE_CASE_NO = re.compile(r"^(한?I[EG]\d+[A-Z]{0,2})(?:\s+(\S.*))?$", re.S)
RE_QUESTION = re.compile(r"^([A-G]\.\d+(?:\.\d+)?)\s+(\S.*)$", re.S)
RE_CASE = re.compile(r"^사례\s?(\d+(?:의\d+|-\d+)?[A-Z]?|[IVX]+)(?=[\s.:：∼–-]|$)")
RE_FORM = re.compile(r"^(?:(\d+)\.|([⑴-⒇]))\s+(\S.*)$")  # 양식 예시의 "1. 연결재무상태표 양식 예시"
RE_MISPRINT = re.compile(r"^BC (?=\d)|^(BC[A-Z]?[\d.]+(?=IFRIC|IAS)|IE61(?=다음))")  # "BC 4.18 본문", "BC1IFRIC 은", "IE61다음 사례는"
RE_DATED = re.compile(r"^시행일 및 경과규정\s?\(\d[^)]*\)\s*(?::.*)?$")

# ── 넣지 않는 글 ──────────────────────────────────────────────────────────
RE_CONTENTS = re.compile(r"문단번호|^\S*목차|^사례\|?내용")
RE_US_CODE = re.compile(r"\d{3}-\d{2}-\d{2}")  # 제1115호의 문단과 미국 기준의 문단을 맞댄 표
RE_DROPPED = re.compile(r"회계기준위원회의의결(?:\(.*\))?$|결론도출근거관련참고사항$|^참조문단대비표$")
RE_OWNER = re.compile(r"^(?:\d\.\s)?(?:일반)?기업회계기준.*의\s+(?=\S)")  # "일반기업회계기준 제13장 ‘리스’의 결론도출근거" 의 앞부분

# ── 소제목 ────────────────────────────────────────────────────────────────
RE_TERMS = re.compile(r"용어.*다음과 같")
RE_REMOVED = re.compile(r"삭제함?[\]>]$")  # "12~12A [국제회계기준위원회에서 삭제함]"
NOT_HEADING = [
    re.compile(r"^(?:[⑴-⒇①-⑳㈎-㈻㉮-㉻㉑-㉟•\-·ㆍ※*○□■▪]|\(\S{1,3}\)|\[|<|“|\d+\))"),  # 나열
    re.compile(r"[다.,:;：；]$"),  # 문장의 끝
    re.compile(r"^<?(?:그림|표|도표)\s?\d|^\((?:주|참조):|[÷=]"),
    RE_REMOVED,
]
NOTE_MARK = re.compile(r"한?\d+\)")
SIGNS = {0xF06C: "•", 0xF09E: "·", 0xF080F: None, 0xF081C: None, 0xF0827: None, 13: None}  # 글꼴마다 다른 글자. 뒤의 것들은 장식 줄이다


def _clean(text: str) -> str:
    return "\n".join(s for raw in text.translate(SIGNS).split("\n") if (s := re.sub(r"[ \t\u00a0\u3000]+", " ", raw).strip()))


def _squeeze(s: str) -> str:
    return re.sub(r"\s", "", s)


def _is_contents(line: Line) -> bool:
    return line.table and bool(RE_CONTENTS.search(_squeeze(line.text)[:200]))


def _is_heading(line: Line) -> bool:
    s = line.text
    if line.table or line.size >= TITLE_SIZE or len(s) > 120 or "\n" in s:
        return False
    if not (line.strong and line.gap or line.size >= TEXT_SIZE and (line.strong or line.gap)):  # 작은 글자는 그림에 적힌 말이나 주석일 때가 있다
        return False
    return not any(rule.search(s) for rule in NOT_HEADING) and bool(re.search(r"[가-힣A-Za-z]{2}", _squeeze(s)))


def _name(line: Line) -> str:
    """소제목에서 각주 표시를 뗀 것."""
    s = line.text
    for note in line.notes:
        if m := NOTE_MARK.match(note):
            s = s.replace(m[0], "", 1)
    return s.strip()


@dataclass
class Paragraph:
    no: str
    appendix: str | None = None  # "A", "B" 같은 부록이나 딸린 글의 이름. 본문이면 None
    section: str | None = None   # 소제목
    numbered: bool = True        # 번호 없는 글을 담은 문단이면 False
    lines: list[Line] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 소제목에 달린 각주

    def finalize(self) -> dict:
        notes = [*self.notes, *(note for line in self.lines for note in line.notes)]
        body = [line.text for line in self.lines if line.text] + [f"각주 {_clean(note)}" for note in notes]
        return {
            "no": self.no,
            "body": "\n".join(body),
            "appendix": self.appendix,
            "ko_added": self.no.startswith("한"),
            "section": self.section,
        }

    def has_text(self) -> bool:
        """제목만 있고 글이 없는 것을 가린다."""
        text = "".join(line.text for line in self.lines)
        return bool(text) and self.no in ("참조", "용어의정의") or "다." in text or len(re.findall(r"[가-힣]", text)) >= 40


# ── 문단 나누기 ───────────────────────────────────────────────────────────
class _Splitter:
    def __init__(self, lines: list[Line], standard: str):
        # "N. 본문" 과 "(N-M) 본문" 은 gaap, special 에서만 문단으로 본다
        self.gaap = standard.startswith(("gaap_", "special_"))
        self.standard = standard
        self.lines = lines
        self.rows: list[Paragraph] = []
        self.current: Paragraph | None = None
        self.part: str | None = None     # 딸린 글의 이름. 본문과 부록이면 None
        self.title: str | None = None    # 이 부분의 번호 없는 글을 담을 문단의 이름
        self.letter: str | None = None   # 부록 A, B…
        self.section: str | None = None
        self.chapter: str | None = None  # 소제목 앞에 붙일 큰 제목
        self.case: str | None = None     # 지금 읽고 있는 사례의 번호
        self.notes: list[str] = []       # 다음 문단으로 넘길, 소제목에 달린 각주
        self.above: list[Line] = []      # 문단이 열려 있지 않을 때 나온 줄. 소제목이 있을 수 있다
        self.seen: set[str] = set()      # 본문에서 나온 번호
        self.dropping = False
        self.upto = 0                    # 이 앞의 줄은 이미 소제목으로 읽었다

    def close(self) -> None:
        if self.current and (self.current.numbered or self.current.has_text()):
            self.rows.append(self.current)
        elif self.current:
            self.notes += [note for line in self.current.lines for note in line.notes]
        self.current = None

    def open(self, no: str, lines: list[Line], numbered: bool = True) -> None:
        self.close()
        self.current = Paragraph(no, self.part or self.letter, self.section, numbered, lines, self.notes)
        self.notes = []
        self.above = []

    def loose(self, name: str | None) -> None:
        """번호 없는 글을 담을 문단을 연다. 같은 이름으로 열려 있으면 이어서 담는다."""
        if self.current and not self.current.numbered and self.current.no == name:
            return
        self.close()
        self.section = None
        if name:
            self.open(name, [], numbered=False)

    def headings(self) -> list[str]:
        """앞 문단의 끝에 줄지어 선 소제목들을 떼어 온다. "측정", "최초 측정" 처럼 겹쳐 있다."""
        lines = self.current.lines if self.current else self.above
        first = int(bool(self.current and self.current.numbered))  # 번호와 함께 적힌 글은 소제목이 아니다
        end = len(lines)
        while end > first and RE_REMOVED.search(lines[end - 1].text):
            end -= 1
        at = end
        terms = first and RE_TERMS.search(lines[0].text)  # "현금흐름: 현금및현금성자산의 유입과 유출" 은 용어를 풀이한 글이다
        while at > first and _is_heading(lines[at - 1]) and not (terms and ": " in lines[at - 1].text):
            at -= 1
        found = lines[at:end]
        del lines[at:end]
        self.notes += [note for line in found for note in line.notes]
        names: list[str] = []
        for line in found:
            if names and not line.gap and (line.text.startswith(("(", "‘")) or re.search(r"(?:의|에|및|,)$", names[-1])):
                names[-1] += " " + _name(line)  # 두 줄로 적은 제목
            else:
                names.append(_name(line))
        return names

    def number(self, line: Line) -> re.Match | None:
        """문단의 시작이면 번호(1)와 나머지 글(2)."""
        if line.table:
            return None
        rules = []
        if self.gaap:
            rules = [RE_GAAP_NOTE]
            if self.part is None:
                rules += [RE_GAAP_APP] if self.letter else [RE_PARA, RE_DOTTED, RE_SUB]
        elif self.part is None:
            rules = [RE_BC, RE_KO] + ([] if self.letter else [RE_PARA, RE_PREFACE])
        elif self.part == BASIS:
            rules = [RE_BC, RE_DISSENT, RE_DOTTED if self.letter else RE_OLD_BASIS]
            rules += [RE_PARA] if self.standard.startswith("20") else []  # SIC 해석서는 결론도출근거의 번호가 본문에서 이어진다
        elif self.part == CASES:
            rules = [RE_CASE_NO, RE_QUESTION]
        elif self.part == NOTES:
            rules = [RE_INTRO]
        m = next((m for rule in rules if (m := rule.match(line.text))), None)
        if not m and self.letter and (m := RE_APP.match(line.text)) and m[1][0] != self.letter:
            m = None
        if not m or m[1][0] == "소" and not self.standard.startswith("gaap_"):
            return None
        if m[2] and not re.search(r"[가-힣]", m[2]):  # 저작권 문구의 "7 Westferry Circus"
            return None
        if not self.gaap and self.part is None and not self.letter and m[1] in self.seen:
            return None  # 한국채택국제회계기준의 본문에는 같은 번호가 두 번 나오지 않는다. 본문 안의 예시에 붙은 번호다
        return m

    def switch(self, line: Line, after: Line | None) -> bool:
        """겉장이나 제목이면 부분을 바꾼다."""
        name = _squeeze(line.text)
        if line.size >= COVER_SIZE and name in COVERS and not self.gaap:
            to = COVERS[name]
        elif self.part == BASIS and self.dropping and line.strong and name.endswith("결론도출근거"):
            to = COVERS["결론도출근거"]
        elif self.gaap and (own := _squeeze(RE_OWNER.sub("", line.text))) in TITLES and not (
                after and (RE_PARA.match(after.text) or RE_DOTTED.match(after.text))):  # 본문의 소제목 "용어의 정의"
            to = TITLES[own]
        else:
            return False
        self.headings()  # 제목을 여러 줄로 적었으면 앞의 줄은 버린다: "일반기업회계기준 제13장 ‘리스’의", "부록", "결론도출근거"
        self.part, self.title = to
        self.letter = None
        self.dropping = False
        self.loose(self.title)
        return True

    def feed(self, i: int) -> None:
        if i < self.upto:
            return
        line = self.lines[i]
        after = self.lines[i + 1] if i + 1 < len(self.lines) else None
        name = _squeeze(line.text)
        if _is_contents(line) or len(RE_US_CODE.findall(name)) > line.text.count("\n") / 2 + 1:
            self.loose(self.title)
            self.notes += line.notes
            return
        if not line.table and self.switch(line, after):
            return
        if not line.table and RE_DROPPED.search(name):
            self.dropping = True
        if self.dropping:
            self.notes += line.notes  # 다음 부분의 제목이 두 줄이면 각주는 앞줄에 달려 있다
            return
        self.add(i, line, after)

    def add(self, i: int, line: Line, after: Line | None) -> None:
        text = line.text
        if line.table:
            if self.current:
                self.current.lines.append(line)
            return

        # 부록이 시작되는 줄
        if line.strong and line.size >= 12 and (m := RE_APPENDIX.match(text)):
            self.letter, self.section = m[1], None
            if self.letter.isdigit():  # 제5002호의 "부록 1. 결론도출근거" 는 A1 부터 번호를 붙인다
                self.part, self.letter = next((p for key, (p, _) in TITLES.items() if key in _squeeze(text)), None), "A"
            self.open(f"부록{m[1]}", [line])
            return
        if line.strong and self.part is None and not self.gaap and RE_ONE_APPENDIX.match(text):
            self.letter, self.section = "A", None
            self.open("부록", [line])
            return

        # 일반기업회계기준의 시행일 문서는 개정한 날마다 번호가 1 부터 다시 시작한다
        if self.gaap and RE_DATED.match(text):
            self.close()
            self.part = self.letter = None
            self.chapter = self.section = text
            return

        # 같은 부분 안에서 제목이 바뀌는 줄
        if self.part in (CASES, NOTES) and not self.gaap and (name := SUBTITLES.get(_squeeze(RE_OWNER.sub("", text)))):
            self.headings()
            self.letter = None
            self.title = name
            self.loose(name)
            if after and self.number(after):  # "이 기준서의 주요 특징" 아래에 바로 IN6 이 오면 소제목이다
                self.section = text
            return

        if m := self.case_number(line):
            self.open_case(i, line, m)
            return
        if self.title == "양식예시" and line.strong and line.gap and (m := RE_FORM.match(text)):
            self.section = m[3]
            self.open(f"양식{m[1] or ord(m[2]) - ord('⑴') + 1}", [])
            return

        if m := self.number(line):
            self.open_numbered(line, m)
        elif line.size >= TITLE_SIZE:
            self.notes += line.notes
        elif self.current:
            self.current.lines.append(line)
        elif self.part is None and (name := _squeeze(text)) in ("목적", "참조") and not (after and self.number(after)):
            self.loose(name)  # 첫 문단 앞에 번호 없이 적혀 있다
        else:
            self.above.append(line)

    def case_number(self, line: Line) -> re.Match | None:
        """사례의 제목이면 그 번호(1)."""
        return RE_CASE.match(line.text) if self.part in (CASES, PRACTICE) and (line.strong or self.gaap) and not line.table else None

    def open_case(self, i: int, line: Line, m: re.Match) -> None:
        """곧이어 번호나 작은 사례가 나오면 소제목이고, 아니면 사례 하나가 한 문단이다."""
        k = i + 1
        while k < min(i + 4, len(self.lines)) and _is_heading(self.lines[k]) and not self.number(self.lines[k]) and not self.case_number(self.lines[k]):
            k += 1
        after = self.lines[k] if k < len(self.lines) else None
        lower = self.case_number(after) if after and k == i + 1 else None
        headed = bool(after and self.number(after) or lower and re.fullmatch(rf"{m[1]}(?:[A-Z]|의\d+|-\d+)", lower[1]))
        if not headed and self.case == m[1] and self.current and self.current.no.startswith("IE"):
            self.current.lines.append(line)  # "사례 16: 매개변수" 처럼 사례 안에 있는 표의 제목
            return
        above = self.headings()
        self.close()
        self.case = m[1]
        upper = next((c for s in (self.section or "").split(" > ") if (c := RE_CASE.match(s))), None)
        if headed or not (upper and re.fullmatch(upper[1] + "[A-Z]", m[1])):  # "사례 1A" 는 "사례 1. 철도 차량" 을 소제목으로 둔다
            title = _name(line) if line.strong or not line.text.endswith("다.") else f"사례 {m[1]}"
            self.section = " > ".join([*above, title])
        if headed:
            below = self.lines[i + 1:k]
            self.section = " > ".join([self.section, *map(_name, below)])
            self.notes += [note for x in (line, *below) for note in x.notes]
            self.upto = k
        else:
            self.open(f"사례{m[1]}", [line])

    def open_numbered(self, line: Line, m: re.Match) -> None:
        no, kind = m[1], self.part
        if self.gaap:
            kind = {"실": PRACTICE, "결": BASIS, "소": OPINION}.get(no[0], self.part)
        elif self.part is None and RE_BC.match(no):
            kind = BASIS
        names = self.headings()
        self.close()
        if kind != self.part:  # 제목 없이 부분이 바뀌었으면 앞 부분의 소제목을 물려받지 않는다
            self.part, self.letter, self.section = kind, None, None
        if names:
            self.section = " > ".join([self.chapter, *names] if self.chapter else names)
        elif self.part == OPINION:
            self.section = "소수의견"
        if self.part == BASIS and RE_DOTTED.match(line.text) and self.letter:
            no = f"부록{self.letter}-{no}"
        self.seen.add(m[1])
        self.open(no, [line._replace(text=m[2] or "")])


def _tidy(line: Line) -> Line:
    text = _clean(line.text)
    if line.notes and (mark := NOTE_MARK.match(line.notes[0])):  # "BC5313) 본문" 은 문단 BC53 에 각주 13 을 단 것이다
        text = re.sub(rf"^([A-Z가-힣]{{0,4}}\d[\d.]*[A-Z]{{0,2}}){re.escape(mark[0])}(?=\s)", r"\1", text)
    if line.strong:
        text = re.sub(r"^【(사례 \d+)】\s*", r"\1 ", text)
    if re.fullmatch(r"(?:[가-힣] )+[가-힣]", text):  # "목 적"
        text = _squeeze(text)
    return line._replace(text=RE_MISPRINT.sub(lambda m: f"{m[1]} " if m[1] else "BC", text))


def split(lines: list[Line], standard: str) -> list[dict]:
    lines = [line for raw in lines if (line := _tidy(raw)).text]
    splitter = _Splitter(lines, standard)
    # 본문은 차례 다음에 시작한다. 그 앞에는 겉장과 저작권 문구, 요약이 있다
    first = next((i for i, line in enumerate(lines) if splitter.number(line)), None)
    if first is None:  # 번호 매긴 문단이 없으면 사례나 양식만 모은 것이다
        first = 0
        splitter.part, splitter.title = TITLES["양식예시"]
        splitter.loose(splitter.title)
    start = max((i + 1 for i in range(first) if _is_contents(lines[i])), default=0)
    names = [_squeeze(line.text) for line in lines[:first]]
    if "개요" in names[start:]:  # 제5001호는 차례를 표로 적지 않았고, 본문 앞의 개요에도 번호가 있다
        start = next(i for i in range(first, len(lines)) if _squeeze(lines[i].text) == "목적")
    titles = {_squeeze(line.text) for line in lines[:first] if line.size >= TITLE_SIZE}  # "제7장 재고자산" 은 본문 위에 한 번 더 적혀 있다
    for i in range(start, len(lines)):
        if i > first or lines[i].size >= TITLE_SIZE or _squeeze(lines[i].text) not in titles:
            splitter.feed(i)
    splitter.close()
    return [p.finalize() for p in splitter.rows]


# ── 파일 ──────────────────────────────────────────────────────────────────
def read(path: Path, standard: str) -> dict:
    paragraphs = [p for lines in read_parts(path) for p in split(lines, standard)]
    return {"standard": standard, "source": path.name, "parsed_at": date.today().isoformat(),
            "total_paragraphs": len(paragraphs), "paragraphs": paragraphs}


def standard_id(category: str, folder: str) -> str:
    """폴더 이름에서 기준서 id 를 정한다: kifrs/1115 는 1115, gaap/제07장_재고자산 은 gaap_07, special/5002 는 special_5002."""
    if category == "kifrs":
        return folder
    chapter = re.match(r"제(\d+)장", folder) if category == "gaap" else None
    return f"{category}_{int(chapter.group(1)):02d}" if chapter else f"{category}_{folder}"


def find_targets(data: Path = STANDARDS_DIR) -> list[tuple[str, Path]]:
    """폴더 배치에서 (기준서 id, 한글 파일) 을 모은다. 하위 `archive/` 의 옛 판은 읽지 않는다."""
    return [(standard_id(category, d.name), files[0])
            for category in ("kifrs", "gaap", "special")
            for d in sorted((data / category).glob("*"))
            if (files := hwp_files(d))]
