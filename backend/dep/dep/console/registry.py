"""DEP - command catalog, slash parsing and step gates for the console.

The catalog is the single source of truth for dispatch, ``/help`` and
preconditions. A command cannot be added without declaring its gate, so help and
gating cannot drift apart.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Iterable

from dep.console.state import DEVELOPMENT_ENVIRONMENT, RepoState


@dataclass(frozen=True)
class CommandSpec:
    """One console command."""

    name: str
    usage: str
    description: str
    requires: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedCommand:
    """A parsed input line: the command name and the raw argument string."""

    name: str
    args: str
    raw: str


@dataclass(frozen=True)
class GateContext:
    """Facts needed to evaluate the gates of one command."""

    repo: RepoState | None
    detection_id: str | None = None
    detection_validation: bool | None = None
    repo_validation: bool | None = None


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reason: str | None = None
    next_command: str | None = None


def parse_line(line: str) -> ParsedCommand | None:
    """Parse ``/name args``. Empty input returns None and is a no-op."""
    text = line.strip()
    if not text:
        return None
    if text.startswith("/"):
        body = text[1:]
    else:
        body = text
    if not body.strip():
        return None
    parts = body.split(None, 1)
    name = parts[0]
    args = parts[1].strip() if len(parts) > 1 else ""
    return ParsedCommand(name=name, args=args, raw=text)


def suggest(name: str, names: Iterable[str]) -> str | None:
    """Return the closest command name, or None when nothing is close."""
    matches = difflib.get_close_matches(name, list(names), n=1, cutoff=0.6)
    return matches[0] if matches else None


def find(specs: Iterable[CommandSpec], name: str) -> CommandSpec | None:
    for spec in specs:
        if spec.name == name:
            return spec
    return None


# --------------------------------------------------------------------------- #
# Gates
# --------------------------------------------------------------------------- #

def _gate_repo_active(ctx: GateContext) -> GateResult | None:
    if ctx.repo is None:
        return GateResult(False, "no active repository; select or initialize one", "/repo")
    if not ctx.repo.valid:
        problem = ctx.repo.problem or "the repository is not valid"
        return GateResult(False, f"the active repository is not available: {problem}", "/repo")
    return None


def _gate_tree_clean(ctx: GateContext) -> GateResult | None:
    repo = ctx.repo
    if repo is None:
        return None
    if repo.clean:
        return None
    return GateResult(
        False,
        f"{repo.pending_files} pending file(s); validate and commit first",
        "/commit",
    )


def _gate_environment_is_dev(ctx: GateContext) -> GateResult | None:
    repo = ctx.repo
    if repo is None:
        return None
    if repo.environment == DEVELOPMENT_ENVIRONMENT:
        return None
    current = repo.environment or "unmapped"
    return GateResult(
        False,
        f"the development environment ('{DEVELOPMENT_ENVIRONMENT}') is required (current: {current})",
        "/switch-branch",
    )


def _gate_validation_passed(ctx: GateContext) -> GateResult | None:
    ok = ctx.detection_validation
    if ok is None:
        ok = ctx.repo_validation
    if ok is None:
        return GateResult(False, "validation has not run; run /validate-repo", "/validate-repo")
    if not ok:
        return GateResult(False, "repository validation failed; run /validate-repo", "/validate-repo")
    return None


def _gate_branch_not_protected(ctx: GateContext) -> GateResult | None:
    repo = ctx.repo
    if repo is None:
        return None
    if not repo.protected:
        return None
    environment = repo.environment or "unknown"
    return GateResult(
        False,
        f"the branch is protected (environment '{environment}' requires approval)",
        "/switch-branch",
    )


_GATES = {
    "repo_active": _gate_repo_active,
    "tree_clean": _gate_tree_clean,
    "environment_is_dev": _gate_environment_is_dev,
    "validation_passed": _gate_validation_passed,
    "branch_not_protected": _gate_branch_not_protected,
}


def evaluate_gates(requires: Iterable[str], ctx: GateContext) -> GateResult:
    """Evaluate gates in declaration order; the first failure blocks."""
    for name in requires:
        gate = _GATES.get(name)
        if gate is None:
            continue
        result = gate(ctx)
        if result is not None:
            return result
    return GateResult(True)
