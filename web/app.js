const $ = (s, r = document) => r.querySelector(s);
const el = (t, c, h) => { const n = document.createElement(t); if (c) n.className = c; if (h !== undefined) n.innerHTML = h; return n; };

const LOOKBACK = 4;
const state = { profile: "swing", tab: "signals", profiles: [], scan: null, bt: null,
                costs: null, validation: {}, market: "crypto", screener: null };

const fmt = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v)) ? "–"
  : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const sign = (v, d = 3) => (v > 0 ? "+" : "") + fmt(v, d);
const cls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";

async function api(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error((await r.text()).slice(0, 160));
  return r.json();
}

function busy(on) {
  const d = $("#dot");
  d.className = "dot" + (on ? " busy" : "");
  $("#statusText").textContent = on ? "working…" : (state.scan ? state.scan.generated_at : "idle");
}

// ------------------------------------------------------------------ profiles
async function loadProfiles() {
  const d = await api("/api/profiles");
  state.profiles = d.profiles;
  const box = $("#profiles");
  box.innerHTML = "";
  d.profiles.forEach(p => {
    const b = el("button", p.name === state.profile ? "on" : "",
      `${label(p.name)}<small>${p.entry_tf}</small>`);
    b.onclick = () => { state.profile = p.name; state.bt = null; state.costs = null; refreshAll(); };
    box.appendChild(b);
  });
}

function label(n) {
  return n === "swing" ? "Swing" : n === "scalp" ? "Scalp" : n === "scalp5m" ? "Scalp 5m" : n;
}

// ------------------------------------------------------------------ scan
async function loadScan(force = false) {
  busy(true);
  const d = await api(`/api/scan?profile=${state.profile}&lookback=${LOOKBACK}${force ? "&refresh=true" : ""}`);
  state.scan = d;
  renderSummary();
  renderTab();
  busy(false);
}

function renderSummary() {
  const s = state.scan, c = s.counts;
  const v = state.validation[state.profile];
  const expCell = v
    ? `<b class="${cls(v.expectancy_r)}">${sign(v.expectancy_r)}R</b>`
    : `<b style="color:var(--fg-faint);font-size:14px">measuring…</b>`;
  $("#summary").innerHTML = `
    <div><label>Signals live</label><b>${c.signals}<span style="color:var(--fg-faint);font-size:13px"> / ${c.instruments}</span></b></div>
    <div><label>Long</label><b style="color:var(--long)">${c.long}</b></div>
    <div><label>Short</label><b style="color:var(--short)">${c.short}</b></div>
    <div><label>Entry TF</label><b>${s.entry_tf}<span style="color:var(--fg-faint);font-size:13px"> / ${s.trend_tf}</span></b></div>
    <div><label>Measured expectancy</label>${expCell}</div>
    <div><label>Feeds down</label><b class="${c.errors ? "neg" : ""}">${c.errors}</b></div>`;
  renderBanner();
}

function renderBanner() {
  const host = $("#banner");
  const v = state.validation[state.profile];
  if (!v) { host.innerHTML = ""; return; }
  if (v.expectancy_r >= 0) {
    host.innerHTML = `<div class="banner ok">
      <b>Validated.</b> ${v.trades} backtested trades, ${sign(v.expectancy_r)}R expectancy,
      profit factor ${fmt(v.profit_factor, 2)}, in-sample ${sign(v.is)}R / out-of-sample ${sign(v.oos)}R.
      Real data, costs charged both sides, stop assumed first on ambiguous bars.</div>`;
  } else {
    host.innerHTML = `<div class="banner bad">
      <b>Not validated — do not trade this live.</b> This profile loses money in backtest:
      ${sign(v.expectancy_r)}R over ${v.trades} trades, profit factor ${fmt(v.profit_factor, 2)}
      (in-sample ${sign(v.is)}R, out-of-sample ${sign(v.oos)}R). The signals below are real and
      the analysis is real, but the measured edge is negative. Costs at this bar size are too
      large a share of each 1R. Use it for observation and paper trading only.</div>`;
  }
}

