const catalogPageSize = 24;
const catalogElements = {
  query: document.querySelector('#catalog-query'),
  region: document.querySelector('#catalog-region'),
  period: document.querySelector('#catalog-period'),
  kind: document.querySelector('#catalog-kind'),
  field: document.querySelector('#catalog-field'),
  status: document.querySelector('#catalog-status'),
  updated: document.querySelector('#catalog-updated'),
  results: document.querySelector('#catalog-results'),
  more: document.querySelector('#catalog-more'),
  attribution: document.querySelector('#catalog-attribution'),
};
const exploreFilters = {
  region: document.querySelector('#explore-region'),
  period: document.querySelector('#explore-period'),
  kind: document.querySelector('#explore-kind'),
  field: document.querySelector('#explore-field'),
  benefit: document.querySelector('#explore-benefit'),
  content: document.querySelector('#explore-content'),
};
const schoolKinds = {
  vocational_school: '専門学校・専修学校', university: '大学', junior_college: '短期大学',
  technical_college: '高等専門学校', high_school: '高等学校', secondary_school: '中等教育学校',
};
const eventFields = {
  it: '情報・IT・ゲーム', design: 'デザイン・美術・映像', medical: '医療・看護・リハビリ',
  care: '福祉・保育・心理', beauty: '美容・ファッション', food: '調理・製菓・栄養',
  engineering: '工学・ものづくり', business: 'ビジネス・観光・公務員', humanities: '人文・語学・教育',
  sports: 'スポーツ', nature: '動物・農業・環境', music: '音楽・舞台・声優',
};
const benefitKinds = { transport: '交通費補助・無料送迎', gift: 'ギフト券等', other: 'その他の参加特典' };

function addFilterOptions(control, options) {
  for (const [value, label] of Object.entries(options)) control.append(element('option', { value }, [label]));
}

const eventStatuses = {
  open: '受付中',
  scheduled: '開催予定',
  closed: '受付終了',
  cancelled: '中止',
  archive: '過去の案内',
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
  if (loadedSchoolCatalog) {
    renderSchoolCatalog();
    renderExploreEvents();
    return;
  }
  if (catalogFetch) return;

  if (catalogElements.kind.options.length === 1) {
    addFilterOptions(catalogElements.kind, schoolKinds);
    addFilterOptions(catalogElements.field, eventFields);
    addFilterOptions(exploreFilters.kind, schoolKinds);
    addFilterOptions(exploreFilters.field, eventFields);
    addFilterOptions(exploreFilters.benefit, { any: '特典あり', ...benefitKinds });
  }

  catalogElements.status.textContent = '学校情報を読み込んでいます。';
  catalogElements.results.replaceChildren();
  catalogFetch = Promise.all(['index', 'schools', 'events'].map(catalogJson));
  try {
    const [manifest, directory, calendar] = await catalogFetch;
    const schools = directory.schools;
    const byCode = new Map(schools.map((school) => [school.code, school]));
    loadedSchoolCatalog = { schools, byCode, events: calendar.events, pastEvents: calendar.past_events || [],
      assessments: calendar.review_assessments || {}, activityRechecks: calendar.activity_rechecks || {},
      supportedTags: calendar.supported_tags || {} };
    for (const [code, name] of [...new Map(schools.map((school) =>
      [school.prefecture_code, prefectureName(school.prefecture)],
    ))].sort(([left], [right]) => left.localeCompare(right))) {
      for (const control of [catalogElements.region, exploreFilters.region]) {
        control.append(element('option', { value: code }, [name]));
      }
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
    loadApprovedEventTags();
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
  if (event.status === 'cancelled') return 'cancelled';
  if (event.date < japanDate(now)) return 'archive';
  if (event.status !== 'open') return event.status;
  const windows = event.application_windows || [];
  const deadlines = windows.map((item) => item.deadline);
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Tokyo', hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
  }).formatToParts(now).map(({ type, value }) => [type, value]));
  const tokyoNow = japanDate(now) + ' ' + parts.hour + ':' + parts.minute;
  if (windows.length && windows.every((item) => item.opens_at && item.opens_at > tokyoNow)) return 'scheduled';
  if (deadlines.length && deadlines.every((value) => value &&
      (value.includes(' ') ? value : value + ' 24:00') <= tokyoNow)) return 'closed';
  const checked = Date.parse(event.checked_at);
  if (event.stale || !Number.isFinite(checked) || now.getTime() - checked > 36 * 60 * 60 * 1000) {
    return 'needs_review';
  }
  return 'open';
}

