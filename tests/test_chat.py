def test_chat_creates_session_and_replies(client):
    r = client.post("/api/v1/chat", json={"message": "Hello Jarvis"})
    assert r.status_code == 200
    body = r.json()
    assert body["backend"] == "mock"
    assert body["session_id"]
    assert body["trace_id"] == r.headers["x-trace-id"]
    assert "Hello Jarvis" in body["reply"]
    assert body["latency_ms"] >= 0


def test_chat_continues_same_session(client):
    sid = client.post("/api/v1/chat", json={"message": "first"}).json()["session_id"]
    r2 = client.post("/api/v1/chat", json={"message": "second", "session_id": sid})
    assert r2.status_code == 200
    assert r2.json()["session_id"] == sid

    msgs = client.get(f"/api/v1/sessions/{sid}/messages").json()
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[0]["content"] == "first"
    assert msgs[3]["model"] == "mock-echo"


def test_chat_unknown_session_is_404(client):
    r = client.post("/api/v1/chat", json={"message": "hi", "session_id": "no-such-session"})
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "unknown_session"


def test_chat_rejects_empty_message(client):
    assert client.post("/api/v1/chat", json={"message": ""}).status_code == 422


def test_chat_rejects_oversized_message(client):
    assert client.post("/api/v1/chat", json={"message": "x" * 4001}).status_code == 422


def test_chat_is_audited(client):
    client.post("/api/v1/chat", json={"message": "audit me"})
    # audit trail lives in the events table; inspect via the DB handle directly
    events = client.app.state.db.recent_events(limit=50)
    types = [e["event_type"] for e in events]
    assert "session_created" in types
    assert "chat_completed" in types
    assert "policy_decision" in types


def test_kill_switch_halts_and_resumes_chat(client, admin_headers):
    # halt
    r = client.post("/api/v1/admin/kill-switch", json={"enabled": True}, headers=admin_headers)
    assert r.status_code == 200 and r.json()["kill_switch"] is True

    # chat is refused while halted
    r = client.post("/api/v1/chat", json={"message": "are you there?"})
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "kill_switch_active"

    # health reflects the halted state
    h = client.get("/health").json()
    assert h["kill_switch"] is True and h["status"] == "halted"

    # resume
    client.post("/api/v1/admin/kill-switch", json={"enabled": False}, headers=admin_headers)
    assert client.post("/api/v1/chat", json={"message": "back?"}).status_code == 200


def test_kill_switch_requires_valid_token(app, client, admin_headers):
    # v0.5.1 H4: the default `client` fixture now carries the admin token
    # (decide needs it), so the "no token at all" negative is explicit.
    from fastapi.testclient import TestClient
    bare = TestClient(app)
    assert bare.post("/api/v1/admin/kill-switch", json={"enabled": True}).status_code == 403
    wrong = {"X-Admin-Token": "definitely-wrong"}
    assert client.post("/api/v1/admin/kill-switch", json={"enabled": True}, headers=wrong).status_code == 403
    # and the failed attempts were audit-logged
    types = [e["event_type"] for e in client.app.state.db.recent_events(limit=20)]
    assert "admin_auth_failed" in types
