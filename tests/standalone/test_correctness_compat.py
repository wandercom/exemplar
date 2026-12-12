"""Normative regressions for the CorrectnessReviewer public review contract."""

import unittest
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


async def assess(hunks):
    policy = reviewers.PolicyToken(
        token_id=str(uuid4()),
        reviewer_id="correctness",
        allowed_file_patterns=["*"],
        denied_file_patterns=[],
        allowed_classifications=["public"],
        max_severity="critical",
        issued_at="2020-01-01T00:00:00Z",
        expires_at=None,
    )
    return await reviewers.CorrectnessReviewer().review(
        hunks, policy, reviewers.ReviewRequestId(value=str(uuid4()))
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
        assessment = await assess([self.ruby])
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
        python_only = await assess([self.python])
        self.assertFalse(python_only.is_partial)
        confidences = self.unreachable_confidences(python_only, self.python)

        mixed = await assess([self.ruby, self.python])
        self.assertTrue(mixed.is_partial)
        self.assertCountEqual(self.unreachable_confidences(mixed, self.python), confidences)
        # Inert data adds no finding. An incomplete review still reports the
        # confidence of the findings it actually made.
        self.assertEqual(mixed.confidence, python_only.confidence)

    async def test_legacy_python_hunk_without_language_is_assessed(self):
        legacy_python = added_file("legacy.py", self.program)
        assessment = await assess([legacy_python])
        self.unreachable_confidences(assessment, legacy_python)
        self.assertFalse(assessment.is_partial)
