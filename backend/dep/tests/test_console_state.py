"""Tests for repository state, branch mapping, flows and the validation cache."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from dep import gitutil
from dep.console import state
from dep.console.config import RepoEntry
from dep.console.state import (
    FlowState,
    ValidationCache,
    build_repo_state,
    build_steps,
    derive_steps,
    list_branch_infos,
    tree_fingerprint,
)

FIXTURE = Path(__file__).parent / "fixtures" / "repos" / "valid"
DET_DIR = "detections/identity/DET-0001-kerberos-brute-force"
DET_ID = "DET-0001"


# ---------------------------------------------------------------- helpers ---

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
    return root


def entry(root: Path) -> RepoEntry:
    return RepoEntry(name="work", path=str(root))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path)


def on_branch(root: Path, branch: str) -> None:
    git(root, "switch", "-q", "-c", branch)


# -------------------------------------------------------------- RepoState ---

def test_mapped_branch_environment(repo: Path):
    on_branch(repo, "develop")
    result = build_repo_state(entry(repo))
    assert result.valid
    assert result.branch == "develop"
    assert result.environment == "dev"
    assert not result.protected


def test_protected_branch(repo: Path):
    result = build_repo_state(entry(repo))
    assert result.branch == "main"
    assert result.environment == "prod"
    assert result.protected


def test_unmapped_branch(repo: Path):
    on_branch(repo, "feature/DET-0001-x")
    result = build_repo_state(entry(repo))
    assert result.environment is None
    assert not result.protected


def test_detached_head(repo: Path):
    git(repo, "checkout", "-q", "--detach")
    result = build_repo_state(entry(repo))
    assert result.branch == "(detached HEAD)"
    assert result.environment is None


def test_no_upstream_reports_unknown_divergence(repo: Path):
    result = build_repo_state(entry(repo))
    assert result.upstream is None
    assert result.ahead is None and result.behind is None


def test_dirty_counts(repo: Path):
    (repo / DET_DIR / "detection.yml").write_text(
        (repo / DET_DIR / "detection.yml").read_text() + "\n"
    )
    (repo / "NEW.md").write_text("new")
    result = build_repo_state(entry(repo))
    assert result.modified == 1
    assert result.untracked == 1
    assert not result.clean

    git(repo, "add", "-A")
    result = build_repo_state(entry(repo))
    assert result.staged >= 1
    assert result.modified == 0
    assert result.untracked == 0


def test_invalid_repository_is_reported(tmp_path: Path):
    result = build_repo_state(entry(tmp_path / "missing"))
    assert not result.valid
    assert result.problem == "path does not exist"


def test_operation_in_progress(repo: Path):
    on_branch(repo, "side")
    (repo / "side.txt").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: side")
    git(repo, "switch", "-q", "main")
    (repo / "main.txt").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: main")
    subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", "side"],
        cwd=repo,
        capture_output=True,
    )
    result = build_repo_state(entry(repo))
    assert result.operation == "merge"


# ------------------------------------------------------------- branch list ---

def test_branch_listing_marks_current_and_unmapped(repo: Path):
    on_branch(repo, "develop")
    on_branch(repo, "feature/DET-0001-kerberos-brute-force")
    config = state.load_environments(repo)
    infos = list_branch_infos(repo, config)
    current = [info for info in infos if info.current]
    assert len(current) == 1
    assert current[0].name == "feature/DET-0001-kerberos-brute-force"
    assert current[0].environment is None

    develop = next(info for info in infos if info.name == "develop")
    assert develop.environment == "dev"
    assert infos[0].kind == "local"


def test_branch_listing_remote_environment(repo: Path, tmp_path: Path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    on_branch(repo, "develop")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "develop")
    infos = list_branch_infos(repo, state.load_environments(repo))
    remote_develop = next(info for info in infos if info.kind == "remote")
    assert remote_develop.name == "origin/develop"
    assert remote_develop.environment == "dev"


# ------------------------------------------------------------ derive steps ---

def base_flow(validation: bool | None = True) -> FlowState:
    flow = FlowState(DET_ID)
    flow.validation = validation
    return flow


def test_steps_when_detection_missing():
    steps = derive_steps(
        base_flow(),
        exists=False,
        pending=False,
        committed=False,
        contained=False,
        protected=False,
        dev_branch="develop",
    )
    assert steps[0].state == "blocked"
    assert "detection not found" in steps[0].reason
    assert all(step.state == "blocked" for step in steps[1:])


def test_steps_validation_not_run():
    steps = derive_steps(
        base_flow(None),
        exists=True,
        pending=False,
        committed=False,
        contained=False,
        protected=False,
        dev_branch="develop",
    )
    assert [step.state for step in steps] == ["done", "current", "blocked", "blocked"]
    assert steps[1].next_command == "/validate-repo"


def test_steps_validation_failed():
    steps = derive_steps(
        base_flow(False),
        exists=True,
        pending=True,
        committed=False,
        contained=False,
        protected=False,
        dev_branch="develop",
    )
    assert steps[1].state == "blocked"
    assert "validation failed" in steps[1].reason


def test_steps_pending_commit():
    steps = derive_steps(
        base_flow(),
        exists=True,
        pending=True,
        committed=False,
        contained=False,
        protected=False,
        dev_branch="develop",
    )
    assert [step.state for step in steps] == ["done", "done", "current", "blocked"]
    assert steps[2].next_command == "/commit"


def test_steps_pending_commit_on_protected_branch():
    steps = derive_steps(
        base_flow(),
        exists=True,
        pending=True,
        committed=False,
        contained=False,
        protected=True,
        dev_branch="develop",
    )
    assert steps[2].state == "blocked"
    assert "protected" in steps[2].reason


def test_steps_committed_not_contained():
    steps = derive_steps(
        base_flow(),
        exists=True,
        pending=False,
        committed=True,
        contained=False,
        protected=False,
        dev_branch="develop",
    )
    assert [step.state for step in steps] == ["done", "done", "done", "current"]
    assert "develop" in steps[3].reason


def test_steps_all_done():
    steps = derive_steps(
        base_flow(),
        exists=True,
        pending=False,
        committed=True,
        contained=True,
        protected=False,
        dev_branch="develop",
    )
    assert [step.state for step in steps] == ["done", "done", "done", "done"]


# -------------------------------------------------------------- flow state ---

def test_two_flows_keep_independent_steps():
    first = FlowState("DET-0001")
    second = FlowState("DET-0002")
    first.record_validation(True, [])
    second.record_validation(False, ["bad"])
    assert first.validation is True
    assert second.validation is False
    assert second.validation_errors == ["bad"]
    second.invalidate()
    assert second.validation is None
    assert first.validation is True


def test_flow_steps_from_repository(repo: Path):
    on_branch(repo, "develop")
    flow = FlowState(DET_ID)
    flow.record_validation(True, [])
    steps = build_steps(flow, build_repo_state(entry(repo)))
    assert [step.state for step in steps] == ["done", "done", "done", "done"]


# ------------------------------------------------------ fingerprint/cache ---

def test_fingerprint_changes_after_file_change(repo: Path):
    on_branch(repo, "develop")
    (repo / "NOTES.md").write_text("one")
    first = tree_fingerprint(repo)
    (repo / "NOTES.md").write_text("two")
    second = tree_fingerprint(repo)
    assert first != second


def test_fingerprint_changes_after_commit(repo: Path):
    (repo / "NOTES.md").write_text("one")
    before = tree_fingerprint(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: notes")
    after = tree_fingerprint(repo)
    assert before != after


def test_validation_cache_invalidation(repo: Path):
    cache = ValidationCache()
    fingerprint = tree_fingerprint(repo)
    cache.set(DET_ID, fingerprint, True, [])
    assert cache.get(DET_ID, fingerprint) == (True, [])

    (repo / "NOTES.md").write_text("one")
    new_fingerprint = tree_fingerprint(repo)
    assert cache.get(DET_ID, new_fingerprint) is None

    cache.set(DET_ID, new_fingerprint, False, ["bad"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: notes")
    assert cache.get(DET_ID, tree_fingerprint(repo)) is None


def test_detection_helpers(repo: Path):
    assert state.find_detection(repo, DET_ID) is not None
    assert state.find_detection(repo, "DET-9999") is None
    assert state.detection_name(repo, DET_ID) == "Kerberos Brute Force"
    assert state.detection_ids(repo) == {DET_ID}
    assert not state.detection_pending(repo, DET_ID)
    assert state.detection_committed(repo, DET_ID)

    (repo / DET_DIR / "docs" / "investigation.md").write_text("changed")
    assert state.detection_pending(repo, DET_ID)


def test_detection_contained_in_development(repo: Path):
    on_branch(repo, "develop")
    config = state.load_environments(repo)
    assert state.detection_contained(repo, DET_ID, config)
    on_branch(repo, "feature/DET-0001-kerberos-brute-force")
    (repo / "NOTES.md").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: notes")
    assert not state.detection_contained(repo, DET_ID, config)
