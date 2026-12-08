"""Integration tests for the `dep` console script."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


def _dep_executable() -> Path:
    return Path(sys.executable).with_name("dep")


def test_cli_valid_fixture(fixtures_dir: Path) -> None:
    result = subprocess.run(
        [str(_dep_executable()), "validate", str(fixtures_dir / "valid" / "minimal.yml")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_cli_invalid_fixture(fixtures_dir: Path) -> None:
    result = subprocess.run(
        [str(_dep_executable()), "validate", str(fixtures_dir / "invalid" / "missing-id.yml")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "DEP-SCH-001" in result.stdout


def test_console_cmd_loads_the_saved_theme_before_building_the_tui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: `_cmd_console` used to construct `ConsoleApp` with a
    config store that was not yet loaded from disk, so a previously selected
    palette flashed the default one for a visible moment on every new `dep
    console` process before the worker thread caught up. The store must be
    loaded before the TUI is built, so the first frame already matches the
    saved preference."""
    import argparse

    from dep.cli import main as cli_main
    from dep.console.config import ConfigStore

    config_path = tmp_path / "config.json"
    previous_store = ConfigStore(config_path)
    previous_store.ensure()
    previous_store.config.theme = "rose"
    previous_store.save()

    monkeypatch.setenv("DEP_CONFIG", str(config_path))
    monkeypatch.setattr(cli_main.sys.stdin, "isatty", lambda: True)

    seen_theme = {}

    class StubTUI:
        def __init__(self, engine):
            seen_theme["theme"] = engine.store.config.theme
            self.session_return_code = 0

        def run(self) -> None:
            return None

    monkeypatch.setattr("dep.console.tui.ConsoleTUI", StubTUI)

    rc = cli_main._cmd_console(argparse.Namespace(line=False))

    assert rc == 0
    assert seen_theme["theme"] == "rose"
