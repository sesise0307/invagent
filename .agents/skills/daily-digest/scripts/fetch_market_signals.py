#!/usr/bin/env python3
"""StockEasy 시장 신호 수집기.

stockeasy.intellio.kr의 `/stockdata/api/v1/market/*` JSON API에서 시장 데이터를
직접 받아 요약 출력한다.

2026-08-14 이전에는 페이지 HTML의 SSR RSC payload를 파싱했으나, 사이트가
클라이언트 렌더링으로 전환하면서 payload가 사라져 수집이 실패했다. 지금은
페이지가 실제로 호출하는 API를 같은 방식으로 호출한다.

의존성: stdlib + 저장소 패키지(`invagent.datafeed`). 네트워크는 전부 `datafeed.http`를 거친다.
실패 시 stderr에 에러 출력 후 exit 1 — 호출측(스킬)은 실패해도 브리핑을 계속 진행한다.
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from pathlib import Path

from invagent.datafeed import cache as http_cache, naver, stockeasy

# 엔드포인트는 수집 계층이 소유한다. 이 이름들은 이 모듈의 출력·테스트가 쓰는 재노출이다.
PAGE_URL = stockeasy.MARKET_PAGE_URL
API_BASE = stockeasy.MARKET_API_BASE
ENDPOINTS = stockeasy.MARKET_ENDPOINTS
TIMEOUT = stockeasy.TIMEOUT

# --- 「레버리지 규칙 3(변동성 레버리지 청산)」 판정 상수 -------------------------
# 룰 원문: "지수가 ±5% 이상 변동하는 날이 최근 10거래일 이내에 3일 이상 나타나면 레버리지
# 투자는 모두 정리하고 신규로 진입하지도 않는다. (음의 복리 효과 방지) 상승 방향으로 일관적인
# 변동은 예외로 한다."
# 아래는 룰이 수치로 정하지 않은 부분에 대한 이 스킬의 운영 선택이다 (SKILL.md와 함께 고친다).
VOLATILE_DAY_PCT = 5.0        # 전일 종가 대비 종가 등락률. 장중 고저 폭은 쓰지 않는다
VOLATILE_WINDOW_DAYS = 10     # 거래일 기준. 휴장일은 행 자체가 없어 자동으로 빠진다
VOLATILE_DAY_TRIGGER = 3      # 이 수 이상이면 발동
# 판정 대상은 **지수뿐**이다. 섹터 레버리지는 「레버리지 규칙 2」대로 사용자가 판단한다.
LEVERAGE_MARKETS = ("KOSPI", "KOSDAQ")
# 「계좌 규칙 1」 -10% 매수 중단 해제선 (2026-11-01 사용자 결정).
MDD_RELEASE_MA_DAYS = 3
# 「매매 규칙 3」 추세·돌파 매수 시장 필터 — 종목이 상장된 지수의 종가가 200일선 위인 날만 (2026-11-11 사용자 결정 ·
# 백테스트 2021~2026 전종목: 지수 200일선 위 52주 신고가 돌파 1건 평균 +1.1%, 아래 +0.1%).
BREAKOUT_REGIME_MA_DAYS = 200

# --- 「레버리지 규칙 2」 반대매매 클라이맥스 예외 -----------------------------
# 룰 원문: 반대매매 금액 또는 비중이 평소(직전 120거래일) 대비 +2σ 이상인 날은 「레버리지 규칙 3」
# 발동 중이어도 **지수** 레버리지를 분할 신규 매수할 수 있다.
# σ 배수(2.0)는 사용자가 정한 값이고, 창 길이는 이 스킬의 운영 선택이다 (SKILL.md 근거 참조).
MARGIN_CALL_SIGMA = 2.0
MARGIN_CALL_WINDOW_DAYS = 120
# 반대매매 급증만으로는 부족하다. σ를 올리는 방식은 실측에서 실패했다 — 2.5σ는 발동을 14→11건으로
# 줄이면서 정작 2026-07-30 클라이맥스를 잘라냈다(직전 몇 달의 높은 반대매매가 기준선을 밀어올린
# 탓). 대신 **국면**으로 거른다: 지수가 52주 고점 대비 이만큼 밀려 있어야 한다.
# 이러면 14→6건이 되면서 07-30·07-31은 둘 다 남고, 2026-05-11(지수 신고가에서 반대매매 급증)
# 같은 중간 구간이 빠진다.
MARGIN_CALL_MIN_DRAWDOWN_PCT = -10.0
MARGIN_CALL_PEAK_WINDOW = 250
# 금액 축과 **별도로** 반대매매 비중(`margin_call_ratio`, %) 축을 같은 창·같은 σ로 본다. 둘 중 하나만
# 넘어도 급증이다 (2026-10-19 사용자 결정). 금액 σ는 과거 폭발 값이 120일 창에 남아 있는 동안 내려오지
# 않는다 — 6~7월 1,000억대 반대매매 탓에 8월~10월 임계가 ~1,000억에 묶여 2026-10-14(893억, 낙폭 -34%)를
# z 1.71로 놓쳤다. 같은 날 비중은 7.2%로 +2.2σ였고, 07-30·07-31도 비중 축에서 잡힌다.
MARGIN_CALL_RATIO_SIGMA = 2.0

# --- 「시장 국면」 급락 (context/my_rules.md 「시장 국면」, 2026-11-06 사용자 개정) ------
# 급락 = 조정(52주 고점 대비 -10% 이하) + 그날 종가 -3% 넘게 하락 + 그날 포함 3거래일 누적 -8% 이하.
# 반대매매는 급락 판정에 쓰지 않는다 — 발표가 하루 늦고 실제 반대매매는 급락 2~3거래일 뒤에 몰려
# (3/3 당일 92억 → +2일 776억 · 7/28 당일 138억 → +3일 1,220억) 급락 당일엔 거의 못 잡는다.
# 옛 정의(3거래일 연속 하락 + 반대매매 +1σ)는 직전 1년 -4.5% 이상 하락일 31일 중 급락 0일이었다.
# 새 정의 백테스트(직전 1년): KOSPI 12일 · KOSDAQ 9일. 반대매매는 클라이맥스 판정에만 남는다.
# 지수 ETF 바텀피싱(「지수 ETF 규칙 2」)과 「매매 규칙 6」 급락일 보류 1회가 이 판정을 쓴다.
CRASH_WINDOW_DAYS = 3
CRASH_DROP_PCT = -3.0
CRASH_CUMULATIVE_PCT = -8.0
CRASH_SINGLE_DAY_PCT = -5.0
# 약세 = 52주 고점 대비 -20% 이하. 조정(-10% 이하) 한 칸이 -10%부터 -50%까지 다 덮어 -44.5%인 날도
# 「조정」으로 찍혔다(2026-11-06) — -20%에서 나눈다(2026-11-06 사용자 개정).
BEAR_DRAWDOWN_PCT = -20.0

# --- 지수 낙폭 사다리 -------------------------------------------------------
# 고점 대비 -10%부터 5%마다. 분할 매수의 눈금이자, 깊은 단은 사실상 유일한 타이밍 신호다.
# 3.3년 실측(저점 18개): 얕은 단은 저점 100거래일 이상 전에 켜져 타이밍이 되지 못하지만
# 깊은 단은 저점에 붙는다 — 2026-07-30 저점에서 KOSPI는 -30%를 T-2, **-35%를 T-1**에,
# KOSDAQ은 -40%를 T-2에 처음 밟았다. 단, -14% 수준에서 끝나는 얕은 저점은 깊은 단에
# 영영 닿지 않으므로 이 신호는 **큰 폭락에서만** 타이밍 역할을 한다.
DRAWDOWN_RUNGS = tuple(float(-x) for x in range(10, 65, 5))
# 같은 단을 되풀이 알리지 않기 위한 쿨다운(거래일). 낙폭이 단 경계를 왕복하면 하루 이틀
# 간격으로 같은 「신규」가 다시 뜬다 — 실측에서 KOSPI -30%가 2026-07-28·08-03·08-06 세 번
# 발동했다. 직전 이만큼 안에 이미 밟았던 단은 새 사건으로 세지 않는다.
RUNG_RECLAIM_DAYS = 10
# 사다리는 52주 최고가 아니라 **전고점** 대비다 (2026-10-15 사용자 결정). 저점에서 이만큼 이상
# 반등하면 그 반등의 고점을 새 전고점으로 잡는다. 52주 최고로 재면 07-30 폭락 뒤 반등장의 하락이
# 이미 밟은 깊은 단에 묻혔다 — 10/15 KOSPI는 9,114.65 대비 -39.1%였지만 9월 전고점 7,078.93
# 대비로는 -21.5%였다. 10%는 사다리 첫 단과 같은 폭이다.
PEAK_RESET_REBOUND_PCT = 10.0

SIGNAL_EMOJI = {"red": "🔴", "yellow": "🟡", "green": "🟢"}
STATUS_KO = {
    "market_in_correction": "조정장",
    "rally_attempt": "랠리 시도",
    "confirmed_uptrend": "상승 추세 확인",
    "uptrend_under_pressure": "상승 추세 압박",
}


def _row_date(row: dict) -> str | None:
    raw = row.get("date") or row.get("일자")
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text[:10] if len(text) >= 10 else None


def _through(rows: list[dict], asof: str | None) -> list[dict]:
    if not asof:
        return rows
    return [row for row in rows if (_row_date(row) or "") <= asof]


def index_drawdown(
    monitor_rows: list[dict], market: str = "KOSPI", asof: str | None = None
) -> float | None:
    """오늘 지수의 52주(250거래일) 고점 대비 낙폭 %."""
    closes = [r[market] for r in _through(monitor_rows, asof) if r.get(market)]
    window = closes[-MARGIN_CALL_PEAK_WINDOW:]
    if not window:
        return None
    peak = max(window)
    return (window[-1] / peak - 1) * 100 if peak else None


def prior_peak(closes: list[float]) -> float | None:
    """창 안의 **전고점** — 마지막으로 `PEAK_RESET_REBOUND_PCT` 이상 반등한 저점 이후의 최고 종가.

    그런 반등이 없었으면 창의 최고 종가(52주 최고)와 같다.
    """
    if not closes:
        return None
    peak = low = closes[0]
    for close in closes[1:]:
        if close >= low * (1 + PEAK_RESET_REBOUND_PCT / 100):
            # 저점에서 충분히 올라왔다 — 새 상승 구간의 고점을 전고점으로 다시 잰다.
            peak = low = close
        elif close > peak:
            peak = low = close
        else:
            low = min(low, close)
    return peak


def drawdown_ladder(monitor_rows: list[dict], market: str, asof: str | None = None) -> dict:
    """지수의 전고점(`prior_peak`) 대비 낙폭을 사다리 눈금으로 옮긴다.

    `newly`는 **오늘 처음 밟은 단**이다. 매일 같은 단에 머무르는 것은 사건이 아니고,
    새 단을 밟는 순간이 분할 매수의 행동 시점이다.
    """
    closes = [r[market] for r in _through(monitor_rows, asof) if r.get(market)]
    if not closes:
        return {"drawdown": None, "breached": [], "newly": [], "next_rung": None, "next_level": None,
                "peak": None}

    def dd_at(end: int) -> float | None:
        window = closes[max(0, end - MARGIN_CALL_PEAK_WINDOW + 1) : end + 1]
        peak = prior_peak(window)
        return (window[-1] / peak - 1) * 100 if peak else None

    today = dd_at(len(closes) - 1)
    breached = [r for r in DRAWDOWN_RUNGS if today is not None and today <= r]
    # 「신규」는 어제와의 비교가 아니라 **쿨다운 구간 전체**와의 비교다.
    recent: set[float] = set()
    for k in range(2, min(RUNG_RECLAIM_DAYS, len(closes) - 1) + 2):
        past = dd_at(len(closes) - k)
        if past is None:
            continue
        recent.update(r for r in DRAWDOWN_RUNGS if past <= r)
    remaining = [r for r in DRAWDOWN_RUNGS if today is None or today > r]
    next_rung = remaining[0] if remaining else None
    peak = prior_peak(closes[-MARGIN_CALL_PEAK_WINDOW:])
    return {
        "peak": peak,
        "drawdown": today,
        "breached": breached,
        "newly": [r for r in breached if r not in recent],
        "next_rung": next_rung,
        "next_level": peak * (1 + next_rung / 100) if next_rung is not None else None,
    }


def leverage_entry_window(rows: list[dict], monitor_rows: list[dict] | None = None) -> dict:
    """「레버리지 규칙 2」 지수 레버리지 베팅 가능 구간.

    낙폭이 첫 단(-10%) 아래이고 **동시에** 반대매매 금액 또는 비중이 +2σ로 튄 날에만 열린다.
    사다리를 함께 실어 보내는 이유: 구간이 열린 것과 *어느 단에서* 살지는 다른 질문이다.
    """
    climax = margin_call_climax(rows, monitor_rows)
    out: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        ladder = drawdown_ladder(monitor_rows or [], market)
        v = climax[market]
        out[market] = {"open": bool(v["climax"]), "climax": v, "ladder": ladder}
    return out


def margin_call_climax(rows: list[dict], monitor_rows: list[dict] | None = None) -> dict:
    """「레버리지 규칙 2」의 반대매매 클라이맥스를 **지수별로** 판정한다.

    반대매매 금액은 시장 전체 하나뿐이라 급증 여부(`spike`)는 두 축에 같은 값이 실리지만,
    낙폭 국면은 지수마다 다르다. 레버리지 상품이 지수별이므로 판정도 지수별로 낸다 —
    실측(2025-01~2026-09)에서 KOSPI 게이트 8건, KOSDAQ 게이트 9건이고 겹치는 날은 3일뿐이다.

    급증은 금액(+2σ)과 비중(`margin_call_ratio`, +2σ) **둘 중 하나**만 넘어도 성립한다.

    **당일을 기준선에서 뺀다.** 오늘 값이 자기 평균·표준편차에 섞이면 값이 클수록 임계가
    함께 올라가 정작 클라이맥스에서 신호가 무뎌진다.

    판정 대상은 **지수 레버리지뿐**이다 — 섹터에는 이 예외를 적용하지 않는다.
    """
    values = [float(r["margin_call_amount"]) for r in rows if r.get("margin_call_amount") is not None]
    today = values[-1] if values else None
    baseline = values[-MARGIN_CALL_WINDOW_DAYS - 1 : -1]
    monitor_rows = monitor_rows or []

    if today is None or len(baseline) < MARGIN_CALL_WINDOW_DAYS:
        return {
            market: {"climax": False, "insufficient": True, "value": today, "threshold": None,
                     "sigma": MARGIN_CALL_SIGMA, "drawdown": index_drawdown(monitor_rows, market),
                     "spike": False, "amount_spike": False, "ratio_spike": False,
                     "ratio_value": None, "ratio_threshold": None, "deep": False}
            for market in LEVERAGE_MARKETS
        }

    mean = sum(baseline) / len(baseline)
    var = sum((x - mean) ** 2 for x in baseline) / len(baseline)
    threshold = mean + MARGIN_CALL_SIGMA * (var ** 0.5)
    amount_spike = today >= threshold

    ratios = [float(r["margin_call_ratio"]) for r in rows if r.get("margin_call_ratio") is not None]
    ratio_today = ratios[-1] if ratios else None
    ratio_base = ratios[-MARGIN_CALL_WINDOW_DAYS - 1 : -1]
    ratio_threshold = None
    if ratio_today is not None and len(ratio_base) >= MARGIN_CALL_WINDOW_DAYS:
        r_mean = sum(ratio_base) / len(ratio_base)
        r_var = sum((x - r_mean) ** 2 for x in ratio_base) / len(ratio_base)
        ratio_threshold = r_mean + MARGIN_CALL_RATIO_SIGMA * (r_var ** 0.5)
    ratio_spike = ratio_threshold is not None and ratio_today >= ratio_threshold
    spike = amount_spike or ratio_spike

    out: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        drawdown = index_drawdown(monitor_rows, market)
        deep = drawdown is not None and drawdown <= MARGIN_CALL_MIN_DRAWDOWN_PCT
        out[market] = {
            "climax": spike and deep,
            "insufficient": False,
            "value": today,
            "mean": mean,
            "threshold": threshold,
            "sigma": MARGIN_CALL_SIGMA,
            "drawdown": drawdown,
            "spike": spike,
            "amount_spike": amount_spike,
            "ratio_spike": ratio_spike,
            "ratio_value": ratio_today,
            "ratio_threshold": ratio_threshold,
            "deep": deep,
        }
    return out


def print_margin_call(rows: list[dict], monitor_rows: list[dict] | None = None) -> None:
    result = margin_call_climax(rows, monitor_rows)
    print(
        f"[레버리지 규칙 2] 반대매매 클라이맥스 "
        f"(직전 {MARGIN_CALL_WINDOW_DAYS}거래일 금액 +{MARGIN_CALL_SIGMA:g}σ 또는 비중 +{MARGIN_CALL_RATIO_SIGMA:g}σ "
        f"· 지수 낙폭 {MARGIN_CALL_MIN_DRAWDOWN_PCT:g}% 이하 · 지수 한정)"
    )
    first = result[LEVERAGE_MARKETS[0]]
    if first["insufficient"]:
        print("  ❔ 판정 불가 — 기준선 표본 부족")
        return
    axes = [name for name, hit in (("금액", first["amount_spike"]), ("비중", first["ratio_spike"])) if hit]
    ratio = (
        f" · 비중 {first['ratio_value']:.1f}% / 임계 {first['ratio_threshold']:.1f}%"
        if first["ratio_threshold"] is not None else " · 비중 판정 불가"
    )
    print(
        f"  반대매매 {first['value']:,.0f}억 / 임계 {first['threshold']:,.0f}억 "
        f"(평균 {first['mean']:,.0f}억){ratio} → 급증 "
        + (f"예 ({'·'.join(axes)})" if axes else "아니오")
    )
    for market, v in result.items():
        dd = f"{v['drawdown']:+.1f}%" if v["drawdown"] is not None else "미상"
        if v["climax"]:
            state = "🟢 베팅 가능 구간 — 「레버리지 규칙 3」 발동 중이어도 분할 신규 매수 가능"
        elif v["spike"]:
            state = "미성립 — 반대매매는 급증했으나 낙폭 국면 조건 미달"
        else:
            state = "미성립"
        print(f"    {market}: 낙폭 {dd} → {state}")


def market_regime(rows: list[dict], monitor_rows: list[dict] | None = None) -> dict:
    """「시장 국면」을 지수별로 판정한다: climax > crash > bear > correction > normal.

    급락은 그날까지의 종가 등락률만 본다(그날 -5% 이하, 또는 그날 -3% 초과 · 3거래일 누적 -8% 이하). 반대매매는
    클라이맥스에만 쓴다 — 하루 늦게 발표되고 급락 2~3거래일 뒤에 몰리기 때문이다.
    """
    monitor_rows = monitor_rows or []
    climax = margin_call_climax(rows, monitor_rows)
    out: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        drawdown = index_drawdown(monitor_rows, market)
        deep = drawdown is not None and drawdown <= MARGIN_CALL_MIN_DRAWDOWN_PCT
        changes = [v for _, v in daily_changes(monitor_rows, market)]
        recent = changes[-CRASH_WINDOW_DAYS:]
        drop = recent[-1] if recent else None
        cumulative = None
        if len(recent) == CRASH_WINDOW_DAYS:
            growth = 1.0
            for v in recent:
                growth *= 1 + v / 100
            cumulative = (growth - 1) * 100
        plunge = drop is not None and drop <= CRASH_SINGLE_DAY_PCT
        slide = plunge or (
            drop is not None and cumulative is not None
            and drop < CRASH_DROP_PCT and cumulative <= CRASH_CUMULATIVE_PCT
        )
        if climax[market]["climax"]:
            regime = "climax"
        elif deep and slide:
            regime = "crash"
        elif drawdown is not None and drawdown <= BEAR_DRAWDOWN_PCT:
            regime = "bear"
        elif deep:
            regime = "correction"
        else:
            regime = "normal"
        out[market] = {
            "regime": regime, "drawdown": drawdown, "deep": deep, "slide": slide,
            "drop": drop, "cumulative": cumulative,
        }
    return out


REGIME_KO = {
    "climax": "🟢 클라이맥스", "crash": "🟠 급락", "bear": "🔴 약세", "correction": "🟡 조정", "normal": "정상",
}


def print_market_regime(rows: list[dict], monitor_rows: list[dict] | None = None) -> None:
    result = market_regime(rows, monitor_rows)
    print(
        f"[시장 국면] 급락 = 낙폭 {MARGIN_CALL_MIN_DRAWDOWN_PCT:g}% 이하 · 그날 {CRASH_SINGLE_DAY_PCT:g}% 이하, "
        f"또는 그날 {CRASH_DROP_PCT:g}% 초과 하락 · "
        f"{CRASH_WINDOW_DAYS}거래일 누적 {CRASH_CUMULATIVE_PCT:g}% 이하"
    )
    for market, v in result.items():
        dd = f"{v['drawdown']:+.1f}%" if v["drawdown"] is not None else "미상"
        drop = f"{v['drop']:+.2f}%" if v["drop"] is not None else "미상"
        cum = f"{v['cumulative']:+.1f}%" if v["cumulative"] is not None else "미상"
        note = " — 지수 ETF 바텀피싱 분할 매수 가능(「지수 ETF 규칙 2」)" if v["regime"] in ("crash", "climax") else ""
        print(
            f"  {market}: {REGIME_KO[v['regime']]} (낙폭 {dd} · 오늘 {drop} · "
            f"{CRASH_WINDOW_DAYS}일 누적 {cum}){note}"
        )


INDEX_NAMES = {"KOSPI": "종합(KOSPI)", "KOSDAQ": "종합(KOSDAQ)"}


def _kst(stamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(http_cache.KST)
    except (AttributeError, ValueError):
        return None


def with_session_close(
    monitor_rows: list[dict], indices_data: dict, bp: dict
) -> tuple[list[dict], str | None]:
    """market-monitor가 늦을 때 지수 줄(/indices)의 그날 종가를 이력 끝에 붙인다.

    2026-10-12: 「시장 체력」 칸은 10/08 15:55에 멈췄는데 지수 줄은 10/12 장을 담고 있었다.
    거래일은 빅픽처 `last_updated`(장 마감 15:30 KST에 갱신)로 정한다. 지수 줄을 받은 시각이
    그날 정규장 확정(15:40) 뒤이고 다음 평일 개장 전일 때만 그 값을 종가로 본다 — 지수엔
    시간외 가격이 없지만 장중에 받은 값은 종가가 아니다.
    """
    session = _kst((bp or {}).get("last_updated"))
    fetched = _kst((indices_data or {}).get("cached_at"))
    if session is None or fetched is None or not monitor_rows:
        return monitor_rows, None
    day = session.date()
    if (_row_date(monitor_rows[-1]) or "") >= day.isoformat():
        return monitor_rows, None
    settled = datetime.combine(day, http_cache.REGULAR_SESSION_SETTLED, http_cache.KST)
    reopen = day + timedelta(days=1)
    while reopen.weekday() >= 5:
        reopen += timedelta(days=1)
    reopen_at = datetime.combine(reopen, time(http_cache.MARKET_OPEN_HOUR), http_cache.KST)
    if not settled <= fetched < reopen_at:
        return monitor_rows, None
    closes = {i.get("index_name"): i.get("current_value") for i in indices_data.get("indices", [])}
    row = {"일자": day.isoformat(), **{m: closes.get(name) for m, name in INDEX_NAMES.items()}}
    return monitor_rows + [row], f"{day.isoformat()} 종가는 지수 줄에서 보충 (market-monitor 최종 {_row_date(monitor_rows[-1])})"


def print_drawdown_ladder(monitor_rows: list[dict], note: str | None = None) -> None:
    print(f"[지수 낙폭 사다리] 전고점(저점 +{PEAK_RESET_REBOUND_PCT:g}% 반등 뒤 고점) 대비 · -10%부터 5%마다")
    if note:
        print(f"  ({note})")
    for market in LEVERAGE_MARKETS:
        L = drawdown_ladder(monitor_rows, market)
        if L["drawdown"] is None:
            print(f"  {market}: 미상")
            continue
        marks = " ".join(f"{'✅' if r in L['breached'] else '·'}{r:.0f}%" for r in DRAWDOWN_RUNGS[:7])
        line = f"  {market}: {L['drawdown']:+.1f}% (전고점 {L['peak']:,.2f}p)  [{marks}]"
        if L["next_rung"] is not None:
            gap = L["drawdown"] - L["next_rung"]
            line += f"  다음 {L['next_rung']:.0f}% = {L['next_level']:,.0f}p ({gap:.1f}%p 남음)"
        print(line)
        if L["newly"]:
            rungs = ", ".join(f"{r:.0f}%" for r in L["newly"])
            print(f"    ⚠️ 오늘 처음 밟은 단: {rungs} — 분할 매수 행동 시점")


def daily_changes(rows: list[dict], market: str) -> list[tuple[str, float]]:
    """market-monitor 종가 열 → (일자, 전일 대비 등락률%) 리스트."""
    series = [(r["일자"], r[market]) for r in rows if r.get(market)]
    return [
        (day, (close / prev - 1) * 100)
        for (_, prev), (day, close) in zip(series, series[1:])
        if prev
    ]


def leverage_liquidation(rows: list[dict]) -> dict:
    """「레버리지 규칙 3」을 지수별로 판정한다.

    market-monitor는 KOSPI·KOSDAQ 종가를 1년치 넘게 주므로 추가 호출 없이 계산된다.
    지수별로 따로 내는 이유: 레버리지 상품이 지수별로 다르다. **섹터 레버리지는 판정하지
    않는다** — 「레버리지 규칙 2」의 방향성·업황 확인은 사용자 몫이다.
    """
    out: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        changes = daily_changes(rows, market)
        window = changes[-VOLATILE_WINDOW_DAYS:]
        days = [(d, v) for d, v in window if abs(v) >= VOLATILE_DAY_PCT]
        insufficient = len(window) < VOLATILE_WINDOW_DAYS
        # 예외 = 창 직전 종가 아래로 내려간 종가가 없고(저점 유지) 최신 종가가 그보다 높다(상승 추세).
        closes = [r[market] for r in rows if r.get(market)][-(VOLATILE_WINDOW_DAYS + 1):]
        exempt = (
            bool(days) and not insufficient
            and min(closes[1:]) >= closes[0] and closes[-1] > closes[0]
        )
        fired = (
            not insufficient and len(days) >= VOLATILE_DAY_TRIGGER and not exempt
        )
        out[market] = {
            "fired": fired,
            "exempt": exempt and len(days) >= VOLATILE_DAY_TRIGGER,
            "insufficient": insufficient,
            "count": len(days),
            "days": days,
        }
    return out


def print_leverage(rows: list[dict]) -> None:
    print("[레버리지 규칙 3] 지수 ±5% 변동일 (최근 10거래일 · 섹터는 판정 대상 아님)")
    for market, v in leverage_liquidation(rows).items():
        detail = ", ".join(f"{d}({x:+.2f}%)" for d, x in v["days"]) or "없음"
        if v["insufficient"]:
            state = "❔ 판정 불가 — 일봉 부족"
        elif v["fired"]:
            state = "⛔ 발동 — 레버리지 전량 정리 · 신규 진입 금지"
        elif v["exempt"]:
            state = "✅ 예외 — 저점 유지 · 상승 추세"
        else:
            state = "✅ 미발동"
        print(f"  {market}: {v['count']}일 [{detail}] → {state}")


def mdd_release(rows: list[dict]) -> dict:
    """「계좌 규칙 1」 해제 조건: KOSPI·KOSDAQ 중 하나의 종가가 3일선 위인가."""
    markets: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        closes = [r[market] for r in rows if r.get(market)][-MDD_RELEASE_MA_DAYS:]
        insufficient = len(closes) < MDD_RELEASE_MA_DAYS
        average = None if insufficient else sum(closes) / MDD_RELEASE_MA_DAYS
        markets[market] = {
            "insufficient": insufficient,
            "close": closes[-1] if closes else None,
            "average": average,
            "recovered": not insufficient and closes[-1] > average,
        }
    return {"released": any(m["recovered"] for m in markets.values()), "markets": markets}


def breakout_regime(rows: list[dict]) -> dict:
    """「매매 규칙 3」: 지수별로 종가가 200일선 위인가. 추세·돌파 매수는 종목이 상장된 지수가 위일 때만."""
    out: dict[str, dict] = {}
    for market in LEVERAGE_MARKETS:
        closes = [r[market] for r in rows if r.get(market)][-BREAKOUT_REGIME_MA_DAYS:]
        insufficient = len(closes) < BREAKOUT_REGIME_MA_DAYS
        average = None if insufficient else sum(closes) / BREAKOUT_REGIME_MA_DAYS
        out[market] = {
            "insufficient": insufficient,
            "close": closes[-1] if closes else None,
            "average": average,
            "above": not insufficient and closes[-1] > average,
        }
    return out


def print_breakout_regime(rows: list[dict]) -> None:
    print(f"[매매 규칙 3] 추세·돌파 매수 = 종목이 상장된 지수 종가 {BREAKOUT_REGIME_MA_DAYS}일선 위 · 종목 종가 20일선 위")
    for market, m in breakout_regime(rows).items():
        if m["insufficient"]:
            print(f"  {market}: ❔ 판정 불가 — 일봉 부족")
        else:
            state = "✅ 위 — 추세·돌파 매수 가능" if m["above"] else "⛔ 아래 — 추세·돌파 매수 안 함"
            print(f"  {market}: 종가 {m['close']:,.2f} · {BREAKOUT_REGIME_MA_DAYS}일선 {m['average']:,.2f} → {state}")


def print_mdd_release(rows: list[dict]) -> None:
    verdict = mdd_release(rows)
    print("[계좌 규칙 1] -10% 매수 중단 해제 = KOSPI·KOSDAQ 중 하나 종가 3일선 위")
    for market, m in verdict["markets"].items():
        if m["insufficient"]:
            print(f"  {market}: ❔ 판정 불가 — 일봉 부족")
        else:
            print(f"  {market}: 종가 {m['close']:,.2f} · 3일선 {m['average']:,.2f} → {'✅ 회복' if m['recovered'] else '❌ 미회복'}")
    print(f"  판정: {'✅ 해제 조건 충족' if verdict['released'] else '⛔ 해제 조건 미충족'}")


def fmt_pct(x) -> str:
    return f"{x:+.2f}%"


def print_signals(indices_data: dict) -> None:
    st = indices_data.get("short_term_signal", "?")
    lt = indices_data.get("long_term_signal", "?")
    print(f"[신호등] 단기 {SIGNAL_EMOJI.get(st, st)}({st}) / 장기 {SIGNAL_EMOJI.get(lt, lt)}({lt})")


def print_big_picture(bp: dict) -> None:
    print("[빅픽처]")
    for mk in ("kospi", "kosdaq"):
        d = bp.get(mk)
        if not d:
            continue
        dds = [x for x in d.get("distribution_days", []) if x.get("is_active")]
        dd_desc = ", ".join(f"{x['occurred_date']}({x['price_change_percent']}%)" for x in dds[:5])
        status = STATUS_KO.get(d.get("status"), d.get("status"))
        print(
            f"  {mk.upper()}: {status} | 랠리 {d.get('rally_day_count', 0)}일차 | "
            f"활성 분산일 {len(dds)}개 [{dd_desc}] | 최근 FTD {d.get('last_ftd_date')}"
        )


def print_indices(indices_data: dict) -> None:
    print("[지수]")
    for idx in indices_data.get("indices", []):
        print(
            f"  {idx['index_name']}: {idx['current_value']:,} ({fmt_pct(idx['price_change_percent'])}) | "
            f"상승 {idx['rising_stocks']} / 하락 {idx['falling_stocks']} | "
            f"상한가 {idx['upper_limit_stocks']} / 하한가 {idx['lower_limit_stocks']}"
        )


def print_breadth(mm: dict) -> None:
    rows = mm.get("data", [])[-5:]
    if not rows:
        return
    print("[Breadth 최근 5일] (날짜 | KOSPI | <20MA% | <200MA% | 52주 신고/신저 | ADR K/Q)")
    def ratio(value: object) -> str:
        return "-" if value is None else f"{value * 100:.1f}%"

    for r in rows:
        date = next(iter(r.values()))  # 첫 키(일자)가 인코딩 깨질 수 있어 값으로 접근
        # 2026-12-09부터 market-monitor 행에 하회 비율·52주 신고저 열이 없다 — 빈 칸은 "-"로 찍는다
        print(
            f"  {date} | {r['KOSPI']:,} | {ratio(r.get('20down_ratio'))} | {ratio(r.get('200down_ratio'))} | "
            f"{r.get('52W_High_count', '-')}/{r.get('52W_Low_count', '-')} | "
            f"{r.get('ADR(KOSPI)', '-')}/{r.get('ADR(KOSDAQ)', '-')}"
        )


def print_credit(cb: dict) -> None:
    rows = (cb.get("data") or cb.get("credit_balance") or [])
    if isinstance(cb, list):
        rows = cb
    rows = rows[-5:]
    if not rows:
        return
    print("[신용/수급 최근 5일] (날짜 | 신용잔고(억) | 예탁금(억) | 신용/예탁금% | 반대매매(억))")
    for r in rows:
        print(
            f"  {r['date']} | {r['total_credit']:,} | {r['investor_deposit']:,} | "
            f"{r['credit_deposit_ratio']:.1f}% | {r.get('margin_call_amount', '-')}"
        )


FX_WINDOWS = (5, 20)        # 거래일(고시일). 전일 대비와 함께 찍는 추세 창
FX_52W_DAYS = 365           # 52주 고저는 행 수가 아니라 달력일로 자른다 — 고시일 수가 해마다 다르다


def usdkrw_summary(rows: list[dict]) -> dict | None:
    """원/달러 고시 종가 → 최신값·전일·5/20거래일 변화율·52주 고저와 범위 내 위치."""
    if len(rows) < 2:
        return None
    closes = [r["close"] for r in rows]
    last = rows[-1]
    year = [r["close"] for r in rows if (last["date"] - r["date"]).days < FX_52W_DAYS]
    low, high = min(year), max(year)

    def change(n: int) -> float | None:
        return (closes[-1] / closes[-1 - n] - 1) * 100 if len(closes) > n else None

    return {
        "date": last["date"],
        "close": last["close"],
        "day": change(1),
        "windows": {n: change(n) for n in FX_WINDOWS},
        "low": low,
        "high": high,
        "position": (last["close"] - low) / (high - low) * 100 if high > low else None,
    }


def print_usdkrw(rows: list[dict]) -> None:
    s = usdkrw_summary(rows)
    if not s:
        return
    parts = [f"[환율] USD/KRW {s['close']:,.2f}원 ({s['date']:%Y-%m-%d} 하나은행 고시)"]
    parts.append(f"전일 {fmt_pct(s['day'])}")
    parts += [f"{n}거래일 {fmt_pct(v)}" for n, v in s["windows"].items() if v is not None]
    pos = f" (범위 내 {s['position']:.0f}%)" if s["position"] is not None else ""
    parts.append(f"52주 {s['low']:,.2f}~{s['high']:,.2f}원{pos}")
    print(" · ".join(parts))


def fetch_all() -> tuple[dict, dict]:
    """네 엔드포인트를 동시에 받는다. 서로 독립이라 순서대로 기다릴 이유가 없다."""
    data, errors = {}, {}
    with ThreadPoolExecutor(max_workers=len(ENDPOINTS)) as pool:
        for name, (payload, err) in zip(ENDPOINTS, pool.map(stockeasy.fetch_market_json, ENDPOINTS)):
            data[name] = payload
            if err:
                errors[name] = err
    return data, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockEasy 시장 신호 수집")
    parser.add_argument("--no-cache", action="store_true", help="캐시를 쓰지 않고 매번 새로 받는다 (캐시 오염 의심 시)")
    args = parser.parse_args(argv)
    if args.no_cache:
        http_cache.disable()

    # 환율은 네이버라 StockEasy와 호스트가 달라 동시에 받는다.
    with ThreadPoolExecutor(max_workers=1) as pool:
        fx_future = pool.submit(naver.fetch_usdkrw)
        data, errors = fetch_all()
        fx_rows, fx_err = fx_future.result()

    indices_data, bp = data["indices"], data["big_picture"]
    mm, cb = data["market_monitor"], data["credit_balance"]

    if not indices_data and not bp:
        print_usdkrw(fx_rows)
        detail = ", ".join(f"{k}={v}" for k, v in errors.items()) or "빈 응답"
        print(f"ERROR: 시장 API 호출 실패 — {detail}", file=sys.stderr)
        return 1

    print(f"=== StockEasy 시장 신호 ({API_BASE}) ===")
    if indices_data:
        print_signals(indices_data)
        print_indices(indices_data)
    print_usdkrw(fx_rows)
    if bp:
        print_big_picture(bp)
    if mm:
        print_breadth(mm)
        print_leverage(mm.get("data", []))
    if cb:
        print_credit(cb)
        rows = (cb.get("data") or cb.get("credit_balance") or []) if isinstance(cb, dict) else cb
        print_margin_call(rows, (mm or {}).get("data", []))
        print_market_regime(rows, (mm or {}).get("data", []))
    if mm:
        session_rows, session_note = with_session_close(mm.get("data", []), indices_data or {}, bp or {})
        print_drawdown_ladder(session_rows, session_note)
        print_mdd_release(session_rows)
        print_breakout_regime(session_rows)
    # 일부만 실패한 경우: 받은 부분은 출력하고 누락 사실을 남긴다
    for name, err in errors.items():
        print(f"[누락] {name} — {err}", file=sys.stderr)
    if fx_err:
        print(f"[누락] 환율(네이버) — {fx_err}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
