// WorkMonitor の MOD ページ: 公開中の MOD の一覧（docs/mods/index.json）・投稿・自分の MOD
const sb = supabase.createClient(WM.supabaseUrl, WM.supabaseKey);
const $ = id => document.getElementById(id);
const MOD_FILE = /^[a-z0-9][a-z0-9_-]{1,39}\.(py|zip)$/;
const MAX_SIZE = 512 * 1024;
const PAGE = 24;   // 一度に出す MOD の数
// tools/mod_review.py の PERMISSIONS と同じ
const PERMISSIONS = {
  open: 'フォルダやファイル（見るだけのもの）を開きます', notify_filter: 'ほかの MOD の通知を止めたり変えたりします',
  network: 'インターネットに接続します', browser: 'ブラウザでページを開きます', file_write: 'ファイルを書き込みます',
  file_read: 'ファイルを読み込みます', wm_logs: 'WorkMonitor の作業記録を読みます', thread: '裏で処理を動かします',
  panel: 'メイン画面に表示を追加します', overlay: 'オーバーレイの表示を変えます', discord: 'Discord の表示を変えます',
  notify: '通知を出します', sound: '音を鳴らします', dialog: 'ウィンドウを開きます',
};
// 「できること」で絞り込むボタン（PERMISSIONS のキー → 短い名前）
const FEATURES = [
  ['panel', 'メイン画面に表示'], ['overlay', 'オーバーレイ'], ['notify', '通知'], ['discord', 'Discord'],
  ['sound', '音'], ['dialog', 'ウィンドウ'], ['network', '通信する'], ['open', 'ファイルを開く'], ['notify_filter', '通知の調整'],
];
// MOD_INFO の api → 必要な WorkMonitor のバージョン
const API_APP = { 1: '1.6.0', 2: '1.7.0', 3: '1.9.0' };
const MAX_SHOT = 300 * 1024;   // 投稿するスクリーンショット 1 枚の大きさ
const STATUS = { pending: ['審査待ち', 'wait'], reviewing: ['審査中', 'wait'], approved: ['✓ 公開', 'ok'], rejected: ['✗ 不合格', 'ng'] };
const ERRORS = {
  'wm:auth': 'ログインしてください。',
  'wm:terms': '新しい利用規約への同意を確認できませんでした。一度ログアウトして、ログインし直してください。',
  'wm:agree': '利用規約 第8条への同意が必要です。',
  'wm:name': 'ファイル名は「英小文字・数字・_・- で2〜40文字」+「.py か .zip」にしてください。',
  'wm:size': 'ファイルが大きすぎます（512KB まで）。',
  'wm:file': 'ファイルを読み込めませんでした。',
  'wm:taken': 'この名前の MOD は、ほかの人がすでに公開しています（または予約されています）。ファイル名を変えてください。',
  'wm:pending': '審査待ちの投稿が 3 件あります。審査が終わってから投稿してください。',
  'wm:daily': '今日の投稿は 10 件までです。明日また投稿してください。',
  'wm:changes': '更新内容は 500 文字までにしてください。',
  'wm:shots': 'スクリーンショットは 3 枚まで、1 枚 300KB までにしてください。',
  'wm:rating': '★を 1〜5 で選んでください。',
  'wm:comment': 'ひとことは 300 文字までにしてください。',
  'wm:own': '自分の MOD にはレビューできません。',
  'wm:nomod': 'この MOD は公開されていません。',
};
// "1.2.0" のような版を比べる（a が大きければ正）
const cmpVersion = (a, b) => {
  const x = String(a).split('.').map(Number), y = String(b).split('.').map(Number);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] || 0) - (y[i] || 0);
    if (d) return d;
  }
  return 0;
};
const jaError = e => {
  const m = (e && e.message) || String(e);
  for (const k in ERRORS) if (m.includes(k)) return ERRORS[k];
  return m;
};
const fmtSize = n => n < 1024 ? `${n}B` : `${(n / 1024).toFixed(1)}KB`;
const fmtDate = s => s ? new Date(s).toLocaleString('ja-JP', { dateStyle: 'short', timeStyle: 'short' }) : '';
const el = (tag, attrs = {}, ...children) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v; else e.setAttribute(k, v);
  }
  for (const c of children) if (c != null) e.append(c);
  return e;
};

