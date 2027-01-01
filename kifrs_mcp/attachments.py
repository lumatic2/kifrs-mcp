"""질의회신에 붙은 파일(HWP, HWPX, PDF)에서 글을 꺼낸다. 문단 하나나 표 하나가 한 줄이고, 각주는 그 문단 바로 뒤에 둔다."""
from __future__ import annotations

import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from statistics import median
from typing import Iterator

from .hwp import Line, read_bytes, table_lines


def read(data: bytes) -> list[str]:
    if data.startswith(b"%PDF"):
        return _pdf(data)
    lines = _hwpx(data) if data.startswith(b"PK") else read_bytes(data)
    return [text for line in lines for text in (line.text.strip(), *line.notes) if text]


# ── HWPX ──────────────────────────────────────────────────────────────────
# 압축 파일 안에 구역마다 XML 이 하나씩 들어 있다
_P = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
_BLANK = {"tab": "\t", "lineBreak": "\n", "nbSpace": " ", "fwSpace": " "}


def _hwpx(data: bytes) -> Iterator[Line]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        sections = {int(m[1]): m[0] for n in z.namelist() if (m := re.fullmatch(r"Contents/section(\d+)\.xml", n))}
        for _, name in sorted(sections.items()):
            for p in ET.fromstring(z.read(name)).iterfind(_P + "p"):
                yield from _paragraph(p)


def _paragraph(p: ET.Element) -> Iterator[Line]:
    """문단 하나의 글과, 그 자리에 놓인 표와 글상자. 쪽마다 되풀이되는 머리말과 꼬리말은 뺀다."""
    text, notes = "", []
    for e in (e for run in p.iterfind(_P + "run") for e in run):
        kind = e.tag.removeprefix(_P)
        if kind == "t":
            text += (e.text or "") + "".join(_BLANK.get(c.tag.removeprefix(_P), "") + (c.tail or "") for c in e)
        elif kind == "ctrl":
            for number in e.iterfind(_P + "autoNum"):
                text += f"{number.get('num')})"
            for note in [*e.iterfind(_P + "footNote"), *e.iterfind(_P + "endNote")]:
                text += f"{note.get('number')})"
                notes.append("\n".join(line.text.strip() for line in _inside(note)))
        else:
            if text.strip():
                yield Line(text, notes=tuple(notes))
                text, notes = "", []
            if kind == "tbl":
                grid = {}
                for cell in e.iterfind(f"{_P}tr/{_P}tc"):
                    at = cell.find(_P + "cellAddr")
                    if lines := list(_inside(cell)):
                        grid[int(at.get("rowAddr")), int(at.get("colAddr"))] = lines
                yield from table_lines(grid)
            else:
                for box in e.iter(_P + "drawText"):
                    yield from _inside(box)
    if text.strip():
        yield Line(text, notes=tuple(notes))


def _inside(box: ET.Element) -> Iterator[Line]:
    for p in box.iterfind(f"{_P}subList/{_P}p"):
        yield from _paragraph(p)


# ── PDF ───────────────────────────────────────────────────────────────────
# 줄마다 잘린 글을 문단으로 잇는다. 낱말이 잘리지 않은 줄은 끝에 빈칸이 남아 있어 그대로 이어도 띄어쓰기가 맞다
_START = re.compile(r"\s*(?:[ㅁ□○◦•※*]|[⑴-⒇①-⑳㈎-㈛]|\((?:\d|[가-힣]{2} ?\d)\) |\d{1,2}\) )")
_NUMBER = re.compile(r"\s*(부?)(\d{1,3}) ")
_HEAD = re.compile(r"\s*(?:질의회신 Reference|관련 ?회계기준|색인어|배경 및 질의|회신|판단 ?근거|참고 ?자료|질의자의 의문사항.*"
                   r"|질의에서 제시된 견해|검토 ?과정에서 논의된 내용)(?:\d+\))?\s*")
