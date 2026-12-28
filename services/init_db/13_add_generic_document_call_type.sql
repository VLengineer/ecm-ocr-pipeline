-- Миграция 13: расширение call_type для произвольных документов (generic_document).
--
-- Приложение ELMA `contract_management/generic_document` индексируется
-- автоматически наравне с письмами и договорами (SYNC_CONTRACT.md §1, §4).
-- Правило формирования значения (sync_service):
--     call_type = 'fill_rag_' || doc_kind
-- то есть для generic_document: 'fill_rag_generic_document' (длина 26,
-- колонка VARCHAR(50) достаточно — см. 06_expand_call_type_length.sql).
--
-- ВАЖНО про идемпотентность: старый CHECK навешен под именем
-- task_call_type_check (см. 05 и 08). Повторный запуск не должен создать
-- второе ограничение или упасть: сначала DROP IF EXISTS по имени, затем ADD.
-- Список значений включает ВСЕ ранее действовавшие (включая легаси 'fill_rag',
-- он остался в БД после миграции 05), чтобы ничего не сломать.

ALTER TABLE task ALTER COLUMN call_type TYPE VARCHAR(50);

ALTER TABLE task DROP CONSTRAINT IF EXISTS task_call_type_check;

ALTER TABLE task ADD CONSTRAINT task_call_type_check
    CHECK (call_type IN (
        'ocr',
        'fill_rag',
        'fill_rag_incoming_correspondence',
        'fill_rag_outgoing_correspondence',
        'fill_rag_incoming_contract',
        'fill_rag_outgoing_contract',
        'fill_rag_generic_document'
    ));

COMMENT ON COLUMN task.call_type IS
    'Тип задачи: ocr | fill_rag_<doc_kind>, где doc_kind ∈ {incoming_correspondence, outgoing_correspondence, incoming_contract, outgoing_contract, generic_document}';

COMMENT ON COLUMN document_index_journal.doc_kind IS
    'Тип документа: incoming_correspondence | outgoing_correspondence | incoming_contract | outgoing_contract | generic_document';
