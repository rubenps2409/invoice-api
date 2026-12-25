// Several invoices in one go: texts through the batch endpoint, PDFs one request after another.
// Each one succeeds or fails on its own.

import { h } from "./dom.js";
import { messageFor } from "./api.js";
import { text } from "./strings.js";
import { money } from "./format.js";
import { store } from "./store.js";
import { reviewBadge } from "./ui.js";

// Invoices are separated by a line that holds only dashes.
function splitTexts(value) {
  return value
    .split(/^\s*-{3,}\s*$/m)
    .map((part) => part.trim())
    .filter(Boolean);
}

export function resultsList() {
  const items = h("ol", { class: "batch-results" });
  const summary = h("p", { class: "strong", role: "status" });
  let done = 0;
  let stored = 0;

  return {
    node: h("div", { class: "card" }, summary, items),
    progress(total) {
      summary.textContent = text.batch.progress(done, total);
    },
    success(name, invoice, replay) {
      done += 1;
      stored += 1;
      items.append(
        h(
          "li",
          null,
          h("span", { class: "ok", "aria-hidden": "true" }, "✓ "),
          h("strong", { class: "mono" }, invoice.number),
          ` · ${store.supplierName(invoice.supplier_id)} · ${money(invoice.total_amount, invoice.currency)} `,
          replay ? h("span", { class: "muted" }, text.batch.replayed) : null,
          " ",
          reviewBadge(invoice),
          name ? h("p", { class: "hint" }, name) : null,
        ),
      );
    },
    failure(name, error) {
      done += 1;
      items.append(
        h(
          "li",
          { class: "failed" },
          h("span", { "aria-hidden": "true" }, "✕ "),
          h("strong", null, name),
          h("p", { class: "hint" }, messageFor(error)),
        ),
      );
    },
    finish() {
      summary.textContent = text.batch.finished(stored, done);
    },
  };
}

export function batchForm({ max, onSubmit, onError }) {
  const input = h("textarea", { id: "batch-text", rows: 10, spellcheck: false, placeholder: text.batch.placeholder, "aria-describedby": "batch-hint" });
  const submit = h("button", { class: "btn primary", type: "submit" }, text.batch.submit);
  const form = h(
    "form",
    {
      class: "extract-form",
      onsubmit: (event) => {
        event.preventDefault();
        const texts = splitTexts(input.value);
        if (texts.length === 0) onError(text.extract.empty);
        else if (texts.length > max) onError(text.batch.tooMany(texts.length, max));
        else onSubmit(texts);
      },
    },
    h("label", { for: "batch-text" }, text.batch.label),
    input,
    h("p", { class: "hint", id: "batch-hint" }, text.batch.hint(max)),
    h("div", { class: "form-foot" }, h("span"), submit),
  );
  return {
    node: h("details", { class: "batch" }, h("summary", null, text.batch.title), form),
    setBusy(busy) {
      submit.disabled = busy;
      input.readOnly = busy;
    },
    // The ones that were not stored stay in the box, to correct them or try again.
    keep(texts) {
      input.value = texts.join("\n\n---\n\n");
    },
  };
}
