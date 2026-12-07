const communityConfig = window.schoolSiteConfig?.firebase;
const communityAvailable = Boolean(communityConfig);
const approvedEventTags = new Map();
let communityConnection;
let communityUser;
let canReviewTags = false;
let rankingPeriod = 'day';
let rankingRequest = 0;
let reviewRequest = 0;

function communityFields(event) {
  return communityAvailable ? approvedEventTags.get(event.id) || [] : event.fields || [];
}

function connectCommunity() {
  if (!communityConnection) {
    const sdk = 'https://www.gstatic.com/firebasejs/12.11.0/';
    communityConnection = Promise.all([
      import(sdk + 'firebase-app.js'),
      import(sdk + 'firebase-auth.js'),
      import(sdk + 'firebase-firestore.js'),
    ]).then(([firebase, authSdk, fs]) => {
      const app = firebase.initializeApp(communityConfig);
      const auth = authSdk.getAuth(app);
      const db = fs.getFirestore(app);
      authSdk.onAuthStateChanged(auth, (user) => updateCommunityUser(user, db, fs));
      return { auth, authSdk, db, fs };
    }).catch((error) => {
      communityConnection = undefined;
      throw error;
    });
  }
  return communityConnection;
}

function setCommunityAccount() {
  const account = document.querySelector('#community-account');
  account.replaceChildren();
  if (!communityAvailable) return;
  if (communityUser) {
    account.append(button('ログアウト', 'secondary compact', async () => {
      try {
        const { auth, authSdk } = await connectCommunity();
        await authSdk.signOut(auth);
      } catch {
        notify('ログアウトできませんでした。');
      }
    }));
  } else {
    account.append(button('Googleでログイン', 'secondary compact', async () => {
      try {
        await signInForTags();
      } catch {
        notify('Googleログインを完了できませんでした。');
      }
    }));
  }
}

async function updateCommunityUser(user, db, fs) {
  communityUser = user;
  canReviewTags = false;
  reviewRequest++;
  const moderation = document.querySelector('#tag-moderation');
  moderation.hidden = true;
  document.querySelector('#tag-review-list').replaceChildren();
  document.querySelector('#tag-review-status').textContent = '';
  setCommunityAccount();
  if (!user) return;
  try {
    const entry = await fs.getDoc(fs.doc(db, 'tagModerators', user.uid));
    if (communityUser === user) {
      canReviewTags = entry.exists();
      moderation.hidden = !canReviewTags;
    }
  } catch {
    if (communityUser === user) notify('タグの審査権限を確認できませんでした。');
  }
}

async function signInForTags() {
  const { auth, authSdk } = await connectCommunity();
  await auth.authStateReady();
  if (auth.currentUser) return auth.currentUser;
  const result = await authSdk.signInWithPopup(auth, new authSdk.GoogleAuthProvider());
  return result.user;
}

async function loadApprovedEventTags() {
  if (!communityAvailable || !loadedSchoolCatalog) return;
  try {
    const { db, fs } = await connectCommunity();
    const currentEvents = new Set([...loadedSchoolCatalog.events, ...loadedSchoolCatalog.pastEvents]
      .map((event) => event.id));
    const snapshot = await fs.getDocs(fs.collection(db, 'approvedEventTags'));
    const open = [...document.querySelectorAll('#explore-events details[open]')].map((card) => card.dataset.eventId);
    approvedEventTags.clear();
    for (const row of snapshot.docs) {
      if (currentEvents.has(row.id)) approvedEventTags.set(row.id, Object.keys(eventFields)
        .filter((field) => Array.isArray(row.data().fields) && row.data().fields.includes(field)));
    }
    renderSchoolCatalog();
    renderExploreEvents();
    for (const card of document.querySelectorAll('#explore-events details')) {
      card.open = open.includes(card.dataset.eventId);
    }
  } catch {
    notify('みんなが付けた分野タグを読み込めませんでした。');
  }
}

