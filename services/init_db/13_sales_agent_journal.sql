-- Миграция 13: журнал ИИ-агента сопровождения сделок.
--
-- Четыре таблицы и две доменные функции. Правила, словарь значений и границы
-- системы — в services/docs/SALES_AGENT_CONTRACT.md (разделы 4–6). Этот файл
-- реализует документ, а не наоборот: при расхождении правится документ.
--
-- Значения исходов и статусов продублированы в CHECK-ограничениях осознанно:
-- база — последний рубеж и обязана отвергать неизвестный исход, даже если код
-- уже сломан и прислал опечатку.
--
-- Идемпотентность: повторный запуск не должен ни падать, ни плодить дубли,
-- поэтому только IF NOT EXISTS и CREATE OR REPLACE.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── Запуски обработки ──────────────────────────────────────────────────────
-- kind = daily (активные сделки), weekly (отложенные), manual (ручной прогон).
-- selected_count — сколько сделок реально ушло в работу, а не сколько нашлось.
CREATE TABLE IF NOT EXISTS sa_run (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind           VARCHAR(16) NOT NULL
                   CHECK (kind IN ('daily', 'weekly', 'manual')),
    state          VARCHAR(16) NOT NULL DEFAULT 'running'
                   CHECK (state IN ('running', 'completed', 'failed')),
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    selected_count INTEGER NOT NULL DEFAULT 0,
    error          TEXT
);

CREATE INDEX IF NOT EXISTS ix_sa_run_started_at ON sa_run (started_at DESC);
CREATE INDEX IF NOT EXISTS ix_sa_run_state ON sa_run (state) WHERE state = 'running';

-- ── Состояние сделки в контуре агента ─────────────────────────────────────
-- Одна строка на сделку. Здесь же лежат три условия повторной выборки
-- (см. sa_filter_selectable): открытый вопрос, дата контакта, пауза.
CREATE TABLE IF NOT EXISTS sa_deal_state (
    deal_id           text PRIMARY KEY,
    deal_name         text NOT NULL,
    deal_status       VARCHAR(20) NOT NULL
                      CHECK (deal_status IN ('active', 'deferred')),
    manager_id        uuid NOT NULL,
    last_question_at  TIMESTAMPTZ,
    next_contact_at   TIMESTAMPTZ,
    cooldown_until    TIMESTAMPTZ,
    open_question_id  uuid,
    attempts          INTEGER NOT NULL DEFAULT 0
                      CHECK (attempts >= 0),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Разбор «застрявших» сделок оператором: у кого открыт вопрос или идёт пауза.
CREATE INDEX IF NOT EXISTS ix_sa_deal_state_open_question
    ON sa_deal_state (open_question_id) WHERE open_question_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_sa_deal_state_next_touch
    ON sa_deal_state (next_contact_at, cooldown_until);
CREATE INDEX IF NOT EXISTS ix_sa_deal_state_manager ON sa_deal_state (manager_id);

-- ── Ход диалога ───────────────────────────────────────────────────────────
-- Один ход = один вопрос агента и один ответ менеджера. Ключ (deal_id, turn)
-- не даёт двум прогонам создать два первых вопроса по одной сделке.
CREATE TABLE IF NOT EXISTS sa_dialog (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    deal_id        text NOT NULL
                   REFERENCES sa_deal_state (deal_id) ON DELETE CASCADE,
    run_id         uuid REFERENCES sa_run (id) ON DELETE SET NULL,
    turn           INTEGER NOT NULL CHECK (turn > 0),
    question_text  TEXT NOT NULL,
    asked_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    task_id        text,
    instance_id    text,
    answered_at    TIMESTAMPTZ,
    answer_text    TEXT,
    outcome        VARCHAR(24)
                   CHECK (outcome IN ('wait', 'done', 'planned')),
    ai_payload     JSONB,
    UNIQUE (deal_id, turn)
);

CREATE INDEX IF NOT EXISTS ix_sa_dialog_unanswered
    ON sa_dialog (asked_at) WHERE answered_at IS NULL;

-- ── Выполненные действия ──────────────────────────────────────────────────
-- Журнал побочных эффектов во внешних системах. idempotency_key собирается как
-- '<action>:<dialog_id>': повторный прогон находит запись и не создаёт вторую
-- задачу в ELMA.
CREATE TABLE IF NOT EXISTS sa_action_log (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dialog_id       uuid REFERENCES sa_dialog (id) ON DELETE CASCADE,
    deal_id         text NOT NULL,
    action          VARCHAR(40) NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    elma_ref        text,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_sa_action_log_deal ON sa_action_log (deal_id, created_at DESC);

-- ── Доменные функции ──────────────────────────────────────────────────────

-- Пауза между вопросами по одной сделке. Значения — параметры системы:
-- меняются здесь и только здесь, чтобы n8n не хранил их копию.
CREATE OR REPLACE FUNCTION sa_cooldown_interval(p_deal_status text)
RETURNS interval
LANGUAGE sql IMMUTABLE
AS $$
    SELECT CASE p_deal_status
               WHEN 'active'   THEN interval '14 days'
               WHEN 'deferred' THEN interval '30 days'
               ELSE NULL
           END;
$$;

COMMENT ON FUNCTION sa_cooldown_interval(text) IS
    'Пауза между вопросами по сделке: активные — 14 дней, отложенные — 30. '
    'Единственное место, где заданы эти значения (SALES_AGENT_CONTRACT.md, §5).';

-- Кого можно спрашивать прямо сейчас. На вход — кандидаты из ELMA, на выходе —
-- те, у кого нет открытого вопроса, наступила дата следующего контакта и
-- истекла пауза. Сделка без строки в журнале считается новой и проходит всегда.
CREATE OR REPLACE FUNCTION sa_filter_selectable(
    p_deal_ids text[],
    p_now      timestamptz DEFAULT now()
)
RETURNS TABLE (deal_id text)
LANGUAGE sql STABLE
AS $$
    SELECT candidate.deal_id
    FROM unnest(p_deal_ids) AS candidate(deal_id)
    LEFT JOIN sa_deal_state AS state ON state.deal_id = candidate.deal_id
    WHERE state.deal_id IS NULL
       OR (    state.open_question_id IS NULL
           AND (state.next_contact_at IS NULL OR state.next_contact_at <= p_now)
           AND (state.cooldown_until  IS NULL OR state.cooldown_until  <= p_now));
$$;

COMMENT ON FUNCTION sa_filter_selectable(text[], timestamptz) IS
    'Сделки, которые можно спрашивать: нет открытого вопроса, наступила дата '
    'контакта, истекла пауза (SALES_AGENT_CONTRACT.md, §5).';
