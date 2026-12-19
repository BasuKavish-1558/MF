# MF Analyzer — project brief

Single-user, local Python app. Reads a personal mutual-fund tracking workbook (Excel / Google
Sheet export), cleans messy data, fetches live NAVs from AMFI / mfapi.in, and shows a Streamlit
dashboard with analytics and optional AI features. Indian market, INR, Indian number formatting.

## Layers (build strictly in order; a layer may only depend on layers below it)

| Layer | Name | Scope | Folder |
|---|---|---|---|
| L0 | Foundation | skeleton, deps, config, shared utils, this file | `core/utils.py`, `config/` |
| L1 | Ingestion | workbook → clean `transactions_df` + `funds_meta_df` | `ingest/` |
| L2 | Validation | detect data issues, user overrides | `quality/` |
| L3 | Reference data | AMFI scheme master, NAV history cache (SQLite), scheme matcher | `refdata/` |
| L4 | Core model | units, FIFO lots, holdings, portfolio time series | `core/` |
| L5 | Analytics | returns/XIRR, risk, groups, benchmark, costs, tax, exit load, projections, SIP, flags | `analytics/` |
| L6 | AI | provider interface, clustering, cleanup, Q&A, summary | `ai/` |
| L7 | Presentation | Streamlit pages, filters, charts (figure builders in `viz/` from L8) | `app/`, `app/pages/`, `app/components/`, `viz/` |
| L8 | Export | Excel / PDF | `export/` |
| L9 | Testing | full test suite (every layer also ships its own tests) | `tests/`, `tests/fixtures/` |

