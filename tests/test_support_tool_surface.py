"""The production Support Agent exposes only e-commerce tools.

Legacy technical-support helpers from the retired multi-agent topology must not
reach the model: they are unrelated to the shop and dilute tool selection.
"""
from agents import agent_orchestrator
from agents.agent_orchestrator import AgentStats, AgentType
from agents.support_agent import SingleSupportAgent, support_helpers
from monitor.performance_monitor import PerformanceMonitor

RETIRED_TOOLS = {"lookup_error_code", "build_diagnostic_plan"}


def test_support_helpers_exclude_technical_support_tools():
    assert RETIRED_TOOLS.isdisjoint(support_helpers())


def test_single_agent_does_not_offer_retired_tools_to_model():
    agent = SingleSupportAgent(object(), "test-model")
    assert RETIRED_TOOLS.isdisjoint(agent.get_tools())
    assert RETIRED_TOOLS.isdisjoint(agent.profile.tool_scope)


def test_retired_multi_agent_routing_members_are_gone():
    assert [member.value for member in AgentType] == ["support"]
    assert not hasattr(AgentStats, "routing_score")
    assert not hasattr(agent_orchestrator.BaseAgent, "_needs_escalation")
    assert not hasattr(PerformanceMonitor, "_generate_routing_suggestions")
    assert not hasattr(PerformanceMonitor, "_routing_penalty")
