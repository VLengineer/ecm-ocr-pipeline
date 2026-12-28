-- Тесты доменных правил журнала ИИ-агента (миграция 13).
--
-- Запуск (dev): psql -h 127.0.0.1 -p 9001 -U <user> -d <db> \
--                   -v ON_ERROR_STOP=1 -f 13_sales_agent_journal_test.sql
--
-- Файл целиком работает в одной транзакции и заканчивается ROLLBACK: тестовые
-- сделки в журнале не остаются, повторный запуск ничего не накапливает.
-- Любое нарушение ожидания немедленно валит запуск через RAISE EXCEPTION, а не
-- печатает «FAIL» в вывод, который легко не заметить.

BEGIN;

-- Помощник живёт в pg_temp и исчезает вместе с транзакцией.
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

-- ── Фикстуры ──────────────────────────────────────────────────────────────
-- Пять сделок покрывают все ветви правила и один случай «сделки ещё нет в
-- журнале» (его в фикстурах нет намеренно).
--
-- «Есть открытый вопрос» с миграции 15 выводится из журнала, а не из колонки
-- sa_deal_state.open_question_id (колонки больше нет): признак — ход в sa_dialog
-- без ответа и без закрытия. Поэтому сделка open-now получает ещё и ход диалога.
INSERT INTO sa_deal_state (
    deal_id, deal_name, deal_status, manager_id,
    next_contact_at, cooldown_until
) VALUES
    ('open-now',       'Открытый вопрос',    'active',   gen_random_uuid(), NULL,                     NULL),
    ('contact-future', 'Ждём дату контакта', 'deferred', gen_random_uuid(), now() + interval '3 days', NULL),
    ('cooldown-now',   'Идёт пауза',         'active',   gen_random_uuid(), NULL,                      now() + interval '5 days'),
    ('past-both',      'Даты в прошлом',     'deferred', gen_random_uuid(), now() - interval '1 day',  now() - interval '1 hour'),
    ('free',           'Свободна',           'active',   gen_random_uuid(), NULL,                      NULL);

INSERT INTO sa_dialog (deal_id, turn, question_text)
VALUES ('open-now', 1, 'Был ли контакт?');

-- ── 1. Пауза между вопросами ──────────────────────────────────────────────
DO $$
BEGIN
    PERFORM pg_temp.assert(sa_cooldown_interval('active')   = interval '14 days', 'пауза активной сделки — 14 дней');
    PERFORM pg_temp.assert(sa_cooldown_interval('deferred') = interval '30 days', 'пауза отложенной сделки — 30 дней');
    PERFORM pg_temp.assert(sa_cooldown_interval('unknown')  IS NULL,              'неизвестный статус не даёт паузы');
END;
$$;

-- ── 2. Кого можно выбирать повторно ───────────────────────────────────────
DO $$
DECLARE
    selectable text[];
BEGIN
    SELECT array_agg(deal_id ORDER BY deal_id) INTO selectable
    FROM sa_filter_selectable(
        ARRAY['open-now', 'contact-future', 'cooldown-now', 'past-both', 'free', 'unknown-new']::text[]
    );

    PERFORM pg_temp.assert(
        selectable = ARRAY['free', 'past-both', 'unknown-new']::text[],
        'выбираться должны только свободные сделки и сделки без записи в журнале, получено: '
            || coalesce(selectable::text, 'ничего')
    );

    PERFORM pg_temp.assert(
        (SELECT count(*) FROM sa_filter_selectable(ARRAY[]::text[])) = 0,
        'пустой список кандидатов возвращает пустой результат'
    );
END;
$$;

-- ── 3. Ограничения журнала ────────────────────────────────────────────────
DO $$
BEGIN
    INSERT INTO sa_dialog (deal_id, turn, question_text) VALUES ('free', 1, 'Был ли контакт?');

    BEGIN
        INSERT INTO sa_dialog (deal_id, turn, question_text) VALUES ('free', 1, 'Дубль хода');
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: второй ход с тем же номером принят';
    EXCEPTION WHEN unique_violation THEN
        NULL;  -- ожидаемо: UNIQUE (deal_id, turn)
    END;

    BEGIN
        INSERT INTO sa_dialog (deal_id, turn, question_text, outcome)
        VALUES ('free', 2, 'Вопрос', 'перенести');
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: неизвестный исход принят журналом';
    EXCEPTION WHEN check_violation THEN
        NULL;  -- ожидаемо: CHECK по словарю исходов
    END;

    INSERT INTO sa_action_log (deal_id, action, idempotency_key)
    VALUES ('free', 'create_task', 'create_task:test');

    BEGIN
        INSERT INTO sa_action_log (deal_id, action, idempotency_key)
        VALUES ('free', 'create_task', 'create_task:test');
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: повтор действия с тем же ключом принят';
    EXCEPTION WHEN unique_violation THEN
        NULL;  -- ожидаемо: идемпотентность по idempotency_key
    END;
END;
$$;

ROLLBACK;

SELECT 'Все проверки миграции 13 пройдены' AS result;
