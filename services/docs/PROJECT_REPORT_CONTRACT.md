# Контракт: отчёт по проектам (analytics_service)

Статус: согласовано с заказчиком 2026-12-17 (dev-контур). Две отдельные
страницы ELMA: «Отчёт по проектам ТП (физлица)» и «Отчёт по проектам»
(остальные), раздел «Проекты» (`_project_management`).

## Цель

Ежедневно в 06:00 Europe/Moscow собирать из ELMA365 данные по проектам
(`_project_management/_project`), их планам, задачам, процессам ТП и документам,
строить детерминированный отчёт и ИИ-аналитику (этап проекта, риски,
рекомендации, сравнение с похожими проектами). Две страницы-виджета в ELMA
читают отчёт через API `analytics_service`. Периода нет — анализируются все
проекты охвата; фильтры (менеджер, вид деятельности, статус, поиск) — только в
виджете.

## Согласованные решения

| Тема | Решение |
|---|---|
| Охват | `_project_management/_project`, `active:true`; исключить `__status` = 6 «Ведение сделки» и 7 «Закрыто (неуспех)». В отчёт: статусы 1 «Черновик», 2 «Текущий», 3 «Завершён» (на 2026-12-17 — 319: 53/225/17) |
| Категория «ТП-физлица» | контрагент — физлицо (`_clients/_companies.subjectLegalForm == true`) И вид деятельности проекта (`companyActivities`) «Технологическое присоединение». На 2026-12-17 — 126 проектов (53 Черновик, 70 Текущий, 3 Завершён). Остальные — категория `other` (193: 24/155/14) |
| Завершённые | статус 3 — вкладка «Завершённые», без ИИ (карточка: этап/стадия, план, задачи, документы) |
| ИИ-анализ | по всем активным (статусы 1 и 2) обеих категорий: порядка трёхсот проектов (ТП и остальные). Ollama `gemma4:12b`, последовательно, ошибка проекта не блокирует отчёт |
| Текущий этап | формулирует ИИ по пакету фактов (стадия проекта, активные элементы плана, текущий шаг процесса, история, сроки) |
| Длительность этапа | детерминированно: для `tc` — дни с начала бизнес-этапа процесса (`stage_since`), медиана по названию этапа; для `other` — дни с последнего шага процесса / начала активного элемента плана, медиана по виду деятельности. Пометка «Долго на этапе» при `days > 2 * median` и выборке `>= 3` |
| Сравнительная аналитика | группировка по `companyActivities` («Вид деятельности»): отсутствующие относительно типичного набора этапы/документы; передаётся ИИ для рекомендаций |
| Документы | Группировка по проекту, **не по сделке**: поле `project` документа / массивы `genericDocuments`, `incomingContracts`, `outgoingContracts` карточки проекта, а затем связи документа с документом, уже привязанным к проекту (договор → доп. соглашение/приложение; письмо → связанное письмо/приложение). Сделка проекта для отнесения документов не используется (у одной сделки может быть много проектов). Бюджет — `projectBudget`. В карточке — списком со ссылками; в ИИ-пакет — тексты только из векторного хранилища (если документа там нет — опустить) |
| Задачи | только проектные `_project_management/_project_task` (статусы, сроки, факт, ответственные). Задачи сделки не берутся |
| Процессы ТП | цепочка `technological_connection_1.technologicalConnectionApplication/technologicalConnect` (заявка) → `_project_management._project/tech_connect_process` (процесс ТП), а также дочерний `technological_connection_1.technologicalConnectionApplication/approvalDocument` (согласование документа). Берём активные (`wait`/`exec`) экземпляры; если активных несколько — последний запущенный (`__createdAt` max). Отменённые игнорируются. Проекты без процесса — пометка «Процесс ТП не найден». Для категории `tc` — бизнес-этапы и задачи (см. «Процесс ТП в отчёте (`tc`)») |
| План | `_project_plan` (текущий/архив/черновики) + `_project_plan_element` (элементы: сроки, прогресс, ответственные). Нет плана — ИИ получает «План проекта не заполнен» |
| Расписание | n8n workflow (dev `n8n_test`): ежедневно 06:00 Europe/Moscow `POST /refresh`; ручной refresh — кнопкой виджета. Семантика как у закрытого отчёта: `forming → ready/error` |
| Сервис | расширяем `analytics_service` (порт dev 9013), новые таблицы и префикс `/api/v1/project-reports` |
| Dev-выборка | `refresh` принимает `limit` (число проектов НА категорию, 0/пусто = все) — для тестов малые выборки без загрузки всех проектов |
| Виджеты | два виджета в ECM (вне репозитория): для остальных проектов и для ТП-физлиц; обе страницы в разделе «Проекты» |

