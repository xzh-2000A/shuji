"""集成给智能体的业务工具；通过技能 frontmatter 按需披露。

register_observation / recall_observations 只在模型读到使用它们的技能后才出现在绑定工具中；
实际披露由 runtime.py 的 SkillsMiddleware(tools=...) resolver 完成。这里保留的
defer_loading 标记不能单独保证按需披露，也不等于所有模型 provider 都支持。
"""
from __future__ import annotations

import json
from typing import Literal

from langchain_core.tools import StructuredTool

from .observations import ObservationError, ObservationStore


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False)


def build_tools(store: ObservationStore) -> list[StructuredTool]:
    def register_observation(
        subject: str,
        kind: Literal["fact", "experience", "interpretation", "skill"],
        title: str,
        content: str,
        source: str,
    ) -> str:
        """登记一条用户明确提供的观察，保留主体、类别、标题、内容、来源；不执行独立核实。

        Args:
            subject: 归属主体键，必须是用户明确给出的，例如 self:huiji。
            kind: fact=被陈述为事实但未核实；experience=亲历或自述；interpretation=解释或推断；skill=可复做技能线索。
            title: 简短标题。
            content: 用户陈述的完整内容；不得编造细节或把不确定写成确定。
            source: 出处；没有额外出处时写“用户本次陈述，来源未另外提供”。
        """
        try:
            return _json(store.register_observation(subject, kind, title, content, source))
        except ObservationError as exc:
            return _json({"ok": False, "error": str(exc)})

    def recall_observations(
        subject: str = "",
        keyword: str = "",
        limit: int = 20,
    ) -> str:
        """按主体和/或字面关键词查回已登记的观察；没有记录就返回空列表，不补写未知。

        Args:
            subject: 可选主体键；空字符串表示不过滤。
            keyword: 可选字面关键词；空字符串表示不过滤。
            limit: 最多返回多少条，1 到 100。
        """
        try:
            rows = store.recall_observations(subject or None, keyword or None, limit)
            return _json({"found": len(rows), "observations": rows})
        except ObservationError as exc:
            return _json({"ok": False, "error": str(exc)})

    return [
        StructuredTool.from_function(
            func=register_observation,
            name="register_observation",
            description=register_observation.__doc__ or "",
            extras={"defer_loading": True},
        ),
        StructuredTool.from_function(
            func=recall_observations,
            name="recall_observations",
            description=recall_observations.__doc__ or "",
            extras={"defer_loading": True},
        ),
    ]
