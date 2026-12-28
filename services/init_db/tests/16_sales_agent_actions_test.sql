-- Тесты действий по исходу (миграция 16).
--
-- Запуск (dev): psql -h 127.0.0.1 -p 9001 -U <user> -d <db> \
--                   -v ON_ERROR_STOP=1 -f 16_sales_agent_actions_test.sql
--
-- Транзакция с ROLLBACK, как в тестах 13–15. Проверяются только правила: ни один
-- вызов не уходит в ELMA — внешние действия заявляются через sa_claim_action.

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
    v_planned  text := 'bbbbbbbb-1111-0000-0000-000000000001';
    v_wait     text := 'bbbbbbbb-2222-0000-0000-000000000002';
    v_done     text := 'bbbbbbbb-3333-0000-0000-000000000003';
    v_late     text := 'bbbbbbbb-4444-0000-0000-000000000004';
    v_dialog   uuid;
    v_manager  uuid := '22222222-2222-2222-2222-222222222222';
    v_decision RECORD;
    v_state    sa_deal_state%ROWTYPE;
    v_selected text[];
    v_run      uuid;
    v_run_row  sa_run%ROWTYPE;
    v_follow   RECORD;
    v_closed   RECORD;
    v_claimed  boolean;
BEGIN
    -- ── 1. Сопоставление «исход → действие» описано в одном месте ──────────
    PERFORM pg_temp.assert(sa_process_for('planned', 'meeting') = '_meeting',
                           'planned + встреча → процесс _meeting');
    PERFORM pg_temp.assert(sa_process_for('done', 'call') = '_call',
                           'done + звонок → процесс _call');
    PERFORM pg_temp.assert(sa_process_for('wait', 'meeting') = '_crm_task_quest',
                           'wait идёт в задачу-напоминание, а не во встречу');
    PERFORM pg_temp.assert(sa_process_for('planned', '') = '_crm_task_quest',
                           'исход без названного типа взаимодействия → нейтральная задача');
    PERFORM pg_temp.assert(sa_process_for('planned', NULL) = '_crm_task_quest',
                           'NULL вместо типа взаимодействия не должен ронять выбор процесса');

    PERFORM pg_temp.assert(sa_target_status('wait') = 'deferred', 'wait → Отложена');
    PERFORM pg_temp.assert(sa_target_status('planned') = 'active', 'planned → Активна');
    PERFORM pg_temp.assert(sa_target_status('done') = 'active', 'done → Активна');

    -- ── 2. Дата следующего контакта ────────────────────────────────────────
    -- Разбор даты из свободного текста: непонятная дата — это «дата не названа»,
    -- а не упавший запрос. Приведение ::date на «завтра» или «31.02» роняет
    -- запрос, и вместе с ним теряется уже полученный ответ менеджера.
    PERFORM pg_temp.assert(sa_parse_date('2027-01-15') = DATE '2027-01-15',
                           'корректная дата разбирается');
    PERFORM pg_temp.assert(sa_parse_date(' 2027-01-15 ') = DATE '2027-01-15',
                           'пробелы вокруг даты не мешают');
    PERFORM pg_temp.assert(sa_parse_date('') IS NULL, 'пустая строка — дата не названа');
    PERFORM pg_temp.assert(sa_parse_date(NULL) IS NULL, 'NULL — дата не названа');
    PERFORM pg_temp.assert(sa_parse_date('завтра') IS NULL,
                           'словесная дата не роняет разбор');
    PERFORM pg_temp.assert(sa_parse_date('2026-02-31') IS NULL,
                           'несуществующая дата не роняет разбор');
    PERFORM pg_temp.assert(sa_parse_date('31.12.2026') IS NULL,
                           'формат ДД.ММ.ГГГГ от модели не принимается как дата');

    PERFORM pg_temp.assert(
        sa_next_contact_at('planned', DATE '2027-01-15')
            = (TIMESTAMP '2027-01-15 09:00' AT TIME ZONE 'Europe/Moscow'),
        'названная дата превращается в 09:00 по Москве, получено: '
            || coalesce(sa_next_contact_at('planned', DATE '2027-01-15')::text, 'NULL')
    );
    PERFORM pg_temp.assert(sa_next_contact_at('done', DATE '2026-12-01') IS NULL,
                           'состоявшееся взаимодействие не задаёт дату контакта');
    PERFORM pg_temp.assert(sa_next_contact_at('planned', NULL) IS NULL,
                           'неназванная дата не задаёт дату контакта');

    -- ── 3. planned: решение, пауза, даты ───────────────────────────────────
    SELECT opened.id INTO v_dialog
    FROM sa_open_question(v_planned, 'Сделка с планом', 'active', v_manager, 'Что дальше?') AS opened;

    SELECT * INTO v_decision
    FROM sa_decide_outcome(v_dialog, 'planned', 'meeting', DATE '2027-01-15', 'Согласовать ТЗ');

    PERFORM pg_temp.assert(v_decision.is_new, 'первый разбор ответа — is_new');
    PERFORM pg_temp.assert(v_decision.process_code = '_meeting', 'planned → _meeting');
    PERFORM pg_temp.assert(v_decision.target_status = 'active', 'planned оставляет сделку активной');
    PERFORM pg_temp.assert(v_decision.plan_date = DATE '2027-01-15', 'дата плана сохранена');
    PERFORM pg_temp.assert(
        v_decision.due_date = (TIMESTAMP '2027-01-15 09:00' AT TIME ZONE 'Europe/Moscow'),
        'срок задачи совпадает с датой контакта, получено: ' || v_decision.due_date::text
    );
    PERFORM pg_temp.assert(
        v_decision.next_contact_at = (TIMESTAMP '2027-01-15 09:00' AT TIME ZONE 'Europe/Moscow'),
        'дата следующего контакта — названная дата'
    );

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_planned;
    PERFORM pg_temp.assert(v_state.deal_status = 'active', 'состояние сделки стало active');
    PERFORM pg_temp.assert(
        v_state.cooldown_until BETWEEN (TIMESTAMP '2027-01-15 09:00' AT TIME ZONE 'Europe/Moscow') + interval '13 days'
                                   AND (TIMESTAMP '2027-01-15 09:00' AT TIME ZONE 'Europe/Moscow') + interval '15 days',
        'пауза отсчитывается от даты контакта, а не от «сейчас», получено: '
            || coalesce(v_state.cooldown_until::text, 'NULL')
    );

    -- ── 4. Повторный разбор того же ответа ничего не меняет ────────────────
    SELECT * INTO v_decision
    FROM sa_decide_outcome(v_dialog, 'planned', 'meeting', DATE '2027-01-15', 'Согласовать ТЗ');
    PERFORM pg_temp.assert(NOT v_decision.is_new,
                           'повторный разбор того же хода помечен как уже обработанный');

    -- ── 5. wait: сделка отложена и получает паузу 30 дней ──────────────────
    SELECT opened.id INTO v_dialog
    FROM sa_open_question(v_wait, 'Сделка на паузе', 'active', v_manager, 'Когда вернуться?') AS opened;

    SELECT * INTO v_decision
    FROM sa_decide_outcome(v_dialog, 'wait', NULL, DATE '2027-02-01', 'Вернуться после праздников');

    PERFORM pg_temp.assert(v_decision.process_code = '_crm_task_quest',
                           'wait → задача-напоминание');
    PERFORM pg_temp.assert(v_decision.target_status = 'deferred', 'wait откладывает сделку');
    PERFORM pg_temp.assert(
        v_decision.next_contact_at = (TIMESTAMP '2027-02-01 09:00' AT TIME ZONE 'Europe/Moscow'),
        'wait задаёт дату возврата'
    );

    SELECT * INTO v_state FROM sa_deal_state WHERE deal_id = v_wait;
    PERFORM pg_temp.assert(
        v_state.cooldown_until BETWEEN (TIMESTAMP '2027-02-01 09:00' AT TIME ZONE 'Europe/Moscow') + interval '29 days'
                                   AND (TIMESTAMP '2027-02-01 09:00' AT TIME ZONE 'Europe/Moscow') + interval '31 days',
        'у отложенной сделки пауза 30 дней от даты возврата, получено: '
            || coalesce(v_state.cooldown_until::text, 'NULL')
    );

    -- ── 6. done без названного типа: нейтральная задача, дата не задана ────
    SELECT opened.id INTO v_dialog
    FROM sa_open_question(v_done, 'Состоявшийся контакт', 'active', v_manager, 'Что было?') AS opened;

    SELECT * INTO v_decision
    FROM sa_decide_outcome(v_dialog, 'done', '', DATE '2026-12-20', 'Ждём решения клиента');

    PERFORM pg_temp.assert(v_decision.process_code = '_crm_task_quest',
                           'done без типа взаимодействия → нейтральная задача');
    PERFORM pg_temp.assert(v_decision.next_contact_at IS NULL,
                           'состоявшийся контакт не задаёт дату следующего');
    PERFORM pg_temp.assert(
        v_decision.due_date BETWEEN now() + interval '2 days' AND now() + interval '4 days',
        'без даты контакта срок задачи — три дня по умолчанию, получено: ' || v_decision.due_date::text
    );

    -- ── 7. Идемпотентность внешнего действия ──────────────────────────────
    v_claimed := sa_claim_action(v_dialog, 'run_task', '{"process":"_crm_task_quest"}'::jsonb);
    PERFORM pg_temp.assert(v_claimed, 'первая заявка на действие принята');
    v_claimed := sa_claim_action(v_dialog, 'run_task', '{}'::jsonb);
    PERFORM pg_temp.assert(NOT v_claimed, 'повторная заявка на то же действие отклонена');

    PERFORM sa_finish_action(v_dialog, 'run_task', 'done', 'instance-1', NULL, NULL);
    PERFORM pg_temp.assert(
        (SELECT state FROM sa_action_log WHERE idempotency_key = 'run_task:' || v_dialog::text) = 'done',
        'результат действия записан'
    );
    PERFORM pg_temp.assert(
        (SELECT elma_ref FROM sa_action_log WHERE idempotency_key = 'run_task:' || v_dialog::text) = 'instance-1',
        'ссылка на объект ELMA записана'
    );

    -- ── 8. Привязка процесса к ходу диалога ───────────────────────────────
    PERFORM sa_attach_question(v_dialog, 'task-9', 'instance-9');
    PERFORM pg_temp.assert(
        (SELECT task_id = 'task-9' AND instance_id = 'instance-9' FROM sa_dialog WHERE id = v_dialog),
        'задача и экземпляр записаны в ход диалога'
    );

    -- ── 9. Закрытый без ответа вопрос возвращает сделку в выборку ─────────
    SELECT opened.id INTO v_dialog
    FROM sa_open_question(v_late, 'Сделка без ответа', 'active', v_manager, 'Есть контакт?') AS opened;

    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_late]);
    PERFORM pg_temp.assert(v_selected IS NULL, 'с открытым вопросом сделка не выбирается');

    SELECT * INTO v_closed FROM sa_close_question(v_dialog, 'no_answer');
    PERFORM pg_temp.assert(v_closed.deal_id = v_late, 'закрытие возвращает сделку');

    PERFORM pg_temp.assert(
        (SELECT answered_at IS NULL AND closed_at IS NOT NULL FROM sa_dialog WHERE id = v_dialog),
        'закрытый вопрос не считается отвеченным'
    );
    SELECT array_agg(deal_id) INTO v_selected FROM sa_filter_selectable(ARRAY[v_late]);
    PERFORM pg_temp.assert(
        v_selected = ARRAY[v_late]::text[],
        'закрытый вопрос возвращает сделку в выборку, получено: ' || coalesce(v_selected::text, 'ничего')
    );
    -- Повторное закрытие — no-op, а не повторный возврат сделки.
    SELECT * INTO v_closed FROM sa_close_question(v_dialog, 'no_answer');
    PERFORM pg_temp.assert(v_closed.deal_id IS NULL, 'повторное закрытие ничего не делает');

    -- ── 10. Просрочка: сначала напоминание, потом закрытие ────────────────
    SELECT opened.id INTO v_dialog
    FROM sa_open_question('bbbbbbbb-5555-0000-0000-000000000005', 'Забытая сделка',
                           'active', v_manager, 'Ну как?') AS opened;

    PERFORM pg_temp.assert(
        NOT EXISTS (SELECT 1 FROM sa_due_followups('3 days', '7 days', now())
                    WHERE dialog_id = v_dialog),
        'свежий вопрос не попадает в напоминания'
    );

    PERFORM pg_temp.assert(
        (SELECT action FROM sa_due_followups('3 days', '7 days', now() + interval '4 days')
          WHERE dialog_id = v_dialog) = 'remind',
        'через четыре дня вопрос попадает в напоминания'
    );

    PERFORM sa_mark_reminded(v_dialog);
    PERFORM pg_temp.assert(
        NOT EXISTS (SELECT 1 FROM sa_due_followups('3 days', '7 days', now() + interval '5 days')
                    WHERE dialog_id = v_dialog),
        'второе напоминание по тому же вопросу не отправляется'
    );

    PERFORM pg_temp.assert(
        (SELECT action FROM sa_due_followups('3 days', '7 days', now() + interval '8 days')
          WHERE dialog_id = v_dialog) = 'close',
        'через восемь дней вопрос закрывается'
    );

    -- ── 11. Журнал запусков ───────────────────────────────────────────────
    v_run := sa_begin_run('daily');
    PERFORM pg_temp.assert(v_run IS NOT NULL, 'запуск открывается');
    PERFORM sa_finish_run(v_run, 'completed', 3, NULL);
    SELECT * INTO v_run_row FROM sa_run WHERE id = v_run;
    PERFORM pg_temp.assert(
        v_run_row.state = 'completed' AND v_run_row.selected_count = 3
            AND v_run_row.finished_at IS NOT NULL,
        'запуск закрыт с числом взятых сделок'
    );

    -- ── 12. Словарь типов взаимодействия охраняется ограничением ──────────
    BEGIN
        INSERT INTO sa_dialog (deal_id, turn, question_text, interaction_type)
        VALUES (v_planned, 99, 'Битый тип', 'sms');
        RAISE EXCEPTION 'ТЕСТ НЕ ПРОЙДЕН: неизвестный тип взаимодействия принят журналом';
    EXCEPTION WHEN check_violation THEN
        NULL;  -- ожидаемо
    END;

    -- ── 13. Перехват исполнителя на время приёмки ─────────────────────────
    -- Без настройки задача идёт владельцу сделки — это боевое поведение.
    DELETE FROM sa_config WHERE key = 'test_executor_id';
    PERFORM pg_temp.assert(sa_effective_executor(v_manager) = v_manager,
                           'без перехвата исполнитель — владелец сделки');

    -- С настройкой — указанному пользователю, и тем же в решении по ответу.
    INSERT INTO sa_config (key, value, note)
    VALUES ('test_executor_id', '33333333-3333-3333-3333-333333333333', 'тест')
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;

    PERFORM pg_temp.assert(
        sa_effective_executor(v_manager) = '33333333-3333-3333-3333-333333333333'::uuid,
        'перехват подменяет исполнителя'
    );

    SELECT opened.id INTO v_dialog
    FROM sa_open_question('bbbbbbbb-6666-0000-0000-000000000006', 'Сделка под перехватом',
                           'active', v_manager, 'Ну что там?') AS opened;

    SELECT * INTO v_decision
    FROM sa_decide_outcome(v_dialog, 'done', 'call', DATE '2026-12-20', 'Ждём ответа');

    PERFORM pg_temp.assert(v_decision.manager_id = v_manager,
                           'владелец сделки в решении не подменяется');
    PERFORM pg_temp.assert(
        v_decision.executor_id = '33333333-3333-3333-3333-333333333333'::uuid,
        'исполнитель задачи берётся из перехвата'
    );

    DELETE FROM sa_config WHERE key = 'test_executor_id';
END;
$$;

ROLLBACK;

SELECT 'Все проверки миграции 16 пройдены' AS result;
