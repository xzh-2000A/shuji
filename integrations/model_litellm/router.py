"""LiteLLM 库级统一路由适配（MIT 库；不启动 Proxy、不引入 enterprise）。

边界（G0 裁决 `docs/baseline.json` litellm 条目）：
- 仅使用库级 `litellm.completion()` / `Router`；不运行 `litellm proxy` 进程。
- `litellm[proxy]` extras 强制依赖专有 `litellm-enterprise`（LicenseRef-Proprietary），
  本适配不安装、不导入；wheel 内也不含 `litellm/enterprise/` 代码。
- 库未安装 / 端点未配置时显式抛错，不静默冒充已接入。
- DSH 宿主桥仍是审议主路径；本适配只在显式选择 litellm 模式时被使用，不顶替 DSH。
"""
from __future__ import annotations

import time
from typing import Any


class LiteLLMRoutingError(RuntimeError):
    """litellm 库缺失、未配置或上游调用失败。"""


def _import_litellm():
    try:
        import litellm  # type: ignore
    except ImportError as exc:
        raise LiteLLMRoutingError(
            f"litellm 库未安装（库级 MIT 适配需 litellm==1.115.0）: {exc}"
        ) from exc
    return litellm


def complete(
    *,
    model: str,
    messages: list[dict[str, str]],
    api_base: str = "",
    api_key: str = "",
    temperature: float = 0.0,
    timeout: float = 180.0,
    max_retries: int = 0,
) -> dict[str, Any]:
    """单次库级 completion；返回 {text, model, usage, finish_reason, latency_ms}。

    `model` 用 litellm 路由写法，如 `ollama/qwen2.5:3b`、`openai/<model>`。
    上游/超时/5xx 由 litellm 归一为结构化异常后在此包装为 LiteLLMRoutingError。
    """
    if not str(model).strip():
        raise LiteLLMRoutingError("litellm 路由未配置 model")
    if not messages:
        raise LiteLLMRoutingError("litellm 路由 messages 为空")
    litellm = _import_litellm()

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "timeout": float(timeout),
        "max_retries": int(max_retries),
    }
    if str(api_base).strip():
        kwargs["api_base"] = str(api_base).strip()
    if str(api_key).strip():
        kwargs["api_key"] = str(api_key).strip()

    started = time.monotonic()
    try:
        resp = litellm.completion(**kwargs)
    except Exception as exc:  # noqa: BLE001 - normalize upstream failure
        raise LiteLLMRoutingError(
            f"litellm completion 失败: {type(exc).__name__}: {exc}"
        ) from exc
    latency_ms = int((time.monotonic() - started) * 1000)

    try:
        choice = resp.choices[0]
        text = str(choice.message.content or "")
        finish_reason = getattr(choice, "finish_reason", None)
        usage = getattr(resp, "usage", None)
        if usage is not None:
            usage_dump = usage.model_dump() if hasattr(usage, "model_dump") else dict(usage)
        else:
            usage_dump = None
    except (AttributeError, IndexError, TypeError) as exc:
        raise LiteLLMRoutingError(f"litellm 响应结构不可解析: {exc}") from exc

    return {
        "text": text,
        "model": getattr(resp, "model", model),
        "usage": usage_dump,
        "finish_reason": finish_reason,
        "latency_ms": latency_ms,
    }
