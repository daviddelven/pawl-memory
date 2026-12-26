![PAWL, Personal Agent Work and Learning. The crossbar of the A is an orange pawl that rests in ratchet teeth cut into the W](docs/assets/banner.jpg)

# PAWL: Personal Agent Work and Learning

Personal, file-based memory for Claude Code. Hooks write short Markdown notes about what a session learned and what it left pending, and the next session starts with an index of them. Python standard library only, no server, no API key.

The base is Daniel Miessler's idea of a Personal AI Infrastructure (PAI). This project covers only its memory part, with its own code. See [CREDITS.md](CREDITS.md).

A pawl is the part of a ratchet that lets a wheel move forward and stops it from slipping back. [Why this name](docs/ARCHITECTURE.md#the-name).

**For one person.** It is a personal memory for an individual user, on one or several machines. It is not designed for teams or corporate infrastructure: it has no user accounts, access control, audit log or central administration.

Published as a reference: this is a cleaned-up copy of the system I use every day, shared as is and without support.

## What it does

| Folder | Holds | Written by |
|---|---|---|
| `LEARNING/` | One reusable lesson per file | `Stop` and `PostToolUse` hooks, or you |
| `WORK/` | One pending item per file, with its next action | `PreCompact` and `SessionEnd` hooks, or you |
| `entities/` | One compiled page per subject | You, with Claude's help |

- `SessionStart` injects pending work and a topic map, never whole notes.
- `scripts/kb.py` searches notes and past transcripts on this machine, and warns when the match is weak.
- `scripts/learning_index.py` rebuilds the index and tells you when the notes need a curation pass.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains why each part exists. It also covers [how the system evolved and how it compares to Engram](docs/ARCHITECTURE.md#why-this-approach).

## Before you install

- **Your conversations are evaluated in the background.** The hooks send parts of each session to Claude through `claude -p`, with your own login. This happens after every turn and counts towards your usage.
- **Notes can contain anything you discussed.** Keep the memory folder private. `kb.py` masks common secret formats in the transcripts it indexes, but notes are not masked.
- **Notes come back as context.** If a session read untrusted text, a note could carry it into later sessions. New notes are marked `status: hypothesis`; review them.

## Install

You need Python 3.10 or later and the `claude` command, logged in.

1. Clone this repository to a folder where it can stay: the hooks run from it.
2. Run `python install.py --memory-dir ~/pawl-memory`. It creates the folders and `~/.config/pawl-memory/config.json`.
3. Merge the block it prints into `~/.claude/settings.json`. The installer does not touch that file.
4. Start a new Claude Code session.

To use several machines, put the memory folder in a synced folder and run the installer on each one with its own `--machine` name.

To uninstall, remove the block from `settings.json`. Your notes stay where they are.

## Use

```
python scripts/kb.py search "distinctive words"
python scripts/learning_index.py
python scripts/learning_index.py --oversized
python scripts/learning_index.py --record-pass
```

`config.example.json` shows every setting, including your own list of domains. `examples/` has sample notes, and rules you can copy to `~/.claude/rules/`.

## Tests

```
python -m pip install pytest
python -m pytest
```

## Credits

Built on ideas from Daniel Miessler (PAI), Jens-Christian Fischer, Nick Saraev and Andrej Karpathy. See [CREDITS.md](CREDITS.md).

MIT License.
