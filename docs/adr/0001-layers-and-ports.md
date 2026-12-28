# ADR 0001. Слоистая архитектура и порты/адаптеры в сервисах

**Статус:** Принято
**Дата:** 2026-12-28

## Контекст

Конвейер состоит из четырёх сервисов, каждый из которых общается с внешним
миром: ELMA365 (REST), Ollama (эмбеддинги), n8n (webhook'и), PostgreSQL,
конвертеры форматов (docx/pdf/rtf/xlsx/сканы). Бизнес-правила — определение
охвата отчёта, порядок операций векторизации, распределение лимита сверки —
не должны зависеть от того, чем именно эти внешние системы вызваны.

## Решение

В каждом сервисе код разделён на четыре слоя:

1. `app/domain` — сущности и модели, доменные сервисы (чистые функции и
   правила), порты — интерфейсы того, что домену нужно от внешнего мира.
2. `app/application` — use case'ы (оркестрация) и DTO.
3. `app/infrastructure` — адаптеры: SQLAlchemy, httpx, конвертеры, клиенты.
4. `app/presentation` — FastAPI: маршруты, схемы, DI.

Порт объявляется в домене как `typing.Protocol` и не упоминает SQLAlchemy,
httpx или FastAPI — это прямо записано в docstring'ах портов
(`sync_ports.py`, `analytics_ports.py`). Use case получает порты через
параметры конструктора; конкретика собирается только в composition root:
`app/core/container.py` у `sync_service` и `analytics_service`,
`app/presentation/api/deps.py` у `ocr_service`.

Правило зависимостей соблюдается машинно-проверяемо: поиск импортов
`fastapi|sqlalchemy|httpx|pydantic|jwt` в `*/app/domain` и
`*/app/application` не даёт совпадений, а импортов `app.infrastructure`
в этих слоях нет вовсе.

## Последствия

### Плюсы

- Use case'ы тестируются на двойниках без БД и сети: `sync_service` получает
  `SyncUnitOfWorkFactoryPort`, логгер и параметры цикла, а не класс
  `Settings` с DSN и секретами.
- Замена адаптера (HTTP-клиент, способ хранения) не затрагивает правила.
- Домен читается как описание предметной области: например, правило охвата
  отчёта лежит в `domain/services/deal_scope.py`, а не в маршруте.
- Появился слой портов там, где он реально нужен: `JsonLoggerPort` введён,
  чтобы use case не зависел от `stdlib.logging`.

### Минусы

- Больше файлов и явная сборка зависимостей: добавление одного вызова
  требует правки порта, адаптера и composition root.
- `Protocol` не проверяется при импорте; кроме `@runtime_checkable`-проверок
  рантайм не поймает расхождение реализации с портом.
- Файл портов может разрастаться: `analytics_ports.py` — 572 строки, из них
  значительная часть — репозитории прогонов отчётов.

### Риски

- Порт может «протечь» деталями драйвера: сигнатуры с `AsyncContextManager`
  и `Sequence` намекают на SQL, хотя и не называют его.
- Часть адаптеров всё ещё шарится между слоями через `app.core` (конфиг,
  логгер), что размывает границу «домен не знает о фреймворках».

## Альтернативы

- **Слои без портов** (use case импортирует конкретный репозиторий) — меньше
  файлов, но тесты требуют БД, а смена клиента тянет правки в бизнес-логике.
- **Абстрактные базовые классы вместо `Protocol`** — ошибки реализации
  видны на импорте, но появляется жёсткая связь через наследование.
- **Общий пакет слоёв на все четыре сервиса** — отвергнуто: сервисы
  деплоятся и версионируются раздельно, а наборы портов у них разные.

## Ссылки на код

- `services/ocr_service/app/domain/ports/repositories.py`,
  `services/ocr_service/app/domain/ports/services.py`
- `services/sync_service/app/domain/ports/sync_ports.py`
- `services/analytics_service/app/domain/ports/analytics_ports.py`
- `services/sync_service/app/core/container.py`,
  `services/analytics_service/app/core/container.py`
- `services/ocr_service/app/presentation/api/deps.py`
- `services/ocr_service/app/application/use_cases/vectorize_document_use_case.py`
