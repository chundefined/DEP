"""DEP - interactive console (``dep console``).

The console is a thin interactive layer over the existing CLI handlers. It keeps
a local list of detection repositories, shows the repository and branch state
derived from Git, and blocks commands that would skip a lifecycle step. It never
writes detection content or reimplements validation rules.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
