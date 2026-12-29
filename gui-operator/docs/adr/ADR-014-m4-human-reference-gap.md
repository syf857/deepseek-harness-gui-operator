# ADR-014: M4 人类参考基线未完成

- 状态：Accepted（M4）
- 日期：2026-12-28
- 相关：M4 执行手册 §2.3、§3 T05、§4 G2

## 决策

M4 的 3–5 人人类参考基线**没有完成**。没有把模拟策略、图形策略或命令 API 脚本冒充
人类参考，也没有把人类参考当作成功率上界。该缺口在 `reports/M4/` 与 M4 gate 中登记。

已完成的替代证据只有：同一冻结切片上的模拟策略对照与 ObservedGap。它能验证配对
runner/oracle/统计口径，但不能替代 3–5 人协议。

## 未来

在同一批任务、同一目标快照上记录人类成功/步骤/耗时，仅作参考；资源不足时保留缺口，
不删除要求后声称协议完成，不与自主 pass@1 混合。


## 2026-12-29 status

The 3–5 person human reference remains not completed. The consolidated protocol and
data-recording checklist are in the root `HUMAN-ONLY-TASKS.md` (section 1). The gap
remains open until real participant records exist; no simulated or agent result is
substituted.
