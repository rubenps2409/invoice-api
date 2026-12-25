// The only place that talks to the server. Same origin, so there is no CORS to configure.

import { text } from "./strings.js";
import { waitText } from "./format.js";

const TOKEN_KEY = "invoice-api.token";
// A request that takes longer than this is probably waiting for the server to wake up.
const SLOW_AFTER_MS = 2500;
const TIMEOUT_MS = 120_000;

class ApiError extends Error {
  constructor(status, detail, retryAfter = null, code = null) {
    super(detail);
    this.status = status;
    this.code = code; // stable, unlike the wording of `detail`
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

// The token lives in sessionStorage: it disappears with the tab. Storage can be blocked,
// so every access is guarded and the page also works with the token in memory only.
let memoryToken = null;
export const session = {
  // Goes up when a session ends. What was asked in one session is of no use to the next one, which
  // may be somebody else's.
  number: 0,
  get token() {
    try {
      return sessionStorage.getItem(TOKEN_KEY) ?? memoryToken;
    } catch {
      return memoryToken;
    }
  },
  save(token) {
    memoryToken = token;
    try {
      sessionStorage.setItem(TOKEN_KEY, token);
    } catch {
      /* in-memory only */
    }
  },
  clear() {
    this.number += 1;
    memoryToken = null;
    try {
      sessionStorage.removeItem(TOKEN_KEY);
    } catch {
      /* nothing to clear */
    }
  },
};

let onUnauthorized = () => {};
let onSlowChange = () => {};
let slowRequests = 0;

export function setUnauthorizedHandler(handler) {
  onUnauthorized = handler;
}

export function setSlowHandler(handler) {
  onSlowChange = handler;
}

function describe(body, status) {
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    // Pydantic validation errors: [{loc: ["body", "email"], msg: "..."}]
    const first = detail[0];
    const field = Array.isArray(first.loc) ? first.loc.filter((p) => p !== "body").join(".") : "";
    return field ? `${field}: ${first.msg}` : String(first.msg);
  }
  return status >= 500 ? text.errors.generic : `HTTP ${status}`;
}

// The answer to a question of a session that has ended is thrown away, whatever it says.
function ensureSameSession(number) {
  if (session.number !== number) throw new ApiError(401, text.auth.expired);
}

async function readJson(response) {
  try {
    return await response.json();
  } catch {
    return null; // no body (204), or not JSON
  }
}

// One call to the API: the response if it went well, or else an ApiError.
async function send(method, path, { query, headers = {}, body, auth = true, signal } = {}) {
  const url = new URL(`/api/v1${path}`, window.location.origin);
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, value);
  }
  const asked = session.number;
  const token = auth ? session.token : null;
  if (token) headers.Authorization = `Bearer ${token}`;

  let response;
  try {
    response = await fetch(url, { method, headers, body, signal });
  } catch {
    throw new ApiError(0, navigator.onLine === false ? text.errors.offline : text.errors.network);
  }
  if (token) ensureSameSession(asked);
  if (response.ok) return response;

  const payload = await readJson(response);
  if (response.status === 401 && token) {
    session.clear();
    onUnauthorized();
  }
  const seconds = Number(response.headers.get("Retry-After"));
  const retryAfter = Number.isFinite(seconds) && seconds > 0 ? seconds : null;
  throw new ApiError(response.status, describe(payload, response.status), retryAfter, payload?.code);
}

export async function request(method, path, { json, form, file, query, auth = true, withTotal = false, withMeta = false } = {}) {
  const headers = { Accept: "application/json" };
  let body;
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  } else if (form !== undefined) {
    body = new URLSearchParams(form);
  } else if (file !== undefined) {
    // multipart: the browser sets the Content-Type, with its boundary
    body = new FormData();
    body.append("file", file, file.name);
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let slow = false;
  const slowTimer = setTimeout(() => {
    slow = true;
    slowRequests += 1;
    onSlowChange(true);
  }, SLOW_AFTER_MS);

  const asked = session.number;
  try {
    const response = await send(method, path, { query, headers, body, auth, signal: controller.signal });
    const payload = await readJson(response);
    if (auth) ensureSameSession(asked);
    if (withMeta) return { data: payload, status: response.status };
    if (withTotal) {
      // A list endpoint tells how many items match, whatever the page.
      const total = Number(response.headers.get("X-Total-Count"));
      return { items: payload, total: Number.isFinite(total) ? total : payload.length, next: response.headers.get("X-Next-Cursor") };
    }
    return payload;
  } finally {
    clearTimeout(timeout);
    clearTimeout(slowTimer);
    if (slow) {
      slowRequests -= 1;
      if (slowRequests === 0) onSlowChange(false);
    }
  }
}

// Fetches a file with the session's token and hands it to the browser as a download. A plain
// link cannot do it: the token travels in a header, not in the address.
export async function download(path, { query, filename }) {
  const response = await send("GET", path, { query });
  const blob = await response.blob();
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

// Reads every page of a list endpoint (the API caps a page at 100 items).
export async function listAll(path, query = {}) {
  const items = [];
  let after = null;
  for (let page = 0; page < 50; page += 1) {
    const { items: found, next } = await request("GET", path, { query: { ...query, after, limit: 100 }, withTotal: true });
    items.push(...found);
    if (!next) break;
    after = next;
  }
  return items;
}

// The sentence for an error of the API: a translation of its code, or else what the server said.
export function messageFor({ code, detail }) {
  if (code && Object.hasOwn(text.errorCodes, code)) return text.errorCodes[code];
  const sentence = detail || text.errors.generic;
  return /[.!?]$/.test(sentence) ? sentence : `${sentence}.`;
}

// A message a person can act on, for an error thrown by `request`.
export function explain(error, { action } = {}) {
  if (!(error instanceof ApiError)) return text.errors.generic;
  const translated = error.code && Object.hasOwn(text.errorCodes, error.code);
  const prefix = !translated && action === "extract" && error.status === 422 ? `${text.errors.extraction422} ` : "";
  const retry = error.retryAfter ? ` ${text.errors.tryAgainIn(waitText(error.retryAfter))}` : "";
  return `${prefix}${messageFor(error)}${retry}`;
}
