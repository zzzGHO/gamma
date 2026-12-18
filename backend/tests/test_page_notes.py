"""Multiple account-private page notes with per-note sharing and editing."""

import pytest

from conftest import account_of, fresh_client, login, make_user


def _in(ws):
    return {"X-Gamma-Workspace": ws}


@pytest.fixture(scope="module")
def room():
    make_user("pn_boss", "pnbosspw123", is_admin=1)
    make_user("pn_alice", "pnalicepw123")
    make_user("pn_bob", "pnbobpw123")
    boss = login("pn_boss", "pnbosspw123")
    alice = login("pn_alice", "pnalicepw123")
    bob = login("pn_bob", "pnbobpw123")
    r = boss.post("/api/workspaces", json={"name": "Page notes lab", "kind": "shared", "owner": "pn_alice"})
    assert r.status_code == 200, r.text
    ws = r.json()["id"]
    assert alice.put(f"/api/workspaces/{ws}/members/pn_bob", json={"role": "viewer"}).status_code == 200
    r = alice.post("/api/blocks", json={"parent_id": "root", "content": "Notes paper"}, headers=_in(ws))
    assert r.status_code == 200, r.text
    return {"ws": ws, "page": r.json()["id"], "alice": alice, "bob": bob}


def _create(client, room, title="", body="", allow_edit=False):
    r = client.post("/api/notes", json={"page_id": room["page"], "title": title, "body": body,
                                        "allow_edit": allow_edit}, headers=_in(room["ws"]))
    assert r.status_code == 200, r.text
    return r.json()


def _notes(client, room):
    r = client.get("/api/notes", params={"page_id": room["page"]}, headers=_in(room["ws"]))
    assert r.status_code == 200, r.text
    return r.json()


def test_each_account_has_multiple_private_notes(room):
    alice, bob = room["alice"], room["bob"]
    a1 = _create(alice, room, "Alice one", "secret one")
    a2 = _create(alice, room, "Alice two", "secret two")
    b1 = _create(bob, room, "Bob one", "bob private")
    assert {n["id"] for n in _notes(alice, room)["private"]} == {a1["id"], a2["id"]}
    assert [n["id"] for n in _notes(bob, room)["private"]] == [b1["id"]]
    assert all(n["can_edit"] for n in _notes(alice, room)["private"])


def test_sharing_attaches_the_author_and_allows_other_members_to_read(room):
    alice, bob = room["alice"], room["bob"]
    note = _create(alice, room, "Shared thinking", "visible to the lab")
    r = alice.post(f"/api/notes/{note['id']}/share", json={"shared": True}, headers=_in(room["ws"]))
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["private"] is False and got["author_name"] == "pn_alice"
    # A viewer may read the shared note but cannot edit it yet.
    bob_notes = _notes(bob, room)
    shared = next(n for n in bob_notes["shared"] if n["id"] == note["id"])
    assert shared["author_name"] == "pn_alice" and shared["can_edit"] is False
    assert bob.put(f"/api/notes/{note['id']}", json={"body": "bob edit"},
                   headers=_in(room["ws"])).status_code == 403
    # Once the author allows edits, the viewer can edit it; only the author
    # can change the permission or unshare it.
    assert alice.put(f"/api/notes/{note['id']}", json={"allow_edit": True},
                     headers=_in(room["ws"])).status_code == 200
    assert bob.put(f"/api/notes/{note['id']}", json={"body": "bob edit"},
                   headers=_in(room["ws"])).status_code == 200
    assert next(n for n in _notes(alice, room)["shared"] if n["id"] == note["id"])["body"] == "bob edit"
    assert bob.put(f"/api/notes/{note['id']}", json={"allow_edit": False},
                   headers=_in(room["ws"])).status_code == 403
    assert bob.post(f"/api/notes/{note['id']}/share", json={"shared": False},
                    headers=_in(room["ws"])).status_code == 403
    assert bob.delete(f"/api/notes/{note['id']}", headers=_in(room["ws"])).status_code == 403
    # Unsharing returns it to Alice's private notes.
    assert alice.post(f"/api/notes/{note['id']}/share", json={"shared": False},
                      headers=_in(room["ws"])).status_code == 200
    assert all(n["id"] != note["id"] for n in _notes(bob, room)["shared"])
    assert any(n["id"] == note["id"] for n in _notes(alice, room)["private"])


