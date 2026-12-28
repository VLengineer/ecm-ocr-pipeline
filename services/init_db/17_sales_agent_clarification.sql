-- Миграция 17: уточняющий вопрос и честное заполнение полей задачи в ELMA.
--
-- Зачем. Живой ответ менеджера 2026-12-25 показал три дефекта сразу:
--
--   1. Модель вернула enough_data = false — то есть сама попросила уточнить, —
--      а флаг никто не прочитал: система записала исход wait и создала
--      задачу-напоминание. Ошибки не было; было молчание.
--   2. План («Звонок на 11 января») ушёл в поле «Результат» (executor_comment),
--      хотя взаимодействие ещё не состоялось. Результат — итог состоявшегося
--      взаимодействия, плану там не место.
--   3. «Описание» задачи получило название сделки вместо того, что надо
--      сделать: выражение в n8n читало next_step из sa_decide_outcome, а этой
--      колонки в возвращаемой таблице не было, и выражение молча уходило
--      в запасное значение.
--
-- Что делает миграция.
--
--   1. sa_decide_outcome возвращает next_step — чтобы «Описание» задачи брало
--      план из того же единственного источника, что и остальное решение.
--   2. sa_deal_state.clarify_attempts — счётчик уточнений ИМЕННО текущего
--      вопроса. Общий attempts для этого не годится: его наращивает
--      sa_open_question при каждом новом вопросе, поэтому у сделки, спрошенной
--      пять раз, счётчик уже 5 и уточнение закрылось бы сразу.
--   3. sa_ask_clarification — помечает текущий ход отвеченным БЕЗ исхода и
--      открывает новый ход с уточняющим вопросом. Уточнение идёт тем же
--      процессом ai_question («Вопрос ИИ»): отдельный процесс продублировал бы
--      хранение текста вопроса, маршрут ответа и привязку к сделке.
--
-- Идемпотентность: DROP FUNCTION IF EXISTS перед сменой типа возврата,
-- ADD COLUMN IF NOT EXISTS, CREATE OR REPLACE, DROP CONSTRAINT IF EXISTS.

-- ── 1. next_step в решении ────────────────────────────────────────────────
-- Postgres не меняет тип возврата через CREATE OR REPLACE, поэтому функция
-- снимается и создаётся заново. Зависимостей по внешнему ключу нет: n8n
-- вызывает её по имени, представлений на ней не построено.
DROP FUNCTION IF EXISTS sa_decide_outcome(uuid, text, text, date, text, jsonb);

CREATE OR REPLACE FUNCTION sa_decide_outcome(
    p_dialog_id        uuid,
    p_outcome          text,
    p_interaction_type text    DEFAULT NULL,
    p_plan_date        date    DEFAULT NULL,
    p_next_step        text    DEFAULT NULL,
    p_payload          jsonb   DEFAULT '{}'::jsonb
)
RETURNS TABLE (
    dialog_id        uuid,
    deal_id          text,
    deal_name        text,
    manager_id       uuid,
    executor_id      uuid,
    outcome          text,
    process_code     text,
    target_status    text,
    plan_date        date,
    next_step        text,
    due_date         timestamptz,
    next_contact_at  timestamptz,
    is_new           boolean
)
LANGUAGE plpgsql
AS $$
DECLARE
    v_new      boolean := false;
    v_dialog   sa_dialog;
    v_state    sa_deal_state;
    v_type     text;
    v_status   text;
    v_next     timestamptz;
