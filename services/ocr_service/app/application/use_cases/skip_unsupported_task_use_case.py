"""Use case пропуска документов, которые не являются документами."""

import logging
from uuid import UUID

from app.domain.enums.skip_reason import SkipReason
from app.domain.ports.repositories import (
    DocumentVectorRepositoryPort,
    TaskRepositoryPort,
)

logger = logging.getLogger(__name__)


class SkipUnsupportedTaskUseCase:
    """Снимает задачу окончательно и помечает документ пропущенным.

    Вызывается из n8n, когда ``/api/v1/convert`` ответил 415: в ELMA у
    документа в поле ``__file`` лежит архив (zip, rar, 7z) или медиафайл.
    Конвертация такого файла невозможна в принципе, поэтому:

    * задача снимается с очереди без права на повтор — лестница повторов
      воркера не запускается;
    * строка журнала переводится в ``skipped``, иначе сверка поставит документ
      снова на следующей ночи (см. SYNC_CONTRACT.md §3).

    Векторное хранилище не затрагивается: неподдерживаемый документ до
    векторизации не доходит, а уже записанные векторы чужих документов трогать
    нельзя.
    """

    def __init__(
        self,
        task_repository: TaskRepositoryPort,
        journal_repository: DocumentVectorRepositoryPort,
        max_attempts: int,
    ) -> None:
        """
        Инициализация Use Case.

        Args:
            task_repository: Репозиторий задач.
            journal_repository: Репозиторий журнала индексации.
            max_attempts: Порог, при котором задача считается исчерпанной.
        """
        self._tasks = task_repository
        self._journal = journal_repository
        self._max_attempts = max_attempts

    async def execute(self, task_id: UUID | None = None) -> list[dict]:
        """
        Пропускает документ, снимая его задачу с очереди.

        Args:
            task_id: Точечный режим — только эта задача. Если None,
                обрабатываются все задачи в ``processing``.

        Returns:
            list[dict]: Снятые задачи с признаком ``journal_skipped``.
        """
        tasks = await self._tasks.skip_processing_tasks(
            max_attempts=self._max_attempts,
            task_id=task_id,
        )

        for task in tasks:
            task["journal_skipped"] = await self._journal.mark_skipped(
                document_id=task["document_id"],
                reason=SkipReason.UNSUPPORTED_CONTAINER.value,
            )
            if not task["journal_skipped"]:
                # Строку журнала создаёт сверка: если её нет, документ попадёт
                # в очередь снова. Это аномалия, о которой нужно знать.
                logger.warning(
                    "В журнале нет строки для document_id=%s — сверка может "
                    "поставить документ повторно",
                    task["document_id"],
                )

        return tasks
