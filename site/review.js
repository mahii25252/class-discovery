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
      if (!event || review.state === 'verified') continue;
      const school = catalog.byCode.get(event.school_code);
      list.append(element('article', { class: 'tag-review-entry' }, [
        element('h2', {}, [eventTitle(event, school)]),
        element('p', { class: 'quiet' }, [
          formatDate(event.date) + '　' + (eventFields[review.field] || '掲載情報') + '　' + reviewSummary(review),
        ]),
        button('公式案内と見比べる', 'secondary compact',
          () => openVerification(event, school, review.field, catalog.assessments[row.id])),
      ]));
    }
    status.textContent = list.childElementCount ? '最近の確認依頼'
      : '確認待ちの投稿はありません。「授業を探す」から掲載情報を確認できます。';
  } catch {
    if (request === verificationListRequest) status.textContent = '確認依頼を読み込めませんでした。';
  }
}

function officialPreview(url) {
  const safeUrl = officialLink(url);
  if (!safeUrl) return [];
  const preview = element('div', { class: 'verification-preview' }, [
    element('p', { class: 'quiet' }, ['埋め込み表示が制限されている学校は、公式案内を別タブで開いて確認できます。']),
    link('公式案内を別タブで開く', safeUrl, true),
  ]);
  const load = button('公式案内をここに表示', 'secondary compact', () => {
    load.replaceWith(element('iframe', {
      src: safeUrl, title: '学校の公式案内', loading: 'lazy', referrerpolicy: 'no-referrer',
      sandbox: 'allow-scripts',
    }));
  });
  preview.prepend(load);
  return [preview];
}

async function voteOnReview(event, field, choice) {
  const user = await signInForTags();
  const { db, fs } = await connectCommunity();
  const ref = reviewRef(db, fs, event.id, field);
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

async function openVerification(event, school, field, assessment) {
  const request = ++verificationRequest;
  const key = event.id + '_' + field;
  const info = element('p', { class: 'quiet', 'aria-live': 'polite' }, ['投票状況を読み込んでいます。']);
  const message = element('p', { class: 'quiet', 'aria-live': 'polite' });
  const actions = element('div', { class: 'filters' });
  const { assessments } = loadedSchoolCatalog || {};
  verificationContent.replaceChildren(
    element('h3', {}, [eventTitle(event, school)]),
    element('p', {}, ['開催日　' + formatDate(event.date) + (event.time ? '　' + event.time : '')]),
    ...(event.application_windows || []).map(applicationDates).filter(Boolean).map((date) => element('p', {}, [date])),
    element('p', {}, [field === 'event' ? '確認対象　開催日・体験内容・申込日程' : '提案タグ　' + eventFields[field]]),
    ...(event.activities?.length ? [evidenceItems(distinctActivities(event), 'event-evidence')] : []),
    ...(event.benefits?.length ? [evidenceItems(event.benefits, 'event-evidence')] : []),
    ...officialPreview(event.official_url),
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
    const ref = reviewRef(db, fs, event.id, field);
    const snapshot = await fs.getDoc(ref);
    if (request !== verificationRequest) return;
    const review = snapshot.data();
    info.textContent = reviewSummary(review);
    if (!review && field !== 'event') {
      message.textContent = 'この提案は管理者が確認できます。';
      return;
    }
    if (!review || review.state === 'open') {
      for (const [choice, label] of [['correct', '正しい'], ['incorrect', '正しくない']]) {
        actions.append(button(label, 'secondary compact', async () => {
          for (const control of actions.children) control.disabled = true;
          try {
            const result = await voteOnReview(event, field, choice);
            if (request !== verificationRequest) return;
            info.textContent = reviewSummary((await fs.getDoc(ref)).data());
            message.textContent = result === 'voted' ? '投票を記録しました。'
              : result === 'already' ? 'この確認には投票済みです。' : 'この確認は終了しました。';
            actions.replaceChildren();
          } catch (error) {
            if (request !== verificationRequest) return;
            message.textContent = error.code === 'permission-denied' && field !== 'event'
              ? '自分が提案したタグには投票できません。'
              : '投票を保存できませんでした。ログインや通信状況を確認してください。';
            for (const control of actions.children) control.disabled = false;
          }
        }));
      }
    }
    if (canReviewTags && review && (field === 'event' || review.state === 'needs_correction')) {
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

document.querySelector('#close-verification').addEventListener('click', () => verificationDialog.close());
verificationDialog.addEventListener('close', () => {
  verificationRequest++;
  verificationContent.replaceChildren();
  if (getPage() === 'review') openVerificationList();
});
