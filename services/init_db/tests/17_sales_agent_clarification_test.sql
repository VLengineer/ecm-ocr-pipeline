-- Тесты уточняющего вопроса (миграция 17).
--
-- Запуск (dev): docker exec -i postgres_dev psql -U admin -d ecm_ocr \
--                   -v ON_ERROR_STOP=1 < 17_sales_agent_clarification_test.sql
--
-- Транзакция с ROLLBACK, как в тестах 13–16. Ни один вызов не уходит в ELMA.

BEGIN;

CREATE OR REPLACE FUNCTION pg_temp.assert(condition boolean, message text)
RETURNS void
LANGUAGE plpgsql
AS $$
BEGIN
    IF condition IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: %', message;
    END IF;
END;
$$;

DO $$
DECLARE
    v_deal     text := 'cccccccc-1111-0000-0000-000000000001';
    v_deal2    text := 'cccccccc-2222-0000-0000-000000000002';
    v_manager  uuid := '33333333-3333-3333-3333-333333333333';
    v_q1       RECORD;
    v_c1       RECORD;
    v_c2       RECORD;
    v_c3       RECORD;
    v_c4       RECORD;
    v_again    RECORD;
    v_decision RECORD;
    v_row      sa_dialog%ROWTYPE;
    v_state    sa_deal_state%ROWTYPE;
    v_selected text[];
