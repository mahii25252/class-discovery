const cloudVisitNotes = new Map();
const notesAccount = document.querySelector('#notes-account');
const visitPublicationDialog = document.querySelector('#visit-publication-dialog');
const visitPublicationContent = document.querySelector('#visit-publication-content');
let noteIdentity = null;
let cloudRequest = 0;
let publicationRequest = 0;
let noteStorageAvailable = false;

function isCloudNote(key) {
  return Boolean(key?.startsWith('cloud/'));
}

function storedNote(key) {
  return isCloudNote(key) ? cloudVisitNotes.get(key.slice(6)) : state.notes[key];
}

function noteKeys() {
  return [...Object.keys(state.notes), ...Array.from(cloudVisitNotes.keys(), (id) => 'cloud/' + id)]
    .filter((key) => noteCard(key));
}

function hasVisitNote(id) {
  return Object.hasOwn(state.notes, id) || cloudVisitNotes.has(id);
}

function eventIdForVisitNote(id) {
  return /^event-[0-9a-f]{20}$/.test(id) ? id.slice(6) : '';
}

function renderNotesAccount() {
  notesAccount.replaceChildren();
  if (!communityAvailable) return;
  if (noteIdentity) {
    notesAccount.append(
      element('span', { class: 'quiet' }, ['自分だけのクラウドに接続中']),
      button('公開した感想を管理', 'secondary compact', showMyPublications),
      button('ログアウト', 'subtle compact', async () => {
        try {
          const { auth, authSdk } = await connectCommunity();
          await authSdk.signOut(auth);
        } catch {
          notify('ログアウトできませんでした。');
        }
      }),
    );
  } else {
    notesAccount.append(button('Googleでログインしてクラウドを使う', 'secondary compact', async () => {
      try {
        await signInForTags();
      } catch {
        notify('Googleログインを完了できませんでした。');
      }
    }));
  }
}

function onNotesAccountChanged(user) {
  const sameAccount = noteIdentity?.uid === user?.uid;
  noteIdentity = user;
  if (!sameAccount) {
    cloudRequest++;
    cloudVisitNotes.clear();
    if (visitPublicationDialog.open) visitPublicationDialog.close();
    if (isCloudNote(activeNote)) {
      activeNote = null;
      if (getPage() === 'notes') renderNotes();
    }
  }
  if (getPage() === 'notes') {
    renderNotesAccount();
    if (user) refreshCloudVisitNotes();
    else if (!noteLayout.querySelector('[data-dirty]')) renderNotes();
  }
  renderNav();
}

async function enableCloudNotes() {
  if (!communityAvailable) return;
  renderNotesAccount();
  try {
    const { db, fs } = await connectCommunity();
    await fs.getDocFromServer(fs.doc(db, 'visitNoteConfig', 'availability'));
    noteStorageAvailable = true;
  } catch (error) {
    if (error.code === 'permission-denied') {
      if (getPage() === 'notes') notesAccount.replaceChildren(element('span', { class: 'quiet' },
        ['クラウド保存と公開は準備中です。']));
      return;
    }
    notify('クラウド保存へ接続できませんでした。');
  }
  if (noteIdentity) refreshCloudVisitNotes();
}

async function refreshCloudVisitNotes() {
  if (!noteIdentity || !noteStorageAvailable) return;
  const request = ++cloudRequest;
  const uid = noteIdentity.uid;
  try {
    const { db, fs } = await connectCommunity();
    const records = await fs.getDocsFromServer(fs.collection(db, 'privateVisitNotes', uid, 'notes'));
    if (request !== cloudRequest || noteIdentity?.uid !== uid) return;
    cloudVisitNotes.clear();
    for (const record of records.docs) cloudVisitNotes.set(record.id, record.data());
    if (getPage() === 'notes' && !noteLayout.querySelector('[data-dirty]')) renderNotes();
    renderNav();
  } catch {
    if (request === cloudRequest) notify('クラウドの見学メモを読み込めませんでした。');
  }
}

function compactVisitCard(card) {
  return {
    id: card.id, school: card.school.slice(0, 150), title: card.title.slice(0, 200),
    event: card.event.slice(0, 150), eventDate: card.eventDate || '',
  };
}

class VisitNoteConflict extends Error {}

async function saveCloudVisitNote(card, text, expected) {
  const user = await signInForTags();
  const { db, fs } = await connectCommunity();
  const ref = fs.doc(db, 'privateVisitNotes', user.uid, 'notes', card.id);
  await fs.runTransaction(db, async (tx) => {
    const latest = (await tx.get(ref)).data();
    if (latest && (!expected?.updatedAt || !latest.updatedAt.isEqual(expected.updatedAt)) || !latest && expected) {
      throw new VisitNoteConflict();
    }
    tx.set(ref, { ...text, eventCard: compactVisitCard(card), updatedAt: fs.serverTimestamp() });
  });
  if (noteIdentity?.uid !== user.uid) return false;
  const saved = await fs.getDocFromServer(ref);
  if (noteIdentity?.uid !== user.uid) return false;
  cloudVisitNotes.set(card.id, saved.data());
  return true;
}