## Источники данных (ELMA Web API `/pub/v1`)

- Проекты: `POST /app/_project_management/_project/list`, `active:true`, поля:
  `__id,__name,__status,_current_stage,_project_manager,companyActivities,
  counterparty,_project_template,deal,_start_date,_end_date,completionPercentage,
  shortProjectName,__createdAt,__updatedAt,__deletedAt,_current_plan,
  _archived_plans,_drafts,genericDocuments,incomingContracts,outgoingContracts,
  projectBudget,technologicalConnectionApplication,projectName1c`.
  Статусы `__status.status`: 1 Черновик, 2 Текущий, 3 Завершен, 6 Ведение
  сделки, 7 Закрыто (неуспех). Стадии `_current_stage`: «Черновик», «В работе»,
  «Архив», «Ведение сделки» (справочник `_project_stage`).
- Планы: `POST /app/_project_management/_project_plan/list`, `active:true`,
  поля `__id,__name,__status,_project,project,__createdAt,__updatedAt`.
  Связь с проектом — `_project` или `project` (массивы id).
- Элементы плана: `POST /app/_project_management/_project_plan_element/list`,
  `active:true`, поля `__id,__name,_element_type,_progress,_start_date,_end_date,
  _start_date_estimated,_end_date_estimated,_project_plan,_project_task,
  _responsible,_parent,_duration,_constraint_type,_unscheduled,__createdAt,
  __updatedAt`. Внимание: поля `_start_date_fact`/`_end_date_fact` у элементов
  не существуют — их запрос в `fields` обнуляет выборку (проверено).
- Проектные задачи: `POST /app/_project_management/_project_task/list`,
  `active:true`, поля `__id,__name,__status,_project,_project_ref,_start_date,
  _end_date,_start_date_fact,_end_date_fact,_progress,_responsible,_parent_task,
  _subtasks,_type,__createdAt,__updatedAt`. Статусы `__status.status`: 1 Черновик,
  2 В работе, 3 Выполнена, 4 Отменена, 5 В архиве, 6 Контроль.
- Контрагенты: `POST /app/_clients/_companies/list`, `active:true`, поля
  `__id,__name,subjectLegalForm,_legalName,_inn` (физлицо: `subjectLegalForm=true`).
- Виды деятельности: `POST /app/_system_catalogs/company_activities/list`.
- Пользователи: `POST /user/list` (`__id,__name,email`).
- Процессы ТП: `POST /bpm/instance/bytemplate/{ns}/{code}/list` для
  `technological_connection_1.technologicalConnectionApplication/technologicalConnect`
  (заявка), `_project_management._project/tech_connect_process` (процесс ТП) и
  дочернего `technological_connection_1.technologicalConnectionApplication/approvalDocument`
  (согласование документа; грузится только для категории `tc`). Поля экземпляра:
  `__id,__name,__state,__createdAt,__updatedAt,__tasks,__branches,__flowHistory`,
  `project` (заявка, дочерний) / `_project` (процесс ТП), `__parent`.
  `__state`: `wait`, `exec`, `done`, `cancel`. **`__tasks` — словарь**
  `{"<task_id>": {...}}` (а не массив); поддерживается и массив. Задача:
  `__id,__name,state,dueDate,performers,path,__createdAt,__updatedAt`. Шаг
  задачи — `__flowHistory.flow` с тем же `path` (короткое имя шага = короткое
  имя задачи; на тесте и проде 0 несопоставленных). `current_step` — последний
  шаг `__flowHistory.flow` с непустым `name` И `createdAt`: безымянные
  служебные шаги (`gateway` и т.п.) и шаги без даты его не затирают.
  `__parent` — объект `{"id","path","branch"}` (у дочернего `id` = id
  экземпляра заявки). Открытые задачи — `__tasks` со `state` не
  `closed`/`cancel`.

  **Важно (проверено на живом ELMA 2026-12-17):** для экземпляров процесса
  нельзя передавать `fields` в теле запроса — поля `__flowHistory` и
  `project`/`_project` при указании в `fields` дают `total: 0` (ELMA молча
  не находит выборку). Список экземпляров запрашивается целиком без `fields`.
