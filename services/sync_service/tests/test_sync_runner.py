"""
Тесты фонового раннера сверки: добор пачками и остановка.

Проверяется ключевое свойство новой логики: суточный прогон добирает
недостающие документы пачками, пока они есть, и прекращает работу, когда
очередь исчерпана. Без этого прогон ставил бы по одной пачке в сутки, и
накопленные 762 документа закрывались бы годами.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from app.application.services.sync_runner import (
    MAX_IDLE_DRAIN_ROUNDS,
    TRIGGER_MANUAL,
    SyncRunner,
)
from app.domain.models.document_ref import SyncResult
from tests.doubles import FakeConfig, RecordingLogger

#: Момент внутри ночного окна 20:00–08:00 МСК (20:30).
INSIDE_WINDOW = datetime(2026, 12, 18, 17, 30, tzinfo=timezone.utc)  # 20:30 МСК
#: Момент после закрытия окна (08:05 МСК).
AFTER_WINDOW = datetime(2026, 12, 19, 5, 5, tzinfo=timezone.utc)  # 08:05 МСК


class ScriptedUseCase:
    """Use case-заглушка, отдающая заранее заданную последовательность итогов."""

    def __init__(self, results: list[SyncResult]) -> None:
        self._results = list(results)
        self.calls = 0

    async def execute(self) -> SyncResult:
        """Возвращает очередной итог; после исчерпания — «очередь пуста»."""
        self.calls += 1
        if self._results:
            return self._results.pop(0)
        return SyncResult()


def _runner(use_case, *, drain_interval_sec: int = 0, enabled: bool = True):
    """Собирает раннер на двойниках (внутри ночного окна по умолчанию)."""
    runner = SyncRunner(
        use_case=use_case,
        config=FakeConfig(max_tasks_per_cycle=4),
        logger=RecordingLogger(),
        schedule_time="20:00",
        schedule_end_time="08:00",
        schedule_tz="Europe/Moscow",
        drain_interval_sec=drain_interval_sec,
        enabled=enabled,
        run_on_startup=False,
    )
    runner._now = lambda: INSIDE_WINDOW
    return runner


class TestDrain:
    """Добор очереди пачками."""

    async def test_drain_repeats_while_documents_remain(self):
        """Пока есть отложенные, добор повторяется.

        Три пачки по 4 документа: раннер обязан вызвать use case трижды, а не
        остановиться после первой.
        """
        use_case = ScriptedUseCase(
            [
                SyncResult(enqueued=4, limit_reached=True),
                SyncResult(enqueued=4, limit_reached=True),
                SyncResult(enqueued=2, limit_reached=False),
            ]
        )
        runner = _runner(use_case)

        await runner._drain()

        assert use_case.calls == 3

    async def test_drain_stops_when_no_deferred_documents(self):
        """Одна пачка и всё: если отложенных нет, добор прекращается."""
        use_case = ScriptedUseCase([SyncResult(enqueued=4, limit_reached=False)])
        runner = _runner(use_case)

        await runner._drain()

        assert use_case.calls == 1

    async def test_drain_stops_on_empty_queue(self):
        """Пустая очередь не порождает бесконечный цикл."""
        use_case = ScriptedUseCase([SyncResult(enqueued=0, limit_reached=False)])
        runner = _runner(use_case)

        await runner._drain()

        assert use_case.calls == 1

    async def test_drain_stops_after_idle_rounds(self):
        """Холостой ход прекращается, а не крутится до утра.

        Ни новых задач, ни роста ``already_indexed`` — значит воркер стоит.
        Уже поставленный документ остаётся в журнале ``pending`` и снова
        попадает в отбор, поэтому без ограничения это был бы бесконечный цикл
        с паузами до утра.
        """
        # limit_reached=True всегда, прогресса нет.
        use_case = ScriptedUseCase(
            [
                SyncResult(enqueued=0, already_indexed=100, limit_reached=True)
                for _ in range(50)
            ]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        # Ровно MAX_IDLE_DRAIN_ROUNDS попыток, затем выход.
        assert use_case.calls == MAX_IDLE_DRAIN_ROUNDS
        stopped = logger.find("sync_drain_stopped_idle")
        assert stopped is not None
        assert stopped["idle_rounds"] == MAX_IDLE_DRAIN_ROUNDS

    async def test_drain_continues_while_worker_indexes(self):
        """Добор продолжается, пока растёт already_indexed.

        ``enqueued`` равен нулю (задачи уже стоят в очереди), но воркер
        разбирает их и индексирует документы — это прогресс, и добор не
        должен завершаться. Иначе на живой и медленной системе сверка
        сдавалась бы, не дойдя до конца.
        """
        use_case = ScriptedUseCase(
            [
                SyncResult(enqueued=0, already_indexed=100, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=101, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=102, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=103, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=104, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=105, limit_reached=False),
            ]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        assert use_case.calls == 6
        assert logger.find("sync_drain_stopped_idle") is None
        assert logger.find("sync_drain_finished") is not None

    async def test_drain_continues_while_tasks_are_in_flight(self):
        """Длинный документ в работе — не повод бросить добор.

        Воркер последовательный: пока он занят крупным договором,
        ``already_indexed`` не растёт и ``enqueued`` равен нулю, но очередь
        не пуста (``already_in_progress > 0``). Раньше это считалось холостым
        ходом, и добор останавливался через 4 раунда — 21.12.2026 в dev ночь
        закончилась после 18 минут и двух документов при бэклоге 1985.
        """
        use_case = ScriptedUseCase(
            [
                SyncResult(
                    enqueued=0,
                    already_indexed=100,
                    already_in_progress=4,
                    limit_reached=True,
                )
                for _ in range(MAX_IDLE_DRAIN_ROUNDS * 3)
            ]
            + [SyncResult(enqueued=0, already_indexed=100, limit_reached=False)]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        assert logger.find("sync_drain_stopped_idle") is None
        assert logger.find("sync_drain_finished") is not None
        assert use_case.calls == MAX_IDLE_DRAIN_ROUNDS * 3 + 1

    async def test_idle_counter_resets_on_progress(self):
        """Счётчик холостых доборов сбрасывается, когда появились задачи."""
        use_case = ScriptedUseCase(
            [
                SyncResult(enqueued=0, already_indexed=100, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=100, limit_reached=True),
                SyncResult(enqueued=4, already_indexed=100, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=100, limit_reached=True),
                SyncResult(enqueued=0, already_indexed=100, limit_reached=False),
            ]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        assert use_case.calls == 5
        assert logger.find("sync_drain_stopped_idle") is None
        assert logger.find("sync_drain_finished") is not None

    async def test_drain_stops_when_stopping(self):
        """При остановке сервиса добор прерывается."""
        use_case = ScriptedUseCase(
            [SyncResult(enqueued=4, limit_reached=True) for _ in range(10)]
        )
        runner = _runner(use_case)
        runner._stopping = True

        await runner._drain()

        assert use_case.calls == 0

    async def test_drain_logs_continuation(self):
        """Продолжение добора видно в логе — иначе прогон непрозрачен."""
        use_case = ScriptedUseCase(
            [
                SyncResult(enqueued=4, limit_reached=True),
                SyncResult(enqueued=0, limit_reached=False),
            ]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        assert logger.find("sync_drain_continues") is not None


    async def test_drain_does_not_start_outside_window(self):
        """После 08:00 новые пачки не ставятся: остаток доберётся следующей ночью."""
        use_case = ScriptedUseCase(
            [SyncResult(enqueued=4, limit_reached=True) for _ in range(10)]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: AFTER_WINDOW

        await runner._drain()

        assert use_case.calls == 0
        assert logger.find("sync_drain_outside_window") is not None

    async def test_drain_stops_when_window_closes_mid_run(self):
        """Добор прекращается, как только окно закрылось посреди ночи."""
        # После первого цикла время перескакивает за 08:00.
        calls = {"n": 0}

        def _clock():
            calls["n"] += 1
            return INSIDE_WINDOW if calls["n"] <= 2 else AFTER_WINDOW

        use_case = ScriptedUseCase(
            [SyncResult(enqueued=4, limit_reached=True) for _ in range(10)]
        )
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = _clock

        await runner._drain()

        # Первый цикл внутри окна, перед вторым проверка уже закрыла окно.
        assert use_case.calls == 1
        assert logger.find("sync_drain_window_closed") is not None

    async def test_drain_pause_capped_by_window_end(self):
        """Пауза между доборами не перешагивает 08:00.

        В 07:59:59.5 МСК до конца окна 0.5 с, при drain_interval_sec=250
        пауза должна сократиться до 0.5 с. Время после паузы уводим за 08:00,
        чтобы добор завершился.
        """
        near_end = datetime(2026, 12, 19, 4, 59, 59, 500000, tzinfo=timezone.utc)
        state = {"after_sleep": False}

        def _clock():
            return AFTER_WINDOW if state["after_sleep"] else near_end

        async def _short_sleep(_seconds):
            state["after_sleep"] = True

        use_case = ScriptedUseCase([SyncResult(enqueued=4, limit_reached=True)])
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="08:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=250,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = _clock
        original_sleep = asyncio.sleep

        import app.application.services.sync_runner as sync_runner_module

        original_module_sleep = sync_runner_module.asyncio.sleep
        sync_runner_module.asyncio.sleep = _short_sleep
        try:
            await runner._drain()
        finally:
            sync_runner_module.asyncio.sleep = original_module_sleep

        continues = [
            fields
            for _level, name, fields in logger.events
            if name == "sync_drain_continues"
        ]
        assert continues, "добор должен был залогировать продолжение"
        assert continues[0]["sleep_sec"] == 0.5
        assert use_case.calls == 1

    async def test_drain_does_not_run_when_window_is_empty(self):
        """Нулевое окно (start == end) добор не запускает."""
        use_case = ScriptedUseCase([SyncResult(enqueued=4, limit_reached=False)])
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(max_tasks_per_cycle=4),
            logger=logger,
            schedule_time="20:00",
            schedule_end_time="20:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )
        runner._now = lambda: INSIDE_WINDOW

        await runner._drain()

        assert use_case.calls == 0


class TestLifecycle:
    """Запуск и наблюдаемое состояние."""

    async def test_disabled_runner_does_not_start_loop(self):
        """Выключенный раннер не запускает цикл и предупреждает об этом."""
        use_case = ScriptedUseCase([])
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=use_case,
            config=FakeConfig(),
            logger=logger,
            schedule_time="20:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=False,
            run_on_startup=False,
        )

        await runner.start()

        assert use_case.calls == 0
        assert logger.find("sync_loop_disabled") is not None

    async def test_start_logs_schedule_and_next_run(self):
        """В логе старта есть расписание и ближайший запуск."""
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=ScriptedUseCase([]),
            config=FakeConfig(),
            logger=logger,
            schedule_time="20:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )

        await runner.start()
        started = logger.find("sync_loop_started")
        await runner.stop()

        assert started is not None
        assert started["schedule_time"] == "20:00"
        assert started["schedule_tz"] == "Europe/Moscow"
        assert started["next_run_at"]

    async def test_manual_run_works_and_updates_state(self):
        """Ручной запуск доступен независимо от расписания."""
        use_case = ScriptedUseCase([SyncResult(enqueued=4, limit_reached=False)])
        runner = _runner(use_case)

        result = await runner.run_manually(wait=True)

        assert result is not None
        assert result.enqueued == 4
        assert runner.state.cycles_total == 1
        assert runner.state.last_trigger == TRIGGER_MANUAL
        assert runner.state.running is False

    def test_invalid_schedule_fails_at_construction(self):
        """Неверное расписание падает при сборке, а не через сутки молчания."""
        with pytest.raises(ValueError):
            SyncRunner(
                use_case=ScriptedUseCase([]),
                config=FakeConfig(),
                logger=RecordingLogger(),
                schedule_time="25:99",
                schedule_tz="Europe/Moscow",
                drain_interval_sec=0,
                enabled=True,
                run_on_startup=False,
            )

    def test_unknown_timezone_fails_at_construction(self):
        """Неизвестный пояс не подменяется UTC молча."""
        with pytest.raises(ValueError):
            SyncRunner(
                use_case=ScriptedUseCase([]),
                config=FakeConfig(),
                logger=RecordingLogger(),
                schedule_time="20:00",
                schedule_tz="Mars/Olympus",
                drain_interval_sec=0,
                enabled=True,
                run_on_startup=False,
            )


class TestLoopSchedule:
    """Суточный цикл ждёт нужное время и не запускается вне его."""

    async def test_loop_does_not_run_cycle_before_scheduled_time(self):
        """До назначенного времени цикл не выполняется.

        Раннер запускается на короткое время и останавливается: use case не
        должен быть вызван, потому что 20:00 ещё не наступило (в момент теста
        берётся ближайший запуск в будущем).
        """
        use_case = ScriptedUseCase([SyncResult(enqueued=4, limit_reached=False)])
        runner = _runner(use_case)

        await runner.start()
        await asyncio.sleep(0.05)
        await runner.stop()

        assert use_case.calls == 0

    async def test_start_logs_next_run_scheduled(self):
        """Планировщик сообщает, когда ждёт следующего запуска."""
        logger = RecordingLogger()
        runner = SyncRunner(
            use_case=ScriptedUseCase([]),
            config=FakeConfig(),
            logger=logger,
            schedule_time="20:00",
            schedule_tz="Europe/Moscow",
            drain_interval_sec=0,
            enabled=True,
            run_on_startup=False,
        )

        await runner.start()
        await asyncio.sleep(0.05)
        await runner.stop()

        scheduled = logger.find("sync_next_run_scheduled")
        assert scheduled is not None
        assert scheduled["wait_sec"] > 0
