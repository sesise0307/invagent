"""`daily-digest/scripts/sync_holding_triggers.py` — 보유 트리거 파일의 평단 축 표를 스냅샷으로 다시 쓴다."""

from tests.conftest import load_script


def _snapshot(*rows: tuple[str, str, str, str]) -> str:
    """(종목, 섹터, 보유, 평단) 행으로 최소 스냅샷 텍스트를 만든다."""
    lines = [
        "# 포트폴리오 스냅샷 — 2026-12-04",
        "",
        "## 보유 (n종목 + 현금)",
        "",
        "| 계좌 | 종목 | 섹터 | 보유 | 평단 |",
        "| --- | --- | --- | ---: | ---: |",
        "| 은행 | _현금 | 현금 | 1 | ₩35,160,000 |",
    ]
    lines += [f"| 삼성 | {n} | {s} | {q} | ₩{a} |" for n, s, q, a in rows]
    lines += ["", "## 룰 자동 판정", ""]
    return "\n".join(lines)


def _block(name: str, body: str = "") -> str:
    return f'<!-- holding-sync name="{name}" -->\n{body}<!-- /holding-sync -->'


def _table_row(text: str, name: str) -> list[str]:
    """표식 안 데이터 행(세 번째 표 줄)의 셀."""
    start = text.index(f'<!-- holding-sync name="{name}" -->')
    rows = [l for l in text[start:].split("\n") if l.startswith("|")]
    return [c.strip() for c in rows[2].strip("|").split("|")]


def test_a_stock_block_gets_rule_6_lines_and_tier_quantities_from_the_snapshot() -> None:
    """심텍 200주·평단 109,675원 → -8/-12/-15% 선은 원 단위 반올림, 수량은 30%/30%/잔여."""
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = "## 심텍 (222800)\n\n" + _block("심텍") + "\n"

    text, warnings = module.sync(triggers, _snapshot(("심텍", "기판", "200", "109,675")), "2026-12-04")

    assert _table_row(text, "심텍") == [
        "200주", "109,675원",
        "100,901원 · 60주", "96,514원 · 60주", "93,224원 · 80주",
        "135,997원", "142,578원", "115,159원", "2026-12-04",
    ]
    assert warnings == []


def test_a_sell_line_below_the_one_already_in_the_block_keeps_the_old_line() -> None:
    """「매매 규칙 7」: 삼성전자우 평단 167,616 → 167,610이면 새 -8%선 154,201 < 기존 154,207 → 기존 유지.

    +24%·+30% 쿠션과 +24% 뒤 +5% 하한은 「매매 규칙 10」이 평단으로 정의하므로 새 평단으로 다시 계산한다
    (2026-12-04 사용자 결정 — 스냅샷 「룰 자동 판정」의 하한과 같은 숫자를 낸다).
    """
    module = load_script("daily-digest", "sync_holding_triggers")
    old = (
        "| 수량 | 평단 | -8% (30%) | -12% (30%) | -15% (잔여) | +24% (10%↑) | +30% (10%↑) | +24% 뒤 하한 (+5%) | 기준일 |\n"
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|\n"
        "| 300주 | 167,616원 | 154,207원 · 90주 | 147,502원 · 90주 | 142,474원 · 120주 | 207,844원 | 217,901원 | 175,997원 | 2026-12-02 |\n"
    )
    triggers = "## 삼성전자우 (005935)\n\n" + _block("삼성전자우", old) + "\n"

    text, _ = module.sync(triggers, _snapshot(("삼성전자우", "반도체", "250", "167,610")), "2026-12-04")

    assert _table_row(text, "삼성전자우") == [
        "250주", "167,610원",
        "154,207원 · 75주", "147,502원 · 75주", "142,474원 · 100주",
        "207,836원", "217,893원", "175,991원", "2026-12-04",
    ]


def test_an_index_etf_block_gets_only_the_rule_4_watch_line() -> None:
    """지수 ETF(섹터 `지수`, 레버리지 아님)는 「매매 규칙 6·10」이 아니라 「지수 ETF 규칙 4」 +8% 감시 시작선만 낸다."""
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = "## KODEX 200 (069500)\n\n" + _block("KODEX 200") + "\n"

    text, _ = module.sync(triggers, _snapshot(("KODEX 200", "지수", "900", "85,805")), "2026-12-04")

    assert _table_row(text, "KODEX 200") == ["900주", "85,805원", "92,669원", "2026-12-04"]


def test_a_leveraged_index_etf_is_not_an_index_etf() -> None:
    """섹터가 `지수`여도 이름에 레버리지가 있으면 「레버리지 규칙」 대상이라 평단 축 표를 낸다."""
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = _block("KODEX 코스닥150레버리지") + "\n"

    text, _ = module.sync(triggers, _snapshot(("KODEX 코스닥150레버리지", "지수", "100", "10,000")), "2026-12-04")

    assert _table_row(text, "KODEX 코스닥150레버리지")[2] == "9,200원 · 30주"