function tagProposalControl(event) {
  if (!communityAvailable || !/^[0-9a-f]{20}$/.test(event.id)) return [];
  const availableFields = Object.fromEntries(Object.entries(eventFields)
    .filter(([field]) => !communityFields(event).includes(field)));
  if (!Object.keys(availableFields).length) return [];
  const select = element('select', { required: '', 'aria-label': '提案する分野タグ' }, [
    element('option', { value: '' }, ['分野を選ぶ']),
  ]);
  addFilterOptions(select, availableFields);
  const control = element('form', { class: 'tag-proposal' }, [
    select,
    element('button', { type: 'submit', class: 'button secondary compact' }, ['タグを提案']),
    element('p', { class: 'quiet' }, ['Googleログインが必要です。ランキングには自動生成の名前が表示されます。']),
  ]);
  const status = element('p', { class: 'quiet', 'aria-live': 'polite' });
  control.append(status);
  control.addEventListener('submit', async (submit) => {
    submit.preventDefault();
    const field = select.value;
    const submitButton = control.querySelector('button');
    submitButton.disabled = true;
    try {
      const user = await signInForTags();
      const { db, fs } = await connectCommunity();
      const proposal = fs.doc(db, 'tagProposals', [user.uid, event.id, field].join('_'));
      const data = {
        uid: user.uid, eventId: event.id, field, createdAt: fs.serverTimestamp(), status: 'pending',
      };
      if (await reviewVotingEnabled(db, fs)) {
        const queue = reviewRef(db, fs, event.id, field);
        await fs.runTransaction(db, async (tx) => {
          const existing = await tx.get(queue);
          tx.set(proposal, data);
          if (!existing.exists()) tx.set(queue, newReview(fs, event.id, field));
        });
      } else {
        await fs.setDoc(proposal, data);
      }
      status.textContent = '提案を送りました。採用されると1ポイント入ります。';
      select.value = '';
    } catch (error) {
      status.textContent = error.code === 'permission-denied'
        ? '同じ回・分野は一度まで提案できます。'
        : '提案を送れませんでした。ログインと通信状況を確認してください。';
    } finally {
      submitButton.disabled = false;
    }
  });
  return [control];
}

function tagRankingPeriods(date) {
  const day = japanDate(date);
  const monday = new Date(day + 'T00:00:00Z');
  monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7);
  return { day: 'day-' + day, week: 'week-' + monday.toISOString().slice(0, 10), all: 'all' };
}

async function openTagRanking() {
  const request = ++rankingRequest;
  const period = tagRankingPeriods(new Date())[rankingPeriod];
  const status = document.querySelector('#ranking-status');
  const results = document.querySelector('#ranking-results');
  results.replaceChildren();
  if (!communityAvailable) {
    status.textContent = 'タグ投稿とランキングは公開準備中です。';
    return;
  }
  setCommunityAccount();
  status.textContent = 'ランキングを読み込んでいます。';
  try {
    const { db, fs } = await connectCommunity();
    const entries = await fs.getDocs(fs.query(
      fs.collection(db, 'tagRankings', period, 'scores'),
      fs.orderBy('points', 'desc'), fs.limit(20),
    ));
    if (request !== rankingRequest) return;
    status.textContent = entries.empty ? 'この期間に採用された提案はまだありません。' : '上位20人';
    let previousPoints;
    let place;
    entries.docs.forEach((entry, index) => {
      const { points } = entry.data();
      if (points !== previousPoints) place = index + 1;
      previousPoints = points;
      results.append(element('li', { value: place }, [
        '参加者 ' + entry.id.slice(0, 8).toUpperCase(),
        element('strong', {}, [points.toLocaleString('ja-JP') + ' pt']),
      ]));
    });
  } catch {
    if (request === rankingRequest) status.textContent = 'ランキングを読み込めませんでした。';
  }
}

