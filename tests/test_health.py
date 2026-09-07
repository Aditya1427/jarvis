def test_health_ok(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["backend"] == "mock"
    assert body["db_ok"] is True
    assert body["kill_switch"] is False
    assert body["version"]
    assert body["uptime_s"] >= 0
    assert body["policy_version"] >= 1


def test_every_response_carries_trace_id_header(client):
    r = client.get("/health")
    trace = r.headers.get("x-trace-id")
    assert trace and len(trace) >= 8


def test_client_supplied_trace_id_is_honoured(client):
    r = client.get("/health", headers={"X-Trace-Id": "my-trace-123"})
    assert r.headers["x-trace-id"] == "my-trace-123"
