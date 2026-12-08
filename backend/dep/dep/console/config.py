"""DEP - local console configuration and repository registry.

The console keeps its configuration in a single local JSON file outside any
repository. Nothing in this file is committed or published: it holds only
registered repository names, absolute paths and optional remote URLs. It never
stores tokens, passwords or credentials.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

SCHEMA_VERSION = "1.0.0"

_REQUIRED_MARKERS = (Path(".dep") / "policies.yml", Path("detections"))


class ConfigError(Exception):
    """Raised when the configuration file cannot be parsed or is unsupported."""

    def __init__(self, path: Path, message: str) -> None:
        self.path = Path(path)
        self.message = message
        super().__init__(f"{self.path}: {message}")


class RegistryError(Exception):
    """Raised for user-facing registry errors (duplicate path, invalid repository)."""


@dataclass
class RepoEntry:
    """One registered detection repository."""

    name: str
    path: str
    remote: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "path": self.path}
        if self.remote:
            data["remote"] = self.remote
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "RepoEntry":
        if not isinstance(raw, dict):
            raise ValueError("each repository entry must be an object")
        name = raw.get("name")
        path = raw.get("path")
        remote = raw.get("remote")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("repository 'name' must be a non-empty string")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"repository '{name}' has an empty 'path'")
        if remote is not None and not isinstance(remote, str):
            raise ValueError(f"repository '{name}' has an invalid 'remote'")
        return cls(name=name, path=path, remote=remote or None)


@dataclass
class Config:
    """The full console configuration."""

    schema_version: str = SCHEMA_VERSION
    active_repo: str | None = None
    theme: str | None = None
    repos: list[RepoEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "active_repo": self.active_repo,
            "repos": [entry.to_dict() for entry in self.repos],
        }
        if self.theme is not None:
            data["theme"] = self.theme
        return data

    def find(self, name: str) -> RepoEntry | None:
        for entry in self.repos:
            if entry.name == name:
                return entry
        return None

    def active(self) -> RepoEntry | None:
        return self.find(self.active_repo) if self.active_repo else None


def config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the configuration file location.

    Order: ``DEP_CONFIG``, ``$XDG_CONFIG_HOME/dep/config.json``,
    ``%APPDATA%\\dep\\config.json`` on Windows, ``~/.config/dep/config.json``
    on other platforms.
    """
    env = environ if environ is not None else os.environ
    custom = env.get("DEP_CONFIG")
    if custom:
        return Path(custom).expanduser()

    if os.name == "nt":
        appdata = env.get("APPDATA")
        base = Path(appdata).expanduser() if appdata else Path.home() / "AppData" / "Roaming"
    else:
        xdg = env.get("XDG_CONFIG_HOME")
        base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "dep" / "config.json"


def is_valid_repository(path: Path) -> tuple[bool, str | None]:
    """Return ``(valid, reason)`` for a candidate detection repository."""
    path = Path(path)
    if not path.exists():
        return False, "path does not exist"
    if not path.is_dir():
        return False, "path is not a directory"
    for marker in _REQUIRED_MARKERS:
        if marker.name == "detections":
            if not (path / marker).is_dir():
                return False, "missing detections/"
        elif not (path / marker).is_file():
            return False, f"missing {marker.as_posix()}"
    return True, None


def load_config(path: Path) -> Config:
    """Load the configuration file.

    A missing file is not an error: it yields the default configuration. Invalid
    JSON, a malformed shape or an unsupported ``schema_version`` raise
    :class:`ConfigError` so the caller can refuse to run without overwriting it.
    """
    path = Path(path)
    if not path.exists():
        return Config()

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(path, f"cannot read configuration: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(path, "configuration must be a JSON object")

    version = raw.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ConfigError(path, f"unsupported schema_version: {version!r}")

    active = raw.get("active_repo")
    if active is not None and not isinstance(active, str):
        raise ConfigError(path, "'active_repo' must be a string or null")

    theme = raw.get("theme")
    if theme is not None and not isinstance(theme, str):
        raise ConfigError(path, "'theme' must be a string or null")

    repos_raw = raw.get("repos", [])
    if not isinstance(repos_raw, list):
        raise ConfigError(path, "'repos' must be a list")

    repos: list[RepoEntry] = []
    for item in repos_raw:
        try:
            repos.append(RepoEntry.from_dict(item))
        except ValueError as exc:
            raise ConfigError(path, str(exc)) from exc

    config = Config(schema_version=version, active_repo=active, theme=theme, repos=repos)
    if config.active_repo and config.find(config.active_repo) is None:
        raise ConfigError(path, f"active_repo '{config.active_repo}' is not registered")
    return config


def save_config(path: Path, config: Config) -> None:
    """Persist *config* atomically with mode ``0600``.

    The write goes to a temporary file in the same directory followed by
    ``os.replace``, so an interrupted write never leaves partial JSON.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(config.to_dict(), indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


class ConfigStore:
    """Load, mutate and persist the local console configuration."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else config_path()
        self.config = Config()

    def ensure(self) -> Config:
        """Load the configuration, creating the file on first start."""
        if not self.path.exists():
            self.config = Config()
            save_config(self.path, self.config)
            return self.config
        self.config = load_config(self.path)
        return self.config

    def reload(self) -> Config:
        self.config = load_config(self.path)
        return self.config

    def save(self) -> None:
        save_config(self.path, self.config)

    # ------------------------------------------------------------- registry ---

    def active(self) -> RepoEntry | None:
        return self.config.active()

    def entries(self) -> list[RepoEntry]:
        return list(self.config.repos)

    def find(self, name: str) -> RepoEntry | None:
        return self.config.find(name)

    def _unique_name(self, base: str) -> str:
        base = base.strip() or "repo"
        names = {entry.name for entry in self.config.repos}
        if base not in names:
            return base
        index = 2
        while f"{base}-{index}" in names:
            index += 1
        return f"{base}-{index}"

    def add_repo(self, path: Path | str, remote: str | None = None, name: str | None = None) -> RepoEntry:
        resolved = Path(path).expanduser().resolve()
        valid, reason = is_valid_repository(resolved)
        if not valid:
            raise RegistryError(f"Not a DEP repository ({reason}): {resolved}")

        for entry in self.config.repos:
            if Path(entry.path).expanduser().resolve() == resolved:
                raise RegistryError(
                    f"Repository already registered as '{entry.name}': {resolved}"
                )

        final_name = name.strip() if name and name.strip() else self._unique_name(resolved.name)
        if self.config.find(final_name) is not None:
            raise RegistryError(f"A repository named '{final_name}' is already registered")

        entry = RepoEntry(name=final_name, path=str(resolved), remote=remote or None)
        self.config.repos.append(entry)
        return entry

    def remove_repo(self, name: str) -> None:
        entry = self.config.find(name)
        if entry is None:
            raise RegistryError(f"No repository named '{name}'")
        self.config.repos.remove(entry)
        if self.config.active_repo == name:
            self.config.active_repo = None

    def select(self, name: str) -> RepoEntry:
        entry = self.config.find(name)
        if entry is None:
            raise RegistryError(f"No repository named '{name}'")
        self.config.active_repo = entry.name
        return entry

    def set_remote(self, name: str, remote: str | None) -> RepoEntry:
        entry = self.config.find(name)
        if entry is None:
            raise RegistryError(f"No repository named '{name}'")
        entry.remote = remote or None
        return entry
