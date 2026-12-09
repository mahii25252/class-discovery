const verificationDialog = document.querySelector('#verification-dialog');
const verificationContent = document.querySelector('#verification-content');
const verificationLabels = { open: '確認待ち', verified: '確認済み', needs_correction: '要修正' };
let verificationRequest = 0;
let verificationListRequest = 0;
let verificationMode = 'submissions';
const activityDecisions = new Map();
const choicesForActivity = {
  present: '体験授業あり',
  absent: '体験授業なし',
  unknown: '公式案内では確認できない',
};

function activityState(event) {
  return activityDecisions.get(event.id)?.activity || (event.activities?.length ? 'extracted' : 'unverified');
}

function activityBadge(event) {
  const state = activityState(event);
  const labels = { ...choicesForActivity, extracted: '体験内容の掲載あり', unverified: '体験授業は未確認' };
  const label = state === 'unverified' && flyerActivities(event).length ? 'チラシに体験情報あり' : labels[state];
  return element('span', { class: 'activity-badge activity-' + state }, [label]);
}

async function loadActivityDecisions(db, fs) {
  try {
    const decisions = await fs.getDocs(fs.collection(db, 'activityDecisions'));
    activityDecisions.clear();
    for (const row of decisions.docs) activityDecisions.set(row.id, row.data());
  } catch (error) {
    if (error.code !== 'permission-denied') notify('体験授業の確認結果を読み込めませんでした。');
  }
}

function refreshReviewedCards() {
  if (!loadedSchoolCatalog) return;
  const open = new Set([...document.querySelectorAll('#explore-events details[open]')].map((card) => card.dataset.eventId));
  renderSchoolCatalog();
  renderExploreEvents();
  for (const card of document.querySelectorAll('#explore-events details')) card.open = open.has(card.dataset.eventId);
}


function reviewRef(db, fs, eventId, field) {
  return fs.doc(db, 'reviewQueue', eventId + '_' + field);
}

async function reviewVotingEnabled(db, fs) {
  try {
    await fs.getDocFromServer(fs.doc(db, 'reviewQueue', 'availability'));
    return true;
  } catch (error) {
    if (error.code === 'permission-denied') return false;
    throw error;
  }
}

function newReview(fs, eventId, field) {
  return {
    eventId, field, state: 'open', correct: 0, incorrect: 0,
    createdAt: fs.serverTimestamp(), updatedAt: fs.serverTimestamp(),
  };
}

function reviewSummary(review) {
  return review ? `${verificationLabels[review.state]}　正しい ${review.correct}票／正しくない ${review.incorrect}票`
    : 'まだ投票はありません。';
}

function aiAssessment(item) {
  const labels = { supported: '公式の根拠あり', unclear: '判断材料不足', conflict: '不一致の可能性' };
  if (!item || !labels[item.verdict]) return 'AI確認は未実施です。';
  const checked = item.checked_at?.slice(0, 10);
  return `AIの参考判定　${labels[item.verdict]}${checked ? '（' + formatDate(checked) + ' 確認）' : ''}　${item.reason}`;
}

const activityRecheckSlots = ['0', '1', '2', '3', '4'];
const recentActivityRechecks = new Set();

