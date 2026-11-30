import unittest
from dataclasses import dataclass
from unittest import mock

from bkp_cli.copy_backend import (
    RobocopyBackend,
    UnsupportedPlatformBackend,
    _extract_summary_table,
    _sanitize_path_for_robocopy,
    get_backend,
)


@dataclass
class _FakeCompletedProcess:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class TestRobocopyBackend(unittest.TestCase):
    def test_builds_mirror_command(self):
        captured = {}

        def fake_runner(command, **kwargs):
            captured["command"] = command
            return _FakeCompletedProcess(returncode=0, stdout="summary")

        backend = RobocopyBackend(runner=fake_runner)
        backend.mirror("C:\\src", "D:\\dst")

        command = captured["command"]
        self.assertEqual(command[0], "robocopy")
        self.assertIn("C:\\src", command)
        self.assertIn("D:\\dst", command)
        self.assertIn("/MIR", command)

    def test_strips_trailing_backslash_from_paths(self):
        captured = {}

        def fake_runner(command, **kwargs):
            captured["command"] = command
            return _FakeCompletedProcess(returncode=0, stdout="summary")

        backend = RobocopyBackend(runner=fake_runner)
        backend.mirror("C:\\Some Source\\", "D:\\Some Dest\\")

        command = captured["command"]
        self.assertIn("C:\\Some Source", command)
        self.assertIn("D:\\Some Dest", command)
        self.assertNotIn("C:\\Some Source\\", command)
        self.assertNotIn("D:\\Some Dest\\", command)

    def test_low_return_code_is_success(self):
        backend = RobocopyBackend(runner=lambda *a, **k: _FakeCompletedProcess(returncode=1, stdout="summary"))
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertTrue(result.success)
        self.assertEqual(result.return_code, 1)
        self.assertEqual(result.summary, "summary")

    def test_high_return_code_is_failure(self):
        backend = RobocopyBackend(runner=lambda *a, **k: _FakeCompletedProcess(returncode=8, stdout="summary"))
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertFalse(result.success)
        self.assertEqual(result.return_code, 8)

    def test_oserror_is_reported_as_failure(self):
        def raising_runner(*args, **kwargs):
            raise OSError("robocopy not found")

        backend = RobocopyBackend(runner=raising_runner)
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertFalse(result.success)
        self.assertEqual(result.return_code, -1)
        self.assertEqual(result.summary, "")
        self.assertIn("robocopy not found", result.error_output)

    def test_valueerror_is_reported_as_failure(self):
        def raising_runner(*args, **kwargs):
            raise ValueError("invalid or non-decodable output")

        backend = RobocopyBackend(runner=raising_runner)
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertFalse(result.success)
        self.assertEqual(result.return_code, -1)
        self.assertEqual(result.summary, "")
        self.assertIn("invalid or non-decodable output", result.error_output)

    def test_stderr_is_reported_separately_from_summary(self):
        backend = RobocopyBackend(
            runner=lambda *a, **k: _FakeCompletedProcess(returncode=1, stdout="summary", stderr="warning: something")
        )
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertEqual(result.summary, "summary")
        self.assertEqual(result.error_output, "warning: something")

    def test_mismatch_bit_sets_warning_field(self):
        backend = RobocopyBackend(runner=lambda *a, **k: _FakeCompletedProcess(returncode=4, stdout="summary"))
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertTrue(result.success)
        self.assertEqual(result.summary, "summary")
        self.assertIsNotNone(result.warning)
        self.assertIn("mismatch", result.warning.lower())

    def test_no_mismatch_bit_leaves_warning_none(self):
        backend = RobocopyBackend(runner=lambda *a, **k: _FakeCompletedProcess(returncode=1, stdout="summary"))
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertIsNone(result.warning)

    def test_extra_file_lines_are_stripped_from_summary(self):
        # Representative of real robocopy output: even with /NFL /NDL /NJH /NP,
        # "*EXTRA File" lines for purged paths are still logged ahead of the
        # summary table.
        raw_stdout = (
            "\n"
            "          *EXTRA File                  5        D:\\dst\\extra.txt\n"
            "\n"
            "------------------------------------------------------------------------------\n"
            "\n"
            "               Total    Copied   Skipped  Mismatch    FAILED    Extras\n"
            "    Dirs :         1         1         1         0         0         0\n"
            "   Files :         1         0         1         0         0         1\n"
        )
        backend = RobocopyBackend(runner=lambda *a, **k: _FakeCompletedProcess(returncode=1, stdout=raw_stdout))
        result = backend.mirror("C:\\src", "D:\\dst")
        self.assertNotIn("EXTRA", result.summary)
        self.assertNotIn("extra.txt", result.summary)
        self.assertTrue(result.summary.startswith("---"))
        self.assertIn("Dirs :", result.summary)


class TestExtractSummaryTable(unittest.TestCase):
    def test_strips_content_before_dashed_separator(self):
        raw = "*EXTRA File   5   foo.txt\n\n------\n\nDirs : 1\n"
        self.assertEqual(_extract_summary_table(raw), "------\n\nDirs : 1")

    def test_falls_back_to_full_text_when_no_separator_found(self):
        raw = "no separator here\njust some lines\n"
        self.assertEqual(_extract_summary_table(raw), "no separator here\njust some lines")

    def test_handles_already_clean_summary(self):
        raw = "------\nDirs : 1\n"
        self.assertEqual(_extract_summary_table(raw), "------\nDirs : 1")


class TestSanitizePathForRobocopy(unittest.TestCase):
    def test_strips_single_trailing_backslash(self):
        self.assertEqual(_sanitize_path_for_robocopy("C:\\Some Dir\\"), "C:\\Some Dir")

    def test_strips_multiple_trailing_backslashes(self):
        self.assertEqual(_sanitize_path_for_robocopy("C:\\Some Dir\\\\"), "C:\\Some Dir")

    def test_leaves_path_without_trailing_backslash_unchanged(self):
        self.assertEqual(_sanitize_path_for_robocopy("C:\\Some Dir"), "C:\\Some Dir")

    def test_preserves_drive_root(self):
        self.assertEqual(_sanitize_path_for_robocopy("C:\\"), "C:\\")

    def test_preserves_drive_root_with_multiple_backslashes(self):
        self.assertEqual(_sanitize_path_for_robocopy("C:\\\\"), "C:\\")

    def test_strips_trailing_backslash_from_UNC_path(self):
        self.assertEqual(_sanitize_path_for_robocopy("\\\\server\\share\\"), "\\\\server\\share")


class TestUnsupportedPlatformBackend(unittest.TestCase):
    def test_mirror_raises_not_implemented(self):
        backend = UnsupportedPlatformBackend()
        with self.assertRaises(NotImplementedError):
            backend.mirror("/src", "/dst")


class TestGetBackend(unittest.TestCase):
    def test_returns_robocopy_backend_on_windows(self):
        with mock.patch("bkp_cli.copy_backend.os.name", "nt"):
            backend = get_backend()
        self.assertIsInstance(backend, RobocopyBackend)

    def test_returns_unsupported_backend_on_non_windows(self):
        with mock.patch("bkp_cli.copy_backend.os.name", "posix"):
            backend = get_backend()
        self.assertIsInstance(backend, UnsupportedPlatformBackend)


if __name__ == "__main__":
    unittest.main()
