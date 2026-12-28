"""
Document Convert Use Case.

Бизнес-логика конвертации документов.
"""

import base64
import logging

from app.domain.errors import UnsupportedContainerError
from app.domain.ports.services import DocumentConverterPort
from app.domain.enums.document_type import DocumentType

logger = logging.getLogger(__name__)


class DocumentConvertUseCase:
    """
    Use Case для конвертации документов в унифицированный формат.

    Определяет тип документа и конвертирует его:
    - Word → PDF (LibreOffice) → [base64_image_1, ...]
    - PDF → [base64_image_1, ...]
    - Изображение → [base64_image]
    - XLSX → извлечённый текст всех листов → [text]
    """

    def __init__(self, document_converter: DocumentConverterPort) -> None:
        """
        Инициализация Use Case.

        Args:
            document_converter: Конвертер документов.
        """
        self._document_converter = document_converter

    async def execute(self, document_base64: str) -> dict:
        """
        Конвертирует документ в унифицированный формат изображений.

        Args:
            document_base64: Base64 закодированный документ.

        Returns:
            dict: Словарь с ключами:
                - document_type (str): Тип документа.
                - document_sheets (list[str]): Массив страниц/листов в base64.

        Raises:
            ValueError: Если тип документа не поддерживается.
            Exception: Если произошла ошибка при конвертации.
        """
        try:
            document_type = self._document_converter.detect_document_type(document_base64)
            logger.info(f"Определён тип документа: {document_type.value}")

            if document_type == DocumentType.WORD:
                # Word → PDF (через LibreOffice) → изображения
                pdf_base64 = self._document_converter.convert_word_to_pdf(document_base64)
                page_images = self._pages_or_unsupported(
                    self._document_converter.convert_pdf_to_images(pdf_base64)
                )
                logger.info(
                    f"Word документ конвертирован в {len(page_images)} изображений"
                )
                return {
                    "document_type": document_type.value,
                    "document_sheets": page_images,
                }

            elif document_type == DocumentType.PDF:
                # PDF → изображения
                page_images = self._pages_or_unsupported(
                    self._document_converter.convert_pdf_to_images(document_base64)
                )
                logger.info(
                    f"PDF документ конвертирован в {len(page_images)} изображений"
                )
                return {
                    "document_type": document_type.value,
                    "document_sheets": page_images,
                }

            elif document_type == DocumentType.IMAGE:
                # Image → base64
                raw_bytes = base64.b64decode(
                    self._document_converter._clean_base64(document_base64)
                )
                image_base64 = self._document_converter.convert_image_to_base64(raw_bytes)
                logger.info("Изображение подготовлено для OCR")
                return {
                    "document_type": document_type.value,
                    "document_sheets": [image_base64],
                }

            elif document_type == DocumentType.XLSX:
                # XLSX → текст всех листов (без vision: таблицы читает openpyxl).
                # Пустая книга даёт пустой текст — это не ошибка.
                extracted_text = self._document_converter.extract_xlsx_text(document_base64)
                logger.info(
                    "XLSX конвертирован в текст: символов=%d",
                    len(extracted_text),
                )
                return {
                    "document_type": document_type.value,
                    "document_sheets": [extracted_text],
                }

            elif document_type == DocumentType.UNSUPPORTED:
                # Архив или медиафайл: конвертировать нечего. Повтор попытки
                # ничего не изменит — выше по стеку документ помечают
                # пропущенным, чтобы он не возвращался в очередь.
                raise UnsupportedContainerError(
                    "Файл не является документом: архив или медиафайл"
                )

            else:
                raise ValueError(f"Неподдерживаемый тип документа: {document_type}")

        except ValueError:
            raise
        except Exception as e:
            logger.error(f"Ошибка конвертации документа: {e}")
            raise

    @staticmethod
    def _pages_or_unsupported(page_images: list[str]) -> list[str]:
        """Проверяет, что конвертация дала хотя бы одну страницу.

        Пустой результат — не успех, хотя конвертер и не падает: n8n получает
        ответ 200 с пустым ``document_sheets``, ветка vision не выполняется ни
        на одном элементе, workflow завершается со статусом success и не зовёт
        ни ``/vectors``, ни ``/complete``. Задача остаётся в ``processing`` и
        блокирует очередь до реапера (4 часа). Живой случай 26.12.2026: файл
        без сигнатуры PDF дал 0 страниц, и prod простоял 4 часа, а после
        возврата задачи реапером встал на те же 4 часа снова.

        Повторять такую конвертацию бессмысленно: файл не документ для
        пайплайна, поэтому это тот же случай, что и архив, — пропуск.

        Args:
            page_images: Результат конвертации в изображения.

        Returns:
            list[str]: Тот же список, если он не пуст.

        Raises:
            UnsupportedContainerError: конвертация не дала ни одной страницы.
        """
        if not page_images:
            raise UnsupportedContainerError(
                "Конвертация не дала ни одной страницы: файл не является документом"
            )
        return page_images
