"""DEP - repository, branch and per-detection state for the console.

Everything here is derived from Git and the repository files on every prompt.
Nothing is persisted: a derived step that outlived the repository state would
lie about it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from dep import gitutil
from dep.console.config import RepoEntry, is_valid_repository
from dep.environments import (
    EnvironmentConfig,
    EnvironmentConfigError,
    is_protected,
    load_environment_config,
    load_environment_details,
)
from dep.gitutil import Branch, GitError

DEVELOPMENT_ENVIRONMENT = "dev"

STEP_LABELS = (
    ("exists", "detection exists"),
    ("validated", "repository validation passes"),
    ("committed", "changes committed"),
    ("contained", "commit contained in the development branch"),
)


@dataclass
class RepoState:
    """A snapshot of the active repository, computed on demand."""

    root: Path
    name: str
    valid: bool = True
    problem: str | None = None
    branch: str = "(unknown)"
    environment: str | None = None
    protected: bool = False
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    staged: int = 0
    modified: int = 0
    untracked: int = 0
    operation: str | None = None

    @property
    def clean(self) -> bool:
        return self.staged == 0 and self.modified == 0 and self.untracked == 0

    @property
    def pending_files(self) -> int:
        return self.staged + self.modified + self.untracked


@dataclass
class BranchInfo:
    """One branch with the environment declared for it."""

    name: str
    kind: str
    environment: str | None
    current: bool


def _count_status(root: Path) -> tuple[int, int, int]:
    try:
        entries = gitutil.status(root)
    except GitError:
        return 0, 0, 0
    staged = modified = untracked = 0
    for entry in entries:
        code = entry.code
        if code == "??":
            untracked += 1
            continue
        if len(code) >= 1 and code[0] not in (" ", "?"):
            staged += 1
        if len(code) >= 2 and code[1] not in (" ", "?"):
            modified += 1
    return staged, modified, untracked


def load_environments(root: Path) -> EnvironmentConfig | None:
    """Return the branch mapping, or None when it is missing or malformed."""
    try:
        return load_environment_config(root)
    except EnvironmentConfigError:
        return None


def build_repo_state(entry: RepoEntry) -> RepoState:
    """Build a :class:`RepoState` for a registered repository entry."""
    root = Path(entry.path).expanduser()
    valid, problem = is_valid_repository(root)
    if not valid:
        return RepoState(root=root, name=entry.name, valid=False, problem=problem)

    state = RepoState(root=root, name=entry.name)

    if not gitutil.is_work_tree(root):
        state.branch = "(no git)"
        return state

    state.branch = gitutil.current_branch(root)
    config = load_environments(root)
    if config is not None:
        state.environment = config.environment_for(state.branch)
        state.protected = is_protected(state.branch, config, load_environment_details(root))

    state.upstream = gitutil.upstream(root)
    if state.upstream:
        divergence = gitutil.ahead_behind(root, state.branch, state.upstream)
        if divergence is not None:
            state.ahead, state.behind = divergence

    state.staged, state.modified, state.untracked = _count_status(root)
    state.operation = gitutil.operation_in_progress(root)
    return state


def branch_short_name(branch: Branch) -> str:
    """Return the branch name without the remote prefix."""
    if branch.kind == "remote" and "/" in branch.name:
        return branch.name.split("/", 1)[1]
    return branch.name


def list_branch_infos(root: Path, config: EnvironmentConfig | None) -> list[BranchInfo]:
    """List local branches first, then remote branches, with their environment."""
    current = gitutil.current_branch(root)
    infos: list[BranchInfo] = []
    for branch in gitutil.list_branches(root):
        short = branch_short_name(branch)
        environment = config.environment_for(short) if config is not None else None
        is_current = branch.kind == "local" and branch.name == current
        infos.append(
            BranchInfo(
                name=branch.name,
                kind=branch.kind,
                environment=environment,
                current=is_current,
            )
        )
    return infos


# --------------------------------------------------------------------------- #
# Detection lookups
# --------------------------------------------------------------------------- #

def detection_paths(root: Path) -> list[Path]:
    detections = Path(root) / "detections"
    if not detections.is_dir():
        return []
    return sorted(detections.rglob("detection.yml"))


def _read_detection(path: Path) -> dict[str, Any] | None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, dict) else None


def find_detection(root: Path, detection_id: str) -> Path | None:
    """Return the ``detection.yml`` path for *detection_id*, or None."""
    for path in detection_paths(root):
        data = _read_detection(path)
        if data and data.get("id") == detection_id:
            return path
    return None


def detection_name(root: Path, detection_id: str) -> str | None:
    path = find_detection(root, detection_id)
    if path is None:
        return None
    data = _read_detection(path) or {}
    name = data.get("name")
    return name if isinstance(name, str) else None


def detection_ids(root: Path) -> set[str]:
    ids: set[str] = set()
    for path in detection_paths(root):
        data = _read_detection(path)
        if data and isinstance(data.get("id"), str):
            ids.add(data["id"])
    return ids


def detection_dir(root: Path, detection_id: str) -> Path | None:
    path = find_detection(root, detection_id)
    return path.parent if path is not None else None


def detection_pending(root: Path, detection_id: str) -> bool:
    """True when the detection folder has uncommitted changes."""
    folder = detection_dir(root, detection_id)
    if folder is None:
        return False
    try:
        rel = folder.relative_to(root).as_posix()
        entries = gitutil.status(root)
    except (ValueError, GitError):
        return False
    prefix = rel.rstrip("/") + "/"
    return any(entry.path == rel or entry.path.startswith(prefix) for entry in entries)


def detection_committed(root: Path, detection_id: str) -> bool:
    """True when the detection is present at HEAD."""
    folder = detection_dir(root, detection_id)
    if folder is None:
        return False
    try:
        rel = folder.relative_to(root).as_posix()
    except ValueError:
        return False
    return gitutil.show_head_file(root, f"{rel}/detection.yml") is not None


def detection_contained(root: Path, detection_id: str, config: EnvironmentConfig | None) -> bool:
    """True when HEAD is contained in the development branch."""
    if config is None:
        return False
    dev_branch = config.branch_for(DEVELOPMENT_ENVIRONMENT)
    if dev_branch is None or not gitutil.branch_exists(root, dev_branch, "local"):
        return False
    return gitutil.is_ancestor(root, "HEAD", dev_branch)


# --------------------------------------------------------------------------- #
# Flows and validation cache
# --------------------------------------------------------------------------- #

@dataclass
class Step:
    key: str
    label: str
    state: str  # "done", "current" or "blocked"
    reason: str | None = None
    next_command: str | None = None


@dataclass
class FlowState:
    """One progress flow per detection, keyed by detection id."""

    detection_id: str
    validation: bool | None = None
    validation_errors: list[str] = field(default_factory=list)

    def record_validation(self, ok: bool, errors: list[str]) -> None:
        self.validation = ok
        self.validation_errors = list(errors)

    def invalidate(self) -> None:
        self.validation = None
        self.validation_errors = []


def derive_steps(
    flow: FlowState,
    *,
    exists: bool,
    pending: bool,
    committed: bool,
    contained: bool,
    protected: bool,
    dev_branch: str | None,
) -> list[Step]:
    """Derive the four lifecycle steps from repository facts.

    Pure function: no Git calls, so every state is easy to test.
    """
    if not exists:
        steps = [
            Step(
                "exists",
                STEP_LABELS[0][1],
                "blocked",
                "detection not found; run /new-detection",
                "/new-detection",
            )
        ]
        for key, label in STEP_LABELS[1:]:
            steps.append(Step(key, label, "blocked", "complete step 1 first"))
        return steps

    steps = [Step("exists", STEP_LABELS[0][1], "done")]

    if flow.validation is None:
        steps.append(
            Step("validated", STEP_LABELS[1][1], "current", "run /validate-repo", "/validate-repo")
        )
    elif flow.validation:
        steps.append(Step("validated", STEP_LABELS[1][1], "done"))
    else:
        steps.append(
            Step(
                "validated",
                STEP_LABELS[1][1],
                "blocked",
                "repository validation failed; run /validate-repo",
                "/validate-repo",
            )
        )

    validated_done = flow.validation is True

    if not validated_done:
        steps.append(Step("committed", STEP_LABELS[2][1], "blocked", "complete validation first"))
    elif pending:
        if protected:
            steps.append(
                Step(
                    "committed",
                    STEP_LABELS[2][1],
                    "blocked",
                    "the branch is protected; switch to the development branch",
                    "/switch-branch",
                )
            )
        else:
            steps.append(
                Step("committed", STEP_LABELS[2][1], "current", "commit the changes", "/commit")
            )
    elif committed:
        steps.append(Step("committed", STEP_LABELS[2][1], "done"))
    else:
        steps.append(
            Step("committed", STEP_LABELS[2][1], "current", "commit the changes", "/commit")
        )

    committed_done = validated_done and committed and not pending

    if not committed_done:
        steps.append(Step("contained", STEP_LABELS[3][1], "blocked", "complete the commit first"))
    elif contained:
        steps.append(Step("contained", STEP_LABELS[3][1], "done"))
    else:
        target = dev_branch or "the development branch"
        steps.append(
            Step(
                "contained",
                STEP_LABELS[3][1],
                "current",
                f"open a pull request into {target}",
            )
        )

    return steps


def build_steps(flow: FlowState, state: RepoState) -> list[Step]:
    """Derive the steps for *flow* from the current repository state."""
    if not state.valid or not state.root.is_dir():
        return [
            Step("exists", STEP_LABELS[0][1], "blocked", "the active repository is not available")
        ]
    config = load_environments(state.root)
    exists = find_detection(state.root, flow.detection_id) is not None
    return derive_steps(
        flow,
        exists=exists,
        pending=detection_pending(state.root, flow.detection_id),
        committed=detection_committed(state.root, flow.detection_id),
        contained=detection_contained(state.root, flow.detection_id, config),
        protected=state.protected,
        dev_branch=config.branch_for(DEVELOPMENT_ENVIRONMENT) if config else None,
    )


def tree_fingerprint(root: Path) -> str:
    """Fingerprint of HEAD plus the size and mtime of every changed file."""
    hasher = hashlib.sha256()
    hasher.update((gitutil.head_sha(root) or "").encode("utf-8"))
    try:
        entries = gitutil.status(root)
    except GitError:
        entries = []
    for entry in sorted(entries, key=lambda item: item.path):
        hasher.update(entry.code.encode("utf-8"))
        hasher.update(entry.path.encode("utf-8"))
        try:
            stat = (root / entry.path).stat()
            hasher.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
        except OSError:
            pass
    return hasher.hexdigest()


class ValidationCache:
    """Validation results keyed by detection id and tree fingerprint."""

    def __init__(self) -> None:
        self._results: dict[tuple[str, str], tuple[bool, list[str]]] = {}

    def get(self, detection_id: str, fingerprint: str) -> tuple[bool, list[str]] | None:
        return self._results.get((detection_id, fingerprint))

    def set(self, detection_id: str, fingerprint: str, ok: bool, errors: list[str]) -> None:
        self._results[(detection_id, fingerprint)] = (ok, list(errors))

    def clear(self) -> None:
        self._results.clear()
