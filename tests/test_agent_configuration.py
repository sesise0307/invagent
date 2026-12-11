"""Validate shared Claude Code and Codex repository configuration."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

from tests._helpers import _load_http_cache_module
from tests.conftest import load_script

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / ".agents" / "skills"
SKILL_NAMES = (
    "advice",
    "analyze-stock",
    "daily-digest",
    "market-data",
    "monthly-investment-review",
    "opendart",
    "quick-brief",
    "stage-analysis",
    "weekly-investment-review",
)


@pytest.mark.parametrize("skill_name", SKILL_NAMES)
def test_skill_is_shared_with_claude(skill_name: str) -> None:
    canonical = SKILLS_ROOT / skill_name
    claude_link = REPO_ROOT / ".claude" / "skills" / skill_name

    assert (canonical / "SKILL.md").is_file()
    assert claude_link.is_symlink()
    assert claude_link.resolve() == canonical.resolve()


@pytest.mark.parametrize("skill_name", SKILL_NAMES)
def test_skill_has_valid_frontmatter_and_ui_metadata(skill_name: str) -> None:
    skill_dir = SKILLS_ROOT / skill_name
    content = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    frontmatter_match = re.match(r"^---\n(.*?)\n---\n", content, re.DOTALL)

    assert frontmatter_match is not None
    frontmatter = frontmatter_match.group(1)
    assert re.search(rf"^name:\s*[\"']?{re.escape(skill_name)}[\"']?\s*$", frontmatter, re.MULTILINE)
    assert re.search(r"^description:\s*", frontmatter, re.MULTILINE)

    metadata = (skill_dir / "agents" / "openai.yaml").read_text(encoding="utf-8")
    assert "display_name:" in metadata
    assert "short_description:" in metadata
    assert f"${skill_name}" in metadata


def test_skills_contain_no_credentials_or_machine_paths() -> None:
    combined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in SKILLS_ROOT.rglob("*")
        if path.is_file() and path.suffix in {".md", ".py", ".yaml"}
    )

    assert not re.search(r"opendart=[0-9a-f]{20,}", combined)
    assert "/Users/sesise" not in combined
    assert ".claude/skills" not in combined


def test_analyze_stock_skill_defines_scenario_target_price() -> None:
    """목표가는 컨센 단독이 아니라 자체 시나리오와의 동적 가중 결합으로 산정한다."""
    content = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 9단계 — 목표주가 산정" in content
    for scenario in ("Bull", "Base", "Bear"):
        assert scenario in content
    assert "w_c" in content and "w_s" in content
    assert "손익비" in content
    assert "기본 원칙 2" in content and "매매 규칙 6" in content

    steps = re.findall(r"^### (\d+)단계", content, re.MULTILINE)
    assert [int(step) for step in steps] == list(range(1, 12))


def test_analyze_stock_target_price_is_a_range_not_a_point() -> None:
    """컨센 평균은 중심만 주고 분산을 못 준다 — 하단/중심/상단 3점으로 낸다."""
    content = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    for point in ("하단 = w_c × 컨센최저", "중심 = w_c × 컨센평균", "상단 = w_c × 컨센최고"):
        assert point in content
    # 분산도를 안 뽑으면 범위를 내도 의미가 없다.
    for metric in ("범위 폭", "컨센 산포", "시나리오 산포"):
        assert metric in content
    # blend 금지는 중심값 괴리가 아니라 두 범위의 겹침 여부로 판정한다.
    assert "전혀 겹치지 않으면" in content
    assert "괴리 ≥30%" not in content


def test_analyze_stock_weight_rules_are_ordered_and_deterministic() -> None:
    """삼성전자 실행에서 커버 23사(상향)와 산포 2.61배(하향)가 동시 성립 — 순서가 곧 충돌 해소다."""
    content = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    assert "처음 걸리는 것 하나만" in content
    # 산포가 커버 수보다 위에 와야 하향이 우선한다.
    dispersion = content.index("1. 컨센 산포(최고/최저) > 2배")
    coverage = content.index("3. 커버 ≥8사")
    assert dispersion < coverage
    assert "커버 수는 산포를 못 이긴다" in content
    # 범위 가중치·미정의 「다수」는 같은 입력에 두 값을 낳는다.
    assert "0.6~0.7" not in content
    assert "리포트 ≥3건" in content


def test_analyze_stock_downside_drives_stop_and_position_cap() -> None:
    """손익비 분모가 상수 15%면 중심 기대수익의 재진술이 된다 — 실측 하방을 쓴다."""
    content = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    # 2%룰 분모는 「매매 규칙 6」 세 티어의 가중 손실 12%다(「매매 규칙 9」 2026-11-11 개정).
    assert "실효 손절폭  = max(하방, 12%)" in content
    # 손익비 분모는 그와 별개의 값이고, 상수가 아니라 실측 하방과의 max다
    # (사용자 확정 2026-09-22).
    assert "손익비 분모  = max(하방, 15%)" in content
    assert "손익비      = 중심 기대수익 / 손익비 분모" in content
    assert "두 분모는 다른 것을 잰다. 하나로 합치지 마라" in content
    # 「기본 원칙 2」 단서(하방 막힘 시 30%)가 판정선에 들어와야 한다.
    assert "중심 30~50% & 하방 막힘" in content
    # 「매매 규칙 9」는 두 축이다. 진입 크기를 정하는 것은 매수원금 축뿐이고,
    # 평가 비중 35%는 진입 후 주가 상승분에 걸리는 별개 상한이다.
    assert "매수원금 비중 상한 = 2% / 실효 손절폭" in content
    assert "평가 비중 상한 = 35%" in content
    assert "min(2% / 실효 손절폭, 30%)" not in content


def test_analyze_stock_wires_detected_signals_to_user_rules() -> None:
    """6단계가 잡은 서프라이즈·20주선 신호가 10단계 룰 환산까지 이어져야 한다."""
    content = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    assert "매매 규칙 11" in content
    assert "기술적 분석 규칙 1" in content
    assert "확신도 판정" in content


def test_analyze_stock_keeps_overhang_as_reference() -> None:
    """5-1단계 오버행·수급 점검은 참고 사항이다 — 수집·표기는 하되 10단계 판단에는 넣지 않는다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 5-1단계 — 오버행 · 수급 점검 (참고)" in skill
    # 물량 출처가 도구 이름으로 고정된다 — 웹 추측으로 대체하지 않는다.
    for tool in ("dilutive_issuance", "treasury_share", "ownership_structure", "risk_events"):
        assert tool in skill
    # 크기 환산·일정·미확정 처리 3원칙.
    assert "상장주식수 대비 %로 환산" in skill
    assert "리픽싱" in skill
    assert "회사채면 중립, 메자닌(CB·BW)이면 희석" in skill
    # 스톡옵션 행사를 장내매수로 승격하지 않는다.
    assert "스톡옵션 행사는 내부자 장내매수와 다르다" in skill
    # 10단계는 요약을 인용만 한다 — 게이트도, 밸류 게이트 항목도 아니다.
    assert "오버행 게이트" not in skill
    assert "오버행 참고 (5-1단계 요약 인용)" in skill
    value_gate = skill.split("**밸류 게이트**")[1].split("⛔ **기대수익이 크다는 것만으로")[0]
    assert "오버행" not in value_gate


