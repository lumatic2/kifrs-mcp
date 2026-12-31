"""setup 과 check.

setup 은 세 단계다. PDF 를 받고, 여러 프로세스로 읽어 `standards/parsed/` 에 하나씩 적어 두고,
다 읽은 뒤 색인에 넣는다. 읽는 도중에 끊기면 색인은 손대지 않은 채로 남고, 다음 setup 이
적어 둔 것부터 이어서 한다. 색인은 판마다 하나이고, 지난 판의 PDF 는 `standards/2026/` 처럼 따로 둔다.
"""
from __future__ import annotations

import contextlib
import io
import json
import multiprocessing
import os
import re
import signal
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime
from pathlib import Path

from . import freshness, kasb, revisions, store
from .editions import PAST
from .index_state import NO_INDEX, index_ready
from .paths import HOME, STANDARDS_DIR
from .pdf import PARSED_DIR, find_targets, parse_pdf

DELAY = 1.0        # 한국회계기준원에 요청을 보내는 간격(초)
MAX_WORKERS = 6
# 문단을 나누는 규칙이 바뀌면 중간 파일과 색인 기록을 함께 구분한다.
PARSER_VERSION = 3
INDEXED_PATH = HOME / f"indexed-v{PARSER_VERSION}.json"
SKIPPED_PATH = HOME / "skipped.json"  # 글자를 읽을 수 없어 뺀 것 {기준서 id: PDF 이름}


# ── 받기 ──────────────────────────────────────────────────────────────────
def _fetch(session, entries: list[dict], base: Path, refs: dict[str, dict], name: str) -> list[str]:
    """빠졌거나 바뀐 PDF 를 받고 refs 에 적는다. 실패한 것의 설명을 돌려준다."""
    failures: list[str] = []
    for i, entry in enumerate(entries, 1):
        label = f"[받기 {name} {i}/{len(entries)}] {entry['title']}"
        if not entry["filename"]:
            print(f"{label}: 게시판에 PDF 가 없다")
            continue
        folder = base / entry["category"] / entry["number"]
        key = f"{entry['category']}:{entry['number']}"
        before = refs.get(key, entry)
        same_ref = (before["file_no"], before["file_seq"]) == (entry["file_no"], entry["file_seq"])
        try:
            if (folder / entry["filename"]).exists() and same_ref:
                print(f"{label}: 이미 있다")
            else:
                ref = kasb.FileRef(entry["file_no"], entry["file_seq"], entry["filename"], "pdf")
                kasb.replace_pdf(session, ref, entry["category"], folder)
                time.sleep(DELAY)
                print(f"{label}: 받았다")
            refs[key] = entry
        except Exception as e:
            print(f"{label}: 실패 ({e})")
            failures.append(f"{entry['title']}: {e}")
    return failures


def fetch_pdfs() -> tuple[list[dict], list[str]]:
    """지금 판과 지난 판의 PDF 를 받는다. (게시판의 지금 목록, 실패 설명)을 돌려준다.

    게시판을 다 읽지 못했으면 목록은 비어 있다. 어느 파일을 받았는지는 스냅샷에 적어,
    같은 이름으로 다시 올라온 것을 알아보는 데 쓴다.
    """
    entries, failures = revisions.fetch_current(revisions.DEFAULT_CATEGORIES)
    whole = not failures
    refs = dict(revisions.load_snapshot().get("entries", {}))
    if whole:  # 게시판에서 빠진 것은 잊는다
        refs = {k: v for k, v in refs.items() if k in {f"{e['category']}:{e['number']}" for e in entries}}
    session = kasb.build_session()
    try:
        failures += _fetch(session, entries, STANDARDS_DIR, refs, "지금 판")
    finally:
        revisions.save_snapshot(list(refs.values()))
    now = {e["filename"] for e in refs.values()}
    for year, past in PAST.items():
        changed = [e for e in past["entries"] if e["filename"] not in now]
        failures += _fetch(session, changed, STANDARDS_DIR / str(year), {}, f"{year}년판")
    return entries if whole else [], failures


# ── 읽기 ──────────────────────────────────────────────────────────────────
def _start_worker() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C 는 부모가 받아 정리한다

    def follow_parent() -> None:  # 부모가 강제로 끝나도 남지 않는다
        multiprocessing.parent_process().join()
        os._exit(1)

    threading.Thread(target=follow_parent, daemon=True).start()


