"""Service interfaces for domain layer."""

from typing import Protocol, Any, Iterator


class RequestServicePort(Protocol):
    """
    Интерфейс сервиса HTTP-запросов к внешним webhook'ам.

    Определяет контракт для отправки запросов на OCR и создание документов.
    """

    async def ocr_request(self, request: Any) -> dict[str, Any]:
        """Отправляет запрос на OCR-обработку."""
        ...

    async def create_document(self, request: Any) -> dict[str, Any]:
        """Отправляет запрос на создание документа."""
        ...

    async def recognize_document(self, document: Any) -> dict[str, Any]:
        """Отправляет запрос на распознавание документа."""
        ...

    async def close(self) -> None:
        """Закрывает HTTP-клиент."""
        ...


class DocumentConverterPort(Protocol):
    """
    Интерфейс конвертера документов.

    Определяет контракт для определения типа документа и конвертации форматов.
    """

    def detect_document_type(self, base64_data: str) -> str:
        """Определяет тип документа по содержимому."""
        ...

    def convert_word_to_pdf(self, base64_data: str) -> str:
        """Конвертирует Word документ в PDF."""
        ...

    def convert_pdf_to_images(self, base64_data: str) -> list[str]:
        """Конвертирует страницы PDF в изображения (base64)."""
        ...

    def convert_image_to_base64(self, image_bytes: bytes) -> str:
        """Конвертирует изображение в base64."""
        ...

    def extract_xlsx_text(self, base64_data: str) -> str:
        """Извлекает текст всех листов XLSX-книги."""
        ...


class EmbeddingServicePort(Protocol):
    """
    Интерфейс сервиса получения эмбеддингов.

    Определяет контракт для получения векторных представлений текста.
    """

    async def embed_batch(self, chunks: list[str]) -> list[list[float]]:
        """
        Получает эмбеддинги для батча чанков.

        Args:
            chunks: Список текстовых чанков.

        Returns:
            list[list[float]]: Список векторов.
        """
        ...

    async def close(self) -> None:
        """Закрывает HTTP-клиент."""
        ...


class ChunkingServicePort(Protocol):
    """
    Интерфейс сервиса разбивки текста на чанки.

    Определяет контракт для потоковой разбивки текста.
    """

    def split_iter(self, text: str) -> Iterator[str]:
        """
        Потоково разбивает текст на чанки.

        Args:
            text: Исходный текст.

        Yields:
            str: Очередной чанк.
        """
        ...
