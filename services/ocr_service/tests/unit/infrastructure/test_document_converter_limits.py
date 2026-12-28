"""Тесты защиты document_converter от zip-bomb и таймаута LibreOffice.

Сообщение о превышении лимитов архива общее (не только XLSX): те же лимиты
применяются к ODT — тоже ZIP-архиву.
"""

from __future__ import annotations

import base64
import io
import subprocess
import zipfile
from unittest.mock import patch

import pytest

from app.infrastructure.converters.document_converter import (
    MAX_XLSX_ARCHIVE_ENTRIES,
    MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES,
    MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES,
    DocumentConverter,
    DocumentType,
)
from app.infrastructure.converters.document_format import ARCHIVE_LIMIT_ERROR_MESSAGE


def _zip_with_sizes(
    entries: list[tuple[str, int]],
    *,
    compresslevel: int = 9,
) -> bytes:
    """Собирает ZIP, где каждый член — ``size`` нулевых байт (сильно сжимается)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel
    ) as archive:
        for name, size in entries:
            archive.writestr(name, b"\0" * size)
    return buffer.getvalue()


def _b64(payload: bytes) -> str:
    return base64.b64encode(payload).decode("ascii")


class TestXlsxZipBombLimits:
    """Лимиты распаковки XLSX (zip-bomb / decompression bomb)."""

    def test_too_many_entries_rejected(self):
        """Слишком много файлов в архиве отклоняется до распаковки."""
        payload = _zip_with_sizes(
            [("xl/workbook.xml", 10)]
            + [(f"xl/worksheets/sheet{i}.xml", 10) for i in range(MAX_XLSX_ARCHIVE_ENTRIES + 5)]
        )
        assert len(payload) < 1_000_000  # маленький сжатый архив
        converter = DocumentConverter()

        with pytest.raises(ValueError, match=ARCHIVE_LIMIT_ERROR_MESSAGE):
            converter.extract_xlsx_text(_b64(payload))

    def test_oversized_single_member_rejected(self):
        """Один член больше лимита (50 МБ) отклоняется до распаковки."""
        payload = _zip_with_sizes(
            [("xl/workbook.xml", MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES + 1)]
        )
        assert len(payload) < 200_000  # маленький сжатый архив
        converter = DocumentConverter()

        with pytest.raises(ValueError, match=ARCHIVE_LIMIT_ERROR_MESSAGE):
            converter.extract_xlsx_text(_b64(payload))

    def test_total_uncompressed_size_limit_rejected(self):
        """Суммарный распакованный размер больше 100 МБ отклоняется."""
        half = MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES
        payload = _zip_with_sizes(
            [
                ("xl/workbook.xml", half),
                ("xl/worksheets/sheet1.xml", half),
                ("xl/worksheets/sheet2.xml", half),
            ]
        )
        assert len(payload) < 1_000_000
        assert 3 * half > MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES
        converter = DocumentConverter()

        with pytest.raises(ValueError, match=ARCHIVE_LIMIT_ERROR_MESSAGE):
            converter.extract_xlsx_text(_b64(payload))

    def test_detect_document_type_rejects_zip_bomb(self):
        """``detect_document_type`` тоже не пропускает zip-bomb в XLSX-ветку."""
        payload = _zip_with_sizes(
            [("xl/workbook.xml", MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES + 1)]
        )
        converter = DocumentConverter()

        with pytest.raises(ValueError, match=ARCHIVE_LIMIT_ERROR_MESSAGE):
            converter.detect_document_type(_b64(payload))

    def test_error_message_is_safe(self):
        """Сообщение об ошибке не содержит путей/размеров из архива."""
        payload = _zip_with_sizes(
            [("xl/workbook.xml", MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES + 1)]
        )
        converter = DocumentConverter()
        with pytest.raises(ValueError) as exc_info:
            converter.extract_xlsx_text(_b64(payload))
        assert "workbook.xml" not in str(exc_info.value)
        assert str(MAX_XLSX_MEMBER_UNCOMPRESSED_BYTES) not in str(exc_info.value)


class TestConversionTimeout:
    """Таймаут LibreOffice и очистка временных каталогов."""

    def test_timeout_raises_runtime_error_and_cleans_temp_dirs(self, tmp_path, monkeypatch):
        """TimeoutExpired: RuntimeError, temp-каталоги удалены."""
        import app.infrastructure.converters.document_converter as converter_module

        created_dirs: list[str] = []
        real_mkdtemp = converter_module.tempfile.mkdtemp

        def _tracking_mkdtemp(*args, **kwargs):
            directory = real_mkdtemp(*args, dir=str(tmp_path), **kwargs)
            created_dirs.append(directory)
            return directory

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", _tracking_mkdtemp)

        def _timeout_run(*args, **kwargs):
            assert kwargs.get("timeout") == 7
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs["timeout"])

        converter = DocumentConverter(conversion_timeout_sec=7)
        payload = base64.b64encode(b"PK\x03\x04fake docx bytes").decode()

        with patch.object(converter_module.subprocess, "run", side_effect=_timeout_run):
            with pytest.raises(RuntimeError, match="таймаут"):
                converter.convert_word_to_pdf(payload)

        assert len(created_dirs) == 2
        for directory in created_dirs:
            assert not __import__("os").path.exists(directory)

    def test_timeout_is_passed_to_subprocess(self, tmp_path, monkeypatch):
        """Размер таймаута из настроек передаётся в subprocess.run."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            captured.update(kwargs)
            result = subprocess.CompletedProcess(args=args[0], returncode=0)
            return result

        converter = DocumentConverter(conversion_timeout_sec=42)
        payload = base64.b64encode(b"PK\x03\x04fake docx bytes").decode()

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            with pytest.raises(RuntimeError, match="PDF файл не создан"):
                converter.convert_word_to_pdf(payload)

        assert captured["timeout"] == 42
        assert captured["capture_output"] is True


def test_document_type_reexported_from_domain():
    """DocumentType доступен и из infrastructure (обратная совместимость), и из domain."""
    from app.domain.enums.document_type import DocumentType as DomainDocumentType

    assert DocumentType is DomainDocumentType
    assert DomainDocumentType.PDF.value == "pdf"
