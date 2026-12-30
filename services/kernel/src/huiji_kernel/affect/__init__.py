"""FAtiMA 评价领域封装。"""
from __future__ import annotations
from integrations.affect_fatima.adapter import FatimaAdapter

def appraise(signal: str) -> dict:
    return FatimaAdapter().appraise(signal)
