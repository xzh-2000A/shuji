# 枢机架构说明（v0.6.3）

本文只说明**可运行的枢机架构**：它由哪些部分组成、数据如何流动、哪些不变量让运行结果可核查。不包含任何个人实例的身份、长期记忆或私有证据。

## 1. 设计目标

枢机把「智能体的行为」拆成可追溯的环节，并让每个环节都有可读写的持久记录：

1. **观察先于判断**：外部发生的事先作为观察登记，明确来源与主体。
2. **评价与注意可解释**：情绪评价、注意力得分与落选原因均落账本。
3. **决定有依据**：目标、期限、审议与反思修订都可回到来源记录。
4. **行动受约束且可对账**：先授权、再执行、再独立回读，不允许「请求发出即成功」。
5. **经验能写回**：反思把可复查的教训写入版本化记忆；旧版本仍可追溯。
6. **研究可复现**：预注册与数据切点在结果之前冻结；工作坊改动追加新版本，不覆盖历史。

## 2. 运行视图与数据流

```
浏览器（apps/web）
   │  HTTP / 只读 API
   ▼
Gateway（services/gateway）
   ├── 只读投影查询 ──► PostgreSQL 权威账本（TimescaleDB / pgvector）
   ├── 认知 API ─────► 认知内核（services/kernel）
   ├── 科研 / 工坊 API ► services/research / services/workshop
   └── 行动 API ─────► services/actions
                         │
                         ├─ 授权：OpenFGA（关系）+ OPA（条件）
                         ├─ 适配器：world / device / MCP / sandbox
                         ├─ 回执 + 独立回读 + 对账
                         └─ 结果写回账本

持久后台：
  Temporal（workflows/temporal）执行长流程、定时、等待与重试
  PostgreSQL outbox → Kafka（services/projections）向外部投影
  SeaweedFS S3 保存复现包、备份与快照
  认知内核基于账本记录做评价、注意、审议、反思与自传修订
```

## 3. 模块职责

| 目录 | 职责 |
| --- | --- |
| `apps/public-console/` | 新 UI：本地可运行架构台（Python 标准库 HTTP + 单页前端，观察→评价→决定→行动回读→反思演示，数据写本地 SQLite） |`n| `apps/web/` | Next.js 16 前端：此刻、自传、记忆、目标、决定、行动、世界、共同工坊、科研台、权利、运行总览等 13 个页面；只读展示账本投影，提供工坊编辑与科研检视入口 |
| `services/gateway/` | HTTP 网关：认证边界、只读投影 API、认知/行动/科研/工坊接口、可观测性 |
| `services/kernel/` | 认知内核：评价、注意、目标、决定、审议、反思、自传、连续性、内感受与运行时视图 |
| `services/ledger/` | 领域账本的 PostgreSQL 实现、迁移、outbox 与 Kafka 投影、对象备份、Temporal 接入 |
| `services/actions/` | 行动执行：授权策略调用、适配器（world/device/MCP/sandbox）、回执、独立回读、对账 |
| `services/research/` | 科研：问题、预注册、数据切点、运行、发现、复现包与对象存储 |
| `services/workshop/` | 共同工坊：版本化草稿、条件修改、两版真实结果对照、恢复为新版本 |
| `services/projections/`、`services/world/` | 投影与外部世界运行时接口 |
| `packages/huiji_contracts/` | 领域值对象与 JSON Schema：记忆、行动、目标、连续性、科研、世界等 |
| `workflows/temporal/` | 持久工作流：行动管道、连续性复盘、实验管道、目标定时器、自检 |
| `integrations/` | 模型路由（LiteLLM / 兼容 OpenAI 端点）、情感评价引擎、OPA 适配、科学计算（可选重型依赖） |
| `graph/langgraph/` | 认知循环、反思、检查点等 LangGraph 定义 |
| `src/huiji/` | 命令行入口与轻量本地运行时（`huiji doctor` / `chat` / `monitor`） |
| `scripts/` | 快速开始、公开检查、外部依赖获取、完整栈启动脚本 |
| `contracts/`、`policies/`、`infra/`、`deploy/`、`migrations/` | 数据契约说明、授权模型、基础设施与迁移位置 |

## 4. 关键不变量

1. **账本是唯一事实来源**：前端与报告都只读账本投影；请求参数或模型输出不会直接改写结果状态。
2. **追加而非覆盖**：记忆修订、自传版本、工坊草稿、预注册偏离与反思修订以新记录追加，旧记录仍可追溯。
3. **三分状态**：行动结果明确区分 `完成`（回执与独立回读匹配）、`失败`、`未知`；未知不冒充成功。
4. **预注册先于结果**：科研运行冻结条件、切点、seed 与显著性水平；探索性统计与因果结论分开表述。
5. **权限先于执行**：行动先经过策略判断，再交给受限适配器；不把模型直接当作权限主体。
6. **本地优先**：服务默认绑定本机回环地址；公开包不含任何真实个人数据或凭据，运行环境自行配置 `.env`。

## 5. 从代码到运行

- `pyproject.toml` 定义 Python 依赖与工作区（`uv.lock` 锁定版本；`integrations/model_litellm/vendor` 提供 Windows 本地轮子）。
- `apps/web/package-lock.json` 锁定前端依赖；`npm run build` 产出 13 个页面路由。
- 核心快速开始（`scripts/quickstart.ps1`）验证：Python 环境、CLI `--version`、`doctor`、Web 生产构建、工具与观察存储离线测试、公开检查。
- 完整本地栈（`scripts/fetch-deps.ps1` + `scripts/start-public.ps1`）需要 PostgreSQL、Ollama 与外部服务（Temporal、Kafka、SeaweedFS、OpenFGA、OPA 等），详见 `docs/INSTALL.md`。

## 6. 公开包范围

公开包只保留上述架构代码、通用脚本与文档；已移除：

- 任何个人实例的身份、长期记忆与对话；任何真实用户反馈与私有证据；
- 原始设计文档与阶段记录；
- `.local/` 运行数据、`.env` 与密钥、研究原始数据、内部插件目录。

因此公开包是**可运行的架构快照与起点**，不是任何私人实例的备份，也不构成完整产品终态或第三方认证。
