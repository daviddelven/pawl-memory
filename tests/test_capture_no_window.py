"""The background capture must never open a console window on Windows."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import memory_common as mem  # noqa: E402

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows console behaviour")


def test_launcher_uses_hidden_console(monkeypatch):
    calls = []
    monkeypatch.setattr(mem.subprocess, "Popen", lambda cmd, **kw: calls.append(kw))
    mem.launch_capture_detached("transcript.jsonl")
    flags = calls[0]["creationflags"]
    assert flags & CREATE_NO_WINDOW
    # Windows ignores CREATE_NO_WINDOW when DETACHED_PROCESS is also set.
    assert not flags & DETACHED_PROCESS


def test_claude_call_uses_hidden_console(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(kw)
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(mem, "_which", lambda cmd: cmd)
    monkeypatch.setattr(mem.subprocess, "run", fake_run)
    mem.evaluate("prompt")
    assert calls[0]["creationflags"] & CREATE_NO_WINDOW