def test_the_old_average_left_outside_the_block_is_reported_with_its_line_number() -> None:
    """평단이 바뀐 종목은 같은 절에서 표식 밖에 남은 옛 평단 숫자를 줄 번호로 알린다 (12/04 심텍 사례)."""
    module = load_script("daily-digest", "sync_holding_triggers")
    old = (
        "| 수량 | 평단 | -8% (30%) | -12% (30%) | -15% (잔여) | +24% (10%↑) | +30% (10%↑) | +24% 뒤 하한 (+5%) | 기준일 |\n"
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|\n"
        "| 150주 | 108,857원 | 100,148원 · 45주 | 95,794원 · 45주 | 92,528원 · 60주 | 134,983원 | 141,514원 | 114,300원 | 2026-12-03 |\n"
    )
    triggers = "\n".join([
        "## 심텍 (222800) — 150주 · 평단 108,857원",  # 1
        "",                                         # 2
        _block("심텍", old),                         # 3~7
        "- 공통 조건 ① 종가 > 평단(현재 108,857원)",   # 8
        "## 대덕전자 (353200) — 평단 108,857원은 다른 종목",  # 9
    ])

    _, warnings = module.sync(triggers, _snapshot(("심텍", "기판", "200", "109,675")), "2026-12-04")

    assert warnings == ["심텍: 옛 평단 108,857원이 표식 밖에 남아 있다 — 1, 8행"]


def test_an_unchanged_average_raises_no_stale_warning() -> None:
    """수량만 바뀌고 평단이 같으면 절 문장 속 평단은 여전히 맞으므로 경고하지 않는다."""
    module = load_script("daily-digest", "sync_holding_triggers")
    old = (
        "| 수량 | 평단 | -8% (30%) | -12% (30%) | -15% (잔여) | +24% (10%↑) | +30% (10%↑) | +24% 뒤 하한 (+5%) | 기준일 |\n"
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|\n"
        "| 30주 | 703,142원 | 646,891원 · 9주 | 618,765원 · 9주 | 597,671원 · 12주 | 871,896원 | 914,085원 | 738,299원 | 2026-12-03 |\n"
    )
    triggers = "## SK하이닉스 (000660) — 평단 703,142원\n" + _block("SK하이닉스", old)

    _, warnings = module.sync(triggers, _snapshot(("SK하이닉스", "반도체", "25", "703,142")), "2026-12-04")

    assert warnings == []


def test_a_block_for_a_name_no_longer_held_is_left_untouched_and_reported() -> None:
    """전량 매도한 종목의 표식은 지우지 않고 그대로 두며 알린다 — 절 정리는 사람이 한다."""
    module = load_script("daily-digest", "sync_holding_triggers")
    body = "| 수량 | 평단 |\n|---:|---:|\n| 50주 | 300,000원 |\n"
    triggers = _block("에이피알", body)

    text, warnings = module.sync(triggers, _snapshot(("심텍", "기판", "200", "109,675")), "2026-12-04")

    assert text == triggers
    assert "에이피알: 스냅샷에 보유가 없다 — 표식 절 정리 필요" in warnings


def test_a_holding_without_a_block_is_reported() -> None:
    """스냅샷 보유 종목에 표식이 없으면 매도선을 맞출 곳이 없다고 알린다."""
    module = load_script("daily-digest", "sync_holding_triggers")

    _, warnings = module.sync("", _snapshot(("삼양식품", "음식료", "30", "1,273,610")), "2026-12-04")

    assert warnings == ["삼양식품: 표식 블록이 없다 — 평단 축 선이 자동 갱신되지 않는다"]


def test_the_cli_rewrites_the_file_with_the_snapshot_date_and_prints_warnings(tmp_path, capsys) -> None:
    """기준일은 스냅샷 제목의 날짜다. 경고는 stdout에 한 줄씩, 종료 코드 0."""
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = tmp_path / "보유_트리거.md"
    triggers.write_text("## 심텍\n\n" + _block("심텍") + "\n", encoding="utf-8")
    snapshot = tmp_path / "2026-12-04.md"
    snapshot.write_text(_snapshot(("심텍", "기판", "200", "109,675"), ("삼양식품", "음식료", "30", "1,273,610")),
                        encoding="utf-8")

    code = module.main([str(snapshot), "--triggers", str(triggers)])

    assert code == 0
    assert _table_row(triggers.read_text(encoding="utf-8"), "심텍")[-1] == "2026-12-04"
    assert "삼양식품: 표식 블록이 없다" in capsys.readouterr().out


def test_dry_run_leaves_the_file_unchanged(tmp_path) -> None:
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = tmp_path / "보유_트리거.md"
    original = "## 심텍\n\n" + _block("심텍") + "\n"
    triggers.write_text(original, encoding="utf-8")
    snapshot = tmp_path / "2026-12-04.md"
    snapshot.write_text(_snapshot(("심텍", "기판", "200", "109,675")), encoding="utf-8")

    assert module.main([str(snapshot), "--triggers", str(triggers), "--dry-run"]) == 0
    assert triggers.read_text(encoding="utf-8") == original


def test_a_snapshot_without_a_holdings_table_exits_1(tmp_path, capsys) -> None:
    module = load_script("daily-digest", "sync_holding_triggers")
    triggers = tmp_path / "보유_트리거.md"
    triggers.write_text(_block("심텍"), encoding="utf-8")
    snapshot = tmp_path / "2026-12-04.md"
    snapshot.write_text("# 포트폴리오 스냅샷 — 2026-12-04\n", encoding="utf-8")

    assert module.main([str(snapshot), "--triggers", str(triggers)]) == 1
    assert "보유" in capsys.readouterr().err
