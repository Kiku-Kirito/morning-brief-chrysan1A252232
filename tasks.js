'use strict';
/*
 * タスク管理
 * - タスクはこの端末の localStorage に保存する（公開リポジトリには書かない）
 * - 同期を設定すると、自分の private リポジトリの tasks.json と GitHub API で読み書きする
 * - 同期の衝突はタスクごとに「新しく更新したほう」を残す。削除は印（deleted）で伝える
 */

/* ── 下から出るシートの開け閉め（ブリーフ側と共用） ───── */
const Sheet = (() => {
  let openId = null;
  let opener = null;
  const el = (id) => document.getElementById(id);
  function open(id, focusSel) {
    if (openId) close(false);
    opener = document.activeElement;
    openId = id;
    el(id).hidden = false;
    el('sheet-backdrop').hidden = false;
    document.body.style.overflow = 'hidden';
    const target = (focusSel && el(id).querySelector(focusSel)) || el(id).querySelector('.sheet-close');
    if (target) target.focus({ preventScroll: true });
  }
  function close(restore = true) {
    if (!openId) return;
    el(openId).hidden = true;
    el('sheet-backdrop').hidden = true;
    document.body.style.overflow = '';
    openId = null;
    if (restore && opener && document.contains(opener)) opener.focus({ preventScroll: true });
  }
  document.addEventListener('click', (e) => {
    if (e.target.closest('.sheet-close') || e.target.id === 'sheet-backdrop') close();
  });
  return { open, close, get current() { return openId; } };
})();

