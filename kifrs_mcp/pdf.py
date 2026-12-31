"""기준서 PDF 를 읽어 문단으로 나눈다.

결과는 {standard, source, parsed_at, total_paragraphs, paragraphs} 이고,
문단은 {no, body, appendix, ko_added, page, section} 이다.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

try:
    import pdfplumber
except ImportError:
    print("pdfplumber 없음: uv add pdfplumber", file=sys.stderr)
    sys.exit(1)

from .paths import STANDARDS_DIR

PARSED_DIR = STANDARDS_DIR / "parsed"
TODAY = date.today().isoformat()


# ── 문단 번호와 버릴 줄 ──────────────────────────────────────────────────
# 번호와 본문이 한 줄에 붙어 나오는 것이 보통이고, 드물게 번호만 한 줄에 온다.
# 일반 문단: '5 본문' 또는 '5.5.15 본문'. 끝의 글자 하나는 개정으로 덧붙인 문단(5.7.1A).
# 문단 번호는 180 이 가장 크다. 200 부터는 사례에 있는 표의 금액이다
RE_PARA_INLINE = re.compile(r"^(?![2-9]\d\d|\d{4})(\d+(?:\.\d+)*[A-Z]?)\s+(\S.*)$")
RE_PARA_ONLY = re.compile(r"^(?![2-9]\d\d|\d{4})(\d+(?:\.\d+)*[A-Z]?)$")
# 한국에서 덧붙인 문단. 글자 뒤에 점 번호가 이어지는 "한60A.1", 부록에 덧붙인 "한C8.1" 도 한 문단이다
RE_KO_PARA = re.compile(r"^한([A-Z]?\d+(?:\.\d+)*[A-Z]{0,2}(?:\.\d+)*)(?:\s+(.*))?$")
# 일반기업회계기준 실무지침: "실9.1 본문", "실9.23 본문"
RE_PRAC_PARA = re.compile(r"^실(\d+(?:\.\d+)*[A-Z]?)(?:\s+(.*))?$")
RE_OPINION = re.compile(r"^(소\d+(?:\.\d+)*)(?:\s+(\S.*))?$")
# 결론도출근거: "BC1", "BC48EA", "한BC104.1", "BCE.15" 로 시작하는 줄.
# 차례의 "BC1~BC10" 은 줄 처음이 아니라서 걸리지 않는다
RE_BC_PARA = re.compile(r"^(한)?(BC[A-Z]?\.?\d+(?:\.\d+)*[A-Z]{0,2})(?:\s+(\S.*))?$")
# 반대의견(DO)과 도입(IN) 문단. 본문에서 잘못 걸리지 않게 결론도출근거 구간 안에서만 본다
RE_DOIN_PARA = re.compile(r"^((?:DO|IN)\d+[A-Z]{0,2})(?:\s+(\S.*))?$")
# 일반기업회계기준의 문단: 번호 뒤에 점이 붙는다
RE_GAAP_PARA_INLINE = re.compile(r"^(\d{1,3})\.\s+(\S.*)$")
# 일반기업회계기준의 세부 문단: "(2-1) 본문"
RE_GAAP_SUB_INLINE = re.compile(r"^\((\d+-\d+)\)\s+(\S.*)$")
# 부록 문단: A1, B5, C12, B5.6.2
RE_APP_PARA_INLINE = re.compile(r"^([A-Z])(\d+(?:\.\d+)*)\.?\s+(\S.*)$")
RE_APP_PARA_ONLY = re.compile(r"^([A-Z])(\d+(?:\.\d+)*)\.?$")
RE_APPENDIX = re.compile(r"^부록\s*([A-Z]|\d+)(?:[\.\s]|$)")
RE_PAGE_FOOTER = re.compile(r"^-\s*\d+\s*-$")
RE_TOC_PAGE = re.compile(r"^\s*[^\n]*목\s*차\s*\n")  # 첫 줄이 "목 차" 나 "결론도출근거 목차" 인 쪽
NEW_PART = "\f"
# 섹션 소제목 후보: 한글과 간단한 기호만 있고 구두점이나 종결어미가 없다
RE_HEADING_CHARS = re.compile(r"^[가-힣A-Za-z0-9\s·ㆍ\(\)（）\-]+$")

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
    body: str = ""
    appendix: str | None = None  # "A", "B", "C". 본문이면 None
    ko_added: bool = False
    page: int = 0
    section: str | None = None  # 섹션 소제목
    _buf: list[str] = field(default_factory=list, repr=False)

    def finalize(self) -> dict:
        # 한글은 낱말 중간에서 줄이 바뀌므로 공백 없이 잇고, 하위 호 앞에만 줄바꿈을 남긴다
        out: list[str] = []
        for seg in self._buf:
            if not seg or not seg.strip():
                # 빈 줄과 쪽 경계에서는 문단을 나누지 않는다
                continue
            if RE_SUBCLAUSE_START.match(seg):
                if out and not out[-1].endswith("\n"):
                    out.append("\n")
                out.append(seg)
            else:
                # 영문이 줄 끝의 붙임표로 갈린 경우 붙임표를 뗀다
                if out and out[-1].endswith("-"):
                    out[-1] = out[-1][:-1]
                    out.append(seg)
                else:
                    out.append(seg)
        body = "".join(out).strip()
        body = re.sub(r"[ \t]+\n", "\n", body)
        body = re.sub(r"\n{3,}", "\n\n", body)
        return {
            "no": self.no,
            "body": body,
            "appendix": self.appendix,
            "ko_added": self.ko_added,
            "page": self.page,
            "section": getattr(self, "section", None),
        }


# ── PDF 읽기 ──────────────────────────────────────────────────────────────
def read_pages(pdf_path: Path) -> list[str]:
    """쪽마다의 글. 글자가 없는 쪽은 빈 문자열이다."""
    with pdfplumber.open(pdf_path) as pdf:
        pages = []
        for p in pdf.pages:
            pages.append(p.extract_text() or "")
            p.close()  # 읽은 쪽을 놓아준다. 1,000쪽짜리를 통째로 들고 있으면 메모리가 GB 단위로 찬다
        return pages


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
    return line


# ── 섹션 소제목 ───────────────────────────────────────────────────────────
_HEADING_END_BAD = ("다.", "다", ".", "?", "!", ",", "음", "임", "것")

# 조사로 시작하는 줄은 앞 문장이 넘어온 것이다
RE_JOSA_START = re.compile(r"^(?:는|은|이|가|을|를|의|와|과|로|에|에게|도|만)\s")

# 문장이 끝나는 구두점. 앞 줄이 이렇게 끝나야 다음 줄을 소제목으로 볼 수 있다
RE_SENTENCE_END = re.compile(r"[.)）:：;；?!」』’”]$")


def looks_like_heading(s: str, *, extended: bool = False) -> bool:
    """섹션 소제목으로 볼 만한 줄인지. 조금이라도 본문 같으면 아니라고 한다."""
    if not s or len(s) > (90 if extended else 30):
        return False
    if s[0].isdigit() or s.startswith("한") and len(s) < 4:
        return False
    if extended:
        # 제목 뒤 각주 번호는 괄호 짝 검사에서만 제외한다.
        s = re.sub(r"(?<=[가-힣)])\d+\)$", "", s)
    if s.endswith(_HEADING_END_BAD) and not (extended and s.endswith(("책임", "흐름", "?"))):
        return False
    if extended:
        if not re.fullmatch(r"[가-힣A-Za-z0-9\s·ㆍ‧⋅()（）&?':：,‘’“”~～∼–—/⑴-⒇㈎-㈛.\-]+", s):
            return False
        if not re.match(r"[가-힣A-Za-z‘“]", s) or re.search(r"다\.[^’”]|[.]{2}|\s[0-9]+$|\d,\d{3}|\s(?:IFRS|IAS)$", s):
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


# ── 문단 나누기 ───────────────────────────────────────────────────────────
_RE_TOC_LINE = re.compile(r"\.{3,}|\s\d+\s*$")  # 점선이 있거나 쪽 번호로 끝나는 줄


def _find_body_start(flat: list[tuple[str, int]]) -> int:
    """한글 본문이 있는 첫 문단의 자리. 차례의 줄(점선, 끝에 붙은 쪽 번호)은 건너뛴다."""
    for i, (line, _p) in enumerate(flat):
        s = line.strip()
        if not s or _RE_TOC_LINE.search(s):
            continue
        m = RE_PARA_INLINE.match(s) or RE_GAAP_PARA_INLINE.match(s)
        if m and re.search(r"[가-힣]{3,}", m.group(2)):
            # 뒤의 몇 줄도 차례가 아니라 한글 본문인지 본다
            ok = 0
            for j in range(i + 1, min(i + 6, len(flat))):
                ns = flat[j][0].strip()
                if not ns:
                    continue
                if _RE_TOC_LINE.search(ns):
                    ok = 0
                    break
                if re.search(r"[가-힣]", ns):
                    ok += 1
                if ok >= 2:
                    return i
    return 0


def parse_pages(pages: list[str], standard: str) -> list[dict]:
    """쪽마다의 글을 문단 목록으로 나눈다."""
    # "N. 본문" 과 "(N-M) 본문" 은 gaap, special 에서만 문단으로 본다.
    # K-IFRS 본문의 "(1-1)" 같은 나열 항목을 문단으로 잘못 자르지 않기 위해서다
    gaap_mode = standard.startswith("gaap_") or standard.startswith("special_")

    # 모든 쪽의 줄을 쪽 번호와 함께 한 줄로 세운다
    flat: list[tuple[str, int]] = []
    for page_idx, page_text in enumerate(pages, start=1):
        if not page_text:
            continue
        # 차례에 적힌 번호를 문단으로 읽으면 진짜 문단이 뒤로 밀린다. 새 부분이 시작된다는 표시만 남긴다
        if RE_TOC_PAGE.match(page_text):
            flat.append((NEW_PART, page_idx))
            continue
        for raw in page_text.splitlines():
            cleaned = clean_line(raw)
            flat.append((cleaned, page_idx))

    # 차례를 지나 첫 문단부터 읽는다
    start = _find_body_start(flat)
    flat = flat[start:]

    paragraphs: list[Paragraph] = []
    current: Paragraph | None = None
    current_appendix: str | None = None
    current_section: str | None = None
    pending_section: str | None = None  # 다음 문단에 붙일 섹션 소제목

    def flush():
        nonlocal current
        if current is not None:
            paragraphs.append(current)
            current = None

    def next_nonempty(i: int) -> str | None:
        for j in range(i + 1, min(i + 5, len(flat))):
            s = flat[j][0].strip()
            if s:
                return s
        return None

    def starts_paragraph(s: str | None, *, strict: bool = False) -> bool:
        if not s:
            return False
        if ((current_appendix == "BC" and RE_DOIN_PARA.match(s))
                or (gaap_mode and RE_PRAC_PARA.match(s))):
            # 실무지침 차례는 번호와 표 안의 낱말 조각이 번갈아 나온다.
            return bool(current and current._buf and current._buf[-1].endswith("."))
        if strict:
            if RE_KO_PARA.match(s) or (not gaap_mode and RE_BC_PARA.match(s)):
                return True
            if standard.startswith("gaap_") and RE_OPINION.match(s):
                return True
            if current_appendix:
                m = RE_APP_PARA_INLINE.match(s) or RE_APP_PARA_ONLY.match(s)
                return bool(m and m[1] == current_appendix)
            if not gaap_mode:
                return bool(RE_PARA_INLINE.match(s) or RE_PARA_ONLY.match(s))
        return bool(
            RE_PARA_INLINE.match(s) or RE_PARA_ONLY.match(s) or RE_KO_PARA.match(s)
            or (not gaap_mode and RE_BC_PARA.match(s))
            or RE_GAAP_PARA_INLINE.match(s) or RE_GAAP_SUB_INLINE.match(s)
            or (current_appendix and RE_APP_PARA_INLINE.match(s))
            or (standard.startswith("gaap_") and RE_OPINION.match(s))
        )

    for i, (line, page_idx) in enumerate(flat):
        if line == NEW_PART:
            current_section = pending_section = None
            continue
        if not line.strip():
            continue
        stripped = line.strip()

        # 부록이 시작되는 줄
        m_app = RE_APPENDIX.match(stripped)
        if m_app:
            flush()
            current_appendix = m_app.group(1)
            current_section = None
            pending_section = None
            header = Paragraph(
                no=f"부록{current_appendix}",
                appendix=current_appendix,
                page=page_idx,
            )
            header._buf.append(stripped)
            paragraphs.append(header)
            continue

        # 결론도출근거 문단 (K-IFRS 만)
        m_bc = RE_BC_PARA.match(stripped) if not gaap_mode else None
        if m_bc:
            flush()
            if current_appendix != "BC" and not pending_section:
                current_section = None  # 앞 부록의 소제목을 물려받지 않는다
            # 여기부터는 "1 ..." 같은 일반 번호로 문단을 나누지 않는다
            current_appendix = "BC"
            ko = bool(m_bc.group(1))
            current = Paragraph(
                no=f"{'한' if ko else ''}{m_bc.group(2)}",
                appendix="BC",
                ko_added=ko,
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            if m_bc.group(3):
                current._buf.append(m_bc.group(3))
            continue

        # 반대의견(DO)과 도입(IN) 문단은 결론도출근거 뒤에 이어진다
        m_doin = RE_DOIN_PARA.match(stripped) if current_appendix == "BC" else None
        if m_doin:
            flush()
            current = Paragraph(
                no=m_doin.group(1),
                appendix="BC",
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            if m_doin.group(2):
                current._buf.append(m_doin.group(2))
            continue

        # 한N.M 문단
        m_ko = RE_KO_PARA.match(stripped)
        if m_ko:
            flush()
            current = Paragraph(
                no=f"한{m_ko.group(1)}",
                appendix=current_appendix,
                ko_added=True,
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            rest = m_ko.group(2)
            if rest:
                current._buf.append(rest)
            continue

        if standard.startswith("gaap_") and (opinion := RE_OPINION.match(stripped)):
            flush()
            current_section = pending_section or "소수의견"
            pending_section = None
            current = Paragraph(no=opinion[1], appendix="소수의견", page=page_idx, section=current_section)
            if opinion[2]:
                current._buf.append(opinion[2])
            continue

        # 실무지침 "실N.M 본문"
        m_prac = RE_PRAC_PARA.match(stripped) if gaap_mode else None
        if m_prac:
            flush()
            current = Paragraph(
                no=f"실{m_prac.group(1)}",
                appendix=current_appendix or "실무지침",
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            rest = m_prac.group(2)
            if rest:
                current._buf.append(rest)
            continue

        # 일반 문단 번호 "N 본문" 또는 "N". 부록 밖에서만
        m_inline = RE_PARA_INLINE.match(stripped) if not current_appendix else None
        m_only = RE_PARA_ONLY.match(stripped) if (not m_inline and not current_appendix) else None
        if m_inline or m_only:
            flush()
            no = (m_inline or m_only).group(1)
            current = Paragraph(
                no=no,
                appendix=current_appendix,
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            if m_inline:
                current._buf.append(m_inline.group(2))
            continue

        # "N. 본문"
        m_gaap = RE_GAAP_PARA_INLINE.match(stripped) if (gaap_mode and not current_appendix) else None
        if m_gaap:
            flush()
            current = Paragraph(
                no=m_gaap.group(1),
                appendix=current_appendix,
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            current._buf.append(m_gaap.group(2))
            continue

        # 세부 문단 "(N-M) 본문"
        m_gsub = RE_GAAP_SUB_INLINE.match(stripped) if (gaap_mode and not current_appendix) else None
        if m_gsub:
            flush()
            current = Paragraph(
                no=m_gsub.group(1),
                appendix=current_appendix,
                page=page_idx,
                section=pending_section or current_section,
            )
            pending_section = None
            current._buf.append(m_gsub.group(2))
            continue

        # 부록 문단 A1, B5, C12 (그 부록 안에서만)
        if current_appendix:
            m_aline = RE_APP_PARA_INLINE.match(stripped)
            m_aonly = RE_APP_PARA_ONLY.match(stripped) if not m_aline else None
            if (m_aline or m_aonly) and (m_aline or m_aonly).group(1) == current_appendix:
                flush()
                letter, num = (m_aline or m_aonly).group(1), (m_aline or m_aonly).group(2)
                current = Paragraph(
                    no=f"{letter}{num}",
                    appendix=current_appendix,
                    page=page_idx,
                    section=pending_section or current_section,
                )
                pending_section = None
                if m_aline:
                    current._buf.append(m_aline.group(3))
                continue

        # 소제목처럼 보이는 줄은 다음 글 줄이 문단 번호로 시작할 때만 소제목이다
        if starts_paragraph(nxt := next_nonempty(i)):
            # 지금 문단의 마지막 두 줄. 이 줄이 앞 문장에서 이어지는지 가린다
            last_buf = current._buf[-1].strip() if (current and current._buf) else ""
            before_last = (
                current._buf[-2].strip() if (current and len(current._buf) >= 2) else ""
            )

            # 열거 항목은 마침표가 없다. 그 다음 줄 전체가 참조 범위를 단 제목인지 본다.
            after_list = bool(RE_SUBCLAUSE_START.match(last_buf) and re.fullmatch(
                r".{4,}[(（]문단\s*[A-Z한]*\d[^)]*[~～∼][^)]*[)）]", stripped
            ))
            boundary = bool(current and current._buf and starts_paragraph(nxt, strict=True))
            opinion_title = standard.startswith("gaap_") and stripped.endswith("소수의견")
            # 폭을 채운 두 줄과 참조로 끝나는 셋째 줄이 한 제목인 경우
            if (boundary and len(current._buf) >= 3 and current._buf[-3].endswith(".")
                    and len(before_last) >= 25 and len(last_buf) >= 25
                    and not RE_SENTENCE_END.search(last_buf) and before_last.endswith(",")
                    and "(문단" in stripped
                    and looks_like_heading(before_last + last_buf + stripped, extended=True)):
                current_section = pending_section = before_last + last_buf + stripped
                del current._buf[-2:]
                flush()
                continue

            # 두 줄로 갈린 제목은 앞 문장의 마지막 줄까지 삼키지 않게 한다.
            if (
                last_buf
                and 25 <= len(last_buf) <= 45  # 폭을 다 채운 줄만. 짧은 상위 소제목과는 합치지 않는다
                and len(last_buf + stripped) <= 60
                and not RE_SUBCLAUSE_START.match(last_buf)
                and not last_buf.endswith(_HEADING_END_BAD)
                and not RE_SENTENCE_END.search(last_buf)
                and re.search(r"[가-힣]", last_buf)
                and before_last
                and not opinion_title
                and last_buf.count(":") + stripped.count(":") <= 1
                and (
                    (RE_SENTENCE_END.search(before_last) and RE_HEADING_CHARS.match(last_buf)
                     and looks_like_heading(stripped))
                    or (boundary and (before_last.endswith(".") or looks_like_heading(before_last))
                        and looks_like_heading(last_buf + stripped, extended=True))
                )
            ):
                joined = last_buf + stripped
                current._buf.pop()
                flush()
                current_section = joined
                pending_section = joined
                continue

            # 앞줄이 폭을 다 채우고도 문장이 끝나지 않았으면 이 줄은 그 문장의 나머지다
            mid_sentence = (
                last_buf and len(last_buf) >= 30 and not RE_SENTENCE_END.search(last_buf)
            )
            # 긴 제목과 문단 범위는 앞 문장이 끝났거나 명시적인 참조가 있을 때만 허용한다.
            parent = (boundary and before_last.endswith(".") and looks_like_heading(last_buf)
                      and not re.search(r"\d$", last_buf) and not RE_JOSA_START.match(last_buf))
            extended = boundary and (last_buf.endswith(".") or after_list or opinion_title or parent)
            if (
                (not mid_sentence or (extended and (after_list or opinion_title)))
                and not RE_JOSA_START.match(stripped)
                and (looks_like_heading(stripped) or (extended and looks_like_heading(stripped, extended=True)))
            ):
                if parent:
                    stripped = f"{current._buf.pop().strip()} > {stripped}"
                flush()
                current_section = stripped
                pending_section = stripped
                continue

        # 본문
        if current is not None:
            current._buf.append(line)

    flush()
    return [p.finalize() for p in paragraphs]


# ── 파일 ──────────────────────────────────────────────────────────────────
def build_result(source: str, pages: list[str], standard: str) -> dict:
    """쪽마다의 글에서 기준서 하나의 결과를 만든다. source 는 PDF 파일 이름이다."""
    if not any(pages):
        print("  [WARN] 텍스트 추출 실패 (스캔 이미지?)", file=sys.stderr)
        return {"standard": standard, "paragraphs": [], "source": source, "parsed_at": TODAY}

    paragraphs = parse_pages(pages, standard)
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
        pages = read_pages(pdf_path)
    except Exception as e:
        print(f"  [WARN] pdfplumber 실패: {e}", file=sys.stderr)
        pages = []
    return build_result(pdf_path.name, pages, standard)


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
            if (pdfs := sorted(d.glob("*.pdf")))]
