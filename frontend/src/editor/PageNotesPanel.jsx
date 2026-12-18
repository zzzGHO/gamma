// Account-private and shared page notes.  Independent of the page's block
// notes: every member may keep several private notes, share one with a shared
// workspace, and optionally let other members edit a shared note.
import React, { useEffect, useState } from "react";

import { API, apiJson, jsonInit } from "../shared/lib/utils";
import { t, tn } from "../shared/i18n/i18n.js";
import "./pageNotes.css";

function NoteRow({ note, shared, canWrite, sharedWorkspace, selected, onSelect,
                   onChange, onShare, onUnshare, busy }) {
  const owner = !shared || note.is_owner;
  const stop = (e) => e.stopPropagation();
  return (
    <div
      className={`pageNoteRow ${selected ? "selected" : ""}`}
      role="button"
      tabIndex={0}
      onClick={() => onSelect(note.id)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(note.id); }
      }}
    >
      <div className="pageNoteRowMain">
        <span className="pageNoteRowTitle">{note.title || t("Untitled note")}</span>
        {note.body ? <span className="pageNoteRowSnippet">{note.body.slice(0, 90)}</span> : null}
        <span className="pageNoteRowMeta">
          {shared
            ? t("Shared by @{author}", { author: note.author_name || t("a member") })
            : t("Private")}
        </span>
      </div>
      {canWrite ? (
        <div className="pageNoteRowChecks" onClick={stop}>
          {owner && sharedWorkspace ? (
            <label>
              <input type="checkbox" checked={shared} disabled={busy}
                onChange={(e) => (e.target.checked ? onShare(note) : onUnshare(note))} />
              {t("Share")}
            </label>
          ) : null}
          {shared && note.is_owner ? (
            <label title={t("Other members may edit this shared note")}>
              <input type="checkbox" checked={!!note.allow_edit} disabled={busy}
                onChange={(e) => onChange(note, { allow_edit: e.target.checked })} />
              {t("Allow others to edit")}
            </label>
          ) : null}
          {shared && !note.is_owner ? (
            <span className="pageNoteRowState">
              {note.can_edit ? t("Can edit") : t("Read only")}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function NoteEditor({ note, shared, canWrite, onChange, onDelete, busy }) {
  const [title, setTitle] = useState(note.title || "");
  const [body, setBody] = useState(note.body || "");
  const [saved, setSaved] = useState(false);
  const editable = canWrite && (shared ? note.can_edit : true);
  const owner = !shared || note.is_owner;
  const dirty = title !== (note.title || "") || body !== (note.body || "");

  async function save() {
    if (!editable) return;
    const ok = await onChange(note, { title, body });
    if (ok) setSaved(true);
  }

  return (
    <article className={`pageNoteEditor ${shared ? "pageNoteShared" : "pageNotePrivate"}`}>
      <header className="pageNoteHead">
        <div className="pageNoteMeta">
          {shared
            ? <span className="pageNoteAuthor">{t("Shared by @{author}", { author: note.author_name || t("a member") })}</span>
            : <span className="pageNotePrivateLabel">{t("Private")}</span>}
        </div>
        {canWrite ? (
          <div className="pageNoteActions">
            {editable ? (
              <button type="button" className="uiBtn sm" onClick={save} disabled={busy}>
                {busy ? t("Saving…") : t("Save")}
              </button>
            ) : null}
            {owner ? (
              <button type="button" className="uiBtn sm ghost" onClick={() => onDelete(note)} disabled={busy}>
                {t("Delete")}
              </button>
            ) : null}
            {saved && !dirty ? <span className="pageNoteSaved">{t("Saved")}</span> : null}
          </div>
        ) : null}
      </header>
      {editable ? (
        <>
          <input className="pageNoteTitle" value={title} onChange={(e) => { setTitle(e.target.value); setSaved(false); }}
            placeholder={t("Note title")} aria-label={t("Note title")} />
          <textarea className="pageNoteBody" value={body} onChange={(e) => { setBody(e.target.value); setSaved(false); }}
            placeholder={t("Write a note…")} aria-label={t("Note body")} rows={5} />
        </>
      ) : (
        <>
          <h4 className="pageNoteTitleText">{note.title || t("Untitled note")}</h4>
          {note.body ? <p className="pageNoteBodyText">{note.body}</p> : null}
        </>
      )}
      {editable && shared && !note.is_owner ? (
        <div className="pageNoteEditorHint">{t("You can edit this note because its author allowed it.")}</div>
      ) : null}
    </article>
  );
}

export function PageNotesPanel({ pageId, canWrite = true, readOnly = false }) {
  const [data, setData] = useState({ private: [], shared: [], shared_workspace: false });
  const [selectedId, setSelectedId] = useState(null);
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
    setSelectedId(null);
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
    if (busy) return false;
    setBusy(true);
    setError("");
    try {
      await action();
      await load();
      return true;
    } catch (e) {
      setError(e?.message || t("Could not save the note"));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const create = () => run(async () => {
    const made = await apiJson(`${API}/notes`, jsonInit("POST", { page_id: pageId, title: "", body: "" }));
    setSelectedId(made.id);
  });
  const update = (note, patch) => run(async () => {
    await apiJson(`${API}/notes/${encodeURIComponent(note.id)}`, jsonInit("PUT", patch));
  });
  const remove = (note) => run(async () => {
    if (selectedId === note.id) setSelectedId(null);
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

  const all = [...data.private, ...data.shared];
  const selected = all.find((n) => n.id === selectedId) || null;
  const selectedShared = !!selected && data.shared.some((n) => n.id === selected.id);
  const canWriteNotes = canWrite && !readOnly;

  return (
    <section className="pageNotes" aria-label={t("Page notes")}>
      <div className="pageNotesHead">
        <strong>{t("My notes")}</strong>
        {canWriteNotes ? (
          <button type="button" className="uiBtn sm" onClick={create} disabled={busy}>
            {t("New private note")}
          </button>
        ) : null}
      </div>
      <div className="pageNotesList" role="list">
        {data.private.map((note) => (
          <NoteRow key={note.id} note={note} shared={false} canWrite={canWriteNotes}
            sharedWorkspace={data.shared_workspace} selected={selectedId === note.id}
            onSelect={setSelectedId} onChange={update} onShare={share} onUnshare={unshare} busy={busy} />
        ))}
      </div>
      {!data.private.length ? <div className="pageNotesHint">{t("No private notes on this page yet.")}</div> : null}
      {data.shared.length || data.shared_workspace ? (
        <>
          <div className="pageNotesSharedHead">
            {tn("Shared note", "Shared notes", data.shared.length)}
          </div>
          <div className="pageNotesList" role="list">
            {data.shared.map((note) => (
              <NoteRow key={note.id} note={note} shared canWrite={canWriteNotes}
                sharedWorkspace={data.shared_workspace} selected={selectedId === note.id}
                onSelect={setSelectedId} onChange={update} onShare={share} onUnshare={unshare} busy={busy} />
            ))}
          </div>
        </>
      ) : null}
      {selected ? (
        <NoteEditor key={selected.id} note={selected} shared={selectedShared} canWrite={canWriteNotes}
          onChange={update} onDelete={remove} busy={busy} />
      ) : null}
      {selected ? null : (
        <div className="pageNotesHint">{t("Select a note above to edit it.")}</div>
      )}
      {error ? <div className="pageNotesHint pageNotesError">{error}</div> : null}
    </section>
  );
}
