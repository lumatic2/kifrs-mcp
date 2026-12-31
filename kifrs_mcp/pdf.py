"""기준서 PDF 를 읽어 문단으로 나눈다.

결과는 {standard, source, parsed_at, total_paragraphs, paragraphs} 이고,
문단은 {no, body, appendix, ko_added, page, section} 이다.
"""
from __future__ import annotations

import io
import re
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import NamedTuple

try:
    import pdfplumber
except ImportError:
    print("pdfplumber 없음: uv add pdfplumber", file=sys.stderr)
    sys.exit(1)

from .paths import STANDARDS_DIR, pdf_files

PARSED_DIR = STANDARDS_DIR / "parsed"
TODAY = date.today().isoformat()


# ── 기준서를 이루는 부분 ──────────────────────────────────────────────────
# 본문과 부록 A, B… 뒤에 기준서에 딸린 글이 이어진다. 딸린 글의 문단에는 부록 이름 대신 아래 이름을 적는다
BASIS = "BC"           # 결론도출근거. K-IFRS 는 소수의견까지
CASES = "적용사례"      # 적용사례와 실무적용지침
NOTES = "참고사항"      # K-IFRS: 국제회계기준과의 관계, 주요 특징, 제·개정 경과
PRACTICE = "실무지침"   # 일반기업회계기준
OPINION = "소수의견"    # 일반기업회계기준

# K-IFRS 는 부분마다 제목만 적힌 겉장이 앞에 있다
COVERS = {"적용사례실무적용지침": (CASES, "적용사례"), "결론도출근거": (BASIS, "결론도출근거"), "기타참고사항": (NOTES, None)}
# 일반기업회계기준은 제목 한 줄로 부분이 바뀐다
TITLES = {"용어의정의": (None, "용어의정의"), "용어정의": (None, "용어의정의"), "결론도출근거": (BASIS, "결론도출근거"),
          "실무지침": (PRACTICE, "실무지침"), "실무지침과적용사례": (PRACTICE, "실무지침"),
          "적용사례": (CASES, "적용사례"), "소수의견": (OPINION, "소수의견")}
# 같은 부분 안에서 번호 없는 글을 담는 문단이 바뀌는 제목
SUBTITLES = {"적용사례": "적용사례", "실무적용지침": "실무적용지침", "국제회계기준과의관계": "국제회계기준과의관계",
             "이기준서의주요특징": "주요특징", "이해석서의주요특징": "주요특징", "이기준서의개요": "개요",
             "제․개정경과": "제·개정경과", "제·개정경과": "제·개정경과",
             "IFRS3(2008년전면개정)과SFAS141(R)과의비교": "SFAS141(R)과의비교"}