// ================= タブ =================
const TABS = ['find', 'packs', 'submit', 'mine', 'howto'];
function showTab(tab) {
  if (!TABS.includes(tab)) tab = 'find';
  for (const t of TABS) $(`tab-${t}`).classList.toggle('hidden', t !== tab);
  document.querySelectorAll('.tabs-v button').forEach(b => {
    b.classList.toggle('on', b.dataset.tab === tab);
    b.setAttribute('aria-selected', b.dataset.tab === tab);
  });
  if (location.hash.slice(1) !== tab) history.replaceState(null, '', location.pathname + location.search + '#' + tab);
}
document.querySelectorAll('.tabs-v button').forEach(b => b.onclick = () => { showTab(b.dataset.tab); scrollTo({ top: 0 }); });
window.addEventListener('hashchange', () => showTab(location.hash.slice(1)));

// ================= 探す =================
let mods = [];
const view = { q: '', sort: 'popular', ver: '', noNet: false, noWrite: false, feats: new Set(), author: '', limit: PAGE };
let stats = {};   // MOD の ID → { downloads, rating_avg, rating_count }
let packs = [];
const SORT_KEYS = ['popular', 'rating', 'new', 'name', 'small'];

// 絞り込みの条件を URL に残す（共有・再読み込みで同じ結果）
function saveView() {
  const p = new URLSearchParams();
  if (view.q) p.set('q', view.q);
  if (view.sort !== 'popular') p.set('sort', view.sort);
  if (view.ver) p.set('ver', view.ver);
  if (view.noNet) p.set('nonet', '1');
  if (view.noWrite) p.set('nowrite', '1');
  if (view.feats.size) p.set('can', [...view.feats].join(','));
  if (view.author) p.set('author', view.author);
  const qs = p.toString();
  history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
}
function loadView() {
  const p = new URLSearchParams(location.search);
  view.q = p.get('q') || '';
  view.sort = SORT_KEYS.includes(p.get('sort')) ? p.get('sort') : 'popular';
  view.ver = ['1', '2'].includes(p.get('ver')) ? p.get('ver') : '';
  view.noNet = p.get('nonet') === '1';
  view.noWrite = p.get('nowrite') === '1';
  view.feats = new Set((p.get('can') || '').split(',').filter(f => FEATURES.some(([k]) => k === f)));
  view.author = p.get('author') || '';
  $('search').value = view.q;
  $('sort').value = view.sort;
  $('ver').value = view.ver;
  $('no-net').checked = view.noNet;
  $('no-write').checked = view.noWrite;
}