- Документы: `contract_management/generic_document` (поля `__id,__name,shortTitle,
  project,deal,incomingContract,outgoingContract,incomingCorrespondence,
  outgoingCorrespondence,__file,__status,__createdAt,__deletedAt,url`), договоры
  `outgoing_contract`/`incoming_contract` (`project,deal,genericDocuments,
  additionalAgreements,__status,contractAmount,contractNumber,contractDate,
  counterparty,__name,url`), КП `commercial_offer` (`deal,subject,url`), доп.
  соглашения `additional_agreements` (`project,incomingContract,outgoingContract,
  genericDocument,url`), письма `chancellery/incoming|outgoing_correspondence`
  (`project,deal,relatedDocumentsTable,url`; у входящих дополнительно
  `outgoingCorrespondence`, у исходящих — `incomingCorrespondence,genericDocument`:
  лишнее поле для другого приложения обнуляет выборку ELMA), бюджет
  `projectBudget` (id файлов xlsx). Все письма грузятся без фильтра по сделке.
- Векторное хранилище: таблица `document_vector_store` (document_id, content,
  metadata) и `document_index_journal` (document_id, doc_kind, status). Текст
  документа для ИИ берём только если `document_id` есть в `document_vector_store`
  (status `indexed` в журнале). Generic-документы (`generic_document`) и xlsx
  индексируются автоматически доработкой sync/ocr: sync_service ставит задачи
  `fill_rag_generic_document`, ocr_service извлекает текст xlsx (openpyxl) в
  `/api/v1/convert`. См. `services/docs/SYNC_CONTRACT.md` §1.1.
- Все `list`-запросы: `active:true`, пагинация `from`/`size` (до 10000).

## Модель данных (миграция `services/init_db/12_project_reports.sql`)

```sql
analytics_project_runs (
  run_id UUID PRIMARY KEY,
  category VARCHAR(16) NOT NULL,           -- tc | other | all
  limit_per_category INTEGER NOT NULL DEFAULT 0,  -- 0 = без ограничения
  state VARCHAR(16) NOT NULL,              -- forming | ready | error
  report JSONB,
  model VARCHAR(128),
  error TEXT,
  ai_status VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
  ai_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ
)
analytics_project_items (
  run_id UUID NOT NULL REFERENCES analytics_project_runs(run_id) ON DELETE CASCADE,
  project_id VARCHAR(64) NOT NULL,
  category VARCHAR(16) NOT NULL,           -- tc | other
  name TEXT,
  package JSONB NOT NULL,                  -- пакет фактов для LLM
  summary JSONB,                           -- ответ LLM
  summary_status VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
  summary_error TEXT,
  summary_model VARCHAR(128),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, project_id)
)
```
Индексы: `analytics_project_runs(category, created_at DESC)`,
`analytics_project_items(run_id, category)`. Retention: удалять прогоны старше
180 дней.

## API (Bearer `ANALYTICS_API_TOKEN` или `COMMON_API_TOKEN`)

Префикс `/api/v1/project-reports`.

Авторизация: `Authorization: Bearer <ANALYTICS_API_TOKEN>` или `Authorization: Bearer <COMMON_API_TOKEN>`; в dev-контуре оба совпадают, поэтому для серверного скрипта виджета и n8n используется единый `COMMON_API_TOKEN`. Без заголовка или с неверным токеном — `401 {"detail":"Invalid or missing token"}`.

### `POST /refresh` — запустить формирование
Тело (всё необязательно): `{"category": "tc"|"other"|"all", "limit": 5}`
- `category` по умолчанию `all` (обе страницы обновляются одним прогоном).
- `limit` — максимум проектов **на категорию** (0/пусто = все). Для dev-тестов.
- Активный прогон (`forming`) переводится в `error` («заменён новым формированием»),
  создаётся новый, вызывается n8n webhook (`PROJECT_REPORTS_N8N_WEBHOOK_URL`,
  тело `{"run_id": "<uuid>"}`, заголовок `X-Analytics-Token` = токен credential «Analytics Webhook Token»: в dev — `COMMON_API_TOKEN`, в prod — `ANALYTICS_API_TOKEN`).
