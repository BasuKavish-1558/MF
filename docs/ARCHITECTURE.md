# MF Analyzer: architecture

The full specification is `CLAUDE.md`; this file is the overview: layers, import rules, the
data contracts between layers and the sign conventions.

## Layers

Each layer depends only on the layers below it. Data flows upward:

```
 workbook (.xlsx / .csv / Google Sheets link)
    |
 L1 ingest/      read, find the ledger and summary sheets, drop login columns, parse rows
    |              -> IngestResult(transactions, funds_meta, as_on_date, report, warnings)
 L2 quality/     detect data issues, apply accepted fixes (user overrides)
    |              -> ValidationResult(clean_transactions, funds_meta, links, issues, ...)
 L3 refdata/     AMFI scheme list, NAV history cache (SQLite), scheme matcher, benchmarks
    |              -> matches DataFrame (MATCHED / NEEDS_CONFIRMATION / UNMATCHED)
 L4 core/        units, FIFO lots, holdings, valuation (user-entered NAV), time series
    |              -> PortfolioModel
 L5 analytics/   returns (XIRR, TWR), risk, allocation, benchmark, costs, tax, exit load,
    |            SIP, projections, flags        -> AnalyticsResult
 L6 ai/          provider (optional Claude), facts, Q&A, monthly summary, clustering, cleanup
    |
 L7 app/ + viz/  Streamlit pages and components; figure builders, palette, formats (viz/)
    |
 L8 export/      ExportView per page -> Excel (openpyxl) and PDF (reportlab), charts (kaleido)
```

`core/utils.py` and `config/` are L0: shared helpers (`load_config`, `to_date`,
`parse_money`, `fmt_inr`, `fmt_pct`, `get_logger`) and the YAML settings. `scripts/` (CLI and
the release pipeline `scripts.pipeline.run_all`) and `tests/` sit outside the layers and may
import any of them.

## Import rules

Enforced by `tests/test_architecture.py` (never edited to make code pass).

| Package | May import (project) | Notes |
|---|---|---|
| `core/utils.py`, `config/` (L0) | nothing above L0 | |
| `ingest/` (L1) | `core.utils` | |
| `quality/` (L2) | `core.utils`, `ingest` | |
| `refdata/` (L3) | `core.utils` | all HTTP through `refdata.http` |
| `core/` (L4) | `core.utils`, `ingest`, `quality`, `refdata` | `core/current_nav.py` and `core/valuation.py` never import `refdata` |
| `analytics/` (L5) | `core`, `refdata` | no streamlit, plotly or anthropic |
| `ai/` (L6) | `core`, `refdata`, `analytics` | `anthropic` only in `ai/provider.py` |
| `app/` (L7) | everything below; pages only through facades | streamlit only here; `app/components/data.py` stays streamlit-free |
| `viz/` (L7) | `viz` only (+ plotly, pandas, pure stdlib) | no I/O |
| `export/` (L8) | `core`, `analytics`, `viz` | no streamlit, app, ai, ingest, quality, refdata, network |
| `app/components/exports.py` | `export` | the one app module that imports `export` |
| `scripts/`, `tests/` | anything (`anthropic` only via `ai.provider`) | layers never import them |

`analytics/`, `core/`, `ingest/`, `quality/` and `refdata/` are pure Python (no Streamlit).

## Data contracts

### `transactions_df` (L1 -> L2 -> L4)

`txn_id, fund_key, fund_name_raw, folio, date, type, amount, nav, src_sheet, src_row`, then
`code_raw, block_id, link_id, parse_note` (L1) and `quality_flags` (L2).

- `type`: `BUY`, `REDEEM`, `SWITCH_IN`, `SWITCH_OUT`, `VALUATION` (a snapshot of the current
  value, not a cash flow; its `nav` is the current NAV the user typed).
- `amount`: signed, see below. `date`: `datetime.date` or null. `src_row`: 1-based sheet row.
- `fund_key`: slug of the fund name + `__` + folio digits (so it is treated as an identifier).
- `link_id`: shared by a `SWITCH_OUT` / `SWITCH_IN` pair.