BEGIN
    -- Тип взаимодействия нормализуется здесь: модель могла вернуть пустую строку,
    -- а CHECK таблицы пустую строку не пропустит.
    v_type := NULLIF(btrim(coalesce(p_interaction_type, '')), '');

    UPDATE sa_dialog AS dialog
       SET answered_at      = now(),
           closed_at        = now(),
           outcome          = p_outcome,
           interaction_type = v_type,
           plan_date        = p_plan_date,
           next_step        = NULLIF(btrim(coalesce(p_next_step, '')), ''),
           ai_payload       = p_payload
     WHERE dialog.id = p_dialog_id
       AND dialog.answered_at IS NULL
       AND dialog.closed_at   IS NULL
    RETURNING dialog.* INTO v_dialog;

    v_new := FOUND;

    -- Повтор или неизвестный идентификатор: состояние не трогаем, но отдаём
    -- вызывающему текущую картину, чтобы он ответил внятно, а не 500.
    IF NOT v_new THEN
        SELECT * INTO v_dialog FROM sa_dialog WHERE id = p_dialog_id;
        IF NOT FOUND THEN
            RETURN;
        END IF;
    END IF;

    v_status := sa_target_status(v_dialog.outcome);
    v_next   := sa_next_contact_at(v_dialog.outcome, v_dialog.plan_date);

    IF v_new THEN
        UPDATE sa_deal_state AS state
           SET deal_status     = v_status,
               next_contact_at = v_next,
               -- Пауза отсчитывается не от «сейчас», а от даты контакта: иначе
               -- встреча, назначенная на послезавтра, обсуждалась бы только через
               -- две недели после неё.
               cooldown_until  = coalesce(v_next, now()) + sa_cooldown_interval(v_status),
               updated_at      = now()
         WHERE state.deal_id = v_dialog.deal_id;
    END IF;

    -- Псевдоним обязателен: имя deal_id объявлено и в RETURNS TABLE, без
    -- квалификации Postgres не может выбрать между колонкой и переменной.
    SELECT * INTO v_state FROM sa_deal_state AS state WHERE state.deal_id = v_dialog.deal_id;

    RETURN QUERY
    SELECT v_dialog.id,
           v_dialog.deal_id,
           coalesce(v_state.deal_name, ''),
           v_state.manager_id,
           sa_effective_executor(v_state.manager_id),
           -- Приведение к text обязательно: в колонках журнала стоит varchar
           -- с ограничением длины, а функция объявляет text.
           v_dialog.outcome::text,
           sa_process_for(v_dialog.outcome, v_dialog.interaction_type),
           coalesce(v_state.deal_status, v_status)::text,
           v_dialog.plan_date,
           -- План кладётся в «Описание» задачи; «Результат» заполняет вызывающий
           -- и только для исхода done — когда взаимодействие уже состоялось.
           v_dialog.next_step,
           -- Срок задачи в ELMA: дата контакта, если она есть, иначе три дня —
           -- столько же, сколько отводится менеджеру на ответ по вопросу.
           coalesce(v_next, now() + interval '3 days'),
           v_next,
           v_new;
END;
$$;

COMMENT ON FUNCTION sa_decide_outcome(uuid, text, text, date, text, jsonb) IS
    'Записывает разобранный ответ и пересчитывает состояние сделки: статус, дату '
    'следующего контакта, паузу. Возвращает код процесса для запуска, даты задачи '
    'и next_step для «Описания». is_new = false — ход уже обрабатывали, действий '
    'выполнять не нужно (SALES_AGENT_CONTRACT.md, §4 и §6).';

-- ── 2. Счётчик уточнений текущего вопроса ─────────────────────────────────
ALTER TABLE sa_deal_state
    ADD COLUMN IF NOT EXISTS clarify_attempts integer NOT NULL DEFAULT 0;

ALTER TABLE sa_deal_state DROP CONSTRAINT IF EXISTS sa_deal_state_clarify_attempts_check;
ALTER TABLE sa_deal_state ADD CONSTRAINT sa_deal_state_clarify_attempts_check
    CHECK (clarify_attempts >= 0);

-- ── 3. Новый вопрос обнуляет счётчик уточнений ────────────────────────────
-- Тело то же, что в миграции 15, плюс сброс clarify_attempts: уточнения
-- считаются внутри одного вопроса, а не за всю историю сделки.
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
        last_question_at, cooldown_until, attempts, clarify_attempts, updated_at
    )
    VALUES (
        p_deal_id, p_deal_name, p_deal_status, p_manager_id,
        now(), now() + sa_cooldown_interval(p_deal_status), 1, 0, now()
    )
    ON CONFLICT (deal_id) DO UPDATE
       SET deal_name      = EXCLUDED.deal_name,
           deal_status    = EXCLUDED.deal_status,
           manager_id     = EXCLUDED.manager_id,
           last_question_at = now(),
           cooldown_until = now() + sa_cooldown_interval(EXCLUDED.deal_status),
           attempts       = state.attempts + 1,
           clarify_attempts = 0,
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
    'диалога с номером max(turn)+1 и обнуляет счётчик уточнений. Возвращает id — '
    'тот самый question_id, который уходит в ELMA и возвращается с ответом. '
    'См. SALES_AGENT_CONTRACT.md, §6.';

