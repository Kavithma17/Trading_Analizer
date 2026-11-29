"use strict";
// Everything goes on the page as plain text (never as HTML), because headlines and
// Gemini's replies are untrusted.

const $ = (id) => document.getElementById(id);
const TABS = ["results", "history", "backtest"];
let state = null;
let shown = {};
let timer = null;

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") el.className = v; else el.setAttribute(k, v);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}
function svg(tag, props = {}, text) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(props)) el.setAttribute(k, v);
  if (text !== undefined) el.textContent = text;
  return el;
}

const pct = (x, d = 1, sign = false) =>
  x === null || x === undefined ? "none" : (sign && x > 0 ? "+" : "") + (x * 100).toFixed(d) + "%";
const num = (x, d = 2) => x === null || x === undefined ? "none"
  : x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const price = (x) => x.toLocaleString("en-US", { maximumSignificantDigits: 8 });
const when = (ms) => new Date(ms).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const clock = (ms) => new Date(ms).toDateString() === new Date().toDateString()
  ? new Date(ms).toLocaleTimeString([], { timeStyle: "short" }) : when(ms);
const day = (ms) => new Date(ms).toLocaleDateString([], { dateStyle: "medium" });

const notice = (kind, title, text) => h("div", { class: "notice " + kind }, h("strong", {}, title), " ", text || "");
const tile = (label, value, note) => h("div", { class: "card tile" },
  h("span", { class: "label" }, label), h("strong", {}, value), note && h("span", { class: "small" }, note));
const pairs = (rows) => h("dl", { class: "pairs" }, rows.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
function table(head, rows) {
  return h("div", { class: "scroll", tabindex: "0" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((x) => h("th", { scope: "col" }, x)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((x) => h("td", {}, String(x))))))));
}
const more = (title, ...content) => h("details", {}, h("summary", {}, title), ...content);

// ---------- Results ----------
const usdt = (x) => x === null ? "none" : `${x > 0 ? "+" : ""}${num(x)} USDT`;
const signed = (x) => `${x > 0 ? "+" : ""}${num(x)}`;
const sideTag = (side) => h("span", { class: "side" }, (side === "LONG" ? "▲ " : "▼ ") + side);
const badge = (v) => h("span", { class: "badge" + (v.recommended ? " ok" : "") },
  v.recommended ? "✓ Recommended (paper trading only)" : "✕ Not recommended");
const coinName = (symbol) => symbol.endsWith("USDT") ? [symbol.slice(0, -4), h("small", {}, "USDT")] : symbol;
const checkList = (checks) => h("ul", { class: "checks one" }, checks.map((c) =>
  h("li", {}, h("span", { class: "mark" + (c.ok ? "" : " fail") }, c.ok ? "✓ Pass" : "✕ Fail"), c.name)));

// The text beside the bar always gives the same numbers, so screen readers can skip the bar.
const meter = (passed, total) => h("div", { class: "meter", "aria-hidden": "true" },
  Array.from({ length: total }, (_, i) => h("i", { class: i < passed ? "on" : "" })));

function levels(x, estimated) {
  const cell = (cls, label, value, result) => h("div", { class: cls },
    h("span", {}, label), h("strong", {}, price(value)), result && h("em", {}, result));
  return h("div", {},
    h("div", { class: "levels" },
      cell("", "Stop-loss", x.stop, signed(-x.planned_loss)),
      cell("mid", "Entry", x.entry),
      cell("", "Take-profit", x.target, signed(x.target_profit))),
    h("p", { class: "level-note" }, (estimated ? "Prices are estimates. " : "")
      + "Estimated loss or profit in USDT (fake balance). Includes fees and slippage, but not funding or price gaps."));
}

function newsBox(n) {
  const rating = n.news_rating === null ? "No rating" : `News rating ${n.news_rating}/100`;
  return h("div", { class: "says" },
    h("strong", {}, `Gemini news check: ${n.verdict}`),
    h("p", { class: "small" }, `${rating} (an opinion, not a chance of winning)`),
    h("p", {}, n.reason),
    n.headlines.length > 0 && more(`Headlines used (${n.headlines.length})`, h("ul", {}, n.headlines.map((x) =>
      h("li", {}, x.link.startsWith("https://")
        ? h("a", { href: x.link, target: "_blank", rel: "noopener noreferrer" }, x.title) : x.title,
      h("span", { class: "small" }, ` ${x.source}, ${when(x.time)}`))))));
}

