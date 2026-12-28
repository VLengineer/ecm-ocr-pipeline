"""Unit-тесты ODT-поддержки конвертера документов.

ODT — Word-совместимый формат: это ZIP-архив со служебной записью
``mimetype`` = ``application/vnd.oasis.opendocument.text``. Без явной пробы
такой файл определялся «по остаточному принципу» — как ZIP, который не разобрал
python-docx, — и получал расширение ``.docx``, поэтому конвертация зависела от
того, угадает ли LibreOffice формат по содержимому вместо расширения.

Проверяется:
* определение ODT по записи ``mimetype`` и отличие от DOCX/XLSX;
* ODT идёт Word-путём (``DocumentType.WORD``), а не PDF-fallback;
* LibreOffice получает временный файл с расширением ``.odt``;
* ``DocumentConvertUseCase`` для ODT отдаёт ``document_type="word"``;
* лимиты архива (zip-bomb) продолжают пробрасываться.
"""

from __future__ import annotations

import base64
import io
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.infrastructure.converters.document_converter import (
    MAX_XLSX_ARCHIVE_ENTRIES,
    DocumentConverter,
    DocumentType,
)
from app.infrastructure.converters.document_format import (
    ODT_EXTENSION,
    ODT_MIMETYPE,
    ODT_MIMETYPE_PATH,
    is_odt_bytes,
)

#: mimetype таблицы ODF — тот же архив, другой документ.
ODS_MIMETYPE = b"application/vnd.oasis.opendocument.spreadsheet"


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    """Собирает ZIP-архив; запись ``mimetype`` хранится без сжатия, как в ODF."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            compress = (
                zipfile.ZIP_STORED if name == ODT_MIMETYPE_PATH else zipfile.ZIP_DEFLATED
            )
            archive.writestr(name, payload, compress_type=compress)
    return buffer.getvalue()


def _odt_bytes(mimetype: bytes = ODT_MIMETYPE) -> bytes:
    """Минимальный ODT: служебная запись mimetype и содержимое."""
    return _zip_bytes(
        [
            (ODT_MIMETYPE_PATH, mimetype),
            ("content.xml", b"<office:document-content/>"),
            ("META-INF/manifest.xml", b"<manifest/>"),
        ]
    )


def _b64(payload: bytes) -> str:
    """Кодирует байты в base64."""
    return base64.b64encode(payload).decode("ascii")


class TestDetectOdt:
    """Определение типа ODT по содержимому."""

    def test_odt_mimetype_detected_as_word(self):
        """ZIP с mimetype текстового ODF идёт Word-путём (LibreOffice)."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(_odt_bytes())) is DocumentType.WORD

    def test_odt_probe_matches_odt_archive(self):
        """Проба ODT срабатывает на архив с нужным mimetype."""
        assert is_odt_bytes(_odt_bytes()) is True

    def test_text_mimetype_with_trailing_newline_is_odt(self):
        """Хвостовой перевод строки в mimetype не мешает определению."""
        payload = _odt_bytes(ODT_MIMETYPE + b"\n")

        assert is_odt_bytes(payload) is True

    def test_spreadsheet_mimetype_is_not_odt(self):
        """Табличный ODF (ODS) не подменяется текстовым форматом."""
        payload = _odt_bytes(ODS_MIMETYPE)

        assert is_odt_bytes(payload) is False

    def test_xlsx_zip_is_not_odt(self):
        """XLSX — тоже ZIP, но не ODT."""
        payload = _zip_bytes([("xl/workbook.xml", b"<workbook/>")])

        assert is_odt_bytes(payload) is False

    def test_zip_without_mimetype_is_not_odt(self):
        """DOCX (ZIP без mimetype) не считается ODT."""
        payload = _zip_bytes([("word/document.xml", b"<document/>")])

        assert is_odt_bytes(payload) is False

    def test_non_zip_is_not_odt(self):
        """Не-ZIP содержимое не считается ODT."""
        assert is_odt_bytes(b"%PDF-1.7 fake") is False

    def test_zip_bomb_limits_are_propagated(self):
        """Превышение лимитов архива поднимает ``ValueError`` (маршрут → 400)."""
        entries = [(ODT_MIMETYPE_PATH, ODT_MIMETYPE)]
        entries += [(f"part{i}.xml", b"<x/>") for i in range(MAX_XLSX_ARCHIVE_ENTRIES + 5)]

        with pytest.raises(ValueError):
            is_odt_bytes(_zip_bytes(entries))


class TestOdtConvertSuffix:
    """LibreOffice должен получать файл с расширением ``.odt``."""

    def test_odt_suffix_passed_to_libreoffice(self, tmp_path, monkeypatch):
        """Для ODT временный файл создаётся как ``document.odt``."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            captured["cmd"] = args[0]
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter()

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            # PDF не создан → RuntimeError, но команда уже зафиксирована.
            with pytest.raises(RuntimeError, match="PDF файл не создан"):
                converter.convert_word_to_pdf(_b64(_odt_bytes()))

        assert captured["cmd"][-1].endswith(f"document.{ODT_EXTENSION}")

    def test_odt_payload_is_written_unchanged(self, tmp_path, monkeypatch):
        """Бинарный ODT пишется в временный файл без перекодирования."""
        import app.infrastructure.converters.document_converter as converter_module

        payload = _odt_bytes()
        captured: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            captured["written"] = Path(args[0][-1]).read_bytes()
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter()

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            with pytest.raises(RuntimeError):
                converter.convert_word_to_pdf(_b64(payload))

        assert captured["written"] == payload


class TestOdtConvertUseCase:
    """ODT в ``DocumentConvertUseCase`` идёт Word-веткой → страницы-изображения."""

    def test_odt_returns_word_document_type(self, monkeypatch):
        """Use case отдаёт ``document_type="word"`` и base64-страницы."""
        converter = DocumentConverter()
        calls: dict[str, str] = {}

        def _fake_word_to_pdf(self, base64_data: str) -> str:
            calls["word_to_pdf"] = base64_data
            return _b64(b"%PDF-1.7 converted")

        def _fake_pdf_to_images(self, base64_data: str) -> list[str]:
            calls["pdf_to_images"] = base64_data
            return ["page-1"]

        monkeypatch.setattr(DocumentConverter, "convert_word_to_pdf", _fake_word_to_pdf)
        monkeypatch.setattr(DocumentConverter, "convert_pdf_to_images", _fake_pdf_to_images)

        result = _run(DocumentConvertUseCase(converter).execute(_b64(_odt_bytes())))

        assert result["document_type"] == DocumentType.WORD.value
        assert result["document_sheets"] == ["page-1"]
        assert "word_to_pdf" in calls and "pdf_to_images" in calls


def _run(coro):
    """Прогоняет корутину use case'а без pytest-asyncio."""
    import asyncio

    return asyncio.run(coro)