-- ── 4. Уточняющий вопрос ──────────────────────────────────────────────────
-- Вызывается, когда модель вернула enough_data = false: вместо решения по
-- непонятному ответу менеджеру задаётся уточняющий вопрос тем же процессом
-- ai_question. Текущий ход помечается отвеченным БЕЗ исхода (outcome = NULL):
-- решение не принято, но повторно обрабатывать ход тоже нельзя.
--
-- Исчерпав попытки, функция закрывает ход и возвращает сделку в выборку —
-- ровно как sa_close_question, но с причиной в ai_payload. Исход при этом
-- остаётся пустым: ни wait, ни done система выдумать не вправе.
CREATE OR REPLACE FUNCTION sa_ask_clarification(
    p_dialog_id           uuid,
    p_clarifying_question text,
    p_run_id              uuid    DEFAULT NULL,
    p_max_attempts        integer DEFAULT 3
)
RETURNS TABLE (dialog_id uuid, turn integer, executor_id uuid, exhausted boolean)
LANGUAGE plpgsql
AS $$
DECLARE
    v_dialog   sa_dialog;
    v_state    sa_deal_state;
    v_attempts integer;
    v_turn     integer;
    v_new_id   uuid;
BEGIN
    -- Только открытый ход: повторный вызов по тому же question_id ничего не делает.
    SELECT * INTO v_dialog
      FROM sa_dialog AS dialog
     WHERE dialog.id = p_dialog_id
       AND dialog.answered_at IS NULL
       AND dialog.closed_at   IS NULL;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT * INTO v_state FROM sa_deal_state AS state WHERE state.deal_id = v_dialog.deal_id;
    v_attempts := coalesce(v_state.clarify_attempts, 0) + 1;

    -- Попытки исчерпаны: вопрос закрывается без действий, сделка возвращается
    -- в выборку следующего запуска.
    IF v_attempts > p_max_attempts THEN
        UPDATE sa_dialog AS dialog
           SET answered_at = now(),
               closed_at   = now(),
               ai_payload  = coalesce(dialog.ai_payload, '{}'::jsonb)
                             || jsonb_build_object('closed_reason', 'clarification_exhausted',
                                                   'clarify_attempts', v_attempts)
         WHERE dialog.id = p_dialog_id;

        UPDATE sa_deal_state AS state
           SET clarify_attempts = v_attempts,
               next_contact_at  = NULL,
               cooldown_until   = now(),
               updated_at       = now()
         WHERE state.deal_id = v_dialog.deal_id;

        RETURN QUERY SELECT p_dialog_id, v_dialog.turn, NULL::uuid, true;
        RETURN;
    END IF;

    UPDATE sa_dialog AS dialog
       SET answered_at = now(),
           closed_at   = now(),
           ai_payload  = coalesce(dialog.ai_payload, '{}'::jsonb)
                         || jsonb_build_object('enough_data', false,
                                               'clarify_attempts', v_attempts)
     WHERE dialog.id = p_dialog_id;

    SELECT COALESCE(max(dialog.turn), 0) + 1
    INTO v_turn
    FROM sa_dialog AS dialog
    WHERE dialog.deal_id = v_dialog.deal_id;

    INSERT INTO sa_dialog AS dialog (deal_id, run_id, turn, question_text)
    VALUES (v_dialog.deal_id, p_run_id, v_turn, p_clarifying_question)
    RETURNING dialog.id INTO v_new_id;

    UPDATE sa_deal_state AS state
       SET clarify_attempts = v_attempts,
           last_question_at = now(),
           cooldown_until   = now() + sa_cooldown_interval(state.deal_status),
           updated_at       = now()
     WHERE state.deal_id = v_dialog.deal_id;

    RETURN QUERY SELECT v_new_id, v_turn, sa_effective_executor(v_state.manager_id), false;
END;
$$;

COMMENT ON FUNCTION sa_ask_clarification(uuid, text, uuid, integer) IS
    'Уточняющий вопрос: помечает текущий ход отвеченным без исхода и открывает '
    'новый ход с уточняющим текстом. Вызывается при enough_data = false. '
    'exhausted = true — попытки исчерпаны, ход закрыт, сделка вернулась в выборку '
    '(SALES_AGENT_CONTRACT.md, §4 и §7).';
