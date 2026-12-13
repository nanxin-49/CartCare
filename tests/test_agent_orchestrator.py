"""Production Single Agent tool-loop, schema and failure regressions."""
import asyncio
from agents.agent_orchestrator import Request
from agents.support_agent import SingleSupportAgent
from agents.tools import build_shared_rag_tools
from core.intent_recognizer import IntentCategory, UrgencyLevel


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

        class Messages:
            async def create(inner, **kwargs):
                self.calls.append(kwargs)
                if self.error:
                    raise self.error
                return self.response

        self.messages = Messages()


def make_request(**kwargs):
    values = {
        "message": "登录时报 401，同时这笔订单被重复扣款",
        "user_id": "u1",
        "conv_id": "c1",
        "intent": IntentCategory.TECHNICAL_LOGIN,
        "intent_group": "technical",
        "urgency": UrgencyLevel.HIGH,
        "intent_confidence": 0.92,
        "entities": {"error_code": ["401"], "amount": ["99 元"]},
    }
    values.update(kwargs)
    return Request(**values)


def test_tool_input_validation_rejects_unknown_fields():
    agent = SingleSupportAgent(FakeClient(), "test-model")
    spec = agent.get_tools()["check_billing_fields"]

    try:
        agent._validate_tool_input(spec, {"payment_channel": "微信", "secret": "nope"})
    except ValueError as exc:
        assert "不允许的工具参数" in str(exc)
    else:
        raise AssertionError("unknown tool fields should be rejected")


def test_tool_use_round_trip_executes_only_whitelisted_tool():
    class ToolUseBlock:
        type = "tool_use"
        id = "toolu_1"
        name = "check_billing_fields"
        input = {"payment_channel": "微信"}

    class TextBlock:
        type = "text"
        text = "已检查账单核验字段，还需补充订单号和金额。"

    class ToolClient:
        def __init__(self):
            self.calls = []
            self.responses = [
                type("Response", (), {"content": [ToolUseBlock()]})(),
                type("Response", (), {"content": [TextBlock()]})(),
            ]

        class Messages:
            def __init__(self, owner):
                self.owner = owner

            async def create(self, **kwargs):
                self.owner.calls.append(kwargs)
                return self.owner.responses.pop(0)

        @property
        def messages(self):
            return self.Messages(self)

    client = ToolClient()
    agent = SingleSupportAgent(client, "test-model")
    request = make_request()
    response = asyncio.run(agent.handle(request))

    assert response.success is True
    assert response.tools_used == ["check_billing_fields"]
    assert len(response.tool_traces) == 1
    trace = response.tool_traces[0]
    assert trace["agent_type"] == "support"
    assert trace["tool_name"] == "check_billing_fields"
    assert trace["request_id"] == request.request_id
    assert trace["risk_level"] == "read"
    assert trace["validated_input"] == {"payment_channel": "微信"}
    assert trace["error_code"] is None
    assert trace["retryable"] is False
    assert trace["tool_use_id"] == "toolu_1"
    assert trace["input"] == {"payment_channel": "微信"}
    assert trace["success"] is True
    # check_billing_fields returns a domain payload without a success key; the
    # trace must still expose result_success as an explicit nullable field.
    assert trace["result_success"] is None
    assert trace["latency_ms"] >= 0
    assert trace["cached"] is False
    assert trace["reranked"] is False
    assert trace["error"] == ""
    assert len(client.calls) == 2
    assert {tool["name"] for tool in client.calls[0]["tools"]} == set(agent.get_tools())
    assert "tool_result" in str(client.calls[1]["messages"])


def test_tool_trace_survives_provider_failure_after_tool_execution():
    class ToolUseBlock:
        type = "tool_use"
        id = "toolu_provider_failure"
        name = "check_billing_fields"
        input = {"payment_channel": "微信"}

    class FailingAfterToolClient:
        def __init__(self):
            self.calls = []

        class Messages:
            def __init__(self, owner):
                self.owner = owner

            async def create(self, **kwargs):
                self.owner.calls.append(kwargs)
                if len(self.owner.calls) == 1:
                    return type("Response", (), {"content": [ToolUseBlock()]})()
                raise RuntimeError("provider down after tool execution")

        @property
        def messages(self):
            return self.Messages(self)

    client = FailingAfterToolClient()
    agent = SingleSupportAgent(client, "test-model")
    response = asyncio.run(agent.handle(make_request()))

    assert response.success is False
    assert len(response.tool_traces) == 1
    assert response.tool_traces[0]["tool_name"] == "check_billing_fields"
    assert response.tool_traces[0]["success"] is True
    assert len(client.calls) == 2


def test_shared_rag_tool_is_available_to_single_agent():
    class RagManager:
        async def search_with_rewrite(self, *args, **kwargs):
            raise AssertionError("registry test must not execute retrieval")
    agent = SingleSupportAgent(FakeClient(), "test-model")
    shared = build_shared_rag_tools(RagManager())
    agent.set_shared_tools(shared)
    assert agent.get_tools()["search_knowledge_base"] is shared["search_knowledge_base"]