async function loadMods() {
  try {
    const res = await fetch('mods/index.json', { cache: 'no-cache' });
    if (!res.ok) throw new Error(res.status);
    mods = (await res.json()).mods || [];
  } catch (e) {
    $('mods').replaceChildren(el('div', { class: 'card empty', text: 'MOD の一覧を読み込めませんでした。時間をおいて読み込み直してください。' }));
    return;
  }
  $('badge-find').textContent = mods.length;
  renderOwned();
  render();
  // ダウンロード数・★とまとめパックは、読めなくても一覧は出す
  sb.rpc('wm_mod_stats').then(({ data }) => {
    stats = Object.fromEntries((data || []).map(r => [r.mod_id, r]));
    render();
  });
  fetch('mods/packs.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : { packs: [] })
    .then(d => { packs = d.packs || []; renderPacks(); }).catch(() => renderPacks());
}

const st = m => stats[m.id] || {};
const starText = m => st(m).rating_count ? `★ ${Number(st(m).rating_avg).toFixed(1)}（${st(m).rating_count} 件）` : '★ まだ評価なし';

// ダウンロード数を数える（このブラウザで同じ MOD は 1 回だけ。だれがダウンロードしたかは送らない）
function countDownload(id) {
  let done = [];
  try { done = JSON.parse(localStorage.getItem('wm-dl') || '[]'); } catch (e) { /* 保存できない環境 */ }
  if (done.includes(id)) return;
  sb.rpc('wm_mod_count_download', { p_mod_id: id }).then(() => {
    try { localStorage.setItem('wm-dl', JSON.stringify([...done, id].slice(-500))); } catch (e) { /* 無視 */ }
  });
}

const perms = m => m.versions[0].permissions || [];
const tokens = () => view.q.toLowerCase().split(/\s+/).filter(Boolean);
const haystack = m => [m.name, m.author, m.description, m.id, m.versions[0].changes || '',
  ...perms(m).map(p => PERMISSIONS[p] || p)].join(' ').toLowerCase();

// 「できること」以外の条件で絞る（ボタンの件数にも使う）
function baseFilter(m) {
  const t = tokens(), h = haystack(m), p = perms(m);
  if (!t.every(w => h.includes(w))) return false;
  if (view.ver && (m.versions[0].api || 1) > Number(view.ver)) return false;
  if (view.noNet && (p.includes('network') || p.includes('browser'))) return false;
  if (view.noWrite && p.includes('file_write')) return false;
  if (view.author && m.author !== view.author) return false;
  return true;
}

function render() {
  const base = mods.filter(baseFilter);
  let list = base.filter(m => [...view.feats].every(f => perms(m).includes(f)));
  const byName = (a, b) => a.name.localeCompare(b.name, 'ja');
  if (view.sort === 'name') list.sort(byName);
  else if (view.sort === 'small') list.sort((a, b) => a.versions[0].size - b.versions[0].size);
  else if (view.sort === 'popular') list.sort((a, b) => (st(b).downloads || 0) - (st(a).downloads || 0) || byName(a, b));
  else if (view.sort === 'rating') list.sort((a, b) => (Number(st(b).rating_avg) || 0) - (Number(st(a).rating_avg) || 0)
    || (st(b).rating_count || 0) - (st(a).rating_count || 0) || byName(a, b));
  else list.sort((a, b) => String(b.updated).localeCompare(String(a.updated)) || byName(a, b));

  // できることボタン（その条件を足したときの件数つき）
  const chips = [];
  if (view.author) {
    const c = el('button', { class: 'chip on', type: 'button', title: '作者の絞り込みを外す' }, `作者: ${view.author} ✕`);
    c.onclick = () => { view.author = ''; update(); };
    chips.push(c);
  }
  for (const [key, label] of FEATURES) {
    const n = base.filter(m => perms(m).includes(key) && [...view.feats].every(f => perms(m).includes(f))).length;
    if (!n && !view.feats.has(key)) continue;
    const c = el('button', { class: 'chip' + (view.feats.has(key) ? ' on' : ''), type: 'button', 'aria-pressed': view.feats.has(key) },
      label, el('span', { class: 'n', text: n }));
    c.onclick = () => { view.feats.has(key) ? view.feats.delete(key) : view.feats.add(key); update(); };
    chips.push(c);
  }
  $('chips').replaceChildren(...chips);

  const filtered = view.q || view.ver || view.noNet || view.noWrite || view.feats.size || view.author;
  $('reset').classList.toggle('hidden', !filtered);
  $('count').textContent = filtered ? `${mods.length} 件中 ${list.length} 件` : `${list.length} 件`;
  if (!list.length) {
    $('mods').replaceChildren(el('div', { class: 'card empty', text: mods.length ? '条件に合う MOD が見つかりませんでした。' : 'まだ MOD がありません。' }));
    $('more-wrap').classList.add('hidden');
    return;
  }
  $('mods').replaceChildren(...list.slice(0, view.limit).map(card));
  const rest = list.length - view.limit;
  $('more-wrap').classList.toggle('hidden', rest <= 0);
  $('more').textContent = `もっと見る（あと ${rest} 件）`;
}

function update() { view.limit = PAGE; saveView(); render(); }

// 検索した言葉に印を付ける（文字は textContent で入れるので安全）
function highlight(text) {
  const t = tokens();
  if (!t.length) return document.createTextNode(text);
  const re = new RegExp(`(${t.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi');
  const frag = document.createDocumentFragment();
  String(text).split(re).forEach((part, i) => frag.append(i % 2 ? el('mark', { text: part }) : document.createTextNode(part)));
  return frag;
}

function card(m) {
  const v = m.versions[0];
  const tags = (v.permissions || []).map(p => el('span', { class: 'tag', text: PERMISSIONS[p] || p }));
  const older = m.versions.slice(1);
  const author = el('button', { class: 'linkbtn', type: 'button', title: 'この作者の MOD だけを出す', text: m.author });
  author.onclick = () => { view.author = m.author; update(); scrollTo({ top: 0, behavior: 'smooth' }); };
  const reviews = el('button', { class: 'linkbtn', type: 'button', text: 'レビューを見る・書く' });
  reviews.onclick = () => openReviews(m);
  const shots = v.screenshots || [];
  const shot = shots.length ? el('img', { class: 'shot', src: shots[0], alt: `${m.name} のスクリーンショット`, loading: 'lazy' }) : null;
  if (shot) shot.onclick = () => openShots(m, shots);
  const dl = el('a', { class: 'btn primary', href: v.file, download: v.file.split('/').pop(), text: `ダウンロード（${fmtSize(v.size)}）` });
  dl.onclick = () => countDownload(m.id);
  const reqs = (v.requires || []).map(id => (mods.find(x => x.id === id) || { name: id }).name);
  return el('div', { class: 'card mod' },
    shot,
    el('h3', {}, highlight(m.name)),
    el('div', { class: 'by' }, '作者: ', author, ` ・ v${m.version} ・ ${fmtDate(m.updated)}`),
    el('div', { class: 'stats' }, el('span', { text: starText(m) }), el('span', { text: `⬇ ${st(m).downloads || 0}` }), reviews),
    el('p', { class: 'desc' }, highlight(m.description)),
    reqs.length ? el('p', { class: 'reqs', text: `必要な MOD: ${reqs.join('、')}（MOD ストアならいっしょに入ります）` }) : null,
    v.changes ? el('p', { class: 'changes', text: `v${v.version} の更新内容: ${v.changes}` }) : null,
    el('div', { class: 'perms' }, el('span', { class: 'tag ok', text: '✓ 自動審査済み' }),
      (v.api || 1) > 1 ? el('span', { class: 'tag wait', text: `WorkMonitor ${API_APP[v.api] || API_APP[3]} 以降が必要` }) : null,
      ...(m.tags || []).map(t => el('span', { class: 'tag', text: `#${t}` })),
      ...(tags.length ? tags : [el('span', { class: 'tag', text: '通信・ファイル操作なし' })])),
    el('div', { class: 'foot' },
      el('a', { class: 'btn app', href: `workmonitor://install/${m.id}`, title: 'WorkMonitor 1.9.0 以降の MOD ストアで開きます（入れる前に確認が出ます）', text: 'アプリで入れる' }),
      dl,
      el('a', { class: 'small', href: v.file, target: '_blank', rel: 'noopener', text: '中身を見る' })),
    el('details', { class: 'older' }, el('summary', { text: older.length ? `詳しい情報・以前のバージョン（${older.length}）` : '詳しい情報' }),
      el('div', {}, `名前（ID）: ${m.id}`),
      el('div', { class: 'hash', title: 'ダウンロードしたファイルが改ざんされていないかの確認用', text: `SHA-256: ${v.sha256}` }),
      ...older.map(o => el('div', {}, el('div', {}, el('a', { href: o.file, download: o.file.split('/').pop(), text: `v${o.version}` }),
        ` ・ ${fmtDate(o.published)} ・ ${fmtSize(o.size)}`), o.changes ? el('p', { class: 'changes', text: o.changes }) : null))),
  );
}