`funds_meta_df` (summary sheet): `name_raw, urn, folio, sip_amount, sip_day, mode, start_date,
agent, category, target, exit_load_text, sheet_installments, sheet_invested, sheet_value,
sheet_interest, sheet_xirr, src_row`.

### `PortfolioModel` (L4: `core.model.build_portfolio`)

`as_on, as_on_mode (latest | sheet | date), transactions (+ nav_used, nav_source, amfi_nav,
nav_dev_pct, units), lots_df, sales_df, holdings, warnings, warnings_df, notes, totals,
events_df, histories, settings`; methods `cashflows(fund_key=None)` and
`series(fund_key=None)`.

- `holdings`: one row per fund key: units held, invested / withdrawn (gross, external,
  switched), `current_value`, `cost_of_holding`, `realised_gain`, `unrealised_gain`,
  `total_gain`, `status` (ACTIVE / EXITED), `value_source` (model / sheet / missing), plan,
  matched scheme code.
- Current value = units held x the user-entered current NAV. An AMFI NAV is never substituted
  for it (hard rule 6).

### `AnalyticsResult` (L5: `analytics.run.analyze`, frozen)

`as_on, rules_version, fund_metrics, portfolio, splits, benchmark_df, cost_df, cost_summary,
tax_realised, tax_unrealised, harvest, elss, exit_load_df, exit_timeline, sip_report,
sip_recon, sip_calendar, upcoming, flags, warnings, notes, holdings, histories,
identifiers`.

- Rates are decimals (0.12 = 12%); a rate that cannot be computed is `None`, never NaN.
- `portfolio`: `as_on, current_value, invested_gross, external_invested, total_gain,
  abs_return, xirr, xirr_flag, twr, twr_annualised, twr_days, twr_series, risk, vs_nifty50,
  vs_category, cost_leak_total, cost_leak_10y, monthly_sip_outflow, n_active, n_exited`.
- `flags`: `code, severity, fund_key, title, detail, metric, threshold` (titles and details
  name funds by display name).
- `identifiers`: folios, MF Codes, fund keys: the block list for AI payloads, screens and
  exports.
- Tax, cost-leak and projection outputs are labelled estimates.

### `ExportView` (L8: `export.views.build_view`, frozen)

`page, title, tables (name -> display frame), kpis (label -> value), charts (ChartSpec),
filter_text, as_on, rules_version, kinds (column -> money / rate / date / ...), totals
(table -> {column: "sum" | ("analytics", value)}), notes, excel_only, footer, generated,
identifiers`.

- Every table has passed `privacy_scrub` (URN, login, key and source columns dropped; folios
  masked to `XXXX` + last 4 digits) and every text `scrub_text`.
- `export.excel.build_workbook(view, path, cfg)` and `export.pdf.build_pdf(view, path, cfg)`
  write only under `export.dir`, never over an existing file.

## Sign conventions

| Quantity | Convention |
|---|---|
| Ledger `amount` | negative = money invested, positive = money received |
| `units` | purchases positive, redemptions negative |
| Lot `cost`, sale `proceeds` | positive money |
| `cost_of_holding` | remaining cost of the open lots |
| `realised_gain` | sum of the sale gains (FIFO) |
| `total_gain` | `current_value` + `withdrawn_gross` - `invested_gross` |
| `unrealised_gain` | `current_value` - `cost_of_holding` |
| Investor cash flows (`cashflows()`, XIRR) | invested negative, received and current value positive |
| Rates | decimals; percent only when formatted (`fmt_pct`) |
| Money on screen and in files | Indian grouping (`fmt_inr`: ₹12,34,567) |

Identities checked on the real workbook (`tests/test_l4_real.py`): `invested_gross` -
`withdrawn_gross` + `total_gain` = `current_value`; the sum of a fund's cash flows = its
`total_gain`.

## The whole chain in one call

`scripts.pipeline.run_all(workbook, as_on="sheet", offline=True, ...)` runs L1 -> L8 the way
the app does (without Streamlit) and returns the validation result, matches, model, analytics
result, the L6 summary, the Overview figures and one Excel and one PDF export. It backs the
release checks in `tests/test_l9_pipeline.py` (synthetic) and `tests/test_release_real.py`
(your workbook, opt-in).
