<p align="center"><img src="assets/icon.png" width="96" alt="GUI operator icon"></p>

# DeepSeek Harness 图形操作插件（M5）

[English](README.md) | 中文

`dsh-plugin-gui-operator 0.1.0-m5` — 让 DeepSeek Harness 在**隔离的 X11 屏幕**上观察、点击、输入、拖拽、滚动，并在安全策略、审批、接管和预算约束下完成任务。

- 适配：DeepSeek Harness `0.2.2-rc.2`
- 平台：Linux + X11（默认执行器为 XTest；物理输入监控为 XInput2）
- 模型：需要一个支持图像输入的 DSH 路由（当前验证为 `deepseek-official/deepseek-flash`）
- 默认感知档：`p1_scaffolded`（原图 + OCR + 网格/上一动作/SoM 编号）

> 本 README 是面向使用者的入口。工程实现、门禁与复现细节见
> [gui-operator/README.md](gui-operator/README.md)；本次延后项见第 5 节。

## 1. 已交付能力

| 阶段 | 能力 |
|---|---|
| M0 | 屏幕捕获、XTest 鼠标/键盘动作、RPC 控制面、紧急停止 |
| M1 | 不可变 RawFrame、OCR（`screen_px`）、P0/P1 感知档、网格/动作标记/SoM、zoom、来源与纯度校验 |
| M2 | `gui_observe`/`gui_act`、动作策略 R1/R2/R3、审批绑定、真人接管、重放、审计、持久账本 |
| M3 | 当前 bundle 预算（图片/OCR/grounding）、tips 版本、历史压缩投影、EventBus v0、Registry、真实 VLM 消融 |
| M4 | 受限 target-command 对照、完整 real-VLM 120 配对、命令侧 step cap |
| M5 | 多帧屏幕序列、音频/麦克风 + 本地 ASR（文本派生）、动画/音画 E2E、fork/replay |
| Host | DSH 工具面、实际 provider 曝光记录、跨会话请求防护、Full access 对齐 |

Host 只暴露两个面向 Agent 的工具：

- `gui_observe`：捕获当前屏幕；M5 启用后可附带多帧画面和 ASR 文本。
- `gui_act`：执行 `move` / `click` / `drag` / `scroll` / `type` / `paste` / `key`；Host 还提供 `wait` / `note` / `zoom` / `ask_user` / `finish`。

## 2. 安装

前置条件：Node 24、Python 3.12、X11、可用的图像模型路由，以及一个**独立的 X11 显示**。

### 从源码（当前推荐）

```bash
git clone https://github.com/syf857/deepseek-harness-gui-operator.git
cd deepseek-harness-gui-operator/gui-operator
./setup.sh
```

`setup.sh` 会创建 `gui-operator/.venv`，安装 `sidecar/requirements-m5-dev.txt`，安装 npm 依赖并构建 `dist/`。
默认 sidecar 解释器为 `gui-operator/.venv/bin/python`；也可以用 `GUI_OPERATOR_SIDECAR_PYTHON` 指向其他 Python 环境。

手动安装等价于：

```bash
cd gui-operator
python3 -m venv .venv
.venv/bin/pip install -r sidecar/requirements-m5-dev.txt
npm install
npm run build
```

### 注册到 DSH profile

```bash
# 先创建一个基于 Web 的独立 profile（不会影响现有 3080 实例）
dsh --profile graphic --from-default-profile web --dump-config >/dev/null
dsh plugin --profile graphic add "$PWD"
```

启动隔离实例（示例用 Xephyr `:99`；真实桌面 `:1` 也可作为目标，但请先阅读“真实桌面测试”）：

```bash
DISPLAY=:1 Xephyr :99 -screen 1280x800 -ac -nolisten tcp -noreset -br &
GUI_OPERATOR_DISPLAY=:99 dsh --profile graphic --port 3099 --no-open
```

然后在 `http://127.0.0.1:3099` 使用 Graphic operator preset。默认工作目录会被限制在 profile 的 workspace 内。

### 从 DSH 插件市场（dshmarket）安装