async function requestActivityRecheck(event) {
  const user = await signInForTags();
  const { db, fs } = await connectCommunity();
  const owner = fs.doc(db, 'evidenceReviewOwners', event.id, 'accounts', user.uid);
  const slots = activityRecheckSlots.map((slot) => fs.doc(db, 'activityRecheckLimits', user.uid, 'slots', slot));
  return fs.runTransaction(db, async (tx) => {
    const [submission, ...recent] = await Promise.all([tx.get(owner), ...slots.map((slot) => tx.get(slot))]);
    const proposalId = submission.data()?.reviewId || '';
    if (!proposalId && activityState(event) !== 'absent') return { needsEvidence: true };
    const now = Date.now();
    const unused = recent.findIndex((snapshot) => !snapshot.exists());
    const slot = unused >= 0 ? unused : recent.findIndex((snapshot) =>
      now - snapshot.data().requestedAt.toMillis() >= 60000);
    if (slot < 0) {
      const earliest = Math.min(...recent.map((snapshot) => snapshot.data().requestedAt.toMillis()));
      return { wait: Math.max(1, Math.ceil((earliest + 60000 - now) / 1000)) };
    }
    const requestId = proposalId || event.id;
    const requestedAt = fs.serverTimestamp();
    tx.set(slots[slot], { requestedAt, requestId });
    tx.set(fs.doc(db, 'activityRecheckRequests', requestId), {
      eventId: event.id, proposalId, slot: activityRecheckSlots[slot], requestedAt,
    });
    return { attached: Boolean(proposalId) };
  });
}

function activityRecheckControl(event, school) {
  const state = activityState(event);
  if (!communityAvailable || !['absent', 'unknown', 'unverified'].includes(state) || !officialLink(event.official_url)) return [];
  const latest = loadedSchoolCatalog?.activityRechecks?.[event.id];
  const pending = recentActivityRechecks.has(event.id);
  const status = element('p', { class: 'quiet', 'aria-live': 'polite' }, [
    pending ? 'AI再確認を受け付けました。' : (state === 'absent' ? '1分に5回まで。投稿済みの出典や引用はAIにも送ります。'
      : '公式の根拠を投稿した開催回を、1分に5回まで再確認できます。'),
  ]);
  const action = button('AIに体験授業の再確認を依頼', 'secondary compact', async () => {
    action.disabled = true;
    try {
      const result = await requestActivityRecheck(event);
      if (result.needsEvidence) {
        status.replaceChildren('この開催回は未確認です。先に公式の根拠を投稿してください。 ',
          button('公式の根拠を投稿する', 'secondary compact', () => openEvidenceSubmission(event, school)));
        return;
      }
      if (result.wait) {
        status.textContent = `再確認の上限に達しました。約${result.wait}秒後にもう一度お試しください。`;
        return;
      }
      recentActivityRechecks.add(event.id);
      status.textContent = result.attached
        ? '提出済みの根拠を添えて受け付けました。次回以降の自動確認で結果が反映されます。'
        : '受け付けました。次回以降の自動確認で結果が反映されます。';
    } catch (error) {
      status.textContent = error.code === 'permission-denied'
        ? '再確認を受け付けられませんでした。表示を更新し、少し待ってからお試しください。'
        : '再確認を送れませんでした。Googleログインと接続をご確認ください。';
    } finally {
      action.disabled = false;
    }
  });
  const result = latest ? element('div', { class: 'activity-recheck-result' }, [
    element('p', { class: 'quiet' }, [`AIの再確認（参考）　${choicesForActivity[latest.activity] || choicesForActivity.unknown}`]),
    ...(latest.evidence ? evidenceItems([latest.evidence], 'event-evidence') : []),
  ]) : null;
  return [element('div', { class: 'activity-recheck' }, [...(result ? [result] : []), action, status])];
}

async function verificationCatalog({ fresh = false } = {}) {
  if (!fresh && loadedSchoolCatalog) return loadedSchoolCatalog;
  const [calendar, directory] = await Promise.all([catalogJson('events'), catalogJson('schools')]);
  return {
    events: calendar.events, pastEvents: calendar.past_events || [],
    byCode: new Map(directory.schools.map((school) => [school.code, school])),
    assessments: calendar.review_assessments || {},
    supportedTags: calendar.supported_tags || {},
  };
}

