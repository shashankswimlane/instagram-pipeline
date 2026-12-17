/* "Sent again by DM" popup, shared by the analyzer page and the mood board.
 *
 * A reel that was already analysed is not run again when it is DM'd a second time; the pipeline
 * records when that happened (resent_at). This popup lists those reels until they are dismissed,
 * including ones that arrived while no page was open, with a button that finds the reel.
 * Dismissals are remembered in localStorage, so they are shared by both pages.
 *
 * Each page decides how to "find" a reel by listening for the `resent:show` event
 * (detail: { id, key }). If nothing handles it, the reel's analysis page is opened.
 */
(function () {
  const ACK_KEY = 'resentAck';            // newest resent_at the user has dismissed
  const HIDDEN_KEY = 'resentHidden';      // ids dismissed one by one: { id: resent_at }
  const FIRST_LOOK_H = 48;                // on a first visit, show re-sends from the last 2 days
  const POLL_MS = 10000;

  const css = `
  .rs-pop { position:fixed; right:22px; bottom:22px; z-index:9000; width:360px; max-width:calc(100vw - 32px);
    background:#24082f; color:#fff6fb; border:2px solid #ffd84d; border-radius:22px;
    box-shadow:0 22px 50px -14px rgba(0,0,0,.7), 0 0 0 6px rgba(255,216,77,.12);
    font-family:'Outfit','Inter',system-ui,sans-serif; animation:rsIn .28s cubic-bezier(.2,.9,.3,1.2); }
  @keyframes rsIn { from { opacity:0; transform:translateY(18px) scale(.97); } to { opacity:1; transform:none; } }
  .rs-head { display:flex; align-items:center; gap:10px; padding:14px 16px 4px; }
  .rs-head b { font-size:16.5px; font-weight:800; flex:1; }
  .rs-badge { background:#ffd84d; color:#2a0b33; border-radius:999px; font-weight:800; font-size:12px; padding:2px 9px; }
  .rs-x { background:none; border:0; color:#fff6fb; opacity:.7; font-size:20px; cursor:pointer; line-height:1; padding:2px 4px; }
  .rs-x:hover { opacity:1; }
  .rs-desc { font-size:12.5px; opacity:.78; padding:0 16px 8px; line-height:1.4; }
  .rs-list { list-style:none; margin:0; padding:0 10px; max-height:300px; overflow:auto; }
  .rs-item { display:flex; align-items:center; gap:10px; padding:8px 6px; border-top:1px dashed rgba(255,233,244,.14); }
  .rs-item img, .rs-item .rs-ph { width:42px; height:54px; border-radius:10px; object-fit:cover; flex:none; background:#3a1446;
    display:grid; place-items:center; font-size:18px; }
  .rs-meta { flex:1; min-width:0; }
  .rs-id { font-weight:800; font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .rs-when { font-size:11.5px; opacity:.7; }
  .rs-show { background:linear-gradient(180deg,#ffe27a,#ffd84d); color:#2a0b33; border:0; border-radius:12px; font:800 12.5px 'Outfit',sans-serif;
    padding:7px 12px; cursor:pointer; box-shadow:0 3px 0 #c9a21f; }
  .rs-show:hover { transform:translateY(-1px); }
  .rs-show:active { transform:translateY(2px); box-shadow:0 1px 0 #c9a21f; }
  .rs-one { background:none; border:0; color:#fff6fb; opacity:.5; cursor:pointer; font-size:16px; padding:2px; }
  .rs-one:hover { opacity:1; }
  .rs-foot { display:flex; justify-content:flex-end; padding:10px 14px 14px; }
  .rs-ok { background:transparent; color:#fff6fb; border:1.5px solid rgba(255,233,244,.35); border-radius:12px;
    font:700 13px 'Outfit',sans-serif; padding:7px 14px; cursor:pointer; }
  .rs-ok:hover { border-color:#ffd84d; box-shadow:0 0 0 3px rgba(255,216,77,.2); }
  .rs-found { outline:3px solid #ffd84d !important; outline-offset:3px; box-shadow:0 0 26px rgba(255,216,77,.55) !important;
    transition:outline-color .3s, box-shadow .3s; }`;
  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // the pipeline stores UTC as "YYYY-MM-DD HH:MM:SS"
  const toDate = (s) => new Date(String(s).replace(' ', 'T') + (/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? '' : 'Z'));
  function when(s) {
    const d = toDate(s);
    if (isNaN(d)) return '';
    const mins = Math.round((Date.now() - d) / 60000);
    const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    if (mins < 1) return 'sent again just now';
    if (mins < 60) return `sent again ${mins} min ago · ${time}`;
    const sameDay = d.toDateString() === new Date().toDateString();
    return `sent again ${sameDay ? 'today' : d.toLocaleDateString([], { day: 'numeric', month: 'short' })} · ${time}`;
  }

  function ack() {
    let a = localStorage.getItem(ACK_KEY);
    if (!a) {
      a = new Date(Date.now() - FIRST_LOOK_H * 3600e3).toISOString().slice(0, 19).replace('T', ' ');
      localStorage.setItem(ACK_KEY, a);
    }
    return a;
  }
  const hidden = () => { try { return JSON.parse(localStorage.getItem(HIDDEN_KEY) || '{}'); } catch { return {}; } };

  let pop = null, lastSig = '';

  function render(items) {
    const sig = items.map((r) => r.id + r.resent_at).join('|');
    if (sig === lastSig) return;
    lastSig = sig;
    if (!items.length) { if (pop) { pop.remove(); pop = null; } return; }
    if (!pop) {
      pop = document.createElement('aside');
      pop.className = 'rs-pop';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', 'Reels sent again by DM');
      document.body.appendChild(pop);
    }
    pop.innerHTML = `
      <div class="rs-head"><span aria-hidden="true">🔁</span><b>Sent again by DM</b>
        <span class="rs-badge">${items.length}</span>
        <button class="rs-x" type="button" data-rs="all" title="Dismiss all">×</button></div>
      <div class="rs-desc">${items.length === 1 ? 'This reel was' : 'These reels were'} already analysed, so ${items.length === 1 ? "it wasn't" : "they weren't"} run again.
        Press <b>Show</b> to find ${items.length === 1 ? 'it' : 'one'}.</div>
      <ul class="rs-list">${items.map((r) => `
        <li class="rs-item">
          ${r.thumb ? `<img src="${esc(r.thumb)}" alt="">` : '<span class="rs-ph">🎞️</span>'}
          <span class="rs-meta"><div class="rs-id">${esc(r.id)}</div><div class="rs-when">${esc(when(r.resent_at))}</div></span>
          <button class="rs-show" type="button" data-rs-show="${esc(r.id)}" title="Find this reel on this page">Show</button>
          <button class="rs-one" type="button" data-rs-hide="${esc(r.id)}" data-at="${esc(r.resent_at)}" title="Dismiss this one">×</button>
        </li>`).join('')}</ul>
      <div class="rs-foot"><button class="rs-ok" type="button" data-rs="all">Got it, dismiss all</button></div>`;
  }

  let current = [];
  async function poll() {
    try {
      const res = await fetch('/api/videos', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      const a = ack(), h = hidden();
      current = (data.items || [])
        .filter((r) => r.kind === 'reel' && r.resent_at && r.resent_at > a && h[r.id] !== r.resent_at)
        .sort((x, y) => (y.resent_at > x.resent_at ? 1 : -1));
      render(current);
    } catch { /* the page shows its own connection state */ }
  }

  document.addEventListener('click', (e) => {
    const all = e.target.closest('[data-rs="all"]');
    if (all) {
      const newest = current.reduce((m, r) => (r.resent_at > m ? r.resent_at : m), ack());
      localStorage.setItem(ACK_KEY, newest);
      localStorage.removeItem(HIDDEN_KEY);
      current = [];
      render(current);
      return;
    }
    const one = e.target.closest('[data-rs-hide]');
    if (one) {
      const h = hidden();
      h[one.dataset.rsHide] = one.dataset.at;
      localStorage.setItem(HIDDEN_KEY, JSON.stringify(h));
      current = current.filter((r) => r.id !== one.dataset.rsHide);
      render(current);
      return;
    }
    const show = e.target.closest('[data-rs-show]');
    if (show) {
      const id = show.dataset.rsShow;
      const ev = new CustomEvent('resent:show', { detail: { id, key: `reel:${id}` }, cancelable: true });
      document.dispatchEvent(ev);
      if (!ev.defaultPrevented) location.href = `/?open=${encodeURIComponent('reel:' + id)}`;
    }
  });

  // Shared helper for the pages: scroll to an element and make it glow for a while.
  window.resentHighlight = function (el) {
    if (!el) return false;
    el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    el.classList.add('rs-found');
    setTimeout(() => el.classList.remove('rs-found'), 6000);
    return true;
  };

  poll();
  setInterval(poll, POLL_MS);
})();
