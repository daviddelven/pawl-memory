#!/usr/bin/env python3
"""SessionStart hook: inject a compact index of WORK/ and LEARNING/.

Progressive disclosure: only filenames, titles and next actions go in, never whole files.
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402

# Claude Code caps hook output at 10,000 characters; above that the model only gets a
# 2KB preview plus a file path, which silently hid the WORK index once LEARNING grew.
BUDGET = 9000
RESERVE_AFTER_WORK = 1500
# Entities line: one pointer to MEMORY/entities/, hard-capped so it can never push
# WORK out (WORK is added first) nor the RULES line (its cap is in the reserve).
ENTITIES_MAX = 250
RESERVE_AFTER_LEARNING = 400 + ENTITIES_MAX
RECENT_LEARNING = 10
NEXT_ACTION_MAX = 160
# Curation drift. Mirrors scripts/learning_index.py, which writes LEARNING/.curation.json
# on a pass; this hook only reads it. Thresholds: whichever trips first.
CURATION_STATE = ".curation.json"
DRIFT_FILES = 250
DRIFT_DAYS = 30
# What INDEX.md covers plus the newest patterns by `captured:`, written by
# scripts/learning_index.py on every run. Dates here are the capture dates; mtimes on
# this corpus are not usable (see _work_date).
INDEX_STATE = ".index.json"


def _length(text):
    # JavaScript string length: characters outside the BMP (emoji) count as two.
    return len(text.encode("utf-16-le")) // 2


class _Budget:
    def __init__(self, limit):
        self.limit = limit
        self.lines = []
        self.used = 0

    def add(self, line):
        cost = _length(line) + 1
        if self.used + cost > self.limit:
            return False
        self.lines.append(line)
        self.used += cost
        return True

    def add_many(self, lines, reserve=0):
        shown = 0
        for line in lines:
            if self.used + _length(line) + 1 > self.limit - reserve:
                break
            self.add(line)
            shown += 1
        return shown

    def text(self):
        return "\n".join(self.lines)


def _work_date(md_path):
    """The day a WORK item was last written: its filename date or its `UPDATED:` header.

    Not the mtime: cloud sync rewrites mtimes, and one resync would make the whole backlog look
    current. A file without a date prefix counts as current, so it is shown and not dropped.
    """
    try:
        created = datetime.strptime(md_path.name[:10], "%Y-%m-%d")
    except (ValueError, IndexError):
        created = datetime.now()
    updated = _updated_header(md_path)
    return max(created, updated) if updated else created


def _updated_header(md_path):
    """The `UPDATED:` date in the first 8 lines of a breadcrumb, or None."""
    try:
        with md_path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(8):
                line = fh.readline()
                if not line:
                    break
                if line.startswith("UPDATED:"):
                    return datetime.strptime(line[len("UPDATED:"):].strip()[:10], "%Y-%m-%d")
    except (OSError, ValueError):
        return None
    return None


def _stale_work_line(stale):
    """One line counting the WORK items past the window, or None.

    They stay out of the list so a backlog cannot crowd the context, but they are still
    pending: without this line they would vanish on their 15th day.
    """
    if not stale:
        return None
    oldest = min(_work_date(p) for p in stale)
    return (
        f"Stale WORK (over 14 days, not listed): {len(stale)}, oldest {oldest:%Y-%m-%d}. "
        "Still pending: review the oldest files in WORK/."
    )


def _work_line(md_path):
    try:
        with md_path.open("r", encoding="utf-8") as fh:
            head = [next(fh, "") for _ in range(8)]
    except Exception:
        head = []
    st = mc = nx = None
    for line in head:
        s = line.strip()
        if st is None and s.startswith("STATUS:"):
            st = s[len("STATUS:"):].strip()
        elif mc is None and s.startswith("MACHINE:"):
            mc = s[len("MACHINE:"):].strip()
        elif nx is None and s.startswith("NEXT ACTION:"):
            nx = s[len("NEXT ACTION:"):].strip()
    nx = nx or "(see file)"
    if len(nx) > NEXT_ACTION_MAX:
        nx = nx[:NEXT_ACTION_MAX] + " [...]"
    return f"- {md_path.name} [{st or '?'} / {mc or '?'}] NEXT: {nx}"


def _topic_counts(files, minimum=3, limit=40):
    """Filename-prefix topic map: 'Tmux-*' -> ('Tmux', 67). Case-folded.

    A bare count tells the session nothing about what it could look up.
    """
    counts = {}
    display = {}
    for f in files:
        token = f.stem.split("-")[0]
        key = token.casefold()
        counts[key] = counts.get(key, 0) + 1
        display.setdefault(key, token)
    ranked = sorted(((display[k], n) for k, n in counts.items() if n >= minimum),
                    key=lambda kv: (-kv[1], kv[0].casefold()))
    return ranked[:limit]


def _kb_script():
    """scripts/kb.py in the checkout this hook runs from, or None."""
    p = Path(__file__).resolve().parent.parent / "scripts" / "kb.py"
    return p if p.is_file() else None


def _entities_line(base):
    """One capped line naming the compiled entity pages, or None if there are none.

    The pages never go in: one page alone can be larger than the whole budget.
    """
    entities_dir = base / "entities"
    if not entities_dir.is_dir():
        return None
    names = sorted(p.stem for p in entities_dir.glob("*.md"))
    if not names:
        return None
    # Relative path: the LEARNING Dir line above already gives the memory root, and a
    # full path would eat the cap that the page names need.
    line = ("Entities (compiled current state; read the page for the topic before its "
            f"LEARNING notes, it outranks them): entities/ next to the LEARNING Dir ({', '.join(names)})")
    if _length(line) > ENTITIES_MAX:
        line = line[:ENTITIES_MAX - 6] + " [...]"
    return line


def _read_json(path):
    """A state file written by scripts/learning_index.py, or {} if absent or broken."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _curation_line(learning_dir, total):
    """One line, only when the corpus has drifted enough to be worth a curation pass.

    Silent below the thresholds: a reminder in every session would be ignored.
    """
    state = _read_json(learning_dir / CURATION_STATE)
    try:
        last = datetime.strptime(state["last_pass"], "%Y-%m-%d").date()
        since = total - int(state["files"])
    except Exception:
        return ""
    days = (datetime.now().date() - last).days
    if since < DRIFT_FILES and days < DRIFT_DAYS:
        return ""
    return (f"CURATION DUE: {since:+d} notes and {days} days since the {state['last_pass']} pass. "
            "Run scripts/learning_index.py --oversized and propose a pass; record it with "
            "--record-pass.")


