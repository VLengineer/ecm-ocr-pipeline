#!/usr/bin/env python3
"""Генератор вымышленных демо-данных для стенда ``docker-compose.demo.yml``.

Назначение
----------
Стенд должен запускаться без интернета и без настоящей ECM-системы, поэтому
нужны три вещи:

* синтетические документы тех форматов, которые умеет конвертировать
  ``ocr_service`` (``.docx``, ``.pdf``, ``.rtf``, ``.xlsx``, ``.txt`` и
  изображения-«сканы» ``.png``);
* JSON-фикстуры для моков ``mocks/ecm_mock`` (ELMA365) и ``mocks/n8n_mock``
  (webhook-и n8n);
* SQL-сид ``demo/seed.sql``, совместимый со схемой ``services/init_db``.

Все данные вымышленные: организации вида «ООО «Ромашка»», обезличенные
инициалы, синтетические номера и суммы. Реальных доменов, токенов и ФИО нет.

Детерминированность
-------------------
У генератора фиксированный ``SEED``; каждый домен данных получает собственный
поток случайных чисел (``RandomSource.stream``), поэтому повторный запуск даёт
побайтово те же файлы, а добавление нового домена не сдвигает уже
сгенерированные значения соседних.

Запуск
------
    python tools/gen_demo_data.py                # создать данные
    python tools/gen_demo_data.py --clean        # сначала удалить прежние

Зависимости: ``python-docx``, ``openpyxl``, ``Pillow``, ``PyMuPDF`` — все
четыре уже перечислены в ``services/ocr_service/requirement.txt``, поэтому
отдельная установка для генератора не нужна. Полноту набора проверяет
:class:`DependencyChecker` до первой записи на диск.
Для PDF и PNG нужен TTF-шрифт с кириллицей (``fonts-dejavu-core`` или
``fonts-liberation`` в Debian/Ubuntu); путь ищет :class:`FontResolver`.
"""

from __future__ import annotations

import argparse

import hashlib
import json
import math
import random
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

# ──────────────────────────────────────────────────────────────────────────────
# Константы
# ──────────────────────────────────────────────────────────────────────────────

#: Базовое зерно генератора. Менять только вместе с обновлением фикстур.
SEED = 20261228

#: Размерность вектора эмбеддинга. Совпадает с ``document_vector_store.embedding
#: VECTOR(768)`` в ``services/init_db/02_init_vector_data_base.sql`` и с
#: ``EMBEDDING_DIMENSION`` в ``mocks/ollama_mock``.
EMBEDDING_DIMENSION = 768

#: Имя алгоритма псевдоэмбеддингов. Продублировано в ``mocks/ollama_mock``:
#: генератор и мок — разные единицы развёртывания (у каждой свой Docker-контекст
#: и свои зависимости), общий модуль между ними вынести нельзя, поэтому
#: синхронизируется имя алгоритма, а не код.
EMBEDDING_ALGORITHM = "sha256-seeded-gauss-v1"

#: Псевдоверсия «весов» эмбеддинг-модели: попадает в логи мока как модель.
EMBEDDING_MODEL = "demo-embedding-model:768"

#: Часовой пояс демо-данных (Москва): даты в фикстурах выглядят привычно.
MSK = timezone(timedelta(hours=3))

#: Сколько чанков пишется в векторное хранилище на один «уже проиндексированный»
#: документ. Значение небольшое: демонстрационная БД не должна быть тяжёлой.
CHUNKS_PER_INDEXED_DOCUMENT = 4

#: Корень репозитория (файл лежит в ``<repo>/tools/gen_demo_data.py``).
REPO_ROOT = Path(__file__).resolve().parent.parent

#: Общие поля ELMA365, которые sync_service кладёт в ``task.metadata``
#: (services/docs/SYNC_CONTRACT.md §5).
COMMON_TASK_FIELDS: tuple[str, ...] = ("__id", "__name", "__createdAt", "__file", "url")

#: Специфичные поля приложения, попадающие в ``task.metadata``. Список
#: повторяет контракт §5 на стороне генератора: без общих полей
#: (``__id``/``__name``/``__createdAt``) worker_service не соберёт запрос к n8n
#: — они объявлены в его pydantic-схемах обязательными.
SPECIFIC_TASK_FIELDS: dict[str, tuple[str, ...]] = {
    "incoming_correspondence": (
        "subject",
        "description",
        "counterparty",
        "decisionMaker",
        "__register_name",
        "registrationDate",
        "outgoingCorrespondence",
    ),
    "outgoing_correspondence": (
        "subject",
        "description",
        "counterparty",
        "legalEntity",
        "signer",
        "contacts",
        "approvers",
        "documentContent",
        "deliveryMethod",
        "requiresReply",
        "isApprovalRequired",
    ),
    "incoming_contract": (
        "subject",
        "title",
        "description",
        "counterparty",
        "contractNumber",
        "contractDate",
        "contractDuration",
        "ourCompany",
        "responsible",
    ),
    "outgoing_contract": (
        "subject",
        "title",
        "description",
        "counterparty",
        "contractNumber",
        "contractDate",
        "contractDuration",
        "ourCompany",
        "responsible",
        "project",
        "deal",
    ),
    "generic_document": (
        "shortTitle",
        "description",
        "project",
        "deal",
        "counterparty",
    ),
}

EXIT_OK = 0
EXIT_ERROR = 1


# ──────────────────────────────────────────────────────────────────────────────
# Справочники вымышленного мира
# ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Catalog:
    """Справочники вымышленного мира.

    Отдельный класс, а не набор констант в коде: справочники — это данные,
    и их правка не должна трогать логику генерации.
    """

    our_company: str = "ООО «Демо-Инжиниринг»"
    counterparties: tuple[str, ...] = (
        "ООО «Ромашка»",
        "ООО «Вектор»",
        "ИП Примеров",
        "ООО «Северный лес»",
        "АО «Гранит»",
    )
    persons: tuple[str, ...] = (
        "И. И. Примеров",
        "А. С. Образцова",
        "П. П. Тестов",
        "Е. В. Демонстрационная",
    )
    cities: tuple[str, ...] = ("Москва", "Казань", "Новосибирск")
    letter_subjects: tuple[str, ...] = (
        "О предоставлении коммерческого предложения",
        "О согласовании сроков поставки",
        "О переносе даты приёмки работ",
        "О направлении акта сверки",
        "О технических требованиях к оборудованию",
    )
    contract_subjects: tuple[str, ...] = (
        "Поставка серверного оборудования",
        "Оказание услуг технической поддержки",
        "Выполнение монтажных работ",
        "Аренда складского помещения",
    )
    generic_subjects: tuple[str, ...] = (
        "Смета на монтажные работы",
        "Акт о приёмке выполненных работ (КС-2)",
        "Справка о стоимости работ (КС-3)",
    )
    services: tuple[str, ...] = (
        "Пусконаладочные работы",
        "Обслуживание инженерных систем",
        "Поставка расходных материалов",
        "Проектирование узла связи",
    )
    activity_names: tuple[str, ...] = (
        "Электроэнергетика",
        "Промышленное строительство",
        "Телекоммуникации",
    )
    project_names: tuple[str, ...] = (
        "Реконструкция подстанции «Демо-1»",
        "Модернизация узла связи «Примерово»",
        "Строительство склада «Ромашка-Юг»",
    )

    def counterparty(self, index: int) -> str:
        """Организация по индексу (с зацикливанием)."""
        return self.counterparties[index % len(self.counterparties)]

    def person(self, index: int) -> str:
        """Обезличенное ФИО-заглушка по индексу."""
        return self.persons[index % len(self.persons)]

    def city(self, index: int) -> str:
        """Город по индексу."""
        return self.cities[index % len(self.cities)]


# ──────────────────────────────────────────────────────────────────────────────
# Пути и источники случайности
# ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DemoPaths:
    """Раскладка каталогов стенда.

    Все пути выводятся из корня репозитория, поэтому генератор можно запускать
    из любого рабочего каталога.

    Кроме итоговых каталогов есть каталог промежуточной сборки (``staging``):
    генератор сначала собирает всё в него и только потом подменяет им итоговые
    артефакты. Так падение на середине (нехватка зависимости, ошибка рендера)
    не оставляет полузаписанное состояние: прежние данные остаются нетронутыми.
    """

    repo_root: Path = REPO_ROOT
    data_dir: Path = field(default=None)  # type: ignore[assignment]
    fixtures_dir: Path = field(default=None)  # type: ignore[assignment]
    seed_sql: Path = field(default=None)  # type: ignore[assignment]
    staging_dir: Path = field(default=None)  # type: ignore[assignment]

    #: Имя каталога промежуточной сборки в корне репозитория.
    STAGING_NAME = ".demo-build"

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", self.repo_root / "demo" / "data")
        object.__setattr__(self, "fixtures_dir", self.repo_root / "mocks" / "fixtures")
        object.__setattr__(self, "seed_sql", self.repo_root / "demo" / "seed.sql")
        object.__setattr__(self, "staging_dir", self.repo_root / self.STAGING_NAME)

    # ── промежуточные пути ──────────────────────────────────────────────────

    @property
    def staging_data_dir(self) -> Path:
        """Каталог документов в промежуточной сборке."""
        return self.staging_dir / "data"

    @property
    def staging_fixtures_dir(self) -> Path:
        """Каталог фикстур в промежуточной сборке."""
        return self.staging_dir / "fixtures"

    @property
    def staging_seed_sql(self) -> Path:
        """Файл сида в промежуточной сборке."""
        return self.staging_dir / "seed.sql"

    # ── итоговые артефакты ──────────────────────────────────────────────────

    def artifact_map(self) -> dict[Path, Path]:
        """Соответствие «источник в staging → итоговый путь»."""
        return {
            self.staging_data_dir: self.data_dir,
            self.staging_fixtures_dir: self.fixtures_dir,
            self.staging_seed_sql: self.seed_sql,
        }

    def prepare_staging(self) -> None:
        """Создаёт чистый каталог промежуточной сборки."""
        if self.staging_dir.exists():
            shutil.rmtree(self.staging_dir)
        (self.staging_dir / "demo").mkdir(parents=True, exist_ok=True)
        (self.staging_dir / "mocks").mkdir(parents=True, exist_ok=True)


class MissingDependencyError(RuntimeError):
    """Не хватает Python-модуля, нужного генератору."""

    def __init__(self, missing: Sequence["RequiredModule"]) -> None:
        self.missing = tuple(missing)
        super().__init__("; ".join(module.name for module in self.missing))


@dataclass(frozen=True)
class RequiredModule:
    """Модуль, без которого генератор не работает.

    Attributes:
        name: Имя для ``import`` (``fitz``, а не ``PyMuPDF``).
        purpose: Что именно им делается — чтобы сообщение было полезным.
        package: Имя пакета для установки (может отличаться от модуля).
    """

    name: str
    purpose: str
    package: str


