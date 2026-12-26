#!/usr/bin/env python3
"""PostToolUse hook: capture LEARNING during long turns, at most once every 10 minutes.

Also stamps `captured`, `machine` and `session` on LEARNING notes the session wrote itself,
with the Write tool or from a shell command. That step is not debounced. No stdout.
"""

import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402

TRIGGER_TOOLS = {"Write", "Edit", "Bash", "PowerShell", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
# A shell-written note counts as "just written" if its mtime is this recent. Keeps a command
# that only reads an old unstamped note (cat, grep) from stamping it with this host.
SHELL_WRITE_WINDOW_S = 120
_NOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\.md\b")
DEBOUNCE_MINUTES = 10


def stamp_hand_written(event: dict) -> None:
    """Stamp a LEARNING note written with the Write tool. Edit is left out on purpose: an
    edited note without `captured` may come from another machine, so stamping this one would
    invent its origin.
    """
    path = (event.get("tool_input") or {}).get("file_path")
    if not path:
        return
    base = mem.resolve_memory_base()
    if not base:
        return
    try:
        mem.stamp_written_note(path, base, mem.short_session(event))
    except Exception:
        pass


def stamp_shell_written(event: dict) -> None:
    """Stamp LEARNING notes that a shell command names and has just written.

    Only notes modified in the last SHELL_WRITE_WINDOW_S seconds are touched, so reading an old
    unstamped note does not invent this machine as its origin.
    """
    command = (event.get("tool_input") or {}).get("command") or ""
    if "LEARNING" not in command:
        return
    base = mem.resolve_memory_base()
    if not base:
        return
    now = time.time()
    session = mem.short_session(event)
    for name in set(_NOTE_NAME.findall(command)):
        path = Path(base) / "LEARNING" / name
        try:
            if now - path.stat().st_mtime > SHELL_WRITE_WINDOW_S:
                continue
            mem.stamp_written_note(path, base, session)
        except Exception:
            continue


def main():
    event = mem.read_stdin_event()
    if not event:
        return 0
    if event.get("tool_name") not in TRIGGER_TOOLS:
        return 0

    # Hand-written LEARNING notes get the same captured/machine stamp as evaluator
    # notes. Runs before the debounce, which only throttles the evaluator call.
    if event.get("tool_name") == "Write":
        stamp_hand_written(event)
    elif event.get("tool_name") in SHELL_TOOLS:
        stamp_shell_written(event)

    # Debounce: max once per DEBOUNCE_MINUTES.
    debounce = Path(tempfile.gettempdir()) / "post-tool-memory-last-run.txt"
    now = datetime.now()
    if debounce.exists():
        try:
            last = datetime.fromisoformat(debounce.read_text(encoding="utf-8").strip())
            if (now - last).total_seconds() < DEBOUNCE_MINUTES * 60:
                return 0
        except Exception:
            pass
    try:
        debounce.write_text(now.isoformat(), encoding="utf-8")
    except Exception:
        pass

    base = mem.resolve_memory_base()
    if not base:
        return 0

    messages = mem.read_transcript(event.get("transcript_path"))
    if not messages:
        return 0

    last_content, context_str = mem.last_and_context(messages)
    if not last_content:
        return 0

    prompt = mem.build_eval_prompt(last_content, context_str, f"{now:%Y-%m-%d}", mode="learning")
    parsed = mem.evaluate(prompt)
    if parsed:
        mem.write_outputs(parsed, base, mem.short_session(event))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
