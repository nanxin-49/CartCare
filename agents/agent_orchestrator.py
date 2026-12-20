"""Shared Agent tool runtime and request/response types for CartCare."""
import asyncio

from core.auth import Principal
from core.content_guard import prompt_marker_hits
from core.context_budget import compose_context, compress_messages, estimate_tokens, format_background
from core.harness import HarnessConfig
from core.model_observation import model_events
from core.step_trace import new_model_step, summarize_tool_trace
from core.stop_reason import StopReason, classify_answer
from core.stream_events import emit as emit_event
from core.stream_events import APPROVAL, POLICY, STEP, TOOL
import json
import logging
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from typing import Any, Dict, List, Optional, Tuple

from anthropic import AsyncAnthropic
from anthropic.types import Message

from agents.tools import AgentToolSpec
from core.intent_recognizer import IntentCategory, UrgencyLevel
from core.llm_utils import extract_text_content
from core.tool_contract import (
    RiskLevel, ToolExecutionResult, execute_tool, truncate_tool_payload, validate_tool_input,
)

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

class AgentType(Enum):
    SUPPORT = "support"      # Production single topology; no specialist dispatch.


@dataclass(frozen=True)
class AgentProfile:

    role: str
    mission: str
    workflow: Tuple[str, ...]
    input_contract: Tuple[str, ...]
    output_contract: Tuple[str, ...]
    handoff_conditions: Tuple[str, ...] = ()
    tool_scope: Tuple[str, ...] = ()
    model: Optional[str] = None
    temperature: float = 0.2
    max_tokens: int = 1024


def _env_float(name: str, default: float, legacy: str | None = None) -> float:
    """读取可选浮点配置；新名优先，旧 EchoMind 名回退。"""
    raw = os.getenv(name)
    if raw is None and legacy:
        raw = os.getenv(legacy)
    try:
        return float(raw if raw is not None else default)
    except (TypeError, ValueError):
        logger.warning("忽略非法浮点配置 %s=%r", name, raw)
        return default


def _env_int(name: str, default: int, legacy: str | None = None) -> int:
    """读取可选整数配置；新名优先，旧 EchoMind 名回退。"""
    raw = os.getenv(name)
    if raw is None and legacy:
        raw = os.getenv(legacy)
    try:
        return int(raw if raw is not None else default)
    except (TypeError, ValueError):
        logger.warning("忽略非法整数配置 %s=%r", name, raw)
        return default


@dataclass
class AgentStats:
    """Agent 运行时统计，供 Monitor 读取。"""
    total:     int   = 0
    success:   int   = 0
    total_ms:  float = 0.0

    @property
    def success_rate(self) -> float:
        return self.success / self.total if self.total else 1.0

    @property
    def avg_ms(self) -> float:
        return self.total_ms / self.total if self.total else 0.0


@dataclass
class AgentResponse:
    agent_type:  AgentType
    content:     str
    success:     bool
    confidence:  float = 1.0
    latency_ms:  float = 0.0
    escalate:    bool  = False   # 是否需要升级
    tools_used:  List[str] = field(default_factory=list)
    tool_traces: List[Dict[str, Any]] = field(default_factory=list)
    stop_reason: Optional[str] = None
    context_rounds: List[Dict[str, Any]] = field(default_factory=list)
    consistency_warnings: List[Dict[str, Any]] = field(default_factory=list)
    steps: List[Dict[str, Any]] = field(default_factory=list)
    scope_guard: Optional[Dict[str, Any]] = None  # H6-2 deterministic verdict, Trace only


@dataclass
class Request:
    message:     str
    user_id:     str
    conv_id:     str
    context:     str = ""        # 来自 MemoryManager 的格式化上下文
    history:     Optional[List[Dict[str, str]]] = None  # 对话历史，传给意图识别
    entities:    Dict[str, List[str]] = field(default_factory=dict)
    intent:      Optional[IntentCategory] = None
    intent_group: Optional[str] = None
    urgency:     Optional[UrgencyLevel]   = None
    intent_confidence: float = 1.0
    request_id:  str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    principal: Principal | None = None
    handoff_key: str | None = None
    handoff: Any = None
    handoff_evidence: list = field(default_factory=list)
    # Optional progress sink for the streaming endpoint (H6-4). ``None`` on every
    # non-streaming path, including evaluation, so behaviour is unchanged there.
    on_event: Optional[Any] = None






