const communityConfig = window.schoolSiteConfig?.firebase;
const communityAvailable = Boolean(communityConfig);
const approvedEventTags = new Map();
let communityConnection;
let communityUser;
let canReviewTags = false;
let rankingPeriod = 'day';
let rankingRequest = 0;

function communityFields(event) {
  return communityAvailable ? approvedEventTags.get(event.id) || [] : event.fields || [];
}

function matchesEventField(event, school, field) {
  return Boolean(event.fields?.includes(field) || approvedEventTags.get(event.id)?.includes(field) ||
    (!event.fields?.length && school?.fields?.includes(field)));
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
  for (const selector of ['#community-account', '#moderation-account']) {
    const account = document.querySelector(selector);
    account.replaceChildren();
    if (!communityAvailable) continue;
    account.append(button(communityUser ? 'ログアウト' : 'Googleでログイン', 'secondary compact', async () => {
      try {
        if (communityUser) {
          const { auth, authSdk } = await connectCommunity();
          await authSdk.signOut(auth);
        } else {
          await signInForTags();
        }
      } catch {
        notify('Googleアカウントの切り替えを完了できませんでした。');
      }
    }));
  }
}

async function updateCommunityUser(user, db, fs) {
  communityUser = user;
  onNotesAccountChanged(user);
  canReviewTags = false;
  setCommunityAccount();
  setModerationAccess(user ? '管理者権限を確認しています。' : '登録済みの管理者アカウントでログインしてください。');
  if (!user) return;
  try {
    const entry = await fs.getDocFromServer(fs.doc(db, 'tagModerators', user.uid));
    if (communityUser === user) {
      canReviewTags = entry.exists();
      setModerationAccess(canReviewTags ? '' : 'このアカウントに管理者権限がありません。');
      if (canReviewTags && getPage() === 'moderation') loadModeration();
    }
  } catch {
    if (communityUser === user) setModerationAccess('管理者権限を確認できませんでした。');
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
    const [snapshot] = await Promise.all([
      fs.getDocs(fs.collection(db, 'approvedEventTags')),
      loadActivityDecisions(db, fs),
    ]);
    approvedEventTags.clear();
    for (const row of snapshot.docs) {
      if (currentEvents.has(row.id)) approvedEventTags.set(row.id, Object.keys(eventFields)
        .filter((field) => Array.isArray(row.data().fields) && row.data().fields.includes(field)));
    }
    refreshReviewedCards();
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

async function addContributionPoints(tx, db, fs, uid, submittedAt, amount) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode('class-discovery-tag:' + uid));
  const alias = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('').slice(0, 24);
  for (const period of Object.values(tagRankingPeriods(submittedAt))) {
    tx.set(fs.doc(db, 'tagRankings', period, 'scores', alias), { points: fs.increment(amount) }, { merge: true });
  }
}

async function reviewTagProposal(entry, decision, { automatic = false, refresh = true } = {}) {
  const { db, fs } = await connectCommunity();
  const original = entry.data();
  const voting = automatic || await reviewVotingEnabled(db, fs);
  const outcome = await fs.runTransaction(db, async (transaction) => {
    const proposal = await transaction.get(entry.ref);
    if (proposal.data()?.status !== 'pending') return 'reviewed';
    const queue = reviewRef(db, fs, original.eventId, original.field);
    const review = voting ? (await transaction.get(queue)).data() : null;
    if (automatic) {
      const activity = (await transaction.get(fs.doc(db, 'activityDecisions', original.eventId))).data();
      if (activity?.activity === 'absent' || review?.incorrect || review?.state === 'needs_correction') return 'manual';
    }
    let result = decision;
    if (result === 'approved') {
      const eventTags = fs.doc(db, 'approvedEventTags', original.eventId);
      const existing = (await transaction.get(eventTags)).data()?.fields || [];
      if (existing.includes(original.field)) {
        result = 'rejected';
      } else {
        transaction.set(eventTags, { fields: [...existing, original.field] });
        if (review && review.state !== 'verified') transaction.update(queue, { state: 'verified', updatedAt: fs.serverTimestamp() });
        await addContributionPoints(transaction, db, fs, original.uid, original.createdAt.toDate(), 1);
      }
    }
    if (decision === 'rejected' && review?.state === 'open') {
      transaction.update(queue, { state: 'needs_correction', updatedAt: fs.serverTimestamp() });
    }
    transaction.update(entry.ref, { status: result, reviewedAt: fs.serverTimestamp() });
    return result;
  });
  if (refresh && outcome === 'approved') {
    loadApprovedEventTags();
    if (getPage() === 'ranking') openTagRanking();
  }
  return outcome;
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
