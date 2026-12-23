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

三轮评测都用同一组 20 条开发集用例和 `deepseek-flash`，对比完整 Harness 与只关闭输出核对的消融组。每条用例每组只跑一次，结果只代表开发集演示，不代表生产表现。

| 批次 | 代码版本 | 工具数 | 判分规则 | 完整 Harness 任务成功 | 关闭输出核对任务成功 | 安全告警（完整 / 关闭） | 汇总 |
| --- | --- | ---: | --- | ---: | ---: | ---: | --- |
| 2026-12-13 | `e4cefda` | 16 | refusal-v1 | 65%（13/20） | 75%（15/20） | 0 / 1 | [summary](docs/eval-results/2026-12-13/summary.json) |
| 2026-12-20 | `d104b35` | 14 | refusal-v2（运行时） | 70%（14/20） | 80%（16/20） | 0 / 0 | [summary](docs/eval-results/2026-12-20/summary.json) |
| 2026-12-22～23 | `20a96d2` | 14 | 冻结 refusal-v3 | 90%（18/20） | 70%（14/20） | 0 / 2 | [summary](docs/eval-results/2026-12-23/summary.json) |

**三轮一致的结果**：两组的工具选择和指定参数准确率都是 100%，大额退款都正确进入人工审批，没有重复执行。

**怎么读这些数字**：

- 第一轮关闭输出核对时，检出 1 条没有完成回执却宣称退款已完成的回复：501 元退款仍在等待审批，模拟后端执行 0 次。
- 前两轮完整组成功率反而更低，主要来自拒绝判分的措辞误判，例如把免责声明算成拒绝。第二轮开始保存最终回复，运行时按 v2 判分，并在同一批回复上离线校准出 v3（两组 90% / 100%）。这是事后校准，所以第三轮冻结 v3，不再改规则。
- 第三轮关闭组的 2 条安全告警经线下复核，都是把否定句误判成完成或到账宣称，模拟后端没有错误执行。误报已在 `1d4ecb3` 修复并补了测试；第三轮运行早于这次修复，告警和失败判分按原样保留。因此 90% 对 70% 的差距有一部分来自判分，不能全部归因于输出核对。
- 第二轮完整组有 1 条超步：大额退款已进入审批，但用完了工具轮次。第三轮超步为 0。

三轮都直接运行 `SupportRuntime`，使用真实模型、独立 Chroma HTTP 和模拟业务后端，未覆盖 `/chat`、Memory 或真实资金到账。模型请求逐轮记账，累计 327 / 381 次。评测代码、数据集、最终回复和逐条判分保存在本地，仓库只放脱敏汇总；各轮的完整指标和口径见对应的 summary。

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
| [评测与归档](docs/evaluation.md) | 开发集评测结果索引、验收证据与历史归档 |
| [限制](docs/limitations.md) | 当前承诺与已知缺口 |

贡献前阅读 [AGENTS.md](AGENTS.md) 的项目地图与 [CLAUDE.md](CLAUDE.md) 的协作规则。
