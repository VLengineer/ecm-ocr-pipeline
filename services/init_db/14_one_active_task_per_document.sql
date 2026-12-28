-- Миграция 14: одна активная задача на документ.
--
-- ЗАЧЕМ
-- -----
-- Загрузка в RAG не должна идти параллельно по одному документу: пока по
-- документу есть незавершённая задача, новая постановка недопустима. До этой
-- миграции защита была только в SQL sync_service (WHERE NOT EXISTS), и при
-- гонке двух постановщиков (sync_service + ручной endpoint ocr_service)
-- появлялись дубли задач, которые воркер отправлял в n8n параллельно.
--
-- Уникальность накрывает ровно «активные» состояния:
--   * waiting, processing — задача в очереди или уже выполняется;
--   * error с next_retry_at IS NOT NULL — воркер сам повторит её по расписанию.
-- Окончательно проваленная задача (error, next_retry_at IS NULL) и completed
-- активными не считаются: документ можно поставить в очередь снова.
--
-- ИДЕМПОТЕНТНОСТЬ
-- ---------------
-- CREATE UNIQUE INDEX IF NOT EXISTS — повторный запуск безопасен.
-- Перед созданием проверяем, что активных дублей нет: если они есть, миграция
-- падает с понятным сообщением и списком документов, а не молча оставляет
-- схему без ограничения. Чинить дубли нужно осознанно (оставить одну задачу).
--
-- См. services/docs/SYNC_CONTRACT.md §2, §7.

BEGIN;

DO $$
DECLARE
    dup_count integer;
    dup_sample text;
BEGIN
    SELECT count(*), LEFT(string_agg(document_id || ' (' || cnt || ')', ', '), 500)
    INTO dup_count, dup_sample
    FROM (
        SELECT document_id, count(*) AS cnt
        FROM task
        WHERE state IN ('waiting', 'processing')
           OR (state = 'error' AND next_retry_at IS NOT NULL)
        GROUP BY document_id
        HAVING count(*) > 1
    ) duplicates;

    IF dup_count > 0 THEN
        RAISE EXCEPTION
            'Нельзя создать ux_task_one_active_per_document: найдено % документ(ов) с несколькими активными задачами: %',
            dup_count, dup_sample;
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_task_one_active_per_document
    ON task (document_id)
    WHERE state IN ('waiting', 'processing')
       OR (state = 'error' AND next_retry_at IS NOT NULL);

COMMENT ON INDEX ux_task_one_active_per_document IS
    'Не более одной активной задачи на документ: waiting, processing или error с next_retry_at';

COMMIT;
