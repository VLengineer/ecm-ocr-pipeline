# Контракт: отчёт по успешно закрытым сделкам (analytics_service)

Статус: согласовано с заказчиком 2026-12-17 (dev-контур, потом миграция на прод).

## Цель

Страница в CRM ELMA365 с виджетом «Код» показывает руководителю отдела продаж
успешно закрытые сделки за выбранный период, сгруппированные по менеджерам
(ответственным), с суммой сделки, бюджетом проекта, вкладом сотрудников по
завершённым задачам, КП/договорами/доп. соглашениями и ИИ-аналитикой.
Формирование запускается кнопкой; ИИ идёт 5–10 минут, пока идёт — на странице
надпись «формируется».

## Согласованные решения

| Тема | Решение |
|---|---|
| Охват | `_clients/_leads`, `status = closed_success` (раздел `_clients`), удалённые исключаются (`active: true`) |
| Дата периода | `__statusChangedAt` (момент перехода в «Закрыта успешно»; проверено: у всех закрытых успешно `__status.status=6` и `status.code=closed_success`) |
| Период | Выбор `period_from`/`period_to` (включительно, Europe/Moscow), по умолчанию — текущий год |
| Вклад | Только по задачам: доля завершённых (`state=closed`) задач по исполнителям, сумма = 100%. Задачи с несколькими исполнителями делят вес поровну. Отменённые/открытые не учитываются. Учитываются все задачи, привязанные к сделке (`__item.code=_leads`, `__item.id` = сделка), любые шаблоны (`_call`, `_letter`, `_meeting`, `system:task`, `approve_budget` и т.д.) — за всю жизнь сделки. Сделка без завершённых задач: `contribution_status = no_data`, «нет данных» |
| Суммы | `amount_rub` — сумма сделки; `budget.amount_rub` — бюджет проекта из xlsx `projectBudget`. Суммы — для инфографики, в расчёт вклада не входят |
| Бюджет | Парсится из xlsx-файла `projectBudget` (см. `budget_xlsx.py`). Файла нет → `budget.status=no_file`, «бюджет не приложен». Файл есть, но не распознан → `unparsed` → «бюджет не распознан»; файл есть, но пустой шаблон без сумм → `empty` → «бюджет не заполнен» |
| КП/договоры/доп. соглашения | Показываются как информация по сделке (`commercial_offer`, `outgoing_contract`, `incoming_contract`, `additional_agreements` через `outgoingContract`/`incomingContract`); в вклад не входят |
| ИИ-аналитика | По сделкам, где есть завершённые задачи (выжимка LLM), + общий синтез по периоду |
| Хранение | PostgreSQL `analytics_service` (прогоны/выжимки) + одиночный элемент состояния в системном приложении ELMA (`system_repositories/closed_deals_report`). Каждое новое формирование перезаписывает элемент |
| Виджет | Читает данные только через API `analytics_service`. Серверный скрипт виджета хранит Bearer-токен (как в недельной аналитике) и ходит в сервис |
| Страница | Новая страница в разделе CRM (`_clients`), создаётся вручную в редакторе ELMA (API не умеет создавать страницы/приложения) |
| Dev | `analytics_service_dev` и остальные dev-контейнеры переключаются на `elma-dev.example.com`; файлы бюджета на dev скачиваются с прод-ELMA по id файла (id совпадают) |

## Компоненты

| Компонент | Где | Порт |
|---|---|---|
| `analytics_service` | `services/analytics_service/` (расширение существующего) | dev 9013, prod 8013 |
| n8n workflow `closed_deals_ai` | n8n_test (dev) → потом n8n_prod | — |
| Виджет «Код» + страница | виджет в ECM (вне репозитория) + раздел CRM | — |
| Миграция БД | `services/init_db/11_closed_deals_report.sql` | — |
| Элемент состояния | `system_repositories/closed_deals_report` (создаётся вручную в ELMA) | — |

## Источники данных (ELMA Web API `/pub/v1`)

- Сделки: `POST /app/_clients/_leads/list`, `active:true`,
  `filter.tf.status = "closed_success"`,
  `filter.tf.__statusChangedAt = {min: period.start, max: period.end}`,
  поля: `__id,__name,status,__status,_owner,_companies,dealAmount,description,
  _lastActivity,dealStartDate,__createdAt,__updatedAt,__statusChangedAt,
  dealCloseDate,projectBudget,commercialOffers,__deletedAt`.
