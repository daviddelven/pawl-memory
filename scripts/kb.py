#!/usr/bin/env python3
"""kb.py - local keyword search over memory notes and Claude Code session transcripts.

Adapted from the knowledge-base prompt in Nick Saraev's video "Build Your Personal Knowledge
Base With AI (Step by Step)", since retitled: https://www.youtube.com/watch?v=LP7bfT4vOlo
Kept from it: one SQLite file, FTS5 with bm25(), two ranked
lists merged by reciprocal rank fusion, a recency bonus, a penalty for superseded records.
Changed here:

- Sources are LEARNING notes, entities pages and this machine's interactive transcripts.
- No summaries by a model: LEARNING notes already play that role.
- `claude -p` runs (entrypoint sdk-cli) are skipped: they are the hooks' own evaluations.
- A content hash decides what changed. Cloud sync rewrites mtimes, so they are only a hint.
- The database stays on this machine. It holds transcript text: never sync or commit it.
- No scheduler: every search runs an incremental ingest first.
- A weak-match warning. Query words are OR-ed, so a search always returns something and a
  miss looks like an answer.

Usage:
  python scripts/kb.py search "distinctive words" [--after YYYY-MM-DD]
                       [--source learning|entity|session] [--limit N] [--no-ingest]
  python scripts/kb.py ingest [--full]
  python scripts/kb.py stats
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import socket
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))

SCHEMA_VERSION = "2"  # 2: docs.status (hypothesis/confirmed/superseded)
CHUNK_CHARS = 4000        # raw transcript chunk, as in the source prompt
TOOL_RESULT_CHARS = 1500  # long tool output is mostly noise for keyword search
# Was 60, the textbook value. With k=60, rank 1 and rank 10 differ by only ~13%, so the
# recency factor (0.5-1.0) decided the order and buried exact older notes under recent
# loose matches. k=5 keeps relevance first and recency as a tie-breaker. Measured
# on the author's private notes: paraphrased queries hit@5 6 -> 11 of 20, real queries
# nDCG@5 0.646 -> 0.698.
RRF_K = 5
RAW_WEIGHT = 0.5          # transcripts rank below notes at equal rank
RECENCY_DAYS = 180
MISSING_AGE_DAYS = 365    # notes without `captured:` get the bonus of a year-old note
SUPERSEDED_FACTOR = 0.8
CANDIDATES = 200          # rows pulled from each list before fusion
WEAK_COVERAGE = 0.5       # top hits below this share of the query's weight: treat as a miss
WEAK_TOP = 3              # hits checked for the weak-match warning

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bya29\.[A-Za-z0-9._-]{20,}"),
    re.compile(r"\baas_et/[A-Za-z0-9._-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)(\s*[:=]\s*)(\"[^\"]{6,}\"|'[^']{6,}'|[^\s\"',;]{6,})"),
]


@dataclass
class Row:
    source: str
    path: str
    chunk: int
    ts: str | None
    title: str
    content: str
    superseded: int = 0
    status: str = ""


# --- locations -------------------------------------------------------------------------

def default_db_path() -> Path:
    env = os.environ.get("PAWL_MEMORY_DB")
    if env:
        return Path(env)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "pawl-memory" / "kb.sqlite"


def default_memory_base() -> Path | None:
    try:
        import memory_common  # type: ignore[import-not-found]
    except ImportError:
        return None
    base = memory_common.resolve_memory_base()
    return Path(base) if base else None


def default_sessions_dir() -> Path:
    return Path(os.environ.get("PAWL_MEMORY_SESSIONS") or Path.home() / ".claude" / "projects")


# --- parsing ---------------------------------------------------------------------------

def mask_secrets(text: str) -> str:
    for pat in SECRET_PATTERNS:
        if pat.groups >= 2:
            text = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}[MASKED]", text)
        else:
            text = pat.sub("[MASKED]", text)
    return text


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    # Notes written on Windows can have CRLF line endings.
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    meta: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip("\"'")
    return meta, text[end + 5:]


def iso_date(value: str | None) -> str | None:
    if not value:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return m.group(1) if m else None


def first_heading(body: str) -> str | None:
    for line in body.splitlines()[:20]:
        if line.startswith("# "):
            return line[2:].strip()
    return None


def learning_rows(path: Path, text: str) -> list[Row]:
    meta, body = split_frontmatter(text)
    title = meta.get("topic") or first_heading(body) or path.stem
    status = meta.get("status", "").lower()
    superseded = 1 if status == "superseded" else 0
    content = f"{path.stem}\n{meta.get('tags', '')}\n{body}"
    return [Row("learning", str(path), 0, iso_date(meta.get("captured")), title, content, superseded,
                status)]


def entity_rows(path: Path, text: str) -> list[Row]:
    """One row per `## ` section, so a hit points at the part of the page that matched."""
    meta, body = split_frontmatter(text)
    name = meta.get("entity") or path.stem
    ts = iso_date(meta.get("compiled"))
    sections = re.split(r"(?m)^(?=## )", body)
    rows = []
    for i, sec in enumerate(s for s in sections if s.strip()):
        head = next(l for l in sec.splitlines() if l.strip()).lstrip("#").strip()
        rows.append(Row("entity", str(path), i, ts, f"{name} > {head}", sec))
    return rows


def _content_text(content: object) -> Iterator[str]:
    if isinstance(content, str):
        yield content
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            yield str(block.get("text", ""))
        elif kind == "tool_use":
            yield f"[tool {block.get('name')}] {json.dumps(block.get('input', {}), ensure_ascii=False)}"
        elif kind == "tool_result":
            inner = block.get("content")
            text = inner if isinstance(inner, str) else " ".join(_content_text(inner))
            yield f"[result] {text[:TOOL_RESULT_CHARS]}"


def session_entrypoint(path: Path) -> str | None:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"type":"user"' not in line and '"type": "user"' not in line:
                continue
            try:
                return json.loads(line).get("entrypoint")
            except json.JSONDecodeError:
                return None
    return None


def session_rows(path: Path) -> list[Row]:
    title = ""
    messages: list[tuple[str | None, str]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = rec.get("type")
            if kind == "ai-title":
                title = rec.get("aiTitle") or title
            if kind not in ("user", "assistant"):
                continue
            msg = rec.get("message") or {}
            text = "\n".join(t for t in _content_text(msg.get("content")) if t.strip())
            if text.strip():
                messages.append((iso_date(rec.get("timestamp")), f"[{kind}] {text}"))
    if not messages:
        return []
    if not title:
        title = next((t[7:87] for _, t in messages if t.startswith("[user]")), path.stem)
    rows: list[Row] = []
    buf: list[str] = []
    size = 0
    ts = messages[0][0]
    for msg_ts, text in messages:
        if size and size + len(text) > CHUNK_CHARS:
            rows.append(Row("session", str(path), len(rows), ts, title, mask_secrets("\n".join(buf))))
            buf, size, ts = [], 0, msg_ts
        buf.append(text[: CHUNK_CHARS * 2])
        size += len(text)
    rows.append(Row("session", str(path), len(rows), ts, title, mask_secrets("\n".join(buf))))
    return rows


# --- database --------------------------------------------------------------------------

def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Several sessions can search at once: wait on a busy writer instead of failing.
    con = sqlite3.connect(db_path, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, path TEXT NOT NULL,
            chunk INTEGER NOT NULL, ts TEXT, title TEXT, content TEXT,
            superseded INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS docs_path ON docs(path);
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            title, content, content='docs', content_rowid='id',
            tokenize='porter unicode61 remove_diacritics 2');
        CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
            INSERT INTO docs_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, title, content)
            VALUES ('delete', old.id, old.title, old.content);
        END;
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY, source TEXT, size INTEGER, mtime_ns INTEGER, hash TEXT);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        """
    )
    if "status" not in {r[1] for r in con.execute("PRAGMA table_info(docs)")}:
        # Schema 1 index: add the column and forget the hashes of notes and entity pages,
        # so the next ingest re-reads them and fills it. Transcripts keep '' and are not
        # re-read, because that is slow.
        con.execute("ALTER TABLE docs ADD COLUMN status TEXT NOT NULL DEFAULT ''")
        con.execute("DELETE FROM files WHERE source IN ('learning', 'entity')")
    con.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    con.commit()
    return con


