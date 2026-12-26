#!/usr/bin/env python3
"""learning_index.py - regenerate LEARNING/INDEX.md and the state session_start.py reads.

Notes are grouped by `domain:` (closed list in hooks/vocabulary.py), then by filename prefix.
A note without a valid domain falls back to the one its prefix implies, else "Unsorted".

Usage: python scripts/learning_index.py [--dry-run] [--oversized] [--record-pass]
"""

from __future__ import annotations

import argparse
import json
from datetime import date
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import memory_common as mem  # noqa: E402
import vocabulary as vocab  # noqa: E402

MIN_CLUSTER = 3          # below this a topic reads as noise in the summary
OTHER = "Unsorted"
TITLE_MAX = 110
LINE_CAP = 30            # content lines a LEARNING note should not exceed
STATE = ".curation.json"  # last curation pass, read by hooks/session_start.py
INDEX_STATE = ".index.json"  # written on every run: what INDEX.md covers, and the
                             # newest patterns BY `captured:`. The SessionStart hook
                             # reads it instead of opening every note.
RECENT_IN_STATE = 15
DRIFT_FILES = 250        # new notes since the last pass that make a pass worth proposing
DRIFT_DAYS = 30          # ... or days since it, whichever trips first


def resolve_learning_dir() -> Path | None:
    """LEARNING/ in the configured memory directory, or None."""
    base = mem.resolve_memory_base()
    path = base / "LEARNING" if base else None
    return path if path and path.is_dir() else None


def title_of(path: Path) -> tuple[str, int, str, str]:
    """First heading (or first non-empty line), content line count, capture date and domain.

    The date comes from `captured:`, never from mtime, which cloud sync rewrites. Frontmatter and
    blank lines are not counted: the cap bounds what a session has to read.
    """
    title = ""
    lines = 0
    in_front = False
    superseded = False
    hypothesis = False
    captured = ""
    domain = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, raw in enumerate(fh):
                s = raw.strip()
                if i == 0 and s == "---":
                    in_front = True
                    continue
                if in_front:
                    # Guard an unterminated block: past 40 lines it is not frontmatter.
                    if s == "---" or i >= 40:
                        in_front = False
                    elif s.lower().startswith("status: superseded"):
                        # The whole point of annotating in place instead of archiving is
                        # that a reader sees the state without opening the file.
                        superseded = True
                    elif s.lower().startswith("status: hypothesis"):
                        hypothesis = True
                    elif s.lower().startswith("captured:"):
                        captured = s.split(":", 1)[1].strip()
                    elif s.lower().startswith("domain:"):
                        domain = vocab.clean(s.split(":", 1)[1])
                    continue
                if s:
                    lines += 1
                if title:
                    continue
                if s.startswith(">"):
                    # A staleness banner (`> **Superseded.** ...`) is an annotation, not
                    # the note's subject.
                    continue
                if i < 20 and s.startswith("#") and s.lstrip("#").strip():
                    title = s.lstrip("#").strip()
                elif i < 20 and s and not s.startswith("---") and ":" not in s[:12]:
                    title = s
    except Exception:
        return "", 0, "", ""
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX].rstrip() + " [...]"
    if superseded:
        title = "[superseded] " + title
    elif hypothesis:
        title = "[hypothesis] " + title
    if domain not in vocab.DOMAINS:
        domain = vocab.domain_for_filename(path.name) or ""
    return title, lines, captured, domain


