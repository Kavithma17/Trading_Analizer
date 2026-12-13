"use strict";
// Everything goes on the page as plain text (never as HTML), because headlines and
// Gemini's replies are untrusted.

const $ = (id) => document.getElementById(id);
const TABS = ["results", "history"];
let state = null;
let shown = {};
let timer = null;

// The timeframe the next scan will use. The backtest only covers the server's default (4h).
const TF_KEY = "scanner-timeframe";
const tfInputs = () => [...document.querySelectorAll('input[name="timeframe"]')];
const chosenTf = () => (tfInputs().find((x) => x.checked) || { value: "4h" }).value;
function pickTf(value) {
  const input = tfInputs().find((x) => x.value === value);
  if (input) input.checked = true;
}

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") el.className = v; else el.setAttribute(k, v);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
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

const notice = (kind, title, text) => h("div", { class: "notice " + kind }, h("strong", {}, title), " ", text || "");
const pairs = (rows) => h("dl", { class: "pairs" }, rows.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
function table(head, rows) {
  return h("div", { class: "scroll", tabindex: "0" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((x) => h("th", { scope: "col" }, x)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((x) => h("td", {}, String(x))))))));
}
const more = (title, ...content) => h("details", {}, h("summary", {}, title), ...content);

// ---------- Results ----------
const signed = (x) => `${x > 0 ? "+" : ""}${num(x)}`;
// LONG is green and SHORT is red. The arrow and word also say it, for anyone who can't see the colour.
const sideTag = (side) => h("span", { class: "side " + (side === "LONG" ? "long" : "short") },
  (side === "LONG" ? "▲ " : "▼ ") + side);
const badge = (v) => v.recommended ? h("span", { class: "badge ok" }, "✓ Recommended") : null;
const coinName = (symbol) => symbol.endsWith("USDT") ? [symbol.slice(0, -4), h("small", {}, "USDT")] : symbol;
const checkList = (checks) => h("ul", { class: "checks one" }, checks.map((c) =>
  h("li", {}, h("span", { class: "mark" + (c.ok ? "" : " fail") }, c.ok ? "✓ Pass" : "✕ Fail"), c.name)));

// The text beside the bar always gives the same numbers, so screen readers can skip the bar.
const meter = (passed, total) => h("div", { class: "meter", "aria-hidden": "true" },
  Array.from({ length: total }, (_, i) => h("i", { class: i < passed ? "on" : "" })));

