"""Private and shared page notes (docs/dev/page_notes.md).

The existing page block tree is unchanged: these are additional, independent
notes.  Each account keeps any number of private notes per page; the owner of
a private note may share it with a shared workspace, where every member sees
it with its author.  A shared note is editable by its owner; other members
may edit it only while its `allow_edit` switch is on.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import page_notes, workspaces
from ..auth import is_token, require_ws, resolve_ws, share_scope, signed_in
from ..db import account_name, connect_pages_db, connect_users_db, page_now
from ..json_response import OrjsonResponse

router = APIRouter(prefix="/api/notes", tags=["notes"])


class NoteCreate(BaseModel):
    page_id: str
    title: str = ""
    body: str = ""
    allow_edit: bool = False


class NoteUpdate(BaseModel):
    title: str | None = None
    body: str | None = None
    allow_edit: bool | None = None


class NoteShare(BaseModel):
    shared: bool
    allow_edit: bool | None = None


def _read_scope(request: Request):
    """(workspace, user id, share scope) for a read.

    A share visitor has no account and sees only the page's shared notes.
    """
    scope = share_scope(request)
    if scope is not None:
        return resolve_ws(request), "", scope
    user_id = signed_in(request)
    return require_ws(request), user_id, None


def _write_scope(request: Request) -> tuple[str, str]:
    """(workspace, and the account writing) — session or a write token.

    A read token is refused through require_ws's token-scope check, while a
    session viewer may still author their own private notes.
    """
    if request.query_params.get("share"):
        raise HTTPException(status_code=403, detail="shared notes are read-only")
    user_id = signed_in(request)
    ws = require_ws(request)
    if is_token(request):
        require_ws(request, write=True)
    return ws, user_id


def _page(conn, page_id: str) -> None:
    if not page_notes.page_exists(conn, page_id):
        raise HTTPException(status_code=404, detail="page not found")


def _private_out(row) -> dict:
    return {
        "id": row[0], "page_id": row[1], "title": row[3] or "", "body": row[4] or "",
        "allow_edit": bool(row[5]), "created_at": row[6], "updated_at": row[7],
        "private": True, "is_owner": True, "can_edit": True,
    }


def _shared_out(row, user_id: str, *, can_edit: bool | None = None) -> dict:
    owner = row[2]
    allowed = bool(row[6])
    is_owner = bool(user_id) and owner == user_id
    can = (is_owner or allowed) if can_edit is None else can_edit
    return {
        "id": row[0], "page_id": row[1], "owner_id": owner, "author_name": row[3] or "",
        "title": row[4] or "", "body": row[5] or "", "allow_edit": allowed,
        "created_at": row[7], "updated_at": row[8],
        "private": False, "is_owner": is_owner, "can_edit": can,
    }


@router.get("")
def list_notes(request: Request, page_id: str = ""):
    """The page's notes for the requester: their private notes and the
    workspace's shared notes (never another account's private notes)."""
    ws, user_id, scope = _read_scope(request)
    if not page_id:
        raise HTTPException(status_code=400, detail="page_id is required")
    with connect_pages_db(ws) as conn:
        _page(conn, page_id)
        if scope is not None and not scope.allows_page(conn, page_id):
            raise HTTPException(status_code=403, detail="notes are outside the shared page")
        shared = [_shared_out(r, user_id, can_edit=False if scope is not None else None)
                  for r in page_notes.shared_notes(conn, page_id)]
        private = [] if scope is not None else [_private_out(r) for r in page_notes.private_notes(conn, page_id, user_id)]
    return OrjsonResponse({
        "private": private, "shared": shared,
        "shared_workspace": workspaces.get(ws).get("kind") == "shared",
    })


@router.post("")
def create_note(payload: NoteCreate, request: Request):
    ws, user_id = _write_scope(request)
    title = (payload.title or "").strip() or "Untitled note"
    with connect_pages_db(ws) as conn:
        _page(conn, payload.page_id)
        note_id = page_notes.new_note_id()
        now = page_now()
        conn.execute(
            "INSERT INTO private_notes (id, page_id, user_id, title, body, allow_edit, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (note_id, payload.page_id, user_id, title, payload.body or "", int(payload.allow_edit), now, now))
        conn.commit()
        row = page_notes.private_row(conn, note_id, user_id)
    return _private_out(row)


@router.put("/{note_id}")
def update_note(note_id: str, payload: NoteUpdate, request: Request):
    """Update a private note (owner) or a shared note (owner, or another
    member when allow_edit is on).  Only the owner can change allow_edit."""
    ws, user_id = _write_scope(request)
    with connect_pages_db(ws) as conn:
        private = page_notes.private_row(conn, note_id, user_id)
        if private:
            sets, params = [], []
            if payload.title is not None:
                sets.append("title = ?"); params.append((payload.title or "").strip() or "Untitled note")
            if payload.body is not None:
                sets.append("body = ?"); params.append(payload.body or "")
            if payload.allow_edit is not None:
                sets.append("allow_edit = ?"); params.append(int(payload.allow_edit))
            if sets:
                sets.append("updated_at = ?"); params.append(page_now())
                conn.execute(f"UPDATE private_notes SET {', '.join(sets)} WHERE id = ? AND user_id = ?",
                             (*params, note_id, user_id))
                conn.commit()
            return _private_out(page_notes.private_row(conn, note_id, user_id))
        shared = page_notes.shared_row(conn, note_id)
        if not shared:
            raise HTTPException(status_code=404, detail="note not found")
        owner = shared[2] == user_id
        if not owner and not shared[6]:
            raise HTTPException(status_code=403, detail="this note is read-only")
        if not owner and payload.allow_edit is not None:
            raise HTTPException(status_code=403, detail="only the author can change who may edit")
        sets, params = [], []
        if payload.title is not None:
            sets.append("title = ?"); params.append((payload.title or "").strip() or "Untitled note")
        if payload.body is not None:
            sets.append("body = ?"); params.append(payload.body or "")
        if payload.allow_edit is not None:
            sets.append("allow_edit = ?"); params.append(int(payload.allow_edit))
        if sets:
            sets.append("updated_at = ?"); params.append(page_now())
            conn.execute(f"UPDATE shared_notes SET {', '.join(sets)} WHERE id = ?", (*params, note_id))
            conn.commit()
        return _shared_out(page_notes.shared_row(conn, note_id), user_id)


@router.post("/{note_id}/share")
def share_note(note_id: str, payload: NoteShare, request: Request):
    """Move an owner's private note between private and shared.

    Sharing is only offered in shared workspaces.  The row keeps its id and
    content; unsharing returns it to the owner's private notes.
    """
    ws, user_id = _write_scope(request)
    with connect_pages_db(ws) as conn:
        if payload.shared:
            row = page_notes.private_row(conn, note_id, user_id)
            if not row:
                raise HTTPException(status_code=404, detail="private note not found")
            if workspaces.get(ws).get("kind") != "shared":
                raise HTTPException(status_code=400, detail="only a shared workspace can share notes")
            with connect_users_db() as users:
                author = account_name(users, user_id) or "a member"
            allow = int(row[5] if payload.allow_edit is None else payload.allow_edit)
            conn.execute(
                "INSERT INTO shared_notes (id, page_id, owner_id, author_name, title, body, allow_edit, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (row[0], row[1], user_id, author, row[3], row[4], allow, row[6], page_now()))
            conn.execute("DELETE FROM private_notes WHERE id = ?", (row[0],))
            conn.commit()
            return _shared_out(page_notes.shared_row(conn, note_id), user_id)
        row = page_notes.shared_row(conn, note_id)
        if not row:
            raise HTTPException(status_code=404, detail="shared note not found")
        if row[2] != user_id:
            raise HTTPException(status_code=403, detail="only the author can unshare this note")
        conn.execute(
            "INSERT INTO private_notes (id, page_id, user_id, title, body, allow_edit, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (row[0], row[1], user_id, row[4], row[5], row[6], row[7], page_now()))
        conn.execute("DELETE FROM shared_notes WHERE id = ?", (row[0],))
        conn.commit()
        return _private_out(page_notes.private_row(conn, note_id, user_id))


@router.delete("/{note_id}")
def delete_note(note_id: str, request: Request):
    """Delete a note; only its owner may delete it."""
    ws, user_id = _write_scope(request)
    with connect_pages_db(ws) as conn:
        private = page_notes.private_row(conn, note_id, user_id)
        if private:
            conn.execute("DELETE FROM private_notes WHERE id = ? AND user_id = ?", (note_id, user_id))
            conn.commit()
            return {"ok": True}
        shared = page_notes.shared_row(conn, note_id)
        if not shared:
            raise HTTPException(status_code=404, detail="note not found")
        if shared[2] != user_id:
            raise HTTPException(status_code=403, detail="only the author can delete this note")
        conn.execute("DELETE FROM shared_notes WHERE id = ?", (note_id,))
        conn.commit()
    return {"ok": True}
