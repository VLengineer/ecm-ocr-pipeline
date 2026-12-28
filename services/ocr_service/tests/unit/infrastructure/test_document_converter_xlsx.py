"""
Unit-тесты XLSX-поддержки конвертера документов.

Проверяется:
* определение типа XLSX по содержимому ZIP-архива (наличие ``xl/workbook.xml``)
  и отличие от DOCX, который тоже ZIP;
* извлечение текста всех листов через openpyxl в формате
  ``### Лист: <name>`` + строки через табуляцию;
* пустая книга даёт пустой текст (не ошибка);
* ``DocumentConvertUseCase`` для XLSX возвращает ``document_type="xlsx"`` и
  ``document_sheets=[text]``.
"""

from __future__ import annotations

import base64
import io
import zipfile
from unittest.mock import MagicMock

import pytest

from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.infrastructure.converters.document_converter import (
    DocumentConverter,
    DocumentType,
    XLSX_SHEET_HEADER,
)


def _zip_bytes(entries: list[str]) -> bytes:
    """Собирает минимальный ZIP с заданными путями внутри."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in entries:
            archive.writestr(name, "<x/>")
    return buffer.getvalue()


def _b64(payload: bytes) -> str:
    """Кодирует байты в base64."""
    return base64.b64encode(payload).decode("ascii")


class TestDetectXlsx:
    """Определение типа XLSX по содержимому."""

    def test_zip_with_workbook_is_xlsx(self):
        """ZIP с ``xl/workbook.xml`` определяется как XLSX."""
        converter = DocumentConverter()
        payload = _zip_bytes(
            ["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"],
        )

        assert converter.detect_document_type(_b64(payload)) is DocumentType.XLSX

    def test_zip_without_workbook_is_not_xlsx(self):
        """ZIP без ``xl/workbook.xml`` (например, DOCX) не считается XLSX."""
        converter = DocumentConverter()
        payload = _zip_bytes(["[Content_Types].xml", "word/document.xml"])

        assert converter.detect_document_type(_b64(payload)) is DocumentType.WORD

    def test_data_uri_prefix_is_supported(self):
        """Префикс data URI не мешает определению XLSX."""
        converter = DocumentConverter()
        payload = _zip_bytes(["xl/workbook.xml"])
        data_uri = "data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64," + _b64(payload)

        assert converter.detect_document_type(data_uri) is DocumentType.XLSX

    def test_non_zip_is_not_xlsx(self):
        """Не-ZIP содержимое не определяется как XLSX."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"%PDF-1.4 fake")) is DocumentType.PDF


class TestExtractXlsxText:
    """Извлечение текста через openpyxl."""

    @staticmethod
    def _build_workbook(sheets: list[tuple[str, list[list[object]]]]) -> bytes:
        """Создаёт настоящую книгу XLSX через openpyxl."""
        openpyxl = pytest.importorskip("openpyxl")
        workbook = openpyxl.Workbook()
        for index, (name, rows) in enumerate(sheets):
            if index == 0:
                sheet = workbook.active
                sheet.title = name
            else:
                sheet = workbook.create_sheet(title=name)
            for row in rows:
                sheet.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue()

    def test_extracts_all_sheets_with_headers_and_tabs(self):
        """Текст всех листов: заголовки ``### Лист:``, ячейки через табуляцию."""
        payload = self._build_workbook(
            [
                ("Смета", [["№", "Статья", "Сумма"], [1, "Работы", 1000.5]]),
                ("КС-2", [["Позиция", "Кол-во"], ["Монтаж", 3]]),
            ]
        )
        converter = DocumentConverter()

        text = converter.extract_xlsx_text(_b64(payload))

        assert f"{XLSX_SHEET_HEADER}Смета" in text
        assert f"{XLSX_SHEET_HEADER}КС-2" in text
        assert "№\tСтатья\tСумма" in text
        assert "1\tРаботы\t1000.5" in text
        assert "Позиция\tКол-во" in text
        assert "Монтаж\t3" in text
        # Листы разделены пустой строкой, порядок сохранён.
        assert text.index("Смета") < text.index("КС-2")
        assert "\n\n### Лист: КС-2" in text

    def test_empty_workbook_returns_empty_text(self):
        """Пустая книга даёт пустую строку — это не ошибка."""
        payload = self._build_workbook([("Пусто", [])])
        converter = DocumentConverter()

        assert converter.extract_xlsx_text(_b64(payload)) == ""

    def test_empty_sheet_is_skipped(self):
        """Лист без текста не попадает в результат, заполненный — попадает."""
        payload = self._build_workbook(
            [
                ("Пусто", [[None, None]]),
                ("Данные", [["Цена"], [42]]),
            ]
        )
        converter = DocumentConverter()

        text = converter.extract_xlsx_text(_b64(payload))

        assert "### Лист: Пусто" not in text
        assert "### Лист: Данные" in text
        assert "Цена" in text
        assert "42" in text

    def test_broken_xlsx_raises_value_error(self):
        """Битый ZIP/книга даёт ValueError, а не молчаливый пустой текст."""
        converter = DocumentConverter()
        broken = _zip_bytes(["xl/workbook.xml"])  # workbook.xml невалиден

        with pytest.raises(ValueError):
            converter.extract_xlsx_text(_b64(broken))


class TestDocumentConvertUseCaseXlsx:
    """XLSX в ``/api/v1/convert``."""

    async def test_convert_xlsx_returns_text_sheet(self):
        """XLSX → document_type=xlsx, document_sheets=[текст]."""
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.XLSX
        mock_converter.extract_xlsx_text.return_value = "### Лист: Смета\n1\tРаботы"

        use_case = DocumentConvertUseCase(document_converter=mock_converter)

        result = await use_case.execute("xlsx_base64_data")

        mock_converter.extract_xlsx_text.assert_called_once_with("xlsx_base64_data")
        assert result["document_type"] == "xlsx"
        assert result["document_sheets"] == ["### Лист: Смета\n1\tРаботы"]

    async def test_convert_empty_xlsx_returns_empty_text(self):
        """Пустая книга возвращает пустой текст, не ошибку."""
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.XLSX
        mock_converter.extract_xlsx_text.return_value = ""

        use_case = DocumentConvertUseCase(document_converter=mock_converter)

        result = await use_case.execute("xlsx_base64_data")

        assert result["document_type"] == "xlsx"
        assert result["document_sheets"] == [""]