- Задачи: `POST /tasks/list`, `closed:true`, `filter.tf.state = "closed"`,
  по шаблонам `_clients._leads:_call`, `_clients._leads:_letter`,
  `_clients._leads:_meeting`, `_clients._leads:_webinar`,
  `_clients._leads:_crm_task_quest`, `_clients._leads:approve_budget`,
  `system:task` (по одному запросу на шаблон). Привязка: `__item.code == "_leads"`
  и `__item.id` в множестве сделок периода. Все исполнители — `performers`.
- Договоры: `contract_management/outgoing_contract`, `incoming_contract`; поле
  `deal` (массив id сделок). КП: `contract_management/commercial_offer`, поле
  `deal`. Доп. соглашения: `contract_management/additional_agreements`
  (`incomingContract`, `outgoingContract` → id договоров → договор → сделка).
- Бюджет: поле сделки `projectBudget` — массив id файлов. Метаданные:
  `GET /disk/file/{id}`, ссылка: `GET /disk/file/{id}/get-link` (ответ —
  поле `Link`), скачивание — GET по ссылке (без Authorization). На dev-контуре
  ссылки отдают 404 → скачивание файлов бюджета идёт с прод-ELMA по тем же id
  (настройки `CLOSED_BUDGET_ELMA_BASE_URL`, `CLOSED_BUDGET_ELMA_TOKEN`; если не
  заданы — используется основной ELMA).
- Пользователи: `POST /user/list` (`__id,__name,email`). Компании:
  `POST /app/_clients/_companies/list`.
- Все запросы — POST JSON, `Authorization: Bearer`, `size` до 10000, пагинация `from`.

## Модель данных (миграция `services/init_db/11_closed_deals_report.sql`)

```sql
analytics_closed_runs (
  run_id UUID PRIMARY KEY,
  period_from DATE NOT NULL,
  period_to DATE NOT NULL,
  period_key VARCHAR(32) NOT NULL,        -- 'YYYY-MM-DD_YYYY-MM-DD'
  state VARCHAR(16) NOT NULL,             -- forming|ready|error
  report JSONB,                           -- готовый report JSON
  model VARCHAR(128),
  error TEXT,
  ai_status VARCHAR(16) NOT NULL DEFAULT 'pending',  -- pending|ok|error|skipped
  ai_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ
)
analytics_closed_deals (
  run_id UUID NOT NULL REFERENCES analytics_closed_runs(run_id) ON DELETE CASCADE,
  deal_id VARCHAR(64) NOT NULL,
  name TEXT,
  package JSONB NOT NULL,                 -- пакет фактов для LLM
  summary JSONB,                          -- ответ LLM
  summary_status VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
  summary_error TEXT,
  summary_model VARCHAR(128),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, deal_id)
)
```
Индексы: `analytics_closed_runs(period_key, created_at DESC)`,
`analytics_closed_deals(run_id)`. Retention: удалять прогоны старше 180 дней.

## API (Bearer `ANALYTICS_API_TOKEN` или `COMMON_API_TOKEN`)

Префикс `/api/v1/closed-reports`.

Авторизация: `Authorization: Bearer <ANALYTICS_API_TOKEN>` или `Authorization: Bearer <COMMON_API_TOKEN>`; в dev-контуре оба совпадают, поэтому для серверного скрипта виджета и n8n используется единый `COMMON_API_TOKEN`. Без заголовка или с неверным токеном — `401 {"detail":"Invalid or missing token"}`.

### `POST /refresh` — запустить формирование
Тело: `{"period_from": "YYYY-MM-DD", "period_to": "YYYY-MM-DD"}` (оба
необязательны; пустые — текущий год Europe/Moscow).
- Если есть активный прогон (`forming`) — он переводится в `error`
  («заменён новым формированием»), создаётся новый.
- Сервис создаёт `analytics_closed_runs` (state=forming), перезаписывает
  элемент состояния в ELMA (state=forming, period_from, period_to, run_id),
  вызывает n8n webhook (X-Analytics-Token = токен credential «Analytics Webhook Token»: в dev — `COMMON_API_TOKEN`, в prod — `ANALYTICS_API_TOKEN`, тело
  `{"run_id": "<uuid>"}`), отвечает `200 {"run_id","state":"forming",
  "period_from","period_to","period_key"}`.
- 503, если `CLOSED_REPORTS_N8N_WEBHOOK_URL` не задан.

### `GET /latest?period_from=&period_to=` — состояние последнего прогона
Без параметров — последний прогон по `created_at`. С параметрами — последний
прогон за период (`period_key`).
Ответ `200`:
```json
{"run_id": "...", "state": "forming|ready|error", "ai_status": "pending|ok|error|skipped",
 "period_from": "YYYY-MM-DD", "period_to": "YYYY-MM-DD", "period_key": "...",
 "error": null, "report": {...} | null}
```
`404 {"detail":"report not found"}`, если прогонов нет.

