# Контракт: еженедельная AI-аналитика CRM (analytics_service)

Статус: согласовано с заказчиком 2026-12-16.

## Цель

Раз в неделю (понедельник 04:00 Europe/Moscow) собирать по всем **открытым сделкам**
`_clients/_leads` аналитику: движение по сделке, риски, рейтинг, задачи, договоры/КП.
Сохранение в PostgreSQL с retention 180 дней. Дашборд в ELMA365 (виджет «Код»,
страница в разделе CRM) читает готовый отчёт через `Server.rpc` → `fetch`
к `http://192.168.0.5:<порт>`.

## Компоненты

| Компонент | Где | Порт |
|---|---|---|
| `analytics_service` (FastAPI) | `services/analytics_service/`, контейнер `analytics_service_dev` / `_prod` | dev 9013, prod 8013 |
| n8n workflow `analytics_crm_weekly` | n8n_test (dev) → потом n8n_prod | — |
| Виджет «Код» + страница ELMA | раздел CRM (`_clients`), вставляется вручную | — |

Сеть: `app_net_dev` (dev), `app_net_prod` (prod). БД: `postgres_dev:9001` / `postgres_dev:8001`
(в прод-сети `postgres_dev` — алиас прод-постгреса), база `ecm_ocr` / `ecm_ocr_prod`.

## Источники данных (ELMA Web API `/pub/v1`)

- Сделки: `POST /app/_clients/_leads/list`.
  **Охват — активные и отложенные сделки**: `filter.tf.status` = `["active","deferred"]`
  (перечисление `status`: `active` «Активна», `deferred` «Отложен»). НЕ фильтровать по `__status` id.
  **Удалённые записи исключаются**: в теле всех `list`-запросов передаётся `"active": true`
  (без него ELMA отдаёт элементы с заполненным `__deletedAt`; на 2026-12-16 это 18 удалённых
  сделок в статусах active/deferred). Дополнительно клиент отсеивает элементы с непустым
  `__deletedAt` (`_without_deleted`); поле `__deletedAt` запрашивается в `fields`.
  Внимание: в фильтре поле называется `__deletedAt` (не `__deleteAt`); неизвестное поле в `tf`
  молча игнорируется, а `eq: __deletedAt = null` тоже работает (`144` записи).
  **Исключение — ТП для физлиц**: не брать сделки, у которых в `__name` есть «Технологическое
  присоединение» (без учёта регистра) И контрагент (`_companies` → `_companies` список) —
  физлицо: у него нет `_legalName` и ИНН не 10-значный. ТП-сделки юрлиц (ООО/АО/СЗ и т.п.)
  остаются. Правило реализовать в домене отдельным методом `DealScope.is_in_scope`.
  Поля: `__id,__name,status,__status,_owner,_companies,dealAmount,priority,description,
  dealStartDate,_lastActivity,__createdAt,__updatedAt,__statusComment,_opportunity,__tasks`.
  Статусы (`settings/status`): 1 new «Новые», 8 information_collection «Сбор информации»,
  9 proposal_preparation «Работа с КП», 11 negotiation «Коммерческие переговоры»,
  12 internal_contract_review «Договорная работа», 6 success, 7 rejected.
  Актуальный охват на 2026-12-16: несколько сотен сделок active/deferred, часть из них удалённые (`__deletedAt`) →
  после исключения удалённых и ТП-физлиц остаётся часть сделок (active, deferred и ТП-юрлиц).
  Удалённые записи исключаются и в остальных справочниках (`active: true`): компаний — почти все,
  по договорам и КП исключается меньшинство, задач и пользователей — без изменений.
- Задачи CRM: `POST /tasks/list`, `closed:true`, `filter.tf.templateNsAndCode` ∈
  `_clients._leads:_call` (Звонок), `_clients._leads:_letter` (Письмо),
  `_clients._leads:_meeting` (Встреча), `_clients._leads:_webinar` (Вебинар),
  `_clients._leads:_crm_task_quest` (Вопрос). **Не** `system:task`.
  - окно: `window_start <= __updatedAt < window_end` (отчётная неделя:
    `week_start 00:00 МСК` — `week_start + 7 дней 00:00 МСК`);
  - плюс все открытые: `closed:false`, `state:"in_progress"`.
  Привязка к сделке: `task.__item.id` (code `_leads`, namespace `_clients`).
