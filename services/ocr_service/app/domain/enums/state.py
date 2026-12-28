"""State enum for task lifecycle."""

from enum import StrEnum


class State(StrEnum):
    """Состояния задачи в очереди обработки."""

    WAITING = "waiting"
    PROCESSING = "processing"
    COMPLETED = "completed"
    ERROR = "error"