// ================= まとめパック =================
function renderPacks() {
  const box = $('packs');
  const list = packs.map(p => ({ ...p, items: p.mods.map(id => mods.find(m => m.id === id)).filter(Boolean) })).filter(p => p.items.length);
  $('badge-packs').classList.toggle('hidden', !list.length);
  $('badge-packs').textContent = list.length;
  if (!list.length) return box.replaceChildren(el('div', { class: 'card empty', text: 'まだまとめパックはありません。' }));
  box.replaceChildren(el('div', { class: 'packs' }, ...list.map(p => {
    const show = el('button', { class: 'btn', type: 'button', text: '「MOD を探す」で見る' });
    show.onclick = () => {
      view.q = ''; $('search').value = '';
      showTab('find');
      // パックの MOD だけを出す（名前で探す）
      view.q = ''; update();
      $('mods').replaceChildren(...p.items.map(card));
      $('count').textContent = `まとめパック「${p.name}」の ${p.items.length} 件`;
      $('reset').classList.remove('hidden');
      $('more-wrap').classList.add('hidden');
      scrollTo({ top: 0 });
    };
    return el('div', { class: 'card pack' },
      el('h3', { text: `📦 ${p.name}` }),
      el('p', { class: 'sub small', style: 'margin:0', text: p.description || '' }),
      el('ul', {}, ...p.items.map(m => el('li', {}, el('b', { text: m.name }), ` — ${m.description.slice(0, 40)}${m.description.length > 40 ? '…' : ''}`))),
      el('div', { class: 'foot' },
        el('a', { class: 'btn primary', href: `workmonitor://pack/${p.id}`, title: 'WorkMonitor 1.9.0 以降の MOD ストアで開きます（入れる前に確認が出ます）', text: 'アプリでまとめて入れる' }),
        show));
  })));
}

// ================= レビュー =================
let reviewMod = null;
let reviewRating = 0;

async function openReviews(m) {
  reviewMod = m;
  $('rv-title').textContent = `「${m.name}」のレビュー`;
  $('rv-summary').textContent = `${starText(m)} ・ ⬇ ${st(m).downloads || 0}`;
  $('review-dialog').classList.remove('hidden');
  renderReviewForm();
  loadReviews();
}

