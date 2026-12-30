# 枢机架构安装指南（v0.6.3）

## 0. 一条命令打开新 UI（推荐先做这个）

> 解压后请先进入 huiji-architecture-0.6.3 文件夹，再运行下面的命令；start-ui.ps1 会保持在该窗口运行。

解压后直接运行（不需要数据库、模型密钥、npm）：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-ui.ps1
```

脚本会用 .venv、或 uv 自动定位的 Python 3.12（或系统 python）启动 apps/public-console/server.py，并在浏览器打开 http://127.0.0.1:8788/ 。在页面写一条观察即可跑完「观察 → 评价 → 决定 → 行动/独立回读 → 反思」，数据保存在本机 .local/public-console/。这是公开演示 UI（规则驱动、不调用大模型）；下面是完整构建与完整本地栈。

## 1. 环境要求

- Windows 10/11（公开路径实测平台）、PowerShell 7
- [uv](https://docs.astral.sh/uv/)（自动获取/使用 Python 3.12）
- [Node.js 22+](https://nodejs.org/) 与 npm（仅前端构建需要）

## 2. 核心快速开始（约 2–3 分钟）

解压发行包后，在目录中运行：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\quickstart.ps1
```

脚本执行五步：

1. 检查 `uv`，创建 `.venv`（Python 3.12）；
2. `uv sync --frozen --extra dev` 安装锁定依赖；
3. 在 `apps/web` 执行 `npm ci` 与 `npm run build`；
4. 运行核心离线测试（工具注册/召回与观察存储，共 10 项）；
5. `scripts/public-check.ps1` 只读核对环境与产物，必须 0 项 FAIL。

可选开关：`-SkipWeb`（只跑后端）、`-SkipTests`。

只复查、不重装：

```powershell
pwsh -NoProfile -File .\scripts\public-check.ps1
```

## 3. 配置模型（可选）

```powershell
Copy-Item .env.example .env
```

按 `.env.example` 注释填写兼容 OpenAI 的模型端点、模型名和 API Key；使用本机 Ollama 时把端点指向本地服务即可。`.env` 只留在本机，不要提交到版本库。

## 4. 启动前端与 CLI

- CLI：`.\.venv\Scripts\huiji.exe --version`、`.\.venv\Scripts\huiji.exe doctor`、`.\.venv\Scripts\huiji.exe monitor`，配置模型后可用 `chat --message "..."`。
- 前端：`cd apps\web; npm run start`（默认 `http://127.0.0.1:8786`）。仅启动前端时，依赖完整账本数据的卡片会显示读取中或空状态；要看到真实运行数据请启动完整本地栈。

## 5. 完整本地栈（进阶，可选）

完整架构包含以下外部组件（安装脚本会给出官方来源与获取方式）：

| 组件 | 用途 |
| --- | --- |
| PostgreSQL（TimescaleDB + pgvector） | 权威账本、时间序列与向量存储 |
| Ollama 或兼容 OpenAI 的模型端点 | 认知循环与反思使用的模型 |
| Temporal | 持久工作流、定时器与长流程 |
| Apache Kafka（+ Debezium） | 账本 outbox 的事件投影 |
| SeaweedFS | 复现包、备份与对象存储 |
| OpenFGA + OPA | 关系授权与条件策略 |
| Prometheus / Grafana / Loki / Tempo / OTel | 可观测性（可选） |

1. 下载运行时依赖：

```powershell
pwsh -NoProfile -File .\scripts\fetch-deps.ps1
# 只检查不下载：
pwsh -NoProfile -File .\scripts\fetch-deps.ps1 -Check
```

2. 按个人环境准备 PostgreSQL 与 Ollama（脚本不代为安装这两项系统服务），复制并填写 `.env`。
3. 启动完整栈：

```powershell
pwsh -NoProfile -File .\scripts\start-public.ps1
```

该脚本调用 `scripts/runtime.py start` 装配已登记的本地服务。请只在本机回环地址使用，不要把调试端口暴露到公网。

> 如实说明：发行包的核心快速开始（依赖安装、CLI、前端构建、10 项离线测试、公开检查）已实测通过；完整本地栈依赖的外部服务需按上表与脚本准备，未在发行包内做"零配置一键启动"验证。其余平台未实测。

## 6. 常见问题

- **`uv` / `pwsh` / `node` 找不到**：安装对应工具并重新打开终端。
- **`uv sync` 报轮子缺失**：确认使用发行包，内含 `integrations/model_litellm/vendor/litellm-1.115.0-cp310-abi3-win_amd64.whl`。
- **页面一直读取中**：只跑了 `quickstart.ps1` 时不会启动完整栈中的网关、账本与外部服务；按第 5 节启动，并确认网关与前端端口可达。
- **数据在哪里**：账本与对象存储由你在第 5 节配置的本地服务持有；公开包不包含任何预置数据。
- **停止完整栈**：`.\.venv\Scripts\python.exe scripts\runtime.py stop`（只停止本脚本登记并校验标记的进程）。
- **许可证**：MIT，见 [LICENSE](../LICENSE)。
