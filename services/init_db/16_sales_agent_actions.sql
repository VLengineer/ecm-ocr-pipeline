-- Миграция 16: действия по исходу ответа менеджера.
--
-- До этой миграции журнал умел только «запомнить ответ». Теперь он же решает,
-- что из ответа следует: какой процесс взаимодействия запустить, каким должен
-- стать признак «Отложен», когда по сделке можно спрашивать снова и сколько
-- держать паузу. Правила собраны здесь, а не в выражениях на холсте n8n,
-- потому что это доменные правила (SALES_AGENT_CONTRACT.md, §4).
--
-- Что добавляется:
--   1. sa_dialog получает поля решения — тип взаимодействия, дату, следующий шаг,
--      признак закрытия и отметку о напоминании. Раньше всё это лежало только
--      внутри ai_payload, то есть его нельзя было ни отфильтровать, ни проиндексировать.
--   2. sa_action_log получает состояние действия, чтобы «заявлено» не значило
--      «выполнено», и упавшее действие было видно оператору.
--   3. sa_filter_selectable: закрытый без ответа вопрос больше не считается открытым.
--      Без этого закрытие вопроса не возвращало сделку в выборку.
--   4. sa_process_for / sa_target_status / sa_next_contact_at — сопоставление
--      «исход → действие» в одном месте (таблица §4 контракта).
--   5. sa_config / sa_effective_executor — единственное место, где задан
--      перехват исполнителя на время приёмки. Раньше он жил параметром узла
--      в одном воркфлоу; чтобы второй воркфлоу не завёл свою копию, значение
--      переехало в базу.
--   6. sa_decide_outcome — единственная точка, где ответ превращается в решение:
--      запись в журнал и пересчёт состояния сделки одной транзакцией.
--   7. sa_claim_action / sa_finish_action — идемпотентность внешних действий.
--   8. sa_attach_question — запись task_id и instance_id запущенного процесса:
--      без них ветка «не ответил» не знает, какой экземпляр прерывать.
--   9. sa_begin_run / sa_finish_run — журнал запусков (sa_run до этого пустовал).
--  10. sa_due_followups / sa_mark_reminded / sa_close_question — ветка
--      «менеджер не ответил»: одно напоминание, затем закрытие вопроса.
--
-- Идемпотентность: только ADD COLUMN IF NOT EXISTS, CREATE OR REPLACE и
-- DROP CONSTRAINT IF EXISTS. Повторный прогон миграции ничего не ломает.

-- ── 1. Поля решения в ходе диалога ────────────────────────────────────────
ALTER TABLE sa_dialog
    ADD COLUMN IF NOT EXISTS interaction_type varchar(16),
    ADD COLUMN IF NOT EXISTS plan_date        date,
    ADD COLUMN IF NOT EXISTS next_step        text,
    ADD COLUMN IF NOT EXISTS closed_at        timestamptz,
    ADD COLUMN IF NOT EXISTS reminded_at      timestamptz;

-- Словарь типов взаимодействия тот же, что у исходов: база — последний рубеж.
ALTER TABLE sa_dialog DROP CONSTRAINT IF EXISTS sa_dialog_interaction_type_check;
ALTER TABLE sa_dialog ADD CONSTRAINT sa_dialog_interaction_type_check
    CHECK (interaction_type IS NULL
           OR interaction_type IN ('call', 'meeting', 'letter', 'webinar'));

-- Вопрос, закрытый без ответа, — не «отвеченный»: answer_text остаётся пустым,
-- поэтому признак закрытия хранится отдельно, а не выводится из answered_at.
CREATE INDEX IF NOT EXISTS ix_sa_dialog_open
    ON sa_dialog (asked_at)
    WHERE answered_at IS NULL AND closed_at IS NULL;

-- ── 2. Состояния внешних действий ─────────────────────────────────────────
-- state нужен, чтобы отличать «действие ещё не делали» от «делали и получилось»
-- и от «делали и упало». Без него запись в sa_action_log навсегда блокировала бы
-- повторную попытку: ключ идемпотентности уникален.
ALTER TABLE sa_action_log
    ADD COLUMN IF NOT EXISTS state       varchar(12) NOT NULL DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS error       text,
    ADD COLUMN IF NOT EXISTS finished_at timestamptz;

