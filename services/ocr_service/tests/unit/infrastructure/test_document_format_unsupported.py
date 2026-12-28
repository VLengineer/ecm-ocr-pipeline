"""Unit-тесты распознавания контейнеров, которые не являются документами.

Живой случай 25.12.2026: сверка поставила в очередь 14 документов ELMA, у
которых в поле ``__file`` лежал архив (``.zip``/``.rar``/``.7z``) или видео
(``.mp4``). Конвертер определял ZIP как DOCX по одной сигнатуре ``PK\\x03\\x04``
и отдавал архив в LibreOffice — тот отвечал ``source file could not be loaded``,
``/api/v1/convert`` возвращал 500, и задача крутилась в лестнице повторов
воркера (до 12 попыток), потому что файл не станет документом никогда.

Проверяется:
* архив и медиафайл распознаются как ``DocumentType.UNSUPPORTED``;
* настоящий DOCX/XLSX/ODT по-прежнему опознаётся (ZIP сам по себе — не DOCX);
* проба опирается на содержимое, а не на имя файла.
"""

from __future__ import annotations

import base64
import io
import zipfile

from app.domain.enums.document_type import DocumentType
from app.infrastructure.converters.document_converter import DocumentConverter
from app.infrastructure.converters.document_format import (
    is_archive_or_media_bytes,
    is_plain_zip_bytes,
    resolve_document_format,
)


def _b64(payload: bytes) -> str:
    """Кодирует байты в base64."""
    return base64.b64encode(payload).decode("ascii")


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    """Собирает ZIP-архив из переданных записей."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


#: Реальный DOCX: OOXML-пакет со служебной записью ``word/document.xml``.
DOCX_BYTES = _zip_bytes(
    {"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w:document/>"}
)

#: Реальный XLSX: признак — ``xl/workbook.xml``.
XLSX_BYTES = _zip_bytes(
    {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}
)

#: Реальный ODT: служебная запись ``mimetype`` идёт первой и без сжатия.
ODT_BYTES = _zip_bytes(
    {
        "mimetype": b"application/vnd.oasis.opendocument.text",
        "content.xml": b"<office:document-content/>",
    }
)

#: Архив с документами внутри — именно так выглядели виновники из ELMA.
PLAIN_ZIP_BYTES = _zip_bytes({"АДПУ.pdf": b"%PDF-1.4", "Карта.jpg": b"\xff\xd8\xff"})

#: Видео WhatsApp из ELMA: ISO-BMFF, маркер ``ftyp`` стоит после длины блока.
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 32

#: RAR (v4) и 7z — вторая по частоте семья виновников.
RAR_BYTES = b"Rar!\x1a\x07\x00" + b"\x00" * 32
SEVEN_ZIP_BYTES = b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32


class TestArchiveAndMediaDetection:
    """Контейнеры, которые нельзя индексировать."""

    def test_plain_zip_is_archive(self):
        """ZIP без офисных записей — архив, а не документ Word."""
        assert resolve_document_format(PLAIN_ZIP_BYTES).document_type is DocumentType.UNSUPPORTED

    def test_rar_is_archive(self):
        """RAR не открывает ни LibreOffice, ни PyMuPDF."""
        assert resolve_document_format(RAR_BYTES).document_type is DocumentType.UNSUPPORTED

    def test_seven_zip_is_archive(self):
        """7z — тот же случай, что и RAR."""
        assert resolve_document_format(SEVEN_ZIP_BYTES).document_type is DocumentType.UNSUPPORTED

    def test_mp4_video_is_unsupported(self):
        """Видео распознаётся по маркеру ISO-BMFF, а не как PDF по умолчанию."""
        assert resolve_document_format(MP4_BYTES).document_type is DocumentType.UNSUPPORTED

    def test_detector_uses_content_not_name(self):
        """Имя файла роли не играет: ``/convert`` получает только base64."""
        converter = DocumentConverter()
        assert converter.detect_document_type(_b64(PLAIN_ZIP_BYTES)) is DocumentType.UNSUPPORTED

    def test_plain_zip_probe(self):
        """Слабая проба ZIP отвечает только по сигнатуре."""
        assert is_plain_zip_bytes(PLAIN_ZIP_BYTES) is True
        assert is_plain_zip_bytes(b"%PDF-1.4") is False

    def test_archive_or_media_probe_rejects_documents(self):
        """Документы не попадают в пробу архивов."""
        assert is_archive_or_media_bytes(RAR_BYTES) is True
        assert is_archive_or_media_bytes(b"%PDF-1.4") is False
        assert is_archive_or_media_bytes(b"{\\rtf1 plain}") is False


class TestSupportedFormatsStillDetected:
    """Регрессия: строгая проба DOCX не должна ломать офисные форматы."""

    def test_real_docx_is_word(self):
        """Настоящий OOXML-пакет по-прежнему Word."""
        assert resolve_document_format(DOCX_BYTES).document_type is DocumentType.WORD

    def test_real_xlsx_is_xlsx(self):
        """XLSX определяется раньше пробы DOCX и не съезжает в Word."""
        assert resolve_document_format(XLSX_BYTES).document_type is DocumentType.XLSX

    def test_real_odt_is_word(self):
        """ODT определяется по записи mimetype."""
        assert resolve_document_format(ODT_BYTES).document_type is DocumentType.WORD

    def test_zip_without_document_entry_is_not_word(self):
        """ZIP без ``word/document.xml`` не считается DOCX."""
        converter = DocumentConverter()
        assert converter.detect_document_type(_b64(PLAIN_ZIP_BYTES)) is not DocumentType.WORD
