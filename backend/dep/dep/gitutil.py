"""DEP - Thin wrapper over the system ``git`` executable.

Kept free of CLI and detection knowledge so other commands can reuse it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class GitError(Exception):
    """Raised when a git command fails or git is unavailable."""


@dataclass(frozen=True)
class StatusEntry:
    """One entry of ``git status --porcelain=v1 -z``."""

    code: str
    path: str
    orig_path: str | None = None

    @property
    def paths(self) -> list[str]:
        return [self.path] + ([self.orig_path] if self.orig_path else [])


def run_git(
    root: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    if shutil.which("git") is None:
        raise GitError("git executable not found in PATH")
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=merged_env,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return proc


def toplevel(path: Path) -> Path | None:
    """Return the work tree top level containing *path*, or None."""
    if not Path(path).exists():
        return None
    proc = run_git(path, "rev-parse", "--show-toplevel", check=False)
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip()).resolve()


def current_branch(root: Path) -> str:
    proc = run_git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    name = proc.stdout.strip()
    return name or "(detached HEAD)"


def has_head(root: Path) -> bool:
    return run_git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def parse_status(raw: str) -> list[StatusEntry]:
    """Parse NUL-separated porcelain v1 output, handling rename/copy pairs."""
    fields = raw.split("\0")
    entries: list[StatusEntry] = []
    i = 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if len(field) < 4:
            continue
        code, path = field[:2], field[3:]
        orig = None
        if "R" in code or "C" in code:
            orig = fields[i] if i < len(fields) else None
            i += 1
        entries.append(StatusEntry(code=code, path=path, orig_path=orig))
    return entries


def status(root: Path) -> list[StatusEntry]:
    proc = run_git(root, "status", "--porcelain=v1", "-z", "-uall")
    return parse_status(proc.stdout)


def show_head_file(root: Path, rel_path: str) -> str | None:
    """Return the content of *rel_path* at HEAD, or None if unavailable."""
    proc = run_git(root, "show", f"HEAD:{rel_path}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def add_all(root: Path) -> None:
    run_git(root, "add", "-A")


def staged_summary(root: Path) -> list[str]:
    proc = run_git(root, "diff", "--cached", "--name-status")
    return [line for line in proc.stdout.splitlines() if line.strip()]


def commit(root: Path, message: str) -> str:
    """Create a commit and return its short hash."""
    run_git(root, "commit", "-m", message)
    return run_git(root, "rev-parse", "--short", "HEAD").stdout.strip()


# --------------------------------------------------------------------------- #
# Read-only helpers used by the interactive console
# --------------------------------------------------------------------------- #

def is_work_tree(root: Path) -> bool:
    """Return True when *root* is inside a Git work tree."""
    return toplevel(root) is not None


def head_sha(root: Path) -> str | None:
    proc = run_git(root, "rev-parse", "HEAD", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def upstream(root: Path) -> str | None:
    """Return the upstream ref of the current branch, or None when unset."""
    proc = run_git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", check=False)
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def ahead_behind(root: Path, branch: str, upstream_ref: str) -> tuple[int, int] | None:
    """Return ``(ahead, behind)`` of *branch* against *upstream_ref*, or None."""
    proc = run_git(root, "rev-list", "--left-right", "--count", f"{upstream_ref}...{branch}", check=False)
    if proc.returncode != 0:
        return None
    parts = proc.stdout.split()
    if len(parts) != 2:
        return None
    behind, ahead = int(parts[0]), int(parts[1])
    return ahead, behind


@dataclass(frozen=True)
class Branch:
    """A local or remote branch reference."""

    name: str
    kind: str  # "local" or "remote"


def list_branches(root: Path) -> list[Branch]:
    """List local branches first, then remote branches, excluding ``*/HEAD``."""
    local = run_git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads", check=False)
    remote = run_git(root, "for-each-ref", "--format=%(refname:short)", "refs/remotes", check=False)
    branches: list[Branch] = []
    for name in local.stdout.splitlines():
        name = name.strip()
        if name:
            branches.append(Branch(name=name, kind="local"))
    for name in remote.stdout.splitlines():
        name = name.strip()
        if name and not name.endswith("/HEAD"):
            branches.append(Branch(name=name, kind="remote"))
    return branches


def operation_in_progress(root: Path) -> str | None:
    """Return the in-progress Git operation name, or None."""
    proc = run_git(root, "rev-parse", "--absolute-git-dir", check=False)
    if proc.returncode != 0:
        return None
    git_dir = Path(proc.stdout.strip())
    checks = (
        ("merge", git_dir / "MERGE_HEAD"),
        ("rebase", git_dir / "REBASE_HEAD"),
        ("rebase", git_dir / "rebase-merge"),
        ("rebase", git_dir / "rebase-apply"),
        ("cherry-pick", git_dir / "CHERRY_PICK_HEAD"),
        ("revert", git_dir / "REVERT_HEAD"),
    )
    for label, path in checks:
        if path.exists():
            return label
    return None


def remote_url(root: Path, name: str = "origin") -> str | None:
    proc = run_git(root, "remote", "get-url", name, check=False)
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


# --------------------------------------------------------------------------- #
# Mutation helpers used by the interactive console
# --------------------------------------------------------------------------- #

def init(root: Path) -> None:
    run_git(root, "init", "-q")


def set_remote(root: Path, url: str, name: str = "origin") -> None:
    """Add *name* when missing, otherwise replace its URL."""
    if remote_url(root, name) is None:
        run_git(root, "remote", "add", name, url)
    else:
        run_git(root, "remote", "set-url", name, url)


def remove_remote(root: Path, name: str = "origin") -> None:
    run_git(root, "remote", "remove", name, check=False)


def fetch(root: Path, prune: bool = True) -> None:
    """Fetch with terminal prompts disabled so missing credentials fail fast."""
    args = ["fetch"]
    if prune:
        args.append("--prune")
    run_git(root, *args, env={"GIT_TERMINAL_PROMPT": "0"})


def switch_branch(root: Path, branch: str) -> None:
    run_git(root, "switch", branch)


def create_tracking_branch(root: Path, local_name: str, remote_ref: str) -> None:
    run_git(root, "switch", "-c", local_name, "--track", remote_ref)


def create_branch(root: Path, name: str) -> None:
    run_git(root, "switch", "-c", name)


def branch_exists(root: Path, name: str, kind: str = "local") -> bool:
    prefix = "refs/heads" if kind == "local" else "refs/remotes"
    proc = run_git(root, "show-ref", "--verify", "--quiet", f"{prefix}/{name}", check=False)
    return proc.returncode == 0


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    proc = run_git(root, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    return proc.returncode == 0
