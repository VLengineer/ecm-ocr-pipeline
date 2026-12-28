"""Тесты безопасности JWT OCR-сервиса.

Проверяется fail-closed поведение: пустой/слабый/короткий секрет и
недопустимый алгоритм не дают ни выпустить, ни принять токен; токен без
обязательных claim'ов ``iat``/``sub`` отклоняется; ``exp`` необязателен
(бессрочные токены), но просроченный токен отклоняется; ``lifespan``
не стартует с небезопасной конфигурацией. Отдельно проверяется общий
статический токен ``COMMON_API_TOKEN``.
"""

from __future__ import annotations

import time
from datetime import timedelta

import jwt
import pytest
from pydantic import ValidationError

from app.core.config import (
    ALLOWED_JWT_ALGORITHMS,
    MIN_COMMON_API_TOKEN_LENGTH,
    MIN_JWT_SECRET_LENGTH,
    WEAK_JWT_SECRETS,
    Settings,
)
from app.core import security as security_module
from app.core.security import (
    create_access_token,
    verify_common_token,
    verify_token,
)

VALID_SECRET = "s" * 64
VALID_ALGORITHM = "HS256"
VALID_COMMON_TOKEN = "c" * 64


def _settings(**overrides: object) -> Settings:
    """Settings без чтения ``.env``/окружения с явными JWT-параметрами."""
    params: dict[str, object] = {
        "jwt_secret": VALID_SECRET,
        "jwt_algorithm": VALID_ALGORITHM,
    }
    params.update(overrides)
    return Settings(_env_file=None, **params)


def _raw_token(
    payload: dict[str, object],
    secret: str = VALID_SECRET,
    algorithm: str = VALID_ALGORITHM,
) -> str:
    """Подписывает произвольный payload в обход create_access_token."""
    return jwt.encode(payload, secret, algorithm=algorithm)


@pytest.fixture
def patched_security_settings(monkeypatch):
    """Подменяет глобальный ``settings`` в ``app.core.security``."""

    def _apply(**overrides: object):
        config = _settings(**overrides)
        monkeypatch.setattr(security_module, "settings", config)
        return config

    return _apply


class TestSettingsSecurity:
    """Проверка конфигурации JWT через ``validate_security``."""

    def test_default_secret_is_empty(self):
        """Слабый дефолт убран: без JWT_SECRET секрет пустой."""
        config = Settings(_env_file=None, jwt_secret="")
        assert config.jwt_secret == ""
        with pytest.raises(ValueError, match="JWT_SECRET"):
            config.validate_security()

    def test_valid_settings_pass(self):
        """Сильный секрет и HS256 — конфигурация валидна."""
        assert _settings().security_problems() == []
        _settings().validate_security()

    def test_empty_secret_rejected(self):
        """Пустой секрет не проходит проверку."""
        with pytest.raises(ValueError, match="JWT_SECRET"):
            _settings(jwt_secret="").validate_security()

    def test_whitespace_secret_rejected(self):
        """Секрет из одних пробелов считается пустым."""
        with pytest.raises(ValueError, match="JWT_SECRET"):
            _settings(jwt_secret=" " * 64).validate_security()

    @pytest.mark.parametrize("weak", sorted(WEAK_JWT_SECRETS))
    def test_known_weak_secrets_rejected(self, weak: str):
        """Известные слабые значения отклоняются, даже если длинные."""
        with pytest.raises(ValueError, match="слаб"):
            _settings(jwt_secret=weak).validate_security()

    @pytest.mark.parametrize("length", [1, 16, MIN_JWT_SECRET_LENGTH - 1])
    def test_short_secret_rejected(self, length: int):
        """Секрет короче 32 символов отклоняется."""
        with pytest.raises(ValueError, match="коротк"):
            _settings(jwt_secret="x" * length).validate_security()

    def test_minimum_length_boundary_passes(self):
        """Ровно 32 символа — допустимый минимум."""
        _settings(jwt_secret="x" * MIN_JWT_SECRET_LENGTH).validate_security()

    def test_error_does_not_leak_secret(self):
        """Текст ошибки не содержит значения секрета."""
        weak = "your-secret-key-change-in-production"
        with pytest.raises(ValueError) as exc_info:
            _settings(jwt_secret=weak).validate_security()
        assert weak not in str(exc_info.value)

    @pytest.mark.parametrize("algorithm", ["none", "None", "NONE", "RS256", "HS255", ""])
    def test_disallowed_algorithm_rejected_at_construction(self, algorithm: str):
        """Недопустимый алгоритм отклоняется уже валидатором поля."""
        with pytest.raises(ValidationError):
            _settings(jwt_algorithm=algorithm)

    @pytest.mark.parametrize("algorithm", sorted(ALLOWED_JWT_ALGORITHMS))
    def test_allowed_algorithms_accepted(self, algorithm: str):
        """Whitelist: HS256/HS384/HS512 принимаются."""
        config = _settings(jwt_algorithm=algorithm)
        assert config.jwt_algorithm == algorithm
        config.validate_security()

    def test_algorithm_is_normalized(self):
        """Регистр и пробелы в алгоритме нормализуются."""
        assert _settings(jwt_algorithm=" hs512 ").jwt_algorithm == "HS512"

    def test_validate_security_catches_bypassed_algorithm(self):
        """Даже если алгоритм подменён в обход валидатора, проверка падает."""
        config = _settings()
        object.__setattr__(config, "jwt_algorithm", "none")
        with pytest.raises(ValueError, match="JWT_ALGORITHM"):
            config.validate_security()

    def test_common_token_absent_by_default(self):
        """Без COMMON_API_TOKEN общий токен не задан."""
        assert _settings().common_api_token == ""

    def test_common_token_valid_passes(self):
        """Длинный случайный COMMON_API_TOKEN проходит проверку."""
        _settings(common_api_token=VALID_COMMON_TOKEN).validate_security()

    @pytest.mark.parametrize("length", [1, 16, MIN_COMMON_API_TOKEN_LENGTH - 1])
    def test_short_common_token_rejected(self, length: int):
        """COMMON_API_TOKEN короче 32 символов отклоняется."""
        with pytest.raises(ValueError, match="COMMON_API_TOKEN"):
            _settings(common_api_token="t" * length).validate_security()

    def test_weak_common_token_rejected(self):
        """Известное слабое значение в COMMON_API_TOKEN отклоняется."""
        weak = sorted(WEAK_JWT_SECRETS)[0]
        with pytest.raises(ValueError, match="COMMON_API_TOKEN"):
            _settings(common_api_token=weak).validate_security()