function verdictBox(v) {
  const failed = v.checks.filter((c) => !c.ok).length;
  return h("div", { class: "verdict" },
    h("div", { class: "verdict-row" }, badge(v), h("strong", {}, v.passed === null ? "Not checked" : `${v.passed} of ${v.total} checks`)),
    v.passed !== null && meter(v.passed, v.total),
    !failed && h("p", { class: "small" }, v.why),
    v.checks.length > 0 && more(failed ? `See what failed (${failed})` : "See all the checks",
      checkList([...v.checks].sort((a, b) => a.ok - b.ok))));
}

function cardHead(x, label, alt) {
  return h("div", { class: "coin-head" },
    h("div", { class: "coin-title" },
      h("span", { class: "rank" + (alt ? " alt" : ""), "aria-label": `Rank ${x.rank}` }, String(x.rank)),
      h("div", {}, h("h3", { class: "coin-name" }, coinName(x.symbol)), h("p", { class: "label" }, label))),
    sideTag(x.side));
}

function watchNote(coin) {
  const where = coin.distance_pct <= 0 ? "The price was past this level during the scan, but a candle must still close there."
    : `The price was ${pct(coin.distance_pct, 2)} away during the scan.`;
  return notice("warn", "No signal yet.", `It needs a 4h close ${coin.side === "LONG" ? "above" : "below"} `
    + `${price(coin.entry)} and must pass every other rule. ${where}`);
}

function coinDetails(coin) {
  const watch = coin.kind === "watch", p = coin.score_parts, problems = coin.number_problems;
  const rows = [["Position value", num(coin.notional, 0) + " USDT"],
    ["Ranking score", coin.score === null ? "None until there's a signal" : `${coin.score}/100`]];
  if (p) {
    rows.push(["- Signal strength now", `${num(p.strength, 1)} of 50`], ["- This coin's past results", `${num(p.history, 1)} of 30`],
      ["- Low trading costs", `${num(p.cost, 1)} of 20`]);
  }
  if (!watch) {
    rows.push(["Past trades", String(coin.past_trades)],
      ["Past average", coin.past_avg_r === null ? "none" : `${coin.past_avg_r} R`],
      ["Latest funding", pct(coin.funding_rate, 4)],
      ["Open interest (info only)", coin.open_interest_usdt ? num(coin.open_interest_usdt / 1e6, 1) + "M USDT" : "none"],
      ["Exit by", when(coin.exit_by)]);
  }
  rows.push(["Spread", `${coin.spread_bps} bps`]);
  return more("More details", h("div", { class: "inside" }, pairs(rows),
    problems && problems.length === 0 && h("p", { class: "small" }, "✓ Python's number check: OK"),
    coin.news ? !warnNews(coin) && newsBox(coin.news) : h("p", { class: "small" }, "No news check for this coin.")));
}

const warnNews = (coin) => coin.news && ["CAUTION", "AVOID"].includes(coin.news.verdict);

function coinCard(coin) {
  const problems = coin.number_problems, watch = coin.kind === "watch";
  return h("article", { class: "card coin" + (coin.tradeable && coin.rank === 1 ? " best" : "") },
    cardHead(coin, coin.label),
    verdictBox(coin.verdict),
    // Problems and news warnings always stay visible.
    problems && problems.length > 0 && notice("bad", "Number check found a problem:", problems.join("; ")),
    watch && watchNote(coin),
    levels(coin, watch),
    pairs([["Strategy's backtest average", usdt(coin.backtest_average) + " per trade"]]),
    warnNews(coin) && newsBox(coin.news),
    coin.opinion && h("div", { class: "says" },
      h("strong", {}, `Gemini's opinion: ${coin.opinion.opinion}`), h("p", {}, coin.opinion.reason)),
    coinDetails(coin));
}

