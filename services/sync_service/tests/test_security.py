"""
Тесты безопасности JWT sync_service.

Проверяется fail-closed поведение: пустой/слабый/короткий секрет и
недопустимый алгоритм не дают ни выпустить, ни принять токен; токен без
обязательных claim'ов ``iat``/``sub``, просроченный или подписанный
другим алгоритмом отклоняется. ``exp`` необязателен: бессрочный токен без
него принимается. Отдельно проверяется общий статический токен
``COMMON_API_TOKEN``, что ``lifespan`` не стартует с небезопасной
конфигурацией и что секрет не попадает в лог.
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
from app.core.container import describe_settings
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


class TestValidateSecurity:
    """Проверка конфигурации JWT через ``validate_security``."""

    def test_valid_settings_pass(self):
        """Сильный секрет и HS256 — конфигурация валидна."""
        assert _settings().security_problems() == []
        _settings().validate_security()

    def test_default_secret_is_empty(self):
        """Слабый дефолт убран: без JWT_SECRET секрет пустой."""
        config = Settings(_env_file=None, jwt_secret="")
        assert config.jwt_secret == ""

        with pytest.raises(ValueError, match="JWT_SECRET"):
            config.validate_security()

    def test_empty_secret_rejected(self):
        """Пустой секрет не проходит проверку."""
        config = _settings(jwt_secret="")
        with pytest.raises(ValueError, match="JWT_SECRET"):
            config.validate_security()

    def test_whitespace_secret_rejected(self):
        """Секрет из одних пробелов считается пустым."""
        config = _settings(jwt_secret=" " * 64)
        with pytest.raises(ValueError, match="JWT_SECRET"):
            config.validate_security()

    @pytest.mark.parametrize("weak", sorted(WEAK_JWT_SECRETS))
    def test_known_weak_secrets_rejected(self, weak: str):
        """Известные слабые значения отклоняются, даже если длинные."""
        config = _settings(jwt_secret=weak)
        with pytest.raises(ValueError, match="слаб"):
            config.validate_security()

    @pytest.mark.parametrize("length", [1, 16, MIN_JWT_SECRET_LENGTH - 1])
    def test_short_secret_rejected(self, length: int):
        """Секрет короче 32 символов отклоняется."""
        config = _settings(jwt_secret="x" * length)
        with pytest.raises(ValueError, match="коротк"):
            config.validate_security()

    def test_minimum_length_boundary_passes(self):
        """Ровно 32 символа — допустимый минимум."""
        config = _settings(jwt_secret="x" * MIN_JWT_SECRET_LENGTH)
        config.validate_security()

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
        config = _settings(jwt_algorithm=" hs512 ")
        assert config.jwt_algorithm == "HS512"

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

    def test_contains_iat_and_exp(self):
        """По умолчанию токен бессрочный: sub/iat есть, exp отсутствует."""
        config = _settings()
        token = create_access_token(config, {"sub": "tester"})

        payload = jwt.decode(
            token,
            VALID_SECRET,
            algorithms=[VALID_ALGORITHM],
            options={"require": ["iat", "sub"]},
        )
        assert payload["sub"] == "tester"
        assert "exp" not in payload
        assert verify_token(config, token) == payload

    def test_configured_ttl_adds_exp(self):
        """ACCESS_TOKEN_EXPIRE_MINUTES > 0 возвращает claim exp."""
        config = _settings(access_token_expire_minutes=30)
        token = create_access_token(config, {"sub": "tester"})
        payload = verify_token(config, token)
        assert payload is not None
        assert 1700 <= payload["exp"] - payload["iat"] <= 1900

    def test_custom_expires_delta(self):
        """Кастомный TTL применяется к exp."""
        config = _settings()
        token = create_access_token(
            config,
            {"sub": "tester"},
            expires_delta=timedelta(seconds=120),
        )
        payload = verify_token(config, token)
        assert payload is not None
        assert 100 <= payload["exp"] - payload["iat"] <= 130

    @pytest.mark.parametrize(
        "secret",
        ["", " " * 40, "short", "secret", "change-me-in-production"],
    )
    def test_rejects_invalid_secret(self, secret: str):
        """С невалидным секретом токен не выпускается."""
        with pytest.raises(ValueError):
            create_access_token(_settings(jwt_secret=secret), {"sub": "tester"})

    def test_rejects_bypassed_algorithm(self):
        """С подменённым на none алгоритмом токен не выпускается."""
        config = _settings()
        object.__setattr__(config, "jwt_algorithm", "none")
        with pytest.raises(ValueError, match="JWT_ALGORITHM"):
            create_access_token(config, {"sub": "tester"})

    @pytest.mark.parametrize("algorithm", sorted(ALLOWED_JWT_ALGORITHMS))
    def test_roundtrip_for_each_allowed_algorithm(self, algorithm: str):
        """HS256/HS384/HS512: выпуск и проверка согласованы."""
        config = _settings(jwt_algorithm=algorithm)
        token = create_access_token(config, {"sub": "tester"})
        payload = verify_token(config, token)
        assert payload is not None
        assert payload["sub"] == "tester"


class TestVerifyToken:
    """Проверка входящего токена."""

    def test_valid_token_passes(self):
        """Валидный токен с sub/iat/exp принимается."""
        config = _settings()
        token = _raw_token({"sub": "svc", "iat": int(time.time()), "exp": int(time.time()) + 60})
        payload = verify_token(config, token)
        assert payload is not None
        assert payload["sub"] == "svc"

    def test_valid_token_without_exp_passes(self):
        """Бессрочный токен без exp принимается."""
        token = _raw_token({"sub": "svc", "iat": int(time.time())})
        payload = verify_token(_settings(), token)
        assert payload is not None
        assert payload["sub"] == "svc"

    def test_garbage_token_rejected(self):
        """Мусор вместо токена — None."""
        assert verify_token(_settings(), "not-a-jwt") is None

    @pytest.mark.parametrize("missing", ["iat", "sub"])
    def test_missing_required_claim_rejected(self, missing: str):
        """Токен без iat или sub отклоняется."""
        now = int(time.time())
        payload: dict[str, object] = {"sub": "svc", "iat": now, "exp": now + 60}
        payload.pop(missing)
        token = _raw_token(payload)
        assert verify_token(_settings(), token) is None

    def test_expired_token_rejected(self):
        """Просроченный токен отклоняется."""
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now - 120, "exp": now - 60})
        assert verify_token(_settings(), token) is None

    def test_wrong_signature_rejected(self):
        """Токен, подписанный другим секретом, отклоняется."""
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            secret="o" * 64,
        )
        assert verify_token(_settings(), token) is None

    def test_algorithm_mismatch_rejected(self):
        """Токен HS512 не принимается настройками HS256."""
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            algorithm="HS512",
        )
        assert verify_token(_settings(jwt_algorithm="HS256"), token) is None

    def test_none_algorithm_token_rejected(self):
        """Токен с alg=none отклоняется (никакого none)."""
        now = int(time.time())
        token = _raw_token(
            {"sub": "svc", "iat": now, "exp": now + 60},
            secret="",
            algorithm="none",
        )
        assert jwt.get_unverified_header(token)["alg"] == "none"
        assert verify_token(_settings(), token) is None

    @pytest.mark.parametrize(
        "secret",
        ["", " " * 40, "short", "secret", "change-me-in-production"],
    )
    def test_invalid_secret_returns_none(self, secret: str):
        """Fail-closed: невалидный секрет в настройках — None, а не приём."""
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now, "exp": now + 60})
        assert verify_token(_settings(jwt_secret=secret), token) is None

    def test_bypassed_algorithm_returns_none(self):
        """Fail-closed: подменённый на none алгоритм — None."""
        config = _settings()
        object.__setattr__(config, "jwt_algorithm", "none")
        now = int(time.time())
        token = _raw_token({"sub": "svc", "iat": now, "exp": now + 60})
        assert verify_token(config, token) is None

    def test_token_without_exp_from_old_generator_accepted(self):
        """Старый «бессрочный» токен без exp снова принимается."""
        token = _raw_token({"sub": "svc", "iat": int(time.time())})
        payload = verify_token(_settings(), token)
        assert payload is not None
        assert payload["sub"] == "svc"


class TestVerifyCommonToken:
    """Проверка общего статического токена COMMON_API_TOKEN."""

    def test_matching_token_accepted(self):
        """Совпадающий токен принимается."""
        config = _settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token(config, VALID_COMMON_TOKEN) is True

    def test_wrong_token_rejected(self):
        """Неверный токен отклоняется."""
        config = _settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token(config, "x" * 64) is False

    def test_empty_configured_token_rejects_everything(self):
        """Пустой COMMON_API_TOKEN не пропускает ничего."""
        config = _settings()
        assert verify_common_token(config, "") is False
        assert verify_common_token(config, "c" * 64) is False
        assert verify_common_token(config, None) is False

    def test_empty_presented_token_rejected(self):
        """Пустой предъявленный токен отклоняется."""
        config = _settings(common_api_token=VALID_COMMON_TOKEN)
        assert verify_common_token(config, "") is False
        assert verify_common_token(config, None) is False


class TestLifespanSecurity:
    """Старт приложения не проходит с небезопасной конфигурацией."""

    @pytest.mark.asyncio
    async def test_lifespan_fails_on_empty_secret(self):
        """Пустой секрет — RuntimeError на старте, контейнер не собирается."""
        from main import create_app, lifespan

        app = create_app(_settings(jwt_secret=""))
        with pytest.raises(RuntimeError, match="JWT"):
            async with lifespan(app):
                pass  # pragma: no cover - сюда попасть не должны

    @pytest.mark.asyncio
    async def test_lifespan_fails_on_weak_secret(self):
        """Слабый секрет — RuntimeError на старте."""
        from main import create_app, lifespan

        app = create_app(_settings(jwt_secret="change-me-in-production"))
        with pytest.raises(RuntimeError, match="JWT"):
            async with lifespan(app):
                pass  # pragma: no cover


class TestDescribeSettings:
    """Секрет не попадает в снимок настроек для лога."""

    def test_secret_not_in_description(self):
        """describe_settings не содержит секрет и пароль."""
        secret = "q" * 64
        password = "p" * 24
        token = "e" * 24
        config = _settings(
            jwt_secret=secret,
            postgres_password=password,
            elma_token=token,
        )
        snapshot = describe_settings(config)

        assert secret not in str(snapshot)
        assert "jwt_secret" not in snapshot
        assert snapshot["jwt_secret_configured"] is True
        assert snapshot["jwt_algorithm"] == VALID_ALGORITHM
        assert password not in str(snapshot)
        assert token not in str(snapshot)

    def test_empty_secret_flag(self):
        """Пустой секрет отражается только флагом False."""
        snapshot = describe_settings(_settings(jwt_secret=""))
        assert snapshot["jwt_secret_configured"] is False
