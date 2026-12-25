// The dialog of one invoice: see it, correct it, confirm it, delete it, and what was changed.

import { h, clear } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { dateTime } from "./format.js";
import { store } from "./store.js";
import { openDialog } from "./dialog.js";
import { reasonsText, confirmButton, field, alertBox, errorBox, loading, show } from "./ui.js";

const AMOUNT_FIELDS = ["base_amount", "tax_amount", "withholding_amount", "total_amount"];

// The same rules as the API (STATUS_TRANSITIONS in models/invoice.py); the API has the last word.
const TRANSITIONS = {
  pending: ["partially_paid", "paid", "cancelled"],
  partially_paid: ["pending", "paid", "cancelled"],
  paid: ["partially_paid", "cancelled"],
  cancelled: [],
};

function canMoveTo(from, to) {
  return Object.hasOwn(TRANSITIONS, from) && TRANSITIONS[from].includes(to);
}

// `onSaved` runs after any change, so the list behind can be read again.
export function openDetail(invoice, { onSaved }) {
  const error = alertBox();
  const inputs = {
    number: h("input", { id: "d-number", type: "text", maxLength: 100, value: invoice.number, required: true }),
    issue_date: h("input", { id: "d-date", type: "date", value: invoice.issue_date, required: true }),
    due_date: h("input", { id: "d-due", type: "date", value: invoice.due_date ?? "" }),
    tags: h("input", { id: "d-tags", type: "text", value: invoice.tags.join(", "), autocomplete: "off" }),
    currency: h("input", { id: "d-currency", type: "text", maxLength: 3, value: invoice.currency, required: true, class: "mono" }),
    supplier_id: h(
      "select",
      { id: "d-supplier" },
      [...store.suppliers.values()]
        .sort((a, b) => a.name.localeCompare(b.name))
        .map((s) => h("option", { value: String(s.id), selected: s.id === invoice.supplier_id }, s.name)),
    ),
    category_id: h(
      "select",
      { id: "d-category" },
      h("option", { value: "" }, text.fields.none),
      [...store.categories.values()]
        .sort((a, b) => a.name.localeCompare(b.name))
        .map((c) => h("option", { value: String(c.id), selected: c.id === invoice.category_id }, c.name)),
    ),
    status: h(
      "select",
      { id: "d-status" },
      Object.entries(text.statuses)
        .filter(([value]) => value === invoice.status || canMoveTo(invoice.status, value))
        .map(([value, label]) => h("option", { value, selected: value === invoice.status }, label)),
    ),
  };
  for (const name of AMOUNT_FIELDS) {
    inputs[name] = h("input", {
      id: `d-${name}`,
      type: "text",
      inputMode: "decimal",
      class: "mono num-input",
      value: invoice[name],
      required: true,
      autocomplete: "off",
    });
  }
  inputs.supplier_id.value = String(invoice.supplier_id);
  inputs.category_id.value = invoice.category_id === null ? "" : String(invoice.category_id);

  const save = h("button", { class: "btn primary", type: "submit" }, text.detail.save);

  function current() {
    return {
      number: inputs.number.value.trim(),
      issue_date: inputs.issue_date.value,
      due_date: inputs.due_date.value === "" ? null : inputs.due_date.value,
      tags: [...new Set(inputs.tags.value.split(",").map((t) => t.trim().toLowerCase().replace(/\s+/g, " ")).filter(Boolean))].sort(),
      currency: inputs.currency.value.trim().toUpperCase(),
      supplier_id: Number(inputs.supplier_id.value),
      category_id: inputs.category_id.value === "" ? null : Number(inputs.category_id.value),
      status: inputs.status.value,
      ...Object.fromEntries(AMOUNT_FIELDS.map((name) => [name, inputs[name].value.trim()])),
    };
  }

  // Only what the person changed is sent, so a stale form never overwrites other fields.
  function changes() {
    const now = current();
    const out = {};
    for (const [name, value] of Object.entries(now)) {
      const before = invoice[name];
      const same = name === "tags"
        ? value.join("\u0000") === [...before].sort().join("\u0000")
        : AMOUNT_FIELDS.includes(name) ? Number(value) === Number(before) && value !== "" : value === before;
      if (!same) out[name] = value;
    }
    return out;
  }

  async function onSave(event) {
    event.preventDefault();
    show(error, "");
    const body = changes();
    if (Object.keys(body).length === 0) {
      dialog.close();
      return;
    }
    save.disabled = true;
    try {
      await request("PATCH", `/invoices/${invoice.id}`, { json: body });
      dialog.close();
      await onSaved();
    } catch (failure) {
      show(error, explain(failure));
      save.disabled = false;
    }
  }

  async function onConfirm() {
    try {
      await request("POST", `/invoices/${invoice.id}/review`);
      dialog.close();
      await onSaved();
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  async function onDelete() {
    try {
      await request("DELETE", `/invoices/${invoice.id}`);
      dialog.close();
      await onSaved();
    } catch (failure) {
      show(error, explain(failure));
    }
  }

  const reviewBox = invoice.needs_review
    ? h(
        "div",
        { class: "review-box", role: "note" },
        h("strong", null, text.review.title),
        h("p", null, text.review.explain),
        h("p", { class: "hint" }, reasonsText(invoice.review_reasons)),
        h("button", { class: "btn small", type: "button", onclick: onConfirm }, text.review.confirm),
      )
    : null;

  const dialog = openDialog({
    title: text.extract.invoiceNo(invoice.number),
    content: [
      h(
        "form",
        { class: "detail-form", onsubmit: onSave },
        h(
          "p",
          { class: "muted" },
          invoice.extracted ? text.detail.fromExtraction : text.detail.manual,
          " · ",
          dateTime(invoice.created_at),
        ),
        reviewBox,
        h(
          "div",
          { class: "grid-2" },
          field(text.fields.number, inputs.number, { id: "d-number" }),
          field(text.fields.issued, inputs.issue_date, { id: "d-date" }),
          field(text.fields.due, inputs.due_date, { id: "d-due" }),
          field(text.fields.supplier, inputs.supplier_id, { id: "d-supplier" }),
          field(text.fields.category, inputs.category_id, { id: "d-category" }),
          field(text.fields.base, inputs.base_amount, { id: "d-base_amount" }),
          field(text.fields.tax, inputs.tax_amount, { id: "d-tax_amount" }),
          field(text.fields.withholding, inputs.withholding_amount, { id: "d-withholding_amount", hint: text.detail.withholdingHint }),
          field(text.fields.total, inputs.total_amount, { id: "d-total_amount" }),
          field(text.fields.currency, inputs.currency, { id: "d-currency" }),
          field(text.fields.status, inputs.status, { id: "d-status" }),
          field(text.fields.tags, inputs.tags, { id: "d-tags", hint: text.fields.tagsHint }),
        ),
        h("p", { class: "hint" }, text.detail.checkHint),
        historySection(invoice),
        error,
        h(
          "footer",
          { class: "dialog-foot" },
          confirmButton({ label: text.detail.delete, confirmLabel: text.detail.deleteConfirm, onConfirm: onDelete }),
          h("div", { class: "actions" }, h("button", { class: "btn ghost", type: "button", onclick: () => dialog.close() }, text.common.cancel), save),
        ),
      ),
    ],
  });
}

// What was changed by hand, read the first time it is opened.
function historySection(invoice) {
  const list = h("div", { "aria-live": "polite" });
  let asked = false;

  // Ids mean nothing to a person: show the names they stand for.
  function shown(field, value) {
    if (value === null) return "—";
    if (field === "supplier_id") return store.supplierName(Number(value));
    if (field === "category_id") return store.categoryName(Number(value));
    if (field === "status" && Object.hasOwn(text.statuses, value)) return text.statuses[value];
    return value;
  }

  async function load() {
    clear(list).append(loading(2));
    try {
      const changes = await request("GET", `/invoices/${invoice.id}/history`);
      clear(list).append(
        changes.length === 0
          ? h("p", { class: "muted" }, text.history.empty)
          : h(
              "ul",
              { class: "plain" },
              changes.map((change) =>
                h(
                  "li",
                  null,
                  h("span", { class: "muted" }, dateTime(change.created_at)),
                  " · ",
                  Object.hasOwn(text.history.fields, change.field) ? text.history.fields[change.field] : change.field,
                  change.field === "needs_review" ? null : `: ${shown(change.field, change.old_value)} → ${shown(change.field, change.new_value)}`,
                ),
              ),
            ),
      );
    } catch (failure) {
      clear(list).append(errorBox(explain(failure), load));
    }
  }

  return h(
    "details",
    {
      class: "history",
      ontoggle: () => {
        if (asked) return;
        asked = true;
        load();
      },
    },
    h("summary", null, text.history.title),
    list,
  );
}
