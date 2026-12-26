#!/usr/bin/env python3
"""Evaluate WORK over a whole transcript. Launched detached by pre_compact.py and session_end.py.

Usage: python capture_work.py --transcript <path>
"""

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_common as mem  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transcript", dest="transcript", default=None)
    args, _ = parser.parse_known_args()
    transcript = args.transcript
    if not transcript or not Path(transcript).exists():
        return 0

    if os.environ.get("MEMORY_CHILD") == "1":
        return 0

    base = mem.resolve_memory_base()
    if not base:
        return 0

    # Taken before the read: a breadcrumb edited from here on is newer than what we evaluate.
    since = time.time()
    messages = mem.read_transcript(transcript)
    if not messages:
        return 0

    last_content, _ = mem.last_and_context(messages)
    if not last_content:
        return 0

    prompt = mem.build_eval_prompt(
        last_content, mem.session_digest(messages), f"{datetime.now():%Y-%m-%d}",
        mem.work_inventory(base), mode="work",
    )
    parsed = mem.evaluate(prompt)
    if parsed:
        mem.write_outputs(parsed, base, since=since)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
