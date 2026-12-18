"""AI chat persistence: the active conversation per account and bucket, plus
its per-account history.

Bucket keys are a block id — the focused page's, or a folder's (the folder
view's chat, one conversation per folder) — or "home" (the library-root
chat). A folder's chat follows the folder through renames and moves without
anything to update.

The private tables live in the workspace's pages.db beside the pages they
are about, so the workspace still has one data directory, but every row is
keyed by the account.  A member's conversation is only ever read or written
for that account; notes, highlights, comments and the pages themselves stay
shared.  The old `chats` / `chat_history` tables are left in place as legacy
shared chats and are not served by these routes.

`private_chats` holds ONE active conversation per `(user_id, bucket)` (what
ChatDock shows and autosaves); `private_chat_history` holds that account's
earlier conversations. "New chat" archives the active one into history and
opening a history entry swaps it back — the client sends its current messages
with both calls, so nothing still sitting in the autosave debounce is lost.
Titles are user-given, else derived from the first user message when a
conversation is archived.

Several tabs of the same account may hold the same conversation, so its
writes are conditional: the active row's ``updated_at`` is its version, a
client sends the one it last read or wrote, and a save made from an older
copy is refused with 409 and the stored conversation for the client to merge
(chat/chatSession.js). "New chat" or opening an entry from an older copy
archives the newer stored conversation too instead of deleting it. Any
workspace member (a viewer too) can save their own private conversation;
share-link visitors and guests cannot read or write the server-side chat. An
integration token reaches only its own account's rows (read, or write with
its write scope).

Either conversation downloads as a file to keep, its pictures beside it
(``POST /export``, ``GET /api/chat-history/{id}/export``; gamma/chat_export.py).
"""

import json
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import skills
from ..auth import is_token, require_ws, resolve_ws, share_scope, signed_in
from ..blocks_store import FOLDERS
from ..chat_export import export_file
from ..db import connect_pages_db, page_now, stamp_after
from ..json_response import OrjsonResponse
from ..ops import StorableBody
from ..storage import attachment_disposition


router = APIRouter(prefix="/api/chats", tags=["chats"])
history_router = APIRouter(prefix="/api/chat-history", tags=["chats"])

TITLE_MAX = 80
HISTORY_LIST_CAP = 200


def _private_chat(request: Request, write: bool = True) -> tuple[str, str]:
    """The workspace and account of a private-chat request.

    A share link or an anonymous visitor never gets the workspace's chat rows:
    a conversation is account-private even when the page it belongs to is
    shared.  An integration token reaches only its own account's rows (a read
    token reads, a write token may write); viewers are members and may save
    their own chat, while page editing still uses the ordinary workspace
    permissions.
    """
    if request.query_params.get("share"):
        raise HTTPException(status_code=403, detail="shared chat is read-only")
    # An integration token is bound to one account and workspace, so it can
    # use the same private rows as that account (a read token stays read-only
    # through require_ws's token-scope check).  A session viewer may write
    # their own private chat even though they cannot edit the page.
    user_id = signed_in(request)
    ws = require_ws(request)
    if write and is_token(request):
        require_ws(request, write=True)
    return ws, user_id


class ChatSaveRequest(StorableBody):
    messages: list | None = None   # None = keep the stored messages (a rename)
    title: str | None = None       # None = keep the stored title
    # The version (the active row's updated_at) the client's copy is based
    # on, "" = it saw no conversation; None = unconditional (a script or a
    # test seeding the conversation; the app always sends a version).
    updated_at: str | None = None


class ChatArchiveRequest(StorableBody):
    bucket: str
    messages: list = []   # the client's current conversation (authoritative)
    title: str = ""
    # The version the client's copy is based on (see ChatSaveRequest); None
    # files the copy and drops the stored one unchecked (a script or a test).
    updated_at: str | None = None
    discard: bool = False  # Alt+click New chat: the client's copy goes instead of into history


class ChatTitleRequest(StorableBody):
    title: str


class ChatDeleteRequest(StorableBody):
    ids: list[str] = []


class ChatExportRequest(StorableBody):
    bucket: str = ""
    messages: list = []  # the tab's copy: a viewer's is never saved, a reply may be in the autosave debounce
    title: str = ""


