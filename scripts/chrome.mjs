// A headless Chrome driven over the DevTools protocol (Node 22+, no dependencies).
//   CHROME_BIN=/path/to/chrome
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.CHROME_BIN ?? "google-chrome";
const PORT = 9333;
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function pageAddress() {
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

// `send` calls a method of the protocol, `onEvent` gets what the browser tells by itself.
export async function launch(onEvent = () => {}) {
  const profile = mkdtempSync(join(tmpdir(), "chrome-"));
  const chrome = spawn(
    CHROME,
    ["--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
     "--no-first-run", "--no-sandbox", "--lang=en-US", "about:blank"],
    { stdio: "ignore" },
  );
  const ws = new WebSocket(await pageAddress());
  await new Promise((r) => (ws.onopen = r));
  let nextId = 0;
  const pending = new Map();
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
    if (d.method) onEvent(d.method, d.params);
  };
  return {
    send: (method, params = {}) =>
      new Promise((resolve) => { const id = ++nextId; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); }),
    async close() {
      chrome.kill();
      await sleep(300);
      try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may still hold files */ }
    },
  };
}
