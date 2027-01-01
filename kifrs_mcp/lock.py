"""같은 일을 두 곳에서 함께 하지 않게 하는 자물쇠."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from .paths import HOME


@contextmanager
def alone(job: str) -> Iterator[bool]:
    """다른 창이나 앱에서 같은 일을 하고 있으면 False 를 준다. 프로그램이 꺼지면 운영체제가 자물쇠를 푼다."""
    HOME.mkdir(parents=True, exist_ok=True)
    with (HOME / f"{job}.lock").open("ab") as f:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            free = True
        except OSError:
            free = False
        yield free
