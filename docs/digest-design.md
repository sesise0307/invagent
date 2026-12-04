# Daily Digest Design Notes

Design notes behind the `daily-digest` pipeline: prep, archive layout, triggers, portfolio snapshot and peak drawdown. The procedure lives in `daily-digest/SKILL.md`; read this before changing one of its scripts or the archive layout. Image and link fetching are in `docs/telegram-fetch.md`.

## Prep and briefing archive

`uv run invagent daily-prep` (`src/invagent/daily_prep.py`) is the single entry point for the
briefing's independent prep steps — market signals, the DART filing match and, when today's snapshot
already exists, the peak-drawdown scan. They do not depend on each other, so they run
concurrently and print as one block in a fixed order instead of costing a separate command each.
Every step stays non-blocking exactly as its SKILL.md section requires: a failed step leaves its
section with a reason and the command still exits 0. Each step has a `STEP_TIMEOUT` of 300 s, sized from
StockEasy's shared 8 s pacing (16 paced requests at the 12-holding cap plus one exhausted retry run,
~250 s; the arithmetic is in the constant's comment). A step that times out keeps whatever it had
printed under a `(시간 초과 — 부분 출력)` label instead of the old truncated exception
text, whose 200 characters were all command path. `--snapshot` runs the drawdown step only if
that file is already there, so a first run skips it (the snapshot is created later, in step 1-3)
and a same-day re-run picks it up. The per-step commands stay documented in the skill for
re-running one step alone, and each section remains the authority on how to read its output.

The `daily-digest` skill builds one briefing a day out of every daily input —
saved Telegram messages, market signals, the portfolio snapshot, peak drawdown
and account MDD — which is why it is not named
after Telegram. It owns everything under `output/daily-digest/`, which was
`output/telegram-daily/` until the skill was renamed. `output/` is gitignored, so
that directory moved on disk rather than in a commit: a checkout that predates the
rename still has the old name, and `find_mentions` will report an empty archive
until it is moved. `uv run invagent fetch-messages` writes the raw export to
`raw/<yyyy-mm-dd>_raw.md`; the finished briefing goes to
`<yyyy>/<mm>/<yyyy-mm-dd>.md`, the rolling cross-day index to
`monthly_context.md`, and the full text of each running theme to
`themes/<slug>.md`, with sub-bullets older than 30 days rolled off to
`themes/archive/`. The index and theme files are the accumulated memory that
`analyze-stock` searches, so they are appended to and rolled off, never rewritten
from scratch. At the end of a run the skill deletes every raw file except today's
and every dated media and link directory except today's (`raw/`, `media/` and `links/`
only, `-maxdepth 1`); nothing outside those three directories is ever deleted. Market
indices come from `.agents/skills/daily-digest/scripts/fetch_market_signals.py`,
which reads the StockEasy market endpoints through `invagent.datafeed.stockeasy`; the module owns
the rule verdicts (leverage rule 3, the drawdown ladder, the margin-call climax), not the fetch.

## Holding triggers and breakout watch

Holding-specific buy and sell triggers — add-on tranches, lifted buying freezes, user-confirmed stops,
trend-exit lines, remaining profit-taking, earnings-based invalidation — live in
`output/watchlist/보유_트리거.md`. `analyze-stock` step 11 and user-confirmed briefing decisions register
them, and `daily-digest` step 1-3-2 checks every entry each day against `turn_scan`/`stage_scan` closes
and reports sells before buys in the decision section; holdings without their own triggers are skipped. The average-cost lines in that file (quantity, average, 「매매 규칙 6」 -8/-12/-15% lines with 30%/30%/rest quantities, 「매매 규칙 10」 cushions and the +5% floor; the +8% watch line for index ETFs) sit in a `<!-- holding-sync name="…" -->` block per holding that `sync_holding_triggers.py` rewrites from the day's snapshot, never lowering an existing -8/-12/-15% sell line (「매매 규칙 7」); the +5% floor follows the average, as 「매매 규칙 10」 defines it, so it matches the snapshot's rule check (user decision 2026-12-04 — a few tens of won of sheet-average noise are accepted). It was added on 2026-12-04 after a 심텍 add-on buy left the old average in the section title, the common entry condition and the tranche table while only the sell table was updated by hand; the script cannot rewrite free text, so it reports every line outside the block that still carries the old average. Non-held buy candidates sit in `output/watchlist/매수_트리거.md` (renamed from `돌파선_감시.md` on 2026-10-28:
the entry condition is not always a breakout — pullback windows, price caps and event pre-accumulation sit
there too), which step 1-3-3 re-scans each day with `turn_scan` closes against the condition written on each entry;
a candidate moves to `보유_트리거.md` on its first fill; a sector group
defined there (조선·엔진, user decision 2026-10-04) needs its sector confirmation as well as the breakout. The
file is gitignored working data; its price lines come from the report's target range as of a stated
date, so the briefing flags them for recalculation once they age. Sector weight has no cap: the user
removed 「매매 규칙 16·17」 on 2026-11-01 and sizes sectors by discretion, so step 8 of `analyze-stock`
states sector overlap as a fact, not as a reason to shrink a position.

