// Browser smoke test of the web page, against a running server (no model is called).
//   BASE_URL=http://127.0.0.1:8000 CHROME_BIN=/path/to/chrome node scripts/e2e_smoke.mjs
// Drives Chrome over the DevTools protocol (Node 22+, no dependencies). Exits 1 on any failure
// or on any error in the page's console.
import { createHmac } from "node:crypto";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { launch, sleep } from "./chrome.mjs";

const BASE = process.env.BASE_URL ?? "http://127.0.0.1:8000";
const files = mkdtempSync(join(tmpdir(), "e2e-"));

const PASSWORD = "Correct-horse-9battery";
let expected = null; // the status of an answer the browser will complain about
const failures = [];
const problems = [];
const check = (name, ok, detail = "") => {
  console.log(`${ok ? "ok  " : "FAIL"} ${name}${ok ? "" : ` ${detail}`}`);
  if (!ok) failures.push(name);
};

const chrome = await launch((method, params) => {
  if (method === "Runtime.exceptionThrown") problems.push(`exception: ${params.exceptionDetails.text}`);
  if (method === "Runtime.consoleAPICalled" && params.type === "error") problems.push("console.error");
  if (method === "Log.entryAdded" && params.entry.level === "error") {
    if (expected && params.entry.text.includes(expected)) return;
    problems.push(`log: ${params.entry.text} ${params.entry.url ?? ""}`);
  }
});
const { send } = chrome;
const ev = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  return r.result.result?.value ?? r.result.exceptionDetails?.exception?.description;
};
const waitFor = async (expression, ms = 8000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await ev(expression)) return true; await sleep(150); }
  return false;
};

