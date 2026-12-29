"""Normative regressions for the public reviewer and review.started contracts."""

import json
import os
import unittest
from collections.abc import Mapping
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from exemplar import reviewers


def added_file(path, lines, **language_metadata):
    return reviewers.DiffHunk(
        id=str(uuid4()),
        file_path=path,
        start_line_old=0,
        count_old=0,
        start_line_new=1,
        count_new=len(lines),
        context_before=[],
        added_lines=lines,
        removed_lines=[],
        context_after=[],
        raw_header=f"@@ -0,0 +1,{len(lines)} @@",
        classifications=["public"],
        **language_metadata,
    )


def policy_for(reviewer_id):
    return reviewers.PolicyToken(
        token_id=str(uuid4()),
        reviewer_id=reviewer_id,
        allowed_file_patterns=["*"],
        denied_file_patterns=[],
        allowed_classifications=["public"],
        max_severity="critical",
        issued_at="2020-01-01T00:00:00Z",
        expires_at=None,
    )


async def assess_correctness(hunks):
    return await reviewers.CorrectnessReviewer().review(
        hunks, policy_for("correctness"), reviewers.ReviewRequestId(value=str(uuid4()))
    )


class CorrectnessLanguageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Line 3 cannot execute in Python. Ruby treats everything after
        # __END__ as data, even when the same text is a valid Python program.
        program = ["def answer():", "    return 42", '    print("finished")']
        self.program = program
        self.python = added_file("answer.py", program, language="python")
        self.ruby = added_file(
            "sample.rb", ["answer = 42", "__END__", *program], language="ruby"
        )

    async def test_ruby_end_data_does_not_produce_python_unreachable_finding(self):
        assessment = await assess_correctness([self.ruby])
        self.assertNotIn("COR-006", [f.rule_id for f in assessment.findings])
        self.assertTrue(assessment.is_partial)

    def unreachable_confidences(self, assessment, python):
        findings = [f for f in assessment.findings if f.rule_id == "COR-006"]
        self.assertEqual(
            {(f.hunk_id, f.file_path, f.line_number) for f in findings},
            {(python.id, python.file_path, 3)},
        )
        return [f.confidence for f in findings]

    async def test_allowed_python_finding_survives_adding_a_ruby_hunk(self):
        python_only = await assess_correctness([self.python])
        self.assertFalse(python_only.is_partial)
        confidences = self.unreachable_confidences(python_only, self.python)

        mixed = await assess_correctness([self.ruby, self.python])
        self.assertTrue(mixed.is_partial)
        self.assertCountEqual(self.unreachable_confidences(mixed, self.python), confidences)
        # BUILD-ASSESSMENT-V1 derives aggregate confidence from findings.
        self.assertEqual(mixed.confidence, python_only.confidence)

    async def test_legacy_python_hunk_without_language_is_assessed(self):
        legacy_python = added_file("legacy.py", self.program)
        assessment = await assess_correctness([legacy_python])
        self.unreachable_confidences(assessment, legacy_python)
        self.assertFalse(assessment.is_partial)


class ArchitectureLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_python_import_cycle_survives_ruby_data(self):
        async def assess_imports(hunks):
            return await reviewers.ArchitectureReviewer().review(
                hunks,
                policy_for("architecture"),
                reviewers.ReviewRequestId(value=str(uuid4())),
            )

        alpha = added_file("alpha.py", ["import beta"], language="python")
        leaf = added_file("leaf.py", ["value = 1"], language="python")
        beta_open = added_file("beta.py", ["import leaf"], language="python")
        beta_closed = added_file("beta.py", ["import alpha"], language="python")
        acyclic = await assess_imports([alpha, beta_open, leaf])
        cyclic = await assess_imports([alpha, beta_closed, leaf])

        # Both graphs contain two ordinary local imports. Only redirecting
        # beta's edge to alpha closes a cycle. Either participant can report it.
        participants = {"alpha.py", "beta.py"}
        cycle_rules = {
            f.rule_id for f in cyclic.findings if f.file_path in participants
        } - {f.rule_id for f in acyclic.findings}
        self.assertTrue(cycle_rules, "Closing the Python cycle produced no new import finding")

        ruby_files = [
            added_file("amber.rb", ["__END__", "import birch"], language="ruby"),
            added_file("birch.rb", ["__END__", "import amber"], language="ruby"),
        ]
        mixed = await assess_imports([*ruby_files, alpha, beta_closed, leaf])
        self.assertTrue(
            any(f.rule_id in cycle_rules and f.file_path in participants for f in mixed.findings),
            "The real Python cycle disappeared on mixed input",
        )
        # These Ruby files consist entirely of the data marker and inert text.
        ruby_paths = {hunk.file_path for hunk in ruby_files}
        self.assertEqual(
            [(f.rule_id, f.file_path) for f in mixed.findings if f.file_path in ruby_paths],
            [],
        )


class ReviewStartedTests(unittest.IsolatedAsyncioTestCase):
    async def review_with_event_sink(self, *, fail_delivery):
        diff = (
            "diff --git a/answer.py b/answer.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/answer.py\n"
            "@@ -0,0 +1,3 @@\n"
            "+def answer():\n"
            "+    return 42\n"
            '+    print("finished")\n'
        )
        received = []

        async def emit_event(event):
            if isinstance(event, Mapping):
                event_type = event["event_type"]
            else:
                event_type = event.event_type
            received.append(event_type)
            if fail_delivery and event_type == "review.started":
                raise OSError("event sink unavailable")

        with TemporaryDirectory() as home:
            path = Path(home) / "change.diff"
            path.write_text(diff, encoding="utf-8")
            environment = {"HOME": home, "PATH": os.defpath}
            with chdir(home), patch.dict(os.environ, environment, clear=True):
                from exemplar import cli

                args = cli.CliArgs(
                    subcommand="review",
                    diff_file=cli.FilePath(value=str(path)),
                    output_format="json",
                )
                with patch.object(cli.chronicle, "emit_event", emit_event):
                    result = await cli.handle_review(args)

        self.assertEqual(received.count("review.started"), 1, received)
        return result.exit_code, json.loads(result.stdout_output)

    async def test_real_review_delivers_started_and_survives_delivery_failure(self):
        healthy_exit, healthy = await self.review_with_event_sink(fail_delivery=False)
        self.assertIn("COR-006", {f["rule_id"] for f in healthy["findings"]})

        failed_exit, failed = await self.review_with_event_sink(fail_delivery=True)
        self.assertEqual(failed_exit, healthy_exit)
        self.assertEqual(failed["decision"], healthy["decision"])
        # Compare each finding's substance and multiplicity. Separate review
        # attempts can allocate different identities and order their findings.
        fields = {"rule_id", "file_path", "line_number", "severity", "confidence"}

        def substantive_findings(report):
            return [
                {k: v for k, v in finding.items() if k in fields}
                for finding in report["findings"]
            ]

        self.assertCountEqual(substantive_findings(failed), substantive_findings(healthy))
