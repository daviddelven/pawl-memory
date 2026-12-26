"""Regression tests: the LEARNING duplicate check sees through filename spelling variants.
Stdlib only: python -m unittest discover -s tests"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import memory_common as mem  # noqa: E402

NEW = "---\ntopic: OpenCodeShell version compatibility\ndomain: python\nkind: gotcha\n---\n\n# x\n"


def sig(name: str) -> set[str]:
    return mem._learning_signature(name)


class SpellingAlignmentTest(unittest.TestCase):
    def test_camel_and_joined_spellings_match(self) -> None:
        a, b = sig("OpenCodeShell-json2graph-compatibility.md"), sig("opencodeshell-json2graph-compat.md")
        self.assertLess(len(a & b) / min(len(a), len(b)), 0.8)  # the 2026-11-28 miss
        self.assertEqual(mem._learning_overlap(a, b), 1.0)

    def test_overlap_is_symmetric(self) -> None:
        a, b = sig("OpenCodeShell-json2graph-compatibility.md"), sig("opencodeshell-json2graph-compat.md")
        self.assertEqual(mem._learning_overlap(a, b), mem._learning_overlap(b, a))

    def test_short_prefix_is_not_merged(self) -> None:
        # open / openrouter and nova / novanew are different subjects.
        self.assertEqual(mem._align({"open"}, {"openrouter"}), {"open"})
        self.assertEqual(mem._align({"nova"}, {"novanew"}), {"nova"})

    def test_joined_word_splits_only_into_other_vocabulary(self) -> None:
        self.assertEqual(mem._align({"opencodeshell"}, {"open", "code", "shell"}), {"open", "code", "shell"})
        self.assertEqual(mem._align({"opencodeshell"}, {"open", "code"}), {"opencodeshell"})

    def test_distinct_subjects_stay_apart(self) -> None:
        a, b = sig("Chrome-Profile-Isolation-Pattern.md"), sig("Gmail-Draft-Send-ID-Parameter.md")
        self.assertLess(mem._learning_overlap(a, b), 0.6)

    def test_never_scores_below_plain_overlap(self) -> None:
        pairs = [("Statusline-PathTruncation.md", "StatuslinePath-Truncation.md"),
                 ("GMC-Gmail-Drafts-Send.md", "gmc-Gmail-Draft-Send-ID-Parameter.md")]
        for x, y in pairs:
            a, b = sig(x), sig(y)
            self.assertGreaterEqual(mem._learning_overlap(a, b), len(a & b) / min(len(a), len(b)))


class DuplicateLearningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "LEARNING").mkdir()
        (self.base / "LEARNING" / "opencodeshell-json2graph-compat.md").write_text(
            "---\ntopic: old\ncaptured: 2026-01-01\n---\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_incident_pair_is_caught(self) -> None:
        dup = mem._duplicate_learning(self.base, "OpenCodeShell-json2graph-compatibility.md", NEW)
        self.assertEqual(dup, "opencodeshell-json2graph-compat.md")

    def test_unrelated_note_is_written(self) -> None:
        dup = mem._duplicate_learning(self.base, "Signature-Field-Coords.md",
                                      "---\ntopic: PDF signer field placement\n---\n")
        self.assertIsNone(dup)


if __name__ == "__main__":
    unittest.main()
