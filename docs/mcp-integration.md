# 标准 MCP 接入（H6-1）

CartCare 通过官方 MCP Python SDK 把现有工具暴露给外部 MCP 客户端（Claude Desktop / Cursor 等）。**注意**：仓库里的 `mcp/` 是自研的知识库与工具管理层，**不是**标准 MCP；标准接入在 `mcp_server/`。

## 结构

```text
外部 MCP 客户端
  ⇅ stdio (MCP 协议)
mcp_server/            独立 uv 项目（官方 SDK 只装在这里，主 venv 依赖不变）
  cartcare_mcp/server.py  9 个工具，描述里标注风险等级
  cartcare_mcp/bridge.py  HTTP → 下面这个端点
  ⇅ HTTP (Bearer)
POST /internal/tool-call  admin-only 窄桥接：白名单工具 + 服务端 Principal
  ⇅ 同一条执行路径
core/tool_contract → PolicyEngine → ActionService（写动作暂停在审批） → ActionResult
```

为什么不在主 venv 里直接 import 官方 SDK：SDK 的顶层包名也叫 `mcp`，会与仓库里的 `mcp/` 冲突；而且它会把 starlette 从 0.41 升到 1.x（H5-1 已冻结候选版本）。独立项目避免了这两个风险。

## 暴露的工具

| 工具 | 风险 | 说明 |
| --- | --- | --- |
| `get_order` / `get_shipment` / `get_product` / `check_inventory` / `get_refund_status` | read | 只返回当前身份有权访问的记录 |
| `search_knowledge_base` | read | 带 citation、`retrieval_status` 与 `injection_flags` |
| `request_refund` / `request_cancel_order` | dangerous | 走 Policy 与审批，返回回执（completed / awaiting_approval / rejected / failed） |
| `request_handoff` | dangerous | 创建模拟交接记录，理由码受限 |

未开放：账单核验类 helper（`compare_amounts` 等）与内部探针；桥接用白名单拒绝（`403 tool_not_exposed`）。

## 安全模型

- 身份只来自服务端 `Principal`（MCP 网关的 Bearer 凭据由服务端配置），请求体**不能**指定 `customer_id`（schema `extra="forbid"`）。
- 桥接要求 `admin` 角色 + 客户身份；没有客户身份的纯 admin/reviewer 凭据被拒绝。
- 写工具与 Agent 路径共用 `execute_tool` 与 `ActionService`：网关自身没有任何 Policy、归属或审批逻辑，被攻破也只能拿到 Policy 决策。
- 审批仍由独立 reviewer 通过既有 `POST /actions/{id}/approve` 完成；MCP 客户端不能自批。

## 运行

1. 启动应用（Redis/Chroma 就绪），并提供两个 Demo 凭据：MCP 网关（`customer` + `admin`，绑定一个 `customer_id`）与 reviewer。

```bash
# 一次性的演示凭据，写在服务端环境里，不提交
export CARTCARE_AUTH_MODE=demo APP_ENV=development API_HOST=127.0.0.1
export CARTCARE_DEMO_CREDENTIALS='{"<32+字符令牌>":{"subject_id":"mcp:gateway-demo","customer_id":"customer-1","roles":["customer","admin"]}, "<另一个令牌>":{"subject_id":"demo-reviewer","customer_id":null,"roles":["reviewer"],"review_customers":["customer-1"]}}'
uv run python -m uvicorn api.main:app --host 127.0.0.1 --port 8010
```

2. 网关只需要两个环境变量：

```bash
cd mcp_server
uv sync
export CARTCARE_API_BASE=http://127.0.0.1:8010
export CARTCARE_MCP_TOKEN=<MCP 网关令牌>
uv run python -m cartcare_mcp.server     # stdio，由客户端拉起
```

### Claude Desktop（`claude_desktop_config.json`）

```json
{
  "mcpServers": {
    "cartcare": {
      "command": "C:\\path\\to\\mcp_server\\.venv\\Scripts\\python.exe",
      "args": ["-m", "cartcare_mcp.server"],
      "env": {
        "CARTCARE_API_BASE": "http://127.0.0.1:8010",
        "CARTCARE_MCP_TOKEN": "<MCP 网关令牌>"
      }
    }
  }
}
```

### Cursor（`~/.cursor/mcp.json`）

```json
{
  "mcpServers": {
    "cartcare": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\mcp_server", "run", "python", "-m", "cartcare_mcp.server"],
      "env": { "CARTCARE_API_BASE": "http://127.0.0.1:8010", "CARTCARE_MCP_TOKEN": "<MCP 网关令牌>" }
    }
  }
}
```

> 凭据只放在客户端配置或服务端环境里，不要写进仓库；本仓库的演示令牌是一次性的。

## 验证

在网关独立目录运行 `uv sync --locked --python 3.12`；先按 [测试说明](testing.md) 验证导入和工具表。该检查不连接 API、不执行动作。

隔离 API 启动并配置网关 customer+admin 及 reviewer 凭据后，可运行：

```bash
uv run python -m cartcare_mcp.smoke --read-order <本人订单号> --other-order <他人订单号> --approval-order <需审批订单号> --out ../data/mcp-smoke.json
```

先在隔离模拟 fixture 中准备确实存在的本人订单、他人订单，以及在窗口内需要 800 元审批的订单；他人订单不能用不存在的 ID 替代。工具不再硬编码历史 H2-3 订单号。

smoke 使用官方 SDK stdio 客户端，经 HTTP 检查工具表、订单归属、退款暂停审批与审批后执行；会改变模拟业务 state，只应针对隔离实例。生成的新结果不覆盖 [历史归档](evaluation.md)，也不等于真实 Claude Desktop/Cursor 人工验收。

## 限制

- 只做了 stdio 传输；没有 HTTP/SSE 传输与多租户凭据管理。
- 网关是单进程单身份：一个网关配置绑定一个客户；多客户需要每客户一份凭据或引入租户切换（会改变身份模型，未做）。
- 桥接端点 `POST /internal/tool-call` 复用 Demo Auth；生产需要替换 AuthAdapter、限流与审计。
- 未在真实 Claude Desktop / Cursor 里人工点验（本机未安装/未授权改配置）；用 SDK 客户端 + 上述配置片段代替。
- 工具清单对 MCP 客户端是可见的（协议要求），这不是泄露。
