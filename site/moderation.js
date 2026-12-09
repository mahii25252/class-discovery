const moderation = Object.fromEntries([
  'access', 'dashboard', 'status', 'refresh', 'manual-count', 'manual-list', 'ready-count', 'ready-list',
  'batch-actions', 'select-all', 'approve-selected', 'more',
].map((name) => [name, document.querySelector('#moderation-' + name)]));
const moderationPageSizes = { tags: 30, reviews: 100 };
const batchProofHours = 48;
let moderationRequest = 0;
let moderationPage;

function setModerationAccess(message) {
  moderation.access.textContent = message;
  for (const id of ['moderation-nav', 'ranking-moderation-link', 'moderation-dashboard']) {
    document.getElementById(id).hidden = !canReviewTags;
  }
  if (!canReviewTags) {
    moderationRequest++;
    moderationPage = undefined;
    moderation['select-all'].disabled = false;
    moderation['manual-list'].replaceChildren();
    moderation['ready-list'].replaceChildren();
  }
}

async function openModeration() {
  setCommunityAccount();
  if (!communityAvailable) {
    setModerationAccess('審査機能は公開準備中です。');
    return;
  }
  try {
    await connectCommunity();
    if (canReviewTags && getPage() === 'moderation') await loadModeration();
  } catch {
    setModerationAccess('審査機能に接続できませんでした。');
  }
}

function moderationQuery(db, fs, collection, field, status, size, cursor) {
  return fs.getDocsFromServer(fs.query(fs.collection(db, collection), fs.where(field, '==', status),
    fs.orderBy(fs.documentId()), ...(cursor ? [fs.startAfter(cursor)] : []), fs.limit(size)));
}

function activityBatchBlocker(review, event, assessment, current, hasOtherProposal = false) {
  if (review.field !== 'evidence' || !['present', 'absent'].includes(review.activity)) return '個別に内容を確認';
  if (!event || event.date < japanDate() || event.status === 'cancelled') return '終了・中止または掲載外の開催回';
  if (current && current.activity !== 'unknown') return '掲載済みの判定と照合が必要';
  if (hasOtherProposal) return '同じ開催回に複数の提案';
  if (review.incorrect > 0) return '「正しくない」の投票あり';
  if (assessment?.verdict === 'conflict') return '公式案内と不一致の可能性';
  const proof = assessment?.activity_proof;
  const age = Date.now() - Date.parse(assessment?.checked_at);
  if (!proof || !(age >= 0 && age < batchProofHours * 3600000)) return '同じ開催回の根拠を要確認';
  const start = (event.time || event.form_time || '').split('〜', 1)[0];
  if (proof.activity !== review.activity || proof.date !== event.date || proof.start !== start ||
      proof.official_url !== event.official_url || proof.proposal_url !== review.sourceUrl ||
      proof.proposal_excerpt !== review.excerpt || !officialLink(proof.url) || !proof.text) {
    return '掲載内容と根拠を要照合';
  }
  return '';
}

async function loadModeration({ more = false, feedback = '' } = {}) {
  if (!canReviewTags) return;
  const request = ++moderationRequest;
  moderation.refresh.disabled = true;
  moderation.more.disabled = true;
  moderation.status.textContent = '審査待ちの提案を読み込んでいます。';
  try {
    const { db, fs } = await connectCommunity();
    const previous = more ? moderationPage : null;
    const tagsCursor = previous?.tagsCursor;
    const reviewsCursor = previous?.reviewsCursor;
    const [catalog, decisions, tags, reviews] = await Promise.all([
      verificationCatalog({ fresh: true }), fs.getDocsFromServer(fs.collection(db, 'activityDecisions')),
      previous && !tagsCursor ? null : moderationQuery(db, fs, 'tagProposals', 'status', 'pending', moderationPageSizes.tags, tagsCursor),
      previous && !reviewsCursor ? null : moderationQuery(db, fs, 'reviewQueue', 'state', 'open', moderationPageSizes.reviews, reviewsCursor),
    ]);
    if (request !== moderationRequest) return;
    const current = new Map(decisions.docs.map((doc) => [doc.id, doc.data()]));
    const byEvent = new Map([...catalog.pastEvents, ...catalog.events].map((event) => [event.id, event]));
    const allTags = new Map(previous?.tags);
    const allReviews = new Map(previous?.reviews);
    for (const tag of tags?.docs || []) allTags.set(tag.id, tag);
    for (const review of reviews?.docs || []) allReviews.set(review.id, review);
    const state = {
      db, fs, catalog, current, byEvent, tags: allTags, reviews: allReviews,
      tagsCursor: tags?.size === moderationPageSizes.tags ? tags.docs.at(-1) : null,
      reviewsCursor: reviews?.size === moderationPageSizes.reviews ? reviews.docs.at(-1) : null,
    };
    const pendingTags = [...allTags.values()].sort((first, second) => first.data().createdAt.toMillis() - second.data().createdAt.toMillis());
    let autoAdopted = 0;
    let tagFailures = 0;
    for (const entry of pendingTags) {
      if (request !== moderationRequest || getPage() !== 'moderation') return;
      const tag = entry.data();
      const event = byEvent.get(tag.eventId);
      const age = Date.now() - Date.parse(event?.checked_at);
      if (!event || event.date < japanDate() || !(age >= 0 && age < 36 * 3600000) ||
          !catalog.supportedTags[tag.eventId]?.includes(tag.field)) continue;
      try {
        const outcome = await reviewTagProposal(entry, 'approved', { automatic: true, refresh: false });
        if (outcome !== 'manual') allTags.delete(entry.id);
        if (outcome === 'approved') autoAdopted++;
      } catch {
        tagFailures++;
      }
    }
    if (request !== moderationRequest) return;
    moderationPage = state;
    renderModeration(state);
    moderation.status.textContent = [feedback, autoAdopted ? `公式根拠のあるタグを${autoAdopted}件自動採用しました。` : '',
      tagFailures ? `タグ${tagFailures}件を保存できませんでした。再読み込みで再試行できます。` : ''].filter(Boolean).join(' ');
    if (autoAdopted) loadApprovedEventTags();
  } catch {
    if (request === moderationRequest) moderation.status.textContent = '提案を読み込めませんでした。再読み込みしてください。';
  } finally {
    if (request === moderationRequest) {
      moderation.refresh.disabled = false;
      moderation.more.disabled = false;
    }
  }
}

