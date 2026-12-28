"""Тесты проверки Bearer-токена analytics_service.

Принимаются оба статических токена: ``ANALYTICS_API_TOKEN`` (виджеты ELMA)
и ``COMMON_API_TOKEN`` (единый токен для всех сервисов и n8n).
"""

from __future__ import annotations

from app.core.config import Settings
from app.core.security import verify_api_token

TOKEN = "a" * 64
COMMON = "c" * 64


def _settings(**overrides: object) -> Settings:
    params: dict[str, object] = {
        "analytics_api_token": TOKEN,
        "common_api_token": COMMON,
    }
    params.update(overrides)
    return Settings(_env_file=None, **params)


class TestVerifyApiToken:
    """``verify_api_token`` принимает оба токена и fail-closed без них."""

    def test_analytics_token_accepted(self):
        """ANALYTICS_API_TOKEN принимается (виджеты ELMA)."""
        assert verify_api_token(_settings(), TOKEN) is True

    def test_common_token_accepted(self):
        """COMMON_API_TOKEN принимается (единый токен ELMA)."""
        assert verify_api_token(_settings(), COMMON) is True

    def test_wrong_token_rejected(self):
        """Любой другой токен отклоняется."""
        assert verify_api_token(_settings(), "x" * 64) is False

    def test_missing_token_rejected(self):
        """Пустой/отсутствующий токен отклоняется."""
        assert verify_api_token(_settings(), None) is False
        assert verify_api_token(_settings(), "") is False

    def test_empty_tokens_reject_everything(self):
        """Если оба токена пусты, не принимается ничего."""
        config = _settings(analytics_api_token="", common_api_token="")
        assert verify_api_token(config, TOKEN) is False
        assert verify_api_token(config, COMMON) is False
        assert verify_api_token(config, "") is False

    def test_only_common_configured(self):
        """Достаточно одного COMMON_API_TOKEN."""
        config = _settings(analytics_api_token="", common_api_token=COMMON)
        assert verify_api_token(config, COMMON) is True
        assert verify_api_token(config, TOKEN) is False

    def test_only_analytics_configured(self):
        """Достаточно одного ANALYTICS_API_TOKEN (без common)."""
        config = _settings(analytics_api_token=TOKEN, common_api_token="")
        assert verify_api_token(config, TOKEN) is True
        assert verify_api_token(config, COMMON) is False