async function removeCloudVisitNote(card, expected) {
  const uid = noteIdentity?.uid;
  if (!uid) return;
  const { db, fs } = await connectCommunity();
  const ref = fs.doc(db, 'privateVisitNotes', uid, 'notes', card.id);
  await fs.runTransaction(db, async (tx) => {
    const latest = (await tx.get(ref)).data();
    if (latest && !latest.updatedAt.isEqual(expected.updatedAt)) throw new VisitNoteConflict();
    if (latest) tx.delete(ref);
  });
  if (noteIdentity?.uid === uid) cloudVisitNotes.delete(card.id);
}

function publicationMapping(db, fs, uid, eventId) {
  return fs.doc(db, 'visitNotePublications', uid, 'notes', eventId);
}

async function writePublicVisitExcerpt(uid, eventId, excerpt, expected) {
  const { db, fs } = await connectCommunity();
  if (noteIdentity?.uid !== uid) throw new Error('account changed');
  const mapping = publicationMapping(db, fs, uid, eventId);
  const newPublicId = fs.doc(fs.collection(db, 'publicVisitNotes')).id;
  return fs.runTransaction(db, async (tx) => {
    const previous = (await tx.get(mapping)).data();
    if ((previous?.publicId || '') !== (expected?.id || '')) throw new VisitNoteConflict();
    const ref = fs.doc(db, 'publicVisitNotes', previous?.publicId || newPublicId);
    const existing = previous ? (await tx.get(ref)).data() : null;
    if (previous && !existing?.updatedAt.isEqual(expected.updatedAt)) throw new VisitNoteConflict();
    const updatedAt = fs.serverTimestamp();
    if (!previous) tx.set(mapping, { publicId: newPublicId });
    tx.set(ref, { eventId, excerpt, updatedAt, publishedAt: existing?.publishedAt || updatedAt });
    return ref;
  });
}

async function unpublishVisitExcerpt(uid, eventId, expectedId) {
  const { db, fs } = await connectCommunity();
  if (noteIdentity?.uid !== uid) throw new Error('account changed');
  const mapping = publicationMapping(db, fs, uid, eventId);
  await fs.runTransaction(db, async (tx) => {
    const previous = (await tx.get(mapping)).data();
    if (!previous || previous.publicId !== expectedId) throw new VisitNoteConflict();
    tx.delete(mapping);
    tx.delete(fs.doc(db, 'publicVisitNotes', previous.publicId));
  });
}

function openPublicationDialog(title) {
  document.querySelector('#visit-publication-title').textContent = title;
  const status = element('p', { class: 'quiet', 'aria-live': 'polite' }, ['読み込んでいます。']);
  visitPublicationContent.replaceChildren(status);
  if (!visitPublicationDialog.open) visitPublicationDialog.showModal();
  return { status, request: ++publicationRequest };
}