async function loadValidation(profile) {
  try {
    let d = await api(`/api/backtest?profile=${profile}&wait=0`);
    let n = 0;
    while (d.status === "running" && n++ < 200) {
      await new Promise(r => setTimeout(r, 2000));
      d = await api(`/api/backtest?profile=${profile}&wait=0`);
    }
    if (d.status === "ready") {
      const st = d.data.stats, wf = d.data.walk_forward || {};
      state.validation[profile] = {
        trades: st.trades, expectancy_r: st.expectancy_r, profit_factor: st.profit_factor,
        is: (wf.in_sample || {}).expectancy_r || 0,
        oos: (wf.out_of_sample || {}).expectancy_r || 0,
      };
      renderSummary();
    }
  } catch (e) { /* validation is optional; the signals still work */ }
}

function renderTab() {
  document.querySelectorAll(".tabs button").forEach(b =>
    b.classList.toggle("on", b.dataset.tab === state.tab));
  if (state.tab === "signals") renderSignals();
  if (state.tab === "backtest") renderBacktest();
  if (state.tab === "costs") renderCosts();
  if (state.tab === "volatility") renderVolatility();
}

function renderSignals() {
  const host = $("#view");
  host.innerHTML = "";
  const grid = el("div", "grid");

  const rows = [...state.scan.rows].sort((a, b) => {
    const sa = a.signal ? a.signal.confidence : -1;
    const sb = b.signal ? b.signal.confidence : -1;
    return sb - sa;
  });

  rows.forEach(r => grid.appendChild(card(r)));
  host.appendChild(grid);
}

function card(r) {
  const s = r.signal;
  const d = r.digits;
  const c = el("div", "card" + (s ? " " + s.side : ""));
  const head = el("div", "card-head");
  head.appendChild(el("div", "", `
    <div class="card-sym">${r.name}</div>
    <div class="card-sub">${r.group}${r.provider !== "binance" ? " · " + r.provider : ""}</div>`));
  head.appendChild(el("span", "badge " + (s ? s.side : "flat"), s ? s.side : "no trade"));
  c.appendChild(head);

  if (r.error) {
    c.appendChild(el("div", "err", r.error));
    return c;
  }
  if (!s) {
    c.appendChild(el("div", "no-sig", `<b>${r.regime || "—"}</b><br>${r.note || ""}`));
    c.appendChild(el("div", "card-foot",
      `<span>ADX <b>${fmt(r.adx, 1)}</b></span><span>VOL <b>${fmt(r.atr_pct, 0)}</b>th</span>`));
    return c;
  }

  c.appendChild(el("div", "setup-tag",
    `${s.setup} · ${r.bars_ago === 0 ? "closed this bar" : r.bars_ago + " bars ago"}`));

  const lv = el("div", "levels");
  [["entry", fmt(s.entry, d)], ["stop", fmt(s.sl, d)],
   ["tp1", fmt(s.tp1, d)], ["tp2", fmt(s.tp2, d)],
   ["r:r", fmt(s.rr_tp2, 2) + "R"], ["cost", fmt(s.cost_pct_of_r, 1) + "% of 1R"]]
    .forEach(([k, v]) => lv.appendChild(el("div", "", `<span>${k}</span><i></i><b>${v}</b>`)));
  c.appendChild(lv);

  // segmented meter reads like an instrument gauge rather than a progress bar
  const SEGS = 12, filled = Math.round(s.confidence / 100 * SEGS);
  const bar = el("div", "conf-bar");
  for (let i = 0; i < SEGS; i++) {
    bar.appendChild(el("div", "conf-seg" + (i < filled ? " fill" : "") + (filled >= 10 ? " hi" : "")));
  }
  const conf = el("div", "conf");
  conf.appendChild(bar);
  conf.appendChild(el("div", "conf-row",
    `<span>confidence <b>${s.confidence}</b>/100</span><span><b>${s.reasons.length}</b> confluences</span>`));
  c.appendChild(conf);

  c.onclick = () => openDetail(r);
  return c;
}

