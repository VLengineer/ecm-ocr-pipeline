"""Регрессионные тесты путей вебхуков n8n в конфиге воркера.

Воркер ходит в n8n по production-URL вебхуков (``/webhook/...``).
Путь ``/webhook-test/...`` работает только при включённом «Listen for test
event» в редакторе n8n, а в обычной работе отдаёт 404: задача падала с
``httpx.HTTPStatusError: 404 Not Found``, исчерпывала ретраи
(``retry_count`` 12) и документ навсегда оставался ``pending`` в журнале
``document_index_journal`` — в векторное хранилище он не попадал, а в n8n
не появлялось ни одного исполнения (запрос до n8n не доходил).

Проверяются объявленные дефолты (не зависят от переменных окружения)
и сборка URL из базового адреса и пути.
"""

from __future__ import annotations

import pytest

from app.core.config import Settings

#: Поля настроек с путями вебхуков n8n.
WEBHOOK_PATH_FIELDS = tuple(
    name for name in Settings.model_fields if name.endswith("_webhook_path")
)


def test_webhook_path_fields_are_not_empty() -> None:
    """Список проверяемых полей собран — иначе тест ниже ничего не проверит."""
    assert len(WEBHOOK_PATH_FIELDS) == 7, WEBHOOK_PATH_FIELDS


@pytest.mark.parametrize("field_name", WEBHOOK_PATH_FIELDS)
def test_declared_default_is_production_path(field_name: str) -> None:
    """Дефолт пути — ``/webhook/...``, а не ``/webhook-test/...``."""
    default = Settings.model_fields[field_name].default

    assert isinstance(default, str), f"{field_name}={default!r}"
    assert default.startswith("/webhook/"), f"{field_name}={default}"
    assert "webhook-test" not in default


@pytest.mark.parametrize("field_name", WEBHOOK_PATH_FIELDS)
def test_build_webhook_url_uses_the_path(field_name: str) -> None:
    """URL вебхука собирается как ``<n8n_base_url><path>`` без ``webhook-test``."""
    url_field = field_name[: -len("_path")] + "_url"
    path = Settings.model_fields[field_name].default
    settings = Settings(
        n8n_base_url="http://n8n-host:5678/",
        **{field_name: path},
    )

    url = getattr(settings, url_field)

    assert url == f"http://n8n-host:5678{path}"
    assert "/webhook-test/" not in url
