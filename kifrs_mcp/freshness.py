"""색인이 게시판의 지금 판과 같은지 스스로 보고, 답마다 어느 날의 판인지 붙인다. 새로 나온 질의회신은 바로 받는다."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta

from . import replies, revisions
from .editions import PAST
from .index_state import INDEXED_PATH
from .paths import DRIFT_DIR

STATUS_PATH = DRIFT_DIR / "status.json"
EVERY = timedelta(days=1)
RETRY = timedelta(hours=1)  # 게시판을 읽지 못했을 때
OUTDATED = "게시판의 지금 판과 다르다. setup 을 부르거나 터미널에서 `uvx kifrs-mcp setup` 을 실행하면 바뀐 것만 새로 받는다."
REREAD = ("색인이 아직 다 되지 않았거나 옛 버전이 만든 것이라 빠지거나 잘못 나뉜 글이 있다. "
          "setup 을 부르거나 터미널에서 `uvx kifrs-mcp setup` 을 실행한다.")

_tried: datetime | None = None


def load_status() -> dict:
    """{checked_at, synced_on, as_of: {id: 게시판에서 같은 판을 본 날}, outdated: [id]}"""
    return json.loads(STATUS_PATH.read_text(encoding="utf-8")) if STATUS_PATH.exists() else {}


def save_status(report: dict, *, synced: bool = False) -> None:
    """게시판을 모두 읽어 견준 결과를 적어 둔다. synced 는 색인을 게시판에 막 맞췄다는 뜻이다."""
    status, today = load_status(), report["checked_at"][:10]
    status["checked_at"] = report["checked_at"]
    if synced:
        status["synced_on"] = today
    status["as_of"] = {**status.get("as_of", {}), **dict.fromkeys(report["same"], today)}
    status["outdated"] = [d["standard_id"] for d in report["drifts"]] + report["db_unmatched"]
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_PATH.with_suffix(f".{os.getpid()}.tmp")  # 서버가 여럿 떠 있어도 반만 적힌 것을 읽지 않는다
    tmp.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATUS_PATH)


def check() -> tuple[dict | None, list[str]]:
    """게시판을 읽어 색인과 견준다. (리포트, 읽지 못한 것)을 돌려준다."""
    entries, errors = revisions.fetch_current(revisions.DEFAULT_CATEGORIES)
    if not entries:
        return None, errors
    report = revisions.compare(entries, revisions.load_local(), revisions.load_snapshot())
    if not errors:
        save_status(report)
    return report, errors


def _catch_up(due: bool) -> None:
    for job in (*([check] if due else []), *([lambda: replies.sync(say=lambda _: None)] if replies.status() else [])):
        try:
            job()
        except Exception:
            pass  # 인터넷이 없어도 색인은 그대로 쓴다


def watch(status: dict) -> None:
    """마지막으로 본 지 하루가 지났으면 뒤에서 게시판을 본다. 받다 멈춘 질의회신도 이어서 받는다. 답은 기다리지 않는다."""
    global _tried
    now = datetime.now()
    seen = status.get("checked_at")
    due = not seen or now - datetime.fromisoformat(seen) >= EVERY
    if not (due or replies.status().get("missing")) or (_tried and now - _tried < RETRY):
        return
    _tried = now
    threading.Thread(target=_catch_up, args=(due,), daemon=True).start()


def label(found, year: int | None, status: dict):
    """찾은 문단마다 어느 날의 판인지, 새 판이 나왔거나 색인이 옛 버전의 것인지를 붙인다."""
    reread = not INDEXED_PATH.exists()
    for row in found if isinstance(found, list) else [found] if found else []:
        if day := PAST[year]["as_of"] if year else status.get("as_of", {}).get(row["standard"]):
            row["as_of"] = day
        if reread:
            row["outdated"] = REREAD
        elif not year and row["standard"] in status.get("outdated", []):
            row["outdated"] = OUTDATED
    return found
