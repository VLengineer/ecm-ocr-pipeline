# Демонстрационный стенд ecm-ocr-pipeline

Стенд поднимает все четыре сервиса конвейера и их внешние зависимости в виде
моков. Он самодостаточен: своя сеть, свои тома, никаких обращений в интернет и
никакой настоящей ECM-системы.

Все данные вымышленные: организации вида «ООО «Ромашка»», обезличенные
инициалы, синтетические номера и суммы. Реальных доменов, токенов и ФИО нет.

---

## 1. Быстрый старт

```bash
# 1. Сгенерировать документы, JSON-фикстуры и SQL-сид.
#    Один раз (и после каждого изменения генератора).
./.venv/bin/python tools/gen_demo_data.py
#    то же самое через Makefile:
make gen-data

# 2. Поднять стенд.
docker compose -f docker-compose.demo.yml up --build
```

Первая сборка требует сети: docker скачивает базовые образы, а сервисы
устанавливают Python- и системные пакеты (в `ocr_service` — LibreOffice).
**После сборки стенд работает полностью офлайн.**

Остановить: `Ctrl+C`, затем `docker compose -f docker-compose.demo.yml down`.
Удалить вместе с базой: `... down -v`.

### Что требует генератор данных

* Python 3.12 и четыре модуля: `python-docx`, `openpyxl`, `Pillow`, `PyMuPDF`
  (модуль `fitz`). Отдельная установка не нужна: все четыре уже перечислены в
  `services/ocr_service/requirement.txt`, то есть лежат в том же окружении, из
  которого запускаются тесты сервисов и `make gen-data`:

  ```bash
  python -m venv .venv
  ./.venv/bin/pip install -r services/ocr_service/requirement.txt
  ./.venv/bin/python tools/gen_demo_data.py
  ```

  Генератор сам проверяет зависимости **до** первой записи на диск: при
  нехватке модуля он печатает, каких именно не хватает, как их поставить, и
  завершается с ненулевым кодом. Ничего при этом не записывается. Проверить
  зависимости, ничего не генерируя: `./.venv/bin/python tools/gen_demo_data.py
  --check-deps`.

* TTF-шрифт с кириллицей: `fonts-dejavu-core` или `fonts-liberation`
  в Debian/Ubuntu. Без него падают генерация PDF и PNG-«сканов» — базовые
  шрифты PDF и Pillow кириллицу не содержат.

PDF собирается через PyMuPDF (а не reportlab): генератор обязан работать в том
же окружении, что и сервисы, иначе первый же шаг «Быстрого старта» требовал бы
необъявленной установки.

Генератор детерминированный: фиксированное зерно, повторный запуск даёт те же
файлы (проверяется сравнением контрольных сумм). Сборка идёт в промежуточный
каталог и подменяет итоговые артефакты целиком, поэтому падение на середине не
оставляет полузаписанное состояние. Флаг `--clean` дополнительно удаляет
прежние `demo/data`, `mocks/fixtures` и `demo/seed.sql` до генерации.

---

## 2. URL стенда

Наружу открыты только те сервисы, у которых есть что показать руками.

| Что | Адрес | Комментарий |
|---|---|---|
| OCR-сервис: Swagger | http://localhost:9010/docs | основной сервис конвейера |
| OCR-сервис: health | http://localhost:9010/ | |
| Sync-сервис: Swagger | http://localhost:9012/docs | ручной запуск сверки |
| Analytics: Swagger | http://localhost:9013/docs | отчёты CRM |
| PostgreSQL | — | только внутри сети стенда |

Мок ECM, мок n8n, мок Ollama и воркер наружу не смотрят: у моков нет
пользовательского API, а воркер работает в фоне. Их состояние видно через
логи и через сервисы:

```bash
docker compose -f docker-compose.demo.yml logs -f worker_service
docker compose -f docker-compose.demo.yml logs -f n8n_mock
```

Если на машине уже поднят рабочий контур разработки
(`services/docker-compose.yml` — он занимает те же порты 9010–9013),
переопределите хост-порты демо-стенда, не останавливая рабочий контур:

```bash
DEMO_OCR_PORT=9080 DEMO_SYNC_PORT=9082 DEMO_ANALYTICS_PORT=9083 \
  docker compose -f docker-compose.demo.yml up -d
```

