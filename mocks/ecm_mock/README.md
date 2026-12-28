# Мок ELMA365

Заменяет ECM-систему на время демонстрации. Три сервиса стенда читают из неё
данные: `sync_service` обходит пять приложений, `ocr_service` забирает письма,
`analytics_service` собирает сделки, компании, задачи, проекты и файлы.

## Контракты, которые воспроизводит мок

Контракт выведен из кода сервисов, а не из документации ELMA365:

| Метод | Путь | Кто вызывает | Тело запроса | Ответ |
|---|---|---|---|---|
| `POST` | `/pub/v1/app/{ns}/{code}/list` | `sync_service`, `analytics_service` | `{"active", "size", "from", "fields", "filter":{"tf":{…}}}` | `{"result":{"result":[…],"total":N}}` |
| `POST` | `/pub/v1/user/list` | `analytics_service` | `{"size", "fields"}` | то же |
| `POST` | `/pub/v1/tasks/list` | `analytics_service` | `{"size", "fields", "closed", "filter":{"tf":{"state","templateNsAndCode","__updatedAt"}}}` | то же |
| `POST` | `/pub/v1/bpm/instance/bytemplate/{ns}/{code}/list` | `analytics_service` | `{"size", "active"}` (без `fields`) | то же |
| `GET` | `/pub/v1/app/{ns}/{code}/settings/status` | `analytics_service` | — | `{"statusItems":[{"id":N,"name":"…"}]}` |
| `POST` | `/pub/v1/app/{ns}/{code}/create` | `analytics_service` | `{"context":{…}}` | `{"item":{"__id":…}}` |
| `POST` | `/pub/v1/app/{ns}/{code}/{id}/update` | `analytics_service` | `{"context":{…}}` | `{"item":{…}}` |
| `GET` | `/pub/v1/disk/file/{file_id}` | `analytics_service` | — | `{"file":{"__id","__name","size","contentType"}}` |
| `GET` | `/pub/v1/disk/file/{file_id}/get-link` | `analytics_service` | — | `{"Link":"<url>"}` |
| `GET`/`POST` | `/files/{file_id}` | `analytics_service` / `ocr_service` | — | байты файла |
| `POST` | `/api/documents` | `ocr_service` (`ELMA_LIST_PATH`) | `{"active":true,"size":2000}` | `{"result":{"result":[…],"total":N}}` |
| `POST` | `/api/outgoing-documents` | `ocr_service` (`ELMA_OUTGOING_LIST_PATH`) | то же | то же |
| `GET` | `/` | docker healthcheck | — | `{"status":"ok"}` |

Дополнительно есть служебный маршрут `GET /api/_stats` — он показывает, сколько
элементов в каждом приложении. В настоящем ELMA365 такого маршрута нет.

### Почему `/files/{file_id}` отвечает на два метода

`ocr_service` скачивает документ **POST**-запросом
(`ElmaClient.download_document`), а `analytics_service` — **GET**
(`download_file`). Оба обязаны работать, поэтому маршрут зарегистрирован на оба
метода.

### Почему ссылка подставляется моком, а не лежит в фикстуре

Поле `url` — обычное поле приложения ELMA365, но адрес мока зависит от имени
контейнера (`ECM_PUBLIC_BASE_URL`), а генератор фикстур о нём не знает.
Поэтому мок сам добавляет `url` записям, у которых есть `__file`, а `url` пуст.
Без этого `ocr_service` не создал бы задачу по входящему документу: его клиент
требует непустой `url`.

## Что мок делает, а что нет

**Делает:**

* отдаёт списки с пагинацией (`from`/`size`) и полем `total`;
* понимает три формы значения в `filter.tf` — скаляр, массив и диапазон
  `{"min","max"}`;
* разбирает значения ELMA-полей: ENUM `[{"code":…}]`, числовой статус
  `{"status":N}`, массивы ссылок, скаляры;
* применяет `fields` — возвращает только запрошенные поля;
* отсеивает удалённые записи при `active: true`;
* помнит созданные и обновлённые элементы (`create`/`update`) до перезапуска;
* отдаёт реальные файлы из `demo/data` (`.docx`, `.pdf`, `.rtf`, `.xlsx`,
  `.txt`, `.png`).

**Не делает:**

* **не проверяет токен**: принимает любой `Authorization: Bearer …`;
* **не воспроизводит эффект «несуществующее поле обнуляет выдачу»**, из-за
  которого настоящий ELMA365 при лишнем имени в `fields` отдаёт пустой
  результат. Вместо этого отсутствующее поле просто не попадает в элемент.
  Клиенты стенда запрашивают только существующие поля, и обходить эту
  особенность в демо не нужно;
* **не сортирует** по `sortExpressions`: фикстуры уже упорядочены генератором;
* **не применяет `closed`** к `/tasks/list`: ветку выбирает сам фильтр
  (`filter.tf.state`), который мок обрабатывает;
* **не ограничивает доступ по IP, ролям и бизнес-процессам**;
* не является частью ни одного сервиса — это отдельное приложение.

## Данные

Все данные вымышленные и лежат в `mocks/fixtures/`:

| Файл | Содержимое |
|---|---|
| `ecm_apps.json` | списки приложений (документы, сделки, компании, КП, доп. соглашения, проекты, планы, задачи, виды деятельности) |
| `ecm_legacy_documents.json` | списки входящих и исходящих для `ocr_service` |
| `ecm_statuses.json` | статусы приложений |
| `ecm_users.json` | пользователи |
| `ecm_crm_tasks.json` | задачи CRM по шаблонам |
| `ecm_process_instances.json` | экземпляры процессов |
| `ecm_files.json` | реестр файлов: `file_id` → файл в `demo/data` |

Фикстуры не коммитятся: их создаёт `python tools/gen_demo_data.py`.

## Запуск

```bash
cd mocks/ecm_mock
python -m venv .venv && .venv/bin/pip install -r requirements.txt
FIXTURES_DIR=../fixtures \
DATA_DIR=../../demo/data \
ECM_PUBLIC_BASE_URL=http://localhost:8080 \
.venv/bin/uvicorn main:app --port 8080
```

Проверка:

```bash
curl -s http://localhost:8080/api/_stats
curl -s -X POST http://localhost:8080/pub/v1/app/chancellery/incoming_correspondence/list \
  -H 'Content-Type: application/json' \
  -d '{"active": true, "size": 2, "fields": {"__id": true, "__file": true, "url": true}}'
```
