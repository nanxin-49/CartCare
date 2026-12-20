# 架构与模块职责

## 请求与执行

```mermaid
flowchart TB
    subgraph Entry["桌面界面与外部接入"]
        Customer["客户 /demo"]
        Merchant["商家 /console"]
        Developer["开发者 /dev/trace"]
        Gateway["独立 MCP SDK 网关"]
    end
    API["FastAPI · AuthAdapter · 服务端 Principal"]
    Customer -->|聊天、查询进展、恢复| API
    Merchant -->|队列、批准、拒绝| API
    Developer -->|Trace 查询| API
    Gateway -->|受限 HTTP 工具桥| API

    subgraph Runtime["单客服 Agent 与 Harness"]
        Memory["MemoryManager<br/>读取上下文，写回已完成轮次"]
        Agent["SupportRuntime · SingleSupportAgent<br/>确定性门控、工具循环与运行预算"]
        Model["模型适配层<br/>Anthropic 兼容 API 或 Demo 脚本 SDK"]
        Tools["Tool Contract<br/>参数校验、风险等级、超时与错误"]
        Output["输出检查<br/>核对动作回执、处理引用"]
        Reply["客户响应 · JSON 或 SSE"]
        Memory --> Agent
        Agent <-->|请求和响应| Model
        Agent <-->|工具请求和结果| Tools
        Agent --> Output --> Reply
        Output -.-> Memory
    end
    API -->|聊天| Memory
    API -->|MCP 工具调用| Tools
    API -->|授权的审批操作| Actions
    API -->|原客户恢复| Checkpoint
    API -->|管理员查询| Trace

    subgraph Business["查询、审批与执行"]
        RAG["RAG<br/>FAQ、政策与引用"]
        Provider["业务 Provider<br/>订单、物流、库存、退款与归属"]
        Actions["ActionService · PolicyEngine<br/>资格、金额、权限、幂等与人工审批"]
        Executor["ActionExecutor<br/>执行退款或取消，返回执行回执"]
        Checkpoint["Checkpoint 恢复<br/>核对审批状态并写回原会话"]
        Handoff["HandoffService<br/>进程内模拟交接"]
        Store["进程内模拟商城<br/>查询与写操作共享状态"]
        Actions -->|核对实时业务事实| Provider
        Actions -->|策略放行或审批后执行| Executor
        Provider -->|读取| Store
        Executor -->|更新| Store
        Checkpoint -->|恢复或核对回执| Actions
    end
    Tools --> RAG
    Tools --> Provider
    Tools --> Actions
    Tools --> Handoff
    Agent -.-> Handoff
    Checkpoint -->|幂等写回| Memory

    subgraph Data["存储与观测"]
        Redis[("Redis<br/>工作记忆、摘要、动作与检查点")]
        Chroma[("Chroma HTTP<br/>知识和长期记忆使用各自集合")]
        Trace["Trace · Request ID<br/>步骤、工具、Policy、用量与延迟<br/>进程内有界缓存"]
    end
    Memory <-->|会话与摘要| Redis
    Memory <-->|长期记忆| Chroma
    RAG -->|知识检索| Chroma
    Actions <-->|动作和执行回执| Redis
    Checkpoint <-->|检查点和恢复回执| Redis
    Agent -.-> Trace
```

生产入口不经过独立意图分类、specialist dispatch、Composer 或多 Agent 调度。默认最多 3 轮 Tool Calling，并执行步数/token/重复调用/单步超时约束。`core/harness.py` 的生产构造拒绝关闭护栏；组件开关只用于隔离测试。

### 一轮工具调用如何执行

1. `BaseAgent` 将可用的背景、结构化实体和角色契约合并为一条带 `<context>`、`<entities>`、`<role_contract>` 标签的消息，转义各段中的标签字符。当前用户问题单独发送，超出预算时也保留原文。`context_rounds` 记录每轮估算、是否压缩和压缩后是否仍超预算。
2. 模型返回工具列表后，按原顺序检查重复和步数。默认在本次请求最近 6 次调用中，工具名与排序后的参数相同的第 3 次调用会被拦截，停止原因为 `loop_detected`。窗口跨模型轮次，新的请求重新计数。
3. 同轮工具全部为已注册的 `READ` 时，只并发执行首个被拦截调用之前的工具。只要出现写操作、危险动作或未知工具，整轮就按顺序逐项执行。每个工具继续使用原有输入校验、超时和重试规则。
4. 并发读取各自记录辅助模型调用，再按模型给出的顺序归入请求记录。`tool_result`、Trace 和 SSE 也保持该顺序。批次发生致命错误或请求被取消时，运行时取消并等待剩余异步任务。已经进入工作线程的同步读取可能自行运行到结束。

## 模块地图

