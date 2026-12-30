# 枢机使用说明（v0.6.3）

这份说明回答两件事：**下载后怎么一步步跑起来、看到东西**，以及 **两条链路的区别和正确用法**：
- 路线 A：一条命令打开 **新 UI（枢机架构台）**，1 分钟体验规则驱动的「观察 → 评价 → 决定 → 行动/回读 → 反思」闭环；
- 路线 B：跑 **完整架构**（Next.js 13 页 + 后端源码 + 完整本地栈），配置模型端点后使用真实模型/技能链路。

> 先说明边界：**新 UI 是规则驱动的本地演示闭环**（复用 `ObservationStore` + Python 标准库 HTTP，不调用大模型、不加载模型技能、不连接 PostgreSQL/Temporal/Kafka/外部服务）。它**不是**完整模型/技能链路。完整架构的源码与说明都在包里，但完整本地栈需要 PostgreSQL、Ollama（或兼容 OpenAI 端点）及 Temporal/Kafka 等外部服务，公开包没有对完整栈做「零配置一键启动」验证。下面把两条路线分开写清楚。

---

## 一、路线 A：新 UI（推荐第一次先看这个）

### A1. 前置条件

- Windows 10/11（公开路径优先支持）
- PowerShell 7（`pwsh`）
- Python 3.12：脚本会优先使用 `.venv\Scripts\python.exe`；没有就尝试用 `uv` 定位/下载 Python 3.12；再没有就尝试系统 `python`。

### A2. 三步打开

1. 到 Releases 下载 `huiji-architecture-0.6.3.zip`，解压到任意目录（路径不含空格）。解压后**直接得到一个 `huiji-architecture-0.6.3` 文件夹**（压缩包内不再套 `staging/`）。
2. 进入 `huiji-architecture-0.6.3` 文件夹：在资源管理器地址栏输入 `pwsh` 回车，打开 PowerShell 7（或自己打开 PowerShell 后 `cd` 到此文件夹）。
3. 运行：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-ui.ps1
```

- 默认监听 **http://127.0.0.1:8788/** 并尝试自动打开默认浏览器；**请保持这个 PowerShell 窗口打开**（关掉窗口或按 `Ctrl+C` 服务就停了）。
- 如果浏览器没有自动弹出，**手动把 `http://127.0.0.1:8788/` 复制到浏览器地址栏**即可。
- 想换端口：`pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-ui.ps1 -Port 8799`（请把地址中的 8788 换成 8799）。
- 成功时终端会显示：
  `枢机架构台 · 本地可运行 UI: http://127.0.0.1:8788/`

### A3. 页面里怎么用（约 1 分钟）

页面截图见仓库 README 与 `docs/images/huiji-architecture-ui.png`（打开后）与 `huiji-architecture-cycle.png`（跑完一轮后）。

1. 左侧「运行闭环」文本框写一条观察，例如 `今天把接口检查跑通了，回读结果一致。`；也可点示例按钮「跑通检查」「遇到失败」「窗边阳光」。
2. 选择观察类型：**事实 / 经历 / 解释 / 技能**。
3. 想看「未知」怎么显示：勾选 **模拟回读未闭环（结果应为未知）**，系统会把回执与独立回读标记为未闭环，而不是冒充完成。
4. 点 **登记观察并跑一轮**：
   - 左侧五阶段依次点亮：① 观察登记 → ② 情绪评价 → ③ 注意与决定 → ④ 授权行动 + 回执/独立回读 → ⑤ 反思写回；
   - 右侧「同一本账本」出现新记录：**记忆观察**、**行动回读**、**反思规则** 三个标签可切换查看；
   - 顶部四个计数更新：已登记观察（本机）、已运行完整闭环、回执与回读匹配（完成）、未闭环（如实记未知/失败）。
5. 点 **清空演示记录** 只清空 `.local/public-console/` 下的演示数据；点 **查看架构** 查看架构五节点与设计原则。

### A4. 新 UI 究竟用了什么、没用上什么

- 用了：`src/huiji/observations.py` 的 `ObservationStore`（本机 SQLite 追加存储）；`apps/public-console/static/index.html` 单页界面；`apps/public-console/server.py` 的 HTTP API（`/api/health`、`/api/state`、`/api/cycle`、`/api/reset`）。
- 没用：大模型、模型技能（`deepseek-v41-flash-1214-usage` 等技能文件不参与本页面运行）、PostgreSQL 账本、Temporal 工作流、Kafka 投影、SeaweedFS、OpenFGA/OPA、外部网络。
- 评价、注意与决定由规则计算；行动写入与独立回读是本地模拟；所有数据只存本机 `.local/public-console/*.sqlite`。页脚、README 与本说明都如实标注 **规则驱动演示**，不冒充完整模型链路。

---

## 二、路线 B：完整架构（真实模型 + 技能 + 持久工作流链路）

完整架构包含：`apps/web`（13 个中文页面：此刻、自传、记忆、目标、决定、行动、世界、工坊、科研、权利、运行总览等）、`services/`（gateway、kernel、ledger、actions、research、workshop）、`workflows/temporal`、`graph/langgraph`（认知循环与反思）、`prompts/`、`contracts/`、`policies/`、`integrations/`、`src/huiji`（CLI：`doctor / chat / monitor`）。