_FULL = 0.8  # 글줄이 이보다 짧으면 문단이 거기서 끝난 것이다


def _pdf(data: bytes) -> list[str]:
    import pypdfium2  # 질의회신을 받을 때만 쓴다

    lines: list[str] = []
    doc = pypdfium2.PdfDocument(data)
    try:
        rows = _rows_by_place if doc.get_metadata_value("Producer") == "Microsoft: Print To PDF" else _rows
        for n in range(len(doc)):
            # 쪽 번호는 홀로 서거나 마지막 줄 끝에 붙어 나온다
            number = rf"{n + 1}/{len(doc)}"
            text = re.sub(rf"(?m)^\s*{number}\s*$|{number}\s*\Z", "", "\n".join(rows(doc[n].get_textpage())))
            lines += [line for line in text.split("\n") if line.strip()]
    finally:
        doc.close()

    wide = [w for line in lines if (w := _width(line)) > 40]
    full = _FULL * median(wide) if wide else 0
    # 낱말이 끝난 줄에는 빈칸이 남는데 더러 빠진다. 낱말에서만 줄을 바꾸는 문서면 모두 채운다
    ends = [line.endswith(" ") for line in lines if _width(line) >= full]
    gap = " " if sum(ends) > 0.7 * len(ends) else ""
    out: list[str] = []
    last = {"": 0, "부": 0}  # 마지막 문단 번호. 이어지는 번호일 때만 문단의 시작으로 본다
    closed = True
    for line in lines:
        m = _NUMBER.match(line)
        numbered = bool(m) and int(m[2]) == last[m[1]] + 1
        if numbered:
            last[m[1]] += 1
        head = bool(_HEAD.fullmatch(line))
        if closed or numbered or head or _START.match(line):
            out.append(line)
        else:
            out[-1] += gap + line
        closed = head or _width(line) < full or line.endswith((".", "?"))
    return [re.sub(r"[ \t\xa0]+", " ", text).strip() for text in out]


def _chars(page) -> Iterator[tuple[float, float, float, str]]:
    """쪽의 글자를 적힌 차례로 (가운데 높이, 왼쪽, 오른쪽, 글자). 빈 자리를 보고 짐작해 넣은 빈칸은 높이가 없다."""
    from pypdfium2.raw import FPDFText_GetUnicode, FPDFText_IsGenerated

    for n in range(page.count_chars()):
        if FPDFText_IsGenerated(page, n):
            yield 0, 0, 0, ""
        else:
            left, bottom, right, top = page.get_charbox(n, loose=True)
            yield (bottom + top) / 2, left, right, chr(FPDFText_GetUnicode(page, n))


_RISE = 6  # 높이가 이만큼 넘게 다르면 다른 줄이다. 위첨자는 같은 줄에 둔다


def _rows(page) -> Iterator[str]:
    line, height, gap = "", None, False
    for middle, _, _, char in _chars(page):
        if not char:
            gap = True
            continue
        if height is None or abs(middle - height) > _RISE:
            yield line
            line, height = "", middle
        elif gap:
            line += " "
        line += char
        gap = False
    yield line


def _rows_by_place(page) -> Iterator[str]:
    """글자가 놓인 자리대로 읽는다. 「Microsoft Print to PDF」로 만든 파일은 숫자와 문장부호를 줄 뒤에 따로 적어 둔다."""
    rows: list[tuple[float, list[tuple[float, float, str]]]] = []
    for middle, left, right, char in _chars(page):
        if char:
            near = min(rows, key=lambda row: abs(row[0] - middle), default=None)
            if near is None or abs(near[0] - middle) > _RISE:
                rows.append(near := (middle, []))
            near[1].append((left, right, char))
    for _, chars in sorted(rows, key=lambda row: -row[0]):
        line, at = "", None
        for left, right, char in sorted(chars):
            line += (" " if at is not None and left - at > 2 and char != " " and line[-1] != " " else "") + char
            at = right
        yield line


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text.strip())
