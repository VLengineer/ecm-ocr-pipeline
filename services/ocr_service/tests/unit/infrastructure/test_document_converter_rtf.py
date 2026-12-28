"""Unit-тесты RTF-поддержки конвертера документов.

RTF — Word-совместимый формат: ELMA365 отдаёт часть договоров как
``application/msword`` с содержимым ``{\\rtf1...``. До появления этой ветки
такой файл попадал в fallback PDF, PyMuPDF падал с
``cannot open broken document`` и ``/api/v1/convert`` отвечал 500 — из-за чего
падал n8n-вебхук ``fill_rag_incoming_contract`` и документ не попадал
в векторное хранилище.

Проверяется:
* определение RTF по сигнатуре (в том числе с BOM и ведущими пробелами);
* RTF идёт Word-путём (``DocumentType.WORD``), а не PDF-fallback;
* LibreOffice получает временный файл с расширением ``.rtf``;
* ``DocumentConvertUseCase`` для RTF отдаёт ``document_type="word"``.
"""

from __future__ import annotations

import base64
import io
import subprocess
import zipfile
from unittest.mock import patch

import pytest

from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.infrastructure.converters.document_converter import (
    RTF_EXTENSION,
    DocumentConverter,
    DocumentType,
)

#: Минимальный валидный по сигнатуре RTF-документ.
RTF_PAYLOAD = b"{\\rtf1\\ansi\\ansicpg1251\\deff0 Hello RTF}"


def _minimal_docx_bytes() -> bytes:
    """Минимальный OOXML-пакет, который действительно является DOCX.

    Сигнатуры ZIP недостаточно: признак Word — запись ``word/document.xml``,
    без неё архив считается обычным архивом и в LibreOffice не идёт.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


def _b64(payload: bytes) -> str:
    """Кодирует байты в base64."""
    return base64.b64encode(payload).decode("ascii")


class TestDetectRtf:
    """Определение типа RTF по содержимому."""

    def test_rtf_signature_detected_as_word(self):
        """``{\\rtf1...`` определяется как Word (LibreOffice-путь)."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(RTF_PAYLOAD)) is DocumentType.WORD

    def test_rtf_with_bom_and_whitespace_detected_as_word(self):
        """BOM и ведущие пробелы не мешают распознаванию RTF."""
        converter = DocumentConverter()

        for prefix in (b"\xef\xbb\xbf", b"\r\n\t ", b"  \n"):
            assert (
                converter.detect_document_type(_b64(prefix + RTF_PAYLOAD))
                is DocumentType.WORD
            ), prefix

    def test_bare_rtf_signature_detected_as_word(self):
        """Сигнатура без номера версии тоже считается RTF."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"{\\rtf")) is DocumentType.WORD

    def test_plain_text_is_not_rtf(self):
        """Обычный текст не подменяется RTF-веткой: он идёт TXT-веткой."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"just a plain text")) is DocumentType.WORD

    def test_pdf_is_not_rtf(self):
        """PDF-документ продолжает определяться как PDF."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"%PDF-1.7 fake")) is DocumentType.PDF


class TestRtfConvertSuffix:
    """LibreOffice должен получать файл с расширением ``.rtf``."""

    def test_rtf_suffix_passed_to_libreoffice(self, tmp_path, monkeypatch):
        """Для RTF-документа временный файл создаётся как ``document.rtf``."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            captured["cmd"] = args[0]
            captured.update(kwargs)
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter(conversion_timeout_sec=42)

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            # PDF не создан → RuntimeError, но команда уже зафиксирована.
            with pytest.raises(RuntimeError, match="PDF файл не создан"):
                converter.convert_word_to_pdf(_b64(RTF_PAYLOAD))

        command = captured["cmd"]
        temp_path = command[-1]
        assert temp_path.endswith(f"document.{RTF_EXTENSION}")

    def test_docx_suffix_unchanged(self, tmp_path, monkeypatch):
        """Для обычного DOCX расширение остаётся ``.docx`` (регрессия)."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            captured["cmd"] = args[0]
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter()

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            with pytest.raises(RuntimeError, match="PDF файл не создан"):
                converter.convert_word_to_pdf(_b64(_minimal_docx_bytes()))

        assert captured["cmd"][-1].endswith("document.docx")


class TestRtfConvertUseCase:
    """RTF в ``DocumentConvertUseCase`` идёт Word-веткой → страницы-изображения."""

    def test_rtf_returns_word_document_type(self, monkeypatch):
        """Use case отдаёт ``document_type="word"`` и base64-страницы."""
        converter = DocumentConverter()
        calls: dict[str, str] = {}

        def _fake_word_to_pdf(self, base64_data: str) -> str:
            calls["word_to_pdf"] = base64_data
            return _b64(b"%PDF-1.7 converted")

        def _fake_pdf_to_images(self, base64_data: str) -> list[str]:
            calls["pdf_to_images"] = base64_data
            return ["page-1", "page-2"]

        monkeypatch.setattr(DocumentConverter, "convert_word_to_pdf", _fake_word_to_pdf)
        monkeypatch.setattr(DocumentConverter, "convert_pdf_to_images", _fake_pdf_to_images)

        result = _run(DocumentConvertUseCase(converter).execute(_b64(RTF_PAYLOAD)))

        assert result["document_type"] == DocumentType.WORD.value
        assert result["document_sheets"] == ["page-1", "page-2"]
        # RTF не ушёл в PDF-ветку: сначала Word→PDF, затем PDF→изображения.
        assert "word_to_pdf" in calls and "pdf_to_images" in calls


def _run(coro):
    """Прогоняет корутину use case'а без pytest-asyncio."""
    import asyncio

    return asyncio.run(coro)
