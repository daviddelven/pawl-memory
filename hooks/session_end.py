#!/usr/bin/env python3
"""SessionEnd hook: hand the transcript to capture_work.py in a detached process.

It closes the breadcrumbs this session completed and writes one for what is still pending.
Once per session, so an action done later in the session never becomes a breadcrumb.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402


def main():
    # Guard: the evaluator's own `claude -p` child ends a session too.
    if os.environ.get("MEMORY_CHILD") == "1":
        return 0
    event = mem.read_stdin_event()
    if not event:
        return 0
    mem.launch_capture_detached(event.get("transcript_path"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
