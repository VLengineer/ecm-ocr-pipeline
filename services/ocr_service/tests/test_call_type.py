"""
Тесты соответствия ``CallType`` между доменом и схемами.

Регрессия на дефект, найденный на живом контуре 2026-12-15: доменный
``CallType`` не знал типов договоров, поэтому callback ``/complete`` падал с
``ValueError: 'fill_rag_incoming_contract' is not a valid CallType``. Документ
при этом успешно векторизовался (чанки записывались), но задача навсегда
оставалась в ``processing`` и блокировала очередь воркера.

Ошибка была невидима для остальных тестов: каждый из двух перечней по
отдельности выглядел корректным — расходились они между собой.
"""

from __future__ import annotations

from app.domain.enums.call_type import CallType as DomainCallType
from app.presentation.schemas.schemas import CallType as SchemaCallType


class TestCallTypeParity:
    """Два перечисления обязаны совпадать по значениям."""

    def test_call_type_values_match(self):
        """Доменный ``CallType`` и ``CallType`` схем содержат одни значения."""
        domain = {member.value for member in DomainCallType}
        schema = {member.value for member in SchemaCallType}

        assert domain == schema, (
            "CallType разошлись между доменом и схемами: "
            f"только в домене {sorted(domain - schema)}, "
            f"только в схемах {sorted(schema - domain)}"
        )

    def test_contract_call_types_are_present(self):
        """Типы договоров есть в обоих перечислениях.

        Именно их отсутствие ломало callback: sync_service ставит задачи с
        ``call_type='fill_rag_<...>_contract'``, а ``TaskRepository._to_domain``
        разбирает эту строку доменным ``CallType``.
        """
        required = {"fill_rag_incoming_contract", "fill_rag_outgoing_contract"}

        assert required <= {m.value for m in DomainCallType}
        assert required <= {m.value for m in SchemaCallType}

    def test_repository_accepts_every_call_type(self):
        """Любой ``call_type`` из БД разбирается доменным перечислением.

        Повторяет строку ``CallType(task_model.call_type)`` из
        ``TaskRepository._to_domain`` — то место, где возникало исключение.
        """
        for member in SchemaCallType:
            assert DomainCallType(member.value) is not None