// ------------------------------------------------------------------ detail
async function openDetail(r) {
  const s = r.signal;
  $("#drawer").classList.add("open");
  const body = $("#drawerBody");
  body.innerHTML = `<div class="loading">loading chart…</div>`;

  const lv = el("div", "kv");
  [["entry", fmt(s.entry, r.digits)], ["stop", fmt(s.sl, r.digits)],
   ["tp1", fmt(s.tp1, r.digits)], ["tp2", fmt(s.tp2, r.digits)],
   ["r:r at tp2", fmt(s.rr_tp2, 2) + "R"], ["cost", fmt(s.cost_pct_of_r, 1) + "% of 1R"]]
    .forEach(([k, v]) => lv.appendChild(el("div", "", `<label>${k}</label><b>${v}</b>`)));

  const reasons = el("ul", "");
  s.reasons.forEach(x => reasons.appendChild(el("li", "", x)));

  body.innerHTML = `
    <div class="d-title">${r.name} <span class="badge ${s.side}">${s.side}</span></div>
    <div class="d-meta">${s.setup} · ${state.scan.entry_tf} entries / ${state.scan.trend_tf} bias · regime ${r.regime} · fired ${s.time}${r.bars_ago ? ` (${r.bars_ago} bars ago)` : ""}</div>
    <img class="d-chart" id="dChart" alt="signal chart">
    <div class="d-sec"><h4>Levels</h4></div>
    <div class="d-sec"><h4>Why this fired</h4></div>
    <div class="d-sec"><h4>Feed agreement</h4><div id="dSources" class="srcs"><span class="muted">checking other feeds…</span></div></div>
    <div class="d-sec"><h4>Full narrative</h4><pre class="narrative" id="dText">loading…</pre></div>`;

  body.querySelectorAll(".d-sec")[0].appendChild(lv);
  body.querySelectorAll(".d-sec")[1].appendChild(reasons);

  $("#dChart").src = `/api/chart?symbol=${encodeURIComponent(r.symbol)}&profile=${state.profile}&t=${Date.now()}`;
  $("#dChart").onerror = () => { $("#dChart").style.display = "none"; };

  loadSources(r.symbol);

  try {
    const t = await api(`/api/explain?symbol=${encodeURIComponent(r.symbol)}&profile=${state.profile}`);
    $("#dText").textContent = t.text;
  } catch (e) {
    $("#dText").textContent = "explanation unavailable: " + e.message;
  }
}

async function loadSources(symbol) {
  const host = $("#dSources");
  if (!host) return;
  let d;
  try {
    d = await api(`/api/sources?symbol=${encodeURIComponent(symbol)}&profile=${state.profile}`);
  } catch (e) {
    host.innerHTML = `<span class="muted">feed check failed: ${e.message}</span>`;
    return;
  }
  const chips = d.sources.map(s => {
    if (!s.ok) return `<div class="src bad"><b>${s.source}</b><small>unavailable</small></div>`;
    const off = Math.abs(s.diff_pct || 0);
    const tone = off > d.threshold_pct ? "bad" : "ok";
    return `<div class="src ${tone}"><b>${s.source}</b>
      <small>${fmt(s.close, s.close < 10 ? 5 : 2)} <span class="${off > d.threshold_pct ? "neg" : ""}">${sign(s.diff_pct, 3)}%</span></small></div>`;
  }).join("");

  const verdict = d.agree
    ? `<div class="src-verdict ok">Feeds agree within ${fmt(d.max_divergence_pct, 3)}%</div>`
    : `<div class="src-verdict bad">Feeds disagree by up to ${fmt(d.max_divergence_pct, 3)}% — verify the price before acting</div>`;

  host.innerHTML = `<div class="src-row">${chips}</div>${verdict}
    <a class="tv-link" href="${d.tradingview_url}" target="_blank" rel="noopener">
      Open live chart on TradingView ↗</a>`;
}

