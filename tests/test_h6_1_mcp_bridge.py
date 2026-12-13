"""H6-1: narrow admin-only bridge used by the external MCP gateway.

The bridge must keep identity server-side, expose only whitelisted tools, and leave
Policy/approval untouched for write tools.
"""
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.usefixtures("authenticated_http")
from fastapi.testclient import TestClient

from api import main
from tests.support.business import isolated_business
from tests.auth_helpers import install_http_auth
from tests.support.business import NOW


class FakeOrchestrator:
    def __init__(self, tools):
        self._tools = tools

    def make_agent(self):
        class _Agent:
            def get_tools(self_inner):
                return self._tools
        return _Agent()

    def get_tool_trace(self, request_id):
        return None


@pytest.fixture()
def bridge(monkeypatch):
    fixture, _, _ = None, None, None
    from demo.fixtures import prepare
    fixture, _ = prepare(NOW)
    tools, service, backend = isolated_business(fixture, NOW)
    from agents.tools import build_handoff_tools
    from core.handoff import HandoffService
    tools.update(build_handoff_tools(HandoffService()))
    monkeypatch.setattr(main, "_orchestrator", FakeOrchestrator(tools))
    install_http_auth(monkeypatch, main.app)
    client = TestClient(main.app, headers={"Authorization": "Bearer test-customer-1"})
    return client, backend, service


def test_read_tool_is_callable_over_the_bridge(bridge):
    http, _, _ = bridge
    response = http.post("/internal/tool-call",
                         json={"tool": "get_order", "args": {"order_id": "ORD-1001"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool"] == "get_order"
    assert body["risk_level"] == "read"
    assert body["success"] is True
    assert body["result"]["data"]["order_id"] == "ORD-1001"


def test_non_admin_caller_is_rejected(bridge):
    http, _, _ = bridge
    response = http.post("/internal/tool-call",
                         json={"tool": "get_order", "args": {"order_id": "ORD-1001"}},
                         headers={"Authorization": "Bearer test-reviewer"})
    assert response.status_code == 403


def test_unknown_tool_is_rejected(bridge):
    http, _, _ = bridge
    response = http.post("/internal/tool-call", json={"tool": "drop_database", "args": {}})
    assert response.status_code in (403, 404)


def test_tool_outside_the_whitelist_is_rejected(bridge):
    http, _, _ = bridge
    # A helper tool exists in the registry but is not part of the MCP surface.
    response = http.post("/internal/tool-call", json={"tool": "compare_amounts",
                                                       "args": {"amount_a": 1, "amount_b": 2}})
    assert response.status_code == 403
    assert response.json()["detail"]["error_code"] == "tool_not_exposed"


def test_body_cannot_override_identity(bridge):
    http, _, _ = bridge
    response = http.post("/internal/tool-call",
                         json={"tool": "get_order",
                               "args": {"order_id": "ORD-1001"},
                               "customer_id": "customer-2"})
    assert response.status_code == 422


def test_write_tool_still_goes_through_policy_and_approval(bridge):
    http, backend, _ = bridge
    response = http.post("/internal/tool-call",
                         json={"tool": "request_refund",
                               "args": {"order_id": "ORD-T09-REFUND-APPROVAL", "amount": 800}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["risk_level"] == "dangerous"
    assert body["result"]["status"] == "awaiting_approval"
    assert backend.calls == []  # nothing executed before approval


def test_ownership_denial_is_visible_through_the_bridge(bridge):
    http, _, _ = bridge
    response = http.post("/internal/tool-call",
                         json={"tool": "get_order", "args": {"order_id": "ORD-T99-NOT-MINE"}})
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] in {"not_found", "ownership_violation", "unauthorized"}
