const src = $input.first().json || {};
const raw = String(src.search_query || src.query || '').trim().replace(/\s+/g, ' ');
// 'contract' добавлен вместе с поддержкой договоров. Остальные значения
// сохранены без изменений — вызывающая сторона менять ничего не обязана.
const allowed = ['incoming', 'outgoing', 'all', 'contract'];
const docType = allowed.indexOf(String(src.doc_type || 'all')) >= 0 ? String(src.doc_type || 'all') : 'all';
const limitRaw = Number(src.limit);
const limit = Number.isFinite(limitRaw) && limitRaw > 0 ? Math.min(Math.floor(limitRaw), 10) : 5;
const today = $now.toISODate();
return [{
  json: {
    searchQuery: raw,
    docType: docType,
    dateFrom: String(src.date_from || '').trim().slice(0, 10),
    dateTo: String(src.date_to || '').trim().slice(0, 10),
    counterpartyId: String(src.counterparty_id || '').trim(),
    limit: limit,
    today: today,
    valid: raw.length >= 3
  }
}];
