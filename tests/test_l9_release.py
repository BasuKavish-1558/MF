"""L9 release guards (synthetic: no network, no real data). Do not edit to make a check pass.

Before the project is pushed: exact pins cover every third-party import and equal what is
installed; the Python version is recorded; ``.gitignore`` covers data, caches, secrets and
exports; no pushable file holds a key-like string, a real-looking credential, a fixture secret
outside the tests or a folio-length number outside the tests; no file is over 5 MB; the docs
exist, give no advice and match the code (pages, commands, options, settings, labels).
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata as md
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ai.common import ADVICE_WORDS
from ai.provider import KEY_ENV
from core.utils import PROJECT_ROOT, load_config
from tests.fixtures.make_messy_workbook import SECRETS

PROJECT_PACKAGES = ("ai", "analytics", "app", "config", "core", "export", "ingest", "quality",
                    "refdata", "scripts", "tests", "viz")  # fmt: skip
REQ, REQ_DEV = PROJECT_ROOT / "requirements.txt", PROJECT_ROOT / "requirements-dev.txt"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][^\s;#]*)\s*(#.*)?$")
OPTIONAL = ("kaleido", "anthropic")  # pinned with a comment saying what breaks without them
TRANSITIVE = {"httpx2": "anthropic"}  # imported by a test only through this pinned package
DEV_TOOLS = {"pytest", "pytest-cov", "ruff", "pypdf"}
DOCS = ("README.md", "docs/USER_GUIDE.md", "docs/ARCHITECTURE.md", "CHANGELOG.md")
MAX_BYTES = 5 * 1024 * 1024
MUST_IGNORE = ("data/notes.txt", "data/cache.db", "data/overrides.json", "data/exports/a.xlsx",
               "data/uploads/w.xlsx", ".venv/x.py", ".env", ".env.local", "book.xlsx", "book.xls",
               "c.db", "c.sqlite", "t.csv", "r.pdf", "chart.png", "core/__pycache__/m.pyc",
               "tests/fixtures/__pycache__/m.cpython-313.pyc", "m.pyc", ".pytest_cache/v",
               ".ruff_cache/x", ".coverage", ".coverage.host.1", "htmlcov/index.html",
               "tests/fixtures/made.xlsx")  # fmt: skip
MUST_KEEP = ("data/.gitkeep", "README.md", "requirements.txt", "requirements-dev.txt",
             "tests/fixtures/make_messy_workbook.py", "app/Home.py", "config/settings.yaml",
             "docs/USER_GUIDE.md", "CHANGELOG.md")  # fmt: skip
SETTINGS_IN_README = ("cache_db_path", "overrides_path", "current_navs_path", "http",
                      "nav_refresh_hours", "matching", "model", "analytics", "flags", "sip", "ai",
                      "cluster", "app", "export")  # fmt: skip
# Labels the README and the user guide quote from the app: each must exist in app/.
UI_LABELS = ("Upload a file", "Local path", "Google Sheets link", "Open upload", "Open path",
             "Read sheet", "Keep a local copy", "Open your workbook", "Data health",
             "Scheme matches", "Set match", "Value as on", "Refresh NAVs", "Reset filters",
             "Export Excel", "Export PDF", "Recent exports", "Table view", "Preview payload",
             "Apply", "Sort by", "Group by", "Unrealised gains if sold at the sheet date",
             "Monthly SIP needed for the goal", "Future value of the SIP", "Matched", "Unmatched",
             "No candidates to choose from for this")  # fmt: skip
CONTRACTS = ("## Layers", "## Data contract (from L1 on)", "## Issue / decision contract",
             "## Reference-data contract (from L3 on)", "## Valuation contract (L4)",
             "## Core model contract (L4)", "## Analytics contract (L5)", "## AI contract (L6)",
             "## Presentation contract (L7)", "## Export contract (L8)", "## Release (L9)",
             "## Hard rules", "## Shared utilities")  # fmt: skip


# ----------------------------------------------------------------------------- helpers
def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-r ")):
            continue
        m = PIN.match(line)
        assert m, f"{path.name}: not an exact pin: {line!r}"
        out[_norm(m.group(1))] = m.group(2)
    return out


def _git(*args: str) -> str | None:
    try:
        r = subprocess.run(
            ["git", *args], cwd=PROJECT_ROOT, capture_output=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode in (0, 1) else None


def _in_git() -> bool:
    return (_git("rev-parse", "--is-inside-work-tree") or "").strip() == "true"


def pushable_files() -> list[Path]:
    """Tracked plus untracked-but-not-ignored files: what a ``git add -A`` would push."""
    if not _in_git():
        pytest.skip("not a git work tree: run from a clone (or after `git init`)")
    out = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z") or ""
    return [PROJECT_ROOT / n for n in out.split("\0") if n]


def _rel(path: Path) -> str:
    return path.relative_to(PROJECT_ROOT).as_posix()


def _third_party_imports() -> dict[str, set[str]]:
    """Top-level import name -> the project files importing it (stdlib, project excluded)."""
    found: dict[str, set[str]] = {}
    for pkg in PROJECT_PACKAGES:
        for path in (PROJECT_ROOT / pkg).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if top in sys.stdlib_module_names or top in PROJECT_PACKAGES:
                        continue
                    found.setdefault(top, set()).add(_rel(path))
    return found


def _text(rel: str) -> str:
    return (PROJECT_ROOT / rel).read_text(encoding="utf-8")


def _app_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in (PROJECT_ROOT / "app").rglob("*.py"))


def _app_labels() -> str:
    """The app's source text plus the export button labels it builds (``f"Export {label}"``)."""
    from app.components import exports as X

    src = _app_source()
    assert 'st.download_button(f"Export {label}"' in src
    return src + "\n" + "\n".join(f"Export {label}" for label, _ in X.KINDS.values())


