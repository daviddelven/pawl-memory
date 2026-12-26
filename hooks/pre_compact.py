#!/usr/bin/env python3
"""PreCompact hook: evaluate WORK before the context is compacted away.

A long session may never reach SessionEnd, so compaction is its checkpoint. This hook never
blocks compaction."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402


def main():
    if os.environ.get("MEMORY_CHILD") == "1":
        return 0
    event = mem.read_stdin_event()
    if event:
        mem.launch_capture_detached(event.get("transcript_path"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
