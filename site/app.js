const storageKey = 'class-discovery-v1';
const pages = ['explore', 'schedule', 'notes', 'request', 'ranking', 'review', 'moderation'];
const fields = [
  { key: 'before', label: '行く前の印象', placeholder: 'どんな雰囲気だと思った？ 何を確かめたい？' },
  { key: 'during', label: '当日見たこと・聞いたこと', placeholder: '体験したことや、先輩・先生から聞いたこと' },
  { key: 'after', label: '行った後の印象', placeholder: 'イメージはどう変わった？ 次に調べたいことは？' },
];
const catalog = new Map(cards.map((card) => [card.id, card]));
const japanCalendar = new Intl.DateTimeFormat('ja-JP', {
  timeZone: 'Asia/Tokyo',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});
const filters = ['すべて', ...new Set(cards.map((card) => card.category))];
const dialog = document.querySelector('#card-dialog');
const grid = document.querySelector('#card-grid');
const noteLayout = document.querySelector('#notes-layout');
const requestForm = document.querySelector('#request-form');
const toast = document.querySelector('#toast');
const navToggle = document.querySelector('#nav-toggle');
let state = readState();
let selectedFilter = 'すべて';
let activeNote = null;
let toastTimer;
let lastOpener;

function element(tag, attributes = {}, children = []) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value != null) node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

function readState() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    return { notes: saved?.notes ?? {}, requests: saved?.requests ?? [] };
  } catch {
    return { notes: {}, requests: [] };
  }
}

function storeState(message) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(state));
    notify(message);
  } catch {
    notify('このタブに一時保存しました。ブラウザの保存容量や設定を確認してください。');
  }
  renderNav();
}

function notify(message) {
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add('visible');
  toastTimer = window.setTimeout(() => toast.classList.remove('visible'), 3600);
}

function nodeImage(card, className, eager = false) {
  return element('img', {
    class: className,
    src: './assets/' + card.image + '.webp',
    alt: '',
    decoding: 'async',
    loading: eager ? 'eager' : 'lazy',
  });
}

function link(label, url, external = false) {
  return element('a', {
    class: 'text-link',
    href: url,
    target: external ? '_blank' : null,
    rel: external ? 'noopener noreferrer' : null,
  }, [label]);
}

function button(label, style, onClick) {
  const control = element('button', { type: 'button', class: 'button ' + style }, [label]);
  control.addEventListener('click', onClick);
  return control;
}

function japanDate(now = new Date()) {
  const parts = Object.fromEntries(japanCalendar.formatToParts(now).map(({ type, value }) => [type, value]));
  return parts.year + '-' + parts.month + '-' + parts.day;
}

function formatDate(isoDate) {
  const [year, month, day] = isoDate.split('-').map(Number);
  return year + '年' + month + '月' + day + '日';
}

function eventLabel(card) {
  return card.eventDate ? card.event + ' · ' + formatDate(card.eventDate) : card.event;
}

function eventTiming(card, today = japanDate()) {
  if (!card.eventDate) return { key: 'unknown', label: '日程要確認' };
  if (card.eventDate < today) return { key: 'archive', label: '過去の案内' };
  if (card.eventDate === today) return { key: 'upcoming', label: '本日予定' };
  return { key: 'upcoming', label: '開催予定' };
}

function timingBadge(card, id, today) {
  const timing = eventTiming(card, today);
  return element('span', { class: 'event-status event-' + timing.key, id }, [timing.label]);
}

function renderNav(page = getPage()) {
  for (const nav of document.querySelectorAll('[data-page]')) {
    if (nav.dataset.page === page) nav.setAttribute('aria-current', 'page');
    else nav.removeAttribute('aria-current');
  }
  const count = noteKeys().length;
  const bubble = document.querySelector('#nav-count');
  bubble.hidden = !count;
  bubble.textContent = count ? String(count) : '';
}

