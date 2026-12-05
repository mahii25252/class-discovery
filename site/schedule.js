const catalogPageSize = 24;
const catalogElements = {
  query: document.querySelector('#catalog-query'),
  region: document.querySelector('#catalog-region'),
  status: document.querySelector('#catalog-status'),
  updated: document.querySelector('#catalog-updated'),
  results: document.querySelector('#catalog-results'),
  more: document.querySelector('#catalog-more'),
  attribution: document.querySelector('#catalog-attribution'),
};
const eventStatuses = {
  open: '受付中',
  scheduled: '開催予定',
  closed: '受付終了',
  cancelled: '中止',
  needs_review: '公式案内で要確認',
};
let loadedSchoolCatalog;
let catalogFetch;
let catalogMode = 'events';
let catalogLimit = catalogPageSize;
let exploreEventLimit = catalogPageSize;

function compactSchoolQuery(value) {
  return value.normalize('NFKC').toLowerCase().replace(/\s+/g, '');
}

function prefectureName(value) {
  if (['北海道', '東京都', '大阪府', '京都府'].includes(value) || value.endsWith('県')) return value;
  if (value === '東京') return '東京都';
  if (value === '京都' || value === '大阪') return value + '府';
  return value + '県';
}

async function catalogJson(name) {
  const response = await fetch('./data/' + name + '.json');
  if (!response.ok) throw new Error('学校データを読み込めません');
  return response.json();
}

async function loadSchoolCatalog() {
  if (loadedSchoolCatalog) return renderSchoolCatalog();
  if (catalogFetch) return;

  catalogElements.status.textContent = '学校情報を読み込んでいます。';
  catalogElements.results.replaceChildren();
  catalogFetch = Promise.all(['index', 'schools', 'events'].map(catalogJson));
  try {
    const [manifest, directory, calendar] = await catalogFetch;
    const schools = directory.schools;
    const byCode = new Map(schools.map((school) => [school.code, school]));
    loadedSchoolCatalog = { schools, byCode, events: calendar.events };
    for (const [code, name] of [...new Map(schools.map((school) =>
      [school.prefecture_code, prefectureName(school.prefecture)],
    ))].sort(([left], [right]) => left.localeCompare(right))) {
      catalogElements.region.append(element('option', { value: code }, [name]));
    }
    const checked = new Date(manifest.generated_at);
    const updateTime = new Intl.DateTimeFormat('ja-JP', {
      dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Tokyo',
    }).format(checked);
    catalogElements.updated.textContent = `データ更新 ${updateTime}（日本時間）｜公式URL ${manifest.homepage_count.toLocaleString('ja-JP')}校`;
    for (const item of directory.homepage_attributions || []) {
      const url = officialLink(item.url);
      const license = officialLink(item.license_url);
      if (url && license) {
        catalogElements.attribution.append('学校URLの一部の出典 ', link(item.name, url, true),
          '（', link(item.license, license, true), '）');
      }
    }
    renderSchoolCatalog();
    renderExploreEvents();
  } catch {
    catalogElements.status.textContent = '学校情報を読み込めませんでした。';
    document.querySelector('#explore-events-status').textContent = '日程を読み込めませんでした。';
    catalogElements.results.replaceChildren(button('もう一度読み込む', 'secondary', loadSchoolCatalog));
    loadedSchoolCatalog = undefined;
  } finally {
    catalogFetch = undefined;
  }
}

function linkForSchedule(label, value) {
  const url = officialLink(value);
  return url ? [link(label, url, true)] : [];
}

function eventStatus(event, now) {
  if (event.status !== 'open') return event.status;
  const deadlines = (event.application_windows || []).map((item) => item.deadline);
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Tokyo', hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
  }).formatToParts(now).map(({ type, value }) => [type, value]));
  const tokyoNow = japanDate(now) + ' ' + parts.hour + ':' + parts.minute;
  if (deadlines.length && deadlines.every((value) => value &&
      (value.includes(' ') ? value : value + ' 24:00') <= tokyoNow)) return 'closed';
  const checked = Date.parse(event.checked_at);
  if (event.stale || !Number.isFinite(checked) || now.getTime() - checked > 36 * 60 * 60 * 1000) {
    return 'needs_review';
  }
  return 'open';
}

function scheduleEventRow(event, now) {
  const school = loadedSchoolCatalog.byCode.get(event.school_code);
  const status = eventStatus(event, now);
  const details = [
    element('time', { datetime: event.date }, [formatDate(event.date)]),
    ...(event.time ? ['　' + event.time] : []),
    ...(event.venue ? ['　' + event.venue] : []),
  ];
  const deadlines = (event.application_windows || []).map((item) => {
    const due = item.deadline ? item.deadline.replace(/^\d{4}-\d{2}-\d{2}/, formatDate) : '';
    return [item.label, due || (item.condition === 'until_capacity' ? '定員に達し次第終了' : '')]
      .filter(Boolean).join('　');
  }).filter(Boolean);
  return element('article', { class: 'schedule-row' }, [
    element('div', { class: 'schedule-row-info' }, [
      element('span', { class: 'category-tag' }, [eventStatuses[status] || '公式案内で要確認']),
      element('h2', {}, [event.title]),
      element('p', { class: 'muted' }, [school?.name || event.school_code]),
      element('p', {}, details),
      ...deadlines.map((due) => element('p', { class: 'quiet' }, ['申込期限　' + due])),
    ]),
    element('div', { class: 'schedule-actions' }, [
      ...linkForSchedule('公式案内', event.official_url),
      ...(status === 'open' ? linkForSchedule('申込ページ', event.registration_url) : []),
    ]),
  ]);
}

