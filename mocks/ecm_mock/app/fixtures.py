"""Загрузка JSON-фикстур мока ELMA365.

Фикстуры пишет ``tools/gen_demo_data.py``; мок только читает их и не содержит
вымышленных данных в коде. Состав файлов:

* ``ecm_apps.json`` — постраничные списки приложений (``app/<ns>/<code>/list``);
* ``ecm_legacy_documents.json`` — списки входящих и исходящих для ``ocr_service``;
* ``ecm_statuses.json`` — ``settings/status``;
* ``ecm_users.json`` — ``/user/list``;
* ``ecm_crm_tasks.json`` — ``/tasks/list``;
* ``ecm_process_instances.json`` — ``/bpm/instance/bytemplate/.../list``;
* ``ecm_files.json`` — реестр файлов: ``file_id`` → путь внутри ``demo/data``.

Хранилище изменяемое: ``create``/``update`` из analytics_service
(``ensure_state_element``) должны быть видны последующему чтению, поэтому
записи живут в памяти процесса, а не только в файле.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Псевдо-приложения для «устаревших» списков ocr_service.
LEGACY_INCOMING_APP = "legacy/incoming"
LEGACY_OUTGOING_APP = "legacy/outgoing"

#: Приложение, в которое analytics_service пишет элемент состояния.
CLOSED_REPORT_STATE_APP = "system_repositories/closed_deals_report"

#: Значения по умолчанию, если фикстуры нет (мок запущен без генератора).
EMPTY_PAYLOAD: dict[str, Any] = {}


class FixtureStore:
    """Читает фикстуры и отдаёт элементы приложений."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._dir = fixtures_dir
        self._apps: dict[str, list[dict[str, Any]]] = {}
        self._statuses: dict[str, list[dict[str, Any]]] = {}
        self._users: list[dict[str, Any]] = []
        self._tasks: list[dict[str, Any]] = []
        self._process_instances: dict[str, list[dict[str, Any]]] = {}
        self._files: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._created_counter = 0

    # ── загрузка ────────────────────────────────────────────────────────────

    def load(self) -> None:
        """Читает все фикстуры; отсутствующие файлы не считаются ошибкой."""
        apps_payload = self._read("ecm_apps.json")
        for app_id, records in (apps_payload.get("apps") or {}).items():
            self._apps[str(app_id)] = [dict(record) for record in records]

        legacy_payload = self._read("ecm_legacy_documents.json")
        self._apps[LEGACY_INCOMING_APP] = [
            dict(record) for record in (legacy_payload.get("incoming") or [])
        ]
        self._apps[LEGACY_OUTGOING_APP] = [
            dict(record) for record in (legacy_payload.get("outgoing") or [])
        ]

        statuses_payload = self._read("ecm_statuses.json")
        self._statuses = {
            str(app_id): list(items)
            for app_id, items in (statuses_payload.get("statuses") or {}).items()
        }

        self._users = [
            dict(record) for record in (self._read("ecm_users.json").get("users") or [])
        ]
        self._tasks = [
            dict(record) for record in (self._read("ecm_crm_tasks.json").get("tasks") or [])
        ]

        instances_payload = self._read("ecm_process_instances.json")
        self._process_instances = {
            str(key): [dict(record) for record in records]
            for key, records in (instances_payload.get("instances") or {}).items()
        }

        self._files = {
            str(record["file_id"]): dict(record)
            for record in (self._read("ecm_files.json").get("files") or [])
        }

        logger.info(
            "Фикстуры загружены: приложений=%d, пользователей=%d, задач=%d, "
            "экземпляров процессов=%d, файлов=%d",
            len(self._apps),
            len(self._users),
            len(self._tasks),
            len(self._process_instances),
            len(self._files),
        )

    # ── чтение ──────────────────────────────────────────────────────────────

    def app_items(self, app_id: str) -> list[dict[str, Any]]:
        """Элементы приложения (копия списка, сами элементы — по ссылке)."""
        with self._lock:
            return list(self._apps.get(app_id, ()))

    def statuses(self, app_id: str) -> list[dict[str, Any]]:
        """Статусы приложения: свои, иначе общий набор ``*``."""
        with self._lock:
            own = self._statuses.get(app_id)
            if own is not None:
                return list(own)
            return list(self._statuses.get("*", ()))

    def users(self) -> list[dict[str, Any]]:
        """Пользователи ELMA365."""
        with self._lock:
            return list(self._users)

    def crm_tasks(self) -> list[dict[str, Any]]:
        """Задачи CRM (``/tasks/list``)."""
        with self._lock:
            return list(self._tasks)

    def process_instances(self, app_id: str) -> list[dict[str, Any]]:
        """Экземпляры процесса по шаблону ``<ns>/<code>``."""
        with self._lock:
            return list(self._process_instances.get(app_id, ()))

    def file_records(self) -> list[dict[str, Any]]:
        """Реестр файлов."""
        with self._lock:
            return list(self._files.values())

    def file_record(self, file_id: str) -> dict[str, Any] | None:
        """Запись реестра файлов по ``file_id``."""
        with self._lock:
            record = self._files.get(file_id)
            return dict(record) if record is not None else None

    def known_apps(self) -> dict[str, int]:
        """Сколько элементов в каждом приложении (для диагностики)."""
        with self._lock:
            return {app_id: len(records) for app_id, records in self._apps.items()}

    # ── запись (create / update) ────────────────────────────────────────────

    def create_item(self, app_id: str, context: dict[str, Any]) -> dict[str, Any]:
        """Создаёт элемент приложения и возвращает его."""
        with self._lock:
            self._created_counter += 1
            element_id = f"mock-{app_id.replace('/', '-')}-{self._created_counter:04d}"
            record = {"__id": element_id, **context}
            self._apps.setdefault(app_id, []).append(record)
            return dict(record)

    def update_item(
        self,
        app_id: str,
        element_id: str,
        context: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Обновляет элемент приложения (или возвращает ``None``)."""
        with self._lock:
            for record in self._apps.get(app_id, ()):
                if record.get("__id") != element_id:
                    continue
                record.update(context)
                return dict(record)
        return None

    # ── служебное ───────────────────────────────────────────────────────────

    def _read(self, name: str) -> dict[str, Any]:
        """Читает JSON-фикстуру; при отсутствии возвращает пустой словарь."""
        path = self._dir / name
        if not path.is_file():
            logger.warning(
                "Фикстура %s не найдена — соответствующие данные будут пустыми. "
                "Запустите tools/gen_demo_data.py",
                path,
            )
            return dict(EMPTY_PAYLOAD)
        return json.loads(path.read_text(encoding="utf-8"))