- Ответ `200 {"run_id","state":"forming","category","limit_per_category"}`.
- 503, если `PROJECT_REPORTS_N8N_WEBHOOK_URL` не задан.

### `GET /latest?category=tc|other` — последний готовый/формирующийся прогон
Без `category` — `all` (полный отчёт с обеими категориями). С `category` —
отчёт только этой категории (та же структура, `categories` содержит одну
категорию). Ответ `200`:
```json
{"run_id":"...","state":"forming|ready|error","ai_status":"...",
 "category":"all","limit_per_category":0,"generated_at":null,
 "error":null,"ai_error":null,"model":null,
 "report": {...} | null}
```
`404 {"detail":"report not found"}`, если прогонов нет.

### `GET /runs/{run_id}` — то же по id.

### `POST /runs/{run_id}/prepare` — внутренний (n8n)
Собирает детерминированный отчёт по всем проектам охвата (с учётом `limit`):
проекты, план, задачи, процессы, документы, длительности/медианы, сравнение,
векторные тексты; сохраняет `report` в `analytics_project_runs` (state остаётся
`forming`) и пакеты в `analytics_project_items` для активных проектов
(статусы 1/2, `summary_status='pending'`). Завершённые (статус 3) — в `completed`
без пакета.
Ответ:
```json
{"run_id":"...","projects_count":5,"completed_count":1,
 "projects":[{"project_id":"...","name":"...","category":"tc","package":{...}}]}
```

### `POST /runs/{run_id}/projects/{project_id}/summary` — внутренний (n8n)
Тело `{"summary": {...}|null,"model":"...","error":"..."}`. `200 {"status":"ok"}`;
404 если проекта нет в прогоне; 409 если прогон не `forming`.

### `GET /runs/{run_id}/summaries` — внутренний (n8n)
`{"run_id","categories":{"tc":{"projects":[{"project_id","name","status","summary","error"}],"stats":{...}},"other":{...}}}`.

### `POST /runs/{run_id}/complete` — внутренний (n8n)
Тело: `{"synthesis":{"tc":{"overview","key_risks","recommendations"},
"other":{...}},"model":"...","errors":[...]}`. Вливает выжимки в отчёт,
ставит `state=ready`, `ai_status=ok` (или `error`, если все выжимки упали).
Ответ `200 {"status":"ready","run_id":"..."}`; 409 если не `forming`.

### `POST /runs/{run_id}/fail` — внутренний (n8n)
Тело `{"error":"..."}`. Ставит `state=error`, `error`. `200 {"status":"error"}`.

Ошибки: JSON `{"detail":"..."}` с 400/401/404/409/500/503.

## Report JSON