function renderCatalog() {
  document.querySelector('#filters').replaceChildren(...filters.map((filter) => {
    const chip = element('button', {
      class: 'filter',
      type: 'button',
      'aria-pressed': String(filter === selectedFilter),
    }, [filter]);
    chip.addEventListener('click', () => {
      selectedFilter = filter;
      renderCatalog();
      [...document.querySelectorAll('.filter')].find((item) => item.textContent === filter)?.focus();
    });
    return chip;
  }));

  const visible = cards.filter((card) => selectedFilter === 'すべて' || card.category === selectedFilter);
  const today = japanDate();
  document.querySelector('#result-count').textContent = visible.length + '件の授業';
  grid.replaceChildren(...visible.map((card, index) => {
    const titleId = 'title-' + card.id;
    const timingId = 'timing-' + card.id;
    const cardButton = element('button', {
      type: 'button',
      class: 'lesson-card',
      'aria-labelledby': titleId,
      'aria-describedby': timingId,
      'aria-haspopup': 'dialog',
    }, [
      element('span', { class: 'lesson-image image-' + card.image }, [nodeImage(card, 'cover', index < 3)]),
      element('span', { class: 'lesson-body' }, [
        element('span', { class: 'card-labels' }, [
          element('span', { class: 'category-tag' }, [card.category]),
          timingBadge(card, timingId, today),
        ]),
        element('span', { class: 'lesson-title', id: titleId }, [card.title]),
        element('span', { class: 'lesson-description' }, [card.description]),
        element('span', { class: 'lesson-action' }, [
          element('span', { class: 'lock-icon', 'aria-hidden': 'true' }),
          '学校名を開く',
          element('span', { class: 'plus-icon', 'aria-hidden': 'true' }, ['＋']),
        ]),
      ]),
    ]);
    cardButton.addEventListener('click', () => openCard(card, cardButton));
    return cardButton;
  }));
}

function openCard(card, opener) {
  if (!dialog.open) lastOpener = opener;
  const otherEvents = cards.filter((item) =>
    item.school === card.school && item.url === card.url && item.eventId !== card.eventId,
  );
  const voice = card.voice;
  const timing = eventTiming(card);
  const voiceContent = voice ? [
    element('p', { class: 'quote-scope' }, [voice.scope]),
    element('p', { class: 'quote-text' }, [voice.text]),
    link(voice.source, voice.url, true),
  ] : [
    element('p', { class: 'muted' }, ['確認できた見学者の感想はまだありません。']),
  ];

  document.querySelector('#card-detail').replaceChildren(
    element('div', { class: 'dialog-media image-' + card.image }, [nodeImage(card, 'cover', true)]),
    element('div', { class: 'dialog-content' }, [
      element('div', { class: 'card-labels' }, [
        element('span', { class: 'category-tag' }, [card.category]),
        timingBadge(card),
      ]),
      element('h2', { id: 'dialog-title' }, [card.title]),
      element('p', { class: 'revealed-school' }, [card.school]),
      element('p', { class: 'department' }, [card.department]),
      element('section', { class: 'detail-section', 'aria-labelledby': 'official-heading' }, [
        element('h3', { id: 'official-heading' }, ['公式資料で分かること']),
        element('p', { class: 'quiet' }, [eventLabel(card)]),
        element('p', {}, [card.officialDescription]),
        ...(card.sourceSection ? [element('p', { class: 'quiet' }, ['公式ページの該当箇所　' + card.sourceSection])] : []),
        link(card.source, card.url, true),
        element('p', { class: 'quiet' }, [
          ...(card.sourcePublishedOn ? ['資料の掲載日　', element('time', { datetime: card.sourcePublishedOn }, [formatDate(card.sourcePublishedOn)]), '　'] : []),
          '資料を確認した日　',
          element('time', { datetime: card.sourceCheckedOn }, [formatDate(card.sourceCheckedOn)]),
        ]),
      ]),
      element('section', { class: 'detail-section schedule-box', 'aria-labelledby': 'schedule-heading' }, [
        element('h3', { id: 'schedule-heading' }, ['参加を考えている人へ']),
        element('p', { class: 'muted' }, [
          timing.key === 'archive' ? 'このカードは過去の日程の案内です。'
            : timing.key === 'unknown' ? 'この体験の開催日・受付状況は、学科の公式案内で確認してください。'
            : '開催日時と申込受付の最新状況を、主催校の案内で確認してください。',
        ]),
        ...(timing.key === 'upcoming' ? [link('この体験の公式案内を開く', card.url, true)] : []),
        link('学校公式の開催日程を確認する', schoolSchedulePages[card.school], true),
      ]),
      element('section', { class: 'detail-section voice-box', 'aria-labelledby': 'voice-heading' }, [
        element('h3', { id: 'voice-heading' }, ['見学した人の声']),
        ...voiceContent,
      ]),
      element('section', { class: 'detail-section', 'aria-labelledby': 'question-heading' }, [
        element('h3', { id: 'question-heading' }, ['次に聞いてみたいこと']),
        element('p', { class: 'muted' }, [card.question]),
      ]),
      ...(otherEvents.length ? [
        element('section', { class: 'detail-section', 'aria-labelledby': 'other-events-heading' }, [
          element('h3', { id: 'other-events-heading' }, ['同じ公式ページの別開催回']),
          ...otherEvents.map((item) => (
            button(eventLabel(item) + '　' + item.title, 'secondary related-event', () => openCard(item))
          )),
        ]),
      ] : []),
      element('div', { class: 'detail-actions' }, [
        button(hasVisitNote(card.id) ? 'この授業のメモを開く' : '見学メモに追加する', 'primary',
          () => openNote(card)),
      ]),
    ]),
  );
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  document.querySelector('#close-dialog').focus();
}