def test_analyze_stock_gates_entry_on_the_scripted_stage() -> None:
    """스테이지가 3관점 중 1표에 그치면 3·4단계 종목이 기대수익만으로 🟢를 받는다.
    게이트는 유지하되, 1·3단계는 밸류 게이트라는 명시된 문을 통해서만 열린다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    stage = (SKILLS_ROOT / "stage-analysis" / "SKILL.md").read_text(encoding="utf-8")

    # 두 스킬이 3단계를 같은 강도로 다뤄야 한다 — 기본은 금지, 예외는 1차 분할 한정.
    assert "신규 매수 금지 — 밸류 게이트 통과 시 1차 분할만 예외" in stage
    assert "밸류 게이트 통과 시 1차 분할 한정" in stage
    assert "진입 가부의 정본은 `analyze-stock` 10단계" in stage

    assert "진입 경로 판정" in skill
    gate = skill.split("진입 경로 판정")[1].split("오버행 참고")[0]
    assert "`1단계` · `3단계` · `4단계`" in gate and "🟡" in gate
    assert "`하락 중` → 🔴" in gate
    assert "stage_scan" in gate
    assert "기대수익이 크다는 것은 뒤집을 근거가 아니다" in gate


def test_value_path_waits_for_the_scripted_turn() -> None:
    """「매매 규칙 2」의 '고개 드는 초반'은 turn_scan이 정본이다 — 6단계가 돌리고 10단계·템플릿·advice가 인용한다.

    150일선 스테이지로 읽으면 가치주 바닥은 저점 +30~50% 뒤에야 2단계가 된다 (2026-09-12).
    """
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    step6 = skill.split("### 6단계")[1].split("### 7단계")[0]
    assert "stage-analysis/scripts/turn_scan.py" in step6
    for code in ("`falling`", "`basing`", "`turning`", "`extended`"):
        assert code in step6

    gate = skill.split("경로 B (가치 우선 진입)")[1].split("오버행 참고")[0]
    assert "`turn_scan` 판정이 `고개 들기`일 때만" in gate
    assert "2차 = 저점 높임 가격 위 종가 유지 + 60일선 상향 전환" in gate

    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")
    assert "- 단기 바닥 전환:" in template
    assert "turn_scan" in template.split("### 🚪 진입 경로 판정")[1]

    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")
    row = next(ln for ln in advice.splitlines() if ln.startswith("| 진입 국면"))
    assert "turn_scan" in row and "고개 들기" in row


def test_analyze_stock_keeps_the_20week_rule_advisory() -> None:
    """「기술적 분석 규칙 1」은 참고 지표다(2026-11-11 단순화) — 스킬이 이를 진입 금지로 격상하면 안 된다."""
    rules = _my_rules()
    assert "주봉 20주선은 중요한 장기 주가 추세 참고 지표다" in rules
    assert "20주선이 하락 중이면 추세 위험이 높다고 보고 신중히 접근한다" in rules

    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    line = [ln for ln in skill.splitlines() if "주봉 20주선 방향" in ln]
    assert line, "10단계 20주선 항목을 찾지 못했다"
    assert "신규 진입 보류" not in "\n".join(line)
    assert "보수적" in skill.split("주봉 20주선 방향")[1][:400]


def test_stock_analysis_template_has_overhang_section() -> None:
    """§4-A가 오버행 점검의 출력 정본이다."""
    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    assert "### 4-A. 오버행 · 수급 점검" in template
    for row in ("CB · BW · 전환우선주", "보호예수 · 임원 락업", "대량보유(5%) 변동 · 블록딜"):
        assert row in template
    assert "상장주식수 대비" in template
    assert "회사채(중립) / 메자닌(희석) / 미확정" in template
    # 빈칸 대신 해당 없음/미수집을 강제한다.
    assert "빈칸으로 두지 않는다" in template
    # 참고 사항이다 — §5에 인용만 하고 밸류 게이트·§6 뒤집는 조건으로 올리지 않는다.
    assert "오버행(§4-A): [요약 한 줄] · 판단 미반영" in template
    assert "오버행 해소 / 해당 없음" not in template
    assert "오버행 판정이 `미해소`면" not in template


STOCK_REPORT_SECTIONS = [
    "결론",
    "밸류에이션 · 목표주가",
    "포트폴리오 비교",
    "최신 뉴스 · 촉매 · 수급",
    "투자 판단",
    "리스크 · 뒤집는 조건",
    "사업 구조",
    "사업보고서 델타 (최신 vs 직전)",
    "내 아카이브 이력",
    "Evidence",
    "개정 이력",
]


def test_stock_analysis_template_leads_with_the_decision_sections() -> None:
    """결론 다음에 밸류에이션·포트폴리오·촉매·판단·리스크가 오고, 배경 자료는 그 뒤로 간다."""
    content = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    headings = re.findall(r"^## (\d+)\. (.+)$", content, re.MULTILINE)
    assert headings == [(str(n), title) for n, title in enumerate(STOCK_REPORT_SECTIONS, 1)]


def test_stock_analysis_template_has_target_price_block() -> None:
    """§2가 목표주가 산정의 정본이고, 리포트 컨센서스는 그 입력이라 §2 안에 들어간다."""
    content = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    assert "## 2. 밸류에이션 · 목표주가" in content
    for heading in (
        "### 2-A. 리포트 컨센서스",
        "### 2-B. 멀티플",
        "### 2-C. 자체 시나리오",
        "### 2-D. 종합 목표가",
    ):
        assert heading in content
    valuation = content.split("## 2. 밸류에이션 · 목표주가")[1].split("\n## 3. ")[0]
    assert "target_price_history" in valuation
    assert "**컨센 요약**" in valuation
    assert "종합 목표주가" in content
    assert "기대수익" in content
    assert "손익비" in content
    # §2-D·§1 모두 단일값이 아니라 하단/중심/상단을 요구한다.
    for point in ("하단", "중심", "상단"):
        assert point in content
    assert "범위 폭" in content
    assert "실효 손절폭" in content


def test_analyze_stock_inheritance_keeps_one_line_change_log() -> None:
    """승계 보고서는 본문에 현재 상태만 두고 변경은 §11 한 줄 요약으로만 남긴다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    assert "누적 파일 1개만 유지" in skill
    assert "--inherit --expected-sha256" in skill
    assert "report_update.py" not in skill
    assert "복사본을 만들지 않는다" in skill
    assert "불변 스냅샷" not in skill

    # 본문은 현재 상태만 — 날짜 업데이트 블록·보존 블록은 폐지됐다.
    # (폐지된 형식은 옛 보고서를 이관하기 위해 이름으로만 지목한다. 새로 만들라는 지시는 없어야 한다.)
    assert "블록은 폐지됐다" in skill
    assert "블록에 추가한다" not in skill
    assert "기존 분석 (보존)" not in template
    assert "기존 분석을 삭제·축약하지 않는다" not in template
    assert "본문 11섹션은 현재 상태만 담는다" in skill
    assert "본문을 현재 상태로 갱신한다" in template

    # 변경 추적은 §11 한 줄 형식이 정본이다.
    assert "`- {yyyy-mm-dd}: {구분} — {요약}`" in skill
    assert "`- {yyyy-mm-dd}: {구분} — {요약 한 줄}`" in template
    assert "정정 / 갱신 / 판단변경" in skill
    assert "정정 / 갱신 / 판단변경" in template
    assert "정정·판단변경은 근거" in skill
    assert "정정·판단변경은 근거" in template


def test_analyze_stock_inheritance_prunes_revision_log_and_evidence() -> None:
    """승계 때마다 §11·§10의 낡은 줄을 스스로 정리하되, 정리 전 전문을 백업한다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    # 2026-11-20 사용자 확정 — 무제한 누적을 폐지하고 승계 때마다 정리한다.
    assert "무제한 누적" not in skill
    assert "무제한 누적" not in template
    assert "이력·근거 정리" in skill
    assert "report-before-prune.md" in skill
    # 정리해도 지금 판단을 좌우하는 정정·판단변경·경고는 남는다.
    assert "남기는 것" in skill
    assert "접는 것" in skill
    assert "빼는 것" in skill
    # §10은 이번 실행 근거 + 본문이 아직 인용하는 이전 근거만.
    assert "본문이 기대는 이전 근거" in skill
    assert "본문이 기대는 이전 근거" in template


def test_analyze_stock_inheritance_reads_and_migrates_revision_log() -> None:
    """승계 시 §11를 반드시 읽고, 옛 보존 본문은 §11로 옮긴 뒤 본문에서 뺀다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    # 본문을 현재 상태로 덮으므로 과거 판단은 §11에만 남는다 — 읽기가 필수다.
    assert "`개정 이력` 절 전체" in skill
    assert "반드시 읽는다" in skill

    # 이관 순서: §11에 먼저 올린 뒤 본문에서 뺀다.
    assert "먼저 올린 뒤" in skill
    assert "본문만 지우고 §11에 안 올리면" in skill
    # 옛 12섹션 배치는 다음 승계 때 템플릿 순서로 옮긴다 — `output/`은 커밋으로 이관할 수 없다.
    assert "템플릿 순서로\n  재배치" in skill


def test_project_codex_config_is_credential_free() -> None:
    config_path = REPO_ROOT / ".codex" / "config.toml"
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))

    assert config["approval_policy"] == "on-request"
    assert config["sandbox_mode"] == "workspace-write"
    assert "mcp_servers" not in config


def test_briefing_prep_steps_have_one_entry_point() -> None:
    """1-1·1-3-1은 서로 독립인데 각각 별도 bash 왕복으로 돌았다."""
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "uv run invagent daily-prep" in skill
    # 개별 명령은 지우지 않는다 — 한 단계만 다시 돌릴 때 쓰고, 해석 기준의 정본이다.
    for script in ("fetch_market_signals.py", "peak_drawdown.py"):
        assert script in skill
    # 스냅샷이 없으면 낙폭 단계는 실패가 아니라 미실행이라는 점이 문서에 있어야 한다.
    assert "그 파일이 이미 있을 때만" in skill


