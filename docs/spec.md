# bkp-cli Specification

## 1. Overview

`bkp-cli` is a Python CLI tool that mirrors the contents of a **source** directory into a **target** directory, recursively. It is strictly one-directional: source is read-only (never written to or deleted from), and all mutations happen on target.

The tool runs as an interactive loop (`py bkp.py -i`) exposing commands: `config list`, `config set`, `config clear`, `prepare`, `list`, `commit`, `copy`, `quit`. It also supports two single-command launch flags that run one command and exit without entering the loop — see §6.1. These still block on the same prompts/GUI the equivalent in-loop command would (§6.1), so they are not suitable for fully unattended/scheduled use.

## 2. Goals / Non-Goals

**Goals**
- Make target's directory tree an exact structural mirror of source (same files/folders at the same relative paths).
- Never read-write-hazard source: source is only ever stat'd and read, never written or deleted.
- Keep comparison fast (metadata-based, not full content hashing) while keeping false positives (treating a changed file as unchanged) effectively impossible in normal use.
- Clean separation between pure logic (CLI parsing, plan generation) and filesystem side effects (IO module), so the former can be unit tested without touching a real filesystem.

**Non-Goals (v1)**
- Two-way sync / conflict resolution.
- Byte-for-byte content verification.
- Resuming a partially-executed `commit`.
- True rename/move detection for folders (treated as delete + re-copy — see §12).
- Symlink support.
- A working Linux mirror backend for `copy` (see §6.8 / §3.2): the `CopyBackend` interface exists, but only the Windows (`robocopy`) implementation is functional; the non-Windows implementation is a stub that raises `NotImplementedError`.

## 3. Architecture

```mermaid
flowchart LR
    User -->|raw string| Main[bkp.py main loop]
    Main -->|parse_command| CLI[CLI Module]
    CLI -->|Command| Main
    Main -->|read settings| Settings[Settings Module]
    Settings -->|Settings| Main
    Main -->|scan source/target| IO[File IO Module]
    IO -->|Manifest x2| Main
    Main -->|source + target manifest| Plan[Plan Module]
    Plan -->|Plan ops| Main
    Main -->|execute each op| IO
    Main -->|open| GUI[Tkinter Settings GUI]
    GUI -->|write| Settings
    Main -->|mirror source/target| CopyBackend[Copy Backend Module]
```

`bkp.py` is the orchestrator: it owns the loop (`input(">> ")`), holds in-memory state (`settings`, `last_plan`), and wires the other modules together. The modules themselves do not call each other directly except where noted.

The `copy` command (§6.8) is a separate path through the orchestrator: it calls the Copy Backend Module directly and never touches the Manifest/Plan modules — scanning, diffing, and copying are all delegated to an external platform tool in one step.

### 3.1 Modules

Aside from the `bkp.py` entry point, every module lives under the `modules/` package folder (see §13).

| Module | File | Responsibility | Side effects? |
|---|---|---|---|
| CLI Module | `modules/cli.py` | Parse a raw input string into a `Command` object | None (pure) |
| Plan Module | `modules/plan.py` | Compare a source `Manifest` and target `Manifest`, produce a `Plan` | None (pure) |
| File IO Module | `modules/file_io.py` | Scan a directory into a `Manifest`; execute a single `Operation` against the filesystem | Yes (all filesystem reads/writes live here) |
| Settings Module | `modules/settings.py` | Load/save `settings.json`, validate it (including whitelist check) | Yes (file read/write) |
| GUI | `modules/gui.py` | Tkinter window for editing settings | Yes (invokes OS folder picker, calls Settings Module on Save) |
| Copy Backend Module | `modules/copy_backend.py` | Mirror source into target by delegating to an external, platform-specific tool (`robocopy` on Windows) | Yes (spawns a subprocess) |
| Entry point | `bkp.py` | Main loop, dispatch, orchestration, console output | Yes (print/input, calls other modules) |

