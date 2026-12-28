"""
Эндпоинты для управления задачами OCR.
"""

import logging
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from app.presentation.api.deps import (
    get_current_user,
    get_document_vector_repository,
    get_n8n_client,
    get_task_repository,
)
from app.application.use_cases.skip_unsupported_task_use_case import (
    SkipUnsupportedTaskUseCase,
)
from app.infrastructure.persistence.repositories.document_vector_repository import (
    DocumentVectorRepository,
)
from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.infrastructure.external.n8n_client import N8nClient
from app.core.config import settings
from app.presentation.schemas.schemas import (
    CallbackResponse,
    FailedTaskInfo,
    OCRRequest,
    State,
    Task,
    TaskFailProcessingRequest,
    TaskFailProcessingResponse,
    SkippedTaskInfo,
    TaskSkipUnsupportedRequest,
    TaskSkipUnsupportedResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/tasks", tags=["Tasks"])

#: Безопасное сообщение об ошибке обработки задачи (без внутренних деталей).
TASK_PROCESSING_FAILED_DETAIL = "Task processing failed"


class DeleteTaskResponse(BaseModel):
    """Ответ при удалении задачи."""
    status: str
    task_id: str


@router.get(
    "",
    response_model=List[Task],
    status_code=status.HTTP_200_OK,
    summary="Получить список задач",
    description="Возвращает список задач с опциональным фильтром по состоянию. Требует JWT-авторизацию.",
)
async def get_tasks(
    state: Optional[State] = Query(None, description="Фильтр по состоянию задачи"),
    limit: int = Query(100, ge=1, le=1000, description="Максимальное количество задач"),
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> List[Task]:
    if state is not None:
        tasks = await task_repository.get_tasks_by_state(state, limit=limit)
    else:
        # Если state не указан, возвращаем все задачи (в production нужен отдельный метод)
        # Для простоты: получаем задачи во всех состояниях
        all_tasks = []
        for s in State:
            tasks_batch = await task_repository.get_tasks_by_state(s, limit=limit)
            all_tasks.extend(tasks_batch)
        tasks = all_tasks[:limit]

    return tasks


@router.get(
    "/queue",
    response_model=Task,
    status_code=status.HTTP_200_OK,
    summary="Получить следующую задачу из очереди",
    description="Возвращает следующую задачу в состоянии waiting (FIFO). Требует JWT-авторизацию.",
)
async def get_next_waiting_task(
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> Task:
    task = await task_repository.get_next_waiting_task()
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No waiting tasks in queue",
        )
    return task


@router.post(
    "/fail-processing",
    response_model=TaskFailProcessingResponse,
    status_code=status.HTTP_200_OK,
    summary="Снять зависшие задачи из processing (fail-callback из n8n)",
    description=(
        "Вызывается из n8n при падении workflow. Переводит все задачи в "
        "состоянии processing в error по лестнице попыток: retry_count + 1; "
        "пока попытки не исчерпаны, назначается повтор "
        "(next_retry_at = NOW() + TASK_FAIL_RETRY_DELAY_SEC), при исчерпании "
        "задача помечается окончательно проваленной (next_retry_at = NULL). "
        "Так снимается блокировка последовательной очереди, которая возникает, "
        "когда callback /complete уже не придёт. Если в теле передан task_id, "
        "обрабатывается только эта задача и только если она сейчас в "
        "processing (безопасный точечный вызов). Идемпотентен: пустой "
        "processing, неизвестный task_id или задача не в processing — 200 и "
        "failed_count=0. Требует JWT-авторизацию: n8n вызывает callback с "
        "заголовком Authorization: Bearer <токен>."
    ),
)
async def fail_processing_tasks(
    payload: TaskFailProcessingRequest | None = None,
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> TaskFailProcessingResponse:
    # reason не логируется: n8n может прислать в нём чувствительные данные
    # (фрагмент документа, URL с токеном и т.п.).
    logger.info(
        "Получен fail-callback из n8n: workflow_name=%s, execution_id=%s, failed_node=%s",
        payload.workflow_name if payload else None,
        payload.execution_id if payload else None,
        payload.failed_node if payload else None,
    )

    failed = await task_repository.fail_processing_tasks(
        max_attempts=settings.task_fail_max_attempts,
        retry_delay_sec=settings.task_fail_retry_delay_sec,
        task_id=payload.task_id if payload else None,
    )
    tasks = [
        FailedTaskInfo(
            task_id=row["task_id"],
            retry_count=row["retry_count"],
            permanent=row["permanent"],
            next_retry_at=row["next_retry_at"],
        )
        for row in failed
    ]

    for task in tasks:
        logger.warning(
            "Задача снята с очереди по fail-callback: task_id=%s, retry_count=%s, permanent=%s",
            task.task_id,
            task.retry_count,
            task.permanent,
        )

    return TaskFailProcessingResponse(failed_count=len(tasks), tasks=tasks)


@router.post(
    "/skip-unsupported",
    response_model=TaskSkipUnsupportedResponse,
    status_code=status.HTTP_200_OK,
    summary="Пропустить документ, который не является документом (callback из n8n)",
    description=(
        "Вызывается из n8n, когда POST /api/v1/convert ответил 415: в поле "
        "__file документа ELMA лежит архив (zip, rar, 7z) или медиафайл. "
        "Такой файл не станет документом ни при какой попытке, поэтому задача "
        "переводится в error с исчерпанными попытками (без лестницы повторов), "
        "а строка журнала — в skipped с причиной unsupported_container: сверка "
        "больше документ не поставит. Векторное хранилище не затрагивается. "
        "Идемпотентен: пустой processing или неизвестный task_id — 200 и "
        "skipped_count=0. Требует JWT-авторизацию."
    ),
)
async def skip_unsupported_tasks(
    payload: TaskSkipUnsupportedRequest | None = None,
    task_repository: TaskRepository = Depends(get_task_repository),
    journal_repository: DocumentVectorRepository = Depends(
        get_document_vector_repository
    ),
    current_user: dict = Depends(get_current_user),
) -> TaskSkipUnsupportedResponse:
    use_case = SkipUnsupportedTaskUseCase(
        task_repository=task_repository,
        journal_repository=journal_repository,
        max_attempts=settings.task_fail_max_attempts,
    )

    skipped = await use_case.execute(task_id=payload.task_id if payload else None)
    tasks = [
        SkippedTaskInfo(
            task_id=row["task_id"],
            document_id=row["document_id"],
            journal_skipped=row["journal_skipped"],
        )
        for row in skipped
    ]

    for task in tasks:
        logger.warning(
            "Документ пропущен как неподдерживаемый контейнер: "
            "task_id=%s, document_id=%s, journal_skipped=%s",
            task.task_id,
            task.document_id,
            task.journal_skipped,
        )

    return TaskSkipUnsupportedResponse(skipped_count=len(tasks), tasks=tasks)


@router.get(
    "/{task_id}",
    response_model=Task,
    status_code=status.HTTP_200_OK,
    summary="Получить задачу по ID",
    description="Возвращает задачу по её уникальному идентификатору. Требует JWT-авторизацию.",
)
async def get_task_by_id(
    task_id: UUID,
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> Task:
    task = await task_repository.get_task_by_id(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return task


@router.post(
    "/{task_id}/process",
    response_model=CallbackResponse,
    status_code=status.HTTP_200_OK,
    summary="Запустить обработку задачи",
    description=(
        "Запускает OCR обработку задачи: обновляет state на processing, "
        "отправляет OCR запрос в n8n, обновляет state на completed или error. "
        "Требует JWT-авторизацию."
    ),
)
async def process_task(
    task_id: UUID,
    task_repository: TaskRepository = Depends(get_task_repository),
    n8n_client: N8nClient = Depends(get_n8n_client),
    current_user: dict = Depends(get_current_user),
) -> CallbackResponse:
    # Получаем задачу
    task = await task_repository.get_task_by_id(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )

    try:
        # Обновляем состояние на processing
        await task_repository.update_task_state(task_id, State.PROCESSING)

        # Формируем OCR запрос
        ocr_request = OCRRequest(
            task_id=task.id,
            document_id=task.document_id,
            base64_document=task.base64_document,
        )

        # Отправляем в n8n
        await n8n_client.ocr_request(ocr_request.model_dump(mode="json"))

        # Обновляем состояние на completed
        updated_task = await task_repository.update_task_state(task_id, State.COMPLETED)

        logger.info(f"Task {task_id} processed successfully")

        return CallbackResponse(
            task_id=updated_task.id,
            state=updated_task.state,
            updated_at=updated_task.updated_at,
        )

    except Exception:
        logger.exception("Ошибка обработки задачи %s", task_id)
        # Обновляем состояние на error
        await task_repository.update_task_state(task_id, State.ERROR)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=TASK_PROCESSING_FAILED_DETAIL,
        )


@router.post(
    "/{task_id}/complete",
    response_model=CallbackResponse,
    status_code=status.HTTP_200_OK,
    summary="Завершить задачу (callback от n8n)",
    description=(
        "Обновляет состояние задачи на completed. "
        "Используется как callback от n8n после завершения OCR обработки. "
        "Требует JWT-авторизацию: n8n вызывает callback с заголовком "
        "Authorization: Bearer <токен>."
    ),
)
async def complete_task(
    task_id: UUID,
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> CallbackResponse:
    # Получаем задачу
    task = await task_repository.get_task_by_id(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )

    # Обновляем состояние на completed
    updated_task = await task_repository.update_task_state(task_id, State.COMPLETED)

    logger.info(f"Task {task_id} marked as completed via callback")

    return CallbackResponse(
        task_id=updated_task.id,
        state=updated_task.state,
        updated_at=updated_task.updated_at,
    )


@router.delete(
    "/{task_id}",
    response_model=DeleteTaskResponse,
    status_code=status.HTTP_200_OK,
    summary="Удалить задачу",
    description="Удаляет задачу по её уникальному идентификатору. Требует JWT-авторизацию.",
)
async def delete_task(
    task_id: UUID,
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> DeleteTaskResponse:
    deleted = await task_repository.remove_task(task_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return DeleteTaskResponse(status="deleted", task_id=str(task_id))
