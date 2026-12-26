"""자료(PDF, 색인)를 두는 자리.

이 레포(`kifrs`)는 `<레포>/data`, 설치판(`kifrs_mcp`)은 `~/.kifrs-mcp` 를 쓴다.
환경변수 `KIFRS_HOME` 이 있으면 둘 다 그곳을 쓴다.
"""
from __future__ import annotations

import os
from pathlib import Path

IN_REPO = __package__ == "kifrs"
ROOT = Path(__file__).resolve().parent.parent

if os.environ.get("KIFRS_HOME"):
    HOME = Path(os.environ["KIFRS_HOME"]).expanduser().resolve()
elif IN_REPO:
    HOME = ROOT / "data"
else:
    HOME = Path.home() / ".kifrs-mcp"

DB_PATH = HOME / "kifrs.db"
STANDARDS_DIR = HOME / "standards"
DRIFT_DIR = HOME / "drift"