#: Полный набор внешних зависимостей генератора. Все они уже перечислены в
#: ``services/ocr_service/requirement.txt``: генератор работает в том же
#: окружении, что и сервисы, и отдельная установка не нужна. Список задан
#: явно, чтобы нехватка обнаруживалась до первой записи на диск, а не
#: трассировкой на середине генерации.
REQUIRED_MODULES: tuple[RequiredModule, ...] = (
    RequiredModule("docx", "рендер .docx", "python-docx"),
    RequiredModule("openpyxl", "рендер .xlsx", "openpyxl"),
    RequiredModule("PIL", "рендер .png-сканов", "Pillow"),
    RequiredModule("fitz", "рендер .pdf", "PyMuPDF"),
)


class DependencyChecker:
    """Проверяет наличие зависимостей до начала генерации."""

    def missing(self) -> list[RequiredModule]:
        """Возвращает список отсутствующих модулей."""
        import importlib.util

        absent: list[RequiredModule] = []
        for module in REQUIRED_MODULES:
            if importlib.util.find_spec(module.name) is None:
                absent.append(module)
        return absent

    def verify(self) -> None:
        """Проверяет зависимости и падает одним понятным сообщением.

        Raises:
            MissingDependencyError: хотя бы одного модуля нет.
        """
        absent = self.missing()
        if absent:
            raise MissingDependencyError(absent)


def describe_missing_dependencies(missing: Sequence[RequiredModule]) -> str:
    """Собирает инструкцию для сообщения об отсутствующих модулях."""
    lines = [
        "Генератору демо-данных не хватает Python-модулей:",
    ]
    for module in missing:
        lines.append(f"  • {module.name} ({module.package}) — нужен для: {module.purpose}")
    packages = " ".join(sorted({module.package for module in missing}))
    lines.extend(
        (
            "",
            "Установите их в то же окружение, из которого запускаете генератор:",
            f"    pip install {packages}",
            "",
            "Проще всего использовать окружение с зависимостями сервисов — в нём",
            "уже есть все четыре модуля (services/ocr_service/requirement.txt):",
            "    python -m venv .venv",
            "    ./.venv/bin/pip install -r services/ocr_service/requirement.txt",
            "    ./.venv/bin/python tools/gen_demo_data.py",
            "",
            "Ничего не записано: проверка выполняется до первой записи на диск.",
        ),
    )
    return "\n".join(lines)


class ArtifactPublisher:
    """Подменяет итоговые артефакты результатами промежуточной сборки.

    Сначала предыдущая версия артефакта уводится в сторону (``*.previous``),
    затем на её место встаёт новая, и только после этого старая удаляется.
    Благодаря этому в любой момент времени на диске есть либо полный прежний,
    либо полный новый набор: полузаписанного состояния не остаётся.
    """

    #: Суффикс для предыдущей версии артефакта на время подмены.
    PREVIOUS_SUFFIX = ".previous"

    def publish(self, artifacts: Mapping[Path, Path]) -> list[Path]:
        """Заменяет артефакты содержимым staging.

        Args:
            artifacts: соответствие «источник → итоговый путь».

        Returns:
            list[Path]: итоговые файлы (каталоги развёрнуты в список файлов).

        Raises:
            FileNotFoundError: источника в staging нет — сборка неполная.
        """
        for source, _ in artifacts.items():
            if not source.exists():
                raise FileNotFoundError(f"нет собранного артефакта {source}")
        for _, target in artifacts.items():
            target.parent.mkdir(parents=True, exist_ok=True)

        displaced = [(target, self._displace(target)) for _, target in artifacts.items()]
        published: list[Path] = []
        for source, target in artifacts.items():
            shutil.move(str(source), str(target))
            published.extend(self._files_of(target))
        for _, previous in displaced:
            self._remove(previous)
        return published

    @staticmethod
    def _files_of(target: Path) -> list[Path]:
        """Файлы артефакта: для каталога — рекурсивно, для файла — он сам."""
        if target.is_dir():
            return sorted(path for path in target.rglob("*") if path.is_file())
        return [target]

    def _displace(self, target: Path) -> Path | None:
        """Уводит прежний артефакт в сторону; ``None``, если его не было."""
        if not target.exists():
            return None
        previous = target.with_name(target.name + self.PREVIOUS_SUFFIX)
        self._remove(previous)
        shutil.move(str(target), str(previous))
        return previous

    @staticmethod
    def _remove(path: Path | None) -> None:
        """Удаляет файл или каталог, если он существует."""
        if path is None or not path.exists():
            return
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


class RandomSource:
    """Выдаёт независимые детерминированные потоки случайных чисел.

    Поток на домен (``organizations``, ``letters``, …) нужен, чтобы добавление
    новой сущности не сдвигало значения уже существующих: при одном общем
    ``random.Random`` любой новый вызов меняет всю последующую
    последовательность и фикстуры «плывут».
    """

    def __init__(self, seed: int) -> None:
        self._seed = seed

    def stream(self, domain: str) -> random.Random:
        """Возвращает генератор, привязанный к имени домена."""
        digest = hashlib.sha256(f"{self._seed}:{domain}".encode("utf-8")).digest()
        return random.Random(int.from_bytes(digest[:8], "big"))


# ──────────────────────────────────────────────────────────────────────────────
# Псевдоэмбеддинги
# ──────────────────────────────────────────────────────────────────────────────


class EmbeddingFactory:
    """Считает детерминированный вектор по тексту.

    Алгоритм (``sha256-seeded-gauss-v1``): SHA-256 от текста задаёт зерно
    генератора, вектор — нормализованный гауссов шум размерности
    :data:`EMBEDDING_DIMENSION`. Одна и та же строка всегда даёт один и тот же
    вектор, поэтому демо и проверки воспроизводимы.

    Тот же алгоритм реализован в ``mocks/ollama_mock/app/embedder.py``: фикстуры
    и рантайм должны давать согласованные вектора.
    """

    def __init__(self, dimension: int = EMBEDDING_DIMENSION) -> None:
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        """Размерность вектора."""
        return self._dimension

    def vector(self, text: str) -> list[float]:
        """Возвращает нормализованный вектор для строки."""
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        source = random.Random(int(digest, 16))
        raw = [source.gauss(0.0, 1.0) for _ in range(self._dimension)]
        return self._normalize(raw)

    def vector_literal(self, text: str) -> str:
        """Вектор в формате pgvector: ``[0.1,0.2,...]``."""
        return "[" + ",".join(f"{value:.6f}" for value in self.vector(text)) + "]"

    @staticmethod
    def _normalize(values: list[float]) -> list[float]:
        """Приводит вектор к единичной длине (косинусное расстояние осмысленно)."""
        norm = math.sqrt(sum(value * value for value in values)) or 1.0
        return [value / norm for value in values]


# ──────────────────────────────────────────────────────────────────────────────
# Модель документа и его текста
# ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DocumentBlueprint:
    """Описание одного синтетического документа до рендеринга.

    Attributes:
        document_id: ``__id`` документа в моке ELMA365.
        app: Приложение ELMA в виде ``namespace/code``.
        doc_kind: Значение ``document_index_journal.doc_kind``.
        title: ``__name`` документа.
        subject: Тема письма/предмет договора.
        sections: Абзацы тела документа (уже вымышленные).
        file_id: Идентификатор файла в моке ELMA365.
        extension: Расширение файла без точки.
        encoding: Кодировка текстовых файлов (только для ``txt``).
        paragraphs: Число страниц-абзацев для «сканов».
    """

    document_id: str
    app: str
    doc_kind: str
    title: str
    subject: str
    sections: tuple[str, ...]
    file_id: str
    extension: str
    encoding: str = "utf-8"
    paragraphs: int = 1

    @property
    def file_name(self) -> str:
        """Имя файла документа (латиница: имена файлов не несут PII)."""
        return f"{self.document_id}.{self.extension}"

    @property
    def file_relative_path(self) -> str:
        """Путь файла относительно ``demo/data``."""
        return f"{self.doc_kind}/{self.file_name}"

    @property
    def full_text(self) -> str:
        """Полный текст документа: заголовок и абзацы."""
        return "\n\n".join((self.title, *self.sections))

    @property
    def metadata(self) -> dict[str, Any]:
        """Метаданные, которые n8n-мок кладёт в векторное хранилище."""
        return {
            "doc_kind": self.doc_kind,
            "document_id": self.document_id,
            "title": self.title,
            "subject": self.subject,
            "app": self.app,
        }


