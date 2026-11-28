# Better Mini SWE Agent

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge)](LICENSE.md)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/Platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey?style=for-the-badge)](#一键安装)

基于 [`SWE-agent/mini-swe-agent`](https://github.com/SWE-agent/mini-swe-agent) 深度增强的交互式终端 AI 软件工程智能体：保留极简可控内核，提供类 Claude Code 的全屏 Textual TUI、多工具协同、跨平台一键安装，以及可视化/终端级多模型供应商热切换。

---

## 核心特性

- **类 Claude Code 风格 TUI（默认入口 `mini`）**：
  - 3A 等距排版与用户 / 助手胶囊层级，支持思考过程与正文双路流式输出、实时上下文用量显示
  - 可折叠思考卡片（`ThinkingCard`）与工具状态卡片（`ToolCallCard`，专属图标 + 耗时/行数统计）
  - 执行中支持即时打断（`Esc` / 忙碌时 `Ctrl+C` / `/stop`）或直接发消息插话转向；支持 `Alt+V` / `Ctrl+V` 粘贴剪贴板图片、直接拖入图片路径、`/paste`、`/image <路径>`、`/compact`、`/new`、`/models`
  - 向上浏览时自动锁定滚动并显示「回到底部」提示按钮；模型后台懒加载，秒开界面
- **9 大内置互补工具**：
  - Shell 执行：macOS / Linux 使用 `bash`，Windows 独立使用 `powershell`（均支持 `cwd` 参数；工具输出保留 UTF-8 中文不转义）
  - 本地文件与搜索：`list_dir`、`grep_files`、`read_file`（支持文本按行读取及本地图片视觉识别）、`edit_file`、`write_file`（纯 Python 原生支持中文路径与空格路径）
  - DeepSeek 原生工具三件套：`web_search`、`web_fetch`、`ocr_file`
- **多供应商与 Magpie 自动发现（`~/.better-mini-swe-agent/settings.json`）**：
  - 自动只读发现本机 Magpie 配置（`~/.config/magpie` / `%APPDATA%\magpie` / `$MAGPIE_CONFIG_DIR`），支持本地网关与 `magpie:<id>` 直连（不复制明文 API Key），未单独配置时可零配置直接调用
  - 内置 11 个开箱即用预设：`deepseek`、`openai`、`anthropic`、`gemini`、`openrouter`、`kimi`、`zhipu`、`minimax`、`magpie`、`cc-switch`、`ollama`
  - 支持任意自定义 OpenAI / Anthropic / Gemini / OpenRouter / LiteLLM 协议中转站与私有端点
  - 支持 CLI（`mini-extra provider` / `mini-extra tools`）与 TUI 内 `/provider`（含模型快速选择）、`/models`、`/model`、`/tools` 实时热切换
- **全平台兼容与隔离**：macOS / Linux 使用 `bash` 与 POSIX 提示词；Windows 独立使用 `powershell`（`-EncodedCommand` UTF-16LE Base64 + UTF-8）与 Windows 专属 PowerShell 系统提示词。

---

## 一键安装

### macOS / Linux

```bash
curl -fsSL https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.sh | bash
```

### Windows（PowerShell）

```powershell
irm https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.ps1 | iex
```

### 使用 `uv` 直接安装

```bash
uv tool install git+https://github.com/fangshuituilaji/better-mini-swe-agent.git
```

### 从源码开发安装

```bash
git clone https://github.com/fangshuituilaji/better-mini-swe-agent.git
cd better-mini-swe-agent
uv sync --extra dev
```

安装完成后，运行 `mini --version` 验证安装结果（应输出 `better-mini-swe-agent 2.4.6`）。

---

## 快速上手

### 1. 配置模型供应商

在终端里查看预设与本地网关，或直接添加自定义供应商：

```bash
mini-extra provider list                # 查看所有预设、Magpie 自动发现项与当前激活项
mini-extra provider magpie              # 查看本机 Magpie 配置、网关状态与可用模型
mini-extra provider use deepseek        # 启用内置预设
mini-extra provider use magpie          # 接入 Magpie 本地网关（自动识别端口与模型）
mini-extra provider add                 # 交互式添加自定义供应商 / 中转站
mini-extra provider path                # 打印 settings.json 路径
```

### 2. 启动智能体

```bash
mini                                    # 默认进入新版 Chat TUI（默认开启思考，effort=high）
mini --provider magpie                  # 指定供应商启动
mini --effort max                       # 指定思考强度：off / low / medium / high / max
mini -c mini.yaml                       # 如需旧版经典 CLI，可显式指定 mini.yaml
```

### 3. TUI 常用快捷键与斜杠命令

| 命令 / 按键 | 说明 |
| --- | --- |
| `/provider` 或 `/p` | 打开供应商管理弹窗（选择预设、接入 Magpie、快速选择模型、自定义/删除） |
| `/models` | 查看当前供应商（含 Magpie）可用模型列表与上下文窗口 |
| `/model <名称>` | 快速热切换当前供应商的模型 |
| `/effort [档位]` | 查看或切换思考强度（`off` / `low` / `medium` / `high` / `max`，默认 `high`） |
| `/tools` | 打开工具 API 配置弹窗（配置 DeepSeek Search / Fetch / OCR 密钥与地址） |
| `/compact` / `/new` | 手动压缩上下文历史 / 开启新会话 |
| `/stop` 或 `Esc` | 忙碌时立即中断当前模型或命令执行；执行中直接发消息可插话转向 |
| `Alt+V` / `Ctrl+V` / 拖入图片 | 从系统剪贴板粘贴截图（Windows Terminal 推荐 `Alt+V`），或直接拖入/粘贴图片路径附加到当前消息 |
| `/paste` / `/image <路径>` | 读取剪贴板图片或手动附加本地图片（`/clearimg` 清空待发图片） |
| `/y` / `/c` | 切换 `yolo`（自动执行）/ `confirm`（执行前确认）模式 |
| `/h` | 查看帮助提示 |
| `/exit` 或 `Ctrl+D` | 退出应用（`Ctrl+C` 在忙碌时优先中断执行，空闲时退出） |
| `Enter` / `Shift+Enter` | 发送消息 / 插入换行 |

---

## 外部管理器原生适配（Magpie / CC Switch）

本仓库采用统一稳定的 `~/.better-mini-swe-agent/settings.json`（Windows 为 `%USERPROFILE%\.better-mini-swe-agent\settings.json`）作为配置契约，并保留外部工具写入的元数据字段：

- 规范说明：[integrations/SCHEMA.md](integrations/SCHEMA.md)
- Magpie (`yetone/magpie`) Go 适配器：[integrations/magpie/README.md](integrations/magpie/README.md)
- CC Switch (`farion1231/cc-switch`) 适配清单：[integrations/cc-switch/README.md](integrations/cc-switch/README.md)

---

## 致谢与引用

本项目基于普林斯顿与斯坦福团队开源的 [`SWE-agent/mini-swe-agent`](https://github.com/SWE-agent/mini-swe-agent) 构建，保留原始 MIT 许可与上游架构精髓。如果本项目或底层的 SWE-agent 对你的研究有帮助，欢迎引用原论文：

```bibtex
@inproceedings{yang2024sweagent,
  title={{SWE}-agent: Agent-Computer Interfaces Enable Automated Software Engineering},
  author={John Yang and Carlos E Jimenez and Alexander Wettig and Kilian Lieret and Shunyu Yao and Karthik R Narasimhan and Ofir Press},
  booktitle={The Thirty-eighth Annual Conference on Neural Information Processing Systems},
  year={2024},
  url={https://arxiv.org/abs/2405.15793}
}
```
