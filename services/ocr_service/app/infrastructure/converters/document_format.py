"""Определение формата документа по содержимому.

``/api/v1/convert`` принимает только base64: ни имени файла, ни mime-типа в
запросе нет, поэтому формат определяется по байтам. Каждый поддерживаемый
формат описан одним объектом :class:`DocumentFormat` — как его распознать, к
какому доменному типу он относится и с каким расширением файл отдаётся
LibreOffice. Все форматы собраны в :data:`DOCUMENT_FORMATS`.

Добавление формата — одна запись в реестре, а не новая ветка в двух методах
конвертера: раньше решение «тип + расширение» дублировалось в
``detect_document_type`` и ``convert_word_to_pdf``, и RTF попадал в fallback PDF
(PyMuPDF падал с ``cannot open broken document`` → 500 на ``/api/v1/convert``).
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from app.domain.enums.document_type import DocumentType

logger = logging.getLogger(__name__)

# ── Сигнатуры форматов ──

#: Сигнатура ZIP-архива (DOCX, XLSX, ODT).
ZIP_SIGNATURE = b"PK\x03\x04"

#: Сигнатура старого Word/Excel (OLE2, ``.doc``/``.xls``).
OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

#: Сигнатура PDF.
PDF_SIGNATURE = b"%PDF"

#: Сигнатура RTF-документа (``{\\rtf1``). ELMA365 отдаёт часть договоров
#: именно в RTF с mime ``application/msword``.
RTF_SIGNATURE = b"{\\rtf"

#: Сигнатуры архивов и медиаконтейнеров. Имя файла в ELMA произвольное,
#: поэтому верить можно только содержимому: под сигнатуру ZIP попадают и
#: архивы, и офисные документы, а видео начинается с ISO-BMFF.
ARCHIVE_MEDIA_SIGNATURES: tuple[tuple[str, bytes], ...] = (
    ("RAR", b"Rar!\x1a\x07"),
    ("7z", b"7z\xbc\xaf\x27\x1c"),
    ("GZIP", b"\x1f\x8b"),
    ("BZIP2", b"BZh"),
    ("XZ", b"\xfd7zXZ\x00"),
    ("Matroska/WebM", b"\x1aE\xdf\xa3"),
    ("Ogg", b"OggS"),
    ("RIFF (AVI/WAV)", b"RIFF"),
)

#: Маркер ISO-BMFF (mp4, mov): стоит не с начала файла, а после длины блока.
ISO_BMFF_MARKER = b"ftyp"
ISO_BMFF_OFFSET = 4

# ── Расширения временных файлов для LibreOffice ──

DOCX_EXTENSION = "docx"
DOC_EXTENSION = "doc"
XLSX_EXTENSION = "xlsx"
RTF_EXTENSION = "rtf"
ODT_EXTENSION = "odt"
TXT_EXTENSION = "txt"
PDF_EXTENSION = "pdf"
IMAGE_EXTENSION = "png"

#: Расширение для контейнеров, которые не конвертируются: файл не является
#: документом и до LibreOffice не доходит.
UNSUPPORTED_EXTENSION = "bin"

# ── Признаки внутри ZIP-архивов ──

#: Внутренний путь книги Excel в OOXML-архиве.
XLSX_WORKBOOK_PATH = "xl/workbook.xml"

#: Внутренний путь документа Word в OOXML-архиве — признак DOCX.
DOCX_DOCUMENT_PATH = "word/document.xml"

#: Служебная запись ODF и её значение для текстового документа.
ODT_MIMETYPE_PATH = "mimetype"
ODT_MIMETYPE = b"application/vnd.oasis.opendocument.text"

#: Предел длины служебной записи ``mimetype``: она всегда короче, а сжатие
#: «маленькой» записи не должно давать возможности раздуть распаковку.
ODT_MIMETYPE_MAX_BYTES = 256

# ── Текстовые файлы ──

#: Кодировки текстовых файлов в порядке проверки: UTF-8 (в том числе с BOM),
#: затем cp1251 — типовая кодировка русских текстов без BOM.
TEXT_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "cp1251")

#: BOM UTF-16 — единственный надёжный признак: без BOM любая чётная
#: последовательность байт декодируется в CJK-мусор.
UTF16_BOMS: tuple[bytes, ...] = (b"\xff\xfe", b"\xfe\xff")
UTF16_ENCODING = "utf-16"

#: Управляющие символы, запрещённые в тексте: NUL и прочие C0-коды встречаются
#: в бинарных данных, но не в текстовых файлах. Разрешены табуляция,
#: перевод строки, возврат каретки и разрыв страницы.
_FORBIDDEN_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")

# ── Лимиты защиты от zip-bomb / decompression bomb ──
#:
#: XLSX/ODT — это ZIP-архивы, и маленький файл может распаковываться в
#: гигабайты. Лимиты выбраны с запасом для корректных книг и документов, но не
#: дают раздуть память.
MAX_ARCHIVE_ENTRIES = 1000
MAX_MEMBER_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024

#: Безопасное сообщение при превышении лимитов архива (без деталей о файле).
ARCHIVE_LIMIT_ERROR_MESSAGE = "Архив превышает допустимые ограничения безопасности"


def check_zip_limits(archive: zipfile.ZipFile) -> None:
    """Проверяет число записей и заявленные размеры членов до распаковки.

    ``ZipInfo.file_size`` берётся из центрального каталога архива. Проверка
    выполняется до распаковки, чтобы zip-bomb не успел раздуть память.

    Args:
        archive: Открытый ZIP-архив.

    Raises:
        ValueError: архив похож на zip-bomb (безопасное сообщение).
    """
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        raise ValueError(ARCHIVE_LIMIT_ERROR_MESSAGE)

    total_uncompressed = 0
    for info in infos:
        size = info.file_size
        if size < 0 or size > MAX_MEMBER_UNCOMPRESSED_BYTES:
            raise ValueError(ARCHIVE_LIMIT_ERROR_MESSAGE)
        total_uncompressed += size
        if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise ValueError(ARCHIVE_LIMIT_ERROR_MESSAGE)


def open_zip_archive(file_bytes: bytes) -> zipfile.ZipFile:
    """Открывает ZIP-архив, проверив лимиты распаковки.

    Args:
        file_bytes: Байты файла.

    Returns:
        zipfile.ZipFile: Открытый архив (закрыть через ``with``).

    Raises:
        ValueError: архив превышает лимиты безопасности.
        zipfile.BadZipFile: файл не является ZIP-архивом.
    """
    if file_bytes[:4] != ZIP_SIGNATURE:
        raise zipfile.BadZipFile("нет сигнатуры ZIP-архива")

    archive = zipfile.ZipFile(io.BytesIO(file_bytes))
    try:
        check_zip_limits(archive)
    except ValueError:
        archive.close()
        raise
    return archive


def verify_zip_limits(file_bytes: bytes) -> None:
    """Проверяет лимиты архива, не оставляя его открытым.

    Нужна там, где ZIP отдаётся внешней библиотеке (openpyxl): проверка
    выполняется до распаковки и защищает от zip-bomb.

    Args:
        file_bytes: Байты файла.

    Raises:
        ValueError: архив превышает лимиты безопасности.
        zipfile.BadZipFile: файл не является ZIP-архивом.
    """
    with open_zip_archive(file_bytes):
        pass


# ── Пробы по содержимому ──


def is_xlsx_bytes(file_bytes: bytes) -> bool:
    """Определяет, является ли ZIP-архив книгой XLSX.

    Признак — наличие ``xl/workbook.xml``: у docx/odt внутри другое содержимое.

    Raises:
        ValueError: архив превышает лимиты безопасности (zip-bomb).
    """
    try:
        with open_zip_archive(file_bytes) as archive:
            return XLSX_WORKBOOK_PATH in set(archive.namelist())
    except (zipfile.BadZipFile, OSError) as error:
        logger.debug("ZIP-архив не открылся: %s", error)
        return False


def is_odt_bytes(file_bytes: bytes) -> bool:
    """Определяет, является ли ZIP-архив текстовым документом ODF (ODT).

    Признак — служебная запись ``mimetype`` со значением
    ``application/vnd.oasis.opendocument.text``. Без явной пробы ODT
    распознавался «по остаточному принципу» (как ZIP, который не разобрал
    python-docx) и получал расширение ``.docx``, из-за чего конвертация
    зависела от угадывания формата самим LibreOffice.

    Raises:
        ValueError: архив превышает лимиты безопасности (zip-bomb).
    """
    try:
        with open_zip_archive(file_bytes) as archive:
            if ODT_MIMETYPE_PATH not in set(archive.namelist()):
                return False
            if archive.getinfo(ODT_MIMETYPE_PATH).file_size > ODT_MIMETYPE_MAX_BYTES:
                logger.warning("Запись mimetype в архиве не похожа на ODF")
                return False
            return archive.read(ODT_MIMETYPE_PATH).strip().startswith(ODT_MIMETYPE)
    except (zipfile.BadZipFile, OSError) as error:
        logger.debug("ZIP-архив не открылся: %s", error)
        return False


def is_docx_bytes(file_bytes: bytes) -> bool:
    """Определяет, является ли ZIP-архив документом Word (DOCX).

    Признак — служебная запись ``word/document.xml``: именно она делает ZIP
    пакетом OOXML. Одной сигнатуры ZIP недостаточно: под неё попадает любой
    архив, и раньше такой файл уходил в LibreOffice с расширением ``.docx``,
    где падал с «source file could not be loaded». На живом контуре это давало
    HTTP 500 на ``/api/v1/convert`` и лестницу повторов воркера — 25.12.2026
    так «индексировались» письма с вложением-архивом.

    Raises:
        ValueError: архив превышает лимиты безопасности (zip-bomb).
    """
    try:
        with open_zip_archive(file_bytes) as archive:
            return DOCX_DOCUMENT_PATH in set(archive.namelist())
    except (zipfile.BadZipFile, OSError) as error:
        logger.debug("ZIP-архив не открылся: %s", error)
        return False


def is_plain_zip_bytes(file_bytes: bytes) -> bool:
    """Определяет ZIP, не опознанный как XLSX/ODT/DOCX, — то есть архив.

    Проба заведомо слабая и потому стоит в реестре после офисных форматов: к
    моменту её вызова настоящий OOXML/ODF уже найден выше.
    """
    return file_bytes[:4] == ZIP_SIGNATURE


def is_archive_or_media_bytes(file_bytes: bytes) -> bool:
    """Определяет архив или медиафайл — контейнер, который не является документом.

    Индексировать такое нечем: LibreOffice не откроет архив, а PyMuPDF —
    видео. Раньше эти файлы уходили в конвертацию и падали с HTTP 500, из-за
    чего задача крутилась в лестнице повторов вместо пропуска.
    """
    prefix = file_bytes[ISO_BMFF_OFFSET : ISO_BMFF_OFFSET + len(ISO_BMFF_MARKER)]
    if prefix == ISO_BMFF_MARKER:
        return True
    if is_plain_zip_bytes(file_bytes):
        return True
    return any(
        file_bytes.startswith(signature) for _, signature in ARCHIVE_MEDIA_SIGNATURES
    )


def is_ole2_bytes(file_bytes: bytes) -> bool:
    """Определяет старый Word/Excel по сигнатуре OLE2 (``.doc``, ``.xls``)."""
    return file_bytes[: len(OLE2_SIGNATURE)] == OLE2_SIGNATURE


def is_rtf_bytes(file_bytes: bytes) -> bool:
    """Определяет RTF по сигнатуре ``{\\rtf``.

    Допускается BOM и ведущие пробельные байты: некоторые редакторы сохраняют
    RTF с префиксом.
    """
    head = file_bytes.lstrip(b"\xef\xbb\xbf\r\n\t ")[: len(RTF_SIGNATURE)]
    return head == RTF_SIGNATURE


def is_pdf_bytes(file_bytes: bytes) -> bool:
    """Определяет PDF по сигнатуре ``%PDF``."""
    return file_bytes.startswith(PDF_SIGNATURE)


def is_image_bytes(file_bytes: bytes) -> bool:
    """Определяет изображение по содержимому.

    ``Image.open`` не читает данные сразу, ``verify()`` проверяет сигнатуру;
    контекстный менеджер освобождает файловый дескриптор.
    """
    try:
        with Image.open(io.BytesIO(file_bytes)) as img:
            img.verify()
        return True
    except Exception as image_error:
        logger.debug("Не удалось распознать изображение: %s", image_error)
        return False


def decode_text(file_bytes: bytes) -> str | None:
    """Декодирует байты как текст.

    Порядок проверки: UTF-16 по BOM, UTF-8 (жёсткий разбор отсекает бинарные
    файлы), cp1251 — типовая кодировка русских текстов без BOM.

    Args:
        file_bytes: Байты файла.

    Returns:
        str | None: Текст файла или ``None``, если это не текстовый файл.
    """
    if not file_bytes:
        return None

    for encoding in _text_encoding_candidates(file_bytes):
        try:
            text = file_bytes.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if _looks_like_text(text):
            return text
    return None


def is_text_bytes(file_bytes: bytes) -> bool:
    """Определяет текстовый файл (``.txt``) по содержимому."""
    return decode_text(file_bytes) is not None


def text_to_utf8(file_bytes: bytes) -> bytes:
    """Перекодирует текст в UTF-8 — в этой кодировке его читает LibreOffice.

    LibreOffice импортирует ``.txt`` в кодировке локали (в образе ``C.UTF-8``),
    поэтому cp1251-файл без перекодировки превращается в mojibake. Если текст
    не распознан (проба не вызывалась), байты возвращаются как есть.
    """
    text = decode_text(file_bytes)
    if text is None:
        return file_bytes
    return text.encode("utf-8")


def _text_encoding_candidates(file_bytes: bytes) -> tuple[str, ...]:
    """Возвращает кодировки-кандидаты для файла (UTF-16 — только по BOM)."""
    if file_bytes.startswith(UTF16_BOMS):
        return (UTF16_ENCODING,)
    return TEXT_ENCODINGS


def _looks_like_text(text: str) -> bool:
    """Отсекает бинарные данные, случайно прошедшие декодирование.

    Признак текста — отсутствие управляющих символов: NUL и прочие C0-коды
    встречаются в бинарных файлах, но не в текстовых.
    """
    return _FORBIDDEN_CONTROL_CHARS.search(text) is None


def _identity(file_bytes: bytes) -> bytes:
    """Возвращает байты без изменений (форматы, не требующие нормализации)."""
    return file_bytes


def _never_matches(file_bytes: bytes) -> bool:
    """Проба формата по умолчанию: срабатывает только как fallback реестра."""
    return False


@dataclass(frozen=True)
class DocumentFormat:
    """Формат документа: как распознать и как отдать его LibreOffice.

    Attributes:
        name: Человекочитаемое имя для логов.
        document_type: Доменный тип, в который проецируется формат.
        file_suffix: Расширение временного файла для LibreOffice. Для неофисных
            форматов (pdf, изображение) не используется: они не проходят через
            LibreOffice.
        matches: Проба по содержимому.
        normalize: Приведение байтов к виду, который понимает LibreOffice
            (нужно для текстовых файлов в кодировке, отличной от UTF-8).
    """

    name: str
    document_type: DocumentType
    file_suffix: str
    matches: Callable[[bytes], bool]
    normalize: Callable[[bytes], bytes] = _identity


#: Неопознанное содержимое считается PDF — так вёл себя прежний код, а решение
#: о валидности файла принимает PyMuPDF.
UNKNOWN_FORMAT = DocumentFormat(
    name="Неизвестный (по умолчанию PDF)",
    document_type=DocumentType.PDF,
    file_suffix=PDF_EXTENSION,
    matches=_never_matches,
)

#: Реестр форматов. Порядок важен: от точных сигнатур к слабым признакам,
#: текст проверяется последним — он подходит почти под любые байты.
DOCUMENT_FORMATS: tuple[DocumentFormat, ...] = (
    DocumentFormat(
        name="Excel (XLSX)",
        document_type=DocumentType.XLSX,
        file_suffix=XLSX_EXTENSION,
        matches=is_xlsx_bytes,
    ),
    DocumentFormat(
        name="ODF-документ (ODT)",
        document_type=DocumentType.WORD,
        file_suffix=ODT_EXTENSION,
        matches=is_odt_bytes,
    ),
    DocumentFormat(
        name="Word (DOCX)",
        document_type=DocumentType.WORD,
        file_suffix=DOCX_EXTENSION,
        matches=is_docx_bytes,
    ),
    DocumentFormat(
        name="Архив или медиафайл (не документ)",
        document_type=DocumentType.UNSUPPORTED,
        file_suffix=UNSUPPORTED_EXTENSION,
        matches=is_archive_or_media_bytes,
    ),
    DocumentFormat(
        name="Word (DOC, OLE2)",
        document_type=DocumentType.WORD,
        file_suffix=DOC_EXTENSION,
        matches=is_ole2_bytes,
    ),
    DocumentFormat(
        name="Word (RTF)",
        document_type=DocumentType.WORD,
        file_suffix=RTF_EXTENSION,
        matches=is_rtf_bytes,
    ),
    DocumentFormat(
        name="PDF",
        document_type=DocumentType.PDF,
        file_suffix=PDF_EXTENSION,
        matches=is_pdf_bytes,
    ),
    DocumentFormat(
        name="Изображение",
        document_type=DocumentType.IMAGE,
        file_suffix=IMAGE_EXTENSION,
        matches=is_image_bytes,
    ),
    DocumentFormat(
        name="Текст (TXT)",
        document_type=DocumentType.WORD,
        file_suffix=TXT_EXTENSION,
        matches=is_text_bytes,
        normalize=text_to_utf8,
    ),
)


def resolve_document_format(file_bytes: bytes) -> DocumentFormat:
    """Определяет формат документа по содержимому.

    Args:
        file_bytes: Байты файла (уже декодированный base64).

    Returns:
        DocumentFormat: Найденный формат или :data:`UNKNOWN_FORMAT`.

    Raises:
        ValueError: содержимое превышает лимиты архива (zip-bomb).
    """
    for document_format in DOCUMENT_FORMATS:
        if document_format.matches(file_bytes):
            return document_format
    return UNKNOWN_FORMAT
