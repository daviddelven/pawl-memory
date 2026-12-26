# Architecture

## Flow

| Event | Script | Effect |
|---|---|---|
| `SessionStart` | `session_start.py` | Injects the WORK list, the LEARNING topic map and the search command |
| `Stop` | `stop.py` | Evaluates the last turn; may write one LEARNING note |
| `PostToolUse` | `post_tool_use.py` | Same, during long turns, at most every 10 minutes; stamps notes written by hand |
| `PreCompact`, `SessionEnd` | `capture_work.py`, detached | Evaluates the whole session; writes, updates or closes WORK files |

A small model decides whether something is worth saving. Everything that can be checked without a model is checked by code.

## Decisions

**Plain files.** Markdown can be read, edited, searched and synced without this project. The search database is a cache: delete it and it is rebuilt.

**WORK is evaluated once per session.** A check after every turn wrote down actions that were finished a few turns later, and nothing closed them.

**One live WORK file per project.** A code in the filename (`2026-01-15-AB1-Topic.md`) identifies the project. New information is added to that file as a dated section, and earlier text is never rewritten.

**The hooks move files and never delete them.** Finished work goes to `WORK/_done/`. A file stays open if it was edited after the evaluation started, or if an earlier next action was replaced without being recorded as done.

**Duplicates are caught by code.** The model was told not to write the same thing twice and still did. Filenames are now compared by their words, more strictly for notes from the same day.

**A new note is a hypothesis.** Notes are captured mid-session, and the first explanation may turn out to be wrong. The hook stamps `status: hypothesis` and removes any `confirmed` the model wrote. Only a later review of the note can confirm it.

**Outdated notes stay, marked `superseded`.** They rank lower in search and are labelled. Deleting them would invite the same mistake again.

**Dates come from the file, not from the file system.** Cloud sync rewrites modification times, so `captured:` and `UPDATED:` are the reference.

**The start-up context has a budget.** Claude Code cuts long hook output, so the hook stays under 9,000 characters. Pending work goes first.

**Search admits a miss.** Query words are OR-ed, so there is always some result. `kb.py` warns when the best results miss the rare words of the query.

**The search database stays on each machine.** It holds transcript text, and a synced SQLite file produces conflict copies. When Claude Code deletes an old transcript, its rows leave the index too; raise `cleanupPeriodDays` in the Claude Code settings to keep more history.

## Why this approach

**The starting point.** The base is the idea behind Daniel Miessler's [Personal AI Infrastructure (PAI)](https://danielmiessler.com/blog/personal-ai-infrastructure): a personal assistant that keeps its memory in files and learns from each session. This project covers only the memory part, with its own code. I work on two machines and wanted each Claude Code session to know what earlier ones had learned and left pending, on either machine. My documents already lived in synced folders, so the memory went there too, as Markdown files. I can read, correct or move a note without any tool.

**How it changed.** Most parts were added after something failed in daily use:

| Date | Change | Reason |
|---|---|---|
| March 2026 | First hooks, for lessons and pending work | Sessions started from zero |
| June 2026 | Start-up context reduced to an index | Injecting whole notes used too many tokens |
| July 2026 | Hooks rewritten from PowerShell to Python | They had to run on Windows and Linux |
| September 2026 | Duplicate checks and metadata moved from the model to code; pending work evaluated once per session | The model repeated notes and recorded work that was already finished |
| October 2026 | `kb.py` | There were too many notes to find one by filename |
| December 2026 | New notes marked `hypothesis`; recency weighs less in search | First explanations were sometimes wrong, and recent notes outranked better old ones |

**What I did not adopt.** [Engram](https://github.com/Gentleman-Programming/engram) is a good example, because it solves the same problem with a similar search engine (SQLite FTS5). The main difference is where the memory lives. As of version 3.9.0 (December 2026):

| | Engram | This project |
|---|---|---|
| Source of truth | A local SQLite database | Markdown files |
| Who saves | Mainly the agent, through MCP tools | Hooks, after each turn and at the end of the session |
| Several machines | Git Sync or an optional cloud service | Any synced folder |
| Works with | 14 documented agents, and others through MCP | Claude Code only |
| Setup | One binary | Python scripts and a manual settings change |

I already had the notes as files and a search over them, so moving to Engram meant a second store to maintain without a need it would cover. If you use several agents, or want an installable product with a team behind it, Engram is probably the better choice.

There is no vector database for a similar reason: keyword search has been enough for about 2,300 notes, and it needs no model or extra service. Its weak point is a query that shares no words with the note.

## The name

PAWL stands for Personal Agent Work and Learning. A pawl is the catch in a ratchet: the wheel can move forward but not slip back, as each session should start from where the last one ended.

- **Personal** states the scope: one person, not a team or a company.
- **Work** and **Learning** are the two main folders, `WORK/` and `LEARNING/`.
- **It does not use "PAI"**, because this is not an official part or a version of Daniel Miessler's project.
- **It does not use "Claude"**, because this is not an Anthropic product. The description says that it works with Claude Code.
- **The repository is `pawl-memory`**, because `pawl` alone was already the name of other software, including a PyPI package.

## Note formats

See `examples/notes/`. `domain` and `kind` come from closed lists in `hooks/vocabulary.py`. The hook writes `status`, `captured`, `machine` and `session`.

## Limits

- The model misses lessons and saves some that are not useful. Plan a curation pass from time to time.
- The duplicate check reads filenames, so two notes with unrelated names can say the same thing.
- Duplicate and ranking thresholds were tuned on one person's notes.
- Stop words and suffix rules are English.
- One-shot runs (`claude -p`) can lose lessons. In one test on Linux, the pending work was saved and the lesson was not; the cause is not confirmed. Interactive sessions saved both.
- Tested on Windows and Linux, not on macOS.
