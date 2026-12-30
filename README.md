# 枢机架构（Huiji Architecture）

**一套可本地运行的认知体架构：把记忆、观察、评价、目标、决定、行动回读、反思、科研与共同工坊接到同一本账本上。**

[![Release](https://img.shields.io/badge/release-v0.6.3-0b6b5f?style=flat-square)](https://github.com/xzh-2000A/shuji/releases/tag/v0.6.3)
[![License](https://img.shields.io/badge/license-MIT-0b6b5f?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-0b6b5f?style=flat-square)](https://www.python.org/)
[![Next.js](https://img.shields.io/badge/Next.js-16-0b6b5f?style=flat-square)](https://nextjs.org/)

[下载发行包](https://github.com/xzh-2000A/shuji/releases/tag/v0.6.3) · [五分钟上手](docs/USAGE.md) · [架构说明](docs/ARCHITECTURE.md) · [安装指南](docs/INSTALL.md)

![枢机架构台 · 在真实浏览器中打开](docs/images/huiji-architecture-ui.png)

> 这里只发布**可运行的枢机架构与说明**。个人实例的身份、长期记忆、真实对话反馈、证据原件与私有运行数据不在公开仓库或发行包里（`apps/dsh/`、`g0/`–`g6/`、`docs/` 原始设计稿、`workspace/`、`.local/`、`.env` 均不随包发布）。

## 它是什么

枢机是一份本地优先的智能体运行架构。核心不是「一个模型」，而是模型周围的整套可核查装置：

```
观察 → 评价 → 记忆 → 目标与注意 → 审议 → 决定 → 授权行动 → 回执与独立回读 → 反思 → 写回下一轮
```

- **一本账本**：记忆、目标、决定、行动、结果与版本记录统一落在本地 PostgreSQL（TimescaleDB / pgvector），前端只读投影。
- **行动可对账**：每个行动先过授权策略；执行后留回执、独立回读与对账结论，结果分为完成、失败、未知。
- **能反思**：反思把经验写回可版本化的长期记忆，而不是只留在当前对话里。
- **可复查**：科研台冻结预注册与数据切点，区分回放、同参重算与换 seed 新运行，并生成离线可重跑的复现包。
- **可改动历史而不抹掉历史**：共同工坊的草稿条件可以修改、比较、恢复；每次变化追加新版本。

## 新 UI：浏览器里跑通一次从观察到反思的闭环

上图是在**真实浏览器**中打开 `scripts/start-ui.ps1` 启动的本地页面（Edge headless 1440×1100 实测）；写一条观察并跑完一轮后，同一本账本显示 3 条观察、1 轮闭环、1 次回执与回读匹配：

![枢机架构台 · 跑完一次闭环后](docs/images/huiji-architecture-cycle.png)

### 三步打开

1. 到 [Releases v0.6.3](https://github.com/xzh-2000A/shuji/releases/tag/v0.6.3) 下载 **huiji-architecture-0.6.3.zip**，解压到任意目录（路径不含空格）；进入解压出的 **`huiji-architecture-0.6.3`** 文件夹（压缩包内已直接是这一个文件夹，不再套 `staging/`）。
2. 在该文件夹的地址栏输入 `pwsh` 回车（或打开 PowerShell 7 后 `cd` 到此文件夹），运行：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-ui.ps1
```

3. 浏览器会自动打开 **http://127.0.0.1:8788/**；若没有自动弹出，请保持 PowerShell 窗口打开，手动把该地址复制到浏览器。脚本只监听本机回环地址，按 `Ctrl+C` 停止。

无需数据库、模型密钥或 npm；只需 Python 3.12（脚本会用 `.venv`，或用 uv 自动定位/下载 Python 3.12，或使用系统 python）。

### 在页面里怎么用（约 1 分钟）

1. 在 **运行闭环** 的文本框写一条观察，或点示例按钮「跑通检查」「遇到失败」「窗边阳光」。
2. 选观察类型（事实 / 经历 / 解释 / 技能）；想验证「未知」状态就勾选 **模拟回读未闭环（结果应为未知）**。
3. 点 **登记观察并跑一轮**：左侧五阶段依次点亮（观察登记 → 情绪评价 → 注意与决定 → 授权行动 + 回执/独立回读 → 反思写回）；右侧 **同一本账本** 新增该轮记录。
4. 右侧三个标签可切换查看：**记忆观察**、**行动回读**（完成 / 失败 / 未知）、**反思规则**；点 **清空演示记录** 可重置本地数据。
5. 点 **查看架构** 可展开架构五节点与设计原则；页脚写明了本页的边界。

### 它用的是什么链路，不是什么

这个新 UI 是**规则驱动的本地演示闭环**：复用 `src/huiji/observations.py` 的 `ObservationStore`（本机 SQLite 追加存储）+ Python 标准库 HTTP，数据写入 `.local/public-console/`。

- **它不调用大模型，不加载模型技能，不连接 PostgreSQL/Temporal/Kafka 等完整栈，不需要模型密钥**；评价、注意与决定按确定性规则计算，行动与独立回读为本地模拟。
- 它**不是**「真实模型 + 技能 + 持久工作流」的完整架构链路。要跑真实模型、配置技能与完整本地栈，请看 [docs/USAGE.md](docs/USAGE.md) 与 [docs/INSTALL.md](docs/INSTALL.md)。同包包含完整 13 页 Next.js 前端、后端源码、Temporal 工作流、契约、策略、提示词与测试。

## 完整构建快速开始

前置条件：Windows 10/11、PowerShell 7、[uv](https://docs.astral.sh/uv/)、[Node.js 22+](https://nodejs.org/)。

1. 从 [Releases](https://github.com/xzh-2000A/shuji/releases) 下载 **huiji-architecture-0.6.3.zip** 并解压（路径不含空格），进入 `huiji-architecture-0.6.3` 文件夹。
2. 在解压出的 `huiji-architecture-0.6.3` 目录运行：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\quickstart.ps1
```

快速开始会：创建 `.venv`（Python 3.12）、安装锁定依赖、构建 Next.js 前端、运行公开离线测试与 `scripts/public-check.ps1`。

3. 可选：配置模型端点。复制 `.env.example` 为 `.env` 并填写模型名、端点、密钥（或本机 Ollama）。
4. 只复查：`pwsh -NoProfile -File .\scripts\public-check.ps1`。
5. 完整本地栈（PostgreSQL、Temporal、Kafka、SeaweedFS、OpenFGA 等）按 [docs/INSTALL.md](docs/INSTALL.md) 准备后启动。

## 架构速览

```mermaid
flowchart LR
  UI["Next.js 中文界面<br/>十三页只读与操作面板"] --> GW["Gateway<br/>REST API / 只读投影"]
  GW --> PG[("PostgreSQL + TimescaleDB + pgvector<br/>权威账本")]
  GW --> T["Temporal<br/>持久流程与定时器"]
  GW --> S3[("SeaweedFS S3<br/>复现包 / 备份")]
  PG --> K["outbox → Kafka 投影"]
  KERNEL["认知内核<br/>评价 / 注意 / 审议 / 反思 / 自传"] <--> PG
  KERNEL --> T
  ACT["行动执行器<br/>授权 → 适配器 → 回执"] --> PG
  ACT --> RB["独立回读 → 对账<br/>完成 / 失败 / 未知"] --> PG
```

完整分层、服务职责、数据流、关键不变量与目录结构见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**。

## 仓库结构（发行包内）

```
huiji-architecture-0.6.3/
  apps/public-console/  新 UI：本地可运行架构台（Python 标准库 + 单页前端）
  apps/web/             Next.js 16 前端（13 个业务页面）
  services/             网关、认知内核、账本、行动、科研、共同工坊等
  packages/             领域契约与测试辅助
  workflows/temporal/   Temporal 持久工作流与活动
  integrations/         模型、情感评价引擎、策略、科学计算等适配器
  src/huiji/            命令行入口与运行时装配（doctor / chat / monitor）
  graph/langgraph/      认知循环与反思 LangGraph 定义
  contracts/ policies/  数据契约与授权策略
  prompts/              通用系统提示词
  infra/ deploy/        基础设施与部署说明
  migrations/           账本迁移说明
  scripts/              start-ui / quickstart / public-check / fetch-deps / start-public / runtime
  tests/                核心公开离线测试（工具与观察存储）
  docs/                 ARCHITECTURE.md / INSTALL.md / USAGE.md
  LICENSE               MIT
```

## 发行包与文档

- **当前版本**：`v0.6.3`（架构发行包）；只包含可公开的运行架构、通用说明与脚本。
- **背景与它是什么**：本 README 的「它是什么」「如何体现价值」与下方边界说明。
- **五分钟上手与用法**：[docs/USAGE.md](docs/USAGE.md)（新 UI 逐步骤操作 + 完整架构怎么用 + 常见问题）
- **架构说明**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **安装与完整栈**：[docs/INSTALL.md](docs/INSTALL.md)
- **包内文件**：`tools/` 脚本、契约与源码快照；无个人数据、无密钥、无私有证据、无设计原稿。

## 边界与如实说明

- 这是**架构公开版**：提供可构建、可测试、可继续开发的运行框架与脚本；不包含任何个人实例的记忆、对话历史、反馈或凭据。
- 完整本地栈依赖的外部服务需要按 [docs/INSTALL.md](docs/INSTALL.md) 获取与配置；`quickstart.ps1` 实测的是核心构建、离线测试与公开检查，不是完整栈的一键启动承诺。
- 模型输出、统计数据与自动评价不构成意识证明、科学因果结论或第三方认证。
- 当前以 Windows 10/11 + PowerShell 7 路径为主；其他平台需自行准备等效环境（未在公开路径实测）。

## 贡献与许可

- 欢迎在 [Issues](https://github.com/xzh-2000A/shuji/issues) 报告问题或讨论架构；提交前请先阅读 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与 [docs/INSTALL.md](docs/INSTALL.md)，并运行 `scripts/public-check.ps1`。
- 不要提交 `.env`、密钥、真实记忆、对话数据或他人隐私。
- [MIT License](LICENSE) © 2026 xzh-2000A

致谢开源社区：Next.js、FastAPI、PostgreSQL / TimescaleDB / pgvector、Apache Kafka、Temporal、SeaweedFS、OpenFGA、Open Policy Agent、Ollama、LangGraph、LiteLLM、uv 等。
