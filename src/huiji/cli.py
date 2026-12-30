"""本地命令行入口：初始化自检、对话、运行观测。"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Sequence

from . import __version__
from .config import PROJECT_ROOT, HuijiSettings
from .runtime import DEFAULT_THREAD, HuijiRuntime, build_chat_model, doctor_report
from .telemetry import RunCollector, append_run, read_runs, monitor_summary


def _dump(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _run_once(runtime: HuijiRuntime, settings: HuijiSettings, text: str, thread_id: str, trace: bool) -> int:
    collector = RunCollector()
    started = time.perf_counter()
    outcome = "ok"
    try:
        result = runtime.ask(text, thread_id=thread_id, callbacks=[collector])
    except Exception as exc:  # noqa: BLE001 - CLI 边界只报告异常类型，避免把请求细节/凭据回流终端日志。
        outcome = "error"
        elapsed = (time.perf_counter() - started) * 1000
        record = append_run(
            runtime.data_dir / "runs.jsonl",
            thread_id=thread_id,
            duration_ms=elapsed,
            outcome=outcome,
            events=collector.events,
            model=settings.model or None,
        )
        if isinstance(exc, RuntimeConstraintError):
            print(f"调用被运行时硬约束拒绝：{exc}。已记录脱敏事件 {record['run_id']}；未进入模型调用。", file=sys.stderr)
        else:
            print(f"调用失败：{type(exc).__name__}。已记录脱敏事件 {record['run_id']}；请检查端点、模型名与网络。", file=sys.stderr)
        return 1
    elapsed = (time.perf_counter() - started) * 1000
    recovery = None
    if result.recovered_by:
        outcome = "recovered_plain_chat"
        recovery = {
            "by": result.recovered_by,
            "primary_outcome": "protocol_artifact_leak",
            "same_configured_model": True,
            "tools_bound": False,
        }
    elif not result.text:
        outcome = result.failure_kind or "incomplete_no_final_text"
    record = append_run(
        runtime.data_dir / "runs.jsonl",
        thread_id=thread_id,
        duration_ms=elapsed,
        outcome=outcome,
        events=collector.events,
        model=settings.model or None,
        recovery=recovery,
    )
    if result.text:
        print(result.text)
    elif result.failure_kind == "incomplete_protocol_artifact":
        print("（模型本轮只返回了工具调用协议残片，不能作为最终答复；已记为未完整结束，请查看运行事件。）")
    else:
        print("（模型本轮没有产生最终文本；已记为未完整结束，请查看运行事件。）")
    if trace or settings.trace_stdout:
        recovered = f" recovered={result.recovered_by}" if result.recovered_by else ""
        print(
            f"[trace] run={record['run_id']} ms={record['duration_ms']} model_calls={record['model_calls']} "
            f"tools={collector.tool_names()} errors={collector.errors()} outcome={record['outcome']}{recovered}",
            file=sys.stderr,
        )
    return 0 if result.text else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="huiji",
        description="枢机的枢机工程运行子系统（LangChain Deep Agents 本地运行时）。工程总范围是完整《枢机》：认知构造研究、科学实验系统与可视化共同工坊。",
    )
    parser.add_argument("--version", action="version", version=f"huiji {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="只读检查工程基础、框架、文件、技能和模型配置")
    doctor.add_argument("--json", action="store_true", help="以 JSON 输出（当前固定 JSON）")



    chat = sub.add_parser("chat", help="与配置的模型对话；--thread 保留同一会话状态")
    chat.add_argument("--thread", default=DEFAULT_THREAD, help="会话/线程 ID；不同 ID 不共享对话状态")
    chat.add_argument("--message", "-m", help="单条消息；省略则进入交互式本地会话")
    chat.add_argument("--trace", action="store_true", help="在 stderr 显示本轮脱敏计数")

    monitor = sub.add_parser("monitor", help="查看本地脱敏运行记录")
    monitor.add_argument("--limit", type=int, default=5)
    monitor.add_argument("--json", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = HuijiSettings()
    root = PROJECT_ROOT
    if args.command == "doctor":
        _dump(doctor_report(settings, root))
        return 0
    if args.command == "foundation":
        return 0
    if args.command == "architecture":
        return 0
        return 0
    if args.command == "monitor":
        path = root / "data" / "runs.jsonl"
        data = {"summary": monitor_summary(path), "recent_runs": read_runs(path, max(1, min(args.limit, 100)))}
        _dump(data)
        return 0
    if args.command == "chat":
        if not settings.model_configured:
            print(
                "模型未配置：先复制 .env.example 为 .env，填写 HUIJI_MODEL / HUIJI_MODEL_BASE_URL / HUIJI_MODEL_API_KEY。\n"
                "没有配置前不会假装已调用模型；可先运行 `huiji doctor` 核对本地其他项。",
                file=sys.stderr,
            )
            return 2
        try:
            model = build_chat_model(settings)
        except Exception as exc:  # noqa: BLE001
            print(f"无法初始化模型客户端：{type(exc).__name__}", file=sys.stderr)
            return 2
        try:
            with HuijiRuntime(settings, model=model, project_root=root) as runtime:
                if args.message is not None:
                    if not args.message.strip():
                        print("消息不能为空。", file=sys.stderr)
                        return 2
                    return _run_once(runtime, settings, args.message, args.thread, args.trace)
                print(f"枢机 · 枢机工程运行基础 · 线程 {args.thread} · 输入 /exit 退出")
                while True:
                    try:
                        text = input("你：")
                    except (EOFError, KeyboardInterrupt):
                        print()
                        return 0
                    if text.strip().lower() in {"/exit", "/quit", "exit", "quit"}:
                        return 0
                    if not text.strip():
                        continue
                    code = _run_once(runtime, settings, text, args.thread, args.trace)
                    if code:
                        # 交互模式保留现场继续；单条模式返回非零。
                        continue
                    print()
        except RuntimeConstraintError as exc:
            print(f"运行时硬约束未满足，拒绝启动：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"运行时初始化失败：{type(exc).__name__}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