class TestCreateAccessToken:
    """Выпуск токена."""

    def test_contains_exp_iat_sub(self, patched_security_settings):
        """По умолчанию токен бессрочный: sub/iat есть, exp отсутствует."""
        patched_security_settings()
        token = create_access_token({"sub": "tester"})

        payload = jwt.decode(
            token,
            VALID_SECRET,
            algorithms=[VALID_ALGORITHM],
            options={"require": ["iat", "sub"]},
        )
        assert payload["sub"] == "tester"
        assert "exp" not in payload
        assert verify_token(token) == payload

    def test_configured_ttl_adds_exp(self, patched_security_settings):
        """ACCESS_TOKEN_EXPIRE_MINUTES > 0 возвращает claim exp."""
        patched_security_settings(access_token_expire_minutes=30)
        token = create_access_token({"sub": "tester"})
        payload = verify_token(token)
        assert payload is not None
        assert 1700 <= payload["exp"] - payload["iat"] <= 1900

    def test_custom_expires_delta(self, patched_security_settings):
        """Кастомный TTL применяется к exp."""
        patched_security_settings()
        token = create_access_token(
            {"sub": "tester"},
            expires_delta=timedelta(seconds=120),
        )
        payload = verify_token(token)
        assert payload is not None
        assert 100 <= payload["exp"] - payload["iat"] <= 130

    @pytest.mark.parametrize(
        "secret",
        ["", " " * 40, "short", "secret", "change-me-in-production"],
    )
    def test_rejects_invalid_secret(self, patched_security_settings, secret: str):
        """С невалидным секретом токен не выпускается (fail-closed)."""
        patched_security_settings(jwt_secret=secret)
        with pytest.raises(ValueError):
            create_access_token({"sub": "tester"})

    def test_rejects_bypassed_algorithm(self, patched_security_settings):
        """С подменённым на none алгоритмом токен не выпускается."""
        config = patched_security_settings()
        object.__setattr__(config, "jwt_algorithm", "none")
        with pytest.raises(ValueError, match="JWT_ALGORITHM"):
            create_access_token({"sub": "tester"})

    @pytest.mark.parametrize("sub", ["", "   ", None])
    def test_rejects_missing_or_empty_sub(self, patched_security_settings, sub):
        """Без непустого sub токен не выпускается."""
        patched_security_settings()
        with pytest.raises(ValueError, match="sub"):
            create_access_token({"sub": sub})

    @pytest.mark.parametrize("algorithm", sorted(ALLOWED_JWT_ALGORITHMS))
    def test_roundtrip_for_each_allowed_algorithm(
        self, patched_security_settings, algorithm: str
    ):
        """HS256/HS384/HS512: выпуск и проверка согласованы."""
        patched_security_settings(jwt_algorithm=algorithm)
        token = create_access_token({"sub": "tester"})
        payload = verify_token(token)
        assert payload is not None
        assert payload["sub"] == "tester"