// ------------------------------------------------------------------ volatility
const MARKET_LABEL = { crypto: "Crypto", forex: "FX majors", cfd: "Metals / CFD" };

async function renderVolatility() {
  const host = $("#view");
  const pick = Object.entries(MARKET_LABEL).map(([k, v]) =>
    `<button data-market="${k}" class="${state.market === k ? "on" : ""}">${v}</button>`).join("");

  if (!state.screener) {
    host.innerHTML = `<div class="seg">${pick}</div><div class="loading">asking TradingView…</div>`;
    wireMarket(host);
    try {
      state.screener = await api(`/api/screener?market=${state.market}&limit=12`);
    } catch (e) {
      host.innerHTML = `<div class="seg">${pick}</div><div class="panel">screener failed: ${e.message}</div>`;
      wireMarket(host);
      return;
    }
    return renderVolatility();
  }

  const d = state.screener;
  const rows = d.pairs.map(p => {
    const rating = p.tv_rating === null ? "–"
      : `<b class="${p.tv_rating > 0.1 ? "pos" : p.tv_rating < -0.1 ? "neg" : ""}">${sign(p.tv_rating, 2)}</b>`;
    const chg = p.change_pct === null ? "–" : `<span class="${cls(p.change_pct)}">${sign(p.change_pct, 2)}%</span>`;
    return `<tr>
      <td><a href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(p.tv_symbol)}"
             target="_blank" rel="noopener"><b>${p.ticker}</b></a>
          <small>${p.exchange}${p.perp ? " · perp" : ""}</small></td>
      <td class="num">${fmt(p.price, p.price < 10 ? 5 : 2)}</td>
      <td class="num">${chg}</td>
      <td class="num"><b>${fmt(p.volatility_d, 2)}%</b></td>
      <td class="num">${p.tv_adx === null ? "–" : fmt(p.tv_adx, 0)}</td>
      <td class="num">${rating}</td>
    </tr>`;
  }).join("");

  host.innerHTML = `
    <div class="seg">${pick}</div>
    <div class="panel">
      <div class="panel-head">
        <h3>${MARKET_LABEL[d.market]} · most volatile right now</h3>
        <span class="muted">${d.count} pairs · TradingView, ${d.fetched_at}</span>
      </div>
      <table class="tbl">
        <thead><tr><th>pair</th><th class="num">price</th><th class="num">day</th>
          <th class="num">volatility</th><th class="num">ADX</th>
          <th class="num" title="TradingView aggregate technical rating, -1 to +1">TV rating</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="muted note">${d.note}</p>
    </div>`;
  wireMarket(host);
}

function wireMarket(host) {
  host.querySelectorAll(".seg button").forEach(b => {
    b.onclick = () => {
      if (state.market === b.dataset.market) return;
      state.market = b.dataset.market;
      state.screener = null;
      renderVolatility();
    };
  });
}

// ------------------------------------------------------------------ backtest

