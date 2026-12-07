"""DEP - the interactive console session.

``ConsoleApp`` is a thin layer over the existing CLI handlers: it derives
repository state from Git, evaluates step gates before dispatching a command and
delegates every mutation and validation to the existing modules.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from importlib import resources
from pathlib import Path
from typing import Callable

from jsonschema import Draft202012Validator

import dep.schemas
from dep import gitutil
from dep.cli.commit_cmd import MESSAGE_FORMAT, commit_repo, validate_message
from dep.cli.new_detection import new_detection
from dep.cli.repo import init_repo, validate_repo
from dep.cli.validate import validate_file
from dep.console import palettes, registry, render, state
from dep.console.config import (
    ConfigError,
    ConfigStore,
    RegistryError,
    RepoEntry,
    is_valid_repository,
)
from dep.console.prompt import Prompter
from dep.console.registry import CommandSpec, GateContext
from dep.console.state import FlowState, RepoState, ValidationCache
from dep.gitutil import GitError
from dep.repo import DetectionRepository, RepositoryLoadError
from dep.scaffold import ScaffoldError, slugify
from dep.validation.repo_validator import validate_repository

_FEATURE_RE = re.compile(r"^feature/(DET-\d+)")


def _valid_remote(url: str) -> str | None:
    """Return a problem message for an invalid remote URL, or None."""
    if not url:
        return "the URL is empty"
    if any(char.isspace() for char in url):
        return "the URL contains whitespace"
    return None


class ConsoleApp:
    """Interactive session with injected input and output."""

    def __init__(
        self,
        store: ConfigStore,
        *,
        read: Callable[[str], str] = input,
        write: Callable[[str], None] = print,
        is_tty: Callable[[], bool] | None = None,
        interactive_startup: bool = True,
    ) -> None:
        self.store = store
        self.read = read
        self.write = write
        self.prompter = Prompter(read, write)
        self.is_tty = is_tty if is_tty is not None else (lambda: sys.stdin.isatty())
        self.interactive_startup = interactive_startup
        self.flows: dict[str, FlowState] = {}
        self.validation_cache = ValidationCache()
        self.current_detection: str | None = None
        self.on_theme_changed: Callable[[], None] | None = None
        self.theme_catalog: Callable[[], dict[str, str]] | None = None
        self.active_theme_name: Callable[[], str] | None = None
        self._running = True
        self._exit_code = 0
        self._catalog = self._build_catalog()
        self._handlers: dict[str, Callable[[str], int]] = {
            "help": self._cmd_help,
            "theme": self._cmd_theme,
            "repo": self._cmd_repo,
            "init-repo": self._cmd_init_repo,
            "config-remote-repo": self._cmd_config_remote_repo,
            "status": self._cmd_status,
            "fetch": self._cmd_fetch,
            "view-branch": self._cmd_view_branch,
            "switch-branch": self._cmd_switch_branch,
            "create-feature": self._cmd_create_feature,
            "new-detection": self._cmd_new_detection,
            "validate": self._cmd_validate,
            "validate-repo": self._cmd_validate_repo,
            "commit": self._cmd_commit,
            "exit": self._cmd_exit,
        }

    # ------------------------------------------------------------- catalog ---

    def _build_catalog(self) -> list[CommandSpec]:
        return [
            CommandSpec("help", "/help", "Show this help"),
            CommandSpec("theme", "/theme [name]", "List or select the console palette"),
            CommandSpec("repo", "/repo [name]", "List and select registered repositories"),
            CommandSpec("init-repo", "/init-repo", "Create and register a new repository"),
            CommandSpec(
                "config-remote-repo",
                "/config-remote-repo [url]",
                "Set or replace the remote of the active repository",
                ("repo_active",),
            ),
            CommandSpec(
                "status",
                "/status",
                "Show repository, branch, environment and detection progress",
                ("repo_active",),
            ),
            CommandSpec("fetch", "/fetch", "Refresh remote references", ("repo_active",)),
            CommandSpec(
                "view-branch",
                "/view-branch",
                "List local and remote branches with their environment",
                ("repo_active",),
            ),
            CommandSpec(
                "switch-branch",
                "/switch-branch [name]",
                "Switch to a local branch or a remote-only branch",
                ("repo_active",),
            ),
            CommandSpec(
                "create-feature",
                "/create-feature <DET-ID>",
                "Create a feature branch from the development branch",
                ("repo_active", "tree_clean", "environment_is_dev"),
            ),
            CommandSpec(
                "new-detection",
                "/new-detection",
                "Scaffold a new detection through a guided prompt",
                ("repo_active", "branch_not_protected"),
            ),
            CommandSpec(
                "validate",
                "/validate [path]",
                "Validate detection.yml files against the schema",
                ("repo_active",),
            ),
            CommandSpec(
                "validate-repo",
                "/validate-repo",
                "Validate the whole repository",
                ("repo_active",),
            ),
            CommandSpec(
                "commit",
                "/commit",
                "Validate the repository and create a commit",
                ("repo_active", "validation_passed", "branch_not_protected"),
            ),
            CommandSpec("exit", "/exit", "Exit the console"),
        ]

    # --------------------------------------------------------------- loop ---

    def run(self) -> int:
        if not self.is_tty():
            self.write("dep console requires an interactive terminal (stdin is not a TTY).")
            return 2
        try:
            self.store.ensure()
        except ConfigError as exc:
            self.write(f"Cannot start: {exc}")
            return 2

        if self.on_theme_changed is not None:
            self.on_theme_changed()
        self._startup()

        while self._running:
            try:
                line = self.read(self._prompt())
            except EOFError:
                self.write("")
                break
            except KeyboardInterrupt:
                self.write("")
                continue
            try:
                self.dispatch(line)
            except KeyboardInterrupt:
                self.write("")
                continue
        return self._exit_code

    def _startup(self) -> None:
        self.write("DEP interactive console. Type /help for commands, /exit to leave.")
        entry = self.store.active()
        if entry is None:
            entries = self.store.entries()
            if not entries:
                self.write("No active repository. Run /init-repo to create one.")
                return
            self.write("No active repository.")
            self._list_repos(entries)
            if self.interactive_startup:
                self._select_repository_interactive(entries)

    def _prompt(self) -> str:
        entry = self.store.active()
        if entry is None:
            return "dep> "
        repo = state.build_repo_state(entry)
        if not repo.valid:
            return f"dep [{entry.name}]> "
        label = f"dep [{entry.name}|{repo.branch}|{repo.environment or 'unmapped'}]"
        detection = self._current_detection(repo)
        if detection:
            flow = self._flow(detection)
            self._hydrate_flow(flow, repo)
            steps = state.build_steps(flow, repo)
            done = sum(1 for step in steps if step.state == "done")
            label += f" {detection} {done}/{len(steps)}"
        return label + "> "

    # ----------------------------------------------------------- dispatch ---

    def dispatch(self, line: str) -> int:
        parsed = registry.parse_line(line)
        if parsed is None:
            return 0

        spec = registry.find(self._catalog, parsed.name)
        if spec is None:
            self._unknown(parsed.name)
            return 1

        ctx = self._gate_context(spec)
        result = registry.evaluate_gates(spec.requires, ctx)
        if not result.allowed:
            self.write(f"Blocked: /{spec.name}")
            self.write(f"  Reason: {result.reason}")
            if result.next_command:
                self.write(f"  Next: {result.next_command}")
            return 1

        return self._handlers[spec.name](parsed.args)

    def _unknown(self, name: str) -> None:
        names = [spec.name for spec in self._catalog]
        suggestion = registry.suggest(name, names)
        if suggestion:
            self.write(f"Unknown command: /{name}. Did you mean /{suggestion}? Run /help.")
        else:
            self.write(f"Unknown command: /{name}. Run /help.")

    def _gate_context(self, spec: CommandSpec) -> GateContext:
        repo = self._repo_state()
        detection = self._current_detection(repo)
        repo_validation = None
        if "validation_passed" in spec.requires:
            repo_validation = self._repo_validation_ok(repo)
        return GateContext(
            repo=repo,
            detection_id=detection,
            repo_validation=repo_validation,
        )

    # -------------------------------------------------------------- state ---

    def _repo_state(self) -> RepoState | None:
        entry = self.store.active()
        if entry is None:
            return None
        return state.build_repo_state(entry)

    def _require_repo(self) -> RepoState | None:
        repo = self._repo_state()
        if repo is None or not repo.valid:
            self.write("No valid active repository.")
            return None
        return repo

    def _current_detection(self, repo: RepoState | None) -> str | None:
        if repo is not None and repo.valid:
            match = _FEATURE_RE.match(repo.branch)
            if match:
                return match.group(1)
        return self.current_detection

    def _flow(self, detection_id: str) -> FlowState:
        if detection_id not in self.flows:
            self.flows[detection_id] = FlowState(detection_id)
        return self.flows[detection_id]

    def _hydrate_flow(self, flow: FlowState, repo: RepoState) -> None:
        if not repo.valid:
            flow.invalidate()
            return
        fingerprint = state.tree_fingerprint(repo.root)
        cached = self.validation_cache.get(flow.detection_id, fingerprint)
        if cached is None:
            flow.invalidate()
        else:
            flow.record_validation(*cached)

    def _repo_validation_ok(self, repo: RepoState | None) -> bool | None:
        if repo is None or not repo.valid:
            return None
        try:
            detection_repo = DetectionRepository(repo.root)
        except RepositoryLoadError:
            return False
        errors = validate_repository(detection_repo)
        fingerprint = state.tree_fingerprint(repo.root)
        by_detection: dict[str, list[str]] = {}
        for error in errors:
            by_detection.setdefault(error.detection_id, []).append(str(error))
        repo_errors = by_detection.get("repo", [])
        for detection in detection_repo.detections:
            own = by_detection.get(detection.id, [])
            ok = not own and not repo_errors
            self.validation_cache.set(detection.id, fingerprint, ok, own + repo_errors)
            flow = self.flows.get(detection.id)
            if flow is not None:
                flow.record_validation(ok, own + repo_errors)
        return not errors

    # ------------------------------------------------------------- output ---

    def _emit(self, text: str) -> None:
        for line in text.rstrip("\n").splitlines():
            self.write(line)

    def _delegate(self, action: Callable[[], int]) -> int:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            rc = action()
        self._emit(buffer.getvalue())
        return rc

    def _list_repos(self, entries: list[RepoEntry]) -> None:
        active = self.store.config.active_repo
        self.write("Registered repositories:")
        for entry in entries:
            marker = "*" if entry.name == active else " "
            remote = f" [{entry.remote}]" if entry.remote else ""
            self.write(f"  {marker} {entry.name}: {entry.path}{remote}")

    def _select_repository_interactive(self, entries: list[RepoEntry]) -> None:
        names = [entry.name for entry in entries]
        active = self.store.config.active_repo
        default = names.index(active) if active in names else 0
        index = self.prompter.select("Select a repository:", names, default_index=default)
        self._activate(entries[index])

    def _activate(self, entry: RepoEntry) -> None:
        self.store.select(entry.name)
        self.store.save()
        valid, reason = is_valid_repository(Path(entry.path))
        if not valid:
            self.write(f"WARNING: {entry.path} is not a valid repository: {reason}")
        self.write(f"Active repository: {entry.name} ({entry.path})")

    # ------------------------------------------------------------ handlers ---

    def _cmd_help(self, args: str) -> int:
        for line in render.help_lines(self._catalog):
            self.write(line)
        return 0

    def _cmd_theme(self, args: str) -> int:
        name = args.strip()
        catalog = self.theme_catalog() if self.theme_catalog is not None else {
            palette.name: palette.description for palette in palettes.PALETTES.values()
        }
        current = (
            self.active_theme_name()
            if self.active_theme_name is not None
            else palettes.resolve(self.store.config.theme).name
        )
        if not name:
            self.write("Palettes:")
            for theme_name, description in catalog.items():
                marker = "*" if theme_name == current else " "
                self.write(f"  {marker} {theme_name}: {description}")
            return 0
        if name not in catalog:
            self.write(f"Unknown palette: {name}")
            self.write("Available: " + ", ".join(catalog))
            return 1

        previous = self.store.config.theme
        self.store.config.theme = name
        try:
            self.store.save()
        except OSError as exc:
            self.store.config.theme = previous
            self.write(f"Cannot save palette: {exc}")
            return 1
        self.write(f"Palette: {name}")
        if self.on_theme_changed is not None:
            self.on_theme_changed()
        return 0

    def _cmd_exit(self, args: str) -> int:
        self._running = False
        return 0

    def _cmd_repo(self, args: str) -> int:
        entries = self.store.entries()
        if not entries:
            self.write("No repositories registered. Run /init-repo to create one.")
            return 1
        if args.strip():
            entry = self.store.find(args.strip())
            if entry is None:
                self.write(f"Unknown repository: {args.strip()}")
                self._list_repos(entries)
                return 1
            self._activate(entry)
            return 0
        self._list_repos(entries)
        self._select_repository_interactive(entries)
        return 0

    def _cmd_init_repo(self, args: str) -> int:
        path_text = args.strip()
        if not path_text:
            path_text = self.prompter.text("Repository path")
        target = Path(path_text).expanduser().resolve()

        if target.exists():
            if not target.is_dir():
                self.write(f"Target is not a directory: {target}")
                return 1
            if any(target.iterdir()):
                self.write(f"Target directory is not empty: {target}")
                self.write("Existing content:")
                for child in sorted(target.iterdir())[:10]:
                    self.write(f"  {child.name}")
                return 1

        remote = self.prompter.text("Remote URL (optional)", default="", allow_empty=True)
        remote = remote.strip() or None
        if remote is not None:
            problem = _valid_remote(remote)
            if problem:
                self.write(f"Invalid remote URL: {problem}")
                return 1

        rc = self._delegate(lambda: init_repo(target))
        if rc != 0:
            return rc

        if not gitutil.is_work_tree(target):
            try:
                gitutil.init(target)
            except GitError as exc:
                self.write(f"Git error: {exc}")
                return 1

        try:
            self._ensure_development_branch(target)
        except GitError as exc:
            self.write(f"Git error: {exc}")
            return 1

        if remote is not None:
            try:
                gitutil.set_remote(target, remote)
            except GitError as exc:
                self.write(f"Git error: {exc}")
                return 1

        try:
            entry = self.store.add_repo(target, remote=remote)
        except RegistryError as exc:
            self.write(f"Cannot register the repository: {exc}")
            return 1
        self.store.select(entry.name)
        self.store.save()
        self.write(f"Registered repository '{entry.name}' and made it active.")
        return 0

    def _ensure_development_branch(self, root: Path) -> None:
        """Leave a freshly initialized repository on its development branch.

        A fresh repository starts on the default Git branch, which the default
        template maps to the production environment. The console would block
        every guided step there, so the development branch is created when it
        does not exist and selected before anything is registered.
        """
        config = state.load_environments(root)
        development = (
            config.branch_for(state.DEVELOPMENT_ENVIRONMENT) if config is not None else None
        )
        development = development or "develop"
        if gitutil.current_branch(root) == development:
            return
        if gitutil.branch_exists(root, development, "local"):
            gitutil.switch_branch(root, development)
        else:
            gitutil.create_branch(root, development)

    def _cmd_config_remote_repo(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        url = args.strip()
        if not url:
            url = self.prompter.text("Remote URL")
        problem = _valid_remote(url)
        if problem:
            self.write(f"Invalid remote URL: {problem}")
            return 1

        current = gitutil.remote_url(repo.root)
        if current is not None:
            self.write(f"Current origin: {current}")
            if current != url and not self.prompter.confirm("Replace the current origin?", False):
                self.write("Aborted. Nothing changed.")
                return 0

        try:
            gitutil.set_remote(repo.root, url)
        except GitError as exc:
            self.write(f"Git error: {exc}")
            return 1

        entry = self.store.active()
        if entry is None:
            self.write("No active repository.")
            return 1
        previous = entry.remote
        entry.remote = url
        try:
            self.store.save()
        except OSError as exc:
            entry.remote = previous
            try:
                if current is None:
                    gitutil.remove_remote(repo.root)
                else:
                    gitutil.set_remote(repo.root, current)
            except GitError:
                pass
            self.write(f"Could not write the configuration: {exc}")
            return 1

        self.write(f"Remote set to: {url}")
        return 0

    def _cmd_status(self, args: str) -> int:
        repo = self._repo_state()
        if repo is None:
            self.write("No active repository.")
            return 1
        for line in render.status_lines(repo):
            self.write(line)
        if not repo.valid:
            return 1
        detection = self._current_detection(repo)
        if detection:
            flow = self._flow(detection)
            self._hydrate_flow(flow, repo)
            self.write("")
            for line in render.flow_lines(flow, state.build_steps(flow, repo)):
                self.write(line)
        return 0

    def _cmd_fetch(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        try:
            gitutil.fetch(repo.root, prune=True)
        except GitError as exc:
            self.write(f"Fetch failed: {exc}")
            return 1
        self.write("Fetched with prune.")
        refreshed = self._repo_state()
        if refreshed is not None and refreshed.valid:
            for line in render.status_lines(refreshed)[2:]:
                self.write(line)
        return 0

    def _cmd_view_branch(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        config = state.load_environments(repo.root)
        infos = state.list_branch_infos(repo.root, config)
        for line in render.branch_lines(infos):
            self.write(line)
        return 0

    def _cmd_switch_branch(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        if repo.operation:
            self.write(f"Cannot switch branches: {repo.operation} in progress.")
            return 1
        if not repo.clean:
            self.write(f"Cannot switch branches: {repo.pending_files} pending file(s).")
            for line in render.pending_lines(repo.root):
                self.write(line)
            self.write("Validate and commit first, then switch.")
            return 1

        config = state.load_environments(repo.root)
        infos = state.list_branch_infos(repo.root, config)
        name = args.strip()
        if not name:
            if not infos:
                self.write("No branches found.")
                return 1
            options = [
                f"{info.name} ({info.environment or 'unmapped'})" for info in infos
            ]
            index = self.prompter.select("Select a branch:", options)
            chosen = infos[index]
        else:
            local = next(
                (info for info in infos if info.kind == "local" and info.name == name), None
            )
            if local is not None:
                chosen = local
            else:
                remote_matches = [
                    info
                    for info in infos
                    if info.kind == "remote"
                    and (
                        info.name == name
                        or (info.name.split("/", 1)[-1] == name)
                    )
                ]
                if not remote_matches:
                    self.write(f"Unknown branch: {name}")
                    return 1
                if len(remote_matches) > 1:
                    self.write(f"Ambiguous branch: {name}. Candidates:")
                    for info in remote_matches:
                        self.write(f"  {info.name}")
                    return 1
                chosen = remote_matches[0]

        try:
            if chosen.kind == "local":
                gitutil.switch_branch(repo.root, chosen.name)
            else:
                local_name = chosen.name.split("/", 1)[-1]
                gitutil.create_tracking_branch(repo.root, local_name, chosen.name)
        except GitError as exc:
            self.write(f"Git error: {exc}")
            return 1

        self.write(f"Switched to {chosen.name}.")
        refreshed = self._repo_state()
        if refreshed is not None and refreshed.valid:
            for line in render.status_lines(refreshed):
                self.write(line)
        return 0

    def _cmd_create_feature(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        detection_id = args.strip().upper()
        if not detection_id:
            detection_id = self.prompter.text("Detection id (DET-NNNN)").upper()

        if state.find_detection(repo.root, detection_id) is None:
            self.write(
                f"Detection {detection_id} does not exist; create it first with /new-detection."
            )
            return 1

        name = state.detection_name(repo.root, detection_id) or ""
        try:
            slug = slugify(name)
        except ScaffoldError as exc:
            self.write(f"Cannot build a branch name: {exc}")
            return 1

        branch = f"feature/{detection_id}-{slug}"
        remote_exists = any(
            info.kind == "remote" and info.name.split("/", 1)[-1] == branch
            for info in state.list_branch_infos(repo.root, state.load_environments(repo.root))
        )
        if gitutil.branch_exists(repo.root, branch, "local") or remote_exists:
            self.write(f"Branch already exists: {branch}")
            return 1

        try:
            gitutil.create_branch(repo.root, branch)
        except GitError as exc:
            self.write(f"Git error: {exc}")
            return 1

        self.current_detection = detection_id
        self.write(f"Created and switched to {branch}.")
        return 0

    def _cmd_new_detection(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1

        name = self.prompter.text("Detection name")
        platforms_text = self.prompter.text(
            "Platforms (comma separated)", default="sentinel"
        )
        platforms = [
            item for item in re.split(r"[,\s]+", platforms_text) if item
        ]

        before = state.detection_ids(repo.root)
        rc = self._delegate(
            lambda: new_detection(name, platforms=platforms, repo=repo.root)
        )
        if rc != 0:
            return rc

        after = state.detection_ids(repo.root)
        created = sorted(after - before)
        if not created:
            self.write("The scaffold reported success but no new detection was found.")
            return 1

        detection_id = created[0]
        self.current_detection = detection_id
        flow = self._flow(detection_id)
        self.write(f"Started a flow for {detection_id}.")
        refreshed = self._repo_state()
        if refreshed is not None and refreshed.valid:
            self._hydrate_flow(flow, refreshed)
            for line in render.flow_lines(flow, state.build_steps(flow, refreshed)):
                self.write(line)
        return 0

    def _load_schema(self) -> dict:
        schema_path = resources.files(dep.schemas) / "detection.schema.json"
        return json.loads(schema_path.read_text(encoding="utf-8"))

    def _cmd_validate(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        target = Path(args.strip()).expanduser() if args.strip() else repo.root
        if not target.exists():
            self.write(f"Not found: {target}")
            return 2

        schema = self._load_schema()
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)

        if target.is_file():
            files = [target]
        else:
            files = sorted(target.rglob("detection.yml"))
        if not files:
            self.write("No detection.yml file found")
            return 2

        buffer = io.StringIO()
        total = 0
        with contextlib.redirect_stdout(buffer):
            for path in files:
                print(f"\n{path}")
                count = validate_file(path, validator)
                total += count
                print("  OK" if count == 0 else f"  {count} error(s)")
            print(f"\n{len(files)} file(s), {total} error(s)")
        self._emit(buffer.getvalue())
        return 1 if total else 0

    def _cmd_validate_repo(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        rc = self._delegate(lambda: validate_repo(repo.root))
        self._repo_validation_ok(repo)
        if rc == 0:
            self.write("Validation passed.")
        else:
            self.write(f"Validation failed (exit {rc}).")
        return rc

    def _cmd_commit(self, args: str) -> int:
        repo = self._require_repo()
        if repo is None:
            return 1
        message = args.strip()
        if not message:
            message = self.prompter.text("Commit message (type(scope): subject)")
        if not validate_message(message):
            self.write(f"Invalid commit message. Expected: {MESSAGE_FORMAT}")
            return 1

        rc = self._delegate(
            lambda: commit_repo(
                repo.root,
                message=message,
                prompt=lambda text: self.read(text),
                is_tty=lambda: True,
            )
        )
        if rc == 0:
            self.validation_cache.clear()
            self.write("Commit created.")
        return rc
