# dep - Detection Engineering Platform CLI

Command-line tool to scaffold, validate, version and commit cybersecurity detections (detection-as-code) in a Git repository.

> The PostgreSQL loading and the read API are designed in `docs/` but are not part of this repository yet.

For a non-technical introduction to the project (what it is, how a detections repository is organized, usage examples), read the [root README](../../README.md). This document covers the technical details of the CLI.

## Requirements

- Python 3.10 or higher
- Git available in `PATH`
- Python dependencies installed by `pip install -e .`: `pyyaml`, `jsonschema` and `textual` (for the console UI)

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[test]"
pytest
```

## Commands

| Command | Description |
|---|---|
| `dep validate <path>...` | Validate one or more `detection.yml` files (or directories) against the JSON Schema. Structure only. |
| `dep validate-repo <path>` | Validate a whole detections repository: schema, taxonomies, policies, referenced files, duplicate IDs and the environments configuration. |
| `dep init-repo <path>` | Create the structure of a new detections repository (must target an empty or non-existing directory). |
| `dep new-detection <name> [--platform <id>]... [--repo <path>]` | Scaffold a new detection with the next `DET-NNNN` id, its folders and a standard `detection.yml` template. |
| `dep commit [options]` | Validate the repository, warn if a detection changed without bumping its `version`, and create a Conventional Commits commit. |
| `dep console` | Start the interactive console: a full-screen TUI with input/output panels, a status sidebar, slash autocomplete and per-detection step gating (`--line` for a plain REPL). |

Exit codes: `0` success, `1` validation or workflow failure, `2` usage or repository error (for example, not a detections repository).

### `dep new-detection`

```
dep new-detection <name> [--platform <id>]... [--repo <path>]
```

| Option | Description |
|---|---|
| `<name>` | Detection name (at least 3 characters). Used as typed in `detection.yml`. The folder is `detections/DET-<NEXTID>-<slug>`, where the slug is the name in lowercase with whitespace replaced by `-` (other unsafe characters are dropped). |
| `--platform <id>` | Platform of the implementation, taken from `taxonomy/platforms.yml`. Repeatable. Default: `sentinel`. The rule file is `implementations/<id>/rule.<ext>` (`kql`, `aql`, `spl`, `lucene`, `fql`). |
| `--repo <path>` | Repository root (default: searched upward from the current directory). |

The next id is the highest `DET-NNNN` found in folder names and in `detection.yml` files, plus one. The command never overwrites files, does not stage or commit, and a fresh detection passes `dep validate-repo` in a repository created by `init-repo`. Exit codes: `0` success, `1` invalid name, unknown platform or existing target, `2` not a detections repository.

Generated structure (default platform):

```
detections/DET-0001-kerberos-brute-force/
  detection.yml                       standard template with TODO markers
  implementations/sentinel/rule.kql   placeholder query
  documentation/overview.md           placeholder document
