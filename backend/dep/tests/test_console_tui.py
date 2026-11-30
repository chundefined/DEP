"""Tests for the Textual front-end of the console."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path

from dep.console.app import ConsoleApp
from dep.console.config import ConfigStore
from dep.console.tui import ConsoleTUI

FIXTURE = Path(__file__).parent / "fixtures" / "repos" / "valid"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE, root)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "chore: baseline")
    git(root, "switch", "-q", "-c", "develop")
    return root


def make_engine(tmp_path: Path) -> ConsoleApp:
    store = ConfigStore(tmp_path / "config.json")
    store.ensure()
    return ConsoleApp(store)


def wait_for(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met within timeout")


async def wait_for_async(pilot, condition, timeout: float = 5.0) -> None:
    """Poll without blocking the Textual event loop."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        await pilot.pause(0.05)
    raise AssertionError("condition not met within timeout")


def test_tui_layout_and_exit(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            assert app.query_one("#output") is not None
            assert app.query_one("#command-input") is not None
            assert app.query_one("#sidebar") is not None
            assert "No active repository" in app._sidebar_text()
            app._input_queue.put("/exit")
            await pilot.pause(0.3)
        assert app.session_return_code == 0

    asyncio.run(main())


def test_tui_runs_commands_through_the_engine(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input_queue.put("/help")
            await wait_for_async(pilot, lambda: any("Commands:" in line for line in app.transcript))
            assert any("/create-feature <DET-ID>" in line for line in app.transcript)
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_autocomplete_from_catalog(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input.value = "/sta"
            await pilot.pause(0.2)
            assert app._suggestions == ["/status"]
            app.action_complete()
            await pilot.pause(0.1)
            assert app._input.value == "/status"
            # Completing must not run the command.
            assert not any("Branch:" in line for line in app.transcript)
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_guided_prompt_init_repo(tmp_path: Path):
    target = tmp_path / "fresh"

    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input_queue.put("/init-repo")
            await wait_for_async(pilot, lambda: app.pending_prompt is not None and "Repository path" in app.pending_prompt)
            app._input_queue.put(str(target))
            await wait_for_async(pilot, lambda: app.pending_prompt is not None and "Remote URL" in app.pending_prompt)
            app._input_queue.put("")
            await wait_for_async(pilot, lambda: engine.store.active() is not None)
            assert engine.store.active().path == str(target)
            sidebar = app._sidebar_text()
            assert "Repository: fresh" in sidebar
            assert "Branch: develop" in sidebar
            assert "Environment: dev" in sidebar
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_sidebar_shows_repository_state(tmp_path: Path):
    root = make_repo(tmp_path)

    async def main():
        engine = make_engine(tmp_path)
        entry = engine.store.add_repo(root, name="work")
        engine.store.select(entry.name)
        engine.store.save()
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.3)
            sidebar = app._sidebar_text()
            assert "Repository: work" in sidebar
            assert "Branch: develop" in sidebar
            assert "Environment: dev" in sidebar
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())