| 位置 | 职责 |
| --- | --- |
| `api/main.py` | 唯一 FastAPI app、lifespan 装配；聊天和 SSE 共用 `_handle_chat` |
| `agents/support_agent.py` | 单客服 Agent、确定性门控、结果契约 |
| `agents/agent_orchestrator.py` | 保留 BaseAgent 工具循环及共享请求/响应类型；文件名为兼容路径 |
| `agents/tools.py`、`core/tool_contract.py` | 工具注册、严格 schema、风险、typed errors、重试与审计 |
| `core/context_budget.py`、`core/harness.py` | 上下文估算/压缩与运行预算 |
| `core/auth.py` | Principal、AuthAdapter；默认拒绝，Demo 只允许回环环境 |
| `providers/`、`providers/fixtures/` | 归属校验后的实时事实；fixture 驱动的模拟商城 |
| `policies/engine.py` | 退款/取消资格、金额上限、时间窗口与活跃退款规则 |
| `actions/` | 动作状态机、幂等、审批、唯一执行边界、Redis 存储 |
| `core/checkpoint.py`、`core/checkpoint_resume.py` | 审批检查点、恢复、回执幂等与未知执行结果处理 |
| `core/handoff.py` | Principal/Policy/幂等校验后的进程内模拟交接记录 |
| `mcp/` | 自研 RAG：外部 Chroma HTTP、版本发布、检索/重排/fallback 与引用 |
| `mcp/knowledge_assets/` | 正式知识种子与批准元数据；字节哈希检查必须保留 |
| `memory/` | Redis 原始轮次/摘要、Chroma 长期记录与确定性偏好抽取 |
| `core/output_consistency.py`、`core/content_guard.py` | 成功宣称与回执比对、指令注入与回声检查 |
| `core/step_trace.py`、`core/model_observation.py` | 安全步骤摘要、usage、延迟与错误观测 |
| `core/stream_events.py`、`monitor/` | SSE 进度与运行监控；单 Agent 路由指标 N/A |
| `demo/static/app/` | `core.js` 提供共享 API 和 SSE 解析。三个工作区分别用 `customer.js`、`console.js`、`trace.js` |
| `scripts/`、`demo/*.py` | 本机启动、临时身份和两套仍在使用的演示 fixture/预检入口 |
| `skills/` | 解释和参数收集指导，不替代事实、Policy 或审批 |
| `tests/support/`、`tests/fixtures/` | 主线独立假模型、隔离业务状态与最小契约输入 |
| `mcp_server/` | 官方 MCP SDK 独立项目，通过窄 HTTP 桥复用现有工具 |
| `config/` | nginx 与 Prometheus 配置 |

## 不可改变的业务边界

身份只来自服务端 Principal。请求体 `user_id`、`X-User-Id` 或客户端 role 不能创建身份。

RAG 只用于 FAQ、政策和稳定商品说明；订单、库存、物流、退款状态及客户归属必须查 Provider。检索 `usable` 只表示来源/版本/评分/生命周期合格，不等于逐句事实核验。

LLM 负责理解、澄清、选择工具、收集参数和回复；退款/取消资格、金额限制、权限、状态转换、幂等与审批由确定性代码执行。动作路径是：Agent → Tool Contract → Principal / Policy → 必要时 HITL → Executor → ActionResult。不能凭模型文本宣称动作成功。

只读且幂等的工具才允许自动重试；读工具超时后也不自动重试，避免仍在执行的 worker 重叠。所有写动作必须保留归属与幂等检查。

## 持久化与恢复

- Redis 保存 PendingAction、审批检查点和恢复回执；读写模拟 backend 共享同一份 state 与锁。
- 审批后从检查点继续，回执以 `wm:once:` marker 最多写一次；重复批准不能重复执行。
- 执行已派发但没有回执时进入 `execution_unknown`，不自动重放。
- 锁是进程内锁，当前承诺单实例；模拟商城数据在内存中，重启从 fixture 重建。
- Trace 与 handoff 是进程内记录；不把它们描述为持久化工单系统。

## 可观测与接口

Trace 记录 request_id、工具、校验参数、结果摘要、检索引用、Policy、审批状态、每步 usage/延迟与停止原因。不保存隐藏推理、prompt 或原始 Memory。

SSE 实时推送执行进度；完整答案在输出一致性、回声检查和引用处理后只发一次。断连不取消业务执行。详见 [SSE](streaming-protocol.md) 与 [API](api.md)。

官方 `mcp` SDK 与自研 `mcp/` 顶层名冲突，必须保持 [网关独立环境](mcp-integration.md)。`POST /eval/run` 已退役；实验代码、报告与原始结果属于 [独立归档](evaluation.md)，不在应用装配或默认测试中。
