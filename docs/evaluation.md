# 评测结果、验收证据与历史归档

## 开发集评测结果

真实模型的开发集对照结果按日期放在 [`eval-results/`](eval-results/)，每轮一个脱敏的 `summary.json`：[2026-12-13](eval-results/2026-12-13/summary.json)、[2026-12-20](eval-results/2026-12-20/summary.json)、[2026-12-22～23](eval-results/2026-12-23/summary.json)。三轮对比和解读口径见 [README 评测结果](../README.md#评测结果)。新结果写新的日期目录，旧结果不改。

## 退款闭环与干净启动验收

验收基线为远端 `main` 提交 `384d8105e9799d0048674dda065033d24872df26`。维护者本机归档入口在仓库父目录的 `CartCare-archives/main-384d810-acceptance-20261202/run-01/index.html`。离线报告包含空 uv 缓存安装、三个工作区、角色权限、专属资源清理、退款用例矩阵、自动回归和桌面截图。公开仓库只索引证据，归档请向维护者索取。

该批次使用 Windows、脚本 SDK、真实 Redis/Chroma 和模拟商城。批准与拒绝的 Provider 执行次数和原会话写回次数记录在案例矩阵中。真实模型 API 和应用生产镜像构建单独验收。此离线报告与客户端源码 `demo/static/index.html` 分别维护。

## 历史实验归档

离线实验工具、固定实验集、原始 JSON/JSONL、成功/失败/中断结果、任务报告、面试材料、旧 Wiki 和历史变更日志已从公共主线移出。应用及默认测试不依赖这些文件。当前验证方法见 [测试说明](testing.md)。

归档标识为 `c886c89-mainline-cleanup/phase3`，基线提交 `f147d96ed7cf35f79803cedcb9d935a23103e525`。维护者本机存放在仓库父目录的 `CartCare-archives/c886c89-mainline-cleanup/phase3/`；尚未发布公共下载地址。需要原始研究材料时向维护者索取，不能把本机路径当成公开可下载证据。

- `source-f147d96-raw.zip`：完整原始已跟踪工作副本，内部维持原相对路径；包括原 `docs/evaluation.md` 的指标/口径完整摘要。
- `snapshot.sha256`、`snapshot-manifest.json`：ZIP 与逐文件的原始字节 SHA256。
- `migration-manifest.json`：迁移映射；历史 `evaluation/`、`docs/reports/`、旧 Wiki 和其他材料按原路径查找。
- `supplemental-vectors.zip`、`supplemental-manifest.json`：历史 H2-5 离线向量输入。
- `RESTORE.md`：独立目录恢复、字节校验、依赖与复现边界。

归档不保证外部模型/服务仍可获得，也不代表已重新复现旧实验。复现须恢复独立版本和依赖，在隔离状态中运行；真实模型另需授权与预算，新结果写新目录，禁止覆盖旧证据。不同版本的测试与 import 路径不要混用。

## 历史任务计划归档

原 `CARTCARE_PLAN.md` 与旧版 SSE 协议文档存于维护者本机的 `CartCare-archives/main-docs-20261203/source-before-doc-cleanup.zip`，同目录记录来源提交与 SHA-256。归档时 H7-1、H7-2 均为 `verify`，仍待用户验收。当前 SSE 契约见 [流式协议](streaming-protocol.md)。
