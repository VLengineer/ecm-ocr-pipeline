-- Миграция 12: отчёт по проектам (analytics_service).
--
-- Владелец схемы — services/init_db. Сервис таблицы не создаёт (create_all
-- не вызывается), только пишет и читает через bind-параметры.
--
-- См. services/docs/PROJECT_REPORT_CONTRACT.md, раздел «Модель данных».

-- Прогон формирования отчёта по проектам ELMA365 (категории tc | other | all).
CREATE TABLE IF NOT EXISTS analytics_project_runs (
    run_id              UUID PRIMARY KEY,
    category            VARCHAR(16) NOT NULL,           -- tc | other | all
    limit_per_category  INTEGER NOT NULL DEFAULT 0,     -- 0 = без ограничения
    state               VARCHAR(16) NOT NULL,           -- forming | ready | error
    report              JSONB,                          -- готовый report JSON
    model               VARCHAR(128),
    error               TEXT,
    ai_status           VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
    ai_error            TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at        TIMESTAMPTZ
);

-- Пакеты фактов по активным проектам для LLM-выжимки и сами выжимки.
CREATE TABLE IF NOT EXISTS analytics_project_items (
    run_id          UUID NOT NULL REFERENCES analytics_project_runs(run_id) ON DELETE CASCADE,
    project_id      VARCHAR(64) NOT NULL,
    category        VARCHAR(16) NOT NULL,               -- tc | other
    name            TEXT,
    package         JSONB NOT NULL,                     -- пакет фактов для LLM
    summary         JSONB,                              -- ответ LLM
    summary_status  VARCHAR(16) NOT NULL DEFAULT 'pending', -- pending|ok|error|skipped
    summary_error   TEXT,
    summary_model   VARCHAR(128),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, project_id)
);

CREATE INDEX IF NOT EXISTS ix_analytics_project_runs_category
    ON analytics_project_runs (category, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_analytics_project_items_run_category
    ON analytics_project_items (run_id, category);
