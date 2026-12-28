"""Загрузка JSON-фикстур мока n8n.

Генератор ``tools/gen_demo_data.py`` пишет два файла:

* ``n8n_documents.json`` — тексты демо-документов по ``document_id``. Мок не
  распознаёт документы по-настоящему: он возвращает заранее подготовленный
  текст, поэтому «распознавание» конкретного демо-документа даёт именно его
  содержимое;
* ``n8n_responses.json`` — шаблоны ответов для документов, которых нет в
  фикстуре (например, загруженных вручную через API).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Имена файлов фикстур.
DOCUMENTS_FIXTURE = "n8n_documents.json"
RESPONSES_FIXTURE = "n8n_responses.json"

#: Текст по умолчанию, если фикстуры нет вовсе (мок запущен без генератора).
FALLBACK_TEXT = (
    "Демонстрационный документ. Текст сформирован мок-распознавателем: "
    "фикстуры не найдены, запустите tools/gen_demo_data.py."
)


@dataclass(frozen=True)
class DocumentText:
    """Заранее подготовленный текст документа."""

    document_id: str
    raw_text: str
    doc_kind: str
    title: str


class DocumentTextCatalog:
    """Тексты документов по ``document_id``."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._path = fixtures_dir / DOCUMENTS_FIXTURE
        self._documents: dict[str, DocumentText] = {}

    def load(self) -> None:
        """Читает фикстуру; при отсутствии файла каталог остаётся пустым."""
        if not self._path.is_file():
            logger.warning(
                "Фикстура %s не найдена: тексты документов будут шаблонными. "
                "Запустите tools/gen_demo_data.py",
                self._path,
            )
            return
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        for item in payload.get("documents", []):
            document = DocumentText(
                document_id=str(item["document_id"]),
                raw_text=str(item.get("raw_text", "")),
                doc_kind=str(item.get("doc_kind", "")),
                title=str(item.get("title", "")),
            )
            self._documents[document.document_id] = document
        logger.info("Загружено текстов документов: %d", len(self._documents))

    def by_id(self, document_id: str | None) -> DocumentText | None:
        """Текст документа или ``None``, если документа нет в фикстуре."""
        if not document_id:
            return None
        return self._documents.get(document_id)

    def __len__(self) -> int:
        """Сколько документов в каталоге."""
        return len(self._documents)


class ResponseTemplates:
    """Шаблоны ответов и текст-заглушка для незнакомых документов."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._path = fixtures_dir / RESPONSES_FIXTURE
        self.default_text: str = FALLBACK_TEXT
        self.rag_summary: str = "Демонстрационная выжимка по документу."
        self.chunks_prefix: str = "Фрагмент"

    def load(self) -> None:
        """Читает фикстуру; при отсутствии файла остаются значения по умолчанию."""
        if not self._path.is_file():
            logger.warning(
                "Фикстура %s не найдена: используются шаблоны по умолчанию",
                self._path,
            )
            return
        payload: dict[str, Any] = json.loads(self._path.read_text(encoding="utf-8"))
        recognition = payload.get("recognition", {})
        rag = payload.get("rag", {})
        self.default_text = str(recognition.get("default_text", self.default_text))
        self.rag_summary = str(rag.get("summary", self.rag_summary))
        self.chunks_prefix = str(rag.get("chunks_prefix", self.chunks_prefix))