def replace_rows(con: sqlite3.Connection, path: str, rows: Iterable[Row]) -> int:
    con.execute("DELETE FROM docs WHERE path = ?", (path,))
    n = 0
    for r in rows:
        con.execute(
            "INSERT INTO docs(source, path, chunk, ts, title, content, superseded, status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (r.source, r.path, r.chunk, r.ts, r.title, r.content, r.superseded, r.status),
        )
        n += 1
    return n


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def ingest(con: sqlite3.Connection, memory_base: Path | None, sessions_dir: Path | None,
           full: bool = False) -> dict[str, int]:
    """Incremental: a file is re-read only when size or mtime moved, and re-indexed only
    when its content hash changed. Files that disappeared lose their rows."""
    if full:
        con.execute("DELETE FROM docs")
        con.execute("DELETE FROM files")
    known = {p: (s, m, h) for p, s, m, h in con.execute("SELECT path, size, mtime_ns, hash FROM files")}
    seen: set[str] = set()
    stats = {"indexed": 0, "rows": 0, "skipped_sdk": 0, "removed": 0}

    def candidates() -> Iterator[tuple[str, Path]]:
        if memory_base:
            for p in sorted((memory_base / "LEARNING").glob("*.md")):
                if p.name != "INDEX.md":
                    yield "learning", p
            for p in sorted((memory_base / "entities").glob("*.md")):
                yield "entity", p
        if sessions_dir and sessions_dir.is_dir():
            for p in sorted(sessions_dir.glob("*/*.jsonl")):
                yield "session", p

    for source, p in candidates():
        key = str(p)
        seen.add(key)
        try:
            st = p.stat()
        except OSError:
            continue
        prev = known.get(key)
        if prev and prev[0] == st.st_size and prev[1] == st.st_mtime_ns:
            continue
        if source == "session":
            if prev and prev[2] == "skip-sdk":
                con.execute("UPDATE files SET size=?, mtime_ns=? WHERE path=?", (st.st_size, st.st_mtime_ns, key))
                continue
            if session_entrypoint(p) == "sdk-cli":
                con.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                            (key, source, st.st_size, st.st_mtime_ns, "skip-sdk"))
                stats["skipped_sdk"] += 1
                continue
        data = p.read_bytes()
        digest = _sha1(data)
        if prev and prev[2] == digest:
            con.execute("UPDATE files SET size=?, mtime_ns=? WHERE path=?", (st.st_size, st.st_mtime_ns, key))
            continue
        text = data.decode("utf-8", errors="replace")
        if source == "learning":
            rows = learning_rows(p, text)
        elif source == "entity":
            rows = entity_rows(p, text)
        else:
            rows = session_rows(p)
        stats["rows"] += replace_rows(con, key, rows)
        stats["indexed"] += 1
        con.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                    (key, source, st.st_size, st.st_mtime_ns, digest))
    for gone in set(known) - seen:
        con.execute("DELETE FROM docs WHERE path = ?", (gone,))
        con.execute("DELETE FROM files WHERE path = ?", (gone,))
        stats["removed"] += 1
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    con.execute("INSERT OR REPLACE INTO meta VALUES ('last_ingest', ?)", (now,))
    con.commit()
    return stats