# ── 문단 번호와 버릴 줄 ──────────────────────────────────────────────────
# 번호와 본문이 한 줄에 붙어 나오는 것이 보통이고, 드물게 번호만 한 줄에 온다.
# 끝의 글자는 개정으로 덧붙인 문단이고(5.7.1A, 44DD), 일반기업회계기준은 "의2" 를 붙인다(6.13의2).
# 문단 번호는 180 이 가장 크다. 200 부터는 사례에 있는 표의 금액이다. 제26장의 "26.1." 은 뒤에 점이 있다
RE_PARA = re.compile(r"^(?![2-9]\d\d|\d{4})(\d+(?:\.\d+)*[A-Z]{0,2}(?:의\d+)?)(?:(?<=\d\.\d)\.)?(?:\s+(\S.*))?$")
RE_PREFACE = re.compile(r"^(SP\d+\.\d+)\s+(\S.*)$")  # 개념체계의 위상과 목적
# 한국에서 덧붙인 문단. 글자 뒤에 점 번호가 이어지는 "한60A.1", 부록에 덧붙인 "한C8.1" 도 한 문단이다
RE_KO = re.compile(r"^(한[A-Z]?\d+(?:\.\d+)*[A-Z]{0,2}(?:\.\d+)*)(?:\s+(.*))?$")
# 일반기업회계기준과 특수분야: "3. 본문", 세부 문단 "(2-1) 본문", 부록 A 의 "6.A1의2 본문"
RE_DOTTED = re.compile(r"^(\d{1,3}(?:의\d+)?)\.\s+(\S.*)$")
RE_SUB = re.compile(r"^\((\d+-\d+)\)\s+(\S.*)$")
RE_GAAP_APP = re.compile(r"^(\d+\.[A-Z]\d+(?:의\d+)?)\s+(\S.*)$")
# 실무지침 "실9.23", 결론도출근거 "결6.2", 소수의견 "소4.1"
RE_GAAP_NOTE = re.compile(r"^([실결소]\d+(?:\.\d+)*(?:의\d+)?)(?:\s+(.*))?$")
# 부록 문단: A1, B5.6.2, B4.1.9A. 제1039호와 제2112호의 적용지침은 AG 로 시작한다
RE_APP = re.compile(r"^((?:AG|[A-Z])\d+(?:\.\d+)*[A-Z]{0,2})\.?(?:\s+(\S.*))?$")
RE_APPENDIX = re.compile(r"^부록\s*([A-Z]|\d+)(?:[\.\s]|$)(?!실무서의|\d)")
RE_ONE_APPENDIX = re.compile(r"^부록(?:[.:]?\s[가-힣\s]{2,12})?$")  # 부록이 하나뿐이면 글자가 없다: "부록 적용지침"
# 결론도출근거: "BC1", "BC48EA", "한BC104.1", "BCE.15", "BCIN.1". 차례의 "BC1~BC10" 은 걸리지 않는다
RE_BC = re.compile(r"^(한?BC(?:IN|[A-Z])?\.?\d+(?:\.\d+)*[A-Z]{0,2})(?:\s+(\S.*))?$")
# 각주 번호가 붙은 "BC5313) 본문" 은 문단 BC53 과 각주 13 이다. 어디서 끊을지는 앞 문단의 번호를 보고 정한다
RE_NOTED = [re.compile(rf"^(BC?Z?\d+[A-Z]?)\d{{{n}}}\)\s+(\S.*)$") for n in (2, 1)]
RE_DISSENT = re.compile(r"^(한?DO\d+(?:\.\d+)*[A-Z]{0,2})(?:\s+(\S.*))?$")  # 소수의견
RE_INTRO = re.compile(r"^(IN\d+[A-Z]{0,2})(?:\s+(\S.*))?$")    # 도입
RE_OLD_BASIS = re.compile(r"^(B\d+[A-Z]?)\s+(\S.*[가-힣]{2}.*)$")  # 제1040호와 제1041호에 남아 있는 IASC 의 결론도출근거
# 적용사례 "IE7", 실무적용지침 "IG20D", 제1109호 실무적용지침의 질문 "B.24", "D.2.3"
RE_CASE_NO = re.compile(r"^(한?I[EG]\d+[A-Z]{0,2})(?:\s+(\S.*))?$")
RE_QUESTION = re.compile(r"^([A-G]\.\d+(?:\.\d+)?)\s+(\S.*)$")
RE_CASE = re.compile(r"^사례\s?(\d+(?:의\d+|-\d+)?[A-Z]?|[IVX]+)(?=[\s.:：∼–-]|$)(?!\s*사례|.*다\.$)")

RE_US_CODE = re.compile(r"\d{3}-\d{2}-\d{2}")
RE_MISPRINT = re.compile(r"^BC (?=\d)|^(BC[A-Z]?[\d.]+(?=IFRIC|IAS)|IE61(?=다음))")  # "BC 4.18 본문", "BC1IFRIC 은", "IE61다음 사례는"
RE_DATED = re.compile(r"^시행일 및 경과규정\s?\(\d[^)]*\)\s*(?::.*)?$")
RE_PAGE_FOOTER = re.compile(r"^-\s*\d+\s*-$")
RE_TOC_PAGE = re.compile(r"^\s*(?:[^\n]*목\s*차\s*\n|내\s용\s*\n부록|참조문단대비표)")  # 첫 줄이 "목 차" 나 "결론도출근거 목차" 인 쪽
RE_TITLE_PAGE = re.compile(r"^기업회계기준(?:서|해석서)\s*제\s*\d+호$")
# 섹션 소제목 후보: 한글과 간단한 기호만 있고 구두점이나 종결어미가 없다
RE_HEADING_CHARS = re.compile(r"^[가-힣A-Za-z0-9\s·ㆍ․\(\)（）\-]+$")

# IFRS 재단의 판권과 연락처 문구
RE_BOILERPLATE = re.compile(
    r"(Westferry Circus|Canary Wharf|London E14|ifrs\.org|IFRS Foundation"
    r"|Tel:\s*\+|Fax:\s*\+|Copyright\s*©|All rights reserved|United Kingdom"
    r"|^\s*ISBN\b)",
    re.IGNORECASE,
)

# ⑴⑵ 같은 하위 호로 시작하는 줄은 앞 줄에 붙이지 않는다
RE_SUBCLAUSE_START = re.compile(
    r"^\s*[⑴⑵⑶⑷⑸⑹⑺⑻⑼⑽⑾⑿⒀⒁⒂⒃⒄⒅⒆⒇㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㈎㈏㈐㈑㈒㈓㈔㈕㈖㈗㈘㈙㈚㈛]"
)


