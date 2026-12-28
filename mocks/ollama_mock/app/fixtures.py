"""Загрузка параметров псевдоэмбеддингов из JSON-фикстуры.

Размерность и имя алгоритма живут в фикстуре, а не в коде: генератор
``tools/gen_demo_data.py`` пишет их же, поэтому сид и рантайм согласованы, а
смена размерности делается в одном месте.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: Имя файла фикстуры в каталоге фикстур.
FIXTURE_NAME = "ollama_config.json"

#: Значения по умолчанию: используются, если фикстуры нет (мок запущен сам
#: по себе, без генератора). Должны совпадать с константами генератора.
DEFAULT_DIMENSION = 768
DEFAULT_ALGORITHM = "sha256-seeded-gauss-v1"
DEFAULT_MODEL = "demo-embedding-model:768"


@dataclass(frozen=True)
class EmbeddingSpec:
    """Параметры псевдоэмбеддингов."""

    dimension: int
    algorithm: str
    model: str


class EmbeddingSpecLoader:
    """Читает :class:`EmbeddingSpec` из фикстуры."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._path = fixtures_dir / FIXTURE_NAME

    def load(self) -> EmbeddingSpec:
        """Возвращает параметры; при отсутствии файла — значения по умолчанию."""
        if not self._path.is_file():
            logger.warning(
                "Фикстура %s не найдена, используются значения по умолчанию "
                "(dimension=%d). Запустите tools/gen_demo_data.py",
                self._path,
                DEFAULT_DIMENSION,
            )
            return EmbeddingSpec(
                dimension=DEFAULT_DIMENSION,
                algorithm=DEFAULT_ALGORITHM,
                model=DEFAULT_MODEL,
            )
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        return EmbeddingSpec(
            dimension=int(payload.get("dimension", DEFAULT_DIMENSION)),
            algorithm=str(payload.get("algorithm", DEFAULT_ALGORITHM)),
            model=str(payload.get("model", DEFAULT_MODEL)),
        )
