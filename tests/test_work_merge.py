"""One live WORK breadcrumb per project: work_key, merge_work and write_outputs."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
sys.path.insert(0, str(HOOKS))
import memory_common as mem  # noqa: E402

OLD = """STATUS: PENDING
MACHINE: desktop
NEXT ACTION: send offer v4

> NOTE: keep me

---

## Done here

- offer drafted
"""

NEW = """STATUS: PENDING
MACHINE: Any
NEXT ACTION: wait for the contracting link

---

- offer v5 sent
"""


class WorkKeyTest(unittest.TestCase):
    def test_codes(self) -> None:
        self.assertEqual(mem.work_key("2026-11-10-AB1-Proposal.md"), "ab1")
        self.assertEqual(mem.work_key("2026-11-10-Course45-Workbook.md"), "course45")
        self.assertEqual(mem.work_key("2026-11-10-CD20.md"), "cd20")

    def test_no_code(self) -> None:
        for name in ("2026-11-10-LEARNING-Curation.md", "2026-11-10-DevSync-X.md",
                     "Undated-AB1.md", "2026-11-10-2026-Plan.md"):
            self.assertIsNone(mem.work_key(name), name)


class MergeTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.work = self.base / "WORK"
        self.work.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()


class MergeWorkTest(MergeTestBase):
    def test_header_updated_body_appended_nothing_lost(self) -> None:
        p = self.work / "2026-11-03-AB1-Proposal.md"
        p.write_text(OLD, encoding="utf-8")
        text = mem.merge_work(p, NEW, today="2026-11-10", machine="desktop")
        lines = text.splitlines()
        self.assertEqual(lines[:4], ["STATUS: PENDING", "MACHINE: Any",
                                     "NEXT ACTION: wait for the contracting link", "UPDATED: 2026-11-10"])
        self.assertIn("> NOTE: keep me", text)
        self.assertIn("- offer drafted", text)
        self.assertIn("## Update 2026-11-10 (desktop)", text)
        self.assertIn("> Previous NEXT ACTION: send offer v4", text)
        self.assertTrue(text.rstrip().endswith("- offer v5 sent"))
        self.assertEqual(text.count("NEXT ACTION: wait"), 1)
        self.assertIn("> NOTE: keep me\n\n---", text)  # blank line before the separator kept
        self.assertEqual(text.count("\n---"), 1)

    def test_second_update_replaces_updated_line(self) -> None:
        p = self.work / "2026-11-03-AB1-Proposal.md"
        p.write_text(OLD, encoding="utf-8")
        mem.merge_work(p, NEW, today="2026-11-10", machine="desktop")
        text = mem.merge_work(p, NEW, today="2026-11-12", machine="laptop")
        self.assertEqual(text.count("UPDATED:"), 1)
        self.assertIn("UPDATED: 2026-11-12", text)
        self.assertNotIn("Previous NEXT ACTION: wait", text)  # same NEXT ACTION: not quoted

    def test_old_file_without_separator(self) -> None:
        p = self.work / "2026-11-03-AB1-Proposal.md"
        p.write_text("STATUS: PENDING\nMACHINE: Any\nNEXT ACTION: a\n", encoding="utf-8")
        text = mem.merge_work(p, NEW, today="2026-11-10", machine="desktop")
        self.assertIn("UPDATED: 2026-11-10\n\n---", text)
        self.assertIn("- offer v5 sent", text)


class WriteOutputsTest(MergeTestBase):
    def run_outputs(self, parsed: dict, since: float | None = None) -> None:
        with mock.patch.object(mem, "machine_label", return_value="desktop"):
            mem.write_outputs(parsed, self.base, since=since)

    def log(self) -> str:
        return (self.base / ".dedup.log").read_text(encoding="utf-8")

    def test_same_filename_without_code_is_never_overwritten(self) -> None:
        live = self.work / "2026-11-01-Secrets-Migration.md"
        live.write_text(OLD, encoding="utf-8")
        self.run_outputs({"closed": [live.name], "work": {"write": True, "filename": live.name, "content": NEW}})
        text = live.read_text(encoding="utf-8")
        self.assertIn("- offer drafted", text)
        self.assertIn("> Previous NEXT ACTION: send offer v4", text)
        self.assertIn("- offer v5 sent", text)

    def _edited(self, name: str, mtime: float) -> Path:
        live = self.work / name
        live.write_text(OLD, encoding="utf-8")
        os.utime(live, (mtime, mtime))
        return live

    def test_stale_evaluation_keeps_header(self) -> None:
        for name in ("2026-12-21-EF300-Comments.md", "2026-11-01-Secrets-Migration.md"):
            live = self._edited(name, 2000)
            self.run_outputs({"closed": [name], "work": {"write": True, "filename": name, "content": NEW}}, since=1000)
            text = live.read_text(encoding="utf-8")
            self.assertTrue(text.startswith(OLD.rstrip()), name)
            self.assertIn("> Proposed NEXT ACTION: wait for the contracting link", text)
            self.assertIn("- offer v5 sent", text)
            self.assertIn("header kept", self.log())

    def test_file_older_than_the_read_still_merges(self) -> None:
        live = self._edited("2026-11-03-AB1-Proposal.md", 1000)
        self.run_outputs({"closed": [], "work": {"write": True, "filename": live.name, "content": NEW}}, since=2000)
        self.assertIn("NEXT ACTION: wait for the contracting link\nUPDATED:", live.read_text(encoding="utf-8"))

    def test_file_edited_after_the_read_is_not_closed(self) -> None:
        live = self._edited("2026-11-03-AB1-Proposal.md", 2000)
        self.run_outputs({"closed": [live.name], "work": {"write": False}}, since=1000)
        self.assertTrue(live.exists())
        self.assertIn(f"kept {live.name}", self.log())

    def test_created_file_is_logged(self) -> None:
        self.run_outputs({"closed": [], "work": {"write": True, "filename": "2026-11-10-CD20-Portal.md", "content": NEW}})
        self.assertIn("created 2026-11-10-CD20-Portal.md", self.log())

    def test_same_code_merges_and_is_not_closed(self) -> None:
        live = self.work / "2026-11-03-AB1-Proposal.md"
        live.write_text(OLD, encoding="utf-8")
        self.run_outputs({"closed": [live.name],
                          "work": {"write": True, "filename": "2026-11-10-AB1-Contract.md", "content": NEW}})
        self.assertEqual(sorted(p.name for p in self.work.glob("*.md")), [live.name])
        self.assertFalse((self.work / "_done" / live.name).exists())
        self.assertIn("UPDATED:", live.read_text(encoding="utf-8"))
        self.assertIn("merged 2026-11-10-AB1-Contract.md", (self.base / ".dedup.log").read_text(encoding="utf-8"))

    def test_other_code_still_creates_a_file(self) -> None:
        (self.work / "2026-11-03-AB1-Proposal.md").write_text(OLD, encoding="utf-8")
        self.run_outputs({"closed": [], "work": {"write": True, "filename": "2026-11-10-CD20-Portal.md",
                                                 "content": "STATUS: PENDING\nMACHINE: Any\nNEXT ACTION: upload the certificate\n"}})
        self.assertTrue((self.work / "2026-11-10-CD20-Portal.md").exists())

    def test_close_without_new_work_still_closes(self) -> None:
        live = self.work / "2026-11-03-AB1-Proposal.md"
        live.write_text(OLD, encoding="utf-8")
        self.run_outputs({"closed": [live.name], "work": {"write": False}})
        self.assertTrue((self.work / "_done" / live.name).exists())

    def test_done_folder_is_not_a_merge_target(self) -> None:
        (self.work / "_done").mkdir()
        (self.work / "_done" / "2026-11-03-AB1-Proposal.md").write_text(OLD, encoding="utf-8")
        self.run_outputs({"closed": [], "work": {"write": True, "filename": "2026-11-10-AB1-Contract.md",
                                                 "content": NEW}})
        self.assertTrue((self.work / "2026-11-10-AB1-Contract.md").exists())


class InventoryTest(MergeTestBase):
    """2026-12-25: the evaluator saw "nothing left to send" and closed a breadcrumb whose
    nine waiting points came after character 160 of the same line."""

    def test_whole_next_action_is_listed(self) -> None:
        action = "Nothing left to send. " + "x" * 1500 + " (9) wait for the supplier's reply"
        (self.work / "2026-12-15-GH4-Outreach.md").write_text(
            f"STATUS: PENDING\nMACHINE: Any\nNEXT ACTION: {action}\nUPDATED: 2026-12-25\n\n---\n\nbody\n", encoding="utf-8")
        self.assertIn(f"NEXT ACTION: {action}", mem.work_inventory(self.base))

    def test_next_action_in_the_body_is_not_the_header(self) -> None:
        (self.work / "2026-12-15-X.md").write_text(
            "STATUS: PENDING\n\n---\n\nNEXT ACTION: old quote\n", encoding="utf-8")
        self.assertIn("(no NEXT ACTION header)", mem.work_inventory(self.base))


class UnresolvedNextActionTest(MergeTestBase):
    """A merge puts one session's next step in the header. If the replaced one was not
    done, it survives only as a quote, so the file must not close on the new header."""

    NAME = "2026-11-03-AB1-Proposal.md"
    NARROW = "STATUS: PENDING\nMACHINE: Any\nNEXT ACTION: click the link\n\n---\n\n- profile sent\n"

    def setUp(self) -> None:
        super().setUp()
        self.live = self.work / self.NAME
        self.live.write_text(OLD, encoding="utf-8")

    def outputs(self, closed: list[str], content: str | None = None) -> None:
        work = {"write": True, "filename": self.NAME, "content": content} if content else {"write": False}
        with mock.patch.object(mem, "machine_label", return_value="desktop"):
            mem.write_outputs({"closed": closed, "work": work}, self.base)

    def test_replaced_action_not_done_blocks_closing(self) -> None:
        self.outputs([], self.NARROW)
        self.assertIn("> Previous NEXT ACTION (not recorded as done): send offer v4",
                      self.live.read_text(encoding="utf-8"))
        self.outputs([self.NAME])
        self.assertTrue(self.live.exists())
        self.assertIn(f"kept {self.NAME}: an earlier NEXT ACTION", (self.base / ".dedup.log").read_text(encoding="utf-8"))

    def test_block_survives_a_later_merge(self) -> None:
        self.outputs([], self.NARROW)
        self.outputs([self.NAME], NEW)
        self.outputs([self.NAME])
        self.assertTrue(self.live.exists())

    def test_replaced_action_done_still_closes(self) -> None:
        self.outputs([self.NAME], self.NARROW)
        self.outputs([self.NAME])
        self.assertTrue((self.work / "_done" / self.NAME).exists())

    def test_hand_written_update_lifts_the_block(self) -> None:
        self.outputs([], self.NARROW)
        with self.live.open("a", encoding="utf-8") as fh:
            fh.write("\n## Update 2026-11-12 (laptop)\n\n> Previous NEXT ACTION: click the link\n\n- reviewed\n")
        self.outputs([self.NAME])
        self.assertTrue((self.work / "_done" / self.NAME).exists())


if __name__ == "__main__":
    unittest.main()
