import { h, clear } from "./dom.js";
import { request, explain, listAll } from "./api.js";
import { text } from "./strings.js";
import { store } from "./store.js";
import { alertBox, confirmButton, infoBox, show } from "./ui.js";

export function categoriesView() {
  let items = [];

  const message = infoBox();
  const alert = alertBox();
  const list = h("ul", { class: "chips" });
  const input = h("input", {
    id: "category-name",
    type: "text",
    maxLength: 100,
    required: true,
    placeholder: text.categories.placeholder,
    autocomplete: "off",
  });

  function say(kind, content) {
    show(message, kind === "info" ? content : "");
    show(alert, kind === "alert" ? content : "");
  }

  function draw() {
    clear(list);
    if (items.length === 0) {
      list.append(h("li", { class: "muted" }, text.categories.empty));
      return;
    }
    for (const category of items) {
      list.append(
        h(
          "li",
          { class: "chip" },
          h("span", null, category.name),
          confirmButton({
            label: text.common.delete,
            subject: category.name,
            onConfirm: () => remove(category),
            className: "chip-btn",
          }),
        ),
      );
    }
  }

  async function remove(category) {
    try {
      await request("DELETE", `/categories/${category.id}`);
      items = items.filter((c) => c.id !== category.id);
      store.categories.delete(category.id);
      say("info", text.categories.deleted(category.name));
    } catch (error) {
      say("alert", explain(error));
    }
    draw();
  }

  async function add(event) {
    event.preventDefault();
    const name = input.value.trim();
    if (!name) return;
    try {
      const created = await request("POST", "/categories", { json: { name } });
      items = [...items, created].sort((a, b) => a.name.localeCompare(b.name));
      store.categories.set(created.id, created);
      input.value = "";
      say("info", text.categories.added(created.name));
      draw();
    } catch (error) {
      say("alert", explain(error));
    }
    input.focus();
  }

  listAll("/categories")
    .then((all) => {
      items = all.sort((a, b) => a.name.localeCompare(b.name));
      draw();
    })
    .catch((error) => say("alert", explain(error)));

  return h(
    "section",
    { class: "panel", "aria-labelledby": "categories-title" },
    h("h1", { id: "categories-title" }, text.categories.title),
    h("p", { class: "lead" }, text.categories.lead),
    h(
      "form",
      { class: "inline-form", onsubmit: add },
      h(
        "div",
        { class: "inline-row" },
        h("div", { class: "grow" }, h("label", { for: "category-name" }, text.categories.label), input),
        h("button", { class: "btn primary", type: "submit" }, text.categories.add),
      ),
    ),
    message,
    alert,
    list,
  );
}