ALTER TABLE sa_action_log DROP CONSTRAINT IF EXISTS sa_action_log_state_check;
ALTER TABLE sa_action_log ADD CONSTRAINT sa_action_log_state_check
    CHECK (state IN ('pending', 'done', 'failed'));

-- ── 3. Сделка с закрытым вопросом снова доступна к отбору ─────────────────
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
                     AND dialog.closed_at   IS NULL
               )
           AND (state.next_contact_at IS NULL OR state.next_contact_at <= p_now)
           AND (state.cooldown_until  IS NULL OR state.cooldown_until  <= p_now));
$$;

COMMENT ON FUNCTION sa_filter_selectable(text[], timestamptz) IS
    'Сделки, которые можно спрашивать: нет открытого хода диалога (ни отвеченного, '
    'ни закрытого), наступила дата контакта, истекла пауза (SALES_AGENT_CONTRACT.md, §5).';

-- ── 4. Сопоставление «исход → действие» ───────────────────────────────────
-- Таблица §4 контракта целиком и в одном месте. Исходы done и planned идут в
-- процесс названного типа взаимодействия; wait — в задачу-напоминание; если тип
-- взаимодействия модель не назвала, остаётся та же нейтральная задача, потому
-- что придумывать за менеджера звонок или встречу нельзя.
CREATE OR REPLACE FUNCTION sa_process_for(
    p_outcome          text,
    p_interaction_type text
)
RETURNS text
LANGUAGE sql IMMUTABLE
AS $$
    SELECT CASE
               WHEN p_outcome = 'wait' THEN '_crm_task_quest'
               WHEN p_interaction_type IN ('call', 'meeting', 'letter', 'webinar')
                    THEN '_' || p_interaction_type
               ELSE '_crm_task_quest'
           END;
$$;

COMMENT ON FUNCTION sa_process_for(text, text) IS
    'Код процесса ELMA для исхода: wait — задача-напоминание, done/planned — '
    'процесс названного типа взаимодействия. Единственное место сопоставления '
    '(SALES_AGENT_CONTRACT.md, §4).';

-- Каким становится признак «Отложен»: ждать — отложена, взаимодействие
-- состоялось или запланировано — сделка снова активна.
CREATE OR REPLACE FUNCTION sa_target_status(p_outcome text)
RETURNS text
LANGUAGE sql IMMUTABLE
AS $$
    SELECT CASE WHEN p_outcome = 'wait' THEN 'deferred' ELSE 'active' END;
$$;

COMMENT ON FUNCTION sa_target_status(text) IS
    'Признак сделки после ответа: wait → deferred, done/planned → active '
    '(SALES_AGENT_CONTRACT.md, §3.4 и §4).';

-- Дата, раньше которой по сделке спрашивать нельзя.
--   planned / wait — названная дата, 09:00 по Москве (начало рабочего дня);
--   done          — ограничения нет: взаимодействие уже состоялось;
--   дата не названа — ограничения нет, работает только пауза.
CREATE OR REPLACE FUNCTION sa_next_contact_at(
    p_outcome    text,
    p_plan_date  date
)
RETURNS timestamptz
LANGUAGE sql IMMUTABLE
AS $$
    SELECT CASE
               WHEN p_plan_date IS NULL      THEN NULL
               WHEN p_outcome = 'done'       THEN NULL
               ELSE ((p_plan_date + time '09:00') AT TIME ZONE 'Europe/Moscow')
           END;
$$;

COMMENT ON FUNCTION sa_next_contact_at(text, date) IS
    'Ближайшая дата, с которой по сделке можно спрашивать снова. planned/wait — '
    'названная дата в 09:00 МСК, done — без ограничения (SALES_AGENT_CONTRACT.md, §5).';

-- Разбор даты из ответа менеджера. Модель возвращает строку, и строка бывает
-- какой угодно: «завтра», «31.02», пусто. Приведение `::date` на такой строке
-- роняет запрос, а запрос роняет ответ вебхука — при том что ответ менеджера
-- уже получен и терять его нельзя. Ошибка разбора даты не должна стоить
-- разговора с менеджером: непонятная дата означает «дата не названа».
CREATE OR REPLACE FUNCTION sa_parse_date(p_text text)
RETURNS date
LANGUAGE plpgsql IMMUTABLE
AS $$
BEGIN
    IF p_text IS NULL OR btrim(p_text) = '' THEN
        RETURN NULL;
    END IF;
    RETURN btrim(p_text)::date;
