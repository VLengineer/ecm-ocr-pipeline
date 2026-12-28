"""Реестр SQL-выражений analytics_service.

Весь SQL собран здесь; только bind-параметры (никакой конкатенации значений).
JSONB передаётся через ``CAST(:param AS jsonb)``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.sql.elements import TextClause

#: Карта «имя выражения → фабрика SQL».
_STATEMENT_BUILDERS: dict[str, Callable[[], TextClause]] = {}


def _register(name: str) -> Callable[[Callable[[], TextClause]], Callable[[], TextClause]]:
    """Декоратор регистрации выражения в реестре."""

    def decorator(factory: Callable[[], TextClause]) -> Callable[[], TextClause]:
        _STATEMENT_BUILDERS[name] = factory
        return factory

    return decorator


@_register("find_active_run")
def find_active_run_statement() -> TextClause:
    """Активный run на неделю старше порога."""
    return text(
        """
        SELECT run_id, week_start, window_start, window_end, status, model,
               deals_count, error, created_at, updated_at, completed_at
        FROM analytics_runs
        WHERE week_start = :week_start
          AND status IN ('prepared', 'in_progress')
          AND created_at >= :created_after
        ORDER BY created_at DESC
        LIMIT 1
        """,
    )


@_register("find_any_active_run")
def find_any_active_run_statement() -> TextClause:
    """Любой активный run старше порога."""
    return text(
        """
        SELECT run_id, week_start, window_start, window_end, status, model,
               deals_count, error, created_at, updated_at, completed_at
        FROM analytics_runs
        WHERE status IN ('prepared', 'in_progress')
          AND created_at >= :created_after
        ORDER BY created_at DESC
        LIMIT 1
        """,
    )


@_register("insert_run")
def insert_run_statement() -> TextClause:
    """Создание прогона."""
    return text(
        """
        INSERT INTO analytics_runs
            (run_id, week_start, window_start, window_end, status,
             deals_count, created_at, updated_at)
        VALUES
            (:run_id, :week_start, :window_start, :window_end, :status,
             0, now(), now())
        """,
    )


@_register("insert_deal")
def insert_deal_statement() -> TextClause:
    """Вставка пакета сделки (snapshot JSONB, summary_status='pending')."""
    return text(
        """
        INSERT INTO analytics_deals
            (run_id, deal_id, name, status_code, amount_cents,
             owner_id, owner_name, snapshot, summary_status, updated_at)
        VALUES
            (:run_id, :deal_id, :name, :status_code, :amount_cents,
             :owner_id, :owner_name, CAST(:snapshot AS jsonb), 'pending', now())
        ON CONFLICT (run_id, deal_id) DO NOTHING
        """,
    )


@_register("update_run_status")
def update_run_status_statement() -> TextClause:
    """Смена статуса прогона с опциональными полями."""
    return text(
        """
        UPDATE analytics_runs
        SET status       = :status,
            error        = COALESCE(CAST(:error AS text), error),
            model        = COALESCE(CAST(:model AS text), model),
            deals_count  = COALESCE(CAST(:deals_count AS integer), deals_count),
            completed_at = CASE WHEN CAST(:completed AS boolean)
                                THEN now() ELSE completed_at END,
            updated_at   = now()
        WHERE run_id = :run_id
        """,
    )


@_register("get_run")
def get_run_statement() -> TextClause:
    """Чтение прогона по id."""
    return text(
        """
        SELECT run_id, week_start, window_start, window_end, status, model,
               deals_count, error, created_at, updated_at, completed_at
        FROM analytics_runs
        WHERE run_id = :run_id
        """,
    )


@_register("save_summary")
def save_summary_statement() -> TextClause:
    """Сохранение summary сделки."""
    return text(
        """
        UPDATE analytics_deals
        SET summary        = CAST(:summary AS jsonb),
            summary_status = :summary_status,
            summary_error  = CAST(:summary_error AS text),
            summary_model  = CAST(:summary_model AS text),
            updated_at     = now()
        WHERE run_id = :run_id
          AND deal_id = :deal_id
        """,
    )


@_register("list_deal_rows")
def list_deal_rows_statement() -> TextClause:
    """Все сделки прогона (snapshot + summary)."""
    return text(
        """
        SELECT deal_id, name, status_code, amount_cents, owner_id, owner_name,
               snapshot, summary, summary_status, summary_error, summary_model
        FROM analytics_deals
        WHERE run_id = :run_id
        ORDER BY deal_id
        """,
    )


@_register("upsert_report")
def upsert_report_statement() -> TextClause:
    """UPSERT отчёта по week_start."""
    return text(
        """
        INSERT INTO analytics_reports
            (week_start, run_id, report, model, deals_count,
             generated_at, created_at)
        VALUES
            (:week_start, :run_id, CAST(:report AS jsonb), :model, :deals_count,
             :generated_at, now())
        ON CONFLICT (week_start) DO UPDATE
        SET run_id       = EXCLUDED.run_id,
            report       = EXCLUDED.report,
            model        = EXCLUDED.model,
            deals_count  = EXCLUDED.deals_count,
            generated_at = EXCLUDED.generated_at
        RETURNING report_id
        """,
    )


@_register("get_report_by_week")
def get_report_by_week_statement() -> TextClause:
    """Отчёт по неделе."""
    return text(
        """
        SELECT report
        FROM analytics_reports
        WHERE week_start = :week_start
        """,
    )


@_register("get_latest_report")
def get_latest_report_statement() -> TextClause:
    """Последний отчёт по generated_at DESC."""
    return text(
        """
        SELECT report
        FROM analytics_reports
        ORDER BY generated_at DESC
        LIMIT 1
        """,
    )


@_register("list_weeks")
def list_weeks_statement() -> TextClause:
    """Готовые отчёты, новые первыми."""
    return text(
        """
        SELECT week_start, generated_at, model, deals_count
        FROM analytics_reports
        ORDER BY week_start DESC
        """,
    )


@_register("delete_reports_retention")
def delete_reports_retention_statement() -> TextClause:
    """Retention: отчёты старше cutoff."""
    return text(
        """
        DELETE FROM analytics_reports
        WHERE created_at < :cutoff
        """,
    )


@_register("delete_runs_retention")
def delete_runs_retention_statement() -> TextClause:
    """Retention: прогоны старше cutoff (analytics_deals удалит каскад)."""
    return text(
        """
        DELETE FROM analytics_runs
        WHERE created_at < :cutoff
        """,
    )


def resolve_statement(name: str) -> TextClause:
    """Возвращает SQL-выражение по имени.

    Raises:
        KeyError: если имя не зарегистрировано (ошибка кода).
    """
    return _STATEMENT_BUILDERS[name]()


def statement_names() -> tuple[str, ...]:
    """Список зарегистрированных имён."""
    return tuple(_STATEMENT_BUILDERS)


__all__ = ["resolve_statement", "statement_names"]
