const params = $('Validate Search Input').first().json;
const rows = $input.all().map(i => i.json).filter(r => r && r.id);

// SQL уже схлопывает документ в одну строку (GROUP BY document_id), но
// дубликат здесь стоил бы слота в лимите и лишней одинаковой карточки в ELMA.
// Проверено на живом запросе: документ 01a080cd приходил дважды.
const seen = new Set();
const unique = [];
for (const r of rows) {
  const id = String(r.id);
  if (seen.has(id)) continue;
  seen.add(id);
  unique.push(r);
}

// Приложение-источник карточки. Определяется по doc_kind, а не по type:
// type остаётся бинарным (incoming/outgoing) ради совместимости с
// elma_doc_search, и по нему нельзя отличить письмо от договора.
// Для документов со старым признаком (без doc_kind) SQL выводит doc_kind
// сам, поэтому здесь он есть всегда.
function appOf(r) {
  const kind = String(r.doc_kind || '');
  if (kind === 'incoming_contract') return { ns: 'contract_management', code: 'incoming_contract' };
  if (kind === 'outgoing_contract') return { ns: 'contract_management', code: 'outgoing_contract' };
  if (kind === 'outgoing_correspondence') return { ns: 'chancellery', code: 'outgoing_correspondence' };
  return { ns: 'chancellery', code: 'incoming_correspondence' };
}

// Ссылка уезжает ПУТЁМ без хоста. Хост из метаданных указывает на контур
// индексации (elma.example.com), а страница может быть открыта на другом
// (elma-dev.example.com) — свой origin подставляет виджет.
function docPath(r) {
  const raw = String(r.url || '').replace(/^https?:\/\/[^/]+/i, '');
  if (raw.charAt(0) === '/') return raw;
  // Запасной путь собирается из doc_kind: у писем — chancellery, у договоров —
  // contract_management. Прежняя версия всегда давала chancellery и вела бы
  // карточку договора в никуда.
  const a = appOf(r);
  return '/' + a.ns + '/' + a.code + '(p:item/' + a.ns + '/' + a.code + '/' + String(r.id) + ')';
}

const documents = unique.slice(0, params.limit).map(r => ({
  id: String(r.id),
  type: String(r.type || 'incoming'),
  doc_kind: String(r.doc_kind || ''),
  subject: String(r.subject || ''),
  date: String(r.date || ''),
  counterparty_id: String(r.counterparty_id || ''),
  counterparty: String(r.counterparty_name || ''),
  excerpt: String(r.excerpt || ''),
  score: Number(r.score) || 0,
  url: docPath(r)
}));
return [{
  json: {
    ok: true,
    query: params.searchQuery,
    count: documents.length,
    documents: documents,
    hint: documents.length === 0 ? 'Ничего не найдено. Попробуй переформулировать запрос или снять фильтры по датам и типу.' : ''
  }
}];
