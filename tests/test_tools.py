from __future__ import annotations

import json

from huiji.observations import ObservationStore
from huiji.tools import build_tools


def test_tools_are_deferred_and_registration_recall_roundtrip(tmp_path):
    store = ObservationStore(tmp_path / "huiji.sqlite")
    tools = {tool.name: tool for tool in build_tools(store)}
    assert set(tools) == {"register_observation", "recall_observations"}
    assert all(tool.extras.get("defer_loading") is True for tool in tools.values())

    receipt = json.loads(tools["register_observation"].invoke({
        "subject": "self:huiji", "kind": "experience", "title": "窗边天气",
        "content": "午后窗边变暗，随后下雨。", "source": "用户本次陈述，来源未另外提供",
    }))
    assert receipt["status"] == "registered_unverified"
    result = json.loads(tools["recall_observations"].invoke({"keyword": "下雨"}))
    assert result["found"] == 1
    assert result["observations"][0]["id"] == receipt["id"]
    empty = json.loads(tools["recall_observations"].invoke({"keyword": "不存在x"}))
    assert empty == {"found": 0, "observations": []}
