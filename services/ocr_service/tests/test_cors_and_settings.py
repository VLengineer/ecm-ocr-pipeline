"""Тесты безопасности конфигурации OCR-сервиса: CORS, auth, ELMA allowlist.

Проверяется, что:
* CORS не включает wildcard и при пустом ``CORS_ALLOW_ORIGINS`` middleware
  не добавляется; при непустом — только перечисленные origin, без credentials
  и с узким набором методов/заголовков;
* ``OCR_AUTH_*`` и ``ELMA_DOWNLOAD_ALLOWED_HOSTS`` парсятся из env через
  запятую и из JSON-массива;
* в ``main.py`` нет ``allow_origins=["*"]``.
"""

from __future__ import annotations

import inspect

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.core.config import Settings
import main as main_module


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def _cors_middlewares(app: FastAPI) -> list:
    return [m for m in app.user_middleware if m.cls is CORSMiddleware]


# ──────────────────────────────────────────────────────────────────────
# Парсинг списков из env
# ──────────────────────────────────────────────────────────────────────


class TestListSettingsParsing:
    """CORS_ALLOW_ORIGINS и ELMA_DOWNLOAD_ALLOWED_HOSTS: запятая и JSON."""

    def test_cors_comma_separated(self):
        """Список origin через запятую (как в env)."""
        config = _settings(cors_allow_origins="https://a.example.com, http://localhost:3000")
        assert config.cors_allow_origins == [
            "https://a.example.com",
            "http://localhost:3000",
        ]

    def test_cors_json_array(self):
        """JSON-массив также поддерживается."""
        config = _settings(cors_allow_origins='["https://a.example.com","https://b.example.com"]')
        assert config.cors_allow_origins == [
            "https://a.example.com",
            "https://b.example.com",
        ]

    def test_cors_empty_default(self):
        """По умолчанию список пуст — CORS не включён."""
        assert _settings().cors_allow_origins == []

    def test_wildcard_is_dropped(self):
        """Wildcard '*' отбрасывается: «разрешить всё» недопустимо."""
        config = _settings(
            cors_allow_origins="*, https://a.example.com",
            elma_download_allowed_hosts="*, elma.example.com",
        )
        assert config.cors_allow_origins == ["https://a.example.com"]
        assert config.elma_download_allowed_hosts == ["elma.example.com"]

    def test_only_wildcard_becomes_empty(self):
        """Если задан только '*', список остаётся пустым."""
        assert _settings(cors_allow_origins="*").cors_allow_origins == []

    def test_elma_allowed_hosts_comma_and_json(self):
        """ELMA_DOWNLOAD_ALLOWED_HOSTS: запятая и JSON-массив."""
        assert _settings(
            elma_download_allowed_hosts="files.example.com, cdn.example.com"
        ).elma_download_allowed_hosts == ["files.example.com", "cdn.example.com"]
        assert _settings(
            elma_download_allowed_hosts='["files.example.com"]'
        ).elma_download_allowed_hosts == ["files.example.com"]

    def test_env_variables_are_read(self, monkeypatch):
        """Значения читаются из переменных окружения."""
        monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://a.example.com,https://b.example.com")
        monkeypatch.setenv("ELMA_DOWNLOAD_ALLOWED_HOSTS", "files.example.com")
        monkeypatch.setenv("OCR_AUTH_USERNAME", "admin")
        monkeypatch.setenv("OCR_AUTH_PASSWORD", "pass")

        config = _settings()
        assert config.cors_allow_origins == ["https://a.example.com", "https://b.example.com"]
        assert config.elma_download_allowed_hosts == ["files.example.com"]
        assert config.ocr_auth_username == "admin"
        assert config.ocr_auth_password == "pass"

    def test_auth_defaults_empty(self):
        """По умолчанию учётные данные /token не заданы."""
        config = _settings()
        assert config.ocr_auth_username == ""
        assert config.ocr_auth_password == ""


# ──────────────────────────────────────────────────────────────────────
# CORS middleware
# ──────────────────────────────────────────────────────────────────────


class TestCorsMiddleware:
    """CORS: никаких wildcard, только явный allowlist."""

    def test_no_cors_middleware_when_origins_empty(self):
        """Пустой CORS_ALLOW_ORIGINS — middleware не подключается."""
        app = FastAPI()
        main_module._add_cors_middleware(app, _settings(cors_allow_origins=[]))
        assert _cors_middlewares(app) == []

    def test_cors_middleware_configured_without_wildcards(self):
        """При непустом списке параметры строгие: без *, без credentials."""
        app = FastAPI()
        main_module._add_cors_middleware(
            app,
            _settings(cors_allow_origins="https://a.example.com,https://b.example.com"),
        )
        cors = _cors_middlewares(app)
        assert len(cors) == 1
        kwargs = cors[0].kwargs
        assert kwargs["allow_origins"] == ["https://a.example.com", "https://b.example.com"]
        assert "*" not in kwargs["allow_origins"]
        assert kwargs["allow_credentials"] is False
        assert kwargs["allow_methods"] == ["GET", "POST", "DELETE", "OPTIONS"]
        assert kwargs["allow_headers"] == ["Authorization", "Content-Type"]

    def test_cors_rejects_wildcard_even_if_injected(self):
        """Wildcard в списке origin — RuntimeError (защита от опечатки)."""
        app = FastAPI()
        config = _settings()
        config.cors_allow_origins = ["*"]
        with pytest.raises(RuntimeError, match="CORS_ALLOW_ORIGINS"):
            main_module._add_cors_middleware(app, config)

    def test_preflight_allows_only_listed_origin(self):
        """Preflight: разрешённый origin получает заголовок, чужой — нет."""
        app = FastAPI()
        main_module._add_cors_middleware(app, _settings(cors_allow_origins="https://a.example.com"))
        client = TestClient(app)

        allowed = client.options(
            "/",
            headers={
                "Origin": "https://a.example.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type",
            },
        )
        assert allowed.headers.get("access-control-allow-origin") == "https://a.example.com"
        assert allowed.headers.get("access-control-allow-credentials") is None

        denied = client.options(
            "/",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert "access-control-allow-origin" not in denied.headers

    def test_preflight_disallows_patch_and_put(self):
        """Методы вне списка (PUT/PATCH) не разрешаются."""
        app = FastAPI()
        main_module._add_cors_middleware(app, _settings(cors_allow_origins="https://a.example.com"))
        client = TestClient(app)

        response = client.options(
            "/",
            headers={
                "Origin": "https://a.example.com",
                "Access-Control-Request-Method": "PATCH",
            },
        )
        assert response.status_code == 400
        allowed_methods = response.headers.get("access-control-allow-methods", "")
        assert "PATCH" not in allowed_methods

    def test_main_source_has_no_wildcard_cors(self):
        """В исходнике main.py нет allow_origins=['*'] и allow_credentials=True."""
        source = inspect.getsource(main_module)
        assert 'allow_origins=["*"]' not in source
        assert "allow_origins=['*']" not in source
        assert "allow_credentials=True" not in source
        assert 'allow_methods=["*"]' not in source
        assert 'allow_headers=["*"]' not in source

    def test_main_app_has_no_wildcard_cors_middleware(self):
        """Собранный ``app`` не содержит CORS с wildcard origins."""
        for middleware in main_module.app.user_middleware:
            kwargs = getattr(middleware, "kwargs", {}) or {}
            origins = kwargs.get("allow_origins") or []
            assert "*" not in origins
            if middleware.cls is CORSMiddleware:
                assert kwargs.get("allow_credentials") is False
