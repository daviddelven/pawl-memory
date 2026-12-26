"""Tests for the entities pointer and the stale WORK notice in hooks/session_start.py.
Plain functions: run with `python -m pytest tests/test_load_learning.py` (unittest does
not collect them)."""
import importlib.util
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "load_learning", Path(__file__).resolve().parents[1] / "hooks" / "session_start.py"
)
ll = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ll)


def test_no_entities_dir(tmp_path: Path) -> None:
    assert ll._entities_line(tmp_path) is None


def test_empty_entities_dir(tmp_path: Path) -> None:
    (tmp_path / "entities").mkdir()
    assert ll._entities_line(tmp_path) is None


def test_lists_page_names(tmp_path: Path) -> None:
    d = tmp_path / "entities"
    d.mkdir()
    for name in ("Postgres", "Tmux"):
        (d / f"{name}.md").write_text("x", encoding="utf-8")
    (d / "notes.txt").write_text("x", encoding="utf-8")
    line = ll._entities_line(tmp_path)
    assert line.endswith("(Postgres, Tmux)")  # notes.txt is not a page


def test_hard_cap(tmp_path: Path) -> None:
    d = tmp_path / "entities"
    d.mkdir()
    for i in range(60):
        (d / f"VeryLongEntityName{i:02d}.md").write_text("x", encoding="utf-8")
    line = ll._entities_line(tmp_path)
    assert ll._length(line) <= ll.ENTITIES_MAX
    assert line.endswith(" [...]")


def _work_file(work: Path, days_ago: int | None, topic: str) -> Path:
    prefix = "" if days_ago is None else f"{datetime.now() - timedelta(days=days_ago):%Y-%m-%d}-"
    path = work / f"{prefix}{topic}.md"
    path.write_text(f"STATUS: PENDING\nMACHINE: Any\nNEXT ACTION: do {topic}\n", encoding="utf-8")
    return path


def _session_start(base: Path) -> str:
    """Run the real hook against a temporary MEMORY folder and return what it injects."""
    env = {k: v for k, v in os.environ.items() if k != "MEMORY_CHILD"}
    env["PAWL_MEMORY_DIR"] = str(base)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(Path(ll.__file__))], env=env, input="",
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return proc.stdout


def test_no_stale_items_no_line() -> None:
    assert ll._stale_work_line([]) is None


def test_stale_line_counts_and_names_the_oldest(tmp_path: Path) -> None:
    stale = [_work_file(tmp_path, 40, "old"), _work_file(tmp_path, 20, "newer")]
    line = ll._stale_work_line(stale)
    oldest = f"{datetime.now() - timedelta(days=40):%Y-%m-%d}"
    assert line.startswith("Stale WORK (over 14 days, not listed): 2, ")
    assert f"oldest {oldest}" in line
    assert "review the oldest files" in line


def test_hook_lists_recent_and_counts_stale(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    _work_file(work, 1, "recent")
    _work_file(work, 30, "forgotten")
    out = _session_start(tmp_path)
    assert "do recent" in out
    assert "do forgotten" not in out
    assert "not listed): 1," in out


def test_hook_reports_stale_when_nothing_is_recent(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    _work_file(work, 30, "forgotten")
    out = _session_start(tmp_path)
    assert "ACTIVE WORK INDEX" not in out
    assert "not listed): 1," in out


def test_hook_silent_without_stale_items(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    _work_file(work, 1, "recent")
    assert "Stale WORK" not in _session_start(tmp_path)


def test_undated_file_stays_listed_not_stale(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    _work_file(work, None, "undated")
    out = _session_start(tmp_path)
    assert "do undated" in out
    assert "Stale WORK" not in out


def test_done_folder_is_not_counted(tmp_path: Path) -> None:
    done = tmp_path / "WORK" / "_done"
    done.mkdir(parents=True)
    _work_file(done, 30, "finished")
    assert "Stale WORK" not in _session_start(tmp_path)


def test_stale_line_survives_a_list_that_fills_the_budget(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    for i in range(300):
        _work_file(work, 1, f"recent-{i:03d}-{'x' * 60}")
    _work_file(work, 30, "forgotten")
    out = _session_start(tmp_path)
    assert ll._length(out) < 10_000
    assert "not listed): 1," in out


def test_updated_header_keeps_an_old_breadcrumb_live(tmp_path: Path) -> None:
    work = tmp_path / "WORK"
    work.mkdir()
    path = _work_file(work, 30, "AB1-Project")
    path.write_text(
        path.read_text(encoding="utf-8") + f"UPDATED: {datetime.now() - timedelta(days=2):%Y-%m-%d}\n",
        encoding="utf-8",
    )
    out = _session_start(tmp_path)
    assert "do AB1-Project" in out
    assert "Stale WORK" not in out


def test_updated_older_than_filename_does_not_age_it(tmp_path: Path) -> None:
    path = _work_file(tmp_path, 1, "x")
    path.write_text(path.read_text(encoding="utf-8") + "UPDATED: 2020-01-01\n", encoding="utf-8")
    assert ll._work_date(path) > datetime.now() - timedelta(days=2)


def test_malformed_updated_falls_back_to_filename(tmp_path: Path) -> None:
    path = _work_file(tmp_path, 30, "x")
    path.write_text(path.read_text(encoding="utf-8") + "UPDATED: yesterday\n", encoding="utf-8")
    assert ll._work_date(path) < datetime.now() - timedelta(days=14)
