"""한국회계기준원 공개 게시판에서 기준서 목록과 PDF 파일을 가져온다.

목록 화면에 기준서마다 지금 시행 중인 파일이 함께 적혀 있다. 그 파일 번호로 내려받는다.
"""
from __future__ import annotations

import html
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

import requests

from .paths import is_pdf, pdf_files

BASE = "https://www.kasb.or.kr"

# 종류마다 목록 화면, 게시판 번호(gubun), 상세 화면이 다르다
CATEGORIES: dict[str, dict[str, str]] = {
    "kifrs":   {"list": "/front/board/ingAccountingList.do",  "gubun": "3001", "view": "/front/board/View3001.do"},
    "gaap":    {"list": "/front/board/List3003.do",           "gubun": "3003", "view": "/front/board/View3003.do"},
    "special": {"list": "/front/board/List3004.do",           "gubun": "3004", "view": "/front/board/View3004.do"},
    "smb":     {"list": "/front/board/List3005.do",           "gubun": "3005", "view": "/front/board/View3005.do"},
    "nonprofit": {"list": "/front/board/List3006.do",         "gubun": "3006", "view": "/front/board/View3006.do"},
    "preface": {"list": "/front/board/List3007.do",           "gubun": "3007", "view": "/front/board/View3007.do"},
    "ifrs":    {"list": "/front/board/List3013.do",           "gubun": "3013", "view": "/front/board/View3013.do"},
}


@dataclass
class FileRef:
    file_no: str
    file_seq: str
    filename: str   # 링크의 title 속성에 적힌 이름
    ext: str        # "pdf" | "hwp" | "zip"


@dataclass
class Standard:
    gubun: str
    seq: str
    number: str   # 예: "1101"
    title: str    # 예: "제1101호 한국채택국제회계기준의 최초채택"
    files: list[FileRef] = field(default_factory=list)  # 목록에 걸린 파일


def _slug(s: str) -> str:
    return re.sub(r"[^\w가-힣]+", "_", s).strip("_")[:40]


def build_session() -> requests.Session:
    s = requests.Session()
    s.headers["Accept-Language"] = "ko"
    return s


# ── 목록 ──────────────────────────────────────────────────────────────────
# <a onclick="javascript:fn_Detail('3001','59');"><span>제목</span></a> 뒤로 그 기준서의 파일 링크가 이어진다
_ROW_RE = re.compile(r"""fn_Detail\(['"](\d+)['"]\s*,\s*['"](\d+)['"]\)[^>]*>\s*(?:<span[^>]*>)?\s*([^<]+?)\s*<""")
_FILE_RE = re.compile(r"""<a\s[^>]*?title="([^"]*)"[^>]*?fileDownload\('(-?\d+)',\s*'(\d+)'\)""")


def read_page(r: requests.Response) -> str:
    r.raise_for_status()
    # 응답이 문자 인코딩을 알려 주지 않으면 UTF-8 로 읽는다
    if r.encoding is None or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    return r.text


def read_files(page: str) -> list[FileRef]:
    """화면에 걸린 파일. title 속성은 "다운로드 하려면 클릭하세요 <파일명>.pdf" 꼴이라 끝의 이름만 남긴다."""
    refs = []
    for title, file_no, file_seq in _FILE_RE.findall(page):
        name = html.unescape(title).split()[-1]
        refs.append(FileRef(file_no, file_seq, name, name.rpartition(".")[2].lower()))
    return refs


def fetch_list(session: requests.Session, category: str) -> list[Standard]:
    page = read_page(session.get(BASE + CATEGORIES[category]["list"], timeout=30))
    rows = list(_ROW_RE.finditer(page))
    standards: list[Standard] = []
    seen: set[str] = set()
    for m, after in zip(rows, [*rows[1:], None]):
        gubun, seq, title = m[1], m[2], html.unescape(m[3])
        if seq in seen:
            continue
        seen.add(seq)
        num_m = re.search(r"제(\d{4}(?:-\d+)?)호", title)
        number = num_m.group(1) if num_m else _slug(title)
        files = read_files(page[m.end():after.start() if after else len(page)])
        standards.append(Standard(gubun, seq, number, title, files))
    return standards


