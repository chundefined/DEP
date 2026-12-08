"""DEP - Textual front-end for the interactive console.

The layout separates an input panel from a scrollable output panel, and adds a
sidebar with repository, branch, environment and detection progress. The session
engine runs in a worker thread, so dispatch, gates, flows and delegation are
exactly the same as in the line-based REPL.
"""

from __future__ import annotations

import queue
import threading
from typing import Iterable

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Key, MouseDown
from textual.theme import Theme
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, RichLog, Static

from dep.console import palettes, render, state
from dep.console.app import ConsoleApp


def _textual_theme(palette: palettes.Palette) -> Theme:
    return Theme(
        name=palette.name,
        primary=palette.primary,
        secondary=palette.secondary,
        warning=palette.warning,
        error=palette.error,
        success=palette.success,
        accent=palette.accent,
        foreground=palette.foreground,
        background=palette.background,
        surface=palette.surface,
        panel=palette.surface,
        boost=palette.background,
        dark=True,
        luminosity_spread=0.0,
        text_alpha=1.0,
    )


class ConsoleTUI(App):
    """Full-screen console front-end."""

    TITLE = "DEP console"

    CSS = """
    Screen {
        background: $background;
        color: $foreground;
    }
    #body {
        height: 1fr;
        background: $background;
    }
    #main {
        width: 1fr;
        background: $background;
    }
    #output {
        height: 1fr;
        border: none;
        padding: 0 1;
        background: $background;
        color: $foreground;
        background-tint: $foreground 3%;
        scrollbar-size: 1 1;
        scrollbar-color: $primary 35%;
        scrollbar-background: $background;
        scrollbar-color-hover: $primary 55%;
        scrollbar-color-active: $primary 70%;
    }
    #output:focus {
        background-tint: $foreground 3%;
    }
    #sidebar {
        width: 46;
        height: 100%;
        border: none;
        padding: 1 2;
        background: $surface;
        color: $primary;
    }
    #command-input {
        height: 3;
        margin: 1;
        border: none;
        padding: 1 1;
        background: $surface;
        color: $primary;
        background-tint: $foreground 5%;
    }
    #command-input:focus {
        border: none;
        background-tint: $foreground 5%;
    }
    #command-input > .input--cursor {
        background: $accent;
        color: $background;
    }
    #command-input > .input--selection {
        background: $accent;
        color: $background;
    }
    #command-input > .input--placeholder {
        color: $secondary;
    }
    #command-input > .input--suggestion {
        color: $secondary;
    }
    #autocomplete {
        height: auto;
        max-height: 10;
        display: none;
        border: none;
        background: $surface;
        color: $primary;
        background-tint: transparent 0%;
    }
    #autocomplete:focus {
        background-tint: transparent 0%;
    }
    #autocomplete > ListItem {
        background: $surface;
        color: $primary;
    }
    #autocomplete > ListItem.-hovered {
        background: $background;
        color: $accent;
    }
    #autocomplete > ListItem.-highlight {
        background: $background;
        color: $accent;
    }
    Header {
        background: $panel;
        color: $primary;
    }
    Footer {
        background: $panel;
        color: $secondary;
    }
    FooterKey {
        background: $panel;
        color: $secondary;
    }
    FooterKey .footer-key--key {
        background: $background;
        color: $primary;
    }
    FooterKey .footer-key--description {
        background: $panel;
        color: $secondary;
    }
    FooterLabel {
        background: $panel;
        color: $secondary;
    }
    """

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("tab", "complete", "Complete"),
    ]

    def __init__(self, engine: ConsoleApp) -> None:
        super().__init__()
        self.engine = engine
        for palette in palettes.PALETTES.values():
            self.register_theme(_textual_theme(palette))
        self._theme_watch_ready = False
        self._apply_theme()
        self.session_return_code = 0
        self.transcript: list[str] = []
        self.pending_prompt: str | None = None
        self._input_queue: queue.Queue[str] = queue.Queue()
        self._suggestions: list[str] = []
        self._suggestion_index = 0
        self._worker: threading.Thread | None = None

    # ---------------------------------------------------------------- layout ---

    def compose(self) -> ComposeResult:
        yield Header(icon="")
        with Horizontal(id="body"):
            with Vertical(id="main"):
                yield RichLog(id="output", wrap=True, markup=False)
                yield ListView(id="autocomplete")
                yield Input(
                    placeholder="Type /help for commands, /exit to leave",
                    id="command-input",
                )
            yield Static(id="sidebar")
        yield Footer()

    @property
    def _output(self) -> RichLog:
        return self.query_one("#output", RichLog)

    @property
    def _input(self) -> Input:
        return self.query_one("#command-input", Input)

    @property
    def _sidebar(self) -> Static:
        return self.query_one("#sidebar", Static)

    @property
    def _autocomplete(self) -> ListView:
        return self.query_one("#autocomplete", ListView)

    def on_mount(self) -> None:
        self._theme_watch_ready = True
        self.engine.read = self._read
        self.engine.write = self._write
        self.engine.prompter.read = self._read
        self.engine.prompter.write = self._write
        self.engine.on_theme_changed = self._theme_changed
        self.engine.theme_catalog = self._theme_catalog
        self.engine.active_theme_name = lambda: self.theme
        self.engine.is_tty = lambda: True
        self.engine.interactive_startup = True
        self._apply_theme()
        self._focus_input()
        self._refresh_sidebar()
        self.set_interval(0.75, self._refresh_sidebar)
        self._worker = threading.Thread(target=self._run_engine, daemon=True)
        self._worker.start()

    def _run_engine(self) -> None:
        rc = self.engine.run()
        self.session_return_code = rc
        self.call_from_thread(self.exit, rc)

    def _theme_catalog(self) -> dict[str, str]:
        # Every registered theme is selectable through `/theme`, including
        # Textual's built-ins: the command palette (Ctrl+P) already offers
        # them, so `/theme` and the palette agree on what is available.
        catalog: dict[str, str] = {}
        for name in sorted(self.available_themes):
            palette = palettes.PALETTES.get(name)
            catalog[name] = palette.description if palette else "Built-in Textual theme"
        return catalog

    def _theme_changed(self) -> None:
        self.call_from_thread(self._apply_theme)

    def _apply_theme(self) -> None:
        name = self.engine.store.config.theme
        self.theme = name if name and name in self.available_themes else palettes.DEFAULT_PALETTE

    def watch_theme(self, old_theme: str, new_theme: str) -> None:
        # Fires for every change, including a pick from Textual's own
        # command palette (Ctrl+P), not only from `/theme`. Persisting here
        # keeps a single source of truth: whichever way the user changes the
        # palette, it is remembered for the next `dep console`.
        if not self._theme_watch_ready:
            return
        if new_theme == self.engine.store.config.theme:
            return
        self.engine.store.config.theme = new_theme
        try:
            self.engine.store.save()
        except OSError as exc:
            self._write_now(f"Cannot save palette: {exc}")
            return
        self._write_now(f"Palette: {new_theme}")

    # ------------------------------------------------------- engine bridge ---

    def _write(self, line: str) -> None:
        self.transcript.append(line)
        self.call_from_thread(self._append_output, line)

    def _write_now(self, line: str) -> None:
        # Used only from callbacks that already run on the UI thread (for
        # example `watch_theme`), where `call_from_thread` would raise.
        self.transcript.append(line)
        self._append_output(line)

    def _append_output(self, line: str) -> None:
        self._output.write(line)

    def _read(self, prompt: str) -> str:
        # The session prompt is transient UI state, not transcript content.
        # Guided prompts (a path, a name, a message) are written to the output
        # so the question and the answer stay in the transcript.
        session_prompt = prompt.startswith("dep") and prompt.endswith("> ")
        self.pending_prompt = prompt
        self.call_from_thread(self._show_prompt, prompt, session_prompt)
        try:
            return self._input_queue.get()
        finally:
            self.pending_prompt = None
            self.call_from_thread(self._clear_prompt)

    def _show_prompt(self, prompt: str, session_prompt: bool) -> None:
        self._input.placeholder = prompt.strip()
        if not session_prompt:
            self._output.write(prompt)

    def _clear_prompt(self) -> None:
        self._input.placeholder = "Type /help for commands, /exit to leave"
        self._focus_input()

    # ---------------------------------------------------------------- input ---

    def _focus_input(self) -> None:
        self._input.focus()
        self._input.cursor_position = len(self._input.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self._suggestions:
            self._accept_suggestion(self._suggestions[self._suggestion_index])
            return
        value = event.value
        event.input.value = ""
        self._hide_suggestions()
        self._output.write(f"> {value}")
        self._input_queue.put(value)
        self._focus_input()

    def on_key(self, event: Key) -> None:
        if not self._suggestions:
            return
        if event.key == "down":
            self._move_suggestion(1)
            event.stop()
        elif event.key == "up":
            self._move_suggestion(-1)
            event.stop()

    def _move_suggestion(self, delta: int) -> None:
        self._suggestion_index = (self._suggestion_index + delta) % len(self._suggestions)
        self._autocomplete.index = self._suggestion_index

    def on_input_changed(self, event: Input.Changed) -> None:
        value = event.value
        if value.startswith("/") and " " not in value:
            prefix = value[1:]
            self._suggestions = [
                f"/{spec.name}" for spec in self.engine._catalog if spec.name.startswith(prefix)
            ]
            if self._suggestions and value not in self._suggestions:
                self._show_suggestions(self._suggestions)
                return
        self._hide_suggestions()

    def _show_suggestions(self, suggestions: Iterable[str]) -> None:
        listing = self._autocomplete
        listing.clear()
        self._suggestion_index = 0
        for suggestion in suggestions:
            spec = next((s for s in self.engine._catalog if f"/{s.name}" == suggestion), None)
            description = f" - {spec.description}" if spec else ""
            listing.append(ListItem(Label(f"{suggestion}{description}")))
        listing.index = 0
        listing.styles.display = "block"

    def _hide_suggestions(self) -> None:
        self._suggestions = []
        self._suggestion_index = 0
        self._autocomplete.index = None
        self._autocomplete.styles.display = "none"

    def action_complete(self) -> None:
        if self._suggestions:
            self._accept_suggestion(self._suggestions[self._suggestion_index])

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        index = event.list_view.index
        if index is not None and 0 <= index < len(self._suggestions):
            self._accept_suggestion(self._suggestions[index])

    def _accept_suggestion(self, suggestion: str) -> None:
        self._input.value = suggestion
        self._input.cursor_position = len(suggestion)
        self._hide_suggestions()
        self._focus_input()

    def on_mouse_down(self, event: MouseDown) -> None:
        if self._click_in_autocomplete(event):
            return
        if self._suggestions:
            self._hide_suggestions()
        self._focus_input()

    def _click_in_autocomplete(self, event: MouseDown) -> bool:
        if not self._suggestions or event.widget is None:
            return False
        return event.widget is self._autocomplete or self._autocomplete in event.widget.ancestors

    # --------------------------------------------------------------- sidebar ---

    def _refresh_sidebar(self) -> None:
        try:
            self._sidebar.update(self._sidebar_text())
        except Exception:
            # A sidebar refresh must never break the session.
            pass

    def _sidebar_text(self) -> str:
        entry = self.engine.store.active()
        if entry is None:
            entries = self.engine.store.entries()
            if not entries:
                return "No active repository\n\n/init-repo to create one"
            return "No active repository\n\n/repo to select one\n/init-repo to create one"

        repo = state.build_repo_state(entry)
        lines = render.status_lines(repo)
        if not repo.valid:
            return "\n".join(lines)

        detection = self.engine._current_detection(repo)
        if detection:
            flow = self.engine._flow(detection)
            self.engine._hydrate_flow(flow, repo)
            steps = state.build_steps(flow, repo)
            lines.append("")
            lines.extend(render.flow_lines(flow, steps))
        return "\n".join(lines)