```json
{
  "report_type": "project_reports",
  "generated_at": "2026-12-18T06:20:00+03:00",
  "state": "ready",
  "model": "gemma4:12b",
  "categories": {
    "tc": {
      "title": "Проекты технологического присоединения (физлица)",
      "stats": {
        "projects_total": 18, "active": 12, "draft": 5, "current": 7,
        "completed": 2, "without_plan": 6, "with_process": 4,
        "without_process": 8, "stuck_processes": 1, "long_stage": 2,
        "overdue_tasks": 12, "docs_total": 210, "ai_ok": 120,
        "ai_error": 0, "ai_pending": 3
      },
      "overview": "…", "key_risks": ["…"], "recommendations": ["…"],
      "long_stage": [{"project_id":"...","name":"...","stage":"Подготовка к реализации","days":120,"median_days":30}],
      "managers": [{"manager_id":"...","manager_name":"...","projects_total":10,
                    "active":9,"completed":1,"long_stage":2,"overdue_tasks":3,
                    "project_ids":["..."]}],
      "projects": [{
        "project_id":"...","name":"...","url":"https://.../_project_management/_project(p:item/...)",
        "category":"tc","status_code":2,"status_name":"Текущий",
        "stage_name":"Черновик","activity":["Технологическое присоединение"],
        "manager_id":"...","manager_name":"...",
        "counterparty_name":"...","is_individual":true,
        "created_at":"...","start_date":"...","end_date":"...","updated_at":"...",
        "plan_present":false,"plan_status":null,
        "plan_elements":{"total":0,"done":0,"in_progress":0,"overdue":0,"items":[]},
        "tasks":{"total":3,"in_progress":1,"done":2,"cancelled":0,"archived":0,
                 "control":0,"overdue":1,"items":[{"id","name","status_name",
                 "responsible","start_date","end_date","end_date_fact","progress"}]},
        "process":{"present":true,"kind":"tech_connect_process","process_found":true,
                   "instance_id":"...","state":"exec",
                   "current_step":"Заполнить ведомость работ",
                   "current_step_since":"2026-08-17T05:41:55Z",
                   "open_tasks":[{"name":"...","state":"in_progress","due_date":"..."}],
                   "history_tail":[{"type":"user","name":"...","created_at":"..."}],
                   "chain":[{"kind":"technologicalConnect","instance_id":"...","state":"done"}],
                   "stage":"Подготовка к реализации",
                   "stage_since":"2026-08-05T12:51:38Z","stage_days":134,
                   "current_tasks":[{"name":"Заполнить ведомость работ",
                     "assignee":"Пономарев Виталий Викторович",
                     "due_date":"2026-08-19T15:00:00+00:00","state":"in_progress",
                     "overdue":true,"created_at":"2026-08-17T05:41:55+00:00",
                     "source":"process","stage":"Подготовка к реализации"}],
                   "tasks_feed":[{...}],
                   "children":[{"name":"Согласование документа","instance_id":"...",
                     "state":"exec","open_tasks":[{...}]}],
                   "stuck":false,"error":null,"risks":[],"note":null}
                   | {"present":false,"kind":null,"process_found":false,
                      "instance_id":null,"state":null,"current_step":null,
                      "current_step_since":null,"open_tasks":[],"history_tail":[],
                      "chain":[],"stage":null,"stage_since":null,"stage_days":null,
                      "current_tasks":[],"tasks_feed":[],"children":[],
                      "stuck":false,"error":null,
                      "risks":["Процесс ТП не найден"],"note":"Процесс ТП не найден"},
        "stage_duration":{"days":120,"median_days":30,"sample_size":12,
                          "long":true,"basis":"process|plan|project_stage","label":"…"},
        "documents":{"total":12,"generic":[...],"incoming_contracts":[...],
                     "outgoing_contracts":[...],"offers":[...],"addendums":[...],
                     "letters":[...],"budget":[{"id","name"}]},
        "vector_docs":{"count":2,"docs":[{"document_id":"...","name":"...",
                        "doc_kind":"outgoing_contract","text":"…фрагмент до 2000 символов…"}]},
        "similar":{"group":"Технологическое присоединение","group_size":126,
                   "missing_docs":["Смета"],"missing_stages":["..."]},
        "ai":{"status":"ok|error|pending","stage":"…","stage_assessment":"…",
              "summary":"…","risks":["…"],"recommendations":["…"],"error":null}
      }],
      "completed": [{
        "project_id":"...","name":"...","url":"...","category":"tc",
        "status_code":3,"status_name":"Завершен","stage_name":"Архив",
        "activity":["..."],"manager_id":"...","manager_name":"...",
        "counterparty_name":"...","created_at":"...","start_date":"...","end_date":"...",
        "plan_present":false,"plan_elements":{...},"tasks":{...},"documents":{...}
      }]
    },
    "other": { "title": "Проекты (остальные)", "stats": {...}, ... }
  },
  "errors": [{"project_id":null,"name":null,"error":"…"}]
}
```

## Процесс ТП в отчёте (`tc`)

Спецификация отображения этапов согласована с заказчиком (в репозиторий не входит).
Для категории `tc` заявка, процесс ТП и дочерний `approvalDocument` показываются как
один поток; доменные правила — `app/domain/services/tc_process_stages.py`.

### Этапы (порядок важен)