async function openVisitPublication(card) {
  const eventId = eventIdForVisitNote(card.id);
  if (!eventId) return;
  let uid;
  try {
    const { db, fs } = await connectCommunity();
    await fs.getDocFromServer(fs.doc(db, 'visitNoteConfig', 'availability'));
    const user = noteIdentity || await signInForTags();
    if (noteIdentity?.uid !== user.uid) onNotesAccountChanged(user);
    uid = user.uid;
  } catch (error) {
    notify(error.code === 'permission-denied' ? '公開投稿は準備中です。' : 'Googleログインと接続を確認してください。');
    return;
  }
  const { status, request } = openPublicationDialog('公開する感想を書く');
  try {
    const { db, fs } = await connectCommunity();
    const mapping = (await fs.getDocFromServer(publicationMapping(db, fs, uid, eventId))).data();
    const current = mapping ? await fs.getDocFromServer(fs.doc(db, 'publicVisitNotes', mapping.publicId)) : null;
    if (request !== publicationRequest || noteIdentity?.uid !== uid) return;
    const existing = current?.data();
    const excerpt = element('textarea', { id: 'visit-public-excerpt', name: 'excerpt', rows: '5', minlength: '8',
      maxlength: '400', required: '', placeholder: '体験したことや、次に参加する人に伝えたいこと' });
    excerpt.value = existing?.excerpt || '';
    const consent = element('input', { id: 'visit-public-consent', type: 'checkbox', required: '' });
    const save = element('button', { type: 'submit', class: 'button primary compact' }, [existing ? '公開内容を更新' : '感想を公開する']);
    const form = element('form', { class: 'visit-publication-form' }, [
      element('h3', {}, [card.school]),
      element('p', { class: 'quiet' }, [eventLabel(card)]),
      element('label', { for: 'visit-public-excerpt' }, ['公開する感想（400文字以内）']), excerpt,
      element('p', { class: 'quiet' }, ['名前・連絡先・ほかの参加者を特定できる情報は入れないでください。']),
      element('label', { for: 'visit-public-consent', class: 'verification-consent' }, [consent, '入力した感想を公開する']),
      save, status,
    ]);
    status.textContent = existing ? 'この開催回の感想を公開中です。' : 'この開催回の感想は未公開です。';
    visitPublicationContent.replaceChildren(form);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const text = excerpt.value.trim();
      if (text.length < 8 || /@|https?:\/\/|\d{2,4}-\d{2,4}-\d{4}/i.test(text)) {
        status.textContent = '感想を8文字以上入力し、連絡先やURLは除いてください。';
        return;
      }
      save.disabled = true;
      try {
        await writePublicVisitExcerpt(uid, eventId, text, existing ? { ...existing, id: current.id } : null);
        if (request !== publicationRequest) return;
        visitPublicationContent.replaceChildren(
          element('p', { role: 'status' }, ['感想を公開しました。']),
          button('公開した感想を管理', 'secondary compact', showMyPublications),
        );
      } catch (error) {
        status.textContent = error instanceof VisitNoteConflict
          ? '別の画面で公開設定が変わりました。閉じて開き直してください。' : '感想を公開できませんでした。';
        save.disabled = false;
      }
    });
  } catch (error) {
    if (request === publicationRequest) status.textContent = error.code === 'permission-denied'
      ? '公開投稿は準備中です。' : '公開設定を読み込めませんでした。';
  }
}

async function showMyPublications() {
  const { status, request } = openPublicationDialog('公開した感想を管理');
  const uid = noteIdentity?.uid;
  if (!uid) return;
  try {
    const { db, fs } = await connectCommunity();
    const mapping = await fs.getDocsFromServer(fs.collection(db, 'visitNotePublications', uid, 'notes'));
    const posts = await Promise.all(mapping.docs.map((entry) =>
      fs.getDocFromServer(fs.doc(db, 'publicVisitNotes', entry.data().publicId))));
    if (request !== publicationRequest || noteIdentity?.uid !== uid) return;
    const visible = posts.filter((entry) => entry.exists());
    status.textContent = visible.length ? '公開停止すると、開催回のページから感想が消えます。' : '公開中の感想はありません。';
    for (const post of visible) {
      const item = post.data();
      const cardId = 'event-' + item.eventId;
      const title = noteCard(cardId)?.school || noteCard('cloud/' + cardId)?.school;
      const panel = element('article', { class: 'tag-review-entry' }, [
        ...(title ? [element('h3', {}, [title])] : []),
        element('blockquote', { class: 'evidence-quote' }, [item.excerpt]),
        button('公開を停止する', 'secondary compact', async () => {
          if (!window.confirm('この感想の公開を停止しますか？')) return;
          try {
            await unpublishVisitExcerpt(uid, item.eventId, post.id);
            if (request === publicationRequest) await showMyPublications();
          } catch {
            status.textContent = '公開を停止できませんでした。最新の公開状況を確認してください。';
          }
        }),
      ]);
      visitPublicationContent.append(panel);
    }
  } catch {
    if (request === publicationRequest) status.textContent = '公開した感想を読み込めませんでした。';
  }
}

function publicVisitExcerpts(event) {
  const results = element('div', { class: 'public-visit-results', 'aria-live': 'polite' });
  const section = element('details', { class: 'public-visit-notes' }, [
    element('summary', {}, ['公開された見学の感想']), results,
  ]);
  section.addEventListener('toggle', async () => {
    if (!section.open) return;
    results.textContent = '読み込んでいます。';
    try {
      const { db, fs } = await connectCommunity();
      const snapshot = await fs.getDocs(fs.query(fs.collection(db, 'publicVisitNotes'),
        fs.where('eventId', '==', event.id), fs.limit(20)));
      if (snapshot.empty) {
        results.textContent = '公開された感想はまだありません。';
        return;
      }
      results.replaceChildren(...snapshot.docs.map((entry) => entry.data())
        .sort((a, b) => b.publishedAt.toMillis() - a.publishedAt.toMillis())
        .map((item) => element('blockquote', { class: 'evidence-quote' }, [item.excerpt])));
    } catch (error) {
      results.textContent = error.code === 'permission-denied' ? '感想の公開は準備中です。' : '感想を読み込めませんでした。';
    }
  });
  return section;
}

document.querySelector('#close-visit-publication').addEventListener('click', () => visitPublicationDialog.close());
visitPublicationDialog.addEventListener('close', () => {
  publicationRequest++;
  visitPublicationContent.replaceChildren();
});