def test_http_cache_ttl_is_documented_where_it_is_explained() -> None:
    """TTL은 시세 신선도와 맞물린 운영 선택이다 — 상수만 바꾸고 근거가 남으면 다음 사람이 못 읽는다."""
    module = _load_http_cache_module()
    notes = (REPO_ROOT / "docs" / "datafeed.md").read_text(encoding="utf-8")
    agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")

    minutes = module.DEFAULT_TTL_SECONDS // 60
    for name, text in (("docs/datafeed.md", notes), ("AGENTS.md", agents)):
        assert f"{minutes}분" in text, f"{name}의 TTL 설명이 상수와 어긋난다"
    assert "INVAGENT_HTTP_CACHE" in notes
    # 모듈이 옮겨가면 설명도 따라와야 한다. 우연히 남은 옛 이름으로 통과하지 않도록 경로로 찾는다.
    anchor = "src/invagent/datafeed/cache.py"
    assert anchor in notes, "docs/datafeed.md가 캐시 모듈의 현재 위치를 가리키지 않는다"
    assert "docs/datafeed.md" in agents, "AGENTS.md가 수집 계층 설계 노트를 가리키지 않는다"
    # 왜 일 단위가 아닌지가 이 설계의 핵심이다.
    assert "현재가" in notes.split(anchor)[1][:1200]


def _my_rules() -> str:
    return (REPO_ROOT / "context" / "my_rules.md").read_text(encoding="utf-8")


def test_margin_call_climax_is_an_index_only_carve_out() -> None:
    """룰 원문이 지수 한정 예외임을 못 박아야 한다 — 섹터로 새면 사용자 판단 영역을 침범한다."""
    rules = _my_rules()
    rule2 = [ln for ln in rules.splitlines() if ln.startswith("2. **지수·섹터 레버리지")][0]

    assert "반대매매" in rule2 and "「시장 국면」" in rule2
    climax = [ln for ln in rules.splitlines() if ln.startswith("- **클라이맥스**")][0]
    assert "2σ" in climax
    assert "지수 레버리지에 한해" in rule2
    assert "섹터" in rule2
    # 기존 보유 물량 처리는 사용자 판단 영역이다 — 룰이 대신 정하지 않는다.
    assert "기존 레버리지 정리는 그대로 이행" not in rule2

    script = (SKILLS_ROOT / "daily-digest" / "scripts" / "fetch_market_signals.py").read_text(encoding="utf-8")
    assert "margin_call_climax" in script


def test_leverage_rule_three_constants_match_the_documented_table() -> None:
    """임계값은 스킬의 운영 선택이다 — 상수만 바꾸고 근거 표가 남으면 다음 사람이 못 읽는다."""
    module = load_script("daily-digest", "fetch_market_signals")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    rules = _my_rules()

    # 룰 원문이 준 수치는 원문에서 다시 읽어 대조한다.
    assert f"±{module.VOLATILE_DAY_PCT:.0f}% 이상 변동" in rules
    assert f"최근 {module.VOLATILE_WINDOW_DAYS}거래일" in rules
    assert f"{module.VOLATILE_DAY_TRIGGER}일 이상" in rules

    table = skill.split("「레버리지 규칙 3」 판정도")[1][:1600]
    assert f"| `VOLATILE_DAY_PCT` | {module.VOLATILE_DAY_PCT}%" in table
    assert f"| `VOLATILE_WINDOW_DAYS` | {module.VOLATILE_WINDOW_DAYS} |" in table
    assert f"| `VOLATILE_DAY_TRIGGER` | {module.VOLATILE_DAY_TRIGGER} |" in table
    assert "저점 유지" in table
    assert "섹터" in table


def test_drawdown_ladder_constants_are_documented() -> None:
    """단 간격과 쿨다운은 운영 선택이다 — 근거가 남아야 다음 사람이 바꿀 수 있다."""
    module = load_script("daily-digest", "fetch_market_signals")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "`DRAWDOWN_RUNGS`" in skill
    assert f"`RUNG_RECLAIM_DAYS` | {module.RUNG_RECLAIM_DAYS}" in skill
    assert f"`PEAK_RESET_REBOUND_PCT` | {module.PEAK_RESET_REBOUND_PCT:g}%" in skill
    # 되풀이 발동 실측과 T-1 근거가 함께 남아야 한다.
    assert "08-06" in skill and "T-1" in skill
    assert "오늘 처음 밟은 단" in skill


def test_margin_call_window_rationale_is_documented() -> None:
    """창 길이는 이 스킬의 운영 선택이다 — 왜 120인지가 남아야 다음 사람이 바꿀 수 있다."""
    module = load_script("daily-digest", "fetch_market_signals")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert f"`MARGIN_CALL_WINDOW_DAYS` | {module.MARGIN_CALL_WINDOW_DAYS}" in skill
    assert f"`MARGIN_CALL_SIGMA` | {module.MARGIN_CALL_SIGMA:g}" in skill
    assert f"{module.MARGIN_CALL_MIN_DRAWDOWN_PCT:g}%" in skill
    # σ를 올리는 대안이 왜 실패했는지가 남아야 다음 사람이 되풀이하지 않는다.
    assert "2.5σ" in skill and "+18.05%" in skill
    # 60일 창이 왜 안 되는지가 이 선택의 핵심이다.
    assert "자기 σ를 부풀려" in skill
    assert "당일을 기준선에서 제외" in skill
    # 비중 축은 사용자가 더한 두 번째 급증 조건이다 — 룰 원문과 근거 표가 함께 말해야 한다.
    assert f"`MARGIN_CALL_RATIO_SIGMA` | {module.MARGIN_CALL_RATIO_SIGMA:g}" in skill
    assert "2026-10-14" in skill
    climax = [ln for ln in _my_rules().splitlines() if ln.startswith("- **클라이맥스**")][0]
    assert f"반대매매 비중이 같은 기준으로 +{module.MARGIN_CALL_RATIO_SIGMA:g}σ 이상" in climax
    assert "둘 중 하나" in climax


def test_long_bull_candle_is_wired_into_the_entry_rules() -> None:
    """「매매 규칙 11」은 진입가를 구속한다 — 스크립트가 날짜와 종가를 주는데 스킬이 안 쓰면 소용없다."""
    analyze = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    stage = (SKILLS_ROOT / "stage-analysis" / "SKILL.md").read_text(encoding="utf-8")

    assert "장대 양봉" in stage and "LONG_BULL_PCT" in stage
    # analyze-stock 10단계의 매매 규칙 11 항목이 스크립트 판정을 인용해야 한다.
    blocks = [part[:300] for part in analyze.split("「매매 규칙 11」")[1:]]
    assert any("stage_scan" in block or "장대 양봉 줄" in block for block in blocks)


def test_every_skill_script_is_named_by_a_skill_document() -> None:
    """호출처 없는 스크립트는 있는지도 모른 채 낡는다.

    스크립트를 두는 것과 언제 쓰는지 적는 것은 한 쌍이다. SKILL.md 어디에도 이름이 없으면
    모델은 그것을 영영 부르지 않는다.
    """
    documents = "\n".join(
        path.read_text(encoding="utf-8") for path in SKILLS_ROOT.glob("*/SKILL.md")
    )
    undocumented = sorted(
        str(path.relative_to(SKILLS_ROOT))
        for path in SKILLS_ROOT.glob("*/scripts/*.py")
        if path.name not in documents
    )

    assert not undocumented, f"어느 SKILL.md에도 없는 스크립트: {undocumented}"


def test_collection_mechanics_are_documented_in_one_skill() -> None:
    """수집 방법은 `market-data`가 정본이다.

    쿠키 갱신 절차가 여러 SKILL.md에 복제돼 있으면 하나만 고쳐지고 나머지는 낡는다.
    각 스킬은 절차를 다시 적지 않고 참조한다.
    """
    reference = (SKILLS_ROOT / "market-data" / "SKILL.md").read_text(encoding="utf-8")
    # 정본에는 실제 절차가 있어야 한다.
    assert "DevTools" in reference and "STOCKEASY_COOKIE" in reference
    assert "INVAGENT_HTTP_CACHE" in reference

    for name in ("analyze-stock", "stage-analysis", "daily-digest", "advice"):
        skill = (SKILLS_ROOT / name / "SKILL.md").read_text(encoding="utf-8")
        assert "market-data" in skill, f"{name}이 수집 정본을 참조하지 않는다"
        assert "DevTools" not in skill, f"{name}이 쿠키 갱신 절차를 복제하고 있다"