| # | Этап | Короткие имена шагов / задач |
|---|------|------------------------------|
| 1 | Обработка заявки | Создать заявку на технологическое присоединение; Проверить заявку; Подготовить ТУ; Редактировать файл ТУ |
| 2 | Согласование заявки | Согласование завершено; Подготовить договор; Проверить договор; Завершено согласование; Согласовать; Подписать документ; Корректировка |
| 3 | Выставление счёта | Выписать счет |
| 4 | Оповещение | Подготовить письмо; Зарегистрировать письмо; Отправить письмо; Уведомить контрагента; Подписать документы в ЛК; Подтвердить получение оплаты; Оплата получена; Сменить статус; Разместить документы в личном кабинете |
| 5 | Подготовка к реализации | Заполнить план закупок проекта; Выполнить поставку оборудования; Заполнить ведомость работ; Составить смету |
| 6 | СМР и ПНР | Выполнить СМР и ПНР |
| 7 | Закрывающие документы | Откорректировать смету проекта; Подготовить документы; Подготовить счет-фактура; Разместить в ЛК; Подписать и сменить статус заявки на ТП в личном кабинете; Подать заявку на внесение изменений в договор |
| 8 | Установка охранной зоны | Установить охранную зону |

Отдельный этап **«Согласование документов»** — только если открыты ТОЛЬКО задачи
дочернего `approvalDocument` (в заявке и процессе ТП открытых задач нет). При
одновременно открытых задачах заявки/процесса ТП и дочерних дочерние относятся к
этапу «Согласование заявки», но этап выбирается по самой продвинутой открытой задаче.

- `stage` — этап с максимальным номером среди открытых (state не `closed`/`cancel`/`cancelled`)
  задач заявки, процесса ТП и дочерних; нет открытых задач вообще → `null`.
- `stage_since` — минимальный `created_at` среди ВСЕХ задач (открытых и выполненных,
  не `cancel`) этого же этапа всех процессов; для «Согласования документов» — среди
  дочерних задач. Fallback: если у задач основного этапа дат нет — `current_step_since`
  выбранного экземпляра; для дочернего этапа fallback не берётся.
- `stage_days` = `max(0, (now - stage_since) // 86400)` или `null`.
- Короткое имя задачи: `step_name` из `__flowHistory.flow` с тем же `path`; fallback —
  нормализованное `__name` (убрать хвосты «по проекту: …», «для …», «от …», «с …»,
  «по …», «№…», `26_…`, ФИО).

### Поля задач (`current_tasks`, `tasks_feed`, `children[].open_tasks`)

```json
{"name":"Заполнить ведомость работ","assignee":"Пономарев Виталий Викторович",
 "due_date":"2026-08-19T15:00:00+00:00","state":"in_progress","overdue":true,
 "created_at":"2026-08-17T05:41:55+00:00","source":"process","stage":"Подготовка к реализации"}
```
- `state` — сырое состояние ELMA (`in_progress`, `closed`, `wait`, `cancel`, …);
- `overdue` — `due_date < now` и задача не `closed`/`cancel`/`cancelled`;
- `source` — `"application"` (заявка) | `"process"` (процесс ТП) | `"child"` (дочерний);
- `assignee` — ФИО по `performers[0]` через справочник пользователей (`null`, если не найден);
- `stage` — бизнес-этап задачи или `null` для неизвестного шага;
- сортировка везде: `created_at` asc (без даты — в конец), затем `name`, `task_id`;
- `current_tasks` — все открытые задачи заявки, процесса ТП и дочерних;
- `tasks_feed` — все задачи заявки + процесса ТП (включая выполненные), без `cancel`;
  после сортировки хвост из 25 (`TASKS_FEED_LIMIT`), новые снизу. Задачи дочерних в
  ленту НЕ входят;
- отменённые (`cancel`) не показываются нигде.

### Дочерние процессы

`children` — активные (`wait`/`exec`) экземпляры `approvalDocument`, привязанные к
проекту полем `project` ИЛИ через `__parent.id` → экземпляр заявки → проект (заявка
в `project_ids` процесса или в `technologicalConnectionApplication` проекта).
`{"name":"Согласование документа","instance_id":"...","state":"exec","open_tasks":[...]}`
— `open_tasks` только открытые задачи дочернего; сортировка `children` по `created_at`.
Дочерние НЕ входят в основной выбор процесса (`selected`, `chain`, старые поля).

### Наличие процесса, зависание, риски, `note`

- `present` = есть активные экземпляры заявки/процесса ТП ИЛИ активные дочерние.
- `process_found` = есть активный экземпляр `tech_connect_process`.
- `stuck` = `present` и открытых задач нет ни в заявке, ни в процессе ТП, ни в дочерних;
  `error = "Процесс завис в ожидании: активных задач нет — требуется проверка"`, иначе `null`.
