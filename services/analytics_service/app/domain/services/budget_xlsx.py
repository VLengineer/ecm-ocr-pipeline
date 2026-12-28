"""Разбор бюджета проекта из xlsx-файла (``projectBudget`` сделки).

Файлы бюджета в ELMA365 заполняют вручную, поэтому структура «плавает»:
разные названия колонок («Сумма», «сумма руб», «Сумма, руб.»), двухстрочные
шапки, несколько листов, итоговые строки («ИТОГО», «ВСЕГО», «С УЧЁТОМ НДС»)
или их отсутствие. Парсер не гадает о смысле, а следует правилам:

1. Лист берётся из книги: активный лист, если он разобран, иначе первый
   разобранный. Число разобранных листов сохраняется в результате.
2. Шапка — последняя строка среди первых ``HEADER_SCAN_ROWS``, где есть
   ячейка со словом «сумм»; колонка суммы — самая правая такая ячейка.
3. Итоговой считается строка, в тексте слева от колонки суммы которой есть
   маркер («итого», «всего», «с учётом ндс», «ндс»), либо значение в колонке
   суммы — это текст с пояснением («60 000 рублей с учётом поездок»). Такие
   строки не суммируются как статьи; из нескольких итоговых берётся последняя
   (она обычно «всего с НДС»).
4. Строки с маркером выручки («выручка») в бюджет не входят и пропускаются.
5. Итог листа: значение последней итоговой строки, иначе сумма статей.

Модуль — чистый домен: никаких httpx, SQLAlchemy и ELMA-клиентов.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree

#: Пространство имён SpreadsheetML.
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

#: Пространство имён связей листов книги.
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

#: Глубина поиска шапки (строки с заголовками).
HEADER_SCAN_ROWS = 6

#: Лимиты защиты от zip-bomb / decompression bomb.
#:
#: xlsx — это zip-архив, и маленький файл может распаковываться в гигабайты.
#: Бюджет проекта обычно занимает единицы мегабайт, поэтому лимиты выбраны
#: с большим запасом для корректных книг, но не дают раздуть память.
MAX_ARCHIVE_ENTRIES = 1000
MAX_MEMBER_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_SHEETS = 50
MAX_ROWS_PER_SHEET = 20_000
MAX_SHARED_STRINGS = 100_000

#: Безопасное пояснение при превышении лимитов (без деталей о файле).
_LIMIT_ERROR_NOTE = "файл бюджета превышает допустимые ограничения"

#: Слова-маркеры итоговых строк (в тексте слева от колонки суммы).
_TOTAL_MARKER_RE = re.compile(
    r"(?i)(\bитог\w*|\bвсего\b|с\s+уч[её]том\s+ндс|\bндс\b)",
)

#: Маркер строки выручки: в бюджет не входит.
_REVENUE_MARKER_RE = re.compile(r"(?i)\bвыручк\w*")

#: Пояснение итога прямо в ячейке суммы («60 000 рублей с учётом поездок»).
_NOTE_TOTAL_RE = re.compile(r"(?i)(уч[её]том|итог\w*|всего|ндс)")

#: Денежные хвосты в текстовых значениях («190 000р», «100 000 рублей»).
_MONEY_SUFFIX_RE = re.compile(r"(?i)(руб\.?|рублей|р\.?|₽)")

#: Число в строке (знак, целая часть, дробная через точку/запятую).
_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

#: Статусы разбора.
STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_UNPARSED = "unparsed"

#: Способы получения суммы.
METHOD_TOTAL_ROW = "total_row"
METHOD_ROWS_SUM = "rows_sum"


@dataclass(frozen=True, slots=True)
class BudgetParseResult:
    """Результат разбора одного файла бюджета."""

    amount_rub: float | None
    status: str
    sheet: str | None = None
    sheets_count: int = 0
    method: str | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class _Sheet:
    """Лист книги: имя, сетка ячеек, признак рабочего листа."""

    name: str
    grid: tuple[dict[str, str], ...]
    active: bool


@dataclass(frozen=True, slots=True)
class _SheetTotal:
    """Итог одного листа."""

    amount_rub: float | None
    method: str | None
    items_sum: float
    has_items: bool


class _BudgetXlsxLimitError(ValueError):
    """Архив превысил лимиты безопасности (zip-bomb / decompression bomb)."""


def parse_budget_xlsx(payload: bytes) -> BudgetParseResult:
    """Разбирает xlsx-файл бюджета и возвращает итоговую сумму в рублях.

    Args:
        payload: содержимое xlsx-файла.

    Returns:
        ``BudgetParseResult`` со статусом ``ok``/``empty``/``unparsed``.
    """
    try:
        sheets = _read_sheets(payload)
    except _BudgetXlsxLimitError:
        return BudgetParseResult(
            amount_rub=None,
            status=STATUS_UNPARSED,
            note=_LIMIT_ERROR_NOTE,
        )
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, ValueError):
        return BudgetParseResult(
            amount_rub=None,
            status=STATUS_UNPARSED,
            note="файл не является корректной книгой xlsx",
        )

    if not sheets:
        return BudgetParseResult(
            amount_rub=None,
            status=STATUS_UNPARSED,
            note="в файле нет листов",
        )

    parsed: list[tuple[_Sheet, _SheetTotal]] = []
    for sheet in sheets:
        total = _parse_sheet(sheet.grid)
        if total is not None and total.amount_rub is not None:
            parsed.append((sheet, total))

    if not parsed:
        return BudgetParseResult(
            amount_rub=None,
            status=STATUS_EMPTY,
            sheets_count=len(sheets),
            note="в файле не найдено заполненных сумм",
        )

    chosen_sheet, chosen_total = _choose_sheet(parsed)
    return BudgetParseResult(
        amount_rub=round(chosen_total.amount_rub, 2),
        status=STATUS_OK,
        sheet=chosen_sheet.name or None,
        sheets_count=len(parsed),
        method=chosen_total.method,
        note=_result_note(len(parsed), chosen_sheet),
    )


def _choose_sheet(
    parsed: list[tuple[_Sheet, _SheetTotal]],
) -> tuple[_Sheet, _SheetTotal]:
    """Рабочий лист, если он в разобранных; иначе первый разобранный."""
    for sheet, total in parsed:
        if sheet.active:
            return sheet, total
    return parsed[0]


def _result_note(parsed_count: int, sheet: _Sheet) -> str:
    """Пояснение к выбранной сумме (для прозрачности в отчёте)."""
    if parsed_count > 1:
        return (
            f"в файле {parsed_count} листов с суммами; "
            f"использован лист «{sheet.name or 'без названия'}»"
        )
    if sheet.name:
        return f"лист «{sheet.name}»"
    return ""


def _read_sheets(payload: bytes) -> list[_Sheet]:
    """Читает листы книги и сетки ячеек в порядке книги.

    Raises:
        zipfile.BadZipFile: содержимое не zip-архив.
        KeyError: в архиве нет обязательных частей книги.
        ElementTree.ParseError: битый XML.
        _BudgetXlsxLimitError: превышены лимиты размера или числа элементов.
    """
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        _check_archive_limits(archive)
        shared = _read_shared_strings(archive)
        book = _read_workbook(archive)
        if len(book) > MAX_SHEETS:
            raise _BudgetXlsxLimitError("too many sheets")
        names = set(archive.namelist())
        sheets: list[_Sheet] = []
        grids: dict[str, tuple[dict[str, str], ...]] = {}
        for index, (name, target, active) in enumerate(book):
            if target not in names:
                continue
            grid = grids.get(target)
            if grid is None:
                grid = _read_grid(_read_member(archive, target), shared)
                grids[target] = grid
            sheets.append(_Sheet(name=name, grid=grid, active=active))
        return sheets


def _check_archive_limits(archive: zipfile.ZipFile) -> None:
    """Проверяет число записей и заявленные размеры всех членов до чтения.

    Raises:
        _BudgetXlsxLimitError: архив похож на zip-bomb.
    """
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        raise _BudgetXlsxLimitError("too many archive entries")
    total_uncompressed = 0
    for info in infos:
        size = info.file_size
        if size < 0:
            raise _BudgetXlsxLimitError("negative member size")
        if size > MAX_MEMBER_UNCOMPRESSED_BYTES:
            raise _BudgetXlsxLimitError("member too large")
        total_uncompressed += size
        if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise _BudgetXlsxLimitError("archive too large")


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
    """Читает член архива с проверкой размера и жёстким лимитом на чтение.

    ``ZipInfo.file_size`` берётся из центрального каталога, поэтому помимо
    проверки ``file_size`` читаем не больше ``MAX_MEMBER_UNCOMPRESSED_BYTES + 1``
    байт и проверяем фактическую длину.

    Raises:
        KeyError: члена нет в архиве.
        _BudgetXlsxLimitError: член больше допустимого размера.
    """
    info = archive.getinfo(name)
    if info.file_size > MAX_MEMBER_UNCOMPRESSED_BYTES:
        raise _BudgetXlsxLimitError("member too large")
    with archive.open(info) as member:
        payload = member.read(MAX_MEMBER_UNCOMPRESSED_BYTES + 1)
    if len(payload) > MAX_MEMBER_UNCOMPRESSED_BYTES:
        raise _BudgetXlsxLimitError("member too large")
    return payload


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    """Общие строки книги (``xl/sharedStrings.xml``)."""
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ElementTree.fromstring(_read_member(archive, "xl/sharedStrings.xml"))
    values: list[str] = []
    for item in root.findall(f"{_NS}si"):
        if len(values) >= MAX_SHARED_STRINGS:
            raise _BudgetXlsxLimitError("too many shared strings")
        values.append("".join(text.text or "" for text in item.iter(f"{_NS}t")))
    return values


def _read_workbook(archive: zipfile.ZipFile) -> list[tuple[str, str, bool]]:
    """Список листов книги: (имя, путь XML, активный лист).

    Raises:
        KeyError: нет ``xl/workbook.xml``.
        _BudgetXlsxLimitError: слишком много листов.
    """
    root = ElementTree.fromstring(_read_member(archive, "xl/workbook.xml"))
    targets = _read_relationships(archive)
    active_index = _read_active_tab(root)
    sheets: list[tuple[str, str, bool]] = []
    sheet_nodes = root.findall(f".//{_NS}sheet")
    if len(sheet_nodes) > MAX_SHEETS:
        raise _BudgetXlsxLimitError("too many sheets")
    for index, node in enumerate(sheet_nodes):
        name = str(node.get("name") or "")
        rel_id = node.get(f"{_REL_NS}id") or ""
        target = targets.get(rel_id)
        if not target:
            target = f"xl/worksheets/sheet{index + 1}.xml"
        if not target.startswith("xl/"):
            target = "xl/" + target.lstrip("/")
        sheets.append((name, target, index == active_index))
    return sheets


def _read_active_tab(root: ElementTree.Element) -> int:
    """Индекс рабочего листа из ``workbookView/@activeTab`` (0 по умолчанию)."""
    view = root.find(f".//{_NS}workbookView")
    if view is None:
        return 0
    raw = view.get("activeTab")
    return int(raw) if raw and raw.isdigit() else 0


def _read_relationships(archive: zipfile.ZipFile) -> dict[str, str]:
    """Соответствие ``rId`` → путь листа из ``xl/_rels/workbook.xml.rels``."""
    path = "xl/_rels/workbook.xml.rels"
    if path not in archive.namelist():
        return {}
    root = ElementTree.fromstring(_read_member(archive, path))
    targets: dict[str, str] = {}
    for rel in root:
        rel_id = rel.get("Id")
        target = rel.get("Target")
        if rel_id and target:
            targets[rel_id] = target
    return targets


def _read_grid(
    xml_payload: bytes,
    shared: list[str],
) -> tuple[dict[str, str], ...]:
    """Сетка листа: список строк, каждая — ``{колонка: текст}``.

    Raises:
        _BudgetXlsxLimitError: слишком много строк на листе.
    """
    root = ElementTree.fromstring(xml_payload)
    rows: list[dict[str, str]] = []
    for row in root.iter(f"{_NS}row"):
        if len(rows) >= MAX_ROWS_PER_SHEET:
            raise _BudgetXlsxLimitError("too many rows")
        cells: dict[str, str] = {}
        for cell in row.findall(f"{_NS}c"):
            ref = cell.get("r") or ""
            match = re.match(r"([A-Z]+)", ref)
            if match is None:
                continue
            value = _cell_text(cell, shared).strip()
            if value:
                cells[match.group(1)] = value
        rows.append(cells)
    return tuple(rows)


def _cell_text(cell: ElementTree.Element, shared: list[str]) -> str:
    """Текст ячейки с учётом типа (общая строка / inline / число)."""
    cell_type = cell.get("t")
    if cell_type == "inlineStr":
        return "".join(text.text or "" for text in cell.iter(f"{_NS}t"))
    raw = cell.find(f"{_NS}v")
    value = raw.text if raw is not None and raw.text is not None else ""
    if cell_type == "s" and value.isdigit():
        index = int(value)
        if 0 <= index < len(shared):
            return shared[index]
    return value


def _parse_sheet(grid: tuple[dict[str, str], ...]) -> _SheetTotal | None:
    """Итог листа или ``None``, если у листа нет шапки с колонкой суммы."""
    header_index, sum_column = _find_sum_column(grid)
    if sum_column is None:
        return None

    items_sum = 0.0
    items_count = 0
    total_value: float | None = None
    for row_index, row in enumerate(grid):
        if row_index <= header_index:
            continue
        raw_sum = row.get(sum_column)
        if _is_revenue_row(row):
            continue
        if _is_total_row(row, sum_column, raw_sum):
            number = _extract_number(raw_sum)
            if number is not None:
                total_value = number
            continue
        number = _cell_number(raw_sum)
        if number is None:
            continue
        items_sum += number
        items_count += 1

    if total_value is not None:
        return _SheetTotal(
            amount_rub=total_value,
            method=METHOD_TOTAL_ROW,
            items_sum=items_sum,
            has_items=items_count > 0,
        )
    if items_count == 0:
        return _SheetTotal(
            amount_rub=None,
            method=None,
            items_sum=0.0,
            has_items=False,
        )
    return _SheetTotal(
        amount_rub=items_sum,
        method=METHOD_ROWS_SUM,
        items_sum=items_sum,
        has_items=True,
    )


def _find_sum_column(
    grid: tuple[dict[str, str], ...],
) -> tuple[int, str | None]:
    """Последняя строка-шапка со словом «сумм» и колонка суммы в ней."""
    header_index = -1
    sum_column: str | None = None
    for row_index, row in enumerate(grid[:HEADER_SCAN_ROWS]):
        candidate = _sum_column_in_row(row)
        if candidate is not None:
            header_index = row_index
            sum_column = candidate
    return header_index, sum_column


def _sum_column_in_row(row: dict[str, str]) -> str | None:
    """Самая правая колонка строки, в тексте которой есть «сумм»."""
    found: str | None = None
    for column, text in row.items():
        if "сумм" in text.lower() and (found is None or column > found):
            found = column
    return found


def _is_total_row(row: dict[str, str], sum_column: str, raw_sum: str | None) -> bool:
    """Итоговая строка: маркер слева от суммы или пояснение в самой сумме."""
    left_text = " ".join(
        text for column, text in row.items() if column < sum_column
    )
    if _TOTAL_MARKER_RE.search(left_text):
        return True
    if raw_sum and _NOTE_TOTAL_RE.search(raw_sum):
        return True
    return False


def _is_revenue_row(row: dict[str, str]) -> bool:
    """Строка выручки (в бюджет не входит)."""
    return any(_REVENUE_MARKER_RE.search(text) for text in row.values())


def _cell_number(text: str | None) -> float | None:
    """Строгое число из ячейки статьи (валюта и пробелы допустимы, текст — нет).

    «190 000р» → 190000.0; «12 месец.» → ``None`` (это пояснение, не сумма).
    """
    if text is None:
        return None
    cleaned = text.replace("\xa0", " ").strip()
    if not cleaned:
        return None
    cleaned = _MONEY_SUFFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", "", cleaned)
    if not re.fullmatch(r"-?\d+(?:[.,]\d+)?", cleaned):
        return None
    try:
        return float(cleaned.replace(",", "."))
    except ValueError:
        return None


def _extract_number(text: str | None) -> float | None:
    """Число из любой ячейки (включая итог с пояснением в тексте)."""
    if text is None:
        return None
    cleaned = text.replace("\xa0", " ").strip()
    if not cleaned:
        return None
    cleaned = _MONEY_SUFFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", "", cleaned)
    match = _NUMBER_RE.search(cleaned)
    if match is None:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


__all__ = [
    "BudgetParseResult",
    "MAX_ARCHIVE_ENTRIES",
    "MAX_MEMBER_UNCOMPRESSED_BYTES",
    "MAX_ROWS_PER_SHEET",
    "MAX_SHARED_STRINGS",
    "MAX_SHEETS",
    "MAX_TOTAL_UNCOMPRESSED_BYTES",
    "METHOD_ROWS_SUM",
    "METHOD_TOTAL_ROW",
    "STATUS_EMPTY",
    "STATUS_OK",
    "STATUS_UNPARSED",
    "parse_budget_xlsx",
]
