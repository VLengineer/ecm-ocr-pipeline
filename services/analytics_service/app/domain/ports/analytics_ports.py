"""Порты домена analytics_service.

Домен объявляет, что ему нужно от внешнего мира. Реализации живут в
``app/infrastructure``. Ни один порт не упоминает SQLAlchemy, httpx, FastAPI.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from types import TracebackType
from typing import Any, AsyncContextManager, Protocol, runtime_checkable

from app.domain.models.analytics import (
    Addendum,
    ClosedDealPackage,
    ClosedRun,
    Company,
    Contract,
    CrmTask,
    Deal,
    DealRecord,
    DealRow,
    Offer,
    PlanElement,
    ProcessInstance,
    Project,
    ProjectDocument,
    ProjectPlan,
    ProjectReportItem,
    ProjectRun,
    ProjectTask,
    RunInfo,
    User,
    VectorDoc,
    WeekSummary,
)


@runtime_checkable
class ElmaAnalyticsPort(Protocol):
    """Источник данных CRM в ELMA365."""
    async def fetch_deals(self) -> Sequence[Deal]:
        """Сделки с ``filter.tf.status`` = active/deferred."""
        ...

    async def fetch_companies(self) -> Sequence[Company]:
        """Компании ``_clients/_companies``."""
        ...

    async def fetch_users(self) -> Sequence[User]:
        """Пользователи ELMA365."""
        ...

    async def fetch_lead_statuses(self) -> dict[int, str]:
        """Статусы сделок из ``settings/status``: id → name."""
        ...

    async def fetch_contract_statuses(self, app_code: str) -> dict[int, str]:
        """Статусы договоров/КП из ``settings/status``."""
        ...

    async def fetch_tasks(
        self,
        template_ns_and_code: str,
        *,
        window_start: datetime,
        window_end: datetime | None = None,
        closed: bool,
    ) -> Sequence[CrmTask]:
        """Задачи одного шаблона.

        closed=True — завершённые и прочие с ``window_start <= __updatedAt <
        window_end`` (``window_end`` не задан — без верхней границы);
        closed=False — открытые ``state=in_progress``.
        """
        ...

    async def fetch_contracts(
        self,
        app_code: str,
        kind: str,
        statuses: Mapping[int, str],
    ) -> Sequence[Contract]:
        """Полная выборка договоров приложения ``contract_management``."""
        ...

    async def fetch_offers(self, statuses: Mapping[int, str]) -> Sequence[Offer]:
        """Полная выборка коммерческих предложений."""
        ...

    async def fetch_addendums(self, statuses: Mapping[int, str]) -> Sequence[Addendum]:
        """Полная выборка дополнительных соглашений."""
        ...


@runtime_checkable
class ElmaClosedReportPort(Protocol):
    """ELMA365 для отчёта по успешно закрытым сделкам."""

    async def fetch_closed_deals(
        self,
        period_start_iso: str,
        period_end_iso: str,
    ) -> Sequence[Deal]:
        """Успешно закрытые сделки за период по ``__statusChangedAt``."""
        ...

    async def fetch_closed_tasks(
        self,
        template_ns_and_code: str,
    ) -> Sequence[CrmTask]:
        """Завершённые задачи одного шаблона (фильтр по сделкам — в use case)."""
        ...

    async def ensure_state_element(
        self,
        namespace: str,
        app_code: str,
        external_id: str,
        context: Mapping[str, Any],
    ) -> str:
        """Создать или обновить единственный элемент состояния."""
        ...


@runtime_checkable
class ClosedBudgetFilePort(Protocol):
    """Файлы бюджета в ELMA365 (метаданные, ссылка, скачивание)."""

    async def fetch_file_meta(self, file_id: str) -> Mapping[str, Any] | None:
        """Метаданные файла бюджета."""
        ...

    async def fetch_file_link(self, file_id: str) -> str:
        """Presigned-ссылка на файл бюджета."""
        ...

    async def download_file(self, url: str) -> bytes:
        """Скачать файл по presigned-ссылке (без Authorization)."""
        ...


@runtime_checkable
class ClosedRunRepositoryPort(Protocol):
    """Хранилище прогонов закрытого отчёта."""

    async def find_active_closed_run(self) -> ClosedRun | None:
        """Активный прогон (``state='forming'``), если есть."""
        ...

    async def invalidate_active_closed_runs(self, reason: str) -> None:
        """Перевести все ``forming`` в ``error`` (заменены новым формированием)."""
        ...

    async def insert_closed_run(
        self,
        *,
        run_id: str,
        period_from: date,
        period_to: date,
        period_key: str,
        state: str,
    ) -> None:
        """Создать прогон."""
        ...

    async def get_closed_run(self, run_id: str) -> ClosedRun | None:
        """Прогон по id."""
        ...

    async def get_latest_closed_run(self, period_key: str | None = None) -> ClosedRun | None:
        """Последний прогон (по периоду, если задан)."""
        ...

    async def update_closed_run_report(self, run_id: str, report: dict[str, Any]) -> bool:
        """Сохранить детерминированный report JSON (state не меняется)."""
        ...

    async def update_closed_run_ai(
        self,
        run_id: str,
        *,
        report: dict[str, Any] | None = None,
        ai_status: str,
        ai_error: str | None = None,
        model: str | None = None,
    ) -> bool:
        """Сохранить итоговый report и статус ИИ."""
        ...

    async def complete_closed_run(
        self,
        run_id: str,
        *,
        report: dict[str, Any],
        ai_status: str,
        ai_error: str | None,
        model: str | None,
    ) -> bool:
        """Перевести прогон в ``ready``."""
        ...

    async def fail_closed_run(self, run_id: str, error: str) -> bool:
        """Перевести прогон в ``error``."""
        ...

    async def insert_closed_deals(self, run_id: str, deals: Sequence[ClosedDealPackage]) -> None:
        """Сохранить пакеты фактов сделок."""
        ...

    async def save_closed_deal_summary(
        self,
        run_id: str,
        deal_id: str,
        *,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        """Сохранить выжимку по сделке."""
        ...

    async def list_closed_deals(self, run_id: str) -> list[ClosedDealPackage]:
        """Все сделки прогона с выжимками."""
        ...

    async def delete_closed_retention(self, cutoff: datetime) -> None:
        """Удалить прогоны старше cutoff."""
        ...


@runtime_checkable
class AnalyticsRepositoryPort(Protocol):
    """Хранилище прогонов, сделок и отчётов."""

    async def find_active_run(
        self,
        week_start: date,
        created_after: datetime,
    ) -> RunInfo | None:
        """Активный run (prepared/in_progress) на неделю не старше порога."""
        ...

    async def find_any_active_run(self, created_after: datetime) -> RunInfo | None:
        """Любой активный run (для refresh) не старше порога."""
        ...

    async def insert_run(
        self,
        run_id: str,
        week_start: date,
        window_start: datetime,
        window_end: datetime,
        status: str,
    ) -> None:
        """Создаёт строку analytics_runs."""
        ...

    async def insert_deals(self, run_id: str, deals: Sequence[DealRecord]) -> None:
        """Сохраняет пакеты сделок (snapshot JSONB)."""
        ...

    async def update_run_status(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        model: str | None = None,
        completed: bool = False,
        deals_count: int | None = None,
    ) -> None:
        """Меняет статус прогона."""
        ...

    async def get_run(self, run_id: str) -> RunInfo | None:
        """Читает run по id."""
        ...

    async def save_summary(
        self,
        run_id: str,
        deal_id: str,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        """Сохраняет summary сделки; False, если сделки нет в run."""
        ...

    async def list_deal_rows(self, run_id: str) -> list[DealRow]:
        """Все сделки прогона со snapshot и summary."""
        ...

    async def upsert_report(
        self,
        *,
        run_id: str,
        week_start: date,
        report: dict[str, Any],
        model: str | None,
        deals_count: int,
        generated_at: datetime,
    ) -> str:
        """UPSERT отчёта по week_start, возвращает report_id."""
        ...

    async def get_report_by_week(self, week_start: date) -> dict[str, Any] | None:
        """Report JSON по неделе."""
        ...

    async def get_latest_report(self) -> dict[str, Any] | None:
        """Последний отчёт по generated_at DESC."""
        ...

    async def list_weeks(self) -> list[WeekSummary]:
        """Готовые отчёты, новые первыми."""
        ...

    async def delete_retention(
        self,
        reports_cutoff: datetime,
        runs_cutoff: datetime,
    ) -> None:
        """Удаляет отчёты и прогоны старше cutoff (каскад снесёт deals)."""
        ...

    async def __aenter__(self) -> "AnalyticsRepositoryPort":
        ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        ...


@runtime_checkable
class ElmaProjectReportPort(Protocol):
    """ELMA365 для отчёта по проектам (``_project_management`` и процессы ТП)."""

    async def fetch_projects(self) -> Sequence[Project]:
        """Проекты ``_project_management/_project`` (``active:true``)."""
        ...

    async def fetch_project_plans(self) -> Sequence[ProjectPlan]:
        """Планы проектов ``_project_management/_project_plan``."""
        ...

    async def fetch_plan_elements(self) -> Sequence[PlanElement]:
        """Элементы планов ``_project_management/_project_plan_element``."""
        ...

    async def fetch_project_tasks(self) -> Sequence[ProjectTask]:
        """Проектные задачи ``_project_management/_project_task``."""
        ...

    async def fetch_activities(self) -> Mapping[str, str]:
        """Виды деятельности ``_system_catalogs/company_activities``: id → name."""
        ...

    async def fetch_process_instances(
        self,
        namespace: str,
        code: str,
    ) -> Sequence[ProcessInstance]:
        """Экземпляры процесса по шаблону (все состояния, включая ``done``)."""
        ...

    async def fetch_generic_documents(self) -> Sequence[ProjectDocument]:
        """Общие документы ``contract_management/generic_document``."""
        ...

    async def fetch_letters(
        self,
        deal_ids: Sequence[str] | None = None,
    ) -> Sequence[ProjectDocument]:
        """Письма ``chancellery/incoming|outgoing_correspondence``.

        ``deal_ids`` — если заданы, возвращаются только письма привязанных
        сделок (фильтр на стороне адаптера).
        """
        ...


@runtime_checkable
class ProjectVectorPort(Protocol):
    """Векторное хранилище: тексты документов проекта для LLM."""

    async def fetch_vector_docs(self, document_ids: Sequence[str]) -> Sequence[VectorDoc]:
        """Тексты проиндексированных документов по списку id."""
        ...


@runtime_checkable
class ProjectRunRepositoryPort(Protocol):
    """Хранилище прогонов и пакетов отчёта по проектам."""

    async def find_active_project_run(self) -> ProjectRun | None:
        """Активный прогон (``state='forming'``), если есть."""
        ...

    async def invalidate_active_project_runs(self, reason: str) -> None:
        """Перевести все ``forming`` в ``error`` (заменены новым формированием)."""
        ...

    async def insert_project_run(
        self,
        *,
        run_id: str,
        category: str,
        limit_per_category: int,
        state: str,
    ) -> None:
        """Создать прогон."""
        ...

    async def get_project_run(self, run_id: str) -> ProjectRun | None:
        """Прогон по id."""
        ...

    async def get_latest_project_run(
        self,
        categories: Sequence[str],
    ) -> ProjectRun | None:
        """Последний прогон, у которого ``category`` входит в ``categories``."""
        ...

    async def update_project_run_report(self, run_id: str, report: dict[str, Any]) -> bool:
        """Сохранить детерминированный report JSON (state не меняется)."""
        ...

    async def complete_project_run(
        self,
        run_id: str,
        *,
        report: dict[str, Any],
        ai_status: str,
        ai_error: str | None,
        model: str | None,
    ) -> bool:
        """Перевести прогон в ``ready``."""
        ...

    async def fail_project_run(self, run_id: str, error: str) -> bool:
        """Перевести прогон в ``error``."""
        ...

    async def insert_project_items(
        self,
        run_id: str,
        items: Sequence[ProjectReportItem],
    ) -> None:
        """Сохранить пакеты фактов активных проектов."""
        ...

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
        """Сохранить выжимку по проекту."""
        ...

    async def list_project_items(self, run_id: str) -> list[ProjectReportItem]:
        """Все проекты прогона с выжимками."""
        ...

    async def delete_project_retention(self, cutoff: datetime) -> None:
        """Удалить прогоны старше cutoff."""
        ...


@runtime_checkable
class AnalyticsUnitOfWorkPort(Protocol):
    """Единица работы: транзакция + репозиторий."""

    @property
    def repository(self) -> AnalyticsRepositoryPort:
        """Репозиторий в текущем соединении."""
        ...

    @property
    def closed_repository(self) -> ClosedRunRepositoryPort:
        """Репозиторий отчёта по закрытым сделкам в текущем соединении."""
        ...

    @property
    def project_repository(self) -> ProjectRunRepositoryPort:
        """Репозиторий отчёта по проектам в текущем соединении."""
        ...

    @property
    def project_vector_repository(self) -> ProjectVectorPort:
        """Векторное хранилище документов в текущем соединении."""
        ...

    def transaction(self) -> AsyncContextManager[None]:
        """Коммит на выходе, rollback при ошибке."""
        ...


@runtime_checkable
class AnalyticsUnitOfWorkFactoryPort(Protocol):
    """Фабрика единиц работы."""

    def create(self) -> AnalyticsUnitOfWorkPort:
        """Новая единица работы."""
        ...


@runtime_checkable
class ClosedStatePort(Protocol):
    """Элемент состояния отчёта в системном приложении ELMA."""

    async def update_state(self, state: Mapping[str, Any]) -> None:
        """Создать или обновить единственный элемент состояния; ошибки не фатальны."""
        ...


@runtime_checkable
class ProjectWebhookPort(Protocol):
    """Вызов n8n webhook для отчёта по проектам."""

    async def trigger_project(self, url: str, token: str, run_id: str) -> None:
        """POST на webhook с ``X-Analytics-Token`` и телом ``{"run_id": ...}``."""
        ...


@runtime_checkable
class ClosedWebhookPort(Protocol):
    """Вызов n8n webhook для закрытого отчёта."""

    async def trigger_closed(self, url: str, token: str, run_id: str) -> None:
        """POST на webhook с ``X-Analytics-Token`` и телом ``{"run_id": ...}``."""
        ...


@runtime_checkable
class WebhookPort(Protocol):
    """Вызов n8n webhook."""

    async def trigger(self, url: str, token: str) -> None:
        """POST на webhook; ошибка — ExternalServiceError."""
        ...


@runtime_checkable
class JsonLoggerPort(Protocol):
    """Минимальный структурный логгер."""

    def info(self, event: str, **fields: Any) -> None:
        ...

    def warning(self, event: str, **fields: Any) -> None:
        ...

    def error(self, event: str, **fields: Any) -> None:
        ...

    def debug(self, event: str, **fields: Any) -> None:
        ...
