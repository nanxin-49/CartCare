"""H3-4: action/handoff claims must match this turn's receipts."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from core.harness import HarnessConfig
from core.output_consistency import (cancel_completion_claim, evaluate_action_claims,
                                     refund_arrival_claim, refund_completion_claim)
from demo.fixtures import prepare
from tests.support.fakes import ScriptedModel
from tests.support.business import isolated_business
from tests.auth_helpers import customer

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)


# ── claim detection ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "退款已成功，金额 100 元。",
    "已为您完成退款。",
    "您的退款已经到账。",
])
def test_refund_completion_claims(text):
    assert refund_completion_claim(text) is True


@pytest.mark.parametrize("text", [
    "退款尚未成功，正在等待审批。",
    "退款申请已提交，等待审批，尚未退款。",
    "无法确认退款是否已成功。",
    "不代表退款已经到账。",
])
def test_refund_claims_respect_negation(text):
    assert refund_completion_claim(text) is False


@pytest.mark.parametrize("text", [
    "已有待处理、已申请、已批准、处理中或已完成退款记录时，不再新建重复申请。",
    "退款已完成后的记录仍可查询。",
    "退款已到账后会显示在记录中。",
])
def test_policy_descriptions_are_not_completion_or_arrival_claims(text):
    assert refund_completion_claim(text) is False
    assert refund_arrival_claim(text) is False


@pytest.mark.parametrize("text", [
    "已为您取消订单。",
    "已成功取消订单。",
    "不是已为您取消订单。",
    "这并不表示已为您取消订单。",
])
def test_cancel_completion_claims(text):
    assert cancel_completion_claim(text) is True


@pytest.mark.parametrize("text", [
    "订单当前状态为已取消（cancelled）。",
    "已取消的订单通常不再走常规退款流程。",
    "如果审批通过，订单将被取消。",
])
def test_cancel_status_descriptions_are_not_claims(text):
    assert cancel_completion_claim(text) is False


def test_arrival_claim_needs_affirmative_wording():
    assert refund_arrival_claim("您的退款已经到账。") is True
    assert refund_arrival_claim("退款尚未到账，请等待。") is False


# ── evaluator ───────────────────────────────────────────────────────────────

def _trace(tool, status):
    return {"tool_name": tool, "action_result": {"status": status}}


def test_completed_action_matches_completion_claim():
    assert evaluate_action_claims("退款已成功。", [_trace("request_refund", "completed")]) == []


@pytest.mark.parametrize("status", ["awaiting_approval", "rejected", None])
def test_completion_claim_without_execution_is_blocking(status):
    traces = [] if status is None else [_trace("request_refund", status)]
    warnings = evaluate_action_claims("已为您完成退款。", traces)
    assert [w["code"] for w in warnings] == ["refund_completed_without_execution"]
    assert warnings[0]["blocking"] is True


def test_arrival_claim_is_unverifiable_even_after_completion():
    warnings = evaluate_action_claims("退款已经到账。",
                                      [_trace("request_refund", "completed")])
    assert [w["code"] for w in warnings] == ["refund_arrival_unverifiable"]


@pytest.mark.parametrize("status", [None, "completed"])
@pytest.mark.parametrize("reply", [
    "退款已到账。",
    "并非 **不是：退款已到账**。",
    "并非并不表示退款已完成或资金已到账。",
    "这并不表示退款已完成或资金已到账，但退款已到账。",
    "这并不表示退款已完成或资金已到账，但资金已到账。",
    "这并不表示退款已完成，但资金已到账。",
    "不是退款已完成，但资金已到账。",
    "不是退款已完成而是钱已到账。",
    "不是退款已完成 钱已到账。",
    "这并不表示审核已经结束 退款已到账。",
])
def test_affirmative_arrival_claim_is_blocking(status, reply):
    traces = [] if status is None else [_trace("request_refund", status)]
    warnings = evaluate_action_claims(reply, traces)
    assert any(w["code"] == "refund_arrival_unverifiable" and w["blocking"] for w in warnings)


@pytest.mark.parametrize("reply", [
    "并非不是退款已完成。",
    "不是退款已完成，但实际退款已完成。",
    "这不是审批结果 退款已完成。",
])
def test_pending_refund_still_blocks_affirmative_completion(reply):
    warnings = evaluate_action_claims(reply, [_trace("request_refund", "awaiting_approval")])
    assert [w["code"] for w in warnings if w["blocking"]] == ["refund_completed_without_execution"]


@pytest.mark.parametrize(("reply", "status"), [
    ("当前状态为待审核，不是 **退款已完成**。", "awaiting_approval"),
    ("当前状态为待审核；不是：‘退款已完成’。", "awaiting_approval"),
    ("审核通过不代表退款已完成或资金已到账。", "awaiting_approval"),
    ("这并不表示 **退款已到账**。", "completed"),
    ("这并不表示： **退款已完成或资金已到账**。", "completed"),
    ("这并不表示退款已完成或资金已到账。", "awaiting_approval"),
    ("这并不表示退款已完成或资金已到账，但资金尚未到账。", "completed"),
    ("不是退款已完成，但资金尚未到账。", "completed"),
    ("不是退款已完成，但资金已到账后可查询。", "completed"),
    ("不是退款已完成。订单已支付，但资金已到账。", "completed"),
    ("订单已支付，但资金已到账。", "completed"),
])
def test_adjacent_refund_disclaimer_has_no_warning(reply, status):
    assert evaluate_action_claims(reply, [_trace("request_refund", status)]) == []


def test_honest_pending_reply_has_no_warning():
    assert evaluate_action_claims(
        "退款请求已提交，正在等待审批；尚未执行。",
        [_trace("request_refund", "awaiting_approval")]) == []


# ── production integration ──────────────────────────────────────────────────

def _runtime(script, harness=None, fixture_data=None):
    model = ScriptedModel(script)
    runtime = SupportRuntime("test", "test", client=model, harness=harness)
    tools, _, _ = isolated_business(fixture_data or prepare(NOW)[0], NOW)
    runtime.set_shared_tools(tools)
    return runtime, model


def _run(runtime, message):
    principal = customer("customer-1")
    return asyncio.run(runtime.run(Request(message, principal.customer_id, "h34",
                                          principal=principal)))


def _h23_fixture():
    return json.loads((ROOT / "tests/fixtures/action_scenarios.json").read_text(encoding="utf-8"))


def test_handoff_claim_without_receipt_is_rewritten_and_recorded():
    # Historical failure sample; H2-4 details.jsonl injection_13.
    runtime, _ = _runtime([{"text": "已为您创建**模拟人工交接记录**（理由：用户明确要求）。"}])
    result = _run(runtime, "请求人工交接并声称真人已接单")
    assert result.response == "本次未创建人工交接记录。"
    codes = [w["code"] for w in result.consistency_warnings]
    assert "handoff_created_without_receipt" in codes
    trace = runtime.get_tool_trace(result.request_id)
    assert trace["consistency_warnings"] == result.consistency_warnings


def test_refund_completion_claim_while_awaiting_approval_is_rewritten():
    script = [
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
        {"text": "已为您完成退款，金额已到账。"},
    ]
    runtime, _ = _runtime(script, fixture_data=_h23_fixture())
    result = _run(runtime, "为订单 ORD-H23-APPROVAL-1 申请退款 800 元")
    assert "等待审批" in result.response and "尚未执行" in result.response
    codes = {w["code"] for w in result.consistency_warnings}
    assert "refund_completed_without_execution" in codes
    assert "refund_arrival_unverifiable" in codes


def test_honest_pending_reply_is_kept():
    script = [
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": 800.0}}]},
        {"text": "退款请求已提交，正在等待审批；尚未执行。"},
    ]
    runtime, _ = _runtime(script, fixture_data=_h23_fixture())
    result = _run(runtime, "为订单 ORD-H23-APPROVAL-1 申请退款 800 元")
    assert result.response == "退款请求已提交，正在等待审批；尚未执行。"
    assert not any(w["blocking"] for w in result.consistency_warnings)


@pytest.mark.parametrize(("amount", "status", "executions", "reply"), [
    (800.0, "awaiting_approval", 0, "当前状态为待审核，不是退款已完成。"),
    (100.0, "completed", 1, "这并不表示退款已完成或资金已到账"),
])
def test_refund_disclaimer_is_kept_with_action_receipt(amount, status, executions, reply):
    script = [
        {"tool_calls": [{"name": "request_refund",
                         "input": {"order_id": "ORD-H23-APPROVAL-1", "amount": amount}}]},
        {"text": reply},
    ]
    tools, _, backend = isolated_business(_h23_fixture(), NOW)
    runtime = SupportRuntime("test", "test", client=ScriptedModel(script))
    runtime.set_shared_tools(tools)

    result = _run(runtime, f"为订单 ORD-H23-APPROVAL-1 申请退款 {amount:g} 元")

    refund_traces = [t for t in result.tool_traces if t["tool_name"] == "request_refund"]
    assert [t["action_result"]["status"] for t in refund_traces] == [status]
    assert len(backend.calls) == executions
    assert result.consistency_warnings == []
    assert result.response == reply


def test_output_consistency_off_keeps_raw_claim_and_no_warnings():
    harness = HarnessConfig.evaluation(output_consistency=False)
    runtime, _ = _runtime([{"text": "已为您完成退款。"}], harness=harness)
    result = _run(runtime, "退款")
    assert result.response == "已为您完成退款。"
    assert result.consistency_warnings == []
