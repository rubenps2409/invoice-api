// Small pieces that several pages share.

import { h } from "./dom.js";
import { text } from "./strings.js";

const CONFIRM_WINDOW_MS = 4000;

// A destructive button asks twice: the first click arms it (and says so), the second one within
// a few seconds does the work. Without a dialog, so it is as quick as a click and as hard to do by
// accident as a confirmation box.
export function confirmButton({ label, confirmLabel, onConfirm, className = "btn ghost small danger-text" }) {
  let armed = false;
  let timer = null;
  const button = h("button", { class: className, type: "button" }, label);

  function disarm() {
    armed = false;
    clearTimeout(timer);
    button.textContent = label;
    button.classList.remove("armed");
  }

  button.addEventListener("click", () => {
    if (!armed) {
      armed = true;
      button.textContent = confirmLabel ?? text.common.confirm;
      button.classList.add("armed");
      timer = setTimeout(disarm, CONFIRM_WINDOW_MS);
      return;
    }
    disarm();
    onConfirm();
  });
  return button;
}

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
  return (reasons ?? [])
    .map((reason) => (Object.hasOwn(text.review.reasons, reason) ? text.review.reasons[reason] : reason))
    .join(" · ");
}

export function field(label, control, { id, hint } = {}) {
  return h(
    "div",
    { class: "field" },
    h("label", { for: id }, label),
    control,
    hint ? h("p", { class: "hint" }, hint) : null,
  );
}

export function alertBox() {
  return h("p", { class: "alert", role: "alert", hidden: true });
}

export function infoBox() {
  return h("p", { class: "info", role: "status", hidden: true });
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