def main():
    # Guard: inside a child `claude -p` spawned by a capture hook, do nothing.
    if os.environ.get("MEMORY_CHILD") == "1":
        return 0

    base = mem.resolve_memory_base()
    if not base or not base.is_dir():
        print("Memory: MEMORY directory not found. Skipping context injection.")
        return 0

    # Health telemetry: single-line, overwrites. Stale timestamp => hook stopped firing.
    try:
        (base / ".hooklog").write_text(
            f"{datetime.now():%Y-%m-%d %H:%M:%S} SessionStart fired; base={base}\n",
            encoding="utf-8",
        )
    except Exception:
        pass

    out = _Budget(BUDGET)

    # --- Active WORK first: it is the part the session must act on ---
    work_dir = base / "WORK"
    if work_dir.is_dir():
        cutoff = datetime.now() - timedelta(days=14)
        all_work = list(work_dir.glob("*.md"))
        files = [p for p in all_work if _work_date(p) >= cutoff]
        files.sort(key=_work_date, reverse=True)
        stale_line = _stale_work_line([p for p in all_work if _work_date(p) < cutoff])
        if files:
            out.add(
                f"=== ACTIVE WORK INDEX ({len(files)} file(s) - read any IN FULL by path before acting on it) ==="
            )
            out.add(f"Dir: {work_dir}")
            out.add(
                f"Pending WORK items: {len(files)}. Mention them in the first reply: the full list "
                "if the user opened with a greeting, a one-line offer if they opened with a task."
            )
            lines = [_work_line(f) for f in files]
            shown = out.add_many(lines, reserve=RESERVE_AFTER_WORK)
            if shown < len(lines):
                out.add(f"- (+{len(lines) - shown} more not listed: list the Dir above, newest first)")
        if stale_line:
            out.add(stale_line)

    # --- LEARNING: topic map + how to search, never the full listing ---
    learning_dir = base / "LEARNING"
    if learning_dir.is_dir():
        files = [f for f in learning_dir.glob("*.md") if f.name != "INDEX.md"]
        if files:
            index = learning_dir / "INDEX.md"
            out.add("")
            out.add(f"=== LEARNING ({len(files)} patterns, not listed) ===")
            out.add(f"Dir: {learning_dir}")
            state = _read_json(learning_dir / INDEX_STATE)
            if index.is_file():
                # More files on disk than the index covers means the capture hook wrote
                # patterns it does not list; say so rather than let the session trust it.
                # Counted, not stat()ed: cloud sync rewrites mtimes.
                covered = int(state.get("files", -1))
                stale = "" if covered == len(files) else " [stale: run scripts/learning_index.py]"
                out.add(f"Full index (one line per pattern, grouped by topic): {index}{stale}")
            kb = _kb_script()
            if kb:
                py = "python" if os.name == "nt" else "python3"  # readable, and on PATH in the hook setup
                out.add(
                    f'Before a non-trivial task, search first: {py} "{kb}" search "<distinctive words>" '
                    "(LEARNING + entities/ + this machine's sessions; hits are pointers, open the "
                    "original). If it misses twice, use the topic map below, the index, or grep the dir."
                )
            else:
                out.add(
                    "Before a non-trivial task, look for it in the topic map below, then read the "
                    "index or grep the dir (ls | grep -i <topic>, grep -ril <term>) and open matches."
                )
            # Two levels: the closed `domain:` facet from the index state, then the
            # filename-prefix map as the tool level under it (grep still works on prefixes).
            domains = state.get("domains") or {}
            if domains:
                out.add("Domains: " + ", ".join(f"{d} {n}" for d, n in domains.items()))
            topics = _topic_counts(files)
            if topics:
                out.add("Topics: " + ", ".join(f"{name} {n}" for name, n in topics))
            # Newest by `captured:`, precomputed by scripts/learning_index.py. Sorting by
            # mtime here ranked the last sync, not the last lesson.
            recent = state.get("recent") or []
            if recent:
                out.add("Most recent:")
                out.add_many(
                    [f"- {e['name']} ({e.get('captured') or '?'}): {e.get('title') or ''}".rstrip()
                     for e in recent[:RECENT_LEARNING]],
                    reserve=RESERVE_AFTER_LEARNING,
                )
            entities = _entities_line(base)
            if entities:
                out.add(entities)
            drift = _curation_line(learning_dir, len(files))
            if drift:
                out.add(drift)

    # --- Rules: where the on-demand ones live ---
    ondemand_dir = Path.home() / ".claude" / "rules-ondemand"
    if ondemand_dir.is_dir():
        names = sorted(p.stem for p in ondemand_dir.glob("*.md"))
        if names:
            out.add("")
            out.add(
                "=== RULES === ~/.claude/rules/ is already loaded in full. Not auto-loaded, read when "
                f"a loaded rule points to them: ~/.claude/rules-ondemand/ ({', '.join(names)})"
            )

    ctx = out.text() or "Memory: No LEARNING or active WORK files found."
    payload = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Never let a hook failure surface as an error to Claude Code.
        sys.exit(0)
