// Runs the script of a built report page on a stub DOM, served by a fake sctag server, then clicks on genre chips.
// Usage: node fake_page.js page.js scenario.json, with scenario {steps, delays, fail, store, full}:
//   steps   ["open", idx], ["genre", name], ["wait"] (until every save is answered), ["reload"],
//           ["off"] / ["on"] (the server goes away / is back, and the page looks for it),
//           ["denied"] (something answers, but it isn't sctag serve for this address)
//           or ["eval", expression]
//   delays  answer time (ms) of the 1st, 2nd... save; fail: numbers of the saves refused (from 0);
//           store: what the browser has kept from before; full: it can't keep anything more
// Prints {labels, sent, most, drawer, mine, alerts, reloads, values, store} as JSON; values: result of each eval.
const fs = require("fs");
const vm = require("vm");

const { steps, delays = [], fail = [], store: kept = {}, full = false } = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const elements = {}; // selector -> element
const labels = {};
const sent = [];
const alerts = [];
const values = [];
const reloads = []; // number of saved labels at each reload
let waiting = 0, most = 0, off = false, denied = false;

function element() {
  const classes = new Set();
  return {
    dataset: {}, style: { setProperty() {} }, children: [], value: "", min: "40", max: "200", innerHTML: "", textContent: "", handlers: {},
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) },
    addEventListener(type, f) { this.handlers[type] = f; },
    querySelector: (s) => find(s),
    querySelectorAll: () => [],
    insertAdjacentHTML(where, html) { this.innerHTML += html; },
    getAttribute: () => null, setAttribute() {}, contains: () => false, focus() {},
  };
}
const find = (s) => (elements[s] ??= element());
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const reply = (body) => ({ ok: true, status: 200, text: async () => JSON.stringify(body) });

async function fetch(url, opts = {}) {
  if (off) throw new Error("connection lost");
  if (denied) return { ok: false, status: 403, text: async () => "open this page as ..." };
  if (url === "/api/rebuild") {
    await sleep(10);
    if (off) throw new Error("connection lost");
    return reply({ ok: true });
  }
  if (url === "/api/refresh") return reply({ state: "idle" });
  if (url === "/api/genres") return reply({ genres: [], edited: false });
  if (url !== "/api/labels") throw new Error(`unexpected ${url}`);
  if (opts.method !== "POST") return reply(labels);
  const { id, ...entry } = JSON.parse(opts.body), n = sent.length;
  sent.push(entry);
  most = Math.max(most, ++waiting);
  await sleep(delays[n] ?? 1);
  waiting--;
  if (off) throw new Error("connection lost");
  if (fail.includes(n)) return { ok: false, status: 500, text: async () => "disk full" };
  labels[id] = { ...labels[id], ...entry };
  return reply(labels);
}

const store = { getItem: (k) => kept[k] ?? null, setItem(k, v) { if (full) throw new Error("quota"); kept[k] = v; }, removeItem(k) { delete kept[k]; } };
const ctx = vm.createContext({
  fetch, setTimeout, clearTimeout, console, localStorage: store, AbortSignal,
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  document: { ...element(), documentElement: element(), querySelector: find, querySelectorAll: () => [] },
  location: { protocol: "http:", reload: () => reloads.push(Object.keys(labels).length) },
  matchMedia: () => ({ matches: false }),
  addEventListener() {},
  IntersectionObserver: class { observe() {} unobserve() {} },
});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
ctx.toast = (m) => alerts.push(m);

(async () => {
  await sleep(20); // the page loads its labels
  for (const [step, arg] of steps) {
    if (step === "open") vm.runInContext(`open(${arg}, false)`, ctx);
    if (step === "eval") values.push(vm.runInContext(arg, ctx));
    if (step === "reload") vm.runInContext("reload()", ctx);
    if (step === "wait") do await sleep(20); while (waiting);
    if (step === "off") off = true;
    if (step === "denied") denied = true;
    if (step === "on") { off = denied = false; await vm.runInContext("connect()", ctx); }
    if (step === "genre") {
      const chip = { dataset: { n: arg }, parentElement: { dataset: { act: "genre" } } };
      find("#drawer").handlers.click({ target: { closest: () => chip } });
    }
  }
  const mine = vm.runInContext("T.map(t => t.my_genres)", ctx);
  console.log(JSON.stringify({ labels, sent, most, drawer: find("#drawer").dataset.i, mine, alerts, reloads, values, store: kept }));
  process.exit(); // the page may still be waiting to look for its server
})();
