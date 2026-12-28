"""Охват сделок и фильтр ТП-физлиц.

Охват — сделки в перечислении ``status`` = active/deferred. Дополнительно
исключаются сделки по технологическому присоединению (в ``__name`` есть
«Технологическое присоединение») для контрагентов-физлиц. ТП-сделки юрлиц
остаются в отчёте.
"""

from __future__ import annotations

from app.domain.models.analytics import Company, Deal

#: Подстрока названия сделки ТП (сравнение без учёта регистра).
TECH_CONNECTION_MARKER = "технологическое присоединение"

#: Длина ИНН юридического лица.
LEGAL_ENTITY_INN_LENGTH = 10


class DealScope:
    """Правило включения сделки в недельный отчёт."""

    def is_in_scope(self, deal: Deal, company: Company | None) -> bool:
        """True, если сделка попадает в охват отчёта.

        Исключается только ТП-сделка, контрагент которой — физлицо.
        Если контрагент неизвестен, сделка остаётся: доказанного признака
        физлица нет.
        """
        if not self._is_tech_connection(deal):
            return True
        return not self._is_individual(company)

    def filter_deals(
        self,
        deals: list[Deal],
        companies: dict[str, Company],
    ) -> list[Deal]:
        """Отбирает сделки охвата, сохраняя исходный порядок."""
        result: list[Deal] = []
        for deal in deals:
            company = _first_company(deal, companies)
            if self.is_in_scope(deal, company):
                result.append(deal)
        return result

    @staticmethod
    def _is_tech_connection(deal: Deal) -> bool:
        """Проверяет признак ТП в названии сделки."""
        return TECH_CONNECTION_MARKER in (deal.name or "").lower()

    @staticmethod
    def _is_individual(company: Company | None) -> bool:
        """Физлицо: нет ``_legalName`` и ИНН не 10-значный."""
        if company is None:
            return False
        has_legal_name = bool((company.legal_name or "").strip())
        return not has_legal_name and not is_legal_entity_inn(company.inn)


def is_legal_entity_inn(inn: str | None) -> bool:
    """ИНН юрлица — ровно 10 цифр."""
    text = (inn or "").strip()
    return len(text) == LEGAL_ENTITY_INN_LENGTH and text.isdigit()


def _first_company(deal: Deal, companies: dict[str, Company]) -> Company | None:
    """Первый контрагент сделки из ``_companies`` (по порядку ссылок)."""
    for company_id in deal.company_ids:
        company = companies.get(company_id)
        if company is not None:
            return company
    return None