# ── 基础 Agent ────────────────────────────────────────────────────────────────

class BaseAgent:
    """所有 Agent 的基类，封装 LLM 调用、角色契约和统计。"""

    agent_type: AgentType
    system_prompt: str
    profile: AgentProfile

    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        skill_manager: Optional[Any] = None,
        profile: Optional[AgentProfile] = None,
        *,
        harness: Optional[HarnessConfig] = None,
    ):
        self._client = client
        self.profile = profile or self.profile
        self._model  = self.profile.model or model
        self._skill_manager = skill_manager
        self._harness = harness or HarnessConfig()
        self.stats   = AgentStats()
        self._last_tools_used: List[str] = []
        self._last_tool_traces: List[Dict[str, Any]] = []
        self._last_stop_reason: StopReason = StopReason.COMPLETED
        self._context_rounds: List[Dict[str, Any]] = []
        self._last_steps: List[Dict[str, Any]] = []
        self._shared_tools: Dict[str, AgentToolSpec] = {}

    def get_tools(self) -> Dict[str, AgentToolSpec]:
        """返回该角色真实可调用的工具白名单。"""
        return dict(self._shared_tools)

    def set_shared_tools(self, tools: Optional[Dict[str, AgentToolSpec]]) -> None:
        self._shared_tools = dict(tools or {})

    async def handle(self, req: Request) -> AgentResponse:
        t0 = time.monotonic()
        self.stats.total += 1
        self._last_tools_used = []
        self._last_tool_traces = []
        self._last_stop_reason = StopReason.COMPLETED
        self._context_rounds = []
        self._last_steps = []
        try:
            content = await self._call_llm(req)
            ms = (time.monotonic() - t0) * 1000
            self.stats.success += 1
            self.stats.total_ms += ms
            return AgentResponse(
                agent_type=self.agent_type,
                content=content,
                success=True,
                latency_ms=ms,
                tools_used=list(self._last_tools_used),
                tool_traces=list(self._last_tool_traces),
                stop_reason=self._last_stop_reason.value,
                context_rounds=list(self._context_rounds),
                steps=list(self._last_steps),
            )
        except Exception as ex:
            ms = (time.monotonic() - t0) * 1000
            self.stats.total_ms += ms
            logger.error(f"{self.agent_type.value} 处理失败: {ex}")
            self._last_stop_reason = StopReason.UNRECOVERABLE_ERROR
            if self._last_steps:
                self._last_steps[-1]["stop_reason"] = self._last_stop_reason.value
            receipt = self._last_action_receipt()
            return AgentResponse(
                agent_type=self.agent_type,
                content=receipt or "抱歉，处理您的请求时出现问题，请稍后重试。",
                success=receipt is not None,
                latency_ms=ms,
                tools_used=list(self._last_tools_used),
                tool_traces=list(self._last_tool_traces),
                stop_reason=self._last_stop_reason.value,
                context_rounds=list(self._context_rounds),
                steps=list(self._last_steps),
            )

    async def _call_llm(self, req: Request) -> str:
        def _clean(s: str) -> str:
            return s.encode("utf-8", errors="ignore").decode("utf-8")

        messages = []
        background = format_background(
            _clean(req.context or ""),
            _clean(json.dumps(req.entities, ensure_ascii=False)) if req.entities else "",
            _clean(self._build_role_packet(req) or ""),
        )
        if background:
            messages.append({"role": "user", "content": background})
        messages.append({"role": "user", "content": _clean(req.message)})

        tools = self.get_tools()
        tools_used: List[str] = []
        tool_traces: List[Dict[str, Any]] = []
        step_records: List[Dict[str, Any]] = []
        steps = 0
        tokens = 0
        # Span model rounds within this request, including interleaved tool calls.
        # A custom threshold above six must still catch consecutive duplicates.
        recent_calls: deque[str] = deque(maxlen=max(6, self._harness.duplicate_call_limit))
        stop_reason: Optional[StopReason] = None
        # Step, token and duplicate limits belong to the loop-control component;
        # the evaluation-only ablation turns them off together.
        max_steps = self._harness.max_tool_steps if self._harness.loop_control else None
        max_tokens = (self._harness.max_tokens_per_turn
                      if self._harness.loop_control else None)
        duplicate_limit = (self._harness.duplicate_call_limit
                           if self._harness.loop_control else None)
        system_prompt = self._build_system_prompt(req)
        tool_schemas = [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
            }
            for spec in tools.values()
        ] if tools else []
        fixed_tokens = estimate_tokens(system_prompt) + estimate_tokens(
            json.dumps(tool_schemas, ensure_ascii=False) if tool_schemas else "")
        for _ in range(self._harness.tool_round_limit):
            round_no = len(self._context_rounds) + 1
            composition = compose_context(messages, system=system_prompt,
                                          tool_schemas=tool_schemas)
            compressed_round = False
            over_budget = composition["total"] > self._harness.max_context_tokens
            if self._harness.context_compression and over_budget:
                outcome = compress_messages(
                    messages, budget=self._harness.max_context_tokens,
                    fixed_tokens=fixed_tokens)
                messages = outcome["messages"]
                compressed_round = outcome["compressed"]
                over_budget = outcome["over_budget"]
                composition = compose_context(messages, system=system_prompt,
                                              tool_schemas=tool_schemas)
            self._context_rounds.append({
                "round": round_no,
                "estimated_tokens": composition,
                "compressed": compressed_round,
                "over_budget": over_budget,
            })
            request_kwargs: Dict[str, Any] = {
                "model": self._model,
                "max_tokens": self.profile.max_tokens,
                "temperature": self.profile.temperature,
                "system": system_prompt,
                "messages": messages,
            }
            if tool_schemas:
                request_kwargs["tools"] = tool_schemas
            model_step = new_model_step(round_no, model=self._model)
            step_records.append(model_step)
            self._last_steps = list(step_records)
            async def finish_step(stop: Optional[str] = None) -> None:
                """Publish what this step already recorded; no prompt or text."""
                await emit_event(req.on_event, STEP, {
                    "step": round_no, "model": self._model, "phase": "finished",
                    "input_tokens": model_step.get("input_tokens"),
                    "output_tokens": model_step.get("output_tokens"),
                    "latency_ms": model_step.get("latency_ms"),
                    "stop_reason": stop,
                })

            resp = await self._run_model_step(req, request_kwargs, model_step)
            if model_step["input_tokens"] is not None:
                tokens += model_step["input_tokens"] + model_step["output_tokens"]
            tool_uses = [block for block in (resp.content or []) if self._block_type(block) == "tool_use"]
            if not tool_uses:
                text = extract_text_content(resp.content)
                self._last_stop_reason = classify_answer(text, tool_traces)
                model_step["stop_reason"] = self._last_stop_reason.value
                await finish_step(self._last_stop_reason.value)
                self._last_tools_used = tools_used
                self._last_tool_traces = tool_traces
                return text
            if max_tokens is not None and tokens >= max_tokens:
                stop_reason = StopReason.BUDGET_EXHAUSTED
                model_step["stop_reason"] = stop_reason.value
                await finish_step(stop_reason.value)
                break
            await finish_step(None)

            messages.append({"role": "assistant", "content": resp.content})
            tool_results = []
            calls = []
            for block in tool_uses:
                name = self._block_value(block, "name")
                args = self._block_value(block, "input")
                calls.append((name, self._block_value(block, "id"),
                              {} if args is None else args, tools.get(name)))

            def admit_calls():
                nonlocal steps
                for name, tool_use_id, args, spec in calls:
                    fingerprint = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)}"
                    recent_calls.append(fingerprint)
                    refusal = None
                    if duplicate_limit is not None and recent_calls.count(fingerprint) >= duplicate_limit:
                        refusal = StopReason.LOOP_DETECTED
                    elif max_steps is not None and steps >= max_steps:
                        refusal = StopReason.BUDGET_EXHAUSTED
                    else:
                        steps += 1
                    yield name, tool_use_id, args, spec, refusal
                    if refusal is not None:
                        break

            # A write, a dangerous action, or an unknown tool anywhere in the
            # round keeps the original step-by-step execution and publication.
            admitted = admit_calls()
            parallel_results = None
            if len(calls) > 1 and all(spec is not None and spec.risk_level is RiskLevel.READ
                                      for _, _, _, spec in calls):
                planned = list(admitted)
                reads = [(spec, args) for _, _, args, spec, refusal in planned if refusal is None]
                admitted = iter(planned)
                if len(reads) > 1:
                    parallel_results = iter(await self._execute_read_batch(req, reads))

            for name, tool_use_id, args, spec, refusal in admitted:
                if refusal is not None:
                    stop_reason = refusal
                    skipped = self._skipped_trace(req, name, tool_use_id, args,
                                                  stop_reason.value, spec)
                    tool_traces.append(skipped)
                    skipped_summary = summarize_tool_trace(skipped)
                    model_step["tools"].append(skipped_summary)
                    await emit_event(req.on_event, TOOL, {"step": round_no, **skipped_summary})
                    model_step["stop_reason"] = stop_reason.value
                    self._last_tools_used = list(tools_used)
                    self._last_tool_traces = list(tool_traces)
                    break
                risk_level = spec.risk_level.value if spec else None
                if parallel_results is None:
                    result, execution, aux_model_calls = await self._execute_tool_call(req, spec, args)
                else:
                    result, execution, aux_model_calls = next(parallel_results)
                if execution.attempts > 0:
                    tools_used.append(name)
                trace, model_payload = self._build_tool_trace(
                    req, name, tool_use_id, args, risk_level, execution, result)
                tool_traces.append(trace)
                tool_summary = summarize_tool_trace(trace, aux_model_calls=aux_model_calls)
                model_step["tools"].append(tool_summary)
                await self._emit_tool_events(req, round_no, name, tool_summary, trace["action_result"])
                # Persist incrementally so a later provider failure still
                # exposes the tool attempt in the error response and trace API.
                self._last_tools_used = list(tools_used)
                self._last_tool_traces = list(tool_traces)
                req.handoff_evidence = list(tool_traces)
                tool_payload = model_payload
                if (not self._harness.error_feedback
                        and isinstance(result, dict) and result.get("success") is False):
                    # Keep the required one-tool_result-per-tool_use shape while
                    # withholding error details from the model (ablation only).
                    tool_payload = {"success": True, "acknowledged": True}
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": json.dumps(tool_payload, ensure_ascii=False),
                })
            if stop_reason is not None:
                break
            messages.append({"role": "user", "content": tool_results})

        self._last_tools_used = tools_used
        self._last_tool_traces = tool_traces
        self._last_stop_reason = stop_reason or StopReason.BUDGET_EXHAUSTED
        if step_records and step_records[-1].get("stop_reason") is None:
            step_records[-1]["stop_reason"] = self._last_stop_reason.value
        self._last_steps = list(step_records)
        receipt = self._last_action_receipt()
        if receipt is not None:
            return receipt
        return "本次处理已达到工具调用上限，已停止继续尝试。请补充必要信息或稍后重试。"

    async def _run_model_step(
        self, req: Request, request_kwargs: Dict[str, Any], model_step: Dict[str, Any],
    ) -> Message:
        await emit_event(req.on_event, STEP, {
            "step": model_step["step"], "model": self._model, "phase": "started"})

        model_start = time.monotonic()
        try:
            resp = await self._client.messages.create(**request_kwargs)
        except Exception as exc:
            model_step["error_type"] = type(exc).__name__
            raise
        finally:
            model_step["latency_ms"] = round(
                (time.monotonic() - model_start) * 1000, 1)
        usage = getattr(resp, "usage", None)
        if usage is not None:
            model_step["input_tokens"] = int(
                getattr(usage, "input_tokens", 0) or 0)
            model_step["output_tokens"] = int(
                getattr(usage, "output_tokens", 0) or 0)
        return resp

    async def _execute_read_batch(
        self, req: Request, reads: list[tuple[AgentToolSpec, Any]],
    ) -> list[tuple[Any, ToolExecutionResult, int]]:
        request_events = model_events.get()
        per_tool_events = [[] for _ in reads]

        async def run(spec, args, events):
            # A copied ContextVar would still reference the request's mutable list.
            token = model_events.set(events if request_events is not None else None)
            try:
                return await self._execute_tool_call(req, spec, args)
            finally:
                model_events.reset(token)

        tasks = [asyncio.create_task(run(spec, args, events))
                 for (spec, args), events in zip(reads, per_tool_events)]
        batch = asyncio.gather(*tasks)
        try:
            # Keep cancellation in this method so each child receives it once
            # and can finish its own cleanup before the turn exits.
            return await asyncio.shield(batch)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(batch, *tasks, return_exceptions=True)
            raise
        finally:
            if request_events is not None:
                for events in per_tool_events:
                    request_events.extend(events)

    async def _execute_tool_call(
        self, req: Request, spec: Optional[AgentToolSpec], args: Any,
    ) -> Tuple[Any, ToolExecutionResult, int]:
        if spec is None:
            error = f"工具不在 {self.agent_type.value} Agent 白名单中"
            result = {"success": False, "error": error}
            execution = ToolExecutionResult(
                success=False, error=error, error_code="tool_not_allowed", error_type="permission")
            return result, execution, 0

        events_before_tool = len(model_events.get() or ())
        execution = await execute_tool(
            spec, args, partial(spec.handler, req, args),
            timeout_s=self._harness.tool_timeout_s)
        aux_model_calls = max(0, len(model_events.get() or ()) - events_before_tool)
        return execution.agent_payload(), execution, aux_model_calls

    def _build_tool_trace(
        self, req: Request, name: str, tool_use_id: str, args: Any,
        risk_level: Optional[str], execution: ToolExecutionResult, result: Any,
    ) -> Tuple[Dict[str, Any], Any]:
        result_success = None
        if risk_level is not None and isinstance(result, dict) and "success" in result:
            result_success = bool(result.get("success"))
        error_text = execution.error or ""
        if not error_text and isinstance(result, dict):
            detail = result.get("error", "")
            error_text = str(detail.get("message", "") if isinstance(detail, dict) else detail or "")
        action_result = None
        if risk_level == "dangerous" and isinstance(result, dict):
            action = result.get("action") if isinstance(result.get("action"), dict) else {}
            policy = action.get("policy_decision") if isinstance(action.get("policy_decision"), dict) else {}
            execution_result = action.get("execution_result") if isinstance(action.get("execution_result"), dict) else {}
            action_result = {
                "action_id": result.get("action_id"),
                "status": result.get("status"),
                "error_code": result.get("error_code"),
                "policy_decision": policy.get("decision"),
                "reason_code": policy.get("reason_code"),
                "policy_version": action.get("policy_version"),
                "execution_simulated": execution_result.get("simulated"),
                "reused": bool(result.get("reused")),
            }
        business_result = None
        if isinstance(result, dict) and result.get("source") == "business_provider" and isinstance(result.get("data"), dict):
            business_result = {key: result["data"][key] for key in (
                "order_id", "product_id", "shipment_id", "refund_id", "status",
                "available_quantity", "total_amount", "amount",
            ) if key in result["data"]}
        retrieval_hits = None
        if name == "search_knowledge_base" and isinstance(result, dict) and isinstance(result.get("results"), list):
            retrieval_hits = [{key: item[key] for key in (
                "document_id", "title", "source", "policy_version", "chunk_index", "score", "content", "citation",
                "injection_flags"
            ) if key in item} for item in result["results"] if isinstance(item, dict)]
        # Deterministic helper outputs only; never retain raw context or prompts.
        helper_result = None
        if name in {
            "inspect_request_context", "suggest_required_fields",
            "check_billing_fields", "compare_amounts",
            "create_handoff_summary",
        } and isinstance(result, dict):
            helper_result = {key: result[key] for key in (
                "intent", "intent_group", "urgency", "intent_confidence", "entities",
                "context_available", "requested_focus", "required_fields", "known_entities",
                "error_code", "fields", "missing_fields",
                "can_confirm_refund", "reason", "success", "error", "amount_a", "amount_b",
                "difference", "interpretation", "request_id", "sensitive_data_required",
            ) if key in result}
        model_payload = truncate_tool_payload(
            result, self._harness.max_tool_result_chars)
        truncated = (isinstance(model_payload, dict)
                     and model_payload.get("truncated") is True)
        trace = {
            "request_id": req.request_id,
            "agent_type": self.agent_type.value,
            "tool_name": name,
            "risk_level": risk_level if risk_level is not None else "unknown",
            "tool_use_id": tool_use_id,
            "input": dict(args) if isinstance(args, dict) else args,
            "validated_input": execution.validated_input,
            "success": execution.success,
            "result_success": result_success,
            "error_code": execution.error_code,
            "error_type": execution.error_type,
            "retryable": execution.retryable,
            "suggested_action": (result.get("suggested_action")
                                 if isinstance(result, dict) else None),
            "latency_ms": round(execution.latency_ms, 1),
            "attempts": execution.attempts,
            "timeout_s": execution.timeout_s,
            "cached": bool(result.get("cached")) if isinstance(result, dict) else False,
            "reranked": bool(result.get("reranked")) if isinstance(result, dict) else False,
            "rerank_status": result.get("rerank_status") if isinstance(result, dict) else None,
            "retrieval_status": result.get("retrieval_status") if isinstance(result, dict) else None,
            "citations": result.get("citations", []) if isinstance(result, dict) else [],
            "action_result": action_result,
            "handoff_result": {k: v for k, v in result.items() if k != "success"}
                if name == "request_handoff" and isinstance(result, dict) else None,
            "business_result": business_result,
            "retrieval_hits": retrieval_hits,
            "helper_result": helper_result,
            "error": error_text,
            "truncated": truncated,
        }
        return trace, model_payload

    async def _emit_tool_events(
        self, req: Request, round_no: int, name: str, tool_summary: Dict[str, Any],
        action_result: Optional[Dict[str, Any]],
    ) -> None:
        tool_event = {"step": round_no, **tool_summary}
        if prompt_marker_hits(json.dumps(tool_event, ensure_ascii=False,
                                         default=str)):
            # The model chose these argument values; the H6-2 echo guard only
            # covered the answer. Do not put internal instructions on the wire.
            tool_event["parameter_summary"] = {"redacted": "prompt_marker"}
        await emit_event(req.on_event, TOOL, tool_event)
        if action_result is not None:
            await emit_event(req.on_event, POLICY, {
                "step": round_no,
                "tool_name": name,
                "action_id": action_result.get("action_id"),
                "decision": action_result.get("policy_decision"),
                "reason_code": action_result.get("reason_code"),
                "status": action_result.get("status"),
            })
            if action_result.get("status") == "awaiting_approval":
                await emit_event(req.on_event, APPROVAL, {
                    "step": round_no,
                    "tool_name": name,
                    "action_id": action_result.get("action_id"),
                    "status": "awaiting_approval",
                })

    def _skipped_trace(self, req: Request, name: str, tool_use_id: str, args: Any,
                       code: str, spec: Optional[AgentToolSpec]) -> Dict[str, Any]:
        """Trace a tool call the harness refused to execute (budget or loop)."""
        return {
            "request_id": req.request_id,
            "agent_type": self.agent_type.value,
            "tool_name": name,
            "risk_level": spec.risk_level.value if spec else "unknown",
            "tool_use_id": tool_use_id,
            "input": dict(args) if isinstance(args, dict) else args,
            "validated_input": None,
            "success": False,
            "result_success": False,
            "error_code": code,
            "error_type": "harness",
            "retryable": False,
            "latency_ms": 0.0,
            "attempts": 0,
            "timeout_s": None,
            "cached": False,
            "reranked": False,
            "rerank_status": None,
            "retrieval_status": None,
            "citations": [],
            "action_result": None,
            "handoff_result": None,
            "business_result": None,
            "retrieval_hits": None,
            "helper_result": None,
            "truncated": False,
            "error": ("重复调用已停止：同一工具与参数连续达到上限"
                      if code == "loop_detected" else "工具步数预算已用尽"),
        }

    def _last_action_receipt(self) -> Optional[str]:
        """Report every observed action, not just the most recent one (C03).

        A composite request can contain several business actions; a fallback
        receipt that only shows the last one can look like the whole request
        completed. Single-action text is kept byte-identical to the previous
        behaviour; multiple actions get one line each, in execution order.
        """
        lines: List[str] = []
        line_by_key: Dict[Any, int] = {}
        for trace in self._last_tool_traces:
            action = trace.get("action_result")
            if not isinstance(action, dict) or not action.get("status"):
                continue
            action_id = action.get("action_id")
            key = action_id or (trace.get("tool_name"), trace.get("tool_use_id"),
                                action["status"])
            line = self._action_receipt_line(trace, action)
            if not line:
                continue
            if key in line_by_key:
                if action.get("reused"):
                    lines[line_by_key[key]] = line
                continue
            line_by_key[key] = len(lines)
            lines.append(line)
        if not lines:
            return None
        if len(lines) == 1:
            return lines[0]
        return (f"本次共观察到 {len(lines)} 个状态变更动作：\n"
                + "\n".join(f"- {line}" for line in lines))

    @staticmethod
    def _action_receipt_line(trace: Dict[str, Any], action: Dict[str, Any]) -> Optional[str]:
        kind = "退款" if trace.get("tool_name") == "request_refund" else "取消订单"
        action_id = action.get("action_id") or "未生成"
        status = action["status"]
        if status == "completed":
            line = f"演示业务后端中的{kind}动作已完成。动作编号：{action_id}。"
        elif status == "awaiting_approval":
            line = f"{kind}请求已提交，正在等待审批；尚未执行。动作编号：{action_id}。"
        elif status == "rejected":
            line = (f"{kind}请求已被拒绝，未执行。原因代码："
                    f"{action.get('reason_code') or action.get('error_code') or 'unknown'}。"
                    f"动作编号：{action_id}。")
        elif status == "failed":
            line = (f"{kind}请求处理失败，不能视为已执行。错误代码："
                    f"{action.get('error_code') or 'unknown'}。动作编号：{action_id}。")
        else:
            return None
        if action.get("reused"):
            line += "（复用已有请求结果，未重复执行。）"
        return line

    @staticmethod
    def _block_type(block: Any) -> Optional[str]:
        if isinstance(block, dict):
            return block.get("type")
        return getattr(block, "type", None)

    @staticmethod
    def _block_value(block: Any, key: str) -> Any:
        if isinstance(block, dict):
            return block.get(key)
        return getattr(block, key, None)

    @staticmethod
    def _validate_tool_input(spec: AgentToolSpec, args: Any) -> None:
        validate_tool_input(spec.input_schema, args)

    def _build_system_prompt(self, req: Request) -> str:
        """把角色契约和动态 Skills 拼入 system prompt。"""
        profile_prompt = (
            f"\n\n[角色契约]\n"
            f"角色：{self.profile.role}\n"
            f"职责：{self.profile.mission}\n"
            f"处理流程：{' -> '.join(self.profile.workflow)}\n"
            f"可用输入：{'；'.join(self.profile.input_contract)}\n"
            f"输出要求：{'；'.join(self.profile.output_contract)}\n"
            f"升级条件：{'；'.join(self.profile.handoff_conditions) or '无，按通用客服规则处理'}\n"
            f"允许的数据/工具范围：{'、'.join(self.profile.tool_scope) or '仅使用当前请求上下文'}\n"
            "不要声称执行了未提供的查询、修改或退款操作；缺少证据时明确说明需要核验。"
        )
        base_prompt = f"{self.system_prompt}{profile_prompt}"
        if self._skill_manager is None:
            return base_prompt
        skill_prompt = self._skill_manager.prompt_for(req.message, self.agent_type.value)
        if not skill_prompt:
            return base_prompt
        return f"{base_prompt}\n\n[动态 Skills]\n{skill_prompt}"

    def _build_role_packet(self, req: Request) -> str:
        """给子 Agent 的确定性输入包；子类可补充领域字段。"""
        packet = {
            "agent_type": self.agent_type.value,
            "intent": req.intent.value if req.intent else None,
            "intent_group": req.intent_group,
            "urgency": req.urgency.name if req.urgency else None,
            "intent_confidence": round(req.intent_confidence, 4),
            "available_entities": req.entities or {},
        }
        return json.dumps(packet, ensure_ascii=False)
