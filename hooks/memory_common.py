"""Shared helpers for the memory hooks (Windows, macOS, Linux; standard library only).

Four jobs: find the memory directory, read a transcript, build the evaluation prompt, and
write LEARNING and WORK files. All file I/O is explicit UTF-8. The evaluator is the local
`claude -p` command, so it uses your Claude Code login and needs no API key.
"""

import json
import os
import re
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vocabulary as vocab  # noqa: E402

CONFIG_PATH = Path(os.environ.get("PAWL_MEMORY_CONFIG")
                   or Path.home() / ".config" / "pawl-memory" / "config.json")


def load_config():
    """The user's config.json, or {} when absent or broken. A hook must never fail on it."""
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def evaluator_model():
    """Model for the background evaluation: a cheap one is enough."""
    return str(load_config().get("model") or "haiku")


def read_stdin_event():
    """Return the parsed hook event dict from stdin, or None."""
    try:
        raw = sys.stdin.read()
    except Exception:
        return None
    if not raw or not raw.strip():
        return None
    try:
        return json.loads(raw.strip())
    except Exception:
        return None


def resolve_memory_base():
    """The memory directory (it holds LEARNING/, WORK/ and entities/), or None.

    PAWL_MEMORY_DIR wins over `memory_dir` in config.json. There is no guessed default:
    writing notes about your sessions to a place you did not choose would be a surprise."""
    for value in (os.environ.get("PAWL_MEMORY_DIR"), load_config().get("memory_dir")):
        if value:
            path = Path(str(value)).expanduser()
            if path.is_dir():
                return path
    return None


def read_transcript(path):
    """Read a Claude Code transcript into a list of {role, content} dicts.

    JSONL first (one entry per line), JSON-array fallback. Handles both flat entries
    (role/content at top level) and nested ones (entry['message']['role'/'content'])."""
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        return []

    raw_entries = []
    try:
        with p.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw_entries.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        raw_entries = []

    if not raw_entries:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                raw_entries = data
        except Exception:
            return []

    messages = []
    for e in raw_entries:
        if not isinstance(e, dict):
            continue
        role = e.get("role")
        content = e.get("content")
        if role is None and isinstance(e.get("message"), dict):
            role = e["message"].get("role")
            content = e["message"].get("content")
        if role is None:
            continue
        messages.append({"role": role, "content": content})
    return messages


def _content_to_str(content):
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False)
    except Exception:
        return str(content)


def last_and_context(messages, recent_n=10):
    """Return (last_assistant_content_str, recent_context_str) or (None, None)."""
    last_assistant = None
    for m in messages:
        if m.get("role") == "assistant":
            last_assistant = m
    if last_assistant is None:
        return None, None
    last_content = _content_to_str(last_assistant.get("content"))
    if not last_content:
        return None, None

    recent = messages[-recent_n:]
    context_str = "\n---\n".join(
        f"{m.get('role')}: {_content_to_str(m.get('content'))}" for m in recent
    )
    return last_content, context_str


def _block_digest(block):
    """One content block as a short line: text whole, tool calls and results truncated."""
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return ""
    kind = block.get("type")
    if kind == "text":
        return block.get("text") or ""
    if kind == "tool_use":
        return f"[tool {block.get('name')}: {_content_to_str(block.get('input'))[:300]}]"
    if kind == "tool_result":
        return f"[result: {_content_to_str(block.get('content'))[:200]}]"
    return ""


def session_digest(messages, max_chars=60000):
    """Whole-session context for the WORK evaluation, newest part kept when over budget.

    A per-turn evaluation only sees the last messages: it writes a breadcrumb for anything
    pending at that moment and never learns that a later turn finished it. So WORK runs once
    per session over this digest. Tool calls stay in, truncated, because "the email was sent"
    usually shows up only as a tool call.
    """
    lines = []
    for m in messages:
        content = m.get("content")
        blocks = content if isinstance(content, list) else [content]
        text = " ".join(t for t in (_block_digest(b) for b in blocks) if t).strip()
        if text:
            lines.append(f"{m.get('role')}: {text}")
    digest = "\n---\n".join(lines)
    return digest[-max_chars:]