function getPage() {
  const hash = location.hash.slice(1);
  return pages.includes(hash) ? hash : 'explore';
}

function route(event) {
  const page = getPage();
  navToggle.setAttribute('aria-expanded', 'false');
  if (dialog.open) dialog.close('navigate');
  if (verificationDialog.open) verificationDialog.close();
  if (visitPublicationDialog.open) visitPublicationDialog.close();
  for (const name of pages) document.querySelector('#' + name + '-view').hidden = name !== page;
  renderNav(page);
  if (page === 'notes') {
    renderNotes();
    enableCloudNotes();
  }
  if (page === 'schedule' || page === 'explore') loadSchoolCatalog();
  if (page === 'request') renderRequests();
  if (page === 'ranking') openTagRanking();
  if (page === 'review') openVerificationList();
  if (page === 'moderation') openModeration();
  if (event) document.querySelector('#main-content').focus({ preventScroll: true });
  window.scrollTo({ top: 0 });
}

function emptyState(title, body, action) {
  const message = element('div', { class: 'empty-state' }, [
    element('span', { class: 'empty-symbol', 'aria-hidden': 'true' }),
    element('h3', {}, [title]),
    element('p', {}, [body]),
  ]);
  if (action) message.append(action);
  return message;
}

function noteCard(key) {
  const id = isCloudNote(key) ? key.slice(6) : key;
  return catalog.get(id) || storedNote(key)?.eventCard;
}

function openNote(card, eventCard) {
  if (!hasVisitNote(card.id)) {
    state.notes[card.id] = { before: '', during: '', after: '',
      ...(eventCard ? { eventCard } : {}) };
    storeState('見学メモに追加しました');
  }
  activeNote = state.notes[card.id] ? card.id : 'cloud/' + card.id;
  if (dialog.open) dialog.close('navigate');
  if (getPage() === 'notes') renderNotes();
  else location.hash = 'notes';
}

function openEventNote(event, school) {
  const card = {
    id: 'event-' + event.id, school: school.name, title: event.activities?.[0]?.text || event.title,
    event: event.title, eventDate: event.date,
  };
  openNote(card, card);
}