def test_ticker_overrides_are_consulted_from_one_place() -> None:
    """`context/ticker_overrides.md`는 자신이 API보다 먼저 읽힌다고 규정한다.

    예전에는 `peak_drawdown`만 그 파일을 보고 `stage_scan`은 보지 않아, 같은 종목명이
    스킬마다 다른 티커로 풀렸다. 두 경로 모두 수집 계층의 해석기를 지나야 한다.
    """
    overrides = (REPO_ROOT / "context" / "ticker_overrides.md").read_text(encoding="utf-8")
    assert "API보다 이 파일을 먼저 본다" in overrides

    stage = (SKILLS_ROOT / "stage-analysis" / "scripts" / "stage_scan.py").read_text(
        encoding="utf-8"
    )
    peak = (SKILLS_ROOT / "daily-digest" / "scripts" / "peak_drawdown.py").read_text(
        encoding="utf-8"
    )

    assert "tickers.resolve_stock(" in stage
    assert "stockeasy.resolve_stock(" not in stage
    # 이름 검색은 네이버가 먼저다 — 스크립트가 StockEasy 검색을 직접 부르면 요청 한도를 다시 깎는다.
    stock_info = (SKILLS_ROOT / "analyze-stock" / "scripts" / "fetch_stock_info.py").read_text(
        encoding="utf-8"
    )
    assert "tickers.resolve_stock(" in stock_info
    assert "stockeasy.resolve_stock(" not in stock_info
    assert "from invagent.datafeed.tickers import" in peak


def test_every_mechanically_checkable_rule_has_a_script() -> None:
    """룰이 수치로 규정한 조건은 모델이 눈대중하지 않는다 — 스크립트가 확정한다."""
    checks = {
        "레버리지 규칙 3": ("daily-digest/scripts/fetch_market_signals.py", "leverage_liquidation"),
        "기술적 분석 규칙 1": ("stage-analysis/scripts/stage_scan.py", "MA_20WEEK"),
        # '바닥을 다진 후 고개를 들기 시작하는 초반' — 바닥 저점이 버틴 거래일 수로 확정한다.
        "매매 규칙 2": ("stage-analysis/scripts/turn_scan.py", "BASE_MIN_AGE"),
        "계좌 규칙 1": ("daily-digest/scripts/peak_drawdown.py", "ACCOUNT_MDD_BANDS"),
        "매매 규칙 6": ("daily-digest/scripts/extract_portfolio.py", "STOP_FULL_PCT"),
    }
    for rule, (path, symbol) in checks.items():
        text = (SKILLS_ROOT / path).read_text(encoding="utf-8")
        assert symbol in text, f"{rule}을 계산하는 주체가 없다 ({path})"


def test_leverage_and_short_term_rules_are_wired_into_advice() -> None:
    """인용된 적 없는 룰은 조언에 절대 나타나지 않는다 — 있으나 마나 한 룰이 된다."""
    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")

    # 「레버리지 규칙 1」 개별 종목 레버리지 금지 — 2·3만 인용되고 1만 빠져 있었다.
    assert "레버리지 규칙 1" in advice
    # 「기본 원칙 2」 단기 투자 금지 — 이벤트 매매(「매매 규칙 13」)와 같은 자리에 온다.
    assert "기본 원칙 2" in advice

    briefing = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    # 브리핑의 레버리지 리마인드는 스크립트 판정을 인용한다.
    assert "레버리지 규칙 3" in briefing
    assert "fetch_market_signals" in briefing


def test_rule_check_blocks_convert_every_line_my_rules_asks_for() -> None:
    """`my_rules.md`「적용 방법」은 -8/-12/-15/24/30 선을 전부 가격으로 환산하라고 요구한다.

    advice 룰 체크 블록과 보고서 템플릿이 그 목록을 빠짐없이 담아야 한다.
    """
    rules = _my_rules()
    assert "-8%/-12%/-15%/24%/30% 선을 구체적 가격으로 환산" in rules

    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")
    block = advice.split("🛡️ 룰 체크")[1].split("---")[0]
    assert "「매매 규칙 6」 -8%" in block
    assert "「매매 규칙 6」 -12%" in block
    assert "「매매 규칙 6」 -15%" in block
    assert "매수원금 비중 상한 = 2% ÷ 실효 손절폭" in block
    assert "평가 비중 상한 35%" in block
    # 2026-10-21에 은퇴한 선(룰 6 -20% 전량, 룰 7 -10%)이 남으면 안 된다.
    assert "「매매 규칙 6」 -20%" not in block
    assert "「매매 규칙 7」 -10%" not in block

    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")
    assert "실효 손절폭 max(하방, 12%)" in template
    assert "매수원금 비중 상한" in template
    assert "min(2%÷" not in template


def test_advice_resolves_rule_versus_rule_conflicts() -> None:
    """급락장에선 「매매 규칙 6」 손절 예외(팔지 마라)와 「계좌 규칙 1」(줄여라)이 동시에 켜진다.

    advice가 대가↔룰 충돌만 정리하고 룰↔룰 충돌을 비워 두면 매번 재논쟁이 난다.
    """
    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")
    table = advice.split("대가 기준 vs 사용자 룰 충돌 처리")[1].split("## 중요한 원칙")[0]

    assert "룰 ↔ 룰 충돌" in table
    assert "계좌 규칙 1" in table and "매매 규칙 6" in table
    # 계좌 레벨 룰이 종목 레벨 예외보다 위다.
    assert "계좌 레벨" in table


def test_no_file_presents_one_tier_as_the_whole_of_rule_six() -> None:
    """「매매 규칙 6」을 인용하면서 -12%만 적으면 -15% 전량 매도 티어가 통째로 사라진다.

    2026-10-21에 -15%/-20%에서 -12%/-15%로 바뀌었다. 옛 -20% 전량을 인용하는 줄도 남으면 안 된다.
    """
    rules = _my_rules()
    assert "-12%, -15% 손절" in rules, "룰 6의 제목이 두 티어를 담고 있어야 한다"

    bad = []
    for path in sorted(SKILLS_ROOT.rglob("*")) + sorted((REPO_ROOT / "template").rglob("*.md")):
        if path.suffix not in {".md", ".py"} or "__pycache__" in path.parts:
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "매매 규칙 6" not in line:
                continue
            # 티어를 명시한 줄(-12% = 30% 축소)과 축을 구분하는 줄은 정상이다.
            allowed = ("-15%", "30%", "평단", "고점")
            if "-12%" in line and not any(tok in line for tok in allowed):
                bad.append(f"{path.relative_to(REPO_ROOT)}:{i}")
            if "-20% 전량" in line or "-15% 1차 분할" in line:
                bad.append(f"{path.relative_to(REPO_ROOT)}:{i} (옛 티어)")
    assert not bad, "「매매 규칙 6」을 한 티어만 또는 옛 티어로 인용한 곳: " + ", ".join(bad)


def test_master_versus_rule_table_sizes_off_the_terminal_stop() -> None:
    """손절폭이 넓은 만큼 사이징으로 상쇄한다 — 분모는 세 티어의 가중 손실 12%다(2026-11-11 개정)."""
    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")
    row = [ln for ln in advice.splitlines() if ln.startswith("| 손절폭 |")]
    assert row, "대가↔룰 표의 손절폭 행을 찾지 못했다"
    text = row[0]

    assert "-15% 전량" in text, "1차 분할만 적고 최종 이탈선을 빼면 리스크 총량이 과소평가된다"
    assert "16.7%" in text and "2% ÷ 12%" in text
    assert "2% ÷ 20%" not in text


def test_no_skill_still_cites_the_retired_rule_seven_line() -> None:
    """「매매 규칙 7」은 2026-10-21에 -10%에서 -8%가 됐다. -10% 비중 축소를 인용하는 곳이 남으면 안 된다."""
    targets = [
        SKILLS_ROOT / "advice" / "SKILL.md",
        SKILLS_ROOT / "advice" / "references" / "trend_following.md",
        SKILLS_ROOT / "daily-digest" / "SKILL.md",
        SKILLS_ROOT / "daily-digest" / "scripts" / "extract_portfolio.py",
        REPO_ROOT / "template" / "stock_analysis.md",
        REPO_ROOT / "template" / "daily_digest.md",
    ]
    retired = ("-10% 비중 축소", "「매매 규칙 7」 -10%", "매매 규칙 7 (-10%", "매매 규칙 7(-10%")
    for path in targets:
        text = path.read_text(encoding="utf-8")
        hits = [tok for tok in retired if tok in text]
        assert not hits, f"{path.name}에 옛 -10% 인용이 남아 있다: {hits}"

    # 브리핑 룰 리마인드도 두 손절 티어를 모두 안내해야 한다.
    briefing = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    assert "매매 규칙 6 (-8%" in briefing
    assert "-15% 전량" in briefing