def work_inventory(memory_base):
    """List the existing WORK breadcrumbs as 'filename + NEXT ACTION' lines.

    Goes into the evaluation prompt so the evaluator can see that an action is already
    captured. Without it, one long session yields one near-duplicate file per evaluation.

    Uncapped on purpose, and each NEXT ACTION goes in whole. A version that cut the line at
    160 characters hid the waiting points behind "nothing left to send", and the evaluator
    closed a live breadcrumb.
    """
    try:
        files = sorted((memory_base / "WORK").glob("*.md"))
    except Exception:
        return ""
    lines = []
    for f in files:
        try:
            head = f.read_text(encoding="utf-8", errors="replace").partition("\n---")[0]
        except Exception:
            continue
        m = re.search(r"(?im)^NEXT ACTION:\s*(.+?)$", head)
        na = " ".join(m.group(1).split()) if m else "(no NEXT ACTION header)"
        lines.append(f"- {f.name}\n  NEXT ACTION: {na}")
    return "\n".join(lines)


def build_eval_prompt(last_content, context_str, today, work_inv="", mode="learning"):
    """The LEARNING or WORK evaluation prompt.

    mode="learning" (Stop and PostToolUse): last message plus recent context, LEARNING only.
    mode="work" (SessionEnd and PreCompact, once per session): `context_str` is the
    session_digest(); the evaluator writes new breadcrumbs and closes the ones this session
    completed.

    `work_inv` is the output of work_inventory(). The model is told never to reuse an
    existing filename, but it sometimes does, so write_outputs() merges, never overwrites.
    """
    if mode == "work":
        existing = work_inv.strip() or "(none)"
        return f"""Analyze this Claude Code session and respond with ONLY valid JSON - no markdown, no explanation.

SESSION (oldest first; tool calls and results truncated):
{context_str}

EXISTING WORK FILES (pending-action breadcrumbs, filename + NEXT ACTION):
{existing}

Evaluate TWO things:

1. CLOSED: Which EXISTING WORK FILES did this session complete? List a filename only when the session shows its NEXT ACTION was actually done: the tool call that did it succeeded (email sent, file uploaded, commit pushed), or the user stated it is done or no longer needed. A related discussion, a partial step, a draft, or a plan is NOT completion. If the NEXT ACTION lists several points, every one must be done; a point that waits for someone's reply is not done until the reply came. When unsure, leave it out: a stale breadcrumb costs less than a lost one. Copy filenames exactly from the list.

2. WORK: Are there concrete pending actions for another machine/session that this session did not complete by its end? Must be specific actions, not just planning recommendations. Judge by the END of the session: an action that was pending mid-session and done later is not pending. BEFORE setting write=true, check the EXISTING WORK FILES list: if a file not listed in CLOSED already covers these pending actions, set write=false - a near-duplicate is worse than no file. Never reuse an existing filename: writing to it would replace that file's full contents with your summary. Filename: {today}-<CODE>-<Topic>.md, where <CODE> is the project code when there is one (AB1, CD20). If an existing file has the same code, still set write=true with that code: the system appends your content to that file as a dated update instead of creating a new one, so write only what is new (what this session did and the next action), not a summary of the old file.

Respond with EXACTLY this JSON (no other text, no markdown fences):
{{"closed":[],"work":{{"write":false,"filename":"{today}-Context.md","content":""}}}}

Content rules: use real newlines. Work: must start with STATUS: PENDING<newline>MACHINE: Any<newline>NEXT ACTION: <specific action><newline><newline>---<newline>
"""
    return f"""Analyze this conversation and respond with ONLY valid JSON - no markdown, no explanation.

LAST ASSISTANT MESSAGE:
{last_content}

RECENT CONTEXT:
{context_str}

LEARNING: Does this session contain any technical solution, workflow pattern, tool configuration, integration trick, or lesson worth preserving? Set write=true if the session produced anything a future Claude session could reuse - lower the bar: a working command, a confirmed workflow, a resolved ambiguity. Skip ONLY pure conversation with zero actionable technical content.

Never reuse the filename of a note the session already wrote or edited: existing notes are never overwritten, so such a write is discarded. If the session only refined an existing note, set write=false.

Respond with EXACTLY this JSON (no other text, no markdown fences):
{{"learning":{{"write":false,"filename":"Topic-Pattern.md","content":""}}}}

Content rules: use real newlines. Learning: max 30 lines, start with a YAML frontmatter block holding exactly `topic:`, `tags:`, `domain:` and `kind:` (the capture date and machine are stamped by the hook, never write them yourself), then an H1 heading. `domain` is the note's main subject, exactly one of: {", ".join(vocab.DOMAINS)}. `kind` is exactly one of: {"; ".join(f"{k} = {d}" for k, d in vocab.KINDS.items())}.
"""


