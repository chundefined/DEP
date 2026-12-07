"""DEP - named color palettes for the interactive console.

This module contains only data and lookup logic. It deliberately has no Textual
imports, so the headless session can list and persist a palette without loading
the full-screen front-end.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PALETTE = "graphite"


@dataclass(frozen=True)
class Palette:
    """Colors shared by every region of the full-screen console."""

    name: str
    description: str
    background: str
    surface: str
    foreground: str
    primary: str
    secondary: str
    accent: str
    warning: str
    error: str
    success: str


PALETTES: dict[str, Palette] = {
    "graphite": Palette(
        name="graphite",
        description="Black and dark gray with white and gray text",
        background="#000000",
        surface="#1a1a1a",
        foreground="#ffffff",
        primary="#d0d0d0",
        secondary="#8a8a8a",
        accent="#d0d0d0",
        warning="#d0d0d0",
        error="#d0d0d0",
        success="#d0d0d0",
    ),
    "midnight": Palette(
        name="midnight",
        description="Dark navy with pastel blue and lavender",
        background="#10141f",
        surface="#1b2233",
        foreground="#e6edf7",
        primary="#a8c5e8",
        secondary="#8b98ad",
        accent="#c3b5fd",
        warning="#e8d8a8",
        error="#f2b8c6",
        success="#a7dcc3",
    ),
    "rose": Palette(
        name="rose",
        description="Dark plum with pastel pink and peach",
        background="#1a1218",
        surface="#291c25",
        foreground="#f5e9ee",
        primary="#f2b8c6",
        secondary="#a88f9b",
        accent="#f6c9a0",
        warning="#f6dfa0",
        error="#f2a8b8",
        success="#b8dfc0",
    ),
    "mint": Palette(
        name="mint",
        description="Dark green-gray with pastel mint and aqua",
        background="#0f1715",
        surface="#1a2723",
        foreground="#e7f2ed",
        primary="#a7dcc3",
        secondary="#8fa79c",
        accent="#a8d8e8",
        warning="#e3ddb0",
        error="#ecb0b0",
        success="#a7dcc3",
    ),
}


def resolve(name: str | None) -> Palette:
    """Return the requested palette, or the default when it is unavailable."""
    if name is not None:
        palette = PALETTES.get(name)
        if palette is not None:
            return palette
    return PALETTES[DEFAULT_PALETTE]
