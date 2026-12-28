-- Миграция: увеличение размера поля call_type
-- Значения fill_rag_incoming_correspondence и fill_rag_outgoing_correspondence
-- имеют 35 и 37 символов соответственно, что превышает VARCHAR(20)

-- Изменяем тип поля на VARCHAR(50)
ALTER TABLE task ALTER COLUMN call_type TYPE VARCHAR(50);