# --- search ----------------------------------------------------------------------------

def query_terms(query: str) -> list[str]:
    words = [w for w in re.findall(r"\w+", query, flags=re.UNICODE) if len(w) >= 2]
    return list(dict.fromkeys(words))


def fts_query(query: str) -> str | None:
    terms = query_terms(query)
    if not terms:
        return None
    return " OR ".join(f'"{w}"' for w in terms)


def recency_factor(ts: str | None, today: date) -> float:
    try:
        age = (today - date.fromisoformat(ts)).days if ts else MISSING_AGE_DAYS
    except ValueError:
        age = MISSING_AGE_DAYS
    # Halves at most: an old note still wins when nothing newer matches.
    return 0.5 + 0.5 * math.exp(-max(age, 0) / RECENCY_DAYS)


@dataclass
class Hit:
    score: float
    source: str
    path: str
    ts: str | None
    title: str
    snippet: str
    superseded: int
    rowid: int = 0
    status: str = ""


def search(con: sqlite3.Connection, query: str, after: str | None = None,
           source: str | None = None, limit: int = 8, today: date | None = None) -> list[Hit]:
    match = fts_query(query)
    if not match:
        return []
    today = today or date.today()
    lists = {"notes": ("learning", "entity"), "raw": ("session",)}
    fused: dict[int, float] = {}
    rows: dict[int, tuple] = {}
    for name, sources in lists.items():
        wanted = [s for s in sources if source in (None, s)]
        if not wanted:
            continue
        sql = (
            "SELECT d.id, d.source, d.path, d.ts, d.title, d.superseded, d.status, "
            "snippet(docs_fts, 1, '[', ']', ' ... ', 24) "
            "FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid "
            f"WHERE docs_fts MATCH ? AND d.source IN ({','.join('?' * len(wanted))})"
        )
        params: list[object] = [match, *wanted]
        if after:
            sql += " AND d.ts >= ?"
            params.append(after)
        sql += " ORDER BY bm25(docs_fts, 3.0, 1.0) LIMIT ?"
        params.append(CANDIDATES)
        weight = RAW_WEIGHT if name == "raw" else 1.0
        for rank, r in enumerate(con.execute(sql, params), start=1):
            fused[r[0]] = fused.get(r[0], 0.0) + weight / (RRF_K + rank)
            rows[r[0]] = r
    best: dict[str, Hit] = {}
    for rid, base in fused.items():
        _, src, path, ts, title, superseded, status, snip = rows[rid]
        score = base * recency_factor(ts, today)
        if superseded:
            score *= SUPERSEDED_FACTOR
        # A hypothesis note keeps its score on purpose: it is only labelled.
        hit = Hit(score, src, path, ts, title, " ".join(snip.split()), superseded, rid, status)
        # One hit per file: five chunks of the same transcript crowd out everything else.
        if path not in best or best[path].score < score:
            best[path] = hit
    return sorted(best.values(), key=lambda h: h.score, reverse=True)[:limit]


