"""LiteLLM 库级统一路由适配（MIT；Proxy/enterprise 不在本适配范围）。"""

from .router import LiteLLMRoutingError, complete

__all__ = ["LiteLLMRoutingError", "complete"]