function renderModeration(state) {
  const { tags, reviews, byEvent, catalog, current } = state;
  const evidenceCounts = new Map();
  for (const entry of reviews.values()) {
    const { eventId, field, activity } = entry.data();
    if (field === 'evidence' && activity) evidenceCounts.set(eventId, (evidenceCounts.get(eventId) || 0) + 1);
  }
  const item = (entry, kind, reason = '') => {
    const data = entry.data();
    const event = byEvent.get(data.eventId);
    const assessment = catalog.assessments[kind === 'tag' ? data.eventId + '_' + data.field : entry.id];
    const school = event && catalog.byCode.get(event.school_code);
    return { entry, data, kind, event, school, assessment, reason };
  };
  const manual = [...tags.values()].map((entry) => item(entry, 'tag', '公式の体験内容と提案タグを照合'));
  const ready = [];
  for (const entry of reviews.values()) {
    const data = entry.data();
    // Field tags are handled above. An event check starts receiving attention after its first vote.
    if (data.field !== 'evidence' && (data.field !== 'event' || !(data.correct || data.incorrect))) continue;
    const record = item(entry, 'review');
    record.reason = activityBatchBlocker(data, record.event, record.assessment, current.get(data.eventId),
      evidenceCounts.get(data.eventId) > 1);
    (record.reason ? manual : ready).push(record);
  }
  const urgency = (record) => (record.data.incorrect || record.assessment?.verdict === 'conflict') ? 0 : 1;
  manual.sort((first, second) => urgency(first) - urgency(second) ||
    (first.event?.date || '9999').localeCompare(second.event?.date || '9999'));
  moderation['manual-count'].textContent = `${manual.length}件`;
  moderation['ready-count'].textContent = `${ready.length}件`;
  moderation['manual-list'].replaceChildren(...(manual.length ? manual.map((record) => moderationRow(record)) :
    [element('p', { class: 'quiet' }, ['個別に判断する提案はありません。'])]));
  moderation['ready-list'].replaceChildren(...(ready.length ? ready.map((record) => moderationRow(record, true)) :
    [element('p', { class: 'quiet' }, ['一括承認できる体験授業の提案はありません。'])]));
  moderation['batch-actions'].hidden = !ready.length;
  moderationPage.ready = new Map(ready.map((record) => [record.entry.id, record]));
  moderation.more.hidden = !(state.tagsCursor || state.reviewsCursor);
  updateBatchSelection();
}

