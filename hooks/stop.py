#!/usr/bin/env python3
"""Stop hook: evaluate LEARNING for the last turn and write the note, if any.

WORK is not evaluated here, see session_end.py. No stdout, so nothing is added to the chat.
"""

import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402


def main():
    # Guard: inside a child `claude -p` spawned by a capture hook, do nothing (no recursion).
    if os.environ.get("MEMORY_CHILD") == "1":
        return 0

    base = mem.resolve_memory_base()
    if not base:
        return 0

    event = mem.read_stdin_event()
    if not event:
        return 0

    messages = mem.read_transcript(event.get("transcript_path"))
    if not messages:
        return 0

    last_content, context_str = mem.last_and_context(messages)
    if not last_content:
        return 0

    prompt = mem.build_eval_prompt(
        last_content, context_str, f"{datetime.now():%Y-%m-%d}", mode="learning"
    )
    parsed = mem.evaluate(prompt)
    if parsed:
        mem.write_outputs(parsed, base, mem.short_session(event))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
