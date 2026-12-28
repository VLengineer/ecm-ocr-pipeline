"""Тесты охвата сделок: фильтр ТП-физлиц (``DealScope``)."""

from __future__ import annotations

from app.domain.services.deal_scope import DealScope, is_legal_entity_inn
from tests.doubles import build_company, build_deal


class TestDealScope:
    """Правило: ТП + физлицо исключается; ТП + ООО и не-ТП остаются."""

    def test_tech_connection_individual_excluded(self):
        """ТП-сделка физлица (нет _legalName, ИНН 12 цифр) исключается."""
        deal = build_deal(name="Технологическое присоединение к сетям, г. Москва")
        company = build_company(
            inn="770123456789",
            legal_name=None,
        )
        assert DealScope().is_in_scope(deal, company) is False

    def test_tech_connection_individual_without_inn_excluded(self):
        """ТП-сделка с пустым ИНН и без _legalName — тоже физлицо."""
        deal = build_deal(name="Технологическое присоединение")
        company = build_company(inn=None, legal_name="")
        assert DealScope().is_in_scope(deal, company) is False

    def test_tech_connection_legal_entity_kept(self):
        """ТП-сделка ООО (есть _legalName, ИНН 10 цифр) остаётся."""
        deal = build_deal(name="Технологическое присоединение ООО «Ромашка»")
        company = build_company(inn="7701234567", legal_name="ООО Ромашка")
        assert DealScope().is_in_scope(deal, company) is True

    def test_tech_connection_legal_entity_by_inn_only(self):
        """10-значный ИНН без _legalName — всё равно юрлицо."""
        deal = build_deal(name="Технологическое присоединение")
        company = build_company(inn="7701234567", legal_name=None)
        assert DealScope().is_in_scope(deal, company) is True

    def test_non_tech_connection_individual_kept(self):
        """Не-ТП сделка физлица остаётся в отчёте."""
        deal = build_deal(name="Подключение дополнительной мощности")
        company = build_company(inn="770123456789", legal_name=None)
        assert DealScope().is_in_scope(deal, company) is True

    def test_tech_connection_case_insensitive(self):
        """Признак ТП ищется без учёта регистра."""
        deal = build_deal(name="технологическое ПРИСОЕДИНЕНИЕ")
        company = build_company(inn="770123456789", legal_name=None)
        assert DealScope().is_in_scope(deal, company) is False

    def test_unknown_company_kept(self):
        """Контрагент неизвестен — нет доказательства физлица, оставляем."""
        deal = build_deal(name="Технологическое присоединение")
        assert DealScope().is_in_scope(deal, None) is True

    def test_filter_deals_uses_first_company(self):
        """Берётся первый контрагент из _companies."""
        deal = build_deal(
            name="Технологическое присоединение",
            company_ids=("legal", "individual"),
        )
        companies = {
            "legal": build_company("legal", inn="7701234567", legal_name="ООО"),
            "individual": build_company(
                "individual",
                inn="770123456789",
                legal_name=None,
            ),
        }
        assert DealScope().filter_deals([deal], companies) == [deal]

    def test_filter_deals_keeps_order_and_excludes(self):
        """Фильтрация сохраняет порядок, исключая ТП-физлиц."""
        individual = build_company("c1", inn="770123456789", legal_name=None)
        legal = build_company("c2", inn="7701234567", legal_name="ООО")
        deals = [
            build_deal("d1", name="Технологическое присоединение", company_ids=("c1",)),
            build_deal("d2", name="Технологическое присоединение", company_ids=("c2",)),
            build_deal("d3", name="Обычная сделка", company_ids=("c1",)),
        ]
        companies = {"c1": individual, "c2": legal}
        result = DealScope().filter_deals(deals, companies)
        assert [deal.deal_id for deal in result] == ["d2", "d3"]

    def test_is_legal_entity_inn(self):
        """ИНН юрлица — ровно 10 цифр."""
        assert is_legal_entity_inn("7701234567") is True
        assert is_legal_entity_inn("770123456789") is False
        assert is_legal_entity_inn(None) is False
        assert is_legal_entity_inn("77012345ab") is False