async function openVerificationList() {
  const request = ++verificationListRequest;
  const list = document.querySelector('#verification-list');
  const status = document.querySelector('#verification-status');
  list.replaceChildren();
  status.textContent = '確認待ちの情報を読み込んでいます。';
  try {
    const { db, fs } = await connectCommunity();
    if (!await reviewVotingEnabled(db, fs)) {
      if (request === verificationListRequest) status.textContent = '投票機能は公開準備中です。';
      return;
    }
    const [catalog, snapshot] = await Promise.all([
      verificationCatalog(),
      verificationMode === 'submissions'
        ? fs.getDocs(fs.query(fs.collection(db, 'reviewQueue'), fs.orderBy('updatedAt', 'desc'), fs.limit(60)))
        : loadActivityDecisions(db, fs),
    ]);
    if (request !== verificationListRequest) return;
    if (verificationMode === 'unverified') {
      const events = catalog.events.filter((event) => event.date >= japanDate() && event.status !== 'cancelled' &&
        ['unknown', 'unverified', 'extracted'].includes(activityState(event)) && officialLink(event.official_url));
      const unconfirmed = events.filter((event) => activityState(event) !== 'extracted');
      const withListing = events.filter((event) => activityState(event) === 'extracted');
      const selected = [...unconfirmed.slice(0, 18), ...withListing.slice(0, 6)];
      for (const event of selected) {
        const school = catalog.byCode.get(event.school_code);
        list.append(element('article', { class: 'verification-row' }, [
          element('div', {}, [
            element('h2', {}, [eventTitle(event, school)]),
            element('p', { class: 'quiet' }, [formatDate(event.date)]),
            activityBadge(event),
          ]),
          button('体験授業を判定する', 'secondary compact', () => openEvidenceSubmission(event, school)),
        ]));
      }
      status.textContent = selected.length ? '参加前に確認したい回（最大24件）' : '確認できる開催予定はありません。';
      return;
    }
    const events = new Map([...catalog.events, ...catalog.pastEvents].map((event) => [event.id, event]));
    for (const row of snapshot.docs) {
      const review = row.data();
      const event = events.get(review.eventId);
      if (!event || (review.state === 'verified' && review.field !== 'evidence')) continue;
      const school = catalog.byCode.get(event.school_code);
      list.append(element('article', { class: 'verification-row' }, [
        element('div', {}, [
          element('h2', {}, [eventTitle(event, school)]),
          element('p', { class: 'quiet' }, [formatDate(event.date)]),
          element('span', { class: 'activity-badge activity-' + (review.activity || 'unverified') }, [
            choicesForActivity[review.activity] || (review.field === 'evidence' ? '体験内容の出典' : eventFields[review.field] || '掲載情報'),
          ]),
          element('p', { class: 'quiet' }, [reviewSummary(review)]),
        ]),
        button('出典と判定を見る', 'secondary compact',
          () => openVerification(event, school, review.field, catalog.assessments[row.id], row.id)),
      ]));
    }
    status.textContent = list.childElementCount ? '最近の確認依頼'
      : '確認待ちの投稿はありません。「授業を探す」から掲載情報を確認できます。';
  } catch {
    if (request === verificationListRequest) status.textContent = '確認依頼を読み込めませんでした。';
  }
}

function officialPreview(url, title = '学校の公式案内') {
  const safeUrl = officialLink(url);
  if (!safeUrl) return [];
  const preview = element('div', { class: 'verification-preview' }, [
    element('p', { class: 'quiet' }, ['埋め込み表示が制限されている学校は、公式案内を別タブで開いて確認できます。']),
    link('公式案内を別タブで開く', safeUrl, true),
  ]);
  const load = button('公式案内をここに表示', 'secondary compact', () => {
    load.replaceWith(element('iframe', {
      src: safeUrl, title, loading: 'lazy', referrerpolicy: 'no-referrer',
      sandbox: 'allow-scripts',
    }));
  });
  preview.prepend(load);
  return [preview];
}

