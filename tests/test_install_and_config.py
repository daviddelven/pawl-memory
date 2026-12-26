"""Tests for install.py, config.json and the PreCompact hook."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
import memory_common as mem  # noqa: E402


def _run(args: list[str], config: Path, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PAWL_MEMORY", "MEMORY_CHILD"))}
    env.update(PAWL_MEMORY_CONFIG=str(config), PYTHONUTF8="1")
    return subprocess.run([sys.executable, *args], env=env, input=stdin, capture_output=True,
                          text=True, encoding="utf-8", check=True)


def test_install_then_session_start(tmp_path: Path) -> None:
    base, config = tmp_path / "my memory", tmp_path / "cfg" / "config.json"
    out = _run([str(ROOT / "install.py"), "--memory-dir", str(base), "--machine", "box"], config).stdout
    assert {p.name for p in base.iterdir()} == {"LEARNING", "WORK", "entities"}
    assert json.loads(config.read_text(encoding="utf-8"))["machine"] == "box"
    hooks = json.loads(out[out.index("{"):])["hooks"]
    for entries in hooks.values():
        script = entries[0]["hooks"][0]["command"].split('"')[3]
        assert Path(script).is_file()
    started = _run([str(ROOT / "hooks" / "session_start.py")], config).stdout
    assert json.loads(started)["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def test_install_keeps_existing_config(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"memory_dir": "x"}', encoding="utf-8")
    _run([str(ROOT / "install.py"), "--memory-dir", str(tmp_path / "m")], config)
    assert config.read_text(encoding="utf-8") == '{"memory_dir": "x"}'


def test_no_config_means_no_memory(tmp_path: Path) -> None:
    out = _run([str(ROOT / "hooks" / "session_start.py")], tmp_path / "missing.json").stdout
    assert "MEMORY directory not found" in out


def test_config_values_and_broken_config(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.json"
    monkeypatch.setattr(mem, "CONFIG_PATH", config)
    monkeypatch.delenv("PAWL_MEMORY_DIR", raising=False)
    config.write_text(json.dumps({"memory_dir": str(tmp_path), "machine": "box", "model": "m"}), encoding="utf-8")
    assert (mem.resolve_memory_base(), mem.machine_label(), mem.evaluator_model()) == (tmp_path, "box", "m")
    for broken in ("{not json", "[]"):
        config.write_text(broken, encoding="utf-8")
        assert mem.resolve_memory_base() is None
        assert mem.evaluator_model() == "haiku"


def test_custom_domains(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    code = f"import sys; sys.path.insert(0, {str(ROOT / 'hooks')!r}); import vocabulary as v; " \
           "print(list(v.DOMAINS), v.domain_for_filename('Kiln-X.md'))"
    config.write_text('{"domains": {"Pottery": ["Kiln"]}}', encoding="utf-8")
    assert _run(["-c", code], config).stdout.strip() == "['pottery'] pottery"
    config.write_text('{"domains": 3}', encoding="utf-8")
    assert "terminal" in _run(["-c", code], config).stdout


def test_pre_compact_launches_capture_and_never_blocks(monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("pre_compact", ROOT / "hooks" / "pre_compact.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    calls: list[str] = []
    monkeypatch.setattr(hook.mem, "launch_capture_detached", calls.append)
    monkeypatch.setattr(hook.mem, "read_stdin_event", lambda: {"transcript_path": "t.jsonl"})
    monkeypatch.delenv("MEMORY_CHILD", raising=False)
    assert hook.main() == 0 and calls == ["t.jsonl"]
    monkeypatch.setenv("MEMORY_CHILD", "1")
    assert hook.main() == 0 and calls == ["t.jsonl"]
