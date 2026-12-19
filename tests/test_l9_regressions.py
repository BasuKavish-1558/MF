"""L9 regressions: bugs found during the release checks, each pinned on synthetic data."""

from __future__ import annotations

import re
import warnings
from itertools import combinations

import numpy as np
import pandas as pd


def test_correlation_pairs_align_dates_without_a_pandas_deprecation() -> None:
    """Found on the real workbook: when the first fund (by key) starts later than another,
    aligning the daily returns made pandas warn that ``concat`` will stop sorting dates by
    default (Pandas4Warning), i.e. the result would change with a future pandas. The dates are
    aligned with an explicit sort=False (row order does not matter); the correlations equal
    pairwise pandas on the common days."""
    from analytics.common import settings
    from analytics.flags import correlation_pairs

    cfg = settings(None)
    rng = np.random.default_rng(11)
    days = pd.bdate_range("2023-01-02", periods=400)
    base = rng.normal(0, 0.01, len(days))
    navs, rows = {}, []
    for i in range(4):
        noise = rng.normal(0, 0.01 * (0.1 if i < 3 else 2.0), len(days))
        s = pd.Series(100 * np.cumprod(1 + base + noise), index=days)
        if i == 0:
            s = s.iloc[60:]  # the first key starts later: unaligned dates
        if i == 2:
            s = s.drop(s.index[::5])
        navs[f"f{i}"] = s
        rows.append({"fund_key": f"f{i}", "status": "ACTIVE", "current_value": 1.0,
                     "code": str(200 + i)})  # fmt: skip
    holdings = pd.DataFrame(rows)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        got = correlation_pairs(holdings, navs, days[-1].date(), cfg)
    rets = {k: s.pct_change().dropna() for k, s in navs.items()}
    want = set()
    for k1, k2 in combinations(sorted(rets), 2):
        df = pd.concat([rets[k1], rets[k2]], axis=1, join="inner").dropna()
        corr = float(df.iloc[:, 0].corr(df.iloc[:, 1]))
        if corr >= float(cfg["flags"]["redundancy_corr"]):
            want.add((k1, round(corr, 12)))
    assert {(f.fund_key, round(f.metric, 12)) for f in got} == want and len(want) >= 1


def test_correlated_pair_text_names_the_funds_not_their_keys() -> None:
    """Found on the real workbook: the HIGH_CORRELATION_PAIR detail quoted both fund keys,
    which embed the folio digits (``scripts.inspect l5 --flags`` printed them unmasked). The
    text now uses the holdings' names, as every other flag does; the key stays in the flag's
    ``fund_key`` column only."""
    from analytics.common import settings
    from analytics.flags import correlation_pairs

    cfg = settings(None)
    rng = np.random.default_rng(5)
    days = pd.bdate_range("2023-01-02", periods=300)
    base = rng.normal(0, 0.01, len(days))
    folios = ["91827364", "56473829"]
    names = ["Alpha Flexi Cap Fund", "Beta Large Cap Fund"]
    navs, rows = {}, []
    for i, (folio, name) in enumerate(zip(folios, names, strict=True)):
        key = f"{name.lower().replace(' ', '-')}__{folio}"
        noise = rng.normal(0, 0.0005, len(days))
        navs[key] = pd.Series(100 * np.cumprod(1 + base + noise), index=days)
        rows.append({"fund_key": key, "name": name, "folio": folio, "status": "ACTIVE",
                     "current_value": 1.0, "code": str(300 + i)})  # fmt: skip
    got = correlation_pairs(pd.DataFrame(rows), navs, days[-1].date(), cfg)
    assert len(got) == 1 and got[0].code == "HIGH_CORRELATION_PAIR"
    detail = got[0].title + " " + got[0].detail
    assert all(n in detail for n in names)
    assert not any(f in detail for f in folios)
    assert not any(r["fund_key"] in detail for r in rows)
    assert got[0].fund_key == rows[0]["fund_key"]  # the join key is kept in its column


