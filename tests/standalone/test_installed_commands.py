"""Run every installed command for real. Nothing here is replaced with a stand-in.

Install the candidate wheel first, as test_installed_review.py describes.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

DIFF = """diff --git a/{path} b/{path}
new file mode 100644
--- /dev/null
+++ b/{path}
@@ -0,0 +1,2 @@
+def answer():
+    return 42
"""


class InstalledCommandTests(unittest.TestCase):
    def setUp(self):
        executable = shutil.which("exemplar", path=str(Path(sys.executable).parent))
        executable = executable or shutil.which("exemplar")
        if not executable:
            raise RuntimeError("Install the candidate wheel before running the CLI tests")
        self.executable = os.path.abspath(executable)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def run_cli(self, *args):
        return subprocess.run(
            [self.executable, *args], cwd=self.work, text=True, capture_output=True, timeout=60,
            env={"HOME": str(self.work), "PATH": os.defpath, "PYTHONUTF8": "1"},
        )

    def review(self, path):
        (self.work / "change.diff").write_text(DIFF.format(path=path), encoding="utf-8")
        result = self.run_cli("review", "change.diff")
        self.assertNotEqual(result.returncode, 3, result.stderr)
        return json.loads(result.stdout)

    def test_history_lists_real_reviews_newest_first_and_filters_them(self):
        self.assertIn("No review history", self.run_cli("history").stdout)
        self.review("first.py")
        latest = self.review("second.py")

        lines = [json.loads(line) for line in self.run_cli("history").stdout.splitlines()[2:]]
        self.assertEqual([entry["files"] for entry in lines], [["second.py"], ["first.py"]])
        self.assertEqual(lines[0]["decision"], latest["decision"])
        self.assertEqual(lines[0]["findings"], len(latest["findings"]))

        filtered = self.run_cli("history", "--query", "FIRST").stdout
        self.assertIn("first.py", filtered)
        self.assertNotIn("second.py", filtered)

    def test_history_reports_lines_it_cannot_read(self):
        self.review("first.py")
        with (self.work / ".exemplar/chronicle.jsonl").open("a", encoding="utf-8") as log:
            log.write("{torn write\n")
            for timestamp in (None, "yesterday"):
                log.write(json.dumps({"event_type": "review.complete", "timestamp": timestamp,
                                      "review_request_id": "r", "payload": {}}) + "\n")
        result = self.run_cli("history")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("first.py", result.stdout)
        self.assertIn('"unreadable_log_lines": 3', result.stdout)

    def test_trust_shows_the_configured_weights(self):
        (self.work / ".exemplar").mkdir()
        (self.work / ".exemplar/config.yaml").write_text(
            "reviewers:\n  style:\n    default_trust_weight: 0.25\n", encoding="utf-8")
        result = self.run_cli("trust")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("style: 0.25", result.stdout)
        self.assertIn("correctness: 1.00", result.stdout)

    def test_adopt_finds_linter_settings(self):
        self.assertIn("No known linter settings", self.run_cli("adopt").stdout)
        (self.work / "eslint.config.mjs").write_text("export default []\n", encoding="utf-8")
        (self.work / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
        result = self.run_cli("adopt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("eslint.config.mjs", result.stdout)
        self.assertIn("pyproject.toml [tool.ruff]", result.stdout)

    def test_adopt_fails_loudly_on_a_broken_pyproject(self):
        (self.work / "pyproject.toml").write_text("[tool.ruff\n", encoding="utf-8")
        result = self.run_cli("adopt")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Failed during linter config scan", result.stderr)


if __name__ == "__main__":
    unittest.main()
