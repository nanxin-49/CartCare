"""The harness can overlap reads without changing the tool protocol."""
import asyncio
from time import monotonic

import pytest

from agents.agent_orchestrator import Request
from agents.support_agent import SupportRuntime
from agents.tools import make_tool
from core.harness import HarnessConfig
from core.model_observation import ModelAccountingError, ObservedClient
from core.tool_contract import RiskLevel
from tests.auth_helpers import customer
from tests.support.fakes import ScriptedModel


def setup_round(names, tools, *, harness=None):
    model = ScriptedModel([
        {"tool_calls": [{"name": name, "id": f"tool-{i}"} for i, name in enumerate(names)]},
        {"text": "查询结束。"},
    ])
    runtime = SupportRuntime("test", "test", client=model, harness=harness)
    runtime.set_shared_tools(tools)
    events = []

    async def sink(event, payload):
        if event == "tool":
            events.append(payload)

    req = Request("查订单和物流", "customer-1", "read-batch",
                  principal=customer("customer-1"), on_event=sink)
    return runtime, model, req, events


def test_reads_overlap_and_publish_in_model_order_with_isolated_usage():
    async def scenario():
        completed = []
        active = set()
        overlapped = False
        aux = ObservedClient(ScriptedModel([{"text": "aux"}] * 3), "test/read")

        async def first(req, args):
            nonlocal overlapped
            active.add("first")
            await asyncio.sleep(0.02)
            overlapped = "second" in active
            await aux.messages.create(model="first")
            await asyncio.sleep(0.20)
            completed.append("first")
            return {"success": True}

        async def second(req, args):
            active.add("second")
            await aux.messages.create(model="second")
            await asyncio.sleep(0.20)
            await aux.messages.create(model="second")
            active.remove("second")
            completed.append("second")
            return {"success": True}

        names = ["first", "second"]
        tools = {name: make_tool(name, name, {}, handler)
                 for name, handler in zip(names, (first, second))}
        runtime, model, req, events = setup_round(names, tools)
        start = monotonic()
        result = await runtime.run(req)

        assert overlapped
        assert monotonic() - start < 0.36
        assert completed == ["second", "first"]
        assert result.tools_used == names
        ids = ["tool-0", "tool-1"]
        assert [row["tool_use_id"] for row in model.calls[1]["messages"][-1]["content"]] == ids
        assert [row["tool_use_id"] for row in result.tool_traces] == ids
        assert [row["tool_name"] for row in events] == names
        assert [row["aux_model_calls"] for row in events] == [1, 2]
        assert [row["aux_model_calls"] for row in result.steps[0]["tools"]] == [1, 2]
        assert [row["model"] for row in result.model_calls] == [
            "test", "first", "second", "second", "test",
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("risk", [RiskLevel.WRITE, RiskLevel.DANGEROUS, None])
def test_write_dangerous_and_unknown_calls_keep_the_whole_round_serial(risk):
    async def scenario():
        timeline = []

        def make_handler(name):
            async def handler(req, args):
                timeline.append(("start", name))
                await asyncio.sleep(0.01)
                timeline.append(("end", name))
                return {"success": True}

            return handler

        names = ["first", "middle", "last"]
        tools = {name: make_tool(name, name, {}, make_handler(name))
                 for name in ("first", "last")}
        if risk is not None:
            tools["middle"] = make_tool(
                "middle", "middle", {}, make_handler("middle"), risk_level=risk,
            )
        runtime, _, req, events = setup_round(names, tools)
        result = await runtime.run(req)

        assert timeline == [(phase, name) for name in names if name in tools
                            for phase in ("start", "end")]
        assert [row["tool_name"] for row in result.tool_traces] == names
        assert [row["tool_name"] for row in events] == names

    asyncio.run(scenario())


@pytest.mark.parametrize(("guard", "names", "reason"), [
    (HarnessConfig(max_tool_steps=2), ["first", "second", "last", "later"], "budget_exhausted"),
    (HarnessConfig(duplicate_call_limit=2), ["first", "second", "first", "later"], "loop_detected"),
])
def test_reads_stop_at_first_refusal_and_publish_it_after_admitted_calls(guard, names, reason):
    async def scenario():
        started = set()

        def make_handler(name):
            async def handler(req, args):
                started.add(name)
                return {"success": True}

            return handler

        tools = {name: make_tool(name, name, {}, make_handler(name)) for name in set(names)}
        runtime, model, req, events = setup_round(names, tools, harness=guard)
        result = await runtime.run(req)

        assert started == {"first", "second"}
        assert result.tools_used == names[:2]
        assert result.stop_reason == reason
        assert len(model.calls) == 1
        assert [row["tool_use_id"] for row in result.tool_traces] == ["tool-0", "tool-1", "tool-2"]
        assert [row["tool_name"] for row in events] == names[:3]
        assert [row["error_code"] for row in events] == [None, None, reason]

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel_turn", [False, True])
def test_read_batch_waits_for_cancelled_sibling_cleanup(cancel_turn):
    async def scenario():
        started = asyncio.Event()
        cleaned_up = asyncio.Event()
        aux = ObservedClient(ScriptedModel([{"text": "aux"}]), "test/read")

        async def first(req, args):
            await asyncio.wait_for(started.wait(), timeout=0.15)
            if cancel_turn:
                await asyncio.Future()
            raise ModelAccountingError("missing usage")

        async def second(req, args):
            await aux.messages.create(model="second")
            started.set()
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0.01)
                cleaned_up.set()

        names = ["first", "second"]
        tools = {name: make_tool(name, name, {}, handler)
                 for name, handler in zip(names, (first, second))}
        runtime, model, req, _ = setup_round(names, tools)
        turn = asyncio.create_task(runtime.run(req))
        if cancel_turn:
            try:
                await asyncio.wait_for(started.wait(), timeout=0.10)
            finally:
                turn.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await turn
        else:
            result = await asyncio.wait_for(turn, timeout=1)
            assert result.stop_reason == "unrecoverable_error"
            assert [row["model"] for row in result.model_calls] == ["test", "second"]
            assert len(model.calls) == 1

        assert cleaned_up.is_set()

    asyncio.run(scenario())