## Rule rationale moved out of my_rules.md (2026-11-01)

`context/my_rules.md` keeps only the operative text. The reasons behind it live here:

- 「매매 규칙 6」 narrowed from -15%/-20% on 2026-10-21 and applied to existing holdings: a three-year
  closing-price backtest over about 190 names found this pair the most stable for both entry paths;
  -8~-10% full stops were rejected for noise stops.
- 「매매 규칙 7」: lowering a line during a crash defeats the reason it was set in advance.
- Closing-price basis: an intraday spike that fires a stop defeats the plan; 「레버리지 규칙 3」 counts ±5% on
  closes for the same reason.
- 「계좌 규칙 1」 index ETF exception: a -15% account drawdown usually coincides with an index crash, and buying
  the index there does not add single-stock risk.
- 「계좌 규칙 1」 release is the user's 2026-11-01 decision: either index closing above its 3-day average. It was
  not backtested. `fetch_market_signals.mdd_release` judges it; `peak_drawdown.update_mdd_state` holds the
  re-trigger state, so only a downward close across a line after release starts a new trigger.

## Crash regime: single-day drop (2026-11-20)

「시장 국면」 급락 = 조정·약세이면서 **그날 종가 -5% 이하**(`CRASH_SINGLE_DAY_PCT`), 또는 그날 -3% 초과 하락 +
3거래일 누적 -8% 이하. 11/06 A안(3일 누적)은 이틀 반등 뒤 하루 급락을 놓쳤다 — 2026-11-20 KOSPI -5.21%·KOSDAQ -5.71%가
3일 누적 -2.0%·-0.7%로 🔴 약세였고, 직전 1년 KOSPI 07/13 -8.95%도 급락이 아니었다(사용자 지적). 단일일 줄을 OR로 더해
발동이 KOSPI 12→19일 · KOSDAQ 9→15일. -5%는 「레버리지 규칙 3」 ±5% 변동일과 같은 선이다. `quick-brief`의
`brief_prep.regime`도 같은 상수로 판정하고 `test_agent_configuration`이 두 스크립트 상수를 묶는다.

## Portfolio snapshot and dated layout

The Telegram daily briefing also reads the user's live holdings from the Google
Sheets file `주식 포트폴리오` (sheet `포트폴리오`) through the connected Google Drive plugin's
formatted range reads (the collection procedure is owned by `market-data`), parses it with
`.agents/skills/daily-digest/scripts/extract_portfolio.py`, and stores the
snapshot in `output/portfolio/<yyyy>/<mm>/<yyyy-mm-dd>.md`. `analyze-stock` and `advice` read
the latest snapshot instead of re-fetching the sheet. The briefing itself always re-fetches the
sheet and overwrites today's snapshot, even when the file exists (user decision 2026-11-09): a
morning snapshot missed that day's ESS sale and the briefing's cash had to be patched by hand. `output/` is gitignored, so
portfolio data never enters the repository.

Snapshots and briefings share one dated layout, `<root>/<yyyy>/<mm>/<yyyy-mm-dd>.md`,
because one file a day in a single directory grew past what a listing can be read in.
`src/invagent/core/archive.py` owns it: `dated_path` builds the path, `dated_files`
lists every dated file under a root oldest first (skipping backups, CSV dumps and any
file whose date disagrees with its folders), and `archive_root` climbs from a dated
file back to its root — `peak_drawdown` reads the whole snapshot history and keeps
`.peak_drawdown_state.json` there, not in the month folder, and `find_mentions` walks
the briefings through `dated_files`. Both trees used to be flat — snapshots straight
under `portfolio/`, briefings in one folder per month — until 2026-10-04; since `output/` is gitignored
they were moved on disk and the paths quoted inside reports, briefings, the index and
theme files were rewritten in the same pass. The daily `raw/`, `media/` and `links/`
directories keep their flat names, because step 7 deletes everything but today's.
Weekly and monthly reviews follow the same folders under `output/reviews/<yyyy>/<mm>/`:
`<yyyy-mm-dd>_weekly.md` keyed by the week's Sunday (user decision, 2026-10-04) and `<yyyy-mm>_monthly.md` keyed by the
reviewed month, each with its `_merged.md` Notion body beside it.

