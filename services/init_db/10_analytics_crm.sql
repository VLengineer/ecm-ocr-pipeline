-- Миграция 10: еженедельная AI-аналитика CRM (analytics_service).
--
-- Владелец схемы — services/init_db. Сервис таблицы не создаёт (create_all
-- не вызывается), только пишет и читает через bind-параметры.
--
-- См. services/docs/ANALYTICS_CONTRACT.md, раздел «Модель данных».

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Прогон подготовки недельного отчёта.
CREATE TABLE IF NOT EXISTS analytics_runs (
    run_id        UUID PRIMARY KEY,
    week_start    DATE NOT NULL,
    window_start  TIMESTAMPTZ NOT NULL,
    window_end    TIMESTAMPTZ NOT NULL,
    status        VARCHAR(16) NOT NULL, -- prepared|in_progress|completed|failed
    model         VARCHAR(128),
    deals_count   INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at  TIMESTAMPTZ
);

-- Пакет фактов по сделке (snapshot) и ответ LLM (summary).
CREATE TABLE IF NOT EXISTS analytics_deals (
    run_id          UUID NOT NULL REFERENCES analytics_runs(run_id) ON DELETE CASCADE,
    deal_id         VARCHAR(64) NOT NULL,
    name            TEXT,
    status_code     VARCHAR(64),
    amount_cents    BIGINT,
    owner_id        VARCHAR(64),
    owner_name      TEXT,
    snapshot        JSONB NOT NULL,      -- пакет фактов по сделке
    summary         JSONB,               -- score/risk_level/movement/summary/risks/next_step
    summary_status  VARCHAR(16),         -- pending|ok|error
    summary_error   TEXT,
    summary_model   VARCHAR(128),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, deal_id)
);

-- Готовый отчёт на неделю (один на week_start, upsert).
CREATE TABLE IF NOT EXISTS analytics_reports (
    report_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    week_start    DATE NOT NULL UNIQUE,
    run_id        UUID REFERENCES analytics_runs(run_id),
    report        JSONB NOT NULL,
    model         VARCHAR(128),
    deals_count   INTEGER NOT NULL DEFAULT 0,
    generated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analytics_reports_week_start
    ON analytics_reports (week_start DESC);
CREATE INDEX IF NOT EXISTS ix_analytics_runs_week_created
    ON analytics_runs (week_start, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_analytics_deals_run_id
    ON analytics_deals (run_id);

COMMENT ON TABLE analytics_runs IS
    'Прогоны подготовки недельной AI-аналитики CRM: prepared|in_progress|completed|failed. Retention 180 дней по created_at.';
COMMENT ON COLUMN analytics_runs.week_start IS
    'Понедельник недели отчёта (Europe/Moscow).';
COMMENT ON COLUMN analytics_runs.window_start IS
    'Начало окна фактов: week_start 00:00 МСК минус 7 дней.';
COMMENT ON COLUMN analytics_runs.window_end IS
    'Конец окна фактов: week_start 00:00 МСК.';
COMMENT ON COLUMN analytics_runs.status IS
    'prepared — пакеты собраны; in_progress — идут summary; completed — отчёт сохранён; failed — ветка ошибок.';

COMMENT ON TABLE analytics_deals IS
    'Сделки прогона: snapshot фактов (JSONB) и ответ LLM (summary JSONB). Удаляются каскадом вместе с analytics_runs.';
COMMENT ON COLUMN analytics_deals.deal_id IS
    'ID сделки _clients/_leads в ELMA365 (__id).';
COMMENT ON COLUMN analytics_deals.status_code IS
    'Код перечисления status сделки: active | deferred.';
COMMENT ON COLUMN analytics_deals.amount_cents IS
    'Сумма сделки в копейках из MONEY.cents (рубли = amount_cents / 100).';
COMMENT ON COLUMN analytics_deals.snapshot IS
    'Пакет фактов по сделке: задачи окна/открытые, договоры, КП, facts, data_quality.';
COMMENT ON COLUMN analytics_deals.summary IS
    'Нормализованный ответ LLM: score, risk_level, movement, summary, risks, next_step.';
COMMENT ON COLUMN analytics_deals.summary_status IS
    'pending — ожидает LLM; ok — summary сохранён; error — ошибка LLM (текст в summary_error).';

COMMENT ON TABLE analytics_reports IS
    'Готовые недельные отчёты analytics_service. Один отчёт на week_start (UNIQUE), retention 180 дней по created_at.';
COMMENT ON COLUMN analytics_reports.week_start IS
    'Понедельник недели отчёта. Уникальный ключ для upsert.';
COMMENT ON COLUMN analytics_reports.report IS
    'Итоговый report JSON: stats, overview, key_risks, recommendations, deals, errors.';
COMMENT ON COLUMN analytics_reports.deals_count IS
    'Число сделок в отчёте (охват после фильтра ТП-физлиц).';
