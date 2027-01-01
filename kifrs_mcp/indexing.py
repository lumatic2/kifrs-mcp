"""setup 과 check.

setup 은 기준서 파일을 받은 뒤 하나씩 읽어 색인에 넣는다. 끊겨도 받아 둔 파일은 남아, 다음 setup 이
빠진 것만 받는다. 색인은 판마다 하나이고, 지난 판의 파일은 `standards/2026/` 처럼 따로 둔다.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from . import freshness, kasb, replies, revisions, store
from .editions import PAST
from .index_state import INDEXED_PATH, index_ready
from .paragraphs import find_targets, read
from .paths import STANDARDS_DIR

DELAY = 1.0  # 한국회계기준원에 요청을 보내는 간격(초)


# ── 받기 ──────────────────────────────────────────────────────────────────
def _fetch(session, entries: list[dict], base: Path, refs: dict[str, dict], name: str) -> list[str]:
    """빠졌거나 바뀐 파일을 받고 refs 에 적는다. 실패한 것의 설명을 돌려준다."""
    failures: list[str] = []
    for i, entry in enumerate(entries, 1):
        label = f"[받기 {name} {i}/{len(entries)}] {entry['title']}"
        if not entry["filename"]:
            print(f"{label}: 게시판에 한글 파일이 없다")
            continue
        folder = base / entry["category"] / entry["number"]
        key = f"{entry['category']}:{entry['number']}"
        before = refs.get(key, entry)
        same_ref = (before["file_no"], before["file_seq"]) == (entry["file_no"], entry["file_seq"])
        try:
            if (folder / entry["filename"]).exists() and same_ref:
                print(f"{label}: 이미 있다")
            else:
                ref = kasb.FileRef(entry["file_no"], entry["file_seq"], entry["filename"])
                kasb.replace_file(session, ref, entry["category"], folder)
                time.sleep(DELAY)
                print(f"{label}: 받았다")
            refs[key] = entry
        except Exception as e:
            print(f"{label}: 실패 ({e})")
            failures.append(f"{entry['title']}: {e}")
    return failures


def fetch_files() -> tuple[list[dict], list[str]]:
    """지금 판과 지난 판의 파일을 받는다. (게시판의 지금 목록, 실패 설명)을 돌려준다.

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


# ── 색인 ──────────────────────────────────────────────────────────────────
def _plan(folder: Path | None) -> dict[int | None, dict[str, Path]]:
    """{판: {기준서 id: 파일}}. 지금 판은 None 이고, 바뀌지 않은 파일은 두 판이 함께 쓴다."""
    if folder:
        return {None: dict(find_targets(folder))}
    names = {e["filename"] for e in revisions.load_snapshot().get("entries", {}).values()}
    plan: dict[int | None, dict[str, Path]] = {
        None: {std: path for std, path in find_targets(STANDARDS_DIR) if path.name in names}}
    for year, past in PAST.items():
        names = {e["filename"] for e in past["entries"]}
        plan[year] = {std: path for std, path in [*plan[None].items(), *find_targets(STANDARDS_DIR / str(year))]
                      if path.name in names}
    return plan


def _is_indexed(row: dict | None, version: str | None, path: Path) -> bool:
    """이 버전이 바로 이 파일을 읽어 넣은 것인지."""
    return (row is not None and row["ingested_at"] == version and row["source"] == path.name
            and datetime.fromisoformat(version).timestamp() >= int(path.stat().st_mtime))


def _index(targets: dict[str, Path], versions: dict[str, str], year: int | None) -> list[str]:
    """색인에 없거나 바뀐 것을 읽어 넣고 versions 에 적는다. 실패한 것의 설명을 돌려준다."""
    failures: list[str] = []
    with store.edition(year):
        store.init_db()
        rows = {s["standard"]: s for s in store.list_standards()}
        keys = {std: f"{year}/{std}" if year else std for std in targets}
        todo = [std for std in targets if not _is_indexed(rows.get(std), versions.get(keys[std]), targets[std])]
        if done := len(targets) - len(todo):
            print(f"{_name(year)}: 이미 색인한 {done}개는 건너뛴다")
        for n, std in enumerate(todo, 1):
            label = f"[색인 {_name(year)} {n}/{len(todo)}] {std}"
            try:
                result = read(targets[std], std)
                if not result["paragraphs"]:
                    raise ValueError("문단을 찾지 못했다")
            except Exception as e:
                print(f"{label}: 실패 ({e})")
                failures.append(f"{std}: {e}")
                continue
            versions[keys[std]] = store.upsert(result)
            print(f"{label}: 문단 {result['total_paragraphs']}개")
    return failures


