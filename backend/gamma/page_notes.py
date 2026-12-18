"""Page notes: account-private notes, plus notes shared with a workspace.

These are independent of the page's block tree (the existing notes and
highlights stay where they are).  A private note is keyed by its owner and
page; sharing moves the row to ``shared_notes`` and records the author, so a
workspace backup carries shared notes but never private ones.
"""

from __future__ import annotations

import uuid

PRIVATE_COLUMNS = "id, page_id, user_id, title, body, allow_edit, created_at, updated_at"
SHARED_COLUMNS = "id, page_id, owner_id, author_name, title, body, allow_edit, created_at, updated_at"


def page_exists(conn, page_id: str) -> bool:
    """A page root is the one block whose page_id is its own id."""
    return bool(conn.execute(
        "SELECT 1 FROM unified_blocks WHERE id = ? AND page_id = ?", (page_id, page_id)).fetchone())


def private_notes(conn, page_id: str, user_id: str) -> list[tuple]:
    return conn.execute(
        f"SELECT {PRIVATE_COLUMNS} FROM private_notes WHERE page_id = ? AND user_id = ? "
        "ORDER BY updated_at DESC, id DESC", (page_id, user_id)).fetchall()


def shared_notes(conn, page_id: str) -> list[tuple]:
    return conn.execute(
        f"SELECT {SHARED_COLUMNS} FROM shared_notes WHERE page_id = ? "
        "ORDER BY updated_at DESC, id DESC", (page_id,)).fetchall()


def private_row(conn, note_id: str, user_id: str):
    return conn.execute(
        f"SELECT {PRIVATE_COLUMNS} FROM private_notes WHERE id = ? AND user_id = ?",
        (note_id, user_id)).fetchone()


def shared_row(conn, note_id: str):
    return conn.execute(
        f"SELECT {SHARED_COLUMNS} FROM shared_notes WHERE id = ?", (note_id,)).fetchone()


def new_note_id() -> str:
    return uuid.uuid4().hex


def _plain(text: str, limit: int = 6000) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "\n… (truncated)"


def context_lines(conn, page_id: str, user_id: str) -> list[str]:
    """The page's note text for the requesting account: its private notes
    plus every shared note, with authors named."""
    lines: list[str] = []
    for title, body in conn.execute(
            "SELECT title, body FROM private_notes WHERE page_id = ? AND user_id = ? "
            "ORDER BY updated_at DESC", (page_id, user_id)):
        label = (title or "Untitled note").strip()
        text = _plain(body)
        if text:
            lines.append(f"- (private) {label}: {text}")
    for title, body, author in conn.execute(
            "SELECT title, body, author_name FROM shared_notes WHERE page_id = ? "
            "ORDER BY updated_at DESC", (page_id,)):
        label = (title or "Untitled note").strip()
        text = _plain(body)
        if text:
            lines.append(f"- (shared by {author or 'a member'}) {label}: {text}")
    return lines


def search(conn, q: str, user_id: str, limit: int, page_ids: set[str] | None = None) -> list[dict]:
    """Substring search over the requester's private notes and all shared
    notes.  This is intentionally independent of the block FTS index: private
    rows must never be indexed into the workspace's shared index."""
    q = (q or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    out: list[dict] = []
    private = conn.execute(
        "SELECT id, page_id, title, body FROM private_notes WHERE user_id = ? "
        "AND (title LIKE ? OR body LIKE ?) ORDER BY updated_at DESC LIMIT ?",
        (user_id, like, like, limit)).fetchall()
    shared = conn.execute(
        "SELECT id, page_id, title, body, author_name FROM shared_notes "
        "WHERE title LIKE ? OR body LIKE ? ORDER BY updated_at DESC LIMIT ?",
        (like, like, limit)).fetchall()
    for kind, rows in (("private", private), ("shared", shared)):
        for row in rows:
            if page_ids is not None and row[1] not in page_ids:
                continue
            body = row[3] or ""
            at = body.lower().find(q.lower())
            snippet = body[max(0, at - 80): at + len(q) + 120] if at >= 0 else body[:200]
            out.append({
                "source": "page_notes", "kind": kind, "note_id": row[0], "page_id": row[1],
                "title": row[2] or "Untitled note", "snippet": snippet,
                **({"author": row[4] or ""} if kind == "shared" else {}),
            })
    return out[:limit]
