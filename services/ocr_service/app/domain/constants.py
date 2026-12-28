"""Доменные константы OCR-сервиса.

Константы, разделяемые application- и infrastructure-слоями, живут в домене,
чтобы application не импортировал infrastructure.
"""

#: Размер батча чанков для одного запроса эмбеддингов в Ollama.
#: Используется ``VectorizeDocumentUseCase`` (нарезка чанков) и
#: ``EmbeddingClient`` (документация контракта ``embed_batch``).
EMBED_BATCH_SIZE = 20
