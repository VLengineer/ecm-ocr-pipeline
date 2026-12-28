"""
Document converter.

Инфраструктурный слой: конвертер документов для определения типа
и преобразования между форматами (Word, RTF, ODT, TXT, PDF, изображения,
XLSX, base64).

Определение типа и выбор расширения для LibreOffice живут в
:mod:`app.infrastructure.converters.document_format` — там реестр форматов,
который расширяется одной записью.
"""

import base64
import io
import logging
import os
import shutil
import subprocess
import tempfile
import zipfile
from datetime import date, datetime
from typing import Any, List

import fitz  # PyMuPDF

from app.core.config import settings
from app.domain.enums.document_type import DocumentType
from app.infrastructure.converters.document_format import (
    MAX_ARCHIVE_ENTRIES,
    MAX_MEMBER_UNCOMPRESSED_BYTES,
    MAX_TOTAL_UNCOMPRESSED_BYTES,
    RTF_EXTENSION,
    RTF_SIGNATURE,
    XLSX_WORKBOOK_PATH,
    resolve_document_format,
    verify_zip_limits,
)

logger = logging.getLogger(__name__)

#: ``DocumentType`` реэкспортируется для обратной совместимости: раньше enum
#: жил здесь, теперь — в домене (``app.domain.enums.document_type``).
__all__ = [
    "DocumentConverter",
    "DocumentType",
    "MAX_XLSX_TEXT_CHARS",
    "MAX_XLSX_ARCHIVE_ENTRIES",
    "MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES",
    "MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES",
    "XLSX_SHEET_HEADER",
    "XLSX_WORKBOOK_PATH",
]

#: Заголовок листа в извлечённом тексте xlsx.
XLSX_SHEET_HEADER = "### Лист: "

#: Предел длины текста, который возвращает ``/api/v1/convert`` для xlsx.
#: Совпадает с ``MAX_TEXT_SIZE`` векторизации: более длинный текст всё равно
#: будет отклонён на ``/api/v1/vectors``, поэтому режем предсказуемо здесь и
#: логируем факт обрезки.
MAX_XLSX_TEXT_CHARS = 1_000_000

# Обратная совместимость: лимиты архива переехали в ``document_format`` вместе
# с пробами форматов (xlsx и odt — тоже ZIP-архивы).
MAX_XLSX_ARCHIVE_ENTRIES = MAX_ARCHIVE_ENTRIES
MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES = MAX_MEMBER_UNCOMPRESSED_BYTES
MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES = MAX_TOTAL_UNCOMPRESSED_BYTES