def _strip_fences(text):
    text = re.sub(r"^```json\s*", "", text, flags=re.DOTALL)
    text = re.sub(r"^```\s*", "", text, flags=re.DOTALL)
    text = re.sub(r"```\s*$", "", text, flags=re.DOTALL)
    return text.strip()


def _evaluate_via_cli(eval_prompt):
    if not _which("claude"):
        return None
    env = dict(os.environ)
    env["MEMORY_CHILD"] = "1"
    try:
        proc = subprocess.run(
            ["claude", "-p", "--output-format", "json", "--model", evaluator_model(),
             "--system-prompt",
             "You are a JSON-only evaluator. Output only the requested JSON object, no prose, no code fences.",
             "--exclude-dynamic-system-prompt-sections"],
            # Prompt via stdin, not argv: Windows caps a command line at 32,767 chars
            # (WinError 206) and the whole-session WORK prompt runs past 40,000.
            input=eval_prompt, capture_output=True, text=True, encoding="utf-8",
            timeout=120, env=env,
            # Never let the child open its own console, whoever launched this process.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        return None
    try:
        envelope = json.loads(out)
    except Exception:
        return None
    if envelope.get("is_error") or not envelope.get("result"):
        return None
    try:
        return json.loads(_strip_fences(str(envelope["result"]).strip()))
    except Exception:
        return None


def evaluate(eval_prompt):
    """Run the evaluation through the local `claude` command. Returns a dict or None."""
    return _evaluate_via_cli(eval_prompt)


_STOPWORDS = {"the", "and", "for", "from", "with", "then", "that", "this", "into", "via", "after", "before", "run", "add", "all", "any"}


def _stem(token):
    """Crude suffix strip so orphan/orphaned and pointer/pointers collapse to one token."""
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _tokens(text):
    """Lowercase alphanumeric tokens of 3+ chars, stemmed, stopwords dropped."""
    raw = re.findall(r"[a-z0-9_]{3,}", text.lower())
    return {_stem(t) for t in raw if t not in _STOPWORDS}


def _work_signature(name, content):
    """Topic tokens of a breadcrumb: filename stem minus its date prefix, plus NEXT ACTION."""
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", Path(name).stem)
    stem = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", stem).replace("-", " ")
    m = re.search(r"(?im)^NEXT ACTION:\s*(.+?)$", content[:800])
    return _tokens(stem + " " + (m.group(1) if m else ""))


def _duplicate_work(memory_base, name, content, threshold=0.6):
    """Return the existing breadcrumb this one duplicates, or None.

    The evaluator already gets the inventory and is told not to duplicate, but it still writes
    the same topic under two filenames minutes apart. Judgement was not enough, so this check
    is deterministic: overlap of topic tokens against every existing file.
    """
    new_sig = _work_signature(name, content)
    if len(new_sig) < 3:
        return None
    try:
        files = sorted((memory_base / "WORK").glob("*.md"))
    except Exception:
        return None
    for f in files:
        if f.name == name:
            return None  # same filename: an intentional overwrite, not a duplicate
        try:
            existing = f.read_text(encoding="utf-8", errors="replace")[:800]
        except Exception:
            continue
        sig = _work_signature(f.name, existing)
        if not sig:
            continue
        # Overlap coefficient, not Jaccard: a short "NEXT ACTION: pull and sync" duplicates
        # a long breadcrumb about the same pull even though the union is dominated by the
        # long one's extra tokens.
        overlap = len(new_sig & sig) / min(len(new_sig), len(sig))
        if overlap >= threshold:
            return f.name
    return None


_WORK_HEADER = ("STATUS", "MACHINE", "NEXT ACTION", "UPDATED")


def work_key(name):
    """The project code of a breadcrumb filename (`YYYY-MM-DD-<CODE>-Topic.md`), or None.

    One live breadcrumb per project: the code is the identity, the topic words are not. Only
    a first segment with both a letter and a digit counts (AB1, CD20, Course45), so generic
    first words (Learning, Deploy) never merge unrelated items. Case-insensitive.
    """
    m = re.match(r"^\d{4}-\d{2}-\d{2}-([^-.]+)", Path(str(name)).name)
    if not m:
        return None
    seg = m.group(1)
    if re.search(r"[A-Za-z]", seg) and re.search(r"\d", seg):
        return seg.lower()
    return None


def _live_work_by_key(memory_base, key):
    """The live (top-level) breadcrumb with this project code, newest filename first."""
    if not key:
        return None
    try:
        files = sorted((memory_base / "WORK").glob("*.md"), reverse=True)
    except Exception:
        return None
    for f in files:
        if work_key(f.name) == key:
            return f
    return None


def _split_work(text):
    """(header dict, body) of a breadcrumb: header lines before the first `---`."""
    head, sep, body = text.partition("\n---")
    if not sep:
        head, body = text, ""
    fields = {}
    for line in head.splitlines():
        k, colon, v = line.partition(":")
        if colon and k.strip().upper() in _WORK_HEADER:
            fields[k.strip().upper()] = v.strip()
    return fields, body.lstrip("-").strip("\n")


def _changed_since(path, since):
    """True when `path` was modified after `since` (epoch seconds). No `since`: False."""
    if since is None:
        return False
    try:
        return path.stat().st_mtime > since
    except OSError:
        return False


def _log_work(memory_base, message):
    """One line in .dedup.log per WORK change, so an unexpected edit can be traced."""
    try:
        with (memory_base / ".dedup.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}" + chr(10))
    except Exception:
        pass


def append_stale_work(path, new_content, today=None, machine=None):
    """Add an evaluation older than the breadcrumb below it, leaving the header alone.

    The evaluator reads the transcript and answers up to two minutes later. If the live session
    edits the breadcrumb meanwhile, its header is the current one and the evaluation is history.
    """
    today = today or f"{datetime.now():%Y-%m-%d}"
    machine = machine or machine_label()
    old = path.read_text(encoding="utf-8", errors="replace")
    fields, body = _split_work(new_content)
    section = [f"## Automatic capture {today} ({machine}), possibly outdated", "",
               "> Written from a state of the session older than this file's last edit. "
               "The header was left alone.", ""]
    if fields.get("NEXT ACTION"):
        section += [f"> Proposed NEXT ACTION: {fields['NEXT ACTION']}", ""]
    if body.strip():
        section.append(body.strip())
    text = old.rstrip() + "\n\n" + "\n".join(section).rstrip() + "\n"
    path.write_text(text, encoding="utf-8")
    return text


_REPLACED_NA = "> Previous NEXT ACTION"
_UNRESOLVED_NA = _REPLACED_NA + " (not recorded as done)"


def _has_unresolved_action(text):
    """True when the last replaced NEXT ACTION quoted in `text` was never judged done.

    Only an automatic merge writes the marker. An update written by a session quotes the old
    NEXT ACTION without it, after reading the file, so that lifts the block.
    """
    quotes = [ln for ln in text.splitlines() if ln.startswith(_REPLACED_NA)]
    return bool(quotes) and quotes[-1].startswith(_UNRESOLVED_NA)


def merge_work(path, new_content, today=None, machine=None, old_done=True):
    """Fold a new breadcrumb into the existing one for the same project.

    The header (STATUS, MACHINE, NEXT ACTION) takes the new values and gets `UPDATED: <today>`,
    which session_start.py reads for its 14-day window. The old body is never rewritten: the
    new body is appended as a dated section, with the replaced NEXT ACTION quoted at its top.

    `old_done=False` marks the quote as not known to be done, and _close_work() then keeps the
    file: the new header holds one session's next step, not the whole project's.
    """
    today = today or f"{datetime.now():%Y-%m-%d}"
    machine = machine or machine_label()
    old = path.read_text(encoding="utf-8", errors="replace")
    old_fields, _ = _split_work(old)
    new_fields, new_body = _split_work(new_content)
    head, sep, rest = old.partition("\n---")
    if not sep:
        head, rest = old, ""
    merged = dict(old_fields)
    for k in ("STATUS", "MACHINE", "NEXT ACTION"):
        if new_fields.get(k):
            merged[k] = new_fields[k]
    merged["UPDATED"] = today
    header = "\n".join(f"{k}: {merged[k]}" for k in _WORK_HEADER if merged.get(k))
    # Notes some breadcrumbs keep between the header and `---` stay where they were.
    extra = [ln for ln in head.splitlines()
             if ln.partition(":")[0].strip().upper() not in _WORK_HEADER or not ln.partition(":")[1]]
    extra_text = "\n".join(extra).strip("\n")
    if extra_text:
        header += "\n\n" + extra_text
    section = [f"## Update {today} ({machine})", ""]
    old_na = old_fields.get("NEXT ACTION")
    if old_na and old_na != merged.get("NEXT ACTION"):
        resolved = old_done and not _has_unresolved_action(old)
        section += [f"{_REPLACED_NA if resolved else _UNRESOLVED_NA}: {old_na}", ""]
    if new_body.strip():
        section.append(new_body.strip())
    body = ("\n\n---" + rest).rstrip() if sep else "\n\n---"
    text = header + body + "\n\n" + "\n".join(section).rstrip() + "\n"
    path.write_text(text, encoding="utf-8")
    return text


# Filename words so common across LEARNING that they inflate any overlap score.
_LEARNING_STOPWORDS = {"pattern", "patterns", "fix", "fixes", "setup", "issue", "note",
                       "notes", "workflow", "config", "guide", "howto", "tip", "tips"}


def _learning_signature(name, extra=""):
    """Topic tokens of a LEARNING file, from its filename (plus optional text).

    Computed for every existing file on every write, so it reads names only: opening a thousand
    files in a cloud-synced folder would be slow, and names come free with the listing.
    """
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", Path(name).stem)
    stem = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", stem).replace("-", " ").replace("_", " ")
    return {t for t in _tokens(stem + " " + extra) if t not in _LEARNING_STOPWORDS}


def _split_into(token, vocab):
    """Pieces of `token` if it is a concatenation of 2+ words from `vocab`, else None."""
    n = len(token)
    best = [None] * (n + 1)
    best[0] = []
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(i + 3, n + 1):
            if best[j] is None and token[i:j] in vocab:
                best[j] = best[i] + [token[i:j]]
    return best[n] if best[n] and len(best[n]) > 1 else None


_PREFIX_MIN = 5


def _align(a, b):
    """Rewrite token set `a` into `b`'s vocabulary so spelling variants compare equal.

    Filenames spell one subject several ways: OpenCodeShell splits into three words, the
    lowercase spelling stays one token, and compat never equals compatibility. Two rewrites,
    both only toward words the other name contains:
    - a joined word that is exactly a run of the other's words is replaced by them;
    - a word of 5+ characters that is a prefix of a longer word becomes that longer word.
      Never the other way round, or the two would swap places instead of meeting. The
      minimum of 5 keeps pairs like open/openrouter apart.
    """
    out = set()
    for t in a:
        if t in b:
            out.add(t)
            continue
        pieces = _split_into(t, b)
        if pieces:
            out.update(pieces)
            continue
        partner = next((u for u in sorted(b) if len(t) >= _PREFIX_MIN
                        and len(u) > len(t) and u.startswith(t)), None)
        out.add(partner or t)
    return out


def _learning_overlap(a, b):
    """Overlap coefficient of two LEARNING signatures after aligning their spellings."""
    a2, b2 = _align(a, b), _align(b, a)
    return len(a2 & b2) / min(len(a2), len(b2))


def _duplicate_learning(memory_base, name, content, threshold=0.8, sameday_threshold=0.6):
    """Return the existing LEARNING file this one duplicates, or None.

    Deterministic, unlike WORK: a list of a thousand filenames in every prompt would cost more
    than it saves. The score is the overlap of filename tokens after _align().

    `threshold` favours precision: a suppressed new lesson is lost, a duplicate can be merged
    later. The most common failure is one session saving the same lesson twice under two names,
    so a file captured today is compared at the lower `sameday_threshold`. Both values were
    swept on the author's private corpus of about 1,100 notes; yours may need others.

    "Today" comes from the `captured:` key and not from mtime, which cloud sync rewrites. Only
    files that score between the two thresholds are opened, and only their first 400 bytes.
    """
    topic = ""
    m = re.search(r"(?im)^topic:\s*(.+?)$", content[:600])
    if m:
        topic = m.group(1)
    else:
        m = re.search(r"(?m)^#\s+(.+?)$", content[:600])
        topic = m.group(1) if m else ""
    new_sig = _learning_signature(name, topic)
    if len(new_sig) < 3:
        return None
    try:
        files = sorted((memory_base / "LEARNING").glob("*.md"))
    except Exception:
        return None
    today = f"{datetime.now():%Y-%m-%d}"
    for f in files:
        if f.name == name or f.name == "INDEX.md":
            continue
        sig = _learning_signature(f.name)
        if len(sig) < 3:
            continue
        # Overlap coefficient, same rationale as _duplicate_work: a terse title about the
        # same subject duplicates a verbose one even though the union favours the verbose.
        score = _learning_overlap(new_sig, sig)
        if score >= threshold:
            return f.name
        if score >= sameday_threshold and _captured_on(f) == today:
            return f.name
    return None


def _captured_on(path):
    """The `captured:` date of a LEARNING file, or None. Head-only read."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            m = re.search(r"(?im)^captured:\s*(20\d{2}-\d{2}-\d{2})", fh.read(400))
    except OSError:
        return None
    return m.group(1) if m else None


def _log_skip(memory_base, name, duplicate_of):
    try:
        with (memory_base / ".dedup.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} skipped {name}: duplicates {duplicate_of}" + chr(10))
    except Exception:
        pass


# Date keys models tend to invent, all folded into `captured`.
_DATE_KEYS = ("captured", "date", "created", "last-updated", "updated")

_FM_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")
_ISO_DATE = re.compile(r"20\d{2}-\d{2}-\d{2}")
_FM_LIST_ITEM = re.compile(r"^\s+-\s+(.*)$")


def machine_label():
    """This computer's label in notes: `machine` in config.json, else the host name."""
    return str(load_config().get("machine") or socket.gethostname().split(".")[0])


_SESSION_ID = re.compile(r"[0-9a-f]{8}(?=-|$)", re.I)


def short_session(event):
    """First 8 characters of the session id in a hook event, or None.

    Enough to find the transcript (`~/.claude/projects/*/<id>*.jsonl`) and check a note against
    the end of the session it came from.
    """
    m = _SESSION_ID.match(str((event or {}).get("session_id") or ""))
    return m.group(0).lower() if m else None


def stamp_learning(content, today, machine, filename=None, session=None):
    """Return `content` with the frontmatter keys a model cannot be trusted with.

    `domain` and `kind` are checked against the closed lists in vocabulary.py. An invented
    domain falls back to the one the filename implies, or is dropped; an invented kind is
    dropped. `captured`, `machine` and `session` come from the system, and whatever the model
    wrote for them is discarded.

    Every new note gets `status: hypothesis`: it was captured mid-session, and a first
    hypothesis can be disproved later in that session. Only a curation pass that edits an
    existing note may set `status: confirmed` with `verified:`. A note can never confirm itself.
    """
    lines = content.splitlines()
    front, rest = [], lines
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 40)):
            if lines[i].strip() == "---":
                front, rest = lines[1:i], lines[i + 1:]
                break
    else:
        # The evaluator sometimes emits bare `topic:`/`tags:` lines with no delimiters;
        # absorb them instead of stranding them in the body under a new block. YAML list
        # items (`  - x`) under a key belong to the block too, and so does a lone closing
        # `---`: stopping at the first list item stranded tags, domain and kind in the
        # body.
        head = 0
        while head < len(lines) and (
            _FM_KEY.match(lines[head]) or (head and _FM_LIST_ITEM.match(lines[head]))
        ):
            head += 1
        if head:
            front, rest = lines[:head], lines[head:]
            if rest and rest[0].strip() == "---":
                rest = rest[1:]

    kept, seen_date = [], None
    model_status = ""
    domain = kind = None
    folding = None  # items of a block list being folded into the last kept key
    for raw in front:
        item = _FM_LIST_ITEM.match(raw)
        if item and kept and (folding is not None or kept[-1].rstrip().endswith(":")):
            # Fold a block list into flow form (`tags: [a, b]`): the index and kb.py
            # read frontmatter line by line and would see an empty value otherwise.
            if folding is None:
                folding, kept[-1] = [], kept[-1].rstrip()
                base = kept[-1]
            folding.append(item.group(1).strip())
            kept[-1] = f"{base} [{', '.join(folding)}]"
            continue
        folding = None
        m = _FM_KEY.match(raw)
        key = m.group(1).lower() if m else None
        if key in _DATE_KEYS:
            if seen_date is None:
                iso = _ISO_DATE.search(m.group(2))
                seen_date = iso.group(0) if iso else None
            continue
        if key in ("machine", "session", "verified"):
            continue
        if key == "status":
            model_status = m.group(2).strip().lower()
            continue
        if key == "domain":
            domain = vocab.clean(m.group(2))
            continue
        if key == "kind":
            kind = vocab.clean(m.group(2))
            continue
        kept.append(f"{key}: {m.group(2)}" if m else raw)

    if domain not in vocab.DOMAINS:
        domain = vocab.domain_for_filename(filename) if filename else None
    if domain:
        kept.append(f"domain: {domain}")
    if kind in vocab.KINDS:
        kept.append(f"kind: {kind}")
    status = "superseded" if model_status.startswith("superseded") else "hypothesis"
    stamp = [f"status: {status}", f"captured: {today}", f"machine: {machine}"]
    if session:
        stamp.append(f"session: {session}")
    out = ["---"] + kept + stamp + ["---"]
    while rest and not rest[0].strip():
        rest.pop(0)
    return "\n".join(out + [""] + rest) + "\n"


