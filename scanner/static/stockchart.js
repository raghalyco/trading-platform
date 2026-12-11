/* StockChart: an embedded daily price chart in the style of swingedge.info's
   stock page, drawn with LuxAlgo Vela through VelaKit.
   Needs: vela.global.min.js, /static/velakit.js, /static/swingedge.css.

   const sc = StockChart.mount(el, { symbol: 'TCS', dataUrl: '/api/stockchart/TCS',
                                     plan: { entry, stop, t1, t2, t3, dir }, height: 380 });
   await sc.ready;           // -> { bars, stats, patterns } once data is drawn
   sc.destroy();

   Features: price + volume, EMA 9/21/50/100/200 (toggle chips, values in the
   readout), RSI 14 pane, 1M/3M/6M/1Y/All ranges, candle/line toggle, hover
   readout, optional trade-plan lines, keyboard shortcuts (press ? on the chart). */
window.StockChart = (() => {
  const EMAS = [
    { len: 9, color: '#0891b2', on: true },
    { len: 21, color: '#f59e0b', on: true },
    { len: 50, color: '#7c3aed', on: true },
    { len: 100, color: '#64748b', on: false },
    { len: 200, color: '#db2777', on: true },
  ];
  // Timeframes (2026-12-11): intraday comes from /api/stockchart/SYM?tf=5m|15m|1h,
  // weekly is resampled from daily on the server. Each has its own range presets.
  const TFS = [
    { id: '5m', label: '5m', vela: '5m', ranges: ['1D', '1W', 'ALL'], def: '1D' },
    { id: '15m', label: '15m', vela: '15m', ranges: ['1D', '1W', '1M', 'ALL'], def: '1W' },
    { id: '1h', label: '1h', vela: '1h', ranges: ['1W', '1M', '3M', 'ALL'], def: '1M' },
    { id: '1d', label: 'D', vela: '1D', ranges: ['1M', '3M', '6M', '1Y', 'ALL'], def: '6M' },
    { id: '1w', label: 'W', vela: '1W', ranges: ['6M', '1Y', '5Y', 'ALL'], def: '1Y' },
  ];
  const tfOf = (id) => TFS.find(t => t.id === id) || TFS[3];
  const THEME = { background: '#ffffff', textColor: '#475569', gridColor: '#eef2f5', borderColor: '#dce3e7',
                  fontFamily: 'Inter, system-ui, Segoe UI, sans-serif' };
  const UP = '#0e9f6e', DOWN = '#e5484d';
  const SHORTCUTS = [
    ['1 – 5', 'Range buttons, left to right'], ['T', 'Next timeframe (5m / 15m / 1h / D / W)'], ['C', 'Candles'], ['L', 'Line'], ['E', 'Show / hide EMAs'],
    ['R', 'Show / hide RSI'], ['P', 'Show / hide plan lines'], ['?', 'This help'],
  ];

  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const fmt = (v, d = 2) => v == null || !Number.isFinite(+v) ? '—' : (+v).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
  const fmtVol = (v) => {
    if (v == null) return '—';
    if (v >= 1e7) return (v / 1e7).toFixed(2) + ' Cr';
    if (v >= 1e5) return (v / 1e5).toFixed(2) + ' L';
    if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
    return String(Math.round(v));
  };
  const fmtDate = (ms) => new Date(ms).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });

  function ema(bars, len) {
    const k = 2 / (len + 1); let prev = null; const out = [];
    bars.forEach((b, i) => {
      prev = prev == null ? b.close : b.close * k + prev * (1 - k);
      out.push(i >= len - 1 ? prev : null);
    });
    return out;
  }
  function rsi(bars, len = 14) {
    const out = new Array(bars.length).fill(null);
    let gain = 0, loss = 0;
    for (let i = 1; i < bars.length; i++) {
      const ch = bars[i].close - bars[i - 1].close;
      const g = Math.max(ch, 0), l = Math.max(-ch, 0);
      if (i <= len) { gain += g; loss += l; if (i === len) { gain /= len; loss /= len; out[i] = loss === 0 ? 100 : 100 - 100 / (1 + gain / loss); } }
      else { gain = (gain * (len - 1) + g) / len; loss = (loss * (len - 1) + l) / len; out[i] = loss === 0 ? 100 : 100 - 100 / (1 + gain / loss); }
    }
    return out;
  }

  /** Daily stats + simple pattern detection used by the Overview / Patterns tabs. */
  function analyse(bars, emaVals, rsiVals) {
    const n = bars.length; if (!n) return { stats: {}, patterns: [] };
    const last = bars[n - 1], prev = bars[n - 2];
    const yr = bars.slice(-252);
    const hi52 = Math.max(...yr.map(b => b.high)), lo52 = Math.min(...yr.map(b => b.low));
    const vol20 = bars.slice(-21, -1).reduce((s, b) => s + (b.volume || 0), 0) / Math.max(1, Math.min(20, n - 1));
    const e = (len) => emaVals[len]?.[n - 1];
    const stats = {
      close: last.close, time: last.time,
      change: prev ? last.close - prev.close : null,
      changePct: prev ? (last.close / prev.close - 1) * 100 : null,
      hi52, lo52, fromHighPct: (last.close / hi52 - 1) * 100, fromLowPct: (last.close / lo52 - 1) * 100,
      vol: last.volume, vol20, volRatio: vol20 ? (last.volume || 0) / vol20 : null,
      rsi: rsiVals[n - 1], ema9: e(9), ema21: e(21), ema50: e(50), ema100: e(100), ema200: e(200),
      ret1m: n > 21 ? (last.close / bars[n - 22].close - 1) * 100 : null,
      ret3m: n > 63 ? (last.close / bars[n - 64].close - 1) * 100 : null,
      ret1y: n > 251 ? (last.close / bars[n - 252].close - 1) * 100 : null,
    };
    const P = [];
    const add = (tone, name, detail, time) => P.push({ tone, name, detail, time });
    if (stats.ema50 && stats.ema200) {
      if (last.close > stats.ema50 && stats.ema50 > stats.ema200 && (stats.ema100 == null || stats.ema50 > stats.ema100))
        add('bull', 'Stage 2 uptrend', 'Close above EMA 50, EMA 50 above EMA 100/200', last.time);
      else if (last.close < stats.ema50 && stats.ema50 < stats.ema200)
        add('bear', 'Downtrend', 'Close below EMA 50, EMA 50 below EMA 200', last.time);
    }
    const prior = bars.slice(-253, -1);
    if (prior.length > 50) {
      const priorHi = Math.max(...prior.map(b => b.high));
      if (last.close > priorHi) add('bull', '52-week high breakout', `Closed above the prior 52-week high ${fmt(priorHi)}`, last.time);
      else if (stats.fromHighPct > -5) add('bull', 'Near 52-week high', `${fmt(stats.fromHighPct, 1)}% from ${fmt(hi52)}`, last.time);
    }
    // last 50/200 and 9/21 crossovers within ~60 sessions
    const cross = (a, b, label, look) => {
      const A = emaVals[a], B = emaVals[b]; if (!A || !B) return;
      for (let i = n - 1; i > Math.max(1, n - look); i--) {
        if (A[i] == null || B[i] == null || A[i - 1] == null || B[i - 1] == null) continue;
        if (A[i - 1] <= B[i - 1] && A[i] > B[i]) { add('bull', label[0], `EMA ${a} crossed above EMA ${b}`, bars[i].time); return; }
        if (A[i - 1] >= B[i - 1] && A[i] < B[i]) { add('bear', label[1], `EMA ${a} crossed below EMA ${b}`, bars[i].time); return; }
      }
    };
    cross(50, 200, ['Golden cross', 'Death cross'], 60);
    cross(9, 21, ['EMA 9/21 bullish cross', 'EMA 9/21 bearish cross'], 15);
    if (prev && last.high <= prev.high && last.low >= prev.low) add('neutral', 'Inside bar', 'Today’s range is inside yesterday’s', last.time);
    if (n > 7) {
      const rng = bars.slice(-7).map(b => b.high - b.low);
      if (rng[6] === Math.min(...rng)) add('neutral', 'NR7', 'Narrowest range of the last 7 sessions', last.time);
    }
    if (stats.volRatio && stats.volRatio >= 2) add(stats.changePct >= 0 ? 'bull' : 'bear', 'Volume surge', `${fmt(stats.volRatio, 1)}× the 20-day average`, last.time);
    if (stats.rsi != null && stats.rsi >= 70) add('neutral', 'RSI overbought', `RSI ${fmt(stats.rsi, 1)}`, last.time);
    if (stats.rsi != null && stats.rsi <= 30) add('neutral', 'RSI oversold', `RSI ${fmt(stats.rsi, 1)}`, last.time);
    // base: last 20 sessions inside a 10% box
    const b20 = bars.slice(-20);
    if (b20.length === 20) {
      const h = Math.max(...b20.map(b => b.high)), l = Math.min(...b20.map(b => b.low));
      if ((h - l) / l < 0.10) add('neutral', 'Tight base', `20 sessions inside ${fmt((h - l) / l * 100, 1)}% (${fmt(l)} – ${fmt(h)})`, last.time);
    }
    return { stats, patterns: P };
  }

  function mount(el, opts = {}) {
    const symbol = String(opts.symbol || '').toUpperCase();
    const height = opts.height || 380;
    const state = { tf: tfOf(opts.tf || '1d').id, range: opts.range || '6M', style: 'candles', emas: EMAS.map(e => ({ ...e })), rsiOn: opts.rsi !== false, planOn: true };
    el.classList.add('sc');
    el.tabIndex = 0;
    el.innerHTML = `
      <div class="sc-toolbar">
        <div class="se-seg boxed sc-tfs" title="Timeframe (T)">${TFS.map(t => `<button data-tf="${t.id}">${t.label}</button>`).join('')}</div>
        <div class="se-seg sc-ranges"></div>
        <div class="se-seg boxed sc-style"><button data-s="candles" title="Candles (C)">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M7 3v4M7 17v4M17 3v6M17 19v2"/><rect x="4" y="7" width="6" height="10" rx="1"/><rect x="14" y="9" width="6" height="10" rx="1"/></svg>Candle</button><button data-s="line" title="Line (L)">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m3 17 6-6 4 4 8-8"/></svg>Line</button></div>
        <div class="sc-chips">${state.emas.map((e, i) => `<button class="sc-chip" data-ema="${i}" style="--c:${e.color}" title="EMA ${e.len}"><i></i>EMA ${e.len}</button>`).join('')}
          <button class="sc-chip" data-rsi="1" style="--c:#7e57c2" title="RSI 14 (R)"><i></i>RSI</button>
          ${opts.plan ? '<button class="sc-chip" data-plan="1" style="--c:#087f5b" title="Trade plan lines (P)"><i></i>Plan</button>' : ''}</div>
        <button class="sc-help-btn" title="Keyboard shortcuts (?)">?</button>
      </div>
      <div class="sc-readout">Select a candle for values</div>
      <div class="sc-canvas" style="height:${height}px"><div class="sc-loading">Loading ${esc(symbol)} chart…</div></div>
      <div class="sc-help" hidden><b>Keyboard shortcuts</b> (click the chart first)
        <table>${SHORTCUTS.map(([k, d]) => `<tr><td><kbd>${k}</kbd></td><td>${d}</td></tr>`).join('')}</table></div>`;
    const $ = (s) => el.querySelector(s);
    const canvas = $('.sc-canvas'), readout = $('.sc-readout');
    let kit = null, chart = null, bars = [], emaVals = {}, rsiVals = [], rsiHandle = null, unsub = null, destroyed = false;
    const emaDrawings = {}; const planDrawings = [];

    function paintControls() {
      const tfo = tfOf(state.tf);
      const rg = $('.sc-ranges');
      if (rg.dataset.tf !== state.tf) {
        rg.dataset.tf = state.tf;
        rg.innerHTML = tfo.ranges.map(r => `<button data-r="${r}">${r === 'ALL' ? 'All' : r}</button>`).join('');
      }
      el.querySelectorAll('.sc-tfs button').forEach(b => b.classList.toggle('active', b.dataset.tf === state.tf));
      el.querySelectorAll('.sc-ranges button').forEach(b => b.classList.toggle('active', b.dataset.r === state.range));
      el.querySelectorAll('.sc-style button').forEach(b => b.classList.toggle('active', b.dataset.s === state.style));
      el.querySelectorAll('[data-ema]').forEach(b => b.classList.toggle('on', state.emas[+b.dataset.ema].on));
      const r = $('[data-rsi]'); if (r) r.classList.toggle('on', state.rsiOn);
      const p = $('[data-plan]'); if (p) p.classList.toggle('on', state.planOn);
    }
    function setRange(r) { state.range = r; paintControls(); if (chart) chart.setVisibleRangePreset(r); }
    function setTf(id) {
      if (id === state.tf || destroyed) return;
      state.tf = id; state.range = tfOf(id).def; paintControls();
      draw(true).catch(showError);
    }
    function setStyle(s) { state.style = s; paintControls(); if (chart) chart.renderer.set('priceStyle', s); }
    function showDrawing(d, on) { if (d && chart) { try { chart.drawings.show(d.id ?? d, on); } catch (e) { /* older Vela */ } } }
    function toggleEma(i, on) {
      const e = state.emas[i]; e.on = on ?? !e.on; paintControls();
      if (!chart) return;
      if (e.on && !emaDrawings[e.len]) drawEma(e);
      else showDrawing(emaDrawings[e.len], e.on);
    }
    function toggleAllEmas() { const anyOn = state.emas.some(e => e.on); state.emas.forEach((e, i) => toggleEma(i, !anyOn)); }
    function toggleRsi() {
      state.rsiOn = !state.rsiOn; paintControls();
      if (!chart) return;
      // remove/re-add (hiding would leave an empty RSI pane behind)
      if (state.rsiOn && !rsiHandle) rsiHandle = chart.addNativeIndicator('rsi');
      else if (!state.rsiOn && rsiHandle) { rsiHandle.remove(); rsiHandle = null; }
    }
    function togglePlan() { state.planOn = !state.planOn; paintControls(); planDrawings.forEach(d => showDrawing(d, state.planOn)); }
    function drawEma(e) {
      const pts = bars.map((b, i) => ({ time: b.time, value: emaVals[e.len][i] })).filter(p => p.value != null);
      emaDrawings[e.len] = kit.line(pts, { color: e.color, lineWidth: e.len >= 100 ? 2 : 1.5 });
    }
    function setReadout(bar) {
      if (!bar) { readout.innerHTML = 'Select a candle for values'; return; }
      const i = bars.findIndex(b => b.time === bar.time);
      const prev = i > 0 ? bars[i - 1] : null;
      const chg = prev ? (bar.close / prev.close - 1) * 100 : null;
      const cls = chg == null ? '' : (chg >= 0 ? 'pos' : 'neg');
      const emaTxt = state.emas.filter(e => e.on).map(e => {
        const v = emaVals[e.len]?.[i]; return v == null ? '' : `<span class="sc-ro-ema" style="--c:${e.color}">EMA${e.len} ${fmt(v)}</span>`;
      }).join('');
      const r = rsiVals[i];
      const when = ['5m', '15m', '1h'].includes(state.tf)
        ? new Date(bar.time).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' })
        : (state.tf === '1w' ? 'Week of ' : '') + fmtDate(bar.time);
      readout.innerHTML = `<b>${when}</b>
        <span>O ${fmt(bar.open)}</span><span>H ${fmt(bar.high)}</span><span>L ${fmt(bar.low)}</span><span>C <b>${fmt(bar.close)}</b></span>
        ${chg != null ? `<span class="${cls}">${chg >= 0 ? '+' : ''}${fmt(chg)}%</span>` : ''}
        <span>Vol ${fmtVol(bar.volume)}</span>${emaTxt}${state.rsiOn && r != null ? `<span class="sc-ro-ema" style="--c:#7e57c2">RSI ${fmt(r, 1)}</span>` : ''}`;
    }

    el.addEventListener('click', (ev) => {
      const t = ev.target.closest('button'); if (!t || !el.contains(t)) return;
      if (t.dataset.tf) setTf(t.dataset.tf);
      else if (t.dataset.r) setRange(t.dataset.r);
      else if (t.dataset.s) setStyle(t.dataset.s);
      else if (t.dataset.ema) toggleEma(+t.dataset.ema);
      else if (t.dataset.rsi) toggleRsi();
      else if (t.dataset.plan) togglePlan();
      else if (t.classList.contains('sc-help-btn')) $('.sc-help').hidden = !$('.sc-help').hidden;
    });
    // Shortcuts work while focus is inside the chart block, or globally when opts.globalKeys()
    // says so (e.g. the stock drawer is open) and the user is not typing in a field.
    function onKey(ev) {
      if (destroyed || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const tag = (ev.target.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || ev.target.isContentEditable) return;
      const inside = el.contains(document.activeElement);
      if (!inside && !(opts.globalKeys && opts.globalKeys())) return;
      if (!el.offsetParent) return;
      const k = ev.key;
      const rs = tfOf(state.tf).ranges;
      if (k >= '1' && k <= '5') { if (rs[+k - 1]) setRange(rs[+k - 1]); }
      else if (k === 't' || k === 'T') setTf(TFS[(TFS.findIndex(t => t.id === state.tf) + 1) % TFS.length].id);
      else if (k === 'c' || k === 'C') setStyle('candles');
      else if (k === 'l' || k === 'L') setStyle('line');
      else if (k === 'e' || k === 'E') toggleAllEmas();
      else if (k === 'r' || k === 'R') toggleRsi();
      else if ((k === 'p' || k === 'P') && opts.plan) togglePlan();
      else if (k === '?') $('.sc-help').hidden = !$('.sc-help').hidden;
      else return;
      ev.preventDefault();
    }
    document.addEventListener('keydown', onKey);
    paintControls();

    const baseUrl = opts.dataUrl || ('/api/stockchart/' + encodeURIComponent(symbol));
    const urlFor = (tf) => tf === '1d' ? baseUrl : baseUrl + (baseUrl.includes('?') ? '&' : '?') + 'tf=' + tf;
    function teardown() {
      try { unsub && unsub(); } catch (e) {}
      try { kit && kit.destroy ? kit.destroy() : chart && chart.destroy(); } catch (e) {}
      unsub = null; kit = null; chart = null; rsiHandle = null;
      Object.keys(emaDrawings).forEach(k => delete emaDrawings[k]);
      planDrawings.length = 0;
    }
    let drawSeq = 0;
    // (Re)draws the chart for state.tf. Daily stats/patterns (onReady) are
    // reported for the first draw only.
    async function draw(isSwitch) {
      const seq = ++drawSeq, tf = state.tf;
      if (isSwitch) { teardown(); canvas.innerHTML = `<div class="sc-loading">Loading ${esc(symbol)} ${tfOf(tf).label} chart…</div>`; }
      const res = await fetch(urlFor(tf));
      const d = await res.json().catch(() => ({ error: 'Server returned non-JSON (HTTP ' + res.status + ')' }));
      if (destroyed || seq !== drawSeq) return null;
      if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
      canvas.innerHTML = '';
      kit = await VelaKit.create(canvas, { candles: d.candles, timeframe: tfOf(tf).vela, theme: THEME, upColor: UP, downColor: DOWN,
                                           timezone: d.timezone });
      if (destroyed || seq !== drawSeq) { kit.destroy && kit.destroy(); return null; }
      chart = kit.chart; bars = kit.bars; emaVals = {};
      // EMA / plan lines are drawings: make them non-interactive so hovering never selects them
      try { chart.renderer.set('drawingsInteractive', false); } catch (e) {}
      state.emas.forEach(e => { emaVals[e.len] = ema(bars, e.len); });
      rsiVals = rsi(bars, 14);
      state.emas.forEach(e => { if (e.on) drawEma(e); });
      if (state.rsiOn) rsiHandle = chart.addNativeIndicator('rsi');
      const p = opts.plan;
      if (p && p.entry != null) {
        const L = (v, c, t, dashed = true) => { const dr = kit.priceLine(v, { color: c, dashed, title: t }); if (dr) planDrawings.push(dr); };
        L(p.entry, '#2563eb', 'Entry ' + fmt(p.entry), false);
        if (p.stop != null) L(p.stop, '#dc2626', 'Stop ' + fmt(p.stop));
        [['t1', '1R'], ['t2', '2R'], ['t3', '3R']].forEach(([k, t]) => { if (p[k] != null) L(p[k], '#059669', t + ' ' + fmt(p[k])); });
        if (!state.planOn) planDrawings.forEach(dr => showDrawing(dr, false));
      }
      if (opts.overlay) { try { opts.overlay(kit, tf); } catch (e) {} }
      if (state.style !== 'candles') chart.renderer.set('priceStyle', state.style);
      chart.setVisibleRangePreset(state.range);
      unsub = chart.renderer.onCrosshairMove((ev) => setReadout(ev && ev.ohlc && ev.ohlc.time != null ? ev.ohlc : bars[bars.length - 1]));
      setReadout(bars[bars.length - 1]);
      if (isSwitch) return null;
      const out = { bars, source: d.source, ...analyse(bars, emaVals, rsiVals) };
      if (opts.onReady) opts.onReady(out);
      return out;
    }
    function showError(e) {
      if (!destroyed) canvas.innerHTML = `<div class="sc-loading">Chart unavailable: ${esc(e.message || e)}</div>`;
      if (opts.onError) opts.onError(e);
      return null;
    }
    if (!tfOf(state.tf).ranges.includes(state.range)) state.range = tfOf(state.tf).def;
    paintControls();
    const ready = draw(false).catch(showError);

    return {
      ready, setRange, setStyle, setTf, toggleRsi,
      get chart() { return chart; },
      destroy() {
        destroyed = true;
        document.removeEventListener('keydown', onKey);
        teardown();
        el.innerHTML = '';
      },
    };
  }

  return { mount, analyse, fmt, fmtVol, fmtDate, esc };
})();
