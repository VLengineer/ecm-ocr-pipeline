"""Детерминированные псевдоэмбеддинги.

Алгоритм ``sha256-seeded-gauss-v1``: SHA-256 от текста задаёт зерно генератора,
вектор — нормализованный гауссов шум заданной размерности. Одна и та же строка
всегда даёт один и тот же вектор, поэтому демо и проверки воспроизводимы.

Тот же алгоритм реализован в ``tools/gen_demo_data.py`` (класс
``EmbeddingFactory``): генератор пишет вектора в ``demo/seed.sql``, мок отдаёт
их в рантайме. Общий модуль между ними вынести нельзя — у генератора и мока
разные единицы развёртывания и разные зависимости, — поэтому синхронизируется
имя алгоритма из фикстуры ``ollama_config.json``.
"""

from __future__ import annotations

import hashlib
import math
import random

from app.fixtures import EmbeddingSpec


class DeterministicEmbedder:
    """Считает вектор по тексту без модели и без сети."""

    #: Единственный поддерживаемый алгоритм. Смена значения означает смену
    #: формата векторов и требует пересборки сида.
    SUPPORTED_ALGORITHM = "sha256-seeded-gauss-v1"

    def __init__(self, spec: EmbeddingSpec) -> None:
        if spec.algorithm != self.SUPPORTED_ALGORITHM:
            raise ValueError(
                f"Неизвестный алгоритм эмбеддингов: {spec.algorithm!r}. "
                f"Поддерживается только {self.SUPPORTED_ALGORITHM!r}",
            )
        self._spec = spec

    @property
    def dimension(self) -> int:
        """Размерность вектора."""
        return self._spec.dimension

    @property
    def model(self) -> str:
        """Имя модели для ответа в формате Ollama."""
        return self._spec.model

    def embed(self, text: str) -> list[float]:
        """Возвращает нормализованный вектор для строки."""
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        source = random.Random(int(digest, 16))
        raw = [source.gauss(0.0, 1.0) for _ in range(self.dimension)]
        norm = math.sqrt(sum(value * value for value in raw)) or 1.0
        return [value / norm for value in raw]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        """Возвращает вектора для списка строк, сохраняя порядок."""
        return [self.embed(text) for text in texts]
