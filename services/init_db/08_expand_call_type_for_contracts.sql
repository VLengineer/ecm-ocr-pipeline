-- Миграция 08: расширение call_type для договоров.
--
-- Существующий CHECK (см. 05) допускал только три значения. Добавляем два
-- договорных. Правило формирования значения (sync_service):
--     call_type = 'fill_rag_' || doc_kind
--
-- ВАЖНО про идемпотентность: старый CHECK навешен под именем task_call_type_check.
-- Повторный запуск миграции не должен создать второе ограничение или упасть,
-- поэтому сначала DROP IF EXISTS по имени, затем ADD.
--
-- Длина самого длинного значения 'fill_rag_outgoing_correspondence' = 35,
-- 'fill_rag_outgoing_contract' = 26 — колонка VARCHAR(50) достаточно
-- (см. 06_expand_call_type_length.sql).
--
-- См. services/docs/SYNC_CONTRACT.md, §4.

-- Подстраховка: колонка должна быть достаточно широкой для новых значений.
ALTER TABLE task ALTER COLUMN call_type TYPE VARCHAR(50);

ALTER TABLE task DROP CONSTRAINT IF EXISTS task_call_type_check;

ALTER TABLE task ADD CONSTRAINT task_call_type_check
    CHECK (call_type IN (
        'ocr',
        'fill_rag',
        'fill_rag_incoming_correspondence',
        'fill_rag_outgoing_correspondence',
        'fill_rag_incoming_contract',
        'fill_rag_outgoing_contract'
    ));

COMMENT ON COLUMN task.call_type IS
    'Тип задачи: ocr | fill_rag_<doc_kind>, где doc_kind ∈ {incoming_correspondence, outgoing_correspondence, incoming_contract, outgoing_contract}';