async function renderBacktest() {
  const host = $("#view");
  if (!state.bt) {
    host.innerHTML = `<div class="loading">running backtest… this takes a few seconds</div>`;
    try {
      let d = await api(`/api/backtest?profile=${state.profile}&wait=40`);
      let tries = 0;
      while (d.status === "running" && tries++ < 40) {
        await new Promise(r => setTimeout(r, 1500));
        d = await api(`/api/backtest?profile=${state.profile}&wait=10`);
      }
      if (d.status !== "ready") throw new Error(d.error || "backtest did not finish");
      state.bt = d.data;
    } catch (e) {
      host.innerHTML = `<div class="panel">backtest failed: ${e.message}</div>`;
      return;
    }
  }
  const b = state.bt, st = b.stats, wf = b.walk_forward;

  host.innerHTML = `
    <div class="panel">
      <h3>Portfolio — ${b.entry_tf} entries, ${b.trend_tf} bias</h3>
      <div class="kv">
        <div><label>Trades</label><b>${st.trades}</b></div>
        <div><label>Expectancy</label><b class="${cls(st.expectancy_r)}">${sign(st.expectancy_r)}R</b></div>
        <div><label>Win rate</label><b>${fmt(st.win_rate, 1)}%</b></div>
        <div><label>Profit factor</label><b>${fmt(st.profit_factor, 2)}</b></div>
        <div><label>Total</label><b class="${cls(st.total_r)}">${sign(st.total_r, 1)}R</b></div>
        <div><label>Max DD</label><b class="neg">${fmt(st.max_dd_r, 1)}R</b></div>
        <div><label>Avg hold</label><b>${fmt(st.avg_bars, 0)} bars</b></div>
        <div><label>Net @ ${b.account.risk_pct}% risk</label><b class="${cls(b.account.net_return_pct)}">${sign(b.account.net_return_pct, 1)}%</b></div>
      </div>
      <div class="hint">In-sample ${sign(wf.in_sample.expectancy_r)}R over ${wf.in_sample.trades} trades ·
        out-of-sample ${sign(wf.out_of_sample.expectancy_r)}R over ${wf.out_of_sample.trades} trades.
        Entry is the next bar's open, stop assumed to hit first on ambiguous bars, costs charged both sides.</div>
    </div>
    <div class="panel"><h3>Equity curve (R, cumulative)</h3><div id="eq"></div></div>
    <div class="panel"><h3>By setup</h3><table><thead><tr>
      <th>setup</th><th>n</th><th>win%</th><th>expectancy</th><th>pf</th></tr></thead>
      <tbody>${Object.entries(b.by_setup).map(([k, v]) => `<tr><td>${k}</td><td>${v.trades}</td>
        <td>${fmt(v.win_rate, 1)}</td><td class="${cls(v.expectancy_r)}">${sign(v.expectancy_r)}R</td>
        <td>${fmt(v.profit_factor, 2)}</td></tr>`).join("")}</tbody></table>
      <h3 style="margin-top:16px">By side</h3><table><thead><tr>
      <th>side</th><th>n</th><th>win%</th><th>expectancy</th><th>pf</th></tr></thead>
      <tbody>${Object.entries(b.by_side).map(([k, v]) => `<tr><td>${k}</td><td>${v.trades}</td>
        <td>${fmt(v.win_rate, 1)}</td><td class="${cls(v.expectancy_r)}">${sign(v.expectancy_r)}R</td>
        <td>${fmt(v.profit_factor, 2)}</td></tr>`).join("")}</tbody></table>
    </div>
    <div class="panel"><h3>Per instrument</h3><table><thead><tr>
      <th>instrument</th><th>n</th><th>win%</th><th>expectancy</th><th>total R</th><th>pf</th></tr></thead>
      <tbody>${b.instruments.sort((a, c) => c.expectancy_r - a.expectancy_r).map(v => `<tr>
        <td>${v.instrument}</td><td>${v.trades}</td><td>${fmt(v.win_rate, 1)}</td>
        <td class="${cls(v.expectancy_r)}">${sign(v.expectancy_r)}R</td>
        <td class="${cls(v.total_r)}">${sign(v.total_r, 1)}</td>
        <td>${fmt(v.profit_factor, 2)}</td></tr>`).join("")}</tbody></table>
      ${b.errors.length ? `<div class="hint">unavailable: ${b.errors.map(e => e.instrument).join(", ")}</div>` : ""}
    </div>`;
  drawEquity(b.equity_curve);
}