- `risks` — детерминированные риски-строки (не зависят от ИИ; виджет объединяет их с
  `ai.risks`, детерминированные первыми без дублей):
  - `present=false` → `["Процесс ТП не найден"]`;
  - `stuck=true`, `process_found=true` → `[STUCK]`;
  - `stuck=true`, `process_found=false` и `note="Процесс ТП не найден"` → `[STUCK, "Процесс ТП не найден"]`;
  - иначе `[]`.
- `note = "Процесс ТП не найден"`, если `present=false` ИЛИ (`present=true`,
  `process_found=false` и открытых задач нет); иначе `null`.
- Если `present=true`, `process_found=false`, но открытые задачи есть (заявка или
  дочерние) → `note=null`, `stuck=false`.

### Длительность этапа и медиана (`tc`)

- `stage` определён → `stage_duration.days = stage_days`, `basis = "process"`,
  `duration_group = stage` (название бизнес-этапа), ref = `stage_since`.
  Медиана «дольше медианы» считается по `duration_group`: у каждого этапа своя
  группа; порог `days > 2 * median` при выборке `>= 3`.
- активный процесс есть, `stage=null` (зависание) → `days=null`, `basis="process"`,
  без fallback на план.
- активного процесса нет → прежний fallback: активный элемент плана (`plan`), затем
  старт/создание проекта (`project_stage`); `duration_group = "tech_connect_process"`
  (одна резервная группа).
- `long_stage[].stage` для `tc` — бизнес-этап (`process.stage`, fallback `stage_name`);
  для `other` — по-прежнему `stage_name`.
- `stats.stuck_processes` = число проектов категории с `process.stuck === true`
  (для `other` — `0`).
- Для `other` блок `process` не меняется (старые поля; при отсутствии
  `{"present": false, "kind": null}`).

### Пакет LLM

`_package` для LLM не меняется: старые поля `process` (`present`, `kind`,
`instance_id`, `state`, `current_step`, `current_step_since`, `history_tail`,
`open_tasks`, `chain`) сохраняются; промпт n8n не меняется. При отсутствии
процесса у `tc` пакет по-прежнему содержит `{"present": false, "note": "Процесс ТП не найден"}`.

## n8n workflow (dev и prod)

Prod-идентификаторы (созданы 2026-12-21, n8n_prod):
- «ИИ-аналитика отчёта по проектам» — `Rb0nJJ7Hh4VdLi6s` (18 узлов, webhook
  `project-reports-ai`, HTTP к `analytics_service_prod:8013`, креды
  `Analytics Webhook Token` `aEAUtG3dSj1NiPrF` / `Analytics Service (Bearer)`
  `7p736K0GYN3xiolh`, Ollama `Qi9l3iPGhisFVDWJ` / `gemma4:12b`), опубликован;
- «Запуск отчёта по проектам в 06:00» — `cIU6T0QbBRqk1UIB` (ежедневно 06:00
  Europe/Moscow, `POST /refresh {"category":"all"}`), опубликован;
- `PROJECT_REPORTS_N8N_WEBHOOK_URL=http://n8n_prod:8000/webhook/project-reports-ai`
  в прод-`.env`.
Перенос и откат — по инструкции миграции контура.

Webhook `POST /webhook/project-reports-ai` (headerAuth `Analytics Webhook Token`; в dev-credential = `COMMON_API_TOKEN`, без верного заголовка — `403 Authorization data is wrong!`)
→ `POST /api/v1/project-reports/runs/{run_id}/prepare` → Split projects → Loop
(batch 1) → Build prompt → Ollama `gemma4:12b` → Parse JSON → Save summary →
Get summaries → Build synthesis prompt по каждой категории → Ollama → Parse →
`POST /runs/{run_id}/complete`. Ветка ошибок → `POST /runs/{run_id}/fail`.
Отдельный Schedule Trigger (06:00 Europe/Moscow) вызывает `POST /refresh`
(через HTTP с Bearer-токеном сервиса: в dev `Analytics Service (Bearer)` = `COMMON_API_TOKEN`). `settings.timezone = Europe/Moscow`,
`errorWorkflow = analyzis_corr_errors`.

