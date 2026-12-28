"""
Фоновый цикл синхронизации.

Отвечает за расписание, взаимное исключение циклов и наблюдаемое состояние.
Одна и та же машинерия обслуживает оба триггера: суточное расписание и ручной
``POST /api/v1/sync/run`` — второй нужен, чтобы проверить сервис, не дожидаясь
вечера. Одновременный запуск двух циклов недопустим: они бы удвоили очередь.

Прогон назначен на фиксированное время суток (по умолчанию 20:00 МСК), а не
на интервал: часовая сверка ставила пачки задач круглосуточно и занимала GPU,
из-за чего ``analyzis_corr`` и семантический поиск ждали в очереди. Ночью
индексация никому не мешает.

Добор идёт пачками по ``SYNC_MAX_TASKS_PER_CYCLE`` документов и повторяется,
пока остаются отложенные (``limit_reached``): одна пачка в сутки не закрыла бы
накопленный бэклог. Маленькая пачка нужна потому, что воркер последовательный
— большая надолго занимает GPU.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from app.application.services.schedule import (
    is_within_window,
    next_run_at,
    parse_schedule,
    resolve_timezone,
    seconds_until,
    seconds_until_window_end,
    utc_now,
)
from app.application.use_cases.sync_documents_use_case import SyncDocumentsUseCase
from app.domain.models.document_ref import SyncResult
from app.domain.ports.sync_ports import JsonLoggerPort, SettingsPort

#: Триггеры запуска цикла, отдаваемые в API.
TRIGGER_TIMER = "timer"
TRIGGER_MANUAL = "manual"
TRIGGER_STARTUP = "startup"

#: Сколько ждать завершения текущего цикла, когда пришёл ручной запрос.
MANUAL_RUN_TIMEOUT_SEC = 300.0

#: Сколько доборов подряд без новых задач считаются холостым ходом.
#: При пачке 4 документа и 300 с между доборами это ~20 минут ожидания:
#: достаточно, чтобы воркер разобрал очередь, и мало, чтобы не жечь всю ночь.
#: Холостой ход считается только при пустой очереди: пока в ней есть задачи,
#: воркер работает, даже если журнал ещё не пополнился (см. ``_drain``).
MAX_IDLE_DRAIN_ROUNDS = 4


@dataclass(slots=True)
class SyncRunState:
    """Наблюдаемое состояние цикла. Читается API, пишется раннером."""

    running: bool = False
    cycles_total: int = 0
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    last_trigger: str | None = None
    last_result: dict | None = None
    last_error: str | None = None

    def as_dict(self) -> dict:
        """Представление для JSON. Время — ISO 8601 в UTC."""
        return {
            "running": self.running,
            "cycles_total": self.cycles_total,
            "last_started_at": _iso(self.last_started_at),
            "last_finished_at": _iso(self.last_finished_at),
            "last_trigger": self.last_trigger,
            "last_result": self.last_result,
            "last_error": self.last_error,
        }


class SyncRunner:
    """Планировщик сверки: суточное расписание + добор очереди + ручной запуск."""

    def __init__(
        self,
        use_case: SyncDocumentsUseCase,
        config: SettingsPort,
        logger: JsonLoggerPort,
        schedule_time: str,
        schedule_tz: str,
        drain_interval_sec: int,
        enabled: bool,
        run_on_startup: bool,
        schedule_end_time: str = "08:00",
    ) -> None:
        """
        Args:
            use_case: Use case полной сверки.
            config: Настройки лимитов.
            logger: Структурный логгер.
            schedule_time: Время суточного прогона ``HH:MM``.
            schedule_tz: Часовой пояс расписания (IANA).
            drain_interval_sec: Пауза между доборами, пока очередь не исчерпана.
            enabled: Включён ли фоновый цикл.
            run_on_startup: Прогонять ли сверку сразу после старта.
            schedule_end_time: Время окончания ночного добора ``HH:MM``.
                После него новые пачки не ставятся; остаток доберётся
                следующей ночью.

        Raises:
            ValueError: если расписание или пояс заданы неверно. Ошибка
                поднимается при сборке, чтобы сервис не стартовал с
                расписанием, по которому сверка не сработает никогда.
        """
        self._use_case = use_case
        self._config = config
        self._logger = logger
        self._schedule_hour, self._schedule_minute = parse_schedule(schedule_time)
        self._schedule_time = schedule_time
        self._end_hour, self._end_minute = parse_schedule(schedule_end_time)
        self._schedule_end_time = schedule_end_time
        self._tz = resolve_timezone(schedule_tz)
        self._tz_name = schedule_tz
        self._drain_interval_sec = drain_interval_sec
        self._max_idle_rounds = MAX_IDLE_DRAIN_ROUNDS
        self._enabled = enabled
        self._run_on_startup = run_on_startup
        self._state = SyncRunState()
        self._state_lock = asyncio.Lock()
        self._run_lock = asyncio.Lock()
        self._loop_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def state(self) -> SyncRunState:
        """Текущее состояние цикла."""
        return self._state

    @property
    def schedule_time(self) -> str:
        """Время суточного прогона в виде ``HH:MM``."""
        return self._schedule_time

    @property
    def schedule_tz(self) -> str:
        """Часовой пояс расписания (IANA)."""
        return self._tz_name

    @property
    def schedule_end_time(self) -> str:
        """Время окончания ночного добора в виде ``HH:MM``."""
        return self._schedule_end_time

    @property
    def enabled(self) -> bool:
        """Включён ли фоновый цикл."""
        return self._enabled

    # ──────────────────────────────────────────────
    # Жизненный цикл
    # ──────────────────────────────────────────────

    async def start(self) -> None:
        """Запускает фоновый цикл, если он включён настройками."""
        if not self._enabled:
            self._logger.warning(
                "sync_loop_disabled",
                reason="SYNC_ENABLED=false",
                hint="ручной запуск POST /api/v1/sync/run остаётся доступен",
            )
            return
        self._stopping = False
        self._loop_task = asyncio.create_task(
            self._loop(),
            name="sync-service-loop",
        )
        upcoming = next_run_at(utc_now(), self._schedule_hour, self._schedule_minute, self._tz)
        self._logger.info(
            "sync_loop_started",
            schedule_time=self._schedule_time,
            schedule_end_time=self._schedule_end_time,
            schedule_tz=self._tz_name,
            next_run_at=upcoming.isoformat(),
            drain_interval_sec=self._drain_interval_sec,
            run_on_startup=self._run_on_startup,
            max_tasks_per_cycle=self._config.max_tasks_per_cycle,
        )

    async def stop(self) -> None:
        """Останавливает фоновый цикл и дожидается завершения текущего прогона."""
        self._stopping = True
        if self._loop_task is None:
            return
        self._loop_task.cancel()
        try:
            await self._loop_task
        except asyncio.CancelledError:
            pass
        finally:
            self._loop_task = None
        self._logger.info("sync_loop_stopped", cycles_total=self._state.cycles_total)

    async def _loop(self) -> None:
        """Суточное расписание: ждём назначенное время, затем добираем очередь.

        Добор повторяется, пока цикл находит отложенные документы
        (``limit_reached``). Без этого суточный прогон поставил бы одну пачку
        из 4 документов и ждал следующие сутки: 762 накопленных документа
        закрывались бы годами. Пауза между доборами даёт воркеру разобрать
        очередь, поэтому она не растёт и другие процессы не ждут.
        """
        if self._run_on_startup:
            await self._drain()

        while not self._stopping:
            target = next_run_at(utc_now(), self._schedule_hour, self._schedule_minute, self._tz)
            wait_sec = seconds_until(target, utc_now())
            self._logger.info(
                "sync_next_run_scheduled",
                next_run_at=target.isoformat(),
                wait_sec=round(wait_sec),
            )
            try:
                await asyncio.sleep(wait_sec)
            except asyncio.CancelledError:
                raise
            if self._stopping:
                return
            await self._drain()

    async def _drain(self) -> None:
        """Добирает недостающие документы пачками, пока есть отложенные.

        Добор прекращается по трём признакам:

        * закрылось ночное окно (``SYNC_SCHEDULE_END_TIME``, по умолчанию
          08:00): сколько успело проиндексироваться — столько и осталось в
          RAG, остаток доберётся следующей ночью;
        * ``limit_reached`` снят — недостающих документов больше нет;
        * несколько доборов подряд не дали прогресса. Прогрессом считается
          постановка новых задач, рост ``already_indexed`` **или наличие
          документов в работе** у воркера (``already_in_progress``).

        Второй признак нужен из-за особенности схемы: поставленный документ
        остаётся в журнале ``pending`` и снова попадает в отбор, поэтому
        ``enqueued`` может быть нулевым при живом и работающем воркере (его
        задачи ещё стоят в очереди). Опираться только на ``enqueued`` значило
        бы бросать добор при нормальной работе; без ограничения вообще добор
        крутился бы до утра, если воркер остановлен.

        Третий признак — про длинные документы. Воркер последовательный, и
        крупный договор занимает его надолго: замер 22.12.2026 дал 1699 с
        (28 минут) на документ в 601 чанк, а 4 холостых добора по 250 с — это
        всего 17 минут. Без учёта ``already_in_progress`` сверка решала, что
        воркер встал, и прекращала добор: 21.12.2026 в dev ночь закончилась
        после 18 минут и 2 документов.
        """
        if not self._window_open():
            self._logger.info(
                "sync_drain_outside_window",
                schedule_time=self._schedule_time,
                schedule_end_time=self._schedule_end_time,
                reason="вне окна загрузки: новые пачки не ставятся",
            )
            return

        idle_rounds = 0
        last_indexed: int | None = None

        while not self._stopping:
            if not self._window_open():
                self._logger.info(
                    "sync_drain_window_closed",
                    schedule_time=self._schedule_time,
                    schedule_end_time=self._schedule_end_time,
                    reason="окно загрузки закрылось: остаток доберётся следующей ночью",
                )
                return

            result = await self._execute_cycle(TRIGGER_TIMER)

            if not result.limit_reached:
                self._logger.info("sync_drain_finished", reason="no_deferred_left")
                return

            # Первый добор не считается прогрессом сам по себе: baseline нужен
            # только чтобы сравнивать. Иначе холостой ход отсчитывался бы на
            # раунд позже, чем следует.
            indexed_growth = (
                last_indexed is not None and result.already_indexed > last_indexed
            )
            last_indexed = result.already_indexed
            # Документ, уже стоящий в очереди, — тоже движение: воркер занят
            # им прямо сейчас, а ``already_indexed`` вырастет только после
            # callback от n8n.
            in_flight = result.already_in_progress > 0
            made_progress = result.enqueued > 0 or indexed_growth or in_flight

            if made_progress:
                idle_rounds = 0
            else:
                idle_rounds += 1
                if idle_rounds >= self._max_idle_rounds:
                    self._logger.warning(
                        "sync_drain_stopped_idle",
                        idle_rounds=idle_rounds,
                        already_indexed=result.already_indexed,
                        reason="несколько доборов подряд без новых задач и без индексации",
                        hint="проверь worker_service: очередь не разбирается",
                    )
                    return

            sleep_sec = min(self._drain_interval_sec, self._seconds_until_window_end())
            self._logger.info(
                "sync_drain_continues",
                enqueued=result.enqueued,
                already_indexed=result.already_indexed,
                idle_rounds=idle_rounds,
                sleep_sec=sleep_sec,
            )
            try:
                await asyncio.sleep(sleep_sec)
            except asyncio.CancelledError:
                raise

    def _now(self) -> datetime:
        """Текущий момент — точка подмены в тестах."""
        return utc_now()

    def _window_open(self) -> bool:
        """Открыто ли окно ночной загрузки."""
        return is_within_window(
            self._now(),
            self._schedule_hour,
            self._schedule_minute,
            self._end_hour,
            self._end_minute,
            self._tz,
        )

    def _seconds_until_window_end(self) -> float:
        """Сколько секунд осталось до конца окна загрузки."""
        return seconds_until_window_end(
            self._now(),
            self._schedule_hour,
            self._schedule_minute,
            self._end_hour,
            self._end_minute,
            self._tz,
        )

    # ──────────────────────────────────────────────
    # Ручной запуск
    # ──────────────────────────────────────────────

    async def run_manually(self, wait: bool = True) -> SyncResult | None:
        """Выполняет цикл по запросу API.

        Args:
            wait: Ждать ли завершения цикла (ручной запуск ждёт, чтобы вернуть
                результат сразу; иначе попытка отклоняется, если цикл идёт).

        Returns:
            ``SyncResult`` при ожидании; ``None``, если цикл уже выполнялся
            или не уложился в ``MANUAL_RUN_TIMEOUT_SEC``.
        """
        if self._run_lock.locked():
            self._logger.warning("sync_manual_run_rejected", reason="cycle_in_progress")
            return None
        if not wait:
            asyncio.create_task(self._execute_cycle(TRIGGER_MANUAL))
            return None
        try:
            async with asyncio.timeout(MANUAL_RUN_TIMEOUT_SEC):
                return await self._execute_cycle(TRIGGER_MANUAL)
        except TimeoutError:
            self._logger.error(
                "sync_manual_run_timeout",
                timeout_sec=MANUAL_RUN_TIMEOUT_SEC,
            )
            return None

    # ──────────────────────────────────────────────
    # Один цикл
    # ──────────────────────────────────────────────

    async def _execute_cycle(self, trigger: str) -> SyncResult:
        """Выполняет один цикл под замком, обновляя наблюдаемое состояние.

        Ошибки наружу не выпускаются: сбой не должен убивать фоновый цикл.
        """
        async with self._run_lock:
            await self._mark_started(trigger)
            try:
                result = await self._use_case.execute()
            except Exception as error:  # noqa: BLE001 — цикл обязан продолжиться
                await self._mark_failed(error)
                self._logger.exception(
                    "sync_cycle_crashed",
                    trigger=trigger,
                    error_type=type(error).__name__,
                    error=str(error),
                )
                return SyncResult(errors=[f"{type(error).__name__}: {error}"])
            await self._mark_finished(result)
            return result

    async def _mark_started(self, trigger: str) -> None:
        """Фиксирует начало цикла."""
        async with self._state_lock:
            self._state.running = True
            self._state.last_trigger = trigger
            self._state.last_started_at = datetime.now(timezone.utc)
            self._state.last_error = None
        self._logger.info(
            "sync_cycle_started",
            trigger=trigger,
            max_tasks_per_cycle=self._config.max_tasks_per_cycle,
        )

    async def _mark_finished(self, result: SyncResult) -> None:
        """Фиксирует успешное завершение цикла."""
        async with self._state_lock:
            self._state.running = False
            self._state.cycles_total += 1
            self._state.last_finished_at = datetime.now(timezone.utc)
            self._state.last_result = result.as_dict()

    async def _mark_failed(self, error: BaseException) -> None:
        """Фиксирует аварийное завершение цикла."""
        async with self._state_lock:
            self._state.running = False
            self._state.cycles_total += 1
            self._state.last_finished_at = datetime.now(timezone.utc)
            self._state.last_error = f"{type(error).__name__}: {error}"


def _iso(value: datetime | None) -> str | None:
    """Время в ISO 8601 (UTC) либо ``None``."""
    return value.isoformat() if value is not None else None