def test_split_sell_rule_does_not_contradict_the_stop_tiers() -> None:
    """「매매 규칙 5」의 즉시 전량 조건에 -15% 손절이 들어가면 「매매 규칙 6」의 티어와 정반대가 된다.

    2026-09-02에 규칙 6이 1차 분할 / 전량 두 티어로 바뀌었으므로(2026-10-21부터 -12% / -15%) 규칙 5의
    즉시 전량 사유는 아이디어 훼손과 「레버리지 규칙 3」 둘만 남는다.
    """
    rules = _my_rules()
    rule5 = re.search(r"^5\. \*\*분할 매도\*\*.*$", rules, re.MULTILINE)
    assert rule5, "「매매 규칙 5」를 찾지 못했다"
    text = rule5.group(0)

    immediate = text.split("즉시 전량 정리")[0]
    assert "매매 규칙 6" not in immediate, "즉시 전량 조건이 여전히 「매매 규칙 6」에 걸려 있다"
    assert "투자 아이디어가 깨졌거나" in immediate
    assert "레버리지 규칙 3(변동성 레버리지 청산)" in immediate
    # 손절 티어의 소유권은 규칙 6에 있다고 명시해 둔다.
    assert "「매매 규칙 6」의 -8%/-12%/-15% 손절은 그 규칙이 정한 티어" in text


def test_portfolio_thresholds_match_my_rules() -> None:
    """임계값 정본은 `context/my_rules.md`다. 룰 숫자가 바뀌면 이 테스트가 먼저 깨진다.

    2026-09-02 「매매 규칙 6·7」이 바뀌었는데 스크립트가 옛 -8%·단일 -15%에 머문 적이 있다.
    상수를 문자열로 못 박지 않고 룰 원문에서 파싱해 대조한다.
    """
    module = load_script("daily-digest", "extract_portfolio")
    rules = _my_rules()

    stop = re.search(r"^6\. \*\*(-\d+)%, (-\d+)%, (-\d+)% 손절\*\*", rules, re.MULTILINE)
    cushion = re.search(r"수익률이 \+(\d+)%에 도달하면 보유 물량의 10% 이상을, \+(\d+)%에 도달하면 추가로 10% 이상", rules)
    weight = re.search(r"최대 (\d+)%를 넘지 않도록", rules)
    holdings = re.search(r"종목 수는 (\d+)~(\d+)종목", rules)
    etf_weight = re.search(r"지수별로 각각 최대 (\d+)%", rules)
    etf_trend = re.search(r"평단\(현재 보유분 기준\) 대비 \+(\d+)% 이상 오른 뒤, 그 이후 최고 종가 대비 (-\d+)%", rules)
    assert stop and cushion and weight and holdings, "룰 원문 형식이 바뀌었다"
    assert etf_weight and etf_trend, "「지수 ETF 규칙 3·4」 원문 형식이 바뀌었다"

    assert module.INDEX_ETF_MAX_WEIGHT_PCT == float(etf_weight.group(1))
    # 2026-11-08: 2026년에만 KOSPI·KOSDAQ 상한이 다르다 — 원문의 연도 단서와 스크립트 표가 같아야 한다.
    year_caps = re.search(r"단 (\d{4})년에는 KOSPI 최대 (\d+)%, KOSDAQ 최대 (\d+)%", rules)
    assert year_caps, "「지수 ETF 규칙 3」 연도 단서 형식이 바뀌었다"
    assert module.INDEX_ETF_YEAR_CAPS == {
        int(year_caps.group(1)): {"KOSPI": float(year_caps.group(2)), "KOSDAQ": float(year_caps.group(3))}
    }
    # 2026-10-28: 상한은 매수원금 비중 축이고 주가 상승분 초과는 허용한다 — 스크립트가 그 축으로 판정한다.
    etf_rule = re.search(r"^3\. \*\*비중\*\*:.*$", rules, re.MULTILINE)
    assert etf_rule and "매수 없이 주가 상승으로 상한을 넘는 것은 허용" in etf_rule.group(0)
    assert "매수원금 비중에 적용" in etf_rule.group(0)
    assert module.INDEX_ETF_TREND_GAIN_PCT == float(etf_trend.group(1))
    assert module.INDEX_ETF_TREND_PULLBACK_PCT == float(etf_trend.group(2))

    assert module.TRIM_PCT == float(stop.group(1))
    assert module.STOP_LOSS_PCT == float(stop.group(2))
    assert module.STOP_FULL_PCT == float(stop.group(3))
    assert module.PROFIT_CUSHION_PCT == float(cushion.group(1))
    assert module.PROFIT_CUSHION_SECOND_PCT == float(cushion.group(2))
    floor = re.search(r"trailing stop은 최소 평단 \+(\d+)%에 두고, 종가가 그 아래로 내려가면 남은 물량을 전량 매도", rules)
    assert floor and module.CUSHION_FLOOR_PCT == float(floor.group(1))
    assert f"{module.CUSHION_FLOOR_SINCE} 이후의 +24% 달성부터 적용하고 소급하지 않는다" in rules
    assert module.MAX_WEIGHT_PCT == float(weight.group(1))
    assert (module.MIN_HOLDINGS, module.MAX_HOLDINGS) == (
        int(holdings.group(1)),
        int(holdings.group(2)),
    )


def test_account_mdd_action_text_matches_my_rules(tmp_path: Path) -> None:
    """경고에 붙는 대응 문구는 「계좌 규칙 1」 원문에서 온다 — 룰이 바뀌면 같이 바뀌어야 한다."""
    module = load_script("daily-digest", "peak_drawdown")
    rules = (REPO_ROOT / "context" / "my_rules.md").read_text(encoding="utf-8")

    assert set(module.ACCOUNT_MDD_ACTION) == set(module.ACCOUNT_MDD_BANDS)
    assert "레버리지를 모두 정리하고 신규 매수를 중단" in rules
    assert "현금 비중을 30% 이상 확보" in rules
    assert "5거래일 동안 신규 매수를 금지" in rules
    assert "KOSPI·KOSDAQ 중 하나의 종가가 3일 이동평균 위로 회복하면 -10% 중단을 해제" in rules
    assert "5거래일 경과와 복기 완료도 함께 충족" in rules
    assert "해제 후 종가로 선을 위에서 아래로 다시 넘으면 새로 발동" in rules
    assert "레버리지 전량 정리" in module.ACCOUNT_MDD_ACTION[-10.0]
    assert "신규 매수 중단(KOSPI·KOSDAQ 중 하나 종가 3일선 회복 전까지)" in module.ACCOUNT_MDD_ACTION[-10.0]
    assert "5거래일 신규 매수 금지" in module.ACCOUNT_MDD_ACTION[-15.0]
    assert "5거래일 매수 금지는 개별 종목에만 적용" in rules
    assert "레버리지가 아닌 지수 ETF는 중단·금지 기간에도 바텀피싱" in rules
    assert "개별 종목 한정" in module.ACCOUNT_MDD_ACTION[-15.0]
    assert "지수 ETF 바텀피싱 분할 매수 허용" in module.ACCOUNT_MDD_ACTION[-15.0]
    assert "-10% 신규 매수 중단과 -15% 5거래일 매수 금지는 개별 종목에만 적용" in rules
    assert "개별 종목 신규 매수 중단(KOSPI·KOSDAQ 중 하나 종가 3일선 회복 전까지)" in module.ACCOUNT_MDD_ACTION[-10.0]


FLAT_ARCHIVE_PATH_RE = re.compile(
    r"portfolio/(?:\$\(date \+%Y-%m-%d\)|[<{](?:yyyy-mm-dd|today|날짜|어제|오늘)[>}]|\*\.md|20\d\d-\d\d-\d\d)"
    r"|daily-digest/(?:[<{](?:yyyy-mm|YYYY-MM)[>}]|20\d\d-\d\d/)"
)


def test_docs_use_the_year_month_archive_layout() -> None:
    """스냅샷·브리핑은 `<yyyy>/<mm>/<날짜>.md`다 — 평면 경로를 안내하는 문서가 남으면 파일을 못 찾는다."""
    docs = (
        sorted(SKILLS_ROOT.rglob("*.md"))
        + sorted(SKILLS_ROOT.glob("*/scripts/*.py"))
        + sorted((REPO_ROOT / "template").rglob("*.md"))
        + sorted((REPO_ROOT / "src").rglob("*.py"))
        + sorted((REPO_ROOT / "docs").glob("*.md"))
        + [REPO_ROOT / "AGENTS.md"]
    )
    stale = [
        f"{path.relative_to(REPO_ROOT)}:{n}: {line.strip()}"
        for path in docs
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if FLAT_ARCHIVE_PATH_RE.search(line)
    ]

    assert stale == []
    for name in ("daily-digest", "analyze-stock", "advice", "weekly-investment-review"):
        skill = (SKILLS_ROOT / name / "SKILL.md").read_text(encoding="utf-8")
        assert "<yyyy>/<mm>/" in skill or "{yyyy}/{mm}/" in skill, name