```

The generated `detection.yml` follows the standard used by existing detections: required fields plus `confidence`, `intent` (hypothesis, attack surface, scope), `mitre`, `layers`, `data_sources` with `log_sources`, `implementations` (schedule, entity mappings, suppression, threshold, notes), `source` and `governance.owner`. Optional blocks (`enrichment_assets`, `tests`, `threat`, `exceptions`, `relationships`, `sigma`) appear commented. `mitre` uses the placeholders `TA0000` / `T0000`: replace them.

Examples:

```bash
dep new-detection "Kerberos Brute Force"                                  # sentinel (default)
dep new-detection "Kerberos Brute Force" --platform qradar                # qradar only
dep new-detection "Kerberos Brute Force" --platform sentinel --platform qradar
dep new-detection "Kerberos Brute Force" --repo /path/to/detections-repo
```

### `dep commit`

```
dep commit [--repo <path>] [-m "<type(scope): subject>"] [--yes] [--dry-run] [--allow-protected]
```

| Option | Description |
|---|---|
| `--repo <path>` | Root of the detections repository. By default it is searched upward from the current directory (markers: `.dep/policies.yml` and `detections/`). The root must be the top level of its Git work tree. |
| `-m`, `--message` | Commit message as `type(scope): subject`. If omitted, it is asked interactively. It is validated before anything else. |
| `--yes` | Accept the unchanged-version warning without asking (needed when stdin is not a terminal). |
| `--dry-run` | Show the plan (branch, change summary, validation, message) without staging or committing. |
| `--allow-protected` | Allow committing on a protected branch. |

Allowed commit types: `feat`, `fix`, `tune`, `docs`, `test`, `valid`, `find`, `deprecate`, `chore`, `breaking`. The scope is optional and cannot be empty or contain spaces.

Workflow, in order:

1. Validate the message format (when given with `-m`).
2. Resolve the repository root and the current branch, and apply the branch policy.
3. Read and classify the changes (material, detection-support, config, other).
4. Run `validate-repo` when anything under `detections/`, `taxonomy/` or `.dep/` changed. On errors, abort without staging.
5. For detections with material changes (`detection.yml`, `implementations/`, `logic/`), compare `version` with `HEAD`. If unchanged (or lower), warn and ask for confirmation once.
6. Stage everything (`git add -A`) and create the commit. The commit hash is printed.

`dep commit` never pushes, never creates tags, never bumps versions and never bypasses Git hooks. If a hook rejects the commit, the changes stay staged.

Examples:

```bash
cd /path/to/your-detections-repo
dep commit --dry-run -m "tune(DET-0001): exclude loopback NOUSER"   # only show the plan
dep commit                                                          # ask for the message
dep commit -m "feat(DET-0004): add new detection" --yes             # non-interactive
```

### `dep console`

```
dep console [--line]
```

A full-screen interactive session over the commands above, built with [Textual](https://textual.textualize.io/). The layout separates an **input panel** (with slash command autocomplete, up/down to navigate and `Enter` or `Tab` to accept without running) from a **scrollable output panel**, and adds a **sidebar** with the repository, branch, environment, upstream divergence, pending files and the current detection flow. The sidebar refreshes from the same derived state the command gates use, so changes made in another terminal become visible.

`dep console --line` runs the same session as a plain line-based REPL for minimal terminals. Both front-ends refuse to start when standard input is not a terminal (exit code `2`), and neither reads from a redirected stream. The existing subcommands keep their behavior and remain usable directly; the console delegates to the same handlers instead of reimplementing them. The session engine runs in a worker thread and the guided prompts are answered from the input panel, so gates, flows and delegation are identical in both front-ends.

The console never edits detection files, stages changes or commits on its own.

| Command | Description |
|---|---|
| `/help` | List every command with its usage and a one-line description. |
| `/theme [name]` | List the available palettes with the active one marked, or switch immediately. The selection is stored in `theme`; an unknown name is rejected without changes. |
| `/repo [name]` | List registered repositories and select the active one (numbered prompt without an argument). |
| `/init-repo` | Ask for a path and an optional remote URL, run `init-repo`, run `git init` when needed, leave the repository on the development branch declared in `.dep/environments.yml`, set `origin` only when a URL is given, and register the entry. A non-empty target aborts without writing anything. |
| `/config-remote-repo [url]` | Set or replace `origin` of the active repository. Asks for confirmation before replacing, rejects empty values or values with whitespace, and rolls back `origin` if the configuration write fails. Requires an active repository. |
| `/status` | Repository path, branch, environment, upstream, commits ahead/behind, pending file counts, in-progress operation and the detection flow. Without an upstream, divergence is reported as unknown. Requires an active repository. |
| `/fetch` | `git fetch --prune` with `GIT_TERMINAL_PROMPT=0`, so a missing credential fails fast. A failure is reported and the session stays open. Requires an active repository. |
| `/view-branch` | Local branches first, then remote branches, each with the environment declared for it or `unmapped`; the current branch is marked. Requires an active repository. |
| `/switch-branch [name]` | Switch branch. Refused with a dirty tree or an in-progress merge, rebase, cherry-pick or revert. A remote-only name creates a local tracking branch. Requires an active repository. |
| `/create-feature <DET-ID>` | Create `feature/<DET-ID>-<slug>` from the development branch and switch to it, where the slug comes from the detection name. Requires an active repository, a clean tree and the development environment. |
| `/new-detection` | Ask for the name and the platforms, run the existing scaffold and start a flow for the created detection. Blocked on a protected branch. |
| `/validate [path]` | Schema validation of `detection.yml` files, defaulting to the active repository. Requires an active repository. |
| `/validate-repo` | Repository validation through the existing handler, showing its output and exit status. Requires an active repository. |
| `/commit` | Commit through the existing handler, after the validation and protected-branch gates. |
| `/exit` | Leave the console with status zero. End-of-file does the same; an interrupt cancels the current input and keeps the session open. |

Unknown commands are rejected with the closest command as a suggestion and a pointer to `/help`; nothing runs.

**Palettes.** `graphite` (black and dark gray), `midnight` (navy with pastel blue and lavender), `rose` (plum with pastel pink and peach) and `mint` (green-gray with pastel mint and aqua) share the same borderless layout. Switching updates the header, footer, transcript, sidebar, input, autocomplete, scrollbars, cursor and selection without restarting, losing the transcript or resetting on later commands. The sidebar fills the available height and the input uses three rows with vertical padding, a slightly lighter surface than the sidebar and a one-cell margin on every side. The output has a three-percent foreground tint, subtler than the input's five-percent tint, so it remains the darkest region. Its scrollbar is one cell wide with a dark translucent primary tone, and the header has no leading icon. `/theme` lists and accepts the four curated palettes and every theme built into Textual; Textual's own `Ctrl+P` command palette offers the same full list under "Theme", and a pick made there is persisted the same way, so either entry point remembers the selection for the next `dep console`. Line mode can list and store the preference but does not color its output.

**Step gating.** Each command declares preconditions, evaluated before its handler runs: `repo_active`, `tree_clean`, `environment_is_dev`, `validation_passed` and `branch_not_protected`. A blocked command prints the reason and the command that unblocks it; there is no bypass. `/commit` still relies on the existing protected-branch refusal of `dep commit` as a second layer.

**Per-detection flow.** One flow per detection id, with four steps derived from repository state: the detection exists, repository validation passes, the changes are committed, and the commit is contained in the development branch. Each step is `done`, `current` or `blocked` with a reason. Validation results are cached only after an explicit run and are invalidated when the tree fingerprint changes (a file change or a new commit). Progress is never persisted, because a derived step that outlived the repository state would lie about it.

**Local configuration.** The registry lives in a single JSON file outside any repository:

1. `DEP_CONFIG`, when set.
2. `$XDG_CONFIG_HOME/dep/config.json`, when `XDG_CONFIG_HOME` is set.
3. `~/.config/dep/config.json` on Unix, `%APPDATA%\dep\config.json` on Windows.

```json
{
  "schema_version": "1.0.0",
  "active_repo": "work",
  "theme": "midnight",
  "repos": [
    { "name": "work", "path": "/abs/path/to/work", "remote": "git@example.com:org/rules.git" },
    { "name": "lab", "path": "/abs/path/to/lab" }
  ]
}
```

The file is created on the first run, written atomically through a temporary file plus `os.replace` with mode `0600`, and never contains credentials. An entry is rejected when its path is duplicated or is not a DEP repository (`.dep/policies.yml` and `detections/` are required). The optional `theme` string selects the palette; when it is absent or names an unavailable palette, the console uses `graphite`. Invalid JSON, an unsupported `schema_version` or a non-string `theme` stops the console without overwriting the file. Nothing in it is committed or published.

## Environments by branch

The environment of a change is determined by the branch it lives on, not by the content of `detection.yml`. `.dep/environments.yml` maps branches to the environments defined in `taxonomy/environments.yml`:

```yaml
schema_version: "1.0.0"
branches:
  develop: dev
  main: prod
```

- One implementation per platform: `implementations/<platform>/rule.<ext>`.
- A branch whose environment has `requires_approval: true` is protected: `dep commit` refuses to commit on it. Work on a branch (`feature/...`), open a PR into `develop` and promote with a `develop -> main` PR. It can be forced with `--allow-protected`; the first commit of a repository is exempt.
- Real protection must also be configured on the Git host.

## Validation error codes

| Code | Meaning |
|---|---|
| `DEP-SCH-001` | The `detection.yml` does not comply with the JSON Schema |
| `DEP-FIL-004` | A referenced file does not exist |
| `DEP-DUP-012` | Duplicate detection ID in the repository |
| `DEP-TAX-013` to `DEP-TAX-019` | A value is not in its taxonomy (severity, layer, data source, platform, behavior, owner team) |
| `DEP-ENV-002` | A branch maps to an environment missing from `taxonomy/environments.yml` |
| `DEP-ENV-003` | Two branches map to the same environment |
| `DEP-ENV-004` | A legacy `implementations[].environment` field is present |
| `DEP-CFG-020` | A required configuration file is missing or malformed |

`DEP-TAX-017` is retired.
