"""Core layer for OCR service."""

from app.core.config import settings
from app.core.security import verify_token

__all__ = ["settings", "verify_token"]
