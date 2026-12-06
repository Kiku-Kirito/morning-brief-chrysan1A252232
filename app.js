'use strict';

const WEEK = ['日', '月', '火', '水', '木', '金', '土'];
const NEWS_ORDER = ['国内社会', '国内経済', '海外', 'スタートアップ・テック'];
const COLLAPSE_KEY = 'collapsed-sections';

const $ = (id) => document.getElementById(id);
const view = $('view');

let index = [];      // [{date, headline, nikkei_pct}] 新しい順
let current = null;  // 表示中の日付 'YYYY-MM-DD'
const cache = new Map();

/* ── ユーティリティ ───────────────────────── */
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function safeUrl(u) {
  try { const x = new URL(u); return /^https?:$/.test(x.protocol) ? x.href : '#'; } catch { return '#'; }
}
function parseDate(d) { const [y, m, dd] = d.split('-').map(Number); return new Date(y, m - 1, dd); }
function jpDate(d) { const x = parseDate(d); return `${x.getMonth() + 1}月${x.getDate()}日（${WEEK[x.getDay()]}）`; }
function shortDate(d) { const x = parseDate(d); return { md: `${x.getMonth() + 1}/${x.getDate()}`, wd: WEEK[x.getDay()] }; }
function todayJST() {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
}
function dir(n) { return n > 0 ? 'up' : n < 0 ? 'down' : 'flat'; }
function fmtNum(n, digits) {
  if (typeof n !== 'number') return esc(n ?? '—');
  const d = digits ?? (Math.abs(n) >= 1000 ? 2 : Math.abs(n) >= 100 ? 2 : 2);
  return n.toLocaleString('ja-JP', { minimumFractionDigits: d, maximumFractionDigits: d });
}
function signed(n, digits = 2) {
  if (typeof n !== 'number') return '';
  const s = n > 0 ? '+' : n < 0 ? '−' : '±';
  return s + Math.abs(n).toLocaleString('ja-JP', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function arrow(n) { return n > 0 ? '▲' : n < 0 ? '▼' : '―'; }
function loadCollapsed() { try { return new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY) || '[]')); } catch { return new Set(); } }
function saveCollapsed(set) { try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...set])); } catch {} }

/* ── 天気アイコン ─────────────────────────── */
const SUN = '<circle cx="24" cy="24" r="8" fill="#F2A33A"/><g stroke="#F2A33A" stroke-width="3" stroke-linecap="round"><path d="M24 6v5M24 37v5M6 24h5M37 24h5M11.3 11.3l3.5 3.5M33.2 33.2l3.5 3.5M11.3 36.7l3.5-3.5M33.2 14.8l3.5-3.5"/></g>';
const CLOUD = (y = 0, c = '#A9B4C2') => `<path transform="translate(0 ${y})" d="M15 36h19a7 7 0 0 0 0-14 10 10 0 0 0-19-2 8 8 0 0 0 0 16z" fill="${c}"/>`;
const ICONS = {
  sun: SUN,
  'cloud-sun': '<g transform="translate(-6 -6) scale(.8)">' + SUN + '</g>' + CLOUD(4),
  cloud: CLOUD(0),
  rain: CLOUD(-4, '#8E9BAD') + '<g stroke="#3D7BE0" stroke-width="3" stroke-linecap="round"><path d="M17 38l-2 5M25 38l-2 5M33 38l-2 5"/></g>',
  snow: CLOUD(-4, '#A9B4C2') + '<g fill="#7FB0F0"><circle cx="16" cy="41" r="2.2"/><circle cx="24" cy="43" r="2.2"/><circle cx="32" cy="41" r="2.2"/></g>',
  thunder: CLOUD(-4, '#7D8796') + '<path d="M25 33l-5 8h5l-3 7 8-10h-5l3-5z" fill="#F2B233"/>',
};
function wxIcon(name, cls = '') {
  const body = ICONS[name] || ICONS[guessIcon(name)] || ICONS.cloud;
  return `<svg class="${cls}" viewBox="0 0 48 48" aria-hidden="true">${body}</svg>`;
}
function guessIcon(text = '') {
  if (/雷/.test(text)) return 'thunder';
  if (/雪/.test(text)) return 'snow';
  if (/雨/.test(text)) return 'rain';
  if (/晴/.test(text) && /曇/.test(text)) return 'cloud-sun';
  if (/晴/.test(text)) return 'sun';
  return 'cloud';
}

/* ── データ取得 ───────────────────────────── */
async function getJSON(path) {
  const res = await fetch(`${path}?t=${Date.now()}`, { cache: 'no-store' });
  if (!res.ok) throw new Error(res.status);
  return res.json();
}
async function loadIndex() {
  index = await getJSON('briefs/index.json');
  index.sort((a, b) => (a.date < b.date ? 1 : -1));
}
async function loadBrief(date) {
  if (cache.has(date)) return cache.get(date);
  const b = await getJSON(`briefs/${date}.json`);
  cache.set(date, b);
  return b;
}