- Договоры/КП: приложения `contract_management/outgoing_contract`,
  `contract_management/incoming_contract`, `contract_management/commercial_offer`;
  связь со сделкой — поле `deal` (массив UUID). Остальные договорные приложения (`contractmanagement/*`) не используются.
  Поля запроса: `contractAmount` есть только у `outgoing_contract` (у `incoming_contract`
  и `commercial_offer` его/поля `project` нет — ELMA на отсутствующее поле молча возвращает `total: 0`).
- Пользователи: `POST /user/list` (`__id,__name,email`); компании:
  `POST /app/_clients/_companies/list` (`__id,__name,_inn,_legalName,subjectLegalForm,fullNameIndividualEntity,shortName`).

Полная выборка: `size` до 10000, пагинация `from`. Все запросы — POST JSON,
заголовок `Authorization: Bearer $ELMA_TOKEN`. Таймаут 30 с, 2–3 ретрая.

## Модель данных (миграция `services/init_db/10_analytics_crm.sql`)

```sql
analytics_runs (
  run_id UUID PRIMARY KEY,
  week_start DATE NOT NULL,
  window_start TIMESTAMPTZ NOT NULL,
  window_end TIMESTAMPTZ NOT NULL,
  status VARCHAR(16) NOT NULL, -- prepared|in_progress|completed|failed
  model VARCHAR(128),
  deals_count INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ
)
analytics_deals (
  run_id UUID NOT NULL REFERENCES analytics_runs(run_id) ON DELETE CASCADE,
  deal_id VARCHAR(64) NOT NULL,
  name TEXT,
  status_code VARCHAR(64),
  amount_cents BIGINT,
  owner_id VARCHAR(64),
  owner_name TEXT,
  snapshot JSONB NOT NULL,          -- пакет фактов по сделке
  summary JSONB,                    -- ответ LLM: score/risk_level/movement/summary/risks/next_step
  summary_status VARCHAR(16),       -- pending|ok|error
  summary_error TEXT,
  summary_model VARCHAR(128),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, deal_id)
)
analytics_reports (
  report_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  week_start DATE NOT NULL UNIQUE,
  run_id UUID REFERENCES analytics_runs(run_id),
  report JSONB NOT NULL,
  model VARCHAR(128),
  deals_count INTEGER NOT NULL DEFAULT 0,
  generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
```

Индексы: `analytics_reports(week_start DESC)`, `analytics_runs(week_start, created_at DESC)`,
`analytics_deals(run_id)`. Retention: удалять записи старше 180 дней
(`created_at < now() - interval '180 days'`) для `analytics_reports` и `analytics_runs`.

## API analytics_service

Авторизация: `Authorization: Bearer <ANALYTICS_API_TOKEN>` или `Authorization: Bearer <COMMON_API_TOKEN>` (кроме `GET /`). Оба статических токена сравниваются через `secrets.compare_digest`; в dev-контуре `ANALYTICS_API_TOKEN` равен `COMMON_API_TOKEN`, поэтому для ELMA и n8n достаточно единого `COMMON_API_TOKEN`. Пустой настроенный токен не пропускает ничего.

Без заголовка `Authorization` или с неверным токеном — `401 {"detail":"Invalid or missing token"}`.
Ошибки: JSON `{"detail": "..."}` с 400/401/404/409/500.

### `GET /` — health
`{"status":"ok","service":"Analytics Service"}`

### `POST /api/v1/analytics/runs` — подготовить прогон
Тело: `{"week_start": "YYYY-MM-DD"}` (необязательно; по умолчанию — понедельник **предыдущей**
недели по Europe/Moscow: отчёт понедельника покрывает завершившуюся неделю). Идемпотентность: если на этот `week_start` уже есть run в статусе
`prepared`/`in_progress` и моложе 6 часов — 409 `{"detail":"run already in progress"}`.