This split means `cli.py` and `plan.py` have no filesystem dependency at all and can be fully unit tested with in-memory strings/dicts. `file_io.py` is kept intentionally thin (mostly direct `pathlib`/`shutil`/`os` calls) and is not a priority for unit testing per your request.

## 4. Data Structures

### 4.1 `Command` (CLI Module output)

```python
@dataclass
class Command:
    name: str                 # one of: "config_list", "config_set", "prepare", "commit", "quit", "unknown"
    raw_input: str            # original string, useful for error messages
```

`parse_command(raw: str) -> Command` trims/lowercases the input, matches it against the known command strings (`config list`, `config set`, `prepare`, `commit`, `quit`), and returns `Command(name="unknown", raw_input=raw)` for anything else. Reading the input itself happens in `bkp.py` via `input(">> ")`; this function only ever receives a plain `str`.

### 4.2 `Manifest` (File IO Module output)

A manifest is a flat mapping from **relative path** (posix-style, `/`-separated, relative to the scanned root) to an entry describing that path. The root itself is not an entry.

```python
@dataclass
class ManifestEntry:
    path: str          # relative, posix-style, e.g. "docs/readme.txt"
    entry_type: str    # "file" | "dir"
    size: int | None   # bytes; None for dirs
    mtime: float | None  # epoch seconds (os.stat().st_mtime); None for dirs

Manifest = dict[str, ManifestEntry]   # key == entry.path
```

`build_manifest(root_path: str) -> Manifest` walks the tree and produces this structure. Path comparison is **case-sensitive** on all platforms (see §12.3).

### 4.3 `Operation` / `Plan` (Plan Module output)

```python
class OperationType(Enum):
    WRITE_FILE = "write-file"
    DELETE_FILE = "delete-file"
    WRITE_FOLDER = "write-folder"
    DELETE_FOLDER = "delete-folder"

@dataclass
class Operation:
    op_type: OperationType
    relative_path: str   # path the operation applies to, relative to source/target root

Plan = list[Operation]
```

`WRITE_FOLDER` / `DELETE_FOLDER` apply to an entire subtree in one step (copy/delete the whole folder recursively) rather than being expanded into per-file operations — see §9 for why.

`generate_plan(source_manifest: Manifest, target_manifest: Manifest, comparator: FileComparator) -> Plan`

### 4.5 `CopyResult` (Copy Backend Module output)

```python
@dataclass
class CopyResult:
    success: bool                # True if the external tool's exit code indicates no failure
    return_code: int             # raw process exit code (-1 if the tool could not be launched)
    summary: str                 # the tool's final summary output only, suitable for printing as-is
    error_output: str = ""       # the tool's stderr output, if any (e.g. permission errors)
    warning: str | None = None   # a fixed advisory message, if applicable (e.g. unresolved type mismatches)

class CopyBackend(Protocol):
    def mirror(self, source: str, target: str) -> CopyResult: ...
```

`get_backend() -> CopyBackend` dispatches on platform: a `RobocopyBackend` on Windows, and a stub backend elsewhere whose `mirror()` raises `NotImplementedError` (no Linux implementation yet — see §2 Non-Goals).

`summary`, `error_output`, and `warning` are kept as separate fields (rather than one combined string) so the orchestrator can print/color each appropriately (e.g. `error_output`/`warning` in a distinct color from the plain `summary`) instead of parsing a combined blob back apart.

Robocopy exit code bit `4` indicates at least one path had a file/directory type mismatch between source and target (e.g. a file in source where target has a same-named directory, or vice versa); robocopy leaves such paths untouched rather than resolving them. Codes 0-7 (including those with bit `4` set, e.g. 4, 5, 6, 7) are still reported as `success=True`, but when bit `4` is set, `RobocopyBackend.mirror()` sets `warning` to a fixed message so the user is told to resolve the conflicting path(s) manually before the next `copy` run.

