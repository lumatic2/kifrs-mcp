"""게시판의 현행 PDF 와 색인한 기준서를 견준다.

색인에는 받은 PDF 의 파일 이름이 남아 있고 그 이름에는 개정 정보가 들어 있다. 이름이 달라졌거나,
이름은 같아도 게시판의 파일 번호가 지난번에 적어 둔 것과 다르면 바뀐 것으로 본다.

리포트의 drifts 는 색인한 기준서 가운데 바뀐 것이고 kind 로 까닭을 나눈다.
  filename_changed  게시판의 파일 이름이 색인한 것과 다르다
  fileref_changed   이름은 같고 파일 번호가 지난번과 다르다
  fetch_empty       상세 화면에 PDF 가 없다
uncovered 는 게시판에는 있고 색인에는 없는 항목이다.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import kasb
from .paths import DB_PATH, DRIFT_DIR

SNAPSHOT_PATH = DRIFT_DIR / "snapshot.json"
DEFAULT_CATEGORIES = ["kifrs", "gaap", "special"]  # 색인하는 종류


def _id_candidates(category: str, std: kasb.Standard) -> list[str]:
    """게시판 목록의 항목이 색인에서 가질 수 있는 기준서 id.

    kifrs 는 '1115' 나 '재무보고를_위한_개념체계', gaap 는 'gaap_01'(제N장),
    special 은 'special_5002'(제N호) 처럼 쓴다.
    """
    slug = kasb._slug(std.title)
    nums = [std.number]
    # 목록의 number 는 제N호만 잡으므로 제N장은 제목에서 다시 뽑는다
    m = re.search(r"제(\d+)[호장]", std.title)
    if m:
        nums += [m.group(1), m.group(1).zfill(2)]
    cands = nums + [slug]
    if category != "kifrs":
        cands = [f"{category}_{n}" for n in nums] + [f"{category}_{slug}"] + cands
    # 순서를 지키며 겹치는 것을 뺀다
    seen: set[str] = set()
    return [c for c in cands if not (c in seen or seen.add(c))]


def load_local(db_path: Path = DB_PATH) -> dict[str, str]:
    """색인한 기준서마다의 PDF 파일 이름 {id: source}."""
    if not db_path.exists():
        raise FileNotFoundError(f"색인이 없다: {db_path}")
    with sqlite3.connect(db_path) as db:
        return dict(db.execute("SELECT id, source FROM standard"))


def fetch_current(
    categories: list[str],
    *,
    only: str | None = None,
    delay: float = 0.2,
) -> tuple[list[dict], list[str]]:
    """게시판에서 종류별 기준서 목록과 현행(맨 앞) PDF 를 모아 (entries, errors) 를 돌려준다.

    entry 의 키는 category, number, seq, title, filename, file_no, file_seq 다.
    """
    session = kasb.build_session()
    entries: list[dict] = []
    errors: list[str] = []
    for category in categories:
        try:
            standards = kasb.fetch_list(session, category)
        except Exception as e:
            errors.append(f"{category}: 목록을 읽지 못했다 ({e})")
            continue
        if not standards:
            errors.append(f"{category}: 목록이 비어 있다. 게시판의 모양이 바뀌었을 수 있다")
            continue
        if only:
            standards = [s for s in standards if s.number.startswith(only)]
        for std in standards:
            try:
                refs = kasb.fetch_detail_files(session, std, category)
            except Exception as e:
                errors.append(f"{category}/{std.number}: 상세 화면을 읽지 못했다 ({e})")
                continue
            pdfs = [r for r in refs if r.ext == "pdf"]
            entries.append({
                "category": category,
                "number": std.number,
                "seq": std.seq,
                "title": std.title,
                "filename": kasb.safe_filename(pdfs[0].filename) if pdfs else None,
                "file_no": pdfs[0].file_no if pdfs else None,
                "file_seq": pdfs[0].file_seq if pdfs else None,
            })
            if delay:
                time.sleep(delay)
    return entries, errors


def load_snapshot(path: Path = SNAPSHOT_PATH) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_snapshot(entries: list[dict], path: Path = SNAPSHOT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    snap = {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "entries": {f"{e['category']}:{e['number']}": e for e in entries},
    }
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")


def compare(
    entries: list[dict],
    local: dict[str, str],
    prev_snapshot: dict | None = None,
) -> dict:
    """게시판의 지금 모습을 색인, 지난번에 적어 둔 것과 견줘 리포트를 만든다."""
    prev_entries = (prev_snapshot or {}).get("entries", {})
    drifts: list[dict] = []       # 색인한 기준서 가운데 바뀐 것
    uncovered: list[dict] = []    # 색인에 없는 게시판 항목
    matched = 0
    for e in entries:
        std = kasb.Standard(gubun="", seq=e["seq"], number=e["number"], title=e["title"])
        db_id = next((c for c in _id_candidates(e["category"], std) if c in local), None)
        base = {
            "category": e["category"], "number": e["number"], "title": e["title"],
            "standard_id": db_id, "kasb_filename": e["filename"],
        }
        if db_id is None:
            uncovered.append({**base, "kind": "not_in_db",
                              "detail": "게시판에는 있고 색인에는 없다. 새로 나왔거나 이름을 잇지 못했다"})
            continue
        matched += 1
        if e["filename"] is None:
            drifts.append({**base, "kind": "fetch_empty", "db_source": local[db_id],
                           "detail": "상세 화면에 PDF 가 없다"})
            continue
        if local[db_id] != e["filename"]:
            drifts.append({**base, "kind": "filename_changed", "db_source": local[db_id],
                           "detail": "PDF 의 파일 이름이 다르다. 개정됐을 수 있으니 이 기준서를 갱신한다"})
            continue
        prev = prev_entries.get(f"{e['category']}:{e['number']}")
        if prev and (prev.get("file_no"), prev.get("file_seq")) != (e["file_no"], e["file_seq"]):
            drifts.append({**base, "kind": "fileref_changed", "db_source": local[db_id],
                           "detail": "같은 이름으로 다시 올라왔다. 내용을 확인한다"})
    checked_ids = {
        c for e in entries
        for c in _id_candidates(e["category"], kasb.Standard("", e["seq"], e["number"], e["title"]))
    }
    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "kasb_entries": len(entries),
        "db_standards": len(local),
        "matched": matched,
        "db_unmatched": sorted(set(local) - checked_ids),
        "drifts": drifts,
        "uncovered": uncovered,
    }
