"""L6 secret-handling guards: no key literal anywhere, one place reads the key's env var."""

from __future__ import annotations

from pathlib import Path

from core.utils import PROJECT_ROOT

KEY_PREFIX = "sk-" + "ant-"  # split so this file does not contain the literal itself
ENV_NAME = "ANTHROPIC_" + "API_KEY"
SKIP = {".venv", ".git", "__pycache__", "data", ".pytest_cache", ".ruff_cache", "node_modules"}


def _project_files() -> list[Path]:
    out: list[Path] = []
    for p in PROJECT_ROOT.rglob("*"):
        if (
            p.is_file()
            and not (set(p.relative_to(PROJECT_ROOT).parts) & SKIP)
            and p.suffix
            in {
                ".py",
                ".yaml",
                ".yml",
                ".md",
                ".toml",
                ".txt",
                ".json",
                ".cfg",
                ".ini",
            }
        ):
            out.append(p)
    return out


def test_no_api_key_literal_in_the_project() -> None:
    hits = [
        p.name
        for p in _project_files()
        if KEY_PREFIX in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert hits == []


def test_env_var_name_is_read_in_one_place() -> None:
    code = [p for p in _project_files() if p.suffix == ".py" and "tests" not in p.parts]
    hits = [
        p.relative_to(PROJECT_ROOT).as_posix()
        for p in code
        if ENV_NAME in p.read_text(encoding="utf-8")
    ]
    assert hits == ["ai/provider.py"]
    text = (PROJECT_ROOT / "ai" / "provider.py").read_text(encoding="utf-8")
    assert text.count(ENV_NAME) == 1
