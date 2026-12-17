/* Styled hover tooltips for icons and buttons (analyzer page and mood board).
 *
 * Any element with a data-tip (or a title) shows a small bubble above it after a short pause,
 * on mouse hover and on keyboard focus. Titles are moved into data-tip so the browser's own
 * plain tooltip does not show as well. Content is set with textContent, never as HTML.
 */
(function () {
  const css = `
  .ls-tip { position:fixed; z-index:9999; max-width:260px; padding:8px 11px; border-radius:12px;
    background:#14062a; color:#fff6fb; border:1.5px solid rgba(255,216,77,.55);
    box-shadow:0 10px 26px -8px rgba(0,0,0,.65), 0 0 0 3px rgba(255,216,77,.08);
    font:600 12.5px/1.4 'Outfit','Inter',system-ui,sans-serif; letter-spacing:.1px;
    pointer-events:none; opacity:0; transform:translateY(4px); transition:opacity .12s ease, transform .12s ease; }
  .ls-tip.on { opacity:1; transform:none; }
  .ls-tip::after { content:""; position:absolute; left:var(--ax,50%); width:9px; height:9px; background:#14062a;
    border:1.5px solid rgba(255,216,77,.55); transform:translateX(-50%) rotate(45deg); }
  .ls-tip.up::after { bottom:-6px; border-top:none; border-left:none; }
  .ls-tip.down::after { top:-6px; border-bottom:none; border-right:none; }
  body.ls-tip-on #tip { display:none !important; }`;
  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  const bubble = document.createElement('div');
  bubble.className = 'ls-tip';
  bubble.setAttribute('role', 'tooltip');
  bubble.id = 'lsTip';
  let current = null, timer = null;

  function host(el) {
    if (!el || !el.closest) return null;
    const h = el.closest('[data-tip], [title]');
    if (!h || h === document.body || h.tagName === 'HTML' || h.tagName === 'IFRAME') return null;
    if (h.hasAttribute('title')) {           // take over the native tooltip
      const t = h.getAttribute('title');
      if (t && !h.dataset.tip) h.dataset.tip = t;
      if (!h.getAttribute('aria-label') && t && !(h.textContent || '').trim()) h.setAttribute('aria-label', t);
      h.removeAttribute('title');
    }
    return h.dataset.tip ? h : null;
  }

  function place(el) {
    const r = el.getBoundingClientRect();
    const bw = bubble.offsetWidth, bh = bubble.offsetHeight;
    let left = r.left + r.width / 2 - bw / 2;
    left = Math.max(8, Math.min(left, innerWidth - bw - 8));
    let top = r.top - bh - 10, dir = 'up';
    if (top < 8) { top = r.bottom + 10; dir = 'down'; }
    bubble.className = `ls-tip ${dir}`;
    bubble.style.left = `${left}px`;
    bubble.style.top = `${top}px`;
    bubble.style.setProperty('--ax', `${Math.max(12, Math.min(bw - 12, r.left + r.width / 2 - left))}px`);
    requestAnimationFrame(() => bubble.classList.add('on'));
  }

  function show(el) {
    clearTimeout(timer);
    current = el;
    timer = setTimeout(() => {
      if (current !== el || !el.isConnected) return;
      if (!bubble.isConnected) document.body.appendChild(bubble);
      bubble.textContent = el.dataset.tip;
      el.setAttribute('aria-describedby', 'lsTip');
      document.body.classList.add('ls-tip-on');
      place(el);
    }, 220);
  }

  function hide() {
    clearTimeout(timer);
    if (current) current.removeAttribute('aria-describedby');
    current = null;
    bubble.classList.remove('on');
    bubble.style.top = '-9999px';
    document.body.classList.remove('ls-tip-on');
  }

  document.addEventListener('mouseover', (e) => {
    const h = host(e.target);
    if (h === current) return;
    if (h) show(h); else if (current) hide();
  });
  document.addEventListener('focusin', (e) => { const h = host(e.target); if (h) show(h); });
  document.addEventListener('focusout', hide);
  document.addEventListener('mousedown', hide);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); });
  addEventListener('scroll', hide, true);
  addEventListener('blur', hide);
})();
