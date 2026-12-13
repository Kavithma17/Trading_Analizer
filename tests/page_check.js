"use strict";
// Runs web/app.js with a small fake page. Reads {name: state} as JSON from stdin, and prints
// {name: {status, tone, offline, text, errors}}. It finds code errors, not layout problems.
const fs = require("fs");
const path = require("path");
const vm = require("vm");

class El {
  constructor(tag) {
    Object.assign(this, { tag, children: [], attrs: {}, dataset: {}, style: {}, hidden: false, className: "",
      clientWidth: 800, listeners: {} });
  }
  append(...c) {
    for (const x of c) if (x === undefined || x === null || Array.isArray(x)) throw new Error("bad child: " + String(x));
    this.children.push(...c);
  }
  replaceChildren(...c) { this.children = []; this.append(...c); }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.ids[v] = this; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, f) { this.listeners[k] = f; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 260 }; }
  focus() {}
  get textContent() { return this.children.map((c) => c instanceof El ? c.textContent : String(c)).join(" "); }
  set textContent(v) { this.children = [String(v)]; }
}

async function run(state, tab) {
  const ids = {}, errors = [];
  El.prototype.ids = ids;
  const html = fs.readFileSync(path.join(__dirname, "../web/index.html"), "utf8");
  for (const m of html.matchAll(/id="([^"]+)"/g)) ids[m[1]] = new El("div");
  const make = (tag) => new El(tag);
  const radios = [...html.matchAll(/name="timeframe" value="([^"]+)"( checked)?/g)].map((m) =>
    Object.assign(make("input"), { value: m[1], checked: Boolean(m[2]), disabled: false }));
  const context = {
    document: { getElementById: (id) => ids[id] || null, createElement: make, createElementNS: (ns, tag) => make(tag),
      querySelectorAll: () => radios,
      addEventListener() {}, documentElement: make("html"), hidden: false },
    location: { hash: "#" + tab, search: "" }, history: { replaceState() {} },
    localStorage: { getItem: () => null, setItem() {} }, getComputedStyle: () => ({ colorScheme: "light" }),
    fetch: async () => ({ ok: true, json: async () => state }),
    AbortSignal, URLSearchParams, setTimeout: () => 0, clearTimeout() {}, addEventListener() {},
    innerWidth: 800, console: { error: (e) => errors.push(e && e.stack ? e.stack : String(e)) },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), context, { filename: "app.js" });
  await new Promise((r) => setTimeout(r, 30));
  const text = Object.fromEntries(["results", "history", "facts", "steps"].map((k) => [k, ids[k].textContent]));
  return { tone: ids.hero.dataset.tone, offline: !ids.offline.hidden, text, errors };
}

(async () => {
  const states = JSON.parse(fs.readFileSync(0, "utf8"));
  const out = {};
  for (const [name, s] of Object.entries(states)) out[name] = await run(s, "history");
  process.stdout.write(JSON.stringify(out));
})();
