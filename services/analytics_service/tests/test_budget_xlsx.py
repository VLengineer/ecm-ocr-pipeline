"""Тесты парсера бюджета xlsx (``budget_xlsx.py``)."""

from __future__ import annotations

import io
import zipfile

from app.domain.services.budget_xlsx import (
    MAX_ARCHIVE_ENTRIES,
    MAX_MEMBER_UNCOMPRESSED_BYTES,
    MAX_SHEETS,
    METHOD_ROWS_SUM,
    METHOD_TOTAL_ROW,
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_UNPARSED,
    parse_budget_xlsx,
)

#: Пространства имён SpreadsheetML для сборки тестовых книг.
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _build_xlsx(
    sheets: list[tuple[str, list[list[str]], bool]],
) -> bytes:
    """Собирает минимальную книгу xlsx из готовых строк.

    Args:
        sheets: список ``(имя листа, строки, активный лист)``; каждая строка —
            список текстовых значений ячеек (пустая строка = пустая ячейка).
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/workbook.xml",
            _workbook_xml(sheets),
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            _relationships_xml(len(sheets)),
        )
        for index, (_name, rows, _active) in enumerate(sheets, start=1):
            archive.writestr(
                f"xl/worksheets/sheet{index}.xml",
                _sheet_xml(rows),
            )
    return buffer.getvalue()


def _workbook_xml(sheets: list[tuple[str, list[list[str]], bool]]) -> str:
    """XML книги: список листов и активная вкладка."""
    active = next(
        (index for index, sheet in enumerate(sheets) if sheet[2]),
        0,
    )
    nodes = "".join(
        f'<sheet name="{name}" sheetId="{index}" r:id="rId{index}"/>'
        for index, (name, _rows, _active) in enumerate(sheets, start=1)
    )
    return (
        f'<workbook xmlns="{_NS}" xmlns:r="{_REL_NS}">'
        f'<bookViews><workbookView activeTab="{active}"/></bookViews>'
        f"<sheets>{nodes}</sheets></workbook>"
    )


def _relationships_xml(count: int) -> str:
    """XML связей книги: rIdN → лист N."""
    rels = "".join(
        f'<Relationship Id="rId{index}" '
        f'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        f'relationships/worksheet" Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, count + 1)
    )
    return f'<Relationships xmlns="{_PKG_REL_NS}">{rels}</Relationships>'


def _sheet_xml(rows: list[list[str]]) -> str:
    """XML листа: строки и ячейки с inline-строками."""
    body: list[str] = []
    for row_index, row in enumerate(rows, start=1):
        cells: list[str] = []
        for column_index, value in enumerate(row):
            if not value:
                continue
            column = chr(ord("A") + column_index)
            escaped = (
                str(value)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            cells.append(
                f'<c r="{column}{row_index}" t="inlineStr">'
                f"<is><t>{escaped}</t></is></c>",
            )
        body.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    return (
        f'<worksheet xmlns="{_NS}"><sheetData>{"".join(body)}</sheetData>'
        f"</worksheet>"
    )


HEADER = ["№", "Статья расходов", "Ед.", "Кол-во", "Сумма", "Примечания"]


class TestBudgetParser:
    """Правила разбора: явный итог, сумма статей, пустой и битый файл."""

    def test_explicit_total_wins(self):
        """Строка «ИТОГО» имеет приоритет над суммой статей."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        HEADER,
                        ["1", "Работа", "шт", "1", "20000", ""],
                        ["2", "Материал", "шт", "1", "190 000р", ""],
                        ["", "ИТОГО", "", "", "210000", ""],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_OK
        assert result.amount_rub == 210000.0
        assert result.method == METHOD_TOTAL_ROW

    def test_rows_sum_without_total(self):
        """Без итоговой строки суммы статей складываются."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        HEADER,
                        ["1", "Работа", "шт", "1", "20000", ""],
                        ["2", "Материал", "шт", "1", "190 000р", ""],
                        ["", "Непредвиденные", "шт", "1", "100 000р", ""],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_OK
        assert result.amount_rub == 310000.0
        assert result.method == METHOD_ROWS_SUM

    def test_two_row_header_uses_lower_sum_column(self):
        """Двухстрочная шапка: берётся нижняя строка и её колонка «сумма руб»."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        ["№", "Наименование", "ед.", "кол-во", "цена", "сумма руб"],
                        ["1", "Кабель", "м", "10", "650", "6500"],
                        ["2", "Труба", "м", "10", "600", "6000"],
                        ["", "с ндс 22%", "", "", "", "12500"],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_OK
        assert result.amount_rub == 12500.0
        assert result.method == METHOD_TOTAL_ROW

    def test_revenue_row_excluded(self):
        """Строка «Выручка» в бюджет не входит."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        HEADER,
                        ["", "ТО", "", "", "100000", ""],
                        ["", "Выручка", "", "", "500000", ""],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.amount_rub == 100000.0
        assert result.method == METHOD_ROWS_SUM

    def test_total_note_in_cell_recognised(self):
        """Итог с пояснением в ячейке суммы («60 000 рублей с учётом поездок»)."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        HEADER,
                        ["1", "Персонал", "чел", "3", "14000", ""],
                        ["", "Общие затраты в год", "", "", "60 000 рублей с учётом поездок", ""],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.amount_rub == 60000.0
        assert result.method == METHOD_TOTAL_ROW

    def test_active_sheet_is_preferred(self):
        """Многолистовой файл: берётся активный лист, а не первый."""
        payload = _build_xlsx(
            [
                (
                    "Первый",
                    [
                        ["№", "Наименование", "ед.", "кол-во", "цена", "сумма"],
                        ["1", "Позиция", "шт", "1", "100", "100"],
                    ],
                    False,
                ),
                (
                    "Активный",
                    [
                        ["№", "Наименование", "ед.", "кол-во", "цена", "сумма"],
                        ["1", "Позиция", "шт", "1", "200", "200"],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.amount_rub == 200.0
        assert result.sheet == "Активный"
        assert result.sheets_count == 2

    def test_empty_sheet_returns_empty_status(self):
        """Пустой шаблон без сумм — статус empty, суммы нет."""
        payload = _build_xlsx(
            [("Лист1", [HEADER], True)],
        )
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_EMPTY
        assert result.amount_rub is None

    def test_no_sum_column_gives_empty_without_sheet(self):
        """Лист без колонки «сумма» не разбирается (статус empty)."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        ["№", "Статья", "Кол-во"],
                        ["1", "Работа", "1"],
                    ],
                    True,
                ),
            ],
        )
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_EMPTY
        assert result.amount_rub is None
        assert result.sheet is None

    def test_garbage_bytes_returns_unparsed(self):
        """Не-xlsx (мусор) — статус unparsed, без исключения."""
        result = parse_budget_xlsx(b"not a zip at all")
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None


def _bomb_xlsx(
    *,
    entries: int = 0,
    member_bytes: int = 0,
    members: int = 0,
) -> bytes:
    """Собирает zip-архив-бомбу для проверки лимитов парсера.

    Args:
        entries: сколько мелких лишних записей добавить в архив.
        member_bytes: размер одного сжимаемого «нулевого» члена (байт).
        members: сколько таких членов добавить.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
        for index in range(entries):
            archive.writestr(f"junk/{index}.txt", b"x")
        chunk = b"0" * (1024 * 1024)
        for index in range(members):
            info = zipfile.ZipInfo(f"xl/worksheets/bomb{index}.xml")
            info.compress_type = zipfile.ZIP_DEFLATED
            with archive.open(info, "w") as member:
                remaining = member_bytes
                while remaining > 0:
                    piece = chunk[: min(remaining, len(chunk))]
                    member.write(piece)
                    remaining -= len(piece)
    return buffer.getvalue()


class TestBudgetXlsxZipBombProtection:
    """Защита от zip-bomb / decompression bomb."""

    def test_too_many_archive_entries_rejected(self):
        """Архив с больше чем MAX_ARCHIVE_ENTRIES записями отклоняется."""
        payload = _bomb_xlsx(entries=MAX_ARCHIVE_ENTRIES)
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None
        assert result.note == "файл бюджета превышает допустимые ограничения"
        assert "zip" not in result.note.lower()

    def test_single_oversized_member_rejected(self):
        """Член с заявленным размером больше лимита отклоняется без чтения."""
        payload = _bomb_xlsx(
            members=1,
            member_bytes=MAX_MEMBER_UNCOMPRESSED_BYTES + 1024 * 1024,
        )
        assert len(payload) < 1024 * 1024  # архив маленький, распаковка огромная
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None
        assert result.note == "файл бюджета превышает допустимые ограничения"

    def test_total_uncompressed_size_over_limit_rejected(self):
        """Сумма заявленных размеров членов больше общего лимита отклоняется."""
        payload = _bomb_xlsx(
            members=3,
            member_bytes=40 * 1024 * 1024,
        )
        assert len(payload) < 1024 * 1024
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None
        assert result.note == "файл бюджета превышает допустимые ограничения"

    def test_too_many_sheets_rejected(self):
        """Книга с больше чем MAX_SHEETS листами отклоняется."""
        sheets = [
            (f"Лист{index}", [HEADER], index == 0)
            for index in range(1, MAX_SHEETS + 2)
        ]
        result = parse_budget_xlsx(_build_xlsx(sheets))
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None
        assert result.note == "файл бюджета превышает допустимые ограничения"

    def test_too_many_rows_rejected(self, monkeypatch):
        """Лист с больше чем MAX_ROWS_PER_SHEET строками отклоняется."""
        monkeypatch.setattr(
            "app.domain.services.budget_xlsx.MAX_ROWS_PER_SHEET",
            10,
        )
        rows = [HEADER] + [["1", "Работа", "шт", "1", "100", ""]] * 10
        result = parse_budget_xlsx(_build_xlsx([("Лист1", rows, True)]))
        assert result.status == STATUS_UNPARSED
        assert result.amount_rub is None
        assert result.note == "файл бюджета превышает допустимые ограничения"

    def test_normal_xlsx_below_limits_still_parsed(self):
        """Обычная книга в пределах лимитов по-прежнему разбирается."""
        payload = _build_xlsx(
            [
                (
                    "Лист1",
                    [
                        HEADER,
                        ["1", "Работа", "шт", "1", "20000", ""],
                        ["", "ИТОГО", "", "", "20000", ""],
                    ],
                    True,
                ),
            ],
        )
        assert len(payload) < MAX_MEMBER_UNCOMPRESSED_BYTES
        result = parse_budget_xlsx(payload)
        assert result.status == STATUS_OK
        assert result.amount_rub == 20000.0
