"""Tests for the console configuration file and repository registry."""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from dep.console import config as config_module
from dep.console.palettes import resolve
from dep.console.config import (
    ConfigError,
    ConfigStore,
    RegistryError,
    RepoEntry,
    config_path,
    is_valid_repository,
    load_config,
    save_config,
)

FIXTURE = Path(__file__).parent / "fixtures" / "repos" / "valid"


# ---------------------------------------------------------------- helpers ---

def valid_repo(tmp_path: Path, name: str = "work") -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURE, root)
    return root


def store_at(tmp_path: Path) -> ConfigStore:
    return ConfigStore(tmp_path / "dep" / "config.json")


# ------------------------------------------------------------- path rules ---

def test_config_path_from_dep_config(tmp_path: Path):
    custom = tmp_path / "custom.json"
    assert config_path({"DEP_CONFIG": str(custom)}) == custom


def test_config_path_from_xdg(tmp_path: Path):
    result = config_path({"XDG_CONFIG_HOME": str(tmp_path)})
    assert result == tmp_path / "dep" / "config.json"


def test_config_path_default(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DEP_CONFIG", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert config_path() == tmp_path / ".config" / "dep" / "config.json"


# ------------------------------------------------------- first run and IO ---

def test_missing_file_loads_default(tmp_path: Path):
    config = load_config(tmp_path / "missing.json")
    assert config.schema_version == config_module.SCHEMA_VERSION
    assert config.repos == []
    assert config.active_repo is None


def test_first_run_creates_file(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    assert store.path.is_file()
    raw = json.loads(store.path.read_text())
    assert raw["schema_version"] == config_module.SCHEMA_VERSION
    assert raw["repos"] == []
    assert raw["active_repo"] is None
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600


def test_first_run_creates_parent_directories(tmp_path: Path):
    store = ConfigStore(tmp_path / "nested" / "dep" / "config.json")
    store.ensure()
    assert store.path.is_file()


def test_existing_file_is_not_rewritten(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    store.config.repos.append(RepoEntry(name="work", path=str(valid_repo(tmp_path))))
    store.save()
    before = store.path.read_text()
    store.ensure()
    assert store.path.read_text() == before


def test_invalid_json_is_refused_and_preserved(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("{ not json")
    with pytest.raises(ConfigError) as exc:
        store.ensure()
    assert str(store.path) in str(exc.value)
    assert store.path.read_text() == "{ not json"


def test_unsupported_schema_version_is_refused(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({"schema_version": "9.9.9", "repos": []}))
    with pytest.raises(ConfigError) as exc:
        store.ensure()
    assert "unsupported schema_version" in str(exc.value)
    assert json.loads(store.path.read_text())["schema_version"] == "9.9.9"


def test_active_repo_must_be_registered(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(
        json.dumps({"schema_version": "1.0.0", "active_repo": "ghost", "repos": []})
    )
    with pytest.raises(ConfigError):
        store.ensure()


def test_malformed_entry_is_refused(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(
        json.dumps({"schema_version": "1.0.0", "repos": [{"path": "/x"}]})
    )
    with pytest.raises(ConfigError):
        store.ensure()


def test_interrupted_write_keeps_previous_file(tmp_path: Path, monkeypatch):
    store = store_at(tmp_path)
    store.ensure()
    store.config.repos.append(RepoEntry(name="work", path="/tmp/work"))
    store.save()
    previous = store.path.read_text()

    def failing_replace(src, dst):
        raise OSError("simulated interruption")

    monkeypatch.setattr(os, "replace", failing_replace)
    store.config.active_repo = "work"
    with pytest.raises(OSError):
        store.save()
    assert store.path.read_text() == previous
    # No temporary file is left behind.
    leftovers = list(store.path.parent.glob(".config-*"))
    assert leftovers == []


# ------------------------------------------------------------- validation ---

def test_is_valid_repository_checks_markers(tmp_path: Path):
    valid, reason = is_valid_repository(valid_repo(tmp_path))
    assert valid and reason is None


def test_is_valid_repository_rejects_missing_path(tmp_path: Path):
    valid, reason = is_valid_repository(tmp_path / "nope")
    assert not valid and reason == "path does not exist"


def test_is_valid_repository_rejects_file(tmp_path: Path):
    target = tmp_path / "file.txt"
    target.write_text("x")
    valid, reason = is_valid_repository(target)
    assert not valid and reason == "path is not a directory"


def test_is_valid_repository_rejects_missing_policies(tmp_path: Path):
    root = valid_repo(tmp_path)
    (root / ".dep" / "policies.yml").unlink()
    valid, reason = is_valid_repository(root)
    assert not valid and "policies.yml" in reason


def test_is_valid_repository_rejects_missing_detections(tmp_path: Path):
    root = valid_repo(tmp_path)
    shutil.rmtree(root / "detections")
    valid, reason = is_valid_repository(root)
    assert not valid and "detections/" in reason


# --------------------------------------------------------------- registry ---

def test_register_repository_with_remote(tmp_path: Path):
    root = valid_repo(tmp_path)
    store = store_at(tmp_path)
    store.ensure()
    entry = store.add_repo(root, remote="git@example.com:org/rules.git")
    assert entry.name == "work"
    assert entry.path == str(root.resolve())
    store.select(entry.name)
    store.save()

    reloaded = ConfigStore(store.path)
    reloaded.ensure()
    assert reloaded.active().remote == "git@example.com:org/rules.git"
    assert reloaded.active().path == str(root.resolve())


def test_register_repository_without_remote_omits_field(tmp_path: Path):
    root = valid_repo(tmp_path)
    store = store_at(tmp_path)
    store.ensure()
    entry = store.add_repo(root)
    assert entry.remote is None
    store.save()
    raw = json.loads(store.path.read_text())
    assert "remote" not in raw["repos"][0]


def test_duplicate_path_is_rejected(tmp_path: Path):
    root = valid_repo(tmp_path)
    store = store_at(tmp_path)
    store.ensure()
    store.add_repo(root)
    before = len(store.config.repos)
    with pytest.raises(RegistryError) as exc:
        store.add_repo(root)
    assert "already registered" in str(exc.value)
    assert len(store.config.repos) == before


def test_invalid_repository_is_rejected(tmp_path: Path):
    root = tmp_path / "not-a-repo"
    root.mkdir()
    store = store_at(tmp_path)
    store.ensure()
    with pytest.raises(RegistryError) as exc:
        store.add_repo(root)
    assert "Not a DEP repository" in str(exc.value)
    assert store.config.repos == []


def test_unique_names_for_same_basename(tmp_path: Path):
    first = valid_repo(tmp_path, "work")
    second_parent = tmp_path / "other"
    second = second_parent / "work"
    second_parent.mkdir()
    shutil.copytree(FIXTURE, second)
    store = store_at(tmp_path)
    store.ensure()
    one = store.add_repo(first)
    two = store.add_repo(second)
    assert one.name == "work"
    assert two.name == "work-2"


def test_remove_repository_clears_active(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    entry = store.add_repo(valid_repo(tmp_path))
    store.select(entry.name)
    store.remove_repo(entry.name)
    assert store.config.repos == []
    assert store.config.active_repo is None


def test_select_unknown_repository(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    with pytest.raises(RegistryError):
        store.select("ghost")


def test_set_remote_updates_entry(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    entry = store.add_repo(valid_repo(tmp_path))
    store.set_remote(entry.name, "https://example.com/rules.git")
    assert entry.remote == "https://example.com/rules.git"


def test_save_config_atomic_shape(tmp_path: Path):
    path = tmp_path / "config.json"
    config = load_config(path)
    save_config(path, config)
    assert json.loads(path.read_text())["schema_version"] == "1.0.0"


def test_theme_preference_round_trip(tmp_path: Path):
    store = store_at(tmp_path)
    store.ensure()
    assert store.config.theme is None
    assert "theme" not in json.loads(store.path.read_text())

    store.config.theme = "midnight"
    store.save()
    raw = json.loads(store.path.read_text())
    assert raw["theme"] == "midnight"
    assert raw["schema_version"] == "1.0.0"
    store.ensure()
    assert store.config.theme == "midnight"


def test_unknown_theme_falls_back_without_rewriting(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({"schema_version": "1.0.0", "theme": "gone", "repos": []}))
    before = store.path.read_text()
    store.ensure()
    assert store.config.theme == "gone"
    assert resolve(store.config.theme).name == "graphite"
    assert store.path.read_text() == before


def test_malformed_theme_is_refused(tmp_path: Path):
    store = store_at(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({"schema_version": "1.0.0", "theme": 42, "repos": []}))
    with pytest.raises(ConfigError) as exc:
        store.ensure()
    assert "'theme' must be a string or null" in str(exc.value)
    assert json.loads(store.path.read_text())["theme"] == 42
