"""Доступ к файлам демонстрационных документов.

Реестр ``ecm_files.json`` связывает ``file_id`` из фикстур с файлом в
``demo/data``. Мок отдаёт файл по адресу ``/files/{file_id}`` — этот адрес
попадает и в поле ``url`` документов, и в presigned-ссылку из
``GET /disk/file/{id}/get-link``.

Обратите внимание: ``ocr_service`` скачивает документ **POST**-запросом
(``ElmaClient.download_document``), а ``analytics_service`` — **GET**
(``download_file``). Поэтому маршрут отвечает на оба метода.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.fixtures import FixtureStore

logger = logging.getLogger(__name__)

#: Медиатип по умолчанию, если в реестре его нет.
DEFAULT_MEDIA_TYPE = "application/octet-stream"


@dataclass(frozen=True)
class FileContent:
    """Содержимое файла документа."""

    content: bytes
    media_type: str
    name: str


class FileStore:
    """Отдаёт файлы документов и ссылки на них."""

    def __init__(self, data_dir: Path, public_base: str, fixtures: FixtureStore) -> None:
        self._data_dir = data_dir.resolve()
        self._public_base = public_base.rstrip("/")
        self._fixtures = fixtures

    def link(self, file_id: str) -> str:
        """Адрес скачивания файла."""
        return f"{self._public_base}/files/{file_id}"

    def meta(self, file_id: str) -> dict[str, Any] | None:
        """Метаданные файла в форме ELMA365."""
        record = self._fixtures.file_record(file_id)
        if record is None:
            return None
        absolute = self._absolute_path(record)
        size = absolute.stat().st_size if absolute.is_file() else 0
        return {
            "__id": file_id,
            "__name": record.get("name", file_id),
            "size": size,
            "contentType": record.get("media_type", DEFAULT_MEDIA_TYPE),
        }

    def read(self, file_id: str) -> FileContent | None:
        """Читает файл; ``None``, если файла нет в реестре или на диске."""
        record = self._fixtures.file_record(file_id)
        if record is None:
            logger.warning("Файл %s отсутствует в реестре фикстур", file_id)
            return None
        absolute = self._absolute_path(record)
        if not absolute.is_file():
            logger.warning(
                "Файл %s есть в реестре, но не найден на диске: %s. "
                "Запустите tools/gen_demo_data.py",
                file_id,
                absolute,
            )
            return None
        return FileContent(
            content=absolute.read_bytes(),
            media_type=str(record.get("media_type", DEFAULT_MEDIA_TYPE)),
            name=str(record.get("name", file_id)),
        )

    def _absolute_path(self, record: dict[str, Any]) -> Path:
        """Путь к файлу с защитой от выхода за пределы каталога данных.

        ``file_id`` приходит из URL, поэтому путь из реестра проверяется: он
        обязан остаться внутри ``demo/data``. Реестр пишет генератор, но
        проверка нужна как свойство маршрута, а не как свойство данных.
        """
        relative = str(record.get("path", ""))
        candidate = (self._data_dir / relative).resolve()
        if self._data_dir != candidate and self._data_dir not in candidate.parents:
            raise ValueError(f"Путь файла {relative!r} выходит за пределы каталога данных")
        return candidate