const Tasks = (() => {
  const KEY = 'tasks-v1';
  const CFG_KEY = 'tasks-sync-v1';
  const LAST_KEY = 'tasks-last-sync';
  const FILE = 'tasks.json';
  const WEEK = ['日', '月', '火', '水', '木', '金', '土'];
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const read = (k, d) => { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } };
  const write = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)); } catch {} };

  let items = read(KEY, []);
  if (!Array.isArray(items)) items = [];
  const state = { syncing: false, lastSync: read(LAST_KEY, null), error: '' };
  const listeners = new Set();
  let doneOpen = false;
  let editingId = null;

  const emit = () => listeners.forEach((f) => { try { f(); } catch (e) { console.error(e); } });
  const uid = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2));
  const live = () => items.filter((t) => !t.deleted);

  /* ── 変更 ─────────────────────────────── */
  function commit() { write(KEY, items); emit(); scheduleSync(); }
  function save(patch) {
    const now = Date.now();
    const i = patch.id ? items.findIndex((x) => x.id === patch.id) : -1;
    const base = i >= 0 ? items[i] : { id: uid(), created: now, done: false };
    const next = { ...base, ...patch, id: base.id, updated: now };
    if (i >= 0) items[i] = next; else items.push(next);
    commit();
  }
  function toggle(id) {
    const t = items.find((x) => x.id === id && !x.deleted);
    if (t) save({ id, done: !t.done, doneAt: t.done ? null : Date.now() });
  }
  function remove(id) {
    const i = items.findIndex((x) => x.id === id);
    if (i < 0) return;
    items[i] = { id, deleted: true, updated: Date.now() };
    commit();
  }

  /* ── 日付 ─────────────────────────────── */
  const pad = (n) => String(n).padStart(2, '0');
  const ymd = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const parse = (s) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
  const daysFrom = (today, s) => Math.round((parse(s) - parse(today)) / 86400000);
  function bucket(t, today, nowHM) {
    if (!t.dueDate) return 'none';
    const diff = daysFrom(today, t.dueDate);
    if (diff < 0 || (diff === 0 && t.dueTime && t.dueTime < nowHM)) return 'overdue';
    if (diff === 0) return 'today';
    if (diff === 1) return 'tomorrow';
    if (diff <= 7) return 'week';
    return 'later';
  }
  function dueText(t, today) {
    if (!t.dueDate) return '';
    const d = parse(t.dueDate);
    const diff = daysFrom(today, t.dueDate);
    const day = diff === 0 ? '今日' : diff === 1 ? '明日' : `${d.getMonth() + 1}/${d.getDate()}（${WEEK[d.getDay()]}）`;
    return `${day}${t.dueTime ? ` ${t.dueTime}` : ''}`;
  }
  const sortKey = (t) => `${t.dueDate || '9999-99-99'} ${t.dueTime || '99:99'} ${String(t.created || 0).padStart(15, '0')}`;
  function now() { const d = new Date(); return { today: ymd(d), hm: `${pad(d.getHours())}:${pad(d.getMinutes())}` }; }

  /* ── 描画 ─────────────────────────────── */
  const GROUPS = [
    ['overdue', '期限切れ'], ['today', '今日'], ['tomorrow', '明日'],
    ['week', '7日以内'], ['later', 'それ以降'], ['none', '締切なし'],
  ];
  const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12.5l4 4 8-9"/></svg>';

  function row(t, today, b) {
    const note = (t.note || '').split('\n').find((l) => l.trim()) || '';
    const due = dueText(t, today);
    return `<li class="task${t.done ? ' done' : ''}">
      <button class="check" type="button" data-toggle="${esc(t.id)}" aria-pressed="${!!t.done}" aria-label="${t.done ? '未完了に戻す' : '完了にする'}：${esc(t.title)}">${CHECK}</button>
      <button class="task-main" type="button" data-edit="${esc(t.id)}">
        <span class="task-title">${esc(t.title)}</span>
        ${due || note ? `<span class="task-meta">${due ? `<span class="task-due ${b === 'overdue' && !t.done ? 'overdue' : ''}">${b === 'overdue' && !t.done ? '期限切れ ' : ''}${esc(due)}</span>` : ''}${note ? `<span class="task-note">${esc(note)}</span>` : ''}</span>` : ''}
      </button>
    </li>`;
  }

  function syncLine() {
    if (!read(CFG_KEY, null)) return '<button class="sync-line" type="button" data-open-sync>この端末だけに保存中。同期を設定する</button>';
    if (state.syncing) return '<p class="sync-line">同期中…</p>';
    if (state.error) return `<button class="sync-line error" type="button" data-open-sync>${esc(state.error)}</button>`;
    if (state.lastSync) {
      const d = new Date(state.lastSync);
      return `<p class="sync-line">同期済み ${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}</p>`;
    }
    return '<p class="sync-line">まだ同期していません</p>';
  }

  function render() {
    const root = $('tasks-view');
    updateChrome();
    if (!root || root.hidden) return;
    const { today, hm } = now();
    const open = live().filter((t) => !t.done).sort((a, b) => (sortKey(a) < sortKey(b) ? -1 : 1));
    const done = live().filter((t) => t.done).sort((a, b) => (b.doneAt || 0) - (a.doneAt || 0));
    const by = {};
    open.forEach((t) => { const k = bucket(t, today, hm); (by[k] = by[k] || []).push(t); });
    const groups = GROUPS.filter(([k]) => by[k]).map(([k, label]) => `
      <section class="task-group" aria-label="${label}">
        <h2 class="group-title${k === 'overdue' ? ' overdue' : ''}">${label}<span class="count num">${by[k].length}</span></h2>
        <ul class="task-list">${by[k].map((t) => row(t, today, k)).join('')}</ul>
      </section>`).join('');
    root.innerHTML = `
      <header class="task-head">
        <div>
          <h1 class="task-h1">やること</h1>
          <p class="task-count">${open.length ? `残り <b class="num">${open.length}</b> 件` : '残りはありません'}</p>
        </div>
        <button class="btn btn-primary add-btn" type="button" data-add>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>追加
        </button>
      </header>
      ${syncLine()}
      ${open.length ? groups : `<div class="task-empty"><p>${done.length ? 'すべて完了しました。' : 'まだタスクはありません。'}</p><p>「追加」から課題や予定を入れてください。</p></div>`}
      ${done.length ? `<details class="done-box"${doneOpen ? ' open' : ''}>
        <summary>完了したタスク <span class="num">${done.length}</span></summary>
        <ul class="task-list">${done.map((t) => row(t, today, '')).join('')}</ul>
        <button class="btn btn-ghost danger" type="button" data-clear-done>完了したタスクをすべて削除</button>
      </details>` : ''}`;
    const det = root.querySelector('.done-box');
    if (det) det.addEventListener('toggle', () => { doneOpen = det.open; });
  }

  /* ブリーフ画面に出す「締切が近いタスク」 */
  function dueSoonHTML() {
    const { today, hm } = now();
    const soon = live().filter((t) => !t.done && ['overdue', 'today', 'tomorrow'].includes(bucket(t, today, hm)))
      .sort((a, b) => (sortKey(a) < sortKey(b) ? -1 : 1));
    if (!soon.length) return '';
    const shown = soon.slice(0, 5);
    return `<section class="due-soon" aria-labelledby="due-soon-title">
      <div class="due-head">
        <h2 class="group-title" id="due-soon-title">締切が近いタスク<span class="count num">${soon.length}</span></h2>
        <button class="text-btn" type="button" data-goto-tasks>すべて見る</button>
      </div>
      <ul class="task-list">${shown.map((t) => row(t, today, bucket(t, today, hm))).join('')}</ul>
    </section>`;
  }

  function urgentCount() {
    const { today, hm } = now();
    return live().filter((t) => !t.done && ['overdue', 'today'].includes(bucket(t, today, hm))).length;
  }

  function updateChrome() {
    const badge = $('tab-badge');
    if (badge) { const n = urgentCount(); badge.hidden = !n; badge.textContent = n > 9 ? '9+' : String(n); }
    const dot = $('sync-dot');
    if (dot) { dot.hidden = !state.error; }
    const st = $('sync-status');
    if (st) {
      const c = read(CFG_KEY, null);
      st.textContent = state.error ? state.error
        : !c ? '同期は設定されていません。'
        : state.syncing ? '同期中…'
        : state.lastSync ? `「${c.repo}」と同期しています。` : `「${c.repo}」に接続します。`;
      st.classList.toggle('error', !!state.error);
    }
  }

  /* ── 追加・編集シート ─────────────────────── */
  function openEditor(id) {
    const t = id ? items.find((x) => x.id === id && !x.deleted) : null;
    editingId = t ? t.id : null;
    $('task-sheet-title').textContent = t ? 'タスクを編集' : 'タスクを追加';
    $('tf-title').value = t?.title || '';
    $('tf-date').value = t?.dueDate || '';
    $('tf-time').value = t?.dueTime || '';
    $('tf-note').value = t?.note || '';
    $('tf-delete').hidden = !t;
    Sheet.open('task-sheet', t ? null : '#tf-title');
  }
  $('task-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const title = $('tf-title').value.trim();
    if (!title) { $('tf-title').focus(); return; }
    const dueDate = $('tf-date').value || '';
    const patch = { title, dueDate, dueTime: dueDate ? ($('tf-time').value || '') : '', note: $('tf-note').value.trim() };
    if (editingId) patch.id = editingId;
    save(patch);
    Sheet.close();
  });
  $('tf-delete').addEventListener('click', () => {
    if (!editingId) return;
    if (!confirm('このタスクを削除しますか？')) return;
    remove(editingId);
    Sheet.close();
  });
  $('task-form').addEventListener('click', (e) => {
    const q = e.target.closest('[data-quick]');
    if (!q) return;
    if (q.dataset.quick === '') { $('tf-date').value = ''; $('tf-time').value = ''; return; }
    const d = new Date(); d.setDate(d.getDate() + Number(q.dataset.quick));
    $('tf-date').value = ymd(d);
  });

  /* ── 同期の設定シート ─────────────────────── */
  function openSync() {
    const c = read(CFG_KEY, null);
    $('sf-repo').value = c?.repo || '';
    $('sf-token').value = '';
    $('sf-token').placeholder = c?.token ? '保存済み（変えるときだけ入力）' : 'github_pat_…';
    updateChrome();
    Sheet.open('sync-sheet', c ? null : '#sf-repo');
  }
  $('sync-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const repo = $('sf-repo').value.trim().replace(/^https?:\/\/github\.com\//, '').replace(/\.git$/, '').replace(/\/$/, '');
    const old = read(CFG_KEY, null);
    const token = $('sf-token').value.trim() || old?.token || '';
    if (!/^[\w.-]+\/[\w.-]+$/.test(repo)) { state.error = 'リポジトリは「ユーザー名/リポジトリ名」の形で入力してください。'; updateChrome(); return; }
    if (!token) { state.error = 'アクセストークンを入力してください。'; updateChrome(); return; }
    write(CFG_KEY, { repo, token });
    $('sf-token').value = '';
    state.error = '';
    sync();
  });
  $('sf-clear').addEventListener('click', () => {
    if (!read(CFG_KEY, null)) return;
    if (!confirm('同期をやめますか？この端末のタスクは残ります。')) return;
    write(CFG_KEY, null);
    write(LAST_KEY, null);
    state.lastSync = null;
    state.error = '';
    $('sf-repo').value = '';
    emit();
  });

  /* ── 画面上の操作（ブリーフ・タスク共通） ───── */
  document.addEventListener('click', (e) => {
    const tg = e.target.closest('[data-toggle]');
    if (tg) { toggle(tg.dataset.toggle); return; }
    const ed = e.target.closest('[data-edit]');
    if (ed) { openEditor(ed.dataset.edit); return; }
    if (e.target.closest('[data-add]')) { openEditor(null); return; }
    if (e.target.closest('[data-open-sync]') || e.target.closest('#btn-sync')) { openSync(); return; }
    if (e.target.closest('[data-clear-done]')) {
      const n = live().filter((t) => t.done).length;
      if (n && confirm(`完了したタスク ${n} 件を削除しますか？`)) {
        const t0 = Date.now();
        items = items.map((t) => (!t.deleted && t.done ? { id: t.id, deleted: true, updated: t0 } : t));
        commit();
      }
    }
  });

  /* ── GitHub との同期 ─────────────────────── */
  const api = (c) => `https://api.github.com/repos/${c.repo}/contents/${FILE}`;
  const headers = (c) => ({ Authorization: `Bearer ${c.token}`, Accept: 'application/vnd.github+json' });
  function b64encode(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }
  const b64decode = (b) => new TextDecoder().decode(Uint8Array.from(atob(b.replace(/\s/g, '')), (ch) => ch.charCodeAt(0)));
  function httpError(status) {
    const m = {
      401: 'トークンが正しくないか、期限が切れています。新しいトークンを入力してください。',
      403: 'トークンにこのリポジトリへの書き込み権限がありません。',
      404: 'リポジトリが見つかりません。名前と、トークンの対象リポジトリを確認してください。',
    }[status] || `同期できませんでした（エラー ${status}）。`;
    return new Error(m);
  }
  async function pull(c) {
    const r = await fetch(`${api(c)}?t=${Date.now()}`, { headers: headers(c), cache: 'no-store' });
    if (r.status === 404) return { list: [], sha: null };
    if (!r.ok) throw httpError(r.status);
    const j = await r.json();
    let data = {};
    try { data = JSON.parse(b64decode(j.content || '') || '{}'); } catch { throw new Error('同期先の tasks.json が読めません。'); }
    return { list: Array.isArray(data.items) ? data.items : [], sha: j.sha };
  }
  function merge(a, b) {
    const m = new Map();
    [...a, ...b].forEach((t) => {
      if (!t || typeof t.id !== 'string') return;
      const o = m.get(t.id);
      if (!o || (t.updated || 0) > (o.updated || 0)) m.set(t.id, t);
    });
    return [...m.values()];
  }
  const canon = (list) => JSON.stringify([...list].sort((x, y) => (x.id < y.id ? -1 : 1)));

  let timer = null;
  let pending = false;
  function scheduleSync(delay = 1200) {
    if (!read(CFG_KEY, null)) return;
    if (state.syncing) { pending = true; return; }
    clearTimeout(timer);
    timer = setTimeout(sync, delay);
  }
  async function sync() {
    const c = read(CFG_KEY, null);
    if (!c || state.syncing) return;
    clearTimeout(timer);
    if (!navigator.onLine) { state.error = 'オフラインです。つながったら同期します。'; emit(); return; }
    state.syncing = true; state.error = ''; emit();
    try {
      for (let attempt = 0; ; attempt++) {
        const { list, sha } = await pull(c);
        items = merge(items, list);
        write(KEY, items);
        if (sha && canon(items) === canon(list)) break; // 変更なし
        const body = JSON.stringify({ version: 1, items }, null, 1);
        const r = await fetch(api(c), {
          method: 'PUT',
          headers: { ...headers(c), 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: 'Update tasks', content: b64encode(body), ...(sha ? { sha } : {}) }),
        });
        if (r.ok) break;
        if ((r.status === 409 || r.status === 422) && attempt < 2) continue; // 別の端末が先に書いた：読み直してやり直す
        throw httpError(r.status);
      }
      state.lastSync = Date.now();
      write(LAST_KEY, state.lastSync);
    } catch (e) {
      state.error = e instanceof TypeError ? '通信できませんでした。あとで自動で同期します。' : e.message;
    } finally {
      state.syncing = false;
      emit();
      if (pending) { pending = false; scheduleSync(); }
    }
  }
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { emit(); scheduleSync(300); } });
  window.addEventListener('online', () => scheduleSync(300));
  // 締切の「今日」「期限切れ」は時間で変わるので、1分ごとに表示を更新
  setInterval(() => { if (document.visibilityState === 'visible' && !Sheet.current) emit(); }, 60000);

  listeners.add(render);
  scheduleSync(500);

  return {
    onChange: (f) => listeners.add(f),
    render,
    dueSoonHTML,
    sync,
  };
})();