Тогда Swagger будут на `http://localhost:9080/docs`, `9082/docs`, `9083/docs`.
Внутри сети порты сервисов не меняются.

---

## 3. Сквозной сценарий руками

### Шаг 0. Получить токен OCR-сервиса

```bash
TOKEN=$(curl -s -X POST http://localhost:9010/token \
  -H 'Content-Type: application/json' \
  -d '{"username": "demo", "password": "change-me-demo"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
echo "$TOKEN"
```

Логин и пароль — заглушки из `docker-compose.demo.yml`
(`OCR_AUTH_USERNAME` / `OCR_AUTH_PASSWORD`). Секретов в репозитории нет.

### Шаг 1. Загрузить документ и получить задачу

```bash
# Документ → base64 → POST /api/v1/ocr/documents.
# Сервис сам определит формат, сконвертирует его в изображения
# (LibreOffice для .docx, PyMuPDF для .pdf) и поставит задачу OCR в очередь.
python3 - <<'PY' > /tmp/upload.json
import base64, json, pathlib
data = base64.b64encode(pathlib.Path("demo/data/incoming_correspondence/demo-in-003.docx").read_bytes()).decode()
print(json.dumps({"document_id": "demo-manual-001", "document_base64": data,
                  "document_type": "incoming_correspondence"}))
PY

curl -s -X POST http://localhost:9010/api/v1/ocr/documents \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data @/tmp/upload.json
```

Ответ: `{"status": "accepted", "document_id": "demo-manual-001"}` — задача
создана.

### Шаг 2. Увидеть, что задача прошла конвейер

```bash
curl -s "http://localhost:9010/api/v1/tasks?state=completed&limit=20" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

Что происходит между шагами 1 и 2:

1. `ocr_service` поставил задачу в `waiting`;
2. `worker_service` забрал её, перевёл в `processing` и отправил на webhook
   n8n (мок) — `/webhook/ocr` или `/webhook/fill_rag_*`;
3. мок n8n «распознал» документ, отправил текст в `ocr_service`
   (`POST /api/v1/vectors`);
4. `ocr_service` нарезал текст на чанки, получил вектора у мока Ollama и
   записал их в `document_vector_store`, а журнал перевёл в `indexed`;
5. мок n8n вызвал callback `POST /api/v1/tasks/{id}/complete`;
6. задача стала `completed`.

Убедиться в шаге 4 можно прямо в базе:

```bash
docker compose -f docker-compose.demo.yml exec postgres \
  psql -U demo -d demo -c \
  "SELECT document_id, count(*) AS chunks FROM document_vector_store GROUP BY document_id ORDER BY 1;"
```

### Шаг 3. Прогнать сверку ECM → очередь

Это «настоящий» вход конвейера: сервис обходит пять приложений ECM и ставит
недостающие документы в очередь.

```bash
curl -s -X POST http://localhost:9012/api/v1/sync/run \
  -H "Authorization: Bearer change-me-common-api-token-0123456789abcdef" \
  | python3 -m json.tool

curl -s http://localhost:9012/api/v1/sync/status \
  -H "Authorization: Bearer change-me-common-api-token-0123456789abcdef" \
  | python3 -m json.tool
