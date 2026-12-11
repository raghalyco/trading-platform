/* VelaKit: thin helpers over LuxAlgo Vela (window.Vela from vela.global.min.js). */
window.VelaKit = (() => {
  const toMs = (t) => {
    if (t == null || t === '') return null;
    if (typeof t === 'number') return t < 1e12 ? t * 1000 : t;           // unix seconds or ms
    if (typeof t === 'object' && 'year' in t) return Date.UTC(t.year, t.month - 1, t.day);
    const s = String(t);
    const ms = Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(s) ? s + 'T00:00:00Z' : s);
    return Number.isNaN(ms) ? null : ms;
  };
  const styleOf = (o = {}) => ({
    lineColor: o.color || '#787b86',
    lineWidth: o.lineWidth || o.width || 1,
    lineStyle: o.dashed ? 'dashed' : (o.dotted ? 'dotted' : 'solid'),
  });
  const textOf = (value, color) => value ? { value: String(value), color, size: 'small', hAlign: 'right', vAlign: 'top' } : undefined;

  function toBars(candles, volume) {
    const vol = new Map((volume || []).map(v => [toMs(v.time), Number(v.value)]));
    const byTime = new Map();
    for (const c of candles || []) {
      const time = toMs(c.time);
      if (time == null) continue;
      const bar = { time, open: +c.open, high: +c.high, low: +c.low, close: +c.close };
      const v = c.volume ?? vol.get(time);
      if (v != null && !Number.isNaN(+v)) bar.volume = +v;
      byTime.set(time, bar);
    }
    return [...byTime.values()].sort((a, b) => a.time - b.time);
  }

  async function create(el, opts = {}) {
    if (typeof Vela === 'undefined') throw new Error('Vela chart library failed to load (CDN). Check network and refresh.');
    const bars = toBars(opts.candles, opts.volume);
    const t = opts.theme || {};
    const chart = new Vela.Vela(el, {
      data: bars,
      timeframe: opts.timeframe || '1D',
      theme: {
        background: t.background || '#131722', textColor: t.textColor || '#d1d4dc',
        gridColor: t.gridColor || '#1e222d', borderColor: t.borderColor || '#2a2e39',
        upColor: opts.upColor || '#26a69a', downColor: opts.downColor || '#ef5350',
        fontFamily: t.fontFamily || 'Inter, -apple-system, Segoe UI, sans-serif',
      },
      upColor: opts.upColor || '#26a69a',
      downColor: opts.downColor || '#ef5350',
      drawings: { toolbar: false },
    });
    if (opts.timezone) chart.renderer.set('timezone', opts.timezone);
    await chart.ready();
    const kit = {
      chart, bars,
      /** A data line ({time, value}[]) drawn as a locked polyline on the price pane. */
      line(points, o = {}) {
        const anchors = (points || []).map(p => ({ time: toMs(p.time), price: +p.value }))
          .filter(p => p.time != null && Number.isFinite(p.price)).sort((a, b) => a.time - b.time);
        if (anchors.length < 2) return null;
        if (anchors.length === 2) {
          return chart.drawings.add('trendline', { paneId: 'price', anchors, style: styleOf(o), text: textOf(o.title, o.color), locked: true });
        }
        return chart.drawings.add('polyline', { paneId: 'price', anchors, style: styleOf(o), locked: true });
      },
      /** A full-width horizontal price line with an optional label. */
      priceLine(price, o = {}) {
        if (price == null || !Number.isFinite(+price) || !bars.length) return null;
        return chart.drawings.add('hline', {
          paneId: 'price', anchors: [{ time: bars[bars.length - 1].time, price: +price }],
          style: styleOf(o), text: textOf(o.title, o.color), locked: true,
        });
      },
      /** A filled rectangle from (from, top) to (to, bottom), with an optional
          label just above its top-left corner (Darvas boxes, bases...). */
      box(from, to, top, bottom, o = {}) {
        const t1 = toMs(from), t2 = toMs(to);
        if (t1 == null || t2 == null || !Number.isFinite(+top) || !Number.isFinite(+bottom)) return null;
        const color = o.color || '#e5484d';
        const shape = chart.drawings.add('box', {
          paneId: 'price', anchors: [{ time: t1, price: +top }, { time: t2, price: +bottom }],
          style: { lineColor: color, lineWidth: o.lineWidth || 1.5, lineStyle: 'solid', fillColor: o.fillColor || 'rgba(14,159,110,0.06)' },
          locked: true,
        });
        if (o.label) {
          const pad = Math.max(Math.abs(+top - +bottom) * 0.45, Math.abs(+top) * 0.006);
          chart.drawings.add('text', {
            paneId: 'price', anchors: [{ time: t1, price: +top + pad }],
            style: styleOf({ color }),
            text: { value: String(o.label), color, size: 'small', hAlign: 'left', vAlign: 'bottom' },
            locked: true,
          });
        }
        return shape;
      },
      /** Lightweight-Charts-style markers: {time, position, color, shape, text}. */
      markers(list) {
        const byTime = new Map(bars.map(b => [b.time, b]));
        const lo = Math.min(...bars.map(b => b.low)), hi = Math.max(...bars.map(b => b.high));
        const pad = (hi - lo) * 0.015;
        for (const m of list || []) {
          const time = toMs(m.time);
          const bar = byTime.get(time) || bars.reduce((best, b) => Math.abs(b.time - time) < Math.abs(best.time - time) ? b : best, bars[0]);
          if (!bar) continue;
          const above = m.position === 'aboveBar' || (m.position !== 'belowBar' && m.shape === 'arrowDown');
          const up = m.shape ? m.shape !== 'arrowDown' : !above;
          const price = above ? bar.high + pad : bar.low - pad;
          const textPrice = above ? price + pad * 2.5 : price - pad * 2.5;
          chart.drawings.add(up ? 'arrowmarkup' : 'arrowmarkdown', {
            paneId: 'price', anchors: [{ time: bar.time, price }],
            style: styleOf({ color: m.color }), locked: true,
          });
          if (m.text) chart.drawings.add('text', {
            paneId: 'price', anchors: [{ time: bar.time, price: textPrice }],
            style: styleOf({ color: m.color }),
            text: { value: String(m.text), color: m.color, size: 'small', hAlign: 'center', vAlign: above ? 'bottom' : 'top' },
            locked: true,
          });
        }
      },
      fit() { chart.setVisibleRangePreset('ALL'); },
      /** Show only from..to (dates or ms) on the time axis. */
      range(from, to) {
        const a = toMs(from), b = toMs(to);
        if (a == null || b == null) return;
        try { chart.setVisibleRange({ from: a, to: b }); } catch (e) { chart.setVisibleRangePreset('ALL'); }
      },
    };
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(el);
    /** Stop watching the container and tear the chart down. */
    kit.destroy = () => { ro.disconnect(); chart.destroy(); };
    return kit;
  }
  // ---- Timeframes (2026-12-11): one button bar for every chart page ----
  const TIMEFRAMES = [
    { id: '1m', label: '1m', vela: '1', ms: 60e3, preset: '1D' },
    { id: '5m', label: '5m', vela: '5m', ms: 300e3, preset: '1D' },
    { id: '15m', label: '15m', vela: '15m', ms: 900e3, preset: '1W' },
    { id: '1h', label: '1h', vela: '1h', ms: 3600e3, preset: '1M' },
    { id: '1d', label: 'D', vela: '1D', ms: 864e5, preset: '6M' },
    { id: '1w', label: 'W', vela: '1W', ms: 6048e5, preset: '1Y' },
  ];
  const tf = (id) => TIMEFRAMES.find(t => t.id === id) || TIMEFRAMES[4];
  /** Segmented 5m/15m/1h/D/W buttons. ids picks which; onPick(id) on click. */
  function tfBar(el, active, onPick, ids = ['5m', '15m', '1h', '1d', '1w']) {
    if (!el) return () => {};
    el.classList.add('vk-tfbar');
    if (!document.getElementById('vk-tfbar-css')) {
      const st = document.createElement('style'); st.id = 'vk-tfbar-css';
      st.textContent = '.vk-tfbar{display:inline-flex;border:1px solid #dce3e7;border-radius:8px;overflow:hidden;background:#fff;vertical-align:middle}'
        + '.vk-tfbar button{border:0;background:transparent;padding:5px 11px;font:600 12.5px Inter,system-ui,sans-serif;color:#475569;cursor:pointer}'
        + '.vk-tfbar button.active{background:#e4f3eb;color:#066649}';
      document.head.appendChild(st);
    }
    el.innerHTML = ids.map(id => `<button type="button" data-tf="${id}">${tf(id).label}</button>`).join('');
    const paint = (a) => el.querySelectorAll('button').forEach(b => b.classList.toggle('active', b.dataset.tf === a));
    el.addEventListener('click', (ev) => { const b = ev.target.closest('button[data-tf]'); if (b) { paint(b.dataset.tf); onPick(b.dataset.tf); } });
    paint(active);
    return paint;
  }
  /** Client-side resample of {time(ms), open, high, low, close, volume} bars,
      bucketed in India time (sessions start 9:15). */
  function resample(bars, id) {
    const t = tf(id); if (!bars || !bars.length) return [];
    const IST = 19800e3;   // +05:30
    const key = (ms) => {
      const l = ms + IST;
      if (id === '1d') return Math.floor(l / 864e5) * 864e5 - IST;
      if (id === '1w') { const day = Math.floor(l / 864e5); const mon = day - ((day + 3) % 7); return mon * 864e5 - IST; }
      const off = 15 * 60e3;   // 9:15 alignment
      return Math.floor((l - off) / t.ms) * t.ms + off - IST;
    };
    const out = new Map();
    for (const b of bars) {
      const ms = toMs(b.time); if (ms == null) continue;
      const k = key(ms), o = out.get(k);
      if (!o) out.set(k, { time: k, open: +b.open, high: +b.high, low: +b.low, close: +b.close, volume: +(b.volume || 0) });
      else { o.high = Math.max(o.high, +b.high); o.low = Math.min(o.low, +b.low); o.close = +b.close; o.volume += +(b.volume || 0); }
    }
    return [...out.values()].sort((a, b) => a.time - b.time);
  }
  /** Candles for a scanner symbol at a timeframe (from the scanner app's /api/stockchart). */
  async function loadCandles(symbol, id) {
    const res = await fetch('/api/stockchart/' + encodeURIComponent(symbol) + (id && id !== '1d' ? '?tf=' + id : ''));
    const d = await res.json().catch(() => ({ error: 'HTTP ' + res.status }));
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    return d;
  }
  /** EMA over [{time, close}] -> [{time, value}]. */
  function emaLine(bars, len) {
    const k = 2 / (len + 1); let prev = null; const out = [];
    bars.forEach((b, i) => { prev = prev == null ? +b.close : +b.close * k + prev * (1 - k); if (i >= len - 1) out.push({ time: b.time, value: prev }); });
    return out;
  }
  return { create, toMs, toBars, TIMEFRAMES, tf, tfBar, resample, loadCandles, emaLine };
})();
