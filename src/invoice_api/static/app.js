import { h, clear, focusHeading } from "./dom.js";
import { closeDialogs } from "./dialog.js";
import { request, session, setSlowHandler, setUnauthorizedHandler } from "./api.js";
import { text, setLanguage, currentLanguage, LANGUAGES } from "./strings.js";
import { usd } from "./format.js";
import { store } from "./store.js";
import { features, loadFeatures } from "./features.js";
import { languageSwitch } from "./ui.js";
import { authView, forgotView, resetView, verifyView } from "./auth.js";
import { extractView } from "./extract.js";
import { invoicesView } from "./invoices.js";
import { summaryView } from "./summary.js";
import { suppliersView } from "./suppliers.js";
import { categoriesView } from "./categories.js";
import { accountView } from "./account.js";
import { applyTheme, themeSwitch } from "./theme.js";
import { installShortcuts, openShortcutsHelp } from "./shortcuts.js";

const root = document.getElementById("app");
const notice = document.getElementById("notice");

const views = {
  extract: extractView,
  invoices: invoicesView,
  summary: summaryView,
  suppliers: suppliersView,
  categories: categoriesView,
  account: accountView,
};
const DEFAULT_TAB = "extract";
const APP_NAME = "Invoice API";
// A session is renewed when this share of its life has passed, while the page is in use.
const RENEW_AT = 0.8;
const RENEW_RETRY_MS = 30_000;
// The links in emails: /#/verify-email?token=… and /#/reset-password?token=…
const EMAIL_LINK = /^#\/(verify-email|reset-password)\?token=([\w-]{1,200})$/;

let user = null;
let usageEls = null;
let renewTimer = null;
// Draws whatever screen is showing again, for a change of language.
let redraw = () => {};

// The server sleeps on a free plan: tell the person why the page is waiting.
let slow = false;

function drawNotice() {
  const message = navigator.onLine === false ? text.notice.offline : slow ? text.notice.waking : "";
  notice.textContent = message;
  notice.hidden = !message;
}

setSlowHandler((isSlow) => {
  slow = isSlow;
  drawNotice();
});
window.addEventListener("offline", drawNotice);
window.addEventListener("online", drawNotice);

setUnauthorizedHandler(() => signOut(text.auth.expired));

function switcher() {
  return languageSwitch(currentLanguage(), changeLanguage, LANGUAGES);
}

async function changeLanguage(code) {
  try {
    await setLanguage(code);
  } catch {
    /* its words could not be loaded: the page stays as it is */
  }
  document.documentElement.lang = currentLanguage();
  drawNotice();
  redraw();
}

function currentTab() {
  const tab = window.location.hash.slice(1);
  // hasOwn, not `in`: #constructor or #__proto__ must not pick something from Object.prototype.
  return Object.hasOwn(views, tab) ? tab : DEFAULT_TAB;
}

function go(tab) {
  if (window.location.hash.slice(1) === tab) renderPanel();
  else window.location.hash = tab;
}

async function refreshUsage() {
  if (!usageEls) return;
  try {
    const usage = await request("GET", "/usage");
    const spent = Number(usage.estimated_spent_usd);
    const budget = Number(usage.budget_usd);
    const share = budget > 0 ? Math.min(100, (spent / budget) * 100) : 0;
    usageEls.value.textContent = `${usd(usage.estimated_spent_usd)} ${text.shell.usageOf} ${usd(usage.budget_usd)}`;
    usageEls.fill.style.width = `${share}%`;
    usageEls.meter.setAttribute("aria-valuenow", String(Math.round(share)));
    usageEls.meter.classList.toggle("high", share >= 80);
    usageEls.box.title = text.shell.usageReset;
  } catch {
    /* the meter is a convenience: stay quiet if it cannot load */
  }
}