async function voteOnReview(event, field, choice, itemId) {
  const user = await signInForTags();
  const { db, fs } = await connectCommunity();
  const ref = fs.doc(db, 'reviewQueue', itemId);
  if (field === 'event') {
    await fs.runTransaction(db, async (tx) => {
      if (!(await tx.get(ref)).exists()) tx.set(ref, newReview(fs, event.id, field));
    });
  }
  const ballot = fs.doc(ref, 'votes', user.uid);
  return fs.runTransaction(db, async (tx) => {
    const [entry, existing] = await Promise.all([tx.get(ref), tx.get(ballot)]);
    if (existing.exists()) return 'already';
    if (entry.data()?.state !== 'open') return 'closed';
    tx.set(ballot, { choice, createdAt: fs.serverTimestamp() });
    tx.update(ref, { [choice]: fs.increment(1), updatedAt: fs.serverTimestamp() });
    return 'voted';
  });
}

async function openVerification(event, school, field, assessment, itemId) {
  const request = ++verificationRequest;
  const key = itemId || event.id + '_' + field;
  const info = element('p', { class: 'quiet', 'aria-live': 'polite' }, ['投票状況を読み込んでいます。']);
  const message = element('p', { class: 'quiet', 'aria-live': 'polite' });
  const actions = element('div', { class: 'filters' });
  const { assessments } = loadedSchoolCatalog || {};
  verificationContent.replaceChildren(
    element('header', { class: 'verification-record' }, [
      element('h3', {}, [eventTitle(event, school)]),
      element('p', {}, ['開催日　' + formatDate(event.date) + (event.time ? '　開催時刻 ' + event.time : '')]),
      ...extraEventTimes(event).map((time) => element('p', { class: 'quiet' }, [time])),
      activityBadge(event),
    ]),
    ...(event.application_windows || []).map(applicationDates).filter(Boolean).map((date) => element('p', {}, [date])),
    element('p', {}, [field === 'event' ? '確認対象　開催日・体験内容・申込日程'
      : field === 'evidence' ? '確認対象　体験内容の出典' : '提案タグ　' + eventFields[field]]),
    ...(distinctActivities(event).length ? [evidenceItems(distinctActivities(event), 'event-evidence')] : []),
    ...flyerDetails(event),
    ...(event.benefits?.length ? [evidenceItems(event.benefits, 'event-evidence')] : []),
    ...(field !== 'evidence' ? officialPreview(event.official_url) : []),
    ...(field === 'event' ? [button('体験授業の有無・訂正を提案', 'primary compact',
      () => openEvidenceSubmission(event, school))] : []),
    ...(['event', 'evidence'].includes(field) ? activityRecheckControl(event, school) : []),
    info,
    element('p', { class: 'quiet' }, [aiAssessment(assessment || assessments?.[key])]),
    actions, message,
  );
  if (!verificationDialog.open) verificationDialog.showModal();

  try {
    const { db, fs } = await connectCommunity();
    if (!await reviewVotingEnabled(db, fs)) {
      if (request === verificationRequest) info.textContent = '投票機能は公開準備中です。';
      return;
    }
    const ref = fs.doc(db, 'reviewQueue', key);
    const snapshot = await fs.getDoc(ref);
    if (request !== verificationRequest) return;
    const review = snapshot.data();
    info.textContent = reviewSummary(review);
    if (review && field === 'evidence') {
      const checks = [
        element('h4', {}, ['投稿された判定と出典']),
        ...(review.activity ? [element('span', { class: 'activity-badge activity-' + review.activity }, [
          choicesForActivity[review.activity],
        ])] : []),
        ...(review.excerpt ? [element('blockquote', { class: 'evidence-quote' }, [review.excerpt])] : []),
      ];
      const verifiedUrl = evidenceUrl(review.sourceUrl, event, school);
      if (review.sourceUrl && !verifiedUrl) {
        checks.push(element('p', { class: 'quiet' }, ['投稿されたURLはこの学校の公式サイトとして開けません。']));
      }
      checks.push(...officialPreview(verifiedUrl || event.official_url, '体験内容の照合元'));
      info.before(element('section', { class: 'verification-evidence' }, checks));
    }
    if (!review && field !== 'event') {
      message.textContent = 'この提案は管理者が確認できます。';
      return;
    }
    if (!review || review.state === 'open') {
      for (const [choice, label] of [['correct', '正しい'], ['incorrect', '正しくない']]) {
        actions.append(button(label, 'secondary compact', async () => {
          for (const control of actions.children) control.disabled = true;
          try {
            const result = await voteOnReview(event, field, choice, key);
            if (request !== verificationRequest) return;
            info.textContent = reviewSummary((await fs.getDoc(ref)).data());
            message.textContent = result === 'voted' ? '投票を記録しました。'
              : result === 'already' ? 'この確認には投票済みです。' : 'この確認は終了しました。';
            actions.replaceChildren();
          } catch (error) {
            if (request !== verificationRequest) return;
            message.textContent = error.code === 'permission-denied' && field !== 'event'
              ? '自分の提案には投票できません。'
              : '投票を保存できませんでした。ログインや通信状況を確認してください。';
            for (const control of actions.children) control.disabled = false;
          }
        }));
      }
    }
    if (canReviewTags && review && (field === 'event' || field === 'evidence' || review.state === 'needs_correction')) {
      const decisions = review.state === 'open'
        ? [[review.activity ? '判定を採用する' : '確認済みにする', 'verified'],
          ['要修正にする', 'needs_correction']]
        : [['再確認に戻す', 'open']];
      for (const [label, state] of decisions) {
        actions.append(button(label, 'secondary compact', async () => {
          try {
            const points = review.activity ? await decideActivity(db, fs, ref, state) : 0;
            if (!review.activity) await fs.updateDoc(ref, { state, updatedAt: fs.serverTimestamp() });
            if (request !== verificationRequest) return;
            info.textContent = reviewSummary({ ...review, state });
            message.textContent = points ? '判定を反映し、投稿者に2ポイント付与しました。' : '審査結果を保存しました。';
            actions.replaceChildren();
          } catch {
            message.textContent = '審査結果を保存できませんでした。';
          }
        }));
      }
    }
  } catch {
    if (request === verificationRequest) info.textContent = '投票状況を読み込めませんでした。';
  }
}

