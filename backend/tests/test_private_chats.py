"""Private Gamma AI chats in a shared workspace.

The workspace's pages, notes and comments stay shared; each member's AI chat
is keyed by their account and never read, saved, archived or exported for
another member.
"""

import pytest

from conftest import fresh_client, login, make_user


def _in(ws):
    return {"X-Gamma-Workspace": ws}


@pytest.fixture(scope="module")
def room():
    make_user("pc_boss", "pcbosspw123", is_admin=1)
    make_user("pc_alice", "pcalicepw123")
    make_user("pc_bob", "pcbobpw123")
    boss = login("pc_boss", "pcbosspw123")
    alice = login("pc_alice", "pcalicepw123")
    bob = login("pc_bob", "pcbobpw123")
    r = boss.post("/api/workspaces", json={"name": "Private chat lab", "kind": "shared", "owner": "pc_alice"})
    assert r.status_code == 200, r.text
    ws = r.json()["id"]
    assert alice.put(f"/api/workspaces/{ws}/members/pc_bob", json={"role": "viewer"}).status_code == 200
    r = alice.post("/api/blocks", json={"parent_id": "root", "content": "Shared paper"}, headers=_in(ws))
    assert r.status_code == 200, r.text
    page = r.json()["id"]
    # A note (not just the page) is shared with the other member.
    r = alice.post("/api/blocks", json={"parent_id": page, "content": "shared note"}, headers=_in(ws))
    assert r.status_code == 200, r.text
    note = r.json()["id"]
    return {"ws": ws, "page": page, "note": note, "alice": alice, "bob": bob}


def _save(client, room, bucket, messages, title=""):
    r = client.put(f"/api/chats/{bucket}",
                   json={"messages": messages, "title": title}, headers=_in(room["ws"]))
    assert r.status_code == 200, r.text


def _get(client, room, bucket):
    return client.get(f"/api/chats/{bucket}", headers=_in(room["ws"]))


def test_same_page_has_two_private_chats_and_shared_notes(room):
    alice, bob, page = room["alice"], room["bob"], room["page"]
    _save(alice, room, page, [{"role": "user", "text": "Alice's question"}], "Alice")
    _save(bob, room, page, [{"role": "user", "text": "Bob's question"}], "Bob")
    a, b = _get(alice, room, page).json(), _get(bob, room, page).json()
    assert a["messages"][0]["text"] == "Alice's question"
    assert b["messages"][0]["text"] == "Bob's question"
    assert a["title"] == "Alice" and b["title"] == "Bob"
    # The note remains a workspace note, readable by the other member.
    r = bob.get(f"/api/blocks/{room['note']}", headers=_in(room["ws"]))
    assert r.status_code == 200 and r.json()["content"] == "shared note"


def test_archive_and_history_are_per_account(room):
    alice, bob, page = room["alice"], room["bob"], room["page"]
    # bob is a viewer here; a viewer may still persist their own private chat.
    r = bob.post("/api/chat-history/archive",
                 json={"bucket": page, "messages": [{"role": "user", "text": "Bob archive"}], "title": "Bob old"},
                 headers=_in(room["ws"]))
    assert r.status_code == 200, r.text
    bob_history = bob.get("/api/chat-history", params={"bucket": page}, headers=_in(room["ws"])).json()["sessions"]
    alice_history = alice.get("/api/chat-history", params={"bucket": page}, headers=_in(room["ws"])).json()["sessions"]
    assert any(x["title"] == "Bob old" for x in bob_history)
    assert all(x["title"] != "Bob old" for x in alice_history)
    # Alice cannot open Bob's history entry by id.
    entry = next(x["id"] for x in bob_history if x["title"] == "Bob old")
    r = alice.post(f"/api/chat-history/{entry}/open",
                   json={"bucket": page, "messages": []}, headers=_in(room["ws"]))
    assert r.status_code == 404


def test_share_link_does_not_expose_private_chat(room):
    alice, page = room["alice"], room["page"]
    _save(alice, room, page, [{"role": "user", "text": "Alice secret"}])
    token = alice.post(f"/api/share/{page}", json={"audience": "anyone", "role": "view"},
                       headers=_in(room["ws"])).json()["token"]
    anon = fresh_client()
    r = anon.get(f"/api/chats/{page}", params={"share": token})
    assert r.status_code == 200
    assert r.json() == {"messages": [], "title": ""}
    # A page link cannot write a chat either.
    r = anon.put(f"/api/chats/{page}", params={"share": token},
                 json={"messages": [{"role": "user", "text": "not allowed"}]})
    assert r.status_code == 403
    # The member's own copy is still there.
    assert _get(alice, room, page).json()["messages"][0]["text"] == "Alice secret"


def test_private_chats_do_not_leak_through_workspace_export(room):
    from gamma import ws_backup
    from gamma.db import connect_pages_db

    # The export helper strips PRIVATE_TABLES from a pages.db copy; the
    # private tables must be named there, or they would travel in a zip.
    assert {"private_chats", "private_chat_history"} <= set(ws_backup.PRIVATE_TABLES)
    with connect_pages_db(room["ws"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM private_chats").fetchone()[0] >= 1
