-- Миграция 11: отчёт по успешно закрытым сделкам (analytics_service).
--
-- Владелец схемы — services/init_db. Сервис таблицы не создаёт (create_all
-- не вызывается), только пишет и читает через bind-параметры.
--
-- См. services/docs/CLOSED_REPORT_CONTRACT.md, раздел «Модель данных».

-- Прогон формирования отчёта по успешно закрытым сделкам за период.
CREATE TABLE IF NOT EXISTS analytics_closed_runs (
    run_id        UUID PRIMARY KEY,
    period_from   DATE NOT NULL,
    period_to     DATE NOT NULL,
    period_key    VARCHAR(32) NOT NULL,     -- YYYY-MM-DD_YYYY-MM-DD
    state         VARCHAR(16) NOT NULL,     -- forming|ready|error
    report        JSONB,                    -- готовый report JSON
    model         VARCHAR(128),
    error         TEXT,
    ai_status     VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
    ai_error      TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at  TIMESTAMPTZ
);

-- Пакеты фактов по сделкам для LLM-выжимки и сами выжимки.
CREATE TABLE IF NOT EXISTS analytics_closed_deals (
    run_id          UUID NOT NULL REFERENCES analytics_closed_runs(run_id) ON DELETE CASCADE,
    deal_id         VARCHAR(64) NOT NULL,
    name            TEXT,
    package         JSONB NOT NULL,         -- пакет фактов для LLM
    summary         JSONB,                  -- ответ LLM
    summary_status  VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
    summary_error   TEXT,
    summary_model   VARCHAR(128),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, deal_id)
);

CREATE INDEX IF NOT EXISTS ix_analytics_closed_runs_period
    ON analytics_closed_runs (period_key, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_analytics_closed_runs_state
    ON analytics_closed_runs (state);
CREATE INDEX IF NOT EXISTS ix_analytics_closed_deals_run_id
    ON analytics_closed_deals (run_id);