Действия: создать run (`window_start = week_start 00:00 Europe/Moscow`,
`window_end = week_start + 7 дней 00:00 MSK`), выгрузить ELMA, сохранить snapshot в `analytics_deals`,
статус `prepared`. Ответ:
```json
{
  "run_id": "uuid",
  "week_start": "2026-12-14",
  "window_start": "2026-12-14T00:00:00+03:00",
  "window_end": "2026-12-21T00:00:00+03:00",
  "deals_count": 165,
  "deals": [
    {
      "deal_id": "...",
      "name": "...",
      "url": "...",
      "status_code": "negotiation",
      "status_name": "Коммерческие переговоры",
      "amount_rub": 4000000.0,
      "owner_id": "...",
      "owner_name": "...",
      "priority": "high",
      "companies": ["ООО ..."],
      "description": "...",
      "created_at": "...", "updated_at": "...", "last_activity_at": "...",
      "data_quality": ["status enum=closed_failure при открытом __status"],
      "tasks_window": [{"id","name","template","state","due_date","overdue","performer_name","updated_at","description"}],
      "tasks_open": [...],
      "contracts": [{"id","name","kind":"outgoing_contract|incoming_contract","status_name","amount_rub","number","date"}],
      "offers": [{"id","name","status_name","created_at"}],
      "facts": {"open_tasks": 3, "overdue_tasks": 2, "tasks_in_window": 1, "has_contract": true, "has_offer": true}
    }
  ]
}
```
`amount_rub` — из `MONEY` (`cents` → рубли, `cents/100`). `overdue` — `due_date < now` и
state `in_progress`. Описания задач обрезать до 600 символов, задачи в пакете — до 15
(окно) / 15 (открытые).

### `POST /api/v1/analytics/runs/{run_id}/deals/{deal_id}/summary`
Тело: `{"summary": {...}, "model": "...", "error": null}` — сохранить ответ LLM по сделке
(`summary_status = "ok"`), либо `{"error": "текст", "model": "..."}` (`summary_status = "error"`).
При 404 — сделки нет в run. Ответ `{"status":"ok"}`.

### `GET /api/v1/analytics/runs/{run_id}/summaries`
Ответ: `{"run_id","week_start","window_start","window_end","stats":{...}, "deals":[
  {"deal_id","name","status_code","status_name","amount_rub","owner_id","owner_name",
   "summary_status","summary","summary_error"}
]}` где `stats` — детерминированная агрегация (см. `report.stats`).

### `POST /api/v1/analytics/runs/{run_id}/complete`
Тело: `{"synthesis": {...}, "model": "...", "errors": [...]}`.
`synthesis`: `{"overview": "текст", "key_risks": ["..."], "recommendations": ["..."]}`.
Сервис собирает итоговый report (см. ниже), пишет/обновляет `analytics_reports`
по `week_start` (upsert), ставит run `completed`, чистит retention. Список `errors`
формируется сервисом из БД (все сделки run с `summary_status='error'`, плюс pending
считается error «анализ не завершён»); тело `errors` опционально. Сделки с ошибкой
включаются в `deals` с `score:null`, пустыми полями и `summary_status:'error'`.
Ответ: `{"report_id":"...","week_start":"2026-12-14","status":"completed"}`.

### `POST /api/v1/analytics/runs/{run_id}/fail`
Тело: `{"error": "..."}` — статус `failed` (для ветки ошибок n8n).

### `GET /api/v1/analytics/weeks`
`{"weeks":[{"week_start":"2026-12-14","generated_at":"...","status":"completed","model":"...","deals_count":165}]}`
(новые первыми).

### `GET /api/v1/analytics/latest`
Последний отчёт (по `generated_at DESC`). 404, если отчётов нет.

### `GET /api/v1/analytics/reports/{week_start}`
Отчёт по неделе. 404, если нет.

### `POST /api/v1/analytics/refresh`
Ручной запуск: сервис вызывает n8n webhook (`ANALYTICS_N8N_WEBHOOK_URL`, метод POST,
заголовок `X-Analytics-Token: <ANALYTICS_API_TOKEN>`) и возвращает `{"status":"triggered"}`
(или 409, если активный run есть). Если webhook не настроен — 503.

> Вебхук n8n `analytics-crm-weekly` защищён `headerAuth` с заголовком `X-Analytics-Token` (credential «Analytics Webhook Token»). В dev-контуре в credential записан `COMMON_API_TOKEN`; в prod — собственный `ANALYTICS_API_TOKEN` (`d364…`). Без верного заголовка n8n отвечает `403 Authorization data is wrong!`.

