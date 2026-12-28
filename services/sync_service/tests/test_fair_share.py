"""
Тесты справедливого распределения предохранителя между приложениями.

Проверяется дефект, из-за которого договоры не попадали в цикл: при отборе
срезом ``pending[:limit]`` очередь заполнялась только входящими письмами,
и до договоров дело не доходило НИКОГДА.
"""

from __future__ import annotations

import pytest

from app.domain.services.fair_share import FairShareSelector


class TestFairShareSelector:
    """Чередование групп при отборе под лимитом."""

    def test_returns_all_items_when_under_limit(self):
        """Если элементов меньше лимита, возвращаются все в исходном порядке."""
        items = ["a1", "b1", "a2"]

        selected = FairShareSelector.select(items, limit=10, key=lambda x: x[0])

        assert selected == items

    def test_interleaves_groups_instead_of_taking_prefix(self):
        """Лимит отдаётся по одному элементу каждой группе, а не срезу с начала."""
        items = ["a1", "a2", "a3", "b1", "b2"]

        selected = FairShareSelector.select(items, limit=4, key=lambda x: x[0])

        # Срез дал бы ['a1','a2','a3','b1'] — группа b получила бы один слот.
        assert selected == ["a1", "b1", "a2", "b2"]

    def test_contracts_are_not_starved_by_letters(self):
        """Регрессия: при перевесе одного типа документов редкий тип не голодает.

        Именно этот сценарий наблюдался на контуре: срез выбирал лимит целиком
        из массового типа, редкому типу не доставалось ни одного слота.
        """
        items = (
            [("incoming_correspondence", i) for i in range(1500)]
            + [("outgoing_correspondence", i) for i in range(1000)]
            + [("incoming_contract", i) for i in range(250)]
            + [("outgoing_contract", i) for i in range(200)]
        )

        selected = FairShareSelector.select(items, limit=500, key=lambda x: x[0])

        kinds = {kind for kind, _ in selected}
        assert kinds == {
            "incoming_correspondence",
            "outgoing_correspondence",
            "incoming_contract",
            "outgoing_contract",
        }
        # Каждое из четырёх приложений получает ровно четверть лимита.
        assert len(selected) == 500
        assert sum(1 for k, _ in selected if k == "incoming_contract") == 125

    def test_limit_is_respected_exactly(self):
        """Ровно ``limit`` элементов при достаточном числе документов."""
        items = [(f"g{i % 3}", i) for i in range(50)]

        for limit in (1, 5, 17, 49):
            selected = FairShareSelector.select(items, limit=limit, key=lambda x: x[0])
            assert len(selected) == limit

    def test_no_duplicates_are_returned(self):
        """Каждый элемент возвращается не более одного раза."""
        items = [("a", 1), ("b", 1), ("a", 2), ("b", 2), ("a", 3)]

        selected = FairShareSelector.select(items, limit=10, key=lambda x: x[0])

        assert len(selected) == len(set(selected))
        assert sorted(selected) == sorted(items)

    def test_single_group_is_taken_in_order(self):
        """Одна группа отдаётся по порядку — FIFO внутри приложения сохраняется."""
        items = [("only", i) for i in range(10)]

        selected = FairShareSelector.select(items, limit=3, key=lambda x: x[0])

        assert selected == [("only", 0), ("only", 1), ("only", 2)]

    @pytest.mark.parametrize("limit", [0, -1, -100])
    def test_non_positive_limit_returns_nothing(self, limit: int):
        """Неположительный лимит не отдаёт документов и не зацикливается."""
        items = [("a", 1), ("b", 2)]

        assert FairShareSelector.select(items, limit=limit, key=lambda x: x[0]) == []

    def test_empty_input_returns_empty(self):
        """Пустой вход — пустой выход."""
        assert FairShareSelector.select([], limit=5, key=lambda x: x[0]) == []

    def test_group_order_follows_first_appearance(self):
        """Порядок групп — порядок первого появления во входе."""
        items = ["z1", "a1", "z2", "a2"]

        selected = FairShareSelector.select(items, limit=4, key=lambda x: x[0])

        assert selected == ["z1", "a1", "z2", "a2"]
