# ADR-013: M4 cdp_input 图形后端未交付

- 状态：Accepted（M4）
- 日期：2026-12-28
- 相关：M4 执行手册 §2.1、§3 T06、§4 G2

## 决策

不交付 `P1/scaffolded+cdp_input` 图形执行后端对照。当前 M4 参考目标是无浏览器的 Tk
closed-world fixture，不存在可用的 CDP viewport/focus/坐标几何后端；引入命令式 CDP
冒充图形输入加速被明确禁止。因此登记为缺口，不静默跳过，也不把 command profile 的
CDP 能力计入图形侧。

## 未来触发

当存在真实浏览器/受控 CDP 后端时，另起独立 session/profile，仍只从截图/坐标观察，
不向模型提供 DOM 语义；使用独立 `action_fidelity` 标签与 `P1/scaffolded+cdp_input`
几何/焦点/动作落点验证，不能混入 `os_hid` 基线。


## 2026-12-29 availability check

`reports/M4/cdp-availability.json` records the current target as the Tk closed-world
fixture with no CDP viewport. Only Firefox is installed (no Chromium/Chrome/Playwright
CDP input target). The command profile is not counted as CDP graphical input. The ADR
remains open until an independent browser target/profile with no DOM semantics is
provided.