## Формат отчёта (report JSON)

```json
{
  "week_start": "2026-12-14",
  "week_end": "2026-12-20",
  "window_start": "...", "window_end": "...",
  "generated_at": "...",
  "model": "...",
  "status": "completed",
  "stats": {
    "deals_total": 12, "analyzed_deals": 12, "failed_deals": 0,
    "deals_with_tasks": 5, "open_tasks": 12, "overdue_tasks": 6, "tasks_in_window": 1,
    "contracts_linked": 9, "offers_linked": 3, "amount_total_rub": 123456.0,
    "by_status": [{"code":"active","name":"Активна","count":4},{"code":"deferred","name":"Отложен","count":8}],
    "by_manager": [{"owner_id":"...","owner_name":"...","deals":12,"amount_rub":100.0,"high_risk":1}],
    "by_risk_level": {"high": 5, "medium": 20, "low": 140}
  },
  "overview": "итоговый текст менеджменту",
  "key_risks": ["..."],
  "recommendations": ["..."],
  "deals": [
    {
      "deal_id": "...", "name": "...", "url": "...",
      "status_code": "...", "status_name": "...",
      "amount_rub": 4000000.0, "owner_id": "...", "owner_name": "...",
      "priority": "high", "companies": ["..."],
      "score": 72, "risk_level": "medium",
      "movement": "Была встреча ..., готовим проект договора",
      "summary": "...", "risks": ["..."], "next_step": "...",
      "tasks": {"open": 3, "in_window": 1, "overdue": 2, "items": [
        {"id":"...","name":"...","template":"Звонок","state":"in_progress","due_date":"...","overdue":true,"performer_name":"..."}
      ]},
      "contracts": [...], "offers": [...],
      "facts": {...},
      "summary_status": "ok", "error": null
    }
  ],
  "errors": [{"deal_id":"...","name":"...","error":"..."}]
}
```
`deals` отсортированы: сначала `risk_level=high`, затем score по убыванию. В `deals[].tasks.items`
не более 20 задач (открытые + окно). Если по сделке LLM упал — она остаётся в отчёте с
`summary_status:"error"`, пустыми `movement/summary`, `score: null`, и попадает в `errors`.

## Ожидаемый формат ответа LLM по сделке (summary)

```json
{
  "score": 72,
  "risk_level": "low|medium|high",
  "movement": "1-3 предложения: что было, что сейчас, что дальше",
  "summary": "краткое описание состояния сделки",
  "risks": ["список конкретных рисков"],
  "next_step": "следующий шаг"
}
```
`score`: 0-100, где выше — лучше (сделка движется, задачи в срок, есть прогресс).
`risk_level`: `high` — сделка застряла/просрочена/нет движения; `medium` — есть замечания; `low` — всё в порядке.

## n8n workflow (dev и prod — реализовано)

- Два экземпляра workflow «Аналитика сделок CRM (недельная)»: dev `Cl6pZZ4beRGh2HHd` (n8n_test), prod `vJYhoX0bTTu67LIT` (n8n_prod). Оба опубликованы.
- Trigger 1: `Schedule Trigger`, cron `0 4 * * 1` (понедельник 04:00), timezone workflow `Europe/Moscow`.
- Trigger 2: `Webhook` POST путь `analytics-crm-weekly`, **Header Auth `X-Analytics-Token`** (credential
  «Analytics Webhook Token»: в dev — `COMMON_API_TOKEN`, в prod — собственный `ANALYTICS_API_TOKEN`; его же передаёт сервис в `/refresh`).
- Trigger 3: `Manual Trigger` для ручного запуска в редакторе.
- `Create Run` → HTTP POST `http://analytics_service_{dev:9013|prod:8013}/api/v1/analytics/runs`.
- `Split Out Deals` (`deals`) → `Loop Over Deals` (batchSize 1) → `Build Deal Prompt` → `Summarize Deal`
  → `Parse Deal Summary` → `Save Summary`.
