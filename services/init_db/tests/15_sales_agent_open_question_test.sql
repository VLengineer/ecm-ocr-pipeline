-- Тесты открытия вопроса (миграция 15).
--
-- Запуск (dev): psql -h 127.0.0.1 -p 9001 -U <user> -d <db> \
--                   -v ON_ERROR_STOP=1 -f 15_sales_agent_open_question_test.sql
--
-- Транзакция с ROLLBACK, как в тестах 13 и 14.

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
    v_active   text := 'aaaaaaaa-1111-0000-0000-000000000001';
    v_deferred text := 'aaaaaaaa-2222-0000-0000-000000000002';
    v_manager  uuid := '11111111-1111-1111-1111-111111111111';
    v_id       uuid;
    v_turn     integer;
    v_state    sa_deal_state%ROWTYPE;
    v_selected text[];
BEGIN
    -- ── Первый вопрос по активной сделке ──────────────────────────────────
    SELECT opened.id, opened.turn INTO v_id, v_turn
    FROM sa_open_question(v_active, 'Активная сделка', 'active', v_manager, 'Был ли контакт?') AS opened;

    PERFORM pg_temp.assert(v_id IS NOT NULL, 'открытие вопроса возвращает идентификатор хода');
    PERFORM pg_temp.assert(v_turn = 1, 'первый ход имеет номер 1');

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_active;
    PERFORM pg_temp.assert(v_state.attempts = 1, 'первый вопрос выставляет одну попытку');
    PERFORM pg_temp.assert(
        v_state.cooldown_until BETWEEN now() + interval '13 days' AND now() + interval '15 days',
        'пауза активной сделки ≈ 14 дней, получено: ' || coalesce(v_state.cooldown_until::text, 'NULL')
    );

    -- ── Пока вопрос без ответа, сделка не выбирается ──────────────────────
    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_active]);
    PERFORM pg_temp.assert(
        v_selected IS NULL,
        'сделка с открытым вопросом не должна выбираться, получено: ' || coalesce(v_selected::text, 'ничего')
    );

    -- ── Второй вопрос: номер хода растёт, попытки копятся ─────────────────
    SELECT opened.id, opened.turn INTO v_id, v_turn
    FROM sa_open_question(v_active, 'Активная сделка', 'active', v_manager, 'Уточните сроки') AS opened;

    PERFORM pg_temp.assert(v_turn = 2, 'второй ход имеет номер 2, получено: ' || v_turn);
    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_active;
    PERFORM pg_temp.assert(v_state.attempts = 2, 'попытки копятся по сделке');

    -- ── Ответ получен и пауза истекла — сделка снова доступна ─────────────
    UPDATE sa_dialog SET answered_at = now() - interval '1 day' WHERE deal_id = v_active;
    UPDATE sa_deal_state SET cooldown_until = now() - interval '1 hour' WHERE deal_id = v_active;

    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_active]);
    PERFORM pg_temp.assert(
        v_selected = ARRAY[v_active]::text[],
        'отвеченный вопрос и истёкшая пауза возвращают сделку в выборку, получено: '
            || coalesce(v_selected::text, 'ничего')
    );

    -- ── Отложенная сделка получает паузу 30 дней ──────────────────────────
    PERFORM sa_open_question(v_deferred, 'Отложенная сделка', 'deferred', v_manager, 'Напомнить о себе');
    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_deferred;
    PERFORM pg_temp.assert(
        v_state.deal_status = 'deferred'
            AND v_state.cooldown_until BETWEEN now() + interval '29 days' AND now() + interval '31 days',
        'пауза отложенной сделки ≈ 30 дней, получено: ' || coalesce(v_state.cooldown_until::text, 'NULL')
    );

    -- ── Неизвестный статус отвергается ограничением ───────────────────────
    BEGIN
        PERFORM sa_open_question('aaaaaaaa-3333-0000-0000-000000000003', 'Странная сделка', 'unknown', v_manager, 'Вопрос');
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: неизвестный статус сделки принят журналом';
    EXCEPTION WHEN check_violation THEN
        NULL;  -- ожидаемо: CHECK по словарю статусов
    END;
END;
$$;

ROLLBACK;

SELECT 'Все проверки миграции 15 пройдены' AS result;
