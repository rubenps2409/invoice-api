// Browser smoke test of the web page, against a running server (no model is called).
//   BASE_URL=http://127.0.0.1:8000 CHROME_BIN=/path/to/chrome node scripts/e2e_smoke.mjs
// Drives Chrome over the DevTools protocol (Node 22+, no dependencies). Exits 1 on any failure
// or on any error in the page's console.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const BASE = process.env.BASE_URL ?? "http://127.0.0.1:8000";
const CHROME = process.env.CHROME_BIN ?? "google-chrome";
const PORT = 9333;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), "e2e-"));

const chrome = spawn(
  CHROME,
  ["--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
   "--no-first-run", "--no-sandbox", "--lang=en-US", "about:blank"],
  { stdio: "ignore" },
);

const failures = [];
const problems = [];
const check = (name, ok, detail = "") => {
  console.log(`${ok ? "ok  " : "FAIL"} ${name}${ok ? "" : ` ${detail}`}`);
  if (!ok) failures.push(name);
};

async function connect() {
  for (let i = 0; i < 60; i++) {
    try {
      const targets = await (await fetch(`http://127.0.0.1:${PORT}/json`)).json();
      const page = targets.find((t) => t.type === "page");
      if (page) return page.webSocketDebuggerUrl;
    } catch { /* not up yet */ }
    await sleep(250);
  }
  throw new Error("Chrome did not start");
}

const ws = new WebSocket(await connect());
await new Promise((r) => (ws.onopen = r));
let nextId = 0;
const pending = new Map();
ws.onmessage = (m) => {
  const d = JSON.parse(m.data);
  if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
  if (d.method === "Runtime.exceptionThrown") problems.push(`exception: ${d.params.exceptionDetails.text}`);
  if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") problems.push("console.error");
  if (d.method === "Log.entryAdded" && d.params.entry.level === "error") problems.push(`log: ${d.params.entry.text} ${d.params.entry.url ?? ""}`);
};
const send = (method, params = {}) =>
  new Promise((resolve) => { const id = ++nextId; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
const ev = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  return r.result.result?.value ?? r.result.exceptionDetails?.exception?.description;
};
const waitFor = async (expression, ms = 8000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await ev(expression)) return true; await sleep(150); }
  return false;
};

try {
  await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: `${BASE}/` });

  check("the sign-in page loads", await waitFor(`!!document.querySelector('#email')`));
  await ev(`document.querySelector('.lang-btn[lang=en]').click()`);

  const email = `e2e-${Date.now()}@example.com`;
  await ev(`document.querySelectorAll('.seg')[1].click()`);
  await ev(`(() => { const f = document.querySelector('form'); f.querySelector('#email').value = '${email}'; f.querySelector('#password').value = 'Correct-horse-9battery'; f.requestSubmit(); })()`);
  check("registering signs in", await waitFor(`!!document.querySelector('.tabs')`));
  check("the usage meter shows", await waitFor(`document.querySelector('.usage-value')?.textContent.includes('$')`));

  const token = await ev(`sessionStorage.getItem(Object.keys(sessionStorage)[0])`);
  const post = (path, body) => ev(`fetch('/api${path}', {method: 'POST', headers: {Authorization: 'Bearer ${token}', 'Content-Type': 'application/json'}, body: JSON.stringify(${JSON.stringify(body)})}).then(r => r.json())`);
  const hostile = "<img src=x onerror=window.__pwned=1>";
  const supplier = await post("/suppliers", { name: hostile });
  const category = await post("/categories", { name: "Software" });
  for (const [number, base, tax, date] of [["A-1", "100.00", "21.00", "2026-10-05"], ["A-2", "200.00", "42.00", "2026-11-07"]]) {
    await post("/invoices", { number, supplier_id: supplier.id, category_id: category.id, base_amount: base, tax_amount: tax, total_amount: (+base + +tax).toFixed(2), currency: "EUR", issue_date: date });
  }

  await ev(`location.hash = 'invoices'`);
  check("the invoices list shows both rows", await waitFor(`document.querySelectorAll('#main tbody tr').length === 2`));
  check("a hostile name is shown as text and does not run", (await ev(`document.querySelector('#main tbody').textContent.includes('<img src=x')`)) && !(await ev(`window.__pwned`)));

  await ev(`document.querySelector('#main tbody a, #main tbody button')?.click()`);
  check("the detail dialog opens", await waitFor(`document.querySelector('dialog')?.open === true`));
  await ev(`document.querySelector('dialog').close()`);

  await ev(`document.querySelector('#f-q').value = 'A-2'; document.querySelector('#f-q').dispatchEvent(new Event('input', {bubbles: true}))`);
  check("searching narrows the list", await waitFor(`document.querySelectorAll('#main tbody tr').length === 1`));

  await ev(`location.hash = 'summary'`);
  check("the summary shows the total", await waitFor(`document.getElementById('main').innerText.includes('363')`));

  await ev(`location.hash = 'account'`);
  check("the account page loads", await waitFor(`document.getElementById('main').innerText.includes('${email}')`));

  await ev(`document.querySelector('.lang-btn[lang=es]').click()`);
  check("switching language redraws the page", await waitFor(`document.querySelector('.tabs a')?.textContent === 'Extraer'`));

  check("no errors in the console", problems.length === 0, JSON.stringify(problems));
} catch (error) {
  failures.push(String(error));
  console.log("FAIL", error);
} finally {
  chrome.kill();
  await sleep(300);
  try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may still hold files */ }
}
process.exit(failures.length ? 1 : 0);
