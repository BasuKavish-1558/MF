"""L0 tests: project skeleton, config files and dependencies."""

import importlib
from datetime import date

import pytest

from core.utils import PROJECT_ROOT, load_config

PACKAGES = [
    "app",
    "app/pages",
    "app/components",
    "ingest",
    "quality",
    "refdata",
    "core",
    "analytics",
    "ai",
    "export",
    "config",
    "tests",
    "tests/fixtures",
]


def test_settings_config():
    s = load_config("settings")
    assert s["risk_free_rate"] == 0.07
    assert s["hurdle_rate"] == 0.07
    assert s["stamp_duty_rate"] == 0.00005
    assert s["stamp_duty_start"] == date(2020, 7, 1)
    assert s["trading_days_per_year"] == 252
    assert s["cache_db_path"] == "data/cache.db"
    assert s["overrides_path"] == "data/overrides.json"
    assert s["nav_sources"]["amfi"] == "https://www.amfiindia.com/spages/NAVAll.txt"
    assert s["nav_sources"]["mfapi"] == "https://api.mfapi.in/mf/"


def test_tax_rules_config():
    t = load_config("tax_rules")
    eq = t["equity"]
    assert eq["stcg_rate"] == 0.20
    assert eq["ltcg_rate"] == 0.125
    assert eq["ltcg_exemption"] == 125000
    assert eq["long_term_months"] == 12
    assert t["debt"]["taxed_at_slab"] is True
    assert t["debt"]["default_slab_rate"] == 0.30
    assert t["debt"]["rule_applies_from"] == date(2023, 4, 1)
    assert t["elss"]["lock_in_years"] == 3


def test_benchmarks_config():
    b = load_config("benchmarks")["benchmarks"]
    nifty50 = "UTI Nifty 50 Index Fund - Direct Plan - Growth"
    for cat in ["large_cap", "flexi_cap", "focused", "value", "elss"]:
        assert b[cat]["name"] == nifty50
    expected_index = {
        "mid_cap": "Midcap 150",
        "small_cap": "Smallcap 250",
        "large_and_mid": "LargeMidcap 250",
        "default": "Nifty 500",
        "thematic": "Nifty 500",
        "sectoral": "Nifty 500",
    }
    for cat, idx in expected_index.items():
        assert idx in b[cat]["name"]
        assert "Direct" in b[cat]["name"] and "Growth" in b[cat]["name"]
    for entry in b.values():
        assert entry["scheme_code"] is None


def test_missing_config_raises():
    with pytest.raises(FileNotFoundError):
        load_config("nope")


@pytest.mark.parametrize("pkg", PACKAGES)
def test_package_folders_exist(pkg):
    folder = PROJECT_ROOT / pkg
    assert folder.is_dir(), f"missing folder {pkg}"
    assert (folder / "__init__.py").is_file(), f"missing {pkg}/__init__.py"


def test_data_folder_kept_but_not_a_package():
    assert (PROJECT_ROOT / "data" / ".gitkeep").is_file()
    assert not (PROJECT_ROOT / "data" / "__init__.py").exists()


def test_gitignore_entries():
    lines = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ["*.xlsx", ".env", "data/*", ".venv/", "*.csv", "*.db"]:
        assert entry in lines


@pytest.mark.parametrize(
    "module",
    [
        "streamlit",
        "pandas",
        "openpyxl",
        "numpy",
        "scipy",
        "rapidfuzz",
        "requests",
        "plotly",
        "sklearn",
        "yaml",
        "dotenv",
    ],
)
def test_required_imports(module):
    importlib.import_module(module)


@pytest.mark.parametrize("module", ["kaleido", "anthropic"])
def test_optional_imports(module):
    pytest.importorskip(module)