@dataclass
class Paragraph:
    no: str
    appendix: str | None = None  # "A", "B" 같은 부록이나 딸린 글의 이름. 본문이면 None
    page: int = 0
    section: str | None = None  # 섹션 소제목
    numbered: bool = True  # 번호 없는 글을 담은 문단이면 False
    lines: list[str] = field(default_factory=list)

    def finalize(self) -> dict:
        # 한글은 낱말 중간에서 줄이 바뀌므로 공백 없이 잇는다. 하위 호의 앞과, 표나 제목처럼 짧은 줄의 뒤에만 줄바꿈을 남긴다
        body = ""
        for line in self.lines:
            if RE_SUBCLAUSE_START.match(line) or (body[-1:].isdigit() and line[:1].isdigit()):
                body = body.rstrip("\n") + "\n"
            elif body.endswith("-"):  # 영문이 줄 끝의 붙임표로 갈린 경우 붙임표를 뗀다
                body = body[:-1]
            body += line
        return {
            "no": self.no,
            "body": body.strip(),
            "appendix": self.appendix,
            "ko_added": self.no.startswith("한"),
            "page": self.page,
            "section": self.section,
        }

    def has_text(self) -> bool:
        """제목만 있고 글이 없는 것을 가린다."""
        text = "".join(self.lines)
        return bool(text) and self.no in ("참조", "용어의정의") or "다." in text or len(re.findall(r"[가-힣]", text)) >= 40


# ── PDF 읽기 ──────────────────────────────────────────────────────────────
def read_pages(source: Path | io.BytesIO) -> list[str]:
    """쪽마다의 글. 글자가 없는 쪽은 빈 문자열이다."""
    with pdfplumber.open(source) as pdf:
        pages = []
        for p in pdf.pages:
            pages.append(p.extract_text() or "")
            p.close()  # 읽은 쪽을 놓아준다. 1,000쪽짜리를 통째로 들고 있으면 메모리가 GB 단위로 찬다
        return pages


def read_parts(path: Path) -> list[list[str]]:
    """PDF 마다의 쪽별 글. 압축 파일은 풀지 않고 안의 PDF 를 본문, 결론도출근거, 실무지침 차례로 읽는다."""
    if path.suffix.lower() != ".zip":
        return [read_pages(path)]
    # 제5004호의 압축 파일은 이름의 문자 인코딩을 적어 두지 않았다
    with zipfile.ZipFile(path, metadata_encoding="cp949") as z:
        names = [n for n in z.namelist() if n.lower().endswith(".pdf") and not re.search(r"요약|대비표|양식", n)]
        names.sort(key=lambda n: ("결론도출근거" in n) + 2 * ("실무지침" in n))
        return [read_pages(io.BytesIO(z.read(n))) for n in names]


# ── 줄 정리 ───────────────────────────────────────────────────────────────
def clean_line(line: str) -> str:
    line = line.rstrip()
    stripped = line.strip()
    if not stripped:
        return ""
    if RE_PAGE_FOOTER.match(stripped):
        return ""
    if RE_BOILERPLATE.search(stripped):
        return ""
    return RE_MISPRINT.sub(lambda m: f"{m[1]} " if m[1] else "BC", line)


# ── 섹션 소제목 ───────────────────────────────────────────────────────────
_HEADING_END_BAD = ("다.", "다", ".", "?", "!", ",", "음", "임", "것")

# 조사로 시작하는 줄은 앞 문장이 넘어온 것이다. "이 기준서의 발행 이유" 는 소제목이다
RE_JOSA_START = re.compile(r"^(?:는|은|이(?!\s(?:기준서|해석서|과제))|가|을|를|의|와|과|로|에|에게|도|만)\s")
RE_COUNTED = re.compile(r"^(?:(?:19|20)\d\d[년-]|\d단계|\d+개월|\d+일)")  # 숫자로 시작하는 소제목: "2018년 개정", "1단계 - 식별"

RE_TABLE_ROW = re.compile(r"^합\s?계\s|(?:\s\(?\d+\)?){2}$|(?:\s[X-]){2}$")  # "합계 150", "이익잉여금 0 (76)"
RE_ITEM_START = re.compile(r"^\((?!\d\)[가-힣])")  # "(1) 업종" 같은 나열과 "(차) 현금" 같은 분개

# 문장이 끝나는 구두점. 앞 줄이 이렇게 끝나야 다음 줄을 소제목으로 볼 수 있다
RE_SENTENCE_END = re.compile(r"[.)）:：;；?!」』’”]$")
RE_CLOSED = re.compile(r"(?:\.|[함됨.\d]\])$")  # 문단이 끝난 줄: "…한다.", "[국제회계기준위원회에서 삭제함]"


