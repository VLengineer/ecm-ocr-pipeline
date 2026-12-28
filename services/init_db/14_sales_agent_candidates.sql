-- Миграция 14: отбор кандидатов для вопроса ИИ.
--
-- Зачем отдельная функция. Правило «кого можно спрашивать» состоит из двух
-- частей: ответственный входит в группу продаж и не действует пауза/открытый
-- вопрос. Первую часть нельзя выразить фильтром ELMA (поля-пользователи
-- принимают одно значение, не список), поэтому обе части собираются здесь,
-- в одном запросе, а n8n остаётся транспортом.
--
-- Правило паузы НЕ дублируется: функция вызывает sa_filter_selectable, поэтому
-- условия «нет открытого вопроса, наступила дата контакта, истекла пауза»
-- по-прежнему описаны в одном месте (SALES_AGENT_CONTRACT.md, §5).
--
-- Порядок результата — как во входном массиве: он приходит из ELMA уже
-- отсортированным (сначала самые давние сделки), поэтому LIMIT выбирает именно их.

-- Postgres не позволяет менять тип возврата через CREATE OR REPLACE, а функция
-- возвращает сделку целиком, поэтому сначала снимаем старую версию. Зависимостей
-- у неё нет (n8n вызывает её по имени, а не через внешний ключ), поэтому DROP
-- безопасен; IF EXISTS сохраняет идемпотентность повторного запуска.
DROP FUNCTION IF EXISTS sa_select_candidates(jsonb, jsonb, integer, timestamptz);

CREATE OR REPLACE FUNCTION sa_select_candidates(
    p_deals   jsonb,                    -- [{"__id": "...", "_owner": ["uuid"]}, ...] в порядке ELMA
    p_members jsonb,                    -- [{"__id": "uuid"}, ...] состав группы продаж
    p_limit   integer     DEFAULT 5,
    p_now     timestamptz DEFAULT now()
)
RETURNS TABLE (deal jsonb, deal_id text, manager_id uuid)
LANGUAGE sql STABLE
AS $$
    WITH candidates AS (
        SELECT c.deal, c.position
        FROM jsonb_array_elements(p_deals) WITH ORDINALITY AS c(deal, position)
    ),
    managers AS (
        SELECT (m.value ->> '__id')::uuid AS manager_id
        FROM jsonb_array_elements(p_members) AS m(value)
    ),
    -- Сделки, у которых хотя бы один ответственный входит в группу продаж.
    owned AS (
        SELECT c.deal,
               c.deal ->> '__id' AS deal_id,
               owner.value::uuid AS manager_id,
               c.position
        FROM candidates c
        CROSS JOIN LATERAL jsonb_array_elements_text(c.deal -> '_owner') AS owner(value)
        JOIN managers m ON m.manager_id = owner.value::uuid
    ),
    -- Кого можно спрашивать прямо сейчас: правило паузы берём из единственного источника.
    selectable AS (
        SELECT deal_id
        FROM sa_filter_selectable(ARRAY(SELECT o.deal_id FROM owned o), p_now)
    )
    SELECT picked.deal, picked.deal_id, picked.manager_id
    FROM (
        SELECT DISTINCT ON (o.deal_id) o.deal, o.deal_id, o.manager_id, o.position
        FROM owned o
        JOIN selectable s ON s.deal_id = o.deal_id
        ORDER BY o.deal_id, o.position
    ) AS picked
    ORDER BY picked.position, picked.deal_id
    LIMIT p_limit;
$$;

COMMENT ON FUNCTION sa_select_candidates(jsonb, jsonb, integer, timestamptz) IS
    'Сделки, которые можно спросить в этом запуске: ответственный в группе продаж '
    'и нет открытого вопроса/паузы. Сделка возвращается целиком (deal), чтобы '
    'вызывающему не приходилось склеивать её обратно по идентификатору. '
    'Порядок — как во входном массиве (ELMA отдаёт сначала самые давние), затем LIMIT. '
    'См. SALES_AGENT_CONTRACT.md, §5.';