```

Токен здесь — `COMMON_API_TOKEN` демо-стенда, он же принимается всеми
защищёнными маршрутами сервисов.

Пачка сверки ограничена `SYNC_MAX_TASKS_PER_CYCLE` (в демо — 10), поэтому один
прогон ставит в очередь только часть документов: в ответе будет
`"limit_reached": true`. Запустите сверку ещё раз — она доберёт остаток.
Третий прогон вернёт `"enqueued": 0`: сверка сходится и не размножает задачи.
«Уже проиндексировано» считается по журналу `document_index_journal`, поэтому
повторные прогоны безопасны.

### Шаг 4. Посмотреть аналитику

```bash
TOKEN=change-me-common-api-token-0123456789abcdef
curl -s http://localhost:9013/api/v1/analytics/weeks -H "Authorization: Bearer $TOKEN"
curl -s http://localhost:9013/api/v1/analytics/latest -H "Authorization: Bearer $TOKEN"
curl -s -X POST http://localhost:9013/api/v1/closed-reports/refresh \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'
```

Последняя команда создаёт прогон и вызывает webhook n8n-мока; мок отвечает
`status=accepted`. Дальше прогон двигают `POST /api/v1/closed-reports/runs/{run_id}/prepare`
и `/complete` — это уже сценарий отчёта, а не конвейера индексации.

---

## 4. Что увидит проверяющий

* **Задачи реально обрабатываются.** После `up` воркер сам забирает
  `waiting`-задачи из сида: `GET /api/v1/tasks` показывает переход
  `waiting → processing → completed`, а в `document_vector_store` появляются
  чанки.
* **Документы реально конвертируются.** `POST /api/v1/convert` на
  сгенерированных `.docx`/`.pdf`/`.rtf`/`.xlsx`/`.txt`/`.png` даёт
  `document_sheets` — работает настоящий LibreOffice и PyMuPDF.
* **Сверка реально обходит ECM.** `POST /api/v1/sync/run` отвечает статистикой
  обхода (`scanned`, `enqueued`, `already_indexed`), журнал
  `document_index_journal` наполняется.
* **Аналитика реально считает.** `GET /api/v1/analytics/weeks` и `/latest`
  отдают готовые отчёты из `demo/seed.sql`, собранные по фикстурам сделок.
* **Ошибок конвейера нет.** В логах воркера нет `permanently failed`, в
  `/api/v1/tasks` нет задач в `error`.

---

## 5. Что мок, а что настоящее

### Настоящее

| Что | Где |
|---|---|
| Четыре сервиса целиком: Clean Architecture, use cases, репозитории, схема БД | `services/*` |
| Очередь задач и последовательная обработка, лестница повторов, возврат брошенных задач | `worker_service` |
| Логика сверки: пагинация, дедупликация, журнал индексации, одна активная задача на документ | `sync_service` |
| Конвертация документов: LibreOffice (Word/RTF/ODT/XLSX) и PyMuPDF (PDF, PDF-скан) | `ocr_service` |
| Чанкинг, батчи эмбеддингов, delete-then-insert в векторное хранилище | `ocr_service` + PostgreSQL |
| Отчёты аналитики: сбор фактов, статистика, жизненный цикл прогона | `analytics_service` |
| Схема PostgreSQL: `services/init_db/*.sql` применяется как есть, без копий | `db_init` |
| JWT-авторизация, CORS, allowlist скачивания, защита от SSRF | `ocr_service` |

### Мок

| Что | Чем заменено | Насколько честно |
|---|---|---|
| ECM-система ELMA365 | `mocks/ecm_mock` | воспроизводит контракт `/pub/v1`, выведенный из клиентов сервисов; данные — из JSON-фикстур |
| Workflow n8n (6 webhook-ов + 3 отчёта) | `mocks/n8n_mock` | принимает те же тела, что и настоящие webhook-и, и доводит задачу до конца: векторизация + callback |
| OCR/LLM-распознавание | `mocks/n8n_mock` | **не распознаёт**: возвращает заранее подготовленный текст документа из фикстуры |
| Ollama (эмбеддинг-модель, ~гигабайты весов) | `mocks/ollama_mock` | детерминированный псевдовектор размерности 768; семантики нет — близость векторов не отражает близость смысла |
| LLM-выжимки в отчётах аналитики | — | выжимки не считаются: `prepare`/`complete` вызываются вручную, а готовые отчёты лежат в сиде |

Ключевые ограничения, о которых стоит знать:

1. **Эмбеддинги не семантические.** Одна строка → один вектор (SHA-256 →
   нормализованный гауссов шум). Демо воспроизводимо, но семантический поиск
   на этих векторах смысла не имеет.
2. **Распознавание подменено.** Мок n8n берёт текст из
   `mocks/fixtures/n8n_documents.json`; настоящий OCR/LLM не вызывается.
3. **Эмбеддинг-модель `demo-embedding-model:768`** не существует — это
   заглушка мока.
4. **Мок ECM принимает любой токен** и не воспроизводит защиту настоящей ECM.
5. **Мок ECM не воспроизводит** эффект «несуществующее поле в `fields`
   обнуляет выдачу» и не сортирует по `sortExpressions`.
6. **Данные вымышленные и живут только в стенде.** Мок n8n хранит журнал
   принятых вызовов в памяти процесса: он исчезает при перезапуске.

---

## 6. Из чего состоит стенд

| Компонент | Роль | Порт наружу |
|---|---|---|
| `postgres` | PostgreSQL 16 с pgvector | нет |
| `db_init` | применяет `services/init_db/*.sql` и `demo/seed.sql` | нет |
| `ecm_mock` | мок ELMA365 | нет |
| `n8n_mock` | мок webhook-ов n8n | нет |
| `ollama_mock` | мок эмбеддингов Ollama | нет |
| `ocr_service` | OCR, конвертация, векторное хранилище, очередь | **9010** |
| `worker_service` | воркер очереди | нет |
| `sync_service` | сверка ECM → очередь | **9012** |
| `analytics_service` | отчёты CRM | **9013** |

### Схема данных

`db_init` применяет **настоящие** миграции из `services/init_db` — без копий,
чтобы схема стенда не разъезжалась со схемой сервисов. Пропускается ровно одна
миграция: `15_backfill_doc_kind.sql`.

Это разовый бэкфилл **легаси**-данных: он проставляет
`document_vector_store.metadata->>'doc_kind'` строкам, проиндексированным до
введения ключа, и падает по собственному предохранителю, если журнал
индексации пуст. На демо-БД бэкфиллить нечего: сид и мок n8n пишут `doc_kind`
сразу. Решение явное и закомментировано в
`demo/postgres/00-apply-migrations.sh`.

`db_init` — отдельный сервис, а не `docker-entrypoint-initdb.d`, потому что
точка входа postgres применяет файлы только при первой инициализации тома:
после `down` без `-v` новый сид не применился бы. Здесь схема и сид
применяются при каждом `up` и идемпотентны: миграции используют
`IF NOT EXISTS` / `CREATE OR REPLACE`, сид — `ON CONFLICT DO NOTHING` и
delete-then-insert для чанков.

### Что генерируется

| Каталог | Содержимое |
|---|---|
| `demo/data/` | 17 документов: `.docx`, `.pdf`, `.rtf`, `.xlsx`, `.txt` (в т.ч. один в `cp1251`), `.png`-«сканы» |
| `mocks/fixtures/` | JSON-фикстуры мока ECM, тексты документов для мока n8n, параметры мока Ollama |
| `demo/seed.sql` | журнал индексации, чанки векторов, `waiting`-задачи, готовые отчёты аналитики |

Ни один из этих артефактов не коммитится: они воспроизводятся одной командой
(`python tools/gen_demo_data.py`). Соответствующие строки перечислены в
`.gitignore`.

---

## 7. Частые вопросы и проблемы

**Стенд поднялся, но задач в очереди нет.**
Проверьте, что генератор данных запускался: без `demo/seed.sql` сервис
`db_init` завершится с ошибкой и остальные сервисы не стартуют.
`docker compose -f docker-compose.demo.yml logs db_init`.

**Задача висит в `processing`.**
Смотрите логи воркера и мока n8n. Если мок n8n не смог вызвать callback
(например, `COMMON_API_TOKEN` в моке не совпал с сервисами), задача
освободится через `WORKER_STALE_PROCESSING_TIMEOUT_SEC` (в демо — 600 с).

**Хочу применить новый сид без удаления базы.**
Достаточно `python tools/gen_demo_data.py` и
`docker compose -f docker-compose.demo.yml up -d`: `db_init` применит сид
повторно, ничего не задвоив.

**Хочу чистую базу.**
`docker compose -f docker-compose.demo.yml down -v`.

**Порт занят.**
Порты 9010, 9012, 9013 могут быть заняты рабочим контуром. Посмотрите
`docker ps` и при необходимости измените публикацию портов в
`docker-compose.demo.yml`.

**Как заглянуть внутрь моков.**
У мока ECM есть `GET /api/_stats`, у мока n8n — `GET /api/_calls`. Они не
опубликованы наружу, поэтому обращайтесь изнутри сети:

```bash
docker compose -f docker-compose.demo.yml exec ocr_service \
  python -c "import urllib.request;print(urllib.request.urlopen('http://ecm_mock:8080/api/_stats').read().decode())"
docker compose -f docker-compose.demo.yml exec ocr_service \
  python -c "import urllib.request;print(urllib.request.urlopen('http://n8n_mock:5678/api/_calls').read().decode())"
```