class DocumentConverter:
    """Конвертер документов: определение типа и конвертация форматов."""

    # DPI для рендеринга PDF в изображения
    PDF_RENDER_DPI = 2.0  # 2x zoom для лучшего качества

    def __init__(self, conversion_timeout_sec: int | None = None) -> None:
        """Инициализация конвертера.

        Args:
            conversion_timeout_sec: Таймаут конвертации LibreOffice в секундах;
                по умолчанию берётся из ``settings.conversion_timeout_sec``.
        """
        self._conversion_timeout_sec = (
            conversion_timeout_sec
            if conversion_timeout_sec is not None
            else settings.conversion_timeout_sec
        )

    def _clean_base64(self, base64_data: str) -> str:
        """
        Очищает base64 строку от префиксов data URI.

        Args:
            base64_data: Base64 строка, возможно с префиксом data URI

        Returns:
            str: Очищенная base64 строка
        """
        # Удаляем префикс data URI, если он есть
        # Пример: data:application/pdf;base64,
        if base64_data.startswith('data:'):
            # Ищем запятую, после которой идут данные
            comma_index = base64_data.find(',')
            if comma_index != -1:
                base64_data = base64_data[comma_index + 1:]
                logger.debug("Удален префикс data URI из base64")

        return base64_data

    def detect_document_type(self, base64_data: str) -> DocumentType:
        """
        Определяет тип документа по содержимому.

        Args:
            base64_data: Base64 закодированные данные документа

        Returns:
            DocumentType: Тип документа (word, pdf, image, xlsx).
            Word-совместимые форматы (docx, старый ``doc``, RTF, ODT, TXT)
            относятся к ``word`` — их конвертирует LibreOffice.
        """
        # Невалидный base64 не должен ронять определение типа: как и раньше,
        # считаем такой документ PDF (решение о валидности принимает конвертер).
        try:
            cleaned_base64 = self._clean_base64(base64_data)
            file_bytes = base64.b64decode(cleaned_base64)
        except Exception as e:
            logger.error(f"Ошибка декодирования base64 при определении типа: {e}")
            return DocumentType.PDF

        try:
            # Логируем первые байты для диагностики
            logger.debug(f"Первые байты документа: {file_bytes[:10].hex()}")

            document_format = resolve_document_format(file_bytes)
            logger.info("Определён тип: %s", document_format.name)
            return document_format.document_type

        except ValueError:
            # Лимиты zip-bomb из проб архива пробрасываем: маршрут вернёт
            # 400 с общим сообщением.
            raise
        except Exception as e:
            logger.error(f"Ошибка определения типа документа: {e}")
            return DocumentType.PDF

    def extract_xlsx_text(self, base64_data: str) -> str:
        """Извлекает текст из всех листов XLSX-книги.

        Формат результата: блоки листов, разделённые пустой строкой; блок
        начинается заголовком ``### Лист: <name>``, строки — через табуляцию
        между ячейками, строки — через перевод строки. Полностью пустые строки
        и листы без текста пропускаются. Пустая книга даёт пустую строку — это
        не ошибка (векторизация сама считает пустой текст проиндексированным
        с ``chunks_count = 0``).

        Аргументы:
            base64_data: Книга XLSX, закодированная в base64 (допускается
                префикс data URI).

        Returns:
            str: Текст всех листов книги.

        Raises:
            ValueError: Если файл не является корректной книгой XLSX или
                не удалось прочитать его содержимое.
            RuntimeError: Если в окружении не установлен ``openpyxl``.
        """
        try:
            from openpyxl import load_workbook
        except ImportError as error:  # pragma: no cover — проверяется в окружении
            raise RuntimeError(
                "Для извлечения текста XLSX требуется openpyxl "
                "(добавьте пакет в requirement.txt и пересоберите образ)"
            ) from error

        try:
            file_bytes = base64.b64decode(self._clean_base64(base64_data))
        except (ValueError, TypeError) as error:
            logger.warning("Некорректный base64 для XLSX: %s", error)
            raise ValueError("Invalid document") from error
        logger.info(f"Извлечение текста XLSX: размер={len(file_bytes)} байт")

        # Проверяем лимиты архива до распаковки openpyxl (защита от zip-bomb).
        try:
            verify_zip_limits(file_bytes)
        except ValueError:
            raise
        except (zipfile.BadZipFile, OSError) as error:
            logger.warning("XLSX не является корректным ZIP-архивом: %s", error)
            raise ValueError("Invalid document") from error

        try:
            workbook = load_workbook(
                io.BytesIO(file_bytes),
                read_only=True,
                data_only=True,
            )
        except Exception as error:
            logger.warning("Не удалось открыть книгу XLSX: %s", error)
            raise ValueError("Invalid document") from error

        try:
            sheet_blocks: list[str] = []
            for sheet in workbook.worksheets:
                rows_text: list[str] = []
                for row in sheet.iter_rows(values_only=True):
                    cells = [_xlsx_cell_to_text(value) for value in row]
                    # Хвостовые пустые ячейки не несут текста, но табуляция
                    # после них создаёт шум в чанках.
                    while cells and cells[-1] == "":
                        cells.pop()
                    if not any(cells):
                        continue
                    rows_text.append("\t".join(cells))
                if not rows_text:
                    continue
                sheet_blocks.append(
                    f"{XLSX_SHEET_HEADER}{sheet.title}\n" + "\n".join(rows_text)
                )
        finally:
            workbook.close()

        if not sheet_blocks:
            logger.info("XLSX не содержит текста (пустая книга)")
            return ""

        text = "\n\n".join(sheet_blocks)
        if len(text) > MAX_XLSX_TEXT_CHARS:
            logger.warning(
                "Текст XLSX обрезан до %d символов (было %d)",
                MAX_XLSX_TEXT_CHARS,
                len(text),
            )
            text = text[:MAX_XLSX_TEXT_CHARS]
        logger.info(
            "Текст XLSX извлечён: листов=%d, символов=%d",
            len(sheet_blocks),
            len(text),
        )
        return text

    def convert_word_to_pdf(self, base64_data: str) -> str:
        """
        Конвертирует Word документ в PDF через LibreOffice.

        Args:
            base64_data: Base64 закодированный Word документ

        Returns:
            str: Base64 закодированный PDF документ

        Raises:
            RuntimeError: Если конвертация не удалась.
        """
        cleaned_base64 = self._clean_base64(base64_data)
        file_bytes = base64.b64decode(cleaned_base64)

        # Расширение временного файла выбирает фильтр LibreOffice, поэтому оно
        # должно совпадать с форматом: иначе конвертация даёт пустой PDF или
        # падает. XLSX тоже идёт этим путём (прямой OCR таблиц).
        # Пробы читают архивы, поэтому zip-bomb отклоняется здесь — до создания
        # temp-каталогов, когда чистить ещё нечего.
        document_format = resolve_document_format(file_bytes)
        file_suffix = document_format.file_suffix
        # Текстовые файлы LibreOffice читает в кодировке локали (C.UTF-8),
        # поэтому cp1251 нормализуется в UTF-8 — иначе получается mojibake.
        payload = document_format.normalize(file_bytes)
        logger.info(
            "Конвертация в PDF: формат=%s, размер=%d байт",
            document_format.name,
            len(payload),
        )

        temp_dir = tempfile.mkdtemp()
        lo_profile_dir = tempfile.mkdtemp(prefix="lo_profile_")
        temp_docx_path = os.path.join(temp_dir, f"document.{file_suffix}")

        try:
            with open(temp_docx_path, "wb") as temp_docx_file:
                temp_docx_file.write(payload)

            logger.info("Конвертация Word документа в PDF через LibreOffice")

            # Задаём временную HOME и профиль LibreOffice,
            # чтобы избежать ошибок прав в контейнере
            env = {**os.environ, "HOME": lo_profile_dir}

            try:
                result = subprocess.run(
                    [
                        "libreoffice",
                        "-env:UserInstallation=file:///" + lo_profile_dir.lstrip("/"),
                        "--headless",
                        "--convert-to",
                        "pdf",
                        "--outdir",
                        temp_dir,
                        temp_docx_path,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                    timeout=self._conversion_timeout_sec,
                )
            except subprocess.TimeoutExpired as timeout_error:
                # subprocess.run сам убивает дочерний процесс и ждёт его
                # завершения; temp-каталоги уберёт finally ниже.
                logger.error(
                    "Превышен таймаут конвертации LibreOffice (%d с): document_id=%s",
                    self._conversion_timeout_sec,
                    temp_docx_path,
                )
                raise RuntimeError(
                    "Превышен таймаут конвертации документа"
                ) from timeout_error

            if result.returncode != 0:
                error_message = (
                    f"LibreOffice завершился с кодом {result.returncode}. "
                    f"stdout: {result.stdout}, stderr: {result.stderr}"
                )
                logger.error(error_message)
                raise RuntimeError(error_message)

            pdf_path = os.path.join(temp_dir, "document.pdf")
            if not os.path.exists(pdf_path):
                error_message = (
                    f"PDF файл не создан. stdout: {result.stdout}, "
                    f"stderr: {result.stderr}"
                )
                logger.error(error_message)
                raise RuntimeError(error_message)

            with open(pdf_path, "rb") as pdf_file:
                pdf_bytes = pdf_file.read()

            logger.info(
                f"Word документ конвертирован в PDF: {len(pdf_bytes)} байт"
            )
            return base64.b64encode(pdf_bytes).decode("utf-8")

        finally:
            # Удаляем временные файлы и профиль LibreOffice; rmtree устойчив
            # к неполному набору файлов после таймаута/падения процесса.
            for label, directory in (
                ("Временные файлы LibreOffice", temp_dir),
                ("Временный профиль LibreOffice", lo_profile_dir),
            ):
                try:
                    shutil.rmtree(directory)
                    logger.debug("%s удалены", label)
                except FileNotFoundError:
                    logger.debug("%s уже отсутствуют", label)
                except Exception as cleanup_error:
                    logger.warning(
                        "Не удалось удалить %s: %s", label, cleanup_error
                    )

    def convert_pdf_to_images(self, base64_data: str) -> List[str]:
        """
        Конвертирует страницы PDF в изображения (base64).

        Args:
            base64_data: Base64 закодированный PDF документ

        Returns:
            List[str]: Список base64 закодированных изображений страниц
        """
        try:
            # Очищаем base64 от возможных префиксов
            cleaned_base64 = self._clean_base64(base64_data)
            file_bytes = base64.b64decode(cleaned_base64)

            # Логируем размер документа для диагностики
            logger.info(f"Размер PDF документа: {len(file_bytes)} байт")

            pdf_doc = fitz.Document(stream=file_bytes, filetype="pdf")
            logger.debug(
                f"PDF открыт: страниц={len(pdf_doc)}, "
                f"размер={len(file_bytes)} байт"
            )

            images_base64 = []
            try:
                for page_num in range(len(pdf_doc)):
                    page = pdf_doc[page_num]

                    # Рендерим страницу в изображение с высоким DPI
                    mat = fitz.Matrix(self.PDF_RENDER_DPI, self.PDF_RENDER_DPI)
                    pix = page.get_pixmap(matrix=mat)  # type: ignore[attr-defined]

                    # Конвертируем в PNG
                    img_bytes = pix.tobytes("png")
                    img_base64 = base64.b64encode(img_bytes).decode("utf-8")
                    images_base64.append(img_base64)

                    logger.debug(
                        f"Конвертирована страница {page_num + 1}/{len(pdf_doc)}, "
                        f"размер PNG={len(img_bytes)} байт"
                    )
            finally:
                # Гарантированно закрываем PDF даже при исключении,
                # иначе файловый дескриптор и буферы PyMuPDF не освобождаются
                pdf_doc.close()
                logger.debug("PDF документ закрыт")

            logger.info(
                f"PDF конвертирован в {len(images_base64)} изображений"
            )
            return images_base64

        except Exception as e:
            logger.error(f"Ошибка конвертации PDF в изображения: {e}")
            raise

    def convert_image_to_base64(self, image_bytes: bytes) -> str:
        """
        Конвертирует изображение в base64.

        Args:
            image_bytes: Байты изображения

        Returns:
            str: Base64 закодированное изображение
        """
        try:
            img_base64 = base64.b64encode(image_bytes).decode("utf-8")
            logger.debug("Изображение конвертировано в base64")
            return img_base64
        except Exception as e:
            logger.error(f"Ошибка конвертации изображения в base64: {e}")
            raise


def _xlsx_cell_to_text(value: Any) -> str:
    """Приводит значение ячейки XLSX к строке для склейки.

    ``None`` → пустая строка; целое число во ``float`` выводится без ``.0``;
    дата — в ISO-формате; переводы строк внутри ячейки заменяются пробелом,
    чтобы не ломать построчную структуру текста.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return " ".join(str(value).split())
