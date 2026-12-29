# ADR-011: M3 current-bundle budget、usage 与 EventBus v0 合同

- 状态：Accepted（M3）
- 日期：2026-12-28
- 相关：M3 执行手册 §2.2、§2.5、G1/G3

## 预算所有权

- Host/Agent Loop 拥有最终 prompt、历史消息、工具 schema、历史图像和输出预留。
- Host 通过 `budget.grant` 只下发 **当前 ObservationBundle** 的 allowance、route、图像/OCR/grounding caps，以及 `occupied_history_tokens`（由 DSH TokenMeter 测量）。
- sidecar 的 `budget.py` 只原子预留当前 bundle；不允许因为看到全局 context window 而占用历史额度。
- 主视图必需。主视图放不下时返回 `BUDGET_EXCEEDED`，Host 不调用 `observe.get`，零观测、零输入。
- 可选 OCR 在预算不足时被丢弃：实现中 FrameHub 不运行 OCR、bundle 标为 actual P0、`SENSOR_UNAVAILABLE` 与 dropped 账本记录，不伪造 P1。
- 预留绑定 episode；失租、接管、attach、关闭、恢复取消未用预留。Provider usage 由 Host `usage.record` 回传；缺失记 null。当前 bundle 估算与整次调用 usage 不可直接相减，`budget.json` 明确分账与不确定项。

## 图片 token 估算

- Host 优先使用 DSH `llm.imageRequestPricing` 对上一张实际 route 图像附件估值（`dsh-imageRequestPricing/history-ref`）。
- 第一次观察没有历史附件，显式使用 area fallback（`fallback-area/1`）；该不确定项保留在审计与报告。
- 不把统一固定 token 数伪装成精确计费；未返回 usage 时保留 null/估算。

## EventBus v0

- 结构化信封，不是语义分类器。每 session 单调 sequence，causation/correlation/source/priority。
- `OS_METADATA` 在严格 graphic 来源过滤中拒绝。
- 安全/人工事件（priority safety/human 或 source SAFETY/HUMAN）受保护：不合并、不丢弃；有界队列放不下时暂停 session 并阻断后续 observe/action，而不是丢失安全事件。
- 低优先级背压有 dropped 计数；至少一次投递，consumer 游标幂等 ack；不承诺 UI exactly-once。
- Host `event-tap` 只转发类型化的 usage/control 事实，不生成自由文本环境结论。

## P2 条件项

当前没有独立 grounding route、模型版本和成本验证，因此 Registry negotiation 明确报告 `p2_grounding.delivered=false`，P1-vs-P2 主消融登记为 M3 变更缺口，不用开发集或 simulated-policy 结果伪造 P2 结论。


## 2026-12-29 route check

P2 remains not delivered. The local route check (`reports/M3/p2-route-check.json`)
records that the only image-capable DSH route is the main `deepseek-flash` route;
`deepseek-v4-pro` is text-only and cannot ground from the same RawFrame. There is
therefore no independent image-capable grounding route/model/cost to validate.
No same-model different-prompt call is counted as P2.