BEGIN
    -- ── 1. Новый вопрос обнуляет счётчик уточнений ────────────────────────
    SELECT * INTO v_q1 FROM sa_open_question(v_deal, 'Тестовая сделка', 'active', v_manager, 'Первый вопрос');
    PERFORM pg_temp.assert(v_q1.turn = 1, 'первый вопрос получает ход 1');

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deal;
    PERFORM pg_temp.assert(v_state.clarify_attempts = 0,
                           'новый вопрос обнуляет счётчик уточнений');

    -- ── 2. Уточнение закрывает текущий ход БЕЗ исхода и открывает новый ───
    SELECT * INTO v_c1 FROM sa_ask_clarification(v_q1.id, 'Уточните, пожалуйста: о каком взаимодействии речь?');
    PERFORM pg_temp.assert(v_c1.exhausted = false, 'первое уточнение не исчерпано');
    PERFORM pg_temp.assert(v_c1.turn = 2, 'уточняющий вопрос получает следующий ход');
    PERFORM pg_temp.assert(v_c1.dialog_id <> v_q1.id, 'уточнение заводит отдельный ход');
    PERFORM pg_temp.assert(v_c1.executor_id IS NOT NULL, 'исполнитель уточнения известен');

    SELECT * INTO v_row FROM sa_dialog WHERE id = v_q1.id;
    PERFORM pg_temp.assert(v_row.answered_at IS NOT NULL, 'исходный ход помечен отвеченным');
    PERFORM pg_temp.assert(v_row.closed_at IS NOT NULL, 'исходный ход помечен закрытым');
    PERFORM pg_temp.assert(v_row.outcome IS NULL,
                           'исход остаётся пустым: решение по непонятному ответу не принимается');

    SELECT * INTO v_row FROM sa_dialog WHERE id = v_c1.dialog_id;
    PERFORM pg_temp.assert(v_row.answered_at IS NULL, 'уточняющий ход ждёт ответа');
    PERFORM pg_temp.assert(v_row.question_text = 'Уточните, пожалуйста: о каком взаимодействии речь?',
                           'текст уточнения сохранён');
    PERFORM pg_temp.assert(v_row.turn = 2, 'номер хода записан');

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deal;
    PERFORM pg_temp.assert(v_state.clarify_attempts = 1, 'счётчик уточнений вырос до 1');

    -- ── 3. Пока уточняющий ход открыт, сделка не выбирается ───────────────
    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_deal]);
    PERFORM pg_temp.assert(v_selected IS NULL,
                           'сделка с открытым уточнением не попадает в выборку');

    -- ── 4. Повтор по тому же ходу ничего не делает ────────────────────────
    SELECT * INTO v_again FROM sa_ask_clarification(v_q1.id, 'Ещё одно уточнение');
    PERFORM pg_temp.assert(v_again.dialog_id IS NULL,
                           'повторный вызов по уже закрытому ходу ничего не открывает');

    -- ── 5. Попытки исчерпываются ──────────────────────────────────────────
    SELECT * INTO v_c2 FROM sa_ask_clarification(v_c1.dialog_id, 'Уточнение второе');
    SELECT * INTO v_c3 FROM sa_ask_clarification(v_c2.dialog_id, 'Уточнение третье');
    PERFORM pg_temp.assert(v_c3.turn = 4, 'третье уточнение даёт ход 4');

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deal;
    PERFORM pg_temp.assert(v_state.clarify_attempts = 3, 'счётчик уточнений дошёл до 3');

    SELECT * INTO v_c4 FROM sa_ask_clarification(v_c3.dialog_id, 'Уточнение четвёртое');
    PERFORM pg_temp.assert(v_c4.exhausted = true, 'четвёртая попытка исчерпывает уточнения');
    PERFORM pg_temp.assert(v_c4.dialog_id = v_c3.dialog_id,
                           'исчерпание возвращает закрытый ход, а не новый');

    SELECT * INTO v_row FROM sa_dialog WHERE id = v_c3.dialog_id;
    PERFORM pg_temp.assert(v_row.answered_at IS NOT NULL AND v_row.closed_at IS NOT NULL,
                           'последний уточняющий ход закрыт');
    PERFORM pg_temp.assert(v_row.outcome IS NULL, 'исход по-прежнему не выдуман');

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deal;
    PERFORM pg_temp.assert(v_state.clarify_attempts = 4, 'счётчик уточнений дошёл до 4');
    PERFORM pg_temp.assert(v_state.next_contact_at IS NULL,
                           'дата контакта снята: отвечать больше некому');

    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_deal]);
    PERFORM pg_temp.assert(v_selected = ARRAY[v_deal],
                           'после исчерпания уточнений сделка вернулась в выборку');

    -- ── 6. Уточнение не мешает обычному ответу ────────────────────────────
    -- Тот же сценарий, но менеджер после уточнения отвечает понятно.
    SELECT * INTO v_q1 FROM sa_open_question(v_deal2, 'Вторая сделка', 'active', v_manager, 'Вопрос по второй сделке');
    SELECT * INTO v_c1 FROM sa_ask_clarification(v_q1.id, 'Уточните по второй сделке');

    SELECT * INTO v_decision
      FROM sa_decide_outcome(v_c1.dialog_id, 'planned', 'call', DATE '2027-01-11', 'Позвонить и уточнить бюджет',
                             '{"outcome":"planned","enough_data":true}'::jsonb);

    PERFORM pg_temp.assert(v_decision.is_new = true, 'ответ после уточнения обрабатывается');
    PERFORM pg_temp.assert(v_decision.outcome = 'planned', 'исход разобран как planned');
    PERFORM pg_temp.assert(v_decision.process_code = '_call', 'план звонка идёт в процесс _call');
    PERFORM pg_temp.assert(v_decision.target_status = 'active', 'planned возвращает сделку в «Активна»');

    -- ── 7. План возвращается вызывающему для «Описания» задачи ────────────
    -- Без этой колонки выражение в n8n молча уходило в запасное значение,
    -- и «Описание» задачи заполнялось названием сделки.
    PERFORM pg_temp.assert(v_decision.next_step = 'Позвонить и уточнить бюджет',
                           'next_step возвращается для «Описания» задачи');

    SELECT * INTO v_row FROM sa_dialog WHERE id = v_c1.dialog_id;
    PERFORM pg_temp.assert(v_row.next_step = 'Позвонить и уточнить бюджет',
                           'next_step сохранён в журнале');

    -- ── 8. Новый вопрос обнуляет счётчик повторно ─────────────────────────
    SELECT * INTO v_q1 FROM sa_open_question(v_deal2, 'Вторая сделка', 'active', v_manager, 'Новый вопрос по второй сделке');
    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deal2;
    PERFORM pg_temp.assert(v_state.clarify_attempts = 0,
                           'новый вопрос снова обнуляет счётчик уточнений');
    PERFORM pg_temp.assert(v_state.attempts = 2,
                           'общий счётчик вопросов при этом растёт и не смешивается с уточнениями');

    RAISE NOTICE 'Все проверки уточняющего вопроса пройдены';
END;
$$;

ROLLBACK;