function closeReviews() { $('review-dialog').classList.add('hidden'); reviewMod = null; }
$('rv-close').onclick = closeReviews;
$('review-dialog').addEventListener('click', e => { if (e.target.id === 'review-dialog') closeReviews(); });

async function loadReviews() {
  const m = reviewMod;
  $('rv-list').replaceChildren(el('p', { class: 'sub small', text: '読み込んでいます…' }));
  const { data, error } = await sb.rpc('wm_mod_reviews_list', { p_mod_id: m.id, p_limit: 30 });
  if (m !== reviewMod) return;
  if (error) return $('rv-list').replaceChildren(el('p', { class: 'sub small', text: 'レビューを読み込めませんでした。' }));
  const rows = data || [];
  const mine = rows.find(r => r.mine);
  if (mine) { reviewRating = mine.rating; renderReviewForm(mine); }
  $('rv-list').replaceChildren(...(rows.length ? rows.map(r => el('div', { class: 'review' },
    el('div', { class: 'r-head', text: `${'★'.repeat(r.rating)}${'☆'.repeat(5 - r.rating)}  ${fmtDate(r.updated_at)}${r.mine ? '（あなた）' : ''}` }),
    r.comment ? el('p', { text: r.comment }) : null)) : [el('p', { class: 'sub small', text: 'まだレビューはありません。' })]));
}

const reviewConsented = () => !!session && ((session.user.user_metadata || {}).terms_version || '') >= '2026-12-09';

function renderReviewForm(mine) {
  const wrap = $('rv-form-wrap');
  if (!session) {
    return wrap.replaceChildren(el('p', { class: 'sub small' }, 'レビューを書くには、', el('a', { href: 'app.html', text: 'ログイン' }), 'してください。'));
  }
  if (!reviewConsented()) {
    const go = el('a', { href: '#submit', text: '「投稿・更新」' });
    go.onclick = () => closeReviews();
    return wrap.replaceChildren(el('p', { class: 'sub small' }, 'レビューを書くには、新しい利用規約への同意が必要です。', go, 'で同意してください。'));
  }
  const stars = el('div', { class: 'stars', role: 'radiogroup', 'aria-label': '評価' });
  const paint = () => [...stars.children].forEach((b, i) => b.classList.toggle('on', i < reviewRating));
  for (let i = 1; i <= 5; i++) {
    const b = el('button', { type: 'button', 'aria-label': `★${i}`, text: '★' });
    b.onclick = () => { reviewRating = i; paint(); };
    stars.append(b);
  }
  const text = el('textarea', { rows: '3', maxlength: '300', placeholder: 'ひとこと（任意・300 文字まで。公開されます）' });
  text.value = mine ? mine.comment : '';
  const msgEl = el('div', { class: 'msg' });
  const send = el('button', { class: 'btn primary', type: 'button', text: mine ? 'レビューを直す' : 'レビューを送る' });
  send.onclick = async () => {
    if (!reviewRating) return (msgEl.textContent = ERRORS['wm:rating'], msgEl.className = 'msg error');
    send.disabled = true;
    let { error } = await sb.rpc('wm_mod_review_put', { p_mod_id: reviewMod.id, p_rating: reviewRating, p_comment: text.value.trim() });
    if (error && String(error.message).includes('wm:terms')) {
      await sb.auth.refreshSession();
      ({ error } = await sb.rpc('wm_mod_review_put', { p_mod_id: reviewMod.id, p_rating: reviewRating, p_comment: text.value.trim() }));
    }
    send.disabled = false;
    if (error) { msgEl.textContent = jaError(error); msgEl.className = 'msg error'; return; }
    msgEl.textContent = 'ありがとうございます。レビューを送りました。'; msgEl.className = 'msg ok';
    loadReviews();
    sb.rpc('wm_mod_stats').then(({ data }) => { stats = Object.fromEntries((data || []).map(r => [r.mod_id, r])); render(); });
  };
  const del = mine ? el('button', { class: 'btn', type: 'button', text: 'レビューを消す' }) : null;
  if (del) del.onclick = async () => {
    if (!confirm('あなたのレビューを消しますか？')) return;
    await sb.rpc('wm_mod_review_delete', { p_mod_id: reviewMod.id });
    reviewRating = 0;
    renderReviewForm();
    loadReviews();
  };
  wrap.replaceChildren(el('b', { text: mine ? 'あなたのレビュー' : 'レビューを書く' }), el('div', {}, stars), text,
    el('div', { style: 'display:flex;gap:8px;margin-top:8px' }, send, del), msgEl,
    el('p', { class: 'sub small', text: 'レビューは公開されます（メールアドレスなどは出ません）。自分の MOD にはレビューできません。' }));
  paint();
}