class BlueprintFactory:
    """Собирает список документов демо-стенда.

    Набор фиксирован: 5 входящих писем, 4 исходящих, 3 + 2 договора и
    3 произвольных документа. Форматы распределены так, чтобы были
    задействованы все ветки конвертера ``ocr_service``: ``.docx``, ``.pdf``,
    ``.rtf``, ``.xlsx``, ``.txt`` (``utf-8`` и ``cp1251``) и ``.png``-скан.
    """

    #: Форматы по порядку назначения документам.
    _FORMAT_CYCLE: tuple[str, ...] = ("docx", "pdf", "rtf", "xlsx", "txt", "png")

    def __init__(self, catalog: Catalog, rng: random.Random) -> None:
        self._catalog = catalog
        self._rng = rng

    def build(self) -> list[DocumentBlueprint]:
        """Возвращает полный список документов."""
        blueprints: list[DocumentBlueprint] = []
        blueprints.extend(self._letters(incoming=True, count=5))
        blueprints.extend(self._letters(incoming=False, count=4))
        blueprints.extend(self._contracts(incoming=True, count=3))
        blueprints.extend(self._contracts(incoming=False, count=2))
        blueprints.extend(self._generic_documents(count=3))
        return self._with_legacy_text_encoding(blueprints)

    def _with_legacy_text_encoding(
        self,
        blueprints: list[DocumentBlueprint],
    ) -> list[DocumentBlueprint]:
        """Переводит один текстовый файл в ``cp1251``.

        Конвертер ``ocr_service`` определяет кодировку текста перебором
        (``utf-8-sig`` → ``cp1251``). Чтобы эта ветка была задействована в
        демо, ровно один ``.txt`` записывается в ``cp1251``. Кодировка
        назначается по факту формата, а не по номеру документа: иначе выбор
        кодировки зависел бы от раскладки форматов.
        """
        result = list(blueprints)
        converted = 0
        for index, blueprint in enumerate(result):
            if blueprint.extension != "txt":
                continue
            converted += 1
            if converted == 2:
                result[index] = replace(blueprint, encoding="cp1251")
        return result

    # ── приложения ──────────────────────────────────────────────────────────

    def _letters(self, *, incoming: bool, count: int) -> list[DocumentBlueprint]:
        """Письма канцелярии."""
        doc_kind = "incoming_correspondence" if incoming else "outgoing_correspondence"
        app = f"chancellery/{doc_kind}"
        prefix = "in" if incoming else "out"
        documents: list[DocumentBlueprint] = []
        for index in range(1, count + 1):
            counterparty = self._catalog.counterparty(index)
            subject = self._catalog.letter_subjects[index % len(self._catalog.letter_subjects)]
            document_id = f"demo-{prefix}-{index:03d}"
            documents.append(
                DocumentBlueprint(
                    document_id=document_id,
                    app=app,
                    doc_kind=doc_kind,
                    title=f"Письмо № {100 + index}/{self._year()} от {counterparty}",
                    subject=subject,
                    sections=self._letter_sections(
                        counterparty=counterparty,
                        subject=subject,
                        incoming=incoming,
                        index=index,
                    ),
                    file_id=self._file_id(document_id),
                    extension=self._format_for(document_kind=doc_kind, index=index),
                ),
            )
        return documents

    def _contracts(self, *, incoming: bool, count: int) -> list[DocumentBlueprint]:
        """Договоры договорного раздела."""
        doc_kind = "incoming_contract" if incoming else "outgoing_contract"
        app = f"contract_management/{doc_kind}"
        prefix = "contract-in" if incoming else "contract-out"
        documents: list[DocumentBlueprint] = []
        for index in range(1, count + 1):
            counterparty = self._catalog.counterparty(index + 2)
            subject = self._catalog.contract_subjects[index % len(self._catalog.contract_subjects)]
            document_id = f"demo-{prefix}-{index:03d}"
            documents.append(
                DocumentBlueprint(
                    document_id=document_id,
                    app=app,
                    doc_kind=doc_kind,
                    title=f"Договор № {200 + index}-{self._year()} с {counterparty}",
                    subject=subject,
                    sections=self._contract_sections(
                        counterparty=counterparty,
                        subject=subject,
                        index=index,
                    ),
                    file_id=self._file_id(document_id),
                    extension=self._format_for(document_kind=doc_kind, index=index),
                ),
            )
        return documents

    def _generic_documents(self, *, count: int) -> list[DocumentBlueprint]:
        """Произвольные документы договорного раздела (сметы, КС-2, КС-3)."""
        documents: list[DocumentBlueprint] = []
        for index in range(1, count + 1):
            subject = self._catalog.generic_subjects[index % len(self._catalog.generic_subjects)]
            document_id = f"demo-generic-{index:03d}"
            documents.append(
                DocumentBlueprint(
                    document_id=document_id,
                    app="contract_management/generic_document",
                    doc_kind="generic_document",
                    title=f"{subject} № {300 + index}",
                    subject=subject,
                    sections=self._generic_sections(subject=subject, index=index),
                    file_id=self._file_id(document_id),
                    # Сметы удобно показывать таблицей, акты — сканом.
                    extension=("xlsx", "png", "pdf")[index % 3],
                ),
            )
        return documents

    # ── вспомогательное ─────────────────────────────────────────────────────

    def _format_for(self, *, document_kind: str, index: int) -> str:
        """Формат файла: разный для документов одного типа.

        Так в демо одновременно есть Word, PDF, RTF, Excel, текст и скан, и
        проверяющему видно, что конвейер работает с каждым из них.
        """
        offset = sum(ord(char) for char in document_kind) + index
        return self._FORMAT_CYCLE[offset % len(self._FORMAT_CYCLE)]

    @staticmethod
    def _file_id(document_id: str) -> str:
        """Идентификатор файла в моке ELMA365."""
        return f"file-{document_id.removeprefix('demo-')}"

    @staticmethod
    def _year() -> int:
        """Год документов демо-стенда."""
        return 2026

    def _letter_sections(
        self,
        *,
        counterparty: str,
        subject: str,
        incoming: bool,
        index: int,
    ) -> tuple[str, ...]:
        """Тело письма."""
        director = self._catalog.person(index)
        city = self._catalog.city(index)
        amount = self._money(120_000 + index * 37_000)
        if incoming:
            return (
                f"{counterparty}, {city}",
                f"Уважаемые коллеги! Направляем вам сведения по вопросу: {subject.lower()}.",
                f"Сумма по предварительной оценке — {amount} руб., срок — "
                f"{10 + index} рабочих дней с даты согласования.",
                f"Ответственное лицо: {director}. Просим подтвердить получение письма.",
                f"Приложение: проект документа на {index + 1} листах.",
            )
        return (
            f"{self._catalog.our_company}, {city}",
            f"Уважаемые коллеги! В ответ на ваш запрос сообщаем по вопросу: {subject.lower()}.",
            f"Предлагаемая стоимость — {amount} руб. без НДС, срок выполнения — "
            f"{5 + index} рабочих дней.",
            f"Подписант: {director}, {self._catalog.our_company}.",
            "Настоящее письмо сформировано автоматически для демонстрационного стенда.",
        )

    def _contract_sections(
        self,
        *,
        counterparty: str,
        subject: str,
        index: int,
    ) -> tuple[str, ...]:
        """Тело договора."""
        amount = self._money(900_000 + index * 410_000)
        return (
            f"Предмет договора: {subject.lower()}.",
            f"Исполнитель: {self._catalog.our_company}. Заказчик: {counterparty}.",
            f"Общая стоимость работ по договору — {amount} руб., НДС включён.",
            f"Срок выполнения работ — {30 + index * 5} календарных дней "
            f"с даты подписания.",
            "Порядок оплаты: аванс 30 %, окончательный расчёт — в течение "
            "10 банковских дней после подписания акта.",
            f"Ответственный за исполнение: {self._catalog.person(index)}.",
        )

    def _generic_sections(self, *, subject: str, index: int) -> tuple[str, ...]:
        """Тело сметы или акта."""
        amount = self._money(45_000 + index * 26_000)
        service = self._catalog.services[index % len(self._catalog.services)]
        return (
            f"Наименование: {subject}.",
            f"Вид работ: {service}.",
            f"Стоимость без НДС — {amount} руб.",
            f"Позиций в документе: {index + 2}. Проверено: {self._catalog.person(index)}.",
        )

    @staticmethod
    def _money(roubles: int) -> str:
        """Сумма в виде строки с разделителями разрядов."""
        return f"{roubles:,}".replace(",", " ")


# ──────────────────────────────────────────────────────────────────────────────
# Рендеринг документов
# ──────────────────────────────────────────────────────────────────────────────


class ZipArtifactNormalizer:
    """Делает OOXML-файлы (``.docx``, ``.xlsx``) воспроизводимыми побайтово.

    ``python-docx`` и ``openpyxl`` пишут в архив текущее время и дату сборки в
    ``docProps/core.xml``. Из-за этого один и тот же документ при повторной
    генерации отличается, и требование «повторный запуск даёт те же файлы» не
    выполняется. Архив пересобирается с постоянной датой записей, а
    ``created``/``modified`` в свойствах заменяются фиксированным значением.
    """

    #: Постоянная дата записей архива (ZipInfo требует кортеж из 6 чисел).
    FIXED_ZIP_DATETIME = (2026, 1, 1, 0, 0, 0)

    #: Постоянные метки в ``docProps/core.xml`` (формат W3CDTF).
    FIXED_TIMESTAMP = "2026-01-01T00:00:00Z"

    #: Свойства, значение которых зависит от времени сборки.
    _TIMESTAMP_TAGS = ("dcterms:created", "dcterms:modified")

    #: Расширения, к которым применяется нормализация.
    extensions: frozenset[str] = frozenset({"docx", "xlsx"})

    def normalize(self, target: Path) -> None:
        """Пересобирает архив с фиксированными метками времени."""
        import zipfile

        with zipfile.ZipFile(target) as source:
            members = [
                (self._fixed_info(info), self._patched_payload(info, source))
                for info in source.infolist()
            ]
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as result:
            for info, payload in members:
                result.writestr(info, payload)

    def _fixed_info(self, info: zipfile.ZipInfo) -> "zipfile.ZipInfo":
        """Копия ZipInfo с постоянной датой и без лишних внешних атрибутов."""
        fixed = zipfile.ZipInfo(info.filename, date_time=self.FIXED_ZIP_DATETIME)
        fixed.compress_type = info.compress_type
        fixed.external_attr = info.external_attr
        return fixed

    def _patched_payload(self, info: zipfile.ZipInfo, source: Any) -> bytes:
        """Содержимое записи; для ``core.xml`` подменяются метки времени."""
        payload = source.read(info.filename)
        if info.filename != "docProps/core.xml":
            return payload
        text = payload.decode("utf-8", errors="replace")
        for tag in self._TIMESTAMP_TAGS:
            text = re.sub(
                rf"(<{tag}[^>]*>)[^<]*(</{tag}>)",
                rf"\g<1>{self.FIXED_TIMESTAMP}\g<2>",
                text,
            )
        return text.encode("utf-8")


class DocumentRenderer(Protocol):
    """Рендерер документа одного формата."""

    extension: str

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает документ в файл ``target``."""
        ...


class FontResolver:
    """Находит TTF-шрифт с поддержкой кириллицы.

    PDF и PNG без кириллического шрифта получаются из квадратов, поэтому путь
    к шрифту — обязательная часть генерации, а не деталь оформления. Список
    кандидатов покрывает Debian/Ubuntu (``fonts-dejavu-core``,
    ``fonts-liberation``) и macOS.
    """

    CANDIDATES: tuple[str, ...] = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    )

    def resolve(self) -> Path:
        """Возвращает путь к первому найденному шрифту.

        Raises:
            FileNotFoundError: ни один подходящий шрифт не найден.
        """
        for candidate in self.CANDIDATES:
            path = Path(candidate)
            if path.is_file():
                return path
        raise FileNotFoundError(
            "Не найден TTF-шрифт с кириллицей. Установите пакет "
            "fonts-dejavu-core (Debian/Ubuntu) или fonts-liberation и "
            "запустите генератор снова. Искали: "
            + ", ".join(self.CANDIDATES),
        )


class TextLayout:
    """Раскладывает текст документа на строки для растровых форматов.

    Единая точка переноса строк: и PDF (PyMuPDF), и PNG-скан (Pillow) должны
    показывать одинаковый текст, поэтому перенос не дублируется в двух
    рендерерах.
    """

    def __init__(self, width_chars: int, lines_per_page: int) -> None:
        self._width_chars = width_chars
        self._lines_per_page = lines_per_page

    def lines(self, blueprint: DocumentBlueprint) -> list[str]:
        """Строки документа с сохранением пустых строк между абзацами."""
        result: list[str] = []
        for paragraph in blueprint.full_text.split("\n"):
            if not paragraph.strip():
                result.append("")
                continue
            result.extend(self._wrap(paragraph))
        return result

    def pages(self, blueprint: DocumentBlueprint) -> list[list[str]]:
        """Страницы по ``lines_per_page`` строк."""
        lines = self.lines(blueprint)
        pages = [
            lines[start : start + self._lines_per_page]
            for start in range(0, len(lines), self._lines_per_page)
        ]
        return pages or [[""]]

    def _wrap(self, paragraph: str) -> list[str]:
        """Переносит абзац по словам, не разрывая длинные слова."""
        words = paragraph.split()
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate) <= self._width_chars:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = word
        if current:
            lines.append(current)
        return lines


class DocxRenderer:
    """Рендерер ``.docx`` (python-docx)."""

    extension = "docx"

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает документ Word."""
        from docx import Document  # локальный импорт: нужен только этому рендереру
        from docx.shared import Pt

        document = Document()
        document.add_heading(blueprint.title, level=1)
        document.add_paragraph(f"Тема: {blueprint.subject}")
        for section in blueprint.sections:
            paragraph = document.add_paragraph(section)
            paragraph.runs[0].font.size = Pt(12)
        document.save(target)