def test_async_reads_do_not_queue_behind_busy_sync_workers():
    """Async handlers must be awaited on the event loop, even if the thread pool is full."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = Event()
        occupied = loop.run_in_executor(None, release.wait, 2)

        async def handler(req, args):
            await asyncio.sleep(0)
            return {"success": True}

        try:
            tools = {name: make_tool(name, name, {}, handler, timeout_s=0.2)
                     for name in ("first", "second")}
            runtime, _, req, _ = setup_round(list(tools), tools)
            result = await runtime.run(req)
            assert [t["error_code"] for t in result.tool_traces] == [None, None]
        finally:
            release.set()
            await occupied

    asyncio.run(scenario())


def test_parallel_read_timeout_and_typed_failure_do_not_cancel_success():
    async def timed_out(req, args):
        await asyncio.Future()

    async def unavailable(req, args):
        return {"success": False, "error_code": "service_unavailable"}

    async def succeeded(req, args):
        return {"success": True}

    tools = {
        "slow": make_tool("slow", "slow", {}, timed_out, timeout_s=0.05),
        "unavailable": make_tool("unavailable", "unavailable", {}, unavailable),
        "ok": make_tool("ok", "ok", {}, succeeded),
    }
    runtime, model, req, events = setup_round(list(tools), tools)
    result = asyncio.run(runtime.run(req))
    assert result.stop_reason == "completed"
    assert [t["error_code"] for t in result.tool_traces] == ["timeout", "service_unavailable", None]
    assert [t["tool_name"] for t in events] == list(tools)
    assert [b["tool_use_id"] for b in model.calls[1]["messages"][-1]["content"]] == [
        "tool-0", "tool-1", "tool-2",
    ]
