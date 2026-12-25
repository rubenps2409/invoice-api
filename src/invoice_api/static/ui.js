// Small pieces that several pages share.

import { h, clear } from "./dom.js";
import { explain } from "./api.js";
import { text } from "./strings.js";

const CONFIRM_WINDOW_MS = 4000;

// A destructive button asks twice: the first click arms it (and says so), the second one within
// a few seconds does the work. Without a dialog, so it is as quick as a click and as hard to do by
// accident as a confirmation box. `subject` tells a screen reader what the button is about.
export function confirmButton({ label, confirmLabel, subject, onConfirm, className = "btn ghost small danger-text" }) {
  let armed = false;
  let timer = null;
  const button = h("button", { class: className, type: "button" });

  function say(words) {
    button.textContent = words;
    if (subject) button.setAttribute("aria-label", `${words} ${subject}`);
  }

  function disarm() {
    armed = false;
    clearTimeout(timer);
    say(label);
    button.classList.remove("armed");
  }

  button.addEventListener("click", () => {
    if (!armed) {
      armed = true;
      say(confirmLabel ?? text.common.confirm);
      button.classList.add("armed");
      timer = setTimeout(disarm, CONFIRM_WINDOW_MS);
      return;
    }
    disarm();
    onConfirm();
  });
  say(label);
  return button;
}

// The label for something the API sent, or the thing itself if there is none.
export const named = (table, key) => (Object.hasOwn(table, key) ? table[key] : key);

export function statusBadge(status) {
  // Only a known status becomes a CSS class or a label from the table.
  const known = Object.hasOwn(text.statuses, status);
  return h("span", { class: known ? `badge ${status}` : "badge" }, known ? text.statuses[status] : String(status));
}

// "Check this one": an extraction that something about made a person worth looking at.
export function reviewBadge(invoice) {
  if (!invoice.needs_review) return null;
  return h("span", { class: "badge review", title: reasonsText(invoice.review_reasons) }, text.review.badge);
}

export function reasonsText(reasons) {
  return (reasons ?? []).map((reason) => named(text.review.reasons, reason)).join(" · ");
}

// What to check and the button that says it is right, or nothing if there is nothing to check.
export function reviewBox(invoice, onConfirm) {
  if (!invoice.needs_review) return null;
  return h(
    "div",
    { class: "review-box", role: "note" },
    h("strong", null, text.review.title),
    h("p", null, text.review.explain),
    h("p", { class: "hint" }, reasonsText(invoice.review_reasons)),
    h("button", { class: "btn ghost small", type: "button", onclick: onConfirm }, text.review.confirm),
  );
}

export function field(label, control, hint) {
  return h(
    "div",
    { class: "field" },
    h("label", { for: control.id }, label),
    control,
    hint ? h("p", { class: "hint" }, hint) : null,
  );
}

export function check(box, label) {
  return h("div", { class: "check" }, box, h("label", { for: box.id }, label));
}

export function alertBox(message) {
  return h("p", { class: "alert", role: "alert", hidden: !message }, message ?? "");
}

export function infoBox(message) {
  return h("p", { class: "info", role: "status", hidden: !message }, message ?? "");
}

// What a list shows while it loads: grey lines for the eye, one word for a screen reader.
export function loading(lines = 3) {
  return h(
    "div",
    { class: "loading", role: "status" },
    h("span", { class: "sr-only" }, text.common.loading),
    Array.from({ length: lines }, () => h("span", { class: "skeleton", "aria-hidden": "true" })),
  );
}

// An error where the content should be, with a way out of it.
export function errorBox(message, onRetry) {
  return h(
    "div",
    { class: "alert", role: "alert" },
    h("p", null, message),
    h("button", { class: "btn ghost small", type: "button", onclick: onRetry }, text.common.retry),
  );
}

// Fills `box` with what `load` resolves to (a node or a list of them): grey lines meanwhile, and
// the error with a way to try again if it fails. Asked again before it ends, only the last answer
// is shown, whichever arrives first.
const lastLoad = new WeakMap();

export async function fillWith(box, load, lines) {
  const mine = (lastLoad.get(box) ?? 0) + 1;
  lastLoad.set(box, mine);
  clear(box).append(loading(lines));
  let nodes;
  try {
    nodes = [await load()].flat();
  } catch (failure) {
    nodes = [errorBox(explain(failure), () => fillWith(box, load, lines))];
  }
  if (lastLoad.get(box) === mine) clear(box).append(...nodes);
}

export function show(box, message) {
  box.textContent = message ?? "";
  box.hidden = !message;
}

// Each language by its own name: whoever needs the menu may not read the one in use.
const LANGUAGE_NAMES = { en: "English", es: "Español", pt: "Português", fr: "Français" };

export function languageSwitch(current, onChange, languages) {
  return h(
    "select",
    {
      class: "small-select",
      id: "language",
      "aria-label": text.common.language,
      onchange: (event) => onChange(event.target.value),
    },
    languages.map((code) => h("option", { value: code, lang: code, selected: code === current }, LANGUAGE_NAMES[code])),
  );
}
