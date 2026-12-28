-- Миграция 09: засев журнала индексации из уже существующего вектора.
--
-- ЗАЧЕМ ЭТА МИГРАЦИЯ НУЖНА
-- -----------------------
-- Сверка sync_service считает документ присутствующим в RAG ТОЛЬКО по строке
-- журнала `document_index_journal` со status='indexed' (контракт §3). Если
-- журнал пуст, а вектор наполнен, сверка видит «недостающими» ВСЕ документы
-- контура и ставит их в очередь повторно.
--
-- Именно такое расхождение возникло исторически: вектор был наполнен до
-- введения журнала (и частично вычищен при выравнивании контуров), поэтому:
--     vector: несколько тысяч документов (входящие и исходящие письма)
--     journal: 0 строк
--     sync: «не хватает нескольких тысяч» — хотя не хватало нескольких сотен.
--
-- Миграция приводит журнал в соответствие с фактическим содержимым вектора:
-- каждый document_id, у которого есть чанки, получает status='indexed'.
--
-- ИДЕМПОТЕНТНОСТЬ
-- ---------------
-- `ON CONFLICT (document_id) DO NOTHING` — повторный запуск не меняет ничего
-- и НЕ перезаписывает строки, которые уже наполнены рабочим процессом
-- (у них есть attempts, indexed_at и last_error, которые терять нельзя).

BEGIN;

INSERT INTO document_index_journal
    (document_id, doc_kind, status, chunks_count, attempts, indexed_at, created_at, updated_at)
SELECT
    v.document_id,
    -- Тип документа выводится в порядке убывания надёжности:
    --   1. metadata->>'doc_kind' — его пишут n8n-процессы и сам sync_service;
    --   2. URL карточки ELMA — самый точный источник для старых записей;
    --   3. Набор специфичных полей приложения (страховка для записей без URL:
    --      у 1043 исходящих писем url = null, но есть documentContent).
    CASE
        WHEN NULLIF(v.metadata->>'doc_kind', '') IS NOT NULL
            THEN v.metadata->>'doc_kind'
        WHEN v.metadata->>'url' LIKE '%/contract_management/incoming_contract%'
            THEN 'incoming_contract'
        WHEN v.metadata->>'url' LIKE '%/contract_management/outgoing_contract%'
            THEN 'outgoing_contract'
        WHEN v.metadata->>'url' LIKE '%/chancellery/outgoing_correspondence%'
            THEN 'outgoing_correspondence'
        WHEN v.metadata->>'url' LIKE '%/chancellery/incoming_correspondence%'
            THEN 'incoming_correspondence'
        -- Договоры опознаются по своим полям раньше писем: у договоров нет
        -- ни decisionMaker, ни deliveryMethod, поэтому проверка писем их
        -- не перехватит.
        WHEN v.metadata ? 'contractNumber' OR v.metadata ? 'contractDate'
             OR v.metadata ? 'ourCompany'
            THEN 'incoming_contract'
        WHEN v.metadata ? 'documentContent' OR v.metadata ? 'deliveryMethod'
            THEN 'outgoing_correspondence'
        ELSE 'incoming_correspondence'
    END AS doc_kind,
    'indexed',
    v.chunks,
    1,          -- одна успешная индексация
    now(),
    now(),
    now()
FROM (
    SELECT document_id,
           -- sum(cnt), а не count(*): count(*) посчитал бы ЧИСЛО ВАРИАНТОВ
           -- metadata, а не число чанков (у документа их бывает несколько из-за
           -- task_id разных прогонов). Ошибка давала бы ~1 чанк на документ
           -- вместо реальных ~14.
           sum(cnt) AS chunks,
           -- metadata у документа может различаться (task_id разных прогонов):
           -- берётся вариант с наибольшим числом чанков, чтобы doc_kind не
           -- зависел от случайного порядка.
           (ARRAY_AGG(metadata ORDER BY cnt DESC))[1] AS metadata
    FROM (
        SELECT document_id, metadata, count(*) AS cnt
        FROM document_vector_store
        GROUP BY document_id, metadata
    ) per_metadata
    GROUP BY document_id
) v
ON CONFLICT (document_id) DO NOTHING;

COMMIT;

-- Проверка после применения:
--   SELECT doc_kind, count(*), sum(chunks_count)
--   FROM document_index_journal GROUP BY 1 ORDER BY 2 DESC;
-- Ожидается: incoming_correspondence 1354, outgoing_correspondence 1043 (в dev/prod).