def _read_one(std: str, pdf: Path, out: Path) -> int | None:
    """PDF 하나를 읽어 out 에 적고 문단 수를 돌려준다. 글자를 읽을 수 없으면 None."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        result = parse_pdf(pdf, std)
    if "pdfplumber 실패" in said.getvalue():
        raise ValueError("PDF 를 열 수 없다. 파일이 깨졌을 수 있다")
    # 스캔본은 쪽 번호만 글자로 남는다
    if len(re.findall(r"[가-힣]", "".join(p["body"] for p in result["paragraphs"]))) < 50:
        return None
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    return len(result["paragraphs"])


def _already_read(out: Path, pdf: Path) -> bool:
    return (out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime
            and json.loads(out.read_text(encoding="utf-8"))["source"] == pdf.name)


def _read_all(todo: list[tuple[str, Path]]) -> tuple[dict[str, str], list[str]]:
    """(글자를 읽을 수 없는 것 {id: PDF 이름}, 실패 설명)을 돌려준다."""
    unreadable: dict[str, str] = {}
    failures: list[str] = []
    if not todo:
        return unreadable, failures
    # 큰 것부터 나눠 줘야 끝에 하나만 남아 기다리는 일이 없다
    todo = sorted(todo, key=lambda t: -t[1].stat().st_size)
    workers = min(MAX_WORKERS, os.cpu_count() or 1, len(todo))
    pool = ProcessPoolExecutor(workers, initializer=_start_worker)
    try:
        jobs = {pool.submit(_read_one, std, pdf, _parsed(std, pdf)): (std, pdf) for std, pdf in todo}
        left, n = set(jobs), 0
        while left:
            # 기다리는 시간을 짧게 끊어야 Windows 에서 Ctrl+C 가 듣는다
            done, left = wait(left, timeout=1, return_when=FIRST_COMPLETED)
            for job in done:
                n += 1
                std, pdf = jobs[job]
                year = pdf.parents[2].name
                label = f"[읽기 {n}/{len(jobs)}] {std}" + (f" {year}년판" if year.isdigit() else "")
                try:
                    count = job.result()
                except Exception as e:
                    failures.append(f"{std}: {e}")
                    print(f"{label}: 실패 ({e})")
                    continue
                if count is None:
                    unreadable[std] = pdf.name
                print(f"{label}: " + ("글자를 읽을 수 없다" if count is None else f"문단 {count}개"))
    except BaseException:
        for child in multiprocessing.active_children():
            child.terminate()
        raise
    finally:
        pool.shutdown(cancel_futures=True)
    return unreadable, failures


# ── setup ─────────────────────────────────────────────────────────────────
def _parsed(std: str, pdf: Path) -> Path:
    """읽은 것을 적어 두는 자리. 지난 판은 standards/2026/kifrs/1116/ 에 있어 그해로 구분된다."""
    return PARSED_DIR / f"{std}.{pdf.parents[2].name}.v{PARSER_VERSION}.json"


def _plan(pdf_dir: Path | None) -> dict[int | None, dict[str, Path]]:
    """{판: {기준서 id: PDF}}. 지금 판은 None 이고, 바뀌지 않은 PDF 는 두 판이 함께 쓴다."""
    if pdf_dir:
        return {None: dict(find_targets(pdf_dir))}
    names = {e["filename"] for e in revisions.load_snapshot().get("entries", {}).values()}
    plan: dict[int | None, dict[str, Path]] = {
        None: {std: pdf for std, pdf in find_targets(STANDARDS_DIR) if pdf.name in names}}
    for year, past in PAST.items():
        names = {e["filename"] for e in past["entries"]}
        plan[year] = {std: pdf for std, pdf in [*plan[None].items(), *find_targets(STANDARDS_DIR / str(year))]
                      if pdf.name in names}
    return plan


def _waiting(targets: dict[str, Path], versions: dict[str, str], year: int | None) -> dict[str, Path]:
    """아직 이 판의 색인에 없는 것."""
    with store.edition(year):
        indexed = {s["standard"]: s for s in store.list_standards()} if index_ready() else {}
    return {
        std: pdf for std, pdf in targets.items()
        if not (std in indexed and versions.get(_key(std, year)) == indexed[std]["ingested_at"]
                and indexed[std]["source"] == pdf.name
                and datetime.fromisoformat(indexed[std]["ingested_at"]).timestamp() >= int(pdf.stat().st_mtime))
    }


def _key(std: str, year: int | None) -> str:
    return f"{year}/{std}" if year else std


def _insert(targets: dict[str, Path], versions: dict[str, str], year: int | None) -> None:
    with store.edition(year):
        store.init_db()
        for std, pdf in targets.items():
            store.upsert_from_json(_parsed(std, pdf), rebuild_fts=False)
        versions.update({_key(s["standard"], year): s["ingested_at"]
                         for s in store.list_standards() if s["standard"] in targets})


def setup(pdf_dir: Path | None = None) -> int:
    entries, failures = ([], []) if pdf_dir else fetch_pdfs()
    plan = _plan(pdf_dir and pdf_dir.expanduser().resolve())
    if not plan[None]:
        print(f"색인할 PDF 가 없습니다: {pdf_dir or STANDARDS_DIR}")
        if pdf_dir:
            print("폴더는 kifrs/1116/파일.pdf, gaap/제13장_리스/파일.pdf, special/5002/파일.pdf 처럼 놓여 있어야 합니다.")
        for f in failures:
            print(f"  {f}")
        return 1

    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    versions = json.loads(INDEXED_PATH.read_text(encoding="utf-8")) if INDEXED_PATH.exists() else {}
    waiting = {year: _waiting(targets, versions, year) for year, targets in plan.items()}
    pdfs = {pdf: std for targets in waiting.values() for std, pdf in targets.items()}
    unread = [(std, pdf) for pdf, std in pdfs.items() if not _already_read(_parsed(std, pdf), pdf)]
    if done := len({p for t in plan.values() for p in t.values()}) - len(pdfs):
        print(f"이미 색인한 PDF {done}개는 건너뛴다")
    if len(unread) < len(pdfs):
        print(f"앞서 읽어 둔 PDF {len(pdfs) - len(unread)}개는 다시 읽지 않는다")
    unreadable, read_failures = _read_all(unread)
    failures += read_failures

    ready = {year: {std: pdf for std, pdf in targets.items() if _already_read(_parsed(std, pdf), pdf)}
             for year, targets in waiting.items()}
    for year, targets in ready.items():
        if targets:
            print(f"{_name(year)} 색인에 넣는 중: 기준서 {len(targets)}개")
            _insert(targets, versions, year)
    tmp = INDEXED_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(versions, ensure_ascii=False), encoding="utf-8")
    tmp.replace(INDEXED_PATH)
    for path in {_parsed(std, pdf) for targets in ready.values() for std, pdf in targets.items()}:
        path.unlink()

    if entries and index_ready():
        for std in revisions.compare(entries, revisions.load_local())["db_unmatched"]:
            store.drop_standard(std)
            print(f"{std}: 지금 시행 중인 목록에 없어 색인에서 뺐다")
        freshness.save_status(
            revisions.compare(entries, revisions.load_local(), revisions.load_snapshot()), synced=True)

    print()
    listed: set[str] = set()
    for year in plan:
        with store.edition(year):
            total = store.list_standards() if index_ready() else []
        listed |= {s["standard"] for s in total}
        print(f"{_name(year)}: 기준서 {len(total)}개, 문단 {sum(s['total_paragraphs'] for s in total)}개")
    skipped = {k: v for k, v in {**_load_skipped(), **unreadable}.items() if k not in listed}
    SKIPPED_PATH.write_text(json.dumps(skipped, ensure_ascii=False, indent=1), encoding="utf-8")
    if unreadable:
        print(f"글자를 읽을 수 없어 뺀 PDF {len(unreadable)}개")
        for std, name in sorted(unreadable.items()):
            print(f"  {std}: {name}")
    if failures:
        print(f"실패 {len(failures)}건. `uvx kifrs-mcp setup` 을 다시 부르면 이것만 다시 합니다.")
        for f in failures:
            print(f"  {f}")
        return 1
    return 0


def _name(year: int | None) -> str:
    return f"{year}년판" if year else "지금 시행 중인 판"


def _load_skipped() -> dict[str, str]:
    return json.loads(SKIPPED_PATH.read_text(encoding="utf-8")) if SKIPPED_PATH.exists() else {}


# ── check ─────────────────────────────────────────────────────────────────
def check() -> int:
    if not index_ready():
        print(NO_INDEX)
        return 1
    report, errors = freshness.check()
    if not report:
        print("게시판을 읽지 못했습니다.")
        for e in errors:
            print(f"  {e}")
        return 1

    unreadable = set(_load_skipped().values())
    missing = [u for u in report["uncovered"] if u["kasb_filename"]]
    print(f"빠진 기준서 {len(missing)}개")
    for u in missing:
        why = " (글자를 읽을 수 없는 PDF 라 넣지 못한다)" if u["kasb_filename"] in unreadable else ""
        print(f"  {u['title']}{why}")
    no_pdf = [u["title"] for u in report["uncovered"] if not u["kasb_filename"]]
    if no_pdf:
        print(f"게시판에 PDF 가 없어 받을 수 없는 항목 {len(no_pdf)}개")
        for title in no_pdf:
            print(f"  {title}")

    reasons = {"filename_changed": "새 판이 올라왔다", "fileref_changed": "같은 이름으로 다시 올라왔다",
               "fetch_empty": "게시판에서 PDF 가 사라졌다"}
    print(f"바뀐 기준서 {len(report['drifts'])}개")
    for d in report["drifts"]:
        print(f"  {d['title']}: {reasons[d['kind']]}")
    gone = report["db_unmatched"]
    if gone:
        print(f"지금 시행 중인 목록에서 빠진 기준서 {len(gone)}개: {', '.join(gone)}")
    if report["drifts"] or gone or {u["kasb_filename"] for u in missing} - unreadable:
        print("`uvx kifrs-mcp setup` 을 다시 부르면 바뀐 것만 새로 받아 색인합니다.")
    if errors:
        print(f"확인하지 못한 것 {len(errors)}개")
        for e in errors:
            print(f"  {e}")
        return 1
    return 0