Dev-идентификаторы (созданы 2026-12-17, n8n_test):
- «ИИ-аналитика отчёта по проектам» — `otCY7GnT6iQFhtph` (18 узлов, webhook
  `project-reports-ai`, HTTP к `analytics_service_dev:9013`, креды
  `Analytics Webhook Token` / `Analytics Service (Bearer)`, Ollama
  `gemma4:12b`), опубликован;
- «Запуск отчёта по проектам в 06:00» — `lOPlKxytebw8qE75` (ежедневно
  06:00 Europe/Moscow, `POST /refresh {"category":"all"}`), опубликован;
- «fill_rag_generic_document» — `l7nBN2SJmBfQ3IoC` (векторизация
  generic-документов, xlsx → текст без vision), опубликован.
- `PROJECT_REPORTS_N8N_WEBHOOK_URL=http://n8n_dev:9000/webhook/project-reports-ai`
  в `services/.env`.

Промпт выжимки по проекту: на входе `package` (факты проекта: имя, статус,
стадия, вид деятельности, менеджер, даты, план (элементы/прогресс/сроки),
задачи (статусы/просрочки), процесс (текущий шаг/история/открытые задачи),
документы (список), фрагменты документов из вектора, сравнение с похожими,
длительность этапа и медиана). Вернуть СТРОГО JSON:
`{"stage":"текущий этап проекта по-человечески (например 'сбор документов',
'заливка фундамента')","stage_assessment":"сколько и почему проект на этом этапе,
дольше ли медианы","summary":"краткая выжимка состояния проекта",
"risks":["конкретные риски"],"recommendations":["что сделать"]}`.
Если плана нет — в `summary`/`risks` учесть «План проекта не заполнен»; если
документов из вектора нет — не выдумывать их содержание.

Промпт синтеза по категории: на входе `stats`, `менеджеры` (топ-15),
`long_stage` (топ-25), до 35 наиболее проблемных проектов (сортировка по
рискам: `long`, ошибка ИИ, просроченные задачи, нет плана, есть риски) с
усечёнными полями — полный список из 172 проектов переполнял контекст
`gemma4:12b`, и синтез возвращал обычный текст вместо JSON (проверено
2026-12-17: `JSON parse error: Unexpected token 'Н'`). Вернуть JSON:
`{"overview":"…","key_risks":["…"],"recommendations":["…"]}`. Если LLM всё
равно вернула текст, Parse Synthesis сохраняет его как `overview` (не теряет
синтез, пишет запись в `errors`). Полный прогон категории `other` (172
активных проекта, последовательно) занимает ≈17 минут; `all` (302 активных) —
≈30 минут; старт в 06:00 даёт запас до рабочего дня.

## Виджеты (два)

- виджет «Отчёт по проектам» (категория `other`) — вне репозитория,
  серверный скрипт виджета ходит в `/api/v1/project-reports/latest?category=other`.
- виджет «Отчёт по проектам ТП (физлица)» — вне репозитория
  (категория `tc`), `/latest?category=tc`.
Оба: шапка с кнопками «Сформировать» (`POST /refresh {"category":"tc"|"other"}`)
и «Обновить»; плашка «Формируется» с опросом каждые 10 с; KPI; блок ИИ
(overview, key_risks, recommendations); список «Долго на этапе»; карточки
проектов (статус, вид деятельности, менеджер, ИИ-этап и оценка, длительность vs
медиана, риски, рекомендации, задачи, план, процесс (для ТП), документы,
сравнение с похожими); вкладка «Завершённые» (без ИИ); фильтры: менеджер,
вид деятельности, статус, поиск. Контекст и `onInit` — по аналогии с
README виджета (вне репозитория). Токен — плейсхолдер, в README указать замену.

## Проверка

- Юнит-тесты домена (категории, длительности/медиана, сравнение, пакет),
  API (refresh/latest/prepare/summary/complete/fail, limit), ELMA-клиент
  (проекты, планы, элементы, задачи, процессы, документы, вектор).
- Сквозной прогон на dev с `limit` (малая выборка, например 3–5 проектов на
  категорию): `refresh` → n8n → `prepare` → LLM → `complete` → `/latest?category=...`
  = ready; затем ручная проверка ошибок на следующий день на полном прогоне.