function geminiCard(p) {
  return h("article", { class: "card coin" },
    cardHead(p, "Gemini's untested idea", true),
    verdictBox(p.verdict),
    levels(p, false),
    h("div", { class: "says" }, h("strong", {}, "Gemini's reason"), h("p", {}, p.reason)),
    more("More details", h("div", { class: "inside" }, pairs([
      ["Position value", num(p.notional, 0) + " USDT"],
      ["Gemini's own score (not a chance of winning)", `${p.opinion_score}/100`],
      ["Candles checked", p.intervals.join(", ")]]))));
}

function allIdeas(s) {
  return [...(s.scan ? s.scan.coins : []).map((c) => ({ source: "Python", c })),
    ...(s.gemini ? s.gemini.picks : []).map((c) => ({ source: "Gemini", c }))];
}

function compareCard(s) {
  const ideas = allIdeas(s);
  if (!ideas.length) return null;
  const good = ideas.filter((x) => x.c.verdict.recommended).length;
  return h("section", { class: "card" },
    h("h2", {}, good ? `${good} of ${ideas.length} coins recommended (paper trading only)`
      : "No coins are recommended"),
    h("p", { class: "small" }, "A coin must pass every check and be one of Python's current paper-trade signals. "
      + "The number of checks passed isn't a chance of winning."),
    h("ul", { class: "compare" }, ideas.map(({ source, c }) => h("li", {},
      h("div", { class: "who" },
        h("span", { class: "rank" + (source === "Gemini" ? " alt" : ""), "aria-label": `${source} rank ${c.rank}` }, String(c.rank)),
        h("div", {}, h("strong", {}, c.symbol), h("span", { class: "small" }, `Chosen by ${source}`))),
      h("div", { class: "direction" }, sideTag(c.side)),
      h("div", { class: "checks-cell" },
        h("span", { class: "label" }, c.verdict.passed === null ? "Not checked" : `${c.verdict.passed} of ${c.verdict.total} checks`),
        c.verdict.passed !== null && meter(c.verdict.passed, c.verdict.total)),
      h("div", { class: "opinion" }, h("span", { class: "small" }, source === "Gemini" ? "Gemini's own idea" : "Gemini's opinion"),
        source === "Python" && h("strong", {}, c.opinion ? c.opinion.opinion : "Not available")),
      h("div", { class: "result" }, badge(c.verdict))))),
    s.scan.opinion_error && notice("", "Gemini's opinion isn't available:", s.scan.opinion_error));
}

function sectionHead(title, text, tag) {
  return h("div", { class: "section-head" },
    h("div", {}, h("h2", {}, title), h("p", { class: "small" }, text)), tag && h("span", { class: "tag" }, tag));
}

function renderPython(r) {
  const info = `Chosen using fixed rules. Scanned at ${clock(r.scanned_at)}`
    + (r.coins_checked ? `, ${r.coins_checked} coins checked` : "") + (r.params ? `, ${r.params.kind} strategy.` : ".");
  const out = [sectionHead("Python's 3 coins", info,
    r.coins.length && !r.usable ? "Research only: don't trade these" : null)];
  if (r.coins.some((c) => c.kind === "setup") && !r.reviewed) out.push(notice("", "Not reviewed.", "This scan has no news check yet."));
  if (r.review_error && r.coins.some((c) => c.kind === "setup")) out.push(notice("", "Gemini news check:", r.review_error));
  out.push(r.coins.length ? h("div", { class: "coins" }, r.coins.map(coinCard))
    : h("div", { class: "card" }, h("h3", {}, "No coins found"),
      h("p", { class: "label" }, "No coins passed the checks needed to be shown.")));
  return out;
}

function renderGemini(g) {
  const head = (text, tag) => sectionHead("Gemini's 3 ideas", text, tag);
  if (!g) {
    return [head("Gemini makes its own choices without seeing Python's."),
      notice("", "No ideas for this scan.", "Press the button above to run both scanners.")];
  }
  if (g.error) {
    return [head(`Finished at ${clock(g.scanned_at)}.`),
      notice("bad", "Gemini has no ideas for this scan.", `${g.error} Python's results aren't affected.`)];
  }
  return [
    head(`Chosen without seeing Python's coins. Finished at ${clock(g.scanned_at)}, ${g.coins_checked.length} coins `
      + `checked in detail, ${g.model}. Python checks the numbers, but can't tell if Gemini's reasons are right.`,
    "Untested: don't trade these"),
    g.expired && notice("bad", "Old ideas.", "These are more than 30 minutes old, so the prices may have changed."),
    h("div", { class: "coins" }, g.picks.map(geminiCard)),
  ];
}

