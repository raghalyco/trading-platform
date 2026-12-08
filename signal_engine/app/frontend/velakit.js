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
    };
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(el);
    return kit;
  }
  return { create, toMs, toBars };
})();
