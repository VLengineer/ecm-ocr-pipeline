#!/usr/bin/env bash
#
# Применение схемы и демонстрационного сида для стенда ecm-ocr-pipeline.
#
# Запускается сервисом db_init (см. docker-compose.demo.yml) ПОСЛЕ готовности
# PostgreSQL и ДО старта сервисов стенда.
#
# Почему отдельный сервис, а не docker-entrypoint-initdb.d:
#   * точка входа postgres применяет файлы только при первой инициализации
#     пустого тома — после `docker compose down` (без -v) новый сид не
#     применился бы, хотя генератор данных его перезаписывает;
#   * здесь явно задан порядок и понятная политика повторного запуска.
#
# Политика повторного запуска:
#   * СХЕМА применяется один раз на том: часть миграций репозитория не
#     идемпотентна по существу. Например, 13_sales_agent_journal.sql создаёт
#     частичный индекс по sa_deal_state.open_question_id, а
#     15_sales_agent_open_question.sql этот столбец удаляет — повторное
#     применение 13 на уже мигрированной базе падает с
#     «column "open_question_id" does not exist». Признак «схема применена»
#     хранится в комментарии базы (таблица-маркер не нужна).
#   * СИД применяется при каждом запуске: он собран идемпотентно
#     (ON CONFLICT DO NOTHING и delete-then-insert для чанков), поэтому
#     перегенерация данных и обычный `up -d` дают свежие демо-данные.
#   * Если миграция упала, признак не выставлен, и следующий запуск повторит
#     попытку. На частично мигрированной базе поможет только чистая:
#         docker compose -f docker-compose.demo.yml down -v
#
# Все секреты приходят из окружения контейнера. Реальных данных нет: сид
# сгенерирован tools/gen_demo_data.py и полностью вымышленный.

set -euo pipefail

MIGRATIONS_DIR="${MIGRATIONS_DIR:-/migrations}"
SEED_FILE="${SEED_FILE:-/seed/seed.sql}"
PSQL_USER="${POSTGRES_USER:?POSTGRES_USER не задан}"
PSQL_DB="${POSTGRES_DB:?POSTGRES_DB не задан}"
LOG_PREFIX="[demo-db-init]"

# Признак «схема демо-стенда применена» в комментарии базы.
SCHEMA_MARKER="ecm-ocr-demo-schema-applied"

# Миграция 15 — разовый бэкфилл ЛЕГАСИ-данных: она проставляет
# document_vector_store.metadata->>'doc_kind' строкам, проиндексированным до
# введения ключа, и падает по собственному предохранителю, если журнал
# индексации пуст. На демо-БД бэкфиллить нечего: сид и мок n8n пишут doc_kind
# сразу. Поэтому миграция пропускается — это осознанное решение, а не обход
# ошибки.
SKIPPED_MIGRATIONS=("15_backfill_doc_kind.sql")

psql_base() {
    psql --no-psqlrc -v ON_ERROR_STOP=1 --username "${PSQL_USER}" \
         --dbname "${PSQL_DB}" "$@"
}

run_sql_file() {
    psql_base --file "$1"
}

is_skipped() {
    local name="$1" skipped
    for skipped in "${SKIPPED_MIGRATIONS[@]}"; do
        [ "${name}" = "${skipped}" ] && return 0
    done
    return 1
}

schema_already_applied() {
    local marker
    marker="$(psql_base --tuples-only --no-align --command \
        "SELECT coalesce(shobj_description(oid, 'pg_database'), '')
           FROM pg_database WHERE datname = current_database();")"
    [ "${marker}" = "${SCHEMA_MARKER}" ]
}

mark_schema_applied() {
    # `\gexec` — мета-команда psql, поэтому запрос идёт через stdin: в `-c`
    # она не выполняется как мета-команда.
    psql_base >/dev/null <<SQL
SELECT format('COMMENT ON DATABASE %I IS %L', current_database(), '${SCHEMA_MARKER}') \gexec
SQL
}

apply_migrations() {
    echo "${LOG_PREFIX} Применение схемы из ${MIGRATIONS_DIR}"
    local migration name
    for migration in "${MIGRATIONS_DIR}"/*.sql; do
        name="$(basename "${migration}")"
        if is_skipped "${name}"; then
            echo "${LOG_PREFIX}   пропуск ${name} (разовый бэкфилл легаси-данных)"
            continue
        fi
        echo "${LOG_PREFIX}   ${name}"
        # Статус проверяется явно: функция вызывается в условии `if !`, где
        # `set -e` не действует, и без проверки цикл продолжился бы после
        # ошибки, а схема была бы помечена применённой.
        if ! run_sql_file "${migration}"; then
            return 1
        fi
    done
    mark_schema_applied
    echo "${LOG_PREFIX} Схема применена и помечена."
}

echo "${LOG_PREFIX} Ожидание PostgreSQL..."
until pg_isready --username "${PSQL_USER}" --dbname "${PSQL_DB}" >/dev/null 2>&1; do
    sleep 1
done

if schema_already_applied; then
    echo "${LOG_PREFIX} Схема уже применена на этом томе — миграции пропускаются."
    echo "${LOG_PREFIX} Для пересборки схемы с нуля: docker compose -f docker-compose.demo.yml down -v"
else
    if ! apply_migrations; then
        echo "${LOG_PREFIX} ОШИБКА: миграция не применилась." >&2
        echo "${LOG_PREFIX} Если база осталась в промежуточном состоянии, пересоберите её:" >&2
        echo "${LOG_PREFIX}   docker compose -f docker-compose.demo.yml down -v" >&2
        exit 1
    fi
fi

if [ ! -f "${SEED_FILE}" ]; then
    echo "${LOG_PREFIX} ОШИБКА: сид ${SEED_FILE} не найден." >&2
    echo "${LOG_PREFIX} Сначала выполните: python tools/gen_demo_data.py" >&2
    exit 1
fi

echo "${LOG_PREFIX} Применение демонстрационного сида ${SEED_FILE}"
run_sql_file "${SEED_FILE}"

echo "${LOG_PREFIX} Проверка результата:"
psql_base --tuples-only --command \
    "SELECT 'task: ' || state || ' — ' || count(*) FROM task GROUP BY state
     UNION ALL
     SELECT 'journal: ' || status || ' — ' || count(*)
     FROM document_index_journal GROUP BY status
     UNION ALL
     SELECT 'vector chunks: ' || count(*) FROM document_vector_store;"

echo "${LOG_PREFIX} Готово: схема и демонстрационные данные применены."