def _inspect_parser() -> dict[str, argparse.ArgumentParser]:
    from scripts.inspect import build_parser

    sub = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    return dict(sub.choices)


# ----------------------------------------------------------------------------- pins
def test_requirements_are_exact_pins_with_dev_tools_and_optional_notes() -> None:
    runtime, dev = _pins(REQ), _pins(REQ_DEV)
    assert runtime and DEV_TOOLS <= set(dev)
    assert not set(runtime) & set(dev), "a package is pinned twice"
    assert re.search(
        r"^-r requirements\.txt\s*$", REQ_DEV.read_text(encoding="utf-8"), re.MULTILINE
    )
    blocks = REQ.read_text(encoding="utf-8").split("\n\n")
    for name in OPTIONAL:
        block = next(b for b in blocks if re.search(rf"^{name}==", b, re.MULTILINE | re.IGNORECASE))
        assert "Optional" in block and "Without it" in block, name


def test_every_third_party_import_is_pinned() -> None:
    runtime, dev = _pins(REQ), _pins(REQ_DEV)
    dists = md.packages_distributions()
    missing = []
    for top, files in sorted(_third_party_imports().items()):
        names = {_norm(d) for d in dists.get(top, [])} or ({top} if top in OPTIONAL else set())
        assert names, f"{top} is imported ({min(files)}) but not installed"
        tests_only = all(f.startswith("tests/") for f in files)
        allowed = set(runtime) | (set(dev) if tests_only else set())
        if names & allowed:
            continue
        via = TRANSITIVE.get(top)
        if tests_only and via and _norm(via) in runtime:
            reqs = {
                _norm(re.split(r"[\s;<>=!~\[(]", r, maxsplit=1)[0]) for r in md.requires(via) or []
            }
            if names & reqs:
                continue
        missing.append(f"{top} ({', '.join(sorted(names))}) imported in {min(files)}")
    assert missing == []


def test_installed_versions_equal_the_pins() -> None:
    wrong = []
    for path in (REQ, REQ_DEV):
        for name, version in _pins(path).items():
            try:
                got = md.version(name)
            except md.PackageNotFoundError:
                if name not in OPTIONAL:
                    wrong.append(f"{name}: pinned {version}, not installed")
                continue
            if got != version:
                wrong.append(f"{name}: pinned {version}, installed {got}")
    assert wrong == [], "reinstall with: python -m pip install -r requirements-dev.txt"


