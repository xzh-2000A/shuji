from __future__ import annotations

import sqlite3
import pytest

from huiji.observations import ObservationError, ObservationStore


def test_register_then_recall_literal_keyword(tmp_path):
    store = ObservationStore(tmp_path / "data" / "huiji.sqlite")
    first = store.register_observation("self:huiji", "experience", "雨后青苔", "雨停后院子石阶有青苔。", "用户本次陈述")
    second = store.register_observation("self:huiji", "fact", "100% 注意", "这里的百分号只作字面文本。", "合成来源")
    assert first["id"].startswith("obs-") and first["status"] == "registered_unverified"
    assert store.count() == 2 and store.count("self:huiji") == 2
    assert [r["id"] for r in store.recall_observations(keyword="雨停")] == [first["id"]]
    assert [r["id"] for r in store.recall_observations(keyword="100%")] == [second["id"]]
    # % 与 _ 是字面字符，不被解释成 SQL 通配符；只命中真正含该字符的记录。
    assert [r["id"] for r in store.recall_observations(keyword="%")] == [second["id"]]
    assert store.recall_observations(keyword="_") == []
    assert store.recall_observations(subject="self:other") == []
    assert store.recall_observations(keyword="雨停", limit=1)[0]["content"] == "雨停后院子石阶有青苔。"


@pytest.mark.parametrize("kwargs", [
    {"subject": "", "kind": "fact", "title": "t", "content": "c", "source": "s"},
    {"subject": "self:huiji", "kind": "guess", "title": "t", "content": "c", "source": "s"},
    {"subject": "self:huiji", "kind": "fact", "title": "t", "content": "", "source": "s"},
    {"subject": "self:huiji", "kind": "fact", "title": "t", "content": "c", "source": " "},
])
def test_register_rejects_incomplete_or_unknown_data(tmp_path, kwargs):
    store = ObservationStore(tmp_path / "huiji.sqlite")
    with pytest.raises(ObservationError):
        store.register_observation(**kwargs)
    assert store.count() == 0


def test_recall_rejects_bad_limit(tmp_path):
    store = ObservationStore(tmp_path / "huiji.sqlite")
    for limit in (0, 101, True, "5"):
        with pytest.raises(ObservationError):
            store.recall_observations(limit=limit)


def test_original_rows_are_not_updated_by_new_registration(tmp_path):
    db = tmp_path / "huiji.sqlite"
    store = ObservationStore(db)
    row = store.register_observation("self:huiji", "interpretation", "一种解释", "可能是天气潮湿。", "用户本次陈述")
    store.register_observation("self:huiji", "experience", "更正观察", "可能不只是潮湿。", "用户本次陈述")
    with sqlite3.connect(db) as conn:
        original = conn.execute("SELECT content, source FROM observations WHERE id=?", (row["id"],)).fetchone()
    assert original == ("可能是天气潮湿。", "用户本次陈述")
