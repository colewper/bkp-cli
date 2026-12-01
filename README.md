# bkp-cli

A Python CLI tool that mirrors the contents of a **source** directory into a **target** directory, recursively. It is strictly one-directional: source is read-only (never written to or deleted from), and all mutations happen on target.

See [spec.md](docs/spec.md) for the full design specification.

## Requirements

- Python 3.10+
- No external dependencies (standard library only, including `tkinter` for the settings GUI)

## Running

```
py bkp.py -i
```

Starts the interactive loop, printing a banner of the available commands.

On first run, an empty `settings.json` is created in the project root. Use `config set` to choose a source directory, a target directory, and at least one whitelisted path that the target must fall under.

### Single-command flags

Instead of `-i`, the program can be run with a flag that triggers a single command and then exits, without entering the interactive loop:

```
py bkp.py -s
```

Opens the settings GUI (equivalent to running `config set`), then exits once the window is closed.

```
py bkp.py
```

With no flags, mirrors source into target directly (equivalent to running `copy`), then exits. The process exit code is `0` on success or user cancellation, and `1` if validation fails or the mirror operation fails.

Both of these still require interaction: `-s` blocks on the settings GUI window, and the no-flags `copy` path blocks on a `[y/N]` confirmation prompt via `input()`. Neither is suitable for unattended use (e.g. a scheduled task) without an attached terminal/stdin — they only skip the command-list banner and the `>>` prompt loop, not user confirmation.

`-i` and `-s` are mutually exclusive; passing both, or any unrecognized flag, prints a usage error and exits with code `2`.

## Project structure

See [spec.md §13](docs/spec.md#13-project-structure) for the full project/module layout.

## Running the tests

Tests use Python's built-in `unittest` framework - no third-party test runner required.

From the project root:

```
py -m unittest discover
```

Add `-v` for verbose per-test output:

```
py -m unittest discover -v
```

To run a single test module:

```
py -m unittest tests.test_plan
```
