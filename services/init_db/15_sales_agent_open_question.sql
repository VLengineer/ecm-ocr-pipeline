-- Миграция 15: открытие вопроса и единый источник признака «есть открытый вопрос».
--
-- Что меняется и почему.
--
-- 1. Признак «по сделке есть открытый вопрос» больше не хранится указателем
--    (sa_deal_state.open_question_id), а выводится из журнала: незакрытым
--    считается ход в sa_dialog, у которого не заполнено answered_at. Указатель
--    пришлось бы обновлять двумя записями и он мог разойтись с журналом — а
--    расхождение здесь означает либо залипшую сделку, либо повторный вопрос
--    менеджеру. Журнал — единственное место, где этот факт уже есть.
--
-- 2. Открытие вопроса (состояние сделки + ход диалога) собрано в функцию
--    sa_open_question: воркфлоу из n8n вызывает её одним запросом, и правило
--    нумерации ходов описано в одном месте, а не в выражении на холсте.
--
-- Идемпотентность: CREATE OR REPLACE, DROP COLUMN IF EXISTS. Пересоздание
-- sa_filter_selectable меняет только тело, поэтому DROP не нужен.

-- ── Признак «есть открытый вопрос» — из журнала ───────────────────────────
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
       OR (    NOT EXISTS (
                   SELECT 1 FROM sa_dialog AS dialog
                   WHERE dialog.deal_id = state.deal_id
                     AND dialog.answered_at IS NULL
               )
           AND (state.next_contact_at IS NULL OR state.next_contact_at <= p_now)
           AND (state.cooldown_until  IS NULL OR state.cooldown_until  <= p_now));
$$;

COMMENT ON FUNCTION sa_filter_selectable(text[], timestamptz) IS
    'Сделки, которые можно спрашивать: нет хода в журнале без ответа, наступила '
    'дата контакта, истекла пауза (SALES_AGENT_CONTRACT.md, §5).';

-- ── Указатель больше не нужен ─────────────────────────────────────────────
ALTER TABLE sa_deal_state DROP COLUMN IF EXISTS open_question_id;
DROP INDEX IF EXISTS ix_sa_deal_state_open_question;

-- ── Открыть вопрос по сделке ──────────────────────────────────────────────
-- Создаёт или обновляет состояние сделки, заводит ход диалога и возвращает его
-- идентификатор: этот же id уходит в ELMA как question_id и возвращается
-- обратно вместе с ответом, поэтому связь устанавливается по нему.
CREATE OR REPLACE FUNCTION sa_open_question(
    p_deal_id       text,
    p_deal_name     text,
    p_deal_status   text,
    p_manager_id    uuid,
    p_question_text text,
    p_run_id        uuid DEFAULT NULL
)
RETURNS TABLE (id uuid, turn integer)
LANGUAGE plpgsql
AS $$
DECLARE
    v_turn integer;
BEGIN
    -- upsert: первый вопрос заводит строку, повторный обновляет статус и паузу
    INSERT INTO sa_deal_state AS state (
        deal_id, deal_name, deal_status, manager_id,
        last_question_at, cooldown_until, attempts, updated_at
    )
    VALUES (
        p_deal_id, p_deal_name, p_deal_status, p_manager_id,
        now(), now() + sa_cooldown_interval(p_deal_status), 1, now()
    )
    ON CONFLICT (deal_id) DO UPDATE
       SET deal_name      = EXCLUDED.deal_name,
           deal_status    = EXCLUDED.deal_status,
           manager_id     = EXCLUDED.manager_id,
           last_question_at = now(),
           cooldown_until = now() + sa_cooldown_interval(EXCLUDED.deal_status),
           attempts       = state.attempts + 1,
           updated_at     = now();

    SELECT COALESCE(max(dialog.turn), 0) + 1
    INTO v_turn
    FROM sa_dialog AS dialog
    WHERE dialog.deal_id = p_deal_id;

    RETURN QUERY
    INSERT INTO sa_dialog AS dialog (deal_id, run_id, turn, question_text)
    VALUES (p_deal_id, p_run_id, v_turn, p_question_text)
    RETURNING dialog.id, dialog.turn;
END;
$$;

COMMENT ON FUNCTION sa_open_question(text, text, text, uuid, text, uuid) IS
    'Открывает вопрос по сделке: создаёт/обновляет sa_deal_state, заводит ход '
    'диалога с номером max(turn)+1 и возвращает его id — тот самый question_id, '
    'который уходит в ELMA и возвращается с ответом. См. SALES_AGENT_CONTRACT.md, §6.';
