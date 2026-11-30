"""DEP - rendering helpers for the interactive console.

Every function returns plain lines so the caller controls the output stream and
tests can assert the text without a terminal.
"""

from __future__ import annotations

from pathlib import Path

from dep import gitutil
from dep.console.registry import CommandSpec
from dep.console.state import BranchInfo, FlowState, RepoState, Step
from dep.gitutil import GitError

_STEP_MARKERS = {"done": "[x]", "current": "[ ]", "blocked": "[-]"}


def status_lines(repo: RepoState) -> list[str]:
    """Repository, branch, environment, upstream and pending counts."""
    lines = [f"Repository: {repo.name} ({repo.root})"]
    if not repo.valid:
        lines.append(f"  Problem: {repo.problem}")
        return lines

    lines.append(f"Branch: {repo.branch}")
    protection = " (protected)" if repo.protected else ""
    lines.append(f"Environment: {repo.environment or 'unmapped'}{protection}")
    if repo.upstream:
        lines.append(f"Upstream: {repo.upstream}")
        lines.append(
            f"Divergence: {repo.ahead} ahead, {repo.behind} behind (as of last fetch)"
        )
    else:
        lines.append("Upstream: none")
        lines.append("Divergence: unknown (no upstream)")
    lines.append(
        f"Pending: {repo.staged} staged, {repo.modified} modified, "
        f"{repo.untracked} untracked"
    )
    if repo.operation:
        lines.append(f"Operation: {repo.operation} in progress")
    return lines


def _branch_line(info: BranchInfo) -> str:
    marker = "*" if info.current else " "
    environment = info.environment or "unmapped"
    return f"  {marker} {info.name} ({environment})"


def branch_lines(infos: list[BranchInfo]) -> list[str]:
    """Local branches first, then remote branches, each with its environment."""
    lines = ["Local branches:"]
    lines.extend(_branch_line(info) for info in infos if info.kind == "local")
    remote = [info for info in infos if info.kind == "remote"]
    if remote:
        lines.append("Remote branches:")
        lines.extend(_branch_line(info) for info in remote)
    return lines


def help_lines(specs: list[CommandSpec]) -> list[str]:
    """Every command with its usage and a one-line description."""
    width = max((len(spec.usage) for spec in specs), default=0) + 2
    lines = ["Commands:"]
    for spec in specs:
        lines.append(f"  {spec.usage.ljust(width)}{spec.description}")
    return lines


def flow_lines(flow: FlowState, steps: list[Step]) -> list[str]:
    """The per-detection flow with done, current and blocked steps."""
    lines = [f"Flow {flow.detection_id}:"]
    for step in steps:
        marker = _STEP_MARKERS.get(step.state, "[ ]")
        line = f"  {marker} {step.label}"
        if step.reason:
            line += f" - {step.reason}"
        lines.append(line)
    return lines


def pending_lines(root: Path) -> list[str]:
    """The pending files reported when a switch is refused."""
    try:
        entries = gitutil.status(root)
    except GitError:
        return []
    return [f"  {entry.code} {entry.path}" for entry in entries]
