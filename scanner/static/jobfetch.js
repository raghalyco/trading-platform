/* Background scan jobs (scanner app, 2026-12-10).
   Slow /api scans answer HTTP 202 with an X-Scan-Job id instead of making the
   browser wait (the Cloudflare tunnel cuts requests at 100 s -> HTTP 524).
   This wraps window.fetch so every existing call keeps working: on a 202 it
   polls /api/job/<id> until the scan is done and then resolves with the
   scan's own response, exactly as if the first request had waited.
   Progress is broadcast as a "scanjob" event: {id, url, elapsed, done}. */
(function () {
  if (window.__jobFetch) return;
  window.__jobFetch = true;
  const rawFetch = window.fetch.bind(window);
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const MAX_MS = 20 * 60 * 1000;
  const active = new Map();   // id -> elapsed seconds
  function paintPill() {
    let el = document.getElementById('scanJobPill');
    if (!active.size) { if (el) el.remove(); return; }
    if (!el) {
      if (!document.body) return;
      el = document.createElement('div');
      el.id = 'scanJobPill';
      el.setAttribute('role', 'status');
      el.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:200;background:#0b1f33;color:#fff;font:600 12.5px Inter,system-ui,sans-serif;'
        + 'padding:8px 14px;border-radius:999px;box-shadow:0 6px 20px rgba(0,0,0,.18);pointer-events:none';
      document.body.appendChild(el);
    }
    const secs = Math.max(...active.values());
    el.textContent = `⏳ ${active.size > 1 ? active.size + ' scans' : 'Scan'} running in the background · ${secs}s`;
  }
  const emit = (detail) => {
    if (detail.done) active.delete(detail.id); else active.set(detail.id, detail.elapsed || 0);
    paintPill();
    try { window.dispatchEvent(new CustomEvent('scanjob', { detail })); } catch (e) {}
  };

  window.fetch = async function (input, init) {
    const res = await rawFetch(input, init);
    const id = res.status === 202 && res.headers.get('X-Scan-Job');
    if (!id) return res;
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const t0 = Date.now();
    let fails = 0;
    emit({ id, url, elapsed: 0, done: false });
    while (Date.now() - t0 < MAX_MS) {
      let r;
      try {
        r = await rawFetch('/api/job/' + id, { cache: 'no-store' });   // server long-polls ~25 s
        fails = 0;
      } catch (e) {
        if (++fails >= 6) throw e;
        await sleep(3000);
        continue;
      }
      if (r.status === 202 && r.headers.get('X-Scan-Job')) {
        emit({ id, url, elapsed: Math.round((Date.now() - t0) / 1000), done: false });
        await sleep(500);
        continue;
      }
      if (!r.ok && r.status !== 404 && !(r.headers.get('Content-Type') || '').includes('json')) {
        // Tunnel hiccup on a poll (502/524...): keep waiting for the job.
        if (++fails >= 6) return r;
        await sleep(3000);
        continue;
      }
      emit({ id, url, elapsed: Math.round((Date.now() - t0) / 1000), done: true });
      return r;
    }
    emit({ id, url, done: true });
    return new Response(JSON.stringify({ error: 'The scan is taking more than 20 minutes. Check the app window on the PC for errors.' }),
      { status: 504, headers: { 'Content-Type': 'application/json' } });
  };
})();