EXCEPTION WHEN others THEN
    RETURN NULL;
END;
$$;

COMMENT ON FUNCTION sa_parse_date(text) IS
    'Дата из свободного текста или NULL, если разобрать не удалось. Единственное '
    'место, где ответ модели превращается в дату (SALES_AGENT_CONTRACT.md, §7).';

-- ── 5. Настройки контура ─────────────────────────────────────────────────
-- Первое и пока единственное значение — перехват исполнителя на время приёмки.
-- Зачем в базе, а не в узле n8n: задач касаются два воркфлоу (постановка вопроса
-- и обработка ответа), и два экземпляра настройки разошлись бы — на тест-контуре
-- это означает задачу живому человеку.
CREATE TABLE IF NOT EXISTS sa_config (
    key        text PRIMARY KEY,
    value      text,
    note       text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE sa_config IS
    'Настройки контура агента. Значение test_executor_id — только для приёмки: '
    'пока оно заполнено, все задачи адресуются этому пользователю, а не владельцу '
    'сделки. Перед боевым запуском строку нужно удалить (SALES_AGENT_CONTRACT.md, §9).';

CREATE OR REPLACE FUNCTION sa_config_value(p_key text)
RETURNS text
LANGUAGE sql STABLE
AS $$
    SELECT value FROM sa_config WHERE key = p_key;
$$;

COMMENT ON FUNCTION sa_config_value(text) IS
    'Значение настройки контура или NULL, если она не задана (SALES_AGENT_CONTRACT.md, §9).';

-- Кому адресуется задача. Пустой перехват означает владельца сделки — это и есть
-- боевое поведение, поэтому функция не падает без настройки, а возвращает менеджера.
CREATE OR REPLACE FUNCTION sa_effective_executor(p_manager_id uuid)
RETURNS uuid
LANGUAGE sql STABLE
AS $$
    SELECT coalesce(
        nullif(btrim(coalesce(sa_config_value('test_executor_id'), '')), '')::uuid,
        p_manager_id
    );
$$;

COMMENT ON FUNCTION sa_effective_executor(uuid) IS
    'Исполнитель задачи: перехват test_executor_id на время приёмки, иначе владелец '
    'сделки. Единственное место, где учитывается перехват (SALES_AGENT_CONTRACT.md, §9).';

-- Значение перехвата НЕ засевается миграцией: её гоняют оба контура, а dev-GUID
-- на боевом недействителен. На dev выполняется отдельно:
--   INSERT INTO sa_config (key, value, note)
--   VALUES ('test_executor_id', '<uuid>', 'приёмка на dev')
--   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;

-- ── 6. Ответ → решение ────────────────────────────────────────────────────
-- Одна функция делает всё, что должно произойти при разобранном ответе:
--   * помечает ход диалога отвеченным и закрытым (пустой ответ не проходит);
--   * пересчитывает состояние сделки — статус, дату контакта, паузу;
--   * сообщает вызывающему, какой процесс запускать и с какими датами.
--
-- is_new = false означает «этот ход уже обрабатывали»: повторный вызов (например,
-- повтор скрипта ELMA) не должен ни менять состояние, ни запускать вторую задачу.
--
-- Приём: Postgres не меняет тип возврата через CREATE OR REPLACE, а функция
-- возвращает набор полей — поэтому старая версия снимается. Зависимостей у неё
-- нет (n8n вызывает её по имени), DROP безопасен.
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
           -- Срок задачи в ELMA: дата контакта, если она есть, иначе три дня —
           -- столько же, сколько отводится менеджеру на ответ по вопросу.
           coalesce(v_next, now() + interval '3 days'),
           v_next,
           v_new;
END;
$$;

COMMENT ON FUNCTION sa_decide_outcome(uuid, text, text, date, text, jsonb) IS
    'Записывает разобранный ответ и пересчитывает состояние сделки: статус, дату '
    'следующего контакта, паузу. Возвращает код процесса для запуска и даты задачи. '
    'is_new = false — ход уже обрабатывали, действий выполнять не нужно '
    '(SALES_AGENT_CONTRACT.md, §4 и §6).';

-- ── 7. Идемпотентность внешних действий ───────────────────────────────────
-- claim отвечает на вопрос «делать ли действие». true — заявка наша и только что
-- создана, можно вызывать ELMA. false — по этой паре (действие, ход диалога)
-- заявка уже была: значит, либо действие выполнено, либо упало и ждёт оператора.
CREATE OR REPLACE FUNCTION sa_claim_action(
    p_dialog_id uuid,
    p_action    text,
    p_payload   jsonb DEFAULT '{}'::jsonb
)
RETURNS boolean
LANGUAGE plpgsql
AS $$
DECLARE
    v_deal_id text;
BEGIN
    SELECT deal_id INTO v_deal_id FROM sa_dialog WHERE id = p_dialog_id;
    IF v_deal_id IS NULL THEN
        RETURN false;
    END IF;

    INSERT INTO sa_action_log (dialog_id, deal_id, action, idempotency_key, payload)
    VALUES (p_dialog_id, v_deal_id, p_action,
            p_action || ':' || p_dialog_id::text, p_payload)
    ON CONFLICT (idempotency_key) DO NOTHING;

    RETURN FOUND;
END;
$$;

COMMENT ON FUNCTION sa_claim_action(uuid, text, jsonb) IS
    'Заявляет внешнее действие. true — заявка создана, действие нужно выполнить; '
    'false — действие по этому ходу диалога уже заявлено (SALES_AGENT_CONTRACT.md, §6).';

-- Отметка результата. Отдельная функция, а не UPDATE в n8n: состояние заявки —
-- часть контракта журнала, и менять его мимо неё нельзя.
CREATE OR REPLACE FUNCTION sa_finish_action(
    p_dialog_id uuid,
    p_action    text,
    p_state     text,
    p_elma_ref  text  DEFAULT NULL,
    p_error     text  DEFAULT NULL,
    p_payload   jsonb DEFAULT NULL
)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE sa_action_log AS log
       SET state       = p_state,
           elma_ref    = coalesce(p_elma_ref, log.elma_ref),
           error       = p_error,
           payload     = coalesce(p_payload, log.payload),
           finished_at = now()
     WHERE log.idempotency_key = p_action || ':' || p_dialog_id::text;
$$;

COMMENT ON FUNCTION sa_finish_action(uuid, text, text, text, text, jsonb) IS
    'Отмечает результат внешнего действия: done или failed с текстом ошибки '
    '(SALES_AGENT_CONTRACT.md, §6).';

-- ── 8. Привязка запущенного процесса к ходу диалога ───────────────────────
CREATE OR REPLACE FUNCTION sa_attach_question(
    p_dialog_id   uuid,
    p_task_id     text DEFAULT NULL,
    p_instance_id text DEFAULT NULL
)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE sa_dialog AS dialog
       SET task_id     = coalesce(p_task_id, dialog.task_id),
           instance_id = coalesce(p_instance_id, dialog.instance_id)
     WHERE dialog.id = p_dialog_id;
$$;

COMMENT ON FUNCTION sa_attach_question(uuid, text, text) IS
    'Записывает задачу и экземпляр процесса, созданные под вопрос. Нужны ветке '
    '«менеджер не ответил»: без них нечего прерывать (SALES_AGENT_CONTRACT.md, §7).';

-- ── 9. Журнал запусков ────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION sa_begin_run(p_kind text)
RETURNS uuid
LANGUAGE sql
AS $$
    INSERT INTO sa_run (kind) VALUES (p_kind) RETURNING id;
$$;

COMMENT ON FUNCTION sa_begin_run(text) IS
    'Открывает запуск обработки: daily — активные сделки, weekly — отложенные, '
    'manual — ручной прогон (SALES_AGENT_CONTRACT.md, §4 и §6).';

CREATE OR REPLACE FUNCTION sa_finish_run(
    p_run_id   uuid,
    p_state    text,
    p_selected integer DEFAULT NULL,
    p_error    text    DEFAULT NULL
)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE sa_run
       SET state          = p_state,
           finished_at    = now(),
           selected_count = coalesce(p_selected, selected_count),
           error          = p_error
     WHERE id = p_run_id;
$$;

COMMENT ON FUNCTION sa_finish_run(uuid, text, integer, text) IS
    'Закрывает запуск: completed или failed, с числом реально взятых в работу сделок '
    '(SALES_AGENT_CONTRACT.md, §7).';

-- ── 10. Ветка «менеджер не ответил» ────────────────────────────────────────
-- Одно напоминание, затем закрытие вопроса и возврат сделки в выборку.
-- Пороги — параметры: значения меняются здесь, а не в расписании n8n.
CREATE OR REPLACE FUNCTION sa_due_followups(
    p_remind_after interval    DEFAULT '3 days',
    p_close_after  interval    DEFAULT '7 days',
    p_now          timestamptz DEFAULT now()
)
RETURNS TABLE (
    dialog_id   uuid,
    deal_id     text,
    deal_name   text,
    manager_id  uuid,
    task_id     text,
    instance_id text,
    asked_at    timestamptz,
    age         interval,
    action      text
)
LANGUAGE sql STABLE
AS $$
    SELECT dialog.id,
           dialog.deal_id,
           coalesce(state.deal_name, ''),
           state.manager_id,
           dialog.task_id,
           dialog.instance_id,
           dialog.asked_at,
           p_now - dialog.asked_at,
           CASE WHEN dialog.asked_at <= p_now - p_close_after THEN 'close'
                ELSE 'remind'
           END
    FROM sa_dialog AS dialog
    JOIN sa_deal_state AS state ON state.deal_id = dialog.deal_id
    WHERE dialog.answered_at IS NULL
      AND dialog.closed_at   IS NULL
      AND dialog.asked_at    <= p_now - p_remind_after
      -- Напоминание отправляется один раз: второй раз — уже закрытие.
      AND (dialog.asked_at <= p_now - p_close_after OR dialog.reminded_at IS NULL)
    ORDER BY dialog.asked_at;
$$;

COMMENT ON FUNCTION sa_due_followups(interval, interval, timestamptz) IS
    'Отвеченные-и-забытые вопросы: action = remind, если ответа нет больше '
    'p_remind_after и напоминания ещё не было; action = close, если прошло больше '
    'p_close_after (SALES_AGENT_CONTRACT.md, §7).';

CREATE OR REPLACE FUNCTION sa_mark_reminded(p_dialog_id uuid)
RETURNS void
LANGUAGE sql
AS $$
    UPDATE sa_dialog
       SET reminded_at = now()
     WHERE id = p_dialog_id
       AND reminded_at IS NULL;
$$;

COMMENT ON FUNCTION sa_mark_reminded(uuid) IS
    'Отмечает отправленное напоминание — второе по тому же ходу не уходит '
    '(SALES_AGENT_CONTRACT.md, §7).';

-- Закрытие вопроса без ответа: ход помечается закрытым (answered_at остаётся
-- пустым — ответа не было), сделка возвращается в выборку. Экземпляр процесса
-- возвращается вызывающему: его нужно прерывать, иначе задача останется висеть.
CREATE OR REPLACE FUNCTION sa_close_question(
    p_dialog_id uuid,
    p_reason    text DEFAULT 'no_answer'
)
RETURNS TABLE (deal_id text, instance_id text)
LANGUAGE plpgsql
AS $$
DECLARE
    v_deal_id     text;
    v_instance_id text;
BEGIN
    UPDATE sa_dialog AS dialog
       SET closed_at  = now(),
           ai_payload = coalesce(dialog.ai_payload, '{}'::jsonb)
                        || jsonb_build_object('closed_reason', p_reason,
                                              'closed_at', now())
     WHERE dialog.id = p_dialog_id
       AND dialog.answered_at IS NULL
       AND dialog.closed_at   IS NULL
    RETURNING dialog.deal_id, dialog.instance_id INTO v_deal_id, v_instance_id;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    -- Дата контакта снимается, пауза обнуляется: сделка сразу возвращается
    -- в выборку следующего запуска.
    UPDATE sa_deal_state AS state
       SET next_contact_at = NULL,
           cooldown_until  = now(),
           updated_at      = now()
     WHERE state.deal_id = v_deal_id;

    RETURN QUERY SELECT v_deal_id, v_instance_id;
END;
$$;

COMMENT ON FUNCTION sa_close_question(uuid, text) IS
    'Закрывает вопрос без ответа и возвращает сделку в выборку. answered_at не '
    'заполняется: ответа не было. Возвращает экземпляр процесса для прерывания '
    '(SALES_AGENT_CONTRACT.md, §7).';

