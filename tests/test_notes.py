def _make_note(client, text, tags=None):
    r = client.post("/api/v1/notes", json={"text": text, "tags": tags or []})
    assert r.status_code == 201
    return r.json()


def test_create_and_search_note(client):
    note = _make_note(client, "DHCP reservation for the Dell is 192.168.10.13", ["network", "Server"])
    assert note["tags"] == ["network", "server"]  # tags normalised to lowercase

    found = client.get("/api/v1/notes", params={"q": "dhcp"}).json()
    assert found["count"] == 1
    assert found["notes"][0]["note_id"] == note["note_id"]

    missed = client.get("/api/v1/notes", params={"q": "bluetooth"}).json()
    assert missed["count"] == 0


def test_search_by_tag(client):
    _make_note(client, "Router is a SHARP Home Gateway", ["network"])
    _make_note(client, "Read blueprint chapter 4", ["safety"])
    hits = client.get("/api/v1/notes", params={"q": "network"}).json()
    assert hits["count"] == 1
    assert "SHARP" in hits["notes"][0]["text"]


def test_list_all_notes_when_no_query(client):
    _make_note(client, "note one")
    _make_note(client, "note two")
    body = client.get("/api/v1/notes").json()
    assert body["count"] == 2


def test_note_validation(client):
    # empty text is rejected
    assert client.post("/api/v1/notes", json={"text": ""}).status_code == 422
    # 11 DISTINCT tags exceed the max-10 rule -> rejected
    too_many = [f"tag{i}" for i in range(11)]
    assert client.post("/api/v1/notes", json={"text": "x", "tags": too_many}).status_code == 422
    # duplicate tags are deduplicated (a feature, not an error)
    dup = client.post("/api/v1/notes", json={"text": "x", "tags": ["t"] * 11})
    assert dup.status_code == 201 and dup.json()["tags"] == ["t"]
