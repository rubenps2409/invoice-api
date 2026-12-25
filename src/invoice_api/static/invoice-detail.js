// The dialog of one invoice: see it, correct it, confirm it, delete it, and what was changed.

import { h } from "./dom.js";
import { request, explain } from "./api.js";
import { text } from "./strings.js";
import { dateTime, forInput, typedAmount } from "./format.js";
import { store } from "./store.js";
import { openDialog } from "./dialog.js";
import { taxLinesEditor } from "./tax-lines.js";
import { alertBox, confirmButton, field, fillWith, named, reviewBox, show } from "./ui.js";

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

// The options of a menu of names. The one in use is always there, even if it was created in another
// window: without it, saving anything else would change it too.
function choices(items, current, currentName) {
  const all = new Map([...items.values()].map(({ id, name }) => [id, name]));
  if (current !== null && !all.has(current)) all.set(current, currentName);
  return [...all]
    .sort(([, a], [, b]) => a.localeCompare(b))
    .map(([id, name]) => h("option", { value: String(id) }, name));
}

// `onSaved` runs after any change, so the list behind can be read again.
export function openDetail(invoice, { onSaved }) {
  const error = alertBox();
  const tagsShown = invoice.tags.join(", ");
  const inputs = {
    number: h("input", { id: "d-number", type: "text", maxLength: 100, value: invoice.number, required: true }),
    issue_date: h("input", { id: "d-date", type: "date", value: invoice.issue_date, required: true }),
    due_date: h("input", { id: "d-due", type: "date", value: invoice.due_date ?? "" }),
    tags: h("input", { id: "d-tags", type: "text", value: tagsShown, autocomplete: "off" }),
    currency: h("input", { id: "d-currency", type: "text", maxLength: 3, value: invoice.currency, required: true, class: "mono" }),
    supplier_id: h(
      "select",
      { id: "d-supplier" },
      choices(store.suppliers, invoice.supplier_id, store.supplierName(invoice.supplier_id)),
    ),
    category_id: h(
      "select",
      { id: "d-category" },
      h("option", { value: "" }, text.fields.none),
      choices(store.categories, invoice.category_id, store.categoryName(invoice.category_id)),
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
      value: forInput(invoice[name]),
      required: true,
      autocomplete: "off",
    });
  }
  inputs.supplier_id.value = String(invoice.supplier_id);
  inputs.category_id.value = invoice.category_id === null ? "" : String(invoice.category_id);

  const taxLines = taxLinesEditor(invoice.tax_lines);
  const save = h("button", { class: "btn primary", type: "submit" }, text.detail.save);

  function current() {
    return {
      number: inputs.number.value.trim(),
      issue_date: inputs.issue_date.value,
      due_date: inputs.due_date.value === "" ? null : inputs.due_date.value,
      // Left as they were unless touched: one of them may have a comma inside.
      tags: inputs.tags.value === tagsShown
        ? [...invoice.tags].sort()
        : [...new Set(inputs.tags.value.split(",").map((t) => t.trim().toLowerCase().replace(/\s+/g, " ")).filter(Boolean))].sort(),
      currency: inputs.currency.value.trim().toUpperCase(),
      supplier_id: Number(inputs.supplier_id.value),
      category_id: inputs.category_id.value === "" ? null : Number(inputs.category_id.value),
      status: inputs.status.value,
      ...Object.fromEntries(AMOUNT_FIELDS.map((name) => [name, typedAmount(inputs[name].value)])),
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
    const lines = taxLines.changed();
    if (lines) out.tax_lines = lines;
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

  // What was typed is part of what is right.
  async function onConfirm(event) {
    if (!event.target.form.reportValidity()) return;
    show(error, "");
    const body = changes();
    try {
      if (Object.keys(body).length > 0) await request("PATCH", `/invoices/${invoice.id}`, { json: body });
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
        reviewBox(invoice, onConfirm),
        h(
          "div",
          { class: "grid-2" },
          field(text.fields.number, inputs.number),
          field(text.fields.issued, inputs.issue_date),
          field(text.fields.due, inputs.due_date),
          field(text.fields.supplier, inputs.supplier_id),
          field(text.fields.category, inputs.category_id),
          field(text.fields.base, inputs.base_amount),
          field(text.fields.tax, inputs.tax_amount),
          field(text.fields.withholding, inputs.withholding_amount, text.detail.withholdingHint),
          field(text.fields.total, inputs.total_amount),
          field(text.fields.currency, inputs.currency),
          field(text.fields.status, inputs.status),
          field(text.fields.tags, inputs.tags, text.fields.tagsHint),
        ),
        h("p", { class: "hint" }, text.detail.checkHint),
        taxLines.node,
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
    if (AMOUNT_FIELDS.includes(field)) return forInput(value);
    return field === "status" ? named(text.statuses, value) : value;
  }

  async function load() {
    const changes = await request("GET", `/invoices/${invoice.id}/history`);
    if (changes.length === 0) return h("p", { class: "muted" }, text.history.empty);
    return h(
      "ul",
      { class: "plain" },
      changes.map((change) =>
        h(
          "li",
          null,
          h("span", { class: "muted" }, dateTime(change.created_at)),
          " · ",
          named(text.history.fields, change.field),
          change.field === "needs_review" ? null : `: ${shown(change.field, change.old_value)} → ${shown(change.field, change.new_value)}`,
        ),
      ),
    );
  }

  return h(
    "details",
    {
      class: "history",
      ontoggle: () => {
        if (asked) return;
        asked = true;
        fillWith(list, load, 2);
      },
    },
    h("summary", null, text.history.title),
    list,
  );
}
