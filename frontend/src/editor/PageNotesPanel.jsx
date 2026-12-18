// Account-private and shared page notes.  Independent of the page's block
// notes: every member may keep several private notes, share one with a shared
// workspace, and optionally let other members edit a shared note.
import React, { useEffect, useState } from "react";

import { API, apiJson, jsonInit } from "../shared/lib/utils";
import { t, tn } from "../shared/i18n/i18n.js";
import "./pageNotes.css";

function NoteCard({ note, shared, canWrite, onChange, onDelete, onShare, onUnshare, busy }) {
  const [title, setTitle] = useState(note.title || "");
  const [body, setBody] = useState(note.body || "");
  const editable = canWrite && (shared ? note.can_edit : true);
  const owner = shared && note.is_owner;

  const save = () => {
    if (!editable) return;
    onChange(note, { title, body });
  };

  return (
    <article className={`pageNote ${shared ? "pageNoteShared" : "pageNotePrivate"}`}>
      <header className="pageNoteHead">
        <div className="pageNoteMeta">
          {shared ? (
            <span className="pageNoteAuthor">{t("Shared by @{author}", { author: note.author_name || t("a member") })}</span>
          ) : (
            <span className="pageNotePrivateLabel">{t("Private")}</span>
          )}
        </div>
        {canWrite ? (
          <div className="pageNoteActions">
            {editable ? (
              <button type="button" className="uiBtn sm" onClick={save} disabled={busy}>
                {t("Save")}
              </button>
            ) : null}
            {shared && note.is_owner ? (
              <button type="button" className="uiBtn sm ghost" onClick={() => onUnshare(note)} disabled={busy}>
                {t("Unshare")}
              </button>
            ) : null}
            {owner ? (
              <button type="button" className="uiBtn sm ghost" onClick={() => onDelete(note)} disabled={busy}
                title={t("Delete this note")}>{t("Delete")}</button>
            ) : null}
            {!shared ? (
              <button type="button" className="uiBtn sm ghost" onClick={() => onDelete(note)} disabled={busy}
                title={t("Delete this note")}>{t("Delete")}</button>
            ) : null}
          </div>
        ) : null}
      </header>
      {editable ? (
        <>
          <input className="pageNoteTitle" value={title} onChange={(e) => setTitle(e.target.value)}
            placeholder={t("Note title")} aria-label={t("Note title")} />
          <textarea className="pageNoteBody" value={body} onChange={(e) => setBody(e.target.value)}
            placeholder={t("Write a note…")} aria-label={t("Note body")} rows={4} />
        </>
      ) : (
        <>
          <h4 className="pageNoteTitleText">{note.title || t("Untitled note")}</h4>
          {note.body ? <p className="pageNoteBodyText">{note.body}</p> : null}
        </>
      )}
      {canWrite && shared && (
        <label className="pageNoteCheck" title={t("Other members may edit this shared note")}>
          <input type="checkbox" checked={!!note.allow_edit} disabled={!owner || busy}
            onChange={(e) => onChange(note, { allow_edit: e.target.checked })} />
          {t("Allow others to edit")}
        </label>
      )}
      {canWrite && !shared && (
        <label className="pageNoteCheck" title={t("Share this note with the workspace")}>
          <input type="checkbox" checked={false} disabled={busy}
            onChange={() => onShare(note)} />
          {t("Share with workspace")}
        </label>
      )}
    </article>
  );
}

export function PageNotesPanel({ pageId, canWrite = true, readOnly = false }) {
  const [data, setData] = useState({ private: [], shared: [], shared_workspace: false });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    const out = await apiJson(`${API}/notes?page_id=${encodeURIComponent(pageId)}`);
    setData({ private: out.private || [], shared: out.shared || [], shared_workspace: !!out.shared_workspace });
  }

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    apiJson(`${API}/notes?page_id=${encodeURIComponent(pageId)}`)
      .then((out) => {
        if (!alive) return;
        setData({ private: out.private || [], shared: out.shared || [], shared_workspace: !!out.shared_workspace });
      })
      .catch((e) => { if (alive) setError(e?.message || t("Could not load notes")); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [pageId]);

  async function run(action) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
      await load();
    } catch (e) {
      setError(e?.message || t("Could not save the note"));
    } finally {
      setBusy(false);
    }
  }

  const create = () => run(async () => {
    await apiJson(`${API}/notes`, jsonInit("POST", { page_id: pageId, title: "", body: "" }));
  });
  const update = (note, patch) => run(async () => {
    await apiJson(`${API}/notes/${encodeURIComponent(note.id)}`, jsonInit("PUT", patch));
  });
  const remove = (note) => run(async () => {
    await apiJson(`${API}/notes/${encodeURIComponent(note.id)}`, jsonInit("DELETE"));
  });
  const share = (note) => run(async () => {
    await apiJson(`${API}/notes/${encodeURIComponent(note.id)}/share`, jsonInit("POST", { shared: true }));
  });
  const unshare = (note) => run(async () => {
    await apiJson(`${API}/notes/${encodeURIComponent(note.id)}/share`, jsonInit("POST", { shared: false }));
  });

  if (loading) return <section className="pageNotes"><div className="pageNotesHint">{t("Loading notes…")}</div></section>;
  if (error && !data.private.length && !data.shared.length) {
    return <section className="pageNotes"><div className="pageNotesHint pageNotesError">{error}</div></section>;
  }
  return (
    <section className="pageNotes" aria-label={t("Page notes")}>
      <div className="pageNotesHead">
        <strong>{t("My notes")}</strong>
        {canWrite && !readOnly ? (
          <button type="button" className="uiBtn sm" onClick={create} disabled={busy}>
            {t("New private note")}
          </button>
        ) : null}
      </div>
      {data.private.map((note) => (
        <NoteCard key={`${note.id}:${note.updated_at}`} note={note} shared={false} canWrite={canWrite && !readOnly}
          onChange={update} onDelete={remove} onShare={share} onUnshare={unshare} busy={busy} />
      ))}
      {!data.private.length ? <div className="pageNotesHint">{t("No private notes on this page yet.")}</div> : null}
      {data.shared.length || data.shared_workspace ? (
        <div className="pageNotesSharedHead">
          {tn("Shared note", "Shared notes", data.shared.length)}
        </div>
      ) : null}
      {data.shared.map((note) => (
        <NoteCard key={`${note.id}:${note.updated_at}`} note={note} shared canWrite={canWrite && !readOnly}
          onChange={update} onDelete={remove} onShare={share} onUnshare={unshare} busy={busy} />
      ))}
      {error ? <div className="pageNotesHint pageNotesError">{error}</div> : null}
    </section>
  );
}