// The page's language menu; every label below is the English one unless it says otherwise.
const pick = (id, value) =>
  ev(`(() => { const s = document.querySelector('#${id}'); s.value = '${value}'; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
const fill = (values) =>
  ev(`(() => { for (const [id, value] of Object.entries(${JSON.stringify(values)})) { const el = document.getElementById(id); el.value = value; el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); } })()`);
// Clicks the button (or tab, or summary) with this exact text, inside `scope`.
const press = async (label, scope = "body") => {
  const find = `[...document.querySelectorAll('${scope} button, ${scope} summary, ${scope} a')].find((b) => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled)`;
  if (!(await waitFor(`!!${find}`))) throw new Error(`no button "${label}" in ${scope}`);
  await ev(`((button) => { button.focus(); button.click(); })(${find})`); // a real click does both
};
const key = (k) => ev(`document.dispatchEvent(new KeyboardEvent('keydown', {key: '${k}', bubbles: true}))`);
const seen = (selector, words) => waitFor(`document.querySelector('${selector}')?.innerText.includes(${JSON.stringify(words)})`);
const rows = (n) => waitFor(`document.querySelectorAll('#main tbody tr').length === ${n}`);

// The code an authenticator app shows (RFC 6238).
function totp(secret) {
  let bits = "";
  for (const c of secret.replace(/[^A-Z2-7]/g, "")) bits += "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0");
  const bytes = Buffer.from(bits.match(/.{8}/g).map((b) => parseInt(b, 2)));
  const step = Buffer.alloc(8);
  step.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const digest = createHmac("sha1", bytes).update(step).digest();
  const number = digest.readUInt32BE(digest[19] & 15) & 0x7fffffff;
  return String(number % 1e6).padStart(6, "0");
}

try {
  await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: `${BASE}/` });

  check("the sign-in page loads", await waitFor(`!!document.querySelector('#email')`));
  await pick("language", "en");
  check("it shows an example of what comes out", (await seen(".example", "EUR 848.00")) && (await seen(".example", "Tax 21%")));

  const email = `e2e-${Date.now()}@example.com`;
  await ev(`document.querySelectorAll('.seg')[1].click()`);
  await ev(`(() => { const f = document.querySelector('form'); f.querySelector('#email').value = '${email}'; f.querySelector('#password').value = '${PASSWORD}'; f.requestSubmit(); })()`);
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

  // --- one invoice: change it, see the change, delete it, bring it back
  const open = async (number) => { await press(number, "#main tbody"); await waitFor(`document.querySelector('dialog')?.open === true`); };
  await open("A-1");
  check("the detail dialog opens", await ev(`document.querySelector('dialog').open`));
  await fill({ "d-tags": "Office, travel" });
  await press("Save changes", "dialog");
  check("a tag added by hand shows in the list", await seen("#main tbody", "travel"));
  await open("A-1");
  await press("Change history", "dialog");
  check("the history tells what was changed", await seen("dialog .history", "office, travel"));
  await press("Delete invoice", "dialog");
  await press("Click again to delete", "dialog");
  check("a deleted invoice leaves the list", await rows(1));
  await press("Trash", "#main");
  await press("Restore", "dialog");
  check("the trash brings it back", await rows(2));
  await press("✕", "dialog");

  // --- amounts typed as in Spain, in a page in English
  const amounts = async (base, total) => {
    await open("A-1");
    await fill({ "d-base_amount": base, "d-total_amount": total });
    await press("Save changes", "dialog");
    await waitFor(`!document.querySelector('dialog')`);
  };
  await amounts("1.100,00", "1.121");
  check("an amount with a decimal comma is understood", await seen("#main tbody", "EUR 1,121.00"));
  await amounts("100", "121,00");
  check("and put back", await seen("#main tbody", "EUR 121.00"));
  check("the keyboard goes back to the invoice", await waitFor(`document.activeElement?.textContent === 'A-1'`));

  // --- the tax of an invoice by rate
  const breakdown = `[...document.querySelectorAll('dialog .tax-lines tbody tr')].map((row) => [...row.querySelectorAll('input')].map((i) => i.value).join(' ')).join('|')`;
  const addRate = async (...values) => {
    await press("Add a rate", "dialog");
    await ev(`[...document.querySelectorAll('dialog .tax-lines tbody tr:last-child input')].forEach((input, i) => { input.value = ${JSON.stringify(values)}[i]; })`);
  };
  await open("A-2");
  await addRate("15", "80.00", "12.00");
  expected = "422";
  await press("Save changes", "dialog");
  check("a breakdown that does not add up is explained", await seen("dialog [role=alert]:not([hidden])", "must add up"));
  expected = null;
  await addRate("25", "120.00", "30.00");
  await press("Save changes", "dialog");
  await waitFor(`!document.querySelector('dialog')`);
  await open("A-2");
  check("the breakdown is stored, the highest rate first", (await ev(breakdown)) === "25 120.00 30.00|15 80.00 12.00");
  await press("✕", "dialog");

  // --- the list: search, amounts, columns
  await fill({ "f-q": "A-2" });
  check("searching narrows the list", await rows(1));
  await press("Reset", "#main");
  await rows(2);
  await fill({ "f-max": "150" });
  check("a range of totals narrows the list", await rows(1));
  await press("Reset", "#main");
  await rows(2);
  await ev(`window.fetch = ((real) => (url, options) => real(url, options).then((answer) => new Promise((done) => setTimeout(() => {
    if (String(url).includes('q=A-1')) window.lateSearch = true;
    done(answer);
  }, String(url).includes('q=A-1') ? 1200 : 0))))(window.fetch)`);
  await fill({ "f-q": "A-1" });
  await sleep(500);
  await fill({ "f-q": "A-2" });
  await waitFor(`window.lateSearch`);
  await sleep(200);
  check("a late answer does not replace a newer one", (await rows(1)) && (await seen("#main tbody", "A-2")));
  await press("Reset", "#main");
  await rows(2);
  await ev(`(() => { const b = document.getElementById('sort-number'); b.focus(); b.click(); })()`);
  check("sorting keeps the keyboard on the column", (await rows(2)) && (await waitFor(`document.activeElement?.id === 'sort-number'`)));
  await send("Emulation.setEmulatedMedia", { media: "print" });
  check("a printed list has the invoice numbers and no controls", await ev(`!!document.querySelector('#main tbody .link').offsetParent && !document.querySelector('#main .btn').offsetParent`));
  await send("Emulation.setEmulatedMedia", { media: "" });
  await ev(`document.getElementById('v-category').click()`);
  check("a column can be hidden", await waitFor(`!document.querySelector('#main thead').textContent.includes('Category')`));
  await press("Duplicates", "#main");
  check("the duplicates dialog answers", await seen("dialog", "Nothing looks repeated"));
  await press("✕", "dialog");

  // --- the summary
  await ev(`location.hash = 'summary'`);
  check("the summary shows the total", await seen("#main", "363"));
  check("the chart has a column for each month", await waitFor(`document.querySelectorAll('.chart .column').length === 2`));
  await ev(`(() => { const c = document.querySelector('.chart'); c.dispatchEvent(new KeyboardEvent('keydown', {key: 'End'})); })()`);
  check("the arrow keys read the chart", await seen(".chart-tip", "242"));

  check("and the tax of each rate", (await seen(".rates", "25%")) && (await seen(".rates", "EUR 30.00")) && (await seen(".rates", "No breakdown")));

  // --- extraction, with the server's answers replaced: no model is called
  await ev(`(() => {
    const real = window.fetch;
    const invoice = (number) => ({ id: 1, number, supplier_id: ${supplier.id}, category_id: null, base_amount: '10.00', tax_amount: '2.10', tax_lines: [{ rate: '25', base_amount: '8.00', tax_amount: '2.00' }, { rate: '5', base_amount: '2.00', tax_amount: '0.10' }], withholding_amount: '0.00', total_amount: '12.10', currency: 'EUR', issue_date: '2026-11-08', due_date: null, tags: [], status: 'pending', extracted: true, needs_review: false, review_reasons: [] });
    const json = (body, status) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    window.uploads = [];
    const upload = async (file) => {
      window.uploads.push({ name: file.name, type: file.type, head: await file.slice(0, 5).text() });
      return file.name.includes('taken')
        ? json({ detail: 'x', code: 'duplicate_invoice' }, 409)
        : json(invoice(file.name.replace('.pdf', '').toUpperCase()), 201);
    };
    window.sent = [];
    const flagged = { ...invoice('X-9'), created_at: '2026-11-08T10:00:00Z', needs_review: true, review_reasons: ['scanned'] };
    window.fetch = (url, options) => {
      if (window.oneFlagged && String(url).includes('/invoices?')) return Promise.resolve(json([flagged], 200));
      if (/\\/invoices\\/1(\\/review)?$/.test(url)) {
        window.sent.push([options.method, options.body ?? null]);
        return Promise.resolve(json(flagged, 200));
      }
      if (String(url).endsWith('/invoices/extract-file')) return upload(options.body.get('file'));
      if (String(url).endsWith('/invoices/extract')) return Promise.resolve(json(invoice('X-1'), 201));
      if (String(url).endsWith('/invoices/extract-batch')) return Promise.resolve(json({ results: [
        { index: 0, status_code: 201, invoice: invoice('X-2'), replay: false, detail: null, code: null },
        { index: 1, status_code: 409, invoice: null, replay: false, detail: 'x', code: 'duplicate_invoice' } ] }, 200));
      return real(url, options);
    };
  })()`);
  await ev(`location.hash = 'extract'`);
  await waitFor(`!!document.getElementById('invoice-text')`);
  await press("Use a sample", "#main");
  await press("Extract invoice", "#main");
  check("an extraction shows its slip", await seen(".slip", "X-1"));
  check("with a row for each tax rate", (await seen(".slip", "Tax 25% on EUR 8.00")) && (await seen(".slip", "Tax 5% on EUR 2.00")));
  await press("Several invoices at once", "#main");
  await fill({ "batch-text": "one\n---\ntwo" });
  await press("Extract them all", "#main");
  check("a batch tells which ones were stored", await seen(".batch-results", "X-2"));
  check("and leaves in the box the ones that were not", await waitFor(`document.getElementById('batch-text').value === 'two'`));
  check("and why the others were not", (await seen(".batch-results", "already have an invoice")) && (await seen("#main .result", "1 of 2 stored")));

  // --- files: chosen for real, so what is checked is what the page sends
  const choose = async (...names) => {
    const { root } = (await send("DOM.getDocument")).result;
    const { nodeId } = (await send("DOM.querySelector", { nodeId: root.nodeId, selector: "#invoice-file" })).result;
    await send("DOM.setFileInputFiles", { nodeId, files: names.map((name) => join(files, name)) });
  };
  for (const name of ["one.pdf", "two.pdf", "taken.pdf"]) writeFileSync(join(files, name), "%PDF-1.4\n%%EOF\n");
  writeFileSync(join(files, "notes.pdf"), "not a PDF");
  await choose("notes.pdf");
  check("a file that is not a PDF is refused before it is sent", (await seen(".pdf-form [role=alert]", "PDF")) && (await ev(`window.uploads.length`)) === 0);
  await choose("one.pdf");
  await press("Extract from PDF", "#main");
  check("a PDF shows its slip", await seen(".slip", "ONE"));
  check("the file reaches the API whole", (await ev(`JSON.stringify(window.uploads)`)) === JSON.stringify([{ name: "one.pdf", type: "application/pdf", head: "%PDF-" }]));
  await press("Extract another", "#main .result");
  await choose("two.pdf", "taken.pdf");
  await press("Extract from PDF", "#main");
  check("several files give a list", (await seen(".batch-results", "TWO")) && (await seen(".batch-results", "already have an invoice")));

  // --- confirming an invoice after correcting it: the correction goes first
  await ev(`window.oneFlagged = true; location.hash = 'invoices'`);
  await rows(1);
  await open("X-9");
  await fill({ "d-number": "X-10" });
  await press("It is right", "dialog");
  await waitFor(`!document.querySelector('dialog')`);
  check("confirming keeps what was typed", (await ev(`JSON.stringify(window.sent)`)) === JSON.stringify([["PATCH", '{"number":"X-10"}'], ["POST", null]]));
  await ev(`window.oneFlagged = false`);

  // --- suppliers: saving one leaves the others as they are being typed
  await post("/suppliers", { name: "Second" });
  await ev(`location.hash = 'suppliers'`);
  await rows(2);
  await ev(`document.querySelector('#main tbody tr:first-child input').value = 'half typed'`);
  await ev(`document.querySelector('#main tbody tr:last-child input').value = 'Second one'`);
  await ev(`document.querySelector('#main tbody tr:last-child button').click()`);
  check("a supplier is saved", await seen("#main .info", "Second one"));
  await fill({ "supplier-name": "Third" });
  await press("Add", "#main");
  await rows(3);
  check("and the other rows keep what was being typed", (await ev(`[...document.querySelectorAll('#main tbody tr')].map((row) => row.querySelector('input').value).join('|')`)) === "half typed|Second one|Third");

  // --- keyboard, theme, languages
  await key("2");
  check("a digit goes to a section", await waitFor(`location.hash === '#invoices'`));
  await key("3");
  await waitFor(`location.hash === '#summary'`);
  await key("/");
  check("/ goes to the search box from another section", await waitFor(`document.activeElement?.id === 'f-q'`));
  await ev(`document.activeElement.blur()`);
  await key("?");
  check("? lists the shortcuts", await seen("dialog", "Keyboard shortcuts"));
  await press("✕", "dialog");
  await ev(`document.querySelector('.skip').click()`);
  check("the skip link stays in the section", await ev(`location.hash === '#invoices' && document.activeElement.tagName === 'H1'`));
  const background = () => ev(`getComputedStyle(document.body).backgroundColor`);
  await pick("theme", "light");
  const light = await background();
  await pick("theme", "dark");
  check("the theme can be chosen", light !== (await background()));
  await pick("theme", "system");
  await ev(`location.hash = 'extract'`);
  await waitFor(`!!document.getElementById('invoice-text')`);
  await fill({ "invoice-text": "not sent yet" });
  for (const [code, word] of [["es", "Extraer"], ["pt", "Extrair"], ["fr", "Extraire"], ["en", "Extract"]]) {
    await pick("language", code);
    check(`the page speaks ${code}`, await waitFor(`document.querySelector('.tabs a')?.textContent === '${word}'`));
  }

  check("a change of language keeps the text of the invoice", (await ev(`document.getElementById('invoice-text').value`)) === "not sent yet");

  // --- categories: deleting asks twice
  await post("/categories", { name: "Travel" });
  await ev(`location.hash = 'categories'`);
  await waitFor(`document.querySelectorAll('.chip').length === 2`);
  const chip = `[...document.querySelectorAll('.chip')].find((e) => e.textContent.includes('Travel'))?.querySelector('button')`;
  await ev(`${chip}.click()`);
  check("deleting a category asks first", (await ev(`${chip}.getAttribute('aria-label')`)) === "Confirm Travel");
  await ev(`${chip}.click()`);
  check("and then deletes it", await waitFor(`document.querySelectorAll('.chip').length === 1`));

  // --- a phone: nothing wider than the screen
  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 740, deviceScaleFactor: 1, mobile: true });
  for (const tab of ["extract", "invoices", "summary", "suppliers", "categories", "account"]) {
    await ev(`location.hash = '${tab}'`);
    await waitFor(`!document.querySelector('.loading')`);
    const wide = await ev(`document.documentElement.scrollWidth - window.innerWidth`);
    check(`${tab} fits a phone`, wide <= 0, `${wide}px too wide`);
  }
  await send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 900, deviceScaleFactor: 1, mobile: false });

  // --- the account: keys and the second factor
  check("the account page loads", await seen("#main", email));
  await fill({ "key-name": "smoke", "key-password": PASSWORD });
  await press("Create a key", "#main");
  check("a new API key is shown once", await waitFor(`[...document.querySelectorAll('.secret')].some((e) => e.textContent.startsWith('inv_'))`));
  await press("Set it up", "#main");
  await waitFor(`!!document.getElementById('tf-code')`);
  const secret = await ev(`document.getElementById('tf-code').closest('form').querySelector('.secret').textContent`);
  const storedToken = () => ev(`sessionStorage.getItem('invoice-api.token')`);
  const before = await storedToken();
  await fill({ "tf-new-password": PASSWORD, "tf-code": totp(secret) });
  await press("Turn it on", "#main");
  check("the second factor gives recovery codes", await waitFor(`document.querySelectorAll('.recovery li').length > 5`));
  const recovery = await ev(`document.querySelector('.recovery li').textContent`);
  const enabled = await storedToken();
  check("and a new token, so this session goes on", !!enabled && enabled !== before);
  await press("Sign out");
  await waitFor(`!!document.querySelector('#email')`);
  expected = "401"; // from here on some are asked for, and the browser logs the answers
  const statusOf = (value) => ev(`fetch('/api/v1/users/me', { headers: { Authorization: 'Bearer ${value}' } }).then((r) => r.status)`);
  let ended = 200;
  for (let i = 0; i < 20 && ended === 200; i++, await sleep(100)) ended = await statusOf(enabled);
  check("the token of the session that was signed out is refused", ended === 401);
  await fill({ email, password: PASSWORD });
  await ev(`document.querySelector('form').requestSubmit()`);
  check("signing in asks for the code", await waitFor(`document.getElementById('otp')?.offsetParent != null`));
  await fill({ otp: recovery });
  await ev(`document.querySelector('form').requestSubmit()`);
  check("a recovery code signs in", await waitFor(`!!document.querySelector('.tabs')`));

  // --- signing out with a list still on its way, and somebody else signing in
  await ev(`location.hash = 'summary'`);
  await waitFor(`!document.querySelector('.loading')`);
  await ev(`window.fetch = ((real) => {
    let late = false;
    return (url, options) => {
      if (late || !String(url).includes('/invoices?')) return real(url, options);
      late = true;
      return real(url, options).then((answer) => new Promise((done) => setTimeout(() => { window.lateAnswer = answer.status; done(answer); }, 2500)));
    };
  })(window.fetch)`);
  await ev(`location.hash = 'invoices'`);
  await sleep(300);
  await press("Sign out");
  await waitFor(`!!document.querySelector('#email')`);
  await ev(`document.querySelectorAll('.seg')[1].click()`);
  await fill({ email: `other-${email}`, password: PASSWORD });
  await ev(`document.querySelector('form').requestSubmit()`);
  check("somebody else signs in", await waitFor(`!!document.querySelector('.tabs')`));
  check("the late list arrives", await waitFor(`window.lateAnswer === 200`));
  await sleep(300);
  check("and is not shown to them", await ev(`!!document.querySelector('.tabs') && document.querySelectorAll('#main tbody tr').length === 0`) === true);

  check("no errors in the console", problems.length === 0, JSON.stringify(problems));
} catch (error) {
  failures.push(String(error));
  console.log("FAIL", error);
} finally {
  await chrome.close();
  rmSync(files, { recursive: true, force: true });
}
process.exit(failures.length ? 1 : 0);
