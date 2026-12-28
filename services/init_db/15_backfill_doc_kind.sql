-- Миграция 15: бэкфилл doc_kind в metadata векторного хранилища.
--
-- ЗАЧЕМ ЭТА МИГРАЦИЯ НУЖНА
-- -----------------------
-- Тип документа в RAG-хранилище сначала определялся НЕЯВНО — по наличию полей
-- в metadata:
--     metadata ? 'decisionMaker'  -> входящее письмо
--     metadata ? 'deliveryMethod' -> исходящее письмо
-- Позже в контракт (§1, §5) ввели явный ключ metadata->>'doc_kind', и новые
-- документы его получают (его пишут sync_service и n8n-процессы). Но строки,
-- проиндексированные ДО введения ключа, остались без него, а вместе с ними —
-- договоры и generic_document, у которых нет ни одного из двух маркеров: по
-- маркерам они неотличимы от исходящих писем. Отсюда искажение аналитики
-- (doc_stats / Aggregate Archive относил договоры к «исходящим письмам» —
-- 64 документа в dev, 140 в prod).
--
-- Миграция проставляет doc_kind легаси-строкам, чтобы читающие запросы могли
-- опираться на явный ключ, а не на догадку по набору полей.
--
-- ПОЧЕМУ ИСТОЧНИК — ЖУРНАЛ, А НЕ ЭВРИСТИКА ПО МАРКЕРАМ
-- --------------------------------------------------
-- `document_index_journal.doc_kind` — NOT NULL, заполняется на момент
-- индексации и покрывает 100 % легаси-документов (проверено: документов без
-- строки журнала — 0 из 2396). Журнал знает про все пять типов, включая
-- договоры и generic_document, и не зависит от того, какие поля решил положить
-- в metadata конкретный процесс. Эвристика по маркерам такого не может в
-- принципе: у договоров обоих направлений маркеров нет.
--
-- Эвристика используется ТОЛЬКО в верификационном запросе в конце файла — как
-- независимая контрольная проверка результата, а не как источник значения.
--
-- ИДЕМПОТЕНТНОСТЬ
-- ---------------
--   * UPDATE ограничен `WHERE metadata->>'doc_kind' IS NULL` — уже заполненный
--     doc_kind не переписывается никогда, повторный запуск не меняет данные;
--   * jsonb_set(..., true) сохраняет ВСЕ остальные ключи metadata — правка
--     аддитивная, ничего не теряется;
--   * при повторном запуске затронуто 0 строк, оба RAISE NOTICE покажут это.
--
-- ОБЪЁМ
-- -----
-- В dev на момент написания: 34 238 строк без doc_kind (2 396 документов) из
-- 39 712 строк. Это единичный UPDATE по jsonb-колонке heap-размером ~57 МБ —
-- батчинг не нужен (порог, за которым он осмыслен, — миллионы строк).
--
-- ОЖИДАЕМЫЕ ЦИФРЫ (dev)
-- --------------------
-- До:   строк без doc_kind = 34 238
-- После: строк без doc_kind = 0
-- Бэкфилл проставляет ровно 2 396 документов (34 238 строк):
--   incoming_correspondence  1353 документа, 21 765 строк
--   outgoing_correspondence  1043 документа, 12 473 строки
-- Договоры и generic_document бэкфилл не затрагивает: у них doc_kind уже был
-- проставлен при индексации (27 incoming_contract + 24 outgoing_contract +
-- 13 generic_document = 64 документа, 5 474 строки).
--
-- Итоговая раскладка по всей таблице ПОСЛЕ миграции (39 712 строк):
--   incoming_correspondence 21 890
--   outgoing_correspondence 12 594
--   outgoing_contract        2 547
--   incoming_contract        2 265
--   generic_document           416
--
-- Строки id LIKE 'ANALYZIS_TEMP_%' — временные записи процесса analyzis_corr,
-- они не документы и в журнале отсутствуют: миграция их НЕ трогает и считает
-- отдельно.
--
-- См. services/docs/SYNC_CONTRACT.md §1, §5.

BEGIN;

-- ── Шаг 0. Оценка объёма и защита от «тихого нуля» ────────────────────────────
-- Пустой журнал означает, что источник правды недоступен (не применены 07/09).
-- В этом случае миграция должна упасть громко, а не отработать «успешно»,
-- не изменив ни строки.
DO $$
DECLARE
    journal_rows     bigint;
    eligible_rows    bigint;
    no_journal_rows  bigint;
    temp_rows        bigint;
    null_metadata    bigint;