def weak_match(con: sqlite3.Connection, query: str, hits: list[Hit]) -> str | None:
    terms = query_terms(query)
    if len(terms) < 2 or not hits:
        return None
    rows = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    df = {t: con.execute("SELECT COUNT(*) FROM docs_fts WHERE docs_fts MATCH ?",
                         (f'"{t}"',)).fetchone()[0] for t in terms}
    # Rare words carry the meaning: matching "the" or "text" proves nothing, "gimbal" does.
    idf = {t: math.log((rows + 1) / (df[t] + 1)) for t in terms}
    total = sum(idf.values())
    if total == 0:
        return None
    top = hits[:WEAK_TOP]
    matched = [{t for t in terms if con.execute(
        "SELECT 1 FROM docs_fts WHERE docs_fts MATCH ? AND rowid = ?", (f'"{t}"', h.rowid)).fetchone()}
        for h in top]
    best = max(sum(idf[t] for t in m) for m in matched) / total
    # A long query of common words can pass the coverage bar while every top hit misses
    # the one word that names the problem; a larger corpus makes that more likely.
    peak = max(idf.values())
    rarest = [t for t in terms if idf[t] == peak]  # ties: any of them in a top hit is enough
    rarest_missed = not any(m.intersection(rarest) for m in matched)
    if best >= WEAK_COVERAGE and not rarest_missed:
        return None
    verb = "hits cover" if len(top) > 1 else "hit covers"
    msg = (f"Weak match: the top {len(top)} {verb} {math.floor(best * 100)}% of the query "
           "(rare words weigh more).")
    if rarest_missed and df[rarest[0]] > 0:
        msg += f" None of them contains the rarest word: {', '.join(rarest)}."
    missing = [t for t in terms if df[t] == 0]
    if missing:
        msg += f" Not in the index: {', '.join(missing)}."
    return msg + " Treat it as a miss: retry with other words (English, tool names, the symptom), then grep."


def header(con: sqlite3.Connection) -> str:
    counts = dict(con.execute("SELECT source, COUNT(*) FROM docs GROUP BY source"))
    total = sum(counts.values())
    last = con.execute("SELECT value FROM meta WHERE key='last_ingest'").fetchone()
    parts = ", ".join(f"{k} {counts.get(k, 0)}" for k in ("learning", "entity", "session"))
    return (f"kb: {total} rows ({parts}) | last ingest {last[0] if last else 'never'} "
            f"| machine {socket.gethostname()} | sessions are this machine's only")


def format_hits(hits: list[Hit]) -> str:
    if not hits:
        return "No match. Try once more with different distinctive words, then fall back to grep."
    out = []
    for i, h in enumerate(hits, 1):
        flag = " [SUPERSEDED]" if h.superseded else " [HYPOTHESIS]" if h.status == "hypothesis" else ""
        out.append(f"{i}. {h.ts or '????-??-??'}  {h.source}{flag}  {h.title}")
        out.append(f"   {h.snippet}")
        out.append(f"   -> {h.path}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("--after")
    s.add_argument("--source", choices=["learning", "entity", "session"])
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--no-ingest", action="store_true")
    i = sub.add_parser("ingest")
    i.add_argument("--full", action="store_true")
    sub.add_parser("stats")
    args = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows cp1252 consoles choke on accents
    con = connect(default_db_path())
    try:
        return _run(con, args)
    finally:
        con.close()


def _run(con: sqlite3.Connection, args: argparse.Namespace) -> int:
    memory_base = default_memory_base()
    if memory_base is None:
        print("kb: MEMORY not found (run install.py or set PAWL_MEMORY_DIR); indexing sessions only.", file=sys.stderr)
    if args.cmd == "ingest" or (args.cmd == "search" and not args.no_ingest):
        st = ingest(con, memory_base, default_sessions_dir(), full=getattr(args, "full", False))
        if args.cmd == "ingest":
            print(f"ingest: {st['indexed']} files re-indexed, {st['rows']} rows, "
                  f"{st['skipped_sdk']} claude -p runs skipped, {st['removed']} removed")
    print(header(con))
    if args.cmd == "search":
        hits = search(con, args.query, args.after, args.source, args.limit)
        warning = weak_match(con, args.query, hits)
        if warning:
            print(warning)
        print(format_hits(hits))
    return 0


if __name__ == "__main__":
    sys.exit(main())