def _clean_title(raw) -> str:
    return " ".join(str(raw or "").split())[:TITLE_MAX]


def _first_user_text(messages: list) -> str:
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "user":
            return str(m.get("text") or m.get("content") or "")
    return ""


def derive_title(messages: list) -> str:
    """The first user message's title (skills.title: its first line that is
    no quote, the skills' mentions in it), for a conversation the user never
    named, as the chat's header shows it."""
    first = next((m for m in messages or [] if isinstance(m, dict) and m.get("role") == "user"), {})
    return skills.title({**first, "text": _first_user_text(messages)})


def _preview(messages: list) -> str:
    return " ".join(_first_user_text(messages).split())[:120]


def _message_key(message) -> str:
    """A message's identity: its client-minted ``id``, else its content."""
    if isinstance(message, dict) and message.get("id"):
        return str(message["id"])
    return json.dumps(message, sort_keys=True)


def _holds(messages: list, others: list) -> bool:
    """Every message of ``others`` is in ``messages``."""
    keys = {_message_key(m) for m in messages}
    return all(_message_key(m) in keys for m in others)


def _file(database, bucket: str, user_id: str, messages: list, title: str, now: str) -> str:
    entry_id = uuid.uuid4().hex
    database.execute(
        "INSERT INTO private_chat_history (id, bucket, user_id, title, messages, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry_id, bucket, user_id, title, json.dumps(messages), now, now),
    )
    return entry_id


def _file_shared(database, bucket: str, messages: list, title: str, now: str) -> str:
    """File a legacy shared conversation; only file_into_home uses this."""
    entry_id = uuid.uuid4().hex
    database.execute(
        "INSERT INTO chat_history (id, bucket, title, messages, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (entry_id, bucket, title, json.dumps(messages), now, now),
    )
    return entry_id


def _archive(database, bucket: str, user_id: str, messages: list, title: str, seen: str | None = None,
             discard: bool = False) -> str | None:
    """Move a non-empty conversation into the bucket's history and clear the
    active row. Returns the new history id, or None when there was nothing
    to keep (the active row is cleared either way).

    ``seen`` is the version the client's copy is based on. When the stored
    conversation moved on since (another tab or member kept talking), it is
    archived too instead of being deleted — unless the client's copy already
    holds all of it; and when the stored one holds all of the client's, only
    the stored one is kept. ``discard`` drops the client's copy rather than
    filing it; a newer stored one is still archived as above."""
    now = page_now()
    row = database.execute(
        "SELECT title, messages, updated_at FROM private_chats WHERE bucket = ? AND user_id = ?",
        (bucket, user_id)).fetchone()
    database.execute("DELETE FROM private_chats WHERE bucket = ? AND user_id = ?", (bucket, user_id))
    stored_title = (row[0] if row else "") or ""
    entry_id = None
    if row and seen is not None and seen != row[2]:
        stored = json.loads(row[1] or "[]")
        if stored and not _holds(messages, stored):
            entry_id = _file(database, bucket, user_id, stored, stored_title or derive_title(stored), now)
            if _holds(stored, messages):
                messages = []
    if not messages or discard:
        return entry_id
    title = _clean_title(title) or stored_title or derive_title(messages)
    return _file(database, bucket, user_id, messages, title, now)