function renderNotes() {
  const saved = noteKeys();
  if (saved.length === 0) {
    noteLayout.replaceChildren(emptyState('気になる授業を保存しよう', 'カードを開くと、見学メモに追加できます。', link('授業を探す', '#explore')));
    return;
  }
  if (!saved.includes(activeNote)) activeNote = saved[0];
  const selectors = saved.map((id) => {
    const card = noteCard(id);
    const item = element('button', {
      type: 'button',
      class: 'note-selector',
      'aria-pressed': String(id === activeNote),
    }, [
      element('strong', {}, [card.school]),
      element('span', {}, [card.title]),
      element('span', {}, [eventLabel(card)]),
      element('span', { class: 'note-storage-label' }, [isCloudNote(id) ? '自分だけのクラウド' : 'この端末']),
    ]);
    item.addEventListener('click', () => {
      activeNote = id;
      renderNotes();
      noteLayout.querySelector('.note-selector[aria-pressed="true"]').focus();
    });
    return item;
  });

  const card = noteCard(activeNote);
  const noteKey = activeNote;
  const cloud = isCloudNote(noteKey);
  const record = storedNote(noteKey);
  const editFields = fields.map(({ key, label, placeholder }) => {
    const id = 'note-' + key;
    const textarea = element('textarea', { id, name: key, maxlength: '600', rows: '3', placeholder });
    textarea.value = record[key] ?? '';
    return element('div', { class: 'note-field' }, [element('label', { for: id }, [label]), textarea]);
  });

  const destination = element('select', { id: 'note-destination', name: 'destination' });
  addFilterOptions(destination, { local: 'この端末', ...(communityAvailable ? { cloud: '自分だけのクラウド' } : {}) });
  destination.value = cloud ? 'cloud' : 'local';
  const saveStatus = element('p', { class: 'quiet', 'aria-live': 'polite' });
  const form = element('form', { class: 'panel note-editor' }, [
    element('p', { class: 'quiet' }, [card.school]),
    element('h2', {}, [card.title]),
    element('p', { class: 'quiet note-event' }, [eventLabel(card)]),
    ...editFields,
    element('div', { class: 'note-field' }, [element('label', { for: 'note-destination' }, ['保存先']), destination]),
    element('p', { class: 'quiet' }, ['保存先を変えると、入力した内容をもう一方へコピーします。']),
    element('div', { class: 'form-actions' }, [
      element('button', { class: 'button primary', type: 'submit' }, ['メモを保存']),
      button('メモを削除', 'subtle', async () => {
        if (!window.confirm('選んだ保存先の見学メモを削除しますか？')) return;
        try {
          if (cloud) {
            await removeCloudVisitNote(card, record);
            notify('クラウドのメモを削除しました。');
          } else {
            delete state.notes[card.id];
            storeState('この端末の見学メモを削除しました。');
          }
          renderNav();
          if (getPage() === 'notes' && activeNote === noteKey) renderNotes();
        } catch (error) {
          saveStatus.textContent = error instanceof VisitNoteConflict
            ? '別の端末で更新されています。開き直して確認してください。' : 'メモを削除できませんでした。';
        }
      }),
    ]),
    saveStatus,
    ...(communityAvailable && eventIdForVisitNote(card.id) ? [
      element('div', { class: 'note-publication-action' }, [
        button('公開する感想を書く', 'secondary compact', () => openVisitPublication(card)),
        element('p', { class: 'quiet' }, ['ここで編集した見学メモは非公開です。']),
      ]),
    ] : []),
  ]);
  form.addEventListener('input', () => { form.dataset.dirty = ''; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const contents = Object.fromEntries(fields.map(({ key }) => [key, String(data.get(key)).trim()]));
    const targetCloud = data.get('destination') === 'cloud';
    const saveButton = form.querySelector('[type="submit"]');
    saveButton.disabled = true;
    saveStatus.textContent = '保存しています。';
    try {
      if (targetCloud) {
        if (!await saveCloudVisitNote(card, contents, cloud ? record : undefined)) {
          saveStatus.textContent = '接続中のアカウントが変わりました。保存先を確認してください。';
          saveButton.disabled = false;
          return;
        }
        notify('自分だけのクラウドに保存しました。');
      } else {
        if (cloud && state.notes[card.id]) throw new VisitNoteConflict();
        state.notes[card.id] = { ...contents, ...(record.eventCard ? { eventCard: record.eventCard } : {}) };
        storeState('この端末に保存しました。');
      }
      if (getPage() === 'notes' && activeNote === noteKey) {
        activeNote = targetCloud ? 'cloud/' + card.id : card.id;
        renderNotes();
        noteLayout.querySelector('[type="submit"]').focus();
      }
      renderNav();
    } catch (error) {
      saveStatus.textContent = error instanceof VisitNoteConflict
        ? '保存先に別の版があります。保存先のメモを開いて、内容を確認してください。'
        : error.code === 'permission-denied' ? 'クラウド保存は準備中です。この端末には保存できます。'
          : 'メモを保存できませんでした。入力した内容を残しています。';
      saveButton.disabled = false;
    }
  });

  noteLayout.replaceChildren(
    element('aside', { class: 'panel notes-sidebar', 'aria-label': '保存した授業' }, [
      element('h2', {}, ['保存した授業']),
      ...selectors,
    ]),
    form,
  );

  if (saved.length > 1) {
    noteLayout.append(
      element('section', { class: 'compare panel', 'aria-labelledby': 'compare-title' }, [
        element('h2', { id: 'compare-title' }, ['見学メモを比べる']),
        element('div', { class: 'comparison-grid' }, saved.map((id) => {
          const item = noteCard(id);
          return element('article', { class: 'comparison-item' }, [
            element('h3', {}, [item.school]),
            element('p', { class: 'quiet' }, [item.title]),
            element('p', { class: 'quiet' }, [eventLabel(item) + (isCloudNote(id) ? '　クラウド' : '　この端末')]),
            element('dl', {}, fields.flatMap(({ key, label }) => [
              element('dt', {}, [label]),
              element('dd', {}, [storedNote(id)[key] || '未記入']),
            ])),
          ]);
        })),
      ]),
    );
  }
}