function helpCard() {
  const item = (title, text) => h("p", {}, h("strong", {}, title + ": "), text);
  return h("details", { class: "card explain" }, h("summary", {}, "How to read these results"),
    h("div", { class: "inside" },
      item("Checks", "Python runs the same checks on every coin. All of them must pass, and the coin must be one of "
        + "Python's current paper-trade signals. Some checks matter more than others."),
      item("Gemini's opinion", "an untested view that can be wrong or change quickly. It can't change the result."),
      item("Python's rank", "coins with a signal come first, in score order. Next are similar coins that were left out, "
        + "then coins closest to a signal."),
      item("Ranking score", "up to 50 points for signal strength, 30 for the coin's past results and 20 for low "
        + "trading costs. It only compares coins: 60/100 isn't a 60% chance of winning. You can't compare it with "
        + "Gemini's own score."),
      item("Stop and target", "the estimated loss or profit if either price is hit. Trades can also close at the 7-day limit."),
      item("Backtest average", "the average result of all the simulated trades, adjusted to this trade's planned loss. "
        + "It's the same strategy average for every coin, not a forecast. Below zero means a loss.")));
}

function renderAll(s) {
  if (s.running) return [notice("", "Scanning.", "The results will appear here when the scan finishes.")];
  if (s.failure) {
    return [notice("bad", "The last scan didn't finish.", "Don't use any older signal."),
      more("Show details", h("pre", {}, s.failure))];
  }
  const r = s.scan;
  if (!r) return [notice("", "No results yet.", "Press the button above to start a scan.")];
  // Gemini's scan doesn't run after a data error, so don't show an empty Gemini section.
  if (r.status === "DATA ERROR") return [notice("bad", "Don't use any earlier signal.", r.message)];
  const skipped = [...Object.entries(r.removed), ...Object.entries(r.errors).map(([k, v]) => [k, "Data error: " + v])];
  return [compareCard(s), ...renderPython(r), ...renderGemini(s.gemini), helpCard(),
    skipped.length > 0 && h("details", { class: "card explain" },
      h("summary", {}, `Coins removed or with data errors (${skipped.length})`), table(["Coin", "Reason"], skipped))];
}

// ---------- Charts ----------
function showTip(value, label, x, y) {
  const tip = $("tip");
  tip.replaceChildren(h("strong", {}, value), label);
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 12, innerWidth - box.width - 8)) + "px";
  tip.style.top = Math.max(8, y - box.height - 12) + "px";
}
const hideTip = () => { $("tip").hidden = true; };

function ticks(min, max) {
  const raw = (max - min) / 4 || 1;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((x) => x >= raw);
  const out = [];
  for (let i = Math.floor(min / step); i <= Math.ceil(max / step); i++) out.push(i * step);
  return out;
}

function frame(host, values, label, format) {
  const W = Math.max(host.clientWidth, 260), H = 260, m = { l: 52, r: 58, t: 14, b: 30 };
  const t = ticks(Math.min(0, ...values), Math.max(0, ...values));
  const lo = t[0], hi = t[t.length - 1];
  const y = (v) => m.t + ((hi - v) / (hi - lo)) * (H - m.t - m.b);
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "group", "aria-label": label });
  for (const v of t) {
    root.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: Math.abs(v) < 1e-12 ? "zero" : "grid" }),
      svg("text", { x: m.l - 8, y: y(v) + 4, "text-anchor": "end" }, format(Math.abs(v) < 1e-12 ? 0 : v)));
  }
  host.replaceChildren(root);
  return { W, H, m, y, root };
}