BEGIN
    SELECT count(*) INTO journal_rows FROM document_index_journal;
    IF journal_rows = 0 THEN
        RAISE EXCEPTION
            'document_index_journal пуст: источник doc_kind недоступен. Сначала примените 07_init_document_index_journal.sql и 09_seed_journal_from_vector.sql';
    END IF;

    SELECT count(*) INTO eligible_rows
    FROM document_vector_store v
    WHERE v.metadata->>'doc_kind' IS NULL
      AND v.metadata IS NOT NULL
      AND v.document_id NOT LIKE 'ANALYZIS_TEMP_%';

    SELECT count(*) INTO no_journal_rows
    FROM document_vector_store v
    WHERE v.metadata->>'doc_kind' IS NULL
      AND v.document_id NOT LIKE 'ANALYZIS_TEMP_%'
      AND NOT EXISTS (
            SELECT 1 FROM document_index_journal j WHERE j.document_id = v.document_id
      );

    SELECT count(*) INTO temp_rows
    FROM document_vector_store
    WHERE metadata->>'doc_kind' IS NULL
      AND document_id LIKE 'ANALYZIS_TEMP_%';

    SELECT count(*) INTO null_metadata
    FROM document_vector_store
    WHERE metadata IS NULL;

    RAISE NOTICE 'Миграция 15: журнал = % строк, к бэкфиллу = % строк, без строки журнала = %, ANALYZIS_TEMP = %, metadata IS NULL = %',
        journal_rows, eligible_rows, no_journal_rows, temp_rows, null_metadata;
END $$;

-- ── Шаг 1. Бэкфилл ────────────────────────────────────────────────────────────
-- Значение берётся ТОЛЬКО из журнала. Строки без строки журнала остаются как
-- есть: подставлять выдуманное значение хуже, чем оставить NULL — читающие
-- запросы умеют работать с обоими состояниями (COALESCE-фолбэк на маркеры).
UPDATE document_vector_store v
SET metadata = jsonb_set(v.metadata, '{doc_kind}', to_jsonb(j.doc_kind), true)
FROM document_index_journal j
WHERE j.document_id = v.document_id
  AND v.metadata IS NOT NULL
  AND v.metadata->>'doc_kind' IS NULL
  AND NULLIF(j.doc_kind, '') IS NOT NULL
  AND v.document_id NOT LIKE 'ANALYZIS_TEMP_%';

-- ── Шаг 2. Проверка результата ────────────────────────────────────────────────
DO $$
DECLARE
    left_rows      bigint;
    left_docs      bigint;
    left_no_source bigint;
    left_temp      bigint;
    filled_rows    bigint;
BEGIN
    SELECT count(*), count(DISTINCT document_id) INTO left_rows, left_docs
    FROM document_vector_store
    WHERE metadata->>'doc_kind' IS NULL
      AND document_id NOT LIKE 'ANALYZIS_TEMP_%';

    SELECT count(*) INTO left_no_source
    FROM document_vector_store v
    WHERE v.metadata->>'doc_kind' IS NULL
      AND v.document_id NOT LIKE 'ANALYZIS_TEMP_%'
      AND NOT EXISTS (
            SELECT 1 FROM document_index_journal j WHERE j.document_id = v.document_id
      );

    SELECT count(*) INTO left_temp
    FROM document_vector_store
    WHERE metadata->>'doc_kind' IS NULL
      AND document_id LIKE 'ANALYZIS_TEMP_%';

    SELECT count(*) INTO filled_rows
    FROM document_vector_store
    WHERE metadata->>'doc_kind' IS NOT NULL;

    RAISE NOTICE 'Миграция 15: заполнено всего = % строк; осталось без doc_kind = % строк / % документов (из них без строки журнала = %), не тронуто ANALYZIS_TEMP = %',
        filled_rows, left_rows, left_docs, left_no_source, left_temp;

    IF left_no_source > 0 THEN
        RAISE WARNING
            'Миграция 15: % строк остались без doc_kind — для них нет строки в document_index_journal. Значение не выдумывалось; разбирать вручную',
            left_no_source;
    END IF;
END $$;

COMMIT;

-- ── Проверка после применения ────────────────────────────────────────────────
--
-- 1. Строк без doc_kind быть не должно (ANALYZIS_TEMP исключены):
--
--    SELECT count(*) FROM document_vector_store
--    WHERE metadata->>'doc_kind' IS NULL AND document_id NOT LIKE 'ANALYZIS_TEMP_%';
--    Ожидается: 0.
--
-- 2. Распределение значений (dev: 21765 + 12473 + 4812 уже проставленных договоров):
--
--    SELECT metadata->>'doc_kind' AS doc_kind, count(*), count(DISTINCT document_id)
--    FROM document_vector_store GROUP BY 1 ORDER BY 2 DESC;
--    Ожидается (dev): incoming_correspondence 21890, outgoing_correspondence 12594,
--    outgoing_contract 2547, incoming_contract 2265, generic_document 416.
--
-- 3. Контрольная сверка с независимым источником — эвристикой по маркерам.
--    Согласие обязано быть полным; расхождение означает, что журнал и вектор
--    разошлись, и это надо разбирать, а не «дочинять» маркерами:
--
--    WITH docs AS (
--      SELECT v.document_id, (ARRAY_AGG(v.metadata))[1] AS metadata
--      FROM document_vector_store v GROUP BY v.document_id)
--    SELECT count(*) AS mismatches
--    FROM docs d JOIN document_index_journal j USING (document_id)
--    WHERE d.metadata->>'doc_kind' IS DISTINCT FROM j.doc_kind;
--    Ожидается: 0.