function distinctActivities(event) {
  const decision = activityDecisions.get(event.id);
  if (decision) {
    const school = loadedSchoolCatalog?.byCode.get(event.school_code);
    const url = evidenceUrl(decision.sourceUrl, event, school) || event.official_url;
    const text = decision.excerpt?.trim();
    return decision.activity === 'present' && text && [...text].length <= 40 ? [{ text, url }] : [];
  }
  const seen = new Set();
  return (event.activities || []).filter(({ text }) => {
    const key = text.normalize('NFKC').replace(/[\s▶▷►▸]+$/u, '');
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function evidenceItems(entries, className) {
  return element('ul', { class: className }, entries.map((item) =>
    element('li', {}, [
      ...(item.kind ? [element('strong', {}, [benefitKinds[item.kind] + '　'])] : []),
      item.text,
      ...linkForSchedule('出典', item.url),
    ])));
}

function flyerActivities(event) {
  const decision = activityDecisions.get(event.id)?.activity;
  return ['absent', 'unknown'].includes(decision) ? [] : event.ocr_activities || [];
}

function flyerDetails(event) {
  const programs = flyerActivities(event);
  if (!programs.length) return [];
  return [element('h3', { class: 'evidence-heading' }, ['チラシから読み取った体験内容・分野']),
    element('p', { class: 'quiet' }, [programs.map((item) => item.text).join('・')]),
    ...[...new Set(programs.map((item) => item.image_url))].flatMap((url) => linkForSchedule('公式チラシ', url))];
}

function eventTitle(event, school) {
  const schoolName = school?.name || event.school_code;
  const title = event.title.trim();
  if (schoolName && title.startsWith(schoolName)) {
    const name = title.slice(schoolName.length).replace(/^[\s・:：|｜–—-]+/, '');
    return name ? schoolName + '｜' + name : title;
  }
  return [schoolName, title].filter(Boolean).join('｜');
}

function applicationDates(item) {
  const display = (value) => value.replace(/^\d{4}-\d{2}-\d{2}/, formatDate);
  const start = item.opens_at && display(item.opens_at);
  const end = item.deadline && display(item.deadline);
  const capacity = item.condition === 'until_capacity';
  const format = (label, value) => [item.label, label, value].filter(Boolean).join('　');
  if (start && (end || capacity)) return format('申込期間', start + '〜' + (end || '定員に達し次第終了'));
  if (start) return format('申込開始', start);
  if (end) return format('申込期限', end);
  if (capacity) return format('申込', '定員に達し次第終了');
  return '';
}

function extraEventTimes(event) {
  return [
    ...(event.reception_time ? ['当日受付　' + event.reception_time] : []),
    ...(event.form_time ? ['申込フォームの表示時刻　' + event.form_time] : []),
  ];
}

function scheduleEventRow(event, now, isExplore = false) {
  const school = loadedSchoolCatalog.byCode.get(event.school_code);
  const status = eventStatus(event, now);
  const past = event.date < japanDate(now);
  const details = isExplore ? (event.venue ? ['会場　' + event.venue] : []) : [
    '開催日　', element('time', { datetime: event.date }, [formatDate(event.date)]),
    ...(event.time ? ['　開催時刻 ' + event.time] : []),
    ...(event.venue ? ['　' + event.venue] : []),
  ];
  const deadlines = (event.application_windows || []).map(applicationDates).filter(Boolean);
  const activities = distinctActivities(event);
  const activityDecision = activityDecisions.get(event.id);
  return element('article', { class: 'schedule-row' }, [
    element('div', { class: 'schedule-row-info' }, [
      ...(!isExplore ? [element('span', { class: 'schedule-status status-' + status }, [eventStatuses[status] || '公式案内で要確認'])] : []),
      ...(!isExplore ? [element('h2', {}, [eventTitle(event, school)])] : []),
      ...(school && !isExplore ? [element('p', { class: 'muted' }, [prefectureName(school.prefecture)])] : []),
      ...(details.length ? [element('p', {}, details)] : []),
      ...extraEventTimes(event).map((time) => element('p', { class: 'quiet' }, [time])),
      ...(communityAvailable && communityFields(event).length ? [
        element('p', { class: 'quiet' }, [communityFields(event).map((field) => eventFields[field]).join('・')]),
      ] : []),
      ...deadlines.map((due) => element('p', { class: 'quiet' }, [due])),
      ...(!deadlines.length && !past ? [element('p', { class: 'quiet' }, ['申込日程は公式案内で確認'])] : []),
      ...(!isExplore ? [activityBadge(event)] : []),
      ...(activities.length ? [
        element('h3', { class: 'evidence-heading' }, ['体験内容']),
        evidenceItems(activities, 'event-evidence'),
      ] : []),
      ...flyerDetails(event),
      ...(activityDecision ? linkForSchedule('体験授業の確認元',
        evidenceUrl(activityDecision.sourceUrl, event, school) || event.official_url) : []),
      ...(event.benefits?.length ? [
        element('h3', { class: 'evidence-heading' }, ['参加特典・対象条件']),
        evidenceItems(event.benefits, 'event-evidence'),
      ] : []),
      ...activityRecheckNotice(event),
      ...(communityAvailable ? [publicVisitExcerpts(event)] : []),
    ]),
    element('div', { class: 'schedule-actions' }, [
      ...(event.detail_url !== event.official_url ? linkForSchedule('開催回の公式詳細', event.detail_url) : []),
      ...linkForSchedule('公式案内', event.official_url),
      ...(status === 'open' ? linkForSchedule('申込ページ', event.registration_url) : []),
      ...(school && status !== 'cancelled' ? [button(
        hasVisitNote('event-' + event.id) ? '見学メモを開く' : '見学メモに追加',
        'secondary compact', () => openEventNote(event, school),
      )] : []),
      ...(!past && status !== 'cancelled' ? tagProposalControl(event) : []),
      ...(communityAvailable ? [
        button('体験授業の有無・訂正を提案', 'secondary compact', () => openEvidenceSubmission(event, school)),
        button('掲載情報を確認', 'secondary compact', () => openVerification(event, school, 'event')),
      ] : []),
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

function eventsForPeriod(period, today) {
  const { events, pastEvents } = loadedSchoolCatalog;
  if (period === 'past') {
    return [...events.filter((event) => event.date < today).reverse(), ...pastEvents];
  }
  return events.filter((event) => event.date >= today);
}

function renderSchoolCatalog() {
  if (!loadedSchoolCatalog) return;
  const query = compactSchoolQuery(catalogElements.query.value);
  const prefecture = catalogElements.region.value;
  const now = new Date();
  const today = japanDate(now);
  const field = catalogElements.field.value;
  const matches = (school, title = '') => school &&
    (!catalogElements.kind.value || school.kind === catalogElements.kind.value) &&
    (!prefecture || school.prefecture_code === prefecture) &&
    (!query || compactSchoolQuery([school.name, school.address, title].join(' ')).includes(query));
  const showingEvents = catalogMode === 'events';
  catalogElements.period.closest('label').hidden = !showingEvents;
  const schoolsForField = field && !showingEvents
    ? new Set(loadedSchoolCatalog.events.filter((event) =>
      event.date >= today && matchesEventField(event, loadedSchoolCatalog.byCode.get(event.school_code), field))
      .map((event) => event.school_code))
    : null;
  const rows = showingEvents
    ? eventsForPeriod(catalogElements.period.value, today).filter((event) =>
      (!field || matchesEventField(event, loadedSchoolCatalog.byCode.get(event.school_code), field)) &&
      matches(loadedSchoolCatalog.byCode.get(event.school_code),
        [event.title, ...[...distinctActivities(event), ...flyerActivities(event)].map((item) => item.text)].join(' ')))
    : loadedSchoolCatalog.schools.filter((school) =>
      matches(school) && (!schoolsForField || schoolsForField.has(school.code)));
  catalogElements.status.textContent = rows.length
    ? `${rows.length.toLocaleString('ja-JP')}${showingEvents
      ? (catalogElements.period.value === 'past' ? '件の過去の案内' : '件の開催日程') : '校'}`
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
for (const control of [catalogElements.query, catalogElements.region, catalogElements.kind, catalogElements.field, catalogElements.period]) {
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
  const { kind, field, benefit, region, period, content } = exploreFilters;
  const past = period.value === 'past';
  const matching = eventsForPeriod(period.value, today).filter((event) => {
    const school = loadedSchoolCatalog.byCode.get(event.school_code);
    return (past || event.status !== 'cancelled') &&
      (!region.value || school?.prefecture_code === region.value) &&
      (!kind.value || school?.kind === kind.value) &&
      (!field.value || matchesEventField(event, school, field.value)) &&
      (!benefit.value || event.benefits?.some((item) => benefit.value === 'any' || item.kind === benefit.value)) &&
      (!content.value || (content.value === 'present' && ['present', 'extracted'].includes(activityState(event))) ||
        (content.value === 'flyer' && flyerActivities(event).length > 0) ||
        (content.value === 'absent' && activityState(event) === 'absent') ||
        (content.value === 'unknown' && ['unknown', 'unverified'].includes(activityState(event)) && !flyerActivities(event).length));
  });
  const hasProgram = (event) => ['present', 'extracted'].includes(activityState(event)) || flyerActivities(event).length > 0;
  if (!past) matching.sort((left, right) => Number(hasProgram(right)) - Number(hasProgram(left)));
  const detailed = matching.filter((event) => distinctActivities(event).length || flyerActivities(event).length).length;
  const label = past ? '過去の案内' : '開催日程';
  document.querySelector('#explore-events-status').textContent = matching.length
    ? `${matching.length.toLocaleString('ja-JP')}件の${label}（体験情報あり ${detailed.toLocaleString('ja-JP')}件）`
    : `条件に合う${label}はありません。`;
  document.querySelector('#explore-events').replaceChildren(...matching.slice(0, exploreEventLimit).map((event) => {
    const school = loadedSchoolCatalog.byCode.get(event.school_code);
    const schoolName = school?.name || event.school_code;
    const title = eventTitle(event, school);
    const eventName = title.startsWith(schoolName + '｜') ? title.slice(schoolName.length + 1) : title;
    const status = eventStatus(event, now);
    const preview = distinctActivities(event).map((item) => item.text.replaceAll(schoolName, '').trim()).find(Boolean);
    const flyerPreview = preview ? [] : flyerActivities(event).slice(0, 3).map((item) => item.text);
    const benefits = [...new Set(event.benefits?.map((item) => benefitKinds[item.kind]) || [])];
    const applications = (event.application_windows || []).map(applicationDates).filter(Boolean);
    const [year, month, day] = event.date.split('-');
    return element('details', { class: 'explore-event panel', 'data-event-id': event.id }, [
      element('summary', {}, [
        element('time', { class: 'event-date', datetime: event.date, 'aria-label': '開催日 ' + formatDate(event.date) }, [
          element('span', { class: 'event-year' }, [year]),
          element('span', { class: 'event-day' }, [Number(month) + '/' + Number(day)]),
        ]),
        element('span', { class: 'event-identity' }, [
          ...(schoolName !== eventName ? [element('span', { class: 'event-school' }, [schoolName])] : []),
          element('strong', { class: 'event-name' }, [eventName]),
          element('span', { class: 'event-meta' }, [
            element('span', { class: 'schedule-status status-' + status }, [eventStatuses[status] || '公式案内で要確認']),
            ...(event.time ? [element('span', {}, [event.time])] : []),
            ...(school ? [element('span', {}, [prefectureName(school.prefecture)])] : []),
          ]),
        ]),
        element('span', { class: 'event-information' }, [
          ...(preview ? [element('span', { class: 'event-preview' }, [preview])] : []),
          ...(flyerPreview.length ? [element('span', { class: 'event-preview' }, ['チラシより　' + flyerPreview.join('・')])] : []),
          ...(preview || flyerPreview.length ? [] : [activityBadge(event)]),
          ...(applications.length ? [element('span', { class: 'event-deadline' }, [applications[0]])] : []),
          ...(benefits.length ? [element('span', { class: 'event-benefit-preview' }, [benefits.join('・')])] : []),
        ]),
        element('span', { class: 'event-chevron', 'aria-hidden': 'true' }),
      ]),
      scheduleEventRow(event, now, true),
    ]);
  }));
  document.querySelector('#explore-events-more').hidden = matching.length <= exploreEventLimit;
}

document.querySelector('#explore-events-more').addEventListener('click', () => {
  exploreEventLimit += catalogPageSize;
  renderExploreEvents();
});

for (const control of Object.values(exploreFilters)) {
  control.addEventListener('change', () => {
    exploreEventLimit = catalogPageSize;
    renderExploreEvents();
  });
}
