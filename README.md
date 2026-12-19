# MF Analyzer

A single-user, local app for a personal mutual-fund tracking workbook (Indian market, INR).
It reads the workbook (Excel, CSV or a Google Sheets link), cleans messy rows, identifies
each holding's scheme against the AMFI scheme list, and shows a Streamlit dashboard:
holdings and FIFO lots, returns (XIRR, TWR), risk, allocation, benchmark comparison, the cost
of Regular plans, tax and exit-load estimates, SIP health, projections, and optional AI
features. Every page exports to Excel and PDF.

The current value of a holding is always **units held x the current NAV you entered** in the
workbook (or set with the `nav` command below). The app never fetches or corrects your current
NAV; AMFI data is used only to identify schemes, for history, benchmarks and analytics.

Facts only: the app does not advise what to do with your investments and does not predict
NAVs. Tax figures and projections are estimates.

## Requirements

- Windows 10 or 11 with PowerShell (developed and tested on Windows 11).
- **Python 3.13** (tested with 3.13.5; the pins in `requirements.txt` are for 3.13). Install it
  from python.org; the `py` launcher then runs it as `py -3.13`.
- Internet once, to download the AMFI scheme list and NAV histories into the local cache
  (`data/cache.db`). After that the app runs offline.
- Optional: Microsoft Edge or Google Chrome, which `kaleido` uses to draw charts into exports
  (Edge comes with Windows 11). Without one, exports hold tables only.
- Optional: an Anthropic API key, for the AI features (the app works fully without one).

## Install from scratch

Open PowerShell in the project folder (the one with this README):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

`requirements-dev.txt` installs the app (`requirements.txt`) plus the test tools (pytest,
pytest-cov, ruff, pypdf). For the app alone: `python -m pip install -r requirements.txt`.
If PowerShell refuses to run `Activate.ps1`, see Troubleshooting.

Check the install:

```powershell
pytest -q
```

## First run: fill the reference cache (internet, once)

For reference data the app goes online only through the sidebar's **Refresh NAVs** button
(otherwise only to read a Google Sheets link you give it, or for AI if you turn it on), so
on a new machine fill the cache once from the command line. With the virtual environment
active and the project folder as the current folder:

```powershell
python -m scripts.inspect l3 "C:\path\to\your\workbook.xlsx"
python -m scripts.inspect l5 "C:\path\to\your\workbook.xlsx"
```

The first command downloads the AMFI scheme list and matches your holdings to schemes
(downloading the NAV histories it compares them with); the second downloads the rest of the
NAV histories the analytics need (your funds, index-fund benchmarks and Direct-plan
counterparts). Everything goes into `data/cache.db`. Only scheme codes and scheme-name search
text are sent. Each prints a report to your terminal; the first run can take a few minutes.
A holding the matcher cannot decide alone is shown on Home under **Needs confirmation**:
pick its scheme there with **Set match**.

Keep the workbook outside the project folder; the app reads it where it is.

## Configuration

- `config/settings.yaml`: paths (`cache_db_path`, `overrides_path`, `current_navs_path`),
  network (`http`, `nav_refresh_hours`), scheme matching (`matching`), the model (`model`),
  analytics (`analytics`, `flags`, `sip`), AI (`ai`, `cluster`), the app (`app`) and exports
  (`export`). The comments in the file explain each value.
- `config/tax_rules.yaml`: tax rates, dates and classes used for the tax estimates; its
  `version` is printed on every tax page and export.
- `config/benchmarks.yaml`: the index used as a benchmark for each fund category.
- `.env` (optional, in the project folder, never committed): holds the AI key as one line,
  `ANTHROPIC_API_KEY=<your key>`. AI also needs `ai.provider: claude` in
  `config/settings.yaml` (the default is `disabled`). The key is read only from this file or
  the environment variable of the same name.
- Environment variables used by the optional real-data tests (see Running tests):
  `MF_REAL_WORKBOOK` (path to your workbook, outside the project folder), `MF_EXPORT_DIR` (where
  those tests write exports) and `MF_ONLINE=1` (allows the online tests).