DSH 主流插件市场是 `dshmarket` 插件，其目录来自 curated 的
[`awesome-dsh-plugin`](https://github.com/awesome-dsh-plugin/awesome-dsh-plugin)
registry。本插件已按该 registry 准备收录；条目生效后：

```bash
dsh plugin --profile web add dshmarket        # 如尚未安装市场插件
```

打开 **Plugins → Plugin Market**，搜索 **图形操作插件** 并安装。
其他 profile 也可以用 `dsh plugin --profile <profile> add dshmarket` 安装市场。
在收录生效前请使用上面的源码安装。市场安装只提供 Host 插件；Python Sidecar
环境不会自动创建，请在源码或安装后的包目录运行 `./setup.sh`，必要时设置
`GUI_OPERATOR_SIDECAR_PYTHON`。

## 3. 使用

1. 在目标 X 显示上打开要操作的桌面/应用。
2. 选择一个使用 Graphic operator preset 的新会话。
3. Agent 会先通过 `gui_observe` 获取带有来源信息的屏幕和 OCR/SoM 数据，再通过 `gui_act` 执行动作。
4. 高风险动作会触发 DSH 审批；真人点击/按键/移动鼠标时，Sidecar 的 XInput2 物理输入监控会把目标切到 `HUMAN_ACTIVE`，Agent 输入被阻止，直到显式恢复。
5. 需要中止时使用独立紧急停止入口（不经过 Agent 工具链）。

常用环境变量：

| 变量 | 作用 |
|---|---|
| `GUI_OPERATOR_DISPLAY` | Sidecar 捕获的 X display，必须与 `DISPLAY` 一致 |
| `GUI_OPERATOR_WIDTH` / `HEIGHT` | 目标屏幕像素尺寸 |
| `GUI_OPERATOR_PERCEPTION_PROFILE` | `p1_scaffolded`（默认）、`p0_raw`、`p0_scaffolded` |
| `GUI_OPERATOR_SIDECAR_PYTHON` | Sidecar Python 解释器路径 |
| `GUI_OPERATOR_BUNDLE_ALLOWANCE` | 当前观察 bundle 的 token 预算（默认 6000） |
| `GUI_OPERATOR_BUNDLE_IMAGE_CAP` | 主图 token 上限（大屏需要调高；默认 2000） |
| `GUI_OPERATOR_BUNDLE_TOTAL_CAP` | bundle 总上限（大屏需要调高；默认 3000） |
| `GUI_OPERATOR_M5_ENABLED` | 开启 M5 多模态工具参数 |
| `GUI_OPERATOR_AUDIO_ENABLED` / `MICROPHONE_ENABLED` | 音视频输入开关（默认关闭；需单独权限） |
| `GUI_OPERATOR_ASR_ENGINE` / `ASR_MODEL` | ASR 后端与模型（如 `faster-whisper` / `base.en`） |
| `GUI_OPERATOR_HUMAN_INPUT_MONITOR` | 物理 X11 输入接管监控 |

更完整的变量与配置说明见 [gui-operator/README.md](gui-operator/README.md)。

### 真实桌面测试

插件可以指向真实 X11 display，但风险更高：会捕获整屏并向该 display 发送真实鼠标/键盘事件。运行前：

- 关闭敏感窗口和通知；屏幕上的所有内容都可能进入图像模型或 OCR/ASR 文本。
- 使用 `GUI_OPERATOR_DISPLAY=:1`，并把 `GUI_OPERATOR_WIDTH/HEIGHT` 设置为实际分辨率（例如 `2560/1600`）。
- 默认预算针对 1280x800。2560x1600 的主图估算约 5462 tokens，默认 image/total cap（2000/3000）会直接触发 `BUDGET_EXCEEDED`。真实 2560x1600 桌面至少设置：

  ```bash
  GUI_OPERATOR_BUNDLE_ALLOWANCE=10000
  GUI_OPERATOR_BUNDLE_IMAGE_CAP=6000
  GUI_OPERATOR_BUNDLE_TOTAL_CAP=8000
  ```

  这正是 M3 p1_resolution 记录过的预算限制；请根据模型上下文窗口调整，如果 provider 图片定价返回更多 token，再继续调高。
- 物理输入监控会捕获该 display 上的鼠标键盘输入。如果 DSH Web UI 也在同一个 display 上，输入或点击 UI 会被视为真人输入并切到 `HUMAN_ACTIVE`。真实桌面测试请二选一：
  - 在另一台设备上打开 DSH UI（例如 `ssh -L 3099:127.0.0.1:3099 user@host`，在另一台设备打开 `http://127.0.0.1:3099`），保留物理输入监控；或
  - 同屏测试时启动 `GUI_OPERATOR_HUMAN_INPUT_MONITOR=0`，接受物理输入接管被关闭。
- Agent 可以点击目标 display 上可见的 DSH UI 或终端；不要把你在意的控制界面留在被测 display 上。
- 独立紧急停止（不经过 Agent 工具链）：

```bash
python3 scripts/m2_emergency_stop.py --data-dir /path/to/gui-operator/.state
```

无人值守仍强烈建议使用专用 X11 display。

## 4. 测试

```bash
cd gui-operator
npm test                                              # Host 45 tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest tests/sidecar -q   # Sidecar 68 tests
```

安全边界：

- 优先使用专用/隔离 X11 display；真实桌面是支持但风险更高的方式，见“真实桌面测试”。
- 原始音频是敏感 blob，不应进入普通报告；模型只看到 ASR 文本（不可信环境数据）。
- 物理输入监测为 XInput2 非 XTest 路径；XTEST 自动化与真实物理输入是两条路径。

## 5. 最终交付范围（重要）

本次交付以**可真实使用的 M0–M5 工程能力 + 已完成的自动验证**为准。以下项目**未包含在本交付中**，已按手册登记为条件缺口，留待真实使用反馈后再迭代，不作为默认档，也不声称通过：

| 延后项 | 当前原因 |
|---|---|
| M3 P2 独立 grounding | 已做本地 Florence-2 加载与 `<OD>` 冒烟（可运行），但未接入 sidecar、未注册独立路由/成本、未做 P1-vs-P2 预注册对比；为避免无限扩张，本次不启用 |
| M4 `P1/scaffolded+cdp_input` | 当前参考目标是无浏览器 Tk fixture，无可用 CDP 目标；需要独立浏览器目标再立项 |
| M5 原生音频/视频内容块 | DSH 当前模型内容面只接受 text/image；交付路径是 ASR 文本 + 有序屏幕图像 |
| 人类参考基线、真人审批/接管、物理输入人工验收 | 必须由真人在场完成；本次不包含 |

**自动证据范围**：M3 完整 120×3（7 组）、M4 完整 real-VLM 120 配对、M5 确定性测试与真实 ASR/E2E/fork。完整原始失败记录保留在内部开发工作区；公开仓库提供门禁摘要与测试，不伪造通过，不把基础设施失败计为能力结果。

详细门禁：[M0](gui-operator/docs/gates/M0.md)、[M1](gui-operator/docs/gates/M1.md)、[M2](gui-operator/docs/gates/M2.md)、[M3](gui-operator/docs/gates/M3.md)、[M4](gui-operator/docs/gates/M4.md)、[M5](gui-operator/docs/gates/M5.md)。

## 6. 仓库结构

- `gui-operator/`：插件本体（Host `dist/`、Sidecar、schema、测试、脚本、门禁文档、locale/icon）
- `assets/`：插件市场卡片图标
- `README.md` / `README.zh-CN.md`：英文 / 中文使用说明
- `LICENSE`、`.gitignore`：许可与忽略规则
- `scripts/`：仓库维护脚本（owner 元数据）
- 公开仓库不提交体积巨大的 `raw/`、`state/`、`blobs/` 证据；完整开发证据保留在内部工作区

## 7. 许可与来源

MIT License，见 [LICENSE](LICENSE)。使用的第三方模型/组件仅通过各自 Python/npm 依赖安装；不包含模型权重。历史验收证据中的旧包名 `@local/dsh-gui-operator` 指发布前的内部名称。