function moderationRow(record, ready = false) {
  const { entry, data, kind, event, school, assessment, reason } = record;
  const tag = kind === 'tag';
  const label = tag ? '分野タグ · ' + eventFields[data.field] :
    choicesForActivity[data.activity] || (data.field === 'event' ? '開催情報' : '体験内容の出典');
  const title = event ? eventTitle(event, school) : '現在のカタログにない開催回';
  const heading = element('h3', {}, [title]);
  const proof = ready ? assessment.activity_proof : null;
  const body = element('div', { class: 'moderation-row-body' }, [
    element('p', { class: 'moderation-row-label' }, [label]), heading,
    ...(event ? [element('p', { class: 'quiet' }, [[formatDate(event.date), event.time || event.form_time].filter(Boolean).join('　')])] : []),
    ...(reason ? [element('p', { class: 'moderation-reason' }, [reason])] : []),
    ...(!tag && (data.correct || data.incorrect) ? [element('p', { class: 'quiet' }, [reviewSummary(data)])] : []),
    ...(proof ? [element('blockquote', { class: 'evidence-quote' }, [proof.text]), link('公式の根拠を開く', proof.url, true)] : []),
    ...(!proof && data.excerpt ? [element('blockquote', { class: 'evidence-quote' }, [data.excerpt])] : []),
    ...(!proof && assessment ? [element('p', { class: 'quiet' }, [aiAssessment(assessment)])] : []),
  ]);
  const actions = element('div', { class: 'moderation-row-actions' });
  if (ready) {
    const checkbox = element('input', { type: 'checkbox', value: entry.id, 'data-activity-selection': '',
      'aria-label': `${title}、${label}を選択` });
    checkbox.addEventListener('change', updateBatchSelection);
    actions.append(element('label', { class: 'moderation-check' }, [checkbox, '選択']));
  }
  if (event) actions.append(button('出典と判定を見る', 'secondary compact', () =>
    openVerification(event, school, data.field, assessment, tag ? undefined : entry.id)));
  if (tag) {
    const decide = (decision) => async () => {
      for (const control of actions.querySelectorAll('button')) control.disabled = true;
      try {
        const outcome = await reviewTagProposal(entry, decision);
        loadModeration({ feedback: { approved: 'タグを採用しました。', rejected: 'タグを見送りました。',
          reviewed: 'このタグはすでに審査済みです。' }[outcome] });
      } catch {
        moderation.status.textContent = 'タグの審査結果を保存できませんでした。';
        for (const control of actions.querySelectorAll('button')) control.disabled = false;
      }
    };
    if (event && event.date >= japanDate() && event.status !== 'cancelled') {
      actions.append(button('採用', 'secondary compact', decide('approved')));
    }
    actions.append(button('見送り', 'secondary compact', decide('rejected')));
  }
  return element('article', { class: 'moderation-row' }, [body, actions]);
}

function batchChoices() {
  return [...moderation['ready-list'].querySelectorAll('[data-activity-selection]')];
}

function updateBatchSelection() {
  const choices = batchChoices();
  const selected = choices.filter((choice) => choice.checked).length;
  moderation['select-all'].checked = selected > 0 && selected === choices.length;
  moderation['select-all'].indeterminate = selected > 0 && selected < choices.length;
  moderation['approve-selected'].disabled = !selected;
  moderation['approve-selected'].textContent = selected ? `選択した${selected}件を承認` : '選択した提案を承認';
}

async function approveModerationSelection() {
  if (!canReviewTags || !moderationPage || moderation.refresh.disabled) return;
  const request = moderationRequest;
  const { db, fs, ready } = moderationPage;
  const selected = batchChoices().filter((choice) => choice.checked).map((choice) => ready.get(choice.value));
  for (const control of [...batchChoices(), moderation['select-all'], moderation['approve-selected'],
    moderation.refresh, moderation.more]) control.disabled = true;
  moderation.status.textContent = '選択した提案を承認しています。';
  const results = { approved: 0, review: 0, error: 0 };
  let calendar;
  try {
    calendar = await catalogJson('events');
  } catch {
    if (request === moderationRequest) {
      moderation['select-all'].disabled = false;
      loadModeration({ feedback: '最新の公式根拠を読み込めず、承認を保留しました。' });
    }
    return;
  }
  const currentEvents = new Map(calendar.events.map((event) => [event.id, event]));
  for (const record of selected) {
    if (request !== moderationRequest || !canReviewTags) return;
    try {
      const event = currentEvents.get(record.event.id);
      const assessment = calendar.review_assessments?.[record.entry.id];
      if (activityBatchBlocker(record.data, event, assessment)) {
        results.review++;
        continue;
      }
      const proposals = await fs.getDocsFromServer(fs.query(fs.collection(db, 'reviewQueue'),
        fs.where('eventId', '==', event.id), fs.limit(100)));
      const hasOther = proposals.size === 100 || proposals.docs.some((other) => {
        const data = other.data();
        return other.id !== record.entry.id && data.state === 'open' && data.field === 'evidence' && data.activity;
      });
      const outcome = await decideActivity(db, fs, record.entry.ref, 'verified', { refresh: false,
        batchCheck: (review, current) => !activityBatchBlocker(review, event, assessment, current, hasOther) });
      results[outcome === null ? 'review' : 'approved']++;
    } catch {
      results.error++;
    }
  }
  if (request !== moderationRequest) return;
  moderation['select-all'].disabled = false;
  if (results.approved) {
    await loadActivityDecisions(db, fs);
    refreshReviewedCards();
  }
  const feedback = [`${results.approved}件を承認しました。`,
    results.review ? `${results.review}件は状況が変わったため個別に確認してください。` : '',
    results.error ? `${results.error}件は保存できませんでした。` : ''].filter(Boolean).join(' ');
  loadModeration({ feedback });
}

moderation.refresh.addEventListener('click', () => loadModeration());
moderation.more.addEventListener('click', () => loadModeration({ more: true }));
moderation['select-all'].addEventListener('change', () => {
  for (const choice of batchChoices()) choice.checked = moderation['select-all'].checked;
  updateBatchSelection();
});
moderation['approve-selected'].addEventListener('click', approveModerationSelection);
