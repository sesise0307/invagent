"""공시 원문 받기 — 접수번호 하나의 OpenDART 원문을 텍스트 파일로 저장한다.

MCP 도구가 주지 않는 본문(정기보고서 주석 등)을 읽을 때 쓴다. 원문은 수십만 자라 전문은 파일로만
남기고, 출력은 저장 경로·줄 수와 `--find`로 고른 줄뿐이다. 수집은 `invagent.datafeed.opendart`가 한다.

    uv run python .agents/skills/opendart/scripts/fetch_document.py <접수번호> [--find 키워드 ...] [--context N]

종료 코드: 0 성공 · 1 수집 실패(사유는 stderr).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from invagent.datafeed import opendart
from invagent.datafeed.env import output_dir

OUT_SUBDIR = ".dart"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rcept_no", help="접수번호 14자리")
    parser.add_argument("--out-dir", type=Path, help="저장 폴더 (기본 output/.dart)")
    parser.add_argument(
        "--find", action="append", default=[], help="이 문자열이 든 줄을 줄번호와 함께 출력 (반복 가능)"
    )
    parser.add_argument("--context", type=int, default=0, help="매칭 줄 앞뒤로 함께 보일 줄 수")
    args = parser.parse_args(argv)

    text, err = opendart.fetch_document(args.rcept_no)
    if err:
        print(f"[실패] {args.rcept_no}: {err}", file=sys.stderr)
        return 1
    out_dir = args.out_dir or output_dir() / OUT_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{args.rcept_no}.txt"
    path.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    print(f"저장: {path} · {len(lines)}줄")
    for number in matching_lines(lines, args.find, args.context):
        print(f"{number}: {lines[number - 1]}")
    return 0


def matching_lines(lines: list[str], needles: list[str], context: int) -> list[int]:
    """`needles` 중 하나가 든 줄과 앞뒤 `context`줄의 1부터 센 줄번호."""
    picked: set[int] = set()
    for index, line in enumerate(lines):
        if any(needle in line for needle in needles):
            picked.update(range(max(0, index - context), min(len(lines), index + context + 1)))
    return [index + 1 for index in sorted(picked)]


if __name__ == "__main__":
    sys.exit(main())