def test_python_version_is_recorded_and_running() -> None:
    spec = tomllib.loads(_text("pyproject.toml"))["project"]["requires-python"]
    m = re.fullmatch(r">=(\d+)\.(\d+),<(\d+)\.(\d+)", spec.replace(" ", ""))
    assert m, spec
    low, high = (int(m[1]), int(m[2])), (int(m[3]), int(m[4]))
    assert low <= sys.version_info[:2] < high, f"running {sys.version_info[:2]}, needs {spec}"
    readme, req = _text("README.md"), _text("requirements.txt")
    version = f"{low[0]}.{low[1]}"
    assert f"Python {version}" in readme and f"py -{version} -m venv .venv" in readme
    assert f"Python {version}" in req


# ----------------------------------------------------------------------------- git hygiene
def test_gitignore_covers_the_release_list() -> None:
    """Regression (L9): ``!tests/fixtures/**`` used to un-ignore the fixtures' __pycache__,
    and PDF / PNG exports were not ignored."""
    if not _in_git():
        pytest.skip("not a git work tree: run from a clone (or after `git init`)")
    out = _git("check-ignore", "--no-index", "--verbose", "--non-matching", *MUST_IGNORE,
               *MUST_KEEP)  # fmt: skip
    assert out is not None
    ignored = {}
    for line in out.splitlines():
        source, _, path = line.partition("\t")
        pattern = source.split(":", 2)[-1] if source.count(":") >= 2 else ""
        ignored[path] = bool(pattern) and not pattern.startswith("!")
    assert {p: ignored.get(p) for p in MUST_IGNORE} == dict.fromkeys(MUST_IGNORE, True)
    assert {p: ignored.get(p) for p in MUST_KEEP} == dict.fromkeys(MUST_KEEP, False)


def test_no_secret_or_key_like_string_in_pushable_files() -> None:
    key = re.compile("sk-" + "ant-")
    api = re.compile(re.escape(KEY_ENV) + r"\s*[=:]\s*['\"]?(?![<'\"\s]|$)[A-Za-z0-9_\-]{8,}")
    cred = re.compile(r"\b(password|passwd|pwd|pin|otp)\b\s*[:=]\s*['\"]([^'\"\s]{4,})['\"]",
                      re.IGNORECASE)  # fmt: skip
    synthetic = re.compile(r"fake|example|dummy|placeholder|test|xxxx|<", re.IGNORECASE)
    long_number = re.compile(r"(?<!\d)\d{8,}(?!\d)")
    bad = []
    for path in pushable_files():
        rel, text = _rel(path), path.read_text(encoding="utf-8", errors="ignore")
        if key.search(text):
            bad.append(f"{rel}: key-like string")
        if api.search(text):
            bad.append(f"{rel}: {KEY_ENV} with a value")
        if any(not synthetic.search(m.group(2)) for m in cred.finditer(text)):
            bad.append(f"{rel}: credential assignment")
        if rel.startswith("tests/"):
            continue  # tests hold the fixture's fake secrets and synthetic folios on purpose
        if any(s in text for s in SECRETS):
            bad.append(f"{rel}: a fixture secret")
        # Folio-length numbers outside the tests: only digit sequences and powers of ten.
        for run in long_number.findall(text):
            if run not in "0123456789" and set(run[1:]) != {"0"}:
                bad.append(f"{rel}: an {len(run)}-digit number")
    assert bad == []


def test_no_pushable_file_is_large() -> None:
    big = [f"{_rel(p)} ({p.stat().st_size} bytes)" for p in pushable_files()
           if p.stat().st_size > MAX_BYTES]  # fmt: skip
    assert big == []


def test_no_data_or_secret_file_is_pushable() -> None:
    bad = [_rel(p) for p in pushable_files()
           if re.search(r"\.(xlsx?|xlsm|csv|db|sqlite|pdf|png|pyc)$|^\.env|^data/(?!\.gitkeep$)",
                        _rel(p))]  # fmt: skip
    assert bad == []


