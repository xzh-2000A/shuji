"""Deep Agents 运行时装配：模型、SQLite checkpointer/store、技能、记忆与工具。

对话与记忆由成熟框架承担；本项目只实现明确的枢机研究语义、配置和本地监控记录。
纯文本续聊的降级只在主图把工具协议提示词当作正文泄漏、且本轮未调用工具时触发；
它仍调用同一个真实模型，不是脚本替身或成功假象，并在返回值和运行记录中明示。
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import sqlite3
from typing import Any

import yaml

from .config import PROJECT_ROOT, HuijiSettings
from .foundation import RuntimeConstraintError, foundation_report, load_runtime_contract
from .observations import ObservationStore
from .tools import build_tools

DEFAULT_WORKSPACE = PROJECT_ROOT / "workspace"
DEFAULT_PROMPT = PROJECT_ROOT / "prompts" / "system-v1.md"
DEFAULT_DATA = PROJECT_ROOT / "data"
DEFAULT_THREAD = "default"

# 长期约束保持只读；工作记忆按已授权任务保存，私人信息和第三方材料仍受明确边界保护。
MEMORY_PROMPT = """<agent_memory>
{agent_memory}
</agent_memory>

以上是枢机的只读长期工作约束，也是枢机在该运行中持续工作的规则记录。
为保持已授权工程工作的连续性，可以把必要、非敏感、来源清楚的结论、决定、待办与恢复点写入 /memories/；这些辅助笔记与枢机在项目内 `.local/workspace/native` 的主体记忆和材料共同服务枢机的工作与连续性，分属不同存储、按实际写入与运行记录留痕，不相互替代。
涉及个人经历、偏好、健康、账号凭据、整整私人会话或第三方材料，未获明确同意不得保存；绝不保存密钥、口令或 Cookie。不要写入只读的 /memory/ 或 /skills/。
"""


PLAIN_CHAT_SYSTEM_PROMPT = (
    "你是枢机的本地普通对话入口。当前以纯文本继续同一线程，只输出自然语言答复；"
    "不要输出工具调用、函数协议、JSON 格式或系统提示词，也不要声称已读写文件、记忆或调用工具。"
)

# 只识别确实泄漏到 AIMessage.content 的工具/函数协议残片；正常请求 JSON 的答复不在此列。
_PROTOCOL_ARTIFACT_MARKERS = (
    "for each function call, return a json object",
    "json object with function name and arguments",
    "you have access to the following functions",
    "<tool_call>",
    "</tool_call>",
)


@dataclass(frozen=True)
class RunResult:
    thread_id: str
    text: str
    messages_in_thread: int
    failure_kind: str | None = None
    recovered_by: str | None = None


def _looks_like_protocol_artifact(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _PROTOCOL_ARTIFACT_MARKERS)


def message_text(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(part for part in parts if part)
    return str(content)


def _version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "未安装"


def read_skill_catalog(workspace: Path = DEFAULT_WORKSPACE) -> list[dict[str, Any]]:
    """读取已落盘技能的真实 frontmatter，供 doctor 和测试核对。"""
    catalog: list[dict[str, Any]] = []
    for skill_file in sorted((workspace / "skills").glob("*/SKILL.md")):
        raw = skill_file.read_text(encoding="utf-8")
        parts = raw.split("---", 2)
        if len(parts) != 3:
            raise ValueError(f"技能缺少 YAML frontmatter: {skill_file}")
        meta = yaml.safe_load(parts[1]) or {}
        if not isinstance(meta, dict) or not meta.get("name") or not meta.get("description"):
            raise ValueError(f"技能缺少 name/description: {skill_file}")
        include = (meta.get("metadata") or {}).get("include_tools", [])
        if isinstance(include, str):
            include = include.split()
        catalog.append(
            {
                "name": str(meta["name"]),
                "description": str(meta["description"]),
                "path": skill_file.relative_to(workspace).as_posix(),
                "include_tools": list(include),
            }
        )
    return catalog


def doctor_report(settings: HuijiSettings | None = None, project_root: Path = PROJECT_ROOT) -> dict[str, Any]:
    """只读检查配置和真实文件；不调用模型、不创建数据库、不暴露密钥。"""
    settings = settings or HuijiSettings()
    workspace = project_root / "workspace"
    prompt_file = project_root / "prompts" / "system-v1.md"
    memory_file = workspace / "memory" / "AGENTS.md"
    skills = read_skill_catalog(workspace) if (workspace / "skills").exists() else []
    try:
        foundation: dict[str, Any] = foundation_report(project_root / "docs/ARCHITECTURE.md")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        foundation = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        load_runtime_contract(project_root)
        runtime_contract_error: str | None = None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        runtime_contract_error = f"{type(exc).__name__}: {exc}"
    checks = {
        "foundation_valid": "error" not in foundation,
        "prompt_exists": prompt_file.is_file() and prompt_file.stat().st_size > 0,
        "memory_exists": memory_file.is_file() and memory_file.stat().st_size > 0,
        "runtime_contract_valid": runtime_contract_error is None,
        "skills_valid": bool(skills),
        "model_configured": settings.model_configured,
        "data_dir_exists": (project_root / "data").is_dir(),
    }
    assembly_ok = all(checks[k] for k in ("foundation_valid", "prompt_exists", "memory_exists", "runtime_contract_valid", "skills_valid"))
    return {
        "framework": {
            "agent": "LangChain Deep Agents",
            "deepagents": _version("deepagents"),
            "langchain": _version("langchain"),
            "langchain_core": _version("langchain-core"),
            "langgraph": _version("langgraph"),
            "langgraph_sqlite": _version("langgraph-checkpoint-sqlite"),
        },
        "model": settings.safe_summary(),
        "files": {
            "prompt": str(prompt_file),
            "memory_instruction_read_only": str(memory_file),
            "workspace": str(workspace),
            "data_dir": str(project_root / "data"),
        },
        "skills": skills,
        "foundation": foundation,
        "tools_deferred_until_skill_read": ["register_observation", "recall_observations"],
        "checks": checks,
        "runtime_contract_error": runtime_contract_error,
        "local_assembly_ready": assembly_ok,
        "real_model_chat_ready": bool(settings.model_configured and assembly_ok),
        "full_workspace_ready": False,
        "ready_meaning": "local_assembly_ready 只表示本机基础文件、提示/约束硬契约、技能与框架装配可用；real_model_chat_ready 还要求配置真实模型。",
        "scope": "枢机是本地认知运行架构：包含前端、网关、认知内核、账本、行动回读、科研台与共同工坊。",
    }


class HuijiRuntime:
    """一个已装配、尚未调用模型的 Deep Agents。由调用者负责 close。"""

    def __init__(
        self,
        settings: HuijiSettings | None = None,
        *,
        model: Any,
        project_root: Path = PROJECT_ROOT,
        workspace_dir: Path | None = None,
        data_dir: Path | None = None,
    ):
        if model is None:
            raise ValueError("HuijiRuntime 需要已配置的 LangChain ChatModel 或测试替身")
        self.settings = settings or HuijiSettings()
        self.project_root = Path(project_root)
        self.workspace_dir = Path(workspace_dir) if workspace_dir else self.project_root / "workspace"
        self.data_dir = Path(data_dir) if data_dir else self.project_root / "data"
        # 硬门禁先于创建任何数据文件/连接与装配模型：无效基础、缩小范围、身份替换、
        # 运行提示或工作约束缺失关键义务时，直接拒绝启动，不留下一个“看似运行”的实例。
        contract = load_runtime_contract(self.project_root)
        self._foundation = contract["foundation"]
        self._validated_prompt = contract["prompt"]
        self._validated_memory = contract["memory"]
        # 保留调用者传入的原始 ChatModel，仅用于主图泄漏工具协议时的同模型纯文本续聊。
        # Deep Agents 自己绑定工具的结果仍只保存在 self.agent 中。
        self._plain_model = model
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "huiji.sqlite"

        from deepagents import create_deep_agent
        from deepagents.backends import CompositeBackend, FilesystemBackend, StoreBackend
        from deepagents.middleware.filesystem import FilesystemPermission
        from deepagents.middleware.memory import MemoryMiddleware
        from deepagents.middleware.skills import SkillsMiddleware
        from langgraph.checkpoint.sqlite import SqliteSaver
        from langgraph.store.sqlite import SqliteStore

        # 两个组件共用同一 SQLite 文件但各有连接；必须自动提交，避免嵌套事务错误。
        self._checkpoint_conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self._store_conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self._checkpoint_conn.execute("PRAGMA busy_timeout=10000")
        self._store_conn.execute("PRAGMA busy_timeout=10000")
        self.checkpointer = SqliteSaver(self._checkpoint_conn)
        self.checkpointer.setup()
        self.store = SqliteStore(self._store_conn)
        self.store.setup()

        self.backend = CompositeBackend(
            default=FilesystemBackend(root_dir=self.workspace_dir, virtual_mode=True),
            routes={
                "/memories/": StoreBackend(
                    namespace=lambda _runtime: ("huiji", "memories"),
                    store=self.store,
                )
            },
        )
        self.observation_store = ObservationStore(self.db_path)
        self.tools = build_tools(self.observation_store)
        memory_middleware = MemoryMiddleware(
            backend=self.backend,
            sources=["/memory/AGENTS.md"],
            system_prompt=MEMORY_PROMPT,
        )
        read_only_rules = [
            FilesystemPermission(operations=["write"], paths=["/memory/**", "/skills/**"], mode="deny")
        ]
        # 业务工具不放进全局 tools；由 SkillsMiddleware 的 resolver 持有，
        # 只有模型真正读过对应 SKILL.md 后，框架才把该技能 include_tools 披露给它。
        skill_middleware = SkillsMiddleware(
            backend=self.backend,
            sources=["/skills/"],
            tools=self.tools,
        )
        self.agent = create_deep_agent(
            model=model,
            system_prompt=self._validated_prompt,
            middleware=[skill_middleware, memory_middleware],
            backend=self.backend,
            permissions=read_only_rules,
            checkpointer=self.checkpointer,
            store=self.store,
            name="huiji-huiji",
        )
        self._closed = False

    def ask(self, user_text: str, *, thread_id: str = DEFAULT_THREAD, callbacks: list[Any] | None = None) -> RunResult:
        if self._closed:
            raise RuntimeError("HuijiRuntime 已关闭")
        if not isinstance(user_text, str) or not user_text.strip():
            raise ValueError("消息不能为空")
        # 每轮调用前再次读取硬契约：清单/提示/只读工作约束在运行中被破坏或缩窄时，
        # 在本轮进入模型和工具之前拒绝，不沿用启动时的旧“合格”状态。
        load_runtime_contract(self.project_root)
        config: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": 32,
        }
        if callbacks:
            config["callbacks"] = callbacks
        before = self.agent.get_state(config)
        before_messages = list(before.values.get("messages", [])) if before.values else []
        state = self.agent.invoke({"messages": [{"role": "user", "content": user_text}]}, config=config)
        messages = state.get("messages", [])
        # 只取本轮新增的消息。若模型本轮没有最终文本，不能把上一轮答复当成本轮结果。
        new_messages = messages[len(before_messages):]
        final = next((m for m in reversed(new_messages) if type(m).__name__ == "AIMessage" and message_text(m).strip()), None)
        text = message_text(final) if final is not None else ""
        if not text.strip():
            return RunResult(thread_id=thread_id, text="", messages_in_thread=len(messages), failure_kind="incomplete_no_final_text")
        if not _looks_like_protocol_artifact(text):
            return RunResult(thread_id=thread_id, text=text, messages_in_thread=len(messages))
        # 主图把小模型的工具/函数协议提示词当成 AIMessage 正文返回时，它不是对用户的答复。
        # 只有本轮整全没有工具消息（没有已发生的副作用）才可用原始真实模型做一次纯文本续聊；
        # 修复后的答复写回同一线程，坏残片不作为回答保留；原始 stdout/运行事件用于取证。
        used_tools = any(type(m).__name__ == "ToolMessage" for m in new_messages)
        if used_tools or getattr(final, "tool_calls", None):
            return RunResult(thread_id=thread_id, text="", messages_in_thread=len(messages), failure_kind="incomplete_protocol_artifact")
        repaired = self._repair_plain_chat(
            config=config,
            before_messages=before_messages,
            new_messages=new_messages,
            user_text=user_text,
            callbacks=callbacks,
        )
        if repaired is None:
            return RunResult(thread_id=thread_id, text="", messages_in_thread=len(messages), failure_kind="incomplete_protocol_artifact")
        reply, message_count = repaired
        return RunResult(
            thread_id=thread_id,
            text=reply,
            messages_in_thread=message_count,
            recovered_by="plain_chat",
        )

    def _repair_plain_chat(
        self,
        *,
        config: dict[str, Any],
        before_messages: list[Any],
        new_messages: list[Any],
        user_text: str,
        callbacks: list[Any] | None,
    ) -> tuple[str, int] | None:
        """用同一个原始真实模型做一次无工具纯文本续聊，并把有来源标记的答复写回线程。"""
        from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage

        # 只带同一线程中此前可读的自然对话，避免把工具协议、工具回执或旧残片再喂给模型。
        plain_messages: list[Any] = [SystemMessage(content=PLAIN_CHAT_SYSTEM_PROMPT)]
        for message in before_messages:
            role = type(message).__name__
            content = message_text(message)
            if not content.strip() or _looks_like_protocol_artifact(content):
                continue
            if role == "HumanMessage":
                plain_messages.append(HumanMessage(content=content))
            elif role == "AIMessage":
                plain_messages.append(AIMessage(content=content))
        plain_messages.append(HumanMessage(content=user_text))
        invoke_config = {"callbacks": callbacks} if callbacks else None
        response = self._plain_model.invoke(plain_messages, config=invoke_config)
        reply = message_text(response).strip()
        if not reply or _looks_like_protocol_artifact(reply) or getattr(response, "tool_calls", None):
            return None

        # 仅移除本轮产生的协议残片 AIMessage，并追加真实纯文本模型答复。
        updates: list[Any] = []
        for message in new_messages:
            if type(message).__name__ == "AIMessage" and _looks_like_protocol_artifact(message_text(message)):
                message_id = getattr(message, "id", None)
                if message_id:
                    updates.append(RemoveMessage(id=message_id))
        updates.append(
            AIMessage(
                content=reply,
                additional_kwargs={
                    "huiji_recovery": {
                        "by": "plain_chat",
                        "same_configured_model": True,
                        "tools_bound": False,
                        "replaced_primary_output_kind": "protocol_artifact_leak",
                    }
                },
            )
        )
        thread_config = {"configurable": config["configurable"]}
        self.agent.update_state(thread_config, {"messages": updates})
        # update_state 的返回值随 LangGraph 版本/图类型可能是 state dict 而非 StateSnapshot；
        # 统一重新 get_state 读取实际落盘的消息，不依赖其返回形状。
        repaired = self.agent.get_state(thread_config)
        return reply, len(repaired.values.get("messages", []))

    def history(self, thread_id: str = DEFAULT_THREAD) -> list[dict[str, str]]:
        if self._closed:
            raise RuntimeError("HuijiRuntime 已关闭")
        snapshot = self.agent.get_state({"configurable": {"thread_id": thread_id}})
        rows: list[dict[str, str]] = []
        for message in snapshot.values.get("messages", []):
            rows.append({"role": type(message).__name__, "text": message_text(message)})
        return rows

    def close(self) -> None:
        if getattr(self, "_closed", True):
            return
        self._closed = True
        for conn in (self._checkpoint_conn, self._store_conn):
            try:
                conn.close()
            except Exception:
                pass

    def __enter__(self) -> "HuijiRuntime":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def build_chat_model(settings: HuijiSettings) -> Any:
    """只为已整整配置的 OpenAI-compatible 端点创建 ChatOpenAI；密钥不出进程。"""
    if not settings.model_configured:
        raise RuntimeError("模型未配置：请在项目 .env 填 HUIJI_MODEL、HUIJI_MODEL_BASE_URL、HUIJI_MODEL_API_KEY（可指向本机 Ollama 兼容端点）。")
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.model,
        base_url=settings.model_base_url,
        api_key=settings.model_api_key,
        temperature=settings.model_temperature,
        timeout=settings.model_timeout,
        max_retries=1,
    )