function lineChart(host, points) {
  const { W, H, m, y, root } = frame(host, points.map((p) => p[1]),
    "Fake balance after each trade. Use the left and right arrow keys to see each value.", (v) => pct(v, 1));
  const t0 = points[0][0], t1 = points[points.length - 1][0];
  const x = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * (W - m.l - m.r);
  for (let yr = new Date(t0).getUTCFullYear(); yr <= new Date(t1).getUTCFullYear(); yr++) {
    const t = Date.UTC(yr, 0, 1);
    if (t >= t0 - 864e5 && t <= t1) root.append(svg("text", { x: Math.max(x(t), m.l), y: H - 8 }, String(yr)));
  }
  root.append(svg("path", { class: "line", d: points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("") }));
  const last = points[points.length - 1];
  root.append(svg("circle", { class: "dot", r: 5, cx: x(last[0]), cy: y(last[1]) }),
    svg("text", { class: "end", x: x(last[0]) + 9, y: y(last[1]) + 4 }, pct(last[1], 1, true)));

  const cross = svg("line", { class: "cross", y1: m.t, y2: H - m.b });
  const dot = svg("circle", { class: "dot", r: 5 });
  const hover = svg("g", { visibility: "hidden" });
  hover.append(cross, dot);
  const hit = svg("rect", { class: "band", x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b });
  root.append(hover, hit);
  root.setAttribute("tabindex", "0");
  let at = points.length - 1;
  function show(i) {
    at = Math.max(0, Math.min(points.length - 1, i));
    const [t, v] = points[at], px = x(t), py = y(v);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px);
    dot.setAttribute("cx", px); dot.setAttribute("cy", py);
    hover.setAttribute("visibility", "visible");
    const box = root.getBoundingClientRect(), scale = box.width / W;
    showTip(pct(v, 2, true), `${at ? `After trade ${at}` : "Start"}, ${day(t)}`, box.left + px * scale, box.top + py * scale);
  }
  const clear = () => { hover.setAttribute("visibility", "hidden"); hideTip(); };
  hit.addEventListener("pointermove", (e) => {
    const box = root.getBoundingClientRect(), px = (e.clientX - box.left) * (W / box.width);
    let best = 0;
    points.forEach((p, i) => { if (Math.abs(x(p[0]) - px) < Math.abs(x(points[best][0]) - px)) best = i; });
    show(best);
  });
  hit.addEventListener("pointerleave", clear);
  root.addEventListener("focus", () => show(at));
  root.addEventListener("blur", clear);
  root.addEventListener("keydown", (e) => {
    const move = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: points.length - 1 }[e.key];
    if (move !== undefined) { e.preventDefault(); show(move); }
    if (e.key === "Escape") clear();
  });
}

const quarter = (start) => `Q${Math.floor((+start.slice(5, 7) - 1) / 3) + 1} ${start.slice(2, 4)}`;

function barChart(host, folds) {
  const { W, H, m, y, root } = frame(host, folds.map((f) => f.sum_r), "Result of each test period in R", (v) => `${+v.toFixed(2)}R`);
  const band = (W - m.l - m.r) / folds.length, w = Math.min(24, band - 2);
  const every = Math.ceil(46 / band);
  folds.forEach((f, i) => {
    const left = m.l + i * band, x = left + (band - w) / 2, y0 = y(0), y1 = y(f.sum_r);
    const up = f.sum_r >= 0, r = Math.min(4, Math.abs(y1 - y0), w / 2), d = up ? r : -r;
    const text = `${f.sum_r > 0 ? "+" : ""}${f.sum_r.toFixed(1)}R`;
    const label = `${quarter(f.start)}, ${f.strategy}, ${f.trades} trades`;
    const g = svg("g", { class: "col" });
    if (f.trades) {
      g.append(svg("path", { class: up ? "up" : "down",
        d: `M${x},${y0}V${y1 + d}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 + d}V${y0}Z` }));
    }
    const hit = svg("rect", { class: "band", x: left, y: m.t, width: band, height: H - m.t - m.b,
      tabindex: "0", role: "img", "aria-label": `${label}: ${text}` });
    const show = () => {
      const box = root.getBoundingClientRect(), scale = box.width / W;
      showTip(text, label, box.left + (left + band / 2) * scale, box.top + Math.min(y0, y1) * scale);
    };
    for (const e of ["pointermove", "focus"]) hit.addEventListener(e, show);
    for (const e of ["pointerleave", "blur"]) hit.addEventListener(e, hideTip);
    g.append(hit);
    root.append(g);
    if (i % every === 0) root.append(svg("text", { x: left + band / 2, y: H - 8, "text-anchor": "middle" }, quarter(f.start)));
  });
}