class TestVerifyToken:
    """Проверка входящего токена."""

    def test_valid_token_passes(self, patched_security_settings):
        """Валидный токен с sub/iat/exp принимается."""
        patched_security_settings()
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now, "exp": now + 60})
        payload = verify_token(token)
        assert payload is not None
        assert payload["sub"] == "svc"

    def test_valid_token_without_exp_passes(self, patched_security_settings):
        """Бессрочный токен без exp принимается."""
        patched_security_settings()
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now})
        payload = verify_token(token)
        assert payload is not None
        assert payload["sub"] == "svc"

    def test_garbage_token_rejected(self, patched_security_settings):
        """Мусор вместо токена — None."""
        patched_security_settings()
        assert verify_token("not-a-jwt") is None

    @pytest.mark.parametrize("missing", ["iat", "sub"])
    def test_missing_required_claim_rejected(
        self, patched_security_settings, missing: str
    ):
        """Токен без iat или sub отклоняется."""
        patched_security_settings()
        now = int(time.time())
        payload: dict[str, object] = {"sub": "svc", "iat": now, "exp": now + 60}
        payload.pop(missing)
        assert verify_token(_raw_token(payload)) is None

    def test_expired_token_rejected(self, patched_security_settings):
        """Просроченный токен отклоняется."""
        patched_security_settings()
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now - 120, "exp": now - 60})
        assert verify_token(token) is None

    def test_wrong_signature_rejected(self, patched_security_settings):
        """Токен, подписанный другим секретом, отклоняется."""
        patched_security_settings()
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            secret="o" * 64,
        )
        assert verify_token(token) is None

    def test_algorithm_mismatch_rejected(self, patched_security_settings):
        """Токен HS512 не принимается настройками HS256."""
        patched_security_settings(jwt_algorithm="HS256")
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            algorithm="HS512",
        )
        assert verify_token(token) is None

    def test_none_algorithm_token_rejected(self, patched_security_settings):
        """Токен с alg=none отклоняется (никакого none)."""
        patched_security_settings()
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            secret="",
            algorithm="none",
        )
        assert jwt.get_unverified_header(token)["alg"] == "none"
        assert verify_token(token) is None

    @pytest.mark.parametrize(
        "secret",
        ["", " " * 40, "short", "secret", "change-me-in-production"],
    )
    def test_invalid_secret_returns_none(self, patched_security_settings, secret: str):
        """Fail-closed: невалидный секрет в настройках — None, а не приём."""
        patched_security_settings(jwt_secret=secret)
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now, "exp": now + 60})
        assert verify_token(token) is None

    def test_bypassed_algorithm_returns_none(self, patched_security_settings):
        """Fail-closed: подменённый на none алгоритм — None."""
        config = patched_security_settings()
        object.__setattr__(config, "jwt_algorithm", "none")
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now, "exp": now + 60})
        assert verify_token(token) is None


class TestVerifyCommonToken:
    """Проверка общего статического токена COMMON_API_TOKEN."""

    def test_matching_token_accepted(self, patched_security_settings):
        """Совпадающий токен принимается."""
        patched_security_settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token(VALID_COMMON_TOKEN) is True

    def test_wrong_token_rejected(self, patched_security_settings):
        """Неверный токен отклоняется."""
        patched_security_settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token("x" * 64) is False

    def test_empty_configured_token_rejects_everything(
        self, patched_security_settings
    ):
        """Пустой COMMON_API_TOKEN не пропускает ничего."""
        patched_security_settings()
        assert verify_common_token("") is False
        assert verify_common_token("c" * 64) is False
        assert verify_common_token(None) is False

    def test_empty_presented_token_rejected(self, patched_security_settings):
        """Пустой предъявленный токен отклоняется."""
        patched_security_settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token("") is False
        assert verify_common_token(None) is False


class TestLifespanSecurity:
    """Старт приложения не проходит с небезопасной конфигурацией."""

    @pytest.mark.asyncio
    async def test_lifespan_fails_on_empty_secret(self):
        """Пустой секрет — RuntimeError на старте."""
        from main import _validate_security_settings

        with pytest.raises(RuntimeError, match="JWT"):
            _validate_security_settings(_settings(jwt_secret=""))

    @pytest.mark.asyncio
    async def test_lifespan_fails_on_weak_secret(self):
        """Слабый секрет — RuntimeError на старте."""
        from main import _validate_security_settings

        with pytest.raises(RuntimeError, match="JWT"):
            _validate_security_settings(_settings(jwt_secret="change-me-in-production"))

    @pytest.mark.asyncio
    async def test_lifespan_passes_on_valid_secret(self):
        """Валидный секрет — проверка проходит."""
        from main import _validate_security_settings

        _validate_security_settings(_settings())

    def test_lifespan_error_does_not_leak_secret(self):
        """Текст RuntimeError не содержит значения секрета."""
        from main import _validate_security_settings

        weak = "your-secret-key-change-in-production"
        with pytest.raises(RuntimeError) as exc_info:
            _validate_security_settings(_settings(jwt_secret=weak))
        assert weak not in str(exc_info.value)
