"""Репозиторий отчёта по проектам (``ProjectRunRepositoryPort``).

SQL — только ``sqlalchemy.text`` с bind-параметрами; JSONB передаётся через
``CAST(:param AS jsonb)``. Транзакцией управляет единица работы (use case).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.elements import TextClause

from app.domain.errors import PersistenceError
from app.domain.models.analytics import ProjectReportItem, ProjectRun

logger = logging.getLogger(__name__)

#: Предел текста документа при выборке из векторного хранилища.
MAX_VECTOR_QUERY_CHARS = 8000


def _stmt(sql: str) -> Callable[[], TextClause]:
    """Фабрика SQL-выражения для реестра."""
    return lambda: text(sql)


def _text(sql: str) -> TextClause:
    """SQL-выражение через sqlalchemy.text."""
    return text(sql)


_RUN_COLUMNS = (
    "run_id, category, limit_per_category, state, report, model, error, "
    "ai_status, ai_error, created_at, updated_at, completed_at"
)

_STATEMENTS: dict[str, Callable[[], TextClause]] = {
    "project_find_active": _stmt(
        f"""
        SELECT {_RUN_COLUMNS}
        FROM analytics_project_runs
        WHERE state = 'forming'
        ORDER BY created_at DESC
        LIMIT 1
        """,
    ),
    "project_invalidate_active": _stmt(
        """
        UPDATE analytics_project_runs
        SET state = 'error',
            error = :reason,
            updated_at = now()
        WHERE state = 'forming'
        """,
    ),
    "project_insert_run": _stmt(
        """
        INSERT INTO analytics_project_runs
            (run_id, category, limit_per_category, state,
             ai_status, created_at, updated_at)
        VALUES
            (:run_id, :category, :limit_per_category, :state,
             'pending', now(), now())
        """,
    ),
    "project_get_run": _stmt(
        f"""
        SELECT {_RUN_COLUMNS}
        FROM analytics_project_runs
        WHERE run_id = :run_id
        """,
    ),
    "project_update_report": _stmt(
        """
        UPDATE analytics_project_runs
        SET report = CAST(:report AS jsonb),
            updated_at = now()
        WHERE run_id = :run_id
        """,
    ),
    "project_complete_run": _stmt(
        """
        UPDATE analytics_project_runs
        SET state = 'ready',
            report = CAST(:report AS jsonb),
            ai_status = :ai_status,
            ai_error = :ai_error,
            model = COALESCE(CAST(:model AS text), model),
            completed_at = now(),
            updated_at = now()
        WHERE run_id = :run_id
          AND state = 'forming'
        """,
    ),
    "project_fail_run": _stmt(
        """
        UPDATE analytics_project_runs
        SET state = 'error',
            error = :error,
            updated_at = now()
        WHERE run_id = :run_id
        """,
    ),
    "project_insert_item": _stmt(
        """
        INSERT INTO analytics_project_items
            (run_id, project_id, category, name, package, summary_status, updated_at)
        VALUES
            (:run_id, :project_id, :category, :name, CAST(:package AS jsonb),
             'pending', now())
        ON CONFLICT (run_id, project_id) DO UPDATE
        SET category = EXCLUDED.category,
            name = EXCLUDED.name,
            package = EXCLUDED.package,
            summary_status = 'pending',
            summary = NULL,
            summary_error = NULL,
            updated_at = now()
        """,
    ),
    "project_save_summary": _stmt(
        """
        UPDATE analytics_project_items
        SET summary = CAST(:summary AS jsonb),
            summary_status = :summary_status,
            summary_error = :summary_error,
            summary_model = :summary_model,
            updated_at = now()
        WHERE run_id = :run_id
          AND project_id = :project_id
        """,
    ),
    "project_list_items": _stmt(
        """
        SELECT project_id, category, name, package, summary, summary_status,
               summary_error, summary_model
        FROM analytics_project_items
        WHERE run_id = :run_id
        ORDER BY project_id
        """,
    ),
    "project_delete_retention": _stmt(
        """
        DELETE FROM analytics_project_runs
        WHERE created_at < :cutoff
        """,
    ),
}

#: SQL выборки текстов документов из векторного хранилища (IN с expanding).
_VECTOR_SELECT_SQL = text(
    """
    SELECT v.document_id AS document_id,
           MAX(COALESCE(j.doc_kind, v.metadata->>'doc_kind')) AS doc_kind,
           MAX(COALESCE(v.metadata->>'__name', '')) AS name,
           LEFT(
               string_agg(COALESCE(v.content, ''), E'\n' ORDER BY v.ctid),
               CAST(:max_chars AS integer)
           ) AS content
    FROM document_vector_store v
    JOIN document_index_journal j
      ON j.document_id = v.document_id
     AND j.status = 'indexed'
    WHERE v.document_id IN :document_ids
    GROUP BY v.document_id
    ORDER BY v.document_id
    """,
).bindparams(bindparam("document_ids", expanding=True))


def _statement(name: str) -> TextClause:
    """SQL-выражение по имени (KeyError — ошибка кода)."""
    return _STATEMENTS[name]()


class ProjectRunRepository:
    """Чтение и запись ``analytics_project_runs`` / ``analytics_project_items``."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def find_active_project_run(self) -> ProjectRun | None:
        """Активный прогон (``forming``), если есть."""
        row = await self._fetch_one("project_find_active", {})
        return _to_run(row) if row is not None else None

    async def invalidate_active_project_runs(self, reason: str) -> None:
        """Все ``forming`` → ``error`` (заменены новым формированием)."""
        await self._execute("project_invalidate_active", {"reason": reason})

    async def insert_project_run(
        self,
        *,
        run_id: str,
        category: str,
        limit_per_category: int,
        state: str,
    ) -> None:
        """Создать прогон."""
        await self._execute(
            "project_insert_run",
            {
                "run_id": run_id,
                "category": category,
                "limit_per_category": limit_per_category,
                "state": state,
            },
        )

    async def get_project_run(self, run_id: str) -> ProjectRun | None:
        """Прогон по id."""
        row = await self._fetch_one("project_get_run", {"run_id": run_id})
        return _to_run(row) if row is not None else None

    async def get_latest_project_run(
        self,
        categories: Sequence[str],
    ) -> ProjectRun | None:
        """Последний прогон, у которого ``category`` входит в ``categories``."""
        values = [str(value) for value in categories]
        if not values:
            return None
        placeholders = ", ".join(f":cat_{index}" for index in range(len(values)))
        sql = f"""
            SELECT {_RUN_COLUMNS}
            FROM analytics_project_runs
            WHERE category IN ({placeholders})
            ORDER BY created_at DESC
            LIMIT 1
        """
        params = {f"cat_{index}": value for index, value in enumerate(values)}
        row = await self._fetch_one_sql(text(sql), params)
        return _to_run(row) if row is not None else None

    async def update_project_run_report(
        self,
        run_id: str,
        report: dict[str, Any],
    ) -> bool:
        """Сохранить детерминированный report JSON (state не меняется)."""
        rowcount = await self._execute(
            "project_update_report",
            {"run_id": run_id, "report": json.dumps(report, ensure_ascii=False)},
        )
        return rowcount > 0

    async def complete_project_run(
        self,
        run_id: str,
        *,
        report: dict[str, Any],
        ai_status: str,
        ai_error: str | None,
        model: str | None,
    ) -> bool:
        """Перевести прогон в ``ready`` (только из ``forming``)."""
        rowcount = await self._execute(
            "project_complete_run",
            {
                "run_id": run_id,
                "report": json.dumps(report, ensure_ascii=False),
                "ai_status": ai_status,
                "ai_error": ai_error,
                "model": model,
            },
        )
        return rowcount > 0

    async def fail_project_run(self, run_id: str, error: str) -> bool:
        """Перевести прогон в ``error``."""
        rowcount = await self._execute(
            "project_fail_run",
            {"run_id": run_id, "error": error},
        )
        return rowcount > 0

    async def insert_project_items(
        self,
        run_id: str,
        items: Sequence[ProjectReportItem],
    ) -> None:
        """Сохранить пакеты фактов активных проектов."""
        for item in items:
            await self._execute(
                "project_insert_item",
                {
                    "run_id": run_id,
                    "project_id": item.project_id,
                    "category": item.category,
                    "name": item.name,
                    "package": json.dumps(item.package, ensure_ascii=False),
                },
            )

    async def save_project_summary(
        self,
        run_id: str,
        project_id: str,
        *,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        """Сохранить выжимку по проекту; False, если строки нет."""
        rowcount = await self._execute(
            "project_save_summary",
            {
                "run_id": run_id,
                "project_id": project_id,
                "summary": (
                    json.dumps(summary, ensure_ascii=False)
                    if summary is not None
                    else None
                ),
                "summary_status": summary_status,
                "summary_error": summary_error,
                "summary_model": summary_model,
            },
        )
        return rowcount > 0

    async def list_project_items(self, run_id: str) -> list[ProjectReportItem]:
        """Все проекты прогона с выжимками."""
        rows = await self._fetch_all("project_list_items", {"run_id": run_id})
        return [
            ProjectReportItem(
                project_id=str(row["project_id"]),
                category=str(row["category"]),
                name=row["name"],
                package=_as_json(row["package"]) or {},
                summary=_as_json(row["summary"]),
                summary_status=str(row["summary_status"] or "pending"),
                summary_error=row["summary_error"],
                summary_model=row["summary_model"],
            )
            for row in rows
        ]

    async def delete_project_retention(self, cutoff: datetime) -> None:
        """Удалить прогоны старше cutoff (элементы удалит каскад)."""
        await self._execute("project_delete_retention", {"cutoff": cutoff})

    # ── служебные ──

    async def _fetch_one(self, name: str, params: dict[str, Any]) -> Any:
        rows = await self._fetch_all(name, params)
        return rows[0] if rows else None

    async def _fetch_one_sql(
        self,
        statement: TextClause,
        params: dict[str, Any],
    ) -> Any:
        try:
            result = await self._connection.execute(statement, params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"project_latest_run: {error}") from error
        rows = list(result.mappings())
        return rows[0] if rows else None

    async def _fetch_all(self, name: str, params: dict[str, Any]) -> list[Any]:
        try:
            result = await self._connection.execute(_statement(name), params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"{name}: {error}") from error
        return list(result.mappings())

    async def _execute(self, name: str, params: dict[str, Any]) -> int:
        try:
            result = await self._connection.execute(_statement(name), params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"{name}: {error}") from error
        return int(result.rowcount or 0)


class ProjectVectorRepository:
    """Чтение текстов документов проекта из векторного хранилища.

    Вектор и журнал индексации живут в той же БД, что и отчёт. Если таблиц
    ``document_vector_store`` / ``document_index_journal`` нет (dev-контур
    без RAG), метод возвращает пустой список и пишет warning — отчёт не
    падает.
    """

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def fetch_vector_docs(self, document_ids: Sequence[str]) -> list[Any]:
        """Тексты проиндексированных документов по списку id."""
        ids = [str(item) for item in dict.fromkeys(document_ids) if item]
        if not ids:
            return []
        from app.domain.models.analytics import VectorDoc

        try:
            result = await self._connection.execute(
                _VECTOR_SELECT_SQL,
                {"document_ids": ids, "max_chars": MAX_VECTOR_QUERY_CHARS},
            )
            rows = list(result.mappings())
        except SQLAlchemyError as error:
            logger.warning(
                "project_vector_query_failed",
                extra={
                    "error_type": type(error).__name__,
                    "documents_count": len(ids),
                },
            )
            return []
        return [
            VectorDoc(
                document_id=str(row["document_id"]),
                content=str(row["content"] or ""),
                doc_kind=(str(row["doc_kind"]) if row["doc_kind"] else None),
                name=(str(row["name"]) if row["name"] else None),
            )
            for row in rows
        ]


def _to_run(row: Any) -> ProjectRun:
    """Строка ``analytics_project_runs`` → ``ProjectRun``."""
    return ProjectRun(
        run_id=str(row["run_id"]),
        category=str(row["category"]),
        limit_per_category=int(row["limit_per_category"] or 0),
        state=str(row["state"]),
        report=_as_json(row["report"]),
        model=row["model"],
        error=row["error"],
        ai_status=str(row["ai_status"] or "pending"),
        ai_error=row["ai_error"],
        created_at=_as_datetime(row["created_at"]) if row["created_at"] else None,
        updated_at=_as_datetime(row["updated_at"]) if row["updated_at"] else None,
        completed_at=(
            _as_datetime(row["completed_at"]) if row["completed_at"] else None
        ),
    )


def _as_json(value: Any) -> Any:
    """JSONB может прийти строкой или объектом."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _as_datetime(value: Any) -> datetime:
    """Приводит значение к datetime."""
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


__all__ = [
    "MAX_VECTOR_QUERY_CHARS",
    "ProjectRunRepository",
    "ProjectVectorRepository",
]