Robocopy always logs a `*EXTRA File`/`*EXTRA Dir` line for every path purged under `/MIR`, even with `/NFL /NDL /NJH /NP` set — there is no flag that suppresses just that line (the only directly related flag, `/XX`, disables purging extra files entirely, which would defeat `/MIR`'s mirroring behavior). Since robocopy's final summary table is always preceded by a line of dashes, `RobocopyBackend.mirror()` locates that separator in stdout and keeps only it and everything after it as `summary`, discarding any `*EXTRA File`/`*EXTRA Dir` (or other) lines that precede it. If the expected separator isn't found (e.g. a future robocopy version changes its output format), the full stdout is used as a fallback rather than silently dropping it.

### 4.4 `Settings`

```python
@dataclass
class Settings:
    source: str          # absolute path
    target: str          # absolute path
    whitelist: list[str] # absolute paths
```

Persisted as `settings.json`:

```json
{
  "source": "C:\\Users\\me\\data",
  "target": "D:\\backups\\data",
  "whitelist": ["D:\\backups"]
}
```

## 5. Settings Module Details

- `load_settings(path="settings.json") -> Settings`: if the file doesn't exist, create it with defaults (`source=""`, `target=""`, `whitelist=[]`) and return that. If it exists but is malformed JSON or missing keys, print an error and fall back to the same empty defaults (do not crash the CLI loop). The default path is resolved relative to `bkp.py` at the project root (i.e. `settings.json` stays a root-level file even though `settings.py` itself lives in `modules/`).
- `save_settings(settings, path="settings.json")`: writes formatted JSON, called only from the `config set` GUI's Save action.
- `is_target_valid(settings) -> bool`: true only if `target` is non-empty, absolute, and is equal to or a descendant of at least one path in `whitelist`. Use `pathlib.Path` containment (e.g. compare via `Path.resolve()` + `os.path.commonpath`, **not** a naive `str.startswith`, since `str.startswith` would wrongly accept `D:\backups-old` as being inside whitelisted `D:\backups`).
- Whitelist checking applies **only** to `target`, per your spec — `source` is not checked against the whitelist.
- `bkp.py` calls `is_target_valid` after every load (startup and after `config set`). If invalid, `prepare` and `commit` must refuse to run and tell the user to fix it via `config set`.

## 6. CLI Commands

### 6.1 Launch modes & startup sequence

`bkp.py` accepts an optional, mutually exclusive launch flag parsed via `argparse`:

| Invocation | Behavior |
|---|---|
| `py bkp.py -i` | Enters the interactive loop (banner + commands below) — the full behavior described in this section. |
| `py bkp.py -s` | Runs the `config set` behavior once (§6.3, opens the settings GUI) and exits — equivalent to typing `config set` at the prompt, without entering the loop. Exits `0` once the GUI closes. |
| `py bkp.py` (no flags) | Runs the `copy` behavior once (§6.8) and exits — equivalent to typing `copy` at the prompt, without entering the loop. Exits `0` on success or user cancellation, `1` if validation fails or the backend reports failure. |

`-i` and `-s` cannot be combined; passing both, or any unrecognized flag, causes `argparse` to print a usage error to stderr and exit with code `2`.

The `-s` and no-flags (default `copy`) modes do **not** print the startup banner below — only the normal console output of the single command they invoke is shown, since the command list/prompt loop is never entered. They are still interactive, however: `-s` blocks on the settings GUI (§6.3/§7) and no-flags blocks on the `copy` command's `[y/N]` confirmation prompt (§6.8) exactly as it would if typed at the `>>` prompt. Neither flag is intended to enable unattended/scripted invocation (e.g. from a scheduled task with no attached stdin) — skipping confirmation would require a separate explicit flag (e.g. a future `-y`/`--yes`), which is out of scope for this change.

When `-i` is passed, the interactive loop starts with a banner listing the available commands and the current source and target values.

### 6.2 `config list`

Prints `source`, `target` (flagging if invalid per §5), and `whitelist` (one path per line, or `(empty)`).

### 6.3 `config set`

Opens the Tkinter GUI (§7), blocking the CLI loop until the window closes. On Save: settings are written to `settings.json`, then immediately reloaded from disk into memory (per your requirement), validity is re-checked, and **any existing plan is discarded** (see §6.5). On Cancel: nothing changes.

This same behavior is triggered by `py bkp.py -s` (§6.1) without entering the CLI loop at all; the process exits as soon as the GUI closes. It is still interactive/blocking in the same way (the GUI must be closed by the user) — only the loop/banner is skipped.

### 6.4 `prepare`

1. Reload settings validity check: if `target` invalid or either `source`/`target` empty/missing on disk, print an error and do nothing.
2. Build `Manifest` for `source` and `target` via File IO Module.
3. Call `generate_plan`.
4. If the plan is empty, print `source and target already match - nothing to do` and clear any stored plan.
5. Otherwise, print a human-readable summary (counts per operation type, optionally the full list) and store the plan in memory as "the current plan".

### 6.5 `commit`

1. If no current plan exists (never prepared, or invalidated by a later `prepare`/`config set`), print `no plan to commit - run 'prepare' first` and do nothing.
2. Otherwise print a summary of the stored plan and ask for confirmation (`commit N operations? [y/N]`).
3. On confirmation, execute operations **in the order they appear in the plan** (deletes before writes — see §9.3), calling `file_io.execute_operation` for each.
4. **Abort on first failure**: stop at the first operation that fails, report which operation failed and why, and report how many of the N operations completed successfully before the failure. The plan is cleared afterward either way (success or partial failure) — the user must run `prepare` again to get a fresh plan reflecting the now-changed target state.
5. On full success, print a completion summary and clear the stored plan.

### 6.6 `quit`

Exits the loop/process. No confirmation needed (nothing destructive about quitting).

### 6.7 Unknown input

Print `unknown command: <input>` and re-prompt.

### 6.8 `copy`

An alternative to the `prepare`/`commit` pair that mirrors source into target in one step by delegating the scan, diff, and copy entirely to an external platform tool (`robocopy` on Windows), instead of using the Manifest/Plan modules.

1. Run the same source/target validation as `prepare` step 1 (§6.4) — empty/missing source or target, invalid/non-whitelisted target, source not a directory, or source/target overlap (§12.4). If invalid, print the error (same messages as `prepare`) and do nothing else — no confirmation prompt is shown.
2. Otherwise, print the current `source` and `target` and ask for confirmation. On anything other than `y`, print `copy cancelled` and leave any currently stored plan untouched.
3. On confirmation, obtain a backend via `copy_backend.get_backend()` (§4.5) and call `backend.mirror(source, target)`. The backend runs the mirror in full-mirror mode (e.g. `robocopy`'s `/MIR` flag on Windows), meaning files/folders present in target but not in source are deleted, matching the project's overall mirror goal (§2).
4. Only the external tool's final summary table is printed to the console — per-file/per-directory output is suppressed at the source (e.g. via robocopy's `/NFL /NDL /NJH /NP` flags), not filtered after the fact.
5. Report success or failure based on the tool's exit code (for `robocopy`, codes 0-7 indicate success, 8+ indicates failure).
6. Whether the copy succeeds or fails, any currently stored plan is cleared afterward, since target's state has changed outside of the Plan Module and a stale plan could no longer be trusted — the user must run `prepare` again for a fresh plan. (The plan is **not** cleared if the user cancels at step 2, since nothing happened.)
7. If no backend is available for the current platform (`copy_backend.get_backend()` returns a backend whose `mirror()` raises `NotImplementedError`), report the error and leave any stored plan untouched, since nothing was attempted.

This same behavior is triggered by running `py bkp.py` with no flags (§6.1) without entering the CLI loop at all; the process exits `0` on success or cancellation (steps 2/5-6), or `1` if validation fails (step 1) or the backend reports failure/is unavailable (steps 5/7). It is still interactive/blocking in the same way (step 2's `[y/N]` prompt via `input()`) — only the loop/banner is skipped, so this mode will hang indefinitely if run without an attached stdin (e.g. unattended/scheduled).

## 7. `config set` GUI (Tkinter)

Single modal window, laid out top-to-bottom:

1. **Source row**: read-only label/entry showing current `source`; a "Browse…" button opening `tkinter.filedialog.askdirectory()` which updates the displayed (in-memory, unsaved) value.
2. **Target row**: same as above for `target`.
3. **Whitelist section**: a scrollable list of current whitelist paths, each row with a "Remove" button that removes that entry from the in-memory (unsaved) list; below the list, an "Add…" button opening `askdirectory()` that appends the chosen path to the in-memory list (de-duplicated).
4. **Save** button: writes the in-memory `source`/`target`/`whitelist` values to `settings.json` and closes the window.
5. **Cancel** button: closes the window, discarding all in-memory edits; `settings.json` is untouched.

All edits are held in local widget/window state until Save is pressed — nothing touches `settings.json` until then, satisfying the "Cancel writes nothing" requirement.

## 8. File Comparison Strategy

### 8.1 Your proposed criterion, and the recommendation you accepted

Pure mtime-equality has a narrow but real false-positive risk: filesystem timestamp granularity (e.g. FAT32's 2-second resolution) or an intervening touch/restore could make a changed file's mtime coincidentally equal to the old target copy's mtime. Per your decision, the default comparator checks **both mtime and size** — a changed file very rarely has byte-identical size to its predecessor, so this closes almost all of that gap while remaining a pure metadata check (no file content is ever read during comparison).

A file is considered "same" only if `size` and `mtime` are both equal between source and target entries; any difference in either triggers a `write-file`.

### 8.2 Pluggable comparator interface

```python
class FileComparator(Protocol):
    def are_equal(self, source_entry: ManifestEntry, target_entry: ManifestEntry) -> bool: ...
```

`plan.generate_plan` takes a `comparator` argument (defaulting to `MtimeSizeComparator`). This keeps the door open for a future `HashComparator` (e.g. SHA-256, for stronger guarantees at the cost of reading file content) without changing the Plan Module's structure. `os.stat()` (which backs size/mtime) behaves consistently on both Windows and Linux, so no platform-specific comparator is needed for v1 — the extensibility point is about comparison *strategy* (metadata vs. hash), not platform.

### 8.3 Preserving mtime on copy

Per your decision, `write-file` copies use `shutil.copy2` (not `shutil.copy`), which preserves the source file's mtime on the target copy. This is required for the comparator to work correctly on the *next* `prepare` — without it, every copied file would appear "changed" again on the very next run.

## 9. Folder Comparison & Plan Generation

### 9.1 Folder equality

Folders are matched by **relative path only** (name + position in the tree), not content. A folder at the same relative path in both source and target is considered "the same folder" regardless of its contents; contents are compared by recursing into it.

### 9.2 Algorithm (illustrative, not final code)

```python
def generate_plan(source, target, comparator):
    ops = []
    covered = set()  # relative paths already fully handled by a folder op

    def covered_by(path):
        return any(path == p or path.startswith(p + "/") for p in covered)

    # Pass 1: things to remove from target (missing in source, or type changed)
    for path in sorted(target):  # shallowest first, so parents are visited before children
        if covered_by(path):
            continue
        t_entry = target[path]
        s_entry = source.get(path)
        if s_entry is None or s_entry.entry_type != t_entry.entry_type:
            op_type = DELETE_FOLDER if t_entry.entry_type == "dir" else DELETE_FILE
            ops.append(Operation(op_type, path))
            if t_entry.entry_type == "dir":
                covered.add(path)

    covered.clear()

    # Pass 2: things to add/update in target
    for path in sorted(source):  # shallowest first
        if covered_by(path):
            continue
        s_entry = source[path]
        t_entry = target.get(path)
        if t_entry is None or t_entry.entry_type != s_entry.entry_type:
            op_type = WRITE_FOLDER if s_entry.entry_type == "dir" else WRITE_FILE
            ops.append(Operation(op_type, path))
            if s_entry.entry_type == "dir":
                covered.add(path)
        elif s_entry.entry_type == "file" and not comparator.are_equal(s_entry, t_entry):
            ops.append(Operation(WRITE_FILE, path))

    return ops
```

Key points:
- Both passes iterate in **shallowest-first** order (plain ascending `sorted()`). Since an ancestor path is always a string-prefix of its descendants, ancestors always sort before descendants, guaranteeing a parent folder's `WRITE_FOLDER`/`DELETE_FOLDER` op is emitted — and the parent added to `covered` — before any of its children are visited. This is required for the `covered_by` check to correctly skip descendants and avoid emitting redundant nested ops (e.g. a `delete-folder` for `a/b` *and* a separate, unnecessary one for its parent `a`).
- A `WRITE_FOLDER`/`DELETE_FOLDER` op is emitted once for the top of a missing/extra subtree; descendants under that path are **not** separately enumerated (the IO module's `shutil.copytree` / `shutil.rmtree` handles the whole subtree in one operation).
- A path that exists as a **file** in one side and a **directory** in the other is treated as delete-then-write (handled naturally since the type mismatch triggers both passes).
- Per your decision, empty folders in source (no files anywhere in their subtree) still get a `WRITE_FOLDER` op so target's structure fully mirrors source's, including empty directories.

### 9.3 Operation ordering

All delete operations are listed before all write operations. This guarantees that if a path is changing type (file→folder or folder→file) or a name is being "freed up" by a rename-as-delete+recopy (§12.1), the removal always happens before anything tries to occupy that path.

## 10. File IO Module Details

- `build_manifest(root: str) -> Manifest`: walks `root` with `os.walk` (or `pathlib.Path.rglob`), skipping symlinks (§12.2), recording relative posix-style paths.
- `execute_operation(op: Operation, source_root: str, target_root: str) -> bool`: resolves `op.relative_path` against the appropriate root(s) and performs:
  - `WRITE_FILE` → ensure parent dir exists in target, `shutil.copy2(source_path, target_path)`.
  - `DELETE_FILE` → `os.remove(target_path)`.
  - `WRITE_FOLDER` → `shutil.copytree(source_path, target_path, copy_function=shutil.copy2)`.
  - `DELETE_FOLDER` → `shutil.rmtree(target_path)`.
  
  Catches any `OSError`/`shutil.Error`, logs the reason, and returns `False` on failure rather than raising — so `bkp.py`'s commit loop can implement the "abort on first failure" behavior from §6.5 without needing a try/except around every call.

## 11. Error Handling Summary

| Situation | Behavior |
|---|---|
| `settings.json` missing | Created with empty defaults |
| `settings.json` malformed | Error printed, empty defaults used in memory (file not overwritten until a `config set` Save) |
| `target` not under any whitelist entry | `prepare`/`commit` refuse to run; `config list` flags it |
| `prepare` with empty/invalid source or target | Refuses, prints reason |
| `commit` with no stored plan | Refuses, prints `no plan to commit - run 'prepare' first` |
| Operation fails during `commit` | Abort immediately, report partial progress, clear stale plan |
| Unknown CLI command | Print `unknown command: <input>`, re-prompt |

## 12. Notable Edge Cases & Deferred Scope

### 12.1 Folder renames

A folder renamed in source (same content, different name/path) is indistinguishable from "an unrelated new folder" under path-based matching, and per your decision this is **explicitly deferred**: v1 treats it as `delete-folder` (old name) + `write-folder` (new name). A future enhancement could attempt content-based matching (e.g., hashing each folder's manifest subtree and looking for a match elsewhere in target before falling back to delete+recopy) to turn this into a cheap `os.rename`, but that's out of scope for v1.

### 12.2 Symlinks

Not supported in v1. `build_manifest` detects symlinks (`os.path.islink`) and skips them, logging a warning (`skipping symlink: <path>`) rather than failing the whole scan.

### 12.3 Case sensitivity

Per your decision, path comparisons are always case-sensitive, on every platform. In practice this is mostly moot on Windows since its filesystems are case-insensitive and won't allow two sibling entries differing only by case to begin with; the explicit case-sensitive comparison just means no `.lower()` normalization is applied anywhere in the Plan Module.

### 12.4 Source/target containment

`bkp.py` should refuse to `prepare`/`commit` if `target` is equal to, or a parent/child of, `source` (comparing resolved absolute paths) — mirroring into a path that overlaps source could otherwise corrupt source indirectly. This check happens alongside the whitelist validity check.

## 13. Project Structure

Per your preference, the project root contains only `bkp.py`, `README.md`, and the runtime-generated `settings.json`; every other module lives inside the `modules/` package folder, and tests live in their own `tests/` folder:

```
bkp-cli/
  bkp.py                # entry point: main loop, dispatch, console I/O
  README.md
  settings.json          # generated at runtime, not checked in
  modules/
    __init__.py
    cli.py               # parse_command()
    colors.py            # minimal ANSI color helpers for console output
    plan.py              # generate_plan(), Operation/OperationType, FileComparator, MtimeSizeComparator
    file_io.py           # build_manifest(), execute_operation()
    settings.py          # Settings dataclass, load_settings(), save_settings(), is_target_valid()
    gui.py               # Tkinter config-set window
    copy_backend.py      # CopyBackend protocol, CopyResult, RobocopyBackend, get_backend()
  tests/
    __init__.py
    test_cli.py
    test_plan.py
    test_copy_backend.py
    test_file_io.py
    test_settings.py
```

## 14. Testing Strategy

Per your preference to avoid external dependencies, tests use Python's built-in `unittest` framework (runnable via `py -m unittest discover`) rather than `pytest`. Note that aside from this choice of test runner, nothing else in this spec requires a third-party package — `dataclasses`, `enum`, `json`, `pathlib`, `os`, `shutil`, and `tkinter` (incl. `tkinter.filedialog`) are all part of the Python standard library, so the project has zero external runtime or test dependencies.

- **CLI Module**: `unittest.TestCase` cases feeding strings (`"config list"`, `" PREPARE "`, `"nonsense"`, etc.) into `parse_command`, asserting the resulting `Command`.
- **Plan Module**: `unittest.TestCase` cases constructing small in-memory `Manifest` dicts by hand (no filesystem involved) covering: identical trees (empty plan), added/removed files, added/removed folders (incl. empty folders), changed files (mtime/size diffs), file↔folder type swaps, and a fake/stub `FileComparator` to isolate plan logic from comparison logic.
- **File IO Module**: not a priority per your request; a few smoke tests using `tempfile.TemporaryDirectory` are optional but not required.
- **Copy Backend Module**: `unittest.TestCase` cases against `RobocopyBackend` using an injected fake `runner` (no real `robocopy` invocation) covering: command construction (includes `/MIR`, source, target), success vs. failure mapping from the exit code, stderr being surfaced via `error_output` separately from `summary`, the mismatch-bit (`4`) setting the `warning` field when set (and leaving it `None` when not set), `*EXTRA File` lines being stripped out of `summary` (leaving only the dashed-separator-onward summary table) using realistic robocopy stdout, and `OSError`/`ValueError` from the runner being converted into a failed `CopyResult` rather than raised. `_extract_summary_table` is also tested directly for the separator-found, separator-not-found (fallback), and already-clean-input cases. `get_backend()` dispatch is covered by mocking `os.name` to assert `RobocopyBackend` is returned for `"nt"` and the stub `UnsupportedPlatformBackend` otherwise; the stub's `mirror()` is asserted to raise `NotImplementedError`.

## 15. Open Items / Future Enhancements

- Rename detection for folders (§12.1).
- Optional hash-based `FileComparator` for stronger-than-metadata verification.
- Symlink support.
- Resume/rollback support for interrupted `commit` runs.