function drawCharts() {
  const b = state && state.backtest;
  if (!b || $("backtest").hidden) return;
  hideTip();
  if ($("equity-chart")) lineChart($("equity-chart"), b.equity);
  if ($("period-chart")) barChart($("period-chart"), b.folds);
}

// ---------- Backtest ----------
function renderBacktest(s) {
  const b = s.backtest;
  if (!b) return [notice("", "No backtest results yet.", "Run 1_update_and_backtest.bat first.")];
  const m = b.walk_forward, checks = Object.entries(b.checks), btc = b.btc_buy_and_hold;
  const passed = checks.filter((c) => c[1]).length;
  const rows = [["All trades", m], ["Same trades, double costs", b.stress], ["Final test (holdout)", b.holdout],
    ["Long trades", b.by_side && b.by_side.long], ["Short trades", b.by_side && b.by_side.short],
    ...Object.entries(b.by_strategy || {}).map(([k, v]) => [`Strategy: ${k}`, v])].filter((r) => r[1]);
  return [
    h("div", { class: "tiles" },
      tile("Past win rate", pct(m.win_rate), "Not the chance the next trade wins"),
      tile("Return after costs", pct(m.return, 2, true)),
      tile("Profit factor", num(m.profit_factor), "Below 1 means a loss"),
      tile("Biggest drop", pct(m.max_drawdown), "Measured when trades close"),
      tile("Trades", String(m.trades))),
    h("div", { class: "card" },
      h("h2", {}, `${s.approved ? "Strategy approved" : "Strategy not approved"}: ${passed} of ${checks.length} checks passed`),
      h("p", { class: "small" }, s.approved ? "Approved for paper trading only."
        : `${s.reason}. Every check must pass.`),
      h("div", { class: "wide-meter" }, meter(passed, checks.length)),
      h("ul", { class: "checks" }, checks.map(([name, ok]) =>
        h("li", {}, h("span", { class: "mark" + (ok ? "" : " fail") }, ok ? "✓ Pass" : "✕ Fail"), name)))),
    b.equity.length > 1 && h("div", { class: "card" }, h("h2", {}, "Change in the fake balance"),
      h("p", { class: "small" }, "After costs, updated when each trade closes. Drops during a trade aren't shown."),
      h("div", { class: "chart", id: "equity-chart" }),
      more("Show as a table", table(["Date", "Change"], b.equity.map(([t, v]) => [day(t), pct(v, 2, true)])))),
    b.folds.length > 0 && h("div", { class: "card" }, h("h2", {}, "Result of each test period"),
      h("p", { class: "small" }, "1R is the planned loss on one trade. The last period is shorter."),
      h("div", { class: "legend" }, h("span", {}, h("i", { class: "up" }), "Profit (above zero)"),
        h("span", {}, h("i", { class: "down" }), "Loss (below zero)")),
      h("div", { class: "chart", id: "period-chart" }),
      more("Show as a table", table(["Starts", "Strategy", "Trades", "Total R"],
        b.folds.map((f) => [f.start, f.strategy, f.trades, f.sum_r.toFixed(2)])))),
    h("div", { class: "card" }, h("h2", {}, "All results"),
      table(["Group", "Trades", "Win rate", "Average R", "Profit factor", "Return", "Biggest drop"],
        rows.map(([k, r]) => [k, r.trades, pct(r.win_rate), num(r.avg_r, 3), num(r.profit_factor),
          pct(r.return, 2, true), pct(r.max_drawdown)])),
      h("p", { class: "small" }, "Don't choose only the best-looking rows: they may just have been lucky. "
        + `Holding BTC over the same time, without leverage: return ${pct(btc.return, 0, true)}, biggest drop `
        + `${pct(btc.max_drawdown, 0)}. The strategy risks much less per trade, so the returns aren't a like-for-like comparison.`)),
  ];
}

// ---------- Previous signals ----------
function historyCard(x) {
  const about = x.approximate ? "about " : "";
  return h("article", { class: "card coin" },
    h("div", { class: "coin-head" },
      h("div", {}, h("h3", { class: "coin-name" }, coinName(x.symbol)),
        h("p", { class: "label" }, x.approved ? "Past signal (paper trading only)" : "Past signal (research only)")),
      sideTag(x.side)),
    pairs([["First seen", about + when(x.first_seen)], ["Last seen", about + when(x.last_seen)],
      ["4h candle closed", when(x.bar_close)], ["In latest scan?", x.in_latest ? "Yes" : "No"],
      ["Ranking score", x.score === null ? "none" : `${x.score}/100`]]),
    levels(x, false));
}

