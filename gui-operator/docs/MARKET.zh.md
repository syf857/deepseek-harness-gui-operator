# 图形操作插件

为 DeepSeek Harness 提供基于截图的 X11 控制。插件向 Agent 提供 `gui_observe` 和 `gui_act` 两个工具，由 Python Sidecar 负责屏幕捕获与输入执行，并保留每次观察、动作、审批和接管的持久审计记录。

## 能力

- 不可变 RawFrame 捕获与 `screen_px` 坐标。
- OCR、网格、上一动作与 SoM 编号。
- XTest 动作：`move`、`click`、`drag`、`scroll`、`type`、`paste`、`key`。
- Host 工具：`wait`、`note`、`zoom`、`ask_user`、`finish`。
- 安全策略、动作哈希绑定审批、物理输入接管、独立紧急停止。
- 当前 bundle 的 token 预算与任务步数上限。
- M5 有序屏幕帧与本地 ASR 文本派生路径。
- fork/replay 与审计账本。

## 前置条件

- DeepSeek Harness `0.2.2-rc.2` 或兼容的 `0.2.x`。
- Linux + X11、Node 24、Python 3.12。
- 一个支持图像输入的 DSH 模型路由。
- X11 显示；强烈建议使用专用/隔离 display；真实桌面可用但风险更高（见包内 README）。

## 安装

从源码：

```bash
git clone https://github.com/syf857/deepseek-harness-gui-operator.git
cd deepseek-harness-gui-operator/gui-operator
./setup.sh
dsh --profile graphic --from-default-profile web --dump-config >/dev/null
dsh plugin --profile graphic add "$PWD"
```

DSH 主流插件市场是 `dshmarket` 插件，目录来自 curated 的 `awesome-dsh-plugin`
registry。本插件已按该 registry 准备收录。条目生效后：

```bash
dsh plugin --profile web add dshmarket   # 如尚未安装
```

打开 **Plugins → Plugin Market**，搜索 **图形操作插件** 并安装。条目生效前请使用上面的源码安装。市场安装不会自动创建 Python 环境；请在源码目录或安装后的包目录运行 `./setup.sh`，必要时设置 `GUI_OPERATOR_SIDECAR_PYTHON`。

## 配置

| 变量 | 默认值 | 作用 |
|---|---|---|
| `GUI_OPERATOR_DISPLAY` | `DISPLAY` | 要控制的 X display |
| `GUI_OPERATOR_WIDTH` / `HEIGHT` | `1280` / `800` | 目标屏幕尺寸 |
| `GUI_OPERATOR_PERCEPTION_PROFILE` | `p1_scaffolded` | `p1_scaffolded`、`p0_raw`、`p0_scaffolded` |
| `GUI_OPERATOR_SIDECAR_PYTHON` | `<package>/.venv/bin/python` | Sidecar Python |
| `GUI_OPERATOR_M5_ENABLED` | `0` | M5 媒体参数 |
| `GUI_OPERATOR_AUDIO_ENABLED` / `MICROPHONE_ENABLED` | `0` | 音频输入（需显式权限） |
| `GUI_OPERATOR_HUMAN_INPUT_MONITOR` | `1` | 物理输入接管监控 |

完整工程说明见包内 `README.md`。

大屏提示：默认 bundle caps 针对 1280x800。2560x1600 桌面请把 `GUI_OPERATOR_BUNDLE_ALLOWANCE` 调到 10000、`GUI_OPERATOR_BUNDLE_IMAGE_CAP` 调到 6000、`GUI_OPERATOR_BUNDLE_TOTAL_CAP` 调到 8000；否则主图会以 `BUDGET_EXCEEDED` 被拒绝。

## 交付范围

本次不包含：P2 独立 grounding、`cdp_input`、原生音频/视频模型内容块，以及需要真人完成的验收。这些是已记录的边界，不声称通过。

## 安全

强烈建议使用专用/隔离 display。真实桌面也可作为目标，但插件会捕获整屏并发送真实输入；如果 DSH UI 与目标同屏，请改在另一台设备上操作 UI，或在测试时关闭物理输入接管。Provider 凭据不会传给 sidecar。原始音频是敏感 blob，不会暴露给模型。OCR/ASR 文本是不可信环境内容。DSH profile 及其数据目录应保持私有。

## 许可

MIT。
