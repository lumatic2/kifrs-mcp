"""kifrs-mcp 명령. 인자 없이 부르면 stdio MCP 서버가 뜬다."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .index_state import index_ready


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        from . import freshness
        from .server import mcp
        if index_ready():
            freshness.watch(freshness.load_status())
        mcp.run(show_banner=False)
        return 0

    # 출력을 파일이나 파이프로 넘겨도 한글이 깨지지 않고 한 줄씩 나오게 한다
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(
        prog="kifrs-mcp",
        description="K-IFRS 기준서와 질의회신을 찾아 읽는 MCP 서버. 인자 없이 부르면 서버가 뜬다.",
        epilog="본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True, metavar="{setup,check}")
    p = sub.add_parser("setup", help="기준서와 질의회신을 받아 색인한다. 끊겨도 다시 부르면 이어서 한다")
    p.add_argument("--dir", type=Path, metavar="폴더", help="받지 않고 이 폴더의 한글 파일로 기준서만 색인한다")
    sub.add_parser("check", help="빠진 기준서와 바뀐 기준서를 알려 준다")
    args = ap.parse_args(argv)

    from . import indexing
    from .lock import alone
    try:
        if args.command == "check":
            return indexing.check()
        with alone("setup") as free:
            if not free:
                print("다른 창이나 앱에서 이미 받고 있습니다. 끝난 뒤에 다시 부르세요.")
                return 1
            code = indexing.setup(args.dir)
        if not args.dir and index_ready():
            code |= indexing.setup_replies()
        return code
    except KeyboardInterrupt:
        print("\n멈췄습니다. 같은 명령을 다시 부르면 이어서 합니다.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
