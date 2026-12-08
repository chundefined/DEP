"""DEP - line-based prompt helpers for the interactive console.

Prompts read one line at a time through an injected callable so a session can be
driven from a test without a terminal.
"""

from __future__ import annotations

from typing import Callable

Reader = Callable[[str], str]
Writer = Callable[[str], None]
Validator = Callable[[str], "str | None"]


class Prompter:
    """Numbered selection, confirmation and validated text prompts."""

    def __init__(self, read: Reader, write: Writer) -> None:
        self.read = read
        self.write = write

    def text(
        self,
        label: str,
        default: str | None = None,
        validator: Validator | None = None,
        allow_empty: bool = False,
    ) -> str:
        suffix = f" [{default}]" if default is not None else ""
        while True:
            raw = self.read(f"{label}{suffix}: ")
            value = raw.strip()
            if not value:
                if default is not None:
                    value = default
                elif allow_empty:
                    return ""
                else:
                    self.write("  a value is required")
                    continue
            if validator is not None:
                problem = validator(value)
                if problem:
                    self.write(f"  {problem}")
                    continue
            return value

    def confirm(self, label: str, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        while True:
            raw = self.read(f"{label} [{hint}]: ").strip().lower()
            if not raw:
                return default
            if raw in ("y", "yes"):
                return True
            if raw in ("n", "no"):
                return False
            self.write("  answer y or n")

    def select(
        self,
        label: str,
        options: list[str],
        default_index: int | None = None,
    ) -> int:
        if not options:
            raise ValueError("select() needs at least one option")
        self.write(label)
        for index, option in enumerate(options, start=1):
            marker = " (default)" if default_index is not None and index - 1 == default_index else ""
            self.write(f"  {index}. {option}{marker}")
        while True:
            raw = self.read(f"Select [1-{len(options)}]: ").strip()
            if not raw:
                if default_index is not None:
                    return default_index
                self.write("  a value is required")
                continue
            try:
                choice = int(raw)
            except ValueError:
                self.write(f"  enter a number between 1 and {len(options)}")
                continue
            if 1 <= choice <= len(options):
                return choice - 1
            self.write(f"  enter a number between 1 and {len(options)}")
