"""Tests for the Textual front-end of the console."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path

from textual.color import Color
from textual.widgets import Footer, Header

from dep.console.app import ConsoleApp
from dep.console.config import ConfigStore
from dep.console.palettes import DEFAULT_PALETTE, PALETTES, resolve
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
            assert app._input.has_focus
            app._input_queue.put(str(target))
            await wait_for_async(pilot, lambda: app.pending_prompt is not None and "Remote URL" in app.pending_prompt)
            assert app._input.has_focus
            app._input_queue.put("")
            await wait_for_async(pilot, lambda: engine.store.active() is not None)
            assert app._input.has_focus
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


def test_palette_registry_and_default_fallback():
    assert list(PALETTES) == ["graphite", "midnight", "rose", "mint"]
    assert resolve(None).name == DEFAULT_PALETTE
    assert resolve("missing").name == "graphite"
    for palette in PALETTES.values():
        for value in (
            palette.background,
            palette.surface,
            palette.foreground,
            palette.primary,
            palette.secondary,
            palette.accent,
            palette.warning,
            palette.error,
            palette.success,
        ):
            Color.parse(value)
    accent = Color.parse(PALETTES["midnight"].accent)
    assert not (accent.r == accent.g == accent.b)


def assert_region_colors(app: ConsoleTUI, palette) -> None:
    assert app._output.styles.background == Color.parse(palette.background)
    assert app._output.styles.color == Color.parse(palette.foreground)
    foreground = Color.parse(palette.foreground)
    output_tint = app._output.styles.background_tint
    assert (output_tint.r, output_tint.g, output_tint.b) == (
        foreground.r,
        foreground.g,
        foreground.b,
    )
    assert output_tint.a == 0.03
    scrollbar = app._output.styles.scrollbar_color
    primary = Color.parse(palette.primary)
    assert (scrollbar.r, scrollbar.g, scrollbar.b) == (primary.r, primary.g, primary.b)
    assert scrollbar.a == 0.35
    assert app._sidebar.styles.background == Color.parse(palette.surface)
    assert app._sidebar.styles.color == Color.parse(palette.primary)
    assert app._input.styles.background == Color.parse(palette.surface)
    assert app._input.styles.color == Color.parse(palette.primary)
    tint = app._input.styles.background_tint
    assert (tint.r, tint.g, tint.b) == (foreground.r, foreground.g, foreground.b)
    assert tint.a == 0.05
    header = app.query_one(Header)
    footer = app.query_one(Footer)
    assert header.styles.background == Color.parse(palette.surface)
    assert footer.styles.background == Color.parse(palette.surface)


def test_tui_dynamic_palette_and_layout(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            assert app.theme == "graphite"
            assert_region_colors(app, PALETTES["graphite"])
            assert app._sidebar.outer_size.width == 46
            assert app._sidebar.outer_size.height == app.query_one("#body").outer_size.height
            assert app._input.outer_size.height == 3
            assert app._input.styles.margin.top == 1
            assert app._input.styles.margin.right == 1
            assert app._input.styles.margin.bottom == 1
            assert app._input.styles.margin.left == 1
            assert app._input.placeholder
            assert app._output.styles.scrollbar_size_vertical == 1
            assert app.query_one(Header).icon == ""

            for widget in (app._output, app._sidebar, app._input):
                borders = (
                    widget.styles.border_top,
                    widget.styles.border_right,
                    widget.styles.border_bottom,
                    widget.styles.border_left,
                )
                assert all(border[0] in ("", "none") for border in borders)

            app._input_queue.put("/theme midnight")
            await wait_for_async(
                pilot,
                lambda: app._output.styles.background == Color.parse(PALETTES["midnight"].background),
            )
            assert app.theme == "midnight"
            assert_region_colors(app, PALETTES["midnight"])
            assert engine.store.config.theme == "midnight"
            restarted = ConfigStore(tmp_path / "config.json")
            restarted.ensure()
            assert resolve(restarted.config.theme).name == "midnight"
            assert any("DEP interactive console" in line for line in app.transcript)
            await pilot.press("a")
            assert app._input.value == "a"
            assert app._input.has_focus
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_startup_uses_saved_palette(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        engine.store.config.theme = "rose"
        engine.store.save()
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            assert app.theme == "rose"
            assert_region_colors(app, PALETTES["rose"])
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_reopen_loads_saved_palette_without_flash(tmp_path: Path):
    """Reproduces a fresh `dep console` process pointed at a config file
    already written by a previous, independent session (the real `_cmd_console`
    flow): the store passed to `ConsoleApp` must already be loaded, so the
    correct palette is active from the very first frame instead of flashing
    the default palette while the worker thread catches up."""

    async def main():
        config_path = tmp_path / "config.json"
        previous_store = ConfigStore(config_path)
        previous_store.ensure()
        previous_store.config.theme = "rose"
        previous_store.save()

        # Mirrors `_cmd_console`: the store is ensured before the engine and
        # the TUI are constructed, so the theme is already correct.
        store = ConfigStore(config_path)
        store.ensure()
        engine = ConsoleApp(store)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            # No extra settle time: the first rendered frame must already
            # match the saved palette.
            await pilot.pause(0.05)
            assert app.theme == "rose"
            assert_region_colors(app, PALETTES["rose"])
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_input_focus_after_click_and_command(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            assert app._input.has_focus

            await pilot.click("#output")
            await pilot.pause(0.1)
            assert app._input.has_focus
            await pilot.press("s", "t")
            assert app._input.value == "st"

            app._input.value = ""
            await pilot.click("#sidebar")
            await pilot.pause(0.1)
            assert app._input.has_focus
            await pilot.press("a")
            assert app._input.value == "a"

            app._input.value = "/help"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: any("Commands:" in line for line in app.transcript))
            assert app._input.has_focus
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_autocomplete_mouse_selection_returns_focus(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input.value = "/sta"
            await pilot.pause(0.2)
            assert app._suggestions == ["/status"]

            await pilot.click("#autocomplete ListItem")
            await pilot.pause(0.2)
            assert app._input.value == "/status"
            assert app._input.has_focus
            assert app._input.cursor_position == len("/status")
            assert not any("Branch:" in line for line in app.transcript)

            app._input.value = "/sta"
            await pilot.pause(0.2)
            assert app._suggestions == ["/status"]
            await pilot.click("#output")
            await pilot.pause(0.1)
            assert app._suggestions == []
            assert app._input.has_focus
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_autocomplete_keyboard_navigation(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input.value = "/"
            await pilot.pause(0.2)
            assert app._suggestions == [f"/{spec.name}" for spec in engine._catalog]
            assert app._autocomplete.index == 0

            await pilot.press("down")
            assert app._suggestion_index == 1
            assert app._autocomplete.index == 1
            assert app._input.value == "/"
            assert app._input.has_focus
            await pilot.press("down")
            assert app._suggestion_index == 2
            await pilot.press("up")
            assert app._suggestion_index == 1

            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app._input.value == "/theme"
            assert app._suggestions == []
            assert app._input.has_focus
            assert app._input.cursor_position == len("/theme")
            assert not any("Palettes:" in line for line in app.transcript)

            await pilot.press("enter")
            await wait_for_async(pilot, lambda: any("Palettes:" in line for line in app.transcript))
            assert app._input.has_focus
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_theme_survives_command_execution(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input.value = "/theme midnight"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: app.theme == "midnight")
            assert_region_colors(app, PALETTES["midnight"])

            app._input.value = "/help"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: any("Commands:" in line for line in app.transcript))
            assert app.theme == "midnight"
            assert_region_colors(app, PALETTES["midnight"])
            assert engine.store.config.theme == "midnight"

            app._input.value = "/theme"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: any("  * midnight:" in line for line in app.transcript))
            assert app.theme == "midnight"
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_command_palette_theme_picker_persists(tmp_path: Path):
    """The user wants `Theme` in Textual's own Ctrl+P command palette, with
    every registered theme selectable (ours and Textual's built-ins), and
    the pick must persist and survive a reopen, the same as `/theme`."""

    async def main():
        config_path = tmp_path / "config.json"
        store = ConfigStore(config_path)
        store.ensure()
        engine = ConsoleApp(store)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            titles = [command.title for command in app.get_system_commands(app.screen)]
            assert "Theme" in titles
            assert "Quit" in titles

            # Simulate picking a built-in theme through the command palette:
            # it sets `app.theme` directly, the same as `action_change_theme`.
            assert "dracula" in app.available_themes
            app.theme = "dracula"
            await wait_for_async(pilot, lambda: engine.store.config.theme == "dracula")
            assert any("Palette: dracula" in line for line in app.transcript)

            app._input_queue.put("/exit")
            await pilot.pause(0.2)

        # Reopen: mirrors the real `_cmd_console` flow, store loaded first.
        reopened_store = ConfigStore(config_path)
        reopened_store.ensure()
        reopened_engine = ConsoleApp(reopened_store)
        reopened_app = ConsoleTUI(reopened_engine)
        async with reopened_app.run_test() as pilot:
            await pilot.pause(0.05)
            assert reopened_app.theme == "dracula"
            reopened_app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())


def test_tui_theme_command_lists_and_selects_builtin_themes(tmp_path: Path):
    async def main():
        engine = make_engine(tmp_path)
        app = ConsoleTUI(engine)
        async with app.run_test() as pilot:
            await pilot.pause(0.2)
            app._input.value = "/theme"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: any("Palettes:" in line for line in app.transcript))
            assert any("nord:" in line for line in app.transcript)
            assert any("  * graphite:" in line for line in app.transcript)

            app._input.value = "/theme nord"
            await pilot.press("enter")
            await wait_for_async(pilot, lambda: app.theme == "nord")
            assert engine.store.config.theme == "nord"
            app._input_queue.put("/exit")
            await pilot.pause(0.2)

    asyncio.run(main())