async function decideActivity(db, fs, ref, state, { batchCheck, refresh = true } = {}) {
  const result = await fs.runTransaction(db, async (tx) => {
    const review = (await tx.get(ref)).data();
    if (!review || (state !== 'open' && review.state !== 'open')) return batchCheck ? null : 0;
    const decision = fs.doc(db, 'activityDecisions', review.eventId);
    const current = (await tx.get(decision)).data();
    if (batchCheck && !batchCheck(review, current)) return null;
    const duplicate = current?.activity === review.activity && (
      review.activity !== 'present' || !review.excerpt || review.excerpt === current.excerpt
    );
    const award = fs.doc(db, 'evidenceAwards', ref.id);
    let owner;
    if (state === 'verified' && !duplicate && ['present', 'absent'].includes(review.activity) && !(await tx.get(award)).exists()) {
      owner = (await tx.get(fs.doc(db, 'evidenceRewardOwners', ref.id))).data();
    }
    const updatedAt = fs.serverTimestamp();
    tx.update(ref, { state, updatedAt });
    if (state === 'verified' && !duplicate) {
      tx.set(decision, {
        reviewId: ref.id, activity: review.activity, sourceUrl: review.sourceUrl,
        excerpt: review.excerpt, updatedAt,
      });
      if (owner?.uid) {
        await addContributionPoints(tx, db, fs, owner.uid, owner.createdAt.toDate(), 2);
        tx.set(award, { points: 2, awardedAt: updatedAt });
      }
    } else if (state !== 'verified' && current?.reviewId === ref.id) {
      tx.delete(decision);
    }
    return owner?.uid ? 2 : 0;
  });
  if (refresh) {
    await loadActivityDecisions(db, fs);
    refreshReviewedCards();
    if (getPage() === 'ranking') openTagRanking();
  }
  return result;
}