def test_share_links_see_only_shared_notes(room):
    alice, bob = room["alice"], room["bob"]
    private = _create(alice, room, "Private", "not for the link")
    shared = _create(alice, room, "Shared", "for the link")
    assert alice.post(f"/api/notes/{shared['id']}/share", json={"shared": True},
                      headers=_in(room["ws"])).status_code == 200
    token = alice.post(f"/api/share/{room['page']}", json={"audience": "anyone", "role": "view"},
                       headers=_in(room["ws"])).json()["token"]
    anon = fresh_client()
    r = anon.get("/api/notes", params={"page_id": room["page"], "share": token})
    assert r.status_code == 200, r.text
    seen = r.json()
    assert seen["private"] == []
    assert [n["id"] for n in seen["shared"]] == [shared["id"]]
    assert all(not n["can_edit"] for n in seen["shared"])
    assert private["id"] not in {n["id"] for n in seen["shared"]}


def test_share_is_refused_in_a_personal_workspace(room):
    alice = room["alice"]
    r = alice.post("/api/blocks", json={"parent_id": "root", "content": "personal page"})
    assert r.status_code == 200, r.text
    page = r.json()["id"]
    r = alice.post("/api/notes", json={"page_id": page, "title": "mine", "body": "private"})
    note = r.json()
    assert alice.post(f"/api/notes/{note['id']}/share", json={"shared": True}).status_code == 400


def test_page_notes_are_in_the_ai_context(room):
    from gamma.ai_context import page_report_section
    from gamma.db import connect_pages_db

    alice = room["alice"]
    p = _create(alice, room, "Private context", "alice-only-context")
    s = _create(alice, room, "Shared context", "shared-context")
    assert alice.post(f"/api/notes/{s['id']}/share", json={"shared": True},
                      headers=_in(room["ws"])).status_code == 200
    with connect_pages_db(room["ws"]) as conn:
        text = page_report_section(conn, room["ws"], room["page"], 0,
                                   note_user=account_of("pn_alice"))
    assert "Private context" in text and "Shared context" in text
    assert "alice-only-context" in text and "shared-context" in text
    assert "shared by pn_alice" in text


def test_page_notes_are_searchable_with_account_visibility(room):
    alice, bob = room["alice"], room["bob"]
    private = _create(alice, room, "Private searchable", "only-alice-search-token")
    shared = _create(alice, room, "Shared searchable", "all-members-search-token")
    assert alice.post(f"/api/notes/{shared['id']}/share", json={"shared": True},
                      headers=_in(room["ws"])).status_code == 200

    def hits(client, q):
        r = client.post("/api/block-search", json={"q": q, "limit": 20}, headers=_in(room["ws"]))
        assert r.status_code == 200, r.text
        return [b for b in r.json()["blocks"] if b.get("source") == "page_notes"]

    assert [b["id"] for b in hits(alice, "only-alice-search-token")] == [private["id"]]
    assert hits(bob, "only-alice-search-token") == []
    assert [b["id"] for b in hits(bob, "all-members-search-token")] == [shared["id"]]


def test_page_notes_are_in_the_library_search_and_backup_rules(room):
    from gamma import ws_backup

    alice, bob = room["alice"], room["bob"]
    private = _create(alice, room, "Private library search", "library-private-token")
    shared = _create(alice, room, "Shared library search", "library-shared-token")
    assert alice.post(f"/api/notes/{shared['id']}/share", json={"shared": True},
                      headers=_in(room["ws"])).status_code == 200
    for client, q, note in ((alice, "library-private-token", private),
                            (bob, "library-shared-token", shared)):
        r = client.get("/api/search", params={"q": q}, headers=_in(room["ws"]))
        assert r.status_code == 200, r.text
        hits = [h for h in r.json()["results"] if h.get("source") == "page_notes"]
        assert [h["note_id"] for h in hits] == [note["id"]]
    assert "private_notes" in ws_backup.PRIVATE_TABLES
    assert "shared_notes" not in ws_backup.PRIVATE_TABLES