function levels(x, trail) {
  const cell = (cls, label, value, result) => h("div", { class: cls },
    h("span", {}, label), h("strong", {}, price(value)), result && h("em", {}, result));
  return h("div", {},
    h("div", { class: "levels" },
      cell("stop", trail ? "Stop (trails)" : "Stop", x.stop, signed(-x.planned_loss)),
      cell("mid", "Entry", x.entry),
      cell("target", "Target", x.target, signed(x.target_profit))));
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

// The checks, folded away: one short line, with the full list inside.
function checksLine(v) {
  if (v.passed === null) return h("p", { class: "small" }, "Checks: not available");
  return h("details", { class: "checks-line" },
    h("summary", {}, `Checks: ${v.passed} of ${v.total} passed`),
    checkList([...v.checks].sort((a, b) => a.ok - b.ok)));
}

// Short labels for Python's coins (the server's longer labels are still used by Telegram).
function coinLabel(coin) {
  if (coin.kind === "watch") return "Watch: no signal yet";
  if (coin.kind === "similar") return "Moves closely with a higher-ranked coin";
  return coin.rank === 1 ? "Best setup" : "Setup";
}

function cardHead(x, label, alt, verdict) {
  return h("div", { class: "coin-head" },
    h("div", { class: "coin-title" },
      h("span", { class: "rank" + (alt ? " alt" : ""), "aria-label": `Rank ${x.rank}` }, String(x.rank)),
      h("div", {}, h("h3", { class: "coin-name" }, coinName(x.symbol)), h("p", { class: "label" }, label))),
    h("div", { class: "head-tags" }, sideTag(x.side), verdict && badge(verdict)));
}

// One plain sentence about what the coin is waiting for.
function watchNote(coin, tf) {
  const dir = coin.side === "LONG" ? "above" : "below";
  return h("p", { class: "status-line" }, coin.distance_pct <= 0
    ? `Price is past ${price(coin.entry)}. Waiting for the ${tf} candle to close ${dir} it.`
    : `Waiting for a ${tf} close ${dir} ${price(coin.entry)} (${pct(coin.distance_pct, 1)} away).`);
}

const OPINION = { AGREE: "Gemini agrees", DISAGREE: "Gemini disagrees", UNSURE: "Gemini is unsure" };
function opinionLine(o) {
  return h("div", { class: "opinion-line" },
    h("strong", { class: "op " + o.opinion.toLowerCase() }, OPINION[o.opinion] || `Gemini: ${o.opinion}`),
    h("p", { class: "small" }, o.reason));
}

const warnNews = (coin) => coin.news && ["CAUTION", "AVOID"].includes(coin.news.verdict);

function coinCard(coin, tf, trail) {
  const problems = coin.number_problems, watch = coin.kind === "watch";
  const side = coin.side === "LONG" ? " long" : " short";
  return h("article", { class: "card coin" + side + (coin.tradeable && coin.rank === 1 ? " best" : "") },
    cardHead(coin, coinLabel(coin), false, coin.verdict),
    watch && watchNote(coin, tf),
    levels(coin, trail),
    // Problems and news warnings always stay visible.
    problems && problems.length > 0 && notice("bad", "Number check found a problem:", problems.join("; ")),
    warnNews(coin) && newsBox(coin.news),
    coin.opinion && opinionLine(coin.opinion),
    checksLine(coin.verdict));
}

function geminiCard(p) {
  return h("article", { class: "card coin " + (p.side === "LONG" ? "long" : "short") },
    cardHead(p, "Gemini's idea", true, p.verdict),
    levels(p),
    h("div", { class: "opinion-line" }, h("strong", {}, "Gemini's reason"), h("p", { class: "small" }, p.reason)),
    checksLine(p.verdict),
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
    h("h2", {}, good ? `${good} of ${ideas.length} coins recommended` : `${ideas.length} coins checked`),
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
  const info = `Chosen using fixed rules on ${r.timeframe} candles. Scanned at ${clock(r.scanned_at)}`
    + (r.coins_checked ? `, ${r.coins_checked} coins checked` : "") + (r.params ? `, ${r.params.kind} strategy.` : ".");
  const out = [sectionHead("Python's 3 coins", info)];
  if (r.coins.some((c) => c.kind === "setup") && !r.reviewed) out.push(notice("", "Not reviewed.", "This scan has no news check yet."));
  if (r.review_error && r.coins.some((c) => c.kind === "setup")) out.push(notice("", "Gemini news check:", r.review_error));
  out.push(r.coins.length ? h("div", { class: "coins" }, r.coins.map((c) => coinCard(c, r.timeframe, r.params && r.params.trail)))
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
      + `checked in detail, ${g.model}. Python checks the numbers, but can't tell if Gemini's reasons are right.`),
    g.expired && notice("bad", "Old ideas.", "These are more than 30 minutes old, so the prices may have changed."),
    h("p", { class: "small" }, "Gemini looks at 1h, 4h and 1d candles whichever timeframe you pick. "
      + "Python checks its ideas on the scan's timeframe."),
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

// ---------- Previous signals ----------
function historyCard(x) {
  const about = x.approximate ? "about " : "";
  return h("article", { class: "card coin" },
    h("div", { class: "coin-head" },
      h("div", {}, h("h3", { class: "coin-name" }, coinName(x.symbol)),
        h("p", { class: "label" }, "Past signal")),
      sideTag(x.side)),
    pairs([["First seen", about + when(x.first_seen)], ["Last seen", about + when(x.last_seen)],
      [`${x.timeframe} candle closed`, when(x.bar_close)], ["In latest scan?", x.in_latest ? "Yes" : "No"],
      ["Ranking score", x.score === null ? "none" : `${x.score}/100`]]),
    levels(x));
}

function renderHistory(s) {
  if (!s.history.length) {
    return [notice("", "No previous signals yet.", "When a scan finds a signal, it will be saved here.")];
  }
  return [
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
  const r = s.scan;
  $("facts").hidden = s.running;
  if (s.running) return;
  const tf = chosenTf(), t = s.timing[tf];
  const minutes = Math.max(0, Math.ceil((t.next_close - Date.now()) / 60000));
  const left = minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}m`;
  const facts = [
    ["Last scan", r ? clock(r.scanned_at) : "None",
      r ? [r.timeframe + " candles", r.coins_checked ? `${r.coins_checked} coins checked` : ""].filter(Boolean).join(", ") : ""],
    [`Next ${tf} candle closes`, clock(t.next_close), `in ${left}`],
  ];
  $("facts").replaceChildren(...facts.map(([k, v, note]) =>
    h("div", {}, h("dt", {}, k), h("dd", {}, v, note && h("small", {}, note)))));
}

// Colour of the top box. Any problem is also explained in the results below.
function tone(s) {
  if (s.running) return "busy";
  if (s.failure || (s.scan && s.scan.status === "DATA ERROR")) return "bad";
  return s.scan && s.scan.usable ? "good" : "neutral";
}

function render() {
  const s = state;
  $("scan").disabled = s.running || s.busy;
  // While a scan runs, show and lock the timeframe it's using.
  if (s.running && s.scan_timeframe) pickTf(s.scan_timeframe);
  tfInputs().forEach((x) => { x.disabled = s.running; });
  const tf = chosenTf(), t = s.timing[tf];
  setText("scan", s.running ? `Scanning ${s.scan_timeframe || tf} candles...` : `Find the best coins now (${tf})`);
  $("hero").dataset.tone = tone(s);
  setText("timing", s.running ? "This usually takes 1-3 minutes, but can take longer if Gemini is slow."
    : s.busy ? "Another scan or data update is running. The button will turn on when it finishes."
      : (t.too_old ? `Signals from the last ${tf} candle are too old. Scan just after ${clock(t.next_close)}.`
          : `The last ${tf} candle closed recently, so now is a good time to scan.`));
  renderProgress(s);
  renderFacts(s);
  update("results", [s.running, s.failure, s.scan, s.gemini], () => renderAll(s));
  update("history", s.history, () => renderHistory(s));
  $("offline").hidden = true; // only once everything has loaded without an error
}

// Hide the results if the connection fails or the page has an error.
function hideResults(title, text) {
  setText("offline-title", title);
  setText("offline-text", text);
  $("offline").hidden = false;
  $("scan").disabled = true;
  $("progress").hidden = true;
  $("facts").hidden = true;
  $("hero").dataset.tone = "bad";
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
    hideResults("The dashboard couldn't load the results.",
      "Results are hidden because they may be out of date. Check that the 4_dashboard.bat window is open.");
  }
  if (data) {
    try {
      state = data;
      render();
    } catch (e) {
      console.error(e);
      shown = {};
      hideResults("The results loaded, but this page couldn't show them.",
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
    const r = await fetch("/api/scan?timeframe=" + encodeURIComponent(chosenTf()),
      { method: "POST", headers: { "X-Scanner": "dashboard" } });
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
}
TABS.forEach((t, i) => {
  $("tab-" + t).addEventListener("click", () => openTab(t));
  $("tab-" + t).addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (step) openTab(TABS[(i + step + TABS.length) % TABS.length], true);
  });
});

try { pickTf(localStorage.getItem(TF_KEY)); } catch (e) { /* storage is optional */ }
tfInputs().forEach((x) => x.addEventListener("change", () => {
  try { localStorage.setItem(TF_KEY, chosenTf()); } catch (e) { /* storage is optional */ }
  if (state) render();
}));

document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
openTab(location.hash.slice(1));
refresh();
