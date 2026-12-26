"""한국회계기준원 공개 게시판에서 기준서 목록과 PDF 파일을 가져온다.

목록 화면에서 기준서를, 상세 화면에서 파일 번호를 뽑고, 그 번호로 파일을 내려받는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import requests

BASE = "https://www.kasb.or.kr"
SITE_CD = "002000000000000"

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
class Standard:
    gubun: str
    seq: str
    number: str   # 예: "1101"
    title: str    # 예: "제1101호 한국채택국제회계기준의 최초채택"


@dataclass
class FileRef:
    file_no: str
    file_seq: str
    filename: str   # 상세 화면의 title 속성에 적힌 이름
    ext: str        # "pdf" | "hwp"


def _slug(s: str) -> str:
    return re.sub(r"[^\w가-힣]+", "_", s).strip("_")[:40]


def build_session() -> requests.Session:
    s = requests.Session()
    s.headers["Accept-Language"] = "ko"
    return s


# ── 목록 ──────────────────────────────────────────────────────────────────
_ROW_RE = re.compile(
    # <a onclick="javascript:fn_Detail('3001','59');">(<span>)?제목(</span>)?</a>
    r"fn_Detail\([\'\"](\d+)[\'\"]\s*,\s*[\'\"](\d+)[\'\"]\)\s*;?\s*\"[^>]*>(?:\s*<span[^>]*>)?\s*([^<]+?)\s*(?:</span>)?\s*</a>",
    re.S,
)


def fetch_list(session: requests.Session, category: str) -> list[Standard]:
    cat = CATEGORIES[category]
    r = session.get(BASE + cat["list"], timeout=30)
    r.raise_for_status()
    # 응답이 문자 인코딩을 알려 주지 않으면 UTF-8 로 읽는다
    if r.encoding is None or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    html = r.text
    standards: list[Standard] = []
    seen: set[str] = set()
    for m in _ROW_RE.finditer(html):
        gubun, seq, title = m.group(1), m.group(2), m.group(3).strip()
        if seq in seen:
            continue
        seen.add(seq)
        num_m = re.search(r"제(\d{4}(?:-\d+)?)호", title)
        number = num_m.group(1) if num_m else _slug(title)
        standards.append(Standard(gubun=gubun, seq=seq, number=number, title=title))
    return standards


# ── 상세 ──────────────────────────────────────────────────────────────────
_FILE_DOWNLOAD_RE = re.compile(
    r'<a\s+[^>]*title="([^"]+)"[^>]*class="ico_(pdf|hwp)[^"]*"[^>]*onclick="[^"]*fileDownload\(\'(-?\d+)\',\'(\d+)\'\)',
    re.S,
)


def fetch_detail_files(session: requests.Session, std: Standard, category: str) -> list[FileRef]:
    cat = CATEGORIES[category]
    r = session.post(
        BASE + cat["view"],
        data={"siteCd": SITE_CD, "gubun": std.gubun, "accstdSeq": std.seq},
        headers={"Referer": BASE + cat["list"]},
        timeout=30,
    )
    r.raise_for_status()
    if r.encoding is None or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    html = r.text
    refs: list[FileRef] = []
    for m in _FILE_DOWNLOAD_RE.finditer(html):
        title_attr, ext, file_no, file_seq = m.groups()
        # title 속성은 "다운로드 하려면 클릭하세요 <파일명>.pdf" 꼴이라 끝의 파일 이름만 남긴다
        fn_m = re.search(rf"([^\s]+\.{ext})\s*$", title_attr)
        filename = fn_m.group(1) if fn_m else title_attr.strip()
        refs.append(FileRef(file_no=file_no, file_seq=file_seq, filename=filename, ext=ext))
    return refs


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


def archive_pdfs(std_dir: Path) -> None:
    """있던 PDF 를 archive/ 로 옮긴다. 같은 이름을 보관해 두었으면 뒤에 번호를 붙인다."""
    for pdf in list(std_dir.glob("*.pdf")):
        kept = std_dir / "archive" / pdf.name
        kept.parent.mkdir(exist_ok=True)
        n = 1
        while kept.exists():
            n += 1
            kept = kept.with_stem(f"{pdf.stem}_{n}")
        pdf.rename(kept)