class PdfRenderer:
    """Рендерер ``.pdf`` с извлекаемым текстовым слоем (PyMuPDF).

    Почему PyMuPDF, а не reportlab: генератор обязан работать в том же
    окружении, что и сервисы (``services/ocr_service/requirement.txt``), иначе
    первый же шаг «Быстрого старта» требует необъявленной установки. PyMuPDF
    там уже есть и используется самим ``ocr_service`` для работы с PDF.

    Кириллица требует встроенного TTF: базовые шрифты PDF её не содержат.
    Шрифт встраивается целиком (``subset_fonts`` требует fontTools, которого в
    зависимостях нет) — это ~400 КиБ на файл, зато текст остаётся извлекаемым.

    Воспроизводимость: ``no_new_id=True`` убирает случайный ``/ID`` в трейлере,
    фиксированные ``creationDate``/``modDate`` — даты сборки. Без этого один и
    тот же документ отличается при повторной генерации.
    """

    extension = "pdf"

    #: Геометрия страницы A4 в пунктах (1 pt = 1/72 дюйма).
    PAGE_WIDTH = 595.0
    PAGE_HEIGHT = 842.0
    MARGIN = 56.0
    FONT_SIZE = 11.0
    LEADING = 15.0

    #: Имя шрифта внутри PDF и фиксированные даты сборки.
    FONT_NAME = "DemoCyrillic"
    FIXED_PDF_DATE = "D:20260101000000Z"

    def __init__(self, layout: TextLayout, font_path: Path) -> None:
        self._layout = layout
        self._font_path = font_path

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает PDF с текстовым слоем."""
        import fitz

        document = fitz.open()
        for page_lines in self._layout.pages(blueprint):
            page = document.new_page(width=self.PAGE_WIDTH, height=self.PAGE_HEIGHT)
            y = self.MARGIN + self.FONT_SIZE
            for line in page_lines:
                page.insert_text(
                    (self.MARGIN, y),
                    line,
                    fontsize=self.FONT_SIZE,
                    fontname=self.FONT_NAME,
                    fontfile=str(self._font_path),
                )
                y += self.LEADING
        document.set_metadata(self._metadata(blueprint))
        document.save(
            str(target),
            garbage=3,
            deflate=True,
            deflate_fonts=True,
            # Без этого MuPDF пишет случайный /ID и файл перестаёт быть
            # воспроизводимым.
            no_new_id=True,
        )
        document.close()

    def _metadata(self, blueprint: DocumentBlueprint) -> dict[str, str]:
        """Метаданные PDF с фиксированными датами сборки."""
        return {
            "title": blueprint.title,
            "author": "",
            "subject": blueprint.subject,
            "keywords": "",
            "creator": "",
            "producer": "",
            "creationDate": self.FIXED_PDF_DATE,
            "modDate": self.FIXED_PDF_DATE,
        }


class RtfRenderer:
    """Рендерер ``.rtf``.

    RTF пишется вручную: библиотеки в списке зависимостей нет, а формат прост.
    Не-ASCII символы кодируются escape-последовательностью ``\\uN?`` —
    единственный переносимый способ записи кириллицы в RTF.
    """

    extension = "rtf"

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает RTF-документ."""
        body = "\\par\n".join(self._escape(part) for part in blueprint.full_text.split("\n"))
        content = (
            "{\\rtf1\\ansi\\ansicpg1251\\deff0"
            "{\\fonttbl{\\f0\\fnil\\fcharset204 Times New Roman;}}"
            "\\f0\\fs24 " + body + "}"
        )
        target.write_text(content, encoding="ascii")

    @staticmethod
    def _escape(text: str) -> str:
        """Экранирует символы RTF и переводит не-ASCII в ``\\uN?``."""
        escaped: list[str] = []
        for char in text:
            if char in "\\{}":
                escaped.append("\\" + char)
            elif ord(char) < 128:
                escaped.append(char)
            else:
                escaped.append(f"\\u{ord(char)}?")
        return "".join(escaped)


class XlsxRenderer:
    """Рендерер ``.xlsx`` (openpyxl): текст документа разложен по строкам."""

    extension = "xlsx"

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает книгу Excel с одним листом."""
        from openpyxl import Workbook
        from openpyxl.styles import Font

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Документ"
        sheet["A1"] = blueprint.title
        sheet["A1"].font = Font(bold=True, size=13)
        sheet["A2"] = f"Тема: {blueprint.subject}"
        for offset, section in enumerate(blueprint.sections, start=4):
            sheet.cell(row=offset, column=1, value=section)
        sheet.column_dimensions["A"].width = 90
        workbook.save(target)


class TxtRenderer:
    """Рендерер ``.txt`` с настраиваемой кодировкой."""

    extension = "txt"

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает текстовый файл.

        Кодировка берётся из blueprint: часть файлов пишется в ``cp1251``,
        чтобы проверить ветку автоопределения кодировки в конвертере.
        """
        target.write_bytes(blueprint.full_text.encode(blueprint.encoding, errors="replace"))


class ScanRenderer:
    """Рендерер ``.png``: «скан» страницы с текстом (Pillow)."""

    extension = "png"

    #: Геометрия страницы и текста.
    PAGE_SIZE = (1240, 1754)
    MARGIN = 90
    FONT_SIZE = 26
    LINE_HEIGHT = 40
    TEXT_COLOR = (24, 24, 24)
    BACKGROUND = (252, 251, 248)

    def __init__(self, layout: TextLayout, font_path: Path) -> None:
        self._layout = layout
        self._font_path = font_path

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Записывает первую страницу документа как изображение-скан."""
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", self.PAGE_SIZE, self.BACKGROUND)
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(self._font_path), self.FONT_SIZE)

        y = self.MARGIN
        for line in self._layout.pages(blueprint)[0]:
            draw.text((self.MARGIN, y), line, font=font, fill=self.TEXT_COLOR)
            y += self.LINE_HEIGHT
        draw.rectangle(
            (24, 24, self.PAGE_SIZE[0] - 24, self.PAGE_SIZE[1] - 24),
            outline=(180, 180, 180),
            width=2,
        )
        image.save(target, format="PNG")


class RendererRegistry:
    """Выбирает рендерер по расширению (стратегия вместо ``if/elif``)."""

    def __init__(self, renderers: Iterable[DocumentRenderer]) -> None:
        self._renderers: dict[str, DocumentRenderer] = {}
        for renderer in renderers:
            if renderer.extension in self._renderers:
                raise ValueError(f"Рендерер для .{renderer.extension} уже зарегистрирован")
            self._renderers[renderer.extension] = renderer

    @property
    def extensions(self) -> tuple[str, ...]:
        """Поддерживаемые расширения."""
        return tuple(sorted(self._renderers))

    def render(self, blueprint: DocumentBlueprint, target: Path) -> None:
        """Рендерит документ подходящим рендерером.

        Raises:
            KeyError: расширение не поддержано.
        """
        renderer = self._renderers.get(blueprint.extension)
        if renderer is None:
            raise KeyError(
                f"Нет рендерера для .{blueprint.extension}. "
                f"Доступны: {', '.join(self.extensions)}",
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        renderer.render(blueprint, target)


# ──────────────────────────────────────────────────────────────────────────────
# Запись JSON-фикстур
# ──────────────────────────────────────────────────────────────────────────────


class JsonWriter:
    """Пишет JSON-фикстуры в едином формате: UTF-8, отступы, перевод строки."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def write(self, name: str, payload: Any) -> Path:
        """Записывает ``payload`` в ``<directory>/<name>``."""
        self._directory.mkdir(parents=True, exist_ok=True)
        target = self._directory / name
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
        return target


