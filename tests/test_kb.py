"""Tests for scripts/kb.py. Stdlib only: python3 -m unittest discover -s tests"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "kb", Path(__file__).resolve().parent.parent / "scripts" / "kb.py")
kb = importlib.util.module_from_spec(SPEC)
sys.modules["kb"] = kb  # dataclasses resolve annotations through sys.modules
SPEC.loader.exec_module(kb)  # type: ignore[union-attr]

TODAY = date(2026, 10, 18)


def note(topic: str, body: str, captured: str = "2026-10-01", status: str = "", crlf: bool = False) -> str:
    extra = f"status: {status}\n" if status else ""
    text = f"---\ntopic: {topic}\ntags: [x]\ncaptured: {captured}\n{extra}---\n\n# {topic}\n\n{body}\n"
    return text.replace("\n", "\r\n") if crlf else text


def session_lines(entrypoint: str, texts: list[str], title: str = "") -> str:
    recs = []
    if title:
        recs.append({"type": "ai-title", "aiTitle": title})
    for i, t in enumerate(texts):
        kind = "user" if i % 2 == 0 else "assistant"
        content: object = t if kind == "user" else [
            {"type": "text", "text": t},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},
            {"type": "thinking", "thinking": "hidden"},
        ]
        recs.append({"type": kind, "entrypoint": entrypoint,
                     "timestamp": f"2026-10-1{i % 9}T10:00:00Z", "message": {"content": content}})
    recs.append({"type": "user", "message": {"content": [
        {"type": "tool_result", "content": [{"type": "text", "text": "R" * 3000}]}]}})
    return "\n".join(json.dumps(r) for r in recs) + "\nnot json\n"


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mem = root / "MEMORY"
        (self.mem / "LEARNING").mkdir(parents=True)
        (self.mem / "entities").mkdir()
        self.sessions = root / "projects"
        (self.sessions / "proj").mkdir(parents=True)
        self.con = kb.connect(root / "db" / "kb.sqlite")

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.mem / rel
        p.write_bytes(text.encode("utf-8"))
        return p

    def ingest(self, full: bool = False) -> dict[str, int]:
        return kb.ingest(self.con, self.mem, self.sessions, full=full)


class ParsingTests(unittest.TestCase):
    def test_mask_secrets(self) -> None:
        raw = ("key sk-abcdefghijklmnopqrstuvwx and ghp_abcdefghijklmnopqrstuv1234 "
               "Bearer abcdefghijklmnopqrstuvwxyz123 password: hunter22x token = 'abcdef123' "
               "aas_et/abcdefghijklmnopqrstuvwxyz0123 keep None\n"
               "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----")
        out = kb.mask_secrets(raw)
        for leaked in ("sk-abc", "ghp_abc", "hunter22x", "abcdef123", "aas_et/abc", "AAAA"):
            self.assertNotIn(leaked, out)
        self.assertIn("password: [MASKED]", out)
        self.assertIn("keep None", out)

    def test_frontmatter_crlf_and_missing(self) -> None:
        meta, body = kb.split_frontmatter(note("T", "body", crlf=True))
        self.assertEqual(meta["captured"], "2026-10-01")
        self.assertIn("body", body)
        self.assertEqual(kb.split_frontmatter("no frontmatter")[0], {})
        self.assertEqual(kb.split_frontmatter("---\nunclosed")[0], {})

    def test_iso_date_and_heading(self) -> None:
        self.assertEqual(kb.iso_date("2026-10-18T21:00:00Z"), "2026-10-18")
        self.assertIsNone(kb.iso_date("unknown"))
        self.assertIsNone(kb.iso_date(None))
        self.assertIsNone(kb.first_heading("no heading"))

    def test_learning_rows(self) -> None:
        r = kb.learning_rows(Path("X-Note.md"), note("Topic", "b", status="superseded"))[0]
        self.assertEqual((r.source, r.title, r.ts, r.superseded), ("learning", "Topic", "2026-10-01", 1))
        self.assertIn("X-Note", r.content)
        fallback = kb.learning_rows(Path("Bare.md"), "# Heading only\ntext")[0]
        self.assertEqual((fallback.title, fallback.ts), ("Heading only", None))

    def test_entity_rows_split_by_section(self) -> None:
        text = "---\nentity: E\ncompiled: 2026-10-18\n---\n\n# E\nintro\n\n## A\none\n\n## B\ntwo\n"
        rows = kb.entity_rows(Path("E.md"), text)
        self.assertEqual([r.title for r in rows], ["E > E", "E > A", "E > B"])
        self.assertTrue(all(r.ts == "2026-10-18" for r in rows))

    def test_session_rows_and_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            p.write_text(session_lines("cli", ["first question " + "q" * 3000, "answer sk-abcdefghijklmnopqrstuvwx",
                                              "second"], title="My title"), encoding="utf-8")
            self.assertEqual(kb.session_entrypoint(p), "cli")
            rows = kb.session_rows(p)
            self.assertGreater(len(rows), 1)
            joined = "\n".join(r.content for r in rows)
            self.assertIn("[tool Bash]", joined)
            self.assertNotIn("hidden", joined)
            self.assertNotIn("sk-abc", joined)
            self.assertNotIn("R" * 1600, joined)
            self.assertEqual(rows[0].title, "My title")
            untitled = Path(d) / "u.jsonl"
            untitled.write_text(session_lines("cli", ["hello there"]), encoding="utf-8")
            self.assertTrue(kb.session_rows(untitled)[0].title.startswith("hello"))
            empty = Path(d) / "e.jsonl"
            empty.write_text('{"type":"mode"}\n', encoding="utf-8")
            self.assertEqual(kb.session_rows(empty), [])
            self.assertIsNone(kb.session_entrypoint(empty))
            broken = Path(d) / "b.jsonl"
            broken.write_text('{"type":"user", broken\n', encoding="utf-8")
            self.assertIsNone(kb.session_entrypoint(broken))

    def test_content_text_ignores_odd_shapes(self) -> None:
        self.assertEqual(list(kb._content_text(None)), [])
        self.assertEqual(list(kb._content_text(["str", {"type": "image"}])), [])


class IngestTests(Fixture):
    def test_incremental_ingest(self) -> None:
        a = self.write("LEARNING/A-Note.md", note("Alpha", "tmux paste duplication"))
        self.write("LEARNING/INDEX.md", "index is skipped")
        self.write("entities/E.md", "---\nentity: E\ncompiled: 2026-10-18\n---\n\n## S\nbody\n")
        (self.sessions / "proj" / "h.jsonl").write_text(session_lines("cli", ["human session"]), encoding="utf-8")
        (self.sessions / "proj" / "p.jsonl").write_text(session_lines("sdk-cli", ["evaluator"]), encoding="utf-8")

        first = self.ingest()
        self.assertEqual((first["indexed"], first["skipped_sdk"]), (3, 1))
        self.assertEqual(self.ingest()["indexed"], 0)  # nothing moved

        os.utime(a, (time.time() + 5, time.time() + 5))  # mtime moved, content same
        (self.sessions / "proj" / "p.jsonl").write_text(session_lines("sdk-cli", ["evaluator 2"]), encoding="utf-8")
        self.assertEqual(self.ingest()["indexed"], 0)

        a.write_text(note("Alpha", "changed text"), encoding="utf-8")
        self.assertEqual(self.ingest()["indexed"], 1)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM docs WHERE path=?", (str(a),)).fetchone()[0], 1)

        a.unlink()
        self.assertEqual(self.ingest()["removed"], 1)
        self.assertEqual(self.ingest(full=True)["indexed"], 2)

    def test_missing_sources(self) -> None:
        self.assertEqual(kb.ingest(self.con, None, Path(self.tmp.name) / "nope")["indexed"], 0)


class SearchTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.write("LEARNING/New.md", note("Fresh fix", "tmux paste duplication fix", captured="2026-10-10"))
        self.write("LEARNING/Old.md", note("Old fix", "tmux paste duplication fix", captured="2025-01-01"))
        self.write("LEARNING/Dead.md", note("Dead fix", "tmux paste duplication fix",
                                            captured="2026-10-10", status="superseded"))
        (self.sessions / "proj" / "h.jsonl").write_text(
            session_lines("cli", ["tmux paste duplication in session"] * 3), encoding="utf-8")
        self.ingest()

    def test_query_building(self) -> None:
        self.assertEqual(kb.fts_query('tmux "paste" a tmux'), '"tmux" OR "paste"')
        self.assertIsNone(kb.fts_query("a ! ?"))
        self.assertEqual(kb.search(self.con, "!"), [])

    def test_recency(self) -> None:
        self.assertAlmostEqual(kb.recency_factor("2026-10-18", TODAY), 1.0)
        self.assertLess(kb.recency_factor("2025-01-01", TODAY), kb.recency_factor("2026-10-01", TODAY))
        self.assertEqual(kb.recency_factor(None, TODAY), kb.recency_factor("bad", TODAY))

    def test_ranking(self) -> None:
        hits = kb.search(self.con, "tmux paste duplication", today=TODAY)
        titles = [h.title for h in hits]
        self.assertEqual(titles[0], "Fresh fix")
        # Superseded loses to a live note of the same date but stays listed and flagged;
        # at 0.8 it may outrank a much older live note ("Old fix"), which is intended.
        self.assertLess(titles.index("Fresh fix"), titles.index("Dead fix"))
        self.assertTrue(hits[titles.index("Dead fix")].superseded)
        self.assertEqual(len([h for h in hits if h.source == "session"]), 1)  # one hit per file

    def test_exact_older_note_beats_recent_loose_matches(self) -> None:
        # Regression for RRF_K=60: a six-month-old note matching every query word fell
        # below nine notes from yesterday that matched one word each.
        self.write("LEARNING/Exact.md", note("Exact", "gimbal torque calibration procedure",
                                             captured="2026-04-21"))
        for i in range(9):
            self.write(f"LEARNING/Loose{i}.md", note(f"Loose {i}", f"calibration of thing {i}",
                                                     captured="2026-10-17"))
        self.ingest()
        titles = [h.title for h in kb.search(self.con, "gimbal torque calibration", today=TODAY)]
        self.assertIn("Exact", titles[:3])

    def test_filters(self) -> None:
        only = kb.search(self.con, "tmux", source="session", today=TODAY)
        self.assertTrue(only and all(h.source == "session" for h in only))
        self.assertEqual(kb.search(self.con, "tmux", source="entity", today=TODAY), [])
        recent = kb.search(self.con, "tmux", after="2026-01-01", source="learning", today=TODAY)
        self.assertNotIn("Old fix", [h.title for h in recent])

    def test_output(self) -> None:
        hits = kb.search(self.con, "tmux", today=TODAY)
        self.assertIn("[SUPERSEDED]", kb.format_hits(hits))
        self.assertIn("No match", kb.format_hits([]))
        self.assertIn("learning 3", kb.header(self.con))

    def test_weak_match(self) -> None:
        self.write("LEARNING/Rare.md", note("Rare", "tmux wezterm keys", captured="2025-01-01"))
        self.ingest()
        strong = kb.search(self.con, "tmux paste", today=TODAY)
        self.assertIsNone(kb.weak_match(self.con, "tmux paste", strong))
        self.assertIsNone(kb.weak_match(self.con, "tmux", kb.search(self.con, "tmux", today=TODAY)))
        self.assertIsNone(kb.weak_match(self.con, "tmux zzqx", []))
        # The rare word lives only in a note the date filter removes: only "tmux" is left.
        filtered = kb.search(self.con, "tmux wezterm", after="2026-01-01", today=TODAY)
        warning = kb.weak_match(self.con, "tmux wezterm", filtered)
        self.assertIn("Weak match", warning or "")
        self.assertNotIn("Not in the index", warning or "")
        unknown = kb.weak_match(self.con, "tmux zzqx", kb.search(self.con, "tmux zzqx", today=TODAY))
        self.assertIn("Not in the index: zzqx", unknown or "")
        self.assertNotIn("rarest word", unknown or "")  # absent from the index: one message, not two

    def test_weak_match_rarest_word(self) -> None:
        # Common words alone pass the coverage bar; the rare word sits only in a filtered-out note.
        self.write("LEARNING/Rare.md", note("Rare", "wezterm", captured="2025-01-01"))
        for i in range(6):
            self.write(f"LEARNING/Filler{i}.md", note(f"Filler {i}", "unrelated text", captured="2026-10-01"))
        self.ingest()
        query = "tmux paste duplication fix wezterm"
        hits = kb.search(self.con, query, after="2026-01-01", today=TODAY)
        terms = kb.query_terms(query)
        rows = self.con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        df = {t: self.con.execute("SELECT COUNT(*) FROM docs_fts WHERE docs_fts MATCH ?",
                                  (f'"{t}"',)).fetchone()[0] for t in terms}
        idf = {t: math.log((rows + 1) / (df[t] + 1)) for t in terms}
        coverage = max(sum(idf[t] for t in terms if self.con.execute(
            "SELECT 1 FROM docs_fts WHERE docs_fts MATCH ? AND rowid = ?", (f'"{t}"', h.rowid)).fetchone())
            for h in hits[:kb.WEAK_TOP]) / sum(idf.values())
        self.assertGreaterEqual(coverage, kb.WEAK_COVERAGE)  # the coverage rule alone stays silent
        warning = kb.weak_match(self.con, query, hits)
        self.assertIn("None of them contains the rarest word: wezterm", warning or "")
        self.assertNotIn("Not in the index", warning or "")


class CliTests(Fixture):
    def test_main_commands(self) -> None:
        self.write("LEARNING/N.md", note("Gamma", "wezterm keys"))
        env = {"PAWL_MEMORY_DB": str(Path(self.tmp.name) / "cli.sqlite"), "PAWL_MEMORY_SESSIONS": str(self.sessions)}
        with mock.patch.dict(os.environ, env), mock.patch.object(kb, "default_memory_base", return_value=self.mem):
            for argv, expect in ((["ingest"], "ingest: 1 files"), (["stats"], "kb: 1 rows"),
                                 (["search", "wezterm"], "Gamma"), (["search", "zzz", "--no-ingest"], "No match"),
                                 (["search", "wezterm qqzz", "--no-ingest"], "Weak match")):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(kb.main(argv), 0)
                self.assertIn(expect, buf.getvalue())
        with mock.patch.dict(os.environ, env), mock.patch.object(kb, "default_memory_base", return_value=None):
            with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()) as err:
                kb.main(["stats"])
            self.assertIn("MEMORY not found", err.getvalue())

    def test_default_paths(self) -> None:
        with mock.patch.dict(os.environ, {"PAWL_MEMORY_DB": "/x/kb.sqlite"}):
            self.assertEqual(kb.default_db_path(), Path("/x/kb.sqlite"))
        # clear=True drops USERPROFILE too, so each OS gets the variable its branch reads.
        if os.name == "nt":
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": "/data"}, clear=True):
                self.assertEqual(kb.default_db_path(), Path("/data/pawl-memory/kb.sqlite"))
        else:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/data"}, clear=True):
                self.assertEqual(kb.default_db_path(), Path("/data/pawl-memory/kb.sqlite"))
        with mock.patch.dict(os.environ, {"PAWL_MEMORY_SESSIONS": "/s"}):
            self.assertEqual(kb.default_sessions_dir(), Path("/s"))
        with mock.patch.dict(os.environ, {"PAWL_MEMORY_DIR": str(self.mem)}):
            self.assertEqual(kb.default_memory_base(), self.mem)


if __name__ == "__main__":
    unittest.main()