function officialLink(value) {
  try {
    const url = new URL(value);
    if ((url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password) return url.href;
  } catch {
    return null;
  }
  return null;
}

function newRepositoryIssue() {
  const repository = window.schoolSiteConfig?.repository;
  return repository ? new URL('https://github.com/' + repository + '/issues/new') : null;
}

const publicationContact = newRepositoryIssue();
if (publicationContact) {
  document.querySelector('#publication-contact').href = publicationContact.href;
}

function requestIssue(request) {
  const issue = newRepositoryIssue();
  if (!issue) {
    notify('申請先を読み込めませんでした。ページを更新してください。');
    return;
  }
  issue.searchParams.set('title', '掲載リクエスト ' + request.school);
  issue.searchParams.set('body', [
    '### 学校名', request.school, '', '### 都道府県', request.prefecture || '未記入', '',
    '### 学校コード', request.code || '未記入', '', '### 気になる学科・分野', request.field || '未記入', '',
    '### 公式ページのURL', request.url || '未記入',
  ].join('\n'));
  window.open(issue.href, '_blank', 'noopener,noreferrer');
}

function prefillSchoolRequest(school) {
  requestForm.elements.school.value = school.name;
  requestForm.elements.prefecture.value = school.prefecture || '';
  requestForm.dataset.schoolCode = school.code;
  location.hash = 'request';
}

requestForm.elements.school.addEventListener('input', () => { delete requestForm.dataset.schoolCode; });
requestForm.elements.prefecture.addEventListener('input', () => { delete requestForm.dataset.schoolCode; });

function renderRequests() {
  document.querySelector('#download-requests').disabled = state.requests.length === 0;
  document.querySelector('#request-list').replaceChildren(...(state.requests.length ? state.requests.map((request, index) =>
    element('article', { class: 'request-row' }, [
      element('div', {}, [
        element('h3', {}, [request.school]),
        ...(request.prefecture ? [element('p', { class: 'muted' }, [request.prefecture])] : []),
        ...(request.field ? [element('p', { class: 'muted' }, [request.field])] : []),
        ...(officialLink(request.url) ? [link('添付した公式ページ', officialLink(request.url), true)] : []),
      ]),
      element('div', { class: 'request-actions' }, [button('申請を開く', 'secondary compact', () => requestIssue(request)),
      button('削除', 'subtle', () => {
        if (!window.confirm('この掲載要望を削除しますか？')) return;
        state.requests.splice(index, 1);
        storeState('掲載要望を削除しました');
        renderRequests();
      })]),
    ]),
  ) : [element('p', { class: 'muted' }, ['保存した下書きはまだありません。'])]));
}

requestForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(requestForm);
  const school = String(data.get('school')).trim();
  const prefecture = String(data.get('prefecture')).trim();
  const field = String(data.get('field')).trim();
  const url = String(data.get('url')).trim();
  if (!school) {
    notify('学校名を入力してください');
    requestForm.elements.school.focus();
    return;
  }
  if (url && !officialLink(url)) {
    notify('http または https で始まる公式ページを入力してください');
    requestForm.elements.url.focus();
    return;
  }
  const existing = state.requests.findIndex((item) =>
    item.school.normalize('NFKC') === school.normalize('NFKC') &&
    (item.prefecture || '').normalize('NFKC') === prefecture.normalize('NFKC') &&
    item.field.normalize('NFKC') === field.normalize('NFKC'),
  );
  const request = { school, prefecture, field, url, code: requestForm.dataset.schoolCode || '' };
  requestIssue(request);
  if (existing >= 0) state.requests[existing] = request;
  else state.requests.unshift(request);
  storeState('申請の下書きを保存しました。送信はGitHubで行います。');
  requestForm.reset();
  delete requestForm.dataset.schoolCode;
  renderRequests();
});