def test_home_export_masks_the_sheet_mf_codes_in_issue_messages(l7_bundle) -> None:
    """Found on the real workbook: Home masks the sheet's MF Codes in issue messages (a
    CODE_MISMATCH message quotes two of them), but the Home export showed them as typed (four
    per Excel and per PDF), because exports leave MF Codes unmasked so that the Explorer column
    and the Fund Detail field can carry them. Messages are now masked as on the page."""
    from app.components import data as D
    from export.excel import workbook_bytes
    from export.pdf import pdf_bytes
    from tests.l8_helpers import NO_CHARTS, build, pdf_pages, xlsx_text

    codes = sorted({str(c).strip() for c in l7_bundle.model.transactions["code_raw"].dropna()})
    usual, odd = codes[0], codes[1]
    message = f"1 row(s) carry MF code {odd} instead of the holding's usual code {usual}."
    issues = pd.concat([D.issues_frame(l7_bundle, masked=False), pd.DataFrame([{
        "issue_id": "c0de00000001", "severity": "INFO", "code": "CODE_MISMATCH",
        "fund": "Alpha Flexi Cap Fund", "sheet_rows": "7", "message": message, "fix": "KEEP",
        "decision": "accept"}])], ignore_index=True)  # fmt: skip
    page = D.scrub(message, l7_bundle)  # what Home shows
    assert odd not in page and usual not in page
    view = build(l7_bundle, "home", issues=issues)
    shown = list(view.tables["Issues"]["Message"])
    assert any(re.search(r"carry MF code XXXX\d* instead of the holding's usual code XXXX", m)
               for m in shown)  # fmt: skip
    files = (xlsx_text(workbook_bytes(view, NO_CHARTS)),
             " ".join(pdf_pages(pdf_bytes(view, NO_CHARTS))))  # fmt: skip
    for text in (" ".join(shown), *files):
        for code in (odd, usual):
            assert not re.search(rf"(?<![\w.]){re.escape(code)}(?!\w)", text), code
    assert len(view.tables["Issues"]) == len(issues)


def _letter_code_bundle(bundle):
    """The fixture with MF Codes that are not AMFI codes (the real sheet's are four letters;
    the fixture types each fund's AMFI code, which is public)."""
    import dataclasses

    tx = bundle.model.transactions.copy()
    keys = sorted(tx["fund_key"].unique())
    letters = {k: "QZ" + chr(65 + i // 26) + chr(65 + i % 26) for i, k in enumerate(keys)}
    tx["code_raw"] = [letters[k] for k in tx["fund_key"]]
    model = dataclasses.replace(bundle.model, transactions=tx)
    return dataclasses.replace(bundle, model=model, extras={}), sorted(letters.values())


def test_no_export_carries_the_sheet_mf_code(l7_bundle) -> None:
    """L9 security rule: no MF Code in any exported file. L8 exported it as typed (Explorer's
    "MF Code" column, Fund Detail's "MF Code" field). It is now left out and masked like a
    folio everywhere in an export; the public AMFI scheme code is still exported and named."""
    from export.common import AMFI_CODE_NOTE, is_dropped_column
    from export.excel import workbook_bytes
    from export.pdf import pdf_bytes
    from tests.l8_helpers import NO_CHARTS, PAGE_IDS, build, pdf_pages, xlsx_text

    bundle, codes = _letter_code_bundle(l7_bundle)
    pattern = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, codes)) + r")(?!\w)")
    for page in PAGE_IDS:
        view = build(bundle, page)
        tables = " ".join(f"{list(df.columns)} {df.to_numpy().tolist()}"
                          for df in view.tables.values())  # fmt: skip
        files = (xlsx_text(workbook_bytes(view, NO_CHARTS)),
                 " ".join(pdf_pages(pdf_bytes(view, NO_CHARTS))))  # fmt: skip
        for text in (tables, *files):
            assert not pattern.search(text), page
        assert all("MF Code" not in df.columns for df in view.tables.values()), page
    explorer = build(bundle, "explorer")
    assert explorer.tables["Funds"]["AMFI code"].notna().any()
    assert AMFI_CODE_NOTE in xlsx_text(workbook_bytes(explorer, NO_CHARTS))
    fields = list(build(bundle, "fund_detail").tables["Fund"]["Field"])
    assert "AMFI code" in fields and "MF Code" not in fields
    assert is_dropped_column("MF Code") and not is_dropped_column("AMFI code")


# ------------------------------------------------------------------ documented commands
_DOCS = ("README.md", "docs/USER_GUIDE.md", "docs/ARCHITECTURE.md", "CHANGELOG.md", "CLAUDE.md")
_EXPANDED = re.compile(r"\(Get-ChildItem [^)]*\)(?:\.FullName)?")