class EcmFixtureWriter:
    """Собирает JSON-фикстуры мока ELMA365 (``mocks/ecm_mock``).

    Расклад фикстур соответствует контракту Web API ELMA365 ``/pub/v1``,
    выведенному из клиентов сервисов:

    * ``ecm_apps.json`` — постраничные списки приложений (``app/<ns>/<code>/list``);
    * ``ecm_legacy_documents.json`` — списки ``ocr_service``
      (``ELMA_LIST_PATH`` / ``ELMA_OUTGOING_LIST_PATH``);
    * ``ecm_statuses.json`` — ``app/<ns>/<code>/settings/status``;
    * ``ecm_users.json`` — ``/user/list``;
    * ``ecm_crm_tasks.json`` — ``/tasks/list``;
    * ``ecm_process_instances.json`` — ``/bpm/instance/bytemplate/.../list``;
    * ``ecm_files.json`` — реестр файлов: ``file_id`` → путь внутри ``demo/data``.
    """

    #: Файл-запись ELMA: идентификаторы, создаваемые генератором.
    def __init__(
        self,
        *,
        catalog: Catalog,
        rng: random.Random,
        blueprints: Sequence[DocumentBlueprint],
        json_writer: JsonWriter,
    ) -> None:
        self._catalog = catalog
        self._rng = rng
        self._blueprints = list(blueprints)
        self._writer = json_writer
        self._files: dict[str, dict[str, str]] = {}
        self._records: dict[str, dict[str, Any]] | None = None

    def records_by_document_id(self) -> dict[str, dict[str, Any]]:
        """Элементы приложений по ``__id`` (кэш; используется сидом).

        Сид пишет ``task.metadata`` ровно в той форме, в какой её собирает
        sync_service из ответа ELMA365. Чтобы форма не разъезжалась с
        фикстурами, метаданные строятся из того же элемента приложения.
        """
        if self._records is None:
            self._records = {
                blueprint.document_id: self._app_record(blueprint)
                for blueprint in self._blueprints
            }
        return self._records

    def write_all(self) -> list[Path]:
        """Записывает все фикстуры ECM и возвращает список путей."""
        written = [
            self._writer.write("ecm_apps.json", self._apps()),
            self._writer.write("ecm_legacy_documents.json", self._legacy_documents()),
            self._writer.write("ecm_statuses.json", self._statuses()),
            self._writer.write("ecm_users.json", self._users()),
            self._writer.write("ecm_crm_tasks.json", self._crm_tasks()),
            self._writer.write("ecm_process_instances.json", self._process_instances()),
            self._writer.write("ecm_files.json", self._file_registry()),
        ]
        return written

    # ── приложения ──────────────────────────────────────────────────────────

    def _apps(self) -> dict[str, Any]:
        """Списки всех приложений, которые обходят сервисы."""
        apps: dict[str, list[dict[str, Any]]] = {}
        for blueprint in self._blueprints:
            apps.setdefault(blueprint.app, []).append(self._app_record(blueprint))
        apps["_clients/_leads"] = self._deals()
        apps["_clients/_companies"] = self._companies()
        apps["contract_management/commercial_offer"] = self._offers()
        apps["contract_management/additional_agreements"] = self._addendums()
        apps["_project_management/_project"] = self._projects()
        apps["_project_management/_project_plan"] = self._project_plans()
        apps["_project_management/_project_plan_element"] = self._plan_elements()
        apps["_project_management/_project_task"] = self._project_tasks()
        apps["_system_catalogs/company_activities"] = self._activities()
        apps["system_repositories/closed_deals_report"] = []
        return {"apps": apps}

    def _app_record(self, blueprint: DocumentBlueprint) -> dict[str, Any]:
        """Элемент приложения-документа в форме ответа ELMA365.

        Поле ``url`` намеренно отсутствует: абсолютный адрес скачивания
        подставляет мок (``ECM_PUBLIC_BASE_URL``), иначе имя контейнера
        попало бы в фикстуры. Мок включает ``url`` для любого элемента,
        у которого есть ``__file``.
        """
        record: dict[str, Any] = {
            "__id": blueprint.document_id,
            "__name": blueprint.title,
            "__createdAt": self._timestamp(blueprint.document_id, days_ago=14),
            "__updatedAt": self._timestamp(blueprint.document_id, days_ago=7),
            "__file": [blueprint.file_id],
            "subject": blueprint.subject,
            "description": blueprint.sections[0],
            "__status": {"status": 2, "name": "Действует"},
            "__deletedAt": None,
        }
        record.update(self._specific_fields(blueprint))
        return record

    def _specific_fields(self, blueprint: DocumentBlueprint) -> dict[str, Any]:
        """Специфичные поля приложения (контракт SYNC_CONTRACT §5)."""
        basis = sum(ord(char) for char in blueprint.document_id)
        if blueprint.doc_kind == "incoming_correspondence":
            return {
                "counterparty": [f"company-{basis % 5 + 1:03d}"],
                "decisionMaker": [f"user-{basis % 4 + 1:03d}"],
                "__register_name": "Входящая корреспонденция",
                "registrationDate": self._timestamp(blueprint.document_id, days_ago=14),
                "outgoingCorrespondence": [],
            }
        if blueprint.doc_kind == "outgoing_correspondence":
            return {
                "counterparty": [f"company-{basis % 5 + 1:03d}"],
                "legalEntity": [f"company-{basis % 5 + 1:03d}"],
                "signer": [f"user-{basis % 4 + 1:03d}"],
                "contacts": [],
                "approvers": [],
                "documentContent": blueprint.sections[0],
                "deliveryMethod": "email",
                "requiresReply": False,
                "isApprovalRequired": True,
            }
        if blueprint.doc_kind in ("incoming_contract", "outgoing_contract"):
            fields: dict[str, Any] = {
                "title": blueprint.title,
                "counterparty": [f"company-{basis % 5 + 1:03d}"],
                "contractNumber": f"{200 + basis % 900}/{BlueprintFactory._year()}",
                "contractDate": self._timestamp(blueprint.document_id, days_ago=30),
                "contractDuration": 12,
                "ourCompany": [self._our_company_id()],
                "responsible": [f"user-{basis % 4 + 1:03d}"],
            }
            if blueprint.doc_kind == "incoming_contract":
                fields["contractAmount"] = self._money(900_000 + basis % 500_000)
            else:
                fields["contractAmount"] = self._money(1_200_000 + basis % 700_000)
                fields["project"] = ["project-001"]
                fields["deal"] = ["deal-001"]
                fields["genericDocuments"] = []
                fields["additionalAgreements"] = []
            return fields
        return {
            "shortTitle": blueprint.subject,
            "description": blueprint.sections[0],
            "project": ["project-001"],
            "deal": ["deal-001"],
            "counterparty": [f"company-{basis % 5 + 1:03d}"],
        }

    # ── справочники ─────────────────────────────────────────────────────────

    def _deals(self) -> list[dict[str, Any]]:
        """Сделки CRM: открытые и успешно закрытая (для отчёта закрытых сделок)."""
        statuses = (
            ("deal-001", "active", 1, "Реконструкция подстанции «Демо-1»"),
            ("deal-002", "deferred", 8, "Модернизация узла связи «Примерово»"),
            ("deal-003", "active", 9, "Строительство склада «Ромашка-Юг»"),
            ("deal-004", "closed_success", 5, "Поставка оборудования «Вектор»"),
        )
        return [
            {
                "__id": deal_id,
                "__name": name,
                "status": [{"code": status, "name": self._deal_status_name(status)}],
                "__status": {"status": status_id, "name": self._deal_status_name(status)},
                "_owner": [f"user-{index:03d}"],
                "_companies": [f"company-{index:03d}"],
                "dealAmount": {"cents": (900_000 + index * 210_000) * 100, "currency": "RUB"},
                "priority": [{"code": "medium", "name": "Средний"}],
                "description": f"Демонстрационная сделка: {name}",
                "dealStartDate": self._timestamp(deal_id, days_ago=60),
                "_lastActivity": self._timestamp(deal_id, days_ago=3),
                "__createdAt": self._timestamp(deal_id, days_ago=90),
                "__updatedAt": self._timestamp(deal_id, days_ago=2),
                "__statusChangedAt": self._timestamp(deal_id, days_ago=5),
                "dealCloseDate": self._timestamp(deal_id, days_ago=5),
                "projectBudget": [],
                "commercialOffers": [],
                "__tasks": [],
                "url": None,
                "__deletedAt": None,
            }
            for index, (deal_id, status, status_id, name) in enumerate(statuses, start=1)
        ]

    @staticmethod
    def _deal_status_name(status_code: str) -> str:
        """Человекочитаемое имя статуса сделки (совпадает с доменом сервиса)."""
        return {
            "active": "Активна",
            "deferred": "Отложен",
            "closed_success": "Закрыта успешно",
            "closed_failure": "Закрыта неуспешно",
        }[status_code]

    def _companies(self) -> list[dict[str, Any]]:
        """Компании и ИП."""
        records: list[dict[str, Any]] = []
        for index, name in enumerate(self._catalog.counterparties, start=1):
            is_individual = name.startswith("ИП")
            records.append(
                {
                    "__id": f"company-{index:03d}",
                    "__name": name,
                    "_inn": f"77000000{index:02d}",
                    "_legalName": name,
                    "subjectLegalForm": is_individual,
                    "fullNameIndividualEntity": self._catalog.person(index) if is_individual else None,
                    "shortName": name,
                    "__deletedAt": None,
                },
            )
        return records

    def _users(self) -> dict[str, Any]:
        """Пользователи ELMA365."""
        return {
            "users": [
                {
                    "__id": f"user-{index:03d}",
                    "__name": name,
                    "email": f"user{index}@example.com",
                    "__deletedAt": None,
                }
                for index, name in enumerate(self._catalog.persons, start=1)
            ],
        }

    def _crm_tasks(self) -> dict[str, Any]:
        """Задачи CRM по шаблонам (``/tasks/list``).

        На каждый шаблон и каждую сделку создаются две задачи: открытая
        (``in_progress``) и закрытая (``closed``). Так analytics_service
        получает непустой ответ и в ветке открытых задач
        (``filter.tf.state="in_progress"``), и в ветке закрытых
        (``filter.tf.state="closed"``).
        """
        templates = (
            "_clients._leads:_call",
            "_clients._leads:_letter",
            "_clients._leads:_meeting",
            "_clients._leads:approve_budget",
        )
        tasks: list[dict[str, Any]] = []
        for index, template in enumerate(templates, start=1):
            for deal_index in (1, 3):
                for state in ("in_progress", "closed"):
                    task_id = f"crm-task-{index:02d}-{deal_index:02d}-{state}"
                    tasks.append(
                        {
                            "__id": task_id,
                            "__name": (
                                f"Демонстрационная задача {index} "
                                f"по сделке {deal_index} ({state})"
                            ),
                            "state": state,
                            "performers": [f"user-{deal_index:03d}"],
                            "__item": {"code": "_leads", "id": f"deal-{deal_index:03d}"},
                            "template": template.split(":")[-1],
                            "templateNsAndCode": template,
                            "description": "Синтетическое описание задачи для демо-стенда.",
                            "dueDate": self._timestamp(task_id, days_ago=-3),
                            "__createdAt": self._timestamp(task_id, days_ago=20),
                            "__updatedAt": self._timestamp(task_id, days_ago=2),
                            "__deletedAt": None,
                        },
                    )
        return {"tasks": tasks}

    def _offers(self) -> list[dict[str, Any]]:
        """Коммерческие предложения."""
        return [
            {
                "__id": f"offer-{index:03d}",
                "__name": f"КП № {400 + index} на {service.lower()}",
                "deal": [f"deal-{index:03d}"],
                "__status": {"status": 2, "name": "Отправлено"},
                "subject": service,
                "url": None,
                "__createdAt": self._timestamp(f"offer-{index:03d}", days_ago=25),
                "__updatedAt": self._timestamp(f"offer-{index:03d}", days_ago=10),
                "__deletedAt": None,
            }
            for index, service in enumerate(self._catalog.services, start=1)
        ]

    def _addendums(self) -> list[dict[str, Any]]:
        """Дополнительные соглашения."""
        return [
            {
                "__id": "addendum-001",
                "__name": "Доп. соглашение № 1 к договору demo-contract-out-001",
                "incomingContract": [],
                "outgoingContract": ["demo-contract-out-001"],
                "project": ["project-001"],
                "genericDocument": [],
                "__status": {"status": 2, "name": "Подписано"},
                "__statusChangedAt": self._timestamp("addendum-001", days_ago=8),
                "additionalAgreementNumber": "1/2026",
                "additionalAgreementDate": self._timestamp("addendum-001", days_ago=10),
                "url": None,
                "__createdAt": self._timestamp("addendum-001", days_ago=12),
                "__updatedAt": self._timestamp("addendum-001", days_ago=8),
                "__deletedAt": None,
            },
        ]

    def _projects(self) -> list[dict[str, Any]]:
        """Проекты (отчёт по проектам)."""
        records: list[dict[str, Any]] = []
        for index, name in enumerate(self._catalog.project_names, start=1):
            project_id = f"project-{index:03d}"
            records.append(
                {
                    "__id": project_id,
                    "__name": name,
                    "__status": {"status": 1 + index, "name": "В работе"},
                    "_current_stage": [{"__id": "stage-001", "__name": "Реализация"}],
                    "_project_manager": [f"user-{index:03d}"],
                    "companyActivities": [
                        {
                            "__id": f"activity-{index:03d}",
                            "__name": self._catalog.activity_names[index % 3],
                        },
                    ],
                    "counterparty": [f"company-{index:03d}"],
                    "_project_template": None,
                    "deal": [f"deal-{index:03d}"],
                    "_start_date": self._timestamp(project_id, days_ago=120),
                    "_end_date": self._timestamp(project_id, days_ago=-40),
                    "completionPercentage": 15 * index,
                    "shortProjectName": name.split("«")[-1].rstrip("»"),
                    "__createdAt": self._timestamp(project_id, days_ago=150),
                    "__updatedAt": self._timestamp(project_id, days_ago=4),
                    "__deletedAt": None,
                    "_current_plan": [f"plan-{index:03d}"],
                    "_archived_plans": [],
                    "_drafts": [],
                    "genericDocuments": ["demo-generic-001"],
                    "incomingContracts": ["demo-contract-in-001"],
                    "outgoingContracts": ["demo-contract-out-001"],
                    "projectBudget": [],
                    "technologicalConnectionApplication": [],
                    "projectName1c": f"ДЕМО-{index:03d}",
                },
            )
        return records

    def _project_plans(self) -> list[dict[str, Any]]:
        """Планы проектов."""
        return [
            {
                "__id": f"plan-{index:03d}",
                "__name": f"План проекта {index}",
                "__status": {"status": 2, "name": "Утверждён"},
                "_project": [f"project-{index:03d}"],
                "project": [f"project-{index:03d}"],
                "__createdAt": self._timestamp(f"plan-{index:03d}", days_ago=100),
                "__updatedAt": self._timestamp(f"plan-{index:03d}", days_ago=20),
                "__deletedAt": None,
            }
            for index in (1, 2)
        ]

    def _plan_elements(self) -> list[dict[str, Any]]:
        """Элементы планов."""
        return [
            {
                "__id": f"plan-element-{index:03d}",
                "__name": f"Этап {index}: демонстрационные работы",
                "_element_type": {"code": "task", "name": "Задача"},
                "_progress": index * 10,
                "_start_date": self._timestamp(f"plan-element-{index:03d}", days_ago=90),
                "_end_date": self._timestamp(f"plan-element-{index:03d}", days_ago=30),
                "_start_date_estimated": self._timestamp(f"plan-element-{index:03d}", days_ago=95),
                "_end_date_estimated": self._timestamp(f"plan-element-{index:03d}", days_ago=-5),
                "_project_plan": ["plan-001"],
                "_project_task": [f"project-task-{index:03d}"],
                "_responsible": [f"user-{index:03d}"],
                "_parent": None,
                "_duration": 60,
                "_constraint_type": "asap",
                "_unscheduled": False,
                "__createdAt": self._timestamp(f"plan-element-{index:03d}", days_ago=100),
                "__updatedAt": self._timestamp(f"plan-element-{index:03d}", days_ago=10),
                "__deletedAt": None,
            }
            for index in (1, 2)
        ]

    def _project_tasks(self) -> list[dict[str, Any]]:
        """Проектные задачи."""
        return [
            {
                "__id": f"project-task-{index:03d}",
                "__name": f"Проектная задача {index}",
                "__status": {"status": 2, "name": "В работе"},
                "_project": [f"project-{index:03d}"],
                "_project_ref": [f"project-{index:03d}"],
                "_start_date": self._timestamp(f"project-task-{index:03d}", days_ago=80),
                "_end_date": self._timestamp(f"project-task-{index:03d}", days_ago=-10),
                "_start_date_fact": self._timestamp(f"project-task-{index:03d}", days_ago=79),
                "_end_date_fact": None,
                "_progress": index * 25,
                "_responsible": [f"user-{index:03d}"],
                "_parent_task": None,
                "_subtasks": [],
                "_type": {"code": "work", "name": "Работа"},
                "__createdAt": self._timestamp(f"project-task-{index:03d}", days_ago=85),
                "__updatedAt": self._timestamp(f"project-task-{index:03d}", days_ago=6),
                "__deletedAt": None,
            }
            for index in (1, 2)
        ]

    def _activities(self) -> list[dict[str, Any]]:
        """Виды деятельности (справочник)."""
        return [
            {
                "__id": f"activity-{index:03d}",
                "__name": name,
                "__deletedAt": None,
            }
            for index, name in enumerate(self._catalog.activity_names, start=1)
        ]

    def _process_instances(self) -> dict[str, Any]:
        """Экземпляры процессов (``bytemplate``)."""
        instances: dict[str, list[dict[str, Any]]] = {}
        for name, code in (
            ("Реконструкция подстанции «Демо-1»", "tc_request"),
            ("Модернизация узла связи «Примерово»", "tc_process"),
        ):
            key = f"_project_management/{code}"
            instances[key] = [
                {
                    "__id": f"process-{code}-001",
                    "__name": f"Процесс: {name}",
                    "__state": "in_progress",
                    "__createdAt": self._timestamp(code, days_ago=40),
                    "__updatedAt": self._timestamp(code, days_ago=2),
                    "__tasks": {
                        "process-task-001": {
                            "__id": "process-task-001",
                            "__name": "Согласование технических условий",
                            "state": "in_progress",
                            "due_date": self._timestamp(code, days_ago=-5),
                            "performers": ["user-001"],
                            "path": "flow/approval",
                        },
                    },
                    "__branches": [],
                    "__flowHistory": {
                        "flow": [
                            {
                                "path": "flow/start",
                                "name": "Старт",
                                "type": "startEvent",
                                "createdAt": self._timestamp(code, days_ago=40),
                            },
                            {
                                "path": "flow/approval",
                                "name": "Согласование технических условий",
                                "type": "userTask",
                                "createdAt": self._timestamp(code, days_ago=30),
                            },
                        ],
                    },
                    "project": ["project-001"],
                    "_project": ["project-001"],
                    "__parent": None,
                    "__deletedAt": None,
                },
            ]
        return {"instances": instances}

    # ── статусы ─────────────────────────────────────────────────────────────

    def _statuses(self) -> dict[str, Any]:
        """``settings/status`` для приложений: id → name."""
        common = [
            {"id": 1, "name": "Черновик"},
            {"id": 2, "name": "Действует"},
            {"id": 3, "name": "Архив"},
        ]
        leads = [
            {"id": 1, "name": "Активна"},
            {"id": 5, "name": "Закрыта успешно"},
            {"id": 8, "name": "Отложен"},
            {"id": 9, "name": "В работе"},
        ]
        return {"statuses": {"*": common, "_clients/_leads": leads}}

    # ── файлы ───────────────────────────────────────────────────────────────

    def _file_registry(self) -> dict[str, Any]:
        """Реестр файлов: ``file_id`` → путь в ``demo/data`` и медиатип."""
        media_types = {
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "pdf": "application/pdf",
            "rtf": "application/rtf",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "txt": "text/plain",
            "png": "image/png",
        }
        return {
            "files": [
                {
                    "file_id": blueprint.file_id,
                    "path": blueprint.file_relative_path,
                    "name": blueprint.file_name,
                    "media_type": media_types[blueprint.extension],
                }
                for blueprint in self._blueprints
            ],
        }

    # ── устаревшие списки ocr_service ───────────────────────────────────────

    def _legacy_documents(self) -> dict[str, Any]:
        """Списки для ``ELMA_LIST_PATH`` / ``ELMA_OUTGOING_LIST_PATH``.

        ``ocr_service`` ходит в ELMA по отдельным путям из конфигурации
        (``/api/documents`` и ``/api/outgoing-documents``) и ожидает те же
        элементы, что и приложения канцелярии.
        """
        incoming = [
            self._app_record(blueprint)
            for blueprint in self._blueprints
            if blueprint.doc_kind == "incoming_correspondence"
        ]
        outgoing = [
            self._app_record(blueprint)
            for blueprint in self._blueprints
            if blueprint.doc_kind == "outgoing_correspondence"
        ]
        return {"incoming": incoming, "outgoing": outgoing}

    # ── служебное ───────────────────────────────────────────────────────────

    def _timestamp(self, key: str, *, days_ago: int) -> str:
        """Метка времени RFC 3339 (``Z``) со сдвигом на ``days_ago`` суток."""
        base = datetime(2026, 12, 1, 9, 0, 0, tzinfo=MSK)
        moment = base - timedelta(days=days_ago) + timedelta(minutes=len(key) % 60)
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _money(roubles: int) -> dict[str, Any]:
        """Денежное поле в формате ELMA365: центы и валюта."""
        return {"cents": roubles * 100, "currency": "RUB"}

    @staticmethod
    def _our_company_id() -> str:
        """Идентификатор нашей организации в справочнике компаний."""
        return "company-001"