function drawEquity(curve) {
  const host = $("#eq");
  if (!curve || curve.length < 2) { host.textContent = "no trades"; return; }
  const W = 900, H = 220, P = 26;
  const ys = curve.map(p => p.r);
  const lo = Math.min(0, ...ys), hi = Math.max(...ys);
  const x = i => P + (W - 2 * P) * i / (curve.length - 1);
  const y = v => H - P - (H - 2 * P) * (v - lo) / (hi - lo || 1);
  const line = curve.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.r).toFixed(1)}`).join("");
  const zero = y(0);
  host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto">
    <line x1="${P}" y1="${zero}" x2="${W - P}" y2="${zero}" stroke="#23292c" stroke-dasharray="3 4"/>
    <path d="${line} L${x(curve.length - 1)},${zero} L${x(0)},${zero} Z" fill="url(#g)" opacity=".18"/>
    <defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#ffb020"/><stop offset="100%" stop-color="#ffb020" stop-opacity="0"/>
    </linearGradient></defs>
    <path d="${line}" fill="none" stroke="#ffb020" stroke-width="1.6" stroke-linejoin="round"/>
    <text x="${P}" y="${H - 6}" fill="#5b666c" font-size="9.5" font-family="monospace">${curve[0].t}</text>
    <text x="${W - P}" y="${H - 6}" fill="#5b666c" font-size="9.5" font-family="monospace" text-anchor="end">${curve[curve.length - 1].t}</text>
    <text x="${W - P}" y="${y(hi) + 4}" fill="#5b666c" font-size="9.5" font-family="monospace" text-anchor="end">${fmt(hi, 1)}R</text>
    <text x="${W - P}" y="${y(lo) - 2}" fill="#5b666c" font-size="9.5" font-family="monospace" text-anchor="end">${fmt(lo, 1)}R</text>
  </svg>`;
}

// ------------------------------------------------------------------ costs
async function renderCosts() {
  const host = $("#view");
  if (!state.costs) {
    host.innerHTML = `<div class="loading">measuring spreads…</div>`;
    state.costs = await api(`/api/costs?profile=${state.profile}`);
  }
  const d = state.costs;
  host.innerHTML = `<div class="panel">
    <h3>Cost gate — round-trip cost as a share of 1R</h3>
    <div class="hint" style="margin-bottom:14px">
      An instrument is only traded when cost is under <b>${d.max_cost_pct_of_r}%</b> of 1R.
      Above that, the spread eats more of the edge than the setup can realistically produce.
    </div>
    <table><thead><tr><th>instrument</th><th>group</th><th>ATR (bps)</th>
      <th>cost (bps)</th><th>cost % of 1R</th><th>gate</th></tr></thead>
      <tbody>${d.rows.sort((a, b) => (a.cost_pct_of_r ?? 999) - (b.cost_pct_of_r ?? 999)).map(r => r.error
        ? `<tr><td>${r.instrument}</td><td>${r.group}</td><td colspan="4" class="err">${r.error}</td></tr>`
        : `<tr><td>${r.instrument}</td><td>${r.group}</td><td>${fmt(r.atr_bps, 1)}</td>
           <td>${fmt(r.cost_bps, 1)}</td><td class="${r.passes_gate ? "pos" : "neg"}">${fmt(r.cost_pct_of_r, 1)}%</td>
           <td>${r.passes_gate ? '<span class="pos">trades</span>' : '<span class="neg">blocked</span>'}</td></tr>`).join("")}
      </tbody></table></div>`;
}

// ------------------------------------------------------------------ wiring
async function refreshAll() {
  document.querySelectorAll(".profiles button").forEach((b, i) =>
    b.classList.toggle("on", state.profiles[i]?.name === state.profile));
  await loadScan(true);
  if (!state.validation[state.profile]) loadValidation(state.profile);
}

document.querySelectorAll(".tabs button").forEach(b => {
  b.onclick = () => { state.tab = b.dataset.tab; renderTab(); };
});
$("#drawerClose").onclick = () => $("#drawer").classList.remove("open");
$("#drawer").onclick = e => { if (e.target.id === "drawer") $("#drawer").classList.remove("open"); };
document.addEventListener("keydown", e => { if (e.key === "Escape") $("#drawer").classList.remove("open"); });
$("#refreshBtn").onclick = () => refreshAll();

(async function init() {
  await loadProfiles();
  await loadScan();
  loadValidation(state.profile);
  setInterval(() => { if (state.tab === "signals") loadScan(false).catch(() => {}); }, 60000);
})();
