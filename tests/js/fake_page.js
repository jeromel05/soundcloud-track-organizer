// Runs the script of a built report page on a stub DOM, served by a fake sctag server, then clicks on genre chips.
// Usage: node fake_page.js page.js scenario.json, with scenario {steps, delays, fail}:
//   steps   ["open", idx], ["genre", name], ["wait"] (until every save is answered), ["reload"]
//           or ["eval", expression]
//   delays  answer time (ms) of the 1st, 2nd... save; fail: numbers of the saves that fail (from 0)
// Prints {labels, sent, most, drawer, mine, alerts, reloads, values} as JSON; values: result of each eval.
const fs = require("fs");
const vm = require("vm");

const { steps, delays = [], fail = [] } = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const elements = {}; // selector -> element
const labels = {};
const sent = [];
const alerts = [];
const values = [];
const reloads = []; // number of saved labels at each reload
let waiting = 0, most = 0;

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
const reply = (body) => ({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(body)) });

async function fetch(url, opts = {}) {
  if (url === "/api/refresh") return reply({ state: "idle" });
  if (url !== "/api/labels") throw new Error(`unexpected ${url}`);
  if (opts.method !== "POST") return reply(labels);
  const { id, ...entry } = JSON.parse(opts.body), n = sent.length;
  sent.push(entry);
  most = Math.max(most, ++waiting);
  await sleep(delays[n] ?? 1);
  waiting--;
  if (fail.includes(n)) throw new Error("connection lost");
  labels[id] = { ...labels[id], ...entry };
  return reply(labels);
}

const store = { getItem: () => null, setItem() {}, removeItem() {} };
const ctx = vm.createContext({
  fetch, setTimeout, clearTimeout, console, localStorage: store, sessionStorage: store,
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
    if (step === "genre") {
      const chip = { dataset: { n: arg }, parentElement: { dataset: { act: "genre" } } };
      find("#drawer").handlers.click({ target: { closest: () => chip } });
    }
  }
  const mine = vm.runInContext("T.map(t => t.my_genres)", ctx);
  console.log(JSON.stringify({ labels, sent, most, drawer: find("#drawer").dataset.i, mine, alerts, reloads, values }));
})();
