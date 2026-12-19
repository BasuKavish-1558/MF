# MF Analyzer: user guide

This guide walks through every page of the app for someone who does not write code. Each
page states facts computed from your workbook and the NAV history cached on your computer.
Nothing in the app tells you what to do with your money: the numbers and flags are there for
you to read and judge.

To install and start the app, see `README.md`. In short: open PowerShell in the project
folder, run `.\.venv\Scripts\Activate.ps1`, then `streamlit run app/Home.py`.

## Words used on every page

- **Invested**: all money you put into a fund, including money moved in from another fund.
- **Withdrawn**: all money taken out (redemptions and moves to another fund).
- **Current value**: units you still hold x the current NAV you entered in the workbook.
- **Total gain**: current value + withdrawn - invested. It includes gains already taken out.
- **XIRR**: your yearly return, taking into account when each rupee went in and came out.
  For money held under a year it is shown "annualised over N days" and moves a lot.
- **TWR**: the return of the portfolio itself, ignoring when you added or took out money.
- **Regular / Direct plan**: the same scheme with or without a distributor's commission in its
  yearly expenses.
- **As on**: the date the figures refer to (the sheet's date, or your latest entered NAVs).
- **Estimate**: a figure computed under stated assumptions (tax rules, assumed returns).

The sidebar on every page holds **Value as on**, **Refresh NAVs** (downloads newer NAV
history) and the **filters** (fund house, type, SEBI category, plan, account, mode, status,
gain or loss, XIRR range, investment dates, name). Every page shows "Filtered: N of M funds"
and uses only the funds that pass the filters. **Reset filters** clears them.

Every chart has a **Table view** with the same numbers. Every page ends with **Export Excel**
and **Export PDF** buttons that save what the page shows (see "Exports" below).

## Home

Open your workbook here: upload it, give its path on this computer, or paste a Google Sheets
link that is shared with "anyone with the link".

- **Data health** counts what was read: holdings, transactions, issues, scheme matches, and
  the login columns that were dropped without being read.
- **Issues chart**: how many data issues of each kind were found, coloured by severity.
- **Data issues** table: each problem in the sheet (for example a repeated row or a missing
  date) with the suggested fix. Accept or reject each fix; your choice is remembered.
- **Scheme matches**: holdings whose AMFI scheme could not be decided for sure. Pick the
  right scheme from the list and press **Set match**.

## Overview

The whole portfolio (or the filtered funds) at a glance: invested, current value, total
gain, absolute return, XIRR and TWR.

- **Waterfall**: starts from the money invested, takes off the money withdrawn, adds the gains
  already taken and the gains still held, and ends at the current value.
- **Top and bottom**: the funds with the largest gains and the largest losses, longest bar
  first; gains and losses have different colours.
- **Value over time**: the portfolio's value against the money you put in, month by month
  (shown when no filter is set).

## Fund Explorer

One row per fund with its value, gain, XIRR, risk figures and flags. **Sort by** orders the
table; click a row to select that fund for Fund Detail.

- **XIRR vs volatility bubbles**: each bubble is a fund, placed by its yearly return (up) and
  how much its NAV swings (right); the bubble's size is its current value and its colour its
  category.

## Fund Detail

Everything about one fund: its numbers, the transaction ledger, the purchase lots that are
still open (first in, first out), SIP health, exit load, ELSS lock-in and its flags. The folio
is shown only as its last four digits.

- **Value over time**: the fund's value against the money you put in.
- **NAV with trades**: the fund's NAV history, with a marker on each date you invested or
  redeemed.
- **Fund vs index**: your fund's value against what the same payments would be worth in an
  index fund of its category.

## Allocation

How your money is spread. **Group by** chooses the grouping (asset class, SEBI category,
your own type, fund house, plan, account, mode or fund).

- **Donut**: each group's share of the current value; small groups are folded into "Other".
- **Invested vs current value**: two bars per group, the money put in and what it is worth.
- **Sunburst**: the same split in rings, from the broad level in the middle to single funds
  outside; click a ring to zoom in.
- **Treemap**: one box per fund, sized by current value and coloured by gain as a share of
  the money invested (one colour for gains, another for losses, grey near zero).
- **Flows (Sankey)**: how the value flows from one grouping to the next (for example fund
  house to category); band width is value.
- **Chart picker**: pick a grouping, a measure (current value, invested, total gain or weight)
  and a chart type (pie, donut, bar, treemap, or a histogram of the funds' XIRR with its
  median), then press **Draw chart**. The same numbers show in a table under the chart. A pie
  or treemap cannot show a negative total gain; the bar chart can. Changing a choice redraws
  the chart at once without recalculating anything.

## Benchmark and Costs

All figures here are estimates from the cached NAVs.

- **Fund vs index (dumbbell)**: for each fund, two dots: its XIRR and the XIRR the same
  payments would have earned in an index fund of its category; the line between them is the
  gap.
- **Portfolio vs Nifty 50**: your portfolio's value against the same payments made into a
  Nifty 50 index fund.
- **Cost of Regular plans (bars)**: for each Regular-plan fund, how much more its Direct plan
  would be worth today with the same payments.
- **Leak path (line)**: that difference projected over the next ten years under the assumed
  return in the settings.
- **Account and plan** table: how many funds of each plan sit in each account.

## Tax and Exit Load

Estimates under the tax rules file named in the banner; not tax advice. Grandfathering and
indexation are not modelled.

- **Short- and long-term gains (stacked bars)**: realised gains per fund in the chosen
  financial year, split into short-term and long-term.
- **Long-term gain exemption (gauge)**: how much of the yearly exemption on equity long-term
  gains this year's realised gains have used.
- **Exit-load windows (timeline)**: each lot still inside an exit-load period, and the date
  from which redeeming it carries no load.
- **Unrealised gains if sold at the sheet date** and **ELSS lock-in** tables: the estimate if
  every unit were redeemed at the sheet date, and the ELSS units still locked, with their
  unlock dates.

## Projections

Projections are estimates, not predictions. Enter a monthly SIP, number of years, an assumed
yearly return, a yearly step-up and a goal amount.

- **Scenario fan**: the future value of the SIP year by year under several fixed returns and
  under returns your funds have had in the past.
- The tiles **Future value of the SIP** (at your assumed return) and
  **Monthly SIP needed for the goal** answer the two questions directly.

## SIP Calendar

- **Calendar heatmap**: each SIP debit by day and month, darker for larger amounts, with
  markers on missed instalments and on possible duplicate rows.
- **Monthly outflow**: the money going into SIPs each month.
- **Upcoming debits** table: the next SIP dates from your SIP setup, marked "projected" because
  the sheet's data ends on its as-on date.

## AI Insights

Without an API key the page says "AI off" and everything still works with fixed answers built
from your numbers. With AI on, only fund names, categories, fund houses, plans and computed
numbers are sent; **Preview payload** shows exactly what would be sent, and any answer with a
number that does not match your data is replaced by the fixed answer.

- **Ask about your portfolio**: questions such as "top 5 by XIRR" or "which funds are losing
  money?".
- **Monthly summary**: a short report of the month: snapshot, changes, biggest movers, costs,
  tax notes and data quality.
- **Fund groups (scatter)**: funds placed so that funds with similar return and risk sit close
  together; each colour is a group.
- **Correlation heatmap**: how closely each pair of funds' daily returns move together (darker
  means closer).
