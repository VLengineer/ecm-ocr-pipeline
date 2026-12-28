# ADR 0002. Очередь задач в PostgreSQL вместо внешнего брокера

**Статус:** Принято
**Дата:** 2026-12-28

## Контекст

Обработка документа (конвертация, OCR, чанкинг, эмбеддинги) длится минуты
и не помещается в HTTP-запрос. Нужна очередь с повторными попытками,
наблюдаемым состоянием и защитой от параллельной обработки одного документа.

Прямого указания в коде, что внешний брокер (RabbitMQ/Kafka/Redis)
рассматривался и был отклонён, нет. Гипотеза: выбор в пользу PostgreSQL
сделан потому, что он уже обязателен для журнала и векторов, а отдельный
брокер добавил бы ещё один сервис в эксплуатацию. Гипотеза не подтверждена
комментариями.

## Решение

Очередь — таблица `task` в PostgreSQL:

- состояние `state` ∈ `waiting | processing | completed | error`,
  счётчик `retry_count`, метка `next_retry_at`;
- индексы: `ix_task_state`, `ix_task_created_at`, частичный
  `ix_task_next_retry_at` только по `state = 'error' AND next_retry_at IS NOT NULL`;
- не более одной активной задачи на документ: частичный уникальный индекс
  `ux_task_one_active_per_document` (waiting, processing, error с
  `next_retry_at`);
- задачи хранят `base64_document` (JSONB), `call_type` и `metadata`, по
  которым воркер выбирает webhook n8n.

Воркер — цикл опроса (`worker_service`). Лестница попыток: первичные
повторы возвращают задачу в `waiting`, вторичные оставляют в `error` с
`next_retry_at = NOW() + interval`, исчерпание попыток даёт `error` с
`next_retry_at = NULL`. Зависшие в `processing` задачи возвращаются в работу
по возрасту `updated_at` — при условии, что callback от n8n не придёт.

## Последствия

### Плюсы

- Нет отдельного компонента: очередь, журнал индексации и вектор — одна БД.
- Задача и строка журнала пишутся в одной транзакции, поэтому журнал не
  расходится с очередью.
- Состояние очереди видно обычным SQL: сколько задач в `processing`, что
  ждёт повтора, что провалено окончательно.
- Частичный уникальный индекс закрывает гонку двух постановщиков
  (`sync_service` и ручной эндпоинт) на уровне схемы, а не только проверкой
  `WHERE NOT EXISTS`.

### Минусы

- Опрос вместо push: задержка до `worker_poll_interval_sec` и постоянные
  запросы к БД даже при пустой очереди.
- Очередь конкурирует за ресурсы БД с сервисными запросами и векторным
  поиском (HNSW-индекс).
- Схема `task` описана дважды: в `services/init_db` (владелец) и в
  устаревших `worker_service/migrations/001` и `002`, где `check_task_call_type`
  знает только `ocr` и `fill_rag`, а индекса по `next_retry_at` нет.

### Риски

- Задача, потерявшая callback, блокирует очередь: в `processing` воркер не
  берёт следующую; смягчено возвратом по `updated_at` (окно — таймаут).
- Выборка следующей задачи (`ORDER BY created_at LIMIT 1`) не использует
  `FOR UPDATE SKIP LOCKED`; при нескольких воркерах возможна гонка.
- «Отравленная» задача может вернуться в работу столько раз, сколько
  позволяет лестница попыток; счётчик — единственный барьер.

## Альтернативы

- **Внешний брокер** — push-доставка и разгрузка БД, но ещё один сервис,
  отдельная согласованность с журналом и своя наблюдаемость.
- **`SELECT ... FOR UPDATE SKIP LOCKED` в PostgreSQL** — снял бы гонку при
  нескольких воркерах; сейчас роль барьера играет уникальный индекс и один
  воркер.
- **Проверка «активной задачи нет» только в SQL постановщика** — ровно тот
  вариант, из-за которого появлялись дубли (описано в миграции 14).

## Ссылки на код

- `services/init_db/01_init_task_table.sql`, `services/init_db/04_add_next_retry_at.sql`,
  `services/init_db/14_one_active_task_per_document.sql`
- `services/worker_service/app/repositories/task_repository.py`
  (`get_next_waiting_task`, `get_next_retryable_error_task`,
  `schedule_secondary_retry`, `reclaim_stale_processing_tasks`)
- `services/worker_service/app/services/worker_service.py`
- `services/worker_service/migrations/001_create_tasks.sql`,
  `services/worker_service/migrations/002_add_next_retry_at.sql`
- `services/ocr_service/app/infrastructure/persistence/repositories/task_repository.py`