// ================= スクリーンショットを大きく =================
function openShots(m, shots) {
  $('shot-body').replaceChildren(el('h3', { style: 'margin:0 0 8px', text: m.name }),
    ...shots.map(s => el('p', {}, el('img', { src: s, alt: `${m.name} のスクリーンショット` }))));
  $('shot-dialog').classList.remove('hidden');
}
$('shot-close').onclick = () => $('shot-dialog').classList.add('hidden');
$('shot-dialog').addEventListener('click', e => { if (e.target.id === 'shot-dialog') $('shot-dialog').classList.add('hidden'); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { $('shot-dialog').classList.add('hidden'); if (reviewMod) closeReviews(); }
});

let searchTimer = null;
$('search').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { view.q = $('search').value.trim(); update(); }, 150);
});
$('search').addEventListener('keydown', e => {
  if (e.key === 'Escape') { $('search').value = ''; view.q = ''; update(); }
});
$('sort').onchange = () => { view.sort = $('sort').value; update(); };
$('ver').onchange = () => { view.ver = $('ver').value; update(); };
$('no-net').onchange = () => { view.noNet = $('no-net').checked; update(); };
$('no-write').onchange = () => { view.noWrite = $('no-write').checked; update(); };
$('more').onclick = () => { view.limit += PAGE; render(); };
$('reset').onclick = () => {
  Object.assign(view, { q: '', ver: '', noNet: false, noWrite: false, feats: new Set(), author: '' });
  $('search').value = ''; $('ver').value = ''; $('no-net').checked = false; $('no-write').checked = false;
  update();
};
// 「/」で検索欄へ
document.addEventListener('keydown', e => {
  if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
  e.preventDefault();
  showTab('find');
  $('search').focus();
});

// ================= 投稿 =================
let session = null;
let pollTimer = null;
const consented = () => !!session && ((session.user.user_metadata || {}).terms_version || '') >= WM.termsVersion;

function showSubmit() {
  $('sub-login').classList.toggle('hidden', !!session);
  $('sub-consent').classList.toggle('hidden', !session || consented());
  $('sub-form').classList.toggle('hidden', !session || !consented());
  $('mine-login').classList.toggle('hidden', !!session);
  $('mine').classList.toggle('hidden', !session);
  $('nav-login').classList.toggle('hidden', !!session);
  $('nav-user').classList.toggle('hidden', !session);
  if (!session) {
    myMods = new Set();
    renderOwned();
    return;
  }
  $('nav-user').textContent = session.user.email;
  $('sub-user').textContent = `${session.user.email} でログイン中`;
  loadMine();
}

$('consent-btn').onclick = async () => {
  if (!$('consent-agree').checked) return alert('同意する場合はチェックを入れてください。');
  $('consent-btn').disabled = true;
  try {
    const { data, error } = await sb.auth.updateUser({ data: { terms_version: WM.termsVersion } });
    if (error) throw error;
    session.user = data.user;
    await sb.auth.refreshSession();   // 新しい同意を含んだ鍵（JWT）にする
    showSubmit();
  } catch (e) {
    alert(jaError(e));
  } finally {
    $('consent-btn').disabled = false;
  }
};

function subMsg(text, kind) { const m = $('sub-msg'); m.textContent = text || ''; m.className = 'msg ' + (kind || ''); }

// ---- 更新（公開中の自分の MOD に新しいバージョンを出す） ----
let owned = {};          // MOD の名前 → 公開中の一覧の情報（自分が持ち主のもの）
let updateTarget = null; // 更新する MOD の名前

function setUpdate(modId) {
  updateTarget = modId;
  const m = owned[modId];
  $('sub-update').classList.toggle('hidden', !m);
  if (m) {
    $('sub-update-title').textContent = `「${m.name}」の新しいバージョンを投稿`;
    $('sub-update-desc').textContent = `公開中は v${m.version} です。MOD_INFO の version を ${m.version} より大きくして、`
      + `ファイル名 ${modId}.py（または ${modId}.zip）で投稿してください。`;
  }
  checkFile();
}
$('sub-update-cancel').onclick = () => { setUpdate(null); $('sub-file').value = ''; checkFile(); };