### B1. 核心快速开始（约 2–3 分钟，实测通过）

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\quickstart.ps1
```

会创建 `.venv`、安装锁定依赖、构建 `apps/web`（Next.js 生产构建，13 个路由）、运行公开离线测试（10 项）与 `scripts/public-check.ps1`（0 项 FAIL）。快速开始不启动网页服务。

只复查：`pwsh -NoProfile -File .\scripts\public-check.ps1`。

### B2. 配置模型

```powershell
Copy-Item .env.example .env
```

按 `.env.example` 注释填写兼容 OpenAI 的端点/模型/API Key（或本机 Ollama 端点）。`.env` 只留在本机，**不要提交到 Git**。

### B3. CLI 怎么用

```powershell
.\.venv\Scripts\huiji.exe --version
.\.venv\Scripts\huiji.exe doctor
.\.venv\Scripts\huiji.exe monitor
.\.venv\Scripts\huiji.exe chat --message "帮我核对今天的任务"
```

`chat --message` 与完整认知流程需要配置模型并准备其依赖的账本服务；配置不足时 `doctor` 会如实报告缺什么。

### B4. 完整本地栈（真实模型/账本/科研/工坊链路）

按 [INSTALL.md](INSTALL.md) 第 5 节：

1. `pwsh -File .\scripts\fetch-deps.ps1` 获取 Temporal、JDK、Kafka、SeaweedFS、OpenFGA、OPA 等（`-Check` 只检查不下载）；
2. 手动准备 PostgreSQL（TimescaleDB + pgvector）与 Ollama 或兼容 OpenAI 端点，复制并填写 `.env`；
3. `pwsh -File .\scripts\start-public.ps1` 启动已登记的本地服务；
4. 打开 `apps/web` 前端（`cd apps\web; npm run start`，默认 `http://127.0.0.1:8786`）。

使用说明（与真实模型链路对应的业务页面）：
- **运行总览 `/runtime` / 此刻 `/now`**：看认知循环最近写出的自述、心情、焦点与反思来路（每 5 秒从账本重读）。
- **共同工坊 `/workshop`**：改条件 → 保存为新版本 → 比较两版真实结果 → 恢复旧版（追加版本，不抹掉历史）。
- **科研台 `/research`**：研究问题 → 冻结预注册 → 固定数据切点 → 真实运行 → 发现 → 复现包与核验（区分回放/同参重算/换 seed 新运行）。
- **行动 `/actions`**：每条行动显示授权、回执、独立回读与对账状态；完成 / 失败 / 未知分开，不把请求发出当生效。
- **记忆/自传/目标/决定/权利/世界**：按兴趣浏览；公开包不含研发机的真实数据，空账本时页面显示读取中或空状态而不是伪造内容。

> 模型技能：`deepseek-v41-flash-1214-usage` 等是 Agent 的工作方法技能（Markdown + 可选脚本），用于指导执枢做事，不会因为放在包里就自动运行。要使用模型技能需在支持技能加载的宿主/Agent 运行时中加载；本公开仓库不包含执枢个人实例的记忆、身份、对话反馈、语音或私有技能数据（只保留通用提示词 `prompts/`）。

---

## 三、常见问题

**Q：运行 `.\scripts\start-ui.ps1` 报找不到路径 / 浏览器打不开？**
先确认解压后的文件夹层级：v0.6.3 压缩包内直接是 `huiji-architecture-0.6.3\`，进入该文件夹后运行 `pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-ui.ps1`。终端打印地址后，保持窗口打开，手动访问 `http://127.0.0.1:8788/`。若端口被占用，脚本会提示换端口（`-Port 8799`）。

**Q：页面显示「无法连接本机服务」？**
确认终端窗口还在运行、没有被 Ctrl+C 或关闭；刷新页面；检查是否有安全软件阻止 `127.0.0.1` 回环访问（`/api/health` 应返回 `{"ok":true,...}`）。

**Q：新 UI 为什么没有调用模型/技能？**
因为它是规则驱动的演示闭环，设计目标是不配密钥也能把架构讲清楚、跑通与测验；它不冒充完整模型链路。真实模型/技能/持久工作流属于路线 B（需要配置 `.env` 与完整本地栈）。

**Q：只跑了 `quickstart.ps1` 为什么页面读取中/空数据？**
快速开始只安装依赖、构建、跑测试，不启动完整栈网关与数据库；完整栈见 B4 与 [INSTALL.md](INSTALL.md)。

**Q：数据保存在哪里？如何停止/清理？**
- 新 UI：数据在 `.local/public-console/`；Ctrl+C 停止；删除该目录即可清空演示数据。
- 完整栈：`.\.venv\Scripts\python.exe scripts\runtime.py stop` 停止已登记且校验过标记的进程。

**Q：支持其他系统吗？**
公开路径以 Windows 10/11 + PowerShell 7 实测为主；其他平台需要按 [INSTALL.md](INSTALL.md) 自行准备等效工具，未在公开路径实测。

**Q：许可证？** MIT，见 [LICENSE](../LICENSE)。