class EcmTaskMetadataBuilder:
    """Собирает ``task.metadata`` по контракту §5 из элемента приложения.

    Повторяет ``sync_service/app/application/services/metadata_builder.py``:
    общие поля + ``doc_kind`` + специфичные поля приложения. Общие поля
    обязательны: без ``__id``/``__name``/``__createdAt`` worker_service не
    соберёт запрос к n8n — эти поля объявлены в его pydantic-схемах
    обязательными, и задача ушла бы в error вместо обработки.
    """

    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self._records = records

    def build(self, blueprint: DocumentBlueprint) -> dict[str, Any]:
        """Метаданные задачи для документа."""
        record = self._records.get(blueprint.document_id, {})
        metadata: dict[str, Any] = {
            field: record.get(field) for field in COMMON_TASK_FIELDS
        }
        metadata["doc_kind"] = blueprint.doc_kind
        for field in SPECIFIC_TASK_FIELDS.get(blueprint.doc_kind, ()):
            metadata[field] = record.get(field)
        return metadata


class N8nFixtureWriter:
    """Собирает JSON-фикстуры мока n8n (``mocks/n8n_mock``).

    Мок не «распознаёт» документы по-настоящему: он берёт заранее
    подготовленный текст по ``document_id``, а для неизвестных документов —
    шаблон. Тексты пишет генератор, поэтому «распознавание» конкретного
    демо-документа возвращает именно его содержимое.
    """

    def __init__(
        self,
        *,
        blueprints: Sequence[DocumentBlueprint],
        json_writer: JsonWriter,
    ) -> None:
        self._blueprints = list(blueprints)
        self._writer = json_writer

    def write_all(self) -> list[Path]:
        """Записывает фикстуры n8n-мока."""
        return [
            self._writer.write("n8n_documents.json", self._documents()),
            self._writer.write(
                "n8n_responses.json",
                {
                    "recognition": {
                        "default_text": (
                            "Демонстрационный документ без заранее известного "
                            "содержимого. Текст сформирован мок-распознавателем."
                        ),
                        "unknown_document_id": "unknown-document",
                    },
                    "rag": {
                        "summary": (
                            "Демонстрационная выжимка: документ обработан "
                            "мок-конвейером, схема RAG заполнена."
                        ),
                        "chunks_prefix": "Фрагмент",
                    },
                },
            ),
        ]

    def _documents(self) -> dict[str, Any]:
        """Тексты документов по ``document_id`` для «распознавания»."""
        return {
            "documents": [
                {
                    "document_id": blueprint.document_id,
                    "document_type": blueprint.doc_kind,
                    "doc_kind": blueprint.doc_kind,
                    "title": blueprint.title,
                    "raw_text": blueprint.full_text,
                }
                for blueprint in self._blueprints
            ],
        }