// .py なら MOD_INFO の version を読む（zip は審査で確かめる）
const readVersion = file => new Promise(resolve => {
  if (!file.name.endsWith('.py')) return resolve(null);
  const r = new FileReader();
  r.onload = () => {
    const m = String(r.result).match(/["']version["']\s*:\s*["']([0-9.]+)["']/);
    resolve(m ? m[1] : null);
  };
  r.onerror = () => resolve(null);
  r.readAsText(file);
});

let fileProblem = null;   // 投稿前に分かる問題（あれば投稿させない）
async function checkFile() {
  const f = $('sub-file').files[0];
  fileProblem = null;
  subMsg('');
  $('sub-file-info').textContent = '';
  if (!f) return;
  if (!MOD_FILE.test(f.name)) fileProblem = ERRORS['wm:name'];
  else if (f.size > MAX_SIZE || f.size === 0) fileProblem = ERRORS['wm:size'];
  const id = f.name.replace(/\.(py|zip)$/, '');
  if (!fileProblem) {
    if (!updateTarget && owned[id]) setUpdate(id);   // 自分の公開中の MOD と同じ名前なら更新として扱う
    if (updateTarget && id !== updateTarget) {
      fileProblem = `更新するときは、ファイル名を ${updateTarget}.py（または ${updateTarget}.zip）にしてください。`;
    }
  }
  if (!fileProblem && owned[id]) {
    const v = await readVersion(f);
    const cur = owned[id].version;
    if (v && cmpVersion(v, cur) <= 0) fileProblem = `MOD_INFO の version（${v}）を、公開中の ${cur} より大きくしてください。`;
    $('sub-file-info').textContent = `「${owned[id].name}」の更新: v${cur} → ${v ? 'v' + v : '（審査で確認）'}（${fmtSize(f.size)}）`;
  } else if (!fileProblem) {
    $('sub-file-info').textContent = `新しい MOD: ${id}（${fmtSize(f.size)}）`;
  }
  if (fileProblem) subMsg(fileProblem, 'error');
}
$('sub-file').addEventListener('change', checkFile);

const toBase64 = file => new Promise((resolve, reject) => {
  const r = new FileReader();
  r.onload = () => resolve(String(r.result).split(',')[1] || '');
  r.onerror = () => reject(new Error('wm:file'));
  r.readAsDataURL(file);
});

// スクリーンショット（3 枚まで、1 枚 300KB まで。審査で作り直してから公開する）
function shotProblem() {
  const files = [...$('sub-shots').files];
  if (files.length > 3) return ERRORS['wm:shots'];
  for (const f of files) {
    if (!/^image\/(png|jpeg)$/.test(f.type)) return `「${f.name}」は PNG か JPEG の画像にしてください。`;
    if (f.size > MAX_SHOT) return `「${f.name}」が大きすぎます（300KB まで）。`;
  }
  return null;
}
$('sub-shots').addEventListener('change', () => {
  const files = [...$('sub-shots').files];
  const p = shotProblem();
  $('sub-shots-info').textContent = p || (files.length ? `${files.length} 枚（${files.map(f => fmtSize(f.size)).join('・')}）` : '');
  $('sub-shots-info').style.color = p ? 'var(--down)' : '';
});

$('sub-form').onsubmit = async (e) => {
  e.preventDefault();
  const f = $('sub-file').files[0];
  if (!f) return subMsg('ファイルを選んでください。', 'error');
  if (!MOD_FILE.test(f.name)) return subMsg(ERRORS['wm:name'], 'error');
  if (f.size > MAX_SIZE || f.size === 0) return subMsg(ERRORS['wm:size'], 'error');
  await checkFile();
  if (fileProblem) return;
  const sp = shotProblem();
  if (sp) return subMsg(sp, 'error');
  if (!$('sub-agree').checked) return subMsg(ERRORS['wm:agree'], 'error');
  $('sub-btn').disabled = true;
  subMsg('送信しています…');
  try {
    const shots = await Promise.all([...$('sub-shots').files].map(toBase64));
    const args = { p_file_name: f.name, p_file_b64: await toBase64(f), p_agreed: true, p_changes: $('sub-changes').value.trim(),
                   p_shots: shots };
    let { error } = await sb.rpc('wm_mod_submit', args);
    if (error && String(error.message).includes('wm:terms')) {
      // 同意する前に作られたログインの鍵（JWT）には同意が入っていないので、作り直してもう一度送る
      await sb.auth.refreshSession();
      ({ error } = await sb.rpc('wm_mod_submit', args));
    }
    if (error) throw error;
    const wasUpdate = !!updateTarget;
    $('sub-form').reset();
    setUpdate(null);
    subMsg(`受け付けました。10〜20 分ほどで自動審査が終わり、合格すると${wasUpdate ? '新しいバージョンが' : ''}公開されます。結果は「あなたの MOD」に出ます。`, 'ok');
    loadMine();
  } catch (err) {
    subMsg(jaError(err), 'error');
  } finally {
    $('sub-btn').disabled = false;
  }
};

// ================= あなたの MOD =================
let myMods = new Set();   // 自分が持ち主の MOD の名前（運営者が手元から公開したものも含む）
function renderOwned() {
  owned = {};
  for (const m of mods) if (myMods.has(m.id)) owned[m.id] = m;
  const all = Object.values(owned).sort((a, b) => a.name.localeCompare(b.name, 'ja'));
  const q = $('owned-search').value.trim().toLowerCase();
  const list = all.filter(m => !q || `${m.name} ${m.id}`.toLowerCase().includes(q));
  $('owned').classList.toggle('hidden', !session || !all.length);
  $('badge-mine').classList.toggle('hidden', !all.length);
  $('badge-mine').textContent = all.length;
  $('owned-count').textContent = q ? `（${all.length} 個中 ${list.length} 個）` : `（${all.length} 個）`;
  $('owned-rows').replaceChildren(...list.map(m => {
    const btn = el('button', { class: 'btn primary', type: 'button', text: '新しいバージョンを投稿' });
    btn.onclick = () => {
      showTab('submit');
      setUpdate(m.id);
      scrollTo({ top: 0 });
      $('sub-file').focus();
    };
    return el('tr', {}, el('td', {}, el('b', { text: m.name }), el('div', { class: 'sub small', text: m.id })),
      el('td', { text: `v${m.version}` }), el('td', { text: fmtDate(m.updated) }), el('td', {}, btn));
  }));
  if (updateTarget && !owned[updateTarget]) setUpdate(null);
}
$('owned-search').addEventListener('input', renderOwned);

async function loadMine() {
  const [{ data, error }, mine] = await Promise.all([
    sb.from('wm_mod_submissions').select('id, file_name, status, version, report, created_at, reviewed_at')
      .order('created_at', { ascending: false }).limit(30),
    sb.rpc('wm_my_mods'),
  ]);
  if (error) return;
  myMods = new Set([...(mine.data || []), ...data.filter(s => s.status === 'approved').map(s => s.file_name.replace(/\.(py|zip)$/, ''))]);
  renderOwned();
  const rows = data.map(s => {
    const [label, cls] = STATUS[s.status] || [s.status, ''];
    const report = s.report || {};
    const findings = (report.findings || []).filter(f => s.status === 'rejected' ? f.level === 'block' : f.level === 'note');
    let result;
    if (s.status === 'approved') {
      result = el('div', {}, el('span', { text: `v${s.version} を公開しました` }),
        report.published ? el('div', {}, el('a', { href: report.published, text: 'ファイル' })) : null);
    } else if (s.status === 'rejected') {
      result = el('ul', { class: 'findings' }, ...findings.map(f =>
        el('li', { class: 'block', text: `${f.file ? `${f.file}${f.line ? `:${f.line}` : ''} ` : ''}${f.message}` })));
    } else {
      result = el('span', { class: 'sub', text: '自動審査を待っています' });
    }
    const del = s.status === 'pending' ? el('button', { class: 'btn', type: 'button', text: '取り消す' }) : null;
    if (del) del.onclick = async () => {
      if (!confirm(`${s.file_name} の投稿を取り消しますか？`)) return;
      await sb.from('wm_mod_submissions').delete().eq('id', s.id);
      loadMine();
    };
    return el('tr', {}, el('td', { text: s.file_name }), el('td', { text: fmtDate(s.created_at) }),
      el('td', {}, el('span', { class: `tag ${cls}`, text: label })), el('td', {}, result), el('td', {}, del));
  });
  $('mine-rows').replaceChildren(...(rows.length ? rows : [el('tr', {}, el('td', { colspan: '5', class: 'sub', text: 'まだ投稿はありません。' }))]));
  // 審査待ちがあるあいだは 1 分ごとに確認
  clearTimeout(pollTimer);
  if (data.some(s => s.status === 'pending' || s.status === 'reviewing')) {
    pollTimer = setTimeout(() => { loadMine(); loadMods(); }, 60000);
  }
}

loadView();
showTab(location.hash.slice(1));
sb.auth.onAuthStateChange((_event, s) => { session = s; showSubmit(); });
sb.auth.getSession().then(({ data }) => { session = data.session; showSubmit(); });
loadMods();