def file_into_home(database, buckets) -> dict[str, str]:
    """File every account's conversations of deleted-folder buckets into its
    own library chat history (``home``), and also preserve any legacy shared
    chats still in the old tables.  Returns ``{history id: bucket}`` for the
    conversations moved, what ``chats_back`` restores on a folder-delete
    revert."""
    now = page_now()
    ids = json.dumps(sorted(buckets))
    moved = {}
    # Legacy shared rows (kept for upgrades; new writes never use them).
    moved.update(dict(database.execute(
        "SELECT id, bucket FROM chat_history WHERE bucket IN (SELECT value FROM json_each(?))", (ids,)).fetchall()))
    database.execute("UPDATE chat_history SET bucket = 'home' WHERE bucket IN (SELECT value FROM json_each(?))", (ids,))
    for bucket, title, raw in database.execute(
            "SELECT bucket, title, messages FROM chats WHERE bucket IN (SELECT value FROM json_each(?))",
            (ids,)).fetchall():
        database.execute("DELETE FROM chats WHERE bucket = ?", (bucket,))
        messages = json.loads(raw or "[]")
        if messages:
            moved[_file_shared(database, "home", messages, title or derive_title(messages), now)] = bucket
    # Per-account private rows: keep each conversation in its own account's
    # home bucket.  The user_id is deliberately not part of the return value:
    # chats_back restores by the globally unique history id.
    for entry_id, bucket in database.execute(
            "SELECT id, bucket FROM private_chat_history WHERE bucket IN (SELECT value FROM json_each(?))",
            (ids,)).fetchall():
        moved[entry_id] = bucket
    database.execute(
        "UPDATE private_chat_history SET bucket = 'home' "
        "WHERE bucket IN (SELECT value FROM json_each(?))", (ids,))
    for bucket, user_id, title, raw in database.execute(
            "SELECT bucket, user_id, title, messages FROM private_chats "
            "WHERE bucket IN (SELECT value FROM json_each(?))", (ids,)).fetchall():
        database.execute("DELETE FROM private_chats WHERE bucket = ? AND user_id = ?", (bucket, user_id))
        messages = json.loads(raw or "[]")
        if messages:
            moved[_file(database, "home", user_id, messages, title or derive_title(messages), now)] = bucket
    return moved


def chats_back(database, moved: dict) -> int:
    """The conversations ``file_into_home`` moved (``{history id: bucket}``)
    put back in their folders' histories, where the folder is there again
    and the conversation still in the library chat's history, inside the
    caller's transaction: a reverted folder deletion. A conversation the
    user deleted or that was filed elsewhere since stays as it is. Returns
    how many came back."""
    back = 0
    for entry_id, bucket in moved.items():
        if isinstance(entry_id, str) and isinstance(bucket, str) and database.execute(
                "SELECT 1 FROM unified_blocks WHERE id = ? AND page_id = ?", (bucket, FOLDERS)).fetchone():
            back += database.execute("UPDATE chat_history SET bucket = ? WHERE id = ? AND bucket = 'home'",
                                     (bucket, entry_id)).rowcount
            back += database.execute(
                "UPDATE private_chat_history SET bucket = ? WHERE id = ? AND bucket = 'home'",
                (bucket, entry_id)).rowcount
    return back


def _export(ws: str, bucket: str, messages: list, title: str) -> Response:
    """A conversation as its download (gamma/chat_export.py): the .md, or a
    zip of it and the pictures it shows."""
    with connect_pages_db(ws) as database:
        data, name, media_type = export_file(ws, database, messages,
                                             _clean_title(title) or derive_title(messages) or "AI chat", bucket)
    return Response(data, media_type=media_type, headers={"Content-Disposition": attachment_disposition(name)})


@router.post("/export")
def export_chat(payload: ChatExportRequest, request: Request):
    """The open conversation as a file to keep, from the tab's own copy —
    with its pictures read or drawn in the request's workspace. Any member,
    like reading the chat."""
    ws, _ = _private_chat(request, write=False)
    return _export(ws, payload.bucket, payload.messages, payload.title)


@router.get("/{bucket}")
def get_chat(bucket: str, request: Request):
    """``{messages, title, updated_at}`` for the requesting account — the
    version a later save names ("" when there is no conversation). A share
    view sees no private conversation."""
    scope = share_scope(request)
    if scope is not None:
        ws = resolve_ws(request)
        with connect_pages_db(ws) as database:
            if not scope.allows_page(database, bucket):
                raise HTTPException(status_code=403, detail="chat is outside the shared page")
        return OrjsonResponse({"messages": [], "title": ""})
    ws, user_id = _private_chat(request, write=False)
    with connect_pages_db(ws) as database:
        row = database.execute(
            "SELECT messages, title, updated_at FROM private_chats WHERE bucket = ? AND user_id = ?",
            (bucket, user_id)
        ).fetchone()
    out = {"messages": json.loads(row[0]) if row else [], "title": (row[1] if row else "") or ""}
    out["updated_at"] = row[2] if row else ""
    return OrjsonResponse(out)  # a long conversation: encoded here, not on the event loop


