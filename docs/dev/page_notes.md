# Page notes

The page's existing block tree (notes and highlights) remains workspace
content. In addition, a page can hold **multiple account-private notes**;
the notes panel lists them above the page's blocks. They are independent of
the block tree, so they do not participate in the outliner, block comments,
block search or block AI tools.

## Storage

Both tables live in the workspace's `pages.db`:

```text
private_notes(id, page_id, user_id, title, body, allow_edit, created_at, updated_at)
shared_notes(id, page_id, owner_id, author_name, title, body, allow_edit, created_at, updated_at)
```

`private_notes` is in `ws_backup.PRIVATE_TABLES`: a workspace export or a
workspace backup carries no private note. `shared_notes` is workspace content
and is carried as such. The server's own database backup still contains both.

## Sharing

- Every member (a viewer too) may create several private notes on a page.
- The owner may share one with a shared workspace: the row moves to
  `shared_notes`, keeps its id and content, and records the author's name.
- Every member sees shared notes with `Shared by @name`.
- Only the owner can edit `allow_edit`, unshare or delete a shared note.
  Other members may edit a shared note only while `allow_edit` is on;
  it defaults to off (`0`).
- Unsharing moves the row back to `private_notes`; content edited by other
  members while shared moves back too.
- Sharing is refused in a personal workspace.
- A page share link sees only shared notes (read-only); it never sees private
  notes.

## AI and search

`ai_context.page_report_section` includes the requester's private notes and
all shared notes, with authors named (via `note_user`, passed from
`scope["actor"]`). `GET /api/search` and `/block-search` add page-note hits;
block search only lists the requester's private notes and all shared notes,
and never does so through a share token. The API's `/api/notes` routes are in
`gamma/routers/notes.py`.
