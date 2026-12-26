#!/usr/bin/env python3
"""Create the memory folder and config.json, then print the hooks to add to Claude Code.

It never edits your Claude Code settings: you paste the block yourself. An existing
config.json is kept.

Usage: python install.py --memory-dir ~/pawl-memory [--machine NAME]"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "hooks"))
import memory_common as mem  # noqa: E402

# event -> (script, options)
HOOKS: dict[str, tuple[str, dict[str, object]]] = {
    "SessionStart": ("session_start.py", {"timeout": 30}),
    "Stop": ("stop.py", {"timeout": 180, "async": True}),
    "PostToolUse": ("post_tool_use.py", {"timeout": 180, "async": True}),
    "PreCompact": ("pre_compact.py", {"timeout": 10}),
    "SessionEnd": ("session_end.py", {"timeout": 10}),
}


def hook_settings() -> dict[str, object]:
    """The `hooks` block for settings.json, with absolute paths to this checkout."""
    # Forward slashes work on Windows too and survive every shell Claude Code may use.
    python = Path(sys.executable).as_posix()
    return {"hooks": {
        event: [{"hooks": [{"type": "command",
                            "command": f'"{python}" "{(ROOT / "hooks" / script).as_posix()}"', **options}]}]
        for event, (script, options) in HOOKS.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--memory-dir", required=True, type=Path)
    parser.add_argument("--machine", default=socket.gethostname().split(".")[0])
    args = parser.parse_args(argv)

    base = args.memory_dir.expanduser().resolve()
    for name in ("LEARNING", "WORK", "entities"):
        (base / name).mkdir(parents=True, exist_ok=True)
    print(f"Memory folder: {base}")

    config = mem.CONFIG_PATH
    if config.exists():
        print(f"Kept your existing {config}. Check that memory_dir is the folder above.")
    else:
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"memory_dir": str(base), "machine": args.machine, "model": "haiku"},
                                     indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Written: {config}")

    print("\nMerge this into ~/.claude/settings.json, then start a new session:\n")
    print(json.dumps(hook_settings(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
