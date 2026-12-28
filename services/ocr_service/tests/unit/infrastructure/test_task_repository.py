"""
Unit-тесты для TaskRepository (infrastructure layer).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4
from datetime import datetime, timezone

from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.infrastructure.persistence.models.task_model import TaskModel
from app.domain.entities.task import Task
from app.domain.enums.state import State
from app.domain.enums.call_type import CallType


class TestTaskRepository:
    """Тесты для TaskRepository."""

    @staticmethod
    def _nested_cm():
        """Асинхронный контекстный менеджер SAVEPOINT-заглушка."""
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _cm():
            yield

        return _cm()

    async def test_add_task_success(self):
        """Успешное создание задачи."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.flush = AsyncMock()
        mock_session.refresh = AsyncMock()
        mock_session.begin_nested = MagicMock(side_effect=self._nested_cm)

        repository = TaskRepository(session=mock_session)
        repository._get_active_task = AsyncMock(return_value=None)

        # Создаём mock задачу
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        mock_task = MagicMock(spec=TaskModel)
        mock_task.id = task_id
        mock_task.document_id = "doc-123"
        mock_task.document_type = "contract"
        mock_task.state = "waiting"
        mock_task.retry_count = 0
        mock_task.base64_document = [{"base64": "page1"}]
        mock_task.call_type = "ocr"
        mock_task.metadata_ = None
        mock_task.created_at = now
        mock_task.updated_at = now

        # Патчим создание TaskModel
        import app.infrastructure.persistence.repositories.task_repository as task_repo_module
        original_task_model = task_repo_module.TaskModel

        def mock_task_model_factory(**kwargs):
            return mock_task

        task_repo_module.TaskModel = mock_task_model_factory

        try:
            # Act
            result = await repository.add_task(
                document_id="doc-123",
                base64_document=["page1"],
                document_type="contract",
            )

            # Assert
            assert isinstance(result, Task)
            assert result.document_id == "doc-123"
            assert result.state == State.WAITING
            mock_session.add.assert_called_once()
            mock_session.flush.assert_called_once()
            mock_session.refresh.assert_called_once()
        finally:
            task_repo_module.TaskModel = original_task_model

    async def test_add_task_database_error_rollback(self):
        """Ошибка БД при создании задачи вызывает откат транзакции."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.flush = AsyncMock(side_effect=Exception("Database error"))
        mock_session.rollback = AsyncMock()
        mock_session.begin_nested = MagicMock(side_effect=self._nested_cm)

        repository = TaskRepository(session=mock_session)
        repository._get_active_task = AsyncMock(return_value=None)

        # Act & Assert
        with pytest.raises(Exception, match="Database error"):
            await repository.add_task(document_id="doc-123")

        mock_session.rollback.assert_called_once()

    async def test_add_task_returns_existing_active_task(self):
        """Если активная задача уже есть, новая не создаётся."""
        # Arrange
        mock_session = AsyncMock()
        repository = TaskRepository(session=mock_session)

        existing_model = MagicMock(spec=TaskModel)
        existing_model.id = uuid4()
        existing_model.document_id = "doc-123"
        existing_model.document_type = "contract"
        existing_model.state = "waiting"
        existing_model.retry_count = 0
        existing_model.base64_document = None
        existing_model.call_type = "ocr"
        existing_model.metadata_ = None
        existing_model.created_at = datetime.now(timezone.utc)
        existing_model.updated_at = datetime.now(timezone.utc)
        existing_model.next_retry_at = None
        repository._get_active_task = AsyncMock(return_value=existing_model)

        # Act
        result = await repository.add_task(document_id="doc-123")

        # Assert
        assert result.id == existing_model.id
        mock_session.add.assert_not_called()
        mock_session.flush.assert_not_called()

    async def test_add_task_race_integrity_error_returns_existing(self):
        """Гонка постановщиков: IntegrityError возвращает уже созданную задачу."""
        from sqlalchemy.exc import IntegrityError

        # Arrange
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.flush = AsyncMock(
            side_effect=IntegrityError("INSERT", {}, Exception("duplicate key"))
        )
        mock_session.refresh = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.begin_nested = MagicMock(side_effect=self._nested_cm)

        repository = TaskRepository(session=mock_session)

        existing_model = MagicMock(spec=TaskModel)
        existing_model.id = uuid4()
        existing_model.document_id = "doc-123"
        existing_model.document_type = None
        existing_model.state = "waiting"
        existing_model.retry_count = 0
        existing_model.base64_document = None
        existing_model.call_type = "ocr"
        existing_model.metadata_ = None
        existing_model.created_at = datetime.now(timezone.utc)
        existing_model.updated_at = datetime.now(timezone.utc)
        existing_model.next_retry_at = None
        # Первый вызов (предпроверка) — пусто, второй (после гонки) — есть задача.
        repository._get_active_task = AsyncMock(side_effect=[None, existing_model])

        # Act
        result = await repository.add_task(document_id="doc-123")

        # Assert
        assert result.id == existing_model.id
        assert repository._get_active_task.await_count == 2

    async def test_get_task_by_id_success(self):
        """Успешное получение задачи по ID."""
        # Arrange
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_session.execute = AsyncMock(return_value=mock_result)

        task_id = uuid4()
        now = datetime.now(timezone.utc)
        mock_task_model = MagicMock(spec=TaskModel)
        mock_task_model.id = task_id
        mock_task_model.document_id = "doc-123"
        mock_task_model.document_type = "contract"
        mock_task_model.state = "waiting"
        mock_task_model.retry_count = 0
        mock_task_model.base64_document = [{"base64": "page1"}]
        mock_task_model.call_type = "ocr"
        mock_task_model.metadata_ = None
        mock_task_model.created_at = now
        mock_task_model.updated_at = now

        mock_result.scalar_one_or_none.return_value = mock_task_model

        repository = TaskRepository(session=mock_session)

        # Act
        result = await repository.get_task_by_id(task_id)

        # Assert
        assert result is not None
        assert isinstance(result, Task)
        assert result.id == task_id
        assert result.document_id == "doc-123"

    async def test_get_task_by_id_not_found(self):
        """Задача не найдена возвращает None."""
        # Arrange
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_result.scalar_one_or_none.return_value = None

        repository = TaskRepository(session=mock_session)
        task_id = uuid4()

        # Act
        result = await repository.get_task_by_id(task_id)

        # Assert
        assert result is None

    async def test_get_tasks_by_state_success(self):
        """Успешное получение списка задач по состоянию."""
        # Arrange
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_session.execute = AsyncMock(return_value=mock_result)

        task_id = uuid4()
        now = datetime.now(timezone.utc)
        mock_task_model = MagicMock(spec=TaskModel)
        mock_task_model.id = task_id
        mock_task_model.document_id = "doc-123"
        mock_task_model.document_type = "contract"
        mock_task_model.state = "waiting"
        mock_task_model.retry_count = 0
        mock_task_model.base64_document = None
        mock_task_model.call_type = "ocr"
        mock_task_model.metadata_ = None
        mock_task_model.created_at = now
        mock_task_model.updated_at = now

        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_task_model]
        mock_result.scalars.return_value = mock_scalars

        repository = TaskRepository(session=mock_session)

        # Act
        result = await repository.get_tasks_by_state(State.WAITING, limit=10)

        # Assert
        assert len(result) == 1
        assert isinstance(result[0], Task)
        assert result[0].state == State.WAITING

    async def test_update_task_state_success(self):
        """Успешное обновление состояния задачи."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.flush = AsyncMock()

        task_id = uuid4()
        now = datetime.now(timezone.utc)
        mock_task_model = MagicMock(spec=TaskModel)
        mock_task_model.id = task_id
        mock_task_model.document_id = "doc-123"
        mock_task_model.document_type = "contract"
        mock_task_model.state = "completed"
        mock_task_model.retry_count = 0
        mock_task_model.base64_document = None
        mock_task_model.call_type = "ocr"
        mock_task_model.metadata_ = None
        mock_task_model.created_at = now
        mock_task_model.updated_at = now

        # Патчим get_task_by_id
        repository = TaskRepository(session=mock_session)
        repository.get_task_by_id = AsyncMock(return_value=Task(
            id=task_id,
            document_id="doc-123",
            state=State.COMPLETED,
            created_at=now,
            updated_at=now,
        ))

        # Act
        result = await repository.update_task_state(task_id, State.COMPLETED)

        # Assert
        assert result is not None
        assert result.state == State.COMPLETED
        mock_session.execute.assert_called_once()
        mock_session.flush.assert_called_once()

    async def test_remove_task_success(self):
        """Успешное удаление задачи."""
        # Arrange
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.rowcount = 1
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.flush = AsyncMock()

        repository = TaskRepository(session=mock_session)
        task_id = uuid4()

        # Act
        result = await repository.remove_task(task_id)

        # Assert
        assert result is True
        mock_session.execute.assert_called_once()
        mock_session.flush.assert_called_once()

    async def test_remove_task_not_found(self):
        """Удаление несуществующей задачи возвращает False."""
        # Arrange
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.rowcount = 0
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.flush = AsyncMock()

        repository = TaskRepository(session=mock_session)
        task_id = uuid4()

        # Act
        result = await repository.remove_task(task_id)

        # Assert
        assert result is False

    def test_sheets_to_jsonb_conversion(self):
        """Конвертация списка base64 в JSONB формат."""
        # Arrange
        sheets = ["base64_page1", "base64_page2"]

        # Act
        result = TaskRepository._sheets_to_jsonb(sheets)

        # Assert
        assert result == [{"base64": "base64_page1"}, {"base64": "base64_page2"}]

    def test_sheets_to_jsonb_none_input(self):
        """Конвертация None возвращает None."""
        # Act
        result = TaskRepository._sheets_to_jsonb(None)

        # Assert
        assert result is None

    def test_jsonb_to_sheets_conversion(self):
        """Конвертация JSONB обратно в список base64."""
        # Arrange
        jsonb_data = [{"base64": "page1"}, {"base64": "page2"}]

        # Act
        result = TaskRepository._jsonb_to_sheets(jsonb_data)

        # Assert
        assert result == ["page1", "page2"]

    def test_jsonb_to_sheets_empty_input(self):
        """Конвертация пустого списка возвращает пустой список."""
        # Act
        result = TaskRepository._jsonb_to_sheets([])

        # Assert
        assert result == []

    def test_jsonb_to_sheets_none_input(self):
        """Конвертация None возвращает пустой список."""
        # Act
        result = TaskRepository._jsonb_to_sheets(None)

        # Assert
        assert result == []
