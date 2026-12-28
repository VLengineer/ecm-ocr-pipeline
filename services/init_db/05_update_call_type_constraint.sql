-- Миграция: обновление ограничения CHECK для call_type
-- Добавляет поддержку типов fill_rag_incoming_correspondence и fill_rag_outgoing_correspondence

-- Удаляем старое ограничение
ALTER TABLE task DROP CONSTRAINT IF EXISTS task_call_type_check;

-- Добавляем новое ограничение с расширенным списком типов
ALTER TABLE task ADD CONSTRAINT task_call_type_check
    CHECK (call_type IN ('ocr', 'fill_rag', 'fill_rag_incoming_correspondence', 'fill_rag_outgoing_correspondence'));