def build(learning_dir: Path) -> tuple[str, dict[str, int], dict[str, int], list[str],
                                      list[tuple[str, str, str]]]:
    """Return (index markdown, prefix counts, domain counts, files over the line cap, capture log).

    The capture log is (captured, name, title) for every pattern, newest first, and is
    what feeds RECENT in the state file.
    """
    # domain -> prefix key -> [(name, title)]
    tree: dict[str, dict[str, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
    display: dict[str, str] = {}
    prefix_counts: dict[str, int] = defaultdict(int)
    oversized: list[str] = []
    dated: list[tuple[str, str, str]] = []
    for path in sorted(learning_dir.glob("*.md")):
        if path.name == "INDEX.md":
            continue
        token = path.stem.split("-")[0]
        key = token.casefold()
        display.setdefault(key, token)
        title, lines, captured, domain = title_of(path)
        if lines > LINE_CAP:
            oversized.append(f"{path.name} ({lines} lines)")
        tree[domain or OTHER][key].append((path.name, title))
        prefix_counts[key] += 1
        dated.append((captured, path.name, title))

    domain_counts = {d: sum(len(v) for v in groups.values()) for d, groups in tree.items()}
    total = sum(domain_counts.values())
    # Unlabelled notes sort last whatever their size: they are the curation backlog.
    order = sorted(domain_counts, key=lambda d: (d == OTHER, -domain_counts[d], d))
    out = [
        "# LEARNING index",
        "",
        f"{total} patterns in {len(domain_counts)} domains. Grouped by `domain:` (closed list "
        "in hooks/vocabulary.py), then by filename prefix. "
        "Generated by `scripts/learning_index.py`; do not edit by hand.",
        "",
        "## Domains",
        "",
    ]
    for domain in order:
        groups = tree[domain]
        out.append(f"### {domain} ({domain_counts[domain]})")
        out.append("")
        big = sorted((k for k in groups if len(groups[k]) >= MIN_CLUSTER),
                     key=lambda k: (-len(groups[k]), k))
        small = sorted(k for k in groups if len(groups[k]) < MIN_CLUSTER)
        for key in big:
            out.append(f"#### {display[key]} ({len(groups[key])})")
            out.append("")
            for name, title in sorted(groups[key]):
                out.append(f"- `{name}`{': ' + title if title else ''}")
            out.append("")
        if small:
            if big:
                out.append(f"#### {OTHER} ({sum(len(groups[k]) for k in small)})")
                out.append("")
            for key in small:
                for name, title in sorted(groups[key]):
                    out.append(f"- `{name}`{': ' + title if title else ''}")
            out.append("")
    dated.sort(key=lambda e: (e[0], e[1]), reverse=True)
    return ("\n".join(out), {display[k]: v for k, v in prefix_counts.items()}, domain_counts,
            oversized, dated)


def drift(learning_dir: Path, total: int, oversized: int) -> tuple[str, bool]:
    """One line on how far the corpus has moved since the last curation pass, and whether a
    threshold tripped. session_start.py repeats the reminder when it did.
    """
    state = read_state(learning_dir)
    if not state:
        return ("No curation pass recorded. Run this with --record-pass after one.", True)
    since = total - int(state.get("files", 0))
    try:
        days = (date.today() - date.fromisoformat(state["last_pass"])).days
    except (KeyError, ValueError):
        days = -1
    tripped = since >= DRIFT_FILES or days >= DRIFT_DAYS
    return (f"Since the {state['last_pass']} curation pass: {since:+d} notes, {days} days, "
            f"{oversized} over the {LINE_CAP}-line cap.", tripped)


def read_state(learning_dir: Path) -> dict:
    try:
        return json.loads((learning_dir / STATE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--oversized", action="store_true",
                        help=f"list the patterns over the {LINE_CAP}-line cap and exit")
    parser.add_argument("--record-pass", action="store_true",
                        help="record today as a curation pass (resets the drift counter)")
    args = parser.parse_args()

    learning_dir = resolve_learning_dir()
    if not learning_dir:
        print("LEARNING directory not found.", file=sys.stderr)
        return 1

    text, counts, domain_counts, oversized, dated = build(learning_dir)

    if args.oversized:
        # Reported, never auto-trimmed: cutting a pattern to 30 lines loses the tail, and
        # which lines are worth keeping is a judgement call per file.
        print(f"{len(oversized)} of {sum(counts.values())} patterns over the {LINE_CAP}-line cap:")
        for entry in sorted(oversized, key=lambda e: -int(e.rsplit("(", 1)[1].split()[0])):
            print(" ", entry)
        return 0

    target = learning_dir / "INDEX.md"
    if args.dry_run:
        print(f"[DryRun] Would write {target} ({len(text)} chars)")
    else:
        target.write_text(text, encoding="utf-8")
        print(f"Written: {target} ({len(text)} chars)")
        (learning_dir / INDEX_STATE).write_text(json.dumps({
            "generated": date.today().isoformat(),
            "files": sum(counts.values()),
            # Read by hooks/session_start.py for the SessionStart "Domains:" line.
            "domains": dict(sorted(domain_counts.items(), key=lambda kv: -kv[1])),
            "recent": [{"name": n, "captured": c, "title": t}
                       for c, n, t in dated[:RECENT_IN_STATE]],
        }, indent=1), encoding="utf-8")
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:10]
    print("Patterns:", sum(counts.values()), "| domains:", len(domain_counts),
          "| prefixes:", len(counts))
    print("Top:", ", ".join(f"{k} {v}" for k, v in top))
    print(f"Over the {LINE_CAP}-line cap: {len(oversized)}")
    total = sum(counts.values())
    if args.record_pass and not args.dry_run:
        (learning_dir / STATE).write_text(json.dumps(
            {"last_pass": date.today().isoformat(), "files": total}, indent=1), encoding="utf-8")
        print(f"Curation pass recorded: {date.today().isoformat()}, {total} files.")
    else:
        line, tripped = drift(learning_dir, total, len(oversized))
        print(("CURATION DUE. " if tripped else "") + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