## Peak drawdown and account MDD

`extract_portfolio.py` grades holdings on the **average-cost** axis only, so a
position that ran up and then rolled over stays silent while it is still in
profit. `.agents/skills/daily-digest/scripts/peak_drawdown.py` adds the
**peak** axis: it reads the snapshot that script just wrote, computes each
holding's drawdown from its highest close over the last 250 trading days, and
flags the -10 / -15 / -20 / -30% bands that map to 「기본 원칙 3」·「매매 규칙 10」. A second
axis, the highest `현재가` recorded across past snapshots, is printed beside it
but is alert-only: that price is the Sheet's collected (intraday/delayed) quote,
and `context/my_rules.md` 「적용 방법」 bars it from triggering any rule, so the
script labels its hits 「기록 낙폭 경보(시트 수집가 기준 · 발동 판정 아님)」 and
only the 52-week close axis drives band responses (user decision, 2026-09-09/09-28). The same run
derives the account MDD of 「계좌 규칙 1」 from the balance line of every past
snapshot in `output/portfolio/`, noting that this peak covers only the snapshot
window and is not adjusted for deposits or withdrawals. Today's balance is not
that line but cash plus each holding's quantity times its regular-session close
from the bars already fetched for the 52-week axis; a holding whose bars failed
keeps its snapshot valuation. Past peaks stay as recorded (user decision,
2026-10-28: only today is re-priced, so no extra fetches for sold names).

The Sheet's `현재가` is no longer trusted at all (user decision, 2026-10-28): on
10/28 it first lagged the day's +6.6% rally (balance ₩478.9M, MDD -15.6%) and,
once refreshed, carried after-hours quotes (SK하이닉스 1,507,000 vs a 1,487,000
close). `extract_portfolio.py` therefore keeps only quantity, average cost and
cash from the Sheet and re-prices every holding at its last regular-session close
through `invagent.datafeed.daily` before grading the rules, rewriting price,
valuation, return, weight and the balance line, and naming any holding it could
not price. The 0.5% truncation guard still compares Sheet values with each other,
before re-pricing. That rule's responses —
clearing leverage and holding 30% cash at -10%, a five-session buying freeze and
a rule-violation review at -15% — cannot be prepared after the band is already
hit, so the script prints the balance that triggers each un-hit band and the
distance left to it every day, and raises a `⚠️⚠️ 임박` warning once the account
comes within `ACCOUNT_MDD_WARN_MARGIN_PP` (2.0 percentage points) of the next
band; a warned day promotes 「계좌 규칙 1」 to the briefing's rule reminder even
though nothing has triggered yet. The warning's action text lives in
`ACCOUNT_MDD_ACTION`, summarised from `context/my_rules.md`, and a test asserts
both against the rule file so the two cannot drift apart. Per-holding bands warn
the same way on both axes: a holding within `DRAWDOWN_WARN_MARGIN_PP` (2.0
percentage points, tuned separately from the account margin because the band
spacing differs) of its next band is listed under `⚠️ 임박` with the **price**
that trips it, and the table's alert column shows the approaching band only when
no band has actually triggered, so an approach never masks a live one. Both
margins compare on the drawdown rounded to the displayed decimal — -12.969%
prints as -13.0%, which reads as 2.0 points from -15%, and withholding the
warning over the unrounded 2.031 would contradict the table; this is the same
class of mismatch `BAND_EPS` exists to prevent. `--append` writes the
result back into the snapshot, replacing its own section so reruns stay
idempotent. Daily bars come from the same `invagent.datafeed.daily.fetch_daily_bars` as
`stage-analysis`, and a holding measured on the Naver fallback is named in the section; ticker resolution
goes through `invagent.datafeed.tickers` — neither is reimplemented, and neither skill reaches
into the other's script directory any more. The peak
window and the band list are this skill's own operating choices and live as
constants at the top of the script; the band-to-rule mapping is documented in
`daily-digest/SKILL.md` step 1-3-1, and the two must change together.
Because the -15% band is measured from the peak while 「매매 규칙 6」's -15% full exit is
measured from average cost, the skill is required to keep the axes apart.
Names the StockEasy search cannot resolve (a new listing, or a sheet label that
differs from the official name) are pinned in the tracked
`context/ticker_overrides.md` as `종목명 = <6-digit code>` lines, which the script
consults before the API.