function renderHistory(s) {
  if (!s.history.length) {
    return [notice("", "No previous signals yet.", "When a scan finds a signal, it will be saved here.")];
  }
  return [
    sectionHead("Previous signals", `${s.history.length} shown, newest first (up to 100). Each coin is listed once per `
      + "direction and 4h candle. \"Last seen\" is the last scan where it passed. Watch-only coins aren't included."
      + (s.history.some((x) => x.approximate) ? " Times marked \"about\" were restored from older records." : "")),
    notice("warn", "These are past records, not trades to take now.",
      "Prices, estimated results and scores are from when each signal was first seen. This page doesn't show "
      + "whether the stop or target was hit."),
    h("div", { class: "coins" }, s.history.map(historyCard)),
  ];
}

// ---------- Page ----------
function update(id, data, make, after) {
  const key = JSON.stringify(data);
  if (shown[id] === key) return; // unchanged: keep open sections and keyboard focus
  shown[id] = key;
  $(id).replaceChildren(h("div", { class: "stack" }, make()));
  if (after) after();
}

function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text; // unchanged: don't make screen readers repeat it
}

const STEPS = ["Python scan and news", "Gemini's ideas", "Cross-check"];

function renderProgress(s) {
  $("progress").hidden = !s.running;
  if (!s.running) return;
  const text = s.progress.message;
  const now = text.startsWith("Cross-checking") ? 2 : text.startsWith("Gemini") ? 1 : 0;
  $("steps").replaceChildren(...STEPS.map((name, i) => h("li", { class: i < now ? "done" : i === now ? "now" : "",
    ...(i === now ? { "aria-current": "step" } : {}) }, h("span", {}, i < now ? "✓" : String(i + 1)), name)));
  // Only the coin scan has a real percentage. For the other steps, just show that it's working.
  if (text.startsWith("Checking coins")) $("bar").value = s.progress.fraction;
  else $("bar").removeAttribute("value");
  setText("progress-text", text);
}

function renderFacts(s) {
  const b = s.backtest, r = s.scan;
  $("facts").hidden = s.running;
  if (s.running) return;
  const ideas = allIdeas(s), good = ideas.filter((x) => x.c.verdict.recommended).length;
  const minutes = Math.max(0, Math.ceil((s.next_close - Date.now()) / 60000));
  const left = minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}m`;
  const checks = b ? Object.values(b.checks) : [];
  const facts = [
    ["Recommended", ideas.length ? `${good} of ${ideas.length} coins` : "No coins yet", "Paper trading only"],
    ["Strategy", s.approved ? "✓ Approved" : "✕ Not approved",
      checks.length ? `${checks.filter(Boolean).length} of ${checks.length} backtest checks passed` : "No backtest results"],
    ["Last scan", r ? clock(r.scanned_at) : "None", r && r.coins_checked ? `${r.coins_checked} coins checked` : ""],
    ["Next 4h candle closes", clock(s.next_close), `in ${left}`],
  ];
  $("facts").replaceChildren(...facts.map(([k, v, note]) =>
    h("div", {}, h("dt", {}, k), h("dd", {}, v, note && h("small", {}, note)))));
}

function headline(s) {
  if (s.running) return ["Scanning", "Python and Gemini choose their coins separately. Then all of them are checked.", "busy"];
  if (s.failure) return ["Scan failed", "There's no new result. Don't use any older signal.", "bad"];
  if (!s.scan) return ["No results yet", "Press the button to check the market.", "neutral"];
  const { status, message } = s.scan;
  if (status === "DATA ERROR") return [status, message, "bad"];
  if (s.scan.usable) return [status, message, "good"];
  if (!s.approved) {
    const failed = /^(Walk-forward|Holdout) test failed/.test(s.reason);
    return [status, (failed ? "The strategy failed its backtest." : `The strategy isn't approved: ${s.reason}.`)
      + (s.scan.coins.length ? " The coins below are for research only, so don't trade them." : ""), "neutral"];
  }
  return [status, message, "neutral"];
}

