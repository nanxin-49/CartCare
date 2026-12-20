# 测试与贡献验证

## 默认回归

```bash
uv sync --locked --dev --python 3.12
uv lock --check
uv run --no-sync python -m pytest -q
node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs
git diff --check
```

Python 固定 3.12；Node 固定 24，无 npm 依赖和构建步骤。pytest 从 `tests/` 收集，缓存为 `.pytest_cache/`；uv 使用自身默认缓存。默认测试使用假模型和隔离状态，不需要模型密钥。不要在开发机器的真实凭据环境中无隔离地运行工具或导入带 dotenv 的入口。

| 链路 | 主要回归文件 |
| --- | --- |
| Agent / Tool Contract / 预算 / 错误反馈 | `test_agent_orchestrator.py`、`test_tool_contract.py`、`test_h3_1_loop_control.py`、`test_h3_2_structured_errors.py`、`test_h3_3_context_budget.py` |
| 同轮只读并发、混合风险串行、结果顺序、辅助调用与取消 | `test_read_tool_concurrency.py` |
| RAG / 发布 / 种子防篡改 | `test_rag_contract.py`、`test_knowledge_version_consistency.py`、`test_default_knowledge_publication.py` |
| Memory / 并发 / 写回 | `test_memory_boundary.py`、`test_h4_3_memory_races.py`、`test_action_memory_consistency.py` |
| 身份 / Provider / Policy / HITL | `test_auth_boundary.py`、`test_provider_safety.py`、`test_policy_engine.py`、`test_action_service.py` |
| 幂等 / 检查点 / 恢复 | `test_h4_1_checkpoints.py`、`test_h4_2_crash_recovery.py`、`test_refund_read_write_consistency.py` |
| 输出一致性 / 注入 / 范围 | `test_h3_4_output_consistency.py`、`test_h6_2_adversarial.py`、`test_h6_2_content_guard.py` |
| API / 启动 / SSE / Trace / 队列 | `test_evaluation_runtime_isolation.py`、`test_h6_4_chat_stream.py`、`test_h6_4_trace_view.py`、`test_h7_1_listing.py` |
| 两端 UI / 启动器 | `demo_ui.test.cjs`、`console_ui.test.cjs`、`test_demo_ui.py`、`test_start_demo_launcher.py`、`test_demo_launcher_injection.py`、`test_scripted_demo.py` |
| MCP 核心接口 / 独立表面 | `test_h6_1_mcp_bridge.py`、`test_h6_1_mcp_surface.py` |
| 无实验依赖 | `test_mainline_independence.py` |

所有 Python 文件在 `tests/` 下；辅助模型/状态位于 `tests/support/`，必要输入位于 `tests/fixtures/`。任务号命名仅作兼容，不要求恢复历史实验目录。

## 可重复的本机业务演示

`uv run python scripts/start_demo.py --open-console --open-trace` 默认使用 scripted SDK、实际 Redis/Chroma 与主线业务实现。默认启动不需要 `.env` 或模型密钥。审批场景可在商家端审核后回客户原对话恢复。 [运行说明](operations.md)

`test_scripted_demo.py` 验证脚本与 fixture 匹配、业务门控和服务所有权清理。Node 测试覆盖场景过滤、身份与会话隔离、草稿恢复、SSE 和错误反馈、业务卡片与 Checkpoint 恢复、商家审批和拒绝，以及开发者 Trace 的状态对照和授权。scripted 政策场景使用正式政策文本构造固定检索查询，用于检查检索和引用链路。

真实模型须显式 `--mode real`。桌面验收覆盖 1280×800 和 1440×900 的客户、商家与开发者工作区。CI 运行 Python 和 Node 回归。浏览器联调使用单独启动的隔离实例，验证审批、拒绝、恢复以及 Trace 管理员权限。

退款核心验收使用脚本 SDK、真实 Redis/Chroma 和模拟商城。核对小额直接退款、大额批准与拒绝、同幂等键提交、重复审核与恢复、身份与审核范围、进程中断。批准后同一动作只执行一次，Checkpoint 结果只写回原会话一次。拒绝后执行次数为零，拒绝原因在查看和恢复时一致。已派发但回执未知的动作应进入明确失败状态，避免自动重放。真实 API 验收独立授权、计量和报告。

## 真实服务（opt-in）

只在隔离 Redis/Chroma 服务上运行；不要使用已有业务环境或执行清库。设置指向隔离服务的 `REDIS_URL`、`CHROMA_HOST`、`CHROMA_PORT` 后：

```bash
CARTCARE_TEST_LIVE_ACTIONS=1 uv run python -m pytest -q tests/test_h4_1_live_persistence.py tests/test_h4_2_live_crash.py
CARTCARE_TEST_LIVE_MEMORY=1 uv run python -m pytest -q tests/test_memory_live_services.py
CARTCARE_RUN_CHROMA_HTTP_TEST=1 uv run python -m pytest -q tests/test_rag_http_integration.py
```

PowerShell 用 `$env:CARTCARE_TEST_LIVE_ACTIONS='1'` 设置对应开关；测试后删除该进程环境变量。测试会使用唯一 ID/前缀，并清理自身记录，但应仍使用独立实例。没有开启 live 开关的 skip 不等于真实服务验证通过。

## 独立 MCP 环境

```bash
cd mcp_server
uv sync --locked --python 3.12
uv run --no-sync python -c "import asyncio; from cartcare_mcp.server import mcp; assert len(asyncio.run(mcp.list_tools())) == 9"
```

上述只检查官方 SDK 导入与工具表，不调用 API、不执行动作。真实 MCP SDK stdio + HTTP 验证须先启动隔离应用，按 [接入说明](mcp-integration.md) 运行 smoke；它会执行模拟审批动作。

## 证据与提交

CI 覆盖默认 Python 回归、两端 Node UI 和独立网关导入/工具表。真实服务、Docker 构建、真实浏览器与真实模型不由这些结果自动代表。修改 CI 后先在分支 PR 或 workflow_dispatch 验证，再合入 main。

贡献保持单 Agent、服务端 Principal、Provider 事实、Policy/HITL、幂等和恢复边界；先复现缺陷再最小修复，跑相应回归。不要降低断言/阈值或改正式资产哈希来取得通过。参考 [CLAUDE.md](../CLAUDE.md) 的安全、范围与 Git 规则。

真实模型评测必须单独授权、预算与账本；假模型不衡量模型质量。历史工具、数据与结果见 [归档定位](evaluation.md)，不属于当前测试依赖。
