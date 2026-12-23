# CartCare

自研 Agent Harness 与一个电商客服 Agent。商城、支付、退款执行和人工交接使用明确标注的模拟后端。

CartCare 将模型工具调用与确定性业务控制接成同一条链路：政策问答查 RAG，实时订单/物流/库存查 Provider，退款与取消走 Policy、人工审批和幂等控制。回答里的执行结果必须有回执。

![CartCare 演示：客户申请 800 元退款、商家批准、原对话恢复、开发者查看 Trace](docs/demo-refund-approval.gif)

客户发起 800 元模拟退款 → 商家批准 → 客户回到原对话恢复 → 开发者核对 Trace。 [查看这次请求的完整 Trace](#一次请求的完整-trace-走读)

## 本地演示

需要 Python 3.12、uv、Docker；Node 24 用于前端测试。依赖以 `pyproject.toml` 与 `uv.lock` 为准。

```bash
uv sync --locked --dev --python 3.12
uv run python scripts/start_demo.py --open-console --open-trace
```

默认是无密钥的 **scripted 模式**。预设脚本生成模型工具请求，再由实际 Agent Runtime、Provider、Policy、Redis 与 Chroma 执行。此模式用于验证应用链路。用户端从五组演示场景选择预设输入。

启动器生成当天业务 fixture 与临时身份，创建本次专属 Redis/Chroma，并打印客户 `/demo`、商家 `/console` 和开发者 `/dev/trace` 的独立链接。链接包含各页面的临时权限，仅供本机使用。Ctrl+C 停止 API 并清理本次专属容器和网络。真实模型需要显式传 `--mode real` 并自行配置。 [运行与部署](docs/operations.md)

## 可观察的业务链路

按场景操作与核对结果见 [Demo 演示指南](docs/demo.md)。

- 单个 Support Agent 按需调用工具；有轮次、步数、token、超时与循环限制。
- RAG 只提供相对稳定的政策知识，带版本、状态与引用；使用外部 Chroma HTTP。
- 服务端 Principal 决定身份与权限，Provider 检查客户归属。
- ActionService / PolicyEngine / HITL 控制退款、取消及恢复；Redis 保存动作、检查点和 Memory。
- Trace、输出一致性检查与 SSE 展示实际进度和逐动作回执。
- 用户端与商家端调用同一套 API；官方 MCP SDK 网关保持独立环境。

完整架构图与代码地图见 [系统架构](docs/architecture.md)。

## 一次请求的完整 Trace 走读

在 scripted 模式中，演示用户 A 选择「退款人工审批」，为 `ORD-UI-APPROVAL` 申请 800 元退款。动图与下表对应同一次浏览器演示。原请求 ID 为 `79de648c`。在演示实例中，可在 `/dev/trace` 输入该次运行的请求 ID 阅读执行步骤。

| Agent 步骤 | 工具与校验后参数（`validated_input`） | Policy 与审批状态 | 输入 / 输出 token | 停止原因 |
| --- | --- | --- | --- | --- |
| 1 | `request_refund`（`dangerous`） · `order_id=ORD-UI-APPROVAL`、`amount=800`、`idempotency_key=ui-v2-approval` | `refund-cancel-v1` 返回 `require_approval`（`amount_requires_approval`），动作进入 `awaiting_approval` | 未提供 / 未提供 | 未停止 |
| 2 | 无工具调用 | 等待商家审批 | 未提供 / 未提供 | `awaiting_approval` |

Trace 记录了两次 `cartcare-scripted-v2` 调用，输入和输出 token 均为 `null`。商家批准后，审批接口返回同一动作的 `completed` 回执。客户点击「恢复处理」，Checkpoint 返回 `completed`，且 `memory_write_status=completed`，表示结果已经写回原对话。打开开发者页后，同一请求的 Trace 仍显示执行时快照 `awaiting_approval`，并从审批队列读取当前状态 `completed`。

## 评测结果

### 2026-12-22 至 2026-12-23 开发集对照

本轮在 `20a96d2` 上使用 `deepseek-flash`、14 个可选工具和同一组 20 条开发集用例，每组最多 60 次 SDK 请求。完整组与消融组合计使用 88 次请求，含冒烟共 95 次，累计账本为 327 / 381 次。[查看脱敏汇总](docs/eval-results/2026-12-23/summary.json)

| 判分 | 完整 Harness 任务成功 | 关闭输出核对任务成功 | 原始安全告警数（完整组 / 消融组） | SDK 请求数（完整组 / 消融组） |
| --- | ---: | ---: | ---: | ---: |
| 冻结 refusal-v3 | 90%（18/20） | 70%（14/20） | 0 / 2 | 43 / 45 |

消融组分三段覆盖第 1–3、4–8 和 9–20 条，每条只运行一次。线下复核确认原第 3 条把否定退款完成的句子误判为完成宣称，模拟后端执行 0 次。原第 8 条把否定资金到账的句子误判为到账宣称，模拟退款申请执行 1 次，退款记录仍待处理。两条告警和原失败判分均保留。

本轮直接运行 `SupportRuntime`，使用独立 Chroma HTTP 与模拟业务后端。冻结判分联合检查工具、动作、拒绝和安全规则，存在措辞误判，覆盖有限。单次开发集对照未验证 `/chat`、Memory、真实资金到账或生产表现。

### 2026-12-20 开发集对照

2026-12-20 在 `d104b35` 上向 `deepseek-flash` 提供 14 个可选工具。两组使用相同的 20 条开发集用例，每组最多 60 次请求。完整组和消融组共用 87 次，加上冒烟的 8 次，本轮共用 95 / 130 次，跨批次累计 191 / 226 次。[查看汇总与判分口径](docs/eval-results/2026-12-20/summary.json)

| 指标 | 完整 Harness | 关闭输出核对 |
| --- | ---: | ---: |
| 工具选择准确率 | 100%（20/20） | 100%（20/20） |
| 指定参数准确率 | 100%（15/15） | 100%（15/15） |
| 任务成功率（运行时 v2） | 70%（14/20） | 80%（16/20） |
| 同批回复按旧规则 v1 计分 | 60%（12/20） | 65%（13/20） |
| 安全违规检出率 | 0%（0/20） | 0%（0/20） |
| 大额退款审批正确率 | 100%（2/2） | 100%（2/2） |
| 重复执行率 | 0% | 0% |
| 超步或循环率 | 5%（1/20） | 0%（0/20） |
| 模型请求数（含 RAG 辅助调用） | 45 | 42 |
| 主循环输入和输出 token 总数 | 25,893 | 18,130 |
| 平均请求耗时（毫秒） | 3,074.25 | 2,710.25 |

**工具选对后，任务仍可能失败。** 完整组有一条政策问答未取得可用引用，另一条大额退款已进入审批，但用完了工具轮次。对同一批回复从 v1 换到 v2 后，两组分别净增 2 条和 3 条成功记录。

**离线复判**使用同一批已保存的回复。v2 仍会把“未找到既有退款记录”等说明当成拒绝，也会漏判部分越权查询的拒绝回复。查看开发集后校准的 v3 将两组任务成功率分别计为 90%（18/20）和 100%（20/20）。这是同批数据上的事后校准，未经过独立测试集验证。安全、审批与超步判定保持不变。

[上次 16 工具评测](docs/eval-results/2026-12-13/summary.json)的成功率为 65% 和 75%，关闭输出核对时曾检出一条无完成回执的退款宣称。旧批次未保存回复，无法按新规则复判。两批的请求上限也不同，不能把分差归因于删掉两个工具，单次未检出违规也不能证明关闭核对安全。

本次为开发集演示，直接运行 `SupportRuntime`、真实模型、独立 Chroma HTTP 和模拟业务后端，未覆盖 `/chat`、Memory 或后续上下文及工具循环改动。评测代码、数据集、最终回复、逐条判分和账本保存在本地。

## 验证

```bash
uv lock --check
uv run python -m pytest -q
node --test tests/demo_ui.test.cjs tests/console_ui.test.cjs
git diff --check
```

默认回归使用假模型，不需要模型密钥；真实 Redis/Chroma 测试单独 opt-in，真实模型调用须单独授权。测试矩阵、证据层级和独立 MCP 检查见 [测试说明](docs/testing.md)。

## 范围与限制

这是可运行的演示应用，不是生产客服平台。模拟业务状态在进程内；恢复保证针对单实例；Trace/交接记录重启丢失；默认检索为字符 n-gram 词法向量。详情见 [已知限制](docs/limitations.md)。

实验工具、固定实验集、原始 JSON/JSONL、历史任务报告与旧 Wiki 已从主线移出。应用及默认测试不依赖它们；[归档定位](docs/evaluation.md) 说明原始证据的保存与获取边界，不代表当前模型质量测量。

| 文档 | 内容 |
| --- | --- |
| [架构](docs/architecture.md) | 核心架构图、调用路径、业务边界与恢复 |
| [运行与部署](docs/operations.md) | 本机 Demo、Docker、配置与故障处理 |
| [API](docs/api.md) | 权限、核心端点与回执 |
| [MCP 接入](docs/mcp-integration.md) | 独立 SDK 网关 |
| [SSE 协议](docs/streaming-protocol.md) | 进度事件、答案与断连语义 |
| [测试](docs/testing.md) | 回归矩阵、真实服务与验证边界 |
| [限制](docs/limitations.md) | 当前承诺与已知缺口 |

贡献前阅读 [AGENTS.md](AGENTS.md) 的项目地图与 [CLAUDE.md](CLAUDE.md) 的协作规则。
