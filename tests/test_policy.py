def test_policy_endpoint_is_transparent(client):
    r = client.get("/api/v1/policy")
    assert r.status_code == 200
    body = r.json()
    assert body["default_decision"] == "deny"
    assert body["capabilities"]["chat.ask"]["decision"] == "allow"
    assert body["capabilities"]["tools.execute"]["decision"] == "block"
    assert body["capabilities"]["camera.access"]["decision"] == "block"


def test_unknown_capability_denied_by_default(app):
    engine = app.state.policy
    decision = engine.check("totally.unknown.capability")
    assert decision.decision == "deny"
    assert engine.allowed("totally.unknown.capability") is False


def test_known_capabilities(app):
    engine = app.state.policy
    assert engine.allowed("chat.ask") is True
    assert engine.allowed("notes.write") is True
    assert engine.allowed("tools.execute") is False
    assert engine.allowed("camera.access") is False


def test_real_policy_file_is_valid_yaml_and_safe():
    """Guard the shipped policy file itself, not just the test copy."""
    from services.core.config import PROJECT_ROOT
    from services.core.policy import PolicyEngine

    engine = PolicyEngine.from_file(PROJECT_ROOT / "policies" / "policy.yaml")
    assert engine.default_decision == "deny"
    assert engine.allowed("chat.ask")
    assert not engine.allowed("shell.run")