function renderPanel() {
  const tab = currentTab();
  const main = document.getElementById("main");
  if (!main) return;
  for (const link of document.querySelectorAll(".tabs a")) {
    if (link.dataset.tab === tab) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.title = `${text.shell.tabs[tab]} · ${APP_NAME}`;
  clear(main).append(views[tab](ctx));
  focusHeading(main.querySelector("h1"));
}

// --- the session ------------------------------------------------------------------------

function stopRenewing() {
  clearTimeout(renewTimer);
  renewTimer = null;
}

function keepRenewing(expiresInSeconds) {
  stopRenewing();
  if (!Number.isFinite(expiresInSeconds) || expiresInSeconds <= 0) return;
  renewTimer = setTimeout(renew, expiresInSeconds * 1000 * RENEW_AT);
}

async function renew() {
  const mine = session.number;
  try {
    tokenRenewed(await request("POST", "/auth/refresh"));
  } catch {
    // A 401 already sent the person to the sign-in screen. Anything else may pass: try again
    // while the token lasts.
    if (session.number === mine) renewTimer = setTimeout(renew, RENEW_RETRY_MS);
  }
}

function tokenRenewed(token) {
  session.save(token.access_token);
  keepRenewing(token.expires_in);
}

function signOut(message) {
  stopRenewing();
  session.clear();
  store.reset();
  showAuth(message);
}

// The server ends this session too. Nobody waits for it: with no connection the page must still
// sign out, and the token expires by itself.
function onSignOut() {
  request("POST", "/auth/sign-out").catch(() => {});
  signOut(text.auth.signedOut);
}

const ctx = {
  go,
  refreshUsage,
  signOut,
  tokenRenewed,
  get user() {
    return user;
  },
};

// --- screens ----------------------------------------------------------------------------

function showAuth(message) {
  document.title = APP_NAME;
  user = null;
  usageEls = null;
  stopRenewing();
  closeDialogs(); // they show somebody's data
  redraw = () => showAuth(message);
  clear(root).append(
    authView({
      message,
      languageSwitch: switcher(),
      onSignedIn: (token) => {
        keepRenewing(token.expires_in);
        start({ renewed: true });
      },
      onForgot: (email) => showForgot(email),
    }),
  );
}

function showForgot(email) {
  redraw = () => showForgot(email);
  clear(root).append(forgotView({ email, onBack: () => showAuth() }));
}

function showReset(token) {
  redraw = () => showReset(token);
  clear(root).append(
    resetView({ token, onBack: () => showAuth(), onDone: () => showAuth(text.auth.passwordReset) }),
  );
}

function showVerify(token) {
  redraw = () => showVerify(token);
  clear(root).append(verifyView({ token, onDone: () => start() }));
}

// The address after # names the section, so this link must not change it.
function skipToContent(event) {
  event.preventDefault();
  focusHeading(document.querySelector("#main h1"));
}

function shell() {
  const fill = h("span", { class: "meter-fill" });
  const meter = h(
    "div",
    { class: "meter", role: "meter", "aria-label": text.shell.usageLabel, "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0" },
    fill,
  );
  const value = h("span", { class: "usage-value" }, "—");
  const box = h("div", { class: "usage" }, h("span", { class: "usage-label" }, text.shell.usageLabel), value, meter);
  usageEls = { box, value, fill, meter };

  const links = Object.entries(text.shell.tabs).map(([tab, label]) =>
    h("a", { href: `#${tab}`, "data-tab": tab }, label),
  );
  const unverified = features.email_enabled && !user.email_verified;

  return [
    h("a", { class: "skip", href: "#main", onclick: skipToContent }, text.shell.skip),
    h(
      "header",
      { class: "bar" },
      h("p", { class: "wordmark" }, text.brand, h("span", null, text.brandSuffix)),
      box,
      h(
        "div",
        { class: "who" },
        switcher(),
        themeSwitch(),
        h(
          "button",
          {
            class: "btn ghost small",
            type: "button",
            "aria-label": text.shortcuts.title,
            title: text.shortcuts.title,
            onclick: () => openShortcutsHelp(Object.keys(views)),
          },
          "?",
        ),
        h("span", { class: "who-email" }, user.email),
        h("button", { class: "btn ghost small", type: "button", onclick: onSignOut }, text.shell.signOut),
      ),
    ),
    unverified
      ? h(
          "p",
          { class: "banner", role: "status" },
          text.shell.unverified,
          " ",
          h("a", { href: "#account" }, text.shell.unverifiedAction),
        )
      : null,
    h("nav", { class: "tabs", "aria-label": text.shell.sections }, links),
    h("main", { id: "main", class: "main" }),
  ];
}

async function start({ renewed = false } = {}) {
  if (!session.token) {
    showAuth();
    return;
  }
  try {
    if (!renewed) {
      // Also checks the stored token, and tells when the new one expires.
      tokenRenewed(await request("POST", "/auth/refresh"));
    }
    user = await request("GET", "/users/me");
  } catch {
    // A 401 already sent the person to the sign-in screen; anything else is shown there too.
    if (!session.token) return;
    showAuth(text.errors.network);
    return;
  }
  redraw = () => {
    clear(root).append(...shell().filter(Boolean));
    renderPanel();
    refreshUsage();
  };
  redraw();
}

window.addEventListener("hashchange", () => {
  if (user) renderPanel();
});

installShortcuts({ tabs: Object.keys(views), go, active: () => Boolean(user) });

async function boot() {
  applyTheme();
  drawNotice();
  document.documentElement.lang = currentLanguage();
  await loadFeatures();
  const link = window.location.hash.match(EMAIL_LINK);
  if (link) {
    // The secret is in the address: take it out of the address bar and the history at once.
    history.replaceState(null, "", window.location.pathname);
    if (link[1] === "reset-password") showReset(link[2]);
    else showVerify(link[2]);
    return;
  }
  start();
}

boot();