## Running the app

```powershell
streamlit run app/Home.py
```

Streamlit prints a local address (normally http://localhost:8501) and opens it in your
browser. The very first time, Streamlit asks for an e-mail address in PowerShell: press
Enter to skip it. Stop the app with Ctrl+C in PowerShell.

**Home page: open the workbook and check data health.**

1. Under **Open your workbook**, choose a source:
   - **Upload a file** (.xlsx, .xls or .csv): kept in memory; tick "Keep a local copy" to
     save it under `data/uploads` (git-ignored). Press **Open upload**.
   - **Local path**: the full path to the workbook (outside the project folder). Press
     **Open path**.
   - **Google Sheets link**: a sheet shared as "anyone with the link". Press **Read sheet**.
2. **Data health** shows what was read: holdings, issues, scheme matches, and how many
   login columns were dropped on read (they are never read further).
3. **Data issues** lists problems found in the sheet (duplicates, missing values, unsorted
   rows ...). Accept or reject each suggested fix; decisions are saved in
   `data/overrides.json`.
4. **Scheme matches** lists holdings whose scheme needs your confirmation; pick the right
   scheme and press **Set match**.

The sidebar holds **Value as on** (the sheet's date or the latest entered NAVs), **Refresh
NAVs** (downloads NAV histories of matched schemes) and the filters that every page applies.

Pages: Overview, Fund Explorer, Fund Detail, Allocation, Benchmark and Costs,
Tax and Exit Load, Projections, SIP Calendar, AI Insights. `docs/USER_GUIDE.md` walks
through each one.

To set a current NAV without editing the workbook:
`python -m scripts.inspect nav "C:\path\to\your\workbook.xlsx" --set FUND_KEY NAV`. A
holding's FUND_KEY is printed by
`python -m scripts.inspect l1 "C:\path\to\your\workbook.xlsx" --fund "part of the fund name"`,
and `python -m scripts.inspect nav "C:\path\to\your\workbook.xlsx"` lists the current NAVs in
use.

## Exports

Every page ends with **Export Excel** and **Export PDF** buttons. A file is built when you
press the button, saved under `data/exports/` (the `export.dir` setting; git-ignored) and
downloaded by the browser. Files are never overwritten or deleted by the app. Folios are
masked to their last 4 digits. **Recent exports** on each page lists the newest files.

The project folder may be synced by OneDrive; files under `data/` are then uploaded by
OneDrive (not by the app). To keep exports off the cloud, set `export.dir` to a local folder
outside OneDrive.

## Running tests

```powershell
pytest -q
```

The suite uses synthetic workbooks generated on the fly; it needs no network and no real data.
Coverage of every package:

```powershell
pytest --cov=ingest --cov=quality --cov=refdata --cov=core --cov=analytics --cov=ai --cov=export --cov=viz --cov=app --cov-report=term-missing
```

Optional checks on your own workbook (skipped unless `MF_REAL_WORKBOOK` is set; offline; they
print counts and totals only, never folios or logins):

```powershell
$env:MF_REAL_WORKBOOK = "C:\path\to\your\workbook.xlsx"
$env:MF_EXPORT_DIR = "C:\a\local\folder\outside\OneDrive"
pytest tests/test_release_real.py -v -s
pytest tests/test_l1_real.py tests/test_l2_real.py tests/test_l4_real.py tests/test_l5_real.py tests/test_l6_real.py tests/test_l7_real.py tests/test_l8_real.py -v
Remove-Item Env:MF_REAL_WORKBOOK, Env:MF_EXPORT_DIR
```

`tests/test_l3_real.py` also needs `$env:MF_ONLINE = "1"` (it downloads reference data), and
two AI checks in `tests/test_l6_real.py` need an API key with `MF_ONLINE=1`.

Lint: `ruff check .` and `ruff format --check .`.

## Command-line inspection

`python -m scripts.inspect <layer> <workbook>` runs one layer and prints a report: `l0`
(settings), `l1` (reading), `l2` (data issues), `l3` (scheme matching), `nav` (current NAVs),
`l4` (holdings and lots), `l5` (analytics), `l6` (AI). `python -m scripts.inspect <layer> -h`
lists a layer's options. Run them from the project folder with the virtual environment active.
These reports are for your own terminal: unlike the app, they print folios, fund keys and MF
Codes, so keep their output private.

## Privacy

- Columns whose header looks like a login (url, user id, login, password, PIN, OTP) are
  dropped when the workbook is read: never stored, shown, logged, exported or sent.
- Folios, URNs and internal fund keys never appear on screen or in exports, except a folio
  masked to its last 4 digits.
- The sheet's MF Code and the AMFI scheme code are not shown on screen. Exports never
  include the MF Code (it is masked like a folio). The Fund Explorer and Fund Detail exports
  include the AMFI scheme code, which is public; such a file says so in its README sheet
  (Excel) or on its last page (PDF).
- Nothing is uploaded by the app. Exports are written only under the exports folder.
- Streamlit itself sends anonymous usage statistics from the browser by default (it says it
  does not see app content such as text or charts). To turn them off, start the app with
  `streamlit run app/Home.py --browser.gatherUsageStats false`.
- The network is used only for AMFI / mfapi.in reference data (scheme codes and scheme-name
  search text are sent), to download a Google Sheets link you give it, and, if you turn it
  on, for AI.
- AI (off by default) receives only fund display names, categories, AMC, plan and computed
  numbers; never folios, URNs, codes, raw rows, transaction dates or logins. The AI Insights
  page can show the exact payload before anything is sent.

## Limitations

- No live prices: the current value uses the NAV you entered in the workbook (or with the
  `nav` command). An old NAV gives an old value.
- Tax figures are estimates under `config/tax_rules.yaml` (grandfathering and indexation are
  not modelled). Not tax advice.
- Projections are scenarios under assumed returns, not predictions.
- The NAV cache needs the internet once, and again whenever you want newer history (Refresh
  NAVs, or the first-run commands above).
- Exit-load rules are read from the sheet's text; a text the app cannot read is shown as
  unread, never guessed.
- One user, one computer: there are no accounts and no server.

## Troubleshooting

- **`No module named 'scripts'`** (or `'app'`, `'core'`): run the command from the project
  folder (the one with this README), with the virtual environment active.
- **`unrecognized arguments`**: that option belongs to another layer; run
  `python -m scripts.inspect <layer> -h` to see the options of the layer you called.
- **Exports have no charts**
  ("Charts not rendered: kaleido unavailable; this file holds the tables only."):
  `kaleido` is missing or found no Edge / Chrome. Reinstall with
  `python -m pip install -r requirements.txt` and make sure Edge or Chrome is installed. The
  tables are complete either way.
- **`Activate.ps1 cannot be loaded because running scripts is disabled`**: run
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or skip activation and call the
  venv's Python directly: `.\.venv\Scripts\python.exe -m streamlit run app/Home.py`.
- **Home shows Matched 0 and every holding Unmatched ("No candidates to choose from for this
  fund.")**: the scheme list and NAV histories are not on this computer yet, so values come
  from the sheet alone, without history, benchmarks or risk. Run the two first-run commands
  above with internet, then reload the page.
- **Port 8501 is in use**: `streamlit run app/Home.py --server.port 8502`.
- **`AI off: add ANTHROPIC_API_KEY to enable`**: expected without a key; see Configuration.

## Project layout

`ingest/` (reading) -> `quality/` (data issues) -> `refdata/` (AMFI, NAV cache) -> `core/`
(units, lots, holdings) -> `analytics/` -> `ai/` -> `app/` + `viz/` (pages, charts) ->
`export/` (Excel, PDF). `docs/ARCHITECTURE.md` describes the layers and their contracts,
`CHANGELOG.md` the history, `CLAUDE.md` the full specification.

## License

No license has been chosen yet. Add a `LICENSE` file before publishing the code.