### `GET /runs/{run_id}` — то же по id прогона (404, если нет).

### `POST /runs/{run_id}/prepare` — внутренний (n8n)
Собирает детерминированный отчёт: выгружает сделки/задачи/договоры/КП/доп.
соглашения/бюджеты/пользователей из ELMA, считает вклад и сохраняет `report`
в `analytics_closed_runs` (state остаётся `forming`), сохраняет пакеты фактов
в `analytics_closed_deals` для сделок с завершёнными задачами
(`summary_status='pending'`).
Ответ: `{"run_id","period_from","period_to","deals_count", "deals": [{"deal_id","name","package":{...}}]}`.
`409`, если state != forming; `404`, если прогона нет.

### `POST /runs/{run_id}/deals/{deal_id}/summary` — внутренний (n8n)
Тело: `{"summary": {...} | null, "model": "...", "error": "..."}`.
Сохраняет выжимку или ошибку по сделке. `200 {"status":"ok"}`; `404`, если
сделки нет в прогоне; `409`, если прогон не `forming`.

### `POST /runs/{run_id}/complete` — внутренний (n8n)
Тело: `{"synthesis": {"overview": "...", "key_risks": [...], "recommendations": [...]},
"model": "...", "errors": [...]}`.
Вливает выжимки и синтез в report, ставит `state=ready`, `ai_status=ok`
(или `error`, если LLM-выжимки упали), обновляет элемент состояния ELMA
(state=ready, report в элемент не пишется — он читается через API).
Ответ: `200 {"status":"ready","run_id":"..."}`; `409`, если прогон не forming.

### `POST /runs/{run_id}/fail` — внутренний (n8n)
Тело: `{"error": "..."}`. Ставит `state=error`, `error`, обновляет элемент
состояния. `200 {"status":"error"}`.

Ошибки: JSON `{"detail": "..."}` с 400/401/404/409/500/503.

## Report JSON (детерминированная часть + AI)

```json
{
  "report_type": "closed_deals",
  "period_from": "2026-01-01", "period_to": "2026-12-31",
  "period_key": "2026-01-01_2026-12-31",
  "generated_at": "2026-12-17T12:00:00+03:00",
  "state": "ready", "model": "gemma4:12b",
  "stats": {
    "deals_total": 11, "managers_total": 4, "deals_with_tasks": 5,
    "deals_with_budget": 3, "budget_missing": 8, "budget_unparsed": 0,  // budget_unparsed = unparsed + empty
    "amount_total_rub": 123.45, "budget_total_rub": 67.89,
    "ai_ok": 5, "ai_error": 0, "ai_pending": 6
  },
  "overview": "…", "key_risks": ["…"], "recommendations": ["…"],
  "managers": [{"user_id": "...", "user_name": "Иванов Иван",
    "deals_count": 3, "amount_total_rub": 100.0, "budget_total_rub": 50.0,
    "deals_with_tasks": 2, "deals_with_budget": 1, "deal_ids": ["..."]}],
  "deals": [{
    "deal_id": "...", "name": "...", "url": "https://.../_clients/_leads(p:item/...)",
    "status_code": "closed_success", "status_name": "Закрыта успешно",
    "amount_rub": 100.0, "owner_id": "...", "owner_name": "...",
    "closed_at": "2026-11-20T10:00:00+00:00", "created_at": "...",
    "budget": {"status": "ok|no_file|unparsed|empty", "status_label": "рассчитан|бюджет не приложен|бюджет не распознан|бюджет не заполнен",
               "amount_rub": 50.0, "source_file": "…xlsx", "source_sheet": "Лист1"},
    "contribution_status": "ok|no_data",
    "contributions": [{"user_id": "...", "user_name": "...", "tasks_count": 3, "percent": 75.0}],
    "tasks_total": 4, "tasks_closed": 3,
    "offers": [{"id","name","status_name","created_at"}],
    "contracts": [{"id","name","kind","kind_label","number","status_name","amount_rub","date"}],
    "addendums": [{"id","name","number","status_name","date"}],
    "ai": {"status": "ok|error|pending", "score": 72, "movement": "…",
           "summary": "…", "risks": ["…"], "next_step": "…", "error": null}
  }],
  "errors": [{"deal_id": null, "name": null, "error": "…"}]
}
```

## Элемент состояния в системном приложении ELMA (создаётся вручную)

Раздел «Системный раздел» (`system_repositories`), приложение
`closed_deals_report` (название «Отчёт по закрытым сделкам», тип «Стандартное»).
Поля (все — Строка):
`state`, `period_from`, `period_to`, `run_id`, `error`, `ai_status`.
Сервис создаёт/обновляет один элемент с `__externalId = closed_deals_report_state`
(сначала ищет по `filter.tf.__externalId`, `active:true`). Если приложение не
создано (404/ошибка) — сервис пишет warning в лог и продолжает работу:
функциональность виджета не зависит от элемента.