/* ── 描画 ─────────────────────────────────── */
function section(id, title, body, aside = '') {
  const collapsed = loadCollapsed().has(id);
  return `<section class="section${collapsed ? ' collapsed' : ''}" data-sec="${id}">
    <button class="section-title" aria-expanded="${!collapsed}">${esc(title)}<span class="sec-right">${aside}<span class="chev"></span></span></button>
    <div class="section-body">${body}</div>
  </section>`;
}

/* 題字：大きな日付と天気、今朝の要約 */
function renderMasthead(b) {
  const x = parseDate(b.date || current);
  const w = b.weather;
  const wx = w ? `<div class="mast-wx">
      ${wxIcon(guessIcon(w.summary))}
      <div class="t"><span class="hi">${esc(w.high ?? '—')}°</span> / <span class="lo">${esc(w.low ?? '—')}°</span></div>
    </div>` : '';
  return `<header class="masthead">
    <div class="mast-top">
      <div>
        <div class="mast-kicker">${x.getFullYear()}年 朝ブリーフ</div>
        <div class="mast-date"><span class="md">${x.getMonth() + 1}.${x.getDate()}</span><span class="wd">${WEEK[x.getDay()]}曜日</span></div>
      </div>
      ${wx}
    </div>
    ${b.headline ? `<h1 class="lead">${esc(b.headline)}</h1>` : ''}
  </header>`;
}

function numbered(arr) {
  return `<ol class="numbered">${arr.map((x, i) => `<li><span class="n">${i + 1}</span><span>${esc(x)}</span></li>`).join('')}</ol>`;
}

function renderWeather(w) {
  if (!w) return '';
  const periods = (w.periods || []).map((p) => `
    <div class="wx-period">
      <div class="t">${esc(p.label)}</div>
      <div class="tm num">${esc(p.time)}</div>
      ${wxIcon(p.icon || guessIcon(p.weather))}
      <div class="deg num">${esc(p.temp ?? '—')}°</div>
      <div class="pop${p.pop >= 30 ? ' wet' : ''}">降水 <span class="num">${esc(p.pop ?? '—')}%</span></div>
    </div>`).join('');
  const src = w.source ? `<div class="sources">出典：<a href="${safeUrl(w.source.url)}" target="_blank" rel="noopener">${esc(w.source.title)}</a></div>` : '';
  return section('weather', '今日の天気', `
    <p class="wx-summary">${esc(w.summary)}${w.area ? `<span class="wx-area">${esc(w.area)}</span>` : ''}</p>
    ${periods ? `<div class="wx-periods">${periods}</div>` : ''}
    ${w.advice ? `<p class="wx-advice">${esc(w.advice)}</p>` : ''}
    ${src}`);
}

function quote(t, extraClass = '') {
  const move = t.change ?? t.change_pct;
  const d = dir(move);
  const pct = typeof t.change_pct === 'number' ? `${arrow(move)} ${signed(t.change_pct)}%` : `${arrow(move)} ${signed(t.change)}`;
  const abs = typeof t.change_pct === 'number' && typeof t.change === 'number' ? `<span class="abs num">${signed(t.change)}</span>` : '';
  const label = d === 'up' ? '上昇' : d === 'down' ? '下落' : '変わらず';
  return `<li class="q ${d}${extraClass}">
    <span class="nm">${esc(t.name)}</span>
    <span class="val num">${fmtNum(t.value, 2)}</span>
    <span class="chg"><span class="pct num" aria-label="${label} ${esc(pct.slice(2))}">${pct}</span>${abs}</span>
  </li>`;
}

function renderMarket(m) {
  if (!m) return '';
  const sources = (m.sources || []).map((s) => `<a href="${safeUrl(s.url)}" target="_blank" rel="noopener">${esc(s.title)}</a>`).join('、');
  const idx = (m.indices || []).map((t) => quote(t));
  const fx = (m.fx || []).map((t, i) => quote(t, i === 0 && idx.length ? ' fx-start' : ''));
  return section('market', '株式市場', `
    ${idx.length + fx.length ? `<ul class="quotes">${idx.join('')}${fx.join('')}</ul>` : ''}
    ${m.highlights?.length ? `<h3 class="sub-title">注目材料</h3>${numbered(m.highlights)}` : ''}
    ${m.today?.length ? `<h3 class="sub-title">今日の予定</h3>${numbered(m.today)}` : ''}
    ${sources ? `<div class="sources">出典：${sources}</div>` : ''}`,
  m.as_of ? `<span class="asof">${esc(m.as_of)}</span>` : '');
}

