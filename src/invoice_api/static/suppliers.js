import { h, clear } from "./dom.js";
import { request, explain, listAll } from "./api.js";
import { text } from "./strings.js";
import { store } from "./store.js";
import { confirmButton, alertBox, infoBox, show } from "./ui.js";

export function suppliersView() {
  let items = [];
  const info = infoBox();
  const error = alertBox();
  const list = h("div", { class: "table-wrap" });
  const rows = h("tbody"); // each row is changed by itself: another one may be half typed
  const name = h("input", { id: "supplier-name", type: "text", maxLength: 255, required: true, autocomplete: "off" });
  const taxId = h("input", { id: "supplier-tax", type: "text", maxLength: 30, autocomplete: "off", class: "mono" });

  function say(kind, message) {
    show(info, kind === "info" ? message : "");
    show(error, kind === "alert" ? message : "");
  }

  function remember(supplier) {
    store.suppliers.set(supplier.id, supplier);
  }

  function row(supplier) {
    const editName = h("input", { type: "text", maxLength: 255, value: supplier.name, "aria-label": text.suppliers.name });
    const editTax = h("input", { type: "text", maxLength: 30, value: supplier.tax_id ?? "", class: "mono", "aria-label": text.suppliers.taxId });
    const save = h("button", { class: "btn ghost small", type: "button", onclick: onSave }, text.common.save);

    async function onSave() {
      const body = { name: editName.value.trim() };
      const tax = editTax.value.trim();
      if (tax !== (supplier.tax_id ?? "")) body.tax_id = tax === "" ? null : tax;
      if (!body.name) return;
      save.disabled = true;
      try {
        const updated = await request("PUT", `/suppliers/${supplier.id}`, { json: body });
        items = items.map((s) => (s.id === updated.id ? updated : s));
        remember(updated);
        say("info", text.suppliers.saved(updated.name));
        node.replaceWith(row(updated));
      } catch (failure) {
        say("alert", explain(failure));
        save.disabled = false;
      }
    }

    async function onDelete() {
      try {
        await request("DELETE", `/suppliers/${supplier.id}`);
        items = items.filter((s) => s.id !== supplier.id);
        store.suppliers.delete(supplier.id);
        say("info", text.suppliers.deleted(supplier.name));
        node.remove();
        if (items.length === 0) draw();
      } catch (failure) {
        say("alert", explain(failure));
      }
    }

    const node = h(
      "tr",
      null,
      h("td", null, editName),
      h("td", null, editTax),
      h("td", null, h("div", { class: "row-actions" }, save, confirmButton({ label: text.common.delete, onConfirm: onDelete }))),
    );
    return node;
  }

  function draw() {
    clear(list);
    if (items.length === 0) {
      list.append(h("p", { class: "muted" }, text.suppliers.empty));
      return;
    }
    list.append(
      h(
        "table",
        { class: "grid stacked" },
        h("caption", { class: "sr-only" }, text.suppliers.title),
        h(
          "thead",
          null,
          h(
            "tr",
            null,
            h("th", { scope: "col" }, text.suppliers.name),
            h("th", { scope: "col" }, text.suppliers.taxId),
            h("th", { scope: "col" }, h("span", { class: "sr-only" }, text.suppliers.actions)),
          ),
        ),
        rows,
      ),
    );
    clear(rows).append(...items.map(row));
  }

  async function add(event) {
    event.preventDefault();
    const body = { name: name.value.trim() };
    if (taxId.value.trim()) body.tax_id = taxId.value.trim();
    if (!body.name) return;
    try {
      const created = await request("POST", "/suppliers", { json: body });
      const next = items.findIndex((s) => s.name.localeCompare(created.name) > 0);
      const place = next === -1 ? items.length : next;
      items.splice(place, 0, created);
      remember(created);
      name.value = "";
      taxId.value = "";
      say("info", text.suppliers.added(created.name));
      if (items.length === 1) draw();
      else rows.insertBefore(row(created), rows.children[place] ?? null);
    } catch (failure) {
      say("alert", explain(failure));
    }
    name.focus();
  }

  listAll("/suppliers")
    .then((all) => {
      items = all.sort((a, b) => a.name.localeCompare(b.name));
      draw();
    })
    .catch((failure) => say("alert", explain(failure)));

  return h(
    "section",
    { class: "panel wide", "aria-labelledby": "suppliers-title" },
    h("h1", { id: "suppliers-title" }, text.suppliers.title),
    h("p", { class: "lead" }, text.suppliers.lead),
    h(
      "form",
      { class: "inline-form", onsubmit: add },
      h(
        "div",
        { class: "inline-row" },
        h("div", { class: "grow" }, h("label", { for: "supplier-name" }, text.suppliers.newName), name),
        h("div", null, h("label", { for: "supplier-tax" }, text.suppliers.taxId), taxId),
        h("button", { class: "btn primary", type: "submit" }, text.suppliers.add),
      ),
    ),
    info,
    error,
    list,
  );
}