The same script reports a **second peak axis that needs no network**: for each
holding it takes the highest `현재가` ever recorded in a parseable snapshot under
`output/portfolio/` and measures today's drawdown from that, against the same
band list. The 250-day axis answers "how far has this stock fallen in the
market", including a peak formed before the position existed; this one answers
"how much has the position given back since I started recording it", which is
the axis a trailing stop actually sits on — on 2026-09-03 SK하이닉스 was -45.3%
on the market axis but only -8.4% on the record axis. Both axes are labelled
wherever they appear and are never summed under one rule number, because the
sheet's `현재가` is a collection-time quote rather than an official close and the
two therefore do not reconcile arithmetically. The scan reuses `parse_holdings`
per snapshot file and skips any file it cannot parse (an earlier hand-written
snapshot has a different table shape), so one odd file cannot take the axis
down. Its known limits — the peak only covers the snapshot window on disk, and a
position sold and later rebought is not distinguished from one held throughout —
are printed as a footnote in the section itself. Renaming the section title
requires adding the old title to `LEGACY_SECTION_TITLES` so `--append` strips it;
`output/` is gitignored, so already-written snapshots can only be migrated by the
code that rewrites them.

## DART filings beyond Telegram

The user forwards DART filings to Telegram but misses many, so step 1-5 4) — which pulls the body of every
filing that reached the raw through the OpenDART MCP — saw only what was forwarded. Step 1-5 5)
(`daily-digest/scripts/dart_scan.py`, user decision 2026-10-26) lists every filing from the last briefing
day (inclusive, so an evening filing after that briefing is not lost; capped at 14 days) to today through
`invagent.datafeed.opendart`, keeps the companies in the latest snapshot, `context/interested_stocks.md` and the 「감시 대상」 table and the `## 종목명 (티커)` sections of
`output/watchlist/매수_트리거.md` (added 2026-10-26; per-name sections since 2026-10-28, after 하나마이크론 sat
only in its own section and was missed; the sector-group table is not a watch list; preferred
shares matched on the common code), and marks a filing whose receipt number already appears in
today's raw or link files as forwarded. The list comes from one paginated `list.json` sweep instead of a
per-company MCP call because thirty-odd daily MCP lookups were the agent's to skip and could not be tested;
the MCP still serves every body. The notable/routine split mirrors the `quick-brief` notable-filing list.

## Subagent delegation (2026-12-04)

The briefing ran out of main-agent context before it finished: the buy-candidate check stopped at 27/62
on 2026-12-01 and halfway on 2026-12-04. The bulk came from material the main agent only relays — the two
trigger files (118KB and 58KB on 12/04), about sixty `turn_scan` outputs, OpenDART MCP responses, and the
theme files rewritten in step 6. The user chose to hand three bundles to subagents that write files and
return a fixed shape: A (steps 1-3-2 items 1–6 and 1-3-3, in the background, returning the ①②③ rows), B
(step 1-5 4)·5), the OpenDART enrichment), and C (step 6). Classification and advice stay in the main agent,
because that is the judgement the briefing exists for. Three constraints come from incidents rather than
taste: `turn_scan` runs only inside A and in order, because parallel runs hit Naver 429 and share the
StockEasy login budget; only one actor edits the raw at a time, so image reading finishes before B starts;
and the main agent pastes the per-stock exceptions from its own memory into A's prompt, because a subagent
cannot see them and the deferred-sell and discretionary-plan decisions live there. Step 1-5 4) said
"the main agent does this itself" since 2026-10-16 (b5a8ce9) without a recorded reason; subagents in Claude
Code reach the MCP, so it moved into B.

The first verification run (2026-12-04, on copies of that day's files) matched the main agent's tables
on every price, line and candidate verdict, but bundle A demoted two 🟢 candidates by reading the
`[계좌 규칙 1]` ❌ line as an active buying freeze — the freeze had been lifted on 11/10, and that memory
was not among the entries pasted into its prompt. Account- and market-level gates therefore stay with the
main agent, which holds the memory and the step 1-1/1-3-1 outputs; A scores stock conditions only.

Two more bundles followed after the run checked out. D reads the Telegram images: it writes each reading
beside the image as `X.summary.md`, and `apply_link_summaries.py` — whose image block has the same
`> 파일:` + marker shape as a link block — puts it in the raw together with the link summaries, so no
subagent edits the raw except B. E collects VKOSPI through the browser; the page text cost about 80k
tokens in the verification run and the briefing needs one line back.