function renderNews(news) {
  if (!news?.length) return '';
  const cats = NEWS_ORDER.filter((c) => news.some((n) => n.category === c));
  news.forEach((n) => { if (!cats.includes(n.category)) cats.push(n.category); });
  const chips = ['すべて', ...cats].map((c, i) => `<button class="chip" data-cat="${esc(i ? c : '')}" aria-pressed="${i === 0}">${esc(c)}</button>`).join('');
  const items = news.map((n, i) => `
    <a class="item news-item" data-cat="${esc(n.category)}" href="${safeUrl(n.url)}" target="_blank" rel="noopener">
      <span class="n">${i + 1}</span>
      <div>
        <span class="cat">${esc(n.category)}</span>
        <h3>${esc(n.title)}</h3>
        <p>${esc(n.summary)}</p>
        <span class="src">${esc(n.source || 'リンク')}<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 16L16 8M9 8h7v7"/></svg></span>
      </div>
    </a>`).join('');
  return section('news', 'ニュース', `<div class="chips">${chips}</div><div class="news-list">${items}</div>`);
}

function renderTrivia(t) {
  if (!t?.length) return '';
  return section('trivia', '今日は何の日', `<div class="trivia">${t.map((x, i) => `
    <div class="item"><span class="n">${i + 1}</span><div><h3>${esc(x.title)}</h3><p>${esc(x.body)}</p></div></div>`).join('')}</div>`);
}

