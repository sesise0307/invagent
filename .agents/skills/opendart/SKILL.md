---
name: opendart
description: >
  OpenDART MCP를 통해 한국 상장기업의 공시·재무·지배구조·사업보고서 정보를 조회하는 스킬.
  DART 공식 데이터(연결·지배주주 귀속 기준) 기반이다. 사용자가 특정 기업의 실적·재무·공시·
  주주·배당·지배구조 등을 자세히 알고 싶어 하면 반드시 이 스킬을 사용하라.
  다음과 같은 상황에서 트리거하라:
  - "OO 최근 실적/재무 받아와", "OO 매출·영업이익 어때", "OO 분기 실적 추이"
  - "OO 공시 뭐 떴어", "OO 사업보고서 내용", "OO 감사의견"
  - "OO 최대주주/지분구조", "5% 대량보유 누구야", "OO 지배구조보고서"
  - "OO 배당 얼마", "자사주 샀어?", "밸류업 계획 있어?"
  - "OO 주총 안건/결과", "유상증자/CB 희석 얼마", "OO 수주 땄어?"
  - "OO 합병/인수 했어?", "OO 횡령·중대재해 사건", "최근 사고 터진 기업"
  - "OO 분기보고서 주석 봐줘", "영업외손실 원인 뭐야", 도구가 값을 안 주는 공시 본문
  - 종목 트랙킹·텔레그램 브리핑 중 펀더멘탈 교차검증이 필요할 때
---

# OpenDART 조회 스킬

한국 상장기업의 공시·재무·지배구조·사업보고서를 DART 공식 데이터로 조회한다.
도구는 `opendart` MCP 서버가 제공하고, MCP가 주지 않는 본문은 아래 「원문」 스크립트로 읽는다.
추정·웹검색이 아닌 **공식 공시 원문 기반**이 핵심 가치다.

---

## 접속 확인

`opendart` MCP 서버의 도구를 사용한다. 먼저 현재 클라이언트에서 서버와
`company` 도구를 사용할 수 있는지 확인한다. 도구가 지연 로딩 상태면 사용
가능한 도구 검색/로드 기능으로 필요한 도구를 한 번에 불러온다.

서버가 없거나 인증되지 않았으면 웹 검색으로 대체하지 말고 로컬 MCP 설정
누락을 보고하고 `docs/agent-setup.md`의 설정 절차를 안내한다. 엔드포인트와
API 토큰은 사용자별 Claude/Codex 설정에만 저장하고 저장소 파일이나 응답에
노출하지 않는다. 토큰 발급은 <https://opendart.fss.or.kr>, 공시 원문 확인은
<https://dart.fss.or.kr>를 사용한다.

---

## 작동 방식

**1단계 — 항상 `company`로 시작한다.** 회사명/ticker/corp_code를 식별하고 ticker·corp_code를
확정한 뒤 최근 공시 인덱스를 훑는다. 상장사 전용이며 exact 매치만 자동 확정된다.

**2단계 — 의도에 맞는 도구를 호출한다.** 아래 표에서 고른다. 대부분 도구는 `scope` 파라미터로
상세 수준을 조절한다(`summary` 기본). 기간이 필요하면 `start_date`/`end_date`(YYYYMMDD) 또는
`year`/`years`/`lookback_months`를 쓴다.

**3단계 — 출처를 명시한다.** 응답의 Evidence/rcept_no를 인용한다. 숫자를 추정으로 덮어쓰지 말고
도구가 준 값을 그대로 전달한다. `proxy_advise_before_meeting`의 의결권 decision 컬럼은
**그대로 제시**하고 안건명 키워드만 보고 자체 판단으로 뒤집지 않는다.

요청이 모호하면(어느 기업인지, 무엇을 알고 싶은지) 먼저 물어라.

---

## 도구 레퍼런스

도구 표시 이름은 클라이언트에 따라 접두사가 달라질 수 있다. 아래 표의 기본
도구 이름으로 찾는다. `company` 외 대부분 `company` 인자를 받는다.

### 식별 · 진입점
| 도구 | 용도 | 핵심 scope/인자 |
|---|---|---|
| `company` | 기업 식별 + 최근 공시 인덱스. **모든 조회의 시작점** | query, max_recent_filings, start/end_date |
| `evidence` | rcept_no → 공시일·소스·뷰어 URL. 인용 출처 확인 (API 호출 없음) | rcept_no |

### 재무 · 실적
| 도구 | 용도 | 핵심 scope/인자 |
|---|---|---|
| `financial_metrics` | 재무 펀더멘탈 + 회계 risk. 듀퐁·FCF·NWC·이자보상배율·감사의견 자동 산출 | scope: summary / yearly / quarterly / yoy / qoq / audit_opinion |

- **연간 실적**: `scope=summary`(직전 사업연도) 또는 `yearly`(N년 추이, `years`).
- **분기 실적·추이**: `scope=quarterly`(최근 12분기 standalone + QoQ·YoY). 최신 분기 포함.
- **전년 대비 alert**: `scope=yoy`. **감사의견 3년**: `scope=audit_opinion`.
- 금융사(은행·지주)는 매출액 계정이 없어 영업이익·순이익 기준으로 해석한다.

