WITH q AS (
  SELECT CASE WHEN $1::text = '' THEN NULL::vector ELSE $1::vector END AS emb
),
-- Тип документа определяется в одном месте и один раз.
-- Приоритет у явного doc_kind (его проставляют n8n-процессы и sync_service).
-- Если поля нет — это документ, проиндексированный до введения doc_kind;
-- тогда работает ПРЕЖНЯЯ логика: decisionMaker => входящее, deliveryMethod => исходящее.
-- Переходный период нужен, пока все документы не будут переиндексированы.
classified AS (
  SELECT v.document_id,
         v.metadata,
         v.content,
         v.counterparty_id,
         v.embedding <=> q.emb AS dist,
         COALESCE(
           NULLIF(v.metadata->>'doc_kind', ''),
           CASE
             WHEN v.metadata ? 'decisionMaker'  THEN 'incoming_correspondence'
             WHEN v.metadata ? 'deliveryMethod' THEN 'outgoing_correspondence'
             ELSE ''
           END
         ) AS doc_kind
  FROM document_vector_store v, q
  WHERE q.emb IS NOT NULL
),
filtered AS (
  SELECT * FROM classified
  WHERE (
          CASE $2::text
            WHEN 'incoming' THEN doc_kind IN ('incoming_correspondence', 'incoming_contract')
            WHEN 'outgoing' THEN doc_kind IN ('outgoing_correspondence', 'outgoing_contract')
            WHEN 'contract' THEN doc_kind IN ('incoming_contract', 'outgoing_contract')
            ELSE doc_kind <> ''
          END
        )
    AND ($3::text = '' OR COALESCE(metadata->>'registrationDate', metadata->>'contractDate', metadata->>'__createdAt', '') >= $3)
    AND ($4::text = '' OR COALESCE(metadata->>'registrationDate', metadata->>'contractDate', metadata->>'__createdAt', '') <= $4)
    AND ($5::text = '' OR counterparty_id = $5)
),
docs AS (
  -- Группировка ТОЛЬКО по document_id. Раньше в GROUP BY стоял ещё и metadata,
  -- а у одного документа бывает несколько вариантов metadata (различаются
  -- task_id) — в выдачу попадали две строки на один документ, они занимали
  -- слоты лимита и завышали count. Теперь метаданные берутся от ближайшего чанка.
  SELECT document_id,
         (ARRAY_AGG(metadata ORDER BY dist))[1] AS metadata,
         (ARRAY_AGG(doc_kind ORDER BY dist))[1] AS doc_kind,
         MIN(dist) AS dist,
         (ARRAY_AGG(content ORDER BY dist))[1] AS excerpt
  FROM filtered
  GROUP BY document_id
),
named AS (
  SELECT docs.*,
         regexp_replace(COALESCE(docs.metadata->>'__name', ''),
                        '^((Входящее письмо\s*от\s*:\s*)|(Входящее письмо\s*:\s*)|(Исходящее письмо\s*:\s*))+',
                        '') AS stripped,
         -- У договоров своя форма названия: «Входящий договор с ООО ... №14/07 от 14.07.2025».
         -- Отдельная зачистка нужна, потому что разбор писем по ' от ' на договорах
         -- даёт мусор («14.07.2025. Кадастровые работы») вместо контрагента.
         regexp_replace(COALESCE(docs.metadata->>'__name', ''),
                        '^(Входящий|Исходящий) договор\s+(с\s+)?',
                        '') AS contract_stripped
  FROM docs
)
SELECT -- Направление оставлено в прежнем виде (incoming/outgoing): на него опирается
       -- elma_doc_search, который строит ссылки и карточки. Новые значения ему незнакомы.
       CASE WHEN named.doc_kind LIKE 'incoming%' THEN 'incoming' ELSE 'outgoing' END AS type,
       named.doc_kind AS doc_kind,
       named.document_id AS id,
       LEFT(COALESCE(NULLIF(named.metadata->>'subject', ''), NULLIF(named.metadata->>'title', ''), named.stripped, ''), 300) AS subject,
       LEFT(COALESCE(NULLIF(named.metadata->>'registrationDate', ''), NULLIF(named.metadata->>'contractDate', ''), named.metadata->>'__createdAt', ''), 10) AS date,
       COALESCE(named.metadata->'counterparty'->>0, '') AS counterparty_id,
       -- У исходящих писем поля counterpartyName нет вообще (проверено: 0 строк из 12473),
       -- поэтому контрагент достаётся из __name.
       LEFT(COALESCE(
              NULLIF(named.metadata->>'counterpartyName', ''),
              CASE
                WHEN named.doc_kind LIKE '%_contract' THEN
                  CASE WHEN position(' №' in named.contract_stripped) > 0
                       THEN split_part(named.contract_stripped, ' №', 1)
                       ELSE named.contract_stripped END
                WHEN named.doc_kind = 'incoming_correspondence' THEN
                  CASE WHEN position(' - от ' in named.stripped) > 0
                       THEN split_part(named.stripped, ' - от ', 1)
                       ELSE split_part(named.stripped, ' от ', 1) END
                WHEN position(' для ' in named.stripped) > 0
                  THEN split_part(split_part(named.stripped, ' для ', 2), ' (', 1)
                WHEN position(' от ' in named.stripped) > 0
                  THEN split_part(named.stripped, ' от ', 2)
                ELSE ''
              END), 300) AS counterparty_name,
       LEFT(COALESCE(named.metadata->>'url', ''), 400) AS url,
       LEFT(regexp_replace(named.excerpt, '\s+', ' ', 'g'), 400) AS excerpt,
       ROUND((1 - named.dist)::numeric, 4) AS score
FROM named
ORDER BY named.dist ASC
LIMIT $6::int;