_CAPTURED_KEY = re.compile(r"(?im)^captured:\s*20\d{2}-\d{2}-\d{2}")


def file_capture_date(path):
    """Earliest of birth time and mtime as YYYY-MM-DD.

    Birth time where the OS exposes it; st_ctime is not used because on Linux it is the inode
    change time.
    """
    st = Path(path).stat()
    stamps = [st.st_mtime]
    birth = getattr(st, "st_birthtime", None)
    if birth:
        stamps.append(birth)
    return datetime.fromtimestamp(min(stamps)).strftime("%Y-%m-%d")


def is_learning_note(path, memory_base):
    """True for a live top-level LEARNING note (not INDEX.md, not an `_`-prefixed file or
    anything inside the `_merged-*` / `_frontmatter-backup-*` archive folders)."""
    try:
        p = Path(path).resolve()
        learning = (Path(memory_base) / "LEARNING").resolve()
    except OSError:
        return False
    return (
        p.parent == learning
        and p.suffix.lower() == ".md"
        and p.name != "INDEX.md"
        and not p.name.startswith("_")
    )


def stamp_written_note(path, memory_base, session=None):
    """Add the system keys to a LEARNING note that a session wrote by hand.

    Called from the PostToolUse hook. A note that already has `captured` is left untouched, so
    running it again does nothing. Returns True when the file was rewritten.
    """
    if not is_learning_note(path, memory_base):
        return False
    p = Path(path)
    try:
        content = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if _CAPTURED_KEY.search(content[:1500]):
        return False
    stamped = stamp_learning(content, file_capture_date(p), machine_label(), p.name, session)
    p.write_text(stamped, encoding="utf-8")
    return True