def _powershell_lines(text: str) -> list[str]:
    """Command lines of the ```powershell blocks, comments cut, split at ';'."""
    out = []
    for block in re.findall(r"```powershell\n(.*?)```", text, re.DOTALL):
        for line in block.splitlines():
            out += [seg.strip() for seg in line.split("#")[0].split(";") if seg.strip()]
    return out


def _powershell_problems(text: str, root) -> list[str]:
    """Commands that fail as written in PowerShell: a wildcard handed to pytest (PowerShell
    does not expand it for a program), a Get-ChildItem pattern or a test file that matches
    nothing."""
    problems = []
    for cmd in _powershell_lines(text):
        if not re.match(r"pytest\b", cmd):
            continue
        for pattern in re.findall(r"\(Get-ChildItem ([^)\s]+)\)", cmd):
            if not list(root.glob(pattern.replace("\\", "/"))):
                problems.append(f"no file matches {pattern}")
        plain = _EXPANDED.sub("", cmd)
        if re.search(r"[*?]", plain):
            problems.append(f"unexpanded wildcard: {plain}")
        for rel in re.findall(r"tests[/\\][\w.-]+\.py", plain):
            if not (root / rel.replace("\\", "/")).is_file():
                problems.append(f"missing {rel}")
    return problems


def test_documented_commands_work_as_written_in_powershell() -> None:
    """Found when running every documented command in PowerShell (L9-a): CLAUDE.md's "How to
    run" gave ``pytest tests/test_l8_*.py`` and ``pytest tests/test_l9_*.py``. PowerShell
    passes the pattern to pytest unexpanded, so both stopped with "file or directory not
    found" (exit 4). The docs now expand it with Get-ChildItem. Every scripts.inspect option
    quoted in a powershell block of any doc (CLAUDE.md included, which the README guard does
    not read) exists in the parser."""
    import argparse

    from core.utils import PROJECT_ROOT
    from scripts.inspect import build_parser

    old = "```powershell\npytest tests/test_l9_*.py -v   # L9\n```"
    assert _powershell_problems(old, PROJECT_ROOT), "the check must catch the old command"
    sub = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    seen = 0
    for doc in _DOCS:
        text = (PROJECT_ROOT / doc).read_text(encoding="utf-8")
        assert not _powershell_problems(text, PROJECT_ROOT), doc
        for cmd in _powershell_lines(text):
            for name, rest in re.findall(r"python -m scripts\.inspect (\w+)(.*)", cmd):
                assert name in sub.choices, f"{doc}: {name}"
                known = {o for a in sub.choices[name]._actions for o in a.option_strings}
                for opt in re.findall(r"(?<!\w)--[a-z][a-z-]*", rest):
                    assert opt in known, f"{doc}: {name} {opt}"
                seen += 1
    assert seen >= 10, seen  # README's 2 first-run commands and CLAUDE.md's 8 were read


# ------------------------------------------------------------------ l2 --offline


def test_l2_offline_gives_the_same_report_and_refuses_only_a_link(
    messy_path, tmp_path, capsys, monkeypatch
) -> None:
    """Found in the L9-b manual checks: `l2 <workbook> --offline` (the spelling l3-l6 accept)
    stopped with "unrecognized arguments". L2 never downloads; the only network path is a
    Google Sheets link given as the workbook, which --offline now refuses. A local file gives
    the same report with or without the flag, and no request is made either way."""
    import requests

    from scripts.inspect import main as inspect_main

    def no_network(*_args, **_kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(requests.Session, "request", no_network)
    base = ["l2", str(messy_path), "--overrides", str(tmp_path / "ov.json")]
    assert inspect_main(base) == 0
    plain = capsys.readouterr().out
    assert "Issues total : 20" in plain
    assert inspect_main([*base, "--offline"]) == 0
    assert capsys.readouterr().out == plain
    link = "https://docs.google.com/spreadsheets/d/abc123/edit"
    assert inspect_main(["l2", link, "--offline", "--overrides", str(tmp_path / "o.json")]) == 1
    out = capsys.readouterr().out
    assert "needs the network" in out and "Ingestion failed" not in out
    assert not (tmp_path / "o.json").exists()