document.querySelector('#download-requests').addEventListener('click', () => {
  if (!state.requests.length) return;
  const contents = state.requests.map(({ school, prefecture, field, url }) => [school, prefecture, field, url].filter(Boolean).join('\n')).join('\n\n');
  const file = new Blob(['授業からえらぶ 掲載リクエスト\n\n', contents, '\n'], { type: 'text/plain;charset=utf-8' });
  const fileUrl = URL.createObjectURL(file);
  const download = element('a', { href: fileUrl, download: '掲載リクエスト.txt' });
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(fileUrl), 1000);
});

document.querySelector('#close-dialog').addEventListener('click', () => dialog.close('dismiss'));
dialog.addEventListener('click', (event) => {
  if (event.target === dialog && (event.clientX < dialog.getBoundingClientRect().left ||
    event.clientX > dialog.getBoundingClientRect().right ||
    event.clientY < dialog.getBoundingClientRect().top ||
    event.clientY > dialog.getBoundingClientRect().bottom)) dialog.close('dismiss');
});
dialog.addEventListener('close', () => {
  if (dialog.returnValue !== 'navigate') lastOpener?.focus();
  dialog.returnValue = '';
});
document.querySelector('.skip-link').addEventListener('click', (event) => {
  event.preventDefault();
  document.querySelector('#main-content').focus();
});
navToggle.addEventListener('click', () => {
  navToggle.setAttribute('aria-expanded', String(navToggle.getAttribute('aria-expanded') !== 'true'));
});
document.querySelector('#main-navigation').addEventListener('click', (event) => {
  if (event.target.closest('a')?.dataset.page === getPage() && navToggle.getAttribute('aria-expanded') === 'true') {
    navToggle.setAttribute('aria-expanded', 'false');
    navToggle.focus();
  }
});
document.querySelector('.site-header').addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && navToggle.getAttribute('aria-expanded') === 'true') {
    navToggle.setAttribute('aria-expanded', 'false');
    navToggle.focus();
  }
});
document.querySelector('#hero-find').addEventListener('click', () => {
  const heading = document.querySelector('#explore-events-title');
  heading.focus({ preventScroll: true });
  heading.scrollIntoView({ block: 'start' });
});
window.addEventListener('hashchange', route);
renderCatalog();
route();