- **Dendrogram**: a tree that joins the most similar funds first.
- **Cleanup proposals**: suggested scheme matches for unsure holdings; nothing changes until you
  tick the confirmation and press **Apply**.

## How to read the flags

A flag is a fact about your data with the number that raised it and the threshold it crossed
(thresholds are in `config/settings.yaml`, `flags:` block). A flag is not an instruction.

| Flag | What it states |
|---|---|
| UNDERPERFORMER | The fund's XIRR is more than 2 percentage points below what the same payments earned in its index proxy, after at least a year. |
| REDUNDANT_CATEGORY | Three or more active holdings are in the same SEBI category. |
| HIGH_CORRELATION_PAIR | Two holdings of different schemes have daily returns that moved together (correlation 0.95 or more). |
| CONCENTRATION_FUND | One fund is more than 15% of the portfolio value. |
| CONCENTRATION_AMC | One fund house holds more than 30% of the portfolio value. |
| REGULAR_PLAN | The holding is a Regular plan, which carries distributor commission in its expenses. |
| LOSS_MAKING | The fund's total gain is below zero. |
| SMALL_HOLDING | The fund is under 1% of the portfolio value. |
| SIP_MISSED | An expected SIP instalment has no purchase near its date. |
| SIP_DUPLICATE | Two purchases have the same date and amount (possibly a repeated row). |
| ELSS_LOCKED | ELSS units are still inside the three-year lock-in. |
| EXIT_LOAD_ACTIVE | Some units are inside an exit-load period: redeeming them at the sheet date would carry a load. |
| STALE_DATA | The workbook's latest date is more than 30 days before today. |

## Exports

**Export Excel** saves a workbook with a README sheet (what the file holds, the filter, the
tax-rules version, notes), a Summary sheet (the page's tiles) and one sheet per table, with
totals that add up the rows above them. **Export PDF** saves the same tables and the charts.
Files go to `data/exports/` on this computer and are also downloaded by the browser; nothing
is uploaded. Folios show only their last four digits, and login columns are never included.
The Fund Explorer and Fund Detail files also hold the AMFI scheme code, a public code that
is not shown on screen; the file's README sheet or last page says so. The MF Code from your
sheet is never included in a file.
