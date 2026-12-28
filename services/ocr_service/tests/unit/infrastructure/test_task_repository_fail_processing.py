"""Unit-тесты снятия задач из processing по fail-callback из n8n.

Проверяется метод ``TaskRepository.fail_processing_tasks``: атомарный
``UPDATE ... WHERE state='processing' ... RETURNING``, лестница попыток и
маппинг ``RETURNING`` в результат. Реальная БД не нужна: сессия и её
результат замоканы, а сам SQL разбирается через компиляцию под диалект
PostgreSQL.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.domain.enums.state import State
from app.infrastructure.persistence.repositories.task_repository import TaskRepository


def _make_repository(rows: list[tuple]) -> tuple[TaskRepository, AsyncMock]:
    """Создаёт репозиторий с сессией, чей execute возвращает заданные строки."""
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = rows
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.flush = AsyncMock()
    mock_session.rollback = AsyncMock()
    return TaskRepository(session=mock_session), mock_session


def _captured_statement(mock_session: AsyncMock):
    """Возвращает SQL-выражение последнего вызова session.execute."""
    return mock_session.execute.await_args.args[0]


class TestFailProcessingTasks:
    """Тесты TaskRepository.fail_processing_tasks."""

    async def test_retry_scheduled_when_attempts_left(self):
        """retry_count ниже порога → error, next_retry_at выставлен, permanent=False."""
        # Arrange
        task_id = uuid4()
        next_retry_at = datetime(2025, 1, 15, 12, 2, 0, tzinfo=timezone.utc)
        repository, mock_session = _make_repository([(task_id, 1, next_retry_at)])

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
        )

        # Assert
        assert result == [
            {
                "task_id": task_id,
                "retry_count": 1,
                "permanent": False,
                "next_retry_at": next_retry_at,
            }
        ]
        mock_session.flush.assert_awaited_once()

    async def test_permanent_when_attempts_exhausted(self):
        """retry_count достиг порога → next_retry_at=NULL, permanent=True."""
        # Arrange: БД вернула задачу без назначенного повтора.
        task_id = uuid4()
        repository, _ = _make_repository([(task_id, 3, None)])

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
        )

        # Assert
        assert result == [
            {
                "task_id": task_id,
                "retry_count": 3,
                "permanent": True,
                "next_retry_at": None,
            }
        ]

    async def test_empty_processing_returns_empty_list(self):
        """Пустой processing — пустой результат, без исключений."""
        # Arrange
        repository, mock_session = _make_repository([])

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
        )

        # Assert
        assert result == []
        mock_session.execute.assert_awaited_once()

    async def test_multiple_processing_tasks_all_returned(self):
        """Обрабатывается любое количество задач в processing, а не одна."""
        # Arrange
        first_id, second_id = uuid4(), uuid4()
        next_retry_at = datetime(2025, 1, 15, 12, 2, 0, tzinfo=timezone.utc)
        repository, _ = _make_repository(
            [(first_id, 1, next_retry_at), (second_id, 3, None)]
        )

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
        )

        # Assert
        assert [item["task_id"] for item in result] == [first_id, second_id]
        assert [item["permanent"] for item in result] == [False, True]

    async def test_statement_targets_only_processing_state(self):
        """UPDATE ограничен state='processing': другие состояния не затронуты."""
        # Arrange
        repository, mock_session = _make_repository([])

        # Act
        await repository.fail_processing_tasks(max_attempts=3, retry_delay_sec=120)

        # Assert
        statement = _captured_statement(mock_session)
        compiled = statement.compile(dialect=postgresql.dialect())
        params = compiled.params

        # Единственное условие по состоянию — processing; waiting/completed в
        # запрос не попадают. ('error' в параметрах — это новое состояние в SET,
        # а не условие фильтра.)
        assert params["state"] == State.ERROR.value
        assert params["state_1"] == State.PROCESSING.value
        for other_state in (State.WAITING, State.COMPLETED):
            assert other_state.value not in params.values()
        assert "UPDATE task SET" in str(compiled)
        assert "WHERE task.state = " in str(compiled)
        # Без task_id точечного фильтра по id нет (в RETURNING id присутствует).
        where_clause = str(compiled).split("RETURNING", 1)[0]
        assert "task.id" not in where_clause

    async def test_statement_values_increment_and_ladder(self):
        """SQL увеличивает retry_count и ставит error с условным next_retry_at."""
        # Arrange
        repository, mock_session = _make_repository([])

        # Act
        await repository.fail_processing_tasks(max_attempts=7, retry_delay_sec=45)

        # Assert
        statement = _captured_statement(mock_session)
        compiled = statement.compile(dialect=postgresql.dialect())
        params = compiled.params
        sql = str(compiled)

        # state=error выставляется всем снятым задачам, retry_count растёт на 1.
        assert params["state"] == State.ERROR.value
        assert params["retry_count_1"] == 1
        assert params["retry_count_2"] == 1
        # Порог попыток и задержка повтора передаются из настроек.
        assert params["param_1"] == 7
        assert params["now_1"] == timedelta(seconds=45)
        # next_retry_at вычисляется условно (CASE), а не одним значением.
        assert "next_retry_at=CASEWHEN" in sql.replace(" ", "")
        assert "RETURNING task.id, task.retry_count, task.next_retry_at" in sql

    async def test_task_id_narrows_update_to_single_task(self):
        """С task_id UPDATE затрагивает только указанную задачу."""
        # Arrange
        task_id = uuid4()
        repository, mock_session = _make_repository([])

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
            task_id=task_id,
        )

        # Assert
        assert result == []
        statement = _captured_statement(mock_session)
        compiled = statement.compile(dialect=postgresql.dialect())
        assert task_id in compiled.params.values()
        assert "task.id = " in str(compiled)
        assert compiled.params["state_1"] == State.PROCESSING.value

    async def test_task_id_not_in_processing_returns_empty(self):
        """Точечный вызов: задача не в processing/не найдена — пустой результат."""
        # Arrange: UPDATE ничего не вернул (задача есть, но не в processing).
        repository, mock_session = _make_repository([])

        # Act
        result = await repository.fail_processing_tasks(
            max_attempts=3,
            retry_delay_sec=120,
            task_id=uuid4(),
        )

        # Assert
        assert result == []
        mock_session.flush.assert_awaited_once()

    async def test_database_error_rolls_back_and_raises(self):
        """Ошибка БД откатывает транзакцию и пробрасывается выше."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=RuntimeError("db down"))
        mock_session.rollback = AsyncMock()
        repository = TaskRepository(session=mock_session)

        # Act & Assert
        with pytest.raises(RuntimeError, match="db down"):
            await repository.fail_processing_tasks(max_attempts=3, retry_delay_sec=120)

        mock_session.rollback.assert_awaited_once()
