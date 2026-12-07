"""Tests for the interactive console session, commands, gates and delegation."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dep import gitutil
from dep.console import state
from dep.console.app import ConsoleApp
from dep.console.config import ConfigStore
from dep.console.prompt import Prompter
from dep.console.registry import parse_line, suggest
from dep.gitutil import GitError

FIXTURE = Path(__file__).parent / "fixtures" / "repos" / "valid"
DET_DIR = "detections/identity/DET-0001-kerberos-brute-force"


# ---------------------------------------------------------------- helpers ---

def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


class Script:
    """Scripted input: returns queued lines, then raises EOFError."""

    def __init__(self, lines=()):
        self.lines = list(lines)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


def make_app(tmp_path: Path, lines=(), *, ensure=True, is_tty=True, startup=False):
    store = ConfigStore(tmp_path / "config.json")
    if ensure:
        store.ensure()
    script = Script(lines)
    out: list[str] = []
    app = ConsoleApp(
        store,
        read=script,
        write=out.append,
        is_tty=lambda: is_tty,
        interactive_startup=startup,
    )
    return app, out, script


def make_repo(tmp_path: Path, branch: str = "develop") -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE, root)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "chore: baseline")
    if branch != "main":
        git(root, "switch", "-q", "-c", branch)
    return root


def register(app: ConsoleApp, root: Path, name: str = "work"):
    entry = app.store.add_repo(root, name=name)
    app.store.select(entry.name)
    app.store.save()
    return entry


def text(out: list[str]) -> str:
    return "\n".join(out)


def commits(root: Path) -> int:
    return int(git(root, "rev-list", "--count", "HEAD"))


def steps_for(app: ConsoleApp, detection_id: str):
    repo = app._repo_state()
    flow = app._flow(detection_id)
    app._hydrate_flow(flow, repo)
    return state.build_steps(flow, repo)


# ------------------------------------------------------------- parsing ---

def test_parse_line_slash_and_args():
    parsed = parse_line("/switch-branch develop")
    assert parsed.name == "switch-branch"
    assert parsed.args == "develop"


def test_parse_line_empty():
    assert parse_line("") is None
    assert parse_line("   ") is None


def test_suggest_closest():
    assert suggest("statsu", ["status", "commit"]) == "status"


def test_empty_input_is_noop(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    assert app.dispatch("") == 0
    assert out == []


def test_unknown_command_suggests_and_runs_nothing(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    app._handlers["status"] = lambda args: pytest.fail("handler must not run")
    rc = app.dispatch("/statsu")
    assert rc == 1
    assert "Did you mean /status" in out[-1]
    assert "/help" in out[-1]


def test_unknown_command_without_suggestion(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    rc = app.dispatch("/zzzzzz")
    assert rc == 1
    assert "Unknown command" in out[-1]
    assert "/help" in out[-1]


# ----------------------------------------------------------------- loop ---

def test_non_tty_refusal(tmp_path: Path):
    app, out, script = make_app(tmp_path, is_tty=False)
    rc = app.run()
    assert rc == 2
    assert "not a TTY" in out[0]
    assert script.prompts == []


def test_exit_command_returns_zero(tmp_path: Path):
    app, _out, _ = make_app(tmp_path, lines=["/exit"], ensure=False)
    assert app.run() == 0


def test_eof_returns_zero(tmp_path: Path):
    app, _out, _ = make_app(tmp_path, lines=[], ensure=False)
    assert app.run() == 0


def test_interrupt_keeps_session_open(tmp_path: Path):
    store = ConfigStore(tmp_path / "config.json")
    calls: list[int] = []

    def reader(prompt: str) -> str:
        if not calls:
            calls.append(1)
            raise KeyboardInterrupt
        return "/exit"

    app = ConsoleApp(store, read=reader, write=lambda line: None, is_tty=lambda: True)
    assert app.run() == 0
    assert calls == [1]


def test_first_run_creates_config_and_blocks_repo_commands(tmp_path: Path):
    app, out, _ = make_app(tmp_path, lines=["/status", "/exit"], ensure=False)
    assert app.run() == 0
    assert app.store.path.is_file()
    assert "Blocked: /status" in text(out)
    assert "/repo" in text(out)


def test_help_lists_every_command(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    assert app.dispatch("/help") == 0
    rendered = text(out)
    for spec in app._catalog:
        assert spec.usage in rendered
        assert spec.description in rendered


# -------------------------------------------------------------- prompts ---

def test_prompt_text_valid_and_default():
    script = Script(["", "value"])
    out: list[str] = []
    prompter = Prompter(script, out.append)
    assert prompter.text("Name", default="fallback") == "fallback"
    assert prompter.text("Name") == "value"


def test_prompt_text_invalid_retried():
    script = Script(["bad", "good"])
    out: list[str] = []
    prompter = Prompter(script, out.append)

    def validator(value: str):
        return "not allowed" if value == "bad" else None

    assert prompter.text("Name", validator=validator) == "good"
    assert any("not allowed" in line for line in out)


def test_prompt_confirm():
    assert Prompter(Script([""]), lambda line: None).confirm("Go?", True) is True
    assert Prompter(Script(["y"]), lambda line: None).confirm("Go?", False) is True
    assert Prompter(Script(["n"]), lambda line: None).confirm("Go?", True) is False


def test_prompt_select():
    out: list[str] = []
    prompter = Prompter(Script(["2"]), out.append)
    assert prompter.select("Pick", ["a", "b", "c"]) == 1
    prompter = Prompter(Script([""]), out.append)
    assert prompter.select("Pick", ["a", "b"], default_index=0) == 0


# ----------------------------------------------------------- repository ---

def test_repo_selection_updates_prompt(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/repo work") == 0
    assert "Active repository: work" in text(out)
    assert "work|develop|dev" in app._prompt()


def test_repo_interactive_selection(tmp_path: Path):
    root = make_repo(tmp_path)
    other = tmp_path / "other"
    shutil.copytree(FIXTURE, other)
    app, out, _ = make_app(tmp_path, lines=["1"])
    register(app, root, "work")
    app.store.add_repo(other, name="lab")
    app.store.config.active_repo = None
    app.store.save()
    assert app.dispatch("/repo") == 0
    assert app.store.config.active_repo == "work"


def test_repo_without_repositories(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    assert app.dispatch("/repo") == 1
    assert "No repositories registered" in text(out)


def test_init_repo_with_remote(tmp_path: Path):
    target = tmp_path / "fresh"
    app, _out, _ = make_app(
        tmp_path, lines=[str(target), "https://example.com/org/rules.git"]
    )
    assert app.dispatch("/init-repo") == 0
    entry = app.store.active()
    assert entry is not None
    assert entry.remote == "https://example.com/org/rules.git"
    assert gitutil.remote_url(target) == "https://example.com/org/rules.git"
    assert gitutil.current_branch(target) == "develop"
    assert (target / ".dep" / "policies.yml").is_file()
    assert (target / "detections").is_dir()


def test_init_repo_without_remote(tmp_path: Path):
    target = tmp_path / "fresh"
    app, _out, _ = make_app(tmp_path, lines=[str(target), ""])
    assert app.dispatch("/init-repo") == 0
    entry = app.store.active()
    assert entry.remote is None
    assert gitutil.remote_url(target) is None
    assert gitutil.current_branch(target) == "develop"


def test_init_repo_non_empty_aborts(tmp_path: Path):
    target = tmp_path / "fresh"
    target.mkdir()
    (target / "existing.txt").write_text("x")
    app, out, script = make_app(tmp_path, lines=[str(target)])
    assert app.dispatch("/init-repo") == 1
    assert "not empty" in text(out)
    assert app.store.config.repos == []
    # The remote prompt was never reached.
    assert len(script.prompts) == 1


# --------------------------------------------------------------- remote ---

def test_config_remote_repo_sets_missing_remote(tmp_path: Path):
    root = make_repo(tmp_path)
    app, _out, _ = make_app(tmp_path)
    entry = register(app, root)
    assert app.dispatch("/config-remote-repo https://example.com/a.git") == 0
    assert gitutil.remote_url(root) == "https://example.com/a.git"
    assert entry.remote == "https://example.com/a.git"


def test_config_remote_repo_replaces_with_confirmation(tmp_path: Path):
    root = make_repo(tmp_path)
    app, _out, _ = make_app(tmp_path, lines=["y"])
    entry = register(app, root)
    git(root, "remote", "add", "origin", "https://example.com/old.git")
    assert app.dispatch("/config-remote-repo https://example.com/new.git") == 0
    assert gitutil.remote_url(root) == "https://example.com/new.git"
    assert entry.remote == "https://example.com/new.git"


def test_config_remote_repo_declining_changes_nothing(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path, lines=["n"])
    entry = register(app, root)
    git(root, "remote", "add", "origin", "https://example.com/old.git")
    entry.remote = "https://example.com/old.git"
    app.store.save()
    assert app.dispatch("/config-remote-repo https://example.com/new.git") == 0
    assert gitutil.remote_url(root) == "https://example.com/old.git"
    assert entry.remote == "https://example.com/old.git"
    assert "Aborted" in text(out)


def test_config_remote_repo_rejects_invalid_url(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    entry = register(app, root)
    assert app.dispatch("/config-remote-repo bad url") == 1
    assert "whitespace" in text(out)
    assert gitutil.remote_url(root) is None
    assert entry.remote is None


def test_config_remote_repo_git_failure_keeps_config(tmp_path: Path, monkeypatch):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    entry = register(app, root)

    def failing(remote_root, url, name="origin"):
        raise GitError("simulated git failure")

    monkeypatch.setattr(gitutil, "set_remote", failing)
    assert app.dispatch("/config-remote-repo https://example.com/a.git") == 1
    assert "simulated git failure" in text(out)
    assert entry.remote is None


# --------------------------------------------------------------- status ---

def test_status_mapped_branch(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/status") == 0
    rendered = text(out)
    assert "Branch: develop" in rendered
    assert "Environment: dev" in rendered
    assert "Divergence: unknown (no upstream)" in rendered


def test_status_unmapped_branch(tmp_path: Path):
    root = make_repo(tmp_path, branch="feature/DET-0001-x")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/status") == 0
    assert "Environment: unmapped" in text(out)


def test_status_invalid_repository(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    shutil.rmtree(root / "detections")
    assert app.dispatch("/status") == 1
    rendered = text(out)
    assert "Blocked: /status" in rendered
    assert "missing detections/" in rendered
    # The entry is kept and the active repository is not switched away.
    assert app.store.find("work") is not None
    assert app.store.config.active_repo == "work"


def test_fetch_unreachable_keeps_session(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    git(root, "remote", "add", "origin", "/nonexistent/remote.git")
    assert app.dispatch("/fetch") == 1
    assert "Fetch failed" in text(out)
    assert app._running is True


def test_view_branch_lists_environments(tmp_path: Path):
    root = make_repo(tmp_path)
    git(root, "switch", "-q", "-c", "feature/DET-0001-x")
    git(root, "switch", "-q", "develop")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/view-branch") == 0
    rendered = text(out)
    assert "Local branches:" in rendered
    assert "* develop (dev)" in rendered
    assert "feature/DET-0001-x (unmapped)" in rendered


# --------------------------------------------------------------- switch ---

def test_switch_branch_clean(tmp_path: Path):
    root = make_repo(tmp_path)
    app, _out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/switch-branch main") == 0
    assert gitutil.current_branch(root) == "main"


def test_switch_branch_dirty_refused(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    (root / "NOTES.md").write_text("x")
    assert app.dispatch("/switch-branch main") == 1
    assert gitutil.current_branch(root) == "develop"
    assert "pending file(s)" in text(out)
    assert "NOTES.md" in text(out)


def test_switch_branch_unknown(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/switch-branch ghost") == 1
    assert "Unknown branch: ghost" in text(out)


def test_switch_branch_operation_in_progress(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    git(root, "switch", "-q", "-c", "side")
    (root / "side.txt").write_text("x")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "chore: side")
    git(root, "switch", "-q", "develop")
    (root / "main.txt").write_text("x")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "chore: main")
    subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", "side"], cwd=root, capture_output=True
    )
    assert app.dispatch("/switch-branch main") == 1
    assert "in progress" in text(out)


def test_switch_branch_remote_only_creates_tracking(tmp_path: Path):
    root = make_repo(tmp_path)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-q", "-u", "origin", "develop")
    git(root, "switch", "-q", "-c", "feature/remote-only")
    git(root, "push", "-q", "origin", "feature/remote-only")
    git(root, "switch", "-q", "develop")
    git(root, "branch", "-D", "feature/remote-only")

    app, _out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/switch-branch feature/remote-only") == 0
    assert gitutil.current_branch(root) == "feature/remote-only"
    assert gitutil.upstream(root) == "origin/feature/remote-only"


# -------------------------------------------------------- feature branch ---

def test_create_feature_success(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/create-feature DET-0001") == 0
    branch = "feature/DET-0001-kerberos-brute-force"
    assert gitutil.current_branch(root) == branch
    assert app.current_detection == "DET-0001"
    assert branch in text(out)


def test_create_feature_wrong_environment(tmp_path: Path):
    root = make_repo(tmp_path, branch="main")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/create-feature DET-0001") == 1
    assert "Blocked: /create-feature" in text(out)
    assert "development environment" in text(out)
    assert gitutil.current_branch(root) == "main"


def test_create_feature_missing_detection(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/create-feature DET-9999") == 1
    assert "does not exist" in text(out)
    assert "/new-detection" in text(out)


def test_create_feature_existing_branch(tmp_path: Path):
    root = make_repo(tmp_path)
    git(root, "branch", "feature/DET-0001-kerberos-brute-force")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/create-feature DET-0001") == 1
    assert "Branch already exists" in text(out)
    assert gitutil.current_branch(root) == "develop"


def test_create_feature_dirty_tree_blocked(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    (root / "NOTES.md").write_text("x")
    assert app.dispatch("/create-feature DET-0001") == 1
    assert "pending file(s)" in text(out)


# ---------------------------------------------------------- new detection ---

def test_new_detection_success(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path, lines=["Brute Force Test", "sentinel"])
    register(app, root)
    assert app.dispatch("/new-detection") == 0
    assert app.current_detection == "DET-0002"
    assert "DET-0002" in app.flows
    assert state.find_detection(root, "DET-0002") is not None
    assert "Started a flow for DET-0002" in text(out)


def test_new_detection_failure_creates_no_flow(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path, lines=["ab", "sentinel"])
    register(app, root)
    assert app.dispatch("/new-detection") == 1
    assert app.flows == {}
    assert app._running is True


def test_new_detection_blocked_on_protected_branch(tmp_path: Path):
    root = make_repo(tmp_path, branch="main")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/new-detection") == 1
    assert "Blocked: /new-detection" in text(out)
    assert "protected" in text(out)


# ------------------------------------------------------ validate / commit ---

def test_validate_repo_delegation(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/validate-repo") == 0
    assert "Validation passed." in text(out)


def test_validate_repo_failure_keeps_session(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    app.current_detection = "DET-0001"
    (root / DET_DIR / "docs" / "investigation.md").unlink()
    assert app.dispatch("/validate-repo") == 1
    assert "Validation failed" in text(out)
    assert app._running is True
    steps = steps_for(app, "DET-0001")
    assert steps[1].state == "blocked"
    assert "validation failed" in steps[1].reason


def test_validate_command(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    assert app.dispatch("/validate") == 0
    assert "1 file(s), 0 error(s)" in text(out)


def test_commit_blocked_when_validation_fails(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path)
    register(app, root)
    (root / DET_DIR / "docs" / "investigation.md").unlink()
    before = commits(root)
    assert app.dispatch("/commit") == 1
    assert "Blocked: /commit" in text(out)
    assert "validation failed" in text(out)
    assert commits(root) == before


def test_commit_blocked_on_protected_branch(tmp_path: Path):
    root = make_repo(tmp_path, branch="main")
    app, out, _ = make_app(tmp_path)
    register(app, root)
    (root / "NOTES.md").write_text("x")
    before = commits(root)
    assert app.dispatch("/commit") == 1
    assert "Blocked: /commit" in text(out)
    assert "protected" in text(out)
    assert commits(root) == before


def test_commit_success(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path, lines=["chore: update notes"])
    register(app, root)
    (root / "NOTES.md").write_text("x")
    before = commits(root)
    assert app.dispatch("/commit") == 0
    assert commits(root) == before + 1
    assert "Commit created." in text(out)


def test_commit_invalid_message(tmp_path: Path):
    root = make_repo(tmp_path)
    app, out, _ = make_app(tmp_path, lines=["not a message"])
    register(app, root)
    (root / "NOTES.md").write_text("x")
    assert app.dispatch("/commit") == 1
    assert "Invalid commit message" in text(out)


# ------------------------------------------------------------------ e2e ---

def test_end_to_end_detection_flow(tmp_path: Path):
    target = tmp_path / "fresh"
    app, out, script = make_app(tmp_path, lines=[str(target), ""], ensure=False)

    # 1. Initialize from the console: repository registered and on develop.
    assert app.dispatch("/init-repo") == 0
    assert gitutil.current_branch(target) == "develop"
    assert app.store.active().name == "fresh"

    # 2. Create a detection through the guided prompt.
    script.lines.extend(["Example Brute Force", "sentinel"])
    assert app.dispatch("/new-detection") == 0
    detection_id = app.current_detection
    assert detection_id == "DET-0001"
    steps = steps_for(app, detection_id)
    assert [step.state for step in steps] == ["done", "current", "blocked", "blocked"]

    # 3. Validate: step 2 completes, the commit becomes current.
    assert app.dispatch("/validate-repo") == 0
    steps = steps_for(app, detection_id)
    assert [step.state for step in steps] == ["done", "done", "current", "blocked"]

    # 4. Commit on develop: after re-validating, every step is done.
    script.lines.append("feat(DET-0001): add example detection")
    assert app.dispatch("/commit") == 0
    assert app.dispatch("/validate-repo") == 0
    steps = steps_for(app, detection_id)
    assert [step.state for step in steps] == ["done", "done", "done", "done"]

    # 5. Create the feature branch from develop.
    assert app.dispatch("/create-feature DET-0001") == 0
    assert gitutil.current_branch(target) == "feature/DET-0001-example-brute-force"

    # 6. Change, validate and commit on the feature branch.
    overview = target / "detections" / "DET-0001-example-brute-force" / "documentation" / "overview.md"
    overview.write_text(overview.read_text() + "\nMore detail.\n")
    assert app.dispatch("/validate-repo") == 0
    script.lines.append("docs(DET-0001): expand overview")
    assert app.dispatch("/commit") == 0
    assert app.dispatch("/validate-repo") == 0

    steps = steps_for(app, detection_id)
    assert [step.state for step in steps] == ["done", "done", "done", "current"]
    assert "develop" in steps[3].reason
    assert commits(target) == 2


def test_theme_lists_palettes_and_marks_current(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    assert app.dispatch("/theme") == 0
    joined = text(out)
    for name in ("graphite", "midnight", "rose", "mint"):
        assert name in joined
    assert "  * graphite:" in joined


def test_theme_selection_persists_and_notifies(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    callbacks: list[str] = []
    app.on_theme_changed = lambda: callbacks.append(app.store.config.theme)

    assert app.dispatch("/theme midnight") == 0
    assert callbacks == ["midnight"]
    assert json.loads(app.store.path.read_text())["theme"] == "midnight"
    app.store.ensure()
    assert app.store.config.theme == "midnight"

    out.clear()
    assert app.dispatch("/theme") == 0
    assert "  * midnight:" in text(out)


def test_theme_unknown_name_changes_nothing(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    before = app.store.path.read_text()
    callbacks: list[str] = []
    app.on_theme_changed = lambda: callbacks.append("called")

    assert app.dispatch("/theme nope") == 1
    assert "Unknown palette: nope" in text(out)
    assert "graphite" in text(out) and "mint" in text(out)
    assert app.store.config.theme is None
    assert app.store.path.read_text() == before
    assert callbacks == []


def test_theme_save_failure_rolls_back(tmp_path: Path, monkeypatch):
    app, out, _ = make_app(tmp_path)
    app.store.config.theme = "rose"
    app.store.save()
    before = app.store.path.read_text()
    callbacks: list[str] = []
    app.on_theme_changed = lambda: callbacks.append("called")

    def fail_save():
        raise OSError("disk full")

    monkeypatch.setattr(app.store, "save", fail_save)
    assert app.dispatch("/theme mint") == 1
    assert "Cannot save palette" in text(out)
    assert app.store.config.theme == "rose"
    assert app.store.path.read_text() == before
    assert callbacks == []


def test_theme_catalog_hook_lists_injected_themes(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    app.theme_catalog = lambda: {
        "graphite": "curated", "dracula": "Built-in Textual theme"
    }
    app.active_theme_name = lambda: "dracula"

    assert app.dispatch("/theme") == 0
    joined = text(out)
    assert "  * dracula: Built-in Textual theme" in joined
    assert "  graphite: curated" in joined


def test_theme_catalog_hook_accepts_builtin_name(tmp_path: Path):
    app, out, _ = make_app(tmp_path)
    app.theme_catalog = lambda: {"graphite": "curated", "nord": "Built-in Textual theme"}
    app.active_theme_name = lambda: "graphite"
    callbacks: list[str] = []
    app.on_theme_changed = lambda: callbacks.append("called")

    assert app.dispatch("/theme nord") == 0
    assert app.store.config.theme == "nord"
    assert callbacks == ["called"]
