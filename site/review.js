const verificationDialog = document.querySelector('#verification-dialog');
const verificationContent = document.querySelector('#verification-content');
const verificationLabels = { open: '確認待ち', verified: '確認済み', needs_correction: '要修正' };
let verificationRequest = 0;
let verificationListRequest = 0;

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

async function verificationCatalog() {
  if (loadedSchoolCatalog) return loadedSchoolCatalog;
  const [calendar, directory] = await Promise.all([catalogJson('events'), catalogJson('schools')]);
  return {
    events: calendar.events, pastEvents: calendar.past_events || [],
    byCode: new Map(directory.schools.map((school) => [school.code, school])),
    assessments: calendar.review_assessments || {},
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
      fs.getDocs(fs.query(fs.collection(db, 'reviewQueue'), fs.orderBy('updatedAt', 'desc'), fs.limit(60))),
    ]);
    if (request !== verificationListRequest) return;
    const events = new Map([...catalog.events, ...catalog.pastEvents].map((event) => [event.id, event]));
    for (const row of snapshot.docs) {
      const review = row.data();
      const event = events.get(review.eventId);
      if (!event || (review.state === 'verified' && review.field !== 'evidence')) continue;
      const school = catalog.byCode.get(event.school_code);
      list.append(element('article', { class: 'tag-review-entry' }, [
        element('h2', {}, [eventTitle(event, school)]),
        element('p', { class: 'quiet' }, [
          formatDate(event.date) + '　' + (review.field === 'evidence' ? '体験内容の出典' : eventFields[review.field] || '掲載情報') + '　' + reviewSummary(review),
        ]),
        button('公式案内と見比べる', 'secondary compact',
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
    element('h3', {}, [eventTitle(event, school)]),
    element('p', {}, ['開催日　' + formatDate(event.date) + (event.time ? '　' + event.time : '')]),
    ...(event.application_windows || []).map(applicationDates).filter(Boolean).map((date) => element('p', {}, [date])),
    element('p', {}, [field === 'event' ? '確認対象　開催日・体験内容・申込日程'
      : field === 'evidence' ? '確認対象　体験内容の出典' : '提案タグ　' + eventFields[field]]),
    ...(event.activities?.length ? [evidenceItems(distinctActivities(event), 'event-evidence')] : []),
    ...(event.benefits?.length ? [evidenceItems(event.benefits, 'event-evidence')] : []),
    ...(field !== 'evidence' ? officialPreview(event.official_url) : []),
    ...(field === 'event' ? [button('体験内容の出典を提案', 'secondary compact',
      () => openEvidenceSubmission(event, school))] : []),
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
        element('h4', {}, ['投稿された出典']),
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
        ? [['確認済みにする', 'verified'], ['要修正にする', 'needs_correction']]
        : [['再確認に戻す', 'open']];
      for (const [label, state] of decisions) {
        actions.append(button(label, 'secondary compact', async () => {
          try {
            await fs.updateDoc(ref, { state, updatedAt: fs.serverTimestamp() });
            if (request !== verificationRequest) return;
            info.textContent = reviewSummary({ ...review, state });
            message.textContent = '審査結果を保存しました。';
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

function evidenceUrl(input, event, school) {
  if (!input) return '';
  try {
    const url = new URL(input);
    const normalizedHost = (value) => value.hostname.replace(/^www\./, '');
    const sources = [event.official_url, school?.official_homepage, ...(event.source_urls || [])];
    const known = sources.filter(Boolean).map((source) => new URL(source));
    const scoped = known.some((base) => {
      if (normalizedHost(url) !== normalizedHost(base)) return false;
      const parts = base.pathname.split('/').filter(Boolean);
      if (base.hostname === 'sites.google.com' || ['site', 'school', 'schools', 'hp'].includes(parts[0])) {
        return parts.length >= 2 && url.pathname.split('/').filter(Boolean).slice(0, 2).join('/') === parts.slice(0, 2).join('/');
      }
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
    if (request !== verificationRequest) return;
    feedback.textContent = '';
    const urlInput = element('input', { id: 'evidence-url', type: 'url', maxlength: '400',
      placeholder: 'https://…', autocomplete: 'off' });
    const quoteInput = element('textarea', { id: 'evidence-quote', maxlength: '280', rows: '4',
      placeholder: '例　体験授業ではゲームのキャラクターを動かすプログラミングに挑戦します。' });
    const optIn = element('input', { id: 'evidence-consent', type: 'checkbox', required: '' });
    const submit = element('button', { type: 'submit', class: 'button primary compact' }, ['審査に出す']);
    const form = element('form', { class: 'tag-proposal evidence-form' }, [
      element('p', {}, [formatDate(event.date) + 'の体験内容を確認できる出典を、どちらか一つ以上入力してください。']),
      element('label', { for: 'evidence-url' }, ['体験内容が載っている公式ページのURL']), urlInput,
      element('label', { for: 'evidence-quote' }, ['公式ページからの引用（280文字以内）']), quoteInput,
      element('label', { for: 'evidence-consent', class: 'verification-consent' }, [
        optIn, '公開されている内容だけを引用し、入力内容が審査ページに公開されることに同意します。',
      ]),
      submit, feedback,
    ]);
    verificationContent.append(form);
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
        const posted = await fs.runTransaction(db, async (tx) => {
          if ((await tx.get(owner)).exists()) return false;
          tx.set(owner, { reviewId: id, createdAt: fs.serverTimestamp() });
          tx.set(ref, { ...newReview(fs, event.id, 'evidence'), sourceUrl: url, excerpt });
          return true;
        });
        if (request !== verificationRequest) return;
        if (posted) {
          form.replaceWith(element('p', { role: 'status' }, ['出典を審査に出しました。']),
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

document.querySelector('#close-verification').addEventListener('click', () => verificationDialog.close());
verificationDialog.addEventListener('close', () => {
  verificationRequest++;
  verificationContent.replaceChildren();
  if (getPage() === 'review') openVerificationList();
});
