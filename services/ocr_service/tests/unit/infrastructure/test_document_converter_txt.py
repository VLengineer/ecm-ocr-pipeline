"""Unit-тесты TXT-поддержки конвертера документов.

У текстового файла нет сигнатуры, поэтому тип определяется по содержимому:
UTF-16 по BOM, затем UTF-8 (жёсткий разбор отсекает бинарные данные), затем
cp1251 — типовая кодировка русских текстов без BOM. До этой ветки любой ``.txt``
попадал в fallback PDF, PyMuPDF падал с ``cannot open broken document``, и
``/api/v1/convert`` отвечал 500 — документ не попадал в векторное хранилище.

Проверяется:
* определение текста и его кодировки (UTF-8 с BOM и без, cp1251, UTF-16);
* бинарные файлы, PDF, RTF и изображения текстом не считаются;
* LibreOffice получает ``document.txt`` в кодировке UTF-8 (cp1251 → UTF-8);
* ``DocumentConvertUseCase`` для текста отдаёт ``document_type="word"``.
"""

from __future__ import annotations

import base64
import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.infrastructure.converters.document_converter import DocumentConverter, DocumentType
from app.infrastructure.converters.document_format import (
    TXT_EXTENSION,
    decode_text,
    is_text_bytes,
    resolve_document_format,
)

#: Текст с кириллицей: в cp1251 он занимает по одному байту на символ.
TEXT_SAMPLE = "Договор № 42-Т от 5 марта 2026 г. Сумма: 1 250 000,00 руб."

#: RTF-документ — тоже текст по байтам, но идёт Word-путём RTF.
RTF_PAYLOAD = b"{\\rtf1\\ansi\\ansicpg1251\\deff0 Hello RTF}"


def _b64(payload: bytes) -> str:
    """Кодирует байты в base64."""
    return base64.b64encode(payload).decode("ascii")


def _png_bytes() -> bytes:
    """Возвращает корректный PNG 1×1."""
    buffer = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class TestDecodeText:
    """Определение текста и его кодировки."""

    @pytest.mark.parametrize(
        "payload",
        [
            TEXT_SAMPLE.encode("utf-8"),
            TEXT_SAMPLE.encode("utf-8-sig"),
            TEXT_SAMPLE.encode("cp1251"),
            TEXT_SAMPLE.encode("utf-16"),
        ],
        ids=["utf-8", "utf-8-bom", "cp1251", "utf-16-bom"],
    )
    def test_known_encodings_are_decoded(self, payload):
        """Все поддерживаемые кодировки дают исходный текст."""
        assert decode_text(payload) == TEXT_SAMPLE

    def test_ascii_text_is_decoded(self):
        """Простой ASCII-текст распознаётся."""
        assert decode_text(b"just a plain text") == "just a plain text"

    def test_empty_bytes_is_not_text(self):
        """Пустой файл текстом не считается (нужен признак содержимого)."""
        assert decode_text(b"") is None

    def test_binary_with_nul_is_not_text(self):
        """NUL-байты — признак бинарных данных, а не текста."""
        assert decode_text(b"\x00\x01\x02 binary \x00\x03") is None

    def test_control_characters_are_not_text(self):
        """Управляющие символы отсекают бинарные данные без NUL."""
        assert decode_text(b"\x01\x02\x03\x04") is None

    def test_png_is_not_text(self):
        """PNG не считается текстом."""
        assert decode_text(_png_bytes()) is None


class TestDetectText:
    """Тип текстового файла в конвертере."""

    def test_utf8_text_detected_as_word(self):
        """UTF-8 текст идёт Word-путём (LibreOffice → PDF → страницы)."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(TEXT_SAMPLE.encode("utf-8"))) is DocumentType.WORD

    def test_cp1251_text_detected_as_word(self):
        """cp1251 текст тоже идёт Word-путём."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(TEXT_SAMPLE.encode("cp1251"))) is DocumentType.WORD

    def test_text_probe_matches_text(self):
        """Проба текста срабатывает, а имя формата говорит о TXT."""
        payload = TEXT_SAMPLE.encode("utf-8")
        document_format = resolve_document_format(payload)

        assert is_text_bytes(payload) is True
        assert document_format.file_suffix == TXT_EXTENSION

    def test_rtf_wins_over_text(self):
        """RTF — тоже текст по байтам, но определяется как RTF (порядок проб)."""
        document_format = resolve_document_format(RTF_PAYLOAD)

        assert document_format.file_suffix == "rtf"

    def test_pdf_is_not_text(self):
        """PDF не подменяется текстовой веткой."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"%PDF-1.7 fake")) is DocumentType.PDF

    def test_image_is_not_text(self):
        """Изображение определяется до текстовой пробы."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(_png_bytes())) is DocumentType.IMAGE

    def test_binary_without_signature_is_not_text(self):
        """Бинарные данные без известной сигнатуры остаются fallback PDF."""
        converter = DocumentConverter()

        assert converter.detect_document_type(_b64(b"\x00\x01\x02 unknown")) is DocumentType.PDF


class TestTextConvertToPdf:
    """LibreOffice должен получать ``document.txt`` в кодировке UTF-8."""

    def test_txt_suffix_and_utf8_normalization(self, tmp_path, monkeypatch):
        """cp1251 перекодируется в UTF-8, расширение файла — ``.txt``."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}
        source = TEXT_SAMPLE.encode("cp1251")

        def _fake_run(*args, **kwargs):
            captured["cmd"] = args[0]
            captured["written"] = Path(args[0][-1]).read_bytes()
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter()

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            # PDF не создан → RuntimeError, но файл уже записан и команда собрана.
            with pytest.raises(RuntimeError, match="PDF файл не создан"):
                converter.convert_word_to_pdf(_b64(source))

        assert captured["cmd"][-1].endswith(f"document.{TXT_EXTENSION}")
        # LibreOffice читает txt в кодировке локали (C.UTF-8), поэтому исходные
        # байты cp1251 в файл не попадают.
        assert captured["written"] != source
        assert captured["written"] == TEXT_SAMPLE.encode("utf-8")

    def test_utf8_text_is_written_as_is(self, tmp_path, monkeypatch):
        """UTF-8 текст перекодирование не меняет."""
        import app.infrastructure.converters.document_converter as converter_module

        captured: dict[str, object] = {}
        source = TEXT_SAMPLE.encode("utf-8")

        def _fake_run(*args, **kwargs):
            captured["written"] = Path(args[0][-1]).read_bytes()
            return subprocess.CompletedProcess(args=args[0], returncode=0)

        monkeypatch.setattr(converter_module.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
        converter = DocumentConverter()

        with patch.object(converter_module.subprocess, "run", side_effect=_fake_run):
            with pytest.raises(RuntimeError):
                converter.convert_word_to_pdf(_b64(source))

        assert captured["written"] == source


class TestTextConvertUseCase:
    """Текст в ``DocumentConvertUseCase`` идёт Word-веткой → страницы-изображения."""

    def test_text_returns_word_document_type(self, monkeypatch):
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

        result = _run(
            DocumentConvertUseCase(converter).execute(_b64(TEXT_SAMPLE.encode("cp1251")))
        )

        assert result["document_type"] == DocumentType.WORD.value
        assert result["document_sheets"] == ["page-1", "page-2"]
        assert "word_to_pdf" in calls and "pdf_to_images" in calls


def _run(coro):
    """Прогоняет корутину use case'а без pytest-asyncio."""
    import asyncio

    return asyncio.run(coro)
