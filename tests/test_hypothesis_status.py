"""Tests for `status: hypothesis` on new LEARNING notes (2026-12-06): the hook stamps it,
a model cannot confirm its own note, kb.py labels it without lowering its score, and the
index marks it. Stdlib only: python -m unittest discover -s tests"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
import memory_common as mem  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


kb = _load("kb_hyp", ROOT / "scripts" / "kb.py")
lidx = _load("learning_index_hyp", ROOT / "scripts" / "learning_index.py")
ptu = _load("post_tool_use_memory_hyp", ROOT / "hooks" / "post_tool_use.py")

NOTE = "---\ntopic: t\ntags: [x]\ndomain: terminal\nkind: gotcha\n{extra}---\n\n# Title\n\ntmux paste duplication fix\n"


def front(text: str) -> list[str]:
    end = text.index("\n---\n", 4)
    return text[4:end].splitlines()


class StampTest(unittest.TestCase):
    def stamp(self, extra: str = "") -> list[str]:
        return front(mem.stamp_learning(NOTE.format(extra=extra), "2026-12-06", "desktop", "A.md", "1a2b3c4d"))

    def test_new_note_is_hypothesis(self) -> None:
        f = self.stamp()
        self.assertIn("status: hypothesis", f)
        # Stamp block order keeps `session` last, right before the closing fence.
        self.assertEqual(f[-4:], ["status: hypothesis", "captured: 2026-12-06", "machine: desktop",
                                  "session: 1a2b3c4d"])

    def test_model_cannot_confirm(self) -> None:
        f = self.stamp("status: confirmed\nverified: 2026-12-06 tested\n")
        self.assertIn("status: hypothesis", f)
        self.assertNotIn("status: confirmed", f)
        self.assertFalse(any(line.startswith("verified") for line in f))
        self.assertEqual(sum(line.startswith("status:") for line in f), 1)

    def test_superseded_is_kept(self) -> None:
        f = self.stamp("status: superseded\nsuperseded_by: [[B]]\n")
        self.assertIn("status: superseded", f)
        self.assertIn("superseded_by: [[B]]", f)
        self.assertNotIn("status: hypothesis", f)

    def test_unknown_status_becomes_hypothesis(self) -> None:
        self.assertIn("status: hypothesis", self.stamp("status: draft\n"))


class HookPathsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "LEARNING").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_evaluator_note(self) -> None:
        parsed = {"learning": {"write": True, "filename": "New-Note.md",
                               "content": NOTE.format(extra="status: confirmed\n")}}
        mem.write_outputs(parsed, self.base, "1a2b3c4d")
        text = (self.base / "LEARNING" / "New-Note.md").read_text(encoding="utf-8")
        self.assertIn("status: hypothesis", front(text))

    def test_hand_written_note(self) -> None:
        p = self.base / "LEARNING" / "Hand.md"
        p.write_text(NOTE.format(extra=""), encoding="utf-8")
        event = {"tool_name": "Write", "session_id": "1a2b3c4d-0000", "tool_input": {"file_path": str(p)}}
        with mock.patch.object(mem, "resolve_memory_base", return_value=self.base):
            ptu.stamp_hand_written(event)
        self.assertIn("status: hypothesis", front(p.read_text(encoding="utf-8")))

    def test_existing_note_is_not_restamped(self) -> None:
        # Curation confirms by editing a note that already has `captured`: the hook must
        # leave it alone, or it would turn `confirmed` back into `hypothesis`.
        text = NOTE.format(extra="status: confirmed\nverified: 2026-12-06\ncaptured: 2026-11-01\n")
        p = self.base / "LEARNING" / "Old.md"
        p.write_text(text, encoding="utf-8")
        self.assertFalse(mem.stamp_written_note(p, self.base))
        self.assertEqual(p.read_text(encoding="utf-8"), text)


class KbTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mem = root / "MEMORY"
        (self.mem / "LEARNING").mkdir(parents=True)
        (self.mem / "entities").mkdir()
        self.db = root / "db" / "kb.sqlite"
        for name, extra in (("Hyp", "status: hypothesis\n"), ("Plain", ""), ("Conf", "status: confirmed\n")):
            (self.mem / "LEARNING" / f"{name}.md").write_text(
                NOTE.format(extra=extra + "captured: 2026-12-01\n").replace("topic: t", f"topic: {name}"),
                encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def search(self, con: sqlite3.Connection):
        return {h.title: h for h in kb.search(con, "tmux paste duplication", today=date(2026, 12, 6))}

    def test_label_without_penalty(self) -> None:
        con = kb.connect(self.db)
        kb.ingest(con, self.mem, None)
        hits = self.search(con)
        self.assertEqual(hits["Hyp"].status, "hypothesis")
        out = kb.format_hits(list(hits.values()))
        self.assertIn("[HYPOTHESIS]  Hyp", out)
        self.assertNotIn("[HYPOTHESIS]  Plain", out)
        self.assertNotIn("[HYPOTHESIS]  Conf", out)
        con.close()
        # No penalty: the same note scores the same with and without the status. Comparing Hyp
        # with Plain instead measured BM25's tie order, which RRF_K = 5 no longer flattens.
        hyp = self.mem / "LEARNING" / "Hyp.md"
        hyp.write_text(hyp.read_text(encoding="utf-8").replace("status: hypothesis\n", ""), encoding="utf-8")
        con = kb.connect(self.db.with_name("plain.sqlite"))
        kb.ingest(con, self.mem, None)
        unlabelled = self.search(con)["Hyp"]
        self.assertEqual(unlabelled.status, "")
        self.assertAlmostEqual(hits["Hyp"].score, unlabelled.score, places=12)
        con.close()

    def test_schema_1_index_is_upgraded(self) -> None:
        self.db.parent.mkdir(parents=True)
        old = sqlite3.connect(self.db)
        old.executescript(
            "CREATE TABLE docs (id INTEGER PRIMARY KEY, source TEXT NOT NULL, path TEXT NOT NULL,"
            " chunk INTEGER NOT NULL, ts TEXT, title TEXT, content TEXT,"
            " superseded INTEGER NOT NULL DEFAULT 0);"
            "CREATE TABLE files (path TEXT PRIMARY KEY, source TEXT, size INTEGER, mtime_ns INTEGER, hash TEXT);"
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
            "INSERT INTO meta VALUES ('schema', '1');")
        old.close()
        con = kb.connect(self.db)
        self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0],
                         kb.SCHEMA_VERSION)
        kb.ingest(con, self.mem, None)
        self.assertEqual(self.search(con)["Hyp"].status, "hypothesis")
        con.close()


class IndexTitleTest(unittest.TestCase):
    def test_title_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tmux-x.md"
            p.write_text(NOTE.format(extra="status: hypothesis\n"), encoding="utf-8")
            self.assertTrue(lidx.title_of(p)[0].startswith("[hypothesis] Title"))
            p.write_text(NOTE.format(extra=""), encoding="utf-8")
            self.assertEqual(lidx.title_of(p)[0], "Title")


if __name__ == "__main__":
    unittest.main()
