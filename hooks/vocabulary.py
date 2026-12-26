"""Closed vocabulary for LEARNING frontmatter: `domain` and `kind`.

A closed list keeps notes countable. With free text, models invent a new subject for almost
every note. Each domain maps the lowercase filename prefixes (text before the first "-")
that default to it, used when a note carries no valid `domain:`.

Set `domains` in config.json, with the same shape, to replace this list with yours."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_DOMAINS: dict[str, tuple[str, ...]] = {
    "terminal": ("bash", "powershell", "shell", "tmux", "vim", "nvim"),
    "os": ("windows", "linux", "macos"),
    "claude-code": ("claude", "claudecode", "hook", "skill", "agent", "prompt"),
    "memory": ("memory", "learning", "curation"),
    "git": ("git", "github", "gitlab"),
    "python": ("python", "pytest", "pip", "uv"),
    "javascript": ("javascript", "typescript", "node", "npm", "react"),
    "web": ("html", "css", "http", "browser", "chrome", "playwright"),
    "data": ("sql", "sqlite", "postgres", "csv", "excel"),
    "infra": ("docker", "ssh", "deploy", "cloudflare", "aws"),
    "documents": ("pdf", "docx", "markdown", "pandoc"),
    "other": (),
}

KINDS: dict[str, str] = {
    "gotcha": "a trap or bug and how to avoid it",
    "recipe": "a validated procedure or command sequence that works",
    "decision": "a choice made and why",
    "reference": "stable facts to look up (IDs, paths, API shapes, limits)",
}


def _load_domains() -> dict[str, tuple[str, ...]]:
    path = Path(os.environ.get("PAWL_MEMORY_CONFIG")
                or Path.home() / ".config" / "pawl-memory" / "config.json")
    try:
        custom = json.loads(path.read_text(encoding="utf-8"))["domains"]
        return {str(d).casefold(): tuple(str(p).casefold() for p in ps) for d, ps in custom.items()} or DEFAULT_DOMAINS
    except Exception:
        return DEFAULT_DOMAINS


DOMAINS = _load_domains()
_PREFIX_TO_DOMAIN = {p: d for d, ps in DOMAINS.items() for p in ps}


def prefix_of(filename: str) -> str:
    """Lowercase text before the first '-' of a LEARNING filename, without extension."""
    return Path(filename.replace("\\", "/")).stem.split("-")[0].casefold()


def domain_for_filename(filename: str) -> str | None:
    """Default domain implied by the filename prefix, or None when it is unmapped."""
    return _PREFIX_TO_DOMAIN.get(prefix_of(filename))


def clean(value: str | None) -> str:
    """Normalise a frontmatter value: strip quotes and whitespace, casefold."""
    return (value or "").strip().strip("\"'").strip().casefold()