def _first_number(name: str) -> str | None:
    """이름에 맨 처음 나오는 제N호나 제N장의 번호."""
    m = re.search(r"제0*(\d+)[호장]", name)
    return m.group(1) if m else None


def current_pdf(std: Standard) -> FileRef | None:
    """그 기준서의 PDF. PDF 가 따로 없으면 PDF 를 묶은 압축 파일을 고른다.

    이름에 다른 기준서의 번호가 적힌 것은 고르지 않는다. 제1118호에는 그것이 대신하는 제1001호의
    옛 PDF 가 앞에 함께 걸려 있다(2026-12-31).
    """
    own = _first_number(std.title)
    mine = [ref for ref in std.files if is_pdf(ref.filename) and (own is None or _first_number(ref.filename) in (own, None))]
    return min(mine, key=lambda ref: ref.ext != "pdf", default=None)


# ── 내려받기 ──────────────────────────────────────────────────────────────
_CD_FILENAME_STAR = re.compile(r"filename\*=UTF-8''([^;]+)", re.I)
_CD_FILENAME = re.compile(r'filename="([^"]+)"', re.I)
_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*]')


def _filename_from_response(r: requests.Response, fallback: str) -> str:
    cd = r.headers.get("Content-Disposition", "")
    m = _CD_FILENAME_STAR.search(cd)
    if m:
        return unquote(m.group(1)).strip()
    m = _CD_FILENAME.search(cd)
    if m:
        raw = m.group(1)
        # 따옴표 안에 UTF-8 을 %XX 로 적어 보내는 경우가 있다
        try:
            return unquote(raw)
        except Exception:
            return raw
    return fallback


def safe_filename(filename: str) -> str:
    """Windows 파일 이름에 쓸 수 없는 글자를 바꾼다. 게시판의 이름과 받은 파일을 견줄 때도 쓴다."""
    return _FORBIDDEN_RE.sub("_", filename).strip()


def download_file(session: requests.Session, ref: FileRef, out_dir: Path, *, referer: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    r = session.post(
        BASE + "/commonFile/fileDownload.do",
        data={"fileNo": ref.file_no, "fileSeq": ref.file_seq},
        headers={"Referer": BASE + referer},
        timeout=120,
        stream=True,
    )
    r.raise_for_status()
    filename = _filename_from_response(r, ref.filename)
    out = out_dir / safe_filename(filename)
    if out.exists() and out.stat().st_size > 0:
        return out  # 받아 둔 파일이 있으면 그대로 둔다
    with open(out, "wb") as f:
        for chunk in r.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
    return out


def replace_pdf(session: requests.Session, ref: FileRef, category: str, std_dir: Path) -> Path:
    """받아서 PDF 인지 본 뒤 기준서 폴더에 둔다. 있던 PDF 는 archive/ 로 간다."""
    incoming = std_dir / ".incoming"
    if incoming.exists():  # 앞서 끊긴 조각
        for old in incoming.iterdir():
            old.unlink()
    got = download_file(session, ref, incoming, referer=CATEGORIES[category]["list"])
    with got.open("rb") as f:
        whole = zipfile.is_zipfile(f) if ref.ext == "zip" else b"%PDF" in f.read(1024)
    if not whole:
        raise ValueError("받은 파일이 PDF 가 아니다")
    archive_pdfs(std_dir)
    # 게시판과 견줄 때 쓰는 이름으로 둔다. 받은 파일의 이름은 문장 부호가 다를 수 있다
    got = got.replace(std_dir / safe_filename(ref.filename))
    incoming.rmdir()
    return got


def archive_pdfs(std_dir: Path) -> None:
    """있던 PDF 를 archive/ 로 옮긴다. 같은 이름을 보관해 두었으면 뒤에 번호를 붙인다."""
    for pdf in pdf_files(std_dir):
        kept = std_dir / "archive" / pdf.name
        kept.parent.mkdir(exist_ok=True)
        n = 1
        while kept.exists():
            n += 1
            kept = kept.with_stem(f"{pdf.stem}_{n}")
        pdf.rename(kept)