def _close_work(memory_base, names, since=None):
    """Move breadcrumbs the evaluator judged complete into WORK/_done/.

    Moved, not deleted: the judge is a small model reading a truncated digest, and a wrongly
    closed breadcrumb must be easy to bring back. Names that do not exist are ignored. A file
    edited after `since` stays, because the judge never saw that edit. So does one whose header
    replaced a NEXT ACTION that nobody recorded as done.
    """
    if not isinstance(names, list):
        return
    work_dir = memory_base / "WORK"
    done_dir = work_dir / "_done"
    for raw in names:
        name = Path(str(raw)).name
        src = work_dir / name
        if not name.endswith(".md") or not src.is_file():
            continue
        if _changed_since(src, since):
            _log_work(memory_base, f"kept {name}: edited after the session was read")
            continue
        try:
            if _has_unresolved_action(src.read_text(encoding="utf-8", errors="replace")):
                _log_work(memory_base, f"kept {name}: an earlier NEXT ACTION is not recorded as done")
                continue
            done_dir.mkdir(exist_ok=True)
            src.replace(done_dir / name)
            _log_work(memory_base, f"closed {name}: moved to WORK/_done")
        except Exception:
            pass


def write_outputs(parsed, memory_base, session=None, since=None):
    """Write LEARNING/WORK files from a parsed evaluation. Filenames are basename-guarded.

    `since` is when the caller started reading the transcript (epoch seconds). WORK files
    edited after it keep their header and are not closed.
    """
    if not isinstance(parsed, dict):
        return
    learning = parsed.get("learning") or {}
    if learning.get("write") is True and learning.get("filename") and learning.get("content"):
        name = Path(str(learning["filename"])).name
        # Never overwrite an existing note: a note the session wrote or corrected is
        # authoritative. The evaluator once returned the filename of a note the
        # session had just corrected and replaced it wholesale with a less accurate summary
        # (probably because the filename was in the recent transcript it reads).
        dup = name if (memory_base / "LEARNING" / name).exists() else _duplicate_learning(
            memory_base, name, learning["content"]
        )
        if dup:
            _log_skip(memory_base, name, dup)
        else:
            try:
                stamped = stamp_learning(
                    learning["content"], f"{datetime.now():%Y-%m-%d}", machine_label(), name, session
                )
                (memory_base / "LEARNING" / name).write_text(stamped, encoding="utf-8")
            except Exception:
                pass
    work = parsed.get("work") or {}
    wants_work = work.get("write") is True and work.get("filename") and work.get("content")
    closed = parsed.get("closed")
    # Same project code as a live breadcrumb: update that file instead of writing a new
    # one, and do not close it even if the evaluator judged its old NEXT ACTION done.
    target = _live_work_by_key(memory_base, work_key(work["filename"])) if wants_work else None
    # Same filename without a code (Secrets, DevSync): also an update, never an overwrite.
    # The evaluator once returned the name of a long hand-written breadcrumb, and its
    # history was replaced by a nine-line summary.
    if wants_work and not target:
        same_name = memory_base / "WORK" / Path(str(work["filename"])).name
        target = same_name if same_name.is_file() else None
    old_done = False
    if target and isinstance(closed, list):
        old_done = any(Path(str(c)).name == target.name for c in closed)
        closed = [c for c in closed if Path(str(c)).name != target.name]
    _close_work(memory_base, closed, since)
    if wants_work:
        name = Path(str(work["filename"])).name
        if target and target.is_file():
            try:
                if _changed_since(target, since):
                    append_stale_work(target, work["content"])
                    _log_work(memory_base, f"appended {name} to {target.name}: header kept, edited after the session was read")
                else:
                    merge_work(target, work["content"], old_done=old_done)
                    _log_work(memory_base, f"merged {name} into {target.name}")
            except Exception:
                pass
            return
        dup = _duplicate_work(memory_base, name, work["content"])
        if dup:
            _log_skip(memory_base, name, dup)
            return
        try:
            (memory_base / "WORK" / name).write_text(work["content"], encoding="utf-8")
            _log_work(memory_base, f"created {name}")
        except Exception:
            pass


def launch_capture_detached(transcript_path):
    """Run capture_work.py on a transcript in a detached process and return at once.

    The evaluation can take a minute, and SessionEnd must not hold up the exit.
    """
    script = Path(__file__).resolve().parent / "capture_work.py"
    if not transcript_path or not script.exists():
        return
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == "nt":
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP. Not DETACHED_PROCESS: that leaves
        # python with no console at all, so Windows opens a visible one (a blank Windows
        # Terminal titled "claude") for the `claude -p` it starts. A hidden console is
        # inherited by every descendant, and the process still outlives the session.
        kwargs["creationflags"] = 0x08000000 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, str(script), "--transcript", str(transcript_path)], **kwargs)
    except Exception:
        pass


def _which(cmd):
    from shutil import which
    return which(cmd)
