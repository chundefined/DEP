"""DEP - Textual front-end for the interactive console.

The layout follows the OpenCode terminal: an input panel separated from a
scrollable output panel, and a sidebar with repository, branch, environment and
detection progress. The session engine runs in a worker thread, so dispatch,
gates, flows and delegation are exactly the same as in the line-based REPL.
"""

from __future__ import annotations

import queue
import threading
from typing import Iterable

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, RichLog, Static

from dep.console import render, state
from dep.console.app import ConsoleApp


class ConsoleTUI(App):
    """Full-screen console front-end."""

    TITLE = "DEP console"

    CSS = """
    #body {
        height: 1fr;
    }
    #main {
        width: 1fr;
    }
    #output {
        height: 1fr;
        border: solid $primary;
        padding: 0 1;
    }
    #sidebar {
        width: 46;
        border: solid $secondary;
        padding: 1;
    }
    #command-input {
        border: solid $accent;
    }
    #autocomplete {
        height: auto;
        max-height: 10;
        display: none;
    }
    """

    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("tab", "complete", "Complete"),
    ]

    def __init__(self, engine: ConsoleApp) -> None:
        super().__init__()
        self.engine = engine
        self.session_return_code = 0
        self.transcript: list[str] = []
        self.pending_prompt: str | None = None
        self._input_queue: queue.Queue[str] = queue.Queue()
        self._suggestions: list[str] = []
        self._worker: threading.Thread | None = None

    # ---------------------------------------------------------------- layout ---

    def compose(self) -> ComposeResult:
        yield Header()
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
        self.engine.read = self._read
        self.engine.write = self._write
        self.engine.prompter.read = self._read
        self.engine.prompter.write = self._write
        self.engine.is_tty = lambda: True
        self.engine.interactive_startup = True
        self._refresh_sidebar()
        self.set_interval(0.75, self._refresh_sidebar)
        self._worker = threading.Thread(target=self._run_engine, daemon=True)
        self._worker.start()

    def _run_engine(self) -> None:
        rc = self.engine.run()
        self.session_return_code = rc
        self.call_from_thread(self.exit, rc)

    # ------------------------------------------------------- engine bridge ---

    def _write(self, line: str) -> None:
        self.transcript.append(line)
        self.call_from_thread(self._append_output, line)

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

    # ---------------------------------------------------------------- input ---

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value
        event.input.value = ""
        self._hide_suggestions()
        self._output.write(f"> {value}")
        self._input_queue.put(value)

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
        for suggestion in suggestions:
            spec = next((s for s in self.engine._catalog if f"/{s.name}" == suggestion), None)
            description = f" - {spec.description}" if spec else ""
            listing.append(ListItem(Label(f"{suggestion}{description}")))
        listing.styles.display = "block"

    def _hide_suggestions(self) -> None:
        self._suggestions = []
        self._autocomplete.styles.display = "none"

    def action_complete(self) -> None:
        if self._suggestions:
            self._accept_suggestion(self._suggestions[0])

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        index = event.list_view.index
        if index is not None and 0 <= index < len(self._suggestions):
            self._accept_suggestion(self._suggestions[index])

    def _accept_suggestion(self, suggestion: str) -> None:
        self._input.value = suggestion
        self._input.cursor_position = len(suggestion)
        self._hide_suggestions()
        self._input.focus()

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
