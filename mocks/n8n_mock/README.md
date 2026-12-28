# Мок n8n

Заменяет workflow n8n на время демонстрации. `worker_service` не обрабатывает
документы сам: он передаёт задачу по webhook-у, а работу делает n8n. Мок
принимает те же webhook-и и отвечает правдоподобно — без n8n, без LLM и без
интернета.

## Что реализовано

| Метод | Путь | Кто вызывает | Ответ |
|---|---|---|---|
| `POST` | `/webhook/ocr` | `worker_service` | `status`, `pages`, `raw_text`, `callback` |
| `POST` | `/webhook/recognize_document` | `ocr_service` (`/api/v1/ocr/recognize`) | `raw_text` (обязательное поле) |
| `POST` | `/webhook/create_elma_document` | `ocr_service` | `status=created`, `created_record_id` |
| `POST` | `/webhook/fill_rag_incoming_correspondence` | `worker_service` | `status`, `doc_kind`, `chunks_count`, `callback` |
| `POST` | `/webhook/fill_rag_outgoing_correspondence` | `worker_service` | то же |
| `POST` | `/webhook/fill_rag_incoming_contract` | `worker_service` | то же |
| `POST` | `/webhook/fill_rag_outgoing_contract` | `worker_service` | то же |
| `POST` | `/webhook/fill_rag_generic_document` | `worker_service` | то же |
| `POST` | `/webhook/analytics-crm-weekly` | `analytics_service` | `status=accepted` |
| `POST` | `/webhook/project-reports-ai` | `analytics_service` | `status=accepted` |
| `POST` | `/webhook/closed-reports-ai` | `analytics_service` | `status=accepted` |
| `GET` | `/api/_calls` | человек | журнал принятых вызовов (только у мока) |
| `GET` | `/` | docker healthcheck | `status=ok` |

Есть и второй адрес создания документа — `/webhook/create_document`: у
`worker_service` и `ocr_service` имена путей по умолчанию разные, и мок
отвечает на оба.

Все webhook-и принимают любой `Authorization: Bearer …` — токен не
проверяется, потому что настоящих секретов в демо нет.

## Что мок делает «по-настоящему»

В отличие от простой заглушки, мок проходит те же два шага, что настоящий
workflow:

1. **Векторизация.** `POST {OCR_SERVICE_BASE_URL}/api/v1/vectors` с текстом
   документа и метаданными. Внутри `ocr_service` работает чанкинг и мок
   Ollama, чанки ложатся в `document_vector_store`, журнал получает `indexed`.
2. **Callback задачи.** Успех → `POST /api/v1/tasks/{task_id}/complete`.
   Ошибка векторизации → `POST /api/v1/tasks/fail-processing` с `task_id` —
   та же ветка, что у workflow при падении, чтобы задача не осталась в
   `processing` и не заблокировала последовательную очередь.

Поэтому после `docker compose up` задачи из очереди действительно становятся
`completed`, а в `document_vector_store` появляются чанки.

Callback-и включаются переменной `CALLBACKS_ENABLED` (по умолчанию `true`) и
требуют `COMMON_API_TOKEN`, совпадающего с настройкой сервисов. Если токен не
задан, мок только отвечает на webhook-и и пишет об этом предупреждение в лог.

## Откуда берётся «распознанный» текст

Настоящего OCR нет. Текст берётся:

1. из фикстуры `mocks/fixtures/n8n_documents.json` по `document_id` — её пишет
   `tools/gen_demo_data.py`, поэтому «распознавание» демо-документа возвращает
   именно его содержимое;
2. из полей самого запроса (`__name`, `subject`, `description`, …) — для
   документов, которых нет в фикстуре;
3. из шаблона `mocks/fixtures/n8n_responses.json` — последний резерв.

## Запуск

```bash
cd mocks/n8n_mock
python -m venv .venv && .venv/bin/pip install -r requirements.txt
FIXTURES_DIR=../fixtures \
COMMON_API_TOKEN=change-me-common-api-token-0123456789abcdef \
OCR_SERVICE_BASE_URL=http://localhost:9010 \
.venv/bin/uvicorn main:app --port 5678
```

Проверка:

```bash
curl -s -X POST http://localhost:5678/webhook/recognize_document \
  -H 'Content-Type: application/json' \
  -d '{"document_id": "demo-in-001"}' | head -c 300
```