function evidenceUrl(input, event, school) {
  if (!input) return '';
  try {
    const url = new URL(input);
    const normalizedHost = (value) => value.hostname.replace(/^www\./, '');
    const sources = [event.official_url, event.detail_url, school?.official_homepage, ...(event.source_urls || [])];
    const known = sources.filter(Boolean).map((source) => new URL(source));
    const scoped = known.some((base) => {
      if (normalizedHost(url) !== normalizedHost(base)) return false;
      const parts = base.pathname.split('/').filter(Boolean);
      const ohara = normalizedHost(base) === 'o-hara.ac.jp';
      const branchIndex = parts.slice(0, 3).findIndex((part) => ['site', 'school', 'schools', 'hp'].includes(part));
      const oharaSchool = ohara && parts[0] === 'osaka' && parts[1] === 'gakkou' && parts.length >= 3;
      if (base.hostname === 'sites.google.com' || branchIndex >= 0 || oharaSchool) {
        const size = oharaSchool ? 3 : Math.max(2, branchIndex + 2);
        return parts.length >= size && url.pathname.split('/').filter(Boolean).slice(0, size).join('/') === parts.slice(0, size).join('/');
      }
      if (ohara && (!parts.length || ['osaka', 'senmon'].includes(parts[0]))) return false;
      const scopedHomepage = school?.official_homepage && base.href === new URL(school.official_homepage).href;
      return !scopedHomepage || !parts.length || parts[0].includes('.') || url.pathname.split('/')[1] === parts[0];
    });
    if (!scoped || url.protocol !== 'https:' || url.username || url.password || url.port ||
      [...url.searchParams].some(([key, value]) => !['p', 'id', 'page_id'].includes(key) || !/^\d+$/.test(value)) ||
      url.href.length > 400) return '';
    return url.href;
  } catch {
    return '';
  }
}

