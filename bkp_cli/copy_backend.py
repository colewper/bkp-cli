"""Copy Backend Module: delegates mirroring of source -> target to an external,
platform-specific tool (e.g. robocopy on Windows) instead of the Python-based
Manifest/Plan pipeline.

This module defines a small `CopyBackend` interface so a Linux backend (e.g. an
rsync wrapper) can be added later without changing any calling code.
"""

import os
import subprocess
from dataclasses import dataclass
from typing import Callable, Protocol

# Robocopy exit codes 0-7 all indicate some degree of success (0 = no files
# copied/no changes, 1 = files copied, 2 = extra files present, etc. - these
# bits can combine). 8 or higher indicates at least one failure occurred.
_ROBOCOPY_FAILURE_THRESHOLD = 8

# Bit 4 means at least one path had a file/directory type mismatch between
# source and target (e.g. a file in source where target has a directory of
# the same name, or vice versa). Robocopy leaves such paths untouched rather
# than resolving them, so this is silently folded into "success" otherwise.
_ROBOCOPY_MISMATCH_BIT = 4
_MISMATCH_WARNING = (
    "warning: some paths had a file/directory type mismatch between source and "
    "target and were not mirrored - resolve manually, then run copy again"
)


def _extract_summary_table(stdout: str) -> str:
    """Pull just the final summary table out of robocopy's stdout.

    Even with /NFL /NDL /NJH /NP, robocopy still logs a "*EXTRA File"/"*EXTRA
    Dir" line for every path purged under /MIR - there is no flag to suppress
    just that (the only directly-related flag, /XX, disables purging extra
    files entirely, which would defeat /MIR). The summary table itself is
    always preceded by a line of dashes, so everything from that line to the
    end of output is the table; anything before it (e.g. EXTRA file/dir
    listings) is discarded here instead.
    """
    lines = stdout.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip()
        if stripped and set(stripped) == {"-"}:
            return "\n".join(lines[index:]).strip()
    # Unexpected output format (e.g. robocopy's logging conventions changed) -
    # fall back to returning everything rather than silently dropping output.
    return stdout.strip()


def _sanitize_path_for_robocopy(path: str) -> str:
    """Strip trailing backslash(es) from a directory path before handing it to
    robocopy.

    robocopy has a known argument-parsing quirk (distinct from Python's own
    command-line quoting, which already escapes this correctly): a quoted path
    argument ending in `...\\"` can have the trailing `\"` misread as an escaped
    quote, merging it with the next argument. This mainly bites paths that
    contain spaces (and therefore get quoted) and also end in a backslash.
    Since robocopy treats e.g. `C:\\Some Dir` and `C:\\Some Dir\\` identically
    for directories, stripping the trailing backslash sidesteps the issue.

    The one exception is a bare drive root like `C:\\` - stripping all the way
    to `C:` would change its meaning (current directory on that drive, not the
    drive's root), so a single trailing backslash is preserved in that case.
    """
    stripped = path.rstrip("\\")
    if stripped.endswith(":"):
        return stripped + "\\"
    return stripped


@dataclass
class CopyResult:
    success: bool
    return_code: int
    summary: str
    error_output: str = ""
    warning: str | None = None


class CopyBackend(Protocol):
    def mirror(self, source: str, target: str) -> CopyResult: ...


class RobocopyBackend:
    """Mirrors source -> target using the Windows `robocopy` command."""

    def __init__(self, runner: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run):
        self._runner = runner

    def mirror(self, source: str, target: str) -> CopyResult:
        command = [
            "robocopy",
            _sanitize_path_for_robocopy(source),
            _sanitize_path_for_robocopy(target),
            "/MIR",
            "/MT:8",
            "/R:1",
            "/W:1",
            "/XJ",
            "/NFL",
            "/NDL",
            "/NJH",
            "/NP",
        ]

        try:
            completed = self._runner(command, capture_output=True, text=True)
        except (OSError, ValueError) as exc:
            # OSError: e.g. robocopy not found / failed to launch.
            # ValueError (incl. UnicodeDecodeError): e.g. text=True failing to
            # decode non-UTF8 output, or invalid arguments to the runner.
            return CopyResult(success=False, return_code=-1, summary="", error_output=str(exc))

        summary = _extract_summary_table(completed.stdout) if completed.stdout else ""
        error_output = completed.stderr.strip() if completed.stderr else ""
        warning = _MISMATCH_WARNING if completed.returncode & _ROBOCOPY_MISMATCH_BIT else None
        success = completed.returncode < _ROBOCOPY_FAILURE_THRESHOLD
        return CopyResult(
            success=success,
            return_code=completed.returncode,
            summary=summary,
            error_output=error_output,
            warning=warning,
        )


class UnsupportedPlatformBackend:
    """Placeholder backend for platforms without a mirror implementation yet."""

    def mirror(self, source: str, target: str) -> CopyResult:
        raise NotImplementedError("mirror copy backend not yet implemented for this platform")


def get_backend() -> CopyBackend:
    if os.name == "nt":
        return RobocopyBackend()
    return UnsupportedPlatformBackend()