def test_daily_digest_documents_peak_drawdown_step() -> None:
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 1-3-1단계: 전고점 낙폭·계좌 MDD 판정" in skill
    assert "peak_drawdown.py" in skill
    # 밴드 4개와 룰 매핑이 모두 문서화돼 있어야 한다
    for band in ("-10%", "-15%", "-20%", "-30%"):
        assert band in skill
    assert "기본 원칙 3(수길손짧)" in skill
    assert "매매 규칙 10" in skill
    assert "계좌 규칙 1" in skill
    # 평단 축과 고점 축을 섞지 말라는 경고
    assert "평단 기준 룰과 다른 축이다" in skill
    assert "ticker_overrides.md" in skill
    # 고점 축이 둘(52주 시장 / 계좌 기록)이라는 사실과 혼용 금지가 문서화돼 있어야 한다
    assert "계좌 기록 고점" in skill
    assert "52주 시장 고점" in skill
    assert "어느 축에서 걸렸는지를 반드시 밝힌다" in skill
    # 계좌 기록 축은 시트 수집가라 경보 전용이다(my_rules 「적용 방법」) — 발동 판정은 52주 종가 축만
    assert "발동 판정은 52주 종가 축만" in skill
    assert "기록 낙폭 판정" not in skill


def test_daily_digest_checks_buy_triggers_every_day() -> None:
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 1-3-3단계: 매수 트리거 점검" in skill
    assert "output/watchlist/매수_트리거.md" in skill
    assert "돌파선_감시" not in skill
    step = skill.split("### 1-3-3단계", 1)[1].split("\n### ", 1)[0]
    # 판정은 turn_scan 종가로만, 결과는 파일에 다시 써서 다음 날이 이어 본다
    assert "turn_scan.py" in step
    assert "종가" in step
    assert "갱신" in step
    # 섹터 확인 그룹은 개별 돌파만으로 매수 검토로 올리지 않는다
    assert "섹터 확인" in step
    assert "보유_트리거.md" in step
    # 매수 조건은 돌파만이 아니다 — 눌림·가격 창·이벤트 선매집도 항목에 적힌 그대로 대조한다
    assert "적힌 조건" in step


def test_daily_digest_documents_image_reading_step() -> None:
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 1-4단계: 이미지 판독 (OCR·차트 해석)" in skill
    # 이미지는 fetch 단계가 내려받고 판독은 서브에이전트가 파일 읽기 툴로 해 옆 파일에 쓴다
    assert "output/daily-digest/media/" in skill
    assert "파일 읽기 툴로 직접 읽고" in skill
    # raw 파일에 NUL 바이트가 섞여 있어 grep -a 없이는 마커를 못 찾는다
    assert "grep -an" in skill
    # 판독 결과 3줄 스키마 (옆 파일, raw에는 스크립트가 `> `를 붙여 넣는다)
    for field in ("\n유형: 차트", "\n텍스트: ", "\n해석: "):
        assert field in skill
    # 실패 경로가 브리핑을 막지 않는다는 계약
    assert "[이미지 판독 실패]" in skill
    assert "(이미지 미확인)" in skill
    # 7단계가 미디어까지 정리한다
    assert "### 7단계: 과거 raw·미디어 정리" in skill
    assert "output/daily-digest/media \\" in skill
    assert "output/daily-digest/media/{today}/**" in skill


def test_image_pending_marker_matches_the_fetcher_constant() -> None:
    """SKILL.md가 찾는 마커와 fetch.py가 쓰는 마커가 같아야 한다.

    한쪽만 바꾸면 스킬이 판독 대상을 하나도 못 찾고 조용히 넘어간다.
    """
    from invagent.telegram.fetch import PENDING_IMAGE_MARKER

    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert PENDING_IMAGE_MARKER == "[분석 대기]"
    # grep 명령에 이스케이프된 형태로, 멱등성 설명에 그대로 등장한다
    assert "\\[분석 대기\\]" in skill
    assert f"`{PENDING_IMAGE_MARKER}`로 남은 항목만 처리" in skill


def test_link_summary_marker_matches_the_fetcher_constant() -> None:
    """SKILL.md가 찾는 요약 대기 마커와 fetch.py가 쓰는 마커가 같아야 한다.

    한쪽만 바꾸면 스킬이 요약할 링크를 하나도 못 찾고, 원문 파일만 쌓인 채 조용히 넘어간다.
    """
    from invagent.telegram.fetch import PENDING_LINK_SUMMARY_MARKER

    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert PENDING_LINK_SUMMARY_MARKER == "[요약 대기]"
    assert "\\[요약 대기\\]" in skill
    assert f"`{PENDING_LINK_SUMMARY_MARKER}`로 남은 항목만 처리" in skill


def test_daily_digest_documents_link_summary_step() -> None:
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert "### 1-5단계: 링크 본문 요약" in skill
    # 원문은 fetch 단계가 파일로 빼 두고, 요약은 파일 8개당 서브에이전트 하나가 병렬로 한다
    assert "output/daily-digest/links/" in skill
    assert "서브에이전트" in skill
    assert "8개" in skill
    assert "1,000자" in skill
    # 실패 경로와 2단계 출처 표기
    assert "[요약 실패]" in skill
    assert "(링크 미확인)" in skill
    # 브리핑 본문에는 수집 경로 꼬리표를 붙이지 않는다 (2026-11-03 사용자 지시)
    assert "출처 꼬리표 금지" in skill
    # 7단계가 원문 파일도 정리하고 오늘 것은 남긴다
    assert "output/daily-digest/links \\" in skill
    assert "output/daily-digest/links/{today}/**" in skill


def test_analyze_stock_opens_a_value_first_entry_path() -> None:
    """드리프트 가드 — 매수는 가치, 매도는 추세. 1·3단계가 밸류 게이트로 열려야 한다."""
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")

    assert "경로 A (추세 확인 진입)" in skill
    assert "경로 B (가치 우선 진입)" in skill
    assert "밸류 게이트" in skill
    # 하방 막힘이 필수 조건이다 — 기대수익만으로 열리면 안 된다.
    assert "하방 막힘" in skill
    assert "손익비 ≥ 2.5" in skill
    assert "목표 비중 ÷ 3" in skill
    # 4단계는 밸류 예외가 없다.
    gate = skill.split("경로 A (추세 확인 진입)")[1].split("오버행 참고")[0]
    assert "밸류 예외 없음" in gate
    assert "기대수익이 크다는 것은 뒤집을 근거가 아니다" in gate


def test_stock_analysis_template_has_entry_path_and_trailing_stop() -> None:
    """드리프트 가드 — 진입 경로와 추세 이탈선은 §1에서 바로 읽혀야 한다."""
    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")

    assert "| 진입 경로 |" in template
    assert "| 추세 이탈선 |" in template
    # 「매매 규칙 10」가 요구하는 것 — 미리 정한 선 + 매주 재검토.
    assert "기본 원칙 3」·「매매 규칙 10" in template
    assert "매주 재검토" in template
    # §5에 밸류 게이트 체크리스트가 붙는다.
    assert "### 🚪 진입 경로 판정" in template
    assert "max_tranche_fraction" in template


def test_trailing_stop_uses_the_closing_price_basis() -> None:
    """드리프트 가드 — 발동 판정은 종가로만 한다(`my_rules.md` 「적용 방법」 2026-09-09 확정)."""
    rules = _my_rules()
    assert "가격 기준은 종가다" in rules

    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    assert "추세 이탈선" in skill
    block = skill.split("추세 이탈선")[1][:500]
    assert "종가 기준" in block
    assert "기본 원칙 3" in block and "매매 규칙 10" in block


def test_advice_records_the_entry_stage_conflict_resolution() -> None:
    """드리프트 가드 — 대가 기준(2단계만 매수) vs 사용자 룰을 매번 재논쟁하지 않는다."""
    advice = (SKILLS_ROOT / "advice" / "SKILL.md").read_text(encoding="utf-8")

    table = advice.split("## 대가 기준 vs 사용자 룰 충돌 처리")[1]
    assert "진입 국면" in table
    assert "매수는 가치, 매도는 추세" in table
    assert "1차 분할 한정" in table


def _weekly_skill() -> str:
    return (SKILLS_ROOT / "weekly-investment-review" / "SKILL.md").read_text(encoding="utf-8")


def test_review_skills_file_results_by_year_and_month() -> None:
    """주간·월간 리뷰도 스냅샷·브리핑처럼 `output/reviews/<yyyy>/<mm>/`에 쌓는다."""
    weekly = (SKILLS_ROOT / "weekly-investment-review" / "SKILL.md").read_text(encoding="utf-8")
    monthly = (SKILLS_ROOT / "monthly-investment-review" / "SKILL.md").read_text(encoding="utf-8")

    assert "output/reviews/<yyyy>/<mm>/<yyyy-mm-dd>_weekly.md" in weekly
    # 주간 파일 날짜는 그 주 일요일 (사용자 결정 2026-10-04)
    assert "그 주 **일요일**" in weekly
    assert "2026-09-20_weekly.md" in weekly
    assert "output/reviews/<yyyy>/<mm>/<yyyy-mm>_monthly.md" in monthly
    # 병합본도 같은 폴더에 둔다 — output/ 루트에 흩어지지 않게
    assert "--proposed output/weekly-review.md" not in weekly
    assert "--prepared-out output/2026-09_merged.md" not in weekly
    assert "_weekly_merged.md" in weekly
    assert "_monthly_merged.md" in monthly


