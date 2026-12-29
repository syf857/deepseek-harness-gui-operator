# ADR-008: M4 Handoff 延期与非触发条件

- 状态：Accepted（M4）
- 日期：2026-12-28
- 相关：M4 执行手册 §1.1、§2.5、§3 T04、§4 G3

## 决策

M4 **不实现 Handoff**，记录为明确延期。没有真实的跨 episode 状态交接或跨模态 handoff
需求触发；M4 的对照是同一新 session 的两个独立 profile（graphic / command），不是同一
episode 内的模式切换。把简单模式切换包装成 Handoff 被明确禁止。

## 触发条件（未来满足任一才排期）

1. 任务明确需要跨 episode 状态交接，且新 session 无法直接开始；
2. 跨模态 handoff 无法由新 session 直接开始；
3. M5 明确要求（真实视频/音频等新模态）。

## 未来若实现必须遵守

- 结束源 episode，新 session + 新 episode；不携带源模型历史。
- 只允许目标 profile 允许的快照状态；保存 `state_ref`、`purity_before/after`、来源/预算重算、
  `reason` 与人工事件。
- 可携带源 episode 结尾的受控当前 `raw_frame_ref`；不携带旧 `observation_id`、lease、
  `ActionIntent`、待执行计划或模型历史。目标必须基于该 RawFrame 重建 view/observation/
  provenance/purity 并重算预算；不兼容即拒绝。
- 人工接管恢复仍按 M2 只提供用户同意后的新采集帧，不能借 Handoff 绕过接管规则。
- 交接不携带密码、MFA、未授权 CDP/DOM 数据；人工帮助使目标 episode assisted。

## 影响

- M4 无 Handoff 运行证据；`reports/M4/handoff.json` 明确 `implemented=false` 与延期理由。
- M5 若需要跨 episode 交接，必须先评估本 ADR 的触发条件，不得临时绕过隔离。
