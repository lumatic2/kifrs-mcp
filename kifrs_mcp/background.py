"""서버 안에서 setup 을 돌린다. 터미널을 쓰지 않는 앱에서도 기준서와 질의회신을 받을 수 있다.

서버의 stdout 은 MCP 가 쓰므로 setup 을 따로 띄우고, 찍는 글은 `setup.log` 에 받아 어디까지 왔는지 읽는다.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from .paths import HOME

LOG_PATH = HOME / "setup.log"

_child: subprocess.Popen | None = None


def start() -> None:
    """이 서버가 띄운 것이 아직 돌고 있으면 그대로 둔다."""
    global _child
    if _child and _child.poll() is None:
        return
    HOME.mkdir(parents=True, exist_ok=True)
    # 창을 띄우지 않고, 앱이 서버를 내려도 되도록 이어서 받게 떼어 놓는다. 함께 꺼지면 다음에 켤 때 남은 질의회신을 받는다
    apart = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with LOG_PATH.open("wb") as log:
        _child = subprocess.Popen([sys.executable, "-m", "kifrs_mcp.cli", "setup"], cwd=HOME,
                                  stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **apart)


def ended() -> int | None:
    """끝났으면 종료 코드(0 이면 다 받았다), 도는 중이면 None."""
    return _child.poll() if _child else None


def progress() -> str:
    """`받기 지금 판 12/105` 처럼 지금 하는 일."""
    steps = re.findall(r"^\[(.+?)\]", _log(), re.M)
    return steps[-1] if steps else "게시판의 목록을 읽는 중"


def on_replies() -> bool:
    """기준서는 끝나고 질의회신을 받는 중인지."""
    return progress().startswith("질의회신")


def summary() -> str:
    """첫 빈 줄 뒤에 적힌 결과. 거기까지 가지 못하고 멈췄으면 마지막 몇 줄이다."""
    _, done, results = _log().partition("\n\n")
    lines = [line for line in results.splitlines() if line and not line.startswith("[")] if done else _log().splitlines()
    return "\n".join(lines[-12:])


def _log() -> str:
    return LOG_PATH.read_text(encoding="utf-8", errors="replace").strip()