def test_weekly_skill_records_the_notion_overwrite_hazard() -> None:
    """드리프트 가드 — replace_content가 본문 전체를 덮는다는 사실과 백업·검증 순서를 남긴다."""
    skill = _weekly_skill()

    assert "replace_content" in skill
    assert "2026-09-20" in skill
    assert "백업" in skill
    assert "weekly_upsert.py" in skill
    # 쓰기는 update_content로 앵커 + 블록만 넣는다 — 병합 전체 본문을 넘기던 replace_content 시절 지시는 지웠다(2026-10-25).
    assert "항상 병합된 전체 본문" not in skill
    assert "헤딩" in skill


def test_weekly_skill_reads_the_week_daily_digests() -> None:
    """드리프트 가드 — 채점 축 2(브리핑 권고 대비 체결)의 입력 경로와 절 이름을 남긴다."""
    skill = _weekly_skill()

    assert "output/daily-digest/" in skill
    for section in ("룰 리마인드", "시장 상황", "의사 결정 조언", "투자 조언"):
        assert section in skill


def test_weekly_skill_requires_the_next_week_plan() -> None:
    """드리프트 가드 — 다음 주 방향 세 칸이 빠지지 않게 한다."""
    skill = _weekly_skill()

    assert "신규 진입" in skill
    assert "포지션 사이징" in skill
    assert "현금 확보" in skill
    assert "기본 원칙 4" in skill


def test_weekly_skill_records_all_three_notion_command_behaviours() -> None:
    """드리프트 가드 — 2026-09-20 실측 3종과 매칭 규칙을 남긴다.

    매칭 규칙은 2026-10-25 재실측으로 바뀌었다: 평문이 아니라 fetch 표기(불릿 `- ` 포함)로
    매칭하고, 블록 안 부분 문자열도 매칭된다. 헤딩은 `## `와 토글 헤딩 두 형식을 합쳐 센다.
    """
    skill = _weekly_skill()

    assert "insert_content" in skill
    assert "페이지 맨 끝" in skill
    assert "update_content" in skill
    assert "content_updates" in skill
    assert "본문 표기 그대로 매칭" in skill
    assert "부분 문자열도 매칭" in skill
    assert "블록의 맨 앞부터" not in skill
    assert '<toggle heading' in skill
    assert "블록을 지우는 수단은 없다" in skill


def test_daily_digest_marks_importance_inline_instead_of_a_headline_section() -> None:
    """헤드라인 섹션은 섹터별 정리와 같은 내용을 두 번 쓰게 만들었다 (2026-09-21 제거).

    압축을 위 아래로 나누는 대신, 본문에서 중요한 항목에 🔥를 붙여 같은 자리에서 표시한다.
    표시는 ⭐가 아니라 🔥다 — 누적 컨텍스트가 테마 진척 강도에 ⭐/⭐⭐를 쓰고 있어, 같은 기호를
    쓰면 「오늘 중요」와 「테마 진척」이 한 화면에서 구분되지 않는다 (2026-09-21 사용자 결정).
    템플릿과 SKILL.md가 같이 바뀌어야 한다 — 한쪽만 고치면 모델이 없는 섹션을 채우려 든다.
    """
    template = (REPO_ROOT / "template" / "daily_digest.md").read_text(encoding="utf-8")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    # 헤드라인 섹션과 그 선별 단계가 두 파일 어디에도 남아 있으면 안 된다
    assert "헤드라인" not in template, "템플릿에 헤드라인 섹션이 남아 있다"
    assert "헤드라인" not in skill, "SKILL.md에 헤드라인 선별 단계가 남아 있다"
    assert "## 🎯" not in template

    # 대체 규칙: 본문 🔥 강조가 템플릿과 SKILL.md 양쪽에 문서화돼야 한다
    assert "🔥" in template, "템플릿이 🔥 강조 표기를 규정하지 않는다"
    assert "🔥" in skill, "SKILL.md가 🔥 강조 기준을 규정하지 않는다"
    assert "### 2-1단계: 오늘의 중요도 표시(🔥) 선별" in skill

    # 누적 컨텍스트 갱신 룰도 사라진 헤드라인이 아니라 🔥 항목을 입력으로 삼아야 한다
    assert "🔥를 붙인 항목 중" in skill

    # ⭐는 누적 컨텍스트 전용이다. 브리핑의 강조 기호로 되돌아오면 두 층이 다시 섞인다.
    # (금지 문구 안의 ⭐는 남아 있어야 하므로, 기호로 **쓰인** 자리만 본다.)
    assert "- ⭐" not in template, "템플릿이 ⭐를 강조 기호로 쓰고 있다"
    assert "`⭐`는 쓰지 않는다" in template, "템플릿에 ⭐ 금지 사유가 적혀 있지 않다"


def test_analyze_stock_skill_envelope_example_validates():
    module = load_script("analyze-stock", "validate_inputs")
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(r"\*\*입력 봉투\*\*.*?```json\n(.*?)```", skill, re.S)
    assert match, "SKILL.md 9단계에 「입력 봉투」 json 예시 블록이 없다"

    result = module.validate_document(json.loads(match.group(1)))

    assert result["valid"] is True, result["errors"]
    assert result["observations"]["consensus_average"]["kind"] == "estimate"


def test_market_regime_constants_match_my_rules_and_skill() -> None:
    """「시장 국면」 급락 정의는 룰 원문·스크립트 상수·SKILL.md 표가 같아야 한다."""
    module = load_script("daily-digest", "fetch_market_signals")
    rules = (REPO_ROOT / "context" / "my_rules.md").read_text(encoding="utf-8")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert (
        f"그날 종가가 {module.CRASH_SINGLE_DAY_PCT:g}% 이하로 하락했거나, "
        f"그날 종가가 {module.CRASH_DROP_PCT:g}% 넘게 하락하고, 그날을 포함한 {module.CRASH_WINDOW_DAYS}거래일 "
        f"누적 등락률이 {module.CRASH_CUMULATIVE_PCT:g}% 이하인 날"
    ) in rules
    assert f"52주 고점 대비 {module.BEAR_DRAWDOWN_PCT:g}% 이하" in rules
    for name, value in (
        ("CRASH_WINDOW_DAYS", module.CRASH_WINDOW_DAYS),
        ("CRASH_DROP_PCT", f"{module.CRASH_DROP_PCT:g}%"),
        ("CRASH_CUMULATIVE_PCT", f"{module.CRASH_CUMULATIVE_PCT:g}%"),
        ("CRASH_SINGLE_DAY_PCT", f"{module.CRASH_SINGLE_DAY_PCT:g}%"),
        ("BEAR_DRAWDOWN_PCT", f"{module.BEAR_DRAWDOWN_PCT:g}%"),
    ):
        assert f"| `{name}` | {value} |" in skill, name


def test_breakout_regime_ma_matches_my_rules_and_skill() -> None:
    """「매매 규칙 3」의 200일선은 룰 원문·스크립트 상수·daily-digest SKILL.md가 같아야 한다."""
    module = load_script("daily-digest", "fetch_market_signals")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    rule = next(ln for ln in _my_rules().splitlines() if ln.startswith("3. **추세·돌파 매매**"))

    assert f"종가가 {module.BREAKOUT_REGIME_MA_DAYS}일 이동평균선 위인 날에만 매수" in rule
    assert f"| `BREAKOUT_REGIME_MA_DAYS` | {module.BREAKOUT_REGIME_MA_DAYS} |" in skill
    assert "`[매매 규칙 3]`" in skill
    assert "매매 규칙 21" not in skill


def test_moving_average_alerts_match_my_rules_and_skill() -> None:
    """20일선·20주선 알림은 룰 원문(「기술적 분석 규칙 2」)·스크립트 상수·SKILL.md가 같아야 한다."""
    module = load_script("daily-digest", "peak_drawdown")
    stage = load_script("stage-analysis", "stage_scan")
    rules = _my_rules()
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    assert module.MA_20WEEK_DAYS == stage.MA_20WEEK
    assert f"종가가 {module.MA_ALERT_DAYS}일 이동평균선이나 20주선을 돌파하거나 하회하면 종목별로 알린다" in rules
    assert "🔔 20일선 종가" in skill
    assert "🔔 20주선 종가" in skill
    assert "⚠️ 20주선 종가 이탈" not in skill


