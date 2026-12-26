"""Tests for the hand-written LEARNING stamp in hooks/memory_common.py and
hooks/post_tool_use.py. Stdlib only: python -m unittest discover -s tests"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import memory_common as mem  # noqa: E402

SPEC = importlib.util.spec_from_file_location("post_tool_use_memory", HOOKS / "post_tool_use.py")
ptu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ptu)  # type: ignore[union-attr]

NOTE = "---\ntopic: t\ntags: [x]\ndomain: os\nkind: gotcha\n---\n\n# Title\n\nBody.\n"


class StampTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "LEARNING" / "_merged-x").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, rel: str, text: str = NOTE) -> Path:
        p = self.base / "LEARNING" / rel
        p.write_text(text, encoding="utf-8")
        return p


class IsLearningNoteTest(StampTestBase):
    def test_live_note(self) -> None:
        self.assertTrue(mem.is_learning_note(self.write("A-B.md"), self.base))

    def test_excluded(self) -> None:
        for rel in ("INDEX.md", "_manifest.md", "_merged-x/A.md", "A.txt"):
            with self.subTest(rel=rel):
                self.assertFalse(mem.is_learning_note(self.write(rel), self.base))

    def test_outside_learning(self) -> None:
        (self.base / "WORK").mkdir()
        p = self.base / "WORK" / "x.md"
        p.write_text(NOTE, encoding="utf-8")
        self.assertFalse(mem.is_learning_note(p, self.base))


class FileCaptureDateTest(StampTestBase):
    def test_earliest_of_mtime(self) -> None:
        p = self.write("A.md")
        old = time.mktime(datetime(2026, 1, 2, 12).timetuple())
        os.utime(p, (old, old))
        self.assertEqual(mem.file_capture_date(p), "2026-01-02")


class StampWrittenNoteTest(StampTestBase):
    def test_stamps_missing(self) -> None:
        p = self.write("A.md")
        with mock.patch.object(mem, "machine_label", return_value="desktop"):
            self.assertTrue(mem.stamp_written_note(p, self.base))
        text = p.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^captured: 20\d{2}-\d{2}-\d{2}$")
        self.assertIn("machine: desktop", text)
        self.assertIn("domain: os", text)
        self.assertIn("kind: gotcha", text)
        self.assertIn("# Title", text)

    def test_already_stamped_untouched(self) -> None:
        text = NOTE.replace("---\n\n#", "captured: 2026-05-05\nmachine: laptop\n---\n\n#")
        p = self.write("A.md", text)
        self.assertFalse(mem.stamp_written_note(p, self.base))
        self.assertEqual(p.read_text(encoding="utf-8"), text)

    def test_idempotent(self) -> None:
        p = self.write("A.md")
        self.assertTrue(mem.stamp_written_note(p, self.base))
        once = p.read_text(encoding="utf-8")
        self.assertFalse(mem.stamp_written_note(p, self.base))
        self.assertEqual(p.read_text(encoding="utf-8"), once)

    def test_no_frontmatter(self) -> None:
        p = self.write("A.md", "# Title\n\nBody.\n")
        self.assertTrue(mem.stamp_written_note(p, self.base))
        text = p.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nstatus: hypothesis\ncaptured: "))
        self.assertIn("# Title", text)

    def test_ignores_non_learning(self) -> None:
        p = self.write("INDEX.md", "# Index\n")
        self.assertFalse(mem.stamp_written_note(p, self.base))
        self.assertEqual(p.read_text(encoding="utf-8"), "# Index\n")

    def test_missing_file(self) -> None:
        self.assertFalse(mem.stamp_written_note(self.base / "LEARNING" / "nope.md", self.base))


class StampLearningListTest(unittest.TestCase):
    """Bare keys with a YAML block list (tags,
    domain and kind stranded in the body)."""

    def stamp(self, text: str) -> str:
        return mem.stamp_learning(text, "2026-11-17", "desktop", "pipx-x.md")

    def front_and_body(self, out: str) -> tuple[str, str]:
        self.assertTrue(out.startswith("---\n"))
        end = out.index("\n---\n", 4)
        return out[4:end], out[end + 5:]

    def test_bare_keys_with_list_and_closing_fence(self) -> None:
        src = "topic: X\ntags:\n  - a\n  - b\ndomain: python\nkind: gotcha\n---\n\n# T\nbody\n"
        front, body = self.front_and_body(self.stamp(src))
        self.assertIn("tags: [a, b]", front)
        self.assertIn("domain: python", front)
        self.assertIn("kind: gotcha", front)
        self.assertEqual(body.lstrip("\n"), "# T\nbody\n")

    def test_delimited_block_list_is_folded(self) -> None:
        src = "---\ntopic: X\ntags:\n  - a\ndomain: python\nkind: gotcha\n---\n\n# T\n"
        front, body = self.front_and_body(self.stamp(src))
        self.assertIn("tags: [a]", front)
        self.assertNotIn("  - a", front)
        self.assertEqual(body.lstrip("\n"), "# T\n")

    def test_flow_list_untouched(self) -> None:
        front, _ = self.front_and_body(self.stamp(NOTE.replace("domain: os", "domain: python")))
        self.assertIn("tags: [x]", front)

    def test_body_list_after_bare_keys_stays_in_body(self) -> None:
        src = "topic: X\n\n# T\n- item\n"
        front, body = self.front_and_body(self.stamp(src))
        self.assertNotIn("item", front)
        self.assertIn("- item", body)


class HookTest(StampTestBase):
    def run_hook(self, event: dict) -> None:
        with mock.patch.object(mem, "resolve_memory_base", return_value=self.base), \
             mock.patch.object(mem, "read_transcript", return_value=None), \
             mock.patch.object(ptu.tempfile, "gettempdir", return_value=self.tmp.name), \
             mock.patch("sys.stdin", io.StringIO(json.dumps(event))):
            self.assertEqual(ptu.main(), 0)

    def test_write_event_stamps(self) -> None:
        p = self.write("A.md")
        self.run_hook({"tool_name": "Write", "tool_input": {"file_path": str(p)}})
        self.assertIn("captured: ", p.read_text(encoding="utf-8"))

    def test_edit_event_does_not_stamp(self) -> None:
        p = self.write("A.md")
        self.run_hook({"tool_name": "Edit", "tool_input": {"file_path": str(p)}})
        self.assertEqual(p.read_text(encoding="utf-8"), NOTE)

    def test_write_without_path(self) -> None:
        self.run_hook({"tool_name": "Write", "tool_input": {}})

    def test_stamp_failure_is_swallowed(self) -> None:
        with mock.patch.object(mem, "resolve_memory_base", return_value=self.base), \
             mock.patch.object(mem, "stamp_written_note", side_effect=OSError("boom")):
            ptu.stamp_hand_written({"tool_input": {"file_path": "x"}})

    def test_no_memory_base(self) -> None:
        with mock.patch.object(mem, "resolve_memory_base", return_value=None):
            ptu.stamp_hand_written({"tool_input": {"file_path": "x"}})


class SessionStampTest(StampTestBase):
    SID = "1A2B3c4d-0000-4000-8000-000000000000"

    def test_short_session(self) -> None:
        self.assertEqual(mem.short_session({"session_id": self.SID}), "1a2b3c4d")
        for event in (None, {}, {"session_id": None}, {"session_id": "x"}, {"session_id": "../../etc"}):
            with self.subTest(event=event):
                self.assertIsNone(mem.short_session(event))

    def test_stamped_and_model_value_dropped(self) -> None:
        text = NOTE.replace("kind: gotcha", "kind: gotcha\nsession: invented")
        out = mem.stamp_learning(text, "2026-12-04", "desktop", "A.md", "1a2b3c4d")
        self.assertIn("machine: desktop\nsession: 1a2b3c4d\n---", out)
        self.assertNotIn("invented", out)

    def test_absent_without_session(self) -> None:
        self.assertNotIn("session:", mem.stamp_learning(NOTE, "2026-12-04", "desktop", "A.md"))

    def test_write_outputs(self) -> None:
        parsed = {"learning": {"write": True, "filename": "New-Note.md", "content": NOTE}}
        mem.write_outputs(parsed, self.base, "1a2b3c4d")
        self.assertIn("session: 1a2b3c4d", (self.base / "LEARNING" / "New-Note.md").read_text(encoding="utf-8"))

    def test_hand_written_through_the_hook(self) -> None:
        p = self.write("A.md")
        event = {"tool_name": "Write", "session_id": self.SID, "tool_input": {"file_path": str(p)}}
        with mock.patch.object(mem, "resolve_memory_base", return_value=self.base):
            ptu.stamp_hand_written(event)
        self.assertIn("session: 1a2b3c4d", p.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class ShellStampTest(StampTestBase):
    """Notes written from Bash/PowerShell."""

    def run_hook(self, event: dict) -> None:
        with mock.patch.object(mem, "resolve_memory_base", return_value=self.base), \
             mock.patch.object(mem, "read_transcript", return_value=None), \
             mock.patch.object(ptu.tempfile, "gettempdir", return_value=self.tmp.name), \
             mock.patch("sys.stdin", io.StringIO(json.dumps(event))):
            self.assertEqual(ptu.main(), 0)

    def test_bash_heredoc_stamps(self) -> None:
        p = self.write("Bash-Note.md")
        self.run_hook({"tool_name": "Bash", "tool_input": {"command": f'cat > "{p.parent}/Bash-Note.md" <<EOF\nx\nEOF'}})
        self.assertIn("captured: ", p.read_text(encoding="utf-8"))

    def test_powershell_stamps(self) -> None:
        p = self.write("Ps-Note.md")
        self.run_hook({"tool_name": "PowerShell", "tool_input": {"command": f"Set-Content -Path '{p.parent}\\Ps-Note.md' -Value x"}})
        self.assertIn("captured: ", p.read_text(encoding="utf-8"))

    def test_old_note_read_is_not_stamped(self) -> None:
        p = self.write("Old-Note.md")
        old = time.time() - 3600
        os.utime(p, (old, old))
        self.run_hook({"tool_name": "Bash", "tool_input": {"command": f"cat LEARNING/Old-Note.md"}})
        self.assertEqual(p.read_text(encoding="utf-8"), NOTE)

    def test_command_without_learning_ignored(self) -> None:
        p = self.write("Other.md")
        self.run_hook({"tool_name": "Bash", "tool_input": {"command": "cat Other.md"}})
        self.assertEqual(p.read_text(encoding="utf-8"), NOTE)

    def test_underscore_and_missing_names_ignored(self) -> None:
        p = self.write("_dedup.md")
        self.run_hook({"tool_name": "Bash", "tool_input": {"command": "ls LEARNING/_dedup.md LEARNING/Missing.md"}})
        self.assertEqual(p.read_text(encoding="utf-8"), NOTE)

    def test_no_memory_base(self) -> None:
        with mock.patch.object(mem, "resolve_memory_base", return_value=None):
            ptu.stamp_shell_written({"tool_input": {"command": "cat LEARNING/A.md"}})