# ──────────────────────────────────────────────────────────────────────────────
# SQL-сид
# ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SeedPlan:
    """Что именно попадает в ``demo/seed.sql``.

    Attributes:
        indexed: документы, которые считаются уже проиндексированными
            (строка журнала ``indexed`` + чанки в векторном хранилище).
        pending_journal: документы со строкой журнала ``pending``: сверка
            поставит их в очередь.
        waiting_tasks: документы, для которых сразу создаётся задача
            ``waiting`` — конвейер виден сразу после ``docker compose up``.
        analytics_reports: готовые недельные отчёты для analytics_service.
    """

    indexed: tuple[DocumentBlueprint, ...]
    pending_journal: tuple[DocumentBlueprint, ...]
    waiting_tasks: tuple[DocumentBlueprint, ...]
    analytics_reports: tuple[dict[str, Any], ...]
    ocr_task_document_id: str


class SeedPlanBuilder:
    """Распределяет документы между состояниями демонстрационной БД.

    Логика намеренно простая и объяснимая: первые документы каждого вида уже
    проиндексированы (журнал их не переставит), следующие — ``pending``
    (сверка поставит их в очередь), а два документа получают готовую
    ``waiting``-задачу, чтобы воркер начал работу сразу после старта.
    """

    #: Документ, для которого сид создаёт задачу OCR-ветки: страниц нет,
    #: «распознавание» выполняет мок n8n.
    OCR_TASK_DOCUMENT_ID = "demo-scan-001"

    def __init__(self, blueprints: Sequence[DocumentBlueprint]) -> None:
        self._blueprints = list(blueprints)

    def build(self) -> SeedPlan:
        """Строит план сида."""
        indexed = tuple(self._blueprints[:3])
        pending = tuple(self._blueprints[3:8])
        waiting = tuple(self._blueprints[-3:-1])
        return SeedPlan(
            indexed=indexed,
            pending_journal=pending,
            waiting_tasks=waiting,
            analytics_reports=self._analytics_reports(),
            ocr_task_document_id=self.OCR_TASK_DOCUMENT_ID,
        )

    @staticmethod
    def _analytics_reports() -> tuple[dict[str, Any], ...]:
        """Два готовых недельных отчёта аналитики CRM."""
        return (
            {
                "week_start": "2026-11-30",
                "run_id": "11111111-1111-4111-8111-111111111111",
                "deals_count": 2,
                "model": "demo-llm-model",
                "report": {
                    "summary": "Демонстрационный отчёт за неделю: две активные сделки.",
                    "deals": [
                        {"deal_id": "deal-001", "score": 72, "risk_level": "low"},
                        {"deal_id": "deal-003", "score": 54, "risk_level": "medium"},
                    ],
                },
            },
            {
                "week_start": "2026-12-07",
                "run_id": "22222222-2222-4222-8222-222222222222",
                "deals_count": 1,
                "model": "demo-llm-model",
                "report": {
                    "summary": "Демонстрационный отчёт за неделю: одна отложенная сделка.",
                    "deals": [
                        {"deal_id": "deal-002", "score": 41, "risk_level": "high"},
                    ],
                },
            },
        )


class SqlValuesBuilder:
    """Собирает ``INSERT`` из списка колонок и строк значений.

    Единственная точка сборки нужна потому, что колонок и значений много
    (у векторного блока — шесть), а рассогласование между ними PostgreSQL
    сообщает только при применении: «INSERT has more target columns than
    expressions». Здесь число значений в каждой строке проверяется сразу, и
    ошибка выходит на этапе генерации, а не при ``docker compose up``.
    """

    def __init__(self, table: str, columns: Sequence[str]) -> None:
        self._table = table
        self._columns = tuple(columns)
        self._rows: list[str] = []

    @property
    def columns(self) -> tuple[str, ...]:
        """Колонки вставляемой таблицы."""
        return self._columns

    def add(self, values: Sequence[str]) -> None:
        """Добавляет строку VALUES из готовых SQL-литералов.

        Raises:
            ValueError: число значений не совпало с числом колонок.
        """
        if len(values) != len(self._columns):
            raise ValueError(
                f"{self._table}: в строке {len(values)} значений, "
                f"а колонок {len(self._columns)}",
            )
        self._rows.append("    (" + ", ".join(values) + ")")

    def render(self, *, comment: str = "", conflict: str = "") -> str:
        """Собирает текст ``INSERT``."""
        header = f"INSERT INTO {self._table}\n    ({', '.join(self._columns)})\nVALUES\n"
        body = ",\n".join(self._rows)
        suffix = f"\n{conflict};\n" if conflict else ";\n"
        block = f"{header}{body}{suffix}"
        return f"{comment}\n{block}" if comment else block


class SeedSqlWriter:
    """Пишет ``demo/seed.sql`` по плану сида.

    Сид совместим со схемой ``services/init_db`` и идемпотентен: повторное
    применение на той же базе не задваивает строки (``ON CONFLICT DO NOTHING``,
    ``DELETE`` перед вставкой чанков).
    """

    #: Колонки вставляемых таблиц — рядом со сборкой строк, чтобы порядок
    #: значений и колонок нельзя было развести незаметно.
    JOURNAL_COLUMNS: tuple[str, ...] = (
        "document_id",
        "doc_kind",
        "status",
        "chunks_count",
        "attempts",
        "indexed_at",
        "created_at",
        "updated_at",
    )
    VECTOR_COLUMNS: tuple[str, ...] = (
        "document_id",
        "response_id",
        "counterparty_id",
        "content",
        "embedding",
        "metadata",
    )
    TASK_COLUMNS: tuple[str, ...] = (
        "document_id",
        "document_type",
        "state",
        "call_type",
        "metadata",
        "base64_document",
    )
    RUN_COLUMNS: tuple[str, ...] = (
        "run_id",
        "week_start",
        "window_start",
        "window_end",
        "status",
        "model",
        "deals_count",
    )
    REPORT_COLUMNS: tuple[str, ...] = (
        "week_start",
        "run_id",
        "report",
        "model",
        "deals_count",
    )

    #: Значение по умолчанию для задачи OCR-ветки: страниц нет, «распознать»
    #: её должен мок n8n — как и в настоящем конвейере.
    OCR_TASK_DOCUMENT_TYPE = "incoming_correspondence"

    def __init__(
        self,
        *,
        plan: SeedPlan,
        embeddings: EmbeddingFactory,
        metadata_builder: EcmTaskMetadataBuilder,
        target: Path,
    ) -> None:
        self._plan = plan
        self._embeddings = embeddings
        self._metadata_builder = metadata_builder
        self._target = target

    def write(self) -> Path:
        """Записывает файл и возвращает путь."""
        self._target.parent.mkdir(parents=True, exist_ok=True)
        self._target.write_text(self._render(), encoding="utf-8")
        return self._target

    def _render(self) -> str:
        """Собирает текст SQL-сида."""
        return "\n".join(
            (
                self._header(),
                self._journal_block(),
                self._vector_block(),
                self._task_block(),
                self._analytics_block(),
                self._footer(),
            ),
        )

    # ── блоки сида ──────────────────────────────────────────────────────────

    @staticmethod
    def _header() -> str:
        """Заголовок файла с предупреждением о вымышленности данных."""
        return (
            "-- ─────────────────────────────────────────────────────────────────────\n"
            "-- ДЕМОНСТРАЦИОННЫЙ СИД (сгенерирован tools/gen_demo_data.py)\n"
            "--\n"
            "-- Все данные вымышленные: организации «ООО «Ромашка»», обезличенные\n"
            "-- инициалы, синтетические номера и суммы. Реальных сведений нет.\n"
            "--\n"
            "-- Файл НЕ редактируется руками: правьте tools/gen_demo_data.py и\n"
            "-- запускайте генератор заново — иначе изменения потеряются.\n"
            "--\n"
            "-- Идемпотентен: ON CONFLICT DO NOTHING безопасен при повторном\n"
            "-- применении на той же базе.\n"
            "-- ─────────────────────────────────────────────────────────────────────\n"
        )

    def _journal_block(self) -> str:
        """Строки журнала индексации."""
        builder = SqlValuesBuilder("document_index_journal", self.JOURNAL_COLUMNS)
        for blueprint in self._plan.indexed:
            builder.add(
                (
                    self._literal(blueprint.document_id),
                    self._literal(blueprint.doc_kind),
                    "'indexed'",
                    str(CHUNKS_PER_INDEXED_DOCUMENT),
                    "1",
                    "now()",
                    "now()",
                    "now()",
                ),
            )
        for blueprint in self._plan.pending_journal:
            builder.add(
                (
                    self._literal(blueprint.document_id),
                    self._literal(blueprint.doc_kind),
                    "'pending'",
                    "0",
                    "0",
                    "NULL",
                    "now()",
                    "now()",
                ),
            )
        return builder.render(
            comment=(
                "-- Журнал индексации: часть документов уже в RAG, часть ждёт сверки.\n"
                "-- Статус 'indexed' означает, что документ не будет поставлен повторно.\n"
            ),
            conflict="ON CONFLICT (document_id) DO NOTHING",
        )

    def _vector_block(self) -> str:
        """Чанки и вектора проиндексированных документов.

        Перед вставкой чанки сидируемых документов удаляются: у
        ``document_vector_store`` нет ограничения уникальности (в среднем 14
        чанков на документ), поэтому повторное применение сида иначе
        размножило бы строки. Это тот же delete-then-insert, по которому
        работает ``ocr_service`` при повторной векторизации.
        """
        builder = SqlValuesBuilder("document_vector_store", self.VECTOR_COLUMNS)
        for blueprint in self._plan.indexed:
            for chunk_index in range(1, CHUNKS_PER_INDEXED_DOCUMENT + 1):
                chunk_text = self._chunk_text(blueprint, chunk_index)
                builder.add(
                    (
                        self._literal(blueprint.document_id),
                        "NULL",
                        "NULL",
                        self._literal(chunk_text),
                        self._vector_literal(chunk_text),
                        self._json_literal(blueprint.metadata),
                    ),
                )
        document_ids = ", ".join(
            self._literal(blueprint.document_id) for blueprint in self._plan.indexed
        )
        return (
            "-- Векторное хранилище: чанки документов, уже попавших в RAG.\n"
            "-- Повторное применение сида не размножает чанки: сначала удаление\n"
            "-- по document_id, затем вставка (delete-then-insert).\n"
            "DELETE FROM document_vector_store\n"
            f"WHERE document_id IN ({document_ids});\n\n"
            + builder.render()
        )

    def _task_block(self) -> str:
        """Готовые waiting-задачи для немедленного запуска конвейера.

        Метаданные строит :class:`EcmTaskMetadataBuilder` — та же форма, что у
        задач, которые поставит sync_service. Задача OCR-ветки идёт без
        страниц (``base64_document`` пуст): «распознать» её должен мок n8n.
        """
        builder = SqlValuesBuilder("task", self.TASK_COLUMNS)
        for blueprint in self._plan.waiting_tasks:
            builder.add(
                (
                    self._literal(blueprint.document_id),
                    self._literal(blueprint.doc_kind),
                    "'waiting'",
                    self._literal(f"fill_rag_{blueprint.doc_kind}"),
                    self._json_literal(self._metadata_builder.build(blueprint)),
                    "'[]'::jsonb",
                ),
            )
        builder.add(
            (
                self._literal(self._plan.ocr_task_document_id),
                self._literal(self.OCR_TASK_DOCUMENT_TYPE),
                "'waiting'",
                "'ocr'",
                self._json_literal(
                    {"doc_kind": self.OCR_TASK_DOCUMENT_TYPE, "source": "demo-seed"},
                ),
                "'[]'::jsonb",
            ),
        )
        return builder.render(
            comment=(
                "-- Задачи, которые воркер заберёт сразу после старта стенда.\n"
                "-- Ровно одна активная задача на документ: так требует\n"
                "-- ux_task_one_active_per_document (миграция 14).\n"
                "-- ON CONFLICT DO NOTHING делает повторное применение безоп-\n"
                "-- асным: если активная задача по документу уже есть, новая не\n"
                "-- создаётся.\n"
            ),
            conflict="ON CONFLICT DO NOTHING",
        )

    def _analytics_block(self) -> str:
        """Готовые недельные отчёты аналитики."""
        runs = SqlValuesBuilder("analytics_runs", self.RUN_COLUMNS)
        reports = SqlValuesBuilder("analytics_reports", self.REPORT_COLUMNS)
        for item in self._plan.analytics_reports:
            week = self._literal(item["week_start"])
            runs.add(
                (
                    f"{self._literal(item['run_id'])}::uuid",
                    f"{week}::date",
                    f"{week}::timestamptz",
                    f"({week}::date + interval '7 days')",
                    "'completed'",
                    self._literal(item["model"]),
                    str(item["deals_count"]),
                ),
            )
            reports.add(
                (
                    f"{week}::date",
                    f"{self._literal(item['run_id'])}::uuid",
                    self._json_literal(item["report"]),
                    self._literal(item["model"]),
                    str(item["deals_count"]),
                ),
            )
        return (
            "-- Аналитика CRM: готовые недельные отчёты, чтобы GET /weeks и /latest\n"
            "-- отдавали данные без запуска n8n-конвейера.\n"
            + runs.render(conflict="ON CONFLICT (run_id) DO NOTHING")
            + "\n"
            + reports.render(conflict="ON CONFLICT (week_start) DO NOTHING")
        )

    @staticmethod
    def _footer() -> str:
        """Заключительный комментарий с ожидаемыми числами."""
        return (
            "-- Ожидаемое состояние после применения:\n"
            "--   document_index_journal: часть строк indexed, часть pending;\n"
            "--   document_vector_store: чанки проиндексированных документов;\n"
            "--   task: несколько waiting-задач, которые воркер обработает сам.\n"
            "-- Проверка:\n"
            "--   SELECT status, count(*) FROM document_index_journal GROUP BY 1;\n"
            "--   SELECT state, count(*) FROM task GROUP BY 1;\n"
        )

    # ── SQL-литералы ────────────────────────────────────────────────────────

    @staticmethod
    def _literal(value: str) -> str:
        """Строковый литерал с экранированием одиночной кавычки."""
        return "'" + value.replace("'", "''") + "'"

    def _json_literal(self, payload: Any) -> str:
        """JSON-литерал для колонки ``jsonb``."""
        return self._literal(json.dumps(payload, ensure_ascii=False)) + "::jsonb"

    def _vector_literal(self, text: str) -> str:
        """Литерал вектора для pgvector: ``'[0.1,…]'::vector``."""
        return self._literal(self._embeddings.vector_literal(text)) + "::vector"

    @staticmethod
    def _chunk_text(blueprint: DocumentBlueprint, chunk_index: int) -> str:
        """Текст одного чанка документа."""
        section = blueprint.sections[(chunk_index - 1) % len(blueprint.sections)]
        return f"{blueprint.title} (фрагмент {chunk_index}). {section}"



