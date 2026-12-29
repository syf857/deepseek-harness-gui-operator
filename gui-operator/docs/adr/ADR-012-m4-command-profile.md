# ADR-012: M4 命令式 profile 采用受限 target-command API 沙箱

- 状态：Accepted（M4）
- 日期：2026-12-28
- 相关：M4 执行手册 §1.1、§2.1、§3 T01、§4 G1

## 背景

M4 需要独立命令式 profile，但本机实验环境没有专用 VM/容器可提供完整命令沙箱；直接
挂载 DSH stock bash/fs 工具会把宿主机暴露给对照实验，违反 M4 的沙箱/范围要求。M4
不得把命令式结果当成图形能力的证据或把宿主访问当作“能力优势”。

## 决策

建立独立的 `command-dev` DSH profile，只安装 `target_command` 工具。该工具通过本地
Unix socket 调用同一个 closed-world M2 target fixture 的**受限 target-command API**：

- 允许命令是目标应用自身的封闭世界操作（state/click_target/click_file/fill/submit/
  scroll/drag/show_error/context/dialog_ok 等）；
- 不提供宿主 shell、文件系统、网络、CDP 或 oracle 访问；工具实现是固定命令动词，不是
  任意进程执行；
- `context` 命令走独立 DSH Approval（模拟审批 answerer 仅用于测试）；其它命令是目标
  应用本地可逆操作。命令 profile 的 DSH session/tool 调用是审计来源；
- command-dev 不加载 `@local/dsh-gui-operator`，不注册 GUI 工具；图形侧也不注册
  `target_command`。没有 `switch_mode`，切换只能新 session/新 profile。

## 影响与限制

- 这是一个**受限命令 API profile**，不是完整 bash/fs/web 命令 agent。ObservedGap 因此
  混合了 API 访问、工具语法和动作空间差异，**不是纯视觉鸿沟**；报告必须明确。
- 这个 profile 不会高估命令侧的通用宿主能力；相反它可能低估一般命令 agent。M4 报告
  只声称“本 profile 对 本 profile”。
- 完整 120 真实 VLM 配对与完整 real-VLM 消融按用户测试量/夜间安排延期；本次只运行
  预注册的缩减冻结切片。


## 2026-12-29 step-budget and full-run note

The command profile now applies a **14 model-step cap** (`M4_MAX_MODEL_STEPS`,
default 14) through `agent/pre-step`, matching the graphic task budget. This was
added after a command slice trial (`m2-frozen-001`) looped to 39–75 tool calls and
timed out without a cap. The reduced 8-task command results with no cap are retained
as historical evidence but are not used for the full real comparison. The full
real-VLM 120×3 command run is executed on isolated command targets with the cap and
is reported against the M2 real P1 graphic baseline; see `docs/gates/M4.md` and
`reports/M4/observed-gap-real-full-p1.*`.