def setup(folder: Path | None = None) -> int:
    entries, failures = ([], []) if folder else fetch_files()
    plan = _plan(folder and folder.expanduser().resolve())
    if not plan[None]:
        print(f"색인할 한글 파일이 없습니다: {folder or STANDARDS_DIR}")
        if folder:
            print("폴더는 kifrs/1116/파일.hwp, gaap/제13장_리스/파일.hwp, special/5002/파일.hwp 처럼 놓여 있어야 합니다. "
                  "0.4 부터는 PDF 를 읽지 않습니다.")
        for f in failures:
            print(f"  {f}")
        return 1

    versions = json.loads(INDEXED_PATH.read_text(encoding="utf-8")) if INDEXED_PATH.exists() else {}
    for year, targets in plan.items():
        failures += _index(targets, versions, year)
    tmp = INDEXED_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(versions, ensure_ascii=False), encoding="utf-8")
    tmp.replace(INDEXED_PATH)

    if entries:
        for std in revisions.compare(entries, revisions.load_local())["db_unmatched"]:
            store.drop_standard(std)
            print(f"{std}: 지금 시행 중인 목록에 없어 색인에서 뺐다")
        freshness.save_status(
            revisions.compare(entries, revisions.load_local(), revisions.load_snapshot()), synced=True)

    print()
    for year in plan:
        with store.edition(year):
            total = store.list_standards()
        print(f"{_name(year)}: 기준서 {len(total)}개, 문단 {sum(s['total_paragraphs'] for s in total)}개")
    old = [p for p in STANDARDS_DIR.rglob("*") if p.name.lower().endswith((".pdf", "(pdf).zip"))]
    if old:
        print(f"0.3 까지 받아 둔 PDF {len(old)}개({sum(p.stat().st_size for p in old) // 1_000_000}MB)는 "
              f"이제 쓰지 않으니 지워도 됩니다: {STANDARDS_DIR}")
    if failures:
        print(f"실패 {len(failures)}건. `uvx kifrs-mcp setup` 을 다시 부르면 이것만 다시 합니다.")
        for f in failures:
            print(f"  {f}")
        return 1
    return 0


def setup_replies() -> int:
    print("[질의회신 받기] 기준서는 이제 쓸 수 있습니다. 질의회신은 처음에 30분쯤 걸리고, 멈춰도 다음에 이어서 받습니다.")
    try:
        failures = replies.sync()
    except Exception as e:
        failures = [f"게시판의 목록을 읽지 못했다: {e}"]
    status = replies.status()
    print(f"\n질의회신: {status.get('total', 0) - status.get('missing', 0)}건")
    if failures:
        print(f"실패 {len(failures)}건. `uvx kifrs-mcp setup` 을 다시 부르면 이것만 다시 합니다.")
        for f in failures[:10]:
            print(f"  {f}")
    return 1 if failures else 0


def _name(year: int | None) -> str:
    return f"{year}년판" if year else "지금 시행 중인 판"


# ── check ─────────────────────────────────────────────────────────────────
def check() -> int:
    if not index_ready():
        print("아직 색인이 없습니다. `uvx kifrs-mcp setup` 을 먼저 부르세요.")
        return 1
    if not INDEXED_PATH.exists():
        print("색인을 만들다 멈췄거나 옛 버전이 만든 것입니다. `uvx kifrs-mcp setup` 을 다시 부르세요.")
        return 1
    report, errors = freshness.check()
    if not report:
        print("게시판을 읽지 못했습니다.")
        for e in errors:
            print(f"  {e}")
        return 1

    missing = [u["title"] for u in report["uncovered"] if u["kasb_filename"]]
    print(f"빠진 기준서 {len(missing)}개")
    for title in missing:
        print(f"  {title}")
    no_file = [u["title"] for u in report["uncovered"] if not u["kasb_filename"]]
    if no_file:
        print(f"게시판에 한글 파일이 없어 받을 수 없는 항목 {len(no_file)}개")
        for title in no_file:
            print(f"  {title}")

    reasons = {"filename_changed": "새 판이 올라왔다", "fileref_changed": "같은 이름으로 다시 올라왔다",
               "fetch_empty": "게시판에서 한글 파일이 사라졌다"}
    print(f"바뀐 기준서 {len(report['drifts'])}개")
    for d in report["drifts"]:
        print(f"  {d['title']}: {reasons[d['kind']]}")
    gone = report["db_unmatched"]
    if gone:
        print(f"지금 시행 중인 목록에서 빠진 기준서 {len(gone)}개: {', '.join(gone)}")
    if report["drifts"] or gone or missing:
        print("`uvx kifrs-mcp setup` 을 다시 부르면 바뀐 것만 새로 받아 색인합니다.")
    status = replies.status()
    print(f"질의회신 {status['total']}건, 아직 받지 않은 것 {status['missing']}건" if status else "질의회신은 아직 받지 않았습니다. `uvx kifrs-mcp setup` 을 부르면 받습니다.")
    if errors:
        print(f"확인하지 못한 것 {len(errors)}개")
        for e in errors:
            print(f"  {e}")
        return 1
    return 0