async function reviewTagProposal(entry, decision) {
  const { db, fs } = await connectCommunity();
  const original = entry.data();
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode('class-discovery-tag:' + original.uid));
  const alias = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('').slice(0, 24);
  const voting = await reviewVotingEnabled(db, fs);
  const outcome = await fs.runTransaction(db, async (transaction) => {
    const proposal = await transaction.get(entry.ref);
    if (proposal.data()?.status !== 'pending') return 'reviewed';
    const queue = reviewRef(db, fs, original.eventId, original.field);
    const review = voting ? await transaction.get(queue) : null;
    let result = decision;
    if (result === 'approved') {
      const eventTags = fs.doc(db, 'approvedEventTags', original.eventId);
      const existing = (await transaction.get(eventTags)).data()?.fields || [];
      if (existing.includes(original.field)) {
        result = 'rejected';
      } else {
        transaction.set(eventTags, { fields: [...existing, original.field] });
        if (review?.exists()) transaction.update(queue, { state: 'verified', updatedAt: fs.serverTimestamp() });
        for (const period of Object.values(tagRankingPeriods(original.createdAt.toDate()))) {
          transaction.set(fs.doc(db, 'tagRankings', period, 'scores', alias),
            { points: fs.increment(1) }, { merge: true });
        }
      }
    }
    if (decision === 'rejected' && review?.data()?.state === 'open') {
      transaction.update(queue, { state: 'needs_correction', updatedAt: fs.serverTimestamp() });
    }
    transaction.update(entry.ref, { status: result, reviewedAt: fs.serverTimestamp() });
    return result;
  });
  if (outcome === 'approved') {
    loadApprovedEventTags();
    openTagRanking();
  }
  return outcome;
}

async function loadTagReview() {
  if (!canReviewTags) return;
  const request = ++reviewRequest;
  const status = document.querySelector('#tag-review-status');
  const results = document.querySelector('#tag-review-list');
  status.textContent = '提案を読み込んでいます。';
  results.replaceChildren();
  try {
    const { db, fs } = await connectCommunity();
    const [entries, calendar, directory] = await Promise.all([
      fs.getDocs(fs.query(fs.collection(db, 'tagProposals'), fs.where('status', '==', 'pending'), fs.limit(30))),
      loadedSchoolCatalog ? { events: loadedSchoolCatalog.events, review_assessments: loadedSchoolCatalog.assessments } : catalogJson('events'),
      loadedSchoolCatalog ? { schools: loadedSchoolCatalog.schools } : catalogJson('schools'),
    ]);
    if (request !== reviewRequest) return;
    const byEvent = new Map(calendar.events.map((event) => [event.id, event]));
    const bySchool = new Map(directory.schools.map((school) => [school.code, school.name]));
    status.textContent = entries.empty ? '審査待ちの提案はありません。' : '審査待ちの提案（最大30件）';
    for (const entry of entries.docs) {
      const proposal = entry.data();
      const event = byEvent.get(proposal.eventId);
      const panel = element('article', { class: 'tag-review-entry' });
      const actions = element('div', { class: 'filters' });
      const feedback = element('p', { class: 'quiet', 'aria-live': 'polite' });
      const selectable = event && event.status !== 'cancelled' && event.date >= japanDate()
        ? [['採用', 'approved'], ['見送り', 'rejected']]
        : [['見送り', 'rejected']];
      for (const [label, decision] of selectable) {
        actions.append(button(label, 'secondary compact', async () => {
          for (const control of actions.children) control.disabled = true;
          try {
            const outcome = await reviewTagProposal(entry, decision);
            feedback.textContent = outcome === 'approved' ? '採用しました。'
              : outcome === 'reviewed' ? '審査済みです。' : '見送りました。';
            actions.remove();
          } catch {
            feedback.textContent = '審査結果を保存できませんでした。';
            for (const control of actions.children) control.disabled = false;
          }
        }));
      }
      panel.append(
        element('h3', {}, [eventFields[proposal.field]]),
        element('p', {}, [event
          ? [bySchool.get(event.school_code), formatDate(event.date), event.title].filter(Boolean).join('　')
          : '現在の開催日程にないイベント']),
        ...(event ? [button('公式案内・投票・AI判定を見る', 'secondary compact',
          () => openVerification(event, { name: bySchool.get(event.school_code) }, proposal.field,
            calendar.review_assessments?.[proposal.eventId + '_' + proposal.field]))] : []),
        actions, feedback,
      );
      results.append(panel);
    }
  } catch {
    if (request === reviewRequest) status.textContent = '審査待ちの提案を読み込めませんでした。';
  }
}

for (const control of document.querySelectorAll('[data-ranking-period]')) {
  control.addEventListener('click', () => {
    rankingPeriod = control.dataset.rankingPeriod;
    for (const option of document.querySelectorAll('[data-ranking-period]')) {
      option.setAttribute('aria-pressed', String(option === control));
    }
    openTagRanking();
  });
}
document.querySelector('#tag-review-refresh').addEventListener('click', loadTagReview);
