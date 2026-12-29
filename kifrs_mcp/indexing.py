"""setup 과 check.

setup 은 세 단계다. PDF 를 받고, 여러 프로세스로 읽어 `standards/parsed/` 에 하나씩 적어 두고,
다 읽은 뒤 색인에 넣는다. 읽는 도중에 끊기면 색인은 손대지 않은 채로 남고, 다음 setup 이
적어 둔 것부터 이어서 한다.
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

from . import kasb, revisions, store
from .index_state import NO_INDEX, index_ready
from .paths import HOME, STANDARDS_DIR
from .pdf import PARSED_DIR, find_targets, parse_pdf

DELAY = 1.0        # 한국회계기준원에 요청을 보내는 간격(초)
MAX_WORKERS = 6
# 문단을 나누는 규칙이 바뀌면 중간 파일과 색인 기록을 함께 구분한다.
PARSER_VERSION = 2
INDEXED_PATH = HOME / f"indexed-v{PARSER_VERSION}.json"
SKIPPED_PATH = HOME / "skipped.json"  # 글자를 읽을 수 없어 뺀 것 {기준서 id: PDF 이름}


# ── 받기 ──────────────────────────────────────────────────────────────────
def _save_pdf(session, ref: kasb.FileRef, folder: Path, name: str, referer: str) -> None:
    """임시 자리에 받아 PDF 인지 본 뒤 옮긴다. 있던 판은 archive/ 로 보낸다."""
    incoming = STANDARDS_DIR / ".incoming"
    if incoming.exists():  # 앞서 끊긴 조각
        for old in incoming.iterdir():
            old.unlink()
    got = kasb.download_file(session, ref, incoming, referer=referer)
    with got.open("rb") as f:
        if b"%PDF" not in f.read(1024):
            raise ValueError("받은 파일이 PDF 가 아니다")
    folder.mkdir(parents=True, exist_ok=True)
    kasb.archive_pdfs(folder)
    got.replace(folder / name)


def fetch_pdfs() -> list[str]:
    """빠졌거나 바뀐 기준서의 PDF 를 받는다. 실패한 것의 설명을 돌려준다."""
    failures: list[str] = []
    # 어느 파일을 받았는지 적어 둔다. 같은 이름으로 다시 올라온 것을 알아보는 데 쓴다
    refs = dict(revisions.load_snapshot().get("entries", {}))
    session = kasb.build_session()
    try:
        for category in revisions.DEFAULT_CATEGORIES:
            try:
                standards = kasb.fetch_list(session, category)
            except Exception as e:
                failures.append(f"{category} 목록: {e}")
                continue
            finally:
                time.sleep(DELAY)
            if not standards:
                failures.append(f"{category} 목록: 0건")
            for i, std in enumerate(standards, 1):
                label = f"[받기 {category} {i}/{len(standards)}] {std.title}"
                try:
                    pdfs = [r for r in kasb.fetch_detail_files(session, std, category) if r.ext == "pdf"]
                    time.sleep(DELAY)
                    if not pdfs:
                        print(f"{label}: 게시판에 PDF 가 없다")
                        continue
                    ref = pdfs[0]  # 맨 앞이 지금 시행 중인 판
                    name = kasb.safe_filename(ref.filename)
                    folder = STANDARDS_DIR / category / std.number
                    key = f"{category}:{std.number}"
                    before = refs.get(key, {})
                    same_ref = not before or (before["file_no"], before["file_seq"]) == (ref.file_no, ref.file_seq)
                    if (folder / name).exists() and same_ref:
                        print(f"{label}: 이미 있다")
                    else:
                        _save_pdf(session, ref, folder, name, kasb.CATEGORIES[category]["view"])
                        time.sleep(DELAY)
                        print(f"{label}: 받았다")
                    refs[key] = {"category": category, "number": std.number, "seq": std.seq, "title": std.title,
                                 "filename": name, "file_no": ref.file_no, "file_seq": ref.file_seq}
                except Exception as e:
                    print(f"{label}: 실패 ({e})")
                    failures.append(f"{std.title}: {e}")
    finally:
        revisions.save_snapshot(list(refs.values()))
    return failures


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
        jobs = {pool.submit(_read_one, std, pdf, _parsed(std)): (std, pdf) for std, pdf in todo}
        left, n = set(jobs), 0
        while left:
            # 기다리는 시간을 짧게 끊어야 Windows 에서 Ctrl+C 가 듣는다
            done, left = wait(left, timeout=1, return_when=FIRST_COMPLETED)
            for job in done:
                n += 1
                std, pdf = jobs[job]
                try:
                    count = job.result()
                except Exception as e:
                    failures.append(f"{std}: {e}")
                    print(f"[읽기 {n}/{len(jobs)}] {std}: 실패 ({e})")
                    continue
                if count is None:
                    unreadable[std] = pdf.name
                print(f"[읽기 {n}/{len(jobs)}] {std}: "
                      + ("글자를 읽을 수 없다" if count is None else f"문단 {count}개"))
    except BaseException:
        for child in multiprocessing.active_children():
            child.terminate()
        raise
    finally:
        pool.shutdown(cancel_futures=True)
    return unreadable, failures


# ── setup ─────────────────────────────────────────────────────────────────
def _parsed(std: str) -> Path:
    return PARSED_DIR / f"{std}.v{PARSER_VERSION}.json"


def _indexed_since(std: dict, pdf: Path) -> bool:
    return (std["source"] == pdf.name
            and datetime.fromisoformat(std["ingested_at"]).timestamp() >= int(pdf.stat().st_mtime))


def setup(pdf_dir: Path | None = None) -> int:
    failures = [] if pdf_dir else fetch_pdfs()
    source = pdf_dir.expanduser().resolve() if pdf_dir else STANDARDS_DIR
    targets = sorted(find_targets(source))
    if not targets:
        print(f"색인할 PDF 가 없습니다: {source}")
        if pdf_dir:
            print("폴더는 kifrs/1116/파일.pdf, gaap/제13장_리스/파일.pdf, special/5002/파일.pdf 처럼 놓여 있어야 합니다.")
        for f in failures:
            print(f"  {f}")
        return 1

    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    indexed = {s["standard"]: s for s in store.list_standards()} if index_ready() else {}
    versions = json.loads(INDEXED_PATH.read_text(encoding="utf-8")) if INDEXED_PATH.exists() else {}
    waiting = [(std, pdf) for std, pdf in targets
               if not (std in indexed and versions.get(std) == indexed[std]["ingested_at"]
                       and _indexed_since(indexed[std], pdf))]
    unread = [(std, pdf) for std, pdf in waiting if not _already_read(_parsed(std), pdf)]
    if len(waiting) < len(targets):
        print(f"이미 색인한 기준서 {len(targets) - len(waiting)}개는 건너뛴다")
    if len(unread) < len(waiting):
        print(f"앞서 읽어 둔 기준서 {len(waiting) - len(unread)}개는 다시 읽지 않는다")
    unreadable, read_failures = _read_all(unread)
    failures += read_failures

    ready = [(std, pdf) for std, pdf in waiting if _already_read(_parsed(std), pdf)]
    if ready:
        print(f"색인에 넣는 중: 기준서 {len(ready)}개")
        store.init_db()
        for std, _ in ready:
            store.upsert_from_json(_parsed(std), rebuild_fts=False)
            _parsed(std).unlink()

    total = store.list_standards() if index_ready() else []
    if ready:
        updated = {std for std, _ in ready}
        versions.update({s["standard"]: s["ingested_at"] for s in total if s["standard"] in updated})
        tmp = INDEXED_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(versions, ensure_ascii=False), encoding="utf-8")
        tmp.replace(INDEXED_PATH)
    skipped = {**_load_skipped(), **unreadable}
    skipped = {k: v for k, v in skipped.items() if k not in {s["standard"] for s in total}}
    SKIPPED_PATH.write_text(json.dumps(skipped, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n색인한 기준서 {len(total)}개, 문단 {sum(s['total_paragraphs'] for s in total)}개 ({store.DB_PATH})")
    if unreadable:
        print(f"글자를 읽을 수 없어 뺀 PDF {len(unreadable)}개")
        for std, name in sorted(unreadable.items()):
            print(f"  {std}: {name}")
    if failures:
        print(f"실패 {len(failures)}건. `kifrs-mcp setup` 을 다시 부르면 이것만 다시 합니다.")
        for f in failures:
            print(f"  {f}")
        return 1
    return 0


def _load_skipped() -> dict[str, str]:
    return json.loads(SKIPPED_PATH.read_text(encoding="utf-8")) if SKIPPED_PATH.exists() else {}


# ── check ─────────────────────────────────────────────────────────────────
def check() -> int:
    if not index_ready():
        print(NO_INDEX)
        return 1
    entries: list[dict] = []
    errors: list[str] = []
    for category in revisions.DEFAULT_CATEGORIES:
        print(f"한국회계기준원 게시판과 견주는 중: {category}")
        got, failed = revisions.fetch_current([category], delay=DELAY)
        entries += got
        errors += failed
    if not entries:
        print("게시판을 읽지 못했습니다.")
        for e in errors:
            print(f"  {e}")
        return 1

    report = revisions.compare(entries, revisions.load_local(), revisions.load_snapshot())
    unreadable = set(_load_skipped().values())
    missing = [u for u in report["uncovered"] if u["kasb_filename"]]
    print(f"\n빠진 기준서 {len(missing)}개")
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
    if report["drifts"]:
        print("`kifrs-mcp setup` 을 다시 부르면 바뀐 것만 새로 받아 색인합니다.")
    if errors:
        print(f"확인하지 못한 것 {len(errors)}개")
        for e in errors:
            print(f"  {e}")
        return 1
    return 0
