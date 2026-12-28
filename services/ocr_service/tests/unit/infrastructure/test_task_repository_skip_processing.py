"""Unit-тесты снятия задач как неподдерживаемых.

Проверяется метод ``TaskRepository.skip_processing_tasks``: атомарный
``UPDATE ... WHERE state='processing' ... RETURNING``, который выставляет
``retry_count`` сразу в порог (без лестницы повторов) и обнуляет
``next_retry_at``. Реальная БД не нужна: сессия и её результат замоканы, а
сам SQL разбирается через компиляцию под диалект PostgreSQL.
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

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


class TestSkipProcessingTasks:
    """Тесты TaskRepository.skip_processing_tasks."""

    async def test_returns_document_id_and_call_type(self):
        """Возвращаются задача, документ и тип вызова — они нужны для журнала."""
        # Arrange
        task_id = uuid4()
        repository, mock_session = _make_repository(
            [(task_id, "01981323-718c-7683-86fb-a347ea3cc3cf", "fill_rag_generic_document")]
        )

        # Act
        result = await repository.skip_processing_tasks(max_attempts=12)

        # Assert
        assert result == [
            {
                "task_id": task_id,
                "document_id": "01981323-718c-7683-86fb-a347ea3cc3cf",
                "call_type": "fill_rag_generic_document",
            }
        ]
        mock_session.flush.assert_awaited_once()

    async def test_task_becomes_permanent_without_retry(self):
        """Задача снимается сразу исчерпанной: повторов не назначается."""
        # Arrange
        task_id = uuid4()
        repository, mock_session = _make_repository([(task_id, "doc-1", "fill_rag_ocr")])

        # Act
        await repository.skip_processing_tasks(max_attempts=12)

        # Assert
        compiled = _captured_statement(mock_session).compile(
            dialect=postgresql.dialect()
        )
        params = compiled.params

        assert params["state"] == State.ERROR.value
        assert params["retry_count"] == 12
        assert params["next_retry_at"] is None
        assert "next_retry_at" in str(compiled)

    async def test_statement_targets_only_processing_state(self):
        """Изменяются только задачи в processing — живую работу не трогаем."""
        # Arrange
        repository, mock_session = _make_repository([])

        # Act
        await repository.skip_processing_tasks(max_attempts=12)

        # Assert
        compiled = _captured_statement(mock_session).compile(
            dialect=postgresql.dialect()
        )
        assert compiled.params["state_1"] == State.PROCESSING.value
        assert "RETURNING" in str(compiled)

    async def test_point_mode_filters_by_task_id(self):
        """Точечный режим добавляет фильтр по id."""
        # Arrange
        task_id = uuid4()
        repository, mock_session = _make_repository([])

        # Act
        await repository.skip_processing_tasks(max_attempts=12, task_id=task_id)

        # Assert
        compiled = _captured_statement(mock_session).compile(
            dialect=postgresql.dialect()
        )
        assert task_id in compiled.params.values()

    async def test_empty_processing_returns_empty_list(self):
        """Пустой processing — пустой результат, без исключений."""
        # Arrange
        repository, _ = _make_repository([])

        # Act
        result = await repository.skip_processing_tasks(max_attempts=12)

        # Assert
        assert result == []