Other folders: `config/` (YAML settings, tax rules, benchmarks), `data/` (local cache, overrides,
the user's workbook; git-ignored).

### Current layer status
- [x] L0 Foundation
- [x] L1 Ingestion
- [x] L2 Validation
- [x] L3 Reference data
- [x] L4 Core model: ACCEPTED (9 sheet issues explained). Unit reconciliation is 45 of 54 within 0.5%; the nine gaps (seven sheet-data issues, two duplicate ledger rows) are pinned by scheme code in `tests/test_l4_real.py`. See "Core model contract (L4)".
- [x] L5 Analytics: ACCEPTED. 14 real-data checks pass offline (`tests/test_l5_real.py`). See "Analytics contract (L5)".
- [x] L6 AI: ACCEPTED. 7 real-data checks pass offline with the provider disabled (`tests/test_l6_real.py`; the 2 LLM checks need a key and `MF_ONLINE=1`). See "AI contract (L6)".
- [x] L7 Presentation: ACCEPTED (4 items explained). 12 real-data checks pass offline with AI off (`tests/test_l7_real.py`). See "Presentation contract (L7)".
- [x] L8 Export: ACCEPTED (5 items explained). 12 real-data checks pass offline (`tests/test_l8_real.py`; exports written outside OneDrive via `MF_EXPORT_DIR`). See "Export contract (L8)".
- [x] L9 Testing: ACCEPTED. The release checks (L9-a, L9-b) pass on the real workbook and from a clean install; `LICENSE` is left to the user. See "Release (L9)", "L9-a complete" and "L9-b complete".

## Data contract (from L1 on)

`transactions_df` columns:
`txn_id, fund_key, fund_name_raw, folio, date, type, amount, nav, src_sheet, src_row`

- `type` ∈ {`BUY`, `REDEEM`, `SWITCH_IN`, `SWITCH_OUT`, `VALUATION`}
- `amount` is signed: **negative = money invested, positive = money received**.
- `VALUATION` rows are snapshots (current value), not cash flows. Their `nav` is the current NAV
  the user typed into the workbook (valuation input only, never identification evidence).
- L1 extra columns, appended after `src_row`: `code_raw` (the sheet's MF Code, as text),
  `block_id` (int, 1-based block in the ledger), `link_id` (nullable int, shared by a
  `SWITCH_OUT`/`SWITCH_IN` pair), `parse_note` (str or null, e.g. "missing date").
- `fund_key` = slug of the fund name + `__` + folio digits (`-2`, `-3` for repeated blocks).
- `type` is null only when a row has no usable (non-zero) amount; such rows carry a `parse_note`.
- `date` holds `datetime.date` objects (null if missing); `src_row` is the 1-based sheet row.

`funds_meta_df` columns (summary sheet, not joined to the ledger in L1):
`name_raw, urn, folio, sip_amount, sip_day, mode, start_date, agent, category, target,
exit_load_text, sheet_installments, sheet_invested, sheet_value, sheet_interest, sheet_xirr, src_row`

`ingest.pipeline.ingest(source) -> IngestResult(transactions, funds_meta, as_on_date, report,
warnings)`; errors raise `ingest.IngestError`.

## Issue / decision contract (from L2 on)

`quality.run.validate(ingest_result, overrides_path=None) -> ValidationResult(clean_transactions,
funds_meta, links, issues, issues_df, applied, pending, counts)`. Inputs are never mutated.

- `Issue` (frozen): `issue_id` (first 12 hex of sha1(code | fund_key | sorted src_rows | key
  values); stable across runs and sheet renames), `code`, `severity` (ERROR/WARNING/INFO),
  `fund_key` (`""` for cross-holding or unlinked-summary issues), `fund_name`, `src_rows`,
  `txn_ids`, `message` (plain English, `fmt_inr` amounts), `fix`, `safe`, `details`.
- `FixAction`: KEEP (acknowledge) · DROP_ROW (remove `txn_ids`) · SORT_BLOCK (date order,
  VALUATION last) · USE_LEDGER_VALUE (ignore the sheet's summary figure; later layers must use
  ledger numbers) · CONFIRM (user must look; no change).
- Decision = user override if any, else `accept` for safe issues and `pending` for unsafe ones.
  Only accepted DROP_ROW / SORT_BLOCK change data. `clean_transactions` adds `quality_flags`
  (comma-joined codes touching the row).
- Overrides: JSON `{issue_id: {"decision": "accept"|"reject", "at": iso}}` at
  `settings.overrides_path`; atomic writes; a corrupt file is moved to `.bak`.
- `links`: `fund_key, summary_src_row, name_score, folio_match, fund_house_match` (name wins;
  folio is a +15 bonus; never across fund houses).
- Note for L5: the real sheet's `sheet_xirr` is in percent (11.72 = 11.72%); L2 only tests it for
  0 / blank.

## Reference-data contract (from L3 on)

`refdata/` imports only `core.utils` (+ stdlib, requests, pandas, rapidfuzz). All HTTP goes through
`refdata.http` (one `requests.Session`, User-Agent `mf-analyzer/0.1`, `settings.http` timeout /
retries with exponential backoff / max_workers; `set_offline(True)` = cache only). Only scheme codes
and scheme-name search text are ever sent. Errors: `refdata.RefDataError` (`NetworkError` subclass).

SQLite cache at `settings.cache_db_path` (`refdata.db.connect(path=None)`; tests use tmp_path); all
writes are upserts; codes are TEXT, dates ISO text:
- `schemes(code PK, amc, name, plan, option, asset_class, sebi_category, isin_growth, isin_reinvest,
  latest_nav, latest_date, active, source, fetched_at)`: NAVAll rows have active=1/source `amfi`;
  mfapi search results active=0/source `mfapi_search` (never overwrite master rows).
- `nav_history(code, date, nav, PK(code,date))`, `nav_meta(code PK, first_date, last_date,
  fetched_at, source)`; `matches(fund_key PK, code, scheme_name, status, method, mape, n_points,
  plan, option, name_score, decided_by, at)`; `benchmarks(category PK, code, scheme_name,
  resolved_at)`; `cache_meta(key PK, value)` (master fetch time, search times); `schema_version`.
- Freshness: re-download when older than `nav_refresh_hours`; on failure serve the cache with
  `stale=True` (no cache -> RefDataError).

NAVAll (Dec 2026 layout) is `Scheme Code;ISIN;ISIN;Scheme Name;Plan;Option;NAV;Date`; the parser
reads the header (the old 6-field layout still parses). Plan/Option columns win; ~40% of rows leave
them blank, then the name decides; if neither says, `plan` is NULL (unknown: matched against both
plans, NAVs decide). A reinvestment ISIN means IDCW; a blank-plan pair (same house, name, option)
gets Direct = higher NAV. `detect_plan(name)`: `Direct` if the word direct, else `Regular`.
Option = `IDCW` (idcw / dividend / payout / reinvest, checked first) · `Bonus` · `Growth` · `Other`
(no option word; accepted for a Growth holding).

`refdata.navs.nav_on(code, d, conn, policy="on_or_before"|"on_or_after"|"nearest") -> (date, nav) |
None` (a Sunday/holiday gives the previous / next trading day; nearest ties go earlier).
`get_nav_history(code, conn, refresh=False) -> DataFrame[date, nav]` (`attrs["stale"]`).

`refdata.matcher.match_all(queries, conn, refresh=False) -> DataFrame[fund_key, status, code,
scheme_name, method, mape, n_points, plan, option, name_score, sebi_category, decided_by,
candidates]`; `MatchResult` has the same fields (`candidates` = top 3 dicts with code,
scheme_name, plan, option, name_score, mape, n_points).
- status: `MATCHED` (code set) · `NEEDS_CONFIRMATION` · `UNMATCHED` (code None for both).
- MAPE per point = smallest error within +/-`matching.nav_window_days` (3) trading days of the
  date (SIP rows often carry the allotment NAV a few days away); points before a scheme's first NAV
  are skipped; mean over the 40 most recent points. `mape` is that windowed value.
- method: `nav_verified` (MAPE < nav_mape_accept, beats runner-up by ambiguity_margin under the
  windowed OR the strict on-the-date error, name >= 80) · `nav_verified_rename` (same, name < 80;
  only when no name-consistent candidate fits) · `name_only` (no NAV points, name >= 90, unique
  best name incl. token_sort tie-break, plan known on both sides) · `user` · `ambiguous` ·
  `history_mismatch` (no candidate fits the historical transaction NAVs) · `name_weak` ·
  `no_candidates`. NEEDS_CONFIRMATION is only ever about which scheme a holding is.
- Candidates: same house/option/plan by name (top 5 verified first; all when undecided or when
  the holding has < 3 points), then a same-house rename sweep (latest NAV within 3x, max 40), then
  the mfapi search. Failed NAV downloads are not retried within nav_refresh_hours.
- Rows with `decided_by='user'` (`set_match`) are never overwritten; `clear_match` forgets one.
- Later layers use only MATCHED codes; NEEDS_CONFIRMATION must be shown to the user.

`refdata.queries.queries_from_frames(transactions, funds_meta=None, links=None)` (nav_points =
dated cash-flow rows with NAV > 0, excluding VALUATION snapshots, a NAV copied unchanged from the
previous row and NFO allotments at exactly 10; plan_hint from the linked agent BM->Regular,
KB->Direct; a plan word in the ledger name wins).
- AMFI data (`schemes.latest_nav`, `nav_history`, `nav_on`) is for scheme identification,
  benchmarks and analytics history only, never for the current valuation.
`refdata.benchmarks.resolve_benchmarks(conn) ->
{category: code|None}` (name-only, numeric tokens must match: "Midcap 150" never stands in for
"LargeMidcap 250"); `refdata.counterparts.direct_counterpart(code, conn) -> code|None`.

## Valuation contract (L4) — separate from scheme identification

- The app never fetches, validates or corrects the current NAV. It is entered by the user.
- `core.current_nav.current_navs(transactions, path=None) -> DataFrame[fund_key, current_nav,
  nav_as_of, nav_source, entered_at]`. Source, in order: `manual` (`set_manual_nav(path, fund_key,
  nav, as_of=None)`, JSON `{fund_key: {"nav", "as_of", "at"}}` at `settings.current_navs_path`;
  atomic writes; corrupt file -> `.bak`; `clear_manual_nav`) · `workbook` (NAV on the holding's
  latest VALUATION row, used as entered even if old) · missing (`None`).
- `core.valuation.value_holdings(units, navs)`: Current Value = Units Held x User-Entered Current
  NAV; status `VALUED` · `MISSING_NAV` (value None, never substituted) · `NO_UNITS`; attrs `total`,
  `missing`, `complete`. `core/current_nav.py` and `core/valuation.py` must not import `refdata`
  (guarded by `tests/test_l4_current_nav.py`).
- An outdated current NAV is not a data issue and never causes NEEDS_CONFIRMATION.

## Core model contract (L4)

Entry point: `core.model.build_portfolio(validation_result, matches_df, db=None, as_on="latest",
offline=False, cfg=None, current_navs_path=None) -> PortfolioModel`. Inputs are never mutated.
Only MATCHED codes are used; `db` is the L3 cache connection; with `offline=True` nothing is
downloaded (a cold cache raises `ModelError`). Online, L3's prefetch runs first.

`PortfolioModel` fields: `as_on`, `as_on_mode` (`latest` | `sheet` | `date`), `transactions`
(the L2 clean ledger plus `nav_used, nav_source, amfi_nav, nav_dev_pct, units`), `lots_df`,
`sales_df`, `holdings`, `warnings` (list of `ModelWarning`), `warnings_df`, `notes`, `totals`,
`events_df` (units and cost after each event, for the series), `histories`, `settings`.
Methods: `cashflows(fund_key=None)` (investor-side dated flows, see below), `series(fund_key=None)`.
Rows dated after the as-on date are dropped from the model and noted in `notes`.

**Sign conventions.** Ledger `amount`: negative invested, positive received (L1). `units`:
purchases positive, redemptions negative. Lot `cost` and sale `proceeds`: positive money.
`cost_of_holding` = remaining cost of open lots. `realised_gain` = sum of sale gains.

**Units.** `units = round(|amount| x (1 - stamp_duty_rate) / nav, 3)` for purchases on/after
`stamp_duty_from` (2020-07-01), no duty before; redemptions `-round(|amount| / nav, 3)`.
ROUND_HALF_UP through Decimal (`config/settings.yaml`, `model:` block).

**NAV choice** (`core/units.py`, the L3 window rule, `nav_window_days` = 3 trading days). The
deviation of a sheet NAV is its smallest error against the AMFI NAVs within the window.
- above `nav_deviation_replace` (5%): AMFI NAV used (`amfi_replaced`), `NAV_REPLACED` (WARNING);
- 1% to 5%: sheet NAV kept, `SHEET_NAV_DEVIATES` (WARNING);
- at or below 1%: silent;
- sheet NAV blank: AMFI NAV by `txn_nav_policy` (`on_or_before`), `NAV_FILLED` (INFO);
- NFO allotment at Rs 10 dated before the scheme's first AMFI NAV (within 14 days): kept,
  `NFO_ALLOTMENT_NAV` (INFO);
- no MATCHED code, or no NAV at all: units NaN, `NAV_MISSING` (ERROR).
Deviation from the earlier on-date rule: the window rule (L3's) is used, because SIP and
allotment NAVs often belong to a day a few trading days away.

**FIFO lots** (`core/lots.py`). Per fund, events are ordered by (date, purchases before
redemptions, src_row). Each purchase opens a lot at cost |amount|; a `SWITCH_IN` opens a lot
from its linked `SWITCH_OUT`. A sale takes units from the oldest lots and releases cost pro
rata, so proceeds sum to the amount. Over-redemption up to 0.5% of units is clipped
(`DUST_CLIPPED`, INFO; `clipped_units`); more is `OVER_REDEMPTION` (WARNING, no clip). A residue
under 0.1% of peak units closes all lots (`DUST_CLOSED`, INFO) and is written off
(`written_off_units`, `written_off_cost`).

**Holdings** (`core/holdings.py`, one row per fund key; `HOLDING_COLUMNS`). Money definitions:
- `invested_gross` = BUY + SWITCH_IN amounts (gross, absolute);
- `external_invested` = BUY only; `switched_in` = SWITCH_IN only;
- `withdrawn_gross` = REDEEM + SWITCH_OUT; `switched_out` = SWITCH_OUT only;
- `total_gain` = `current_value` + `withdrawn_gross` - `invested_gross`;
  `realised_gain` = sum of sale gains; `unrealised_gain` = `current_value` - `cost_of_holding`;
- `status`: `ACTIVE` if units held > 0, else `EXITED`; `sip_active` if the last purchase is
  within 45 days of the as-on date.
Identities checked in `tests/test_l4_real.py`: `units_held` = sum of unit rows + `clipped_units`
- `written_off_units`; `invested_gross` - `withdrawn_gross` + `total_gain` = `current_value`;
the sum of a fund's cash flows = its `total_gain`; `total_gain` - `total_gain_external` =
`switched_out` - `switched_in` (totals). `total_gain_external` = current value + external
withdrawn - external invested.

**Value source** (`value_source`): `model` (units x valuation NAV, see below) · `sheet` (no
MATCHED code, or a NAV is missing: the sheet's VALUATION amount is used, excluded from the
series) · `missing` (no NAV in `latest` mode: no value, `NO_CURRENT_NAV`).

**As-on modes.** `latest` (default): valuation NAV = the user-entered current NAV (manual store,
else the workbook VALUATION NAV); a holding whose NAV is more than 5 business days older than the
latest cached NAV gets `STALE_NAV` (WARNING). AMFI's newest NAV is never a current value (hard
rule 6). `sheet`: the holding's latest VALUATION NAV as typed. A date: the AMFI NAV on or before it
(`amfi_history`), for historical valuations.

**Warning codes** (`core/models.py` `SEVERITY`): NAV_REPLACED, SHEET_NAV_DEVIATES (WARNING);
NAV_FILLED, DUST_CLIPPED, DUST_CLOSED, NFO_ALLOTMENT_NAV (INFO); NAV_MISSING (ERROR);
OVER_REDEMPTION, UNIT_RECON_GAP, STALE_NAV, UNMATCHED_VALUED_FROM_SHEET, NO_CURRENT_NAV (WARNING).
`UNIT_RECON_GAP`: units held differ from the units implied by the sheet's VALUATION
(`sheet_value` / sheet or AMFI NAV) by more than `unit_recon_tol` (0.5%).

**Time series** (`core/timeseries.py`). `holding_series(model, fund_key, start, end, freq="B")`
(raises `ModelError` for a holding not modelled) and `portfolio_series(model, ...)` over
model-valued holdings with external flows (BUY, REDEEM) only. Units and cost step on
transaction dates; NAVs are forward-filled only, never back-filled, so days before a scheme's
first NAV are NaN. The last point uses each holding's valuation NAV, so the final row equals the
sum of holding values.

**Acceptance status** (real workbook, `latest` mode, temporary overrides, no duplicates accepted):
55 holdings (54 ACTIVE, 1 EXITED), all model-valued, no NaN values. **L4 ACCEPTED (9 sheet issues
explained).** Criterion 3 as a raw count is 45 of 54 active holdings within 0.5% (47 with the two
duplicate ledger rows accepted); every gap is traced to the sheet below. All 54 holdings are
flagged `STALE_NAV` against the latest cached NAV date; the user's NAVs are used as entered.
The nine holdings outside 0.5%, by scheme code (gap as units held vs sheet-implied units):
- 152205 (+1.62%) and 103215 (+2.11%): duplicate ledger rows (accepting them brings each to
  about 0%);
- 149090 (-1.99%): a SIP instalment of about Rs 5,000 is missing from the sheet;
- 143903 (-2.24%): the purchase NAV on the sheet (35.168) is not AMFI's for that date; the units
  equal the amount at AMFI's NAV of the next day (allotment timing);
- 127042 (+0.80%), 152739 (-2.20%), 151752 (-1.90%), 152778 (-1.92%): single-purchase holdings
  whose purchase NAV agrees with AMFI within 1%, so the units are fixed by that purchase; the gap
  is in the sheet's own valuation pair (value / NAV out of step);
- 133836 (-0.61%): SIP rows whose sheet NAVs differ from AMFI's (SHEET_NAV_DEVIATES); its
  valuation units track AMFI's on-date NAVs.
The model follows the ledger. Two NAV_REPLACED (typo) rows and 12 SHEET_NAV_DEVIATES rows are
also flagged. Tried and rejected (Dec 2026): replacing 1-5% sheet-NAV deviations with the AMFI
NAV (on the date: 45/54, no change; closest in the window: 46/54, fixes 143903 and 133836 but
breaks 152836, whose sheet NAVs match). The 1-5% rule stays: keep the sheet NAV and flag it.

## Analytics contract (L5)

`analytics/` imports only `core` and `refdata` (+ stdlib, pandas, numpy, scipy); guarded in
`tests/test_architecture.py`. Pure functions, inputs never mutated, deterministic. Rates are
decimals everywhere (0.12 = 12%); a rate that cannot be computed is `None`, never NaN. No
network unless `offline=False` and a NAV history is not cached; offline, a missing history
gives a `None` metric and `NAV_UNAVAILABLE`. Text states facts only (guarded: no "sell", "buy",
"switch to", "you should"). Tax, cost-leak and projection outputs carry `is_estimate=True`;
tax outputs also carry `rules_version` (`config/tax_rules.yaml` `version`).

Entry point: `analytics.run.analyze(model, db=None, cfg=None, offline=False) -> AnalyticsResult`
(frozen): `as_on, rules_version, fund_metrics` (one row per holding; rate columns are object
dtype, float or None), `portfolio` (xirr, twr, twr_annualised, abs_return, risk, vs_nifty50,
vs_category, cost_leak_total/10y, monthly_sip_outflow, twr_series), `splits` (every
`allocation.DIMENSIONS` key + `hierarchy` + `sankey`), `benchmark_df`, `cost_df`,
`cost_summary`, `tax_realised` ({current FY, previous FY}), `tax_unrealised`, `harvest`, `elss`,
`exit_load_df`, `exit_timeline`, `sip_report`, `sip_recon`, `sip_calendar`, `upcoming`, `flags`,
`warnings` (code, severity, fund_key, message), `notes`. A per-fund failure becomes
`ANALYTICS_ERROR` and the run continues. `cfg` overrides the settings blocks `analytics`,
`flags`, `sip` and may carry `today`.

Modules:
- `common`: settings, `AnalyticsWarning` / `awarn` (codes in `SEVERITY`), `NavSource` (cache-only
  NAV access by code), `rate`, `as_series`, `nav_at`, `fy_bounds`, `fy_of`.
- `returns`: `xirr_detail` (brentq, flags ok / annualised_short / insufficient / no_root),
  `fund_returns` (L4 cash flows; `ledger_xirr` from ledger rows), `group_returns`, `twr_series`,
  `portfolio_returns` (external flows), `period_returns`, `rolling_returns`, `cagr`.
- `risk`: volatility, max drawdown (+ dates), Sharpe / Sortino (rf `analytics.risk_free_rate`),
  beta / correlation vs the category proxy, over the last `risk_window_years` (or since first
  purchase); `min_risk_points` else flag `insufficient_history`.
- `allocation`: `FilterSpec` + `apply_filters`, `split(holdings, by)` (invested = invested_gross,
  gain = total_gain, group XIRR), `hierarchy` (sunburst), `flow_links` (sankey), `top_bottom`.
- `projections`: `sip_fv`, `lumpsum_fv`, `required_sip`, `required_lumpsum`, `scenario_fan`,
  `historical_scenarios` (returns `Estimate`, a float with `is_estimate`).
- `benchmark`: PME replay of the fund's own dated flows into an index-fund proxy
  (`proxy_key(sebi_category, asset_class, scheme_name)`; index funds by tracked index:
  Nifty 50 / 100 / Sensex -> large_cap, Nifty 200 -> large_and_mid, midcap / smallcap by name,
  Nifty 500 / other -> default; non-equity -> None + `NO_BENCHMARK`); the proxy must have a NAV
  within 7 days of the first flow, else `default`, then `large_cap` (`BENCH_FALLBACK`), else
  `BENCH_HISTORY_SHORT`. Portfolio: `nifty50` (redemptions sell the same fraction of the proxy)
  or `by_category` (per-fund replays summed).
- `costs`: Regular plans only; Direct via `refdata.counterparts.direct_counterpart`;
  leak so far = the same flows replayed into Direct minus Regular (proceeds + value); 10-year
  leak at `cost_leak_assumed_return` vs that minus the annual NAV-growth gap; agent BM/KB vs plan.
- `tax`: classes from `tax_class_map` (equity / debt_specified / debt_old / other, ELSS); regimes
  chosen by sale date (equity ST 15% -> 20% and LT 10% -> 12.5% from 2024-07-23; LT > 365 days);
  debt bought from 2023-04-01 at slab (`slab_rate`); FY LTCG exemption to the highest equity LT
  rate first; cess added; losses netted within a bucket only. Grandfathering and indexation are
  not modelled (warnings). `realised_tax(model, fy)`, `unrealised_tax`, `elss_lock_in` (1095
  days), `harvest_headroom` ("information, not advice"; FIFO, stops at a non-LT, locked or
  exit-loaded lot).
- `exitload`: `parse_exit_load(text)` never guesses: every percentage must be explained by a
  tier ("1% within 1 year", "within 12 months: 1%", "1% …; nil after 1 year"), a free-units
  clause ("Nil for 10% of units", "in excess of 10% of the investment") or a zero rate; "one
  year", "1 (one) year" and "per cent" are normalised; 12 months = 365 days. Otherwise None +
  `EXIT_LOAD_UNPARSED` (left for L6). A tier applies while held < days; an unreadable rule counts
  as under load.
- `sip`: SIP = positive SIP amount and mode not LUMPSUM; expected instalments monthly on the SIP
  day (month end when shorter) from the SIP start, rolled to the next NAV date, until as-on (a
  stopped SIP until last purchase + `stopped_grace_days`); matched within `match_window_days`
  (`paid` / `amount_changed` / `missed`, leftovers `extra`, same date+amount `duplicate`);
  `upcoming_debits` from today, labelled "projected — sheet data ends {as_on}".
- `flags`: `Flag(code, severity, fund_key, title, detail, metric, threshold)`: UNDERPERFORMER
  (alpha < -`underperform_pp`, held >= `underperform_min_days`), REDUNDANT_CATEGORY (>=
  `redundancy_min_funds` active in a SEBI category), HIGH_CORRELATION_PAIR (different codes,
  daily-return correlation >= `redundancy_corr`), CONCENTRATION_FUND / _AMC (share >
  threshold), REGULAR_PLAN, LOSS_MAKING, SMALL_HOLDING, SIP_MISSED, SIP_DUPLICATE, ELSS_LOCKED,
  EXIT_LOAD_ACTIVE, STALE_DATA (sheet date more than `stale_data_days` before today).

Fixture: `tests/fixtures/l5_fixture.py` (`build_l5`, `l5_model`): a Summary sheet with fake
credentials + Txns ledger on the generated FIX series (`tests/fixtures/l5_navs.py`), one fund
per case (tax regimes, new debt, locked ELSS, exit-load window, Regular with Direct, SIP with
one missed and one extra instalment, unparseable exit load, loss-making, exited).

**Acceptance status** (real workbook, offline, `latest` mode, temporary overrides): **L5
ACCEPTED.** All 14 checks in `tests/test_l5_real.py` pass (55 holdings, 54 active, every active
XIRR computed, no NaN rate, tax identity exact, splits conserve, deterministic). 43 of 55
exit-load texts parse; the 11 unread active ones are multi-regime historical texts (warned).
Direct-counterpart NAVs for 14 codes were fetched once online (scheme codes only).

## AI contract (L6)

`ai/` imports only `core`, `refdata`, `analytics` (+ stdlib, pandas, numpy, scipy, scikit-learn,
python-dotenv); `anthropic` only in `ai/provider.py` (guarded in `tests/test_architecture.py`).
The app works fully with no API key: every feature has a deterministic path.

**Provider** (`ai.provider`). `get_provider(cfg=None, env=os.environ)` returns `ClaudeProvider` only
when `ai.provider` is `claude` AND the key is set; otherwise `DisabledProvider(reason)` (its
`complete` raises `AIDisabledError`). The key is read only from the env var named by
`provider.KEY_ENV` or the project `.env` (python-dotenv), only in `provider.py`; it is never
logged, printed, stored, cached or exported (`tests/test_l6_security.py`: no key literal in the
project, the env-var name appears once). SDK errors become `AIProviderError` without the original
message. `temperature` is not sent (Sonnet 5.5 rejects non-default values). Settings: `ai` block
(`provider`, `claude_model`, `max_tokens`, `timeout_s`, `max_tool_rounds`, `number_tolerance`,
`overrides_path`) and `cluster` block (`min_funds`, `max_clusters`, `features`, `random_seed`).

**Privacy** (`ai.privacy`). An LLM payload holds ONLY fund display names, SEBI category, user
category, AMC, plan, computed numbers (money 2 dp, rates in percent 2 dp, days, counts) and flag
codes. Never: folios, URNs, fund keys (they embed the folio), the MF Code column, AMFI codes,
raw rows, individual transaction dates, credential columns. `AnalyticsResult.identifiers`
(`analytics.run.identifiers_of`: folios, code_raw, fund keys, digit-only forms >= 5) is the
block list; `assert_no_identifiers(text, res)` (token-boundary match + credential patterns)
runs on every payload before a call, and a hit gives the deterministic fallback with note
"payload blocked". `preview_payload(obj)` is the exact JSON that would be sent.
Exception: unreadable exit-load texts are sent for `propose_exit_load_parses` (scanned first).

**Facts** (`ai.facts`). `build_facts(res, "portfolio"|"full")`: `portfolio` (as_on, value,
invested, withdrawn, total_gain, XIRR/TWR, vs Nifty 50, counts, cost leak, SIP outflow,
missed instalments, `flagged_funds` = distinct fund keys in flags, `flag_counts`), `splits`
(per dimension), `tax` (realised FYs, unrealised, LTCG headroom), and with `full` one row per
fund (`fund_rows`). `display_names` adds " #2" to repeated names.

**Number verification** (`ai.verify`). Every number in LLM text must match a fact, a tool
result or the question: relative tolerance `number_tolerance` (absolute 0.005 near zero), percent
/ decimal (x100) and sign variants, lakh / crore wording; years, dates, FYs, list markers and
digits inside fund names are ignored. Any unverified number discards the text: the
deterministic answer is returned (`source="fallback"`, note "rejected: ...").

**Q&A** (`ai.qa.answer_question(question, res, provider, cfg=None, ctx=None) -> QAAnswer(text,
tool_trace, figures_used, source, verified, note)`; source `disabled` | `llm` | `fallback`).
Disabled: 8 templates (`TEMPLATES`: top N by XIRR/gain/value, losing money, cost leak, biggest
holding, tax this year, SIPs missed, "how much in X", portfolio XIRR); an XIRR over < 365 days is
labelled "annualised over N days"; anything else lists the templates. The LLM may call only the
8 tools in `ai.tools.TOOL_SCHEMAS` (closed JSON schemas, `additionalProperties: false`):
`filter_holdings`, `aggregate` (whitelisted `by` / `metric`), `top_n` (n 1-20), `fund_detail`,
`flags_list`, `benchmark_compare`, `cost_leak_summary`, `cluster_summary`. Arguments are
validated (`validate_args`); bad arguments or an unknown tool give an `{"error"}` result; rows
are capped at `MAX_ROWS` (50); results carry display names, never keys or folios. More than
`max_tool_rounds` rounds stops with the fallback.

**Monthly summary** (`ai.summary.monthly_summary(res, provider=None, cfg=None, month=None, *,
open_issues=None, previous=None) -> SummaryResult(text, sections, source, verified, note)`).
Sections in order: snapshot, what_changed, biggest_movers, cost_leak, tax_notes, data_quality;
header "Monthly summary YYYY-MM"; the last line is always the disclaimer "Facts from your sheet
and cached NAVs. Not investment advice." The template is built from facts only; an LLM rewrite
is kept only if every number verifies.

**Clustering** (`ai.clustering.cluster_funds(res, cfg=None) -> ClusterResult(labels,
n_clusters, silhouette, features_used, pca_2d, linkage_matrix, correlation_matrix, notes,
excluded, medians)`). scikit-learn only, no LLM. Eligible: ACTIVE holdings with `risk_flag ==
"ok"` (others in `excluded` with the reason). Features `cluster.features` (xirr, volatility,
max_drawdown, sharpe, beta); a missing value takes the column median (noted); an all-missing or
constant feature is dropped (noted); z-scored. KMeans (`random_seed`, n_init 10) for k = 2 ..
min(`max_clusters`, n - 1), k chosen by the best silhouette. Labels describe the cluster medians
("lower-vol, higher-return group", A/B suffix when two coincide). Fewer than `min_funds`
eligible funds: empty labels + a note. `correlation_matrix` from daily NAV returns over the risk
window; `linkage_matrix` = average linkage on 1 - correlation (valid scipy linkage).

**Cleanup: AI proposes, user applies** (`ai.cleanup`). `propose_name_matches(rows, schemes,
provider=None, ...)` (NEEDS_CONFIRMATION / UNMATCHED rows; only codes present in the scheme master;
NAV-verified candidates first; the LLM only breaks ties within `ambiguity_margin`, choosing an
option index, never seeing a code) and `propose_exit_load_parses(texts, provider)` (a rule is
kept only if each of its examples round-trips through `analytics.exitload.parse_exit_load` to
the same tiers; rates 0-10%) return `Proposal`s and never write. `apply_proposal(p, path)`
writes one entry `{proposal_id: {decision, kind, fund_key, ..., at}}` to `ai.overrides_path`
(`data/ai_overrides.json`, separate from the L2 file), atomically and idempotently; a corrupt
file moves to `.bak`.

## Presentation contract (L7)

Streamlit lives only in `app/`. Pages call facades only (guarded in `tests/test_architecture.py`):
the pipeline runs through `app.components.loader` (`ingest` -> `validate` -> `match_all` ->
`build_portfolio` -> `analyze`); display shaping is in `app/components/data.py` (pure, no
streamlit); every figure builder is in `viz/charts.py` since L8 (re-exported by
`app/components/charts.py`; plotly + palette + fmt only; 26 builders, each returns a "No data
for this filter" figure on empty input). No page does network I/O; only the sidebar "Refresh
NAVs" button calls `refdata.navs.prefetch(refresh=True)`, then clears the cache. Settings: `app:`
block in `config/settings.yaml`.

Pages and their facade calls:
- `Home`: source (upload from memory / local path outside the repo / Google Sheets URL), credential
  notice, ingest/match/model KPIs, issues bar + table with accept/reject
  (`quality.overrides.set_decision`), match review (`refdata.matcher.set_match`).
- `1_Overview`: `res.portfolio`, `group_returns` when filtered, waterfall, top/bottom, area series.
- `2_Fund_Explorer`: filtered `fund_metrics` table (row click selects), XIRR vs volatility bubble.
- `3_Fund_Detail`: ledger, FIFO lots, NAV with trade markers, `fund_vs_benchmark`, SIP health,
  exit load, ELSS, flags; folio shown only masked.
- `4_Allocation`: `allocation.split` / `hierarchy` / `flow_links` (donut, grouped bar, sunburst,
  treemap, sankey). After L9: a chart picker (group by one of the 8 dimensions, measure
  `current_value` / `invested` / `total_gain` / `weight`, chart pie / donut / bar / treemap /
  histogram, "Draw chart") drawn by `viz/distribution.py` (re-exported by
  `app/components/distribution.py`) from `data.split_frame`, `data.hierarchy_frame` (sized by
  `data.PICK_VALUE[measure]`) and `data.fund_xirr_frame`; a table of the same rows under the
  chart; pie / donut fold past 8 slices into "Other"; a negative measure gives "No data" with a
  note on pie, donut and treemap. A select change redraws from the cached bundle (spy test in
  `tests/test_l7_chart_picker.py`).
- `5_Benchmark_and_Costs`: `benchmark_df`, portfolio replay vs Nifty 50, `cost_df` leak, agent vs
  plan crosstab; caption "Estimates from cached NAVs.".
- `6_Tax_and_Exit_Load`: `tax_realised` (tab per FY), `tax_unrealised`, `harvest`, `exit_timeline`,
  `elss`; banner "Estimates under config/tax_rules.yaml {version}. Not tax advice."
- `7_Projections`: `sip_fv`, `required_sip`, `scenario_fan`, `historical_scenarios`; banner
  "Projections are estimates, not predictions."
- `8_SIP_Calendar`: `calendar_heatmap` with Missed / Duplicate markers, monthly outflow, upcoming
  debits "(projected, sheet data ends {as_on})".
- `9_AI_Insights`: `get_provider` status ("AI off: add <KEY_ENV> to enable" / "AI on (Claude)"),
  `answer_question`, `monthly_summary`, `cluster_funds`, flags, `propose_name_matches` (Apply only
  after a confirm box, `apply_proposal`), payload preview after `assert_no_identifiers`.

Filters (`app/components/filters.py`, `render_sidebar_filters(view) -> FilterSpec`): AMC
multiselect -> `amc`; Type / SEBI category / Plan / Account / Mode / Status selectboxes ("All" =
None) -> the same-named fields; Profit radio Gain/Loss -> `profit` gain/loss; XIRR slider (%) ->
`xirr_min` / `xirr_max` (decimals, only when moved off the ends); date range -> `date_from` /
`date_to` (only when narrowed); text -> `text` (name only, never the fund key). Values live in
`st.session_state["filters"]`; "Reset filters" clears them. Every page shows
"Filtered: N of M funds · <value>".

Caching: `_ingested(wb_hash)` and `_bundle(wb_hash, as_on, settings_version, overrides_path,
overrides_state, db_path)` are `st.cache_resource`; `settings_version` hashes `config/*.yaml`. A
filter change only filters the cached view: ingest, build_portfolio and analyze run once
(spy test in `tests/test_l7_filters.py`). Session state holds only the workbook hash/kind/name/
path, as-on, filters, selected fund, AI status, overrides path and db path (L8 adds the last 10
Q&A answers and the export boxes); never a secret.

Privacy: fund keys, folios, URNs, MF Code and AMFI codes never reach a table, caption or chart
JSON (display names from `ai.facts.display_names`); a folio is shown only as `••••` + last 4
digits (`fmt.mask_folio`); messages pass `data.scrub`. `layout.show_table` refuses credential-like
columns. `st.write` is unused; `st.json` / `st.code` only on the AI page (tool trace, checked
payload). Errors show the issue code and sheet row, never a cell value.

Display names: `data.fund_names` trims a trailing switch note from the ledger name ("... switched
from X on ... amount Rs ...", the L3 cut) before `display_names` makes them unique. SIP calendar
markers: L5 missed / duplicate instalments plus L2 `DUPLICATE_TXN` rows still in the clean ledger
(one per fund and date). `data.scrub` masks the L5 identifiers plus the summary sheet's folios and
URNs (L2 messages quote the summary folio).

Speed (first load 50 s -> about 12 s on the real workbook, results unchanged): memos and
narrower pandas access below L7: `refdata.normalize` name normalisers (lru_cache),
`matcher.load_schemes` (per connection, invalidated by any write), `navs.read_history` (per db
file and code, checked against a count/date/NAV-sum fingerprint every call),
`core.cashflows.fund_rows` (fund -> row positions per transactions frame) and tuple flows,
`flags.correlation_pairs` (one aligned matrix, numpy per pair), `quality.check_same_day` (single-row
days skipped first), `benchmark.fund_vs_benchmark` (memoised per run on `NavSource.memo`, warnings
re-emitted). Guarded by `tests/test_l7_regressions.py`.

**Acceptance status** (real workbook, offline, sheet as-on, temporary overrides, AI off): **L7
ACCEPTED (4 items explained).** 12/12 checks in `tests/test_l7_real.py` (value ₹55,70,960, XIRR
11.70% = L5; 55 rows; DSP Healthcare 2 lots; projection ₹23,23,391; 144 identifiers, 0 on screen;
first load about 12 s, filter change about 0.15 s). Explained: URN-column label cells ("Total",
"XIRR") are not identifiers; Axis + ACTIVE + Loss is empty because every active Axis holding is in
profit; the AI page's L6 answers still use L6's own display names (untrimmed switch note); the browser walkthrough with screenshots was replaced by AppTest page runs plus an HTTP smoke check of all 10 routes (browser tooling unavailable).

Export: from L8 every page ends with Excel and PDF download buttons (see "Export contract (L8)").

Palette and formats: hex values only in `viz/palette.py` (re-exported by
`app/components/palette.py`; dataviz reference palette, validated; contrast WARN, so every chart
has a "Table view"). Categorical slots in fixed order; scatter/bubble fold past 3, donut past 6
into "Other" grey; diverging blue/red with grey midpoint at 0; `template="none"`; light theme.
Money `fmt.inr` (Indian grouping, "₹12,34,567"), compact axis ticks in L/Cr; rates `fmt.pct`
(2 dp); dates DD-MMM-YYYY.

## Export contract (L8)

`export/` imports only `core`, `analytics` and `viz` (+ stdlib, pandas, openpyxl, reportlab;
kaleido through `plotly.io`); `viz/` imports only plotly, pandas and the stdlib (no streamlit,
no pandas IO, no openpyxl / reportlab, no `app` / `ai` / `ingest` / `quality` / `refdata`); only
`app/` imports streamlit, and the one app module that imports `export` is the bridge
`app/components/exports.py` (guarded in `tests/test_architecture.py` and
`tests/test_l7_export_placeholder.py`). Pure functions, no network; nothing is uploaded.

**viz move.** The 26 figure builders, the palette and the display formats moved from
`app/components/` to `viz/charts.py`, `viz/palette.py` and `viz/fmt.py` (a self-contained copy of
`core.utils.fmt_inr` / `fmt_pct`, equal value for value: `tests/test_l8_viz.py`);
`app/components/charts.py` and `palette.py` re-export the same objects. The dendrogram layout is
plain Python (equal to SciPy's, tested). L8 fixes: the top / bottom bar keeps its outside value
labels (`cliponaxis=False`, padded x range); names on a category axis go through
`viz.charts.short_labels(names, width)` (cut to the width, one label per distinct name, a clash
numbered " #2", " #3", a display name's own " #N" kept), because Plotly put two funds whose
names differ only after the cut on one row (seen on the real dumbbell and exit-load chart).

**ExportView** (`export.common`, frozen): `page`, `title`, `tables` (name -> display frame:
display names, never keys), `kpis` (label -> value), `charts` (`ChartSpec(key, title, figure,
table, native "bar" | "barh" | "line" | None, x, y, caption, sign_colours)`), `filter_text`
("AMC: Axis; Status: ACTIVE · N of M funds · ₹value"), `as_on`, `rules_version`, `kinds`
(column or `kpi:<label>` -> money / money2 / rate / date / units / nav / count / days / number /
text), `totals` (table -> {column: "sum" | ("analytics", value)}), `notes`, `excel_only` (tables
too long for the PDF), `footer`, `generated`, `identifiers` (masked everywhere; not in repr).

**Views** (`export.views.build_view(page, spec, result, model, cfg) -> ExportView`) filter with
the page's FilterSpec (name-only text search, as the app) and shape the same data through the
same facades as the page (`app/components/data.py`); every table passes `privacy_scrub`, every
text `scrub_text`. `cfg` carries what export may not import, filled by the bridge: `names`,
`identifiers` (summary folios / URNs), page state (`fund_key`, `group_by`, `fy`, `sort`,
`projection`), the app's cached series (`portfolio_series`, `bench_series`, `portfolio_bench`),
`clusters` (L6), `qa` + `include_ai_answers`, Home's `health` / `issues` / `matches` /
`ingest_notes`, `duplicate_txns`, `now`, optional `db`. Per page:
- `home`: data-health KPIs; Issues (L2, masked; since L9 the sheet's MF Codes quoted in a
  message are masked too, as on the page: `views.sheet_mf_codes`), Scheme matches (L3);
  issues chart.
- `overview`: KPIs (invested, value, gain, absolute return, XIRR, TWR); Funds (totals: `=SUM` of
  Invested / Value / Gain, XIRR from analytics), Value over time (Excel only; unfiltered only),
  Waterfall, Top and bottom (native horizontal bar, sign colours).
- `explorer`: Funds in the page's sort order, with the AMFI code (no MF Code since L9; no
  sparkline); bubble.
- `fund_detail`: the selected fund only: Fund (masked folio, AMFI code, exit-load rule),
  Ledger, Lots, SIP health, Exit load, ELSS lock-in, Flags, Value over time and NAV history
  (Excel only); 12 KPIs.
- `allocation`: the selected group-by split (native column chart, Invested vs Value), the SEBI
  category and AMC splits, Flows (Sankey).
- `benchmark`: Fund vs index, Portfolio vs Nifty 50 (Excel only; unfiltered only), Cost of
  Regular plans, Leak path (year 10 = the sum of L5's `leak_10y`; a blank SIP amount counts as
  no SIP, as in L5, in the page's `data.leak_path` and here), Account and plan.
- `tax`: the FY picked in the export box (default the latest): realised by fund, LTCG exemption,
  exit-load windows, ELSS lock-in; the tax banner.
- `projections`: the page's inputs; Inputs, Scenarios (fixed and past-return paths); the banner.
- `sip_calendar`: Debits by day, Missed and duplicate, Monthly outflow (native column chart),
  Upcoming debits (projected).
- `ai_insights`: Fund groups, Correlation (Excel only), Flags (UNDERPERFORMER,
  REDUNDANT_CATEGORY); Q&A (the session's last 10 answers) only when "Include AI answers" is
  ticked.
A filter that selects no fund (`NO_MATCH_NOTE` "No fund matches this filter."): the eight pages
that then show only their banner and "No data for this filter" (`STOP_WHEN_EMPTY`: all but Home
and AI Insights) export the title, the banner (benchmark caption, tax banner, projection banner)
and every table's columns with no rows, plus the note; no KPIs, no charts. AI Insights empties
Fund groups, adds the note and keeps the portfolio-level flags its page lists under any filter.
`tests/test_l8_views.py` asserts each view's row counts and totals equal the page's data functions
under four filters and the empty case on all nine pages; `tests/test_l8_property.py` runs 50
random specs (Funds and split Invested / Value / Gain = the L5 figures of the filtered funds).
`tests/test_l8_excel.py` evaluates every totals-row `=SUM` over the sheet's own cells (exactly the
data rows) and compares it with the L4 / L5 value (±₹0.01). `tests/test_l8_advice.py` guards
hard rule 7: no "sell", "buy", "switch to", "you should", "recommend" in any view text, README /
Summary sheet, PDF text or string constant of `export/`, `viz/` and the bridge (whole-string
data codes such as the ledger type `BUY` are values, not advice).

**Paths.** Only `export.common.write_new` writes, under `export.dir` (`data/exports/`,
git-ignored); `assert_inside_exports` resolves links and refuses anything outside (the folder
itself too). Name `<YYYYMMDD-HHMMSS>_<page>_<slug>.<ext>` (`export_path`; slug = the filter in
words, the fund name on Fund Detail, `fy-` / `by-` prefixes on Tax / Allocation; masked); letters,
digits, `-`, `_` only, at most 80 characters (`safe_filename`; Windows device names get `x-`).
Never overwritten: exclusive create, then `_2`, `_3` (five exports of one view = five files,
tested through the writers and through five presses of a button). `recent_exports` /
`count_exports` list, never delete (`keep_last_n` only words the note).

**Privacy.** `privacy_scrub(df, identifiers)` drops URN, credential (ingest's credential header
list, restated and tested against `is_credential_header`), fund key, txn id, source sheet / row,
raw / cell, secret / token / API key columns; masks folio columns to `XXXX` + the last 4 digits
(`mask_folio`; a folio of 4 digits or fewer shows none); masks identifiers inside text; removes
links and e-mail addresses. Every table passes it in the view and again in each writer (spy
tests). Identifiers: folios (as typed and digits-only), fund keys and the app's summary folios /
URNs. The public AMFI code is exported (Explorer column, Fund Detail field); the README and
the PDF's last page carry the AMFI code note whenever a table holds it as a column or a field
row (`common.has_amfi_code`). Since L9 the sheet's MF Code is never exported: an "MF Code"
column is dropped by `privacy_scrub`, and `identifiers_for` masks every MF Code like a folio
(one typed as a matched fund's public AMFI code stays readable). Logs carry exception types
only.

**Static charts** (`export.charts_static.fig_to_png(fig, width, height, scale)`): kaleido PNG,
one kaleido server per process (stopped at exit), renders serialised by a lock (download
callables run off the script thread); never raises: a no-data figure, a render failure, a non-PNG
result or kaleido missing gives None, logged as the exception type only
(`tests/test_l8_charts_static.py`). `renderer_status()` is cached.

**Excel** (`export.excel.build_workbook(view, path, cfg) -> Path`): README (title, the footer line
in row 2, page, as-on, filter, tax rules, formats, notes, privacy, AMFI code note, "Columns
included"), Summary (KPI block), one sheet per table (<= 31 characters, unique): bold frozen
header, auto-filter, widths <= 40, ₹ format `[>=10000000]##\,##\,##\,##0;[>=100000]##\,##\,##0;##,##0`,
rates `0.00%`, dates `dd-mmm-yyyy`; totals row with live `=SUM` and XIRR "from analytics (not a
sum)"; formula-like text stays text. Native openpyxl charts (gap width 160, palette colours,
hairline grid, no legend for one series) for the three tables above; other charts as PNG
(kaleido) on a Charts sheet; without kaleido: tables only and "Charts not rendered: kaleido
unavailable; this file holds the tables only." Row cap `max_rows_excel` with a README note. Saved
in memory (`save_in_memory`): openpyxl's stock writer puts each sheet's XML in a temp file.

**PDF** (`export.pdf.build_pdf(view, path, cfg) -> Path`, reportlab, A4 landscape): page 1 title,
"page · as on", filter, KPI tiles (3 columns, >= 2 rows), notes ("charts not rendered: kaleido
unavailable" when so); then each chart (kaleido PNG at `pdf_dpi`) with its table (header repeated
on every page, totals row, 500-row cap with a note), then the other tables; last page: "Contents
of this file" (Excel-only marked), privacy and AMFI code notes, footer, disclaimer. Footer and "Page
N" on every page; money in Indian format (a Windows font with ₹; "Rs " fallback).

**Footer**: "Generated {DD-Mon-YYYY HH:MM} · as-on {as_on} · rules {tax version} · Facts from
your sheet and cached NAVs. Not investment advice."

**UI** (`app/components/exports.py`, via `layout.export_section(bundle, page, **state)`): every
page ends with an Export block: one Excel and one PDF `st.download_button` whose `data` is a
callable (`on_click="ignore"`), built only when pressed (Streamlit shows a spinner), written
under the exports folder and the same bytes downloaded; disabled with no workbook. Callables run
off the script thread, so page state is captured at render; a failure shows "Export failed
(<Type>)." Tax adds "Financial year to export", AI Insights "Include AI answers" (the session
keeps the last 10 answers in `ai_qa_log`). "Recent exports" lists the newest 10 files (name, size,
time). `exports.EXPORT_CFG` overrides the settings (tests use a temp folder). Settings: `export:`
block (`dir`, `max_rows_excel`, `pdf_page_size`, `pdf_dpi`, `include_charts_excel`,
`include_charts_pdf`, `mask_folio_last`, `keep_last_n`).

**Acceptance status** (real workbook, offline, sheet as-on, temporary overrides, AI off, exports
to `MF_EXPORT_DIR` outside OneDrive): **L8 ACCEPTED (5 items explained)**, re-run 18-Dec-2026.
12/12 checks in `tests/test_l8_real.py`: full Excel Summary and Funds totals = L5 (value
₹55,70,960, invested ₹50,23,525, live `=SUM`); full PDF 8 pages, as-on on page 1, 118
identifiers scanned, 0 found; AMC Axis + ACTIVE 5 = 5 = 5 (page, export, button), Invested /
Value / Gain totals and KPIs = the filtered analytics; the spec's step 3 (AMC Axis + ACTIVE +
Loss on Overview, both buttons): 0 funds on the page ("No data for this filter"), the files
carry the filter, 0 rows and "No fund matches this filter."; DSP Healthcare 1 redemption on
20-Jun-2024 and 2 lots; FY 2024-25 STCG ₹300 / LTCG ₹0 = L5 (6 lot sales in 2 funds, all under
a year), banner in the README; projection ₹23,23,391 (PDF and the Excel Summary); both buttons
of every page build clean files; Overview with Plan Direct + ACTIVE + Gain: 14 funds, totals
equal the page; openpyxl 0 warnings, pypdf strict 0 errors; warm full Excel 0.8 s, PDF 1.3 s;
files only in the exports folder, none tracked. Fixed from the real files (synthetic
regression tests): a blank Leak path (a SIP-active Regular fund with a blank SIP amount; page
and export), two funds on one chart row (names equal after the cut), no MF Code note on Fund
Detail; on the 18-Dec re-run, the empty-filter export (only Fund Detail had the note) and the
spec's test list (formula evaluation, five exports, PDF page range, advice guard) were
closed. Explained: the summary sheet's URN / Folio columns also hold its Total / XIRR
calculation blocks (81 decimals; the real scan skips decimals, which no folio or URN is); the
default tax year FY 2025-26 has no sales (sheet as-on 06-Apr-2025); L5 reads Axis Mid Cap's
two-clause exit-load text as 1% within 5 years (shown as on the page; window to 2030); no
browser walkthrough (AppTest button presses plus an HTTP smoke test of the 10 routes); real
exports written outside the OneDrive-synced project.

Deviations: the bridge is the one named app -> export exception; the L7 placeholder test became
its L8 successor; an extra `home` view (Home's data health); long series are Excel-only; the
project lives in the OneDrive-synced Documents folder, so files in `data/exports/` are uploaded by
OneDrive (not by the app): set `export.dir` to a local folder outside OneDrive to keep them off
the cloud (the real-data acceptance writes to `MF_EXPORT_DIR`).

## Release (L9)

L9 verifies, hardens and documents; it adds no feature. Each fix below came with a synthetic
regression test. Release checklist, run before every push:

1. **Clean install.** Copy the pushable files (`git ls-files --cached --others
   --exclude-standard`; never `data/`, `.venv`, `.env`, workbooks or databases) to a folder
   outside the project, `git init` there (the git-based guards need a work tree; no commit),
   `py -3.13 -m venv .venv`, `python -m pip install -r requirements-dev.txt`, `pytest -q`,
   `ruff check .`, `ruff format --check .`, then `streamlit run app/Home.py --server.headless
   true --server.port 8502` and `/_stcore/health` = `ok`.
2. **Pins.** `requirements.txt`: exact `==` pins of every runtime import (tested on Python
   3.13.5; `pyproject.toml` `requires-python = ">=3.13,<3.14"`); `requirements-dev.txt` adds
   pytest, pytest-cov, ruff, pypdf. Optional, with a comment each: `kaleido` (without it, or
   without Edge / Chrome, exports hold the tables only) and `anthropic` (without it AI stays
   off: `get_provider` returns `DisabledProvider`).
3. **Full pass and coverage.** `pytest --cov=ingest --cov=quality --cov=refdata --cov=core
   --cov=analytics --cov=ai --cov=export --cov=viz --cov=app --cov-report=term-missing`;
   targets: every core package >= 85%, `app` >= 70%.
4. **Guards** (never edited to pass): `tests/test_architecture.py` (layer imports incl. `viz/`
   and `export/`; streamlit only in `app/`), `tests/test_l6_security.py` (no key literal; the
   key's env-var name read in one place), `tests/test_l6_privacy.py` / `test_l6_e2e.py`
   (`preview_payload` holds no identifier), `tests/test_l8_advice.py` (no advice words),
   `tests/test_l8_privacy.py` (exports), and `tests/test_l9_release.py`: the pins cover every
   third-party import and equal what is installed; the Python version is recorded;
   `.gitignore` covers data, caches, secrets and exports; no pushable file holds a key-like
   string, an API-key assignment, a real-looking password / PIN / OTP, a fixture secret
   outside `tests/` or an 8+ digit number outside `tests/`; nothing over 5 MB; no data or
   secret file is pushable; the docs exist, name every page, give no advice and match the
   code (commands, options, settings, quoted labels); this file has every contract; the
   CHANGELOG has every layer.
5. **Secrets scan** of every pushable file against the real workbook's credential values,
   folios, URNs and MF Codes, held in memory (counts and file paths only); `git log --all
   --oneline -- "*.xlsx" "*.db" ".env"` once there are commits (any hit: stop, tell the user,
   never rewrite history).
6. **Docs.** `README.md` (requirements, install, first run, configuration, running, exports,
   tests, privacy, limitations, troubleshooting), `docs/USER_GUIDE.md` (every page for a
   non-coder), `docs/ARCHITECTURE.md` (layers, import rules, contracts, signs), `CHANGELOG.md`.
   No `LICENSE`: the user chooses one.

`scripts.pipeline.run_all(workbook, as_on="sheet", offline=True, *, overrides_path=None,
db_path=None, export_cfg=None, now=None) -> RunAll(ingest, validation, matches, model, result,
bundle, overview, summary, view, excel, pdf, seconds)`: the app's chain without streamlit
(`app.components.data.read_source` + `run_pipeline`), the L6 template summary, the Overview
headline figures and one Overview Excel + PDF built with the bridge's context. Offline it
never touches the network (`tests/test_l9_pipeline.py`, synthetic).

`tests/test_release_real.py` (opt-in `MF_REAL_WORKBOOK`; a sqlite-backup copy of the NAV
cache, an empty temporary overrides file, offline, AI off, exports to `MF_EXPORT_DIR` or a
temp folder): 1 the chain runs; 2 value L4 = L5 = L7 Overview = L8 Excel Summary within Rs 1,
XIRR within 0.01 pp, 55 holdings = 54 ACTIVE + 1 EXITED; 3 ledger-XIRR anchors (Axis Growth
Opp 14.066%, Canara Robeco 12.167%, DSP Healthcare 6.886%, Nippon Momentum -16.896%) and the
projection Rs 23,23,391; 4 no credential, folio, URN or fund-key value in the run files, the
L6 summary, the flags, the text of all 10 pages or the button files of Home, Overview, Fund
Explorer and Fund Detail, and no MF Code in any of them; 5 a re-run is identical
(Excel data sheets hashed, PDF text, summary); 6 a warm run under 60 s; 7 files stay in the
exports folder. Failure messages carry counts only.

Opt-in tests (skipped otherwise; 103 skips in a plain run): `MF_REAL_WORKBOOK` ->
`test_l1_real` (18), `test_l2_real` (11), `test_l4_real` (13), `test_l5_real` (14),
`test_l6_real` (7), `test_l7_real` (12), `test_l8_real` (12), `test_release_real` (7); with
`MF_ONLINE=1` too -> `test_l3_real` (7); with an API key and `MF_ONLINE=1` -> the 2 LLM checks
of `test_l6_real`. Conditional skips that do not fire in a full install: `test_l0_setup`
optional imports (kaleido, anthropic) and the git-based release guards outside a git work
tree.

Xfail decision: one, `tests/test_l4_real.py::test_criterion_3_at_least_50_of_54_units_within_half_a_percent`
(strict), KEEP: 45 of 54 active holdings are within 0.5% (47 with the two duplicate rows
accepted); the nine gaps are sheet-data facts pinned by scheme code (see "Core model contract
(L4)"); the model follows the ledger.

Fixes in L9: `.gitignore` (`!tests/fixtures/**` un-ignored the fixtures' `__pycache__`; PDF /
PNG not ignored); `ai.provider.get_provider` with `ai.provider: claude`, a key and no
`anthropic` package crashed (now `DisabledProvider`); the HIGH_CORRELATION_PAIR detail quoted
fund keys, which embed the folio (now display names; 33 hits on the real workbook);
`analytics.flags.correlation_pairs` relied on a pandas default about to change
(Pandas4Warning; dates now aligned with an explicit `sort=False`); the Home export showed
the sheet's MF Codes in CODE_MISMATCH messages that the page masks (4 per file on the real
workbook); AppTest page tests listed the real `data/exports/` folder (an autouse fixture in
`tests/conftest.py` gives them an empty temporary folder); an Explorer page test skipped on
any page exception (now an assertion); two module fixtures left the NAV cache connection open
(ResourceWarning);
folio-like numbers in synthetic fixtures / tests and one MF Code in `tests/test_l2_real.py`
were real values (now made up, or looked up from the workbook at run time);
`scripts/inspect.py`'s docstring claimed synthetic data only; the Explorer and Fund Detail
exports carried the sheet's MF Code (27 and 3 hits on the synthetic letter-code variant;
removed, see Deviations); the app's first load on the real workbook took 16.4 s with a warm
cache (L7 limit 15 s), so `analyze` was sped up from 7.2 s to about 4.3 s with identical
results (every output hashed before and after): `core.timeseries.portfolio_series`' default
call is memoised for the last model (one slot: a weak reference to the model plus the
identity of the frames it reads; callers get copies), `analytics.common.as_series` converts
each NAV history frame once (memo checked by row count, first / last date and NAV sum; an
already-clean series is copied without re-parsing), `fund_returns` / `ledger_flows` /
`fund_flow_rows` / `core.cashflows._terminal` read plain lists (`core.cashflows.fund_tuples`)
instead of filtering frames per fund, `xirr_detail` reads its two day limits without
deep-copying the settings, and `replay(..., series=False)` skips the daily proxy series the
cost-leak and Nifty 50 replays never read (`tests/test_l9_speed.py`); "How to run" below gave
`pytest tests/test_l8_*.py` and `pytest tests/test_l9_*.py`, which PowerShell hands to pytest
unexpanded (exit 4, "file or directory not found"), now
`pytest (Get-ChildItem tests\test_l9_*.py).FullName`
(`tests/test_l9_regressions.py::test_documented_commands_work_as_written_in_powershell`, which
also checks every `scripts.inspect` option quoted in a PowerShell block of any doc, this file
included); `scripts.inspect l2` did not take `--offline`, which the L9-b manual checks pass as
for l3 to l6 (now it refuses a Google Sheets link, the one network path of L1 / L2:
`tests/test_l9_regressions.py::test_l2_offline_gives_the_same_report_and_refuses_only_a_link`).

Deviations: `run_all` lives in `scripts/pipeline.py` (outside the layers; it uses the pure
`app.components.data` facade, not streamlit). The L8 design exported the sheet's MF Code as
typed (Explorer's column, the Fund Detail field), which the L9 security line "no MF Code in an
exported file" does not allow; L9-a applied the spec default: removed from both, masked like a
folio in every export, the AMFI code kept
(`tests/test_l9_regressions.py::test_no_export_carries_the_sheet_mf_code`). The original
workbook with credential columns N-Q was not available (`MF_REAL_WORKBOOK` points to the
cleaned copy, which has no credential columns), so the credential set of the scans is empty.
No browser tooling: AppTest page runs and button presses plus an HTTP check of the 10 routes
stand in for the browser walk-through.

## L9-a complete

Status: complete (19-Dec-2026). No commit, push, tag, branch or `LICENSE`. Every check below
was re-run on the final files; no guard was edited and no threshold raised.

**Step 1 timings** (real workbook, warm NAV cache, `test_l7_real.py::test_12`, limit 15 s
unchanged): first load 16.4 / 15.9 s before -> 12.8 / 12.9 s after; `analyze` 7.2 s -> about
4.3 s (4.1 to 4.8 s in the final runs), every output hashed identical before and after (61
digests). Pandas warnings 1 -> 0: `analytics/flags.py` passes `sort=False`; the other
`pd.concat` calls in `analytics/`, `ai/`, `export/`, `viz/` and `app/` are axis 0 or
`join="inner"` (no change). Regression tests: `tests/test_l9_speed.py` (15).

**Coverage** (the release coverage command in the clean copy: 2258 passed, 103 skipped, exit 0;
2 h 10 min under coverage, 7.8 min without):

| Package | Statements | Missed | Cover | Target |
|---|---|---|---|---|
| ingest | 573 | 4 | 99.3% | 85% |
| quality | 505 | 0 | 100.0% | 85% |
| refdata | 871 | 1 | 99.9% | 85% |
| core | 1036 | 29 | 97.2% | 85% |
| analytics | 1778 | 47 | 97.4% | 85% |
| ai | 973 | 24 | 97.5% | 85% |
| export | 1560 | 91 | 94.2% | 85% |
| viz | 562 | 15 | 97.3% | 85% |
| app | 1587 | 135 | 91.5% | 70% |
| total | 9445 | 346 | 96% | |

Lowest files: `app/Home.py` 74%, `app/components/loader.py` 75%. No test was added for coverage.

**Xfail and skips.** One xfail, KEEP: `test_l4_real.py` criterion 3 (strict; the nine sheet gaps
pinned by scheme code, see "Release (L9)"). Skips: 103 in a plain run, all opt-in preconditions,
kept: `MF_REAL_WORKBOOK` (l1 18, l2 11, l4 13, l5 14, l6 7, l7 12, l8 12, release 7), plus
`MF_ONLINE=1` (l3 7), plus an API key and `MF_ONLINE=1` (the 2 LLM checks of l6). With the
workbook: l1-l8 real 86 passed, 2 skipped (LLM), 1 xfailed; release 7 passed; online l3 7 passed.

**Clean install** (scratchpad copy of the 216 pushable files, `git init`, no commit):
`py -3.13 -m venv`, `requirements.txt` only: pip check clean, every module imports,
`/_stcore/health` ok on port 8502, the 10 routes answer 200; then `requirements-dev.txt`:
`pytest -q` 2257 passed, 103 skipped, 0 warnings (the 2258th test came later); `ruff check .`
and `ruff format --check .` clean. Versions: Python 3.13.5, streamlit 1.68.0, pandas 3.1.2,
numpy 2.5.5, scipy 1.18.1, scikit-learn 1.10.0, plotly 7.2.0, openpyxl 3.1.5, reportlab 5.1.3,
requests 2.34.2, RapidFuzz 3.14.7, PyYAML 6.0.4, python-dotenv 1.2.4, pyarrow 26.0.1, kaleido
1.5.2 and anthropic 2.20.0 (optional), pytest 9.2.0, pytest-cov 7.1.0, ruff 0.17.7, pypdf 7.4.0.

**Docs commands** (clean copy, PowerShell, as written). README: install; first run from an empty
cache (`l3` exit 0 in 80 s, `l5` exit 0 in 23 s; 53 MATCHED, equal to the dev tree's, plus the 2
NEEDS_CONFIRMATION the user decided by hand; with those 2 set, 55 MATCHED and analytics equal to
the dev tree's except NAV rows after the sheet date); the real-data block; online `test_l3_real`;
the four ways to start the app; `Set-ExecutionPolicy` with `-WhatIf`. This file's "How to run":
30 `scripts.inspect` commands exit 0 with no traceback; the two glob pytest commands failed in
PowerShell and were fixed (now 42 passed; 573 passed, 12 skipped).

**Secrets and history** (values held in memory from `MF_REAL_WORKBOOK`, counts only): 216 files;
credential columns 0 (the cleaned workbook has none); 84 folio / URN values, 0 hits; 54 MF
Codes, 0 hits; key pattern 0; API-key assignments 0; real-looking password / PIN / OTP 0; files
over 5 MB 0. Columns N-Q: 58 cells, 53 values, 0 credential-like headers; 7 hits of 2 values in
`ingest/columns.py`, `tests/fixtures/make_messy_workbook.py` and `tests/test_l1_columns.py` are
the summary sheet's own header labels (row 2, columns N and O, known column aliases): no action.
History: 0 commits, nothing to scan. `git check-ignore` confirms data, `.venv`, `.env`,
workbooks, databases, CSV, PDF, coverage files, caches and exports are ignored.

**Pushable files**: 216 (root 7, ai 11, analytics 13, app 21, config 4, core 12, data 1 (only
`.gitkeep`), docs 2, export 6, ingest 8, quality 7, refdata 10, scripts 3, tests 107, viz 4).

**Decisions**: the app was started headless in every check (no browser window in an unattended
run); this file's two coverage subsets (the L6 package list; `--cov=export --cov=viz`) are
covered by the release coverage run (same tests, a superset of packages); `ruff format .` is
checked as `ruff format --check .` (no-op on a formatted tree); `l6 --provider claude` and the
LLM checks were not run (a key would make a paid call); the sheet's MF Code is never exported
(spec default); `config/settings.yaml` keeps its mixed line endings (YAML reads both); `LICENSE`
is left to the user.

## L9-b complete

Status: complete (19-Dec-2026). Every manual terminal check from L0 to L9 and the final
whole-project check, on the real workbook (`MF_REAL_WORKBOOK`), offline, sheet as-on unless
stated. No commit, push, tag, branch or `LICENSE`; no guard edited, no threshold raised.

**C. Manual terminal steps**

| Step | Commands | Result |
|---|---|---|
| 1 Suite | `pytest -q`; `pytest -q -p no:warnings`; `pytest --collect-only -q` | 2259 passed, 103 skipped, 0 warnings; 2362 collected. The first `pytest -q` failed 1 test: this file gained `l2 [--offline]` while that run held the parser it had imported before the change; the other two runs and the final re-run pass |
| 2 Layer demos | 21 `scripts.inspect` commands | 21 exit 0, 0 tracebacks (lines below) |
| 3 Real-data tests | the 8 layer files and the release file, `-v` | 93 passed, 9 skipped, 1 xfailed, 0 warnings |
| 4 App and exports | streamlit headless on port 8501; the full portfolio exported | health ok in 5 s, 10 routes 200, stopped by PID; Excel 104,894 bytes and PDF 264,987 bytes (8 pages) in `data/exports/`, git-ignored, 0 folio, URN, MF Code or fund-key hits |
| 5 Git | `git status` (also `--porcelain --ignored`), `git check-ignore -v`, `git ls-files`, `git log --all` for workbooks, databases and `.env`, `git diff --stat` | 0 commits, 0 tracked, 21 untracked entries, the history scan and the diff print nothing |
| 6 Lint | `ruff check .`, `ruff format --check .`, `ruff check . --statistics` | clean; 208 files formatted; no statistics |

Demo lines (exit 0 each): `l0` "L0 OK"; `-h` usage; `l1` 649 of 649 rows kept; `l2 --offline`
27 issues (ERROR 1, WARNING 17, INFO 9); `l3 --offline` MATCHED 55; `l4` as-on 2025-04-06
(sheet) and 2026-12-17 (latest), DSP Healthcare 2 lots and 1 sale, 6 CSV files; `l5` value
₹55,70,959.85, XIRR 11.70%, cost leak ₹84,193.92, FY 2025-26 tax ₹0.00, 157 flags, 15 SIP
report rows, 25 CSV files; `l6` provider disabled, 2 clusters (silhouette 0.418, 54 funds), the
template answer "20 active fund(s) are below cost" (verified), monthly summary 2025-04
(verified), 0 cleanup proposals (11 unread exit-load texts), payload 44,689 bytes with 0
folio, URN, MF Code or fund-key hits. Real-data tests per file: l1 18, l2 11, l4 12 and 1
xfail, l5 14, l6 7 (the 2 LLM checks skipped: key and `MF_ONLINE=1`), l7 12, l8 12, release 7
passed; l3 7 skipped (needs `MF_ONLINE=1`; 7 of 7 passed online in L9-a).

**D. Layer sweep**

| Layer | Synthetic tests (all pass) | Real data | Demo or check |
|---|---|---|---|
| L0 | 86 | none | `l0`, `-h` exit 0 |
| L1 | 136 | 18 passed | `l1` exit 0 |
| L2 | 69 | 11 passed | `l2 --offline` exit 0 |
| L3 | 106 | 7 skipped (online) | `l3 --offline` exit 0 |
| L4 | 313 | 12 passed, 1 xfail | 4 `l4` runs exit 0 |
| L5 | 448 | 14 passed | 6 `l5` runs exit 0 |
| L6 | 101 | 7 passed, 2 skipped (LLM) | 6 `l6` runs exit 0 |
| L7 | 154 | 12 passed | app health ok, 10 routes 200 |
| L8 | 573 | 12 passed | full export, 0 identifiers |
| L9 | 43 | 7 passed | git, lint and secrets clean |
| Guards (architecture, security) | 230 | none | none |

**Consistency** (one `run_all` on a copy of the NAV cache with no decisions): value L4 = L5 = L7
Overview = L8 view = L8 Excel Summary = ₹55,70,960 (difference ₹0.00); XIRR 11.70% at every
layer (difference 0.0000 pp); 55 holdings = 54 active + 1 exited; ledger XIRR anchors Axis
Growth Opp 14.066%, Canara Robeco 12.167%, DSP Healthcare 6.886%, Nippon India Nifty 500
Momentum 50 -16.896% (each within 0.0004 pp); projection ₹23,23,391 (₹10,000 a month, 10
years, 12%).

**Browser walk-through**: no browser tooling. AppTest runs every page on the real workbook
(`test_l7_real.py`; `test_release_real.py` checks 2 to 4: the page values, the text of all 10
pages and the button files), and the 10 routes answer 200 over HTTP.

**Leftovers**: library code has no TODO, FIXME, `print(` or placeholder text. "Export arrives in
L8" is only in `tests/test_l7_export_placeholder.py`, which asserts it is gone; `palette:
placeholder` is a settings value (the reference palette's name), never on screen.

**Repo cleanliness**: 216 pushable files (none added in L9-b; changed: `scripts/inspect.py`,
`tests/test_l9_regressions.py`, this file, `CHANGELOG.md`); no file over 5 MB; under `data/`
only `.gitkeep` is pushable; `config/settings.yaml` keeps its mixed line endings. The secrets
scan of the final files: 0 folio, URN, MF Code, key or credential hits; columns N-Q 8 hits, all
the summary sheet's header labels (one is the word Target in the coverage table above).

**Fix in L9-b**: `scripts.inspect l2 --offline` (see "Fixes in L9").

**Decisions**: `l4 --fund` and `l4 --csv` ran with `--as-on sheet --offline`, like the other
demos (no network, the acceptance as-on); the CSV folders under `$env:TEMP` existed before this
run and were left in place; the real-data tests wrote their exports to `MF_EXPORT_DIR` outside
OneDrive; `test_l3_real` was not run online (the accepted NAV cache stays as it is); the full
export sits in `data/exports/`, which OneDrive syncs (masked: no folio, URN, MF Code or key).

**E. Before you push**

| Item | State |
|---|---|
| `LICENSE` | not created: the user chooses one |
| History | 0 commits; `git log --all` for workbooks, databases and `.env` prints nothing |
| Xfail | 1, KEEP (L4 criterion 3, strict; the nine sheet gaps are pinned by scheme code) |
| Pushable files | 216: root 7, ai 11, analytics 13, app 21, config 4, core 12, data 1, docs 2, export 6, ingest 8, quality 7, refdata 10, scripts 3, tests 107, viz 4 |

Verdict: READY TO PUSH after 1 user item (the `LICENSE`).

## L9 resumed

Status: complete (19-Dec-2026). No commit, push, tag, branch or `LICENSE`; no guard edited, no
threshold raised; no repo file changed except this section.

**Scratchpad scan** (the session's temporary folder, outside the repo; the real workbook's 84
folio / URN values, 54 MF Codes and 55 fund keys held in memory; counts and paths only):
- before: 407 files, 4 with hits (three demo outputs and a NAV-cache copy, 177 hits in all);
  deleted: the demo output folder (21 files), the export temp folder (the NAV-cache copy) and
  two error logs;
- byte rescan: 384 files, 0 with hits;
- the byte scan cannot read compressed files, so the text inside every PDF, workbook and
  database was scanned too: 3 L1 / L2 demo workbooks from 14-Dec (the fixture as it was before
  L9-a made its folio-like numbers up) held 78 hits; their 3 folders were deleted (5 files);
  rescan 0 hits;
- the clean copy equals the dev tree: 216 pushable files, 0 missing, 0 differing, 0 extra.

**Steps**: every L9-a step (timings, coverage, xfail and skips, clean install, doc commands,
secrets and history, pushable files) and every L9-b step (suite, 21 demos, real-data tests, app
and exports, git, lint, layer sweep, consistency, leftovers) is DONE with the evidence above;
none was NOT DONE. Re-run after this section: the L9 release and regression guards and
`ruff check .` / `ruff format --check .`.

Verdict: READY TO PUSH after 1 user item (the `LICENSE`).

## Hard rules

1. Never read, store, log, print or send columns whose header looks like a credential
   (url, user id, login, password, pin, otp).
2. Never use or commit the user's real workbook in tests. Tests use synthetic fixtures in
   `tests/fixtures/` (generated into `tmp_path`, never committed). The real workbook may be used
   ONLY by opt-in tests reading a path from `MF_REAL_WORKBOOK`; it is never copied into the repo.
3. `analytics/`, `core/`, `ingest/`, `quality/`, `refdata/` are pure Python, with no Streamlit
   imports. Streamlit lives only in `app/`.
4. A layer may only import from layers below it.
5. Money is formatted with `core.utils.fmt_inr`; dates are parsed with `core.utils.to_date`
   (day-first, Excel serials supported). Amounts are parsed with `core.utils.parse_money`.
6. Scheme identification (L3, AMFI) and valuation (user-entered current NAV) stay separate: never
   substitute an AMFI NAV for the user's current NAV, never validate the current NAV against AMFI.
7. No buy/sell advice, no NAV prediction. Projections and tax figures are labelled estimates.

## Shared utilities (`core/utils.py`)
`PROJECT_ROOT`, `load_config(name)` (cached; treat result as read-only), `get_logger(name)`,
`to_date`, `parse_money`, `fmt_inr(amount, decimals=2, compact=False)`, `fmt_pct(fraction)`.

## Layer protocol (every layer)
1. Implement.
2. Write tests in `tests/test_<layer>_*.py` (e.g. `tests/test_l1_reader.py`).
3. Run `pytest -q`; fix until all green.
4. Run `ruff check .` and `ruff format .`.
5. Report. Never mark a layer done with failing tests.

## How to run (Windows / PowerShell)
```powershell
.\.venv\Scripts\Activate.ps1
pytest -q
pytest --cov=ingest --cov=quality --cov=refdata --cov=core --cov=analytics --cov=ai --cov-report=term-missing
python -m scripts.inspect l1 <workbook> [--fund "<name>"]   # layer demo
python -m scripts.inspect l2 <workbook> --overrides <tmp>\ov.json [--accept ID] [--offline]
python -m scripts.inspect l3 <workbook> [--db PATH] [--refresh] [--offline] [--fund TEXT]
python -m scripts.inspect l3 --scheme "<text>"            # search the scheme master
python -m scripts.inspect nav <workbook> [--set FUND_KEY NAV [--as-of DATE]] [--clear KEY]
python -m scripts.inspect l4 <workbook> [--as-on latest|sheet|DATE] [--fund TEXT] [--lots] [--sales] [--series] [--warnings] [--offline] [--overrides <tmp>\ov.json] [--csv OUTDIR]
$env:MF_REAL_WORKBOOK="<path outside the repo>"; pytest tests/test_l4_real.py -s   # real-data L4 acceptance
python -m scripts.inspect l5 <workbook> [--as-on latest|sheet|DATE] [--fund TEXT] [--flags] [--tax] [--sip] [--costs] [--split DIM] [--warnings] [--offline] [--overrides <tmp>\ov.json] [--csv OUTDIR]
$env:MF_REAL_WORKBOOK="<path outside the repo>"; pytest tests/test_l5_real.py   # real-data L5 acceptance (offline)
python -m scripts.inspect l6 <workbook> [--as-on latest|sheet|DATE] [--offline] [--overrides <tmp>\ov.json] [--ask "QUESTION"] [--summary [YYYY-MM]] [--cluster] [--cleanup] [--preview-payload] [--provider disabled|claude] [--csv OUTDIR]
$env:MF_REAL_WORKBOOK="<path outside the repo>"; pytest tests/test_l6_real.py -s   # real-data L6 acceptance (offline, AI disabled)
$env:MF_ONLINE=1; pytest tests/test_l3_real.py -s       # real AMFI/mfapi (with MF_REAL_WORKBOOK)
ruff check . ; ruff format .
streamlit run app/Home.py   # from L7 on
$env:MF_REAL_WORKBOOK="<path outside the repo>"; pytest tests/test_l7_real.py -v -s   # real-data L7 acceptance (offline, AI off)
pytest (Get-ChildItem tests\test_l8_*.py).FullName -v ; pytest --cov=export --cov=viz --cov-report=term-missing   # L8 (PowerShell passes tests/test_l8_*.py to pytest unexpanded)
$env:MF_REAL_WORKBOOK="<path outside the repo>"; $env:MF_EXPORT_DIR="<local folder outside OneDrive>"; pytest tests/test_l8_real.py -v -s   # real-data L8 acceptance
pytest (Get-ChildItem tests\test_l9_*.py).FullName -v   # L9 release guards, run_all and regressions (synthetic)
pytest --cov=ingest --cov=quality --cov=refdata --cov=core --cov=analytics --cov=ai --cov=export --cov=viz --cov=app --cov-report=term-missing   # release coverage
$env:MF_REAL_WORKBOOK="<path outside the repo>"; $env:MF_EXPORT_DIR="<local folder outside OneDrive>"; pytest tests/test_release_real.py -v -s   # real-data L9 release acceptance
ruff check . ; ruff format --check .
```
The venv uses Python 3.13 (3.12 not installed on this machine).
