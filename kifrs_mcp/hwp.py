"""기준서의 한글 파일(HWP 5.0)에서 글을 꺼낸다.

한글 파일은 문단, 표, 각주를 따로 적어 두므로 줄을 이어 붙이거나 띄어쓰기를 짐작할 일이 없다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
https://cdn.hancom.com/link/docs/한글문서파일형식_5.0_revision1.3.pdf
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from collections import Counter
from pathlib import Path
from typing import Iterator, NamedTuple

import olefile

# 레코드의 종류
SECTIONS, LETTERS, SHAPE = 16, 21, 25                                                    # 문서 정보
PARAGRAPH, TEXT, LETTER_RUNS, RANGES, CONTROL, CELL, FORMULA = 66, 67, 68, 70, 71, 72, 88  # 본문
DELETED = 17  # 변경 추적에서 지운 글에 붙는 표시. 글자는 파일에 그대로 남아 있다

# 글 속의 제어 문자. 여덟 자리를 차지하고, 앞의 것에는 표나 각주 같은 딸린 레코드가 있다
WITH_RECORD = {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}
ALONE = {4, 5, 6, 7, 8, 9, 19, 20}
TAB = 9
AS_LETTER = {10: "\n", 24: "-", 30: " ", 31: " "}
LOWER = 500  # 글자처럼 놓지 않은 표는 문단의 맨 위에서 이만큼(5포인트) 내려와 있으면 그 문단의 글 아래에 보인다

RE_CONTENTS = re.compile(r"(?:[^\n]{0,20}\s)?목\s*차")


class Line(NamedTuple):
    """문단 하나나 표 하나."""
    text: str
    table: bool = False
    size: int = 0             # 글자 크기(포인트)
    strong: bool = False      # 모두 굵거나 기울어진 글
    gap: bool = False         # 앞에 빈 문단이 있다
    notes: tuple[str, ...] = ()


def _records(data: bytes) -> list[tuple[int, bytes, list]]:
    """(종류, 내용, 아래에 딸린 레코드)의 나무."""
    root: list = []
    path = [root]
    at = 0
    while at + 4 <= len(data):
        head = int.from_bytes(data[at:at + 4], "little")
        at += 4
        size = head >> 20
        if size == 0xFFF:
            size = int.from_bytes(data[at:at + 4], "little")
            at += 4
        record = (head & 0x3FF, data[at:at + size], [])
        at += size
        del path[(head >> 10 & 0x3FF) + 1:]
        path[-1].append(record)
        path.append(record[2])
    return root


class _Reader:
    def __init__(self, source: Path | io.BytesIO):
        if not olefile.isOleFile(source):
            raise ValueError("한글 5.0 파일이 아니다")
        if isinstance(source, io.BytesIO):
            source.seek(0)
        with olefile.OleFileIO(source) as ole:
            flags = int.from_bytes(ole.openstream("FileHeader").read()[36:40], "little")
            if flags & 0b110:
                raise ValueError("암호가 걸렸거나 배포용으로 저장한 한글 파일이라 읽을 수 없다")

            def load(name: str) -> bytes:
                data = ole.openstream(name).read()
                return zlib.decompress(data, -15) if flags & 1 else data

            info = _records(load("DocInfo"))
            count = next(int.from_bytes(d[:2], "little") for kind, d, _ in _walk(info) if kind == SECTIONS)
            sections = [load(f"BodyText/Section{n}") for n in range(count)]
        self.letters = [struct.unpack_from("<iI", d, 42) for kind, d, _ in _walk(info) if kind == LETTERS]
        self.shapes = [(int.from_bytes(d[:4], "little"), int.from_bytes(d[30:32], "little"))
                       for kind, d, _ in _walk(info) if kind == SHAPE]
        self.counts: Counter[int] = Counter()  # 자동 번호마다 지금까지 센 수
        self.gap = False
        # 변경 추적을 쓴 파일에는 똑같은 구역이 한 번 더 들어 있기도 하다(제1027호, 제1033호)
        self.lines = [line for data in dict.fromkeys(sections) for kind, d, below in _records(data)
                      if kind == PARAGRAPH for line in self.paragraph(d, below)]

    def paragraph(self, data: bytes, below: list) -> Iterator[Line]:
        """문단 하나의 글과, 그 자리에 놓인 표와 글상자."""
        letters: tuple[int, ...] = ()
        runs: list[tuple[int, int]] = []
        gone: set[int] = set()
        controls = []
        for kind, d, under in below:
            if kind == TEXT:
                letters = struct.unpack(f"<{len(d) // 2}H", d)
            elif kind == LETTER_RUNS:
                runs = list(struct.iter_unpack("<II", d))
            elif kind == RANGES:
                for start, end, mark in struct.iter_unpack("<III", d):
                    if mark >> 24 == DELETED:
                        gone.update(range(start, end))
            elif kind == CONTROL:
                controls.append((d, under))

        shape, numbering = self.shapes[int.from_bytes(data[8:10], "little")]
        text = {2: self.number(numbering), 3: "• "}.get(shape >> 23 & 3, "") if any(c >= 32 for c in letters) else ""
        out: list[int] = []
        looks: set[int] = set()  # 보이는 글자마다의 글자 모양
        notes: list[str] = []
        empty = True
        lower = []  # 글 아래에 놓인 표와 글상자
        waiting = iter(controls)
        at = look = 0

        def flush() -> Iterator[Line]:
            nonlocal text, empty
            text += struct.pack(f"<{len(out)}H", *out).decode("utf-16-le", "replace")
            out.clear()
            if text.strip():
                shown = [self.letters[n] for n in looks]
                yield Line(text, False, max((size for size, _ in shown), default=0) // 100,
                           bool(shown) and all(style & 0b11 for _, style in shown), self.gap, tuple(notes))
                self.gap = empty = False
            text = ""
            looks.clear()
            notes.clear()

        def place(name: bytes, under: list) -> list[Line]:
            nonlocal empty
            gap, self.gap = self.gap, True
            lines = list(self.table(under) if name == b"tbl" else self.inside(under))
            self.gap = gap or bool(lines)
            empty = empty and not lines
            return lines

        while at < len(letters):
            c = letters[at]
            here = at
            while runs and runs[0][0] <= here:
                look = runs.pop(0)[1]
            at += 8 if c in WITH_RECORD or c in ALONE else 1
            control = next(waiting, None) if c in WITH_RECORD else None
            if here in gone:
                continue
            if control:
                name = control[0][:4][::-1].strip()
                if name in (b"fn", b"en"):
                    note = "\n".join(line.text.strip() for line in self.inside(control[1]))
                    mark = re.match(r"한?\d+\)", note)
                    notes.append(note)
                    if mark and mark[0][0] == "한" and out[-1:] == [ord("한")]:  # "한" 을 본문에도 적어 두었다
                        out.pop()
                    out += map(ord, mark[0] if mark else "*)")
                elif name == b"atno":
                    kind, n = struct.unpack_from("<IH", control[0], 4)
                    out += map(ord, f"{n})" if kind & 15 in (1, 2) else str(n))
                elif name == b"eqed":
                    formula = next(d for kind, d, _ in _walk(control[1]) if kind == FORMULA)
                    script = formula[6:6 + 2 * int.from_bytes(formula[4:6], "little")].decode("utf-16-le")
                    for name, sign in {"{": "(", "}": ")", " over ": "/", "SQRT ": "√", " ": ""}.items():
                        script = script.replace(name, sign)
                    out += map(ord, script.strip())
                elif name in (b"tbl", b"gso"):
                    flags, down = struct.unpack_from("<Ii", control[0], 4)
                    if not flags & 1 and down >= LOWER:
                        lower.append((name, control[1]))
                    else:
                        yield from flush()
                        yield from place(name, control[1])
            elif c == TAB or c >= 32 or c in AS_LETTER:
                out.append(ord(AS_LETTER.get(c, chr(c))))
                if c > 32:
                    looks.add(look)
        yield from flush()
        for name, under in lower:
            yield from place(name, under)
        if empty:
            self.gap = True

    def number(self, numbering: int) -> str:
        """자동으로 매기는 문단 번호. 기준서에는 첫 단계의 1, 2, 3 만 쓰였다."""
        self.counts[numbering] += 1
        return f"{self.counts[numbering]}. "

    def cells(self, below: list) -> Iterator[tuple[bytes, list[Line]]]:
        """칸이나 글상자마다의 (자리, 글)."""
        place, lines = None, []
        for kind, d, under in below:
            if kind == CELL:
                if place is not None:
                    yield place, lines
                place, lines = d, []
            elif kind == PARAGRAPH:
                lines += self.paragraph(d, under)
            else:
                yield from self.cells(under)
        if place is not None:
            yield place, lines

    def inside(self, below: list) -> Iterator[Line]:
        for _, lines in self.cells(below):
            yield from lines

    def table(self, below: list) -> Iterator[Line]:
        grid: dict[tuple[int, int], list[Line]] = {}
        for place, lines in self.cells(below):
            column, row = struct.unpack_from("<HH", place, 8)
            if lines:
                grid[row, column] = lines
        yield from table_lines(grid, self.gap)


def table_lines(grid: dict[tuple[int, int], list[Line]], gap: bool = False) -> Iterator[Line]:
    """{(행, 열): 칸의 글}을 한 행에 한 줄로 적고 칸 사이에 | 를 넣는다. 열이 하나뿐이면 글을 두른 상자로 보고 안의 문단을 그대로 꺼낸다(차례는 빼고)."""
    columns = sorted({column for _, column in grid})
    contents = grid and RE_CONTENTS.match("".join(line.text for line in grid[min(grid)]))
    if len(columns) < 2 and not contents:
        for key in sorted(grid):
            yield from grid[key]
        return
    rows = []
    for row in sorted({row for row, _ in grid}):
        texts = [[line.text.strip() for line in grid.get((row, column), ())] for column in columns]
        tall = {len(t) for t in texts if t}
        # 칸마다 문단 수가 같으면 줄을 맞춰 적은 것이다
        for n in range(max(tall) if len(tall) == 1 else 1):
            cells = [t[n] if t else "" for t in texts] if len(tall) == 1 else ["\n".join(t) for t in texts]
            rows.append(" | ".join(cells).rstrip(" |"))
    notes = tuple(note for lines in grid.values() for line in lines for note in line.notes)
    yield Line("\n".join(rows), True, gap=gap, notes=notes)


def _walk(records: list) -> Iterator[tuple[int, bytes, list]]:
    for record in records:
        yield record
        yield from _walk(record[2])


def read_bytes(data: bytes) -> list[Line]:
    """한글 파일 하나의 글."""
    return _Reader(io.BytesIO(data)).lines


def read_parts(path: Path) -> list[list[Line]]:
    """한글 파일마다의 글. 압축 파일은 풀지 않고 안의 한글 파일을 본문, 결론도출근거, 실무지침 차례로 읽는다."""
    if path.suffix.lower() != ".zip":
        return [_Reader(path).lines]
    # 제5004호의 압축 파일은 이름의 문자 인코딩을 적어 두지 않았다
    with zipfile.ZipFile(path, metadata_encoding="cp949") as z:
        names = [n for n in z.namelist() if n.lower().endswith(".hwp") and not re.search(r"요약|대비표|양식", n)]
        names.sort(key=lambda n: ("결론도출근거" in n) + 2 * ("실무지침" in n))
        return [read_bytes(z.read(n)) for n in names]
