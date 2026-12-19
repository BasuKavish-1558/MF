# Changelog

One entry per layer, in build order. Dates are when each layer was accepted (IST).

## After L9 (2026-12-19)

- Allocation page: a chart picker (group by, measure, chart type; "Draw chart") with a table
  under the chart. New figure builders in `viz/distribution.py` (pie, donut, bar, treemap,
  XIRR histogram with a median line) draw the existing L5 split / hierarchy numbers; no new
  maths. Tests: `tests/test_l7_chart_picker.py`.

## L9 Release (2026-12-18; accepted 2026-12-19)

- Full test pass from a clean install on Python 3.13 with exact pins (`requirements.txt`,
  `requirements-dev.txt`); coverage of every package; ruff clean.
- `scripts.pipeline.run_all`: the whole chain (L1 -> L8) in one call, used by the release
  checks `tests/test_l9_pipeline.py` (synthetic) and `tests/test_release_real.py` (opt-in).
- Release guards (`tests/test_l9_release.py`): pins cover every import, the Python version is
  recorded, `.gitignore` covers data, caches, secrets and exports, no secret or key-like
  string in any pushable file, docs match the code.
- Fixes: `.gitignore` no longer un-ignores `tests/fixtures/__pycache__` and now ignores
  `*.pdf` / `*.png`; a missing `anthropic` package with AI switched on gives "AI off" instead
  of a crash; the correlated-pair flag names funds instead of quoting their keys (which embed
  the folio); flag date alignment no longer relies on a pandas default being deprecated; page
  tests no longer read the real `data/exports/` folder; the Home export masks the sheet's
  MF Codes in issue messages, as the page does; a page test no longer skips on an
  exception; two test fixtures close the NAV cache connection; folio-like numbers in the
  synthetic fixtures and tests are now made up, and the opt-in real-data tests look the
  workbook's folios and MF Codes up at run time instead of quoting them; exports no longer
  hold the sheet's MF Code (the Explorer column and the Fund Detail field are gone, and the
  codes are masked like folios; the public AMFI code stays); two developer commands in
  `CLAUDE.md` (`pytest tests/test_l8_*.py`, `pytest tests/test_l9_*.py`) failed in
  PowerShell, which hands the pattern to pytest unexpanded: they now expand it with
  `Get-ChildItem`; `python -m scripts.inspect l2 <workbook> --offline` (the option l3 to l6
  take) stopped with "unrecognized arguments": l2 now takes `--offline`, which refuses a
  Google Sheets link (L2 itself never downloads).
- Speed: the app's first load on the real workbook fell from 16.4 s to 12.9 s (warm NAV
  cache) with identical results: the analytics build the portfolio series once, convert each
  NAV history once and read plain lists per fund.
- Docs: `README.md`, `docs/USER_GUIDE.md`, `docs/ARCHITECTURE.md`, this file.

## L8 Export (2026-12-16; re-run 2026-12-18)

- Every page exports to Excel (README, Summary, one sheet per table, live `=SUM` totals,
  native charts, Indian money format) and PDF (A4 landscape, KPI tiles, charts, tables).
- Figure builders, palette and formats moved to `viz/`; exports never overwrite, never leave
  `data/exports/`, mask folios and drop login, URN and key columns.

## L7 Presentation (2026-12-15)

- Streamlit app: Home (open the workbook, data health, issues, scheme matches) and nine pages
  (Overview, Fund Explorer, Fund Detail, Allocation, Benchmark and Costs, Tax and Exit Load,
  Projections, SIP Calendar, AI Insights), sidebar filters, cached pipeline.

## L6 AI (2026-12-15)

- Optional Claude provider (off by default; key only from the environment or `.env`), privacy
  filter on every payload, number verification, Q&A with eight fixed templates when off,
  monthly summary, fund clustering, cleanup proposals that the user applies.

## L5 Analytics (2026-12-15)

- XIRR and TWR, risk (volatility, drawdown, Sharpe, Sortino, beta), allocation splits,
  benchmark replay into index funds, cost of Regular plans, tax and exit-load estimates, ELSS
  lock-in, SIP reconciliation and calendar, projections, flags.

## L4 Core model (2026-12-15)

- Units from amounts and NAVs (stamp duty from 2020-07-01), FIFO lots, holdings, valuation
  with the user-entered current NAV, cash flows and time series.

## L3 Reference data (2026-12-14)

- AMFI scheme list and NAV history cache (SQLite), scheme matcher verified against the
  ledger's NAVs, benchmark proxies, Direct-plan counterparts.

## L2 Validation (2026-12-14)

- Data-issue detection (duplicates, ordering, missing values, summary mismatches) with
  stable issue ids and user decisions (accept / reject) saved as overrides.

## L1 Ingestion (2026-12-14)

- Reads Excel, CSV and Google Sheets links; finds the ledger and summary sheets; drops login
  and unnamed columns; parses dates, amounts, switches and valuation rows.

## L0 Foundation (2026-12-14)

- Project skeleton, settings and tax-rules files, shared utilities (dates, money parsing,
  Indian number formatting, logging), `CLAUDE.md`.
