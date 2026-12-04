"""보유 트리거 파일의 평단 축 표를 포트폴리오 스냅샷으로 다시 쓴다.

`output/watchlist/보유_트리거.md`의 종목 절마다 `<!-- holding-sync name="<시트 종목명>" -->` …
`<!-- /holding-sync -->` 표식 사이에 표 하나를 둔다. 이 스크립트는 그 표만 스냅샷의 수량·평단으로
다시 계산해 쓰고, 표식 밖의 문장은 건드리지 않는다. 추가 매수로 평단이 바뀐 날 매도선을 손으로
옮겨 적다가 같은 절의 다른 자리에 옛 평단이 남던 문제(2026-12-04 심텍)를 막는다.

사용:
    uv run python .agents/skills/daily-digest/scripts/sync_holding_triggers.py \
        output/portfolio/<yyyy>/<mm>/<날짜>.md [--triggers output/watchlist/보유_트리거.md] [--dry-run]

기준일은 스냅샷 제목의 날짜다. 경고(표식 밖 옛 평단 · 표식 없는 보유 종목 · 보유 안 한 표식)는
stdout에 한 줄씩 찍고 종료 코드 0. 스냅샷·트리거 파일을 못 읽으면 1.

네트워크 접근 없음. 의존성: `invagent.datafeed.snapshot`(프로젝트 환경).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from invagent.datafeed.snapshot import holding_name, parse_holdings, to_float

# 「매매 규칙 6」 평단 대비 축소·전량 선과 축소 비율.
STOP_TIERS = ((-8.0, 0.30), (-12.0, 0.30), (-15.0, None))  # None = 잔여 전량
# 「매매 규칙 10」 쿠션 선과 +24% 달성 뒤 하한.
CUSHION_PCTS = (24.0, 30.0)
CUSHION_FLOOR_PCT = 5.0

# 「지수 ETF 규칙 1·4」 — 섹터 `지수`이고 레버리지·인버스가 아닌 ETF는 평단 손절·쿠션 대신
# 평단 +8% 뒤 고점 -3% 추세 매도다. 판정은 `extract_portfolio.py`와 같은 기준(섹터가 정본, 이름으로 한 번 더 거름).
INDEX_ETF_SECTOR = "지수"
LEVERAGED_ETF_RE = re.compile(r"레버리지|인버스|2X", re.IGNORECASE)
INDEX_ETF_TREND_GAIN_PCT = 8.0
INDEX_HEADER = "| 수량 | 평단 | 「지수 ETF 규칙 4」 감시 시작 (+8%) | 기준일 |"
INDEX_ALIGN = "|---:|---:|---:|---|"

STOCK_HEADER = (
    "| 수량 | 평단 | -8% (30%) | -12% (30%) | -15% (잔여) | +24% (10%↑) | +30% (10%↑) "
    "| +24% 뒤 하한 (+5%) | 기준일 |"
)
STOCK_ALIGN = "|---:|---:|---:|---:|---:|---:|---:|---:|---|"

_BLOCK_RE = re.compile(
    r'<!-- holding-sync name="(?P<name>[^"]+)" -->\n(?P<body>.*?)<!-- /holding-sync -->',
    re.DOTALL,
)


def _won(value: float) -> int:
    """원 단위 반올림(0.5는 올림). 파이썬 `round`의 짝수 반올림을 쓰지 않는다."""
    return int(value + 0.5)


def _fmt(value: int) -> str:
    return f"{value:,}원"


# 표 데이터 행에서 「매매 규칙 7」 하향 금지가 걸리는 칸(-8 · -12 · -15%). +24% 뒤 +5% 하한은
# 「매매 규칙 10」이 평단으로 정의하므로 평단을 따라 움직인다(2026-12-04 사용자 결정 — 스냅샷 「룰 자동
# 판정」과 같은 숫자를 내고, 시트 평단 흔들림에 따른 수십 원 차이는 감수한다).
STOP_COLUMNS = (2, 3, 4)
_NUMBER_RE = re.compile(r"[\d,]+")


def _old_average(body: str) -> str | None:
    """기존 표 데이터 행의 평단 칸 숫자(쉼표 포함, 예: `108,857`)."""
    rows = [line for line in body.split("\n") if line.startswith("|")]
    if len(rows) < 3:
        return None
    cells = [c.strip() for c in rows[2].strip().strip("|").split("|")]
    m = _NUMBER_RE.search(cells[1]) if len(cells) > 1 else None
    return m.group() if m else None


def _stale_mentions(text: str, name: str, old_average: str) -> list[int]:
    """`name` 블록이 든 절(앞뒤 `## ` 사이)에서 표식 밖에 `old_average`가 나오는 줄 번호(1부터)."""
    lines = text.split("\n")
    marker = f'<!-- holding-sync name="{name}" -->'
    start = lines.index(marker)
    end = start + next(i for i, l in enumerate(lines[start:]) if l == "<!-- /holding-sync -->")
    top = max((i for i in range(start) if lines[i].startswith("## ")), default=0)
    bottom = next((i for i in range(end + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    pattern = re.compile(rf"(?<![\d,]){re.escape(old_average)}(?![\d,])")
    return [i + 1 for i in range(top, bottom)
            if not start <= i <= end and pattern.search(lines[i])]


def _old_lines(body: str) -> dict[int, int]:
    """기존 표 데이터 행에서 매도선 칸의 가격. 표가 없거나 칸이 비면 그 칸은 빠진다."""
    rows = [line for line in body.split("\n") if line.startswith("|")]
    if len(rows) < 3:
        return {}
    cells = [c.strip() for c in rows[2].strip().strip("|").split("|")]
    out: dict[int, int] = {}
    for col in STOP_COLUMNS:
        if col < len(cells) and (m := _NUMBER_RE.search(cells[col])):
            out[col] = int(m.group().replace(",", ""))
    return out


def _stock_table(quantity: int, average: float, asof: str, old: dict[int, int]) -> str:
    cells = [f"{quantity:,}주", _fmt(_won(average))]
    remaining = quantity
    for col, (pct, ratio) in zip(STOP_COLUMNS, STOP_TIERS):
        price = max(_won(average * (1 + pct / 100)), old.get(col, 0))
        shares = int(quantity * ratio) if ratio is not None else remaining
        remaining -= shares
        cells.append(f"{_fmt(price)} · {shares:,}주")
    cells += [_fmt(_won(average * (1 + p / 100))) for p in CUSHION_PCTS]
    cells.append(_fmt(_won(average * (1 + CUSHION_FLOOR_PCT / 100))))
    cells.append(asof)
    return "\n".join([STOCK_HEADER, STOCK_ALIGN, "| " + " | ".join(cells) + " |"]) + "\n"


def _is_index_etf(name: str, row: dict) -> bool:
    return row.get("섹터") == INDEX_ETF_SECTOR and not LEVERAGED_ETF_RE.search(name)


def _index_table(quantity: int, average: float, asof: str) -> str:
    cells = [f"{quantity:,}주", _fmt(_won(average)),
             _fmt(_won(average * (1 + INDEX_ETF_TREND_GAIN_PCT / 100))), asof]
    return "\n".join([INDEX_HEADER, INDEX_ALIGN, "| " + " | ".join(cells) + " |"]) + "\n"


def sync(triggers: str, snapshot: str, asof: str) -> tuple[str, list[str]]:
    """표식 블록을 스냅샷 수량·평단으로 다시 쓴 텍스트와 경고 목록."""
    holdings = {holding_name(r): r for r in parse_holdings(snapshot)}
    warnings: list[str] = []
    changed: dict[str, str] = {}  # 평단이 바뀐 종목 → 옛 평단 숫자

    def replace(match: re.Match) -> str:
        name = match.group("name")
        if name not in holdings:
            warnings.append(f"{name}: 스냅샷에 보유가 없다 — 표식 절 정리 필요")
            return match.group(0)
        row = holdings[name]
        quantity = int(to_float(row.get("보유")) or 0)
        average = to_float(row.get("평단")) or 0.0
        old_average = _old_average(match.group("body"))
        if old_average and int(old_average.replace(",", "")) != _won(average):
            changed[name] = old_average
        if _is_index_etf(name, row):
            body = _index_table(quantity, average, asof)
        else:
            body = _stock_table(quantity, average, asof, _old_lines(match.group("body")))
        return f'<!-- holding-sync name="{name}" -->\n{body}<!-- /holding-sync -->'

    text = _BLOCK_RE.sub(replace, triggers)
    blocked = {m.group("name") for m in _BLOCK_RE.finditer(triggers)}
    for name in holdings:
        if name not in blocked:
            warnings.append(f"{name}: 표식 블록이 없다 — 평단 축 선이 자동 갱신되지 않는다")
    for name, old_average in changed.items():
        if rows := _stale_mentions(text, name, old_average):
            warnings.append(f"{name}: 옛 평단 {old_average}원이 표식 밖에 남아 있다 — "
                            + ", ".join(map(str, rows)) + "행")
    return text, warnings


DEFAULT_TRIGGERS = Path("output/watchlist/보유_트리거.md")
_TITLE_DATE_RE = re.compile(r"^# 포트폴리오 스냅샷 — (\d{4}-\d{2}-\d{2})", re.MULTILINE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="보유 트리거 파일의 평단 축 표를 스냅샷으로 다시 쓴다")
    parser.add_argument("snapshot", type=Path, help="포트폴리오 스냅샷 .md")
    parser.add_argument("--triggers", type=Path, default=DEFAULT_TRIGGERS, help="보유 트리거 파일")
    parser.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않고 경고만 찍는다")
    args = parser.parse_args(argv)

    try:
        snapshot = args.snapshot.read_text(encoding="utf-8")
        triggers = args.triggers.read_text(encoding="utf-8")
        date = _TITLE_DATE_RE.search(snapshot)
        if not date:
            raise ValueError("스냅샷 제목에서 날짜를 찾지 못했다")
        text, warnings = sync(triggers, snapshot, date.group(1))
    except (OSError, ValueError) as exc:
        print(f"[실패] {exc}", file=sys.stderr)
        return 1

    if not args.dry_run and text != triggers:
        args.triggers.write_text(text, encoding="utf-8")
    for warning in warnings:
        print(f"⚠️ {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