function renderBrief(b) {
  const gen = b.generated_at ? new Date(b.generated_at).toLocaleTimeString('ja-JP', { timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit' }) : '';
  view.innerHTML = `
    ${b.sample ? '<div class="sample-banner">これは見た目確認用のサンプルです。数値やニュースは実際のものではありません。</div>' : ''}
    ${renderMasthead(b)}
    <div id="due-soon">${b.date === index[0]?.date ? Tasks.dueSoonHTML() : ''}</div>
    ${renderWeather(b.weather)}
    ${renderMarket(b.market)}
    ${renderNews(b.news)}
    ${renderTrivia(b.trivia)}
    <div class="footer">${gen ? `${gen} に作成` : ''}</div>`;
}

function renderEmpty(title, msg, retry) {
  view.innerHTML = `<div class="empty"><h2>${esc(title)}</h2><p>${esc(msg)}</p>${retry ? '<button id="retry">再読み込み</button>' : ''}</div>`;
  if (retry) $('retry').onclick = () => start();
}

function renderHeader() {
  const i = index.findIndex((x) => x.date === current);
  $('date-main').textContent = current ? jpDate(current) : '朝ブリーフ';
  let sub = '過去のブリーフ';
  if (current) {
    const days = Math.round((parseDate(todayJST()) - parseDate(current)) / 86400000);
    sub = days === 0 ? '今日' : days === 1 ? '昨日' : days > 1 ? `${days}日前` : sub;
  }
  $('date-sub').textContent = sub;
  $('btn-prev').disabled = i < 0 || i >= index.length - 1;
  $('btn-next').disabled = i <= 0;
}

/* ── 画面遷移 ─────────────────────────────── */
let tab = 'brief';

function setTab(next) {
  tab = next === 'tasks' ? 'tasks' : 'brief';
  const tasks = tab === 'tasks';
  $('topbar-brief').hidden = tasks;
  view.hidden = tasks;
  $('topbar-tasks').hidden = !tasks;
  $('tasks-view').hidden = !tasks;
  document.querySelectorAll('.tab').forEach((b) => {
    if (b.dataset.tab === tab) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  history.replaceState(null, '', tasks ? '#tasks' : current ? `#${current}` : location.pathname);
  if (tasks) Tasks.render(); else updateDueSoon();
  window.scrollTo({ top: 0 });
  onScroll();
}

// ブリーフ画面の「締切が近いタスク」は、最新のブリーフを見ているときだけ出す
function updateDueSoon() {
  const box = $('due-soon');
  if (box) box.innerHTML = current && current === index[0]?.date ? Tasks.dueSoonHTML() : '';
}

async function show(date, direction) {
  current = date;
  if (tab === 'brief' && location.hash.slice(1) !== date) history.replaceState(null, '', `#${date}`);
  renderHeader();
  if (direction) {
    view.classList.add(direction === 'older' ? 'leaving-right' : 'leaving-left');
    await new Promise((r) => setTimeout(r, 150));
  } else if (!cache.has(date)) {
    view.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
  }
  try {
    const b = await loadBrief(date);
    if (current !== date) return;
    renderBrief(b);
  } catch {
    renderEmpty('読み込めませんでした', '通信状況を確認して、もう一度お試しください。', true);
  }
  view.classList.remove('leaving-left', 'leaving-right');
  if (tab === 'brief') window.scrollTo({ top: 0 });
  // 前後の日を先読み
  const i = index.findIndex((x) => x.date === date);
  [index[i - 1], index[i + 1]].forEach((x) => x && loadBrief(x.date).catch(() => {}));
}

function step(delta) {
  const i = index.findIndex((x) => x.date === current);
  const next = index[i + delta];
  if (next) show(next.date, delta > 0 ? 'older' : 'newer');
}

/* ── 過去のブリーフ一覧 ───────────────────── */
function openSheet() {
  $('archive').innerHTML = index.map((x) => {
    const s = shortDate(x.date);
    const p = typeof x.nikkei_pct === 'number' ? `<span class="p ${dir(x.nikkei_pct)}">${signed(x.nikkei_pct)}%</span>` : '<span></span>';
    return `<li><button data-date="${x.date}" aria-current="${x.date === current}">
      <span class="d">${s.md}<small>${s.wd}曜日</small></span>
      <span class="h">${esc(x.headline)}</span>${p}
    </button></li>`;
  }).join('');
  Sheet.open('sheet', '[aria-current="true"]');
}

/* ── イベント ─────────────────────────────── */
$('btn-prev').onclick = () => step(1);
$('btn-next').onclick = () => step(-1);
$('btn-date').onclick = openSheet;
$('archive').onclick = (e) => {
  const btn = e.target.closest('button[data-date]');
  if (!btn) return;
  Sheet.close(false);
  show(btn.dataset.date);
};
document.querySelectorAll('.tab').forEach((b) => { b.onclick = () => setTab(b.dataset.tab); });
document.addEventListener('click', (e) => { if (e.target.closest('[data-goto-tasks]')) setTab('tasks'); });
Tasks.onChange(() => { if (tab === 'brief') updateDueSoon(); });

view.addEventListener('click', (e) => {
  const title = e.target.closest('.section-title');
  if (title) {
    const sec = title.closest('.section');
    const set = loadCollapsed();
    const collapsed = sec.classList.toggle('collapsed');
    title.setAttribute('aria-expanded', String(!collapsed));
    collapsed ? set.add(sec.dataset.sec) : set.delete(sec.dataset.sec);
    saveCollapsed(set);
    return;
  }
  const chip = e.target.closest('.chip');
  if (chip) {
    const cat = chip.dataset.cat;
    chip.parentElement.querySelectorAll('.chip').forEach((c) => c.setAttribute('aria-pressed', String(c === chip)));
    view.querySelectorAll('.news-item').forEach((n) => { n.hidden = !!cat && n.dataset.cat !== cat; });
  }
});

// 左右スワイプで日付移動（右へスワイプ＝前の日）
let tx = 0, ty = 0, tracking = false;
view.addEventListener('touchstart', (e) => {
  if (e.target.closest('.wx-periods, .chips')) { tracking = false; return; }
  tracking = true; tx = e.touches[0].clientX; ty = e.touches[0].clientY;
}, { passive: true });
view.addEventListener('touchend', (e) => {
  if (!tracking) return;
  const dx = e.changedTouches[0].clientX - tx;
  const dy = e.changedTouches[0].clientY - ty;
  if (Math.abs(dx) > 70 && Math.abs(dx) > Math.abs(dy) * 1.8) step(dx > 0 ? 1 : -1);
}, { passive: true });

// スクロールしたら上部バーに区切り線を出す
function onScroll() {
  document.querySelectorAll('.topbar').forEach((t) => t.classList.toggle('scrolled', window.scrollY > 8));
}
window.addEventListener('scroll', onScroll, { passive: true });

window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { Sheet.close(); return; }
  if (tab !== 'brief' || Sheet.current || e.target.closest('input, textarea, select')) return;
  if (e.key === 'ArrowLeft') step(1);
  if (e.key === 'ArrowRight') step(-1);
});

// アプリに戻ってきたとき、新しいブリーフが出ていれば反映
document.addEventListener('visibilitychange', async () => {
  if (document.visibilityState !== 'visible') return;
  const latest = index[0]?.date;
  try {
    await loadIndex();
    if (index[0]?.date !== latest && current === latest) show(index[0].date);
    else renderHeader();
  } catch {}
});

/* ── 起動 ─────────────────────────────────── */
async function start() {
  view.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
  try {
    await loadIndex();
  } catch {
    renderEmpty('読み込めませんでした', '通信状況を確認して、もう一度お試しください。', true);
    return;
  }
  if (!index.length) {
    renderHeader();
    renderEmpty('まだブリーフがありません', '毎朝8時ごろに最初のブリーフが届きます。', true);
    return;
  }
  const want = location.hash.slice(1);
  show(index.some((x) => x.date === want) ? want : index[0].date);
}

if ('serviceWorker' in navigator && location.protocol !== 'file:') {
  navigator.serviceWorker.register('sw.js').catch(() => {});
}
if (location.hash === '#tasks') setTab('tasks');
start();