def looks_like_heading(s: str, *, extended: bool = False) -> bool:
    """섹션 소제목으로 볼 만한 줄인지. 조금이라도 본문 같으면 아니라고 한다."""
    if not s or len(s) > (90 if extended else 30):
        return False
    if s[0].isdigit() and not (extended and RE_COUNTED.match(s)) or s.startswith("한") and len(s) < 4 or RE_TABLE_ROW.search(s):
        return False
    if extended:
        # 제목 뒤 각주 번호는 괄호 짝 검사에서만 제외한다.
        s = re.sub(r"(?<=[가-힣)])\d+\)$", "", s)
    if s.endswith(_HEADING_END_BAD) and not (extended and s.endswith(("책임", "흐름", "?"))):
        return False
    if extended:
        if not re.fullmatch(r"[가-힣A-Za-z0-9\s·ㆍ‧⋅․()（）&?':：,‘’“”~～∼–—/⑴-⒇㈎-㈛.\-]+", s):
            return False
        if not re.match(r"[가-힣A-Za-z0-9‘“']", s) or re.search(r"다\.[^’”]|[.]{2}|\s[0-9]+$|\d,\d{3}|\s(?:IFRS|IAS)$", s):
            return False
    elif not RE_HEADING_CHARS.match(s):
        return False
    if not re.search(r"[가-힣]", s):
        return False
    # 괄호가 짝이 맞지 않으면 본문이 이어지는 줄이다
    if s.count("(") != s.count(")") or s.count("（") != s.count("）"):
        return False
    # 띄어쓰기가 많으면 본문 조각일 수 있다
    if not extended and s.count(" ") > 4:
        return False
    return True


# ── 줄 세우기 ─────────────────────────────────────────────────────────────
class Line(NamedTuple):
    text: str  # 폭을 채우지 않은 줄은 끝에 줄바꿈이 있다
    page: int
    opens: tuple[str | None, str | None] | None = None  # 여기서 시작하는 부분과, 그 부분의 번호 없는 글을 담을 문단의 이름


CONTENTS = ("차례", None)  # 부분이 바뀌지는 않고 차례를 지나왔다는 표시
_RE_TOC_LINE = re.compile(r"\.{3,}|\s\d+\s*$")  # 점선이 있거나 쪽 번호로 끝나는 줄
_RE_LEAD = re.compile(r"^(?:일반)?기업회계기준(?:서|해석서)?\s*제\s*\d*\s*[장호]")  # "일반기업회계기준 제13장 ‘리스’의 / 부록 / 결론도출근거"
_RE_OWNER = re.compile(r"^(?:\d\.\s)?(?:일반)?기업회계기준.*의\s")  # 한 줄에 다 적힌 제목의 앞부분


def _squeeze(s: str) -> str:
    return re.sub(r"\s", "", s)


def _width(s: str) -> int:
    return sum(2 if c > "\u1100" else 1 for c in s)


def _find_body_start(pages: list[list[str]]) -> tuple[int, int]:
    """본문이 시작되는 (쪽, 줄)의 자리. 겉장과 차례, 개요와 요약을 지난다."""
    flat = [(line, n, k) for n, lines in enumerate(pages) for k, line in enumerate(lines)]
    summary = False
    for i, (line, n, k) in enumerate(flat):
        if _squeeze(line) in ("개요", "요약", "목적"):
            summary = _squeeze(line) != "목적"
        if summary or _RE_TOC_LINE.search(line):
            continue
        m = RE_PARA.match(line) or RE_DOTTED.match(line) or RE_KO.match(line) or RE_PREFACE.match(line)
        if not (m and re.search(r"[가-힣]{3,}", m[2] or "")):
            continue
        # 뒤의 몇 줄도 차례가 아니라 한글 본문인지 본다
        after = [s for s, _, _ in flat[i + 1:i + 6]]
        if any(_RE_TOC_LINE.search(s) for s in after[:2]) or sum(bool(re.search(r"[가-힣]", s)) for s in after) < 2:
            continue
        for page in range(n, max(n - 3, -1), -1):  # 번호 없는 목적이나 참조가 앞에 있으면 제목이 적힌 쪽부터 읽는다
            if pages[page] and RE_TITLE_PAGE.match(pages[page][0]):
                return page, 0
        k -= bool(k and looks_like_heading(pages[n][k - 1]))
        k -= bool(k and RE_DATED.match(pages[n][k - 1]))
        return n, k
    return 0, 0