Состояния: `forming` («Формируется. Будет готово через 5–10 минут»),
`ready`, `error`.

## n8n workflow «ИИ-аналитика закрытых сделок»

Dev — `n8n_test`, id `CcrtADdnsuhL9W6n`; prod — `n8n_prod`, id `trEhOHZ2jiX1IhRW`
(узлы те же, HTTP-адреса — `analytics_service_prod:8013`, прод-credential'ы).


1. Webhook `POST /webhook/closed-reports-ai` (headerAuth — credential
   `Analytics Webhook Token`, заголовок `X-Analytics-Token`; в dev-credential = `COMMON_API_TOKEN`), responseMode onReceived. Без верного заголовка — `403 Authorization data is wrong!`.
2. `POST http://analytics_service_dev:9013/api/v1/closed-reports/runs/{run_id}/prepare`
   (credential `Analytics Service (Bearer)` dev) → `deals` (пакеты только по
   сделкам с завершёнными задачами).
3. Split out `deals` → Loop (batch 1) → Build prompt → Ollama `gemma4:12b`
   (`format=json`, `think=false`) → Parse JSON → Save summary
   (`POST .../deals/{deal_id}/summary`).
4. После цикла: Get summaries (`GET .../latest`? нет — `complete` собирает по
   БД; синтез строится по ответу prepare + сохранённым выжимкам). Для синтеза
   workflow запрашивает `GET /runs/{run_id}` — в report уже вливаются выжимки
   при `complete`, поэтому синтез строится из `deals` prepare + выжимок,
   возвращаемых prepare? Нет: проще — после цикла вызывается
   `GET /api/v1/closed-reports/runs/{run_id}/summaries` — НОВЫЙ эндпоинт:
   `{"deals":[{"deal_id","name","summary","status","error"}],"stats":{...}}`
   → Build synthesis prompt → Ollama → Parse synthesis → `POST .../complete`.
5. Ветка ошибок: `POST .../fail` (onError) + error workflow
   `analyzis_corr_errors` (settings.errorWorkflow).

## Виджет «Код» (вне репозитория)

Новая страница в разделе CRM. Виджет:
- Сверху: выбор периода (`period_from`, `period_to`, `input type=date`),
  кнопка «Сформировать» (вызывает `POST /refresh` через серверный скрипт),
  кнопка «Обновить» (перечитывает `GET /latest`).
- KPI: сделок, сумма сделок, бюджет (сумма распознанных), менеджеров,
  сделок с задачами, сделок без бюджета.
- Блок ИИ: `overview`, `key_risks`, `recommendations`.
- Таблица «Менеджер → сделки»: менеджер, сделок, сумма, бюджет, вклад
  (сделки с задачами), раскрытие: карточки сделок — сумма, бюджет (или
  «бюджет не приложен»), вклад сотрудников (имя, % , число задач; «нет данных»
  если задач нет), КП, договоры, доп. соглашения (списком со ссылками),
  ИИ-выжимка (score, movement, summary, risks, next_step или «ошибка анализа»).
- Пока `state=forming`: надпись «Формируется. Будет готово через 5–10 минут»,
  опрос `GET /latest` каждые 10 секунд (window.setTimeout), по готовности —
  отрисовка отчёта.
- Ошибка: `state=error` → текст ошибки и кнопка «Сформировать» снова.

Контекст виджета: `report_json`, `state`,
`period_from`, `period_to`, `loading`, `refresh_flag`, `error_text`,
`refresh_message`, `filter_manager`, `search_text` и т.п. — по аналогии.

## Ручные шаги в ELMA (вне API)

1. Создать приложение `closed_deals_report` в разделе «Системный раздел» с
   полями из раздела выше.
2. Создать страницу в разделе CRM (например, «Отчёт по закрытым сделкам») и
   добавить виджет «Код» по README виджета (вне репозитория).
3. Вставить шаблон, скрипты, задать свойства контекста и системные функции.

## Проверка

- Юнит-тесты: `budget_xlsx` (9), `contributions` (8), `closed_report`,
  API (`test_closed_api.py`), ELMA-клиент (бюджеты, закрытые сделки).
- Сквозная на dev: `POST /refresh` → n8n → `prepare` → LLM → `complete` →
  `GET /latest` = ready; отчёт по периоду с реальными сделками dev-ELMA
  (бюджеты — с прод-ELMA).
- `GET /latest` без прогонов → 404; `POST /refresh` без webhook → 503.