# ----------------------------------------------------------------------------- docs
def test_docs_exist_and_name_every_page() -> None:
    for d in DOCS:
        assert (PROJECT_ROOT / d).is_file(), d
    readme, guide = _text("README.md"), _text("docs/USER_GUIDE.md")
    pages = ["Home"] + [re.sub(r"^\d+_", "", p.stem).replace("_", " ")
                        for p in sorted((PROJECT_ROOT / "app" / "pages").glob("[0-9]_*.py"))]  # fmt: skip
    assert len(pages) == 10
    for page in pages:
        assert page in readme and f"\n## {page}\n" in guide, page


def test_docs_give_no_advice() -> None:
    rx = re.compile(r"\b(" + "|".join(map(re.escape, ADVICE_WORDS)) + r")\b", re.IGNORECASE)
    for d in DOCS:
        prose = re.sub(r"`[^`]*`", "", _text(d))  # code spans hold data codes and commands
        assert not rx.findall(prose), d


def test_readme_commands_and_options_exist() -> None:
    readme = _text("README.md")
    parsers = _inspect_parser()
    lines = [ln for ln in readme.splitlines() if "python -m scripts.inspect " in ln]
    assert lines
    for line in lines:
        for cmd, rest in re.findall(r"python -m scripts\.inspect (\w+)([^`]*)", line):
            assert cmd in parsers, cmd
            known = {o for a in parsers[cmd]._actions for o in a.option_strings}
            for opt in re.findall(r"(?<!\w)--[a-z][a-z-]*", rest):
                assert opt in known, f"{cmd} {opt}"
    for cmd in parsers:
        assert f"`{cmd}`" in readme, f"README does not list the {cmd} command"
    for pkg in ("ingest", "quality", "refdata", "core", "analytics", "ai", "export", "viz", "app"):
        assert f"--cov={pkg} " in readme, pkg
    for rel in set(re.findall(r"(?:tests|config|docs|app)/[\w./-]+\.(?:py|yaml|md)", readme)):
        assert (PROJECT_ROOT / rel).is_file(), rel
    for rel in ("requirements.txt", "requirements-dev.txt", "CLAUDE.md", "CHANGELOG.md"):
        assert rel in readme and (PROJECT_ROOT / rel).is_file(), rel


def test_readme_settings_and_texts_match_the_code() -> None:
    readme, settings = _text("README.md"), load_config("settings")
    for key in SETTINGS_IN_README:
        assert key in settings and f"`{key}`" in readme, key
    assert settings["export"]["dir"] == "data/exports" and "`data/exports/`" in readme
    assert settings["ai"]["provider"] == "disabled" and "`ai.provider: claude`" in readme
    assert settings["cache_db_path"] == "data/cache.db" and "`data/cache.db`" in readme
    assert f"`{KEY_ENV}=<your key>`" in readme and f"AI off: add {KEY_ENV} to enable" in readme
    assert 'f"AI off: add {KEY_ENV} to enable"' in _text("app/pages/9_AI_Insights.py")
    note = "Charts not rendered: kaleido unavailable; this file holds the tables only."
    assert note in readme
    assert "Charts not rendered: {reason}; this file holds the tables only." in _text(
        "export/excel.py"
    )
    assert '"kaleido unavailable"' in _text("export/charts_static.py")


def test_ui_labels_quoted_by_the_docs_exist_in_the_app() -> None:
    app, docs = _app_labels(), _text("README.md") + _text("docs/USER_GUIDE.md")
    for label in UI_LABELS:
        assert label in docs, f"docs no longer quote {label!r}: update UI_LABELS"
        assert label in app, f"the docs quote {label!r}, which the app does not show"


def test_claude_md_has_every_contract_and_the_layer_list() -> None:
    text = _text("CLAUDE.md")
    for heading in CONTRACTS:
        assert f"\n{heading}" in text, heading
    for n in range(9):
        assert re.search(rf"^- \[x\] L{n} ", text, re.MULTILINE), f"L{n} not marked done"
    assert re.search(r"^- \[[ x]\] L9 ", text, re.MULTILINE)


def test_changelog_has_every_layer_with_a_date() -> None:
    text = _text("CHANGELOG.md")
    for n in range(10):
        assert re.search(rf"^## L{n} .*\(\d{{4}}-\d{{2}}-\d{{2}}", text, re.MULTILINE), f"L{n}"
