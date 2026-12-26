"""Regression tests: the LEARNING capture never overwrites an existing note.
Stdlib only: python -m unittest discover -s tests"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import memory_common as mem  # noqa: E402

ORIGINAL = "---\ntopic: original\ncaptured: 2026-11-28\n---\n\n# Original\n"
EVALUATOR = "---\ntopic: different evaluator text\ntags: x\ndomain: python\nkind: gotcha\n---\n\n# Evaluator\n"


class NoOverwriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "LEARNING").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write(self, name: str) -> None:
        mem.write_outputs({"learning": {"write": True, "filename": name, "content": EVALUATOR}}, self.base)

    def test_existing_filename_is_kept(self) -> None:
        note = self.base / "LEARNING" / "Geometry-Boundary-Corrections.md"
        note.write_text(ORIGINAL, encoding="utf-8")
        self._write(note.name)
        self.assertEqual(note.read_text(encoding="utf-8"), ORIGINAL)

    def test_existing_filename_skip_is_logged(self) -> None:
        note = self.base / "LEARNING" / "Geometry-Boundary-Corrections.md"
        note.write_text(ORIGINAL, encoding="utf-8")
        self._write(note.name)
        log = (self.base / ".dedup.log").read_text(encoding="utf-8")
        self.assertIn(f"skipped {note.name}", log)

    def test_new_filename_is_written(self) -> None:
        self._write("Unrelated-Zebra-Pattern.md")
        self.assertTrue((self.base / "LEARNING" / "Unrelated-Zebra-Pattern.md").exists())

    def test_duplicate_check_ignores_own_name(self) -> None:
        # With the early return gone, a same-name file must not stop the scan of the rest.
        (self.base / "LEARNING" / "Aaa-Same-Name.md").write_text(ORIGINAL, encoding="utf-8")
        (self.base / "LEARNING" / "Zebra-Stripe-Gotcha-Pattern.md").write_text(ORIGINAL, encoding="utf-8")
        dup = mem._duplicate_learning(self.base, "Aaa-Same-Name.md", "---\ntopic: zebra stripe gotcha pattern\n---\n")
        self.assertEqual(dup, "Zebra-Stripe-Gotcha-Pattern.md")

    def test_prompt_forbids_reuse(self) -> None:
        prompt = mem.build_eval_prompt("x", "y", "2026-11-28", mode="learning")
        self.assertIn("Never reuse the filename", prompt)


if __name__ == "__main__":
    unittest.main()