### 주주환원 · 지분 · 지배구조
| 도구 | 용도 | 핵심 scope |
|---|---|---|
| `dividend` | 실지급·확정 배당(DPS·배당성향·시가배당률·추이). 미래 정책 아님 | summary / detail / history |
| `treasury_share` | 자사주 취득·처분·소각. 결정(사전)↔결과(사후) 매칭 | summary / annual |
| `value_up` | 밸류업 계획·주주환원 **미래 약속**(ROE/PBR/배당 목표) | summary / plan / commitments / timeline |
| `ownership_structure` | 최대주주·특수관계인·5% 대량보유 + 공동보유자 분해 | summary / major_holders / blocks / control_map / changes |
| `corp_gov_report` | 기업지배구조보고서 15개 지표 O/X (2026~ KOSPI 의무) | summary / metrics / principles / filings / timeline |

### 주주총회
| 도구 | 용도 | 핵심 scope |
|---|---|---|
| `shareholder_meeting_notice` | 주총 소집공고(사전): 안건·이사후보·보수한도·정관변경 | summary / board / compensation / aoi_change / prov_financials |
| `shareholder_meeting_results` | 주총 의결 결과(사후): 안건별 가결/부결 + 찬반율 | meeting_type: auto/annual/extraordinary |
| `proxy_advise_before_meeting` | 주총 전 안건별 의결권 권고(FOR/AGAINST/REVIEW). **decision 그대로 제시** | meeting_type, vote_style, check_audit_history |

### 경영권 · 자본거래 · M&A
| 도구 | 용도 | 비고 |
|---|---|---|
| `proxy_contest` | 경영권 분쟁·위임장·소송·5% 행동주의 시그널 | summary/fight/litigation/signals/timeline/vote_math |
| `dilutive_issuance` | 유상증자·CB·EB·BW·감자 — 잠재 희석률·3자배정·refixing | lookback_months |
| `order_contracts` | 수주(단일판매·공급계약): 계약금액·**매출액 대비%**·상대방 | 적자기업 미래 매출 가시성 |
| `corporate_deals` | 지분 인수·매각(타법인주식): 계열 출자·일감몰아주기 | include_details, details_limit |
| `corporate_restructuring` | 합병·분할·주식교환: 합병비율·매수청구가·상대방 재무 | — |

### 리스크
| 도구 | 용도 | 비고 |
|---|---|---|
| `risk_events` | 중대재해·횡령·배임·생산중단·영업정지 | `company` 공백 시 **시장 전체 최근 30일 스캔** |

### 원문 — MCP 도구가 주지 않는 본문

도구가 값을 주지 않으면 「확인 안 됨」으로 끝내기 전에 공시 원문에서 찾는다. 정기보고서 주석(금융수익·원가
분해, 외화 자산·부채, 복합금융상품 조건), 임원 소유상황보고서의 취득 단가, 본문 도구가 없는 공시(신규시설투자·
해명공시·임상결과)가 대상이다. `company`가 준 접수번호를 넘긴다.

```bash
uv run python .agents/skills/opendart/scripts/fetch_document.py <접수번호> --find "<항목명>" [--find ...] [--context 3]
```

- 전문은 `output/.dart/<접수번호>.txt`에 저장되고, 출력은 저장 경로·줄 수와 `--find`가 고른 줄(저장 파일 기준
  줄번호)뿐이다. 표는 한 행이 한 줄, 셀은 ` | `로 갈린다. 주변이 더 필요하면 저장 파일을 그 줄번호 범위로 읽는다.
- 종료 코드 `1`이면 stderr의 사유를 그대로 남긴다(`013` 접수번호 오류, 키 없음 등). 키는 `OPENDART_API_KEY`(`.env`)다.
- ⚠️ **분기·반기보고서 주석의 손익 표는 누적이다.** 3Q 단독 = 3Q 보고서 누적 − 반기보고서 누적. 두 원문을 다
  받아 빼고, 그 합이 손익계산서의 「3개월」 열과 맞는지 대조한다(2026-12-02 파마리서치 3Q 영업외 -184.82억원이
  원 단위까지 일치했다).
- 인용은 접수번호 + 주석 번호·제목으로 한다. 빼서 만든 분기 단독 값은 자체 계산임을 밝힌다.

---

## 예시

**예 1 — 최근 실적:**
"에이피알 최근 실적 받아와"
→ `company("에이피알")`로 식별 → `financial_metrics(scope=summary)`(연간) + `financial_metrics(scope=quarterly)`(최신 분기 추이). 매출·영업이익·OPM·ROE + 분기 YoY를 표로, Evidence rcept_no 인용.

**예 2 — 지배구조:**
"삼성전자 최대주주랑 5% 대량보유 누구야"
→ `company` → `ownership_structure(scope=summary)`. 공동보유자 분해 포함, `co_holders_verified=False`면 원문 대조 권고.

**예 3 — 시장 스캔:**
"최근 사고·횡령 터진 기업 알려줘"
→ `risk_events()` (company 공백) → 최근 30일 시장 전체 중대재해·횡령·배임 스캔.

**예 4 — 자본거래:**
"OO 유상증자나 CB로 희석 얼마나 됐어"
→ `company` → `dilutive_issuance()`. 5종 통합 + 잠재 희석률, `ownership_structure` 교차검증 권장.