def _lines(pages: list[str], gaap: bool) -> list[Line]:
    """본문이 시작된 뒤의 줄을 한 줄로 세운다. 차례와 의결은 빼고, 부분이 바뀌는 자리에는 표시를 넣는다."""
    cleaned = [[] if RE_TOC_PAGE.match(text) else [s for raw in text.splitlines() if (s := clean_line(raw))]
               for text in pages]
    widths = sorted(_width(s) for lines in cleaned for s in lines)
    narrow = widths[len(widths) * 9 // 10] * 0.55 if widths else 0
    out: list[Line] = []
    if gaap and cleaned[0] and (title := TITLES.get(_squeeze(cleaned[0][0]))):
        out.append(Line("", 1, title))  # 결론도출근거와 실무지침을 따로 묶은 PDF(제5003호, 제5004호)의 겉장
        first, skip = 1, 0
    else:
        first, skip = _find_body_start(cleaned)
    dropping, listing = None, False
    cases: dict[str, str] = {}  # 지나온 사례의 제목과 그 다음 줄
    for n in range(first, len(pages)):
        page, lines = n + 1, cleaned[n][skip:] if n == first else cleaned[n]
        if not lines:
            if pages[n].strip() and RE_TOC_PAGE.match(pages[n]):
                out.append(Line("", page, CONTENTS))
                dropping = None
            continue
        whole, top = _squeeze("".join(lines)), _squeeze("".join(lines[:3]))
        if not gaap and whole in COVERS:
            out.append(Line("", page, COVERS[whole]))
            dropping = None
            continue
        if sum(bool(RE_US_CODE.search(s)) for s in lines) > len(lines) / 2:
            out.append(Line("", page, CONTENTS))  # 제1115호의 문단과 미국 기준의 문단을 맞댄 표
            continue
        if "회계기준위원회의의결" in top:
            dropping = "의결"  # 찬반과 위원의 이름. 다음 부분이 시작될 때까지 이어진다
        elif gaap and "의양식예시" in top:
            dropping = "양식"  # 제5001호의 빈 재무제표
        elif "결론도출근거관련참고사항" in top:
            dropping = "대응표"  # 국제회계기준과 한국채택국제회계기준의 이름을 맞댄 표
        elif dropping == "대응표" and not top.startswith("국제회계기준한국채택국제회계기준"):
            dropping = None
        if lines[0] in cases:  # 사례가 이어지는 쪽마다 맨 위에 되풀이되는 제목
            del lines[:1 + (lines[1:2] == [cases[lines[0]]])]
        cases.update((s, after) for s, after in zip(lines, lines[1:]) if RE_CASE.match(s) and s not in cases)
        for k, line in enumerate(lines):
            name = _squeeze(_RE_OWNER.sub("", line))
            follows = lines[k + 1] if k + 1 < len(lines) else ""
            if gaap and name in TITLES and not RE_PARA.match(follows) and not RE_DOTTED.match(follows):
                lead = next((j for j in range(k, max(k - 5, -1), -1) if _RE_LEAD.match(lines[j])), k)
                if not dropping:
                    del out[len(out) - (k - lead):]
                out.append(Line("", page, TITLES[name]))
                dropping = None
            elif _squeeze(line) == "결론도출근거목차":
                out.append(Line("", page, CONTENTS))
                break
            elif line.startswith("사례목차"):
                listing = True
            elif listing and "[사례" not in line:
                continue
            elif not dropping:
                listing = False
                out.append(Line(line + "\n" * (_width(line) < narrow), page))
    return out


# ── 문단 나누기 ───────────────────────────────────────────────────────────
# 줄 처음의 번호가 새 문단이 아니라 앞 문장에서 넘어온 참조인 경우: "(문단 / BC46 참조)"
_RE_REF_BEFORE = re.compile(r"(?:문단|및|또는|IAS|IFRS|IFRIC|SIC|,|[\dA-Z][~∼～–-])$")
_RE_REF_AFTER = re.compile(r"^(?:참조|및|또는|내지|와|과|의|에|을|를|은|는|에서|에서는|까지|부터|~)(?=[\s,.)）]|$)")


def _order(no: str) -> tuple[str, list[int]]:
    """(번호 앞의 글자, 차례를 견줄 숫자). 63C 다음이 63CA 이고 44Z 다음이 44AA 라서 뒤에 붙은 글자부터는 견주지 않는다."""
    head, digits = re.match(r"(\D*)([\d.]*)", no).groups()
    return head.replace("BCZ", "BC"), [int(n) for n in digits.split(".") if n]  # BCZ18 다음이 BC19 다


def _parents(before: list[str]) -> tuple[list[str], int]:
    """앞 글이 끝난 뒤에 줄지어 선 상위 소제목들과 그 줄 수. "측정", "최초 측정" 처럼 겹쳐 있다."""
    names: list[str] = []
    for n, line in enumerate(reversed([s.strip() for s in before[-5:]])):
        if RE_CLOSED.search(line):
            return names, n
        if len(line) >= 25 and not RE_SENTENCE_END.search(line) and names:  # 폭을 채운 줄은 아래 줄로 이어진다
            line += names.pop(0)
        if len(names) == 3 or RE_JOSA_START.match(line) or re.search(r"\d(?:원|%)?$", line) or not looks_like_heading(line, extended=True):
            break
        names.insert(0, line)
    return [], 0


def _heading(before: list[str], text: str, opinion: bool) -> tuple[str, int] | None:
    """문단 번호 바로 앞의 줄 text 가 소제목이면 (소제목, 앞 문단의 끝에서 떼어 올 줄 수). before 는 앞 문단의 줄이다."""
    third, second, prev = (["", "", ""] + [s.strip() for s in before[-3:]])[-3:]
    # 폭을 채운 두 줄과 참조로 끝나는 셋째 줄이 한 제목인 경우
    if (RE_CLOSED.search(third) and second.endswith(",") and len(second) >= 25 and len(prev) >= 25
            and not RE_SENTENCE_END.search(prev) and "(문단" in text
            and looks_like_heading(second + prev + text, extended=True)):
        return second + prev + text, 2
    # 두 줄로 갈린 제목은 앞 문장의 마지막 줄까지 삼키지 않게 한다. 폭을 채운 줄만 보고 짧은 상위 소제목과는 합치지 않는다
    if (25 <= len(prev) <= 45 and len(prev + text) <= 60 and second and not opinion
            and not RE_SUBCLAUSE_START.match(prev) and not RE_ITEM_START.match(prev)
            and not RE_TABLE_ROW.search(prev) and not prev.endswith(_HEADING_END_BAD)
            and not (RE_JOSA_START.match(prev) and RE_SUBCLAUSE_START.match(text))
            and not RE_SENTENCE_END.search(prev) and re.search(r"[가-힣]", prev)
            and prev.count(":") + text.count(":") <= 1 and not RE_COUNTED.match(text)
            and (RE_SENTENCE_END.search(second) and RE_HEADING_CHARS.match(prev) and looks_like_heading(text)
                 or (RE_CLOSED.search(second) or RE_TABLE_ROW.search(second) or looks_like_heading(second))
                 and looks_like_heading(prev + text, extended=True))):
        above, taken = _parents(before[:-1])
        return " > ".join([*above, prev + text]), 1 + taken
    # 열거 항목은 마침표가 없다. 그 다음 줄 전체가 참조 범위를 단 제목인지 본다
    after_list = bool(RE_SUBCLAUSE_START.match(prev) and not text.endswith("참조)")
                      and re.fullmatch(r".{4,}[(（]문단\s*[A-Z한]*\d[^)]*[~～∼][^)]*[)）]", text))
    # 앞줄이 폭을 다 채우고도 문장이 끝나지 않았으면 이 줄은 그 문장의 나머지다
    if len(prev) >= 30 and not RE_SENTENCE_END.search(prev) and not RE_TABLE_ROW.search(prev) and not (after_list or opinion):
        return None
    above, taken = ([], 0) if opinion else _parents(before)
    # 긴 제목과 문단 범위는 앞 문장이 끝났거나 명시적인 참조가 있을 때만 허용한다
    extended = bool(prev) and bool(RE_CLOSED.search(prev) or after_list or opinion or above)
    if RE_JOSA_START.match(text) or RE_ITEM_START.match(text) or not (
            looks_like_heading(text) or extended and looks_like_heading(text, extended=True)):
        return None
    if re.fullmatch(r"(?:[가-힣] )+[가-힣]", text):  # "목 적", "공 시"
        text = _squeeze(text)
    return " > ".join([*above, text]), taken


def parse_pages(pages: list[str], standard: str) -> list[dict]:
    """쪽마다의 글을 문단 목록으로 나눈다."""
    # "N. 본문" 과 "(N-M) 본문" 은 gaap, special 에서만 문단으로 본다.
    # K-IFRS 본문의 "(1-1)" 같은 나열 항목을 문단으로 잘못 자르지 않기 위해서다
    gaap = standard.startswith(("gaap_", "special_"))
    lines = _lines(pages, gaap)

    rows: list[Paragraph] = []
    current: Paragraph | None = None
    part: str | None = None     # 딸린 글의 이름. 본문과 부록이면 None
    title: str | None = None    # 이 부분의 번호 없는 글을 담을 문단의 이름
    letter: str | None = None   # 부록 A, B…
    section: str | None = None
    chapter: str | None = None  # 소제목 앞에 붙일 큰 제목
    case: str | None = None     # 지금 읽고 있는 사례의 번호
    headed = False              # 바로 앞 줄이 소제목이었는지
    last: dict[str, tuple[list[int], str]] = {}  # 번호 앞의 글자마다 마지막으로 나온 번호
    seen: set[str] = set()      # 본문에서 나온 번호

    def close() -> None:
        nonlocal current
        if current and (current.numbered or current.has_text()):
            rows.append(current)
        current = None

    def loose(name: str | None, page: int) -> None:
        """번호 없는 글을 담을 문단을 연다. 같은 이름으로 열려 있으면 이어서 담는다."""
        nonlocal current, section
        if current and not current.numbered and current.no == name:
            return
        close()
        section = None
        current = Paragraph(name, letter if part is None else part, page, numbered=False) if name else None

    def unfinished(i: int) -> bool:
        """i 번째 줄의 앞 줄이 폭을 다 채우고도 문장이 끝나지 않았는지."""
        prev = lines[i - 1].text if i else ""
        return bool(prev and not prev.endswith("\n") and not RE_SENTENCE_END.search(prev))

    def follows(no: str) -> bool:
        """no 가 앞 문단 바로 다음의 번호인지."""
        head, order = _order(no)
        before = last.get(head, ([0], ""))[0]
        return order == [before[0] + 1] or order == before and no[-1].isalpha()

    def number(i: int) -> re.Match | None:
        """i 번째 줄이 문단의 시작이면 번호(1)와 나머지 글(2)."""
        if i >= len(lines) or lines[i].opens:
            return None
        s = lines[i].text.strip()
        rules = []
        if gaap:
            rules = [RE_GAAP_NOTE]
            if part is None:
                rules += [RE_GAAP_APP] if letter else [RE_PARA, RE_DOTTED, RE_SUB]
        elif part is None:
            rules = [RE_BC, RE_KO] + ([] if letter else [RE_PARA, RE_PREFACE])
        elif part == BASIS:
            rules = [RE_BC, RE_DISSENT, RE_DOTTED if letter else RE_OLD_BASIS]
            rules += [RE_PARA] if standard.startswith("20") else []  # SIC 해석서는 결론도출근거의 번호가 본문에서 이어진다
        elif part == CASES:
            rules = [RE_CASE_NO, RE_QUESTION]
        elif part == NOTES:
            rules = [RE_INTRO]
        m = next((m for rule in rules if (m := rule.match(s))), None)
        if not m and letter and (m := RE_APP.match(s)) and m[1][0] != letter:
            m = None
        if not m and part == BASIS:
            m = next((m for rule in RE_NOTED if (m := rule.match(s)) and follows(m[1])), None)
        if not m or m[1][0] == "소" and not standard.startswith("gaap_"):
            return None
        no, rest = m[1], m[2] or ""
        if rest and not re.search(r"[가-힣A-Za-z]", rest) or rest.startswith("참조)"):
            return None
        head, order = _order(no)
        before, latest = last.get(head, ([], ""))
        if unfinished(i) and (_RE_REF_BEFORE.search(lines[i - 1].text) or _RE_REF_AFTER.match(rest)
                              or order != [1] and (order < before or no == latest)):
            return None
        if not gaap and part is None and not letter and order < before and no in seen:
            return None  # 한국채택국제회계기준의 본문에는 같은 번호가 두 번 나오지 않는다. 본문 안의 예시에 붙은 번호다
        return m

    def titled(i: int) -> bool:
        """i 번째 줄 앞에 소제목이 올 수 있는지. 표 안의 번호와 낱말이 번갈아 나오는 곳에서는 글이 끝난 뒤라야 한다."""
        m = number(i)
        if m and m[1].startswith(("실", "결", "DO", "IN")):
            prev = current.lines[-1:] if current else []
            return bool(prev and prev[0].rstrip().endswith(".") or current and not current.numbered and not prev)
        return bool(m)

    skip = 0
    for i, line in enumerate(lines):
        if skip:
            skip -= 1
            continue
        page, text = line.page, line.text.strip()
        if line.opens:
            if line.opens != CONTENTS:
                part, title = line.opens
                letter = None
            loose(title, page)
            continue

        # 부록이 시작되는 줄
        top = not i or lines[i - 1].page != page
        if (m := RE_APPENDIX.match(text)) and (top or "." in m[0] or not unfinished(i)):
            close()
            letter, section = m[1], None
            if letter.isdigit():  # 제5002호의 "부록 1. 결론도출근거" 는 A1 부터 번호를 붙인다
                part, letter = next((p for name, (p, _) in TITLES.items() if name in _squeeze(text)), None), "A"
            current = Paragraph(f"부록{m[1]}", part or letter, page, lines=[line.text])
            continue
        if top and part is None and not gaap and RE_ONE_APPENDIX.match(text):
            close()
            letter, section = "A", None
            current = Paragraph("부록", letter, page, lines=[line.text])
            continue

        # 일반기업회계기준의 시행일 문서는 개정한 날마다 번호가 1 부터 다시 시작한다
        if gaap and RE_DATED.match(text):
            close()
            part = letter = None
            chapter = section = text
            headed = True
            continue

        # 같은 부분 안에서 제목이 바뀌는 줄
        if part in (CASES, NOTES) and not gaap and (name := SUBTITLES.get(_squeeze(text))):
            letter = None
            title = name
            loose(name, page)
            if titled(i + 1):  # "이 기준서의 주요 특징" 아래에 바로 IN6 이 오면 소제목이다
                section, headed = text, True
            continue

        # 사례의 제목. 곧이어 번호나 작은 사례가 나오면 소제목이고, 아니면 사례 하나가 한 문단이다
        if part in (CASES, PRACTICE) and (m := RE_CASE.match(text)) and not unfinished(i):
            headed = False
            for k in range(1, 5):
                if titled(i + k) or k == 1 and i + 1 < len(lines) and RE_CASE.match(lines[i + 1].text):
                    names = "".join(s.text for s in lines[i:i + k]).strip().split("\n")
                    headed = (len(names[0]) <= 90 and "다." not in names[0]
                              and all(looks_like_heading(s, extended=True) for s in names[1:]))
                    break
            if not headed and case == m[1] and current and current.no.startswith("IE"):
                current.lines.append(line.text)  # "사례 16: 매개변수" 처럼 사례 안에 있는 표의 제목
                continue
            above, taken = _parents(current.lines) if current else ([], 0)
            if taken:
                del current.lines[-taken:]
            close()
            case = m[1]
            if headed:
                section, skip = " > ".join([*above, *names]), k - 1
                continue
            upper = next((c for s in (section or "").split(" > ") if (c := RE_CASE.match(s))), None)
            if not (upper and re.fullmatch(upper[1] + "[A-Z]", m[1])):  # "사례 1A" 는 "사례 1. 철도 차량" 을 소제목으로 둔다
                section = " > ".join([*above, text])
            current = Paragraph(f"사례{m[1]}", part, page, section, lines=[line.text])
            continue

        # 번호로 시작하는 문단
        if m := number(i):
            no, kind = m[1], part
            if gaap:
                kind = {"실": PRACTICE, "결": BASIS, "소": OPINION}.get(no[0], part)
            elif part is None and RE_BC.match(no):
                kind = BASIS
            close()
            if kind != part:  # 제목 없이 부분이 바뀌었으면 앞 부분의 소제목을 물려받지 않는다
                part, letter, section = kind, None, section if headed else None
            if part == OPINION and not headed:
                section = "소수의견"
            if part == BASIS and RE_DOTTED.match(text) and letter:
                no = f"부록{letter}-{no}"
            head, order = _order(m[1])
            last[head] = order, m[1]
            seen.add(m[1])
            current = Paragraph(no, part or letter, page, section,
                                lines=[m[2] + "\n" * line.text.endswith("\n")] if m[2] else [])
            headed = False
            continue

        # 소제목처럼 보이는 줄은 바로 뒤에 문단 번호가 올 때만 소제목이다. 부분이 막 시작됐으면 앞 글이 끝난 것으로 본다
        before = current.lines if current and (current.numbered or current.lines) else ["."]
        if titled(i + 1) and (found := _heading(before, text, standard.startswith("gaap_") and text.endswith("소수의견"))):
            section, taken = f"{chapter} > {found[0]}" if chapter else found[0], found[1]
            if taken:
                del current.lines[-taken:]
            close()
            headed = True
            continue

        if current:
            current.lines.append(line.text)
        elif part is None and (name := _squeeze(text)) in ("목적", "참조"):  # 첫 문단 앞에 번호 없이 적혀 있다
            loose(name, page)

    close()
    return [p.finalize() for p in rows]


# ── 파일 ──────────────────────────────────────────────────────────────────
def build_result(source: str, parts: list[list[str]], standard: str) -> dict:
    """PDF 마다의 쪽별 글에서 기준서 하나의 결과를 만든다. source 는 파일 이름이다."""
    if not any(map(any, parts)):
        print("  [WARN] 텍스트 추출 실패 (스캔 이미지?)", file=sys.stderr)
        return {"standard": standard, "paragraphs": [], "source": source, "parsed_at": TODAY}

    paragraphs = [p for pages in parts for p in parse_pages(pages, standard)]
    return {
        "standard": standard,
        "source": source,
        "parsed_at": TODAY,
        "total_paragraphs": len(paragraphs),
        "paragraphs": paragraphs,
    }


def parse_pdf(pdf_path: Path, standard: str) -> dict:
    print(f"  파싱: {pdf_path.name}")
    try:
        parts = read_parts(pdf_path)
    except Exception as e:
        print(f"  [WARN] pdfplumber 실패: {e}", file=sys.stderr)
        parts = []
    return build_result(pdf_path.name, parts, standard)


def standard_id(category: str, folder: str) -> str:
    """폴더 이름에서 기준서 id 를 정한다: kifrs/1115 는 1115, gaap/제07장_재고자산 은 gaap_07, special/5002 는 special_5002."""
    if category == "kifrs":
        return folder
    chapter = re.match(r"제(\d+)장", folder) if category == "gaap" else None
    return f"{category}_{int(chapter.group(1)):02d}" if chapter else f"{category}_{folder}"


def find_targets(data: Path = STANDARDS_DIR) -> list[tuple[str, Path]]:
    """폴더 배치에서 (기준서 id, PDF) 를 모은다. 하위 `archive/` 의 옛 판은 읽지 않는다."""
    return [(standard_id(category, d.name), pdfs[0])
            for category in ("kifrs", "gaap", "special")
            for d in sorted((data / category).glob("*"))
            if (pdfs := pdf_files(d))]
