-- Миграция 07: журнал индексации документов в векторное хранилище.
--
-- Зачем отдельная таблица, а не document_vector_store:
-- векторное хранилище содержит ЧАНКИ — в среднем 14.3 строки на документ
-- (максимум 225). Поэтому UNIQUE(document_id) там невозможен: он схлопнул бы
-- документ в одну строку и уничтожил чанкинг. Уникальность «документ уже в RAG»
-- обеспечивается здесь, в журнале.
--
-- Сверка (sync_service) считает документ присутствующим в RAG только при
-- status='indexed'. Остальные статусы подлежат повторной постановке.
--
-- См. services/docs/SYNC_CONTRACT.md, §3.

CREATE TABLE IF NOT EXISTS document_index_journal (
    document_id    VARCHAR(50) PRIMARY KEY,
    doc_kind       VARCHAR(50) NOT NULL,
    status         VARCHAR(16) NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'indexed', 'skipped', 'failed')),
    chunks_count   INTEGER NOT NULL DEFAULT 0,
    skip_reason    VARCHAR(64),
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    indexed_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_dij_status     ON document_index_journal (status);
CREATE INDEX IF NOT EXISTS ix_dij_doc_kind   ON document_index_journal (doc_kind);
CREATE INDEX IF NOT EXISTS ix_dij_indexed_at ON document_index_journal (indexed_at DESC);

COMMENT ON TABLE  document_index_journal IS
    'Журнал: какие документы ELMA365 попали в векторное хранилище. Источник правды для сверки sync_service.';
COMMENT ON COLUMN document_index_journal.document_id IS
    'ID документа в ELMA365 (__id). Первичный ключ — один документ = одна строка.';
COMMENT ON COLUMN document_index_journal.doc_kind IS
    'Тип документа: incoming_correspondence | outgoing_correspondence | incoming_contract | outgoing_contract';
COMMENT ON COLUMN document_index_journal.status IS
    'pending — задача поставлена; indexed — чанки записаны; skipped — нет __file; failed — исчерпаны попытки';
COMMENT ON COLUMN document_index_journal.chunks_count IS
    'Сколько чанков записано в document_vector_store. 0 при пустом тексте — это не ошибка.';
