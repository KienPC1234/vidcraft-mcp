"""P1-05: error envelopes are stable, sanitized, secret-free."""

from __future__ import annotations


def test_internal_hides_details_and_secrets(monkeypatch):
    import vidcraft.mcp.server as server
    from vidcraft.settings import Settings

    settings = Settings(data_dir="/tmp/vidcraft-err-ws")
    monkeypatch.setattr(server, "SETTINGS", settings)

    def _boom(*a, **k):
        raise RuntimeError("kaboom api_key=SECRET123 sk-abcdef1234567890")

    # Patch the service boundary (not the facade): server.py is a thin
    # facade delegating to mcp/tools/*, which import the service inside
    # the function — so patching the service works pre- and post-split.
    import vidcraft.app.service as _svc

    monkeypatch.setattr(_svc, "open_project", _boom)
    out = server.project_open("valid_id_123")
    assert out["ok"] is False
    err = out["error"]
    assert err["code"] == "INTERNAL"
    assert "SECRET123" not in err["message"]
    assert "sk-abcdef" not in err["message"]
    assert err["correlation_id"]
    assert err["recoverable"] is False


def test_domain_error_passthrough():
    import vidcraft.mcp.server as server

    out = server.project_open("../evil")
    assert out["ok"] is False
    assert out["error"]["code"] == "POLICY"


def test_stable_codes_registry():
    from vidcraft.domain.errors import STABLE_CODES, scrub_secrets

    assert {"SCHEMA", "CONFLICT", "INTERNAL", "IDEMPOTENCY_CONFLICT"} <= set(STABLE_CODES)
    assert "[redacted]" in scrub_secrets("token=abc https://u:p@host/x sk-1234567890")
