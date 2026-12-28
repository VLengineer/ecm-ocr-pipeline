-- Тесты отбора кандидатов (миграция 14).
--
-- Запуск (dev): psql -h 127.0.0.1 -p 9001 -U <user> -d <db> \
--                   -v ON_ERROR_STOP=1 -f 14_sales_agent_candidates_test.sql
--
-- Как и тесты миграции 13: всё в одной транзакции с ROLLBACK в конце, поэтому
-- журнал не засоряется. Любое расхождение с ожиданием валит запуск.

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

-- ── Фикстуры ──────────────────────────────────────────────────────────────
-- Две сделки «заняты» (открытый вопрос и пауза), поэтому их в выборку быть не должно.
INSERT INTO sa_deal_state (deal_id, deal_name, deal_status, manager_id, cooldown_until)
VALUES
    ('aaaaaaaa-0000-0000-0000-000000000002', 'Открытый вопрос', 'active',
     '11111111-1111-1111-1111-111111111111', NULL),
    ('aaaaaaaa-0000-0000-0000-000000000005', 'Идёт пауза', 'deferred',
     '22222222-2222-2222-2222-222222222222', now() + interval '10 days');

-- «Занятость» первой сделки теперь выводится из журнала: есть ход без ответа.
INSERT INTO sa_dialog (deal_id, turn, question_text)
VALUES ('aaaaaaaa-0000-0000-0000-000000000002', 1, 'Был ли контакт с клиентом?');

-- ── Сценарий ──────────────────────────────────────────────────────────────
-- Порядок в массиве = порядок приоритета (ELMA отдаёт сначала самые давние).
-- Ожидаемый результат при лимите 5: [D-old, D-pair] — именно в этом порядке.
DO $$
DECLARE
    members jsonb := '[{"__id":"11111111-1111-1111-1111-111111111111"},{"__id":"22222222-2222-2222-2222-222222222222"}]'::jsonb;
    deals   jsonb := '[
        {"__id":"aaaaaaaa-0000-0000-0000-000000000001","_owner":["11111111-1111-1111-1111-111111111111"],"probe":"kept"},
        {"__id":"aaaaaaaa-0000-0000-0000-000000000002","_owner":["11111111-1111-1111-1111-111111111111"]},
        {"__id":"aaaaaaaa-0000-0000-0000-000000000003","_owner":["33333333-3333-3333-3333-333333333333"]},
        {"__id":"aaaaaaaa-0000-0000-0000-000000000004","_owner":["33333333-3333-3333-3333-333333333333","22222222-2222-2222-2222-222222222222"]},
        {"__id":"aaaaaaaa-0000-0000-0000-000000000005","_owner":["22222222-2222-2222-2222-222222222222"]}
    ]'::jsonb;
    picked text[];
BEGIN
    SELECT array_agg(deal_id) INTO picked FROM sa_select_candidates(deals, members, 5);
    PERFORM pg_temp.assert(
        picked = ARRAY['aaaaaaaa-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000004']::text[],
        'должны остаться только сделки менеджеров группы без паузы и открытого вопроса, получено: '
            || coalesce(picked::text, 'ничего')
    );

    -- Лимит: за один запуск не больше запрошенного числа сделок.
    SELECT array_agg(deal_id) INTO picked FROM sa_select_candidates(deals, members, 1);
    PERFORM pg_temp.assert(
        picked = ARRAY['aaaaaaaa-0000-0000-0000-000000000001']::text[],
        'лимит 1 должен вернуть ровно одну самую давнюю сделку, получено: ' || coalesce(picked::text, 'ничего')
    );

    -- Чужой отдел: в группе только сотрудник, у которого нет сделок в наборе.
    SELECT array_agg(deal_id) INTO picked
    FROM sa_select_candidates(deals, '[{"__id":"99999999-9999-9999-9999-999999999999"}]'::jsonb, 5);
    PERFORM pg_temp.assert(
        picked IS NULL,
        'сделки чужого отдела не должны попадать в выборку, получено: ' || coalesce(picked::text, 'ничего')
    );

    -- Пустой состав группы не должен ронять запрос.
    PERFORM pg_temp.assert(
        (SELECT count(*) FROM sa_select_candidates(deals, '[]'::jsonb, 5)) = 0,
        'пустой состав группы возвращает пустой результат'
    );

    -- Сделка возвращается целиком: вызывающему не нужно склеивать её по идентификатору.
    PERFORM pg_temp.assert(
        NOT EXISTS (
            SELECT 1 FROM sa_select_candidates(deals, members, 5)
            WHERE deal ->> '__id' <> deal_id OR deal IS NULL
        ),
        'в поле deal должна лежать та же сделка, что и в deal_id'
    );
    -- Поля, которые прислал вызывающий, доходят до него без потерь (ниже в фикстуру
    -- добавлен ключ probe, которого ELMA не знает).
    PERFORM pg_temp.assert(
        (SELECT deal ->> 'probe' FROM sa_select_candidates(deals, members, 5)
         WHERE deal_id = 'aaaaaaaa-0000-0000-0000-000000000001') = 'kept',
        'незнакомые поля сделки должны доходить до вызывающего без потерь'
    );
END;
$$;

ROLLBACK;

SELECT 'Все проверки миграции 14 пройдены' AS result;