@router.put("/{bucket}")
def save_chat(bucket: str, payload: ChatSaveRequest, request: Request):
    """Save the active conversation: ``{messages?, title?, updated_at?}`` →
    ``{ok, updated_at}``. A save whose ``updated_at`` is not the stored
    version is refused with 409 ``{detail, messages, title, updated_at}``
    (the stored conversation) and changes nothing. Without ``messages`` only
    the title changes (a rename), unconditionally."""
    ws, user_id = _private_chat(request)
    with connect_pages_db(ws) as database:
        database.execute("BEGIN IMMEDIATE")  # read, compare and write as one step
        row = database.execute(
            "SELECT messages, title, updated_at FROM private_chats WHERE bucket = ? AND user_id = ?",
            (bucket, user_id)
        ).fetchone()
        stored_at = row[2] if row else ""
        if payload.messages is None:
            at = stored_at or page_now()
            if payload.title is not None:
                database.execute(
                    "INSERT INTO private_chats (bucket, user_id, messages, updated_at, title) "
                    "VALUES (?, ?, '[]', ?, ?) "
                    "ON CONFLICT(bucket, user_id) DO UPDATE SET title = excluded.title",
                    (bucket, user_id, at, _clean_title(payload.title)))
        elif payload.updated_at is not None and payload.updated_at != stored_at:
            database.rollback()
            return JSONResponse(status_code=409, content={
                "detail": "the conversation changed since this copy was read",
                "messages": json.loads(row[0]) if row else [],
                "title": (row[1] if row else "") or "", "updated_at": stored_at})
        else:
            at = stamp_after(stored_at)  # every write changes the version
            # A save without a title (the autosave) keeps the stored one.
            database.execute(
                "INSERT INTO private_chats (bucket, user_id, messages, updated_at, title) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(bucket, user_id) DO UPDATE SET "
                "messages = excluded.messages, updated_at = excluded.updated_at, "
                "title = CASE WHEN ? THEN excluded.title ELSE private_chats.title END",
                (bucket, user_id, json.dumps(payload.messages), at, _clean_title(payload.title),
                 payload.title is not None),
            )
        database.commit()
    return {"ok": True, "updated_at": at}


@router.delete("/{bucket}")
def delete_chat(bucket: str, request: Request):
    ws, user_id = _private_chat(request)
    with connect_pages_db(ws) as database:
        database.execute("DELETE FROM private_chats WHERE bucket = ? AND user_id = ?", (bucket, user_id))
        database.commit()
    return {"ok": True}


# --- history ------------------------------------------------------------------

@history_router.get("")
def list_history(request: Request, bucket: str = ""):
    """The bucket's earlier conversations, newest first, without messages
    (`count` + `preview` are enough for a list row)."""
    if share_scope(request) is not None:
        return {"sessions": []}
    ws, user_id = _private_chat(request, write=False)
    with connect_pages_db(ws) as database:
        rows = database.execute(
            "SELECT id, title, messages, created_at, updated_at FROM private_chat_history "
            "WHERE bucket = ? AND user_id = ? ORDER BY updated_at DESC LIMIT ?",
            (bucket, user_id, HISTORY_LIST_CAP),
        ).fetchall()
    sessions = []
    for entry_id, title, raw, created_at, updated_at in rows:
        messages = json.loads(raw or "[]")
        sessions.append({
            "id": entry_id, "title": title or derive_title(messages),
            "preview": _preview(messages), "count": len(messages),
            "created_at": created_at, "updated_at": updated_at,
        })
    return {"sessions": sessions}


@history_router.post("/archive")
def archive_chat(payload: ChatArchiveRequest, request: Request):
    """"New chat": file the active conversation (the client's copy — the
    autosave may still be pending) into history and clear the bucket; with
    ``discard`` the copy is dropped instead. A newer stored conversation
    (``updated_at`` not the stored version) is archived too, never dropped."""
    ws, user_id = _private_chat(request)
    if not payload.bucket:
        raise HTTPException(status_code=400, detail="bucket required")
    with connect_pages_db(ws) as database:
        database.execute("BEGIN IMMEDIATE")
        entry_id = _archive(database, payload.bucket, user_id, payload.messages, payload.title, payload.updated_at,
                            payload.discard)
        database.commit()
    return {"id": entry_id}