class DocumentWriter:
    """Рендерит документы в ``demo/data`` и приводит их к воспроизводимому виду.

    После рендеринга OOXML-файлы проходят :class:`ZipArtifactNormalizer`:
    без этого повторный запуск генератора давал бы другие байты при том же
    seed (в архивах остаётся время сборки).
    """

    def __init__(
        self,
        registry: RendererRegistry,
        data_dir: Path,
        normalizer: ZipArtifactNormalizer | None = None,
    ) -> None:
        self._registry = registry
        self._data_dir = data_dir
        self._normalizer = normalizer or ZipArtifactNormalizer()

    def write(self, blueprints: Sequence[DocumentBlueprint]) -> list[Path]:
        """Рендерит все документы; возвращает список созданных файлов."""
        written: list[Path] = []
        for blueprint in blueprints:
            target = self._data_dir / blueprint.file_relative_path
            self._registry.render(blueprint, target)
            if blueprint.extension in self._normalizer.extensions:
                self._normalizer.normalize(target)
            written.append(target)
        return written


class DemoDataGenerator:
    """Точка входа генератора: собирает все артефакты стенда.

    Порядок работы: проверить зависимости → собрать всё в промежуточный
    каталог → подменить итоговые артефакты. Итоговые ``demo/data``,
    ``mocks/fixtures`` и ``demo/seed.sql`` заменяются целиком, поэтому файлы
    прошлого запуска не остаются и полузаписанного состояния не бывает.
    """

    def __init__(self, paths: DemoPaths, seed: int = SEED) -> None:
        self._paths = paths
        self._seed = seed
        self._source = RandomSource(seed)
        self._catalog = Catalog()
        self._embeddings = EmbeddingFactory()

    def run(self, *, check_dependencies: bool = True) -> list[Path]:
        """Генерирует данные и возвращает список созданных файлов.

        Args:
            check_dependencies: проверять ли наличие внешних модулей. Выключено
                только в тестах, которые подменяют рендереры заглушками.

        Raises:
            MissingDependencyError: не хватает внешнего модуля.
        """
        if check_dependencies:
            DependencyChecker().verify()

        self._paths.prepare_staging()
        try:
            self._build_into_staging()
            return ArtifactPublisher().publish(self._paths.artifact_map())
        finally:
            # Промежуточная сборка больше не нужна: при успехе её содержимое
            # переехало в итоговые пути, при ошибке — не должно оставаться.
            if self._paths.staging_dir.exists():
                shutil.rmtree(self._paths.staging_dir)

    def _build_into_staging(self) -> None:
        """Собирает все артефакты в каталоге промежуточной сборки."""
        blueprints = BlueprintFactory(
            self._catalog,
            self._source.stream("blueprints"),
        ).build()

        self._write_documents(blueprints)

        json_writer = JsonWriter(self._paths.staging_fixtures_dir)
        ecm_writer = EcmFixtureWriter(
            catalog=self._catalog,
            rng=self._source.stream("ecm"),
            blueprints=blueprints,
            json_writer=json_writer,
        )
        ecm_writer.write_all()
        N8nFixtureWriter(
            blueprints=blueprints,
            json_writer=json_writer,
        ).write_all()
        self._write_ollama_config()

        plan = SeedPlanBuilder(blueprints).build()
        SeedSqlWriter(
            plan=plan,
            embeddings=self._embeddings,
            # Метаданные задач берутся из тех же элементов приложений, что
            # попадают в фикстуры мока ECM: форма метаданных не должна
            # разъезжаться с тем, что вернул бы настоящий ELMA365.
            metadata_builder=EcmTaskMetadataBuilder(
                ecm_writer.records_by_document_id(),
            ),
            target=self._paths.staging_seed_sql,
        ).write()

    def _write_documents(self, blueprints: Sequence[DocumentBlueprint]) -> None:
        """Рендерит документы в промежуточный каталог."""
        font_path = FontResolver().resolve()
        layout = TextLayout(width_chars=88, lines_per_page=44)
        registry = RendererRegistry(
            [
                DocxRenderer(),
                PdfRenderer(layout, font_path),
                RtfRenderer(),
                XlsxRenderer(),
                TxtRenderer(),
                ScanRenderer(layout, font_path),
            ],
        )
        DocumentWriter(registry, self._paths.staging_data_dir).write(blueprints)

    def _write_ollama_config(self) -> None:
        """Пишет конфигурацию псевдоэмбеддингов для мока Ollama."""
        JsonWriter(self._paths.staging_fixtures_dir).write(
            "ollama_config.json",
            {
                "dimension": self._embeddings.dimension,
                "algorithm": EMBEDDING_ALGORITHM,
                "model": EMBEDDING_MODEL,
            },
        )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Разбирает аргументы командной строки."""
    parser = argparse.ArgumentParser(
        description="Генератор вымышленных данных для демо-стенда ecm-ocr-pipeline.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help=(
            "удалить прежние demo/data, mocks/fixtures и demo/seed.sql перед "
            "генерацией (обычная генерация и так заменяет их целиком)"
        ),
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="не печатать список созданных файлов",
    )
    parser.add_argument(
        "--check-deps",
        action="store_true",
        help="только проверить зависимости и выйти (ничего не записывая)",
    )
    return parser.parse_args(argv)


def _remove_artifacts(paths: DemoPaths) -> None:
    """Удаляет прежние сгенерированные артефакты."""
    for directory in (paths.data_dir, paths.fixtures_dir):
        if directory.exists():
            shutil.rmtree(directory)
    if paths.seed_sql.exists():
        paths.seed_sql.unlink()


def _report_missing(missing: Sequence[RequiredModule]) -> int:
    """Печатает инструкцию по отсутствующим зависимостям."""
    print(describe_missing_dependencies(missing), file=sys.stderr)
    return EXIT_ERROR


def main(argv: Sequence[str] | None = None) -> int:
    """Запускает генератор и печатает сводку."""
    args = _parse_args(argv)
    paths = DemoPaths()

    # Проверка зависимостей идёт первой: при их нехватке ничего не пишется,
    # поэтому падение выглядит инструкцией, а не трассировкой на середине.
    checker = DependencyChecker()
    missing = checker.missing()
    if missing:
        return _report_missing(missing)
    if args.check_deps:
        print("Все зависимости генератора на месте:")
        for module in REQUIRED_MODULES:
            print(f"  - {module.name} ({module.package}) — {module.purpose}")
        return EXIT_OK

    if args.clean:
        _remove_artifacts(paths)

    try:
        written = DemoDataGenerator(paths).run()
    except MissingDependencyError as error:
        return _report_missing(error.missing)
    except (FileNotFoundError, KeyError) as error:
        print(f"Ошибка генерации: {error}", file=sys.stderr)
        print(
            "Прежние артефакты не изменены: сборка идёт в промежуточный каталог "
            f"{paths.staging_dir.name}/ и подменяет их только целиком.",
            file=sys.stderr,
        )
        return EXIT_ERROR

    print(f"Готово. Создано файлов: {len(written)}")
    print(f"  документы:  {paths.data_dir}")
    print(f"  фикстуры:   {paths.fixtures_dir}")
    print(f"  SQL-сид:    {paths.seed_sql}")
    if not args.quiet:
        for path in written:
            print(f"  - {path.relative_to(REPO_ROOT)}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
