/* Paper Desk UI. Reads /api/stream (server-sent events) and drives the paper engine via /api/control. */
"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const inr0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const inr2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const rupee = (v, d = 0) => (v == null ? "—" : (v < 0 ? "−₹" : "₹") + (d ? inr2 : inr0).format(Math.abs(v)));
const signed = (v, d = 0) => (v == null ? "—" : (v > 0 ? "+" : "") + rupee(v, d));
const num = (v, d = 2) => (v == null ? "—" : inr2.format(+v).replace(/\.00$/, d ? ".00" : ""));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const cls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

let S = null;            // latest state
let chainIndex = "NIFTY";
const seenEvents = new Set();

/* ---------------- tabs ---------------- */
function moveInk() {
  const a = $(".tabs button.active"), ink = $(".tab-ink");
  if (!a) return;
  if (!moveInk.done) { ink.style.transition = "none"; requestAnimationFrame(() => (ink.style.transition = "")); moveInk.done = a.offsetWidth > 0; }
  ink.style.width = a.offsetWidth + "px";
  ink.style.transform = `translateX(${a.offsetLeft}px)`;
}
function showTab(name) {
  $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  moveInk();
  if (name === "paper") drawEquity(true);
  history.replaceState(null, "", "#" + name);
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
addEventListener("resize", () => { moveInk(); drawEquity(false); });
addEventListener("hashchange", () => { const n = location.hash.slice(1).split("?")[0]; if ($(`.tabs button[data-tab="${n}"]`)) showTab(n); });

/* ---------------- animated numbers ---------------- */
const tweens = new WeakMap();
function tween(el, value, fmt, flash = true) {
  if (!el) return;
  const prev = tweens.get(el);
  const from = prev ? prev.value : value;
  if (prev && prev.value === value) return;
  tweens.set(el, { value });
  if (flash && prev && value !== from) {
    el.classList.remove("flash-up", "flash-down");
    void el.offsetWidth;
    el.classList.add(value > from ? "flash-up" : "flash-down");
  }
  if (reduced || !prev) { el.textContent = fmt(value); return; }
  const t0 = performance.now(), dur = 650;
  const step = (t) => {
    const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
    if (tweens.get(el).value !== value) return;
    el.textContent = fmt(from + (value - from) * e);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

/* ---------------- controls ---------------- */
async function control(body) {
  try {
    const r = await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json", "X-Desk": "1" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.ok) toast(j.error || "Action failed");
    return j;
  } catch (e) { toast("Server not reachable"); return { ok: false }; }
}
function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("on");
  clearTimeout(toast.h);
  toast.h = setTimeout(() => t.classList.remove("on"), 3200);
}
$("#btnStart").onclick = async () => { const j = await control({ action: "start" }); if (j.ok) toast("Paper engine started"); };
$("#btnStop").onclick = () => control({ action: "stop" });
$("#btnClose").onclick = () => { if (confirm("Close every open paper position at the current price?")) control({ action: "close_all" }); };
$("#btnReset").onclick = () => {
  if (confirm("Reset this paper account? All paper trades in this mode's journal are deleted and capital starts again.")) control({ action: "reset" });
};
$("#btnReconnect").onclick = async () => { const j = await control({ action: "reconnect" }); toast(j.ok ? "Kite connected" : (j.error || "Not connected")); };
$$("#modeSeg button").forEach((b) => (b.onclick = () => control({ action: "mode", mode: b.dataset.m })));
$$("#chainSeg button").forEach((b) => (b.onclick = () => {
  chainIndex = b.dataset.i;
  $$("#chainSeg button").forEach((x) => x.classList.toggle("on", x === b));
  $("#chainTable tbody").innerHTML = "";
  chainRows.clear();
  renderChain();
}));
$("#settingsForm").onsubmit = async (e) => {
  e.preventDefault();
  const j = await control({ action: "settings", capital: +$("#sCapital").value, risk_pct: +$("#sRisk").value });
  $("#saveNote").textContent = j.ok ? "Saved" : "";
};
$("#fStrategy").onchange = $("#fIndex").onchange = () => renderLog(true);
$("#btnCsv").onclick = () => {
  const rows = filteredTrades();
  const cols = ["exit_time", "index", "strategy", "symbol", "qty", "entry", "exit", "points", "r", "reason", "gross_pnl", "charges", "net_pnl", "entry_time", "signal", "mode"];
  const csv = [cols.join(",")].concat(rows.map((t) => cols.map((c) => `"${String(t[c] ?? "").replace(/"/g, '""')}"`).join(","))).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  a.download = `paper_trades_${(S && S.mode || "live").toLowerCase()}.csv`;
  a.click();
};

const TOGGLES = [["V16_NIFTY", "V16 · NIFTY", "NSE NFO"], ["V16_SENSEX", "V16 · SENSEX", "BSE BFO"], ["HZ_NIFTY", "Hero Zero · NIFTY", "expiry day only"], ["HZ_SENSEX", "Hero Zero · SENSEX", "expiry day only"]];
$("#toggles").innerHTML = TOGGLES.map(([k, t, s]) => `<label class="tgl"><span>${t}<small>${s}</small></span><input type="checkbox" data-s="${k}"><i></i></label>`).join("");
$$("#toggles input").forEach((i) => (i.onchange = () => control({ action: "toggle", strategy: i.dataset.s, value: i.checked })));

/* ---------------- header & banner ---------------- */
function renderHeader() {
  const sim = S.active === "SIMULATED", f = S.feed || {};
  const pill = $("#modePill");
  pill.textContent = sim ? "SIMULATED" : f.connected ? "LIVE · KITE" : "KITE OFFLINE";
  pill.className = "pill " + (sim ? "sim" : f.connected ? "live" : "off");
  $("#clock").textContent = (S.time || "").slice(11) + " IST";
  const b = $("#banner");
  let text = "", kind = "";
  if (sim) { text = "SIMULATED DATA: prices are generated for testing, not market data. These paper trades are kept in a separate journal."; kind = "sim"; }
  else if (!f.connected) { text = "Kite is not connected, so there is no live NSE/BSE data. Open the Kite Connect tab."; kind = "off"; }
  else if (/closed/i.test(S.status || "")) { text = S.status; kind = "closed"; }
  b.className = "banner " + kind + (text ? "" : " hidden");
  b.textContent = text;
  $("#engineStatus").textContent = S.status;
  $$("#modeSeg button").forEach((x) => x.classList.toggle("on", x.dataset.m === S.active));
  const start = $("#btnStart");
  start.classList.toggle("running", S.running);
  start.innerHTML = S.running ? '<span class="i">●</span> Running' : '<span class="i">▶</span> Start paper trading';
  $("#btnStop").disabled = !S.running;
  $$("#toggles input").forEach((i) => (i.checked = !!S.settings.strategies[i.dataset.s]));
}

/* ---------------- dashboard ---------------- */
function renderKpis() {
  const a = S.account;
  tween($('[data-k="equity"]'), a.equity, (v) => rupee(v));
  const ret = a.capital ? ((a.equity - a.capital) / a.capital) * 100 : 0;
  const retEl = $('[data-k="ret"]');
  retEl.textContent = `${ret >= 0 ? "+" : ""}${ret.toFixed(2)}% from ${rupee(a.capital)}`;
  retEl.className = cls(ret);
  const tp = $('[data-k="today_pnl"]'); tween(tp, a.today_pnl, (v) => signed(v)); tp.className = cls(a.today_pnl);
  const up = $('[data-k="unrealized"]'); tween(up, a.unrealized, (v) => signed(v)); up.className = cls(a.unrealized);
  $('[data-k="openCount"]').textContent = S.positions.length ? `${S.positions.length} open paper trade${S.positions.length > 1 ? "s" : ""}` : "no open trades";
  $('[data-k="win_rate"]').textContent = a.win_rate == null ? "—" : a.win_rate + "%";
  $('[data-k="tradeCount"]').textContent = `${a.trades} closed trade${a.trades === 1 ? "" : "s"} · ${a.wins} won`;
}

function biasClass(b) { b = String(b || ""); return b.includes("BULL") ? "pos" : b.includes("BEAR") ? "neg" : ""; }

function renderIndex(card) {
  const name = card.dataset.index, r = (S.reports || {})[name], set = (S.setups || {})[name];
  const exch = name === "NIFTY" ? "NSE" : "BSE";
  if (!card.dataset.built) {
    card.innerHTML = `
      <div class="ic-head"><h2>${name}<small>${exch} · ${name === "NIFTY" ? "NFO" : "BFO"} options</small></h2><span class="badge" data-f="exp">—</span></div>
      <div class="spot" data-f="spot">—</div>
      <div class="ic-sub" data-f="sub">Waiting for the first cycle…</div>
      <div class="bias-row"><span class="bias" data-f="bias">—</span><span class="votes" data-f="votes"><i></i><i></i><i></i></span><span class="muted" data-f="cons"></span></div>
      <div class="meter"><span class="b" data-f="mb"></span><span class="s" data-f="ms"></span></div>
      <div class="meter-lab"><span data-f="bp">Bullish 0</span><span>Stage 8 points</span><span data-f="sp">Bearish 0</span></div>
      <div class="facts">
        <div class="fact"><label>PCR</label><b data-f="pcr">—</b></div>
        <div class="fact"><label>Confidence</label><b data-f="conf">—</b></div>
        <div class="fact"><label>Quality</label><b data-f="qual">—</b></div>
        <div class="fact"><label>Volume</label><b data-f="vol">—</b></div>
        <div class="fact"><label>EMA 9/20</label><b data-f="ema">—</b></div>
        <div class="fact"><label>VWAP</label><b data-f="vwap">—</b></div>
        <div class="fact"><label>Max CE OI</label><b data-f="mce">—</b></div>
        <div class="fact"><label>Max PE OI</label><b data-f="mpe">—</b></div>
      </div>
      <ul class="reasons" data-f="reasons"></ul>`;
    card.dataset.built = "1";
  }
  const f = (k) => card.querySelector(`[data-f="${k}"]`);
  const exp = f("exp");
  if (set) {
    exp.textContent = set.expiry_day ? "EXPIRY DAY · Hero Zero window 14:00" : `Expiry ${set.expiry} · lot ${set.lot_size}`;
    exp.className = "badge" + (set.expiry_day ? " exp" : "");
  }
  if (!r) return;
  tween(f("spot"), r.spot, (v) => num(v));
  f("sub").textContent = `ATM ${r.atm} · updated ${r.time} IST${r.chain_ok ? "" : " · chain rejected: " + r.chain_reason}`;
  const fb = r.final_bias || "NEUTRAL";
  f("bias").textContent = fb;
  f("bias").className = "bias " + biasClass(fb);
  card.classList.toggle("bull", fb.startsWith("BULLISH"));
  card.classList.toggle("bear", fb.startsWith("BEARISH"));
  const votes = f("votes").children, w = r.window || [];
  for (let i = 0; i < 3; i++) {
    const v = w[i] || "";
    if (votes[i].dataset.v !== v + "|" + w.length) {
      votes[i].className = v + (i === w.length - 1 ? " new" : "");
      votes[i].dataset.v = v + "|" + w.length;
      votes[i].title = v || "no vote yet";
    }
  }
  f("cons").textContent = `${r.bias_consistency} · ${r.votes} cycles`;
  const bp = +r.bullish_points || 0, sp = +r.bearish_points || 0, tot = Math.max(1, bp + sp);
  f("mb").style.width = (bp / tot) * 100 + "%";
  f("ms").style.width = (sp / tot) * 100 + "%";
  f("bp").textContent = "Bullish " + bp;
  f("sp").textContent = "Bearish " + sp;
  f("pcr").textContent = r.pcr == null ? "—" : (+r.pcr).toFixed(2);
  f("conf").textContent = r.confidence;
  f("qual").textContent = r.signal_quality;
  f("vol").textContent = `${r.volume_status} ${r.volume_ratio ? "×" + (+r.volume_ratio).toFixed(2) : ""}`;
  f("ema").textContent = r.ema_status;
  f("ema").className = biasClass(r.ema_status);
  f("vwap").textContent = r.vwap_status;
  f("vwap").className = r.vwap_status === "ABOVE" ? "pos" : r.vwap_status === "BELOW" ? "neg" : "";
  f("mce").textContent = r.max_call_oi_strike ?? "—";
  f("mpe").textContent = r.max_put_oi_strike ?? "—";
  const rs = (r.reasons || []).slice(0, 6).map((x) => `<li>${esc(x)}</li>`).join("");
  if (f("reasons").innerHTML !== rs) f("reasons").innerHTML = rs;
}

function renderFeed(ul, list) {
  const items = list.slice(0, 80);
  const fresh = [];
  for (const e of items) {
    const key = e.time + e.text;
    if (!ul.querySelector(`[data-key="${CSS.escape(key)}"]`)) fresh.push([key, e]);
  }
  for (const [key, e] of fresh.reverse()) {
    const li = document.createElement("li");
    li.dataset.key = key;
    li.className = e.kind;
    li.innerHTML = `<time>${esc(e.time)}</time><span class="tag">${esc(e.index || "DESK")}</span><span>${esc(e.text)}</span>`;
    ul.prepend(li);
  }
  while (ul.children.length > 80) ul.lastChild.remove();
  if (!items.length && !ul.children.length) ul.innerHTML = '<li class="empty" style="display:block">No events yet. Press Start on the Paper Test tab.</li>';
  else ul.querySelector(".empty")?.remove();
}

/* ---------------- option chain ---------------- */
const chainRows = new Map();
function renderChain() {
  if (!S) return;
  const rows = (S.chains || {})[chainIndex] || [], r = (S.reports || {})[chainIndex];
  $("#chainEmpty").classList.toggle("hidden", rows.length > 0);
  const meta = $("#chainMeta");
  meta.innerHTML = r ? `<span>Spot <b>${num(r.spot)}</b></span><span>ATM <b>${r.atm}</b></span><span>PCR <b>${r.pcr == null ? "—" : (+r.pcr).toFixed(2)}</b></span><span>Expiry <b>${esc(r.expiry)}</b></span><span>${esc(r.time)} IST</span>` : "";
  if (!rows.length) return;
  const by = new Map();
  for (const x of rows) {
    if (!by.has(x.strike)) by.set(x.strike, {});
    by.get(x.strike)[x.type] = x;
  }
  const strikes = [...by.keys()].sort((a, b) => a - b);
  const maxOi = Math.max(1, ...rows.map((x) => x.oi || 0));
  const tbody = $("#chainTable tbody");
  const key = strikes.join(",");
  if (tbody.dataset.key !== key) {
    tbody.innerHTML = "";
    chainRows.clear();
    for (const k of strikes) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td class="bar-cell ce ce-side"><div class="bar"></div><span></span></td><td class="ce-side c-chg"></td><td class="ce-side c-ltp"></td><td class="k">${k}</td><td class="pe-side p-ltp"></td><td class="pe-side p-chg"></td><td class="bar-cell pe pe-side"><div class="bar"></div><span></span></td>`;
      tbody.appendChild(tr);
      chainRows.set(k, tr);
    }
    tbody.dataset.key = key;
  }
  tbody.querySelector(".spot-row")?.remove();
  let spotPlaced = false;
  for (const k of strikes) {
    const tr = chainRows.get(k), ce = by.get(k).CE || {}, pe = by.get(k).PE || {};
    tr.className = (r && k === r.atm ? "atm " : "") + (r && k < r.spot ? "itm-ce" : "itm-pe");
    const [ceBar, peBar] = tr.querySelectorAll(".bar"), spans = tr.querySelectorAll(".bar-cell span");
    ceBar.style.width = `${((ce.oi || 0) / maxOi) * 62}%`;
    peBar.style.width = `${((pe.oi || 0) / maxOi) * 62}%`;
    spans[0].textContent = ce.oi ? inr0.format(ce.oi) : "—";
    spans[1].textContent = pe.oi ? inr0.format(pe.oi) : "—";
    tr.cells[0].title = `CE ${k}: OI ${inr0.format(ce.oi || 0)}, LTP ${ce.ltp ?? "—"}`;
    tr.cells[6].title = `PE ${k}: OI ${inr0.format(pe.oi || 0)}, LTP ${pe.ltp ?? "—"}`;
    const chg = (el, v) => { el.textContent = v ? (v > 0 ? "+" : "") + inr0.format(v) : "0"; el.className = el.className.replace(/ ?chg-\w+/g, "") + (v > 0 ? " chg-up" : v < 0 ? " chg-down" : ""); };
    chg(tr.querySelector(".c-chg"), ce.oi_change || 0);
    chg(tr.querySelector(".p-chg"), pe.oi_change || 0);
    tween(tr.querySelector(".c-ltp"), ce.ltp ?? 0, (v) => num(v));
    tween(tr.querySelector(".p-ltp"), pe.ltp ?? 0, (v) => num(v));
    if (r && !spotPlaced && k > r.spot) {
      const s = document.createElement("tr");
      s.className = "spot-row";
      s.innerHTML = '<td colspan="7"></td>';
      s.title = "Spot " + num(r.spot);
      tbody.insertBefore(s, tr);
      spotPlaced = true;
    }
  }
}

/* ---------------- paper test ---------------- */
function renderCapital() {
  const a = S.account, ret = a.capital ? ((a.equity - a.capital) / a.capital) * 100 : 0;
  tween($("#capEquity"), a.equity, (v) => rupee(v));
  $("#capStart").textContent = rupee(a.capital);
  $("#capCash").textContent = rupee(a.cash);
  const re = $("#capReal"); re.textContent = signed(a.realized); re.className = cls(a.realized);
  $("#capChg").textContent = rupee(a.charges);
  const rp = $("#retPct"); tween(rp, ret, (v) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`, false); rp.className = cls(ret);
  const fg = $("#ringFg"), C = 326.7, frac = Math.min(1, Math.abs(ret) / 20); // full ring = 20% move
  fg.style.strokeDashoffset = C * (1 - Math.max(0.02, frac));
  fg.style.stroke = ret >= 0 ? "var(--up)" : "var(--down)";
  if (!$("#sCapital").matches(":focus")) $("#sCapital").value = S.settings.capital;
  if (!$("#sRisk").matches(":focus")) $("#sRisk").value = +(S.settings.risk_pct * 100).toFixed(2);
  const locks = Object.entries(S.sessions || {}).filter(([, s]) => s.locked).map(([n, s]) => `${n} V16 locked: ${s.locked}`);
  $("#locks").textContent = locks.join(" · ");
}

function renderPositions() {
  const box = $("#positions"), live = new Set(S.positions.map((p) => p.trade_id));
  $("#posCount").textContent = S.positions.length + " open";
  box.querySelector(".empty")?.classList.toggle("hidden", S.positions.length > 0);
  for (const el of $$(".position", box)) {
    if (!live.has(el.dataset.id) && !el.classList.contains("leaving")) {
      el.classList.add("leaving");
      setTimeout(() => el.remove(), 500);
    }
  }
  for (const p of S.positions) {
    let el = box.querySelector(`.position[data-id="${CSS.escape(p.trade_id)}"]`);
    if (!el) {
      el = document.createElement("div");
      el.className = "position";
      el.dataset.id = p.trade_id;
      el.innerHTML = `
        <div class="p-head"><div><b>${esc(p.option_symbol)}</b><span class="p-tag ${esc(p.strategy)}">${p.strategy === "V16" ? "V16" : "HERO ZERO"}</span></div><span class="p-pnl">₹0</span></div>
        <div class="p-grid">
          <div>Qty<b>${p.lots}×${p.lot_size}</b></div><div>Entry<b>${num(p.entry_price)}</b></div><div>LTP<b class="p-ltp">—</b></div>
          <div>Stop<b class="p-sl">—</b></div><div>Target<b>${num(p.target)}</b></div>
        </div>
        <div class="track"><span class="sl"></span><span class="en"></span><span class="mk"></span></div>
        <div class="track-lab"><span class="p-low"></span><span>entry ${esc(p.entry_time.slice(11, 19))} · ${esc(p.index)}</span><span>${num(p.target)}</span></div>
        <div class="p-events"></div>`;
      box.prepend(el);
    }
    tween(el.querySelector(".p-pnl"), p.unrealized, (v) => signed(v));
    el.querySelector(".p-pnl").className = "p-pnl " + cls(p.unrealized);
    tween(el.querySelector(".p-ltp"), p.ltp, (v) => num(v));
    el.querySelector(".p-sl").textContent = num(p.live_sl);
    const lo = Math.min(p.v14_emergency_sl ?? p.stop_loss, p.stop_loss), hi = p.target, span = Math.max(0.01, hi - lo);
    const pct = (v) => Math.max(0, Math.min(100, ((v - lo) / span) * 100)) + "%";
    el.querySelector(".mk").style.left = pct(p.ltp);
    el.querySelector(".en").style.left = pct(p.entry_price);
    el.querySelector(".sl").style.left = pct(p.live_sl);
    el.querySelector(".p-low").textContent = num(lo);
    el.style.borderColor = p.unrealized > 0 ? "rgba(83,197,86,.35)" : p.unrealized < 0 ? "rgba(235,98,99,.3)" : "";
    const ev = (p.events || []).slice(-2).map((e) => `${e.time} ${e.text}`).join(" · ");
    el.querySelector(".p-events").textContent = ev || p.signal;
  }
}

/* Equity curve: one series (no legend), dashed starting-capital baseline, crosshair tooltip. */
let lastCurveLen = -1;
function drawEquity(animate) {
  const box = $("#equityChart");
  if (!S || !box.offsetWidth) return;
  const pts = (S.equity_curve || []).map(([t, v]) => [t * 1000, v]);
  const cap = S.account.capital;
  if (pts.length < 2) {
    box.querySelector("svg")?.remove();
    if (!box.querySelector(".empty")) box.insertAdjacentHTML("beforeend", '<div class="empty">The equity curve starts once the engine is running.</div>');
    return;
  }
  box.querySelector(".empty")?.remove();
  if (!animate && pts.length === lastCurveLen && box.querySelector("svg")) return;
  lastCurveLen = pts.length;
  const W = box.offsetWidth, H = box.offsetHeight, m = { l: 64, r: 14, t: 12, b: 26 };
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]).concat([cap]);
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = Math.max(50, (y1 - y0) * 0.12); y0 -= pad; y1 += pad;
  const x0 = xs[0], x1 = xs[xs.length - 1] || x0 + 1;
  const X = (t) => m.l + ((t - x0) / Math.max(1, x1 - x0)) * (W - m.l - m.r);
  const Y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
  const d = pts.map((p, i) => (i ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1)).join("");
  const area = d + `L${X(x1).toFixed(1)} ${H - m.b}L${X(x0).toFixed(1)} ${H - m.b}Z`;
  const ticks = [0, 1, 2, 3].map((i) => y0 + ((y1 - y0) * i) / 3);
  const tfmt = (t) => new Date(t).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
  const xt = [0, 0.33, 0.66, 1].map((k) => x0 + (x1 - x0) * k);
  const up = pts[pts.length - 1][1] >= cap;
  box.querySelector("svg")?.remove();
  box.insertAdjacentHTML("afterbegin", `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Paper equity curve">
      <defs><linearGradient id="eqg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#338ced" stop-opacity=".28"/><stop offset="1" stop-color="#338ced" stop-opacity="0"/></linearGradient></defs>
      <g class="grid">${ticks.map((v) => `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/>`).join("")}</g>
      <g class="axis">${ticks.map((v) => `<text x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end">${rupee(v)}</text>`).join("")}
        ${xt.map((t, i) => `<text x="${X(t)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === 3 ? "end" : "middle"}">${tfmt(t)}</text>`).join("")}</g>
      <line class="base" x1="${m.l}" x2="${W - m.r}" y1="${Y(cap)}" y2="${Y(cap)}"/>
      <text x="${W - m.r}" y="${Y(cap) - 6}" text-anchor="end" fill="#9c9c9c" font-size="11">start ${rupee(cap)}</text>
      <path d="${area}" fill="url(#eqg)" class="area"/>
      <path d="${d}" class="line"/>
      <line class="xh" y1="${m.t}" y2="${H - m.b}" x1="-10" x2="-10" visibility="hidden"/>
      <circle class="dot" r="5" cx="-10" cy="-10" visibility="hidden"/>
      <rect x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H}" fill="transparent" class="hit"/>
    </svg>`);
  const svg = box.querySelector("svg"), line = svg.querySelector(".line");
  if (animate && !reduced) {
    const L = line.getTotalLength();
    line.style.strokeDasharray = L; line.style.strokeDashoffset = L;
    line.classList.add("draw");
  }
  const tip = $("#eqTip"), xh = svg.querySelector(".xh"), dot = svg.querySelector(".dot");
  svg.querySelector(".hit").addEventListener("mousemove", (e) => {
    const rect = svg.getBoundingClientRect(), mx = ((e.clientX - rect.left) / rect.width) * W;
    let best = 0, bd = Infinity;
    pts.forEach((p, i) => { const dd = Math.abs(X(p[0]) - mx); if (dd < bd) { bd = dd; best = i; } });
    const [t, v] = pts[best], px = X(t), py = Y(v);
    xh.setAttribute("x1", px); xh.setAttribute("x2", px); xh.setAttribute("visibility", "visible");
    dot.setAttribute("cx", px); dot.setAttribute("cy", py); dot.setAttribute("visibility", "visible");
    tip.innerHTML = `<b>${rupee(v)}</b> <span class="${cls(v - cap)}">${signed(v - cap)}</span><small>${tfmt(t)} IST</small>`;
    tip.style.left = Math.min(px + 12, W - 170) + "px";
    tip.style.top = Math.max(0, py - 52) + "px";
    tip.classList.add("on");
  });
  svg.querySelector(".hit").addEventListener("mouseleave", () => { tip.classList.remove("on"); xh.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
  $("#curveNote").innerHTML = `after charges · <span class="${up ? "pos" : "neg"}">${signed(pts[pts.length - 1][1] - cap)}</span>`;
}

/* ---------------- trade log ---------------- */
function filteredTrades() {
  const s = $("#fStrategy").value, i = $("#fIndex").value;
  return (S ? S.trades : []).filter((t) => (!s || t.strategy === s) && (!i || t.index === i));
}
let logKey = "";
function renderLog(force) {
  const rows = filteredTrades();
  const key = rows.length + "|" + (rows[0] && rows[0].id) + $("#fStrategy").value + $("#fIndex").value;
  if (!force && key === logKey) return;
  logKey = key;
  const net = rows.reduce((a, t) => a + t.net_pnl, 0), wins = rows.filter((t) => t.net_pnl > 0);
  const gw = wins.reduce((a, t) => a + t.net_pnl, 0), gl = -rows.filter((t) => t.net_pnl < 0).reduce((a, t) => a + t.net_pnl, 0);
  const avgR = rows.length ? rows.reduce((a, t) => a + t.r, 0) / rows.length : 0;
  $("#logStats").innerHTML = [
    ["Net P&L", `<span class="${cls(net)}">${signed(net)}</span>`], ["Trades", rows.length],
    ["Win rate", rows.length ? ((100 * wins.length) / rows.length).toFixed(1) + "%" : "—"],
    ["Profit factor", gl ? (gw / gl).toFixed(2) : wins.length ? "∞" : "—"], ["Average R", rows.length ? avgR.toFixed(2) + "R" : "—"],
  ].map(([l, v]) => `<div class="fact"><label>${l}</label><b>${v}</b></div>`).join("");
  $("#logEmpty").classList.toggle("hidden", rows.length > 0);
  $("#logTable tbody").innerHTML = rows.slice(0, 200).map((t, i) => `
    <tr style="animation-delay:${Math.min(i, 20) * 25}ms">
      <td>${esc(t.exit_time.slice(5, 10))} ${esc(t.exit_time.slice(11, 16))}</td><td>${esc(t.index)}</td>
      <td><span class="p-tag ${esc(t.strategy)}">${t.strategy === "V16" ? "V16" : "HERO ZERO"}</span></td>
      <td>${esc(t.symbol)}</td><td>${t.qty}</td><td>${num(t.entry)}</td><td>${num(t.exit)}</td>
      <td class="${cls(t.r)}">${t.r > 0 ? "+" : ""}${t.r.toFixed(2)}</td><td>${esc(t.reason.replace(/_/g, " "))}</td>
      <td class="${cls(t.net_pnl)}"><b>${signed(t.net_pnl)}</b></td>
    </tr>`).join("");
}

/* ---------------- connect ---------------- */
function renderConnect() {
  const f = S.feed || {}, sim = S.active === "SIMULATED";
  const items = sim ? [[true, "Simulated feed active. Switch to Live Kite data on the Paper Test tab for real prices."]] : [
    [f.api_key, "API key found (.kite_api_key or .credentials.json)"],
    [f.access_token, "Access token file present (.kite_access_token)"],
    [f.api_secret, "API secret available (needed only for Log in with Kite)"],
    [f.connected, "Kite session accepted (profile check passed)"],
  ];
  $("#checks").innerHTML = items.map(([ok, t]) => `<li><i class="${ok ? "ok" : "no"}">${ok ? "✓" : "✕"}</i>${esc(t)}</li>`).join("");
  $("#kiteErr").textContent = sim ? "" : f.error || "";
  const p = $("#kitePill");
  p.textContent = sim ? "SIMULATED" : f.connected ? "CONNECTED" : "NOT CONNECTED";
  p.className = "pill " + (sim ? "sim" : f.connected ? "live" : "off");
}

/* ---------------- main render ---------------- */
function render() {
  renderHeader();
  renderKpis();
  $$(".index-card").forEach(renderIndex);
  renderFeed($("#feedDash"), S.events);
  renderFeed($("#feedPaper"), S.events);
  renderChain();
  renderCapital();
  renderPositions();
  if ($("#view-paper").classList.contains("active")) drawEquity(false);
  renderLog(false);
  renderConnect();
}

let lastMode = null;
function onState(st) {
  if (lastMode && st.active !== lastMode) {   // switching LIVE <-> SIMULATED: clear per-mode visuals
    $("#feedDash").innerHTML = $("#feedPaper").innerHTML = $("#positions").innerHTML = '<div class="empty">No open positions. Entries need a confirmed Stage 9 signal.</div>';
    $("#chainTable tbody").innerHTML = ""; chainRows.clear(); lastCurveLen = -1;
    $$(".index-card").forEach((c) => { c.dataset.built = ""; c.className = "index-card glass"; });
    $("#feedDash").innerHTML = $("#feedPaper").innerHTML = "";
  }
  lastMode = st.active;
  S = st;
  render();
}

function connectStream() {
  const dot = $("#liveDot");
  const es = new EventSource("/api/stream");
  es.onmessage = (e) => { dot.classList.add("on"); onState(JSON.parse(e.data)); };
  es.onerror = () => { dot.classList.remove("on"); };
}

fetch("/api/state").then((r) => r.json()).then(onState).catch(() => toast("Server not reachable"));
connectStream();
const start = (location.hash || "#dashboard").slice(1).split("?")[0];
showTab($(`.tabs button[data-tab="${start}"]`) ? start : "dashboard");
if (location.hash.includes("login=failed")) toast("Kite login failed. See the Kite Connect tab.");
requestAnimationFrame(moveInk);