- `Get Summaries` → `Build Synthesis Prompt` → `Synthesize Report` → `Parse Synthesis` → `Complete Run`.
- LLM: **локальная Ollama `gemma4:12b`** (родная нода `@n8n/n8n-nodes-langchain.ollama`, `simplify:false`,
  `think:false`, `format:'json'`, num_ctx 16384/40960, num_predict 1200/1500). На время тестов использовался
  RouterAI (credential «RouterAI OpenAI-compatible») — остался в истории версий dev, prod его не использует.
  `reasoning:{enabled:false}` у RouterAI обязателен: иначе модель тратит max_tokens на рассуждения и возвращает пустой content.
- Парсеры читают `message.content`/`content`, проверяют `done_reason === 'length'`, снимают markdown-фенсы.
- Error workflow `analyzis_corr_errors` назначен обоим workflow.
- Dev-прогоны: RouterAI 12/12 за ~6 мин; Ollama 12b 12/12 за ~10 мин. Prod: Ollama 12b 12/12 за ~4 мин.

`run_id` и `week_start` берутся из первого узла и передаются через `$('...')`.

## Виджет ELMA (страница CRM)

- Страница в разделе CRM (`_clients`), на ней виджет «Код».
- В контекст виджета добавить переменные: `report_json` (строка), `weeks_json` (строка),
  `selected_week` (строка), `loading` (bool), `refresh_flag` (число/дата), `error_text` (строка),
  `refresh_message` (строка), `filter_manager` (строка), `filter_status` (строка).
- Серверный скрипт: `loadAnalytics()` — fetch `GET {BASE}/api/v1/analytics/latest` или
  `/reports/{selected_week}`, `Authorization: Bearer <token>`, запись в `Context.data.report_json`;
  `loadWeeks()` — `GET /api/v1/analytics/weeks`; `refreshAnalytics()` — `POST /api/v1/analytics/refresh`.
- Клиентский скрипт: `onInit()` — `await Server.rpc.loadWeeks(); await Server.rpc.loadAnalytics();`
  затем `Context.data.refresh_flag = Date.now()`; `renderDashboard()` — возвращает HTML-строку
  дашборда из `report_json`; `setWeek(week)`, `setManager(id)`, `setStatus(code)`, `refresh()`,
  `reload()` — меняют `Context.data`/`selected_week` и вызывают RPC/перерисовку.
- HTML: контейнер + `<%= Scripts.renderDashboard() %>`, стили в `<style>`.
  Дашборд: шапка (неделя, дата генерации, модель, кнопка «Обновить»/выбор недели),
  KPI-карточки, блок «Обзор», «Ключевые риски», «Рекомендации», фильтры (менеджер/статус/поиск),
  таблица/карточки сделок с раскрытием (движение, задачи, риски, следующий шаг, договоры/КП).
- Адрес сервиса: `http://192.168.0.5:9013` (dev), `http://192.168.0.5:8013` (prod).
  Токен — в серверном скрипте (решение заказчика; отметить риск). Файлы виджета в репозиторий не входят: в них попадает токен контура. Для виджета подставляется `COMMON_API_TOKEN` (он же `ANALYTICS_API_TOKEN`), а в контуре с отдельной схемой — собственный `ANALYTICS_API_TOKEN`.

## Переменные окружения analytics_service

```
APP_HOST=0.0.0.0
APP_PORT=9013
LOG_LEVEL=INFO
POSTGRES_USER/POSTGRES_PASSWORD/POSTGRES_DB/POSTGRES_HOST=postgres_dev/POSTGRES_PORT=9001
ELMA_BASE_URL/ELMA_TOKEN
ELMA_REQUEST_TIMEOUT_SEC=30
ELMA_MAX_RETRIES=3
ANALYTICS_API_TOKEN=<случайный hex 32+; в dev = COMMON_API_TOKEN>
COMMON_API_TOKEN=<бессрочный Bearer для ELMA и n8n; значение из окружения>
ANALYTICS_RETENTION_DAYS=180
ANALYTICS_N8N_WEBHOOK_URL=http://n8n_dev:9000/webhook/analytics-crm-weekly
```

## Вне объёма v1

- Письма, лента, файлы, лиды (`_opportunities`), системные задачи `system:task`.
- Создание страниц/виджетов через Web API (вручную в конструкторе ELMA).
- Публикация в prod — после проверки на dev.