async function openEvidenceSubmission(event, school) {
  const request = ++verificationRequest;
  const feedback = element('p', { class: 'quiet', 'aria-live': 'polite' }, ['出典投稿を準備しています。']);
  verificationContent.replaceChildren(element('h3', {}, [eventTitle(event, school)]), feedback);
  if (!verificationDialog.open) verificationDialog.showModal();

  try {
    const { db, fs } = await connectCommunity();
    await fs.getDocFromServer(fs.doc(db, 'evidenceReviewConfig', 'availability'));
    let letUsersJudgeActivity = true;
    try {
      await fs.getDocFromServer(fs.doc(db, 'evidenceReviewConfig', 'activity'));
    } catch (error) {
      if (error.code !== 'permission-denied') throw error;
      letUsersJudgeActivity = false;
    }
    if (request !== verificationRequest) return;
    feedback.textContent = '';
    const urlInput = element('input', { id: 'evidence-url', type: 'url', maxlength: '400',
      placeholder: 'https://…', autocomplete: 'off' });
    const quoteInput = element('textarea', { id: 'evidence-quote', maxlength: '280', rows: '4',
      placeholder: '例　体験授業ではゲームのキャラクターを動かすプログラミングに挑戦します。' });
    const optIn = element('input', { id: 'evidence-consent', type: 'checkbox', required: '' });
    const submit = element('button', { type: 'submit', class: 'button primary compact' }, ['審査に出す']);
    const activity = element('select', { id: 'evidence-activity', required: '' }, [
      element('option', { value: '' }, ['判定を選んでください']),
    ]);
    addFilterOptions(activity, choicesForActivity);
    const form = element('form', { class: 'tag-proposal evidence-form' }, [
      element('p', {}, [formatDate(event.date) + 'の開催回']),
      ...(letUsersJudgeActivity ? [
        element('label', { for: 'evidence-activity' }, ['体験授業の有無']), activity,
        element('p', { class: 'quiet' }, ['説明会のみと明記されていれば「なし」。案内に記載がなければ「公式案内では確認できない」。あり・なしの判定が採用されたら2ポイントです。']),
      ] : []),
      element('label', { for: 'evidence-url' }, ['根拠が載っている公式ページのURL']), urlInput,
      element('label', { for: 'evidence-quote' }, ['公式ページからの引用（280文字以内）']), quoteInput,
      element('label', { for: 'evidence-consent', class: 'verification-consent' }, [
        optIn, '公開されている内容だけを引用し、入力内容が審査ページに公開されることに同意します。',
      ]),
      submit, feedback,
    ]);
    verificationContent.append(form, ...officialPreview(event.official_url));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = urlInput.value.trim();
      const url = evidenceUrl(input, event, school);
      const excerpt = quoteInput.value.trim().replace(/\s+/g, ' ');
      if (input && !url) {
        feedback.textContent = 'この開催回を案内している学校の公式URLを入力してください。';
        return;
      }
      if ((!url && excerpt.length < 8) || (excerpt && /@|https?:\/\/|\d{2,4}-\d{2,4}-\d{4}/i.test(excerpt))) {
        feedback.textContent = '公式URLか8文字以上の引用を入力してください。連絡先やURLは引用欄に入れないでください。';
        return;
      }
      submit.disabled = true;
      try {
        const user = await signInForTags();
        const owner = fs.doc(db, 'evidenceReviewOwners', event.id, 'accounts', user.uid);
        const id = event.id + '_evidence_' + fs.doc(fs.collection(db, 'reviewQueue')).id;
        const ref = fs.doc(db, 'reviewQueue', id);
        const choice = letUsersJudgeActivity ? activity.value : '';
        const posted = await fs.runTransaction(db, async (tx) => {
          if ((await tx.get(owner)).exists()) return false;
          const createdAt = fs.serverTimestamp();
          tx.set(owner, { reviewId: id, createdAt });
          if (choice) tx.set(fs.doc(db, 'evidenceRewardOwners', id), { uid: user.uid, eventId: event.id, createdAt });
          tx.set(ref, {
            ...newReview(fs, event.id, 'evidence'), sourceUrl: url, excerpt, ...(choice ? { activity: choice } : {}),
          });
          return true;
        });
        if (request !== verificationRequest) return;
        if (posted) {
          form.replaceWith(element('p', { role: 'status' }, ['出典を審査に出しました。']), ...activityRecheckControl(event, school),
            button('投稿を確認する', 'secondary compact', () => openVerification(event, school, 'evidence', null, id)));
        } else {
          feedback.textContent = 'この開催回にはすでに出典を提案しています。';
        }
      } catch {
        feedback.textContent = '出典を投稿できませんでした。Googleログインと接続を確認してください。';
      } finally {
        submit.disabled = false;
      }
    });
  } catch (error) {
    if (request === verificationRequest) feedback.textContent = error.code === 'permission-denied'
      ? '出典の投稿は公開準備中です。' : '出典投稿を読み込めませんでした。';
  }
}

for (const control of document.querySelectorAll('[data-verification-mode]')) {
  control.addEventListener('click', () => {
    verificationMode = control.dataset.verificationMode;
    for (const item of document.querySelectorAll('[data-verification-mode]')) {
      item.setAttribute('aria-pressed', String(item === control));
    }
    openVerificationList();
  });
}

document.querySelector('#close-verification').addEventListener('click', () => verificationDialog.close());
verificationDialog.addEventListener('close', () => {
  verificationRequest++;
  verificationContent.replaceChildren();
  if (getPage() === 'review') openVerificationList();
  if (getPage() === 'moderation' && canReviewTags) loadModeration();
});
