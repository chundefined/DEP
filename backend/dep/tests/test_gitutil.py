"""Tests for the gitutil helpers added for the interactive console."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dep import gitutil
from dep.gitutil import GitError


# ---------------------------------------------------------------- helpers ---

def git(root: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=check
    ).stdout.strip()


def init(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")


def commit_file(root: Path, name: str, content: str = "x") -> None:
    (root / name).write_text(content)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", f"add {name}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    init(root)
    commit_file(root, "a.txt")
    return root


@pytest.fixture
def remote_and_clone(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A bare remote, the work repository that pushes to it, and a clone."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    work = tmp_path / "work"
    init(work)
    commit_file(work, "a.txt")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-q", "-u", "origin", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    git(clone, "config", "user.email", "t@example.com")
    git(clone, "config", "user.name", "Test")
    git(clone, "config", "commit.gpgsign", "false")
    return remote, work, clone


# ------------------------------------------------------------ read helpers ---

def test_is_work_tree_and_head(repo: Path, tmp_path: Path):
    assert gitutil.is_work_tree(repo)
    assert not gitutil.is_work_tree(tmp_path / "elsewhere")
    assert gitutil.head_sha(repo) is not None


def test_head_sha_none_without_commits(tmp_path: Path):
    root = tmp_path / "empty"
    init(root)
    assert gitutil.head_sha(root) is None


def test_upstream_none_without_remote(repo: Path):
    assert gitutil.upstream(repo) is None


def test_ahead_behind_none_for_unknown_ref(repo: Path):
    assert gitutil.ahead_behind(repo, "main", "origin/main") is None


def test_operation_none_when_clean(repo: Path):
    assert gitutil.operation_in_progress(repo) is None


def test_operation_merge_in_progress(repo: Path):
    git(repo, "switch", "-q", "-c", "side")
    commit_file(repo, "side.txt")
    git(repo, "switch", "-q", "main")
    commit_file(repo, "main.txt")
    git(repo, "merge", "--no-commit", "--no-ff", "side", check=False)
    assert gitutil.operation_in_progress(repo) == "merge"


def test_operation_cherry_pick_in_progress(repo: Path):
    git(repo, "switch", "-q", "-c", "side")
    commit_file(repo, "side.txt")
    git(repo, "switch", "-q", "main")
    (repo / ".git" / "CHERRY_PICK_HEAD").write_text("deadbeef\n")
    assert gitutil.operation_in_progress(repo) == "cherry-pick"


def test_remote_url_and_set_remote(repo: Path):
    assert gitutil.remote_url(repo) is None
    gitutil.set_remote(repo, "https://example.com/a.git")
    assert gitutil.remote_url(repo) == "https://example.com/a.git"
    gitutil.set_remote(repo, "https://example.com/b.git")
    assert gitutil.remote_url(repo) == "https://example.com/b.git"
    gitutil.remove_remote(repo)
    assert gitutil.remote_url(repo) is None


def test_init_creates_work_tree(tmp_path: Path):
    root = tmp_path / "fresh"
    root.mkdir()
    gitutil.init(root)
    assert gitutil.is_work_tree(root)


def test_list_branches_local_and_remote(remote_and_clone):
    _remote, work, clone = remote_and_clone
    git(work, "switch", "-q", "-c", "feature/x")
    git(work, "push", "-q", "origin", "feature/x")
    git(clone, "fetch", "-q", "origin")
    branches = gitutil.list_branches(clone)
    local = [b.name for b in branches if b.kind == "local"]
    remote = [b.name for b in branches if b.kind == "remote"]
    assert local == ["main"]
    assert "origin/feature/x" in remote
    assert "origin/HEAD" not in remote


def test_branch_exists(repo: Path):
    assert gitutil.branch_exists(repo, "main", "local")
    assert not gitutil.branch_exists(repo, "nope", "local")
    assert not gitutil.branch_exists(repo, "origin/main", "remote")


def test_is_ancestor(repo: Path):
    first = gitutil.head_sha(repo)
    commit_file(repo, "b.txt")
    assert gitutil.is_ancestor(repo, first, "HEAD")
    assert not gitutil.is_ancestor(repo, "HEAD", first)


def test_switch_branch(repo: Path):
    git(repo, "switch", "-q", "-c", "other")
    git(repo, "switch", "-q", "main")
    gitutil.switch_branch(repo, "other")
    assert gitutil.current_branch(repo) == "other"


def test_create_branch(repo: Path):
    gitutil.create_branch(repo, "feature/new")
    assert gitutil.current_branch(repo) == "feature/new"


def test_create_branch_on_unborn_head(tmp_path: Path):
    root = tmp_path / "unborn"
    init(root)
    gitutil.create_branch(root, "develop")
    assert gitutil.current_branch(root) == "develop"


def test_create_tracking_branch(remote_and_clone):
    _remote, work, clone = remote_and_clone
    git(work, "switch", "-q", "-c", "feature/remote-only")
    git(work, "push", "-q", "origin", "feature/remote-only")
    git(clone, "fetch", "-q", "origin")
    assert not gitutil.branch_exists(clone, "feature/remote-only", "local")
    gitutil.create_tracking_branch(clone, "feature/remote-only", "origin/feature/remote-only")
    assert gitutil.current_branch(clone) == "feature/remote-only"
    assert gitutil.upstream(clone) == "origin/feature/remote-only"


def test_fetch_unreachable_remote_raises(repo: Path):
    git(repo, "remote", "add", "origin", "/nonexistent/remote/path.git")
    with pytest.raises(GitError):
        gitutil.fetch(repo, prune=True)


def test_fetch_prune_succeeds(remote_and_clone):
    _remote, _work, clone = remote_and_clone
    gitutil.fetch(clone, prune=True)
    assert gitutil.upstream(clone) == "origin/main"


# ------------------------------------------------------- divergence cases ---

def test_divergence_clean(remote_and_clone):
    _remote, _work, clone = remote_and_clone
    assert gitutil.ahead_behind(clone, "main", "origin/main") == (0, 0)


def test_divergence_ahead(remote_and_clone):
    _remote, _work, clone = remote_and_clone
    commit_file(clone, "local.txt")
    assert gitutil.ahead_behind(clone, "main", "origin/main") == (1, 0)


def test_divergence_behind(remote_and_clone):
    _remote, work, clone = remote_and_clone
    commit_file(work, "remote.txt")
    git(work, "push", "-q", "origin", "main")
    git(clone, "fetch", "-q", "origin")
    assert gitutil.ahead_behind(clone, "main", "origin/main") == (0, 1)


def test_divergence_diverged(remote_and_clone):
    _remote, work, clone = remote_and_clone
    commit_file(work, "remote.txt")
    git(work, "push", "-q", "origin", "main")
    commit_file(clone, "local.txt")
    git(clone, "fetch", "-q", "origin")
    assert gitutil.ahead_behind(clone, "main", "origin/main") == (1, 1)


def test_detached_head(repo: Path):
    git(repo, "checkout", "-q", "--detach")
    assert gitutil.current_branch(repo) == "(detached HEAD)"
    assert gitutil.upstream(repo) is None
