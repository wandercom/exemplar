"""Black-box tests for the published `exemplar review` CLI.

Install the candidate wheel and its dependencies in a fresh venv. For an
offline install, populate a wheelhouse first and use the venv's Python:

    python -m pip install --no-index --find-links /path/to/wheelhouse /path/to/candidate.whl
    python -m unittest discover -s /path/to/tests/standalone -v

Run that discovery command in a network-disabled environment for offline
evidence (on macOS prefix it with sandbox-exec -p '(version 1)(allow default)(deny network*)').
Each review runs in a disposable working directory, with its own home and
no caller configuration. The test runner itself needs only the standard library.
"""

import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


# Each suffix and language name comes from the seven-language review contract.
SAMPLES = (
    ("src/palette.ts", "typescript", "//", ["export const color = 'blue';"]),
    ("src/pigment.py", "python", "#", ['color = "blue"']),
    ("src/shade.php", "php", "//", ["<?php", "$color = 'blue';"]),
    ("src/tint.rb", "ruby", "#", ["color = 'blue'"]),
    ("src/swatch.rs", "rust", "//", ['pub const COLOR: &str = "blue";']),
    ("src/hue.go", "go", "//", ["package palette", "", 'const Color = "blue"']),
    ("src/Ink.cs", "csharp", "//", ['class Ink { public const string Color = "blue"; }']),
)

EXIT_CODES = {"pass": 0, "warn": 1, "block": 2, "error": 3}


def file_patch(path, old_lines, new_lines):
    """Construct a Git text patch from two independently specified file images."""
    headers = [f"diff --git a/{path} b/{path}"]
    if not old_lines:
        headers.append("new file mode 100644")
    delta = difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{path}" if old_lines else "/dev/null",
        tofile=f"b/{path}", lineterm="",
    )
    return "\n".join([*headers, *delta]) + "\n"


def comment_of_length(prefix, length):
    return (prefix + " ").ljust(length, "x")


class InstalledReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Prefer the candidate installed alongside this test runner. PATH also
        # supports a stdlib runner operating a separately installed CLI.
        executable = shutil.which("exemplar", path=str(Path(sys.executable).parent))
        executable = executable or shutil.which("exemplar")
        if not executable:
            raise RuntimeError("Install the candidate wheel before running the CLI tests")
        cls.executable = os.path.abspath(executable)

    def review(self, patch, output_format="json", *options):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            work = root / "work"
            home.mkdir()
            work.mkdir()
            env = {
                "HOME": str(home),
                "PATH": os.pathsep.join([str(Path(self.executable).parent), os.defpath]),
                "PYTHONNOUSERSITE": "1",
                "PYTHONUTF8": "1",
            }
            for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                         "XDG_STATE_HOME", "TMPDIR"):
                target = root / name.lower()
                target.mkdir()
                env[name] = str(target)
            diff = work / "change.diff"
            diff.write_bytes(patch.encode("utf-8"))
            return subprocess.run(
                [self.executable, "review", diff.name, "--format", output_format, *options],
                cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=60, check=False,
            )

    def report(self, result):
        self.assertIn(result.returncode, (0, 1, 2), result.stderr)
        report = json.loads(result.stdout)
        self.assertIn(report["decision"], EXIT_CODES)
        self.assertEqual(result.returncode, EXIT_CODES[report["decision"]])
        self.assertIsInstance(report["findings"], list)
        self.assertIsInstance(report["coverage"], list)
        self.assertIsInstance(report["limitations"], list)
        for limitation in report["limitations"]:
            self.assertIsInstance(limitation, str)
            self.assertTrue(limitation.strip())
        for finding in report["findings"]:
            for field in ("file_path", "rule_id", "stage"):
                self.assertIsInstance(finding[field], str)
                self.assertTrue(finding[field].strip(), finding)
            self.assertIs(type(finding["line_number"]), int, finding)
        return report

    def test_clean_files_and_style_findings_at_new_lines(self):
        """Catch omitted languages, a >=120 cutoff, and hunk-relative or stale line numbers."""
        clean, changed = [], []
        locations = set()
        for index, (path, language, marker, code) in enumerate(SAMPLES):
            # Vary file lengths so assigning one file's coordinates to another is observable.
            context = [f"{marker} sample {i}" for i in range(8 + index)]
            boundary = comment_of_length(marker, 120)
            clean_lines = [*code, *context, boundary]
            clean.append(file_patch(path, [], clean_lines))

            # Two removals shift the new coordinates before a second hunk.
            # The oracle indexes the final file, independently of diff hunk counts.
            old = [*code, f"{marker} old label", f"{marker} old tint", *context, boundary]
            long_line = comment_of_length(marker, 121)
            trailing = f"{marker} tint "  # The final ASCII space is intentional fixture data.
            new = [*code, *context, long_line, trailing]
            changed.append(file_patch(path, old, new))
            locations.update((path, new.index(line) + 1) for line in (long_line, trailing))

        coverage = {(path, lang) for path, lang, _, _ in SAMPLES}
        for label, patch in (("clean", clean), ("changed", changed)):
            with self.subTest(label):
                report = self.report(self.review("".join(patch)))
                self.assertEqual(
                    {(row["file_path"], row["language"]) for row in report["coverage"]},
                    coverage,
                )
                if label == "clean":
                    self.assertEqual(report["decision"], "pass")
                    self.assertEqual(report["findings"], [])
                else:
                    observed = {(f["file_path"], f["line_number"]) for f in report["findings"]}
                    self.assertTrue(locations <= observed, f"missing findings at {locations - observed}")