@history_router.post("/{entry_id}/open")
def open_history(entry_id: str, payload: ChatArchiveRequest, request: Request):
    """Make a history entry the bucket's active conversation: the current
    one (sent by the client) is archived first, then the entry moves back
    into `chats` — so a conversation is always in exactly one place. The
    answer names the entry the current one was filed under (``archived``,
    None when it was empty), as ``/archive`` does, so the client can show the
    swap in its history list without reading the list again."""
    ws, user_id = _private_chat(request)
    if not payload.bucket:
        raise HTTPException(status_code=400, detail="bucket required")
    with connect_pages_db(ws) as database:
        database.execute("BEGIN IMMEDIATE")
        row = database.execute(
            "SELECT title, messages FROM private_chat_history WHERE id = ? AND user_id = ?",
            (entry_id, user_id)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="conversation not found")
        active = database.execute("SELECT updated_at FROM private_chats WHERE bucket = ? AND user_id = ?",
                                  (payload.bucket, user_id)).fetchone()
        archived = _archive(database, payload.bucket, user_id, payload.messages, payload.title, payload.updated_at)
        database.execute("DELETE FROM private_chat_history WHERE id = ? AND user_id = ?", (entry_id, user_id))
        at = stamp_after(active[0] if active else "")
        database.execute(
            "INSERT OR REPLACE INTO private_chats (bucket, user_id, messages, updated_at, title) "
            "VALUES (?, ?, ?, ?, ?)",
            (payload.bucket, user_id, row[1], at, row[0] or ""),
        )
        database.commit()
    return {"messages": json.loads(row[1] or "[]"), "title": row[0] or "", "updated_at": at,
            "archived": archived}


@history_router.get("/{entry_id}/export")
def export_history(entry_id: str, request: Request):
    """An archived conversation as a file to keep (``POST /api/chats/export``)."""
    ws, user_id = _private_chat(request, write=False)
    with connect_pages_db(ws) as database:
        row = database.execute(
            "SELECT bucket, title, messages FROM private_chat_history WHERE id = ? AND user_id = ?",
            (entry_id, user_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="conversation not found")
    return _export(ws, row[0], json.loads(row[2] or "[]"), row[1] or "")


@history_router.put("/{entry_id}")
def rename_history(entry_id: str, payload: ChatTitleRequest, request: Request):
    ws, user_id = _private_chat(request)
    with connect_pages_db(ws) as database:
        cur = database.execute(
            "UPDATE private_chat_history SET title = ? WHERE id = ? AND user_id = ?",
            (_clean_title(payload.title), entry_id, user_id))
        database.commit()
    if not cur.rowcount:
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"ok": True}


@history_router.post("/delete")
def delete_history_many(payload: ChatDeleteRequest, request: Request):
    """Several archived conversations at once (the history popover's
    selection) → ``{deleted}``, the rows that were still there. Ids the
    bucket does not hold are simply not found."""
    ws, user_id = _private_chat(request)
    ids = [str(entry) for entry in payload.ids if entry][:HISTORY_LIST_CAP]
    if not ids:
        return {"deleted": 0}
    with connect_pages_db(ws) as database:
        cursor = database.execute(
            f"DELETE FROM private_chat_history WHERE user_id = ? "
            f"AND id IN ({','.join('?' * len(ids))})", [user_id, *ids])
        database.commit()
    return {"deleted": cursor.rowcount}


@history_router.delete("/{entry_id}")
def delete_history(entry_id: str, request: Request):
    ws, user_id = _private_chat(request)
    with connect_pages_db(ws) as database:
        cur = database.execute(
            "DELETE FROM private_chat_history WHERE id = ? AND user_id = ?", (entry_id, user_id))
        database.commit()
    if not cur.rowcount:
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"ok": True}
