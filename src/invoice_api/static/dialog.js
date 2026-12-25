// A modal dialog with a title and a close button. The browser's own <dialog> keeps the focus
// inside, closes with Escape and gives the focus back to what opened it.

import { h } from "./dom.js";
import { text } from "./strings.js";

let count = 0;

export function closeDialogs() {
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.close();
    dialog.remove();
  }
}

export function openDialog({ title, content }) {
  count += 1;
  const titleId = `dialog-title-${count}`;
  const dialog = h("dialog", { class: "dialog", "aria-labelledby": titleId });
  dialog.append(
    h(
      "header",
      { class: "dialog-head" },
      h("h2", { id: titleId }, title),
      h("button", { class: "btn ghost small", type: "button", onclick: () => dialog.close(), "aria-label": text.common.close }, "✕"),
    ),
    ...content,
  );
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}
