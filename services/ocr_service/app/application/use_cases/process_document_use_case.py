"""
Process Document Use Case.

Бизнес-логика обработки и маршрутизации документов.
"""

import logging

from app.domain.ports.repositories import TaskRepositoryPort
from app.domain.ports.services import DocumentConverterPort
from app.domain.enums.document_type import DocumentType
from app.application.dto.requests import ProcessDocumentRequest
from app.application.dto.responses import ProcessDocumentResponse

logger = logging.getLogger(__name__)


class ProcessDocumentUseCase:
    """
    Use Case для обработки и маршрутизации документов.

    Определяет тип документа и направляет на соответствующую обработку:
    1. Определяет тип документа
    2. Конвертирует документ в изображения (unified pipeline)
    3. Создаёт задачу OCR с массивом страниц

    Атрибуты:
        _task_repository: Репозиторий для работы с задачами.
        _document_converter: Конвертер документов.
    """

    def __init__(
        self,
        task_repository: TaskRepositoryPort,
        document_converter: DocumentConverterPort,
    ) -> None:
        """
        Инициализация Use Case.

        Args:
            task_repository: Репозиторий задач (инъекция зависимости).
            document_converter: Конвертер документов (инъекция зависимости).
        """
        self._task_repository = task_repository
        self._document_converter = document_converter

    async def execute(self, request: ProcessDocumentRequest) -> ProcessDocumentResponse:
        """
        Выполняет обработку документа.

        Args:
            request: Запрос на обработку документа.

        Returns:
            ProcessDocumentResponse: Ответ о результате обработки.
        """
        try:
            document_id = request.document_id
            logger.info(f"Начало обработки документа: id={document_id}")

            # Определяем тип документа
            doc_type = self._document_converter.detect_document_type(request.document_base64)
            logger.info(f"Тип документа: {doc_type}")

            # Конвертируем документ в изображения по unified pipeline
            images_base64 = self._convert_to_images(doc_type, request.document_base64)
            logger.debug(
                f"Конвертация завершена: id={document_id}, "
                f"страниц={len(images_base64)}, "
                f"первый_размер={len(images_base64[0]) if images_base64 else 0}"
            )

            # Создаём задачу OCR
            task = await self._task_repository.add_task(
                document_id=document_id,
                base64_document=images_base64,
                document_type=request.document_type,
            )
            logger.info(
                f"Документ отправлен на OCR: id={document_id}, "
                f"страниц={len(images_base64)}"
            )

            logger.info(f"Документ успешно обработан: id={document_id}")

            return ProcessDocumentResponse(
                success=True,
                message=f"Документ успешно обработан и отправлен на OCR",
                task_id=task.id,
            )

        except Exception as e:
            logger.error(
                f"Ошибка обработки документа {request.document_id}: {e}"
            )
            return ProcessDocumentResponse(
                success=False,
                message=f"Ошибка обработки документа: {e}",
            )

    def _convert_to_images(
        self, doc_type: DocumentType, document_base64: str
    ) -> list[str]:
        """
        Конвертирует документ в список изображений base64.

        Args:
            doc_type: Тип документа
            document_base64: Документ в формате base64

        Returns:
            list[str]: Список base64 изображений страниц

        Raises:
            ValueError: Если тип документа не поддерживается
        """
        if doc_type in (DocumentType.WORD, DocumentType.XLSX):
            logger.info("Конвертация Word документа в изображения")
            pdf_base64 = self._document_converter.convert_word_to_pdf(document_base64)
            return self._document_converter.convert_pdf_to_images(pdf_base64)

        if doc_type == DocumentType.PDF:
            logger.info("Конвертация PDF документа в изображения")
            return self._document_converter.convert_pdf_to_images(document_base64)

        if doc_type == DocumentType.IMAGE:
            logger.info("Подготовка изображения для OCR")
            return [document_base64]

        raise ValueError(f"Неподдерживаемый тип документа: {doc_type}")
