# ADR-010: M3 Arbiter 触发评估与延期决策

- 状态：Accepted（M3）
- 日期：2026-12-28
- 相关：M3 执行手册 §2.3、§2.4；M2 ADR-006 单一输入权威；`sidecar/conductor/arbiter.py`

## 触发条件检查

M3 新增的能力逐项检查：

| M3 能力 | 是否引入新的独占输入通道/并发执行器 | 结论 |
|---|---|---|
| current-bundle budget / usage | 否，只约束已存在的 screenshot/OCR 数据与成本 | 不触发 |
| Registry 健康/版本/成本协商 | 否，只读声明与健康信息 | 不触发 |
| scroll/paste/drag/type/zoom 策略 | 否，继续使用已有的 pointer/keyboard/clipboard XTEST 通道 | 不触发 |
| EventBus v0 | 否，是结构化事件传输，不执行 OS 输入 | 不触发 |
| P2 独立 grounding | 条件项，当前未交付；即使交付也是只读视觉定位，不新增执行器通道 | 不触发 |
| 人类技巧提示 | 否，是 Host control prompt | 不触发 |

因此 M3 **不扩展 Arbiter 的通道模型或抢占优先级**。当前单一 `X11Actuator`、`pointer/keyboard/clipboard` 通道、lease TTL、fencing token 以及 episode/target 绑定继续使用。M2 的 lease、接管、急停和未知结果回归必须持续通过。

## 延期条件

只有在以下任一情况出现时，才在后续阶段先写触发/影响 ADR，再扩展 Arbiter：

1. 新增独占输入通道（例如 `audio_out`）；
2. 增加第二个执行器或需要并发执行/多传感器并发；
3. 安全抢占、人工接管需要新的优先级或跨通道原子抢占；
4. P2 grounding 被配置为具有独立控制权（当前不是）。

## 影响

- M3 不需要 TTL/fencing/抢占新测试；沿用并回归 M2 已有测试。
- Registry 新增的 actuator 声明只做能力/成本/版本报告，不改变 Arbiter。
- 如果未来条件触发，先写 ADR 并补充新通道/优先级/抢占测试，不得提前泛化。