function schoolDirectoryRow(school) {
  const homepage = linkForSchedule('公式サイト', school.official_homepage);
  return element('article', { class: 'schedule-row' }, [
    element('div', { class: 'schedule-row-info' }, [
      element('h2', {}, [school.name]),
      element('p', { class: 'muted' }, [school.address || prefectureName(school.prefecture)]),
      ...(!school.sources_registered ? [element('p', { class: 'quiet' }, ['開催案内の収集先は未登録です。'])] : []),
    ]),
    element('div', { class: 'schedule-actions' }, [
      ...homepage,
      ...(!school.sources_registered || !homepage.length
        ? [button('掲載を申請', 'secondary compact', () => prefillSchoolRequest(school))] : []),
    ]),
  ]);
}

function renderSchoolCatalog() {
  if (!loadedSchoolCatalog) return;
  const query = compactSchoolQuery(catalogElements.query.value);
  const prefecture = catalogElements.region.value;
  const now = new Date();
  const today = japanDate(now);
  const matches = (school, title = '') => school &&
    (!prefecture || school.prefecture_code === prefecture) &&
    (!query || compactSchoolQuery([school.name, school.address, title].join(' ')).includes(query));
  const showingEvents = catalogMode === 'events';
  const rows = showingEvents
    ? loadedSchoolCatalog.events.filter((event) =>
      event.date >= today && matches(loadedSchoolCatalog.byCode.get(event.school_code), event.title))
    : loadedSchoolCatalog.schools.filter((school) => matches(school));
  catalogElements.status.textContent = rows.length
    ? `${rows.length.toLocaleString('ja-JP')}${showingEvents ? '件の開催日程' : '校'}`
    : showingEvents ? '条件に合う開催日程はありません。' : '条件に合う学校はありません。';
  const visible = rows.slice(0, catalogLimit);
  catalogElements.results.replaceChildren(...visible.map((row) =>
    showingEvents ? scheduleEventRow(row, now) : schoolDirectoryRow(row)));
  catalogElements.more.hidden = rows.length <= catalogLimit;
}

for (const control of document.querySelectorAll('[data-catalog-mode]')) {
  control.addEventListener('click', () => {
    catalogMode = control.dataset.catalogMode;
    for (const option of document.querySelectorAll('[data-catalog-mode]')) {
      option.setAttribute('aria-pressed', String(option === control));
    }
    catalogLimit = catalogPageSize;
    renderSchoolCatalog();
  });
}
for (const control of [catalogElements.query, catalogElements.region]) {
  control.addEventListener('input', () => {
    catalogLimit = catalogPageSize;
    renderSchoolCatalog();
  });
}
catalogElements.more.addEventListener('click', () => {
  catalogLimit += catalogPageSize;
  renderSchoolCatalog();
});

function renderExploreEvents() {
  if (!loadedSchoolCatalog) return;
  const now = new Date();
  const today = japanDate(now);
  const upcoming = loadedSchoolCatalog.events.filter((event) =>
    event.date >= today && event.status !== 'cancelled');
  document.querySelector('#explore-events-status').textContent = upcoming.length
    ? `${upcoming.length.toLocaleString('ja-JP')}件の開催日程`
    : '現在、公開中の日程はありません。';
  document.querySelector('#explore-events').replaceChildren(...upcoming.slice(0, exploreEventLimit).map((event) => {
    const school = loadedSchoolCatalog.byCode.get(event.school_code);
    const title = (school ? event.title.replaceAll(school.name, '').trim() : event.title) || 'オープンキャンパス';
    const status = eventStatuses[eventStatus(event, now)] || '公式案内で要確認';
    return element('details', { class: 'explore-event panel' }, [
      element('summary', {}, [
        element('span', { class: 'category-tag' }, [status]),
        element('strong', {}, [title]),
        element('time', { datetime: event.date }, [formatDate(event.date)]),
        element('span', { class: 'quiet' }, ['学校名と申込情報を開く']),
      ]),
      scheduleEventRow(event, now),
    ]);
  }));
  document.querySelector('#explore-events-more').hidden = upcoming.length <= exploreEventLimit;
}

document.querySelector('#explore-events-more').addEventListener('click', () => {
  exploreEventLimit += catalogPageSize;
  renderExploreEvents();
});