function render() {
  const s = state;
  $("scan").disabled = s.running || s.busy;
  setText("scan", s.running ? "Scanning..." : "Find the best coins now");
  const [status, message, tone] = headline(s);
  $("hero").dataset.tone = tone;
  setText("status", status);
  setText("message", message);
  setText("timing", s.running ? "This usually takes 1-3 minutes, but can take longer if Gemini is slow."
    : s.busy ? "Another scan or data update is running. The button will turn on when it finishes."
      : s.too_old ? `Signals from the last 4h candle are too old. Scan just after ${clock(s.next_close)}.`
        : "The last 4h candle closed recently, so now is a good time to scan.");
  renderProgress(s);
  renderFacts(s);
  update("results", [s.running, s.failure, s.scan, s.gemini], () => renderAll(s));
  update("history", s.history, () => renderHistory(s));
  update("backtest", [s.backtest, s.approved, s.reason], () => renderBacktest(s), drawCharts);
  $("offline").hidden = true; // only once everything has loaded without an error
}

// Hide the results if the connection fails or the page has an error.
function hideResults(status, title, text) {
  setText("offline-title", title);
  setText("offline-text", text);
  $("offline").hidden = false;
  $("scan").disabled = true;
  $("progress").hidden = true;
  $("facts").hidden = true;
  $("hero").dataset.tone = "bad";
  setText("status", status);
  setText("message", "Don't use any signal you saw earlier.");
  setText("timing", "");
  $("results").replaceChildren();
  delete shown.results;
}

async function refresh() {
  clearTimeout(timer);
  let data = null;
  try {
    const r = await fetch("/api/state", { signal: AbortSignal.timeout(15000) });
    if (!r.ok) throw new Error("HTTP " + r.status);
    data = await r.json();
  } catch (e) {
    console.error(e);
    hideResults("Not connected", "The dashboard couldn't load the results.",
      "Results are hidden because they may be out of date. Check that the 4_dashboard.bat window is open.");
  }
  if (data) {
    try {
      state = data;
      render();
    } catch (e) {
      console.error(e);
      shown = {};
      hideResults("Page error", "The results loaded, but this page couldn't show them.",
        "Results are hidden. Refresh the page. If this keeps happening, the page needs fixing.");
    }
  }
  clearTimeout(timer);
  timer = setTimeout(refresh, state && state.running ? 2000 : 10000);
}

$("scan").addEventListener("click", async () => {
  $("scan").disabled = true;
  $("scan-error").textContent = "";
  try {
    const r = await fetch("/api/scan", { method: "POST", headers: { "X-Scanner": "dashboard" } });
    if (!r.ok) $("scan-error").textContent = (await r.json()).detail || "The scan couldn't start.";
  } catch (e) {
    $("scan-error").textContent = "The scan couldn't start. Check that the dashboard window is open.";
  }
  refresh();
});

function openTab(name, focus) {
  if (!TABS.includes(name)) name = "results";
  for (const t of TABS) {
    const on = t === name;
    $(t).hidden = !on;
    $("tab-" + t).setAttribute("aria-selected", String(on));
    $("tab-" + t).tabIndex = on ? 0 : -1;
  }
  if (focus) $("tab-" + name).focus();
  history.replaceState(null, "", location.search + "#" + name);
  drawCharts();
}
TABS.forEach((t, i) => {
  $("tab-" + t).addEventListener("click", () => openTab(t));
  $("tab-" + t).addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (step) openTab(TABS[(i + step + TABS.length) % TABS.length], true);
  });
});

// For screenshots and links: add ?theme=dark to open the dark version without saving it.
const linkTheme = new URLSearchParams(location.search).get("theme");
function setTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
}
try { setTheme(linkTheme || localStorage.getItem("scanner-theme")); } catch (e) { setTheme(linkTheme); }
$("theme").addEventListener("click", () => {
  const next = getComputedStyle(document.documentElement).colorScheme === "dark" ? "light" : "dark";
  setTheme(next);
  try { localStorage.setItem("scanner-theme", next); } catch (e) { /* storage is optional */ }
});

let resizing = null;
addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(drawCharts, 150); });
addEventListener("scroll", hideTip, { passive: true });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
openTab(location.hash.slice(1));
refresh();
