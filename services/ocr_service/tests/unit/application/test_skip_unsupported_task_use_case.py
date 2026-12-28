"""Unit-тесты SkipUnsupportedTaskUseCase.

Use case связывает две записи: задачу (снять без повтора) и журнал (пометить
``skipped``), чтобы сверка не поставила документ снова. Репозитории
подменяются AsyncMock: реальная БД не нужна.
"""

from unittest.mock import AsyncMock
from uuid import uuid4

from app.application.use_cases.skip_unsupported_task_use_case import (
    SkipUnsupportedTaskUseCase,
)
from app.domain.enums.skip_reason import SkipReason


DOCUMENT_ID = "01981323-718c-7683-86fb-a347ea3cc3cf"


def _make_use_case(
    tasks: list[dict] | None = None,
    journal_updated: bool = True,
) -> tuple[SkipUnsupportedTaskUseCase, AsyncMock, AsyncMock]:
    """Собирает use case с моками репозиториев задач и журнала."""
    task_repository = AsyncMock()
    task_repository.skip_processing_tasks = AsyncMock(
        return_value=tasks if tasks is not None else []
    )
    journal_repository = AsyncMock()
    journal_repository.mark_skipped = AsyncMock(return_value=journal_updated)

    use_case = SkipUnsupportedTaskUseCase(
        task_repository=task_repository,
        journal_repository=journal_repository,
        max_attempts=12,
    )
    return use_case, task_repository, journal_repository


class TestSkipUnsupportedTaskUseCase:
    """Тесты пропуска документа, который не является документом."""

    async def test_marks_journal_skipped_with_reason(self):
        """Документ помечается skipped с причиной unsupported_container."""
        # Arrange
        task_id = uuid4()
        use_case, _, journal_repository = _make_use_case(
            tasks=[{"task_id": task_id, "document_id": DOCUMENT_ID, "call_type": "fill_rag_generic_document"}]
        )

        # Act
        result = await use_case.execute()

        # Assert
        journal_repository.mark_skipped.assert_awaited_once_with(
            document_id=DOCUMENT_ID,
            reason=SkipReason.UNSUPPORTED_CONTAINER.value,
        )
        assert result[0]["journal_skipped"] is True

    async def test_task_is_removed_without_retry(self):
        """Задача снимается с порогом попыток — лестница повторов не идёт."""
        # Arrange
        use_case, task_repository, _ = _make_use_case(tasks=[])

        # Act
        await use_case.execute()

        # Assert
        task_repository.skip_processing_tasks.assert_awaited_once_with(
            max_attempts=12,
            task_id=None,
        )

    async def test_point_mode_passes_task_id(self):
        """Точечный режим прокидывает task_id в репозиторий."""
        # Arrange
        task_id = uuid4()
        use_case, task_repository, _ = _make_use_case(tasks=[])

        # Act
        await use_case.execute(task_id=task_id)

        # Assert
        task_repository.skip_processing_tasks.assert_awaited_once_with(
            max_attempts=12,
            task_id=task_id,
        )

    async def test_missing_journal_row_is_reported(self):
        """Отсутствие строки журнала помечается как аномалия, а не молчание."""
        # Arrange
        use_case, _, _ = _make_use_case(
            tasks=[{"task_id": uuid4(), "document_id": DOCUMENT_ID, "call_type": "ocr"}],
            journal_updated=False,
        )

        # Act
        result = await use_case.execute()

        # Assert
        assert result[0]["journal_skipped"] is False

    async def test_empty_processing_returns_empty_list(self):
        """Пустой processing — ничего не делаем, без исключений."""
        # Arrange
        use_case, _, journal_repository = _make_use_case(tasks=[])

        # Act
        result = await use_case.execute()

        # Assert
        assert result == []
        journal_repository.mark_skipped.assert_not_awaited()