QUICK_BRIEF_SECTIONS = ("### 🚦 시장", "### 📊 보유", "### 👀 관심", "### 🎯 트리거", "### 📏 룰 자동 판정", "### 📰 특이사항", "**한 줄:**")


def test_quick_brief_output_follows_its_template() -> None:
    """출력 양식의 정본은 `template/quick_brief.md` — SKILL.md는 그 파일을 가리키고 양식을 다시 적지 않는다."""
    skill = (SKILLS_ROOT / "quick-brief" / "SKILL.md").read_text(encoding="utf-8")
    template = (REPO_ROOT / "template" / "quick_brief.md").read_text(encoding="utf-8")

    assert "template/quick_brief.md" in skill
    positions = [template.index(section) for section in QUICK_BRIEF_SECTIONS]
    assert positions == sorted(positions)
    assert "### 📊 보유" not in skill


def test_quick_brief_scores_held_stock_tranches_with_turn_scan() -> None:
    """보유·트리거 종목의 「고개 들기」는 quick-brief도 turn_scan으로 일괄 채점한다 — StockEasy 없이.

    2026-11-16 삼양식품 B2: 가격 조건은 충족했는데 quick-brief가 turn_scan을 금지해
    「고개 들기 미확인」으로만 나갔고, 충족 확정은 저녁 daily-digest에서야 났다.
    2026-11-23: 과거 일봉은 금융위만(`--official`), 오늘 종가는 네이버(`--price`) — 사용자 결정.
    """
    skill = (SKILLS_ROOT / "quick-brief" / "SKILL.md").read_text(encoding="utf-8")
    step3 = skill.split("## 3. 트리거 대조")[1].split("## 4.")[0]

    assert "stage-analysis/scripts/turn_scan.py" in step3
    assert "--official" in step3 and "--price" in step3
    assert "고개 들기" in step3 and "보유_트리거.md" in step3
    forbidden = skill.split("**금지:**")[1].split("\n\n")[0]
    assert "turn_scan.py" not in forbidden


def test_discretionary_tranche_gets_its_own_buy_verdict() -> None:
    """사용자 재량 차수도 공통 조건이 종가로 전부 통과하면 「🟢 재량 가능」으로 드러난다.

    2026-12-01 대덕전자 2차(재량 · 평단 위 · 밸류 상한 +44% 여유)는 quick-brief 판정표의
    가격·국면·하락일·고개 들기 어디에도 맞지 않아 「해당 없음」으로 빠졌고, daily-digest도
    「매수 조건 전부 충족」만 🟢로 올려 ① 다음 거래일 할 일에서 누락됐다.
    """
    quick = (SKILLS_ROOT / "quick-brief" / "SKILL.md").read_text(encoding="utf-8")
    step3 = quick.split("## 3. 트리거 대조")[1].split("## 4.")[0]
    template = (REPO_ROOT / "template" / "quick_brief.md").read_text(encoding="utf-8")
    trigger_block = template.split("### 🎯 트리거")[1].split("### 📏")[0]
    digest = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    step132 = digest.split("### 1-3-2단계")[1].split("\n### ")[0]

    for text in (step3, trigger_block, step132):
        assert "🟢 재량 가능" in text
    assert "평단" in step3 and "밸류 상한" in step3
    assert "밸류 상한" in step132 and "①" in step132


def test_quick_brief_template_market_table_matches_the_script_columns() -> None:
    """모델은 템플릿 표 열을 그대로 채운다 — 스크립트가 낸 이평선 열이 템플릿에 없으면 브리핑에서 빠진다."""
    quick = load_script("quick-brief", "brief_prep")
    template = (REPO_ROOT / "template" / "quick_brief.md").read_text(encoding="utf-8")
    script_header = quick.render_market({"indices": {}, "errors": []})[0]

    template_header = next(line for line in template.splitlines() if line.startswith("| 지수 |"))

    assert template_header == script_header
    assert "| 5일선 |" in template_header and "| 60일선 |" in template_header


def test_quick_brief_market_thresholds_match_the_daily_digest() -> None:
    """두 스킬이 같은 날 다른 국면을 내지 않도록 임계값을 묶는다."""
    quick = load_script("quick-brief", "brief_prep")
    digest = load_script("daily-digest", "fetch_market_signals")

    assert quick.PEAK_WINDOW == digest.MARGIN_CALL_PEAK_WINDOW
    assert quick.CORRECTION_DRAWDOWN_PCT == digest.MARGIN_CALL_MIN_DRAWDOWN_PCT
    assert quick.BREAKOUT_MA_DAYS == digest.BREAKOUT_REGIME_MA_DAYS
    assert quick.ACCOUNT_RULE1_MA_DAYS == digest.MDD_RELEASE_MA_DAYS
    for name in ("BEAR_DRAWDOWN_PCT", "CRASH_WINDOW_DAYS", "CRASH_DROP_PCT", "CRASH_CUMULATIVE_PCT",
                 "CRASH_SINGLE_DAY_PCT",
                 "VOLATILE_DAY_PCT", "VOLATILE_WINDOW_DAYS", "VOLATILE_DAY_TRIGGER"):
        assert getattr(quick, name) == getattr(digest, name), name


def test_daily_digest_market_section_leads_with_verdict_and_tables() -> None:
    """드리프트 가드 — 「🚦 시장 상황」은 한줄 판단을 맨 위에 두고 지수·체온 표 두 개로 쓴다 (2026-12-02).

    시장 전체 규칙 판정은 지수 표에만 둔다 — ④ 계좌·룰 점검에 「레버리지 규칙 3」 행이 돌아오면 두 곳이 어긋난다.
    """
    template = (REPO_ROOT / "template" / "daily_digest.md").read_text(encoding="utf-8")
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")
    market = template[template.index("## 🚦 시장 상황"):template.index("## 의사 결정 조언")]

    assert market.index("**대응:") < market.index("| | KOSPI | KOSDAQ |")
    assert "| 지표 | 값 | 전일 | 판정 |" in market
    for row in ("200일선 (매매 규칙 3)", "3일선 (계좌 규칙 1)", "레버리지 규칙 3"):
        assert f"| {row} |" in market
    decision = template[template.index("**④ 계좌·룰 점검**"):]
    assert "| 레버리지 규칙 3 |" not in decision
    assert "한줄 판단 2줄 + 표 2개" in skill


def test_daily_digest_documents_subagent_delegation() -> None:
    skill = (SKILLS_ROOT / "daily-digest" / "SKILL.md").read_text(encoding="utf-8")

    # 2026-12-04: 트리거 점검·공시 보강·누적 갱신은 서브에이전트가 한다
    assert "### 서브에이전트 위임" in skill
    for bundle in ("**A 트리거**", "**B 공시**", "**C 누적**", "**D 이미지**", "**E VKOSPI**"):
        assert bundle in skill
    # turn_scan은 한 에이전트 안에서만 순차로 — 네이버 429·StockEasy 한도
    assert "A 한 에이전트 안에서만, 순차로" in skill
    # 서브에이전트는 메인 메모리를 못 본다
    assert "메모리의 종목별 예외는 메인이 붙인다" in skill
    # 계좌·시장 게이트는 메인 판정 (12/04 검증에서 A가 해제된 매수 중단을 적용)
    assert "**A는 종목 조건만 채점한다.**" in skill
    # 위임 수단이 없는 클라이언트(Codex 등)도 같은 절차를 끝낼 수 있다
    assert "위임 수단이 없는 클라이언트는 각 절을 메인이 그대로 수행한다" in skill
    assert "메인 에이전트가 직접 한다" not in skill
    # 이미지 판독도 옆 파일에 쓰고 링크 요약과 같은 스크립트가 raw에 넣는다
    assert "`61024.jpg` →\n`61024.summary.md`" in skill
    assert "raw를 직접 고치는 서브에이전트는 B 하나다" in skill


def test_downside_blocked_tolerance_matches_rule_and_skill_text() -> None:
    """「하방이 막힌」 허용폭(2026-12-11 개정)은 스크립트 상수·룰 원문·SKILL.md가 같은 값을 말해야 한다."""
    module = load_script("analyze-stock", "valuation_decision")
    assert module.DOWNSIDE_BLOCKED_TOLERANCE == pytest.approx(0.10)

    rules = (REPO_ROOT / "context" / "my_rules.md").read_text(encoding="utf-8")
    skill = (SKILLS_ROOT / "analyze-stock" / "SKILL.md").read_text(encoding="utf-8")
    template = (REPO_ROOT / "template" / "stock_analysis.md").read_text(encoding="utf-8")
    phrase = "현재가 대비 -10% 이내"
    assert phrase in rules
    assert phrase in skill
    assert "하방 ≤ 10%" in skill
    assert "하단목표가 ≥ 현재가 × 0.9" in template
